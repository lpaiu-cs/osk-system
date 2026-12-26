"""osk.topology — 그래프 전체의 참조를 읽는다 (헌법 4조 5항·11조 2항, Mechanism §9-4 1항).

참조 위상의 검사(`topology_check`), 노드 하나와 전체의 참조 보고(`reference_review`·`reference_report`),
중심성(`centrality`). 색인(`graph.Index`)으로 참조를 풀고, 근거 줄과 인용 기록과 재검토 기록을 함께 읽는다."""
from __future__ import annotations
from collections import Counter
import re
from .core import ID_RE
from . import contract, evidence, graph, placement, provenance, raw, rechecks
from .errors import WriteError
from .vault import Vault


W_LINK, W_DERIVED = 1.0, 3.0  # 계수는 mechanism 재량 — 초기값 (Link·derived-from)


def topology_check(vault: Vault, idx: graph.Index) -> list[str]:
    """참조 위상 검증 (헌법 8조 3항 + 4조 5항 + conflicts 예외). 근거 절의 좌표도 참조다
    (8조 2항) — 인용 기록은 모양으로 가리고, vault의 비노드 파일은 Link와 같은 규칙을 지난다."""
    errs = []
    cases = None
    for stem, (p, kind) in idx.nodes.items():
        n = idx.node(p)
        targets = [(t, "pe", pred) for pred in contract.PREDICATES
                   for t in n.edges(pred)]
        targets += [(t, "link", None) for t in n.wikilinks()]
        targets += [(t, "evidence", None) for t in evidence.coordinates(n.body)]
        for name, tclass, pred in targets:
            if tclass == "evidence":
                k = evidence.kind(name)
                if k == "round" and kind[0] == "domain":
                    errs.append("A Domain node directly references a cited record in its evidence section: "
                                f"{stem} → {name}")
                if k != "path":
                    continue
                name = name.split("#", 1)[0].strip()
            r = idx.resolve(name)
            if pred == "conflicts":
                if cases is None:
                    cases = graph.load_cases(vault)
                errs += conflicts_errors(idx, stem, n, name, r, cases)
                continue
            if pred == "derived-from" and "/" in name and r[0] == "node":
                # 노드 근거는 **제목**으로 단다(Mechanism §8 2항). 경로 표기는
                # 이동에 끊어지고(위 `/` 갈래는 그 자리에 파일이 없으면
                # dangling), `contract.target_stem`이 경로형과 이름형을 같은
                # 키로 접어 여기 밖에서는 구별되지도 않는다. 제목은 전역에서
                # 유일하므로 경로가 필요하지 않다.
                errs.append(
                    f"Use the node title instead of a path in derived-from: {stem} → {name}")
                continue
            if r[0] in ("external", "dangling"):
                continue  # 외부·미해석 — 소속 제한 없음 (dangling은 경고로 별도 보고)
            if r[0] == "ambiguous":
                errs.append(f"Ambiguous reference (duplicate node name): {stem} → {name}")
                continue
            tkind = r[1]
            # 작업 상태 참조 금지는 **소속과 무관하다** — Workbench 계약 4.2의
            # 주어에 소속 제한이 없다. 구판은 이 판정이 아래 `scope` 갈래 안에
            # 있어 Domain·Person 노드의 작업 상태 참조를 보고하지 않았다
            # (쓰기 통로 `node_checks.topology_of`도 같은 자리에서 함께 고쳤다).
            if tkind[0] == "workbench":
                errs.append(f"Do not use work in progress as evidence: {stem} → {name} (Workbench Contract 4.2)")
                continue
            if kind[0] == "domain" and tkind[0] == "raw":
                errs.append(f"Direct reference from Domain to a citation record: {stem} → {name}")
                continue
            if kind[0] == "scope":
                # 비노드(인용 기록·원자료·대장)에는 소속 제약이 없다(헌법 8조 3항, 2026-10-13 개정).
                # 대장은 Workbench 아래에 있어도 비노드 제도 기록이다(Workbench 계약 2.3)
                ok = (
                    (tkind[0] == "scope" and tkind[1] == kind[1])
                    or tkind[0] in ("raw", "domain", "person", "workbench-transit",
                                    "sources", "governance", "ledger")
                )
                if not ok:
                    errs.append(f"Direct reference across scopes: [{kind[1]}] {stem} → {name} {tkind}")
    return errs + _domain_provenance_errors(vault, idx)


def _domain_provenance_errors(vault: Vault, idx: graph.Index) -> list[str]:
    """출처 원장(`_ledger/provenance.jsonl`)의 활성 원료 라운드 참조에 대한 헌법 제8조 3항 검사(#491)."""
    try:
        prov_raw = provenance.active_raw_refs_by_node(vault)
    except (OSError, ValueError):
        return []
    if not prov_raw:
        return []
    errs = []
    for stem, (p, kind) in idx.nodes.items():
        if kind[0] != "domain":
            continue
        for ref in prov_raw.get(idx.node(p).id, ()):
            errs.append(f"Direct reference from Domain to a citation record (provenance ledger): {stem} → {ref}")
    return errs


