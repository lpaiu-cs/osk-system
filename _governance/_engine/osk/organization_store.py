"""Checkout-local organization receipts. Callers hold the vault mutation lock for writes."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path

from . import core, graph, nodefile, topology
from .vault import Vault


def state_path(vault: Vault) -> Path:
    # Worktrees share the mutation lock, but selections belong to this checkout.
    root = os.path.normcase(str(vault.root.resolve()))
    key = hashlib.sha256(root.encode()).hexdigest()[:16]
    return core.local_lock_path(f"osk-organization-{key}.json", vault.root)


def _empty() -> dict:
    return {"version": 2, "plans": {}, "assignments": {}, "coverage": {}, "handoff": {},
            "intentional": [], "locations": {}, "moves": {}, "reviewed_bindings": {}}


def _upgrade(vault: Vault, old: dict) -> dict:
    """No synthetic tickets. A preview converts in memory only."""
    state = _empty()
    state["moves"] = old.get("moves", {})
    for job in sorted(old["plans"].values(), key=lambda j: j.get("last_attempt", "")):
        scope, key = job["scope"], job["key"]
        last = old["reviews"].get(scope, {})
        outcome = last.get("outcome") if last.get("key") == key else None
        state["plans"][scope] = dict(key=key, last_attempt=job.get("last_attempt", ""),
                                     closed=outcome == "complete",
                                     memos=[last["reason"]] if outcome == "deferred" else [])
        state["locations"].update({n["id"]: scope for n in job["nodes"]})
    for rows in old.get("coverage", {}).values():
        for unit, row in rows.items():
            prior = state["coverage"].get(unit)
            if not prior or row["at"] < prior["at"]:
                state["coverage"][unit] = row
    for rows in old.get("handoff", {}).values():
        for unit, at in rows.items():
            if unit not in state["coverage"]:
                state["handoff"][unit] = min(at, state["handoff"].get(unit, at))
    idx = graph.Index(vault)
    for review in old["reviews"].values():
        for link in review.get("intentional", []):
            hit = idx.by_id.get(link["id"])
            if hit:
                for ref in topology.reference_review(vault, idx.node(hit[0]), idx):
                    if ref["relation"] == "Link" and ref["ref"] == link["ref"]:
                        state["intentional"].append(dict(link, resolution=ref["resolution"]))
    return state


def load_state(vault: Vault) -> dict:
    path = state_path(vault)
    if not path.exists():
        return _empty()
    state = json.loads(core.read_shared(path))
    if not isinstance(state, dict):
        raise ValueError("organization state is damaged; pending")
    if state.get("version") == 1 and all(isinstance(state.get(k), dict) for k in ("plans", "reviews")):
        return _upgrade(vault, state)
    if state.get("version") != 2 or not _empty().keys() <= state.keys():
        raise ValueError("organization state is damaged; pending")
    return state


def save(vault: Vault, state: dict) -> None:
    nodefile.write_file(state_path(vault), json.dumps(state, ensure_ascii=False, sort_keys=True).encode())


@contextmanager
def removing(vault: Vault, ident: str):
    """Remove tracking before the final trash move and restore it if removal fails."""
    before = forget(vault, {ident})
    try:
        yield
    except Exception:
        if before is not None:
            save(vault, before)
        raise


def forget(vault: Vault, removed: set[str]) -> dict | None:
    """Drop only the removed IDs. Return the prior state for a fallible trash move."""
    if not removed or not state_path(vault).exists():
        return None
    before = load_state(vault)
    state = dict(before, moves={}, locations={k: v for k, v in before["locations"].items() if k not in removed})
    for bucket in ("coverage", "handoff"):
        state[bucket] = {u: v for u, v in state[bucket].items() if u.split(":", 1)[0] not in removed}
    state["intentional"] = [i for i in state["intentional"] if i["id"] not in removed]
    for key, move in before["moves"].items():
        kept = [i for i in move["items"] if i["id"] not in removed]
        if kept:
            state["moves"][key] = dict(move, items=kept)
    save(vault, state)
    return before
