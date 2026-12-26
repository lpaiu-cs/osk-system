"""Exercise a running sync service across synthetic engine releases.

Run directly for a local rehearsal. For two hosts, run the same public commit
with arguments "1 DIR" on Mac, "2 DIR" on Windows, then "3 DIR" on Mac.
Transfer only 1.bundle and 2.bundle between the trusted test hosts.
"""
import private_tmp  # noqa: F401
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

import psutil
import test_upgrade_matrix as matrix

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from osk import approvals, epoch, release, sync_status, update_state  # noqa: E402
from osk.vault import Vault  # noqa: E402

DAEMON = "_governance/_engine/sync_daemon.py"
TAGS = ("v7.900.0", "v7.900.1", "v7.900.2")
TITLES = ("Relay", "맥메모", "윈도우답장", "맥확인")
LEDGER = "00_Scope/Workbench/_ledger/"
PUBLIC = ("_governance", "public-docs", ".gitignore", ".gitattributes", ".mcp.json.example",
          "LICENSE", "osk-cli.sh", "osk-cli.cmd", "00_Domain/.gitkeep", "00_Scope/.gitkeep", "00_Person/.gitkeep")


def git(root, *args):
    return matrix._git("-c", "core.quotePath=false", *args, cwd=root)


def isolated(home):
    home.mkdir()
    for key in list(os.environ):
        if key.startswith(("GIT_", "OSK_", "CODEX_", "CLAUDE")) and key != "OSK_TEST_TMP":
            del os.environ[key]
    os.environ.update(HOME=str(home), USERPROFILE=str(home), GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
                      PYTHONDONTWRITEBYTECODE="1", OSK_UPDATE_CHECK="0")
    os.environ.update(matrix._env())


def public_snapshot(scratch):
    """Build the instance from public Git objects. Ignore the host's checkout and history."""
    archive = scratch / "source.zip"
    git(ENGINE.parents[1], "archive", "--format=zip", "-o", str(archive), "HEAD", "--", *PUBLIC)
    upstream = scratch / "upstream"
    with zipfile.ZipFile(archive) as z:
        z.extractall(upstream)
    git(upstream, "init", "-q", "-b", "main")
    git(upstream, "config", "core.autocrlf", "false")
    git(upstream, "add", "-f", "--", *PUBLIC)
    git(upstream, "commit", "-qm", "Public test source")
    return upstream


def marker(source, i):
    return source + f"\n# Synthetic release {TAGS[i]}\n".encode()


def declare(upstream, source, i):
    (upstream / DAEMON).write_bytes(marker(source, i))
    git(upstream, "commit", "-qm", "Synthetic revision", "--", DAEMON)
    attestation = release.build_attestation(upstream, TAGS[i])
    (upstream / "release.json").write_bytes(json.dumps(attestation).encode())
    git(upstream, "add", "--", "release.json")
    git(upstream, "commit", "-qm", "Synthetic release")
    git(upstream, "tag", TAGS[i])


def configure(root, upstream, remote, number):
    local = root / ".osk"
    local.mkdir(exist_ok=True)
    url = git(root, "remote", "get-url", "origin")
    assert Path(url).samefile(remote) and git(root, "remote", "get-url", "--push", "--all", "origin") == url
    settings = {
        "config.json": {"upstream": {"source": "git", "url": str(upstream), "pin": None}},
        "sync-targets.json": {"origin": url, "push": [url]},
        "device.json": {"device": number},
    }
    files = {local / name: json.dumps(value).encode() for name, value in settings.items()}
    for path, data in files.items():
        path.write_bytes(data)
    return files


def run(root, code, *args):
    r = matrix._py(root, "-B", "-c", code, *args, env={"OSK_VAULT_ROOT": str(root), "OSK_UPDATE_CHECK": "0"})
    assert r.returncode == 0, (r.stdout[-800:], r.stderr[-1500:])


def note(root, index, *, read_only=False):
    run(root, """
from osk import graph, write
from osk.errors import WriteError
from osk.vault import Vault
import sys
v = Vault.open()
title, *others = sys.argv[1:]
for old in others:
    assert graph.Index(v).resolve(old)[0] == 'node', old
    assert old + ' sample' in (v.root/'00_Domain/Relay'/(old + '.md')).read_text(encoding='utf-8')
if title:
    def create():
        write.create_node(v, title, title + ' summary', title + ' sample', 'fable-5', space='00_Domain/Relay')
    try:
        create()
    except WriteError:
        if title != 'Relay':
            raise
        create()  # Confirm creation of the test cluster.
""", TITLES[index] if not read_only else "", *TITLES[:index])


