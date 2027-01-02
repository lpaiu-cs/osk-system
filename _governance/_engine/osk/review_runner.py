"""One designated checkout performs shared reviews. Never elect by device clocks.
Without a designation every checkout reviews for itself, as a single device always has."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import re
from uuid import uuid4

from . import core, organization
from ._portalock import lock_exclusive
from .vault import Vault


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value))


def identity(vault: Vault, *, create=False) -> str | None:
    path = vault.root / ".osk" / "runner-id"
    if not path.exists():
        if not create:
            return None
        core.atomic_write(path, uuid4().hex.encode("ascii"))
    value = core.read_shared(path).strip()
    if not valid_id(value):
        raise ValueError("Invalid local review runner ID")
    return value


def ledger(vault: Vault):
    return vault.ledger / "review_owner.jsonl"


class Assignment:
    """A single read of the shared designations and the local receipt, under the mutation lock."""
    def __init__(self, vault: Vault, state: dict):
        self.local = identity(vault)
        path = ledger(vault)
        self.rows = core.ledger_read(path)
        damage = core.ledger_damage(self.rows, path)
        if damage:
            raise ValueError(damage[0])
        grants = core.causal_maxima(self.rows, "grant", field="kind")
        self.grant = grants[0] if len(grants) == 1 else None
        if not grants:
            self.role = "unassigned"
        elif not self.grant:
            self.role = "conflict"
        elif not valid_id(self.grant.get("target")):
            raise ValueError("Invalid shared review runner ID")
        elif self.grant["target"] != self.local:
            self.role = "secondary"
        else:
            # A transfer carries progress to import first. A designation made here has none.
            accepted = "snapshot" not in self.grant or state.get("accepted_handoff") == self.grant["rid"]
            self.role = "owner" if accepted else "pending"

    @property
    def shared(self) -> bool:
        return self.role in ("owner", "unassigned")

    def report(self):
        return {"role": self.role, "shared": self.shared, "runner_id": self.local,
                "owner_id": self.grant["target"] if self.grant else None}

    def designate(self, vault, target, snapshot=None):
        record = {"kind": "grant", "target": target}
        if snapshot:
            record["snapshot"] = snapshot
        expected = set(core.heads(self.rows))

        def unchanged(rows):
            if set(core.heads(rows)) != expected:
                return "The designation changed meanwhile. Check growth status and try again."

        return core.ledger_append(ledger(vault), record, expect=unchanged)


def status(vault: Vault) -> dict:
    try:
        return Assignment(vault, organization.load_state(vault)).report()
    except (ValueError, OSError) as exc:
        return {"role": "unavailable", "shared": False, "runner_id": None, "owner_id": None, "error": str(exc)}


def shared(vault: Vault) -> bool:
    """Does this checkout run the reviews that the whole vault shares?"""
    return status(vault)["shared"]


def require_shared(vault: Vault):
    runner = status(vault)
    if not runner["shared"]:
        raise ValueError(f"Shared review needs the designated runner ({runner['owner_id'] or runner['role']}). "
                         "Check growth status or finish the handoff.")


@contextmanager
def paused(vault):
    """Take the same day -> worker -> mutation locks as a daily run, without waiting on a model."""
    with ExitStack() as stack:
        for name in ("osk-growth-day.lock", "osk-growth-run.lock"):
            lock = stack.enter_context(core.local_lock_path(name, vault.root).open("a"))
            try:
                lock_exclusive(lock, blocking=False)
            except OSError as exc:
                raise ValueError("A review is running. Retry the handoff after it finishes.") from exc
        with core.mutation_lock(vault):
            yield
