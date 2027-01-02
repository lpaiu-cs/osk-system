"""Codex fork ancestry, parent-owned turns and isolated recovery checks (from PR #130)."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

TMP = tempfile.TemporaryDirectory(prefix="osk-codex-fork-test-")
os.environ["OSK_VAULT_ROOT"] = str(Path(TMP.name) / "vault")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osk import (core, harness as adapters, integration as it, native_io, raw, scope_memory, transcripts, validate,
                 conversation_capture, conversation_cite, conversation_review, conversation_state)
from osk.vault import Vault
VAULT = Vault.open()

if VAULT.root != Path(os.environ["OSK_VAULT_ROOT"]).resolve():
    raise RuntimeError("Codex fork tests require their own process")
validate.make_mini_vault(VAULT, VAULT.root)
for scope in ("Forks", "Other"):
    (VAULT.root / "00_Scope" / scope).mkdir()
    scope_memory.replace(VAULT, scope.lower(), "", space="00_Scope/" + scope)


def event(kind, **payload):
    return {"type": kind, "payload": payload}


def turn(owner, rid, *, finished=True):
    rows = [event("event_msg", type="task_started", turn_id=rid),
            event("event_msg", type="item_completed", thread_id=owner, turn_id=rid,
                  item={"type": "UserMessage", "content": [{"type": "text", "text": "question " + rid}]}),
            event("response_item", type="function_call", name="probe", arguments="{}", call_id=rid),
            event("response_item", type="function_call_output", call_id=rid, output="evidence"),
            event("response_item", type="message", role="assistant", phase="final_answer",
                  content=[{"type": "output_text", "text": "answer " + rid}])]
    if finished:
        rows.append(event("event_msg", type="task_complete", turn_id=rid, last_agent_message="answer " + rid))
    return rows


def thread_start(rid, **overrides):
    payload = dict(type="function_call_output", namespace="codex_app", name="create_thread",
                   output="delegated work", internal_chat_message_metadata_passthrough={"turn_id": rid})
    return event("response_item", **{**payload, **overrides})


class CodexForkTests(unittest.TestCase):
    def setUp(self):
        self.parent = self._testMethodName + "-parent"
        self.child = self._testMethodName + "-child"
        self.home = Path(TMP.name) / self._testMethodName
        self.folder = self.home / "sessions/2026/10/03"
        self.folder.mkdir(parents=True)
        patcher = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        state_path = conversation_state.state_path
        states = mock.patch.object(conversation_state, "state_path", side_effect=lambda vault, harness, sid:
                                   self.home / "states" / state_path(vault, harness, sid).name)
        states.start()
        self.addCleanup(states.stop)

    def page(self, owner, key, rows, *, base=None, fork=None):
        meta = {"id": owner}
        if base:
            meta["history_base"] = {"thread_id": base[0], "end_byte_offset": base[1]}
        if fork:
            meta["forked_from_id"] = fork
        path = self.folder / ("rollout-" + key + ".jsonl")
        path.write_text("".join(json.dumps(r) + "\n" for r in [event("session_meta", **meta)] + rows), encoding="utf-8")
        return path

    def fork(self, *, parent_rows=None, child_rows=None, fork=None):
        parent = self.page(self.parent, self.parent, parent_rows if parent_rows is not None else turn(self.parent, "p1"))
        child = self.page(self.child, self.child, child_rows if child_rows is not None else turn(self.child, "c1"),
                          base=(self.parent, parent.stat().st_size), fork=fork or self.parent)
        return parent, child

    def guidance(self):
        return it.prompt(VAULT, "codex", self.child, include_organization=False)["text"]

    def test_parent_turns_and_ack_remain_owned_by_parent(self):
        parent = self.page(self.parent, self.parent, turn(self.parent, "p1"))
        first = conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "forks")
        conversation_review.acknowledge(VAULT, "codex", self.parent, first["through"], "no_value", "synthetic fixture")
        with parent.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.parent, "p2")))
        pending = conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "forks")
        self.assertEqual((pending["captured_rounds"], pending["reviewed_rounds"]), (2, 1))
        child = self.page(self.child, self.child, turn(self.child, "c1"),
                          base=(self.parent, parent.stat().st_size), fork=self.parent)
        parent_state = conversation_state.state_path(VAULT, "codex", self.parent)
        before_state = parent_state.read_bytes()
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["captured_rounds"], found["inherited_rounds"], found["reviewed_rounds"]), (1, 2, 0))
        self.assertEqual(found["pending_refs"], [raw.native_ref("codex", self.child, "c1")])
        self.assertEqual(parent_state.read_bytes(), before_state)
        self.assertIn("Turns inherited from the parent conversation: 2", self.guidance())
        # A lost child cursor tracks the same turns again, still without the parent's.
        conversation_state.state_path(VAULT, "codex", self.child).unlink()
        restored = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((restored["ok"], restored["captured_rounds"], restored["inherited_rounds"]), (True, 1, 2))
        # The parent's unreviewed turn stays the parent's.
        self.assertEqual(conversation_capture.status(VAULT, "codex", self.parent)["pending_refs"], [raw.native_ref("codex", self.parent, "p2")])

    def test_untracked_parent_turns_stay_out_of_the_child(self):
        _, child = self.fork()
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertEqual([(r["id"], r["origin_conversation_id"]) for r in parsed["rounds"]],
                         [("p1", self.parent), ("c1", self.child)])
        self.assertIn("codex:" + self.parent + ":p1", parsed["dialogue_v1"]["p1"]["agent"])
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(found["ok"], found)
        # The parent is not tracked here; its turn is still the parent's, not the child's.
        self.assertEqual((found["captured_rounds"], found["inherited_rounds"]), (1, 1))
        self.assertEqual(conversation_capture.capture(VAULT, "codex", self.child, None, "forks")["appended"], 0)
        self.assertIn("capture it and review those turns there", self.guidance())
        # Cited or read through the child, the turn still names its parent.
        cited = conversation_cite.cite(VAULT, "codex/" + self.child, quote="question p1")
        ref = raw.native_ref("codex", self.parent, "p1")
        self.assertEqual(conversation_cite.cite(VAULT, "codex/" + self.child, turn=ref)["round_ref"], cited["round_ref"])
        with self.assertRaisesRegex(ValueError, "0 turns match"):
            conversation_cite.cite(VAULT, "codex/" + self.child, turn=raw.native_ref("codex", self.child, "p1"))
        _, header = raw.find_cited(VAULT.root / cited["path"], raw.native_ref("codex", self.parent, "p1"))
        self.assertEqual(header["conversation"], self.parent)
        [own] = conversation_cite.read_turns(VAULT, [raw.native_ref("codex", self.child, "c1")])["turns"]
        [back] = conversation_cite.read_turns(VAULT, [own["previous"]])["turns"]  # the parent's own transcript, untracked here
        self.assertEqual((back["ref"], back["turn"]), (raw.native_ref("codex", self.parent, "p1"), "p1"))

    def test_review_short_id_cites_the_childs_turn_past_a_parent_and_tail_with_its_prefix(self):
        # #220 review: Codex turn IDs are time-ordered (UUIDv7), so a parent's turn and the open
        # tail can share the 8-character prefix of the child's one tracked turn. The short ID the
        # review read gives must cite that turn, as the prefix is unique only among tracked turns.
        _, child = self.fork(parent_rows=turn(self.parent, "019a0000-p"),
                             child_rows=turn(self.child, "019a0000-c") + turn(self.child, "019a0000-t", finished=False))
        self.assertTrue(conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")["ok"])
        through = it.prompt(VAULT, "codex", self.child, include_organization=False)["through"]
        [read] = conversation_cite.read_review(VAULT, "codex/" + self.child, through)["turns"]
        self.assertEqual((read["short"], read["turn"]), ("019a0000", "019a0000-c"))
        self.assertEqual(conversation_cite.cite(VAULT, "codex/" + self.child, turn=read["short"])["turn"], "019a0000-c")
        # Exact IDs still reach the parent's turn and the open tail.
        self.assertEqual(conversation_cite.cite(VAULT, "codex/" + self.child, turn="019a0000-t")["turn"], "019a0000-t")

    def test_parent_turns_keep_their_owner_when_cited_or_read_from_the_child(self):
        parent, child = self.fork()
        conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "forks")
        conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        cited = conversation_cite.cite(VAULT, "codex/" + self.child, quote="question p1")
        _, header = raw.find_cited(VAULT.root / cited["path"], raw.native_ref("codex", self.parent, "p1"))
        self.assertEqual((cited["turn"], header["conversation"]), ("p1", self.parent))
        # The parent's own citation of that turn is the same round of the same record.
        again = conversation_cite.cite(VAULT, "codex/" + self.parent, quote="question p1")
        self.assertEqual((again["reused"], again["round_ref"]), (True, cited["round_ref"]))
        [own] = conversation_cite.read_turns(VAULT, [raw.native_ref("codex", self.child, "c1")])["turns"]
        self.assertEqual(own["previous"], raw.native_ref("codex", self.parent, "p1"))
        # A child coordinate cannot pass for the parent's turn.
        with self.assertRaisesRegex(ValueError, "belongs to the fork parent; read native:codex:"):
            conversation_cite.read_turns(VAULT, [raw.native_ref("codex", self.child, "p1")])
        [back] = conversation_cite.read_turns(VAULT, [own["previous"]])["turns"]
        self.assertEqual((back["ref"], back["position"], back["previous"]), (own["previous"], 1, None))

    def test_paginated_parent_and_child_follow_declared_byte_bounds(self):
        first = self.page(self.parent, self.parent + "-old", turn(self.parent, "p1"))
        second = self.page(self.parent, self.parent, turn(self.parent, "p2"),
                           base=(self.parent + "-old", first.stat().st_size))
        child_first = self.page(self.child, self.child + "-old", turn(self.child, "c1"),
                                base=(self.parent, second.stat().st_size), fork=self.parent)
        child = self.page(self.child, self.child, turn(self.child, "c2"),
                          base=(self.child + "-old", child_first.stat().st_size), fork=self.parent)
        with second.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.parent, "excluded")))
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertEqual([r["id"] for r in parsed["rounds"]], ["p1", "p2", "c1", "c2"])
        self.assertFalse(parsed["pending_tail"])
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((found["captured_rounds"], found["inherited_rounds"]), (2, 2))

    def test_unlinked_parent_and_foreign_user_items_are_rejected(self):
        for bad in ("fork", "user", "turn", "duplicate"):
            with self.subTest(bad=bad):
                rows = turn(self.child, "c1" if bad != "duplicate" else "p1")
                if bad == "user":
                    rows[1]["payload"]["thread_id"] = self.parent
                if bad == "turn":
                    rows[1]["payload"]["turn_id"] = "wrong-turn"
                _, child = self.fork(child_rows=rows, fork="unrelated" if bad == "fork" else self.parent)
                with self.assertRaises(ValueError):
                    transcripts.read(str(child), "codex", self.child)

    def test_open_parent_tail_is_not_completed_by_the_child(self):
        _, child = self.fork(parent_rows=turn(self.parent, "p1", finished=False))
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertEqual([r["id"] for r in parsed["rounds"]], ["c1"])
        self.assertFalse(parsed["pending_tail"])
        self.assertEqual(parsed["coverage"]["ancestor_pending_tails"], 1)
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((found["ok"], found["captured_rounds"], found["inherited_rounds"]), (True, 1, 0))
        self.assertIn("The declared history range of the fork's parent ends with unfinished turns", self.guidance())

    def test_parent_tracked_in_another_scope_keeps_its_turns(self):
        parent, child = self.fork()
        first = conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "other")
        self.assertTrue(first["ok"], first)
        captured = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(captured["ok"], captured)
        # The parent reviews its turn in its own scope; the child does not take it over.
        self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
        self.assertEqual(conversation_capture.status(VAULT, "codex", self.parent)["pending_refs"], [raw.native_ref("codex", self.parent, "p1")])
        # Evidence the child needs from that turn still names the parent.
        cited = conversation_cite.cite(VAULT, "codex/" + self.child, quote="question p1")
        _, header = raw.find_cited(VAULT.root / cited["path"], raw.native_ref("codex", self.parent, "p1"))
        self.assertEqual(header["conversation"], self.parent)
        self.assertTrue(cited["path"].startswith("_cited/.records/"), cited)     # the one root record

    def test_parent_cursor_with_stored_and_native_turns_is_left_alone(self):
        parent = self.page(self.parent, self.parent, turn(self.parent, "p1") + turn(self.parent, "p2"))
        conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "forks")
        # An upgraded parent keeps its first turn as a stored `_raw/` round.
        path = conversation_state.state_path(VAULT, "codex", self.parent)
        state = json.loads(path.read_text(encoding="utf-8"))
        state["rounds"][0]["ref"] = "00_Scope/Forks/_raw/.records/codex-legacy.txt#1"
        path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        before = path.read_bytes()
        child = self.page(self.child, self.child, turn(self.child, "c1"),
                          base=(self.parent, parent.stat().st_size), fork=self.parent)
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((found["ok"], found["captured_rounds"], found["inherited_rounds"]), (True, 1, 2))
        self.assertEqual(path.read_bytes(), before)

    def test_delivered_thread_message_is_a_native_trigger_not_a_human_prompt(self):
        rows = turn(self.child, "c1")
        rows[1] = event("response_item", type="function_call_output", namespace="codex_app",
                        name="send_message_to_thread", output="synthetic delivered task",
                        internal_chat_message_metadata_passthrough={"turn_id": "c1"})
        parent, child = self.fork(child_rows=rows)
        conversation_capture.capture(VAULT, "codex", self.parent, str(parent), "forks")
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertFalse(parsed["pending_tail"])
        self.assertIn('"native_trigger": "thread_message"', parsed["dialogue_v1"]["c1"]["user"])
        captured = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(captured["ok"], captured)
        self.assertEqual((captured["captured_rounds"], captured["inherited_rounds"]), (1, 1))
        self.assertIn("a message from another conversation", self.guidance())
        # A regular tool result or a result for another turn cannot become input.
        for change in ({"call_id": "ordinary-call"},
                       {"internal_chat_message_metadata_passthrough": {"turn_id": "foreign"}}):
            changed = json.loads(json.dumps(rows))
            changed[1]["payload"].update(change)
            _, child = self.fork(child_rows=changed)
            try:
                refused = transcripts.read(str(child), "codex", self.child)
            except ValueError:
                continue
            self.assertEqual([r["id"] for r in refused["rounds"]], ["p1"])
            self.assertFalse(refused["pending_tail"])
            self.assertEqual(refused["coverage"]["skipped_turns"][0]["id"], "c1")

    def test_delivered_message_keeps_existing_input_and_resumable_turns_unchanged(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                sid = self.child + ("-resume" if resume else "-input")
                delivered = event("response_item", type="function_call_output", namespace="codex_app",
                                  name="ordinary_fixture", output="delivered task",
                                  internal_chat_message_metadata_passthrough={"turn_id": "c1"})
                rows = turn(sid, "c1")
                if resume:
                    prior = turn(sid, "prior")
                    prior[-1] = event("event_msg", type="turn_aborted", turn_id="prior")
                    rows[1] = delivered
                    rows = prior + rows
                else:
                    rows.insert(2, delivered)
                path = self.page(sid, sid, rows)
                first = conversation_capture.capture(VAULT, "codex", sid, str(path), "forks")
                self.assertTrue(first["ok"], first)
                # The tracked hash holds: a turn with input or resumable context reads as before.
                delivered["payload"]["name"] = "send_message_to_thread"
                self.page(sid, sid, rows)
                repeated = conversation_capture.capture(VAULT, "codex", sid, None, "forks")
                self.assertTrue(repeated["ok"], repeated)
                self.assertEqual((repeated["appended"], repeated["changed"]), (0, 0))
                self.assertEqual(repeated["through"], first["through"])

    def test_created_thread_tracks_its_first_answer_without_a_human_prompt(self):
        rows = turn(self.child, "c1")
        rows[1] = thread_start("c1")
        _, child = self.fork(child_rows=rows[:-1])
        pending = transcripts.read(str(child), "codex", self.child)
        self.assertTrue(pending["pending_tail"])
        self.assertEqual([r["id"] for r in pending["rounds"]], ["p1"])
        _, child = self.fork(child_rows=rows)
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertFalse(parsed["diagnostics"])
        pair = parsed["dialogue_v1"]["c1"]
        self.assertEqual(json.loads(pair["user"]), {"native_trigger": "thread_message", "content": "delegated work"})
        self.assertNotIn("delegated work", parsed["rounds"][-1]["agent"])
        captured = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((captured["inherited_rounds"], captured["captured_rounds"], captured["prompt_count"]),
                         (1, 1, 0))
        self.assertEqual(captured["pending_refs"], [raw.native_ref("codex", self.child, "c1")])

    def test_created_thread_does_not_replace_input_or_resume_context(self):
        for mode in ("before", "after", "resume"):
            with self.subTest(mode=mode):
                sid = self.child + mode
                rows = turn(sid, "c1")
                delivered = thread_start("c1", name="unrecognized")
                if mode == "resume":
                    prior = turn(sid, "prior")
                    prior[-1] = event("event_msg", type="turn_aborted", turn_id="prior")
                    rows[1] = delivered
                    rows = prior + rows
                else:
                    rows.insert(1 if mode == "before" else -1, delivered)
                path = self.page(sid, sid, rows)
                old = transcripts.read(str(path), "codex", sid)["dialogue_v1"]
                delivered["payload"]["name"] = "create_thread"
                self.page(sid, sid, rows)
                self.assertEqual(transcripts.read(str(path), "codex", sid)["dialogue_v1"], old)

    def test_created_thread_requires_a_matching_delivery(self):
        for change in ({"call_id": "ordinary"}, {"namespace": "other"}, {"output": ""},
                       {"internal_chat_message_metadata_passthrough": {}}):
            with self.subTest(change=change):
                rows = turn(self.child, "c1")
                rows[1] = thread_start("c1", **change)
                path = self.page(self.child, self.child, rows)
                parsed = transcripts.read(str(path), "codex", self.child)
                self.assertEqual(parsed["rounds"], [])
                self.assertEqual(parsed["coverage"]["skipped_turns"][0]["id"], "c1")
        rows[1] = thread_start("foreign")
        path = self.page(self.child, self.child, rows)
        with self.assertRaisesRegex(ValueError, "Codex response identity mismatch"):
            transcripts.read(str(path), "codex", self.child)

    def test_created_thread_delivery_does_not_supply_the_next_turn(self):
        rows = turn(self.child, "c1")
        rows[1:2] = [thread_start("c1"), thread_start("c1")]
        following = turn(self.child, "c2")
        del following[1]
        path = self.page(self.child, self.child, rows + following)
        parsed = transcripts.read(str(path), "codex", self.child)
        self.assertEqual([r["id"] for r in parsed["rounds"]], ["c1"])
        self.assertEqual(parsed["dialogue_v1"]["c1"]["user"].count("delegated work"), 1)
        self.assertEqual(parsed["coverage"]["skipped_turns"],
                         [{"id": "c2", "reason": "missing input for completed turn"}])

    def test_created_thread_backfills_a_skipped_first_turn_once_after_review(self):
        sid = self.child
        first = turn(sid, "c1")
        first[1] = thread_start("c1", name="unrecognized")
        rows = first + turn(sid, "c2")
        path = self.page(sid, sid, rows)
        old = conversation_capture.capture(VAULT, "codex", sid, str(path), "forks")
        self.assertTrue(old["ok"])
        self.assertEqual(old["coverage"]["skipped_turns"][0]["id"], "c1")
        self.assertEqual(old["captured_rounds"], 1)
        conversation_review.acknowledge(VAULT, "codex", sid, old["through"], "no_value", "reviewed c2")
        first[1]["payload"]["name"] = "create_thread"
        self.page(sid, sid, rows)
        for appended in (1, 0):
            state = conversation_capture.capture(VAULT, "codex", sid, str(path), "forks")
            self.assertTrue(state["ok"], state["capture_error"])
            self.assertNotIn("skipped_turns", state["coverage"])
            self.assertEqual((state["appended"], state["changed"], state["reviewed_rounds"]), (appended, 0, 1))
            self.assertEqual(state["pending_refs"], [raw.native_ref("codex", sid, "c1")])

    def test_explicit_resume_can_follow_an_abort_before_the_first_input(self):
        sid = self.child
        aborted = [event("event_msg", type="task_started", turn_id="prior"),
                   event("event_msg", type="turn_aborted", turn_id="prior")]
        rows = turn(sid, "retry")
        del rows[1]
        attribution = {"turn_id": "retry", "turn_trigger": "resume_interrupted_task"}
        rows[0]["payload"]["turn_attribution"] = attribution
        path = self.page(sid, sid, aborted + rows)
        parsed = transcripts.read(str(path), "codex", sid)
        self.assertFalse(parsed["diagnostics"])
        self.assertEqual([r["id"] for r in parsed["rounds"]], ["retry"])
        self.assertEqual(json.loads(parsed["dialogue_v1"]["retry"]["user"]),
                         {"native_trigger": "resume_interrupted_task"})

        for change in ({"turn_id": "foreign"}, {"turn_trigger": "composer"}):
            rows[0]["payload"]["turn_attribution"] = {**attribution, **change}
            self.page(sid, sid, aborted + rows)
            parsed = transcripts.read(str(path), "codex", sid)
            self.assertEqual(parsed["coverage"]["skipped_turns"][0]["id"], "retry")

    def test_created_thread_retries_an_unchanged_empty_cursor_once(self):
        for delivered in (True, False):
            with self.subTest(delivered=delivered):
                sid = self.child + str(delivered)
                rows = turn(sid, "c1")
                if delivered:
                    rows[1] = thread_start("c1")
                else:
                    del rows[1]
                path = self.page(sid, sid, rows)
                # Older readers stored a diagnostic and the current fingerprint, but no pending refs.
                with conversation_state.state_lock(VAULT, "codex", sid) as cursor:
                    old = conversation_state.load_state(VAULT, cursor, "codex", sid)
                    old.update(session="forks", transcript_path=str(path), capture_pending=True,
                               capture_failure_phase="read", capture_refused=False,
                               capture_error="incomplete content for completed Codex turn c1",
                               native_fingerprint=transcripts.native_fingerprint(str(path), "codex", sid))
                    conversation_state.save_state(cursor, old)
                # Successful reads with no additions stay out of the activity log.
                result = it.capture_known(VAULT)
                self.assertTrue(result["ok"], result)
                self.assertEqual([r["appended"] for r in result["captures"]], [1] if delivered else [])
                state = conversation_capture.status(VAULT, "codex", sid)
                self.assertEqual(bool(state["coverage"].get("skipped_turns")), not delivered)
                self.assertEqual(it.capture_known(VAULT)["captures"], [])

    def test_skipped_turns_retry_once_per_engine_even_without_a_pending_round(self):
        sid = self.child
        rows = turn(sid, "c1")
        del rows[1]
        path = self.page(sid, sid, rows)
        first = conversation_capture.capture(VAULT, "codex", sid, str(path), "forks")
        self.assertTrue(first["ok"], first)
        self.assertFalse(first["pending"])
        with conversation_state.state_lock(VAULT, "codex", sid) as cursor:
            saved = conversation_state.load_state(VAULT, cursor, "codex", sid)
            saved["capture_read_engine"] = "older engine"
            conversation_state.save_state(cursor, saved)
        with mock.patch.object(conversation_capture, "capture", wraps=conversation_capture.capture) as capture:
            for _ in range(2):
                self.assertTrue(it.capture_known(VAULT)["ok"])
            self.assertEqual(capture.call_count, 1)

    def inherited_cursor(self, first, case):
        self.child = self._testMethodName + "-" + case
        _, child = self.fork(parent_rows=first + turn(self.parent, "p2") + turn(self.parent, "p3"))
        state = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(state["ok"], state["capture_error"])
        conversation_review.acknowledge(VAULT, "codex", self.child, state["through"], "no_value", "reviewed c1")
        cursor = conversation_state.state_path(VAULT, "codex", self.child)
        old = json.loads(cursor.read_text(encoding="utf-8"))
        # Reproduce the older cursor, keeping the exact same history_base and parent bytes.
        complete = old.pop("inherited")
        self.assertEqual([r["id"] for r in complete["rounds"]], ["p1", "p2", "p3"])
        old["inherited"] = {"rounds": complete["rounds"][1:]}
        return cursor, old, complete

    def test_fork_recovers_a_skipped_parent_trigger_without_reopening_the_child(self):
        for trigger in ("create_thread", "resume_interrupted_task"):
            with self.subTest(trigger=trigger):
                first = turn(self.parent, "p1")
                if trigger == "create_thread":
                    first[1] = thread_start("p1")
                else:
                    del first[1]
                    first[0]["payload"]["turn_attribution"] = {"turn_id": "p1", "turn_trigger": trigger}
                cursor, old, complete = self.inherited_cursor(first, trigger)
                conversation_state.save_state(cursor, old)
                # A later parent turn outside the fork boundary is irrelevant.
                with (self.folder / ("rollout-" + self.parent + ".jsonl")).open("a", encoding="utf-8") as f:
                    f.writelines(json.dumps(row) + "\n" for row in turn(self.parent, "later"))
                for _ in range(2):
                    found = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
                    self.assertTrue(found["ok"], found["capture_error"])
                    self.assertEqual((found["appended"], found["changed"], found["pending_refs"]), (0, 0, []))
                    saved = json.loads(cursor.read_text(encoding="utf-8"))
                    self.assertEqual(saved["inherited"], complete)
                    self.assertEqual(saved["rounds"], old["rounds"])
                    self.assertEqual(saved["reviews"], old["reviews"])

    def test_fork_recovers_the_unnamed_answer_of_a_converted_parent_once(self):
        for checked in (False, True):
            with self.subTest(checked=checked):
                first = turn(self.parent, "p1")
                first[-1]["payload"]["last_agent_message"] = None
                for row in first:
                    row["payload"].pop("phase", None)
                cursor, old, complete = self.inherited_cursor(first, str(checked))
                self.assertTrue(complete["inputs_checked"] and complete["answers_checked"])
                # v7.3.0 had already checked the inputs when it left this turn out.
                old["inherited"].update({"inputs_checked": True}, **({"answers_checked": True} if checked else {}))
                conversation_state.save_state(cursor, old)
                found = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
                self.assertEqual(found["ok"], not checked, found["capture_error"])
                self.assertEqual(found["pending_refs"], [])
                saved = json.loads(cursor.read_text(encoding="utf-8"))
                self.assertEqual(saved["inherited"], old["inherited"] if checked else complete)

    def test_fork_refuses_other_parent_edits_even_beside_a_recovered_trigger(self):
        for case in ("ordinary", "late_input", "delivered", "hash", "owner", "removed", "order",
                     "boundary", "base", "already_checked"):
            with self.subTest(case=case):
                first = turn(self.parent, "p1")
                if case == "late_input":
                    first.insert(1, thread_start("p1"))
                elif case != "ordinary":
                    name = "send_message_to_thread" if case == "delivered" else "create_thread"
                    first[1] = thread_start("p1", name=name)
                cursor, old, complete = self.inherited_cursor(first, case)
                known = old["inherited"]["rounds"]
                first_saved = complete["rounds"][0]
                if case == "hash":
                    known[0]["hash"] = first_saved["hash"]
                elif case == "owner":
                    known[0]["ref"] = raw.native_ref("codex", "other", "p2")
                elif case == "removed":
                    known.insert(0, dict(first_saved, id="lost", ref=raw.native_ref("codex", self.parent, "lost")))
                elif case == "order":
                    known.reverse()
                elif case == "boundary":
                    old["native_fingerprint"]["history"][0]["through"] += 1
                elif case == "base":
                    old["native_fingerprint"]["history"][0]["path"] += ".other"
                elif case == "already_checked":
                    old["inherited"]["inputs_checked"] = True
                conversation_state.save_state(cursor, old)
                refused = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
                self.assertFalse(refused["ok"], refused)
                self.assertIn("inherited native prefix changed", refused["capture_error"])
                self.assertEqual(json.loads(cursor.read_text(encoding="utf-8"))["inherited"], old["inherited"])

    def test_changed_parent_prefix_is_refused_without_tracking(self):
        parent, child = self.fork()
        found = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertTrue(found["ok"], found)
        # A same-length edit inside the declared parent range keeps the byte bound.
        parent.write_bytes(parent.read_bytes().replace(b"answer p1", b"ANSWER p1"))
        refused = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
        self.assertFalse(refused["ok"], refused)
        self.assertIn("inherited native prefix changed", refused["capture_error"])
        self.assertEqual((refused["captured_rounds"], refused["inherited_rounds"]), (1, 1))

    def test_legacy_empty_fields_require_failed_source_discovery(self):
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "codex", self.child), "codex", self.child)
        s.update(capture_pending=True, capture_error="ValueError: native transcript path unavailable")
        before = json.dumps(s, sort_keys=True)
        existing = self.page(self.child, self.child, turn(self.child, "c1"))
        for found, expected in ((None, "awaiting_input"), (str(self.home / "missing.jsonl"), "awaiting_input"),
                                (str(existing), "retryable"), (str(self.home), "action_required")):
            with self.subTest(found=found), mock.patch.object(conversation_capture, "locate_transcript", return_value=found):
                self.assertEqual(conversation_capture._capture_recovery(VAULT, s)["state"], expected)
                self.assertEqual(json.dumps(s, sort_keys=True), before)
        with mock.patch.object(conversation_capture, "locate_transcript", side_effect=PermissionError("fixture")):
            advice = conversation_capture._capture_recovery(VAULT, s)
            self.assertEqual((advice["state"], advice["basis"]), ("action_required", "source_lookup_failed"))
        s["prompt_count"] = 1
        with mock.patch.object(conversation_capture, "locate_transcript", return_value=None):
            self.assertEqual(conversation_capture._capture_recovery(VAULT, s)["state"], "action_required")

    def test_legacy_failure_phase_does_not_infer_no_input_from_empty_fields(self):
        s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "codex", self.child), "codex", self.child)
        # What an engine read whole and refused is told apart from what the user can act on. A
        # cursor with no mark of which engine refused it is read once more by this one.
        for error, phase, state in (("WriteError: 착지 미정", "landing", "action_required"),
                                    ("ValueError: conversation scope changed", "landing", "action_required"),
                                    ("ValueError: native round identity prefix changed", "replay", "retryable"),
                                    ("ValueError: Codex history identity mismatch", "read", "retryable"),
                                    ("unrecognized old failure", "unknown", "action_required")):
            with self.subTest(error=error):
                s["capture_error"] = error
                advice = conversation_capture._capture_recovery(VAULT, s)
                self.assertEqual((advice["state"], advice["phase"]), (state, phase))
        s["capture_failure_phase"] = "read"
        with mock.patch.object(conversation_capture, "locate_transcript", side_effect=AssertionError("recorded phase is sufficient")):
            self.assertEqual(conversation_capture._capture_recovery(VAULT, s)["basis"], "recorded_phase")
        # A recorded miss is checked against the disk: the source may be there now (#203).
        s["capture_failure_phase"] = "source"
        s["capture_error"] = "FileNotFoundError: fixture"
        existing = self.page(self.child, self.child, turn(self.child, "c1"))
        with mock.patch.object(conversation_capture, "locate_transcript", return_value=str(existing)):
            self.assertEqual(conversation_capture._capture_recovery(VAULT, s)["state"], "retryable")


def compress(path, *, keep=False):
    """Codex's cold-rollout compression: `<name>.zst` with the plain size and mtime, then the
    plain file removed (`keep` is the moment between the two)."""
    import zstandard
    zst = path.with_name(path.name + ".zst")
    zst.write_bytes(zstandard.ZstdCompressor(level=3).compress(path.read_bytes()))
    st = path.stat()
    os.utime(zst, ns=(st.st_atime_ns, st.st_mtime_ns))
    if not keep:
        path.unlink()
    return zst


def restore(zst):
    """Codex's resume: the plain file back with the mtime, the `.zst` removed."""
    import zstandard
    plain = zst.with_suffix("")
    plain.write_bytes(zstandard.ZstdDecompressor().decompress(zst.read_bytes()))
    st = zst.stat()
    os.utime(plain, ns=(st.st_atime_ns, st.st_mtime_ns))
    zst.unlink()
    return plain


