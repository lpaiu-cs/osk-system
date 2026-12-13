"""osk.provenance — Git 추적 영수증 출처 원장(`_ledger/provenance.jsonl`, #491).

로컬 증류 저널(`osk-distillation-*.json`)은 기기 로컬 장애 복구용이고, 이 대장이
다기기 동기화되는 노드별 출처 이력의 정본이다.

설계 규율:
- 최소 필드만 기록한다(`version`, `rid`, `at`, `event_id`, `kind`, `node_id`, `sources`,
  보호영역 안일 때 선택적 `region_heads`). 기기 로컬 `path`·`native`·`binding`·문단 해시는 담지 않는다.
- 분산 멱등성: `merge=union` 뒤 같은 `event_id`의 동일 페이로드는 논리 중복 제거하고,
  같은 `event_id`에 다른 페이로드가 충돌하면 무결성 위반으로 거부·보고한다.
- 보호영역 반려(`revert`): 물리적 행 삭제 대신 append-only 취소 이벤트(`kind="revoked"`)를
  남겨 `merge=union`으로 되살아나는 일을 막는다. 취소 대상은 로컬 저널이 아닌 `protect`·`approve`의
  `provenance_seen` 인과 경계와 반려 대상 영역 귀속(`region_heads`·반려 전 영역 노드)으로 결정한다.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import approvals, region_tree
from .core import effective_parents, heads, ledger_append, ledger_read, mutation_lock, mutation_lock_path
from .errors import WriteError
from .vault import Vault

KINDS = ("distilled", "covered", "revoked")


def ledger_path(vault: Vault) -> Path:
    return vault.provenance


def canonical_sources(sources: list[dict]) -> list[dict]:
    """출처 목록을 `(ref, hash)` 최소 정본 형식으로 정규화·정렬·중복 제거한다."""
    if not isinstance(sources, list) or not sources:
        raise WriteError("provenance sources must be a nonempty list")
    pairs: set[tuple[str, str]] = set()
    for src in sources:
        if not isinstance(src, dict):
            raise WriteError("provenance source entry must be a dict")
        ref, h = src.get("ref"), src.get("hash")
        if not isinstance(ref, str) or not ref.strip() or not isinstance(h, str) or not h.strip():
            raise WriteError("provenance source requires nonempty ref and hash")
        pairs.add((ref.strip(), h.strip()))
    return [{"ref": ref, "hash": h} for ref, h in sorted(pairs)]


def canonical_region_heads(region_heads: dict[str, str] | None) -> dict[str, str]:
    """보호영역 결속 맵(`{region: approval_head_rid}`)을 정규화·정렬한다."""
    if region_heads is None:
        return {}
    if not isinstance(region_heads, dict):
        raise WriteError("provenance region_heads must be a dict")
    pairs: list[tuple[str, str]] = []
    for reg, rid in region_heads.items():
        if not isinstance(reg, str) or not reg.strip() or not isinstance(rid, str) or not rid.strip():
            raise WriteError("provenance region_heads requires nonempty string region and rid")
        pairs.append((reg.strip(), rid.strip()))
    return dict(sorted(pairs))


def event_id_for(kind: str, key: str, node_id: str) -> str:
    """기기 간 결정적 논리 이벤트 ID — 같은 `(kind, key, node_id)`는 같은 ID를 받는다."""
    if kind not in ("distilled", "covered"):
        raise ValueError(f"unsupported provenance event kind: {kind}")
    digest = hashlib.sha256(f"{kind}\0{key}\0{node_id}".encode("utf-8")).hexdigest()
    return f"prov:{digest[:32]}"


def _norm_source_tuples(srcs) -> tuple[tuple[str, str], ...] | None:
    if not isinstance(srcs, list) or not srcs:
        return None
    norm: set[tuple[str, str]] = set()
    for src in srcs:
        if not isinstance(src, dict):
            return None
        ref, h = src.get("ref"), src.get("hash")
        if not isinstance(ref, str) or not ref.strip() or not isinstance(h, str) or not h.strip():
            return None
        norm.add((ref.strip(), h.strip()))
    return tuple(sorted(norm))


def _norm_region_heads(raw_heads) -> tuple[tuple[str, str], ...] | None:
    if raw_heads is None:
        return ()
    if not isinstance(raw_heads, dict):
        return None
    pairs: list[tuple[str, str]] = []
    for reg, rid in raw_heads.items():
        if not isinstance(reg, str) or not reg.strip() or not isinstance(rid, str) or not rid.strip():
            return None
        pairs.append((reg.strip(), rid.strip()))
    return tuple(sorted(pairs))


def _row_signature(row: dict) -> tuple | None:
    kind, nid = row.get("kind"), row.get("node_id")
    if kind not in KINDS or not isinstance(nid, str) or not nid.strip():
        return None
    if kind == "revoked":
        revokes = row.get("revokes")
        return ("revoked", nid, revokes) if isinstance(revokes, str) and revokes.strip() else None
    norm = _norm_source_tuples(row.get("sources"))
    heads = _norm_region_heads(row.get("region_heads"))
    acc = _norm_region_heads(row.get("accepted_regions"))
    if norm is None or heads is None or acc is None:
        return None
    if kind == "covered":
        cb = row.get("covered_by")
        return ("covered", nid, norm, cb, heads, acc) if isinstance(cb, str) and cb.strip() else None
    return ("distilled", nid, norm, heads, acc)


def revert_plan_path(vault: Vault) -> Path:
    """변경 잠금 안에서는 한 번에 한 반려만 진행된다. git 공용 디렉터리에서도 작업본별로 구분한다."""
    key = hashlib.sha256(os.path.normcase(str(vault.root)).encode()).hexdigest()[:16]
    return mutation_lock_path(vault).with_name(f"osk-revoke-{key}.json")


def _revocation(event_id: str, node_id: str, reason: str = "revert") -> dict:
    return {"version": 1, "event_id": f"revoke:{event_id}", "kind": "revoked",
            "node_id": node_id, "revokes": event_id, "reason": reason}


def _revert_plan(vault: Vault, path: Path, retry_region: str | None = None) -> dict | None:
    """표시 직전 중단은 복원 전·후 두 상태만 자동 판정한다. 중간 상태는 같은 반려만 이어받는다."""
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:  # 조회와 복구 완료가 경합했다.
        return None
    if plan["restored"]:
        return plan
    reg = plan["region"]
    head = approvals.region_record(vault, reg)
    if not head or head["rid"] != plan["prior"]:
        raise ValueError("The approval record changed during the revert. The recovery plan was preserved. "
                         f"Review it with osk revert \"{reg}\" --recover")
    tree = region_tree.working_tree_hash(vault, reg)
    if tree == plan["target_tree"]:
        plan["restored"] = True
    elif tree is not None and tree == plan.get("before_tree"):
        return None
    elif retry_region != reg:
        raise ValueError("Revert restoration is uncertain. Back up external changes, review the diff and "
                         f"retry the revert: {reg}")
    return plan


def _missing_revocations(rows: list[dict], targets: dict[str, str]):
    events, _, revoked = _scan_events(rows)
    for eid, nid in targets.items():
        if eid in revoked:
            continue
        if events.get(eid, {}).get("node_id") != nid:
            raise ValueError(f"Could not verify the source to revert: {eid}")
        yield eid, nid


def read_rows(vault: Vault) -> list[dict]:
    """조회는 대장을 쓰지 않는다. 미완료 반려가 있을 때만 취소될 출처를 겹쳐 읽는다."""
    path = revert_plan_path(vault)
    plan = _revert_plan(vault, path) if path.exists() else None
    rows = ledger_read(vault.provenance)
    if plan:
        rows.extend(_revocation(eid, nid) for eid, nid in _missing_revocations(rows, plan["targets"]))
    return rows


def apply_revocations(vault: Vault, targets: dict[str, str]) -> None:
    """변경 잠금 안에서 반려 당시 확정한 출처 중 아직 취소되지 않은 것만 기록한다."""
    for eid, nid in _missing_revocations(ledger_read(vault.provenance), targets):
        if not record_revoked(vault, eid, nid):
            raise ValueError(f"Could not cancel the reverted source: {eid}")


def finish_revert(vault: Vault, *, retry_region: str | None = None) -> dict[str, str]:
    """잠금 안에서 중단된 취소를 마친다. 재반려가 이어받을 대상은 새 계획이 저장될 때까지 둔다."""
    path = revert_plan_path(vault)
    if not path.exists():
        return {}
    plan = _revert_plan(vault, path, retry_region)
    if plan:
        if not plan["restored"]:
            return plan["targets"]
        apply_revocations(vault, plan["targets"])
    path.unlink(missing_ok=True)
    return {}


def recovery_review(vault: Vault, region: str) -> dict:
    """승인 계보가 달라진 미확정 반려만 사용자가 다시 판단한다. 일반 조회·동기화는 이 길을 쓰지 않는다."""
    path = revert_plan_path(vault)
    if not path.is_file():
        raise ValueError("No interrupted revert")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if plan["region"] != region or plan["restored"]:
        raise ValueError("This is not a pending revert for this region")
    recs = approvals.records(vault)
    branches = approvals.divergence(vault, region, recs)
    work = region_tree.working_tree_hash(vault, region)
    if not branches or approvals.ledger_is_damaged(vault, recs) or work is None:
        raise ValueError("Could not verify the approval record or working copy. The recovery plan was preserved")
    rids = [r["rid"] for r in branches]
    if rids == [plan["prior"]]:
        raise ValueError("The approval record is unchanged since the revert. Revert without --recover")
    seen, accepted = approvals.provenance_ancestry(region, recs, rids)
    rows = ledger_read(vault.provenance)
    if not seen.issubset({r.get("rid") for r in rows}):
        raise ValueError("The approved source record is missing. The recovery plan was preserved")
    protected = accepted_event_ids(rows, seen)
    events = event_index(rows)["by_eid"]
    targets = {eid: nid for eid, nid in _missing_revocations(rows, plan["targets"])
               if work != plan.get("before_tree") and eid not in protected
               and (events[eid].get("accepted_regions") or {}).get(region) not in accepted}
    return {"plan": plan, "branches": branches, "work": work, "targets": targets,
            "events": {eid: events[eid] for eid in plan["targets"] if eid in events}, "heads": heads(rows)}


def recover_revert(vault: Vault, region: str, reviewed: dict) -> None:
    """사용자가 확인한 취소만 기록한다. 파일 복원과 봉합 승인은 별개로 남긴다."""
    with mutation_lock(vault):
        if recovery_review(vault, region) != reviewed:
            raise ValueError("The reviewed revert plan, approval record, working copy or source changed. "
                             "Review again")
        if reviewed["targets"]:
            apply_revocations(vault, reviewed["targets"])
        revert_plan_path(vault).unlink()


def schema_errors(rows: list[dict]) -> list[str]:
    """대장 스키마와 논리 `event_id` 페이로드 충돌 검사(`validate.py`)."""
    errs: list[str] = []
    seen: dict[str, tuple] = {}
    for i, r in enumerate(rows, 1):
        if r.get("version") != 1:
            errs.append(f"Line {i}: unsupported version {r.get('version')!r}")
        eid = r.get("event_id")
        if not isinstance(eid, str) or not eid.strip():
            errs.append(f"Line {i}: missing event_id")
            continue
        sig = _row_signature(r)
        if sig is None:
            errs.append(f"Line {i}: required field violation (kind={r.get('kind')!r})")
            continue
        if eid in seen and seen[eid] != sig:
            errs.append(f"Line {i}: event_id conflict {eid} — different payloads for the same logical event")
        else:
            seen[eid] = sig
    return errs


def _build_event(eid: str, r: dict, sig: tuple) -> dict:
    entry = {
        "event_id": eid,
        "kind": sig[0],
        "node_id": sig[1],
        "sources": [{"ref": ref, "hash": h} for ref, h in sig[2]],
        "status": "active",
        "at": r.get("at"),
    }
    heads, acc = (sig[4], sig[5]) if sig[0] == "covered" else (sig[3], sig[4])
    if sig[0] == "covered":
        entry["covered_by"] = sig[3]
    if heads:
        entry["region_heads"] = dict(heads)
    if acc:
        entry["accepted_regions"] = dict(acc)
    return entry


def _conflict_entry(eid: str, prev_row: dict | None, row: dict) -> dict:
    nids = {nid.strip() for x in (prev_row, row) if isinstance(x, dict)
            and isinstance((nid := x.get("node_id")), str) and nid.strip()}
    return {"event_id": eid, "node_ids": nids, "reason": "event_id payload conflict"}


def _scan_events(rows: list[dict]) -> tuple[dict[str, dict], dict[str, dict], set[str]]:
    """원장 행을 훑어 `(유효 이벤트, 충돌 이벤트, 취소 대상 event_id 집합)`을 분리한다."""
    sigs: dict[str, tuple | None] = {}
    first_row: dict[str, dict] = {}
    valid: dict[str, dict] = {}
    revoke_targets: dict[str, str] = {}
    conflicts: dict[str, dict] = {}
    for r in rows:
        eid = r.get("event_id")
        if not isinstance(eid, str) or not eid.strip():
            continue
        sig = _row_signature(r)
        if eid in conflicts:
            nid = r.get("node_id")
            if isinstance(nid, str) and nid.strip():
                conflicts[eid]["node_ids"].add(nid.strip())
            continue
        if eid in sigs:
            if sig != sigs[eid]:
                valid.pop(eid, None)
                revoke_targets.pop(eid, None)
                conflicts[eid] = _conflict_entry(eid, first_row[eid], r)
            continue
        sigs[eid] = sig
        first_row[eid] = r
        if sig is not None and sig[0] == "revoked":
            revoke_targets[eid] = sig[2]
        elif sig is not None:
            valid[eid] = _build_event(eid, r, sig)
    return valid, conflicts, set(revoke_targets.values())


def inspect_events(rows: list[dict]) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """원장 행을 한 번 훑어 `(노드별 정상 이벤트, 노드별 event_id 충돌 보고)`를 돌려준다.

    동일 페이로드 중복(`merge=union`)은 1건으로 접고, 같은 `event_id`에 서로 다른 페이로드가
    충돌하면 정상 출처에서 제외하고 `conflicts_by_node`에 명시적으로 보고한다."""
    valid, conflicts, revoked = _scan_events(rows)
    by_node: dict[str, list[dict]] = {}
    for eid, ev in valid.items():
        if eid in revoked:
            ev["status"] = "revoked"
        by_node.setdefault(ev["node_id"], []).append(ev)
    conflicts_by_node: dict[str, list[dict]] = {}
    for eid, info in conflicts.items():
        item = {"event_id": eid, "reason": info["reason"]}
        for nid in sorted(info["node_ids"]):
            conflicts_by_node.setdefault(nid, []).append(item)
    return by_node, conflicts_by_node


def event_index(rows: list[dict]) -> dict:
    """원장 행을 한 번 훑어 `structure()`·검토 상태 조회용 스냅샷 색인을 만든다(#491)."""
    valid, conflicts, revoked = _scan_events(rows)
    by_eid = {eid: {**ev, "status": "revoked" if eid in revoked else "active"}
              for eid, ev in valid.items()}
    return {"by_eid": by_eid, "conflicts": set(conflicts), "revoked": revoked}


def matches_active_event(index: dict, event_id: str, node_id: str, sources: list[dict], *,
                         kind: str = "distilled", covered_by: str | None = None) -> bool:
    """사전 색인(`event_index`)에서 정확히 일치하는 활성·비충돌 이벤트가 있는지 판정한다."""
    if event_id in index["conflicts"]:
        return False
    ev = index["by_eid"].get(event_id)
    if not ev or ev["status"] != "active" or ev["kind"] != kind or ev["node_id"] != node_id:
        return False
    if kind == "covered" and ev.get("covered_by") != covered_by:
        return False
    try:
        return ev["sources"] == canonical_sources(sources)
    except WriteError:
        return False


def event_state_for_id(rows: list[dict], event_id: str) -> str:
    """`event_id`의 단순 존재 상태(`absent` | `revoked` | `present`)."""
    if any(r.get("kind") == "revoked" and r.get("revokes") == event_id for r in rows):
        return "revoked"
    return "present" if any(r.get("event_id") == event_id for r in rows) else "absent"


def index_events(rows: list[dict]) -> dict[str, list[dict]]:
    """원장 행에서 논리 중복 제거·충돌 제외·반려 상태를 반영한 `{node_id: [event, ...]}` 색인을 만든다."""
    return inspect_events(rows)[0]


def _event_state(rows: list[dict], event_id: str, want_sig: tuple) -> str:
    """`absent` | `active` | `revoked` | `conflict`."""
    revoked = any(r.get("kind") == "revoked" and r.get("revokes") == event_id for r in rows)
    matched = False
    for r in rows:
        if r.get("event_id") != event_id:
            continue
        sig = _row_signature(r)
        if sig != want_sig:
            return "conflict"
        matched = True
    if revoked:
        return "revoked"
    return "active" if matched else "absent"


def _want_signature(kind: str, node_id: str, sources: list[dict], *,
                    covered_by: str | None = None,
                    region_heads: dict[str, str] | None = None,
                    accepted_regions: dict[str, str] | None = None
                    ) -> tuple[list[dict], dict[str, str], dict[str, str], tuple]:
    norm = canonical_sources(sources)
    heads = canonical_region_heads(region_heads)
    acc = canonical_region_heads(accepted_regions)
    src_t = tuple((s["ref"], s["hash"]) for s in norm)
    head_t, acc_t = tuple(heads.items()), tuple(acc.items())
    sig = (("covered", node_id, src_t, covered_by, head_t, acc_t)
           if kind == "covered" else ("distilled", node_id, src_t, head_t, acc_t))
    return norm, heads, acc, sig


def event_state(vault: Vault, event_id: str, node_id: str, sources: list[dict], *,
                kind: str = "distilled", covered_by: str | None = None,
                region_heads: dict[str, str] | None = None,
                accepted_regions: dict[str, str] | None = None,
                rows: list[dict] | None = None) -> str:
    """해당 `event_id`의 기대 페이로드 대비 원장 상태(`absent` | `active` | `revoked` | `conflict`)."""
    _norm, _heads, _acc, want = _want_signature(
        kind, node_id, sources, covered_by=covered_by,
        region_heads=region_heads, accepted_regions=accepted_regions)
    data = read_rows(vault) if rows is None else rows
    return _event_state(data, event_id, want)


def has_active_event(vault: Vault, event_id: str, node_id: str, sources: list[dict], *,
                     kind: str = "distilled", covered_by: str | None = None,
                     region_heads: dict[str, str] | None = None,
                     accepted_regions: dict[str, str] | None = None,
                     rows: list[dict] | None = None) -> bool:
    """해당 `event_id`가 원장에 일치하는 페이로드로 확정되어 있고 취소되지 않았는가."""
    return event_state(
        vault, event_id, node_id, sources, kind=kind, covered_by=covered_by,
        region_heads=region_heads, accepted_regions=accepted_regions, rows=rows) == "active"


def _append_event(vault: Vault, eid: str, kind: str, node_id: str, sources: list[dict], *,
                  covered_by: str | None = None,
                  region_heads: dict[str, str] | None = None,
                  accepted_regions: dict[str, str] | None = None) -> str:
    norm, heads, acc, want = _want_signature(
        kind, node_id, sources, covered_by=covered_by,
        region_heads=region_heads, accepted_regions=accepted_regions)
    state = _event_state(read_rows(vault), eid, want)
    if state == "active":
        return eid
    if state == "revoked":
        raise WriteError("provenance event was revoked; use a new distill.key")
    if state == "conflict":
        raise WriteError(f"provenance event_id conflict: {eid}")

    def _expect(locked_rows: list[dict]) -> str | None:
        st = _event_state(locked_rows, eid, want)
        if st == "revoked":
            return "provenance event was revoked; use a new distill.key"
        if st == "conflict":
            return f"provenance event_id conflict: {eid}"
        return None

    row: dict = {
        "version": 1, "event_id": eid, "kind": kind,
        "node_id": node_id, "sources": norm,
    }
    if kind == "covered":
        row["covered_by"] = covered_by
    if heads:
        row["region_heads"] = heads
    if acc:
        row["accepted_regions"] = acc
    try:
        ledger_append(vault.provenance, row, expect=_expect)
    except ValueError as e:
        raise WriteError(str(e)) from e
    return eid


def record_distilled(vault: Vault, key: str, node_id: str, sources: list[dict], *,
                     event_id: str | None = None,
                     region_heads: dict[str, str] | None = None,
                     accepted_regions: dict[str, str] | None = None) -> str:
    """증류 출처 이벤트를 멱등 append한다. 동일 페이로드 중복은 건너뛰고 충돌·반려는 거부한다."""
    eid = event_id or event_id_for("distilled", key, node_id)
    return _append_event(vault, eid, "distilled", node_id, sources,
                         region_heads=region_heads, accepted_regions=accepted_regions)


def record_covered(vault: Vault, key: str, node_id: str, sources: list[dict], covered_by: str, *,
                   event_id: str | None = None,
                   region_heads: dict[str, str] | None = None) -> str:
    """재확인(`covered`) 출처 이벤트를 멱등 append한다. 동일 페이로드 중복은 건너뛰고 충돌·반려는 거부한다."""
    if not isinstance(covered_by, str) or not covered_by.strip():
        raise WriteError("covered provenance event requires nonempty covered_by")
    eid = event_id or event_id_for("covered", key, node_id)
    return _append_event(vault, eid, "covered", node_id, sources,
                         covered_by=covered_by.strip(), region_heads=region_heads)


def record_revoked(vault: Vault, event_id: str, node_id: str, reason: str = "revert") -> bool:
    """보호영역 반려로 효력이 사라진 출처 이벤트를 append-only로 취소한다(멱등)."""
    rows = ledger_read(vault.provenance)
    if any(r.get("kind") == "revoked" and r.get("revokes") == event_id for r in rows):
        return False
    if not any(r.get("event_id") == event_id for r in rows):
        return False
    ledger_append(vault.provenance, _revocation(event_id, node_id, reason))
    return True


def boundary(vault: Vault) -> list[str]:
    """변경 잠금 안에서 미완료 취소를 마친 뒤 protect·approve의 provenance_seen을 정한다."""
    finish_revert(vault)
    return heads(ledger_read(vault.provenance))


def accepted_event_ids(rows: list[dict], seen_heads: set[str]) -> set[str]:
    """`seen_heads`의 인과 조상 폐포에 포함된 논리 `event_id` 집합."""
    if not seen_heads:
        return set()
    par = effective_parents(rows)
    accepted_rids: set[str] = set()
    stack = list(seen_heads)
    while stack:
        rid = stack.pop()
        if rid in accepted_rids:
            continue
        accepted_rids.add(rid)
        stack.extend(par.get(rid, ()))
    return {r["event_id"] for r in rows
            if r.get("rid") in accepted_rids and isinstance(r.get("event_id"), str)}


def _should_revoke_on_revert(ev: dict, nid: str, region: str, accepted: set[str],
                             accepted_region_rids: set[str] | frozenset[str],
                             pre_region_ids: set[str] | frozenset[str],
                             covered_survives) -> bool:
    if ev["status"] != "active" or ev["event_id"] in accepted:
        return False
    if not (region in (ev.get("region_heads") or {}) or nid in pre_region_ids):
        return False
    if ev["kind"] == "covered":
        return not (covered_survives is not None and covered_survives(nid, ev.get("covered_by", "")))
    return (ev.get("accepted_regions") or {}).get(region) not in accepted_region_rids


def revert_targets(rows: list[dict], region: str, accepted_prov_heads: set[str],
                   surviving_outside_ids: set[str],
                   pre_region_ids: set[str] | frozenset[str] = frozenset(),
                   accepted_region_rids: set[str] | frozenset[str] = frozenset(),
                   covered_survives=None) -> dict[str, str]:
    """보호영역 반려(`region`)로 효력이 사라질 미승인 활성 이벤트를 고른다.

    - `distilled`: `provenance_seen` 조상 폐포 또는 승인 계보의 `accepted_regions`에 들면 보존, 아니면 취소.
    - `covered`: `provenance_seen`에 이미 들었거나, 반려 후 복원된 승인본에서 `covered_by`가 유일 일치로
      살아 있으면 보존하고, 노드 삭제·미승인 문장 소멸·중복 모호화(`hits != 1`) 시 취소한다."""
    accepted = accepted_event_ids(rows, accepted_prov_heads)
    by_node, _conflicts = inspect_events(rows)
    targets = {}
    for nid, events in by_node.items():
        if nid in surviving_outside_ids:
            continue
        for ev in events:
            if _should_revoke_on_revert(ev, nid, region, accepted, accepted_region_rids,
                                        pre_region_ids, covered_survives):
                targets[ev["event_id"]] = nid
    return targets


def active_raw_refs_by_node(vault: Vault) -> dict[str, list[str]]:
    """활성 출처 원장 이벤트가 기록한 노드별 원료 라운드 출처 ref 목록(참조 위상·이동 검사 공용, #491)."""
    by_node = index_events(read_rows(vault))
    out: dict[str, list[str]] = {}
    for nid, events in by_node.items():
        refs = sorted({
            s["ref"] for ev in events if ev.get("status") == "active"
            for s in (ev.get("sources") or ())
            if isinstance(s, dict) and isinstance(s.get("ref"), str) and "#" in s["ref"]
        })
        if refs:
            out[nid] = refs
    return out
