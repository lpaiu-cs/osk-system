"""사건부의 사용자 절차 — 충돌 후보의 각하·입건과 판결의 적용 (헌법 제12조, 시행령 §9, Mechanism §4).

후보의 상정은 표면(`write.record_candidate`)이 한다. 여기 있는 것은 그 뒤의 일이다. 처분은 사용자의
것이지만(헌법 제12조 3·4항) 실행을 사용자의 지시로 보아 확인을 묻지 않는다 — 에이전트도 CLI로
실행한다(Mechanism §4 6항).

- 각하는 후보 대장에 `dismiss`를 잇는다. 사건이 아니므로 사건번호도 표지도 없다.
- 입건은 후보 대장에 `docket`(사건번호)을 잇고, 사건 기록을 만들고, 당사자 노드에 `conflicts`
  표지를 단다. 처분의 정본은 대장이다 — 사건 기록과 표지는 그 적용이라, 중간에 멈춘 입건은
  같은 명령을 다시 부르면 마저 적용한다.
- 판결은 사건 기록의 머리를 닫고 판결문을 잇고, 당사자 노드의 표지를 출구대로 고친다: 기각·수정은
  사건 표지를 떼고, 존치는 사건 표지를 상대 당사자로 서로 치환한다(시행령 §9 4항).
"""
from __future__ import annotations

import json, re
from pathlib import Path

from .core import (CASE_RE, TargetChangedError, ledger_append, ledger_damage, ledger_read, mutation_lock, now_iso, now_kst,
                   atomic_create, atomic_write, sha256_bytes, sha256_file)
from . import case_state, contract, graph, nodefile, topology, write
from .contract import stored_edges
from .errors import WriteError
from .signatures import parse_case
from .vault import Vault

VERDICTS = tuple(case_state.VERDICT_ALIASES.values())
SCHEMA_VERSION = 2          # `pre_sign` 없는 새 형식 (Mechanism §4 4항)
HEADER_ORDER = ("case_no", "status", "parties", "docketed_at", "verdict", "verdict_at",
                "applied", "schema_version")


class CaseError(WriteError):
    """사건 절차의 거부 — 쓰지 않았거나, 쓴 데까지를 사유에 적는다."""


# ── 후보 대장 판독 ──────────────────────────────────────────────────────

def _records(vault: Vault) -> list[dict]:
    recs = ledger_read(vault.candidates)
    # 재개는 ledger_append의 구조 검사를 거치지 않는다.
    damage = ledger_damage(recs, vault.candidates)
    if damage:
        raise CaseError("Corrupt candidate ledger — no disposition recorded.", damage)
    return recs


def _disposed(basis: str, case_no: str | None = None):
    """잠금 안의 전제 — 같은 근거에 이미 처분이 있으면 잇지 않는다(다른 기기의 처분이 동기화로
    들어온 사이의 경합을 닫는다)."""
    def check(recs: list[dict]) -> str | None:
        if case_no and any(r.get("kind") == "docket" and r.get("case_no") == case_no for r in recs):
            return f"Case number {case_no} is already assigned. Docket the case again."
        slot = case_state.by_basis(recs).get(basis, {})
        if slot.get("conflict"):
            return case_state.conflict_message(slot)
        d = slot.get("disposition")
        return f"Candidate already has a disposition: {d.get('kind')} {d.get('rid')}" if d else None
    return check


def _find(recs: list[dict], ref: str) -> dict:
    """후보 기록의 `rid` 또는 그 유일한 앞부분으로 후보를 찾는다."""
    ref = (ref or "").strip()
    if len(ref) < 4:
        raise CaseError(f"rid too short to identify a candidate: {ref!r}. Use the rid from `osk case list`.")
    hits = {r["basis"] for r in recs if r.get("basis_version") == 1 and r.get("basis")
            and r.get("kind") == "candidate" and str(r.get("rid", "")).startswith(ref)}
    if not hits:
        raise CaseError(f"No conflict candidate found for {ref}. Check `osk case list`.")
    if len(hits) > 1:
        raise CaseError(f"rid prefix {ref} matches {len(hits)} candidates. Use a longer prefix.")
    slot = case_state.by_basis(recs)[hits.pop()]
    if slot["conflict"]:
        raise CaseError(case_state.conflict_message(slot))
    return slot


