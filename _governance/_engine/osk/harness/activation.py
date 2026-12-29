"""이 기기에서 실제로 처리한 훅과 첫 대화의 MCP 왕복을 대조한다.

등록은 사용 가능성을, 실행은 사건 처리를 보인다. 다른 앱이나 같은 프로젝트의 병행 대화가
확인을 대신하지 않도록 시작 문맥에 낸 난수는 그 대화의 첫 입력과 종료 사이에만 받는다.
발화 내용은 보존하지 않는다. 비동기 포착은 별도 성공 표식 없이 기존 대화 커서에서 읽는다.
"""
from __future__ import annotations

import functools
import json
import os
import re
import secrets
import time
from typing import NamedTuple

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
    stamps = ("at", "start", "input", "stop", "last_start", "last_input", "last_stop", "mcp", "attempt", "waiting",
              "start_entered", "start_completed", "start_input", "start_timeout")
    return {sid: c for sid, c in chats.items() if isinstance(c, dict) and "at" in c
            and isinstance(c.get("wiring", {}), dict)
            and isinstance(c.get("wiring", {}).get("events", []), list)
            and all(isinstance(k, str) for k in c.get("wiring", {}).get("events", []))
            and isinstance(c.get("inherited_start", False), bool)
            and all(type(c.get(k, 0)) in (int, float) for k in stamps)}


def _latest(chats: dict) -> tuple[str, dict]:
    # 먼저 시작한 확인의 MCP 응답이 늦게 와도 새 시도를 덮지 않는다.
    return max(chats.items(), key=lambda p: (p[1].get("attempt") or p[1].get("mcp", 0), p[1]["at"]))


def _external_hooks(chats: dict, since: float) -> set[str]:
    events = set()
    for row in chats.values():
        wiring = row.get("wiring", {})
        known = wiring.get("events", []) if wiring.get("known") else ()
        for event in base.SCRIPTS:
            at = row.get("last_" + event) or row.get(event)
            if event not in known and at and at >= since:
                events.add(event)
    return events


def recent_external_hooks(vault: Vault, host: str, since: float) -> set[str]:
    """Events seen without a matching user registration at startup. A project or plugin may run them."""
    return _external_hooks(_chats(runs.evidence(vault, host)), since)


def _event(vault: Vault, host: str, sid: str, key: str, change, *, start: bool = False) -> None:
    """대화의 기록은 그 대화의 것이고 키는 시작이 정한다. 도중에 다른 폴더로 옮기면 입력과 종료의
    키만 달라진다. 다른 키로 새로 시작할 때만 기록을 새로 연다."""
    def edit(state):
        chats = _chats(state)
        row = chats.get(sid)
        if row is None or start and row.get("key") != key:
            row = {"key": key}
        now = time.time()
        # 첫 입력이 시작 문맥보다 빨랐다면, 완료 직전의 경고 표만 늦은 --told에 인정한다.
        prior = _warning(state, host, sid) if row.get("start_input") else None
        change(row, now)
        if prior and row.get("start_completed") and not row.get("start_input"):
            row["resolved_start_warning"] = prior.receipt
        row["at"] = now
        chats[sid] = row
        if len(chats) > runs.KEEP:
            recent = sorted(chats, key=lambda k: chats[k]["at"])
            # 같은 Codex 설정을 쓰는 두 앱도 각각 최신 설치 확인을 남긴다.
            apps = (None, *harness.codex.APPS) if host == "codex" else (None,)
            checks = {k: c for k, c in chats.items() if c.get("attempt") or c.get("mcp")}
            if host == "codex":
                # 미분류 확인이 하나면 이미 보존된다. 둘 이상이 경쟁할 때만 늦게 온 전사를 확인한다.
                missing = [k for k, c in checks.items() if not c.get("app")]
                if len(missing) > 1:
                    for k in missing:
                        if app := codex_app(vault, k):
                            checks[k]["app"] = app
            for app in apps:
                group = {k: c for k, c in checks.items() if c.get("app") == app}
                if group:
                    recent.remove(_latest(group)[0])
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


