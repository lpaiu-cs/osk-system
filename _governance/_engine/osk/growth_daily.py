"""정기 성장 실행의 하루 — 묶음 실행, 한도 조회, 주간 한도 조정(#175 2026-10-18 결정).

  · 하루 한도 L을 묶음으로 나눠 돈다. Scope 통합 작업은 묶음 하나에 혼자(9라운드, 900초) 두되, 같은
    scope의 작은 꼬리는 모두 9턴까지 함께 묶어 한 작업으로 센다(#306 D5). 나머지 큐는 3개씩(600초)
    묶는다. Scope 통합이 첫 차례를 갖는다.
  · 논지 판정과 재검토는 L에 세지 않는다(2026-12-24 결정). 재검토만의 묶음이 다른 묶음과 번갈아 돌고, 다른
    묶음이 끝나면 대기열이 빌 때까지 잇는다 — 재검토가 고친 노드를 참조하는 노드로 이어지는 연쇄(시행령
    §7 2항)를 같은 날 끝낸다. 벽시계 예산과 공급자의 휴식은 재검토에도 같다.
  · 포착은 하루 시작에 한 번, 공급자를 고르기 전에 한다 — 모두 소진인 날에도 한다. Codex 한도는
    묶음마다 조회한다(모델을 부르지 않는다). Codex가 소진이면 Claude 워커가 대신 돈다. 공급자는 주간
    사용률이 0.9에 닿으면 쉰다 — 사용자의 몫을 남긴다(#306 D3). 공급자별 예산은 두지 않는다.
  · 진척 없던 작업(보류·받지 못한 항목 포함)은 그날 다시 고르지 않고 다음 작업으로 잇는다. 작업자 이상
    (비정상 종료·시한 초과·결과 묶음 거절·저장소 오류)이면 그 큐만 그날 멈추고, 다른 큐는 차례를 받는다 —
    대화 검토가 멈춰도 재검토 묶음은 돈다(#306 D2). 진척 없이 항목 오류만 낸 묶음이 연달아 둘이어도 그 큐를
    멈춘다(#420). 고를 작업이 없으면 그날 멈춘다. 벽시계 예산(1.5시간)을 넘기면 새
    묶음을 띄우지 않는다. 같은 날 다시 불려도 L과 벽시계 예산은 그날 앞선 실행까지 더해 지킨다.
  · 하루 실행마다 멈춘 까닭과 묶음 수를 기기 기록(`DAYS`)에 남긴다. 묶음을 하나도 돌지 못한 날이
    이어지면 세션 시작이 알린다(`idle`, #306 D6).
  · L은 주마다 다시 정한다(`adjust`). 그 판단 근거는 그 주 첫 묶음의 계획(`daily.adjustment`)에
    남는다. 묶음마다 토큰과 캐시 적중은 실행 기록(`usage`)에 남는다.
  · 대화 검토 적체는 `backlog`가 추정하고(`osk doctor --vault`가 보인다), `daily(backlog=True)`가
    하루 한도·벽시계 예산 없이 Scope 묶음만 대기열이 빌 때까지 돈다.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from . import (core, growth, integration, growth_ops, growth_plan, growth_status, raw, transcripts, conversation_capture,
               conversation_review, conversation_state, growth_ledger, person_setup, review_runner)
from . import harness as adapters
from ._portalock import lock_exclusive
from .vault import Vault
from . import worker_usage
from .worker_usage import claude_week

DAY_SECONDS = 90 * 60                    # 하루 벽시계 예산; 작업 스케줄러 제한은 이것 + 30분이다
SCOPE_ROUNDS = growth.SCOPE_ROUNDS_PER_JOB
SCOPE_TIMEOUT = 900                      # 9라운드 작업은 대화별 검토 실측으로 최대 9.8분이다
LIGHT_SIZE, LIGHT_TIMEOUT = 3, 600
RECHECK = growth_plan.RECHECK_QUEUES
LIGHT = tuple(q for q in growth_ledger.QUEUES if q != "scope_jobs" and q not in RECHECK)
QUEUES = {"scope": ("scope_jobs",), "light": LIGHT, "recheck": RECHECK}      # 묶음의 종류마다 채우는 큐
# 잠금을 쥔 대화별 검토 fork는 제 하네스의 시한(`fork_timeout`, Antigravity 1200초) 안에 끝난다 — 그 가장 긴
# 시한까지 BUSY_POLL마다 다시 시도한다. 하루 예산 안에서만 기다리므로 작업 스케줄러 제한(+30분)을 넘지 않는다.
BUSY_WAIT = max(a.fork_timeout for a in adapters.ADAPTERS if a.fork)
BUSY_POLL = 60
WEEK = 7                                 # D — 소진일에도 Claude로 대신 돌므로 매일 돈다
ITEM_FAULTS = 2                          # 진척 없이 항목 오류만 낸 묶음이 연달아 이만큼이면 그 큐를 멈춘다(#420)
OLD_SHARE = 4                            # 오래된 대기는 4주에 나눠 갚는다
LIMIT_FLOOR, LIMIT_BEFORE = 6, 3         # L의 하한, 첫 조정 전의 L(기존 --limit 3)
KEEP_WITHIN = 3                          # 새 L과 지금 L의 차가 이보다 작으면 그대로 둔다
# Scope 묶음 단가의 첫 추정(작업당 12만~15만)의 위쪽 — 적체 추정에 쓴다. 실측이 있으면 그것을 쓴다.
SCOPE_UNIT_COST = 150_000
BACKLOG_COMMAND = ("Run `osk growth run --daily --backlog --command-file .osk/growth-command.json` (append `--command-file .osk/growth-command-claude.json` "
                   "if a Claude worker is available). This processes only Scope batches, with no daily cap, "
                   "until the queue is empty. Each provider pauses when its weekly usage reaches 0.9 of its "
                   "quota")
DAYS = growth_ledger.LOCAL_DAYS    # 하루 실행의 멈춘 까닭과 묶음 수 — 기기 소유(Mechanism §9-4 5항)


def _epoch(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _scan(path: str, harness: str, sid: str, since: float) -> int:
    """한 대화의 `since` 뒤 작업 토큰(캐시 읽기 제외)."""
    tokens, messages = 0, {}
    for line in transcripts.native_lines(path, harness, sid):
        if harness == "codex" and b'"token_count"' not in line:
            continue
        if harness == "claude" and b'"usage"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        at = _epoch(row.get("timestamp"))
        if at is None or at < since:
            continue
        payload, message = row.get("payload") or {}, row.get("message") or {}
        last = (payload.get("info") or {}).get("last_token_usage") if payload.get("type") == "token_count" else None
        if harness == "codex" and isinstance(last, dict):
            tokens += worker_usage.spent(*worker_usage.codex_tokens(last))
        elif harness == "claude" and row.get("type") == "assistant" and isinstance(message.get("usage"), dict):
            messages[message.get("id") or row.get("uuid")] = message["usage"]
    return tokens + sum(worker_usage.spent(*worker_usage.claude_tokens(u)) for u in messages.values())


def _measure(vault: Vault, since: float) -> dict:
    """이 vault가 추적하는 대화의 원본 전사에서 `since` 뒤의 공급자별 작업 토큰, 그리고 검토할 수
    있는 대기 라운드를 `since` 앞뒤로 갈라 센다. 작업은 대화마다 9라운드씩이다. 원본이 없는 대화의
    원본 라운드는 검토할 수 없어 세지 않는다."""
    work = dict.fromkeys(worker_usage.PROVIDERS, 0)
    inflow = dict.fromkeys(("new_rounds", "new_jobs", "old_rounds", "old_jobs", "unread"), 0)
    for s in growth_status.conversation_states(vault):
        harness, sid = s["harness"], s["conversation_id"]
        try:
            path = conversation_capture.locate_transcript(vault, harness, sid, s.get("capture_path") or s["transcript_path"])
            recent = bool(path) and transcripts.changed_at(path, harness, sid) >= since
        except (OSError, ValueError):
            path, recent = None, False
        by_ref = {r["ref"]: r for r in s["rounds"]}
        pending = [by_ref[ref] for ref in conversation_state.pending_refs(s)
                   if ref in by_ref and (path or not raw.is_native(ref))]
        times = {}
        if recent:                 # 이번 주에 고치지 않은 전사의 턴은 모두 그 전의 것이다
            times = conversation_capture.turn_epochs(harness, sid, path, {r["id"] for r in pending})
            try:
                if harness in work:
                    work[harness] += _scan(path, harness, sid, since)
            except (OSError, ValueError):
                inflow["unread"] += 1
        new = sum(times.get(conversation_state.turn_key(harness, r["id"]), 0) >= since for r in pending)
        old = len(pending) - new
        inflow["new_rounds"] += new
        inflow["old_rounds"] += old
        inflow["new_jobs"] += -(-new // SCOPE_ROUNDS)
        inflow["old_jobs"] += -(-old // SCOPE_ROUNDS)
    return {"work": work, "inflow": inflow}


def _at(row: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(row["at"])
    except (KeyError, TypeError, ValueError):
        return None


def _scope_unit(rows: list[dict]) -> tuple[int, int]:
    """Scope 묶음 하나의 토큰 — 최근 실측한 정기 Scope 묶음(많아야 20개)의 평균, 없으면 첫 추정.
    (토큰, 실측한 묶음 수). 결과 묶음을 다시 물은 턴을 재지 못한 묶음(`partial`)은 세지 않는다(#420)."""
    plans = {r.get("rid"): r for r in rows if r.get("kind") == "plan"}
    got = [r["usage"]["tokens"] for r in rows if r.get("kind") == "run" and (r.get("usage") or {}).get("measured")
           and not r["usage"].get("partial")
           and ((plans.get(r.get("manifest")) or {}).get("daily") or {}).get("kind") == "scope"][-20:]
    return (round(sum(got) / len(got)) if got else SCOPE_UNIT_COST), len(got)


def backlog(vault: Vault, blocked: list | None = None, *, queue=None) -> dict:
    """대화 검토 적체(#306) — 정기 실행이 지금 검토할 수 있는 대화와 턴(차례가 된 대화의 원본 턴과 저장
    라운드), 같은 scope의 작은 꼬리를 9턴까지 묶는 Scope 묶음 수의 추정(남는 꼬리를 큰 것부터 채운다),
    예상 토큰(Scope 묶음 단가 × 묶음 수). 포착이 막힌 대화의 턴은 커서에 없어 이 수에 들지 않는다 —
    그런 대화의 수, 전사에서 센 추적되지 않은 턴, 세지 못한 대화의 수와 그 하한을 따로 싣는다(`blocked`,
    `conversation_capture.blocked_kinds` — 이미 모았으면 `blocked`로 건넨다). `blocked.turns`는 턴 ID로 센
    하한이다: 부모와 같은 턴을 다른 글로 지닌 사본의 턴과 다른 scope의 커서만 추적하는 턴은 들지 않으므로
    포착이 풀린 뒤 실제로 검토에 오르는 턴은 이보다 많을 수 있다. 대화 상태를 쓰지 않고 읽기만 한다."""
    unit, measured = _scope_unit(growth_ledger.ledger_records(vault))
    scopes: dict = {}
    conversations = turns = 0
    # Estimate dedicated reviews without reopening transcripts for cutoff times.
    separate = person_setup.review_start(vault) is not None
    if queue is None:
        queue = [(s, n) for s, _, _, n in conversation_capture.review_queue(vault)]
    for s, n in queue:
        if n:
            conversations, turns = conversations + 1, turns + n
            scopes.setdefault(None if separate else conversation_review.review_scope(vault, s), []).append(n)
    batches = 0
    for scope, sizes in scopes.items():
        batches += sum(n // SCOPE_ROUNDS for n in sizes)
        tails, bins = sorted((n % SCOPE_ROUNDS for n in sizes if n % SCOPE_ROUNDS), reverse=True), []
        for tail in tails:
            room = next((i for i, b in enumerate(bins) if scope and b + tail <= SCOPE_ROUNDS), None)
            if room is None:
                bins.append(tail)
            else:
                bins[room] += tail
        batches += len(bins)
    stuck = conversation_capture.blocked_kinds(vault, states=[s for s, _ in queue]) if blocked is None else blocked
    return {"conversations": conversations, "turns": turns, "batches": batches, "unit_tokens": unit,
            "measured_batches": measured, "tokens": batches * unit,
            "blocked": {key: sum(k[key] for k in stuck) for key in ("conversations", "turns", "uncounted", "prompts")}}


def _adjustments(rows: list[dict]) -> list[dict]:
    return [r["daily"]["adjustment"] for r in rows
            if r.get("kind") == "plan" and isinstance((r.get("daily") or {}).get("adjustment"), dict)]


def adjust(vault: Vault, rows: list[dict], providers: list[str], now: datetime | None = None) -> dict:
    """주간 한도 조정. N은 지난 7일 유입 가운데 정기 실행 몫(9라운드 작업 수)과 7일보다 오래된 대기
    작업의 4분의 1이다. 하루 Scope 작업 S = ⌈N÷7⌉, 하루 한도는 L = max(6, S+3)이다(+3은 가벼운 큐
    묶음 하나). 공급자별 예산으로 자르지 않는다 — 공급자는 주간 사용률 0.9에서 쉰다(`_choose`, #306 D3).
    늘릴 때는 바로 늘리고, 줄일 때는 절반까지만 줄이며, 차가 3보다 작으면 그대로 둔다. 공급자별 작업
    토큰(`work`)은 판단 근거로만 남는다."""
    now = now or datetime.now(timezone.utc).astimezone()
    since = now - timedelta(days=WEEK)
    measured = _measure(vault, since.timestamp())
    inflow = measured["inflow"]
    n = inflow["new_jobs"] + -(-inflow["old_jobs"] // OLD_SHARE)
    s = -(-n // WEEK)
    target = max(LIMIT_FLOOR, s + LIGHT_SIZE)
    previous = (_adjustments(rows) or [{"limit": LIMIT_BEFORE}])[-1]["limit"]
    limit = (previous if abs(target - previous) < KEEP_WITHIN else
             target if target > previous else max(target, -(-previous // 2)))
    return {"at": now.isoformat(timespec="seconds"), "N": n, "S": s, "target": target, "previous": previous,
            "limit": limit, "inflow": inflow, "work": {p: measured["work"][p] for p in providers}}


def _completed_since(vault: Vault, since: float) -> bool:
    """시작한 날(day)이 아니라 끝난 시각(at)을 본다. 앞선 실행 중 예정 시각이 지날 수도 있다."""
    try:
        with (vault.root / DAYS).open("rb") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # 잘린 한 줄이 다른 날의 유효한 기록을 가리지 않는다.
                if isinstance(row, dict) and not row.get("backlog") and row.get("state") != "aborted":
                    at = _at(row)
                    if at is not None and at.timestamp() >= since:
                        return True
    except FileNotFoundError:
        pass
    return False


def idle(vault: Vault, today: str | None = None) -> dict | None:
    """정기 실행이 묶음을 하나도 돌지 못한 날이 오늘까지 이어지면 그 날들과 마지막 까닭(`DAYS`). 기록이
    없는 날도 센다 — 정기 실행이 시작되지 않은 날이다(`missing`). 오늘은 기록이 있을 때만 센다(아직 돌 때가
    아닐 수 있다). 고를 작업이 없던 날(`empty`)은 쉰 것이 아니라 끊는다. 적체 일괄 실행(`backlog`)은 정기
    실행이 아니라 판정에 넣지 않는다. 이어지지 않으면 None."""
    try:
        rows = [json.loads(line) for line in (vault.root / DAYS).read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except (OSError, ValueError):
        return None
    days: dict[str, dict] = {}
    for r in rows:
        if isinstance(r, dict) and isinstance(r.get("day"), str) and not r.get("backlog"):
            d = days.setdefault(r["day"], {"batches": 0, "states": []})
            d["batches"] += r.get("batches") or 0
            d["states"].append(r.get("state"))
    if not days:
        return None
    day = datetime.fromisoformat(today or datetime.now(timezone.utc).astimezone().date().isoformat()).date()
    if day.isoformat() not in days:
        day -= timedelta(days=1)
    streak = []
    while day.isoformat() >= min(days):
        d = days.get(day.isoformat())
        if d and (d["batches"] or "empty" in d["states"]):
            break
        streak.append(day.isoformat())
        day -= timedelta(days=1)
    if not streak:
        return None
    last = days.get(streak[0])
    return {"days": len(streak), "first": streak[-1], "last": streak[0],
            "state": last["states"][-1] if last else "missing"}


def _counted(kind: str, run: dict) -> int:
    """L에 세는 작업 수 — Scope 묶음은 작은 꼬리를 함께 묶어도 하나다(#306 D5)."""
    return min(1, run.get("selected", 0)) if kind == "scope" else run.get("selected", 0)


def _excluded_today(run: dict) -> list:
    """Selection gets one attempt a day, even if its answer left some candidates undecided."""
    progress = run.get("progress") or {}
    if run.get("review_role") == "meta" and progress.get("made"):
        return progress["made"]
    return progress.get("none", [])


def _after_batch(kind: str, result: dict, done: dict, exclude: set, streak: dict, errors: list) -> str | None:
    """묶음 하나가 끝난 뒤 그날 상태를 갱신하고, 그 큐를 멈출 까닭을 낸다(없으면 None). 작업자 이상(비정상
    종료·시한 초과·결과 묶음 거절·저장소 오류)이면 바로 멈춘다(#306 D2). 받지 못한 항목은 그 항목만 그날
    빼고 잇는다. 다만 진척 없이 항목 오류만 낸 묶음이 연달아 `ITEM_FAULTS`번이면 멈춘다 — 같은 원인이 묶음마다
    되풀이되면 하루 한도(적체 일괄 실행이면 대기열 전체)를 헛되이 쓴다(#420). 진척한 묶음이 나오면 다시 세고,
    오류 없는 무진척(보류)은 세지도 되돌리지도 않는다."""
    done[kind] += _counted(kind, result)
    exclude.update(_excluded_today(result))
    if growth_ledger.run_failed(result):
        errors.append({"manifest": result["manifest"], "state": result.get("state"), "error": result.get("error")})
        # A stale assignment can fail before launch, a disk write after a successful exit.
        # Only failures local to this selection or cluster let the light queue continue.
        if growth_ledger.local_incomplete(result):
            return None
        return "worker_fault"
    if result["progress"]["made"]:
        streak[kind] = 0
    elif growth_ledger.item_errors(result):
        streak[kind] = streak.get(kind, 0) + 1
        if streak[kind] >= ITEM_FAULTS:
            errors.append({"manifest": result["manifest"], "state": "item_fault",
                           "error": f"{ITEM_FAULTS} batches in a row left only rejected items",
                           "items": result["final_reviews"]["errors"]})
            return "item_fault"
    return None


def _room(done: dict, limit: int) -> int:
    """L에서 남은 자리. 재검토는 세지 않는다."""
    return limit - done["scope"] - done["light"]


def _next_kind(done: dict, left: set, limit: int, last: str | None) -> str | None:
    """Scope 통합이 첫 차례, 이어 가벼운 큐 묶음 하나, 그다음 Scope가 L−3까지, 남은 자리는 가벼운 큐. 재검토는
    Scope의 첫 차례 뒤로 이들과 번갈아 돌고(`last`는 앞 묶음의 종류), 이들이 끝나면 혼자 잇는다. 그래서 가벼운
    큐가 돈 날에는 재검토가 먼저 차례를 받았다 — `growth_ledger.daily_status`가 이것에 기댄다."""
    scope = "scope" in left and done["scope"] < limit - LIGHT_SIZE
    if _room(done, limit) <= 0:
        kind = None
    elif scope and not done["scope"]:
        return "scope"
    elif "light" in left and not (scope and done["light"] >= LIGHT_SIZE):
        kind = "light"
    else:
        kind = "scope" if scope else None
    return "recheck" if "recheck" in left and (kind is None or last != "recheck") else kind


def _choose(vault: Vault, commands: dict, off: dict) -> tuple[str | None, dict | None, dict]:
    """이 묶음의 공급자 — 선호 순서대로, 그날 막힌 공급자(`off`)·소진(신호 없음 포함)·주간 사용률이
    0.9에 닿은 공급자(`rest`)를 건너뛴다. Codex는 묶음마다 다시 조회하고, Claude는 최근 실행의 한도
    알림을 읽는다(`claude_week`). (공급자, Codex 조회, 건너뛴 까닭)."""
    limits, skipped = None, {}
    for who in [p for p in worker_usage.PROVIDERS if p in commands] + [p for p in commands if p not in worker_usage.PROVIDERS]:
        if who in off:
            skipped[who] = off[who]
            continue
        reason, snapshot = worker_usage.pause_reason(vault, who, commands[who])
        if snapshot is not None:
            # A fallback provider's plan needs the limit signal, not the failed probe's message.
            limits = {k: v for k, v in snapshot.items() if k != "error"}
        if reason:
            skipped[who] = reason
            continue
        return who, limits, skipped
    return None, limits, skipped


def _batch(vault: Vault, command: list[str], kind: str, size: int, *, until: float, **args) -> dict:
    """묶음 하나. 다른 실행이 잠금을 쥐었으면(`busy`) `BUSY_POLL`마다 다시 시도한다 — 짧은 검토가 쥔 잠금에 가장 긴
    시한을 통째로 쓰지 않는다. 기다림은 벽시계(`time.monotonic()`)로 잰다: 시도마다 잠금 전의 확인(실행 파일·구독
    로그인)도 시간을 쓰기 때문이다. `BUSY_WAIT`가 지나면 `busy`로 끝나고, 하루 예산의 끝(`until`)이 지나면 다시
    시도하지 않는다 — 예산 뒤에 새 묶음을 띄우지 않는다."""
    deadline = min(until, time.monotonic() + BUSY_WAIT)
    while True:
        result = growth.run(vault, command, limit=size, timeout=SCOPE_TIMEOUT if kind == "scope" else LIGHT_TIMEOUT,
                            queues=QUEUES[kind], scope_rounds=SCOPE_ROUNDS,
                            scope_bundle=SCOPE_ROUNDS if kind == "scope" else 0, **args)
        left = deadline - time.monotonic()
        if result.get("state") != "busy" or left <= 0:
            return result
        time.sleep(min(BUSY_POLL, left))
        if time.monotonic() >= until:
            return result


def _by_provider(commands: list[list[str]]) -> dict:
    """공급자마다 명령 하나."""
    by: dict = {}
    for command in commands:
        who = worker_usage.provider(command) or "other"      # 한도도 예산도 모르는 명령
        if who in by:
            raise ValueError(f"two growth commands for one provider ({who})")
        by[who] = command
    return by


def _capture_first(vault: Vault) -> tuple:
    """묶음을 돌기 전의 포착 — `(포착의 결과, 그날의 실패로 셀 것)`."""
    # 포착은 모델을 부르지 않는다 — 공급자가 모두 소진인 날에도, 주간 측정보다 먼저 한 번 한다.
    # 실패는 묶음을 막지 않지만 그날의 실패다. 이미 적힌 같은 오류(원본이 지워진 대화 등)는 대화
    # 상태와 `integration status`에 남아 있다 — 날마다 실패로 세면 새 실패가 묻힌다.
    try:
        captured = integration.capture_known(vault)
    except Exception as exc:      # 격리: 포착의 실패는 오류로 적고 하루의 실행은 간다
        captured = {"captures": [], "errors": [{"error": f"{type(exc).__name__}: {exc}"}]}
    failed = captured["errors"] + [c for c in captured["captures"] if c.get("new_error")]
    return captured, failed


def _week_limit(vault: Vault, rows: list[dict], by: dict, now: datetime, backlog: bool, errors: list) -> tuple:
    """이번 주의 하루 한도 — `(조정, 이번에 새로 정했는가)`. 주가 바뀌었으면 다시 잰다."""
    last = (_adjustments(rows) or [None])[-1]
    # 주는 날짜로 센다. 조정 시각은 포착을 마친 뒤에 적혀 날마다 몇 분씩 달라서, 시각으로 재면 같은
    # 시각의 매일 실행이 7일째에 몇 분 모자라 하루씩 밀린다(#258).
    fresh = not backlog and (last is None or (now.date() - datetime.fromisoformat(last["at"]).astimezone(
        now.tzinfo).date()).days >= WEEK)
    adjustment = last
    if fresh:
        try:
            adjustment = adjust(vault, rows, [p for p in worker_usage.PROVIDERS if p in by], now)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # 재지 못한 주는 남기지 않는다 — 다음 실행이 다시 잰다. 그동안은 지난 L(없으면 하한)로 돈다.
            errors.append({"adjustment": f"{type(exc).__name__}: {exc}"})
            fresh = False
    adjustment = adjustment or {"at": now.isoformat(timespec="seconds"), "limit": LIMIT_FLOOR}
    return adjustment, fresh


def _local(plan, runner_id):
    # Plans before the first designation still count on the transition day.
    return not runner_id or (plan.get("daily") or {}).get("runner_id") in (None, runner_id)


def _spent_today(rows: list[dict], day: str, runner_id=None) -> tuple:
    """그날 앞선 실행이 쓴 것 — `(다시 고르지 않을 작업, 큐마다 돈 작업 수, 쓴 초)`."""
    plans = {r["rid"]: r for r in rows if r.get("kind") == "plan"}
    today = [(plans[r["manifest"]], r) for r in rows if r.get("kind") == "run" and r.get("manifest") in plans
             and (plans[r["manifest"]].get("daily") or {}).get("day") == day]
    # Shared work follows the vault to a new owner. Only a conversation retry is local.
    exclude = {k for p, r in today
               if p["daily"].get("kind") != "scope" or _local(p, runner_id)
               for k in _excluded_today(r)}
    # 같은 날 다시 불려도(수동 실행·재시작) L과 벽시계 예산은 그날 전체의 것이다. 한도에 거절된
    # 묶음은 다른 공급자가 다시 돌았으니 작업 수에 넣지 않는다 — 쓴 시간은 넣는다. 적체 일괄 실행의
    # 묶음은 L과 예산에 넣지 않는다 — 넣으면 그날 정기 실행의 재검토·정돈 묶음이 차례를 잃는다(#312 리뷰).
    # 그날 진척 없던 작업을 다시 고르지 않는 것(`exclude`)에는 넣는다.
    done, earlier = dict.fromkeys(QUEUES, 0), 0.0
    for plan, run in today:
        if plan["daily"].get("backlog") or not _local(plan, runner_id):
            continue
        if plan["daily"].get("kind") in done and run.get("state") not in growth_ledger.WAITS:
            done[plan["daily"]["kind"]] += _counted(plan["daily"]["kind"], run)
        if (begun := _at(plan)) and (ended := _at(run)):
            earlier += max(0.0, (ended - begun).total_seconds())
    return exclude, done, earlier


def _note_day(vault: Vault, day: str, stop: str | None, batches: list, backlog: bool, errors: list,
              error: str | None = None) -> None:
    """하루 실행이 멈춘 까닭과 묶음 수를 기기의 기록에 적는다."""
    try:
        path = vault.root / DAYS
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"day": day, "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                                "state": stop, **({"error": error} if error else {}), "batches": len(batches), **({"backlog": True} if backlog else {}),
                                **({"item_errors": n} if (n := sum(b["item_errors"] for b in batches)) else {})},
                               ensure_ascii=False) + "\n")
    except OSError as exc:
        errors.append({"days": f"{type(exc).__name__}: {exc}"})


def _budget_end(started: float, earlier: float, backlog: bool) -> float:
    """그날 앞선 실행(`earlier`초)까지 더한 벽시계 예산의 끝(`time.monotonic()` 기준) — 적체 일괄에는 없다. 남은 예산을
    먼저 센다: `started - earlier + DAY_SECONDS`는 부동소수 결합 순서로, 예산을 다 쓴 날(earlier == DAY_SECONDS)에도
    `started`보다 커져 그날을 멈추지 못할 수 있다(Windows CI, 12-08)."""
    return float("inf") if backlog else started + (DAY_SECONDS - earlier)


def _day_stop(until: float, done: dict, limit: int, kind: str | None, faults: dict, backlog: bool) -> str | None:
    """하루를 멈출 까닭 — 벽시계 예산(`until`), 돌 묶음이 없음(L을 다 썼으면 하루 한도). 적체 일괄에는 예산도 L도
    없다. 재검토는 L과 무관하므로, 이상으로 멈췄으면 L을 다 썼어도 그 까닭을 적는다. 없으면 None."""
    if time.monotonic() >= until:
        return "time_budget"
    if kind is not None:
        return None
    if "recheck" in faults:
        return faults["recheck"]
    if not backlog and _room(done, limit) <= 0:
        return "daily_limit"
    return next((s for s in ("worker_fault", "item_fault") if s in faults.values()), "empty")


def daily(vault: Vault, commands: list[list[str]], *, invocation: str = "scheduled", backlog: bool = False,
          since: float | None = None) -> dict:
    """예약·로그인·수동 실행 모두 하루 예산을 읽기 전부터 종료 기록까지 한 번에 하나만 돈다.
    묶음별 잠금만으로는 두 실행이 같은 잔여 예산을 읽을 수 있다. 적체 일괄은 하루 예산 밖이다."""
    if backlog:
        return _run_day(vault, commands, invocation=invocation, backlog=True)
    path = core.local_lock_path("osk-growth-day.lock", vault.root)
    with path.open("a") as lock:
        try:
            lock_exclusive(lock, blocking=False)
        except (BlockingIOError, PermissionError):  # flock은 EAGAIN, Windows LK_NBLCK는 EACCES
            return {"ok": True, "state": "busy"}
        if since is not None and _completed_since(vault, since):
            return {"ok": True, "state": "not_due"}
        return _run_day(vault, commands, invocation=invocation, backlog=False)


def _run_day(vault: Vault, commands: list[list[str]], *, invocation: str, backlog: bool) -> dict:
    """하루 정기 성장 실행. 명령은 공급자마다 하나다(Codex, 그리고 대신 돌 Claude 워커). `backlog`는 대화
    검토 적체를 일괄로 돈다 — 주간 조정·하루 한도·벽시계 예산 없이 Scope 묶음만, 대기열이 비거나 작업자
    이상이 나거나 모든 공급자가 쉴 때까지."""
    now = datetime.now(timezone.utc).astimezone()
    batches = []
    try:
        result = _work_day(vault, commands, invocation, backlog, now, batches)
    except Exception as exc:
        cause = getattr(exc, "growth_code", "plan.unknown")
        _note_day(vault, now.date().isoformat(), "aborted", batches, backlog, [], cause)
        growth_ops.observe(vault, [("daily", "daily", cause)])
        raise
    if not backlog and result["state"] not in ("busy", "limited", "unavailable", "rest"):
        growth_ops.observe(vault, [("daily", "daily", None)])
    return result


def _work_day(vault, commands, invocation, backlog, now, batches):
    started = time.monotonic()
    by = _by_provider(commands)
    errors = []
    captured, failed = _capture_first(vault)
    if failed:
        errors.append({"capture": failed})
    rows = growth_ledger.ledger_records(vault)
    if not backlog:
        try:
            growth_ops.prune(vault, rows, now)
        except (OSError, ValueError):
            pass  # Local cleanup must not prevent a review.
    day = now.date().isoformat()
    runner = review_runner.status(vault)
    # Existing scheduled checkouts can upgrade via sync without running setup.
    if runner["runner_id"] is None and runner["role"] != "unavailable":
        with core.mutation_lock(vault):
            runner["runner_id"] = review_runner.identity(vault, create=True)
    local = runner["runner_id"]
    adjustment, fresh = _week_limit(vault, [r for r in rows if _local(r, local)], by, now, backlog, errors)
    recorded = fresh                 # 새로 정했으면 첫 묶음의 계획에 판단 근거를 싣는다
    limit = adjustment["limit"]
    exclude, done, earlier = _spent_today(rows, day, local)
    until = _budget_end(started, earlier, backlog)
    shared = runner["shared"]
    left = set(QUEUES) if shared else {"scope"}
    available = limit if shared else limit - LIGHT_SIZE
    off, faults, streak = {}, {}, {}
    stop, skipped = None, {}
    dry = None                       # 재검토 대기열이 비었을 때까지 돈 묶음의 수
    while stop is None:
        kind = (("scope" if "scope" in left else None) if backlog else
                _next_kind(done, left, limit, batches[-1]["kind"] if batches else None))
        if kind is None and dry is not None and len(batches) > dry:      # 그 뒤의 묶음이 고친 노드에서 재검토가 생겼을 수 있다
            left.add("recheck")
            kind, dry = "recheck", None
        stop = _day_stop(until, done, available, kind, faults, backlog)
        if stop:
            break
        who, limits, skipped = _choose(vault, by, off)
        if skipped.get("codex") == "subscription_required":
            off["codex"] = "subscription_required"
            if who is None:
                growth_ops.sign_in_required(vault, "codex", kind)
                errors.append({"provider": "codex", "state": "unavailable",
                               "error": "ChatGPT subscription login is required. Run codex login."})
        if who is None:
            # 소진·한도 거절은 대기다(#173). 사용률 0.9에서 쉬는 것도 실패가 아니다.
            stop = ("limited" if {"exhausted", "no_signal", "limited"} & set(skipped.values()) else
                    "rest" if "rest" in skipped.values() else "unavailable")
            break
        info = {"day": day, "batch": len(batches) + 1, "kind": kind, "provider": who, "limit": limit,
                "limits": limits, "skipped": skipped, **({"backlog": True} if backlog else {})}
        if recorded:
            info["adjustment"] = adjustment
        size = {"scope": 1, "light": min(LIGHT_SIZE, _room(done, limit)), "recheck": LIGHT_SIZE}[kind]
        result = _batch(vault, by[who], kind, size, until=until, capture=False, exclude=frozenset(exclude),
                        daily=info, invocation=invocation)
        state = result.get("state")
        if result.get("manifest"):
            recorded = False         # 판단 근거는 이 계획에 남았다
            batches.append({k: result.get(k) for k in ("manifest", "state", "provider", "selected", "progress",
                                                      "usage", "returncode", "error")}
                           | {"kind": kind, "item_errors": growth_ledger.item_errors(result)})
        if state not in ("busy", "limited"):
            if result.get("sign_in"):
                growth_ops.sign_in_required(vault, who, kind)
            elif not result.get("manifest") and state in ("unavailable", "invalid_command"):
                growth_ops.observe(vault, [("preflight:" + who, who, "plan.preflight_failed")])
            elif result.get("manifest"):
                growth_ops.observe(vault, [("preflight:" + who, who, None)])
        if state == "busy":
            stop = "busy"
        elif state in {"skipped", "capture_pending"}:
            left.discard(kind)
            if kind == "recheck":
                dry = len(batches)
        elif state in {"limited", "unavailable", "invalid_command"}:
            off[who] = state         # 그날은 다른 공급자로 같은 묶음을 다시 띄운다
            if state != "limited":
                errors.append({"provider": who, "state": state,
                               "error": result.get("error") or result.get("violations")})
        elif why := _after_batch(kind, result, done, exclude, streak, errors):
            faults[kind] = why
            left.discard(kind)       # 이 큐만 그날 멈춘다
    _note_day(vault, day, stop, batches, backlog, errors)
    # `done`과 `day_seconds`는 그날 앞선 실행까지 더한 값이다.
    return {"ok": not errors, "state": stop, "day": day, "limit": limit, "done": done, "runner": runner,
            "elapsed_seconds": round(time.monotonic() - started),
            "day_seconds": round(time.monotonic() - started + earlier), "skipped": skipped,
            **({"backlog": True} if backlog else {}), "adjustment": adjustment if fresh else {"at": adjustment["at"], "limit": limit},
            "capture": {"ok": not failed, "appended": sum(1 for c in captured["captures"] if c.get("appended")),
                        "failed": len(failed),
                        "known_errors": sum(1 for c in captured["captures"] if not c["ok"] and not c["new_error"])},
            "item_errors": sum(b["item_errors"] for b in batches), "batches": batches, "errors": errors}
