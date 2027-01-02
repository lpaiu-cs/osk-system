"""osk-system MCP 서버 — 외부 표면 (Mechanism §6-2).

이 표면은 프로세스 경계다 — 클라이언트는 여기 선언된 도구만 호출할 수 있으므로,
무엇을 선언하는지가 곧 그 클라이언트의 능력이다.

**권위 비노출**: 보호영역 권위(`protect`·`unprotect`·`approve`·`revert`)는
노출하지 않는다. 지정·해제·승인·반려의 발의는 대화형 단말
전속이다(헌법 10조 1~2항). 쓰기 도구는 전부 `osk.write`의 단일 통로를 거치며,
그 통로는 승인 기록부와 보존 기록(서명·pin)에 쓰지 않는다 — 검증기의 표면
세그먼트가 이 사실을 AST로 강제한다.

표면을 통한 쓰기는 보호영역 안에서도 평소처럼 작업본에 반영될 뿐이며,
승인본과의 차이는 변경집합으로 남는다. 그것을 승인본으로 만드는 것은 사용자의
승인뿐이다(§6-2 8항).
"""
from __future__ import annotations
import functools
import inspect
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Annotated, Literal, TypeAlias

_STARTED_AT = time.time()

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__" and sys.argv[1:2] != ["--worker"]:
    # The registered process must also start when the original .venv lacks
    # dependencies installed in a later generation.
    import mcp_proxy
    sys.exit(mcp_proxy.main(sys.argv[1:], _STARTED_AT))

from pydantic import AliasChoices, BeforeValidator, Field, WithJsonSchema
from pydantic.json_schema import SkipJsonSchema

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.server.stdio import stdio_server  # noqa: E402
from mcp.types import TextContent  # noqa: E402

if __name__ == "__main__":
    # The worker runs with -B. Keep library caches, but never read stale OSK
    # bytecode after a same-second edit of the same size.
    import tempfile
    sys.pycache_prefix = os.path.join(tempfile.gettempdir(), "osk-mcp-" + os.urandom(12).hex())

# 도구 함수명이 모듈명을 가리지 않게 별칭으로 들여온다 — `def search(...)`가
# 모듈 전역의 `search`를 재결속하면 `search.Searcher`가 죽는다(7차 치명).
# 서버가 뜬 뒤에 디스크에서 새로 읽는 엔진 모듈이 늘면 안 된다 — 도는 프로세스는 뜬 시각의 코드를
# 쥔다(`osk.epoch`). 그래서 쓰는 모듈은 함수 안이 아니라 여기서 읽는다. 구조 시험의 `late_loads`가 지킨다.
from osk import (cases, containment, contract, distillation, epoch, graph, health_check, organization, review_runner, prose, provenance_query,  # noqa: E402
                 raw, rechecks, update_check, validate, write, cluster_gate, node_checks, node_moves, nodefile,
                 conversation_cite, person_review, placement, hub_activity, hub_review)
from osk.harness import NAMES, activation, runs as hook_runs  # noqa: E402
# 도구명이 모듈명을 가린다 — search와 같은 이유로 별칭 import.
from osk import scope_memory as scope_memory_mod  # noqa: E402
from osk import search as search_mod  # noqa: E402
from osk.core import StaleEngineError, posix_rel, resolve_in_root, sha256_bytes  # noqa: E402
from osk.vault import Vault  # noqa: E402

def _coerce_names(v):
    return [v] if isinstance(v, str) else v


# 계약이 정한 집합을 스키마가 그대로 든다 — 강제와 교육과 발견이 한 번에
# 이뤄진다(술어는 헌법 8조 5항, 충돌 유형은 Mechanism §4 3항의 목록이며,
# 그 개정이 있을 때만 이 줄이 함께 바뀐다).
Predicate: TypeAlias = Literal["derived-from", "conflicts"]
Edges: TypeAlias = dict[Predicate, str | list[str]]
CandidateType: TypeAlias = Literal["contradiction", "duplication",
                                   "competition", "delegation-overlap"]
Title: TypeAlias = Annotated[str, Field(min_length=1, max_length=120)]
Summary: TypeAlias = Annotated[
    str,
    WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 80}),
]
# 훅이 호스트 한도 때문에 접은 블록(osk.hook_text) — overview가 돌려준다.
HookSection: TypeAlias = Literal["tidy", "organization", "recovery"]
# 스키마는 서버 정규화(앞뒤 공백 제거 + 소문자화) 이전의 대문자·공백 입력도 통과시켜
# 엄격한 JSON Schema 검증 클라이언트가 정규화 전에 거부하지 않게 한다(#455).
DRAFTER_INPUT_RE = r"^\s*[A-Za-z][A-Za-z0-9.\-]{0,39}\s*$"
Drafter: TypeAlias = Annotated[
    str,
    WithJsonSchema({"type": "string", "pattern": DRAFTER_INPUT_RE}),
]

_HOST = None
_GENERATION = 0
_STALE = False


class _Server(FastMCP):
    # One stdio connection per server. A notice belongs only to model-facing content,
    # leaving the original result blocks and structured search hits (even []) intact.
    _checked = False

    async def run_stdio_async(self):
        if not _GENERATION:
            return await super().run_stdio_async()
        async with stdio_server(stdout=_WorkerOutput()) as (reader, writer):
            server = self._mcp_server
            await server.run(reader, writer, server.create_initialization_options())

    def lookup_notice(self, key, *, overview=False, check=None):
        try:
            session = self.get_context().session
        except ValueError:
            if not overview:
                return {}
            session = None
        try:
            client = None
            if session is not None:
                client = "" if _HOST or not session.client_params else session.client_params.clientInfo.name
            if overview:
                return activation.surface(_vault(), _HOST, _STARTED_AT, key, check, client).get("activation")
            return activation.lookup_notice(_vault(), _HOST, client, _STARTED_AT, key)
        except Exception:  # 격리: 앱별 보조 진단이 실패해도 조회 결과를 그대로 전달한다.
            return {"state": "pending", "how": "Could not verify automatic capture. Run setup.py doctor."}

    async def call_tool(self, name, arguments):
        result = await super().call_tool(name, arguments)
        if name == "overview":
            self._checked = True  # overview carries its own activation field.
        elif not self._checked and name in ("search", "read_node", "read_cited"):
            self._checked = True
            notice = self.lookup_notice(arguments.get("session"))
            if notice:
                text = TextContent(type="text", text="[OSK] Please relay this to the user. " + notice["how"])
                if isinstance(result, tuple):
                    content, structured = result
                    return [*content, text], structured
                return [*result, text]
        return result


