"""Bounded, resumable node -> provenance -> hub completion.

Receipts prove persisted text and references, never semantic correctness. A
receipt binds the paragraphs its write added or changed, so an unrelated later
edit of the same node keeps it; receipts written before that bind the whole file.
That full check is for the write and its acknowledgement. After acknowledgement
only `structure` is observed, and it reports rather than reopens.
The local journal is written before either graph write. All graph changes still
use write's ordinary validator/render/CAS path under one mutation lock.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import (approvals, contract, conversation_capture, conversation_state, distillation_store, evidence,
               graph, nodefile, person_review, prose, provenance, raw, region_tree, secrets, transcripts,
               write, placement)
from .core import local_lock_path, mutation_lock, posix_rel, resolve_in_root, sha256_bytes, sha256_file
from .naming import nfc
from .vault import Vault

# 증류가 쓰는 자리 — Person은 소속 scope 없는 세션이 Person에 둘 것만 남길 때다(시행령 §3 9항 3호).
_TARGETS = ("scope", "domain", "person")
_job_path = distillation_store.job_path
_load = distillation_store.load
_save = distillation_store.save
_unwrap = distillation_store.unwrap_ref
_source = distillation_store.resolve_source
_cites = distillation_store.cited_sources
_source_claude_key = distillation_store.source_claude_key
_node_claude_keys = distillation_store.node_claude_keys


def _sources_collect(vault: Vault, items, idx, *, read: bool = False) -> tuple[list[dict], list[str]]:
    """`distill.sources` 전 항목을 한 번에 검사해 유효 출처와 위반 목록을 함께 돌려준다(#455).
    `read`면 개인 글이 아닌 글도 읽은 판본을 요구한다 — 글을 읽고 해석하는 사용자상 검토다."""
    if not isinstance(items, list) or not items or len(items) > 64:
        return [], ["distill.sources requires 1..64 references"]
    records = raw.Records(vault)
    found: dict[str, dict] = {}
    errs: list[str] = []
    for i, item in enumerate(items):
        if isinstance(item, dict):
            if set(item) != {"ref", "hash"} or not isinstance(item["hash"], str):
                errs.append(f"sources[{i}]: a source snapshot must contain exactly two fields, ref and "
                            "hash. For a cited round, you can pass the round_ref string alone.")
                continue
            ref, expected = item["ref"], item["hash"]
        else:
            ref, expected = item, None
        try:
            source = _source(vault, ref, idx, records=records)
        except (write.WriteError, ValueError) as e:
            prefix = f"sources[{i}] ({ref!r}): "
            items_v = e.violations if isinstance(e, write.WriteError) else [str(e)]
            errs.extend(prefix + v for v in items_v)
            continue
        if (source.get("id") and (read or Path(source["path"]).parts[0] == vault.person)
                and (expected is None or ref != source["id"])):
            errs.append(f"sources[{i}]: cite this note by its read_node id and hash. If the server no longer "
                        "has the version you read, read the note again")
            continue
        # A partial read identifies the same file revision. Only source selection
        # accepts view_hash. Whole-body replacement still requires the full read.
        if source.get("id") and expected is not None:
            expected = expected.removeprefix("view:")
        if expected is not None and source["hash"] != expected:
            msg = ("source changed since selection; pending" if source.get("id") else
                   "hash does not match the cited round; pass the round_ref alone (the engine "
                   "reads its hash) — a turn's hash or cite_round's agent_sha256 is another "
                   "value; pending")
            errs.append(f"sources[{i}] ({ref!r}): {msg}")
            continue
        found[source["ref"]] = source
    return list(found.values()), errs


def _sources(vault: Vault, items, idx) -> list[dict]:
    found, errs = _sources_collect(vault, items, idx)
    if errs:
        raise write.WriteError(errs[0], errs)
    return found


def _hub_record(vault: Vault, p: Path, idx) -> dict:
    located = nodefile.live_locate(vault, p.stem, idx)
    if (located is None or not located.is_file() or not placement.is_hub(located)
            or not graph.same_file(located, p)):
        raise write.WriteError("distill.hub must name a unique existing hub")
    if placement.space_of(vault, located)[0] not in _TARGETS:
        raise write.WriteError("distillation cannot write protected or other spaces")
    node = contract.parse(located)
    return {"name": located.stem, "id": node.id, "path": posix_rel(located, vault.root),
            "before_hash": sha256_file(located), "hash": sha256_file(located)}


def _hub(vault: Vault, name: str, idx) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise write.WriteError("distill.hub must name an existing hub")
    raw_name = name.strip().replace("\\", "/").rstrip("/")
    if "/" in raw_name:
        cand = resolve_in_root(vault, raw_name)
        if cand is not None and cand.is_dir():
            hp = placement.hub_file(cand)
            if hp is not None and hp.is_file():
                return _hub_record(vault, hp, idx)
        if cand is not None and cand.is_file() and placement.is_hub(cand):
            return _hub_record(vault, cand, idx)
        raw_name = Path(raw_name).stem if raw_name.endswith(".md") else Path(raw_name).name
    p = nodefile.live_locate(vault, raw_name, idx)
    if p is None or not p.is_file() or not placement.is_hub(p):
        raise write.WriteError("distill.hub must name an existing hub")
    return _hub_record(vault, p, idx)


def _default_hub(vault: Vault, operation: str, request: dict, idx) -> dict:
    if operation == "create":
        dest = request.get("space")
        if not dest and request.get("session"):
            bound = write.resolve_session(vault, request["session"])
            dest = f"{vault.scope}/{bound}" if bound else None
        d = resolve_in_root(vault, dest) if isinstance(dest, str) and dest.strip() else None
        hp = placement.hub_file(d) if d is not None and d.is_dir() else None
        if hp is None:
            raise write.WriteError(
                "You can omit distill.hub only if the target cluster (space) already has a hub. Set space "
                "or specify an existing hub by name in distill.hub.")
        return _hub_record(vault, hp, idx)
    target_path = nodefile.live_locate(vault, request["name"], idx)
    if target_path is None or not target_path.is_file():
        raise write.WriteError("distillation target does not exist")
    hp = placement.hub_file(target_path.parent)
    if hp is None:
        raise write.WriteError(
            f"The cluster containing `{target_path.stem}` has no hub. Set distill.hub to the name of an "
            "existing hub.")
    return _hub_record(vault, hp, idx)


def _check_sources(vault: Vault, job: dict, idx, records: raw.Records | None = None) -> None:
    for old in job["sources"]:
        current = _source(vault, old["ref"], idx, records=records)
        if not old.get("id"):
            if (current["hash"] != old["hash"]
                    or raw.raw_file(vault, current["path"]) != raw.raw_file(vault, old["path"])):
                raise write.WriteError("raw source changed; pending")
            continue
        if current["hash"] != old["hash"] or (
                current["path"] != old["path"] and (not old.get("id") or
                Path(current["path"]).parts[:2] != Path(old["path"]).parts[:2])):
            raise write.WriteError("source changed or crossed its top-level cluster; pending")


def _segments(body: str, headings: bool = True, *, main_only: bool = False) -> list[str]:
    """보존 확인의 단위 해시."""
    src = prose.main_prose(body) if main_only else body
    return [sha256_bytes(t.encode()) for t in prose.segment_texts(src, headings)]


def _added_segments(old_body: str, new_body: str, headings: bool = True, *, main_only: bool = False) -> list[str]:
    """이 쓰기가 더하거나 바꾼 단위 — 영수증이 결속하는 것은 이것뿐이다."""
    before = set(_segments(old_body, headings, main_only=main_only))
    return sorted({s for s in _segments(new_body, headings, main_only=main_only) if s not in before})


def _check_target_binding(p: Path, body: str, target: dict) -> None:
    if target.get("covered_by"):
        _q, err = prose.validate_covered_by(body, target["covered_by"])
        if err:
            raise write.WriteError(f"covered_by no longer valid: {err}; pending")
        return
    if target.get("paragraphs_scope") == "main_prose":
        if target.get("paragraphs"):
            if not set(target["paragraphs"]) <= set(_segments(body, main_only=True)):
                raise write.WriteError("distilled paragraphs changed; pending")
            return
        if target.get("main_prose_hash"):
            if prose.main_prose_digest(body) != target["main_prose_hash"]:
                raise write.WriteError("distilled main_prose changed; pending")
            return
        raise write.WriteError("target binding incomplete; pending")
    if target.get("paragraphs"):
        if not set(target["paragraphs"]) <= set(_segments(body)):
            raise write.WriteError("distilled paragraphs changed; pending")
    elif sha256_file(p) != target["hash"]:
        raise write.WriteError("target bytes changed; pending")


def _deleted(vault: Vault, job: dict, idx) -> bool:
    """사용자가 삭제한 대상인가. 반려했거나 휴지통에서 도로 옮겨 다시 있는 노드는 아니다."""
    return bool(job.get("deleted")) and nodefile.live_locate(vault, job["target"]["id"], idx) is None


def _check_not_deleted(vault: Vault, job: dict, idx) -> None:
    if _deleted(vault, job, idx):
        raise write.WriteError("the user asked to forget this node and it was deleted; do not write it again")


def _retained_target(vault: Vault, target: dict, idx) -> Path:
    p = nodefile.live_locate(vault, target["id"], idx)
    if p is None or not p.is_file():
        raise write.WriteError("target missing; original request or review is required")
    if (tuple(p.relative_to(vault.root).parts[:2]) != tuple(Path(target["path"]).parts[:2])
            or placement.space_of(vault, p)[0] not in _TARGETS):
        raise write.WriteError("target crossed its top-level cluster; pending")
    body = contract.parse(p).body
    if not prose.norm_body(body):
        raise write.WriteError("target bytes changed; pending")
    _check_target_binding(p, body, target)
    return p


def _receipt(job: dict, reason: str | None = None) -> dict:
    out = {"key": job["key"], "status": "pending" if reason else "complete",
           "sources": job["sources"], "target": job["target"], "hub": job["hub"]}
    if job.get("kind") == "covered":
        out["kind"] = "covered"
    for field in ("provenance_event_id", "provenance_sources",
                  "provenance_region_heads", "provenance_accepted_regions"):
        if job.get(field):
            out[field] = job[field]
    if reason:
        out["reason"] = reason
    return out


def _sources_cited(vault: Vault, sources: list[dict], node, idx,
                   records: raw.Records | None = None, *, use_edge_key: bool = False, legacy: bool = False) -> bool:
    """`sources` 전부가 `node`에 인용돼 있는가 — 정확한 기록 좌표가 기본이며, 포크 중복 이행으로
    다른 기록의 같은 Claude `(UUID, user_sha256)` 줄로 합쳐진 경우에도 동일 턴으로 인정한다(#442).
    `derived-from`은 노드만 센다 — `legacy`는 `distillation_store.cited_sources`의 것이다."""
    if not use_edge_key:
        return distillation_store.sources_cited_in_node(vault, sources, node, idx, records, legacy=legacy)
    records = raw.Records(vault) if records is None else records
    kept = {write.edge_key(vault, ref, idx, records)
            for ref in (*(r for r in contract.stored_edges(node.meta.get("derived-from"))
                          if not placement.is_record_ref(r)),
                        *evidence.cited_rounds(vault, node.body, records))}
    missing = [s for s in sources if write.edge_key(vault, s["ref"], idx, records) not in kept]
    if not missing:
        return True
    keys = _node_claude_keys(vault, node, records)
    return all((k := _source_claude_key(s)) is not None and k in keys for s in missing)


def _approved_blob_matches(vault: Vault, job: dict, entry_rel: str, blob: bytes, idx) -> bool:
    return distillation_store.approved_blob_matches(vault, job, entry_rel, blob, idx)


def _approved_region_matches_target(vault: Vault, region: str, job: dict,
                                    recs: list[dict], idx) -> str | None:
    appr = approvals.approved_hash(vault, region, recs)
    rid = approvals.latest_acceptance_rid(vault, region, recs)
    if not appr or not rid:
        return None
    base_rid = (job.get("provenance_region_heads") or {}).get(region)
    if base_rid is not None and not approvals.is_strict_ancestor(recs, base_rid, rid):
        return None
    table = region_tree.tree_table_for_region(vault, region, appr)
    if not table:
        return None
    rel = job["target"].get("path")
    order = ([rel] if isinstance(rel, str) and rel in table else []) + [
        k for k in table if k != rel and k.endswith(".md")]
    for entry_rel in order:
        blob = region_tree.store_get(vault, table[entry_rel])
        if blob is not None and _approved_blob_matches(vault, job, entry_rel, blob, idx):
            return rid
    return None


def _approved_target_regions(vault: Vault, job: dict, idx=None) -> dict[str, str]:
    """장애 복구(`resume`) 시 예약 이후의 승인본 스냅샷에 내용·출처 결속이 모두 수용된 보호영역의 승인 rid 맵(#491)."""
    target = job.get("target")
    if not isinstance(target, dict) or not target.get("path"):
        return {}
    regs = set(approvals.containing_regions(vault, target["path"]))
    regs |= set((job.get("provenance_region_heads") or {}).keys())
    if not regs:
        return {}
    recs = approvals.records(vault)
    if not recs or approvals.ledger_is_damaged(vault, recs):
        return {}
    idx = graph.Index(vault) if idx is None else idx
    out: dict[str, str] = {}
    for r in sorted(regs):
        rid = _approved_region_matches_target(vault, r, job, recs, idx)
        if rid:
            out[r] = rid
    return out


def _ensure_provenance(vault: Vault, job: dict, idx=None) -> None:
    """증류·재확인(`covered`) 출처 이벤트를 Git 추적 원장에 멱등 기록한다."""
    eid = job.get("provenance_event_id")
    if not isinstance(eid, str) or not eid:
        return
    srcs = _expected_prov_sources(vault, job)
    heads = job.get("provenance_region_heads")
    if job.get("kind") == "covered":
        cb = job["target"]["covered_by"]
        if not provenance.has_active_event(vault, eid, job["target"]["id"], srcs,
                                           kind="covered", covered_by=cb, region_heads=heads):
            provenance.record_covered(vault, job["key"], job["target"]["id"], srcs, cb,
                                      event_id=eid, region_heads=heads)
        return
    acc = job.get("provenance_accepted_regions")
    if provenance.has_active_event(vault, eid, job["target"]["id"], srcs,
                                   region_heads=heads, accepted_regions=acc):
        return
    if not acc:
        detected = _approved_target_regions(vault, job, idx)
        if detected:
            job["provenance_accepted_regions"] = acc = detected
            _save(vault, job)
    provenance.record_distilled(vault, job["key"], job["target"]["id"], srcs,
                                event_id=eid, region_heads=heads, accepted_regions=acc)


def _canon_prov_ref(vault: Vault, ref: str, is_node: bool = False,
                    records: raw.Records | None = None) -> str:
    if is_node or "#" not in ref:
        return ref.strip()
    try:
        return raw.canonical_ref(vault, _unwrap(ref), records)
    except (write.WriteError, ValueError):
        return ref.strip()


def _expected_prov_sources(vault: Vault, job: dict, records: raw.Records | None = None) -> list[dict]:
    srcs = job.get("provenance_sources") or job["sources"]
    if job.get("provenance_sources"):
        raw_req = {(_canon_prov_ref(vault, s["ref"], records=records), s["hash"])
                   for s in job["sources"] if not s.get("id")}
        prov_pairs = {(_canon_prov_ref(vault, s["ref"], records=records), s["hash"])
                      for s in srcs if isinstance(s, dict)}
        if not raw_req <= prov_pairs or len(srcs) != len(job["sources"]):
            raise write.WriteError("provenance sources mismatch; pending")
    return srcs


def _provenance_args(vault: Vault, job: dict, records: raw.Records | None = None) -> tuple[str, str | None, list[dict], str | None, dict | None, dict | None]:
    kind = "covered" if job.get("kind") == "covered" else "distilled"
    covered_by = (job.get("target") or {}).get("covered_by") if kind == "covered" else None
    eid = job.get("provenance_event_id")
    return (kind, eid if isinstance(eid, str) and eid else None,
            _expected_prov_sources(vault, job, records=records), covered_by,
            job.get("provenance_region_heads"), job.get("provenance_accepted_regions"))


def _check_provenance_not_blocked(vault: Vault, job: dict, *, records: raw.Records | None = None,
                                  rows: list[dict] | None = None) -> None:
    kind, eid, srcs, covered_by, heads, acc = _provenance_args(vault, job, records=records)
    if not eid:
        return
    st = provenance.event_state(
        vault, eid, job["target"]["id"], srcs, kind=kind,
        covered_by=covered_by, region_heads=heads, accepted_regions=acc, rows=rows)
    if st == "revoked":
        raise write.WriteError("provenance event was revoked; use a new distill.key")
    if st == "conflict":
        raise write.WriteError(f"provenance event_id conflict: {eid}")


def _check_provenance(vault: Vault, job: dict, *, records: raw.Records | None = None,
                      rows: list[dict] | None = None) -> None:
    kind, eid, srcs, covered_by, heads, acc = _provenance_args(vault, job, records=records)
    target_id = job["target"]["id"]
    if eid:
        if not provenance.has_active_event(vault, eid, target_id, srcs, kind=kind,
                                           covered_by=covered_by, region_heads=heads,
                                           accepted_regions=acc, rows=rows):
            raise write.WriteError("provenance record missing or revoked; pending")
        return
    if kind == "covered":
        raise write.WriteError("covered provenance_event_id missing; pending")
    key = job.get("key")
    if not isinstance(key, str) or not key:
        return
    derived = provenance.event_id_for(kind, key, target_id)
    data = provenance.read_rows(vault) if rows is None else rows
    if any(r.get("event_id") == derived for r in data):
        if not provenance.has_active_event(vault, derived, target_id, srcs, kind=kind,
                                           covered_by=covered_by, region_heads=heads,
                                           accepted_regions=acc, rows=data):
            raise write.WriteError("provenance record missing or revoked; pending")


_uses_ledger_raw_proof = distillation_store.uses_ledger_raw_proof


def _verify_citations(vault: Vault, job: dict, node, idx, records: raw.Records | None = None) -> None:
    if job.get("kind") == "covered":
        return
    if _uses_ledger_raw_proof(job):
        node_srcs = [s for s in job["sources"] if s.get("id")]
        if node_srcs and not _sources_cited(vault, node_srcs, node, idx, records=records):
            raise write.WriteError("target provenance is incomplete; pending")
        return
    if not _sources_cited(vault, job["sources"], node, idx, records=records, legacy=job.get("version") == 1):
        raise write.WriteError("target provenance is incomplete; pending")


_PROFILE_ERR = ("Use only assigned profile turns (person_refs when present). Cite Person notes only "
                "within the active profile during synthesis or organization.")


def _verify(vault: Vault, job: dict, idx=None, *, require_provenance: bool = True,
            records: raw.Records | None = None, prov_rows: list[dict] | None = None) -> dict:
    retained = False
    try:
        idx = graph.Index(vault) if idx is None else idx
        nodefile.require_complete(idx)
        _check_not_deleted(vault, job, idx)
        _check_sources(vault, job, idx, records=records)
        p = _retained_target(vault, job["target"], idx)
        if distillation_store.has_domain_raw_violation(vault, p, job["sources"]):
            raise write.WriteError(distillation_store.DOMAIN_RAW_ERR)
        if distillation_store.profile_violation(vault, p, job["sources"], job["key"]):
            raise write.WriteError(_PROFILE_ERR)
        _verify_citations(vault, job, contract.parse(p), idx, records=records)
        retained = True
        _check_provenance_not_blocked(vault, job, records=records, rows=prov_rows)
        try:
            placed = write.node_placement(vault, p, idx, selected=job)
        except write.WriteError as exc:
            if job.get("kind") == "covered":
                raise write.WriteError(f"covered placement incomplete: {exc}") from exc
            raise
        if require_provenance:
            _check_provenance(vault, job, records=records, rows=prov_rows)
        receipt = _receipt(job)
        receipt["preservation"] = {"status": "complete"}
        receipt["placement"] = placed
        return receipt
    except (write.WriteError, OSError, ValueError, KeyError, TypeError) as e:
        receipt = _receipt(job, str(e))
        receipt["preservation"] = {"status": "complete" if retained else "pending"}
        receipt["placement"] = {"status": "pending", "reason": str(e)}
        return receipt


def _brief(receipt: dict) -> dict:
    """쓰기 응답에 싣는 영수증. 출처·대상·허브는 호출자가 방금 보낸 것의 되울림이라 빼고,
    끝난 단계는 상태만 남긴다. 끝나지 않은 단계는 남은 일을 알아야 하니 그대로 싣는다.
    온전한 영수증은 저널에 있고 `status`·`resume`이 그것을 읽는다."""
    out = {k: receipt[k] for k in ("key", "kind", "status", "reason") if k in receipt}
    for part in ("preservation", "placement"):
        if part in receipt:
            done = receipt[part].get("status") == "complete"
            out[part] = {"status": "complete"} if done else receipt[part]
    return out


def _structure_provenance(vault: Vault, receipt: dict, node, idx, records, prov_index: dict | None) -> str | None:
    target = receipt["target"]
    if not _uses_ledger_raw_proof(receipt):
        if not _sources_cited(vault, receipt["sources"], node, idx, records, use_edge_key=True):
            return "target no longer cites its source"
        return None
    kind = "covered" if receipt.get("kind") == "covered" else "distilled"
    covered_by = target.get("covered_by") if kind == "covered" else None
    if kind == "covered":
        if prose.validate_covered_by(node.body, covered_by or "")[1] is not None:
            return "covered_by no longer uniquely matches target main_prose"
    else:
        node_srcs = [s for s in receipt["sources"] if s.get("id")]
        if node_srcs and not _sources_cited(vault, node_srcs, node, idx, records, use_edge_key=True):
            return "target no longer cites its source"
    eid = receipt.get("provenance_event_id")
    if not isinstance(eid, str) or not eid:
        return "provenance record missing or revoked"
    srcs = _expected_prov_sources(vault, receipt, records)
    pidx = provenance.event_index(provenance.read_rows(vault)) if prov_index is None else prov_index
    if not provenance.matches_active_event(pidx, eid, target["id"], srcs, kind=kind, covered_by=covered_by):
        return "provenance record missing or revoked"
    return None


def structure(vault: Vault, receipt: dict, idx=None, records=None, *, prov_index: dict | None = None) -> str | None:
    """ACK 뒤의 구조 신호 — 대상이 남았는가, 같은 최상위 군집에 있는가, 출처를 아직
    다는가(노드는 `derived-from`, 구형은 근거 절 줄, Step 2 증류·`covered`는 원장 활성 이벤트).
    문단·허브·출처 해시는 ACK 때 확인했고 다시 보지 않는다.
    걸리면 그 이유를 돌려줄 뿐 검토를 다시 열지 않는다.
    영수증을 여럿 보는 읽기는 `idx`·`raw.Records`·`prov_index`를 한 번만 만들어 건넨다."""
    try:
        idx = graph.Index(vault) if idx is None else idx
        target = receipt["target"]
        p = nodefile.live_locate(vault, target["id"], idx)
        if p is None or not p.is_file():
            return "target missing"
        if p.relative_to(vault.root).parts[:2] != Path(target["path"]).parts[:2]:
            return "target left its top-level cluster"
        node = contract.parse(p)
        records = raw.Records(vault) if records is None else records
        return _structure_provenance(vault, receipt, node, idx, records, prov_index)
    except (write.WriteError, OSError, ValueError, KeyError, TypeError) as e:
        return str(e)


def verify_receipt_locked(vault: Vault, receipt: dict, idx=None) -> dict:
    """Recheck a synchronized receipt without requiring a local recovery journal."""
    if (not isinstance(receipt, dict)
            or not all(k in receipt for k in ("key", "sources", "target", "hub"))
            or not isinstance(receipt["sources"], list) or not receipt["sources"]
            or not isinstance(receipt["target"], dict) or not isinstance(receipt["hub"], dict)):
        raise write.WriteError("incomplete distillation receipt")
    return _verify(vault, receipt, idx=idx)


def verify_receipt(vault: Vault, receipt: dict) -> dict:
    """Read-only structural verification of a saved receipt on any vault replica."""
    with mutation_lock(vault):
        return verify_receipt_locked(vault, receipt)


def status_locked(vault: Vault, key: str) -> dict:
    """Caller holds the shared mutation lock; read and verify, never repair."""
    job = _load(vault, key)
    return _verify(vault, job) if job else {"key": key, "status": "pending", "reason": "unknown job"}


def status(vault: Vault, key: str) -> dict:
    """Recheck actual source/target/hub bytes, not a cached success flag."""
    with mutation_lock(vault):
        return status_locked(vault, key)



def claude_user_hashes(vault: Vault, sid: str, want_uuids: set[str]) -> dict[str, str]:
    """읽기 전용으로 Claude 대화의 원본 전사에서 각 턴 UUID의 유효 `user_sha256`을 계산한다(#442).
    전사가 없으면 빈 딕셔너리를 돌려준다. 큰 전사는 읽는 데 몇 초가 걸리므로 `mutation_lock` 밖에서 부른다."""
    try:
        p = conversation_state.state_path(vault, "claude", sid)
        s = conversation_state.load_state(vault, p, "claude", sid)
        source = conversation_capture.locate_transcript(vault, "claude", sid, s.get("capture_path") or s["transcript_path"])
        if not (source and Path(source).is_file()):
            return {}
        parsed = transcripts.read(source, "claude", sid, rules=conversation_capture.turn_rules(s))
    except (OSError, ValueError, KeyError):
        return {}
    shown = parsed.get("dialogue_v1") or {}
    last_user, out = "", {}
    for r in parsed["rounds"]:
        u = shown.get(r["id"], r)["user"]
        if u.strip():
            last_user = u
        uid = conversation_state.turn_key("claude", r["id"])
        if uid in want_uuids:
            effective = u if u.strip() else last_user
            if effective.strip():
                out[uid] = sha256_bytes(effective.encode("utf-8"))
    return out


def _fork_wanted_natives(vault: Vault, copies: dict[str, dict[str, list]]) -> dict[str, set[str]]:
    """`copies`(`_cited_turns`) 가운데 발화까지 같은 `(UUID, user_sha256)`인 `native → {user_sha256}`(#442)."""
    fork_wanted: dict[str, set[str]] = {}
    for sid, cited in copies.items():
        for uid, expected_sha in claude_user_hashes(vault, sid, set(cited)).items():
            for other_native, usha in cited[uid]:
                if usha == expected_sha:
                    fork_wanted.setdefault(other_native, set()).add(expected_sha)
    return fork_wanted


def _cited_turns(vault: Vault, raw_refs: list[str]) -> tuple[set[str], dict[str, dict[str, list]]]:
    """원본 턴 가운데 제 기록에 인용된 것과, 아직 아니지만 다른 기록이 같은 UUID로 인용한 Claude 턴
    (`대화 → {UUID: [(native, user_sha256), …]}`). 포크 재사용은 발화까지 같아야 하므로(#442) 뒤의 것은
    `_fork_wanted_natives`가 원본과 견준다."""
    native = [ref for ref in raw_refs if raw.is_native(ref)]
    cited = set()
    for record in {conversation_state.record_name(*ref.split(":", 3)[1:3]) for ref in native}:
        path = raw.locate_record(vault, record)
        text = raw.read_exact(path) if path else ""
        cited |= {raw.cited_native(text[a:b]) for a, b in raw.round_spans(text).values()}
    missing = [(parts[2], parts[3]) for ref in native if ref not in cited
               and ref.startswith("native:claude:") and len(parts := ref.split(":", 3)) == 4
               and raw.UUID_RE.fullmatch(parts[3])]
    elsewhere = raw.find_cited_claude_turns(vault, {uid for _, uid in missing})
    copies: dict[str, dict[str, list]] = {}
    for sid, uid in missing:
        if uid in elsewhere:
            copies.setdefault(sid, {})[uid] = elsewhere[uid]
    return {ref for ref in native if ref in cited}, copies


def _stored_refs(vault: Vault, raw_refs: list[str], idx) -> set[str]:
    stored = {_source(vault, ref, idx)["ref"] for ref in raw_refs if not raw.is_native(ref)}
    if any("#" not in ref for ref in stored):
        raise write.WriteError("proof discovery accepts exact raw round references only")
    return stored


def _read_prov_rows_safe(vault: Vault) -> list[dict] | None:
    try:
        return provenance.read_rows(vault)
    except (OSError, ValueError):
        return None


def _job_matches_wanted(vault: Vault, job: dict, wanted: set[str], fork_wanted: dict[str, set[str]],
                        records: raw.Records | None = None) -> bool:
    for source in job["sources"]:
        if raw.canonical_ref(vault, source["ref"], records) in wanted:
            return True
        nat = source.get("native")
        if nat and (nat in wanted or source.get("native_user") in fork_wanted.get(nat, ())):
            return True
    return False


def discover(vault: Vault, raw_refs: list[str], limit: int = 8, scan_limit: int = 256, since=None) -> dict:
    """Find reusable local proofs for this bounded raw snapshot, never another root.
    `since()`, when given, returns the earliest of these turns' times (epoch seconds) or None."""
    if (not isinstance(raw_refs, list) or not raw_refs or len(raw_refs) > 64
            or not 1 <= limit <= 32 or not 1 <= scan_limit <= 1024):
        raise write.WriteError("bounded raw references and discovery limits required")
    with mutation_lock(vault):
        wanted, copies = _cited_turns(vault, raw_refs)
    # These two read the transcript, which takes seconds when it is large. Citations are append-only,
    # so what the first lock found still holds under the second.
    fork_wanted = _fork_wanted_natives(vault, copies)
    at = since() if since and (wanted or fork_wanted or not all(map(raw.is_native, raw_refs))) else None
    with mutation_lock(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        wanted |= _stored_refs(vault, raw_refs, idx)
        if not wanted and not fork_wanted:
            return {"proofs": [], "errors": [], "scanned": 0, "truncated": False}
        # Preserve local_lock_path's vault-specific fallback suffix; in a shared
        # git directory, canonical _job_path(key) below still excludes other ROOTs.
        probe = _job_path(vault, "inventory")
        pattern = probe.name.replace(hashlib.sha256((str(vault.root) + "\0inventory").encode()).hexdigest(), "*")
        paths = sorted(probe.parent.glob(pattern),
                       key=lambda path: (-path.stat().st_mtime_ns, path.name))
        # A receipt cannot predate the turn it cites, so older receipts hold no proof for these
        # turns: a long receipt history alone no longer reads "incomplete" (#227). A day absorbs
        # clock skew between the transcript and the file system. With no known time the newest
        # scan_limit receipts are all it reads, and it says so.
        if at is not None:
            paths = [path for path in paths if path.stat().st_mtime >= at - 86400]
        records, prov_rows = raw.Records(vault), _read_prov_rows_safe(vault)
        proofs, errors, scanned = [], [], 0
        for path in paths[:scan_limit]:
            scanned += 1
            try:
                if path.stat().st_size > 256 * 1024:
                    raise ValueError("journal exceeds the 256 KiB discovery bound")
                job = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(job, dict) or not isinstance(job.get("key"), str):
                    raise ValueError("journal has no stable key")
                if _job_path(vault, job["key"]) != path:
                    continue
                if job.get("version") not in (1, 2):
                    raise ValueError("unsupported journal version")
                if not _job_matches_wanted(vault, job, wanted, fork_wanted, records):
                    continue
                target = resolve_in_root(vault, job["target"]["path"])
                if target is None or placement.space_of(vault, target)[0] not in ("scope", "person"):
                    continue
                proof = _verify(vault, job, idx, records=records, prov_rows=prov_rows)
                if (proof["status"] == "complete"
                        or proof.get("reason") == "selected hub does not link to target; pending"):
                    proofs.append(proof)
                else:
                    errors.append({"key": job["key"], "reason": proof.get("reason", "unverified proof")})
            except (write.WriteError, ValueError, OSError, KeyError, TypeError) as exc:
                errors.append({"journal": path.name, "reason": str(exc)})
        return {"proofs": proofs[:limit], "errors": errors,
                "scanned": scanned, "truncated": len(paths) > scan_limit or len(proofs) > limit}


def _wire_hub(vault: Vault, job: dict) -> dict:
    """Resume current navigation without rewriting the historical receipt."""
    idx = graph.Index(vault)
    nodefile.require_complete(idx)
    proof = _verify(vault, job, idx, require_provenance=False)
    if proof.get("preservation", {}).get("status") != "complete":
        raise write.WriteError(proof.get("reason", "retained knowledge is not verified"))
    _check_provenance_not_blocked(vault, job)
    if job.get("kind") == "covered":
        if proof.get("placement", {}).get("status") != "complete":
            raise write.WriteError(proof.get("reason", "covered placement incomplete"))
    else:
        p = _retained_target(vault, job["target"], idx)
        write.node_placement(vault, p, idx, repair=True, selected=job)
    _ensure_provenance(vault, job, idx)
    return _verify(vault, job)


def resume(vault: Vault, key: str, *, name: str | None = None) -> dict:
    """Resume hub wiring without reconstructing or changing the retained body."""
    with nodefile.mutation(vault):
        job = _load(vault, key)
        if job is None:
            return {"ok": False, "distillation": {"key": key, "status": "pending",
                    "reason": "unknown job; original request is required"}}
        target = job["target"]
        if name is not None and name not in (target["id"], target["name"]):
            raise write.WriteError("resume name does not match the journaled target")
        try:
            receipt = _wire_hub(vault, job)
        except Exception as exc:      # 격리: 노드는 저장됐다 — 허브 배선의 실패는 영수증에 적고 다음 resume이 잇는다
            receipt = _receipt(job, str(exc))
        try:
            path = _retained_target(vault, target, graph.Index(vault))   # 영수증과 같은 보존 판정
        except (write.WriteError, OSError, ValueError):
            path = None
        saved = path is not None
        return {"ok": saved, "resumed": True, "node_preserved": saved,
                "name": target["name"], "id": target["id"], "path": posix_rel(path, vault.root) if saved else target["path"],
                "new_hash": sha256_file(path) if saved else None, "distillation": receipt}


def _completed_before(vault: Vault, job: dict, idx) -> dict:
    """보존이 이미 끝난 작업을 다시 청했다 — 허브 연결만 다시 해 보고 지금 판을 알린다."""
    try:
        receipt = _wire_hub(vault, job)
    except (write.WriteError, OSError, ValueError) as exc:
        receipt = _verify(vault, job)
        receipt["reason"] = str(exc)
    current = _retained_target(vault, job["target"], idx)
    # 증류한 문단이 남은 채 다른 문단이 고쳐졌을 수 있다 — 지금 판의 해시를 준다
    return {"ok": True, "resumed": True, "node_preserved": True,
            "name": current.stem, "id": job["target"]["id"],
            "path": posix_rel(current, vault.root), "new_hash": sha256_file(current),
            "distillation": receipt}


_MULTI_BLANK_RE = re.compile(r"(?:\n[ \t]*){2,}\n")


def _canon_main_prose(body: str) -> str:
    """빈 줄 중복만 달리한 헛변경을 걸러내기 위해 연속 빈 줄 2개 이상을 하나로 접은 `main_prose`."""
    return _MULTI_BLANK_RE.sub("\n\n", prose.main_prose(body))


def _only_obs_remains(old_body: str, new_body: str) -> bool:
    """끝에 `# 관측` 절이 있던 노드에서 앞쪽 주장을 전부 지워 `# 관측`만 첫 줄에 남은 경우."""
    old_span = prose.evidence_span(old_body)
    if old_span is None or prose.evidence_span(new_body) is not None:
        return False
    old_head = old_body[old_span[0]:].splitlines()[0].strip()
    new_lines = prose.norm_body(new_body).splitlines()
    if not new_lines or new_lines[0].strip() != old_head:
        return False
    old_main = prose.main_prose(old_body).splitlines()
    return not old_main or old_main[0].strip() != old_head


def _update_body_change_errors(old_body: str, new_body: str, *, legacy_replay: bool = False) -> list[str]:
    if legacy_replay:
        if prose.norm_body(new_body) == prose.norm_body(old_body):
            return ["distillation requires a changed body"]
        return []
    if _only_obs_remains(old_body, new_body):
        return ["distillation has no retained body after validation"]
    if _canon_main_prose(new_body) == _canon_main_prose(old_body):
        return [("Distillation requires a changed main_prose. To reaffirm unchanged text, use distill={key, "
                 "sources, covered_by}.")]
    return []


def _update_target_collect(vault: Vault, request: dict, idx) -> tuple[str | None, str | None, bool, list[str]]:
    """고칠 대상의 `(지금 해시, 요청이 남기려는 본문, 대상 확정 여부, 위반 목록)`."""
    supplied_body = request.get("new_text") if request.get("old_text") is not None else request.get("body")
    target_path = nodefile.live_locate(vault, request["name"], idx)
    if target_path is None or not target_path.is_file():
        return None, supplied_body, False, ["distillation target does not exist"]
    if placement.space_of(vault, target_path)[0] not in _TARGETS:
        return None, supplied_body, False, ["distillation target must be a Scope/Domain/Person node"]
    old = contract.parse(target_path)
    selected_hash = sha256_file(target_path)
    errs: list[str] = []
    if supplied_body is not None and request.get("body") is not None:
        errs.extend(_update_body_change_errors(old.body, supplied_body))
    return selected_hash, supplied_body, True, errs


def _new_selection_collect(vault: Vault, operation: str, distill: dict, request: dict, idx) -> tuple:
    """새 작업의 `(출처, 허브, 쓰기 전 대상 해시, 대상 확정 여부, 위반 목록)` — 첫 오류에서 멈추지 않는다(#455)."""
    reads_notes = person_review.cites_notes(distill["key"])
    sources, errs = _sources_collect(vault, distill["sources"], idx, read=reads_notes)
    raw_hub = distill.get("hub")
    hub = None
    try:
        hub = (_default_hub(vault, operation, request, idx)
               if raw_hub is None or (isinstance(raw_hub, str) and not raw_hub.strip())
               else _hub(vault, raw_hub, idx))
    except write.WriteError as e:
        errs.extend(e.violations)
    cited = {write.edge_key(vault, s["ref"], idx) for s in sources if s.get("id")}
    added, removed = ({write.edge_key(vault, str(ref), idx) for ref in
                       contract.as_list((request.get(arg) or {}).get("derived-from", []))}
                      for arg in ("edges" if operation == "create" else "add_edges", "remove_edges"))
    if removed & cited:
        errs.append("required provenance was removed; no node written")
    if reads_notes and added - cited:
        errs.append("List every source of this note in distill.sources. A derived-from given separately is not checked")
    selected_hash, supplied_body, target_valid = None, request.get("body"), True
    if operation != "create":
        try:
            selected_hash, supplied_body, target_valid, target_errs = _update_target_collect(vault, request, idx)
            errs.extend(target_errs)
        except write.WriteError as e:
            target_valid = False
            errs.extend(e.violations)
            supplied_body = request.get("new_text") if request.get("old_text") is not None else request.get("body")
    is_anchor_edit = operation != "create" and request.get("old_text") is not None
    if not isinstance(supplied_body, str) or (not is_anchor_edit and not prose.main_prose(supplied_body)):
        errs.append("distillation requires retained body content")
    return sources, hub, selected_hash, target_valid, list(dict.fromkeys(errs))


def _new_selection(vault: Vault, operation: str, distill: dict, request: dict, idx) -> tuple:
    """새 작업의 `(출처, 허브, 쓰기 전 대상의 해시)`. 요청이 증류의 조건을 채우지 못하면 거부한다."""
    sources, hub, selected_hash, _target_valid, errs = _new_selection_collect(vault, operation, distill, request, idx)
    if errs:
        raise write.WriteError(errs[0], errs)
    return sources, hub, selected_hash


class _Distilling:
    """증류 한 건의 쓰기. 쓸 것을 저널(`job`)에 먼저 적고(`prepare`), 노드를 쓰고 허브에 잇는다(`write`).
    저널이 선 뒤의 실패는 영수증에 적는다(`failed`)."""

    def __init__(self, vault: Vault, operation: str, key: str, binding: str, job: dict | None, idx,
                 selection: tuple, sel_errs: list[str] | None = None, *, target_valid: bool = True):
        self.vault, self.operation, self.key, self.binding = vault, operation, key, binding
        self.job, self.idx = job, idx
        self.sources, self.hub, self.selected_hash = selection      # `(출처, 허브, 쓰기 전 대상의 해시)`
        self.sel_errs: list[str] = list(sel_errs or ())
        self.target_valid: bool = target_valid
        # Step 2 이전(`paragraphs_scope` 없음) 미완료 로컬 저널의 정확한 원본 바이트 재시도 재생 여부
        self.legacy_replay: bool = bool(job is not None and job["target"].get("paragraphs_scope") != "main_prose")

    def _admit_placement_errors(self, path, dir_valid: bool, stem_valid: bool) -> list[str]:
        vault, hub, sources = self.vault, self.hub, self.sources
        errs: list[str] = []
        if dir_valid:
            check_target = path if stem_valid else path.parent / "x.md"
            if placement.space_of(vault, check_target)[0] not in _TARGETS:
                errs.append("distillation target must be a Scope/Domain/Person node")
            elif distillation_store.has_domain_raw_violation(vault, check_target, sources):
                errs.append(distillation_store.DOMAIN_RAW_ERR)
            elif distillation_store.profile_violation(vault, check_target, sources, self.key):
                errs.append(_PROFILE_ERR)
            if hub is not None:
                wrong_parent = path.parent != resolve_in_root(vault, hub["path"]).parent
                same_hub = stem_valid and path.stem == hub["name"]
                if wrong_parent or same_hub:
                    errs.append("target must be a knowledge node under the selected hub")
        cited_self = dir_valid and stem_valid and any(s["path"] == posix_rel(path, vault.root) for s in sources)
        cited_hub = hub is not None and any(s["path"] == hub["path"] for s in sources)
        if cited_self or cited_hub:
            errs.append("distillation cannot cite its target or wiring hub as input")
        return errs

    def _admit_target_errors(
        self, path, n, *, strict: bool = True, dir_valid: bool = True, stem_valid: bool = True,
        body_valid: bool = True, raw_before: bytes | None = None,
    ) -> list[str]:
        errs: list[str] = []
        if raw_before is None and dir_valid and stem_valid and path.exists():
            raw_before = path.read_bytes()
        current_hash = sha256_bytes(raw_before) if raw_before is not None else None
        check_cas = strict or (self.operation == "update" and self.target_valid)
        if check_cas and current_hash != self.selected_hash:
            errs.append("target changed before write; pending")
        if self.operation == "update" and body_valid and raw_before is not None:
            old_body = contract.parse_bytes(path, raw_before).body
            errs.extend(_update_body_change_errors(old_body, n.body, legacy_replay=self.legacy_replay))
        errs.extend(self._admit_placement_errors(path, dir_valid, stem_valid))
        return errs

    def admit_errors(
        self, path, n, *, strict: bool = True, dir_valid: bool = True, stem_valid: bool = True,
        body_valid: bool = True, raw_before: bytes | None = None,
    ) -> list[str]:
        """쓰려는 것이 증류의 조건을 채우지 못하는 항목 전부를 돌려준다(#455)."""
        vault, sources = self.vault, self.sources
        errs = self._admit_target_errors(
            path, n, strict=strict, dir_valid=dir_valid, stem_valid=stem_valid,
            body_valid=body_valid, raw_before=raw_before,
        )
        has_body = prose.norm_body(n.body) if self.legacy_replay else prose.main_prose(n.body)
        if not has_body:
            errs.append("distillation has no retained body after validation")
        cites = _cites(vault, n, self.idx)
        if not {source["ref"] for source in sources if source.get("id")}.issubset(cites):
            errs.append("required provenance was removed; no node written")
        return errs

    def pre_check(
        self, path, data, *, dir_valid: bool = True, stem_valid: bool = True, body_valid: bool = True,
    ) -> list[str]:
        try:
            n = contract.parse_bytes(path, data)
        except ValueError:
            return []
        return self.admit_errors(path, n, strict=False, dir_valid=dir_valid, stem_valid=stem_valid, body_valid=body_valid)

    def admit(self, path, n, *, raw_before: bytes | None = None) -> None:
        """쓰려는 것이 증류의 조건을 채우는가 — 아니면 `WriteError`."""
        errs = self.admit_errors(path, n, strict=True, dir_valid=True, stem_valid=True, raw_before=raw_before)
        if errs:
            raise write.WriteError(errs[0], errs)

    def _save_new_job(self, planned: dict, n: contract.Node) -> None:
        candidate = {"version": 2, "key": self.key, "binding": self.binding,
                     "sources": self.sources, "hub": self.hub, "target": planned,
                     "identity": {"id": n.id, "created": n.meta["created"], "author": n.meta["author"]},
                     "stamp": n.meta["updated"], "summary_stripped": True,
                     "drafter_normalized": True,
                     "provenance_event_id": provenance.event_id_for("distilled", self.key, n.id),
                     "provenance_sources": provenance.canonical_sources(self.sources)}
        region_heads = approvals.binding_region_heads(self.vault, planned["path"], n.id)
        if region_heads:
            candidate["provenance_region_heads"] = region_heads
        _check_sources(self.vault, candidate, graph.Index(self.vault))
        try:
            _save(self.vault, candidate)  # identity and exact expected bytes BEFORE graph write
        except OSError:
            if _job_path(self.vault, self.key).is_file():
                self.job = _load(self.vault, self.key)
            raise
        self.job = candidate

    def prepare(self, path, data) -> None:
        """쓰기 직전에 불린다. 한 번 읽은 바이트로 검증·저널 해시를 고정하고, 저장 성공 뒤 `self.job`을 세운다."""
        vault, job = self.vault, self.job
        n = contract.parse_bytes(path, data)
        raw_before = path.read_bytes() if path.exists() else None
        self.admit(path, n, raw_before=raw_before)
        planned = {"name": path.stem, "id": n.id, "path": posix_rel(path, vault.root),
                   "before_hash": sha256_bytes(raw_before) if raw_before is not None else None,
                   "hash": sha256_bytes(data)}
        old_body = contract.parse_bytes(path, raw_before).body if raw_before is not None else ""
        if job is None or job["target"].get("paragraphs_scope") == "main_prose":
            planned["paragraphs_scope"] = "main_prose"
            added = _added_segments(old_body, n.body, main_only=True)
            if added:
                planned["paragraphs"] = added
            else:
                planned["main_prose_hash"] = prose.main_prose_digest(n.body)
        else:
            added = _added_segments(old_body, n.body)
            if job["target"].get("paragraphs") == _added_segments(old_body, n.body, headings=False):
                # 제목이 단위가 되기 전에 저장한 미완료 저널은 그때 예약한 결속으로 재생한다(#141 리뷰).
                added = job["target"]["paragraphs"]
            if added and "paragraphs" in job["target"]:
                planned["paragraphs"] = added
        if job:
            if job["target"] != planned:
                raise write.WriteError("prepared target changed; pending")
        else:
            self._save_new_job(planned, n)

    def write(self, request: dict, _seen: dict | None) -> tuple:
        """노드를 쓰고(이미 쓰였으면 건너뛰고) 허브에 잇는다 — `(쓰기의 결과, 영수증)`."""
        vault, job = self.vault, self.job
        if job:
            _check_sources(vault, job, self.idx)
            target = job["target"]
            path = resolve_in_root(vault, target["path"])
            current = sha256_file(path) if path and path.is_file() else None
            if current not in (target["before_hash"], target["hash"]):
                raise write.WriteError("target changed concurrently; pending")
            already_written = current == target["hash"]
        else:
            already_written = False
        if not already_written:
            result = self.write_node(request, _seen, job)
        else:
            result = {"ok": True, "name": target["name"], "id": target["id"],
                      "path": target["path"], "new_hash": target["hash"], "resumed": True}
        return result, _wire_hub(vault, self.job)

    def write_node(self, request: dict, _seen: dict | None, job: dict | None) -> dict:
        # 노드 출처는 엔진이 derived-from에 단다. 인용 라운드 출처는 Step 2부터 출처 원장
        # (`_ledger/provenance.jsonl`)에 기록하며, 본문 `# 관측` 절은 선택적 맥락 기록이다(헌법 제8조 5·6항).
        nodes = [s["ref"] for s in self.sources if s.get("id")]
        if nodes:
            edge_arg = "edges" if self.operation == "create" else "add_edges"
            edges = dict(request.get(edge_arg) or {})
            edges["derived-from"] = contract.as_list(edges.get("derived-from", [])) + nodes
            request[edge_arg] = edges
        # v1 reserved wiki-form raw edges. Replay those exact bytes;
        # never replace the journal's expected hash to permit a retry.
        legacy_raw = bool(job and job["version"] == 1)
        raw_summary = bool(job and not job.get("summary_stripped"))
        raw_drafter = bool(job and not job.get("drafter_normalized"))
        if self.operation == "create":
            if job and nfc(request["title"]) == nfc(job["target"]["name"]):
                # Reuse the reserved spelling, including jobs prepared before NFC writes.
                request["title"] = job["target"]["name"]
            if job:
                # Older journals reserved the literal author "agent" in the target hash.
                request["author"] = job["identity"].get("author", "agent")
            result = write.create_node_locked(self.vault,
                **request, _before_write=self.prepare, _legacy_raw=legacy_raw,
                _raw_summary=raw_summary, _raw_drafter=raw_drafter,
                _identity=job["identity"] if job else None,
                _extra_errs=self.sel_errs, _pre_check=self.pre_check,
                _allow_legacy_3col=self.legacy_replay)
        else:
            result = write.update_node_locked(self.vault,
                **request, _before_write=self.prepare, _legacy_raw=legacy_raw,
                _raw_summary=raw_summary,
                _stamp=job["stamp"] if job else None, _seen=_seen,
                _extra_errs=self.sel_errs, _pre_check=self.pre_check,
                _allow_legacy_3col=self.legacy_replay)
        if self.job is None:
            raise write.WriteError("no retained body was written")
        return result

    def failed(self, e: Exception) -> tuple:
        """저널이 선 뒤의 실패 — 저장됐는지를 파일로 다시 보고 `(결과, 영수증)`을 낸다."""
        job = self.job
        receipt = _verify(self.vault, job)
        if receipt["status"] != "complete":
            receipt["reason"] = str(e)
        p = resolve_in_root(self.vault, job["target"]["path"])
        saved = bool(p and p.is_file() and sha256_file(p) == job["target"]["hash"])
        result = {"ok": saved, "name": job["target"]["name"], "id": job["target"]["id"],
                  "path": job["target"]["path"], "node_preserved": saved,
                  "new_hash": job["target"]["hash"] if saved else None}
        return result, receipt


def _distill_review_summary(result: dict, job: dict | None) -> None:
    if not isinstance(result.get("review_summary"), dict):
        return
    keeps_summary = bool(job and (job["target"].get("paragraphs") or job["target"].get("main_prose_hash")))
    note = (
        "This summary appears in search results. If it no longer reflects the decision, update summary with "
        "new_hash as expect_hash and omit distill."
        if keeps_summary else
        "This summary appears in search results. This distillation is tied to the hash of the entire body. "
        "After ACK, update summary without passing distill."
    )
    result["review_summary"] = {**result["review_summary"], "note": note}


def _execute(vault: Vault, operation: str, distill: dict, request: dict, *,
             _seen: dict | None = None) -> dict:
    if (not isinstance(distill, dict)
            or not ({"key", "sources"} <= set(distill) <= {"key", "sources", "hub"})):
        raise write.WriteError("distill requires key and sources (hub is optional)")
    key = distill["key"]
    _job_path(vault, key)
    if request.get("settle") is not None:
        raise write.WriteError("distill and eviction settle are separate completion operations")
    # Bind the key to the caller request, not process-local observations, before filtering.
    binding = sha256_bytes(json.dumps(
        [operation, distill, request], ensure_ascii=False, sort_keys=True).encode())
    request = dict(request)
    filtered = set()
    for field in ("body", "summary", "new_text"):
        if isinstance(request.get(field), str):
            request[field], hits = secrets.filter_text(request[field])
            filtered.update(hits)
    with nodefile.mutation(vault):
        job = _load(vault, key)
        if job and job["binding"] != binding:
            raise write.WriteError("distill.key is already bound to a different request")
        if job:
            _check_provenance_not_blocked(vault, job)
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        if job:
            _check_not_deleted(vault, job, idx)
        if job and _verify(vault, job).get("preservation", {}).get("status") == "complete":
            result = _completed_before(vault, job, idx)
            result["distillation"] = _brief(result["distillation"])
            return result
        if job:
            selection, target_valid, sel_errs = (job["sources"], job["hub"], job["target"]["before_hash"]), True, []
        else:
            sources, hub, sel_hash, target_valid, sel_errs = _new_selection_collect(vault, operation, distill, request, idx)
            selection = (sources, hub, sel_hash)
        run = _Distilling(vault, operation, key, binding, job, idx, selection,
                          sel_errs=sel_errs, target_valid=target_valid)
        try:
            result, receipt = run.write(request, _seen)
        except Exception as e:      # 격리: 작업이 서 있으면 실패를 영수증에 적는다 — 저장됐는지는 아래에서 파일로 다시 본다
            if run.job is None:
                raise
            result, receipt = run.failed(e)
        result["distillation"] = _brief(receipt)
        _distill_review_summary(result, run.job)
        if filtered:
            result["filtered"] = sorted(filtered)
        return result


carry_date_fix = distillation_store.carry_date_fix


def _job_in_flight(vault: Vault, job: dict, idx) -> str | None:
    """이 증류 저널이 아직 진행 중(미완료·재개 대기)이면 사유를 돌려준다. 완료되었거나 이후
    일반 편집으로 내용이 진전된 과거 영수증, 대상을 잊기로 해 끝낸 저널이면 None이다."""
    target = job.get("target")
    if not isinstance(target, dict) or not target.get("path") or _deleted(vault, job, idx):
        return None
    records = idx.records()
    receipt = _verify(vault, job, idx, records=records)
    if receipt["status"] == "complete":
        return None
    try:
        _check_provenance_not_blocked(vault, job, records=records)
    except write.WriteError:
        return None
    if receipt.get("preservation", {}).get("status") == "complete":
        return receipt.get("reason") or "hub wiring pending"
    # 저널의 경로는 쓸 때의 자리다. 뒤에 옮긴 노드는 id로 찾는다.
    hit = idx.by_id.get(target.get("id"))
    p = hit[0] if hit else resolve_in_root(vault, target["path"])
    current = sha256_file(p) if p and p.is_file() else None
    before = target.get("before_hash")
    if before is None and current is None:
        return receipt.get("reason") or "target write pending"
    if before is not None and current == before and before != target.get("hash"):
        return receipt.get("reason") or "target write pending"
    return None


def _job_roles_for_nodes(job: dict, wanted: set[str]) -> list[tuple[str, str, str]]:
    hits = []
    for role in ("target", "hub"):
        rec = job.get(role)
        if isinstance(rec, dict) and rec.get("id") in wanted:
            hits.append((role, str(rec.get("name") or rec.get("id")), str(rec["id"])))
    for src in job.get("sources") or ():
        if isinstance(src, dict) and src.get("id") in wanted:
            hits.append(("source", str(src.get("name") or src.get("id")), str(src["id"])))
    return hits


def pending_for_nodes(vault: Vault, node_ids: set[str], idx) -> list[dict]:
    """`node_ids` 중 어느 하나라도 대상·출처·허브로 걸린 미완료(진행 중) 증류 작업 목록(#442)."""
    wanted = {nid for nid in node_ids if nid}
    if not wanted:
        return []
    found = []
    for _path, job in distillation_store.iter_jobs(vault):
        hits = _job_roles_for_nodes(job, wanted)
        if not hits:
            continue
        reason = _job_in_flight(vault, job, idx)
        if reason is not None:
            for role, name, nid in hits:
                found.append({"key": job["key"], "role": role, "node": name, "node_id": nid, "reason": reason})
    return found


def pending_for_node(vault: Vault, node_id: str, idx) -> list[dict]:
    """`node_id`가 대상 또는 출처로 걸려 있는 미완료(진행 중) 증류 작업 목록(#442)."""
    return pending_for_nodes(vault, {node_id} if node_id else set(), idx)


def _validate_covered_request(vault: Vault, distill: dict, name, other_kwargs: dict) -> str:
    if not isinstance(name, str) or not name.strip():
        raise write.WriteError("covered requires target node name")
    if any(v is not None for k, v in other_kwargs.items() if k != "_seen"):
        raise write.WriteError("covered accepts only name and distill={key, sources, covered_by}; no mutations")
    if not isinstance(distill, dict) or set(distill) != {"key", "sources", "covered_by"}:
        raise write.WriteError("covered distill requires exact keys: key, sources, covered_by")
    key = distill["key"]
    _job_path(vault, key)
    return key


def _build_covered_job(vault: Vault, key: str, binding: str, distill: dict, name: str, idx) -> tuple[dict, Path]:
    sources = _sources(vault, distill["sources"], idx)
    if any(s.get("id") for s in sources):
        raise write.WriteError("covered accepts exact raw round sources only")
    p = nodefile.live_locate(vault, name, idx)
    if p is None or not p.is_file():
        raise write.WriteError("distillation target does not exist")
    if placement.space_of(vault, p)[0] not in _TARGETS:
        raise write.WriteError("distillation target must be a Scope/Domain/Person node")
    if distillation_store.has_domain_raw_violation(vault, p, sources):
        raise write.WriteError(distillation_store.DOMAIN_RAW_ERR)
    if distillation_store.profile_violation(vault, p, sources, key):
        raise write.WriteError(_PROFILE_ERR)
    if placement.is_hub(p):
        raise write.WriteError("covered target cannot be a hub")
    node = contract.parse(p)
    norm_cb, cb_err = prose.validate_covered_by(node.body, distill["covered_by"])
    if cb_err:
        raise write.WriteError(cb_err)
    hp = placement.hub_file(p.parent)
    if hp is None:
        raise write.WriteError(f"No existing hub in the target node's cluster: `{p.stem}`")
    hub = _hub_record(vault, hp, idx)
    write.node_placement(vault, p, idx, repair=False)
    h, rel = sha256_file(p), posix_rel(p, vault.root)
    target = {"name": p.stem, "id": node.id, "path": rel, "before_hash": h, "hash": h,
              "covered_by": norm_cb}
    job = {"version": 2, "kind": "covered", "key": key, "binding": binding,
           "sources": sources, "hub": hub, "target": target,
           "provenance_event_id": provenance.event_id_for("covered", key, node.id),
           "provenance_sources": provenance.canonical_sources(sources)}
    region_heads = approvals.binding_region_heads(vault, rel, node.id)
    if region_heads:
        job["provenance_region_heads"] = region_heads
    return job, p


def record_covered(vault: Vault, distill: dict, name: str, **other_kwargs) -> dict:
    """기존 노드 본문이 원료 라운드의 결정을 이미 품고 있음을 0바이트 수정으로 원장 기록한다(#491)."""
    key = _validate_covered_request(vault, distill, name, other_kwargs)
    binding = sha256_bytes(json.dumps(
        ["covered", distill, {"name": name}], ensure_ascii=False, sort_keys=True).encode())
    with nodefile.mutation(vault):
        job = _load(vault, key)
        if job and job.get("binding") != binding:
            raise write.WriteError("distill.key is already bound to a different request")
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        resumed = job is not None
        if job is None:
            job, p = _build_covered_job(vault, key, binding, distill, name, idx)
            _check_provenance_not_blocked(vault, job)
            _save(vault, job)
        else:
            p = _retained_target(vault, job["target"], idx)
        try:
            receipt = _wire_hub(vault, job)
        except (write.WriteError, OSError, ValueError) as exc:
            receipt = _verify(vault, job)
            if receipt["status"] != "complete":
                receipt["reason"] = str(exc)
        complete = receipt["status"] == "complete"
        out = {"ok": complete, "covered": complete,
               "name": p.stem, "id": job["target"]["id"], "path": posix_rel(p, vault.root),
               "new_hash": sha256_file(p), "distillation": _brief(receipt)}
        if resumed:
            out["resumed"] = True
        return out


def create_node(vault: Vault, distill: dict, *, author: str | None = None, **kwargs) -> dict:
    # Omit the default from the request hash so prior calls can resume unchanged.
    if author is not None:
        kwargs["author"] = author
    return _execute(vault, "create", distill, kwargs)


def update_node(vault: Vault, distill: dict, *, _seen: dict | None = None, **kwargs) -> dict:
    if isinstance(distill, dict) and set(distill) == {"resume"}:
        if not isinstance(kwargs.get("name"), str) or any(
                value is not None for key, value in kwargs.items() if key != "name"):
            raise write.WriteError("resume accepts only name and distill={resume:key}; no mutations")
        return resume(vault, distill["resume"], name=kwargs["name"])
    if isinstance(distill, dict) and "covered_by" in distill:
        name = kwargs.pop("name", None)
        return record_covered(vault, distill, name, **kwargs)
    return _execute(vault, "update", distill, kwargs, _seen=_seen)
