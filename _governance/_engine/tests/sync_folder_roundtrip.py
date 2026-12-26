"""Alternate two hosts (either OS first) using only numbered synthetic Git bundles.

Run each phase as "N DIR" with the earlier bundles in DIR, or run without
arguments for a four-phase rehearsal. Each phase runs two independent histories:
an NFD folder whose original hub filename is NFD, and the same layout with an
NFC hub filename. All new note filenames must stay NFC even on macOS.
"""
import private_tmp  # noqa: F401
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata

from sync_roundtrip import ENGINE, git

PARENT = unicodedata.normalize("NFD", "한글공간")
SPACE = "00_Scope/" + PARENT
FIRST, SECOND, SECOND_RACE, FIRST_RACE = "가을산책", "겨울여행", "새벽기록", "저녁기록"


def check(vault, titles, all_titles):
    from osk import graph, search

    root = vault.root
    paths = {f"{SPACE}/{name}.md" for name in titles}
    tracked = git(root, "ls-tree", "-rz", "--name-only", "HEAD").split("\0")
    # Inspect the actual spelling in Git and on disk. samefile alone cannot
    # detect two index entries pointing to one APFS file.
    notes = {p for p in tracked if p.startswith("00_Scope/") and p.endswith(".md")}
    assert notes == paths | {"00_Scope/W1/W1.md"}, notes
    assert {f.name for f in (root / "00_Scope").iterdir()
            if unicodedata.normalize("NFD", f.name) == PARENT} == {PARENT}
    if sys.platform in ("win32", "linux"):
        # The native NFC lookup must fail here. Resolving the folder is OSK's job.
        assert not (root / unicodedata.normalize("NFC", SPACE)).exists()
    assert {p.relative_to(root).as_posix() for p in (root / SPACE).glob("*.md")} == paths
    assert not git(root, "-c", "core.precomposeunicode=false", "status", "--porcelain")
    assert not any(p.startswith(".osk/") for p in tracked)
    index, finder = graph.Index(vault), search.Searcher(vault)
    hub_name = all_titles[0]
    hub = (root / SPACE / (hub_name + ".md")).read_text(encoding="utf-8")
    assert "<<<<<<<" not in hub and ">>>>>>>" not in hub
    ids = set()
    for title in titles:
        path = root / SPACE / (title + ".md")
        expected = (root / f"expected-{all_titles.index(title)}.txt").read_text(encoding="utf-8")
        assert expected not in ids and expected.encode() in path.read_bytes()
        ids.add(expected)
        if title != hub_name:
            assert hub.count(f"[[{title}]]") == 1, hub
        for form in ("NFC", "NFD"):
            spelling = unicodedata.normalize(form, title)
            assert index.resolve(spelling) == index.resolve(expected) == ("node", ("scope", PARENT))
            link = unicodedata.normalize(form, f"{SPACE}/{title}.md")
            assert index.resolve(link) == index.resolve(expected), link
            hits = finder.work_search(spelling)
            assert hits[0]["id"] == expected and (root / hits[0]["path"]).samefile(path), hits
            assert sum(hit["id"] == expected for hit in hits) == 1


