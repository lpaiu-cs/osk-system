"""osk.health_check — vault 점검의 지난 결과를 이 기기에 두고, 실패가 있으면 세션 시작에 알린다.

구현 근거: 시행령 §11(검증기), Mechanism §6-1 2항(세션 훅이 띄우는 분리 작업이 하루 한 번 잰다).

검증기의 실패는 누가 `validate`나 `doctor --vault`를 돌려야만 보인다. 켜진 규칙의 위반이 한 달 넘게 쌓여도
아무도 몰랐던 까닭이다(2026-11, 근거 절). 여기서 하는 일은 셋이다.

1. 훅의 분리 작업이 하루 한 번 점검을 다시 잰다(`refresh`). 규칙을 자동으로 켤지 재는 그 작업이다.
2. 점검을 잰 쪽이 결과를 이 기기에 남긴다(`record`) — 하루 한 번의 점검과 `doctor --vault`.
3. 지난 결과에 실패가 있으면 세션 시작과 `overview`가 한 줄로 알린다(`session_notice`·`surface`).

알림은 지난 결과만 읽는다 — 세션 시작은 검증을 기다리지 않는다. 고친 뒤 `doctor --vault`로 확인하면 그
결과가 새로 남아 알림이 그 자리에서 사라진다. 에이전트 문맥에는 실패가 있는 동안 세션마다 싣는다. 사용자
화면에는 새 종류의 문제가 생기거나 검증 실패가 늘었을 때에만 띄운다(`_news`) — 당장 고칠 수 없는 실패나 날마다
달라지는 대기 건수를 사람에게 되풀이하지 않는다.

기록은 기기 로컬이고 작업 트리마다 따로다. 고치는 일은 여기서 하지 않는다.

기록을 고쳐 쓰는 곳은 이 모듈뿐이고, 읽고 고쳐 쓰는 동안 잠금을 쥔다 — 하루 한 번의 점검은 십여 초가 걸리고
그 사이 다른 세션이 `doctor --vault`로 새 결과를 남길 수 있다. 결과는 **재기 시작한 시각**으로 가린다: 더
늦게 시작한 점검의 결과가 이미 있으면 먼저 시작해 늦게 끝난 결과는 버린다. 사용자에게 알렸다는 기록은
**실제로 전한 실패**를 적는다 — 알림을 만든 뒤 결과가 바뀌었으면 새 실패는 아직 알리지 않은 것이다.

사용자 화면이 없는 호스트는 에이전트가 사용자에게 전한다. 문맥에 지시가 실렸다는 것은 전했다는 것이 아니므로,
그런 호스트에서는 에이전트가 전한 뒤 `doctor --told <표>`로 적어야 지시가 멈춘다(새 릴리스 알림의 `--ack`과
같다). 표는 그 알림이 전한 실패의 지문이다.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime
from pathlib import Path

from . import conversation_state, core, evidence, health_keys, notices, update_health, usage_health
from .vault import Vault

EVERY = 24 * 3600       # 하루 한 번 잰다 — 검증은 노드 2천여 개에 9초다
RETRY = 3600            # 재러 갔다가 결과를 남기지 못한 점검을 다시 재기까지


def _path(vault: Vault) -> Path:
    # worktree들은 git 디렉터리를 나눠 쓰지만 노드는 저마다다 — 결과도 작업 트리마다 둔다(`validate.auto_activate`)
    key = hashlib.sha256(str(vault.root).encode("utf-8")).hexdigest()[:16]
    # Git이 없는 vault에서는 `local_lock_path`가 `.lock`으로 끝나는 이름을 준다 — 기록과 그 잠금이 한 파일이 되지
    # 않게 확장자를 정한다(`conversation_state.state_path`와 같다). 잠금은 같은 이름의 `.lock`이다.
    return core.local_lock_path(f"osk-health-{key}.json", vault.root).with_suffix(".json")


def _read(vault: Vault) -> dict:
    try:
        data = json.loads(_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    # A broken device-local cache must not interrupt SessionStart or overview.
    # Discard it so the next detached check can replace it, including old receipts.
    if not isinstance(data, dict):
        return {}
    for key in ("at", "asked", "error_at"):
        if key in data and (type(data[key]) not in (int, float) or not 0 <= data[key] < 253402214400):
            return {}
    for counts in (data.get("failures", {}), data.get("told", {})):
        if not isinstance(counts, dict) or not all(type(n) is int and n >= 0 for n in counts.values()):
            return {}
    usage = data.get("usage", {})
    if not isinstance(usage, dict) or not isinstance(usage.get("alerts", {}), dict):
        return {}
    for item in usage.get("alerts", {}).values():
        if (not isinstance(item, dict) or item.get("priority") not in ("urgent", "attention")
                or type(item.get("count")) is not int or item["count"] < 1):
            return {}
    return data


def _write(vault: Vault, state: dict) -> None:
    core.atomic_write(_path(vault), json.dumps(state, ensure_ascii=False).encode("utf-8"))


def record(vault: Vault, verdict: str, failures: dict[str, int], started: float | None = None,
           *, usage: dict | None = None) -> bool:
    """점검을 잰 쪽이 결과를 남긴다 — 검증기의 verdict와 실패한 검사마다의 건수. `started`는 그 점검을 재기
    시작한 시각이다. 더 늦게 시작한 점검의 결과가 이미 남아 있으면 남기지 않고 False다 — 먼저 시작해 늦게
    끝난 결과가 새 결과를 덮지 않는다. 사용자에게 무엇을 알렸는지(`told`)는 문제가 이어지는 동안만 둔다.
    풀린 문제는 지우고 줄어든 검증 실패는 그 수로 낮춘다 — 다시 생기거나 다시 늘면 새 소식이다. 이번에 재지 못한
    사용 경고는 풀린 것이 아니므로 그대로 둔다."""
    started = time.time() if started is None else started
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        if isinstance(state.get("at"), (int, float)) and state["at"] > started:
            return False
        result = {**state, "at": started, "verdict": verdict, "usage": usage or {},
                  "failures": {name: n for name, n in sorted(failures.items()) if n}}
        if result.get("error_at", 0) <= started:
            result.pop("error_at", None)
        issues, unseen = _issues(result), {"usage/" + name for name in usage_health.unseen(result["usage"])}
        result["told"] = {name: min(n, issues.get(name, n)) for name, n in state.get("told", {}).items()
                          if name in issues or name in unseen}
        _write(vault, result)
    return True


def due(state: dict, now: float | None = None) -> bool:
    """다시 잴 때인가 — 지난 점검이 없거나 하루를 넘겼다. 재러 갔는데 결과가 남지 않았으면 한 시간 뒤다."""
    now = time.time() if now is None else now
    at, asked = state.get("at"), state.get("asked")
    if isinstance(asked, (int, float)) and not (isinstance(at, (int, float)) and at >= asked):
        return not 0 <= now - asked < RETRY
    return not (isinstance(at, (int, float)) and 0 <= now - at < EVERY)


def refresh(vault: Vault, now: float | None = None) -> bool:
    """지난 점검이 낡았으면 다시 재고 결과를 남긴다 — 훅의 분리 작업이 부른다. 쟀으면 True다. 재는 것은 이
    vault에 설치된 엔진의 `doctor --health full`이다(`update_health.measure`) — 검증기는 표면의 도구 목록을
    받아야 하고, 그것은 표면에서 시작한 프로세스만 안다. 실패한 시각은 남기고 한 시간 뒤에 다시 잰다."""
    now = time.time() if now is None else now
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        if not due(state, now):
            return False
        _write(vault, {**state, "asked": now})      # 먼저 적어 겹친 작업이 다시 재지 않게 한다
    rep = update_health.measure(vault, migrations=True)         # 잠금 밖에서 이행까지 센다
    if "error" in rep:
        with conversation_state.locked_path(_path(vault)):
            latest = _read(vault)
            if latest.get("asked") == now and latest.get("at", 0) < now:
                _write(vault, {**latest, "error_at": now})
        return False
    usage = collect(vault, now, rep["migrations"], rep.get("migrations_unread", {}))
    return record(vault, rep["verdict"], {name: len(errs) for name, errs in rep["failures"].items()},
                  now, usage=usage)


def collect(vault: Vault, now: float, migrations: dict, unread: dict, *, queue=None) -> dict:
    return usage_health.collect(vault, now, _read(vault).get("usage") or {}, migrations, unread, queue=queue)


def status(vault: Vault, now: float | None = None) -> dict:
    """Freshness of the device-local measurement, independent of validation verdict."""
    return _status(_read(vault), time.time() if now is None else now)


def _status(state: dict, now: float) -> dict:
    at, asked = state.get("at"), state.get("asked")
    if asked is not None and (at is None or asked > at):
        phase = "running" if state.get("error_at") != asked and 0 <= now - asked < RETRY else "failed"
    elif not isinstance(at, (int, float)):
        phase = "unmeasured"
    else:
        phase = "current" if 0 <= now - at < EVERY else "stale"
    return {"state": phase, "at": at, "verdict": state.get("verdict"), "failed_at": state.get("error_at")}


def _issues(state: dict) -> dict:
    # Keep legacy validator-only receipts identical. A change in either class of
    # issue needs a new receipt. Health measurements contain no conversation text.
    failures = state.get("failures") if state.get("verdict") == "FAIL" else {}
    issues = dict(failures) if isinstance(failures, dict) else {}
    # A waiting count moves every day. Whether one is open is the issue, not how many. Nor is setting up
    # the daily run, which only changes the words of the same wait.
    for name, item in (state.get("usage") or {}).get("alerts", {}).items():
        kind = usage_health.IDLE if name == usage_health.IDLE_NO_LOG else name
        issues["usage/" + kind] = item["count"] if name in usage_health.EACH else 1
    if "error_at" in state:
        issues["usage/Latest health check failed"] = 1
    return issues


def _news(state: dict, issues: dict) -> bool:
    """사용자에게 알릴 것이 생겼는가 — 새 종류의 문제나 늘어난 검증 실패. 그대로이거나 줄어든 것은 이미 들었다."""
    told = state.get("told", {})
    return any(n > told.get(name, 0) for name, n in issues.items())


def _failing(vault: Vault) -> dict | None:
    """알릴 실패 — 지난 점검이 실패였으면 그 기록, 아니면 None."""
    state = _read(vault)
    return state if _issues(state) else None


# Keep stored names intact for the --told token, including reports written before the update.
def _said(state: dict) -> tuple[str, str]:
    """(실패의 요약, 잰 때) — `Evidence section: 33, Node contract: 2` · `12-06 09:10`."""
    counts = {}
    for name, n in state.get("failures", {}).items():
        label = health_keys.CHECK_NAMES.get(name, name)
        if label not in health_keys.CHECK_NAMES.values():
            label = "Other validation issues"
        counts[label] = counts.get(label, 0) + n
    parts = ", ".join(f"{label}: {n}" for label, n in counts.items())
    when = datetime.fromtimestamp(state.get("at", state.get("error_at", 0)), core.KST).strftime("%m-%d %H:%M")
    return parts, when


def token(failures: dict) -> str:
    """실패의 지문 — 에이전트가 사용자에게 전한 알림이 어느 결과의 것인지 가린다."""
    return hashlib.sha256(json.dumps(sorted(failures.items()), ensure_ascii=False).encode("utf-8")).hexdigest()[:10]


def _fix_hint(failures: dict, *, compact: bool = False) -> str:
    """실패 항목에 맞는 우선 조치 안내 — 구형 3칸 이행 잔재에 `--repair`를 오안내하지 않는다(#491 Step 4)."""
    names = {health_keys.CHECK_NAMES.get(name, name) for name in failures}
    has_legacy = evidence.LEGACY_3COL_CHECK in names
    has_evidence = "Evidence section" in names
    if has_legacy and not has_evidence:
        preview = "Preview migration of three-column lines with `doctor --migrate --plan`."
    elif has_legacy:
        preview = ("Preview migration with `doctor --migrate --plan` and observation section repairs "
                   "with `doctor --repair --plan`.")
    else:
        preview = "For observation section issues, preview with `doctor --repair --plan`."
    return ("Check with `doctor --vault`. " + preview +
            ("" if compact else " Omitting `--plan` applies changes immediately."))


def session_notice(vault: Vault, screen: bool = True) -> tuple[str, str, dict | None]:
    """(에이전트 문맥, 사용자 화면, 사용자에게 새로 알리는 실패) — 지난 점검이 실패였으면 세션마다
    에이전트에게 싣는다. 사용자에게는 지난번 알린 것(`told`)보다 새롭거나 늘어난 문제가 있을 때만 알린다. 화면이 있는
    호스트는 사용자 화면에 띄우고, 띄웠으면 셋째 값을 `mark_told`에 넘긴다. 에이전트가 전할 때는
    (`screen=False`) 전한 뒤 부를 명령(`doctor --told`)을 함께 싣는다 —
    그 명령이 적기 전에는 세션마다 지시가 실린다. 셋째 값은 그때 알리는 실패다(없으면 None). 읽기만 한다."""
    state = _failing(vault)
    if state is None:
        return "", "", None
    parts, when = _said(state)
    issues = _issues(state)
    alerts = (state.get("usage") or {}).get("alerts", {})
    extra = [f"{name} ({alert['count']})" for name, alert in
             sorted(alerts.items(), key=lambda x: x[1]["priority"] != "urgent")]
    if "error_at" in state:
        extra.insert(0, "Latest check failed. Previous counts may be out of date")
    operations = " · ".join(extra)
    total = sum(state.get("failures", {}).values())
    news = _news(state, issues)
    details = [operations] if operations else []
    if usage_health.IDLE in alerts or usage_health.IDLE_NO_LOG in alerts:
        details.append("These chats need review on this device, even when scheduled review runs elsewhere")
    if total:
        details.append(f"Validation issues ({when} KST) — {parts}")
    user = (notices.WARNING + " · ".join(details) + ". You can continue. Ask “Clean up OSK”." if news else "")
    if news and not screen:
        cmd = core.cli_command(vault, "doctor", "--told", token(issues))
        return f"{user}\nAfter relaying the check, record delivery with `{cmd}`. Do not repair without a request.", "", issues
    told = " The same notice was shown to the user." if news else ""
    agent = (f"[osk check — validation failures: {total} · {parts} · checked at {when}]{told} See “Check "
             f"the vault” in `{vault.root / 'public-docs' / 'OPERATE-AGENT.md'}` for repair instructions. "
             f"{_fix_hint(state.get('failures', {}))} Only make repairs at the user’s request. Continue the main "
             "task.")
    if operations:
        agent = (f"[osk check — {operations}] " + (agent if total else
                 f"{told} Inspect with `doctor --vault`. Ask before making changes. Continue the main task."))
    return agent, (user if screen else ""), (issues if news else None)


def mark_told(vault: Vault, failures: dict) -> None:
    """그 실패를 사용자에게 알렸다고 적는다 — 같은 실패는 다시 사용자에게 알리지 않는다. `failures`는
    알림이 실제로 전한 것이다(`session_notice`의 셋째 값): 알림을 만든 뒤 점검 결과가 바뀌었으면 지금의
    실패는 그것과 다르므로 다음 세션에 알린다. 그 사이 점검이 통과했으면 적지 않는다 — 통과 뒤의 실패는
    같은 것이어도 새 소식이다. 이번에 재지 못해 남겨 둔 것(`record`)은 함께 둔다."""
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        told = {**state.get("told", {}), **failures}
        if failures and _issues(state) == failures and state.get("told") != told:
            _write(vault, {**state, "told": told})


def acknowledge(vault: Vault, said: str) -> dict:
    """에이전트가 사용자에게 전했다고 적는다(`doctor --told <표>`) — 화면이 없는 호스트의 길이다. `said`는
    그 알림에 실린 표다. 지금의 실패가 그 알림의 것이 아니면 적지 않는다 — 새 결과는 다음 세션이 알린다."""
    state = _failing(vault)
    if state is None or token(_issues(state)) != said:
        return {"ok": False, "reason": ("The current check differs from the notice. Nothing was recorded. The next session will report "
                                        "the new result at startup.")}
    issues = _issues(state)
    mark_told(vault, issues)
    return {"ok": True, "told": issues}


def surface(vault: Vault) -> dict | None:
    """`overview`의 `health` 필드 — 지난 점검이 실패였을 때만. 훅이 없는 하네스도 이 길로 알게 된다.
    성장 워커(정기 실행·fork)의 조회에는 싣지 않는다 — 사용자에게 닿지 않고, 고치는 일은 사용자가 요청할
    때만 한다."""
    state = None if os.environ.get("OSK_GROWTH_WORKER") == "1" else _failing(vault)
    if state is None:
        return None
    failures = state.get("failures") or {}
    hint = _fix_hint(failures, compact=True) if failures else "Check with `doctor --vault`."
    return {"verdict": state.get("verdict"), "failures": failures,
            "measured": _said(state)[1] if state.get("at") is not None else None,
            "measurement": _status(state, time.time()), "alerts": state.get("usage", {}).get("alerts", {}),
            "how": f"See “Check the vault” in public-docs/OPERATE-AGENT.md. {hint} Only make repairs at the user’s request."}
