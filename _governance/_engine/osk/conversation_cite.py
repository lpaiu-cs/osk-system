"""osk.conversation_cite — 원본 턴을 근거로 인용하고 다시 읽는다 (Mechanism §9 9항).

대화의 한 턴을 인용 기록의 라운드로 남기고(`cite`), 검토할 턴과 인용한 턴을 원본에서 읽어 온다."""
from __future__ import annotations
import re
from pathlib import Path
from . import (conversation_capture, conversation_state, core, harness as adapters, raw, raw_view, secrets, transcripts,
               turn_replay)
from .errors import WriteError
from .vault import Vault


def _resolve_bare_conversation(vault: Vault, sid: str) -> tuple[str, str]:
    if not sid or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", sid):
        raise WriteError("conversation must be <harness>/<conversation ID> (e.g., claude/abc123)")
    hits = conversation_state.find_by_id(vault, sid)
    if not hits:
        for h in adapters.NAMES:
            try:
                found = conversation_capture.locate_transcript(vault, h, sid, None)
            except (OSError, ValueError):
                continue
            if found and Path(found).is_file():
                hits.append(h)
    if len(hits) == 1:
        return hits[0], sid
    if len(hits) > 1:
        raise WriteError(
            f"Multiple harnesses have a conversation with ID `{sid}`. Specify `<harness>/{sid}` to identify "
            "the one you mean.",
            [f"Candidates: {', '.join((f'{h}/{sid}' for h in sorted(hits)))}"])
    raise WriteError(
        f"No local conversation matches `{sid}`. Set conversation to <harness>/<conversation ID> (e.g., "
        f"claude/{sid}).")


def _conversation(vault: Vault, value: str) -> tuple[str, str]:
    """`<harness>/<conversation ID>` — the pair the hooks show the session.
    슬래시 없는 맨 `<conversation_id>`도 로컬에서 유일하게 매칭되면 자동 보완한다."""
    text = (value or "").strip() if isinstance(value, str) else ""
    if "/" not in text:
        return _resolve_bare_conversation(vault, text)
    harness, _, sid = text.partition("/")
    try:
        conversation_state.conversation_key(vault, harness, sid)
    except ValueError as e:
        raise WriteError(str(e)) from e
    return harness, sid


def cite(vault: Vault, conversation: str, quote: str | None = None, turn: str | int | None = None,
         note: str | None = None, session: str | None = None, space: str | None = None,
         user: str | None = None) -> dict:
    """Keep one original turn as evidence (시행령 §2 2항 · Mechanism §9 9항). The engine
    copies the user's words from the harness transcript and keeps the agent's reply as
    location and hash; the caller names the turn and never resends its text."""
    harness, sid = _conversation(vault, conversation)
    # 큰 원본을 읽는 동안 이 대화의 훅이 기다리지 않게 커서만 잠그고 읽는다. 인용은 커서를 바꾸지 않고,
    # 같은 턴을 두 번 적지 않는 일은 변경 잠금 안의 `raw.append_rounds`가 맡는다.
    with conversation_state.state_lock(vault, harness, sid) as p:
        s = conversation_state.load_state(vault, p, harness, sid)
    return _cite(vault, s, harness, sid, quote, turn, note, session, space, user)


def _load_cite_turns(source: str, harness: str, sid: str, s: dict) -> list[dict]:
    parsed = transcripts.read(source, harness, sid, rules=conversation_capture.turn_rules(s))
    shown = parsed.get("dialogue_v1") or {}
    turns = [{"id": conversation_state.turn_key(harness, r["id"]), "user": shown.get(r["id"], r)["user"],
              "agent": shown.get(r["id"], r)["agent"], "owner": r.get("origin_conversation_id") or sid}
             for r in parsed["rounds"]]
    tail = parsed.get("tail")
    if tail and tail.get("user") and conversation_state.turn_key(harness, tail["id"]) not in {t["id"] for t in turns}:
        turns.append({"id": conversation_state.turn_key(harness, tail["id"]), "user": tail["user"], "agent": None, "owner": sid})
    return turns


