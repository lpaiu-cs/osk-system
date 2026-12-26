"""대화 검토의 턴 집계와 주기 실측(`benchmarks/review_cadence.py`) — 전사에서 사건을 읽는 법, 커서와 맞추는 법,
주기를 재생하는 법. 끝의 `LIVE`는 지금 엔진이 시나리오마다 무엇을 세는지 임시 저장소에서 재현한다.

전사와 커서는 손으로 지었다. `LIVE`의 기대값은 `benchmarks/review-cadence.md`의 턴 산정 규칙이다 — 규칙을 바꾸는 PR이
함께 고친다(이슈 #534). 모델은 부르지 않는다: 검토 실행(`response_growth.run`)은 결과를 정해 둔 대역이다.

    python tests/test_review_cadence.py
"""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from integration_cases.support import ROOT, VAULT      # 엔진보다 먼저 — 임시 저장소로 격리한다
from osk import conversation_capture, conversation_review, conversation_state, response_growth, worker_preflight

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "benchmarks"))
import review_cadence as rc  # noqa: E402

UID = "00000000-0000-4000-8000-00000000000{}"
HOUR = 3600
BAD: list[str] = []


def check(name: str, got, want) -> None:
    if got != want:
        BAD.append(f"{name}: {got!r}, 기대 {want!r}")


def lines(rows: list[dict]):
    return enumerate((json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in rows), 1)


def kinds(record: rc.Record) -> list[tuple]:
    return [(e.kind, e.key) for e in record.events]


# ── Claude ────────────────────────────────────────────────────────────────────

def claude(typ, content, uid, **more):
    message = {"role": typ, "content": content, **more.pop("message", {})}
    return {"type": typ, "sessionId": "s", "uuid": uid, "timestamp": more.pop("at", "2026-12-01T00:00:00Z"),
            "version": "9.9.9", "message": message, **more}


def reply(uid, mid, text="답"):
    return claude("assistant", [{"type": "text", "text": text}], uid, message={"id": mid, "stop_reason": "end_turn"})


def tool(uid, name, tid):
    return claude("assistant", [{"type": "tool_use", "id": tid, "name": name, "input": {}}], uid,
                  message={"id": "m-" + uid, "stop_reason": "tool_use"})


def queued(uid, source, kind="human"):
    return {"type": "attachment", "sessionId": "s", "uuid": uid, "timestamp": "2026-12-01T00:00:00Z",
            "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "더", "source_uuid": source,
                           "origin": {"kind": kind}}}


