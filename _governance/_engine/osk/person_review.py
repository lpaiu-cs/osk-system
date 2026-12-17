"""Person navigation for one independent conversation review. All edits use ordinary MCP tools."""
from __future__ import annotations

from pathlib import Path

from . import contract, core, graph, growth_ledger, placement, prose
from .vault import Vault

FACET = "선호"
LAW = FACET + "-law"
DECLARATION = "활성 선언 · 사용자상 검토"
ENV = "OSK_PERSON_REVIEW"


def law_path(vault: Vault) -> Path:
    return vault.root / vault.person / FACET / (LAW + ".md")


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
    text = law.body.strip().removeprefix(f"# {LAW}\n").lstrip()
    if text.partition("\n")[0].strip() == DECLARATION and not contract.validate(law):
        return core.sha256_bytes(data)
    return None


def job_key(vault: Vault, planned: dict) -> str:
    """Only a single conversation has a distinct review context."""
    jobs = planned.get("scope_jobs", [])
    if len(jobs) != 1 or any(planned.get(q) for q in growth_ledger.QUEUES if q != "scope_jobs"):
        return ""
    job = jobs[0]
    if not job.get("pending_refs") or job.get("capture_error") or job.get("repair"):
        return ""
    return job["key"] if active_law(vault) else ""


def guidance(vault: Vault) -> str:
    return (
        "Person review: read the conversation once for two independent questions. "
        "What will help this project? What does this tell you about the person, even in routine work? "
        "Read each reply with the user's next words. What did they add, change or still need? "
        "What might they want next time, and under what conditions? Notice small facts, interests and habits too. "
        f'Then read_node("{LAW}") in full for its limits and person_brief. '
        f"For {vault.person}/{FACET}, search_person(query) replaces the pre-create search. Read relevant notes. "
        "Revisit earlier explanations. Distinguish observations from hypotheses and preserve counterexamples. "
        "Assistant choices, silence and prompted agreement alone do not show a preference. "
        "Decide what is worth keeping for each question separately. "
        "Use ## Review question only for a live question and remove it when answered. "
        "Use the same citation, editing and review tools as for Scope.\n"
    )


def paths(idx: graph.Index) -> list[Path]:
    """Only the approved facet. Its hub and statute are navigation, not hypotheses."""
    folder = law_path(idx.vault).parent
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


def brief(idx: graph.Index) -> dict:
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
    return {"contents": {"count": len(notes), "titles": sorted(n.path.stem for n in notes)[:8]},
            "recent": recent, "open_questions": questions}
