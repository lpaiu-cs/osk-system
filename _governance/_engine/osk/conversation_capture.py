"""osk.conversation_capture — 하네스의 전사를 대화의 라운드로 포착한다 (Mechanism §9-4).

전사 파일을 찾고, 어느 턴까지가 끝난 턴인지 정하고, 새 라운드를 인용 기록과 커서에 옮긴다. 대화의
착지와 일회성 작업 폴더의 판별, 상태를 바깥에 보이는 꼴(`state_view`·`status`), 훅이 부르는 입구도
여기 있다."""
from __future__ import annotations
import json
import os
import re
import time
from collections import Counter
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from . import (conversation_state, core, developer, display, epoch, native_io, raw, secrets, transcripts, workspaces,
               write)
from . import harness as adapters
from .vault import Vault


SOFT, HARD = 9, 15


ENDED_AFTER = 12 * 3600  # seconds since the conversation last went on: it has ended (Mechanism §9-4 3항)


SOURCE_LOST_AFTER = 7 * 86400  # seconds a native transcript stays missing before its cursor closes as lost (#244)


def _failure_phase(s: dict) -> tuple[str, str]:
    """포착이 실패한 단계와 그 근거. 단계를 적지 않던 엔진이 남긴 커서는 오류의 글로 가린다."""
    phase = s.get("capture_failure_phase", "unknown")
    if phase != "unknown":
        return phase, "recorded_phase"
    error = s["capture_error"]
    for found, words in (
            ("landing", ("착지", "프로젝트 키", "destination", "project key", "scope changed", "project changed", "scope is invalid")),
            ("replay", ("prefix", "접두부", "저장된 기록보다 짧다")),
            ("read", ("identity", "session_meta", "sessionId", "history_base")),
            ("source", ("FileNotFoundError", "native transcript path unavailable"))):
        if any(t in error for t in words):
            return found, "legacy_diagnostic"
    return phase, "legacy_diagnostic"


def _capture_recovery(vault: Vault, s: dict) -> dict:
    """Advice only; it never relaxes capture identity or acknowledges stored raw."""
    if s.get("source_lost"):
        return {"state": "closed", "phase": "source_lost", "basis": "source_lookup",
                "next_action": "If the source becomes available again, capture the same conversation to "
                               "resume. `source_lost.refs` retains references to the original turns that "
                               "could not be reviewed."}
    if s.get("capture_error"):
        phase, basis = _failure_phase(s)
        if phase == "source":
            # A recorded miss is checked too: Codex compresses a cold rollout in place (#203).
            try:
                found = locate_transcript(vault, s["harness"], s["conversation_id"],
                                           s.get("capture_path") or s.get("transcript_path"))
                available = bool(found and Path(found).is_file())
                missing = not found or not Path(found).exists()
            except (OSError, ValueError):
                basis = "source_lookup_failed"
            else:
                basis = "source_lookup"
                if available:
                    return {"state": "retryable", "phase": phase, "basis": basis,
                            "next_action": "Found a possible source with the same ID (the search includes "
                                           "compressed Codex transcripts). Capture the conversation with "
                                           "the current engine to verify its identity and source prefix "
                                           "again."}
                if missing and not (s["rounds"] or s["prompt_count"] or s.get("native_fingerprint")):
                    phase = "awaiting_native"
        if refused(s, phase):
            return _refusal_advice(s, phase, basis)
        # An older reader could accept a Codex file but skip its first turn.
        # With no other turns, neither the fingerprint nor pending refs trigger a retry.
        if (phase == "read" and s["harness"] == "codex" and s.get("native_fingerprint")
                and s.get("capture_refused") is False and s.get("capture_read_engine") != epoch.loaded()):
            return {"state": "retryable", "phase": phase, "basis": basis,
                    "next_action": "Retry the incomplete Codex transcript with the current reader."}
        actions = {
            "awaiting_native": "Capture the same conversation again once its source has been created.",
            "landing": "Keep the conversation's existing scope and verify the specified project key and "
                       "destination.",
            "source": "No source for this conversation ID exists on this device, either in plain text or as "
                      "a Codex-compressed file (`.jsonl.zst`). Restore the source or specify the correct "
                      "transcript path.",
            "dependency": "The source exists, but this vault's .venv lacks `zstandard`, which is needed to "
                          "decompress the Codex file (`.jsonl.zst`). Reinstall the dependencies listed in `_governance/_engine/requirements.txt`, "
                          "then capture the same conversation.",
            "read": "Could not read the entire source. It may still be updating or the read failed. Capture "
                    "the same conversation again.",
            "replay": "Verify the tracked turn order and the source prefix (including inherited parent "
                      "turns). Do not reset existing coordinates or the review cursor.",
        }
        return {"state": "awaiting_input" if phase == "awaiting_native" else "action_required",
                "phase": phase, "basis": basis, "next_action": actions.get(
                    phase, "Verify the source path, conversation identity, and destination, then capture "
                           "the same conversation again.")}
    if s.get("capture_pending"):
        return {"state": "pending", "phase": "tail", "basis": "saved_cursor",
                "next_action": "Check the closing record, then capture the same conversation again. Do not "
                               "mark any open turns at the end of the conversation as complete."}
    if not (s.get("native_fingerprint") or s["rounds"]):
        return {"state": "awaiting_input", "phase": "unobserved", "basis": "saved_cursor",
                "next_action": "Capture the same conversation again once its source has been created."}
    return {"state": "ready", "phase": "complete", "basis": "saved_cursor", "next_action": None}


def refused(s: dict, phase: str | None = None) -> bool:
    """엔진이 원본을 다 읽고 거부한 실패인가(`_capture_failed`) — 같은 원본은 같은 엔진이 다시 읽어도 같은
    자리에서 거부된다. 쓰이는 중이던 파일이나 읽기 실패처럼 다시 읽으면 풀리는 것과 다르다. 이 표시를 남기지
    않던 엔진의 커서는 적힌 단계와 오류의 종류로 가린다."""
    phase = phase or s.get("capture_failure_phase")
    return bool(s.get("capture_error")) and bool(s.get(
        "capture_refused", phase in ("read", "replay") and s["capture_error"].startswith("ValueError:")))


def _refusal_advice(s: dict, phase: str, basis: str) -> dict:
    """거부된 포착이 풀리는 길. 거부는 그것을 한 엔진의 것이다 — 엔진은 이 프로세스가 실은 코드의
    판으로 알아본다(`epoch.loaded`). 릴리스 판은 엔진을 직접 고치면 그대로이고 갱신 이력이 없으면 비어
    있어, 고친 엔진을 옛 엔진과 가리지 못한다. 거부한 엔진이 지금 엔진과 같다고 **보일 때만** `refused`다:
    표시 없는 옛 커서와 재지 못한 판은 같다는 증거가 아니다. 그 밖에는 원본이 그대로여도 지금 엔진으로
    다시 읽는다 — 하루 묶음이 `retryable`을 다시 포착한다(`integration._known_pending`). 고친 엔진이
    놓여도 원본이 바뀌지 않은 대화가 막힌 채 남지 않게 한다."""
    mark = s.get("capture_refused")
    if not (isinstance(mark, dict) and mark.get("engine") == epoch.loaded() != epoch.UNKNOWN):
        return {"state": "retryable", "phase": phase, "basis": basis,
                "next_action": "A different engine version rejected capture. The daily batch will retry the "
                               "same conversation with the current engine."}
    return {"state": "refused", "phase": phase, "basis": basis,
            "next_action": "The same source will fail at the same point until the conversation changes or "
                           "the engine is fixed. If asked, report that tracking is blocked. Do not "
                           "recover conversations individually or reset coordinates or review cursors."}


def state_view(vault: Vault, s: dict) -> dict:
    rs = conversation_state.live_rounds(s)
    retired = len(s["rounds"]) - len(rs)
    n = s["reviewed_count"] - retired
    lost = set((s.get("source_lost") or {}).get("refs", []))   # 원본 없이 검토할 수 없는 턴(#244)
    deduped = conversation_state.deduped_refs(s)              # 다른 대화에서 이미 검토된 포크 턴(#442)
    skip = lost | deduped
    repairs = {t: item for t, item in s.get("repair_pending", {}).items()
               if not (item.get("resumed") and all(ref in lost for ref in item.get("refs", [])))}
    repair_refs = {ref for item in repairs.values() for ref in item["refs"]}
    return {"ok": not bool(s["capture_error"]), "harness": s["harness"],
            "conversation_id": s["conversation_id"],
            "conversation": f"{s['harness']}/{s['conversation_id']}",
            "session": s["session"],
            "record": s["record"], "transcript_path": s["transcript_path"],
            "captured_through": rs[-1]["id"] if rs else None,
            "reviewed_through": rs[n-1]["id"] if n else None,
            "captured_rounds": len(rs), "reviewed_rounds": n,
            "reverted_reviewed": retired,
            "deduped_rounds": len(deduped),
            "aborted_rounds": sum(r.get("completion") == "aborted" for r in rs),
            "failed_rounds": sum(r.get("completion") == "failed" for r in rs),
            "interrupted_rounds": sum(r.get("completion") == "interrupted" for r in rs),
            "pending": bool(s["capture_pending"] or any(r["ref"] not in skip for r in rs[n:]) or repairs),
            "repair_pending": repairs,
            "capture_pending": s["capture_pending"], "capture_error": s["capture_error"],
            "capture_recovery": _capture_recovery(vault, s),
            "coverage": s.get("coverage"), "excluded": s.get("excluded"),
            "source_lost": s.get("source_lost"),
            "space": s["space"], "workspace": s.get("workspace"),
            "inherited_rounds": len((s.get("inherited") or {}).get("rounds", [])),
            "pending_refs": list(dict.fromkeys(r["ref"] for i, r in enumerate(s["rounds"])
                                 if i >= s["reviewed_count"] and r["ref"] not in skip or r["ref"] in repair_refs)),
            "through": conversation_state.snapshot(s),
            "prompt_count": s["prompt_count"], "reviewed_prompt_count": s["reviewed_prompt_count"],
            "response_growth": {k: v for k, v in s.get("response_growth", {}).items() if k not in ("seen", "ag_revisions")},
            "response_growth_stop": s.get("response_growth_stop"),
            "response_growth_route": s.get("response_growth_route"),
            "last_review": s["reviews"][-1] if s["reviews"] else None}