def _titles(idx, ids) -> list[str]:
    """당사자 id의 지금 제목. 사라졌거나 모호한 id는 그대로 둔다."""
    out = []
    for i in ids:
        hit = idx.by_id.get(str(i)) if str(i) not in idx.dup_ids else None
        out.append(hit[0].stem if hit else str(i))
    return out


def listing(vault: Vault) -> dict:
    """심의를 기다리는 후보와 열린 사건 — 사용자에게 심의를 청하는 목록(헌법 제12조 2항)."""
    idx = graph.Index(vault)
    slots = case_state.by_basis(ledger_read(vault.candidates))
    pending = []
    for s in slots.values():
        c = s["candidate"]
        if c is None or s["disposition"] is not None or s["conflict"]:
            continue
        pending.append({"rid": c.get("rid"), "type": c.get("type"), "at": c.get("at"),
                        "nodes": _titles(idx, c.get("nodes") or []), "reason": c.get("reason", "")})
    cases = graph.load_cases(vault)
    conflicts, incomplete = case_state.problems(idx, slots, cases)
    held = {r.get("case_no") for item in conflicts for r in item["dispositions"]}
    held.update(item["case_no"] for item in incomplete)
    opened = [{"case_no": no, "parties": _titles(idx, c.get("parties") or []),
               "docketed_at": c.get("docketed_at")}
              for no, c in sorted(cases.items()) if no not in held and c.get("status") == "docketed"]
    closed = sum(1 for no, c in cases.items() if no not in held and c.get("status") == "adjudicated")
    return {"candidates": pending, "open_cases": opened, "adjudicated": closed,
            "conflicts": conflicts, "incomplete": incomplete}


def pending_count(vault: Vault) -> int:
    """처분을 기다리는 후보의 수 — 훅과 overview가 싣는다. 대장을 읽지 못하면 0이 아니라 예외다."""
    return sum(1 for s in case_state.by_basis(ledger_read(vault.candidates)).values()
               if s["candidate"] is not None and s["disposition"] is None and not s["conflict"])


# ── 사건 기록 ───────────────────────────────────────────────────────────

def _case_path(vault: Vault, case_no: str) -> Path:
    return vault.ledger / "case" / f"{case_no}.md"


def _header_text(head: dict) -> str:
    """사건 머리 — 첫 빈 줄까지의 `키: 값` 줄(Mechanism §4 4항). 목록·null은 JSON 흐름 표기로 적어
    YAML로 그대로 되읽힌다. 정해진 순서 뒤에 옛 필드(`pre_sign` 등)를 그대로 잇는다."""
    keys = [k for k in HEADER_ORDER if k in head] + [k for k in head if k not in HEADER_ORDER]
    lines = []
    for k in keys:
        v = head[k]
        lines.append(f"{k}: {json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict, str, type(None))) else v}")
    return "\n".join(lines)


def _split_case(path: Path) -> tuple[dict, str, str]:
    """(머리, 본문, 원 해시). 머리를 읽지 못하면 고치지 않는다."""
    data = path.read_bytes()
    head = parse_case(path)
    if head is None:
        raise CaseError(f"Could not read the case header in {path.name}. No changes made.")
    # 머리와 같은 줄바꿈으로 가른다 — `parse_case`는 `read_text`로 CRLF를 접어 읽는다. 접지 않으면 CRLF로
    # 저장된 사건 기록에는 `\n\n`이 없어 본문이 비고, 판결이 근거와 심의 경과를 지운다
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    body = text.split("\n\n", 1)[1] if "\n\n" in text else ""
    return head, body, sha256_bytes(data)


def _next_case_no(vault: Vault, recs: list[dict]) -> str:
    """`CASE-<연도>-<일련>` — 그 해의 사건 기록과 대장의 입건 가운데 가장 큰 일련 다음."""
    year = now_kst()[:4]
    used = [f.stem for f in (vault.ledger / "case").glob(f"CASE-{year}-*.md")]
    used += [str(r.get("case_no")) for r in recs if r.get("kind") == "docket"]
    serials = [int(m.group(1)) for no in used if (m := re.match(rf"^CASE-{year}-(\d+)$", no))]
    return f"CASE-{year}-{max(serials, default=0) + 1}"


