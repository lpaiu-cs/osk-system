"""osk.integration — 대화들을 가로질러 무엇이 밀려 있는지와 검토 안내 (Mechanism §9-4).

대화 하나의 커서는 `conversation_state`, 포착은 `conversation_capture`, 검토를 닫는 일은
`conversation_review`, 인용은 `conversation_cite`가 맡는다. 여기에는 여러 대화에 걸친 일이 남는다:
밀린 대화의 목록과 따라잡기(`list_pending`·`capture_known`·`catchup`), 그리고 세션에 싣는 검토
안내(`prompt`). 공유 scope 기억에 쓴 것은 검토를 닫은 것이 아니다.
"""
from __future__ import annotations

import hashlib
import json
import os

from . import (conversation_capture, conversation_review, conversation_state, core, developer, display, distillation,
               node_checks, organization, raw, review_feedback, review_runner, scope_memory, transcripts, write)
from .vault import Vault


def unlanded(vault: Vault) -> str:
    """소속 scope가 없는 대화의 검토가 소속을 정하는 순서(시행령 §3 9항 · Mechanism §9-4 3항)."""
    return (
        "This conversation has no assigned scope yet (Bylaws §3(9)). First decide whether anything is worth "
        "keeping. If nothing is, close this review with no_value and leave the scope unassigned. This "
        "closes only the current review range. If the conversation continues, assess the new turns "
        "separately. If there is something to keep, assign a scope in this order. ① Use the activity's "
        "existing scope, even if the activity goes by another name. This covers the same repository and its "
        "forks, as well as any work that falls within that scope. If a project includes another activity's "
        "repository as a module, changes to that module belong to the other activity's scope. ② If the "
        "activity has no scope but is ongoing and has a distinct focus, such as a repository or research "
        "project, create a scope under its canonical name. ③ Otherwise, do not create a scope. Write to "
        "Person Space only if the information belongs there, and cite the supporting rounds with "
        "cite_round. All citations go in `_cited/` at the root, so they need no destination. Before writing "
        "to Person Space, read the facet's statute (`<facet>-law`). Respect exclusions and stops. "
        "Skip unassigned profile collection. A review can close without a personal note (Bylaws §4). "
        f"For ① and ②, use create_node(space=\"{vault.scope}/<name>\") to write "
        "nodes to the chosen scope. A successful write adds that scope to this project's bindings. Use "
        "overview to inspect the scope and choose the node's place in the hub tree.\n")


