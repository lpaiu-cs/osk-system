"""OpenCode 어댑터 — B 등급: 시작·입력·종료 훅과 전사는 있고, 구독 fork는 쓰지 않는다.

2026-12-24 이 기기의 OpenCode 2.6.7을 임시 홈과 가짜 모델 서버로 돌리고, 실제 모델과 세 턴을 주고받아
확인했다. 1.x의 플러그인은 2.x에서 돌지 않으므로 2.x만 지원한다.
  · 명령을 부르는 훅이 없다. `~/.config/opencode/plugins/`의 플러그인을 서버가 불러오므로, setup이 거기에
    `osk-system/index.js`를 두고 엔진의 플러그인(`scripts/hooks/opencode_plugin.js`)을 잇는다. 그 플러그인이
    곁의 `hooks.json`(다른 호스트와 같은 형식)에 적힌 세 훅을 부르고 `mcp.json`의 MCP 서버를 등록한다.
    사용자의 `opencode.json(c)`는 읽지도 쓰지도 않는다.
  · 훅이 받는 JSON은 그 플러그인이 만든다. `harness`를 밝히므로 판별할 것이 없다.
  · 훅이 준 문맥은 사용자 메시지의 `metadata`에 저장되고 모델 요청마다 그 메시지 뒤에 붙는다. 저장된 사용자의
    글은 그대로다. 사용자 화면만의 자리는 쓰지 않는다.
  · 대화는 SQLite 하나에 있다(`osk.opencode_store`). `opencode run`은 표지를 남기지 않아 가려내지 못한다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .. import opencode_store
from .base import MCP_NAME, Adapter

_SEMVER = r"\d+\.\d+\.\d+(?:-[\w.]+)?"
_LOADER = """// Written by OSK setup. OpenCode loads this file. The commands are in hooks.json and mcp.json beside it.
import { plugin } from %s
export default plugin(import.meta.dirname)
"""


class OpenCode(Adapter):
    name = "opencode"
    title = "OpenCode"
    cli = "opencode"
    guide = "Oa"            # 안내서 '선택: OpenCode 연결'
    reload = ("Open a new chat in OpenCode. If the hook still does not run, run setup.py --harness opencode "
              "--apply again and restart OpenCode")
    sources: dict = {}      # 세 사건 모두 matcher가 없다
    matchers: dict = {}
    mcp_direct = True
    screen = False
    turns_resume = True     # 도구를 쓰는 사이에 보낸 말로 되돌리면 그 턴이 거기서 다시 이어진다
    turns_vanish = True
    store = opencode_store

    def home(self) -> Path:
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"

    def database(self) -> Path:
        data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode"
        return data / (os.environ.get("OPENCODE_DB") or "opencode.db")

    def plugin(self) -> Path:
        return self.home() / "plugins" / MCP_NAME

    def normalize(self, env):
        if env.get("harness") != self.name or env.get("transcript_path"):
            return env
        return {**env, "transcript_path": str(self.database())}

    def transcripts(self, sid):
        db = self.database()
        return [db] if db.is_file() and self.store.holds(db, sid) else []

    def skip_hook(self, path, sid):
        # 하위 에이전트의 대화와, 목록에 남기지 않으려고 `--archived`로 만든 대화
        own = self.store.session(path, sid) if path else None
        return bool(own and (own["parent"] or own["archived"]))

    def hook_output(self, event, text, system_message=""):
        return super().hook_output(event, text)

    def hook_notice(self, event, message):
        return ""

    def parse_version(self, text):
        m = re.fullmatch(rf"(?:opencode )?v?({_SEMVER})", (text or "").strip())
        return m[1] if m else None

    def transcript_version(self, path):
        return self.store.latest_version(path)

    def mcp_files(self):
        return [self.plugin() / "mcp.json"]

    def mcp_servers(self, data):
        # OpenCode는 명령과 인자를 `command` 목록 하나에 둔다
        table = data.get("servers") or {}
        return {name: {**entry, "command": entry["command"][0], "args": entry["command"][1:]}
                for name, entry in table.items() if entry.get("command")}

    def mcp_write(self, data, python, server):
        if not server:
            return None         # setup만 쓰는 파일이다 — 비면 지운다
        # `codemode`를 끄지 않으면 도구가 코드 실행 도구 하나 뒤에 묶여, 훅의 안내가 부르라는 이름으로 부를 수 없다
        return {"servers": {MCP_NAME: {"type": "local", "command": [python, server, "--harness", self.name],
                                       "codemode": False}}}

    def hook_files(self):
        return [self.plugin() / "hooks.json"]

    def hook_content(self, data, table):
        return super().hook_content(data, table) or None

    def hook_loader(self, engine):
        script = (engine / "scripts" / "hooks" / "opencode_plugin.js").resolve().as_uri()
        return self.plugin() / "index.js", _LOADER % json.dumps(script)

    def hooks_off(self, data):
        loader = self.plugin() / "index.js"
        return f"the missing plugin file {loader}" if data.get("hooks") and not loader.is_file() else ""


ADAPTER = OpenCode()