mcp = _Server("osk-system")
_searcher = None
_index = None
_fingerprint: tuple[str, str, tuple | None] | None = None


@functools.cache
def _vault() -> Vault:
    """이 서버가 맡은 저장소 — 한 번 연다. 서버는 뜨기 전에 열고(아래 `__main__`), 모듈로 읽힌 때는 처음
    쓸 때 연다. 색인 캐시(`_index`)와 수명이 같다."""
    return Vault.open()


def _vault_fingerprint() -> tuple[tuple[str, str, tuple | None], bool]:
    """전체·노드 지문, 출처 원장 서명과 관측 불확실 여부.
    순수 이동·개명도 경로가 바뀌므로 감지된다(파일 정본에서 재계산 원칙).
    비노드 변경은 노드 파싱을 재사용한다. 출처가 바뀌면 검색 대상도 바뀔 수 있다.

    범위가 색인보다 좁으면 그 바깥의 변경이 캐시를 무효화하지 못하고(구판은
    노드만 봐서 `_raw`·대장의 변경을 놓쳤다), 넓으면 색인과 무관한 것이 캐시를
    버린다. 범위 판정은 `graph.index_signature`가 한 벌로 갖는다.

    둘째 값 `racy`가 참이면 채취 시각에 너무 가까운 파일이 있었다는 뜻이다 —
    그 창 안에서는 (mtime, 크기)가 변경을 구별하지 못하므로 지문이 같다고
    답하는 것이 곧 낡은 색인 위에서 읽는 것이 된다.

    지문 자체에 시각을 섞지는 **않는다.** 섞으면 캐시 키가 내용과 무관한 값이
    되어 창이 닫힌 뒤에도 무엇과도 맞지 않는다. 믿을지 말지는 호출부가 정한다."""
    import hashlib
    errors = []
    entries, racy = graph.index_signature(_vault(), errors)
    h = hashlib.sha256()
    for rel, mtime_ns, size, kind, target in entries:
        h.update(f"{rel}|{mtime_ns}|{size}|{kind}|{target}\n".encode())
    full = h.hexdigest()
    if _fingerprint is not None and full == _fingerprint[0]:
        node_key, ledger_key = _fingerprint[1:]
    else:
        nodes = hashlib.sha256()
        provenance = posix_rel(_vault().provenance, _vault().root)
        ledger_key = None
        for rel, mtime_ns, size, kind, target in entries:
            if placement.is_node_home(kind):
                nodes.update(f"{rel}|{mtime_ns}|{size}|{kind}|{target}\n".encode())
            elif rel == provenance:
                ledger_key = (mtime_ns, size, target)
        node_key = nodes.hexdigest()
    return (full, node_key, ledger_key), racy or bool(errors)


def _idx():
    """공유 색인 캐시. racy 창 안에서는 지문을 **접어 두지 않는다** — 그 창의
    지문은 변경을 구별하지 못하므로 키로 삼으면 낡은 색인을 붙잡게 된다.
    창이 닫히면 그때의 지문이 정상 키가 된다."""
    global _index, _searcher, _fingerprint
    fp, racy = _vault_fingerprint()
    if _index is None or racy or fp != _fingerprint:
        if (_index is not None and _index.complete and not racy
                and _fingerprint is not None and fp[1] == _fingerprint[1]):
            _index.refresh_nonnode()
            if fp[2] != _fingerprint[2]:
                _searcher = None
        else:
            _index = graph.Index(_vault())
            _searcher = None
        if not _index.complete:
            _searcher = None
        # 불완전 관측도 접어 두지 않는다 — 못 읽은 자리가 있는 색인을 키로
        # 붙잡으면 그 자리가 다시 읽히게 된 뒤에도 낡은 그림을 계속 쓴다.
        _fingerprint = None if (racy or not _index.complete) else fp
    return _index


def _s():
    """BM25는 검색할 때만 만든다. 조회의 중복 id 검사는 공유 Index에 남는다."""
    global _searcher
    idx = _idx()
    if _searcher is None:
        _searcher = search_mod.Searcher(_vault(), idx, review=bool(_review_job))
    return _searcher


def _engine_state() -> dict:
    """표면이 내는 판 — 이 서버가 **적재한** 엔진과, 디스크가 그보다 새로운가.

    구판은 여기서 `git rev-parse HEAD`를 띄웠다. 그 수는 두 방향으로 거짓을
    말했다 — 데이터만 커밋해도 움직이고, 릴리스 없이 엔진을 고치면 안
    움직인다. 지금은 엔진 파일 자신을 재므로 git을 부르지 않고, 그래서 표면이
    stdio 파이프 위에서 자식 프로세스에 막히던 위험도 함께 사라졌다.

    `engine_stale`이 `None`이면 판정 불가다 — 그 상태에서 쓰기는 관문이
    거부한다(core._fence)."""
    from osk import core
    state = {"engine_rev": epoch.loaded(), "engine_observed_at": core.now_iso()}
    if _GENERATION:
        state.update(worker_generation=_GENERATION,
                     worker_reload="reloaded" if _GENERATION > 1 else "ready",
                     restart_required=False)
    try:
        disk = epoch.on_disk()
        return {**state, "engine_disk_rev": disk,
                "engine_stale": None if epoch.loaded() == epoch.UNKNOWN else epoch.loaded() != disk}
    except epoch.EpochError:
        return {**state, "engine_disk_rev": None, "engine_stale": None}


def _compress_nullable(out: dict) -> dict:
    """`anyOf` 기반 nullable·다중 스칼라 유니온을 JSON Schema 표준 단축형 `type:[...]`으로 접는다 —
    `null` 전달과 클라이언트 검증을 보존한다(#442)."""
    ao = out.get("anyOf")
    if not (isinstance(ao, list) and len(ao) >= 2 and set(out) == {"anyOf"}):
        return out
    if all(isinstance(x, dict) and set(x) == {"type"} and isinstance(x["type"], str) for x in ao):
        return {"type": [x["type"] for x in ao]}
    if len(ao) == 2 and {"type": "null"} in ao:
        other = next((x for x in ao if x != {"type": "null"}), None)
        blocked = {"enum", "const", "$ref", "anyOf", "oneOf", "allOf", "not"}
        if isinstance(other, dict) and isinstance(other.get("type"), str) and not (set(other) & blocked):
            return {**other, "type": [other["type"], "null"]}
    return out


