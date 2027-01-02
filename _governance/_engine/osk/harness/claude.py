"""Claude Code 어댑터."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .base import EFFORT_CAP, MCP_NAME, Adapter

_SEMVER = r"\d+\.\d+\.\d+(?:-[\w.]+)?"
# 사람이 없는 실행의 `--settings`. `maxEffortLevel`(2.1.267부터)은 환경 변수·`--effort`·설정 파일에서 온
# 추론 강도 가운데 상한을 넘는 것만 낮춘다. `--effort`는 설정의 `env`에 지므로 상한이 되지 못한다(2.1.332 실측).
# Ultracode is an independent workflow toggle. The effort cap alone does not turn it off.
WORKER_SETTINGS = {"forceLoginMethod": "claudeai", "maxEffortLevel": EFFORT_CAP, "ultracode": False}
_SETTINGS_ARG = json.dumps(WORKER_SETTINGS, separators=(",", ":"))
_OLD_SETUP_SETTINGS = ('{"forceLoginMethod":"claudeai"}', '{"forceLoginMethod":"claudeai","maxEffortLevel":"xhigh"}')
# 어떤 경우에도 이을 수 없는 인자(`resume_argv`)
_NEVER_RESUMABLE = {"--no-session-persistence", "-r", "--continue", "-c", "--session-id"}
# 사용자가 답변이나 도구 실행을 중단하면 Claude Code가 그 턴에 남기는 글
_INTERRUPTED = {"[Request interrupted by user]", "[Request interrupted by user for tool use]"}


def review_argv(argv: list[str]) -> list[str]:
    """Apply current review settings to older setup commands without rewriting user files."""
    return [_SETTINGS_ARG if flag == "--settings" and arg in _OLD_SETUP_SETTINGS else arg
            for flag, arg in zip(["", *argv], argv)]


def private_argv(argv: list[str], *, tools: bool) -> list[str]:
    """Keep the private review out of transcript capture. Ordinary selection needs no MCP server."""
    if Path(argv[0]).stem.lower() != "claude":
        return argv
    args = list(argv)
    if "--no-session-persistence" not in args:
        args.append("--no-session-persistence")
    if not tools and "--mcp-config" in args:
        args[args.index("--mcp-config") + 1] = '{"mcpServers":{}}'
    return args


def _tail(path, limit: int) -> list[bytes]:
    """파일의 마지막 `limit` 바이트에 온전히 든 행. 전사는 수십 MB가 되므로 끝부분만 읽는다."""
    with Path(path).open("rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - limit))
        lines = f.read().split(b"\n")
    return lines[1:] if size > limit else lines


class Claude(Adapter):
    scripted_fields = {"entrypoint": "sdk-cli"}
    hook_env = {"entrypoint": "CLAUDE_CODE_ENTRYPOINT"}
    name = "claude"
    title = "Claude Code"
    cli = "claude"
    # 2026-12-06 2.1.335에서 확인: 훅 stdin(SessionStart·UserPromptSubmit·Stop)의 osk가 읽는 키와
    # `hookSpecificOutput` 주입, 전사 판독(2.1.334·2.1.335 대화), 실제 fork 1회의 PreToolUse 거부
    # (bypassPermissions에서 Bash·Write·Read 거부, osk MCP 통과).
    fork = True
    guide = "3b"
    reload = "Claude Code loads hooks at session start — open a new session and check `/hooks`"
    login = "auth login"
    login_status = ("auth", "status")
    # 셸 형식 훅은 Git Bash로 돈다(2026-09-27 2.1.251에서 실측). Git Bash가 없으면 PowerShell이라,
    # 인용 없이 두는 글자는 PowerShell도 맨 낱말로 읽는 것만이다(`base._BARE`).
    hook_shell = "bash"

    def home(self) -> Path:
        return Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))

    def normalize(self, env):
        # 답변 도중 보낸 메시지는 진행 중인 턴의 prompt_id로 온다(2026-12-24 2.1.332·2.1.355에서 실측).
        return {**env, "turn_id": env["prompt_id"]} if "prompt_id" in env else env

    def claims(self, sid, path):
        # 새 대화의 전사는 SessionStart 뒤에야 생길 수 있다 — 파일이 아니라 자리로 안다.
        if not (path and sid and Path(path).stem == sid):
            return False
        return Path(path).resolve().is_relative_to((self.home() / "projects").resolve())

    def claims_row(self, row):
        return bool(row.get("sessionId"))

    def turn_key(self, round_id):
        # `<첫 사용자 행>:<끝 응답>` — 앞부분은 턴이 열려 있을 때부터 정해져 있다.
        return round_id.split(":", 1)[0]

    def transcripts(self, sid):
        return list((self.home() / "projects").glob(f"*/{sid}.jsonl"))

    def parse_version(self, text):
        m = re.search(r"(?<![\w.])(" + _SEMVER + r")\s*\(Claude Code\)", text or "")
        return m[1] if m else None

    def turn_aborted(self, path, sid, turn):
        # 중단 표지는 그 턴의 promptId로, 다음 입력의 훅보다 먼저 쓰인다(2026-12-24 2.1.355에서 실측).
        try:
            lines = _tail(path, 1 << 20)
        except OSError:
            return False
        for line in reversed(lines):
            if b"[Request interrupted" not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (isinstance(row, dict) and row.get("type") == "user" and row.get("sessionId") == sid
                    and row.get("promptId") == turn and not row.get("isSidechain") and not row.get("agentId")):
                content = (row.get("message") or {}).get("content")
                if isinstance(content, list) and any(
                        isinstance(b, dict) and b.get("type") == "text" and b.get("text") in _INTERRUPTED for b in content):
                    return True
        return False

    def transcript_version(self, path):
        # 행마다 그 행을 쓴 판을 싣는다 — 이어 쓴 대화는 마지막 행이 지금의 판이다.
        for line in reversed(_tail(path, 1 << 16)):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            version = row.get("version") if isinstance(row, dict) else None
            if isinstance(version, str) and re.fullmatch(_SEMVER, version):
                return version
        return None

    def mcp_argv(self, python, server):
        return ["claude", "mcp", "add", "--scope", "user", MCP_NAME, "--", str(python), str(server),
                "--harness", self.name]

    def mcp_remove_argv(self):
        return ["claude", "mcp", "remove", "--scope", "user", MCP_NAME]

    def mcp_files(self):
        # `claude mcp add --scope user`가 쓰는 자리. 설정 폴더를 옮기면 그 안에도 둔다.
        files = [Path.home() / ".claude.json"]
        if os.environ.get("CLAUDE_CONFIG_DIR"):
            files.insert(0, self.home() / ".claude.json")
        return files

    def mcp_servers(self, data):
        return data.get("mcpServers") or {}

    def hooks_off(self, data):
        return "disableAllHooks" if data.get("disableAllHooks") is True else ""

    def hook_files(self):
        return [self.home() / "settings.json"]

    def cli_candidates(self):
        # Windows 데스크톱 앱은 판마다 CLI를 `Claude/claude-code/<판>/`이나 그 아래 `<빌드 해시>/`에
        # 둔다(`native_cli.resolve`가 따라가는 두 배치). 스토어(MSIX) 설치는 그 폴더가 패키지의
        # LocalCache 아래로 옮겨지고, 앱 3.16부터는 `Claude-Data/claude_<패키지>/`로 다시 옮겨진다.
        if os.name != "nt":
            return []
        roots = []
        if os.environ.get("APPDATA"):
            roots.append(Path(os.environ["APPDATA"]) / "Claude" / "claude-code")
        if os.environ.get("LOCALAPPDATA"):
            local = Path(os.environ["LOCALAPPDATA"])
            roots += [*local.glob("Packages/Claude_*/LocalCache/Roaming/Claude/claude-code"),
                      *local.glob("Claude-Data/claude_*/claude-code")]
        build = "[0-9a-f]" * 12
        return [p for root in roots
                for p in [*root.glob("*/claude.exe"), *root.glob(f"*/{build}/claude.exe")]]

    def growth_argv(self, cli, python, server, root, effort=None):
        # 사람이 없는 실행이다. 내장 도구는 모두 끈다(`--tools ""`) — 설정의 허용 규칙이 있어도
        # 파일·셸 도구로 MCP의 보호를 비껴가지 못한다. 남는 이 vault의 MCP 도구는 묻지 않고
        # 허용하고, 그 밖은 묻지 않고 거절한다(dontAsk). 로그인은 claude.ai 구독만 쓴다 —
        # 실행기가 이 선언을 보고 fork와 같은 자격을 적용한다(`subscription_only`).
        # ponytail: 설정 JSON이 argv에 실려, 배치 파일 CLI(npm `claude.cmd`) 뒤에서는 vault 경로의 `&`를
        # cmd가 가른다 — `worker_process.check_command`가 거절한다. 그런 설치를 살려야 하면 `--mcp-config`에 파일을 준다.
        config = json.dumps({"mcpServers": {MCP_NAME: {"command": python, "args": [server],
                                                       "env": {"OSK_VAULT_ROOT": root}}}})
        # `--effort` loses to CLAUDE_CODE_EFFORT_LEVEL from the shell or user settings. This env wins over both
        # (measured on 2.1.332).
        settings = (json.dumps({**WORKER_SETTINGS, "env": {"CLAUDE_CODE_EFFORT_LEVEL": effort}}, separators=(",", ":"))
                    if effort else _SETTINGS_ARG)
        return [cli, "-p", "--output-format", "stream-json", "--verbose",
                "--settings", settings, "--tools", "",
                "--strict-mcp-config", "--mcp-config", config,
                "--allowedTools", f"mcp__{MCP_NAME}", "--permission-mode", "dontAsk"]

    def resume_argv(self, argv, session):
        # 인쇄 모드(`-p`)만 잇는다. 세션을 남기지 않거나(`--no-session-persistence`)
        # 포크 없이 이미 다른 세션을 잇는 명령은 이을 수 없다.
        # 영속 포크(`--resume <parent> --fork-session`, `--no-session-persistence` 없음)는
        # 자식 세션 ID가 부모와 다를 때만 부모 `--resume`/`--fork-session`을 벗기고 자식 세션을 잇는다.
        if not {"-p", "--print"} & set(argv) or not isinstance(session, str) or not session:
            return None
        if _NEVER_RESUMABLE & set(argv):
            return None
        if "--fork-session" in argv:
            out, parent, i = [], None, 0
            while i < len(argv):
                if argv[i] == "--fork-session":
                    i += 1
                    continue
                if argv[i] == "--resume":
                    if i + 1 >= len(argv) or parent is not None:
                        return None
                    parent = argv[i + 1]
                    i += 2
                    continue
                out.append(argv[i])
                i += 1
            if not parent or session == parent:
                return None
            return [*out, "--resume", session]
        if "--resume" in argv:
            return None
        return [*argv, "--resume", session]

    def subscription_only(self, argv):
        # `growth_argv`가 싣는 선언 — `--settings`의 forceLoginMethod가 claude.ai 구독이다.
        for flag, value in zip(argv, argv[1:]):
            if flag == "--settings":
                try:
                    return json.loads(value).get("forceLoginMethod") == "claudeai"
                except (ValueError, AttributeError):
                    return False
        return False


ADAPTER = Claude()