def entered(vault: Vault, host: str, sid: str, key: str, started_at: float, snapshot: dict) -> None:
    """전수 판독이 끝나기 전에 끊겨도 진입과 문맥 출력 완료를 구별할 수 있게 한다."""
    try:
        conversation_state.conversation_key(vault, host, sid)
    except (OSError, ValueError):
        return

    def record(row, now):
        row["start_entered"] = started_at
        row["start_timeout"] = snapshot.get("timeout", 0)
        row.pop("start_completed", None)
        row.pop("start_input", None)
        row.pop("start_memory", None)
        row.pop("inherited_start", None)
        row.pop("resolved_start_warning", None)
        row.pop("nonce", None)
    _event(vault, host, sid, key, record, start=True)


def codex_app(vault: Vault, sid: str) -> str | None:
    """대화 자신의 첫 행으로만 구분한다. 부모 페이지와 CLI 설치 여부는 근거가 아니다."""
    try:
        cursor = conversation_state.state_path(vault, "codex", sid)
        path = conversation_state.load_state(vault, cursor, "codex", sid).get("transcript_path")
        if path:
            meta = harness.codex.session_meta(path)
            if meta.get("id") == sid:
                return harness.codex.app_from_meta(meta)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return None


def started(vault: Vault, host: str, sid: str, key: str, code: str, snapshot: dict) -> None:
    app = codex_app(vault, sid) if host == "codex" else None

    def record(row, now):
        entry = row.get("start_entered") if not row.get("start_completed") else None
        if entry:
            row["start_completed"] = now
            row.pop("start_input", None)
        waiting = row.get("waiting", 0)
        waiting_turn = row.get("waiting_turn")
        if row.get("mcp") and row.get("stop"):
            row["last_start"] = now
            return  # 재개한 대화의 확인 기록은 새 세션 시작이 덮지 않는다.
        attempt = row.get("attempt")
        row.clear()
        row.update(key=key, start=now, nonce=code, waiting=waiting, wiring=snapshot)
        if app:
            row["app"] = app
        if entry:
            row.update(start_entered=entry, start_completed=now)
        if waiting and waiting_turn:
            row["waiting_turn"] = waiting_turn
        if attempt:
            row["attempt"] = attempt
    _event(vault, host, sid, key, record, start=True)


def _aborted_predecessor(vault: Vault, host: str, sid: str, turn: str, path: str | None,
                         last_turn: tuple[str, str | None] | None) -> str | None:
    """Stop을 기다리는 턴의 중단만 인정한다. 파일 확인은 훅 증거 잠금 밖에서 한다."""
    previous = _chats(runs.evidence(vault, host)).get(sid, {}).get("waiting_turn")
    if not previous or previous == turn:
        return None
    if last_turn and last_turn[0] == previous:
        return previous if last_turn[1] == "aborted" else None
    return previous if path and harness.get(host).turn_aborted(path, sid, previous) else None


def prompted(vault: Vault, host: str, sid: str, key: str, count: int, turns: int, requested: bool,
             *, turn_id: str | None = None, transcript_path: str | None = None,
             last_turn: tuple[str, str | None] | None = None) -> float | None:
    """입력을 기록하면서 시작 문맥을 보충할 첫 입력에만 해당 시작 시각을 돌려준다."""
    # 턴 ID를 주는 하네스는 응답 도중 추가 입력에도 같은 ID로 훅을 부르고 Stop은 한 번만 보낸다.
    # 같은 턴의 추가 입력은 새 턴이 아니고(`conversation_capture.tick`) 첫 턴 확인을 무효화하지 않는다.
    turn = turn_id.strip() if isinstance(turn_id, str) else ""
    aborted = _aborted_predecessor(vault, host, sid, turn, transcript_path, last_turn) if turn else None
    inherited = bool(transcript_path and harness.get(host).inherited_start(transcript_path, sid))
    early = None

    def record(row, now):
        nonlocal early
        if inherited and not row.get("start") and not row.get("start_entered"):
            row["inherited_start"] = True
        if row.get("start_entered") and not row.get("start_completed"):
            # Codex는 같은 대화를 재개하거나 압축한 뒤에도 SessionStart를 다시 부른다.
            if not row.get("start_input") and (host == "codex" or (turns == 1 and count == 0)):
                early = row["start_entered"]
            row.setdefault("start_input", now)
        same_turn = bool(turn) and row.get("waiting_turn") == turn
        # 중단된 턴의 대기 한 건만 새 턴으로 교체한다. 실제 Stop이나 포착 성공을 꾸미지 않는다.
        replaces_abort = aborted is not None and row.get("waiting_turn") == aborted
        if not same_turn and not replaces_abort:
            row["waiting"] = row.get("waiting", 0) + 1
        if turn:
            row["waiting_turn"] = turn
        else:
            row.pop("waiting_turn", None)
        if requested and turns == 1:
            row["attempt"] = now
        if "input" not in row:
            row.update(input=now, baseline=count)
            if turns != 1 or count != 0:
                row.pop("nonce", None)
        elif not same_turn and "stop" not in row:
            row.pop("nonce", None)
            row.pop("mcp", None)
        row["last_input"] = now
    _event(vault, host, sid, key, record)
    return early