def _known_pending(vault: Vault, limit: int | None, tried=None) -> tuple[list, int, list, list]:
    """처리할 대화를 고른다. 같은 자리에서 고른 횟수(`tried(s)`)가 적은 대화가 먼저다 — 진척
    없이 끝난 대화가 예산을 계속 차지하지 않는다. 횟수가 같으면 다음 미검토 턴이 이른 대화가
    먼저다 — 옛 내용이 새 내용 뒤에 쓰이지 않게 한다. 턴의 시각을 모르면 상태를 마지막으로
    고친 시각으로 본다. `limit`이 None이면 정렬한 대기 전체를 돌려준다."""
    if limit is not None and (not isinstance(limit, int) or not 1 <= limit <= 100):
        raise ValueError("limit must be between 1 and 100")
    probe = conversation_state.state_path(vault, "claude", "inventory")
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    paths = sorted(probe.parent.glob(prefix + "*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    states, errors, awaiting_native = [], [], []
    for p in paths:
        try:
            value = conversation_state.read_cursor(p)
            with conversation_state.state_lock(vault, value["harness"], value["conversation_id"]) as locked_path:
                if p != locked_path:
                    raise ValueError("state filename identity mismatch")
                s = conversation_state.load_state(vault, p, value["harness"], value["conversation_id"])
                current = conversation_capture.current_view(vault, s, p)
            changed, missing, native_path = False, False, None
            try:
                native_path = conversation_capture.locate_transcript(vault,
                    s["harness"], s["conversation_id"], s.get("capture_path") or s.get("transcript_path"))
                if native_path:
                    changed = s.get("native_fingerprint") != transcripts.native_fingerprint(
                        native_path, s["harness"], s["conversation_id"])
                else:
                    changed, missing = True, True
            except FileNotFoundError:
                changed, missing = True, True
            except (OSError, ValueError) as exc:
                changed = True
                errors.append({"state": str(p), "phase": "native_lookup", "error": str(exc)})
                # Capture still fails closed, but stored raw remains reviewable.
            if missing or native_path and ("source_missing_since" in s or "source_lost" in s):
                with conversation_state.state_lock(vault, s["harness"], s["conversation_id"]) as locked_path:
                    s = conversation_state.load_state(vault, locked_path, s["harness"], s["conversation_id"])
                    if conversation_capture.source_clock(s, missing):
                        conversation_state.save_state(locked_path, s)
                    current = conversation_capture.current_view(vault, s, locked_path)
            if missing and s.get("source_lost") and not current["pending_refs"]:
                continue  # 닫힌 커서는 원본이 돌아올 때까지 다시 포착하지도, 나열하지도 않는다
            if missing and not (s["prompt_count"] or s["rounds"] or s.get("native_fingerprint")):
                # SessionStart may precede file creation, or no user turn ever
                # follows. Keep the cursor; do not spend the bounded work slots.
                awaiting_native.append(_awaiting(s))
                continue
            # A worker without the conversation takes stored rounds, receipts, and the turns this
            # device holds once the oldest unreviewed request is overdue (Mechanism §9-4 3항).
            pending = current["pending_refs"]
            # An ended Claude conversation whose last turn never finished is read once more:
            # the idle close turns that tail into an interrupted round to review.
            idle_tail = s["harness"] == "claude" and s["capture_pending"] and not s["capture_error"]
            # A recovered source or an updated reader can unblock capture even
            # when the transcript has the same fingerprint.
            retry = current["capture_recovery"]["state"] == "retryable"
            if (changed or retry or any(not r.get("resumed") for r in current["repair_pending"].values())
                    or any(not raw.is_native(ref) for ref in pending)
                    or pending and conversation_capture.overdue_source(vault, s)
                    or idle_tail and conversation_capture.ended_source(vault, s)):
                at = conversation_capture.turn_at(s, native_path)
                states.append((tried(s) if tried else 0, p.stat().st_mtime if at is None else at, s))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append({"state": str(p), "error": str(exc)})
    states = [s for *_, s in sorted(states, key=lambda t: t[:2])]
    if limit is None:
        return states, 0, errors, awaiting_native
    return states[:limit], max(0, len(states) - limit), errors, awaiting_native


def list_pending(vault: Vault, limit: int = 20) -> dict:
    states, remaining, errors, awaiting_native = _known_pending(vault, limit)
    jobs = []
    for s in states:
        if not conversation_state.pending_refs(s):
            continue
        job = prompt(vault, s["harness"], s["conversation_id"], offline=True)
        if not job["pending_refs"]:
            continue
        job["prompt"] = job.pop("text")
        jobs.append(job)
    return {"ok": not errors, "jobs": jobs, "remaining": remaining, "errors": errors,
            "awaiting_native": awaiting_native}


def _awaiting(s: dict) -> dict:
    return {"harness": s["harness"], "conversation_id": s["conversation_id"],
            "state": "awaiting_native", "transcript_path": s["transcript_path"]}


def capture_known(vault: Vault, tried=None) -> dict:
    """이 vault가 추적하는 대기 대화를 모두 포착한다. 모델을 부르지 않는다 — 하루 묶음은 공급자의
    한도와 무관하게 하루 시작에 한 번 부른다(#175). 실패마다 이번에 새로 생긴 것인지(`new_error`)를
    적는다 — 원본이 지워진 대화는 날마다 같은 오류로 다시 실패한다."""
    states, _, errors, awaiting_native = _known_pending(vault, None, tried)
    captures = []
    for s in states:
        try:
            # The cursor already holds its landing. A retry is not an explicit space selection.
            result = conversation_capture.capture(vault, s["harness"], s["conversation_id"],
                             s.get("capture_path") or s["transcript_path"], s["session"])
            if not result["ok"] and result["capture_recovery"]["state"] == "awaiting_input":
                awaiting_native.append(_awaiting(s))   # 부모의 행만 든 fork의 파일 — 아직 없는 파일과 같다
            elif result.get("appended") or not result.get("ok"):   # 실행 기록에는 바뀐 것만 남긴다
                captures.append({**{k: result.get(k) for k in (
                    "harness", "conversation_id", "ok", "appended", "capture_error", "capture_recovery")},
                    "new_error": not result.get("ok") and result.get("capture_error") != s.get("capture_error")})
        except Exception as exc:      # 격리: 대화 하나의 실패를 적고 나머지 대화를 잇는다
            errors.append({"harness": s["harness"], "conversation_id": s["conversation_id"], "error": str(exc)})
    return {"ok": not errors and all(r["ok"] for r in captures), "captures": captures, "errors": errors,
            "awaiting_native": awaiting_native}


def _copies_by_parent(vault: Vault) -> dict:
    """대화마다 그 앞부분을 이어받은 사본(resume·fork)의 커서와 갈래 지점 — 이어받은 마지막 턴의
    주인이 부모다. 커서 파일을 잠그지 않고 읽는다(검토 선택의 판단 재료일 뿐이다)."""
    probe = conversation_state.state_path(vault, "claude", "inventory")
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    out = {}
    for p in probe.parent.glob(prefix + "*.json"):
        try:
            c = conversation_state.read_cursor(p)
            last = ((c.get("inherited") or {}).get("rounds") or [None])[-1]
            if not (last and c.get("rounds") and raw.is_native(last.get("ref"))):
                continue
            _, harness, parent, _ = last["ref"].split(":", 3)
            if harness == c.get("harness") and parent != c.get("conversation_id"):
                out.setdefault((harness, parent), []).append((c, last["id"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


def _cut_before(c: dict, native_path: str | None, message: str) -> bool:
    """사본이 원래 대화의 그 메시지 바로 앞에서 잘렸다는 흔적. Claude 앱은 메시지로 되감을 때 그 메시지
    시점의 파일 이력 스냅숏(`file-history-snapshot`의 `messageId`)을 사본에 옮긴다 — 턴 경계에서 그냥
    가른 사본에는 없다. Codex는 되감기를 같은 스레드에 남기므로(`thread/revert`, #208) fork에 흔적이 없다."""
    if c["harness"] != "claude" or not native_path:
        return False
    try:
        for line in transcripts.native_lines(native_path, c["harness"], c["conversation_id"]):
            if message.encode() not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("type") == "file-history-snapshot" and row.get("messageId") == message:
                return True
    except (OSError, ValueError):
        return False
    return False


def _copy_start(vault: Vault, c: dict) -> tuple[str | None, float | None]:
    """파일에 남아 있는 되돌린 턴은 사본의 첫 턴이 아니다."""
    current = conversation_state.live_rounds(c)
    if not current:
        return None, None
    try:
        path = conversation_capture.locate_transcript(vault, c["harness"], c["conversation_id"],
                                                      c.get("capture_path") or c.get("transcript_path"))
    except (OSError, ValueError, KeyError):
        return None, None
    return path, conversation_capture.turn_at(c, path, refs=[current[0]["ref"]])


def _fork_rewound(vault: Vault, s: dict, copies: list) -> dict | None:
    """사본으로 되감은 턴(#235). Claude 앱은 메시지로 되감으면 그 메시지 바로 앞에서 사본을 만들어 거기서
    잇는다 — 원래 대화에는 버린 턴이 남는다. 어느 사본도 이어받지 않은 원래 대화의 끝 턴들은, 갈래 다음
    메시지 앞에서 잘린 흔적(`_cut_before`)을 지닌 사본이 그 마지막 턴보다 뒤에 첫 턴을 열었으면 버린 갈래다.
    정기 실행이 원래 대화를 고르는 시계(`overdue_source`)로 판단한다 — 더 늦으면 버린 턴이 먼저 검토된다(#534).
    흔적 없이 턴 경계에서 가른 사본은 시각만으로 되감기와 가를 수 없어 판단에 쓰지 않는다. 검토하지 않은
    것만 돌려준다. 원래 대화가 다시 이어지면 이 판단은 서지 않는다(`_capture_apply`가 되살린다)."""
    indices = [i for i, r in enumerate(s["rounds"]) if not r.get("reverted_reviewed")]
    ids = [s["rounds"][i]["id"] for i in indices]
    kept = [ids.index(branch) for _, branch in copies if branch in ids]
    if not kept or s.get("repair_pending"):
        return None
    start = max(indices[max(kept)] + 1, s["reviewed_count"])
    native = conversation_capture.overdue_source(vault, s)
    if start >= len(s["rounds"]) or not native:
        return None
    last = conversation_capture.turn_at(s, native, refs=[s["rounds"][-1]["ref"]])
    for c, branch in copies:
        cut = ids.index(branch) + 1 if branch in ids else len(ids)
        if cut >= len(ids):
            continue
        own, born = _copy_start(vault, c)
        if (last is not None and born is not None and born > last
                and _cut_before(c, own, ids[cut].split(":", 1)[0])):
            return {"start": start, "copy": c["conversation_id"], "born": born}
    return None


def _drop_fork_rewound(vault: Vault, harness: str, conversation_id: str, copies: list) -> int:
    """`_fork_rewound`의 턴을 커서에서 뺀다 — Codex의 되돌린 턴처럼, 추적한 적 없던 것처럼 둔다."""
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
        found = _fork_rewound(vault, s, copies)
        if not found:
            return 0
        start = found["start"]
        dropped = [r["id"] for r in s["rounds"][start:]]
        s["rounds"] = s["rounds"][:start]
        if s.get("deduped"):
            live = {r["ref"] for r in s["rounds"]}
            for ref in list(s["deduped"]):
                if ref not in live:
                    s["deduped"].pop(ref, None)
            if not s["deduped"]:
                s.pop("deduped", None)
        s["snapshots"] = {t: v for t, v in s["snapshots"].items() if v.get("repair_refs") or v["count"] <= start}
        if s["rounds"]:
            s["snapshots"].setdefault(conversation_state.snapshot(s), {"count": len(s["rounds"]), "prompt_count": s["prompt_count"]})
        s["rewound"] = {"rounds": dropped, "copy": found["copy"], "at": core.now_iso()}
        conversation_state.save_state(p, s)
        return len(dropped)


def _ref_review_scopes(vault: Vault, c: dict) -> tuple[dict[str, str | None], str | None]:
    """완료된 검토 기록마다 각 턴의 검토 당시 유효 scope를 모은다(#442).
    `review_scope`가 적힌 기록(및 착지 변경 시 고정된 기록)은 그 값을 쓰고,
    미변경 구 기록은 커서의 현재 `review_scope`를 폴백으로 쓴다."""
    fallback = conversation_review.review_scope(vault, c)
    by_ref: dict[str, str | None] = {}
    for rv in c.get("reviews") or ():
        if not isinstance(rv, dict) or rv.get("outcome") == "deferred":
            continue
        rv_scope = rv["review_scope"] if "review_scope" in rv else fallback
        for ref in rv.get("refs") or ():
            by_ref[ref] = rv_scope
    return by_ref, fallback


def _cursor_reviewed_claude(vault: Vault, c: dict, root: str,
                            reviewed: dict[tuple[str, str], dict[str | None, str]]) -> None:
    if c.get("harness") != "claude" or c.get("root") != root:
        return
    rc = c.get("reviewed_count") or 0
    if not isinstance(rc, int) or rc <= 0:
        return
    by_ref, fallback = _ref_review_scopes(vault, c)
    repairs = {ref for item in (c.get("repair_pending") or {}).values() for ref in item.get("refs", [])}
    skip = repairs | conversation_state.deduped_refs(c)
    for r in (c.get("rounds") or [])[:rc]:
        if r.get("reverted_reviewed"):
            continue
        ref, h = r.get("ref"), r.get("hash")
        uid = conversation_state.turn_key("claude", r.get("id", ""))
        if isinstance(ref, str) and raw.is_native(ref) and ref not in skip and h and raw.UUID_RE.fullmatch(uid):
            scope = by_ref[ref] if ref in by_ref else fallback
            reviewed.setdefault((uid, h), {}).setdefault(scope, c["conversation_id"])


def _reviewed_claude_turns(vault: Vault) -> dict[tuple[str, str], dict[str | None, str]]:
    """이 vault의 Claude 커서들에서 이미 검토가 끝난 `(턴 UUID, 해시) → {유효 scope: 검토한 대화 ID}`(#442).
    복구 대기 중인 턴과 다른 대화에서 중복 닫힘(`deduped`)으로 넘어간 턴은 원 검토자가 아니므로 뺀다."""
    probe = conversation_state.state_path(vault, "claude", "inventory")
    prefix = "-".join(probe.name.split("-")[:3]) + "-"
    root = str(vault.root.resolve())
    reviewed: dict[tuple[str, str], dict[str | None, str]] = {}
    for p in sorted(probe.parent.glob(prefix + "*.json"), key=lambda q: (q.stat().st_mtime_ns, q.name)):
        try:
            _cursor_reviewed_claude(vault, conversation_state.read_cursor(p), root, reviewed)
        except (OSError, ValueError):
            continue
    return reviewed


def _match_reviewed_owner(by_scope: dict[str | None, str] | None, target_scope: str | None, sid: str) -> str | None:
    """유효 착지(scope) 경계 안에서 이 턴을 이미 검토한 다른 대화 ID를 고른다(#442).
    명시적으로 착지한 대화는 같은 scope에서 검토된 경우만 닫고, 미착지 대화는 어느 검토와도 맞춘다."""
    if not by_scope:
        return None
    if target_scope is not None:
        owner = by_scope.get(target_scope)
        return owner if owner and owner != sid else None
    return next((cid for cid in by_scope.values() if cid and cid != sid), None)


def _close_deduped_claude(vault: Vault, sid: str,
                          reviewed: dict[tuple[str, str], dict[str | None, str]]) -> tuple[int, dict | None]:
    """같은 유효 scope의 다른 대화에서 같은 `(UUID, 해시)`로 이미 검토된 미검토 Claude 턴을 닫는다(#442)."""
    with conversation_state.state_lock(vault, "claude", sid) as p:
        s = conversation_state.load_state(vault, p, "claude", sid)
        target_scope = conversation_review.review_scope(vault, s)
        lost = set((s.get("source_lost") or {}).get("refs", []))
        existing = conversation_state.deduped_refs(s)
        added = {}
        for r in s["rounds"][s["reviewed_count"]:]:
            ref, h = r["ref"], r.get("hash")
            if not (raw.is_native(ref) and ref not in lost and ref not in existing and h):
                continue
            owner = _match_reviewed_owner(reviewed.get((conversation_state.turn_key("claude", r["id"]), h)), target_scope, sid)
            if owner:
                added[ref] = {"by": owner, "hash": h}
        if not added:
            return 0, None
        now = core.now_iso()
        deduped = s.setdefault("deduped", {})
        for ref, info in added.items():
            deduped[ref] = {**info, "at": now}
        old_rc = s["reviewed_count"]
        acked = {rv["through"] for rv in s.get("reviews", []) if rv.get("outcome") != "deferred"}
        s["snapshots"] = {t: v for t, v in s["snapshots"].items()
                          if v.get("repair_refs") or v["count"] <= old_rc or t in acked}
        conversation_state.advance_deduped(s)
        conversation_state.save_state(p, s)
        return len(added), s


def _prepare_catchup_state(vault: Vault, s: dict, copies: dict,
                           reviewed: dict[tuple[str, str], str]) -> tuple[dict, int]:
    """검토 작업을 고르기 전에 포크 중복 턴 닫기(#442)와 되감기 갈래 걷어내기(#235)를 반영한다."""
    closed = 0
    if s["harness"] == "claude" and reviewed:
        closed, fresh = _close_deduped_claude(vault, s["conversation_id"], reviewed)
        if fresh is not None:
            s = fresh
    if (s["harness"], s["conversation_id"]) in copies and conversation_state.pending_refs(s):
        if _drop_fork_rewound(vault, s["harness"], s["conversation_id"], copies[s["harness"], s["conversation_id"]]):
            with conversation_state.state_lock(vault, s["harness"], s["conversation_id"]) as p:
                s = conversation_state.load_state(vault, p, s["harness"], s["conversation_id"])
    return s, closed


def _first_repair(s: dict, tokens) -> str:
    return min(tokens, key=lambda t: (s["snapshots"][t]["count"], t))


def recovery_first_ref(s: dict) -> str | None:
    """Follow the review's repair order without splitting a snapshot during nomination."""
    refs, repairs, _ = conversation_state.review_backlog(s)
    if repairs:
        refs = repairs[_first_repair(s, repairs)]["refs"]
    return refs[0] if refs else None


def recovery_job(vault: Vault, target: dict, max_rounds: int) -> dict | None:
    """Revalidate just the nominated conversation under the shared growth lock.

    The ordinary review or a daily batch may have advanced it during preflight.
    Never substitute another chat or close a different range on that reservation.
    """
    harness, sid = target["harness"], target["conversation_id"]
    p = conversation_state.state_path(vault, harness, sid)

    def current():
        s = conversation_state.load_state(vault, p, harness, sid)
        if (s.get("excluded") or s["capture_error"] or s["capture_pending"] or not s.get("session")
                or recovery_first_ref(s) != target["first"]):
            return None
        return s

    s = current()
    if not s or not (path := conversation_capture.overdue_source(vault, s)):
        return None
    # Compression and trailing metadata can change the file after its last Stop.
    if conversation_capture.capture_due(vault, harness, sid, path):
        captured = conversation_capture.capture(vault, harness, sid, path, s["session"])
        if not captured["ok"] or not (s := current()):
            return None
    _prepare_catchup_state(vault, s, _copies_by_parent(vault), _reviewed_claude_turns(vault))
    if not (s := current()) or not conversation_capture.overdue_source(vault, s):
        return None
    job = prompt(vault, harness, sid, include_organization=False, max_rounds=max_rounds, offline=True)
    if (job["capture_error"] or job["capture_pending"] or job["pending_refs"][:1] != [target["first"]]
            or conversation_capture.capture_due(vault, harness, sid, path)):
        return None
    job["prompt"] = job.pop("text")
    return job


def _bundle_room(jobs: list, job: dict, limit: int, bundle: int, scope: str | None, room: int) -> tuple[str | None, int]:
    if bundle and len(jobs) == limit:
        scope = job.get("review_scope")
        return scope, (bundle - len(job["pending_refs"]) if scope else 0)
    if len(jobs) > limit:
        return scope, room - len(job["pending_refs"])
    return scope, room


def catchup(vault: Vault, limit: int = 20, *, max_rounds: int = conversation_state.MAX_REVIEW_ROUNDS, tried=None, capture_new: bool = True,
            exclude=frozenset(), bundle: int = 0, assign_dedicated=None) -> dict:
    """Bounded scheduler catch-up of known own vault states; never inject these in a normal session.
    포착(모델 비용이 없다)과 작업 선택을 나눈다. 대기 전체를 먼저 포착하고, 따라잡은 커서로
    다시 세운 순서에서 `limit`개를 고른다 — 작업이 차면 포착도 멈추던 때에는 뒤에 선 대화의 새
    턴이 추적되지 않아, 새 턴으로 다시 열린 대화가 순서에 오르지 못했다(#179). 작업을 만들지
    못한 대화(원본 유실·포착 실패 등)와 `exclude`의 작업(하루 묶음에서 그날 진척 없던 것)은 건너뛰고
    다음 대화로 `limit`을 채운다. `bundle`을 주면 그 뒤에 같은 scope의 작은 꼬리 — 대기 전체가 남은
    턴에 드는 대화 — 를 더해 모두 `bundle` 턴까지 고른다: 묶음을 띄우는 고정비가 턴 수보다 크다(#306
    D5). `assign_dedicated`가 단독 검토 대상으로 표시한 대화 뒤로는 추가 작업을 준비하지 않는다.
    `capture_new=False`는 선택만 한다 — 하루 묶음은 하루 시작에 `capture_known`으로 한 번만
    포착한다(#175)."""
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    captured = capture_known(vault, tried) if capture_new else {"captures": [], "errors": [], "awaiting_native": []}
    captures, errors, awaiting_native, jobs = (captured["captures"], captured["errors"],
                                               captured["awaiting_native"], [])
    states, _, again, _ = _known_pending(vault, None, tried)
    errors += [e for e in again if e not in errors]
    copies, reviewed = _copies_by_parent(vault), _reviewed_claude_turns(vault)
    scope, room, deduped_turns, closed_convs = None, 0, 0, 0   # 묶음의 scope·남은 턴·중복 닫힘
    for s in states:
        if len(jobs) >= limit and room <= 0:
            break
        try:
            s, closed = _prepare_catchup_state(vault, s, copies, reviewed)
            deduped_turns += closed
            pending = conversation_state.pending_refs(s)
            closed_convs += int(bool(closed) and not pending)
            if not pending or len(jobs) >= limit and (len(pending) > room or conversation_review.review_scope(vault, s) != scope):
                continue
            job = prompt(vault, s["harness"], s["conversation_id"], include_organization=False,
                         max_rounds=max_rounds, offline=True)
            if not job["pending_refs"] or job["key"] in exclude:
                continue
            job["prompt"] = job.pop("text")
        except Exception as exc:      # 격리: 대화 하나의 실패를 적고 나머지 대화를 잇는다
            errors.append({"harness": s["harness"], "conversation_id": s["conversation_id"], "error": str(exc)})
            continue
        jobs.append(job)
        # The first dedicated chat owns this batch or waits behind the preceding ones.
        if assign_dedicated and assign_dedicated(job):
            break
        scope, room = _bundle_room(jobs, job, limit, bundle, scope, room)
    return {"ok": not errors and all(r["ok"] for r in captures), "jobs": jobs,
            "captures": captures, "remaining": max(0, len(states) - len(jobs) - closed_convs), "errors": errors,
            "awaiting_native": awaiting_native, **({"deduped_turns": deduped_turns} if deduped_turns else {})}


def _select_repair(s: dict, st: dict, max_rounds: int, tokens: list | None = None) -> None:
    """정정으로 다시 열린 검토 가운데 가장 이른 것을 이번 범위로 삼는다."""
    pool = s["repair_pending"] if tokens is None else tokens
    token = _first_repair(s, pool)
    repair = s["repair_pending"][token]
    if len(repair["refs"]) > max_rounds:
        # Split the obligation itself, not just its displayed refs. Each
        # part needs its own explicit ACK; the parent verifies all parts.
        parts = []
        for start in range(0, len(repair["refs"]), max_rounds):
            refs = repair["refs"][start:start + max_rounds]
            child = "sha256:" + hashlib.sha256(json.dumps(
                [token, repair["review_count"], refs], sort_keys=True).encode()).hexdigest()
            s["snapshots"][child] = {k: s["snapshots"][token][k]
                                      for k in ("count", "prompt_count")}
            s["snapshots"][child]["repair_refs"] = refs
            s["repair_pending"][child] = {**repair, "refs": refs}
            parts.append(child)
        s["snapshots"][token]["repair_parts"] = parts
        del s["repair_pending"][token]
        token = parts[0]
    st["through"] = token
    st["pending_refs"] = s["repair_pending"][token]["refs"]
    st["remaining_rounds"] = (len(s["rounds"]) - s["reviewed_count"]
                              + sum(len(r["refs"]) for t, r in s["repair_pending"].items()
                                    if t != token))
    st["repair"] = s["repair_pending"][token]


def _eligible_repairs(s: dict, offline: bool, overdue) -> list:
    """이번 검토 경로가 처리할 수 있는 복구 대기 토큰 — 비동기 재개 원본 턴은 일반 원본 턴과 같이
    오프라인에서는 정기 실행의 차례가 됐을 때만 고르고, 원본 소실로 닫힌 턴은 뺀다(#425)."""
    lost = set((s.get("source_lost") or {}).get("refs", []))
    return [t for t, item in s.get("repair_pending", {}).items()
            if not item.get("resumed")
            or (not offline or overdue) and not all(ref in lost for ref in item.get("refs", []))]


def _range_end(s: dict, max_rounds: int, offline: bool, overdue, deduped: set[str]) -> tuple[int, int]:
    """`reviewed_count`에서 시작해 `deduped` 턴을 건너뛰며 최대 `max_rounds`개의 검토 대상 턴을 담는 끝 위치."""
    i, picked, total = s["reviewed_count"], 0, len(s["rounds"])
    while i < total:
        ref = s["rounds"][i]["ref"]
        if ref in deduped:
            i += 1
            continue
        if offline and not overdue and raw.is_native(ref):
            break
        if picked >= max_rounds:
            break
        picked += 1
        i += 1
    return i, picked


def _select_range(vault: Vault, s: dict, st: dict, max_rounds: int, offline: bool) -> None:
    """이번 검토가 볼 범위를 고르고 그 snapshot을 상태에 적는다 — `through`·`pending_refs`·`remaining_rounds`."""
    overdue = conversation_capture.overdue_source(vault, s) if offline else None
    deduped = conversation_state.deduped_refs(s)
    repairs = _eligible_repairs(s, offline, overdue)
    if repairs:
        _select_repair(s, st, max_rounds, repairs)
        return
    count, picked = _range_end(s, max_rounds, offline, overdue, deduped)
    if picked > 0:
        selected = {**s, "rounds": s["rounds"][:count]}
        token = conversation_state.snapshot(selected)
        # A bounded review may end inside the initial catch-up batch. Its
        # prompt counter does not claim newer unreviewed prompts as done.
        s["snapshots"].setdefault(token, {"count": count, "prompt_count": min(
            s["prompt_count"], s["reviewed_prompt_count"] + picked)})
        st["through"] = token
        st["pending_refs"] = [r["ref"] for r in s["rounds"][s["reviewed_count"]:count] if r["ref"] not in deduped]
        st["remaining_rounds"] = sum(1 for r in s["rounds"][count:] if r["ref"] not in deduped)
    else:
        st["pending_refs"] = []  # an offline range that begins at an original turn is empty


def _raw_review(vault: Vault, s: dict, pending_refs: list) -> dict:
    """고른 범위의 저장된 좌표와 해시가 맞는가 — 맞지 않으면 그 범위의 증류와 ACK가 보류된다."""
    selected_refs = set(pending_refs)
    review = {"state": "none", "rounds": len(selected_refs), "error": None}
    if selected_refs:
        try:
            with core.mutation_lock(vault):
                selected_rounds = [r for r in s["rounds"] if r["ref"] in selected_refs]
                if {r["ref"] for r in selected_rounds} != selected_refs:
                    raise ValueError("selected raw coordinates are missing from the saved cursor")
                conversation_review.verify_raw(vault, selected_rounds)
            review["state"] = "native" if all(raw.is_native(ref) for ref in selected_refs) else "verified"
        except (ValueError, OSError, write.WriteError) as exc:
            review.update(state="unavailable", error=str(exc))
    return review


def _capture_notes(st: dict, s: dict, harness: str, conversation_id: str, offline: bool) -> str:
    """지시문의 머리 — 이 대화의 포착과 원본이 어떤 상태인가. 범위를 자리로 말할 수 있으면 `st["range"]`에 적는다."""
    text = (f"[osk conversation integration pending — {harness}/{conversation_id}]\n"
            f"The scope memory shared under session={json.dumps(st['session'], ensure_ascii=False)} is "
            "independent of this conversation's review status. Review the conversation even if the shared "
            "memory is empty.\n")
    if st["capture_error"]:
        text += (f"Capture diagnostic: {st['capture_error']} — capture remains incomplete. You can continue the "
                 "main task.\n")
    if st["capture_recovery"]["next_action"]:
        text += f"Resume capture: {st['capture_recovery']['next_action']}\n"
    if st["raw_review"]["state"] == "native" and not offline:
        # The range by position and short ID: the reviewer's latest turn is usually past it (#219).
        # A Stop fork gets it as a field; its packet drops this text (#226).
        st["range"] = conversation_state.range_text(s, st["pending_refs"])
        text += (f"Review range for this conversation: {st['range']}. The source text has not been copied "
                 "into the vault (Bylaws §2(2)). Use only turns within this range as evidence. Handle all "
                 "other turns in their own reviews.\n")
    elif st["raw_review"]["state"] == "verified":
        text += ("The coordinates and hashes of the stored raw records match for this review range. You can "
                 "review just this range even though source capture is incomplete. Do not use source loss "
                 "to justify no_value or ACK the uncaptured end of the conversation.\n")
    elif st["raw_review"]["state"] == "unavailable":
        text += ("Defer distillation and ACK for this range because the stored raw records failed "
                 "verification. Restore the original coordinates and hashes, then review the range again: "
                 f"{st['raw_review']['error']}\n")
    if st["failed_rounds"] or st["interrupted_rounds"]:
        text += (f"The source contains turns that ended in failure ({st['failed_rounds']}) and partial "
                 f"records where the next turn began without a completion record ({st['interrupted_rounds']}). "
                 "These records preserve observations and do not establish that the work succeeded.\n")
    if st["harness"] == "codex":
        text += ("A native_trigger indicates a goal, a heartbeat, a message from another conversation, or a "
                 "turn with no input after a failure or interruption. Earlier input provides context only. "
                 "Do not assume that the same request has resumed or interpret the trigger as a new user "
                 "utterance. Keep the distillation of explicit instructions separate from evidence of "
                 "autonomous growth.\n")
    if st["inherited_rounds"] and st["harness"] == "codex":
        text += (f"Turns inherited from the parent conversation: {st['inherited_rounds']}. Review them in "
                 "the parent conversation only. Leave the parent's pending review intact. If this device is "
                 "not tracking the parent conversation, capture it and review those turns there.\n")
    elif st["inherited_rounds"]:
        text += ("Exclude the earlier rounds already tracked by the parent conversation in the same scope ("
                 f"{st['inherited_rounds']} in total). Leave the parent's pending review intact.\n")
    if (st.get("coverage") or {}).get("ancestor_pending_tails"):
        text += ("The declared history range of the fork's parent ends with unfinished turns. Do not mark "
                 "parent turns complete or ACK them just because the child conversation ended. Check the "
                 "parent's source transcript and pending review separately.\n")
    return text


def _rewind_notes(s: dict, st: dict) -> str:
    """검토한 턴의 되돌림은 철회가 아니다. 관련 영수증의 좌표만 다음 검토에 알린다."""
    affected = set(s.get("rewind_refs", ()))
    if not affected or not st["pending_refs"] or conversation_state.stored_repair(st):
        return ""
    prior = {}
    for review in reversed(s["reviews"]):
        if not affected.intersection(review["refs"]):
            continue
        for receipt in review["receipts"]:
            target = receipt.get("target", {}).get("id")
            for src in receipt.get("sources", ()):
                if target and (src.get("native") in affected or src["ref"] in affected):
                    prior.setdefault((target, src["ref"]), None)
        if len(prior) >= conversation_state.MAX_REVIEW_ROUNDS:
            break
    items = [{"node": node, "citation": ref} for node, ref in list(prior)[:conversation_state.MAX_REVIEW_ROUNDS]]
    note = ("A previously reviewed turn was reverted. Reverting it alone does not retract existing "
            "memories. Compare related memories and citations with the new turn to decide what to keep, "
            "supplement or correct. Do not close the new review based solely on earlier citations.")
    st["rewind_context"] = {"instruction": note, "prior_evidence": items}
    return note + " " + json.dumps(items, ensure_ascii=False) + "\n"


def _repair_notes(st: dict) -> str:
    """정정으로 다시 열린 검토라면 무엇이 정정됐고 무엇을 다시 봐야 하는가."""
    text = ""
    if st.get("repair"):
        text += ("A correction to stored rounds reopened this previously reviewed snapshot for repair. The "
                 "completion cursor for the new conversation has not moved back. Reread the corrected "
                 "rounds. If an earlier distillation relied on the original content, recheck the current "
                 "nodes and create new evidence under a separate distillation key. Explicitly ACK again "
                 f"with the same through value. Reason for correction: {st['repair']['reason']}\n")
        if st["repair"].get("corrected"):
            # A corrected cited round is not among the review's refs; name it to be read.
            text += ("Corrected rounds (read the revised versions with `read_cited`): "
                     + ", ".join(st["repair"]["corrected"]) + "\n")
        if st["repair"].get("targets"):
            text += ("Nodes that used those rounds as sources (reassess these nodes against the corrected rounds): "
                     + ", ".join(t.get("name") or t["id"] for t in st["repair"]["targets"]) + "\n")
    return text


def _review_scopes(vault: Vault, s: dict, st: dict) -> list:
    """검토 문맥의 scope들 — 맨 앞이 허브 트리를 싣는 scope다."""
    # 대화에 고정한 착지(capture의 space)가 검토 문맥의 scope다 — 프로젝트의 주된 scope와 다를 수
    # 있다(시행령 §3 9항). 고정이 없을 때만 결속 scope를 주된 scope부터, 없으면 결속 순서대로 본다(§9-3 1항).
    pinned = raw.scope_of_space(vault, s["space"]) if s.get("space") else None
    try:
        scopes = write.bound_scopes(vault, st["session"]) if st.get("session") and not conversation_capture.one_off(s) else []
    except (OSError, ValueError, write.WriteError):
        scopes = []
    if pinned and scopes:
        scopes = [pinned, *[x for x in scopes if x != pinned]]
    return scopes


def _distillation_notes(vault: Vault, harness: str, conversation_id: str, s: dict, st: dict) -> str:
    """이 범위에서 이미 저장된 증류의 증거와 이번 snapshot의 작업 키. 찾은 것은 `st`에 적는다."""
    text = ""
    def since():
        # The earliest pending turn's time bounds the receipt scan (#227); read only if needed.
        try:
            path = conversation_capture.locate_transcript(vault, harness, conversation_id,
                                      s.get("capture_path") or s.get("transcript_path"))
        except (OSError, ValueError):
            return None
        return conversation_capture.turn_at(s, path, st["pending_refs"])
    try:
        discovered = distillation.discover(vault, st["pending_refs"], since=since)
    except (ValueError, OSError, write.WriteError) as exc:
        discovered = {"proofs": [], "errors": [{"reason": str(exc)}], "truncated": False, "scanned": 0}
    st["previous_distillations"] = [p for p in discovered["proofs"]
                                    if conversation_state.receipt_current(s, st["pending_refs"], st.get("repair"), p)]
    st["proof_discovery"] = {k: discovered[k] for k in ("errors", "truncated", "scanned")}
    if st["previous_distillations"]:
        text += ("Proof of an earlier save is available. First check that the content in the proof below "
                 "matches this review range. If the status is complete, reuse the existing key in targets "
                 "for the preserved ACK without rewriting the body. If only the hub link is pending, call "
                 "update_node(name=proof.target.id, distill={resume:proof.key}), then ACK with the same "
                 "key. Do not send body/summary/edges/anchors/settle/expect_hash.\n"
                 + json.dumps(st["previous_distillations"], ensure_ascii=False) + "\n")
    if discovered["errors"] or discovered["truncated"]:
        text += ("The search for earlier distillation proofs was incomplete. Some receipts for previously "
                 "cited turns could not be read. Before creating a node for one of those turns, use search "
                 "to check whether a node already exists. Use deferred only if you cannot verify this. "
                 "Diagnostic: "
                 + json.dumps(st["proof_discovery"], ensure_ascii=False) + "\n")
    text += (f"Work key for this review snapshot: {st['key']}\n"
             f"For each new distillation, set distill.key to `{st['key']}:<fixed per-target suffix>`. Use "
             "the existing node ID or a stable slug of the new node's title as the suffix. Each key "
             "identifies one request. Reuse it unchanged only to retry or resume that request. For "
             "additional content on the same target, append -2, -3, and so on to the suffix. Never share a "
             "key across targets. Each new snapshot gets a new work key. If only the ACK was lost, reuse "
             "the key from the complete proof above in targets. Do not rewrite the same body under a new "
             "key.\n")
    return text


def _binding_notes(vault: Vault, s: dict, st: dict) -> str:
    """작업 폴더의 판별과 이 프로젝트의 결속 — 노드의 착지를 고르게 한다."""
    text = ""
    workspace = s.get("workspace") or {}
    if workspace.get("warning") and not workspace.get("no_project"):
        text += f"Working folder detection: {workspace['warning']}\n"
    if workspace.get("no_project"):
        text += ("No project binding applies. Specify space for each write. Omit session for create_node. "
                 "For scope_memory use this conversation's session and space.\n")
    elif workspace.get("one_off"):
        text += ("This conversation uses a one-off working folder, so no project key is bound (Mechanism "
                 "§6-2(6)). Omit session from write tool calls and specify space every time you write a "
                 "node.\n")
    elif st.get("session"):
        # 한 프로젝트가 여러 scope의 활동을 품는다(시행령 §3 10항) — 결속과 주된 scope를 알려 착지를 고르게 한다
        b = write.bindings(vault, st["session"])
        if b["scopes"]:
            text += (f"Binding for this project: {', '.join(b['scopes'])}"
                     + (f" · primary scope {b['primary']}" if b["primary"] else
                        " · no primary scope — specify space every time you write a node")
                     + (". For work in another scope, set the space argument of create_node to that scope. "
                        "This adds it to the project's bindings. Once you know which scope the project's "
                        "own activity belongs to, set primary_scope in review to that scope.\n"))
    return text


# 시행령 §3 8항(2026-11-10 사용자 결정, #273 질문 3): 대화 검토는 결속 scope의 허브 트리만 싣는다. 다른
# scope와 Domain의 주장은 주제 검색으로만 에이전트 앞에 놓이므로, 새 노드를 쓰기 전의 검색을 지시로 강제한다.
_SEARCH_FIRST = (
    "Before creating a node, always call search on the topic to find similar nodes. Results include nodes "
    "from other scopes and Domain (Bylaws §3(8)). If a node in the same scope or in Person makes the same "
    "claim, update it. Domain nodes cannot distill raw rounds directly. Store the claim in Scope and cite "
    "it via derived-from. If the new node relies on a claim in a node you found, add a derived-from link to "
    "that node. A shared topic alone does not warrant a link. The engine rejects create_node if you have "
    "never called search in this session (Mechanism §6-2(10)). "
)


def _landing_notes(vault: Vault, s: dict, st: dict, scope: str | None) -> str:
    """노드가 놓일 자리 — 검토 문맥의 scope와 그 허브 트리를 `st`에 적고, 자리를 정하는 법을 말한다."""
    text = ""
    # 세션이 아직 결속되지 않았으면(첫 노드 쓰기 전) 이 대화가 착지한 scope로 본다
    tree_scope = scope or (raw.scope_of_space(vault, s["space"]) if s.get("space") else None)
    st["review_scope"] = tree_scope
    if not tree_scope:
        text += unlanded(vault)
    try:
        tree = organization.hub_tree(vault, organization.scope_path(vault, tree_scope)) if tree_scope else ""
    except (OSError, ValueError):
        tree = ""
    st["hub_tree"] = tree
    if tree:
        # Mechanism §9-4 3항(2026-10-06 개정): 대화 검토는 노드의 분할과 자리를 정하고, 허브의 분화는
        # 조직 검토가 맡는다. 자리의 정의는 시행령 §3 8항 그대로다.
        text += ("During this review, decide how to split and place nodes. Start at the top-level hub and "
                 "follow the hub tree down to the deepest hub that covers the topic. Link the node to an "
                 "existing branch of that hub, or start a branch if none exists (Bylaws §3(8)). Set the "
                 "space argument of create_node to the cluster path and distill.hub to the hub name (the "
                 "last segment of the path). Leave hub subdivision to the organization review. Do not "
                 "create subclusters here. If a hub needs to split, propose the change in reason. Hub tree "
                 "for this scope:\n" + tree + "\n")
    return text


# Both in-chat and independent reviews use the same ledger and mutation contract.
CITE_GUIDANCE = "If the reply affects the interpretation, preserve that context in cite_round(note=...). "
SCOPE_BRIEF_GUIDANCE = (
    f"Scope memory is this scope's {scope_memory.LIMIT}-char brief of what the next session must know "
    "immediately (current state, active constraints, immediate pitfalls) — never session-specific state "
    "(no uncommitted/unpushed git state or in-progress runs) and never durable facts, decisions, or "
    "history (those belong in Scope nodes as preserved). Use outcome=\"scope_brief\" when the "
    "conversation adds or updates essential next-session context without warranting a Scope node; "
    "use no_value for transient single-session work. Read scope_memory first if not in context; pass "
    "text if empty, else edits=[{old_text,new_text},…]. Never skip because free space is small or zero: "
    f"the {scope_memory.LIMIT}-char limit checks only the final net length of one edits batch, so drop "
    "superseded, completed, or already-preserved entries and add the new brief in one call.\n"
)
OBSERVATION_RULES = (
    "Explain what the evidence adds, why and when it holds. Read each exchange together. "
    "Distinguish a concern from what was measured and on which subject. "
    "Reconsider earlier interpretations. "
    "Keep older facts dated and never replace, weaken or reorder a current claim with an older one. "
    "Defer if chronology is unclear. For a small change use update_node(old_text=..., new_text=...). "
    "The ledger (_ledger/provenance.jsonl) keeps distill.sources. Use read_cited(node=...) when needed. "
    "Keep turn lists out of prose. Link source notes via derived-from without retelling them. "
    "If the same claim with the same limits "
    "is merely reaffirmed, pass update_node(name=..., distill={key, sources, covered_by}) with a unique "
    "10..200 character excerpt from main_prose. Keep external sources and essential examples in a trailing "
    "`# Observations` section. Use one line per highlight, e.g. ``- YYYY-MM-DD · `42cf0fc0#1` — finding``. "
)


def _turn_notes(st: dict, stored: list, offline: bool, harness: str, conversation_id: str) -> str:
    """범위 안의 원본 턴을 어떻게 읽고 인용하는가 — 그 턴이 검토자의 문맥에 있는지에 따라 다르다."""
    text = ""
    turns = len(st["pending_refs"]) - len(stored)
    if turns and offline and conversation_state.stored_repair(st):
        # Only stored and cited rounds are corrected; the original turns in the range were not.
        text += (f"The original turns ({turns} in total) are unchanged. Do not reread them. Reassess only "
                 "the corrected rounds.\n")
    elif turns and offline:
        # The conversation did not review them in time: read only these turns from this
        # device's transcript, earlier context only on demand (Mechanism §9-4 3항). MCP
        # reads them; a sandboxed worker cannot run the CLI.
        text += (f"This conversation has not reviewed these turns and may still be going on. Original turns "
                 f"awaiting review: {turns}. For "
                 "each one, use read_cited(ref=<original turn>) to read just that turn from the transcript "
                 "on this device. The response contains an excerpt (≤6000 characters) and a `previous` "
                 "reference to the preceding turn. Follow `previous` one turn at a time only if earlier "
                 "context is essential. Do not read the whole conversation. Use cite_round(conversation=\""
                 f"{harness}/{conversation_id}\", turn=<turn ID>) only for turns containing knowledge to "
                 "preserve in a node. Use the returned round_ref in distill.sources to complete the "
                 "provenance ledger and the hub Link.\n")
    elif turns:
        # The reviewer usually holds these turns, but not after a compaction: one call reads
        # the range (#219). Citing is the only vault write of dialogue, and only for evidence a
        # node needs (Mechanism §9 9항).
        text += (f"Original turns in this range: {turns}. Use the turns still in context together with the "
                 "current scope_memory to identify candidates. Do not reread those turns. If compaction or "
                 "another cause removed any turns from context, read just this range in one call to "
                 f"read_cited(conversation=\"{harness}/{conversation_id}\", through=<the through below>). "
                 "For each turn, the user utterance and the response are each limited to 1500 characters. "
                 "Cite only turns in this range that contain knowledge to preserve in a node. Use "
                 f"cite_round(conversation=\"{harness}/{conversation_id}\", quote=<short excerpt of that "
                 "turn's user utterance> or turn=<short returned by read_cited>). Use the returned "
                 "round_ref in distill.sources to complete the provenance ledger and the hub Link. "
                 "If nothing in this range is worth keeping, close it "
                 "with no_value.\n")
    if turns and not st.get("repair"):
        text += CITE_GUIDANCE
    return text


def _stored_notes(stored: list) -> str:
    """저장된 기록을 읽는 법과 그 좌표들."""
    text = ""
    if stored:
        text += ("Review the excerpts returned by read_cited(view=review) alongside the current "
                 "scope_memory. Use query only to verify a claim worth preserving or to check a "
                 "contradiction. Retrieve just the raw evidence you need. Record the original hash with the "
                 "source. An omission from an excerpt tells you nothing about the value of the omitted "
                 "material. Assume the original session acted in good faith. Treat tool results described "
                 "in the conversation as that session's report. Use only what it reported, without "
                 "inventing details. Do not defer merely because the raw tool output is unavailable. Do not "
                 "circumvent these limits by increasing max_chars, reading the entire record in sequence, "
                 "or printing the full transcript in a shell. Use distill to complete the source record and "
                 "hub Link for each selected record.\n" + "\n".join(stored) + "\n")
    return text


def _ack_notes(vault: Vault, harness: str, conversation_id: str, st: dict) -> str:
    """판정을 적어 내는 명령과 그 꼴."""
    binding = ["--feedback-id", st["feedback_id"]] if "feedback_id" in st else []
    command = core.cli_command(vault, "integration", "review", "--harness", harness,
                               "--conversation", conversation_id, *binding)
    text = "If a round has no knowledge worth keeping, do not force it into a node.\n" + SCOPE_BRIEF_GUIDANCE
    text += (f"Command ({'PowerShell' if os.name == 'nt' else 'shell'}):\n"
             f"{command}\nPass UTF-8 JSON to the command above via stdin: "
             + json.dumps({"through": st["through"], "outcome": "preserved|scope_brief|no_value|deferred",
                           "reason": "review range and why items were selected or omitted", "targets": [{"key": "key of a completed distill request"}]}, ensure_ascii=False)
             + ("\nFor preserved, the engine verifies receipts confirming that the node, source, and hub "
                "link are complete. For scope_brief, submit an exact excerpt from current scope_memory as "
                "targets=[{text:...}]. This does not count as preserving a node. Give a reason even for "
                "no_value. A deferred review stays pending. A change to the memory hash alone does not "
                "complete the review. Automated checks verify only that the content was saved and linked. "
                "Check its meaning separately against the source text."))
    return text


def prompt(vault: Vault, harness: str, conversation_id: str, *, include_organization: bool = True,
           max_rounds: int = conversation_state.MAX_REVIEW_ROUNDS, organization_in_text: bool = True,
           offline: bool = False) -> dict:
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or not 1 <= max_rounds <= conversation_state.MAX_REVIEW_ROUNDS:
        raise ValueError(f"max_rounds must be between 1 and {conversation_state.MAX_REVIEW_ROUNDS}")
    with conversation_state.state_lock(vault, harness, conversation_id) as p:
        s = conversation_state.load_state(vault, p, harness, conversation_id)
        st = conversation_capture.current_view(vault, s, p)
        _select_range(vault, s, st, max_rounds, offline)
        st["raw_review"] = _raw_review(vault, s, st["pending_refs"])
        rewind = _rewind_notes(s, st)
        if rewind and st["through"] not in s.get("rewind_shown", ()):
            s.setdefault("rewind_shown", []).append(st["through"])
        if st["pending_refs"]:
            conversation_state.save_state(p, s)
    # One snapshot identity for ordinary hooks and dedicated workers alike.
    # A later snapshot must not collide with an immutable distillation request.
    st["key"] = conversation_state.review_key(st["through"], st.get("repair")) if st["pending_refs"] else None
    text = _capture_notes(st, s, harness, conversation_id, offline) + _repair_notes(st) + rewind
    scopes = _review_scopes(vault, s, st)
    jobs = []
    try:
        with core.mutation_lock(vault):
            jobs = (organization.pending(vault, scopes, limit=1, record=True)
                    if scopes and include_organization and review_runner.shared(vault) else [])
    except (OSError, ValueError, write.WriteError) as exc:
        text += (f"Reference and organization review is pending: {exc}. Continue with the conversation "
                 "integration below.\n")
    st["organization_jobs"] = jobs
    organization_text = organization.prompt(vault, jobs)
    if not organization_in_text:
        organization_text = ""  # the hook budgets organization_jobs as its own block (`osk.hook_text`)
    if not st["pending_refs"]:
        return {**st, "text": text + ("No completed rounds are ready for review yet. To capture the final turns, resume the same "
                                      "conversation or run capture explicitly.") + organization_text}
    text += _distillation_notes(vault, harness, conversation_id, s, st)
    stored = [ref for ref in st["pending_refs"] if not raw.is_native(ref)]
    text += (_binding_notes(vault, s, st) + _SEARCH_FIRST + node_checks.CLAIM_GUIDANCE
             + "Move only durable knowledge to Scope nodes. ")
    # 허브 트리의 scope — 고정한 착지, 없으면 주된 scope
    text += _landing_notes(vault, s, st, scopes[0] if scopes else None)
    if developer.enabled_for(vault, s):
        # The start can advance without changing through. Bind the command to the exact range.
        st["feedback_id"] = review_feedback.window_id(st["key"], st["pending_refs"])
    text += (OBSERVATION_RULES + _turn_notes(st, stored, offline, harness, conversation_id) + _stored_notes(stored)
             + _ack_notes(vault, harness, conversation_id, st))
    if hint := display.instruction(vault, s, st["through"]):
        st["optional_fields"] = hint
        text += "\n" + hint
    if "feedback_id" in st:
        text += "\n" + review_feedback.instruction()
    return {**st, "text": text + organization_text}
