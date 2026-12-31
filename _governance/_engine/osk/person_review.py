"""The current profile statute, eligible reviews and navigation."""
from __future__ import annotations

import logging
from pathlib import Path

from . import contract, conversation_state, core, graph, growth_ledger, naming, placement, prose, provenance
from .vault import Vault

PROFILE = "User Profile"
OLD_PROFILE = "사용자상"
PROFILES = (OLD_PROFILE, PROFILE)
# The user reads this one. A fixed title lets each review find it instead of writing another.
PORTRAIT = "About Me"
PORTRAIT_MARKED = PORTRAIT + " (osk)"
SYNTHESIS = "person-synthesis-"
ORGANIZATION = "organization:person:"
FACET = "선호"
LAW = FACET + "-law"
DECLARATION = "활성 선언 · 사용자상 검토"
SINCE = "검토 시작 · "
EN_DECLARATION = "Active · Profile review"
START_MARKERS = {DECLARATION: SINCE, EN_DECLARATION: "Review start · "}
ENV = "OSK_PERSON_REVIEW"
REFS_ENV = "OSK_PERSON_REFS"
RECHECKS_ENV = "OSK_PERSON_RECHECKS"


def legacy_review(vault: Vault) -> bool:
    """A stopped review can lack its declaration. Require a clear ordinary statute to release it."""
    path = vault.root / vault.person / FACET / (LAW + ".md")
    if not path.exists():
        return False
    if core.resolve_in_root(vault, path) != path:
        return True
    try:
        law = contract.parse(path)
    except (OSError, ValueError):
        return True
    first = declaration(path, law.body).partition("\n")[0].strip()
    return first not in ("활성 선언 · 선호", "일반 선호") or bool(contract.validate(law))


def law_path(vault: Vault) -> Path:
    root = vault.root / vault.person
    # Choose by folder, never by activation or device language. A stopped or
    # unreadable Korean profile must not be superseded by a fresh English one.
    for facet in PROFILES:
        if (root / facet).exists():
            break
    else:
        facet = FACET if legacy_review(vault) else PROFILE
    return root / facet / (facet + "-law.md")


def declaration(path: Path, body: str) -> str:
    """An example in the body is not an activation."""
    return body.strip().removeprefix(f"# {path.stem}\n").lstrip()


def stamp_restart(path: Path, before: str, after: str) -> str:
    """An explicit restart sets a new boundary. Ordinary edits keep the existing one."""
    active = declaration(path, after).partition("\n")[0].strip()
    if active not in START_MARKERS or declaration(path, before).partition("\n")[0].strip() in START_MARKERS:
        return after
    prefix, _, tail = after.partition(active)
    rest = tail.lstrip()
    if rest.startswith(tuple(START_MARKERS.values())):
        rest = rest.partition("\n")[2].lstrip()
    return f"{prefix}{active}\n{START_MARKERS[active]}{core.now_iso()}\n\n{rest}"


def person_note(vault: Vault, path: Path) -> bool:
    """Anything by or about the user, diaries included. Hubs and statutes are not evidence."""
    return (placement.space_of(vault, path)[0] == "person"
            and not placement.is_hub(path) and not path.stem.endswith("-law"))


def profile_note(vault: Vault, path: Path) -> bool:
    kind = placement.space_of(vault, path)
    return (kind[0] == "person" and kind[1] in PROFILES and kind[1] == law_path(vault).parent.name
            and person_note(vault, path))


def portrait(vault: Vault, path: Path) -> bool:
    return path.stem in (PORTRAIT, PORTRAIT_MARKED) and profile_note(vault, path)


def portrait_title(vault: Vault) -> str:
    """Keep the title already in use. Where another note has it, leave that note alone and mark ours."""
    notes = [p for p, _ in placement.iter_nodes(vault)]
    if ours := next((p.stem for p in notes if portrait(vault, p)), None):
        return ours
    key = naming.portable_name_key(PORTRAIT)
    return PORTRAIT_MARKED if any(naming.portable_name_key(p.stem) == key for p in notes) else PORTRAIT


def cites_notes(key: str) -> bool:
    """Synthesis and organization read notes and cite them. Other reviews cite turns."""
    return key.startswith((SYNTHESIS, ORGANIZATION))


def contains(vault: Vault, folder: Path) -> bool:
    root = law_path(vault).parent
    return folder == root or (root.name in PROFILES and folder.is_relative_to(root))