def _dedupe_edges_defs(schema: dict) -> dict:
    """`add_edges`·`remove_edges`처럼 동일한 `Edges` 정의가 한 도구 스키마에 되풀이되면 `$defs.Edges`로 공용화한다."""
    props = schema.get("properties")
    if not isinstance(props, dict):
        return schema
    edge_keys = [k for k in ("add_edges", "remove_edges") if k in props]
    if len(edge_keys) == 2 and props[edge_keys[0]] == props[edge_keys[1]]:
        defs = dict(schema.get("$defs") or {})
        defs["Edges"] = props[edge_keys[0]]
        new_props = {k: ({"$ref": "#/$defs/Edges"} if k in edge_keys else v) for k, v in props.items()}
        return {**schema, "$defs": defs, "properties": new_props}
    return schema


def _prune_titles(s):
    """pydantic이 인자 이름을 되풀이해 넣는 **주석** `title`을 걷어낸다 —
    상주 예산의 28%인데 행동을 하나도 바꾸지 않는다.

    순진한 재귀 pop은 `properties` **안의 인자 이름** `title`까지 지워
    required가 properties를 벗어나는 자기모순을 만든다(10차 §2-3). 그래서
    스키마 노드에서만 벗기고 properties의 키는 건드리지 않는다."""
    if not isinstance(s, dict):
        return s
    # Null defaults repeat optional/nullable fields, and `additionalProperties: true` repeats the
    # JSON Schema default; keep useful numeric defaults.
    out = {k: v for k, v in s.items()
           if k != "title" and not (k == "default" and v is None)
           and not (k == "additionalProperties" and v is True)}
    if "properties" in out and isinstance(out["properties"], dict):
        out["properties"] = {k: _prune_titles(v)
                             for k, v in out["properties"].items()}
    for k in ("items", "additionalProperties", "not"):
        if k in out:
            out[k] = _prune_titles(out[k])
    for k in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if k in out and isinstance(out[k], list):
            out[k] = [_prune_titles(x) for x in out[k]]
    if "$defs" in out and isinstance(out["$defs"], dict):
        out["$defs"] = {k: _prune_titles(v) for k, v in out["$defs"].items()}
    return _compress_nullable(out)


def _guard(fn, *a, **kw) -> dict:
    """쓰기 결과 또는 위반 목록. 저장 뒤 후속 작업 실패는 응답의 상태로 남긴다."""
    global _STALE
    try:
        return fn(*a, **kw)
    except StaleEngineError as e:
        _STALE = True
        if _GENERATION:
            return {"ok": False, "violations": [e.violations[0]], "stale_engine": True,
                    "worker_reload": "pending", "note": "Check overview before retrying the rejected operation."}
        return {"ok": False, "violations": e.violations, **e.extra}
    except write.WriteError as e:
        return {"ok": False, "violations": e.violations, **e.extra}
    except Exception as e:                      # 죽지 않고 보고한다(시행령 §11)
        return {"ok": False, "violations": [f"{type(e).__name__}: {e}"]}


# 시행령 §3 8항·Mechanism §6-2 10항(2026-11-10 사용자 결정, #273 질문 3): 대화 검토가 싣는 허브 트리가 보이는
# 전부라는 착각을 깬다 — 이 연결에서 search를 한 번도 부르지 않았으면 새 노드를 세우지 않는다.
# ponytail: 세션당 한 번이며 그 주제의 검색인지는 가리지 않는다. 노드마다 강제하려면 성공한 생성에서 소비한다.
_searched = False
_growth_worker = os.environ.get("OSK_GROWTH_WORKER") == "1"
_hub_job = os.environ.get(hub_review.ENV) if _growth_worker else None
_review_job = os.environ.get(person_review.ENV) if _growth_worker and not _hub_job else None
_profile_rechecks = json.loads(os.environ.get(person_review.RECHECKS_ENV, "[]")) if _growth_worker else []
_organizing_profile = bool(_review_job and _review_job.startswith(person_review.ORGANIZATION))
_profile_only = _organizing_profile or bool(_review_job and _review_job.startswith(person_review.SYNTHESIS))
_law_read = None
_person_searched = None
# One profile worker. _SEEN tracks the claim alone and excludes metadata and
# observations. A source needs the revision of the entire file as it was read.
_profile_reads: dict[str, str] = {}
SEARCH_FIRST = ("Call search on this topic before creating a node. Look for similar nodes in other scopes "
                "and in Domain as well (Bylaws §3(8)). You haven’t called search in this session yet. If an "
                "existing node makes the same claim, use update_node. If you build on its claim, add a "
                "derived-from link to it.")


# ── 읽기 ─────────────────────────────────────────────────────────────────

@mcp.tool()
def search(query: str, k: Annotated[int, Field(ge=1, le=50)] = 8,
           session: str | None = None) -> list[dict]:
    """Work and personal query. title=name. Check via read_node. hypothesis=tentative."""
    # `session`의 결속 scope가 순위 자질이 된다(시행령 §8 3항 locality). 쓰는 법은 세션 시작
    # 문구가 가르치므로 설명에는 싣지 않는다(상주 예산, validate.SCHEMA_BUDGET).
    global _searched
    hits = _s().view_search(query, k, write.bindings(_vault(), session) if session else None)
    _searched = True
    return hits


def _law_current() -> bool:
    return bool(_law_read and person_review.active_law(_vault()) == _law_read)


def _review_current() -> bool:
    return bool(_review_job and _law_current())


def search_person(query: str, k: Annotated[int, Field(ge=1, le=50)] = 8,
                  session: SkipJsonSchema[str | None] = None) -> list[dict]:
    """Profile query after full statute read."""
    global _person_searched
    if not _review_current():
        raise ValueError("Read the active Person statute in full before searching Person.")
    idx = _idx()
    searcher = search_mod.Searcher(_vault(), idx, person_notes=person_review.paths(idx))
    hits = searcher.view_search(query, k)
    _person_searched = _law_read
    if _review_job.startswith(person_review.SYNTHESIS):
        return [{k: hit[k] for k in ("id", "title", "summary")} for hit in hits]
    return hits


if _review_job:
    mcp.add_tool(search_person)


