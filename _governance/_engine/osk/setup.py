"""osk.setup — 이 vault를 이 기기의 하네스에 잇는다(Mechanism §1-2 8항).

설치의 세 경로 — 에이전트에게 붙여 넣는 프롬프트(public-docs/INSTALL-AGENT.md), 선택
마법사(`--interactive`), 수동 문서 — 가 모두 이 모듈을 부른다. 부트스트랩
(`scripts/setup.py`)이 시스템 Python으로 `.venv`와 의존성을 갖춘 뒤 venv의 엔진으로
여기에 넘긴다.

하는 일:
  · 릴리스 기준선 — 기록이 없으면 `osk.update`로 이 vault가 받은 판(`release.json`)을
    기준선으로 적는다. 그 갱신의 계획(`review_id`)이 이 계획의 확인에 묶인다.
  · MCP 서버 — 호스트 CLI로 등록한다. CLI가 PATH에 없으면 사람이 할 명령으로 남긴다.
  · 훅 — 호스트의 훅 설정 파일에 세 훅을 병합한다.
  · 지원 호스트의 백그라운드 검토 CLI(`.osk/response-growth.json`, `--no-fork`로 해제).
  · 첫 설치에서 정기 실행을 기본 등록한다(`--no-schedule`로 생략). 동기화는 `--sync`로 고른다.
    운영체제 등록은 `osk.services`가 한다.

vault 밖에는 사용자가 확인한 계획의 osk 등록 항목만 쓴다. 원래 파일은 옆에
`<이름>.osk-backup-<시각>`으로 백업하고, 이 vault의 osk 항목만 더하거나 바꾸거나 걷어
낸다 — 명령이 이 vault의 스크립트·서버를 부르는지로 알아본다. 다시 실행해도 항목을
겹쳐 만들지 않는다. 설치 경로를 따로 기록하지 않고 지금 설정만 본다. 대상 파일은
SETUP이 열거한다.

설치는 `--apply`로 한 번에 적용한다. 새 원격 전송은 계획의 fetch·push 주소를 모두
확인해 `--sync-targets`로 지정해야 한다. 등록 해제만 남아 있는 확인표 절차를 쓴다.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":
    from . import env_boot
    env_boot.dispatch()

from . import (app_selection, core, services, update, response_growth, sync_status, growth_ledger, review_runner, worker_process,
               daemon_control, update_source, update_state, worker_preflight, worker_usage)
from . import app_status, developer, display, doctor, harness as adapters, hub_activity
from .harness import activation, base
from .harness.base import engine_dir, venv_python
from .native_cli import find as _native_cli
from .update_state import canonical_workflow_fix, canonical_workflows
import vault_sync
from .vault import Vault

TICKET = "osk-setup-confirmation.json"
CONFIRM_WITHIN = 3600
CHANGES = ("add", "replace", "remove")
EDITIONS = ("standard", "developer")
AT = "09:00"                      # 정기 실행의 기본 시각
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
INSTRUCTION = ("Explain which registrations and settings will be removed and get explicit confirmation. "
               "Then repeat the same uninstall command within an hour. If the plan changes, ask again.")


class SetupError(Exception):
    pass


def _script(vault: Vault, event: str) -> Path:
    return engine_dir(vault) / "scripts" / "hooks" / base.SCRIPTS[event]


def _server(vault: Vault) -> Path:
    return engine_dir(vault) / "mcp_server.py"


def _command(vault: Vault, adapter, event: str) -> str:
    """훅 설정에 넣을 한 줄 — 호스트가 명령을 넘기는 셸의 인용이고, doctor가 등록을 읽는
    규칙으로 되읽힌다. 경로는 `/`로 쓴다: 호스트가 어느 셸로 돌리든(PowerShell·cmd·bash)
    같은 파일을 가리킨다. 그 셸이 풀 수 없는 경로면 어댑터가 올린다(Antigravity의 cmd는
    따옴표를 풀지 못한다)."""
    return adapter.hook_command([venv_python(vault).as_posix(), _script(vault, event).as_posix()])


def hosts(only: list[str] | None = None) -> list:
    """이을 호스트 — 이름을 주면 그것만, 아니면 이 기기에서 쓰는 흔적(설정 폴더나
    PATH의 CLI)이 있는 호스트."""
    if only:
        return [adapters.get(name) for name in dict.fromkeys(map(app_selection.host, only))]
    return [a for a in adapters.ADAPTERS if a.detected()]


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise SetupError(f"{path}: Not a JSON object")
    return data


def _same_hook_command(tokens: list[str], expected: list[str]) -> bool:
    # Match each trusted entry independently. A fork group may have been
    # registered through a different spelling than the original startup group.
    return tokens == expected or (
        sys.platform == "darwin" and len(tokens) == len(expected) == 2
        and all(base.same_path(token, Path(path)) for token, path in zip(tokens, expected))
    )


def _codex_hook_change(adapter, event: str, groups: list, entries: list, path: Path,
                       desired: dict) -> tuple[str, list, list]:
    """신뢰 키는 파일·사건·묶음·순번을 포함하므로 기존 훅은 제자리에서만 고친다."""
    if any(h.get("disabled") for h in entries):
        return "keep", groups, []
    expected = base.command_tokens(desired["hooks"][0])

    def stale(h):
        limit = h.get("timeout")
        return (not _same_hook_command(h["tokens"], expected)
                or type(limit) not in (int, float) or limit < base.HOOK_TIMEOUT)

    local = [h for h in entries if h["file"] == path]
    remaining, overlap = adapter.hook_coverage(event, [h for h in entries if h["file"] != path])
    if overlap:
        return "manual_edit", groups, []
    result, review = list(groups), []
    # 외부 설정과 정상인 로컬 훅이 담당하는 시작 원인을 먼저 배정한다.
    for h in sorted(local, key=stale):
        g, i = h["group"], h["index"]
        group = groups[g]
        causes = adapter.fires_on(event, h.get("matcher"))
        selected = [s for s in remaining if s in causes]
        remaining = [s for s in remaining if s not in causes]
        narrow = len(selected) < len(causes)
        if not selected or (narrow and len(group["hooks"]) > 1):
            return "manual_edit", groups, []
        replace = stale(h)
        if not narrow and not replace:
            continue
        result[g] = dict(group)
        if replace:
            result[g]["hooks"] = list(group["hooks"])
            result[g]["hooks"][i] = desired["hooks"][0]
        if narrow:
            result[g]["matcher"] = "|".join(selected)
        review.append(result[g].get("matcher"))
    action = "replace" if review else "add" if remaining else "keep"
    if remaining:
        matcher = "|".join(remaining)
        result.append({**desired, "matcher": matcher})
        review.append(matcher)
    return action, result, review


def _hook_change(adapter, event: str, groups: list, entries: list, path: Path,
                 desired: dict | None) -> tuple[str, list, list]:
    """등록은 모든 파일에서 확인하고, 편집할 파일의 조치·새 묶음·검토할 matcher를 반환한다."""
    if desired is not None and adapter.name == "codex" and entries:
        return _codex_hook_change(adapter, event, groups, entries, path, desired)
    local = [h for h in entries if h["file"] == path]
    if desired is None:
        action = "remove" if local else "absent"
    elif len(local) == 1 and desired in groups:
        return "keep", groups, []
    else:
        action = "replace" if local else "add"
    positions = {(h["group"], h["index"]) for h in local}
    kept = []
    for g, group in enumerate(groups):
        hooks = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(hooks, list) or not hooks:
            kept.append(group)
            continue
        rest = [h for i, h in enumerate(hooks) if (g, i) not in positions]
        if rest:
            kept.append(group if len(rest) == len(hooks) else {**group, "hooks": rest})
    if desired is not None:
        kept.append(desired)
    return action, kept, []


def _loader(loader: tuple[Path, str], hooks_left: bool, uninstall: bool) -> dict:
    """훅 설정을 읽어 줄 파일(`Adapter.hook_loader`)의 조치. 다른 vault의 훅이 남으면 걷지 않는다."""
    path, text = loader
    have = path.read_bytes() if path.is_file() else None
    if uninstall:
        action = "absent" if have is None else "keep" if hooks_left else "remove"
    else:
        action = "add" if have is None else "keep" if have == text.encode("utf-8") else "replace"
    return {"file": str(path), "action": action}


def _hooks(vault: Vault, adapter, uninstall: bool) -> dict:
    """훅 설정 파일 하나의 변경 — 사건별 조치(`keep`·`add`·`replace`·`remove`·`absent`·`manual_edit`)와,
    바뀔 때의 새 내용(`content`, 보고에는 싣지 않는다)."""
    files = adapter.hook_files()
    if not files:
        return {"file": None, "events": {}, "changed": False}
    path = files[0]
    try:
        data = _read_json(path)
        table = adapter.hook_table(data)
        if not isinstance(table, dict):
            raise SetupError(f"{path}: `hooks` is not in the {adapter.title} hook format")
        servers, registered, errors = adapter.registrations(loaded={path: data})
        if adapter.name == "codex" and errors and not uninstall:
            raise SetupError("Cannot check all hook registrations. " + "; ".join(errors))
        _, ours = activation.wiring(vault, adapter, servers, registered)
    except (OSError, ValueError, SetupError) as e:
        return {"file": str(path), "error": f"{type(e).__name__}: {e}", "events": {}, "changed": False}
    new, events, notes, review, manual = dict(table), {}, set(), [], []
    for event, name in adapter.events.items():
        groups = table.get(name) if isinstance(table.get(name), list) else []
        matching = [h for h in ours if h["event"] == name]
        for h in matching:
            if h["file"] != path:
                notes.add(f"{name} in {h['file']} will stay in place.")
        for h in registered:
            if h["event"] == name and h not in matching and (other := base.refers(h["tokens"], base.SCRIPTS[event])):
                notes.add(f"{name}: Another vault's osk hooks also run here ({other}) — leaving them untouched")
        try:
            desired = None
            if not uninstall:
                command = _command(vault, adapter, event)
                # Other adapters compare the full generated group. Keep its original spelling.
                if sys.platform == "darwin" and len(matching) == 1:
                    tokens = matching[0]["tokens"]
                    expected = [venv_python(vault).as_posix(), _script(vault, event).as_posix()]
                    if _same_hook_command(tokens, expected):
                        command = adapter.hook_command(tokens)
                desired = adapter.hook_group(event, command)
        except ValueError as e:
            return {"file": str(path), "error": f"{type(e).__name__}: {e}", "events": {}, "changed": False}
        action, result, matchers = _hook_change(adapter, event, groups, matching, path, desired)
        if adapter.name == "codex" and not uninstall:
            if action in CHANGES:
                review.extend(f"{name} ({m})" if m else name for m in matchers or [None])
            if action == "manual_edit":
                where = ", ".join(f"{h['file'].name} group {h['group'] + 1}, hook {h['index'] + 1}" for h in matching)
                manual.append(f"Edit {name} manually ({where}). Check overlapping or invalid matchers and "
                              "keep one osk hook per source. Review affected entries in /hooks.")
            if action != "replace":
                for h in matching:
                    issue = base.hook_issue(h)
                    label = f"{name} (fork)" if h.get("matcher") == "fork" else name
                    if issue == "disabled":
                        notes.add(f"Disabled {label} registration left unchanged. Check it with `setup.py doctor --harness codex`.")
                    elif issue == "no_record":
                        notes.add(f"No trust record for {label}. Check it with `setup.py doctor --harness codex`.")
        events[name] = action
        if result:
            new[name] = result
        else:
            new.pop(name, None)
    out = {"file": str(path), "events": events,
           "changed": any(a in CHANGES for a in events.values())}
    if notes:
        out["notes"] = sorted(notes)
    if review:
        out["review"] = review
    if manual:
        out["manual_edit"] = manual
    if out["changed"]:
        out["content"] = adapter.hook_content(data, new)
    if loader := adapter.hook_loader(engine_dir(vault)):
        out["loader"] = _loader(loader, bool(new), uninstall)
        out["changed"] = out["changed"] or out["loader"]["action"] in CHANGES
    return out


def _mcp(vault: Vault, adapter, uninstall: bool) -> dict:
    """MCP 등록의 조치 — 호스트 CLI로 실행할 명령(`run`)이나, CLI가 없을 때 사람이 할
    명령(`manual`). 등록 CLI가 없는 호스트(`mcp_direct`)는 설정 파일의 새 내용(`content`,
    보고에는 싣지 않는다)이다. 제 것인지는 CLI가 실제로 고치는 파일(`mcp_target`)의 등록으로만
    가린다. 다른 파일에서 찾은 등록으로 CLI를 부르면, 그 파일이 아닌 곳에 있는 남의
    등록이 바뀐다."""
    server, python, target = _server(vault), venv_python(vault), adapter.mcp_target()
    try:
        servers, _hooks, errors = adapter.registrations()
    except (OSError, ValueError) as e:
        return {"action": "error", "error": f"{type(e).__name__}: {e}"}
    mcp_errors = [e for e in errors if any(str(f) in e for f in adapter.mcp_files())]
    if mcp_errors:
        return {"action": "error", "error": "; ".join(mcp_errors)}
    ours = {base.fold(str(target))} if target else set()
    named = [s for s in servers if s["name"] == base.MCP_NAME and base.fold(str(s["file"])) in ours]
    mine = [s for s in named if base.mentions(s["tokens"], server)]
    same = [s for s in mine if s["tokens"][2:] == ["--harness", adapter.name]
            and base.same_path(s["tokens"][0], python) and base.same_path(s["tokens"][1], server)]
    out: dict = {"file": str(target) if target else None}
    elsewhere = sorted({str(s["file"]) for s in servers
                        if s["name"] == base.MCP_NAME and base.fold(str(s["file"])) not in ours})
    if elsewhere:
        out["notes"] = [f"{base.MCP_NAME} is also registered in {f} — setup only manages files edited by the CLI"
                        for f in elsewhere]
    if uninstall:
        out["action"], runs = ("remove", [adapter.mcp_remove_argv()]) if mine else ("absent", [])
    elif len(named) == 1 and same:
        out["action"], runs = "keep", []
    else:
        out["action"] = "replace" if named else "add"
        runs = ([adapter.mcp_remove_argv()] if named else []) + \
            [adapter.mcp_argv(python.as_posix(), server.as_posix())]
        others = [s["tokens"] for s in named if s not in mine]
        if others:
            out["replaces"] = [" ".join(t) for t in others]
    if adapter.mcp_direct:
        # 등록 CLI가 없는 호스트(Kiro·OpenCode) — 설정 파일에 직접 병합한다. 쓰기 직전의 최신 파일로
        # 다시 계획해 쓴다(`_write_mcp`).
        if out["action"] in CHANGES:
            try:
                data = _read_json(target)
            except (OSError, ValueError, SetupError) as e:
                return {"action": "error", "error": f"{type(e).__name__}: {e}"}
            out["content"] = adapter.mcp_write(data, python.as_posix(),
                                               None if uninstall else server.as_posix())
        return out
    return _mcp_cli(adapter, target, runs, out, python, server, bool(mine))


def _mcp_cli(adapter, target: Path, runs: list, out: dict, python: Path, server: Path, mine: bool) -> dict:
    if out["action"] == "replace" and mine:
        # CLI의 remove/add는 이 항목에 둔 제한·사용자 환경까지 지운다. 예전 등록에
        # 호스트 이름만 붙이려다 도구를 다시 켜거나 접근 정책을 잃어서는 안 된다.
        try:
            table = adapter.mcp_servers(base.read_config(target) or {})
            entry = table.get(base.MCP_NAME) if isinstance(table, dict) else None
        except (OSError, ValueError) as e:
            return {"action": "error", "error": f"{type(e).__name__}: {e}"}
        # Codex can change permissions between the last check and a file or CLI replacement.
        if (adapter.name == "codex" or not isinstance(entry, dict) or entry.get("env")
                or set(entry) - {"type", "command", "args", "env"}):
            args = json.dumps([server.as_posix(), "--harness", adapter.name], ensure_ascii=False)
            out["manual_edit"] = (f"Setup will leave `{base.MCP_NAME}` in `{target}` unchanged. "
                                  f"Keep the existing permissions, set command to `{python.as_posix()}` "
                                  f"and args to `{args}`, then restart {adapter.title}.")
            return out
    if runs:
        out["files"] = [str(target)] if target and target.is_file() else []
        cli = shutil.which(adapter.cli)
        if not cli:
            out["manual"] = base.paste_line(runs)
            return out
        try:
            for argv in runs:
                _invocation(cli, argv)
        except ValueError as e:
            return {"action": "error", "error": (
                f"{adapter.cli} on PATH is a batch file ({cli}), so Windows runs it through cmd — {e}. Move "
                "the vault to a path without those characters, or select hosts with --harness to exclude "
                "this one")}
        out["run"] = runs
    return out


def _invocation(cli: str, argv: list[str]) -> list[str] | str:
    """호스트 CLI를 부르는 `subprocess` 인자 — `argv[0]` 자리에 PATH에서 찾은 CLI를 둔다. 배치
    파일이면 cmd가 읽을 명령줄이다(`base.cmd_line`). 넘길 수 없는 인자면 올린다."""
    command = [cli, *argv[1:]]
    if os.name == "nt" and Path(cli).suffix.lower() in (".bat", ".cmd"):
        return base.cmd_line(command)
    return command


def _synced(vault: Vault, path: Path) -> bool:
    """그 파일이 Git에 실려 다른 기기로 가는가 — `.osk/`를 무시하지 않는 옛 vault의 함정이다."""
    try:
        r = subprocess.run(["git", "-C", str(vault.root), "check-ignore", "-q", str(path)],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                           creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 1          # 0 무시된다 · 1 무시되지 않는다 · 128 저장소가 아니다


def _fork_entry(adapter, current: dict, uninstall: bool, enabled: bool | None, *, apps: list[str]) -> dict | None:
    present = adapter.name in current
    have = current.get(adapter.name)
    if uninstall:
        return {"action": "remove", "path": have} if present else None
    if have is False:  # 기존 설정으로 대화별 검토 전체를 끈 경우
        return {"action": "keep", "path": have}
    change = "replace" if present else "add"
    unset = present and have is None
    if enabled is False:
        # A present null keeps the in-session fallback on later setup runs.
        return {"action": "keep" if unset else change, "path": None}
    if (enabled is None and unset) or (isinstance(have, str) and Path(have).is_file()):
        return {"action": "keep", "path": have}
    # Codex Desktop and a separate PATH install can ship different versions.
    # Keep explicit paths and opt-outs above, and leave CLI-only installs alone.
    if bundled := adapter.bundled_review_cli(apps):
        return {"action": change, "path": str(bundled)}
    cli = _native_cli(adapter)
    return {"action": change, "path": cli} if cli else {"action": "manual"}


def _fork(vault: Vault, targets: list, uninstall: bool, enabled: bool | None = None, *, apps: list[str] | None = None) -> dict:
    """백그라운드 검토 CLI를 계획한다. 이미 설정한 유효한 경로는 유지한다."""
    path = response_growth.config_path(vault)
    out: dict = {"file": str(path), "entries": {}, "enabled": enabled}
    try:
        current = _read_json(path)
    except (OSError, ValueError, SetupError) as e:
        return {**out, "error": f"{type(e).__name__}: {e}"}
    out["apps"] = apps or []
    out["entries"] = {a.name: entry for a in targets if a.fork
                      if (entry := _fork_entry(a, current, uninstall, enabled, apps=out["apps"])) is not None}
    if not uninstall and out["entries"] and _synced(vault, path):
        out["notes"] = [f"{path} is not ignored by Git — this device's CLI path will carry over to other "
                        "devices. Add `.osk/` to `.gitignore`"]
    return out


RECOMMENDED = {"codex": ("gpt-6.2-sol", "high"), "claude": ("claude-sonnet-5-6", "xhigh")}


def _review_defaults(name: str) -> tuple[str, str]:
    """Read just the user's model and effort when creating a new daily command."""
    model, effort = RECOMMENDED[name]
    if name == "codex":
        config = worker_preflight.codex_config(os.environ)
        return config.get("model") or model, config.get("model_reasoning_effort") or effort
    config = _read_json(adapters.get(name).home() / "settings.json")
    env = config.get("env") or {}
    if not isinstance(env, dict):
        raise SetupError("Expected an env object in Claude settings.json")
    return (os.getenv("ANTHROPIC_MODEL") or env.get("ANTHROPIC_MODEL") or config.get("model") or model,
            os.getenv("CLAUDE_CODE_EFFORT_LEVEL") or env.get("CLAUDE_CODE_EFFORT_LEVEL")
            or config.get("effortLevel") or effort)


