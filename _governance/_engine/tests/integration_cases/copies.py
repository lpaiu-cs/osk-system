"""대화 포착과 검토의 수트의 한 갈래: 복사본과 되감기 — 갈라진 대화가 부모의 턴을 다시 세지 않는다.

`tests/test_integration.py`의 `IntegrationTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import json
import os
import time
import uuid
from pathlib import Path
from unittest import mock

from integration_cases.support import claude_round, claude_row, evidenced, legacy_cursor, queued, stamped, TMP, VAULT
from lock_probe import held
from osk import (core, integration as it, raw, transcripts, conversation_capture, conversation_review,  # noqa: E402
                 conversation_state)  # noqa: E402


class CopyCases:
    def test_claude_copy_that_wrote_a_line_separator_as_a_line_end_matches_its_parent(self):
        # #252: copying the parent's history, Claude Code wrote a U+2028 in a tool result as a
        # raw line end. The copied round reads as the parent tracked it, so the copy goes on.
        parent, child = self.sid + "-p", self.sid + "-c"
        rows = claude_round(parent, 1) + claude_round(parent, 2)
        rows[2]["message"]["content"][0]["content"] = "evidence result"
        own = claude_round(child, 3)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                if "uuid" in row:   # native rows carry UUIDs; a copy keeps them
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        copied = self.path.read_bytes().replace(b"evidence\\u2028result", b"evidence\nresult")
        self.assertNotEqual(copied, self.path.read_bytes())
        self.path.write_bytes(copied)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (2, 1), st)

    def test_claude_rewind_drops_an_unreviewed_turn_from_tracking(self):
        # #235: a rewind appends `last-prompt` with `rewound` and the kept leaf; the next message
        # hangs on that leaf. The dropped turn leaves the cursor as if it had never been tracked.
        one, two = claude_round(self.sid, 1), claude_round(self.sid, 2)
        self.transcript(one + two)
        first = self.capture()
        self.assertEqual(first["captured_rounds"], 2, first)
        self.transcript(one + two + [self.rewind("answer-1")] + claude_round(self.sid, 3))
        found = self.capture()
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["captured_rounds"], found["appended"], found["reverted"]), (2, 1, 1), found)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual([r["id"] for r in s["rounds"]], ["user-1:final-1", "user-3:final-3"])
        parsed = transcripts.read(str(self.path), "claude", self.sid, rules=conversation_capture.turn_rules(s))
        self.assertEqual(parsed["reverted"], ["user-2:final-2"])
        self.assertNotIn("question 2", " ".join(t["user"] for t in self.turns(rules=conversation_capture.turn_rules(s))))
        self.assertEqual(self.capture()["appended"], 0)

    def test_claude_rewind_keeps_past_receipts_and_only_reviews_the_new_branch(self):
        from osk import conversation_cite, distillation
        one, two = claude_round(self.sid, 1), claude_round(self.sid, 2)
        self.transcript(one + two)
        first = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        cite = conversation_cite.cite(VAULT, "claude/" + self.sid, quote="question 2")["round_ref"]
        job = {"key": self.sid, "sources": [cite], "hub": "W1"}
        node = distillation.create_node(VAULT, job, title="Before the rewind", summary="retained evidence",
                                       body=evidenced("The second answer informed this decision.", cite),
                                       drafter="fable-5", space="00_Scope/W1")
        recorded = conversation_review.acknowledge(VAULT, "claude", self.sid, first["through"], "preserved",
                                                   "answer two", [{"key": self.sid}])
        files = [VAULT.root / node["path"], raw.raw_file(VAULT, raw.parse_ref(cite)[0])]
        originals = [f.read_bytes() for f in files]
        self.transcript(one + two + [self.rewind("answer-1")] + claude_round(self.sid, 3))
        capture = lambda: conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid)
        found = capture()
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["reverted_reviewed"], found["reviewed_rounds"], found["captured_rounds"]), (1, 1, 2))
        self.assertEqual(found["pending_refs"], [raw.native_ref("claude", self.sid, "user-3")])
        old = conversation_review.review_status(VAULT, "claude", self.sid, first["through"])
        self.assertEqual(old["review"], recorded["last_review"])
        self.assertEqual(old["status"], "complete")
        prompt = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        self.assertEqual(prompt["rewind_context"]["prior_evidence"], [{"node": node["id"], "citation": cite}])
        self.assertIn("1 turn at position 2", prompt["range"])
        with self.assertRaisesRegex(ValueError, "cites no turn"):
            conversation_review.acknowledge(VAULT, "claude", self.sid, prompt["through"],
                                             "preserved", "old proof", [{"key": self.sid}])
        conversation_review.acknowledge(VAULT, "claude", self.sid, prompt["through"], "deferred", "later")
        self.assertIn("rewind_context", it.prompt(VAULT, "claude", self.sid, include_organization=False))
        conversation_review.acknowledge(VAULT, "claude", self.sid, prompt["through"], "no_value", "new words")
        self.assertFalse(capture()["pending"])
        self.assertEqual([f.read_bytes() for f in files], originals)
        # An explicit evidence correction can still reopen the historical review.
        reopened = conversation_review.reopen(VAULT, "claude", self.sid, [cite], "corrected observation")
        self.assertTrue(reopened["repair_pending"])
        repair = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        self.assertEqual(repair["through"], first["through"])
        self.assertNotIn("rewind_context", repair)
        done = conversation_review.acknowledge(VAULT, "claude", self.sid, repair["through"], "no_value", "checked")
        self.assertFalse(done["pending"])

    def test_claude_rewind_into_a_copy_preserves_the_parents_review(self):
        at = time.time() - 2 * 86400
        parent, opath, _ = self.fork(at, at + 100)
        original = conversation_capture.status(VAULT, "claude", parent)
        conversation_review.acknowledge(VAULT, "claude", parent, original["through"], "no_value", "parent")
        copies = it._copies_by_parent(VAULT)[("claude", parent)]
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, copies), 0)
        again = conversation_capture.capture(VAULT, "claude", parent, str(opath), "capture-tests")
        self.assertEqual((again["reviewed_rounds"], again["pending_refs"]), (3, []))
        child = conversation_capture.status(VAULT, "claude", copies[0][0]["conversation_id"])
        self.assertEqual((child["inherited_rounds"], child["reviewed_rounds"], len(child["pending_refs"])), (1, 0, 1))

    def test_claude_rewind_into_a_copy_drops_the_turns_it_left_behind(self):
        # #235: the app's rewind cuts a copy right before the message it rewinds to and goes on
        # there. Once the original is quiet, its turns no copy took and that came before the
        # copy's first turn leave tracking unreviewed — as Codex's reverted turns do (#208).
        at = time.time() - 2 * 86400
        parent, opath, original = self.fork(at, at + 100)
        copies = it._copies_by_parent(VAULT)[("claude", parent)]
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, copies), 2)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)
        self.assertEqual(len(s["rounds"]), 1)
        self.assertEqual(len(s["rewound"]["rounds"]), 2)
        self.assertEqual(conversation_capture.state_view(VAULT, s)["pending_refs"], [s["rounds"][0]["ref"]])
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, copies), 0)
        # A capture of the unchanged original keeps them out ...
        self.assertEqual(conversation_capture.capture(VAULT, "claude", parent, str(opath), "capture-tests")["captured_rounds"], 1)
        # ... until the original goes on: then they come back to review with the new turn.
        opath.write_text("".join(json.dumps(r) + "\n" for r in original + [
            dict(r, uuid=str(uuid.uuid5(uuid.NAMESPACE_URL, parent + r["uuid"])))
            for r in stamped(claude_round(parent, 5), time.time())]), encoding="utf-8")
        st = conversation_capture.capture(VAULT, "claude", parent, str(opath), "capture-tests")
        self.assertEqual(st["captured_rounds"], 4, st)
        self.assertNotIn("rewound", conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent))

    def test_daily_run_leaves_out_the_turns_a_copy_rewound_before_the_original_goes_quiet(self):
        # The daily run takes a conversation once its oldest unreviewed request is overdue (#534). The
        # turns a rewind left behind go by the same clock: on a later one they would be reviewed first.
        now = time.time()
        parent, opath, original = self.fork(now - 14 * 3600, now - 3600)
        for r in original[5:]:       # rounds 2 and 3, which the copy left behind, came three hours ago
            r["timestamp"] = stamped([r], now - 3 * 3600)[0]["timestamp"]
        opath.write_text("".join(json.dumps(r) + "\n" for r in original), encoding="utf-8")
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)
        self.assertIsNone(conversation_capture.ended_source(VAULT, s))
        job = next(j for j in it.catchup(VAULT, 100, capture_new=False)["jobs"] if j["conversation_id"] == parent)
        self.assertEqual(job["pending_refs"], [s["rounds"][0]["ref"]])

    def test_claude_copy_the_original_went_on_from_is_not_a_rewind(self):
        at = time.time() - 2 * 86400
        # the copy's first turn came before the original's last turn: a parallel fork
        parent, _, _ = self.fork(at, at + 6)
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, it._copies_by_parent(VAULT)[("claude", parent)]), 0)
        # the original went on after the copy's first turn
        parent, _, _ = self.fork(at - 86400, at - 86400 + 100, went_on=True)
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, it._copies_by_parent(VAULT)[("claude", parent)]), 0)

    def test_claude_copy_split_at_a_turn_boundary_is_not_a_rewind(self):
        # The copy's first turn came after the original's last and the original went quiet, but
        # the copy holds no trace of a message it was cut before: a plain fork from an earlier
        # turn. Time alone cannot tell it from a rewind, so the original keeps its turns.
        at = time.time() - 2 * 86400
        parent, _, _ = self.fork(at, at + 100, cut=False)
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", parent, it._copies_by_parent(VAULT)[("claude", parent)]), 0)
        self.assertEqual(len(conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]), 3)

    def test_codex_fork_is_not_a_rewind(self):
        # Codex leaves a rewind in the same thread (`thread/revert`, #208). A fork carries no trace
        # of one, so even a fork whose first turn came after the original's last keeps them.
        quiet = Path(TMP.name) / f"{self.sid}.jsonl"
        quiet.write_text("{}\n", encoding="utf-8")
        old = time.time() - 13 * 3600
        os.utime(quiet, (old, old))
        tid = lambda ms: f"{ms:012x}"[:8] + "-" + f"{ms:012x}"[8:] + "-7000-8000-000000000000"
        base = int((time.time() - 86400) * 1000)
        turns = [tid(base + i * 1000) for i in range(3)]
        parent = {"harness": "codex", "conversation_id": "p", "reviewed_count": 0, "transcript_path": str(quiet),
                  "rounds": [{"id": t, "ref": raw.native_ref("codex", "p", t)} for t in turns]}
        copy = lambda first: ({"harness": "codex", "conversation_id": "c", "transcript_path": None,
                               "rounds": [{"id": first, "ref": raw.native_ref("codex", "c", first)}]}, turns[0])
        self.assertIsNone(it._fork_rewound(VAULT, parent, [copy(tid(base + 5000))]))

    def test_claude_rewind_rule_starts_after_the_turns_already_tracked(self):
        # A turn an engine without the rule tracked stays tracked though a later rewind dropped it.
        one, two = claude_round(self.sid, 1), claude_round(self.sid, 2)
        self.transcript(one + two)
        legacy = {"since": None, "prompts_since": None}
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(self.capture()["ok"])
        self.transcript(one + two + [self.rewind("answer-1")] + claude_round(self.sid, 3))
        found = self.capture()
        self.assertTrue(found["ok"], found)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["harness_since"], "user-2:final-2")
        self.assertEqual([r["id"] for r in s["rounds"]], ["user-1:final-1", "user-2:final-2", "user-3:final-3"])

    def test_claude_copy_reads_its_copied_prefix_with_its_parents_rules(self):
        # #164 review: a resume or fork copy must not re-cut the turns its parent tracked
        # before this engine; the copy's own new turns follow the new rules.
        parent, child = self.sid + "-parent", self.sid + "-child"
        old = time.time() - 60 * 3600
        rows = (stamped(claude_round(parent, 1, finished=False) + queued(parent, "q-p", "noted while it ran"), old)
                + stamped(claude_round(parent, 2), old + 13 * 3600))
        own = stamped(claude_round(child, 3, finished=False), old + 30 * 3600) + stamped(claude_round(child, 4), old + 44 * 3600)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                if "uuid" in row:   # native rows carry UUIDs; a copy keeps them
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows)
        with mock.patch.object(conversation_capture, "turn_rules", return_value=None):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.assertEqual(len(tracked), 1, "the parent's legacy round joins the turn and the next prompt")
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["inherited_rounds"], 1, st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual(s["turns_since"], tracked[0]["id"])
        self.assertEqual(s["prompts_since"], tracked[0]["id"])
        self.assertEqual([r["completion"] for r in s["rounds"]], ["interrupted", "completed"])

    def test_claude_copy_leaves_out_the_reply_its_parent_never_tracked(self):
        # #534: the parent's engine had no rule for a reply no prompt asked for. The copy must not find
        # one more turn inside the prefix, and reads its own such reply as a turn.
        parent, child = self.sid + "-parent", self.sid + "-child"
        woken = lambda sid, n: [
            {**claude_row(sid, "user", "another session's words", f"woke-{n}"), "isMeta": True, "origin": {"kind": "peer"}},
            claude_row(sid, "assistant", [{"type": "text", "text": "ok"}], f"w-{n}", "end_turn", f"final-w{n}")]
        rows = claude_round(parent, 1) + woken(parent, 1) + claude_round(parent, 2)
        own = woken(child, 3) + claude_round(child, 4)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows)
        legacy = {"since": None, "prompts_since": None, "harness_since": None}
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        state = lambda sid: conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", sid), "claude", sid)
        tracked = state(parent)["rounds"]
        self.assertEqual(len(tracked), 2)
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], state(child)["wakes_since"]), (2, tracked[-1]["id"]), st)
        self.assertEqual([r["id"].split(":")[0] for r in state(child)["rounds"]], [own[0]["uuid"], own[2]["uuid"]])

    def test_claude_copy_finds_its_parents_prompt_boundary_past_an_idle_close(self):
        # #233 review: the parent tracked its turns with the turn rules but before the prompt
        # rule, and its last round follows an idle close. A read without rules joins that round
        # to the idle turn: the copy looks for the boundary with the turn rules.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        parent, child = self.sid + "-pp", self.sid + "-pc"
        old = time.time() - 60 * 3600
        rows = (stamped(prompted(claude_round(parent, 1, finished=False), "p1")
                        + prompted(claude_round(parent, 2), "p2")
                        + prompted(claude_round(parent, 3, finished=False), "p3"), old)
                + stamped(prompted(claude_round(parent, 4), "p4"), old + 13 * 3600))
        own = stamped(prompted(claude_round(child, 5), "p5"), old + 30 * 3600)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                if "uuid" in row:   # native rows carry UUIDs; a copy keeps them
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows)
        legacy = {"since": None, "prompts_since": "never"}   # turn rules, no prompt rule
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        with conversation_state.state_lock(VAULT, "claude", parent) as p:     # that engine wrote no prompts_since
            s = conversation_state.load_state(VAULT, p, "claude", parent)
            del s["prompts_since"]
            conversation_state.save_state(p, s)
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.assertEqual([r["completion"] for r in tracked], ["completed", "interrupted", "completed"])
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["inherited_rounds"], 3, st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual(s["prompts_since"], tracked[-1]["id"])

    def test_claude_copy_keeps_its_parents_prompt_boundary_when_the_parent_went_on(self):
        # The parent tracked before the prompt rule and went on after the copy forked: its
        # boundary, its last round, is not in the copy. The copied rounds all come before it, so
        # the copy keeps the tool-ended turn joined to the next prompt — and, as the parent used
        # the turn rules from the start, the queued words in it.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        parent, child = self.sid + "-pp", self.sid + "-pc"
        rows = (prompted(claude_round(parent, 1, finished=False), "p1") + queued(parent, "q-1", "noted while it ran")
                + prompted(claude_round(parent, 2), "p2"))
        went_on, own = prompted(claude_round(parent, 3), "p3"), prompted(claude_round(child, 5), "p5")
        for owner, part in ((parent, rows + went_on), (child, own)):
            for row in part:
                if "uuid" in row:   # native rows carry UUIDs; a copy keeps them
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows + went_on)
        legacy = {"since": None, "prompts_since": "never"}   # turn rules, no prompt rule
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        with conversation_state.state_lock(VAULT, "claude", parent) as p:     # that engine wrote no prompts_since
            s = conversation_state.load_state(VAULT, p, "claude", parent)
            del s["prompts_since"]
            conversation_state.save_state(p, s)
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.assertEqual(len(tracked), 2, "the parent's tool-ended turn joins the next prompt")
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (1, 1), st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual((s["turns_since"], s["prompts_since"]), (None, tracked[0]["id"]))

    def test_claude_copy_keeps_its_parents_turn_boundary_when_the_parent_went_on(self):
        # The parent tracked before the turn rules and went on after the copy forked. Read with
        # the turn rules, the copied turn would take the queued words under the same ID, and the
        # copy's capture would stop on the changed content.
        parent, child = self.sid + "-tp", self.sid + "-tc"
        turn = claude_round(parent, 1)
        rows = turn[:3] + queued(parent, "q-1", "noted while it ran") + turn[3:]
        went_on, own = claude_round(parent, 2), claude_round(child, 3)
        for owner, part in ((parent, rows + went_on), (child, own)):
            for row in part:
                if "uuid" in row:
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows + went_on)
        with mock.patch.object(conversation_capture, "turn_rules", return_value=None):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (1, 1), st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual((s["turns_since"], s["prompts_since"]), (tracked[0]["id"], tracked[0]["id"]))

    def test_claude_copy_ignores_a_cut_its_sibling_stored(self):
        # Copies share their ancestor's rows (#164 review). A sibling that stopped at a shared
        # row and closed there does not cut the branch that went on from it, nor its copy.
        shared_owner, sibling, parent, child = (self.sid + s for s in ("-g", "-b", "-a", "-c"))
        base = time.time() - 13 * 3600
        shared = stamped(claude_round(shared_owner, 1, finished=False), base)
        went_on = stamped([claude_row(shared_owner, "assistant", [{"type": "text", "text": "answer 1"}],
                                      "late-1", "end_turn", "final-late-1")], base + 3600)
        own = stamped(claude_round(child, 2), time.time())
        for owner, part in ((shared_owner, shared), (parent, went_on), (child, own)):
            for row in part:
                row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript([dict(r, sessionId=sibling) for r in shared])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", sibling, str(self.path), "capture-tests")["ok"])
        stopped = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", sibling), "claude", sibling)["rounds"]
        self.assertEqual([r["completion"] for r in stopped], ["interrupted"])
        self.transcript([dict(r, sessionId=parent) for r in shared + went_on])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.assertEqual([r["completion"] for r in tracked], ["completed"], "the sibling's cut split the parent")
        self.transcript([dict(r, sessionId=child) for r in shared + went_on] + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (1, 1), st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual(s["inherited"]["rounds"][0]["id"], tracked[0]["id"])


    def test_claude_copied_prefix_is_not_reused_across_scopes(self):
        parent = self.sid + "-parent"
        rows = claude_round(parent, 1)
        rows[0]["uuid"] = str(uuid.uuid4())
        self.transcript(rows)
        original = conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")
        self.assertTrue(original["ok"], original)
        self.transcript([dict(r, sessionId=self.sid) for r in rows])
        copied = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        self.assertTrue(copied["ok"], copied)
        self.assertEqual((copied["captured_rounds"], copied["inherited_rounds"]), (1, 0))
        self.assertEqual(copied["pending_refs"], [raw.native_ref("claude", self.sid, rows[0]["uuid"])])

    def _copy_of_a_parent_stored_in(self, scope, older=False):
        """A parent the full-capture engine stored under `00_Scope/<scope>/_raw/`, whose record
        then moved to the root `_cited/.records/` (v5.2.0) while its cursor kept the old
        coordinates; and a resumed copy of it with one turn of its own, ready to capture. `older`
        stores the rounds as engines before dialogue-v1 did, tool payloads inline."""
        parent, child = self.sid + "-p", self.sid + "-c"
        rows, own = claude_round(parent, 1) + claude_round(parent, 2), claude_round(child, 3)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        self.transcript(rows)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        state, record = legacy_cursor("claude", parent, self.path, scope)
        if older:
            pairs = transcripts.older_rounds(str(self.path), parent, None).values()
            blocks = [raw.round_block(i, pair["user"], pair["agent"]) for i, pair in enumerate(pairs, 1)]
            self.assertIn("evidence result", blocks[0])
            record.write_bytes("\n".join(blocks).encode("utf-8"))
            with conversation_state.state_lock(VAULT, "claude", parent) as p:
                for r, block in zip(state["rounds"], blocks):
                    r["hash"] = core.sha256_bytes(block.rstrip("\n").encode("utf-8"))
                conversation_state.save_state(p, state)
        moved = VAULT.root / "_cited/.records" / record.name
        moved.parent.mkdir(parents=True, exist_ok=True)
        record.replace(moved)
        name, _ = raw.parse_ref(state["rounds"][0]["ref"])
        self.assertTrue(name.startswith(f"00_Scope/{scope}/_raw/"), name)
        self.assertEqual(raw.raw_file(VAULT, name), moved)   # the old coordinate reads the moved record
        self.transcript([dict(r, sessionId=child) for r in rows] + own)
        return child, state["rounds"]

    def test_claude_copy_inherits_stored_rounds_whose_record_moved_to_the_root(self):
        # The scope guard read the resolved file's place, which is `_cited/.records` for every
        # moved record — never a landing. Every same-scope copy of a stored parent stayed pending.
        child, stored = self._copy_of_a_parent_stored_in("Capture")
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (2, 1), st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.assertEqual([r["ref"] for r in s["inherited"]["rounds"]], [r["ref"] for r in stored])

    def test_claude_copy_inherits_rounds_stored_before_dialogue_v1(self):
        # `read` gives the dialogue form alone. A round stored in the older form is compared with that one.
        child, stored = self._copy_of_a_parent_stored_in("Capture", older=True)
        self.assertEqual(conversation_capture.tracking_status(VAULT, "claude", child)["tracking"]["state"], "unverified")
        locks = [conversation_state.state_path(VAULT, "claude", child).with_suffix(".lock"),
                 core.local_lock_path("osk-capture-prefix.lock", VAULT.root)]
        made, older = [], transcripts.older_rounds

        def outside(*args):
            # Making that form takes as long as reading the transcript: no hook or other capture may wait for it.
            made.append([held(lock) for lock in locks])
            return older(*args)
        with mock.patch.object(transcripts, "older_rounds", outside):
            st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (len(stored), 1), st)
        self.assertEqual(made, [[False, False]])
        self.assertEqual(conversation_capture.tracking_status(VAULT, "claude", child)["tracking"]["state"], "current")

    def test_claude_copy_does_not_inherit_stored_rounds_another_scope_captured(self):
        # The parent now lands in Capture, but it stored these rounds as W1's; the move to the
        # root `_cited/` does not make them Capture's. They show nothing of the copy's turns:
        # the copy tracks those as its own and is not refused.
        child, stored = self._copy_of_a_parent_stored_in("W1")
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (0, 3), st)
        # A prefix the cursor already holds is another matter: one that names W1's rounds is refused.
        with conversation_state.state_lock(VAULT, "claude", child) as p:
            s = conversation_state.load_state(VAULT, p, "claude", child)
            s["inherited"], s["rounds"], s["snapshots"] = {"rounds": stored}, s["rounds"][2:], {}
            conversation_state.save_state(p, s)
        refused = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertFalse(refused["ok"], refused)
        self.assertIn("inherited source crossed scope", refused["capture_error"])
        self.assertEqual(refused["capture_recovery"]["state"], "refused")

    def test_claude_copy_holding_a_turn_differently_tracks_it_as_its_own(self):
        # Two copies of one original can hold the same turn differently: an older copy kept only
        # the main chain of a turn's parallel tool calls, a later one every row. The turn ID is
        # the same and the text is not, so the turn cannot be shown to be a copy. Refusing it
        # kept the later copy from ever being captured ("copied native round ID has different
        # content", every day): it tracks that turn and what follows as its own.
        lossy, full = self.sid + "-lossy", self.sid + "-full"
        ids = lambda name: str(uuid.uuid5(uuid.NAMESPACE_URL, self.sid + name))
        call = lambda n: [{"type": "tool_use", "id": f"call-{n}", "name": "probe", "input": {"n": n}}]
        result = lambda n: [{"type": "tool_result", "tool_use_id": f"call-{n}", "content": f"evidence {n}"}]

        def history(sid, calls):
            return ([claude_row(sid, "user", "question", ids("q"))]
                    + [claude_row(sid, "assistant", call(n), ids(f"c{n}"), "tool_use", "m-1") for n in calls]
                    + [claude_row(sid, "user", result(n), ids(f"r{n}")) for n in calls]
                    + [claude_row(sid, "assistant", [{"type": "text", "text": "answer"}], ids("end"), "end_turn", "m-2"),
                       claude_row(sid, "user", "next question", ids("q2")),
                       claude_row(sid, "assistant", [{"type": "text", "text": "next answer"}], ids("end2"), "end_turn", "m-3")])
        self.transcript(history(lossy, (3,)))
        kept = conversation_capture.capture(VAULT, "claude", lossy, str(self.path), "capture-tests")
        self.assertEqual(kept["captured_rounds"], 2, kept)
        tail = claude_round(full, 9)
        for row in tail:
            row["uuid"] = ids(full + row["uuid"])
        self.transcript(history(full, (1, 2, 3)) + tail)
        st = conversation_capture.capture(VAULT, "claude", full, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (0, 3), st)
        self.assertEqual(st["pending_refs"][0], raw.native_ref("claude", full, ids("q")))
        again = conversation_capture.capture(VAULT, "claude", full, str(self.path), "capture-tests")
        self.assertEqual((again["ok"], again["appended"]), (True, 0), again)

    def test_claude_fork_seen_before_its_own_turn_reads_its_prefix_with_its_parents_rules(self):
        # A fork's file begins as the parent's history and the child's UI rows: its first capture
        # reads no turn. That capture pinned the copy's rule boundaries to "none" all the same,
        # so the first capture that had a turn read the copied prefix with the new rules. The
        # prefix did not read as the parent had tracked it and the copy stopped for good.
        parent, child = self.sid + "-parent", self.sid + "-child"
        old = time.time() - 60 * 3600
        rows = (stamped(claude_round(parent, 1, finished=False) + queued(parent, "q-p", "noted while it ran"), old)
                + stamped(claude_round(parent, 2), old + 13 * 3600))
        own = stamped(claude_round(child, 3), old + 30 * 3600)
        for owner, part in ((parent, rows), (child, own)):
            for row in part:
                if "uuid" in row:
                    row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, owner + row["uuid"]))
        own[0]["parentUuid"] = rows[-1]["uuid"]
        title = [{"type": "custom-title", "sessionId": child, "customTitle": "fork"}]
        self.transcript(rows)
        with mock.patch.object(conversation_capture, "turn_rules", return_value=None):
            self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["ok"])
        tracked = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", parent), "claude", parent)["rounds"]
        self.assertEqual(len(tracked), 1, "the parent's legacy round joins the turn and the next prompt")
        cursor = lambda: conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", child), "claude", child)
        self.transcript(rows + title)
        empty = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertEqual((empty["ok"], empty["captured_rounds"], empty["inherited_rounds"]), (True, 0, 0), empty)
        self.assertFalse({"turns_since", "prompts_since", "harness_since"} & set(cursor()), "a cursor tracking nothing holds no boundary")
        # A cursor an earlier engine left pinned while it tracked nothing is read the same way.
        with conversation_state.state_lock(VAULT, "claude", child) as p:
            s = conversation_state.load_state(VAULT, p, "claude", child)
            s.update(turns_since=None, prompts_since=None, harness_since=None)
            conversation_state.save_state(p, s)
        self.transcript(rows + title + own)
        st = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["inherited_rounds"], st["captured_rounds"]), (1, 1), st)
        self.assertEqual((cursor()["turns_since"], cursor()["prompts_since"]), (tracked[0]["id"], tracked[0]["id"]))
        again = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertEqual((again["ok"], again["appended"], again["inherited_rounds"]), (True, 0, 1), again)


    def test_claude_copied_prefix_matches_streamed_tool_order(self):
        # Streaming execution appends a result between the parallel calls of one
        # message; a resumed copy rewrites them in message order and keeps the
        # rows' timestamps. The copy must still reuse the parent's raw.
        parent = self.sid + "-streamed"
        ids = lambda name: str(uuid.uuid5(uuid.NAMESPACE_URL, parent + name))

        def row(role, content, name, second, stop=None, message_id=None):
            return {"type": role, "sessionId": parent, "uuid": ids(name), "isSidechain": False,
                    "timestamp": f"2026-09-27T09:13:{second:02d}.000Z",
                    "message": {"role": role, "content": content, "id": message_id, "stop_reason": stop}}
        call = lambda n: [{"type": "tool_use", "id": f"call-{n}", "name": "probe", "input": {"n": n}}]
        result = lambda n: [{"type": "tool_result", "tool_use_id": f"call-{n}", "content": f"evidence {n}"}]
        q, c1, r1, c2, r2, end = (row("user", "question", "q", 1),
                                  row("assistant", call(1), "c1", 2, "tool_use", "m-1"),
                                  row("user", result(1), "r1", 3),
                                  row("assistant", call(2), "c2", 4, "tool_use", "m-1"),
                                  row("user", result(2), "r2", 5),
                                  row("assistant", [{"type": "text", "text": "answer"}], "end", 6, "end_turn", "m-2"))
        self.transcript([q, c1, r1, c2, r2, end])
        self.assertEqual(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["captured_rounds"], 1)
        for child, changed in ((self.sid + "-copied", False), (self.sid + "-altered", True)):
            tail = claude_round(child, 2)
            for n, r in enumerate(tail):
                r["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, child + str(n)))
                r["timestamp"] = f"2026-09-27T09:14:{n:02d}.000Z"
            copied = json.loads(json.dumps([dict(r, sessionId=child) for r in (q, c1, c2, r1, r2, end)]))
            if changed:  # Order is forgiven; other content is a turn of the copy's own.
                copied[3]["message"]["content"][0]["content"] = "other evidence"
            self.transcript(copied + tail)
            captured = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            if changed:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (2, 0))
            else:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
                self.assertEqual(conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")["appended"], 0)

    def test_claude_copied_prefix_matches_results_written_out_of_time_order(self):
        # Parallel results can reach the original out of their own time order — the one
        # stamped a millisecond earlier written second — and the copy keeps that order
        # among the results while it moves the calls ahead. Sorted by time, the copy
        # matched neither order and its capture stopped for good (a resume after /compact).
        parent = self.sid + "-raced"
        ids = lambda name: str(uuid.uuid5(uuid.NAMESPACE_URL, parent + name))

        def row(role, content, name, ms, stop=None, message_id=None):
            return {"type": role, "sessionId": parent, "uuid": ids(name), "isSidechain": False,
                    "timestamp": f"2026-10-12T18:03:{ms / 1000:06.3f}Z",
                    "message": {"role": role, "content": content, "id": message_id, "stop_reason": stop}}
        call = lambda n: [{"type": "tool_use", "id": f"call-{n}", "name": "probe", "input": {"n": n}}]
        result = lambda n: [{"type": "tool_result", "tool_use_id": f"call-{n}", "content": f"evidence {n}"}]
        q, end = row("user", "question", "q", 1000), row("assistant", [{"type": "text", "text": "answer"}],
                                                          "end", 7000, "end_turn", "m-2")
        c1, c2, c3 = (row("assistant", call(n), f"c{n}", ms, "tool_use", "m-1") for n, ms in ((1, 2000), (2, 4000), (3, 5000)))
        r1, r2, r3 = (row("user", result(n), f"r{n}", ms) for n, ms in ((1, 3000), (2, 6001), (3, 6002)))
        self.transcript([q, c1, r1, c2, c3, r3, r2, end])
        self.assertEqual(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["captured_rounds"], 1)
        for child, changed in ((self.sid + "-copied", False), (self.sid + "-altered", True)):
            tail = claude_round(child, 2)
            for n, r in enumerate(tail):
                r["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, child + str(n)))
                r["timestamp"] = f"2026-10-12T18:04:{n:02d}.000Z"
            copied = json.loads(json.dumps([dict(r, sessionId=child) for r in (q, c1, c2, c3, r1, r3, r2, end)]))
            if changed:  # Order is forgiven; other content is a turn of the copy's own.
                copied[6]["message"]["content"][0]["content"] = "other evidence"
            self.transcript(copied + tail)
            captured = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            if changed:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (2, 0))
            else:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
                self.assertEqual(conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")["appended"], 0)

    def test_claude_copied_prefix_matches_calls_written_out_of_time_order(self):
        # A copy can move the calls among themselves as well, not only the results behind
        # them. Merging calls and results back by row time keeps the calls' order, so it
        # cannot undo that — only the plain sort by row time gives the original's order.
        parent = self.sid + "-reordered"
        ids = lambda name: str(uuid.uuid5(uuid.NAMESPACE_URL, parent + name))

        def row(role, content, name, second, stop=None, message_id=None):
            return {"type": role, "sessionId": parent, "uuid": ids(name), "isSidechain": False,
                    "timestamp": f"2026-09-27T09:15:{second:02d}.000Z",
                    "message": {"role": role, "content": content, "id": message_id, "stop_reason": stop}}
        call = lambda n: [{"type": "tool_use", "id": f"call-{n}", "name": "probe", "input": {"n": n}}]
        result = lambda n: [{"type": "tool_result", "tool_use_id": f"call-{n}", "content": f"evidence {n}"}]
        q, c1, r1, c2, r2, end = (row("user", "question", "q", 1),
                                  row("assistant", call(1), "c1", 2, "tool_use", "m-1"),
                                  row("user", result(1), "r1", 3),
                                  row("assistant", call(2), "c2", 4, "tool_use", "m-1"),
                                  row("user", result(2), "r2", 5),
                                  row("assistant", [{"type": "text", "text": "answer"}], "end", 6, "end_turn", "m-2"))
        self.transcript([q, c1, r1, c2, r2, end])
        self.assertEqual(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")["captured_rounds"], 1)
        for child, changed in ((self.sid + "-copied", False), (self.sid + "-altered", True)):
            tail = claude_round(child, 2)
            for n, r in enumerate(tail):
                r["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, child + str(n)))
                r["timestamp"] = f"2026-09-27T09:16:{n:02d}.000Z"
            copied = json.loads(json.dumps([dict(r, sessionId=child) for r in (q, c2, c1, r1, r2, end)]))
            if changed:  # Order is forgiven; other content is a turn of the copy's own.
                copied[3]["message"]["content"][0]["content"] = "other evidence"
            self.transcript(copied + tail)
            captured = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            if changed:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (2, 0))
            else:
                self.assertTrue(captured["ok"], captured)
                self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
                self.assertEqual(conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")["appended"], 0)

    def test_claude_foreign_history_requires_actual_parent_chain(self):
        parent = claude_round("parent", 1)
        child = claude_round(self.sid, 2)
        child[0]["parentUuid"] = "unrelated"
        self.transcript(parent + child)
        self.assertFalse(self.capture()["ok"])
        child[0]["parentUuid"] = parent[-1]["uuid"]
        self.transcript(parent + child)
        self.assertTrue(self.capture()["ok"])
        self.transcript(parent + child + claude_round("unrelated", 3))
        self.assertFalse(self.capture()["ok"])

    def test_claude_lineage_goes_on_past_a_compact_boundary_whose_parent_was_never_written(self):
        # Auto-compaction in the middle of a turn names a message it has not written as the
        # boundary's logical parent. In a copy of a copy the walk from this conversation's first
        # row stopped at that boundary, never reached the grandparent, and took the
        # grandparent's turns for another conversation's: refused on every retry.
        g, p = self.sid + "-G", self.sid + "-P"

        def turn(sid, n, parent):
            q = {**claude_row(sid, "user", f"question {n}", f"{sid}-q{n}"), "parentUuid": parent}
            a = {**claude_row(sid, "assistant", [{"type": "text", "text": f"answer {n}"}], f"{sid}-a{n}",
                              "end_turn", f"{sid}-m{n}"), "parentUuid": q["uuid"]}
            return [q, a]
        boundary = {"type": "system", "subtype": "compact_boundary", "sessionId": p, "uuid": "boundary",
                    "isSidechain": False, "parentUuid": None, "logicalParentUuid": "never-written",
                    "compactMetadata": {"trigger": "auto", "runningTurnSends": {"uuids": ["never-written"]}}}
        summary = {**claude_row(p, "user", "summary of the turns before", "summary"),
                   "parentUuid": "boundary", "isCompactSummary": True}
        marks = [{"type": "custom-title", "sessionId": sid, "customTitle": "kept"} for sid in (g, p)]
        older, old, newer = turn(g, 1, None), turn(p, 2, f"{g}-a1"), turn(p, 3, "summary")
        own = lambda sid: turn(sid, 4, f"{p}-a3")
        self.transcript(older + old + [boundary, summary] + newer + marks + own(self.sid))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["captured_rounds"], 4, st)
        # The gap is the boundary's own conversation going on, never a bridge into another one.
        # A conversation nothing links to is still refused: before the parent's rows, where the
        # rows before the boundary would be, and after this conversation's own.
        stranger = turn("stranger", 9, None)
        for n, rows in enumerate((
                lambda sid: stranger + turn(p, 2, None) + [boundary, summary] + newer + own(sid),
                lambda sid: stranger + [boundary, summary] + newer + own(sid),
                lambda sid: older + old + [boundary, summary] + newer + own(sid) + stranger)):
            sid = f"{self.sid}-mixed{n}"
            self.transcript(rows(sid))
            refused = conversation_capture.capture(VAULT, "claude", sid, str(self.path), "capture-tests")
            self.assertFalse(refused["ok"], (n, refused))
            self.assertIn("linked ancestor prefix", refused["capture_error"])
            self.assertEqual(refused["capture_recovery"]["state"], "refused")

    def test_claude_metadata_only_fork_has_no_new_completed_round(self):
        self.transcript(claude_round("parent", 1) + [
            {"type": "custom-title", "sessionId": self.sid, "customTitle": "fork"}])
        result = self.capture()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["captured_rounds"], 0)

    def test_claude_fork_file_holding_only_other_rows_waits_for_the_first_answer(self):
        # A fork's file starts as its ancestors' rows alone (#583). That is a file not written yet,
        # and it is an error only when the next prompt still finds no row of this conversation.
        def history(child):
            rows, previous = [], None
            for n, sid in enumerate((self.sid + "-G", self.sid + "-P", child), 1):
                for row in claude_round(sid, n):
                    row["parentUuid"], previous = previous, row["uuid"]
                    rows.append(row)
            return rows[:5], rows[5:10], rows[10:]
        state = lambda st: (st["ok"], st["capture_recovery"]["state"], st["captured_rounds"])
        for name, copied in (("one", 1), ("two", 2)):
            sid = f"{self.sid}-{name}"
            grandparent, parent, own = history(sid)
            before = grandparent + parent if copied == 2 else grandparent
            own[0]["parentUuid"] = before[-1]["uuid"]
            read = lambda: conversation_capture.capture(VAULT, "claude", sid, str(self.path), "capture-tests")
            self.transcript(before)
            self.assertEqual(state(read()), (False, "awaiting_input", 0), name)
            conversation_capture.tick(VAULT, "claude", sid)   # the hook runs before its prompt is written
            self.assertEqual(state(read()), (False, "awaiting_input", 0), name)
            known = it.capture_known(VAULT)   # the daily batch lists it as waiting, not as a failure
            self.assertIn(sid, [c["conversation_id"] for c in known["awaiting_native"]])
            self.assertNotIn(sid, [c["conversation_id"] for c in known["captures"]])
            self.transcript(before + [{"type": "custom-title", "sessionId": sid, "customTitle": "fork"}])
            self.assertEqual(state(read()), (True, "ready", 0), name)
            self.transcript(before + own)
            self.assertEqual(state(read()), (True, "ready", copied + 1), name)
            self.transcript(before)   # a tracked conversation that lost its rows is not a new file
            lost = read()
            self.assertEqual(state(lost)[:2], (False, "refused"), lost)
        sid = f"{self.sid}-never"
        self.transcript(history(sid)[0])
        for _ in range(2):
            conversation_capture.tick(VAULT, "claude", sid)
        never = conversation_capture.capture(VAULT, "claude", sid, str(self.path), "capture-tests")
        self.assertEqual(state(never), (False, "refused", 0), never)
        self.assertIn("no row of this conversation", never["capture_error"])

    def test_claude_copied_prefix_is_not_reviewed_again_by_the_child(self):
        parent = self.sid + "-parent"
        rows = claude_round(parent, 1)
        rows[1]["message"]["content"][0]["name"] = "Bash"
        previous = None
        for row in rows:
            row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, parent + row["uuid"]))
            row["parentUuid"], previous = previous, row["uuid"]
        self.transcript(rows)
        original = conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")
        self.assertEqual(original["captured_rounds"], 1)
        # The native desktop may preserve parent IDs or rewrite all IDs to the child.
        for rewrite in (False, True):
            child = self.sid + ("-rewrite" if rewrite else "-mixed")
            inherited = [dict(r, sessionId=child) if rewrite else r for r in rows]
            tail = claude_round(child, 3 if rewrite else 2)
            for row in tail:
                row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, child + row["uuid"]))
            tail[0]["parentUuid"] = rows[-1]["uuid"]
            self.transcript(inherited + tail)
            captured = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            self.assertTrue(captured["ok"], captured)
            self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
            self.assertEqual(captured["reviewed_rounds"], 0)
            self.assertNotIn(original["pending_refs"][0], captured["pending_refs"])
            self.assertIn("earlier rounds already tracked by the parent conversation in the same scope (1 in total)", it.prompt(VAULT, "claude", child)["text"])
            self.assertEqual(conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")["appended"], 0)
            conversation_state.state_path(VAULT, "claude", child).unlink()
            rebuilt = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            self.assertTrue(rebuilt["ok"], rebuilt)
            self.assertEqual((rebuilt["appended"], rebuilt["inherited_rounds"]), (1, 1))
            changed = json.loads(json.dumps(inherited + tail))
            changed[0]["message"]["content"] = "changed copied question"
            self.transcript(changed)
            refused = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
            self.assertFalse(refused["ok"])
            self.assertIn("inherited native prefix changed", refused["capture_error"])
        self.assertEqual(conversation_capture.status(VAULT, "claude", parent)["reviewed_rounds"], 0)
        # Without both local cursors the copy is the child's own history again.
        conversation_state.state_path(VAULT, "claude", parent).unlink()
        conversation_state.state_path(VAULT, "claude", child).unlink()
        self.transcript(inherited + tail)
        rebuilt = conversation_capture.capture(VAULT, "claude", child, str(self.path), "capture-tests")
        self.assertEqual((rebuilt["appended"], rebuilt["inherited_rounds"]), (2, 0), rebuilt)

    def test_claude_fork_copy_matches_turns_whichever_session_owns_rows(self):
        grandparent, parent = self.sid + "-G", self.sid + "-P"
        rows, previous = [], None
        for n, sid, tool in ((1, grandparent, "Bash"), (2, parent, "Read")):
            part = claude_round(sid, n)
            part[1]["message"]["content"][0]["name"] = tool
            for row in part:
                row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, sid + row["uuid"]))
                row["parentUuid"], previous = previous, row["uuid"]
            rows += part
        # Ordinary dialogue may quote a reference-shaped JSON object verbatim.
        rows[4]["message"]["content"] = "literal example " + json.dumps({"content": {
            "coverage": "tool-output-reference",
            "native_result": "claude:" + grandparent + ":" + rows[2]["uuid"]}}, sort_keys=True)
        self.transcript(rows)
        self.assertFalse(conversation_state.state_path(VAULT, "claude", grandparent).exists())
        original = conversation_capture.capture(VAULT, "claude", parent, str(self.path), "capture-tests")
        self.assertTrue(original["ok"], original)
        self.assertEqual(original["captured_rounds"], 2)
        # The copy rewrites every row, and so every result locator, to the child's ID.
        copied = [dict(r, sessionId=self.sid) for r in rows]
        tail = claude_round(self.sid, 3)
        for row in tail:
            row["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, self.sid + row["uuid"]))
        tail[0]["parentUuid"] = previous
        self.transcript(copied + tail)
        result = self.capture()
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["appended"], result["inherited_rounds"]), (1, 2))
        self.assertEqual(result["reviewed_rounds"], 0)
        self.assertEqual(self.capture()["appended"], 0)
        changed = json.loads(json.dumps(copied + tail))
        changed[2]["message"]["content"][0]["content"] = "different result"
        self.transcript(changed)
        refused = self.capture()
        self.assertFalse(refused["ok"])
        self.assertIn("inherited native prefix changed", refused["capture_error"])

    def test_claude_catchup_dedups_already_reviewed_fork_turns_leading_and_midrange(self):
        # #442 stage 3-2: when a fork/copy shares Claude (UUID, hash) turns already reviewed in
        # another conversation, catchup closes them without spawning a worker — whether they sit
        # at the leading prefix or in the middle after unique unreviewed turns.
        parent, child_lead, child_mid = self.sid + "-orig", self.sid + "-lead", self.sid + "-mid"
        stamp_uuids = lambda owner, rows: [
            dict(r, uuid=str(uuid.uuid5(uuid.NAMESPACE_URL, owner + r["uuid"]))) if "uuid" in r else dict(r)
            for r in rows]
        old = time.time() - 14 * 3600
        # Three shared turns with stable UUIDs plus distinct leading turn p0 in parent
        # (reproducing real fork histories where rounds[0] differs so _inherited_rounds does not fire).
        p0 = stamp_uuids(self.sid + "-p0", stamped(claude_round(parent, 99), old - 10))
        t1 = stamp_uuids(self.sid + "-s1", stamped(claude_round(parent, 1), old))
        t2 = stamp_uuids(self.sid + "-s2", stamped(claude_round(parent, 2), old + 10))
        t3 = stamp_uuids(self.sid + "-s3", stamped(claude_round(parent, 3), old + 20))
        u0 = stamp_uuids(self.sid + "-u0", stamped(claude_round(child_mid, 10), old + 30))
        u4 = stamp_uuids(self.sid + "-u4", stamped(claude_round(child_mid, 11), old + 40))
        t3_diff = json.loads(json.dumps(t3))
        t3_diff[0]["message"]["content"] = "edited question 3"   # same UUID, different hash!

        p_orig = Path(TMP.name) / f"{parent}.jsonl"
        p_lead = Path(TMP.name) / f"{child_lead}.jsonl"
        p_mid = Path(TMP.name) / f"{child_mid}.jsonl"
        write_jsonl = lambda p, rows: (p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"),
                                       os.utime(p, (old, old)))
        # Capture child_lead FIRST (before parent) so _inherited_rounds does NOT catch it,
        # reproducing the real-world fork capture order.
        write_jsonl(p_lead, [dict(r, sessionId=child_lead) for r in (t1 + t2)])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", child_lead, str(p_lead), "capture-tests")["ok"])
        # Capture child_mid with unique turn u0 first, then shared t1+t2, then same-UUID-diff-hash t3_diff, then unique u4.
        write_jsonl(p_mid, u0 + [dict(r, sessionId=child_mid) for r in (t1 + t2 + t3_diff)] + u4)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", child_mid, str(p_mid), "capture-tests")["ok"])
        # Now capture parent starting with p0 (so _inherited_rounds stops at p0) and review ALL 4 turns in parent.
        write_jsonl(p_orig, p0 + t1 + t2 + t3)
        st_orig = conversation_capture.capture(VAULT, "claude", parent, str(p_orig), "capture-tests")
        self.assertEqual(st_orig["captured_rounds"], 4, st_orig)
        conversation_review.acknowledge(VAULT, "claude", parent, st_orig["through"], "no_value", "reviewed in parent")

        # Run catchup (capture_new=False): child_lead closes completely with 0 jobs; child_mid drops t1 & t2!
        res = it.catchup(VAULT, limit=20, capture_new=False)
        self.assertGreaterEqual(res.get("deduped_turns", 0), 4, res)
        st_lead = conversation_capture.status(VAULT, "claude", child_lead)
        self.assertEqual((st_lead["reviewed_rounds"], st_lead["deduped_rounds"], st_lead["pending_refs"]), (2, 2, []))
        self.assertFalse(any(j["conversation_id"] == child_lead for j in res["jobs"]), res["jobs"])

        # child_mid still has [u0, t3_diff, u4] (3 turns); t1 & t2 are excluded as deduped!
        st_mid = conversation_capture.status(VAULT, "claude", child_mid)
        self.assertEqual((st_mid["captured_rounds"], st_mid["deduped_rounds"]), (5, 2))
        self.assertEqual(len(st_mid["pending_refs"]), 3, st_mid["pending_refs"])
        mid_job = next((j for j in res["jobs"] if j["conversation_id"] == child_mid), None)
        self.assertIsNotNone(mid_job)
        self.assertEqual(len(mid_job["pending_refs"]), 3)

        # Bounded max_rounds=1 on child_mid selects [u0]; ACKing it immediately advances reviewed_count
        # past mid-range deduped [t1, t2] straight to index 3 (leaving only [t3_diff, u4]).
        pr1 = it.prompt(VAULT, "claude", child_mid, max_rounds=1, include_organization=False, offline=True)
        self.assertEqual(len(pr1["pending_refs"]), 1)
        self.assertEqual(pr1["remaining_rounds"], 2)
        after_ack1 = conversation_review.acknowledge(VAULT, "claude", child_mid, pr1["through"], "no_value", "batch 1")
        self.assertEqual(after_ack1["reviewed_rounds"], 3, after_ack1)
        self.assertEqual(len(after_ack1["pending_refs"]), 2, after_ack1)

        # Next batch closes [t3_diff, u4].
        pr2 = it.prompt(VAULT, "claude", child_mid, max_rounds=5, include_organization=False, offline=True)
        self.assertEqual(len(pr2["pending_refs"]), 2)
        after_ack2 = conversation_review.acknowledge(VAULT, "claude", child_mid, pr2["through"], "no_value", "batch 2")
        self.assertEqual((after_ack2["reviewed_rounds"], after_ack2["pending_refs"]), (5, []))

        # A turn currently open in repair_pending is NOT treated as already reviewed for another conversation.
        p_rep, c_rep = self.sid + "-repp", self.sid + "-repc"
        tr_head = stamp_uuids(self.sid + "-srh", stamped(claude_round(p_rep, 98), old - 5))
        tr = stamp_uuids(self.sid + "-sr", stamped(claude_round(p_rep, 1), old))
        pp, pc = Path(TMP.name) / f"{p_rep}.jsonl", Path(TMP.name) / f"{c_rep}.jsonl"
        write_jsonl(pc, [dict(r, sessionId=c_rep) for r in tr])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", c_rep, str(pc), "capture-tests")["ok"])
        write_jsonl(pp, tr_head + tr)
        sp = conversation_capture.capture(VAULT, "claude", p_rep, str(pp), "capture-tests")
        self.assertEqual(sp["captured_rounds"], 2, sp)
        conversation_review.acknowledge(VAULT, "claude", p_rep, sp["through"], "no_value", "initial")
        with conversation_state.state_lock(VAULT, "claude", p_rep) as lp:
            sd = conversation_state.load_state(VAULT, lp, "claude", p_rep)
            sd["repair_pending"] = {sp["through"]: {"refs": [sd["rounds"][1]["ref"]], "reason": "correction"}}
            conversation_state.save_state(lp, sd)
        reviewed_map = it._reviewed_claude_turns(VAULT)
        uid_r = tr[0]["uuid"]
        self.assertFalse(any(u == uid_r for u, _h in reviewed_map))

        # #442 PR review P2 #3: Scope boundary — a turn closed in W1 (or unlanded) must NOT auto-close
        # a fork explicitly landed in another scope (Capture), whereas an unlanded target DOES close.
        s_w1, s_cap, s_unlanded = self.sid + "-sw1", self.sid + "-scap", self.sid + "-sunl"
        ts_head = stamp_uuids(self.sid + "-sh", stamped(claude_round(s_w1, 95), old - 5))
        ts_shared = stamp_uuids(self.sid + "-ss", stamped(claude_round(s_w1, 96), old))
        ts_uhead = stamp_uuids(self.sid + "-suh", stamped(claude_round(s_unlanded, 97), old - 5))
        pw1, pcap, punl = (Path(TMP.name) / f"{x}.jsonl" for x in (s_w1, s_cap, s_unlanded))
        write_jsonl(pcap, [dict(r, sessionId=s_cap) for r in ts_shared])
        write_jsonl(punl, ts_uhead + [dict(r, sessionId=s_unlanded) for r in ts_shared])
        write_jsonl(pw1, ts_head + ts_shared)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", s_cap, str(pcap), "cap-other", "00_Scope/Capture")["ok"])
        st_unl = conversation_capture.capture(VAULT, "claude", s_unlanded, str(punl), "unlanded-key")
        self.assertEqual((st_unl["space"], st_unl["captured_rounds"]), (None, 2), st_unl)
        st_w1 = conversation_capture.capture(VAULT, "claude", s_w1, str(pw1), "w1-only", "00_Scope/W1")
        self.assertEqual(st_w1["captured_rounds"], 2, st_w1)
        conversation_review.acknowledge(VAULT, "claude", s_w1, st_w1["through"], "no_value", "closed in W1")
        rev_scopes = it._reviewed_claude_turns(VAULT)
        self.assertEqual(it._close_deduped_claude(VAULT, s_cap, rev_scopes)[0], 0,
                         "explicitly different scope must not be auto-closed")
        self.assertEqual(len(conversation_capture.status(VAULT, "claude", s_cap)["pending_refs"]), 1)
        self.assertEqual(it._close_deduped_claude(VAULT, s_unlanded, rev_scopes)[0], 1,
                         "unlanded target closes against reviewed owner")
        self.assertEqual(len(conversation_capture.status(VAULT, "claude", s_unlanded)["pending_refs"]), 1)

        # #442 PR review 2nd round P2: changing s_w1's landing from W1 to Capture after reviewing
        # must NOT retroactively attribute its past W1 review (whether newly stamped or legacy unstamped)
        # to Capture, so s_cap stays unreviewed.
        with conversation_state.state_lock(VAULT, "claude", s_w1) as lp:
            sw1_state = conversation_state.load_state(VAULT, lp, "claude", s_w1)
            self.assertEqual(sw1_state["reviews"][-1]["review_scope"], "W1")
            sw1_state["reviews"][-1].pop("review_scope", None)   # also verify legacy freeze on space change
            conversation_state.save_state(lp, sw1_state)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", s_w1, str(pw1), "w1-only", "00_Scope/Capture")["ok"])
        sw1_relocated = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", s_w1), "claude", s_w1)
        self.assertEqual(sw1_relocated["space"], "00_Scope/Capture")
        self.assertEqual(sw1_relocated["reviews"][-1]["review_scope"], "W1")
        rev_after_move = it._reviewed_claude_turns(VAULT)
        self.assertEqual(it._close_deduped_claude(VAULT, s_cap, rev_after_move)[0], 0,
                         "relocated conversation must not retroactively close Capture fork")
        self.assertEqual(len(conversation_capture.status(VAULT, "claude", s_cap)["pending_refs"]), 1)

        # #442 PR review P2 #2: _drop_fork_rewound clears deduped marks for dropped turns, and
        # deduped_refs binds each entry to the deduplicated turn hash so changed words are never skipped.
        at = time.time() - 2 * 86400
        rw_parent, rw_path, rw_orig = self.fork(at, at + 100)
        with conversation_state.state_lock(VAULT, "claude", rw_parent) as lp:
            srw = conversation_state.load_state(VAULT, lp, "claude", rw_parent)
            dropped_ref = srw["rounds"][1]["ref"]
            srw["deduped"] = {dropped_ref: {"by": "other", "hash": srw["rounds"][1]["hash"], "at": "2026-11-01T00:00:00+09:00"}}
            conversation_state.save_state(lp, srw)
        copies = it._copies_by_parent(VAULT)[("claude", rw_parent)]
        self.assertEqual(it._drop_fork_rewound(VAULT, "claude", rw_parent, copies), 2)
        srw_after = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", rw_parent), "claude", rw_parent)
        self.assertNotIn("deduped", srw_after)
        # Even if a stale deduped entry had an old hash, deduped_refs ignores it when the round's hash differs.
        srw_after["deduped"] = {srw_after["rounds"][0]["ref"]: {"by": "other", "hash": "sha256:" + "0" * 64}}
        self.assertEqual(conversation_state.deduped_refs(srw_after), set())