def verify(root, index):
    vault = Vault.open(root)
    entries = [json.loads(s) for s in update_state.journal_path(vault).read_bytes().splitlines()]
    assert [r["version"] for r in entries if r["kind"] == "done"] == list(TAGS[:index + 1])
    assert update_state.current_version(vault) == TAGS[index]
    assert approvals.state(vault, "_governance") == "clean"
    expected = "sha256:" + hashlib.sha256((root / DAEMON).read_bytes()).hexdigest()
    assert update_state.last_applied_hash(entries, DAEMON) == expected
    status = matrix._py(root, "-m", "osk.cli", "status", env={"OSK_UPDATE_CHECK": "0"})
    assert status.returncode == 0 and json.loads(status.stdout)["update"]["current"] == TAGS[index]
    assert not matrix._validate(root)["fail"]
    print(f"{TAGS[index]} verified {len(entries)} journal entries, clean governance and CLI", flush=True)


def sync(root):
    run(root, "from pathlib import Path; import sync_daemon; s = sync_daemon.once(Path.cwd()); assert s == 'ok', s")


def upgrade(root, upstream, source, index):
    declare(upstream, source, index)
    steps = []
    matrix._update(root, TAGS[index], steps)
    print(steps, flush=True)
    assert (root / DAEMON).read_bytes() == marker(source, index)


def audit(repo, upstream, source, ref):
    """Limit transferred history to known public source and this fixture's synthetic data."""
    public = release.tree_hashes(upstream, git(upstream, "rev-list", "--max-parents=0", "HEAD"))
    versions = {"sha256:" + hashlib.sha256(marker(source, i)).hexdigest() for i in range(len(TAGS))}
    names = {f"00_Domain/Relay/{title}.md" for title in TITLES}
    names.update(LEDGER + name for name in ("update.jsonl", "approvals.jsonl"))
    objects = LEDGER + "approved/objects/"
    scanned = set()
    for commit in git(repo, "rev-list", ref).splitlines():
        meta = git(repo, "show", "-s", "--format=%an %ae %cn %ce%n%B", commit)
        assert re.fullmatch(r"matrix matrix@example.invalid matrix matrix@example.invalid\n"
                            r"(Baseline|sync: [0-9: -]+ \(daemon\))", meta), meta
        tree = release.tree_hashes(repo, commit)
        assert set(public) <= set(tree)
        assert tree[DAEMON] in versions
        for path, digest in tree.items():
            if path == DAEMON or digest == public.get(path):
                continue
            if path.startswith(objects):
                assert digest == "sha256:" + path[len(objects):].replace("/", "")
                if digest in public.values() or digest in versions:
                    continue
            else:
                assert path in names or path == "release.json", path
            if digest not in scanned:
                data = git(repo, "show", f"{commit}:{path}")
                assert not re.search(r"(?i)/users/|/private/|/tmp/|[a-z]:[\\/]|@|://", data), path
                if path.startswith(objects):
                    assert all(name in public and sha in (public[name], *versions) for name, sha in json.loads(data))
                scanned.add(digest)


def singleton(root, cmd, env):
    duplicate = subprocess.run([*cmd, "--once"], cwd=root, env=env, capture_output=True, timeout=60)
    assert duplicate.returncode and b"singleton lock" in duplicate.stderr, duplicate.stderr
    stray = subprocess.run([*cmd, "--worker"], cwd=root, env=env, input=b"", capture_output=True, timeout=60)
    assert stray.returncode and b"private sync worker pipe" in stray.stderr, stray.stderr


@contextmanager
def running(root):
    cmd = [sys.executable, "-B", str(root / DAEMON)]
    env = dict(os.environ, OSK_VAULT_ROOT=str(root), SYNC_ENABLED="1", PYTHONUTF8="1")
    # Use the same windowless entry point as a Windows logon task.
    launcher = Path(sys.executable).with_name("pythonw.exe") if os.name == "nt" else sys.executable
    with tempfile.TemporaryFile() as log:
        service = psutil.Popen([launcher, *cmd[1:], "--interval", "1"], cwd=root, env=env,
                               stdout=log, stderr=subprocess.STDOUT)
        try:
            yield service, cmd, env
        finally:
            children = [] if service.poll() is not None else service.children(recursive=True)
            if service.poll() is None:
                service.terminate()
            try:
                service.wait(timeout=30)
            except psutil.TimeoutExpired:
                service.kill()
                service.wait(timeout=10)
            for child in children:
                try:
                    if child.is_running():
                        child.kill()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(children, timeout=10)
            log.seek(0)
            print(log.read().decode("utf-8", "replace")[-1200:], flush=True)