def spoken_turns(vault: Vault, conversation: str) -> list[dict] | None:
    """The completed turns of a conversation that carry the user's words, from this device's
    transcript: `{turn, ref, turn_date, user}` each, in order. None when the transcript is not on
    this device. Nothing is written. For a caller that must name a turn to `cite` and holds only
    the conversation. Every `ref` it gives can be read with `read_turns`: the open last turn, which
    `cite` accepts and `read_turns` does not, is left out."""
    harness, sid = _conversation(vault, conversation)
    with conversation_state.state_lock(vault, harness, sid) as p:
        s = conversation_state.load_state(vault, p, harness, sid)
    source = conversation_capture.locate_transcript(vault, harness, sid, s.get("capture_path") or s["transcript_path"])
    if not (source and Path(source).is_file()):
        return None
    turns = [t for t in _load_cite_turns(source, harness, sid, s) if t["user"].strip() and t["agent"] is not None]
    dates = conversation_capture.turn_dates(harness, sid, source, {t["id"] for t in turns})
    return [{"turn": t["id"], "ref": raw.native_ref(harness, t["owner"], t["id"]),
             "turn_date": dates.get(t["id"]), "user": t["user"]} for t in turns]


def _match_turn_id(turns: list[dict], s: dict, harness: str, raw_turn: str) -> list[tuple[int, dict]]:
    if raw.is_native(raw_turn):
        return [(i, t) for i, t in enumerate(turns)
                if raw.native_ref(harness, t["owner"], t["id"]) == raw_turn]
    key = conversation_state.turn_key(harness, raw_turn)
    matched = [(i, t) for i, t in enumerate(turns) if t["id"] == key]
    if not matched and len(key) >= conversation_state.SHORT_ID:
        # A review range names its turns by a prefix unique among the tracked turns
        # (`conversation_state.short_ids`, #219), so it resolves among those alone — not a fork parent's turn
        # or the open tail. An exact ID wins, so a short step number ("2") never matches "20".
        tracked = {conversation_state.turn_key(harness, r["id"]) for r in conversation_state.live_rounds(s)}
        matched = [(i, t) for i, t in enumerate(turns) if t["id"] in tracked and t["id"].startswith(key)]
    return matched


def _select_turn(turns: list[dict], s: dict, harness: str, quote, turn) -> tuple[dict, int]:
    # Antigravity step IDs can arrive as 0 or "0". Only -N counts back from the latest.
    key = str(turn).strip() if turn is not None else ""
    # "-N" and the default latest count the user's turns: a round a harness notice started
    # has no words of theirs to cite (#275).
    spoken = [(i, t) for i, t in enumerate(turns) if t["user"].strip()]
    if re.fullmatch(r"-[0-9]+", key) and (n := int(key)) < 0:
        matched = spoken[n:n + 1 or None] if -n <= len(spoken) else []
    elif key:
        matched = _match_turn_id(turns, s, harness, key)
    elif quote and quote.strip():
        needle = " ".join(quote.split())
        matched = [(i, t) for i, t in enumerate(turns) if needle in " ".join(t["user"].split())]
    else:
        matched = spoken[-1:]
    if len(matched) != 1:
        pool = [t for _, t in matched] if matched else turns
        seen = [f"{t['id']}: {' '.join(t['user'].split())[:40]}" for t in pool[-5:]]
        raise WriteError(f"{len(matched)} turns match; narrow by quote or turn. Candidates: {seen}")
    at, target = matched[0]
    return target, at


def _resolve_user_words(turns: list[dict], at: int) -> tuple[str, str | None, str | None]:
    """사용자 발화가 없는 턴(#442)은 가장 가까운 앞선 사용자 발화를 싣고 그 턴 ID를 함께 돌려준다."""
    if turns[at]["user"].strip():
        return turns[at]["user"], None, None
    for prev in reversed(turns[:at]):
        if prev["user"].strip():
            return prev["user"], prev["id"], prev["owner"]
    raise WriteError("this turn has no user words and no earlier user turn to carry them")


def _cite_record(vault: Vault, s: dict, harness: str, sid: str, owner: str) -> str:
    if owner == sid:
        return s["record"]
    # A fork parent's turn keeps its owner: the citation names the parent and joins
    # the parent's record, so the parent citing the same turn reuses that round.
    with conversation_state.state_lock(vault, harness, owner) as pp:
        return conversation_state.load_state(vault, pp, harness, owner)["record"]


