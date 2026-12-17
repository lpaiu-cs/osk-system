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
        "Person review. Read the conversation once. Decide separately for the project and the person. "
        "Notice small facts and habits. What did the user add, correct or still need after a reply? "
        "What might they want next time, and when? An observation can stand alone.\n"
        f'Read the full statute and person_brief via read_node("{LAW}"). '
        f"For {vault.person}/{FACET} use search_person instead of search. Read relevant passages. "
        "Revisit prior explanations and keep counterexamples.\n"
        "Which claims would you revise together if the user corrected you? Edit only the affected passage. "
        "Keep independent claims in separate notes. When splitting, preserve context and sources.\n"
        "Keep facts and inferences distinct and say who chose what, even in titles and summaries. "
        "Assistant choices, silence or prompted agreement alone show no preference. "
        "Keep ## Review question only while open. Use Scope's citation, editing and review tools.\n"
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
