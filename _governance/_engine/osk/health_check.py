"""osk.health_check — vault 점검의 지난 결과를 이 기기에 두고, 실패가 있으면 세션 시작에 알린다.

구현 근거: 시행령 §11(검증기), Mechanism §6-1 2항(세션 훅이 띄우는 분리 작업이 하루 한 번 잰다).

검증기의 실패는 누가 `validate`나 `doctor --vault`를 돌려야만 보인다. 켜진 규칙의 위반이 한 달 넘게 쌓여도
아무도 몰랐던 까닭이다(2026-11, 근거 절). 여기서 하는 일은 셋이다.

1. 훅의 분리 작업이 하루 한 번 점검을 다시 잰다(`refresh`). 규칙을 자동으로 켤지 재는 그 작업이다.
2. 점검을 잰 쪽이 결과를 이 기기에 남긴다(`record`) — 하루 한 번의 점검과 `doctor --vault`.
3. 지난 결과에 실패가 있으면 세션 시작과 `overview`가 한 줄로 알린다(`session_notice`·`surface`).

알림은 지난 결과만 읽는다 — 세션 시작은 검증을 기다리지 않는다. 고친 뒤 `doctor --vault`로 확인하면 그
결과가 새로 남아 알림이 그 자리에서 사라진다. 에이전트 문맥에는 실패가 있는 동안 세션마다 싣는다. 사용자
화면에는 실패의 내용이 바뀐 때에만 띄운다 — 당장 고칠 수 없는 실패를 세션마다 사람에게 되풀이하지 않는다.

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

from . import conversation_state, core, evidence, update_health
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
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(vault: Vault, state: dict) -> None:
    core.atomic_write(_path(vault), json.dumps(state, ensure_ascii=False).encode("utf-8"))


def record(vault: Vault, verdict: str, failures: dict[str, int], started: float | None = None) -> bool:
    """점검을 잰 쪽이 결과를 남긴다 — 검증기의 verdict와 실패한 검사마다의 건수. `started`는 그 점검을 재기
    시작한 시각이다. 더 늦게 시작한 점검의 결과가 이미 남아 있으면 남기지 않고 False다 — 먼저 시작해 늦게
    끝난 결과가 새 결과를 덮지 않는다. 사용자에게 무엇을 알렸는지(`told`)는 실패가 이어지는 동안 그대로
    둔다. 통과하면 지운다 — 나중에 같은 실패가 다시 생기면 새 소식이다."""
    started = time.time() if started is None else started
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        if isinstance(state.get("at"), (int, float)) and state["at"] > started:
            return False
        kept = {k: v for k, v in state.items() if not (k == "told" and verdict == "PASS")}
        _write(vault, {**kept, "at": started, "verdict": verdict,
                       "failures": {name: n for name, n in sorted(failures.items()) if n}})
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
    vault에 설치된 엔진의 `doctor --health checks`다(`update_health.measure`) — 검증기는 표면의 도구 목록을
    받아야 하고, 그것은 표면에서 시작한 프로세스만 안다. 받지 못한 점검은 남기지 않고 한 시간 뒤에 다시 잰다."""
    now = time.time() if now is None else now
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        if not due(state, now):
            return False
        _write(vault, {**state, "asked": now})      # 먼저 적어 겹친 작업이 다시 재지 않게 한다
    rep = update_health.measure(vault, migrations=False)        # 십여 초 — 잠금 밖에서 잰다
    if "error" in rep:
        return False
    return record(vault, rep["verdict"], {name: len(errs) for name, errs in rep["failures"].items()}, now)


def _failing(vault: Vault) -> dict | None:
    """알릴 실패 — 지난 점검이 실패였으면 그 기록, 아니면 None."""
    state = _read(vault)
    ok = state.get("verdict") == "FAIL" and isinstance(state.get("failures"), dict) and state["failures"]
    return state if ok else None


def _said(state: dict) -> tuple[str, str]:
    """(실패의 요약, 잰 때) — `근거 절 33건, 노드 계약 2건` · `12-06 09:10`."""
    parts = ", ".join(f"{name} {n}건" for name, n in state["failures"].items())
    when = datetime.fromtimestamp(state["at"], core.KST).strftime("%m-%d %H:%M")
    return parts, when


def token(failures: dict) -> str:
    """실패의 지문 — 에이전트가 사용자에게 전한 알림이 어느 결과의 것인지 가린다."""
    return hashlib.sha256(json.dumps(sorted(failures.items()), ensure_ascii=False).encode("utf-8")).hexdigest()[:10]