CLAUDE = [
    claude("user", "첫 요청", "u1"),
    tool("a1", "AskUserQuestion", "t1"), tool("a1b", "AskUserQuestion", "t1"),      # 같은 호출이 두 행으로 남는다
    claude("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "고른 답"}], "r1"),
    tool("a2", "Agent", "t2"),
    claude("user", "하위 대화의 말", "side", isSidechain=True),
    queued("q1", "c1"), queued("q2", "c2"), queued("q3", "c3", kind="peer"),
    {"type": "queue-operation", "operation": "remove", "reason": "delivered", "commandUuid": "c2", "sessionId": "s"},
    claude("assistant", [{"type": "thinking", "thinking": "…"}], "f0", message={"id": "m1", "stop_reason": "end_turn"}),
    reply("f1", "m1"),
    {"type": "system", "subtype": "stop_hook_summary", "sessionId": "s", "uuid": "h1"},
    claude("user", "<task-notification>끝</task-notification>", "n1"), reply("f2", "m2"),
    claude("user", "<command-name>/model</command-name>", "k1"),
    claude("user", "둘째", "u2"), claude("user", "[Request interrupted by user]", "x1"),
    claude("user", "앱이 넣은 글", "meta", isMeta=True),
    claude("user", "남의 대화", "foreign") | {"sessionId": "parent"},
    {"type": "last-prompt", "sessionId": "s", "rewound": True, "leafUuid": "f2"},
    claude("user", "셋째", "u3"), claude("assistant", "하다 멈춤", UID.format(1), message={"stop_reason": "tool_use"}),
]


def test_claude() -> rc.Record:
    record = rc.READERS["claude"](lines(CLAUDE), "s", {UID.format(1)})
    check("Claude의 사건", kinds(record), [
        ("input", "u1"), ("question", ""), ("subagent", ""), ("added", "q1"), ("final", "m1"), ("stop", ""),
        ("notice", "n1"), ("final", "m2"), ("command", "k1"), ("input", "u2"), ("unfinished", "x1"), ("rewind", ""),
        ("input", "u3")])
    check("여러 행인 답변은 마지막 행에서 끝난다", record.ends["m1"][0], 12)
    check("답변 없이 닫힌 턴은 그 행의 ID로 찾는다", UID.format(1) in record.ends, True)
    check("답을 받은 입력", rc.answered(record.events), {"u1"})
    check("판", record.version, "9.9.9")
    return record


def cursor(harness, rounds, *, seen=(), count=0, route="background", prompts=0, reviews=(), inherited=()):
    entry = lambda rid: {"id": rid, "ref": f"native:{rid}", "completion": "completed", "hash": "h"}  # noqa: E731
    return {"harness": harness, "conversation_id": "s", "rounds": [entry(r) for r in rounds], "reviewed_count": 0,
            "prompt_count": prompts, "reviewed_prompt_count": 0, "reviews": list(reviews),
            "response_growth": {"seen": list(seen), "count": count, "attempted_count": 0},
            "response_growth_route": {"mode": route}, "inherited": {"rounds": [entry(r) for r in inherited]}}


def test_summary(record: rc.Record) -> None:
    s = cursor("claude", ["u1:m1", "n1:m2", f"u3:{UID.format(1)}"], seen=["old", "m1", "m2"], count=2, prompts=5,
               reviews=[{"at": "2026-12-01T01:00:00Z", "outcome": "deferred", "refs": ["native:u1:m1", "native:n1:m2"]},
                        {"at": "2026-12-02T01:00:00Z", "outcome": "no_value", "refs": ["native:u1:m1"]}])
    got = rc.summary(s, record)
    c = Counter(got["counts"])
    want = {"input": 3, "input_opened": 2, "answered": 1, "answered_opened": 1, "added": 1, "added_opened": 0,
            "notice": 1, "notice_opened": 1, "notice_counted": 1, "question": 1, "question_inside_turn": 1,
            "subagent_inside_turn": 1, "final_countable": 2, "final_counted": 2, "tracked": 3,
            "tracked_without_final": 1, "counted_untracked": 0, "copies": 0, "reviews": 1, "pending": 3}
    check("시나리오별 수", {k: c[k] for k in want}, want)
    # 보류는 턴을 닫지 않는다. 첫 턴은 뒤의 검토가 닫았고, 함께 보류한 둘째 턴은 아직 열려 있다.
    check("검토까지 기다린 시간", [w for _, w in got["waits"]], [25 * HOUR])
    # 계수는 처음 볼 때 있던 답변을 세지 않는다. `seen`에 있다고 센 것이 아니다.
    check("기준으로 삼은 옛 답변", rc.counted_finals(cursor("claude", [], seen=["a", "b"], count=0)), set())
    # 백그라운드 검토가 아닌 대화에는 견줄 계수가 없다 — 0/2가 아니라 사례 없음이다.
    off = rc.summary(s | {"response_growth_route": {"mode": "foreground"}}, record)["counts"]
    check("계수가 돌지 않는 대화", rc.of(off.get("final_counted", 0), off.get("final_countable", 0)), rc.NO_CASE)
    copy = rc.summary(cursor("claude", ["n1:m2"], seen=["m1", "m2"], count=1, inherited=["u1:m1"]), record)["counts"]
    check("사본의 앞부분은 이 대화의 입력이 아니다",
          (copy["input"], copy["final"], copy["copied_turns"], copy["copied_tracked_again"], copy["copied_counted_again"]),
          (2, 1, 1, 0, 0))


def test_woken() -> None:
    """프롬프트가 아닌 행이 부른 턴도 시작한 시각이 있다. 그 행은 사용자 입력이 아니고, 답이 없으면 턴도 아니다."""
    at = "2026-12-01T00:{:02}:00Z".format
    rows = [claude("user", "다른 세션의 말", "w1", isMeta=True, at=at(0)), {**reply("a1", "m1"), "timestamp": at(3)},
            claude("user", "요약", "w2", isCompactSummary=True, at=at(10)), {**reply("a2", "m2"), "timestamp": at(12)},
            claude("user", "답이 없는 말", "w3", isMeta=True, at=at(20))]
    record = rc.READERS["claude"](lines(rows), "s", set())
    check("부른 행은 입력이 아니다", kinds(record), [("final", "m1"), ("final", "m2")])
    got = rc.summary(cursor("claude", ["w1:m1", "w2:m2"]), record)
    check("부른 행에서 시작한 턴의 시간", [end - start for end, start, _final in got["turns"]], [180, 120])


# ── 나머지 하네스 ─────────────────────────────────────────────────────────────

def codex(typ, **payload):
    return {"type": "response_item" if typ == "function_call" else "session_meta" if typ == "session_meta" else "event_msg",
            "timestamp": "2026-12-01T00:00:00Z", "payload": {"type": typ, **payload}}


def said(text):
    return codex("item_completed", item={"type": "UserMessage", "content": [{"type": "text", "text": text}]})


def test_codex() -> None:
    rows = [codex("session_meta", id="s", cli_version="1.2.3"),
            codex("task_started", turn_id="t1"), said("요청"), codex("user_message", message="요청"),   # 두 형식의 같은 말
            codex("function_call", name="request_user_input_async"), codex("function_call", name="spawn_agent"),
            said("더"), codex("task_complete", turn_id="t1", last_agent_message="답"),
            codex("task_started", turn_id="t2"), codex("task_complete", turn_id="t2", last_agent_message="알아서 한 일"),
            codex("task_started", turn_id="t3"), said("셋째"), codex("turn_aborted", turn_id="t3"),
            codex("task_started", turn_id="t4"), said("넷째"), codex("task_complete", turn_id="t4", error={"code": "x"})]
    record = rc.READERS["codex"](lines(rows), "s", set())
    check("Codex의 사건", kinds(record), [
        ("input", "t1"), ("question", ""), ("subagent", ""), ("added", ""), ("final", "t1"), ("notice", "t2"), ("final", "t2"),
        ("input", "t3"), ("unfinished", "t3"), ("input", "t4"), ("unfinished", "t4")])


def test_antigravity() -> None:
    def step(i, typ, **more):
        return {"step_index": i, "type": typ, "status": "DONE", "created_at": "2026-12-01T00:00:00Z", **more}
    rows = [step(0, "USER_INPUT", content="요청"), step(1, "PLANNER_RESPONSE", tool_calls=[{"name": "ask_question"}]),
            step(2, "GENERIC", content="고른 답"), step(3, "PLANNER_RESPONSE", content="답"), step(4, "CHECKPOINT"),
            step(5, "USER_INPUT", content="둘째"), step(6, "PLANNER_RESPONSE", tool_calls=[{"name": "run_command"}]),
            step(7, "USER_INPUT", content="도는 중에 더한 말"), step(8, "PLANNER_RESPONSE", content="답"),
            step(5, "USER_INPUT", content="되돌리고 다시 보낸 말"), step(6, "PLANNER_RESPONSE", content="답"),
            step(9, "USER_INPUT", content="답이 없는 입력")]
    record = rc.READERS["antigravity"](lines(rows), "s", set())
    check("Antigravity의 사건", sorted(kinds(record)), sorted([
        ("input", "0"), ("question", ""), ("final", "0"), ("input", "5"), ("unfinished", "5"), ("added", "7"), ("final", "7"),
        ("rewind", ""), ("input", "5"), ("final", "5"), ("input", "9"), ("unfinished", "9")]))


def test_kiro() -> None:
    def row(typ, **payload):
        return {"id": "x", "timestamp": "2026-12-01T00:00:00Z", "payload": {"type": typ, **payload}}
    rows = [row("user"), row("turn_start", executionId="e1"), row("user"), row("turn_end", executionId="e1", stopReason="end_turn"),
            row("turn_start", executionId="e2"), row("turn_end", executionId="e2", stopReason="error")]
    check("Kiro의 사건", kinds(rc.READERS["kiro"](lines(rows), "s", set())),
          [("input", "e1"), ("added", "e2"), ("final", "e1"), ("unfinished", "e2")])


def test_input_rules() -> None:
    def row(prompts, **counts):
        return {"prompts": prompts, "counts": Counter({"input": 3, **counts})}
    got = rc.input_rules([row(3, added=2), row(5, added=2), row(4, added=2), row(5, added=2, copies=1),
                          row(3, question=1), row(4, question=1), row(4, question=1, added=1)])
    check("추가 입력을 훅이 셌는가", got["added"], {"without": 1, "with": 2, "neither": 1})
    check("질문의 답을 훅이 셌는가", got["question"], {"without": 1, "with": 1, "both": 1})


# ── 재생 ──────────────────────────────────────────────────────────────────────

NOON = rc.datetime(2026, 12, 1, 12, tzinfo=rc.KST).timestamp()
SIX = 18 * HOUR                # 정기 실행 18:00


def chat(n, step=600, start=NOON, unfinished=()):
    """`step`초마다 시작해 1분 만에 끝나는 턴 n개."""
    return [(start + i * step + 60, start + i * step, i not in unfinished) for i in range(n)]


def test_replay() -> None:
    fixed, wide = rc.Policy(9, None), rc.Policy(9, None, 15)
    got = rc.play(chat(9), fixed, SIX)
    check("9회째 답변에서 검토한다", (got["runs"], got["batches"], len(got["waits"])), (1, 0, 9))
    got = rc.play(chat(8), fixed, SIX)
    check("8회에서 끝나면 정기 실행의 몫이다", (got["runs"], got["batches"], len(got["waits"])), (0, 1, 8))
    # 13:11에 조용해졌다 → 12시간 뒤는 다음 날 01:11 → 그날 18:00에 닫힌다.
    check("정기 실행은 12시간 조용한 대화만 본다", got["waits"][-1], 28 * HOUR + 49 * 60)
    # 실패도 계수를 쓴다. 27턴째가 실패하면 36턴째에 18턴이 쌓인다. 상한이 9면 그 뒤로 늘 9턴이 남고, 15면
    # 3턴이 남았다가 45턴째에 풀린다.
    check("실패 뒤의 밀림은 상한 9에서 풀리지 않는다",
          [(p["runs"], p["failed"], p["batches"]) for p in (rc.play(chat(45), fixed, SIX, 3), rc.play(chat(45), wide, SIX, 3))],
          [(5, 1, 1), (5, 1, 0)])
    # 중단된 턴은 답변으로 세지 않지만 검토할 턴에는 든다.
    got = rc.play(chat(10, unfinished={0}), fixed, SIX)
    check("답변 9회에 턴 10개", (got["runs"], got["batches"]), (1, 1))
    timed = rc.Policy(9, 6, 15)
    check("긴 턴은 끝나는 즉시 검토한다", rc.play([(NOON + 10 * HOUR, NOON, True)], timed, SIX)["waits"], [0])
    check("6시간이 안 됐으면 기다린다", rc.play([(NOON + 5 * HOUR, NOON, True)], timed, SIX)["runs"], 0)
    # 한 번 실패하면 여섯 시간 뒤에 다시 한다 — 답변마다 되풀이하지 않는다.
    got = rc.play(chat(14, step=HOUR), timed, SIX, 1)
    check("시간 상한은 마지막 시도 뒤부터 다시 잰다", (got["runs"], got["failed"]), (2, 2))
    # 하루 쉬었다 이어진 대화: 쉬는 동안 정기 실행이 앞의 턴을 닫고 계수도 비운다.
    paused = chat(5) + chat(5, start=NOON + 48 * HOUR)
    got = rc.play(paused, fixed, SIX)
    check("쉬는 동안 정기 실행이 닫는다", (got["runs"], got["batches"], len(got["waits"])), (0, 2, 10))
    check("대화 중 검토가 꺼진 대화", rc.play(chat(20), None, SIX)["runs"], 0)
    # 정오부터 4시간마다 한 턴씩 사흘. 조용해지는 때가 없으면 끝난 뒤에야 닫고, 첫 요청부터 재면 날마다 닫는다.
    steady = chat(18, step=4 * HOUR)
    waits = [max(rc.play(steady, rc.Policy(99, None, 15, quiet), SIX)["waits"]) // HOUR for quiet in (True, False)]
    check("이어지는 대화를 첫 요청부터 재면 하루 반을 넘기지 않는다", waits, [101, 29])
    # 05시의 9턴과 17시의 1턴. 18시의 묶음은 9턴까지다 — 남은 요청은 한 시간밖에 안 돼 다음 날을 기다린다.
    mixed = chat(9, step=60, start=NOON - 7 * HOUR, unfinished={0, 1}) + chat(1, start=NOON + 5 * HOUR)
    got = rc.play(mixed, rc.Policy(9, None, 15, False), SIX)
    check("정기 실행은 9턴씩 닫고 차례를 다시 본다", (got["runs"], got["batches"], got["waits"][-1]), (0, 2, 25 * HOUR - 60))


def test_compare_keeps_unreachable_chats_apart() -> None:
    def row(route):
        return {"harness": "codex", "route": route, "turns": chat(9), "waits": [(NOON, 30 * HOUR)]}
    got = rc.compare([row("off"), row("background")], 0, SIX, 0, policies=(rc.Policy(9, None),))["codex"]
    check("꺼진 대화는 후보와 섞지 않는다",
          [(p["conversations"], p["in_chat_reviews"]) for p in got["policies"]], [(1, 1), (1, 0)])
    check("실제로 기다린 시간", (got["actual"]["reviewed_turns"], got["actual"]["over_24h"]), (2, 2))
    empty = rc.compare([{**row("off"), "waits": []}], 0, SIX, 0, policies=())["codex"]
    check("검토한 적이 없으면 0시간이 아니라 없음이다", empty["actual"], None)


# ── 턴 하나에 든 일 ───────────────────────────────────────────────────────────

def test_loads() -> None:
    def context(kind, text):
        return {"type": "response_item", "payload": {
            "type": "message", "role": "developer", "content": [{"type": "input_text", "text": text}],
            "internal_chat_message_metadata_passthrough": {"content_item_kinds": [kind]}}}

    def agent(text):
        return codex("item_completed", item={"type": "AgentMessage", "content": [{"type": "text", "text": text}]})

    budget = "persistent_mode.turn_budget"
    rows = [codex("task_started", turn_id="t1"), context(budget, "Use your 24-hour time budget fully"), agent("넷"),
            codex("function_call", name="exec"), {"type": "compacted", "payload": {}},
            context("hooks.additional_context", "[osk session start]"), context("hooks.additional_context", "[osk 둘째]"),
            {"type": "compacted", "payload": {}}, context("hooks.additional_context", "다른 훅"),
            codex("task_complete", turn_id="t1", last_agent_message="답"),
            agent("턴 밖의 글"),
            codex("task_started", turn_id="t2"), codex("task_complete", turn_id="t2", last_agent_message="답"),
            codex("task_started", turn_id="t3"), context(budget, "The previous deadline no longer apply."),
            context("goal.internal_context", "이어서"), codex("task_complete", turn_id="t3", last_agent_message="답")]
    minutes = [0, 1, 2, 3, 4, 5, 6, 7, 8, 68, 69, 70, 71, 72, 73, 74, 75]       # 한 자리는 한 시간을 쉰다
    rows = [{**r, "timestamp": f"2026-12-01T{m // 60:02}:{m % 60:02}:00Z"} for r, m in zip(rows, minutes)]
    one, two, three = rc.loads(lines(rows), "codex", [(1, 10), (12, 13), (14, 17)])
    check("쉰 시간은 5분까지만 일한 것으로 친다", one.active, 8 * 60 + 300)
    check("턴의 일", (one.tools, one.chars, one.compactions, one.hooked), (1, 1, 2, 1))
    check("시간 예산은 거둘 때까지 이어진다", (one.persistent, two.persistent, three.persistent), (True, True, False))
    check("목표를 잇는 턴", (one.goal, three.goal), (False, True))


def test_weigh() -> None:
    def row(i, opener="input", active=600.0, chars=1000, **more):
        return {"harness": "codex", "chat": "c", "opener": opener, "start": NOON + i * HOUR, "end": NOON + i * HOUR + active,
                "final": True, "said": 1, "active": active, "tools": 2, "chars": chars, "compactions": 0, "hooked": 0, **more}
    long = row(20, "persistent", 12.0 * HOUR, 60000, said=3)
    got = rc.weigh([row(i) for i in range(9)] + [long])["codex"]
    check("최종 답변 9회의 묶음", got["nine_finals"]["windows"], 1)
    check("도중 추가 입력", got["openers"]["persistent"]["messages_added"], 2)
    check("검토자에게 보이는 몫", got["openers"]["persistent"]["shown"], {"batch": .025, "single": .1})
    by_unit = {name: (u["reviews"], u["active_hours"]["1"]) for name, u in got["units"].items()}
    check("턴 끝에서만 끊으면 긴 턴은 통째로 검토한다", by_unit["9회 또는 글 2만 자"], (2, 12.0))
    check("턴 안에서도 끊으면 검토 하나의 양이 묶인다", by_unit["9회 또는 글 2만 자 또는 일한 시간 3시간, 턴 안에서도"][1] <= 3.5, True)
    check("한 번 부른 Antigravity 대화는 세지 않는다", rc.weigh([{**long, "harness": "antigravity"}]), {})


# ── 지금 엔진의 집계 ──────────────────────────────────────────────────────────

class Live:
    """Claude 대화 하나를 실제 엔진에 흘린다. 훅이 부르는 것과 같은 함수를 같은 차례로 부른다."""

    def __init__(self, sid: str, fail: tuple = ()):
        self.sid, self.fail, self.path = sid, fail, ROOT / f"{sid}.jsonl"
        self.env = {"harness": "claude", "session_id": sid, "transcript_path": str(self.path), "session": "capture-tests",
                    "permission_mode": "default"}
        self.path.touch()
        self.n, self.parent, self.asked = 0, None, []       # asked: 부른 검토마다 (범위의 턴 수, 성공했는가)
        response_growth.initialize(VAULT, self.env)

    def row(self, typ, content, **more) -> str:
        self.n += 1
        uid = f"{self.sid}-{self.n}"
        row = {"type": typ, "sessionId": self.sid, "uuid": uid, "parentUuid": self.parent, "permissionMode": "default",
               "promptId": more.pop("prompt", None), "message": {"role": typ, "content": content, **more.pop("message", {})}, **more}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.parent = uid
        return uid

    def hook(self, text, turn) -> None:
        """입력 훅 — 하네스 알림뿐이면 세지 않는다(`Adapter.fires`)."""
        if rc.get("claude").fires("input", {"prompt": text}):
            conversation_capture.tick(VAULT, "claude", self.sid, turn)

    def say(self, text, **more) -> None:
        turn = f"p{self.n}"
        self.hook(text, turn)
        self.row("user", text, prompt=turn, **more)

    def answer(self) -> None:
        self.row("assistant", [{"type": "text", "text": "답"}],
                 message={"id": f"m-{self.sid}-{self.n}", "model": "parent-model", "stop_reason": "end_turn"})
        self.stop()

    def stop(self) -> None:
        with patch.object(response_growth, "run", side_effect=self._review), patch.object(worker_preflight, "preflight"):
            response_growth.process_stop(VAULT, self.env, flush_timeout=0)

    def _review(self, _vault, _source, job, _executable) -> dict:
        ok = len(self.asked) + 1 not in self.fail
        self.asked.append((len(job["pending_refs"]), ok))
        if ok:
            conversation_review.acknowledge(VAULT, "claude", self.sid, job["through"], "no_value", "fixture")
        return {"ok": ok, "state": "complete" if ok else "incomplete"}

    def turn(self, count: int = 1) -> "Live":
        for _ in range(count):
            self.say("요청")
            self.answer()
        return self

    def rewind(self, leaf: str) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "last-prompt", "leafUuid": leaf, "explicit": True, "rewound": True,
                                "sessionId": self.sid}) + "\n")
        self.parent = leaf

    def counts(self) -> tuple:
        """(입력, 최종 답변, 추적 턴, 검토 대기)"""
        with conversation_state.state_lock(VAULT, "claude", self.sid) as p:
            s = conversation_state.load_state(VAULT, p, "claude", self.sid)
        return (s["prompt_count"], s["response_growth"]["count"], len(conversation_state.live_rounds(s)),
                len(conversation_state.pending_refs(s)))


