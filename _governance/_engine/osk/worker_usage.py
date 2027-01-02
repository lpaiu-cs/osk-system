"""osk.worker_usage — 작업자의 공급자와 그 출력이 말하는 것 (Mechanism §9-4 5항).

명령이 어느 공급자의 것인지(`provider`), 공급자의 한도 창이 어떤지(`codex_limits`), 작업자가 끝내지 못한
까닭이 한도 거절인지(`limited`), 출력에 적힌 요청들의 캐시 적중이 어땠는지(`usage`). 하루의 예산과 묶음은
`growth_daily`가 정한다."""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from . import growth_ledger, harness as adapters, worker_preflight, worker_process
from .vault import Vault


PROVIDERS = ("codex", "claude")          # 선호 순서 — Codex 예산을 넘는 몫은 Claude가 맡는다


REST_AT = 0.9  # 주간 사용률이 여기에 닿으면 정기 실행과 추가 대화 검토 모두 쉰다(#306).
MISS_BELOW = 0.9                         # 적중률(캐시 읽기 ÷ 입력)이 이보다 낮은 요청이 미스다


NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def provider(command: list[str]) -> str | None:
    """명령의 공급자 — 실행 파일 이름(`codex`·`claude`)이다. 그 밖의 명령은 한도도 예산도 모른다."""
    name = Path(command[0]).stem.lower() if command else ""
    return name if name in PROVIDERS else None


