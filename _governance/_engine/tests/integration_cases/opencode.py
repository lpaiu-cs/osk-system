"""대화 포착과 검토의 수트의 한 갈래: 앱의 데이터베이스 하나에 모든 대화가 있는 하네스(OpenCode).

`tests/test_integration.py`의 `IntegrationTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다.
저장소는 합성한 것이다(`opencode_fixture`)."""
import os
import tempfile
import time
from pathlib import Path
from unittest import mock

from integration_cases.support import TMP, VAULT
from opencode_fixture import Store
from osk import (conversation_capture, conversation_cite, conversation_review, conversation_state,  # noqa: E402
                 growth_daily, integration as it, raw)  # noqa: E402


class OpenCodeCases:
    def opencode(self, *, age=0.0):
        """이 시험만의 데이터 폴더에 든 저장소와 대화 하나. 마지막 메시지는 `age`초 전부터 쓰인다."""
        data = Path(tempfile.mkdtemp(dir=TMP.name))
        patch = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)})
        patch.start()
        self.addCleanup(patch.stop)
        store = Store(data / "opencode" / "opencode.db", int((time.time() - age) * 1000))
        return store, store.session("ses_" + self.sid.removeprefix("test_"))

    def tracked(self, sid):
        """포착하고 (더한 턴, 되돌린 턴, 검토를 기다리는 턴 ID)를 돌려준다. 경로는 대화 ID로 찾는다."""
        found = conversation_capture.capture(VAULT, "opencode", sid, None, self.sid, "00_Scope/W1")
        self.assertTrue(found["ok"], found)
        return found["appended"], found["reverted"], [ref.rsplit(":", 1)[1] for ref in found["pending_refs"]]

    def test_opencode_follows_resent_interrupted_and_reverted_turns(self):
        s, sid = self.opencode()
        one = s.turn(sid, "question 1")
        two = s.user(sid, "question 2")
        s.reply(sid, "on it", "tool-calls", tool="read")
        self.assertEqual(self.tracked(sid), (1, 0, [one]))
        state = conversation_capture.status(VAULT, "opencode", sid)
        self.assertTrue(state["capture_pending"])
        # The user stopped it, took it back and asked again: only the new turn waits for review.
        s.idle(sid, "interrupted")
        self.assertEqual(self.tracked(sid), (1, 0, [one, two]))
        self.assertEqual(conversation_capture.status(VAULT, "opencode", sid)["aborted_rounds"], 1)
        s.revert(sid, two)
        again = s.turn(sid, "question 2, better")
        self.assertEqual(self.tracked(sid), (1, 1, [one, again]))
        self.assertEqual(self.tracked(sid), (0, 0, [one, again]))
        # A reviewed turn taken back keeps its review, and the next review is told of it.
        job = lambda: it.prompt(VAULT, "opencode", sid, include_organization=False)
        conversation_review.acknowledge(VAULT, "opencode", sid, job()["through"], "no_value", "fixture turns only")
        s.revert(sid, again)
        last = s.turn(sid, "question 3")
        self.assertEqual(self.tracked(sid), (1, 1, [last]))
        after = job()
        self.assertEqual((after["reviewed_rounds"], after["reverted_reviewed"]), (1, 1))
        self.assertIn("rewind_context", after)

    def test_an_opencode_turn_cut_back_to_words_sent_while_it_ran_goes_on(self):
        for reviewed in (False, True):
            with self.subTest(reviewed=reviewed):
                s, sid = self.opencode()
                sid = s.session(sid + f"_{reviewed}")
                turn = s.user(sid, "do it")
                s.reply(sid, "", "tool-calls", tool="read")
                between = s.user(sid, "and this")
                s.reply(sid, "both done")
                s.idle(sid)
                self.assertEqual(self.tracked(sid), (1, 0, [turn]))
                if reviewed:
                    job = it.prompt(VAULT, "opencode", sid, include_organization=False)
                    conversation_review.acknowledge(VAULT, "opencode", sid, job["through"], "no_value", "fixture turn")
                # The user goes back to the second message only: the first one and its tools stay.
                s.revert(sid, between)
                self.tracked(sid)
                s.user(sid, "and that instead")
                self.tracked(sid)
                s.reply(sid, "done another way")
                s.idle(sid)
                # The same turn ended differently, so it waits for a review either way.
                self.assertEqual(self.tracked(sid)[2], [turn])
                self.assertEqual(self.tracked(sid), (0, 0, [turn]))

    def test_opencode_turns_are_cited_and_dated_from_the_store(self):
        s, sid = self.opencode()
        turns = [s.turn(sid, f"question {n}", f"answer {n}") for n in range(1, 4)]
        self.tracked(sid)
        cite = lambda **which: conversation_cite.cite(VAULT, f"opencode/{sid}", session=self.sid, **which)
        first = cite(turn=turns[1])
        self.assertEqual((first["turn"], first["reused"], first["user_by"]), (turns[1], False, "engine"))
        self.assertEqual(cite(quote="question 2")["round_ref"], first["round_ref"])
        self.assertTrue(cite(turn=turns[1])["reused"])
        self.assertNotEqual(cite(turn="-1")["round_ref"], first["round_ref"])
        times = conversation_capture.turn_epochs("opencode", sid, str(s.path), set(turns))
        self.assertEqual(sorted(times), sorted(turns))
        self.assertEqual(first["turn_date"], conversation_capture.epoch_to_kst_date(times[turns[1]]))
        cursor = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, "opencode", sid), "opencode", sid)
        self.assertEqual(conversation_capture.turn_at(cursor, str(s.path)), times[turns[0]])
        ref = raw.native_ref("opencode", sid, turns[2])
        self.assertEqual(conversation_capture.turn_at(cursor, str(s.path), [ref]), times[turns[2]])
        [read] = conversation_cite.read_turns(VAULT, [ref])["turns"]
        self.assertIn("answer 3", str(read))
        # A question still being answered can be cited too, and keeps its ID when it ends.
        asked = s.user(sid, "question 4")
        self.assertEqual(cite(quote="question 4")["turn"], asked)

    def test_opencode_asks_for_a_review_on_the_ninth_message(self):
        s, sid = self.opencode()
        due = []
        for n in range(1, 10):
            s.turn(sid, f"question {n}")
            due.append(conversation_capture.tick(VAULT, "opencode", sid)["due"])
        self.assertEqual(due, [False] * 8 + [True])
        self.tracked(sid)
        job = it.prompt(VAULT, "opencode", sid, include_organization=False)
        self.assertEqual(len(job["pending_refs"]), 9)
        self.assertIn(f"opencode/{sid}", job["text"])

    def test_a_deleted_opencode_conversation_is_a_missing_source_though_the_store_stays(self):
        s, sid = self.opencode()
        s.turn(sid, "question 1")
        other = s.session(sid + "_other")
        s.turn(other, "elsewhere")
        self.tracked(sid)
        self.tracked(other)
        saved = conversation_capture.status(VAULT, "opencode", sid)["transcript_path"]
        self.assertEqual(Path(saved), s.path.resolve())
        s.delete(sid)
        self.assertIsNone(conversation_capture.locate_transcript(VAULT, "opencode", sid, saved))
        failed = conversation_capture.capture(VAULT, "opencode", sid, None, self.sid, "00_Scope/W1")
        self.assertEqual(failed["capture_recovery"]["phase"], "source", failed)
        with self.assertRaisesRegex(Exception, "original transcript unavailable"):
            conversation_cite.cite(VAULT, f"opencode/{sid}", turn="-1")
        self.assertEqual(self.tracked(other), (0, 0, conversation_capture.status(VAULT, "opencode", other)
                                               ["pending_refs"][0].rsplit(":", 1)[1:]))
        # After a week without it the conversation closes instead of failing every day.
        it._known_pending(VAULT, None)
        with mock.patch.object(conversation_capture.time, "time", return_value=time.time() + 8 * 86400):
            it._known_pending(VAULT, None)
        self.assertTrue(conversation_capture.status(VAULT, "opencode", sid)["source_lost"])

    def test_an_opencode_store_this_engine_does_not_know_is_read_again_by_a_later_engine(self):
        s, sid = self.opencode()
        s.turn(sid, "question 1")
        self.tracked(sid)
        with s.db() as db:
            db.execute("ALTER TABLE session_v2 RENAME COLUMN fork_session_id TO forked_from")
        failed = conversation_capture.capture(VAULT, "opencode", sid, None, self.sid, "00_Scope/W1")
        self.assertIn("no such column", failed["capture_error"])
        self.assertEqual((failed["capture_recovery"]["state"], failed["capture_recovery"]["phase"]), ("refused", "read"))
        self.assertEqual(failed["captured_rounds"], 1)
        # A later engine reads the unchanged store without anyone asking for it.
        with s.db() as db:
            db.execute("ALTER TABLE session_v2 RENAME COLUMN forked_from TO fork_session_id")
        s.turn(sid, "question 2")
        with mock.patch.object(conversation_capture.epoch, "loaded", return_value="a later engine"):
            state = conversation_capture.status(VAULT, "opencode", sid)
            self.assertEqual(state["capture_recovery"]["state"], "retryable")
            it.capture_known(VAULT)
        state = conversation_capture.status(VAULT, "opencode", sid)
        self.assertEqual((state["captured_rounds"], state["capture_error"]), (2, None))

    def test_a_busy_opencode_store_does_not_keep_its_quiet_conversations_awake(self):
        s, sid = self.opencode(age=8 * 86400)
        s.turn(sid, "question 1")
        s.clock = int(time.time() * 1000)
        busy = s.session(sid + "_busy")
        s.turn(busy, "just now")
        states = {}
        for each in (sid, busy):
            self.tracked(each)
            path = conversation_state.state_path(VAULT, "opencode", each)
            states[each] = conversation_state.load_state(VAULT, path, "opencode", each)
        self.assertLess(time.time() - s.path.stat().st_mtime, 3600)
        self.assertEqual(conversation_capture.ended_source(VAULT, states[sid]), str(s.path.resolve()))
        self.assertIsNone(conversation_capture.ended_source(VAULT, states[busy]))
        from osk import usage_health
        with mock.patch.object(conversation_state, "inventory", return_value=list(states.values())):
            apps = usage_health._growth(VAULT, time.time())["apps"]
        self.assertEqual((apps["opencode"]["conversations"], apps["opencode"]["idle_week"]), (2, 1), apps)
        with mock.patch.object(growth_daily.growth_status, "conversation_states", return_value=list(states.values())):
            inflow = growth_daily._measure(VAULT, time.time() - 7 * 86400)["inflow"]
        self.assertEqual((inflow["new_rounds"], inflow["old_rounds"]), (1, 1))