def active_statute(vault: Vault) -> tuple[str, str] | None:
    """The full statute and revision must come from the same read."""
    path = law_path(vault)
    if core.resolve_in_root(vault, path) != path:
        return None
    try:
        data = path.read_bytes()
        law = contract.parse_bytes(path, data)
    except (OSError, ValueError):
        return None
    text = declaration(path, law.body)
    if text.partition("\n")[0].strip() in START_MARKERS and not contract.validate(law):
        return law.body, core.sha256_bytes(data)
    return None


def active_law(vault: Vault) -> str | None:
    statute = active_statute(vault)
    return statute[1] if statute else None


def active_profile(vault: Vault) -> bool:
    return law_path(vault).parent.name in PROFILES and bool(active_law(vault))


def observations(idx: graph.Index):
    events = provenance.index_events(provenance.read_rows(idx.vault))
    for path in paths(idx):
        node = idx.node(path)
        if contract.validate(node):
            continue
        # A union merge can interleave citations of different versions of one turn.
        turns = {}
        active = (e for e in events.get(node.id, ()) if e["status"] == "active")
        for event in sorted(active, key=lambda e: (e["at"] or "", e["event_id"])):
            for source in event["sources"]:
                if "#" not in source["ref"]:
                    continue
                turn = turns.setdefault(source["ref"], {"hashes": set()})
                if source["hash"] not in turn["hashes"]:
                    turn["hashes"].add(source["hash"])
                    turn["event"] = event
        yield node, turns


def is_inference(node: contract.Node, turns: dict) -> bool:
    return not turns and bool(node.meta.get("derived-from"))


def review_records(vault: Vault, idx: graph.Index) -> set[Path]:
    """Both profile generations, including stopped reviews. Ordinary 선호 notes stay separate."""
    legacy = vault.root / vault.person / FACET
    has_legacy = legacy_review(vault)
    if not has_legacy and not any((vault.root / vault.person / name).is_dir() for name in PROFILES):
        return set()
    records = {p for p, kind in idx.names.values() if kind[0] == "person" and kind[1] in PROFILES}
    if has_legacy:
        records.update(p for p, kind in idx.names.values() if kind[0] == "person" and p.parent == legacy)
    return records


def review_only(vault: Vault, idx: graph.Index) -> set[Path]:
    """Keep observations and navigation out of general retrieval, including subfolders."""
    hidden = review_records(vault, idx)
    if hidden and active_profile(vault):
        try:
            visible = {n.path for n, turns in observations(idx) if is_inference(n, turns)}
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Skipping profile in search (%s)", exc)
        else:
            hidden -= visible
    return hidden


def reviewable(job: dict) -> bool:
    return bool(job.get("pending_refs") and conversation_state.review_sources_ready(job))


def conversation_job(planned: dict) -> dict | None:
    jobs = planned.get("scope_jobs", [])
    if len(jobs) == 1 and not any(planned.get(q) for q in growth_ledger.QUEUES if q != "scope_jobs"):
        job = jobs[0]
        if reviewable(job):
            return job
    return None


def job_key(vault: Vault, planned: dict) -> str:
    """Only a single eligible job gets Person tools."""
    queues = [q for q in growth_ledger.QUEUES if planned.get(q)]
    if len(queues) != 1 or len(planned[queues[0]]) != 1:
        return ""
    queue = queues[0]
    job = planned[queue][0]
    if queue == "person_jobs" or (queue == "organization_jobs" and job["key"].startswith(ORGANIZATION)):
        return job["key"] if active_profile(vault) else ""
    return job["key"] if conversation_job(planned) and active_law(vault) else ""


def organization_guidance(vault: Vault) -> str:
    statute = law_path(vault)
    return (
        f'Use read_node("{statute.stem}") first. Organize only {vault.person}/{statute.parent.name}. '
        'Identify independently correctable claims before search_person. Read matching passages. '
        'Keep one interpretation per note. Aim for at most 500 characters of explanation. '
        f'"{portrait_title(vault)}" is the exception. Keep it whole, beside the statute and first in the main hub. '
        'For a split, carry the relevant original sources from read_cited(node=...) to the destination. '
        'Use distill={"key":"<organization job key>:<suffix>","sources":["<round_ref or read note ID>",...]}. '
        'Use plain update_node for local edits and hub links.\n'
    )


def guidance(vault: Vault) -> str:
    statute = law_path(vault)
    return (
        "Person review. Read the conversation once. Decide separately for the project and the person. "
        "Notice small facts and habits. What did the user add, correct or still need after a reply? "
        "Keep one-off facts about the user even when no pattern is clear.\n"
        "Before searching, identify independent claims. Which would you revise together if the user corrected you?\n"
        f'Read the full statute and person_brief via read_node("{statute.stem}"). Honor exclusions. '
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
    if folder.name in PROFILES:
        return [p for p, kind in idx.names.values() if kind == ("person", folder.name)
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
