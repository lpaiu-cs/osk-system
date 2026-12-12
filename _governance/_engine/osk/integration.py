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

from . import (conversation_capture, conversation_review, conversation_state, core, distillation, node_checks,
               organization, raw, transcripts, write)
from .vault import Vault


def unlanded(vault: Vault) -> str:
    """소속 scope가 없는 대화의 검토가 소속을 정하는 순서(시행령 §3 9항 · Mechanism §9-4 3항)."""
    return (
        "이 대화는 아직 소속 scope가 없다(시행령 §3 9항). 먼저 남길 것이 있는지 판정한다. 남길 것이 없으면 "
        "소속을 정하지 않고 no_value로 닫는다 — 닫음은 이번 범위에만 미치고, 대화가 이어지면 이어진 턴을 "
        "다시 판정한다. 남길 것이 있으면 다음 순서로 소속을 정한다. ① 그 활동의 scope가 있으면 그 scope다 — "
        "같은 활동의 다른 이름, 같은 저장소와 그 포크, 기존 scope의 활동 범위 안의 작업이 든다 — 다른 활동의 "
        "저장소를 모듈로 품은 프로젝트에서 그 모듈을 고친 작업은 그 모듈의 활동의 scope다. "
        "② 없고 고유한 작업 대상(저장소·연구 과제 등)을 가진, 이어지는 활동이면 그 정본 이름으로 scope를 "
        "새로 연다. ③ 둘 다 아니면 scope를 열지 않는다 — Person에 둘 것만 Person Space에 두고, 그 근거 "
        "라운드는 cite_round로 인용한다(인용 기록은 루트 `_cited/` 한 자리라 착지가 필요 없다). Person에 쓰기 전에 그 facet의 율령 노드"
        "(`<facet>-law`)를 먼저 읽고, 활성인 율령이 없으면 쓰지 않는다 — 대화 안에서는 율령 작성을 사용자에게 "
        "제안하고, 정기 실행은 deferred로 남긴다(시행령 §4 8항). "
        f"①·②의 노드는 create_node(space=\"{vault.scope}/<이름>\")로 그 scope에 쓴다 — 성공한 쓰기가 그 scope를 "
        "이 프로젝트의 결속에 더한다. 그 scope를 overview로 보고 허브 트리에서 노드의 자리를 정한다.\n")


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
            value = json.loads(p.read_text(encoding="utf-8"))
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
                awaiting_native.append({"harness": s["harness"], "conversation_id": s["conversation_id"],
                                        "state": "awaiting_native", "transcript_path": s["transcript_path"]})
                continue
            # A worker without the conversation takes stored rounds, receipts, and the
            # unreviewed turns of a conversation that ended on this device (Mechanism §9-4 3항).
            pending = current["pending_refs"]
            # An ended Claude conversation whose last turn never finished is read once more:
            # the idle close turns that tail into an interrupted round to review.
            idle_tail = s["harness"] == "claude" and s["capture_pending"] and not s["capture_error"]
            # A missing-source error whose file is found again is retried even when it reads
            # as before: compressing a rollout keeps its fingerprint (#203). Other errors wait
            # for a change — retrying an unchanged source only repeats them.
            retry = current["capture_recovery"]["state"] == "retryable"
            if (changed or retry or any(not r.get("resumed") for r in current["repair_pending"].values())
                    or any(not raw.is_native(ref) for ref in pending)
                    or (pending or idle_tail) and conversation_capture.ended_source(vault, s)):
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
        if not conversation_capture.state_view(vault, s)["pending_refs"]:
            continue
        job = prompt(vault, s["harness"], s["conversation_id"], offline=True)
        if not job["pending_refs"]:
            continue
        job["prompt"] = job.pop("text")
        jobs.append(job)
    return {"ok": not errors, "jobs": jobs, "remaining": remaining, "errors": errors,
            "awaiting_native": awaiting_native}


