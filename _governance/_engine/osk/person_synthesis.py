"""A separate growth assignment to interpret changes across Person notes."""
from __future__ import annotations

import json

from . import (contract, core, distillation, distillation_store, graph, growth_ledger,
               person_review, prose, provenance)
from .vault import Vault


ROLE = """What have you learned about this person?
Look across their experiences, even in unrelated areas.
What might explain their choices? What do they really want,
and what could we anticipate or do for them next time?

Explore with search_person. Pursue promising ideas,
consider alternatives, and revisit earlier interpretations.
Keep useful hypotheses even when tentative.
Preserve observations when your understanding changes.
"""

PACKET = ('Include "person":[{"key":"<person job key>","outcome":"preserved|no_value|deferred",'
          '"reason":"<decision and limits>","targets":[{"key":"<job key>:<suffix>"}]}] in osk_reviews. '
          'List all completed distill keys for preserved. Omit targets for no_value or deferred. ')


def guidance(vault: Vault) -> str:
    law = person_review.law_path(vault)
    return (ROLE + f'Use read_node("{law.stem}") for the statute and person_brief. '
            'Start from changes. Open relevant notes with read_node, including earlier ones you find. '
            'Use read_cited(node=...) for original context when needed.\n'
            f'Write in {vault.person}/{law.parent.name}. Update the affected passage with '
            'update_node(old_text, new_text) or create_node for an independent claim. '
            'Distinguish what the user chose from what you infer. '
            'Use distill={"key":"<person job key>:<unique suffix>","sources":'
            '[{"ref":"<supporting note id>","hash":"<its read_node hash>"}]}. '
            'Cite only other notes supporting this claim. The engine links them. '
            'Reuse valid previous_distillations. If nothing useful changes, no_value is fine. '
            'If blocked, defer.\n')


def _digest(value) -> str:
    return core.sha256_bytes(json.dumps(value, sort_keys=True).encode()).split(":")[-1]


def _observations(idx: graph.Index):
    events = provenance.index_events(provenance.read_rows(idx.vault))
    for path in person_review.paths(idx):
        node = idx.node(path)
        if contract.validate(node):
            continue
        # A second ledger event for the very same turn isn't a second experience.
        turns = {}
        for event in events.get(node.id, ()):
            if event["status"] == "active":
                for source in event["sources"]:
                    if "#" in source["ref"]:
                        turns.setdefault(source["ref"], event)
        yield node, turns


def _state(node, turns: dict) -> dict:
    return {"text": prose.main_prose_digest(node.body), "evidence": _digest(sorted(turns))}


def pending(vault: Vault, idx: graph.Index, rows: list[dict], *, requested: bool = False) -> list[dict]:
    if person_review.law_path(vault).parent.name != person_review.PROFILE or not person_review.active_law(vault):
        return []
    seen, reviewed_at = {}, {}
    for row in rows:
        if row["kind"] == "person_review" and row["outcome"] in ("preserved", "no_value"):
            seen.update(row["seen"])
            reviewed_at.update(dict.fromkeys(row["seen"], row["rid"]))
    changes, earlier = [], []
    observations = list(_observations(idx))
    if not requested and len(observations) == 1 and len(observations[0][1]) < 2 and not seen:
        return []
    for node, turns in observations:
        before = seen.get(node.id)
        state = _state(node, turns)
        if not before and not turns and node.meta.get("derived-from"):
            continue
        item = {"id": node.id, "title": node.path.stem, "summary": node.meta["summary"],
                "change": "new" if not before else "revised"}
        latest = max(turns, key=lambda ref: turns[ref]["at"] or "", default=None)
        when = str(node.meta["updated"]).replace(" ", "T", 1)[:16]
        if before == state:
            if requested:
                earlier.append((when, node.id, state, dict(item, change="revisit")))
            continue
        if latest and (not before or state["evidence"] != before["evidence"]):
            event = turns[latest]
            when = max(when, event["at"] or "")
            item["latest_citation"] = latest
            if event.get("covered_by"):
                item.update(change="additional citation", passage=event["covered_by"])
        changes.append((when, node.id, state, item))
    changes = changes or earlier
    if not changes:
        return []
    # Limit the starting directory, not what can be found or cited.
    batch = sorted(changes, reverse=True)[:10]
    snapshot = {nid: state for _, nid, state, _ in batch}
    # The same text may return after a correction. A prior ACK must not close that new review.
    prior = {nid: reviewed_at[nid] for nid in snapshot if nid in reviewed_at}
    key = person_review.SYNTHESIS + _digest([snapshot, prior] if prior else snapshot)[:24]
    job = {"key": key, "snapshot": snapshot, "changes": [item for _, _, _, item in batch]}
    if any(j["key"] == key for row in rows for j in row.get("person_jobs", [])):
        job["previous_distillations"] = [
            {"key": j["key"], "title": j["target"]["name"],
             "status": distillation.status_locked(vault, j["key"])["status"]}
            for _, j in distillation_store.iter_jobs(vault) if j["key"].startswith(key + ":")]
    return [job]


def record(vault: Vault, manifest: str, job: dict, review: dict) -> None:
    """Under the writer lock. Verify ordinary distillations before advancing the input."""
    if not person_review.active_law(vault) or person_review.law_path(vault).parent.name != person_review.PROFILE:
        raise ValueError("Person review is no longer enabled")
    seen = dict(job["snapshot"])
    targets = set()
    for target in review.get("targets", []):
        key = target["key"]
        if not key.startswith(job["key"] + ":"):
            raise ValueError("unrelated Person distillation")
        proof = distillation.status_locked(vault, key)
        if proof["status"] != "complete":
            raise ValueError(proof["reason"])
        targets.add(proof["target"]["id"])
    if targets:
        for node, turns in _observations(graph.Index(vault)):
            if node.id in targets:
                # Our own interpretation is not a new observation.
                seen[node.id] = _state(node, turns)
    core.ledger_append(growth_ledger.ledger_path(vault), {
        **review, "kind": "person_review", "manifest": manifest, "seen": seen})


def status(rows: list[dict], key: str) -> dict:
    last = growth_ledger.latest_report(rows, key, "key")
    outcome = last["outcome"] if last else "pending"
    return {"status": "complete" if outcome in ("preserved", "no_value") else "pending", "outcome": outcome}