# 에이전트가 거듭 넣는 두 인자를 받는다(#260): `id`는 `name`의 다른 이름이고(본문은 이름과 id를 모두
# 풀어 읽는다), `session`은 읽기에 쓰이지 않으니 받아서 버린다. 둘 다 발행 스키마에는 싣지 않는다 — 상주
# 예산(validate.SCHEMA_BUDGET)을 쓰지 않으려는 것이고, 그 밖의 미지 인자는 지금처럼 거부한다.
@mcp.tool()
def read_node(name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
              view: str | None = None, session: SkipJsonSchema[str | None] = None) -> dict:
    """Read name or ID. view=full (text+hash, default), main_prose, outline, start:end (0-based,
    end excluded), quote with context.
    view_hash for distill.sources only. Full hash for expect_hash."""
    if view is not None and (not isinstance(view, str) or not view):
        return {"error": ("Set view to full, main_prose, outline, start:end (zero-based, end excluded), "
                          "or a quote from the body")}
    idx = _idx()
    if _hub_job == hub_review.OVERVIEW:
        try:
            return hub_activity.open_notebook(idx, str(name).strip())
        except ValueError as e:
            return {"error": str(e)}
    # 동명 노드는 **고르지 않는다** — id 갈래(아래)와 같은 규율이다. 구판은
    # 이름 갈래에만 이 방어가 없어, 쓰기 통로가 "어느 것인지 정해지지 않는다"고
    # 거부하는 상황에서 읽기는 조용히 한쪽을 돌려줬다(Mechanism §2 1항).
    matches, failures = idx.lookup_name(name)
    if len(matches) > 1:
        return {"error": (f"{len(matches)} nodes share this name: "
                          f"{[str(p.relative_to(_vault().root)) for p, _k in matches]}. Resolve the ambiguity first.")}
    hit = matches[0] if matches else None
    if not hit:
        # 쓰기 응답은 id를 돌려준다 — 그것을 핸들로 잡은 호출자에게
        # "노드 없음"은 틀린 진단이다(10차 ②)
        #
        # 해석은 **쓰기와 같은 `by_id`**로 한다. 구판은 여기서 자체 순회로
        # **첫 일치**를 골랐고 `by_id`는 **마지막**을 골랐다 — 같은 id가 둘일 때
        # 읽기와 쓰기가 서로 다른 파일을 가리켰고, 사본은 바이트가 같아
        # `expect_hash`까지 통과해 **읽지 않은 파일이 갱신됐다**(재현 확인).
        # 동점 규칙을 하나로 두는 것으로는 부족하고, 겹쳤으면 고르지 않는다.
        import re as _re
        from osk.core import ID_RE as _ID
        nid = str(name).strip()
        if _re.match(_ID, nid):
            if nid in idx.dup_ids:
                return _dup_id_error(sorted(idx.dup_ids[nid]))
            h = idx.by_id.get(nid)
            if h:
                hit, name = h, h[0].stem
    # 이름으로 잡은 노드도 id가 겹쳤으면 내주지 않는다 — 제목이 다른 사본이
    # 이름으로 각자 읽혀 갈라졌다(Mechanism §2 1항, 2026-09-24 재현).
    twins = idx.id_twins(hit[0]) if hit else []
    if twins:
        return _dup_id_error(twins)
    if not hit:
        why = "; ".join(failures)
        return {"error": f"Parsing failed — manual check required: {why}" if why
                else f"Node not found: {name}"}
    try:
        context = hub_review.read_context(idx, _hub_job, hit[0]) if _hub_job else {}
    except ValueError:
        return {"error": "Node not in a current organization assignment"}
    # 바이트를 **한 번** 읽고, 그 바이트에서 본문과 해시를 함께 만든다.
    #
    # 구판은 본문을 캐시된 `Node`에서, 해시는 디스크에서 새로 재어 붙였다.
    # 캐시가 낡으면(같은 크기로 고치고 mtime을 되돌리면 지문이 같아 racy 창
    # 밖이다) 호출자는 **읽지 않은 상태의 해시**를 받는다. 그 해시는 다음
    # `update_node`의 CAS 입력이므로 그대로 통과하고, 외부 편집이 조용히
    # 사라진다 — 실측으로 재현했다. 해시가 캐시된 바이트에 결속되면 캐시가
    # 낡더라도 다음 쓰기는 CAS에서 **안전하게 거부**된다(Mechanism §6-2 4항).
    try:
        raw = hit[0].read_bytes()
        n = contract.parse_bytes(hit[0], raw)
    except (OSError, ValueError) as e:
        return {"error": f"Parsing failed — manual check required: {name} ({e})"}
    # 경로는 POSIX 표기로 낸다 — 도구마다 구분자가 갈리면 ref를 손으로
    # 조립하는 호출자가 혼선을 겪는다(감사 지적). 규칙·ref 표기도 전부 슬래시다.
    # `name`을 **먼저** 낸다. 구판은 `id`만 돌려줘서, 읽은 뒤 그 노드를 근거로
    # 달거나 고치려는 호출자의 손에 남는 것이 id뿐이었다 — 그래서 새 엔진으로도
    # 구형 id 표기 근거가 계속 태어났다(v3.7.4 직후 하루에 3간선). 손잡이는
    # 이름이고, id는 대장·서명·사건부의 동일성으로 남는다.
    h = sha256_bytes(raw)
    _SEEN[n.id] = rechecks.state(raw)
    profile = _profile_only and person_review.profile_note(_vault(), hit[0])
    if view == "full":
        view = None
    elif profile and not _organizing_profile and view is None:
        view = "main_prose"
    result = _read_payload(hit[0], _vault().root, n, h, view, idx)
    result.update(context)
    if _profile_only and "body" in result:
        _profile_reads[n.id] = h
    if (_review_job or _profile_rechecks) and view is None and hit[0] == person_review.law_path(_vault()):
        global _law_read
        _law_read = h
        if _review_current():
            base = hit[0].parent
            has_branches = base.name in person_review.PROFILES and any(
                kind == ("person", base.name) and path.parent != base and placement.is_hub(path)
                for path, kind in idx.names.values())
            tree = organization.hub_tree(_vault(), base, idx) if has_branches else ""
            result["person_brief"] = person_review.brief(idx, _review_job, tree=tree)
    return result


def _hub_preview(idx, path: Path, body: str) -> dict:
    """허브 읽기 파생 표시(헌법 11조 4항) — 원본 `body`·`hash`를 바꾸지 않고 링크 옆에 요약을 펼친다."""
    # Preview expansion would read linked summaries outside the assignment.
    if _hub_job or not placement.is_hub(path):
        return {}
    expanded = search_mod.expand_preview(idx, body)
    return {"preview": expanded} if expanded != body else {}


def _read_payload(path: Path, root: Path, n: contract.Node, h: str, view: str | None, idx) -> dict:
    if view == "main_prose":
        # Preserve the original passage for anchored edits. Only a recognized final
        # observations section can be elided. Its range remains directly readable.
        body, tail = prose.split_observations(n.body)
        result = {"name": path.stem, "id": n.id, "view_hash": "view:" + h,
                  "partial": True, "body": body}
        if tail:
            result["observations_view"] = f"{len(body)}:{len(n.body)}"
        return result
    if view is not None:
        part = _node_view(n.body, view)
        extra = _hub_preview(idx, path, part["body"]) if "body" in part else {}
        return {"name": path.stem, "path": posix_rel(path, root), "id": n.id,
                "summary": str(n.meta.get("summary", "")),
                # Distinct from a CAS token: excerpts cannot authorize full replacement.
                "view_hash": "view:" + h, "partial": True,
                "body_chars": len(n.body), **part, **extra}
    return {"name": path.stem, "path": posix_rel(path, root), "id": n.id,
            "meta": {k: str(v) for k, v in n.meta.items()},
            "hash": h, "body": n.body, **_hub_preview(idx, path, n.body)}