def _cite_meta(harness: str, owner: str, rid: str, source: str | None, agent: str | None, by: str,
               words: str, user_turn: str | None, user_owner: str | None, tdate: str | None) -> dict:
    meta = {"harness": harness, "conversation": owner, "turn": rid, "source": source,
            "agent_sha256": core.sha256_bytes(agent.encode("utf-8")) if agent else None, "user_by": by}
    if user_turn is not None:
        meta["user_turn"] = user_turn
        if user_owner and user_owner != owner:
            meta["user_conversation"] = user_owner
    if tdate is not None:
        meta["turn_date"] = tdate
    else:
        # 원본 턴 날짜가 없는 호출자 제공 인용도 재사용 시 같은 관측 날짜를 유지한다.
        meta["cited_date"] = core.now_kst()[:10]
    if by == "engine":
        # The words the engine copied: the same turn ID with other words is other evidence. A
        # caller's recollection is not the turn's words and does not decide that.
        meta["user_sha256"] = core.sha256_bytes(words.encode("utf-8"))
    return meta


def _apply_reused(out: dict, kept: dict, by: str, meta: dict, tdate: str | None, note) -> str | None:
    # The record is append-only: report what it holds, and what this read saw apart.
    out.update(user_by=kept.get("user_by"), agent_sha256=kept.get("agent_sha256"))
    kept_date = kept.get("turn_date") or tdate
    if kept_date:
        out["turn_date"] = kept_date
    if kept.get("user_turn"):
        out["user_turn"] = kept["user_turn"]
    else:
        out.pop("user_turn", None)
    seen = {k: v for k, v in (("user_by", by), ("agent_sha256", meta["agent_sha256"])) if kept.get(k) != v}
    if seen:
        out["observed"] = seen
    if (note or "").strip():
        out["note_saved"] = False
    return kept.get("cited_date")


def _observation_line(out: dict, fallback_date: str | None = None) -> str:
    """`# 관측` 절에 바로 복사해 넣을 수 있는 1줄 양식(#455).
    원본 `turn_date`와 최초 인용 `cited_date`가 모두 없는 구버전 기록은 날짜 미상 자리를 표시한다."""
    day = out.get("turn_date") or fallback_date or "<YYYY-MM-DD>"
    return f"- {day} · `{out['coordinate']}` — <what the turn showed>"


def _cite(vault: Vault, s: dict, harness: str, sid: str, quote, turn, note, session, space, user) -> dict:
    session = session or s["session"]
    # 인용 기록은 루트 `_cited/` 한 자리다(헌법 4조 3항) — 인용에 착지도 결속도 필요 없다. 훅이나
    # `integration capture`가 아직 세션을 적지 못한 대화도 원본 전사가 있거나 호출자가 `user=`로
    # 원문을 넘기면 인용할 수 있다(#424). 대화의 착지(`s["space"]`)는 검토의 문맥일 뿐이고, `space`는 호환 인자다.
    source = conversation_capture.locate_transcript(vault, harness, sid, s.get("capture_path") or s["transcript_path"])
    if not (source and Path(source).is_file()):
        source = None
    if user is not None and source:
        raise WriteError("the original transcript is readable; name the turn by quote or turn")
    user_turn = user_owner = tdate = None
    if user is None:
        if not source:
            raise WriteError("original transcript unavailable; check the <harness>/<conversation_id> "
                             "from SessionStart or pass user= to keep caller-supplied words")
        turns = _load_cite_turns(source, harness, sid, s)
        target, at = _select_turn(turns, s, harness, quote, turn)
        words, user_turn, user_owner = _resolve_user_words(turns, at)
        rid, agent, by, owner = target["id"], target["agent"], "engine", target["owner"]
        tdate = conversation_capture.turn_date(harness, sid, source, rid)
    else:
        if not user.strip():
            raise WriteError("user= needs the words to keep")
        words, agent, by, owner = user, None, "caller", sid
        key = str(turn).strip() if turn is not None else ""
        if raw.is_native(key):
            rid = conversation_state.turn_key(harness, key.split(":", 3)[-1])
            if not rid or raw.native_ref(harness, sid, rid) != key:
                raise WriteError(f"expected a native turn of {harness}/{sid}")
        elif key and not re.fullmatch(r"-[0-9]+", key):
            rid = conversation_state.turn_key(harness, key)
        else:
            # Without the transcript a relative position cannot identify an original turn.
            rid = "caller-" + core.sha256_bytes(user.encode("utf-8")).removeprefix("sha256:")[:16]
    meta = _cite_meta(harness, owner, rid, source, agent, by, words, user_turn, user_owner, tdate)
    record = _cite_record(vault, s, harness, sid, owner)
    result = raw.append_rounds(vault, session, record, [{"user": words, "agent": (note or "").strip()}], cited=meta)
    out = {"ok": True, "round_ref": result["round_refs"][0], "path": result["path"],
           "index": result["indices"][0],
           # 근거 줄에 쓸 좌표 — 기록 이름 해시의 앞자리와 라운드(Mechanism §8 9항)
           "coordinate": raw.coordinate(vault, result["path"], result["indices"][0]),
           "turn": rid, "reused": result.get("reused", False),
           "user_by": by, "agent_sha256": meta["agent_sha256"], "filtered": result["filtered"],
           **({"binding": result["binding"]} if "binding" in result else {})}
    if user_turn is not None:
        out["user_turn"] = user_turn
    if tdate is not None:
        out["turn_date"] = tdate
    if result.get("supersedes"):
        out["supersedes"] = result["supersedes"]   # the turn's words changed since that citation
    obs_fallback = _apply_reused(out, result["cited"], by, meta, tdate, note) if out["reused"] else meta.get("cited_date")
    out["observation_line"] = _observation_line(out, obs_fallback)
    return out