def status(vault: Vault, harness: str, conversation_id: str) -> dict:
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        return current_view(vault, conversation_state.load_state(vault, p, harness, conversation_id), p)


def tracking_status(vault: Vault, harness: str, conversation_id: str) -> dict:
    """Only an explicit chat check reads the transcript. Hooks use the stored status."""
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
    view = state_view(vault, s)
    view["tracking"] = {"state": "unverified", "uncaptured_rounds": None, "pending_tail": None}
    try:
        path = locate_transcript(vault, harness, conversation_id, s.get("capture_path") or s["transcript_path"])
        if not path:
            return view
        _, parsed = _read_native(vault, s, path, turn_rules(s))
        if adapters.get(harness).noninteractive(parsed):
            view["tracking"]["state"] = "excluded"
            return view
        if parsed["diagnostics"]:
            return view
        # Replay may revise earlier turns or reopen reviews. Never commit the probe.
        probe = deepcopy(s)
        rounds = _inherited_rounds(vault, probe, parsed)
        appended, _, _ = _replay(probe, rounds, parsed)
    except (OSError, ValueError, KeyError):
        return view
    state = "behind" if probe["rounds"] != s["rounds"] else "current" if rounds else "empty"
    view["tracking"] = {"state": state, "uncaptured_rounds": appended, "pending_tail": parsed["pending_tail"]}
    return view


# Only the locators the parser writes into `native_result` fields; words that merely mention
# a locator are hashed as written.
_SESSION_LOCATOR = re.compile(r'("native_result":\s*")claude:[A-Za-z0-9_.-]+:')


def turn_hashes(pair: dict, dialogue_v1: dict | None = None) -> list[str]:
    """Local evidence of what was reviewed — the dialogue text never enters the vault.
    The first hash is the turn's own; a resumed copy also offers its original's row orders.
    A copy may rewrite result locators with its own conversation ID, so that part is
    left out: a copied turn hashes the same in parent and child. The user's words and any
    locator they mention are hashed as they are."""
    shown = (dialogue_v1 or {}).get(pair["id"], pair)
    digest = lambda agent: core.sha256_bytes(json.dumps(
        [shown["user"], _SESSION_LOCATOR.sub(r"\1claude:*:", agent)], ensure_ascii=False).encode("utf-8"))
    return [digest(a) for a in filter(None, (shown["agent"], *shown.get("agent_time_orders", ())))] or [digest("")]


def _same_fork_base(s: dict, parsed: dict) -> bool:
    # A parent can keep growing after the fork. Only the pinned byte ranges
    # belong to this child, which may itself have acquired continuation pages.
    before = (s.get("native_fingerprint") or {}).get("history", [])
    after = parsed["native_fingerprint"].get("history", [])
    return bool(before) and len(after) >= len(before) and all(
        old["path"] == new["path"] and old["through"] == new["through"]
        for old, new in zip(before, after))


def _fork_parent_turns(s: dict, parsed: dict) -> list:
    """A Codex fork declares each page's owner. The parent's turns stay the parent's to
    review — by its own cursor, in its own scope — and never become this conversation's
    new work, whether or not the parent is tracked here. They are kept as references with
    their hashes, so a later capture refuses a changed parent prefix."""
    rounds, dialogue_v1 = parsed["rounds"], parsed.get("dialogue_v1")
    parent = [r for r in rounds if r.get("origin_conversation_id") not in (None, s["conversation_id"])]
    if rounds[:len(parent)] != parent:
        raise ValueError("Codex fork parent turns must precede the conversation's own; not captured")
    inherited = s.get("inherited") or {}
    known = inherited.get("rounds")
    # Pre-6.4.2 readers skipped some thread deliveries and explicit resumes.
    recover = (known is not None and not inherited.get("inputs_checked")
               and len(parent) > len(known) and _same_fork_base(s, parsed))
    pinned = []
    pos = 0
    for r in parent:
        ref = raw.native_ref("codex", r["origin_conversation_id"], r["id"])
        hashes = turn_hashes(r, dialogue_v1)
        if known is not None and pos < len(known) and known[pos]["id"] == r["id"]:
            saved = known[pos]
            if saved["ref"] != ref or saved["hash"] not in hashes:
                raise ValueError("inherited native prefix changed; not captured")
            pinned.append(saved)
            pos += 1
        elif known is None or (recover and r.get("recovered_input")):
            pinned.append({"id": r["id"], "ref": ref, "hash": hashes[0]})
        else:
            raise ValueError("inherited native prefix changed; not captured")
    if known is not None and pos != len(known):
        raise ValueError("inherited native prefix changed; not captured")
    if pinned:
        s["inherited"] = {"rounds": pinned, "inputs_checked": True}
    return rounds[len(parent):]


def _scope_cursors(vault: Vault, s: dict):
    """같은 scope의 다른 Claude 커서 — 복제된 앞부분의 주인을 찾을 때만 읽는다."""
    probe = conversation_state.state_path(vault, "claude", s["conversation_id"])
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    for candidate in sorted(probe.parent.glob(prefix + "*.json")):
        if candidate == probe:
            continue
        try:
            data = conversation_state.read_cursor(candidate)
            if data.get("harness") != "claude" or data.get("root") != s["root"]:
                continue
            owner = conversation_state.load_state(vault, candidate, "claude", data["conversation_id"])
            if candidate != conversation_state.state_path(vault, "claude", owner["conversation_id"]):
                continue
            # 부모의 착지는 부모의 작업 공간 판별로 정한다 — 이 프로세스의 작업 폴더로 정하지 않는다
            bound = write.resolve_session(vault, owner["session"]) if owner["session"] and not one_off(owner) else None
            landing = owner["space"] or (f"{vault.scope}/{bound}" if bound else None)
            # 착지 없는 대화는 어느 커서와도 견준다 — 이어받는 것은 원본 턴뿐이고, 부모가 착지했으면
            # 그 착지를 잇는다(`_inherited_rounds`). 착지한 대화는 같은 scope의 커서와만 견준다.
            if s["space"] is None or landing == s["space"]:
                yield owner, landing
        except (OSError, ValueError, KeyError):
            continue


def _copied_prefix(vault: Vault, s: dict, rounds: list, dialogue_v1: dict | None, matches) -> list:
    """처음 포착하는 Claude 사본(resume·fork)의 복제된 앞부분 — 같은 scope의 다른 커서가 이미 추적한
    턴들의 출처다. 턴마다 그 커서가 저장한 판과 견주고(`matches`), 복제임을 보일 수 없는 첫 턴에서
    앞부분은 끝난다: 그 턴부터는 이 대화의 것으로 포착한다 — 거부하지 않는다. 같은 원본 턴 ID가 다른
    글을 지니는 것은 사본들이 원본을 다르게 옮겨서다(병렬 도구 호출의 곁가지를 버린 사본과 다 옮긴
    사본). 거부하면 그 대화는 끝내 포착되지 않고, 받아들이면 많아야 그 턴을 두 번 검토한다 — 같은
    글로 이미 검토된 턴은 따라잡기가 닫는다(#442). 읽을 수 없거나 다른 scope가 포착한 저장 라운드도
    아무것도 보이지 못한다. 이미 정한 앞부분이 어긋나는 것은 다르다 — 그것은 `_inherited_rounds`가
    거부한다."""
    if not rounds or not re.fullmatch(r"[0-9a-fA-F-]{36}", rounds[0]["id"].split(":")[0]):
        return []
    known, landings = {}, {}
    # ponytail: one local-state scan on first capture; index native IDs if this grows costly.
    for owner, landing in _scope_cursors(vault, s):
        for source in conversation_state.live_rounds(owner):
            if s["space"] or raw.is_native(source["ref"]):   # 저장 라운드는 그 scope의 것이다
                known.setdefault(source["id"], []).append(source)
                landings[source["id"], source["ref"]] = landing

    def proven(pair, source) -> bool:
        try:
            return matches(pair, source)
        except ValueError:
            return False

    shared = []
    for pair in rounds:
        source = next((r for r in known.get(pair["id"], []) if proven(pair, r)), None)
        if source is None:
            break
        shared.append(source)
    if shared and not s["space"]:
        # 재개 사본은 같은 대화가 이어진 것이다 — 부모가 고정한 착지를 잇는다
        s["space"] = next(filter(None, (landings[r["id"], r["ref"]] for r in shared)), None)
    return shared


