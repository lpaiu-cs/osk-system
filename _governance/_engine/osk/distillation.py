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
from pathlib import Path

from . import (approvals, contract, conversation_capture, conversation_state, distillation_store, evidence,
               graph, nodefile, prose, provenance, raw, region_tree, secrets, transcripts, write, placement)
from .core import local_lock_path, mutation_lock, posix_rel, resolve_in_root, sha256_bytes, sha256_file
from .vault import Vault

# 증류가 쓰는 자리 — Person은 소속 scope 없는 세션이 Person에 둘 것만 남길 때다(시행령 §3 9항 3호).
_TARGETS = ("scope", "domain", "person")
_job_path = distillation_store.job_path
_load = distillation_store.load
_save = distillation_store.save


def _unwrap(ref: str) -> str:
    if not isinstance(ref, str) or not ref.strip():
        raise write.WriteError("distill source must be a nonempty reference")
    ref = ref.strip()
    return ref[2:-2].strip() if ref.startswith("[[") and ref.endswith("]]") else ref


def _source(vault: Vault, ref: str, idx, records: raw.Records | None = None) -> dict:
    value = _unwrap(ref)
    if raw.is_native(value):
        raise write.WriteError(
            "native:... 원시 턴은 먼저 cite_round로 인용한 뒤 반환된 round_ref를 넣어라")
    if "#" in value:
        path, number = raw.parse_ref(value)
        if number is None:
            raise write.WriteError(
                "raw source requires an exact numeric round anchor (예: _cited/<기록>.md#1 또는 3cb03a1b#1)")
        # cite_round의 짧은 coordinate(예: 3cb03a1b#1)도 유일하면 자동 해소한다(#455).
        p = (records or raw.Records(vault)).file(path) if "/" not in path else raw.raw_file(vault, path)
        text = raw.read_exact(p)
        raw.next_index(text)  # duplicate/damaged rounds are not resolvable evidence
        span = raw.round_spans(text).get(number)
        if span is None:
            raise write.WriteError(
                "source round does not exist — cite_round의 round_ref 또는 read_cited 목차로 번호를 확인하라")
        # Trailing round separators are not evidence; later append must not
        # invalidate the unchanged round. Hash the full stored round, untruncated.
        source = {"ref": raw.canonical_ref(vault, f"{posix_rel(p, vault.root)}#{number}"),
                  "path": posix_rel(p, vault.root), "hash": raw.round_hash(text[span[0]:span[1]])}
        native = raw.cited_native(text[span[0]:span[1]])
        if native:
            source["native"] = native  # The cited original turn binds review receipts,
            words = raw.cited_header(text[span[0]:span[1]]).get("user_sha256")
            if words:
                source["native_user"] = words  # with the words it cited.
        return source
    p = nodefile.live_locate(vault, value, idx)
    if p is None or not p.is_file() or placement.space_of(vault, p)[0] not in ("scope", "domain"):
        raise write.WriteError(
            "source must resolve to a Scope/Domain node or exact raw round — "
            "기존 노드 제목·id를 확인하거나 대화 턴이면 cite_round로 먼저 인용하라")
    node = contract.parse(p)
    if not prose.norm_body(node.body):
        raise write.WriteError("source node has no retained body")
    return {"ref": node.id, "path": posix_rel(p, vault.root), "hash": sha256_file(p),
            "id": node.id, "name": p.stem}


def _sources_collect(vault: Vault, items, idx) -> tuple[list[dict], list[str]]:
    """`distill.sources` 전 항목을 한 번에 검사해 유효 출처와 위반 목록을 함께 돌려준다(#455)."""
    if not isinstance(items, list) or not items or len(items) > 64:
        return [], ["distill.sources requires 1..64 references"]
    records = raw.Records(vault)
    found: dict[str, dict] = {}
    errs: list[str] = []
    for i, item in enumerate(items):
        if isinstance(item, dict):
            if set(item) != {"ref", "hash"} or not isinstance(item["hash"], str):
                errs.append(f"sources[{i}]: source snapshot requires exactly ref and hash "
                            "(인용 라운드는 해시 없이 round_ref 문자열만 넣어도 된다)")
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
                "distill.hub를 생략하려면 대상 군집(space)에 기존 허브가 있어야 한다 — "
                "space를 지정하거나 distill.hub에 기존 허브 이름을 넣어라")
        return _hub_record(vault, hp, idx)
    target_path = nodefile.live_locate(vault, request["name"], idx)
    if target_path is None or not target_path.is_file():
        raise write.WriteError("distillation target does not exist")
    hp = placement.hub_file(target_path.parent)
    if hp is None:
        raise write.WriteError(
            f"대상 노드 `{target_path.stem}`의 군집에 기존 허브가 없다 — distill.hub에 기존 허브 이름을 넣어라")
    return _hub_record(vault, hp, idx)