def note_start_memory(vault: Vault, host: str, sid: str, entered: float) -> None:
    """첫 입력이 실제로 보낸 시작 기억만 그 시도에 묶는다. 시작 훅 완료와는 별개다."""
    def record(state):
        row = _chats(state).get(sid)
        if row and row.get("start_entered") == entered and row.get("start_input"):
            row["start_memory"] = True
    runs.amend(vault, host, record)


def stopped(vault: Vault, host: str, sid: str, key: str) -> None:
    def record(row, now):
        row.update(waiting=0, last_stop=now)
        row.pop("waiting_turn", None)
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
    primary = {sid: row for sid, row in chats.items() if not row.get("inherited_start")}
    pool = primary or chats
    if not pool:
        return {}
    sid, row = _latest(pool)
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


# A self-reported client name is a hint for the user. Never use it as proof of a hook
# round trip, to pick a different app's settings or to issue a setup command.
_CLIENT_HINTS = {"claude-code": "claude", "claude code": "claude", "codex": "codex",
                 "codex-mcp-client": "codex", "kiro": "kiro", "kiro ide": "kiro",
                 "antigravity": "antigravity", "antigravity ide": "antigravity", "opencode": "opencode"}


@functools.lru_cache(maxsize=4)
def _lookup_registration(vault: Vault, host: str, stamp: tuple) -> tuple[set, str]:
    """Cache only the registration summary by file identity and modification time, never live evidence."""
    adapter = harness.get(host)
    servers, hooks, errors = adapter.registrations()
    if errors:
        raise ValueError("Could not read hook settings")
    _, ours = wiring(vault, adapter, servers, hooks)
    blocked = any(h.get("disabled") for h in ours)
    for path in adapter.hook_files() if not ours or blocked else ():
        if setting := adapter.hooks_off(base.read_config(path) or {}):
            return set(), f"{adapter.title} hooks are disabled by {setting}."
    return _registered(adapter, ours), f"{adapter.title} has disabled OSK hooks." if blocked else ""


def _began(chat: dict) -> float:
    return max(chat.get("start_entered", 0), chat.get("last_start", 0), chat.get("start", 0))


def _activity(chat: dict) -> float:
    # A delayed Stop from another chat must not make it the current one.
    return max(_began(chat), chat.get("last_input", 0))


