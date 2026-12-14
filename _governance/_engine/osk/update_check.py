"""osk.update_check — 새 정식 릴리스를 알린다. 받지도 적용하지도 않는다.

정본에는 태그 목록만 묻는다(`git ls-remote`) — vault의 내용은 보내지 않는다.
확인 결과는 기기 로컬이다(`core.local_lock_path`): 동기화되지 않고 추적 트리에
들어가지 않는다. 비교할 판본은 동기화되는 갱신 저널에서 매번 다시 읽는다 — 다른
기기가 갱신해 그 저널이 들어오면, 확인을 다시 하지 않아도 알림이 사라진다.

세션 시작 훅은 에이전트가 그 릴리스를 받았다고 기록할 때까지(`osk.update --ack`)
세션마다 알린다. 받음 기록은 기기 로컬과 동기화 대장(`release.jsonl`) 두 곳에
남는다 — 한 기기에서 받으면 동기화로 다른 기기의 알림도 멈춘다. 기록하는 쪽은
사용자가 아니라 에이전트다.

훅과 표면은 확인을 기다리지 않는다. 지난 확인이 낡았으면 분리 프로세스
(`python -m osk.update_check`)를 띄우고, 이번 세션에는 지난 결과만 싣는다. 적용은
사용자가 요청할 때 `osk.update`의 확인 관문(Mechanism §1-2 3항)이 맡는다.

자동 확인과 알림은 끌 수 있다 — 환경 `OSK_UPDATE_CHECK=0`, `.osk/config.json`의
`"update_check": false`. 판본을 고정했거나(pin) 출처가 bundle이면 하지 않는다.
직접 부른 `osk.update --check`는 이 설정과 무관하게 묻는다.
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import time
from datetime import datetime

if __name__ == "__main__":
    from . import env_boot
    env_boot.dispatch()

from . import core, update_source, update_state
from ._portalock import lock_exclusive, unlock
from .vault import Vault

# 기기 로컬 자리. 비Git vault의 대체 자리는 이름의 stem으로 갈리므로
# (core.local_lock_path) 세 이름의 stem이 서로 달라야 한다.
STATE = "osk-release-check.json"     # 마지막 확인 {at, url, latest, error}
ACK = "osk-release-ack.json"         # 이 기기의 받음 기록 {version, at}
LOCK = "osk-release-checking.lock"   # 한 번에 한 확인
# 받음 기록의 동기화 자리 — `ack` 행만 쌓는다. 받음은 되돌리지 않으므로 주제 키가 없다.


def acks_path(vault: Vault) -> Path:
    return vault.ledger / "release.jsonl"


CHECK_EVERY = 24 * 3600              # 성공한 확인이 유효한 시간(초)
RETRY_AFTER = 3600                   # 실패한 확인을 다시 하기까지(초)
TIMEOUT = 20                         # 분리 프로세스의 태그 조회 한도(초)
# 릴리스 노트의 주소 규칙을 아는 출처 — GitHub 저장소(https·ssh). 그 밖의 출처는 링크를 싣지 않는다.
_GITHUB = re.compile(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                     r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?")


def _read(vault: Vault, name: str) -> dict:
    try:
        data = json.loads(core.local_lock_path(name, vault.root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(vault: Vault, name: str, data: dict) -> None:
    core.atomic_write(core.local_lock_path(name, vault.root),
                      json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _upstream(vault: Vault) -> dict:
    """`osk.update`가 읽는 것과 같은 출처 설정(`.osk/config.json`의 upstream)."""
    return update_state.load_config(vault).get("upstream", {})


def _url(up: dict) -> str:
    return up.get("url", update_state.DEFAULT_UPSTREAM)


def _kst(at) -> str | None:
    if not isinstance(at, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(at, core.KST).strftime(core.TS_FMT)
    except (OverflowError, OSError, ValueError):
        return None


def current(vault: Vault) -> str | None:
    """이 vault의 판본 — 갱신 저널의 인과 극대. 기록이 없거나 정할 수 없으면
    (분기·손상) None이고, 그때는 비교하지 않는다."""
    try:
        return update_state.current_version(vault)
    except (OSError, ValueError):
        return None


def newer(latest, cur) -> bool:
    """`latest`가 `cur`보다 새 정식 판본인가 — 둘 다 `vX.Y.Z`일 때만 참이다."""
    a, b = update_source.semver(latest), update_source.semver(cur)
    return bool(a and b and a > b)


def off_reason(vault: Vault) -> str | None:
    """자동 확인·알림을 하지 않는 이유 — 하면 None."""
    if os.environ.get("OSK_UPDATE_CHECK") == "0":
        return "Environment variable OSK_UPDATE_CHECK=0"
    try:
        cfg = update_state.load_config(vault)
    except update_state.UpdateError as e:
        return str(e)
    if cfg.get("update_check") is False:
        return "update_check is false in .osk/config.json"
    up = cfg.get("upstream", {})
    if up.get("source", "git") != "git":
        return "Update source is not git — bundle is an offline import"
    if up.get("pin"):
        return f"Version is pinned to {up['pin']}"
    if current(vault) is None:
        return ("Cannot determine the version from the update journal — the release baseline is missing or the "
                "journal has diverged")
    return None


def due(state: dict, url: str, now: float | None = None) -> bool:
    """확인할 때인가 — 지난 확인이 없거나, 출처가 바뀌었거나, 유효 시간이 지났다."""
    now = time.time() if now is None else now
    at = state.get("at")
    if state.get("url") != url or not isinstance(at, (int, float)):
        return True
    return not 0 <= now - at < (RETRY_AFTER if state.get("error") else CHECK_EVERY)


def check(vault: Vault, *, unattended: bool = False) -> dict:
    """정본의 최신 정식 태그를 묻고 결과를 이 기기에 남긴다. 적용은 하지 않는다.

    `unattended`는 분리 프로세스의 확인이다 — 다른 확인이 진행 중이거나 방금
    끝났으면 곧바로 물러나고, 사람의 입력을 기다리지 않는다. 실패는 기록하되 지난
    성공의 `latest`는 지우지 않는다 — 잠깐 오프라인이라고 알림이 사라지지 않는다."""
    url = _url(_upstream(vault))
    with open(core.local_lock_path(LOCK, vault.root), "w") as f:
        try:
            lock_exclusive(f, blocking=not unattended)
        except OSError:
            return report(vault)                  # 다른 확인이 돌고 있다
        try:
            prev = _read(vault, STATE)
            if unattended and not due(prev, url):
                return report(vault, prev)
            state = {"at": time.time(), "url": url, "error": None,
                     "latest": prev.get("latest") if prev.get("url") == url else None}
            try:
                state["latest"] = update_source.latest_release_tag(
                    url, timeout=TIMEOUT if unattended else 60, unattended=unattended)
            except (update_state.UpdateError, OSError, ValueError,
                    subprocess.TimeoutExpired) as e:
                state["error"] = f"{type(e).__name__}: {e}"[:300]
            _write(vault, STATE, state)
        finally:
            unlock(f)
    return report(vault, state)


def report(vault: Vault, state: dict | None = None) -> dict:
    """마지막 확인과 지금 판본의 비교 — `osk.update --check`와 `osk.cli status`가
    싣는다. 네트워크에 닿지 않는다."""
    state = _read(vault, STATE) if state is None else state
    cur, latest = current(vault), state.get("latest")
    out = {"current": cur, "latest": latest, "available": newer(latest, cur),
           "checked_at": _kst(state.get("at")), "error": state.get("error")}
    if out["available"]:
        out["acked"] = acked(vault, latest)
    reason = off_reason(vault)
    if reason:
        out["auto_off"] = reason
    return out


def available(vault: Vault) -> dict | None:
    """알릴 새 릴리스 `{latest, current}` — 없거나 자동 확인을 끈 설치면 None."""
    if off_reason(vault):
        return None
    state = _read(vault, STATE)
    if state.get("url") != _url(_upstream(vault)):
        return None                          # 다른 출처의 결과로는 알리지 않는다
    cur, latest = current(vault), state.get("latest")
    return {"latest": latest, "current": cur} if newer(latest, cur) else None


def ensure_fresh(vault: Vault):
    """지난 확인이 낡았으면 분리 프로세스로 확인을 띄우고 기다리지 않는다. 띄운
    프로세스를 돌려준다 — 띄우지 않았으면 None."""
    if off_reason(vault) or not due(_read(vault, STATE), _url(_upstream(vault))):
        return None
    return core.spawn_worker(vault, "osk.update_check")


def acked(vault: Vault, version: str) -> bool:
    """에이전트가 이 릴리스나 그보다 새 판을 받았다고 기록했는가 — 이 기기의 기록이나
    동기화로 들어온 다른 기기의 기록. 대장을 읽지 못하면 받지 않은 것으로 본다(알림이 남는다)."""
    got = [_read(vault, ACK).get("version")]
    try:
        got += [r.get("version") for r in core.ledger_read(acks_path(vault)) if r.get("kind") == "ack"]
    except (OSError, ValueError):
        pass
    return any(update_source.semver(v) and not newer(version, v) for v in got)


def ack(vault: Vault, version: str) -> dict:
    """지금 알리는 새 릴리스를 에이전트가 받았다고 기록한다 — 이 기기에 먼저, 그다음 동기화
    대장에. 대장에 못 적으면 이 기기의 알림만 멈추고 `synced`가 거짓이다."""
    avail = available(vault)
    if not avail:
        raise update_state.UpdateError("No new release notice is active — nothing to acknowledge")
    if version != avail["latest"]:
        raise update_state.UpdateError(f"The active release notice is for {avail['latest']} — not {version}")
    _write(vault, ACK, {"version": version, "at": time.time()})
    out = {"acked": version, "synced": True}
    try:
        with core.mutation_lock(vault):
            core.ledger_append(acks_path(vault), {"kind": "ack", "version": version})
    except Exception as e:      # 격리: 이 기기에는 적었다 — 대장에 못 적은 것은 synced=False로 알린다
        out.update(synced=False, error=f"{type(e).__name__}: {e}"[:300])
    return out


def _ack_how(vault: Vault, latest: str, when: str) -> str:
    return (f"This notice appears at every session start until you acknowledge it — {when}, run `"
            f"{core.cli_command(vault, 'update', '--ack', latest)}` to record receipt. Once synced, the "
            "acknowledgment also stops the notice on other devices. It does not apply the update.")


def notes_url(vault: Vault, version: str) -> str | None:
    """그 판의 릴리스 노트 주소 — 출처가 GitHub 저장소일 때만. 메이저 판이면 노트 머리가
    이행 안내를 가리킨다."""
    try:
        m = _GITHUB.fullmatch(_url(_upstream(vault)))
    except update_state.UpdateError:
        return None
    return f"https://github.com/{m[1]}/{m[2]}/releases/tag/{version}" if m else None


def _how(vault: Vault, latest: str) -> str:
    notes = notes_url(vault, latest)
    read = (f"First, read the release notes ({notes}) and the upgrade guide for that release "
            "(`docs/UPGRADING.md`) — even minor releases can include post-update steps. " if notes else "")
    return (f"Update only at the user's request. {read}If this vault is used on multiple devices, update it "
            "on just one. If another device has already updated the vault, this notice will disappear after "
            "sync. In that case, check this device’s environment and the sync daemon. "
            "For a general update request, preview without --apply, show the version and changes "
            "including governance and intermediate releases, and wait for the user's approval. "
            f"Only if the user reviewed and requested {latest}, run "
            f"`{core.cli_command(vault, 'update', '--to', latest, '--apply')}`. "
            "This can apply immediately. When applying a preview, append --review-id with its review_id. "
            "If the report requests approval "
            "(exit 2), explain the changes and get the user's explicit approval before retrying. "
            "After applying, check restart_required. A pending worker reload runs on the next MCP request. "
            "For follow-up steps (requirements, commit, and other devices), see the Update section in this "
            f"vault's `{vault.root / 'docs' / 'OPERATE-AGENT.md'}`.")


def session_notice(vault: Vault, screen: bool = True) -> tuple[str, str]:
    """(에이전트 문맥, 사용자 화면) — 알릴 새 릴리스가 있고 받았다는 기록이 아직 없으면
    세션마다. 사용자 화면의 문구는 모델 문맥이 아니다(훅의 `systemMessage`).

    사용자 화면이 없는 호스트(`screen=False`, Kiro·Antigravity)에서는 모델이 전달하는
    유일한 길이라 사용자에게 한 줄로 전하게 한다. 어느 호스트든 에이전트가 `--ack`로 받음을
    기록해야 멈춘다 — 블록이 접혀 에이전트가 못 봤으면 다음 세션에 다시 실린다."""
    avail = available(vault)
    if not avail or acked(vault, avail["latest"]):
        return "", ""
    latest, cur = avail["latest"], avail["current"]
    notes = notes_url(vault, latest)
    user = (f"New osk-system release {latest} (this vault is on {cur}) — to review it, ask your agent to "
            "\"update osk\"." + (f" Release notes: {notes}" if notes else ""))
    if not screen:
        return (f"[osk new release — {latest} · this vault {cur}] This host does not show notices to the "
                f"user — pass this on in one line: {user} Do not suggest or start an update unless the user "
                "asks. "
                + _how(vault, latest) + " " + _ack_how(vault, latest, "once you have relayed it to the user")), ""
    agent = (f"[osk new release — {latest} · this vault {cur}] The same notice was displayed on the user's "
             "screen. Do not suggest or start an update unless the user asks. " + _how(vault, latest) + " "
             + _ack_how(vault, latest, "once you have received it"))
    return agent, user


def surface(vault: Vault) -> dict | None:
    """`overview`의 `update` 필드 — 알릴 새 릴리스가 있을 때만. 훅이 없는 하네스도
    이 길로 알게 된다: 받았다는 기록이 없으면 `notify`를 싣는다."""
    avail = available(vault)
    if not avail:
        return None
    latest = avail["latest"]
    notes = notes_url(vault, latest)
    out = {**avail, **({"notes": notes} if notes else {}), "how": _how(vault, latest)}
    if acked(vault, latest):
        out["acked"] = True
    # 성장 워커(정기 실행·fork)의 조회는 사용자에게 닿지 않는다 — 전하라고 하지 않는다.
    elif os.environ.get("OSK_GROWTH_WORKER") != "1":
        out["notify"] = ("No acknowledgment on record — notify the user in one line, then run `"
                         f"{core.cli_command(vault, 'update', '--ack', latest)}` to record receipt")
    return out


def main() -> None:
    """분리 프로세스의 확인. 끈 설치이거나 아직 유효한 확인이 있으면 하지 않는다."""
    vault = Vault.open()
    if off_reason(vault) is None:
        check(vault, unattended=True)


if __name__ == "__main__":
    main()
