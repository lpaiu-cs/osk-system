"""Validate a replacement sync worker against a disposable installation."""
import private_tmp  # noqa: F401
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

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
        with patch.object(sync_daemon, "_once_locked") as mutate:
            self.assertIn("updated engine", sync_daemon._apply(self.root)[0])
            mutate.assert_not_called()
        with patch.object(sync_daemon, "_once", side_effect=OSError("busy")):
            result = sync_daemon.once(self.root, report_errors=True)
            self.assertEqual("Failed — OSError: busy", result)
            self.assertEqual(sync_status.last(self.root)["status"], result)
            self.assertIsNone(sync_status.trouble(self.root))
            with self.assertRaises(OSError):
                sync_daemon.once(self.root)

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
