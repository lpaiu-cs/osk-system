"""Korean Windows: every process here starts with code page CP949 and Python's UTF-8 mode off (#573).

The interpreter is a real CP949 process, not an emulation: a copy of python.exe whose manifest names
the ko-KR code page, so `GetACP()` is 949 whatever the device uses. PYTHONIOENCODING would cover only
the standard streams, not `text=True` pipes, and its default error handler hides the failure mode.
Windows honors a locale name there from Windows 11 (build 22000); elsewhere the suite is skipped.

Outcomes only: what the host reads from a hook, and what the vault and the remote hold afterwards.
"""
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest

import psutil

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from osk import conversation_capture, daemon_control, sync_status, update_txn, validate
from osk.vault import Vault

HOOKS = ENGINE / "scripts" / "hooks"
USER, PROJECT, VAULT_NAME, NOTE = "홍길동", "프로젝트", "보관함", "회의 기록.md"
MANIFEST = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">'
            b'<application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>'
            b'<activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">ko-KR</activeCodePage>'
            b'</windowsSettings></application></assembly>')
NO_WINDOW = 0x08000000
PYTHON = None       # the CP949 interpreter, built once for the module


def build_python(folder: Path) -> Path:
    """A virtual environment on this interpreter whose python.exe Windows starts in CP949. Children
    started through `sys.executable`, such as the hooks' worker, are CP949 too."""
    base, scripts, site = Path(sys.base_prefix), folder / "Scripts", folder / "Lib" / "site-packages"
    scripts.mkdir(parents=True)
    site.mkdir(parents=True)
    for source in (base / "python.exe", *base.glob("python3*.dll"), *base.glob("vcruntime*.dll")):
        shutil.copy2(source, scripts)
    (folder / "pyvenv.cfg").write_text(f"home = {base}\ninclude-system-site-packages = false\n", encoding="utf-8")
    (site / "deps.pth").write_text(f"import site; site.addsitedir({sysconfig.get_path('purelib')!a})\n",
                                   encoding="ascii")
    exe = scripts / "python.exe"
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    word, handle, pointer = ctypes.c_ushort, ctypes.c_void_p, ctypes.c_void_p
    k.BeginUpdateResourceW.restype = handle
    k.BeginUpdateResourceW.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    k.UpdateResourceW.argtypes = [handle, pointer, pointer, word, ctypes.c_char_p, ctypes.c_ulong]
    k.EndUpdateResourceW.argtypes = [handle, ctypes.c_int]
    update = k.BeginUpdateResourceW(str(exe), False)
    # RT_MANIFEST (24), resource 1, en-US: the slot of python.exe's own manifest.
    if not (update and k.UpdateResourceW(update, 24, 1, 1033, MANIFEST, len(MANIFEST))
            and k.EndUpdateResourceW(update, False)):
        raise ctypes.WinError(ctypes.get_last_error())
    return exe


def setUpModule():
    global PYTHON
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    unittest.addModuleCleanup(folder.cleanup)
    PYTHON = build_python(Path(folder.name).resolve() / "py")


def git(at: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(at), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, encoding="utf-8", check=True, creationflags=NO_WINDOW)
    return done.stdout.strip()


def settle(timeout: float = 60) -> None:
    """Wait for the detached workers. They run this module's own copy of python.exe, so no other process matches."""
    deadline = time.monotonic() + timeout
    while any(p.info["exe"] and Path(p.info["exe"]) == PYTHON for p in psutil.process_iter(["exe"])):
        if time.monotonic() > deadline:
            raise AssertionError("the hooks' worker did not finish")
        time.sleep(0.05)


