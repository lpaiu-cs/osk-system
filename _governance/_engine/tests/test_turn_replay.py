"""추적하던 턴과 전사의 대조(`osk.turn_replay`) — 하네스도 파일도 없이 턴 자료만으로 본다.

`numbered`는 ID를 다시 쓰고 끝난 턴이 이어질 수 있는 형식, `fixed`는 턴마다 제 ID와 끝이 있는 형식이다. 어느 하네스가
어느 쪽인지는 어댑터가 말하고, 그 하네스의 전사로 보는 것은 통합 수트다.

    python tests/test_turn_replay.py
"""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from osk.turn_replay import Reading, Turn, reconcile  # noqa: E402


def turn(name, text="", n=None, **more):
    return Turn(name, "ref:" + name, "completed", (text or name,), occurrence=n, **more)


def numbered(*turns, **more):
    return Reading(turns, resumes=True, **more)


def fixed(*turns, **more):
    return Reading(turns, **more)


class TurnReplayTests(unittest.TestCase):
    def replay(self, tracked, reviewed, reading, **more):
        """`reconcile`, checking that it leaves what it was given alone."""
        before = copy.deepcopy(tracked)
        found = reconcile(tracked, reviewed, reading, **more)
        self.assertEqual(tracked, before)
        return found

    def assertFound(self, found, names, **told):
        """The tracked turns are `names`, in order (`-name` was taken back after its review), and nothing
        beyond `told` happened."""
        self.assertEqual([("-" if r.get("reverted_reviewed") else "") + r["id"] for r in found.rounds], names)
        for key, quiet in (("appended", 0), ("changed", []), ("gone", []), ("retired", set()), ("replaced", set()),
                           ("resurfaced", False)):
            self.assertEqual(getattr(found, key), told.get(key, quiet), key)
        self.assertEqual([r["id"] for r in found.resumed], told.get("resumed", []))

    def test_the_same_turns_change_nothing_and_new_ones_follow(self):
        for form, n in ((numbered, 1), (fixed, None)):
            a, b, c = turn("a", n=n), turn("b", n=n), turn("c", n=n)
            tracked = [a.entry(), b.entry()]
            found = self.replay(tracked, 1, form(a, b))
            self.assertFound(found, ["a", "b"])
            self.assertEqual(found.rounds, tracked)
            self.assertFound(self.replay(tracked, 1, form(a, b, c)), ["a", "b", "c"], appended=1)
        self.assertEqual(turn("a", cut="row").entry()["cut"], "row")

    def test_a_turn_that_goes_on_is_reviewed_again_only_where_turns_can(self):
        for reviewed, told in ((0, {"changed": [0]}), (1, {"resumed": ["a"]})):
            now = numbered(turn("a", "said more", 1), reverted=["a"])      # its ID was used before, not again now
            found = self.replay([turn("a", "said", 1).entry()], reviewed, now)
            self.assertFound(found, ["a"], **told)
            self.assertEqual(found.rounds[0]["hash"], "said more")
        # Where a turn has an end, a reviewed one that reads differently is the reader's change, not the turn's.
        tracked = [turn("a", "said").entry()]
        self.assertEqual(self.replay(tracked, 1, fixed(turn("a", "read anew"))).rounds, tracked)
        self.assertFound(self.replay(tracked, 0, fixed(turn("a", "read anew"))), ["a"], changed=[0])

    def test_a_finished_turn_that_runs_again_keeps_its_place(self):
        a, b = turn("a", n=1), turn("b", n=1)
        for reviewed in (0, 2):
            self.assertFound(self.replay([a.entry(), b.entry()], reviewed, numbered(a, open="b")), ["a", "b"])
        with self.assertRaisesRegex(ValueError, "prefix changed"):
            self.replay([a.entry(), b.entry()], 0, fixed(a, open="b"))

    def test_an_input_sent_again_is_another_turn_even_with_the_same_answer(self):
        tracked, again = [turn("a", "same", 1).entry()], numbered(turn("a", "same", 2), reverted=["a"])
        self.assertFound(self.replay(tracked, 0, again), ["a"], changed=[0])
        found = self.replay(tracked, 1, again)
        self.assertFound(found, ["a"])                 # its review stands, and the new input is on record
        self.assertEqual(found.rounds[0]["occurrence"], 2)
        # A review already reopened was for the old input.
        self.assertFound(self.replay(tracked, 1, again, waiting={"ref:a"}), ["a"], resumed=["a"], replaced={"ref:a"})
        other = numbered(turn("a", "other", 2), reverted=["a"])
        self.assertFound(self.replay(tracked, 1, other), ["a"], resumed=["a"], replaced={"ref:a"})

    def test_a_turn_taken_back_leaves_unless_it_was_reviewed(self):
        a, b, c = turn("a", n=1), turn("b", n=1), turn("c", n=1)
        tracked = [a.entry(), b.entry(), c.entry()]
        self.assertFound(self.replay(tracked, 1, numbered(a, reverted=["b", "c"])), ["a"], appended=0, gone=[1, 2])
        found = self.replay(tracked, 2, numbered(a, turn("d", n=1), reverted=["b", "c"]))
        self.assertFound(found, ["a", "-b", "d"], appended=1, gone=[1, 2], retired={"ref:b"})
        # Positions count the turn that left: `d` is third in the list now.
        later = numbered(a, turn("d", "more", 1), reverted=["b", "c"])
        self.assertFound(self.replay(found.rounds, 2, later), ["a", "-b", "d"], changed=[2])

    def test_a_form_that_erases_taken_back_turns_needs_no_name_for_them(self):
        a, b, c, d = map(turn, "abcd")
        tracked = [a.entry(), b.entry(), c.entry()]
        self.assertFound(self.replay(tracked, 2, fixed(a, d, vanishes=True)), ["a", "-b", "d"], appended=1,
                         gone=[1, 2], retired={"ref:b"})
        # Only an absent turn was taken back. One that is there out of its place is a mismatch.
        with self.assertRaises(ValueError):
            self.replay(tracked, 2, fixed(b, a, c, vanishes=True))
        with self.assertRaises(ValueError):
            self.replay(tracked, 2, fixed(a, d))

    def test_an_id_used_again_after_an_earlier_input_is_a_new_turn(self):
        a, b = turn("a", n=1), turn("b", n=1)
        now = numbered(a, turn("between", n=1), turn("b", n=2), reverted=["b"])
        self.assertFound(self.replay([a.entry(), b.entry()], 2, now), ["a", "-b", "between", "b"],
                         appended=2, gone=[1], retired={"ref:b"})

    def test_a_turn_without_a_number_is_trusted_only_where_its_id_was_used_once(self):
        old = {k: v for k, v in turn("a", "same", 1).entry().items() if k != "occurrence"}
        once, reused = numbered(turn("a", "same", 1)), numbered(turn("a", "same", 2), reverted=["a"])
        for reviewed in (0, 1):
            self.assertEqual(self.replay([old], reviewed, once).rounds, [old])
        self.assertFound(self.replay([old], 0, reused), ["a"], changed=[0])
        self.assertEqual(self.replay([old], 1, reused).rounds, [old])      # reviewed: it keeps its key
        self.assertTrue(once.holds(old))
        self.assertFalse(reused.holds(old))
        # A form that never uses an ID twice has no numbers, and none is missed.
        self.assertFound(self.replay([turn("a").entry()], 0, fixed(turn("a"), reverted=["a"])), ["a"])

    def test_a_loss_the_source_does_not_explain_is_refused(self):
        a, b = turn("a"), turn("b")
        tracked = [a.entry(), b.entry()]
        for reading in (fixed(b), fixed(b, a), fixed(a, turn("x"), b), fixed(a, a, b), numbered(a, open="x")):
            with self.assertRaisesRegex(ValueError, "prefix changed"):
                self.replay(tracked, 1, reading)
        gone = self.replay(tracked, 2, fixed(a, reverted=["b"])).rounds
        with self.assertRaisesRegex(ValueError, "reverted turn returned"):
            self.replay(gone, 2, fixed(a, b))

    def test_a_turn_an_earlier_reader_missed_joins_after_the_order_already_set(self):
        a, b, c = turn("a"), turn("b"), turn("c")
        tracked = [a.entry(), c.entry()]
        self.assertFound(self.replay(tracked, 2, fixed(a, b, c, recovers=True)), ["a", "c", "b"], appended=1)
        with self.assertRaisesRegex(ValueError, "prefix changed"):
            self.replay(tracked, 2, fixed(a, b, c))

    def test_turns_left_behind_by_a_copy_stay_out_until_the_original_goes_on(self):
        a, b, c = turn("a"), turn("b"), turn("c")
        tracked = [a.entry()]
        self.assertFound(self.replay(tracked, 1, fixed(a, b), abandoned=["b"]), ["a"])
        self.assertFound(self.replay(tracked, 1, fixed(a, b, c), abandoned=["b"]), ["a", "b", "c"],
                         appended=2, resurfaced=True)

    def test_a_stored_record_is_not_judged_by_the_transcript(self):
        record = {"id": "a", "ref": "record#1", "completion": "completed", "hash": "of the record"}
        for reviewed in (0, 1):
            self.assertEqual(self.replay([record], reviewed, fixed(turn("a"))).rounds, [record])

    def test_a_round_id_is_compared_by_the_part_that_stays(self):
        start = lambda rid: rid.split(":")[0]
        old = {**turn("a:3", "said").entry(), "ref": "ref:a"}
        now = Turn("a", "ref:a", "completed", ("said more",))
        found = self.replay([old], 0, Reading([now], identity=start))
        self.assertEqual((found.changed, found.rounds[0]["id"]), ([0], "a"))
        self.assertFalse(Reading([now], identity=start).holds(old))

    def test_a_review_closes_only_the_input_and_words_it_was_issued_for(self):
        entry = turn("a", "said", 1).entry()
        self.assertTrue(numbered(turn("a", "said", 1), turn("b", n=1)).holds(entry))
        for reading in (numbered(turn("a", "said", 2)), numbered(turn("a", "said more", 1)), numbered(open="a")):
            self.assertFalse(reading.holds(entry))
        # A copy may carry the turn's rows in another order.
        self.assertTrue(fixed(Turn("a", "ref:a", "completed", ("copied", "said"))).holds(turn("a", "said").entry()))


if __name__ == "__main__":
    unittest.main()
