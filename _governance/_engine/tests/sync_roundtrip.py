"""Exercise the real sync cycle using synthetic Git bundles only (#632).

Run without arguments for all phases on one host. Across hosts, run with a
phase number (1 macOS, 2 Windows, 3 macOS) and a fresh artifact directory.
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


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout.decode("utf-8").strip()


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
        assert git(root, "status", "--porcelain") == ""
        assert git(root, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")
        assert not git(remote, "ls-tree", "-r", "--name-only", "main", "--", ".osk")

    git(scratch, "init", "-q", "--bare", "-b", "main", str(remote))
    if number != 1:
        restore(1)  # Device A still has its original state when B's edits arrive.
    autocrlf = "true" if number == 2 else "input"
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
    if number == 3:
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
    if number < 3:
        destination = artifacts / f"{number}.bundle"
        assert not destination.exists()
        git(remote, "bundle", "create", str(destination), "refs/heads/main")
    print(f"phase {number} on {sys.platform}, autocrlf={autocrlf}, node={expected}, commit={head}: PASS")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        if len(sys.argv) == 1:
            for number in (1, 2, 3):
                subprocess.run([sys.executable, __file__, str(number), temp], check=True)
        else:
            phase(int(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(temp).resolve())
