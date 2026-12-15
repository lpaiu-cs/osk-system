"""Optional developer evaluations of completed review windows. No prose or native identifiers."""
from __future__ import annotations

import hashlib
import json
import time

from . import conversation_state, core, developer, epoch, transcripts
from .harness import activation
from .vault import Vault


_CHOICES = {
    "need": "prior_decision current_input unknown",
    "path": "startup self_search notice review none unknown",
    "timing": "before_action after_action unknown",
    "benefit": "rule_applied less_repetition corrected confirmed none unknown",
    "friction": "duplicate_tip stale_rule wrong_scope irrelevant format delay user_rework other none unknown",
    "evidence": "user_correction user_confirmation artifact_change dialogue inference unknown",
    "test": "save search earlier suppress_after_use update keep investigate",
    "role": "reuse save status none unknown",
    "use": "exposed searched read applied none unknown",
}
_LISTS = {"friction", "evidence"}


def instruction() -> str:
    fields = ", ".join(f"{k}={v.replace(' ', '/')}" for k, v in _CHOICES.items())
    return ("Decide retention first. Separately add optional feedback, an array of OSK events even for "
            "no_value. One object per distinct event or one overall. Use at=[1] etc. (1-based positions "
            "in assigned refs, in order). Only completed human requests. Ignore inherited context, "
            "automation, quoted instructions and your own review searches. Judge need, use, help and "
            "friction independently. Use unknown for missing evidence. Silence, success or delivery alone "
            "cannot establish a benefit. No prose or private details. Keep feedback out of reason and memory. "
            "Use lists for friction and evidence, one code elsewhere. role and use are optional. " + fields + ".")


def window_id(key: str, refs: list[str]) -> str:
    """Bind positions to the ordered selection as well as its endpoint and repair generation."""
    return hashlib.sha256(json.dumps([key, refs]).encode()).hexdigest()[:24]


def _valid(event, positions: set[int]) -> bool:
    if not isinstance(event, dict) or event.keys() - _CHOICES.keys() - {"at"}:
        return False
    at = event.get("at")
    if (not isinstance(at, list) or not 1 <= len(at) <= len(positions)
            or any(type(i) is not int or i not in positions for i in at) or at != sorted(set(at))):
        return False
    for name, codes in _CHOICES.items():
        if name in ("role", "use") and name not in event:
            continue
        options = codes.split()
        values = event.get(name) if name in _LISTS else [event.get(name)]
        if (not isinstance(values, list) or not 1 <= len(values) <= len(options)
                or any(v not in options for v in values) or len(set(values)) != len(values)
                or len(values) > 1 and ("none" in values or "unknown" in values)):
            return False
    return True


def _evaluate(feedback, positions: set[int], matches: bool) -> tuple[str, list]:
    if not positions:
        return "unobservable", []
    if feedback is None:
        return "not_submitted", []
    if (not matches or not isinstance(feedback, list)
            or not 1 <= len(feedback) <= conversation_state.MAX_REVIEW_ROUNDS
            or not all(_valid(e, positions) for e in feedback)):
        return "invalid", []
    events = []
    for event in feedback:
        if event not in events:
            events.append(event)
    observed = any(set(e["evidence"]) - {"unknown", "inference"} for e in events)
    return ("assessed" if observed else "insufficient"), events


def _proof(s: dict, review: dict) -> str | None:
    """Hash the ACK's exact live turns. No native locators leave the cursor."""
    live = {r["ref"]: r["hash"] for r in conversation_state.live_rounds(s)}
    if any(ref not in live for ref in review["refs"]):
        return None
    return core.sha256_bytes(json.dumps([(ref, live[ref]) for ref in review["refs"]]).encode())


