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
import re
import sys
import time
from pathlib import Path
from typing import Annotated, Literal, TypeAlias

_STARTED_AT = time.time()

from pydantic import AliasChoices, BeforeValidator, Field, WithJsonSchema
from pydantic.json_schema import SkipJsonSchema

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.fastmcp import FastMCP  # noqa: E402
# 도구 함수명이 모듈명을 가리지 않게 별칭으로 들여온다 — `def search(...)`가
# 모듈 전역의 `search`를 재결속하면 `search.Searcher`가 죽는다(7차 치명).
# 서버가 뜬 뒤에 디스크에서 새로 읽는 엔진 모듈이 늘면 안 된다 — 도는 프로세스는 뜬 시각의 코드를
# 쥔다(`osk.epoch`). 그래서 쓰는 모듈은 함수 안이 아니라 여기서 읽는다. 구조 시험의 `late_loads`가 지킨다.
from osk import (cases, containment, contract, distillation, epoch, graph, health_check, organization, prose, provenance_query,  # noqa: E402
                 raw, rechecks, update_check, validate, write, cluster_gate, node_checks, node_moves, nodefile,
                 conversation_cite, placement)
from osk.harness import NAMES, activation, runs as hook_runs  # noqa: E402
# 도구명이 모듈명을 가린다 — search와 같은 이유로 별칭 import.
from osk import scope_memory as scope_memory_mod  # noqa: E402
from osk import search as search_mod  # noqa: E402
from osk.core import StaleEngineError, posix_rel, sha256_bytes  # noqa: E402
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

mcp = FastMCP("osk-system")
_searcher = None
_index = None
_fingerprint: tuple[str, str] | None = None


@functools.cache
def _vault() -> Vault:
    """이 서버가 맡은 저장소 — 한 번 연다. 서버는 뜨기 전에 열고(아래 `__main__`), 모듈로 읽힌 때는 처음
    쓸 때 연다. 색인 캐시(`_index`)와 수명이 같다."""
    return Vault.open()


