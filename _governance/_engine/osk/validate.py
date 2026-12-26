"""osk.validate — 검증기 수트 (F.2).

구현 근거: 시행령 §11 — 파일 정본에서 재계산, 자동 집행은 검증기 활성화
후에만(현재 활성화된 자동 집행 없음 — 전 검증기는 요청 시 실행·보고 전용),
실패는 보류·보고, 수동 복구 경로 상존.

보고는 pass·fail·skipped 세 갈래다. **skipped는 pass가 아니다** — 선행
판독이 실패해 검사가 성립하지 않은 세그먼트이며, 빈 입력을 검사해 헛 PASS를
찍는 대신 보류로 남긴다.
"""
from __future__ import annotations
import ast
import hashlib, json, re
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

from .core import (CASE_RE, RID_RE, ID_RE, ledger_read, ledger_append, ledger_damage, ledger_anchor_index,
                   resolve_one)
from . import (case_state, contract, graph, signatures, approvals, authority, secrets, evictions, raw, core, evidence,
               provenance, roots, placement, topology, cli_parser, old_formats)
from .errors import LedgerDamage
from .vault import Vault

# 사건 파일 머리의 고정 헤더 (Mechanism §4 4항). pre_sign은 구체제 필드로,
# 새 기록에는 두지 않으므로 필수에서 뺐다(기존 사건에는 사료로 남는다).
CASE_HEADER = ("case_no", "status", "parties", "docketed_at",
               "verdict", "verdict_at", "applied", "schema_version")
CASE_STATUS = ("docketed", "adjudicated")
CASE_VERDICT = tuple(case_state.VERDICT_ALIASES.values())


class _Suite:
    """검증 한 번 — 보고(`rep`)와, 앞의 검사가 읽어 뒤의 검사가 쓰는 것."""

    def __init__(self, vault: Vault, read_tools, full: bool = False, *, person_tool: bool = False, idx=None):
        self.person_tool = person_tool
        self.vault, self.read_tools, self.full = vault, read_tools, full
        self.check = None                       # 지금 도는 검사의 등록부 이름(`CHECKS`) — `run`이 정한다
        self.rep = {"pass": [], "fail": [], "fail_counts": {}, "skipped": []}
        self.idx = idx if idx is not None else graph.Index(vault)
        self.arecs, self.appr_ok = [], False    # 승인 기록부의 행과 판독의 성패 — 못 읽었으면 뒤의 검사가 보류한다
        self.ledgers = []                       # 읽힌 대장 `(경로, 행)` — 5번이 채운다

    def ok(self, name: str, errs: list) -> None:
        """위반은 스무 건까지만 싣고 전체 건수는 `fail_counts`에 둔다 — 잘린 목록의 길이를 건수로 읽으면
        위반이 스무 건을 넘는 vault가 언제나 스무 건으로 보인다. `full`이면 자르지 않고, 이름도 등록부의
        것으로 싣는다 — 보이는 이름은 노드와 행의 수를 품어서(`승인 대장 스키마(전 64행 …)`) 같은 검사가
        실행마다 다른 이름이 되고, 그 이름으로는 두 실행을 견줄 수 없다."""
        if not errs:
            self.rep["pass"].append(name)
            return
        if self.full:
            name = self.check or name
        self.rep["fail"].append({name: errs if self.full else errs[:20]})
        self.rep["fail_counts"][name] = self.rep["fail_counts"].get(name, 0) + len(errs)

    def skip(self, name: str, why: str) -> None:
        self.rep["skipped"].append({name: why})

    def gated(self, name: str, errs: list, active: bool) -> None:
        """언제나 검사해 보고하고, verdict 산입은 활성화 뒤에만 한다(시행령 §11 2항·3항) — 활성화 순간
        무엇이 FAIL이 될지 사용자가 미리 본다."""
        if errs and not active:
            self.skip(name, f"Inactive — report-only (violations: {len(errs)})")
        else:
            self.ok(name, errs)


# 검사는 `_Suite`를 받는다. 위반 목록을 돌려주면 등록부(`CHECKS`)의 이름으로 보고되고, 이름이 그때 정해지거나
# 보류가 갈리는 검사는 제 손으로 보고하고 None을 돌려준다. 번호는 등록부의 순서다 — 순서가 보고의 순서다.

def _nodes(s: _Suite) -> None:
    """1. 노드 계약 (시행령 §1 · Mechanism §2) — 색인이 못 읽은 파일도 오류다."""
    idx = s.idx
    broken = getattr(idx, "broken", None) or {}
    errs = [f"{stem}: parse failed — {why}" for stem, why in sorted(broken.items())]
    ids = {}
    for stem, (p, kind) in idx.nodes.items():
        try:
            n = idx.node(p)
        except (OSError, ValueError) as e:
            errs.append(f"{stem}: parse failed — {e}")
            continue
        for e in contract.validate(n):
            errs.append(f"{stem}: {e}")
        if n.id in ids:
            other, q = ids[n.id]
            link = (" — both paths point to the same file. Remove the link so only one path remains"
                    if graph.same_file(p, q) else "")
            errs.append(f"Duplicate ID {n.id}: {stem} & {other}{link}")
        ids[n.id] = (stem, p)
    s.ok(f"Node contract ({len(idx.nodes) + len(broken)} checked)", errs)


def _reference_warnings(s: _Suite) -> None:
    """3. 미해석 참조 경고 — verdict 밖이다. 기록 색인은 근거 절 검사(17)가 다시 쓴다."""
    try:
        s.rep["warnings"] = topology.reference_report(s.vault, s.idx, s.idx.records())
    except Exception as e:      # 격리: 경고의 산출이 깨져도 검증은 잇는다 — 실패가 아니라 보류로 적는다
        s.rep["warnings"] = {"dangling_refs": [], "duplicate_edges": []}
        s.skip("Unresolved reference warnings", f"Failed to generate the report: {e}")


def _rechecks(s: _Suite) -> None:
    """근거 재검토 후보 (시행령 §7 2항) — 표시일 뿐 verdict 밖이다."""
    try:
        from . import rechecks
        rc = rechecks.report(s.vault, s.idx)
        if rc:
            s.rep["warnings"]["rechecks"] = rc
    except Exception as e:      # 격리: 표시의 산출이 깨져도 검증은 잇는다 — 실패가 아니라 보류로 적는다
        s.skip("Evidence recheck candidates", f"Failed to generate the report: {e}")


def _approvals(s: _Suite) -> None:
    """4. 승인 기록부 (시행령 §6 · Mechanism §3) — 보호영역 현황.
    판독 실패는 `appr_ok`로 남긴다 — 빈 행을 검사한 헛 PASS를 막는다."""
    errs = []
    try:
        s.arecs = approvals.records(s.vault)
        s.appr_ok = True
    except (OSError, LedgerDamage) as e:
        errs.append(str(e))
    if s.appr_ok:
        try:
            s.rep["protected_regions"] = {
                r: approvals.state(s.vault, r) for r in approvals.protected_regions(s.vault)}
            gw = approvals.governance_warning(s.vault, s.arecs)   # 경고일 뿐 verdict 밖
            if gw:
                s.rep["warnings"]["governance_unprotected"] = gw
        except Exception as e:      # 격리: 현황의 판정이 무엇으로 깨지든 이 기록부의 오류로 적는다
            errs.append(str(e))
    s.ok(f"Approval ledger (rows: {len(s.arecs)})", errs)


def _ledgers(s: _Suite) -> list[str]:
    """5. 대장 판독 (Mechanism §3 1항 공통). update.jsonl도 이 규율을 따르는 대장이다.
    signatures.jsonl(구체제 사료)과 pins.jsonl(폐지된 pin)은 보존 기록으로 판독만 한다(무결 검사 대상)."""
    vault, errs = s.vault, []
    s.ledgers = [(approvals.ledger_path(vault), s.arecs)] if s.appr_ok else []
    for p in [vault.signatures, vault.candidates, vault.pins, vault.routing, vault.validators, vault.roots,
              approvals.moves_path(vault), vault.evictions, vault.provenance,
              vault.ledger / "migration" / "events.jsonl", vault.ledger / "rechecks.jsonl",
              vault.ledger / "update.jsonl", vault.ledger / "growth.jsonl", vault.ledger / "release.jsonl"]:
        try:
            s.ledgers.append((p, ledger_read(p)))
        except (OSError, LedgerDamage) as e:
            errs.append(str(e))
    return errs


def _ledger_structure(s: _Suite) -> None:
    """6. 대장 구조 손상 — rid 부재·형식 위반·중복 (Mechanism §3 8항 · §3 2항).
    중복 rid는 기록의 동일성을 깨뜨려 판정을 뒤집으므로 전 대장에 건다."""
    dmg = []
    for p, rs in s.ledgers:
        dmg += ledger_damage(rs, p.name)
    s.ok(f"Ledger rid uniqueness and format (ledgers: {len(s.ledgers)})", dmg)
    if not s.appr_ok:
        s.skip("rid uniqueness and format in the approval ledger", "Could not read the approval ledger — check skipped")


