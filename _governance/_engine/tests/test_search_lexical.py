"""Persistent lexical BM25 index (#454) parity, incremental sync, racy-mtime, and recovery tests."""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import subprocess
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


def test_personal_records_and_review_profile():
    from osk import graph, person_review, provenance, search, search_vectors, topology
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-search-spaces-") as d:
        vault = Vault.open(d)
        work = vault.root / vault.scope / "W1"
        root = vault.root / vault.person
        profile = root / person_review.PROFILE
        _write_node(work / "Repair.md", "261120-0101-aaaa", "queue remedy", "Work")
        _write_node(root / "선호/Footnotes.md", "261120-0102-aaaa", "endnotes", "Legacy")
        _write_node(root / "Journal/Diary.md", "261120-0103-aaaa", "oneumbrella", "notes")
        before = search.Searcher(vault)
        assert before.view_search("oneumbrella")[0]["title"] == "Diary"
        assert before.view_search("endnotes")[0]["title"] == "Footnotes"
        shared = before.work_search("queue")
        _write_node(profile / "Trips/Stay.md", "261120-0104-aaaa", "incidentonly [[Repair]]",
                    "queue choice", derived=["Repair"])
        idx = graph.Index(vault)
        assert topology.centrality(vault, idx)[1]["Repair"] > 0
        for engine in (search.Searcher(vault), _oracle_searcher(vault)):
            assert engine.work_search("queue") == shared
            assert not engine.work_search("incidentonly")
            assert engine.expand_preview("[[Stay]]") == "[[Stay]]"
        # A note citing both another node and a turn is still an observation.
        provenance.record_distilled(vault, "trip", "261120-0104-aaaa",
                                    [{"ref": "trip#1", "hash": "sha256:" + "a" * 64}])
        law = person_review.law_path(vault)
        _write_node(law, "261120-0105-aaaa", person_review.DECLARATION, "profile rules")
        assert person_review.active_profile(vault)
        _write_node(profile / "Trips/Walk.md", "261120-0106-aaaa", "interpretationbody",
                    "nearstation", derived=["261120-0104-aaaa"])
        _write_node(profile / "Trips/Transit.md", "261120-0107-aaaa", "interpretationbody",
                    "nearstation", derived=["261120-0104-aaaa"])
        idx = graph.Index(vault)
        for engine in (search.Searcher(vault), _oracle_searcher(vault)):
            assert not engine.work_search("incidentonly")
            assert not engine.work_search("interpretationbody")
            assert engine.view_search("oneumbrella")[0]["title"] == "Diary"
            assert engine.view_search("journal")[0]["title"] == "Diary"
            hit, = engine.view_search("nearstation")
            assert hit["hypothesis"] and hit["title"] in ("Walk", "Transit")
            assert idx.node(vault.root / hit["path"]).body.strip() == "interpretationbody"
        assert not search.Searcher(vault, review=True).work_search("nearstation")
        docs = search_vectors._doc_records(search_vectors._searchable_paths(vault))
        assert docs == search_vectors._doc_records(search.Searcher(vault)._vector_docs())
        assert {name for name, _, _ in docs} == {"Repair", "Footnotes", "Diary", "Transit", "Walk"}
        assert "interpretationbody" not in str(docs)
        with mock.patch.object(search_vectors.VectorIndex, "nearest", side_effect=AssertionError):
            engine = search.Searcher(vault, idx, person_notes=person_review.paths(idx))
            assert [hit["title"] for hit in engine.view_search("incidentonly")] == ["Stay"]
            assert len(engine.view_search("interpretationbody")) == 2
            assert not engine.view_search("oneumbrella")
        # Filtering prior hypotheses must not throw away the next usable result.
        with mock.patch.object(search_vectors.VectorIndex, "nearest", return_value=["Walk", "Transit", "Diary"]):
            for engine in (search.Searcher(vault), _oracle_searcher(vault)):
                assert [r["title"] for r in engine.view_search("unmatched", 2)] == ["Walk", "Diary"]
        with mock.patch.object(provenance, "read_rows", side_effect=ValueError("bad ledger")):
            engine = search.Searcher(vault)
            assert not engine.work_search("nearstation")
            assert engine.work_search("oneumbrella")[0]["title"] == "Diary"
        law.write_text(law.read_text("utf8").replace(person_review.DECLARATION, "Off"), "utf8")
        assert not search.Searcher(vault).view_search("nearstation")
        _assert_parity(vault, ["queue", "incidentonly", "nearstation", "oneumbrella"])


def test_live_search_tracks_citations_without_node_edits():
    import mcp_server as server
    from osk import graph, person_review, provenance
    from osk.vault import Vault

    with tempfile.TemporaryDirectory() as d:
        vault = Vault.open(d)
        folder = vault.root / vault.person / "사용자상"
        nid = "261120-0102-aaaa"
        _write_node(folder / "사용자상-law.md", "261120-0101-aaaa", person_review.DECLARATION, "rules")
        _write_node(folder / "Walk.md", nid, "Walk to the station.", "nearstation", derived=["Trip"])
        # A recent mtime would force a cold rebuild and mask a stale warm cache.
        with mock.patch.object(graph, "racy_margin_ns", return_value=0), \
                mock.patch.object(server, "_vault", return_value=vault):
            assert server.search("nearstation")[0]["hypothesis"]
            warm = server._s()
            assert server._s() is warm
            event = provenance.record_covered(vault, "visit", nid,
                                              [{"ref": "trip#1", "hash": "sha256:" + "a" * 64}],
                                              "Walk to the station.")
            assert not server.search("nearstation")
            provenance.record_revoked(vault, event, nid)
            assert server.search("nearstation")[0]["hypothesis"]


def test_personal_flood_preserves_work_and_exact_title():
    from osk import search
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-search-flood-") as d:
        vault = Vault.open(d)
        _write_node(vault.root / vault.scope / "W1/Repair.md", "261120-1111-aaaa",
                    "queue " + "other " * 200, "Service")
        for j in range(12):
            _write_node(vault.root / vault.person / f"Journal/Day {j}.md",
                        f"261120-{j:04d}-aaaa", "queue", "queue")
        for engine in (search.Searcher(vault), _oracle_searcher(vault)):
            assert engine.view_search("Day 7", 1)[0]["title"] == "Day 7"
            hits = engine.view_search("queue", 3)
            assert len(hits) == 3 and "Repair" in [hit["title"] for hit in hits[:2]]
            assert len(engine.view_search("queue", 20)) == 13


