"""osk.doctor — 이 기기에서 하네스가 osk에 이어졌는지 읽기만 하며 점검한다.

호스트마다 따로 본다: MCP·훅이 등록됐는가(설정 파일), 훅이 실제로 불렸는가(이
기기의 실행 기록, `osk.harness.runs`), 훅 문맥이 모델에 닿았는가(세션 시작 뒤
overview), 어떤 판본이 관측됐는가, 구독 fork가 준비됐는가. 등록 파일만으로 실행을
판정하지 않는다 — 신뢰하지 않은 Codex 훅이나 새로 열지 않은 Claude Code 세션은 설정
파일에 있어도 돌지 않는다.

이 vault의 노드가 지금 체제의 표기를 따르는지도 본다. `--migrate`와 `--repair`는
한 번에 적용한다. `--plan`으로 미리 볼 때는 노드, 감사 기록, 기기 로컬 지시서도 쓰지 않는다.
`--vault`는 점검 결과를, `--told`는 알림을 전달한 사실을 이 기기에 기록한다.
호스트 CLI에는 판본과 Codex 훅 신뢰 상태를 묻고, fork 판정은
`fork doctor`와 같은 `response_growth.check`다(인증 상태 조회는 하되 추론은 없다).

MCP 등록의 해석기는 한 번 띄워 판본과 서버가 import하는 패키지만 본다 — 이 명령을
돌리는 Python이 아니라 등록된 Python이 서버를 띄우기 때문이다.
기본 종료코드는 유지한다. `--verify`는 지정한 앱에서 새 대화 한 턴의 확인이 끝나야 성공한다.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import (approvals, contract, core, epoch, evictions, evidence_migration as em, evidence_orders as eo, evidence_repair as er,
               graph, growth_daily, growth_ledger, health_check, migration_ledger as ml, notices, native_cli, node_checks, placement, raw,
               rechecks, response_growth, scope_memory, search_vectors, validate, conversation_capture,
               worker_preflight)
from . import app_status, daemon_control, env_boot, harness as adapters, services, sync_status, update_check
from .harness import activation, base, runs
from .harness.base import engine_dir, venv_python
from .update_state import canonical_workflow_fix, canonical_workflows
from .vault import Vault

LEVELS = ("ok", "info", "warn", "fail")
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DUP_RECENT = 7 * 24 * 3600   # 중복 호출을 알리는 기간(초) — 등록을 고친 뒤에는 사라진다
_ONE = ("Merge registrations that fire on the same call. You can keep separate SessionStart registrations "
        "if their matchers never overlap. If they overlap, the host launches the hook twice even though osk "
        "processes the call only once")


def _item(level: str, check: str, detail: str, fix: str | None = None) -> dict:
    return {"level": level, "check": check, "detail": detail, **({"fix": fix} if fix else {})}


def _kst(at) -> str:
    try:
        return datetime.fromtimestamp(at, core.KST).strftime(core.TS_FMT)
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _runnable(program: str) -> bool:
    if not program:
        return False
    return Path(program).is_file() if Path(program).is_absolute() else shutil.which(program) is not None


def _pip(vault: Vault, prefix) -> str:
    """그 해석기에 엔진 의존성을 까는 한 줄."""
    engine = engine_dir(vault)
    return core.shell_join([*prefix, "-m", "pip", "install", "-r", engine / "requirements.txt",
                            "-c", engine / "constraints.txt"])


# 등록된 해석기가 서버를 띄울 수 있는가 — 판본, 그리고 `mcp_server.py`가 기동에 import하는 것.
_PROBE = ("import sys\n"
          "if sys.version_info < (3, 11):\n"
          "    print('Python %d.%d.%d' % sys.version_info[:3]); sys.exit(3)\n"
          "import zoneinfo, mcp.server.fastmcp, pydantic, yaml, rank_bm25\n"
          "zoneinfo.ZoneInfo('Asia/Seoul')\n")
_PROBED: dict[tuple, tuple[str, str] | None] = {}


def _probe(prefix, *, root: Path | None = None) -> tuple[str, str] | None:
    """등록 명령의 해석기 부분으로 `_PROBE`를 돌린다. 되면 None, 안 되면 (종류, 사유) —
    종류는 `version`(3.11 미만)이나 `import`다. 같은 해석기는 한 번만 띄운다."""
    key = tuple(prefix)
    if root and key and Path(key[0]) == root / ".venv" / env_boot.PYTHON:
        try:
            key = (str(env_boot.selected(root)), *key[1:])
        except (OSError, ValueError) as exc:
            return "environment", str(exc)
    if key not in _PROBED:
        try:
            r = subprocess.run([*key, "-c", _PROBE], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=60, stdin=subprocess.DEVNULL,
                               creationflags=_NO_WINDOW)
            last = ((r.stderr or r.stdout).strip().splitlines() or [f"Exit code {r.returncode}"])[-1]
            _PROBED[key] = (None if r.returncode == 0 else
                            ("version", r.stdout.strip()) if r.returncode == 3 else ("import", last))
        except (OSError, subprocess.TimeoutExpired) as exc:
            _PROBED[key] = ("import", f"{type(exc).__name__}: {exc}")
    return _PROBED[key]


def _daemon_items(vault: Vault) -> list[dict]:
    """마지막 기록이 없으면 등록과 실행을 따로 확인한다. 운영체제 조회는 doctor에서만 한다."""
    rec = sync_status.last(vault.root)
    if rec:
        trouble = sync_status.trouble(vault.root)
        return [_item("warn" if trouble else "ok", "Sync Daemon",
                      trouble or f"Last cycle {_kst(rec['at'])} — {rec.get('status')}",
                      "Follow “Check the connection” in the agent guide public-docs/OPERATE-AGENT.md. If the "
                      "sync destinations changed, review them with `setup.py --sync` before approving "
                      "the displayed sync.targets_id with --sync-targets. If the daemon is not "
                      "running, restart its registered service." if trouble else None)]
    traces, errors = [], []
    try:
        manager = services.backend(vault)
        if manager and any(services.owns(vault, "sync", r["name"], r["tokens"]) for r in manager.entries()):
            traces.append("Service registration")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        errors.append(f"Service lookup failed ({type(exc).__name__})")
    try:
        if daemon_control.daemon_pids(vault):
            traces.append("Running process")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors.append(f"Process lookup failed ({type(exc).__name__})")
    if traces:
        detail = f"Daemon traces found ({', '.join(traces)}). Last sync unknown."
        return [_item("warn", "Sync Daemon", " · ".join([detail, *errors]),
                      "Check this vault's daemon and logs. Recheck after the next cycle is recorded.")]
    return [_item("info", "Sync Daemon", " · ".join(errors))] if errors else []


def _workflow_items(vault: Vault) -> list[dict]:
    leftover = canonical_workflows(vault)
    if not leftover:
        return []
    return [_item(
        "warn", "Upstream workflows",
        f"Upstream GitHub Actions workflows ({', '.join(leftover)}) remain in this private vault. Each push "
        "to main may run upstream CI.",
        canonical_workflow_fix(leftover),
    )]


def _engine(vault: Vault, records: dict) -> list[dict]:
    items = []
    v = sys.version_info
    ok = v >= (3, 11)
    items.append(_item("ok" if ok else "fail", "Python", f"{v.major}.{v.minor}.{v.micro} — {sys.executable}",
                       None if ok else "The engine requires Python 3.11 or newer"))
    try:
        active = env_boot.selected(vault.root)
        if Path(sys.prefix).resolve() != active.parent.parent.resolve():
            items.append(_item("info", "Virtual environment", f"This command is running under {sys.prefix}.",
                               f"The vault's launcher uses {active}"))
    except (OSError, ValueError) as exc:
        items.append(_item("fail", "Virtual environment", str(exc), env_boot.RECOVERY))
    if importlib.util.find_spec("mcp") is None:
        items.append(_item("fail", "mcp package", "`mcp` is not installed in this Python environment — the MCP "
                                              "server cannot start",
                           _pip(vault, [sys.executable])))
    else:
        items.append(_item("ok", "mcp package", "Installed"))
    try:
        rep = update_check.report(vault)
        if rep.get("available"):
            items.append(_item("info", "Release", f"New release {rep['latest']} (this vault is on {rep['current']})",
                               "Ask your agent to \"update osk\""))
        else:
            detail = f"This vault: {rep.get('current') or 'unknown version'}"
            detail += f" · Last checked {rep['checked_at']}" if rep.get("checked_at") else ""
            detail += f" · Auto-check disabled: {rep['auto_off']}" if rep.get("auto_off") else ""
            items.append(_item("ok" if rep.get("current") else "info", "Release", detail))
    except Exception as exc:      # 격리: 진단 항목 하나의 판독 실패가 나머지 진단을 막지 않는다
        items.append(_item("info", "Release", f"Could not read the status — {type(exc).__name__}: {exc}"))
    try:
        items.extend(_daemon_items(vault))
    except Exception as exc:      # 격리: 진단 항목 하나의 판독 실패가 나머지 진단을 막지 않는다
        items.append(_item("info", "Sync Daemon", f"Could not read the status — {type(exc).__name__}: {exc}"))
    for key, run in sorted(records["runs"].items()):
        if key.startswith("unknown/") and isinstance(run, dict):
            items.append(_item("info", "Unknown host", "osk could not identify the host when hook "
                                                     f"{key.split('/', 1)[1]} ran at {_kst(run.get('at'))} — "
                                                     "either the hook input was unreadable or osk does not "
                                                     "recognize the host"))
    return items + _workflow_items(vault)


def _mcp(vault: Vault, adapter, servers: list[dict]) -> list[dict]:
    server = engine_dir(vault) / "mcp_server.py"
    fix = adapter.mcp_command(venv_python(vault), server) or None
    mine = [s for s in servers if base.mentions(s["tokens"], server)]
    if mine:
        out = []
        for s in mine:
            where, prefix = f"{s['name']} ({s['file']})", base.before(s["tokens"], server)
            if s.get("disabled"):
                out.append(_item("warn", "MCP", f"{where} · Registered but disabled", "Check MCP registration in the host."))
            elif not _runnable(s["tokens"][0]):
                out.append(_item("fail", "MCP", f"Python executable for {s['name']} not found: "
                                                f"{s['tokens'][0]} ({s['file']})",
                                 fix))
            elif prefix and (bad := _probe(prefix, root=vault.root)):
                kind, why = bad
                out.append(_item("fail", "MCP", f"{where} · The server cannot start with the registered "
                                                f"Python interpreter — {why}",
                                 fix if kind == "version" else env_boot.RECOVERY if kind == "environment"
                                 or (vault.root / env_boot.POINTER).exists() else _pip(vault, prefix)))
            else:
                out.append(_item("ok", "MCP", where))
        return out
    other = next(((s, base.refers(s["tokens"], server.name)) for s in servers
                  if base.refers(s["tokens"], server.name)), None)
    if other:
        return [_item("warn", "MCP", f"{other[0]['name']} points to a different vault: {other[1]} ("
                                     f"{other[0]['file']})", fix)]
    files = ", ".join(str(f) for f in adapter.mcp_files())
    return [_item("warn", "MCP", f"The MCP server for this vault is not registered ({files})", fix)]


def _hook_label(hook: dict) -> str:
    name, matcher = hook["event"], hook.get("matcher")
    entry = f"{name} · matcher {json.dumps(matcher, ensure_ascii=False)}" if matcher else name
    if matcher == "fork":
        entry += " (side chats and forks)"
    return entry


def _codex_hook_issue(hook: dict, status: str) -> dict:
    name, entry = hook["event"], _hook_label(hook)
    where = f"{Path(hook['file']).name} · group {hook['group'] + 1}, hook {hook['index'] + 1}"
    if status == "disabled":
        why, fix = "Disabled", f"Open /hooks and enable the osk {entry} entry."
    elif status == "missing":
        why, fix = "Not listed by Codex", f"Check that hooks are enabled and look for osk {entry} in /hooks."
    elif status in ("untrusted", "modified", "mismatch", "no_record"):
        why = {"untrusted": "Not trusted", "modified": "Definition changed",
               "mismatch": "Trust record does not match", "no_record": "No trust record"}[status]
        fix = f"Open /hooks and review the osk {entry} entry. Trust it if the command is correct."
    else:
        why, fix = "Trust status unknown", f"Check the osk {entry} entry in /hooks."
    return _item("warn", f"Hook {name}", f"{why} · {entry} · {where}", fix)


def _hook(vault: Vault, adapter, event: str, hooks: list[dict], run: dict | None) -> dict:
    name = adapter.events[event]
    script = engine_dir(vault) / "scripts" / "hooks" / adapters.SCRIPTS[event]
    files = ", ".join(str(f) for f in adapter.hook_files())
    try:
        fix = (f"Follow step {adapter.guide} in public-docs/GETTING-STARTED.md to register `"
               f"{adapter.hook_command([venv_python(vault).as_posix(), script.as_posix()])}` in hooks.{name}")
    except ValueError as e:
        fix = str(e)
    ran = f"Last run {_kst(run.get('at'))}" if run else ""
    same = [h for h in hooks if h["event"] == name]
    mine = [h for h in same if base.mentions(h["tokens"], script)]
    if mine:
        h = mine[0]
        where = f"Registered ({h['file']})"
        # 등록이 여럿이어도 matcher의 원인이 서로 배타적이면(SessionStart의 startup·resume)
        # 한 호출에 하나만 돈다 — 함께 불리는 원인이 있을 때만 중복이다.
        missing, shared = adapter.hook_coverage(event, mine)
        if len(mine) > 1:
            places = ", ".join(sorted({str(m["file"]) for m in mine}))
            if not shared:
                where = f"{len(mine)} registrations ({places}) — the matchers do not overlap"
            else:
                where = f"{len(mine)} registrations for the same event ({places})"
                if shared != ["*"]:
                    where += f" — the hook fires more than once on {'·'.join(shared)}"
        for entry in mine:
            if not _runnable(entry["tokens"][0]):
                return _item("fail", f"Hook {name}", f"{_hook_label(entry)} · Cannot find the Python executable "
                             f"{entry['tokens'][0]} ({entry['file']})", fix)
        if any(entry.get("disabled") for entry in mine):
            return _item("warn", f"Hook {name}", f"{where} · This registration is disabled.", adapter.reload)
        if shared:
            return _item("warn", f"Hook {name}", f"{where} · {ran}" if run else where, _ONE)
        if missing:
            detail = ("Side chats and forks skip this hook" if missing == ["fork"] else
                      f"SessionStart skips {'|'.join(missing)}")
            return _item("warn", f"Hook {name}", f"{where} · {detail}",
                         f"Review `setup.py --harness {adapter.name}` for missing registrations. "
                         "Check new entries in /hooks.")
        for entry in mine:
            limit = entry.get("timeout")
            if type(limit) in (int, float) and limit < base.HOOK_TIMEOUT:
                setup = core.shell_join([str(venv_python(vault)), str(engine_dir(vault) / "scripts" / "setup.py"), "--interactive"])
                return _item("warn", f"Hook {name}", f"{_hook_label(entry)} · The timeout is {limit}s. Under heavy "
                             f"load, the hook may time out before it finishes ({entry['file']}).",
                             f"Review `{setup}` or adjust the timeout for this entry. Setup uses {base.HOOK_TIMEOUT}s.")
        if run:
            return _item("ok", f"Hook {name}", f"{where} · {ran}")
        # 실행 기록은 기록을 남기는 판의 훅이 처음 불린 때부터 쌓인다.
        return _item("warn", f"Hook {name}", f"{where} · No runs recorded on this device yet", adapter.reload)
    if run:
        return _item("info", f"Hook {name}", "This hook ran on this device but is missing from the documented "
                                          f"config files ({files}) · {ran} — check for a registration "
                                          "elsewhere, such as in project settings or a plugin")
    other = next((base.refers(h["tokens"], script.name) for h in same
                  if base.refers(h["tokens"], script.name)), None)
    if other:
        return _item("warn", f"Hook {name}", f"A script from another vault is registered: {other}", fix)
    return _item("warn", f"Hook {name}", f"Not registered ({files})", fix)


def _delivery(start: dict | None, status: dict) -> dict | None:
    if status["checks"]["mcp"]:
        return _item("ok", "Delivery", "Verification overview called in the same conversation after the "
                                       "first input.")
    if isinstance(start, dict) and start.get("session"):
        return _item("info", "Delivery", f"session={start['session']} · The project key alone cannot "
                                         "confirm delivery.",
                     None if status.get("mcp_attributed") is False else
                     f"Start a new conversation and send “{activation.CHECK_PROMPT}” as the first message.")
    return None


def _version(vault: Vault, adapter, cli: str | None, ran: dict | None = None) -> dict:
    if adapter.name in ("codex", "antigravity"):
        version = runs.latest_version(ran or {})
        if version:
            return _item("info", "Version", f"Last hook execution {version}")
    if adapter.name == "codex":
        cli = None  # PATH의 독립 설치본은 Desktop의 실행 판본을 알려주지 않는다.
        try:
            configured = response_growth.configured(vault, adapter.name)
            if configured and Path(configured).is_absolute():
                executable = native_cli.resolve(configured)
                version = native_cli.codex_version(executable)
                if version:
                    return _item("info", "Version", f"Configured fork CLI {version}")
        except (OSError, ValueError):
            pass
    try:
        path = conversation_capture.recent_transcript(vault, adapter.name)
        version = adapter.transcript_version(path) if path else None
        if version:
            source = "Most recent conversation started" if adapter.name == "codex" else "Recent conversation"
            return _item("info", "Version", f"{source} {version}")
    except (OSError, ValueError):
        pass
    if cli:
        try:
            r = subprocess.run([cli, "--version"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=10, stdin=subprocess.DEVNULL,
                               creationflags=_NO_WINDOW)
            version = adapter.parse_version(r.stdout.strip())
            if version:
                return _item("info", "Version", f"PATH CLI {version}")
        except (OSError, subprocess.TimeoutExpired):
            pass
    return _item("info", "Version", "Unknown")


BREACH_CLEAR = ("Preview with `osk doctor --repair --plan`. Mechanical repair clears reverified false alerts "
                "and fixes observation sections. Background review resumes within 10 minutes of removal.")
BREACH_STAYS = ("Check the run's `stdout.txt` for the reason a disallowed tool was called. Fix the engine, "
                "then reassess with `osk doctor --repair --plan`.")

_BREACH_UNJUDGED = {"missing": "Cannot reassess because the run is missing from this device.",
                    "changed": "The run's stdout cannot be verified against the original audit. Finding no "
                               "violation in the remaining output does not prove a false positive."}
BREACH_MANUAL = ("To resume, the user must run `fork unseal --harness <name>` in a terminal, review the "
                 "finding and source path, and decide. The agent must never run it on their behalf.")
BREACH_LEGACY = "Inspect the flagged call in stdout.txt together with the user. " + BREACH_MANUAL


def _breach(vault: Vault, adapter) -> dict | None:
    """fork 봉쇄 위반 기록(#323) — 언제, 어느 도구였고, 지금 엔진으로 그 실행을 다시 보면 어떤가. 기록이 있는 동안
    이 하네스의 모든 대화는 세션 안에서 검토되고, 기록은 저절로 풀리지 않는다."""
    entry = worker_preflight.containment_breach(vault, adapter.name)
    if entry is None:
        return None
    try:
        rows = [] if "output" in entry else growth_ledger.ledger_records(vault)
        b = worker_preflight.rejudge_breach(vault, adapter.name, rows)
        if not b:
            return None
    except (OSError, ValueError) as exc:
        return _item("warn", "Fork containment", "A containment violation moved all conversation reviews into the "
                                        f"session. Reassessment failed: {exc}")
    head = ("Since the containment violation recorded at "
            f"{_kst(b['at']) if b['at'] is not None else 'an unknown time'} ({', '.join(b['tools']) or 'No tools'}), "
            "all conversations use in-session review.")
    if b["clear"]:
        return _item("warn", "Fork containment", f"{head} — The current engine finds no violation when rechecking "
                                        f"this run ({b['output']}).",
                     BREACH_CLEAR)
    if b["basis"] == "legacy":
        then = (f"The original rules flag {', '.join(b['tools'])} again. The current engine finds no "
                "violation." if b["reproduced"]
                else ("Even the original rules cannot reproduce the recorded violation. This stdout differs "
                      "from the audited output."))
        return _item("warn", "Fork containment", f"{head} — This record is from v6.2.6 or earlier and lacks the "
                                        f"evidence needed to verify that stdout for {b['output']} matches "
                                        f"the original audit. {then}", BREACH_LEGACY)
    if b["basis"] == "breach":
        return _item("warn", "Fork containment", f"{head} — The current engine also confirms a violation: "
                                        f"{', '.join(b['violations'])} ({b['output']})", BREACH_STAYS)
    return _item("warn", "Fork containment", f"{head} — {_BREACH_UNJUDGED[b['basis']]} ({b['output'] or b['reason']})",
                 BREACH_MANUAL)


def _fork(vault: Vault, adapter) -> dict:
    try:
        executable = response_growth.configured(vault, adapter.name)
        if executable is False:
            return dict(_item("info", "fork", "Per-conversation review is off."), issue="disabled")
        if not executable:
            # A present null is an explicit --no-fork. A missing key still needs setup.
            issue = ("disabled" if adapter.name in response_growth.settings(vault)
                     else "configure" if native_cli.find(adapter) else "install")
            item = _item("info", "fork", "Background fork review is not configured to use your subscription "
                                          "— reviews run in-session at turns 9 and 15",
                         "To enable it, set the CLI path in .osk/response-growth.json as described in the 'Per-conversation "
                         "review hook' section of SETUP")
            return dict(item, issue=issue)
        if (breach := _breach(vault, adapter)) is not None:
            return dict(breach, issue="check")
        verdict = response_growth.check(vault, adapter.name, None, None, os.getcwd())
        issue = verdict.get("issue", "check")
        if issue == "install" and native_cli.find(adapter):
            issue = "configure"
    except (OSError, ValueError) as exc:
        return dict(_item("warn", "fork", f"Could not evaluate the configuration — {exc}"), issue="unknown")
    if verdict["mode"] == "background":
        return _item("ok", "fork", "Subscription CLI check passed. Review is scheduled after every 9 Stop "
                     "events for successful final answers. Check a specific chat with "
                     f"`fork doctor --harness {adapter.name} --session ID`")
    return dict(_item("warn", "fork", f"Using in-session review — {verdict.get('reason')}",
                      f"Run `fork doctor --harness {adapter.name}` to see the evidence"), issue=issue)


def _activation_item(adapter, status: dict, verify: bool) -> dict:
    state = status["state"]
    detail = f"{state} · {status['detail']}"
    if state == "active":
        return _item("ok", "Activation", detail)
    if status["applied"] and not status["used"] and not any(status["checks"].values()):
        detail = "Settings applied · Awaiting first-turn verification · " + detail
    if state == "unused" and not verify:
        return _item("info", "Activation", "App not connected to this vault")
    fix = (f"Send “{activation.CHECK_PROMPT}” first in a new conversation, then run "
           f"doctor --harness {adapter.name} --verify.")
    if state == "untrusted":
        fix = f"Review the affected entries under {adapter.title} below."
    elif state in {"unused", "hooks_only", "mcp_only"}:
        fix = f"Review the connection plan with setup.py --harness {adapter.name}."
    elif status.get("mcp_attributed") is False:
        fix = f"Check the MCP launch arguments under {adapter.title} below before verifying again."
    elif state == "partial":
        fix = "Check the hook details and recent history below. " + fix
    elif state == "pending" and status.get("trust_unknown"):
        fix = "Check the affected hook in /hooks, then repeat verification."
    elif state == "pending" and all(v for k, v in status["checks"].items() if k != "capture"):
        fix = ("Wait briefly for asynchronous capture to finish and repeat the command. If the issue persists, "
               "run doctor --vault.")
    defect = state in {"untrusted", "mcp_only", "hooks_only", "partial"}
    return _item("fail" if verify and defect else "warn", "Activation", detail, fix)


def _hook_history(status: dict) -> list[dict]:
    """Report retained observations separately from the current registration and activation test."""
    history = status.get("history") or {}
    items = []
    duration = history.get("last_start_seconds")
    if duration is not None:
        items.append(_item("info", "SessionStart timing", f"Last completed run took {duration:.2f} s"))
    if history.get("missing_start") or history.get("missing_stop") or history.get("incomplete_start"):
        summary = (f"Chats with no recorded Start: {history['missing_start']} · "
                   f"Missing Stop: {history['missing_stop']} · "
                   f"Start without a completion record: {history['incomplete_start']}")
        if history.get("possible_timeout"):
            summary += f" · Possible timeouts: {history['possible_timeout']}"
        if history.get("latest_gap_at"):
            summary += f" · Last observed {_kst(history['latest_gap_at'])}"
        items.append(_item("info", "Hook history", summary))
    return items


def _hook_items(vault: Vault, adapter, hooks, ours, trust, ran) -> list[dict]:
    items = []
    if adapter.name == "codex" and ours and not trust:
        items.append(_item("info", "Codex hook trust", "Live trust status unknown. Only local settings could be checked.",
                           "Open /hooks in Codex to check the current status of the osk entries."))
    for event, name in adapter.events.items():
        item = _hook(vault, adapter, event, hooks, ran.get(event))
        if adapter.name != "codex":
            items.append(item)
            continue
        affected = [_codex_hook_issue(h, reason) for h in ours if h["event"] == name
                    and (reason := base.hook_issue(h, trust))]
        if not affected or item["level"] == "fail":
            items.append(item)
        items.extend(affected)
    return items


def _host(vault: Vault, adapter, records: dict, verify: bool = False, *, brief: bool = False) -> dict:
    head = {"harness": adapter.name, "title": adapter.title}
    prefix = adapter.name + "/"
    ran = {k[len(prefix):]: v for k, v in records["runs"].items()
           if k.startswith(prefix) and isinstance(v, dict)}
    servers, hooks, errors = adapter.registrations()
    mine, ours = activation.wiring(vault, adapter, servers, hooks)
    trust = worker_preflight.codex_hook_trust(vault, ours) if adapter.name == "codex" else {}
    status = activation.assess(vault, adapter, mine, ours, trust)
    head.update(activation=status, registered=bool(mine or ours),
                config_unreadable=bool(errors), seen=bool(ran or status["used"]))
    if not brief:
        head["summary"] = _activation_item(adapter, status, verify)
    if adapter.name == "codex":
        head["trust_needed"] = any(base.hook_issue(h, trust) == "no_record" for h in ours)
        head["codex_apps"] = activation.codex_apps(vault, adapter, mine, ours, trust)
        head["codex_registration"] = activation.assess(vault, adapter, mine, ours, trust, registration_only=True)
    blocked = adapter.fork and worker_preflight.containment_breach(vault, adapter.name)
    if not (mine or ours or ran or errors or status["used"] or blocked):
        return {**head, "in_use": False,
                "items": [_item("info", "Installation", "No record of a connection to this vault")]}
    mcp = _mcp(vault, adapter, servers)
    hooks_check = _hook_items(vault, adapter, hooks, ours, trust, ran)
    head["mcp_failed"] = any(i["level"] == "fail" for i in mcp)
    head["hooks_failed"] = any(i["level"] == "fail" for i in hooks_check)
    fork = _fork(vault, adapter) if adapter.fork else None
    if fork:
        head["fork_issue"] = fork.get("issue")
    if brief:
        return head
    items = [_item("warn", "Config read", e) for e in errors] + mcp + hooks_check
    now = time.time()
    for event in adapters.SCRIPTS:
        at = records.get("duplicates", {}).get(prefix + event)
        if isinstance(at, (int, float)) and 0 <= now - at < DUP_RECENT:
            items.append(_item("warn", f"Duplicate {adapter.events[event]} calls",
                               "Overlapping registrations — osk received the same call twice and processed "
                               f"it once (last duplicate: {_kst(at)})",
                               _ONE + (". If the config file lists only one registration, check project "
                                       "settings, plugins, and other sources")))
    items += _hook_history(status)
    if status.get("mcp_attributed") is False:
        items.append(_item("warn", "MCP attribution",
                           f"The server is registered, but OSK cannot verify calls from {adapter.title}.",
                           f"Use `--harness {adapter.name}` after mcp_server.py in the server arguments. "
                           f"Keep existing permissions and restart {adapter.title}."))
    delivery = _delivery(ran.get("start"), status)
    if delivery:
        items.append(delivery)
    items.append(_version(vault, adapter, shutil.which(adapter.cli), ran))
    if fork:
        items.append(fork)
    return {**head, "in_use": True, "items": items}


# 옛 형식 셋의 이행(Mechanism §5 4항)
V54, V52, V56 = ("Non-node derived-from → observation line (v5.4)", "Citation records in the old location → `_cited/` at the "
                                                   "vault root (v5.2)",
                 "Observation heading: `## 근거` → `# 관측` (v5.6)")
HELD_FIX = ("Legacy format left unmigrated. The engine cannot read it. Review the node and fix the reported "
            "issue manually by adding observation lines, removing entries or renaming the heading.")


def _migrations(vault: Vault, *, idx=None) -> list[tuple[str, object, object]]:
    """호환성·일괄 이행 — (이름, 계획, 적용). 체제가 바뀌어 옛 표기·자리를 옮겨야 하면 여기에 더한다
    (2026-11-09 사용자 결정): 점검은 `osk doctor`가 읽기만 하고, 적용은 `osk doctor --migrate`가 이 순서로 한다.
    대상(자리·해시)은 이 호출에서 정하고 쓰기 전에 다시 대조한다. 근거 절
    이행이 기록 이관보다 먼저다 — 라운드 날짜를 기록의 지금 경로에 대한 git blame으로 정하므로, 먼저
    옮긴 기록은 거기서 추적되지 않아 그 항목이 보류된다. 앞 이행이 만든 표기는 뒤 이행이 받는다."""
    return [(V54, lambda: em.plan(vault, idx=idx)["nodes"],
             lambda targets: em.apply(vault, expect=targets)),
            (V52, lambda: raw.consolidate(vault),
             lambda targets: raw.consolidate(vault, apply=True, expect=targets)),
            (V56, lambda: em.heading_plan(vault, idx=idx),
             lambda targets: em.heading_apply(vault, expect=targets)),
            ("Match observation line dates to the dates of the original turns (v6.2)", lambda: em.date_plan(vault, idx=idx),
             lambda targets: em.date_apply(vault, expect=targets)),
            ("Merge duplicate observation lines from fork copies (v6.2)", lambda: em.dedup_plan(vault, idx=idx),
             lambda targets: em.dedup_apply(vault, expect=targets)),
            (em.TWO_COL, lambda: em.two_col_plan(vault, idx=idx),
             lambda targets: em.two_col_apply(vault, expect=targets)),
            (ml.TITLE, lambda: ml.plan(vault), lambda targets: ml.apply(vault, expect=targets))]


MIGRATE_FIX = ("Preview with `osk doctor --migrate --plan`. "
               "Run `osk doctor --migrate` to apply the current migrations immediately.")


def _targets(name: str, rows: list[dict] | dict, holds: dict[str, dict]) -> list[list[str]]:
    """같은 계획에서 확인할 대상과 필수 이행 보류를 함께 추린다."""
    if name == V52:
        for item in rows["held"]:
            holds[item["path"]] = {**item, "migration": name}
        return [[m["from"], m["hash"]] for m in rows["files"]]
    em.collect_holds(holds, name, rows)
    return [[n["path"], n["before"]] for n in rows if n["new"] is not None]


def _due(vault: Vault, *, idx=None) -> tuple[list[tuple[str, int | str]], list[tuple[str, str]], list[dict]]:
    """한 계획에서 이행 대상 수와 남은 보류 사유를 함께 읽는다. 기록 충돌은 `_vault_items`가 알린다."""
    due, old_holds, blocked = [], [], {}
    for name, plan, _apply in _migrations(vault, idx=idx):
        try:
            rows = plan()
            count = len(_targets(name, rows, blocked))
            if not count and name == V54:
                old_holds += [(n["path"], f"`{it['entry']}` — {it['reason']}")
                              for n in rows if not n.get("pending_distillation")
                              for it in n["items"] if it["action"] == "hold"]
            if not count and name == V56:
                old_holds += [(n["path"], n["reason"]) for n in rows if not n.get("pending_distillation")]
            due.append((name, count))
        except Exception as exc:      # 격리: 진단 항목 하나의 판독 실패가 나머지 진단을 막지 않는다
            due.append((name, f"{type(exc).__name__}: {exc}"))
    return due, old_holds, list(blocked.values())


def _migration_hold_items(holds: list[dict]) -> list[dict]:
    """이행 장부와 노드의 보류 사유를 `doctor --vault`에 숨기지 않고 노출한다(#491 Step 4)."""
    if not holds:
        return []
    detail = _first([f"{h['path']}({h['reason']})" for h in holds], 2)
    return [_item("warn", "Deferred migrations", f"Items: {len(holds)} — {detail}",
                  "Resolve the reasons for deferral, then rerun `osk doctor --migrate`.")]


def _vault(vault: Vault, plans=None) -> list[dict]:
    """옮길 대상이 더 없으면 남은 옛 형식의 자리와 보류 사유를 알린다."""
    due, old_holds, blocked = plans if plans is not None else _due(vault)
    items = []
    for name, n in due:
        if isinstance(n, str):
            items.append(_item("info", name, f"Read failed — {n}"))
        else:
            items.append(_item("warn", name, f"Items to migrate: {n}", MIGRATE_FIX) if n
                         else _item("ok", name, "Nothing to migrate"))
    items += [_item("warn", "Deferred legacy formats", f"{path} — {why}", HELD_FIX) for path, why in old_holds]
    return items + _migration_hold_items(blocked)


def _review_id(plan: dict) -> str:
    """현재 호출이 본 계획의 식별자. 다른 호출이 남긴 확인표는 읽지도 쓰지도 않는다."""
    return core.sha256_bytes(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode())


def _plan_protected_regions(vault: Vault, migrations: list) -> list[str]:
    return sorted({r for name, rows in migrations if name != ml.TITLE for path, _h in rows
                   for r in approvals.containing_regions(vault, path)})


def _held_migrate_result(applied: list, holds: list[dict]) -> tuple[dict, int]:
    return {"ok": False, "applied": applied, "held": holds,
            "instruction": "Some migrations remain deferred. Resolve the reported issues, then rerun `osk "
                           "doctor --migrate`."}, 1


def migrate(vault: Vault, *, plan_only: bool = False) -> tuple[dict, int]:
    """한 번의 실행에서 대상과 원본 해시를 정하고 이행마다 잠금 안에서 다시 대조한다.
    앞선 이행이 바꾼 노드는 그 결과 해시를 이어받는다. `--plan`은 같은 목록과 보류 사유만 낸다."""
    if not plan_only:
        ml.recover_moves(vault)
    migrations, blocked = [], {}
    steps = _migrations(vault)
    for name, read, _ in steps:
        if found := _targets(name, read(), blocked):
            migrations.append([name, found])
    holds = list(blocked.values())
    plan = {"root": str(vault.root), "migrations": migrations}
    if plan_only:
        regions = _plan_protected_regions(vault, migrations)
        return {"ok": True, "applied": [], "plan": plan, "review_id": _review_id(plan),
                **({"held": holds} if holds else {}),
                **({"protected_regions": regions} if regions else {})}, 0
    if not migrations:
        return _held_migrate_result([], holds) if holds else ({"ok": True, "applied": []}, 0)
    targets = dict(migrations)
    if set(targets) != {ml.TITLE}:
        rechecks.ensure_baseline(vault, carry=True)
    after: dict[str, str] = {}
    done = []
    for name, _read, apply in steps:
        if name in targets:
            result = apply([[p, after.get(p, h)] for p, h in targets[name]])
            after.update(result.pop("after", {}))
            done.append({"migration": name, **result})
    remaining_holds = em.migration_holds(vault) + [h for h in holds if h.get("migration") == V52]
    report, code = _held_migrate_result(done, remaining_holds) if remaining_holds else ({"ok": True, "applied": done}, 0)
    return {**report, "review_id": _review_id(plan)}, code


REPAIR_FIX = ("Preview with `osk doctor --repair --plan`. Run `osk doctor --repair` to fix observation "
              "sections and lift reverified false containment alerts immediately.")

REPAIR_REST = ("Find sources for the remaining lines and rewrite them in the observation section using the "
               "required format. `osk doctor --repair` lists each task in `.osk/evidence-repair-orders.md`. "
               "Only at the user’s request, `osk doctor --repair unsourced` moves unverifiable lines to `## "
               "Unverified observations` in the body and removes it from evidence only.")
REPAIR_ORDERS = ("Follow the instructions in `work_order.file` for each remaining item. Steps vary by `work_order.kinds`. "
                 "Conversation references include candidate turns to cite. Find the sources, fix the lines "
                 "and preview again with `--plan`. Obtain the user’s permission before "
                 "running `osk doctor --repair unsourced`. Their text stays in `## Unverified observations` "
                 "in the body and no longer counts as evidence.")


def repair_plan_path(vault: Vault) -> Path:
    """수리 계획의 전수 목록 — 이 기기의 `.osk/`에만 둔다."""
    return vault.root / ".osk" / "evidence-repair-plan.md"


def repair_orders_path(vault: Vault) -> Path:
    """남는 줄의 수리 지시서 — 이 기기의 원본 대화에서 찾은 것이 실리므로 이 기기의 `.osk/`에만 둔다."""
    return vault.root / ".osk" / "evidence-repair-orders.md"


def _work_order(vault: Vault, items: list[dict], demote: bool) -> dict:
    """남는 것마다의 지시서를 적고 보고에 실을 것을 낸다. 남는 것이 없으면 옛 지시서를 지운다 — 다 고친 뒤에
    남은 파일을 다시 따르지 않게 한다."""
    found, path = eo.orders(vault, items), repair_orders_path(vault)
    if not found:
        path.unlink(missing_ok=True)
        return {}
    core.atomic_write(path, "\n".join(eo.lines(vault, found, core.now_kst()[:10], demote)).encode("utf-8"))
    kinds = eo.kinds(found)
    instruction = ("Follow `work_order.file` and ask the user to distinguish prose from observation rows."
                   if set(kinds) == {"mixed"} else REPAIR_ORDERS)
    return {"work_order": {"file": core.posix_rel(path, vault.root), "kinds": kinds},
            "remaining_instruction": instruction}


def _repair_report(items: list[dict], demote: bool) -> dict:
    """수와 노드마다의 작업·보류 사유. 로컬 지시서는 적용할 때만 갱신한다."""
    nodes = [{"path": it["path"], "actions": dict(Counter(a["action"] for a in it["actions"])),
              "remaining": len(it["remaining"]), **({"held": it["reason"]} if it.get("reason") else {})}
             for it in items]
    return {"mode": "unsourced" if demote else "mechanical", "counts": er.counts(items), "nodes": nodes}


def _containment_clears(vault: Vault) -> list[dict]:
    """기록 당시와 같은 실행 출력이 지금 엔진의 검사를 통과해야 수리 계획에 넣는다."""
    return [item for item in worker_preflight.containment_status(vault) if item["basis"] == "clean"]


def _containment_lines(clears: list[dict]) -> list[str]:
    if not clears:
        return []
    return ["## Fork containment records to remove", "",
            "The current engine found no violation in the run's `stdout.txt`. Removing this record resumes "
            "background reviews for the harness.", "",
            *(f"- {c['harness']} — recorded {_kst(c['at'])} ({', '.join(c['tools']) or 'No tools'}), run `"
              f"{c['output']}`"
              for c in clears), ""]


def repair(vault: Vault, demote: bool = False, *, plan_only: bool = False) -> tuple[dict, int]:
    """관측 절을 한 번에 고친다. 명시적인 `unsourced`만 출처 미확인 줄을 본문으로 내린다.
    기계 수리에서만 재검증한 fork 차단도 해제한다. 미리 보기는 변경 내용만 반환한다.
    적용할 때 로컬 계획서와 후속 지시서를 먼저 남긴다. 노드와 차단 기록은 각각 잠금 안에서
    이 호출이 정한 대상과 해시를 다시 확인한다."""
    items = er.plan(vault, demote)
    report, todo = _repair_report(items, demote), er.targets(items)
    clears = [] if demote else _containment_clears(vault)
    if clears:
        report["containment"] = clears
    plan = {"root": str(vault.root), "mode": report["mode"], "nodes": todo,
            **({"containment": [[c["harness"], c["at"], c["output"], c["evidence"]] for c in clears]} if clears else {})}
    listing = [*(er.manifest_lines(items, core.now_kst()[:10]) if items else []), *_containment_lines(clears)]
    if plan_only:
        regions = sorted({r for path, *_ in todo for r in approvals.containing_regions(vault, path)})
        return {"ok": True, "applied": None, "plan": plan, "review_id": _review_id(plan), "details": listing,
                **report, **({"protected_regions": regions} if regions else {})}, 0
    if todo or clears:
        path = repair_plan_path(vault)
        core.atomic_write(path, "\n".join(listing).encode("utf-8"))
        report.update(plan_file=core.posix_rel(path, vault.root), review_id=_review_id(plan))
    report.update(_work_order(vault, items, demote))
    applied = None
    if todo:
        rechecks.ensure_baseline(vault, carry=True)
        applied = er.apply(vault, expect=todo, demote=demote)
        applied.pop("after", None)
    cleared = [c["harness"] for c in clears if worker_preflight.clear_containment_breach(
        vault, c["harness"], c["at"], clean_evidence=c["evidence"], clean_output=c["output"])]
    return {"ok": True, "applied": applied, **report, **({"containment_cleared": cleared} if clears else {})}, 0


def _repair_counts(vault: Vault, *, idx=None) -> dict[str, int]:
    """`--repair`가 기계로 고칠 것과 그 뒤에도 남는 위반의 수 — 갱신 보고가 싣는다(`health`)."""
    c = er.counts(er.plan(vault, idx=idx))
    return {"mechanical": sum(c[a] for a in er.ACTIONS), "unsourced": c["remaining"]}


def _repair_items(vault: Vault) -> list[dict]:
    """관측 절 수리의 점검 항목 — 기계로 고칠 것이 있으면 경고, 출처를 찾아야 할 것만 남았으면 정보다."""
    c = er.counts(er.plan(vault))
    fixable = sum(c[a] for a in er.ACTIONS)
    if not (fixable or c["remaining"]):
        return []
    return [_item("warn" if fixable else "info", "Observation section repair",
                  f"Automatic fixes: {fixable} · Nodes: {c['nodes']} · Remaining violations: {c['remaining']}",
                  REPAIR_FIX if fixable else REPAIR_REST)]


def apps(vault: Vault, current: str | None = None) -> dict:
    """Only the connection checks. No vault checks, repairs or session-start side effects."""
    records = runs.read(vault)
    hosts = [_host(vault, a, records, brief=True) for a in adapters.ADAPTERS]
    return app_status.build(vault, hosts, current)


def report(vault: Vault, only: str | None = None, *, verify: bool = False) -> dict:
    """호스트별 점검 결과. `only`는 하네스 이름 하나로 좁힌다."""
    records = {**runs.read(vault), "duplicates": runs.duplicates(vault)}
    engine = _engine(vault, records)
    measured = health_check.status(vault)
    phase = measured["state"]
    if phase != "current":
        engine.append(_item("warn" if phase == "failed" else "info", "Last vault check", phase,
                            "Run doctor --vault for a fresh check." if phase != "running" else None))
    content = _vault(vault)
    hosts = [_host(vault, a, records, verify) for a in adapters.ADAPTERS if only in (None, a.name)]
    items = engine + content + [i for h in hosts for i in [h["summary"], *h["items"]]]
    counts = {level: sum(i["level"] == level for i in items) for level in LEVELS}
    confirmed = bool(hosts) and all(h["activation"]["state"] == "active" for h in hosts)
    return {"ok": not counts["fail"] and (not verify or confirmed), "root": str(vault.root), "counts": counts,
            "engine": engine, "vault": content, "hosts": hosts, "verify": verify, "measurement": measured,
            **({"app_status": app_status.build(vault, hosts)} if only is None else {})}


def _section(lines: list, title: str, items: list) -> None:
    lines.append(title)
    for i in items:
        lines.append(f"  {i['level']:<4}  {i['check']} — {i['detail']}")
        if i.get("fix"):
            lines.append(f"        → {i['fix']}")


def _verdict(c: dict) -> str:
    return f"Verdict: Failed {c['fail']} · Warning {c['warn']} · Info {c['info']} · OK {c['ok']}"


def text(rep: dict) -> str:
    lines = [f"osk doctor — {rep['root']}"]
    _section(lines, "Activation", [{**h["summary"], "check": h["title"]} for h in rep["hosts"]])
    _section(lines, "Engine", rep["engine"])
    _section(lines, "vault migration", rep["vault"])
    for h in rep["hosts"]:
        _section(lines, h["title"], h["items"])
    lines.append(_verdict(rep["counts"]))
    if rep["verify"] and not rep["ok"]:
        lines.append("Activation check failed")
    return "\n".join(lines) + "\n"


# ── 저장소 점검 (`doctor --vault`) ─────────────────────────────────────────────
# 연결이 아니라 vault의 내용을 본다 — 판이 오르며 옛 형식이 된 것(이전), 검증기가 잡는 형식 문제,
# 정기 검토가 닫지 못하고 남긴 일(잔재), 대화 검토 적체. 읽기만 한다 — 이전은 `--migrate`(위)가 하고,
# 판단이 드는 나머지는 고칠 자리를 알린다.
_EDIT = "Read the node with read_node and fix it with update_node"
_FIX = {"Evidence section": "See `Observation section repair` below. Preview with `osk doctor --repair --plan`.",   # 검사 이름 → 고치는 길
        "Legacy formats": MIGRATE_FIX, validate.LEGACY_3COL_CHECK: MIGRATE_FIX}


def _first(errs: list, n: int = 3, total: int | None = None) -> str:
    """앞의 `n`건과 나머지의 수. `total`은 목록이 잘려 왔을 때의 전체 건수다."""
    total = len(errs) if total is None else total
    return " / ".join(map(str, errs[:n])) + (f" and {total - n} more" if total > n else "")


def _failure(name: str, errs: list, total: int, *, idx) -> dict:
    """검증기의 실패 하나 — 전체 건수와 앞의 세 건, 그리고 그 검사를 고치는 길."""
    fix = _FIX.get(name, _EDIT)
    if name.startswith("Node contract"):
        pending = [f"{title} — {contract.missing_message(fields, title)}" for title, fields in idx.incomplete_notes()]
        if pending:
            fix = _first(pending)
    return _item("fail", f"Validation: {name}", f"Errors: {total} — {_first(errs, total=total)}", fix)


def _fmt_size(n: int) -> str:
    if n >= 1 << 20:
        return f"{n / (1 << 20):.1f} MB"
    if n >= 1 << 10:
        return f"{n / (1 << 10):.1f} KB"
    return f"{n} B"


def _ledger_stats(vault: Vault) -> list[dict]:
    """대장 파일별 크기와 판독 시간을 잰다(#319)."""
    if not vault.ledger.is_dir():
        return []
    parts = []
    for p in sorted(vault.ledger.glob("*.jsonl")):
        try:
            size = p.stat().st_size
            t0 = time.perf_counter()
            rows = core.ledger_read(p)
            ms = int((time.perf_counter() - t0) * 1000)
            parts.append(f"{p.name} {_fmt_size(size)} (rows: {len(rows)}, {ms} ms)")
        except (OSError, ValueError) as exc:
            parts.append(f"Failed to read {p.name} ({type(exc).__name__})")
    return [_item("info", "Ledger size", " · ".join(parts))] if parts else []


def _vector_status(vault: Vault) -> list[dict]:
    """로컬 의미 검색 색인 상태(#413). opt-in이므로 미준비는 정보로만 알린다."""
    st = search_vectors.status(vault)
    state, model, docs, idx_n, miss = st["state"], st["model"], st["documents"], st["indexed"], st["missing"]
    if state == "unprepared":
        return [_item("info", "Semantic index", f"Not ready (opt-in · {docs} documents, {model} on local Ollama)",
                      "osk.cli search-index")]
    if state == "error":
        return [_item("warn", "Semantic index", f"Read failed — {st['error']}", "osk.cli search-index")]
    size = _fmt_size(st["size"])
    if state == "ready":
        return [_item("info", "Semantic index", f"Ready ({idx_n}/{docs} documents · {size} · {model})")]
    if state == "stale":
        return [_item("info", "Semantic index", f"Pending updates: {miss} ({idx_n}/{docs} documents · {size})", "osk.cli search-index")]
    if state == "model_changed":
        return [_item("warn", "Semantic index", f"The local version of {model} has changed — only lexical search is "
                                       "available until the index is rebuilt",
                      "osk.cli search-index")]
    return [_item("info", "Semantic index", f"{idx_n}/{docs} documents cached ({size}) · local Ollama is not "
                                   "responding (falling back to lexical search)")]


def _hub_summaries(vault: Vault) -> list[dict]:
    """상투어·동어반복 요약이 남은 Scope·Domain 허브 점검(#437). 읽기만 하며 비차단 정돈 안내다."""
    bad = []
    for p, kind in placement.iter_nodes(vault):
        if kind[0] not in ("scope", "domain") or not placement.is_hub(p):
            continue
        try:
            sm = str(contract.parse(p).meta.get("summary", ""))
        except (OSError, ValueError):
            continue
        if node_checks.hub_summary_feedback(p, sm):
            bad.append(p.stem)
    if not bad:
        return []
    return [_item("info", "Hub summaries", f"Hubs with generic or repetitive summaries ({len(bad)}) — {_first(bad, 5)}",
                  "These summaries appear unchanged in the knowledge map (MOC) at session start. Review "
                  "each hub's child nodes, then use update_node(name=..., summary=...) to replace its "
                  "summary with specific topic keywords (80 characters max).")]


def _checked(vault: Vault, read_tools, idx) -> tuple:
    """검증을 돌리고 그 결과를 이 기기에 남긴다(`health_check.record`). 세션 시작의 점검 알림이 그 기록을
    읽으므로, 고친 뒤 `doctor --vault`를 돌리면 알림이 그 자리에서 사라진다."""
    started = time.time()       # 결과는 재기 시작한 시각으로 가린다 — 늦게 끝난 옛 점검이 이것을 덮지 않는다
    # 하루 한 번의 점검과 같은 이름으로 남긴다. 보이는 이름은 노드 수를 품어, 같은 실패가 새 문제로 다시 뜬다.
    rep = validate.run(vault, read_tools, full=True, idx=idx)
    plans = _due(vault)
    queue = []  # Keep cursors for the detailed report only. Never cache them in the health record.
    usage = health_check.collect(vault, started,
                                 {k: n for k, n in plans[0] if isinstance(n, int)},
                                 {k: n for k, n in plans[0] if isinstance(n, str)}, queue=queue)
    health_check.record(vault, rep["verdict"], rep["fail_counts"], started, usage=usage)
    return rep, plans, usage, queue


def told(vault: Vault, said: str) -> dict:
    """`doctor --told <표>` — 점검 실패 알림을 에이전트가 사용자에게 전했다고 적는다(`health_check`)."""
    if said.startswith("activation:"):
        name = said.split(":")[1]
        if name not in adapters.NAMES:
            return {"ok": False}
        status = activation.warning_status(vault, name, said)
        if status == "already_resolved":
            return {"ok": True, "status": status, "recorded": False}
        return {"ok": status == "current" and notices.mark(vault, said)}
    if said.startswith("containment:"):
        current, _ = notices.blocked(worker_preflight.containment_status(vault))
        return {"ok": said == current and notices.mark(vault, said)}
    return health_check.acknowledge(vault, said)


# 엔진이 다 읽고 거부한 포착은 사용자도 에이전트도 그 대화에서 풀 수 없다 — 엔진이 고쳐져야 한다
_BLOCKED_FIX = {"refused": "The same source will be rejected at the same point on every retry. Do not "
                           "recover conversations individually. Show the user the types and counts and "
                           "report an engine defect."}


def _uncounted(k: dict) -> str:
    """세지 못한 대화를 작은 수로 대신하지 않는다 — 훅이 센 입력은 그 대화들의 하한으로만 적는다."""
    return (f"Conversations with missing or unreadable transcripts: {k['uncounted']}. "
            f"Turn count unknown. Unreviewed inputs counted by hooks: at least {k['prompts']}." if k["uncounted"] else "")


def _sources(k: dict) -> list[str]:
    """원본 전사에 대해 본 것만 말한다 — 남아 있음을 본 건, 없음을 본 건, 알아내지 못한 건."""
    held = k["conversations"] - k["missing"] - k["unseen"]
    return [(f"Conversations with transcripts still on this device: {held}. Their turns are intact. "
             "Resolve the issue before the harness removes old transcripts.") if held else "",
            f"Conversations with no transcript on this device: {k['missing']}. Uncaptured "
            "turns cannot be recovered here."
            if k["missing"] else "",
            f"Transcripts of unknown availability: {k['unseen']}. Multiple matches for an ID "
            "or a read failure may be responsible. Their absence is unconfirmed." if k["unseen"] else ""]


def _blocked_items(kinds: list[dict]) -> list[dict]:
    """포착이 막힌 대화 — 종류마다 한 줄(`conversation_capture.blocked_kinds`). 가장 최근에 저장된 커서의
    오류 하나로 전체를 말하지 않는다: 하루 묶음이 같은 커서를 날마다 다시 저장하므로 늘 같은 종류만 보인다.
    검토에 오르지 못한 일은 전사에서 센 턴으로 말한다 — 턴 ID로 센 하한임을 함께 적는다
    (`conversation_capture._turns`): 부모와 같은 턴을 다른 글로 지닌 사본의 턴은 이 수에 들지 않는다. 잃은
    것이 없다는 말은 원본 전사가 이 기기에 남아 있음을 본 종류에만 한다."""
    items = []
    for k in kinds:
        ended = (f"Completed conversations: {k['ended']}. In-session reviews at turns 9 and 15 will not "
                 "recur. A scheduled run can review them once capture resumes."
                 if k["ended"] else "")
        items.append(_item(
            "warn", "Capture blocked",
            f"{k['kind']} — {'·'.join(k['harnesses'])} · Conversations: {k['conversations']} (ended: "
            f"{k['ended']} · Untracked turns across all cursors: at least {k['turns']} of {k['held']} "
            "transcript turns by turn ID"
            + "".join(f" · {part}" for part in (_uncounted(k), f"Missing sources: {k['missing']}" if k["missing"] else "",
                                                f"Unverified sources: {k['unseen']}" if k["unseen"] else "") if part)
            + ")",
            _BLOCKED_FIX.get(k["state"], k["next_action"])
            + "".join(f" · {part}" for part in (ended, *_sources(k)) if part)))
    return items


def _backlog_items(vault: Vault, stuck: list[dict], queue=None) -> list[dict]:
    """대화 검토 적체 — 정기 실행이 지금 검토할 수 있는 것과, 포착이 막혀 그 수에 들지 못한 것."""
    try:
        b = growth_daily.backlog(vault, stuck, queue=queue)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [_item("info", "Conversation review backlog", f"Could not count the backlog — {type(exc).__name__}: {exc}")]
    out = b["blocked"]
    outside = (f" · Excludes at least {out['turns']} untracked turns in {out['conversations']} "
               "conversations with blocked capture (lower bound by turn ID)"
               + (f" — {_uncounted(out)}" if out["uncounted"] else "") if out["conversations"] else "")
    if b["conversations"]:
        unit = (f"average measured over the last {b['measured_batches']} Scope batches" if b["measured_batches"]
                else "initial estimate, no measurements yet")
        return [_item("info", "Conversation review backlog",
                      f"Conversations due for scheduled review: {b['conversations']} · turns: {b['turns']} — estimated "
                      f"Scope batches: {b['batches']} · estimated tokens: {b['tokens']:,} ("
                      f"{b['unit_tokens']:,} per batch, {unit}){outside}",
                      growth_daily.BACKLOG_COMMAND)]
    return [_item("info", "Conversation review backlog", "No conversations due for scheduled review" + outside)] if outside else []


def _cited_secret_items(warnings: dict) -> list[dict]:
    """과거 인용 기록(`_cited/`·`_raw/`)의 비밀값 감사 경고 항목(Mechanism §9 4항)."""
    hits = warnings.get("cited_secrets") or []
    if not hits:
        return []
    return [_item(
        "warn", "Citation record secret audit",
        f"Secret patterns matched in {len(hits)} historical citation files — {_first(hits, 2)}",
        "Immediately revoke and rotate any credentials that are still valid. Citation records are "
        "immutable. Do not edit the originals directly.")]


def _usage_items(usage: dict) -> list[dict]:
    items = []
    growth = usage["growth"]
    for name, a in sorted(growth.get("apps", {}).items()):
        writes = f"{a['created']} created, {a['updated']} updated"
        if a["unknown_writes"]:
            writes += f", {a['unknown_writes']} unverified"
        briefs = a.get("scope_brief", a.get("summary", 0))
        pb_u = a.get("preserved_brief_updated", 0)
        pb_n = a.get("preserved_brief_not_needed", 0)
        pb_j = a.get("preserved_brief_unjudged", 0)
        pb_note = (f" · post-preserved briefs: {pb_u} updated, {pb_n} not needed, {pb_j} unjudged"
                   if (pb_u or pb_n or pb_j) else "")
        items.append(_item("info", f"Conversation history ({name})",
                           f"On this device, {a['conversations']} chats with {a['inputs']} inputs · "
                           f"{a['captured_turns']} tracked turns · {a['eligible_turns']} turns ready for review · "
                           f"{a['reviews']} review decisions · {a['preserved']} preserved, {briefs} scope briefs, "
                           f"{a['no_value']} with nothing to save, {a['deferred']} deferred{pb_note} · "
                           f"note writes: {writes}"))
        if a["projectless"]:
            items.append(_item("info", f"Project folders ({name})", f"Chats without a project: {a['projectless']}",
                               "Open a dedicated folder to group future chats."))
    # OSK gets through these by itself, or nobody can fill them in. They raise no alert (`usage_health.collect`).
    failed, week, four_weeks, skipped = (
        sum(a[key] for a in growth.get("apps", {}).values())
        for key in ("repeated_failures", "idle_week", "idle_four_weeks", "skipped_turns"))
    if skipped:
        items.append(_item("info", "Turns not captured",
                           f"Turns: {skipped}. They ended without an input or a reply that OSK can read. The other "
                           "turns of those chats are reviewed as usual."))
    if failed:
        items.append(_item("info", "Repeated review failures",
                           f"Chats: {failed}. Each is reviewed in the chat, then retried in the background a day after "
                           "its last failure. Scheduled review, where it runs, takes the chats that have ended."))
    if week:
        items.append(_item("info", "Unreviewed chats idle for a week",
                           f"Chats: {week} (four weeks or longer: {four_weeks}). Scheduled review, where it runs, works "
                           "through older chats over about four weeks. Only a longer wait raises a notice."))
    if legacy := growth.get("legacy_eligible_turns"):
        items.append(_item("info", "Older stored turns",
                           f"The backlog includes {legacy} stored {'turn' if legacy == 1 else 'turns'} "
                           "from runs excluded from app activity."))
    if growth["state"] == "unobserved":
        items.append(_item("info", "Conversation history", "No activity recorded on this device."))
    b = usage["backup"]
    if b["state"] == "observed":
        push = _kst(b["last_push"]) if b.get("last_push") else "unconfirmed"
        items.append(_item("info", "Backup",
                           f"Local commit: {'yes' if b['has_commit'] else 'none'} · "
                           f"uncommitted changes: {'yes' if b['dirty'] else 'no'} · "
                           f"origin: {'configured' if b['origin'] else 'none'} · last recorded push: {push}. "
                           "A separate current copy cannot be verified."))
        if b.get("sync_failing_since"):
            items.append(_item("warn", "Sync", "Unsuccessful since " + _kst(b["sync_failing_since"])))
    elif b["state"] == "no_repository":
        items.append(_item("info", "Backup", "No local Git repository. External copies are unverified."))
    for label, issue in usage["alerts"].items():
        detail = str(issue["count"])
        if label == "Missing dependencies":
            detail = ", ".join(usage["environment"]["missing"])
        if label == "Recurring scheduled run problems":
            detail = ", ".join(usage["run_problems"]) + " (see `operations` in `osk growth status`)"
        if label not in ("Pending migrations", "Blocked capture"):  # detailed items already listed
            items.append(_item("warn", label, detail))
    return items


def _vault_items(vault: Vault, read_tools, *, details: dict | None = None) -> list[dict]:
    """vault 내용 점검의 항목 — 남은 이행(`_vault`), 기록 충돌, 검증기, 잔재, 적체. vault는 읽기만 한다."""
    idx = graph.Index(vault)
    rep, plans, usage, queue = _checked(vault, read_tools, idx)
    if details is not None:
        details.update(usage)
    items = _vault(vault, plans) + _usage_items(usage)
    for c in raw.consolidate(vault)["conflicts"]:
        items.append(_item("warn", "Record conflict", f"{c['path']} — {c['reason']}",
                           "Decide with the user which copy is canonical — the engine will not overwrite or "
                           "merge the copies"))

    for f in rep["fail"]:
        for name, errs in f.items():
            items.append(_failure(name, errs, rep["fail_counts"][name], idx=idx))
    for s in rep["skipped"]:
        for name, why in s.items():
            items.append(_item("info", f"Validation: {name}", str(why)))
    warnings = rep.get("warnings") or {}
    dangling = warnings.get("dangling_refs") or []
    if dangling:
        items.append(_item("warn", "Broken references", f"{len(dangling)} found — {_first(dangling, 2)}", _EDIT))
    if not (rep["fail"] or dangling):
        items.append(_item("ok", "Format", f"Validation checks passed: {len(rep['pass'])}"))

    rc = (warnings.get("rechecks") or {}).get("count") or 0
    if rc:
        items.append(_item("warn", "Evidence rechecks", f"Candidates still open: {rc}",
                           "For each candidate listed by `osk.cli rechecks`, read the node and its "
                           "evidence. If they still agree, close the recheck with "
                           "update_node(rechecked=[target]). If not, correct the node in the same call; the "
                           "nodes that cite it become candidates in turn. Leave a candidate whose loop "
                           "lists nodes to the scheduled run, which settles the loop as a whole."))
    # A partial inventory cannot establish either the queue size or the number blocked.
    if usage["growth"]["state"] != "unknown":
        stuck = conversation_capture.blocked_kinds(vault, states=[s for s, _ in queue])
        items += _blocked_items(stuck)
        items += _backlog_items(vault, stuck, queue)
    for r in scope_memory.recovery_status(vault):
        items.append(_item("warn", "Pending scope recovery", f"{r['session']} → "
                                                  f"{r['scope'] or 'Destination scope not set'} · since "
                                                  f"{r['since']}",
                           f"Open a new session for project {r['session']}, and the startup hook will load "
                           "the recovery procedure"))
    for scope, s in sorted(evictions.status(vault).items()):
        items.append(_item("warn" if s["overdue"] else "info", "Tidy work pending",
                           f"{scope} — awaiting disposition: {s['unsettled']} · oldest: {s['oldest_days']}d",
                           f"Start a tidy session using the prompt from `osk.cli tidy prompt --scope {scope}`"))
    for region, state in sorted((rep.get("protected_regions") or {}).items()):
        if state != "clean":
            items.append(_item("info", "Protected region", f"{region} — {state}",
                               "The user must run `approve` or `revert` in an interactive terminal"))
    return items + _cited_secret_items(warnings) + _repair_items(vault) + _ledger_stats(vault) + _vector_status(vault) + _hub_summaries(vault)


def vault(vault: Vault, read_tools) -> tuple[dict, int]:
    """(보고, 종료 코드) — vault는 읽기만 한다. 실패가 있으면 1이다. 남은 이행의 적용은 `migrate`가 한다.
    `read_tools`는 검증기에 건넬 표면의 도구 목록이다(`validate.run`)."""
    usage = {}
    items = _vault_items(vault, read_tools, details=usage)
    for name in adapters.fork_names():
        if item := _breach(vault, adapters.get(name)):
            items.append({**item, "detail": f"{name} — {item['detail']}"})
    counts = {level: sum(i["level"] == level for i in items) for level in LEVELS}
    rep = {"ok": not counts["fail"], "root": str(vault.root), "counts": counts, "items": items,
           "usage": usage}
    return rep, 0 if rep["ok"] else 1


def _codex_setup(vault: Vault) -> list[str]:
    """Check this device after an engine update without launching Codex or changing settings."""
    adapter = adapters.get("codex")
    servers, hooks, errors = adapter.registrations()
    mine, ours = activation.wiring(vault, adapter, servers, hooks)
    if errors:
        return ["Configuration unreadable"]
    if not ours and (not mine or all("--tools-only" in s["tokens"] for s in mine)):
        return []
    gaps = []
    for event, name in adapter.events.items():
        entries = [h for h in ours if h["event"] == name]
        if not entries:
            gaps.append(f"{name} missing")
            continue
        missing, duplicate = adapter.hook_coverage(event, entries)
        if missing:
            gaps.append(f"{name} ({'|'.join(missing)}) missing")
        if duplicate:
            gaps.append(f"{name} registered more than once for {'|'.join(duplicate)}")
        for h in entries:
            label = f"{name} (fork)" if h.get("matcher") == "fork" else name
            issue = base.hook_issue(h)
            if issue == "disabled":
                gaps.append(f"{label} disabled")
            elif issue == "no_record":
                gaps.append(f"{label} has no local trust record")
    attributed = activation.mcp_attribution(mine, adapter.name)
    if attributed is None:
        gaps.append("MCP disabled" if mine else "MCP missing")
    elif not attributed:
        gaps.append("MCP attribution unverified")
    return list(dict.fromkeys(gaps))


def health(vault: Vault, read_tools, migrations: bool = True) -> dict:
    """갱신 앞뒤를 견줄 vault 상태 — 검증기 위반의 전수와 남은 이행의 수. 읽기만 한다.

    `osk.update`가 적용 직전과 직후에 이것을 **그때 디스크에 놓인 판의 엔진으로** 따로 띄워 견준다
    (`update_health`). 갱신은 노트를 바꾸지 않으므로 앞뒤의 차이는 새 판의 검사와 이행이 만든 것이고,
    같은 것은 갱신 전부터 있던 것이다. 위반은 자르지 않는다 — 스무 건 뒤의 것도 견줄 수 있어야 한다.
    남은 이행은 계획을 세워야 세어지므로 검증보다 오래 걸린다(큰 vault에서 두 배) — 적용 앞에는 뒤와
    견줄 위반만 재면 되므로 `migrations=False`로 건너뛴다. `repairs`는 `--repair`가 기계로 고칠 것과 그
    뒤에도 남는 위반의 수이고, 이행을 셀 때만 함께 센다."""
    # Each health subprocess gets its own read-only view. Never reuse it across the update.
    idx = graph.Index(vault)
    rep = validate.run(vault, read_tools, full=True, idx=idx, include_rechecks=False)
    failures: dict[str, list] = {}
    for f in rep["fail"]:
        for name, errs in f.items():      # 한 검사가 결과를 둘로 내도 등록부의 한 이름 아래 모인다
            failures.setdefault(name, []).extend(errs)
    due = _due(vault, idx=idx)[0] if migrations else []
    blocked = worker_preflight.containment_status(vault) if migrations else []
    codex = _codex_setup(vault) if migrations else []
    # 세지 못한 이행은 수가 아니라 까닭이다 — 수와 섞어 실으면 받는 쪽의 합산이 죽는다
    return {"verdict": rep["verdict"], "failures": failures,
            "migrations": {name: n for name, n in due if isinstance(n, int) and n},
            "migrations_unread": {name: n for name, n in due if isinstance(n, str)},
            **({"codex_setup": codex} if codex else {}),
            **({"containment": blocked, "containment_epoch": epoch.loaded()} if blocked else {}),
            **({"repairs": _repair_counts(vault, idx=idx)} if migrations else {})}


def vault_text(rep: dict) -> str:
    lines = [f"osk doctor --vault — {rep['root']}"]
    _section(lines, "Vault", rep["items"])
    lines.append(_verdict(rep["counts"]))
    return "\n".join(lines) + "\n"
