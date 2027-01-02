"""대화 포착과 검토의 수트의 한 갈래: 전사를 턴으로 읽기 — 완료·실패·끊김의 경계.

`tests/test_integration.py`의 `IntegrationTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import json
import os
import tempfile
import time
from pathlib import Path
from unittest import mock

from integration_cases.support import (
    claude_round, claude_row, codex_round, codex_user_item, evidenced, queued, stamped, TMP, VAULT
)
from osk import (integration as it, raw, transcripts, write, conversation_capture, conversation_cite,  # noqa: E402
                 conversation_review, conversation_state, response_growth)  # noqa: E402


class TurnCases:
    def test_a_repeated_read_is_reused_until_the_file_the_rules_or_the_idle_clock_change_it(self):
        at = time.time() - 7200
        rows = stamped(claude_round(self.sid, 1) + claude_round(self.sid, 2, finished=False), at)
        self.transcript(rows)

        def read(now, **rules):
            return transcripts.read(str(self.path), "claude", self.sid, rules={
                "since": None, "prompts_since": None, "harness_since": None, "wakes_since": None, "cuts": [], "now": now, **rules})
        first = read(at + 60)
        self.assertEqual(([r["completion"] for r in first["rounds"]], first["pending_tail"]), (["completed"], True))
        self.assertIs(read(at + 3600), first)
        self.assertIsNot(transcripts.read(str(self.path), "claude", self.sid), first)
        idle = read(at + transcripts.IDLE_CLOSE + 60)
        self.assertEqual([r["completion"] for r in idle["rounds"]], ["completed", "interrupted"])
        self.assertIs(read(at + transcripts.IDLE_CLOSE + 3600), idle)
        cut = read(at + 60, cuts=["tool-2"])
        self.assertEqual(cut["rounds"][1]["cut"], "tool-2")
        self.transcript(rows + stamped(claude_round(self.sid, 3), at + 60))
        self.assertEqual(len(read(at + 120, cuts=["tool-2"])["rounds"]), 3)

    def test_codex_history_rejects_missing_foreign_cyclic_and_partial_sources(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'CODEX_HOME': home}):
            folder = Path(home) / 'archived_sessions'
            folder.mkdir()
            parent = folder / f'rollout-parent-{self.sid}.jsonl'
            child = folder / f'rollout-child-{self.sid}_continuation.jsonl'
            header = {'type': 'session_meta', 'payload': {'id': self.sid}}
            body = ''.join(json.dumps(r) + '\n' for r in [header] + codex_round(1)).encode()
            base = {'thread_id': self.sid, 'end_byte_offset': len(body)}
            def child_bytes(value):
                return ''.join(json.dumps(r) + '\n' for r in [
                    {'type':'session_meta', 'payload':{'id':self.sid, 'history_base':value}}] + codex_round(2)).encode()
            child.write_bytes(child_bytes(base))
            for mode in ('missing', 'foreign', 'cycle', 'partial', 'oversized', 'invalid', 'ambiguous'):
                with self.subTest(mode=mode):
                    parent.write_bytes(body)
                    child.write_bytes(child_bytes(base))
                    if mode == 'missing':
                        parent.unlink()
                    elif mode == 'foreign':
                        parent.write_bytes(body.replace(self.sid.encode(), b'other-conversation'))
                    elif mode == 'cycle':
                        child.write_bytes(child_bytes(dict(base, thread_id='continuation')))
                    elif mode == 'partial':
                        child.write_bytes(child_bytes(dict(base, end_byte_offset=len(body)-2)))
                    elif mode == 'oversized':
                        child.write_bytes(child_bytes(dict(base, end_byte_offset=len(body)+1)))
                    elif mode == 'invalid':
                        child.write_bytes(child_bytes(dict(base, thread_id='../foreign')))
                    else:
                        (folder / f'rollout-copy-{self.sid}.jsonl').write_bytes(body)
                    with self.assertRaises((ValueError, FileNotFoundError)):
                        transcripts.read(str(child), 'codex', self.sid)

    def test_codex_compaction_only_turn_is_not_missing_dialogue(self):
        rows = [{'type':'session_meta', 'payload':{'id':self.sid}},
                {'type':'event_msg', 'payload':{'type':'task_started', 'turn_id':'compact'}},
                {'type':'compacted', 'payload':{'message':'internal summary'}},
                {'type':'event_msg', 'payload':{'type':'item_completed', 'thread_id':self.sid,
                    'turn_id':'compact', 'item':{'type':'ContextCompaction', 'id':'compact-item'}}},
                {'type':'event_msg', 'payload':{'type':'task_complete', 'turn_id':'compact', 'last_agent_message':None}}]
        self.transcript(rows + codex_round(1))
        captured = self.capture('codex')
        self.assertTrue(captured['ok'], captured)
        self.assertEqual(captured['captured_rounds'], 1)
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertEqual(parsed['diagnostics'], [])
        self.assertFalse(parsed['pending_tail'])
        # A real human turn with missing response still needs a diagnostic.
        rows.insert(2, {'type':'event_msg', 'payload':{'type':'user_message', 'message':'real question'}})
        self.transcript(rows)
        self.assertEqual(transcripts.read(str(self.path), 'codex', self.sid)['coverage']['skipped_turns'],
                         [{'id': 'compact', 'reason': 'missing native trace'}])

    def test_codex_closed_gaps_do_not_block_the_verified_turns_or_hide_an_open_tail(self):
        rows = [{"type": "session_meta", "payload": {"id": self.sid}}] + codex_round(1)
        empty = codex_round(2)
        empty[-1]["payload"]["last_agent_message"] = None
        commentary = codex_round(3)
        commentary[6]["payload"]["phase"] = "commentary"
        commentary[-1]["payload"]["last_agent_message"] = None
        rows += empty[:4] + empty[-1:] + commentary[:7] + commentary[-1:] + codex_round(4)
        self.transcript(rows)
        captured = self.capture("codex")
        self.assertEqual((captured["capture_error"], captured["capture_pending"]), (None, False))
        self.assertEqual(captured["coverage"]["skipped_turns"], [
            {"id": "turn-2", "reason": "missing native trace"},
            {"id": "turn-3", "reason": "missing final answer"}])
        job = it.prompt(VAULT, "codex", self.sid, include_organization=False)
        self.assertTrue(conversation_state.review_sources_ready(job))
        self.assertEqual(job["pending_refs"], [raw.native_ref("codex", self.sid, f"turn-{n}") for n in (1, 4)])
        reviewed = conversation_review.acknowledge(VAULT, "codex", self.sid, job["through"], "no_value", "Fixture.")
        self.assertEqual((reviewed["reviewed_rounds"], reviewed["pending"]), (2, False))
        self.transcript(rows + codex_round(5, finished=False))
        live = self.capture("codex")
        self.assertEqual((live["capture_pending"], live["capture_error"], live["appended"]), (True, None, 0))
        self.assertEqual(live["coverage"], captured["coverage"])

    def test_codex_reads_the_unnamed_answer_of_a_converted_chat(self):
        header = [{"type": "session_meta", "payload": {"id": self.sid}}]
        rows = codex_round(1)
        del rows[7]  # a converted chat has no agent_message event
        rows[-1]["payload"]["last_agent_message"] = None
        context = {"type": "response_item", "payload": {"type": "message", "role": "user",
                   "content": [{"type": "input_text", "text": "# Context from my IDE setup"}]}}
        for phase in ({}, {"phase": None}):
            rows[6]["payload"] = {**rows[6]["payload"], **phase}
            for before_end in ([], [context]):
                self.transcript(header + rows[:-1] + before_end + rows[-1:] + codex_round(2))
                parsed = transcripts.read(str(self.path), "codex", self.sid)
                self.assertEqual([(r["id"], r["completion"]) for r in parsed["rounds"]],
                                 [("turn-1", "completed"), ("turn-2", "completed")])
                self.assertIn("answer 1", parsed["rounds"][0]["agent"])
                self.assertNotIn("skipped_turns", parsed["coverage"])
        # Work after the message, or a message named as commentary, leaves no answer.
        named = json.loads(json.dumps(rows[6]))
        named["payload"]["phase"] = "commentary"
        for middle in (rows[6:7] + rows[4:6], [named], rows[6:7] + [named]):
            self.transcript(header + rows[:4] + middle + rows[-1:] + codex_round(2))
            parsed = transcripts.read(str(self.path), "codex", self.sid)
            self.assertEqual([r["id"] for r in parsed["rounds"]], ["turn-2"])
            self.assertEqual(parsed["coverage"]["skipped_turns"],
                             [{"id": "turn-1", "reason": "missing final answer"}])

    def test_failed_codex_turn_and_inputless_retry_keep_observed_evidence(self):
        failed = codex_round(1)
        failed[-1]['payload'].update(last_agent_message=None, error={'message':'at capacity'})
        retry = codex_round(2)
        del retry[2:4]
        self.transcript([{'type':'session_meta','payload':{'id':self.sid}}] + failed + retry)
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertEqual(parsed['diagnostics'], [])
        self.assertEqual([r['completion'] for r in parsed['rounds']], ['failed','completed'])
        self.assertIn('at capacity', parsed['rounds'][0]['agent'])
        self.assertIn('inputless_after_terminal', parsed['rounds'][1]['user'])
        self.assertIn('turn-1', parsed['rounds'][1]['user'])
        self.assertIn('"results": 1', parsed['rounds'][1]['agent'])     # the tool result, by reference

    def test_goal_and_silent_heartbeat_are_labeled_native_triggers(self):
        goal = codex_round(1)
        goal[2]['payload']['internal_chat_message_metadata_passthrough'] = {
            'turn_id':'turn-1', 'content_item_kinds':['goal.internal_context']}
        goal.pop(3)
        heartbeat = codex_round(2)
        heartbeat[2] = {'type':'response_item','payload':{
            'type':'function_call_output','name':'automation_update','namespace':'codex_app',
            'output':'<heartbeat>inspect current state</heartbeat>',
            'internal_chat_message_metadata_passthrough':{'turn_id':'turn-2'}}}
        heartbeat.pop(3)
        heartbeat[-3]['payload'].update(phase='final_answer',content=[{'type':'output_text','text':''}])
        heartbeat[-1]['payload']['last_agent_message'] = None
        rows = [{'type':'session_meta','payload':{'id':self.sid}}] + goal + heartbeat
        self.transcript(rows)
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertEqual(parsed['diagnostics'], [])
        self.assertEqual(len(parsed['rounds']), 2)
        self.assertIn('goal', parsed['rounds'][0]['user'])
        self.assertIn('heartbeat', parsed['rounds'][1]['user'])
        self.assertIn('task_complete', parsed['rounds'][1]['agent'])
        goal[2]['payload']['internal_chat_message_metadata_passthrough']['turn_id'] = 'foreign'
        self.transcript(rows)
        with self.assertRaises(ValueError):
            transcripts.read(str(self.path), 'codex', self.sid)

    def test_superseded_turn_is_partial_and_open_tail_stays_pending(self):
        self.transcript([{'type':'session_meta','payload':{'id':self.sid}}]
                        + codex_round(1, finished=False) + codex_round(2, finished=False))
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertEqual([r['completion'] for r in parsed['rounds']], ['interrupted'])
        self.assertTrue(parsed['pending_tail'])
        self.assertIn('superseded', parsed['rounds'][0]['agent'])
        tail = codex_round(3, finished=False)
        del tail[2:4]
        self.transcript([{'type':'session_meta','payload':{'id':self.sid}}] + tail)
        self.assertTrue(transcripts.read(str(self.path), 'codex', self.sid)['pending_tail'])


    def test_claude_completion_and_tool_results(self):
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2, finished=False))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["captured_rounds"], 1)
        self.assertTrue(st["capture_pending"])
        self.assertFalse(raw.record_path(VAULT, "Capture", st["record"]).exists())  # tracking copies no dialogue
        [turn] = self.turns()
        text = turn["user"] + "\n" + turn["agent"]
        self.assertNotIn("evidence result", text)
        self.assertIn("tool_evidence_ref", text)
        self.assertIn('"calls": 1', text)
        self.assertIn("answer 1", text)
        self.assertNotIn("question 2", text)


    def test_a_record_split_by_raw_newlines_is_rejoined(self):
        # Copying a parent's history, Claude Code wrote each U+2028 in a string as a raw line
        # end: one record over three lines (#243). The breaks read back as U+2028 (#252).
        rows = claude_round(self.sid, 1) + claude_round(self.sid, 2)
        rows[4]["message"]["content"][0]["text"] = "answer  one"
        self.transcript(rows)
        intact = transcripts.read(str(self.path), "claude", self.sid)
        split = self.path.read_bytes().replace(b"answer\\u2028\\u2028one", b"answer\n\none")
        self.assertNotEqual(split, self.path.read_bytes())
        self.path.write_bytes(split)
        parsed = transcripts.read(str(self.path), "claude", self.sid)
        self.assertEqual([(r["id"], r["user"], r["agent"]) for r in parsed["rounds"]],
                         [(r["id"], r["user"], r["agent"]) for r in intact["rounds"]])
        self.assertEqual(parsed["diagnostics"], [])
        self.assertFalse(parsed["pending_tail"])
        self.assertEqual(parsed["coverage"]["rejoined_lines"], [[5, 7]])
        # A break between tokens was never a U+2028: it reads as the raw newline it is.
        lines = split.splitlines(keepends=True)
        self.path.write_bytes(lines[0].replace(b'", ', b'",\n ', 1) + b"".join(lines[1:]))
        parsed = transcripts.read(str(self.path), "claude", self.sid)
        self.assertEqual([(r["id"], r["user"], r["agent"]) for r in parsed["rounds"]],
                         [(r["id"], r["user"], r["agent"]) for r in intact["rounds"]])
        self.assertEqual(parsed["coverage"]["rejoined_lines"], [[1, 2], [6, 8]])
        # A complete line no following lines complete still stops the read.
        self.path.write_bytes(b"".join(lines[:7] + [b'{"type": "user", "sess\n'] + lines[7:]))
        with self.assertRaisesRegex(ValueError, "unreadable transcript record at line 8"):
            transcripts.read(str(self.path), "claude", self.sid)

    def test_end_turn_thinking_is_not_a_final_response(self):
        self.transcript(claude_round(self.sid, 1)[:-1])
        parsed = transcripts.read(str(self.path), "claude", self.sid)
        self.assertEqual(parsed["rounds"], [])
        self.assertTrue(parsed["pending_tail"])

    def test_idle_claude_turn_closes_as_interrupted_and_keeps_its_boundary(self):
        # Claude records nothing that ends an abandoned turn (2026-10-07 decision B): after
        # 12 hours without a row it closes as interrupted at its last row, and the stored cut
        # keeps that boundary when the conversation goes on, whichever way it goes on.
        base = time.time() - 13 * 3600
        first = stamped(claude_round(self.sid, 1) + claude_round(self.sid, 2, finished=False), base)
        self.transcript(first)
        st = self.capture()
        self.assertTrue(st["ok"], st)
        self.assertFalse(st["capture_pending"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual([r["completion"] for r in s["rounds"]], ["completed", "interrupted"])
        self.assertEqual(s["rounds"][1]["cut"], "result-2")
        closed = s["rounds"][1]
        turn = self.turns(rules=conversation_capture.turn_rules(s))[1]
        self.assertIn("question 2", turn["user"])
        # the same turn goes on (its row stamped before the close: only the cut keeps the
        # boundary), then a new prompt follows
        more = (stamped([claude_row(self.sid, "assistant", [{"type": "text", "text": "late answer 2"}],
                                    "late-2", "end_turn", "final-late-2")], base + 60)
                + stamped(claude_round(self.sid, 3), time.time()))
        self.transcript(first + more)
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["rounds"][1], closed, "a later row moved the closed boundary")
        self.assertEqual([r["completion"] for r in s["rounds"]],
                         ["completed", "interrupted", "completed", "completed"])
        parsed = transcripts.read(str(self.path), "claude", self.sid, rules=conversation_capture.turn_rules(s))
        self.assertEqual(parsed["rounds"][2]["continued_from"], closed["id"])
        self.assertIn("late answer 2", parsed["rounds"][2]["agent"])
        self.assertIn("question 3", parsed["rounds"][3]["user"])
        # the closed turn still acknowledges against the transcript
        self.assertEqual(len(conversation_review._verify_native(VAULT, s, s["rounds"])), 4)

    def test_claude_turn_rules_start_after_the_turns_already_tracked(self):
        # A conversation tracked before this engine keeps its boundaries: there an unfinished
        # turn and the prompt that followed it a day later are one round.
        old = time.time() - 40 * 3600
        merged = (stamped(claude_round(self.sid, 1, finished=False)
                          + queued(self.sid, "q-1", "while you work, note this"), old)
                  + stamped(claude_round(self.sid, 2), old + 13 * 3600))
        self.transcript(merged)
        with mock.patch.object(conversation_capture, "turn_rules", return_value=None):
            self.assertTrue(self.capture()["ok"])
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        before = list(s["rounds"])
        self.assertEqual([r["id"] for r in before], ["user-1:final-2"])
        self.assertNotIn("turns_since", s)
        # after the update: the stored round reads as it was; new turns follow the new rules
        later = stamped(claude_round(self.sid, 3, finished=False), old + 20 * 3600) + stamped(
            claude_round(self.sid, 4)[:1] + queued(self.sid, "q-4", "and also this")
            + queued(self.sid, "n-4", "a background task ended", kind="task-notification")
            + queued(self.sid, "d-4", "sent as its own prompt", reason="dequeued")
            + claude_round(self.sid, 4)[1:], old + 34 * 3600)
        self.transcript(merged + later)
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["turns_since"], "user-1:final-2")
        self.assertEqual(s["rounds"][0], before[0], "the tracked round changed under the new rules")
        self.assertEqual([r["completion"] for r in s["rounds"]], ["completed", "interrupted", "completed"])
        turns = self.turns(rules=conversation_capture.turn_rules(s))
        self.assertNotIn("while you work", turns[0]["user"])
        self.assertIn("and also this", turns[2]["user"])
        self.assertNotIn("background task", turns[2]["user"])
        self.assertNotIn("its own prompt", turns[2]["user"])

    def test_claude_prompt_after_a_tool_ended_turn_opens_its_own_round(self):
        # #218: a turn that ends in a tool call (the app's next-step box, ScheduleWakeup) has
        # no end_turn. The next prompt (another promptId) closes it at its last row, so the
        # words seen while it was open stay its words; an interruption keeps its promptId.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        one = prompted(claude_round(self.sid, 1, finished=False), "p1")
        self.transcript(one)
        self.assertTrue(self.capture()["ok"])
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["rounds"], [])
        tail = transcripts.read(str(self.path), "claude", self.sid, rules=conversation_capture.turn_rules(s))["tail"]
        stop = claude_row(self.sid, "user", [{"type": "text", "text": "[Request interrupted by user for tool use]"}], "stop-2")
        later = (prompted(claude_round(self.sid, 2, finished=False) + [stop], "p2")
                 + prompted(claude_round(self.sid, 3), "p3"))
        self.transcript(one + later)
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual([(r["id"], r["completion"]) for r in s["rounds"]],
                         [("user-1:result-1", "completed"), ("user-2:stop-2", "interrupted"),
                          ("user-3:final-3", "completed")])
        rounds = transcripts.read(str(self.path), "claude", self.sid, rules=conversation_capture.turn_rules(s))["rounds"]
        self.assertEqual(rounds[0]["user"], tail["user"], "the next prompt joined the closed turn")
        self.assertIn("[Request interrupted", rounds[1]["user"])
        self.assertIn("question 3", rounds[2]["user"])

    def test_claude_prompt_rule_starts_after_the_turns_already_tracked(self):
        # #218: a conversation tracked before the rule keeps its boundaries — there a turn
        # that ended in a tool call and the prompt after it are one round.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        merged = prompted(claude_round(self.sid, 1, finished=False), "p1") + prompted(claude_round(self.sid, 2), "p2")
        self.transcript(merged)
        with mock.patch.object(conversation_capture, "turn_rules", return_value=None):
            self.assertTrue(self.capture()["ok"])
        before = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)["rounds"]
        self.assertEqual([r["id"] for r in before], ["user-1:final-2"])
        self.transcript(merged + prompted(claude_round(self.sid, 3, finished=False), "p3")
                        + prompted(claude_round(self.sid, 4), "p4"))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["prompts_since"], "user-1:final-2")
        self.assertEqual(s["rounds"][0], before[0], "the tracked round changed under the new rule")
        self.assertEqual([r["id"] for r in s["rounds"]], ["user-1:final-2", "user-3:result-3", "user-4:final-4"])

    def test_claude_notice_sent_as_a_prompt_is_not_the_users_turn(self):
        # #275: the notice neither closes the open turn nor joins its words. Work it starts with
        # no turn open is a round without the user's words, and cite's count skips that round.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        rows = (prompted(claude_round(self.sid, 1, finished=False), "p1") + [self.notice("n-1", "pn1")]
                + prompted(claude_round(self.sid, 1)[3:], "p1") + [self.notice("n-2", "pn2")]
                + [claude_row(self.sid, "assistant", [{"type": "text", "text": "the task ended"}],
                              "after-2", "end_turn", "final-n2")]
                + prompted(claude_round(self.sid, 3), "p3"))
        self.transcript(rows)
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertIsNone(s["harness_since"])
        self.assertEqual([r["id"] for r in s["rounds"]], ["user-1:final-1", "n-2:final-n2", "user-3:final-3"])
        turns = self.turns(rules=conversation_capture.turn_rules(s))
        self.assertNotIn("task-notification", turns[0]["user"])
        self.assertIn("question 1", turns[0]["user"])
        self.assertEqual(turns[1]["user"], "")
        self.assertIn("the task ended", turns[1]["agent"])
        self.assertEqual(conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-2")["turn"], "user-1")
        self.assertEqual(conversation_cite.cite(VAULT, f"claude/{self.sid}")["turn"], "user-3")

    def test_claude_notice_rule_starts_after_the_turns_already_tracked(self):
        # #275: rounds an engine without the rule tracked keep their boundaries and words.
        prompted = lambda rows, pid: [{**r, "promptId": pid} for r in rows]
        old = (prompted(claude_round(self.sid, 1, finished=False), "p1") + [self.notice("n-1", "pn1")]
               + prompted(claude_round(self.sid, 1)[3:], "p1"))
        self.transcript(old)
        legacy = {"since": None, "prompts_since": None}   # turn and prompt rules, no notice rule
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(self.capture()["ok"])
        before = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)["rounds"]
        self.assertEqual([r["id"] for r in before], ["user-1:result-1", "n-1:final-1"])
        self.transcript(old + prompted(claude_round(self.sid, 2, finished=False), "p2")
                        + [self.notice("n-2", "pn2")] + prompted(claude_round(self.sid, 2)[3:], "p2"))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["harness_since"], "n-1:final-1")
        self.assertEqual(s["rounds"][:2], before, "the tracked rounds changed under the new rule")
        self.assertEqual([r["id"] for r in s["rounds"][2:]], ["user-2:final-2"])

    def peer(self, uid, text="another session's words"):
        return {**claude_row(self.sid, "user", text, uid), "isMeta": True, "origin": {"kind": "peer"}, "promptId": "p-" + uid}

    def test_claude_reply_no_prompt_asked_for_is_a_round_without_the_users_words(self):
        # #534: Stop counted these answers toward the next review, but no turn held them. A row nobody
        # answers opens nothing, and one that arrives during a turn stays out of the user's words.
        rows = ([self.peer("caveat")] + claude_round(self.sid, 1, finished=False) + [self.peer("during")]
                + claude_round(self.sid, 1)[3:] + [self.peer("woke")]
                + [claude_row(self.sid, "assistant", [{"type": "tool_use", "id": "t", "name": "probe", "input": {}}], "w-1", "tool_use", "m-w1"),
                   claude_row(self.sid, "user", [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}], "w-2"),
                   claude_row(self.sid, "assistant", [{"type": "text", "text": "done for the other session"}], "w-3", "end_turn", "final-w")]
                + [{**claude_row(self.sid, "user", "summary", "compacted"), "isCompactSummary": True},
                   claude_row(self.sid, "assistant", [{"type": "text", "text": "went on"}], "c-1", "end_turn", "final-c")]
                + [self.peer("unanswered")] + claude_round(self.sid, 2))
        self.transcript([{**r, "message": {**r["message"], "model": "source-model"}} for r in rows])
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual([r["id"] for r in s["rounds"]],
                         ["user-1:final-1", "woke:final-w", "compacted:final-c", "user-2:final-2"])
        turns = self.turns(rules=conversation_capture.turn_rules(s))
        self.assertEqual([t["user"] for t in turns[1:3]], ["", ""])
        self.assertIn("done for the other session", turns[1]["agent"])
        # The first reply opens the turn, and its own tool call is part of it.
        for part in ('"calls": 1', '"results": 1', '"tools": ["probe"]'):
            self.assertIn(part, turns[1]["agent"])
        self.assertNotIn("another session's words", "".join(t["user"] + t["agent"] for t in turns))
        self.assertEqual(conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-2")["turn"], "user-1")
        # Every answer Stop counts now belongs to a turn.
        finals = response_growth.profile(VAULT, str(self.path), "claude", self.sid)["finals"]
        self.assertEqual(finals, [r["id"].split(":")[1] for r in s["rounds"]])

    def test_claude_wake_rule_starts_after_the_turns_already_tracked(self):
        # An engine without the rule tracked turn 2 right after turn 1; the reply between them stays out.
        woken = lambda n: [self.peer(f"woke-{n}"), claude_row(self.sid, "assistant", [{"type": "text", "text": "ok"}],
                                                              f"w-{n}", "end_turn", f"final-w{n}")]
        old = claude_round(self.sid, 1) + woken(1) + claude_round(self.sid, 2)
        self.transcript(old)
        legacy = {"since": None, "prompts_since": None, "harness_since": None}
        with mock.patch.object(conversation_capture, "turn_rules", return_value={**legacy, "cuts": [], "now": time.time()}), \
                mock.patch.object(conversation_capture, "_copied_since", return_value=legacy):
            self.assertTrue(self.capture()["ok"])
        state = lambda: conversation_state.load_state(
            VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        before = state()["rounds"]
        self.assertEqual([r["id"] for r in before], ["user-1:final-1", "user-2:final-2"])
        self.transcript(old + woken(2))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        s = state()
        self.assertEqual(s["wakes_since"], "user-2:final-2")
        self.assertEqual(s["rounds"][:2], before, "the tracked rounds changed under the new rule")
        self.assertEqual([r["id"] for r in s["rounds"][2:]], ["woke-2:final-w2"])
        self.assertEqual(self.capture()["appended"], 0)

    def test_recent_claude_tail_stays_open_until_the_conversation_ends(self):
        self.transcript(stamped(claude_round(self.sid, 1, finished=False), time.time() - 3600))
        ago = time.time() - 13 * 3600
        os.utime(self.path, (ago, ago))   # the file is not touched again: its fingerprint holds
        st = self.capture()
        self.assertTrue(st["capture_pending"])
        self.assertEqual(st["captured_rounds"], 0)
        # twelve hours on, the scheduled catch-up reads the unchanged file once more and closes it
        with mock.patch.object(time, "time", return_value=time.time() + 12 * 3600):
            out = it.catchup(VAULT, limit=100)
        self.assertIn(self.sid, [j["conversation_id"] for j in out["jobs"]], out)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual([r["completion"] for r in s["rounds"]], ["interrupted"])
        self.assertFalse(s["capture_pending"])

    def test_absorbed_message_moves_the_idle_clock_and_its_cut_keeps_the_words(self):
        # #164 review: the message is the turn's latest activity, and a cut stored at it
        # closes the turn after its words on every later read.
        base = time.time() - 23 * 3600 - 120
        self.transcript(stamped(claude_round(self.sid, 1, finished=False), base)
                        + stamped(queued(self.sid, "q-1", "one more thing"), base + 11 * 3600))
        with mock.patch.object(time, "time", return_value=base + 12 * 3600 + 60):
            st = self.capture()
        self.assertTrue(st["capture_pending"], "the idle clock ignored the message")
        st = self.capture()
        self.assertFalse(st["capture_pending"], st)
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "claude", self.sid), "claude", self.sid)
        self.assertEqual(s["rounds"][0]["cut"], "q-1")
        self.assertIn("one more thing", self.turns(rules=conversation_capture.turn_rules(s))[0]["user"])
        self.assertEqual(len(conversation_review._verify_native(VAULT, s, s["rounds"])), 1)

    def test_codex_requires_matching_task_complete(self):
        self.transcript([{"type": "session_meta", "payload": {"id": self.sid}}] + codex_round(1) + codex_round(2, finished=False))
        st = self.capture("codex")
        self.assertEqual(st["captured_rounds"], 1)
        self.assertTrue(st["capture_pending"])
        [turn] = self.turns("codex")
        text = turn["user"] + "\n" + turn["agent"]
        self.assertIn("tool_evidence_ref", text)
        self.assertNotIn("evidence result", text)
        self.assertEqual(text.count("question 1"), 1)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "wrong", "last_agent_message": "answer"}}) + "\n")
        self.assertFalse(self.capture("codex")["ok"])


    def test_codex_native_user_item_capture_and_replay(self):
        rows = codex_round(1)
        rows[3] = codex_user_item(self.sid, 1, "question 1")
        self.transcript([{"type": "session_meta", "payload": {"id": self.sid}}] + rows)
        captured = self.capture("codex")
        self.assertEqual(captured["captured_rounds"], 1, captured)
        self.assertFalse(captured["capture_pending"], captured)
        [turn] = self.turns("codex")
        text = turn["user"] + "\n" + turn["agent"]
        self.assertEqual(text.count("question 1"), 1)
        self.assertNotIn("evidence result", text)
        self.assertIn("tool_evidence_ref", text)
        self.assertIn("answer 1", text)
        self.assertEqual(self.capture("codex")["appended"], 0)


    def test_codex_mixed_user_envelopes_preserve_distinct_inputs(self):
        header = [{"type": "session_meta", "payload": {"id": self.sid}}]
        rows = codex_round(1)
        legacy, native = rows[3], codex_user_item(self.sid, 1, "question 1")

        def parse(inputs):
            self.transcript(header + rows[:3] + inputs + rows[4:])
            return transcripts.read(str(self.path), "codex", self.sid)["rounds"][0]

        expected = parse([legacy])
        for inputs in ([legacy, native], [native, legacy]):
            actual = parse(inputs)
            self.assertEqual(actual["user"], expected["user"])
            self.assertEqual(actual["agent"], expected["agent"])
        distinct = codex_user_item(self.sid, 1, "independent correction")
        actual = parse([distinct, legacy, native])
        self.assertLess(actual["user"].index("independent correction"), actual["user"].index("question 1"))
        self.assertEqual(actual["user"].count("question 1"), 1)
        self.assertEqual(parse([legacy, legacy, native, native])["user"].count("question 1"), 2)
        rich = codex_user_item(self.sid, 1, "question 1")
        rich["payload"]["item"]["content"].append({"type": "image", "url": "https://example.invalid/image"})
        self.assertIn("attachment_ref", parse([legacy, rich])["user"])


    def test_codex_native_identity_and_completion_boundaries(self):
        header = [{"type": "session_meta", "payload": {"id": self.sid}}]
        rows = codex_round(1)
        native = codex_user_item(self.sid, 1, "question 1")
        for field in ("thread_id", "turn_id"):
            wrong = json.loads(json.dumps(native))
            wrong["payload"][field] = "another-conversation-or-turn"
            self.transcript(header + rows[:3] + [wrong] + rows[4:])
            with self.assertRaisesRegex(ValueError, "user item identity mismatch"):
                transcripts.read(str(self.path), "codex", self.sid)
        self.transcript(header + rows[:3] + [native] + rows[4:-1])
        parsed = transcripts.read(str(self.path), "codex", self.sid)
        self.assertEqual(parsed["rounds"], [])
        self.assertTrue(parsed["pending_tail"])
        aborted = {"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "turn-1"}}
        self.transcript(header + rows[:3] + [native, aborted])
        self.assertEqual(transcripts.read(str(self.path), "codex", self.sid)["rounds"][0]["completion"], "aborted")
        # response_item user also carries injected context; it is not a fallback prompt.
        # Its user.text mark is no proof either: a parent agent's instruction has the same one.
        for meta in ({}, {"turn_id": "turn-1", "content_item_kinds": ["user.text"]}):
            rows[2]["payload"]["internal_chat_message_metadata_passthrough"] = meta
            self.transcript(header + rows[:3] + rows[4:])
            parsed = transcripts.read(str(self.path), "codex", self.sid)
            self.assertEqual(parsed["rounds"], [])
            self.assertEqual(parsed["coverage"]["skipped_turns"],
                             [{"id": "turn-1", "reason": "missing input for completed turn"}])

    def test_aborted_turn_is_separate_terminal_evidence(self):
        rows = [{"type": "session_meta", "payload": {"id": self.sid}}] + codex_round(1, finished=False)
        rows += [{"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "turn-1", "reason": "interrupted"}}] + codex_round(2)
        self.transcript(rows)
        st = self.capture("codex")
        self.assertTrue(st["ok"], st)
        self.assertFalse(st["capture_pending"])
        self.assertEqual(st["captured_rounds"], 2)
        self.assertEqual(st["aborted_rounds"], 1)
        first, second = (t["user"] + "\n" + t["agent"] for t in self.turns("codex"))
        self.assertIn("turn_aborted", first)
        self.assertIn("question 1", first)
        self.assertNotIn("question 1", second)
        self.assertFalse(self.capture("codex")["capture_pending"])
        unknown = codex_round(3, finished=False)
        del unknown[2:4]
        self.transcript([{"type":"session_meta","payload":{"id":self.sid}}] + unknown
                        + [{"type":"event_msg","payload":{"type":"turn_aborted","turn_id":"turn-3"}}])
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertFalse(parsed['pending_tail'])
        self.assertEqual(parsed['coverage']['skipped_turns'],
                         [{'id': 'turn-3', 'reason': 'missing input for aborted turn'}])
        # Session initialization may abort before any user/agent activity.
        self.transcript([{"type":"session_meta","payload":{"id":self.sid}}, unknown[0],
                         {"type":"response_item","payload":{"type":"message","role":"user",
                          "content":[{"type":"input_text","text":"environment metadata"}],
                          "internal_chat_message_metadata_passthrough":{
                              "content_item_kinds":["environments.environment_context"],"turn_id":"turn-3"}}},
                         {"type":"event_msg","payload":{"type":"turn_aborted","turn_id":"turn-3"}}])
        parsed = transcripts.read(str(self.path), 'codex', self.sid)
        self.assertEqual((parsed['rounds'],parsed['diagnostics'],parsed['pending_tail']), ([],[],False))


    def test_all_tool_payloads_are_references_and_dialogue_stays(self):
        rows = claude_round(self.sid, 1)
        rows[1]["message"]["content"][0].update(name="Read", input={"file_path": "C:/private/source.txt"})
        rows[2]["message"]["content"][0]["content"] = "FILE_FULL_CONTENT_MUST_NOT_COPY"
        more = claude_round(self.sid, 2)
        more[1]["message"]["content"][0].update(name="Bash", input={"command": "mixed command"})
        more[2]["message"]["content"][0]["content"] = "MIXED_OUTPUT_MUST_NOT_COPY"
        self.transcript(rows + more + claude_round(self.sid, 3))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        text = "\n".join(t["user"] + "\n" + t["agent"] for t in self.turns())
        self.assertNotIn("FILE_FULL_CONTENT_MUST_NOT_COPY", text)
        self.assertNotIn("MIXED_OUTPUT_MUST_NOT_COPY", text)
        self.assertNotIn("C:/private/source.txt", text)
        self.assertIn("Read", text)
        self.assertIn("native_result", text)
        self.assertIn("sha256", text)
        self.assertNotIn("evidence result", text)
        self.assertIn("answer 3", text)
        self.assertEqual(st["coverage"]["mode"], "tool-output-reference")


    def test_codex_structured_read_reference_and_abort_without_reply(self):
        rows = [{"type": "session_meta", "payload": {"id": self.sid}}] + codex_round(1)
        rows[5]["payload"].update(name="mcp__osk__read_node", arguments=json.dumps({"name": "source-node"}))
        rows[6]["payload"]["output"] = "NODE_FULL_CONTENT_MUST_NOT_COPY"
        rows += [{"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-2"}},
                 {"type": "event_msg", "payload": {"type": "user_message", "message": "cancel before reply"}},
                 {"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "turn-2"}}]
        self.transcript(rows)
        st = self.capture("codex")
        self.assertEqual(st["captured_rounds"], 2, st)
        first, second = self.turns("codex")
        text = first["user"] + "\n" + first["agent"]
        self.assertNotIn("NODE_FULL_CONTENT_MUST_NOT_COPY", text)
        self.assertIn("mcp__osk__read_node", text)
        self.assertIn("tool_evidence_ref", text)
        self.assertIn("turn_aborted", second["agent"])

    def test_identical_text_distinct_native_turns_are_not_replay(self):
        rows = []
        for n in (1, 2, 3):
            pair = [{"type": "user", "sessionId": self.sid, "uuid": f"user-{n}",
                     "message": {"role": "user", "content": "same question"}},
                    {"type": "assistant", "sessionId": self.sid, "uuid": f"assistant-{n}",
                     "message": {"role": "assistant", "id": f"message-{n}", "stop_reason": "end_turn",
                                 "content": [{"type": "text", "text": "same answer"}]}}]
            rows += pair
            self.transcript(rows)
            st = self.capture()
            self.assertTrue(st["ok"], st)
            self.assertEqual(st["appended"], 1)
            self.assertEqual(st["captured_rounds"], n)
        self.transcript(rows + pair)
        st = self.capture()
        self.assertEqual(st["appended"], 0)
        self.assertEqual(st["captured_rounds"], 3)
        parsed = transcripts.read(str(self.path), "claude", self.sid)
        raw.append_rounds(VAULT, "capture-tests", self.sid + "-manual", [parsed["rounds"][-1]])
        with self.assertRaises(write.WriteError):
            raw.append_rounds(VAULT, "capture-tests", self.sid + "-manual", [parsed["rounds"][-1]])

    def test_codex_paginated_history_keeps_receipts_and_byte_boundary(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'CODEX_HOME': home}):
            folder = Path(home) / 'sessions/2026/09/21'
            folder.mkdir(parents=True)
            parent = folder / f'rollout-first-{self.sid}.jsonl'
            child = folder / f'rollout-second-{self.sid}_continuation.jsonl'
            header = {'type': 'session_meta', 'payload': {'id': self.sid}}
            parent.write_text(''.join(json.dumps(r) + '\n' for r in [header] + codex_round(1)), encoding='utf-8')
            first = conversation_capture.capture(VAULT, 'codex', self.sid, str(parent), 'capture-tests')
            conversation_review.acknowledge(VAULT, 'codex', self.sid, first['through'], 'no_value', 'synthetic fixture')
            before = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'codex', self.sid), 'codex', self.sid)
            offset = parent.stat().st_size
            # The declared history excludes later events in the ancestor file.
            with parent.open('a', encoding='utf-8') as f:
                f.write(''.join(json.dumps(r) + '\n' for r in codex_round(99)))
            child_header = {'type': 'session_meta', 'payload': {'id': self.sid,
                'history_base': {'thread_id': self.sid, 'end_byte_offset': offset}}}
            child.write_text(''.join(json.dumps(r) + '\n' for r in [child_header] + codex_round(2)), encoding='utf-8')
            child_name = '\\\\?\\' + str(child.resolve()) if os.name == 'nt' else str(child)
            captured = conversation_capture.capture(VAULT, 'codex', self.sid, child_name, 'capture-tests')
            self.assertTrue(captured['ok'], captured)
            self.assertEqual((captured['appended'], captured['captured_rounds'], captured['reviewed_rounds']), (1, 2, 1))
            after = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'codex', self.sid), 'codex', self.sid)
            self.assertEqual(after['rounds'][:1], before['rounds'])
            self.assertEqual(after['reviews'], before['reviews'])
            self.assertEqual(after['snapshots'][first['through']], before['snapshots'][first['through']])
            self.assertEqual([r['id'] for r in after['rounds']], ['turn-1', 'turn-2'])
            self.assertNotIn('question 99', json.dumps(transcripts.read(str(child), 'codex', self.sid)['dialogue_v1']))
            self.assertFalse(raw.record_path(VAULT, 'Capture', captured['record']).exists())
            self.assertEqual(conversation_capture.capture(VAULT, 'codex', self.sid, str(child), 'capture-tests')['appended'], 0)
            # A lost local cursor tracks the same original turns again, under the same refs.
            refs = [r['ref'] for r in after['rounds']]
            conversation_state.state_path(VAULT, 'codex', self.sid).unlink()
            rebuilt = conversation_capture.capture(VAULT, 'codex', self.sid, str(child), 'capture-tests')
            self.assertEqual((rebuilt['appended'], rebuilt['pending_refs']), (2, refs))

    def test_codex_missing_ancestor_keeps_tracked_turns_pending(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'CODEX_HOME':home}):
            parent = Path(home) / f'rollout-parent-{self.sid}.jsonl'
            child = Path(home) / f'rollout-child-{self.sid}_next.jsonl'
            header = {'type':'session_meta','payload':{'id':self.sid}}
            parent.write_text(''.join(json.dumps(r)+'\n' for r in [header] + codex_round(1)), encoding='utf-8')
            header['payload']['history_base'] = {'thread_id':self.sid,'end_byte_offset':parent.stat().st_size}
            child.write_text(''.join(json.dumps(r)+'\n' for r in [header] + codex_round(2)), encoding='utf-8')
            first = conversation_capture.capture(VAULT, 'codex', self.sid, str(child), 'capture-tests')
            self.assertTrue(first['ok'], first)
            parent.unlink()
            listed = it.list_pending(VAULT, 100)
            self.assertFalse(listed['ok'])
            self.assertTrue(any('history_base' in e['error'] for e in listed['errors']))
            # An offline worker has no copy of these turns; they wait for their own conversation.
            self.assertNotIn(self.sid, [j['conversation_id'] for j in listed['jobs']])
            caught = it.catchup(VAULT, 100)
            capture = next(c for c in caught['captures'] if c['conversation_id'] == self.sid)
            self.assertFalse(capture['ok'])
            self.assertIn('history_base', capture['capture_error'])
            self.assertNotIn(self.sid, [j['conversation_id'] for j in caught['jobs']])
            st = conversation_capture.status(VAULT, 'codex', self.sid)
            self.assertEqual((st['pending_refs'], st['reviewed_rounds']), (first['pending_refs'], 0))

    def test_codex_recovered_past_turn_follows_tracked_turns(self):
        native = codex_round(2)
        native[3] = codex_user_item(self.sid, 2, 'question 2')
        self.transcript([{'type':'session_meta','payload':{'id':self.sid}}]
                        + codex_round(1) + native + codex_round(3))
        # An older parser skipped turn-2; the cursor tracked the others in its order.
        older = dict(transcripts.read(str(self.path), 'codex', self.sid))
        older['rounds'] = [r for r in older['rounds'] if r['id'] != 'turn-2']
        with mock.patch.object(transcripts, 'read', return_value=older):
            first = self.capture('codex')
        self.assertEqual(first['captured_rounds'], 2)
        conversation_review.acknowledge(VAULT, 'codex', self.sid, first['through'], 'no_value', 'fixture turns only')
        old = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'codex', self.sid), 'codex', self.sid)
        captured = self.capture('codex')
        self.assertTrue(captured['ok'], captured)
        self.assertEqual((captured['appended'], captured['reviewed_rounds']), (1, 2))
        state = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'codex', self.sid), 'codex', self.sid)
        self.assertEqual(state['rounds'][:2], old['rounds'])
        self.assertEqual(state['reviews'], old['reviews'])
        self.assertEqual([r['id'] for r in state['rounds']], ['turn-1', 'turn-3', 'turn-2'])
        self.assertEqual(captured['pending_refs'], [raw.native_ref('codex', self.sid, 'turn-2')])
        # Without the local cursor, the turns are tracked again in transcript order.
        conversation_state.state_path(VAULT, 'codex', self.sid).unlink()
        rebuilt = self.capture('codex')
        self.assertEqual((rebuilt['ok'], rebuilt['appended']), (True, 3))

    def test_open_kiro_and_antigravity_turns_are_cited_under_their_final_ids(self):
        step = lambda i, typ, text: {"step_index": i, "source": "x", "type": typ, "status": "DONE", "content": text}
        steps = [step(0, "USER_INPUT", "<USER_REQUEST>\nfirst\n</USER_REQUEST>"), step(1, "PLANNER_RESPONSE", "answered"),
                 step(2, "USER_INPUT", "<USER_REQUEST>\nthe current request\n</USER_REQUEST>")]
        ag = self.antigravity(self.sid, steps)
        conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual(conversation_cite.cite(VAULT, f"antigravity/{self.sid}", turn="-1")["turn"], "2")
        self.assertEqual(conversation_cite.cite(VAULT, f"antigravity/{self.sid}", quote="current request")["turn"], "2")
        self.antigravity(self.sid, steps + [step(3, "PLANNER_RESPONSE", "answered now")])
        done = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertIn(f"native:antigravity:{self.sid}:2", done["pending_refs"])
        cid = self.sid + "-kiro"
        kiro = Path(TMP.name) / cid / "messages.jsonl"  # Kiro's folder is the conversation's
        kiro.parent.mkdir(parents=True, exist_ok=True)
        row = lambda n, payload: json.dumps({"id": f"r{n}", "timestamp": n, "payload": payload}) + "\n"
        open_turn = [row(1, {"type": "user", "content": "the current request"}),
                     row(2, {"type": "turn_start", "executionId": "exec-1"})]
        kiro.write_text("".join(open_turn), encoding="utf-8")
        conversation_capture.capture(VAULT, "kiro", cid, str(kiro), self.sid, "00_Scope/W1")
        self.assertEqual(conversation_cite.cite(VAULT, f"kiro/{cid}", turn="-1")["turn"], "exec-1")
        kiro.write_text("".join(open_turn + [
            row(3, {"type": "assistant", "operationType": "Say", "content": "done"}),
            row(4, {"type": "turn_end", "executionId": "exec-1", "stopReason": "end_turn"})]), encoding="utf-8")
        done = conversation_capture.capture(VAULT, "kiro", cid, str(kiro), self.sid, "00_Scope/W1")
        self.assertIn(f"native:kiro:{cid}:exec-1", done["pending_refs"])

    def test_kiro_revert_takes_its_turns_out_of_review(self):
        path = Path(TMP.name) / self.sid / "messages.jsonl"
        path.parent.mkdir()
        rows = []

        def put(rid, day, **payload):
            rows.append({"id": rid, "timestamp": f"2026-12-{day:02d}T00:00:00Z", "payload": payload})

        def turn(n, stop="end_turn"):
            put(f"user-{n}", n, type="user", content=f"question {n}")
            put(f"start-{n}", n, type="turn_start", executionId=f"exec-{n}")
            put(f"say-{n}", n, type="assistant", operationType="Say", content=f"answer {n}")
            put(f"end-{n}", n, type="turn_end", executionId=f"exec-{n}", stopReason=stop)

        def tombstone(kind, target):
            put(f"tombstone-{len(rows)}", 20, type="tombstone", kind=kind, effectiveFromMessageId=target)

        def capture():
            path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            found = conversation_capture.capture(VAULT, "kiro", self.sid, str(path), self.sid, "00_Scope/W1")
            self.assertTrue(found["ok"], found)
            return found["appended"], found["reverted"], [ref.rsplit(":", 1)[1] for ref in found["pending_refs"]]

        # A failed turn is reverted and sent again: only the new one waits for review.
        turn(1, "error")
        self.assertEqual(capture(), (1, 0, ["exec-1"]))
        tombstone("checkpoint_revert", "user-1")
        turn(2)
        self.assertEqual(capture(), (1, 1, ["exec-2"]))
        # One revert takes back every turn from its target on.
        turn(3)
        turn(4)
        self.assertEqual(capture(), (2, 0, ["exec-2", "exec-3", "exec-4"]))
        tombstone("checkpoint_revert", "user-3")
        turn(5)
        self.assertEqual(capture(), (1, 2, ["exec-2", "exec-5"]))
        # Compaction and a target that is not there take nothing back.
        tombstone("summarization", "user-2")
        tombstone("checkpoint_revert", "nowhere")
        self.assertEqual(capture(), (0, 0, ["exec-2", "exec-5"]))
        # A reviewed turn reverted later keeps its review, and the next review is told of it.
        prompt = lambda: it.prompt(VAULT, "kiro", self.sid, include_organization=False)
        conversation_review.acknowledge(VAULT, "kiro", self.sid, prompt()["through"], "no_value", "fixture turns only")
        tombstone("checkpoint_revert", "user-5")
        turn(6)
        self.assertEqual(capture(), (1, 1, ["exec-6"]))
        after = prompt()
        self.assertEqual((after["reviewed_rounds"], after["reverted_reviewed"]), (1, 1))
        self.assertIn("rewind_context", after)
        self.assertEqual(conversation_capture.turn_dates("kiro", self.sid, str(path), {"exec-2", "exec-6"}),
                         {"exec-2": "2026-12-02", "exec-6": "2026-12-06"})

    def test_antigravity_async_resume_updates_unreviewed_turn_without_wedging_cursor(self):
        # Issue #425: an Antigravity turn stops with an interim reply while a background
        # task runs, then resumes after SYSTEM_MESSAGE under the same USER_INPUT step.
        step = lambda i, typ, text="", **kw: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                              "content": text, **kw}
        interim = [
            step(168, "USER_INPUT", "<USER_REQUEST>\nrun background job\n</USER_REQUEST>"),
            step(169, "PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command", "args": {"cmd": "build"}}]),
            step(170, "GENERIC", "started", status="RUNNING"),
            step(172, "PLANNER_RESPONSE", "waiting for background job"),
        ]
        ag = self.antigravity(self.sid, interim)
        first = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual((first["ok"], first["captured_rounds"], first["captured_through"]), (True, 1, "168"))
        # While resumed steps are in flight, the round is back in tail: capture stays pending without error.
        inflight = interim + [
            step(173, "SYSTEM_MESSAGE", "background job done"),
            step(174, "PLANNER_RESPONSE", "", tool_calls=[{"name": "view_file", "args": {"path": "out.log"}}]),
        ]
        self.antigravity(self.sid, inflight)
        mid = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertTrue(mid["ok"] and mid["capture_pending"] and mid["capture_error"] is None, mid)
        with self.assertRaisesRegex(ValueError, "original turn changed"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "stale")
        # Once the resumed turn finishes and a new USER_INPUT arrives, capture refreshes the hash and drops
        # the stale snapshot so review can close the updated turn.
        resumed = inflight + [
            step(175, "VIEW_FILE", "all green"),
            step(507, "PLANNER_RESPONSE", "background job finished cleanly"),
            step(508, "USER_INPUT", "<USER_REQUEST>\nnext question\n</USER_REQUEST>"),
            step(509, "PLANNER_RESPONSE", "next answer"),
        ]
        self.antigravity(self.sid, resumed)
        second = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual((second["ok"], second["captured_rounds"], second["changed"], second["appended"]),
                         (True, 2, 1, 1))
        self.assertFalse(second["capture_pending"])
        self.assertIsNone(second["capture_error"])
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "stale")
        closed = conversation_review.acknowledge(VAULT, "antigravity", self.sid, second["through"], "no_value", "ok")
        self.assertEqual(closed["reviewed_rounds"], 2)
        # A genuine prefix change (different USER_INPUT step) is still refused.
        rewritten = [step(170, "USER_INPUT", "<USER_REQUEST>\nother\n</USER_REQUEST>"),
                     step(171, "PLANNER_RESPONSE", "other")]
        self.antigravity(self.sid, rewritten)
        bad = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertFalse(bad["ok"])
        self.assertIn("native round identity prefix changed", bad["capture_error"])

    def test_antigravity_legacy_start_end_cursor_recovers_and_verifies(self):
        # Existing vaults stored `<start>:<end>` round IDs before #425; both unchanged
        # snapshots and stuck resumed cursors must keep working seamlessly.
        step = lambda i, typ, text="", **kw: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                              "content": text, **kw}
        base = [
            step(0, "USER_INPUT", "<USER_REQUEST>\nfirst\n</USER_REQUEST>"),
            step(1, "PLANNER_RESPONSE", "first answer"),
            step(168, "USER_INPUT", "<USER_REQUEST>\nrun job\n</USER_REQUEST>"),
            step(172, "PLANNER_RESPONSE", "interim wait"),
        ]
        ag = self.antigravity(self.sid, base)
        first = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        # Rewrite the saved state to mimic a pre-#425 cursor with `start:end` IDs.
        sp = conversation_state.state_path(VAULT, "antigravity", self.sid)
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["rounds"][0]["id"] = "0:1"
        state["rounds"][1]["id"] = "168:172"
        state["reviewed_count"] = 1
        legacy_snap = conversation_state.snapshot(state)
        state["snapshots"] = {legacy_snap: {"count": 2, "prompt_count": 0}}
        sp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        # While unchanged, the legacy snapshot itself verifies cleanly even before recapture.
        self.assertTrue(conversation_review._verify_native(VAULT, state, [state["rounds"][1]]))
        # When the unreviewed legacy round `168:172` resumes through step 507, capture heals it.
        extended = base + [
            step(173, "SYSTEM_MESSAGE", "done"),
            step(507, "PLANNER_RESPONSE", "final answer"),
            step(508, "USER_INPUT", "<USER_REQUEST>\nfollow-up\n</USER_REQUEST>"),
            step(509, "PLANNER_RESPONSE", "follow-up answer"),
        ]
        self.antigravity(self.sid, extended)
        healed = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual((healed["ok"], healed["captured_rounds"], healed["changed"], healed["appended"]),
                         (True, 3, 1, 1))
        self.assertIsNone(healed["capture_error"])
        closed = conversation_review.acknowledge(VAULT, "antigravity", self.sid, healed["through"], "no_value", "healed")
        self.assertEqual(closed["reviewed_rounds"], 3)
        # Even if an already-reviewed turn later gets extra steps, later turns still append cleanly.
        after_review = extended + [
            step(510, "SYSTEM_MESSAGE", "late notice"),
            step(511, "PLANNER_RESPONSE", "late note"),
            step(520, "USER_INPUT", "<USER_REQUEST>\nafter\n</USER_REQUEST>"),
            step(521, "PLANNER_RESPONSE", "after answer"),
        ]
        self.antigravity(self.sid, after_review)
        nxt = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual((nxt["ok"], nxt["captured_rounds"], nxt["appended"]), (True, 4, 1))
        self.assertIn(f"native:antigravity:{self.sid}:508", nxt["pending_refs"])
        self.assertTrue(nxt["repair_pending"])

    def test_antigravity_reviewed_turn_resumed_by_async_wakeup_reopens_for_review(self):
        # Review feedback on #426: when an already-reviewed Antigravity turn resumes via
        # SYSTEM_MESSAGE and finishes with no new USER_INPUT, the appended steps must become
        # reviewable without losing the prior review record or stable citation identity.
        step = lambda i, typ, text="", **kw: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                              "content": text, **kw}
        interim = [
            step(168, "USER_INPUT", "<USER_REQUEST>\nstart async task\n</USER_REQUEST>"),
            step(169, "PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command", "args": {"cmd": "job"}}]),
            step(172, "PLANNER_RESPONSE", "running in background"),
        ]
        ag = self.antigravity(self.sid, interim)
        first = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        closed = conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "interim")
        self.assertEqual((closed["reviewed_rounds"], closed["pending"]), (1, False))
        # Async wakeup appends final results with NO subsequent USER_INPUT.
        resumed = interim + [
            step(173, "SYSTEM_MESSAGE", "background done"),
            step(507, "PLANNER_RESPONSE", "final decision from async result"),
        ]
        self.antigravity(self.sid, resumed)
        reopened = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        ref = f"native:antigravity:{self.sid}:168"
        self.assertTrue(reopened["ok"] and not reopened["capture_pending"] and reopened["pending"], reopened)
        self.assertEqual(reopened["reviewed_rounds"], 1)
        self.assertIn(ref, reopened["pending_refs"])
        self.assertEqual(len(reopened["repair_pending"]), 1)
        token = next(iter(reopened["repair_pending"]))
        # Prompt selection and batch review read see the newly appended content.
        job = it.prompt(VAULT, "antigravity", self.sid, include_organization=False)
        self.assertEqual((job["through"], job["pending_refs"]), (token, [ref]))
        shown = conversation_cite.read_review(VAULT, f"antigravity/{self.sid}", token)["turns"][0]
        self.assertIn("final decision from async result", shown["text"])
        # Acknowledging the repair closes pending review while keeping the earlier review history.
        done = conversation_review.acknowledge(VAULT, "antigravity", self.sid, token, "no_value", "checked async result")
        self.assertFalse(done["pending"])
        self.assertEqual((done["pending_refs"], done["repair_pending"]), ([], {}))
        saved = json.loads(conversation_state.state_path(VAULT, "antigravity", self.sid).read_text(encoding="utf-8"))
        self.assertEqual(len(saved["reviews"]), 2)

    def test_antigravity_resumed_repair_follows_offline_and_source_lost_policies(self):
        # Review feedback on #426 (round 2): a resumed native repair follows native-turn
        # offline gating, instructs offline reviewers to read the transcript via read_cited,
        # and closes cleanly under source_lost after SOURCE_LOST_AFTER if the transcript disappears.
        step = lambda i, typ, text="", **kw: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                              "content": text, **kw}
        interim = [
            step(168, "USER_INPUT", "<USER_REQUEST>\nstart async task\n</USER_REQUEST>"),
            step(172, "PLANNER_RESPONSE", "running in background"),
        ]
        ag = self.antigravity(self.sid, interim)
        first = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "interim")
        resumed = interim + [
            step(173, "SYSTEM_MESSAGE", "background done"),
            step(507, "PLANNER_RESPONSE", "final decision after resume"),
        ]
        self.antigravity(self.sid, resumed)
        reopened = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        token = next(iter(reopened["repair_pending"]))
        ref = f"native:antigravity:{self.sid}:168"
        mine = lambda: [s for s in it._known_pending(VAULT, None)[0] if s["conversation_id"] == self.sid]
        # While the transcript is still active (fresh mtime), offline workers skip the native repair.
        self.assertEqual(mine(), [])
        self.assertEqual(it.prompt(VAULT, "antigravity", self.sid, offline=True, include_organization=False)["pending_refs"], [])
        # Once the transcript goes quiet (ended_source), offline workers select it and get read_cited instructions.
        old_time = time.time() - conversation_capture.ENDED_AFTER - 10
        os.utime(ag, (old_time, old_time))
        self.assertEqual(len(mine()), 1)
        job = it.prompt(VAULT, "antigravity", self.sid, offline=True, include_organization=False)
        self.assertEqual((job["through"], job["pending_refs"]), (token, [ref]))
        self.assertIn("read_cited", job["text"])
        self.assertNotIn("원문을 다시 읽지 않는다", job["text"])
        # If the transcript disappears for SOURCE_LOST_AFTER, source_lost closes the resumed repair too.
        away = ag.with_name(ag.name + ".away")
        ag.rename(away)
        self.assertTrue(mine())  # first observation starts source_missing_since
        with mock.patch.object(time, "time", return_value=time.time() + conversation_capture.SOURCE_LOST_AFTER + 1):
            self.assertEqual(mine(), [])
        lost_st = conversation_capture.status(VAULT, "antigravity", self.sid)
        self.assertEqual(lost_st["source_lost"]["refs"], [ref])
        self.assertEqual((lost_st["pending"], lost_st["pending_refs"], lost_st["repair_pending"]), (False, [], {}))
        # Restoring the transcript reopens the resumed repair so it can be acknowledged.
        away.rename(ag)
        back = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertIsNone(back["source_lost"])
        self.assertEqual(back["pending_refs"], [ref])
        closed = conversation_review.acknowledge(VAULT, "antigravity", self.sid, token, "no_value", "reviewed after return")
        self.assertFalse(closed["pending"])

    def test_stored_citation_reopen_acknowledges_without_deleted_native_transcript(self):
        # Review feedback on #426 (round 3): a stored-round correction `reopen()` carries
        # prior native refs in `repair["refs"]`, and must still acknowledge after the
        # original transcript is deleted (only `resumed` native repairs verify the transcript).
        from integration_cases.support import evidenced
        from osk import distillation as D
        self.transcript(claude_round(self.sid, 1))
        st = self.capture()
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1")
        saved = D.create_node(VAULT, {"key": self.sid, "sources": [cited["round_ref"]], "hub": "W1"},
                              title=self.sid, summary="stored cite reopen",
                              body=evidenced("Kept from cited round.", cited["round_ref"]),
                              drafter="test-model", space="00_Scope/W1")
        self.assertEqual(saved["distillation"]["status"], "complete")
        conversation_review.acknowledge(VAULT, "claude", self.sid, st["through"], "preserved", "kept", [{"key": self.sid}])
        self.path.unlink()  # original native transcript is gone
        rec = VAULT.root / cited["path"]
        rec.write_bytes(rec.read_bytes().replace(b"question 1", b"corrected question 1"))
        reopened = conversation_review.reopen(VAULT, "claude", self.sid, [cited["round_ref"]], "corrected citation")
        self.assertIn(st["through"], reopened["repair_pending"])
        done = conversation_review.acknowledge(VAULT, "claude", self.sid, st["through"], "no_value", "rechecked record")
        self.assertFalse(done["pending"])

    def test_antigravity_rewind_drops_unreviewed_branch_and_rechecks_changed_step(self):
        ag = self.antigravity(self.sid, [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": "2026-11-29T10:00:00Z", "content": "<USER_REQUEST>\nq1\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": "2026-11-29T10:00:05Z", "content": "a1"},
        ])
        first = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual(first["captured_rounds"], 1)
        from datetime import datetime
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "antigravity", self.sid), "antigravity", self.sid)
        self.assertAlmostEqual(conversation_capture.turn_at(s, str(ag), [first["pending_refs"][0]]),
                               datetime.fromisoformat("2026-11-29T10:00:00+00:00").timestamp())
        # Review round 0, capture unreviewed round 2, then rewind at step 2: capture recovers cleanly.
        snap = it.prompt(VAULT, "antigravity", self.sid, offline=True, include_organization=False)
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, snap["through"], "no_value", "ok")
        ag.write_text(ag.read_text(encoding="utf-8") + "\n".join([
            json.dumps({"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                        "created_at": "2026-11-29T10:01:00Z", "content": "<USER_REQUEST>\nq2-old\n</USER_REQUEST>"}),
            json.dumps({"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-11-29T10:01:05Z", "content": "a2-old"}),
        ]) + "\n", encoding="utf-8")
        mid = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertEqual(mid["captured_rounds"], 2)
        ag.write_text(ag.read_text(encoding="utf-8") + "\n".join([
            json.dumps({"step_index": 2, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                        "created_at": "2026-11-29T10:02:00Z", "content": "<USER_REQUEST>\nq2-new\n</USER_REQUEST>"}),
            json.dumps({"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-11-29T10:02:05Z", "content": "a2-new"}),
        ]) + "\n", encoding="utf-8")
        second = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["captured_rounds"], 2)
        # Rewinding to reviewed round 0 and sending it again with other words opens the same turn
        # anew: the capture goes on, the unreviewed branch after it is dropped, and only that
        # turn comes back to review. Refusing it stopped the conversation's capture for good.
        ag.write_text(ag.read_text(encoding="utf-8") + "\n".join([
            json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                        "created_at": "2026-11-29T10:03:00Z", "content": "<USER_REQUEST>\nq1-new\n</USER_REQUEST>"}),
            json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                        "created_at": "2026-11-29T10:03:05Z", "content": "a1-new"}),
        ]) + "\n", encoding="utf-8")
        again = conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        self.assertTrue(again["ok"], again)
        self.assertEqual((again["captured_rounds"], again["reviewed_rounds"], again["reverted"]), (1, 1, 1), again)
        self.assertEqual([item["refs"] for item in again["repair_pending"].values()],
                         [[f"native:antigravity:{self.sid}:0"]], again["repair_pending"])

    def test_antigravity_rewinds_are_judged_by_the_turns_that_remain(self):
        # Two refusals that never cleared. A cursor from before #425 holds `<start>:<end>` ids;
        # once its transcript had any rewind, the reverted turns were looked up by raw id and
        # every old turn read as gone ("native round identity prefix changed"). And an input
        # sent again at the same step reopens the same turn id: the parser lists that id as
        # reverted, and a reviewed turn listed there was "rewound past" though it stands as
        # reviewed.
        step = lambda i, typ, text="": {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                        "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>" if typ == "USER_INPUT" else text}
        turn = lambda i, words: [step(i, "USER_INPUT", words), step(i + 1, "PLANNER_RESPONSE", f"answer to {words}")]
        capture = lambda sid, path: conversation_capture.capture(VAULT, "antigravity", sid, str(path), self.sid, "00_Scope/W1")

        def reviewed(sid, st):
            snap = it.prompt(VAULT, "antigravity", sid, offline=True, include_organization=False)
            return conversation_review.acknowledge(VAULT, "antigravity", sid, snap["through"], "no_value", "ok")

        # An old `start:end` cursor, then a rewind among the new turns.
        old = self.sid + "-old"
        base = turn(0, "first") + turn(40, "second")
        ag = self.antigravity(old, base)
        self.assertEqual(capture(old, ag)["captured_rounds"], 2)
        sp = conversation_state.state_path(VAULT, "antigravity", old)
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["rounds"][0]["id"], state["rounds"][1]["id"], state["reviewed_count"] = "0:1", "40:41", 1
        state["snapshots"] = {conversation_state.snapshot(state): {"count": 2, "prompt_count": 0}}
        sp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        self.antigravity(old, base + turn(50, "third, taken back") + turn(50, "third") + turn(60, "fourth"))
        went_on = capture(old, ag)
        self.assertEqual((went_on["ok"], went_on["captured_rounds"], went_on["appended"], went_on["reviewed_rounds"]),
                         (True, 4, 2, 1), went_on)
        self.assertFalse(went_on["repair_pending"])

        # Inputs sent again at their own step — before any reply, and after a reply had begun —
        # then reviewed as they stand. Later captures find the reviewed turns in place.
        same = self.sid + "-same"
        steps = (turn(0, "first") + [step(10, "USER_INPUT", "secnd")] + turn(10, "second")
                 + [step(30, "USER_INPUT", "third"), step(31, "PLANNER_RESPONSE", "an answer left unfinished")]
                 + turn(30, "third"))
        ag = self.antigravity(same, steps)
        first = capture(same, ag)
        self.assertEqual((first["ok"], first["captured_rounds"]), (True, 3), first)
        self.assertEqual(reviewed(same, first)["reviewed_rounds"], 3)
        self.antigravity(same, steps + turn(40, "fourth"))
        later = capture(same, ag)
        self.assertEqual((later["ok"], later["captured_rounds"], later["appended"], later["reviewed_rounds"]),
                         (True, 4, 1, 3), later)
        self.assertFalse(later["repair_pending"], "a turn that reads as reviewed is not reviewed again")

        # A vanished reviewed turn stays in history. The same number can be reused later.
        gone = self.sid + "-gone"
        steps = turn(0, "first") + turn(10, "second")
        ag = self.antigravity(gone, steps)
        self.assertEqual(reviewed(gone, capture(gone, ag))["reviewed_rounds"], 2)
        self.antigravity(gone, steps + turn(5, "from the middle of the first"))
        recovered = capture(gone, ag)
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual((recovered["reviewed_rounds"], recovered["reverted_reviewed"], recovered["reverted"]), (1, 1, 1))
        self.assertEqual(recovered["pending_refs"], [raw.native_ref("antigravity", gone, "5")])
        self.antigravity(gone, steps + turn(5, "from the middle of the first") + turn(10, "other words"))
        more = capture(gone, ag)
        self.assertEqual(more["pending_refs"], [raw.native_ref("antigravity", gone, i) for i in ("5", "10")])
        self.assertEqual(reviewed(gone, more)["reviewed_rounds"], 3)
        self.assertFalse(capture(gone, ag)["pending"])
        # The same change in one capture must keep 5 before the reused 10 as well.
        once = self.sid + "-once"
        ag = self.antigravity(once, steps)
        reviewed(once, capture(once, ag))
        self.antigravity(once, steps + turn(5, "interposed") + turn(10, "other words"))
        together = capture(once, ag)
        self.assertEqual(together["pending_refs"], [raw.native_ref("antigravity", once, i) for i in ("5", "10")])
        self.assertEqual(reviewed(once, together)["reviewed_rounds"], 3)
        # A disappearance without a matching rewind still stops tracking.
        lost = self.sid + "-lost"
        steps = turn(0, "first") + turn(10, "second") + turn(20, "third")
        ag = self.antigravity(lost, steps)
        self.assertEqual(capture(lost, ag)["captured_rounds"], 3)
        self.antigravity(lost, turn(0, "first") + turn(20, "third") + turn(30, "fourth, taken back") + turn(30, "fourth"))
        refused = capture(lost, ag)
        self.assertFalse(refused["ok"], refused)
        self.assertIn("native round identity prefix changed", refused["capture_error"])

    def test_antigravity_same_words_at_same_step_do_not_reuse_a_review_for_a_changed_answer(self):
        from osk import distillation
        prompt = {"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\nsame words\n</USER_REQUEST>"}
        def turn(words):
            return [prompt, {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": words}]
        ag = self.antigravity(self.sid, turn("first"))
        capture = lambda: conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        first = capture()
        cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="0")["round_ref"]
        proof = {"key": self.sid, "sources": [cite], "hub": "W1"}
        distillation.create_node(VAULT, proof, title="Same input at step zero", summary="original reply",
                                 body=evidenced("The first answer was reviewed.", cite),
                                 drafter="fable-5", space="00_Scope/W1")
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "preserved",
                                        "answer one", [{"key": self.sid}])
        self.antigravity(self.sid, turn("first") + [prompt])
        self.assertTrue(capture()["capture_pending"])
        steps = turn("first") + turn("second")
        self.antigravity(self.sid, steps)
        edit = capture()
        token, = edit["repair_pending"]
        job = it.prompt(VAULT, "antigravity", self.sid, include_organization=False)
        self.assertEqual(job["previous_distillations"], [])
        self.assertEqual(job["rewind_context"]["prior_evidence"][0]["citation"], cite)
        with self.assertRaisesRegex(ValueError, "previous answer"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, token, "preserved",
                                            "stale receipt", [{"key": self.sid}])
        saved = job["key"] + ":second"
        self._discovery_save({"cited": cite}, saved, "Saved before the next rewind")
        self.assertEqual([r["key"] for r in self._ag_prompt()["previous_distillations"]], [saved])
        # The text can even come back to the same version while the reviewer is still running.
        self.antigravity(self.sid, steps + turn("third"))
        capture()
        self.antigravity(self.sid, steps + turn("third") + turn("second"))
        current = capture()
        self.assertNotIn(token, current["repair_pending"])
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, token, "no_value", "late")
        latest, = current["repair_pending"]
        self.assertFalse(self._ag_prompt()["previous_distillations"])
        with self.assertRaisesRegex(ValueError, "previous answer"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, latest, "preserved",
                                            "late receipt", [{"key": saved}])
        closed = conversation_review.acknowledge(VAULT, "antigravity", self.sid, latest, "no_value", "checked")
        self.assertFalse(closed["pending"])
        self.assertFalse(capture()["pending"])

    @staticmethod
    def _ag_reply(step, answer):
        return [{"step_index": step, "type": "USER_INPUT", "content": f"<USER_REQUEST>\nquestion {step}\n</USER_REQUEST>"},
                {"step_index": step + 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": answer}]

    def _ag_capture(self, steps):
        path = self.antigravity(self.sid, steps)
        return conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), self.sid, "00_Scope/W1")

    def _ag_prompt(self):
        return it.prompt(VAULT, "antigravity", self.sid, include_organization=False)

    def _ag_state(self):
        return conversation_state.load_state(VAULT, conversation_state.state_path(
            VAULT, "antigravity", self.sid), "antigravity", self.sid)

    def _ag_older_cursor(self, **marks):
        """Rewrite this conversation's cursor as an engine without `occurrence` left it, with that engine's `marks`
        on the last turn, and return the only request it issued."""
        state = self._ag_state()
        for entry in state["rounds"]:
            for name in ("occurrence", "reinserted_at", "prior_hashes"):
                entry.pop(name, None)
        state["rounds"][-1].update(marks)
        request = conversation_state.snapshot(state)
        state["snapshots"] = {request: {"count": len(state["rounds"]), "prompt_count": state["prompt_count"]}}
        conversation_state.save_state(conversation_state.state_path(VAULT, "antigravity", self.sid), state)
        return request

    def _ag_closes(self, request):
        """Does an ACK of `request` close its review?"""
        try:
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, request, "no_value", "reviewed")
        except ValueError as exc:
            self.assertRegex(str(exc), "not an unreviewed snapshot|original turn changed")
            return False
        return True

    def test_antigravity_request_closes_only_the_input_it_was_issued_for(self):
        # The question at step 0 is the same each time and only the answers A and B differ. An input sent again is
        # another turn even when its answer reads the same: its reviewer has not seen it (#585).
        A, B = self._ag_reply(0, "A"), self._ag_reply(0, "B")
        cases = (("the same file again", [[]], {1}, True),
                 ("A, B", [B], {1}, False),
                 ("A, B, A, each captured", [B, A], {1, 2}, False),
                 ("A, B, A, only the last captured", [B, A], {2}, False),
                 ("A, B, A, none captured", [B, A], set(), False),
                 ("A, A", [A], {1}, False))
        for n, (name, later, seen, closes) in enumerate(cases):
            with self.subTest(name):
                self.sid = f"{self._testMethodName}-{n}"
                steps = A
                first = self._ag_capture(steps)["through"]
                for i, more in enumerate(later, 1):
                    steps = steps + more
                    self.antigravity(self.sid, steps)
                    if i in seen:
                        self._ag_capture(steps)
                self.assertEqual(self._ag_closes(first), closes)
                last = self._ag_capture(steps)["through"]
                self.assertTrue(closes or self._ag_closes(last))

    def test_antigravity_review_reading_marks_a_turn_its_request_no_longer_closes(self):
        A, B = self._ag_reply(0, "A"), self._ag_reply(0, "B")
        for n, (name, later, changed) in enumerate((("as it was", [], False), ("another answer", B, True),
                                                    ("the same answer sent again", A, True), ("A, B, A", B + A, True))):
            with self.subTest(name):
                self.sid = f"{self._testMethodName}-{n}"
                request = self._ag_capture(A)["through"]
                self.antigravity(self.sid, A + later)
                shown, = conversation_cite.read_review(VAULT, f"antigravity/{self.sid}", request)["turns"]
                self.assertEqual(shown.get("changed", False), changed)
                self.assertEqual(self._ag_closes(request), not changed)
            with self.subTest(name, older_cursor=True):
                self.sid = f"{self._testMethodName}-{n}-older"
                self._ag_capture(A)
                request = self._ag_older_cursor()
                self.antigravity(self.sid, A + later)
                shown, = conversation_cite.read_review(VAULT, f"antigravity/{self.sid}", request)["turns"]
                self.assertEqual(shown.get("changed", False), changed)
                self.assertEqual(self._ag_closes(request), not changed)
        with self.subTest("another answer captured while the request was being read"):
            self.sid = f"{self._testMethodName}-during"
            request, chosen = self._ag_capture(A)["through"], conversation_state.review_refs

            def then_captured(state, through):
                refs = chosen(state, through)
                self._ag_capture(A + B)
                return refs
            with mock.patch.object(conversation_state, "review_refs", side_effect=then_captured):
                shown, = conversation_cite.read_review(VAULT, f"antigravity/{self.sid}", request)["turns"]
            self.assertTrue(shown.get("changed"))
            self.assertFalse(self._ag_closes(request))
        with self.subTest("an older reviewed turn at a reused step reads as it was"):
            self.sid = f"{self._testMethodName}-older"
            self.assertTrue(self._ag_closes(self._ag_capture(B + A)["through"]))
            self._ag_older_cursor()
            ref = raw.native_ref("antigravity", self.sid, "0")
            self.assertNotIn("changed", conversation_cite.read_turns(VAULT, [ref])["turns"][0])

    def test_antigravity_continuation_reopens_the_review_without_announcing_a_rewind(self):
        # A background task wakes the reviewed turn. However its step was used before, nothing is replaced now.
        A, B = self._ag_reply(0, "A"), self._ag_reply(0, "B")
        notice = {"step_index": 2, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "job done"}
        more = {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "more"}
        cases = (("a step used once", A, []), ("a step reused before the review", B + A, []),
                 ("the same answer sent again after the review", A, A))
        for n, (name, steps, resent) in enumerate(cases):
            with self.subTest(name):
                self.sid = f"{self._testMethodName}-{n}"
                self.assertTrue(self._ag_closes(self._ag_capture(steps)["through"]))
                for added in (resent, [notice]):      # neither the same answer nor the notice alone reopens it
                    steps = steps + added
                    self.assertFalse(self._ag_capture(steps)["pending"])
                found = self._ag_capture(steps + [more])
                ref = raw.native_ref("antigravity", self.sid, "0")
                self.assertEqual((found["pending_refs"], len(found["repair_pending"])), ([ref], 1))
                self.assertNotIn("rewind_refs", self._ag_state())

    def test_antigravity_block_written_twice_is_a_new_request_and_one_more_stop(self):
        # Seen once in 2,696 inputs on one device: the app wrote a turn's rows twice. Nothing in the rows tells
        # that from an input sent again, so the copy is reviewed and counted once more, and only once.
        from osk import response_growth
        block = [self._ag_reply(0, "")[0],
                 {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE",
                  "tool_calls": [{"name": "edit", "args": {}}]},
                 {"step_index": 2, "type": "CODE_ACTION", "status": "DONE", "content": "edited"},
                 {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "answer"}]

        def stop(steps):
            path = self.antigravity(self.sid, steps)
            source = response_growth.profile(VAULT, str(path), "antigravity", self.sid)
            return response_growth.observe(VAULT, source)["count"]
        first = self._ag_capture(block)["through"]
        self.assertEqual(stop(block), 0)
        copied = self._ag_capture(block + block)["through"]
        self.assertNotEqual(copied, first)
        self.assertEqual(self._ag_capture(block + block)["through"], copied)
        self.assertEqual((stop(block + block), stop(block + block)), (1, 1))

    def test_antigravity_same_answer_sent_again_needs_its_own_evidence(self):
        # The write for the first answer was saved and its ACK lost. The second answer reads the same.
        steps = self._ag_reply(0, "start") + self._ag_reply(10, "answer")
        self._ag_capture(steps)
        cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="10")["round_ref"]
        key = self._ag_prompt()["key"] + ":first"
        self._discovery_save({"cited": cite}, key, "Saved for the first answer")
        self.assertEqual([p["key"] for p in self._ag_prompt()["previous_distillations"]], [key])
        self._ag_capture(steps + self._ag_reply(10, "answer"))
        job = self._ag_prompt()
        self.assertEqual(job["previous_distillations"], [])
        with self.assertRaisesRegex(ValueError, "previous answer"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, job["through"], "preserved",
                                            "saved earlier", [{"key": key}])

    def test_antigravity_reopened_review_is_issued_again_when_its_answer_returns(self):
        # A was reviewed and B reopened it. C came and went between captures, then B's words came back.
        steps = self._ag_reply(0, "A")
        self.assertTrue(self._ag_closes(self._ag_capture(steps)["through"]))
        steps += self._ag_reply(0, "B")
        old, = self._ag_capture(steps)["repair_pending"]
        steps += self._ag_reply(0, "C") + self._ag_reply(0, "B")
        new, = self._ag_capture(steps)["repair_pending"]
        self.assertNotEqual(new, old)
        self.assertFalse(self._ag_closes(old))
        self.assertTrue(self._ag_closes(new))
        # Once closed, the same words sent again leave the review standing.
        self.assertFalse(self._ag_capture(steps + self._ag_reply(0, "B"))["pending"])

    def test_antigravity_cursor_without_occurrences_moves_on(self):
        A, B = self._ag_reply(0, "A"), self._ag_reply(0, "B")
        with self.subTest("a step never reused keeps its request"):
            self.sid = f"{self._testMethodName}-once"
            self._ag_capture(A)
            old = self._ag_older_cursor()
            self.assertEqual(self._ag_capture(A)["through"], old)
            self.assertTrue(self._ag_closes(old))
        with self.subTest("a reused step cannot tell which input was meant, so its request is issued again"):
            self.sid = f"{self._testMethodName}-pending"
            self._ag_capture(B + A)
            old = self._ag_older_cursor()
            self.assertFalse(self._ag_closes(old))
            found = self._ag_capture(B + A)
            self.assertEqual((found["changed"], found["captured_rounds"]), (1, 1))
            self.assertEqual(self._ag_capture(B + A)["through"], found["through"])
            self.assertTrue(self._ag_closes(found["through"]))
        with self.subTest("a finished review stays finished, under its old key"):
            self.sid = f"{self._testMethodName}-reviewed"
            self.assertTrue(self._ag_closes(self._ag_capture(B + A)["through"]))
            old = self._ag_older_cursor()
            found = self._ag_capture(B + A)
            self.assertEqual((found["pending"], found["reviewed_rounds"], found["through"]), (False, 1, old))
        with self.subTest("the marks that engine left at a reused step still turn old evidence away"):
            self.sid = f"{self._testMethodName}-marks"
            self._ag_capture(A)
            cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="0")["round_ref"]
            key = self._ag_prompt()["key"] + ":saved"
            self._discovery_save({"cited": cite}, key, "Saved before the engine changed")
            for marks, offered in (({}, [key]), ({"reinserted_at": 4}, []), ({"prior_hashes": ["sha256:0"]}, [])):
                self._ag_older_cursor(**marks)
                self.assertEqual([p["key"] for p in self._ag_prompt()["previous_distillations"]], offered, marks)

    def test_antigravity_lost_ack_cannot_reuse_a_receipt_after_answer_changes(self):
        steps = self._ag_reply(0, "start") + self._ag_reply(10, "first answer")
        first = self._ag_capture(steps)
        ack = lambda token, key: conversation_review.acknowledge(
            VAULT, "antigravity", self.sid, token, "preserved", "saved", [{"key": key}])
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "old")
        # Reuse a retired step behind a new input. Save B, then lose its ACK.
        steps += self._ag_reply(5, "branch") + self._ag_reply(10, "answer B")
        self._ag_capture(steps)
        b = self._ag_prompt()
        cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="10")["round_ref"]
        key = b["key"] + ":answer-b"
        self._discovery_save({"cited": cite}, key, "Saved before acknowledgement")
        self.assertEqual([r["key"] for r in self._ag_prompt()["previous_distillations"]], [key])
        # A larger batch may still recover B while the answer is unchanged.
        steps += self._ag_reply(20, "more")
        self._ag_capture(steps)
        self.assertEqual([r["key"] for r in self._ag_prompt()["previous_distillations"]], [key])
        self._ag_capture(steps + self._ag_reply(10, "answer C"))
        c = self._ag_prompt()
        self.assertNotEqual(c["through"], b["through"])
        self.assertEqual(c["previous_distillations"], [])
        with self.assertRaisesRegex(ValueError, "previous answer"):
            ack(c["through"], key)
        # Same user words keep their citation. A fresh write can still close C.
        again = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="10")
        self.assertEqual(again["round_ref"], cite)
        fresh = c["key"] + ":answer-c"
        self._discovery_save({"cited": cite}, fresh, "New answer at the reused step")
        self.assertEqual([r["key"] for r in self._ag_prompt()["previous_distillations"]], [fresh])
        self.assertFalse(ack(c["through"], fresh)["pending"])

    def test_antigravity_reinserted_unreviewed_step_rejects_the_lost_ack_receipt(self):
        steps = self._ag_reply(0, "start")
        first = self._ag_capture(steps)
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"], "no_value", "start")
        steps += self._ag_reply(10, "answer A")
        self._ag_capture(steps)
        old = self._ag_prompt()
        cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="10")["round_ref"]
        key = old["key"] + ":a"
        self._discovery_save({"cited": cite}, key, "Unacknowledged answer before insertion")
        # Step 10 was never acknowledged, so inserting 5 drops its entire old entry.
        steps += self._ag_reply(5, "inserted") + self._ag_reply(10, "answer B")
        found = self._ag_capture(steps)
        self.assertEqual((found["reviewed_rounds"], found["reverted_reviewed"]), (1, 0))
        job = self._ag_prompt()
        self.assertEqual(job["pending_refs"], [raw.native_ref("antigravity", self.sid, i) for i in ("5", "10")])
        with self.subTest("discovery"):
            self.assertEqual([p["key"] for p in job["previous_distillations"]], [])
        with self.assertRaisesRegex(ValueError, "previous answer"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, job["through"],
                                            "preserved", "stale A", [{"key": key}])
        fresh = job["key"] + ":b"
        self._discovery_save({"cited": cite}, fresh, "Replacement after insertion")
        self._ag_capture(steps)
        retry = self._ag_prompt()
        self.assertEqual([p["key"] for p in retry["previous_distillations"]], [fresh])
        done = conversation_review.acknowledge(VAULT, "antigravity", self.sid, retry["through"],
                                               "preserved", "current B", [{"key": fresh}])
        self.assertFalse(done["pending"])

    def test_antigravity_reinserting_the_same_branch_does_not_revive_a_dropped_snapshot(self):
        branch = self._ag_reply(5, "branch")
        reply = self._ag_reply(10, "same answer")
        steps = self._ag_reply(0, "start") + reply + branch + reply
        before = self._ag_capture(steps)["through"]
        self.assertEqual(self._ag_capture(steps)["through"], before)
        self._ag_capture(steps + branch)  # 10 disappears for a capture before it returns.
        after = self._ag_capture(steps + branch + reply)
        self.assertNotEqual(after["through"], before)
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, before, "no_value", "late")

    def test_antigravity_request_for_a_turn_sent_again_is_refused_and_keeps_the_rewind_context(self):
        steps = self._ag_reply(0, "original")
        first = self._ag_capture(steps)
        cite = conversation_cite.cite(VAULT, "antigravity/" + self.sid, turn="0")["round_ref"]
        node = self._discovery_save({"cited": cite}, self.sid, "Prior evidence at step zero")
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, first["through"],
                                        "preserved", "original", [{"key": self.sid}])
        later = self._ag_reply(10, "unchanged")
        self._ag_capture(steps + later)
        before = self._ag_prompt()
        self.assertNotIn("rewind_context", before)
        steps += later + self._ag_reply(0, "replacement") + later
        self._ag_capture(steps)
        # Step 10 was sent again too. Its answer reads the same, but the request was issued for the old input.
        self.assertFalse(self._ag_closes(before["through"]))
        repair = self._ag_prompt()
        self.assertEqual(repair["pending_refs"], [raw.native_ref("antigravity", self.sid, "0")])
        self.assertEqual(repair["rewind_context"]["prior_evidence"], [{"node": node["id"], "citation": cite}])
        self.assertTrue(self._ag_closes(repair["through"]))
        rest = self._ag_prompt()
        self.assertEqual(rest["pending_refs"], [raw.native_ref("antigravity", self.sid, "10")])
        self.assertTrue(self._ag_closes(rest["through"]))
        self._ag_capture(steps + self._ag_reply(20, "new"))
        self.assertNotIn("rewind_context", self._ag_prompt())

    def test_antigravity_late_ack_leaves_the_rewind_it_never_saw_to_the_next_review(self):
        steps = self._ag_reply(0, "original") + self._ag_reply(10, "unchanged")
        self.assertTrue(self._ag_closes(self._ag_capture(steps)["through"]))
        steps += self._ag_reply(0, "replacement") + self._ag_reply(10, "unchanged")
        self._ag_capture(steps)
        repair = self._ag_prompt()
        self.assertEqual(repair["pending_refs"], [raw.native_ref("antigravity", self.sid, "0")])
        # While that review runs, a new input at 5 drops 10. Step 0 is still the input under review.
        self._ag_capture(steps + self._ag_reply(5, "inserted"))
        self.assertTrue(self._ag_closes(repair["through"]))
        self.assertIn(raw.native_ref("antigravity", self.sid, "10"), self._ag_state()["rewind_refs"])
        self.assertTrue(self._ag_closes(self._ag_prompt()["through"]))
        self.assertNotIn("rewind_refs", self._ag_state())

    def test_antigravity_second_rewind_cancels_only_superseded_resumed_steps(self):
        from osk import response_growth
        def turn(i, words):
            return [{"step_index": i, "type": "USER_INPUT", "content": f"<USER_REQUEST>\n{words}\n</USER_REQUEST>"},
                    {"step_index": i + 1, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "answer " + words}]
        steps = turn(0, "one") + turn(10, "two")
        ag = self.antigravity(self.sid, steps)
        capture = lambda: conversation_capture.capture(VAULT, "antigravity", self.sid, str(ag), self.sid, "00_Scope/W1")
        stop = lambda: response_growth.observe(VAULT, response_growth.profile(VAULT, str(ag), "antigravity", self.sid))
        initial = capture()
        conversation_review.acknowledge(VAULT, "antigravity", self.sid, initial["through"], "no_value", "old")
        self.assertEqual(stop()["count"], 0)
        steps += turn(0, "first edit") + turn(10, "second edit")
        self.antigravity(self.sid, steps)
        both = capture()
        token = next(iter(both["repair_pending"]))
        self.assertEqual(len(both["repair_pending"][token]["refs"]), 2)
        self.assertEqual((stop()["count"], stop()["count"]), (2, 2))
        steps += turn(5, "new branch")
        self.antigravity(self.sid, steps)
        found = capture()
        self.assertEqual((stop()["count"], stop()["count"]), (3, 3))
        self.assertEqual(found["pending_refs"], [raw.native_ref("antigravity", self.sid, i) for i in ("0", "5")])
        self.assertNotIn(token, found["repair_pending"])
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "antigravity", self.sid, token, "no_value", "late")
        job = it.prompt(VAULT, "antigravity", self.sid, include_organization=False)
        self.assertEqual(job["pending_refs"], [raw.native_ref("antigravity", self.sid, "0")])
        next_job = conversation_review.acknowledge(VAULT, "antigravity", self.sid, job["through"], "no_value", "checked")
        self.assertEqual(next_job["pending_refs"], [raw.native_ref("antigravity", self.sid, "5")])
        done = conversation_review.acknowledge(VAULT, "antigravity", self.sid, next_job["through"], "no_value", "new")
        self.assertFalse(done["pending"])