REVIEW_SIDES = (1500, 1500)  # 묶음 읽기의 턴당 발화·응답 상한 — 15턴이면 45k자 안팎(10-22 사용자 결정, #219)


def read_review(vault: Vault, conversation: str, through: str, query: str | None = None,
                max_chars: int | None = None) -> dict:
    """The turns one review covers, in one call: each turn's words and response within
    REVIEW_SIDES, so a reviewer whose context lost them (compaction) reads only that range.
    Nothing is written."""
    harness, sid = _conversation(vault, conversation)
    with conversation_state.state_lock(vault, harness, sid) as p:
        s = conversation_state.load_state(vault, p, harness, sid)
    try:
        refs = conversation_state.review_refs(s, through)
    except ValueError as e:
        raise WriteError(str(e)) from e
    if len(refs) > conversation_state.MAX_REVIEW_ROUNDS:
        # A capture snapshot spans every unreviewed turn; a review reads the bounded one it was given.
        raise WriteError(f"this snapshot covers {len(refs)} turns; read the through the review prompt gave "
                         f"(at most {conversation_state.MAX_REVIEW_ROUNDS})")
    sides: tuple[int, int] | None = REVIEW_SIDES
    turn_budget = sum(REVIEW_SIDES)
    if isinstance(max_chars, int) and not isinstance(max_chars, bool) and max_chars < sum(REVIEW_SIDES):
        if max_chars < 200:
            raise WriteError("review max_chars must be at least 200")
        if max_chars < 400:
            sides, turn_budget = None, max_chars
        else:
            half = max_chars // 2
            sides, turn_budget = (half, half), 2 * half
    native = [ref for ref in refs if raw.is_native(ref)]
    seen = ({t["ref"]: t for t in read_turns(vault, native, max_chars=turn_budget, view="review",
                                             query=query, sides=sides, state=s)["turns"]} if native else {})
    short = conversation_state.short_ids(s)
    turns = [{"short": short(ref), **(seen.get(ref) or raw.read_round(vault, ref, max_chars=turn_budget,
                                                                      view="review", query=query,
                                                                      sides=sides))} for ref in refs]
    return {"ok": True, "through": through, "range": conversation_state.range_text(s, refs), "turns": turns}


def _load_read_conversation(vault: Vault, harness: str, sid: str, wanted: set[str], s: dict | None) -> tuple:
    if s is None:
        with conversation_state.state_lock(vault, harness, sid) as p:
            s = conversation_state.load_state(vault, p, harness, sid)
    source = conversation_capture.locate_transcript(vault, harness, sid, s.get("capture_path") or s["transcript_path"])
    if not (source and Path(source).is_file()):
        raise WriteError(f"the transcript of {harness}/{sid} is not on this device")
    parsed = transcripts.read(source, harness, sid, rules=conversation_capture.turn_rules(s))
    shown = parsed.get("dialogue_v1") or {}
    reverted = parsed.get("reverted") or ()
    waiting = set(conversation_state.pending_refs(s))
    tracked = {conversation_state.turn_key(harness, r["id"]): (r, reverted if r["ref"] in waiting else ())
               for r in conversation_state.live_rounds(s) if raw.is_native(r["ref"])}
    turns = [(conversation_state.turn_key(harness, r["id"]), now, shown.get(r["id"], r),
              r.get("origin_conversation_id") or sid)
             for r, now in zip(parsed["rounds"], conversation_capture.reading(s, parsed).turns)]
    dates = conversation_capture.turn_dates(harness, sid, source, wanted)
    return tracked, turns, dates