def lookup_notice(vault: Vault, host: str | None, client: str | None, started_at: float, key: str | None) -> dict:
    """Read-only connection check. Search must never count as an overview or verify a nonce."""
    if host == "tools-only" or os.environ.get("OSK_GROWTH_WORKER") == "1":
        return {}
    if not host:
        if client is None:
            return {}
        hint = _CLIENT_HINTS.get(client.strip().casefold())
        action = (f"If using {harness.get(hint).title}, check its MCP registration for --harness {hint}."
                  if hint else "Confirm the app before configuring --harness for a supported host.")
        return {"state": "pending", "how": f"MCP connected. Automatic capture is unverified. {action}"}

    chats = _chats(runs.evidence(vault, host))
    sid, recent = max(((sid, c) for sid, c in chats.items() if not key or c.get("key") == key),
                      key=lambda pair: _activity(pair[1]), default=(None, {}))
    fresh = _activity(recent) >= started_at
    unfinished = recent.get("start_entered") and not recent.get("start_completed")
    gaps = unfinished or any(_gaps({"chats": {"current": recent}}))
    has_start = bool(recent.get("start") or (
        recent.get("inherited_start") and any(c.get("start") for c in chats.values())))
    if client is None:  # Direct Python calls have no MCP session or client settings to check.
        partial = gaps and fresh
        if fresh and has_start and not partial:
            return {}
        status = "partial" if partial else "pending" if recent else "mcp_only"
        return {"state": status, "how": f"Verify Start, Input, Stop and Capture with doctor --harness {host} --verify."}

    adapter = harness.get(host)
    verify = f"Run doctor --harness {host} --verify."
    try:
        files = dict.fromkeys(adapter.hook_files() + adapter.mcp_files())
        stamp = tuple((p, (st := p.stat()).st_mtime_ns, st.st_size, st.st_ino) for p in files if p.is_file())
        registered, blocked = _lookup_registration(vault, host, stamp)
    except (OSError, ValueError, TypeError, KeyError):
        return {"state": "pending", "how": f"Could not check {adapter.title} hook settings. {verify}"}
    if blocked:
        return {"state": "untrusted", "how": f"{blocked} Ask the user to review the settings. {verify}"}
    missing = base.SCRIPTS.keys() - registered
    if missing and not missing.intersection(_external_hooks(chats, time.time() - 86400)):
        names = ", ".join(_EVENTS[k] for k in base.SCRIPTS if k in missing)
        return {"state": "partial" if registered else "mcp_only",
                "how": f"MCP connected. No {names} hook registration found for this vault in "
                       f"{adapter.title} settings. Ask before enabling automatic capture with "
                       f"setup.py --harness {host} --hooks-only --apply. {verify}"}

    if (has_start and recent.get("last_input", 0) >= max(started_at, recent.get("last_start", 0))
            and all(recent.get("last_" + k) or recent.get(k) for k in missing)
            and not gaps):
        return {}
    if missing:
        return {"state": "pending", "how": f"{adapter.title} ran OSK hooks outside its user settings. "
                f"Check for project or plugin hooks before adding any. {verify}"}
    if fresh and gaps and sid:
        # Keep the precise diagnosis available to the agent without putting
        # hook names, commands or suspected timeouts in the chat warning.
        issue = _warning({"chats": {sid: recent}}, host, sid)
        if issue:
            return {"state": "partial", "how": _warning_text(vault, host, issue, scoped=True)}
    tip = {"codex": "Review hook trust in /hooks. ", "kiro": "Check workspace trust. "}.get(host, "")
    return {"state": "partial" if fresh else "pending",
            "how": f"{adapter.title} hooks are registered but automatic capture is unverified. {tip}{verify}"}


def registration(vault: Vault, host: str, source: str | None = None) -> dict:
    """시작할 때 한 번만 읽는다. 입력마다 호스트의 설정 파일을 전부 열지 않는다."""
    adapter = harness.get(host)
    try:
        servers, hooks, errors = adapter.registrations()
        mine, ours = wiring(vault, adapter, servers, hooks)
        snapshot = {"events": sorted(_registered(adapter, ours)), "known": not errors,
                    "mcp": any(not s.get("disabled") for s in mine)}
        matching = [h.get("timeout") for h in ours if h["event"] == adapter.events["start"]
                    and not h.get("disabled") and (not source or source in adapter.fires_on("start", h.get("matcher")))]
        if len(matching) == 1 and type(matching[0]) in (int, float) and matching[0] > 0:
            snapshot["timeout"] = matching[0]
        return snapshot
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _gaps(state: dict, since: float = 0) -> tuple[dict, dict]:
    """누락된 대화와 그 구간만 알림에 묶는다. 다른 대화의 시작·종료는 이 구간을 닫지 않는다."""
    missing_stop, missing_start = {}, {}
    for sid, c in _chats(state).items():
        if c.get("last_input", c.get("input", 0)) < since:
            continue
        if c.get("start_input") and c.get("start_entered"):
            missing_start[sid] = c["start_input"]
        elif c.get("input") and not c.get("start") and not c.get("start_entered") and not c.get("inherited_start"):
            missing_start[sid] = c["input"]
        if not c.get("waiting"):
            continue
        # 종료 등록도 실행도 없는 대화만 첫 입력 뒤부터 경고한다.
        wiring = c.get("wiring", {})
        unregistered = wiring.get("known") and "stop" not in wiring.get("events", [])
        if c["waiting"] >= 2 or (unregistered and not c.get("last_stop")):
            missing_stop[sid] = c.get("last_stop") or c.get("input") or c.get("start")
    return missing_stop, missing_start


