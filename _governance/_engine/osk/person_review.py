"""Navigation and opt-in for reviews of the user's profile. All edits use ordinary MCP tools."""
from __future__ import annotations

import logging
from pathlib import Path

from . import contract, core, graph, growth_ledger, placement, prose, provenance
from .vault import Vault

PROFILE = "사용자상"
SYNTHESIS = "person-synthesis-"
ORGANIZATION = "organization:person:"
FACET = "선호"
LAW = FACET + "-law"
DECLARATION = "활성 선언 · 사용자상 검토"
ENV = "OSK_PERSON_REVIEW"
RECHECKS_ENV = "OSK_PERSON_RECHECKS"


def law_path(vault: Vault) -> Path:
    root = vault.root / vault.person
    # Once the new facet exists, disabling it must not silently reactivate the old one.
    facet = PROFILE if (root / PROFILE).is_dir() else FACET
    return root / facet / (facet + "-law.md")


def profile_note(vault: Vault, path: Path) -> bool:
    return (placement.space_of(vault, path) == ("person", PROFILE)
            and not placement.is_hub(path) and not path.stem.endswith("-law"))


def contains(vault: Vault, folder: Path) -> bool:
    root = law_path(vault).parent
    return folder == root or (root.name == PROFILE and folder.is_relative_to(root))


def active_law(vault: Vault) -> str | None:
    """The first non-title line of the user-confirmed statute opts in. Examples do not."""
    path = law_path(vault)
    if core.resolve_in_root(vault, path) != path:
        return None
    try:
        data = path.read_bytes()
        law = contract.parse_bytes(path, data)
    except (OSError, ValueError):
        return None
    text = law.body.strip().removeprefix(f"# {path.stem}\n").lstrip()
    if text.partition("\n")[0].strip() == DECLARATION and not contract.validate(law):
        return core.sha256_bytes(data)
    return None


def active_profile(vault: Vault) -> bool:
    return law_path(vault).parent.name == PROFILE and bool(active_law(vault))


def observations(idx: graph.Index):
    events = provenance.index_events(provenance.read_rows(idx.vault))
    for path in paths(idx):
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


def is_inference(node: contract.Node, turns: dict) -> bool:
    return not turns and bool(node.meta.get("derived-from"))


def review_only(vault: Vault, idx: graph.Index) -> set[Path]:
    """Keep observations and navigation out of general retrieval, including subfolders.
    A legacy 선호 folder is an ordinary collection unless used for review.
    """
    folder = law_path(vault).parent
    if folder.name == FACET:
        if not active_law(vault):
            return set()
        return {p for p, kind in idx.names.values() if kind[0] == "person" and p.parent == folder}
    hidden = {p for p, kind in idx.names.values() if kind == ("person", PROFILE)}
    if hidden and active_law(vault):
        try:
            visible = {n.path for n, turns in observations(idx) if is_inference(n, turns)}
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Skipping profile in search (%s)", exc)
        else:
            hidden -= visible
    return hidden


def job_key(vault: Vault, planned: dict) -> str:
    """Only a single eligible job gets Person tools."""
    queues = [q for q in growth_ledger.QUEUES if planned.get(q)]
    if len(queues) != 1 or len(planned[queues[0]]) != 1:
        return ""
    queue = queues[0]
    job = planned[queue][0]
    if queue == "person_jobs" or (queue == "organization_jobs" and job["key"].startswith(ORGANIZATION)):
        return job["key"] if active_profile(vault) else ""
    if queue != "scope_jobs":
        return ""
    if not job.get("pending_refs") or job.get("capture_error") or job.get("repair"):
        return ""
    return job["key"] if active_law(vault) else ""


def organization_guidance(vault: Vault) -> str:
    return (
        f'Use read_node("{law_path(vault).stem}") first. Organize only {vault.person}/{PROFILE}. '
        'Identify independently correctable claims before search_person. Read matching passages. '
        'For a split, carry the relevant original sources from read_cited(node=...) to the destination. '
        'Use distill={"key":"<organization job key>:<suffix>","sources":["<round_ref or read profile ID>",...]}. '
        'Use plain update_node for local edits and hub links.\n'
    )


def guidance(vault: Vault) -> str:
    statute = law_path(vault)
    return (
        "Person review. Read the conversation once. Decide separately for the project and the person. "
        "Notice small facts and habits. What did the user add, correct or still need after a reply? "
        "Keep one-off facts about the user even when no pattern is clear.\n"
        "Before searching, identify independent claims. Which would you revise together if the user corrected you?\n"
        f'Read the full statute and person_brief via read_node("{statute.stem}"). '
        f"For {vault.person}/{statute.parent.name} use search_person instead of search. Read relevant passages. "
        "Revisit prior explanations and keep counterexamples.\n"
        "Edit only the affected passage. "
        "Keep independent claims in separate notes. When splitting, preserve context and sources.\n"
        "Keep facts and inferences distinct and say who chose what, even in titles and summaries. "
        "Assistant choices, silence or prompted agreement alone show no preference. "
        "Keep ## Review question only while open. Use Scope's citation, editing and review tools.\n"
    )


def paths(idx: graph.Index) -> list[Path]:
    """Only the approved facet. Its hub and statute are navigation, not hypotheses."""
    folder = law_path(idx.vault).parent
    if folder.name == PROFILE:
        return [p for p, kind in idx.names.values() if kind == ("person", PROFILE)
                and not placement.is_hub(p) and not p.stem.endswith("-law")]
    return [p for p, kind in idx.names.values() if p.parent == folder and kind[0] == "person"
            and not placement.is_hub(p) and p.stem != LAW]


def _question(body: str) -> str:
    text = prose.main_prose(body)
    heads = prose.section_headings(text)
    for i, (at, depth, title) in enumerate(heads):
        if depth == 2 and title == "Review question":
            end = heads[i + 1][0] if i + 1 < len(heads) else len(text)
            return text[at:end].partition("\n")[2].strip()
    return ""


def brief(idx: graph.Index, key: str = "", *, tree: str = "") -> dict:
    """A small directory. Keep each entry intact and leave the bodies for read_node."""
    notes = []
    for path in paths(idx):
        try:
            node = idx.node(path)
        except (OSError, ValueError):
            continue
        if not contract.validate(node):
            notes.append(node)
    notes.sort(key=lambda n: (str(n.meta["updated"]), n.path.stem), reverse=True)
    recent = [{"title": n.path.stem, "summary": str(n.meta["summary"]), "updated": str(n.meta["updated"])}
              for n in notes[:3]]
    questions = []
    for n in notes:
        question = _question(n.body)
        if question and len(question) <= 240:
            questions.append({"title": n.path.stem, "question": question})
            if len(questions) == 3:
                break
    contents = {"count": len(notes)}
    if tree:
        contents["hubs"] = tree
    else:
        # A flat profile has no branches to browse. Rotate older leads per assignment.
        others = sorted(notes[3:], key=lambda n: core.sha256_bytes((key + n.id).encode()))
        contents["titles"] = [n.path.stem for n in (others + notes[:3])[:8]]
    return {"contents": contents, "recent": recent, "open_questions": questions}
