"""A separate growth assignment to interpret changes across Person notes."""
from __future__ import annotations

import json

from . import (core, distillation, distillation_store, graph, growth_ledger,
               person_review, prose)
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

PORTRAIT_FORM = """
Keep one note for the user to read about themselves, titled "{title}".
Write a personal profile for the user in their language.
Start the body with a single Markdown blockquote.
In English, use the following line exactly.
In other languages, translate the text and keep the leading "> " marker.

> This profile is based on what AI has inferred from your conversations and records. It may be inaccurate.

After a blank line, address the person directly. Begin with "You are" or its
equivalent in the user's language. Use natural, polite declarative sentences.
Omit the subject when it is clear.
Begin with what is well established about who they are and their present circumstances.
Include age, gender or nationality only when the records establish them. Never fill
a biographical slot by guessing from a name, language or circumstances. Omit unknowns.

Describe what they are like, what they enjoy or dislike, what they want and how they
tend to make choices, work and relate to others. Give space to life beyond work.
Choose what is distinctive. Keep unrelated traits independent. When the pattern
changes with the situation, say what the person does or wants in each condition.
Keep qualifications close to the claim when they matter. The opening caveat does
not justify speculation or a diagnosis.

Put the conclusion in this profile. Keep the episodes, quotations, reasoning,
supporting evidence and counterexamples in the relevant individual notes.
Link the sources through the note's metadata. Keep the prose free of evidence
commentary, inline citations, project recaps, anecdotes and the writer's reactions.
When a passage only explains how you reached a judgment, remove it from this page.
Check each interpretation against contrary cases. Respect the person's stated reasons.
Narrow claims that overstate consistency, virtues or faults. Do not invent balance.

Write connected paragraphs without headings, lists, praise or advice.
Aim for about 2,000 characters at most. Stop sooner if the profile is complete.
Read the full profile before saving, including after a local edit. Check that each
paragraph tells the reader something about themselves and that the account still
makes sense without seeing the source material. Keep it together in one note.
"""

PORTRAIT_ROLE = PORTRAIT_FORM + """If it is missing, read widely before writing: overview lists the projects and
search finds what the user chose there and what they wrote themselves. Create it beside the statute.
Later, revise only what you now see differently.
Never build another note on it. Go back to the notes behind it.
"""

# A recheck starts from the changed source and the statute, neither of which describes this note.
PORTRAIT_RECHECK = PORTRAIT_FORM + """When you recheck "{title}", read all of it.
Change only what its source no longer supports and let it still read as one profile.
The statute asks for one interpretation per note. That does not apply here.
"""

PACKET = ('Include "person":[{"key":"<person job key>","outcome":"preserved|no_value|deferred",'
          '"reason":"<decision and limits>","targets":[{"key":"<job key>:<suffix>"}]}] in osk_reviews. '
          'List all completed distill keys for preserved. Omit targets for no_value or deferred. ')


def guidance(vault: Vault) -> str:
    law = person_review.law_path(vault)
    return (ROLE + PORTRAIT_ROLE.format(title=person_review.portrait_title(vault)) + f'Use read_node("{law.stem}") for the statute and person_brief. '
            'Follow changes and hub summaries to relevant passages. read_node shows main prose. '
            'For detail use observations_view as view, view="full", or read_cited(node=...).\n'
            f'In {vault.person}/{law.parent.name} use update_node(old_text, new_text) or create_node '
            'for an independent claim. Every write needs distill={"key":"<job key>:<suffix>",'
            '"sources":["<other note ID from read_node>",...]}. This links the evidence. '
            "Project notes and the user's own notes, such as diaries and decisions, count as sources too. "
            'search finds them. If their folder has a -law note, read it first and follow it. '
            'Skip evidence lists. Outside the portrait, write only the new inference, why it fits and its limits. '
            "Mention a case only if it changes the interpretation. Say who chose what. "
            'Reuse valid previous_distillations. Use no_value for no change or deferred if blocked.\n')


def _digest(value) -> str:
    return core.sha256_bytes(json.dumps(value, sort_keys=True).encode()).split(":")[-1]


def _state(idx, node, turns: dict) -> dict:
    evidence = []
    for ref, turn in turns.items():
        hashes = turn["hashes"]
        evidence.extend((ref, h) for h in hashes)
        if len(hashes) > 1:
            # A correction can restore an earlier version. Consult the saved round
            # only to distinguish versions already cited at this coordinate.
            try:
                current = distillation_store.resolve_source(idx.vault, ref, idx)["hash"]
            except (OSError, ValueError):
                continue
            if current in hashes:
                evidence.append((ref, current, "current"))
    return {"text": prose.main_prose_digest(node.body), "evidence": _digest(sorted(evidence))}


def _reviewed(rows: list[dict]) -> tuple[dict, dict]:
    seen, reviewed_at = {}, {}
    for row in rows:
        if row["kind"] == "person_review" and row["outcome"] in ("preserved", "no_value"):
            seen.update(row["seen"])
            reviewed_at.update(dict.fromkeys(row["seen"], row["rid"]))
    return seen, reviewed_at


def pending(vault: Vault, idx: graph.Index, rows: list[dict], *, requested: bool = False) -> list[dict]:
    if not person_review.active_profile(vault):
        return []
    seen, reviewed_at = _reviewed(rows)
    changes, earlier = [], []
    observations = list(person_review.observations(idx))
    if not requested and len(observations) == 1 and len(observations[0][1]) < 2 and not seen:
        return []
    for node, turns in observations:
        before = seen.get(node.id)
        state = _state(idx, node, turns)
        if not before and person_review.is_inference(node, turns):
            continue
        item = {"id": node.id, "title": node.path.stem, "summary": node.meta["summary"],
                "change": "new" if not before else "revised"}
        when = str(node.meta["updated"]).replace(" ", "T", 1)[:16]
        if before == state:
            if requested:
                earlier.append((when, node.id, state, dict(item, change="revisit")))
            continue
        if turns and (not before or state["evidence"] != before["evidence"]):
            latest = max(turns, key=lambda ref: turns[ref]["event"]["at"] or "")
            event = turns[latest]["event"]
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
    if not person_review.active_profile(vault):
        raise ValueError("Person review is no longer enabled")
    seen = dict(job["snapshot"])
    targets = {}
    for target in review.get("targets", []):
        key = target["key"]
        if not key.startswith(job["key"] + ":"):
            raise ValueError("unrelated Person distillation")
        proof = distillation.status_locked(vault, key)
        if proof["status"] != "complete":
            raise ValueError(proof["reason"])
        output = proof["target"]
        targets.setdefault(output["id"], set()).add(output["hash"])
    if targets:
        prior, _ = _reviewed(growth_ledger.ledger_records(vault))
        idx = graph.Index(vault)
        for nid, hashes in targets.items():
            # Synthesis writes interpretations, not new turns. Only acknowledge its own revision.
            state = dict(seen.get(nid) or prior.get(nid) or {"text": None, "evidence": _digest([])})
            path = idx.by_id[nid][0]
            if core.sha256_file(path) in hashes:
                state["text"] = prose.main_prose_digest(idx.node(path).body)
            seen[nid] = state
    core.ledger_append(growth_ledger.ledger_path(vault), {
        **review, "kind": "person_review", "manifest": manifest, "seen": seen})


def status(rows: list[dict], key: str) -> dict:
    last = growth_ledger.latest_report(rows, key, "key")
    outcome = last["outcome"] if last else "pending"
    return {"status": "complete" if outcome in ("preserved", "no_value") else "pending", "outcome": outcome}