class Device:
    """One user's folder with a vault and a repository, and the environment the host gives its hooks."""

    def __init__(self, case: unittest.TestCase, user: str, vault: str):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        case.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / user
        self.root = self.home / vault
        self.root.mkdir(parents=True)
        self.vault = Vault.open(self.root)
        validate.make_mini_vault(self.vault, self.root)
        git(self.root, "init", "-q", "-b", "main")
        kept = {k: v for k, v in os.environ.items()
                if k.upper() != "PATH"
                and not k.upper().startswith(("PYTHON", "OSK_", "CODEX", "CLAUDE", "KIRO", "ANTIGRAVITY"))}
        # No case may start the developer's own host CLI.
        path = [p for p in os.environ["PATH"].split(os.pathsep)
                if p and not any(shutil.which(cli, path=p) for cli in ("codex", "claude", "agy", "kiro", "kiro-cli"))]
        self.env = {**kept, "HOME": str(self.home), "USERPROFILE": str(self.home),
                    "APPDATA": str(self.home / "AppData/Roaming"), "LOCALAPPDATA": str(self.home / "AppData/Local"),
                    "CLAUDE_CONFIG_DIR": str(self.home / ".claude"), "CODEX_HOME": str(self.home / ".codex"),
                    "PATH": os.pathsep.join(path), "PYTHONPATH": str(ENGINE),
                    "PYTHONDONTWRITEBYTECODE": "1", "OSK_VAULT_ROOT": str(self.root), "OSK_UPDATE_CHECK": "0"}

    def run(self, *argv, stdin: bytes = b"") -> subprocess.CompletedProcess:
        return subprocess.run([str(PYTHON), *map(str, argv)], input=stdin, env=self.env, cwd=self.home,
                              capture_output=True, timeout=60, creationflags=NO_WINDOW)

    def synced(self, name: str = "remote.git") -> Path:
        """Connect the vault to a remote this device approved. Returns another device's clone."""
        remote, peer = self.home / name, self.home / "peer"
        (self.root / ".gitignore").write_text(".osk/\n", encoding="utf-8")
        (self.root / NOTE).write_text("처음\n", encoding="utf-8")
        self.commit(self.root)
        git(self.home, "init", "-q", "--bare", "-b", "main", str(remote))
        git(self.root, "remote", "add", "origin", str(remote))
        git(self.root, "push", "-q", "-u", "origin", "main")
        (self.root / ".osk").mkdir(exist_ok=True)
        (self.root / ".osk/sync-targets.json").write_text(
            json.dumps({"origin": str(remote), "push": [str(remote)]}), encoding="utf-8")
        git(self.home, "clone", "-q", str(remote), str(peer))
        return peer

    def commit(self, at: Path) -> None:
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("commit.gpgsign", "false"),
                           ("core.autocrlf", "false")):
            git(at, "config", key, value)
        git(at, "add", "-A")
        git(at, "commit", "-q", "-m", "노트")

    def sync(self) -> str:
        self.env["SYNC_ENABLED"] = "1"
        done = self.run(ENGINE / "sync_daemon.py", "--once")
        return (done.stdout + done.stderr).decode("utf-8", "replace")

    def repository(self, name: str) -> Path:
        repo = self.home / name
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        return repo

    def codex_turn(self, cwd: Path) -> dict:
        """Codex runs one turn in `cwd` and calls the three hooks. Returns the text each gave the host."""
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.transcript = self.home / ".codex/sessions/2026/12/22" / f"rollout-2026-12-22T00-00-00-{self.sid}.jsonl"
        self.transcript.parent.mkdir(parents=True)

        def row(kind, **payload):
            return {"timestamp": "2026-12-22T00:00:00Z", "type": kind, "payload": payload}
        rows = [row("session_meta", id=self.sid, cwd=str(cwd), originator="codex_cli", source="cli"),
                row("event_msg", type="task_started", turn_id="t1"),
                row("response_item", type="message", role="user", content=[{"type": "input_text", "text": "한글 질문"}]),
                row("event_msg", type="user_message", message="한글 질문"),
                row("response_item", type="message", role="assistant",
                    content=[{"type": "output_text", "text": "한글 답변"}]),
                row("event_msg", type="task_complete", turn_id="t1", last_agent_message="한글 답변")]
        self.transcript.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        common = {"session_id": self.sid, "transcript_path": str(self.transcript), "cwd": str(cwd), "turn_id": "t1"}
        out = {}
        for script, event in (("claude_session_start.py", {"hook_event_name": "SessionStart", "source": "startup"}),
                              ("claude_prompt_submit.py", {"hook_event_name": "UserPromptSubmit", "prompt": "한글 질문"}),
                              ("capture_stop.py", {"hook_event_name": "Stop", "last_assistant_message": "한글 답변"})):
            # Hosts write UTF-8 without \u escapes.
            done = self.run(HOOKS / script, stdin=json.dumps({**common, **event}, ensure_ascii=False).encode("utf-8"))
            shown = json.loads(done.stdout) if done.stdout else {}
            out[event["hook_event_name"]] = "".join((
                shown.get("hookSpecificOutput", {}).get("additionalContext", ""), shown.get("systemMessage", ""),
                done.stderr.decode("utf-8", "replace")))
        settle()
        return out