def codex_limits(vault: Vault, executable: str, timeout: float = 30) -> dict:
    """`codex app-server`의 `account/rateLimits/read` — 모델을 부르지 않는다(codex-cli 0.154 확인).
    소진은 크레딧까지 바닥난 상태다: `rateLimitReachedType`이나 `spendControlReached`가 서 있거나,
    포함 사용량도 크레딧도 없다. 주간 창이 100%여도 크레딧이 있으면 소진이 아니다. 답하지 못하면
    신호 없음이고 소진과 같이 다룬다."""
    requests = [{"id": 0, "method": "initialize", "params": {"clientInfo": {"name": "osk", "version": "1"}}},
                {"method": "initialized"},
                {"id": 1, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": True}}]
    try:
        proc = subprocess.Popen([executable, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, cwd=vault.root, env=worker_preflight.subscription_env(),
                                start_new_session=os.name != "nt", creationflags=NO_WINDOW)
    except OSError as exc:
        return {"signal": False, "exhausted": True, "error": str(exc)}
    answer: dict = {}

    def read():
        for line in proc.stdout:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("id") == 1:
                answer.update(row)
                return

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        proc.stdin.write(("\n".join(json.dumps(r) for r in requests) + "\n").encode("utf-8"))
        proc.stdin.flush()
    except OSError:
        pass
    reader.join(timeout)
    worker_process.stop_tree(proc)
    result = answer.get("result")
    snap = result.get("rateLimits") if isinstance(result, dict) else None
    if not isinstance(snap, dict):
        return {"signal": False, "exhausted": True,
                "error": str((answer.get("error") or {}).get("message") or "no rate-limit answer")}
    credits = snap.get("credits") if isinstance(snap.get("credits"), dict) else {}
    windows = {w.get("windowDurationMins"): w.get("usedPercent")
               for w in (snap.get("primary"), snap.get("secondary")) if isinstance(w, dict)}
    exhausted = bool(snap.get("rateLimitReachedType") or snap.get("spendControlReached")
                     or result.get("ordinaryUsageAllowed") is not True
                     and not (credits.get("hasCredits") or credits.get("unlimited")))
    return {"signal": True, "exhausted": exhausted, "weekly": windows.get(10080), "five_hour": windows.get(300),
            "ordinary": result.get("ordinaryUsageAllowed"), "credits": credits.get("balance"),
            "has_credits": credits.get("hasCredits"), "reached": snap.get("rateLimitReachedType"),
            "spend_control": snap.get("spendControlReached")}


def weekly_window(output: Path) -> dict | None:
    """Retain only the provider's numeric window when discarding a private transcript."""
    for event in reversed(output_events(output)):
        if event.get("type") != "rate_limit_event":
            continue
        week = ((event.get("rate_limit_info") or {}).get("unifiedWindows") or {}).get("seven_day")
        if isinstance(week, dict) and isinstance(week.get("utilization"), (int, float)):
            reset = week.get("resetsAt")
            return {"utilization": week["utilization"], "resetsAt": reset if isinstance(reset, (int, float)) else 0}
    return None


def _week_source(row):
    return row.get("kind") == "run" and row.get("provider") == "claude"


def freeze_window(vault, result, row):
    if result.get("output") and _week_source(result):
        row["seven_day"] = run_window(vault, result)


def run_window(vault: Vault, result: dict) -> dict | None:
    for step in (result.get("followup"), result.get("retry"), result):
        if isinstance(step, dict) and step.get("output"):
            try:
                if week := weekly_window(vault.root / step["output"] / "stdout.txt"):
                    return week
            except OSError:
                continue
    return None


def _recent_windows(rows):
    """The reader and cleanup must agree on which runs can still supply a window."""
    seen = 0
    for row in reversed(rows):
        if _week_source(row) and ("seven_day" in row or row.get("output")):
            yield row
            seen += 1
            if seen == 20:
                break


def recent_outputs(rows):
    return [r["manifest"] for r in _recent_windows(rows) if r.get("output")]


def claude_week(vault: Vault, rows: list[dict], now: float | None = None) -> float | None:
    """Claude의 7일 사용률(0~1) — 가장 최근 Claude 실행(정기 묶음·대화 검토 fork) 출력의 한도 알림
    (`rate_limit_event`의 `unifiedWindows.seven_day`)에서 읽는다. Claude에는 모델을 부르지 않는 조회가
    없다. 그 창이 이미 새로 열렸거나 읽은 값이 없으면 None이다. 최근 Claude 실행 20개까지만 본다."""
    now = time.time() if now is None else now
    for r in _recent_windows(rows):
        week = r["seven_day"] if "seven_day" in r else run_window(vault, r)
        if week:
            return float(week["utilization"]) if week["resetsAt"] > now else None
    return None


def _codex_sign_in_required(vault: Vault, executable: str) -> bool:
    """A missing quota response alone does not establish that the user signed out."""
    try:
        status = worker_preflight.cli_query(executable, [*adapters.get("codex").login_status],
                                            str(vault.root), worker_preflight.subscription_env())
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return worker_preflight.subscription_issue("codex", status) in worker_preflight.SIGN_IN_ISSUES


def pause_reason(vault: Vault, who: str, command: list[str], *, extra: bool = False) -> tuple[str | None, dict | None]:
    """Use the same provider ceiling for daily batches and optional local recovery.
    Recovery also needs positive evidence of remaining subscription allowance."""
    if who == "codex":
        checked = worker_process.check_command(vault, command, follow_desktop_update=not extra)
        if not checked["ok"]:
            return ("invalid_command" if extra else None), None
        limits = codex_limits(vault, checked["executable"])
        if not limits["signal"]:
            if (not extra and adapters.get(who).subscription_only(command)
                    and _codex_sign_in_required(vault, checked["executable"])):
                return "subscription_required", limits
            return "no_signal", limits
        if limits["exhausted"]:
            return "exhausted", limits
        if extra:
            windows = [limits.get("weekly"), limits.get("five_hour")]
            if (limits.get("ordinary") is not True
                    or any(type(w) not in (int, float) or not 0 <= w <= 100 for w in windows)):
                return "no_signal", limits
            if max(windows) >= REST_AT * 100:
                return "rest", limits
        return ("rest" if (limits.get("weekly") or 0) >= REST_AT * 100 else None), limits
    if who == "claude":
        used = claude_week(vault, growth_ledger.ledger_records(vault))
        if extra and (used is None or not 0 <= used <= 1):
            return "no_signal", None
        return ("rest" if (used or 0) >= REST_AT else None), None
    return ("no_signal" if extra else None), None


def output_events(output: Path) -> list[dict]:
    rows = []
    for line in output.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


_SESSION_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{7,79}")


def review_model(output: Path, command: list[str]) -> str:
    """Prefer the responding model over an alias requested on the command line."""
    for row in reversed(output_events(output)):
        if row.get("type") == "assistant" and isinstance(row.get("message"), dict):
            model = row["message"].get("model")
            if isinstance(model, str) and model:
                return model
    return command_model(command) or "unknown"


def command_model(command: list[str]) -> str | None:
    for flag in ("--model", "-m"):
        if flag in command[1:-1]:
            return command[command.index(flag, 1) + 1]
    return None


def session(output: Path, command: list[str]) -> str | None:
    """작업자가 남긴 세션의 id — 결과 묶음을 다시 물을 때 그 세션을 잇는다(#420). Claude는 마지막 결과
    이벤트의 `session_id`, Codex는 `thread.started`의 `thread_id`다. 읽지 못했거나 id 꼴이 아니면 None."""
    who = provider(command)
    try:
        events = output_events(output)
    except OSError:
        return None
    found = [e.get("thread_id") if who == "codex" else e.get("session_id") for e in events
             if e.get("type") == {"codex": "thread.started", "claude": "result"}.get(who)]
    sid = found[-1] if found else None
    return sid if isinstance(sid, str) and _SESSION_ID.fullmatch(sid) else None


AUTH_RACE = "Failed to refresh OAuth token"


def failure(output: Path, code: int | None, error: str | None) -> str | None:
    """Only classify provider events, never quoted output from a tool or a conversation."""
    if code is None:
        return "worker.launch_failed"
    if error and (error.startswith("Codex review deadline expired") or " timed out after " in error):
        return "worker.timeout"
    if not code:
        return None
    try:
        events = output_events(output)
    except OSError:
        events = []
    final = next((e for e in reversed(events) if e.get("type") in ("result", "turn.failed", "error")), None)
    if final is None or final["type"] == "result" and final.get("is_error") is not True:
        return "worker.abnormal_exit"
    if final["type"] == "result":
        if str(final.get("result", "")).startswith(AUTH_RACE):
            return "worker.auth_refresh_conflict"
        # Claude Code names the cause on the message it writes in place of an answer, not on the result.
        said = next((e for e in reversed(events) if e.get("type") == "assistant"), {})
        if said.get("error") == "authentication_failed":
            return "worker.auth_failed"
    return "worker.provider_error"


def limited(vault: Vault, output: Path, command: list[str]) -> bool:
    """끝내지 못한 작업자가 한도에 막혔는가 — 실패가 아니라 대기다(#173). Claude는 조직 설정으로
    초과 사용이 꺼져 있어 100%에서 거절하고, 그 거절을 `rate_limit_event`(status `rejected`)로 낸다.
    Codex는 크레딧까지 바닥나야 거절하므로, 끝난 뒤 다시 조회해 소진이면 거절로 본다. 조회가 답하지
    못하면 거절이 아니다 — 실행 전 선택은 신호 없음을 소진과 같이 다루지만, 이미 실패한 작업의 까닭으로
    확정하면 작업자 오류가 대기로 묻힌다."""
    who = provider(command)
    try:
        if who == "claude":
            return any(e.get("type") == "rate_limit_event"
                       and (e.get("rate_limit_info") or {}).get("status") == "rejected" for e in output_events(output))
    except OSError:
        return False
    if who != "codex":
        return False
    limits = codex_limits(vault, command[0])
    return limits["signal"] and limits["exhausted"]


def worked(output: Path) -> bool:
    """Did the model do anything before the run ended? A refusal at the start leaves a Claude notice without
    tokens, or nothing but error items from Codex."""
    return any(sum(claude_tokens((e.get("message") or {}).get("usage") or {})) > 0 if e.get("type") == "assistant" else
               str(e.get("type")).startswith("item.") and (e.get("item") or {}).get("type") != "error"
               for e in output_events(output))


def claude_tokens(u: dict) -> tuple[int, int, int]:
    """Claude 사용량 한 건의 (입력 전체, 캐시 읽기, 출력) — 입력은 새 입력, 캐시 쓰기, 캐시 읽기로 나뉘어 온다."""
    cached = u.get("cache_read_input_tokens", 0)
    return u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + cached, cached, u.get("output_tokens", 0)


def codex_tokens(u: dict) -> tuple[int, int, int]:
    """Codex 사용량 한 건의 (입력 전체, 캐시 읽기, 출력) — 입력에 캐시 읽기가 이미 들어 있다."""
    return u.get("input_tokens", 0), u.get("cached_input_tokens", 0), u.get("output_tokens", 0)


def spent(whole: int, cached: int, out: int) -> int:
    """캐시 읽기를 뺀 토큰 — 예산과 작업량을 재는 값이다."""
    return whole - cached + out


def _claude_requests(output: Path) -> tuple[list, dict | None]:
    """요청마다 (입력 전체, 캐시 읽기, 출력) — 한 메시지의 부분들은 같은 id로 따로 나온다. 합계는
    `result.usage`다: `result.modelUsage`는 이어받은 원 대화의 누계를 담는다."""
    messages, total = {}, None
    for e in output_events(output):
        message = e.get("message") or {}
        u = message.get("usage")
        if e.get("type") == "assistant" and isinstance(u, dict) and message.get("id"):
            messages[message["id"]] = u
        elif e.get("type") == "result" and isinstance(e.get("usage"), dict):
            total = e["usage"]
    return [claude_tokens(u) for u in messages.values()], claude_tokens(total) if total else None


def turn_requests(events: list[dict]) -> tuple[list, bool]:
    """One app-server turn. Keep gaps so later samples retain their request index."""
    samples = [e["tokens"] for e in events if e.get("type") == "request.usage"]
    return samples, None in samples or events[-1].get("type") != "turn.completed"


def _codex_requests(output: Path) -> tuple[list, dict]:
    """요청마다 (입력 전체, 캐시 읽기, 출력) — 작업자 자신의 세션 기록(`thread.started`의 id)에서
    읽는다. fork는 원 대화의 행을 이어받으므로 자기 `session_meta` 뒤의 행만 센다."""
    events = output_events(output)
    if events and events[0].get("ephemeral") is True:
        requests, partial = turn_requests(events)
        return requests, {"ephemeral": True, **({"partial": True} if partial else {})}
    tid = next((e.get("thread_id") for e in events if e.get("type") == "thread.started"), None)
    paths = adapters.get("codex").transcripts(tid) if isinstance(tid, str) and tid.isprintable() and tid else []
    if len(paths) != 1:
        return [], {}
    rows = output_events(paths[0])
    start = next((r.get("timestamp", "") for r in rows if r.get("type") == "session_meta"), "")
    out = []
    for r in rows:
        p = r.get("payload") or {}
        u = (p.get("info") or {}).get("last_token_usage") if p.get("type") == "token_count" else None
        if r.get("type") == "event_msg" and isinstance(u, dict) and r.get("timestamp", "") >= start:
            out.append(codex_tokens(u))
    return out, {}


def usage(output: Path, command: list[str], *, cold_first: bool) -> dict:
    """한 실행의 토큰과 캐시 적중. 토큰은 캐시 읽기를 뺀 값(캐시 아닌 입력 + 캐시 쓰기 + 출력)이다.
    미스는 적중률 0.9 미만인 요청이다. 정기 묶음은 `codex exec`를 새로 띄워 첫 요청이 구조적으로
    식어 있다 — 그 냉시작은 따로 적고 판정에서 뺀다(`cold_first`). 대화별 검토의 첫 요청도 비용 감시 대상이다.
    적중률은 실행·재시도·완료 판정에 쓰지 않는다."""
    who = provider(command)
    flags, total = {}, None
    try:
        if who == "codex":
            requests, flags = _codex_requests(output)
        else:
            requests, total = _claude_requests(output) if who == "claude" else ([], None)
    except (OSError, ValueError, TypeError):
        return {"measured": False}
    if not any(requests) and not total:
        return {"measured": False, "reason": "no per-request usage", **flags}
    whole, cached, out = total or tuple(map(sum, zip(*filter(None, requests))))
    hit = lambda r: r[1] / r[0] if r[0] else 1.0
    result = {**flags, "measured": True, "tokens": spent(whole, cached, out), "cache_read": cached, "requests": len(requests),
              "misses": [[i, round(hit(r), 3)] for i, r in enumerate(requests)
                         if r and (i or not cold_first) and hit(r) < MISS_BELOW]}
    if cold_first and requests and requests[0]:
        first = requests[0]
        result["cold_start"] = {"tokens": spent(*first), "hit": round(hit(first), 3)}
    return result


def with_retry(first: dict, output: Path, command: list[str], *, label: str = "retry") -> dict:
    """결과 묶음을 다시 물은 턴(또는 후속 `scope_brief` 턴)까지 더한 쓰임 — 추가 몫은 `label`에 따로 둔다(#420).
    `first`는 추가 턴 전에 잰 앞 실행의 쓰임이다. Claude와 임시 Codex는 그 턴의 요청만 담는다. 영속 Codex는
    같은 스레드의 기록을 다시 읽어 앞 실행의 요청까지 담으므로 앞 실행의 몫을 덜어 낸다. 어느 쪽이든
    재지 못하면 앞 실행의 쓰임을 그대로 두고 까닭을 `label`에 남긴다."""
    later = usage(output, command, cold_first=False)
    n = first.get("requests", 0)
    if later.get("ephemeral") and later.get("measured") and not first.get("measured"):
        return {**later, "partial": True, label: later}
    cumulative = provider(command) == "codex" and not later.get("ephemeral")
    if cumulative and first.get("measured") and later.get("measured"):
        # 같은 스레드 기록에 덧붙었다면 앞 실행의 몫이 그대로 들어 있다 — 줄었으면 덜어 낼 수 없다
        grown = all(later[k] >= first[k] for k in ("requests", "tokens", "cache_read"))
        later = ({"measured": True, "tokens": later["tokens"] - first["tokens"],
                  "cache_read": later["cache_read"] - first["cache_read"], "requests": later["requests"] - n,
                  "misses": [[i - n, rate] for i, rate in later["misses"] if i >= n]} if grown else
                 {"measured": False, "reason": "the resumed thread record did not grow"})
    if not (first.get("measured") and later.get("measured")):
        # 앞 실행의 몫만 남은 쓰임은 묶음 단가의 표본이 아니다(`growth_daily._scope_unit`)
        return {**first, label: later, **({"partial": True} if first.get("measured") else {})}
    return {**first, "tokens": first["tokens"] + later["tokens"], "cache_read": first["cache_read"] + later["cache_read"],
            "requests": n + later["requests"], "misses": first["misses"] + [[i + n, rate] for i, rate in later["misses"]],
            label: later, **({"partial": True} if later.get("partial") else {})}


def with_followup(first: dict, output: Path, command: list[str]) -> dict:
    """2턴 후속 `scope_brief` 판단 몫을 `usage['followup']`에 합산한다."""
    return with_retry(first, output, command, label="followup")