def _possible_timeout(row: dict) -> bool:
    limit = row.get("start_timeout", 0)
    # 한참 뒤의 첫 입력은 사용자가 기다린 시간과 구분할 수 없다.
    elapsed = row.get("start_input", 0) - row.get("start_entered", 0)
    return limit > 0 and abs(elapsed - limit) <= min(5, limit * 0.2)


def _history(state: dict) -> dict:
    chats = _chats(state)
    stops, starts = _gaps(state)
    incomplete = [chats[sid] for sid in starts if chats[sid].get("start_input")]
    last = max(chats.values(), key=lambda c: c.get("start_completed", 0), default={})
    duration = last.get("start_completed", 0) - last.get("start_entered", 0)
    affected = starts.keys() | stops.keys()
    return {"missing_start": len(starts) - len(incomplete), "missing_stop": len(stops),
            "incomplete_start": len(incomplete),
            "possible_timeout": sum(map(_possible_timeout, incomplete)),
            "latest_gap_at": max((chats[sid].get("last_input", chats[sid]["at"]) for sid in affected), default=None),
            "last_start_seconds": round(duration, 3) if last.get("start_entered") and duration >= 0 else None}


def _classification(state: dict, row: dict, registered: set, has_mcp: bool, issues: set) -> str:
    if issues & {"untrusted", "modified", "mismatch"}:
        return "untrusted"
    if issues - {"unknown"}:
        return "partial"
    if not has_mcp:
        return "hooks_only" if registered or row else "unused"
    if not row and (not registered or state.get("overview")):
        return "mcp_only"
    original = row.get("wiring", {}).get("events", [])
    # 설치 확인 시에는 그 이후의 누락을, 일반 대화에서는 해당 대화의 누락만 본다.
    gaps = (_gaps(state, row.get("start", 0)) if row.get("attempt") or row.get("mcp")
            else _gaps({"chats": {"current": row}}))
    if any(gaps) or set(original) - registered:
        return "partial"
    if any(k not in registered and not row.get(k) for k in base.SCRIPTS):
        return "partial"
    return "active" if not issues and all(row.get(k) for k in _EVENTS) else "pending"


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


def mcp_attribution(servers: list, name: str) -> bool | None:
    """None means no enabled server. A legacy server may work without identifying its host."""
    enabled = [s for s in servers if not s.get("disabled")]
    return any(s["tokens"][-2:] == ["--harness", name] for s in enabled) if enabled else None


def codex_apps(vault: Vault, adapter, servers: list, hooks: list, trust: dict) -> dict[str, dict]:
    state = runs.evidence(vault, adapter.name)
    groups = {}
    for sid, row in _chats(state).items():
        # 구버전 기록과 시작 당시 전사가 없었던 대화도 확인한다.
        app = row.get("app") or codex_app(vault, sid)
        if app in harness.codex.APPS:
            groups.setdefault(app, {})[sid] = row
    return {app: _assess(vault, adapter, servers, hooks, trust,
                         {"since": state.get("since"), "chats": chats,
                          "overview": any(c.get("mcp") for c in chats.values())})
            for app, chats in groups.items()}


def assess(vault: Vault, adapter, servers: list, hooks: list, trust: dict, *, registration_only: bool = False) -> dict:
    state = {} if registration_only else runs.evidence(vault, adapter.name)
    return _assess(vault, adapter, servers, hooks, trust, state)