def _inherited_rounds(vault: Vault, s: dict, parsed: dict) -> list:
    """Reuse only the caller's copied prefix, with native ID and byte evidence."""
    if s["harness"] == "codex":
        return _fork_parent_turns(s, parsed)
    rounds, dialogue_v1 = parsed["rounds"], parsed.get("dialogue_v1")
    if s["harness"] != "claude":
        return rounds
    path = raw.locate_record(vault, s["record"])        # 루트 `_cited/` — 착지와 무관하다
    inherited = (raw.inherited_prefix(path) if path else None) or s.get("inherited")
    if not inherited and (path and path.exists() or s["rounds"]):
        return rounds  # A conversation already tracking its own turns keeps them.
    cache = {}

    def matches(pair, source):
        if raw.is_native(source["ref"]):
            # A parent tracked by original turn: same turn ID and the same reviewed text.
            return source["hash"] in turn_hashes(pair, dialogue_v1)
        name, number = raw.parse_ref(source["ref"])
        if not s["space"] or raw.coordinate_space(vault, name) != ("raw", raw.scope_of_space(vault, s["space"])):
            raise ValueError("inherited source crossed scope; not captured")
        if name not in cache:
            text = raw.read_exact(raw.raw_file(vault, name))
            cache[name] = text, raw.round_spans(text)
        text, spans = cache[name]
        block = text[slice(*spans.get(number, (0, 0)))]
        if core.sha256_bytes(block.rstrip("\n").encode()) != source["hash"]:
            raise ValueError("inherited raw changed; not captured")
        readable = raw.round_body(block).startswith(raw.DIALOGUE_V1)
        if readable:
            pair = (dialogue_v1 or {})[pair["id"]]
        # A raw owner may have captured another conversation's copied history.
        # Match generated result locators by native result UUID, not raw ownership.
        locator = re.compile(
            (r'("native_result": "claude:)' if readable else
             r'("content": \{"coverage": "tool-output-reference", "native_result": "claude:)')
            + r'([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+)(")')
        origins = {m[3]: m[2] for m in locator.finditer(block)}
        references = Counter(pair.get("native_results", []))
        occurrences = Counter("claude:" + m[2] + ":" + m[3] for m in locator.finditer(pair["agent"]))
        if any(occurrences[ref] != count for ref, count in references.items()
               if ref.startswith("claude:" + s["conversation_id"] + ":")):
            return False  # A dialogue quotation makes replacement ambiguous.
        # The copy may hold the tool evidence in message order; the original
        # captured append order, which the rows' timestamps still give.
        for text in filter(None, (pair["agent"], *pair.get("agent_time_orders", ()))):
            agent = locator.sub(
                lambda m: m[1] + origins.get(m[3], m[2]) + ":" + m[3] + m[4]
                if m[2] == s["conversation_id"] and references["claude:" + m[2] + ":" + m[3]]
                else m[0], text)
            expected = raw.round_block(number, raw.escape_numeric_h2(pair["user"]), raw.escape_numeric_h2(agent),
                                  dialogue_id=pair["id"] if readable else None)
            if raw.round_body(block) == raw.round_body(secrets.filter_text(expected)[0]):
                return True
        return False

    if inherited is None:
        shared = _copied_prefix(vault, s, rounds, dialogue_v1, matches)
        inherited = {"rounds": shared} if shared else None
    if inherited:
        prefix = inherited["rounds"]
        if (len(rounds) < len(prefix)
                or any(pair["id"] != source["id"] or not matches(pair, source)
                       for pair, source in zip(rounds, prefix))):
            raise ValueError("inherited native prefix changed; not captured")
        s["inherited"] = inherited
        return rounds[len(prefix):]
    return rounds


def locate_transcript(vault: Vault, harness: str, sid: str, saved: str | None = None) -> str | None:
    """Recover a moved native file by exact ID; ambiguity requires an explicit path."""
    conversation_state.conversation_key(vault, harness, sid)
    if saved and (found := native_io.on_disk(saved)):
        return str(found.resolve())
    matches = sorted({p.resolve() for p in adapters.get(harness).transcripts(sid) if p.is_file()})
    if len(matches) > 1:
        raise ValueError("multiple transcripts for this ID; provide explicit harness/transcript_path")
    # transcripts.read checks the native identity before this path is saved.
    return str(matches[0]) if matches else saved


def _workspace(vault: Vault, s: dict, path: str | None, cwd: str | None) -> bool:
    """이 대화의 작업 폴더가 일회성 작업 폴더인가(Mechanism §6-2 6항) — 처음 알 수 있을 때 한 번
    판별해 대화에 고정한다. 원본 전사가 적은 작업 폴더를 먼저 쓰고, 없으면 훅의 작업 폴더를 쓴다.
    판별은 그 대화의 것이다 — 같은 이름의 키를 쓰는 다른 세션에 번지지 않는다."""
    if "workspace" not in s:
        seen = transcripts.workspace(path, s["harness"]) if path and Path(path).is_file() else None
        where = (seen or {}).get("cwd") or cwd
        if where:
            s["workspace"] = (workspaces.judge(vault, s["harness"], where, (seen or {}).get("version"))
                              or {"one_off": False})
    return one_off(s)


def one_off(s: dict) -> bool:
    return bool((s.get("workspace") or {}).get("one_off"))


def _read_native(vault: Vault, s: dict, native_path: str, rules: dict | None) -> tuple[str, dict]:
    harness, sid = s["harness"], s["conversation_id"]
    if s.get("codex_revert_pending") and Path(native_path).samefile(
            native_io.on_disk(s["transcript_path"]) or s["transcript_path"]):
        native_path = transcripts.codex_successor(native_path, sid, adapters.get("codex").transcripts(sid))
    if rules and not s["rounds"] and not s.get("inherited"):
        rules.update(_copied_since(vault, s, native_path))
    date_start = not s["rounds"] and developer.enabled_for(vault, s, enrolling=True)
    return native_path, transcripts.read(native_path, harness, sid, rules=rules, date_start=date_start)


def capture(vault: Vault, harness: str, conversation_id: str, transcript_path: str | None,
            session: str, space: str | None = None, cwd: str | None = None) -> dict:
    """Track this conversation's completed turns for review. The dialogue stays in the
    harness transcript: the cursor keeps original-turn refs and hashes, never vault text
    (헌법 4조 3항 · 시행령 §2 2항). Evidence enters `_cited/` only through `cite`.
    Tracking does not wait for a landing: citing a turn and writing a node need one, and
    the review of an unlanded conversation decides it (Mechanism §9-4 3항).

    The transcript is parsed outside the conversation's state lock — a large one takes
    seconds, and the hooks' own short reads of the state (tick, route) must not wait on
    it (#192). Captures of one conversation still take turns (`.capture.lock`), and only
    capture writes the fields it reads back after the parse."""
    p = conversation_state.state_path(vault, harness, conversation_id)
    with conversation_state.locked_path(p.with_name(p.stem + ".capture.json")):
        found = _capture_source(vault, harness, conversation_id, transcript_path, session, space, cwd)
        if isinstance(found, dict):
            return found
        native_path, rules, s = found
        try:
            native_path, parsed = _read_native(vault, s, native_path, rules)
        except Exception as exc:      # 격리: 읽지 못한 포착은 단계와 함께 상태에 적는다 — 다음 포착이 다시 한다
            with conversation_state.state_lock(vault, harness, conversation_id) as p:
                return _capture_failed(vault, p, conversation_state.load_state(vault, p, harness, conversation_id), exc, "read")
        with conversation_state.state_lock(vault, harness, conversation_id) as p:
            s = conversation_state.load_state(vault, p, harness, conversation_id)
            try:
                return _capture_apply(vault, p, s, parsed, native_path, rules)
            except Exception as exc:      # 격리: 되풀이하지 못한 포착도 단계와 함께 상태에 적는다
                return _capture_failed(vault, p, s, exc, "replay")


def _capture_failed(vault: Vault, p: Path, s: dict, exc: Exception, phase: str) -> dict:
    if isinstance(exc, FileNotFoundError) and phase in {"source", "read"}:
        phase = ("source" if s["rounds"] or s["prompt_count"] or s.get("native_fingerprint")
                 else "awaiting_native")
    if isinstance(exc, native_io.ZstdMissing):
        phase = "dependency"
    s["capture_pending"], s["capture_error"] = True, f"{type(exc).__name__}: {exc}"
    s["capture_failure_phase"] = phase
    # 다 읽고 거부한 것만 되풀이된다 — 잘린 JSON·문자(쓰이는 중이던 파일)와 읽기 실패는 다시 읽으면 풀린다.
    # 거부한 엔진의 판을 함께 적는다(`_refusal_advice`).
    s["capture_refused"] = (phase in ("read", "replay") and isinstance(exc, ValueError)
                            and not isinstance(exc, (json.JSONDecodeError, UnicodeError))
                            and {"engine": epoch.loaded()})
    # Only a validation refusal discards the candidate source; an I/O failure
    # keeps it for the next pathless retry.
    if phase != "landing" and isinstance(exc, ValueError):
        s.pop("capture_path", None)
    conversation_state.save_state(p, s)
    return current_view(vault, s, p)


def _freeze_review_scopes(vault: Vault, s: dict, pinned: str | None, new_space: str | None) -> str | None:
    """대화의 착지(`space`)가 바뀔 때 `review_scope`가 없는 기존 검토 기록을 변경 직전 scope로 고정한다(#442)."""
    if new_space == pinned or not s.get("reviews"):
        return new_space
    prior = raw.scope_of_space(vault, pinned) if pinned else None
    if prior is None and s.get("session") and not one_off(s):
        try:
            scopes = write.bound_scopes(vault, s["session"])
            prior = scopes[0] if scopes else None
        except (OSError, ValueError, write.WriteError):
            prior = None
    for rv in s["reviews"]:
        if isinstance(rv, dict) and "review_scope" not in rv:
            rv["review_scope"] = prior
    return new_space