def _new_case_text(case_no: str, cand: dict, disp: dict, titles: list[str]) -> str:
    head = {"case_no": case_no, "status": "docketed", "parties": list(cand.get("nodes") or []),
            "docketed_at": disp.get("at"), "verdict": None, "verdict_at": None, "applied": None,
            "schema_version": SCHEMA_VERSION}
    reason = cand.get("reason") or "(None)"
    return (_header_text(head) + f"\n\n# {case_no}\n\n## Parties\n\n" + "".join(f"- [[{t}]]\n" for t in titles)
            + (f"\n## Evidence\n\n- Type: {cand.get('type')}\n"
               f"- Candidate: {cand.get('rid')} ({cand.get('at')})\n"
               f"- Reason: {reason}\n\n## Deliberation history\n\n"
               f"- {disp.get('at')} Docketed\n"))


# ── 당사자 표지 ─────────────────────────────────────────────────────────

def _party_paths(vault: Vault, idx, ids, gone: list | None = None) -> dict[str, Path]:
    """당사자 id → 지금의 파일. 사라지거나 모호한 당사자가 있으면 절차를 시작하지 않는다. `gone`을 주면
    사라진 당사자는 거기에 담고 넘어간다 — 판결만 그렇게 한다: 사건이 열린 동안 당사자가 지워졌다고 남은
    당사자의 표지와 사건을 닫을 길이 없어지면 안 된다. 모호한(같은 id가 둘인) 당사자는 고르지 않는다."""
    out, missing = {}, []
    for i in ids:
        i = str(i)
        hit = idx.by_id.get(i) if i not in idx.dup_ids else None
        if hit is not None:
            out[i] = hit[0]
        elif gone is not None and i not in idx.dup_ids:
            gone.append(i)
        else:
            missing.append(i)
    if missing:
        raise CaseError(f"Party nodes missing or ambiguous: {missing}. Nothing written.")
    return out


def _has_case(path: Path, case_no: str) -> bool:
    return any(contract.target_stem(t) == case_no
               for t in stored_edges(contract.parse(path).meta.get("conflicts")))


def _mark(vault: Vault, ids: dict[str, Path], case_no: str, *, attach: bool) -> list[str]:
    """사건 표지의 부착·원상 제거 — 표면과 같은 갱신 경로를 지나므로 같은 검사와 `updated` 보존
    (시행령 §1 4항)을 받는다. 이미 그 상태인 당사자는 건너뛴다(다시 불러도 같은 결과)."""
    done = []
    for i, path in ids.items():
        if _has_case(path, case_no) == attach:
            continue
        edge = {"conflicts": case_no}
        write.update_node_locked(vault, i, add_edges=edge if attach else None,
                                 remove_edges=None if attach else edge)
        done.append(i)
    return done


def _swap(vault: Vault, ids: dict[str, Path], case_no: str) -> list[str]:
    """존치 — 각 당사자의 사건 표지를 상대 당사자들로 치환한다(시행령 §9 4항).

    표면은 노드 사이의 `conflicts`를 달지 못한다(상호성과 존치 사건 결속은 한쪽씩 쓰는 동안
    성립하지 않는다). 그래서 모두 쓴 뒤에 위상을 한꺼번에 보고, 어긋나면 모두 원상으로 돌린다.
    표지의 치환은 실질 변경이라 `updated`를 고친다. 원상으로 돌릴 때도 여기서 쓴 바이트 그대로인
    노드만 돌린다 — 그 사이 바깥에서 고친 노드를 덮으면 그 편집을 잃는다. 그런 노드는 치환된 채로
    두고 알린다: 같은 판결을 다시 부르면 남은 당사자를 마저 치환한다."""
    idx = graph.Index(vault)
    titles = {i: p.stem for i, p in ids.items()}
    plan = []
    for i, path in ids.items():
        before = path.read_bytes()      # 읽은 바이트 하나로 판독하고 CAS한다 — 그 사이의 외부 저장을 덮지 않는다
        node = contract.parse_bytes(path, before)
        cur = stored_edges(node.meta.get("conflicts"))
        keep = [t for t in cur if contract.target_stem(t) != case_no]
        have = {contract.target_stem(t) for t in keep}
        add = [f"[[{titles[j]}]]" for j in ids if j != i and titles[j] not in have]
        if len(keep) == len(cur) and not add:
            continue
        meta = dict(node.meta)
        new = keep + add
        meta["conflicts"] = new[0] if len(new) == 1 else new
        meta["updated"] = now_kst()
        plan.append((i, path, before, nodefile.render(meta, node.body)))
    written = []
    try:
        for i, path, before, after in plan:
            atomic_write(path, after, expect_hash=sha256_bytes(before))
            written.append((path, before, sha256_bytes(after)))
        idx, cases = graph.Index(vault), graph.load_cases(vault)
        errs = []
        for path in ids.values():
            node = contract.parse(path)
            for t in node.edges("conflicts"):
                errs += topology.conflicts_errors(idx, path.stem, node, t, idx.resolve(t), cases)
        if errs:
            raise CaseError("The topology check failed after applying “both stand”. The party nodes were "
                            "restored.", errs)
    except Exception as exc:
        kept = []
        for path, before, mine in reversed(written):
            try:
                atomic_write(path, before, expect_hash=mine)
            except TargetChangedError:
                kept.append(path.stem)
        if kept:
            raise CaseError(
                "Could not finish applying “both stand”. Party nodes edited externally after substitution "
                "were left unchanged.",
                [f"{exc}", f"Substitutions kept for {', '.join(kept)}. Rolling them back would erase later "
                           "edits. Reapply the same verdict to finish the remaining parties."]) from exc
        raise
    return [i for i, *_ in plan]


