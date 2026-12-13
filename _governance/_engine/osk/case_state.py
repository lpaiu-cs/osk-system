"""후보 대장의 인과 판정과 사건 기록·당사자 표지 대조. 판정 결과는 따로 저장하지 않는다."""
from __future__ import annotations

import re
from . import contract, core, graph

# The case ledger keeps the original verdict vocabulary across CLI languages.
VERDICT_ALIASES = {"dismissed": "기각", "revise": "수정", "both stand": "존치"}


def _disposition(row: dict) -> bool:
    return row.get("basis_version") == 1 and row.get("kind") in ("dismiss", "docket")


def by_basis(recs: list[dict]) -> dict[str, dict]:
    """같은 근거의 처분만 비교하되 다른 근거를 거쳐 이어진 인과 관계도 보존한다."""
    slots = {}
    for row in recs:
        basis = row.get("basis")
        if row.get("basis_version") != 1 or not isinstance(basis, str) or not basis:
            continue
        slot = slots.setdefault(basis, {"candidate": None, "decisions": []})
        if row.get("kind") == "candidate":
            if not slot["candidate"] or str(row.get("rid")) < str(slot["candidate"].get("rid")):
                slot["candidate"] = row
        elif _disposition(row):
            slot["decisions"].append(row)
    parents, numbers = None, {}
    for basis, slot in slots.items():
        rows = slot.pop("decisions")
        if len(rows) > 1:
            if parents is None:
                parents = core.effective_parents(recs)
            heads = core.causal_maxima(recs, basis, parents, field="basis", candidate=_disposition)
            rows = sorted(heads or rows, key=lambda r: str(r.get("rid")))
        slot["disposition"] = rows[0] if len(rows) == 1 else None
        slot["conflict"] = rows if len(rows) > 1 else []
        for row in rows:
            if row.get("kind") == "docket" and row.get("case_no"):
                numbers.setdefault(str(row["case_no"]), []).append(row)
    # 서로 다른 기기가 같은 일련을 낼 수 있다. 당사자가 같아도 근거가 다르면 같은 사건이 아니다.
    for no, rows in numbers.items():
        owners = {r["basis"] for r in rows}
        if len(owners) > 1:
            for basis in owners:
                slot = slots[basis]
                slot["collision"] = no
                if slot["disposition"]:
                    slot["conflict"] = sorted(rows, key=lambda r: str(r.get("rid")))
                    slot["disposition"] = None
    return slots


def conflict_message(slot: dict) -> str:
    decisions = ", ".join(f"{r['kind']} {r.get('rid')} {r.get('case_no', '')}".strip()
                          for r in slot["conflict"])
    cause = f"사건번호 충돌 {slot['collision']}" if slot.get("collision") else "처분 미확정"
    return f"후보 {(slot['candidate'] or {}).get('rid')}의 {cause} — {decisions}. 대장의 갈래를 확인한다"


def problems(idx: graph.Index, slots: dict, headers: dict) -> tuple[list[dict], list[dict]]:
    """재개 가능한 경우에만 명령을 준다. 닫힌 사건에서 사후 편집은 중단의 증거가 아니다."""
    conflicts, incomplete = [], []
    for slot in slots.values():
        cand = slot["candidate"] or {}
        rid = cand.get("rid")
        if slot["conflict"]:
            conflicts.append({"rid": rid, "reason": conflict_message(slot),
                              "dispositions": [{k: r[k] for k in ("rid", "kind", "case_no") if k in r}
                                               for r in slot["conflict"]]})
            continue
        disp = slot["disposition"] or {}
        if disp.get("kind") != "docket":
            continue
        no = str(disp.get("case_no"))
        head = headers.get(no)
        item = {"rid": rid, "case_no": no}
        problem = _incomplete(idx, no, cand, head)
        if problem:
            incomplete.append({**item, **problem})
    return conflicts, incomplete


def _incomplete(idx, no, cand, head):
    rid = str(cand.get("rid"))
    if not re.fullmatch(core.CASE_RE, no) or not re.fullmatch(core.RID_RE, rid):
        return {"reason": "입건 기록의 사건번호 또는 후보 확인 필요"}
    docket = f"osk case docket {rid}"
    if head is None:
        if (idx.vault.ledger / "case" / f"{no}.md").exists():
            return {"reason": "사건 기록 판독 불가"}
        return {"reason": "사건 기록 생성 미완료", "command": docket}
    parties = head.get("parties")
    if (head.get("case_no") != no or not isinstance(parties, list)
            or set(map(str, parties)) != set(map(str, cand.get("nodes") or []))):
        return {"reason": "사건 번호 또는 당사자가 입건 기록과 다름"}
    closed = head.get("status") == "adjudicated"
    if closed and head.get("verdict") not in VERDICT_ALIASES.values():
        return {"reason": "판결 확인 필요"}
    if not closed and head.get("status") != "docketed":
        return {"reason": "사건 상태 확인 필요"}
    missing = False
    for party in map(str, parties):
        if party in idx.dup_ids:
            return {"reason": "당사자 ID 중복"}
        hit = idx.by_id.get(party)
        if not hit:  # 입건 뒤 당사자가 지워지는 것은 정상적인 수정 판결의 일부일 수 있다.
            continue
        marked = any(contract.target_stem(t) == no for t in idx.node(hit[0]).edges("conflicts"))
        if marked == closed:
            missing = True
    if missing:
        if closed:
            return {"reason": "판결 표지 적용 미완료", "command": f"osk case adjudicate {no} {head['verdict']}"}
        return {"reason": "입건 표지 미완료", "command": docket}
    return None
