"""Antigravity(`agy`) 백그라운드 대화 검토 전용 PreToolUse 관문.

격리된 임시 작업 폴더의 `.agents/hooks.json`에만 연결되어, OSK MCP 도구(`osk-system`)와
그 스키마 문서 읽기, 이 대화 자신의 도구 출력 읽기 외의 모든 도구 호출(셸·파일 읽기/쓰기·웹 검색·
브라우저·서브에이전트·타 MCP)을 실행 전에 거부한다(fail-closed). 외부 의존성 없이 표준 라이브러리만
사용한다.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

MCP_NAME = "osk-system"
OSK_MCP_TOOLS = frozenset({
    "search", "search_person", "read_node", "read_cited", "overview", "run_validators",
    "create_node", "update_node", "rename_node", "move_nodes", "move_cluster",
    "delete_node", "record_candidate", "cite_round", "scope_memory",
})
_EAGER_TOOLS = frozenset(
    {f"mcp_{MCP_NAME.replace('-', '_')}_{t}" for t in OSK_MCP_TOOLS}
    | {f"mcp__{MCP_NAME}__{t}" for t in OSK_MCP_TOOLS}
)
_SCHEMA_FILES = frozenset({f"{t}.json" for t in OSK_MCP_TOOLS} | {"instructions.md"})
DENY_REASON = f"osk fork review: only {MCP_NAME} MCP tools are allowed here."
_CONVERSATION_ID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_STEP = re.compile(r"[0-9]+")


def is_osk_schema_path(raw: object) -> bool:
    """`agy`가 lazy MCP 스키마를 읽는 `~/.gemini/antigravity-cli/mcp/osk-system/` 직속 파일만 허용한다."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        candidate = Path(raw)
        if not candidate.is_absolute() or candidate.is_symlink():
            return False
        schema_root = (Path.home() / ".gemini" / "antigravity-cli" / "mcp" / MCP_NAME).resolve()
        target = candidate.resolve()
    except (OSError, ValueError):
        return False
    return target.parent == schema_root and target.name in _SCHEMA_FILES


def is_own_step_output(raw: object, conversation_id: object) -> bool:
    """`agy`는 큰 도구 출력을 `~/.gemini/antigravity-cli/brain/<대화>/.system_generated/steps/<n>/output.txt`에
    두고 모델에는 앞부분만 보인다 — 그 대화 자신의 그 파일만 허용한다(2026-12-02 실측: `overview`·`read_cited` 출력).
    허용된 도구는 osk MCP뿐이므로 거기 있는 것은 이 검토가 이미 받은 osk 출력이다."""
    if not isinstance(conversation_id, str) or not _CONVERSATION_ID.fullmatch(conversation_id):
        return False
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        candidate = Path(raw)
        if not candidate.is_absolute() or candidate.is_symlink():
            return False
        steps = (Path.home() / ".gemini" / "antigravity-cli" / "brain" / conversation_id
                 / ".system_generated" / "steps").resolve()
        target = candidate.resolve()
    except (OSError, ValueError):
        return False
    return (target.parent.parent == steps and bool(_STEP.fullmatch(target.parent.name))
            and target.name == "output.txt")


def decide(payload: object) -> dict:
    """`PreToolUse` stdin JSON을 판정한다. 형식이 깨졌거나 허용 목록 밖이면 무조건 거부한다."""
    if not isinstance(payload, dict):
        return {"decision": "deny", "reason": DENY_REASON}
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": DENY_REASON}
    name = tool_call.get("name")
    args = tool_call.get("args")
    if not isinstance(name, str) or not name or (args is not None and not isinstance(args, dict)):
        return {"decision": "deny", "reason": DENY_REASON}
    args = args or {}
    if name == "call_mcp_tool" and args.get("ServerName") == MCP_NAME and args.get("ToolName") in OSK_MCP_TOOLS:
        return {"decision": "auto_approve"}
    if name in _EAGER_TOOLS:
        return {"decision": "auto_approve"}
    if name == "read_file" and (is_osk_schema_path(args.get("Path"))
                                or is_own_step_output(args.get("Path"), payload.get("conversationId"))):
        return {"decision": "auto_approve"}
    return {"decision": "deny", "reason": DENY_REASON}


def main() -> int:
    try:
        raw = sys.stdin.buffer.read()       # UTF-8. 텍스트로 읽으면 기기의 코드페이지를 탄다
        payload = json.loads(raw) if raw.strip() else None
    except (OSError, ValueError):
        payload = None
    sys.stdout.write(json.dumps(decide(payload), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