def _assess(vault: Vault, adapter, servers: list, hooks: list, trust: dict, state: dict) -> dict:
    name = adapter.name
    row = evidence(vault, name, state)
    # Keep the last proof across ordinary conversations, but do not borrow it for
    # a newer Start whose input hook may never have run.
    if row.get("capture") and row.get("mcp"):
        latest = max(_chats(state).values(), key=_began)
        start = _began(latest)
        if start > row["stop"] and latest.get("last_input", 0) < start:
            unfinished = latest.get("start_entered") and not latest.get("start_completed")
            row = {"start": None if unfinished else start, "wiring": latest.get("wiring", {})}
    registered = _registered(adapter, hooks)
    issues = {issue for h in hooks if (issue := base.hook_issue(h, trust))}
    if name == "codex" and "start" in registered:
        missing, duplicate = adapter.hook_coverage("start", hooks)
        if missing or duplicate:
            issues.add("coverage")
    attributed = mcp_attribution(servers, name)
    status = _classification(state, row, registered, attributed is not None, issues)
    checks = {k: bool(row.get(k)) for k in _EVENTS}
    if row.get("start_input"):
        checks["start"] = False
    if attributed is False:
        checks["mcp"] = False
        if status in ("active", "pending"):
            wrong = any("--harness" in s["tokens"] or "--tools-only" in s["tokens"]
                        for s in servers if not s.get("disabled"))
            status = "partial" if wrong else "pending"
    detail = _detail(checks, status)
    if "unknown" in issues:
        detail += " · Hook trust unverified"
    return {"state": status, "checks": checks, "detail": detail, "trust_unknown": "unknown" in issues,
            "history": _history(state), "mcp_attributed": attributed,
            "applied": state.get("since"), "used": bool(state.get("overview"))}


def _codex_start_hint(vault: Vault, adapter) -> str:
    """Only inspect local settings on missing Start. Input cannot prove the start source or live trust."""
    fallback = "Check SessionStart in /hooks, including fork for side chats."
    try:
        servers, hooks, errors = adapter.registrations()
        if errors:
            return fallback
        _, ours = wiring(vault, adapter, servers, hooks)
        starts = [h for h in ours if h["event"] == adapter.events["start"]]
        if not starts:
            return "No SessionStart registration found for this vault. Check setup.py --harness codex."
        missing, _ = adapter.hook_coverage("start", starts)
        if missing == ["fork"]:
            return "Side chats need a fork matcher. Review setup.py --harness codex to add it."
        if missing:
            return f"SessionStart skips {'|'.join(missing)}. Review setup.py --harness codex."
        for h in starts:
            side = h.get("matcher") == "fork"
            label = "SessionStart (fork)" if side else "SessionStart"
            issue = base.hook_issue(h)
            if issue == "disabled":
                return f"{label} is disabled. Check /hooks."
            if issue == "no_record":
                command = "the side chat command" if side else "the command"
                return f"No local trust record for {label}. Review {command} in /hooks and trust it if correct."
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return fallback


class _Warning(NamedTuple):
    receipt: str
    start: bool
    stop: bool
    no_stop_hook: bool
    no_mcp: bool
    row: dict
    before_timeout: str | None


def _warning(state: dict, host: str, sid: str | None, snapshot: dict | None = None, *,
             supplying_for: float | None = None) -> _Warning | None:
    """같은 누락 구간의 전달 표는 문구나 이후의 설정 변경에 좌우되지 않는다."""
    chats = _chats(state)
    if sid is not None:
        chats = {sid: chats.get(sid, {})}
    stops, starts = _gaps({"chats": chats})
    latest = max(chats.values(), key=lambda c: c.get("at", 0), default={})
    if snapshot is None:
        snapshot = latest.get("wiring") or {}
    elif sid is not None:
        starts = {}  # 지금 출력하는 시작 문맥에는 재개 전의 누락을 싣지 않는다.
    known = snapshot.get("known")
    events = snapshot.get("events", [])
    no_mcp = bool(known and (events or state.get("since")) and not snapshot.get("mcp"))
    if not (stops or starts or no_mcp):
        return None
    no_stop = bool(stops and sid is not None and known and "stop" not in events)
    kind = "activation:" + host
    if sid is not None:
        # Stop 누락이 잠시 더해져도 이미 보인 Start 경고를 반복하지 않는다.
        kind = notices.token(kind, (sid, bool(stops)))
    receipt = notices.token(kind, (state.get("since"), stops, starts, no_stop, no_mcp))
    row = latest if sid is not None else {}
    if supplying_for and row.get("start_entered") == supplying_for:
        row = {**row, "start_memory": True}
    before_timeout = None
    if starts and row.get("start_memory"):
        elapsed = row["last_input"] - row["start_entered"]
        if not 0 <= elapsed < row.get("start_timeout", 0) or _possible_timeout(row):
            # 같은 누락 구간에서 뒤늦게 생긴 시간 초과만 한 번 더 알린다.
            before_timeout = receipt
            receipt = notices.token(kind, (receipt, "startup_timeout"))
    return _Warning(receipt, bool(starts), bool(stops), no_stop, no_mcp, row, before_timeout)