def _land(vault: Vault, s: dict, transcript_path: str | None, session: str, space: str | None,
          cwd: str | None) -> str | None:
    """The landing step of `capture`: pin the conversation's work folder judgment, project
    key, landing and first transcript path in `s`, reading at most the transcript's head.
    Returns the path to look for; a refused landing raises ValueError."""
    # 일회성 작업 폴더의 대화는 그 키에 선 결속을 따르지 않는다 — 착지는 대화에 고정한 것뿐이다
    previous_project = None if one_off(s) else s["session"]
    if workspaces.unbound(session):
        s["workspace"] = workspaces.no_project()
    follow = not _workspace(vault, s, (str(Path(transcript_path).resolve()) if transcript_path else None)
                            or s.get("capture_path") or s["transcript_path"], cwd)
    if (s.get("workspace") or {}).get("no_project"):
        if s["space"] and previous_project:
            automatic = s.get("space_from_binding")
            if automatic is None:
                # Legacy cursors lack provenance. Only infer the old project's exact primary.
                old = write.resolve_session(vault, previous_project)
                automatic = old and old == raw.scope_of_space(vault, s["space"])
            if automatic:
                s["space"] = _freeze_review_scopes(vault, s, s["space"], None)
                s.pop("space_from_binding", None)
        # Derive this from the conversation, even for a detached worker or a
        # resumed chat with an old fallback key. Never adopt another chat's key.
        session = workspaces.unbound_key(s["harness"] + "/" + s["conversation_id"])
        s["session"] = session
    pinned = s["space"]
    if pinned:
        scope = raw.scope_of_space(vault, pinned)
        if not scope:
            raise ValueError("saved conversation scope is invalid; not captured")
        pinned = (vault.scope + '/') + scope
    # 착지는 검토의 문맥(허브 트리·조직 검토)이지 인용 기록의 자리가 아니다 — 기록은 루트
    # `_cited/` 한 자리다(헌법 4조 3항). 명시한 space가 먼저, 다음이 고정된 착지, 그 다음이
    # 프로젝트의 주된 scope다. 한 대화가 여러 scope의 활동을 품을 수 있으니 바뀌어도 거부하지 않는다.
    destination, primary = write.resolve_landing(vault, session if follow else None, space, "")
    requested = (vault.scope + '/') + destination if destination else None
    if pinned and not requested and s["session"]:
        # 흔한 작업 폴더 키가 무관한 대화를 제 결속으로 끌지 않게 — 착지가 고정된 대화는
        # 제가 고른 키로 이어진다
        session = s["session"]
        destination, primary = write.resolve_landing(vault, session if follow else None, pinned, "")
        requested = (vault.scope + '/') + destination
    if (s["session"] and s["session"] != session
            and not (primary and requested == pinned or not pinned and requested)):
        # 키가 바뀐 재포착은 같은 scope로 이어질 때만 받는다 — 흔한 폴더 이름의 키가
        # 무관한 대화를 제 결속으로 끌어가지 않게 한다
        raise ValueError("conversation scope changed; existing capture was not moved")
    s["session"] = session
    s["space"] = _freeze_review_scopes(vault, s, pinned, requested if space else (pinned or requested))
    if space or (requested and not pinned):
        s["space_from_binding"] = not space
    requested_path = (str(Path(transcript_path).resolve()) if transcript_path else
                      s.get("capture_path") or s["transcript_path"])
    if not s["transcript_path"]:
        s["transcript_path"] = requested_path  # First-capture intent survives an absent/unflushed file.
    return requested_path


def _capture_source(vault: Vault, harness: str, conversation_id: str, transcript_path: str | None,
                    session: str, space: str | None, cwd: str | None):
    """The landing and source steps of `capture`, under the state lock — `(native_path,
    rules, state)` to read, or the view of a refusal."""
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
        # Legacy refusals kept only the last accepted path. Remember the retry
        # obligation across failed lookups and crashes, until replay proves the cut.
        if harness == "codex" and str(s.get("capture_error")).startswith("ValueError: Codex reverted a reviewed turn"):
            s["codex_revert_pending"] = True
        s["capture_pending"], s["capture_error"] = True, None
        s.pop("capture_failure_phase", None)
        s.pop("capture_refused", None)
        conversation_state.save_state(p, s)  # Persist intent before reading; failures remain pending.
        phase = "landing"
        try:
            requested_path = _land(vault, s, transcript_path, session, space, cwd)
            conversation_state.save_state(p, s)
            phase = "source"
            native_path = locate_transcript(vault, harness, conversation_id, requested_path)
            present = bool(native_path) and Path(native_path).exists()
            if s.get("source_lost") and not present:
                # 원본 소실로 닫은 커서는 다시 실패로 세지 않는다(#244)
                s["capture_pending"] = False
                conversation_state.save_state(p, s)
                return current_view(vault, s, p)
            if not native_path:
                if not (s["rounds"] or s["prompt_count"] or s.get("native_fingerprint")):
                    phase = "awaiting_native"
                raise ValueError("native transcript path unavailable; use integration capture with --transcript")
            if present:
                source_clock(s, missing=False)   # 원본이 돌아왔다 — 닫음을 풀고 이어 간다
            # Retain the attempted source across a crash, separately from the last
            # accepted source. Only a validation rejection clears this intent below.
            s["capture_path"] = native_path
            if harness == "codex":
                s["capture_read_engine"] = epoch.loaded()
            conversation_state.save_state(p, s)
            phase = "read"
            return native_path, turn_rules(s), s
        except Exception as exc:      # 격리: 어느 단계에서 실패했는지와 함께 상태에 적는다
            return _capture_failed(vault, p, s, exc, phase)


def _check_round_prefix(harness: str, kept: list, rounds: list, parsed: dict) -> tuple[list, dict]:
    """Verify the tracked prefix still matches `rounds`, allowing an Antigravity turn that
    resumed on a SYSTEM_MESSAGE wakeup to stay open in `tail` until it finishes again (#425).
    Returns `(reopened_entries, prior_by_identity)`."""
    key = lambda rid: conversation_state.round_identity(harness, rid)
    tail = parsed.get("tail")
    reopened = ([kept[-1]] if harness == "antigravity" and tail and len(rounds) == len(kept) - 1
                and key(kept[-1]["id"]) == key(tail["id"]) else [])
    prefix = kept[:-1] if reopened else kept
    ids = [key(r["id"]) for r in rounds]
    if len(ids) != len(set(ids)) or ids[:len(prefix)] != [key(r["id"]) for r in prefix]:
        raise ValueError("native round identity prefix changed; the review cursor was not moved")
    return reopened, {key(r["id"]): r for r in kept}


def _reopen_resumed(s: dict, resumed: list[dict], retired: set[str]) -> None:
    """Register a review repair when an already-reviewed Antigravity turn reads differently:
    it appended steps after an async wakeup (`SYSTEM_MESSAGE`, #425), or the user rewound to
    it and sent it again (`_apply_reverted`). Prior review history stays intact."""
    if not resumed and not (retired and s.get("repair_pending")):
        return
    pending = s.setdefault("repair_pending", {})
    refs = {e["ref"] for e in resumed}
    # A second rewind can drop some of a resumed batch. An old ACK must never
    # close the remainder. Corrections to saved evidence are independent.
    for old_token in [t for t, item in pending.items() if item.get("resumed") and (refs | retired) & set(item["refs"])]:
        refs |= set(pending.pop(old_token)["refs"])
        s["snapshots"].pop(old_token, None)
    refs -= retired
    if not refs:
        return
    ordered = sorted(refs)
    entries = [[e["ref"], e["hash"]] for e in conversation_state.live_rounds(s) if e["ref"] in refs]
    version = core.sha256_bytes(json.dumps(entries).encode("utf-8"))
    s["resume_generation"] = s.get("resume_generation", 0) + 1
    token = core.sha256_bytes(json.dumps(
        [s["root"], s["harness"], s["conversation_id"], "resumed", version, s["resume_generation"]]).encode("utf-8"))
    s["snapshots"][token] = {"count": s["reviewed_count"], "prompt_count": s["prompt_count"],
                             "repair_refs": ordered}
    pending[token] = {"reason": "Antigravity turn changed after its review (resumed or sent again); review it as it reads now",
                      "refs": ordered, "since": core.now_iso(), "review_count": len(s["reviews"]),
                      "version": version, "corrected": ordered, "targets": [], "resumed": True}


def _track_rounds(harness: str, conversation_id: str, reviewed: int, rounds: list, prior: dict,
                  parsed: dict, reopened: set[str]) -> tuple[list, list, list]:
    """Build updated tracked entries, recording unreviewed turns that changed and reviewed
    Antigravity turns to review again: one an async wakeup extended (#425), or one sent again
    with another answer. A new input takes the place of the old one even when its answer reads
    the same (#585): a request for the old one, or for its review in `reopened`, is not for it."""
    tracked, changed, resumed = [], [], []
    for i, r in enumerate(rounds):
        hashes = turn_hashes(r, parsed.get("dialogue_v1"))
        entry = prior.get(conversation_state.round_identity(harness, r["id"]))
        if entry is None:
            ref = raw.native_ref(harness, conversation_id, conversation_state.turn_key(harness, r["id"]))
            entry = {"id": r["id"], "ref": ref, "completion": r["completion"], "hash": hashes[0],
                     **({"cut": r["cut"]} if r.get("cut") else {}),
                     **({"occurrence": r["occurrence"]} if "occurrence" in r else {})}
        elif raw.is_native(entry["ref"]):
            differs = entry["hash"] not in hashes
            again = conversation_state.sent_again(entry, r, parsed.get("reverted", ()))
            now = {**entry, "id": r["id"], "completion": r["completion"], "hash": hashes[0],
                   **({"occurrence": r["occurrence"]} if "occurrence" in r else {})}
            if i >= reviewed:
                if differs or again:
                    entry = now
                    changed.append(i)
            elif harness == "antigravity" and (differs or again and entry["ref"] in reopened):
                entry = now
                resumed.append(entry)
            elif again and "occurrence" in entry:
                entry = now      # The same answer: its review stands. An older entry keeps its key.
        tracked.append(entry)
    return tracked, changed, resumed


