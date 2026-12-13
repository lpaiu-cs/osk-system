"""이 기기에서 실제로 처리한 훅과 첫 대화의 MCP 왕복을 대조한다.

등록은 사용 가능성을, 실행은 사건 처리를 보인다. 다른 앱이나 같은 프로젝트의 병행 대화가
확인을 대신하지 않도록 시작 문맥에 낸 난수는 그 대화의 첫 입력과 종료 사이에만 받는다.
발화 내용은 보존하지 않는다. 비동기 포착은 별도 성공 표식 없이 기존 대화 커서에서 읽는다.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time

from .. import conversation_state, harness, notices
from ..vault import Vault
from . import base, runs

CHECK_PROMPT = "Verify OSK activation"
LEGACY_CHECK_PROMPT = "osk 활성화 확인"
_EVENTS = {"start": "Start", "input": "Input", "stop": "Stop", "capture": "Capture", "mcp": "MCP"}
_PROOF = re.compile(r"(.+)#osk-check-([a-f0-9]{24})")


def applied(vault: Vault, host: str) -> bool:
    """이 앱의 등록이 실제로 바뀐 시각. 이전 대화가 새 설치를 증명하지 못한다."""
    def reset(state):
        state.clear()
        state["since"] = time.time()
    return runs.amend(vault, host, reset)


def _chats(state: dict) -> dict:
    chats = state.get("chats")
    if not isinstance(chats, dict):
        return {}
    stamps = ("at", "start", "input", "stop", "last_input", "last_stop", "mcp", "attempt", "waiting")
    return {sid: c for sid, c in chats.items() if isinstance(c, dict) and "at" in c
            and isinstance(c.get("wiring", {}), dict)
            and isinstance(c.get("wiring", {}).get("events", []), list)
            and all(isinstance(k, str) for k in c.get("wiring", {}).get("events", []))
            and all(type(c.get(k, 0)) in (int, float) for k in stamps)}


def _latest(chats: dict) -> tuple[str, dict]:
    # 먼저 시작한 확인의 MCP 응답이 늦게 와도 새 시도를 덮지 않는다.
    return max(chats.items(), key=lambda p: (p[1].get("attempt") or p[1].get("mcp", 0), p[1]["at"]))


def _event(vault: Vault, host: str, sid: str, key: str, change) -> None:
    def edit(state):
        chats = _chats(state)
        row = chats.get(sid, {})
        if row.get("key") != key:
            row = {"key": key}
        now = time.time()
        change(row, now)
        row["at"] = now
        chats[sid] = row
        if len(chats) > runs.KEEP:
            recent = sorted(chats, key=lambda k: chats[k]["at"])
            latest, check = _latest(chats)
            if check.get("attempt") or check.get("mcp"):
                recent.remove(latest)  # 최근 설치 확인 한 건은 일반 대화 보존 한도 밖이다.
            for old in recent[:-runs.KEEP]:
                del chats[old]
        state["chats"] = chats
    runs.amend(vault, host, edit)


def challenge(key: str) -> tuple[str, str]:
    code = secrets.token_hex(12)
    check = json.dumps(f"{key}#osk-check-{code}", ensure_ascii=False)
    return code, (f"[osk installation check] If the first message contains “{CHECK_PROMPT}” (case-insensitive) "
                  f"or “{LEGACY_CHECK_PROMPT}”, call "
                  f"`overview(session={check})` once. Use this check value only for that call.")


def started(vault: Vault, host: str, sid: str, key: str, code: str, snapshot: dict) -> None:
    def record(row, now):
        waiting = row.get("waiting", 0)
        if row.get("mcp") and row.get("stop"):
            return  # 재개한 대화의 확인 기록은 새 세션 시작이 덮지 않는다.
        attempt = row.get("attempt")
        row.clear()
        row.update(key=key, start=now, nonce=code, waiting=waiting, wiring=snapshot)
        if attempt:
            row["attempt"] = attempt
    _event(vault, host, sid, key, record)


def prompted(vault: Vault, host: str, sid: str, key: str, count: int, turns: int, requested: bool) -> None:
    def record(row, now):
        row["waiting"] = row.get("waiting", 0) + 1
        if requested and turns == 1:
            row["attempt"] = now
        if "input" not in row:
            row.update(input=now, baseline=count)
            if turns != 1 or count != 0:
                row.pop("nonce", None)
        elif "stop" not in row:
            row.pop("nonce", None)
            row.pop("mcp", None)
        row["last_input"] = now
    _event(vault, host, sid, key, record)


def stopped(vault: Vault, host: str, sid: str, key: str) -> None:
    def record(row, now):
        row.update(waiting=0, last_stop=now)
        row.pop("nonce", None)
        if "input" in row:
            row.setdefault("stop", now)
    _event(vault, host, sid, key, record)


def split(session: str | None) -> tuple[str | None, str | None]:
    """확인용 접미사는 도구 입구에서만 풀고, 일반 프로젝트 키를 결속 조회에 넘긴다."""
    match = _PROOF.fullmatch(session or "")
    return match.groups() if match else (session, None)


def called(vault: Vault, host: str, key: str | None, code: str | None) -> bool:
    """같은 호스트·프로젝트의 성공한 overview만 첫 입력과 연결한다."""
    matched = []
    def record(state):
        now = time.time()
        state["overview"] = now
        if code:
            for row in _chats(state).values():
                if (row.get("nonce") == code and row.get("key") == key and row.get("start")
                        and row.get("input") and not row.get("stop")):
                    row.update(mcp=now)
                    row.pop("nonce")
                    matched.append(True)
                    return
    return runs.amend(vault, host, record) and bool(matched)


def _captured(vault: Vault, name: str, sid: str, row: dict) -> bool:
    if "stop" not in row or type(row.get("baseline")) is not int:
        return False
    try:
        path = conversation_state.state_path(vault, name, sid)
        chat = conversation_state.load_state(vault, path, name, sid)
        if chat.get("capture_error") or chat.get("excluded"):
            return False
        if chat.get("capture_pending") and chat["prompt_count"] <= 1:
            return False
        i = row["baseline"]
        return (chat["session"] == row.get("key") and 0 <= i < len(chat["rounds"])
                and chat["rounds"][i]["completion"] == "completed")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def evidence(vault: Vault, name: str, state: dict) -> dict:
    """확인용 호출이 있었으면 해당 대화를 택한다. 가장 최근의 미완료 확인도 옛 성공보다 우선한다."""
    chats = _chats(state)
    if not chats:
        return {}
    sid, row = _latest(chats)
    return {**row, "capture": _captured(vault, name, sid, row)}


def wiring(vault: Vault, adapter, servers: list, hooks: list) -> tuple[list, list]:
    engine = base.engine_dir(vault)
    mine = [s for s in servers if base.mentions(s["tokens"], engine / "mcp_server.py")]
    ours = [h for event, script in base.SCRIPTS.items() for h in hooks
            if h["event"] == adapter.events[event]
            and base.mentions(h["tokens"], engine / "scripts" / "hooks" / script)]
    return mine, ours


def _registered(adapter, hooks: list) -> set:
    return {k for k, event in adapter.events.items() if any(h["event"] == event for h in hooks)}


def registration(vault: Vault, host: str) -> dict:
    """시작할 때 한 번만 읽는다. 입력마다 호스트의 설정 파일을 전부 열지 않는다."""
    adapter = harness.get(host)
    try:
        servers, hooks, errors = adapter.registrations()
        mine, ours = wiring(vault, adapter, servers, hooks)
        return {"events": sorted(_registered(adapter, ours)), "known": not errors,
                "mcp": any(not s.get("disabled") for s in mine)}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _gaps(state: dict, since: float = 0) -> tuple[dict, dict]:
    """누락된 대화와 그 구간만 알림에 묶는다. 다른 대화의 시작·종료는 이 구간을 닫지 않는다."""
    missing_stop, missing_start = {}, {}
    for sid, c in _chats(state).items():
        if c.get("last_input", c.get("input", 0)) < since:
            continue
        if c.get("input") and not c.get("start"):
            missing_start[sid] = c["input"]
        if not c.get("waiting"):
            continue
        # 종료 등록도 실행도 없는 대화만 첫 입력 뒤부터 경고한다.
        wiring = c.get("wiring", {})
        unregistered = wiring.get("known") and "stop" not in wiring.get("events", [])
        if c["waiting"] >= 2 or (unregistered and not c.get("last_stop")):
            missing_stop[sid] = c.get("last_stop") or c.get("input") or c.get("start")
    return missing_stop, missing_start


def _classification(state: dict, row: dict, registered: set, has_mcp: bool, untrusted: bool) -> str:
    if untrusted:
        return "untrusted"
    if not has_mcp:
        return "hooks_only" if registered or row else "unused"
    if not row and (not registered or state.get("overview")):
        return "mcp_only"
    original = row.get("wiring", {}).get("events", [])
    # 이전 대화의 경고는 남기되 새 설치 확인을 시작한 뒤 발생한 누락만 검증에 반영한다.
    since = row.get("start", 0) if row.get("attempt") or row.get("mcp") else 0
    if any(_gaps(state, since)) or set(original) - registered:
        return "partial"
    if any(k not in registered and not row.get(k) for k in base.SCRIPTS):
        return "partial"
    return "active" if all(row.get(k) for k in _EVENTS) else "pending"


def _detail(checks: dict, status: str) -> str:
    if status == "active":
        return "Activation verified"
    parts = []
    for ok, label in ((True, " verified"), (False, " unverified")):
        events = "·".join(_EVENTS[k] for k in base.SCRIPTS if checks[k] == ok)
        if events:
            parts.append(events + label)
    parts.extend(_EVENTS[k] + (" verified" if checks[k] else " unverified") for k in ("capture", "mcp"))
    if status == "partial":
        parts.append("Recent hook execution or current registration is incomplete")
    if status == "pending":
        parts.insert(0, "Awaiting verification")
    return " · ".join(parts)


def assess(vault: Vault, adapter, servers: list, hooks: list, trust: dict) -> dict:
    name = adapter.name
    state = runs.evidence(vault, name)
    row = evidence(vault, name, state)
    registered = _registered(adapter, hooks)
    blocked = any(h.get("disabled") or trust.get(h["event"]) is False for h in hooks)
    for h in hooks:
        if h["event"] not in trust and adapter.trusted(h["file"], h["event"], h["group"], h["index"]) is False:
            blocked = True
    enabled = [s for s in servers if not s.get("disabled")]
    status = _classification(state, row, registered, bool(enabled), blocked)
    checks = {k: bool(row.get(k)) for k in _EVENTS}
    if enabled and not any(s["tokens"][-2:] == ["--harness", name] for s in enabled):
        checks["mcp"] = False
        if status in ("active", "pending"):
            status = "partial"
    return {"state": status, "checks": checks, "detail": _detail(checks, status),
            "applied": state.get("since"), "used": bool(state.get("overview"))}


def warning(vault: Vault, host: str, snapshot: dict | None = None) -> tuple[str, str]:
    """훅에서는 실행 기록과 MCP 등록만 본다. 진단 명령이나 앱 서버는 띄우지 않는다."""
    state = runs.evidence(vault, host)
    adapter = harness.get(host)
    missing_stop, missing_start = _gaps(state)
    if snapshot is None:
        latest = max(_chats(state).values(), key=lambda c: c["at"], default={})
        snapshot = latest.get("wiring") or {}
    why = []
    if missing_stop:
        why.append("Another input arrived without a Stop hook")
    if missing_start:
        why.append("Input was processed without a Start hook")
    if snapshot.get("known") and (snapshot.get("events") or state.get("since")) and not snapshot.get("mcp"):
        why.append("MCP tool registration not found")
    if not why:
        return "", ""
    token = notices.token("activation:" + host, (state.get("since"), missing_stop, missing_start, why))
    return token, f"[osk partially active] {adapter.title} — {', '.join(why)}. Ask “Check OSK” to investigate."


def surface(vault: Vault, host: str | None, started_at: float, key: str | None, code: str | None) -> dict:
    if os.environ.get("OSK_GROWTH_WORKER") == "1" or not host:
        return {}
    if host == "tools-only":
        return {"activation": {"state": "mcp_only", "how": "Only tools are registered. For automatic capture, install and verify the hooks for each app."}}
    verified = called(vault, host, key, code)
    state = runs.evidence(vault, host)
    chats = _chats(state)
    recent = [c for c in chats.values() if not key or c.get("key") == key]
    fresh = any(c.get("start") and max(c["start"], c.get("last_input", 0)) >= started_at for c in recent)
    if verified:
        return {"activation": {"state": "pending",
                               "how": f"MCP verified. After the response ends, run doctor --harness {host} "
                                      "--verify to check capture."}}
    if code:
        return {"activation": {"state": "partial", "how": "The verification call does not match this app’s first input. Try again in a new conversation."}}
    partial = any(_gaps(state))
    if not fresh or partial:
        status = "partial" if partial else "pending" if recent else "mcp_only"
        return {"activation": {"state": status, "how": f"Verify Start, Input, Stop and Capture with doctor --harness {host} --verify."}}
    return {}