def _check_sources(vault: Vault, job: dict, idx) -> None:
    for old in job["sources"]:
        current = _source(vault, old["ref"], idx)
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


def _cites(vault: Vault, node, idx, *, legacy: bool = True) -> set[str]:
    """노드가 다는 출처 — `derived-from`의 노드와 근거 절 줄이 가리키는 인용 라운드(헌법 제8조
    5·6항). `legacy`면 이행 전 `derived-from`에 남은 인용 라운드도 센다 — 그때 적힌 영수증이
    그대로 확인된다. 새 증류는 줄만 받는다."""
    out = evidence.cited_rounds(vault, node.body)
    for ref in contract.stored_edges(node.meta.get("derived-from")):
        try:
            source = _source(vault, ref, idx)
        except (write.WriteError, OSError, ValueError, TypeError):
            # An unrelated pre-existing citation need not be a valid new
            # distillation input. Only the requested evidence is certified.
            continue
        if legacy or source.get("id"):
            out.add(source["ref"])
    return out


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


def _source_claude_key(source: dict) -> tuple[str, str, str] | None:
    native = source.get("native") or ""
    usha = source.get("native_user")
    if not (native.startswith("native:claude:") and isinstance(usha, str) and usha):
        return None
    parts = native.split(":", 3)
    return ("claude", parts[3], usha) if len(parts) == 4 and raw.UUID_RE.fullmatch(parts[3]) else None


def _node_claude_keys(vault: Vault, node, records: raw.Records) -> set[tuple[str, str, str]]:
    """노드 관측 절이 인용한 Claude UUID 턴 `(harness, turn_uuid, user_sha256)` 집합(#442)."""
    keys = set()
    for ref in evidence.cited_rounds(vault, node.body, records):
        path_s, idx_num = raw.parse_ref(ref)
        if idx_num is None:
            continue
        try:
            key = records.claude_turn_key(records.raw_file(path_s), idx_num)
        except (write.WriteError, OSError, ValueError):
            continue
        if key:
            keys.add(key)
    return keys


def _sources_cited(vault: Vault, sources: list[dict], node, idx,
                   records: raw.Records | None = None, *, use_edge_key: bool = False) -> bool:
    """`sources` 전부가 `node`에 인용돼 있는가 — 정확한 기록 좌표가 기본이며, 포크 중복 이행으로
    다른 기록의 같은 Claude `(UUID, user_sha256)` 줄로 합쳐진 경우에도 동일 턴으로 인정한다(#442)."""
    records = raw.Records(vault) if records is None else records
    if use_edge_key:
        kept = {write.edge_key(vault, ref, idx, records)
                for ref in (*contract.stored_edges(node.meta.get("derived-from")),
                            *evidence.cited_rounds(vault, node.body, records))}
        missing = [s for s in sources if write.edge_key(vault, s["ref"], idx, records) not in kept]
    else:
        kept = _cites(vault, node, idx)
        missing = [s for s in sources if raw.canonical_ref(vault, s["ref"]) not in kept]
    if not missing:
        return True
    keys = _node_claude_keys(vault, node, records)
    return all((k := _source_claude_key(s)) is not None and k in keys for s in missing)


def _approved_blob_matches(vault: Vault, job: dict, entry_rel: str, blob: bytes, idx) -> bool:
    if not distillation_store.target_matches_bytes(job["target"], Path(entry_rel), blob):
        return False
    try:
        approved_node = contract.parse_bytes(Path(entry_rel), blob)
    except ValueError:
        return False
    srcs = [s for s in job["sources"] if s.get("id")] if _uses_ledger_raw_proof(job) else job["sources"]
    return not srcs or _sources_cited(vault, srcs, approved_node, idx)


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


def _canon_prov_ref(vault: Vault, ref: str, is_node: bool = False) -> str:
    if is_node or "#" not in ref:
        return ref.strip()
    try:
        return raw.canonical_ref(vault, _unwrap(ref))
    except (write.WriteError, ValueError):
        return ref.strip()


