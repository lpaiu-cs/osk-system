"""osk.provenance_query — 노드 기준 출처 통합 조회 서비스(#491 Step 1).

`.md` 관측 절, Git 추적 원장(`_ledger/provenance.jsonl`), 보조 출처(`growth.jsonl`,
완료된 기기 로컬 저널)를 하나의 제한된 응답(`max_chars` + `cursor`)으로 모은다.
CLI 래퍼(`osk evidence sources` 등)를 나중에 얇게 얹을 수 있도록 SERVICE 층에 둔다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import core, distillation_store, evidence, graph, growth_ledger, provenance, raw
from .errors import LedgerDamage, WriteError
from .vault import Vault

SERVER_MAX_CHARS = 100000
MIN_MAX_CHARS = 200


def _locate_node(vault: Vault, idx: graph.Index, query: str) -> tuple[Path, object]:
    """ID 우선 해석 후 이름 유일 해석 — 중복 ID·동명 노드는 모호성 오류로 거부한다."""
    if not isinstance(query, str) or not query.strip():
        raise WriteError("node는 비어 있지 않은 노드 제목 또는 id여야 한다")
    name = query.strip()
    hit = None
    if re.match(core.ID_RE, name):
        if name in idx.dup_ids:
            raise WriteError(f"같은 id의 노드가 여럿이다: {sorted(idx.dup_ids[name])}")
        hit = idx.by_id.get(name)
    if hit is None:
        matches, failures = idx.lookup_name(name)
        if len(matches) > 1:
            rels = [core.posix_rel(p, vault.root) for p, _ in matches]
            raise WriteError(f"같은 이름의 노드가 {len(matches)}개다 — id로 지정하라: {rels}")
        if len(matches) == 1:
            hit = matches[0]
        elif failures:
            raise WriteError(f"파싱 실패 — 수동 확인 필요: {'; '.join(failures)}")
    if hit is None:
        raise WriteError(f"노드 없음: {query}")
    twins = idx.id_twins(hit[0])
    if twins:
        raise WriteError(f"같은 id의 노드가 여럿이다: {twins}")
    return hit[0], idx.node(hit[0])


def _round_hash_cache(records: raw.Records, cache: dict[Path, dict[int, str]], p: Path) -> dict[int, str]:
    if p not in cache:
        text = raw.read_exact(p)
        cache[p] = {n: raw.round_hash(text[a:b]) for n, (a, b) in raw.round_spans(text).items()}
    return cache[p]


def _coord_for_ref(vault: Vault, ref: str, records: raw.Records) -> str | None:
    path_s, idx_num = raw.parse_ref(ref)
    if idx_num is None:
        return None
    try:
        p = records.file(path_s) if "/" not in path_s else records.raw_file(path_s)
        return raw.coordinate(vault, p, idx_num, records)
    except (WriteError, OSError, ValueError):
        return None


def _add_entry(table: dict[tuple, dict], order: list[tuple], *,
               ref: str, rhash: str | None, status: str, origin: str,
               coordinate: str | None = None, covered_by: str | None = None) -> None:
    key = (ref, rhash or "", status)
    row = table.get(key)
    if row is None:
        row = {"ref": ref, "origin": [origin], "status": status}
        if coordinate:
            row["coordinate"] = coordinate
        if rhash:
            row["hash"] = rhash
        if covered_by:
            row["covered_by"] = covered_by
        table[key] = row
        order.append(key)
        return
    if origin not in row["origin"]:
        row["origin"] = sorted([*row["origin"], origin])
    if coordinate and "coordinate" not in row:
        row["coordinate"] = coordinate
    if covered_by and "covered_by" not in row:
        row["covered_by"] = covered_by


def _collect_observations(vault: Vault, body: str, records: raw.Records,
                          rhashes: dict[Path, dict[int, str]],
                          table: dict[tuple, dict], order: list[tuple]) -> None:
    for m in evidence.parse_lines(body):
        coord = m.group(2)
        if evidence.kind(coord) != "round":
            _add_entry(table, order, ref=coord, rhash=None, status="active", origin="observation")
            continue
        parsed = raw.parse_round_coord(coord)
        if parsed is None:
            _add_entry(table, order, ref=coord, rhash=None, status="unresolved", origin="observation")
            continue
        try:
            rp = records.file(parsed[0])
            expanded = raw.expand_round_coord(coord, records.rounds(rp))
        except (WriteError, OSError, ValueError):
            expanded = None
        if expanded is None:
            _add_entry(table, order, ref=coord, rhash=None, status="unresolved", origin="observation")
            continue
        rel = core.posix_rel(rp, vault.root)
        hashes = _round_hash_cache(records, rhashes, rp)
        for n in expanded[1]:
            canon = raw.canonical_ref(vault, f"{rel}#{n}", records)
            short = raw.coordinate(vault, rp, n, records)
            _add_entry(table, order, ref=canon, rhash=hashes.get(n), status="active",
                       origin="observation", coordinate=short)


def _collect_ledger_provenance(vault: Vault, node_id: str, records: raw.Records,
                               table: dict[tuple, dict], order: list[tuple]) -> None:
    events = provenance.index_events(provenance.read_rows(vault)).get(node_id, ())
    for ev in events:
        for src in ev["sources"]:
            ref = src["ref"]
            _add_entry(table, order, ref=ref, rhash=src.get("hash"), status=ev["status"],
                       origin="provenance", coordinate=_coord_for_ref(vault, ref, records),
                       covered_by=ev.get("covered_by"))


def _add_aux_sources(vault: Vault, sources, records: raw.Records, origin: str,
                     table: dict[tuple, dict], order: list[tuple]) -> None:
    for src in sources or ():
        if isinstance(src, dict) and isinstance(src.get("ref"), str):
            ref = src["ref"]
            _add_entry(table, order, ref=ref, rhash=src.get("hash"), status="active",
                       origin=origin, coordinate=_coord_for_ref(vault, ref, records))


def _collect_growth_sources(vault: Vault, node_id: str, records: raw.Records,
                            table: dict[tuple, dict], order: list[tuple]) -> list[str]:
    try:
        grows = growth_ledger.ledger_records(vault)
    except (OSError, LedgerDamage):
        return ["growth.jsonl 판독 실패 — 도메인 검토 보조 출처를 생략했다"]
    for row in grows:
        if row.get("kind") != "review" or row.get("outcome") != "preserved":
            continue
        dist = row.get("distillation") or {}
        if (dist.get("target") or {}).get("id") == node_id:
            _add_aux_sources(vault, dist.get("sources"), records, "growth_ledger", table, order)
    return []


def _collect_local_journals(vault: Vault, node_id: str, records: raw.Records,
                            table: dict[tuple, dict], order: list[tuple]) -> None:
    for _path, job in distillation_store.iter_jobs(vault):
        target = job.get("target")
        if (isinstance(target, dict) and target.get("id") == node_id
                and distillation_store.target_matches_disk(vault, target)):
            _add_aux_sources(vault, job.get("sources"), records, "local_journal", table, order)


def _collect_auxiliary(vault: Vault, node_id: str, records: raw.Records,
                       table: dict[tuple, dict], order: list[tuple]) -> list[str]:
    aux_warnings = _collect_growth_sources(vault, node_id, records, table, order)
    _collect_local_journals(vault, node_id, records, table, order)
    return aux_warnings


def _parse_cursor(cursor: str | None, total: int) -> int:
    if cursor is None:
        return 0
    if not isinstance(cursor, str) or not cursor.isdigit():
        raise WriteError("cursor는 0 이상의 정수 문자열이어야 한다")
    offset = int(cursor)
    if offset > total:
        raise WriteError(f"cursor({offset})가 전체 출처 수({total})를 넘었다")
    return offset


def _paginate(base: dict, entries: list[dict], max_chars: int, cursor: str | None) -> dict:
    cap = min(max(int(max_chars), MIN_MAX_CHARS), SERVER_MAX_CHARS)
    total = len(entries)
    offset = _parse_cursor(cursor, total)
    chosen: list[dict] = []
    idx = offset
    while idx < total:
        cand = [*chosen, entries[idx]]
        probe = {**base, "sources": cand, "total": total, "truncated": idx + 1 < total}
        if idx + 1 < total:
            probe["next_cursor"] = str(idx + 1)
        size = len(json.dumps(probe, ensure_ascii=False))
        if size > cap and chosen:
            break
        chosen.append(entries[idx])
        idx += 1
        if size > cap:
            break
    truncated = idx < total
    out = {**base, "sources": chosen, "total": total, "truncated": truncated}
    if truncated:
        out["next_cursor"] = str(idx)
    return out


def node_sources(vault: Vault, node: str, max_chars: int = 6000,
                 cursor: str | None = None) -> dict:
    """노드 하나의 전체 출처(`.md` 관측·추적 원장·보조 출처)를 `max_chars` 상한 안에서 조회한다."""
    idx = graph.Index(vault)
    p, n = _locate_node(vault, idx, node)
    records = raw.Records(vault)
    table: dict[tuple, dict] = {}
    order: list[tuple] = []
    rhashes: dict[Path, dict[int, str]] = {}
    _collect_observations(vault, n.body, records, rhashes, table, order)
    _collect_ledger_provenance(vault, n.id, records, table, order)
    aux_warnings = _collect_auxiliary(vault, n.id, records, table, order)
    entries = [table[k] for k in order]
    base = {"ok": True, "node_id": n.id, "name": p.stem, "path": core.posix_rel(p, vault.root)}
    if aux_warnings:
        base["warnings"] = aux_warnings
    return _paginate(base, entries, max_chars, cursor)
