"""osk.search — 검색 3계약 중 작업 검색·열람 검색.

헌법 11조 3항의 작업·열람 검색. 일반 검색은 세 공간의 기록을 함께 찾고,
검토 전용 search_person은 사용자상을 찾는다. 권한 검사는 osk.authority가 전담한다.
11조 4항·시행령 §7 4항 — summary 미리보기 `[[대상]](: summary)` 확장(파생 표시,
저장·권한 판정 대상 아님).

서명 제도가 폐지됐으므로 검색은 서명 여부를 표시하지 않는다 — 검색은 파일의
현재 상태(보호영역에서는 작업본)를 대상으로 하며, 결과로 권한을 추정하지
않는다(헌법 11조 3항).

랭킹: 관련성은 문자 bigram BM25 (rank_bm25 · 지속 역색인 `search_lexical`)이고,
제목·`summary`·끝 관측 절(`# 관측`)을 뺀 주장 본문을 색인한다(#491).
노출 순위는 거기에 최신성·중심성·locality를 곱한다(시행령 §8 3항, 계수는
Mechanism §8 8항). 준비한 로컬 의미 색인은 어휘 검색의 선두를 보존하고 기본
결과 여덟 자리까지 보충한다.
"""
from __future__ import annotations
import logging
import math
import re
import sqlite3
import time
from pathlib import Path

from rank_bm25 import BM25Okapi

from . import contract, graph, person_review, placement, search_lexical, search_vectors, topology
from .core import posix_rel
from .vault import Vault
from .naming import nfc

LOG = logging.getLogger(__name__)

# 노출 순위의 계수(Mechanism §8 8항). 관련성에 상한 있는 가산을 곱하며, 모두 0이면 BM25 순서다.
W_RECENT, HALF_LIFE = 0.2, 30 * 86400   # 갓 고친 노드 +20%, 30일마다 반
W_CENTRAL = 0.2                          # 중심성의 log 비율 — 가장 중심인 노드 +20%
W_SCOPE, W_PRIMARY = 0.1, 0.2            # 결속 scope +10%, 주된 scope +20% — Domain·Person은 중립

_stamp = search_lexical.stamp
_tokens = search_lexical.tokenize


class _LazyPaths:
    """`VectorIndex`에 넘기는 지연 경로 목록 — 의미 색인이 꺼져 있으면 SQLite를 읽지 않는다."""

    def __init__(self, loader):
        self._loader = loader

    def __iter__(self):
        return iter(self._loader())

    def __len__(self):
        return len(self._loader())


