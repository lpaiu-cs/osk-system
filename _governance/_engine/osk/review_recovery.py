"""기기에만 있는 지난 대화 한 건의 복구 기회 (Mechanism §9-3, §9-4).

Stop의 분리 작업이 원래 대화의 결과를 적고 잠금을 놓은 뒤에만 부른다. 사용자 입력
경로에서는 대기열을 읽거나 구독을 조회하지 않는다. 다른 기기의 성공은 이 기기의
대기 작업이나 예산을 바꾸지 않는다.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import time

from . import conversation_capture, conversation_state, core, growth, integration, transcripts, worker_usage
from ._portalock import lock_exclusive, unlock
from .vault import Vault

DAY = 24 * 3600
SCAN_INTERVAL = 3600
# Pre-#619 cursor format. Unknown off reasons, and an explicit off, stay off.
_LEGACY_DESKTOP = ("a CLI fork cannot reproduce the tool definitions Codex Desktop sends first, "
                   "so it would recompute the whole parent context")


def _path(vault: Vault) -> Path:
    suffix = hashlib.sha256(str(vault.root.resolve()).encode()).hexdigest()[:16]
    # Outside Git the helper always returns *.lock. Never replace the locked inode.
    return core.local_lock_path(f"osk-review-recovery-{suffix}.lock", vault.root).with_suffix(".json")


def _read(path: Path) -> dict:
    try:
        return json.loads(core.read_shared(path))
    except FileNotFoundError:
        return {}


def _save(path: Path, state: dict, status: str) -> str:
    state["state"] = status
    core.atomic_write(path, json.dumps(state, sort_keys=True).encode())
    return status


def status(vault: Vault) -> dict:
    """Report the local decision without exposing conversation IDs or retry keys."""
    state = _read(_path(vault))
    return {"state": state.get("state", "not_checked"), "harness": state.get("harness"),
            "checked_at": state.get("checked_at"), "attempted_at": state.get("attempt"),
            "delayed": sum(v["until"] > time.time() for v in state.get("delays", {}).values())}


def _priority(s: dict) -> int | None:
    route = s.get("response_growth_route") or s.get("response_growth_probe") or {}
    if route.get("mode") == "off":
        return 0 if route.get("reason") == _LEGACY_DESKTOP else None
    growth_state = s.get("response_growth") or {}
    stop = s.get("response_growth_stop") or {}
    if (route.get("mode") == "foreground" or growth_state.get("failed")
            or stop.get("state") in ("blocked", "unavailable")):
        return 0
    if s["reviews"] and s["reviews"][-1].get("outcome") == "deferred":
        return 1
    return 2


def _recent(states: list[dict], now: float) -> bool:
    for s in states:
        if s.get("excluded"):
            continue
        for review in reversed(s["reviews"]):
            if review.get("outcome") != "deferred" and review.get("at"):
                if now - datetime.fromisoformat(review["at"]).timestamp() < DAY:
                    return True
                break
    return False


def _pick(vault: Vault, states: list[dict], source: dict, delays: dict, now: float) -> dict | None:
    """One provider, oldest eligible first within each priority. No dialogue goes into the clock."""
    choices = []
    for s in states:
        host, sid = s["harness"], s["conversation_id"]
        if (host != source["harness"] or sid == source["conversation_id"] or not s["session"]
                or s.get("excluded") or s["capture_error"] or s["capture_pending"]):
            continue
        priority = _priority(s)
        first = integration.recovery_first_ref(s)
        if priority is None or not first:
            continue
        key = core.sha256_bytes(json.dumps([host, sid, first]).encode())
        if delays.get(key, {}).get("until", 0) > now:
            continue
        try:
            path = conversation_capture.overdue_source(vault, s)
            if not path:
                continue
            when = conversation_capture.turn_at(s, path)
            if when is None:
                when = transcripts.changed_at(path, host, sid)
        except (OSError, ValueError):
            continue  # This transcript moved or became unreadable during selection.
        target = {"harness": host, "conversation_id": sid, "first": first, "key": key}
        choices.append(((priority, when, key), target))
    return min(choices, key=lambda pair: pair[0])[1] if choices else None


def _run(vault: Vault, path: Path, source: dict, completed: bool, prepare, enabled) -> str:
    now = time.time()
    state = _read(path)
    if "attempt" in state and now - state["attempt"] < DAY:
        return "budget"
    host = source["harness"]
    scans = state.setdefault("scan_after", {})
    if not completed and now < scans.get(host, 0):
        return "throttled"
    # Bound scans even if a preflight fails, and retain only recent stalled ranges.
    scans[host] = now + SCAN_INTERVAL
    state.update(checked_at=now, harness=host)
    delays = {k: v for k, v in state.get("delays", {}).items() if v["until"] + 7 * DAY > now}
    state["delays"] = delays
    states = conversation_state.inventory(vault)
    if not completed and _recent(states, now):
        return _save(path, state, "recent")
    target = _pick(vault, states, source, delays, now)
    if not target:
        return _save(path, state, "empty")
    _save(path, state, "checking")
    try:
        command, env = prepare()
        reason, _ = worker_usage.pause_reason(vault, host, command, extra=True)
    except (ValueError, OSError, subprocess.SubprocessError):
        return _save(path, state, "unavailable")
    if reason or not enabled():
        return _save(path, state, reason or "disabled")

    # Reserve before launch, including across a crash. Only a refusal known to
    # precede model work can give the slot back. Another user Stop never waits.
    key = target["key"]
    previous = state.get("attempt")
    state["attempt"] = time.time()
    _save(path, state, "reserved")
    result = growth.run(vault, command, limit=1, scope_job=target, worker_env=env, invocation="recovery")
    if result.get("state") in ("busy", "stale", "blocked", "invalid_command"):
        state.pop("attempt")
        if previous is not None:
            state["attempt"] = previous
        if result["state"] == "stale":
            delays[key] = {"failures": 0, "until": time.time() + SCAN_INTERVAL}
    elif result.get("ok") and result.get("scope_outcomes"):
        delays.pop(key, None)
    else:
        failures = min(3, delays.get(key, {}).get("failures", 0) + 1)
        delays[key] = {"failures": failures, "until": time.time() + min(7, 2 ** failures) * DAY}
    return _save(path, state, result["state"])


def consider(vault: Vault, source: dict, completed: bool, prepare, enabled) -> str:
    """One local attempt per rolling 24 hours, independent of daily and Stop clocks."""
    if source["harness"] not in worker_usage.PROVIDERS or not enabled():
        return "disabled"
    path = _path(vault)
    with path.with_suffix(".lock").open("a+b") as lock:
        try:
            lock_exclusive(lock, blocking=False)
        except (BlockingIOError, PermissionError):
            return "busy"
        try:
            return _run(vault, path, source, completed, prepare, enabled)
        finally:
            unlock(lock)