# ── 처분 절차 ───────────────────────────────────────────────────────────

def dismiss(vault: Vault, ref: str, reason: str = "") -> dict:
    """각하 (헌법 제12조 3항) — 심의 없이 후보를 닫는다. 같은 근거의 재상정을 막는 데 쓰인다."""
    with mutation_lock(vault):
        recs = _records(vault)
        slot = _find(recs, ref)
        cand, disp = slot["candidate"], slot["disposition"]
        if disp is not None:
            raise CaseError(f"Candidate already has a disposition: {disp.get('kind')} {disp.get('rid')}"
                            + (f" ({disp.get('case_no')})" if disp.get("case_no") else ""))
        rec = ledger_append(vault.candidates, {
            "kind": "dismiss", "basis": cand["basis"], "basis_version": 1, "type": cand.get("type"),
            "nodes": list(cand.get("nodes") or []), "reason": reason}, expect=_disposed(cand["basis"]))
        return {"ok": True, "dismissed": cand.get("rid"), "rid": rec["rid"],
                "note": "Candidate dismissed before docketing. No case was opened, and the same basis key "
                        "will not trigger another submission."}


def docket(vault: Vault, ref: str) -> dict:
    """입건 (헌법 제12조 4·5항) — 사건번호를 주고 사건 기록을 만들고 당사자에 표지를 단다."""
    with nodefile.mutation(vault):
        recs = _records(vault)
        slot = _find(recs, ref)
        cand, disp = slot["candidate"], slot["disposition"]
        if disp is not None and disp.get("kind") == "dismiss":
            raise CaseError(f"Cannot docket a dismissed candidate: {disp.get('rid')}")
        idx = graph.Index(vault)
        parties = _party_paths(vault, idx, cand.get("nodes") or [])
        resumed = disp is not None
        if not resumed:
            number = _next_case_no(vault, recs)
            disp = ledger_append(vault.candidates, {
                "kind": "docket", "basis": cand["basis"], "basis_version": 1, "type": cand.get("type"),
                "nodes": list(cand.get("nodes") or []), "case_no": number},
                expect=_disposed(cand["basis"], number))
        case_no = str(disp.get("case_no"))
        if not re.match(CASE_RE, case_no):
            raise CaseError(f"Invalid case number in docket entry: {case_no}")
        path = _case_path(vault, case_no)
        if path.exists():
            head = parse_case(path) or {}
            if (head.get("case_no") != case_no or head.get("status") != "docketed"
                    or set(head.get("parties") or []) != set(parties)):
                raise CaseError(f"Cannot resume docketing. Check the status and parties for {case_no}.")
        else:
            text = _new_case_text(case_no, cand, disp, [p.stem for p in parties.values()])
            atomic_create(path, text.encode("utf-8"))
        marked = _mark(vault, parties, case_no, attach=True)
        return {"ok": True, "case_no": case_no, "path": str(path.relative_to(vault.root).as_posix()),
                "parties": [p.stem for p in parties.values()], "marked": len(marked),
                **({"resumed": True} if resumed else {}),
                "note": "Case docketed. After deliberation, run `osk case adjudicate` to record the verdict."}


