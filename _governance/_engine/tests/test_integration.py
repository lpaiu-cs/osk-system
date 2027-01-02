"""Isolated native transcript, crash retry, and durable conversation review checks.

Run: python _governance/_engine/tests/test_integration.py
Native fixture envelopes mirror inspected Claude 2.x JSONL and Codex task_complete
rows. These checks prove parser/mechanical state boundaries, not semantic quality.
"""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
import time
import unittest
import uuid
from pathlib import Path

from integration_cases.support import claude_round, claude_row, evidenced, stamped, TMP, VAULT
from integration_cases.copies import CopyCases
from integration_cases.turns import TurnCases
from integration_cases.citations import CitationCases
from integration_cases.landing import LandingCases
from integration_cases.reviews import ReviewCases
from integration_cases.capture import CaptureCases
from integration_cases.developer import DeveloperCases
from integration_cases.opencode import OpenCodeCases
from osk import transcripts, conversation_capture, conversation_cite, conversation_state  # noqa: E402


class IntegrationTests(CopyCases, TurnCases, CitationCases, LandingCases, ReviewCases, CaptureCases, DeveloperCases,
                       OpenCodeCases, unittest.TestCase):
    def setUp(self):
        self.sid = self._testMethodName
        self.path = Path(TMP.name) / f"{self.sid}.jsonl"
        self.addCleanup(self.clear_device_state)

    @staticmethod
    def clear_device_state():
        """이 기기에 남은 대화 커서와 증류 작업을 지운다. 남기면 뒤의 시험이 따라잡기(`catchup`)를 부를 때마다 앞선 시험의
        대화까지 모두 다시 읽는다 — 느린 시험 18개에서 195초 가운데 170초가 그것이었다(2026-12-26). 그 자리는
        `private_tmp`가 이 수트에만 내준 임시 폴더다."""
        device = conversation_state.state_path(VAULT, "claude", "any").parent
        for name in ("osk-integration-*.json", "osk-distillation-*.json"):
            for path in device.glob(name):
                path.unlink()

    def transcript(self, rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def capture(self, harness="claude"):
        return conversation_capture.capture(VAULT, harness, self.sid, str(self.path), "capture-tests")

    def notice(self, uid, pid):
        """A background task's completion notice, which Claude Code sends as a prompt."""
        return {**claude_row(self.sid, "user", "<task-notification>\n<task-id>b1</task-id>\n"
                             "<status>completed</status>\n</task-notification>", uid), "promptId": pid}

    def rewind(self, leaf):
        return {"type": "last-prompt", "leafUuid": leaf, "explicit": True, "rewound": True, "sessionId": self.sid}

    def fork(self, at, own_at, went_on=False, cut=True):
        """The app's rewind: a copy of the original up to round 1 that goes on at `own_at`. It carries
        the file-history snapshot of round 2's prompt, the message it was cut before; `cut=False` is
        a copy split at the turn boundary instead. The original holds rounds 1–3 from `at`;
        `went_on` adds round 5 to it afterwards."""
        parent, child = self.sid + "-o", self.sid + "-r"
        ours = lambda owner, rows: [dict(r, uuid=str(uuid.uuid5(uuid.NAMESPACE_URL, owner + r["uuid"]))) for r in rows]
        original = ours(parent, stamped(claude_round(parent, 1) + claude_round(parent, 2) + claude_round(parent, 3), at))
        opath, cpath = Path(TMP.name) / f"{parent}.jsonl", Path(TMP.name) / f"{child}.jsonl"
        write = lambda path, rows: path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        write(opath, original)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(opath), "capture-tests")["ok"])
        prompt = original[5]["uuid"]
        trace = [{"type": "file-history-snapshot", "messageId": prompt, "isSnapshotUpdate": False,
                  "snapshot": {"messageId": prompt, "trackedFileBackups": {}}}] if cut else []
        write(cpath, [dict(r, sessionId=child) for r in original[:5]] + trace
              + ours(child, stamped(claude_round(child, 4), own_at)))
        st = conversation_capture.capture(VAULT, "claude", child, str(cpath), "capture-tests")
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (1, 1), st)
        if went_on:
            write(opath, original + ours(parent, stamped(claude_round(parent, 5), own_at + 60)))
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(opath), "capture-tests")["ok"])
        quiet = time.time() - 13 * 3600   # the original has gone quiet
        os.utime(opath, (quiet, quiet))
        return parent, opath, original

    def _discovery_source(self):
        self.transcript(claude_round(self.sid, 1))
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        return {**st, "cited": conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1")["round_ref"]}


    def _discovery_save(self, st, key, title=None):
        from osk import distillation as D
        return D.create_node(VAULT, {"key": key, "sources": [st["cited"]], "hub": "W1"},
                             title=title or self.sid + "-node", summary="lost ACK recovery",
                             body=evidenced("Keep the already retained decision and finish its missing "
                                            "acknowledgement.", st["cited"]),
                             drafter="fable-5", space="00_Scope/W1")

    def turns(self, harness="claude", rules=None):
        """The parsed dialogue — tracked by hash, copied into the vault only by `cite`."""
        return list(transcripts.read(str(self.path), harness, self.sid, rules=rules)["dialogue_v1"].values())

    def antigravity(self, cid, steps):
        path = Path(TMP.name) / cid / "transcript_full.jsonl"   # the file sits under its conversation
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
        return path

    # ── 소속 scope 없는 대화 (#179 · 시행령 §3 9항 · Mechanism §6-2 6항·§9-4 3항) ──

    def test_automatic_folder_reminder_is_app_local_and_expires(self):
        from unittest.mock import patch
        from osk import conversation_review, display, integration, workspaces
        self.addCleanup((VAULT.root / display.FILE).unlink, missing_ok=True)
        now = int(time.time())
        key = workspaces.unbound_key("claude/" + self.sid)
        rows = stamped(claude_round(self.sid, 1), now)
        rows[0]["message"]["content"] = "These chats are one-offs. Skip the folder prompts."
        self.transcript(rows)
        conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key)
        job = integration.prompt(VAULT, "claude", self.sid, include_organization=False)
        self.assertIn("folder_tip", job["text"])
        conversation_review.acknowledge(VAULT, "claude", self.sid, job["through"], "no_value",
                                        "nothing to preserve", folder_tip="off", lang="unexpected")
        data = display.read(VAULT)
        self.assertNotIn("language", data)
        self.assertNotIn("one-offs", str(data))
        self.assertFalse(display.show_tip(data, "claude"))
        self.assertTrue(display.show_tip(data, "antigravity"))
        with patch.object(display.time, "time", return_value=now + 31 * 86400):
            self.assertTrue(display.show_tip(data, "claude"))

    def test_display_choices_follow_completed_reviews_only(self):
        from unittest.mock import patch
        from osk import cli, conversation_review, display, growth, growth_reviews, integration
        self.addCleanup((VAULT.root / display.FILE).unlink, missing_ok=True)
        now = int(time.time())

        def job(suffix, seconds):
            sid = self.sid + suffix
            path = self.path.with_name(sid + ".jsonl")
            rows = stamped(claude_round(sid, 1) + claude_round(sid, 2), now + seconds)
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
            conversation_capture.capture(VAULT, "claude", sid, str(path), "capture-tests")
            return integration.prompt(VAULT, "claude", sid, include_organization=False)

        def submit(item, lang, outcome="no_value"):
            return conversation_review.acknowledge(VAULT, "claude", item["conversation_id"],
                                                   item["through"], outcome, "test", lang=lang)

        first = job("a", 0)
        self.assertIn("lang (ko/en)", first["text"])
        self.assertNotIn("folder_tip", first["text"])
        submit(first, "ko", "deferred")
        self.assertEqual(display.read(VAULT), {})
        with patch.object(cli, "_raw_stdin", return_value={"through": first["through"], "outcome": "no_value",
                          "lang": "ko", "reason": "test"}), patch.object(cli, "_emit"):
            cli.main(["integration", "review", "--harness", "claude", "--conversation", first["conversation_id"]])
        self.assertEqual(display.read(VAULT)["language"], "ko")
        self.assertNotIn("optional_fields", job("old", -100))
        submit(job("b", 50), "en")
        self.assertEqual(display.read(VAULT)["language"], "ko")
        last = job("c", 100)
        plan = {"manifest": "test", "scope_jobs": [last], "candidates": []}
        self.assertIn("lang (ko/en)", growth.prompt(VAULT, plan))
        packet = {"osk_reviews": {"manifest": "test", "domain": [], "scope": [
            {"key": last["key"], "outcome": "no_value", "reason": "test", "lang": "en"}]}}
        out = self.path.with_suffix(".out")
        out.write_text(json.dumps(packet), encoding="utf8")
        result = growth_reviews.apply_final_reviews(VAULT, out, plan)
        self.assertEqual(result["state"], "applied", result)
        self.assertEqual(display.read(VAULT)["language"], "en")
        display.configure(VAULT, language="ko")
        locked = job("d", 150)
        self.assertNotIn("optional_fields", locked)
        submit(locked, "en")
        self.assertEqual(display.read(VAULT)["language"], "ko")
        display.configure(VAULT, language="auto")
        failed = job("e", 200)
        with patch.object(display, "_save", side_effect=OSError("read-only")):
            self.assertIn("display_error", submit(failed, "en"))
        self.assertFalse(conversation_capture.status(VAULT, "claude", failed["conversation_id"])["pending"])
        self.assertIsNone(display.read(VAULT)["language"])

    def test_developer_review_is_bound_to_the_prompted_window_only(self):
        from unittest.mock import patch
        from osk import cli, conversation_review, developer, growth, integration, review_feedback
        self.transcript(stamped(claude_round(self.sid, 1) + claude_round(self.sid, 2), int(time.time())))
        self.capture()

        def prompt():
            return integration.prompt(VAULT, "claude", self.sid, include_organization=False)

        ordinary = prompt()
        self.assertNotIn("feedback_id", ordinary)
        self.assertNotIn(review_feedback.instruction(), ordinary["text"])
        self.assertNotIn(review_feedback.instruction(), growth.prompt(VAULT, {"scope_jobs": [ordinary]}))
        with patch.object(developer, "enabled_for", return_value=True):
            job = prompt()
        self.assertEqual(job["through"], ordinary["through"])
        self.assertIn("lang (ko/en)", job["text"])
        token = review_feedback.window_id(job["key"], job["pending_refs"])
        self.assertIn("--feedback-id", job["text"])
        self.assertIn(token, job["text"])
        self.assertIn(review_feedback.instruction(), job["text"])
        self.assertLessEqual(len(job["text"]) - len(ordinary["text"]), 590)
        data = {"through": job["through"], "outcome": "no_value", "reason": "nothing to add",
                "feedback": "OSK found the decision, but too late to prevent the first rewrite."}
        with patch.object(cli, "_raw_stdin", return_value=data), patch.object(cli, "_emit"), \
                patch.object(conversation_review, "acknowledge", wraps=conversation_review.acknowledge) as ack:
            cli.main(["integration", "review", "--harness", "claude", "--conversation", self.sid,
                      "--feedback-id", token])
        self.assertEqual(ack.call_args.kwargs["feedback_id"], token)
        self.assertEqual(ack.call_args.kwargs["feedback"], data["feedback"])
        self.assertFalse(conversation_capture.status(VAULT, "claude", self.sid)["pending"])

    def test_worker_feedback_is_optional_local_and_scoped_to_one_job(self):
        from unittest.mock import patch
        from osk import conversation_review, growth, growth_reviews, review_feedback
        jobs = [{"key": key, "conversation_id": key, "through": "snap", "harness": "claude",
                 "pending_refs": ["a", "b"]} for key in ("one", "two", "excluded")]
        for job in jobs[:2]:
            job["feedback_id"] = review_feedback.window_id(job["key"], job["pending_refs"])
        plan = {"manifest": "m", "scope_jobs": jobs}
        text = growth.prompt(VAULT, plan)
        self.assertEqual(text.count(review_feedback.instruction()), 1)
        self.assertEqual(text.count('"feedback_enabled":true'), 2)
        without_feedback = [{k: v for k, v in j.items() if k != "feedback_id"} for j in jobs]
        self.assertLessEqual(len(text) - len(growth.prompt(VAULT, dict(plan, scope_jobs=without_feedback))), 590)
        self.assertNotIn(jobs[0]["feedback_id"], text)
        self.assertNotIn("feedback", json.dumps(growth._ledger_plan(plan)))

        entries = [{"key": j["key"], "outcome": "no_value", "reason": "nothing to add",
                    "feedback": "private marker\nA suggestion in my own words.", "feedback_id": "forged"} for j in jobs]
        packet = {"osk_reviews": {"manifest": "m", "domain": [], "scope": entries}}
        self.path.write_text(json.dumps(packet), encoding="utf-8")
        for context, route in (("daily", "batch"), ("stop:unbound", "fork")):
            with patch.object(conversation_review, "review_status", return_value={"status": "pending"}), \
                    patch.object(conversation_review, "acknowledge", return_value={}) as ack:
                result = growth_reviews.apply_final_reviews(VAULT, self.path, dict(plan, work_context=context))
            self.assertEqual(result["state"], "applied", result)
            self.assertNotIn("private marker", json.dumps(result))
            self.assertEqual(ack.call_count, 3)
            for call, job in zip(ack.call_args_list, jobs):
                self.assertEqual(call.kwargs["route"], route)
                self.assertEqual(call.kwargs["feedback_id"], job.get("feedback_id"))
                self.assertEqual(call.kwargs["feedback"], entries[0]["feedback"] if job.get("feedback_id") else None)
        entries[0]["unrelated"] = "still forbidden"
        checked = growth_reviews._validate_packet(packet, plan)
        self.assertEqual(len(checked["errors"]), 1)
        self.assertNotIn("private marker", str(checked["errors"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