def _delegations(s: _Suite) -> list[str]:
    """7. 위임 성립 요건 (시행령 §5) — 대장 손상에도 죽지 않는다."""
    errs = []
    try:
        dels = authority.enumerate_delegations(s.vault)
        for d in dels:
            if not d["effective"]:
                errs.append(f"{d['title']}: valid delegation clause={d['valid_clause']}, matches approved "
                            f"snapshot={d['approved']}")
        s.rep["delegations"] = len(dels)
    except Exception as e:      # 격리: 위임의 열거가 무엇으로 깨지든 이 검사의 오류로 적는다
        errs.append(f"Delegation check failed: {e}")
    return errs


def _secret_patterns(s: _Suite) -> list[str] | None:
    """8b. 구현이 §9 1항의 표를 그대로 담는가 (§9 2항). 표를 못 읽으면 검사가 성립하지 않으므로
    생략한다 — 표면 계약(§6-2)과 같은 규율이다."""
    if declared_secret_patterns(s.vault) is None:
        return s.skip("Secret pattern equivalence", "Pattern table missing from Mechanism §9(1) — check skipped")
    return secret_pattern_drift(s.vault)


def _approval_integrity(s: _Suite) -> list[str] | None:
    """10. 승인 기록부 정합성 (인과 극대 유일·승인본 해석 — 시행령 §6 7항)."""
    if not s.appr_ok:
        return s.skip("Approval ledger integrity", "Could not read the approval ledger — verdict deferred")
    return approvals.integrity(s.vault)


def _row_errors(r: dict) -> list[str]:
    """승인 기록부 한 행의 기록 동일성·필수 필드 — 전 구간에 건다."""
    errs = []
    if not re.match(RID_RE, str(r.get("rid"))):
        errs.append(f"Invalid rid format: {r.get('rid')}")
    errs += [f"Missing required field: {k}" for k in ("kind", "region", "at") if k not in r]
    if r.get("kind") not in approvals.KINDS:
        errs.append(f"Unknown kind: {r.get('kind')}")
    return errs


def _parent_errors(r: dict, first: bool, known: set) -> list[str]:
    """승인 기록부 한 행의 parents 계약 — 앵커 이후에만 건다. 빈 parents는 파일 첫 기록만 허용한다."""
    parents = r.get("parents")
    if not isinstance(parents, list) or (not parents and not first):
        return ["parents must be a list and may be empty only on the first row"]
    errs = []
    for pp in parents:
        if not isinstance(pp, str):
            errs.append(f"Each item in parents must be a string: {pp!r}")
        elif pp not in known:
            errs.append(f"Unknown parent: {pp}")
    return errs


def _approval_schema(s: _Suite) -> None:
    """11. 대장 스키마 — 기록 동일성·필수 필드는 **전 구간**, parents 계약만 앵커(첫 parents 기록) 이후.
    유산 구간을 무검증으로 두면 앵커 위에 끼운 위조 행이 검증을 통째로 우회한다. 대상은 승인 기록부다."""
    if not s.appr_ok:
        return s.skip("Approval ledger schema", "Could not read the approval ledger — check skipped")
    arecs, errs, known = s.arecs, [], set()
    anchor = ledger_anchor_index(arecs)
    for i, r in enumerate(arecs):
        found = _row_errors(r)
        if anchor is not None and i >= anchor:
            found += _parent_errors(r, i == 0, known)
        errs += [f"Row {i+1}: {e}" for e in found]
        if isinstance(r.get("rid"), str):
            known.add(r["rid"])
    after = 0 if anchor is None else len(arecs) - anchor
    s.ok(f"Approval ledger schema (total rows: {len(arecs)} · rows checked for parents starting at the "
         f"anchor: {after})", errs)


def _eviction_schema(s: _Suite) -> None:
    """11b. 퇴출 기록부 스키마 (Mechanism §9-2 12항) — 같은 규율에 kind별 필수 필드와 `settle`→`evict`
    참조를 더한다. 판독 실패는 5번이 이미 보고했다."""
    erecs = next((rs for p, rs in s.ledgers if p == s.vault.evictions), None)
    if erecs is None:
        return s.skip("Eviction ledger schema", "Could not read the eviction ledger — check skipped")
    s.ok(f"Eviction ledger schema (rows: {len(erecs)})", evictions.schema_errors(erecs))


def _provenance_schema(s: _Suite) -> None:
    """11c. 영수증 출처 원장 스키마 및 논리 이벤트 충돌 검사(#491)."""
    precs = next((rs for p, rs in s.ledgers if p == s.vault.provenance), None)
    if precs is None:
        return s.skip("Provenance ledger schema", "Could not read the provenance ledger. The check could not run")
    s.ok(f"Provenance ledger schema ({len(precs)} rows)", provenance.schema_errors(precs))


def _case_headers(s: _Suite) -> None:
    """12. 사건 파일 헤더 (Mechanism §4 3항) — 파싱 실패를 여기서 직접 보고한다
    (topology_check의 'conflicts 대상 부적격'으로 오보되지 않게)."""
    errs = []
    cdir = s.vault.ledger / "case"
    cases = sorted(cdir.glob("CASE-*.md")) if cdir.is_dir() else []
    for f in cases:
        if not re.match(CASE_RE, f.stem):
            errs.append(f"{f.name}: Invalid case number format")
        c = signatures.parse_case(f)
        if c is None:
            errs.append(f"{f.name}: Failed to parse header")
            continue
        for k in CASE_HEADER:
            if k not in c:
                errs.append(f"{f.name}: Missing required field: {k}")
        if str(c.get("case_no")) != f.stem:
            errs.append(f"{f.name}: case_no does not match the filename ({c.get('case_no')})")
        if str(c.get("status")) not in CASE_STATUS:
            errs.append(f"{f.name}: Unknown status: {c.get('status')}")
        v = c.get("verdict")
        if v is not None and v != "" and str(v) not in CASE_VERDICT:
            errs.append(f"{f.name}: Unknown verdict: {v}")
        if "parties" in c and not isinstance(c["parties"], list):
            errs.append(f"{f.name}: parties is not a list")
    s.ok(f"Case file headers ({len(cases)})", errs)


def _case_dispositions(s: _Suite) -> None:
    recs = next((rs for p, rs in s.ledgers if p == s.vault.candidates), None)
    if recs is None:
        return s.skip("Case disposition", "Could not read the candidate ledger. The check could not run")
    conflicts, incomplete = case_state.problems(s.idx, case_state.by_basis(recs), graph.load_cases(s.vault))
    errs = [c["reason"] for c in conflicts]
    for item in incomplete:
        errs.append(f"{item['case_no']}: {item['reason']} — {item.get('command', 'osk case list')}")
    s.ok("Case disposition", errs)


def _recorded_secrets(s: _Suite) -> list[str]:
    """13. 비밀값 미기록 (Mechanism §9 1·4항).
    보고에는 경로와 패턴 이름만 싣는다 — 비밀값 자체는 절대 싣지 않는다.

    경계별로 실패 조건을 분리한다(#322):
      - 활성 `_scope_memory/`: 미래 세션에 자동 재주입되고 가변이므로 적중 시 FAIL.
      - 과거 불변 `_cited/`·`_raw/`: 패턴 확장 시 기존 기록이 무결성 실패로 전 vault를
        막지 않도록, 판독 실패만 FAIL로 두고 패턴 적중은 `warnings["cited_secrets"]`
        보안 감사 경고로 보고한다."""
    vault, errs, cited_hits = s.vault, [], []
    sm_dirs = sorted((vault.root / vault.scope).rglob("_scope_memory"))
    cited_dirs = sorted([*(vault.root / vault.scope).rglob("_cited"),
                         *(vault.root / vault.scope).rglob("_raw"),
                         vault.root / vault.person / "_cited",
                         vault.root / "_cited"])
    for dirs, bucket in ((sm_dirs, errs), (cited_dirs, cited_hits)):
        for d in dirs:
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*")):
                if not p.is_file():
                    continue
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore")
                except OSError as e:
                    errs.append(f"{p.relative_to(vault.root)}: Failed to read file — {e}")
                    continue
                _, hits = secrets.filter_text(text)
                if hits:
                    bucket.append(f"{p.relative_to(vault.root)}: {sorted(set(hits))}")
    if cited_hits:
        s.rep.setdefault("warnings", {})["cited_secrets"] = cited_hits
    return errs


