"""Exercise the actual growth, distillation, recheck and ACK paths on a small profile."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fixed_engine  # noqa: F401
from lock_probe import transcript_opens
from osk import (contract, conversation_capture, conversation_cite, conversation_review, core, display, distillation, graph, growth,
                 growth_ledger, growth_plan, growth_reviews, integration, person_review, person_setup,
                 person_synthesis, provenance, raw, rechecks, search, update_state, validate, write)
from osk.vault import Vault


class Defaults(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.v = v = Vault.open(Path(home.name) / "test")
        validate.make_mini_vault(v, v.root)
        self.folder = v.root / v.person / person_review.PROFILE
        self.space = self.folder.relative_to(v.root).as_posix()
        self.job = dict(key="scope-review-sample", pending_refs=["native:claude:lunch:u1"])

    def test_worker_overview_keeps_placement_without_calculating_global_rechecks(self):
        import mcp_server as server
        write.set_primary(self.v, "review-project", "W1")
        idx = graph.Index(self.v)
        with (mock.patch.object(server, "_vault", return_value=self.v),
              mock.patch.object(server, "_idx", return_value=idx),
              mock.patch.object(server, "_fingerprint", "same"),
              mock.patch.object(server.update_check, "ensure_fresh"),
              mock.patch.object(rechecks, "report", return_value={"count": 3}) as report):
            with mock.patch.object(server, "_growth_worker", True):
                worker = server.overview(session="review-project")
                report.assert_not_called()
                self.assertNotIn("rechecks", worker)
            with mock.patch.object(server, "_growth_worker", False):
                normal = server.overview(session="review-project")
                self.assertEqual(normal["rechecks"], {"count": 3})
                self.assertEqual(server.overview()["rechecks"], normal["rechecks"])
                report.assert_called_once()
            self.assertEqual(worker["session_scope"], "W1")
            self.assertTrue(worker["hub_tree"])
            for key in ("clusters", "open_cases", "bindings", "session_scope", "hub_tree"):
                self.assertEqual(worker[key], normal[key])

    def prepare(self, **plan):
        with core.mutation_lock(self.v):
            plan = plan or {"scope_jobs": [self.job]}
            since = person_setup.assign_refs(self.v, plan.get("scope_jobs", []))
            return person_setup.prepare_locked(self.v, plan, since)

    def worker(self, key):
        # Restoring os.environ in place drops empty Git config values on Windows.
        env = {**os.environ, person_review.ENV: key,
               person_review.REFS_ENV: json.dumps(person_setup.source_bindings(self.v, self.job))}
        return mock.patch.object(os, "environ", env)

    def test_only_real_eligible_work_starts_review(self):
        v = self.v
        display.configure(v, language="ko")
        self.assertFalse(self.prepare(scope_jobs=[]))
        self.assertFalse(self.prepare(scope_jobs=[self.job, self.job]))
        self.assertFalse(self.prepare(scope_jobs=[dict(self.job, capture_error="missing")]))
        self.assertFalse(self.prepare(scope_jobs=[self.job], candidates=[{"key": "other"}]))
        growth_plan.plan(v, 1)
        search.Searcher(v).work_search("lunch")
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.prepare(), self.job["key"])
        law = person_review.law_path(v)
        self.assertTrue(person_review.active_profile(v))
        original = law.read_bytes()
        self.assertIn("[[User Profile-law]]", (self.folder / "User Profile.md").read_text("utf8"))
        self.assertIn("하나의 글에는 하나의 해석.", contract.parse(law).body)
        self.assertIn("## 등기\n\n위임 없음.", contract.parse(law).body)
        self.assertTrue(self.prepare())
        self.assertEqual(law.read_bytes(), original)
        write.update_node(v, law.stem, old_text="## 금지", new_text="## 금지\n\n여행 제외")
        changed = law.read_bytes()
        self.assertTrue(self.prepare())
        self.assertEqual(law.read_bytes(), changed)

    def test_new_profile_keeps_its_language_and_restart_boundary(self):
        from osk import organization
        v = self.v
        display.configure(v, language="en")
        self.assertTrue(self.prepare())
        folder = v.root / v.person / "User Profile"
        hub, law = folder / "User Profile.md", folder / "User Profile-law.md"
        self.assertEqual(person_review.law_path(v), law)
        self.assertEqual(contract.parse(hub).wikilinks(), ["User Profile-law"])
        self.assertIn("## Delegation\n\nNone.", contract.parse(law).body)
        self.assertNotRegex(hub.read_text("utf8") + law.read_text("utf8"), "[가-힣]")
        self.assertIn('read_node("User Profile-law")', person_synthesis.guidance(v))
        self.assertIn(self.space, person_review.organization_guidance(v))
        self.assertEqual(organization.scope_path(v, self.space), folder)
        original = law.read_bytes()
        display.configure(v, language="ko")
        self.assertTrue(self.prepare())
        self.assertEqual(law.read_bytes(), original)
        write.update_node(v, law.stem, old_text="Active · Profile review", new_text="Stopped")
        self.assertFalse(self.prepare())
        now = "2026-12-25T10:00:00+09:00"
        with mock.patch.object(core, "now_iso", return_value=now):
            write.update_node(v, law.stem, old_text="Stopped", new_text="Active · Profile review")
        self.assertEqual(person_setup.review_start(v), now)
        self.assertIn("Review start · " + now, contract.parse(law).body)
        self.assertFalse((folder.parent / "사용자상").exists())

    def test_existing_korean_profile_is_never_replaced(self):
        v = self.v
        display.configure(v, language="en")
        old = v.root / v.person / "사용자상"
        old.mkdir()
        space = f"{v.person}/사용자상"
        write.create_node(v, "사용자상", "기존 목차", "# 사용자상", "agent", space=space)
        self.assertFalse(self.prepare())    # Existing writing without a statute.
        write.create_node(v, "사용자상-law", "제외 유지", "활성 선언 · 사용자상 검토\n\n여행 제외", "agent", space=space)
        law = old / "사용자상-law.md"
        before = {f: f.read_bytes() for f in old.glob("*.md")}
        self.assertTrue(self.prepare())
        self.assertIn('read_node("사용자상-law")', person_review.guidance(v))
        self.assertIn(space, person_review.organization_guidance(v))
        self.assertEqual({f: f.read_bytes() for f in old.glob("*.md")}, before)
        write.update_node(v, law.stem, old_text="활성 선언 · 사용자상 검토", new_text="중지")
        self.assertFalse(self.prepare())
        self.assertFalse(self.folder.exists())
        # A second device syncing a new profile cannot restart the stopped one.
        self.folder.mkdir()
        write.create_node(v, "User Profile", "New", "# User Profile", "agent", space=self.space)
        write.create_node(v, "User Profile-law", "Rules", "Active · Profile review", "agent", space=self.space)
        self.assertEqual(person_review.law_path(v), law)
        self.assertFalse(self.prepare())
        self.assertFalse(person_review.active_profile(v))

    def test_interrupted_default_resumes_at_the_missing_step(self):
        hub = self.folder / "User Profile.md"
        law = self.folder / "User Profile-law.md"
        create = write.create_node_locked
        def interrupt(vault, name, *args, **kwargs):
            if name == law.stem:
                raise OSError("interrupted before statute")
            return create(vault, name, *args, **kwargs)
        with mock.patch.object(write, "create_node_locked", interrupt):
            self.assertFalse(self.prepare())
        hub_id = contract.parse(hub).id
        self.assertFalse(law.exists())
        display.configure(self.v, language="ko")
        with mock.patch.object(write, "update_node_locked", side_effect=OSError("interrupted before link")):
            self.assertFalse(self.prepare())
        self.assertEqual(contract.parse(hub).id, hub_id)
        statute = law.read_bytes()
        self.assertTrue(self.prepare())
        self.assertEqual(contract.parse(hub).id, hub_id)
        self.assertEqual(contract.parse(hub).body.count("[[User Profile-law]]"), 1)
        self.assertIn("## Duties", contract.parse(law).body)
        self.assertEqual(law.read_bytes(), statute)

    def test_worker_start_reads_the_transcript_outside_the_write_lock(self):
        v = self.v
        turn, path = str(uuid.uuid4()), v.root / "lunch.jsonl"
        at = "2026-12-21T10:00:00Z"
        path.write_text("".join(json.dumps(dict(r, sessionId="lunch", timestamp=at)) + "\n" for r in (
            dict(type="user", uuid=turn, message=dict(role="user", content="Stew")),
            dict(type="assistant", uuid=str(uuid.uuid4()), message=dict(
                role="assistant", id="a", stop_reason="end_turn", content=[dict(type="text", text="OK")])))), "utf8")
        conversation_capture.capture(v, "claude", "lunch", str(path), "lunch", space=f"{v.scope}/W1")
        with transcript_opens(v) as opens, mock.patch.object(growth, "_launch", side_effect=InterruptedError) as launch:
            with self.assertRaises(InterruptedError):
                growth.run(v, [sys.executable, "-c", "pass"], limit=1, queues=["scope_jobs"], capture=False)
        env = launch.call_args.args[3]
        self.assertEqual(json.loads(env[person_review.REFS_ENV]),
                         {f"native:claude:lunch:{turn}": core.sha256_bytes(b"Stew")})
        self.assertTrue(opens)
        self.assertNotIn(True, opens)

    def test_a_restart_while_the_turns_are_chosen_drops_the_profile_review(self):
        # The turns are chosen before the write lock. A restart in between excludes what was said before it.
        v = self.v
        self.assertTrue(self.prepare())
        law, active = person_review.law_path(v).stem, person_review.EN_DECLARATION
        since = person_setup.assign_refs(v, [self.job])
        self.assertTrue(self.job["person_refs"])
        write.update_node(v, law, old_text=active, new_text="Stopped")
        write.update_node(v, law, old_text="Stopped", new_text=active)
        with core.mutation_lock(v):
            self.assertEqual(person_setup.prepare_locked(v, {"scope_jobs": [self.job]}, since), "")
            self.assertEqual(person_setup.prepare_locked(v, {"scope_jobs": [self.job]}, person_setup.review_start(v)),
                             self.job["key"])

    def test_corrected_profile_citation_survives_transcript_loss(self):
        v = self.v
        path = v.root / "lunch.jsonl"
        rows = []
        for i, text in enumerate(("Stew", "Monday")):
            for role in ("user", "assistant"):
                msg = dict(role=role, content=text)
                if role == "assistant":
                    msg.update(id=f"a{i}", stop_reason="end_turn", content=[dict(type="text", text="OK")])
                rows.append(dict(sessionId="lunch", type=role, uuid=f"{role}-{i}", message=msg,
                                 timestamp=f"2026-12-21T10:0{i}:00Z"))
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf8")
        conversation_capture.capture(v, "claude", "lunch", str(path), "lunch", space=f"{v.scope}/W1")
        self.job = integration.prompt(v, "claude", "lunch", include_organization=False)
        key = self.prepare()
        meal, work = [conversation_cite.cite(v, "claude/lunch", turn=f"user-{i}") for i in range(2)]
        with self.worker(key):
            for title, citation, space in [("Lunch", meal, self.space), ("Deadline", work, f"{v.scope}/W1")]:
                distillation.create_node(v, dict(key=key + ":" + title, sources=[citation["round_ref"]]),
                                         title=title, summary=title, body="Stew" if title == "Lunch" else "Monday",
                                         drafter="agent", space=space)
        conversation_review.acknowledge(v, "claude", "lunch", self.job["through"], "preserved", "kept",
                                        [{"key": key + ":Lunch"}, {"key": key + ":Deadline"}])
        record = v.root / meal["path"]
        record.write_bytes(record.read_bytes().replace(b"Stew", b"Pasta").replace(b"Monday", b"Tuesday"))
        conversation_review.reopen(v, "claude", "lunch", [meal["round_ref"], work["round_ref"]], "correction")
        self.job = integration.prompt(v, "claude", "lunch", include_organization=False)
        self.assertTrue(self.prepare())
        self.assertEqual(self.job["person_refs"], [meal["round_ref"]])
        plan = {"scope_jobs": [self.job]}
        self.assertIsNone(growth._short_dialogue(v, plan))
        self.assertNotIn(growth._TURNS_ENDED, growth.prompt(v, plan))
        resumed = dict(self.job, repair={"resumed": True, "corrected": self.job["pending_refs"]})
        self.assertTrue(self.prepare(scope_jobs=[resumed]))
        self.assertEqual(resumed["person_refs"], self.job["pending_refs"])
        path.unlink()
        self.assertFalse(self.prepare(scope_jobs=[dict(resumed, capture_error="missing")]))
        # Daily capture still reports the missing transcript. It cannot invalidate a stored correction.
        with mock.patch.object(os, "environ", {**os.environ, "CLAUDE_CONFIG_DIR": str(v.root / "offline")}):
            [self.job] = integration.catchup(v, limit=1)["jobs"]
        self.assertTrue(self.job["capture_error"])
        key = self.prepare()
        self.assertTrue(key)
        self.assertEqual(self.job["person_refs"], [meal["round_ref"]])
        plan = {"scope_jobs": [self.job], "organization_jobs": []}
        self.assertNotIn("capture_error", growth._reading_plan(plan)["scope_jobs"][0])
        with self.worker(key):
            with self.assertRaises(write.WriteError):
                distillation.update_node(v, dict(key=key + ":wrong", sources=[work["round_ref"]]),
                                         name="Lunch", old_text="Stew", new_text="Tuesday")
            distillation.update_node(v, dict(key=key + ":fix", sources=[meal["round_ref"]]),
                                     name="Lunch", old_text="Stew", new_text="Pasta")
        done = conversation_review.acknowledge(v, "claude", "lunch", self.job["through"], "preserved",
                                               "corrected", [{"key": key + ":fix"}])
        self.assertFalse(done["repair_pending"])
        self.assertTrue(done["capture_error"])
        status = conversation_review.review_status(v, "claude", "lunch", self.job["through"])
        queues = ({key: status}, {}, {}, {}, {}, {})
        self.assertTrue(growth._complete(0, None, plan, {"errors": []}, {}, queues))
        self.assertIn("Pasta", (self.folder / "Lunch.md").read_text("utf8"))

    def test_profile_conversation_waits_for_its_own_worker_in_mixed_plans(self):
        v = self.v
        def select(rows):
            plan = {"scope_jobs": [self.job], "candidates": [{"key": "comparison"}]}
            person_setup.assign_refs(v, plan["scope_jobs"])
            growth_plan.select_work(plan, 3, rows)
            return plan
        first = select([])
        self.assertFalse(first["scope_jobs"])
        self.assertFalse(self.folder.exists())
        second = select([dict(first, kind="plan")])
        self.assertFalse(second["candidates"])
        self.assertEqual(second["scope_jobs"], [self.job])
        self.assertEqual(second["work_order"], [{"queue": "scope_jobs", "index": 0}])

    def test_legacy_stop_and_existing_writing_are_preserved(self):
        v = self.v
        legacy = v.root / v.person / "선호"
        legacy.mkdir()
        write.create_node(v, "선호", "개인 기록", "# 선호", "agent", space=f"{v.person}/선호")
        write.create_node(v, "선호-law", "중지", "중지", "agent", space=f"{v.person}/선호")
        law = legacy / "선호-law.md"
        before = law.read_bytes()
        self.assertFalse(self.prepare())
        self.assertFalse(self.folder.exists())
        self.assertEqual(law.read_bytes(), before)
        self.folder.mkdir()
        self.assertFalse(self.prepare())
        original = self.folder / "기존 에세이.md"
        original.write_text("원문", "utf8")
        self.assertFalse(self.prepare())
        self.assertEqual(list(self.folder.iterdir()), [original])
        self.assertEqual(original.read_text("utf8"), "원문")

    def test_ordinary_preferences_stay_searchable_and_allow_a_separate_profile(self):
        v = self.v
        space = f"{v.person}/선호"
        (v.root / space).mkdir()
        write.create_node(v, "선호", "개인 기록", "# 선호", "agent", space=space)
        write.create_node(v, "선호-law", "선호", "# 선호-law\n\n## 성질\n기존 글", "agent", space=space)
        write.create_node(v, "Coffee", "A note", "doppio", "agent", space=space)
        # A declaration removed to stop a review is indistinguishable from an unmarked draft.
        self.assertFalse(self.prepare())
        self.assertFalse(search.Searcher(v).work_search("doppio"))
        write.update_node(v, "선호-law", old_text="## 성질", new_text="일반 선호\n\n## 성질")
        self.assertEqual(search.Searcher(v).work_search("doppio")[0]["title"], "Coffee")
        write.update_node(v, "선호-law", old_text="일반 선호", new_text="활성 선언 · 선호")
        law = v.root / space / "선호-law.md"
        original = law.read_bytes()
        self.assertEqual(person_review.law_path(v), self.folder / "User Profile-law.md")
        self.assertEqual(self.prepare(), self.job["key"])
        self.assertTrue(person_review.active_profile(v))
        self.assertEqual(law.read_bytes(), original)
        self.assertEqual(search.Searcher(v).work_search("doppio")[0]["title"], "Coffee")

    def test_profile_accepts_reused_claude_citation_only_for_the_same_words(self):
        v = self.v
        uid = "70e97007-c58b-46ae-b924-1c075b9c1154"
        for sid, text in [("copy", "Tea at noon"), ("parent", "Tea at noon"), ("other", "Coffee instead")]:
            path = v.root / (sid + ".jsonl")
            rows = []
            # Give the other conversations distinct starts so the copy owns its pending turn.
            for turn in ([uid] if sid == "copy" else [sid + "-first", uid]):
                rows += [dict(sessionId=sid, type="user", uuid=turn,
                              message=dict(role="user", content=text if turn == uid else sid)),
                         dict(sessionId=sid, type="assistant", uuid=turn + "-a",
                              message=dict(role="assistant", id=turn + "-m", stop_reason="end_turn",
                                           content=[dict(type="text", text="OK")]))]
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf8")
            self.assertTrue(conversation_capture.capture(v, "claude", sid, str(path), sid, f"{v.scope}/W1")["ok"])
        parent, copy, other = [conversation_cite.cite(v, "claude/" + sid, turn=uid)
                               for sid in ("parent", "copy", "other")]
        self.assertTrue(copy["reused"])
        self.assertEqual(copy["round_ref"], parent["round_ref"])
        self.assertNotEqual(other["round_ref"], parent["round_ref"])
        self.job = integration.prompt(v, "claude", "copy", include_organization=False)
        key = self.prepare()
        self.assertTrue(key)
        args = dict(title="Tea", summary="Tea at noon", body="The user had tea.", drafter="agent", space=self.space)
        with self.worker(key):
            with self.assertRaises(write.WriteError) as rejected:
                distillation.create_node(v, dict(key=key + ":mixed", sources=[copy["round_ref"], other["round_ref"]]),
                                         **args)
            self.assertIn("person_refs", " ".join(rejected.exception.violations))
            saved = distillation.create_node(v, dict(key=key + ":tea", sources=[copy["round_ref"]]), **args)
            self.assertEqual(saved["distillation"]["status"], "complete")
        conversation_review.acknowledge(v, "claude", "copy", self.job["through"], "preserved", "kept",
                                        [{"key": key + ":tea"}])
        # The corrected citation belongs to the parent, not the fork's original turn.
        record = v.root / parent["path"]
        record.write_bytes(record.read_bytes().replace(b"Tea at noon", b"Tea at one"))
        conversation_review.reopen(v, "claude", "copy", [parent["round_ref"]], "corrected time")
        self.job = integration.prompt(v, "claude", "copy", include_organization=False)
        key = self.prepare()
        with self.worker(key):
            distillation.update_node(v, dict(key=key + ":fix", sources=[parent["round_ref"]]),
                                     name="Tea", old_text="had tea.", new_text="had tea at one.")
        done = conversation_review.acknowledge(v, "claude", "copy", self.job["through"], "preserved",
                                               "corrected time", [{"key": key + ":fix"}])
        self.assertFalse(done["pending"])

    def test_only_a_restart_cuts_off_profile_turns(self):
        v = self.v
        display.configure(v, language="ko")
        path = v.root / "lunch.jsonl"
        rows = []
        def at(i):
            return f"2026-12-21T10:0{i}:00+09:00"
        for i, text in enumerate(["Old request", "I had stew", "Skipped while stopped", "I had a meeting"], 1):
            rows += [dict(sessionId="lunch", type="user", uuid=f"u{i}", timestamp=at(i),
                          message=dict(role="user", content=text)),
                     dict(sessionId="lunch", type="assistant", uuid=f"a{i}", timestamp=at(i),
                          message=dict(role="assistant", id=f"a{i}", stop_reason="end_turn",
                                       content=[dict(type="text", text="OK")]))]
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), "utf8")
        self.assertTrue(conversation_capture.capture(v, "claude", "lunch", str(path), "lunch",
                                                     space=f"{v.scope}/W1")["ok"])
        self.job = integration.prompt(v, "claude", "lunch", include_organization=False)
        refs = self.job["pending_refs"][:]
        for i, version in enumerate(["v6.4.4", "v7.0.0", "v7.0.1"], 1):
            core.ledger_append(update_state.journal_path(v), dict(kind="done", version=version, at=at(i)))
        key = self.prepare()
        self.assertEqual(key, self.job["key"])
        self.assertEqual(self.job["person_refs"], refs)     # Conversations from before the update count.
        law = person_review.law_path(v)
        self.assertNotIn(person_review.SINCE, law.read_text("utf8"))
        # Statutes written through v7.1.1 carry the update time. It holds until the user removes it.
        start = f"{person_review.DECLARATION}\n{person_review.SINCE}{at(2)}"
        write.update_node(v, law.stem, old_text=person_review.DECLARATION, new_text=start)
        self.assertFalse(self.prepare(scope_jobs=[dict(self.job, pending_refs=refs[:1])]))
        self.assertTrue(self.prepare())
        self.assertEqual(self.job["pending_refs"], refs)
        self.assertEqual(self.job["person_refs"], refs[1:])
        args = dict(title="Lunch", summary="A single meal", body="The user had stew.", drafter="agent",
                    space=self.space)
        old, meal = [conversation_cite.cite(v, "claude/lunch", turn=t)["round_ref"] for t in ("u1", "u2")]
        with self.worker(key):
            with self.assertRaises(write.WriteError) as rejected:
                distillation.create_node(v, dict(key=key + ":old", sources=[old]), **args)
            self.assertIn("person_refs", " ".join(rejected.exception.violations))
            made = distillation.create_node(v, dict(key=key + ":meal", sources=[meal]), **args)
            self.assertTrue(made["ok"], made)
        write.update_node(v, law.stem, old_text=start, new_text=person_review.DECLARATION)
        self.assertTrue(self.prepare())
        self.assertEqual(self.job["person_refs"], refs)
        with self.worker(key):
            made = distillation.create_node(v, dict(key=key + ":old", sources=[old]), **dict(args, title="Request"))
            self.assertTrue(made["ok"], made)
        write.update_node(v, law.stem, old_text=person_review.DECLARATION, new_text="중지")
        self.assertFalse(self.prepare())
        self.assertFalse(person_synthesis.pending(v, graph.Index(v), [], requested=True))
        self.assertFalse(search.Searcher(v).work_search("stew"))
        self.assertTrue(write.update_node(v, "Lunch", old_text="stew", new_text="kimchi stew")["ok"])
        with mock.patch.object(core, "now_iso", return_value=at(4)):
            write.update_node(v, law.stem, old_text="중지", new_text=person_review.DECLARATION)
        self.assertTrue(self.prepare())
        self.assertEqual(self.job["person_refs"], refs[3:])
        self.assertIn("kimchi stew", (self.folder / "Lunch.md").read_text("utf8"))

        # The Stop worker can still see earlier turns even when its entire assignment is new.
        self.job = dict(self.job, pending_refs=refs[3:])
        self.assertEqual(self.prepare(), key)
        self.assertEqual(self.job["person_refs"], refs[3:])
        self.assertNotIn("person_refs", growth._reading_plan({"scope_jobs": [self.job]})["scope_jobs"][0])
        skipped, current = [conversation_cite.cite(v, "claude/lunch", turn=t)["round_ref"] for t in ("u3", "u4")]
        with mock.patch.object(os, "environ", {**os.environ, person_review.ENV: key}) as worker:
            worker.pop(person_review.REFS_ENV, None)
            args.update(title="Meeting", summary="After restart", body="The user had a meeting.")
            with self.assertRaises(write.WriteError):
                distillation.create_node(v, dict(key=key + ":missing", sources=[current]), **args)
            worker[person_review.REFS_ENV] = json.dumps(person_setup.source_bindings(v, self.job))
            with self.assertRaises(write.WriteError):
                distillation.create_node(v, dict(key=key + ":mixed", sources=[current, skipped]), **args)
            self.assertFalse((self.folder / "Meeting.md").exists())
            self.assertTrue(distillation.create_node(v, dict(key=key + ":new", sources=[current]), **args)["ok"])


class Synthesis(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.v = v = Vault.open(Path(home.name) / "test")
        validate.make_mini_vault(v, v.root)
        from osk import hub_activity
        hub_activity.install(v, first=True)
        self.space = f"{v.person}/사용자상"     # Keep exercising existing vaults through synthesis and rechecks.
        folder = v.root / self.space
        folder.mkdir()
        sample = (v.root / "00_Scope/W1/W1.md").read_text("utf8").split("# W1")[0]
        (folder / "사용자상.md").write_text(sample.replace("zzzz-w1ix", "zzzz-p001")
                                           + "# 사용자상\n\n[[사용자상-law]]\n", "utf8")
        self.law = person_review.law_path(v)
        self.law.write_text(sample.replace("zzzz-w1ix", "zzzz-p002")
                            + "# 사용자상-law\n\n" + person_review.DECLARATION, "utf8")
        self.sources = []
        for name in ("First trip", "Later trip"):
            n = write.create_node(v, name, name, "Stayed by the station.", "gpt-6", space=self.space)
            self.sources.append({"ref": n["id"], "hash": n["new_hash"]})
        self.job, = self.pending()
        self.key = self.job["key"] + ":access"
        self.spec = {"key": self.key, "sources": self.sources}
        self.args = dict(title="Stay nearby", summary="Possible reason", drafter="gpt-6",
                         body="They may want a short walk to transit.", space=self.space)

    def pending(self):
        return person_synthesis.pending(self.v, graph.Index(self.v), growth_ledger.ledger_records(self.v))

    def plan(self, job):
        plan = {"person_jobs": [job]}
        growth_plan.select_work(plan, 3, growth_ledger.ledger_records(self.v))
        r = core.ledger_append(growth_ledger.ledger_path(self.v), {"kind": "plan", **growth._ledger_plan(plan)})
        return dict(plan, manifest=r["rid"])

    def ack(self, plan, outcome, *keys):
        entry = {"key": plan["person_jobs"][0]["key"], "outcome": outcome, "reason": "Reviewed both."}
        if keys:
            entry["targets"] = [{"key": k} for k in keys]
        packet = {"osk_reviews": {"manifest": plan["manifest"], "domain": [], "scope": [], "person": [entry]}}
        output = self.v.root / "reply.txt"
        output.write_text(json.dumps(packet), "utf8")
        return growth_reviews.apply_final_reviews(self.v, output, plan)

    def test_isolation_and_closure(self):
        mixed = {"scope_jobs": [{"key": "scope"}], "person_jobs": [self.job]}
        self.assertFalse(person_review.job_key(self.v, mixed))
        growth_plan.select_work(mixed, 3, [])
        self.assertFalse(mixed["person_jobs"])
        plan = self.plan(self.job)
        prompt = growth.prompt(self.v, plan)
        self.assertIn(person_synthesis.ROLE, prompt)
        self.assertNotIn("snapshot", prompt)
        self.assertNotIn("Stayed by", prompt)
        self.assertTrue(self.ack(plan, "preserved", self.key)["errors"])
        self.assertFalse(self.ack(plan, "deferred")["errors"])
        job, = self.pending()
        self.assertEqual(job["key"], self.job["key"])
        self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
        self.assertFalse(self.pending())

    def test_profile_organization_is_a_separate_job_on_the_shared_queue(self):
        from osk import growth_status, organization
        v = self.v
        self.assertLess(person_review.guidance(v).index("independent claims"),
                        person_review.guidance(v).index("search_person"))
        note = v.root / self.space / "First trip.md"
        with note.open("a", encoding="utf8") as f:
            f.write("\n# Observations\n\n" + "".join(
                f"- 2026-08-01 · `external` — Train {n}\n" for n in range(12)))
        profile = organization.plan(v, self.space)
        self.assertEqual(profile["scope"], self.space)
        self.assertTrue(any(j["key"] == profile["key"] for j in growth_plan.plan(v, 20)["organization_jobs"]))
        status = growth_status._organization(v, graph.Index(v))
        self.assertIn(self.space, [r["scope"] for r in status["items"]])
        normal = {"key": "organization:ordinary"}
        for jobs in ([normal, profile], [profile, normal]):
            mixed = {"organization_jobs": jobs, "person_jobs": [self.job]}
            self.assertFalse(person_review.job_key(v, mixed))
            growth_plan.select_work(mixed, 3, [])
            self.assertEqual(mixed["organization_jobs"], jobs[:1])
            self.assertEqual(mixed["queued_not_selected"]["organization_jobs"], 1)
            self.assertEqual(person_review.job_key(v, mixed), profile["key"] if jobs[0] is profile else "")
        mixed = {"scope_jobs": [{"key": "conversation", "pending_refs": ["ref"]}],
                 "organization_jobs": [profile]}
        growth_plan.select_work(mixed, 3, [])
        self.assertFalse(mixed["organization_jobs"])
        self.assertEqual(person_review.job_key(v, mixed), "conversation")
        plan = {"organization_jobs": [profile]}
        growth_plan.select_work(plan, 2, [])
        prompt = growth.prompt(v, plan)
        self.assertIn("search_person", prompt)
        self.assertIn("read_cited(node=", prompt)
        self.assertNotIn(person_synthesis.ROLE, prompt)
        self.assertNotIn("Read the conversation once", prompt)
        self.law.write_text(self.law.read_text("utf8").replace(person_review.DECLARATION, "Disabled"), "utf8")
        self.assertFalse(person_review.job_key(v, plan))
        self.assertNotIn("First trip", growth.prompt(v, plan))
        self.assertNotIn(self.space, [j["scope"] for j in organization.pending(v, limit=20)])
        with self.assertRaises(ValueError):
            organization.plan(v, self.space)

    def test_stopped_profile_is_not_launched_or_acknowledged(self):
        active = self.law.read_text("utf8")
        original = person_review.job_key

        def stop(vault, plan):
            self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
            return original(vault, plan)

        with mock.patch.object(person_review, "job_key", stop), \
                mock.patch.object(growth, "prompt", wraps=growth.prompt) as prompt, \
                mock.patch.object(growth, "_launch", side_effect=AssertionError("inactive profile")) as launch:
            result = growth.run(self.v, [sys.executable, "-c", "pass"], limit=1,
                                queues=["person_jobs"], capture=False, invocation="user_request")
            self.assertEqual(result["state"], "skipped")
            prompt.assert_not_called()
            launch.assert_not_called()
        self.assertNotIn("First trip", growth.prompt(self.v, {"person_jobs": [self.job]}))
        self.law.write_text(active, "utf8")
        self.assertEqual(self.pending()[0]["key"], self.job["key"])

        build = growth.prompt
        def stop_after_prompt(*args, **kwargs):
            text = build(*args, **kwargs)
            self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
            return text

        with mock.patch.object(growth, "prompt", stop_after_prompt), mock.patch.object(growth, "_launch") as launch:
            result = growth.run(self.v, [sys.executable, "-c", "pass"], limit=1,
                                queues=["person_jobs"], capture=False, invocation="user_request")
            self.assertEqual(result["state"], "skipped")
            launch.assert_not_called()

    def test_stopped_profile_is_excluded_before_claim_diffs(self):
        v = self.v
        distillation.create_node(v, self.spec, **self.args)
        write.create_node(v, "Work source", "Work", "Local workflow.", "agent", space="00_Scope/W1")
        write.create_node(v, "Work result", "Work", "Use the workflow.", "agent", space="00_Scope/W1",
                          edges={"derived-from": "Work source"})
        for name in ("Module", "Budget memo"):  # An ordinary Person folder: its hub, then the user's note.
            write.create_node(v, name, name, "A budget of one hundred.", "agent", space=f"{v.person}/Module")
        write.create_node(v, "Trip plan", "Plan", "Stay within the budget.", "agent", space="00_Scope/W1",
                          edges={"derived-from": "Budget memo"})
        legacy = f"{v.person}/선호"
        (v.root / legacy).mkdir()
        write.create_node(v, "선호", "Old profile", "# 선호", "agent", space=legacy)
        write.create_node(v, "선호-law", "Stopped", "중지", "agent", space=legacy)
        write.create_node(v, "Old preference", "Trip", "Train travel.", "agent", space=legacy)
        write.create_node(v, "Old plan", "Plan", "Take the train.", "agent", space="00_Scope/W1",
                          edges={"derived-from": "Old preference"})
        for args in (["init"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@example.com",
                                              "commit", "-m", "baseline"]):
            subprocess.run(["git", *args], cwd=v.root, check=True, capture_output=True)
        write.update_node(v, "First trip", old_text="by the station", new_text="at a private address")
        write.update_node(v, "Work source", old_text="Local", new_text="Shared")
        write.update_node(v, "Budget memo", old_text="one hundred", new_text="fifty")
        write.update_node(v, "Old preference", old_text="Train", new_text="Legacy-only")
        active = self.law.read_text("utf8")
        self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
        plan = growth_plan.plan(v, 10)
        self.assertEqual({j["target_title"] for j in plan["recheck_claim_jobs"]}, {"Work source", "Budget memo"})
        self.assertNotIn("private address", growth.prompt(v, plan))
        self.assertFalse(plan["recheck_jobs"])
        self.law.write_text(active, "utf8")
        jobs = growth_plan.pick_recheck_claims(v, graph.Index(v), 10)
        self.assertEqual({j["target_title"] for j in jobs}, {"Work source", "Budget memo", "First trip"})
        self.assertIn("private address", str(jobs))
        selected = {"recheck_claim_jobs": jobs}
        self.assertIn("private address", growth.prompt(v, selected))
        self.assertNotIn("Legacy-only", growth.prompt(v, selected))
        self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
        self.assertNotIn("private address", growth.prompt(v, selected))
        self.assertEqual(len(rechecks.claim_candidates(v, graph.Index(v))[0]), 4)  # Manual inspection.

    def test_profile_sources_and_recheck(self):
        v = self.v
        plan = self.plan(self.job)
        first = distillation.create_node(v, self.spec, **self.args)
        self.assertEqual(first["distillation"]["status"], "complete", first)
        self.assertTrue(distillation.create_node(v, self.spec, **self.args)["resumed"])
        retry, = self.pending()
        self.assertEqual(retry["previous_distillations"][0]["status"], "complete")
        result = self.ack(plan, "preserved", self.key)
        self.assertFalse(result["errors"], result)
        self.assertFalse(self.pending())
        self.assertFalse(growth_reviews.needs_review(v, plan, growth_ledger.ledger_records(v), graph.Index(v)))
        target = contract.parse(v.root / first["path"])
        self.assertEqual(len(target.meta["derived-from"]), 2)
        rechecks.ensure_baseline(v)
        write.update_node(v, "First trip", old_text="by the station", new_text="near the airport")
        changed, = self.pending()
        self.assertEqual([a["title"] for a in changed["changes"]], ["First trip"])
        self.assertIn(target.id, str(rechecks.classify(v)))
        self.assertEqual(distillation.status(v, self.key)["status"], "pending")
        update = {"key": changed["key"] + ":change", "sources": [
            {"ref": self.sources[0]["ref"], "hash": core.sha256_file(v.root / self.space / "First trip.md")}]}
        revised = distillation.update_node(v, update, name=target.path.stem,
                                           old_text="a short walk to transit", new_text="easy connections")
        self.assertEqual(revised["distillation"]["status"], "complete", revised)
        self.assertFalse(self.ack(self.plan(changed), "preserved", update["key"])["errors"])
        self.assertFalse(self.pending())

    def test_portrait_joins_projects_and_follows_their_corrections(self):
        v, title = self.v, person_review.PORTRAIT
        plan = self.plan(self.job)
        draft = growth.prompt(v, plan)
        self.assertIn(title, draft)
        project = write.create_node(v, "Night map", "The user hid distant armies", "They chose late news.",
                                    "gpt-6", space="00_Scope/W1")
        spec = {"key": self.key, "sources": [*self.sources, {"ref": project["id"], "hash": project["new_hash"]}]}
        notice = ("> This profile is based on what AI has inferred from your conversations and records. "
                  "It may be inaccurate.")
        args = dict(self.args, title=title, summary="For the user to read",
                    body=f"{notice}\n\nYou like not knowing yet.")
        made = distillation.create_node(v, spec, **args)
        self.assertEqual(made["distillation"]["status"], "complete", made)
        self.assertFalse(self.ack(plan, "preserved", self.key)["errors"])
        self.assertFalse(self.pending())
        rechecks.ensure_baseline(v)
        write.update_node(v, "Night map", old_text="late news", new_text="instant news")
        self.assertIn(made["id"], str(rechecks.classify(v)))
        self.assertFalse(self.pending())
        job, = growth_plan.pick_rechecks(v, graph.Index(v), 10)
        recheck = growth.prompt(v, {"recheck_jobs": [job]})
        self.assertIn(person_synthesis.PORTRAIT_RECHECK.format(title=title), recheck)
        for prompt in (draft, recheck):
            self.assertIn("In English, use the following line exactly.", prompt)
            self.assertIn('In other languages, translate the text and keep the leading "> " marker.', prompt)
            self.assertEqual(prompt.count(f"\n{notice}\n\n"), 1)
            self.assertIn("address the person directly", prompt)
            self.assertIn("Keep unrelated traits independent.", prompt)
            self.assertIn("supporting evidence and counterexamples in the relevant individual notes", prompt)
            self.assertIn("Check each interpretation against contrary cases.", prompt)
        other = growth.prompt(v, {"recheck_jobs": [dict(job, node="First trip")]})
        self.assertNotIn(title, other)
        self.assertNotIn(notice, other)
        write.update_node(v, title, old_text="not knowing yet", new_text="finding out")
        self.assertIn(f"{notice}\n\nYou like finding out.", contract.parse(v.root / made["path"]).body)
        job, = self.pending()
        self.assertEqual([c["title"] for c in job["changes"]], [title])

    def test_portrait_opens_the_hub_and_supports_nothing(self):
        v, title = self.v, person_review.PORTRAIT
        hub = v.root / self.space / "사용자상.md"
        hub.write_text(hub.read_text("utf8").replace("# 사용자상\n", "# 사용자상\n\n```\n- example\n```\n"), "utf8")
        for _ in range(2):
            made = distillation.create_node(v, self.spec, **dict(self.args, title=title))
            self.assertEqual(made["distillation"]["status"], "complete", made)
        self.assertEqual(hub.read_text("utf8").count(title), 1)
        spec = dict(key=self.job["key"] + ":next", sources=[{"ref": made["id"], "hash": made["new_hash"]}])
        with self.assertRaises(write.WriteError) as refused:
            distillation.create_node(v, spec, **self.args)
        self.assertIn(title, str(refused.exception.violations))
        with self.assertRaises(write.WriteError):
            distillation.create_node(v, self.spec | {"key": spec["key"]}, **self.args, edges={"derived-from": title})
        for ref in (title, f"[[{title}|me]]", made["id"]):
            with self.assertRaises(write.WriteError):
                write.update_node(v, "W1", add_edges={"derived-from": ref})
        later = distillation.create_node(v, dict(self.spec, key=spec["key"]), **self.args)
        self.assertEqual(later["distillation"]["status"], "complete", later)
        links = contract.parse(hub).wikilinks()
        self.assertEqual(links, ["사용자상-law", title, "First trip", "Later trip", "Stay nearby"])
        seen = "# Observations\n\n- 2026-08-01 · `external` — Train\n"
        for body, want in (("# Me\n\nIntro.\n\n## Work\n\n- [[A]]\n", "# Me\n\nIntro.\n\n- [[P]]\n\n## Work\n\n- [[A]]\n"),
                           ("# Me\n\n##tag\n\n1) [[A]]\n", "# Me\n\n##tag\n\n- [[P]]\n\n1) [[A]]\n"),
                           ("# Me\n\n" + seen, "# Me\n\n- [[P]]\n\n" + seen),
                           ("", "- [[P]]\n")):
            self.assertEqual(write._lead_hub_link(body, "P"), want)

    def test_portrait_leaves_a_note_the_user_already_has(self):
        v, title = self.v, "About Me (osk)"
        own = write.create_node(v, "About me", "The user's page", "I wrote this.", "gpt-6", space="00_Scope/W1")
        before = (v.root / own["path"]).read_bytes()
        self.assertIn(f'titled "{title}"', growth.prompt(v, self.plan(self.job)))
        self.assertIn(f'"{title}" is the exception', person_review.organization_guidance(v))
        made = distillation.create_node(v, self.spec, **dict(self.args, title=title))
        self.assertEqual(made["distillation"]["status"], "complete", made)
        self.assertEqual((v.root / own["path"]).read_bytes(), before)
        links = contract.parse(v.root / self.space / "사용자상.md").wikilinks()
        self.assertLess(links.index(title), links.index("First trip"))
        with self.assertRaises(write.WriteError) as refused:
            write.update_node(v, "W1", add_edges={"derived-from": made["id"]})
        self.assertIn(title, str(refused.exception.violations))
        self.assertTrue(write.update_node(v, "First trip", add_edges={"derived-from": "About me"})["ok"])
        (v.root / own["path"]).unlink()
        self.assertEqual(person_review.portrait_title(v), title)     # One note, even once the plain name is free.

    def test_citation_between_synthesis_and_ack(self):
        plan = self.plan(self.job)
        saved = distillation.create_node(self.v, self.spec, **self.args)
        refs = raw.append_rounds(self.v, "repo/trip", "claude-trip" + "4" * 24,
                                 [("Next trip?", "At the same hotel.")])["round_refs"]
        spec = dict(key="other-visit", sources=refs, covered_by=self.args["body"])
        distillation.record_covered(self.v, spec, saved["id"])
        self.assertEqual(core.sha256_file(self.v.root / saved["path"]), saved["new_hash"])
        self.assertFalse(self.ack(plan, "preserved", self.key)["errors"])
        job, = self.pending()
        change, = job["changes"]
        self.assertEqual((change["id"], change["latest_citation"]), (saved["id"], refs[0]))
        self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
        self.assertFalse(self.pending())

    def test_external_edit_between_synthesis_and_ack(self):
        plan = self.plan(self.job)
        saved = distillation.create_node(self.v, self.spec, **self.args)
        node = contract.parse(self.v.root / saved["path"])
        write.update_node(self.v, saved["id"], body=node.body + "\n\nMy colleague booked it.",
                          expect_hash=saved["new_hash"])
        self.assertFalse(self.ack(plan, "preserved", self.key)["errors"])
        job, = self.pending()
        self.assertEqual([c["id"] for c in job["changes"]], [saved["id"]])

    def test_more_evidence_without_a_rewrite(self):
        v = self.v
        self.assertFalse(self.ack(self.plan(self.job), "no_value")["errors"])
        original = self.sources[0]
        refs = raw.append_rounds(v, "repo/trip", "claude-trip" + "4" * 24,
                                 [("Next trip?", "At the same hotel.")])["round_refs"]
        for attempt in ("one", "two"):
            spec = dict(key=attempt, sources=refs, covered_by="Stayed by the station.")
            receipt = distillation.record_covered(v, spec, "First trip")
            self.assertEqual(receipt["distillation"]["status"], "complete")
            self.assertEqual(core.sha256_file(v.root / self.space / "First trip.md"), original["hash"])
            if attempt == "one":
                job, = self.pending()
                change, = job["changes"]
                self.assertEqual(change["latest_citation"], refs[0])
                self.assertEqual(change["change"], "additional citation")
                self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
            self.assertFalse(self.pending())

        record = raw.raw_file(v, raw.parse_ref(refs[0])[0])
        first = record.read_bytes()
        record.write_bytes(first.replace(b"Next trip?", b"My colleague's trip?"))
        distillation.record_covered(v, dict(spec, key="correction"), "First trip")
        job, = self.pending()
        self.assertEqual(job["changes"][0]["latest_citation"], refs[0])
        merged = list(reversed(provenance.read_rows(v)))
        with mock.patch.object(provenance, "read_rows", return_value=merged):
            self.assertEqual(self.pending(), [job])
        self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
        distillation.record_covered(v, dict(spec, key="repeat"), "First trip")
        self.assertFalse(self.pending())
        with mock.patch.object(provenance, "read_rows", return_value=merged):
            self.assertFalse(self.pending())

        record.write_bytes(first)
        distillation.record_covered(v, dict(spec, key="restore"), "First trip")
        restored, = self.pending()
        self.assertNotEqual(restored["snapshot"], job["snapshot"])
        self.assertFalse(self.ack(self.plan(restored), "no_value")["errors"])
        distillation.record_covered(v, dict(spec, key="repeat-restore"), "First trip")
        self.assertFalse(self.pending())

    def test_checkpoint_and_explicit_revisit(self):
        plan = self.plan(self.job)
        entry = {"key": self.job["key"], "outcome": "no_value", "reason": "No new pattern."}
        packet = {"osk_reviews": {"manifest": plan["manifest"], "scope": [], "domain": [], "person": [entry]}}
        self.assertTrue(growth_reviews.checkpoint(self.v, packet)["ok"])
        self.assertFalse(self.pending())
        rows = growth_ledger.ledger_records(self.v)
        job, = person_synthesis.pending(self.v, graph.Index(self.v), rows, requested=True)
        self.assertNotEqual(job["key"], self.job["key"])
        self.assertTrue(all(c["change"] == "revisit" for c in job["changes"]))
        self.assertEqual(person_synthesis.status(rows, job["key"])["status"], "pending")

    def test_view_hash_selects_a_source_but_cannot_replace_it(self):
        v = self.v
        view = "view:" + self.sources[0]["hash"]
        with self.assertRaises(write.WriteError):
            write.update_node(v, "First trip", body="No longer true.", expect_hash=view)
        spec = dict(self.spec, sources=[dict(self.sources[0], hash=view), self.sources[1]])
        result = distillation.create_node(v, spec, **self.args)
        self.assertEqual(result["distillation"]["status"], "complete")
        proof = distillation.status(v, self.key)
        self.assertEqual([s["hash"] for s in proof["sources"]], [s["hash"] for s in self.sources])
        self.assertTrue(distillation.create_node(v, spec, **self.args)["resumed"])

    def test_source_boundary(self):
        diary = self.v.root / self.v.person / "Diary" / "Monday.md"
        diary.parent.mkdir()
        diary.write_text(self.law.read_text("utf8").replace("zzzz-p002", "zzzz-p003"), "utf8")
        turn, = raw.append_rounds(self.v, "repo/trip", "claude-trip" + "4" * 24,
                                  [("Next trip?", "At the same hotel.")])["round_refs"]
        written = {"ref": contract.parse(diary).id, "hash": core.sha256_file(diary)}
        for spec, space in [(self.spec, "00_Scope/W1"), (dict(self.spec, key="ordinary"), self.space),
                            (dict(self.spec, key="ordinary", sources=[written]), "00_Scope/W1"),
                            (dict(self.spec, sources=[self.sources[0]["ref"]]), self.space),
                            (dict(self.spec, sources=[*self.sources, turn]), self.space),
                            (dict(self.spec, sources=[written["ref"]]), self.space),
                            (dict(self.spec, sources=[{"ref": contract.parse(self.law).id, "hash": core.sha256_file(self.law)}]), self.space),
                            (dict(self.spec, sources=[dict(self.sources[0], hash="wrong")]), self.space)]:
            with self.assertRaises(write.WriteError):
                distillation.create_node(self.v, spec, **dict(self.args, space=space))
        # A project note needs the version that was read, and no evidence can come in beside the list.
        write.create_node(self.v, "Map", "Map", "They chose a map.", "gpt-6", space="00_Scope/W1")
        project = contract.parse(self.v.root / "00_Scope/W1/Map.md").id
        for ref in ("Map", project, {"ref": "Map", "hash": core.sha256_file(self.v.root / "00_Scope/W1/Map.md")}):
            with self.assertRaises(write.WriteError) as unread:
                distillation.create_node(self.v, dict(self.spec, sources=[*self.sources, ref]), **self.args)
            self.assertIn("read the note again", str(unread.exception.violations))
        for ref in ("Monday", "Map"):
            with self.assertRaises(write.WriteError):
                distillation.create_node(self.v, self.spec, **self.args, edges={"derived-from": ref})
        # What the user keeps in the vault is evidence too, and stays as they wrote it.
        before = diary.read_bytes()
        kept = distillation.create_node(self.v, dict(self.spec, key=self.key + ":diary", sources=[written]),
                                        **dict(self.args, title="From the diary"))
        self.assertEqual(kept["distillation"]["status"], "complete", kept)
        self.assertEqual(contract.parse(self.v.root / kept["path"]).meta["derived-from"], "[[Monday]]")
        self.assertEqual(diary.read_bytes(), before)
        same = distillation.create_node(self.v, self.spec, **self.args, edges={"derived-from": "First trip"})
        self.assertEqual(same["distillation"]["status"], "complete", same)
        again = dict(self.spec, key=self.key + ":again")
        change = dict(name=self.args["title"], old_text="a short walk", new_text="an easy walk")
        with self.assertRaises(write.WriteError):
            distillation.update_node(self.v, again, **change, add_edges={"derived-from": "Monday"})
        self.assertTrue(distillation.update_node(self.v, again, **change)["ok"])
        self.law.write_text(self.law.read_text("utf8").replace(person_review.DECLARATION, "Off"), "utf8")
        self.assertFalse(self.pending())
        with self.assertRaises(write.WriteError):
            distillation.create_node(self.v, self.spec, **self.args)


if __name__ == "__main__":
    unittest.main()
