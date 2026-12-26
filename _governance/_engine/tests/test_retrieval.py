"""Read-only retrieval contracts plus a rejected partial-to-full write, in a mini-vault."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

ENGINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ENGINE))


def search_checks():
    from osk import core, search
    from osk.vault import Vault
    VAULT = Vault.open()

    class Index:
        def __init__(self):
            self.nodes, self.parsed = {}, {}
            for i, (title, body, kind) in enumerate([
                ('Long exact title', 'unrelated filler ' * 10000, 'scope'),
                ('Impostor', 'Long exact title ' * 30, 'scope'),
                ('LONG EXACT TITLE', 'Long exact title', 'scope'),
                ('!!!', 'punctuation only title', 'scope'),
                ('Hidden', 'Long exact title', 'workbench-transit'),
                ('Rules', 'Long exact title', 'governance'),
                ('Other', 'independent control\n\n# 관측\n\n- 2026-11-20 · `deadbeef#1` — obsexcludedonly', 'scope'),
                ('LegacyObs', 'legacy claim\n\n## 근거\n\n- 2026-11-20 · `deadbeef#2` · 지지 — legacyobsexcluded', 'scope'),
                ('ObsTitle', '# 관측\n\nobstitlekept', 'scope'),
            ]):
                path = VAULT.root / f'{i}.md'
                self.nodes[title] = (path, (kind, 'W1'))
                self.parsed[path] = SimpleNamespace(id=str(i), meta={}, body=body,
                                                    edges=lambda _predicate: [], wikilinks=lambda _end=None: [])

        def node(self, path):
            return self.parsed[path]

    s = search.Searcher(VAULT, Index())
    for query, expected in [('Long exact title', 'Long exact title'),
                            ('LONG EXACT TITLE', 'LONG EXACT TITLE'), ('!!!', '!!!')]:
        assert s.work_search(query, 1)[0]['title'] == expected, query
    assert s.work_search('  long EXACT title  ', 1)[0]['title'] in {
        'Long exact title', 'LONG EXACT TITLE'}
    assert not s.work_search('Hidden') and not s.work_search('Rules')
    assert not s.work_search('absentword')
    assert not s.work_search('obsexcludedonly')
    # the pre-v5.6 `## 근거` heading opens no section (#455): until it is migrated its lines are body text
    assert s.work_search('legacyobsexcluded', 1)[0]['title'] == 'LegacyObs'
    assert s.work_search('obstitlekept', 1)[0]['title'] == 'ObsTitle'
    # Non-title queries retain the original BM25 order and score, including zero IDF.
    for query in ('title filler', 'independent', 'punctuation'):
        q = search._tokens(query)
        scores = s.bm25.get_scores(q)
        expected = sorted([(float(score), item[0])
                           for score, item, tokens in zip(scores, s.paths, s.tokens)
                           if set(q) & tokens], key=lambda item: -item[0])
        actual = s.view_search(query, 50)
        assert [(h['score'], h['title']) for h in actual] == [
            (round(score, 3), title) for score, title in expected]


def semantic_checks():
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    import sqlite3
    import threading
    import time
    from unittest.mock import patch
    import numpy as np
    from osk import search, search_vectors as vectors
    from osk.vault import Vault

    def embed(texts, timeout):
        calls.extend(texts)
        batch = np.zeros((len(texts), vectors.WIDTH), dtype="<f4")
        for i, text in enumerate(texts):
            if text == "unrelated":
                batch[i, 2] = 1
            elif "갱신" in text or text == "업데이트":
                batch[i, 1] = 1
            else:
                batch[i, 0] = 1
        return batch

    with tempfile.TemporaryDirectory() as d, patch.object(vectors, "_model_digest", return_value="one") as model, \
            patch.object(vectors, "_embed", side_effect=embed) as server:
        vault = Vault.open(d)
        folder = vault.root / vault.scope / "desk"
        folder.mkdir(parents=True)
        calls = []
        for i, title in enumerate(("Alpha", "Beta", "Delta", "Gamma", "Zulu")):
            content = "갱신 절차" if title == "Zulu" else "lexical match\n\n# 관측\n\n- 2026-11-20 · `a1b2c3d4#1` — 갱신 관측잡음"
            (folder / (title + ".md")).write_text(f"---\nid: '261120-1234-test000{i}'\n---\n{content}", encoding="utf8")
        for hidden in (vault.root / "_governance", vault.root / vault.scope / "Workbench/transit"):
            hidden.mkdir(parents=True, exist_ok=True)
            (hidden / "Excluded.md").write_text("---\nid: excluded\n---\nexcluded secret", encoding="utf8")
        s = search.Searcher(vault)
        lexical = s.work_search("lexical", 50)
        assert not s.work_search("업데이트") and not calls and not model.called
        assert s.vectors.prepare()["embedded"] == 5
        assert not any("excluded secret" in text for text in calls)
        assert not any("관측잡음" in text for text in calls)
        assert s.vectors.prepare()["embedded"] == 0
        server.reset_mock()
        assert s.view_search("lexical", 3) == lexical[:3] and not server.called
        full = s.work_search("lexical", 8)
        assert full[:3] == lexical[:3] and len({r["title"] for r in full}) == len(full)
        assert all(r["title"] != "Zulu" for r in full)
        zulu = s.view_search("업데이트", 8)
        assert [r["title"] for r in zulu] == ["Zulu"] and zulu[0]["score"] == 0
        # Off-topic query below MIN_SIM with zero lexical hits returns empty instead of noise.
        assert s.work_search("unrelated", 8) == []
        assert not s.work_search("  ") and not s.work_search("lexical", 0)
        model.return_value = "two"
        assert s.work_search("lexical", 8) == lexical and not s.work_search("업데이트")
        server.side_effect = vectors.EmbeddingError("unavailable")
        try:
            s.vectors.prepare()
        except vectors.EmbeddingError:
            pass
        else:
            raise AssertionError("failed model change published")
        model.return_value = "one"
        assert s.work_search("lexical", 8) == lexical
        server.side_effect = embed
        calls.clear()
        (folder / "Zulu.md").rename(folder / "Moved.md")
        (folder / "Moved.md").write_text("---\nid: '261120-1234-test0004'\n---\n새 내용", encoding="utf8")
        (folder / "Gamma.md").write_text("---\nid: '261120-1234-test0003'\nsummary: 갱신 담당\n---\n새 본문", encoding="utf8")
        (folder / "Delta.md").unlink()
        readers = [search.Searcher(vault) for _ in range(2)]
        with ThreadPoolExecutor(2) as pool:
            for hits in pool.map(lambda reader: reader.work_search("업데이트"), readers):
                assert hits[0]["title"] == "Gamma" and not {"Zulu", "Delta"}.intersection(r["title"] for r in hits)
        assert "Moved\n새 내용" in calls and "Gamma\n갱신 담당" in calls
        assert readers[0].vectors.prepare()["embedded"] == 0
        with closing(sqlite3.connect(s.vectors.path)) as db:
            assert db.execute("SELECT COUNT(*) FROM vectors").fetchone() == (4,)
        # Incremental refresh updates the post-write signature so the very next search hits
        # the in-memory snapshot without rescanning SQLite or opening mode=rw, while still
        # checking `_model_digest` before and after query embedding.
        (folder / "Fresh.md").write_text("---\nid: '261120-1234-test0099'\n---\n새 문서", encoding="utf8")
        refreshed = search.Searcher(vault)
        assert refreshed.work_search("업데이트", 1)[0]["title"] == "Gamma"
        model.reset_mock()
        with patch.object(vectors, "_cached", side_effect=AssertionError("snapshot cache missed")):
            assert refreshed.work_search("업데이트", 1)[0]["title"] == "Gamma"
        assert model.call_count == 2
        # Another search's slow commit delays this one's read or save, and never empties its results.
        for i, lock in enumerate(("BEGIN EXCLUSIVE", "BEGIN IMMEDIATE")):
            (folder / "Fresh.md").write_text(f"---\nid: '261120-1234-test0099'\n---\n새 문서 {i}", encoding="utf8")
            reader, held = search.Searcher(vault).vectors, threading.Event()     # loaded before the lock is taken

            def commit_slowly():
                with closing(sqlite3.connect(s.vectors.path, isolation_level=None)) as db:
                    db.execute(lock)
                    held.set()
                    time.sleep(0.6)
                    db.execute("ROLLBACK")
            with ThreadPoolExecutor(1) as pool:
                other = pool.submit(commit_slowly)
                assert held.wait(10)
                hits = reader.nearest("업데이트")
                other.result()
            assert hits == ["Gamma"], (lock, hits)
        refreshed = search.Searcher(vault)
        assert refreshed.work_search("업데이트", 1)[0]["title"] == "Gamma"
        # A model change between snapshot load and query embedding is refused.
        model.side_effect = ["one", "two"]
        assert not refreshed.work_search("업데이트", 1)
        model.side_effect = None
        model.return_value = "one"
        # If inline batch embedding times out, cached vectors still serve the query, and the
        # incomplete snapshot is not cached so the same Searcher retries once Ollama recovers.
        (folder / "Slow.md").write_text("---\nid: '261120-1234-test0100'\n---\n갱신 지연 문서", encoding="utf8")
        slow_reader = search.Searcher(vault)
        def slow_batch(texts, timeout):
            if texts != ["업데이트"]:
                raise vectors.EmbeddingError("timed out")
            return embed(texts, timeout)
        server.side_effect = slow_batch
        assert slow_reader.work_search("업데이트", 1)[0]["title"] == "Gamma"
        calls.clear()
        server.side_effect = embed
        assert "Slow" in [r["title"] for r in slow_reader.work_search("업데이트", 8)]
        assert any("Slow\n갱신 지연 문서" in text for text in calls)
        (folder / "Slow.md").unlink()
        server.side_effect = vectors.EmbeddingError("unavailable")
        assert not readers[0].work_search("업데이트")
        server.side_effect = embed
        for i in range(vectors.BATCH + 1):
            (folder / f"Bulk-{i}.md").write_text(f"---\nid: bulk-{i}\n---\nimport", encoding="utf8")
        imported = search.Searcher(vault)
        calls.clear()
        assert imported.work_search("업데이트", 1)[0]["title"] == "Gamma" and calls == ["업데이트"]
        assert imported.vectors.prepare()["embedded"] == vectors.BATCH + 1
        # Doctor / status checks cover ready, stale, corrupted BLOBs, model_changed, offline, and unprepared states.
        assert vectors.status(vault)["state"] == "ready"
        with closing(sqlite3.connect(s.vectors.path)) as db:
            bad_keys = [row[0] for row in db.execute("SELECT key FROM vectors LIMIT 2")]
            assert len(bad_keys) == 2
            db.execute("UPDATE vectors SET vector=? WHERE key=?", (b"corrupt", bad_keys[0]))
            db.execute("UPDATE vectors SET vector=? WHERE key=?",
                       (np.full(vectors.WIDTH, 2.0, dtype="<f4").tobytes(), bad_keys[1]))
            db.commit()
        corrupt_st = vectors.status(vault)
        assert corrupt_st["state"] == "stale" and corrupt_st["missing"] == 2, corrupt_st
        assert imported.vectors.prepare()["embedded"] == 2
        assert vectors.status(vault)["state"] == "ready"
        # PR #453 R3: corrupted SQLite file itself (SQLITE_NOTADB + sidecars, and SQLITE_CORRUPT page)
        # rebuilds cleanly via prepare(), while transient lock (SQLITE_BUSY) preserves the healthy DB.
        wal_p = s.vectors.path.with_name(s.vectors.path.name + "-wal")
        shm_p = s.vectors.path.with_name(s.vectors.path.name + "-shm")
        s.vectors.path.write_bytes(b"not a valid sqlite database file at all" * 4)
        wal_p.write_bytes(b"corrupt wal")
        shm_p.write_bytes(b"corrupt shm")
        assert vectors.status(vault)["state"] == "error"
        rebuilt = imported.vectors.prepare()
        assert rebuilt["documents"] == rebuilt["embedded"] == vectors.BATCH + 6, rebuilt
        assert not wal_p.exists() and not shm_p.exists()
        assert vectors.status(vault)["state"] == "ready"
        assert imported.work_search("업데이트", 1)[0]["title"] == "Gamma"
        # Corrupting an interior SQLite page triggers SQLITE_CORRUPT and also recovers cleanly.
        raw_db = bytearray(s.vectors.path.read_bytes())
        assert len(raw_db) > 4096
        raw_db[4096:4200] = b"\xff" * 104
        s.vectors.path.write_bytes(bytes(raw_db))
        rebuilt2 = imported.vectors.prepare()
        assert rebuilt2["documents"] == rebuilt2["embedded"] == vectors.BATCH + 6, rebuilt2
        assert vectors.status(vault)["state"] == "ready"
        # Transient SQLITE_BUSY lock must NOT discard a healthy index.
        orig_connect = sqlite3.connect
        with closing(orig_connect(s.vectors.path)) as locker:
            locker.isolation_level = None
            locker.execute("BEGIN EXCLUSIVE")
            try:
                with patch.object(vectors.sqlite3, "connect",
                                  side_effect=lambda *a, **kw: orig_connect(*a, **{**kw, "timeout": 0.05})):
                    try:
                        imported.vectors.prepare()
                    except vectors.EmbeddingError as exc:
                        assert "locked" in str(exc).lower(), exc
                    else:
                        raise AssertionError("prepare() succeeded despite exclusive SQLite lock")
            finally:
                locker.execute("ROLLBACK")
        assert imported.vectors.prepare()["embedded"] == 0, "healthy index was discarded on SQLITE_BUSY!"
        assert vectors.status(vault)["state"] == "ready"
        (folder / "Unindexed.md").write_text("---\nid: unindexed-1\n---\n미색인", encoding="utf8")
        stale = vectors.status(vault)
        assert stale["state"] == "stale" and stale["missing"] == 1
        model.return_value = "two"
        assert vectors.status(vault)["state"] == "model_changed"
        model.side_effect = vectors.EmbeddingError("offline")
        assert vectors.status(vault)["state"] == "offline"
        model.side_effect = None
        model.return_value = "one"
        (folder / "Unindexed.md").unlink()
        s.vectors.path.unlink()
        assert vectors.status(vault)["state"] == "unprepared"
        from osk import cli, doctor
        rep, _code = doctor.vault(vault, cli.published_tools)
        assert any(i["check"] == "Semantic index" and i["level"] == "info" for i in rep["items"]), rep["items"]
    lexical = list("abcdefghijklmn")
    result = vectors.combine(lexical, list("xyzmdcba"), 50)
    assert result[:3] == lexical[:3] and result[:8] == vectors.combine(lexical, list("xyzmdcba"), 8)
    assert result[8:] == [name for name in lexical if name not in result[:8]]


def ranking_checks():
    """Exposure ranking (Bylaws §8 3, Mechanism §8 8): recency, centrality and locality multiply
    relevance; a hub gets neither recency nor centrality; locality pulls, never filters."""
    from datetime import datetime, timedelta
    from osk import core, search
    from osk.vault import Vault
    VAULT = Vault.open()
    now = datetime.now(core.KST)

    class Index:
        def __init__(self, specs):
            self.nodes, self.parsed = {}, {}
            for title, space, days, links in specs:
                path = VAULT.root / space[1] / f'{title}.md'
                self.nodes[title] = (path, space)
                self.parsed[path] = SimpleNamespace(
                    id=title, body='shared ranking words', edges=lambda _predicate: [],
                    meta={'updated': (now - timedelta(days=days)).strftime(core.TS_FMT)},
                    wikilinks=lambda _end=None, links=links: links)

        def node(self, path):
            return self.parsed[path]

        def resolve(self, name):
            return ('node', self.nodes[name][1]) if name in self.nodes else ('dangling',)

    w1, w2 = ('scope', 'W1'), ('scope', 'W2')
    s = search.Searcher(VAULT, Index([
        ('Fresh', w1, 0, []), ('Stale', w1, 365, []), ('Core', w1, 365, []),
        *[(f'Link {i}', w1, 365, ['Core', 'W1']) for i in range(3)],
        ('W1', w1, 0, []),                      # the W1 hub: fresh and linked, boosted by neither
        ('Other', w2, 365, []), ('Domain', ('domain', 'D'), 365, [])]))
    base = s.bm25.get_scores(search._tokens('ranking'))[0]
    score = lambda local=None: {h['title']: h['score'] for h in s.view_search('ranking', 50, local)}
    plain = score()
    assert abs(plain['Fresh'] - base * (1 + search.W_RECENT)) < 0.002, plain
    assert abs(plain['Core'] - base * (1 + search.W_CENTRAL)) < 0.002, plain
    assert plain['W1'] == round(base, 3) and plain['Stale'] < plain['Fresh'], plain
    assert [h['title'] for h in s.view_search('ranking', 2)] in (['Fresh', 'Core'], ['Core', 'Fresh'])
    # The same searcher ninety days on, files untouched: recency decays at search time (#234 review).
    from unittest import mock
    with mock.patch.object(search.time, 'time', return_value=now.timestamp() + 90 * 86400):
        later = score()
    assert abs(later['Fresh'] - base * (1 + search.W_RECENT / 8)) < 0.002, later
    assert abs(later['Core'] - plain['Core']) < 0.002 and later['Core'] > later['Fresh'], later
    near = score({'scopes': ['W1', 'W2'], 'primary': 'W2'})
    assert abs(near['Other'] - base * (1 + search.W_PRIMARY)) < 0.002, near
    assert abs(near['Stale'] - base * (1 + search.W_SCOPE)) < 0.002 and near['Domain'] == plain['Domain'], near
    assert len(near) == len(plain), 'locality filtered a result'


def centrality_checks():
    """Pure topological C(v) = (E(v), D(v)) (Constitution 11.2, Bylaws §7 1, Mechanism §8 6):
    R counts presence of node-to-node Link(1) and derived-from(3), excluding self-references,
    hub outgoing references, Links inside the observation section, and observation lines;
    workbench-transit and governance are excluded from both sides and from the returned dicts,
    so Σ D = Σ E and E ≥ 0, D ≥ 0 hold across all included nodes (including hub incoming D)."""
    import re
    from osk import topology
    from osk.vault import Vault
    VAULT = Vault.open()
    assert not hasattr(topology, 'W_OBSERVATION') and not hasattr(topology, 'OBSERVATION_SIGN')

    class Index:
        def __init__(self, specs):
            self.nodes, self.parsed = {}, {}
            for title, kind, derived, body in specs:
                path = VAULT.root / 'W1' / f'{title}.md'
                self.nodes[title] = (path, (kind, 'W1'))
                self.parsed[path] = SimpleNamespace(
                    id=title, meta={}, body=body,
                    edges=lambda pred, d=derived: d if pred == 'derived-from' else [],
                    wikilinks=lambda end=None, b=body: re.findall(r'\[\[([^\]|#]+)', b[:end]))

        def node(self, path):
            return self.parsed[path]

        def resolve(self, name):
            return ('node', self.nodes[name][1]) if name in self.nodes else ('dangling',)

    lead = 'claim on [[B]], again [[B]], hub [[W1]], itself [[A]], [[Note]], [[Gov]] and [[Gone]]'
    obs_add = '\n'.join([lead, '', '# 관측', '',
                         '- 2026-11-09 · `a1b2c3d4#1` · 지지 — explained',
                         '- 2026-11-09 · `a1b2c3d4#2` · 지지 — explained too, read with [[C]]',
                         '- 2026-11-09 · `a1b2c3d4#3` · 조건 — under a condition',
                         '- 2026-11-09 · `a1b2c3d4#4` · 반례 — not explained, against [[B]]',
                         'not a line'])
    obs_edit = '\n'.join([lead, '', '# 관측', '',
                          '- 2026-11-09 · `a1b2c3d4#4` · 반례 — counterexample 1',
                          '- 2026-11-09 · `a1b2c3d4#5` · 반례 — counterexample 2',
                          '- 2026-11-09 · `a1b2c3d4#6` · 반례 — counterexample 3'])
    hub_body = '[[A]] [[B]]\n\n# 관측\n\n- 2026-11-09 · `a1b2c3d4#9` · 지지 — hub obs'

    def run(a_body):
        nodes = Index([
            ('B', 'scope', [], 'base'),
            ('C', 'scope', ['B', 'B'], 'c'),
            ('A', 'scope', ['B', 'A', 'W1', 'Note', 'Gov'], a_body),
            ('W1', 'scope', ['C'], hub_body),
            ('Note', 'workbench-transit', ['B'], 'transit [[A]]'),
            ('Gov', 'governance', ['B'], 'gov [[A]]'),
        ])
        return topology.centrality(VAULT, nodes)

    explain, depend = run(obs_add)
    assert set(explain) == set(depend) == {'A', 'B', 'C', 'W1'}, (explain, depend)
    assert explain['A'] == (3 + 1) + (3 + 1), explain   # B(df+Link) + W1(df+Link), obs ignored
    assert explain['C'] == 3, explain                   # repeated derived-from counts once
    assert explain['W1'] == 0 and explain['B'] == 0, explain
    assert depend['B'] == 3 + 1 + 3 and depend['W1'] == 3 + 1, depend
    assert depend['A'] == 0 and depend['C'] == 0, depend
    assert all(v >= 0 for v in explain.values()) and all(v >= 0 for v in depend.values())
    assert sum(depend.values()) == sum(explain.values()), (explain, depend)
    # Adding, editing, deleting # 관측 lines leaves E and D invariant
    for variant in (lead, obs_edit):
        assert run(variant) == (explain, depend), variant
    # the pre-v5.6 `## 근거` heading opens no observation section — only `osk doctor --migrate` reads it
    # (#455) — so its new Link to C counts as a claim link (the one to B is already counted)
    legacy_e, legacy_d = run(obs_add.replace('# 관측', '## 근거'))
    assert legacy_e['A'] == explain['A'] + 1 and legacy_d['C'] == depend['C'] + 1, (legacy_e, legacy_d)


def read_checks():
    import mcp_server as m
    from osk import cli, core, validate, write
    from osk.vault import Vault
    VAULT = Vault.open()
    validate.make_mini_vault(VAULT, VAULT.root)
    body = ('Introduction 한글😀 full regression\n# First\n' + '가😀 value\n' * 800 +
            '\n```markdown\n# Fake\n```\n~~~\n## Also fake\n~~~\n'
            '\n- ```python\n  # List comment\n  ```\n'
            '## Repeated\nFirst instance\n## Repeated\nSecond instance\n')
    assert write.create_node(VAULT, 'Selective read', 'Read fixture', body,
                             'gpt-6-astra', space='00_Scope/W1')['ok']
    path = VAULT.root / '00_Scope/W1/Selective read.md'
    path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
    full = m.read_node('Selective read')
    assert m.read_node(full['id'], view='full') == full
    assert m.read_node(full['id'], view='full regression')['partial']
    outline = m.read_node(full['id'], view='outline')
    assert outline['partial'] and 'hash' not in outline and 'body' not in outline
    assert outline['body_chars'] == len(full['body'])
    assert [h['title'] for h in outline['headings']] == ['First', 'Repeated', 'Repeated']
    for heading in outline['headings']:
        got = m.read_node(full['name'], view=heading['view'])
        assert got['body'].lstrip().startswith('#')
        assert got['view_hash'] == outline['view_hash']
    chunks, view = [], f"0:{outline['body_chars']}"
    while view:
        part = m.read_node(full['name'], view=view)
        assert part['partial'] and 'hash' not in part and len(part['body']) <= 4000
        assert part['body'] == full['body'][part['start']:part['end']]
        chunks.append(part['body'])
        view = part['next_view']
    assert ''.join(chunks) == full['body']
    for view in ('-1:4', '3:2', '0:0', '0:9999999999999999999999',
                 f"{len(full['body']) + 1}:{len(full['body']) + 2}", 'garbage'):
        assert 'error' in m.read_node(full['name'], view=view), view
    refused = m.update_node(full['name'], body='Truncated replacement',
                            expect_hash=outline['view_hash'])
    assert not refused['ok'] and path.read_bytes().decode('utf-8').find('Truncated replacement') == -1
    assert m.read_node(full['name']) == full
    assert m.update_node(full['name'], old_text='First instance', new_text='Revised instance')['ok']
    assert m.read_node(full['name'], view='outline')['view_hash'] != outline['view_hash']
    # A quote returns its paragraph plus one each side; that window is the edit's anchor (#273).
    assert write.create_node(VAULT, 'Window read', 'Anchor window',
                             '# 결론\n\n- 첫째.\n- 둘째에 59덱이 있다.\n  - 하위.\n- 셋째.\n\n산문 첫 줄\n이어짐.',
                             'gpt-6-astra', space='00_Scope/W1')['ok']
    got = m.read_node('Window read', view='59덱')
    assert got['partial'] and got['body'] == '- 첫째.\n- 둘째에 59덱이 있다.\n  - 하위.', got
    assert m.read_node('Window read', view='이어짐')['body'] == '- 셋째.\n\n산문 첫 줄\n이어짐.'
    assert m.update_node('Window read', old_text=got['body'], new_text='- 첫째.\n- 둘째가 있다.\n  - 하위.')['ok']
    many = m.read_node('Window read', view='째')
    refused = m.update_node('Window read', old_text='째', new_text='x')
    assert 'error' in many and not refused['ok'] and refused['views'] == many['views'] and len(many['views']) == 3
    assert 'error' in m.read_node('Window read', view='없는 문장')
    assert m.update_node('Window read', old_text='- 셋째.', new_text='- 셋째 #9x.')['ok']
    tag = m.read_node('Window read', view='셋째 #9x')  # 태그 방어(#292) 뒤의 저장본에도 맞는다
    assert '#9 x' in tag.get('body', ''), tag
    # `search(session=…)` reads the session's bindings: its primary scope's nodes rank up (#170).
    # Scores in this two-node vault are negative (common terms' idf): the boost still pulls up.
    write.set_primary(VAULT, 'retrieval-key', 'W1', 'fixture')
    assert write.bindings(VAULT, 'retrieval-key')['primary'] == 'W1'
    plain = {h['title']: h['score'] for h in m.search('Selective read', 5)}
    near = {h['title']: h['score'] for h in m.search('Selective read', 5, session='retrieval-key')}
    assert near['Selective read'] > plain['Selective read'] and near.keys() == plain.keys(), (plain, near)
    # A heading-free body is still pageable; huge outlines have a visible ceiling.
    assert write.create_node(VAULT, 'No headings', 'Plain', 'plain ' * 900,
                             'gpt-6-astra', space='00_Scope/W1')['ok']
    assert not m.read_node('No headings', view='outline')['headings']
    assert m.read_node('No headings', view='0:5000')['next_view']
    assert write.create_node(VAULT, 'Many headings', 'Outline', '\n'.join(f'# H{i}' for i in range(100)),
                             'gpt-6-astra', space='00_Scope/W1')['ok']
    many = m.read_node('Many headings', view='outline')
    assert len(many['headings']) == 40 and many['outline_truncated']
    # List fences must hide code headings without swallowing the following section.
    for block in (
        '- ```python\n  # comment\n  ```\n',
        '10. ~~~~python\n    # comment\n    ~~~\n    ## still code\n    ~~~~~\n',
        '- item\n\n  ```python\n  # comment\n  ```\n',
        '- outer\n  - inner\n\n    ```python\n    # comment\n    ```\n',
        '- - ```python\n    # comment\n    ```\n',
        '-\t```python\n\t# comment\n\t```\n',
        '- ```python\n  # comment\n',  # Leaving the list also closes an unclosed fence.
        '- ```python\n  # comment\n- next item\n',
    ):
        sample = '# Before\n\n' + block + '\n## After\n중요한 결론😀\n'
        selected = m._node_view(sample, 'outline')
        assert [h['title'] for h in selected['headings']] == ['Before', 'After'], (block, selected)
        assert not selected['outline_truncated']
        after = selected['headings'][1]
        assert after['start'] == sample.index('## After')
        assert m._node_view(sample, after['view'])['body'] == '## After\n중요한 결론😀\n'
    assert m._node_view('```in`valid\n# Visible\n', 'outline')['headings'][0]['title'] == 'Visible'
    # #437: hub read_node exposes derived `preview` (`[[target]](: summary)`) without mutating CAS `body`/`hash`.
    assert write.update_node(VAULT, 'W1',
                             old_text='- [[Selective read]]',
                             new_text='- [[Selective read]]\n- [[Missing target]]')['ok']
    hub_full = m.read_node('W1')
    assert '(: ' not in hub_full['body'], hub_full['body']
    assert '[[Selective read]](: Read fixture)' in hub_full.get('preview', ''), hub_full
    assert '[[Window read]](: Anchor window)' in hub_full.get('preview', ''), hub_full
    assert '[[Missing target]]' in hub_full['preview'] and '[[Missing target]](:' not in hub_full['preview']
    assert m.update_node('W1', body=hub_full['body'], expect_hash=hub_full['hash'])['ok']
    assert m.update_node('W1', old_text='- [[Missing target]]', new_text='')['ok']
    hub_part = m.read_node('W1', view=f"0:{min(400, len(hub_full['body']))}")
    assert '(: ' not in hub_part['body'] and '[[Selective read]](: Read fixture)' in hub_part.get('preview', ''), hub_part
    assert 'preview' not in m.read_node('W1', view='outline')
    assert write.create_node(VAULT, 'Link carrier', 'Carries link', 'See [[Window read]].',
                             'gpt-6-astra', space='00_Scope/W1')['ok']
    assert 'preview' not in m.read_node('Link carrier')
    # Idempotence: already-annotated preview does not double-expand, and lookup stays lazy (no parse_all).
    from osk import graph, search as search_mod
    lazy_idx = graph.Index(VAULT)
    once = search_mod.expand_preview(lazy_idx, '- [[Selective read]]')
    assert once == '- [[Selective read]](: Read fixture)' and not lazy_idx._all_parsed
    assert search_mod.expand_preview(lazy_idx, once) == once
    # Code spans and fenced code blocks are never expanded in derived preview.
    code_sample = '본문 [[Selective read]] 와 `[[Selective read]]`\\n```\\n[[Selective read]]\\n```'
    code_prev = search_mod.expand_preview(lazy_idx, code_sample)
    assert code_prev == '본문 [[Selective read]](: Read fixture) 와 `[[Selective read]]`\\n```\\n[[Selective read]]\\n```', code_prev
    assert not validate.surface_lint(VAULT, cli.published_tools), validate.surface_lint(VAULT, cli.published_tools)


async def transport_checks():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable,
                                   args=['-B', str(ENGINE / 'mcp_server.py')], env=dict(os.environ))
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert all(t.inputSchema.get('additionalProperties') is False for t in tools)
            schema = next(t.inputSchema for t in tools if t.name == 'read_node')
            assert 'view' in schema['properties'] and schema['required'] == ['name']
            async def call(name, args):
                result = await session.call_tool(name, args)
                assert not result.isError, result
                return json.loads(result.content[0].text)
            full = await call('read_node', {'name': 'Selective read'})
            for wrong in (
                {'old_string': 'Revised instance', 'new_string': 'Lost edit'},
                {'summmary': 'Misspelled summary'},
            ):
                refused = await session.call_tool('update_node', {
                    'name': full['name'], 'summary': 'Must not be partially saved', **wrong})
                assert refused.isError and all(
                    key in str(refused.content) for key in wrong), refused
                assert await call('read_node', {'name': full['name']}) == full
            # The shared registration boundary also rejects mistaken read options.
            refused = await session.call_tool('read_node', {'name': full['name'], 'veiw': 'outline'})
            assert refused.isError and 'veiw' in str(refused.content), refused
            # 에이전트가 거듭 넣는 두 인자는 받는다(#260) — id는 name의 다른 이름, session은 받아서 버린다.
            assert await call('read_node', {'id': full['id']}) == full
            assert await call('read_node', {'name': full['name'], 'session': 'any-project'}) == full
            assert await call('read_node', {'id': full['id'], 'session': 'any-project', 'view': 'outline'})
            valid = await call('update_node', {'name': full['name'],
                'old_text': 'Revised instance', 'new_text': 'Stored edit'})
            assert valid['ok']
            stored = await call('read_node', {'name': full['name']})
            assert 'Stored edit' in stored['body'] and stored['body'] != full['body']
            assert (await call('update_node', {'name': full['name'],
                'old_text': 'Stored edit', 'new_text': 'Revised instance'}))['ok']
            full = await call('read_node', {'name': full['name']})
            outline = await call('read_node', {'name': full['name'], 'view': 'outline'})
            assert [h['title'] for h in outline['headings']] == ['First', 'Repeated', 'Repeated']
            part = await call('read_node', {'name': 'Selective read', 'view': '0:20'})
            assert part['body'] == full['body'][:20] and 'hash' not in part
            refused = await call('update_node', {'name': full['name'], 'body': part['body'],
                                                'expect_hash': part['view_hash']})
            assert not refused['ok']
            assert await call('read_node', {'name': full['name']}) == full
            assert (await call('update_node', {'name': full['name'], 'body': full['body'],
                                               'expect_hash': full['hash']}))['ok']


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='osk-retrieval-test-') as directory:
        os.environ.update(OSK_VAULT_ROOT=directory, PYTHONPATH=str(ENGINE),
                          PYTHONDONTWRITEBYTECODE='1')
        search_checks()
        semantic_checks()
        ranking_checks()
        centrality_checks()
        read_checks()
        asyncio.run(asyncio.wait_for(transport_checks(), 60))
        print('PASS: exact title / lexical and local vector search / bounded reads / MCP CAS boundary')
