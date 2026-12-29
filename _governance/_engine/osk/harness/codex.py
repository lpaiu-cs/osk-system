"""Codex 어댑터."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import os
import re
import sys
from pathlib import Path

from .. import native_cli
from ..native_io import open_native, rollouts
from .base import EFFORT_CAP, MCP_NAME, Adapter, cap_effort, fold

APPS = ("codex-cli", "codex-desktop")
_MAC_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
_SEMVER = r"\d+\.\d+\.\d+(?:-[\w.]+)?"
# `codex exec`의 인자 가운데 `codex exec resume`(0.130 도움말)에 그대로 옮기는 것 — 값을 받는 것과 받지 않는 것.
_RESUME_VALUED = {"-c", "--config", "-m", "--model", "--enable", "--disable"}
_RESUME_FLAGS = {"--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"}
_SANDBOXES = {"read-only", "workspace-write", "danger-full-access"}


def review_cwd(argv: list[str], cwd: Path) -> Path:
    """Codex resolves -C/--cd against the launch directory before loading project config."""
    args = iter(argv[2:])
    for arg in args:
        if arg == "--":
            break
        if arg in ("-C", "--cd"):
            return (cwd / next(args, "")).resolve()
        if match := re.fullmatch(r"(?:-C=?|--cd=)(.+)", arg):
            return (cwd / match[1]).resolve()
    return cwd


def _codex_tail_index(argv: list[str]) -> int:
    end = len(argv)
    if argv[-1] == "-":
        end -= 2 if argv[1:3] == ["exec", "fork"] and len(argv) >= 5 else 1
    if "--" in argv[2:end]:
        end = argv.index("--", 2, end)
    return end


def _parse_toml_or_str(raw: str):
    import tomllib
    try:
        return tomllib.loads(f"v = {raw}")["v"]
    except ValueError:
        return raw.strip()


def _profile_effort_key(name: str) -> str:
    quoted = name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)
    return f"profiles.{quoted}.model_reasoning_effort"


def _profile_effort_target(setting: str) -> str | None:
    if not (setting.startswith("profiles.") and setting.endswith(".model_reasoning_effort")):
        return None
    import tomllib
    try:
        profs = tomllib.loads(f"{setting} = 1").get("profiles")
    except ValueError:
        return None
    if isinstance(profs, dict) and len(profs) == 1:
        name = next(iter(profs))
        if isinstance(profs[name], dict) and "model_reasoning_effort" in profs[name]:
            return name
    return None


def review_argv(argv: list[str], layers: Iterable[dict], names: tuple[str, ...]) -> list[str]:
    """Codex starts stdio servers with a filtered environment. Forward names, never job values."""
    import tomllib
    server = {}
    for layer in layers:
        server.update(layer.get("mcp_servers", {}).get(MCP_NAME, {}))
    prefix = f"mcp_servers.{MCP_NAME}"
    # The setup guide also supports an inline server table. Preserve its env_vars on resume.
    for flag, arg in zip(argv, argv[1:]):
        if flag in ("-c", "--config"):
            value = arg
        elif arg.startswith("--config="):
            value = arg.partition("=")[2]
        else:
            continue
        field, _, raw = value.partition("=")
        setting = field.strip()
        if setting == prefix + ".command":
            server["command"] = raw  # Codex also accepts unquoted program names.
        elif setting in ("mcp_servers", prefix, prefix + ".env_vars"):
            server.update(tomllib.loads(value)["mcp_servers"].get(MCP_NAME, {}))
    if not server.get("command"):
        return argv
    allowed = server.get("env_vars", [])
    if not isinstance(allowed, list) or not all(isinstance(v, str) for v in allowed):
        raise ValueError(f"{prefix}.env_vars must be a list of environment variable names")
    forward = list(dict.fromkeys([*allowed, *names]))
    # Keep the fork's positional pair (parent thread, stdin) together for resume_argv.
    end = _codex_tail_index(argv)
    return [*argv[:end], "-c", prefix + ".env_vars=" + json.dumps(forward), *argv[end:]]


def app_from_meta(meta: dict) -> str | None:
    if meta.get("source") == "vscode" and meta.get("originator") in ("Codex Desktop", "codex_work_desktop"):
        return "codex-desktop"
    if meta.get("source") == "cli" and meta.get("originator") == "codex_cli_rs":
        return "codex-cli"
    return None


def session_meta(path, *, complete: bool = True) -> dict:
    with open_native(path) as f:
        first = next((line for line in f if line.strip()), b"")
    return _meta(first, complete)


def _meta(first: bytes, complete: bool = True) -> dict:
    if complete and not first.endswith(b"\n"):
        return {}
    row = json.loads(first)
    meta = row.get("payload") if isinstance(row, dict) and row.get("type") == "session_meta" else None
    return meta if isinstance(meta, dict) else {}


def turn_aborted(path: str, sid: str, turn: str) -> bool:
    """포착보다 다음 입력이 빠른 경우만 확인한다. 전사 전체를 읽거나 압축을 풀지 않는다."""
    if not path or Path(path).suffix != ".jsonl":
        return False
    try:
        # 중단 뒤 재개한 턴의 첫 사용자 입력까지 도구 출력이 끼기도 한다.
        limit = 1 << 20
        with open(path, "rb") as stream:
            if _meta(stream.readline(limit)).get("id") != sid:
                return False
            offset = max(0, stream.seek(0, os.SEEK_END) - limit)
            stream.seek(offset)
            lines = stream.read(limit).split(b"\n")
        # 양 끝의 불완전한 행과 메시지 안에 인용된 사건은 근거로 쓰지 않는다.
        for line in reversed(lines[1 if offset else 0:-1]):
            if b'"turn_aborted"' not in line and b'"task_complete"' not in line:
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("type") != "event_msg":
                continue
            event = row.get("payload")
            if not isinstance(event, dict) or event.get("turn_id") != turn:
                continue
            if event.get("type") in ("turn_aborted", "task_complete"):
                return event["type"] == "turn_aborted"
    except (OSError, ValueError, RecursionError):
        return False
    return False


class Codex(Adapter):
    scripted_fields = {"originator": "codex_exec", "source": "exec"}
    name = "codex"
    title = "Codex"
    cli = "codex"
    # Desktop의 사이드 챗도 독립된 대화 ID로 SessionStart(source="fork")를 받는다.
    sources = {"start": (*Adapter.sources["start"], "fork")}
    matchers = {"start": "|".join(sources["start"])}
    fork = True
    turns_recover = True    # 옛 판독기는 입력 봉투 몇 가지를 읽지 못했다
    guide = "4b"
    reload = "Open a new conversation. If the hook still does not run, check its status in `/hooks`."
    status = {"start": "osk: loading scope memory", "input": "osk: checking review cadence",
              "stop": "osk: capturing the finished round"}
    trust = ("In Codex, open `/hooks` and review the osk entries for {events}. "
             "Trust them if the commands are correct.")
    login = "login"
    login_status = ("login", "status")
    # 훅은 세션의 셸로 돈다 — Windows에서는 PowerShell(`-NoProfile -Command`)이다
    # (2026-09-27 0.154.0·0.158.0-alpha.2에서 실측).
    hook_shell = "powershell"

    def home(self) -> Path:
        return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))

    def ambient_session(self):
        # Codex 안의 도구 셸은 자기 대화 ID를 환경에 둔다. 훅 프로세스에는 없다 —
        # 그때는 전사의 첫 행(`session_meta`)으로 안다.
        return os.environ.get("CODEX_THREAD_ID")

    def claims(self, sid, path):
        return bool(sid) and os.environ.get("CODEX_THREAD_ID") == sid

    def claims_row(self, row):
        return row.get("type") == "session_meta"

    def transcripts(self, sid):
        base, matches = self.home(), []
        for folder, prefix in ((base / "sessions", "*/*/*/"), (base / "archived_sessions", "")):
            for suffix in (f"*-{sid}.jsonl", f"*-{sid}_*.jsonl"):
                # A rollout untouched for 7 days is compressed in place (`.jsonl.zst`, #203).
                matches.extend(rollouts(folder, prefix + suffix))
        return matches

    def skip_hook(self, path, sid):
        meta = session_meta(path)
        return self.noninteractive(meta) if meta.get("id") == sid else meta.get("session_id") == sid

    def subagent(self, path, sid):
        meta = session_meta(path)
        if meta.get("id") != sid and meta.get("session_id") == sid:
            return "Codex subagent hook names its root conversation; no state changed"
        return None

    def parse_version(self, text):
        m = re.fullmatch(r"codex-cli (" + _SEMVER + r")\s*", text or "")
        return m[1] if m else None

    def turn_aborted(self, path, sid, turn):
        return turn_aborted(path, sid, turn)

    def transcript_version(self, path):
        # `session_meta`는 대화를 만든 판이다 — 앱을 갱신한 뒤 이어 쓴 옛 대화는 옛 판으로 보인다.
        try:
            version = session_meta(path, complete=False).get("cli_version")
        except ValueError:
            return None
        return version if isinstance(version, str) and re.fullmatch(_SEMVER, version) else None

    def mcp_argv(self, python, server):
        return ["codex", "mcp", "add", MCP_NAME, "--", str(python), str(server), "--harness", self.name]

    def mcp_remove_argv(self):
        return ["codex", "mcp", "remove", MCP_NAME]

    def mcp_files(self):
        return [self.home() / "config.toml"]

    def mcp_servers(self, data):
        return data.get("mcp_servers") or {}

    def hooks_off(self, data):
        # config.toml에서 훅을 끄면 hooks.json에 따로 둔 등록도 모두 꺼진다.
        features = data.get("features")
        return "features.hooks=false" if isinstance(features, dict) and features.get("hooks") is False else ""

    def hook_files(self):
        # 훅은 `hooks.json`에도, `config.toml`의 `[hooks]` 표에도 둘 수 있다.
        return [self.home() / "hooks.json", self.home() / "config.toml"]

    def resume_argv(self, argv, session):
        # `codex exec`와 영속 포크(`codex exec fork`, `--ephemeral` 없음)를 잇는다.
        # 세션을 남기지 않는 `--ephemeral`은 이을 세션이 없고, 포크는 자식 스레드 ID가 부모와 다를 때만 잇는다.
        # resume에는 `--sandbox`가 없어 같은 뜻의 설정(`sandbox_mode`)으로 옮긴다. 정기 실행의 Codex 명령은
        # 사용자가 적으므로, 옮기는 법을 모르는 인자가 하나라도 있으면 잇지 않는다.
        if argv[1:2] != ["exec"] or not isinstance(session, str) or not session:
            return None
        is_fork = argv[2:3] == ["fork"]
        if is_fork:
            if "--ephemeral" in argv or len(argv) < 5 or argv[-1] != "-":
                return None
            parent = argv[-2]
            if not parent or parent.startswith("-") or session == parent:
                return None
            rest = argv[3:-2]
        else:
            rest = argv[2:-1] if argv[-1:] == ["-"] else argv[2:]
        out, sandbox, i = [argv[0], "exec", "resume"], [], 0
        while i < len(rest):
            arg, value = rest[i], rest[i + 1] if i + 1 < len(rest) else None
            if arg in _RESUME_FLAGS:
                out.append(arg)
            elif arg in _RESUME_VALUED and value is not None:
                out += [arg, value]
            elif arg in ("-s", "--sandbox") and value in _SANDBOXES:
                sandbox = ["-c", f'sandbox_mode="{value}"']
            else:
                return None
            i += 1 if arg in _RESUME_FLAGS else 2
        # `--sandbox`는 `-c sandbox_mode`보다 앞서지만 옮기면 둘 다 `-c`라 뒤의 것이 이긴다 — 둘이 함께면 잇지
        # 않는다(#420 리뷰: 첫 실행은 읽기 전용, 다시 묻는 턴은 전체 권한이 될 수 있었다).
        if sandbox and any(a in ("-c", "--config") and v.lstrip().startswith("sandbox_mode") for a, v in zip(out, out[1:])):
            return None
        return [*out, *sandbox, session, "-"]

    def cap_effort_command(self, argv: list[str], env: Mapping[str, str], cwd: Path,
                           layers: Iterable[dict] = ()) -> tuple[list[str], dict[str, str]]:
        if argv[1:2] != ["exec"]:
            return argv, {}
        end = _codex_tail_index(argv)
        cli_profile = cli_flag_effort = cli_top_effort = None
        cli_prof_efforts: dict[str, tuple[int, str, str]] = {}
        i = 3 if argv[2:3] in (["fork"], ["resume"]) else 2
        while i < end:
            arg = argv[i]
            if not isinstance(arg, str):
                i += 1
                continue
            if arg in ("-p", "--profile") and i + 1 < end and isinstance(argv[i + 1], str):
                cli_profile, i = argv[i + 1], i + 2
                continue
            if arg.startswith("--profile="):
                cli_profile, i = arg.partition("=")[2], i + 1
                continue
            if arg == "--effort" and i + 1 < end and isinstance(argv[i + 1], str):
                cli_flag_effort, i = (i, "pair", argv[i + 1]), i + 2
                continue
            if arg.startswith("--effort="):
                cli_flag_effort, i = (i, "eq", arg.partition("=")[2]), i + 1
                continue
            if arg in ("-c", "--config") and i + 1 < end and isinstance(argv[i + 1], str):
                cfg, i = (i, "pair", argv[i + 1]), i + 2
            elif arg.startswith("--config="):
                cfg, i = (i, "eq", arg.partition("=")[2]), i + 1
            else:
                i += 1
                continue
            field, sep, raw = cfg[2].partition("=")
            if not sep:
                continue
            setting, val = field.strip(), _parse_toml_or_str(raw)
            if not isinstance(val, str):
                continue
            if setting == "profile":
                cli_profile = val
            elif setting == "model_reasoning_effort":
                cli_top_effort = (cfg[0], cfg[1], val)
            elif target := _profile_effort_target(setting):
                cli_prof_efforts[target] = (cfg[0], cfg[1], val)
        layer_profile = layer_top_effort = None
        layer_prof_efforts: dict[str, str] = {}
        if "--ignore-user-config" not in argv[2:end]:
            for layer in layers:
                if not isinstance(layer, dict):
                    continue
                if isinstance(layer.get("profile"), str):
                    layer_profile = layer["profile"]
                if isinstance(layer.get("model_reasoning_effort"), str):
                    layer_top_effort = layer["model_reasoning_effort"]
                profs = layer.get("profiles")
                if isinstance(profs, dict):
                    for name, body in profs.items():
                        if (isinstance(name, str) and isinstance(body, dict)
                                and isinstance(body.get("model_reasoning_effort"), str)):
                            layer_prof_efforts[name] = body["model_reasoning_effort"]
        out = list(argv)
        if cli_flag_effort is not None:
            idx, form, val = cli_flag_effort
            if cap_effort(val) != val:
                if form == "pair":
                    out[idx + 1] = EFFORT_CAP
                else:
                    out[idx] = f"--effort={EFFORT_CAP}"
            return out, {}
        active_profile = cli_profile if cli_profile is not None else layer_profile
        if active_profile is not None:
            if active_profile in cli_prof_efforts:
                idx, form, val = cli_prof_efforts[active_profile]
                if cap_effort(val) != val:
                    key = _profile_effort_key(active_profile)
                    if form == "pair":
                        out[idx + 1] = f'{key}="{EFFORT_CAP}"'
                    else:
                        out[idx] = f'--config={key}="{EFFORT_CAP}"'
                return out, {}
            if active_profile in layer_prof_efforts:
                val = layer_prof_efforts[active_profile]
                if cap_effort(val) != val:
                    key = _profile_effort_key(active_profile)
                    out = [*out[:end], "-c", f'{key}="{EFFORT_CAP}"', *out[end:]]
                return out, {}
        if cli_top_effort is not None:
            idx, form, val = cli_top_effort
            if cap_effort(val) != val:
                if form == "pair":
                    out[idx + 1] = f'model_reasoning_effort="{EFFORT_CAP}"'
                else:
                    out[idx] = f'--config=model_reasoning_effort="{EFFORT_CAP}"'
            return out, {}
        if layer_top_effort is not None and cap_effort(layer_top_effort) != layer_top_effort:
            out = [*out[:end], "-c", f'model_reasoning_effort="{EFFORT_CAP}"', *out[end:]]
        return out, {}

    def bundled_review_cli(self, apps):
        if (sys.platform == "darwin" and "codex-desktop" in apps and "codex-cli" not in apps
                and _MAC_CODEX.is_file() and os.access(_MAC_CODEX, os.X_OK)):
            return _MAC_CODEX
        return None

    def cli_candidates(self):
        # Windows 데스크톱 앱이 둔 CLI — 옛 `bin/<해시>/`와 Store(MSIX) `WindowsApps/OpenAI.Codex_*/app/resources/`.
        if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
            return []
        local = Path(os.environ["LOCALAPPDATA"])
        legacy = list((local / "OpenAI" / "Codex" / "bin").glob("*/codex.exe"))
        return legacy + native_cli.msix_codex_candidates(local)

    def attach_trust(self, configs, hooks):
        """등록을 읽은 바로 그 config.toml을 쓴다. 현재 정의와의 대조는 doctor의 hooks/list가 맡는다."""
        config = configs.get(self.home() / "config.toml")
        section = config.get("hooks") if config is not None else None
        states = section.get("state") if isinstance(section, dict) else None
        hashes = {fold(k): v.get("trusted_hash") for k, v in states.items()
                  if isinstance(v, dict)} if isinstance(states, dict) else {}
        for hook in hooks:
            snake = re.sub(r"(?<!^)(?=[A-Z])", "_", hook["event"]).lower()
            key = fold(f"{hook['file']}:{snake}:{hook['group']}:{hook['index']}")
            hook["trust_key"] = key
            if config is not None:
                hook["trusted_hash"] = hashes.get(key)


ADAPTER = Codex()