def _surface_contract(s: _Suite) -> list[str] | None:
    """15. 외부 표면 (Mechanism §6-2). 규범이 선언한 도구 목록이 정본이고, 구현이 그와 동치인지 +
    권위 대장에 손대지 않는지를 대조한다."""
    if declared_tools(s.vault) is None:
        return s.skip("External interface contract", "Tool list missing from Mechanism §6-2 — check skipped")
    return surface_violations(s.vault)


def _surface_lint(s: _Suite) -> list[str] | None:
    """15. 표면 린트 — 도구 목록이 선언된 때만 돈다. 잰 상주 비용을 보고에 싣는다."""
    if declared_tools(s.vault) is None:
        return None
    errs = surface_lint(s.vault, s.read_tools, person_tool=s.person_tool)
    if _last_surface_cost:
        s.rep["surface_cost"] = dict(_last_surface_cost)
    return errs


def _cluster_overview(s: _Suite) -> None:
    """16. 군집 허브 노드 (헌법 3조 8항 · 시행령 §3 6항 · Mechanism §6-1)."""
    co = cluster_overview_report(s.vault, s.idx)
    s.rep["cluster_overview"] = co
    active = validator_active(s.vault, "cluster-overview")
    s.rep["cluster_overview_active"] = active
    s.gated("Cluster hub nodes", _cluster_overview_errors(co), active)


def _old_formats(s: _Suite) -> list[str]:
    """옛 형식 (Mechanism §5 4항 · §6-1 4항). 엔진이 읽지 않는 옛 자리의 기록, 옛 제목 `## 근거`,
    `derived-from`의 비노드 대상 — 남은 것은 근거에서 말없이 빠지므로 규칙의 활성과 무관하게 실패다.
    종류마다의 수를 싣는다 — `evidence_section_leftovers`는 비노드 대상이 남은 노드의 수다."""
    found = old_formats.scan(s.vault, s.idx)
    s.rep["old_formats"] = old_formats.counts(found)
    s.rep["evidence_section_leftovers"] = len(found["derived"])
    return old_formats.problems(found)


def _evidence_section(s: _Suite) -> None:
    """17. 노드 끝 근거 절 (헌법 9조 2항 · 시행령 §7 2항 · Mechanism §6-1 4항)."""
    external = roots.Roots(s.vault)
    ev = evidence_section_report(s.vault, s.idx, external, s.idx.records())
    s.rep["evidence_section"] = ev
    s.rep["evidence_section_checks"] = {"url": "format_only", "claim_support": "not_checked"}
    # 이 기기에 없는 외부 루트 — 위반이 아니라 보류이며 루트마다 한 번 알린다
    s.rep["evidence_section_held"] = external.held
    active = validator_active(s.vault, "evidence-section")
    s.rep["evidence_section_active"] = active
    s.gated("Evidence section", [f"{n}: {e}" for n, es in sorted(ev.items()) for e in es], active)


LEGACY_3COL_CHECK = evidence.LEGACY_3COL_CHECK
LEGACY_3COL_ERR = "Legacy three-column observation lines remain. Run `osk doctor --migrate` to convert them to two columns"


def legacy_3col_report(idx: "graph.Index") -> dict[str, int]:
    """노드별 구형 3칸 관측 줄 수(#491 Step 4). 없는 노드는 싣지 않는다."""
    out: dict[str, int] = {}
    for name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            n = idx.node(path)
        except (OSError, ValueError):
            continue
        cnt = len(evidence.legacy_3col_lines(n.body))
        if cnt:
            out[name] = cnt
    return out


def _legacy_3col(s: _Suite) -> None:
    """18. 구형 3칸 관측 줄 이행 미완료 (헌법 8조 6항 · Mechanism §8 9항 · 시행령 §11 2항 예외).
    v6.3부터는 `evidence-section` 활성화 여부와 무관하게 모든 저장소에서 즉시 FAIL로 잡아
    `osk doctor --migrate` 일괄 이행을 강제한다(#491 Step 4). 오류 문구는 노드당 고정 문자열로
    두어 줄 수 변동이 `update_health` 비교를 흔들지 않게 한다."""
    found = legacy_3col_report(s.idx)
    s.rep["evidence_section_legacy_3col"] = {
        "nodes": len(found),
        "lines": sum(found.values()),
        "fix": "osk doctor --migrate",
    }
    s.ok(LEGACY_3COL_CHECK, [f"{n}: {LEGACY_3COL_ERR}" for n in sorted(found)])


# 검사의 등록부 — `(이름, 검사)`. 이름은 검사가 위반 목록을 돌려줄 때의 보고 이름이고, 검사가 예외를 올렸을 때
# 그 실패를 적는 이름이다. 검사를 더하는 일은 여기에 한 줄을 더하는 일이다.
CHECKS = (
    ("Node contract", _nodes),
    ("Space layout and `_` rule", lambda s: placement.layout_violations(s.vault)),              # 2. 배치 (Mechanism §1)
    ("raw storage boundary", lambda s: raw.storage_violations(s.vault)),
    ("Legacy formats", _old_formats),
    ("Reference topology", lambda s: topology.topology_check(s.vault, s.idx)),                    # 3. 헌법 8조 3항
    ("Duplicate node names", lambda s: [f"{stem}: {v}" for stem, v in s.idx.dup_stems.items()]),
    ("Unresolved reference warnings", _reference_warnings),
    ("Evidence recheck candidates", _rechecks),
    ("Approval ledger", _approvals),
    ("Ledger JSON integrity", _ledgers),
    ("Ledger rid uniqueness and format", _ledger_structure),
    ("Three delegation requirements", _delegations),
    ("Positive and negative tests for the secret filter", lambda s: secrets.self_test()),                            # 8. Mechanism §9 2항
    ("Secret patterns match the specification", _secret_patterns),
    ("Approval ledger integrity (stale regions and approved snapshot resolution)", _approval_integrity),
    ("Approval ledger schema", _approval_schema),
    ("Eviction ledger schema", _eviction_schema),
    ("Provenance ledger schema", _provenance_schema),
    ("Case file headers", _case_headers),
    ("Case disposition", _case_dispositions),
    ("No secrets recorded in citation records or _scope_memory", _recorded_secrets),
    # 14. 정합성 검사 — 충돌 후보 (헌법 12조 1·2항). 기계 판정이 가능한 유형만 검출해 **보고**한다.
    #     상정·각하는 검증기의 일이 아니므로 대장에 자동으로 기록하지 않는다(헌법 12조 3항 · 시행령 §11 3항).
    ("Consistency check (no conflict candidates)", lambda s: conflict_candidates(s.idx)),
    ("External interface contract (tool list and prohibition on exposing authority operations)", _surface_contract),
    ("Interface lint (schema validity and usage guidance)", _surface_lint),
    # 15b. 운용 안내문(public-docs/SETUP.md) ↔ 규범·파서. 문서 표류는 조용하다 — 검증기가 문서를 보지 않으면
    #      감사로만 드러나고, 그 사이 새 세션이 안내문을 먼저 읽고 시작한다(감사 2026-09-02: 도구 수·이름·
    #      CLI 표). 인스턴스에 `public-docs/`가 없으면 빈 목록이라 자연히 통과한다.
    ("Setup guide cross-check (tool list and CLI table)", lambda s: setup_doc_drift(s.vault)),
    ("Cluster hub nodes", _cluster_overview),
    ("Evidence section", _evidence_section),
    (LEGACY_3COL_CHECK, _legacy_3col),
)


def run(vault: Vault, read_tools, full: bool = False, *, person_tool: bool = False,
        idx=None, include_rechecks: bool = True) -> dict:
    """수트 전체. `read_tools`는 표면이 내놓는 도구의 목록을 읽는 함수다 — 표면 린트(15)가 부른다.
    `full`이면 검사마다 위반을 자르지 않고 등록부의 이름으로 싣는다 — 갱신 앞뒤를 견주는 점검
    (`doctor.health`)이 쓴다.

    검증기는 어떤 입력에도 죽지 않는다(시행령 §11) — 검사가 올린 예외도 그 검사의 실패로 보고한다."""
    s = _Suite(vault, read_tools, full, person_tool=person_tool, idx=idx)
    for name, check in CHECKS:
        # Health comparisons never return these advisory Git history diffs.
        if not include_rechecks and check is _rechecks:
            continue
        s.check = name
        try:
            errs = check(s)
            if errs is not None:
                s.ok(name, errs)
        except Exception as e:
            s.ok(name, [f"Check execution failed: {e}"])
    s.rep["verdict"] = "PASS" if not s.rep["fail"] else "FAIL"
    return s.rep


def evidence_errors(vault: Vault, text: str, idx: "graph.Index | None" = None, records=None,
                    external=None) -> list[str]:
    """노드 끝 관측 절의 줄마다 형식과 좌표의 해석(Mechanism §6-1 4항). `text`는 본문이다. 절의 판정은
    쓰기 검사와 같은 것이다(`evidence.violations`). `derived-from`에 남은 비노드 대상은 옛 형식의
    검사가 따로 알린다(`old_formats`)."""
    return [v.text for v in evidence.violations(vault, text, idx, records, external)]


