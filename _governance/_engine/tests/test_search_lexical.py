"""Persistent lexical BM25 index (#454) parity, incremental sync, racy-mtime, and recovery tests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ENGINE))


def _write_node(
    path: Path,
    nid: str,
    body: str,
    summary: str = "",
    updated: str = "2026-11-20 09:00 (KST)",
    derived: list[str] | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"id: {nid}", f"created: {updated}", f"updated: {updated}",
             "author: agent", "drafter: gpt-5"]
    if summary:
        lines.append(f"summary: {summary}")
    if derived:
        lines.append("derived-from:")
        for d in derived:
            lines.append(f"  - {d}")
    lines.append("---")
    lines.append("")
    lines.append(body)
    path.write_text("\n".join(lines), encoding="utf-8")


def _oracle_searcher(vault):
    from osk import search, search_lexical
    with mock.patch.object(search_lexical.LexicalIndex, "open", return_value=None):
        return search.Searcher(vault)


def _assert_parity(vault, queries, locals_list=(None, {"scopes": ["W1", "W2"], "primary": "W2"})):
    from osk import search
    persistent = search.Searcher(vault)
    assert persistent._lexical is not None
    oracle = _oracle_searcher(vault)
    assert persistent.broken == oracle.broken, (persistent.broken, oracle.broken)
    fixed_now = time.time()
    for local in locals_list:
        for q in queries:
            for k in (0, 1, 3, 8, 50):
                with mock.patch.object(search.time, "time", return_value=fixed_now):
                    got = persistent.work_search(q, k, local)
                    exp = oracle.work_search(q, k, local)
                assert got == exp, f"parity mismatch q={q!r} k={k} local={local}:\n got={got}\n exp={exp}"
    # Recency decay check (+90 days with identical searcher)
    with mock.patch.object(search.time, "time", return_value=fixed_now + 90 * 86400):
        got_later = persistent.work_search("shared ranking", 50)
        exp_later = oracle.work_search("shared ranking", 50)
    assert got_later == exp_later, (got_later, exp_later)


def test_parity_and_incremental():
    from osk import contract, core, graph, search
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-parity-") as d:
        vault = Vault.open(d)
        now = datetime.now(core.KST)
        t_fresh = now.strftime(core.TS_FMT)
        t_stale = (now - timedelta(days=300)).strftime(core.TS_FMT)
        w1 = vault.root / vault.scope / "W1"
        w2 = vault.root / vault.scope / "W2"
        dom = vault.root / vault.domain / "CoreDom"
        gov = vault.root / "_governance"
        trn = vault.root / vault.scope / "Workbench" / "transit"

        _write_node(w1 / "W1.md", "261120-0001-aaaa", "shared ranking hub [[Alpha]] [[Beta]]",
                    summary="W1 hub", updated=t_fresh)
        _write_node(w1 / "Alpha.md", "261120-0002-aaaa", "shared ranking alpha 한글 토큰 검증\n\n# 관측\n- 2026-11-20 · `abcd1234#1` · 지지 — [[Other]]",
                    summary="Alpha 요약", updated=t_fresh)
        _write_node(w1 / "Beta.md", "261120-0003-aaaa", "shared ranking beta [[Alpha]] [[00_Scope/W1/Alpha]]",
                    summary="", updated=t_stale, derived=["261120-0002-aaaa"])
        _write_node(w1 / "Gamma.md", "261120-0004-aaaa", "shared ranking gamma [[Alpha]] [[W1]]",
                    summary="Gamma note", updated=t_stale, derived=["[[Alpha]]"])
        _write_node(w1 / "!!!.md", "261120-0005-aaaa", "punctuation only title",
                    summary="Punct", updated=t_stale)
        _write_node(w2 / "Other.md", "261120-0006-aaaa", "shared ranking other scope locality",
                    summary="W2 node", updated=t_stale)
        _write_node(dom / "DomNote.md", "261120-0007-aaaa", "shared ranking domain neutral",
                    summary="Domain", updated=t_stale)
        _write_node(gov / "GovSecret.md", "261120-0008-aaaa", "shared ranking secret governance [[Alpha]]",
                    summary="Gov", updated=t_fresh)
        _write_node(trn / "TransitTmp.md", "261120-0009-aaaa", "shared ranking transit secret [[Alpha]]",
                    summary="Transit", updated=t_fresh)
        (w1 / "BrokenNote.md").write_text("---\nbad: [yaml\n", encoding="utf-8")

        queries = ["Alpha", "alpha", "  ALPHA  ", "!!!", "shared ranking",
                   "한글 토큰", "alpha alpha", "GovSecret", "TransitTmp", "absent", "  "]
        _assert_parity(vault, queries)

        # Wait past racy window so cached entries seal, then verify cold start parses 0 files.
        margin_s = graph.racy_margin_ns(vault) / 1e9
        time.sleep(margin_s + 0.02)
        # First pass seals any unsealed racy rows from creation.
        search.Searcher(vault)
        with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
            cold = search.Searcher(vault)
            assert cold._lexical is not None
            assert spy.call_count == 0, f"expected 0 parses on clean cold start, got {spy.call_count}"
            assert cold.work_search("한글 토큰", 5)[0]["title"] == "Alpha"
            assert spy.call_count == 0

        # Incremental prose-only edit: parses exactly 1 file.
        _write_node(w1 / "Gamma.md", "261120-0004-aaaa", "shared ranking gamma uniquezebra [[Alpha]] [[W1]]",
                    summary="Gamma note", updated=t_stale, derived=["[[Alpha]]"])
        time.sleep(margin_s + 0.02)
        with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
            inc = search.Searcher(vault)
            assert spy.call_count == 1, f"expected 1 parse on single edit, got {spy.call_count}"
            assert inc.work_search("uniquezebra", 5)[0]["title"] == "Gamma"
        _assert_parity(vault, queries + ["uniquezebra"])

        # Add + delete + centrality link change + duplicate stem shadowing/unshadowing.
        _write_node(w2 / "Gamma.md", "261120-0010-aaaa", "shared ranking shadowed duplicate [[Other]]",
                    summary="Shadow Gamma", updated=t_fresh)
        _assert_parity(vault, queries + ["uniquezebra", "shadowed"])
        # Breaking the shadowing duplicate restores the first Gamma into corpus.
        (w2 / "Gamma.md").write_text("---\nbroken: [\n", encoding="utf-8")
        _assert_parity(vault, queries + ["uniquezebra", "shadowed"])
        # Deleting the duplicate and adding a brand-new node.
        (w2 / "Gamma.md").unlink()
        _write_node(w2 / "NewNode.md", "261120-0011-aaaa", "shared ranking brandnew [[Other]]",
                    summary="Fresh", updated=t_fresh, derived=["Other"])
        _assert_parity(vault, queries + ["uniquezebra", "brandnew"])


def test_racy_same_size_overwrite():
    from osk import graph, search
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-racy-") as d:
        vault = Vault.open(d)
        f = vault.root / vault.scope / "W1" / "Note.md"
        # Same exact byte length overwrite inside a generous racy margin must always be visible.
        old_margin = graph._racy_margin_cache.get(vault.root)
        graph._racy_margin_cache[vault.root] = 2_000_000_000  # 2s racy window
        try:
            _write_node(f, "261120-0001-racy", "tokenaaaa payload")
            assert search.Searcher(vault).work_search("tokenaaaa", 5)[0]["title"] == "Note"
            _write_node(f, "261120-0001-racy", "tokenbbbb payload")
            s2 = search.Searcher(vault)
            assert not s2.work_search("tokenaaaa", 5), "stale racy token remained!"
            assert s2.work_search("tokenbbbb", 5)[0]["title"] == "Note"
        finally:
            if old_margin is None:
                graph._racy_margin_cache.pop(vault.root, None)
            else:
                graph._racy_margin_cache[vault.root] = old_margin


def test_corrupt_recovery_busy_and_concurrency():
    from osk import contract, graph, search, search_lexical
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-recover-") as d:
        vault = Vault.open(d)
        folder = vault.root / vault.scope / "W1"
        for i in range(10):
            _write_node(folder / f"Doc-{i}.md", f"261120-0001-rec{i:04d}",
                        f"recovery test document {i} keyword{i}")
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        s0 = search.Searcher(vault)
        assert db_path.is_file() and s0.work_search("keyword3", 5)[0]["title"] == "Doc-3"

        # 1. SQLITE_NOTADB garbage + sidecars -> automatic rebuild.
        wal_p = db_path.with_name(db_path.name + "-wal")
        shm_p = db_path.with_name(db_path.name + "-shm")
        db_path.write_bytes(b"corrupt not sqlite data" * 10)
        wal_p.write_bytes(b"bad wal")
        shm_p.write_bytes(b"bad shm")
        s1 = search.Searcher(vault)
        assert s1._lexical is not None
        assert s1.work_search("keyword7", 5)[0]["title"] == "Doc-7"
        assert not wal_p.exists() and not shm_p.exists()

        # 2. Schema version mismatch -> automatic rebuild.
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
            db.commit()
        s2 = search.Searcher(vault)
        assert s2._lexical is not None and s2.work_search("keyword2", 5)[0]["title"] == "Doc-2"

        # 3. Interior page corruption (SQLITE_CORRUPT) -> automatic rebuild.
        raw_bytes = bytearray(db_path.read_bytes())
        assert len(raw_bytes) > 4096
        raw_bytes[4096:4200] = b"\xff" * 104
        db_path.write_bytes(bytes(raw_bytes))
        s3 = search.Searcher(vault)
        assert s3._lexical is not None and s3.work_search("keyword9", 5)[0]["title"] == "Doc-9"

        # 4. Transient SQLITE_BUSY lock -> preserves DB and falls back to in-memory cleanly.
        margin_s = graph.racy_margin_ns(vault) / 1e9
        time.sleep(margin_s + 0.02)
        search.Searcher(vault)  # seal clean
        orig_connect = sqlite3.connect
        with closing(orig_connect(db_path)) as locker:
            locker.isolation_level = None
            locker.execute("BEGIN EXCLUSIVE")
            try:
                with mock.patch.object(
                    search_lexical.sqlite3, "connect",
                    side_effect=lambda *a, **kw: orig_connect(*a, **{**kw, "timeout": 0.05}),
                ):
                    busy_s = search.Searcher(vault)
                    assert busy_s._lexical is None
                    assert busy_s.work_search("keyword4", 5)[0]["title"] == "Doc-4"
            finally:
                locker.execute("ROLLBACK")
        with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
            after_busy = search.Searcher(vault)
            assert after_busy._lexical is not None
            assert spy.call_count == 0, "healthy DB was discarded on transient SQLITE_BUSY!"

        # 5. Mid-lifetime DB removal after Searcher init -> work_search falls back cleanly.
        held = search.Searcher(vault)
        db_path.unlink()
        assert held.work_search("keyword5", 5)[0]["title"] == "Doc-5"
        assert held._lexical is None

        # 6. Concurrent cold starts & queries.
        with ThreadPoolExecutor(4) as pool:
            futs = [pool.submit(lambda i=i: search.Searcher(vault).work_search(f"keyword{i}", 5)[0]["title"])
                    for i in range(4)]
            assert [f.result() for f in futs] == [f"Doc-{i}" for i in range(4)]


if __name__ == "__main__":
    test_parity_and_incremental()
    test_racy_same_size_overwrite()
    test_corrupt_recovery_busy_and_concurrency()
    print("PASS: persistent lexical BM25 parity / incremental / racy / recovery / concurrency")