def _apply_reverted(s: dict, rounds: list, parsed: dict) -> tuple[list, list, list]:
    """현재 대화와 대조할 턴, 이번에 빠진 원래 위치, 추적 순서로 놓은 라운드.
    누락은 원본이 그 턴을 되돌렸다고 밝힐 때만 받는다. Antigravity의 옛 시작:끝 ID도
    시작 단계로 비교한다. 같은 단계에 다시 선 턴은 _track_rounds가 변경 여부를 본다."""
    harness = s["harness"]
    key = lambda rid: conversation_state.round_identity(harness, rid)
    live = {key(r["id"]): r for r in rounds}
    if len(live) != len(rounds):
        raise ValueError("native round identity prefix changed; the review cursor was not moved")
    undone = {key(rid) for rid in parsed.get("reverted", ())}
    # Reusing a step after inserting an earlier input makes it a new turn.
    # Only a replacement still at its old position can reopen in place.
    positions = {rid: i for i, rid in enumerate(live)}
    if harness == "antigravity" and parsed.get("tail"):
        positions[key(parsed["tail"]["id"])] = len(rounds)
    kept, gone = [], []
    for i, r in enumerate(s["rounds"]):
        rid = key(r["id"])
        if r.get("reverted_reviewed"):
            if harness != "antigravity" and rid in live:
                raise ValueError("previously reverted turn returned; the review cursor was not moved")
        elif positions.get(rid) == len(kept) or harness == "codex" and rid in live:
            kept.append(r)
        elif rid in undone:
            gone.append(i)
        else:
            raise ValueError("native round identity prefix changed; the review cursor was not moved")
    if harness != "codex":
        return kept, gone, rounds
    # Older Codex readers skipped some turns. Keep the established review
    # order and append newly readable turns, even when they occurred earlier.
    known = {key(r["id"]) for r in kept}
    ordered = [live[key(r["id"])] for r in kept]
    return kept, gone, ordered + [r for r in rounds if key(r["id"]) not in known]


def _prune_changed_state(s: dict, tracked: list, changed: list, gone: list) -> None:
    """변경·되돌림된 미검토 턴의 스냅숏과 `deduped` 표시를 걷어 낸다(#442)."""
    if s.get("deduped"):
        live = {r["ref"] for r in tracked if not r.get("reverted_reviewed")}
        drop = {tracked[i]["ref"] for i in changed} | (set(s["deduped"]) - live)
        for ref in drop:
            s["deduped"].pop(ref, None)
        if not s["deduped"]:
            s.pop("deduped", None)
    # Completed reviews and their correction snapshots retain their original positions.
    first = max(s["reviewed_count"], min(changed[:1] + gone[:1]))
    s["snapshots"] = {t: v for t, v in s["snapshots"].items()
                      if v.get("repair_refs") or v["count"] <= first}


def _replay(s: dict, rounds: list, parsed: dict) -> tuple[int, int, int]:
    """대조는 현재 대화 순서로 하고 저장은 검토를 닫았던 자리 그대로 한다.
    검토한 턴은 원래 ID·해시를 남기고, 검토 전 취소된 턴만 버린다."""
    kept, gone, rounds = _apply_reverted(s, rounds, parsed)
    if s.get("rewound"):
        # A rewind into a Claude copy leaves the original tail intact until it goes on.
        later = [r["id"] for r in rounds[len(kept):]]
        if later == s["rewound"]["rounds"][:len(later)]:
            rounds = rounds[:len(kept)]
        else:
            del s["rewound"]
    harness = s["harness"]
    reopened, prior = _check_round_prefix(harness, kept, rounds, parsed)
    prefix = s["rounds"][:s["reviewed_count"]]
    retired = set()
    for i in gone:
        if i < len(prefix):
            retired.add(prefix[i]["ref"])
            prefix[i] = {**prefix[i], "reverted_reviewed": True}
    if s.get("codex_revert_pending") and not retired:
        raise ValueError("Codex successor does not confirm the reviewed turn was reverted")
    hidden = sum(bool(r.get("reverted_reviewed")) for r in prefix)
    waiting = {ref for item in s.get("repair_pending", {}).values() if item.get("resumed") for ref in item["refs"]}
    tracked, changed, resumed = _track_rounds(harness, s["conversation_id"], len(prefix) - hidden,
                                              rounds, prior, parsed, waiting)
    tracked.extend(reopened)
    appended = len(tracked) - len(prior)
    if hidden:
        current = iter(tracked)
        tracked = [r if r.get("reverted_reviewed") else next(current) for r in prefix] + list(current)
        changed = [i + hidden for i in changed]
    s["rounds"] = tracked
    _reopen_resumed(s, resumed, retired)
    # Only the next review needs the previous evidence. A rewind by itself
    # neither retracts a claim nor supplies evidence for the replacement. A turn that
    # only went on replaced nothing, whatever its step was used for before.
    undone = parsed.get("reverted", ())
    affected = retired | {r["ref"] for r in resumed
                          if conversation_state.sent_again(prior[conversation_state.round_identity(harness, r["id"])],
                                                           r, undone)}
    if affected:
        s["rewind_refs"] = sorted(affected | set(s.get("rewind_refs", ())))
        s.pop("rewind_shown", None)
    if changed or gone:
        _prune_changed_state(s, tracked, changed, gone)
    return appended, len(changed), len(gone)


_RULE_BOUNDS = {"turns_since": "since", "prompts_since": "prompts_since", "harness_since": "harness_since"}


def _pin_rules(s: dict, rules: dict | None, fresh: bool) -> None:
    """이 판독이 쓴 턴 규칙의 경계를 커서에 고정한다(`turn_rules`) — 추적을 시작하는 판독이 한 번 정한다
    (`fresh`). 아무것도 추적하지 않는 커서는 경계를 지니지 않는다: 갓 갈라진 사본의 파일에는 부모의 과거와
    자식의 UI 기록뿐이라 첫 포착이 한 턴도 읽지 못하는데, 그때 고정한 경계는 복제된 앞부분을 보기 전의
    것이다. 그 경계로 읽은 앞부분은 부모가 추적한 판과 갈라져 복제로 보이지 않는다. 그런 커서가 이미 지닌
    경계는 걷어 낸다."""
    if not rules:
        return
    tracking = bool(s["rounds"] or s.get("inherited"))
    for key, rule in _RULE_BOUNDS.items():
        if not tracking:
            s.pop(key, None)
        elif rule in rules and (fresh or key not in s):
            s[key] = rules[rule]


def _capture_apply(vault: Vault, p: Path, s: dict, parsed: dict, native_path: str, rules: dict | None) -> dict:
    """The read transcript into the cursor, under the state lock (`capture`)."""
    harness, conversation_id = s["harness"], s["conversation_id"]
    if adapters.get(harness).noninteractive(parsed):
        # Mechanism §9-4 3항. Rounds an earlier engine stored keep their review.
        s.update(excluded=harness + "_exec", capture_pending=False, capture_error=None,
                 transcript_path=native_path, native_fingerprint=parsed["native_fingerprint"])
        s.pop("capture_path", None)
        conversation_state.save_state(p, s)
        return {**current_view(vault, s, p), "appended": 0, "changed": 0}
    coverage = parsed["coverage"]
    if not s["rounds"]:
        s["coverage"] = coverage
    conversation_state.save_state(p, s)
    # ponytail: serialize tracking until its cursor is saved; use per-scope
    # locks if capture throughput matters.
    with conversation_state.locked_path(core.local_lock_path("osk-capture-prefix.lock", vault.root)):
        fresh = not (s["rounds"] or s.get("inherited"))
        rounds = _inherited_rounds(vault, s, parsed)
        appended, changed, gone = _replay(s, rounds, parsed)
        if appended and parsed.get("start_times") and "native_started_at" not in s:
            try:
                started = min(_iso_epoch(t) or 0 for t in parsed["start_times"])
                if developer.enabled_for(vault, {**s, "native_started_at": started}):
                    s["native_started_at"] = started
            except (OSError, OverflowError):
                pass  # No reliable start time. Continue ordinary capture.
        if appended or changed or gone:
            display.observe(s, rounds, parsed)
        _pin_rules(s, rules, fresh)
        if (appended or changed or gone) and s["rounds"]:
            token = conversation_state.snapshot(s)
            s["snapshots"].setdefault(token, {"count": len(s["rounds"]), "prompt_count": s["prompt_count"]})
        s["capture_pending"] = parsed["pending_tail"]
        s["capture_error"] = "; ".join(parsed["diagnostics"]) or None
        # Replace an established source only after identity and raw-prefix replay
        # succeed. A rejected explicit path must not poison later pathless retries.
        s["transcript_path"] = native_path
        s.pop("capture_path", None)
        s.pop("codex_revert_pending", None)
        s["coverage"] = coverage
        if s["capture_error"]:
            s["capture_failure_phase"], s["capture_refused"] = "read", False   # 쓰이는 중인 꼬리 — 다시 읽으면 풀린다
        else:
            s.pop("capture_read_engine", None)
        s["native_fingerprint"] = parsed["native_fingerprint"]
        conversation_state.save_state(p, s)
        return {**current_view(vault, s, p), "appended": appended, "changed": changed, "reverted": gone}