def _expected_prov_sources(vault: Vault, job: dict) -> list[dict]:
    srcs = job.get("provenance_sources") or job["sources"]
    if job.get("provenance_sources"):
        raw_req = {(_canon_prov_ref(vault, s["ref"]), s["hash"]) for s in job["sources"] if not s.get("id")}
        prov_pairs = {(_canon_prov_ref(vault, s["ref"]), s["hash"]) for s in srcs if isinstance(s, dict)}
        if not raw_req <= prov_pairs or len(srcs) != len(job["sources"]):
            raise write.WriteError("provenance sources mismatch; pending")
    return srcs


def _provenance_args(vault: Vault, job: dict) -> tuple[str, str | None, list[dict], str | None, dict | None, dict | None]:
    kind = "covered" if job.get("kind") == "covered" else "distilled"
    covered_by = (job.get("target") or {}).get("covered_by") if kind == "covered" else None
    eid = job.get("provenance_event_id")
    return (kind, eid if isinstance(eid, str) and eid else None,
            _expected_prov_sources(vault, job), covered_by,
            job.get("provenance_region_heads"), job.get("provenance_accepted_regions"))


def _check_provenance_not_blocked(vault: Vault, job: dict) -> None:
    kind, eid, srcs, covered_by, heads, acc = _provenance_args(vault, job)
    if not eid:
        return
    st = provenance.event_state(
        vault, eid, job["target"]["id"], srcs, kind=kind,
        covered_by=covered_by, region_heads=heads, accepted_regions=acc)
    if st == "revoked":
        raise write.WriteError("provenance event was revoked; use a new distill.key")
    if st == "conflict":
        raise write.WriteError(f"provenance event_id conflict: {eid}")


def _check_provenance(vault: Vault, job: dict) -> None:
    kind, eid, srcs, covered_by, heads, acc = _provenance_args(vault, job)
    target_id = job["target"]["id"]
    if eid:
        if not provenance.has_active_event(vault, eid, target_id, srcs, kind=kind,
                                           covered_by=covered_by, region_heads=heads, accepted_regions=acc):
            raise write.WriteError("provenance record missing or revoked; pending")
        return
    if kind == "covered":
        raise write.WriteError("covered provenance_event_id missing; pending")
    key = job.get("key")
    if not isinstance(key, str) or not key:
        return
    derived = provenance.event_id_for(kind, key, target_id)
    rows = provenance.read_rows(vault)
    if any(r.get("event_id") == derived for r in rows):
        if not provenance.has_active_event(vault, derived, target_id, srcs, kind=kind,
                                           covered_by=covered_by, region_heads=heads,
                                           accepted_regions=acc, rows=rows):
            raise write.WriteError("provenance record missing or revoked; pending")


def _uses_ledger_raw_proof(record: dict) -> bool:
    """원료 라운드 출처 증명을 원장 이벤트로 수행하는 Step 2 영수증인가."""
    if record.get("kind") == "covered":
        return True
    target = record.get("target") or {}
    return target.get("paragraphs_scope") == "main_prose" and bool(record.get("provenance_event_id"))


def _verify_citations(vault: Vault, job: dict, node, idx) -> None:
    if job.get("kind") == "covered":
        return
    if _uses_ledger_raw_proof(job):
        node_srcs = [s for s in job["sources"] if s.get("id")]
        if node_srcs and not _sources_cited(vault, node_srcs, node, idx):
            raise write.WriteError("target provenance is incomplete; pending")
        return
    if not _sources_cited(vault, job["sources"], node, idx):
        raise write.WriteError("target provenance is incomplete; pending")


def _verify(vault: Vault, job: dict, idx=None, *, require_provenance: bool = True) -> dict:
    retained = False
    try:
        idx = graph.Index(vault) if idx is None else idx
        nodefile.require_complete(idx)
        _check_sources(vault, job, idx)
        p = _retained_target(vault, job["target"], idx)
        _verify_citations(vault, job, contract.parse(p), idx)
        retained = True
        try:
            placed = write.node_placement(vault, p, idx, selected=job)
        except write.WriteError as exc:
            if job.get("kind") == "covered":
                raise write.WriteError(f"covered placement incomplete: {exc}") from exc
            raise
        if require_provenance:
            _check_provenance(vault, job)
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
    srcs = _expected_prov_sources(vault, receipt)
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