def conflicts_errors(idx: graph.Index, stem: str, n, name: str, r: tuple, cases: dict) -> list[str]:
    """`conflicts` 표지 하나의 적격 — 참조 위상의 예외(헌법 8조 3항)는 열린(docketed) 사건의
    당사자이거나, 존치가 판결된 사건으로 결속된 상호 치환뿐이다(헌법 12조 5항, 시행령 §9 4항).
    전역 검사와 노드 쓰기·이동, 판결의 적용(`cases`)이 같은 판정을 쓴다."""
    if r[0] == "nonnode" and r[1][0] == "ledger":
        return _case_ref_errors(stem, n, name, cases)
    if r[0] == "node":
        return _coexist_errors(idx, stem, n, name, cases)
    return [f"Ineligible conflicts target: {stem} → {name} ({r[0]})"]


def _case_ref_errors(stem: str, n, name: str, cases: dict) -> list[str]:
    """사건을 참조하는 표지 — 열린 사건의 **당사자 노드**뿐이다(헌법 12조 5항)."""
    case = cases.get(name) or {}
    if str(case.get("case_no")) != name or str(case.get("status")) != "docketed":
        return [f"Ineligible conflicts target (not an open case): {stem} → {name}"]
    if n.id not in [str(x) for x in (case.get("parties") or [])]:
        return [f"Ineligible conflicts target (the source node is not a party to the case): {stem} → {name}"]
    return []


def _coexist_errors(idx: graph.Index, stem: str, n, name: str, cases: dict) -> list[str]:
    """노드를 참조하는 표지 — 상호 치환이고, 둘을 당사자로 한 존치 판결이 실재해야 한다.
    판결은 사용자가 내린다 — 미종결 사건에 verdict를 선기입해 결속을 얻을 수 없다."""
    matches, _ = idx.lookup_name(name)
    other = idx.node(matches[0][0]) if len(matches) == 1 else None
    back = other.edges("conflicts") if other else []
    pair = {n.id, other.id if other else None}
    bound = any(str(c.get("status")) == "adjudicated" and str(c.get("verdict")) == "존치"
                and pair <= {str(x) for x in (c.get("parties") or [])}
                for c in cases.values())
    if stem in back and bound:
        return []  # 존치 상호 치환 + 실재 존치 사건 결속
    return [(f"Invalid conflicts link for a \"both stand\" verdict: {stem} → {name} (reciprocal={stem in back}, "
             f"\"both stand\" case={bound})")]


def dangling_refs(vault: Vault, idx: graph.Index) -> list[str]:
    """미해석 참조 목록 — 위반이 아니라 경고(탐색 링크는 자유)."""
    return reference_report(vault, idx)["dangling_refs"]


def reference_report(vault: Vault, idx: graph.Index, records=None) -> dict:
    records = records or raw.Records(vault)     # 노드마다 기록 색인을 다시 짓지 않는다
    out, items, dups = [], [], []
    for stem, (p, kind) in idx.nodes.items():
        n = idx.node(p)
        for item in reference_review(vault, n, idx, records=records):
            items.append(dict(item, name=stem))
            if item["resolution"] == "dangling":
                relation, ref = item["relation"], item["ref"]
                out.append(f"{stem} → {ref}" if relation == "Link" else
                           f"{stem} [{relation}] → {ref}")
        # 한 노드 안에서 바이트까지 같은 근거가 되풀린 엣지. 위반이 아니라 경고다 —
        # 엣지 집합은 같고, 그 노드의 다음 쓰기가 접는다(`write.update_node_locked`).
        for relation in contract.PREDICATES:
            seen = set()
            for ref in contract.stored_edges(n.meta.get(relation)):
                if ref in seen:
                    dups.append(f"{stem} [{relation}] → {ref}")
                seen.add(ref)
    return {"dangling_refs": sorted(out), "duplicate_edges": sorted(dups),
            "reference_review": items}


