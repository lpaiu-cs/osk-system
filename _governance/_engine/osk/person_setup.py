"""Prepare the default profile only for a real single-conversation review (Bylaws §4)."""
from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
import textwrap

from . import (cluster_gate, contract, conversation_capture, conversation_state, core, display, distillation,
               distillation_store, graph, person_review as person, raw, write)
from .vault import Vault

_INTRO_KO = "사용자의 경험과 선택에 관한 관측과 그로부터 형성한 이해."
_INTRO_EN = "What your experiences and choices suggest about you."
_PENDING = "\n\n<!-- osk:initializing-profile -->"


def default_law(name: str, english: bool) -> str:
    """Render §4(11) from the installed Bylaws. Keep a single source for the statute."""
    bylaws = Path(__file__).resolve().parents[2] / "Bylaws.md"
    body = bylaws.read_text("utf-8").split("\n## §4 ", 1)[-1].partition("\n## ")[0]
    _, heading, text = body.partition("11. **사용자상 검토의 기본 율령**")
    korean, _, translated = text.partition("**Default statute for profile reviews (English)**")
    text = textwrap.dedent(translated if english else korean).strip()
    sections = re.findall(r"^- \*\*(.+?)\*\* — ", text, flags=re.M)
    expected = ["Purpose", "Duties", "Exclusions", "Delegation"] if english else ["성질", "의무", "금지", "등기"]
    if not heading or sections != expected:
        raise ValueError("Cannot read the default profile statute in Bylaws §4(11)")
    text = re.sub(r"\n+- \*\*(.+?)\*\* — ", r"\n\n## \1\n\n", text).replace("\n  ", "\n")
    active = person.EN_DECLARATION if english else person.DECLARATION
    return f"# {name}-law\n\n{active}\n\n{text}\n"


def _eligible_refs(vault: Vault, job: dict, since: str) -> list[str]:
    repair = conversation_state.stored_repair(job)
    if not since and not repair:
        return job["pending_refs"]
    harness, sid = job["harness"], job["conversation_id"]
    state = conversation_state.load_state(vault, conversation_state.state_path(vault, harness, sid), harness, sid)
    if repair:
        # Revisit only evidence the profile actually cited. The original transcript may be gone,
        # and the same review may also have cited other turns for project notes.
        keys = {t["key"] for t in repair.get("targets", []) if person.contains(vault, (vault.root / t["path"]).parent)}
        cited = {raw.canonical_ref(vault, source["ref"])
                 for review in state["reviews"] for receipt in review.get("receipts", [])
                 if receipt.get("key") in keys for source in receipt["sources"]}
        return [ref for ref in repair.get("corrected", []) if ref in cited]
    cutoff = datetime.fromisoformat(since).timestamp()
    source = conversation_capture.locate_transcript(vault, harness, sid,
                                                   state.get("capture_path") or state.get("transcript_path"))
    pending = set(job["pending_refs"])
    ids = {r["ref"]: conversation_state.turn_key(harness, r["id"])
           for r in state["rounds"] if r["ref"] in pending}
    times = conversation_capture.turn_epochs(harness, sid, source, set(ids.values()))
    return [ref for ref, turn in ids.items() if turn in times and times[turn] >= cutoff]


def _unfinished_hub(folder: Path) -> str:
    """Resume only the exact placeholder we wrote, in its original language."""
    hub = folder / (folder.name + ".md")
    if hub.is_file():
        body = contract.parse(hub).body.strip()
        for intro in (_INTRO_KO, _INTRO_EN):
            if body == f"# {folder.name}\n\n{intro}{_PENDING}":
                return intro
    return ""


def _ensure_locked(vault: Vault, law: Path) -> None:
    folder = law.parent
    name = folder.name
    if name not in person.PROFILES:
        return
    space = f"{vault.person}/{name}"
    if core.resolve_in_root(vault, folder) != folder:
        raise ValueError("Profile folder resolves outside its designated location")
    intro = _unfinished_hub(folder)
    if law.exists() and not intro:
        return
    idx = graph.Index(vault)
    if not intro:
        if idx.locate(name) or idx.locate(law.stem):
            raise ValueError("Profile hub or statute title already in use")
        # Bylaws §4(3) supplies the confirmation for this one top-level cluster.
        cluster_gate.new_cluster_gate(vault, space, folder, "Default profile", confirmed=True)
        english = name == person.PROFILE and display.preferences(vault).get("language") != "ko"
        intro = _INTRO_EN if english else _INTRO_KO
        summary = "Your experiences, choices, actions and needs" if english else "사용자의 경험과 선택, 행동과 욕구에 관한 이해"
        write.create_node_locked(vault, name, summary, f"# {name}\n\n{intro}{_PENDING}", "agent", space=space, _idx=idx)
    if not law.exists():
        english = intro == _INTRO_EN
        summary = "Scope and rules for profile reviews" if english else "사용자상 검토의 범위와 원칙"
        write.create_node_locked(vault, law.stem, summary, default_law(name, english), "agent", space=space, _idx=idx)
    write.update_node_locked(vault, name, old_text=_PENDING, new_text=f"\n\n- [[{law.stem}]]", _idx=idx)


def review_start(vault: Vault) -> str | None:
    """None means inactive. An empty start means no cutoff, as on the first review."""
    try:
        law = person.law_path(vault)
        if law.exists():
            if not person.active_law(vault):
                return None
            lines = person.declaration(law, contract.parse(law).body).splitlines()
            if len(lines) > 1:
                for marker in person.START_MARKERS.values():
                    if lines[1].startswith(marker):
                        return lines[1].removeprefix(marker)
            return ""
        folder = law.parent
        if folder.exists() and (person.legacy_review(vault) or (any(folder.iterdir()) and not _unfinished_hub(folder))):
            raise ValueError("Existing profile folder without a statute")
        return ""
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
        return None


def assign_job(vault: Vault, job: dict, since: str | None) -> bool:
    """A conversation with eligible profile turns must be reviewed on its own."""
    if since is None or not person.reviewable(job):
        return False
    try:
        refs = _eligible_refs(vault, job, since)
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
        return False
    if refs:
        job["person_refs"] = refs
    return bool(refs)


def assign_refs(vault: Vault, jobs: list[dict]) -> str | None:
    """Mark the first eligible conversation. Queue selection never skips past it.
    Returns the review start the turns were chosen by, which `prepare_locked` must still find."""
    for job in jobs:
        job.pop("person_refs", None)
    if not jobs or (since := review_start(vault)) is None:
        return None
    for job in jobs:
        if assign_job(vault, job, since):
            break
    return since


def source_bindings(vault: Vault, job: dict) -> dict:
    """Bind eligible turns once per worker. Only Claude UUIDs can reuse another record."""
    refs = job["person_refs"]
    ids = {ref: uid for ref in refs if (uid := distillation_store.claude_uuid(ref))}
    words = distillation.claude_user_hashes(vault, job["conversation_id"], set(ids.values())) if ids else {}
    return {raw.canonical_ref(vault, ref): words.get(ids.get(ref)) for ref in refs}


def prepare_locked(vault: Vault, planned: dict, since: str | None) -> str:
    """Create a default only after its conversation actually wins a worker. `since` is what `assign_refs`
    returned: a review stopped and restarted after that excludes turns the assignment still holds."""
    job = person.conversation_job(planned)
    if job is None:
        return person.job_key(vault, planned)
    if not job.get("person_refs") or review_start(vault) != since:
        return ""
    try:
        _ensure_locked(vault, person.law_path(vault))
        return person.job_key(vault, planned)
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
        return ""
