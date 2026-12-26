"""osk.search_lexical — 로컬 지속 어휘 색인(`.osk/search-lexical.sqlite3`, #454).

목적: 콜드 스타트 `search`의 전수 파싱·BM25 재구축 비용을 없앤다. 파일은 여전히
정본이고 이 SQLite는 언제든 지우고 다시 지을 수 있는 로컬 파생 캐시다(`search_vectors`와
같은 규율). 변경 없는 파일은 열지 않고 `(상대경로, mtime_ns, 크기, 링크 대상)` 차분으로
통과하며, 바뀐 파일만 다시 파싱해 역색인·DF·중심성(`D(v)`)을 증분 갱신한다.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import threading
import time
from types import SimpleNamespace
from typing import NamedTuple
import uuid

from . import contract, core, graph, person_review, placement, prose, roots, search_vectors, topology
from ._portalock import lock_exclusive, lock_rw, unlock, unlock_rw
from .core import ID_RE, TS_FMT, posix_rel
from .vault import Vault
from .naming import nfc

LOG = logging.getLogger(__name__)
SCHEMA_VERSION = "5"  # NFC tokens and stem_cf, including existing NFD files
BM25_K1, BM25_B, BM25_EPSILON = 1.5, 0.75, 0.25
EXCL = ("workbench-transit", "governance")
_CHUNK = 500
_CORRUPT_CODES = {11, 26}  # SQLITE_CORRUPT, SQLITE_NOTADB
_MAX_SQLITE_INT = (1 << 63) - 1
_TF_PAIR = struct.Struct("<QQ")
_URL_RE = re.compile(r"^https?://")
_ID_RE = re.compile(ID_RE)
_WORD_RE = re.compile(r"[^\w가-힣]+")
_ASCII_RE = re.compile(r"^[a-z0-9_]+$")

_REQ_META_KEYS = (
    "schema_version", "db_id", "generation", "corpus_size", "total_len",
    "avg_idf", "top_log_d", "centrality_ready", "last_sync_ns",
)
_REQ_COLUMNS = {
    "meta": {"key", "value"},
    "files": {
        "doc_id", "rel", "first_rel", "stem", "stem_cf", "kind0", "scope", "is_hub",
        "mtime_ns", "size", "target", "stat_sig", "sealed", "ok", "broken_err", "node_id",
        "summary", "updated", "stamp", "vec_preview", "doc_len", "refs_json",
        "in_corpus", "centrality_d", "tfs",
    },
    "terms": {"tid", "term", "df"},
    "postings": {"tid", "doc_id", "tf"},
}

_DDL_STMTS = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS files ("
    "doc_id INTEGER PRIMARY KEY AUTOINCREMENT, rel TEXT UNIQUE NOT NULL, "
    "first_rel TEXT NOT NULL, stem TEXT NOT NULL, stem_cf TEXT NOT NULL, "
    "kind0 TEXT NOT NULL, scope TEXT, is_hub INTEGER NOT NULL, "
    "mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, target TEXT NOT NULL, "
    "stat_sig TEXT NOT NULL, sealed INTEGER NOT NULL, ok INTEGER NOT NULL, broken_err TEXT, node_id TEXT, "
    "summary TEXT NOT NULL, updated TEXT NOT NULL, stamp REAL, vec_preview TEXT NOT NULL, "
    "doc_len INTEGER NOT NULL, refs_json TEXT NOT NULL, in_corpus INTEGER NOT NULL, "
    "centrality_d REAL NOT NULL DEFAULT 0.0, tfs BLOB NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_files_stem_cf ON files(stem_cf)",
    "CREATE INDEX IF NOT EXISTS idx_files_in_corpus ON files(in_corpus)",
    "CREATE TABLE IF NOT EXISTS terms (tid INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT UNIQUE NOT NULL, df INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS postings (tid INTEGER NOT NULL, doc_id INTEGER NOT NULL, tf INTEGER NOT NULL, PRIMARY KEY (tid, doc_id)) WITHOUT ROWID",
)


class _CorruptIndexError(ValueError):
    """Schema mismatch, missing table/meta key, invalid invariant, or corrupt BLOB."""


class _ExistingRow(NamedTuple):
    doc_id: int
    first_rel: str
    mtime_ns: int
    size: int
    target: str
    stat_sig: str
    kind0: str
    scope: str | None
    is_hub: int
    sealed: int
    ok: int
    stem: str
    node_id: str | None
    refs_json: str
    in_corpus: int
    tfs: bytes


def stamp(updated) -> float | None:
    """frontmatter `updated`(KST)의 epoch 초. 읽을 수 없으면 None — 최신성을 얹지 않는다."""
    try:
        return datetime.strptime(str(updated), TS_FMT).replace(tzinfo=core.KST).timestamp()
    except ValueError:
        return None


def index_body(body: str) -> str:
    """어휘 검색 색인 본문 — 끝 관측 절(`# 관측`)을 뺀 주장 본문(#491). 이행 전 제목
    `## 근거`의 절은 관측 절이 아니다 — 옛 형식으로 남은 동안에는 본문으로 색인된다(Mechanism §4-1 1항)."""
    return prose.split_observations(body)[0]


def tokenize(text: str) -> list[str]:
    """어휘 검색 토크나이저 — 영문·숫자 단어와 한글 문자 bigram."""
    cleaned = _WORD_RE.sub(" ", nfc(text).lower())
    toks = []
    for w in cleaned.split():
        if _ASCII_RE.match(w):
            toks.append(w)
        else:
            toks += [w[i:i + 2] for i in range(len(w) - 1)] or [w]
    return toks


def document_tokens(kind: tuple, title: str, summary, body_text: str) -> list[str]:
    facet = kind[1] if kind[0] == "person" and len(kind) > 1 else ""
    if facet in person_review.PROFILES:
        return tokenize(f"{title} {summary}")
    # A date-titled journal entry may only name its collection in the folder.
    return tokenize(f"{title} {summary} {body_text} {facet or ''}")


def is_corrupt_error(exc: BaseException) -> bool:
    """물리 SQLite 손상 또는 색인 무결성 위반인지 판정한다(미초기화 `no such table`은 제외)."""
    if isinstance(exc, _CorruptIndexError):
        return True
    if not isinstance(exc, sqlite3.Error):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in _CORRUPT_CODES:
        return True
    msg = str(exc).lower()
    return "not a database" in msg or "malformed" in msg


def _rebuild_marker(path: Path) -> Path:
    return path.with_name(path.name + ".rebuild")


def _cleanup_sidecars(path: Path, *, strict: bool = False) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        p = path.with_name(path.name + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                if strict:
                    raise


def _tighten_db_mode(path: Path) -> None:
    """POSIX에서 기존 DB 및 SQLite 부속 파일의 권한을 0600으로 좁힌다(읽기 전용 FS는 조용히 넘긴다)."""
    if os.name == "nt":
        return
    for target in (path, *(path.with_name(path.name + s) for s in ("-journal", "-wal", "-shm"))):
        try:
            if target.exists() and not target.is_symlink() and (target.stat().st_mode & 0o077):
                os.chmod(target, 0o600)
        except OSError:
            pass


def _ensure_private_db_mode(path: Path) -> None:
    """POSIX에서 색인 DB를 sqlite3.connect 전에 0600으로 선점 생성하고 기존 DB·부속 파일 권한도 0600으로 고정한다."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    for target in (path, *(path.with_name(path.name + s) for s in ("-journal", "-wal", "-shm"))):
        if target.exists() and not target.is_symlink():
            os.chmod(target, 0o600)


def _read_rebuild_marker(path: Path) -> str | None:
    marker = _rebuild_marker(path)
    try:
        return marker.read_text(encoding="utf-8") if marker.is_file() else None
    except OSError:
        return None


@contextmanager
def _lexical_lock(vault: Vault, blocking: bool = True):
    """색인 쓰기와 손상 복구를 직렬화하는 프로세스 간 잠금."""
    lock_path = core.local_lock_path("osk-search-lexical.lock", vault.root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as f:
        lock_exclusive(f, blocking=blocking)
        try:
            yield
        finally:
            unlock(f)


@contextmanager
def _io_lock(vault: Vault, *, exclusive: bool = False, blocking: bool = True):
    """물리 DB 교체 시 활성 reader/writer를 배제하는 공유(reader)·배타(물리 교체) 잠금."""
    lock_path = core.local_lock_path("osk-search-lexical-io.lock", vault.root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as f:
        lock_rw(f, exclusive=exclusive, blocking=blocking)
        try:
            yield
        finally:
            unlock_rw(f)


@contextmanager
def _read_tx(vault: Vault, path: Path):
    """공유 I/O 잠금 + 단일 명시적 읽기 트랜잭션 — 세대 혼합과 물리 교체 중 sidecar 경합을 함께 막는다."""
    with _io_lock(vault, exclusive=False):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5, isolation_level=None)) as db:
            db.execute("BEGIN")
            try:
                yield db
            finally:
                if db.in_transaction:
                    db.execute("ROLLBACK")


def _entry_sort_key(vault: Vault, rel: str) -> tuple[int, Path]:
    """`placement.iter_nodes`의 `(base_order, Path)` 정렬 순서를 OS별 `Path` 비교와 일치시킨다."""
    head = rel.partition("/")[0]
    order = (vault.domain, vault.person, vault.scope, "_governance")
    rank = order.index(head) if head in order else len(order)
    return rank, Path(rel)


def _pack_tfs(pairs: list[tuple[int, int]]) -> bytes:
    if not pairs:
        return b""
    out = bytearray(len(pairs) * _TF_PAIR.size)
    offset = 0
    for tid, tf in pairs:
        if not (0 < tid <= _MAX_SQLITE_INT and 0 < tf <= _MAX_SQLITE_INT):
            raise _CorruptIndexError("out-of-range tid or tf in postings pack")
        _TF_PAIR.pack_into(out, offset, tid, tf)
        offset += _TF_PAIR.size
    return bytes(out)


def _unpack_tfs(blob: bytes) -> list[tuple[int, int]]:
    if not blob:
        return []
    if not isinstance(blob, (bytes, bytearray, memoryview)) or len(blob) % _TF_PAIR.size != 0:
        raise _CorruptIndexError("truncated or invalid tfs blob")
    pairs = list(_TF_PAIR.iter_unpack(blob))
    for tid, tf in pairs:
        if not (0 < tid <= _MAX_SQLITE_INT and 0 < tf <= _MAX_SQLITE_INT):
            raise _CorruptIndexError("out-of-range tid or tf in tfs blob")
    return pairs


def _is_pos_int(val, hi: int = _MAX_SQLITE_INT) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 0 < val <= hi


def _iter_blob_tids(blob: bytes):
    """문서 내 첫 출현 순서를 유지하며 `tfs` BLOB의 `tid`를 낸다(쌍 정렬·`tf` 범위 함께 검증)."""
    if not blob:
        return ()
    if not isinstance(blob, (bytes, bytearray, memoryview)) or len(blob) % _TF_PAIR.size != 0:
        raise _CorruptIndexError("truncated or invalid tfs blob")
    if sys.byteorder == "little":
        mv = memoryview(blob).cast("Q")
        tfs = mv[1::2]
        if min(tfs) <= 0 or max(tfs) > _MAX_SQLITE_INT:
            raise _CorruptIndexError("out-of-range tf in tfs blob")
        return mv[::2]
    pairs = _unpack_tfs(blob)
    return (tid for tid, _tf in pairs)


def _extract_refs(node: contract.Node, is_hub: bool, kind0: str, obs_start: int | None = None) -> list[list[str]]:
    if is_hub or kind0 in EXCL:
        return []
    refs = {("derived-from", t) for t in node.edges("derived-from") if not placement.is_record_ref(t)}
    refs |= {("Link", t) for t in node.wikilinks(obs_start)}
    return [[rel_t, target] for rel_t, target in sorted(refs)]


def _broken_entry(vault: Vault, p: Path, exc: Exception, transient: bool) -> dict:
    return {
        "ok": 0, "transient": transient, "broken_err": f"{p.relative_to(vault.root)}: {exc}",
        "node_id": None, "summary": "", "updated": "", "stamp": None,
        "vec_preview": "", "doc_len": 0, "refs_json": "[]", "tf_map": {},
    }


def _parse_entry(vault: Vault, idx: graph.Index, p: Path, kind: tuple, is_hub: bool) -> dict:
    stem = p.stem
    try:
        n = idx.node(p)
    except OSError as exc:
        return _broken_entry(vault, p, exc, transient=True)
    except ValueError as exc:
        return _broken_entry(vault, p, exc, transient=False)
    raw_sum = n.meta.get("summary", "")
    summary = str(raw_sum)
    updated = str(n.meta.get("updated", ""))
    doc_stamp = None if is_hub else stamp(n.meta.get("updated"))
    if kind[0] in EXCL:
        refs, vec_preview, tf_map, doc_len = [], "", {}, 0
    else:
        span = prose.evidence_span(n.body)
        obs_start = span[0] if span else None
        body_text = n.body if obs_start is None else n.body[:obs_start]
        vec_preview = search_vectors.doc_preview(raw_sum, n.body)
        refs = _extract_refs(n, is_hub, kind[0], obs_start)
        toks = document_tokens(kind, stem, raw_sum, body_text)
        tf_map, doc_len = dict(Counter(toks)), len(toks)
    return {
        "ok": 1, "transient": False, "broken_err": None, "node_id": n.id,
        "summary": summary, "updated": updated, "stamp": doc_stamp,
        "vec_preview": vec_preview, "doc_len": doc_len,
        "refs_json": json.dumps(refs, ensure_ascii=False, separators=(",", ":")),
        "tf_map": tf_map,
    }


def _stat_rows(vault: Vault, idx: graph.Index) -> tuple[list[tuple], list[tuple]]:
    """`(rows, stat_failed)` 반환. 문자열 슬라이스로 25k 노드에서 `Path.relative_to` 할당을 피한다."""
    prefix = str(vault.root)
    if not prefix.endswith(("/", "\\")):
        prefix += "\\" if "\\" in prefix else "/"
    plen = len(prefix)
    failed: list[tuple[Path, tuple, str]] = []
    out = []
    hidden = person_review.review_only(vault, idx)
    for p, kind, mtime_ns, size, target, stat_sig in idx.stat_entries(failed):
        if kind[0] == "person":
            if p in hidden:
                continue
            # Earlier indexes could include the body of a User Profile note.
            stat_sig += ":profile-v7" if kind == ("person", person_review.PROFILE) else ":person-v7"
        raw_p = str(p)
        rel = raw_p[plen:].replace("\\", "/") if raw_p.startswith(prefix) else posix_rel(p, vault.root)
        sep = rel.rfind("/")
        name = rel[sep + 1:] if sep >= 0 else rel
        stem = name[:-3] if name.lower().endswith(".md") else p.stem
        prev_sep = rel.rfind("/", 0, sep) if sep > 0 else -1
        parent = rel[prev_sep + 1:sep] if sep > 0 else ""
        scope = kind[1] if kind[0] == "scope" and len(kind) > 1 else None
        out.append((rel, p, stem, kind, kind[0], scope, 1 if parent == stem else 0, mtime_ns, size, target, stat_sig))
    return out, failed


def _read_meta(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT key, value FROM meta"))


def _schema_ok(db: sqlite3.Connection) -> bool:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(_REQ_COLUMNS).issubset(tables):
        return False
    for tbl, req_cols in _REQ_COLUMNS.items():
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({tbl})")}
        if not req_cols.issubset(cols):
            return False
    return True


def _parse_meta_state(meta: dict[str, str]) -> dict:
    if meta.get("schema_version") != SCHEMA_VERSION or meta.get("centrality_ready") != "1":
        raise _CorruptIndexError("schema version or centrality_ready mismatch")
    if any(k not in meta for k in _REQ_META_KEYS) or not meta["db_id"]:
        raise _CorruptIndexError("missing required meta key")
    try:
        db_id = meta["db_id"]
        gen = int(meta["generation"])
        n = int(meta["corpus_size"])
        total_len = int(meta["total_len"])
        avg_idf = float(meta["avg_idf"])
        top_log_d = float(meta["top_log_d"])
        last_sync_ns = int(meta["last_sync_ns"])
    except (ValueError, TypeError) as exc:
        raise _CorruptIndexError(f"invalid meta value: {exc}") from exc
    if (gen < 1 or n < 0 or total_len < 0 or last_sync_ns < 0
            or not math.isfinite(avg_idf) or not math.isfinite(top_log_d) or top_log_d < 0.0):
        raise _CorruptIndexError("out-of-range meta invariant")
    return {
        "db_id": db_id, "generation": gen, "token": (db_id, gen),
        "corpus_size": n, "total_len": total_len,
        "avg_idf": avg_idf, "top_log_d": top_log_d, "last_sync_ns": last_sync_ns,
    }


def _read_verified_meta(db: sqlite3.Connection) -> dict:
    try:
        return _parse_meta_state(_read_meta(db))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower() or "no such column" in str(exc).lower():
            raise _CorruptIndexError(str(exc)) from exc
        raise


def _logical_invariants_ok(db: sqlite3.Connection, n: int) -> bool:
    if db.execute(
        "SELECT 1 FROM terms WHERE typeof(df) != 'integer' OR df <= 0 OR df > ? LIMIT 1", (n,)
    ).fetchone():
        return False
    if db.execute(
        "SELECT 1 FROM postings WHERE typeof(tf) != 'integer' OR tf <= 0 LIMIT 1"
    ).fetchone():
        return False
    actual_n = db.execute("SELECT COUNT(*) FROM files WHERE in_corpus = 1").fetchone()[0]
    return int(actual_n) == n


def _load_broken(db: sqlite3.Connection) -> dict[str, str]:
    broken: dict[str, str] = {}
    for stem, err in db.execute("SELECT stem, broken_err FROM files WHERE ok = 0 ORDER BY rel"):
        if err:
            broken[stem] = f"{broken[stem]}; {err}" if stem in broken else err
    return broken


def _try_clean_load(vault: Vault, path: Path, rows: list[tuple], now_ns: int, margin_ns: int) -> dict | None:
    """변경·미봉인·시계 역행·재구축 표식이 없을 때 쓰기 잠금 없이 순수 읽기 전용으로 확인한다."""
    if not path.is_file() or _rebuild_marker(path).exists():
        return None
    with _read_tx(vault, path) as db:
        if not _schema_ok(db):
            return None
        state = _parse_meta_state(_read_meta(db))
        if now_ns < state["last_sync_ns"]:
            return None
        cached = {
            rel: (mt, sz, tgt, sig, k0, sc, hub, sealed)
            for rel, mt, sz, tgt, sig, k0, sc, hub, sealed in db.execute(
                "SELECT rel, mtime_ns, size, target, stat_sig, kind0, scope, is_hub, sealed FROM files"
            )
        }
        if len(cached) != len(rows):
            return None
        cutoff = now_ns - margin_ns
        for rel, _p, _stem, _kind, k0, sc, hub, mt, sz, tgt, sig in rows:
            if mt >= cutoff or cached.get(rel) != (mt, sz, tgt, sig, k0, sc, hub, 1):
                return None
        state["broken"] = _load_broken(db)
        _tighten_db_mode(path)
        return state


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


def _compute_avg_idf(vault: Vault, db: sqlite3.Connection, n: int) -> float:
    """`BM25Okapi._calc_idf`와 동일한 corpus·토큰 첫 출현 순서로 binary64 평균 IDF를 누적한다."""
    if n <= 0:
        return 0.0
    df_of = dict(db.execute("SELECT tid, df FROM terms WHERE df > 0"))
    if not df_of:
        return 0.0
    for tid, df in df_of.items():
        if not (_is_pos_int(tid) and _is_pos_int(df, n)):
            raise _CorruptIndexError(f"term (tid={tid!r}, df={df!r}) invalid for corpus_size {n}")
    doc_blobs = list(db.execute("SELECT first_rel, tfs FROM files WHERE in_corpus = 1"))
    doc_blobs.sort(key=lambda r: _entry_sort_key(vault, r[0]))
    seen: set[int] = set()
    idf_sum = 0.0
    for _first_rel, blob in doc_blobs:
        for tid in _iter_blob_tids(blob):
            df = df_of.get(tid)
            if df is None:
                raise _CorruptIndexError(f"dangling or out-of-range tid={tid!r} in files.tfs")
            if tid not in seen:
                seen.add(tid)
                idf_sum += math.log(n - df + 0.5) - math.log(df + 0.5)
    if len(seen) != len(df_of):
        raise _CorruptIndexError("terms/files.tfs vocabulary mismatch")
    return idf_sum / len(seen)


def _resolve_path_ref(vault: Vault, target: str, all_by_rel: dict[str, str], live_by_stem) -> str | None:
    def candidates(name):
        return (vault.root / rel for rel, _ in live_by_stem.get(nfc(name), ()))

    for cand in graph.link_paths(vault, target, candidates):
        rel = posix_rel(cand, vault.root)
        k0 = all_by_rel.get(rel)
        if k0 is None and cand.exists():
            k = placement.space_of(vault, cand)
            k0 = k[0] if placement.is_node_home(k) else ""
        if k0:
            return None if k0 in EXCL else cand.stem
    return None


def _resolve_ref_target(
    vault: Vault,
    target: str,
    live_by_stem: dict[str, list[tuple[str, str]]],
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
        return _resolve_path_ref(vault, target, all_by_rel, live_by_stem)
    matches = live_by_stem.get(nfc(target))
    return Path(matches[0][0]).stem if matches and len(matches) == 1 and matches[0][1] not in EXCL else None


def _build_centrality_maps(rows: list[tuple]) -> tuple[dict, dict, set, dict]:
    live_by_stem: dict[str, list[tuple[str, str]]] = {}
    by_id: dict[str, tuple[str, str]] = {}
    dup_ids: set[str] = set()
    all_by_rel: dict[str, str] = {}
    for _did, rel, stem, k0, _hub, ok, nid, _refs, _inc, _old_d in rows:
        all_by_rel[rel] = k0
        if not ok:
            continue
        live_by_stem.setdefault(nfc(stem), []).append((rel, k0))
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
    existing: dict[str, _ExistingRow],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> None:
    if not removed_rels:
        return
    for rel in removed_rels:
        old = existing[rel]
        for tid, _tf in _unpack_tfs(old.tfs):
            deletes.append((tid, old.doc_id))
            df_delta[tid] = df_delta.get(tid, 0) - 1
    for i in range(0, len(removed_rels), _CHUNK):
        chunk = removed_rels[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        db.execute(f"DELETE FROM files WHERE rel IN ({marks})", chunk)


def _sync_plan(
    rows: list[tuple],
    existing: dict[str, _ExistingRow],
    now_ns: int,
    margin_ns: int,
    clock_rollback: bool,
) -> tuple[list[str], dict[str, tuple]]:
    current_rels = {r[0] for r in rows}
    removed = [rel for rel in existing if rel not in current_rels]
    dirty: dict[str, tuple] = {}
    cutoff = now_ns - margin_ns
    for r in rows:
        rel, _p, _stem, _kind, k0, sc, hub, mt, sz, tgt, sig = r
        old = existing.get(rel)
        if (clock_rollback or mt >= cutoff or old is None or old.sealed != 1
                or (old.mtime_ns, old.size, old.target, old.stat_sig, old.kind0, old.scope, old.is_hub)
                != (mt, sz, tgt, sig, k0, sc, hub)):
            dirty[rel] = r
    return removed, dirty


def _update_row_parsed(db: sqlite3.Connection, did: int, r: tuple, p: dict, sealed: int) -> None:
    _rel, _path, stem, _kind, k0, sc, hub, mt, sz, tgt, sig = r
    db.execute(
        "UPDATE files SET stem=?,stem_cf=?,kind0=?,scope=?,is_hub=?,mtime_ns=?,size=?,"
        "target=?,stat_sig=?,sealed=?,ok=?,broken_err=?,node_id=?,summary=?,updated=?,stamp=?,"
        "vec_preview=?,doc_len=?,refs_json=? WHERE doc_id=?",
        (stem, nfc(stem).casefold(), k0, sc, hub, mt, sz, tgt, sig, sealed,
         p["ok"], p["broken_err"], p["node_id"], p["summary"], p["updated"],
         p["stamp"], p["vec_preview"], p["doc_len"], p["refs_json"], did),
    )


def _upsert_dirty_rows(
    vault: Vault,
    idx: graph.Index,
    db: sqlite3.Connection,
    dirty: dict[str, tuple],
    existing: dict[str, _ExistingRow],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
) -> tuple[dict[str, tuple[int, dict]], bool]:
    changed_meta: dict[str, tuple[int, dict]] = {}
    c_dirty = False
    cutoff = now_ns - margin_ns
    for rel, r in dirty.items():
        _rel, path, stem, kind, k0, sc, hub, mt, sz, tgt, sig = r
        if rel not in parsed_cache:
            parsed_cache[rel] = _parse_entry(vault, idx, path, kind, bool(hub))
        p = parsed_cache[rel]
        sealed = 0 if (p["transient"] or mt >= cutoff) else 1
        old = existing.get(rel)
        if old is None:
            cur = db.execute(
                "INSERT INTO files(rel,first_rel,stem,stem_cf,kind0,scope,is_hub,mtime_ns,size,"
                "target,stat_sig,sealed,ok,broken_err,node_id,summary,updated,stamp,vec_preview,doc_len,"
                "refs_json,in_corpus,centrality_d,tfs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0.0,?)",
                (rel, rel, stem, nfc(stem).casefold(), k0, sc, hub, mt, sz, tgt, sig, sealed,
                 p["ok"], p["broken_err"], p["node_id"], p["summary"], p["updated"],
                 p["stamp"], p["vec_preview"], p["doc_len"], p["refs_json"], b""),
            )
            did, c_dirty = int(cur.lastrowid), True
        else:
            did = old.doc_id
            if (old.ok, old.stem, old.kind0, old.is_hub, old.node_id, old.refs_json) != (
                p["ok"], stem, k0, hub, p["node_id"], p["refs_json"]
            ):
                c_dirty = True
            _update_row_parsed(db, did, r, p, sealed)
        changed_meta[rel] = (did, p)
    return changed_meta, c_dirty


def _corpus_winners(
    rows: list[tuple],
    existing: dict[str, _ExistingRow],
    changed_meta: dict[str, tuple[int, dict]],
) -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    """`winner`(마지막 정상 파일)와 `first_rel`(첫 정상 파일 — Python dict 삽입 순번)을 별도 계산한다."""
    winner: dict[str, str] = {}
    first_rel: dict[str, str] = {}
    ok_of: dict[str, int] = {}
    for r in rows:
        rel, stem = r[0], r[2]
        ok = changed_meta[rel][1]["ok"] if rel in changed_meta else existing[rel].ok
        ok_of[rel] = ok
        if ok:
            first_rel.setdefault(stem, rel)
            winner[stem] = rel
    return winner, first_rel, ok_of


def _resolve_promoted_winners(
    vault: Vault,
    idx: graph.Index,
    db: sqlite3.Connection,
    rows: list[tuple],
    existing: dict[str, _ExistingRow],
    changed_meta: dict[str, tuple[int, dict]],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
) -> tuple[dict[str, str], dict[str, str], dict[str, int], bool]:
    """동명 문서 승격 중 다시 읽은 파일이 일시/영구 실패하면 `ok=0`·`sealed=0`을 반영해 승자를 재계산한다."""
    row_by_rel = {r[0]: r for r in rows}
    cutoff = now_ns - margin_ns
    c_dirty = False
    while True:
        winner, first_rel, ok_of = _corpus_winners(rows, existing, changed_meta)
        demoted = False
        for rel in winner.values():
            r = row_by_rel[rel]
            old = existing.get(rel)
            if r[4] in EXCL or (rel not in changed_meta and old is not None and old.in_corpus == 1):
                continue
            parsed = parsed_cache.get(rel) or _parse_entry(vault, idx, r[1], r[3], bool(r[6]))
            parsed_cache[rel] = parsed
            if not parsed["ok"]:
                did = changed_meta[rel][0] if rel in changed_meta else old.doc_id
                sealed = 0 if (parsed["transient"] or r[7] >= cutoff) else 1
                _update_row_parsed(db, did, r, parsed, sealed)
                changed_meta[rel] = (did, parsed)
                c_dirty, demoted = True, True
        if not demoted:
            return winner, first_rel, ok_of, c_dirty


def _drop_old_postings(
    old_tfs: bytes,
    did: int,
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> None:
    for tid, _tf in _unpack_tfs(old_tfs):
        deletes.append((tid, did))
        df_delta[tid] = df_delta.get(tid, 0) - 1


def _write_reindexed_postings(
    db: sqlite3.Connection,
    to_reindex: list[tuple[int, dict[str, int]]],
    inc_updates: list[tuple[int, bytes, int]],
    first_updates: list[tuple[str, int]],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
) -> bool:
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
    if first_updates:
        db.executemany("UPDATE files SET first_rel=? WHERE doc_id=?", first_updates)
    return bool(deletes or inserts or first_updates)


def _sync_corpus_postings(
    vault: Vault,
    idx: graph.Index,
    db: sqlite3.Connection,
    rows: list[tuple],
    existing: dict[str, _ExistingRow],
    changed_meta: dict[str, tuple[int, dict]],
    parsed_cache: dict[str, dict],
    deletes: list[tuple[int, int]],
    df_delta: dict[int, int],
    now_ns: int,
    margin_ns: int,
) -> tuple[bool, bool]:
    winner, first_rel_of, ok_of, c_dirty = _resolve_promoted_winners(
        vault, idx, db, rows, existing, changed_meta, parsed_cache, now_ns, margin_ns
    )
    to_reindex: list[tuple[int, dict[str, int]]] = []
    inc_updates: list[tuple[int, bytes, int]] = []
    first_updates: list[tuple[str, int]] = []
    for r in rows:
        rel, stem, k0 = r[0], r[2], r[4]
        new_inc = int(bool(ok_of[rel] and k0 not in EXCL and winner.get(stem) == rel))
        old = existing.get(rel)
        old_inc, old_tfs = (old.in_corpus, old.tfs) if old is not None else (0, b"")
        did = changed_meta[rel][0] if rel in changed_meta else old.doc_id
        new_first = first_rel_of.get(stem, rel) if new_inc else rel
        if (old.first_rel if old is not None else rel) != new_first:
            first_updates.append((new_first, did))
        c_dirty = c_dirty or (new_inc != old_inc)
        if rel not in changed_meta and new_inc == old_inc:
            continue
        _drop_old_postings(old_tfs, did, deletes, df_delta)
        if new_inc:
            to_reindex.append((did, parsed_cache[rel]["tf_map"]))
        else:
            inc_updates.append((0, b"", did))
    vocab_dirty = _write_reindexed_postings(db, to_reindex, inc_updates, first_updates, deletes, df_delta)
    return c_dirty, vocab_dirty


def _load_existing_tx(db: sqlite3.Connection) -> dict[str, _ExistingRow]:
    return {
        row[1]: _ExistingRow(row[0], *row[2:])
        for row in db.execute(
            "SELECT doc_id, rel, first_rel, mtime_ns, size, target, stat_sig, kind0, scope, is_hub, "
            "sealed, ok, stem, node_id, refs_json, in_corpus, tfs FROM files"
        )
    }


def _init_schema(db: sqlite3.Connection) -> None:
    for stmt in _DDL_STMTS:
        db.execute(stmt)


def _reset_schema(db: sqlite3.Connection) -> None:
    for tbl in ("postings", "terms", "files", "meta"):
        db.execute(f"DROP TABLE IF EXISTS {tbl}")
    _init_schema(db)


def _prepare_write_state(
    db: sqlite3.Connection, force_reset: bool,
) -> tuple[dict[str, _ExistingRow], dict | None, bool]:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if force_reset or not tables:
        _reset_schema(db) if tables else _init_schema(db)
        return {}, None, True
    if not _schema_ok(db):
        _reset_schema(db)
        return {}, None, True
    try:
        prev_state = _parse_meta_state(_read_meta(db))
    except _CorruptIndexError:
        _reset_schema(db)
        return {}, None, True
    return _load_existing_tx(db), prev_state, False


def _sync_write(
    vault: Vault,
    idx: graph.Index,
    path: Path,
    rows: list[tuple],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
    *,
    force_reset: bool = False,
    use_io_lock: bool = True,
) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ensure_private_db_mode(path)
    lock_cm = _io_lock(vault, exclusive=False) if use_io_lock else nullcontext()
    with lock_cm:
        state = _sync_write_tx(vault, idx, path, rows, parsed_cache, now_ns, margin_ns, force_reset=force_reset)
    _tighten_db_mode(path)
    return state


def _sync_write_tx(
    vault: Vault,
    idx: graph.Index,
    path: Path,
    rows: list[tuple],
    parsed_cache: dict[str, dict],
    now_ns: int,
    margin_ns: int,
    *,
    force_reset: bool = False,
) -> dict:
    with closing(sqlite3.connect(path, timeout=5.0, isolation_level=None)) as db:
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            existing, prev_state, fresh = _prepare_write_state(db, force_reset)
            clock_rollback = prev_state is not None and now_ns < prev_state["last_sync_ns"]
            removed, dirty = _sync_plan(rows, existing, now_ns, margin_ns, clock_rollback)
            deletes: list[tuple[int, int]] = []
            df_delta: dict[int, int] = {}
            _remove_files(db, removed, existing, deletes, df_delta)
            changed_meta, c_dirty = _upsert_dirty_rows(
                vault, idx, db, dirty, existing, parsed_cache, now_ns, margin_ns
            )
            p_c_dirty, vocab_dirty = _sync_corpus_postings(
                vault, idx, db, rows, existing, changed_meta, parsed_cache, deletes, df_delta, now_ns, margin_ns
            )
            c_dirty = c_dirty or p_c_dirty or bool(removed) or fresh
            n, total_len = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(doc_len), 0) FROM files WHERE in_corpus = 1"
            ).fetchone()
            need_idf = fresh or vocab_dirty or prev_state is None or int(n) != prev_state["corpus_size"]
            avg_idf = _compute_avg_idf(vault, db, n) if need_idf else prev_state["avg_idf"]
            top_log_d = _recompute_centrality(vault, db) if c_dirty else prev_state["top_log_d"]
            db_id = uuid.uuid4().hex if fresh or prev_state is None else prev_state["db_id"]
            gen = (prev_state["generation"] if prev_state is not None else 0) + 1
            db.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                [("schema_version", SCHEMA_VERSION), ("db_id", db_id), ("generation", str(gen)),
                 ("corpus_size", str(n)), ("total_len", str(total_len)),
                 ("avg_idf", repr(avg_idf)), ("top_log_d", repr(top_log_d)),
                 ("centrality_ready", "1"), ("last_sync_ns", str(now_ns))],
            )
            broken = _load_broken(db)
            db.execute("COMMIT")
            committed = True
            return {
                "db_id": db_id, "generation": gen, "token": (db_id, gen),
                "corpus_size": int(n), "total_len": int(total_len),
                "avg_idf": float(avg_idf), "top_log_d": float(top_log_d),
                "last_sync_ns": now_ns, "broken": broken,
            }
        finally:
            if not committed and db.in_transaction:
                db.execute("ROLLBACK")


def _rebuild_corrupt_replace(
    vault: Vault, idx: graph.Index, path: Path, rows: list[tuple],
    parsed_cache: dict[str, dict], now_ns: int, margin_ns: int,
) -> dict | None:
    """물리 손상 DB를 임시 파일에 완전히 구축한 뒤 배타 I/O 잠금 안에서 기존 sidecar를 먼저 정리하고 원자 교체한다."""
    tmp_db = path.with_name(f"{path.name}.rebuild-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        state = _sync_write(
            vault, idx, tmp_db, rows, parsed_cache, now_ns, margin_ns, force_reset=True, use_io_lock=False
        )
        try:
            with _io_lock(vault, exclusive=True, blocking=False):
                # 기존 hot journal/WAL을 먼저 엄격히 정리한 뒤 새 DB를 공개한다(SQLite §1.4).
                _cleanup_sidecars(path, strict=True)
                os.replace(tmp_db, path)
        except OSError:
            _mark_rebuild_needed(path)
            return None
        return state
    finally:
        if tmp_db.exists():
            try:
                tmp_db.unlink()
            except OSError:
                pass
        _cleanup_sidecars(tmp_db)


def _mark_rebuild_needed(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _rebuild_marker(path).write_text(uuid.uuid4().hex, encoding="utf-8")
    except OSError:
        pass


def _try_clean_load_safe(vault: Vault, path: Path, rows: list[tuple], now_ns: int, margin_ns: int) -> dict | None:
    try:
        return _try_clean_load(vault, path, rows, now_ns, margin_ns)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return None


def _consume_marker_if_unchanged(path: Path, seen_token: str | None) -> None:
    """이 동기화가 시작할 때 인수한 표식과 같은 토큰일 때만 지운다(동기화 중 새로 생긴 복구 요청 보존)."""
    if seen_token is not None and _read_rebuild_marker(path) == seen_token:
        try:
            _rebuild_marker(path).unlink(missing_ok=True)
        except OSError:
            pass


def _sync_write_locked(
    vault: Vault, idx: graph.Index, path: Path, rows: list[tuple], now_ns: int, margin_ns: int,
) -> dict | None:
    seen_marker = _read_rebuild_marker(path)
    force_reset = False
    if seen_marker is not None:
        force_reset = _db_needs_rebuild(vault, path) if path.is_file() else False
        if not force_reset:
            _consume_marker_if_unchanged(path, seen_marker)
            seen_marker = None
    if not force_reset:
        clean = _try_clean_load_safe(vault, path, rows, now_ns, margin_ns)
        if clean is not None:
            return clean
    parsed_cache: dict[str, dict] = {}
    try:
        state = _sync_write(vault, idx, path, rows, parsed_cache, now_ns, margin_ns, force_reset=force_reset)
    except _CorruptIndexError:
        state = _sync_write(vault, idx, path, rows, parsed_cache, now_ns, margin_ns, force_reset=True)
    except sqlite3.DatabaseError as exc:
        if not is_corrupt_error(exc):
            LOG.warning("Persistent lexical index busy/unavailable; using in-memory fallback (%s)", exc)
            return None
        state = _rebuild_corrupt_replace(vault, idx, path, rows, parsed_cache, now_ns, margin_ns)
    if state is not None:
        _consume_marker_if_unchanged(path, seen_marker)
    return state


def _sync_with_recovery(vault: Vault, idx: graph.Index, path: Path, rows: list[tuple]) -> dict | None:
    now_ns = time.time_ns()
    margin_ns = graph.racy_margin_ns(vault)
    clean = _try_clean_load_safe(vault, path, rows, now_ns, margin_ns)
    if clean is not None:
        return clean
    try:
        with _lexical_lock(vault):
            fresh_idx = graph.Index(vault)
            if not fresh_idx.complete:
                return None
            fresh_rows, stat_failed = _stat_rows(vault, fresh_idx)
            if stat_failed:
                return None
            return _sync_write_locked(vault, fresh_idx, path, fresh_rows, time.time_ns(), margin_ns)
    except (OSError, sqlite3.Error, ValueError, OverflowError, TypeError) as exc:
        LOG.warning("Persistent lexical index unavailable; using in-memory fallback (%s)", exc)
        return None


def _fetch_query_terms(
    db: sqlite3.Connection,
    unique_terms: list[str],
    n: int,
    avg_idf: float,
) -> dict[str, tuple[int, float]]:
    if not unique_terms or n <= 0:
        return {}
    out: dict[str, tuple[int, float]] = {}
    for i in range(0, len(unique_terms), _CHUNK):
        chunk = unique_terms[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for tid, term, df in db.execute(f"SELECT tid, term, df FROM terms WHERE term IN ({marks})", chunk):
            if not (_is_pos_int(tid) and _is_pos_int(df, n)):
                raise _CorruptIndexError(f"invalid df={df!r} for corpus_size={n}")
            raw_idf = math.log(n - df + 0.5) - math.log(df + 0.5)
            idf = raw_idf if raw_idf >= 0 else BM25_EPSILON * avg_idf
            out[term] = (tid, idf)
    return out


def _fetch_postings_by_tid(db: sqlite3.Connection, tids: list[int]) -> dict[int, list[tuple[int, int]]]:
    by_tid: dict[int, list[tuple[int, int]]] = {}
    for i in range(0, len(tids), _CHUNK):
        chunk = tids[i:i + _CHUNK]
        marks = ",".join("?" * len(chunk))
        for tid, did, tf in db.execute(f"SELECT tid, doc_id, tf FROM postings WHERE tid IN ({marks})", chunk):
            if not (_is_pos_int(did) and _is_pos_int(tf)):
                raise _CorruptIndexError(f"invalid tf={tf!r} for tid={tid!r}")
            by_tid.setdefault(tid, []).append((did, tf))
    return by_tid


def _accumulate_bm25(
    q: list[str],
    term_info: dict[str, tuple[int, float]],
    postings_by_tid: dict[int, list[tuple[int, int]]],
    cand_ids: set[int],
    meta: dict[int, tuple],
    avgdl: float,
) -> dict[int, float]:
    """`rank_bm25.BM25Okapi.get_scores`와 동일한 질의 토큰 순서·binary64 산술 순서로 누적한다."""
    raw_scores = {did: 0.0 for did in cand_ids}
    if avgdl <= 0.0:
        return raw_scores
    k1, b, k1_1, one_minus_b = BM25_K1, BM25_B, BM25_K1 + 1.0, 1.0 - BM25_B
    for term in q:
        entry = term_info.get(term)
        if entry is None:
            continue
        tid, idf = entry
        for did, tf in postings_by_tid.get(tid, ()):
            info = meta.get(did)
            if info is not None:
                dlen = info[6]
                raw_scores[did] += idf * (tf * k1_1 / (tf + k1 * (one_minus_b + b * dlen / avgdl)))
    return raw_scores


def _db_needs_rebuild(vault: Vault, path: Path) -> bool:
    try:
        with _read_tx(vault, path) as db:
            if not _schema_ok(db):
                return True
            state = _parse_meta_state(_read_meta(db))
            if not _logical_invariants_ok(db, state["corpus_size"]):
                return True
            return db.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return is_corrupt_error(exc) or isinstance(exc, (_CorruptIndexError, TypeError))


class LexicalIndex:
    """SQLite 기반 지속 BM25 + 중심성 색인. `Searcher`가 변경 없는 콜드 스타트에서 쓴다."""

    def __init__(self, vault: Vault, idx: graph.Index, state: dict):
        self.vault = vault
        self.idx = idx
        self.path = vault.root / ".osk" / "search-lexical.sqlite3"
        self.broken: dict[str, str] = state["broken"]
        self._lock = threading.Lock()
        self._scoring_meta: tuple[tuple[str, int], dict[int, tuple]] | None = None
        self._vector_cache: tuple[tuple[str, int], list[tuple[str, Path, SimpleNamespace]]] | None = None

    @classmethod
    def open(cls, vault: Vault, idx: graph.Index) -> LexicalIndex | None:
        if not isinstance(idx, graph.Index) or not idx.complete:
            return None
        path = vault.root / ".osk" / "search-lexical.sqlite3"
        rows, stat_failed = _stat_rows(vault, idx)
        if stat_failed:
            return None
        state = _sync_with_recovery(vault, idx, path, rows)
        if state is None:
            return None
        return cls(vault, idx, state)

    def invalidate_if_corrupt(self) -> None:
        """질의 중 검출한 손상 의심을 잠금 경합으로 버리지 않고 재검증 표식으로 보존한다.
        실제 재구축 여부는 다음 open이 `_lexical_lock` 안에서 `_db_needs_rebuild()`로 재확인한다."""
        if self.path.is_file():
            _mark_rebuild_needed(self.path)

    def _load_scoring_meta(self, db: sqlite3.Connection, token: tuple[str, int]) -> dict[int, tuple]:
        with self._lock:
            if self._scoring_meta is not None and self._scoring_meta[0] == token:
                return self._scoring_meta[1]
        data = {
            row[0]: (row[1], _entry_sort_key(self.vault, row[2]), *row[3:])
            for row in db.execute(
                "SELECT doc_id, rel, first_rel, stem, scope, is_hub, stamp, doc_len, centrality_d "
                "FROM files WHERE in_corpus = 1"
            )
        }
        with self._lock:
            self._scoring_meta = (token, data)
        return data

    def _candidate_meta(self, db: sqlite3.Connection, doc_ids: set[int], token: tuple[str, int]) -> dict[int, tuple]:
        with self._lock:
            cached = self._scoring_meta
        if (cached is not None and cached[0] == token) or len(doc_ids) > 400:
            return self._load_scoring_meta(db, token)
        out: dict[int, tuple] = {}
        ids = list(doc_ids)
        for i in range(0, len(ids), _CHUNK):
            chunk = ids[i:i + _CHUNK]
            marks = ",".join("?" * len(chunk))
            for row in db.execute(
                f"SELECT doc_id, rel, first_rel, stem, scope, is_hub, stamp, doc_len, centrality_d "
                f"FROM files WHERE doc_id IN ({marks})",
                chunk,
            ):
                out[row[0]] = (row[1], _entry_sort_key(self.vault, row[2]), *row[3:])
        return out

    def load_vector_docs(self) -> list[tuple[str, Path, SimpleNamespace]]:
        """`VectorIndex` 전용 경량 문서 투영 — SQLite에 저장한 정확한 preview를 재-strip 없이 넘긴다."""
        with _read_tx(self.vault, self.path) as db:
            token = _read_verified_meta(db)["token"]
            with self._lock:
                if self._vector_cache is not None and self._vector_cache[0] == token:
                    return self._vector_cache[1]
            rows = list(db.execute(
                "SELECT rel, first_rel, stem, vec_preview FROM files WHERE in_corpus = 1"
            ))
        rows.sort(key=lambda r: _entry_sort_key(self.vault, r[1]))
        docs = [
            (stem, self.vault.root / rel, SimpleNamespace(vec_text=stem + "\n" + vec_preview))
            for rel, _first_rel, stem, vec_preview in rows
        ]
        with self._lock:
            self._vector_cache = (token, docs)
        return docs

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

    def fetch_hits_by_stems(
        self, stems: list[str], expect_token: tuple[str, int] | None = None,
    ) -> dict[str, dict] | None:
        if not stems:
            return {}
        out: dict[str, dict] = {}
        with _read_tx(self.vault, self.path) as db:
            token = _read_verified_meta(db)["token"]
            if expect_token is not None and token != expect_token:
                return None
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
        top: float,
    ) -> list[tuple[float, float, int, str]]:
        w_recent, half_life, w_central, w_scope, w_primary = weights
        scopes = set((local or {}).get("scopes") or ())
        primary = (local or {}).get("primary")
        adjusted = []
        for did, score in raw_scores.items():
            info = meta.get(did)
            if info is None:
                continue
            _rel, sort_key, stem, sc, hub, doc_stamp, _dlen, cent_d = info
            c_boost = w_central * math.log1p(cent_d) / top if top and not hub else 0.0
            r_boost = w_recent * 0.5 ** (max(0.0, now - doc_stamp) / half_life) if doc_stamp is not None else 0.0
            l_boost = w_primary if sc and sc == primary else w_scope if sc in scopes else 0.0
            factor = 1.0 + c_boost + r_boost + l_boost
            adj = score * factor if score >= 0 else score / factor
            adjusted.append((adj, factor, did, stem, sort_key))
        adjusted.sort(key=lambda x: (
            nfc(x[3]) != query_strip, nfc(x[3]).casefold() != title_cf, -x[0], -x[1], x[4]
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
    ) -> tuple[dict[str, float], dict[str, str], dict[str, dict], tuple[str, int]]:
        query_strip = nfc(query.strip())
        title_cf = query_strip.casefold()
        unique_terms = list(dict.fromkeys(q))
        with _read_tx(self.vault, self.path) as db:
            state = _read_verified_meta(db)
            token, n, total_len = state["token"], state["corpus_size"], state["total_len"]
            if n == 0:
                return {}, {}, {}, token
            try:
                term_info = _fetch_query_terms(db, unique_terms, n, state["avg_idf"])
                postings_by_tid = _fetch_postings_by_tid(db, [tid for tid, _ in term_info.values()]) if term_info else {}
                cand_ids = {did for plist in postings_by_tid.values() for did, _ in plist}
                if title_cf:
                    for (did,) in db.execute(
                        "SELECT doc_id FROM files WHERE in_corpus = 1 AND stem_cf = ?", (title_cf,)
                    ):
                        cand_ids.add(did)
                if not cand_ids:
                    return {}, {}, {}, token
                meta = self._candidate_meta(db, cand_ids, token)
                raw_scores = _accumulate_bm25(q, term_info, postings_by_tid, cand_ids, meta, total_len / n)
                ranked = self._rank_candidates(
                    raw_scores, meta, query_strip, title_cf, local, weights, now, state["top_log_d"]
                )
                hits = self._fetch_hits_by_ids(db, [did for _, _, did, _ in ranked[:k]])
                # Keep the paths in the same read transaction as the scores. Another
                # process may have added documents since this Searcher's directory scan.
                scores = {stem: score for score, _, _, stem in ranked}
                paths = {stem: meta[did][0] for _, _, did, stem in ranked}
                return scores, paths, {h["title"]: h for h in hits.values()}, token
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if "no such table" in msg or "no such column" in msg:
                    raise _CorruptIndexError(str(exc)) from exc
                raise
