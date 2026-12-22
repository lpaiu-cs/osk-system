"""Local, rebuildable search vectors for the same documents as the lexical index."""
from __future__ import annotations

from contextlib import closing
import hashlib
import http.client
import json
import logging
import sqlite3

import numpy as np

from . import graph, person_review, prose
from .vault import Vault

MODEL = "bge-m3:latest"
BATCH = 24
DEPTH = 40
WIDTH = 1024
# Conservative floor proven across 26-node harbor (positives >= 0.627) and 2,553-node live vault
# (cross-lingual positives >= 0.473) so off-topic zero-lexical queries return empty instead of 8 noise hits.
MIN_SIM = 0.42
# Seconds to wait for another search's commit, the same limit as a query's embedding request. A commit locks out
# readers too, and a slow disk can hold it past 0.25 s; giving up then dropped every semantic result.
LOCK_WAIT = 2
LOG = logging.getLogger(__name__)


class EmbeddingError(ValueError):
    """The configured local embedding model or its response cannot be used."""


def _request(path, timeout, payload=None):
    # A fixed loopback connection ignores HTTP proxies and never follows redirects.
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)) as conn:
            body = json.dumps(payload).encode() if payload is not None else None
            conn.request("POST" if body is not None else "GET", path, body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise EmbeddingError(f"local Ollama {path} returned HTTP {response.status}")
            result = json.load(response)
    except (OSError, http.client.HTTPException, json.JSONDecodeError, UnicodeError) as exc:
        raise EmbeddingError(f"local Ollama {path}: {exc}") from exc
    if not isinstance(result, dict):
        raise EmbeddingError("invalid local Ollama response")
    return result


def _model_digest(timeout):
    models = _request("/api/tags", timeout).get("models")
    if isinstance(models, list):
        for item in models:
            if isinstance(item, dict) and item.get("name") == MODEL and isinstance(item.get("digest"), str) and item["digest"]:
                return item["digest"]
    raise EmbeddingError(f"install {MODEL} in local Ollama to use the search index")


def _embed(texts, timeout):
    result = _request("/api/embed", timeout, {"model": MODEL, "input": texts})
    try:
        vectors = np.asarray(result.get("embeddings"), dtype="<f4")
    except (TypeError, ValueError, OverflowError) as exc:
        raise EmbeddingError("invalid embedding values") from exc
    if vectors.shape != (len(texts), WIDTH) or not np.isfinite(vectors).all():
        raise EmbeddingError("invalid embedding shape or values")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or not (norms > 0).all():
        raise EmbeddingError("invalid embedding norm")
    return (vectors / norms).astype("<f4", copy=False)


def combine(lexical, dense, k):
    """Keep lexical leaders, fuse two ranked lists for the first eight, then resume lexical order."""
    scores = {}
    for ranking in (lexical[:DEPTH], dense[:DEPTH]):
        for rank, title in enumerate(ranking, 1):
            scores[title] = scores.get(title, 0.0) + 1 / (60 + rank)
    fused = sorted(scores, key=lambda title: (-scores[title], title))
    first = list(dict.fromkeys([*lexical[:3], *fused]))[:min(k, 8)]
    return (first + [title for title in lexical if title not in first])[:k]


def _cached(db, digest):
    vectors = {}
    for key, blob in db.execute("SELECT key, vector FROM vectors WHERE model=?", (digest,)):
        if isinstance(blob, bytes) and len(blob) == WIDTH * 4:
            vector = np.frombuffer(blob, dtype="<f4")
            if np.isfinite(vector).all() and np.isclose(np.dot(vector, vector), 1, atol=1e-4):
                vectors[key] = vector
    return vectors


def doc_preview(summary, body: str) -> str:
    """Embedding input preview shared by `VectorIndex` and the persistent lexical index.

    Uses `summary` when present; otherwise falls back to the claim prose before any trailing
    observation section (`# 관측`, #491)."""
    s = str(summary or "").strip()
    return (s or prose.split_observations(body)[0].strip())[:500]


def doc_text(title: str, summary, body: str) -> str:
    """Exact document text hashed and embedded for `VectorIndex`."""
    return title + "\n" + doc_preview(summary, body)


def _doc_records(paths):
    docs = []
    for title, _, node in sorted(paths, key=lambda item: item[0]):
        text = node.vec_text if hasattr(node, "vec_text") else doc_text(
            title, node.meta.get("summary"), node.body
        )
        docs.append((title, hashlib.sha256(text.encode()).digest(), text))
    return docs


def _searchable_paths(vault: Vault, idx: graph.Index | None = None):
    idx = idx or graph.Index(vault)
    hidden = person_review.review_only(vault, idx)
    paths = []
    for stem, (path, kind) in idx.nodes.items():
        if kind[0] in ("workbench-transit", "governance") or path in hidden:
            continue
        try:
            node = idx.node(path)
        except (OSError, ValueError):
            continue
        paths.append((stem, path, node))
    return paths


def status(vault: Vault, idx: graph.Index | None = None) -> dict:
    """Read-only status of the opt-in local vector index for `doctor --vault`."""
    path = vault.root / ".osk" / "search-vectors.sqlite3"
    docs = _doc_records(_searchable_paths(vault, idx))
    total = len(docs)
    if not path.is_file():
        return {"state": "unprepared", "model": MODEL, "documents": total, "indexed": 0, "missing": total, "size": 0}
    try:
        size = path.stat().st_size
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=LOCK_WAIT)) as db:
            active = db.execute("SELECT model FROM active WHERE id=1").fetchone()
            if not active:
                return {"state": "unprepared", "model": MODEL, "documents": total, "indexed": 0, "missing": total, "size": size}
            digest = active[0]
            cached = _cached(db, digest)
    except (OSError, sqlite3.Error) as exc:
        return {"state": "error", "model": MODEL, "documents": total, "indexed": 0, "missing": total, "size": 0,
                "error": f"{type(exc).__name__}: {exc}"}
    indexed = sum(1 for _, key, _ in docs if key in cached)
    missing = total - indexed
    try:
        live = _model_digest(0.5)
    except EmbeddingError:
        state = "offline"
    else:
        state = "model_changed" if live != digest else ("ready" if missing == 0 else "stale")
    return {"state": state, "model": MODEL, "documents": total, "indexed": indexed, "missing": missing, "size": size}