def test_equivalent_cluster_directories():
    from unicodedata import normalize
    from osk import distillation, graph, node_moves, placement, search, validate, write
    from osk.vault import Vault

    for original, request in (("NFD", "NFC"), ("NFC", "NFD")):
        with tempfile.TemporaryDirectory() as d:
            vault = Vault.open(Path(d) / "vault")
            validate.make_mini_vault(vault, vault.root)
            folder = vault.root / vault.scope / normalize(original, "프로젝트")
            sub = folder / normalize(original, "기록")
            _write_node(folder / f"{folder.name}.md", "261120-1140-aaaa", "[[기록]]", "목차")
            _write_node(sub / f"{sub.name}.md", "261120-1140-bbbb", "목록", "목차")
            space = normalize(request, sub.relative_to(vault.root).as_posix())
            note = write.create_node(vault, "추가노트", "요약", "내용", "fable-5", space=space)
            actual = sub / "추가노트.md"
            assert note["path"] == actual.relative_to(vault.root).as_posix() and actual.is_file(), note
            assert "placement_error" not in note, note
            idx, finder = graph.Index(vault), search.Searcher(vault)
            for spelling in ("NFC", "NFD"):
                title = normalize(spelling, "추가노트")
                link = normalize(spelling, note["path"])
                for ref in (link, link[:-3], title):
                    assert idx.locate(ref)[0] == actual and idx.resolve(ref)[0] == "node", ref
                hit = finder.work_search(title)[0]
                assert hit["id"] == note["id"] and hit["path"] == note["path"], hit
            assert idx.locate(space + "X/추가노트") is None
            # The journal reserves the real folder. The retry sends the original spelling again.
            distill = {"key": "retry", "sources": [{"ref": note["id"], "hash": note["new_hash"]}], "hub": sub.name}
            saved = dict(title="증류노트", summary="요약", body="증류한 내용", drafter="fable-5", space=space)
            with mock.patch.object(write, "_create_node_bytes", side_effect=OSError("stopped before the write")):
                assert distillation.create_node(vault, dict(distill), **saved)["distillation"]["status"] == "pending"
            again = distillation.create_node(vault, dict(distill), **saved)
            assert again["ok"] and again["distillation"]["status"] == "complete", again
            assert again["path"] == (sub / "증류노트.md").relative_to(vault.root).as_posix()
            ref = vault.root / vault.scope / "W1" / "Ref.md"
            _write_node(ref, "261120-1140-cccc", f"[[{space}/추가노트]]", "참조")
            node_moves.rename_node(vault, note["id"], "바뀐노트")
            assert "[[바뀐노트]]" in ref.read_text(encoding="utf-8")

            raw = vault.root / space / "_raw"
            assert placement.note_directory(vault, raw) == raw
            # A previously missing path can expose a symlink after matching its parent.
            _write_node(vault.root.parent / "거짓.md", "261120-1140-eeee", "outside")
            try:
                (sub / "linked").symlink_to(vault.root.parent, target_is_directory=True)
            except OSError:
                pass  # Creating Windows symlinks can require additional privileges.
            else:
                assert placement.note_directory(vault, vault.root / space / "linked") is None
                assert graph.Index(vault).locate(space + "/linked/거짓.md") is None
                (sub / "별칭.md").symlink_to(sub / "바뀐노트.md")
                for ref in (space + "/별칭", space + "/별칭.md"):
                    assert graph.Index(vault).resolve(ref)[0] == "node", ref
                (sub / "별칭.md").unlink()

            # NFC and NFD are distinct entries on NTFS and Linux. Neither wins.
            other = folder.with_name(normalize(request, folder.name))
            if not other.exists():
                other.mkdir()
                _write_node(other / f"{other.name}.md", "261120-1140-dddd", "목록", "다른 허브")
                for location in (sub, vault.root / space):
                    assert placement.note_directory(vault, location) is None
                assert graph.Index(vault).locate(note["path"].replace("추가노트", "바뀐노트")) is None
                try:
                    write.create_node(vault, "잘못된추가", "요약", "내용", "fable-5",
                                      space=folder.relative_to(vault.root).as_posix())
                except write.WriteError:
                    assert not list(folder.parent.rglob("잘못된추가.md"))
                else:
                    raise AssertionError("Wrote through ambiguous cluster names")


def test_equivalent_titles_and_terms():
    from unicodedata import normalize
    from osk import graph, search, search_lexical, topology, validate
    from osk.vault import Vault

    composed = "낙엽기록"
    decomposed = normalize("NFD", composed)
    for title, alias in ((composed, decomposed), (decomposed, composed)):
        with tempfile.TemporaryDirectory() as d:
            vault = Vault.open(d)
            work = vault.root / vault.scope / "W1"
            _write_node(work / "W1.md", "261120-1120-aaaa", f"[[{alias}]] [[Ref]]")
            _write_node(work / "Ref.md", "261120-1121-aaaa", f"[[00_Scope/W1/{alias}]] " * 8)
            _write_node(work / f"{title}.md", "261120-1122-aaaa", normalize("NFD", "가을산책"))
            idx = graph.Index(vault)
            actual = idx.by_id["261120-1122-aaaa"][0]
            assert idx.locate(alias)[0] == actual
            assert idx.locate(f"00_Scope/W1/{alias}.md")[0] == actual
            assert idx.resolve(f"00_Scope/Other/{alias}") == ("dangling",)
            assert topology.centrality(vault, idx)[1][actual.stem] == 1.0
            assert not validate.cluster_overview_report(vault, idx)["00_Scope/W1"]["unreachable"]
            db = vault.root / ".osk" / "search-lexical.sqlite3"
            assert search.Searcher(vault)._lexical is not None
            with closing(sqlite3.connect(db)) as conn:
                # A sealed v4 cache contains pre-normalization terms and title keys.
                conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
                conn.execute("UPDATE files SET stem_cf='stale'")
                conn.commit()
            persistent = search.Searcher(vault)
            assert persistent._lexical is not None
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute("SELECT stem_cf, centrality_d FROM files WHERE node_id='261120-1122-aaaa'")
                assert row.fetchone() == (composed, 1.0)
            for engine in (persistent, _oracle_searcher(vault)):
                for q in (title, alias, "가을산책"):
                    hit = engine.work_search(q, 1)[0]
                    assert hit["title"] == actual.stem and vault.root / hit["path"] == actual
            _assert_parity(vault, [title, alias, "가을산책"], locals_list=(None,))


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
                   "한글 토큰", "alpha alpha", "GovSecret", "TransitTmp", "absent", "  ",
                   "abcd1234"]
        _assert_parity(vault, queries)
        assert search.Searcher(vault).work_search("abcd1234", 5) == []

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