def evidence_section_report(vault: Vault, idx: "graph.Index", external=None, records=None) -> dict:
    """노드별 근거 절 위반(Mechanism §6-1 4항). 위반이 없는 노드는 싣지 않는다. 보류된 외부
    루트는 위반이 아니므로 여기 없고 `external.held`에 모인다."""
    records = records or raw.Records(vault)
    out = {}
    for name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            n = idx.node(path)
        except (OSError, ValueError):
            continue
        errs = evidence_errors(vault, n.body, idx, records, external)
        if errs:
            out[name] = errs
    return out


def validator_active(vault: Vault, rule: str, *, strict: bool = False) -> bool:
    """검증기 규칙의 활성 여부 (Mechanism §6-1). 규칙별 인과 극대가 현재
    상태이고, 대장이 없거나 미확정(분기)이면 비활성이다 — fail-open이 아니라
    보고-전용으로 남는 쪽이 안전하다(시행령 §11 2항: 집행은 활성화 뒤에만).
    쓰기 응답은 `strict=True`로 대장 판독 실패와 비활성을 구분한다."""
    try:
        recs = ledger_read(vault.validators)
    except (OSError, LedgerDamage):
        if strict:
            raise
        return False
    r = resolve_one(recs, rule, "rule")
    return bool(r and r.get("kind") == "activate")


RULES = ("cluster-overview", "evidence-section")


class Cover(NamedTuple):
    """켜지는 규칙의 위반 한 종류가 새로 들어오지 않게 하는 길과, 이미 있는 것을 고치는 길."""
    write: str          # 새 위반을 쓰기가 어떻게 다루는가 — reject(거부) · fix(고쳐 적는다) · save(받고 보고한다)
    repair: str         # 이미 있는 위반을 고치는 길
    norm: str = ""      # `save`인 까닭 — 그 저장을 요구하는 조문


# 켜지는 규칙(`RULES`)의 위반 종류마다 한 행. 규칙이 켜지면 그 위반은 verdict를 FAIL로 만든다 — 새 위반을
# 막는 쓰기 검사와 이미 있는 위반을 고치는 길이 없으면 받는 쪽은 FAIL을 풀 길이 없다. 관측 절 규칙은 쓰기
# 검사보다 보름 먼저 켜졌고(2026-11-01 · 11-16) 고치는 길은 한 달 뒤에 왔다. 새 규칙과 새 위반 종류는 이
# 표의 행과 함께 들어온다 — 구조 시험이 표와 실제 쓰기를 견준다(`tests/growth_cases/rechecks.py`의 rule cover).
#
# `cluster-overview`의 `unreachable`은 새 노드에 한해서다: 쓰기가 새 노드를 허브에 건다(`write`의 자리 걸기).
# 허브 본문에서 Link를 지우는 쓰기는 막지 않는다 — 군집을 다시 짜는 중간 상태이고, 조직 검토가 잇는다.
COVER = {
    "cluster-overview": {
        "hub": Cover("reject", "Organization review (`organization plan --scope <scope>`)"),
        "unreachable": Cover("fix", "Organization review (`organization plan --scope <scope>`)"),
    },
    "evidence-section": {
        "section": Cover("reject", "`osk doctor --repair`"),
        "form": Cover("reject", "`osk doctor --repair`"),
        "node": Cover("reject", "Repair instructions from `osk doctor --repair`"),
        "reference": Cover("save", "Repair instructions from `osk doctor --repair`", "Mechanism §9-4(1)"),
        "date": Cover("fix", "`osk doctor --migrate`"),
    },
}
AUTO_REASON = "0 violations — rule activated automatically"
AUTO_EVERY = 24 * 3600      # 근거 절 검사는 노드 2천여 개에 8초 — 하루 한 번만 잰다


def auto_activate(vault: Vault, idx=None, *, now: float | None = None) -> list[str]:
    """기록이 없는 규칙의 위반이 0이면 활성화를 적는다(시행령 §11 3항, Mechanism §6-1 2항).
    기록이 있는 규칙 — 사용자가 해제한 것도 — 은 건드리지 않는다. 잰 시각은 기기 로컬에 두고
    하루 한 번만 잰다. 켠 규칙을 낸다."""
    import time
    todo = [r for r in RULES if not any(x.get("rule") == r for x in ledger_read(vault.validators))]
    # worktree들은 git 디렉터리를 나눠 쓰지만 노드와 대장은 저마다다 — 잰 시각도 작업 트리마다 둔다
    key = hashlib.sha256(str(vault.root).encode("utf-8")).hexdigest()[:16]
    mark = core.local_lock_path(f"osk-validators-auto-{key}.json", vault.root)
    now = time.time() if now is None else now
    try:
        if not todo or now - json.loads(mark.read_text(encoding="utf-8"))["at"] < AUTO_EVERY:
            return []
    except (OSError, ValueError, KeyError, TypeError):
        pass
    mark.write_text(json.dumps({"at": now}), encoding="utf-8")   # 먼저 적어 겹친 작업이 다시 재지 않게 한다
    idx = idx or graph.Index(vault)
    clean = {"cluster-overview": lambda: not _cluster_overview_errors(cluster_overview_report(vault, idx)),
             "evidence-section": lambda: not evidence_section_report(vault, idx, roots.Roots(vault), raw.Records(vault))}
    on = []
    for r in todo:
        if not clean[r]():
            continue
        try:
            # 재는 사이 생긴 기록 — 사용자의 해제도 — 은 대장 잠금 안에서 보고 물러선다
            ledger_append(vault.validators, {"kind": "activate", "rule": r, "reason": AUTO_REASON},
                          expect=lambda recs, r=r: any(x.get("rule") == r for x in recs) and "A record was added during the check")
            on.append(r)
        except ValueError:
            pass
    return on


def _cluster_overview_errors(co: dict) -> list[str]:
    """`cluster_overview_report`의 군집별 상태를 위반 문구로 — verdict와 자동 활성화가 같이 쓴다."""
    errs = []
    for c, st in sorted(co.items()):
        if not st["overview"]:
            errs.append(f"{c}: No hub node shares the cluster's name")
            continue
        if st.get("hubless"):
            errs.append(f"{c}: Subclusters without a hub ({len(st['hubless'])}) — {', '.join(st['hubless'][:3])}")
        if st["unreachable"]:
            errs.append(f"{c}: Nodes unreachable from the hub: {st['unreachable']}")
    return errs


def cluster_overview_report(vault: Vault, idx: "graph.Index") -> dict:
    """군집 허브 노드 검사 (헌법 3조 8항 · 시행령 §3 6항) — 군집별 (a) 동명
    허브 노드 존재, (b) 허브에서 **Link의 방향**(헌법 8조 4항)을 따라
    출발했을 때 전 구성 노드의 도달 가능성. 도달은 허브가 가리키는 것으로
    성립하고, 노드가 허브를 가리키는 것으로는 성립하지 않는다.

    간선은 **본문 Link의 노드 대상만**이며 **군집 안으로 한정**한다 —
    Predicate Edge는 근거·사건의 관계라 세지 않고(`_outgoing_refs` 참조),
    군집 밖 대상은 위상 규칙의 몫이며, 비노드 대상(원자료·대장)은 노드
    그래프가 아니다. Workbench 구획은 자체 계약을 따르므로 제외한다(§6-1 3항).

    묶음은 **최상위 군집**이며 하위 군집의 노드도 그 안에 든다. 구판은
    폴더별로 따로 판정해서 **층 사이의 도달을 전혀 검사하지 못했다** — 부모
    허브가 하위 허브를 안 가리켜도, 떠난 노드를 계속 가리켜도 미직결이 0으로
    나왔다(실측 재현). 헌법 3조 8항이 요구하는 것은 *"최상위 허브에서 하위
    허브를 거쳐"* 닿는 것이므로, 출발점은 하나이고 구성원은 하위를 포함한다.

    하위 허브의 식별은 **이름이 한다** — 군집 폴더와 이름이 같은 노드가 그
    군집의 허브다(`placement.is_hub`). 별도의 종이 아니라 자리이므로 노드에 표식이
    붙지 않는다(시행령 §3 7항). 허브가 없는 하위 폴더는 `hubless`로 보고한다 —
    그 안의 노드는 부모가 직접 가리키지 않는 한 미직결이 된다.

    시행령 §3 7항의 "항해의 내부 노드는 허브뿐"과 "각 노드는 하나의 갈래에
    속한다"는 여전히 검사하지 않는다(A안).
    순회는 방문 집합 위에서만 전진하므로 상호·자기 참조의 순환에서도 종료가
    보장된다."""
    clusters: dict = {}
    subdirs: dict = {}
    for stem, (p, _k) in idx.nodes.items():
        rel = p.relative_to(vault.root)
        if "Workbench" in rel.parts or rel.parts[0] == "_governance":
            continue
        if len(rel.parts) < 3:
            continue                      # Space 루트 직속은 군집이 아니다
        top = vault.root / rel.parts[0] / rel.parts[1]
        clusters.setdefault(top, set()).add(stem)
        subdirs.setdefault(top, set()).add(p.parent)
    out = {}
    for cdir, members in clusters.items():
        key = str(cdir.relative_to(vault.root)).replace("\\", "/")
        ov = cdir.name
        if ov not in members:
            out[key] = {"overview": False, "nodes": len(members),
                        "unreachable": len(members)}
            continue
        seen, queue = {ov}, [ov]
        while queue:
            for t in _outgoing_refs(idx, queue.pop(), members) - seen:
                seen.add(t)
                queue.append(t)
        unreach = sorted(members - seen)
        # 허브 없는 하위 폴더 — 그 안의 노드는 부모가 직접 가리키지 않는 한
        # 미직결이 된다. 원인을 미직결 목록이 아니라 **자리**로 보고해야
        # 고치는 쪽이 무엇을 만들지 안다.
        hubless = sorted(
            str(d.relative_to(vault.root)).replace("\\", "/")
            for d in subdirs.get(cdir, ()) if d.name not in members)
        st = {"overview": True, "nodes": len(members),
              "unreachable": len(unreach)}
        if unreach:
            st["orphans"] = unreach[:20]
        if hubless:
            st["hubless"] = hubless
        out[key] = st
    return out


