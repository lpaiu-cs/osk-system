"""Exercise the real sync cycle using synthetic Git bundles only (#632).

Run without arguments for all phases on one host. Across hosts, run with a
phase number (1 macOS, 2 Windows, 3 macOS, 4 Windows) and a fresh artifact directory.
Pass on the previous bundles, never a checkout, home or device configuration.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
TITLE = "낙엽기록"
LEGACY = unicodedata.normalize("NFD", TITLE)
SECOND = "겨울기록"
SPACE = "00_Scope/W1"
SPRING = "초봄기록"
NFC = f"{SPACE}/{SPRING}.md"
NFD = unicodedata.normalize("NFD", NFC)


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout.decode("utf-8").strip()


def send_legacy(old):
    """Write the spelling produced by old peers directly into the Git index."""
    from osk import validate, write
    from osk.vault import Vault

    validate.make_mini_vault(Vault.open(old), old)
    note = write.create_node(Vault.open(old), SPRING, "이전 기기", "첫 기록", "fable-5", space=SPACE)
    (old / NFC).rename(old / "temp.md")
    (old / "temp.md").rename(old / NFD)
    (old / "legacy-id.txt").write_bytes(note["id"].encode())
    git(old, "add", "-A")
    git(old, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "one legacy NFD note")
    git(old, "push", "-q", "origin", "main")
    assert NFD in git(old, "ls-files", "-z").split("\0")
    print("sent a decomposed path on", sys.platform, note["id"], flush=True)


def verify_legacy(root):
    files = git(root, "ls-files", "-z").split("\0")
    assert NFD in files and NFC not in files and "unrelated.md" in files
    reply = (root / NFD).read_bytes()
    assert (root / "legacy-id.txt").read_bytes() in reply and "맥에서 수정".encode() in reply
    return reply


def legacy_note(root, remote, scratch, *, received=False):
    """Keep the original index entry even when macOS shows it twice."""
    import sync_daemon
    import vault_sync
    from osk import write
    from osk.vault import Vault

    old = scratch / "legacy"
    git(scratch, "clone", "-q", "-c", "core.precomposeunicode=false", str(remote), str(old))
    if not received:
        send_legacy(old)
    git(root, "config", "core.precomposeunicode", "true")
    assert sync_daemon.once(root) == "ok"
    assert (root / NFD).samefile(root / NFC)
    before = git(root, "rev-parse", "HEAD")
    assert sync_daemon.once(root) == "ok" and git(root, "rev-parse", "HEAD") == before
    data = (root / NFD).read_bytes()
    updated = write.update_node(Vault.open(root), SPRING, old_text="첫 기록", new_text="맥에서 수정",
                                expect_hash="sha256:" + hashlib.sha256(data).hexdigest())
    assert updated["id"].encode() == (old / "legacy-id.txt").read_bytes()
    (root / "unrelated.md").write_bytes(b"unrelated edit\n")
    assert sync_daemon.once(root) == "ok"
    tip = git(remote, "rev-parse", "main")
    assert sync_daemon.once(root) == "ok" and git(root, "rev-parse", "HEAD") == tip
    assert git(root, "config", "core.precomposeunicode") == "true"
    assert not git(root, "-c", "core.precomposeunicode=false", "status", "--porcelain")
    git(old, "pull", "-q", "--ff-only")
    reply = verify_legacy(old)
    assert reply == (root / NFD).read_bytes()

    # A second real index entry must still trip the guard, even for identical bytes.
    for source in (NFD, f"{SPACE}/W1.md"):
        blob = git(old, "rev-parse", f"HEAD:{source}")
        git(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},{NFC}")
        staged = git(root, "ls-files", "-sz")
        assert "paths collide" in sync_daemon.once(root)
        assert vault_sync.commit_local(root, "offline sync")[1] == "error"
        assert git(root, "ls-files", "-sz") == staged and git(remote, "rev-parse", "main") == tip
        assert (root / NFD).read_bytes() == reply
    print("legacy NFD note: one tracked path, edits and ambiguous entries preserved: PASS")


def phase(number, artifacts, scratch):
    root, remote = scratch / "기록 사본", scratch / "origin.git"
    os.environ["OSK_VAULT_ROOT"] = str(root)
    import sync_daemon
    import vault_sync
    from osk import graph, search, validate, write
    from osk.vault import Vault

    def restore(previous):
        git(remote, "fetch", "-q", str(artifacts / f"{previous}.bundle"), "refs/heads/main:refs/heads/main")

    def tick():
        status = sync_daemon.once(root)
        assert status == "ok", status
        assert marker.read_bytes() == device
        assert git(root, "-c", "core.precomposeunicode=false", "status", "--porcelain") == ""
        assert git(root, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")
        assert not git(remote, "ls-tree", "-r", "--name-only", "main", "--", ".osk")

    git(scratch, "init", "-q", "--bare", "-b", "main", str(remote))
    if number != 1:
        restore(2 if number == 4 else 1)  # Resume from this device’s own previous commit.
    autocrlf = "true" if number in (2, 4) else "input"
    git(scratch, "clone", "-q", "-c", f"core.autocrlf={autocrlf}", str(remote), str(root))
    git(root, "config", "user.name", "fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "commit.gpgsign", "false")
    vault = Vault.open(root)
    directory = root / SPACE
    hub = directory / "W1.md"
    first = directory / f"{TITLE}.md"
    if number == 1:
        validate.make_mini_vault(vault, root)
        (root / ".gitignore").write_bytes(b".osk/\n")
        shutil.copyfile(ENGINE.parents[1] / ".gitattributes", root / ".gitattributes")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "initial")
        git(root, "push", "-qu", "origin", "main")
    local = root / ".osk"
    local.mkdir(exist_ok=True)
    marker, device = local / "device.json", f"device-{number}\r\n".encode()
    marker.write_bytes(device)
    url, pushes = vault_sync.remote_targets(root)
    assert Path(url).samefile(remote) and pushes == [url]
    (local / "sync-targets.json").write_text(json.dumps({"origin": url, "push": pushes}), encoding="utf-8")
    if number == 1:
        result = write.create_node(vault, LEGACY, "맥에서 작성", "첫 본문", "fable-5", space=SPACE)
        assert result["name"] == TITLE and first.is_file()
        # Legacy hub links may retain NFD even if Git composed the filename.
        hub.write_bytes(hub.read_bytes().replace(TITLE.encode(), LEGACY.encode()))
        (root / "expected.txt").write_bytes(result["id"].encode())
    if number == 4:
        restore(3)
    if number == 3:
        git(root, "config", "core.precomposeunicode", "true")
        restore(2)
        (root / "local-edit.txt").write_bytes(b"offline edit\n")
    tick()
    expected = (root / "expected.txt").read_text(encoding="utf-8")
    assert LEGACY.encode() in hub.read_bytes()
    assert expected.encode() in first.read_bytes() and b"\r" not in first.read_bytes()
    index, finder = graph.Index(vault), search.Searcher(vault)
    for spelling in (LEGACY, TITLE):
        assert index.resolve(spelling) == ("node", ("scope", "W1"))
        assert finder.work_search(spelling)[0]["title"] == TITLE
    if number == 2:
        data = first.read_bytes()
        updated = write.update_node(vault, LEGACY, old_text="첫 본문", new_text="윈도우에서 수정",
                                    expect_hash="sha256:" + hashlib.sha256(data).hexdigest())
        assert updated["id"] == expected
        write.create_node(vault, SECOND, "새 기록", f"[[{LEGACY}]]", "fable-5", space=SPACE)
        tick()
    if number >= 2:
        assert "윈도우에서 수정" in first.read_text(encoding="utf-8")
        assert graph.Index(vault).resolve(SECOND)[0] == "node"
        assert LEGACY.encode() in (directory / f"{SECOND}.md").read_bytes()
    if number == 3:
        assert (root / "local-edit.txt").read_bytes() == b"offline edit\n"
    head = git(root, "rev-parse", "HEAD")
    tick()
    assert git(root, "rev-parse", "HEAD") == head, "another sync created a spurious commit"
    if number == 2:
        git(root, "config", "core.precomposeunicode", "false")
        send_legacy(root)
    if number == 3 and sys.platform == "darwin":
        legacy_note(root, remote, scratch, received=True)
    if number == 4:
        verify_legacy(root)
        assert (root / "local-edit.txt").read_bytes() == b"offline edit\n"
        for spelling in (SPRING, unicodedata.normalize("NFD", SPRING)):
            assert index.resolve(spelling) == ("node", ("scope", "W1"))
            hits = finder.work_search(spelling)
            expected_id = (root / "legacy-id.txt").read_text(encoding="utf-8")
            assert hits[0]["id"] == expected_id and (root / hits[0]["path"]).samefile(root / NFD)
            assert sum(unicodedata.normalize("NFC", hit["title"]) == SPRING for hit in hits) == 1
        print("Mac reply to a Windows NFD note preserved one path and ID: PASS")
    if number < 4:
        destination = artifacts / f"{number}.bundle"
        assert not destination.exists()
        git(remote, "bundle", "create", str(destination), "refs/heads/main")
    head = git(remote, "rev-parse", "main")
    print(f"phase {number} on {sys.platform}, autocrlf={autocrlf}, node={expected}, commit={head}: PASS")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        if len(sys.argv) == 1:
            for number in ((1, 2, 3, 4) if sys.platform == "darwin" else (1, 2, 3)):
                subprocess.run([sys.executable, __file__, str(number), temp], check=True)
        else:
            phase(int(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(temp).resolve())
