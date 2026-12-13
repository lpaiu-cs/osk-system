"""기기 로컬 fork 차단 상태. MCP 조회는 실행 기록이나 도구 출력을 열지 않는다."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import harness
from .vault import Vault


def containment_path(vault: Vault) -> Path:
    return vault.root / ".osk/fork-containment.json"


def entries(vault: Vault) -> dict[str, dict]:
    path = containment_path(vault)
    if not path.exists():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        state = None
    out = {}
    for host in harness.fork_names():
        if isinstance(state, dict) and host not in state:
            continue
        item = state.get(host) if isinstance(state, dict) else None
        out[host] = (item if isinstance(item, dict) and item.get("reason") else
                     {"reason": f"{host} fork containment state is unreadable; use in-session review"})
    return out


def containment_breach(vault: Vault, harness: str) -> dict | None:
    return entries(vault).get(harness)


def surface(vault: Vault) -> dict | None:
    if os.environ.get("OSK_GROWTH_WORKER") == "1":
        return None
    blocked = list(entries(vault))
    if blocked:
        return {"blocked": blocked, "how": "A security block stopped background reviews. Check fork containment in doctor."}
    return None
