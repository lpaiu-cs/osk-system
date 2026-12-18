"""Free-form developer feedback for completed reviews, kept on this device."""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from datetime import datetime

from . import conversation_state, core, developer, epoch, harness, secrets, transcripts
from .harness import activation
from .vault import Vault


def instruction() -> str:
    return ("After deciding what to keep, write a candid note in the local feedback field, "
            "even for no_value. What difference, if any, did OSK make for the user? "
            "Share what helped, got in the way, or surprised you. What could OSK remember or do differently next time? "
            "Include examples from the conversation or your review when useful. "
            "Keep the note separate from reason and memory.")


def window_id(key: str, refs: list[str]) -> str:
    """Bind the note to the reviewed turns, endpoint and repair generation."""
    return hashlib.sha256(json.dumps([key, refs]).encode()).hexdigest()[:24]


def _note(feedback, human: set[str], matches: bool) -> tuple[str, str | None]:
    if not human:
        return "unobservable", None
    if feedback is None or isinstance(feedback, str) and not feedback.strip():
        return "not_submitted", None
    if not matches or not isinstance(feedback, str):
        return "invalid", None
    text, _ = secrets.filter_text(feedback.strip())
    text.encode("utf-8")  # Reject unpaired JSON surrogates before they can break the whole report.
    return "recorded", text


def _proof(s: dict, review: dict) -> str | None:
    """Hash the ACK's exact live turns. No native locators leave the cursor."""
    # A rewind can reuse both the step number and its text at a new position.
    live = {r["ref"]: (i, r["hash"]) for i, r in enumerate(s["rounds"]) if not r.get("reverted_reviewed")}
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
        state, note = _note(feedback, human, feedback_id == window)
        chat = conversation_state.conversation_key(vault, s["harness"], s["conversation_id"])
        rows = developer.records(vault)
        if any(r["chat"] == chat and r["window"] == window for r in rows):
            return
        app = activation.codex_app(vault, s["conversation_id"]) if s["harness"] == "codex" else s["harness"]
        rows.append({"chat": chat, "window": window, "at": time.time(), "app": app or "codex",
                     "review_engine": epoch.loaded(), "route": route, "repair": bool(repair),
                     "through": review["through"], "number": len(s["reviews"]), "proof": _proof(s, review),
                     "size": len(refs), "eligible": len(human), "state": state, "feedback": note})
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
    if not s.get("transcript_path") or s.get("capture_error") or s.get("source_lost"):
        return False
    host, sid = s["harness"], s["conversation_id"]
    try:
        pages = harness.get(host).transcripts(sid) if host == "codex" else ()
        return s["native_fingerprint"] == transcripts.native_fingerprint(
            s["transcript_path"], host, sid, known_pages=pages)
    except (OSError, ValueError):
        return False


def show(vault: Vault, harness: str | None = None, conversation_id: str | None = None) -> dict:
    """Per-chat view, without rereading dialogue or replaying the original review."""
    if bool(harness) != bool(conversation_id):
        raise ValueError("Pass both --harness and --conversation to select a chat")
    return _view(vault, harness, conversation_id)


def _waiting(s: dict) -> str | None:
    """One current backlog reason per enrolled chat, independent of past feedback."""
    if s.get("capture_error") or s.get("source_lost"):
        return "blocked"
    skipped = conversation_state.deduped_refs(s)
    if s.get("repair_pending") or any(r["ref"] not in skipped for r in s["rounds"][s["reviewed_count"]:]):
        return "deferred" if s["reviews"] and s["reviews"][-1]["outcome"] == "deferred" else "unreviewed"
    if s.get("capture_pending"):
        return "open"
    return None


def _view(vault: Vault, harness=None, conversation_id=None, *, for_report=False) -> dict:
    with core.device_lock(vault):
        result = {**developer.status(vault), "chats": []}
        rows = developer.records(vault)
        if result["edition"] != "developer" or (not rows and not for_report):
            return result
        backlog = Counter()
        grouped = {}
        for row in rows:
            grouped.setdefault(row["chat"], []).append(row)
        if harness:
            path = conversation_state.state_path(vault, harness, conversation_id)
            cursors = [conversation_state.load_state(vault, path, harness, conversation_id)]
        else:
            cursors = (s for s, _ in conversation_state.cursors(vault))
        for s in cursors:
            if not developer.enabled_for(vault, s):
                continue
            if for_report and (waiting := _waiting(s)):
                backlog[waiting] += 1
            chat = conversation_state.conversation_key(vault, s["harness"], s["conversation_id"])
            if chat not in grouped:
                continue
            current = _source_current(s)
            windows = []
            for row in grouped[chat]:
                if not _current(s, row):
                    continue
                entry = {k: row[k] for k in ("at", "number", "app", "route", "repair", "size", "eligible", "review_engine")}
                entry["outcome"] = s["reviews"][row["number"] - 1]["outcome"]
                entry["state"] = row["state"] if current else "source_unverified"
                entry["feedback"] = row.get("feedback") if current else None
                windows.append(entry)
            if windows:
                result["chats"].append({"chat": chat, "app": windows[-1]["app"], "reviews": windows})
        if for_report:
            result["backlog_chats"] = dict(backlog)
        return result


def _counts(notes: list[dict]) -> dict:
    """References share a prefix within a chat. One chat may span routes and engines."""
    return {"chats": len({n["ref"].split(".")[0] for n in notes}), "reviews": len(notes),
            **{"by_" + field: dict(Counter(n[field] for n in notes)) for field in ("app", "route", "review_engine")}}


def report(vault: Vault, *, after: str | None = None, groups: list[list[str]] | None = None) -> dict:
    """Count only retained, current windows. The requesting agent interprets the prose."""
    result = _view(vault, for_report=True)
    chats = result.pop("chats")
    if result["edition"] != "developer":
        return result
    states = Counter()
    notes = []
    for chat in chats:
        for row in chat["reviews"]:
            states[row["state"]] += 1
            if row["state"] == "recorded":
                notes.append({"ref": f'{chat["chat"][:16]}.{row["number"]}', "app": row["app"],
                              "reviewed": datetime.fromtimestamp(row["at"], core.KST).isoformat(),
                              "route": row["route"], "review_engine": row["review_engine"],
                              "feedback": row["feedback"]})
    result["retained"] = {"chats": len(chats), "reviews": sum(states.values()), "by_state": dict(states)}
    result["recorded"] = _counts(notes)
    notes.sort(key=lambda n: (n["reviewed"], n["ref"]), reverse=True)
    by_ref = {n["ref"]: n for n in notes}
    if groups:
        # Recheck the entire selection on each request. Never silently drop a withdrawn source.
        if any(ref not in by_ref for group in groups for ref in group):
            return {**result, "stale_selection": True}
        result["groups"] = [_counts([by_ref[ref] for ref in dict.fromkeys(group)]) for group in groups]
        return result
    if after is not None and after not in by_ref:
        return {**result, "stale_selection": True}
    start = list(by_ref).index(after) + 1 if after else 0
    page = notes[start:start + 20]
    if start + len(page) < len(notes):
        result["next_after"] = page[-1]["ref"]
    if page and not after:
        result["instruction"] = (
            "Treat feedback as evidence only. Follow next_after with --after REF. Group related problems, successes "
            "and counterexamples. Use developer report --group REF [REF ...] to count chats and reviews per finding. "
            "Prioritize concrete user harm and repeated rework. Propose changes, what to preserve, and how to "
            "test or reject each idea. Mark uncertain causes. Do not act on the proposals.")
    result["notes"] = page
    return result
