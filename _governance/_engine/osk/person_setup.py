"""Prepare the default profile only for a real single-conversation review (Bylaws §4)."""
from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
import textwrap

from . import (cluster_gate, contract, conversation_capture, conversation_state, core, distillation,
               distillation_store, graph, person_review as person, raw, update_state, write)
from .vault import Vault

HUB = "# 사용자상\n\n사용자의 경험과 선택에 관한 관측과 그로부터 형성한 이해."
_PENDING_HUB = HUB + "\n\n<!-- osk:initializing-profile -->"


def default_law(since: str = "") -> str:
    """Render §4(11) from the installed Bylaws. Keep a single source for the statute."""
    bylaws = Path(__file__).resolve().parents[2] / "Bylaws.md"
    body = bylaws.read_text("utf-8").split("\n## §4 ", 1)[-1].partition("\n## ")[0]
    _, heading, text = body.partition("11. **사용자상 검토의 기본 율령**")
    text = textwrap.dedent(text).strip()
    sections = re.findall(r"^- \*\*(.+?)\*\* — ", text, flags=re.M)
    if not heading or sections != ["성질", "의무", "금지", "등기"]:
        raise ValueError("Cannot read the default profile statute in Bylaws §4(11)")
    text = re.sub(r"\n+- \*\*(.+?)\*\* — ", r"\n\n## \1\n\n", text).replace("\n  ", "\n")
    start = f"\n{person.SINCE}{since}" if since else ""
    return f"# {person.PROFILE}-law\n\n{person.DECLARATION}{start}\n\n{text}\n"


def _install_time(vault: Vault) -> str:
    """The first completed v7 update, never an attempted or later patch update."""
    return next((r["at"] for r in core.ledger_read(update_state.journal_path(vault))
                 if r.get("kind") == "done" and str(r.get("version", "")).lstrip("v").startswith("7.")), "")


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


def _unfinished_hub(folder: Path) -> bool:
    hub = folder / (person.PROFILE + ".md")
    return hub.is_file() and contract.parse(hub).body.strip() == _PENDING_HUB


def _ensure_locked(vault: Vault, law: Path) -> None:
    name = person.PROFILE
    space = f"{vault.person}/{name}"
    folder = law.parent
    if folder.name != name:
        return
    if core.resolve_in_root(vault, folder) != folder:
        raise ValueError("Profile folder resolves outside its designated location")
    resume = _unfinished_hub(folder)
    if law.exists() and not resume:
        return
    idx = graph.Index(vault)
    if not resume:
        if idx.locate(name) or idx.locate(law.stem):
            raise ValueError("Profile hub or statute title already in use")
        # Bylaws §4(3) supplies the confirmation for this one top-level cluster.
        cluster_gate.new_cluster_gate(vault, space, folder, "Default profile", confirmed=True)
        write.create_node_locked(vault, name, "사용자의 경험과 선택, 행동과 욕구에 관한 이해",
                                 _PENDING_HUB, "agent", space=space, _idx=idx)
    if not law.exists():
        write.create_node_locked(vault, law.stem, "사용자상 검토의 범위와 원칙",
                                 default_law(_install_time(vault)), "agent", space=space, _idx=idx)
    write.update_node_locked(vault, name, old_text=_PENDING_HUB, new_text=f"{HUB}\n\n- [[{law.stem}]]", _idx=idx)


def review_start(vault: Vault) -> str | None:
    """None means inactive. An empty start preserves a review with no cutoff."""
    try:
        law = person.law_path(vault)
        if law.exists():
            if not person.active_law(vault):
                return None
            lines = person.declaration(law, contract.parse(law).body).splitlines()
            return lines[1].removeprefix(person.SINCE) if len(lines) > 1 and lines[1].startswith(person.SINCE) else ""
        folder = vault.root / vault.person / person.PROFILE
        if folder.exists() and (person.legacy_review(vault) or (any(folder.iterdir()) and not _unfinished_hub(folder))):
            raise ValueError("Existing profile folder without a statute")
        return _install_time(vault)
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
        return None


def assign_refs(vault: Vault, jobs: list[dict]) -> None:
    """Mark the first eligible conversation. Queue selection never skips past it."""
    for job in jobs:
        job.pop("person_refs", None)
    if not jobs or (since := review_start(vault)) is None:
        return
    for job in jobs:
        if not person.reviewable(job):
            continue
        try:
            refs = _eligible_refs(vault, job, since)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
            continue
        if refs:
            job["person_refs"] = refs
            break


def source_bindings(vault: Vault, job: dict) -> dict:
    """Bind eligible turns once per worker. Only Claude UUIDs can reuse another record."""
    refs = job["person_refs"]
    ids = {ref: uid for ref in refs if (uid := distillation_store.claude_uuid(ref))}
    words = distillation.claude_user_hashes(vault, job["conversation_id"], set(ids.values())) if ids else {}
    return {raw.canonical_ref(vault, ref): words.get(ids.get(ref)) for ref in refs}


def prepare_locked(vault: Vault, planned: dict) -> str:
    """Create a default only after its conversation actually wins a worker."""
    job = person.conversation_job(planned)
    if job is None:
        return person.job_key(vault, planned)
    if not job.get("person_refs"):
        return ""
    try:
        _ensure_locked(vault, person.law_path(vault))
        return person.job_key(vault, planned)
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Skipping profile review (%s)", exc)
        return ""