def test_p0_multiprocess_init_barrier_and_cross_generation():
    from osk import search, search_lexical
    from osk.vault import Vault

    # P0-1a: Two processes with barrier — reader enters while writer holds uncommitted schema DDL.
    with tempfile.TemporaryDirectory(prefix="osk-lex-mp-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        _write_node(w1 / "Alpha.md", "261120-0001-mp01", "multiprocess alpha token")
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        child_code = (
            "import sqlite3, sys\n"
            "db = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=5.0)\n"
            "db.execute('BEGIN IMMEDIATE')\n"
            "db.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')\n"
            "print('READY', flush=True)\n"
            "sys.stdin.readline()\n"
            "db.execute('COMMIT')\n"
            "db.close()\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code, str(db_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            assert proc.stdout.readline().strip() == "READY"
            orig_connect = sqlite3.connect
            with mock.patch.object(
                search_lexical.sqlite3, "connect",
                side_effect=lambda *a, **kw: orig_connect(*a, **{**kw, "timeout": 0.05}),
            ):
                reader = search.Searcher(vault)
                assert reader.work_search("multiprocess", 5)[0]["title"] == "Alpha"
            # Reader must NEVER unlink the writer's live DB during initialization.
            assert db_path.is_file(), "reader unlinked live DB during writer schema init!"
            proc.stdin.write("GO\n")
            proc.stdin.flush()
            out, err = proc.communicate(timeout=5)
            assert proc.returncode == 0, (out, err)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        # Next open rebuilds the partial uncommitted schema cleanly in-place.
        reopened = search.Searcher(vault)
        assert reopened._lexical is not None
        assert reopened.work_search("multiprocess", 5)[0]["title"] == "Alpha"

    # P0-1b: Cross-generation consistency while holding Searcher A as B grows/shrinks corpus.
    with tempfile.TemporaryDirectory(prefix="osk-lex-gen-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        _write_node(w1 / "Doc0.md", "261120-0001-gen0", "sharedtoken zero")
        held_a = search.Searcher(vault)
        assert held_a._lexical is not None
        assert len(held_a.work_search("sharedtoken", 10)) == 1

        # Writer B adds 3 docs containing the same term (df=4 > old corpus_size=1).
        for i in range(1, 4):
            _write_node(w1 / f"Doc{i}.md", f"261120-0001-gen{i}", f"sharedtoken item {i}")
        search.Searcher(vault)
        # Held Searcher A must NOT crash with math.log ValueError and must match fresh oracle.
        got_grown = held_a.work_search("sharedtoken", 10)
        assert len(got_grown) == 4 and held_a._lexical is not None, got_grown

        # Writer B shrinks back to 1 doc, then to 0 docs.
        for i in range(1, 4):
            (w1 / f"Doc{i}.md").unlink()
        search.Searcher(vault)
        got_shrunk = held_a.work_search("sharedtoken", 10)
        assert [h["title"] for h in got_shrunk] == ["Doc0"] and held_a._lexical is not None

        (w1 / "Doc0.md").unlink()
        search.Searcher(vault)
        assert held_a.work_search("sharedtoken", 10) == [] and held_a._lexical is not None

        # RRF cross-generation retry: verify fetch_hits_by_stems retries once on token mismatch
        # and returns exact ordered titles + scores from the new consistent generation.
        _write_node(w1 / "DocR1.md", "261120-0001-rrf1", "rrftoken first", updated="2026-11-20 09:00 (KST)")
        _write_node(w1 / "DocR2.md", "261120-0001-rrf2", "rrftoken second", updated="2026-11-20 09:00 (KST)")
        held_rrf = search.Searcher(vault)
        assert held_rrf._lexical is not None
        triggered = {"done": False, "fetch_calls": 0}
        orig_fetch = held_rrf._lexical.fetch_hits_by_stems
        def spy_fetch(stems, expect_token=None):
            triggered["fetch_calls"] += 1
            return orig_fetch(stems, expect_token=expect_token)
        def fake_nearest(_query):
            if not triggered["done"]:
                triggered["done"] = True
                _write_node(w1 / "DocR3.md", "261120-0001-rrf3", "rrftoken rrftoken third", updated="2026-11-20 09:00 (KST)")
                search.Searcher(vault)  # bumps generation
            return ["DocR3", "DocR2", "DocR1"]
        fixed_now = time.time()
        with mock.patch.object(held_rrf._lexical, "fetch_hits_by_stems", side_effect=spy_fetch), \
             mock.patch.object(held_rrf.vectors, "nearest", side_effect=fake_nearest), \
             mock.patch.object(search.time, "time", return_value=fixed_now):
            hits = held_rrf.work_search("rrftoken", 8)
        oracle_rrf = _oracle_searcher(vault)
        with mock.patch.object(oracle_rrf.vectors, "nearest", return_value=["DocR3", "DocR2", "DocR1"]), \
             mock.patch.object(search.time, "time", return_value=fixed_now):
            exp_rrf = oracle_rrf.work_search("rrftoken", 8)
        assert triggered["done"] and triggered["fetch_calls"] == 2, triggered
        assert hits == exp_rrf, (hits, exp_rrf)


def test_r2_rebuild_db_id_stale_lock_promotion_avg_idf_and_logical_invalidation():
    import numpy as np
    import struct
    from osk import contract, graph, search, search_lexical, search_vectors
    from osk.vault import Vault

    # 1) R2 High #3: DB rebuild resets generation=1 with new db_id -> held Searcher invalidates caches!
    with tempfile.TemporaryDirectory(prefix="osk-lex-dbid-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        _write_node(w1 / "Alpha.md", "261120-0001-id01", "sharedterm alpha")
        _write_node(w1 / "Beta.md", "261120-0001-id02", "sharedterm beta")
        held = search.Searcher(vault)
        assert held._lexical is not None
        # Force-populate both _scoring_meta and _vector_cache at generation=1.
        with search_lexical._read_tx(vault, held._lexical.path) as db:
            tok1 = search_lexical._read_verified_meta(db)["token"]
            held._lexical._load_scoring_meta(db, tok1)
        assert tok1[1] == 1 and len(held._lexical.load_vector_docs()) == 2

        # Replace docs & drop postings so Writer B rebuilds DB back to generation=1 with new doc_ids + new db_id.
        (w1 / "Alpha.md").unlink()
        _write_node(w1 / "Gamma.md", "261120-0001-id03", "sharedterm gamma fresh")
        with closing(sqlite3.connect(held._lexical.path)) as db:
            db.execute("DROP TABLE postings")
            db.commit()
        search.Searcher(vault)
        with search_lexical._read_tx(vault, held._lexical.path) as db:
            tok2 = search_lexical._read_verified_meta(db)["token"]
        assert tok2[1] == 1 and tok2[0] != tok1[0], (tok1, tok2)
        got = held.work_search("sharedterm", 10)
        assert {h["title"] for h in got} == {"Beta", "Gamma"}, got
        assert {stem for stem, _, _ in held._lexical.load_vector_docs()} == {"Beta", "Gamma"}

    # 2) R3 Item ②: Writer B commits [DocX, DocY] BEFORE A even calls Searcher(vault, stale_idx);
    #    inspect SQLite read-only directly afterwards (without re-opening Searcher) to prove DocY + postings survived!
    with tempfile.TemporaryDirectory(prefix="osk-lex-stalelock-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        _write_node(w1 / "DocX.md", "261120-0001-sl01", "onlyx token")
        stale_idx = graph.Index(vault)
        # B creates DocY and commits [DocX, DocY] completely BEFORE A starts opening LexicalIndex.
        _write_node(w1 / "DocY.md", "261120-0001-sl02", "newlyadded token")
        search.Searcher(vault)
        s_a = search.Searcher(vault, stale_idx)
        assert s_a._lexical is not None
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
            stems = {r[0] for r in db.execute("SELECT stem FROM files WHERE in_corpus = 1")}
            post_cnt = db.execute(
                "SELECT COUNT(*) FROM postings p JOIN terms t ON t.tid = p.tid WHERE t.term = 'newlyadded'"
            ).fetchone()[0]
        assert {"DocX", "DocY"} <= stems and post_cnt == 1, (stems, post_cnt)

    # 3) R2 Medium #1: Duplicate-stem promotion transient read OSError must NOT promote empty postings.
    with tempfile.TemporaryDirectory(prefix="osk-lex-prom-") as d:
        vault = Vault.open(d)
        past = time.time_ns() - 60_000_000_000
        ax = vault.root / vault.scope / "A" / "Dup.md"
        bx = vault.root / vault.scope / "B" / "Dup.md"
        _write_node(ax, "261120-0001-pr01", "alphapromote payload")
        _write_node(bx, "261120-0001-pr02", "betawinner payload")
        os.utime(ax, ns=(past, past))
        os.utime(bx, ns=(past, past))
        assert search.Searcher(vault).work_search("betawinner", 5)[0]["title"] == "Dup"
        bx.unlink()
        orig_parse = contract.parse
        def lock_ax(p):
            if Path(p) == ax:
                raise PermissionError("transient lock on promoted A/Dup")
            return orig_parse(p)
        with mock.patch.object(contract, "parse", side_effect=lock_ax):
            s_locked = search.Searcher(vault)
            assert "Dup" in s_locked.broken and not s_locked.work_search("alphapromote", 5)
        # Lock cleared without changing A/Dup mtime/size -> next open re-reads and promotes with full postings!
        s_recovered = search.Searcher(vault)
        assert "Dup" not in s_recovered.broken
        assert s_recovered.work_search("alphapromote", 5)[0]["title"] == "Dup"

    # 4) R2 Medium #2: Exact 4-doc average_idf counterexample (A, B, C, D; query "p" -> k=1 must be "B"!).
    with tempfile.TemporaryDirectory(prefix="osk-lex-avgidf-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        t_same = "2026-11-20 09:00 (KST)"
        _write_node(w1 / "A.md", "261120-0001-ai01", "p p p q r s", summary="", updated=t_same)
        _write_node(w1 / "B.md", "261120-0001-ai02", "p q r s", summary="", updated=t_same)
        _write_node(w1 / "C.md", "261120-0001-ai03", "p q r s", summary="", updated=t_same)
        _write_node(w1 / "D.md", "261120-0001-ai04", "", summary="", updated=t_same)
        _assert_parity(vault, ["p"], locals_list=(None,))
        assert search.Searcher(vault).work_search("p", 1)[0]["title"] == "B"

    # 5) R3 Items ④, ⑥, ⑦: Query-time logical corruption (even under lock contention!), non-int df TypeError,
    #    corrupt BLOB on sealed doc during avg_idf rebuild, and active-reader exclusion during physical rebuild!
    with tempfile.TemporaryDirectory(prefix="osk-lex-logcorrupt-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        past = time.time_ns() - 60_000_000_000
        f = w1 / "Note.md"
        f2 = w1 / "Other.md"
        _write_node(f, "261120-0001-lc01", "logicprobe onlynote")
        _write_node(f2, "261120-0001-lc02", "seconddoc payload")
        os.utime(f, ns=(past, past))
        os.utime(f2, ns=(past, past))
        held_lc = search.Searcher(vault)
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        marker = db_path.with_name(db_path.name + ".rebuild")

        # 5a) df > corpus_size detected WHILE another thread/process holds _lexical_lock -> marker STILL written!
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE terms SET df = 99 WHERE term = 'logicprobe'")
            db.commit()
        with search_lexical._lexical_lock(vault):
            assert held_lc.work_search("logicprobe", 5)[0]["title"] == "Note" and held_lc._lexical is None
        assert db_path.is_file() and marker.is_file(), "marker dropped under lock contention!"
        rebuilt = search.Searcher(vault)
        assert rebuilt._lexical is not None and not marker.exists()
        assert rebuilt.work_search("logicprobe", 5)[0]["title"] == "Note"

        # 5b) Non-integer df ('bad_str') in SQLite -> no TypeError crash, falls back & auto-rebuilds!
        held_ty = search.Searcher(vault)
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE terms SET df = 'bad_str' WHERE term = 'logicprobe'")
            db.commit()
        assert held_ty.work_search("logicprobe", 5)[0]["title"] == "Note" and held_ty._lexical is None
        rebuilt_ty = search.Searcher(vault)
        assert rebuilt_ty._lexical is not None and rebuilt_ty.work_search("logicprobe", 5)[0]["title"] == "Note"

        # 5c) R3 Item ⑦: Corrupt BLOB (tid=1<<63) on SEALED Note while editing DIFFERENT doc Other -> avg_idf detects & rebuilds!
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE files SET tfs = ? WHERE stem = 'Note'", (struct.pack("<QQ", 1 << 63, 1),))
            db.commit()
        _write_node(f2, "261120-0001-lc02", "seconddoc editedtoken")
        os.utime(f2, ns=(past - 1_000_000_000, past - 1_000_000_000))
        s_idf = search.Searcher(vault)
        assert s_idf._lexical is not None
        assert s_idf.work_search("onlynote", 5)[0]["title"] == "Note"
        assert s_idf.work_search("editedtoken", 5)[0]["title"] == "Other"

        # 5d) R3 Item ④: Physical corruption while active reader holds shared _io_lock -> defers replace without touching DB!
        corrupt_bytes = b"physically corrupt not a sqlite db" * 8
        db_path.write_bytes(corrupt_bytes)
        with search_lexical._io_lock(vault, exclusive=False):
            s_busy_r = search.Searcher(vault)
            assert s_busy_r._lexical is None and s_busy_r.work_search("onlynote", 5)[0]["title"] == "Note"
            assert db_path.read_bytes() == corrupt_bytes and marker.is_file()
        # 5e) R4 Item 3: Sidecar (-journal/-wal) unlink fails -> MUST abort replace so new DB is never paired with stale sidecar!
        hot_journal = db_path.with_name(db_path.name + "-journal")
        orig_rebuild = search_lexical._rebuild_corrupt_replace
        orig_unlink = Path.unlink
        def inject_locked_journal(*a, **kw):
            hot_journal.write_bytes(b"stale hot journal")
            return orig_rebuild(*a, **kw)
        def deny_sidecar_unlink(self_p, *a, **kw):
            if self_p == hot_journal:
                raise PermissionError("locked hot journal")
            return orig_unlink(self_p, *a, **kw)
        with mock.patch.object(search_lexical, "_rebuild_corrupt_replace", side_effect=inject_locked_journal), \
             mock.patch.object(Path, "unlink", deny_sidecar_unlink):
            s_jfail = search.Searcher(vault)
            assert s_jfail._lexical is None and db_path.read_bytes() == corrupt_bytes and marker.is_file()
        # Reader closed & sidecar removable -> next open cleans sidecar strictly BEFORE replacing DB!
        s_after_r = search.Searcher(vault)
        assert s_after_r._lexical is not None and not marker.exists() and not hot_journal.exists()
        assert s_after_r.work_search("onlynote", 5)[0]["title"] == "Note"

        # 5f) R4 Item 4: Normal incremental sync must NOT delete a .rebuild marker written mid-sync by another reader!
        _write_node(f2, "261120-0001-lc02", "seconddoc midmarker")
        os.utime(f2, ns=(past - 2_000_000_000, past - 2_000_000_000))
        orig_sync_write = search_lexical._sync_write
        def write_marker_during_sync(*a, **kw):
            res = orig_sync_write(*a, **kw)
            search_lexical._mark_rebuild_needed(db_path)
            return res
        with mock.patch.object(search_lexical, "_sync_write", side_effect=write_marker_during_sync):
            s_mid = search.Searcher(vault)
            assert s_mid._lexical is not None
        assert marker.is_file(), "normal sync deleted a mid-sync .rebuild marker it never consumed!"
        # Next open consumes the preserved marker cleanly.
        s_clean = search.Searcher(vault)
        assert s_clean._lexical is not None and not marker.exists()

    # 6) R2 Medium #4: 16-byte aligned out-of-range tid (1 << 63) in tfs BLOB triggers clean rebuild (no OverflowError).
    with tempfile.TemporaryDirectory(prefix="osk-lex-tidrange-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        f = w1 / "RangeNote.md"
        _write_node(f, "261120-0001-tr01", "initialrange payload")
        search.Searcher(vault)
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE files SET tfs = ?", (struct.pack("<QQ", 1 << 63, 1),))
            db.commit()
        _write_node(f, "261120-0001-tr01", "repairedrange payload")
        s_tr = search.Searcher(vault)
        assert s_tr._lexical is not None and s_tr.work_search("repairedrange", 5)[0]["title"] == "RangeNote"

    # 7) R2 Low #3: Real populated VectorIndex.snapshot invalidates when lexical token changes between queries.
    with tempfile.TemporaryDirectory(prefix="osk-lex-vecsnap-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        _write_node(w1 / "Doc1.md", "261120-0001-vs01", "first baseline doc")
        def fake_embed(texts, _timeout):
            vecs = []
            for t in texts:
                v = np.zeros(search_vectors.WIDTH, dtype="<f4")
                v[0] = 1.0 if ("secondfresh" in t or "findsecond" in t) else 0.0
                v[1] = 0.0 if v[0] == 1.0 else 1.0
                vecs.append(v)
            return np.stack(vecs)
        with mock.patch.object(search_vectors, "_model_digest", return_value="sha256:snap"), \
             mock.patch.object(search_vectors, "_embed", side_effect=fake_embed):
            search_vectors.VectorIndex(vault, search_vectors._searchable_paths(vault)).prepare()
            s_vec = search.Searcher(vault)
            # Query 1 populates s_vec.vectors.snapshot
            q1 = s_vec.work_search("findsecond", 5)
            assert not any(h["title"] == "Doc2" for h in q1) and s_vec.vectors.snapshot is not None
            # Writer B adds Doc2 and syncs lexical DB (search-vectors.sqlite3 unchanged on disk!)
            _write_node(w1 / "Doc2.md", "261120-0001-vs02", "secondfresh semantic target")
            search.Searcher(vault)
            # Query 2 on SAME Searcher s_vec invalidates snapshot and finds Doc2 inline!
            q2 = s_vec.work_search("findsecond", 5)
            assert any(h["title"] == "Doc2" for h in q2), q2


def test_p1_exact_bm25_tiebreaks_and_centrality_values():
    from osk import graph, search, topology
    from osk.vault import Vault

    # 1) Exact binary64 duplicate query token ordering ("a a b b" counterexample from review #8).
    with tempfile.TemporaryDirectory(prefix="osk-lex-fp-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        t_same = "2026-11-20 09:00 (KST)"
        # 6 equal-length docs; df(ta)=df(tb)=2; X=(3,1), Y=(1,3).
        _write_node(w1 / "DocX.md", "261120-0001-fp01", "ta ta ta tb pad1 pad2", updated=t_same)
        _write_node(w1 / "DocY.md", "261120-0001-fp02", "ta tb tb tb pad3 pad4", updated=t_same)
        for i in range(4):
            _write_node(w1 / f"DocZ{i}.md", f"261120-0001-fp1{i}",
                        f"fill{i}a fill{i}b fill{i}c fill{i}d fill{i}e fill{i}f", updated=t_same)
        _assert_parity(vault, ["ta ta tb tb", "tb tb ta ta"], locals_list=(None,))

    # 2) Duplicate-stem tie-break order (A/X, A/Y, B/X): X's first-readable slot precedes Y!
    with tempfile.TemporaryDirectory(prefix="osk-lex-dupord-") as d:
        vault = Vault.open(d)
        t_same = "2026-11-20 09:00 (KST)"
        _write_node(vault.root / vault.scope / "A" / "X.md", "261120-0001-do01", "tieprobe alpha", updated=t_same)
        _write_node(vault.root / vault.scope / "A" / "Y.md", "261120-0001-do02", "tieprobe beta", updated=t_same)
        _write_node(vault.root / vault.scope / "B" / "X.md", "261120-0001-do03", "tieprobe gamma", updated=t_same)
        _assert_parity(vault, ["tieprobe"], locals_list=(None,))
        got1 = search.Searcher(vault).work_search("tieprobe", 1)
        assert got1[0]["title"] == "X" and got1[0]["path"] == "00_Scope/B/X.md", got1

    # 3) Direct D(v) centrality value parity across 5 isolated edge-case fixtures.
    def _assert_centrality_values(vault_obj):
        idx = graph.Index(vault_obj)
        s = search.Searcher(vault_obj, idx)
        assert s._lexical is not None
        oracle_d = topology.centrality(vault_obj, idx)[1]
        db_path = vault_obj.root / ".osk" / "search-lexical.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            got_d = {stem: val for stem, val in db.execute(
                "SELECT stem, centrality_d FROM files WHERE in_corpus = 1"
            )}
        for stem, val in got_d.items():
            exp = oracle_d.get(stem, 0.0)
            assert abs(val - exp) < 1e-12, f"D({stem}) mismatch: got={val} exp={exp}"

    # 3a) Path-only Link (NO bare [[Target]])
    with tempfile.TemporaryDirectory(prefix="osk-lex-c-path-") as d:
        v = Vault.open(d)
        w1 = v.root / v.scope / "W1"
        _write_node(w1 / "Target.md", "261120-0001-cp01", "target body")
        _write_node(w1 / "Linker.md", "261120-0001-cp02", "see [[00_Scope/W1/Target]] only")
        _assert_centrality_values(v)

    # 3b) Bare title ending in .md (README.md.md)
    with tempfile.TemporaryDirectory(prefix="osk-lex-c-dotmd-") as d:
        v = Vault.open(d)
        w1 = v.root / v.scope / "W1"
        _write_node(w1 / "README.md.md", "261120-0001-cm01", "dot md node")
        _write_node(w1 / "README.md", "261120-0001-cm02", "plain readme node")
        _write_node(w1 / "Caller.md", "261120-0001-cm03", "ref [[README.md]]")
        _assert_centrality_values(v)

    # 3c) Duplicate ID
    with tempfile.TemporaryDirectory(prefix="osk-lex-c-dupid-") as d:
        v = Vault.open(d)
        w1 = v.root / v.scope / "W1"
        _write_node(w1 / "DupA.md", "261120-0001-cd01", "dup a")
        _write_node(w1 / "DupB.md", "261120-0001-cd01", "dup b")
        _write_node(w1 / "Ref.md", "261120-0001-cd02", "ref", derived=["261120-0001-cd01"])
        _assert_centrality_values(v)

    # 3d) Readable + broken same-stem pair
    with tempfile.TemporaryDirectory(prefix="osk-lex-c-pair-") as d:
        v = Vault.open(d)
        _write_node(v.root / v.scope / "W1" / "Pair.md", "261120-0001-cb01", "good pair")
        (v.root / v.scope / "W2").mkdir(parents=True, exist_ok=True)
        (v.root / v.scope / "W2" / "Pair.md").write_text("---\nbroken: [\n", encoding="utf-8")
        _write_node(v.root / v.scope / "W1" / "Caller.md", "261120-0001-cb02", "link [[Pair]]")
        _assert_centrality_values(v)

    # 3e) Excluded spaces (_governance & Workbench/transit) as source and target
    with tempfile.TemporaryDirectory(prefix="osk-lex-c-excl-") as d:
        v = Vault.open(d)
        w1 = v.root / v.scope / "W1"
        _write_node(w1 / "Live.md", "261120-0001-ce01", "links [[GovDoc]] [[TrDoc]]")
        _write_node(v.root / "_governance" / "GovDoc.md", "261120-0001-ce02", "links [[Live]]")
        _write_node(v.root / v.scope / "Workbench" / "transit" / "TrDoc.md", "261120-0001-ce03", "links [[Live]]")
        _assert_centrality_values(v)


def test_p1_vectors_hash_parity_and_python_api_compat():
    import numpy as np
    from rank_bm25 import BM25Okapi
    from osk import contract, search, search_vectors
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-vec-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        # 500th-char trailing space + empty summary
        _write_node(w1 / "TrailSpace.md", "261120-0001-vc01", "x" * 499 + " " + "tailtoken", summary="")
        # Explicit YAML summary: null
        (w1 / "NullSum.md").write_text(
            "---\nid: 261120-0001-vc02\ncreated: 2026-11-20 09:00 (KST)\n"
            "updated: 2026-11-20 09:00 (KST)\nauthor: agent\ndrafter: gpt-5\nsummary: null\n---\n\n"
            "null summary fallback body text\n",
            encoding="utf-8",
        )
        # BATCH + 1 docs total
        for i in range(search_vectors.BATCH + 1):
            _write_node(w1 / f"Bulk{i:02d}.md", f"261120-0001-vb{i:02d}",
                        f"bulk body content {i}", summary=f"bulk summary {i}")
        persistent = search.Searcher(vault)
        assert persistent._lexical is not None
        expected_docs = search_vectors._doc_records(search_vectors._searchable_paths(vault))
        got_docs = search_vectors._doc_records(persistent._vector_docs())
        assert got_docs == expected_docs, "VectorIndex (title, hash, text) mismatch vs search-index!"

        # Dense-only hit via mocked Ollama embedder
        def fake_embed(texts, _timeout):
            vecs = []
            for t in texts:
                v = np.zeros(search_vectors.WIDTH, dtype="<f4")
                v[0] = 1.0 if ("null summary" in t or "semanticquery" in t) else 0.0
                v[1] = 0.0 if v[0] == 1.0 else 1.0
                vecs.append(v)
            return np.stack(vecs)

        with mock.patch.object(search_vectors, "_model_digest", return_value="sha256:test"), \
             mock.patch.object(search_vectors, "_embed", side_effect=fake_embed):
            search_vectors.VectorIndex(vault, search_vectors._searchable_paths(vault)).prepare()
            hits = persistent.work_search("semanticquery", 5)
        assert any(h["title"] == "NullSum" for h in hits), hits

        # Python API backward compat (#15): .bm25 and .paths hydrate real objects even after DB deletion.
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        db_path.unlink()
        assert isinstance(persistent.bm25, BM25Okapi)
        real_paths = persistent.paths
        assert len(real_paths) == search_vectors.BATCH + 3
        sample = next(n for stem, _p, n in real_paths if stem == "Bulk00")
        assert isinstance(sample, contract.Node) and "bulk body content 0" in sample.body
        assert sample.edges("derived-from") == []


def test_p1_timestamps_symlink_transient_io_and_partial_corruption():
    from osk import contract, graph, search, search_lexical
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-edge-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        f = w1 / "Note.md"
        _write_node(f, "261120-0001-ed01", "aaaa1111 payload")
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"

        # 1) Fixed identical mtime_ns inside racy window must still detect same-size overwrite.
        old_margin = graph._racy_margin_cache.get(vault.root)
        graph._racy_margin_cache[vault.root] = 2_000_000_000
        try:
            fixed_ns = time.time_ns()
            os.utime(f, ns=(fixed_ns, fixed_ns))
            assert search.Searcher(vault).work_search("aaaa1111", 5)[0]["title"] == "Note"
            _write_node(f, "261120-0001-ed01", "bbbb2222 payload")
            os.utime(f, ns=(fixed_ns, fixed_ns))
            s2 = search.Searcher(vault)
            assert not s2.work_search("aaaa1111", 5) and s2.work_search("bbbb2222", 5)[0]["title"] == "Note"

            # 2) Future mtime (> now + margin) stays unsealed and sees same-size fixed-mtime overwrite.
            future_ns = time.time_ns() + 60_000_000_000
            _write_node(f, "261120-0001-ed01", "cccc3333 payload")
            os.utime(f, ns=(future_ns, future_ns))
            assert search.Searcher(vault).work_search("cccc3333", 5)[0]["title"] == "Note"
            _write_node(f, "261120-0001-ed01", "dddd4444 payload")
            os.utime(f, ns=(future_ns, future_ns))
            s3 = search.Searcher(vault)
            assert not s3.work_search("cccc3333", 5) and s3.work_search("dddd4444", 5)[0]["title"] == "Note"

            # 3) Clock rollback (now_ns < last_sync_ns) forces re-check of sealed files.
            past_ns = time.time_ns() - 60_000_000_000
            os.utime(f, ns=(past_ns, past_ns))
            search.Searcher(vault)  # seals Note
            _write_node(f, "261120-0001-ed01", "eeee5555 payload")
            os.utime(f, ns=(past_ns, past_ns))
            with closing(sqlite3.connect(db_path)) as db:
                db.execute("UPDATE meta SET value=? WHERE key='last_sync_ns'",
                           (str(time.time_ns() + 3600_000_000_000),))
                db.commit()
            s4 = search.Searcher(vault)
            assert s4.work_search("eeee5555", 5)[0]["title"] == "Note"
        finally:
            if old_margin is None:
                graph._racy_margin_cache.pop(vault.root, None)
            else:
                graph._racy_margin_cache[vault.root] = old_margin

        # 4) Same-size, same-mtime reparse/symlink target swap triggers reparse; real mtime_ns=-1 seals cleanly.
        past_ns = time.time_ns() - 60_000_000_000
        _write_node(f, "261120-0001-ed01", "sym11111 payload")
        os.utime(f, ns=(past_ns, past_ns))
        idx_a = graph.Index(vault)
        orig_stat = graph.Index.stat_entries
        with mock.patch.object(
            graph.Index, "stat_entries", autospec=True,
            side_effect=lambda self, failed=None: [(p, k, -1, sz, "/target/one", "const-sig") for p, k, _mt, sz, _, _ in orig_stat(self, failed)],
        ):
            assert search.Searcher(vault, idx_a).work_search("sym11111", 5)[0]["title"] == "Note"
            with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
                assert search.Searcher(vault).work_search("sym11111", 5)[0]["title"] == "Note"
                assert spy.call_count == 0, f"mtime_ns=-1 failed to seal cleanly: {spy.call_count}"
        _write_node(f, "261120-0001-ed01", "sym22222 payload")
        os.utime(f, ns=(past_ns, past_ns))
        with mock.patch.object(
            graph.Index, "stat_entries", autospec=True,
            side_effect=lambda self, failed=None: [(p, k, -1, sz, "/target/two", "const-sig") for p, k, _mt, sz, _, _ in orig_stat(self, failed)],
        ):
            assert search.Searcher(vault).work_search("sym22222", 5)[0]["title"] == "Note"

        # 5) Transient read OSError is NOT sealed permanently; recovers on next open with same mtime/size.
        _write_node(f, "261120-0001-ed01", "transientrec payload")
        os.utime(f, ns=(past_ns, past_ns))
        with mock.patch.object(contract, "parse", side_effect=PermissionError("locked")):
            s_err = search.Searcher(vault)
            assert "Note" in s_err.broken and not s_err.work_search("transientrec", 5)
        s_ok = search.Searcher(vault)
        assert "Note" not in s_ok.broken and s_ok.work_search("transientrec", 5)[0]["title"] == "Note"

        # 6) stat_entries() OSError falls back without deleting healthy rows from SQLite.
        def fail_stat(self, failed=None):
            if failed is not None:
                failed.append((f, ("scope", "W1"), "Note.md: EACCES"))
            return []
        with mock.patch.object(graph.Index, "stat_entries", fail_stat):
            s_stat = search.Searcher(vault)
            assert s_stat._lexical is None
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1

        # 7) Partial schema loss (dropped postings before open & mid-lifetime), missing meta key, truncated BLOB.
        # 7a) Dropped postings before open -> auto-rebuild.
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("DROP TABLE postings")
            db.commit()
        s_p1 = search.Searcher(vault)
        assert s_p1._lexical is not None and s_p1.work_search("transientrec", 5)[0]["title"] == "Note"

        # 7b) Dropped postings mid-lifetime -> query falls back AND invalidates DB so next open rebuilds!
        held_p = search.Searcher(vault)
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("DROP TABLE postings")
            db.commit()
        assert held_p.work_search("transientrec", 5)[0]["title"] == "Note" and held_p._lexical is None
        s_p2 = search.Searcher(vault)
        assert s_p2._lexical is not None and s_p2.work_search("transientrec", 5)[0]["title"] == "Note"

        # 7c) Missing required meta key -> auto-rebuild.
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("DELETE FROM meta WHERE key = 'avg_idf'")
            db.commit()
        s_m = search.Searcher(vault)
        assert s_m._lexical is not None and s_m.work_search("transientrec", 5)[0]["title"] == "Note"

        # 7d) Truncated odd-length tfs BLOB -> auto-rebuild on incremental edit.
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("UPDATE files SET tfs = ?", (b"\x01\x02\x03\x04",))
            db.commit()
        _write_node(f, "261120-0001-ed01", "rebuiltblob payload")
        s_b = search.Searcher(vault)
        assert s_b._lexical is not None and s_b.work_search("rebuiltblob", 5)[0]["title"] == "Note"


def test_posix_private_db_mode():
    import stat
    from osk import search, search_lexical
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-mode-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        f = w1 / "Private.md"
        _write_node(f, "261120-0001-pm01", "private token alpha")
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        if os.name != "nt":
            old_umask = os.umask(0o022)
            try:
                # 1) Fresh DB created under umask 022 must be 0600 (never 0644).
                s1 = search.Searcher(vault)
                assert s1._lexical is not None
                assert stat.S_IMODE(db_path.stat().st_mode) == 0o600, oct(db_path.stat().st_mode)
                # 2) Existing DB + sidecar with loose 0644 mode tightened to 0600 on clean load.
                wal = db_path.with_name(db_path.name + "-wal")
                wal.write_bytes(b"")
                os.chmod(db_path, 0o644)
                os.chmod(wal, 0o644)
                s2 = search.Searcher(vault)
                assert s2._lexical is not None
                assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
                if wal.exists():
                    assert stat.S_IMODE(wal.stat().st_mode) == 0o600
                    wal.unlink()
                # 3) Corrupt DB rebuild produces 0600 DB.
                db_path.write_bytes(b"corrupt payload")
                os.chmod(db_path, 0o644)
                s3 = search.Searcher(vault)
                assert s3._lexical is not None
                assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
            finally:
                os.umask(old_umask)
        else:
            # Verify POSIX creation/chmod call sequence via mock even when running on Windows.
            db_path.parent.mkdir(parents=True, exist_ok=True)
            chmod_calls = []
            open_calls = []
            def fake_open(p, flags, mode=0o777):
                open_calls.append((str(p), mode))
                with open(p, "wb"):
                    pass
                return 999
            with mock.patch.object(search_lexical.os, "name", "posix"), \
                 mock.patch.object(search_lexical.os, "open", side_effect=fake_open), \
                 mock.patch.object(search_lexical.os, "close"), \
                 mock.patch.object(search_lexical.os, "chmod", side_effect=lambda p, m: chmod_calls.append((str(p), m))):
                search_lexical._ensure_private_db_mode(db_path)
            assert open_calls == [(str(db_path), 0o600)], open_calls
            assert (str(db_path), 0o600) in chmod_calls, chmod_calls


def test_sealed_stat_sig_chmod_and_mtime_preserving_replace():
    import stat
    from osk import contract, search
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-statsig-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        f = w1 / "SigNote.md"
        past_ns = time.time_ns() - 60_000_000_000
        _write_node(f, "261120-0001-sg01", "oldtoken1111 body")
        os.utime(f, ns=(past_ns, past_ns))

        # 1) Seal cleanly (2nd open hits clean-load with 0 parses).
        s1 = search.Searcher(vault)
        assert s1._lexical is not None and s1.work_search("oldtoken1111", 5)[0]["title"] == "SigNote"
        with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
            s2 = search.Searcher(vault)
            assert s2._lexical is not None and spy.call_count == 0

        # 2) Sealed file replaced with SAME size and SAME mtime_ns via atomic replace -> stat_sig detects it!
        time.sleep(0.05)
        tmp = w1 / ".replace-tmp"
        _write_node(tmp, "261120-0001-sg01", "newtoken2222 body")
        assert tmp.stat().st_size == f.stat().st_size
        os.utime(tmp, ns=(past_ns, past_ns))
        os.replace(tmp, f)
        s3 = search.Searcher(vault)
        assert s3._lexical is not None
        assert s3.work_search("newtoken2222", 5)[0]["title"] == "SigNote"
        assert not s3.work_search("oldtoken1111", 5)

        # 3) Sealed file permission change (chmod) -> stat_sig invalidates clean-load & _sync_plan!
        if os.name != "nt" and getattr(os, "geteuid", lambda: 1)() != 0:
            os.chmod(f, 0o000)
            try:
                s_denied = search.Searcher(vault)
                assert s_denied._lexical is not None
                assert "SigNote" in s_denied.broken
                assert not s_denied.work_search("newtoken2222", 5)
            finally:
                os.chmod(f, 0o644)
            s_restored = search.Searcher(vault)
            assert s_restored._lexical is not None
            assert "SigNote" not in s_restored.broken
            assert s_restored.work_search("newtoken2222", 5)[0]["title"] == "SigNote"
        elif os.name == "nt":
            # On Windows, toggling read-only attribute flips st_mode in stat_sig without changing mtime/size.
            os.chmod(f, stat.S_IREAD)
            try:
                with mock.patch.object(contract, "parse", wraps=contract.parse) as spy:
                    s_ro = search.Searcher(vault)
                    assert s_ro._lexical is not None and spy.call_count == 1
            finally:
                os.chmod(f, stat.S_IWRITE | stat.S_IREAD)


def test_observation_section_excluded_from_bm25_vectors_and_v3_upgrade():
    from osk import search, search_lexical, search_vectors
    from osk.vault import Vault

    with tempfile.TemporaryDirectory(prefix="osk-lex-obs-excl-") as d:
        vault = Vault.open(d)
        w1 = vault.root / vault.scope / "W1"
        t_same = "2026-11-20 09:00 (KST)"
        _write_node(
            w1 / "ObsNew.md", "261120-0001-ob01",
            "핵심 정책 주장 본문.\n\n# 관측\n\n- 2026-11-20 · `a1b2c3d4#1` — 벼락소나기 obsonlytoken",
            summary="", updated=t_same,
        )
        _write_node(
            w1 / "ObsLegacy.md", "261120-0001-ob02",
            "구형 정책 주장 본문.\n\n## 근거\n\n- 2026-11-20 · `deadbeef#9` · 지지 — 뭉게구름 legacyobstoken",
            summary="", updated=t_same,
        )
        _write_node(
            w1 / "TitleObs.md", "261120-0001-ob03",
            "# 관측\n\n무지개다리 titleobsbody",
            summary="관측 제목 노드", updated=t_same,
        )
        _write_node(
            w1 / "FencedObs.md", "261120-0001-ob04",
            "펜스 본문.\n\n```markdown\n# 관측\n은하수별빛 fencedtoken\n```\n",
            summary="펜스 노드", updated=t_same,
        )
        # Umbrella node has 30 noisy observation lines repeating the query term, yet must match Clean's exact BM25 score.
        obs_noise = "\n".join(
            f"- 2026-11-20 · `abcd{i:04d}#{i}` — 공통주장 sharedclaim 밤하늘달빛 {i}"
            for i in range(1, 31)
        )
        _write_node(
            w1 / "Umbrella.md", "261120-0001-ob05",
            f"공통주장 sharedclaim 동일한 문장.\n\n# 관측\n\n{obs_noise}",
            summary="동일 요약", updated=t_same,
        )
        _write_node(
            w1 / "Clean.md", "261120-0001-ob06",
            "공통주장 sharedclaim 동일한 문장.",
            summary="동일 요약", updated=t_same,
        )

        queries = [
            "obsonlytoken", "벼락소나기", "a1b2c3d4",
            "legacyobstoken", "뭉게구름", "deadbeef",
            "titleobsbody", "무지개다리",
            "fencedtoken", "은하수별빛",
            "공통주장", "sharedclaim", "밤하늘달빛",
        ]
        _assert_parity(vault, queries, locals_list=(None,))

        s = search.Searcher(vault)
        assert s._lexical is not None
        for noise_q in ("obsonlytoken", "벼락소나기", "a1b2c3d4", "밤하늘달빛"):
            assert s.work_search(noise_q, 10) == [], (noise_q, s.work_search(noise_q, 10))
        # The pre-v5.6 `## 근거` heading opens no observation section (#455): while a note is left in that
        # old format its lines are body text and stay indexed; `osk doctor --migrate` renames the heading.
        for legacy_q in ("legacyobstoken", "뭉게구름", "deadbeef"):
            assert [h["title"] for h in s.work_search(legacy_q, 10)] == ["ObsLegacy"], legacy_q
        assert [h["title"] for h in s.work_search("titleobsbody", 5)] == ["TitleObs"]
        assert [h["title"] for h in s.work_search("무지개다리", 5)] == ["TitleObs"]
        assert [h["title"] for h in s.work_search("fencedtoken", 5)] == ["FencedObs"]
        assert [h["title"] for h in s.work_search("은하수별빛", 5)] == ["FencedObs"]

        # Exact score & doc_len invariance between Clean and Umbrella despite 30 observation lines.
        scores = {h["title"]: h["score"] for h in s.work_search("sharedclaim", 10)}
        assert scores["Umbrella"] == scores["Clean"], scores
        db_path = vault.root / ".osk" / "search-lexical.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            dlens = dict(db.execute("SELECT stem, doc_len FROM files WHERE stem IN ('Umbrella', 'Clean')"))
            assert dlens["Umbrella"] == dlens["Clean"], dlens
            assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == search_lexical.SCHEMA_VERSION

        # Appending an observation section to Clean does not alter its BM25 score.
        _write_node(
            w1 / "Clean.md", "261120-0001-ob06",
            f"공통주장 sharedclaim 동일한 문장.\n\n# 관측\n\n{obs_noise}",
            summary="동일 요약", updated=t_same,
        )
        scores_after = {h["title"]: h["score"] for h in search.Searcher(vault).work_search("sharedclaim", 10)}
        assert scores_after["Clean"] == scores["Clean"], (scores, scores_after)

        # Vector preview excludes trailing observation sections when summary is empty and matches persistent cache.
        vec_from_lex = search_vectors._doc_records(s._vector_docs())
        vec_from_disk = search_vectors._doc_records(search_vectors._searchable_paths(vault))
        assert vec_from_lex == vec_from_disk
        by_title = {title: text for title, _h, text in vec_from_disk}
        assert "obsonlytoken" not in by_title["ObsNew"] and "핵심 정책 주장 본문." in by_title["ObsNew"]
        assert "legacyobstoken" in by_title["ObsLegacy"] and "구형 정책 주장 본문." in by_title["ObsLegacy"]

        # Upgrade from sealed schema_version='3' (with stale observation tokens) rebuilds the current schema.
        past_ns = time.time_ns() - 60_000_000_000
        for p in w1.glob("*.md"):
            os.utime(p, ns=(past_ns, past_ns))
        search.Searcher(vault)  # seal all rows
        with closing(sqlite3.connect(db_path)) as db:
            did = db.execute("SELECT doc_id FROM files WHERE stem='ObsNew'").fetchone()[0]
            db.execute("INSERT INTO terms(term, df) VALUES('stalev3obstoken', 1)")
            tid = db.execute("SELECT tid FROM terms WHERE term='stalev3obstoken'").fetchone()[0]
            db.execute("INSERT INTO postings(tid, doc_id, tf) VALUES(?, ?, 1)", (tid, did))
            db.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
            db.commit()
        upgraded = search.Searcher(vault)
        assert upgraded._lexical is not None
        assert upgraded.work_search("stalev3obstoken", 5) == []
        assert upgraded.work_search("핵심 정책", 5)[0]["title"] == "ObsNew"
        with closing(sqlite3.connect(db_path)) as db:
            assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == search_lexical.SCHEMA_VERSION


if __name__ == "__main__":
    test_personal_records_and_review_profile()
    test_live_search_tracks_citations_without_node_edits()
    test_personal_flood_preserves_work_and_exact_title()
    test_equivalent_titles_and_terms()
    test_equivalent_cluster_directories()
    test_parity_and_incremental()
    test_racy_same_size_overwrite()
    test_corrupt_recovery_busy_and_concurrency()
    test_p0_multiprocess_init_barrier_and_cross_generation()
    test_p1_exact_bm25_tiebreaks_and_centrality_values()
    test_p1_vectors_hash_parity_and_python_api_compat()
    test_p1_timestamps_symlink_transient_io_and_partial_corruption()
    test_r2_rebuild_db_id_stale_lock_promotion_avg_idf_and_logical_invalidation()
    test_posix_private_db_mode()
    test_sealed_stat_sig_chmod_and_mtime_preserving_replace()
    test_observation_section_excluded_from_bm25_vectors_and_v3_upgrade()
    print("PASS: persistent lexical BM25 parity / incremental / racy / recovery / concurrency / P0 / P1 / R2 / obs-excl")