def _outgoing_refs(idx: "graph.Index", stem: str, members: set) -> set:
    """`stem` 노드가 **본문 Link로** 가리키는 군집 구성원 (헌법 8조 4항).

    Predicate Edge는 세지 않는다(Mechanism §6-1 3항). 도달이 `derived-from`을
    세면 고아를 지우는 가장 싼 길이 근거를 하나 더 다는 것이 되어, 검증기의
    압력이 증거 계층으로 샌다 — 근거는 조건부인데(헌법 9조 1항) 도달은
    필수이므로, 필수를 조건부 위에 얹지 않는다.

    이름형·경로형 Link 모두 마지막 조각으로 접는다. 구성원이 아닌 대상 —
    군집 밖 노드·비노드 — 은 마지막 교집합에서 떨어진다."""
    n = idx.node(idx.nodes[stem][0])
    near = set()
    for t in set(n.wikilinks()):
        base = t.rsplit("/", 1)[-1].strip()
        title = base[:-3] if base.endswith(".md") else base
        live, _ = idx.lookup_name(title)
        if len(live) == 1:
            near.add(live[0][0].stem)
    near.discard(stem)
    return near & members


# 상주 표면 비용의 상한 — 초과는 회귀다. 이 blob(도구의 이름·설명·스키마)은
# 클라이언트가 접속할 때 문맥에 들어가 세션 내내 모든 요청에 실려 다닌다.
# 그 성장이 조용히 일어나지 못하게 하는 **래칫**이 이 상수다: 설명이 자라든
# (가르침 — 글로 줄일 수 있다) 스키마가 자라든(인자 수·타입 복잡도 — 글로 못
# 줄인다) 여기를 올려야 하고, 올릴 때는 사유를 남긴다. 분해는 검증기 보고의
# `surface_cost`가 매 실행 싣는다 — 다음 상향 때 어느 쪽이 자랐는지 그 자리에서
# 보인다.
#   5000 → 5600: append_raw 노출 (`_raw/` 기록 통로의 표면 연결).
#   5600 → 6100: read_raw 노출 (기록의 명시 회상 — Mechanism §9 8항).
#   6100 → 6300: §6-2 7항 감사가 적발한 가르침 결손 보강 — `space`의 실제
#     형식, 결속 후 생략, 재호출 비안전성, 절단의 비대칭. 감사에서 이것들이
#     없어 실제로 막혔다(예산이 막는 것은 비대이지 필요한 가르침이 아니다).
#   6300 → 7000: working_memory(현 scope_memory) 노출 (Mechanism §9-2).
#   7000 → 7400: §6-2 7항 감사가 적발한 결손 셋 — `space`의 실제 범위,
#     비밀값이 성공하면서 치환된다는 것, `text:""`의 의미와 되돌리는 법.
#     함께 `overview`가 `clusters`를 '그대로 space에 넣으라'고 하던 것을
#     바로잡았다 — 한 도구의 설명이 다른 도구를 반박하고 있었다.
#
# (2026-08-22: 예전 머리 문구는 "막는 것은 설명의 비대이지 도구 수가 아니다"라
#  했으나 실측상 blob의 절반 이상이 스키마였다 — 이름과 실제가 어긋나 위
#  문구로 바로잡았다. 기계는 그대로다: 매 상향이 사유와 함께 남는 의도된
#  결정이 되는 것, 그것이 이 상수의 일이다.)
#   7400 → 7500: working_memory → scope_memory 개명 + 공유성 가르침(모든
#     세션과 기기가 같은 것을 본다 — 세션 한정 상태 금지). 실측으로 세션
#     한정 상태가 유입돼 개명했고, 그 이유가 설명에 실려야 재발을 막는다.
#   7500 → 7700: `overview`의 `include` — 훅이 호스트 한도(Claude Code 1만 자·Kiro
#     3천 자) 때문에 접은 블록을 돌려받는 통로(Mechanism §9-3 1항, 2026-09-27
#     개정). 대부분 스키마(블록 이름 열거 +136)다. 정확한 호출은 훅의 접은 줄이
#     알려 주므로 설명은 한 문장(+52)으로 둔다.
#   7700 유지(2026-10-04): append_raw·read_raw → cite_round·read_cited(시행령 §2 2항
#     개정). 인용은 턴 좌표만 받고 발화는 엔진이 옮기므로 라운드 본문 인자가 빠졌다.
#     read_cited는 원본 턴 좌표도 받는다(Mechanism §9 8항) — 샌드박스 안의 정기
#     실행이 CLI 없이 끝난 대화의 턴을 읽는 길이다. cite_round·search 설명을 줄여 맞췄다.
#   7700 → 7800: `update_node`의 `rechecked`(Mechanism §4-1 2항 개정, 2026-10-06). 근거를
#     다시 넣는 배선과 재검토 완료를 갈랐다 — 근거를 다른 까닭으로 다시 넣은 호출이 점검을
#     닫지 않는다. 스키마만 자란다(+92). 쓰는 법은 후보와 함께 오는 `rechecks.close`가
#     가르치므로 설명에는 싣지 않는다.
#   7800 → 7900: `cite_round`의 `space`(시행령 §3 9항·Mechanism §9-4 3항, 2026-10-12). 소속
#     scope 없는 대화의 첫 인용이 그 대화의 착지를 정한다. 스키마만 자란다(+60). 쓰는 법은
#     소속 없는 대화의 검토 지시(`integration.unlanded`)가 가르치므로 설명에는 싣지 않는다.
#   7900 → 8000: `read_cited`의 `conversation`·`through`(#219·#220, 2026-10-22). 밀린 검토의 범위를
#     한 번에 읽는다. 스키마만 자란다(+129). 쓰는 법과 `cite_round`의 짧은 턴 ID는 대화 검토
#     안내(`integration.prompt`)가 가르치므로 설명에는 싣지 않는다.
#   8000 유지(2026-10-23): `search`의 `session`(#170, 시행령 §8 3항 locality). 스키마만 자란다(+62).
#     올리기 전에 군더더기를 심의했다 — 도구 설명이 docstring의 들여쓰기 공백(38줄 × 4칸)까지
#     싣고 있었다. 그것을 걷어(-152, `mcp_server._apply_prune`) 맞췄고, 설명의 내용은 그대로다.
#     쓰는 법은 세션 시작 문구가 가르친다.
#   8000 유지(2026-12-02): 13번째 도구 `rename_node`(#442, Mechanism §6-2 7항 개정).
#     `mcp_server._compress_nullable`이 단순 스칼라 nullable `{"anyOf":[{"type":"<T>"},{"type":"null"}]}`을
#     표준 단축형 `{"type":["<T>","null"]}`으로 접어(-483) 8000 예산 안에 수용했다(실측 7987).
#   8000 유지(2026-12-25): 14번째 도구 `delete_node`(Mechanism §6-2 7항 개정).
SCHEMA_BUDGET = 8000

# 마지막 표면 린트의 상주 비용 분해 — surface_lint가 채우고 run이 보고에 싣는다.
_last_surface_cost: dict | None = None