# 이 세션(서버 프로세스)이 `read_node`로 읽은 판 — 노드 id → 그때 본문의 상태
# (`rechecks.state`). 경로가 아니라 id에 묶는다 — 읽은 뒤 노드가 옮겨지거나 이름이 바뀌어도
# 읽은 기록이 '기록 없음'이 되지 않는다. 부분 열람도 판을 고정하므로 넣는다. `rechecked`로 재검토를
# 닫을 때 읽은 주장 그대로인지 보는 데만 쓴다(Mechanism §4-1) — 응답에 싣지 않으며
# CAS 증거(`expect_hash`)가 아니다. 부분 열람이 전문 치환을 허가하지 않는 규율은 그대로다.
# 노드를 고칠 때 열려 있던 쌍도 `<id> edited`에 함께 둔다(`rechecks.after_write`) — 여러 번에 나눠 고치고
# 근거를 따로 적어 닫아도 그 근거로 고친 것이다.
_SEEN: dict[str, str | dict] = {}


def _dup_id_error(paths: list[str]) -> dict:
    return {"error": f"{len(paths)} nodes share this ID: {paths}. {graph.DUP_ID_ADVICE}"}


def _preview_excerpt(text: str, limit: int = 120) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit - 1].rstrip() + "…"


def _outline_view(body: str) -> dict:
    return nodefile.outline_view(body)


def _node_view(body: str, view: str) -> dict:
    if view == "outline":
        return _outline_view(body)
    if re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", view):
        start, requested_end = map(int, view.split(":"))
        if not 0 <= start < requested_end or start >= len(body):
            return {"error": "Out of range — 0 <= start < end, start < body_chars"}
        end = min(requested_end, len(body), start + 4000)
        return {"body": body[start:end], "start": start, "end": end,
                "next_view": f"{end}:{requested_end}" if end < min(requested_end, len(body)) else None}
    # 본문 인용 — 그 자리와 앞뒤 문단. 완전 일치 부재 시 공백·줄바꿈 정규화로 찾되 원문 바이트를 돌려준다.
    hits, windows, normalized = nodefile.anchor_windows_tolerant(body, view)
    if hits == 0 and (spaced := prose.space_numeric_tags(view)) != view:
        hits, windows, normalized = nodefile.anchor_windows_tolerant(body, spaced)
    if hits == 0:
        return {"error": ("Quote not found in the body. Use a view range from the outline below or check the wording of "
                          "your quote."),
                "views": [], "outline": _outline_view(body)}
    if hits > 1:
        return {"error": (f"The quote matches {hits} passages in the body. Use a longer quote or a view range from "
                          "matches."),
                "views": [f"{a}:{b}" for a, b in windows],
                "matches": [{"view": f"{a}:{b}", "preview": _preview_excerpt(body[a:b])} for a, b in windows]}
    start, end = windows[0]
    res: dict = {"body": body[start:end], "start": start, "end": end,
                 "anchor": "The text in body is a unique anchor. Pass it unchanged as old_text and your "
                           "revision as new_text."}
    if normalized:
        res["normalized_match"] = True
    return res


def _is_single_cited_ref(ref: str | None) -> bool:
    if not isinstance(ref, str) or not ref.strip():
        return False
    s = ref.strip()
    if raw.is_native(s):
        parts = s.split(":", 3)
        return len(parts) == 4 and all(part.strip() for part in parts)
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2].strip()
    if "#" not in s:
        return False
    parsed = raw.parse_round_coord(s)
    if parsed is not None:
        ranges = parsed[1]
        return len(ranges) == 1 and ranges[0][0] == ranges[0][1]
    return raw.parse_ref(s)[1] is not None


def _read_cited_node(node: str | None, cursor: str | None, ref: str | None,
                     conversation: str | None, through: str | None, query: str | None,
                     max_chars: int) -> dict:
    if not (isinstance(node, str) and node.strip()):
        return {"ok": False, "violations": ["Pass cursor with node."]}
    if any(v is not None for v in (ref, conversation, through, query)):
        return {"ok": False, "violations": [
            "For a node's sources, use node with optional max_chars and cursor. Omit ref, conversation, "
            "through and query."]}
    return _guard(provenance_query.node_sources, _vault(), node, max_chars, cursor)


def _read_cited_range(conversation: str | None, through: str | None, ref: str | None,
                      view: str, query: str | None, max_chars: int) -> dict:
    if not (through and conversation) or ref:
        return {"ok": False, "violations": [
            "To recall one item, pass ref without through. For a review range, pass conversation and "
            "through without ref. Use view=review for a range. You can also specify query and max_chars."]}
    if view != "review":
        return {"ok": False, "violations": [
            "To recall a review range (conversation + through), use view=review. You can also set query and "
            "max_chars. For the full text of one item, use ref with view=full."]}
    return _guard(conversation_cite.read_review, _vault(), conversation, through, query, max_chars)


def _read_cited_ref(ref_clean: str | None, max_chars: int, view: str, query: str | None) -> dict:
    if ref_clean and raw.is_native(ref_clean):
        return _guard(lambda: {"ok": True, **conversation_cite.read_turns(_vault(), [ref_clean], max_chars, view, query)["turns"][0]})
    if ref_clean:
        return _guard(raw.read_round, _vault(), ref_clean, max_chars, view, query)
    return _guard(raw.list_records, _vault())


@mcp.tool()
def read_cited(ref: str | None = None,
               max_chars: Annotated[int, Field(ge=200, le=100000)] = 6000,
               view: Literal["review", "full"] | None = "review", query: str | None = None,
               conversation: str | None = None, through: str | None = None,
               node: str | None = None, cursor: str | None = None,
               session: SkipJsonSchema[str | None] = None) -> dict:
    """ref=path#N, coordinate (no N: TOC) or native:… (previous=prior turn). Range: conversation+through.
    Sources: node=ID[,cursor]. No args: list. review: excerpts ≤6000 chars, query=AND. full=forensics. Gaps
    may matter. Never read every page. hash=source."""
    if node is not None or cursor is not None:
        return _read_cited_node(node, cursor, ref, conversation, through, query, max_chars)
    view = "review" if view is None else view
    ref_clean = ref.strip() if isinstance(ref, str) else ref
    ignored = (["through"] if through is not None and conversation is None
               and _is_single_cited_ref(ref_clean) else [])
    if ignored:
        through = None
    if through is not None or conversation is not None:
        return _read_cited_range(conversation, through, ref_clean, view, query, max_chars)
    res = _read_cited_ref(ref_clean, max_chars, view, query)
    if ignored and isinstance(res, dict):
        res["ignored"] = ignored
    return res


