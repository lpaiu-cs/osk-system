"""osk.search_lexical — 로컬 지속 어휘 색인(`.osk/search-lexical.sqlite3`, #454).

목적: 콜드 스타트 `search`의 전수 파싱·BM25 재구축 비용을 없앤다. 파일은 여전히
정본이고 이 SQLite는 언제든 지우고 다시 지을 수 있는 로컬 파생 캐시다(`search_vectors`와
같은 규율). 변경 없는 파일은 열지 않고 `(상대경로, mtime_ns, 크기, 링크 대상)` 차분으로
통과하며, 바뀐 파일만 다시 파싱해 역색인·DF·중심성(`D(v)`)을 증분 갱신한다.
"""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from types import SimpleNamespace

from . import contract, core, graph, placement, rechecks, roots, topology
from .core import ID_RE, TS_FMT, posix_rel, resolve_in_root
from .vault import Vault

LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "1"
BM25_K1, BM25_B, BM25_EPSILON = 1.5, 0.75, 0.25
EXCL = ("workbench-transit", "governance")
_CHUNK = 500
_CORRUPT_CODES = {11, 26}  # SQLITE_CORRUPT, SQLITE_NOTADB
_URL_RE = re.compile(r"^https?://")
_ID_RE = re.compile(ID_RE)
_WORD_RE = re.compile(r"[^\w가-힣]+")
_ASCII_RE = re.compile(r"^[a-z0-9_]+$")

_DDL_STMTS = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS files ("
    "doc_id INTEGER PRIMARY KEY AUTOINCREMENT, rel TEXT UNIQUE NOT NULL, "
    "stem TEXT NOT NULL, stem_cf TEXT NOT NULL, kind0 TEXT NOT NULL, scope TEXT, "
    "is_hub INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, "
    "target TEXT NOT NULL, ok INTEGER NOT NULL, broken_err TEXT, node_id TEXT, "
    "summary TEXT NOT NULL, updated TEXT NOT NULL, stamp REAL, vec_preview TEXT NOT NULL, "
    "doc_len INTEGER NOT NULL, refs_json TEXT NOT NULL, in_corpus INTEGER NOT NULL, "
    "centrality_d REAL NOT NULL DEFAULT 0.0, tfs BLOB NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_files_stem_cf ON files(stem_cf)",
    "CREATE INDEX IF NOT EXISTS idx_files_in_corpus ON files(in_corpus)",
    "CREATE TABLE IF NOT EXISTS terms (tid INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT UNIQUE NOT NULL, df INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS postings (tid INTEGER NOT NULL, doc_id INTEGER NOT NULL, tf INTEGER NOT NULL, PRIMARY KEY (tid, doc_id)) WITHOUT ROWID",
)


def stamp(updated) -> float | None:
    """frontmatter `updated`(KST)의 epoch 초. 읽을 수 없으면 None — 최신성을 얹지 않는다."""
    try:
        return datetime.strptime(str(updated), TS_FMT).replace(tzinfo=core.KST).timestamp()
    except ValueError:
        return None


def tokenize(text: str) -> list[str]:
    """어휘 검색 토크나이저 — 영문·숫자 단어와 한글 문자 bigram."""
    cleaned = _WORD_RE.sub(" ", text.lower())
    toks = []
    for w in cleaned.split():
        if _ASCII_RE.match(w):
            toks.append(w)
        else:
            toks += [w[i:i + 2] for i in range(len(w) - 1)] or [w]
    return toks