def reference_review(vault: Vault, node: contract.Node, idx: graph.Index,
                     previous: contract.Node | None = None, records=None) -> list[dict]:
    """One readout for writes, global checks and durable organization work.

    Resolution proves a destination category, not truth or an external URL's
    availability. Raw remains evidence in hidden non-Markdown storage. Evidence-section
    coordinates are references too (Mechanism §9-4 1): an unresolved one is reported here;
    a held external root and a line pointing at a node are the validator's to report.
    """
    import difflib
    old = set(previous.references()) if previous else set()
    out = []
    for relation, ref in node.references():
        target, sep, anchor = ref.partition("#")
        resolution = idx.resolve(target)
        kind = resolution[0]
        issue = None
        if kind in {"dangling", "ambiguous"}:
            issue = "unresolved"
        elif relation == "Link" and kind == "nonnode":
            issue = "source_navigation"
        elif relation == "derived-from" and kind == "nonnode" and resolution[1][0] == "raw":
            if not anchor:
                issue = "raw_round_required"
            elif raw.parse_ref(ref)[1] is None:
                issue = "raw_round_unresolved"
            else:
                try:
                    raw.read_round(vault, ref, max_chars=0)
                except (OSError, UnicodeError, ValueError, WriteError):
                    issue = "raw_round_unresolved"
        if issue:
            item = {"id": node.id, "relation": relation, "ref": ref,
                    "resolution": kind, "issue": issue,
                    "new": (relation, ref) not in old}
            if kind == "dangling":
                item["candidates"] = difflib.get_close_matches(target, idx.names, n=3, cutoff=0.65)
            out.append(item)
    out.extend(_evidence_review(vault, node, idx, previous, records))
    return out


def _evidence_review(vault: Vault, node: contract.Node, idx: graph.Index,
                     previous: contract.Node | None, records) -> list[dict]:
    """검증기는 저장된 줄마다 센다. 같은 좌표를 다시 쓴 줄도 이전 개수를 넘으면 신규다."""
    coords = evidence.coordinates(node.body)
    if not coords:
        return []
    before = Counter(evidence.coordinates(previous.body)) if previous else Counter()
    records = records or raw.Records(vault)
    out = []
    for coord in coords:
        problem = evidence.check(vault, coord, idx, records)
        if problem and not problem.startswith(evidence.NODE_LINE):
            out.append({"id": node.id, "relation": "evidence", "ref": coord,
                        "resolution": "unresolved", "issue": "evidence_unresolved",
                        "problem": problem, "new": before[coord] <= 0})
            before[coord] -= 1
    return out


REFERENCE_WEIGHT = {"derived-from": W_DERIVED, "Link": W_LINK}


def centrality(vault: Vault, idx: graph.Index, *, exclude: frozenset | set = frozenset()) -> tuple[dict[str, float], dict[str, float]]:
    """중심성 C(v) = (E(v), D(v)) — (설명적, 의존적)을 산입 대상 노드의 stem으로 키잡은 두 사전으로
    낸다(헌법 제11조 2항, 시행령 §7 1항, Mechanism §8 6항). R의 참조 하나가 참조하는 쪽의 E와
    참조받는 쪽의 D에 같은 가중을 더해 산입 대상 전체에서 Σ D = Σ E, E ≥ 0, D ≥ 0이 성립한다.
    R은 참조의 유무를 센다 — 같은 쌍의 같은 참조는 하나이고, 자기 참조·허브가 거는 참조·관측 절 안의
    Link·관측 절의 줄은 들지 않는다. Workbench(헌법 4조 5항)와 통치 구획(시행령 §10 1항)은 출발·도착
    모두 불산입이며 반환 사전에서도 제외한다."""
    EXCL = ("workbench-transit", "governance")
    included = [stem for stem, (p, kind) in idx.nodes.items() if kind[0] not in EXCL and p not in exclude]
    score: dict[str, float] = {s: 0.0 for s in included}
    explain: dict[str, float] = {s: 0.0 for s in included}
    for stem in included:
        p, _kind = idx.nodes[stem]
        if placement.is_hub(p):
            continue
        n = idx.node(p)
        span = rechecks.evidence_span(n.body)
        # 인용 기록 좌표는 비노드다(Mechanism §8 6항) — 기록 파일을 찾아 해석하지 않고
        # 건너뛴다. 그 해석이 중심성 계산 시간의 90%였다(#170, 노드 2,334개에서 6.4초).
        refs = {("derived-from", t) for t in n.edges("derived-from") if not placement.is_record_ref(t)}
        refs |= {("Link", t) for t in n.wikilinks(span[0] if span else None)}
        pairs = {(rel, _score_key(idx, t)) for rel, t in refs
                 if (r := idx.resolve(t))[0] == "node" and r[1][0] not in EXCL}
        for rel, key in pairs:
            if key != stem and key in score:
                score[key] += REFERENCE_WEIGHT[rel]
                explain[stem] += REFERENCE_WEIGHT[rel]
    return explain, score


def _score_key(idx: "graph.Index", t: str) -> str:
    """중심성 점수는 노드 **stem**으로 키잡는다(score 초기화가 stem이므로).
    대상 표기를 그 노드의 stem으로 접는다 — id형은 by_id로, 경로형·stem형은
    마지막 요소 stem으로. 경로형(`[[00_Scope/X/design]]`)을 raw 문자열로 키잡으면
    참조된 노드가 유입 중심성을 통째로 놓친다."""
    # resolve() already established a unique node. Most references are
    # exact stems, so only aliases, paths and IDs need the physical filename.
    if t in idx.nodes and not re.match(ID_RE, t):
        return t
    found = idx.locate(t)
    return found[0].stem if found else contract.target_stem(t)