def _daily_command(vault: Vault, name: str, review) -> dict:
    adapter = adapters.get(name)
    cli = _native_cli(adapter)
    if not cli:
        raise SetupError(f"Could not find the {adapter.title} CLI — install it and run again")
    model, effort = review or _review_defaults(name)
    effort = base.cap_effort(effort)
    if not isinstance(model, str) or effort not in ("low", "medium", "high", "xhigh"):
        raise SetupError(f"Choose a model ID and low, medium, high or xhigh with --{name}-review")
    paths = (cli, venv_python(vault).as_posix(), _server(vault).as_posix(), vault.root.as_posix())
    if name == "codex":
        if not worker_preflight.valid_source_model(model):
            raise SetupError("Choose a valid Codex model ID with --codex-review")
        argv = worker_preflight.codex_standalone(*paths, model, effort)
    else:
        if not worker_preflight.valid_source_model(model.removesuffix("[1m]")):
            raise SetupError("Choose a valid Claude model ID or alias with --claude-review")
        argv = [*adapter.growth_argv(*paths, effort), "--model", model]
    return {"action": "add", "argv": argv, "harness": name, "model": model, "effort": effort}


def _schedule(vault: Vault, manager, harness: str | None, at: str, uninstall: bool, *,
              reviews: dict | None = None) -> dict:
    """Reuse existing files. Only an explicit auto choice registers both subscriptions."""
    file = vault.root / ".osk" / "growth-command.json"
    out: dict = {"command_file": str(file), "at": at}
    if uninstall:
        out["task"] = services.plan(vault, manager, "growth", None, True)
        return out
    workers = worker_usage.PROVIDERS if harness == "auto" else (harness,)
    reviews = reviews or {}
    files = []
    notes = []
    for index, name in enumerate(workers):
        path = file.with_name("growth-command-claude.json") if index else file
        try:
            if path.is_file():
                if name in reviews:
                    raise SetupError(f"Keep or edit the existing command in {path} before choosing a new model.")
                argv = json.loads(path.read_text(encoding="utf-8-sig"))
                command = {"action": "keep"}
            else:
                if not name:
                    raise SetupError("No daily command file or selected Codex or Claude CLI available")
                command = _daily_command(vault, name, reviews.get(name))
                argv = command["argv"]
            checked = worker_process.check_command(vault, argv)
            if not checked["ok"]:
                raise SetupError("Cannot use the command — " + "; ".join(checked["violations"]))
            if name and worker_usage.provider(argv) != name:
                raise SetupError(f"Expected {name} in {path}. Review the existing command or reuse it with --schedule.")
            if isinstance(manager, services.Launchd) and not os.path.dirname(argv[0]):
                if shutil.which(argv[0], path=services.LAUNCHD_PATH) != checked["executable"]:
                    raise SetupError(f"launchd cannot find the same {argv[0]} on its PATH. Use an absolute path in {path}.")
        except (OSError, ValueError, SetupError) as e:
            return {**out, "error": str(e)}
        files.append(path)
        if index:
            out["claude_command"] = {**command, "file": str(path)}
        else:
            out["command"] = {**command, "argv": argv}
    out["command_files"] = [str(f) for f in files]
    out["task"] = services.plan(vault, manager, "growth", services.job(vault, "growth", command_files=files, at=at), False)
    runner = review_runner.status(vault)
    if runner["role"] in ("secondary", "pending"):
        notes.append("This registration processes local chats only. Shared reviews require an accepted handoff.")
    elif runner["role"] == "unassigned" and out["task"].get("action") == "add" and growth_ledger.daily_status(vault)["ran"]:
        notes.append("A scheduled run occurred within the last 3 days. If another device runs it, shared reviews "
                     "would run twice. Ask the user which checkout should keep them, run `osk growth handoff "
                     "--initial` there and sync. The other devices then review only their own chats.")
    spare = file.with_name("growth-command-claude.json")
    if out["task"].get("action") == "replace" and spare not in files and any(
            base.fold(str(spare)) in map(base.fold, r["tokens"]) for r in manager.entries()
            if r["id"] in out["task"]["remove"]):
        notes.append("The current task also runs Claude when Codex runs out of quota. This registration drops it. "
                     "Use --schedule auto to keep both.")
    if out["command"]["action"] == "add" and _synced(vault, file):
        notes.append(f"{file} is not ignored by Git — add `.osk/` to `.gitignore`")
    if notes:
        out["notes"] = notes
    return out


