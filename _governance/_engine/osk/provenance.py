"""osk.provenance — Git 추적 영수증 출처 원장(`_ledger/provenance.jsonl`, #491).

로컬 증류 저널(`osk-distillation-*.json`)은 기기 로컬 장애 복구용이고, 이 대장이
다기기 동기화되는 노드별 출처 이력의 정본이다.

설계 규율:
- 최소 필드만 기록한다(`version`, `rid`, `at`, `event_id`, `kind`, `node_id`, `sources`).
  기기 로컬 `path`·`native`·`binding`·문단 해시는 담지 않는다.
- 분산 멱등성: `merge=union` 뒤 같은 `event_id`의 동일 페이로드는 논리 중복 제거하고,
  같은 `event_id`에 다른 페이로드가 충돌하면 무결성 위반으로 거부·보고한다.
- 보호영역 반려(`revert`): 물리적 행 삭제 대신 append-only 취소 이벤트(`kind="revoked"`)를
  남겨 `merge=union`으로 되살아나는 일을 막는다.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .core import ledger_append, ledger_read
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


def _row_signature(row: dict) -> tuple | None:
    kind = row.get("kind")
    nid = row.get("node_id")
    if kind not in KINDS or not isinstance(nid, str) or not nid.strip():
        return None
    if kind == "revoked":
        revokes = row.get("revokes")
        return ("revoked", nid, revokes) if isinstance(revokes, str) and revokes.strip() else None
    norm = _norm_source_tuples(row.get("sources"))
    if norm is None:
        return None
    if kind == "covered":
        cb = row.get("covered_by")
        return ("covered", nid, norm, cb) if isinstance(cb, str) and cb.strip() else None
    return ("distilled", nid, norm)


def read_rows(vault: Vault) -> list[dict]:
    return ledger_read(vault.provenance)


def schema_errors(rows: list[dict]) -> list[str]:
    """대장 스키마와 논리 `event_id` 페이로드 충돌 검사(`validate.py`)."""
    errs: list[str] = []
    seen: dict[str, tuple] = {}
    for i, r in enumerate(rows, 1):
        if r.get("version") != 1:
            errs.append(f"행{i}: 지원하지 않는 version {r.get('version')!r}")
        eid = r.get("event_id")
        if not isinstance(eid, str) or not eid.strip():
            errs.append(f"행{i}: event_id 부재")
            continue
        sig = _row_signature(r)
        if sig is None:
            errs.append(f"행{i}: 필수 필드 위반(kind={r.get('kind')!r})")
            continue
        if eid in seen and seen[eid] != sig:
            errs.append(f"행{i}: event_id 충돌 {eid} — 같은 논리 이벤트에 서로 다른 페이로드")
        else:
            seen[eid] = sig
    return errs


def index_events(rows: list[dict]) -> dict[str, list[dict]]:
    """원장 행을 한 번 훑어 논리 중복 제거·반려 상태를 반영한 `{node_id: [event, ...]}` 색인을 만든다."""
    revoked = {r["revokes"] for r in rows
               if r.get("kind") == "revoked" and isinstance(r.get("revokes"), str)}
    by_eid: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        kind = r.get("kind")
        eid = r.get("event_id")
        if kind not in ("distilled", "covered") or not isinstance(eid, str) or eid in by_eid:
            continue
        sig = _row_signature(r)
        if sig is None:
            continue
        entry = {
            "event_id": eid,
            "kind": kind,
            "node_id": r["node_id"],
            "sources": [{"ref": ref, "hash": h} for ref, h in sig[2]],
            "status": "revoked" if eid in revoked else "active",
            "at": r.get("at"),
        }
        if kind == "covered":
            entry["covered_by"] = r["covered_by"]
        by_eid[eid] = entry
        order.append(eid)
    by_node: dict[str, list[dict]] = {}
    for eid in order:
        ev = by_eid[eid]
        by_node.setdefault(ev["node_id"], []).append(ev)
    return by_node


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


def has_active_event(vault: Vault, event_id: str, node_id: str, sources: list[dict], *,
                     kind: str = "distilled", covered_by: str | None = None,
                     rows: list[dict] | None = None) -> bool:
    """해당 `event_id`가 원장에 일치하는 페이로드로 확정되어 있고 취소되지 않았는가."""
    norm = canonical_sources(sources)
    want = (("covered", node_id, tuple((s["ref"], s["hash"]) for s in norm), covered_by)
            if kind == "covered" else ("distilled", node_id, tuple((s["ref"], s["hash"]) for s in norm)))
    data = read_rows(vault) if rows is None else rows
    return _event_state(data, event_id, want) == "active"


def record_distilled(vault: Vault, key: str, node_id: str, sources: list[dict], *,
                     event_id: str | None = None) -> str:
    """증류 출처 이벤트를 멱등 append한다. 동일 페이로드 중복은 건너뛰고 충돌·반려는 거부한다."""
    eid = event_id or event_id_for("distilled", key, node_id)
    norm = canonical_sources(sources)
    want = ("distilled", node_id, tuple((s["ref"], s["hash"]) for s in norm))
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

    try:
        ledger_append(vault.provenance, {
            "version": 1, "event_id": eid, "kind": "distilled",
            "node_id": node_id, "sources": norm,
        }, expect=_expect)
    except ValueError as e:
        raise WriteError(str(e)) from e
    return eid


def record_revoked(vault: Vault, event_id: str, node_id: str, reason: str = "revert") -> bool:
    """보호영역 반려로 효력이 사라진 출처 이벤트를 append-only로 취소한다(멱등)."""
    rows = read_rows(vault)
    if any(r.get("kind") == "revoked" and r.get("revokes") == event_id for r in rows):
        return False
    if not any(r.get("event_id") == event_id for r in rows):
        return False
    ledger_append(vault.provenance, {
        "version": 1, "event_id": f"revoke:{event_id}", "kind": "revoked",
        "node_id": node_id, "revokes": event_id, "reason": reason,
    })
    return True
