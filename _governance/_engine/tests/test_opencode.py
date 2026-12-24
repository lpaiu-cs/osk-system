"""OpenCode의 저장소 읽기(`osk.opencode_store`)와 플러그인(`scripts/hooks/opencode_plugin.js`).

저장소는 합성 데이터베이스(`opencode_fixture`)다. 플러그인은 OpenCode 대신 Node가 불러 가짜 `ctx`로 돌린다 — Node가
없으면 생략한다. 포착·인용·검토는 통합 수트, 훅과 `doctor`는 `test_harness.py`, 설치는 `test_setup.py`가 본다.

    python tests/test_opencode.py
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ENGINE), str(ENGINE / "tests")]
from opencode_fixture import Store  # noqa: E402
from osk import opencode_store as S, transcripts  # noqa: E402

SID = "ses_a"


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "a folder" / "opencode.db")
        self.store.session(SID)

    def ended(self, sid=SID):
        """(사용자의 말, 끝난 꼴)의 목록과 진행 중인 턴의 말."""
        ended, tail = S.turns(self.store.path, sid)
        words = lambda t: [text for text, _ in t.words]
        return [(words(t), t.completion) for t in ended], tail and words(tail)

    def test_a_run_ends_with_its_outcome(self):
        s = self.store
        s.turn(SID, "one")
        s.turn(SID, "two", "half an", "interrupted")
        s.turn(SID, "three", "", "failed")
        s.user(SID, "four")
        s.reply(SID, "thinking about it", "tool-calls", tool="read")
        self.assertEqual(self.ended(), ([(["one"], "completed"), (["two"], "aborted"), (["three"], "failed")], ["four"]))

    def test_words_sent_between_tools_join_the_turn_and_words_after_its_answer_open_one(self):
        s = self.store
        first = s.user(SID, "do it")
        s.reply(SID, "", "tool-calls", tool="read")
        s.user(SID, "and this")                       # 도구를 쓰는 사이 — 다음 답변이 함께 답한다
        s.reply(SID, "both done")
        later = s.user(SID, "one more")               # 답변은 끝났고 실행은 아직이다
        s.reply(SID, "that too")
        s.idle(SID)
        self.assertEqual(self.ended(), ([(["do it", "and this"], "completed"), (["one more"], "completed")], None))
        self.assertEqual([t.id for t in S.turns(s.path, SID)[0]], [first, later])

    def test_a_run_that_stopped_without_a_record_is_interrupted_by_the_next_words(self):
        s = self.store
        s.user(SID, "one")
        s.reply(SID, "cut off here", None)            # 앱이 꺼졌다 — finish도 idle도 없다
        s.turn(SID, "two")
        self.assertEqual(self.ended()[0], [(["one"], "interrupted"), (["two"], "completed")])
        self.assertEqual(S.turns(s.path, SID)[0][0].terminal["type"], "superseded")

    def test_work_a_notice_started_is_a_turn_without_words(self):
        s = self.store
        s.turn(SID, "one")
        s.add(SID, "synthetic", text="background job finished")
        s.reply(SID, "noted")
        s.idle(SID)
        s.add(SID, "synthetic", text="nobody answered this")
        s.turn(SID, "two")
        self.assertEqual(self.ended()[0], [(["one"], "completed"), ([], "completed"), (["two"], "completed")])
        rounds = transcripts.read(str(s.path), "opencode", SID)["rounds"]
        self.assertEqual([(r["user"], r.get("automatic_input")) for r in rounds],
                         [("one", None), ("", True), ("two", None)])

    def test_a_fork_holds_only_its_own_turns(self):
        s = self.store
        s.turn(SID, "one")
        child = s.fork(SID, "ses_b")
        self.assertEqual(self.ended(child), ([], None))
        s.turn(child, "own")
        grandchild = s.fork(child, "ses_c")
        s.turn(grandchild, "own again")
        self.assertEqual(self.ended(child)[0], [(["own"], "completed")])
        self.assertEqual(self.ended(grandchild)[0], [(["own again"], "completed")])
        self.assertEqual(self.ended()[0], [(["one"], "completed")])

    def test_messages_moved_from_opencode_1_carry_their_parts_and_no_end(self):
        s = self.store
        s.user(SID, "one")
        s.add(SID, "assistant", content=[{"type": "text", "text": "old answer"}], finish="stop")
        s.user(SID, "two")
        s.add(SID, "assistant", content=[{"type": "text", "text": "last"}], finish="stop")
        ended, tail = S.turns(s.path, SID)
        self.assertEqual([(t.said, t.completion) for t in ended], [(["old answer"], "completed")])
        self.assertEqual(tail.said, ["last"])

    def test_reading_keeps_the_dialogue_and_refers_to_the_rest(self):
        s = self.store
        s.user(SID, "look at this", files=[{"uri": "file:///secret/plan.png"}])
        s.reply(SID, "Reading it.", "tool-calls", tool="read")
        s.reply(SID, "It is 42.")
        s.idle(SID)
        got = transcripts.read(str(s.path), "opencode", SID, date_start=True)
        [r] = got["rounds"]
        self.assertIn("look at this", r["user"])
        self.assertIn('"attachment_ref"', r["user"])
        self.assertTrue(r["agent"].startswith("Reading it.\n\nIt is 42.\n\n"), r["agent"])
        self.assertIn('"tool_evidence_ref"', r["agent"])
        self.assertIn('"read"', r["agent"])
        for hidden in ("plan.png", "FILE BODY", "internal thought"):
            self.assertNotIn(hidden, r["user"] + r["agent"])
        self.assertEqual(got["coverage"]["mode"], "tool-output-reference")
        self.assertEqual((got["pending_tail"], got["tail"]), (False, None))
        times = S.message_times(s.path, SID)
        self.assertEqual(got["start_times"], [times[r["id"]]])
        self.assertEqual(got["last_turn_at"], max(times.values()))

    def test_only_this_conversation_changes_its_fingerprint_and_its_time(self):
        s = self.store
        mid = s.turn(SID, "one")
        s.turn(SID, "two")
        s.session("ses_b")
        before, at = S.fingerprint(s.path, SID), S.changed_at(s.path, SID)
        s.turn("ses_b", "elsewhere")
        self.assertEqual((S.fingerprint(s.path, SID), S.changed_at(s.path, SID)), (before, at))
        self.assertEqual(transcripts.native_fingerprint(str(s.path), "opencode", SID), before)
        self.assertLess(at, s.path.stat().st_mtime)
        s.revert(SID, mid)
        self.assertNotEqual(S.fingerprint(s.path, SID), before)
        self.assertEqual(S.changed_at(s.path, "ses_b"), max(S.message_times(s.path, "ses_b").values()))
        self.assertEqual(S.changed_at(s.path, s.session("ses_empty")), s.clock / 1000)

    def test_each_failure_says_what_it_is(self):
        """없음, 다시 하면 되는 것, 모르는 형식은 다른 오류다. 읽지 못한 것을 "없음"이라고 하지 않는다."""
        s = self.store
        self.assertIsNone(S.session(s.path, "ses_none"))
        for read in (S.turns, S.changed_at):
            with self.assertRaises(FileNotFoundError):
                read(s.path, "ses_none")
        with self.assertRaises(FileNotFoundError):
            S.holds(s.path.with_name("absent.db"), SID)
        self.assertFalse(s.path.with_name("absent.db").exists())
        s.add(SID, "user")                                      # 글이 없는 사용자 메시지
        with self.assertRaisesRegex(ValueError, "unsupported opencode transcript structure"):
            transcripts.read(str(s.path), "opencode", SID)
        with s.db() as db:
            db.execute("ALTER TABLE session_v2 RENAME COLUMN parent_id TO parent")
        with self.assertRaisesRegex(ValueError, "no such column"):
            S.holds(s.path, SID)
        text = s.path.with_name("text.db")
        text.write_text("not a database " * 100, encoding="utf-8")
        with self.assertRaises(ValueError):
            S.holds(text, SID)

    def test_a_locked_store_is_read_later_not_called_unknown(self):
        rollback = self.store.path.with_name("rollback.db")     # WAL이 아니면 쓰는 쪽이 읽는 쪽을 막는다
        with self.store.db() as db:
            db.execute("VACUUM INTO ?", (str(rollback),))
        writer = sqlite3.connect(rollback, isolation_level=None)
        self.addCleanup(writer.close)
        writer.execute("BEGIN EXCLUSIVE")
        connect = sqlite3.connect
        with unittest.mock.patch.object(S.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0})):
            with self.assertRaises(OSError) as caught:
                S.holds(rollback, SID)
        self.assertNotIsInstance(caught.exception, FileNotFoundError)

    def test_the_app_can_write_while_a_read_is_open(self):
        s = self.store
        s.turn(SID, "one")
        with S._open(s.path) as db:
            db.execute("BEGIN")
            db.execute("SELECT count(*) FROM session_message").fetchone()
            s.turn(SID, "two")
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM session_v2")
        self.assertEqual(len(self.ended()[0]), 2)


# 가짜 OpenCode: 플러그인이 등록한 훅을 정해진 순서로 부르고, 일어난 일을 JSON으로 낸다.
DRIVER = r"""
import { pathToFileURL } from "node:url"
const [script, folder, disabled] = process.argv.slice(2)
const { plugin } = await import(pathToFileURL(script).href)
const hooks = {}, waiting = [], queue = []
let ended = false
const ctx = {
  location: { directory: folder },
  mcp: { async transform(edit) {
    const table = { "osk-system": disabled ? { disabled: true, command: ["users"] } : { command: ["users"] } }
    edit({ get: (name) => table[name], set: (name, server) => (table[name] = server) })
    ctx.server = table["osk-system"]
  } },
  session: { async hook(name, run) { hooks[name] = run } },
  event: { async *subscribe({ types }) {
    while (!ended) {
      if (queue.length) { const e = queue.shift(); if (types.includes(e.type)) yield e }
      else await new Promise((r) => setTimeout(r, 5))
    }
  } },
}
const cleanup = await plugin(folder).setup(ctx)
const said = []
let took = 0
const say = async (sessionID, messageID, text) => {
  const event = { sessionID, messageID, prompt: { text }, metadata: { theirs: 1 } }
  const began = Date.now()
  await hooks.prompt?.(event)
  took = Math.max(took, Date.now() - began)
  said.push({ text: event.prompt.text, metadata: event.metadata })
}
const emit = async (type, sessionID, id) => { queue.push({ type, id, data: { sessionID } }); await new Promise((r) => setTimeout(r, 60)) }
await say("s1", "m1", "one")
await emit("session.execution.succeeded", "s1", "e1")
await emit("session.execution.succeeded", "other", "e2")
await say("s1", "m2", "two")
await emit("session.compaction.ended", "s1", "e3")
await say("s1", "m3", "three")
const messages = said.map((s) => ({ content: [{ type: "text", text: s.text }], metadata: s.metadata }))
messages.push({ content: [{ type: "text", text: "plain" }] })
await hooks.context?.({ messages })
await new Promise((r) => setTimeout(r, 700))
ended = true
cleanup?.()
console.log(JSON.stringify({ said, took, messages, server: ctx.server, hooks: Object.keys(hooks) }))
"""
# 훅 노릇을 하는 스크립트: 받은 입력을 적고, 시작과 입력에는 문맥으로 답한다.
HOOK = r"""
import json, os, sys, time
given = json.load(sys.stdin)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(given) + "\n")
event = given["hook_event_name"]
if event == "Stop":
    time.sleep(0.1)