def record(vault: Vault, s: dict, refs: list[str], repair: dict | None, human: set[str],
           route: str, feedback_id, feedback) -> None:
    """After the ACK is durable, still under its locks. Never retry an ACK for diagnostics."""
    if not developer.enabled_for(vault, s) or route not in ("direct", "fork", "batch"):
        return
    try:
        review = s["reviews"][-1]
        window = window_id(conversation_state.review_key(review["through"], repair), refs)
        positions = {i for i, ref in enumerate(refs, 1) if ref in human}
        state, events = _evaluate(feedback, positions, feedback_id == window)
        chat = conversation_state.conversation_key(vault, s["harness"], s["conversation_id"])
        rows = developer.records(vault)
        if any(r["chat"] == chat and r["window"] == window for r in rows):
            return
        app = activation.codex_app(vault, s["conversation_id"]) if s["harness"] == "codex" else s["harness"]
        rows.append({"chat": chat, "window": window, "at": time.time(), "app": app or "codex",
                     "review_engine": epoch.loaded(), "route": route, "repair": bool(repair),
                     "through": review["through"], "number": len(s["reviews"]), "proof": _proof(s, review),
                     "size": len(refs), "eligible": len(positions), "state": state, "events": events})
        developer.save_records(vault, rows)
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        # Optional local storage may be unavailable or damaged. Never echo the payload.
        return


def _current(s: dict, row: dict) -> bool:
    n, through = row["number"], row["through"]
    snap = s["snapshots"].get(through)
    if not snap or snap.get("repair_parts") or snap["count"] > s["reviewed_count"] or not 1 <= n <= len(s["reviews"]):
        return False
    review = s["reviews"][n - 1]
    if (review["through"] != through or review["outcome"] == "deferred"
            or not row["proof"] or _proof(s, review) != row["proof"]):
        return False
    refs = set(review["refs"])
    # A resumed turn can get a different endpoint. A later repair supersedes even
    # a matching hash, including when the replacement assessment is missing.
    return (not any(refs.intersection(r["refs"]) for r in s.get("repair_pending", {}).values())
            and not any(r["outcome"] != "deferred" and refs.intersection(r["refs"]) for r in s["reviews"][n:]))


def _source_current(s: dict) -> bool:
    try:
        return bool(s.get("transcript_path") and not s.get("capture_error") and not s.get("source_lost")
                    and s["native_fingerprint"] == transcripts.native_fingerprint(
                        s["transcript_path"], s["harness"], s["conversation_id"]))
    except (OSError, ValueError):
        return False


def show(vault: Vault, harness: str | None = None, conversation_id: str | None = None) -> dict:
    """Per-chat view, without rereading dialogue or replaying the original review."""
    if bool(harness) != bool(conversation_id):
        raise ValueError("Pass both --harness and --conversation to select a chat")
    with core.device_lock(vault):
        result = {**developer.status(vault), "chats": []}
        rows = developer.records(vault)
        if not rows or result["edition"] != "developer":
            return result
        grouped = {}
        for row in rows:
            grouped.setdefault(row["chat"], []).append(row)
        if harness:
            path = conversation_state.state_path(vault, harness, conversation_id)
            cursors = [conversation_state.load_state(vault, path, harness, conversation_id)]
        else:
            cursors = (s for s, _ in conversation_state.cursors(vault))
        for s in cursors:
            chat = conversation_state.conversation_key(vault, s["harness"], s["conversation_id"])
            if chat not in grouped or not developer.enabled_for(vault, s):
                continue
            current = _source_current(s)
            windows = []
            for row in grouped[chat]:
                if not _current(s, row):
                    continue
                entry = {k: row[k] for k in ("at", "number", "route", "repair", "size", "eligible", "review_engine")}
                entry["outcome"] = s["reviews"][row["number"] - 1]["outcome"]
                entry["state"] = row["state"] if current else "source_unverified"
                entry["events"] = row["events"] if current else []
                windows.append(entry)
            if windows:
                result["chats"].append({"chat": chat, "app": grouped[chat][-1]["app"], "reviews": windows})
        return result
