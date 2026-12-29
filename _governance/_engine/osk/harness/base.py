"""하네스 어댑터의 공통 계약.

기본값은 두 A 등급 호스트(Claude Code·Codex)가 함께 받는 것이다 — 같은 세 훅
스크립트를 같은 사건 이름으로 부르고, 같은 JSON 봉투를 받는다. 어댑터는 다른
것만 덮어쓴다. 지원하지 않는 기능은 기본값(없음)으로 둔다.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from .. import core
from ..vault import Vault

MCP_NAME = "osk-system"
# osk의 세 훅 사건과 그 스크립트. 두 호스트가 같은 스크립트를 부른다 — 파일 이름의
# `claude_`는 이미 등록된 명령 경로를 지키려는 이름이다.
SCRIPTS = {"start": "claude_session_start.py", "input": "claude_prompt_submit.py",
           "stop": "capture_stop.py"}
# 설치가 쓰는 osk 훅의 제한(초). 이보다 짧게 등록된 훅은 부하에서 끝나기 전에 끊긴다 — 손으로
# 등록한 기기의 입력 훅이 10초였다(#192). `doctor`가 알린다.
HOOK_TIMEOUT = 30
# 추론 강도는 물려받되 xhigh를 넘는 값만 상한(xhigh)으로 내린다(low·medium·high·xhigh는 그대로 둔다).
EFFORT_CAP = "xhigh"
_ABOVE_EFFORT_CAP = frozenset({"max", "ultra", "persistent"})


def cap_effort(level: str | None) -> str | None:
    """Return `EFFORT_CAP` when `level` exceeds `xhigh`, otherwise return `level` unchanged."""
    if isinstance(level, str) and level.strip().lower() in _ABOVE_EFFORT_CAP:
        return EFFORT_CAP
    return level
# 하네스가 사용자 차례에 끼워 넣는 알림 — 사용자의 글이 아니다
INJECTED = re.compile(r"<(system-reminder|task-notification|local-command-stdout|local-command-stderr|"
                      r"local-command-caveat|in-app-browser-context|ci-monitor-event|recent-project-folders|"
                      r"environment_context|user_instructions|heartbeat|turn_aborted)\b[^>]*>.*?</\1>|<!--.*?-->", re.S)
# Codex 목표 이어가기 — 하네스가 다시 보내는 차례다. 안의 목표(`objective`)만 사용자가 처음 준 글이다
GOAL = re.compile(r"<codex_internal_context\b[^>]*>.*?</codex_internal_context>", re.S)


def engine_dir(vault: Vault) -> Path:
    """등록 명령이 가리켜야 할 엔진 — 훅과 MCP 서버는 자기 파일 자리로 vault를 찾는다."""
    return vault.root / "_governance" / "_engine"


def venv_python(vault: Vault) -> Path:
    """이 vault의 가상환경 Python — 등록 명령이 써야 하는 자리."""
    return vault.root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def injected_only(prompt) -> bool:
    """입력이 하네스가 끼워 넣은 알림뿐인가(백그라운드 작업 완료·목표 이어가기 등). 빈 입력은
    가릴 근거가 없으므로 아니다."""
    return isinstance(prompt, str) and bool(prompt.strip()) and not GOAL.sub("", INJECTED.sub("", prompt)).strip()


def fold(text: str) -> str:
    """On POSIX a backslash is part of a filename. Only Windows folds both spellings."""
    text = os.path.normpath(text)
    return text.replace("\\", "/").casefold() if os.name == "nt" else text


def same_path(token: str, target: Path) -> bool:
    """Compare a registered engine or launcher path, including macOS vault aliases.

    Match the vault *above* the engine. Separate vaults may share a Python
    executable, a hard-linked script or even an entire engine directory.
    """
    if sys.platform != "darwin":
        return fold(token) == fold(str(target))
    path = Path(token)
    if ".." in path.parts:
        # Collapse ordinary parent steps as normpath does. A link/.. step
        # instead uses the link target's parent, possibly in another vault.
        if not path.is_absolute():
            return False
        current = Path(path.anchor)
        for part in path.parts[1:]:
            if part == "..":
                if current.is_symlink():
                    return False
                current = current.parent
            else:
                current /= part
        path = current
    if path == target:
        return True
    if not path.is_absolute() or not target.is_absolute():
        return False
    for parent in target.parents:
        if parent.name in ("_governance", ".venv"):
            root = parent.parent
            tail = target.relative_to(root).parts
            if path.parts[-len(tail):] != tail:
                return False
            try:
                return path.parents[len(tail) - 1].samefile(root)
            except (OSError, ValueError):
                return False
    return False


def command_tokens(entry: dict) -> list[str]:
    """등록된 훅·MCP 명령의 토큰. 실행 형식(`command` + `args`)은 그대로 쓰고, 셸
    형식 한 줄은 그 기기 셸의 규칙으로 가른다. Kiro 훅은 명령을 `action.command`에 둔다."""
    command, args = entry.get("command"), entry.get("args")
    if command is None and isinstance(entry.get("action"), dict):
        command = entry["action"].get("command")
    if not isinstance(command, str) or not command.strip():
        return []
    if isinstance(args, list):
        return [command, *(a for a in args if isinstance(a, str))]
    try:
        tokens = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        tokens = command.split()
    tokens = [t.strip("\"'") for t in tokens]
    # PowerShell의 호출 연산자 — `hook_line`이 따옴표로 시작하는 명령 앞에 둔다.
    return tokens[1:] if tokens[:1] == ["&"] else tokens


# 인용 없는 cmd 명령에서 명령을 가르거나 뜻이 바뀌는 문자(공백 말고) — 연산자·이스케이프·구분자.
_CMD_OPS = "&|<>^(),;="
# 쌍따옴표 안에서도 그 셸이 푸는 글자 — 인용으로 지킬 수 없다.
_LIVE = {"cmd": '"%!', "bash": '"$`\\', "powershell": '"$`“”„'}
# 따옴표 없이 그 셸이 한 낱말로 읽는 인자. cmd는 제 특수문자만 피하면 된다 — 따옴표를 받지
# 못하는 Antigravity는 그 밖을 거부하고 이 줄을 그대로 쓴다. bash·PowerShell은 둘 다 명령
# 자리에서도 맨 낱말로 읽는 글자만이다(2026-09-27 Git Bash·PowerShell 5.1 실측) — Claude
# Code는 Git Bash가 없으면 PowerShell로 돌리고, 거기서 따옴표로 시작하는 줄은 식이다.
_BARE = {"cmd": rf"[^\s{re.escape(_CMD_OPS + _LIVE['cmd'])}]+",
         "bash": r"[\w\-./:~@+=%^!#\]]+", "powershell": r"[\w\-./:~@+=%^!#\]]+"}


def _line(argv: list[str], shell: str) -> str:
    """그 셸(`cmd`·`bash`·`powershell`)이 읽을 Windows 명령줄 — 셸 특수문자가 든 인자와 빈
    인자를 쌍따옴표로 싸고, PowerShell은 따옴표로 시작하는 명령 앞에 `&`를 둔다. 쌍따옴표
    안에서도 그 셸이 푸는 글자가 든 인자는 올린다."""
    for a in argv:
        if live := sorted(set(a) & set(_LIVE[shell])):
            raise ValueError(f"Argument contains characters ({' '.join(live)}) that the {shell} shell "
                             f"expands even inside double quotes: {a}")
    words = [a if re.fullmatch(_BARE[shell], a) else f'"{a}"' for a in argv]
    line = " ".join(words)
    return f"& {line}" if shell == "powershell" and words[:1] != argv[:1] else line


def hook_line(argv, shell: str = "cmd") -> str:
    """셸 형식 등록 한 줄 — `command_tokens`가 되읽어 같은 토큰을 얻는 표기다. POSIX는 셸
    인용이고, Windows는 호스트가 명령을 넘기는 셸(`Adapter.hook_shell`)의 명령줄(`_line`)이다.
    인용 없는 `&`는 명령을 갈라, 설치는 성공한 듯 보여도 훅이 돌지 않는다."""
    argv = [str(a) for a in argv]
    if os.name != "nt":
        return shlex.join(argv)
    try:
        return _line(argv, shell)
    except ValueError as e:
        raise ValueError(f"Path cannot be used in a hook command — {e}. Move the vault to a path without "
                         "those characters, or select hosts with --harness in setup to exclude this one") from None


def mentions(tokens: list[str], target: Path) -> bool:
    """명령이 그 파일을 부르는가 — 경로 표기(구분자·대소문자)와 무관하게 잰다."""
    return any(same_path(t, target) for t in tokens)


def before(tokens: list[str], target: Path) -> list[str]:
    """명령에서 그 파일 앞의 토큰 — 해석기와 그 선택지(`py -3.11` 등)다. 없으면 빈 목록."""
    return next((tokens[:i] for i, t in enumerate(tokens) if same_path(t, target)), [])


def refers(tokens: list[str], name: str) -> str | None:
    """이름이 `name`인 파일을 부르는 토큰 — 다른 vault의 등록을 가리킬 때 쓴다."""
    return next((t for t in tokens if fold(t).endswith("/" + fold(name))), None)


def cmd_line(argv) -> str:
    """cmd가 읽을 명령줄(`_line`) — Windows는 배치 파일(npm이 까는 `claude.cmd`·`codex.cmd`)을
    `cmd /c`로 돌리는데, 인자 목록의 `list2cmdline`은 공백만 보고 인용해 `C:/R&D/...`가 `&`에서
    갈린다. 쌍따옴표 안에서도 cmd가 푸는 글자가 든 인자는 올린다."""
    return _line([str(a) for a in argv], "cmd")


def paste_line(argvs) -> str:
    """사람이 제 터미널에 붙일 호스트 CLI 명령 한 줄 — 명령마다 `core.shell_join`이고 `;`로 잇는다.
    다만 Windows에서 cmd 특수문자가 든 인자가 있으면 `cmd /d /c --%` 뒤에 cmd의 인용으로 쓰고
    cmd의 `&`로 잇는다. PowerShell은 공백 없는 인자를 `.cmd` CLI에 인용 없이 넘겨 cmd가
    `C:/R&D/...`를 가르고, npm이 함께 까는 `.ps1`에는 `--%`까지 인자로 넘긴다. cmd는 실행 대상을
    PATHEXT(`.exe`·`.cmd`)로만 찾고 실행 정책과도 무관하다(2026-09-27 Windows PowerShell 5.1 실측)."""
    argvs = [[str(a) for a in argv] for argv in argvs]
    if os.name == "nt" and any(set(a) & set(_CMD_OPS) for argv in argvs for a in argv):
        try:
            return "cmd /d /c --% " + " & ".join(cmd_line(argv) for argv in argvs)
        except ValueError:
            pass    # 그 글자는 어느 표기로도 `.cmd` CLI에 온전히 닿지 않는다 — `.exe`·`.ps1`이 받는 표기를 둔다
    return " ; ".join(core.shell_join(argv) for argv in argvs)


def _groups(hooks):
    """`{"hooks": {사건: [{"matcher", "hooks": [항목…]}]}}`의 (사건, 묶음 번호, 순번, 항목, 묶음).
    목록이 아닌 값(Codex의 `[hooks.state]` 같은 표)은 사건이 아니므로 건너뛴다."""
    if not isinstance(hooks, dict):
        return
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        for g, group in enumerate(groups):
            entries = group.get("hooks") if isinstance(group, dict) else None
            for i, entry in enumerate(entries if isinstance(entries, list) else []):
                if isinstance(entry, dict):
                    yield event, g, i, entry, group


def _disabled(entry) -> bool:
    return isinstance(entry, dict) and (entry.get("disabled") is True or entry.get("enabled") is False)


def hook_issue(hook: dict, live: dict | None = None) -> str | None:
    """실시간 판정이 없으면 등록 당시 확인한 사실만 쓴다. 설정을 읽지 못한 것과 기록 부재를 구분한다."""
    if hook.get("disabled"):
        return "disabled"
    if "trust_key" not in hook:
        return None
    if live:
        status = live.get(hook["trust_key"], "unknown")
        return None if status == "trusted" else status
    if "trusted_hash" not in hook:
        return "unknown"
    return None if hook["trusted_hash"] else "no_record"


def read_config(file: Path) -> dict | None:
    """설정 파일(JSON 또는 TOML) — 없으면 None. 읽지 못하면 올린다(호출자가 보인다)."""
    if not file.is_file():
        return None
    text = file.read_text(encoding="utf-8-sig")
    if file.suffix == ".toml":
        import tomllib
        data = tomllib.loads(text)
    else:
        data = json.loads(text)
    return data if isinstance(data, dict) else {}


def _caller_args(programs: tuple[str, ...]) -> list[str]:
    """훅을 직접 부른 CLI의 인수만 본다. 다른 앱이나 공유 서버 너머의 호출은 추정하지 않는다."""
    try:
        import psutil  # CLI 실행 방식이 전사에 없는 훅에서만 필요하다.
    except ImportError:
        return []  # 의존성을 아직 갱신하지 않은 기기는 기존대로 추적한다.
    try:
        proc = psutil.Process()
        while (proc := proc.parent()) is not None:
            name = proc.name().lower().removesuffix(".exe")
            if name in programs:
                return proc.cmdline()[1:]
            if name not in ("cmd", "sh", "bash", "dash", "zsh", "pwsh", "powershell") and not re.fullmatch(
                    r"python(?:\d+(?:\.\d+)?)?", name):
                break
    except (psutil.Error, OSError):
        pass  # 호출자가 이미 끝났거나 읽지 못하면 기존 추적을 유지한다.
    return []


class Adapter:
    name = ""        # 대화 상태·`--harness`·`.osk/response-growth.json`의 열쇠
    title = ""       # 사람에게 보이는 이름
    cli = ""         # PATH에서 찾는 명령 이름
    fork_cli = ""    # 백그라운드 검토 워커 CLI 이름 (비어 있으면 cli와 같다)
    # 비대화형 실행을 가리키는 전사 필드와 훅 시점의 출처. 표지 없는 앱은 그대로 추적한다.
    scripted_fields: dict[str, str] = {}
    hook_env: dict[str, str] = {}  # 전사 필드명 → 훅이 받는 환경 변수명
    scripted_programs: tuple[str, ...] = ()
    scripted_options: dict[str, str | None] = {}  # 옵션 → 필요한 값 (None이면 옵션 자체)
    interactive_options: tuple[str, ...] = ()
    fork = False     # 구독 fork(`osk.response_growth`)를 지원하는가
    fork_inherits_context = True  # 백그라운드 검토 워커가 원대화 문맥(KV 캐시)을 이어받는가
    fork_timeout = 600   # 대화별 검토 fork 한 번의 벽시계 상한(초) — 정기 실행은 잠금을 이만큼 기다린다
    # 전사의 턴을 견줄 때(`osk.turn_replay`) 이 형식이 할 수 있는 말
    turns_resume = False   # 끝난 턴이 같은 ID로 다시 이어질 수 있는가
    turns_recover = False  # 전에 놓친 턴이 이미 추적한 턴 사이에서 나타날 수 있는가
    turns_vanish = False   # 되감긴 턴이 원본에서 지워지는가 — 되감기 말고는 턴이 지워지지 않는 형식이다
    # 대화를 파일이 아니라 앱의 데이터베이스 하나에 두는 하네스의 읽기 모듈(`osk.opencode_store`). 그 하네스의 전사
    # 경로는 데이터베이스이고, 어느 대화인지는 대화 ID가 말한다. None이면 대화마다 전사 파일이 있다.
    store = None
    guide = ""       # 안내서(GETTING-STARTED)에서 훅을 등록하는 단계
    reload = ""      # 등록했는데 이 기기에서 돌지 않았을 때 사용자가 할 일
    events = {"start": "SessionStart", "input": "UserPromptSubmit", "stop": "Stop"}
    # matcher가 고르는 원인 — SessionStart는 시작 원인마다 맞는 묶음만 돈다. 나머지 사건은
    # matcher 없이 늘 모든 등록이 돈다.
    sources = {"start": ("startup", "resume", "clear", "compact")}
    # 설치(`osk.setup`)가 훅 설정 파일에 넣는 묶음의 호스트별 필드 — 모든 원인에 한 묶음.
    matchers = {event: "|".join(causes) for event, causes in sources.items()}
    status: dict[str, str] = {}     # 사건 → 훅이 도는 동안 호스트 화면의 문구(지원 호스트만)
    trust = ""       # 새로 쓴 훅을 호스트가 돌리기 전에 사용자가 할 일 — 없으면 빈 문자열
    login = ""       # 구독 로그인 — CLI 뒤에 붙이는 인자. fork·정기 실행이 쓰는 자격이다
    login_status: tuple[str, ...] = ()  # 그 로그인을 묻는 인자 — 답은 `worker_preflight.subscription_issue`가 읽는다
    mcp_direct = False  # MCP 등록 CLI가 없어 setup이 설정 파일에 직접 쓰는가(`mcp_write`)
    # 시작·입력 훅 문맥의 글자 예산(`osk.hook_text`). Claude Code는 1만 자를 넘는 문맥을
    # 파일로 빼고 모델에 앞 2KB만 보인다(2026-09-27 실측: 본문 최대 9,981·저장 최소 10,031).
    # Codex는 7,321자까지 그대로 실린 것만 확인했다.
    hook_budget = 9_500
    # Windows에서 셸 형식 훅 한 줄을 도는 셸(`hook_line`) — 기본은 명령을 `cmd /c`로 넘기는
    # 호스트다. POSIX의 호스트는 모두 `sh -c`류로 돌린다.
    hook_shell = "cmd"
    # 아무것도 싣지 않는 훅 호출의 출력 — JSON 결과만 받는 호스트(Antigravity)는 `{}`다.
    silence = ""
    # 사용자 화면만의 알림 자리(훅의 `systemMessage`)가 있는가 — 없으면 모델이 전한다.
    screen = True

    def fires_on(self, event: str, matcher) -> frozenset[str]:
        """그 matcher의 등록이 불리는 원인 — 원인이 없는 사건은 `{"*"}`(늘 불린다).
        matcher는 원인 이름 전체에 맞는 정규식으로 읽는다. 정규식이 아니면 이름 그대로
        비교한다 — 겹침을 넓게 짐작해 필요한 등록을 지우라고 하지 않는다."""
        domain = self.sources.get(event)
        if not domain:
            return frozenset({"*"})
        if not isinstance(matcher, str) or matcher in ("", "*"):
            return frozenset(domain)
        try:
            pattern = re.compile(matcher)
        except re.error:
            return frozenset(s for s in domain if s == matcher)
        return frozenset(s for s in domain if pattern.fullmatch(s))

    def hook_coverage(self, event: str, hooks: list[dict]) -> tuple[list[str], list[str]]:
        """이 vault의 모든 등록 파일을 합쳐 (빠진 원인, 겹친 원인)을 반환한다.
        꺼진 항목도 자리를 차지한다. 다시 켜면 두 번 실행될 등록을 추가하지 않는다."""
        seen, overlap = set(), set()
        for hook in hooks:
            if hook["event"] == self.events[event]:
                causes = self.fires_on(event, hook.get("matcher"))
                overlap.update(seen & causes)
                seen.update(causes)
        missing = [s for s in self.sources.get(event, ("*",)) if s not in seen]
        return missing, sorted(overlap)

    # ── 판별 ──────────────────────────────────────────────────────────────
    def home(self) -> Path:
        raise NotImplementedError

    def detected(self) -> bool:
        """Evidence for offering this app during automatic setup."""
        return self.home().is_dir() or bool(self.cli and shutil.which(self.cli))

    def ambient_session(self) -> str | None:
        """훅 입력 밖(환경)에서 아는 자기 대화 ID."""
        return None

    def claims(self, sid: str, path: str | None) -> bool:
        """전사를 읽지 않고 자기 대화임을 아는가."""
        return False

    def claims_row(self, row: dict) -> bool:
        """전사의 이 행이 자기 형식임을 보이는가."""
        return False

    def turn_key(self, round_id: str) -> str:
        """라운드 ID에서 원래 턴을 부르는 부분 — 인용과 검토의 좌표다. 진행 중인 턴도 이 이름으로 부른다."""
        return round_id

    def round_identity(self, round_id: str) -> str:
        """라운드 ID에서 다시 읽어도 그대로인 부분."""
        return round_id

    def transcripts(self, sid: str) -> list[Path]:
        """그 대화 ID의 전사 후보 — 존재·유일성은 호출자가 본다."""
        return []

    def subagent(self, path: str, sid: str) -> str | None:
        """하위 에이전트의 훅이 뿌리 대화를 이름으로 댔으면 그 사유."""
        return None

    def skip_hook(self, path: str | None, sid: str) -> bool:
        """세 훅에 공통인 추적 제외 계약. 비대화형 실행이나 하위 에이전트일 때만 참이다."""
        return self.noninteractive() or bool(self.subagent(path, sid))

    def noninteractive(self, transcript: dict | None = None) -> bool:
        """훅에서만 실행 중인 앱을 본다. 재포착과 점검에는 해당 전사의 표지만 쓴다."""
        if transcript is not None:
            return any(transcript.get(key) == value for key, value in self.scripted_fields.items())
        if any(os.environ.get(var) == self.scripted_fields[key] for key, var in self.hook_env.items()):
            return True
        if not self.scripted_programs:
            return False
        args = _caller_args(self.scripted_programs)
        for i, arg in enumerate(args):
            option, sep, value = arg.partition("=")
            if option == "--" or option in self.interactive_options:
                return False
            if option in self.scripted_options:
                required = self.scripted_options[option]
                if not sep and i + 1 < len(args):
                    value = args[i + 1]
                if required is None or value == required:
                    return True
        return False

    def normalize(self, env: dict) -> dict:
        """제 형식의 훅 입력을 공통 키(`session_id`·`cwd`·`transcript_path`·`turn_id`)로 옮긴 사본 —
        제 것이 아니면 그대로."""
        return env

    def fires(self, event: str, env: dict) -> bool:
        """이 호출이 osk의 그 사건인가 — 호스트가 같은 사건을 더 자주 부르면 거짓으로 거른다.
        하네스가 끼워 넣은 알림뿐인 입력은 사용자의 입력이 아니다 — 9·15턴 계수가 사람의 입력을
        세도록 세지도 싣지도 않는다(#275)."""
        return event != "input" or not injected_only(env.get("prompt"))

    # ── 훅 출력 ───────────────────────────────────────────────────────────
    def hook_output(self, event: str, text: str, system_message: str = "") -> dict | str:
        """문맥 주입 — JSON 봉투, 또는 평문을 그대로 받는 호스트면 문자열.
        `system_message`는 모델 문맥이 아니라 사용자 화면에 뜬다."""
        output = {"hookSpecificOutput": {"hookEventName": self.events[event],
                                         "additionalContext": text}}
        if system_message:
            output["systemMessage"] = system_message
        return output

    def hook_notice(self, event: str, message: str) -> dict | str:
        """사용자 화면에만 뜨는 알림 — 결정·계속 요구를 싣지 않는다. 그런 자리가 없는
        호스트는 빈 문자열이다."""
        return {"systemMessage": message}

    # ── 판본 ──────────────────────────────────────────────────────────────
    def parse_version(self, text: str) -> str | None:
        """`<cli> --version` 출력의 판본."""
        return None

    def turn_aborted(self, path: str, sid: str, turn: str) -> bool:
        """사용자가 그 턴을 중단한 기록이 이 대화의 전사에 있는가. 중단한 턴에는 종료 훅이 오지 않는다.
        `turn`은 훅 입력의 `turn_id`다. 확인하지 못하면 거짓이다."""
        return False

    def transcript_version(self, path: str) -> str | None:
        """전사에 적힌 호스트 판본."""
        return None

    # ── 등록 ──────────────────────────────────────────────────────────────
    def mcp_argv(self, python: Path, server: Path) -> list[str]:
        """이 vault의 MCP 서버를 등록하는 호스트 CLI 명령(인자 목록) — 없으면 빈 목록."""
        return []

    def mcp_remove_argv(self) -> list[str]:
        """osk MCP 등록을 걷어 내는 호스트 CLI 명령 — 없으면 빈 목록."""
        return []

    def mcp_command(self, python: Path, server: Path) -> str:
        """사용자가 터미널에 붙일 등록 한 줄 — `mcp_argv`를 그 기기 셸의 규칙으로 인용한다
        (`paste_line`). 없으면 빈 문자열."""
        argv = self.mcp_argv(python, server)
        return paste_line([argv]) if argv else ""

    def mcp_files(self) -> list[Path]:
        """MCP 등록을 읽는 파일 — 첫 자리가 호스트 CLI가 등록을 고치는 파일이다."""
        return []

    def mcp_target(self) -> Path | None:
        """호스트 CLI(`mcp_argv`·`mcp_remove_argv`)가 등록을 고치는 파일 — 설치가 이
        파일의 등록만 제 것인지 가려 바꾸거나 걷어 낸다."""
        files = self.mcp_files()
        return files[0] if files else None

    def mcp_servers(self, data: dict) -> dict:
        """설정 파일 하나의 MCP 서버 표 — 이름 → 항목."""
        return {}

    def mcp_write(self, data: dict, python: str, server: str | None) -> dict | None:
        """`mcp_direct` 호스트에서 설정 파일 `data`에 osk 등록을 넣은 새 내용 — `server`가
        None이면 osk 등록을 걷는다. 다른 서버와 다른 키는 그대로 둔다. None을 돌려주면 파일을 지운다."""
        raise NotImplementedError

    def hook_files(self) -> list[Path]:
        """훅 등록을 읽는 파일 — 첫 자리가 설치가 osk 훅을 쓰는 파일이다."""
        return []

    def hooks_off(self, data: dict) -> str:
        """그 설정 파일이 등록과 무관하게 모든 훅을 껐으면 그 설정, 아니면 빈 문자열."""
        return ""

    def hook_table(self, data: dict):
        """훅 설정 파일의 사건 → 묶음 표. 표가 아니면 그 값을 그대로 돌려준다 — 호출자가
        가린다."""
        return data.get("hooks", {})

    def hook_holders(self, data: dict, group: dict) -> tuple:
        """훅 항목을 담은 설정들 — 이 가운데 하나가 꺼져 있으면 그 훅도 꺼진 것이다."""
        return (group,)

    def hook_loader(self, engine: Path) -> tuple[Path, str] | None:
        """호스트가 훅 설정 파일을 직접 읽지 않으면, 그것을 읽어 훅을 부를 파일과 그 내용. setup이 훅과 함께
        두고 걷는다."""
        return None

    def hook_content(self, data: dict, table: dict) -> dict | None:
        """새 사건 표를 담은 파일 내용 — None이면 파일을 지운다."""
        content = {k: v for k, v in data.items() if k != "hooks"}
        if table:
            content["hooks"] = table
        return content

    def bundled_review_cli(self, apps: list[str]) -> Path | None:
        """선택한 앱에 포함된 대화 검토 CLI. 없으면 기존 CLI 탐색을 따른다."""
        return None

    def cli_candidates(self) -> list[Path]:
        """PATH 밖에서 이 호스트의 네이티브 CLI가 놓이는 자리 — 데스크톱 앱이 둔 CLI."""
        return []

    def growth_argv(self, cli: str, python: str, server: str, root: str) -> list[str]:
        """정기 실행이 부르는 무인 에이전트 명령 — stdin으로 프롬프트를 읽고 끝난다. 이
        vault의 MCP 서버만 붙이고 구독 로그인만 쓴다. 지원하지 않으면 빈 목록."""
        return []

    def subscription_only(self, argv: list[str]) -> bool:
        """그 명령이 이 호스트의 구독 로그인만 쓰겠다고 밝혔는가 — 정기 실행은 그런 명령을
        fork와 같은 자격(API 자격 변수를 걷고, 구독·설정·공급자를 먼저 확인)으로만 띄운다."""
        return False

    def resume_argv(self, argv: list[str], session: str) -> list[str] | None:
        """작업자 명령 `argv`가 남긴 세션 `session`을 이어 stdin의 지시문을 다음 턴으로 건네는 명령 — 같은
        도구·권한·모델이다(#420, 결과 묶음을 다시 묻는다). 세션을 남기지 않거나 다른 세션을 이어받는
        명령, 옮기는 법을 모르는 인자가 든 명령이면 None."""
        return None

    def cap_effort_command(self, argv: list[str], env: Mapping[str, str], cwd: Path,
                           layers: Iterable[dict] = ()) -> tuple[list[str], dict[str, str]]:
        """Keep inherited effort up to `EFFORT_CAP` and route levels above `xhigh` to `xhigh`."""
        return argv, {}

    def hook_command(self, argv) -> str:
        """훅 설정에 넣을 명령 한 줄 — 그 호스트가 명령을 넘기는 셸(`hook_shell`)이 풀 수 있는
        표기다. 풀 수 없으면 올린다(설치가 그 파일의 오류로 보인다)."""
        return hook_line(argv, self.hook_shell)

    def hook_group(self, event: str, command: str) -> dict:
        """설치가 `hooks.<사건>`에 넣는 묶음 하나 — 훅 하나를 담는다."""
        entry = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT}
        if event in self.status:
            entry["statusMessage"] = self.status[event]
        group = {"hooks": [entry]}
        return {"matcher": self.matchers[event], **group} if event in self.matchers else group

    def attach_trust(self, configs: dict, hooks: list[dict]) -> None:
        """신뢰 관문이 있는 호스트는 등록을 읽은 시점의 신뢰 기록을 붙인다."""

    def registrations(self, *, loaded: dict[Path, dict] | None = None) -> tuple[list[dict], list[dict], list[str]]:
        """(MCP 등록, 훅 등록, 읽지 못한 파일) — 명시적으로 꺼진 등록은 disabled로 표시한다."""
        # 설치 도구가 편집할 파일은 그 사본에서 항목의 위치까지 읽어야 한다.
        servers, hooks, errors, configs = [], [], [], dict(loaded or {})
        mcp_files, hook_files = self.mcp_files(), self.hook_files()
        for file in dict.fromkeys([*mcp_files, *hook_files]):
            if file in configs:
                continue
            try:
                configs[file] = read_config(file) or {}
            except (OSError, ValueError) as exc:
                errors.append(f"{file}: {type(exc).__name__}: {exc}")
        for file in mcp_files:
            table = self.mcp_servers(configs.get(file, {}))
            for name, entry in table.items() if isinstance(table, dict) else ():
                if isinstance(entry, dict):
                    servers.append({"file": file, "name": name, "tokens": command_tokens(entry),
                                    **({"disabled": True} if _disabled(entry) else {})})
        off = any(self.hooks_off(configs.get(file, {})) for file in hook_files)
        for file in hook_files:
            data = configs.get(file, {})
            for event, g, i, entry, group in _groups(self.hook_table(data)):
                disabled = off or any(map(_disabled, (entry, *self.hook_holders(data, group))))
                hooks.append({"file": file, "event": event, "group": g, "index": i,
                              "matcher": group.get("matcher"), "tokens": command_tokens(entry),
                              "timeout": entry.get("timeout"), **({"disabled": True} if disabled else {})})
        self.attach_trust(configs, hooks)
        return servers, hooks, errors