else:
    print(json.dumps({"hookSpecificOutput": {"additionalContext": f"{event}:{given.get('source') or given.get('prompt')}"}}))
"""


@unittest.skipUnless(shutil.which("node"), "Node is not installed")
class PluginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "plug in"
        self.folder.mkdir()
        (self.folder / "hook.py").write_text(HOOK, encoding="utf-8")
        (self.folder / "driver.mjs").write_text(DRIVER, encoding="utf-8")
        self.write("mcp.json", {"servers": {"osk-system": {"command": ["ours"]}}})
        self.register(f'"{sys.executable}" "{self.folder / "hook.py"}"')

    def write(self, name, value):
        (self.folder / name).write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def register(self, command, timeout=30):
        self.write("hooks.json", {"hooks": {event: [{"hooks": [{"type": "command", "command": command, "timeout": timeout}]}]
                                            for event in ("SessionStart", "UserPromptSubmit", "Stop")}})

    def drive(self, *args, **env):
        r = subprocess.run(["node", str(self.folder / "driver.mjs"),
                            str(ENGINE / "scripts" / "hooks" / "opencode_plugin.js"), str(self.folder), *args],
                           capture_output=True, text=True, encoding="utf-8", timeout=60, env={**os.environ, **env})
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.folder / "calls.jsonl"
        got = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.is_file() else []
        return json.loads(r.stdout), got

    def test_the_plugin_calls_the_hooks_and_adds_what_they_answer(self):
        out, calls = self.drive()
        self.assertEqual({(c["harness"], c["session_id"], c["cwd"]) for c in calls}, {("opencode", "s1", str(self.folder))})
        inputs = [c for c in calls if c["hook_event_name"] == "UserPromptSubmit"]
        self.assertEqual([(c["prompt"], c["turn_id"]) for c in inputs], [("one", "m1"), ("two", "m2"), ("three", "m3")])
        # 시작 기억은 첫 입력과 압축 뒤의 첫 입력에만 넣는다. 다른 위치의 대화가 끝난 것은 이 플러그인의 일이 아니다.
        self.assertEqual([c["source"] for c in calls if c["hook_event_name"] == "SessionStart"], ["startup", "compact"])
        self.assertEqual([c["stop_id"] for c in calls if c["hook_event_name"] == "Stop"], ["e1"])
        context = [s["metadata"]["osk-system"]["context"] for s in out["said"]]
        self.assertEqual(context, ["SessionStart:startup\n\nUserPromptSubmit:one", "UserPromptSubmit:two",
                                   "SessionStart:compact\n\nUserPromptSubmit:three"])
        # 저장되는 글은 사용자의 것 그대로다. 문맥은 요청에서만 그 뒤에 붙는다.
        self.assertEqual([s["text"] for s in out["said"]], ["one", "two", "three"])
        self.assertTrue(all(s["metadata"]["theirs"] == 1 for s in out["said"]))
        self.assertEqual([[p["text"] for p in m["content"]] for m in out["messages"]],
                         [["one", context[0]], ["two", context[1]], ["three", context[2]], ["plain"]])
        self.assertEqual(out["server"], {"command": ["ours"]})

    def test_a_server_the_user_turned_off_stays_off(self):
        self.assertEqual(self.drive("disabled")[0]["server"], {"disabled": True, "command": ["users"]})

    def test_a_broken_or_missing_hook_never_stops_the_prompt(self):
        cases = {"no such program": lambda: self.register("no-such-program-here"),
                 "not the form setup writes": lambda: self.write("hooks.json", {"hooks": {"UserPromptSubmit": [{}], "SessionStart": 3}}),
                 "not JSON": lambda: self.write("hooks.json", "{"),
                 "removed": (self.folder / "hooks.json").unlink}
        for name, prepare in cases.items():
            with self.subTest(name):
                self.register("x")
                prepare()
                out, _ = self.drive()
                self.assertEqual(out["said"], [{"text": t, "metadata": {"theirs": 1}} for t in ("one", "two", "three")])

    def test_a_hook_past_its_limit_is_left_behind(self):
        self.write("slow.py", "import time\ntime.sleep(5)\n")
        self.register(f'"{sys.executable}" "{self.folder / "slow.py"}"', timeout=0.3)
        out, _ = self.drive()
        self.assertEqual([s["metadata"] for s in out["said"]], [{"theirs": 1}] * 3)
        self.assertLess(out["took"], 3000)

    def test_a_review_worker_loads_nothing(self):
        out, calls = self.drive(OSK_GROWTH_WORKER="1")
        self.assertEqual((out["hooks"], calls), ([], []))


if __name__ == "__main__":
    unittest.main()