def _sync_checks(vault: Vault) -> tuple[str | None, list[str], list[str]]:
    """동기화 데몬의 전제 — 저장소 루트, 로컬 `main`, 커밋할 작성자 정보, 그리고 `origin`이 있으면
    개인 원격과 묻지 않는 push. `origin`이 없으면 오류가 아니다 — 데몬은 커밋만 한다
    (`sync_daemon.once`).
    (fetch 주소, push 대상들, 오류). push 대상은 `pushurl`과 `pushInsteadOf`를 푼 실제 전송
    자리다 — fetch 주소만 보면 다른 곳으로 가는 push를 확인하지 못한다."""
    root = vault.root
    try:
        if not vault_sync.is_git_repo(root, timeout=60):
            return None, [], ["Vault is not the root of the Git repository — the daemon only runs at the repository root"]
        url, pushes = vault_sync.remote_targets(root)
        main = vault_sync.run_git(root, ["rev-parse", "--verify", "--quiet", "refs/heads/main"], 60, text=False)
        errors = [] if main.returncode == 0 else ["No local `main` branch — the daemon syncs only `main`"]
        if vault_sync.run_git(root, ["var", "GIT_COMMITTER_IDENT"], 60, text=False).returncode:
            errors.append("No commit author configured — set `git config --local user.name` and `user.email` "
                          "(INSTALL-AGENT step 1). The daemon cannot commit without an author.")
        public = [u for u in dict.fromkeys([url, *pushes]) if u and update_state.is_canonical(u)]
        if public:
            errors.append("origin's fetch/push targets include the public upstream repository (" + ", ".join(public)
                          + ") — keep only a private repository")
        return url, pushes, errors
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        return None, [], [f"Failed to execute git — {e}"]


def _sync(vault: Vault, manager, uninstall: bool) -> dict:
    """동기화 데몬 — 전제를 확인한 뒤 운영체제의 상시 서비스로 둔다. push 대상은 계획에 실려
    확인 대상이 된다. `origin`이 없으면 계획의 `origin`은 None이고 데몬은 커밋만 한다.
    확인한 fetch·push 대상은 적용 때 `.osk/sync-targets.json`에 적는다(`targets`) — 데몬은 그
    대상으로만 보내므로, origin이 바뀌면 작업 등록이 `keep`이어도 다시 확인할 변경이다."""
    file = vault.root / vault_sync.TARGETS
    if uninstall:
        # 데몬의 마지막 결과 기록도 걷는다 — 남으면 세션 시작이 "돌지 않는 데몬"을 알린다.
        leftover = file.is_file() or sync_status.last(vault.root) is not None
        return {"task": services.plan(vault, manager, "sync", None, True),
                "targets": {"file": str(file), "action": "remove" if leftover else "absent"}}
    url, pushes, errors = _sync_checks(vault)
    if errors:
        return {"origin": url, "push": pushes, "error": "; ".join(errors)}
    same = vault_sync.targets_match(vault_sync.approved_targets(vault.root), url, pushes)
    identity = json.dumps([str(vault.root), url, sorted(pushes)], ensure_ascii=False).encode("utf-8")
    out = {"origin": url, "push": pushes, "targets_id": core.sha256_bytes(identity),
           "targets": {"file": str(file), "action": "keep" if same else "record"},
           "task": services.plan(vault, manager, "sync", services.job(vault, "sync"), False)}
    leftover = canonical_workflows(vault)
    if leftover:
        out["notes"] = [
            f"Upstream-only workflows ({', '.join(leftover)}) remain. Upstream CI may run on every push to main. "
            + canonical_workflow_fix(leftover)
        ]
    return out


def _verify_sync(vault: Vault, part: dict, *, probe: bool = False) -> str | None:
    """계획은 원격에 접속하지 않는다. 동의한 전송 대상에 대해서만 무인 push 가능 여부를 본다."""
    try:
        url, pushes = vault_sync.remote_targets(vault.root)
        if (not vault_sync.targets_match(part, url, pushes)
                or part["targets"]["action"] == "keep"
                and not vault_sync.targets_match(vault_sync.approved_targets(vault.root), url, pushes)):
            return "Sync targets changed. Review the current fetch and push destinations with --sync."
        if probe and url:
            code, out, err = update_source.git_unattended(
                ["-C", str(vault.root), "push", "--dry-run", "--no-verify", "--porcelain", "origin", "main"],
                timeout=90)
            # A remote ahead of main may reject the push even though authentication succeeded.
            if code and "[rejected]" not in out:
                return "Could not push without prompting. Check access to each private repository. " + (err or out)[-200:]
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        return f"Failed to verify sync targets: {e}"
    return None