def tick(vault: Vault, harness: str, conversation_id: str) -> dict:
    """Count the actual hook event even with empty/unbound shared memory; never reset on resume."""
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
        s["prompt_count"] += 1
        n = s["prompt_count"] - s["reviewed_prompt_count"]
        conversation_state.save_state(p, s)
        current = current_view(vault, s, p)
        if harness == "codex" and (last_id := current["captured_through"]):
            # 되돌린 턴을 제외한 포착 위치와 종료 상태를 같은 판에서 넘긴다.
            last = next(r for r in reversed(s["rounds"]) if r["id"] == last_id)
            current["last_turn"] = (last_id, last.get("completion"))
        return {**current, "due": bool(current["repair_pending"]) or n > 0 and n % HARD in (SOFT, 0),
                "hard": n > 0 and n % HARD == 0, "unreviewed_prompts": n}


# 4.2 이전에는 ACK 뒤 영수증과 요약 발췌를 상시 다시 확인하고, 바뀌면 검토를 다시 열었다.
# 그 사유로 열린 복구 대기만 처음 볼 때 닫는다. 출처 정정으로 연 것(사유가 다르다)은 남긴다.
_RECHECK_REASONS = {"preserved target/source/hub receipt changed",
                    "reviewed summary excerpt no longer exists"}


def current_view(vault: Vault, s: dict, path: Path) -> dict:
    old = [token for token, repair in s.get("repair_pending", {}).items()
           if repair.get("reason") in _RECHECK_REASONS]
    for token in old:
        del s["repair_pending"][token]
    if old:
        conversation_state.save_state(path, s)
    return state_view(vault, s)


def turn_rules(s: dict) -> dict | None:
    """Claude의 새 턴 규칙(턴 도중 메시지, 멈춘 미완료 턴)은 이 엔진이 처음 추적한 뒤의
    턴부터다. 새 프롬프트가 도구 호출로 끝난 턴을 닫는 규칙(#218)도 그 규칙을 처음 쓴 엔진이
    추적한 뒤부터다(`prompts_since`). 하네스가 프롬프트로 보낸 알림과 되감기로 버린 갈래를
    가리는 규칙(#275·#235)도 그렇다(`harness_since`). 그 앞에 저장된 라운드는 저장된 경계와
    표현 그대로 다시 읽힌다. 모든 판독이 같은 규칙을 써야 저장된 경계가 바뀌지 않는다."""
    if s["harness"] != "claude":
        return None
    tracked = (s.get("inherited") or {}).get("rounds", []) + conversation_state.live_rounds(s)
    last = tracked[-1]["id"] if tracked else None
    return {"since": s.get("turns_since", last), "prompts_since": s.get("prompts_since", last),
            "harness_since": s.get("harness_since", last),
            "cuts": [r["cut"] for r in tracked if r.get("cut")], "now": time.time()}


def _copied_since(vault: Vault, s: dict, native_path: str) -> dict:
    """처음 포착하는 Claude 사본(resume·fork)의 새 규칙 경계 — 턴 규칙(`since`), 프롬프트
    규칙(`prompts_since`), 하네스 행 규칙(`harness_since`) 각각. 복제된 앞부분은 그 턴을 추적한 같은 scope 커서가 쓴 경계를
    따른다 — 새 규칙으로 읽으면 부모가 옛 규칙으로 추적한 턴과 경계·표현이 갈라진다. 그
    커서들의 경계 가운데 이 전사에서 가장 뒤에 오는 것을 쓴다. 부모가 갈래 지점 뒤로 이어
    추적했으면 그 경계는 사본에 없다 — 복제된 앞부분은 모두 그 앞이니, 경계까지 추적한
    라운드 가운데 사본에 있는 마지막 것이 경계다. 처음부터 새 규칙을 쓴 커서(경계 None)는 그대로다.
    부모가 저장한 절단 지점은 넘기지 않는다 — 사본에서도 행 시각의 12시간 공백이 같은
    자리를 나눈다. 프롬프트 경계는 부모가 턴 규칙으로 읽은 라운드다 — 유휴 닫기가 나눈
    라운드는 규칙 없는 판독에 없으므로, 찾은 턴 규칙으로 다시 읽어 찾는다(#233 리뷰)."""
    best = {"since": None, "prompts_since": None, "harness_since": None}
    rounds = transcripts.read(native_path, "claude", s["conversation_id"])["rounds"]
    if not rounds or not re.fullmatch(r"[0-9a-fA-F-]{36}", rounds[0]["id"].split(":")[0]):
        return best   # 복제는 원래 행 id(UUID)로만 알아본다 — _inherited_rounds와 같은 기준
    cursors = [([r["id"] for r in (owner.get("inherited") or {}).get("rounds", []) + conversation_state.live_rounds(owner)], owner)
               for owner, _landing in _scope_cursors(vault, s)]

    def latest(rounds: list, key: str) -> str | None:
        order, found = {r["id"]: i for i, r in enumerate(rounds)}, None
        for ids, owner in cursors:
            bound = owner.get(key, ids[-1] if ids else None)
            if bound in ids:
                bound = next((i for i in reversed(ids[:ids.index(bound) + 1]) if i in order), None)
            if bound in order and (found is None or order[bound] > order[found]):
                found = bound
        return found

    best["since"] = latest(rounds, "turns_since")
    ruled = transcripts.read(native_path, "claude", s["conversation_id"],
                             rules={"since": best["since"], "cuts": [], "now": time.time()})["rounds"]
    best["prompts_since"] = latest(ruled, "prompts_since")
    ruled = transcripts.read(native_path, "claude", s["conversation_id"],
                             rules={"since": best["since"], "prompts_since": best["prompts_since"],
                                    "cuts": [], "now": time.time()})["rounds"]
    best["harness_since"] = latest(ruled, "harness_since")
    return best


def source_clock(s: dict, missing: bool) -> bool:
    """원본이 없는 동안의 시계(#244). 처음 못 찾은 때를 적고, SOURCE_LOST_AFTER 동안 계속 없으면
    원본 소실로 닫는다 — 하루 묶음이 다시 포착하지 않고, 포착 오류·대기와 검토 대기에서 빠진다.
    검토하지 못한 원본 턴은 지우지 않고 그 처분(`source_lost.refs`)에 남긴다. 인용 기록으로 남은
    턴은 원본 없이도 검토할 수 있어 대기에 둔다. 원본을 찾으면 시계와 닫음을 푼다. 바꿨으면 True."""
    if not missing:
        changed = "source_missing_since" in s or "source_lost" in s
        s.pop("source_missing_since", None)
        s.pop("source_lost", None)
        return changed
    if s.get("source_lost"):
        return False
    now = time.time()
    if "source_missing_since" not in s:
        s["source_missing_since"] = now
        return True
    if now - s["source_missing_since"] < SOURCE_LOST_AFTER:
        return False
    resumed = [ref for item in s.get("repair_pending", {}).values() if item.get("resumed")
               for ref in item.get("refs", []) if raw.is_native(ref)]
    lost_refs = list(dict.fromkeys(
        [r["ref"] for r in s["rounds"][s["reviewed_count"]:] if raw.is_native(r["ref"])] + resumed))
    s["source_lost"] = {"since": s["source_missing_since"], "closed": now, "refs": lost_refs}
    s.update(capture_pending=False, capture_error=None)
    s.pop("capture_failure_phase", None)
    s.pop("capture_refused", None)
    s.pop("capture_path", None)
    return True


def _went_on_at(harness: str, path: str) -> float:
    """When the conversation last went on. The file's mtime says so for every harness but
    Claude Code, which rewrites a session file with no turn added (#464): a Claude file
    changed within ENDED_AFTER is dated by its last turn row, and by its mtime only when it
    holds none."""
    changed = Path(path).stat().st_mtime
    if harness == "claude" and time.time() - changed < ENDED_AFTER:
        at = transcripts.claude_last_turn_at(path)
        return changed if at is None else at
    return changed


def _tracked_turns(s: dict) -> set:
    return {conversation_state.turn_key(s["harness"], r["id"])
            for r in (s.get("inherited") or {}).get("rounds", []) + conversation_state.live_rounds(s)}


def _turns(s: dict, path: str, shared: set) -> tuple[int, int] | None:
    """이 대화의 원본 전사가 지닌 턴의 수와, 그 가운데 어느 커서도 추적하지 않는 턴의 수. 읽히지 않으면
    None이다 — 세지 못한 것을 다른 수로 대신하지 않는다. 턴은 그것을 연 원본 행으로 알아본다
    (`turn_key`). 제 커서가 추적하는 턴은 그대로 견주고, 다른 대화의 커서와는 **원본 행의 UUID로만**
    견준다(`shared`) — 사본이 부모와 나누는 것이 그것이고 `_copied_prefix`가 복제를 알아보는 기준이다.
    Antigravity의 단계 번호처럼 대화마다 다시 쓰이는 ID는 다른 대화의 것과 같아도 같은 턴이 아니다.

    같은 UUID를 다른 글로 지닌 사본의 턴과 다른 scope의 커서만 추적하는 턴은 추적된 것으로 센다. 포착이
    풀리면 그런 턴은 이 대화의 것으로 포착되므로 그때 이 수는 하한이다. 가리려면 포착의 판정(부모의 규칙
    경계로 다시 읽기, 내용 대조)을 보고서에서 되풀이해야 한다 — 크기를 말하는 수에 그 값을 치르지 않는다."""
    try:
        rounds = transcripts.read(path, s["harness"], s["conversation_id"], rules=turn_rules(s))["rounds"]
    except (OSError, ValueError):   # `transcripts.read` says a malformed transcript as ValueError
        return None
    own = _tracked_turns(s)
    keys = [conversation_state.turn_key(s["harness"], r["id"]) for r in rounds]
    return len(keys), sum(k not in own and (s["harness"], k) not in shared for k in keys)