def _vault_fingerprint() -> tuple[tuple[str, str], bool]:
    """전체·노드의 (상대경로, mtime_ns, size) digest 쌍과 관측 불확실 여부.
    순수 이동·개명도 경로가 바뀌므로 감지된다(파일 정본에서 재계산 원칙).
    비노드만 바뀌면 이름표를 새로 읽고 노드 파싱·검색기는 재사용한다.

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
        node_key = _fingerprint[1]
    else:
        nodes = hashlib.sha256()
        for rel, mtime_ns, size, kind, target in entries:
            if placement.is_node_home(kind):
                nodes.update(f"{rel}|{mtime_ns}|{size}|{kind}|{target}\n".encode())
        node_key = nodes.hexdigest()
    # Evidence still invalidates the name map. Only unchanged node contracts
    # and their BM25 can survive that refresh; uncertain scans reuse neither.
    return (full, node_key), racy or bool(errors)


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
        _searcher = search_mod.Searcher(_vault(), idx)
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
    # Null defaults repeat optional/nullable fields; keep useful numeric defaults.
    out = {k: v for k, v in s.items()
           if k != "title" and not (k == "default" and v is None)}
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
    try:
        return fn(*a, **kw)
    except (write.WriteError, StaleEngineError) as e:
        return {"ok": False, "violations": e.violations, **e.extra}
    except Exception as e:                      # 죽지 않고 보고한다(시행령 §11)
        return {"ok": False, "violations": [f"{type(e).__name__}: {e}"]}


# 시행령 §3 8항·Mechanism §6-2 10항(2026-11-10 사용자 결정, #273 질문 3): 대화 검토가 싣는 허브 트리가 보이는
# 전부라는 착각을 깬다 — 이 세션(서버 프로세스)에서 search를 한 번도 부르지 않았으면 새 노드를 세우지 않는다.
# ponytail: 세션당 한 번이며 그 주제의 검색인지는 가리지 않는다. 노드마다 강제하려면 성공한 생성에서 소비한다.
_searched = False
SEARCH_FIRST = ("새 노드를 세우기 전에 그 주제로 search를 먼저 불러 다른 scope와 Domain까지 비슷한 기존 노드를 "
                "찾는다(시행령 §3 8항) — 이 세션에서 아직 search를 부르지 않았다. 주장이 같은 노드가 있으면 "
                "update_node로 갱신하고, 그 주장에 기대면 derived-from으로 건다.")


# ── 읽기 ─────────────────────────────────────────────────────────────────

@mcp.tool()
def search(query: str, k: Annotated[int, Field(ge=1, le=50)] = 8,
           session: str | None = None) -> list[dict]:
    """query로 전 Space 검색(인용·Workbench 제외). summary=1줄 요약, title=name(옛 주장 가능). 규칙 적용·판단·인용 전 read_node 필수."""
    # `session`의 결속 scope가 순위 자질이 된다(시행령 §8 3항 locality). 쓰는 법은 세션 시작
    # 문구가 가르치므로 설명에는 싣지 않는다(상주 예산, validate.SCHEMA_BUDGET).
    global _searched
    hits = _s().view_search(query, k, write.bindings(_vault(), session) if session else None)
    _searched = True
    return hits


# 에이전트가 거듭 넣는 두 인자를 받는다(#260): `id`는 `name`의 다른 이름이고(본문은 이름과 id를 모두
# 풀어 읽는다), `session`은 읽기에 쓰이지 않으니 받아서 버린다. 둘 다 발행 스키마에는 싣지 않는다 — 상주
# 예산(validate.SCHEMA_BUDGET)을 쓰지 않으려는 것이고, 그 밖의 미지 인자는 지금처럼 거부한다.
@mcp.tool()
def read_node(name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
              view: str | None = None, session: SkipJsonSchema[str | None] = None) -> dict:
    """`name`의 전문·`hash`(재작성 `expect_hash`). `view`는 `outline`(목차),
    `시작:끝`(본문 0기반 문자, 끝 제외) 또는 본문 인용(앞뒤 문단째, 그대로 `old_text`).
    부분 열람은 전문 쓰기용 해시를 주지 않는다."""
    if view is not None and (not isinstance(view, str) or not view):
        return {"error": "view는 outline, 시작:끝(0기반 본문 문자, 끝 제외) 또는 본문 인용이다"}
    idx = _idx()
    # 동명 노드는 **고르지 않는다** — id 갈래(아래)와 같은 규율이다. 구판은
    # 이름 갈래에만 이 방어가 없어, 쓰기 통로가 "어느 것인지 정해지지 않는다"고
    # 거부하는 상황에서 읽기는 조용히 한쪽을 돌려줬다(Mechanism §2 1항).
    matches, failures = idx.lookup_name(name)
    if len(matches) > 1:
        return {"error": f"같은 이름의 노드가 {len(matches)}개다 "
                         f"— 어느 것인지 정해지지 않는다: "
                         f"{[str(p.relative_to(_vault().root)) for p, _k in matches]} (먼저 고쳐라)"}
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
        return {"error": f"파싱 실패 — 수동 확인 필요: {why}" if why
                else f"노드 없음: {name}"}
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
        return {"error": f"파싱 실패 — 수동 확인 필요: {name} ({e})"}
    # 경로는 POSIX 표기로 낸다 — 도구마다 구분자가 갈리면 ref를 손으로
    # 조립하는 호출자가 혼선을 겪는다(감사 지적). 규칙·ref 표기도 전부 슬래시다.
    # `name`을 **먼저** 낸다. 구판은 `id`만 돌려줘서, 읽은 뒤 그 노드를 근거로
    # 달거나 고치려는 호출자의 손에 남는 것이 id뿐이었다 — 그래서 새 엔진으로도
    # 구형 id 표기 근거가 계속 태어났다(v3.7.4 직후 하루에 3간선). 손잡이는
    # 이름이고, id는 대장·서명·사건부의 동일성으로 남는다.
    h = sha256_bytes(raw)
    _SEEN[n.id] = rechecks.state(raw)
    return _read_payload(hit[0], _vault().root, n, h, view, idx)


def _hub_preview(idx, path: Path, body: str) -> dict:
    """허브 읽기 파생 표시(헌법 11조 4항) — 원본 `body`·`hash`를 바꾸지 않고 링크 옆에 요약을 펼친다."""
    if not placement.is_hub(path):
        return {}
    expanded = search_mod.expand_preview(idx, body)
    return {"preview": expanded} if expanded != body else {}


def _read_payload(path: Path, root: Path, n: contract.Node, h: str, view: str | None, idx) -> dict:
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
_SEEN: dict[str, str] = {}


def _dup_id_error(paths: list[str]) -> dict:
    return {"error": f"같은 id의 노드가 {len(paths)}개다 — 어느 것인지 정해지지 "
                     f"않는다: {paths}. {graph.DUP_ID_ADVICE}"}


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
            return {"error": "범위를 벗어났다 — 0 <= 시작 < 끝, 시작 < body_chars"}
        end = min(requested_end, len(body), start + 4000)
        return {"body": body[start:end], "start": start, "end": end,
                "next_view": f"{end}:{requested_end}" if end < min(requested_end, len(body)) else None}
    # 본문 인용 — 그 자리와 앞뒤 문단. 완전 일치 부재 시 공백·줄바꿈 정규화로 찾되 원문 바이트를 돌려준다.
    hits, windows, normalized = nodefile.anchor_windows_tolerant(body, view)
    if hits == 0 and (spaced := prose.space_numeric_tags(view)) != view:
        hits, windows, normalized = nodefile.anchor_windows_tolerant(body, spaced)
    if hits == 0:
        return {"error": "인용이 본문에 없다 — 아래 outline의 view 범위로 읽거나 본문 문구를 다시 확인하라",
                "views": [], "outline": _outline_view(body)}
    if hits > 1:
        return {"error": f"인용이 본문에 {hits}곳 맞는다 — 더 길게 인용하거나 matches의 view 범위로 읽어라",
                "views": [f"{a}:{b}" for a, b in windows],
                "matches": [{"view": f"{a}:{b}", "preview": _preview_excerpt(body[a:b])} for a, b in windows]}
    start, end = windows[0]
    res: dict = {"body": body[start:end], "start": start, "end": end,
                 "anchor": "body가 유일 앵커다 — 그대로 old_text로, 고친 판을 new_text로 보낸다"}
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
        return {"ok": False, "violations": ["cursor는 node와 함께 지정하라"]}
    if any(v is not None for v in (ref, conversation, through, query)):
        return {"ok": False, "violations": [
            "노드 출처 조회(node)는 ref·conversation·through·query와 함께 지정할 수 없다(max_chars·cursor 선택)"]}
    return _guard(provenance_query.node_sources, _vault(), node, max_chars, cursor)


def _read_cited_range(conversation: str | None, through: str | None, ref: str | None,
                      view: str, query: str | None, max_chars: int) -> dict:
    if not (through and conversation) or ref:
        return {"ok": False, "violations": [
            "단건 회상은 ref만(through 제외), 검토 범위 회상은 conversation과 through만(ref 제외, view=review, query·max_chars 선택) 지정하라"]}
    if view != "review":
        return {"ok": False, "violations": [
            "검토 범위 회상(conversation+through)은 view=review만 지원한다(query·max_chars 선택) — 단건 전문(full)은 ref만 지정하라"]}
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
    """인용 회상(ref=단건, conversation+through=검토 범위, node=노드 출처·cursor): ref=경로#N·관측 좌표(번호 없으면 목차)·원본 턴 native:…(previous=앞 턴).
    무인자=기록 목록. 기본 review(선별 ≤6000자, query=AND 검색), full=포렌식. 생략≠무가치. 전량 이어읽기 금지. hash=원본 출처."""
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
                    jobs = organization.pending(_vault(), scopes, limit=1, record=False)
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


_HOST = None


def _notices(vault) -> dict:
    """훅 없이도 알 수 있는 기기 상태만 읽는다."""
    return {k: value for k, value in (("containment", containment.surface(vault)),
                                       ("health", health_check.surface(vault))) if value}


@mcp.tool()
def overview(session: str | None = None, include: list[HookSection] | None = None) -> dict:
    """구조 조망. 첫 쓰기 전 1회(단순 조회는 search부터). clusters=허브 군집 경로(create_node.space),
    open_cases=conflicts 사건 번호, broken=파손 파일. session 지정 시 bindings·session_scope 반환.
    include=훅 `[osk 접음]` 블록→included."""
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
    try:
        # 재검토 요약은 노드 전수를 다시 읽는다 — 색인과 같은 지문에 묶어 그 색인에 접는다(#194).
        # 지문은 대장(`_ledger`)도 세므로 노드 본문이나 대장만 바뀌어도 다시 잰다. 판독 실패를
        # 삼킨 요약은 접지 않는다 — 잠금이 풀려도 지문은 그대로다.
        hit = getattr(idx, "recheck_report", None)
        if _fingerprint is None or not hit or hit[0] != _fingerprint:
            missed = rechecks.misses
            rc = rechecks.report(_vault(), idx)
            hit = idx.recheck_report = (_fingerprint if rechecks.misses == missed else None, rc)
        rc = hit[1]
    except Exception as e:                      # 조망은 죽지 않는다(시행령 §11)
        rc = {"error": f"{type(e).__name__}: {e}"}
    if rc:
        out["rechecks"] = rc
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
    out.update(activation.surface(_vault(), _HOST, _STARTED_AT, session, check))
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
    """전역 검증(중복 id·위상·대장 손상·파싱 실패). 보고만 하며 수정하지 않는다."""
    return validate.run(_vault(), published_tools)


# ── 쓰기 (osk.write 단일 통로) ───────────────────────────────────────────

@mcp.tool()
def create_node(title: Title, summary: Summary, body: str, drafter: Drafter,
                session: str | None = None, space: str | None = None,
                edges: Edges | None = None, settle: str | None = None,
                distill: dict | None = None) -> dict:
    """생성(선 search 필수). 전역 유일 `title`=파일명=`name`, `body`=본문 전문. `drafter`=모델명(하네스명 금지).
    `space`=군집 경로(`00_Scope/W1`, 모르면 `overview`). `session`=훅 프로젝트 키(대화 id 금지);
    `space` 생략 시 주된 scope, 다른 scope는 결속 추가(`bound_scope` 보고).
    `edges`: `derived-from`=근거 노드 제목(비노드는 `# 관측` 줄, 원료 증류는 원장 기록), `conflicts`=열린 사건(`CASE-2026-1`).
    `settle`=보존한 evict rid(`settlement` 보고).
    증류: `distill={key,sources,hub?}`(허브 생략 시 대상 군집). `distillation.status=complete`까지 같은 요청 재시도."""
    if not _searched:
        return {"ok": False, "violations": [SEARCH_FIRST]}
    if distill is not None:
        return _guard(distillation.create_node, _vault(), distill, title=title,
                      summary=summary, body=body, drafter=drafter,
                      session=session, space=space, edges=edges, settle=settle)
    return _guard(write.create_node, _vault(), title, summary, body, drafter,
                  session, space, edges, settle)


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
    """name의 주장·조건을 정정한다. 결정 변경은 summary에, 이유는 본문에 반영한다. 독립 주장은 분화한다.
    old_text→new_text는 유일 앵커 치환(해시 불요). 전문 body는 expect_hash 필수. 엣지는 선-읽기 없는 델타.
    dangling=대상 없는 링크. settle=보존한 evict rid(`settlement`).
    distill은 create_node와 같다. 연결 재개: `{resume:키}`. 원료 무수정 재확인(변경 인자 금지·기존 허브): `{key,sources,covered_by}`(실질 10..200자 유일 구절)."""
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


@mcp.tool()
def rename_node(
    old_title: Annotated[str, Field(validation_alias=AliasChoices("old_title", "name", "old_name"))],
    new_title: Annotated[Title, Field(validation_alias=AliasChoices("new_title", "title", "new_name"))],
    session: SkipJsonSchema[str | None] = None,
) -> dict:
    """`old_title` 노드의 제목·파일명을 `new_title`로 바꾼다(해시 불필요, 같은 군집 유지).
    내용·요약 정정은 `update_node`만 쓰며 이 도구는 개명이 필요할 때만 쓴다.
    허브 거부(하위 군집·허브 개명은 `move_cluster`, 최상위는 사용자 제안). 비통치 역참조·허브 링크는 자동 갱신.
    동명 충돌 시 거부 응답의 id를 `old_title`에 넣어 특정한다."""
    return _guard(node_moves.rename_node, _vault(), old_title, new_title, _seen=_SEEN)


@mcp.tool()
def move_nodes(names: Annotated[list[str], BeforeValidator(_coerce_names)],
               dest_space: str,
               session: SkipJsonSchema[str | None] = None) -> dict:
    """군집 재배정 — 중단 시 남은 것 복구. `names`=노드 제목 목록(단일 허용), `dest_space`=`create_node.space`.
    허브 거부(`move_cluster`). 출발 단독 목록(`- [[노드]]`)은 자동 제거, 설명 줄과 도착 허브(목차·본문)는 `hub_links`로 반환. `crossed_scope` 우선 확인."""
    return _guard(node_moves.move_nodes, _vault(), _coerce_names(names), dest_space, _seen=_SEEN)


@mcp.tool()
def move_cluster(
    name: Annotated[str, Field(validation_alias=AliasChoices("name", "id"))],
    dest_parent: str | None = None,
    new_name: Annotated[Title | None, Field(validation_alias=AliasChoices("new_name", "title"))] = None,
    session: SkipJsonSchema[str | None] = None,
) -> dict:
    """하위 군집 폴더·허브 이동/개명 — `name`=군집(=허브) 이름/id, `dest_parent`=새 부모, `new_name`=새 이름(택1 이상).
    최상위 거부. 개명 시 폴더·허브·역참조 동시 갱신. 이동 시 `hub_links`는 `move_nodes`와 같다."""
    return _guard(node_moves.move_cluster, _vault(), name, dest_parent, new_name, _seen=_SEEN)


@mcp.tool()
def record_candidate(type: CandidateType,
                     nodes: Annotated[list[str], Field(min_length=2)],
                     reason: str = "",
                     session: SkipJsonSchema[str | None] = None) -> dict:
    """충돌 후보 상정 — 사용자 심의를 요청한다. 같은 근거가 이미 있으면 기존
    기록을 돌려주므로 재호출이 안전하다. `nodes`는 서로 다른 둘 이상의 노드
    이름이다."""
    return _guard(write.record_candidate, _vault(), type, nodes, reason)


@mcp.tool()
def cite_round(conversation: str, quote: str | None = None, turn: str | int | None = None,
               note: str | None = None, user: str | None = None,
               session: SkipJsonSchema[str | None] = None) -> dict:
    """근거 원본 턴 1건을 남긴다. conversation=훅 <하네스>/<대화 ID>.
    quote(발화 일부)·turn(ID, -1=최신)으로 지정(전문 전송 금지). note=요지, user=원본 없을 때만.
    coordinate=좌표, observation_line=관측 줄 양식."""
    return _guard(conversation_cite.cite, _vault(), conversation, quote, turn, note, user=user)


@mcp.tool()
def scope_memory(session: str, text: str | None = None,
                 expect_hash: str | None = None,
                 space: str | None = None,
                 edits: list[dict] | None = None) -> dict:
    """scope 기억 — 그 scope에서 지금 살아 있는 **배울 점**. 모든 세션과
    기기가 **같은 것을 본다** — 이 세션에만 유효한 작업 상태는 적지 않는다.
    아무것도 없이 부르면 읽는다. 쓰기는 **`edits`가 기본** —
    `[{old_text,new_text},…]`, 앵커는 본문에 정확히 한 번, 전부 아니면 전무,
    상한은 순결과에만, 해시 불요. `text`는 전체 치환이라 `expect_hash` 필수.
    `session`은 `create_node`와 같은 값, `space`는 `00_Scope/<이름>` **두 마디**만.
    상한 1500자."""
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
        raise RuntimeError("FastMCP 도구 목록(_tool_manager._tools)을 찾지 못했다 — "
                           "미지 인자 거부를 걸 수 없어 기동하지 않는다. "
                           "requirements.txt의 mcp 판을 확인하라")
    for name, tool in tools.items():
        model = getattr(getattr(tool, "fn_metadata", None), "arg_model", None)
        if model is None or not isinstance(getattr(tool, "parameters", None), dict):
            raise RuntimeError(f"도구 `{name}`의 인자 모델을 찾지 못했다 — 미지 인자 "
                               f"거부를 걸 수 없어 기동하지 않는다")
        # FastMCP otherwise drops misspelled edits while applying valid fields.
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = _dedupe_edges_defs(_prune_titles(model.model_json_schema(by_alias=True)))
        if tool.parameters.get("additionalProperties") is not False:
            raise RuntimeError(f"도구 `{name}`에 미지 인자 거부가 걸리지 않았다 — "
                               f"기동하지 않는다")
        # 설명은 docstring이다 — 이어지는 줄의 들여쓰기 공백도 상주 예산을 쓴다(#170: 38줄 × 4칸).
        # 3.13부터는 컴파일러가 같은 일을 하므로, 걷어 두면 예산을 판마다 같게 잰다.
        tool.description = inspect.cleandoc(tool.description or "")


_apply_prune()


if __name__ == "__main__":
    _vault()      # 열 수 없는 저장소(같은 공간의 폴더가 둘)에서는 뜨지 않는다 — 떠서 도구마다 실패하지 않는다
    if sys.argv[1:] == ["--tools-only"]:
        _HOST = "tools-only"
    elif sys.argv[1:2] == ["--harness"]:
        if len(sys.argv) != 3 or sys.argv[2] not in NAMES:
            sys.exit("unknown --harness")
        _HOST = sys.argv[2]
    mcp.run()
