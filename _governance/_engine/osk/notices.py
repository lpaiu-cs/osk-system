"""화면이 있는 호스트와 전달 확인이 필요한 호스트의 기기별 알림."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import conversation_state, core
from .vault import Vault

_CHAT_RECEIPTS = 64  # Bound per-app deduplication without retaining chat IDs.

WARNING = "- [OSK warning] "
INFO = "- [OSK info] "
REVIEW = "- [OSK review] "
CAPTURE = WARNING + "Some replies in this chat may be missing. You can continue. Ask “Check OSK tracking in this chat”."
CAPTURE_KO = "- [OSK 경고] 이 대화의 일부 답변이 저장되지 않았을 수 있습니다. 대화를 지우지 말고 “이 대화 추적을 점검해 줘”라고 요청하세요."


def relay(items: list[str], language: str | None) -> str:
    """One instruction per hook. Only the first line of each notice is for the user."""
    target = {"en": "English", "ko": "Korean"}.get(language, "the user's language")
    unique = dict.fromkeys(items)
    ordered = [item for level in (WARNING, REVIEW, INFO) for item in unique if item.startswith(level)]
    return f"Relay once in {target}. Keep facts, layout and literals.\n" + "\n".join(ordered)


def _path(vault: Vault) -> Path:
    key = hashlib.sha256(str(vault.root).encode()).hexdigest()[:16]
    return core.local_lock_path(f"osk-notices-{key}.json", vault.root).with_suffix(".json")


def _read(vault: Vault) -> dict:
    try:
        data = json.loads(_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def token(kind: str, identity) -> str:
    return kind + ":" + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]


def mark(vault: Vault, said: str) -> bool:
    """화면 출력에 성공했거나 에이전트가 전한 표만 적는다. 쓰지 못하면 다음에 다시 알린다."""
    try:
        with conversation_state.locked_path(_path(vault)) as path:
            data = _read(vault)
            key = said.rpartition(":")[0]
            data.pop(key, None)
            data[key] = said
            if key.startswith(("activation:", "folder:")) and key.count(":") == 2:
                prefix = key.rpartition(":")[0] + ":"
                for old in [k for k in data if k.startswith(prefix)][:-_CHAT_RECEIPTS]:
                    del data[old]
            core.atomic_write(path, json.dumps(data).encode())
        return True
    except OSError:
        return False


def delivered(vault: Vault, said: str) -> bool:
    return _read(vault).get(said.rpartition(":")[0]) == said


def folder_offer(ident: tuple[str, str]) -> str:
    return token("folder:" + ident[0], ident[1]) + ":offered"


def render(vault: Vault, screen: bool, said: str, message: str, *, confirm: bool = True) -> tuple[str, str, str]:
    """(모델 문맥, 화면, 화면 출력에 성공한 뒤 기록할 표)."""
    if not message or delivered(vault, said):
        return "", "", ""
    if screen:
        return "", message, said
    if not confirm:
        return message, "", ""
    cmd = core.cli_command(vault, "doctor", "--told", said)
    return f"{message}\nAfter relaying this warning, record delivery with `{cmd}`.", "", ""


def blocked(items: list[dict]) -> tuple[str, str]:
    identity = [(i["harness"], i["at"], i["basis"]) for i in items]
    if not items:
        return "", ""
    names = ", ".join(i["harness"] for i in items)
    clean = ", ".join(i["harness"] for i in items if i["basis"] == "clean")
    fix = f" Recheck passed for {clean}. Ask to restore background review." if clean else ""
    return token("containment", identity), (
        WARNING + f"Background review is blocked for {names} for safety.{fix} Ask “Check OSK background review”.")