def _is_corrupt_error(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in _CORRUPT_CODES:
        return True
    msg = str(exc).lower()
    return any(s in msg for s in ("not a database", "malformed", "no such table", "no such column"))


def _discard_db(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = path.with_name(path.name + suffix)
        if p.exists():
            p.unlink()


def _pack_tfs(pairs: list[tuple[int, int]]) -> bytes:
    if not pairs:
        return b""
    buf = array("I")
    for tid, tf in pairs:
        buf.append(tid)
        buf.append(tf)
    return buf.tobytes()


def _unpack_tfs(blob: bytes) -> list[tuple[int, int]]:
    if not blob:
        return []
    buf = array("I")
    buf.frombytes(blob)
    return [(buf[i], buf[i + 1]) for i in range(0, len(buf), 2)]


def _extract_refs(node: contract.Node, is_hub: bool, kind0: str) -> list[list[str]]:
    if is_hub or kind0 in EXCL:
        return []
    span = rechecks.evidence_span(node.body)
    refs = {("derived-from", t) for t in node.edges("derived-from") if not placement.is_record_ref(t)}
    refs |= {("Link", t) for t in node.wikilinks(span[0] if span else None)}
    return [[rel_t, target] for rel_t, target in sorted(refs)]


def _parse_entry(vault: Vault, idx: graph.Index, p: Path, kind: tuple, is_hub: bool) -> dict:
    stem = p.stem
    try:
        n = idx.node(p)
    except (OSError, ValueError) as exc:
        err = f"{p.relative_to(vault.root)}: {exc}"
        return {"ok": 0, "broken_err": err, "node_id": None, "summary": "", "updated": "",
                "stamp": None, "vec_preview": "", "doc_len": 0, "refs_json": "[]", "tf_map": {}}
    raw_sum = n.meta.get("summary", "")
    summary = str(raw_sum)
    updated = str(n.meta.get("updated", ""))
    doc_stamp = None if is_hub else stamp(n.meta.get("updated"))
    vec_preview = "" if str(n.meta.get("summary") or "").strip() else n.body.strip()[:500]
    refs = _extract_refs(n, is_hub, kind[0])
    if kind[0] in EXCL:
        tf_map, doc_len = {}, 0
    else:
        toks = tokenize(f"{stem} {raw_sum} {n.body}")
        tf_map, doc_len = dict(Counter(toks)), len(toks)
    return {"ok": 1, "broken_err": None, "node_id": n.id, "summary": summary, "updated": updated,
            "stamp": doc_stamp, "vec_preview": vec_preview, "doc_len": doc_len,
            "refs_json": json.dumps(refs, ensure_ascii=False, separators=(",", ":")), "tf_map": tf_map}


def _stat_rows(vault: Vault, idx: graph.Index) -> list[tuple]:
    """`(rel, path, stem, kind, kind0, scope, is_hub, mtime_ns, size, target)` 목록.
    문자열 슬라이스로 상대경로·허브 여부를 계산해 25k 노드에서도 `Path.relative_to` 할당을 피한다."""
    prefix = str(vault.root)
    if not prefix.endswith(("/", "\\")):
        prefix += "\\" if "\\" in prefix else "/"
    plen = len(prefix)
    out = []
    for p, kind, mtime_ns, size, target in idx.stat_entries():
        raw_p = str(p)
        rel = raw_p[plen:].replace("\\", "/") if raw_p.startswith(prefix) else posix_rel(p, vault.root)
        sep = rel.rfind("/")
        name = rel[sep + 1:] if sep >= 0 else rel
        stem = name[:-3] if name.lower().endswith(".md") else p.stem
        prev_sep = rel.rfind("/", 0, sep) if sep > 0 else -1
        parent = rel[prev_sep + 1:sep] if sep > 0 else ""
        scope = kind[1] if kind[0] == "scope" and len(kind) > 1 else None
        out.append((rel, p, stem, kind, kind[0], scope, 1 if parent == stem else 0, mtime_ns, size, target))
    return out


def _read_meta(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT key, value FROM meta"))


def _try_clean_load(path: Path, rows: list[tuple], now_ns: int, margin_ns: int) -> dict | None:
    """변경·racy 항목이 하나도 없으면 쓰기 잠금 없이 읽기 전용으로 즉시 확인한다."""
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        meta = _read_meta(db)
        if meta.get("schema_version") != SCHEMA_VERSION or meta.get("centrality_ready") != "1":
            return None
        cached = {}
        for rel, mt, sz, tgt, k0, sc, hub in db.execute(
            "SELECT rel, mtime_ns, size, target, kind0, scope, is_hub FROM files"
        ):
            cached[rel] = (mt, sz, tgt, k0, sc, hub)
        if len(cached) != len(rows):
            return None
        lo, hi = now_ns - margin_ns, now_ns + margin_ns
        for rel, _p, _stem, _kind, k0, sc, hub, mt, sz, tgt in rows:
            if lo <= mt <= hi or cached.get(rel) != (mt, sz, tgt, k0, sc, hub):
                return None
        broken = _load_broken(db)
        return {
            "corpus_size": int(meta["corpus_size"]),
            "total_len": int(meta["total_len"]),
            "avg_idf": float(meta["avg_idf"]),
            "top_log_d": float(meta["top_log_d"]),
            "broken": broken,
        }


def _load_broken(db: sqlite3.Connection) -> dict[str, str]:
    broken: dict[str, str] = {}
    for stem, err in db.execute("SELECT stem, broken_err FROM files WHERE ok = 0 ORDER BY rel"):
        if err:
            broken[stem] = f"{broken[stem]}; {err}" if stem in broken else err
    return broken


def _ensure_terms(db: sqlite3.Connection, needed: set[str]) -> dict[str, int]:
    if not needed:
        return {}
    term_map: dict[str, int] = {}
    words = sorted(needed)
    for i in range(0, len(words), _CHUNK):
        chunk = words[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for tid, term in db.execute(f"SELECT tid, term FROM terms WHERE term IN ({marks})", chunk):
            term_map[term] = tid
    missing = [w for w in words if w not in term_map]
    if missing:
        db.executemany("INSERT OR IGNORE INTO terms(term, df) VALUES(?, 0)", ((w,) for w in missing))
        for i in range(0, len(missing), _CHUNK):
            chunk = missing[i:i + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for tid, term in db.execute(f"SELECT tid, term FROM terms WHERE term IN ({marks})", chunk):
                term_map[term] = tid
    return term_map


def _apply_postings_delta(
    db: sqlite3.Connection,
    deletes: list[tuple[int, int]],
    inserts: list[tuple[int, int, int]],
    df_delta: dict[int, int],
) -> None:
    if deletes:
        db.executemany("DELETE FROM postings WHERE tid=? AND doc_id=?", deletes)
    if inserts:
        inserts.sort()
        db.executemany("INSERT INTO postings(tid, doc_id, tf) VALUES(?,?,?)", inserts)
    updates = [(d, tid) for tid, d in df_delta.items() if d != 0]
    if updates:
        db.executemany("UPDATE terms SET df = df + ? WHERE tid = ?", updates)
        db.execute("DELETE FROM terms WHERE df <= 0")


def _compute_avg_idf(db: sqlite3.Connection, n: int) -> float:
    if n <= 0:
        return 0.0
    idf_sum, vocab = 0.0, 0
    for df, cnt in db.execute("SELECT df, COUNT(*) FROM terms WHERE df > 0 GROUP BY df"):
        idf_sum += cnt * (math.log(n - df + 0.5) - math.log(df + 0.5))
        vocab += cnt
    return idf_sum / vocab if vocab else 0.0


def _resolve_path_ref(vault: Vault, target: str, all_by_rel: dict[str, str]) -> str | None:
    p = resolve_in_root(vault, target)
    if p is None:
        return None
    for cand in (p, p.with_suffix(".md")):
        rel = posix_rel(cand, vault.root)
        k0 = all_by_rel.get(rel)
        if k0 is None and cand.exists():
            k = placement.space_of(vault, cand)
            k0 = k[0] if placement.is_node_home(k) else ""
        if k0:
            return None if k0 in EXCL else contract.target_stem(target)
    return None


def _resolve_ref_target(
    vault: Vault,
    target: str,
    live_by_stem: dict[str, list[str]],
    by_id: dict[str, tuple[str, str]],
    dup_ids: set[str],
    all_by_rel: dict[str, str],
) -> str | None:
    if _URL_RE.match(target) or roots.split(target) or placement.is_record_ref(target):
        return None
    if _ID_RE.match(target):
        hit = None if target in dup_ids else by_id.get(target)
        return None if (hit is None or hit[1] in EXCL) else hit[0]
    if "/" in target:
        return _resolve_path_ref(vault, target, all_by_rel)
    kinds = live_by_stem.get(target)
    return target if (kinds and len(kinds) == 1 and kinds[0] not in EXCL) else None


def _build_centrality_maps(rows: list[tuple]) -> tuple[dict, dict, set, dict]:
    live_by_stem: dict[str, list[str]] = {}
    by_id: dict[str, tuple[str, str]] = {}
    dup_ids: set[str] = set()
    all_by_rel: dict[str, str] = {}
    for _did, rel, stem, k0, _hub, ok, nid, _refs, _inc, _old_d in rows:
        all_by_rel[rel] = k0
        if not ok:
            continue
        live_by_stem.setdefault(stem, []).append(k0)
        if nid:
            if nid in by_id:
                dup_ids.add(nid)
            by_id[nid] = (stem, k0)
    return live_by_stem, by_id, dup_ids, all_by_rel


def _accumulate_centrality(vault: Vault, rows: list[tuple]) -> dict[str, float]:
    live_by_stem, by_id, dup_ids, all_by_rel = _build_centrality_maps(rows)
    scores: dict[str, float] = {}
    for _did, _rel, stem, k0, hub, ok, _nid, refs_json, inc, _old_d in rows:
        if not (ok and inc and not hub and k0 not in EXCL and refs_json != "[]"):
            continue
        seen: set[tuple[str, str]] = set()
        for rel_t, target in json.loads(refs_json):
            key = _resolve_ref_target(vault, target, live_by_stem, by_id, dup_ids, all_by_rel)
            if key and key != stem and (rel_t, key) not in seen:
                seen.add((rel_t, key))
                scores[key] = scores.get(key, 0.0) + topology.REFERENCE_WEIGHT[rel_t]
    return scores


def _recompute_centrality(vault: Vault, db: sqlite3.Connection) -> float:
    rows = list(db.execute(
        "SELECT doc_id, rel, stem, kind0, is_hub, ok, node_id, refs_json, in_corpus, centrality_d "
        "FROM files ORDER BY rel"
    ))
    scores = _accumulate_centrality(vault, rows)
    updates, max_d = [], 0.0
    for did, _rel, stem, _k0, hub, _ok, _nid, _refs, inc, old_d in rows:
        new_d = scores.get(stem, 0.0) if inc else 0.0
        if inc and not hub and new_d > max_d:
            max_d = new_d
        if abs(new_d - old_d) > 1e-12:
            updates.append((new_d, did))
    if updates:
        db.executemany("UPDATE files SET centrality_d=? WHERE doc_id=?", updates)
    return math.log1p(max_d)


def _remove_files(
    db: sqlite3.Connection,
    removed_rels: list[str],
    existing: dict[str, tuple],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> None:
    if not removed_rels:
        return
    for rel in removed_rels:
        did, tfs = existing[rel][0], existing[rel][12]
        for tid, _tf in _unpack_tfs(tfs):
            deletes.append((tid, did))
            df_delta[tid] = df_delta.get(tid, 0) - 1
    for i in range(0, len(removed_rels), _CHUNK):
        chunk = removed_rels[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        db.execute(f"DELETE FROM files WHERE rel IN ({marks})", chunk)


def _sync_plan(
    rows: list[tuple],
    existing: dict[str, tuple],
    now_ns: int,
    margin_ns: int,
) -> tuple[list[str], dict[str, tuple]]:
    current_rels = {r[0] for r in rows}
    removed = [rel for rel in existing if rel not in current_rels]
    dirty: dict[str, tuple] = {}
    lo, hi = now_ns - margin_ns, now_ns + margin_ns
    for r in rows:
        rel, _p, _stem, _kind, k0, sc, hub, mt, sz, tgt = r
        old = existing.get(rel)
        if lo <= mt <= hi or old is None or old[1:7] != (mt, sz, tgt, k0, sc, hub):
            dirty[rel] = r
    return removed, dirty


def _upsert_dirty_rows(
    vault: Vault,
    idx: graph.Index,
    db: sqlite3.Connection,
    dirty: dict[str, tuple],
    existing: dict[str, tuple],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
) -> tuple[dict[str, tuple[int, dict]], bool]:
    changed_meta: dict[str, tuple[int, dict]] = {}
    c_dirty = False
    lo, hi = now_ns - margin_ns, now_ns + margin_ns
    for rel, r in dirty.items():
        _rel, path, stem, kind, k0, sc, hub, mt, sz, tgt = r
        if rel not in parsed_cache:
            parsed_cache[rel] = _parse_entry(vault, idx, path, kind, bool(hub))
        p = parsed_cache[rel]
        stored_mt = -1 if lo <= mt <= hi else mt
        old = existing.get(rel)
        if old is None:
            cur = db.execute(
                "INSERT INTO files(rel,stem,stem_cf,kind0,scope,is_hub,mtime_ns,size,target,"
                "ok,broken_err,node_id,summary,updated,stamp,vec_preview,doc_len,refs_json,"
                "in_corpus,centrality_d,tfs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0.0,?)",
                (rel, stem, stem.casefold(), k0, sc, hub, stored_mt,
                 sz, tgt, p["ok"], p["broken_err"], p["node_id"], p["summary"],
                 p["updated"], p["stamp"], p["vec_preview"], p["doc_len"], p["refs_json"], b""),
            )
            did, c_dirty = int(cur.lastrowid), True
        else:
            did = old[0]
            if (old[7], old[8], old[4], old[6], old[9], old[10]) != (
                p["ok"], stem, k0, hub, p["node_id"], p["refs_json"]
            ):
                c_dirty = True
            db.execute(
                "UPDATE files SET stem=?,stem_cf=?,kind0=?,scope=?,is_hub=?,mtime_ns=?,size=?,"
                "target=?,ok=?,broken_err=?,node_id=?,summary=?,updated=?,stamp=?,vec_preview=?,"
                "doc_len=?,refs_json=? WHERE doc_id=?",
                (stem, stem.casefold(), k0, sc, hub, stored_mt,
                 sz, tgt, p["ok"], p["broken_err"], p["node_id"], p["summary"],
                 p["updated"], p["stamp"], p["vec_preview"], p["doc_len"], p["refs_json"], did),
            )
        changed_meta[rel] = (did, p)
    return changed_meta, c_dirty


def _corpus_winners(
    rows: list[tuple],
    existing: dict[str, tuple],
    changed_meta: dict[str, tuple[int, dict]],
) -> tuple[dict[str, str], dict[str, int]]:
    winner: dict[str, str] = {}
    ok_of: dict[str, int] = {}
    for r in rows:
        rel, stem = r[0], r[2]
        ok = changed_meta[rel][1]["ok"] if rel in changed_meta else existing[rel][7]
        ok_of[rel] = ok
        if ok:
            winner[stem] = rel
    return winner, ok_of


def _write_reindexed_postings(
    db: sqlite3.Connection,
    to_reindex: list[tuple[int, dict[str, int]]],
    inc_updates: list[tuple[int, bytes, int]],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> None:
    needed_terms = {w for _, tf_map in to_reindex for w in tf_map}
    term_map = _ensure_terms(db, needed_terms)
    inserts: list[tuple[int, int, int]] = []
    for did, tf_map in to_reindex:
        pairs = [(term_map[w], tf) for w, tf in tf_map.items()]
        for tid, tf in pairs:
            inserts.append((tid, did, tf))
            df_delta[tid] = df_delta.get(tid, 0) + 1
        inc_updates.append((1, _pack_tfs(pairs), did))
    _apply_postings_delta(db, deletes, inserts, df_delta)
    if inc_updates:
        db.executemany("UPDATE files SET in_corpus=?, tfs=? WHERE doc_id=?", inc_updates)


def _sync_corpus_postings(
    vault: Vault,
    idx: graph.Index,
    db: sqlite3.Connection,
    rows: list[tuple],
    existing: dict[str, tuple],
    changed_meta: dict[str, tuple[int, dict]],
    parsed_cache: dict[str, dict],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> bool:
    winner, ok_of = _corpus_winners(rows, existing, changed_meta)
    to_reindex: list[tuple[int, dict[str, int]]] = []
    inc_updates: list[tuple[int, bytes, int]] = []
    c_dirty = False
    for r in rows:
        rel, path, stem, kind, k0, _sc, hub = r[0], r[1], r[2], r[3], r[4], r[5], r[6]
        new_inc = 1 if (ok_of[rel] and k0 not in EXCL and winner.get(stem) == rel) else 0
        old = existing.get(rel)
        old_inc = old[11] if old is not None else 0
        old_tfs = old[12] if old is not None else b""
        did = changed_meta[rel][0] if rel in changed_meta else old[0]
        if new_inc != old_inc:
            c_dirty = True
        if rel not in changed_meta and new_inc == old_inc:
            continue
        for tid, _tf in _unpack_tfs(old_tfs):
            deletes.append((tid, did))
            df_delta[tid] = df_delta.get(tid, 0) - 1
        if new_inc:
            if rel not in parsed_cache:
                parsed_cache[rel] = _parse_entry(vault, idx, path, kind, bool(hub))
            to_reindex.append((did, parsed_cache[rel]["tf_map"]))
        else:
            inc_updates.append((0, b"", did))
    _write_reindexed_postings(db, to_reindex, inc_updates, deletes, df_delta)
    return c_dirty


def _load_existing_tx(db: sqlite3.Connection) -> dict[str, tuple]:
    return {
        row[1]: (row[0], *row[2:])
        for row in db.execute(
            "SELECT doc_id, rel, mtime_ns, size, target, kind0, scope, is_hub, "
            "ok, stem, node_id, refs_json, in_corpus, tfs FROM files"
        )
    }


def _init_schema(db: sqlite3.Connection) -> None:
    for stmt in _DDL_STMTS:
        db.execute(stmt)


def _sync_write(
    vault: Vault,
    idx: graph.Index,
    path: Path,
    rows: list[dict],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5.0, isolation_level=None)) as db:
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            _init_schema(db)
            meta = _read_meta(db)
            if meta and meta.get("schema_version") != SCHEMA_VERSION:
                raise sqlite3.DatabaseError("schema version mismatch — malformed")
            existing = _load_existing_tx(db)
            removed, dirty = _sync_plan(rows, existing, now_ns, margin_ns)
            deletes: list[tuple[int, int]] = []
            df_delta: dict[int, int] = {}
            _remove_files(db, removed, existing, deletes, df_delta)
            changed_meta, c_dirty = _upsert_dirty_rows(
                vault, idx, db, dirty, existing, parsed_cache, now_ns, margin_ns
            )
            c_dirty = _sync_corpus_postings(
                vault, idx, db, rows, existing, changed_meta, parsed_cache, deletes, df_delta
            ) or c_dirty or bool(removed) or meta.get("centrality_ready") != "1"
            n, total_len = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(doc_len), 0) FROM files WHERE in_corpus = 1"
            ).fetchone()
            avg_idf = _compute_avg_idf(db, n)
            top_log_d = _recompute_centrality(vault, db) if c_dirty else float(meta.get("top_log_d", "0.0"))
            db.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                [("schema_version", SCHEMA_VERSION), ("corpus_size", str(n)),
                 ("total_len", str(total_len)), ("avg_idf", repr(avg_idf)),
                 ("top_log_d", repr(top_log_d)), ("centrality_ready", "1")],
            )
            broken = _load_broken(db)
            db.execute("COMMIT")
            committed = True
            return {"corpus_size": int(n), "total_len": int(total_len),
                    "avg_idf": float(avg_idf), "top_log_d": float(top_log_d), "broken": broken}
        finally:
            if not committed and db.in_transaction:
                db.execute("ROLLBACK")


def _sync_with_recovery(vault: Vault, idx: graph.Index, path: Path, rows: list[dict]) -> dict | None:
    now_ns = time.time_ns()
    margin_ns = graph.racy_margin_ns(vault)
    try:
        clean = _try_clean_load(path, rows, now_ns, margin_ns)
        if clean is not None:
            return clean
    except (OSError, sqlite3.Error, ValueError) as exc:
        if isinstance(exc, sqlite3.Error) and _is_corrupt_error(exc):
            try:
                _discard_db(path)
            except OSError:
                return None
    parsed_cache: dict[str, dict] = {}
    try:
        return _sync_write(vault, idx, path, rows, parsed_cache, now_ns, margin_ns)
    except sqlite3.DatabaseError as exc:
        if not _is_corrupt_error(exc):
            LOG.warning("Persistent lexical index busy/unavailable; using in-memory fallback (%s)", exc)
            return None
        try:
            _discard_db(path)
            return _sync_write(vault, idx, path, rows, parsed_cache, now_ns, margin_ns)
        except (OSError, sqlite3.Error) as exc2:
            LOG.warning("Persistent lexical index rebuild failed; using in-memory fallback (%s)", exc2)
            return None
    except (OSError, sqlite3.Error) as exc:
        LOG.warning("Persistent lexical index unavailable; using in-memory fallback (%s)", exc)
        return None


def _open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)


def _fetch_query_weights(
    db: sqlite3.Connection,
    q_counts: dict[str, int],
    n: int,
    avg_idf: float,
) -> dict[int, float]:
    if not q_counts or n <= 0:
        return {}
    weights: dict[int, float] = {}
    words = list(q_counts)
    for i in range(0, len(words), _CHUNK):
        chunk = words[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for tid, term, df in db.execute(f"SELECT tid, term, df FROM terms WHERE term IN ({marks})", chunk):
            raw_idf = math.log(n - df + 0.5) - math.log(df + 0.5)
            idf = raw_idf if raw_idf >= 0 else BM25_EPSILON * avg_idf
            weights[tid] = idf * q_counts[term]
    return weights


def _fetch_postings(db: sqlite3.Connection, tids: list[int]) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    for i in range(0, len(tids), _CHUNK):
        chunk = tids[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        out.extend(db.execute(f"SELECT tid, doc_id, tf FROM postings WHERE tid IN ({marks})", chunk))
    return out


class LexicalIndex:
    """SQLite 기반 지속 BM25 + 중심성 색인. `Searcher`가 변경 없는 콜드 스타트에서 쓴다."""

    def __init__(self, vault: Vault, idx: graph.Index, state: dict, rel_order: dict[str, int]):
        self.vault = vault
        self.idx = idx
        self.path = vault.root / ".osk" / "search-lexical.sqlite3"
        self.corpus_size: int = state["corpus_size"]
        self.total_len: int = state["total_len"]
        self.avgdl: float = self.total_len / self.corpus_size if self.corpus_size else 0.0
        self.avg_idf: float = state["avg_idf"]
        self.top_log_d: float = state["top_log_d"]
        self.broken: dict[str, str] = state["broken"]
        self._rel_order = rel_order
        self._lock = threading.Lock()
        self._scoring_meta: dict[int, tuple] | None = None
        self._paths_cache: list[tuple[str, Path, SimpleNamespace]] | None = None

    @classmethod
    def open(cls, vault: Vault, idx: graph.Index) -> LexicalIndex | None:
        if not isinstance(idx, graph.Index) or not idx.complete:
            return None
        path = vault.root / ".osk" / "search-lexical.sqlite3"
        rows = _stat_rows(vault, idx)
        state = _sync_with_recovery(vault, idx, path, rows)
        if state is None:
            return None
        rel_order = {r[0]: i for i, r in enumerate(rows)}
        return cls(vault, idx, state, rel_order)

    def _load_scoring_meta(self, db: sqlite3.Connection) -> dict[int, tuple]:
        with self._lock:
            if self._scoring_meta is None:
                self._scoring_meta = {
                    row[0]: row[1:]
                    for row in db.execute(
                        "SELECT doc_id, rel, stem, scope, is_hub, stamp, doc_len, centrality_d "
                        "FROM files WHERE in_corpus = 1"
                    )
                }
            return self._scoring_meta

    def _candidate_meta(self, db: sqlite3.Connection, doc_ids: set[int]) -> dict[int, tuple]:
        if self._scoring_meta is not None or len(doc_ids) > 400:
            return self._load_scoring_meta(db)
        out: dict[int, tuple] = {}
        ids = list(doc_ids)
        for i in range(0, len(ids), _CHUNK):
            chunk = ids[i:i + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for row in db.execute(
                f"SELECT doc_id, rel, stem, scope, is_hub, stamp, doc_len, centrality_d "
                f"FROM files WHERE doc_id IN ({marks})",
                chunk,
            ):
                out[row[0]] = row[1:]
        return out

    def load_paths(self) -> list[tuple[str, Path, SimpleNamespace]]:
        """`VectorIndex` 및 외부 호출자용 `(stem, path, node_proxy)` 목록을 필요할 때만 적재한다."""
        with self._lock:
            if self._paths_cache is None:
                with closing(_open_ro(self.path)) as db:
                    rows = list(db.execute(
                        "SELECT rel, stem, node_id, summary, updated, vec_preview "
                        "FROM files WHERE in_corpus = 1"
                    ))
                rows.sort(key=lambda r: self._rel_order.get(r[0], 10**9))
                self._paths_cache = [
                    (stem, self.vault.root / rel, SimpleNamespace(
                        id=nid, meta={"summary": summary, "updated": updated}, body=vec_preview
                    ))
                    for rel, stem, nid, summary, updated, vec_preview in rows
                ]
            return self._paths_cache

    def _fetch_hits_by_ids(self, db: sqlite3.Connection, doc_ids: list[int]) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for i in range(0, len(doc_ids), _CHUNK):
            chunk = doc_ids[i:i + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for did, rel, stem, nid, summary, updated in db.execute(
                f"SELECT doc_id, rel, stem, node_id, summary, updated FROM files WHERE doc_id IN ({marks})",
                chunk,
            ):
                out[did] = {"summary": summary, "title": stem, "path": rel, "id": nid, "updated": updated}
        return out

    def fetch_hits_by_stems(self, stems: list[str]) -> dict[str, dict]:
        if not stems:
            return {}
        out: dict[str, dict] = {}
        with closing(_open_ro(self.path)) as db:
            for i in range(0, len(stems), _CHUNK):
                chunk = stems[i:i + _CHUNK]
                marks = ",".join("?" * len(chunk))
                for rel, stem, nid, summary, updated in db.execute(
                    f"SELECT rel, stem, node_id, summary, updated FROM files "
                    f"WHERE in_corpus = 1 AND stem IN ({marks})",
                    chunk,
                ):
                    out[stem] = {"summary": summary, "title": stem, "path": rel, "id": nid, "updated": updated}
        return out

    def _rank_candidates(
        self,
        raw_scores: dict[int, float],
        meta: dict[int, tuple],
        query_strip: str,
        title_cf: str,
        local: dict | None,
        weights: tuple[float, float, float, float, float],
        now: float,
    ) -> list[tuple[float, float, int, str]]:
        w_recent, half_life, w_central, w_scope, w_primary = weights
        scopes = set((local or {}).get("scopes") or ())
        primary = (local or {}).get("primary")
        top = self.top_log_d
        adjusted = []
        for did, score in raw_scores.items():
            info = meta.get(did)
            if info is None:
                continue
            rel, stem, sc, hub, doc_stamp, _dlen, cent_d = info
            c_boost = w_central * math.log1p(cent_d) / top if top and not hub else 0.0
            r_boost = w_recent * 0.5 ** (max(0.0, now - doc_stamp) / half_life) if doc_stamp is not None else 0.0
            l_boost = w_primary if sc and sc == primary else w_scope if sc in scopes else 0.0
            factor = 1.0 + c_boost + r_boost + l_boost
            adj = score * factor if score >= 0 else score / factor
            adjusted.append((adj, factor, did, stem, self._rel_order.get(rel, 10**9)))
        adjusted.sort(key=lambda x: (
            x[3] != query_strip, x[3].casefold() != title_cf, -x[0], -x[1], x[4]
        ))
        return [(a, f, did, stem) for a, f, did, stem, _ in adjusted]

    def search_ranked(
        self,
        query: str,
        q: list[str],
        k: int,
        local: dict | None,
        weights: tuple[float, float, float, float, float],
        now: float,
    ) -> tuple[list[tuple[float, float, int, str]], dict[int, dict]]:
        if self.corpus_size == 0:
            return [], {}
        query_strip = query.strip()
        title_cf = query_strip.casefold()
        q_counts = Counter(q)
        with closing(_open_ro(self.path)) as db:
            term_weights = _fetch_query_weights(db, q_counts, self.corpus_size, self.avg_idf)
            postings = _fetch_postings(db, list(term_weights)) if term_weights else []
            cand_ids = {did for _, did, _ in postings}
            if title_cf:
                for (did,) in db.execute(
                    "SELECT doc_id FROM files WHERE in_corpus = 1 AND stem_cf = ?", (title_cf,)
                ):
                    cand_ids.add(did)
            if not cand_ids:
                return [], {}
            meta = self._candidate_meta(db, cand_ids)
            raw_scores = {did: 0.0 for did in cand_ids}
            if self.avgdl > 0.0:
                k1, b, inv_avgdl = BM25_K1, BM25_B, 1.0 / self.avgdl
                k1_1 = k1 + 1.0
                base_c = k1 * (1.0 - b)
                slope_c = k1 * b * inv_avgdl
                for tid, did, tf in postings:
                    info = meta.get(did)
                    if info is not None:
                        w = term_weights[tid]
                        raw_scores[did] += w * (tf * k1_1 / (tf + base_c + slope_c * info[5]))
            ranked = self._rank_candidates(raw_scores, meta, query_strip, title_cf, local, weights, now)
            top_ids = [did for _, _, did, _ in ranked[:k]] if k > 0 else []
            hits = self._fetch_hits_by_ids(db, top_ids) if top_ids else {}
            return ranked, hits