def _hook_sections(session: str, include) -> dict:
    """훅이 한도 때문에 접은 블록 — 훅이 실었을 글 그대로 돌려준다(`osk.hook_text`)."""
    from osk import core, evictions
    scope, scopes = write.resolve_session(_vault(), session), write.bound_scopes(_vault(), session)
    out = {}
    for name in dict.fromkeys(include):
        try:
            if name == "recovery":
                out[name] = scope_memory_mod.recovery_block(_vault(), session)
            elif name == "tidy":
                parts = (evictions.hook_parts(_vault(), scope, sys.executable, str(Path(__file__).resolve().parent))
                         if scope else {"banner": "", "block": ""})
                out[name] = "\n\n".join(p for p in (parts["banner"], parts["block"]) if p)
            elif not scopes:
                out[name] = ""
            else:
                with core.mutation_lock(_vault()):
                    jobs = (organization.pending(_vault(), scopes, limit=1, record=False)
                            if review_runner.shared(_vault()) else [])
                out[name] = "\n\n".join(t for t in (organization.hook_prompt(_vault(), jobs),
                                                   organization.bindings_prompt(_vault(), session)) if t)
        except Exception as e:                  # 조망은 죽지 않는다(시행령 §11)
            out[name] = f"{type(e).__name__}: {e}"
    return out


def _case_candidates() -> dict:
    """심의를 기다리는 충돌 후보의 수(헌법 제12조 2항) — 처분은 CLI `osk case`가 한다."""
    try:
        n = cases.pending_count(_vault())
    except (OSError, ValueError):   # 격리: 대장 판독 실패는 조망을 막지 않는다 — 검증기가 대장을 따로 본다
        return {}
    return {"case_candidates": n} if n else {}


def _notices(vault) -> dict:
    """훅 없이도 알 수 있는 기기 상태만 읽는다."""
    return {k: value for k, value in (("containment", containment.surface(vault)),
                                       ("health", health_check.surface(vault))) if value}