_CORRUPT_SQLITE_CODES = {11, 26}  # SQLITE_CORRUPT, SQLITE_NOTADB


def _is_corrupt_db_error(exc: sqlite3.DatabaseError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in _CORRUPT_SQLITE_CODES:
        return True
    msg = str(exc).lower()
    return "not a database" in msg or "malformed" in msg


class VectorIndex:
    def __init__(self, vault: Vault, paths):
        self.path = vault.root / ".osk" / "search-vectors.sqlite3"
        self.paths = paths
        self.snapshot = None

    def _rows(self, db, digest, full):
        docs = _doc_records(self.paths)
        cached = _cached(db, digest)
        missing = [(key, text) for _, key, text in docs if key not in cached]
        added, complete = [], True
        # Bulk imports can be indexed explicitly without holding up an interactive query.
        if full or len(missing) <= BATCH:
            try:
                for i in range(0, len(missing), BATCH):
                    batch = missing[i:i + BATCH]
                    vectors = _embed([text for _, text in batch], 120 if full else 2)
                    for (key, _), vector in zip(batch, vectors):
                        cached[key] = vector
                        added.append((digest, key, vector.tobytes()))
            except EmbeddingError as exc:
                if full:
                    raise
                complete = False
                LOG.warning("Inline vector refresh skipped; searching cached vectors (%s)", exc)
        current = [(title, key) for title, key, _ in docs if key in cached]
        titles = [title for title, _ in current]
        matrix = np.stack([cached[key] for _, key in current]) if current else np.empty((0, WIDTH), dtype="<f4")
        return titles, matrix, added, [key for _, key in current], complete

    def _signature(self, digest):
        stat = self.path.stat()
        return (digest, stat.st_ino, stat.st_mtime_ns, stat.st_size)

    def _persist(self, db, digest, added, keys, full):
        if (full or added) and _model_digest(2) != digest:
            raise EmbeddingError("local embedding model changed during indexing")
        with db:
            if added:
                db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?)", added)
            if full:
                db.execute("CREATE TEMP TABLE live(key BLOB PRIMARY KEY)")
                db.executemany("INSERT INTO live VALUES(?)", ((key,) for key in keys))
                db.execute("DELETE FROM vectors WHERE model != ? OR key NOT IN (SELECT key FROM live)", (digest,))
                db.execute("INSERT OR REPLACE INTO active VALUES(1,?)", (digest,))

    def _refresh(self, db, digest, full):
        titles, matrix, added, keys, _ = self._rows(db, digest, full)
        self._persist(db, digest, added, keys, full)
        return titles, matrix, len(added)

    def _prepare_db(self, digest):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS vectors(model TEXT, key BLOB, vector BLOB, PRIMARY KEY(model,key))")
            db.execute("CREATE TABLE IF NOT EXISTS active(id INTEGER PRIMARY KEY, model TEXT)")
            return self._refresh(db, digest, True)

    def _discard_corrupt_db(self):
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = self.path.with_name(self.path.name + suffix)
            if p.exists():
                p.unlink()

    def prepare(self):
        digest = _model_digest(5)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                titles, _, embedded = self._prepare_db(digest)
            except sqlite3.DatabaseError as exc:
                if not _is_corrupt_db_error(exc):
                    raise
                self._discard_corrupt_db()
                titles, _, embedded = self._prepare_db(digest)
        except (OSError, sqlite3.Error) as exc:
            raise EmbeddingError(f"cannot prepare {self.path}: {exc}") from exc
        self.snapshot = None
        return {"model": MODEL, "digest": digest, "documents": len(titles), "embedded": embedded}

    def _load_snapshot(self):
        # mode=ro takes no write lock and never creates an absent index file.
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=LOCK_WAIT)) as db:
            active = db.execute("SELECT model FROM active WHERE id=1").fetchone()
            if not active:
                return None, None, []
            digest = _model_digest(2)
            if digest != active[0]:
                raise EmbeddingError("local embedding model changed; run search-index")
            signature = self._signature(digest)
            snapshot = self.snapshot
            if snapshot is not None and snapshot[0] == signature:
                return digest, snapshot[1], snapshot[2]
            titles, matrix, added, keys, complete = self._rows(db, digest, False)
        if added:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=LOCK_WAIT)) as db:
                self._persist(db, digest, added, keys, False)
            # Re-stat after committing added rows so the next search hits this snapshot.
            signature = self._signature(digest)
        if complete:
            self.snapshot = (signature, titles, matrix)
        return digest, titles, matrix

    def nearest(self, query):
        try:
            if not self.path.is_file():
                return []
            digest, titles, matrix = self._load_snapshot()
            if not titles:
                return []
            vector = _embed([query], 2)[0]
            if _model_digest(2) != digest:
                raise EmbeddingError("local embedding model changed during search")
            scores = np.einsum("ij,j->i", matrix, vector)
            order = np.argsort(-scores, kind="stable")[:DEPTH]
            return [titles[i] for i in order if scores[i] >= MIN_SIM]
        except (OSError, sqlite3.Error, EmbeddingError) as exc:
            LOG.warning("Semantic search unavailable; using lexical results (%s)", exc)
            return []
