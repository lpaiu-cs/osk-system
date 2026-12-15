"""Explicit developer opt-in and short-lived diagnostics, local to one device and vault."""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

from . import conversation_state, core
from .vault import Vault

RETENTION_DAYS = 30


def _path(vault: Vault, name: str) -> Path:
    # Same device boundary as the review cursors, including linked worktrees.
    key = hashlib.sha256(str(vault.root.resolve()).encode()).hexdigest()[:16]
    return core.local_lock_path(f"osk-developer-{name}-{key}.lock", vault.root).with_suffix(".json")


def _settings(vault: Vault) -> dict:
    try:
        data = json.loads(_path(vault, "edition").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"since": 0, "excluded": []}
    if (not isinstance(data, dict) or type(data.get("since")) not in (float, int)
            or not 0 <= data["since"] < math.inf or not isinstance(data.get("excluded"), list)
            or not all(isinstance(key, str) for key in data["excluded"])):
        raise ValueError("Invalid local developer settings")
    return data


def _status(data: dict) -> dict:
    return {"edition": "developer" if data["since"] else "standard", "since": data["since"] or None,
            "retention_days": RETENTION_DAYS, "excluded": len(data["excluded"])}


def status(vault: Vault) -> dict:
    return _status(_settings(vault))


def _save(vault: Vault, data: dict) -> dict:
    core.atomic_write(_path(vault, "edition"), json.dumps(data).encode())
    return _status(data)


def configure(vault: Vault, enabled: bool) -> dict:
    with core.device_lock(vault):
        data = _settings(vault)
        if bool(data["since"]) == enabled:
            return _status(data)
        data["since"] = time.time() if enabled else 0
        return _save(vault, data)


def enabled_for(vault: Vault, s: dict, *, enrolling: bool = False) -> bool:
    started = s.get("native_started_at")
    if s.get("excluded") or not started and not enrolling:
        return False
    try:
        data = _settings(vault)
        return (data["since"] > 0 and (enrolling or data["since"] < started <= time.time())
                and conversation_state.conversation_key(vault, s["harness"], s["conversation_id"])
                not in data["excluded"])
    except (OSError, ValueError, TypeError, RecursionError):
        return False


def records(vault: Vault) -> list[dict]:
    """Under the device/mutation lock. Expire on access, even if collection is off."""
    try:
        rows = json.loads(_path(vault, "reviews").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    cutoff = time.time() - RETENTION_DAYS * 86400
    kept = [row for row in rows if row["at"] > cutoff]
    if len(kept) != len(rows):
        save_records(vault, kept)
    return kept


def save_records(vault: Vault, rows: list[dict]) -> None:
    path = _path(vault, "reviews")
    if rows:
        core.atomic_write(path, json.dumps(rows, separators=(",", ":")).encode())
    else:
        path.unlink(missing_ok=True)


def exclude(vault: Vault, harness: str, conversation_id: str) -> dict:
    key = conversation_state.conversation_key(vault, harness, conversation_id)
    with core.device_lock(vault):
        data = _settings(vault)
        if key not in data["excluded"]:
            data["excluded"].append(key)
            _save(vault, data)
        rows = records(vault)
        kept = [row for row in rows if row["chat"] != key]
        save_records(vault, kept)
        return {"excluded": True, "deleted": len(rows) - len(kept)}


def delete(vault: Vault) -> dict:
    """Move the enrollment boundary first so outstanding reviews cannot repopulate a purge."""
    with core.device_lock(vault):
        data = _settings(vault)
        if data["since"]:
            data["since"] = time.time()
            _save(vault, data)
        save_records(vault, [])
        return {**_status(data), "deleted": True}
