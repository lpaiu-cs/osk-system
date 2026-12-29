"""Antigravity 어댑터 — B 등급: 시작·입력·종료 훅과 전사를 지원하고, v6.2부터 `agy` CLI로 백그라운드 대화 검토를 돈다(구독 KV 캐시 승계는 없으며 Windows cmd 인용 제약이 있다).

2026-11-30 이 기기의 Antigravity 2.0 앱(hub-2.36.0)과 agy CLI(1.5.13)에서 실측 확인했다.
  · 훅은 customization 루트의 `hooks.json`에서 읽는다 — 작업 폴더는 `.agents/hooks.json`,
    전역은 `~/.gemini/config/hooks.json`(같은 루트의 `mcp_config.json`이 전역 MCP다). 최상위
    키는 훅 이름이고, 그 아래 사건별 목록이다. 턴마다 다시 읽는다.
  · 사건: `SessionStart`(첫 입력이 기록된 뒤), `PreInvocation`(모델을 부를 때마다 —
    `invocationNum`이 0이면 사용자 입력 뒤 첫 호출), `Stop`(전사에 최종 답변이 이미 있다).
  · 명령은 `cmd /c`로 돈다(Windows). 명령 속 큰따옴표는 `\"`로 넘어가 cmd가 경로를 찾지
    못한다 — 공백 없는 경로를 따옴표 없이 쓴다.
  · stdin JSON은 camelCase다: `conversationId`·`workspacePaths`·`transcriptPath`
    (`brain/<ID>/.system_generated/logs/transcript_full.jsonl`). 환경에
    `ANTIGRAVITY_CONVERSATION_ID`를 둔다. cwd는 `hooks.json`이 있는 폴더라 작업 폴더가 아니다.
  · 출력은 JSON이다. 문맥은 `{"injectSteps": [{"systemMessage": {"systemMessage": …}}]}`로
    넣고, 그 단계는 전사에 남아 다음 턴에도 문맥에 있다(16,040자까지 그대로 닿았다). 할 말이 없으면 `{}`.
  · KV 캐시 승계 fork는 없다 — `agy` CLI는 앱의 대화를 불러오지 못하고(trajectory not found),
    print 모드에 fork가 없다. 대신 격리된 새 세션(`PreToolUse` 관문 + `--settings`)으로
    백그라운드 대화 검토를 돈다. 판본은 훅 실행 시 `ANTIGRAVITY_LS_VERSION`에서 수집한다.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path, PureWindowsPath

from .base import HOOK_TIMEOUT, MCP_NAME, Adapter, command_tokens, hook_line, mentions

HOOK_NAME = MCP_NAME        # hooks.json에서 osk가 소유하는 훅 이름
# 목록이 핸들러 그대로인 사건 — PreToolUse·PostToolUse만 `matcher`·`hooks` 묶음을 쓴다.
_FLAT = {"SessionStart", "PreInvocation", "PostInvocation", "Stop"}
_POLICY = ("disabled", "disabledTools", "timeout")
_APPS = ("antigravity", "antigravity-cli", "antigravity-ide")     # 2.0 앱·CLI·IDE의 전사 자리


class Antigravity(Adapter):
    scripted_programs = ("agy",)
    scripted_options = {"-p": None, "--print": None, "--prompt": None, "--input-format": "stream-json"}
    interactive_options = ("-i", "--prompt-interactive")
    name = "antigravity"
    title = "Antigravity"
    cli = ""                # 앱에는 판본을 주는 CLI가 없다 — `agy`는 별도 제품이다
    fork = True             # v6.2: `agy` CLI로 백그라운드 대화 검토 지원 (KV 캐시 승계 없음)
    fork_inherits_context = False
    # 문맥을 잇지 못해 대화를 처음부터 다시 읽는다. 2026-12-02 실측: 13턴 대화의 검토가 600초 상한에
    # 596초·90단계에서 잘렸다 — 470초가량 다시 읽고, 인용 7건·노드 3개를 쓰던 중이었다. 두 배를 둔다.
    fork_timeout = 1200
    fork_cli = "agy"
    turns_resume = True     # 백그라운드 작업이 끝나면 Stop 뒤에도 같은 턴에 단계를 덧붙인다(#425)
    fork_min_version = "1.5.13"     # 봉쇄 플래그가 있는 가장 낮은 agy — 상한은 두지 않는다(v6.2.5)
    guide = "Ab"            # 안내서 '선택: Antigravity 연결'
    reload = "Antigravity reloads hooks every turn — check in a new conversation"
    events = {"start": "SessionStart", "input": "PreInvocation", "stop": "Stop"}
    sources: dict = {}      # 세 사건 모두 matcher가 없다
    matchers: dict = {}
    mcp_direct = True
    silence = "{}"          # 아무것도 싣지 않는 호출도 JSON 결과를 낸다
    screen = False          # 주입은 모델 문맥의 단계뿐이다

    def home(self) -> Path:
        return Path.home() / ".gemini" / "config"

    def detected(self) -> bool:
        # The .gemini/config directory alone is not evidence of this app.
        return (any(p.is_file() for p in self.hook_files() + self.mcp_files())
                or any((self.home().parent / app).is_dir() for app in ("antigravity", "antigravity-ide")))

    def ambient_session(self):
        return os.environ.get("ANTIGRAVITY_CONVERSATION_ID")

    def normalize(self, env):
        if "conversationId" not in env:
            return env
        out = dict(env)
        out.setdefault("session_id", env["conversationId"])
        # cwd can be the hook's configuration directory. An empty or ambiguous
        # workspace list is never permission to use that folder as a project.
        paths = env.get("workspacePaths")
        if "workspacePaths" in env:
            path = paths[0] if isinstance(paths, list) and len(paths) == 1 else None
            out["cwd"] = (path if isinstance(path, str) and "\0" not in path
                          and (Path(path).is_absolute() or PureWindowsPath(path).is_absolute()) else None)
        if env.get("transcriptPath") and "transcript_path" not in out:
            out["transcript_path"] = env["transcriptPath"]
        if isinstance(env.get("lastUserInput"), str) and "prompt" not in out:
            out["prompt"] = env["lastUserInput"]
        return out

    def fires(self, event, env):
        # 입력 훅은 모델 호출과 비동기 재개(SYSTEM_MESSAGE)마다 0으로 불린다 — 사용자 입력 뒤 첫 호출만 입력이다.
        if event != "input":
            return True
        if env.get("invocationNum") not in (None, 0):
            return False
        path = env.get("transcript_path") or env.get("transcriptPath")
        return not _async_wakeup_tail(path)

    def subagent(self, path, sid):
        if not sid:
            return None
        if _db_is_subagent(self, path, sid) or _ls_is_subagent(sid):
            return "Antigravity subagent conversation; no state changed"
        return None

    def claims(self, sid, path):
        return bool(sid) and os.environ.get("ANTIGRAVITY_CONVERSATION_ID") == sid

    def claims_row(self, row):
        return {"step_index", "type", "source"} <= row.keys() and "payload" not in row

    def inherited_start(self, path, sid):
        return _branched_transcript(self, path)

    def turn_key(self, round_id):
        # 턴은 사용자 입력의 단계 번호로 부른다. 옛 커서는 `<시작>:<끝>`으로 적었다.
        return round_id.split(":", 1)[0]

    round_identity = turn_key   # 끝 단계는 턴이 이어지면 바뀐다

    def transcripts(self, sid):
        root = self.home().parent
        return [root / app / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
                for app in _APPS]

    def hook_output(self, event, text, system_message=""):
        if event == "stop" or not text:
            return self.silence
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False)

    def hook_notice(self, event, message):
        return self.silence       # 사용자 화면만의 자리가 없다 — 종료를 막는 결정도 싣지 않는다

    def hook_command(self, argv):
        argv = [str(a) for a in argv]
        # Windows에서는 명령을 `cmd /c`에 넘기며 큰따옴표를 `\"`로 바꿔, 인용이 필요한 경로(공백,
        # `&` 같은 cmd 특수문자)를 cmd가 풀지 못한다 — `&`는 명령을 가른다. POSIX의 `sh -c`는
        # 인용을 푼다.
        # ponytail: 그런 경로는 거부한다 — 필요해지면 실제 앱에서 확인한 뒤 공백은 8.3 짧은 경로로,
        # 특수문자는 `^` 이스케이프로 등록한다.
        try:
            line = hook_line(argv)          # cmd의 인용 규칙은 `base` 한 곳에 있다
        except ValueError:
            line = None
        if os.name == "nt" and line != " ".join(argv):
            raise ValueError("On Windows, Antigravity runs hook commands through cmd without quoting — the "
                             "interpreter and vault paths must not contain spaces or cmd special characters "
                             "(& | < > ^ % ! ( ) , ; =). To connect only other hosts, select them with "
                             "--harness")
        return line

    def mcp_files(self):
        return [self.home() / "mcp_config.json"]

    def mcp_servers(self, data):
        return data.get("mcpServers") or {}

    def mcp_write(self, data, python, server):
        servers = dict(data.get("mcpServers") or {})
        if not server:
            servers.pop(MCP_NAME, None)
            return {**data, "mcpServers": servers}
        old = servers.get(MCP_NAME)
        old = old if isinstance(old, dict) else {}
        # 이 vault의 서버를 가리키던 항목은 다 남기고 실행 경로만 바꾼다. 다른 vault의 항목은
        # 정책만 남긴다 — 그 `cwd`·`env`는 그 vault를 가리킨다.
        kept = old if mentions(command_tokens(old), Path(server)) else {k: old[k] for k in _POLICY if k in old}
        servers[MCP_NAME] = {**kept, "command": python, "args": [server, "--harness", self.name]}
        return {**data, "mcpServers": servers}

    def hook_files(self):
        return [self.home() / "hooks.json"]

    def hook_table(self, data):
        table: dict = {}
        for name, spec in data.items():
            if not isinstance(spec, dict):
                continue
            for event, items in spec.items():
                if not isinstance(items, list):
                    continue    # `enabled` 같은 훅 단위 설정
                for item in items:
                    if isinstance(item, dict):
                        group = {"hooks": [item]} if event in _FLAT else dict(item)
                        table.setdefault(event, []).append({**group, "_name": name})
        return table

    def hook_holders(self, data, group):
        # 훅 이름 아래에 사건별 목록과 공통 enabled 설정을 함께 둔다.
        return group, data.get(group["_name"])

    def hook_content(self, data, table):
        # 훅 단위 설정과 osk가 모르는 최상위 값은 그대로 두고, 사건 목록만 표에서 다시 짓는다.
        out = {name: ({k: v for k, v in spec.items() if not isinstance(v, list)}
                      if isinstance(spec, dict) else spec) for name, spec in data.items()}
        for event, groups in table.items():
            for group in groups:
                name = group.get("_name", HOOK_NAME)
                body = {k: v for k, v in group.items() if k != "_name"}
                target = out.setdefault(name, {})
                target.setdefault(event, []).extend(body.get("hooks", []) if event in _FLAT else [body])
        # 사건이 하나도 남지 않은 osk 훅은 걷는다. 사용자의 이름은 원래 모양대로 남긴다.
        if isinstance(out.get(HOOK_NAME), dict) and not any(isinstance(v, list) for v in out[HOOK_NAME].values()):
            out.pop(HOOK_NAME)
        return out or None

    def hook_group(self, event, command):
        return {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}], "_name": HOOK_NAME}


_IGNORED_TAIL = {"CHECKPOINT", "CONVERSATION_HISTORY", "EPHEMERAL_MESSAGE"}


def _branched_transcript(adapter: Antigravity, path) -> bool:
    """부모 대화에서 갈라진 분기·사이드 질문 전사인가 — 첫 단계 번호가 0보다 크다.
    Antigravity는 이런 대화에 부모 문맥을 그대로 싣고 SessionStart를 부르지 않는다."""
    if not isinstance(path, str) or not path or not Path(path).is_file():
        return False
    try:
        with Path(path).open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    return (isinstance(row, dict) and adapter.claims_row(row)
                            and type(row.get("step_index")) is int and row["step_index"] > 0)
    except (OSError, ValueError):
        return False
    return False


def _async_wakeup_tail(path) -> bool:
    """직전 모델 응답 또는 시스템 알림 뒤 새 USER_INPUT 없이 열린 비동기 재개인지 본다."""
    if not isinstance(path, str) or not path or not Path(path).is_file():
        return False
    try:
        with Path(path).open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 8192))
            lines = f.read().splitlines()
    except OSError:
        return False
    for raw_line in reversed(lines[1:] if size > 8192 else lines):
        if not raw_line.strip():
            continue
        try:
            row = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        typ, src = row.get("type"), row.get("source")
        if typ in _IGNORED_TAIL or (typ == "SYSTEM_MESSAGE" and src == "SYSTEM_SDK"):
            continue
        return typ == "PLANNER_RESPONSE" or (typ == "SYSTEM_MESSAGE" and src == "SYSTEM")
    return False


def _summary_dbs(adapter: Antigravity, path: str | None) -> list[Path]:
    dbs = []
    if path:
        for parent in Path(path).resolve().parents:
            cand = parent / "conversation_summaries.db"
            if cand.is_file():
                dbs.append(cand)
                break
    root = adapter.home().parent
    for app in _APPS:
        cand = root / app / "conversation_summaries.db"
        if cand.is_file() and cand not in dbs:
            dbs.append(cand)
    return dbs


def _db_is_subagent(adapter: Antigravity, path: str | None, sid: str) -> bool:
    for db in _summary_dbs(adapter, path):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.1)
            try:
                row = con.execute(
                    "SELECT parent_conversation_id, nesting_depth FROM conversation_summaries WHERE conversation_id = ?",
                    (sid,),
                ).fetchone()
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            continue
        if row and (bool(row[0]) or (row[1] or 0) > 0):
            return True
    return False


def _ls_is_subagent(sid: str) -> bool:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS")
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    if not (addr and token):
        return False
    req = urllib.request.Request(
        f"http://{addr}/product.v1.ConversationService/GetConversation",
        data=json.dumps({"conversationId": sid}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                 "x-antigravity-csrf-token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=0.3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return False
    meta = ((data.get("conversation") or {}).get("metadata") or {}) if isinstance(data, dict) else {}
    return bool(meta.get("parentConversationId"))


ADAPTER = Antigravity()
