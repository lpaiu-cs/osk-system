"""Validate a replacement sync worker against a disposable installation."""
import private_tmp  # noqa: F401
import itertools
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync_daemon
import sync_worker as worker
from osk import approvals, core, env_boot, epoch, region_tree, sync_status, update_state
from osk.vault import Vault


class ReloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        self.vault = Vault.open(self.root)
        self.engine = self.root / "_governance/_engine"
        (self.engine / "osk").mkdir(parents=True)
        self.enterContext(patch.object(epoch, "ENGINE_ROOT", self.engine))
        self.journal = update_state.journal_path(self.vault)
        files = ["sync_daemon.py", "osk/helper.py", "requirements.txt", "constraints.txt"]
        for name in files:
            path = self.engine / name
            path.write_bytes(b"# fixture\n")
            core.ledger_append(self.journal, dict(kind="apply", txn="fixture", hash=core.sha256_file(path),
                                                  path=path.relative_to(self.root).as_posix()))
        self.pending = self.journal.read_bytes()
        core.ledger_append(self.journal, dict(kind="done", txn="fixture", version="v7.2.0",
                                              attest="sha256:" + "a" * 64))
        self.approve()
        worker._check_release(self.vault)

    def approve(self):
        tree = region_tree.working_tree_hash(self.vault, "_governance")
        core.ledger_append(approvals.ledger_path(self.vault),
                           dict(kind="approve", region="_governance", accepted=tree))

    def reject(self):
        with self.assertRaises(RuntimeError):
            worker._check_release(self.vault)

    def test_requires_approval_and_completed_journal(self):
        for done in ({}, {"version": "v7.2.0"}, {"attest": "sha256:" + "a" * 64}):
            with self.subTest(done=done):
                self.journal.write_bytes(self.pending)
                if done:
                    core.ledger_append(self.journal, dict(kind="done", txn="fixture", **done))
                self.reject()

    def test_pending_install_or_merge(self):
        for marker in (self.vault.update_manifest, self.root / ".git/MERGE_HEAD"):
            marker.parent.mkdir(exist_ok=True, parents=True)
            marker.touch()
            self.reject()
            marker.unlink()

    def test_unapproved_tree(self):
        ledger = approvals.ledger_path(self.vault)
        original = ledger.read_bytes()
        ledger.unlink()
        self.reject()
        ledger.write_bytes(original)
        (self.engine / "local.txt").write_bytes(b"local change")
        self.reject()

    def test_approval_cannot_replace_evidence_of_installation(self):
        for name in ("osk/helper.py", "extra.py", "extra.pyd", "requirements.txt", "sync_daemon.py"):
            with self.subTest(name=name):
                path = self.engine / name
                before = path.read_bytes() if path.exists() else None
                path.write_bytes(b"# local replacement\n")
                self.approve()
                self.reject()
                path.unlink()
                if before is not None:
                    self.approve()
                    self.reject()
                    path.write_bytes(before)
                self.approve()
                worker._check_release(self.vault)

    def test_unlisted_link_cannot_supply_an_import(self):
        try:
            (self.engine / "linked.py").symlink_to(self.engine / "sync_daemon.py")
        except OSError as exc:
            self.skipTest(f"Links unavailable: {exc}")
        self.reject()

    def test_worker_must_load_the_requested_revision(self):
        rev = epoch.on_disk()
        with patch.object(worker, "_START_SPECS", worker._specs()), patch.object(worker, "Worker") as factory:
            def wrong_revision(command, env, events):
                events.put((factory.return_value, {"ready": rev + "-other"}))
                return factory.return_value

            factory.side_effect = wrong_revision
            with self.assertRaisesRegex(RuntimeError, "expected engine"):
                worker.Replacement(self.vault, rev)
            factory.return_value.send.assert_not_called()
            factory.return_value.close.assert_called_once()

    def test_stale_retry_cannot_write_and_git_errors_keep_their_grace_period(self):
        with patch.object(sync_daemon.vault_sync, "commit_local") as mutate:
            self.assertIn("updated engine", sync_daemon._apply(self.root)[0])
            mutate.assert_not_called()
        with patch.object(sync_daemon, "_once", side_effect=OSError("busy")):
            result = sync_daemon.once(self.root, report_errors=True)
            self.assertEqual("Failed — OSError: busy", result)
            self.assertEqual(sync_status.last(self.root)["status"], result)
            self.assertIsNone(sync_status.trouble(self.root))
            with self.assertRaises(OSError):
                sync_daemon.once(self.root)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def serve_from_another_branch(self, loaded):
        """One interval of the resident daemon, started on a clean branch with another engine."""
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            self.git("config", key, value)      # the daemon commits here too, and a checkout must keep the bytes
        self.git("add", "-A")
        self.git("commit", "-qm", "main engine")
        main = epoch.on_disk()
        self.git("switch", "-qc", "other")
        (self.engine / "osk/helper.py").write_bytes(b"# engine of another branch\n")
        self.git("commit", "-qam", "other engine")
        self.assertNotEqual(main, epoch.on_disk())

        def stop(_seconds):
            sync_daemon._stop = True

        handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in handlers.items()])
        self.addCleanup(setattr, sync_daemon, "_stop", False)
        with (patch.object(epoch, "_LOADED", loaded or main), patch.object(sys, "argv", ["sync_daemon.py"]),
              patch.dict(os.environ, {"SYNC_ENABLED": "1", "OSK_VAULT_ROOT": str(self.root)}),
              # Replace only the daemon's clock: on POSIX, subprocess also calls time.sleep while it waits for git.
              patch.object(sync_daemon, "time", Mock(wraps=time, sleep=stop)),
              patch.object(worker, "Replacement") as replacement):
            replacement.return_value.revision = main
            replacement.return_value.cycle.return_value = "ok"
            sync_daemon.main()
        self.assertEqual("main", self.git("branch", "--show-current"))
        return main, replacement

    def test_daemon_returns_from_another_branch_before_judging_the_engine(self):
        _main, replacement = self.serve_from_another_branch(None)
        replacement.assert_not_called()       # main still holds the engine this process loaded
        self.assertTrue(sync_status.last(self.root)["status"].startswith("ok"))

    def test_daemon_replaces_itself_with_the_engine_of_main(self):
        main, replacement = self.serve_from_another_branch("0" * 12)
        self.assertEqual(main, replacement.call_args.args[1])
        replacement.return_value.cycle.assert_called_once()
        self.assertEqual("main engine", self.git("log", "-1", "--format=%s"))     # the old engine wrote nothing

    def test_a_running_cycle_is_never_cut_short(self):
        # The worker holds this device's .osk/ bytes in memory during a rebase. Killing it loses them.
        replacement = worker.Replacement.__new__(worker.Replacement)
        replacement.revision, replacement.events = "r", queue.Queue()
        with patch.object(replacement, "child", create=True) as child, \
                patch("time.monotonic", side_effect=itertools.count(0, 3600)):
            threading.Timer(2.5, replacement.events.put, [(child, {"status": "ok"})]).start()
            self.assertEqual("ok", replacement.cycle())

    @unittest.skipIf(os.name == "nt", "Windows has no SIGTERM to deliver")
    def test_worker_finishes_its_cycle_after_sigterm(self):
        # systemd signals every process of the service, not only the supervisor.
        code = ("import sys, time; sys.path.insert(0, sys.argv.pop(1)); import sync_daemon, sync_worker\n"
                "sync_worker.check_parent = lambda root: None\n"
                "def once(root, report_errors):\n"
                "    print('started', file=sys.stderr, flush=True); time.sleep(2); return 'ok'\n"
                "sync_daemon.once = once; sync_daemon.main()\n")
        with subprocess.Popen([sys.executable, "-B", "-c", code, str(Path(sync_daemon.__file__).parent), "--worker"],
                              env={**os.environ, "SYNC_ENABLED": "1", "OSK_VAULT_ROOT": str(self.root)}, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            revision = json.loads(child.stdout.readline())["ready"]
            child.stdin.write(json.dumps({"cycle": revision}) + "\n")
            child.stdin.flush()
            while "started" not in (line := child.stderr.readline()):
                self.assertTrue(line, "The worker stopped before its cycle")
            child.send_signal(signal.SIGTERM)
            self.assertEqual({"status": "ok"}, json.loads(child.stdout.readline() or "{}"))
            child.stdin.close()
            self.assertEqual(0, child.wait(timeout=20))

    def test_environment_evidence(self):
        original = {name: core.sha256_file(self.engine / name) for name in ("requirements.txt", "constraints.txt")}
        self.enterContext(patch.object(worker, "_START_SPECS", original))
        self.assertTrue(worker._python(self.root))
        (self.engine / "constraints.txt").write_bytes(b"# new requirements\n")
        with self.assertRaises(RuntimeError):
            worker._python(self.root)
        receipt = self.root / ".venv" / env_boot.RECEIPT
        receipt.parent.mkdir()
        receipt.write_text(json.dumps({"specs": original}), encoding="utf-8")
        with self.assertRaises(RuntimeError):
            worker._python(self.root)
        receipt.write_text(json.dumps({"specs": worker._specs()}), encoding="utf-8")
        self.assertTrue(worker._python(self.root))


if __name__ == "__main__":
    unittest.main()