def capture_known(vault: Vault, tried=None) -> dict:
    """이 vault가 추적하는 대기 대화를 모두 포착한다. 모델을 부르지 않는다 — 하루 묶음은 공급자의
    한도와 무관하게 하루 시작에 한 번 부른다(#175). 실패마다 이번에 새로 생긴 것인지(`new_error`)를
    적는다 — 원본이 지워진 대화는 날마다 같은 오류로 다시 실패한다."""
    states, _, errors, awaiting_native = _known_pending(vault, None, tried)
    captures = []
    for s in states:
        try:
            result = conversation_capture.capture(vault, s["harness"], s["conversation_id"],
                             s.get("capture_path") or s["transcript_path"], s["session"], s.get("space"))
            if result.get("appended") or not result.get("ok"):   # 실행 기록에는 바뀐 것만 남긴다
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
            c = json.loads(p.read_text(encoding="utf-8"))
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
    메시지 앞에서 잘린 흔적(`_cut_before`)을 지닌 사본이 그 마지막 턴보다 뒤에 첫 턴을 열었고 원래 대화가
    조용해졌으면 버린 갈래다. 흔적 없이 턴 경계에서 가른 사본은 시각만으로 되감기와 가를 수 없어 판단에
    쓰지 않는다. 검토하지 않은 것만 돌려준다. 원래 대화가 다시 이어지면 이 판단은 서지 않는다
    (`_capture_apply`가 되살린다)."""
    indices = [i for i, r in enumerate(s["rounds"]) if not r.get("reverted_reviewed")]
    ids = [s["rounds"][i]["id"] for i in indices]
    kept = [ids.index(branch) for _, branch in copies if branch in ids]
    if not kept or s.get("repair_pending"):
        return None
    start = max(indices[max(kept)] + 1, s["reviewed_count"])
    native = conversation_capture.ended_source(vault, s)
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
            _cursor_reviewed_claude(vault, json.loads(p.read_text(encoding="utf-8")), root, reviewed)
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
    if (s["harness"], s["conversation_id"]) in copies and conversation_capture.state_view(vault, s)["pending_refs"]:
        if _drop_fork_rewound(vault, s["harness"], s["conversation_id"], copies[s["harness"], s["conversation_id"]]):
            with conversation_state.state_lock(vault, s["harness"], s["conversation_id"]) as p:
                s = conversation_state.load_state(vault, p, s["harness"], s["conversation_id"])
    return s, closed


def _bundle_room(jobs: list, job: dict, limit: int, bundle: int, scope: str | None, room: int) -> tuple[str | None, int]:
    if bundle and len(jobs) == limit:
        scope = job.get("review_scope")
        return scope, (bundle - len(job["pending_refs"]) if scope else 0)
    if len(jobs) > limit:
        return scope, room - len(job["pending_refs"])
    return scope, room


def catchup(vault: Vault, limit: int = 20, *, max_rounds: int = conversation_state.MAX_REVIEW_ROUNDS, tried=None, capture_new: bool = True,
            exclude=frozenset(), bundle: int = 0) -> dict:
    """Bounded scheduler catch-up of known own vault states; never inject these in a normal session.
    포착(모델 비용이 없다)과 작업 선택을 나눈다. 대기 전체를 먼저 포착하고, 따라잡은 커서로
    다시 세운 순서에서 `limit`개를 고른다 — 작업이 차면 포착도 멈추던 때에는 뒤에 선 대화의 새
    턴이 추적되지 않아, 새 턴으로 다시 열린 대화가 순서에 오르지 못했다(#179). 작업을 만들지
    못한 대화(원본 유실·포착 실패 등)와 `exclude`의 작업(하루 묶음에서 그날 진척 없던 것)은 건너뛰고
    다음 대화로 `limit`을 채운다. `bundle`을 주면 그 뒤에 같은 scope의 작은 꼬리 — 대기 전체가 남은
    턴에 드는 대화 — 를 더해 모두 `bundle` 턴까지 고른다: 묶음을 띄우는 고정비가 턴 수보다 크다(#306
    D5). `capture_new=False`는 선택만 한다 — 하루 묶음은 하루 시작에 `capture_known`으로 한 번만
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
            pending = conversation_capture.state_view(vault, s)["pending_refs"]
            closed_convs += int(bool(closed) and not pending)
            if not pending or len(jobs) >= limit and (len(pending) > room or conversation_review.review_scope(vault, s) != scope):
                continue
            job = prompt(vault, s["harness"], s["conversation_id"], include_organization=False,
                         max_rounds=max_rounds, offline=True)
            if job["pending_refs"] and job["key"] not in exclude:
                job["prompt"] = job.pop("text")
                jobs.append(job)
                scope, room = _bundle_room(jobs, job, limit, bundle, scope, room)
        except Exception as exc:      # 격리: 대화 하나의 실패를 적고 나머지 대화를 잇는다
            errors.append({"harness": s["harness"], "conversation_id": s["conversation_id"], "error": str(exc)})
    return {"ok": not errors and all(r["ok"] for r in captures), "jobs": jobs,
            "captures": captures, "remaining": max(0, len(states) - len(jobs) - closed_convs), "errors": errors,
            "awaiting_native": awaiting_native, **({"deduped_turns": deduped_turns} if deduped_turns else {})}


def _select_repair(s: dict, st: dict, max_rounds: int, tokens: list | None = None) -> None:
    """정정으로 다시 열린 검토 가운데 가장 이른 것을 이번 범위로 삼는다."""
    pool = s["repair_pending"] if tokens is None else tokens
    token = min(pool, key=lambda t: (s["snapshots"][t]["count"], t))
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


def _eligible_repairs(s: dict, offline: bool, ended) -> list:
    """이번 검토 경로가 처리할 수 있는 복구 대기 토큰 — 비동기 재개 원본 턴은 일반 원본 턴과 같이
    오프라인에서는 대화가 조용해졌을 때만 고르고, 원본 소실로 닫힌 턴은 뺀다(#425)."""
    lost = set((s.get("source_lost") or {}).get("refs", []))
    return [t for t, item in s.get("repair_pending", {}).items()
            if not item.get("resumed")
            or (not offline or ended) and not all(ref in lost for ref in item.get("refs", []))]


def _range_end(s: dict, max_rounds: int, offline: bool, ended, deduped: set[str]) -> tuple[int, int]:
    """`reviewed_count`에서 시작해 `deduped` 턴을 건너뛰며 최대 `max_rounds`개의 검토 대상 턴을 담는 끝 위치."""
    i, picked, total = s["reviewed_count"], 0, len(s["rounds"])
    while i < total:
        ref = s["rounds"][i]["ref"]
        if ref in deduped:
            i += 1
            continue
        if offline and not ended and raw.is_native(ref):
            break
        if picked >= max_rounds:
            break
        picked += 1
        i += 1
    return i, picked


def _select_range(vault: Vault, s: dict, st: dict, max_rounds: int, offline: bool) -> None:
    """이번 검토가 볼 범위를 고르고 그 snapshot을 상태에 적는다 — `through`·`pending_refs`·`remaining_rounds`."""
    ended = conversation_capture.ended_source(vault, s) if offline else None
    deduped = conversation_state.deduped_refs(s)
    repairs = _eligible_repairs(s, offline, ended)
    if repairs:
        _select_repair(s, st, max_rounds, repairs)
        return
    count, picked = _range_end(s, max_rounds, offline, ended, deduped)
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
    text = (f"[osk 대화별 통합 대기 — {harness}/{conversation_id}]\n"
            f"공유 scope 기억 session={json.dumps(st['session'], ensure_ascii=False)}와 "
            "이 대화의 검토 상태는 별개다. 공유 기억이 비어 있어도 검토한다.\n")
    if st["capture_error"]:
        text += f"포착 진단: {st['capture_error']} — 미완료로 남았다. 본 작업은 계속할 수 있다.\n"
    if st["capture_recovery"]["next_action"]:
        text += f"포착 재개: {st['capture_recovery']['next_action']}\n"
    if st["raw_review"]["state"] == "native" and not offline:
        # The range by position and short ID: the reviewer's latest turn is usually past it (#219).
        # A Stop fork gets it as a field; its packet drops this text (#226).
        st["range"] = conversation_state.range_text(s, st["pending_refs"])
        text += (f"이번 검토 범위는 이 대화의 {st['range']}다. 원문은 vault에 "
                 "옮기지 않았다(시행령 §2 2항). 범위 밖의 턴은 이 검토의 근거가 되지 못한다 — 그 턴은 "
                 "자기 차례의 검토에서 다룬다.\n")
    elif st["raw_review"]["state"] == "verified":
        text += ("이번 검토 범위의 저장된 raw 좌표·해시는 일치한다. 원본 포착의 미완료와 구분해 "
                 "이 범위만 검토할 수 있다. 원본 소실을 no_value의 사유로 쓰거나 미포착 꼬리를 ACK하지 않는다.\n")
    elif st["raw_review"]["state"] == "unavailable":
        text += ("저장된 raw 검증 실패로 이번 범위의 증류·ACK를 보류한다. 원본 좌표·해시를 복구한 뒤 "
                 f"다시 검토한다: {st['raw_review']['error']}\n")
    if st["failed_rounds"] or st["interrupted_rounds"]:
        text += (f"원문에 실패 종료 {st['failed_rounds']}·종료 기록 없이 다음 턴으로 넘어간 부분 기록 "
                 f"{st['interrupted_rounds']}건이 포함된다. 관측 보존이며 작업 성공을 뜻하지 않는다.\n")
    if st["harness"] == "codex":
        text += ("native_trigger는 goal·heartbeat·다른 대화에서 전달된 메시지 또는 실패·중단 뒤 입력 없는 턴이다. 앞 입력은 문맥으로만 "
                 "보존하며 같은 의도의 재개라고 확정하지 않는다. 새 사용자 발화로 해석하지 말고, "
                 "명시 지시 증류와 자율 성장의 증거를 구분하라.\n")
    if st["inherited_rounds"] and st["harness"] == "codex":
        text += (f"fork 부모 대화의 과거 {st['inherited_rounds']}턴은 부모의 몫이다 — 이 대화의 검토 대상이 "
                 "아니고, 부모의 검토 대기도 그대로 남는다. 부모가 이 기기에서 추적되지 않으면 그 턴은 부모 "
                 "대화를 capture해 그쪽에서 검토한다.\n")
    elif st["inherited_rounds"]:
        text += (f"같은 scope의 부모 대화가 이미 추적한 과거 {st['inherited_rounds']}라운드는 이 대화의 "
                 "검토 대상이 아니다. 부모의 미검토 대기는 그대로 남는다.\n")
    if (st.get("coverage") or {}).get("ancestor_pending_tails"):
        text += ("fork 부모의 선언된 history 범위에 미완료 꼬리가 있다. 자식의 종료로 부모 턴을 "
                 "완료하거나 ACK하지 않는다. 부모 원본·검토 대기를 별도로 확인한다.\n")
    return text


def _rewind_notes(s: dict, st: dict) -> str:
    """검토한 턴의 되돌림은 철회가 아니다. 관련 영수증의 좌표만 다음 검토에 알린다."""
    affected = set(s.get("rewind_refs", ()))
    if not affected or not st["pending_refs"] or st.get("repair") and not st["repair"].get("resumed"):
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
    note = ("이미 검토한 턴이 되돌려졌다. 되돌림만으로 기존 기억을 철회하지 않는다. "
            "관련 기억과 인용을 새 턴과 비교해 유지·보완·정정을 판단한다. 이전 인용만으로 새 검토를 닫지 않는다.")
    st["rewind_context"] = {"instruction": note, "prior_evidence": items}
    return note + " " + json.dumps(items, ensure_ascii=False) + "\n"


def _repair_notes(st: dict) -> str:
    """정정으로 다시 열린 검토라면 무엇이 정정됐고 무엇을 다시 봐야 하는가."""
    text = ""
    if st.get("repair"):
        text += ("이 snapshot은 이미 검토했지만, 그 뒤 저장 라운드가 정정되어 다시 열렸다(복구 대기). "
                 "새 대화의 완료 커서는 되감지 않았다. 정정된 라운드를 다시 읽고, 이전 증류가 정정 전 "
                 "내용에 기댔다면 현재 노드를 재검토해 별도 증류 key로 새 증거를 만든다. "
                 "같은 through로 명시적으로 재ACK하라. "
                 f"정정 사유: {st['repair']['reason']}\n")
        if st["repair"].get("corrected"):
            # A corrected cited round is not among the review's refs; name it to be read.
            text += ("정정된 라운드(`read_cited`로 정정본을 읽는다): "
                     + ", ".join(st["repair"]["corrected"]) + "\n")
        if st["repair"].get("targets"):
            text += ("그 라운드를 출처로 쓴 노드(정정본에 비추어 다시 판단한다): "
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
        text += ("기존 저장 증거가 있다. complete이면 본문을 다시 쓰지 말고 기존 key를 "
                 "preserved ACK의 targets에 재사용하라. 허브 연결만 pending이면 "
                 "update_node(name=proof.target.id, distill={resume:proof.key})를 부른 뒤 "
                 "같은 key로 ACK하라. body/summary/edges/anchors/settle/expect_hash는 보내지 않는다. "
                 "아래 증거의 실제 내용이 이번 검토 범위에 맞는지 먼저 확인하라.\n"
                 + json.dumps(st["previous_distillations"], ensure_ascii=False) + "\n")
    if discovered["errors"] or discovered["truncated"]:
        text += ("기존 증류 증거 조회가 불완전하다 — 이미 인용된 턴의 영수증을 다 보지 못했다. "
                 "그 턴의 노드를 새로 만들기 전에 search로 기존 노드를 확인하고, 확인할 수 없을 때만 "
                 "deferred로 남겨라. 진단: "
                 + json.dumps(st["proof_discovery"], ensure_ascii=False) + "\n")
    text += (f"이번 검토 snapshot의 작업 키: {st['key']}\n"
             f"새 증류의 distill.key는 `{st['key']}:<대상별 고정 접미사>`로 정하라. "
             "기존 노드 ID 또는 새 노드 제목의 고정 slug를 접미사로 쓴다. key는 한 요청에 "
             "결속되므로 그 요청의 재시도와 resume에만 그대로 재사용하고, 같은 대상에 다른 "
             "내용을 더 증류하면 접미사 뒤에 -2·-3을 붙인다. 여러 대상에 같은 key를 쓰지 않는다. "
             "새 snapshot은 새 작업 키를 쓴다. ACK만 유실됐다면 위 complete 증거의 "
             "기존 key를 targets에 재사용하며, 같은 본문을 새 key로 다시 쓰지 않는다.\n")
    return text


def _binding_notes(vault: Vault, s: dict, st: dict) -> str:
    """작업 폴더의 판별과 이 프로젝트의 결속 — 노드의 착지를 고르게 한다."""
    text = ""
    workspace = s.get("workspace") or {}
    if workspace.get("warning"):
        text += f"작업 폴더 판별: {workspace['warning']}\n"
    if workspace.get("one_off"):
        text += ("이 대화의 작업 폴더는 일회성 작업 폴더라 프로젝트 키를 결속하지 않는다(Mechanism §6-2 6항) — "
                 "쓰기 도구에 session을 주지 말고, 노드를 쓸 때마다 space를 준다.\n")
    elif st.get("session"):
        # 한 프로젝트가 여러 scope의 활동을 품는다(시행령 §3 10항) — 결속과 주된 scope를 알려 착지를 고르게 한다
        b = write.bindings(vault, st["session"])
        if b["scopes"]:
            text += (f"이 프로젝트의 결속: {', '.join(b['scopes'])}"
                     + (f" · 주된 scope {b['primary']}" if b["primary"] else
                        " · 주된 scope 없음 — 노드를 쓸 때마다 space를 준다")
                     + ". 다른 scope의 활동이면 create_node의 space에 그 scope를 준다(결속에 더해진다). "
                       "이 프로젝트 자체의 활동이 속한 scope를 확인했으면 review의 primary_scope로 지정한다.\n")
    return text


# 시행령 §3 8항(2026-11-10 사용자 결정, #273 질문 3): 대화 검토는 결속 scope의 허브 트리만 싣는다. 다른
# scope와 Domain의 주장은 주제 검색으로만 에이전트 앞에 놓이므로, 새 노드를 쓰기 전의 검색을 지시로 강제한다.
_SEARCH_FIRST = (
    "노드를 새로 쓰기 전에 반드시 그 주제로 search를 먼저 불러 비슷한 기존 노드를 찾는다 — 결과에는 이 "
    "scope 밖의 다른 scope와 Domain 노드도 든다(시행령 §3 8항). 같은 scope·Person에 주장이 같은 노드가 있으면 "
    "갱신하고(Domain 노드는 원료 라운드 직접 증류 불가 — Scope에 두고 derived-from), 새 노드가 "
    "찾은 노드의 주장에 실제로 기대면 derived-from으로 건다. 주제만 겹치면 걸지 않는다. search를 한 번도 "
    "부르지 않은 세션의 create_node는 거부된다(Mechanism §6-2 10항). "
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
        text += ("노드의 분할과 자리는 이 검토가 정한다. 자리는 최상위 허브에서 그 주제를 덮는 하위 허브로 내려가 "
                 "더 내려갈 곳이 없는 허브이며, 그 허브의 기존 갈래에 잇거나 없으면 새 갈래를 연다(시행령 §3 8항). "
                 "create_node의 space에는 그 군집 경로를, distill.hub에는 그 허브의 이름(경로의 마지막 마디)을 쓴다. "
                 "허브의 분화는 조직 검토가 맡으므로 하위 군집을 열지 않는다. 분화가 필요해 보이면 그 제안을 reason에 "
                 "남긴다. 이 scope의 허브 트리:\n" + tree + "\n")
    return text


# #491 Step 2b: 출처 원장(_ledger/provenance.jsonl) 기반 증명, covered_by 0바이트 재확인, 2칸 관측 문법.
_OBSERVATION_RULES = (
    "검토하는 턴이 현행 노드보다 오래됐을 수 있다. 옛 사실은 날짜를 붙인 이력으로만 더하고, "
    "현행 주장을 옛 내용으로 바꾸거나 약화·재배열하지 않는다. 선후가 불분명하면 보류한다. "
    "distill.sources의 원료 라운드 출처는 출처 원장(`_ledger/provenance.jsonl`)이 자동 보존하므로 "
    "모든 라운드마다 `# 관측` 줄을 달지 않아도 된다(derived-from은 노드만 받는다). "
    "기존 노드가 이미 품고 있는 결정을 본문 변경 없이 재확인만 할 때는 노드를 고쳐 쓰지 말고 "
    "`update_node(name=..., distill={key, sources, covered_by})`에 본문(`main_prose`)의 유일 구절(10..200자)을 "
    "넘겨 0바이트로 기록한다. 사람이 읽을 핵심 관측을 노드 끝 `# 관측` 절에 남길 때는 2칸 형식 "
    "`- 날짜 · `좌표` — 그 턴이 보인 것(50자 안팎)`으로 적는다(구형 3칸 `지지|조건|반례` 금지). "
    "노드 끝에 관측 절(`# 관측`)이 이미 있으면 새로 열지 않고 거기에 잇고, "
    "그 턴을 노드의 말로 해석했으면 해석을 같은 줄에 적는다. "
    "좌표는 링크가 아니라 코드 글자로, 회상·인용 결과의 coordinate를 쓴다(`42cf0fc0#1`, "
    "`42cf0fc0#41–42`, `42cf0fc0#12,45–47,88`). "
)


def _turn_notes(st: dict, stored: list, offline: bool, harness: str, conversation_id: str) -> str:
    """범위 안의 원본 턴을 어떻게 읽고 인용하는가 — 그 턴이 검토자의 문맥에 있는지에 따라 다르다."""
    text = ""
    turns = len(st["pending_refs"]) - len(stored)
    if turns and offline and st.get("repair") and not st["repair"].get("resumed"):
        # Only stored and cited rounds are corrected; the original turns in the range were not.
        text += (f"원본 턴 {turns}개는 정정되지 않았으니 원문을 다시 읽지 않는다 — 정정된 라운드만 "
                 "새로 판단한다.\n")
    elif turns and offline:
        # The conversation ended before its own review: read only these turns from this
        # device's transcript, earlier context only on demand (Mechanism §9-4 3항). MCP
        # reads them; a sandboxed worker cannot run the CLI.
        text += (f"원본 턴 {turns}개는 검토 시점 전에 끝난 대화의 미검토 턴이다. 각 턴을 "
                 "read_cited(ref=<그 원본 턴>)로 이 기기의 원본 전사에서 그 턴만 읽는다. "
                 "턴마다 선별본(≤6000자)과 바로 앞 턴의 `previous`가 온다. 앞선 맥락은 판단에 꼭 필요할 때만 "
                 "`previous`로 한 턴씩 거슬러 읽고, 대화 전체를 읽지 않는다. 노드로 옮길 지식이 나온 턴만 "
                 f"cite_round(conversation=\"{harness}/{conversation_id}\", turn=<턴 ID>)로 인용하고, 받은 "
                 "round_ref를 distill.sources로 써 출처 원장과 허브 Link를 완성한다(기존 본문 재확인은 covered_by).\n")
    elif turns:
        # The reviewer usually holds these turns, but not after a compaction: one call reads
        # the range (#219). Citing is the only vault write of dialogue, and only for evidence a
        # node needs (Mechanism §9 9항).
        text += (f"원본 턴 {turns}개 중 이 대화 문맥에 남은 턴은 다시 읽지 않고 현재 scope_memory와 함께 "
                 "후보를 찾는다. 압축 등으로 문맥에 없는 턴이 있으면 "
                 f"read_cited(conversation=\"{harness}/{conversation_id}\", through=아래 through)로 "
                 "이 범위만 한 번에 읽는다(턴마다 발화·응답 각 ≤1500자). 노드로 옮길 지식이 나온 범위 안 "
                 f"턴만 cite_round(conversation=\"{harness}/{conversation_id}\", quote=그 턴 사용자 발화의 "
                 "짧은 일부 또는 turn=read_cited가 준 short)로 인용하고, 받은 "
                 "round_ref를 distill.sources로 써 출처 원장과 허브 Link를 완성한다(기존 본문 재확인은 covered_by). 범위 안에 남길 지식이 없으면 no_value로 닫는다.\n")
    return text


def _stored_notes(stored: list) -> str:
    """저장된 기록을 읽는 법과 그 좌표들."""
    text = ""
    if stored:
        text += ("저장된 기록은 현재 scope_memory와 함께 read_cited(view=review) 선별본으로 본다. "
                 "보존할 주장이나 모순을 확인할 때만 query로 필요한 원료 근거를 좁혀 읽고, 원본 hash를 "
                 "출처에 쓴다. 선별본 생략은 무가치의 증거가 아니다. 원래 세션도 선의로 일했다 — "
                 "대화가 진술한 도구 결과는 그 세션의 보고로 받아 진술된 만큼 쓰고, 도구 원문이 "
                 "안 보인다는 이유로 보류하지 않는다. 진술되지 않은 것은 지어내지 않는다. "
                 "max_chars 증가·기록 전량 이어읽기·전사 전체 shell 출력으로 우회하지 않는다. "
                 "선택한 기록 출처와 허브 Link를 distill로 완성한다.\n" + "\n".join(stored) + "\n")
    return text


def _ack_notes(vault: Vault, harness: str, conversation_id: str, st: dict) -> str:
    """판정을 적어 내는 명령과 그 꼴."""
    command = core.cli_command(vault, "integration", "review", "--harness", harness,
                               "--conversation", conversation_id)
    text = "남길 지식이 없는 라운드까지 노드에 억지로 넣지 않는다.\n"
    text += (f"실행 명령({ 'PowerShell' if os.name == 'nt' else 'shell' }):\n{command}\n위 명령에 UTF-8 JSON을 stdin으로 전달하라: "
             + json.dumps({"through": st["through"], "outcome": "preserved|summary|no_value|deferred",
                           "reason": "검토 범위와 선택/생략 이유", "targets": [{"key": "완료한 distill key"}]}, ensure_ascii=False)
             + "\npreserved는 실제 노드·출처·허브 완료 영수증을 확인한다. summary는 현재 공유 기억의 "
             "정확한 발췌를 targets=[{text:...}]로 제출하며 노드 보존 성공으로 세지 않는다. "
             "no_value도 사유를 남기고, deferred는 대기를 유지한다. 기억 hash 변화만으로 완료되지 않는다. "
             "기계 검사는 저장·배선만 확인하며 의미 타당성은 원문과 따로 대조한다.")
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
                    if scopes and include_organization else [])
    except (OSError, ValueError, write.WriteError) as exc:
        text += f"참조·조직 검토는 대기 중이다: {exc}. 아래 대화 통합은 계속한다.\n"
    st["organization_jobs"] = jobs
    organization_text = organization.prompt(vault, jobs)
    if not organization_in_text:
        organization_text = ""  # the hook budgets organization_jobs as its own block (`osk.hook_text`)
    if not st["pending_refs"]:
        return {**st, "text": text + "검토할 완료 라운드가 아직 없다. 종료 꼬리는 같은 대화 재개 또는 명시 capture로 따라잡는다." + organization_text}
    text += _distillation_notes(vault, harness, conversation_id, s, st)
    stored = [ref for ref in st["pending_refs"] if not raw.is_native(ref)]
    text += (_binding_notes(vault, s, st) + _SEARCH_FIRST + node_checks.CLAIM_GUIDANCE
             + "오래 쓸 지식만 Scope 노드로 옮긴다. ")
    # 허브 트리의 scope — 고정한 착지, 없으면 주된 scope
    text += _landing_notes(vault, s, st, scopes[0] if scopes else None)
    text += (_OBSERVATION_RULES + _turn_notes(st, stored, offline, harness, conversation_id) + _stored_notes(stored)
             + _ack_notes(vault, harness, conversation_id, st))
    return {**st, "text": text + organization_text}