def wait_cycle(root, service, revision, after=0):
    end = time.monotonic() + 120
    while time.monotonic() < end:
        assert service.poll() is None, service.returncode
        rec = sync_status.last(root) or {}
        if (rec.get("at", 0) > after and rec.get("status") == "ok"
                and rec.get("engine_rev") == rec.get("engine_disk_rev") == revision):
            assert isinstance(rec.get("pid"), int) and rec["pid"] > 0
            return rec
        time.sleep(0.2)
    raise AssertionError((revision, rec))


def receive(root, remote, index):
    start = epoch.measure_at(root / "_governance/_engine")
    assert start != epoch.UNKNOWN
    with running(root) as (service, cmd, env):
        before = wait_cycle(root, service, start)
        singleton(root, cmd, env)
        git(remote, "update-ref", "refs/heads/main", "refs/heads/incoming", "refs/heads/baseline")
        expected = git(remote, "rev-parse", "main")
        deadline = time.monotonic() + 120
        while git(root, "rev-parse", "HEAD") != expected:
            assert service.poll() is None and time.monotonic() < deadline, sync_status.last(root)
            time.sleep(0.3)
        fresh = epoch.measure_at(root / "_governance/_engine")
        assert fresh not in (start, epoch.UNKNOWN)
        after = wait_cycle(root, service, fresh, before["at"])
        assert before["pid"] != after["pid"]
        print("service", service.pid, "before", before, "after", after, flush=True)
        singleton(root, cmd, env)
        verify(root, index)
        note(root, index + 1)
        posted = wait_cycle(root, service, fresh, time.time())
        # Do not race a tick already in progress when the note was written.
        wait_cycle(root, service, fresh, posted["at"])
        assert git(remote, "rev-parse", "main") == git(root, "rev-parse", "HEAD") != expected
        assert not git(root, "status", "--porcelain")


def phase(number, artifacts, scratch):
    isolated(scratch / "home")
    upstream = public_snapshot(scratch)
    source = (upstream / DAEMON).read_bytes()
    root, remote = scratch / "receiver", scratch / "origin.git"
    git(scratch, "init", "-q", "--bare", "-b", "main", str(remote))
    if number > 1:
        bundle = artifacts / f"{number - 1}.bundle"
        git(remote, "bundle", "verify", str(bundle))
        git(remote, "fetch", "-q", "--no-tags", str(bundle), "refs/heads/baseline:refs/heads/baseline",
            "refs/heads/main:refs/heads/incoming")
        git(remote, "merge-base", "--is-ancestor", "baseline", "incoming")
        audit(remote, upstream, source, "incoming")
        git(remote, "update-ref", "refs/heads/main", "refs/heads/baseline")
    autocrlf = "true" if number == 2 else "input"
    git(scratch, "clone", "-q", "-c", f"core.autocrlf={autocrlf}", str(remote), str(root))
    settings = configure(root, upstream, remote, number)
    if number == 1:
        declare(upstream, source, 0)
        archive = scratch / "baseline.zip"
        git(upstream, "archive", "--format=zip", "-o", str(archive), TAGS[0])
        with zipfile.ZipFile(archive) as z:
            z.extractall(root)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "Baseline")
        git(root, "push", "-qu", "origin", "main")
        matrix._update(root, TAGS[0], [])
        note(root, 0)
        sync(root)
        git(remote, "update-ref", "refs/heads/baseline", "refs/heads/main")
    else:
        receive(root, remote, number - 1)
        peer = scratch / "peer"
        git(scratch, "clone", "-q", str(remote), str(peer))
        note(peer, number + 1, read_only=True)
        git(remote, "update-ref", "refs/heads/baseline", "refs/heads/incoming")
    if number < 3:
        upgrade(root, upstream, source, number)
        if number == 1:
            note(root, 1)
        sync(root)
        audit(remote, upstream, source, "main")
        output = artifacts / f"{number}.bundle"
        assert not output.exists()
        git(remote, "bundle", "create", str(output), "refs/heads/baseline", "refs/heads/main")
        git(remote, "bundle", "verify", str(output))
    verify(root, min(2, number))
    assert all(p.read_bytes() == data for p, data in settings.items())
    assert not git(remote, "ls-tree", "-r", "--name-only", "main", "--", ".osk")
    assert git(root, "rev-parse", "HEAD") == git(remote, "rev-parse", "main")
    print(f"phase {number} on {sys.platform}: PASS", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        if len(sys.argv) == 1:
            for i in (1, 2, 3):
                subprocess.run([sys.executable, __file__, str(i), td], check=True)
        else:
            phase(int(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(td).resolve())