def _source(vault: Vault, s: dict) -> tuple[str | None, bool | None, float | None]:
    """막힌 대화의 원본 전사 — `(경로, 이 기기에 있는가, 마지막으로 이어진 시각)`. 있는가는 있다(True)·
    없다(False)·알아내지 못했다(None)다: 같은 ID의 후보가 여럿이거나 읽을 권한이 없는 것은 없다는 뜻이
    아니다. 없다고 말하는 것은 없음을 본 때뿐이다."""
    try:
        found = locate_transcript(vault, s["harness"], s["conversation_id"],
                                  s.get("capture_path") or s.get("transcript_path"))
        return found, bool(found), _went_on_at(s["harness"], found) if found else None
    except FileNotFoundError:
        return None, False, None
    except (OSError, ValueError):
        return None, None, None


def blocked_kinds(vault: Vault, *, states: list[dict] | None = None) -> list[dict]:
    """포착이 막힌 대화를 종류별로 모은다(§9-3 3항) — 건수가 많은 종류부터. 종류는 엔진이 찾은 것
    (`failure_kind`)과 그 대화들이 풀리는 길(`_capture_recovery`의 `state`)이다. 종류마다 대화 수, 끝난
    대화 수(`ended` — 세션 안 검토가 다시 오지 않는다), 원본이 이 기기에 없음을 본 수(`missing`),
    있는지 알아내지 못한 수(`unseen`, `_source`)를 싣는다.

    막혀서 검토에 오르지 못한 일의 크기는 전사에서 센다: 원본 전사들이 지닌 턴(`held`)과 그 가운데 이
    vault의 어느 커서도 추적하지 않는 턴(`turns`, `_turns` — 턴 ID로 센 하한이다)이다. 훅이 센 사용자 입력은 그 수가 아니다 —
    훅이 돌기 전의 턴과 훅 없이 지난 턴이 빠진다. 원본이 없거나 읽히지 않아 세지 못한 대화는
    `uncounted`로 따로 세고, 그 대화들에 대해서만 훅이 센 미검토 입력(`prompts`)을 하한으로 싣는다.
    포착하지 못한 턴은 원본 전사에만 있다: 원본이 남아 있는 동안은 잃은 것이 없고, 없으면 되찾지
    못한다. 읽기만 한다 — 막힌 대화의 전사를 하나씩 읽으므로 막힌 대화가 많으면 그만큼 걸린다."""
    now, kinds = time.time(), {}
    if states is None:
        states = [s for s, _saved in conversation_state.cursors(vault)]
    shared = {(s["harness"], key) for s in states for key in _tracked_turns(s) if raw.UUID_RE.fullmatch(key)}
    for s in states:
        if not s.get("capture_error"):
            continue
        advice = _capture_recovery(vault, s)
        key = conversation_state.failure_kind(s["capture_error"]), advice["state"]
        row = kinds.setdefault(key, {"kind": key[0], "state": key[1], "next_action": advice["next_action"],
                                     "harnesses": [], "conversations": 0, "ended": 0, "missing": 0, "unseen": 0,
                                     "held": 0, "turns": 0, "uncounted": 0, "prompts": 0})
        found, there, went_on = _source(vault, s)
        counted = _turns(s, found, shared) if there else None
        row["conversations"] += 1
        row["missing"] += there is False
        row["unseen"] += there is None
        row["ended"] += went_on is not None and now - went_on >= ENDED_AFTER
        row["held"], row["turns"] = row["held"] + (counted or (0, 0))[0], row["turns"] + (counted or (0, 0))[1]
        row["uncounted"] += counted is None
        row["prompts"] += 0 if counted else max(0, s["prompt_count"] - s["reviewed_prompt_count"])
        if s["harness"] not in row["harnesses"]:
            row["harnesses"].append(s["harness"])
    return sorted(kinds.values(), key=lambda r: (-r["conversations"], r["kind"]))


def ended_source(vault: Vault, s: dict) -> str | None:
    """This device's transcript of a conversation that has gone quiet. A worker without
    the conversation reads its unreviewed turns there; a conversation still running keeps
    its own review cadence, where the turns are already in context."""
    try:
        path = locate_transcript(vault, s["harness"], s["conversation_id"],
                                  s.get("capture_path") or s["transcript_path"])
        if path and time.time() - _went_on_at(s["harness"], path) >= ENDED_AFTER:
            return path
    except (OSError, ValueError):
        pass
    return None


def review_queue(vault: Vault):
    """One read per cursor. Even excluded runs can have stored rounds from an earlier engine."""
    for s in conversation_state.inventory(vault):
        view = state_view(vault, s)
        refs = view["pending_refs"]
        source = ended_source(vault, s) if refs else None
        eligible = sum(1 for ref in refs if source or not raw.is_native(ref))
        yield s, view, source, eligible


def _iso_epoch(value) -> float | None:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / 1000 if value > 1e11 else float(value)
    return None


def epoch_to_kst_date(at: float) -> str:
    """epoch 초 → KST `YYYY-MM-DD`(Mechanism §2 2항)."""
    return datetime.fromtimestamp(at, core.KST).strftime("%Y-%m-%d")


def _iter_chunks(path: Path, size: int = 4 << 20):
    """줄 경계에 맞춘 바이트 청크 — 대용량 전사를 적은 메모리로 C-레벨 검색한다."""
    with native_io.open_native(path) as stream:
        while chunk := stream.read(size):
            if not chunk.endswith(b"\n"):
                chunk += stream.readline()
            yield chunk


def _chunk_rows(chunk: bytes, needle: bytes):
    """`chunk` 안에서 `needle`이 든 줄마다 JSON 객체로 푼다. 깨진 줄은 건너뛴다."""
    pos = 0
    while (at := chunk.find(needle, pos)) >= 0:
        ls = chunk.rfind(b"\n", 0, at) + 1
        le = chunk.find(b"\n", at)
        if le < 0:
            le = len(chunk)
        pos = le + 1
        try:
            row = json.loads(chunk[ls:le])
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def _claude_epochs(native_path: str, want: set[str]) -> dict[str, float]:
    disk = native_io.on_disk(native_path)
    if not disk:
        return {}
    found, rem = {}, set(want)
    try:
        for chunk in _iter_chunks(disk):
            for uid in list(rem):
                for row in _chunk_rows(chunk, uid.encode()):
                    if row.get("uuid") == uid and (ep := _iso_epoch(row.get("timestamp"))) is not None:
                        found[uid] = ep
                        rem.discard(uid)
                        break
            if not rem:
                break
    except (OSError, ValueError):
        pass
    return found


def _codex_epochs(native_path: str | None, sid: str, want: set[str]) -> dict[str, float]:
    found, rem = {}, set()
    for tid in want:
        if re.match(core.RID_RE, tid):
            found[tid] = int(tid.replace("-", "")[:12], 16) / 1000
        else:
            rem.add(tid)
    if not rem or not (native_path and native_io.on_disk(native_path)):
        return found
    try:
        for line in transcripts.native_lines(native_path, "codex", sid):
            if not any(t.encode() in line for t in rem):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            p = row.get("payload") if isinstance(row, dict) else None
            tid = p.get("turn_id") if isinstance(p, dict) else None
            if tid in rem and (ep := _iso_epoch(row.get("timestamp"))) is not None:
                found[tid] = ep
                rem.discard(tid)
                if not rem:
                    break
    except (OSError, ValueError):
        pass
    return found


def _antigravity_entries(native_path: str, want: set[str]) -> dict[str, list[tuple[float, str]]]:
    """Antigravity `USER_INPUT` 행을 파일 순서대로 `(epoch, user_sha256)` 목록으로 모은다."""
    disk = native_io.on_disk(native_path)
    if not disk:
        return {}
    entries: dict[str, list[tuple[float, str]]] = {}
    try:
        for chunk in _iter_chunks(disk):
            for row in _chunk_rows(chunk, b'"USER_INPUT"'):
                if row.get("type") == "USER_INPUT" and row.get("step_index") is not None:
                    key = str(row["step_index"])
                    if key in want and (ep := _iso_epoch(row.get("created_at"))) is not None:
                        words = transcripts.antigravity_user(row.get("content"))
                        sha = core.sha256_bytes(words.encode("utf-8"))
                        entries.setdefault(key, []).append((ep, sha))
    except (OSError, ValueError):
        pass
    return entries


def _antigravity_epochs(native_path: str, want: set[str]) -> dict[str, float]:
    return {k: rows[-1][0] for k, rows in _antigravity_entries(native_path, want).items() if rows}


def antigravity_cited_dates(native_path: str | None,
                            items: list[tuple[str, str | None]]) -> dict[tuple[str, str | None], str]:
    """과거 Antigravity 인용의 원본 날짜 복원(#442) — rewind로 같은 `step_index`가 재사용될 수
    있으므로 `user_sha256`으로 당시 세대를 가르고, 날짜가 하나로 확정될 때만 돌려준다."""
    if not native_path or not items:
        return {}
    entries = _antigravity_entries(native_path, {t for t, _ in items})
    out: dict[tuple[str, str | None], str] = {}
    for turn, user_sha in set(items):
        rows = entries.get(turn) or []
        if not rows:
            continue
        matched = ([epoch_to_kst_date(ep) for ep, sha in rows if sha == user_sha]
                   if user_sha is not None else [epoch_to_kst_date(ep) for ep, _ in rows])
        if len(set(matched)) == 1:
            out[(turn, user_sha)] = matched[0]
    return out


