"""Only combine links produced by independent writes to the same unchanged hub."""
import private_tmp  # noqa: F401
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from sync_roundtrip import ENGINE, git
import vault_sync
from osk import contract, validate, write
from osk.vault import Vault


class HubMergeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.remote, self.a, self.b = (self.temp / name for name in ("origin.git", "sender", "receiver"))
        git(self.temp, "init", "-qb", "main", "--bare", str(self.remote))
        name = unicodedata.normalize("NFD", "한글")
        self.space = f"00_Scope/{name}"
        self.hub = Path(self.space) / (name + ".md")
        for repo in (self.a, self.b):
            git(self.temp, "clone", "-q", "-c", "core.precomposeunicode=false", str(self.remote), str(repo))
            git(repo, "config", "user.name", "fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            if repo == self.a:
                validate.make_mini_vault(Vault.open(repo), repo)
                (repo / ".gitignore").write_bytes(b".osk/\n")
                shutil.copyfile(ENGINE.parents[1] / ".gitattributes", repo / ".gitattributes")
                (repo / self.space).mkdir()
                self.create(repo, name)
                self.create(repo, "원본")
                (repo / "other.txt").write_bytes(b"base\n")
                self.commit(repo)
                git(repo, "push", "-qu", "origin", "main")
        self.first = self.create(self.a, "추가1")
        self.second = self.create(self.b, "추가2")

    def create(self, repo, title):
        result = write.create_node(Vault.open(repo), title, "요약", f"본문 {title}", "fable-5", space=self.space)
        self.assertTrue(result["ok"])
        self.assertNotIn("placement_error", result)
        return result["id"]

    def commit(self, repo):
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "sync fixture")

    def change(self, path, before, after):
        data = path.read_bytes()
        self.assertIn(before.encode(), data)
        path.write_bytes(data.replace(before.encode(), after.encode()))

    def replay(self, expected="conflict"):
        self.commit(self.a)
        self.commit(self.b)
        git(self.a, "push", "-q", "origin", "main")
        before = git(self.b, "rev-parse", "HEAD")
        with vault_sync.fetch_snapshot(self.b) as (snapshot, status, detail):
            self.assertEqual(status, "ok", detail)
            _, status, detail = vault_sync.rebase_snapshot(self.b, snapshot)
        self.assertEqual(status, expected, detail)
        self.assertEqual(git(self.remote, "rev-parse", "main"), git(self.a, "rev-parse", "HEAD"))
        if expected == "error":
            self.assertTrue(vault_sync.in_progress(self.b, 5))
            self.assertIn("manual intervention required", detail)
            return detail
        self.assertIsNone(vault_sync.in_progress(self.b, 5))
        self.assertFalse(git(self.b, "status", "--porcelain"))
        if expected == "conflict":
            self.assertEqual(git(self.b, "rev-parse", "HEAD"), before)
        return detail

    def test_disjoint_additions_preserve_both_bodies_and_latest_stamp(self):
        self.create(self.a, "추가3")
        stamp = "2099-12-31 12:00 (KST)"
        self.change(self.a / self.hub, 'updated: "' + contract.parse(self.a / self.hub).meta["updated"],
                    'updated: "' + stamp)
        self.assertIn("Joined disjoint new hub links", self.replay("ok"))
        node = contract.parse(self.b / self.hub)
        self.assertEqual(node.wikilinks(), ["원본", "추가1", "추가3", "추가2"])
        self.assertEqual(node.meta["updated"], stamp)
        self.assertEqual(contract.parse(self.b / self.space / "추가1.md").id, self.first)
        self.assertEqual(contract.parse(self.b / self.space / "추가2.md").id, self.second)

    def test_checkout_with_crlf_conflict_markers(self):
        git(self.b, "config", "core.autocrlf", "true")
        (self.b / ".git/info/attributes").write_bytes(b"*.md text eol=crlf\n")
        self.assertIn("Joined disjoint new hub links", self.replay("ok"))
        self.assertEqual(contract.parse(self.b / self.hub).wikilinks(), ["원본", "추가1", "추가2"])

    def stamp(self, repo, value):
        path = repo / self.hub
        self.change(path, 'updated: "' + contract.parse(path).meta["updated"], 'updated: "' + value)

    def sync(self, repo):
        with vault_sync.fetch_snapshot(repo) as (snapshot, status, detail):
            self.assertEqual(status, "ok", detail)
            _, status, detail = vault_sync.rebase_snapshot(repo, snapshot)
        self.assertEqual(status, "ok", detail)
        git(repo, "push", "-q", "origin", "main")
        return contract.parse(repo / self.hub)

    def test_two_offline_commits_around_a_peer_note_then_the_peer_continues(self):
        # The daemon commits every cycle, so one offline device can replay several hub edits.
        self.stamp(self.b, "2099-01-01 10:00 (KST)")
        self.commit(self.b)
        self.create(self.b, "추가4")
        self.stamp(self.b, "2099-01-01 10:20 (KST)")
        self.commit(self.b)
        self.stamp(self.a, "2099-01-01 10:10 (KST)")
        self.commit(self.a)
        git(self.a, "push", "-q", "origin", "main")
        node = self.sync(self.b)
        self.assertEqual(node.wikilinks(), ["원본", "추가1", "추가2", "추가4"])
        self.assertEqual(node.meta["updated"], "2099-01-01 10:20 (KST)")
        # A has not received that merge yet and appends after its own earlier note.
        self.create(self.a, "추가5")
        self.stamp(self.a, "2099-01-01 10:30 (KST)")
        self.commit(self.a)
        self.assertEqual(self.sync(self.a).wikilinks(), ["원본", "추가1", "추가2", "추가4", "추가5"])

    def test_upstream_moves_an_existing_link(self):
        path = self.a / self.hub
        body = path.read_text(encoding="utf-8")
        path.write_bytes(body.replace("- [[원본]]\n\n- [[추가1]]", "- [[추가1]]\n\n설명\n\n- [[원본]]").encode())
        self.assertIn("설명", path.read_text(encoding="utf-8"))
        # Different stamps make Git report a conflict instead of merging the separate hunks itself.
        self.stamp(self.a, "2099-01-01 10:00 (KST)")
        self.stamp(self.b, "2099-01-01 10:05 (KST)")
        self.replay()

    def test_git_without_a_recorded_conflict_result_aborts(self):
        run = vault_sync.run_git

        def old_git(root, args, *rest, **kwargs):
            if any(a.startswith("AUTO_MERGE:") for a in args):
                return subprocess.CompletedProcess(args, 128, b"", b"fatal: not a valid object name")
            return run(root, args, *rest, **kwargs)

        with patch.object(vault_sync, "run_git", old_git):
            self.replay()

    def save_during_rebase(self, command):
        run = vault_sync.run_git
        hub = self.b / self.hub
        marker = "\n외부 편집\n".encode()

        def edit(root, args, *rest, **kwargs):
            if command in args:
                hub.write_bytes(hub.read_bytes() + marker)
            return run(root, args, *rest, **kwargs)

        with patch.object(vault_sync, "run_git", edit):
            self.replay("error")
        self.assertTrue(hub.read_bytes().endswith(marker))

    def test_editor_saves_before_first_hub_read(self):
        self.save_during_rebase("-u")

    def test_editor_saves_before_staging(self):
        self.save_during_rebase("add")

    def test_editor_saves_after_staging(self):
        self.save_during_rebase(":0:" + self.hub.as_posix())

    def test_editor_saves_before_continue(self):
        self.save_during_rebase("--continue")

    def test_hub_body_edited(self):
        self.change(self.a / self.hub, "본문", "새 본문")
        self.replay()

    def test_existing_link_edited(self):
        self.change(self.b / self.hub, "[[원본]]", "[[수정]]")
        self.replay()

    def test_hub_identity_changed(self):
        path = self.a / self.hub
        old = contract.parse(path).id
        self.change(path, old, old[:7] + "aaaa-bbbbbbbb")
        self.replay()

    def test_new_link_has_another_target_outside_folder(self):
        other = write.create_node(Vault.open(self.a), "추가2", "요약", "외부", "fable-5", space="00_Scope/W1")
        self.assertTrue(other["ok"])
        self.replay()

    def test_child_identity_duplicated(self):
        self.change(self.b / self.space / "추가2.md", self.second, self.first)
        self.replay()

    def test_missing_new_child(self):
        (self.a / self.space / "추가1.md").unlink()
        self.replay()

    def test_other_conflict(self):
        for repo in (self.a, self.b):
            (repo / "other.txt").write_bytes(repo.name.encode())
        self.replay()


if __name__ == "__main__":
    unittest.main()