def _release(vault: Vault) -> tuple[str, str]:
    """The installation ZIP keeps the original release.json, even for omitted upstream files."""
    try:
        # release.py writes LF. Only undo a Windows checkout's CRLF conversion.
        data = (vault.root / update_state.ATTESTATION).read_bytes().replace(b"\r\n", b"\n")
        version = json.loads(data.decode("utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SetupError(f"Failed to read release version from {update_state.ATTESTATION}: {e} — did you "
                         "clone a release tag?")
    if not update_source.semver(version):
        raise SetupError(f"Version in {update_state.ATTESTATION} is not an official release: {version!r}")
    return version, core.sha256_bytes(data)


def _baseline(vault: Vault, uninstall: bool) -> dict | None:
    """릴리스 기준선 — 기록이 없으면 이 vault가 받은 판으로 적는 갱신의 계획."""
    if uninstall:
        return None
    try:
        current = update_state.current_version(vault)
    except (OSError, ValueError) as e:
        return {"state": "error", "error": f"Could not read update journal: {e}"}
    if current:
        return {"state": "recorded", "current": current}
    try:
        version, attestation = _release(vault)
        rep = update.run(vault, ref=version)
    except (SetupError, update_state.UpdateError, OSError) as e:
        return {"state": "error", "error": str(e)}
    reasons = rep.get("approval_reasons")
    if not rep.get("ok") or not rep.get("review_id") or reasons != []:
        return {"state": "error", "version": version, "approval_reasons": reasons,
                "error": f"Review the update plan for {version} separately before setup. "
                         + str(reasons or rep.get("error") or "Could not verify the release plan.")}
    if (rep.get("version") != version or (rep.get("origin") or {}).get("kind") != "official"
            or rep.get("attestation") != attestation):
        return {"state": "error", "version": version,
                "error": f"The installed release.json does not match the official release for {version}. "
                         "Check the installation archive before running setup again."}
    return {"state": "record", "version": version, "attestation": attestation, "review_id": rep["review_id"],
            "files": rep.get("files"), "rebaseline": len(rep.get("rebaseline") or []),
            "add": len(rep.get("add") or []), "update": len(rep.get("update") or []),
            "conflict": len(rep.get("conflict") or []),
            "governance": (rep.get("governance") or {}).get("protect")}


def _human(vault: Vault, items: list[dict], baseline: dict | None, uninstall: bool, extras: dict,
           *, check_login: bool = False) -> list[str]:
    steps = []
    for item in items:
        adapter, mcp, hooks = adapters.get(item["harness"]), item["mcp"], item["hooks"]
        if mcp.get("manual"):
            steps.append(f"{adapter.title}: Run `{mcp['manual']}` — the `{adapter.cli}` CLI is not in PATH")
        if mcp.get("manual_edit"):
            steps.append(mcp["manual_edit"])
        steps.extend(hooks.get("manual_edit", []))
        if adapter.trust and not uninstall and (adapter.name != "codex" or hooks.get("review")):
            steps.append(adapter.trust.format(events=", ".join(hooks.get("review", []))))
        if uninstall and (hooks.get("changed") or mcp.get("action") in CHANGES):
            steps.append(f"Start a new {adapter.title} session — hooks and MCP are loaded at session start")
    if not items and not uninstall:
        steps.append(f"Could not find any trace of {'·'.join(a.title for a in adapters.ADAPTERS)} on this "
                     "device (config folder or CLI in PATH) — install one and re-run, or select one with "
                     "--harness")
    if baseline and baseline.get("state") == "record":
        steps.append("Commit the baseline record (`00_Scope/Workbench/_ledger/update.jsonl`)")
    runner = extras.get("review_runner")
    if runner and runner["first"]:
        steps.append("This checkout handles shared reviews. Sync Workbench/_ledger/review_owner.jsonl with the vault.")
    if not uninstall:
        steps += _fork_human(extras.get("fork") or {}, check_login=check_login)
        steps += _extras_human(vault, extras)
    if not uninstall and items:
        first, *others = items
        steps.append(f"Open one project folder in {first['title']}. In a new conversation send "
                     f"“{activation.CHECK_PROMPT}” as the first message. Check that the Start hook's "
                     "one-time overview call returns “MCP verified”. "
                     f"After the first response finishes, run `setup.py doctor --harness {first['harness']} "
                     "--verify`. Automatic capture is confirmed only when both checks succeed.")
        steps += [f"When you first use {h['title']}, repeat the same check and run `setup.py doctor "
                  f"--harness {h['harness']} --verify`" for h in others]
    return steps


def _fork_signed_in(name: str, cli: str) -> bool:
    """After approval only. Use the fork's local status checks and discard account details."""
    args = adapters.get(name).login_status
    if not args or not Path(cli).is_absolute():
        return False
    try:
        r = subprocess.run(_invocation(cli, [cli, *args]), env=worker_preflight.subscription_env(),
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                           timeout=2, creationflags=_NO_WINDOW)
        return worker_preflight.subscription_login(name, r)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _fork_human(fork: dict, *, check_login: bool = False) -> list[str]:
    steps = []
    for name, e in fork.get("entries", {}).items():
        adapter = adapters.get(name)
        if e["action"] == "manual":
            steps.append(f"{adapter.title} fork: native CLI not found — enter the absolute path to the `"
                         f"{name}` CLI in `{fork['file']}` (Getting Started guide, 'Background fork review')")
        elif e["action"] in ("add", "replace") and e["path"] is not None:
            login = ""
            if not (check_login and _fork_signed_in(name, e["path"])):
                cmd = core.shell_join([e["path"], *adapter.login.split()]) if adapter.login else ""
                login = "Sign in only if needed" + (f" with `{cmd}`. " if cmd else ". ")
            launcher = r".\osk-cli.cmd" if os.name == "nt" else "sh osk-cli.sh"
            steps.append(f"{adapter.title} fork: {login}Verify with `{launcher} fork doctor --harness {name}`.")
    return steps


def _extras_human(vault: Vault, extras: dict) -> list[str]:
    steps = []
    s = extras.get("schedule") or {}
    if reason := s.get("skipped"):
        steps.append(f"Daily review not registered — {reason}. To enable later, use setup.py with the selected "
                     "apps and --schedule codex or --schedule claude, then --apply.")
    elif s.get("command") and not s.get("error"):
        argv = s["command"]["argv"]
        worker = worker_usage.provider(argv) or argv[0]
        steps.append(f"Daily review with {worker} at {s['at']} local time. Skip on first install with "
                     "--no-schedule. Remove later with setup.py --uninstall --schedule --apply.")
    for part in ("command", "claude_command"):
        command = s.get(part, {})
        if command.get("harness"):
            adapter = adapters.get(command["harness"])
            steps.append(f"Daily review uses your {adapter.title} subscription ({command['model']}, "
                         f"{command['effort']}) — sign in with `{command['argv'][0]} {adapter.login}`")
    if s.get("task", {}).get("action") in ("add", "replace"):
        steps.append("Manually trigger the scheduled run once to check the result: `" + core.shell_join(
            [str(venv_python(vault)), str(services.script(vault, "growth")), "--command-file", s["command_file"],
             "--limit", "1"]) + "`")
    y = extras.get("sync") or {}
    recording = (y.get("targets") or {}).get("action") == "record"
    if y.get("task", {}).get("action") in ("add", "replace") or recording:
        if y.get("origin"):
            steps.append("Verify that origin's push targets (" + ", ".join(y.get("push") or [y["origin"]])
                         + (") are all private repositories — the daemon commits the entire vault and "
                            "pushes it to each target. Check the repository settings, since the URL alone "
                            "does not tell you whether a repository is private."))
        else:
            steps.append("No remote is configured, so the daemon only commits locally. There is no copy "
                         "outside this device. To enable pushes, add a private repository as origin and "
                         "review the destinations with `setup.py --sync` (public-docs/OPERATE-AGENT.md).")
    if recording:
        steps.append("The daemon uses the destinations in `.osk/sync-targets.json`. Review changes with "
                     "`setup.py --sync`. After approving every destination, pass "
                     "`--sync --sync-targets <sync.targets_id> --apply`.")
    if any((extras.get(k) or {}).get("task", {}).get("backend") == "systemd"
           and extras[k]["task"].get("action") in ("add", "replace") for k in ("schedule", "sync")):
        steps.append("To keep it running after logout, run `loginctl enable-linger $USER`")
    return steps


def _extras_changes(extras: dict) -> bool:
    fork = extras.get("fork") or {}
    return (any(e["action"] in CHANGES for e in fork.get("entries", {}).values())
            or any((extras.get(k) or {}).get("task", {}).get("action") in CHANGES
                   for k in ("schedule", "sync"))
            or any((extras.get("schedule") or {}).get(k, {}).get("action") == "add"
                   for k in ("command", "claude_command"))
            or ((extras.get("sync") or {}).get("targets") or {}).get("action") in ("record", "remove"))


def _extras_errors(extras: dict) -> list[str]:
    names = {"fork": "fork", "schedule": "Scheduled run", "sync": "Sync Daemon", "review_runner": "Review runner"}
    return [f"{names[k]}: {e}" for k, part in extras.items()
            for e in (part.get("error"), part.get("task", {}).get("error")) if e]


def plan(vault: Vault, only: list[str] | None = None, uninstall: bool = False, *, fork: bool | None = None,
         schedule: str | None = None, no_schedule: bool = False, at: str = AT, sync: bool = False,
         edition: str | None = None, reviews: dict | None = None) -> dict:
    """계획 — 호스트의 MCP·훅, 기준선, 백그라운드 검토와 선택 기능. 해제에서 기능을
    고르면 그 기능만 걷는다. 아무것도 고르지 않으면 이 vault의 osk 등록을 다 걷는다 —
    `--harness`로 호스트를 고른 해제는 그 호스트의 것(fork 설정 포함)만이다."""
    features = fork is True or schedule is not None or sync
    everything = uninstall and not features
    targets = hosts(only) if everything or not uninstall else []
    items = [{"harness": a.name, "title": a.title, "mcp": _mcp(vault, a, uninstall),
              "hooks": _hooks(vault, a, uninstall)} for a in targets]
    baseline = _baseline(vault, uninstall)
    extras: dict = {}
    errors = []
    before = after = None
    if everything or items:
        if uninstall:
            manual = {i["harness"] for i in items if i["mcp"].get("manual")}
            selected = [name for name in (only or adapters.NAMES) if name not in manual]
        else:
            selected = only or [a.name for a in targets]
        try:
            before = app_selection.read(vault)
            after = app_selection.updated(before or [], selected, uninstall)
        except (OSError, ValueError) as e:
            errors.append(f"App selection: {e}")
    if not uninstall or fork is True or everything:
        pool = targets
        if uninstall:
            pool = hosts(only) if only else list(adapters.ADAPTERS)
        if only:
            # Both Codex apps use the same registration and review settings.
            fork_hosts = {app_selection.host(app) for app in only}
            pool = [a for a in pool if a.name in fork_hosts]
        extras["fork"] = _fork(vault, pool, uninstall, fork, apps=after)
    system = not only and everything
    # The release baseline travels with the vault. Local app settings alone cannot identify a new vault.
    first = bool(items) and before is None and (baseline or {}).get("state") == "record"
    if items and not uninstall:
        extras["review_runner"] = {"first": first, **review_runner.status(vault)}
    automatic = first and not no_schedule and schedule is None
    manager = services.backend(vault) if schedule is not None or sync or system or automatic else None
    if reviews and (uninstall or not set(reviews) <= set(worker_usage.PROVIDERS if schedule == "auto" else [schedule])):
        errors.append("Review settings require a matching --schedule codex, claude or auto.")
    elif not uninstall and (automatic or schedule is not None) and not services.SCHEDULE_TIME.fullmatch(at):
        errors.append(f"Time must be in 24-hour format HH:MM — {at!r}")
    elif schedule is not None or system:
        extras["schedule"] = _schedule(vault, manager, schedule or None, at, uninstall, reviews=reviews)
    elif automatic:
        # Only selected apps may supply a new command. Do not enlist a second subscription by default.
        selected = {a.name for a in targets}
        names = [n for n in worker_usage.PROVIDERS if n in selected and _native_cli(adapters.get(n))]
        if (vault.root / ".osk" / "growth-command.json").is_file():
            names = []
        failed = []
        for name in names or [None]:
            daily = _schedule(vault, manager, name, at, False)
            reason = daily.get("error") or daily.get("task", {}).get("error")
            if not reason:
                daily["default"] = True
                if failed:
                    daily.setdefault("notes", []).append(f"Daily review uses {name} because Codex is unavailable — {failed[0]}")
                break
            failed.append(reason)
        extras["schedule"] = {"skipped": "; ".join(dict.fromkeys(failed))} if reason else daily
    elif first:
        extras["schedule"] = {"skipped": "disabled by --no-schedule"}
    if sync or system:
        extras["sync"] = _sync(vault, manager, uninstall)
    changes = (bool(baseline and baseline.get("state") == "record")
               or bool(extras.get("review_runner", {}).get("owner_id") and not extras["review_runner"]["runner_id"])
               or any(i["hooks"].get("changed") or i["mcp"].get("run") or "content" in i["mcp"]
                      for i in items)
               or _extras_changes(extras))
    errors += [f"{i['title']} {part}: {i[part]['error']}" for i in items for part in ("mcp", "hooks")
               if i[part].get("error")] + _extras_errors(extras)
    if baseline and baseline.get("state") == "error":
        errors.append(f"Baseline: {baseline['error']}")
    # 구버전에서 등록을 없애면 빈 목록을 남겨 과거의 사용 기록이 앱을 다시 올리지 않게 한다.
    if after is not None and before != after and (after or before or changes):
        extras["apps"] = {"before": before, "after": after}
        changes = True
    if edition is not None:
        extras["edition"] = edition
        try:
            current = developer.status(vault)["edition"]
            changes = changes or current != edition
        except (OSError, ValueError) as e:
            errors.append(f"Edition: {e}")
    # 확인 대상은 osk 조치다 — 설정 파일의 다른 내용은 쓰기 직전에 최신으로 다시 읽으므로
    # (`_write`) 그것이 바뀌었다고 다시 확인받을 일은 없다.
    identity = {"root": str(vault.root), "python": str(venv_python(vault)), "uninstall": uninstall,
                "items": _shown(items), "baseline": baseline, **extras}
    return {"ok": not errors, "root": str(vault.root), "python": str(venv_python(vault)),
            "uninstall": uninstall, "baseline": baseline, "hosts": items, **extras,
            "human": _human(vault, items, baseline, uninstall, extras), "changes": changes,
            **({"errors": errors} if errors else {}),
            "review_id": core.sha256_bytes(json.dumps(identity, ensure_ascii=False, sort_keys=True,
                                                      separators=(",", ":")).encode("utf-8"))}


def _shown(items: list[dict]) -> list[dict]:
    """계획 항목에서 새 파일 내용(`content`)을 뺀 것 — 보고와 확인의 대상이다."""
    return [{**i, **{part: {k: v for k, v in i[part].items() if k != "content"} for part in ("mcp", "hooks")}}
            for i in items]


def report(p: dict) -> dict:
    """사람과 에이전트에게 보이는 계획 — 새 파일 내용은 싣지 않는다."""
    return {**p, "hosts": _shown(p["hosts"])}


def _backup(path: Path, stamp: str) -> str | None:
    if not path.is_file():
        return None
    dest = path.with_name(f"{path.name}.osk-backup-{stamp}")
    shutil.copy2(path, dest)
    return str(dest)


def _record_baseline(vault: Vault, b: dict) -> dict:
    """갱신이 잠금 안에서 계획과 허용 여부를 다시 검증한다. 별도 갱신의 확인표는 건드리지 않는다."""
    version = b["version"]
    try:
        if _release(vault) != (version, b["attestation"]):
            return {"ok": False, "error": "The installed release.json changed. Review setup again."}
        rep = update.run(vault, ref=version, apply=True, baseline_review_id=b["review_id"])
        current = update_state.current_version(vault)
    except (OSError, ValueError, SetupError, update_state.UpdateError) as e:
        return {"ok": False, "error": str(e)}
    if not rep.get("ok") or rep.get("approval_required") or current != version:
        return {"ok": False, "error": rep.get("error") or "Could not verify the planned baseline. Review the update plan."}
    return {"ok": True, "current": current,
            "governance_protected": rep.get("governance_protected")}


def _write(step: dict, path: Path, replan, keys: tuple, approved: dict, stamp: str) -> dict:
    """확인한 계획의 파일을 쓴다 — 계획 때의 사본이 아니라 쓰기 직전의 최신 파일로 다시
    계획한 내용이다. 확인을 기다리거나 앞 단계를 적용하는 사이 다른 도구나 사용자가 고친 것
    (권한 제한·다른 훅·다른 서버)을 지우지 않기 위해서다. 확인한 osk 조치(`keys`)가 그 사이
    달라졌으면 쓰지 않는다. 읽는 동안 파일이 바뀌면 다시 읽는다. 새 내용이 None이면
    파일을 지운다(백업은 남긴다)."""
    key = keys[0]
    for _attempt in range(3):
        before = path.read_bytes() if path.is_file() else None
        fresh = replan()
        if fresh.get("error"):
            return {**step, "ok": False, "error": fresh["error"]}
        if [fresh.get(k) for k in keys] != [approved.get(k) for k in keys]:
            return {**step, "ok": False, "error": (
                "The osk entries changed after confirmation — no changes were written. Re-plan setup and "
                "get confirmation again")}
        if "content" not in fresh:
            return {**step, "ok": True, key: fresh[key]}
        if (path.read_bytes() if path.is_file() else None) != before:
            continue
        backup = _backup(path, stamp)
        result = {**step, **({"backup": backup} if backup else {})}
        content = fresh["content"]
        try:
            if content is None:
                if not path.is_file() or path.read_bytes() != before:
                    raise core.TargetChangedError
                path.unlink()
            else:
                data = (json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                if before is None:
                    core.atomic_create(path, data)
                else:
                    core.atomic_write(path, data, expect_hash=core.sha256_bytes(before))
        except (core.TargetChangedError, FileExistsError):
            return {**result, "ok": False, "error": (
                "The configuration changed before saving. This file was left untouched. "
                "Re-plan setup and review the latest settings.")}
        return {**result, "ok": True, key: fresh[key]}
    return {**step, "ok": False, "error": "The configuration file kept changing during write attempts — no changes were written"}


def _write_loader(vault: Vault, adapter, action: str) -> None:
    path, text = adapter.hook_loader(engine_dir(vault))
    if action == "remove":
        path.unlink(missing_ok=True)
    elif action in CHANGES:
        core.atomic_write(path, text.encode("utf-8"))


def _write_hooks(vault: Vault, adapter, approved: dict, uninstall: bool, stamp: str) -> dict:
    result = _write({"step": f"{adapter.name} hooks", "file": approved["file"]}, Path(approved["file"]),
                    lambda: _hooks(vault, adapter, uninstall), ("events", "review", "loader"), approved, stamp)
    if result["ok"] and "loader" in approved:
        # 훅 설정이 먼저다 — 호스트가 이 파일을 불러올 때 읽을 것이 있어야 한다
        _write_loader(vault, adapter, approved["loader"]["action"])
    return result


def _write_mcp(vault: Vault, adapter, approved: dict, uninstall: bool, stamp: str) -> dict:
    """MCP 설정 파일에 osk 서버 항목만 병합한다. 확인한 조치와
    그것이 바꿀 남의 등록(`replaces`)이 그대로일 때만 쓴다."""
    return _write({"step": f"{adapter.name} mcp", "file": approved["file"]}, Path(approved["file"]),
                  lambda: _mcp(vault, adapter, uninstall), ("action", "replaces"), approved, stamp)


def _apply_mcp_cli(vault: Vault, adapter, mcp: dict, uninstall: bool, stamp: str) -> tuple[list, list]:
    # 이름으로 걷는 명령은 그 사이 다른 vault가 그 이름을 가져가도 같다. 확인받은
    # 명령과 그것이 걷는 남의 등록(`replaces`)까지 모두 같은지 다시 본다.
    now = _mcp(vault, adapter, uninstall)
    if any(now.get(k) != mcp.get(k) for k in ("action", "run", "replaces")):
        return [{"step": f"{adapter.name} mcp", "ok": False,
                 "error": "The MCP registration changed after confirmation — the command was not run. "
                          "Re-plan setup and get confirmation again"}], []
    backups = [b for f in mcp["files"] for b in [_backup(Path(f), stamp)] if b]
    cli = shutil.which(adapter.cli)
    done = []
    for argv in mcp["run"]:
        try:
            r = subprocess.run(_invocation(cli or argv[0], argv), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120,
                               stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            code, output = r.returncode, (r.stdout + r.stderr).strip()[-400:]
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            code, output = None, f"{type(e).__name__}: {e}"
        # 옛 등록을 걷는 명령은 그 등록이 다른 범위에 있으면 실패할 수 있다 — 뒤의 등록이 판정한다.
        removing = argv == adapter.mcp_remove_argv() and mcp["action"] == "replace"
        done.append({"step": f"{adapter.name} mcp", "command": core.shell_join(argv),
                     "ok": code == 0 or removing, "returncode": code, "output": output})
    return done, backups


def _activation_step(vault: Vault, name: str) -> dict:
    """실제 등록을 바꾼 호스트의 검증 기준을 갱신한다. 옛 대화로 새 설정을 증명하지 않는다."""
    try:
        saved = activation.applied(vault, name)
    except (OSError, ValueError):
        saved = False
    return {"step": f"Time {name} was applied", "ok": saved,
            **({} if saved else {"error": "Settings were written, but the verification baseline could not "
                                          "be saved. Verify again in a new conversation"})}


def _apply(vault: Vault, p: dict) -> dict:
    stamp = datetime.now(core.KST).strftime("%Y%m%d-%H%M%S")
    done, backups, pending = [], [], []
    failed_hosts = set()
    if "sync" in p and not p["uninstall"]:
        error = _verify_sync(vault, p["sync"], probe=True)
        if error:
            return {**report(p), "ok": False, "applied": False, "errors": [error]}
    if p["baseline"] and p["baseline"].get("state") == "record":
        result = _record_baseline(vault, p["baseline"])
        done.append({"step": "baseline", **result})
        if not result["ok"]:
            return {**report(p), "ok": False, "applied": False, "steps": done}
    for item in p["hosts"]:
        start = len(done)
        adapter, mcp, hooks = adapters.get(item["harness"]), item["mcp"], item["hooks"]
        if mcp.get("run"):
            results, saved = _apply_mcp_cli(vault, adapter, mcp, p["uninstall"], stamp)
            done += results
            backups += saved
        if "content" in mcp:
            try:
                result = _write_mcp(vault, adapter, mcp, p["uninstall"], stamp)
            except OSError as e:
                result = {"step": f"{adapter.name} mcp", "file": mcp["file"], "ok": False,
                          "error": f"{type(e).__name__}: {e}"}
            backups += [result.pop("backup")] if result.get("backup") else []
            done.append(result)
        if hooks.get("changed"):
            try:
                result = _write_hooks(vault, adapter, hooks, p["uninstall"], stamp)
            except OSError as e:
                result = {"step": f"{adapter.name} hooks", "file": hooks["file"], "ok": False,
                          "error": f"{type(e).__name__}: {e}"}
            backups += [result.pop("backup")] if result.get("backup") else []
            done.append(result)
        if not all(s["ok"] for s in done[start:]):
            failed_hosts.add(adapter.name)
        elif not p["uninstall"] and len(done) > start:
            done.append(_activation_step(vault, adapter.name))
            pending.append(adapter.title)
    for result in _apply_extras(vault, p, stamp):
        backups += result.pop("backups", [])
        done.append(result)
    if "apps" in p:
        before, after = p["apps"]["before"], p["apps"]["after"]
        if p["uninstall"] and failed_hosts:
            after = [app for app in before or [] if app in after or app_selection.host(app) in failed_hosts]
        try:
            app_selection.apply(vault, before, after)
            done.append({"step": "App selection", "ok": True})
        except (OSError, ValueError) as e:
            done.append({"step": "App selection", "ok": False, "error": str(e)})
    ok = all(s["ok"] for s in done)
    # Opt in only after all requested connections and services have succeeded.
    if ok and "edition" in p:
        try:
            developer.configure(vault, p["edition"] == "developer")
            done.append({"step": "Edition", "ok": True})
        except (OSError, ValueError) as e:
            ok = False
            done.append({"step": "Edition", "ok": False, "error": str(e)})
    human = _human(vault, p["hosts"], p["baseline"], p["uninstall"], p, check_login=ok)
    if ok and "review_runner" in p and not p["review_runner"]["runner_id"]:
        try:
            runner = hub_activity.install(vault, first=p["review_runner"]["first"])
            done.append({"step": "Shared review runner", "ok": True, **runner})
        except (OSError, ValueError) as exc:
            if p["review_runner"]["first"]:
                ok = False
                done.append({"step": "Shared review runner", "ok": False, "error": str(exc)})
            else:   # only the activity baseline is missing, and the next session start takes it again
                human.append(f"Hub activity baseline deferred until the next session: {exc}")
    return {"ok": ok, "applied": True, "uninstall": p["uninstall"], "steps": done,
            **({"edition": p["edition"]} if ok and "edition" in p else {}),
            "backups": backups, "human": human,
            **({"note": f"{', '.join(pending)} settings applied · awaiting verification of the first turn "
                        "in a new conversation"} if pending else {})}


def _write_fork(vault: Vault, approved: dict, uninstall: bool, stamp: str) -> dict:
    """fork 설정을 쓴다 — 확인한 호스트의 항목만 더하거나 걷고, 다른 키는 그대로 둔다. `.osk/` 설정은
    데몬의 rebase·되돌리기와 겹치지 않게 `core.device_lock` 안에서 읽고 쓴다(이 파일의 다른 쓰기도 같다)."""
    path = Path(approved["file"])
    step = {"step": "fork CLI", "file": str(path)}
    with core.device_lock(vault):
        now = _fork(vault, [adapters.get(n) for n in approved["entries"]], uninstall, approved["enabled"],
                    apps=approved.get("apps"))
        if now.get("error") or now["entries"] != approved["entries"]:
            return {**step, "ok": False, "error": (
                "The fork configuration changed after confirmation — no changes were written. Re-plan setup "
                "and get confirmation again")}
        data = _read_json(path)
        for name, e in approved["entries"].items():
            if e["action"] in ("add", "replace"):
                data[name] = e["path"]
            elif e["action"] == "remove":
                data.pop(name, None)
        backup = _backup(path, stamp)
        if data:
            path.parent.mkdir(parents=True, exist_ok=True)
            core.atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        else:
            path.unlink(missing_ok=True)
    return {**step, "ok": True, **({"backups": [backup]} if backup else {})}


def _write_command(vault: Vault, file: str, argv: list[str]) -> dict:
    """정기 실행의 명령 파일을 만든다 — 그 사이 생겼으면 덮지 않는다."""
    path = Path(file)
    step = {"step": "growth command", "file": str(path)}
    with core.device_lock(vault):
        if path.exists():
            return {**step, "ok": False, "error": (
                "The command file was created after confirmation — it was not overwritten. Re-plan setup "
                "and get confirmation again")}
        path.parent.mkdir(parents=True, exist_ok=True)
        core.atomic_write(path, (json.dumps(argv, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return {**step, "ok": True}


def _stop_daemon(vault: Vault) -> list[int]:
    """이 vault의 데몬을 멈춘다 — 작업 스케줄러의 작업은 데몬을 띄우고 끝나므로 작업을 지워도
    데몬은 남는다. 갱신과 같은 규율로 작업 트리 변경 잠금을 먼저 잡는다."""
    from ._portalock import unlock
    snapshot = daemon_control.daemon_processes(vault)
    if snapshot:
        with open(daemon_control.sync_lock_path(vault), "w") as lock:
            daemon_control.lock_within(lock, 120, "Working tree modification lock has not cleared after more "
                                                  "than 2 minutes — retry shortly")
            try:
                return daemon_control.kill_processes(snapshot, vault)
            finally:
                unlock(lock)
    return []


def _write_targets(vault: Vault, part: dict, uninstall: bool) -> dict:
    """데몬이 보낼 대상을 적는다 — 확인한 계획의 origin·push 대상 그대로. 해제면 지운다."""
    path = vault.root / vault_sync.TARGETS
    step = {"step": "remote sync targets", "file": str(path)}
    try:
        with core.device_lock(vault):
            if uninstall:
                path.unlink(missing_ok=True)
                sync_status.lock_path(vault.root, sync_status.STATUS).unlink(missing_ok=True)
                return {**step, "ok": True, "action": "remove"}
            error = _verify_sync(vault, part)
            if error:
                return {**step, "ok": False, "error": error}
            path.parent.mkdir(parents=True, exist_ok=True)
            core.atomic_write(path, json.dumps(
                {"origin": part["origin"], "push": part["push"], "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")},
                ensure_ascii=False, indent=1).encode("utf-8"))
        return {**step, "ok": True, "action": "record", "origin": part["origin"], "push": part["push"]}
    except OSError as e:
        return {**step, "ok": False, "error": str(e)}


def _not_registered(p: dict, step: dict) -> dict:
    """Tell the user how to enable the daily review later. The baseline is already recorded, so another
    install no longer counts as the first. A default the user did not ask for cannot fail the install."""
    default = p["schedule"].get("default")
    p["schedule"] = {"skipped": step["error"]}
    return {"step": step["step"], "ok": True, "skipped": step["error"]} if default else step


def _apply_extras(vault: Vault, p: dict, stamp: str) -> list[dict]:
    """고른 기능을 적용한다 — fork 설정, 정기 실행(명령 파일 → 작업), 동기화 데몬."""
    out, uninstall = [], p["uninstall"]
    fork = p.get("fork") or {}
    if any(e["action"] in CHANGES for e in fork.get("entries", {}).values()):
        try:
            out.append(_write_fork(vault, fork, uninstall, stamp))
        except (OSError, ValueError, SetupError) as e:
            out.append({"step": "fork CLI", "ok": False, "error": f"{type(e).__name__}: {e}"})
    manager = services.backend(vault) if "schedule" in p or "sync" in p else None
    for kind, key in (("growth", "schedule"), ("sync", "sync")):
        part = p.get(key)
        if not part or part.get("skipped"):
            continue
        if kind == "growth":
            writes = [(part["command_file"], part["command"]["argv"])
                      for c in [part.get("command", {})] if c.get("action") == "add"]
            writes += [(c["file"], c["argv"]) for c in [part.get("claude_command", {})] if c.get("action") == "add"]
            written = [_write_command(vault, *w) for w in writes]
            if failed := next((w for w in written if not w["ok"]), None):
                out += [_not_registered(p, w) if w is failed else w for w in written]
                continue
            out += written
        targets = (part.get("targets") or {}).get("action") if kind == "sync" else None
        if targets == "keep" and (error := _verify_sync(vault, part)):
            out.append({"step": "remote sync targets", "ok": False, "error": error})
            continue
        if targets == "record":
            written = _write_targets(vault, part, False)
            out.append(written)
            if not written["ok"]:
                continue            # 기록이 등록의 전제다 — 적지 못했으면 데몬을 두지 않는다
        if part.get("task", {}).get("action") not in CHANGES:
            if targets == "remove":
                out.append(_write_targets(vault, part, True))      # 걷을 작업은 없고 기록만 남았다
            continue
        job = None if uninstall else (services.job(vault, kind, command_files=[Path(f) for f in part["command_files"]],
                                                   at=part["at"]) if kind == "growth" else services.job(vault, kind))
        try:
            result = services.apply(vault, manager, kind, job, part["task"], uninstall, stamp)
            if kind == "sync" and uninstall and result["ok"] and os.name == "nt":
                result["stopped"] = _stop_daemon(vault)
        except (OSError, ValueError, subprocess.SubprocessError, update_state.UpdateError) as e:
            result = {"step": f"{kind} ({manager.name})", "ok": False, "error": f"{type(e).__name__}: {e}"}
        if kind == "growth" and not uninstall and not result["ok"]:
            result = _not_registered(p, result)
        out.append(result)
        if targets == "remove" and result.get("ok"):
            out.append(_write_targets(vault, part, True))          # 데몬을 걷은 뒤에야 기록을 지운다
    return out


def _hook_config(path: Path) -> dict:
    """A JSON merge would silently discard duplicate keys, including permission settings."""
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise SetupError(f"Duplicate keys in {path}. Resolve them before adding hooks.")
        return data
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SetupError(f"Review {path}. Only regular hook files can be updated.")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise SetupError(f"Expected a JSON object in {path}.")
    return data


def _check_hook_config(adapter, data: dict, file: Path) -> None:
    if setting := adapter.hooks_off(data):
        raise SetupError(f"Hooks are disabled by {setting} in {file}. Review that setting first.")
    if adapter.name == "kiro":
        entries = data.get("hooks", [])
        if (data.get("version", "v1") != "v1" or not isinstance(entries, list)
                or any(not isinstance(e, dict) for e in entries)):
            raise SetupError(f"Check the Kiro v1 hooks list in {file}.")
        return
    flat = adapter.name == "antigravity"
    table = data.get(base.MCP_NAME if flat else "hooks", {})
    if not isinstance(table, dict):
        raise SetupError(f"Check the hook format in {file}.")
    if flat and (table.get("enabled") is False or table.get("disabled") is True):
        raise SetupError(f"The osk-system hook group is disabled in {file}. Review it first.")
    for name in adapter.events.values():
        groups = table.get(name, [])
        if not isinstance(groups, list) or any(not isinstance(g, dict) for g in groups):
            raise SetupError(f"Check the {name} hook format in {file}.")
        if not flat and any(not isinstance(g.get("hooks"), list)
                            or any(not isinstance(e, dict) for e in g["hooks"]) for g in groups):
            raise SetupError(f"Check the {name} hook format in {file}.")


def _missing_hooks(vault: Vault, adapter, path: Path) -> dict:
    """Append only. Other files count toward coverage but are never rewritten."""
    data = _hook_config(path)
    loaded = {path: data}
    for file in adapter.hook_files():
        if file != path:
            loaded[file] = base.read_config(file) or {}
        _check_hook_config(adapter, loaded[file], file)
    servers, hooks, errors = adapter.registrations(loaded=loaded)
    if errors:
        raise SetupError("Could not check all registrations. " + " ".join(errors))
    named = [s for s in servers if s["name"] == base.MCP_NAME or base.mentions(s["tokens"], _server(vault))]
    args = []
    for server in named:
        tokens = server["tokens"]
        if server.get("disabled") or not base.mentions(tokens, _server(vault)) or len(named) > 1:
            raise SetupError(f"Review the disabled or conflicting OSK MCP registration in {server['file']}.")
        args = tokens[len(base.before(tokens, _server(vault))) + 1:]
        if "--tools-only" in args:
            raise SetupError(f"{server['file']} explicitly selects --tools-only. Review that choice before "
                             "enabling automatic capture.")
        if args and args != ["--harness", adapter.name]:
            raise SetupError(f"Check the MCP registration in {server['file']}. After mcp_server.py, pass "
                             f"--harness and {adapter.name} as two separate arguments.")
    events, additions = {}, {}
    for event, name in adapter.events.items():
        script = _script(vault, event)
        covered = set()
        for h in hooks:
            tokens = h["tokens"]
            if not (base.refers(tokens, script.name) or script.name in tokens):
                continue
            if not base.mentions(tokens, script):
                raise SetupError(f"A different vault may already capture conversations in {h['file']}. "
                                 "Check which vault should receive them.")
            if h.get("disabled"):
                raise SetupError(f"The {name} hook is disabled in {h['file']}. Review it first.")
            causes = adapter.fires_on(event, h["matcher"])
            if h["event"] != name or not causes or covered.intersection(causes):
                raise SetupError(f"Review conflicting {name} hooks in {h['file']}.")
            covered.update(causes)
        if covered and "startup" in adapter.sources.get(event, ()) and "startup" not in covered:
            raise SetupError(f"Review the {name} matcher. It excludes startup, so a new conversation "
                             "cannot run the activation check.")
        events[name] = "keep" if covered else "add"
        if not covered:
            additions[name] = [adapter.hook_group(event, _command(vault, adapter, event))]
    out = {"file": str(path), "events": events, "changed": bool(additions), "review": list(additions)}
    if not args:
        out["notes"] = [f"Check the MCP registration separately with setup.py doctor --harness {adapter.name}."]
    if adapter.name == "codex" and events["SessionStart"] == "keep":
        _, ours = activation.wiring(vault, adapter, servers, hooks)
        missing, _ = adapter.hook_coverage("start", ours)
        if missing:
            out.setdefault("notes", []).append(
                f"SessionStart skips {'|'.join(missing)}. Existing matchers are unchanged. "
                "Review setup.py --harness codex before verification.")
    if loader := adapter.hook_loader(engine_dir(vault)):
        out["loader"] = _loader(loader, True, False)
    if additions:
        recent = activation.recent_external_hooks(vault, adapter.name, time.time() - 86400)
        external = [name for event, name in adapter.events.items() if event in recent and name in additions]
        if external:
            raise SetupError(f"{', '.join(external)} ran in the past 24 hours without a known app-wide "
                             "registration. Check project hooks and plugins to avoid duplicate capture.")
        # Render only the new entries. Round-tripping the existing groups could reorder Kiro
        # hooks or drop unrelated arrays under other Antigravity sections.
        for key, extra in adapter.hook_content({}, additions).items():
            if isinstance(extra, dict):
                table = data.setdefault(key, {})
                for name, groups in extra.items():
                    table.setdefault(name, []).extend(groups)
            elif isinstance(extra, list):
                data.setdefault(key, []).extend(extra)
            else:
                data.setdefault(key, extra)
        out["content"] = data
    return out


def _hooks_only(vault: Vault, adapter, apply: bool) -> tuple[dict, int]:
    result = {"root": str(vault.root), "hooks_only": True, "applied": False, "changes": False,
              "hosts": [], "backups": []}
    try:
        path = adapter.hook_files()[0]
        hooks = _missing_hooks(vault, adapter, path)
        items = [{"harness": adapter.name, "title": adapter.title, "mcp": {"action": "unchanged"}, "hooks": hooks}]
        result.update(ok=True, hosts=_shown(items), changes=hooks["changed"],
                      human=_human(vault, items, None, False, {}))
        if not apply or not hooks["changed"]:
            return result, 0
        before = path.read_bytes() if path.is_file() else None
        fresh = _missing_hooks(vault, adapter, path)
        if fresh["events"] != hooks["events"] or (path.read_bytes() if path.is_file() else None) != before:
            raise SetupError("The hook configuration changed. Review it and try again.")
        content = (json.dumps(fresh["content"], ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if before is None:
            core.atomic_create(path, content)
        else:
            backup = _backup(path, datetime.now(core.KST).strftime("%Y%m%d-%H%M%S-%f"))
            if not backup:
                raise SetupError("The hook file disappeared before backup. Review the settings and try again.")
            result["backups"].append(backup)
            core.atomic_write(path, content, expect_hash=core.sha256_bytes(before))
        if "loader" in fresh:
            _write_loader(vault, adapter, fresh["loader"]["action"])
    except (OSError, ValueError, SetupError) as e:
        return {**result, "ok": False, "errors": [str(e)],
                "human": [f"Check the settings with setup.py doctor --harness {adapter.name}."]}, 1
    check = _activation_step(vault, adapter.name)
    result.update(applied=True, ok=check["ok"], steps=[check],
                  note=f"{adapter.title} hooks added. Verify activation in a new conversation.")
    return result, 0 if result["ok"] else 1


def run(vault: Vault, *, apply: bool = False, uninstall: bool = False, only: list[str] | None = None,
        fork: bool | None = None, schedule: str | None = None, no_schedule: bool = False, at: str = AT,
        sync: bool = False, hooks_only: bool = False, sync_targets: str | None = None,
        edition: str | None = None, reviews: dict | None = None) -> tuple[dict, int]:
    """(보고, 종료코드). 계획은 0, 해제 확인 요청은 2, 적용 실패는 1."""
    if no_schedule and (uninstall or hooks_only or schedule is not None):
        return {"ok": False, "applied": False, "errors": ["--no-schedule is for regular installation only."]}, 1
    if sync_targets is not None and (not sync or uninstall or not apply):
        return {"ok": False, "applied": False, "errors": ["Use --sync-targets only with --sync --apply."]}, 1
    if edition is not None and (edition not in EDITIONS or uninstall or hooks_only):
        return {"ok": False, "applied": False, "errors": ["--edition is for regular setup only."]}, 1
    if hooks_only:
        if not only or len(only) != 1 or uninstall or fork is not None or schedule is not None or reviews or sync or at != AT:
            return {"ok": False, "applied": False,
                    "errors": ["Use --hooks-only with exactly one --harness HOST and optionally --apply."]}, 1
        return _hooks_only(vault, adapters.get(app_selection.host(only[0])), apply)
    p = plan(vault, only, uninstall, fork=fork, schedule=schedule, no_schedule=no_schedule,
             at=at, sync=sync, edition=edition, reviews=reviews)
    if not apply:
        return report(p), 0
    if not p["ok"]:
        return {**report(p), "applied": False}, 1
    if sync and not uninstall:
        part = p["sync"]
        new_remote = part["origin"] and part["targets"]["action"] == "record"
        if (new_remote or sync_targets is not None) and sync_targets != part["targets_id"]:
            return {**report(p), "ok": False, "applied": False,
                    "errors": ["Sync destinations need your approval. Review sync.origin and every entry in "
                               "sync.push. After verifying they are private, use --sync-targets with the "
                               "exact sync.targets_id from the reviewed plan."]}, 1
    if not p["changes"]:
        return {**report(p), "applied": False, "note": _unchanged(p)}, 0
    if uninstall and not _uninstall_confirmed(vault, p["review_id"]):
        return {**report(p), "ok": False, "approval_required": True, "instruction": INSTRUCTION}, 2
    result = _apply(vault, p)
    return result, 0 if result["ok"] else 1


def _uninstall_confirmed(vault: Vault, review_id: str) -> bool:
    ticket = core.local_lock_path(TICKET, vault.root)
    try:
        pending = json.loads(ticket.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pending = {}
    if (not isinstance(pending, dict) or pending.get("review_id") != review_id
            or not isinstance(pending.get("at"), (int, float))
            or not 0 <= time.time() - pending["at"] < CONFIRM_WITHIN):
        core.atomic_write(ticket, json.dumps({"review_id": review_id, "at": time.time()}).encode())
        return False
    ticket.unlink(missing_ok=True)   # 한 번만 — 실패한 적용도 새 확인을 요구한다
    return True


def _unchanged(p: dict) -> str:
    if p["uninstall"] or not p["hosts"]:
        return "No settings to change automatically"
    return "No settings to change automatically. Verify activation after the first response in a new conversation"


def text(rep: dict) -> str:
    """단말에 보이는 요약."""
    lines = []
    b = rep.get("baseline")
    if b:
        lines.append({"recorded": f"Baseline: already recorded ({b.get('current')})",
                      "record": f"Baseline: record {b.get('version')} — managed files: {b.get('files')} · "
                                f"governance region protection: {b.get('governance')}",
                      "error": f"Baseline: could not create the plan — {b.get('error')}"}[b["state"]])
    for h in rep.get("hosts", []):
        mcp, hooks = h["mcp"], h["hooks"]
        action = "manual edit required" if mcp.get("manual_edit") else mcp.get("action")
        lines.append(f"{h['title']}: MCP {action}"
                     + (f" {mcp['file']}" if adapters.get(h["harness"]).mcp_direct and mcp.get("file") else "")
                     + (f" ({mcp['error']})" if mcp.get("error") else ""))
        if hooks.get("file"):
            lines.append(f"  Hooks in {hooks['file']}: " + ", ".join(f"{k} {v}" for k, v in hooks["events"].items())
                         + (f" ({hooks['error']})" if hooks.get("error") else ""))
        if hooks.get("loader"):
            lines.append(f"  Plugin {hooks['loader']['file']}: {hooks['loader']['action']}")
        lines += [f"  Note: {n}" for n in hooks.get("notes", [])]
    if "apps" in rep:
        lines.append("Apps on this device: " + (", ".join(rep["apps"]["after"]) or "none"))
    fork = rep.get("fork")
    if fork:
        lines.append(f"fork CLI {fork['file']}: " + (", ".join(
            f"{n} {e['action']}" + (f" ({e['path']})" if e.get("path") else "")
            for n, e in fork.get("entries", {}).items()) or "No targets"))
    for key, title in (("schedule", "Scheduled run"), ("sync", "Sync Daemon")):
        part = rep.get(key)
        if not part:
            continue
        task = part.get("task", {})
        lines.append(f"{title}: {task.get('action', '-')}" + (f" {task['id']}" if task.get("id") else "")
                     + (f" — {task['command']}" if task.get("command") else ""))
        if part.get("command"):
            lines.append(f"  Command file {part['command_file']}: {part['command']['action']} — "
                         + core.shell_join(part["command"]["argv"]))
        if part.get("claude_command"):
            spare = part["claude_command"]
            lines.append(f"  Fallback Claude worker when Codex runs out of quota ({spare['file']}): "
                         f"{spare['action']}"
                         + (" — " + core.shell_join(spare["argv"]) if spare.get("argv") else ""))
        if part.get("origin"):
            lines.append(f"  origin: {part['origin']} — push: {', '.join(part.get('push') or [])}")
        lines += [f"  Remove: {i}" for i in task.get("remove", [])]
    for part in (rep.get("fork"), rep.get("schedule"), rep.get("sync")):
        for n in (part or {}).get("notes", []) + (part or {}).get("task", {}).get("notes", []):
            lines.append(f"Note: {n}")
    for step in rep.get("steps", []):
        lines.append(f"{'Skipped' if step.get('skipped') else 'Completed' if step['ok'] else 'Failed'}: {step['step']}"
                     + (f" — {step.get('error') or step.get('output')}" if not step["ok"] else ""))
    lines += [f"Backup: {b}" for b in rep.get("backups", [])]
    lines.extend([rep["note"]] if rep.get("note") else [])
    lines += [f"Next step: {s}" for s in rep.get("human", [])]
    lines += [f"Error: {e}" for e in rep.get("errors", [])]
    return "\n".join(lines)


def _pick_hosts() -> list[str]:
    pool = [a.name for a in hosts()]
    if len(pool) < 2 and "codex" not in pool:
        return pool
    hint = " For Codex, you can specify codex-desktop or codex-cli." if "codex" in pool else ""
    selected = input(f"Choose the hosts to use first ({', '.join(pool)}).{hint} Separate multiple names with "
                     "commas or press Enter to register all hosts. ").strip().lower()
    only = [name.strip() for name in selected.split(",")] if selected else pool
    if not set(map(app_selection.host, only)) <= set(pool):
        sys.exit("Enter host names from the list above")
    return only


def _interactive(vault: Vault, uninstall: bool, only: list[str] | None, choices: dict) -> int:
    """마법사 — 고를 기능을 묻고, 계획을 보여 주고, 단말에서 확인받아 적용한다(선택 경로)."""
    if not sys.stdin.isatty():
        sys.exit("Aborted — --interactive requires an interactive terminal. Review the plan without --apply.")
    if not uninstall and not only:
        only = _pick_hosts()
    if not uninstall and choices["schedule"] is None:
        if not choices["no_schedule"]:
            pick = input("Daily review: Enter for default (new vault: Codex first, otherwise unchanged), "
                         "codex, claude, auto (Codex then Claude by quota), or off: ").strip().lower()
            if pick == "off":
                choices["no_schedule"] = True
            elif pick in (*worker_usage.PROVIDERS, "auto"):
                choices["schedule"] = pick
            elif pick:
                sys.exit("Choose a listed harness, off, or Enter for the default.")
        if not choices["sync"]:
            choices["sync"] = input("Register the Git sync daemon? origin must be a private repository [y/N] ").strip().lower() == "y"
    p = plan(vault, only, uninstall, **choices)
    daily = p.get("schedule", {})
    if p["ok"] and not uninstall:
        reviews = dict(choices["reviews"])
        for key in ("command", "claude_command"):
            command = daily.get(key, {})
            name = command.get("harness")
            if not name or name in reviews:
                continue
            print(f"{name} daily review — recommended {' '.join(RECOMMENDED[name])}. Enter keeps the shown values.")
            model = input(f"Model [{command['model']}]: ").strip() or command["model"]
            effort = input(f"Effort [{command['effort']}]: ").strip().lower() or command["effort"]
            if (model, effort) != (command["model"], command["effort"]):
                reviews[name] = (model, effort)
        if reviews != choices["reviews"]:
            choices["reviews"] = reviews
            choices["schedule"] = choices["schedule"] or daily["command"]["harness"]
            p = plan(vault, only, uninstall, **choices)
    print(text(report(p)))
    if not p["ok"] or not p["changes"]:
        print(_unchanged(p) if p["ok"] else "The plan contains errors and will not be applied.")
        if p["ok"] and not uninstall:
            print(app_status.text(doctor.apps(vault), display.preferences(vault).get("language") or "en"))
        return 0 if p["ok"] else 1
    if input("Apply this plan? [y/N] ").strip().lower() != "y":
        print("Aborted")
        return 1
    result = _apply(vault, p)
    print(text(result))
    if not uninstall:
        print(app_status.text(doctor.apps(vault), display.preferences(vault).get("language") or "en"))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    vault = Vault.open()
    ap = argparse.ArgumentParser(prog="setup", description="Connect osk to harnesses on this device",
                                  allow_abbrev=False)
    ap.add_argument("--apply", action="store_true",
                    help="Install immediately. Omit for a preview. Uninstall requires separate confirmation.")
    ap.add_argument("--hooks-only", action="store_true",
                    help="Add missing hooks for one --harness HOST. Use --apply to write them immediately.")
    ap.add_argument("--uninstall", action="store_true", help="Remove only the osk registrations for this vault")
    ap.add_argument("--harness", action="append", choices=app_selection.NAMES,
                    help="Select apps for this device (repeatable). Codex CLI and Desktop share one "
                         "registration. Use --harness codex to uninstall both.")
    ap.add_argument("--interactive", action="store_true",
                    help="Show the plan, ask for confirmation in the terminal, then apply it")
    fork_flags = ap.add_mutually_exclusive_group()
    fork_flags.add_argument("--fork", action="store_true", default=None,
                            help=("Re-enable background review. With --uninstall, remove only the fork "
                                  "configuration."))
    fork_flags.add_argument("--no-fork", dest="fork", action="store_false",
                            help="Disable background review and use in-session review instead.")
    daily = ap.add_mutually_exclusive_group()
    daily.add_argument("--schedule", nargs="?", const="", metavar="HARNESS",
                       help="Reuse a command, or select codex, claude or auto (Codex then Claude by quota).")
    for name in worker_usage.PROVIDERS:
        ap.add_argument(f"--{name}-review", nargs=2, metavar=("MODEL", "EFFORT"),
                        help=f"Select the model and effort for a new {name} daily command.")
    daily.add_argument("--no-schedule", action="store_true",
                       help="Skip the new vault's default daily review registration. Keep existing tasks.")
    ap.add_argument("--at", help=f"Scheduled run time (24-hour HH:MM, default: {AT})")
    ap.add_argument("--sync", action="store_true",
                    help="Register the Git sync daemon for local commits or approved private destinations.")
    ap.add_argument("--sync-targets", metavar="ID",
                    help="Approve the reviewed sync.targets_id for --sync --apply. Required for new remotes.")
    ap.add_argument("--language", choices=display.LANGUAGES,
                    help="Initial automatic display language. Keeps an existing choice.")
    ap.add_argument("--edition", choices=EDITIONS,
                    help="The developer edition records review feedback locally for new chats. "
                         "Omit to keep this device's choice (standard by default).")
    a = ap.parse_args(argv)
    if a.edition and a.interactive:
        ap.error("--edition is for regular setup only")
    if a.language and (a.uninstall or a.hooks_only or a.interactive):
        ap.error("--language is for regular setup only")
    if a.sync_targets is not None and (not a.sync or not a.apply or a.uninstall):
        ap.error("--sync-targets requires --sync --apply and cannot be used with --uninstall")
    if a.hooks_only and (a.interactive or a.at is not None):
        ap.error("--hooks-only cannot be combined with --interactive or --at")
    if a.uninstall and a.fork is False:
        ap.error("--uninstall and --no-fork cannot be used together")
    if a.schedule and a.schedule not in (*worker_usage.PROVIDERS, "auto"):
        ap.error("--schedule must be codex, claude or auto")
    if a.no_schedule and (a.uninstall or a.hooks_only):
        ap.error("--no-schedule is for regular installation only")
    reviews = {n: pair for n in worker_usage.PROVIDERS if (pair := getattr(a, n + "_review"))}
    choices = {"fork": a.fork, "schedule": a.schedule, "no_schedule": a.no_schedule, "reviews": reviews,
               "at": AT if a.at is None else a.at, "sync": a.sync}
    if a.interactive:
        if a.apply:
            ap.error("--interactive and --apply cannot be used together")
        return _interactive(vault, a.uninstall, a.harness, choices)
    out, code = run(vault, apply=a.apply, uninstall=a.uninstall, only=a.harness, hooks_only=a.hooks_only,
                    sync_targets=a.sync_targets, edition=a.edition, **choices)
    preferences = display.preferences(vault) if a.language or a.apply and not a.uninstall and not a.hooks_only else {}
    language = preferences.get("language")
    if a.language and out["ok"]:
        if a.apply:
            try:
                language = display.configure(vault, language=a.language, initial=True).get("language")
            except (ValueError, OSError) as exc:
                out["display_error"] = str(exc)
        else:
            out["display_language"] = language if "at" in preferences else language or a.language
    if a.apply and not a.uninstall and not a.hooks_only and (out.get("applied") or out["ok"]):
        status = doctor.apps(vault)
        out["app_status"] = {**status, "text": app_status.text(status, language or "en")}
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return code


if __name__ == "__main__":
    sys.exit(main())