def phase(number, artifacts, scratch, form):
    hub_name = unicodedata.normalize(form, PARENT)
    all_titles = (hub_name, FIRST, SECOND, SECOND_RACE, FIRST_RACE)
    prefix = "mixed-" if form == "NFC" else ""
    root, remote = scratch / "장치", scratch / "origin.git"
    os.environ.update(OSK_VAULT_ROOT=str(root), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                      GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", OSK_UPDATE_CHECK="0")
    import sync_daemon
    import vault_sync
    from osk import validate, write
    from osk.vault import Vault

    def receive(previous, branch="main"):
        git(remote, "fetch", "-q", str(artifacts / f"{prefix}{previous}.bundle"),
            f"refs/heads/{branch}:refs/heads/main")

    git(scratch, "init", "-q", "--bare", "-b", "main", str(remote))
    if number > 1:
        receive(2 if number == 4 else 1)
    autocrlf = "true" if sys.platform == "win32" else "input"
    git(scratch, "clone", "-q", "-c", f"core.autocrlf={autocrlf}",
        "-c", "core.precomposeunicode=false", str(remote), str(root))
    git(root, "config", "user.name", "fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    vault = Vault.open(root)

    def create(title):
        # A user entering the folder name normally supplies NFC, including on Windows.
        dest = SPACE if title == hub_name else unicodedata.normalize("NFC", SPACE)
        result = write.create_node(vault, title, "노트 생성", f"본문 {title}", "fable-5", space=dest)
        assert "placement_error" not in result, result
        if title == hub_name and form == "NFC":
            # Simulate a legacy filename without changing the note ID. Use an
            # intermediate path since APFS can equate the two spellings.
            (root / result["path"]).rename(root / "hub.tmp")
            (root / "hub.tmp").rename(root / SPACE / (hub_name + ".md"))
        else:
            assert result["path"] == f"{SPACE}/{title}.md", result
        (root / f"expected-{all_titles.index(title)}.txt").write_bytes(result["id"].encode())

    if number == 1:
        validate.make_mini_vault(vault, root)
        (root / SPACE).mkdir()
        (root / ".gitignore").write_bytes(b".osk/\n")
        shutil.copyfile(ENGINE.parents[1] / ".gitattributes", root / ".gitattributes")
        create(hub_name)
        git(root, "add", "-A")
        git(root, "commit", "-qm", f"Legacy NFD folder with {form} hub")
        git(root, "push", "-qu", "origin", "main")
    if sys.platform == "darwin":
        git(root, "config", "--replace-all", "core.precomposeunicode", "true")
    local = root / ".osk"
    local.mkdir(exist_ok=True)
    url, pushes = vault_sync.remote_targets(root)
    assert Path(url).samefile(remote) and pushes == [url]
    settings = {local / "device.json": f'{{"device":{number}}}\r\n'.encode(),
                local / "sync-targets.json": json.dumps({"origin": url, "push": pushes}).encode()}
    for file, data in settings.items():
        file.write_bytes(data)

    def tick(titles, offline=False):
        status = sync_daemon.once(root)
        assert status == ("ok (local commits only — no remote)" if offline else "ok"), status
        assert all(file.read_bytes() == data for file, data in settings.items())
        check(vault, titles, all_titles)
        head = git(root, "rev-parse", "HEAD")
        if not offline:
            assert head == git(remote, "rev-parse", "main")
        return head

    if number == 1:
        create(FIRST)
        titles = all_titles[:2]
    elif number == 2:
        tick(all_titles[:2])
        create(SECOND)
        # Preserve the last common commit. Both following writes will append
        # a different link at the very same position of the same hub.
        git(remote, "update-ref", "refs/heads/common", tick(all_titles[:3]))
        create(SECOND_RACE)
        titles = all_titles[:4]
    elif number == 3:
        receive(2, "common")
        common = tick(all_titles[:3])
        git(root, "remote", "rename", "origin", "offline")
        create(FIRST_RACE)
        tick((*all_titles[:3], FIRST_RACE), offline=True)
        assert git(remote, "rev-parse", "main") == common
        git(root, "remote", "rename", "offline", "origin")
        receive(2)
        titles = all_titles
    else:
        receive(3)
        expected_head = git(remote, "rev-parse", "main")
        titles = all_titles
    head = tick(titles)
    if number == 4:
        assert head == expected_head, "final receiver did not fast-forward to phase 3"
    assert tick(titles) == head, "an idle cycle created another commit"
    if number < 4:
        refs = ["refs/heads/main"]
        if number == 2:
            refs.append("refs/heads/common")
        dest = artifacts / f"{prefix}{number}.bundle"
        assert not dest.exists()
        git(remote, "bundle", "create", str(dest), *refs)
    native_alias = (root / unicodedata.normalize("NFC", SPACE)).exists()
    print(f"NFD folder, {form} hub, phase {number} on {sys.platform}, autocrlf={autocrlf}, native NFC alias={native_alias}, "
          f"{len(titles)} notes, {head}: PASS", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        if len(sys.argv) == 4:
            phase(int(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(td).resolve(), sys.argv[3])
        else:
            steps = range(1, 5) if len(sys.argv) == 1 else [int(sys.argv[1])]
            directory = td if len(sys.argv) == 1 else sys.argv[2]
            for number in steps:
                for form in ("NFD", "NFC"):
                    subprocess.run([sys.executable, __file__, str(number), directory, form], check=True)