def _verdict_errors(verdict: str, text: str, resumed: bool) -> None:
    if verdict not in VERDICTS:
        raise CaseError(f"Unknown verdict: {verdict}. Choose dismissed, revise or \"both stand\".")
    if not resumed and verdict == "수정" and not text.strip():
        raise CaseError("For a revise verdict, describe what changed with --text. The verdict will serve as "
                        "precedent.")


def _open_case(vault: Vault, case_no: str, verdict: str) -> tuple[Path, dict, str, str]:
    """판결할 사건 — (자리, 머리, 본문, 원 해시). 다른 출구로 이미 판결된 사건은 거부한다."""
    path = _case_path(vault, case_no)
    if not re.match(CASE_RE, case_no) or not path.is_file():
        raise CaseError(f"Case not found: {case_no}")
    head, body, orig = _split_case(path)
    status, prior = str(head.get("status")), head.get("verdict")
    if status not in ("docketed", "adjudicated"):
        raise CaseError(f"Unknown case status: {status}")
    if status == "adjudicated" and str(prior) != verdict:
        label = case_state.VERDICT_LABELS.get(str(prior), prior)
        raise CaseError(f"This case already has a verdict of {label}. The verdict cannot be changed.")
    return path, head, body, orig


def _close(path: Path, head: dict, body: str, orig: str, verdict: str, text: str, names: str) -> None:
    """사건 머리를 닫고 심의 경과와 판결문을 본문 끝에 잇는다(시행령 §9 3항)."""
    at = now_iso()
    head.update(status="adjudicated", verdict=verdict, verdict_at=at,
                applied=(f"Replaced conflicts with reciprocal links: {names}" if verdict == "존치" else f"Removed conflicts: {names}"))
    label = case_state.VERDICT_LABELS[verdict]
    tail = body.rstrip("\n") + f"\n- {at} Verdict: {label}\n\n## Verdict\n\n{label}"
    tail += f" — {text.strip()}\n" if text.strip() else "\n"
    atomic_write(path, (_header_text(head) + "\n\n" + tail).encode("utf-8"), expect_hash=orig)


def adjudicate(vault: Vault, case_no: str, verdict: str, text: str = "") -> dict:
    """판결 (헌법 제12조 6항, 시행령 §9 3·4항) — 머리를 닫고 판결문을 잇고 출구를 적용한다.

    수정 판결의 변경은 판결 전에 노드에 반영한다(평소의 쓰기로) — 여기서는 무엇을 고쳤는지
    판결문에 적고 표지를 뗀다. 같은 판결을 다시 부르면 적용만 마저 한다. 입건 뒤에 지워진 당사자는
    건너뛰고 남은 당사자에게 적용한다 — 중복 사건은 한쪽을 지우는 것이 흔한 수정이다."""
    with nodefile.mutation(vault):
        verdict = case_state.VERDICT_ALIASES.get(verdict, verdict)
        path, head, body, orig = _open_case(vault, case_no, verdict)
        for slot in case_state.by_basis(_records(vault)).values():
            if any(r.get("case_no") == case_no for r in slot["conflict"]):
                raise CaseError(case_state.conflict_message(slot))
        resumed = head["status"] == "adjudicated"
        _verdict_errors(verdict, text, resumed)
        gone: list[str] = []
        parties = _party_paths(vault, graph.Index(vault), head.get("parties") or [], gone)
        if verdict == "존치" and len(parties) < 2:
            raise CaseError("The “both stand” verdict requires at least two parties"
                            + (f" — missing parties: {gone}. Close with dismissed or revise." if gone else ""))
        if not resumed:
            names = ", ".join(p.stem for p in parties.values()) or "(No remaining parties)"
            _close(path, head, body, orig, verdict, text,
                   names + (f" · Missing parties: {', '.join(gone)}" if gone else ""))
        changed = (_swap(vault, parties, case_no) if verdict == "존치"
                   else _mark(vault, parties, case_no, attach=False))
        return {"ok": True, "case_no": case_no, "verdict": verdict,
                "parties": [p.stem for p in parties.values()], "changed": len(changed),
                **({"gone": gone} if gone else {}), **({"resumed": True} if resumed else {}),
                "note": "Verdict applied. The case file is retained as precedent."}
