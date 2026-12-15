"""Developer reviews use the real capture, prompt and ACK in the integration suite's mini vault."""
import json
import time
from unittest.mock import patch

from integration_cases.support import VAULT, claude_round, codex_round, stamped
from osk import (conversation_capture, conversation_review, conversation_state, developer, growth_reviews,
                 integration, review_feedback)


EVENT = {"at": [1], "need": "prior_decision", "role": "reuse", "path": "self_search",
         "timing": "before_action", "use": "applied", "benefit": "rule_applied",
         "friction": ["duplicate_tip", "user_rework"], "evidence": ["user_correction"],
         "test": "suppress_after_use"}


class DeveloperCases:
    def developer_start(self, harness="claude"):
        self.addCleanup(conversation_state.state_path(VAULT, harness, self.sid).unlink, missing_ok=True)
        for name in ("edition", "reviews"):
            path = developer._path(VAULT, name)
            self.assertFalse(path.exists())
            self.addCleanup(path.unlink, missing_ok=True)
        self.start = int(time.time()) - 120
        with patch.object(developer.time, "time", return_value=self.start - 10):
            developer.configure(VAULT, True)

    def dev_prompt(self, harness="claude", **options):
        return integration.prompt(VAULT, harness, self.sid, include_organization=False, **options)

    def dev_ack(self, job, events=None, **options):
        return conversation_review.acknowledge(
            VAULT, job["harness"], self.sid, job["through"], options.pop("outcome", "no_value"),
            "no new knowledge", feedback=events, feedback_id=job.get("feedback_id"), **options)

    def dev_prepare(self, count=1):
        self.developer_start()
        self.transcript(stamped([r for i in range(count) for r in claude_round(self.sid, i)], self.start))
        self.assertTrue(self.capture()["ok"])
        return self.dev_prompt()

    def dev_windows(self, harness="claude"):
        chats = review_feedback.show(VAULT, harness, self.sid)["chats"]
        return chats[0]["reviews"] if chats else []

    def test_dev_new_chats_only(self):
        self.developer_start()
        # First discovered after enabling, but originally started earlier.
        self.transcript(stamped([{"type": "queue-operation", "operation": "enqueue"}], self.start)
                        + stamped(claude_round(self.sid, 1), self.start - 20)
                        + stamped(claude_round(self.sid, 2), self.start))
        self.capture()
        old = self.dev_prompt()
        self.assertNotIn("feedback_id", old)
        self.assertTrue(self.dev_ack(old, [EVENT])["ok"])
        self.assertEqual(developer.records(VAULT), [])

    def test_dev_claude_undated_leading_metadata(self):
        self.developer_start()
        self.transcript([{"type": "file-history-snapshot", "snapshot": {}}]
                        + stamped(claude_round(self.sid, 1), self.start))
        self.capture()
        self.assertIn("feedback_id", self.dev_prompt())

    def test_dev_unknown_start_is_not_consent(self):
        self.developer_start()
        self.transcript(claude_round(self.sid, 1))
        self.capture()
        self.assertNotIn("feedback", self.dev_prompt()["text"])

    def test_dev_local_only_after_ack(self):
        job = self.dev_prepare(2)
        self.assertIn("feedback_id", job)
        self.dev_ack(job, [EVENT], outcome="deferred")
        self.assertEqual(developer.records(VAULT), [])
        view = self.dev_ack(job, [EVENT, EVENT])
        self.assertNotIn("suppress_after_use", json.dumps(view))
        self.assertNotIn("feedback", json.dumps(view["last_review"]))
        self.assertEqual(self.dev_windows()[0]["outcome"], "no_value")
        self.assertEqual(self.dev_windows()[0]["events"], [EVENT])
        with self.assertRaises(ValueError):
            self.dev_ack(job, [EVENT])
        self.assertEqual(len(developer.records(VAULT)), 1)
        body = developer._path(VAULT, "reviews").read_text(encoding="utf-8")
        for forbidden in (self.sid, "native:", "capture-tests", "question 0", "no new knowledge"):
            self.assertNotIn(forbidden, body)
        self.path.unlink()
        self.assertEqual(self.dev_windows()[0]["state"], "source_unverified")
        self.assertEqual(self.dev_windows()[0]["events"], [])

    def test_dev_invalid_or_missing_feedback_cannot_fail_ack(self):
        bad = [None, [dict(EVENT, at=[True])], [dict(EVENT, at=[2])], [dict(EVENT, evidence=["tool_result"])],
               [dict(EVENT, text="private token")], [dict(EVENT, path={"private token": 1})], [EVENT] * 16,
               [dict(EVENT, evidence=["unknown"], benefit="unknown")]]
        self.dev_prepare(len(bad))
        for feedback in bad:
            self.assertTrue(self.dev_ack(self.dev_prompt(max_rounds=1), feedback)["ok"])
        self.assertEqual([r["state"] for r in self.dev_windows()],
                         ["not_submitted"] + ["invalid"] * 6 + ["insufficient"])
        self.assertNotIn("private token", json.dumps(developer.records(VAULT)))

    def test_dev_overlapping_review_does_not_shift_evidence(self):
        both = self.dev_prepare(2)
        self.dev_ack(self.dev_prompt(max_rounds=1), [EVENT])
        self.dev_ack(both, [EVENT])
        self.assertEqual([w["state"] for w in self.dev_windows()], ["assessed", "invalid"])

    def test_dev_storage_failure_leaves_review_complete(self):
        job = self.dev_prepare()
        with patch.object(developer, "save_records", side_effect=OSError("private token")):
            result = self.dev_ack(job, [EVENT])
        self.assertFalse(result["pending"])
        self.assertNotIn("private token", json.dumps(result))
        self.assertEqual(self.dev_windows(), [])

    def test_dev_disable_reenable_blocks_inflight(self):
        job = self.dev_prepare()
        developer.configure(VAULT, False)
        self.assertNotIn("feedback_id", self.dev_prompt())
        developer.configure(VAULT, True)
        self.assertTrue(self.dev_ack(job, [EVENT])["ok"])
        self.assertEqual(developer.records(VAULT), [])

    def test_dev_exclusion_removes_and_blocks_inflight(self):
        self.dev_prepare(2)
        self.dev_ack(self.dev_prompt(max_rounds=1), [EVENT])
        late = self.dev_prompt()
        self.assertEqual(developer.exclude(VAULT, "claude", self.sid)["deleted"], 1)
        self.assertNotIn("feedback_id", self.dev_prompt())
        self.assertTrue(self.dev_ack(late, [EVENT])["ok"])
        self.assertEqual(developer.records(VAULT), [])

    def test_dev_expiry_and_delete_stop_repopulation(self):
        self.dev_prepare(3)
        self.dev_ack(self.dev_prompt(max_rounds=1), [EVENT])
        with patch.object(developer.time, "time", return_value=time.time() + 31 * 86400):
            self.assertEqual(self.dev_windows(), [])
            self.assertFalse(developer._path(VAULT, "reviews").exists())
        self.dev_ack(self.dev_prompt(max_rounds=1), [EVENT])
        late = self.dev_prompt()
        developer.delete(VAULT)
        self.assertTrue(self.dev_ack(late, [EVENT])["ok"])
        self.assertEqual(developer.records(VAULT), [])
        self.assertEqual(developer.status(VAULT)["edition"], "developer")

    def test_dev_antigravity_resumed_turn_supersedes_assessment(self):
        self.developer_start("antigravity")
        steps = [{"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>start</USER_REQUEST>",
                  "created_at": self.start}, {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "waiting",
                                             "status": "DONE"}]
        def capture():
            path = self.antigravity(self.sid, steps)
            view = conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), "capture-tests")
            self.assertTrue(view["ok"], view)
        capture()
        self.dev_ack(self.dev_prompt("antigravity"), [EVENT])
        self.assertEqual(len(self.dev_windows("antigravity")), 1)
        steps.extend([{"step_index": 2, "type": "SYSTEM_MESSAGE", "content": "ready"},
                      {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "done"}])
        capture()
        self.assertEqual(self.dev_windows("antigravity"), [])
        self.dev_ack(self.dev_prompt("antigravity"), [dict(EVENT, test="keep")])
        windows = self.dev_windows("antigravity")
        self.assertEqual(len(windows), 1)
        self.assertTrue(windows[0]["repair"])
        self.assertEqual(windows[0]["events"][0]["test"], "keep")

    def test_dev_codex_script_never_receives_feedback(self):
        self.developer_start("codex")
        meta = {"type": "session_meta", "payload": {"id": self.sid, "source": "exec"}}
        self.transcript(stamped([meta] + codex_round(1), self.start))
        self.assertTrue(self.capture("codex")["ok"])
        self.assertNotIn("feedback_id", self.dev_prompt("codex"))

    def test_dev_codex_fork_assesses_only_the_new_child_in_batch(self):
        self.developer_start("codex")
        parent = self.path.with_name("rollout-" + self.sid + "-parent.jsonl")
        parent_id = self.sid + "-parent"
        meta = {"type": "session_meta", "payload": {"id": parent_id}}
        parent.write_text("".join(json.dumps(row) + "\n" for row in
                                  stamped([meta] + codex_round(1), self.start - 60)), encoding="utf-8")
        child = {"type": "session_meta", "payload": {"id": self.sid, "forked_from_id": parent_id,
                 "source": "vscode", "originator": "Codex Desktop",
                 "history_base": {"thread_id": parent_id, "end_byte_offset": parent.stat().st_size}}}
        self.transcript(stamped([child] + codex_round(2), self.start))
        found = self.capture("codex")
        self.assertTrue(found["ok"], found)
        job = self.dev_prompt("codex")
        self.assertEqual((job["inherited_rounds"], len(job["pending_refs"])), (1, 1))
        path = self.path.with_suffix(".out")
        entry = {"key": job["key"], "outcome": "no_value", "reason": "done", "feedback": [EVENT]}
        path.write_text(json.dumps({"osk_reviews": {"manifest": "m", "scope": [entry], "domain": []}}),
                        encoding="utf-8")
        plan = {"scope_jobs": [job], "manifest": "m", "work_context": "daily"}
        for expected in ("recorded", "already_complete"):
            result = growth_reviews.apply_final_reviews(VAULT, path, plan)
            self.assertEqual(result["scope"][job["key"]], expected)
            self.assertNotIn("suppress_after_use", json.dumps(result))
        [chat] = review_feedback.show(VAULT)["chats"]
        [window] = chat["reviews"]
        self.assertEqual((chat["app"], window["route"], window["events"]), ("codex-desktop", "batch", [EVENT]))

    def test_dev_kiro_cancelled_turn_is_not_evidence(self):
        self.developer_start("kiro")
        self.path = self.path.parent / self.sid / "messages.jsonl"
        self.path.parent.mkdir()
        payloads = [{"type": "user", "content": "stop"},
                    {"type": "turn_start", "executionId": "one"},
                    {"type": "turn_end", "stopReason": "cancelled", "executionId": "one"},
                    {"type": "user", "content": "proceed"},
                    {"type": "turn_start", "executionId": "two"},
                    {"type": "assistant", "operationType": "Say", "content": "done"},
                    {"type": "turn_end", "stopReason": "end_turn", "executionId": "two"}]
        self.transcript(stamped([{"id": str(i), "payload": p} for i, p in enumerate(payloads)], self.start))
        self.assertTrue(self.capture("kiro")["ok"])
        self.dev_ack(self.dev_prompt("kiro", max_rounds=1), [EVENT])
        self.dev_ack(self.dev_prompt("kiro"), [EVENT])
        self.assertEqual([w["state"] for w in self.dev_windows("kiro")], ["unobservable", "assessed"])