def _claude_user_hashes(vault: Vault, sid: str, want_uuids: set[str]) -> dict[str, str]:
    """읽기 전용으로 Claude 대화의 원본 전사에서 각 턴 UUID의 유효 `user_sha256`을 계산한다(#442).
    `mutation_lock` 안에서 불리므로 `state_lock`은 잡지 않으며, 전사가 없으면 빈 딕셔너리를 돌려준다."""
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


def _fork_wanted_natives(vault: Vault, missing: list[tuple[str, str]]) -> dict[str, set[str]]:
    """미인용 Claude UUID 턴 중 다른 기록에 같은 `(UUID, user_sha256)`으로 인용된 `native → {user_sha256}`(#442)."""
    cand = raw.find_cited_claude_turns(vault, {uid for _, uid in missing})
    if not cand:
        return {}
    by_conv: dict[str, set[str]] = {}
    for sid, uid in missing:
        if uid in cand:
            by_conv.setdefault(sid, set()).add(uid)
    fork_wanted: dict[str, set[str]] = {}
    for sid, uids in by_conv.items():
        actual = _claude_user_hashes(vault, sid, uids)
        for uid, expected_sha in actual.items():
            for other_native, usha in cand.get(uid, ()):
                if usha == expected_sha:
                    fork_wanted.setdefault(other_native, set()).add(expected_sha)
    return fork_wanted


def _discover_wanted(vault: Vault, raw_refs: list[str], idx) -> tuple[set[str], dict[str, set[str]]]:
    """`discover`가 대조할 인용 완료 출처 집합 — Claude 포크 재사용은 `user_sha256`까지 일치할 때만 묶는다(#442)."""
    native = [ref for ref in raw_refs if raw.is_native(ref)]
    cited = set()
    for record in {conversation_state.record_name(*ref.split(":", 3)[1:3]) for ref in native}:
        path = raw.locate_record(vault, record)
        text = raw.read_exact(path) if path else ""
        cited |= {raw.cited_native(text[a:b]) for a, b in raw.round_spans(text).values()}
    wanted = {ref for ref in native if ref in cited}
    missing = [(parts[2], parts[3]) for ref in native if ref not in cited
               and ref.startswith("native:claude:") and len(parts := ref.split(":", 3)) == 4
               and raw.UUID_RE.fullmatch(parts[3])]
    fork_wanted = _fork_wanted_natives(vault, missing) if missing else {}
    wanted |= {_source(vault, ref, idx)["ref"] for ref in raw_refs if not raw.is_native(ref)}
    if any("#" not in ref for ref in wanted if not raw.is_native(ref)):
        raise write.WriteError("proof discovery accepts exact raw round references only")
    return wanted, fork_wanted


def _job_matches_wanted(vault: Vault, job: dict, wanted: set[str], fork_wanted: dict[str, set[str]]) -> bool:
    for source in job["sources"]:
        if raw.canonical_ref(vault, source["ref"]) in wanted:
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
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        wanted, fork_wanted = _discover_wanted(vault, raw_refs, idx)
        if not wanted and not fork_wanted:
            return {"proofs": [], "errors": [], "scanned": 0, "truncated": False}
        # Preserve local_lock_path's vault-specific fallback suffix; in a shared
        # git directory, canonical _job_path(key) below still excludes other ROOTs.
        probe = _job_path(vault, "inventory")
        digest = hashlib.sha256((str(vault.root) + "\0inventory").encode()).hexdigest()
        pattern = probe.name.replace(digest, "*")
        paths = sorted(probe.parent.glob(pattern),
                       key=lambda path: (-path.stat().st_mtime_ns, path.name))
        # A receipt cannot predate the turn it cites, so older receipts hold no proof for these
        # turns: a long receipt history alone no longer reads "incomplete" (#227). A day absorbs
        # clock skew between the transcript and the file system. With no known time the newest
        # scan_limit receipts are all it reads, and it says so.
        at = since() if since else None
        if at is not None:
            paths = [path for path in paths if path.stat().st_mtime >= at - 86400]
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
                if not _job_matches_wanted(vault, job, wanted, fork_wanted):
                    continue
                target = resolve_in_root(vault, job["target"]["path"])
                if target is None or placement.space_of(vault, target)[0] not in ("scope", "person"):
                    continue
                proof = _verify(vault, job)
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
    with mutation_lock(vault):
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
        if prose.norm_body(supplied_body) == prose.norm_body(old.body):
            errs.append("distillation requires a changed retained body")
    return selected_hash, supplied_body, True, errs


