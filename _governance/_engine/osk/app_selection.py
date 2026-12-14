"""이 기기에서 보관함을 쓰려는 앱. 등록 실패 뒤에도 점검할 대상을 잃지 않는다."""
from __future__ import annotations

import json

from . import core, harness
from .vault import Vault

CODEX_APPS = harness.codex.APPS
NAMES = (*harness.NAMES, *CODEX_APPS)
FILE = ".osk/apps.json"


def host(app: str) -> str:
    return "codex" if app in CODEX_APPS else app


def read(vault: Vault) -> list[str] | None:
    """구버전의 미기록(None)과 모두 해제한 목록([])을 구별한다."""
    path = vault.root / FILE
    try:
        apps = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    if (not isinstance(apps, list) or any(app not in NAMES for app in apps)
            or len(set(apps)) != len(apps) or ("codex" in apps and set(apps).intersection(CODEX_APPS))):
        raise ValueError(f"Invalid app selection in {path}")
    return apps


def updated(current: list[str], selected: list[str], uninstall: bool) -> list[str]:
    if uninstall:
        if any(name in CODEX_APPS for name in selected):
            raise ValueError("Codex CLI and Desktop share a registration. Use --harness codex to remove both.")
        return [app for app in current if host(app) not in selected]
    apps = current.copy()
    for name in selected:
        if name in CODEX_APPS and "codex" in apps:
            apps[apps.index("codex")] = name
        elif name not in apps and not (name == "codex" and set(apps).intersection(CODEX_APPS)):
            apps.append(name)
    return apps


def apply(vault: Vault, before: list[str] | None, after: list[str]) -> None:
    with core.device_lock(vault):
        if read(vault) != before:
            raise ValueError("App selection changed. Re-plan setup.")
        core.atomic_write(vault.root / FILE, (json.dumps(after) + "\n").encode("utf-8"))