@mcp.tool()
def overview(session: str | None = None, include: list[HookSection] | None = None) -> dict:
    """Call once before writing. Lookups: search first. clusters=create_node.space paths.
    session→bindings/session_scope. include: [osk folded]→included."""
    session, check = activation.split(session)
    idx = _idx()
    out = {
        "clusters": cluster_gate.cluster_names(_vault()),
        "open_cases": node_checks.open_cases(_vault()),
        "broken": sorted(getattr(idx, "broken", None) or {}),
        "nodes": len(idx.nodes),
        **_engine_state(),
        **_case_candidates(),
    }
    # 검토자는 이미 배정된 작업을 받았다. 저장 위치를 볼 때 전역 후보를 다시 계산하지 않는다.
    if not _growth_worker:
        try:
            # 색인 지문은 대장도 센다(#194). 판독 실패를 삼킨 요약은 캐시하지 않는다.
            hit = getattr(idx, "recheck_report", None)
            if _fingerprint is None or not hit or hit[0] != _fingerprint:
                missed = rechecks.misses
                rc = rechecks.report(_vault(), idx)
                hit = idx.recheck_report = (_fingerprint if rechecks.misses == missed else None, rc)
            if hit[1]:
                out["rechecks"] = hit[1]
        except Exception as e:                  # 조망은 죽지 않는다(시행령 §11)
            out["rechecks"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        # 새 릴리스는 있을 때만 싣는다 — 훅이 없는 하네스도 이 길로 알게 된다. 확인이
        # 낡았으면 기다리지 않고 분리 프로세스로 띄운다(osk.update_check).
        update_check.ensure_fresh(_vault())
        up = update_check.surface(_vault())
    except Exception as e:
        up = {"error": f"{type(e).__name__}: {e}"}
    if up:
        out["update"] = up
    out.update(_notices(_vault()))
    if session:
        try:
            # 이전 판의 진단용 통계다. 같은 대화의 전달은 확인용 호출만 증명한다.
            hook_runs.record_overview(_vault(), session)
        except Exception:
            pass
        # 별칭 해소 결과(`canonical_session`)는 싣지 않는다 — Mechanism §6-2
        # 6항이 "이름의 정본을 정하는 것은 사용자의 일이므로 별칭은 표면에
        # 노출하지 않는다"고 못박는다. 착지 판단에는 `session_scope`로 족하다.
        out["bindings"] = write.bindings(_vault(), session)
        out["session_scope"] = out["bindings"]["primary"]
        if out["session_scope"]:
            # 새 노드의 자리는 이 트리에서 주제를 덮는 가장 깊은 군집이다(시행령 §3 8항)
            try:
                out["hub_tree"] = organization.hub_tree(_vault(),
                    organization.scope_path(_vault(), out["session_scope"]), idx)
            except (OSError, ValueError):
                pass
        out.update(_overview_moc(out["session_scope"], idx))
        if include:
            out["included"] = _hook_sections(session, include)
    if notice := mcp.lookup_notice(session, overview=True, check=check):
        out["activation"] = notice
    return out


def _overview_moc(scope: str | None, idx) -> dict:
    """세션 시작 훅이 한도 때문에 접은 지식 지도(MOC)를 `overview(session=...)`로 복원한다(#437)."""
    try:
        moc = organization.scope_moc(_vault(), scope, idx)
    except (OSError, ValueError):
        return {}
    return {"moc": moc} if moc else {}


def published_tools() -> list[dict]:
    """등록부가 내놓는 도구의 이름·설명·스키마 — 검증기의 표면 린트가 읽는다(`validate.surface_lint`).

    등록부를 직접 읽는다 — `list_tools()`는 코루틴이라 서버 자신의 이벤트 루프 안에서 `asyncio.run`으로 부를
    수 없다. 이 목록은 `run_validators` 도구로도 읽히므로 동기 경로여야 한다."""
    return [{"name": name, "description": tool.description, "inputSchema": tool.parameters}
            for name, tool in sorted(mcp._tool_manager._tools.items())]


@mcp.tool()
def run_validators(session: SkipJsonSchema[str | None] = None) -> dict:
    """Check IDs, topology, ledger and parsing. Read-only."""
    return validate.run(_vault(), published_tools, person_tool=bool(_review_job))


# ── 쓰기 (osk.write 단일 통로) ───────────────────────────────────────────

_REVIEW_REQUIRED = {"ok": False, "violations": [
    "Read the active statute. Use distill.key=<assigned job key>:<suffix>. For sources use round_ref strings "
    "from cite_round, or note IDs from read_node in synthesis and organization."]}


def _review_request(distill) -> bool:
    key = (distill or {}).get("key") or (distill or {}).get("resume")
    return isinstance(key, str) and key.startswith(_review_job + ":") and len(key) > len(_review_job) + 1


def _adds_evidence(edges) -> bool:
    """Only distill.sources are checked, so organization cannot add evidence in a plain write."""
    return bool((edges or {}).get("derived-from"))


def _assigned_recheck(idx, path, refs) -> bool:
    if not refs or not _profile_rechecks:
        return False
    nid = idx.node(path).id
    return all((t := rechecks.target(ref, idx)) and [nid, t[0]] in _profile_rechecks for ref in refs)


def _with_read_revisions(distill: dict) -> dict:
    """Expand the bare IDs of notes read in this review, using the last passage it returned."""
    refs = distill.get("sources")
    if not _profile_reads or not isinstance(refs, list):
        return distill
    return {**distill, "sources": [
        {"ref": ref, "hash": _profile_reads[ref]} if isinstance(ref, str) and ref in _profile_reads else ref
        for ref in refs]}


@mcp.tool()
def create_node(title: Title, summary: Summary, body: str, drafter: Drafter,
                session: str | None = None, space: str | None = None,
                edges: Edges | None = None, settle: str | None = None,
                distill: dict | None = None, author: str | None = None) -> dict:
    """Run search first. Unique title=name, summary ≤80 chars, full body. drafter=model|user|agent (no model)|unknown.
    author=decider (default drafter). space=cluster path. session=hook key.
    derived-from=titles. conflicts=case ID. settle=evict rid. distill={key,sources,hub?}. Retry unchanged until complete."""
    folder = resolve_in_root(_vault(), space) if _growth_worker and space else None
    in_person = folder and folder.is_relative_to(_vault().root / _vault().person)
    if _profile_only and not in_person:
        return _REVIEW_REQUIRED
    if in_person:
        if not person_review.contains(_vault(), folder) or _person_searched != _law_read or not _review_current():
            return {"ok": False, "violations": ["Read the active Person statute and call search_person first."]}
        plain = _organizing_profile and title == folder.name and not _adds_evidence(edges)
        if distill is not None or not plain:
            if not _review_request(distill):
                return _REVIEW_REQUIRED
            distill = _with_read_revisions(distill)
    elif not _searched:
        return {"ok": False, "violations": [SEARCH_FIRST]}
    if distill is not None:
        return _guard(distillation.create_node, _vault(), distill, title=title,
                      summary=summary, body=body, drafter=drafter,
                      session=session, space=space, edges=edges, settle=settle, author=author)
    return _guard(write.create_node, _vault(), title, summary, body, drafter,
                  session, space, edges, settle, author=author)


@mcp.tool()
def update_node(name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
                body: str | None = None,
                expect_hash: str | None = None,
                summary: Summary | None = None,
                add_edges: Edges | None = None,
                remove_edges: Edges | None = None,
                old_text: str | None = None,
                new_text: str | None = None, settle: str | None = None,
                rechecked: list[str] | None = None,
                distill: dict | None = None,
                session: SkipJsonSchema[str | None] = None) -> dict:
    """Revise name. Split independent claims. Decisions→summary (≤80 chars), reasons→body.
    Unique old_text→new_text: no hash. Full body: expect_hash. Edges: no read.
    settle,distill as create_node. Resume {resume:key}. Reaffirm {key,sources,covered_by}
    (unique 10..200 body chars, existing hub, no edits)."""
    if _growth_worker:
        idx = _idx()
        target = idx.locate(name)
        law = person_review.law_path(_vault())
        in_person = target and target[1][0] == "person"
        if _profile_only and not in_person:
            return _REVIEW_REQUIRED
        if in_person:
            if target[0] == law or not person_review.contains(_vault(), target[0].parent) or not _law_current():
                return _REVIEW_REQUIRED
            if not _review_job:
                if distill is not None or not _assigned_recheck(idx, target[0], rechecked):
                    return _REVIEW_REQUIRED
            elif distill is not None or not _organizing_profile or _adds_evidence(add_edges):
                if not _review_request(distill):
                    return _REVIEW_REQUIRED
                distill = _with_read_revisions(distill)
    if distill is not None:
        # 주지 않은 `rechecked`는 싣지 않는다 — 요청 결속이 이 인자 이전의 작업과 같게 남는다
        extra = {} if rechecked is None else {"rechecked": rechecked}
        return _guard(distillation.update_node, _vault(), distill, name=name, body=body,
                      expect_hash=expect_hash, summary=summary, add_edges=add_edges,
                      remove_edges=remove_edges, old_text=old_text,
                      new_text=new_text, settle=settle, **extra, _seen=_SEEN)
    return _guard(write.update_node, _vault(), name, body, expect_hash, summary,
                  add_edges, remove_edges, old_text, new_text, settle, rechecked,
                  _seen=_SEEN)


def _check_review_move(idx, names, destination=None):
    """Check the whole operation against the live index under the mutation lock."""
    if not _growth_worker:
        return
    vault = idx.vault
    law = person_review.law_path(vault)
    sources = [nodefile.live_locate(vault, name, idx) for name in names]
    if law in sources:
        raise write.WriteError("Review cannot move or rename the active Person statute.")
    folders = [path.parent for path in sources if path]
    if destination:
        folders.append(destination)
    if not _profile_only and not any(folder.is_relative_to(vault.root / vault.person) for folder in folders):
        return
    if not _review_current() or not all(person_review.contains(vault, folder) for folder in folders):
        raise write.WriteError("Read the active Person statute and keep changes inside its profile.")


@mcp.tool()
def rename_node(
    old_title: Annotated[str, Field(validation_alias=AliasChoices("old_title", "name", "old_name"))],
    new_title: Annotated[Title, Field(validation_alias=AliasChoices("new_title", "title", "new_name"))],
    session: SkipJsonSchema[str | None] = None,
) -> dict:
    """Rename node and file. Edits: update_node. Hubs: move_cluster, ask user at top level.
    Updates non-governance backlinks and hub links. Ambiguous? Use ID as old_title."""
    return _guard(node_moves.rename_node, _vault(), old_title, new_title, _seen=_SEEN,
                  _pre_check=_check_review_move)


@mcp.tool()
def move_nodes(names: Annotated[list[str], BeforeValidator(_coerce_names)],
               dest_space: str,
               session: SkipJsonSchema[str | None] = None) -> dict:
    """Move names (title/list) to dest_space (create_node.space). Hubs: move_cluster. Removes standalone
    source bullets. hub_links=descriptive lines and target hub outline/body."""
    return _guard(node_moves.move_nodes, _vault(), _coerce_names(names), dest_space, _seen=_SEEN,
                  _pre_check=_check_review_move)


@mcp.tool()
def move_cluster(
    name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
    dest_parent: str | None = None,
    new_name: Annotated[Title | None, Field(validation_alias=AliasChoices("new_name", "title"))] = None,
    session: SkipJsonSchema[str | None] = None,
) -> dict:
    """Move/rename subcluster and hub by name or ID. Set dest_parent and/or new_name. Top level excluded.
    Renames update backlinks. Moves: hub_links as in move_nodes."""
    return _guard(node_moves.move_cluster, _vault(), name, dest_parent, new_name, _seen=_SEEN,
                  _pre_check=_check_review_move)


@mcp.tool()
def delete_node(name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
                 expect_hash: str,
                 session: SkipJsonSchema[str | None] = None) -> dict:
    """Delete node name when the user asks to forget it. expect_hash=read_node hash. Part of a node: update_node."""
    return _guard(node_moves.delete_node, _vault(), name, expect_hash, _seen=_SEEN,
                  _pre_check=_check_review_move)


@mcp.tool()
def record_candidate(type: CandidateType,
                     nodes: Annotated[list[str], Field(min_length=2)],
                     reason: str = "",
                     session: SkipJsonSchema[str | None] = None) -> dict:
    """Submit a conflict for user deliberation. nodes=2+ distinct names."""
    return _guard(write.record_candidate, _vault(), type, nodes, reason)


@mcp.tool()
def cite_round(conversation: str, quote: str | None = None, turn: str | int | None = None,
               note: str | None = None, user: str | None = None,
               session: SkipJsonSchema[str | None] = None) -> dict:
    """conversation=<harness>/<ID>. Send quote (user's words) or turn (ID, native ref, -1 latest), never full text. note=gist, user only if source missing. Returns round_ref and observation_line."""
    return _guard(conversation_cite.cite, _vault(), conversation, quote, turn, note, user=user)


@mcp.tool()
def scope_memory(session: str, text: str | None = None,
                 expect_hash: str | None = None,
                 space: str | None = None,
                 edits: list[dict] | None = None) -> dict:
    """Next-session scope brief (no session state; facts→nodes). Read by session. Prefer edits=[{old_text,new_text},…] (unique, no hash). Net ≤1500: drop stale+add in one call. text if empty or with expect_hash. space=00_Scope/<name>."""
    if text is None and edits is None:
        return _guard(scope_memory_mod.read, _vault(), session, space)
    return _guard(scope_memory_mod.replace, _vault(), session, text, expect_hash, space,
                  edits)


def _apply_prune() -> None:
    """Reject unknown arguments before dispatch and prune schema annotations.

    FastMCP 내부(`_tool_manager._tools`·`fn_metadata.arg_model`)에 기댄다. 그
    자리가 바뀐 mcp 판에서 조용히 건너뛰면 오타 인자가 버려진 채 나머지만
    적용된다 — 기동에서 죽는다(fail-closed)."""
    tools = getattr(getattr(mcp, "_tool_manager", None), "_tools", None)
    if not isinstance(tools, dict) or not tools:
        raise RuntimeError("Cannot start: the FastMCP tool list (_tool_manager._tools) is missing, so "
                           "unknown arguments cannot be rejected. Check the mcp version in requirements.txt.")
    for name, tool in tools.items():
        model = getattr(getattr(tool, "fn_metadata", None), "arg_model", None)
        if model is None or not isinstance(getattr(tool, "parameters", None), dict):
            raise RuntimeError(f"Cannot start: the argument model for tool `{name}` is missing, so unknown "
                               "arguments cannot be rejected.")
        # FastMCP otherwise drops misspelled edits while applying valid fields.
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = _dedupe_edges_defs(_prune_titles(model.model_json_schema(by_alias=True)))
        if tool.parameters.get("additionalProperties") is not False:
            raise RuntimeError(f"Cannot start: tool `{name}` does not reject unknown arguments.")
        # 설명은 docstring이다 — 이어지는 줄의 들여쓰기 공백도 상주 예산을 쓴다(#170: 38줄 × 4칸).
        # 3.13부터는 컴파일러가 같은 일을 하므로, 걷어 두면 예산을 판마다 같게 잰다.
        tool.description = inspect.cleandoc(tool.description or "")


_apply_prune()


class _WorkerOutput:
    """Keep read versions on the private pipe, before the client sees each reply.

    FastMCP owns parsing and dispatch. Its sole stdio writer supplies one complete
    message at a time. No private method or tool can be called by the client.
    """

    def __init__(self):
        self.seen = dict(_SEEN)

    async def write(self, line):
        frame = {"rpc": json.loads(line), "searched": _searched,
                 "checked": mcp._checked, "stale": _STALE}
        if self.seen != _SEEN:
            frame["seen"] = self.seen = dict(_SEEN)
        sys.stdout.buffer.write(json.dumps(frame, ensure_ascii=False).encode("utf-8") + b"\n")

    async def flush(self):
        sys.stdout.buffer.flush()


if _hub_job:
    # The launcher assigns the caller. No role, key or history option in the public schema.
    for _tool in published_tools():
        if _hub_job == hub_review.META or _tool["name"] != "read_node":
            mcp.remove_tool(_tool["name"])


if __name__ == "__main__":
    del sys.argv[1]  # --worker is internal. Keep the registered arguments unchanged.
    _vault()      # 열 수 없는 저장소(같은 공간의 폴더가 둘)에서는 뜨지 않는다 — 떠서 도구마다 실패하지 않는다
    if sys.argv[1:] == ["--tools-only"]:
        _HOST = "tools-only"
    elif sys.argv[1:2] == ["--harness"]:
        if len(sys.argv) != 3 or sys.argv[2] not in NAMES:
            sys.exit("unknown --harness")
        _HOST = sys.argv[2]
    # Only the supervisor sends this preamble. Never accept session state via MCP.
    _session = json.loads(sys.stdin.buffer.readline())
    _STARTED_AT = _session["started_at"]
    _GENERATION = _session["generation"]
    _SEEN.update(_session["seen"])
    _searched = _session["searched"]
    mcp._checked = _session["checked"]
    print(json.dumps({"ready": epoch.loaded(), "protocol": 1}), flush=True)
    mcp.run()
