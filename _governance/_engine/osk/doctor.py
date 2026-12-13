"""osk.doctor — 이 기기에서 하네스가 osk에 이어졌는지 읽기만 하며 점검한다.

호스트마다 따로 본다: MCP·훅이 등록됐는가(설정 파일), 훅이 실제로 불렸는가(이
기기의 실행 기록, `osk.harness.runs`), 훅 문맥이 모델에 닿았는가(세션 시작 뒤
overview), 어떤 판본이 관측됐는가, 구독 fork가 준비됐는가. 등록 파일만으로 실행을
판정하지 않는다 — 신뢰하지 않은 Codex 훅이나 새로 열지 않은 Claude Code 세션은 설정
파일에 있어도 돌지 않는다.

이 vault의 노드가 지금 체제의 표기를 따르는지도 본다(호환성·일괄 이행). 옮기는 것은
`--migrate`(`migrate`)뿐이다.

그 밖에는 상태와 설정을 쓰지 않는다. 호스트 CLI에는 판본과 Codex 훅 신뢰 상태를 묻고, fork 판정은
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
               growth_daily, growth_ledger, health_check, migration_ledger as ml, notices, native_cli, node_checks, placement, raw,
               rechecks, response_growth, scope_memory, search_vectors, validate, conversation_capture,
               worker_preflight)
from . import daemon_control, harness as adapters, services, sync_status, update_check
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


def _probe(prefix) -> tuple[str, str] | None:
    """등록 명령의 해석기 부분으로 `_PROBE`를 돌린다. 되면 None, 안 되면 (종류, 사유) —
    종류는 `version`(3.11 미만)이나 `import`다. 같은 해석기는 한 번만 띄운다."""
    key = tuple(prefix)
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
                      "Follow “Check the connection” in the agent guide docs/OPERATE-AGENT.md. If remote "
                      "sync is paused, run `setup.py --apply --sync` in two steps. If the daemon is not "
                      "running, restart its registered service." if trouble else None)]
    traces, errors = [], []
    try:
        manager = services.backend(vault)
        if manager and any(services.owns(vault, "sync", r["name"], r["tokens"]) for r in manager.entries()):
            traces.append("서비스 등록")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        errors.append(f"서비스 등록 조회 실패({type(exc).__name__})")
    try:
        if daemon_control.daemon_pids(vault):
            traces.append("실행 중인 프로세스")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors.append(f"프로세스 조회 실패({type(exc).__name__})")
    if traces:
        detail = f"데몬 흔적 있음({', '.join(traces)}) · 마지막 동기화 확인 불가"
        return [_item("warn", "Sync Daemon", " · ".join([detail, *errors]),
                      "이 저장소의 데몬이 실행 중인지와 로그를 확인한다. 마지막 주기 기록이 남으면 다시 점검한다.")]
    return [_item("info", "Sync Daemon", " · ".join(errors))] if errors else []


def _workflow_items(vault: Vault) -> list[dict]:
    leftover = canonical_workflows(vault)
    if not leftover:
        return []
    return [_item(
        "warn", "정본 워크플로",
        f"정본의 GitHub Actions 워크플로({', '.join(leftover)})가 개인 vault에 남아 있다 — "
        "main에 push할 때마다 정본 CI가 돌 수 있다",
        canonical_workflow_fix(leftover),
    )]


def _engine(vault: Vault, records: dict) -> list[dict]:
    items = []
    v = sys.version_info
    ok = v >= (3, 11)
    items.append(_item("ok" if ok else "fail", "Python", f"{v.major}.{v.minor}.{v.micro} — {sys.executable}",
                       None if ok else "The engine requires Python 3.11 or newer"))
    if base.fold(str(Path(sys.prefix).resolve())) != base.fold(str((vault.root / ".venv").resolve())):
        items.append(_item("info", "Virtual environment", f"This command is running under {sys.prefix} instead of this "
                                           "vault's `.venv`",
                           f"The registered hook and MCP commands use {venv_python(vault)}"))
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
                out.append(_item("warn", "MCP", f"{where} · 등록은 있으나 비활성화됐다", "호스트에서 MCP 등록을 확인한다"))
            elif not _runnable(s["tokens"][0]):
                out.append(_item("fail", "MCP", f"Python executable for {s['name']} not found: "
                                                f"{s['tokens'][0]} ({s['file']})",
                                 fix))
            elif prefix and (bad := _probe(prefix)):
                kind, why = bad
                out.append(_item("fail", "MCP", f"{where} · The server cannot start with the registered "
                                                f"Python interpreter — {why}",
                                 fix if kind == "version" else _pip(vault, prefix)))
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


def _hook(vault: Vault, adapter, event: str, hooks: list[dict], run: dict | None) -> dict:
    name = adapter.events[event]
    script = engine_dir(vault) / "scripts" / "hooks" / adapters.SCRIPTS[event]
    files = ", ".join(str(f) for f in adapter.hook_files())
    try:
        fix = (f"Follow step {adapter.guide} in docs/GETTING-STARTED.md to register `"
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
        fires = [adapter.fires_on(event, m.get("matcher")) for m in mine]
        shared = sorted({s for k, a in enumerate(fires) for b in fires[k + 1:] for s in a & b})
        if len(mine) > 1:
            places = ", ".join(sorted({str(m["file"]) for m in mine}))
            if not shared:
                where = f"{len(mine)} registrations ({places}) — the matchers do not overlap"
            else:
                where = f"{len(mine)} registrations for the same event ({places})"
                if shared != ["*"]:
                    where += f" — the hook fires more than once on {'·'.join(shared)}"
        if not _runnable(h["tokens"][0]):
            return _item("fail", f"Hook {name}", f"{where} · Cannot find the Python executable specified in "
                                              f"the command: {h['tokens'][0]}", fix)
        # 신뢰는 지금 등록의 것이고, 실행 기록은 호스트·사건별이라 옛 등록의 실행도 남는다.
        # 그래서 신뢰부터 본다 — 지난 실행이 지금 등록의 미신뢰를 가리지 않게.
        if adapter.trusted(h["file"], name, h["group"], h["index"]) is False:
            detail = (f"{where} · No trust record for the current registration · {ran} — a previous run "
                      "does not prove that this registration is trusted"
                      if run else f"{where} · No trust record and no record of this hook running on this device")
            return _item("warn", f"Hook {name}", detail, adapter.reload)
        if shared:
            return _item("warn", f"Hook {name}", f"{where} · {ran}" if run else where, _ONE)
        limit = h.get("timeout")
        if isinstance(limit, (int, float)) and limit < base.HOOK_TIMEOUT:
            setup = core.shell_join([str(venv_python(vault)), str(engine_dir(vault) / "scripts" / "setup.py"), "--interactive"])
            return _item("warn", f"Hook {name}", f"{where} · The timeout is {limit}s — setup uses "
                                              f"{base.HOOK_TIMEOUT}s. Under heavy load, the hook may time "
                                              "out before it finishes", f"Run `{setup}` to replace this registration with the single "
                                                  "entry that setup normally creates")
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
        return _item("ok", "Delivery", "첫 입력 처리 후 같은 대화의 확인용 overview가 불렸다")
    if isinstance(start, dict) and start.get("session"):
        return _item("info", "Delivery", f"session={start['session']} · 프로젝트 키만으로는 전달 여부를 알 수 없다",
                     '새 대화 첫 입력으로 "osk 활성화 확인"을 요청한다')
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
                    return _item("info", "Version", f"설정된 fork CLI {version}")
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
    return _item("info", "Version", "알 수 없다")


BREACH_CLEAR = ("`osk doctor --repair`가 이 기록을 지운다 — 첫 실행은 계획만 보이고, 확인 뒤 1시간 안의 같은 실행이 "
                "적용한다. 지운 뒤 각 대화는 10분 안에 백그라운드 검토로 돌아온다")
BREACH_STAYS = ("그 실행의 `stdout.txt`에서 허용 밖 도구가 왜 불렸는지 보고 엔진을 고친다 — 고친 엔진에서 "
                "`osk doctor --repair`가 다시 판정한다")
_BREACH_UNJUDGED = {"missing": "그 실행을 이 기기에서 찾지 못해 다시 판정할 수 없다",
                    "changed": "그 실행의 stdout이 위반을 적을 때의 것이라고 확인되지 않는다 — 남은 것에서 위반을 "
                               "찾지 못한 것은 위반이 오판이었다는 증거가 아니다"}
BREACH_MANUAL = ("다시 켜려면 사용자가 직접 터미널에서 `fork unseal --harness <이름>`으로 판정과 원본 경로를 "
                 "확인하고 결정한다. 에이전트가 대신 실행하지 않는다")
BREACH_LEGACY = "그 실행의 stdout.txt에서 걸린 호출을 사용자와 함께 살펴본다. " + BREACH_MANUAL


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
        return _item("warn", "fork 봉쇄", f"봉쇄 위반 기록이 있어 모든 대화를 세션 안에서 검토한다 — 다시 판정하지 못했다: {exc}")
    head = (f"{_kst(b['at']) if b['at'] is not None else '때를 모르는'} 봉쇄 위반 기록"
            f"({', '.join(b['tools']) or '도구 없음'}) 뒤로 모든 대화를 세션 안에서 검토한다")
    if b["clear"]:
        return _item("warn", "fork 봉쇄", f"{head} — 지금 엔진으로 그 실행({b['output']})을 다시 보면 위반이 아니다",
                     BREACH_CLEAR)
    if b["basis"] == "legacy":
        then = (f"그때의 규칙으로는 {', '.join(b['tools'])}가 다시 나오고 지금 엔진으로는 위반이 아니다" if b["reproduced"]
                else "그때의 규칙으로도 기록된 위반이 다시 나오지 않는다 — 그 stdout은 감사 때와 다르다")
        return _item("warn", "fork 봉쇄", f"{head} — 실행을 적지 않던 v6.2.6 이전 기록이라 그 실행({b['output']})의 "
                     f"stdout이 감사 때 그대로인지 확인할 수 없다. {then}", BREACH_LEGACY)
    if b["basis"] == "breach":
        return _item("warn", "fork 봉쇄", f"{head} — 지금 엔진으로도 위반이다: "
                     f"{', '.join(b['violations'])} ({b['output']})", BREACH_STAYS)
    return _item("warn", "fork 봉쇄", f"{head} — {_BREACH_UNJUDGED[b['basis']]} ({b['output'] or b['reason']})",
                 BREACH_MANUAL)


def _fork(vault: Vault, adapter) -> dict:
    try:
        executable = response_growth.configured(vault, adapter.name)
        if executable is False:
            return _item("info", "fork", "Per-conversation review is off — no background fork review or "
                                         "in-session review at turns 9 and 15. Scheduled runs integrate "
                                         "completed conversations.")
        if not executable:
            return _item("info", "fork", "Background fork review is not configured to use your subscription "
                                         "— reviews run in-session at turns 9 and 15",
                         "To enable it, set the CLI path in .osk/response-growth.json as described in the 'Per-conversation "
                         "review hook' section of SETUP")
        if (breach := _breach(vault, adapter)) is not None:
            return breach
        verdict = response_growth.check(vault, adapter.name, None, None, os.getcwd())
    except (OSError, ValueError) as exc:
        return _item("warn", "fork", f"Could not evaluate the configuration — {exc}")
    if verdict["mode"] == "background":
        return _item("ok", "fork", "Background fork review is ready to use your subscription — reviews run "
                                   "after every 9 Stop events for successful final answers")
    return _item("warn", "fork", f"Using in-session review — {verdict.get('reason')}",
                 f"Run `fork doctor --harness {adapter.name}` to see the evidence")


def _activation_item(adapter, status: dict, verify: bool) -> dict:
    state = status["state"]
    detail = f"{state} · {status['detail']}"
    if state == "active":
        return _item("ok", "활성화", detail)
    if status["applied"] and not status["used"] and not any(status["checks"].values()):
        detail = "설정 적용됨 · 첫 대화 1턴 확인 대기 · " + detail
    if state == "unused" and not verify:
        return _item("info", "활성화", "이 저장소를 연결하지 않은 앱")
    fix = (f"setup.py --harness {adapter.name}로 등록을 확인한다. {adapter.reload}. "
           f'새 대화 첫 입력으로 "osk 활성화 확인"을 요청한 뒤 doctor --harness {adapter.name} --verify로 확인한다')
    if state == "pending" and all(v for k, v in status["checks"].items() if k != "capture"):
        fix = "비동기 포착이 끝나도록 잠시 기다렸다가 같은 명령을 다시 실행한다. 계속되면 doctor --vault로 점검한다"
    defect = state in {"untrusted", "mcp_only", "hooks_only", "partial"}
    return _item("fail" if verify and defect else "warn", "활성화", detail, fix)


def _hook_items(vault: Vault, adapter, hooks, ours, trust, ran) -> list[dict]:
    items = []
    for event, name in adapter.events.items():
        if trust.get(name) is False or any(h.get("disabled") for h in ours if h["event"] == name):
            items.append(_item("warn", f"Hook {name}", "현재 등록이 비활성화됐거나 신뢰가 일치하지 않는다", adapter.reload))
        else:
            items.append(_hook(vault, adapter, event, hooks, ran.get(event)))
    return items


def _host(vault: Vault, adapter, records: dict, verify: bool = False) -> dict:
    head = {"harness": adapter.name, "title": adapter.title}
    prefix = adapter.name + "/"
    ran = {k[len(prefix):]: v for k, v in records["runs"].items()
           if k.startswith(prefix) and isinstance(v, dict)}
    cli = shutil.which(adapter.cli)
    servers, hooks, errors = adapter.registrations()
    mine, ours = activation.wiring(vault, adapter, servers, hooks)
    trust = worker_preflight.codex_hook_trust(vault, ours) if adapter.name == "codex" else {}
    status = activation.assess(vault, adapter, mine, ours, trust)
    summary = _activation_item(adapter, status, verify)
    head.update(activation=status, summary=summary)
    blocked = adapter.fork and worker_preflight.containment_breach(vault, adapter.name)
    if not (mine or ours or ran or errors or status["used"] or blocked):
        return {**head, "in_use": False,
                "items": [_item("info", "Installation", "이 저장소에 연결한 기록이 없다")]}
    items = [_item("warn", "Config read", e) for e in errors]
    items += _mcp(vault, adapter, servers)
    items += _hook_items(vault, adapter, hooks, ours, trust, ran)
    now = time.time()
    for event in adapters.SCRIPTS:
        at = records.get("duplicates", {}).get(prefix + event)
        if isinstance(at, (int, float)) and 0 <= now - at < DUP_RECENT:
            items.append(_item("warn", f"Duplicate {adapter.events[event]} calls",
                               "Overlapping registrations — osk received the same call twice and processed "
                               f"it once (last duplicate: {_kst(at)})",
                               _ONE + (". If the config file lists only one registration, check project "
                                       "settings, plugins, and other sources")))
    delivery = _delivery(ran.get("start"), status)
    if delivery:
        items.append(delivery)
    items.append(_version(vault, adapter, cli, ran))
    if adapter.fork:
        items.append(_fork(vault, adapter))
    return {**head, "in_use": True, "items": items}


# 옛 형식 셋의 이행(Mechanism §5 4항)
V54, V52, V56 = ("Non-node derived-from → observation line (v5.4)", "Citation records in the old location → `_cited/` at the "
                                                   "vault root (v5.2)",
                 "Observation heading: `## 근거` → `# 관측` (v5.6)")
HELD_FIX = ("이행이 옮기지 못한 옛 형식이다 — 엔진은 읽지 않는다. 노드를 읽고 까닭대로 손으로 고친다(관측 절에 "
            "줄을 적거나 항목을 지우고, 제목을 바꾼다)")


def _migrations(vault: Vault) -> list[tuple[str, object, object]]:
    """호환성·일괄 이행 — (이름, 계획, 적용). 체제가 바뀌어 옛 표기·자리를 옮겨야 하면 여기에 더한다
    (2026-11-09 사용자 결정): 점검은 `osk doctor`가 읽기만 하고, 적용은 `osk doctor --migrate` 하나가 확인을
    받은 뒤 이 순서로 한다. 대상은 옮길 것의 정체(자리·해시) 목록이고 확인은 그 목록에 묶인다. 근거 절
    이행이 기록 이관보다 먼저다 — 라운드 날짜를 기록의 지금 경로에 대한 git blame으로 정하므로, 먼저
    옮긴 기록은 거기서 추적되지 않아 그 항목이 보류된다. 앞 이행이 만든 표기는 뒤 이행이 받는다."""
    return [(V54, lambda: em.plan(vault)["nodes"],
             lambda targets: em.apply(vault, expect=targets)),
            (V52, lambda: raw.consolidate(vault)["files"],
             lambda targets: raw.consolidate(vault, apply=True, expect=targets)),
            (V56, lambda: em.heading_plan(vault),
             lambda targets: em.heading_apply(vault, expect=targets)),
            ("Match observation line dates to the dates of the original turns (v6.2)", lambda: em.date_plan(vault),
             lambda targets: em.date_apply(vault, expect=targets)),
            ("Merge duplicate observation lines from fork copies (v6.2)", lambda: em.dedup_plan(vault),
             lambda targets: em.dedup_apply(vault, expect=targets)),
            (em.TWO_COL, lambda: em.two_col_plan(vault),
             lambda targets: em.two_col_apply(vault, expect=targets)),
            (ml.TITLE, lambda: ml.plan(vault), lambda targets: ml.apply(vault, expect=targets))]


MIGRATE_FIX = ("Run `osk doctor --migrate` to preview the migration plan. Once you confirm it, run the same command "
               "again within an hour to apply it")


def _targets(name: str, rows: list[dict], holds: dict[str, dict]) -> list[list[str]]:
    """같은 계획에서 확인할 대상과 필수 이행 보류를 함께 추린다."""
    if name == V52:
        return [[m["from"], m["hash"]] for m in rows]
    em.collect_holds(holds, name, rows)
    return [[n["path"], n["before"]] for n in rows if n["new"] is not None]


def _due(vault: Vault) -> tuple[list[tuple[str, int | str]], list[tuple[str, str]], list[dict]]:
    """한 계획에서 이행 대상 수와 남은 보류 사유를 함께 읽는다. 기록 충돌은 `_vault_items`가 알린다."""
    due, old_holds, blocked = [], [], {}
    for name, plan, _apply in _migrations(vault):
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
    return [_item("warn", "이행 보류", f"{len(holds)}개 — {detail}",
                  "보류 사유를 먼저 해소한 뒤 `osk doctor --migrate`를 다시 실행한다")]


def _vault(vault: Vault) -> list[dict]:
    """옮길 대상이 더 없으면 남은 옛 형식의 자리와 보류 사유를 알린다."""
    due, old_holds, blocked = _due(vault)
    items = []
    for name, n in due:
        if isinstance(n, str):
            items.append(_item("info", name, f"판독 실패 — {n}"))
        else:
            items.append(_item("warn", name, f"Items to migrate: {n}", MIGRATE_FIX) if n
                         else _item("ok", name, "Nothing to migrate"))
    items += [_item("warn", "옛 형식 보류", f"{path} — {why}", HELD_FIX) for path, why in old_holds]
    return items + _migration_hold_items(blocked)


CONFIRM_TICKET = "osk-doctor-confirmation.json"
CONFIRM_WITHIN = 3600
MIGRATE_INSTRUCTION = ("Stop here. Explain to the user which records will move and which nodes will be "
                       "migrated, then get explicit confirmation. Run the same command once more within an "
                       "hour of confirmation to apply the plan. If the plan changes in the meantime, ask "
                       "for confirmation again.")


def _confirm(vault: Vault, name: str, review_id: str, show=None) -> bool:
    """확인표 `name`이 1시간 안에 이 계획(`review_id`)에 묶였는가. 그렇다면 표를 지우고 True — 한 번만 쓰이고,
    실패한 적용도 새 확인을 요구한다. 아니면 이 계획으로 표를 새로 적고 False다.

    `show`는 계획을 사용자에게 보일 자리에 적는 일이다. 표보다 **먼저** 한다 — 적다가 실패했는데 표가 남으면
    다음 실행이 아무도 보지 못한 계획을 확인된 것으로 받아 적용한다."""
    ticket = core.local_lock_path(name, vault.root)
    try:
        pending = json.loads(ticket.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pending = {}
    if (not isinstance(pending, dict) or pending.get("review_id") != review_id
            or not isinstance(pending.get("at"), (int, float))
            or not 0 <= time.time() - pending["at"] < CONFIRM_WITHIN):
        ticket.unlink(missing_ok=True)      # 다른 계획의 표다 — 보이기에 실패해도 남지 않게 먼저 지운다
        if show is not None:
            show()
        core.atomic_write(ticket, json.dumps({"review_id": review_id, "at": time.time()}).encode())
        return False
    ticket.unlink(missing_ok=True)
    return True


def _plan_protected_regions(vault: Vault, migrations: list) -> list[str]:
    return sorted({r for name, rows in migrations if name != ml.TITLE for path, _h in rows
                   for r in approvals.containing_regions(vault, path)})


def _held_migrate_result(applied: list, holds: list[dict]) -> tuple[dict, int]:
    return {"ok": False, "applied": applied, "held": holds,
            "instruction": "이행 보류 항목이 남아 있다 — 보류 사유를 먼저 해소한 뒤 "
                           "`osk doctor --migrate`를 다시 실행한다"}, 1


def migrate(vault: Vault) -> tuple[dict, int]:
    """남은 이행을 적용한다 — (결과, 종료 코드). 이행은 자료 이관이라 사용자가 계획을 본 뒤에 적용한다
    (Mechanism §1 4항·§5 4항·§9 5항). 첫 실행은 이행마다 옮길 대상과 `approval_required`를 내고 2로 끝난다.
    1시간 안에 같은 계획으로 다시 실행하면 순서대로 적용하고, 이행마다 전수 목록과 이행 기록을 남긴다.
    계획은 이 vault 자리와 대상의 정체로 짓는다 — worktree는 확인표 자리를 함께 쓰고(공통 git 디렉터리),
    개수만으로는 다른 대상으로 바뀐 계획을 가르지 못한다. 적용 전에 옛 정의로 적은 재검토 기록을 지금
    정의로 이어 적는다 — 그러지 않으면 바이트가 바뀐 노드의 기록이 옛 정의로 맞지 않아 그 쌍이 후보가 된다."""
    migrations, blocked = [], {}
    for name, read, _ in _migrations(vault):
        if found := _targets(name, read(), blocked):
            migrations.append([name, found])
    plan = {"root": str(vault.root), "migrations": migrations}
    holds = list(blocked.values())
    if not plan["migrations"]:
        return _held_migrate_result([], holds) if holds else ({"ok": True, "applied": []}, 0)
    review_id = core.sha256_bytes(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode())
    if not _confirm(vault, CONFIRM_TICKET, review_id):
        regions = _plan_protected_regions(vault, plan["migrations"])
        extra = {**({"held": holds} if holds else {}),
                 **({"protected_regions": regions} if regions else {})}
        return {"ok": False, "approval_required": True, "review_id": review_id, "plan": plan,
                "instruction": MIGRATE_INSTRUCTION, **extra}, 2
    confirmed = dict(plan["migrations"])
    if set(confirmed) != {ml.TITLE}:
        rechecks.ensure_baseline(vault, carry=True)
    after: dict[str, str] = {}   # 이 실행의 앞선 이행이 쓴 노드 → 결과 해시. 뒤 이행은 그것을 예상값으로 받는다
    done = []
    for name, _read, apply in _migrations(vault):
        if name in confirmed:
            result = apply([[p, after.get(p, h)] for p, h in confirmed[name]])
            after.update(result.pop("after", {}))
            done.append({"migration": name, **result})
    remaining_holds = em.migration_holds(vault)
    return _held_migrate_result(done, remaining_holds) if remaining_holds else ({"ok": True, "applied": done}, 0)


REPAIR_TICKET = "osk-doctor-repair-confirmation.json"
REPAIR_FIX = ("`osk doctor --repair`가 기계로 고칠 수 있는 것을 고친다 — 첫 실행은 계획만 보이고, 확인 뒤 1시간 안의 "
              "같은 실행이 적용한다")
REPAIR_REST = ("남는 줄은 출처를 찾아 관측 절에 형식대로 다시 적는다 — `osk doctor --repair`가 줄마다 할 일을 "
               "지시서(`.osk/evidence-repair-orders.md`)로 낸다. 찾지 못한 줄은 `osk doctor --repair unsourced`가 "
               "본문의 `## 출처 미확인 관측` 절로 옮긴다 — 글은 남고 근거에서만 빠진다")
REPAIR_ORDERS = ("남는 것마다 할 일은 지시서(`work_order.file`)에 있다 — 종류(`work_order.kinds`)마다 길이 다르고, "
                 "대화를 댄 줄에는 인용할 후보 턴이 실려 있다. 지시서대로 출처를 찾아 줄을 고친 뒤 이 명령을 다시 "
                 "실행한다. 출처를 찾지 못한 줄은 사용자에게 알린 뒤 `osk doctor --repair unsourced`로 내린다 — 글은 "
                 "본문의 `## 출처 미확인 관측` 절에 남고 근거에서만 빠진다.")
REPAIR_INSTRUCTION = ("여기서 멈추고 사용자에게 고칠 노드와 줄, 지울 fork 봉쇄 기록(`containment`)을 설명한 뒤 명시적 "
                      "확인을 받는다 — 줄마다의 전후는 `plan_file`에 있다. 확인 뒤 같은 명령을 1시간 안에 한 번 다시 "
                      "실행하면 적용한다. 계획이 그 사이 달라지면 새 확인을 요구한다.")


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
    return {"work_order": {"file": core.posix_rel(path, vault.root), "kinds": eo.kinds(found)},
            "remaining_instruction": REPAIR_ORDERS}


def _repair_report(vault: Vault, items: list[dict], demote: bool) -> dict:
    """수리 계획의 보고 — 수, 노드마다 한 줄, 남는 것에 할 일(지시서)."""
    nodes = [{"path": it["path"], "actions": dict(Counter(a["action"] for a in it["actions"])),
              "remaining": len(it["remaining"]), **({"held": it["reason"]} if it.get("reason") else {})}
             for it in items]
    return {"mode": "unsourced" if demote else "mechanical", "counts": er.counts(items), "nodes": nodes,
            **_work_order(vault, items, demote)}


def _containment_clears(vault: Vault) -> list[dict]:
    """기록 당시와 같은 실행 출력이 지금 엔진의 검사를 통과해야 수리 계획에 넣는다."""
    return [item for item in worker_preflight.containment_status(vault) if item["basis"] == "clean"]


def _containment_lines(clears: list[dict]) -> list[str]:
    if not clears:
        return []
    return ["## fork 봉쇄 기록 — 지운다", "",
            "지금 엔진의 감사로 그 실행의 `stdout.txt`를 다시 보면 위반이 아니다. 지우면 그 하네스의 대화가 다시 "
            "백그라운드에서 검토된다.", "",
            *(f"- {c['harness']} — {_kst(c['at'])} 기록({', '.join(c['tools']) or '도구 없음'}), 실행 `{c['output']}`"
              for c in clears), ""]


def repair(vault: Vault, demote: bool = False) -> tuple[dict, int]:
    """관측 절의 위반을 기계로 고친다(`evidence_repair`) — (결과, 종료 코드). `migrate`와 같은 두 걸음이다.
    첫 실행은 고칠 노드와 수를 내고 줄마다의 전후를 `.osk/evidence-repair-plan.md`에 적은 뒤 2로 끝난다.
    1시간 안에 같은 계획으로 다시 실행하면 적용한다 — 확인은 노드의 원본과 고친 결과에 묶인다.
    `demote`는 기계로 고칠 수 없는 줄까지 본문의 `## 출처 미확인 관측` 절로 내린다. 고칠 것이 없으면 노드를
    쓰지 않고 0으로 끝난다. 남는 것에 할 일은 어느 걸음에서나 지시서(`work_order`)로 낸다 — 수리한 뒤의
    상태를 두고 잰 것이다. 기계 수리(`demote` 아님)는 지금 엔진이 그 실행을 다시 보아 위반이 아니라고
    판정한 fork 봉쇄 기록(`containment`)도 같은 확인으로 지운다 — 옛 엔진의 오판이 하네스를 계속 막지 않게 한다."""
    items = er.plan(vault, demote)
    report, todo = _repair_report(vault, items, demote), er.targets(items)
    clears = [] if demote else _containment_clears(vault)
    if clears:
        report["containment"] = clears
    if not (todo or clears):
        return {"ok": True, "applied": None, **report}, 0
    plan = {"root": str(vault.root), "mode": report["mode"], "nodes": todo,
            **({"containment": [[c["harness"], c["at"], c["output"], c["evidence"]] for c in clears]} if clears else {})}
    review_id = core.sha256_bytes(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode())
    listing = "\n".join([*(er.manifest_lines(items, core.now_kst()[:10]) if todo else []),
                         *_containment_lines(clears)]).encode("utf-8")
    if not _confirm(vault, REPAIR_TICKET, review_id,
                    show=lambda: core.atomic_write(repair_plan_path(vault), listing)):
        return {"ok": False, "approval_required": True, "review_id": review_id, **report,
                "plan_file": core.posix_rel(repair_plan_path(vault), vault.root),
                "instruction": REPAIR_INSTRUCTION}, 2
    applied = None
    if todo:
        rechecks.ensure_baseline(vault, carry=True)
        applied = er.apply(vault, expect=todo, demote=demote)
        applied.pop("after", None)
    cleared = [c["harness"] for c in clears if worker_preflight.clear_containment_breach(
        vault, c["harness"], c["at"], clean_evidence=c["evidence"], clean_output=c["output"])]
    return {"ok": True, "applied": applied, **report, **({"containment_cleared": cleared} if clears else {})}, 0


def _repair_counts(vault: Vault) -> dict[str, int]:
    """`--repair`가 기계로 고칠 것과 그 뒤에도 남는 위반의 수 — 갱신 보고가 싣는다(`health`)."""
    c = er.counts(er.plan(vault))
    return {"mechanical": sum(c[a] for a in er.ACTIONS), "unsourced": c["remaining"]}


def _repair_items(vault: Vault) -> list[dict]:
    """관측 절 수리의 점검 항목 — 기계로 고칠 것이 있으면 경고, 출처를 찾아야 할 것만 남았으면 정보다."""
    c = er.counts(er.plan(vault))
    fixable = sum(c[a] for a in er.ACTIONS)
    if not (fixable or c["remaining"]):
        return []
    return [_item("warn" if fixable else "info", "관측 절 수리",
                  f"기계로 고칠 것 {fixable}건(노드 {c['nodes']}개) · 그 뒤에도 남는 위반 {c['remaining']}건",
                  REPAIR_FIX if fixable else REPAIR_REST)]


def report(vault: Vault, only: str | None = None, *, verify: bool = False) -> dict:
    """호스트별 점검 결과. `only`는 하네스 이름 하나로 좁힌다."""
    records = {**runs.read(vault), "duplicates": runs.duplicates(vault)}
    engine = _engine(vault, records)
    content = _vault(vault)
    hosts = [_host(vault, a, records, verify) for a in adapters.ADAPTERS if only in (None, a.name)]
    items = engine + content + [i for h in hosts for i in [h["summary"], *h["items"]]]
    counts = {level: sum(i["level"] == level for i in items) for level in LEVELS}
    confirmed = bool(hosts) and all(h["activation"]["state"] == "active" for h in hosts)
    return {"ok": not counts["fail"] and (not verify or confirmed), "root": str(vault.root), "counts": counts,
            "engine": engine, "vault": content, "hosts": hosts, "verify": verify}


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
    _section(lines, "활성화", [{**h["summary"], "check": h["title"]} for h in rep["hosts"]])
    _section(lines, "Engine", rep["engine"])
    _section(lines, "vault migration", rep["vault"])
    for h in rep["hosts"]:
        _section(lines, h["title"], h["items"])
    lines.append(_verdict(rep["counts"]))
    if rep["verify"] and not rep["ok"]:
        lines.append("활성화 검증 미통과")
    return "\n".join(lines) + "\n"


# ── 저장소 점검 (`doctor --vault`) ─────────────────────────────────────────────
# 연결이 아니라 vault의 내용을 본다 — 판이 오르며 옛 형식이 된 것(이전), 검증기가 잡는 형식 문제,
# 정기 검토가 닫지 못하고 남긴 일(잔재), 대화 검토 적체. 읽기만 한다 — 이전은 `--migrate`(위)가 하고,
# 판단이 드는 나머지는 고칠 자리를 알린다.
_EDIT = "Read the node with read_node and fix it with update_node"
_FIX = {"Evidence section": "아래 `관측 절 수리` 항목의 길을 따른다 — `osk doctor --repair`가 먼저다",   # 검사 이름 → 고치는 길
        "옛 형식": MIGRATE_FIX, validate.LEGACY_3COL_CHECK: MIGRATE_FIX}


def _first(errs: list, n: int = 3, total: int | None = None) -> str:
    """앞의 `n`건과 나머지의 수. `total`은 목록이 잘려 왔을 때의 전체 건수다."""
    total = len(errs) if total is None else total
    return " / ".join(map(str, errs[:n])) + (f" and {total - n} more" if total > n else "")


def _failure(name: str, errs: list, total: int) -> dict:
    """검증기의 실패 하나 — 전체 건수와 앞의 세 건, 그리고 그 검사를 고치는 길."""
    return _item("fail", f"Validation: {name}", f"Errors: {total} — {_first(errs, total=total)}", _FIX.get(name, _EDIT))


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


def _checked(vault: Vault, read_tools) -> dict:
    """검증을 돌리고 그 결과를 이 기기에 남긴다(`health_check.record`). 세션 시작의 점검 알림이 그 기록을
    읽으므로, 고친 뒤 `doctor --vault`를 돌리면 알림이 그 자리에서 사라진다."""
    started = time.time()       # 결과는 재기 시작한 시각으로 가린다 — 늦게 끝난 옛 점검이 이것을 덮지 않는다
    rep = validate.run(vault, read_tools)
    health_check.record(vault, rep["verdict"], rep["fail_counts"], started)
    return rep


def told(vault: Vault, said: str) -> dict:
    """`doctor --told <표>` — 점검 실패 알림을 에이전트가 사용자에게 전했다고 적는다(`health_check`)."""
    if said.startswith("activation:"):
        name = said.split(":")[1]
        current = activation.warning(vault, name)[0] if name in adapters.NAMES else None
        return {"ok": said == current and notices.mark(vault, said)}
    if said.startswith("containment:"):
        current, _ = notices.blocked(worker_preflight.containment_status(vault))
        return {"ok": said == current and notices.mark(vault, said)}
    return health_check.acknowledge(vault, said)


# 엔진이 다 읽고 거부한 포착은 사용자도 에이전트도 그 대화에서 풀 수 없다 — 엔진이 고쳐져야 한다
_BLOCKED_FIX = {"refused": "같은 원본은 다시 읽어도 같은 자리에서 거부된다 — 대화마다 손으로 되살리지 않는다. 종류와 "
                           "건수를 사용자에게 보이고 엔진 결함으로 보고한다"}


def _uncounted(k: dict) -> str:
    """세지 못한 대화를 작은 수로 대신하지 않는다 — 훅이 센 입력은 그 대화들의 하한으로만 적는다."""
    return (f"{k['uncounted']}건은 턴을 세지 못했다(원본이 없거나 읽히지 않는다 — 훅이 센 미검토 사용자 입력만 "
            f"{k['prompts']}회 이상)" if k["uncounted"] else "")


def _sources(k: dict) -> list[str]:
    """원본 전사에 대해 본 것만 말한다 — 남아 있음을 본 건, 없음을 본 건, 알아내지 못한 건."""
    held = k["conversations"] - k["missing"] - k["unseen"]
    return [f"원본 전사 {held}건이 이 기기에 남아 있어 그 턴은 아직 잃지 않았다 — 하네스가 오래된 전사를 지우기 전에 "
            "풀려야 한다" if held else "",
            f"{k['missing']}건은 원본 전사가 이 기기에 없다 — 포착하지 못한 턴은 여기서 되찾지 못한다"
            if k["missing"] else "",
            f"{k['unseen']}건은 원본 전사가 있는지 알아내지 못했다(같은 ID의 후보가 여럿이거나 읽지 못했다) — 없다는 "
            "뜻이 아니다" if k["unseen"] else ""]


def _blocked_items(kinds: list[dict]) -> list[dict]:
    """포착이 막힌 대화 — 종류마다 한 줄(`conversation_capture.blocked_kinds`). 가장 최근에 저장된 커서의
    오류 하나로 전체를 말하지 않는다: 하루 묶음이 같은 커서를 날마다 다시 저장하므로 늘 같은 종류만 보인다.
    검토에 오르지 못한 일은 전사에서 센 턴으로 말한다 — 턴 ID로 센 하한임을 함께 적는다
    (`conversation_capture._turns`): 부모와 같은 턴을 다른 글로 지닌 사본의 턴은 이 수에 들지 않는다. 잃은
    것이 없다는 말은 원본 전사가 이 기기에 남아 있음을 본 종류에만 한다."""
    items = []
    for k in kinds:
        ended = (f"끝난 대화 {k['ended']}건은 세션 안 검토(9·15턴)가 다시 오지 않는다 — 풀려야 정기 실행이 검토한다"
                 if k["ended"] else "")
        items.append(_item(
            "warn", "Capture blocked",
            f"{k['kind']} — {'·'.join(k['harnesses'])} 대화 {k['conversations']}건(끝난 대화 {k['ended']}건 · "
            f"어느 커서도 추적하지 않는 턴 {k['turns']}개 이상(턴 ID로 센 하한) — 전사의 턴 {k['held']}개 중"
            + "".join(f" · {part}" for part in (_uncounted(k), f"원본 없음 {k['missing']}건" if k["missing"] else "",
                                                f"원본 확인 못함 {k['unseen']}건" if k["unseen"] else "") if part)
            + ")",
            _BLOCKED_FIX.get(k["state"], k["next_action"])
            + "".join(f" · {part}" for part in (ended, *_sources(k)) if part)))
    return items


def _backlog_items(vault: Vault, stuck: list[dict]) -> list[dict]:
    """대화 검토 적체 — 정기 실행이 지금 검토할 수 있는 것과, 포착이 막혀 그 수에 들지 못한 것."""
    try:
        b = growth_daily.backlog(vault, stuck)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [_item("info", "Conversation review backlog", f"Could not count the backlog — {type(exc).__name__}: {exc}")]
    out = b["blocked"]
    outside = (f" · 포착이 막힌 대화 {out['conversations']}개의 추적되지 않은 턴 {out['turns']}개 이상(턴 ID로 센 하한)은 "
               "이 수에 들지 않았다"
               + (f" — {_uncounted(out)}" if out["uncounted"] else "") if out["conversations"] else "")
    if b["conversations"]:
        unit = (f"average measured over the last {b['measured_batches']} Scope batches" if b["measured_batches"]
                else "initial estimate, no measurements yet")
        return [_item("info", "Conversation review backlog",
                      f"Completed conversations: {b['conversations']} · turns: {b['turns']} — estimated "
                      f"Scope batches: {b['batches']} · estimated tokens: {b['tokens']:,} ("
                      f"{b['unit_tokens']:,} per batch, {unit}){outside}",
                      growth_daily.BACKLOG_COMMAND)]
    return [_item("info", "Conversation review backlog", "검토할 수 있는 끝난 대화는 없다" + outside)] if outside else []


def _cited_secret_items(warnings: dict) -> list[dict]:
    """과거 인용 기록(`_cited/`·`_raw/`)의 비밀값 감사 경고 항목(Mechanism §9 4항)."""
    hits = warnings.get("cited_secrets") or []
    if not hits:
        return []
    return [_item(
        "warn", "인용 기록 비밀값 감사",
        f"과거 인용 기록 {len(hits)}개 파일에서 패턴 적중 — {_first(hits, 2)}",
        "해당 자격증명이 아직 유효하면 즉시 폐기·회전한다 — 인용 기록은 불변이므로 원문을 임의로 고치지 않는다")]


def _vault_items(vault: Vault, read_tools) -> list[dict]:
    """vault 내용 점검의 항목 — 남은 이행(`_vault`), 기록 충돌, 검증기, 잔재, 적체. vault는 읽기만 한다."""
    rep = _checked(vault, read_tools)
    items = _vault(vault)
    for c in raw.consolidate(vault)["conflicts"]:
        items.append(_item("warn", "Record conflict", f"{c['path']} — {c['reason']}",
                           "Decide with the user which copy is canonical — the engine will not overwrite or "
                           "merge the copies"))

    for f in rep["fail"]:
        for name, errs in f.items():      # 목록은 스무 건에서 잘려 온다 — 건수는 `fail_counts`가 말한다
            items.append(_failure(name, errs, rep["fail_counts"][name]))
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
                           "update_node(rechecked=[target]). Ask the user to review any change that would "
                           "cascade or require editing the next node as well."))
    items += _blocked_items(stuck := conversation_capture.blocked_kinds(vault))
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
    items += _backlog_items(vault, stuck)
    for region, state in sorted((rep.get("protected_regions") or {}).items()):
        if state != "clean":
            items.append(_item("info", "Protected region", f"{region} — {state}",
                               "The user must run `approve` or `revert` in an interactive terminal"))
    return items + _cited_secret_items(warnings) + _repair_items(vault) + _ledger_stats(vault) + _vector_status(vault) + _hub_summaries(vault)


def vault(vault: Vault, read_tools) -> tuple[dict, int]:
    """(보고, 종료 코드) — vault는 읽기만 한다. 실패가 있으면 1이다. 남은 이행의 적용은 `migrate`가 한다.
    `read_tools`는 검증기에 건넬 표면의 도구 목록이다(`validate.run`)."""
    items = _vault_items(vault, read_tools)
    for name in adapters.fork_names():
        if item := _breach(vault, adapters.get(name)):
            items.append({**item, "detail": f"{name} — {item['detail']}"})
    counts = {level: sum(i["level"] == level for i in items) for level in LEVELS}
    rep = {"ok": not counts["fail"], "root": str(vault.root), "counts": counts, "items": items}
    return rep, 0 if rep["ok"] else 1


def health(vault: Vault, read_tools, migrations: bool = True) -> dict:
    """갱신 앞뒤를 견줄 vault 상태 — 검증기 위반의 전수와 남은 이행의 수. 읽기만 한다.

    `osk.update`가 적용 직전과 직후에 이것을 **그때 디스크에 놓인 판의 엔진으로** 따로 띄워 견준다
    (`update_health`). 갱신은 노트를 바꾸지 않으므로 앞뒤의 차이는 새 판의 검사와 이행이 만든 것이고,
    같은 것은 갱신 전부터 있던 것이다. 위반은 자르지 않는다 — 스무 건 뒤의 것도 견줄 수 있어야 한다.
    남은 이행은 계획을 세워야 세어지므로 검증보다 오래 걸린다(큰 vault에서 두 배) — 적용 앞에는 뒤와
    견줄 위반만 재면 되므로 `migrations=False`로 건너뛴다. `repairs`는 `--repair`가 기계로 고칠 것과 그
    뒤에도 남는 위반의 수이고, 이행을 셀 때만 함께 센다."""
    rep = validate.run(vault, read_tools, full=True)
    failures: dict[str, list] = {}
    for f in rep["fail"]:
        for name, errs in f.items():      # 한 검사가 결과를 둘로 내도 등록부의 한 이름 아래 모인다
            failures.setdefault(name, []).extend(errs)
    due = _due(vault)[0] if migrations else []
    blocked = worker_preflight.containment_status(vault) if migrations else []
    # 세지 못한 이행은 수가 아니라 까닭이다 — 수와 섞어 실으면 받는 쪽의 합산이 죽는다
    return {"verdict": rep["verdict"], "failures": failures,
            "migrations": {name: n for name, n in due if isinstance(n, int) and n},
            "migrations_unread": {name: n for name, n in due if isinstance(n, str)},
            **({"containment": blocked, "containment_epoch": epoch.loaded()} if blocked else {}),
            **({"repairs": _repair_counts(vault)} if migrations else {})}


def vault_text(rep: dict) -> str:
    lines = [f"osk doctor --vault — {rep['root']}"]
    _section(lines, "Vault", rep["items"])
    lines.append(_verdict(rep["counts"]))
    return "\n".join(lines) + "\n"