def _kiro_epochs(native_path: str, want: set[str]) -> dict[str, float]:
    disk = native_io.on_disk(native_path)
    if not disk:
        return {}
    found, rem = {}, set(want)
    try:
        for chunk in _iter_chunks(disk):
            for row in _chunk_rows(chunk, b'"turn_start"'):
                p = row.get("payload")
                if isinstance(p, dict) and p.get("type") == "turn_start":
                    eid = p.get("executionId")
                    if eid in rem and (ep := _iso_epoch(row.get("timestamp"))) is not None:
                        found[eid] = ep
                        rem.discard(eid)
            if not rem:
                break
    except (OSError, ValueError):
        pass
    return found


def turn_epochs(harness: str, sid: str, native_path: str | None, turn_ids: set[str]) -> dict[str, float]:
    """대화 한 벌에서 턴 ID 집합의 원래 시각(epoch 초)을 읽는다(#442).
    `turn_ids`는 `conversation_state.turn_key` 정규화 ID다. 모른 턴은 빠진다."""
    keys = {conversation_state.turn_key(harness, t) for t in turn_ids if t}
    if not keys:
        return {}
    if harness == "codex":
        return _codex_epochs(native_path, sid, keys)
    if not native_path:
        return {}
    if harness == "claude":
        return _claude_epochs(native_path, keys)
    if harness == "antigravity":
        return _antigravity_epochs(native_path, keys)
    if harness == "kiro":
        return _kiro_epochs(native_path, keys)
    return {}


def turn_dates(harness: str, sid: str, native_path: str | None, turn_ids: set[str]) -> dict[str, str]:
    """`turn_epochs` → `{turn_id: 'YYYY-MM-DD'}`(KST)."""
    return {k: epoch_to_kst_date(v) for k, v in turn_epochs(harness, sid, native_path, turn_ids).items()}


def turn_date(harness: str, sid: str, native_path: str | None, turn_id: str) -> str | None:
    """단일 턴의 원래 날(`YYYY-MM-DD`, KST) — 알 수 없으면 None."""
    key = conversation_state.turn_key(harness, turn_id)
    return turn_dates(harness, sid, native_path, {key}).get(key)


def _antigravity_turn_at(native_path: str, sid: str, want: set[str], bounded: bool) -> float | None:
    found = {}
    try:
        for line in transcripts.native_lines(native_path, "antigravity", sid):
            if b'"USER_INPUT"' not in line:
                continue
            row = json.loads(line)
            if row.get("type") == "USER_INPUT" and row.get("step_index") is not None and isinstance(row.get("created_at"), str):
                key = str(row["step_index"])
                if key in want:
                    found[key] = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")).timestamp()
    except (OSError, ValueError):
        return None
    if bounded and not want <= found.keys():
        return None
    return min(found.values()) if found else None


def _claude_turn_at(native_path: str, sid: str, want: set[str], bounded: bool) -> float | None:
    found = []
    try:
        for line in transcripts.native_lines(native_path, "claude", sid):
            for uuid in [u for u in want if u.encode() in line]:
                row = json.loads(line)
                if row.get("uuid") == uuid and isinstance(row.get("timestamp"), str):
                    found.append(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp())
                    want.discard(uuid)
            if not want:
                break
    except (OSError, ValueError):
        return None
    if bounded and want:
        return None
    return min(found) if found else None


def turn_at(s: dict, native_path: str | None, refs: list[str] | None = None) -> float | None:
    """다음에 검토할 턴의 원래 시각(epoch 초). 복구 대기면 그 대상 가운데 가장 이른 턴이다.
    `refs`를 주면 그 턴들 가운데 가장 이른 시각이고, 한 턴이라도 모르면 None이다 — 증거 조회가
    그보다 늦은 시각에서 멈추면 그 턴의 영수증을 놓친다(#227).
    Codex 턴 id는 UUIDv7이라 id에서 읽고, Claude는 원본 전사에서 그 사용자 발화 행의 시각을
    읽는다. 알 수 없으면 None."""
    if refs is not None:
        wanted = set(refs)
        ids = [r["id"] for r in s["rounds"] if r["ref"] in wanted]
        if len(ids) != len(wanted):
            return None
    else:
        repair = {ref for r in (s.get("repair_pending") or {}).values() for ref in r.get("refs", [])}
        ids = ([r["id"] for r in s["rounds"] if r["ref"] in repair] if repair else
               [s["rounds"][s["reviewed_count"]]["id"]] if s["reviewed_count"] < len(s["rounds"]) else [])
    if not ids:
        return None
    if s["harness"] == "codex":
        turns = [i.rsplit(":", 1)[-1] for i in ids]
        if not all(re.match(core.RID_RE, t) for t in turns):
            return None
        return min(int(t.replace("-", "")[:12], 16) / 1000 for t in turns)
    if s["harness"] == "antigravity" and native_path:
        return _antigravity_turn_at(native_path, s["conversation_id"], {i.split(":", 1)[0] for i in ids}, refs is not None)
    if s["harness"] == "claude" and native_path:
        return _claude_turn_at(native_path, s["conversation_id"], {i.split(":", 1)[0] for i in ids}, refs is not None)
    return None


class SubagentEvent(Exception):
    """Codex subagent hooks send the root session_id with the child's rollout. Not a
    ValueError: no fallback may record it in the root conversation's state."""


def hook_source(vault: Vault, env: dict) -> tuple[str, str, str | None]:
    """Locate only the caller's native transcript, never another conversation's backlog."""
    sid = adapters.session_id(env)
    path = env.get("transcript_path")
    if not sid:
        raise ValueError("hook has no actual conversation ID; capture not acknowledged")
    harness = adapters.detect(env, sid, path)
    candidates = []
    if not path:
        for kind in ([harness] if harness else list(adapters.NAMES)):
            conversation_state.conversation_key(vault, kind, sid)
            saved = locate_transcript(vault, kind, sid, status(vault, kind, sid).get("transcript_path"))
            if saved:
                candidates.append((kind, saved))
        if len(candidates) == 1:
            harness, path = candidates[0]
        elif len(candidates) > 1:
            raise ValueError("multiple transcripts for this ID; provide explicit harness/transcript_path")
    if not harness:
        raise ValueError("native harness/transcript unavailable; provide harness and transcript_path")
    conversation_state.conversation_key(vault, harness, sid)
    reason = adapters.get(harness).subagent(path, sid) if path and Path(path).is_file() else None
    if reason:
        raise SubagentEvent(reason)
    return harness, sid, path


def recent_transcript(vault: Vault, harness: str) -> str | None:
    """이 vault가 가장 최근에 포착한 그 하네스 대화의 전사 — `doctor`가 판본을 읽는다.
    상태를 쓰지 않는다."""
    probe = conversation_state.state_path(vault, harness, "inventory")
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    dated = []
    for p in probe.parent.glob(prefix + "*.json"):
        try:
            dated.append((p.stat().st_mtime_ns, p))
        except OSError:
            continue                     # 그 사이 사라진 상태
    for _, p in sorted(dated, reverse=True):
        try:
            s = conversation_state.read_cursor(p)
        except (OSError, ValueError):
            continue
        path = s.get("transcript_path") if isinstance(s, dict) and s.get("harness") == harness else None
        if isinstance(path, str) and Path(path).is_file():
            return path
    return None


def hook_capture(vault: Vault, env: dict, session: str) -> dict:
    harness, sid, path = hook_source(vault, env)
    return capture(vault, harness, sid, path, session, env.get("space"), cwd=env.get("cwd"))


def hook_land(vault: Vault, env: dict, session: str) -> dict:
    """SessionStart's part of `capture`: pin the conversation's landing (`_land`) so its first
    turn cites and reviews under it, without parsing the transcript — a resumed or compacted
    one takes seconds (#192); the hooks' worker captures. A refused landing is kept as capture
    keeps it. Returns the saved view: the turns as of the last capture."""
    harness, sid, path = hook_source(vault, env)
    with conversation_state.state_lock(vault, harness, sid) as p:
        s = conversation_state.load_state(vault, p, harness, sid)
        try:
            _land(vault, s, path, session, env.get("space"), env.get("cwd"))
        except Exception as exc:      # 격리: 착지의 실패를 상태에 적는다 — 훅은 계속한다
            return _capture_failed(vault, p, s, exc, "landing")
        conversation_state.save_state(p, s)
        return current_view(vault, s, p)


def capture_due(vault: Vault, harness: str, conversation_id: str, transcript_path: str | None) -> bool:
    """Is there anything new for `capture`? A stat, never a read — the hooks hand a capture
    to their worker only then (#192). A new conversation's named transcript that does not exist
    yet (before its first turn is written) has nothing to capture: the worker would count it
    missing after this prompt's tick, and a later hook's worker captures it. A tracked
    conversation's file that left the named path is the worker's to find by ID
    (`locate_transcript`) or to record missing."""
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
    if transcript_path and not os.path.exists(transcript_path):
        return bool(s["rounds"] or s.get("native_fingerprint"))
    if s["capture_pending"] or s["capture_error"] or not s.get("native_fingerprint") or not transcript_path:
        return True
    try:
        return transcripts.native_fingerprint(transcript_path, harness, conversation_id) != s["native_fingerprint"]
    except (OSError, ValueError):
        return True
