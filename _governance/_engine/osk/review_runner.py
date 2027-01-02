"""One designated checkout performs shared reviews. Never elect by device clocks.
Without a designation every checkout reviews for itself, as a single device always has."""
from __future__ import annotations

import re
from uuid import uuid4

from . import core
from .vault import Vault


def _valid(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value))


def identity(vault: Vault, *, create=False) -> str | None:
    path = vault.root / ".osk" / "runner-id"
    if not path.exists():
        if not create:
            return None
        core.atomic_write(path, uuid4().hex.encode("ascii"))
    value = core.read_shared(path).strip()
    if not _valid(value):
        raise ValueError("Invalid local review runner ID")
    return value


def ledger(vault: Vault):
    return vault.ledger / "review_owner.jsonl"


def designate(vault: Vault):
    """Follows every designation known here, so it also settles two that did not know each other."""
    return core.ledger_append(ledger(vault), {"kind": "grant", "target": identity(vault, create=True)})


def _read(vault: Vault) -> dict:
    local = identity(vault)
    path = ledger(vault)
    rows = core.ledger_read(path)
    if damage := core.ledger_damage(rows, path):
        raise ValueError(damage[0])
    grants = core.causal_maxima(rows, "grant", field="kind")
    owner = grants[0].get("target") if len(grants) == 1 else None
    if not grants:
        role = "unassigned"
    elif len(grants) > 1:
        role = "conflict"
    elif not _valid(owner):
        raise ValueError("Invalid shared review runner ID")
    else:
        role = "owner" if owner == local else "secondary"
    return {"role": role, "shared": role in ("owner", "unassigned"), "runner_id": local, "owner_id": owner}


def status(vault: Vault) -> dict:
    try:
        return _read(vault)
    except (ValueError, OSError) as exc:
        return {"role": "unavailable", "shared": False, "runner_id": None, "owner_id": None, "error": str(exc)}


def shared(vault: Vault) -> bool:
    """Does this checkout run the reviews that the whole vault shares?"""
    return status(vault)["shared"]


def require_shared(vault: Vault):
    runner = status(vault)
    if not runner["shared"]:
        raise ValueError(f"Shared review needs the designated runner ({runner['owner_id'] or runner['role']}). "
                         "Check `runner` in growth status.")