def _new_selection_collect(vault: Vault, operation: str, distill: dict, request: dict, idx) -> tuple:
    """새 작업의 `(출처, 허브, 쓰기 전 대상 해시, 대상 확정 여부, 위반 목록)` — 첫 오류에서 멈추지 않는다(#455)."""
    sources, errs = _sources_collect(vault, distill["sources"], idx)
    raw_hub = distill.get("hub")
    hub = None
    try:
        hub = (_default_hub(vault, operation, request, idx)
               if raw_hub is None or (isinstance(raw_hub, str) and not raw_hub.strip())
               else _hub(vault, raw_hub, idx))
    except write.WriteError as e:
        errs.extend(e.violations)
    removed = {write.edge_key(vault, str(ref), idx) for ref in
               contract.as_list((request.get("remove_edges") or {}).get("derived-from", []))}
    if removed & {write.edge_key(vault, s["ref"], idx) for s in sources if s.get("id")}:
        errs.append("required provenance was removed; no node written")
    selected_hash, supplied_body, target_valid = None, request.get("body"), True
    if operation != "create":
        try:
            selected_hash, supplied_body, target_valid, target_errs = _update_target_collect(vault, request, idx)
            errs.extend(target_errs)
        except write.WriteError as e:
            target_valid = False
            errs.extend(e.violations)
            supplied_body = request.get("new_text") if request.get("old_text") is not None else request.get("body")
    if not isinstance(supplied_body, str) or not prose.norm_body(supplied_body):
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

    def _admit_placement_errors(self, path, dir_valid: bool, stem_valid: bool) -> list[str]:
        vault, hub, sources = self.vault, self.hub, self.sources
        errs: list[str] = []
        if dir_valid:
            check_target = path if stem_valid else path.parent / "x.md"
            if placement.space_of(vault, check_target)[0] not in _TARGETS:
                errs.append("distillation target must be a Scope/Domain/Person node")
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
        if (self.operation == "update" and body_valid and raw_before is not None
                and prose.norm_body(n.body) == prose.norm_body(contract.parse_bytes(path, raw_before).body)):
            errs.append("distillation requires a changed retained body")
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
        if not prose.norm_body(n.body):
            errs.append("distillation has no retained body after validation")
        cites = _cites(vault, n, self.idx, legacy=False)
        if not {source["ref"] for source in sources if source.get("id")}.issubset(cites):
            errs.append("required provenance was removed; no node written")
        unlined = [s for s in sources if not s.get("id") and raw.canonical_ref(vault, s["ref"]) not in cites]
        for s in unlined:
            coord = raw.coordinate(vault, s["path"], raw.parse_ref(s["ref"])[1])
            errs.append(f"노드 끝 `# 관측` 절에 `- 날짜 · `{coord}` · 지지|조건|반례 — 그 턴이 보인 것` 한 줄을 단다(헌법 제8조 6항)")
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
            msg = "출처 라운드를 관측 절의 줄로 달지 않았다 — 쓰지 않았다" if any("`# 관측`" in e for e in errs) else errs[0]
            raise write.WriteError(msg, errs)

    def _save_new_job(self, planned: dict, n: contract.Node) -> None:
        candidate = {"version": 2, "key": self.key, "binding": self.binding,
                     "sources": self.sources, "hub": self.hub, "target": planned,
                     "identity": {"id": n.id, "created": n.meta["created"]},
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
        added = _added_segments(old_body, n.body)
        if job and job["target"].get("paragraphs") == _added_segments(old_body, n.body, headings=False):
            # 제목이 단위가 되기 전에 저장한 미완료 저널은 그때 예약한 결속으로 재생한다(#141 리뷰).
            added = job["target"]["paragraphs"]
        # 더한 단위가 없으면(삭제만 한 쓰기) 파일 전체에 결속한다. 이 판 이전에 시작한
        # 작업은 그 작업의 형식(파일 전체)을 그대로 잇는다.
        if added and (job is None or "paragraphs" in job["target"]):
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
        # 노드 출처는 엔진이 derived-from에 단다. 인용 라운드는 무엇을 보였는지 아는
        # 호출자가 근거 절에 줄로 적고, `prepare`가 그 줄을 확인한다(헌법 제8조 5·6항).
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
            result = write.create_node_locked(self.vault,
                **request, _before_write=self.prepare, _legacy_raw=legacy_raw,
                _raw_summary=raw_summary, _raw_drafter=raw_drafter,
                _identity=job["identity"] if job else None,
                _extra_errs=self.sel_errs, _pre_check=self.pre_check)
        else:
            result = write.update_node_locked(self.vault,
                **request, _before_write=self.prepare, _legacy_raw=legacy_raw,
                _raw_summary=raw_summary,
                _stamp=job["stamp"] if job else None, _seen=_seen,
                _extra_errs=self.sel_errs, _pre_check=self.pre_check)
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
    has_paragraphs = bool(job and job["target"].get("paragraphs"))
    note = (
        "검색에 표시되는 요약이다. 바뀐 결정과 다르면 distill 없이 new_hash를 expect_hash로 주어 summary를 갱신하라."
        if has_paragraphs else
        "검색에 표시되는 요약이다. 이 증류는 본문 전체 해시에 묶여 있으므로 ACK 뒤 distill 없이 summary를 갱신하라."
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
    with mutation_lock(vault):
        job = _load(vault, key)
        if job and job["binding"] != binding:
            raise write.WriteError("distill.key is already bound to a different request")
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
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
    일반 편집으로 내용이 진전된 과거 영수증이면 None이다."""
    target = job.get("target")
    if not isinstance(target, dict) or not target.get("path"):
        return None
    receipt = _verify(vault, job, idx)
    if receipt["status"] == "complete":
        return None
    if receipt.get("preservation", {}).get("status") == "complete":
        try:
            _check_provenance_not_blocked(vault, job)
        except write.WriteError:
            return None
        return receipt.get("reason") or "hub wiring pending"
    p = resolve_in_root(vault, target["path"])
    current = sha256_file(p) if p and p.is_file() else None
    before = target.get("before_hash")
    if before is None and current is None:
        return receipt.get("reason") or "target write pending"
    if before is not None and current == before and before != target.get("hash"):
        return receipt.get("reason") or "target write pending"
    return None


def _job_role_for_nodes(job: dict, wanted: set[str]) -> tuple[str, str] | None:
    for role in ("target", "hub"):
        rec = job.get(role)
        if isinstance(rec, dict) and rec.get("id") in wanted:
            return role, str(rec.get("name") or rec.get("id"))
    for src in job.get("sources") or ():
        if isinstance(src, dict) and src.get("id") in wanted:
            return "source", str(src.get("name") or src.get("id"))
    return None


def pending_for_nodes(vault: Vault, node_ids: set[str], idx) -> list[dict]:
    """`node_ids` 중 어느 하나라도 대상·출처·허브로 걸린 미완료(진행 중) 증류 작업 목록(#442)."""
    wanted = {nid for nid in node_ids if nid}
    if not wanted:
        return []
    found = []
    for _path, job in distillation_store.iter_jobs(vault):
        hit = _job_role_for_nodes(job, wanted)
        if hit is None:
            continue
        reason = _job_in_flight(vault, job, idx)
        if reason is not None:
            found.append({"key": job["key"], "role": hit[0], "node": hit[1], "reason": reason})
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
    if placement.is_hub(p):
        raise write.WriteError("covered target cannot be a hub")
    node = contract.parse(p)
    norm_cb, cb_err = prose.validate_covered_by(node.body, distill["covered_by"])
    if cb_err:
        raise write.WriteError(cb_err)
    hp = placement.hub_file(p.parent)
    if hp is None:
        raise write.WriteError(f"대상 노드 `{p.stem}`의 군집에 기존 허브가 없다")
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
    with mutation_lock(vault):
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


def create_node(vault: Vault, distill: dict, **kwargs) -> dict:
    return _execute(vault, "create", distill, kwargs)


def update_node(vault: Vault, distill: dict, *, _seen: dict | None = None, **kwargs) -> dict:
    if isinstance(distill, dict) and set(distill) == {"resume"}:
        if not isinstance(kwargs.get("name"), str) or any(
                value is not None for key, value in kwargs.items() if key != "name"):
            raise write.WriteError("resume accepts only name and distill={resume:key}; no mutations")
        return resume(vault, distill["resume"], name=kwargs["name"])
    return _execute(vault, "update", distill, kwargs, _seen=_seen)