class Cp949Tests(unittest.TestCase):
    maxDiff = None

    def test_the_interpreter_and_its_children_use_cp949(self):
        # Without this, every other case could pass on a device that never had the problem.
        report = ("import ctypes,locale,sys; print(ctypes.windll.kernel32.GetACP(), locale.getpreferredencoding(False), "
                  "sys.flags.utf8_mode, sys.stdin.encoding, sys.stdin.errors)")
        child = f"import subprocess,sys; sys.stdout.buffer.write(subprocess.check_output([sys.executable,'-c',{report!r}]))"
        device = Device(self, "user", "vault")
        for code in (report, child):
            self.assertEqual(device.run("-c", code).stdout.split(), [b"949", b"cp949", b"0", b"cp949", b"surrogateescape"])

    def codex_turn_is_kept(self, user, project, workdir=lambda repo: repo):
        device = Device(self, user, "vault")
        out = device.codex_turn(workdir(device.repository(project)))
        with self.subTest("the chat starts under its project"):
            self.assertIn(f'session="{project}"', out["SessionStart"])
        with self.subTest("no hook reports a failure"):
            self.assertNotIn("diagnostic", out["UserPromptSubmit"])
            self.assertEqual(out["Stop"], "")
        with self.subTest("the reply is saved under that project"):
            seen = conversation_capture.status(device.vault, "codex", device.sid)
            self.assertEqual((seen["session"], seen["captured_rounds"], seen["capture_error"], seen["transcript_path"]),
                             (project, 1, None, str(device.transcript)))

    def test_ascii_paths(self):
        self.codex_turn_is_kept("user", "project")

    def test_korean_user_folder(self):
        self.codex_turn_is_kept(USER, "project")

    def test_korean_project_folder(self):
        self.codex_turn_is_kept("user", PROJECT)

    def test_linked_worktree_of_a_korean_project(self):
        def linked(repo):
            git(repo, "worktree", "add", "-q", str(repo.parent / "wt"))
            return repo.parent / "wt"
        self.codex_turn_is_kept("user", PROJECT, linked)

    def test_recovery_blocks_on_a_writer_but_not_an_idle_daemon(self):
        device = Device(self, "user", "vault")
        repo = device.repository("기록")  # UTF-8 bytes also decode as CP949, to a different path.
        wt = device.home / "linked"
        git(repo, "worktree", "add", "--detach", "-q", str(wt))
        vault = Vault.open(wt)
        target = wt / "메모🙂.txt"
        target.write_bytes(b"before")
        update_txn.txn_begin(vault, "test", "v7.0.1", [target.name])
        target.write_bytes(b"during")
        recover = (ENGINE / "scripts/recover.py", "--root", wt, "--apply")

        with daemon_control.exclusive(daemon_control.sync_lock_path(vault), "writer"):
            blocked = device.run(*recover)
            self.assertEqual(blocked.returncode, 2, blocked.stderr)
            self.assertEqual(target.read_bytes(), b"during")
            self.assertTrue(vault.update_manifest.exists())

        with daemon_control.exclusive(sync_status.lock_path(wt), "daemon"):
            done = device.run(*recover)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["files"], [target.name])
            self.assertEqual(target.read_bytes(), b"before")
            self.assertFalse(vault.update_manifest.exists())

    def test_antigravity_review_may_read_its_tool_schemas(self):
        for user in ("user", USER):
            with self.subTest(user=user):
                device = Device(self, user, "vault")
                schema = device.home / ".gemini/antigravity-cli/mcp/osk-system/search.json"
                schema.parent.mkdir(parents=True)
                schema.write_text("{}", encoding="utf-8")
                call = {"toolCall": {"name": "read_file", "args": {"Path": str(schema)}}}
                done = device.run(HOOKS / "agy_fork_gate.py", stdin=json.dumps(call, ensure_ascii=False).encode("utf-8"))
                self.assertEqual(json.loads(done.stdout), {"decision": "auto_approve"})

    def test_sync_sends_and_receives_korean_notes(self):
        for user, name in (("user", "vault"), (USER, VAULT_NAME)):
            with self.subTest(user=user, vault=name):
                device = Device(self, user, name)
                peer = device.synced()
                (peer / "받은 노트.md").write_text("다른 기기", encoding="utf-8")
                device.commit(peer)
                git(peer, "push", "-q")
                (device.root / "보낼 노트.md").write_text("이 기기", encoding="utf-8")
                log = device.sync()
                self.assertTrue((device.root / "받은 노트.md").is_file(), log)
                git(peer, "pull", "-q")
                self.assertTrue((peer / "보낼 노트.md").is_file(), log)

    def test_sync_undoes_a_conflicting_pull_of_a_korean_note(self):
        device = Device(self, "user", "vault")
        peer = device.synced()
        (peer / NOTE).write_text("다른 기기\n", encoding="utf-8")
        device.commit(peer)
        git(peer, "push", "-q")
        (device.root / NOTE).write_text("이 기기\n", encoding="utf-8")
        log = device.sync()
        self.assertEqual((device.root / NOTE).read_text(encoding="utf-8"), "이 기기\n", log)
        self.assertFalse((device.root / ".git/rebase-merge").exists(), log)

    def test_sync_never_commits_conflict_markers_in_a_korean_note(self):
        device = Device(self, "user", "vault")
        device.synced()
        (device.root / NOTE).write_text("보관한 것\n", encoding="utf-8")
        git(device.root, "stash", "-q")
        (device.root / NOTE).write_text("커밋한 것\n", encoding="utf-8")
        device.commit(device.root)
        with self.assertRaises(subprocess.CalledProcessError):      # the user's own command stops on the conflict
            git(device.root, "stash", "pop")
        log = device.sync()
        self.assertEqual(git(device.root, "show", f"HEAD:{NOTE}"), "커밋한 것", log)

    def test_sync_to_a_korean_remote_still_skips_a_leftover_workflow(self):
        # Vaults from old releases hold the canonical CI file. Sync marks its commits so it never runs.
        device = Device(self, "user", "vault")
        peer = device.synced("원격.git")
        workflow = device.root / ".github/workflows/ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("run: python _governance/_engine/tests/test_regression.py\n", encoding="utf-8")
        log = device.sync()
        git(peer, "pull", "-q")
        self.assertIn("[skip ci]", git(peer, "log", "-1", "--format=%s"), log)

    def test_graph_setup_reports_the_applied_change(self):
        device = Device(self, "user", "메모🙂")
        done = device.run(ENGINE / "scripts/configure_obsidian_graph.py", "--vault-root", device.root, "--apply")
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        graph = device.root / ".obsidian/graph.json"
        self.assertTrue(report["applied"])
        self.assertEqual(Path(report["path"]), graph)
        self.assertEqual(json.loads(graph.read_bytes())["search"], report["after_search"])

    def test_sync_setup_accepts_a_korean_repository_root(self):
        device = Device(self, "user", "기록")
        device.commit(device.root)
        done = device.run("-c", "import json; from osk import setup; from osk.vault import Vault; "
                          "print(json.dumps(setup._sync_checks(Vault.open())[2]))")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), [])

    def test_update_check_ignores_a_korean_tag(self):
        device = Device(self, "user", "vault")
        repo = device.repository("upstream")
        git(repo, "tag", "v7.0.0")
        git(repo, "tag", "한글")
        config = device.root / ".osk/config.json"
        config.parent.mkdir(exist_ok=True)
        config.write_text(json.dumps({"upstream": {"url": str(repo)}}), encoding="utf-8")
        done = device.run("-m", "osk.update", "--check")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["latest"], "v7.0.0")

    def test_publish_and_release_keep_korean_file_names(self):
        device = Device(self, "user", "vault")
        public = device.repository("public")
        (public / "기록.md").write_bytes(b"unchanged")
        device.commit(public)
        done = device.run("-c", """
import json, sys
from pathlib import Path
from osk import publish, release
root = Path(sys.argv[1])
items = [(p, p.name) for p in root.glob("*.md")]
plan = publish.plan(root, {"skel": [], "keep": []}, items)
print(json.dumps([plan["remove"], release.tracked_files(root)]))
""", public)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), [[], ["기록.md"]])

    def test_command_output_reaches_a_pipe_as_utf8(self):
        # An agent runs these commands and reads the pipe.
        device = Device(self, "user", "vault")
        for command in (("osk.cli", "--help"), ("osk.cli", "validate"), ("osk.validate",)):
            with self.subTest(command=command):
                done = device.run("-m", *command)
                self.assertNotIn(b"UnicodeEncodeError", done.stderr)
                self.assertTrue(done.stdout.decode("utf-8"))
        # Progress and errors, such as the notice that an update was applied, go to stderr.
        self.assertIn("없는명령", device.run("-m", "osk.cli", "없는명령").stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    if os.name != "nt" or sys.getwindowsversion().build < 22000:
        print("SKIP: a per-process CP949 code page needs Windows 11 or Windows Server 2025")
        raise SystemExit(77)
    unittest.main()