def _warning_text(vault: Vault, host: str, issue: _Warning, scoped: bool) -> str:
    adapter = harness.get(host)
    why = []
    if issue.no_stop_hook:
        why.append(f"No Stop hook was registered at startup. Reply capture may be delayed. Check setup.py --harness {host}.")
    elif issue.stop:
        why.append("No Stop record for the previous turn. Its reply may still need to be captured.")
    if issue.start:
        row = issue.row
        if row.get("start_input") and row.get("start_entered"):
            why.append("SessionStart began but completion is unconfirmed.")
            if _possible_timeout(row):
                elapsed = row["start_input"] - row["start_entered"]
                why.append(f"Possible timeout ({elapsed:.1f}s until input, {row['start_timeout']:g}s limit).")
            if not row.get("start_memory"):
                why.append("Startup memory may be missing. Open a new chat to retry loading memory.")
        else:
            why.append("OSK received input without a SessionStart record. Startup memory may be missing.")
            if scoped and host == "codex":
                why.append(_codex_start_hint(vault, adapter))
    if issue.no_mcp:
        why.append("MCP tool registration not found. OSK tools may be unavailable.")
    scope = " in this chat" if scoped else ""
    return f"[osk partially active] {adapter.title}{scope} — {' '.join(why)}"


def warning(vault: Vault, host: str, snapshot: dict | None = None, *, sid: str | None = None,
            brief: bool = False, supplying_for: float | None = None) -> tuple[str, str]:
    issue = _warning(runs.evidence(vault, host), host, sid, snapshot, supplying_for=supplying_for)
    if not issue or (sid is not None and notices.delivered(vault, issue.receipt)):
        return "", ""
    if brief:
        # 첫 입력이 기억을 직접 실었어도 시간 초과와 다른 누락은 그대로 알린다.
        impacts = []
        if issue.before_timeout:
            impacts.append("session startup is still unconfirmed")
        elif issue.start and not issue.row.get("start_memory"):
            impacts.append("saved memory may not have loaded")
        if not issue.before_timeout or not notices.delivered(vault, issue.before_timeout):
            if issue.stop:
                impacts.append("some replies may not be saved yet")
            if issue.no_mcp:
                impacts.append("access to OSK may be limited")
        if not impacts:
            return "", ""
        return issue.receipt, (notices.WARNING + f"{harness.get(host).title} in this chat — "
                               + ", ".join(impacts) + ". Ask “Show OSK app status”.")
    return issue.receipt, _warning_text(vault, host, issue, sid is not None)


def warning_status(vault: Vault, host: str, said: str) -> str:
    """현재 누락 구간과, 늦게 끝난 시작 훅이 이미 해소한 경고를 구별한다."""
    state = runs.evidence(vault, host)
    kind = "activation:" + host
    prefix = said.rpartition(":")[0]
    if prefix == kind:
        issue = _warning(state, host, None)
    else:
        chats = _chats(state)
        sid = next((s for s in chats if any(notices.token(kind, (s, stop)) == prefix
                                            for stop in (False, True))), None)
        if sid is None:
            return "stale"
        issue = _warning(state, host, sid)
        if not issue and chats[sid].get("resolved_start_warning") == said:
            return "already_resolved"
    return "current" if issue and issue.receipt == said else "stale"


def surface(vault: Vault, host: str | None, started_at: float, key: str | None, code: str | None,
            client: str | None = None) -> dict:
    if os.environ.get("OSK_GROWTH_WORKER") == "1":
        return {}
    if host == "tools-only":
        return {"activation": {"state": "mcp_only", "how": "Only tools are registered. For automatic capture, install and verify the hooks for each app."}}
    if host and called(vault, host, key, code):
        return {"activation": {"state": "pending",
                               "how": f"MCP verified. After the response ends, run doctor --harness {host} "
                                      "--verify to check capture."}}
    if host and code:
        return {"activation": {"state": "partial", "how": "The verification call does not match this app’s first input. Try again in a new conversation."}}
    notice = lookup_notice(vault, host, client, started_at, key)
    return {"activation": notice} if notice else {}