def surface_lint(vault: Vault, read_tools, *, person_tool: bool = False) -> list[str]:
    """발행 스키마의 **결정론적 불변식**. 이번 감사가 도출한 것들이며, 이 검사가
    잡는 것은 엔진의 옳음이 아니라 **표면의 가르침**이 낡는 일이다(10차 ④).

    실제 수행 시뮬레이션은 여기 넣지 않는다 — 비결정론적이고, 그 자리는 시험이
    아니라 §6-2 7항의 개정 관문이다.

    `read_tools`는 도구마다 `name`·`description`·`inputSchema`를 내놓는 함수다
    (`mcp_server.published_tools`). 표면이 건넨다 — 검증기는 표면을 읽지 않는다. 읽다가 난 실패는
    이 검사의 실패다."""
    import json as _json
    errs = []
    try:
        tools = [SimpleNamespace(**tool) for tool in read_tools()]
    except Exception as e:      # 격리: 표면이 건넨 읽는 함수는 무엇이든 낼 수 있다 — 그 실패는 이 검사의 실패다
        return [f"Failed to read the published tool definitions: {e}"]
    blob = _json.dumps([{"name": t.name, "description": t.description,
                         "inputSchema": t.inputSchema} for t in tools],
                       ensure_ascii=False)
    # 측정을 남긴다 — 보고(run)가 이 값을 싣는다. 판정과 보고가 딴 자로 재면
    # 조용히 갈라지므로, 재는 자리는 여기 하나다.
    global _last_surface_cost
    _last_surface_cost = {
        "total": len(blob), "budget": SCHEMA_BUDGET,
        "headroom": SCHEMA_BUDGET - len(blob),
        "description": sum(len(t.description or "") for t in tools),
        "schema": sum(len(_json.dumps(t.inputSchema, ensure_ascii=False))
                      for t in tools)}
    if len(blob) > SCHEMA_BUDGET:
        errs.append(f"Resident schema budget exceeded: {len(blob)} characters > {SCHEMA_BUDGET}")
    for t in tools:
        s = t.inputSchema or {}
        props = s.get("properties") or {}
        req = set(s.get("required") or [])
        # ⓐ required ⊆ properties — 순진한 title 가지치기가 만든 자기모순의 고정
        if not req <= set(props):
            errs.append(f"{t.name}: required lists keys missing from properties: {sorted(req - set(props))}")
        # ⓑ pydantic 자동 title 주석 부재 (상주 예산의 낭비)
        for k, v in props.items():
            if isinstance(v, dict) and "title" in v:
                errs.append(f"{t.name}.{k}: Auto-generated title annotation remains")
        # ⓒ 필수 인자는 설명이나 스키마 제약에 등장해야 한다 — 침묵 필수 금지
        for k in sorted(req):
            v = props.get(k) or {}
            constrained = any(x in v for x in
                              ("enum", "pattern", "minimum", "maximum",
                               "minLength", "maxLength", "minItems"))
            if k not in (t.description or "") and not constrained:
                errs.append(f"{t.name}.{k}: Required argument has no schema constraints and is missing from "
                            "the tool description")
    # ⓒ-2 **등록부 대 선언 목록** — `surface_violations`의 AST 검사는 `@mcp.tool()`
    #    데코레이터만 보므로 `mcp.add_tool(fn, name=…)`으로 등재한 도구를 놓친다
    #    (FastMCP에 실재하는 API다). 여기는 이미 **런타임 등록부**를 읽고 있으니
    #    같은 자리에서 대조하면 정적 분석의 사각이 닫힌다 — 무엇이 선언됐는지가
    #    곧 클라이언트의 능력이라는 §6-2 1항의 전제가 그렇게 지켜진다.
    declared = declared_tools(vault, person_tool=person_tool)
    if declared is not None:      # 정본 부재는 `surface_violations`가 이미 보고한다
        reg_names = {t.name for t in tools}
        for extra in sorted(reg_names - set(declared)):
            errs.append(f"Undeclared tool in the registry: {extra}")
        for missing in sorted(set(declared) - reg_names):
            errs.append(f"Declared tool missing from the registry: {missing}")
    # ⓓ search 결과 필드 계약 — `updated`는 실어야 하고(시기 필터), 서명
    #    폐지로 `signed`는 표면에서 사라져야 한다(그 필드로 권한 추정 금지)
    names = {t.name for t in tools}
    if "search" in names:
        try:
            import osk.search as _s
            src = (Path(_s.__file__).read_text(encoding="utf-8"))
            if '"updated"' not in src:
                errs.append("The search result contract is missing \"updated\"")
            if 'r["signed"]' in src or '"signed":' in src:
                errs.append("The retired signed field still appears in search results")
        except Exception as e:      # 격리: 검증기는 죽지 않는다 — 이 대조의 실패는 오류로 적는다
            errs.append(f"Failed to read the search result contract: {e}")
    # ⓔ 군집 거부가 유효 목록을 싣는가
    try:
        import osk.cluster_gate as _g
        if "cluster_names(vault)" not in Path(_g.__file__).read_text(encoding="utf-8"):
            errs.append("Cluster rejection message does not include the list of valid clusters")
    except Exception as e:      # 격리: 검증기는 죽지 않는다 — 이 대조의 실패는 오류로 적는다
        errs.append(f"Failed to read the cluster rejection message: {e}")
    # ⓕ 설명에 박힌 수치는 낡는다 — working_memory 설명의 상한 수치는 계수
    #    (wm.LIMIT)와 같아야 한다. 계수를 개정하면 이 검사가 설명의 낡음을 잡는다.
    if "scope_memory" in names:
        try:
            import osk.scope_memory as _sm
            wmt = next(t for t in tools if t.name == "scope_memory")
            if str(_sm.LIMIT) not in (wmt.description or ""):
                errs.append("The limit in the scope_memory description differs from the constant ("
                            f"{_sm.LIMIT} characters)")
        except Exception as e:      # 격리: 검증기는 죽지 않는다 — 이 대조의 실패는 오류로 적는다
            errs.append(f"Failed to compare the character limits: {e}")
    return errs


# Mechanism §6-2 2항 — 표면에서 금지된 권위 심벌 (보호영역 권위·구체제 서명)
FORBIDDEN_CALLS = ("protect", "unprotect", "approve", "revert",
                   "sign", "unsign", "restore_for_dismissal")
# 권위 대장을 가리키는 식 — 저장소의 대장 자리(`vault.roots`)이거나 승인 기록부의 자리(`approvals.ledger_path(vault)`).
# signatures·pins는 새 기록을 추가하지 않는 보존 기록이다(Mechanism §3 9항·§6) — 표면도 쓰지 않는다.
AUTHORITY_LEDGERS = ("signatures", "pins", "roots")   # roots — Mechanism §1 6항


def _approvals_ledger_names(tree) -> set[str]:
    """이 파일이 승인 기록부의 자리를 부르는 이름들 — `approvals.ledger_path`, 별칭, 이름으로 가져온 것."""
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            from_approvals = (n.module or "").split(".")[-1] == "approvals"
            for a in n.names:
                if a.name == "approvals":
                    names.add(f"{a.asname or a.name}.ledger_path")
                elif from_approvals and a.name == "ledger_path":
                    names.add(a.asname or a.name)
        elif isinstance(n, ast.Import):
            names.update(f"{a.asname or a.name}.ledger_path" for a in n.names if a.name.split(".")[-1] == "approvals")
    return names


def _authority_ledger(arg, approvals: set[str]) -> str | None:
    """`ledger_append`의 첫 인자가 권위 대장을 가리키면 그 이름."""
    if isinstance(arg, ast.Attribute) and arg.attr in AUTHORITY_LEDGERS:
        return arg.attr
    if isinstance(arg, ast.Call):
        callee = ast.unparse(arg.func)             # 다른 모듈을 거친 것도 본다: `write.approvals.ledger_path(vault)`
        if callee in approvals or (callee.rsplit(".", 1)[-1] == "ledger_path" and "approvals" in callee):
            return "approvals"
    return None


def declared_secret_patterns(vault: Vault) -> dict[str, str] | None:
    """Mechanism §9 1항의 패턴 표 — **규범이 필터의 정본이다.**

    `declared_tools`와 같은 규율이다. 이 표가 조문에 있다는 것은 코드만 고치면
    규범과 갈린다는 뜻인데, 갈렸다는 사실을 알려 주는 자리가 없었다 — 그래서
    경계 결함(`\\b`가 한글 조사 직결 토큰을 놓친다)이 조문과 코드 양쪽에 함께
    오래 남았다. 정본을 읽어 대조하면 다음에는 한쪽만 고칠 수 없다.

    표를 못 읽으면 `None`이다 — 호출부가 그것을 거부로 다룬다(fail-closed)."""
    import re as _re
    try:
        text = (vault.root / "_governance/Mechanism.md").read_text(encoding="utf-8")
    except OSError:
        return None
    # 종결자는 `§9-2`**또는 문서 끝**이다 — 규범 원본에서는 §9-2가 뒤따르지만,
    # 발췌를 심는 시험 vault에서는 §9가 마지막일 수 있다. 하나만 보면 그런
    # vault에서 표가 통째로 안 읽혀 "정본 부재"가 된다.
    sec = _re.search(r"^## §9 .*?(?=^## §9-2|\Z)", text, _re.M | _re.S)
    if not sec:
        return None
    out = {}
    for line in sec.group(0).split("\n"):
        m = _re.match(r"^\s*\|\s*([a-z0-9][a-z0-9-]*)\s*\|\s*`(.+?)`\s*\|\s*$",
                      line)
        if m:
            out[m.group(1)] = m.group(2)
    return out or None


