"""대화 검토의 턴 집계와 주기를 이 기기의 기록으로 잰다 (이슈 #534).

하네스가 전사에 남긴 사건과 OSK가 커서에 적어 둔 값을 나란히 놓는다. 엔진의 상태를 바꾸지 않는다.

    python benchmarks/review_cadence.py scenarios --vault <저장소> [--json 결과.json]
    python benchmarks/review_cadence.py timeline  --vault <저장소> --harness claude --conversation <대화 ID>
    python benchmarks/review_cadence.py replay    --vault <저장소> [--since 2026-12-01] [--fail-every 4]
    python benchmarks/review_cadence.py work      --vault <저장소> [--since 2026-12-01]

- 읽는 것: 저장소의 대화 커서와, 그 커서가 가리키는 전사. 둘 다 고치지 않는다.
- 내는 것: 수·시각·짧은 식별자뿐이다. 대화의 글은 내지 않는다.
- `scenarios`: 시나리오마다 사례가 몇이고 OSK가 그것을 어떻게 셌는가. 사례가 없으면 0이 아니라 "사례 없음"이다.
- `timeline`: 대화 하나의 사건을 순서대로 놓고 최종 답변·추적 턴·검토 대기가 어떻게 늘고 주는지 본다.
- `replay`: 같은 기록에 고정 주기와 시간 상한을 적용해 검토 수와 기다린 시간을 견준다.
- `work`: 턴 하나에 일이 얼마나 들었는가. 무엇이 턴을 열었는가로 가르고, 최종 답변 9회에 든 양과 다른 단위를 견준다.

견주는 값은 넷이고 서로 다르다.

- 입력: 입력 훅이 사람의 입력으로 센 수(`prompt_count`). 전사에는 훅이 돈 자취가 없어 합계만 견준다.
- 최종 답변: Stop 계수가 센 성공한 답변(`response_growth.count`). 9회마다 백그라운드 검토를 부른다. 이 계수는
  백그라운드 검토를 쓰는 대화에서만 돌므로 그 대화에서만 견준다.
- 추적 턴: 검토 범위가 되는 턴(`rounds`). 중단·실패한 턴과 하네스 알림이 연 턴도 든다.
- 검토: 추적 턴을 닫은 기록(`reviews`).

`replay`의 가정: 검토는 부른 즉시 끝난다. 정기 실행은 매일 `--daily` 시각(KST)에 한 번 돌고, 검토하지 않은 첫 요청이
12시간을 넘긴 대화의 끝난 턴을 9턴씩 묶어 닫는다(v7.1.1까지는 12시간 넘게 조용한 대화만). 사용자가 대화 중 검토를 끈
대화는 후보와 무관하므로 따로 센다. 옛 엔진이 스스로 껐던 Codex 앱 대화(`desktop`)는 이제 검토하므로(PR #619) 후보를
적용한다.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, TimeoutError as OutOfTime, as_completed
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_governance" / "_engine"))
from osk import conversation_state, growth, response_growth, transcripts  # noqa: E402
from osk.harness import base, get  # noqa: E402
from osk.vault import Vault  # noqa: E402

KST = timezone(timedelta(hours=9))
QUIET = 12 * 3600          # 정기 실행이 기다리는 시간(Mechanism §9-4 3항)
LONG = (1, 3, 6, 10)       # 장시간 턴을 가르는 시간
NO_CASE = "사례 없음"
KINDS = {"input": "사용자 입력", "added": "작업 중 추가 입력", "notice": "하네스 알림", "command": "앱 명령",
         "question": "에이전트의 질문", "subagent": "서브에이전트 호출", "stop": "Stop 훅", "final": "최종 답변",
         "unfinished": "중단·실패", "rewind": "되돌리기"}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass(frozen=True)
class Event:
    line: int
    at: float | None
    kind: str
    key: str = ""          # 입력은 그것이 여는 턴의 시작 식별자, 답변은 그 답변의 식별자


@dataclass
class Record:
    """전사 하나에서 읽은 것. `opens`·`ends`는 식별자가 전사의 어디에서 시작하고 끝났는가다."""
    events: list[Event] = field(default_factory=list)
    opens: dict[str, tuple] = field(default_factory=dict)
    ends: dict[str, tuple] = field(default_factory=dict)
    version: str | None = None

    def add(self, line, at, kind, key="") -> None:
        self.events.append(Event(line, at, kind, key))


@dataclass(frozen=True)
class Turn:
    """OSK가 추적하는 턴 하나 — 커서의 항목에 전사의 자리를 붙인 것. 자리를 못 찾으면 None이다."""
    ref: str
    opening: str
    closing: str
    completion: str
    start: tuple | None
    end: tuple | None
    counted: bool          # 이 턴의 최종 답변을 Stop 계수가 보았는가


def epoch(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# ── 전사 읽기: 턴을 열고 닫는 행만 푼다 ─────────────────────────────────────────

_CLAUDE_ROWS = (b'"user"', b'"end_turn"', b'"queued_command"', b'"AskUserQuestion"', b'"Agent"', b'"Task"',
                b'"queue-operation"', b'"stop_hook_summary"', b'"rewound"')


def _claude(lines, sid: str, closings: set[str]) -> Record:
    """`closings`는 최종 답변 없이 닫힌 턴이 끝난 행의 UUID다 — 그 행은 종류로 고를 수 없어 ID로 찾는다."""
    found, asked, finals, delivered, queued = Record(), set(), set(), set(), []
    wanted = [c.encode() for c in closings]
    for n, line in lines:
        if not any(t in line for t in _CLAUDE_ROWS) and not any(w in line for w in wanted):
            continue
        if b'"tool_result"' in line and not any(w in line for w in wanted):
            continue       # 도구 결과는 턴을 열지도 닫지도 않는다. 질문 도구의 답도 여기 든다
        row = _json(line)
        if row is None or row.get("isSidechain") or row.get("agentId") or row.get("sessionId") != sid:
            continue
        at, typ, uid = epoch(row.get("timestamp")), row.get("type"), row.get("uuid")
        found.version = row.get("version") or found.version
        if uid in closings:
            found.ends[uid] = n, at
        if typ == "queue-operation":
            if row.get("operation") == "remove" and row.get("reason") not in (None, "absorbed_mid_turn"):
                delivered.add(row.get("commandUuid"))
        elif typ == "attachment":
            a = row.get("attachment") or {}
            if (a.get("type") == "queued_command" and a.get("commandMode") == "prompt"
                    and (a.get("origin") or {}).get("kind", "human") == "human"):
                queued.append((n, at, uid, a.get("source_uuid")))
        elif typ == "last-prompt":
            if row.get("rewound") is True:
                found.add(n, at, "rewind")
        elif typ == "system" and row.get("subtype") == "stop_hook_summary":
            found.add(n, at, "stop")
        elif typ == "assistant":
            _claude_reply(found, n, at, row.get("message") or {}, asked, finals)
        elif typ == "user" and uid:
            found.opens[uid] = n, at
            if row.get("isMeta") or row.get("isCompactSummary"):
                continue       # 입력은 아니지만, 답이 이어지면 턴이 여기서 시작한다
            text = _text((row.get("message") or {}).get("content"))
            found.add(n, at, "unfinished" if text.startswith("[Request interrupted") else
                      "command" if "<command-name>" in text else
                      "notice" if base.injected_only(text) else "input", uid)
    for n, at, uid, source in queued:      # 뒤에 제 프롬프트로 다시 온 것은 그 프롬프트로 센다
        if source not in delivered:
            found.add(n, at, "added", uid)
    found.events.sort(key=lambda e: e.line)
    return found


def _claude_reply(found: Record, n: int, at, message: dict, asked: set, finals: set) -> None:
    blocks = [b for b in message.get("content") or [] if isinstance(b, dict)]
    for b in blocks:
        if b.get("type") == "tool_use" and b.get("id") not in asked and b.get("name") in ("AskUserQuestion", "Agent", "Task"):
            asked.add(b.get("id"))
            found.add(n, at, "question" if b["name"] == "AskUserQuestion" else "subagent")
    mid = message.get("id")
    if message.get("stop_reason") == "end_turn" and mid:
        found.ends[mid] = n, at            # 한 답변이 여러 행으로 나뉜다 — 마지막 행이 끝이다
        if mid not in finals and any(b.get("type") == "text" and str(b.get("text") or "").strip() for b in blocks):
            finals.add(mid)
            found.add(n, at, "final", mid)


_CODEX_ROWS = (b'"session_meta"', b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"user_message"',
               b'"UserMessage"', b'"request_user_input', b'"spawn_agent"')


def _codex(lines, sid: str, closings: set[str]) -> Record:
    found, turn, said, formats = Record(), None, 0, set()
    for n, line in lines:
        if not any(t in line for t in _CODEX_ROWS) or (row := _json(line)) is None:
            continue
        p, at = row.get("payload") or {}, epoch(row.get("timestamp"))
        typ = p.get("type")
        if row.get("type") == "session_meta":
            found.version = p.get("cli_version") or found.version
        elif typ == "task_started":
            turn, said, formats = p.get("turn_id"), 0, set()
            found.opens[turn] = n, at
        elif typ == "user_message" or typ == "item_completed" and (p.get("item") or {}).get("type") == "UserMessage":
            # 같은 말을 두 형식으로 남기는 판이 있다 — 그 턴이 먼저 쓴 형식만 센다.
            if formats and typ not in formats:
                continue
            formats.add(typ)
            text = p.get("message") if typ == "user_message" else _text(p["item"].get("content"))
            if turn and not base.injected_only(text):
                # 턴이 도는 동안 더한 말은 턴을 열지 않는다 — 여는 턴이 없으니 식별자도 없다.
                found.add(n, at, "added", "") if said else found.add(n, at, "input", turn)
                said += 1
        elif typ == "function_call" and str(p.get("name")).startswith("request_user_input"):
            found.add(n, at, "question")
        elif typ == "function_call" and p.get("name") == "spawn_agent":
            found.add(n, at, "subagent")
        elif typ in ("task_complete", "turn_aborted") and turn:
            if not said:                   # 사람의 말 없이 하네스가 일으킨 턴
                found.add(*found.opens[turn], "notice", turn)
            found.ends[turn] = n, at
            ok = typ == "task_complete" and not p.get("error") and str(p.get("last_agent_message") or "").strip()
            found.add(n, at, "final" if ok else "unfinished", turn)
            turn = None
    found.events.sort(key=lambda e: e.line)
    return found


def _antigravity(lines, sid: str, closings: set[str]) -> Record:
    """턴의 끝을 적는 행이 없다. 도구 호출 없이 글로 끝난 단계가 마지막이면 끝난 턴이다."""
    found, start, last, furthest = Record(), None, None, -1

    def close() -> None:
        if start is not None and last is not None:
            n, at, final = last
            found.ends[start] = n, at
            found.add(n, at, "final" if final else "unfinished", start)

    for n, line in lines:
        row = _json(line)
        if row is None:
            continue
        typ, at = row.get("type"), epoch(row.get("created_at") or row.get("timestamp"))
        if typ == "USER_INPUT":
            open_turn = start is not None and not (last and last[2])
            close()
            if row.get("step_index", 0) <= furthest:       # 되돌리면 단계 번호가 앞으로 돌아간다
                found.add(n, at, "rewind")
            furthest = max(furthest, row.get("step_index", 0))
            start, last = str(row.get("step_index")), (n, at, False)
            found.opens[start] = n, at
            found.add(n, at, "added" if open_turn else "input", start)
        elif start is not None and typ not in ("EPHEMERAL_MESSAGE", "SYSTEM_MESSAGE", "CHECKPOINT", "CONVERSATION_HISTORY"):
            calls = [c.get("name") for c in row.get("tool_calls") or [] if isinstance(c, dict)]
            for name in calls:
                if name in ("ask_question", "invoke_subagent"):
                    found.add(n, at, "question" if name == "ask_question" else "subagent")
            last = n, at, bool(typ == "PLANNER_RESPONSE" and row.get("status") == "DONE" and not calls
                               and str(row.get("content") or "").strip())
    close()
    found.events.sort(key=lambda e: e.line)
    return found


def _kiro(lines, sid: str, closings: set[str]) -> Record:
    """사용자의 행이 먼저 오고 그것이 여는 턴의 ID가 뒤에 온다."""
    found, turn, waiting = Record(), None, []
    for n, line in lines:
        row = _json(line)
        p = row.get("payload") if row else None
        if not isinstance(p, dict):
            continue
        typ, at = p.get("type"), epoch(row.get("timestamp"))
        if typ == "tombstone":
            found.add(n, at, "rewind")
        elif typ == "user":
            waiting.append((n, at, "added" if turn else "input"))
        elif typ == "turn_start":
            turn = p.get("executionId")
            found.opens[turn] = n, at
            for m, then, kind in waiting:
                found.add(m, then, kind, turn)
            waiting = []
        elif typ == "turn_end" and turn:
            found.ends[turn] = n, at
            found.add(n, at, "final" if p.get("stopReason") == "end_turn" else "unfinished", turn)
            turn = None
    found.events.sort(key=lambda e: e.line)
    return found


READERS = {"claude": _claude, "codex": _codex, "antigravity": _antigravity, "kiro": _kiro}


def _json(line: bytes) -> dict | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None        # 쓰이는 중인 마지막 줄이거나 찢긴 줄
    return row if isinstance(row, dict) else None


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(b.get("text") or "") for b in content or [] if isinstance(b, dict))


def read(path: str, harness: str, sid: str, closings: set[str] = frozenset()) -> Record:
    with closing(transcripts.native_lines(path, harness, sid, own_only=True)) as stream:
        record = READERS[harness](enumerate(stream, 1), sid, closings)
    if harness == "codex":         # 되돌린 턴은 지금 이어지는 쪽에 없다 — 앞쪽에 남은 꼬리에서 찾는다
        for turn in transcripts.reverted(path, harness, sid):
            record.add(0, None, "rewind", turn)
    return record


# ── 커서와 맞추기 ─────────────────────────────────────────────────────────────

def _keys(harness: str, rid: str) -> tuple[str, str]:
    """턴 ID → (시작 식별자, 끝 식별자). Claude의 ID는 `시작:끝`이고 나머지는 하나다."""
    first, _, last = rid.partition(":")
    return (first, last or first) if harness == "claude" else (rid, rid)


def closing_rows(s: dict) -> set[str]:
    return {end for r in conversation_state.live_rounds(s) for _, end in [_keys(s["harness"], r["id"])]
            if s["harness"] == "claude" and _UUID.fullmatch(end)}


def counted_finals(s: dict) -> set[str]:
    """Stop 계수가 실제로 센 답변. `seen`의 앞쪽은 처음 볼 때 기준으로 삼은 옛 답변이라 센 것이 아니다.
    되돌린 답변은 `seen`에서 빠지고 `count`에는 남으므로, 그런 대화에서는 센 답변을 넉넉히 잡는다."""
    growth = s.get("response_growth") or {}
    count = growth.get("count", 0)
    return set((growth.get("seen") or [])[-count:]) if count else set()


def turns(s: dict, record: Record) -> list[Turn]:
    seen = counted_finals(s)
    found = []
    for r in conversation_state.live_rounds(s):
        opening, end = _keys(s["harness"], r["id"])
        found.append(Turn(r["ref"], opening, end, r.get("completion") or "", record.opens.get(opening),
                          record.ends.get(end), end in seen))
    return found


def closing_reviews(s: dict) -> list[dict]:
    """턴을 닫은 검토만. 보류(`deferred`)도 `reviews`에 남지만 검토한 자리를 옮기지 않는다."""
    return [r for r in s["reviews"] if r["outcome"] != "deferred"]


def review_times(s: dict) -> dict[str, float]:
    """추적 턴의 좌표 → 처음 검토를 닫은 시각."""
    first: dict[str, float] = {}
    for review in closing_reviews(s):
        for ref in review["refs"]:
            first.setdefault(ref, epoch(review["at"]))
    return first


def answered(events: list[Event]) -> set[str]:
    """다음 입력이 오기 전에 최종 답변을 받은 입력. 받지 못한 입력은 중단됐거나 아직 열려 있어 턴이 아닐 수 있다."""
    found, waiting = set(), None
    for e in events:
        if e.kind == "input":
            waiting = e.key
        elif e.kind == "final" and waiting:
            found.add(waiting)
            waiting = None
    return found


def route_of(s: dict) -> str:
    saved = s.get("response_growth_route") or {}
    if saved.get("mode") == "off" and saved.get("reason") != response_growth.OFF:
        return "desktop"
    return saved.get("mode") or "unknown"


def summary(s: dict, record: Record) -> dict:
    """대화 하나를 시나리오별 수로. 식별자도 글도 남기지 않는다."""
    tracked = turns(s, record)
    opening = {t.opening: t for t in tracked}
    route = route_of(s)
    seen = counted_finals(s)
    inherited = (s.get("inherited") or {}).get("rounds", [])
    copied = {key for r in inherited for key in _keys(s["harness"], r["id"])}
    events = [e for e in record.events if e.key not in copied]     # 사본의 앞부분은 부모 대화의 것이다
    by_kind = defaultdict(list)
    for e in events:
        by_kind[e.kind].append(e)
    finals = {e.key for e in by_kind["final"]}
    spans = [(t.start[0], t.end[0]) for t in tracked if t.start and t.end]
    timed = [(t.end[1] - t.start[1], t) for t in tracked if t.start and t.end and t.start[1] and t.end[1]]
    c = Counter()
    for kind in ("input", "added", "notice", "command"):
        c[kind] = len(by_kind[kind])
        c[kind + "_opened"] = sum(e.key in opening for e in by_kind[kind])
    replied = answered(events)
    c["answered"], c["answered_opened"] = len(replied), len(replied & set(opening))
    c["notice_counted"] = sum(e.key in opening and opening[e.key].counted for e in by_kind["notice"])
    for kind in ("question", "subagent"):
        c[kind] = len(by_kind[kind])
        c[kind + "_inside_turn"] = sum(any(a <= e.line <= b for a, b in spans) for e in by_kind[kind])
    c["stop"], c["rewind"] = len(by_kind["stop"]), len(by_kind["rewind"])
    c["rewound_tracked"] = sum(e.key in opening for e in by_kind["rewind"] if e.key)
    c["final"] = len(finals)
    if route == "background":
        c["final_countable"], c["final_counted"] = len(finals), len(finals & seen)
    c["tracked"] = len(tracked)
    c["tracked_without_final"] = sum(t.closing not in finals for t in tracked)
    c["counted_untracked"] = len((finals & seen) - {t.closing for t in tracked})
    c["copies"], c["copied_turns"] = int(bool(inherited)), len(inherited)
    c["copied_tracked_again"] = len({r["ref"] for r in inherited} & {t.ref for t in tracked})
    c["copied_counted_again"] = len({_keys(s["harness"], r["id"])[1] for r in inherited} & seen)
    c["reverted_reviewed"] = sum(bool(r.get("reverted_reviewed")) for r in s["rounds"])
    for h in LONG:
        c[f"turn_{h}h"] = sum(d >= h * 3600 for d, _ in timed)
    c["turn_3h_with_added"] = sum(any(t.start[0] <= e.line <= t.end[0] for e in by_kind["added"])
                                  for d, t in timed if d >= 3 * 3600)
    c["reviews"], c["pending"] = len(closing_reviews(s)), len(conversation_state.pending_refs(s))
    reviewed = review_times(s)
    return {"harness": s["harness"], "route": route,
            "version": record.version, "began": next((e.at for e in record.events if e.at), None),
            "counts": dict(c), "prompts": s["prompt_count"],
            "turns": sorted((t.end[1], t.start[1], t.closing in finals) for _, t in timed),
            "waits": [(t.end[1], reviewed[t.ref] - t.end[1]) for _, t in timed if reviewed.get(t.ref)]}


# ── 시나리오 집계 ─────────────────────────────────────────────────────────────

def input_rules(rows: list[dict]) -> dict:
    """훅은 전사에 자취를 남기지 않는다. 훅이 센 합계가 어느 셈과 꼭 맞는지로 무엇을 셌는지 짚는다.
    사본과, 훅이 도중에 붙은 대화는 어느 셈과도 맞지 않는다 — `neither`다."""
    result = {}
    for extra in ("added", "question"):
        c = Counter()
        for r in rows:
            n = r["counts"]
            if not n[extra] or n["copies"]:
                continue
            # 추가 입력과 앱 명령을 훅이 셌는지는 대화마다 모른다 — 두 경우를 모두 둔다.
            others = {0, n["added"]} if extra == "question" else {0}
            alternatives = {n["input"] + other + command for other in others for command in (0, n["command"])}
            without, with_it = r["prompts"] in alternatives, r["prompts"] in {a + n[extra] for a in alternatives}
            c["both" if without and with_it else "without" if without else "with" if with_it else "neither"] += 1
        result[extra] = dict(c)
    return result


def aggregate(rows: list[dict]) -> dict:
    result = {}
    for harness in sorted({r["harness"] for r in rows}):
        mine = [r for r in rows if r["harness"] == harness]
        total = Counter()
        for r in mine:
            total.update(r["counts"])
        routes = {}
        for route in sorted({r["route"] for r in mine}):
            some = [r for r in mine if r["route"] == route]
            c = Counter()
            for r in some:
                c.update(r["counts"])
            routes[route] = {"conversations": len(some), "tracked": c["tracked"],
                             "reviews": c["reviews"], "pending": c["pending"],
                             "pending_9": sum(r["counts"]["pending"] >= 9 for r in some)}
        result[harness] = {"conversations": len(mine), "versions": Counter(r["version"] or "?" for r in mine).most_common(3),
                           "distinct_versions": len({r["version"] for r in mine}), "prompts": sum(r["prompts"] for r in mine),
                           "counts": dict(total), "routes": routes, "input_rules": input_rules(mine)}
    return result


def of(part: int, whole: int) -> str:
    return f"{part:,}/{whole:,}" if whole else NO_CASE


def table(result: dict) -> list[str]:
    """시나리오 × 하네스의 표. 칸은 `그렇게 센 사례 / 전체 사례`다."""
    names = list(result)
    rows = [("일반 요청: 답을 받은 입력이 추적 턴을 엶", lambda c: of(c["answered_opened"], c["answered"])),
            ("최종 답변을 받지 못한 입력", lambda c: of(c["input"] - c["answered"], c["input"])),
            ("백그라운드 검토 대화: 최종 답변을 Stop 계수가 셈", lambda c: of(c["final_counted"], c["final_countable"])),
            ("최종 답변 없이 추적 턴이 됨", lambda c: of(c["tracked_without_final"], c["tracked"])),
            ("추적 턴 가운데 하네스 알림이 연 턴", lambda c: of(c["notice_opened"], c["tracked"])),
            ("하네스 알림의 턴을 최종 답변으로 셈", lambda c: of(c["notice_counted"], c["notice_opened"])),
            ("사본: 복제된 턴을 다시 추적함", lambda c: of(c["copied_tracked_again"], c["copied_turns"])),
            ("사본: 복제된 답변을 Stop 계수가 다시 셈", lambda c: of(c["copied_counted_again"], c["copied_turns"])),
            ("되돌리기: 일어난 횟수", lambda c: f"{c['rewind']:,}" if c["rewind"] else NO_CASE),
            ("되돌리기: 검토 뒤 사라져 보존된 턴", lambda c: f"{c['reverted_reviewed']:,}" if c["reverted_reviewed"] else NO_CASE),
            ("Stop 계수는 셌으나 추적 턴이 없는 답변", lambda c: of(c["counted_untracked"], c["final_counted"])),
            ("서브에이전트 호출이 부모 턴 안에 머묾", lambda c: of(c["subagent_inside_turn"], c["subagent"])),
            ("작업 중 추가 입력이 새 턴을 엶", lambda c: of(c["added_opened"], c["added"])),
            ("질문 도구를 쓴 턴이 그대로 이어짐", lambda c: of(c["question_inside_turn"], c["question"])),
            *[(f"{h}시간 이상 이어진 턴", lambda c, h=h: of(c[f"turn_{h}h"], c["tracked"])) for h in LONG],
            ("3시간 이상 턴에 추가 입력이 있음", lambda c: of(c["turn_3h_with_added"], c["turn_3h"]))]
    lines = ["| 시나리오 | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
    for title, cell in rows:
        lines.append(f"| {title} | " + " | ".join(cell(Counter(result[h]["counts"])) for h in names) + " |")
    return lines


# ── 주기 재생 ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Policy:
    finals: int            # 최종 답변이 이만큼 쌓이면
    hours: float | None    # 또는 가장 오래된 미검토 턴이 시작된 지 이만큼 지났으면
    cap: int = 9           # 한 번에 볼 턴의 상한
    quiet: bool = True     # 정기 실행이 대화가 조용해지기를 기다린다. 아니면 검토하지 않은 첫 요청부터 잰다

    def __str__(self) -> str:
        return (f"{self.finals}회" + (f" 또는 {self.hours:g}시간" if self.hours else "") + f", 최대 {self.cap}턴"
                + ("" if self.quiet else ", 정기 실행은 첫 요청부터"))


POLICIES = (Policy(9, None), Policy(9, None, 15), Policy(6, None), Policy(4, None),
            Policy(9, 12, 15), Policy(9, 6, 15), Policy(9, 3, 15), Policy(9, None, 15, False))


def scheduled(quiet_from: float, daily: int, quiet: float = QUIET) -> float:
    """`quiet_from`에 조용해진 대화를 닫는 정기 실행의 시각. `daily`는 KST 자정부터의 초다."""
    ready = quiet_from + quiet
    midnight = datetime.fromtimestamp(ready, KST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return midnight + daily if midnight + daily >= ready else midnight + 86400 + daily


def play(history: list[tuple], policy: Policy | None, daily: int, fail_every: int = 0) -> dict:
    """대화 하나의 턴 `(끝, 시작, 최종 답변인가)`에 주기를 적용한다. `policy`가 None이면 정기 실행만 돈다.

    엔진과 같은 규칙이다: 최종 답변에서만 판단하고, 부른 검토는 실패해도 계수를 쓰며, 가장 오래된 턴부터 상한까지
    닫는다. 넘친 턴은 다음 때를 기다린다. 시간 상한은 마지막 시도 뒤부터 다시 잰다 — 실패를 답변마다 되풀이하지 않는다."""
    waiting, waits, runs, failed, batches, finals, tried = [], [], 0, 0, 0, 0, 0.0
    last = None
    quiet = policy is not None and policy.quiet

    def close(rows: list, at: float) -> None:
        waits.extend(at - end for end, _ in rows)

    def due() -> float:
        """정기 실행이 남은 턴을 닫는 시각. 조용함은 다음 턴이 시작되면 깨지고, 첫 요청의 시계는 그대로 간다."""
        return scheduled(last, daily) if quiet else scheduled(max(waiting[0][1] + QUIET, last), daily, 0)

    def run_daily(until: float) -> None:
        """`until`까지의 정기 실행. 묶음마다 남은 첫 요청으로 차례를 다시 보고, 계수는 다 닫았을 때만 비운다."""
        nonlocal waiting, finals, batches
        while waiting and (at := due()) <= until:
            close(waiting[:growth.SCOPE_ROUNDS_PER_JOB], at)
            waiting, batches = waiting[growth.SCOPE_ROUNDS_PER_JOB:], batches + 1
            finals = finals if waiting else 0

    for end, start, final in history:
        run_daily(start if quiet else end)
        waiting.append((end, start))
        last, finals = end, finals + final
        if policy is None or not final:
            continue
        old = policy.hours is not None and end - max(waiting[0][1], tried) >= policy.hours * 3600
        if finals < policy.finals and not old:
            continue
        runs, finals, tried = runs + 1, 0, end
        if fail_every and runs % fail_every == 0:
            failed += 1
            continue
        close(waiting[:policy.cap], end)
        waiting = waiting[policy.cap:]
    run_daily(float("inf"))
    return {"runs": runs, "failed": failed, "batches": batches, "waits": waits}


def quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


def compare(rows: list[dict], since: float, daily: int, fail_every: int, policies=POLICIES) -> dict:
    result = {}
    for harness in sorted({r["harness"] for r in rows}):
        mine = [(r["route"], [t for t in r["turns"] if t[0] >= since]) for r in rows if r["harness"] == harness]
        reachable = [h for route, h in mine if h and route != "off"]
        only_daily = [h for route, h in mine if h and route == "off"]
        lines = []
        for label, policy, histories in [*((str(p), p, reachable) for p in policies),
                                         ("대화 중 검토가 꺼진 대화", None, only_daily)]:
            played = [play(h, policy, daily, fail_every) for h in histories]
            waits = [w / 3600 for p in played for w in p["waits"]]
            if waits:
                lines.append({"policy": label, "conversations": len(histories), "turns": len(waits),
                              "in_chat_reviews": sum(p["runs"] for p in played), "failed": sum(p["failed"] for p in played),
                              "left_to_daily": sum(p["batches"] for p in played),
                              "wait_hours": {str(q): round(quantile(waits, q), 1) for q in (.5, .9, .99)},
                              "over_24h": sum(w >= 24 for w in waits)})
        actual = [w / 3600 for r in rows if r["harness"] == harness for end, w in r["waits"] if end >= since]
        result[harness] = {"policies": lines, "actual": {
            "reviewed_turns": len(actual), "wait_hours": {str(q): round(quantile(actual, q), 1) for q in (.5, .9, .99)},
            "over_24h": sum(w >= 24 for w in actual)} if actual else None}
    return result


# ── 턴 하나에 든 일 ───────────────────────────────────────────────────────────

IDLE = 300                 # 행 사이가 이보다 길면 이만큼만 일한 것으로 친다 — 승인 대기와 절전을 뺀다
SHOWN = {"batch": 1500, "single": 6000}      # 검토자가 한 턴에서 보는 에이전트 글의 상한(`REVIEW_SIDES`·`raw_view.MAX_CHARS`)
_STAMP = re.compile(rb'"(?:timestamp|created_at)":\s*"([^"]{19,35})"')


@dataclass
class Load:
    active: float = 0.0    # 일한 시간(초)
    tools: int = 0
    chars: int = 0         # 에이전트가 사용자에게 보인 글
    compactions: int = 0
    hooked: int = 0        # 압축 뒤 다음 압축 전에 OSK의 훅이 불린 횟수(Codex만 전사에 남는다)
    goal: bool = False     # 하네스가 목표를 잇느라 연 턴
    persistent: bool = False                 # 시간 예산을 다 쓰라는 지시 아래 돈 턴


def _texts(load: Load, texts) -> None:
    load.chars += sum(len(t) for t in texts if t.strip())


def _claude_load(line: bytes, load: Load, state: dict) -> None:
    if b'"assistant"' in line and (row := _json(line)) and row.get("type") == "assistant" and not row.get("isSidechain"):
        blocks = [b for b in (row.get("message") or {}).get("content") or [] if isinstance(b, dict)]
        load.tools += sum(b.get("type") == "tool_use" for b in blocks)
        _texts(load, (str(b.get("text") or "") for b in blocks if b.get("type") == "text"))
    elif b'"compact_boundary"' in line:
        load.compactions += 1


_CODEX_LOAD = (b'_call"', b'"compacted"', b'"AgentMessage"', b'hooks.additional_context', b'goal.internal_context',
               b'persistent_mode.turn_budget')


def _codex_load(line: bytes, load: Load, state: dict) -> None:
    if any(t in line for t in _CODEX_LOAD) and (row := _json(line)):
        p = row.get("payload") or {}
        kinds = (p.get("internal_chat_message_metadata_passthrough") or {}).get("content_item_kinds") or []
        if p.get("type") in ("function_call", "custom_tool_call"):
            load.tools += 1
        elif row.get("type") == "compacted":
            load.compactions += 1
            state["compacted"] = True
        elif p.get("type") == "item_completed" and (p.get("item") or {}).get("type") == "AgentMessage":
            _texts(load, [_text(p["item"].get("content")) or str(p["item"].get("text") or "")])
        elif "hooks.additional_context" in kinds and state.pop("compacted", False):
            load.hooked += "[osk" in _text(p.get("content"))
        elif "goal.internal_context" in kinds:
            load.goal = True
        elif "persistent_mode.turn_budget" in kinds:
            state["persistent"] = "no longer apply" not in _text(p.get("content"))
    load.persistent = state.get("persistent", False)


def _antigravity_load(line: bytes, load: Load, state: dict) -> None:
    row = _json(line) or {}
    load.tools += len(row.get("tool_calls") or [])
    load.compactions += row.get("type") == "CHECKPOINT"
    if row.get("type") == "PLANNER_RESPONSE":
        _texts(load, [str(row.get("content") or "")])


def _kiro_load(line: bytes, load: Load, state: dict) -> None:
    p = (_json(line) or {}).get("payload") or {}
    load.tools += p.get("type") == "tool_call"
    if p.get("type") == "assistant" and p.get("operationType") == "Say":
        _texts(load, [_text(p.get("content"))])


LOADERS = {"claude": _claude_load, "codex": _codex_load, "antigravity": _antigravity_load, "kiro": _kiro_load}


def loads(lines, harness: str, spans: list[tuple[int, int]]) -> list[Load]:
    """`spans`는 턴이 시작하고 끝난 행이고 순서대로다. 턴마다 그 사이의 일을 센다."""
    found, state, i, last = [Load() for _ in spans], {}, 0, None
    for n, line in lines:
        while i < len(spans) and n > spans[i][1]:
            i, last = i + 1, None
        if i == len(spans):
            break
        if n < spans[i][0]:
            continue
        if (stamp := _STAMP.search(line)) and (at := epoch(stamp[1].decode())):
            found[i].active += min(max(0.0, at - last), IDLE) if last else 0
            last = max(at, last or 0)
        LOADERS[harness](line, found[i], state)
    return found


def burden(s: dict) -> list[dict]:
    """대화 하나의 추적 턴마다 한 줄 — 무엇이 열었고, 얼마나 일했고, 사용자가 몇 번 말했는가."""
    path, harness, sid = s["transcript_path"], s["harness"], s["conversation_id"]
    record = read(path, harness, sid, closing_rows(s))
    tracked = sorted((t for t in turns(s, record) if t.start and t.end and t.start[1] and t.end[1]), key=lambda t: t.start[0])
    with closing(transcripts.native_lines(path, harness, sid, own_only=True)) as stream:
        weighed = loads(enumerate(stream, 1), harness, [(t.start[0], t.end[0]) for t in tracked])
    opened = {e.key: e.kind for e in reversed(record.events) if e.key and e.kind in ("input", "added", "notice")}
    finals = {e.key for e in record.events if e.kind == "final"}
    added = [e.line for e in record.events if e.kind == "added"]
    return [{"harness": harness, "chat": sid, "route": route_of(s),
             "opener": "persistent" if w.persistent else "goal" if w.goal else opened.get(t.opening, "other"),
             "start": t.start[1], "end": t.end[1], "final": t.closing in finals,
             "said": (opened.get(t.opening) in ("input", "added")) + sum(t.start[0] < n <= t.end[0] for n in added),
             **{k: getattr(w, k) for k in ("active", "tools", "chars", "compactions", "hooked")}}
            for t, w in zip(tracked, weighed)]


def spread(values, digits: int = 2) -> dict | None:
    values = list(values)
    return {str(q): round(quantile(values, q), digits) for q in (.5, .9, 1)} if values else None


def pieces(turn: dict, inside: bool) -> list[dict]:
    """`inside`면 턴을 일한 시간 30분 이하의 조각으로 나눈다. 말과 시간이 턴 안에 고르게 퍼졌다고 본다 — 어림이다."""
    k = int(turn["active"] / 1800) + 1 if inside else 1
    step = (turn["end"] - turn["start"]) / k
    return [{"start": turn["start"] + i * step, "end": turn["start"] + (i + 1) * step, "active": turn["active"] / k,
             "chars": turn["chars"] / k, "final": turn["final"] and i == k - 1} for i in range(k)]


# 이름 → (검토할 때인가, 턴 안에서도 끊는가). 값은 마지막 검토 뒤에 쌓인 것이다.
UNITS = {"9회": (lambda a: a["finals"] >= 9, False),
         "9회 또는 6시간": (lambda a: a["finals"] >= 9 or a["age"] >= 6 * 3600, False),
         "9회 또는 글 2만 자": (lambda a: a["finals"] >= 9 or a["chars"] >= 20000, False),
         "9회 또는 글 2만 자 또는 일한 시간 3시간, 턴 안에서도": (
             lambda a: a["finals"] >= 9 or a["chars"] >= 20000 or a["active"] >= 3 * 3600, True)}


def portion(chats: list[list[dict]], due, inside: bool) -> dict:
    """대화들을 한 단위로 끊었을 때 검토 하나에 드는 양과, 일한 때부터 검토까지 걸린 시간."""
    reviews, waits = [], []
    for chat in chats:
        waiting: list[dict] = []
        for turn in chat:
            for piece in pieces(turn, inside):
                waiting.append(piece)
                total = {"finals": sum(p["final"] for p in waiting), "age": piece["end"] - waiting[0]["start"],
                         **{k: sum(p[k] for p in waiting) for k in ("chars", "active")}}
                if (inside or piece["final"]) and due(total):
                    reviews.append(total)
                    waits += [(piece["end"] - p["start"]) / 3600 for p in waiting]
                    waiting = []
    return {"reviews": len(reviews), "chars": spread((r["chars"] for r in reviews), 0),
            "active_hours": spread(r["active"] / 3600 for r in reviews), "hours_to_review": spread(waits)}


def weigh(rows: list[dict]) -> dict:
    result = {}
    for harness in sorted({r["harness"] for r in rows}):
        chats = defaultdict(list)
        for r in sorted((r for r in rows if r["harness"] == harness), key=lambda r: r["end"]):
            chats[r["chat"]].append(r)
        if harness == "antigravity":         # 스크립트가 한 번씩 부른 1턴 대화가 대부분이다(#560)
            chats = {k: v for k, v in chats.items() if len(v) > 1}
        mine = [r for chat in chats.values() for r in chat]
        if not mine:
            continue
        whole = sum(r["active"] for r in mine) or 1
        openers = {}
        for name in ("input", "added", "notice", "other", "goal", "persistent"):
            some = [r for r in mine if r["opener"] == name]
            if some:
                openers[name] = {"turns": len(some), "active_hours": spread(r["active"] / 3600 for r in some),
                                 "tools": spread((r["tools"] for r in some), 0), "chars": spread((r["chars"] for r in some), 0),
                                 "messages_added": sum(max(0, r["said"] - 1) for r in some), "share_of_active": round(sum(r["active"] for r in some) / whole, 3),
                                 "compactions": sum(r["compactions"] for r in some), "hooked": sum(r["hooked"] for r in some),
                                 "shown": {k: round(sum(min(n, r["chars"]) for r in some) / (sum(r["chars"] for r in some) or 1), 3)
                                           for k, n in SHOWN.items()}}
        windows, window = [], []
        for chat in chats.values():
            window = []
            for r in chat:
                window.append(r)
                if sum(x["final"] for x in window) == 9:
                    windows.append(window)
                    window = []
        result[harness] = {
            "openers": openers,
            "nine_finals": {"windows": len(windows), "active_hours": spread(sum(r["active"] for r in w) / 3600 for w in windows),
                            "chars": spread((sum(r["chars"] for r in w) for w in windows), 0),
                            "messages": spread((sum(r["said"] for r in w) for w in windows), 0)},
            "units": {name: portion(list(chats.values()), *rule) for name, rule in UNITS.items()},
            "units_persistent": {name: portion([c for c in chats.values() if any(r["opener"] == "persistent" for r in c)], *rule)
                                 for name, rule in UNITS.items()} if "persistent" in openers else None}
    return result


# ── 실행 ──────────────────────────────────────────────────────────────────────

def _scan(s: dict) -> dict:
    return summary(s, read(s["transcript_path"], s["harness"], s["conversation_id"], closing_rows(s)))


def unread_reason(s: dict) -> str | None:
    """읽지 않는 대화의 까닭. 세지 못한 것을 0으로 두지 않는다."""
    if s.get("excluded"):
        return "추적 제외(비대화형 실행)"
    if get(s["harness"]).store:
        return "이 도구가 읽지 않는 형식"
    if not s.get("transcript_path") or not os.path.exists(s["transcript_path"]):
        return "전사 없음"
    return None


def collect(vault: Vault, seconds: float, workers: int, harness: str | None = None, scan=_scan) -> tuple[list, dict]:
    """대화마다 `scan`의 결과 하나. 시간이 다하면 그때까지 읽은 것만 돌려주고, 읽지 못한 수를 함께 낸다."""
    unread, todo = defaultdict(Counter), []
    for s, _saved in conversation_state.cursors(vault):
        if harness and s["harness"] != harness:
            continue
        if reason := unread_reason(s):
            unread[s["harness"]][reason] += 1
        else:
            todo.append(s)
    random.Random(534).shuffle(todo)       # 시간이 모자라도 한 하네스나 한 시기로 쏠리지 않게
    rows, deadline = [], time.monotonic() + seconds
    pool = ProcessPoolExecutor(workers)
    jobs = {pool.submit(scan, s): s["harness"] for s in todo}
    try:
        for job in as_completed(jobs, timeout=seconds):
            name = jobs.pop(job)
            try:
                rows.append(job.result())
            except (OSError, ValueError, KeyError, TypeError) as exc:
                unread[name][f"읽지 못함({type(exc).__name__})"] += 1
    except OutOfTime:
        for name in jobs.values():
            unread[name]["시간 초과"] += 1
    pool.shutdown(wait=False, cancel_futures=True)
    return rows, {"unread": {h: dict(c) for h, c in unread.items()}, "complete": time.monotonic() < deadline}


def timeline(vault: Vault, harness: str, sid: str) -> list[str]:
    s = next((s for s, _ in conversation_state.cursors(vault)
              if (s["harness"], s["conversation_id"]) == (harness, sid)), None)
    if s is None:
        raise SystemExit("이 저장소가 추적하는 대화가 아니다")
    if reason := unread_reason(s):
        raise SystemExit(f"읽을 수 없다: {reason}")
    record = read(s["transcript_path"], harness, sid, closing_rows(s))
    tracked = turns(s, record)
    marks = [(e.at or 0, e.line, KINDS[e.kind], e.key[:8], e) for e in record.events]
    marks += [(epoch(r["at"]), float("inf"), "검토 닫힘", f"{len(r['refs'])}턴", r) for r in closing_reviews(s)]
    ended = {t.closing: t for t in tracked}
    finals = 0
    lines = ["| 시각 (KST) | 행 | 사건 | 식별자 | 최종 답변 누계 | 추적 턴 누계 | 검토 대기 |", "|---|---:|---|---|---:|---:|---:|"]
    closed: set[str] = set()
    done: set[str] = set()
    growth, seen = s.get("response_growth"), counted_finals(s)
    for at, line, name, key, item in sorted(marks, key=lambda m: m[:2]):
        if isinstance(item, Event):
            finals += item.kind == "final" and item.key in seen
            if item.kind in ("final", "unfinished") and item.key in ended:
                closed.add(ended[item.key].ref)
        else:
            done.update(item["refs"])
            closed.update(ref for ref in item["refs"] if any(t.ref == ref for t in tracked))
        when = datetime.fromtimestamp(at, KST).strftime("%m-%d %H:%M:%S") if at else "?"
        lines.append(f"| {when} | {line if line != float('inf') else ''} | {name} | {key} | "
                     f"{finals if growth else '계수 없음'} | {len(closed)} | {len(closed - done)} |")
    lines.append("")
    lines.append(f"커서: 입력 {s['prompt_count']}(검토됨 {s['reviewed_prompt_count']}) · 최종 답변 "
                 + (f"{growth['count']}(시도 {growth['attempted_count']})" if growth else "계수 없음")
                 + f" · 추적 턴 {len(tracked)} · 검토 대기 {len(conversation_state.pending_refs(s))}"
                 + f" · 검토 방식 {(s.get('response_growth_route') or {}).get('mode') or '모름'}")
    return lines


def show_work(result: dict) -> None:
    cell = lambda d: " · ".join(f"{v:g}" for v in d.values()) if d else NO_CASE     # noqa: E731
    for h, r in result.items():
        print(f"\n{h} — 턴 하나에 든 일 (50 · 90 · 100%)")
        print("| 턴을 연 것 | 턴 | 일한 시간 | 도구 호출 | 에이전트 글(자) | 도중 추가 입력 | 압축(훅) | 전체 일의 몫 | 보이는 글: 묶음 · 한 턴 |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for name, o in r["openers"].items():
            print(f"| {name} | {o['turns']} | {cell(o['active_hours'])} | {cell(o['tools'])} | {cell(o['chars'])} | {o['messages_added']} | "
                  f"{o['compactions']}({o['hooked']}) | {o['share_of_active']:.0%} | {o['shown']['batch']:.0%} · {o['shown']['single']:.0%} |")
        nine = r["nine_finals"]
        print(f"최종 답변 9회 묶음 {nine['windows']}개: 일한 시간 {cell(nine['active_hours'])} · 글 {cell(nine['chars'])} · 사용자의 말 {cell(nine['messages'])}")
        for title, units in (("모든 대화", r["units"]), ("persistent 턴이 있는 대화", r["units_persistent"])):
            for name, u in (units or {}).items():
                print(f"  {title} | {name} | 검토 {u['reviews']} | 글 {cell(u['chars'])} | 일한 시간 {cell(u['active_hours'])} | "
                      f"검토까지 {cell(u['hours_to_review'])}시간")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="대화 검토의 턴 집계와 주기 실측 (읽기 전용)")
    parser.add_argument("command", choices=("scenarios", "timeline", "replay", "work"))
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--harness", choices=sorted(READERS))
    parser.add_argument("--conversation")
    parser.add_argument("--since", default="1970-01-01",
                        help="이 날(KST)부터 — scenarios는 그 뒤에 시작한 대화, replay와 work는 그 뒤에 끝난 턴")
    parser.add_argument("--daily", default="18:00", help="정기 실행의 시각(KST)")
    parser.add_argument("--fail-every", type=int, default=0, help="대화마다 N번째 검토를 실패로 놓는다")
    parser.add_argument("--seconds", type=float, default=50)
    parser.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--json", type=Path)
    a = parser.parse_args(argv)
    vault = Vault.open(a.vault)
    if a.command == "timeline":
        if not a.harness or not a.conversation:
            parser.error("timeline에는 --harness와 --conversation이 필요하다")
        print("\n".join(timeline(vault, a.harness, a.conversation)))
        return 0
    since = datetime.fromisoformat(a.since).replace(tzinfo=KST).timestamp()
    rows, read_state = collect(vault, a.seconds, a.workers, a.harness, burden if a.command == "work" else _scan)
    if a.command == "work":
        result = {"since": a.since, "harnesses": weigh([r for chat in rows for r in chat if r["end"] >= since]), **read_state}
        show_work(result["harnesses"])
    elif a.command == "scenarios":
        rows = [r for r in rows if (r["began"] or 0) >= since]     # 옛 엔진이 센 대화를 섞지 않는다
        result = {"since": a.since, "harnesses": aggregate(rows), **read_state}
        print("\n".join(table(result["harnesses"])))
        for h, r in result["harnesses"].items():
            print(f"\n{h}: 대화 {r['conversations']} · 판 {r['distinct_versions']}종 · 훅이 센 입력 {r['prompts']:,}")
            print("  검토 방식별", json.dumps(r["routes"], ensure_ascii=False))
            print("  입력 훅의 셈", json.dumps(r["input_rules"], ensure_ascii=False))
    else:
        hour, minute = map(int, a.daily.split(":"))
        result = {"since": a.since, "daily": a.daily, "fail_every": a.fail_every,
                  "harnesses": compare(rows, since, hour * 3600 + minute * 60, a.fail_every), **read_state}
        for h, r in result["harnesses"].items():
            print(f"\n{h} — 실제 {json.dumps(r['actual'], ensure_ascii=False)}")
            print("| 주기 | 대화 | 턴 | 대화 중 검토 | 정기 실행 몫 | 기다린 시간 50·90·99% | 24시간 이상 |\n|---|---:|---:|---:|---:|---|---:|")
            for p in r["policies"]:
                print(f"| {p['policy']} | {p['conversations']} | {p['turns']} | {p['in_chat_reviews']} | {p['left_to_daily']} | "
                      f"{' · '.join(str(v) for v in p['wait_hours'].values())} | {p['over_24h']} |")
    print("\n읽지 못한 대화", json.dumps(read_state["unread"], ensure_ascii=False),
          "" if read_state["complete"] else "— 시간이 모자라 일부만 읽었다")
    if a.json:
        a.json.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