class CompressedRolloutTests(unittest.TestCase):
    """Codex compresses a rollout left 7 days to `.jsonl.zst` in place (#203)."""
    setUp, page, fork = CodexForkTests.setUp, CodexForkTests.page, CodexForkTests.fork

    def stored(self, sid):
        return json.loads(conversation_state.state_path(VAULT, "codex", sid).read_text(encoding="utf-8"))

    def test_compressed_rollout_is_the_same_conversation_not_a_new_one(self):
        from osk import response_growth
        usage = {"input_tokens": 7, "cached_input_tokens": 5}
        rows = (turn(self.parent, "p1") + [event("event_msg", type="token_count", info={"total_token_usage": usage})]
                + turn(self.parent, "p2"))
        plain = self.page(self.parent, self.parent, rows)
        first = conversation_capture.capture(VAULT, "codex", self.parent, str(plain), "forks")
        conversation_review.acknowledge(VAULT, "codex", self.parent, first["through"], "no_value", "synthetic fixture")
        fingerprint = self.stored(self.parent)["native_fingerprint"]
        zst = compress(plain)
        self.assertEqual(conversation_capture.locate_transcript(VAULT, "codex", self.parent, str(plain)), str(zst.resolve()))
        self.assertEqual(adapters.get("codex").transcripts(self.parent), [zst])
        # Plain bytes and the kept mtime: the stored fingerprint holds, so nothing is due.
        self.assertEqual(transcripts.native_fingerprint(str(zst), "codex", self.parent), fingerprint)
        self.assertEqual(it._known_pending(VAULT, None)[0], [])
        again = conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")
        self.assertTrue(again["ok"], again)
        self.assertEqual((again["appended"], again["changed"], again["through"]), (0, 0, first["through"]))
        self.assertEqual(again["transcript_path"], str(zst.resolve()))
        # The other native readers see the plain bytes too.
        self.assertEqual(response_growth.profile(VAULT, str(zst), "codex", self.parent)["usage"], usage)
        self.assertIsNone(adapters.get("codex").subagent(str(zst), self.parent))
        # Resumed, Codex restores the plain file first; only a new turn is new.
        plain = restore(zst)
        with plain.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.parent, "p3")))
        resumed = conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")
        self.assertEqual((resumed["ok"], resumed["appended"], resumed["transcript_path"]),
                         (True, 1, str(plain.resolve())))

    def test_both_forms_during_the_switch_read_as_one_rollout(self):
        parent, child = self.fork()
        before = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        fingerprint = self.stored(self.child)["native_fingerprint"]
        for path in (parent, child):
            compress(path, keep=True)
        self.assertEqual(adapters.get("codex").transcripts(self.child), [child])
        self.assertEqual(transcripts.native_fingerprint(str(child), "codex", self.child), fingerprint)
        during = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
        self.assertEqual((during["ok"], during["appended"]), (True, 0))
        # The plain file goes between the lookup and the read: the read takes the `.zst`.
        for path in (parent, child):
            path.unlink()
        self.assertEqual([r["id"] for r in transcripts.read(str(child), "codex", self.child)["rounds"]], ["p1", "c1"])
        after = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((after["ok"], after["appended"], after["through"]), (True, 0, before["through"]))
        self.assertEqual(self.stored(self.child)["native_fingerprint"], fingerprint)

    def test_compressed_history_base_keeps_its_plain_byte_bound(self):
        first = self.page(self.parent, self.parent + "-old", turn(self.parent, "p1"))
        second = self.page(self.parent, self.parent, turn(self.parent, "p2"),
                           base=(self.parent + "-old", first.stat().st_size))
        bound = second.stat().st_size
        child = self.page(self.child, self.child, turn(self.child, "c1"), base=(self.parent, bound), fork=self.parent)
        with second.open("a", encoding="utf-8") as f:   # past the declared bound
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.parent, "excluded")))
        before = conversation_capture.capture(VAULT, "codex", self.child, str(child), "forks")
        self.assertEqual((before["captured_rounds"], before["inherited_rounds"]), (1, 2))
        fingerprint = self.stored(self.child)["native_fingerprint"]
        compress(first), compress(second)
        self.assertEqual(transcripts.native_fingerprint(str(child), "codex", self.child), fingerprint)
        self.assertTrue(all(page["path"].endswith(".jsonl") for page in fingerprint["history"]), fingerprint)
        parsed = transcripts.read(str(child), "codex", self.child)
        self.assertEqual([r["id"] for r in parsed["rounds"]], ["p1", "p2", "c1"])
        # The conversation's own page compressed as well.
        compress(child)
        again = conversation_capture.capture(VAULT, "codex", self.child, None, "forks")
        self.assertEqual((again["ok"], again["appended"], again["through"]), (True, 0, before["through"]))
        # A bound past the plain bytes is refused as before, not read short.
        sid = self.child + "-far"
        far = self.page(sid, sid, turn(sid, "f1"), base=(self.parent, bound + 10 ** 6), fork=self.parent)
        with self.assertRaisesRegex(ValueError, "exceeds source"):
            transcripts.read(str(far), "codex", sid)

    def test_missing_source_error_with_a_compressed_rollout_is_retried(self):
        plain = self.page(self.parent, self.parent, turn(self.parent, "p1"))
        first = conversation_capture.capture(VAULT, "codex", self.parent, str(plain), "forks")
        conversation_review.acknowledge(VAULT, "codex", self.parent, first["through"], "no_value", "synthetic fixture")
        compress(plain)
        # What an engine without `.zst` support left: a miss of the source that is there.
        path = conversation_state.state_path(VAULT, "codex", self.parent)
        s = self.stored(self.parent)
        s.update(capture_pending=True, capture_failure_phase="source", capture_path=str(plain),
                 capture_error=f"FileNotFoundError: [Errno 2] No such file or directory: '{plain}'")
        path.write_text(json.dumps(s, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        advice = conversation_capture.status(VAULT, "codex", self.parent)["capture_recovery"]
        self.assertEqual((advice["state"], advice["phase"], advice["basis"]), ("retryable", "source", "source_lookup"))
        self.assertIn("includes compressed Codex transcripts", advice["next_action"])
        # The fingerprint did not change, yet the error is retried and cleared.
        [due] = it._known_pending(VAULT, None)[0]
        self.assertEqual(due["conversation_id"], self.parent)
        self.assertEqual(it.catchup(VAULT, 1)["jobs"], [])
        cleared = conversation_capture.status(VAULT, "codex", self.parent)
        self.assertEqual((cleared["ok"], cleared["capture_error"], cleared["capture_recovery"]["state"]),
                         (True, None, "ready"))
        # With neither form on this device the advice says so.
        native_io.on_disk(plain).unlink()
        s = self.stored(self.parent)
        s.update(capture_pending=True, capture_failure_phase="source", capture_error="FileNotFoundError: gone")
        path.write_text(json.dumps(s, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        advice = conversation_capture.status(VAULT, "codex", self.parent)["capture_recovery"]
        self.assertEqual(advice["state"], "action_required")
        self.assertIn("or as a Codex-compressed file (`.jsonl.zst`)", advice["next_action"])

    def test_an_unchanged_source_with_another_error_is_not_read_again(self):
        plain = self.page(self.parent, self.parent, turn(self.parent, "p1"))
        with plain.open("a", encoding="utf-8") as f:
            f.write('{"type": "event_msg", "payl')      # a tail the writer never finished
        first = conversation_capture.capture(VAULT, "codex", self.parent, str(plain), "forks")
        self.assertIn("incomplete JSONL tail", first["capture_error"])
        conversation_review.acknowledge(VAULT, "codex", self.parent, first["through"], "no_value", "synthetic fixture")
        compress(plain)
        # The error stands, but nothing changed: the next catch-up does not decompress it again.
        self.assertEqual(conversation_capture.status(VAULT, "codex", self.parent)["capture_recovery"]["state"], "action_required")
        self.assertEqual(it._known_pending(VAULT, None)[0], [])

    def test_a_missing_decompressor_is_named_not_taken_for_a_lost_source(self):
        plain = self.page(self.parent, self.parent, turn(self.parent, "p1"))
        conversation_capture.capture(VAULT, "codex", self.parent, str(plain), "forks")
        zst = compress(plain)
        with mock.patch.object(native_io, "_zstd", side_effect=native_io.ZstdMissing("no zstandard")):
            failed = conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")
            self.assertEqual(it._known_pending(VAULT, None)[2][0]["phase"], "native_lookup")
        self.assertFalse(failed["ok"])
        self.assertEqual((failed["capture_recovery"]["state"], failed["capture_recovery"]["phase"]),
                         ("action_required", "dependency"))
        self.assertIn("zstandard", failed["capture_recovery"]["next_action"])
        self.assertEqual(self.stored(self.parent)["capture_path"], str(zst.resolve()))   # kept for the retry
        self.assertTrue(conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")["ok"])


class RevertedTurnTests(unittest.TestCase):
    """Codex `thread/revert` continues on a new page that keeps the old one only up to a turn (#208)."""
    setUp, page = CodexForkTests.setUp, CodexForkTests.page

    def revert(self, sid, *, reviewed=False):
        """Page A holds t1·t2 and the cursor tracks both; page B keeps A up to t2 and adds t2b."""
        old = self.page(sid, sid + "-a", turn(sid, "t1"))
        bound = old.stat().st_size
        first = conversation_capture.capture(VAULT, "codex", sid, str(old), "forks")
        with old.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(sid, "t2")))
        second = conversation_capture.capture(VAULT, "codex", sid, str(old), "forks")
        if reviewed:
            conversation_review.acknowledge(VAULT, "codex", sid, second["through"], "no_value", "synthetic fixture")
        new = self.page(sid, sid + "-b", turn(sid, "t2b"), base=(sid + "-a", bound))
        return first, second, old, new

    def test_an_unreviewed_reverted_turn_leaves_the_cursor(self):
        first, second, _, new = self.revert(self.parent)
        found = conversation_capture.capture(VAULT, "codex", self.parent, str(new), "forks")
        self.assertTrue(found["ok"], found)
        self.assertEqual(transcripts.read(str(new), "codex", self.parent)["reverted"], ["t2"])
        self.assertEqual((found["captured_rounds"], found["appended"], found["reverted"]), (2, 1, 1))
        self.assertEqual(found["pending_refs"], [raw.native_ref("codex", self.parent, t) for t in ("t1", "t2b")])
        # The snapshot that held t2 is gone; the one before it still closes t1.
        snapshots = json.loads(conversation_state.state_path(VAULT, "codex", self.parent).read_text(encoding="utf-8"))["snapshots"]
        self.assertEqual(set(snapshots), {first["through"], found["through"]})
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "codex", self.parent, second["through"], "no_value", "synthetic fixture")
        self.assertEqual(conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")["appended"], 0)

    def test_a_reviewed_revert_preserves_the_ack_and_tracks_the_replacement_once(self):
        _, second, _, new = self.revert(self.parent, reviewed=True)
        path = conversation_state.state_path(VAULT, "codex", self.parent)
        before = json.loads(path.read_text(encoding="utf-8"))
        found = conversation_capture.capture(VAULT, "codex", self.parent, str(new), "forks")
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["captured_rounds"], found["reviewed_rounds"], found["reverted_reviewed"]), (2, 1, 1))
        self.assertEqual(found["pending_refs"], [raw.native_ref("codex", self.parent, "t2b")])
        after = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(after["reviews"], before["reviews"])
        self.assertEqual(after["reviewed_count"], before["reviewed_count"])
        self.assertEqual(after["rounds"][1], {**before["rounds"][1], "reverted_reviewed": True})
        self.assertEqual(conversation_review.review_status(VAULT, "codex", self.parent, second["through"])["status"], "complete")
        self.assertNotEqual(second["through"], found["through"])
        job = it.prompt(VAULT, "codex", self.parent, include_organization=False)
        self.assertIn("1 turn at position 2", job["range"])
        self.assertIn("rewind_context", job)
        shown = conversation_cite.read_review(VAULT, "codex/" + self.parent, job["through"])
        self.assertEqual([t["turn"] for t in shown["turns"]], ["t2b"])
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "codex", self.parent, second["through"], "no_value", "late reply")
        closed = conversation_review.acknowledge(VAULT, "codex", self.parent, job["through"], "no_value", "new answer")
        self.assertFalse(closed["pending"])
        again = conversation_capture.capture(VAULT, "codex", self.parent, None, "forks")
        self.assertEqual((again["appended"], again["reverted"], again["pending_refs"]), (0, 0, []))

    def test_older_refusal_finds_the_unique_successor_even_when_the_old_page_is_readable(self):
        sid = self.parent
        old = self.page(sid, sid, [])
        limit = old.stat().st_size
        self.page(sid, sid, turn(sid, "original"))
        previous = conversation_capture.capture(VAULT, "codex", sid, str(old), "forks")
        conversation_review.acknowledge(VAULT, "codex", sid, previous["through"], "no_value", "reviewed")
        path = conversation_state.state_path(VAULT, "codex", sid)
        state = json.loads(path.read_text(encoding="utf-8"))
        state.update(capture_error="ValueError: Codex reverted a reviewed turn (thread/revert); the review cursor was not moved",
                     capture_pending=True, capture_failure_phase="replay", capture_refused={"engine": "old"})
        conversation_state.save_state(path, state)
        middle = self.page(sid, sid + "_middle", [], base=(sid, limit))
        last = self.page(sid, sid + "_last", turn(sid, "retry"), base=("middle", middle.stat().st_size))
        other = self.page(sid, sid + "_ambiguous", turn(sid, "unrelated"), base=(sid, limit))
        blocked = conversation_capture.capture(VAULT, "codex", sid, None, "forks")
        self.assertIn("ambiguous", blocked["capture_error"])
        self.assertEqual(blocked["transcript_path"], str(old.resolve()))
        other.unlink()
        # capture_known passes the last verified path, not None.
        found = conversation_capture.capture(VAULT, "codex", sid, str(old), "forks")
        self.assertTrue(found["ok"], found)
        self.assertEqual(found["transcript_path"], str(last.resolve()))
        self.assertEqual(found["pending_refs"], [raw.native_ref("codex", sid, "retry")])
        self.assertEqual((found["reviewed_rounds"], found["reviewed_through"]), (0, None))
        self.assertNotIn("codex_revert_pending", json.loads(path.read_text(encoding="utf-8")))

    def test_replacement_still_being_written_is_not_acknowledged(self):
        sid = self.parent
        _, previous, old, new = self.revert(sid, reviewed=True)
        head = new.read_bytes().splitlines(keepends=True)[0]
        new.write_bytes(head + b"".join((json.dumps(r) + "\n").encode() for r in turn(sid, "retry", finished=False)))
        partial = conversation_capture.capture(VAULT, "codex", sid, str(new), "forks")
        self.assertTrue(partial["ok"] and partial["capture_pending"], partial)
        self.assertEqual((partial["pending_refs"], partial["reviewed_rounds"]), ([], 1))
        self.assertEqual(conversation_review.review_status(VAULT, "codex", sid, previous["through"])["status"], "complete")
        stale = conversation_capture.capture(VAULT, "codex", sid, str(old), "forks")
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["transcript_path"], str(new.resolve()))
        new.write_bytes(head + b"".join((json.dumps(r) + "\n").encode() for r in turn(sid, "retry")))
        completed = conversation_capture.capture(VAULT, "codex", sid, None, "forks")
        self.assertTrue(completed["ok"], completed)
        self.assertEqual(completed["pending_refs"], [raw.native_ref("codex", sid, "retry")])

    def test_consecutive_reverts_keep_reviews_but_invalidate_a_pending_batch(self):
        sid = self.parent
        _, second, _, new = self.revert(sid, reviewed=True)
        third = conversation_capture.capture(VAULT, "codex", sid, str(new), "forks")
        conversation_review.acknowledge(VAULT, "codex", sid, third["through"], "no_value", "reviewed replacement")
        with new.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(sid, "t3")))
        stale = conversation_capture.capture(VAULT, "codex", sid, str(new), "forks")
        next_page = self.page(sid, sid + "-c", turn(sid, "t2c") + turn(sid, "t3c"),
                              base=(sid + "-b", len(new.read_bytes().splitlines(keepends=True)[0])))
        again = conversation_capture.capture(VAULT, "codex", sid, str(next_page), "forks")
        self.assertEqual((again["reverted"], again["reverted_reviewed"], again["appended"]), (2, 2, 2))
        for completed in (second, third):
            self.assertEqual(conversation_review.review_status(VAULT, "codex", sid, completed["through"])["status"], "complete")
        with self.assertRaisesRegex(ValueError, "not an unreviewed snapshot"):
            conversation_review.acknowledge(VAULT, "codex", sid, stale["through"], "no_value", "too late")
        job = it.prompt(VAULT, "codex", sid, max_rounds=1, include_organization=False)
        self.assertEqual(job["pending_refs"], [raw.native_ref("codex", sid, "t2c")])
        st = conversation_review.acknowledge(VAULT, "codex", sid, job["through"], "no_value", "bounded")
        self.assertEqual(st["pending_refs"], [raw.native_ref("codex", sid, "t3c")])

    def test_a_missing_turn_that_was_not_reverted_is_still_refused(self):
        _, _, old, _ = self.revert(self.parent)
        # The old page itself loses t2: no later page declares a bound, so nothing reverted it.
        old.write_text("".join(json.dumps(r) + "\n" for r in [event("session_meta", id=self.parent)]
                               + turn(self.parent, "t1")), encoding="utf-8")
        found = conversation_capture.capture(VAULT, "codex", self.parent, str(old), "forks")
        self.assertIn("identity prefix changed", found["capture_error"])

    def test_response_growth_drops_the_reverted_turn_and_keeps_its_stop(self):
        from osk import response_growth
        _, _, old, new = self.revert(self.parent)
        self.assertEqual(response_growth.observe(VAULT, response_growth.profile(VAULT, str(old), "codex", self.parent))["count"], 0)
        source = response_growth.profile(VAULT, str(new), "codex", self.parent)
        self.assertEqual(response_growth.observe(VAULT, source)["count"], 1)
        self.assertEqual((source["finals"], source["reverted"]), (["t1", "t2b"], ["t2"]))
        saved = json.loads(conversation_state.state_path(VAULT, "codex", self.parent).read_text(encoding="utf-8"))["response_growth"]
        self.assertEqual(saved["seen"], ["t1", "t2b"])

    def test_a_legacy_cursor_whose_every_seen_turn_was_reverted_keeps_its_baseline(self):
        from osk import response_growth
        _, _, _, new = self.revert(self.parent)
        # An older engine saw only its current page: its cursor starts at t2, after t1.
        path = conversation_state.state_path(VAULT, "codex", self.parent)
        state = json.loads(path.read_text(encoding="utf-8"))
        state["response_growth"] = {"counter": "finals", "seen": ["t2"], "count": 3, "attempted_count": 0}
        path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        # Only t2b is new; t1 came before the cursor and is no new Stop.
        self.assertEqual(response_growth.observe(VAULT, response_growth.profile(VAULT, str(new), "codex", self.parent))["count"], 4)

    def test_a_fork_parents_later_turns_are_not_reverted(self):
        parent = self.page(self.parent, self.parent, turn(self.parent, "p1"))
        bound = parent.stat().st_size
        with parent.open("a", encoding="utf-8") as f:   # the parent goes on past the fork
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.parent, "p2")))
        child = self.page(self.child, self.child + "-a", turn(self.child, "c1"),
                          base=(self.parent, bound), fork=self.parent)
        own = child.stat().st_size
        with child.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in turn(self.child, "c2")))
        self.assertEqual(transcripts.read(str(child), "codex", self.child)["reverted"], [])
        # The child's own revert counts; the parent's later turn still does not.
        new = self.page(self.child, self.child + "-b", turn(self.child, "c2b"),
                        base=(self.child + "-a", own), fork=self.parent)
        self.assertEqual(transcripts.read(str(new), "codex", self.child)["reverted"], ["c2"])
        # Stop must reach capture on a fork too. Neither the parent's completed
        # turns nor a later change in the parent belongs to the child's clock.
        from osk import response_growth
        first = response_growth.profile(VAULT, str(child), "codex", self.child)
        self.assertEqual(first["finals"], ["c1", "c2"])
        self.assertEqual(response_growth.observe(VAULT, first)["count"], 0)
        second = response_growth.profile(VAULT, str(new), "codex", self.child)
        self.assertEqual(second["finals"], ["c1", "c2b"])
        self.assertEqual(response_growth.observe(VAULT, second)["count"], 1)


if __name__ == "__main__":
    unittest.main()