def _fix_hint(failures: dict, *, compact: bool = False) -> str:
    """실패 항목에 맞는 우선 조치 안내 — 구형 3칸 이행 잔재에 `--repair`를 오안내하지 않는다(#491 Step 4)."""
    has_legacy = evidence.LEGACY_3COL_CHECK in failures
    has_evidence = "Evidence section" in failures or "근거 절" in failures
    if has_legacy and not has_evidence:
        return ("`doctor --vault`로 보고 `doctor --migrate`로 이행한다." if compact
                else "`doctor --vault`로 지금 상태를 보고, 구형 3칸 관측 줄은 `doctor --migrate`로 이행한다.")
    if has_legacy and has_evidence:
        return ("`doctor --vault`로 보고 `doctor --migrate`(3칸 이행)와 `doctor --repair`(손상 줄 수리)로 고친다."
                if compact else "`doctor --vault`로 지금 상태를 보고, 구형 3칸 관측 줄은 `doctor --migrate`로 "
                "이행하고 손상된 관측 절(`근거 절`) 위반은 `doctor --repair`로 고친다.")
    return ("`doctor --vault`로 보고 `doctor --repair`로 고친다." if compact
            else "`doctor --vault`로 지금 상태를 보고, 관측 절(`근거 절`) 위반은 `doctor --repair`가 먼저다.")


def session_notice(vault: Vault, screen: bool = True) -> tuple[str, str, dict | None]:
    """(에이전트 문맥, 사용자 화면, 사용자에게 새로 알리는 실패) — 지난 점검이 실패였으면 세션마다
    에이전트에게 싣는다. 사용자에게는 실패의 내용이 지난번 알린 것과 다를 때만 알린다(`told`). 화면이 있는
    호스트는 사용자 화면에 띄우고, 띄웠으면 셋째 값을 `mark_told`에 넘긴다. 화면이 없는 호스트
    (`screen=False`)는 에이전트가 한 줄로 전하게 하고, 전한 뒤 부를 명령(`doctor --told`)을 함께 싣는다 —
    그 명령이 적기 전에는 세션마다 지시가 실린다. 셋째 값은 그때 알리는 실패다(없으면 None). 읽기만 한다."""
    state = _failing(vault)
    if state is None:
        return "", "", None
    parts, when = _said(state)
    total = sum(state["failures"].values())
    news = state.get("told") != state["failures"]
    user = (f"osk-system 점검: 지난 저장소 점검({when} KST)에서 검증 실패 — {parts}. "
            "현재 작업은 계속할 수 있다. 최신 상태는 `doctor --vault`로 확인한다. "
            "고치려면 에이전트에게 \"osk 정리해 줘\"라고 요청한다.") if news else ""
    told = ("" if not news else " 사용자 화면에 같은 알림을 띄웠다." if screen
            else f" 이 호스트에는 사용자 화면 알림이 없다 — 사용자에게 한 줄로 전한다: {user} 전했으면 "
                 f"`{core.cli_command(vault, 'doctor', '--told', token(state['failures']))}`로 기록한다 — "
                 "기록할 때까지 이 지시가 세션마다 실린다.")
    agent = (f"[osk 점검 — 검증 실패 {total}건: {parts} · {when}에 잼]{told} 고치는 법은 "
             f"`{vault.root / 'docs' / 'OPERATE-AGENT.md'}`의 Check the vault 절이다 — "
             f"{_fix_hint(state['failures'])} 사용자가 요청할 때만 고친다. "
             "본 작업은 계속한다.")
    return agent, (user if screen else ""), (dict(state["failures"]) if news else None)


def mark_told(vault: Vault, failures: dict) -> None:
    """그 실패를 사용자에게 알렸다고 적는다 — 같은 실패는 다시 사용자에게 알리지 않는다. `failures`는
    알림이 실제로 전한 것이다(`session_notice`의 셋째 값): 알림을 만든 뒤 점검 결과가 바뀌었으면 지금의
    실패는 그것과 다르므로 다음 세션에 알린다. 그 사이 점검이 통과했으면 적지 않는다 — 통과 뒤의 실패는
    같은 것이어도 새 소식이다."""
    with conversation_state.locked_path(_path(vault)):
        state = _read(vault)
        if state.get("verdict") == "FAIL" and state.get("told") != failures:
            _write(vault, {**state, "told": failures})


def acknowledge(vault: Vault, said: str) -> dict:
    """에이전트가 사용자에게 전했다고 적는다(`doctor --told <표>`) — 화면이 없는 호스트의 길이다. `said`는
    그 알림에 실린 표다. 지금의 실패가 그 알림의 것이 아니면 적지 않는다 — 새 결과는 다음 세션이 알린다."""
    state = _failing(vault)
    if state is None or token(state["failures"]) != said:
        return {"ok": False, "reason": "지금의 점검 결과는 그 알림의 것이 아니다 — 적지 않았다. 새 결과는 다음 "
                                       "세션 시작이 알린다."}
    mark_told(vault, state["failures"])
    return {"ok": True, "told": state["failures"]}


def surface(vault: Vault) -> dict | None:
    """`overview`의 `health` 필드 — 지난 점검이 실패였을 때만. 훅이 없는 하네스도 이 길로 알게 된다.
    성장 워커(정기 실행·fork)의 조회에는 싣지 않는다 — 사용자에게 닿지 않고, 고치는 일은 사용자가 요청할
    때만 한다."""
    state = None if os.environ.get("OSK_GROWTH_WORKER") == "1" else _failing(vault)
    if state is None:
        return None
    return {"verdict": "FAIL", "failures": state["failures"], "measured": _said(state)[1],
            "how": f"docs/OPERATE-AGENT.md의 Check the vault 절 — {_fix_hint(state['failures'], compact=True)} "
                   "사용자가 요청할 때만 고친다."}