def secret_pattern_drift(vault: Vault) -> list[str]:
    """구현(`secrets.PATTERNS`)과 조문(§9 1항 표)의 차이 — 빈 목록이면 동치."""
    declared = declared_secret_patterns(vault)
    if declared is None:
        return ["Could not read the pattern table in Mechanism §9(1) — no canonical source for the filter"]
    errs = []
    for name in sorted(set(declared) - set(secrets.PATTERNS)):
        errs.append(f"Pattern declared in the specification is missing from the implementation: {name}")
    for name in sorted(set(secrets.PATTERNS) - set(declared)):
        errs.append(f"Undeclared pattern found in the implementation: {name}")
    for name in sorted(set(declared) & set(secrets.PATTERNS)):
        if declared[name] != secrets.PATTERNS[name]:
            errs.append(f"Pattern differs from the specification: {name}\n    Specification: "
                        f"{declared[name]}\n    Implementation: {secrets.PATTERNS[name]}")
    return errs


def declared_tools(vault: Vault, *, person_tool: bool = False) -> list[str] | None:
    """Mechanism §6-2 7항의 일반 도구와 해당 검토에서만 추가되는 도구."""
    import re as _re
    try:
        text = (vault.root / "_governance/Mechanism.md").read_text(encoding="utf-8")
    except OSError:
        return None
    m = _re.search(r"^## §6-2 .*?```\n(.*?)```", text, _re.M | _re.S)
    if not m:
        return None
    names = m.group(1).split()
    if person_tool and "`search_person`" in text[m.end():].partition("\n8. ")[0]:
        names.append("search_person")
    return sorted(names)


def cli_commands() -> tuple[set[str], set[str]]:
    """CLI 명령을 **파서 자신**에게 묻는다 — (전체 경로, 잎).

    소스 문자열을 정규식으로 훑는 방식은 정의 형태가 조금만 달라도 조용히
    빠진다: `DELEGATED`의 `update`·`release`는 들여쓰기 때문에 **하나도 걸리지
    않았고**, 그래서 안내문에서 그 두 행을 지워도 검사가 통과했다(리뷰 지적,
    실측). 명령이 무엇인지 아는 것은 파서이므로 파서에서 만든다.

    잎을 따로 돌려주는 이유: `raw`·`sm`은 그 자체로 칠 수 있는 명령이 아니라
    하위 명령을 요구하는 묶음이다. 안내문이 적어야 하는 것은 사용자가 실제로
    치는 `raw migrate` 쪽이고, 묶음 이름을 적는 것은 잘못이 아니다."""
    import argparse as _ap
    allc: set[str] = set()
    leaves: set[str] = set()

    def walk(parser, prefix=""):
        subs = [a for a in parser._actions
                if isinstance(a, _ap._SubParsersAction)]
        if not subs and prefix:
            leaves.add(prefix)
            return
        for act in subs:
            for name, sp in act.choices.items():
                path = (prefix + " " + name).strip()
                allc.add(path)
                walk(sp, path)

    walk(cli_parser.build_parser())
    return allc, leaves


def setup_doc_drift(vault: Vault) -> list[str]:
    """운용 안내문(`public-docs/SETUP.md`)이 규범·구현과 어긋나는가.

    표류는 코드에서만 나는 것이 아니다. 감사 2026-09-02이 찾은 한 무리는
    **안내문이 없어진 제도를 가르치는 것**이었다 — 도구를 열한 종이라 세고,
    있지도 않은 `move_node`를 적었으며, CLI 표에 `validators`가 빠져 있었다.
    그 무리는 조용하다: 검증기가 문서를 보지 않으므로 감사로만 드러나고, 그
    사이 새 세션은 안내문을 먼저 읽고 시작한다.

    §9 1항의 패턴표를 `secrets.PATTERNS`와 대조하는 것과 같은 규율이다 —
    **같은 것을 두 곳에 적으면 갈라지므로, 갈라진 것을 검사가 말하게 한다.**
    `surface_lint`가 이미 규범↔등록부를 잇고 있으니 여기서 안내문↔규범·파서를
    이으면 셋이 한 삼각형으로 묶인다.

    안내문을 읽지 못하면 빈 목록을 돌려준다 — 인스턴스에는 `public-docs/`가 없을 수
    있고, 없는 것을 결함으로 세면 그 vault는 영영 FAIL이다(§6-2 검사와 같은
    '검사 불성립' 관례)."""
    import re as _re
    try:
        text = (vault.root / "public-docs/SETUP.md").read_text(encoding="utf-8")
    except OSError:
        return []
    errs, declared = [], declared_tools(vault)

    # ⓐ 도구 목록 — 정본은 Mechanism §6-2 7항이고 안내문은 그 사본이다.
    #    목록이 적힌 **문단만** 본다. 절 전체를 훑으면 본문에 backtick으로 적힌
    #    경로·인자 이름까지 '도구'로 잡혀 오탐이 된다.
    if declared:
        m = _re.search(r"정본은 Mechanism §6-2 7항이다[^\n]*\n(.*?)\n[ \t]*\n",
                       text, _re.S)
        blob = m.group(1) if m else ""
        named = set(_re.findall(r"`([a-z_]+)`", blob))
        if not named:
            errs.append("Could not find the paragraph listing the tools in the setup guide — cannot run the check")
        else:
            for missing in sorted(set(declared) - named):
                errs.append(
                    f"Tool missing from the setup guide's list: {missing} (Mechanism §6-2(7))")
            for stale in sorted(named - set(declared)):
                errs.append(f"The setup guide lists a tool that is missing from the specification: {stale}")
        # ⓑ 개수 표기 — "도구는 열둘이며" 같은 문장이 목록과 함께 늙는다.
        #    문단을 못 찾았으면 위에서 이미 말했다 — 같은 사실로 두 번 울지 않는다.
        at = m.start() if m else None
        head = text[max(0, at - 200):at + 200] if at is not None else ""
        n = len(declared)
        want = _NUM_KO.get(n)
        # 숫자꼴도 인정하되 **단위를 달고 있을 때만** 본다 — 맨 숫자를 찾으면
        # 곁의 조항 번호(§6-2 7항)가 우연히 걸린다.
        if (at is not None and want
                and not (want in head or f"{n}종" in head
                         or f"{n}개" in head)):
            errs.append("The tool count in the setup guide differs from the specification, which declares "
                        f"{n} tools")

    # ⓒ CLI 표 — 사용자가 칠 수 있는 명령이 실제 파서와 **양방향으로** 같아야
    #    한다. 빠진 것만 보면 반대쪽 표류를 놓친다: 파서에서 명령을 없앴는데
    #    안내문 행이 남으면 사용자는 안내문을 따라 존재하지 않는 명령을 친다 —
    #    이 검사가 막으려는 '없어진 제도를 안내문이 계속 가르치는' 유형이다.
    #
    #    **찾지 못한 것을 통과로 세지 않는다.** 표를 못 찾으면 조용히 넘어가던
    #    구판은, 안내문을 다시 쓰다 표 머리글이 바뀌는 순간 이 보장을 통째로
    #    잃었다(리뷰 지적) — 그 뒤로는 명령을 더하든 지우든 아무 말이 없다.
    #    위 도구 목록 갈래가 '문단을 찾지 못했다'를 오류로 내는 것과 같게 둔다.
    try:
        allc, leaves = cli_commands()
    except Exception as e:      # 격리: 파서가 서지 않으면 이 검사는 성립하지 않는다 — 까닭을 오류로 적는다
        errs.append(f"Could not get the CLI command list from the parser — cannot run the check: {e}")
        allc, leaves = set(), set()
    if leaves:
        tbl = _re.search(r"^\| 명령 \| 하는 일 \|$(.*?)\n[ \t]*\n", text,
                         _re.M | _re.S)
        if not tbl:
            errs.append("Could not find the CLI table in the setup guide — cannot run the check (the table "
                        "header must be `| 명령 | 하는 일 |`)")
        else:
            doc: set[str] = set()
            for row in tbl.group(1).splitlines():
                cells = row.split("|")
                if len(cells) < 3:
                    continue
                head = cells[1].strip()
                if not head or set(head) <= set("-: "):
                    continue                     # 구분선
                # **첫 칸만** 본다 — 설명 칸의 backtick(`_raw/` 등)까지 훑으면
                # 명령이 아닌 것이 명령으로 잡혀 거짓 경보가 난다.
                doc |= set(_re.findall(r"`([a-z][a-z-]*(?: [a-z]+)?)`", head))
            for missing in sorted(leaves - doc):
                errs.append(f"Command missing from the CLI table in the setup guide: {missing}")
            for stale in sorted(doc - allc):
                errs.append(f"Removed command still listed in the CLI table in the setup guide: {stale}")
    return errs