class Searcher:
    def __init__(self, vault: Vault, idx: graph.Index | None = None, *, person_notes: list[Path] | None = None,
                 review: bool = False):
        self.vault = vault
        self.idx = idx or graph.Index(vault)
        self._review = review
        self._person_search = person_notes is not None
        self._profiles = tuple(f"{vault.person}/{name}/" for name in person_review.PROFILES)
        self._mem_paths: list | None = None
        self._mem_ready = False
        self.tokens: list = []
        self.scope_of: list = []
        self.static: list = []
        self.stamps: list = []
        self._bm25 = None
        self._last_vec_token: tuple[str, int] | None = None
        # Review searches the active facet in memory, outside the shared work index.
        self._lexical = None if person_notes is not None else search_lexical.LexicalIndex.open(vault, self.idx)
        if self._lexical is not None:
            self.broken: dict[str, str] = dict(self._lexical.broken)
            self.vectors = search_vectors.VectorIndex(vault, _LazyPaths(self._vector_docs))
        else:
            self._init_memory(person_notes)

    def _vector_docs(self) -> list:
        if self._lexical is not None:
            try:
                return self._lexical.load_vector_docs()
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                self._fallback_memory(exc)
        if self._mem_paths is None:
            self._init_memory()
        return self._mem_paths

    def _fallback_memory(self, exc: BaseException) -> None:
        LOG.warning("Persistent lexical query failed; falling back to in-memory (%s)", exc)
        lex = self._lexical
        self._lexical = None
        if lex is not None and (search_lexical.is_corrupt_error(exc) or isinstance(exc, TypeError)):
            lex.invalidate_if_corrupt()
        self._init_memory()

    @property
    def paths(self) -> list:
        if self._mem_paths is None:
            self._init_memory()
        return self._mem_paths

    @paths.setter
    def paths(self, value: list) -> None:
        self._mem_paths = value

    @property
    def bm25(self):
        if not self._mem_ready:
            self._init_memory()
        return self._bm25

    @bm25.setter
    def bm25(self, value) -> None:
        self._bm25 = value
        self._mem_ready = True

    def _init_memory(self, person_notes: list[Path] | None = None) -> None:
        self._mem_paths, self.tokens, corpus = [], [], []
        if person_notes is None:
            hidden = person_review.review_only(self.vault, self.idx)
            entries = ((stem, p, kind) for stem, (p, kind) in self.idx.nodes.items()
                       if kind[0] not in search_lexical.EXCL and p not in hidden)
            self.broken = dict(getattr(self.idx, "broken", None) or {})
        else:
            entries = ((p.stem, p, ("person",)) for p in person_notes)
            self.broken = {}
        self.scope_of = []
        for stem, p, kind in entries:
            try:
                n = self.idx.node(p)
            except (OSError, ValueError) as e:
                self.broken[stem] = str(e)
                continue
            toks = search_lexical.document_tokens(kind, stem, n.meta.get("summary", ""),
                                                  search_lexical.index_body(n.body))
            self._mem_paths.append((stem, p, n))
            self.scope_of.append(kind[1] if kind[0] == "scope" and len(kind) > 1 else None)
            self.tokens.append(set(toks))
            corpus.append(toks)
        self._bm25 = BM25Okapi(corpus) if corpus else None
        self._mem_ready = True
        self.vectors = (search_vectors.VectorIndex(self.vault, self._mem_paths)
                        if person_notes is None else None)
        central = topology.centrality(self.vault, self.idx, exclude=hidden)[1] if person_notes is None else {}
        knowledge = [(stem, n) for stem, p, n in self._mem_paths if not placement.is_hub(p)]
        top = math.log1p(max((central.get(stem, 0.0) for stem, _ in knowledge), default=0.0))
        self.static, self.stamps = [], []
        for stem, p, n in self._mem_paths:
            hub = placement.is_hub(p)
            self.static.append(W_CENTRAL * math.log1p(central.get(stem, 0.0)) / top if top and not hub else 0.0)
            self.stamps.append(None if hub else _stamp(n.meta.get("updated")))

    def _page(self, query, k, titles, dense, path_of):
        """Apply the same policy after ranking in each backend, before cutting off the page."""
        if self._person_search:
            return titles[:k]
        if dense:
            titles = search_vectors.combine(titles, dense, len(titles) + len(dense))
        personal = self.vault.person + "/"
        exact = query.strip().casefold()
        allow_hypothesis = not self._review
        have_work = False
        page = []
        for title in titles:
            path = path_of(title)
            if path.startswith(self._profiles):
                if not allow_hypothesis:
                    continue
                allow_hypothesis = False
            if nfc(title).casefold() == exact:
                allow_hypothesis = False
            if len(page) < k:
                page.append(title)
                have_work |= not path.startswith(personal)
                if len(page) == k and (k == 1 or have_work):
                    break
            elif not path.startswith(personal):
                # Personal records filled the page. Keep the winner and the best work match.
                page.insert(1, title)
                break
        return page[:k]

    def _work_search_lexical(self, query: str, k: int, local: dict | None) -> list[dict]:
        if k <= 0:
            return []
        q = _tokens(query)
        weights = (W_RECENT, HALF_LIFE, W_CENTRAL, W_SCOPE, W_PRIMARY)
        try:
            for _attempt in range(2):
                scores, paths, by_stem, token = self._lexical.search_ranked(query, q, k, local, weights, time.time())
                dense = []
                if q and k > min(3, len(scores)):
                    if self._last_vec_token != token:
                        self.vectors.snapshot = None
                        self._last_vec_token = token
                    dense = self.vectors.nearest(query)
                    if self._lexical is None:
                        return self._work_search_memory(query, k, local)
                if dense:
                    extra = self._lexical.fetch_hits_by_stems(dense, expect_token=token)
                    if extra is None:
                        continue
                    by_stem.update(extra)
                    paths.update((title, h["path"]) for title, h in extra.items())
                    dense = [t for t in dense if t in extra]
                titles = self._page(query, k, list(scores), dense, paths.__getitem__)
                if any(t not in by_stem for t in titles):
                    by_stem = self._lexical.fetch_hits_by_stems(titles, expect_token=token)
                    if by_stem is None:
                        self.vectors.snapshot = None
                        self._last_vec_token = None
                        continue
                return [{**by_stem[t], "score": round(float(scores.get(t, 0.0)), 3)}
                        for t in titles if t in by_stem]
            return self._work_search_memory_fallback(query, k, local)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            self._fallback_memory(exc)
            return self._work_search_memory(query, k, local)

    def _work_search_memory_fallback(self, query: str, k: int, local: dict | None) -> list[dict]:
        self._lexical = None
        self._init_memory()
        return self._work_search_memory(query, k, local)

    def _work_search_memory(self, query: str, k: int, local: dict | None) -> list[dict]:
        if not self.bm25 or k <= 0:
            return []
        q = _tokens(query)
        qset = set(q)
        title_query = query.strip().casefold()
        scores = self.bm25.get_scores(q)
        scopes, primary = set((local or {}).get("scopes") or ()), (local or {}).get("primary")
        now = time.time()
        factors = [1 + c + (W_RECENT * 0.5 ** (max(0.0, now - t) / HALF_LIFE) if t is not None else 0.0)
                   + (W_PRIMARY if sc and sc == primary else W_SCOPE if sc in scopes else 0.0)
                   for c, t, sc in zip(self.static, self.stamps, self.scope_of)]
        adjusted = [(float(s) * f if s >= 0 else float(s) / f, f, (stem, p, n))
                    for s, f, (stem, p, n), toks in zip(scores, factors, self.paths, self.tokens)
                    if qset & toks or nfc(stem).casefold() == title_query]
        ranked = sorted(adjusted, key=lambda x: (
            nfc(x[2][0]) != query.strip(), nfc(x[2][0]).casefold() != title_query, -x[0], -x[1]))
        dense = []
        if self.vectors is not None and q and k > min(3, len(ranked)):
            dense = self.vectors.nearest(query)
        lexical = {item[0]: score for score, _, item in ranked}
        documents = {item[0]: item for item in self.paths}
        titles = self._page(query, k, list(lexical), dense,
                            lambda title: posix_rel(documents[title][1], self.vault.root))
        rows = [(lexical.get(title, 0.0), documents[title]) for title in titles]
        return [{
            "summary": str(n.meta.get("summary", "")),
            "title": stem,
            "path": posix_rel(p, self.vault.root),
            "id": n.id,
            "updated": str(n.meta.get("updated", "")),
            "score": round(float(score), 3),
        } for score, (stem, p, n) in rows]

    def work_search(self, query: str, k: int = 8, local: dict | None = None) -> list[dict]:
        """`local`은 `write.bindings`의 결속(`scopes`·`primary`)이다 — 그 scope의 노드를 앞으로
        당기는 순위 자질이며, 검색 관문이 아니다(헌법 11조 3항)."""
        query = nfc(query)
        if self._lexical is not None:
            rows = self._work_search_lexical(query, k, local)
        else:
            rows = self._work_search_memory(query, k, local)
        if not self._person_search:
            for hit in rows:
                if hit["path"].startswith(self._profiles):
                    hit["hypothesis"] = True
        return rows

    def view_search(self, query: str, k: int = 8, local: dict | None = None) -> list[dict]:
        """열람 검색 — 사용자에게 결과를 노출하는 검색이다(헌법 11조 3항).
        서명 표시가 폐지됐으므로 작업 검색과 같은 결과를 돌려준다. `title`은
        **노드 이름 그대로** 둔다 — 다른 도구가 `name`으로 받는 값이다."""
        return self.work_search(query, k, local)

    def expand_preview(self, text: str) -> str:
        """`[[대상]]` → `[[대상]](: summary)` 파생 표시."""
        return expand_preview(self.idx, text)


def expand_preview(idx, text: str) -> str:
    """`[[대상]]` → `[[대상]](: summary)` 파생 표시(헌법 11조 4항 · 시행령 §7 4항).

    `idx.lookup_name`을 써서 링크된 대상만 낱개로 읽는다 — 전수 파싱이나 BM25 구축을
    부르지 않고 원본 본문·CAS 해시와 분리된 읽기 전용 미리보기를 만든다."""
    def rep(m):
        name = m.group(1).strip()
        if hasattr(idx, "lookup_name"):
            live, _ = idx.lookup_name(name)
            hit = live[0] if len(live) == 1 else None
        else:
            hit = idx.nodes.get(name)
        if not hit or hit[1][0] == "person":
            return m.group(0)
        try:
            s = str(idx.node(hit[0]).meta.get("summary", "")).strip()
        except (OSError, ValueError):
            return m.group(0)   # 파싱 실패 대상은 확장하지 않는다(표시는 파생)
        return f"{m.group(0)}(: {s})" if s else m.group(0)
    parts = contract.split_code(text)
    return "".join(
        re.sub(r"\[\[([^\]#|]+)\]\](?!\(: )", rep, chunk) if i % 2 == 0 else chunk
        for i, chunk in enumerate(parts))