def test_live() -> None:
    config = response_growth.config_path(VAULT)
    config.parent.mkdir(exist_ok=True)
    config.write_text(json.dumps({"claude": sys.executable}), encoding="utf-8")

    chat8 = Live("boundary").turn(8)
    check("LIVE 8회: 검토 전", (chat8.counts(), chat8.asked), ((8, 8, 8, 8), []))
    chat8.turn()
    check("LIVE 9회: 9턴을 검토한다", (chat8.counts(), chat8.asked), ((9, 9, 9, 0), [(9, True)]))
    chat8.turn()
    check("LIVE 10회: 다시 하나부터 쌓인다", (chat8.counts(), chat8.asked), ((10, 10, 10, 1), [(9, True)]))

    shown = rc.timeline(VAULT, "claude", "boundary")
    check("시간순 대조: 답변마다 하나씩, 검토는 한 줄", (sum("최종 답변 |" in row for row in shown[2:]), sum("검토 닫힘" in row for row in shown)), (10, 1))
    check("시간순 대조: 마지막 줄은 커서의 값이다", shown[-1],
          "커서: 입력 10(검토됨 9) · 최종 답변 10(시도 9) · 추적 턴 10 · 검토 대기 1 · 검토 방식 모름")

    late = Live("lag", fail=(1,)).turn(9)
    check("LIVE 실패한 검토도 9회를 쓴다", (late.counts()[3], late.asked), (9, [(9, False)]))
    late.turn(8)
    check("LIVE 실패 뒤 다음 시도까지 17턴이 쌓인다", (late.counts()[3], len(late.asked)), (17, 1))
    late.turn(1)
    check("LIVE 18회: 밀린 턴까지 15턴을 본다", (late.counts()[3], late.asked[-1]), (3, (15, True)))
    late.turn(9)
    check("LIVE 27회: 밀림이 풀린다", (late.counts()[3], late.asked[-1]), (0, (12, True)))
    late.turn(9)
    check("LIVE 36회: 다시 9턴씩 본다", (late.counts()[3], late.asked[-1]), (0, (9, True)))

    woke = Live("notice").turn()
    woke.say("<task-notification>끝</task-notification>", origin={"kind": "task-notification"})
    woke.answer()
    check("LIVE 하네스 알림이 연 턴: 입력은 안 늘고 답변과 추적 턴은 는다", woke.counts(), (1, 2, 2, 2))

    peer = Live("peer").turn()
    peer.row("user", "다른 세션의 말", isMeta=True, origin={"kind": "peer"}, prompt="peer")
    peer.answer()
    check("LIVE 다른 세션의 메시지: 답변과 추적 턴이 함께 는다", peer.counts(), (1, 2, 2, 2))

    added = Live("added")
    added.say("요청")
    added.row("assistant", [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}], message={"id": "x", "stop_reason": "tool_use"})
    check("LIVE 진행 중인 턴은 답변도 추적 턴도 아니다", added.counts(), (1, 0, 0, 0))
    added.hook("더", "p0")     # 답변 도중 보낸 말의 훅은 진행 중인 턴의 ID로 온다(#597)
    added.row("attachment", "", attachment={"type": "queued_command", "commandMode": "prompt", "prompt": "더", "origin": {"kind": "human"}})
    added.row("user", [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}])
    added.answer()
    check("LIVE 작업 중 추가 입력: 턴 하나로 센다", added.counts(), (1, 1, 1, 1))

    question = Live("question")
    question.say("요청")
    question.row("assistant", [{"type": "tool_use", "id": "q", "name": "AskUserQuestion", "input": {}}],
                 message={"id": "y", "stop_reason": "tool_use"})
    question.row("user", [{"type": "tool_result", "tool_use_id": "q", "content": "고른 답"}])
    question.answer()
    check("LIVE 질문 도구의 답은 같은 턴이다", question.counts(), (1, 1, 1, 1))

    stopped = Live("stopped")
    stopped.say("요청")
    stopped.row("assistant", [{"type": "text", "text": "하다가"}], message={"id": "z", "stop_reason": "tool_use"})
    stopped.row("user", "[Request interrupted by user]", prompt="p0")
    stopped.turn(9)
    check("LIVE 중단된 턴: 답변 9회에 추적 턴 10개를 모두 본다", (stopped.counts(), stopped.asked), ((10, 9, 10, 0), [(10, True)]))

    before = Live("rewind-before").turn()
    kept = before.parent
    before.turn()
    before.rewind(kept)        # 둘째 턴을 되돌리고 새로 보낸다
    before.turn()
    check("LIVE 검토 전 되돌리기: 답변은 셋, 추적 턴은 둘", before.counts(), (3, 3, 2, 2))

    after = Live("rewind-after").turn(8)
    kept = after.parent
    after.turn()               # 9회째에서 모두 검토됐다
    after.rewind(kept)
    after.turn()
    check("LIVE 검토 뒤 되돌리기: 새 답변 하나만 기다린다", (after.counts(), after.asked), ((10, 10, 9, 1), [(9, True)]))


def main() -> int:
    test_summary(test_claude())
    for test in (test_woken, test_codex, test_antigravity, test_kiro, test_input_rules, test_replay,
                 test_compare_keeps_unreachable_chats_apart, test_loads, test_weigh, test_live):
        test()
    for line in BAD:
        print("FAIL", line)
    print(f"대화 검토 주기의 실측: 다른 것 {len(BAD)}")
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