# 안내문은 도구 수를 한국어 고유수사로 적는다("도구는 열둘이며").
_NUM_KO = dict(enumerate(
    ["하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉", "열",
     "열하나", "열둘", "열셋", "열넷", "열다섯", "열여섯", "열일곱",
     "열여덟", "열아홉", "스물"], start=1))


# 표면이 거치는 쓰기 통로 — 금지 심벌 검사를 여기까지 건다. 코드를 옮겨
# 검사를 비켜가는 표류를 막기 위해서다(6차 판정). `osk/integration.py`·`osk/raw.py`는
# cite_round의 통로이므로 같은 이유로 여기 든다.
# `write`·`integration`에서 갈라져 나온 모듈도 같은 통로다 — 가를 때마다 이 목록이 따라가야 검사가
# 눈멀지 않는다.
SURFACE_MODULES = ("mcp_server.py", "mcp_proxy.py", "mcp_process.py",
                   "osk/write.py", "osk/nodefile.py", "osk/cluster_gate.py",
                   "osk/node_checks.py", "osk/node_moves.py", "osk/raw.py", "osk/integration.py",
                   "osk/conversation_state.py", "osk/conversation_capture.py", "osk/conversation_review.py",
                   "osk/developer.py", "osk/review_feedback.py",
                   "osk/conversation_cite.py", "osk/scope_memory.py", "osk/distillation.py",
                   "osk/distillation_store.py", "osk/routing.py")


def surface_violations(vault: Vault, engine_dir=None) -> list[str]:
    """MCP 표면 검사 (Mechanism §6-2). 정적 도달성 분석은 파이썬에서 취약하므로
    결정론적인 두 가지만 본다: ⅰ)선언 목록과 구현 도구의 동치 ⅱ)금지 심벌
    (보호영역·구체제 서명 권위 호출·권위 대장 append)의 부재. 금지선은 **권위 대장**이지
    대장 일반이 아니다 — 충돌 후보 기록은 헌법 12조 2항이 명하는 바다.

    검사 대상은 경로 사본이 아니라 **지금 도는 엔진**이다(시험은 engine_dir로
    사본을 준다)."""
    from pathlib import Path as _Path
    errs = []
    declared = declared_tools(vault)
    if declared is None:
        return ["Could not read the tool list in Mechanism §6-2 — no canonical source for the external interface"]
    base = _Path(engine_dir) if engine_dir else _Path(__file__).resolve().parent.parent
    src = base / "mcp_server.py"
    trees = {}
    for rel in SURFACE_MODULES:
        f = base / rel
        try:
            trees[rel] = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        except (OSError, SyntaxError) as e:
            return [f"Failed to read the interface module: {rel} — {e}"]
    tree = trees["mcp_server.py"]

    def _is_tool(fn):
        return any(
            (isinstance(d, ast.Call) and getattr(d.func, "attr", None) == "tool")
            or getattr(d, "attr", None) == "tool"
            for d in fn.decorator_list)

    impl = sorted(n.name for n in ast.walk(tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and _is_tool(n))
    for extra in sorted(set(impl) - set(declared)):
        errs.append(f"The external interface exposes an undeclared tool: {extra}")
    for missing in sorted(set(declared) - set(impl)):
        errs.append(f"Declared tool missing from the implementation: {missing}")

    for rel, t in trees.items():
        approvals = _approvals_ledger_names(t)
        for n in ast.walk(t):
            if not isinstance(n, ast.Call):
                continue
            name = getattr(n.func, "attr", None) or getattr(n.func, "id", None)
            if name in FORBIDDEN_CALLS:
                errs.append(f"The external interface calls a forbidden authority symbol: {rel}:{n.lineno} {name}")
            if name == "ledger_append" and n.args:
                tgt = _authority_ledger(n.args[0], approvals)
                if tgt:
                    errs.append(f"The external interface writes to an authority ledger: {rel}:{n.lineno} {tgt}")
    return errs


def conflict_candidates(idx: "graph.Index") -> list[str]:
    """기계 판정이 가능한 충돌 유형 (Mechanism §4 3항의 초기 목록 중):

    - `duplication`  — 같은 이름의 독립 노드(동명 stem).

    contradiction·competition 등 의미 판단이 필요한 유형은 여기서 다루지
    않는다 — 기계가 판정할 수 없는 것을 판정한 척하지 않는다.
    (lineage-fork는 계보 술어 `replaces` 폐지로 함께 사라졌다 — 개정은
    같은 `id`의 제자리 갱신이므로 분기 자체가 성립하지 않는다.)"""
    out = []
    for stem, paths in sorted(idx.dup_stems.items()):
        out.append(f"duplication: {stem} — {paths}")
    return out


def make_mini_vault(vault: Vault, dst) -> None:
    """fixture·회귀 시험용 최소 vault 골격."""
    from pathlib import Path
    dst = Path(dst)
    for d in [(vault.scope + '/' + 'W1'), (vault.scope + '/' + 'Workbench/_ledger/case'),
              (vault.scope + '/' + 'Workbench/transit'), vault.domain,
              (vault.person + '/' + 'Delegation'), (vault.person + '/' + 'Module'), "_sources"]:
        (dst / d).mkdir(parents=True, exist_ok=True)
    # W1 허브 노드 — 첫-노드 규칙(시행령 §3 6항) 아래에서 시험들이 W1에
    # 자유로 노드를 만들 수 있으려면 허브가 먼저 서 있어야 한다.
    idx_md = dst / (vault.scope + '/' + 'W1/W1.md')
    if not idx_md.exists():
        idx_md.write_text(
            '---\nid: "260801-zzzz-w1ix"\ncreated: "2026-08-01 00:00 (KST)"\n'
            'updated: "2026-08-01 00:00 (KST)"\nauthor: "agent"\n'
            'drafter: "sonnet-5"\nsummary: "W1 군집 허브 — 시험 골격"\n---\n'
            "\n# W1\n\n시험 군집의 허브 노드.\n", encoding="utf-8")


def fixture_approval_lifecycle(vault: Vault, tmp_root) -> list[str]:
    """보호영역 생애 fixture — **격리 subprocess**에서 실행한다: OSK_VAULT_ROOT가
    임시 mini-vault를 가리키는 별도 프로세스이므로 서버 프로세스의 전역 상태를
    일절 건드리지 않는다. protect→pending→approve(양측 CAS)→revert→unprotect의
    생애와 fail-closed 경계를 소진한다.

    stdin은 끊는다 — 이 수트가 `run_validators`로 불릴 때 부모는 **stdio
    파이프 위에 선 표면 프로세스**다.
    그 stdin을 물려주면 자식은 부모의 미결 read 뒤에 줄을 서서 인터프리터
    초기화조차 마치지 못하고(Windows 익명 파이프는 동기 객체다), 시한 120초를
    다 태운 뒤 `TimeoutExpired`가 올라온다. 실측된 실패다 — 표면으로 부른
    검증기가 매번 120초 만에 통째로 무효가 됐다."""
    import json as _json
    import os as _os
    import subprocess as _sp
    import sys as _sys
    from pathlib import Path
    mini = Path(tmp_root) / "mini-vault"
    make_mini_vault(vault, mini)
    script = Path(__file__).parent / "_fixture_approvals.py"
    env = dict(_os.environ, OSK_VAULT_ROOT=str(mini))
    r = _sp.run([_sys.executable, str(script)], capture_output=True,
                stdin=_sp.DEVNULL, text=True, env=env, timeout=120)
    if r.returncode != 0:
        return [f"Fixture process failed: {r.stderr.strip()[-400:]}"]
    try:
        return _json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError, RecursionError):      # 출력이 없거나 JSON으로 해석되지 않는다
        return [f"Failed to parse the fixture output: {r.stdout[-200:]!r}"]


def main(read_tools):
    vault = Vault.open()
    rep = run(vault, read_tools)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    raise SystemExit(0 if rep["verdict"] == "PASS" else 1)


if __name__ == "__main__":
    import sys
    from . import cli                # 이 파일이 진입점일 때만 — 도구의 목록은 표면이 내놓는다
    sys.stdout.reconfigure(encoding="utf-8")
    main(cli.published_tools)