def read_turns(vault: Vault, refs: list, max_chars: int = 6000, view: str = "review",
               query: str | None = None, *, sides: tuple[int, int] | None = None, state: dict | None = None) -> dict:
    """Original turns from this device's transcript, for a reviewer without the conversation.
    Only the named turns are read, never the whole conversation; each names the turn
    before it as `previous`, for earlier context only when a judgment needs it
    (Mechanism §9-4 3항). Nothing is written. `state` is the cursor the caller chose these
    turns of one conversation from: a capture since then must not hide that they changed."""
    if view not in {"review", "full"} or not isinstance(refs, list) or not 1 <= len(refs) <= conversation_state.MAX_REVIEW_ROUNDS:
        raise WriteError(f"1..{conversation_state.MAX_REVIEW_ROUNDS} original-turn refs and view review|full are required")
    if sides is not None and view != "review":
        raise WriteError("sides apply only to view=review")
    parsed_refs = []
    wanted_by_conv: dict[tuple[str, str], set[str]] = {}
    for ref in refs:
        parts = ref.split(":", 3) if raw.is_native(ref) else []
        if len(parts) != 4:
            raise WriteError("ref must be native:<harness>:<conversation ID>:<turn ID>")
        _, harness, sid, turn = parts
        parsed_refs.append((ref, harness, sid, turn))
        wanted_by_conv.setdefault((harness, sid), set()).add(turn)
    out, conversations = [], {}
    for ref, harness, sid, turn in parsed_refs:
        if (harness, sid) not in conversations:
            conversations[harness, sid] = _load_read_conversation(vault, harness, sid,
                                                                  wanted_by_conv[harness, sid], state)
        tracked, turns, dates = conversations[harness, sid]
        at = next((i for i, (key, *_) in enumerate(turns) if key == turn), None)
        if at is None:
            raise WriteError(f"{turn} is not a completed turn of {harness}/{sid}")
        _, now, pair, owner = turns[at]
        if owner != sid:
            raise WriteError(f"{turn} belongs to the fork parent; read {raw.native_ref(harness, owner, turn)}")
        # The hash binds the original; the text leaving through MCP is filtered first, as a citation
        # is — not every parser redacts (Antigravity words and replies, Kiro string replies).
        words = pair["user"] + "".join(f"\n\nPicked in the question tool: {p}" for p in
                                       (pair.get("picked") or () if view == "review" else ()))
        chunk, hits = secrets.filter_text(raw.round_block(at + 1, words, pair["agent"]).rstrip("\n"))
        item = {"ref": ref, "turn": turn, "hash": now.hashes[0], "position": at + 1, "turns": len(turns),
                "previous": raw.native_ref(harness, turns[at - 1][-1], turns[at - 1][0]) if at else None,
                **({"turn_date": dates[turn]} if turn in dates else {})}
        if hits:
            item["filtered"] = sorted(set(hits))
        entry, reverted = tracked.get(turn, (None, ()))
        if entry and (entry["hash"] not in now.hashes or turn_replay.sent_again(entry, now, reverted)):
            # Changed since tracking, or sent again with the same answer: its review waits for the
            # next capture's snapshot, as completion says. A finished review waits for nothing, so an
            # entry without a number is then judged by its words alone.
            item["changed"] = True
        if view == "review":
            item.update(raw_view.project(chunk, max_chars, query, sides=sides,
                                         last_reply=secrets.filter_text(pair.get("last_reply", ""))[0]))
        else:
            cut = len(chunk) > max_chars
            item.update(view="full", chars=len(chunk), truncated=cut,
                        text=chunk[:max_chars] if cut else chunk)
        out.append(item)
    return {"ok": True, "turns": out}
