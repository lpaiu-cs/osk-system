"""osk.growth_reviews — 작업자의 판정을 받아 적는다 (Mechanism §9-4).

작업자의 최종 결과 묶음을 공급자 출력에서 읽고(`_final_packet`), 형식과 선택 여부를 확인한 뒤
(`_validate_packet`), 항목마다 제 기록부에 적는다(`_apply_reviews`). 항목 하나의 잘못은 그 항목만
받지 않는다."""
from __future__ import annotations
from collections import Counter
import json
from pathlib import Path
import re
from . import (contract, conversation_review, core, evictions, graph, growth_ledger, growth_plan, organization,
               person_synthesis, rechecks, review_feedback, review_runner)
from .errors import LedgerDamage
from .vault import Vault


def _review_locked(vault: Vault, rows: list[dict], idx, key: str, outcome: str,
                   target: str | None, reason: str, manifest: str) -> dict:
    """Append a Domain review while the caller holds `core.mutation_lock(vault)`."""
    if outcome not in {"preserved", "no_value", "deferred"}:
        raise ValueError("outcome must be preserved, no_value or deferred")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("an explicit reason is required")
    if not isinstance(manifest, str) or not manifest:
        raise ValueError("the exact growth manifest is required")
    if outcome != "preserved" and target is not None:
        raise ValueError("only preserved decisions have a target")
    matches = [(r, c) for r in rows if r.get("kind") == "plan"
               and r.get("rid") == manifest
               for c in r.get("candidates", []) if c.get("key") == key]
    if not matches:
        raise ValueError("candidate was not recorded by a growth run")
    selected, candidate = matches[-1]
    proof = None
    if outcome == "preserved":
        proof = growth_plan.preservation(vault, candidate, idx, target)
        target = proof["target"]["name"]
    # no_value·deferred는 비교 당시의 판단으로 받는다. 출처나 비교 맥락이 그 뒤 바뀌었으면
    # _completed가 완료로 세지 않아 새 비교로 다시 고른다 — 보고를 버릴 까닭이 없다.
    record = {"kind": "review", "key": key, "manifest": selected["rid"],
              "candidate": candidate, "outcome": outcome, "target": target,
              "reason": reason.strip(), "distillation": proof}
    if proof:
        cited = {s["ref"] for s in proof["sources"]}
        record["omitted_sources"] = [s["id"] for s in candidate["sources"] if s["id"] not in cited]
    return core.ledger_append(growth_ledger.ledger_path(vault), record)


def review(vault: Vault, key: str, outcome: str, target: str | None = None, reason: str = "",
           *, manifest: str, _locked: tuple | None = None) -> dict:
    """Append a decision for a recorded, still-current comparison manifest."""
    if _locked is not None:
        return _review_locked(vault, _locked[0], _locked[1], key, outcome, target, reason, manifest)
    with core.mutation_lock(vault):
        rows, idx = growth_ledger.ledger_records(vault), growth_plan.node_index(vault)
        return _review_locked(vault, rows, idx, key, outcome, target, reason, manifest)


def strict_json(text: str):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError("duplicate JSON key")
            value[key] = item
        return value

    def invalid(value):
        raise ValueError("non-finite JSON number")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


_TRAILING = {"system", "rate_limit_event"}     # provider events that carry no answer


class UnreadablePacket(ValueError):
    """작업자의 최종 메시지는 성공했지만 결과 묶음으로 읽히지 않았다. 같은 세션에 다시 물을 수 있는 거절은
    이것뿐이다(#420) — 작업자 턴의 실패나 읽힌 묶음의 오류(manifest 불일치 등)는 다시 묻지 않는다."""


def _final_text(events: list, final: dict) -> str:
    if final.get("type") == "turn.completed":
        starts = [i for i, event in enumerate(events) if event.get("type") == "turn.started"]
        turn = events[starts[-1]:] if starts else []
        items = [event.get("item", {}) for event in turn if event.get("type") == "item.completed"]
        # Codex는 모델 과부하나 네트워크 끊김의 일시 재연결도 `type: "error"`로 남긴 뒤 복구해
        # `turn.completed`로 끝난다(#661). 실패한 턴(`turn.failed`)과 완료 뒤의 오류(`final`이
        # `turn.completed`가 아님)만 거부하고, 복구된 중간 `error`는 최종 성공을 뒤집지 않는다.
        if (not items or not isinstance(items[-1], dict) or items[-1].get("type") != "agent_message"
                or any(event.get("type") == "turn.failed" for event in turn)):
            raise ValueError("Codex has no successful final agent message")
        return items[-1].get("text")
    if final.get("type") == "result" and final.get("subtype") == "success" and final.get("is_error") is False:
        return final.get("result")
    if final.get("event") == "result" and isinstance(final.get("result"), dict) and final["result"].get("status") == "SUCCESS":
        return final["result"].get("response")
    raise ValueError("provider output has no successful final result")


def _final_packet(output: Path, *, root_key: str = "osk_reviews") -> dict:
    """Read provider final messages, never JSON found inside tool output or prose."""
    if output.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("provider output exceeds the 8 MiB review bound")
    text = output.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("no structured final review packet")
    try:
        whole = strict_json(text)
    except ValueError:
        whole = None
    if isinstance(whole, dict) and set(whole) == {root_key}:
        return whole
    events = [strict_json(line) for line in text.split("\n") if line.strip()]
    if not events or not all(isinstance(event, dict) for event in events):
        raise ValueError("unknown provider final-output format")
    # Claude Code appends session metadata after its final result: task notifications and
    # summaries (`system`) and rate-limit notices. The answer is the last event that is not
    # such metadata; another assistant turn after a result still means no final result.
    final = next((event for event in reversed(events) if event.get("type") not in _TRAILING), {})
    final_text = _final_text(events, final)
    if not isinstance(final_text, str):
        raise ValueError("provider final message is not text")
    packet = _message_packet(final_text, root_key=root_key)
    if not isinstance(packet, dict) or set(packet) != {root_key}:
        raise UnreadablePacket(f"final message must contain only {root_key}")
    return packet


# 결과 묶음을 담은 펜스의 여는 행(정보 문자열은 없거나 `json`)과 닫는 행 — 판독용 행(`contract.md_lines`)에 맞춘다
_FENCE_OPEN = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*(?:json)?[ \t]*", re.IGNORECASE)
_FENCE_CLOSE = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*")


def hub_packet(output: Path, *, meta: bool) -> dict:
    key = "osk_meta" if meta else "osk_organization"
    return _final_packet(output, root_key=key)[key]


def _message_packet(text: str, *, root_key: str = "osk_reviews"):
    """최종 메시지의 결과 묶음 — 메시지 전체이거나, 메시지 끝까지 가는 끝 블록 하나가 통째로 결과
    묶음이어야 한다. 끝 블록은 행 머리에서 시작하는 JSON(#306 D1)이거나 메시지의 하나뿐인 코드 펜스(#420)다.
    둘 다 설명 줄 뒤에 와도 읽는다. 산문 가운데의 JSON, 코드 안의 JSON, 닫히지 않았거나 뒤에 글이 더 있는
    펜스, 코드가 그 펜스 하나가 아닌 메시지는 읽지 않는다. 코드인지는 노드 본문과 같은 판정이다
    (`contract.md_lines` — 펜스 표시의 홀짝을 세던 판정은 네 백틱 펜스 안의 세 백틱 행에 속았다).
    엄격 판독(`strict_json`)은 같다."""
    try:
        return strict_json(text)
    except ValueError as whole:
        rows = list(contract.md_lines(text))
        for offset, line, _content, code, _cont in rows:
            if not offset or code or not line.startswith("{"):
                continue
            try:
                packet = strict_json(text[offset:])
            except ValueError:
                continue
            if isinstance(packet, dict) and set(packet) == {root_key}:
                return packet
        packet = _fenced_packet(rows, root_key=root_key)
        if packet is None:
            raise UnreadablePacket(f"final message holds no readable {root_key} packet ({whole})") from None
        return packet


def _fenced_packet(rows: list, *, root_key: str = "osk_reviews") -> dict | None:
    """메시지를 닫는 코드 펜스 하나가 통째로 결과 묶음이면 그것, 아니면 None(#420). Claude 작업자가 결과
    묶음을 펜스로 싸면 묶음 전체가 거절돼 그날 대화 검토가 멈췄다(43번 중 3번). 메시지의 코드가 그 펜스
    하나여야 한다 — 둘 이상이면 어느 것이 결과인지 정하지 않는다. `rows`는 `contract.md_lines`의 행이다."""
    code = [i for i, row in enumerate(rows) if row[3]]
    if len(code) < 3 or code != list(range(code[0], code[-1] + 1)) or any(r[2].strip() for r in rows[code[-1] + 1:]):
        return None
    opened, closed = _FENCE_OPEN.fullmatch(rows[code[0]][2]), _FENCE_CLOSE.fullmatch(rows[code[-1]][2])
    if not (opened and closed and closed[1][0] == opened[1][0] and len(closed[1]) >= len(opened[1])):
        return None
    try:
        packet = strict_json("\n".join(row[1] for row in rows[code[0] + 1:code[-1]]))
    except ValueError:
        return None
    return packet if isinstance(packet, dict) and set(packet) == {root_key} else None


_QUEUES = ("domain", "scope", "organization", "eviction", "recheck_claim", "recheck", "person")


def _jobs(planned: dict, field: str) -> list[dict]:
    """희소·손상 계획에서도 안전하게 작업 목록을 읽는다 — 비-list·비-dict 항목은 건너뛴다."""
    items = planned.get(field)
    return [j for j in items if isinstance(j, dict)] if isinstance(items, list) else []


def _by_key(planned: dict, field: str) -> dict[str, dict]:
    return {j["key"]: j for j in _jobs(planned, field)
            if isinstance(j.get("key"), str) and j["key"].strip()}


def _scope_jobs(planned: dict) -> dict[str, dict]:
    return {k: j for k, j in _by_key(planned, "scope_jobs").items()
            if all(isinstance(j.get(f), str) and j[f].strip()
                   for f in ("harness", "conversation_id", "through"))}


def _org_jobs(planned: dict) -> dict[str, dict]:
    return {k: j for k, j in _by_key(planned, "organization_jobs").items()
            if isinstance(j.get("scope"), str) and j["scope"].strip()}


def _eviction_jobs(planned: dict) -> dict[str, dict]:
    out = {}
    for j in _jobs(planned, "eviction_jobs"):
        of = j.get("of")
        if not (isinstance(of, str) and of.strip()):
            continue
        key = j.get("key")
        canon = key if isinstance(key, str) and key.strip() else f"eviction:{of}"
        out[canon] = j
    return out


def _validate_packet(packet: dict, planned: dict) -> dict:
    """묶음 자체(형식·manifest)가 틀리면 전체를 거절한다. 항목 하나의 잘못은 그 항목만 받지
    않고 사유를 `errors`로 돌려준다 — 선의의 실수 하나로 같은 묶음의 다른 판정을 버리지
    않는다(헌법 1조 3항). 같은 항목이 겹치면 어느 판정인지 정할 수 없어 모두 받지 않는다.
    판정의 뜻이 분명한데 붙은 군더더기(보류의 targets 등)는 떼고 받으며 `notes`로 알린다."""
    reviews = packet.get("osk_reviews")
    if not isinstance(reviews, dict) or not {"manifest", "domain", "scope"} <= set(reviews) <= {"manifest", *_QUEUES}:
        raise ValueError("review packet needs exactly manifest, domain and scope")
    manifest = reviews["manifest"]
    if not isinstance(manifest, str) or not manifest.strip() or manifest != planned.get("manifest"):
        raise ValueError("review packet manifest does not match this run")
    if any(not isinstance(reviews.get(q, []), list) for q in _QUEUES):
        raise ValueError("each review queue must be a list")
    out = {"manifest": manifest, "errors": [], "notes": []}
    for queue in _QUEUES:
        entries = reviews.get(queue, [])
        ids = [_entry_id(e) for e in entries]
        out[queue] = []
        for entry, ident in zip(entries, ids):
            entry_notes: list[str] = []
            try:
                if ident is not None and ids.count(ident) > 1:
                    raise ValueError("the same item is reviewed more than once in this packet")
                out[queue].append(_ENTRY_CHECKS[queue](entry, planned, entry_notes, ident))
                out["notes"].extend(entry_notes)
            except ValueError as exc:
                out["errors"].append(f"{queue} review {ident or '?'}: {exc}")
    return out


def _entry_id(entry) -> str | None:
    if not isinstance(entry, dict):
        return None
    key = entry.get("key")
    return key if isinstance(key, str) and key.strip() else None


_DECISIONS = {"preserved", "no_value", "deferred"}


def _fields(queue: str, entry, required: set, optional: set) -> None:
    """항목의 필드 — 있어야 할 것이 다 있고, 모르는 것이 없고, 있어야 할 것은 빈 글이 아니다."""
    if not isinstance(entry, dict):
        raise ValueError(f"invalid {queue} review fields")
    keys = set(entry)
    missing = sorted(map(str, required - keys))
    unexpected = sorted(map(str, keys - (required | optional)))
    if missing or unexpected:
        parts = ([f"missing: {', '.join(missing)}"] if missing else []) + (
            [f"unexpected: {', '.join(unexpected)}"] if unexpected else [])
        raise ValueError(f"invalid {queue} review fields ({'; '.join(parts)})")
    if any(not isinstance(entry[k], str) or not entry[k].strip() for k in required):
        raise ValueError(f"{queue} review fields must be nonempty strings")


def _check_domain(entry, planned: dict, notes: list, ident) -> dict:
    allowed = _by_key(planned, "candidates")
    _fields("domain", entry, {"key", "outcome", "reason"}, {"target"})
    if ident not in allowed:
        raise ValueError("unselected domain review")
    if entry["outcome"] not in _DECISIONS:
        raise ValueError("invalid domain review outcome")
    entry = dict(entry)
    if "target" in entry and entry["outcome"] != "preserved":
        entry.pop("target")
        notes.append(f"domain review {ident}: only a preserved decision names a target; the target was dropped")
    elif "target" in entry and (not isinstance(entry["target"], str) or not entry["target"].strip()):
        raise ValueError("a preserved Domain review names its target title")
    return entry


def _check_scope(entry, planned: dict, notes: list, ident) -> dict:
    jobs = _scope_jobs(planned)
    _fields("scope", entry, {"key", "outcome", "reason"}, {"targets", "lang", "folder_tip", "feedback", "feedback_id"})
    if ident not in jobs:
        raise ValueError("unselected scope review")
    # Only the assigned job establishes the window. Ignore any ID supplied by the worker.
    entry = dict(entry)
    if entry["outcome"] == "summary":
        entry["outcome"] = "scope_brief"
    if entry["outcome"] not in _DECISIONS | {"scope_brief"}:
        raise ValueError("invalid scope review outcome")
    entry.pop("feedback_id", None)
    if not jobs[ident].get("feedback_id"):
        entry.pop("feedback", None)
    return _targets(entry, notes, "scope", ident)


def _check_person(entry, planned: dict, notes: list, ident) -> dict:
    _fields("person", entry, {"key", "outcome", "reason"}, {"targets"})
    if ident not in _by_key(planned, "person_jobs") or entry["outcome"] not in _DECISIONS:
        raise ValueError("unselected Person review or invalid outcome")
    return _targets(dict(entry), notes, "person", ident)


def _targets(entry: dict, notes: list, queue: str, ident) -> dict:
    if entry["outcome"] in {"preserved", "scope_brief"}:
        field = "key" if entry["outcome"] == "preserved" else "text"
        targets = entry.get("targets")
        if not isinstance(targets, list) or not targets or not all(
                isinstance(t, dict) and set(t) == {field}
                and isinstance(t[field], str) and t[field].strip() for t in targets):
            raise ValueError(f"{queue.title()} review needs exact target keys or saved scope_brief excerpts")
    elif "targets" in entry:
        entry.pop("targets")
        notes.append(f"{queue} review {ident}: no_value and deferred close no target; the targets were dropped")
    return entry


def _check_organization(entry, planned: dict, notes: list, ident) -> dict:
    jobs = _org_jobs(planned)
    _fields("organization", entry, {"key", "outcome", "reason"}, {"after", "intentional", "checked"})
    if ident not in jobs:
        raise ValueError("unselected organization review")
    if entry["outcome"] not in {"complete", "deferred"}:
        raise ValueError("invalid organization outcome")
    checked = entry.get("checked", [])
    if not isinstance(checked, list) or any(not isinstance(i, dict) or not isinstance(i.get("unit"), str)
                                            for i in checked):
        raise ValueError("organization checked units must be objects with a unit")
    units = {u["unit"] for u in jobs[ident].get("review_units", [])
             if isinstance(u, dict) and isinstance(u.get("unit"), str)}
    kept = [i for i in checked if i["unit"] in units]
    if len(kept) != len(checked):
        notes.append(f"organization review {ident}: {len(checked) - len(kept)} checked unit(s) outside "
                     "this manifest were dropped")
    return {**entry, "checked": kept} if "checked" in entry else dict(entry)


def _check_eviction(entry, planned: dict, notes: list, ident) -> dict:
    jobs = _eviction_jobs(planned)
    _fields("eviction", entry, {"key", "outcome", "reason"}, {"target"})
    if ident not in jobs:
        raise ValueError("unselected eviction review")
    if entry["outcome"] not in {"node", "merged", "discarded", "deferred"}:
        raise ValueError("invalid eviction outcome")
    entry = dict(entry)
    if entry["outcome"] in {"node", "merged"}:
        if not isinstance(entry.get("target"), str) or not entry["target"].strip():
            raise ValueError("preserved eviction requires a target title")
    elif "target" in entry:
        entry.pop("target")
        notes.append(f"eviction review {ident}: discarded and deferred name no target; the target was dropped")
    return entry


def _check_recheck(entry, planned: dict, notes: list, ident) -> dict:
    # 튜플과 견준다 — 집합과 견주면 `outcome`이 목록·객체일 때 `TypeError`가 계약(ValueError)보다 먼저 난다
    if not isinstance(entry, dict) or entry.get("outcome") not in ("escalated", "deferred"):
        raise ValueError("a recheck review only escalates or defers; a check closes through update_node")
    entry = dict(entry)
    if entry["outcome"] == "deferred" and "proposal" in entry:
        entry.pop("proposal")
        notes.append(f"recheck review {ident}: a deferral carries no proposal; the proposal was dropped")
    required = {"key", "outcome", "reason"} | ({"proposal"} if entry["outcome"] == "escalated" else set())
    _fields("recheck", entry, required, set())
    jobs = _by_key(planned, "recheck_jobs")
    if ident not in jobs:
        raise ValueError("unselected recheck review")
    if entry["outcome"] == "escalated" and not jobs[ident].get("loop"):
        raise ValueError("only a loop goes to the user; apply the correction with update_node, or defer")
    return entry


def _check_recheck_claim(entry, planned: dict, notes: list, ident) -> dict:
    if not isinstance(entry, dict) or entry.get("result") not in ("unchanged", "changed"):
        raise ValueError("a recheck_claim review result must be unchanged or changed")
    _fields("recheck_claim", entry, {"key", "result", "reason"}, set())
    if ident not in _by_key(planned, "recheck_claim_jobs"):
        raise ValueError("unselected recheck_claim review")
    return dict(entry)


_ENTRY_CHECKS = {"person": _check_person, "domain": _check_domain, "scope": _check_scope, "organization": _check_organization,
                 "eviction": _check_eviction, "recheck_claim": _check_recheck_claim, "recheck": _check_recheck}


def _check_entry(queue: str, entry, planned: dict, notes: list) -> dict:
    """한 항목의 계약. 맞으면 (군더더기를 뗀) 항목을 돌려주고, 아니면 ValueError."""
    return _ENTRY_CHECKS[queue](entry, planned, notes, _entry_id(entry))


def apply_final_reviews(vault: Vault, output: Path, planned: dict) -> dict:
    try:
        reviews = _validate_packet(_final_packet(output), planned)
    except UnreadablePacket as exc:
        return {"state": "rejected", "errors": [str(exc)], "unreadable": True}
    except (ValueError, OSError, TypeError, RecursionError) as exc:
        return {"state": "rejected", "errors": [str(exc)]}
    return _apply_reviews(vault, reviews, planned)


def _feedback_windows(vault: Vault, manifest: str) -> dict:
    """The final JSON line of the local prompt is the plan actually sent to this worker."""
    path = core.resolve_in_root(vault, Path(".osk/growth/runs") / manifest / "prompt.txt")
    if not path:
        return {}
    try:
        plan = json.loads(path.read_text(encoding="utf-8").rpartition("\n")[2])
        if not isinstance(plan, dict) or plan.get("manifest") != manifest:
            return {}
        return {key: review_feedback.window_id(key, job["pending_refs"])
                for key, job in _scope_jobs(plan).items() if job.get("feedback_enabled")}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}  # Optional feedback must not block a checkpoint.


def checkpoint(vault: Vault, packet: dict) -> dict:
    """Apply explicit partial decisions now; never harvest arbitrary worker output."""
    if not isinstance(packet, dict) or set(packet) != {"osk_reviews"}:
        raise ValueError("checkpoint needs one osk_reviews object")
    manifest = packet["osk_reviews"].get("manifest") if isinstance(packet["osk_reviews"], dict) else None
    with core.mutation_lock(vault):
        row = next((r for r in growth_ledger.ledger_records(vault) if r["kind"] == "plan" and r["rid"] == manifest), None)
    if row is None:
        raise ValueError("checkpoint requires a recorded growth manifest")
    planned = {**row, "manifest": manifest}
    if planned.get("scope_jobs"):
        windows = _feedback_windows(vault, manifest)
        planned["scope_jobs"] = [{**job, "feedback_id": windows.get(key)}
                                 for key, job in _scope_jobs(planned).items()]
    reviews = _validate_packet(packet, planned)
    if any(reviews[q] for q in _QUEUES if q != "scope"):
        review_runner.require_shared(vault)
    result = _apply_reviews(vault, reviews, planned)
    return {**result, "ok": not result["errors"]}


def _failed(result: dict, label: str, exc: Exception) -> None:
    """받지 못한 항목 하나를 적는다. 모두 `errors`에 들고, 저장소를 읽고 쓰다 난 오류(디스크·잠금·기록부
    손상)는 `faults`에도 든다 — 판정이 틀린 것은 그 항목만의 일이지만, 저장소 오류는 작업자 이상처럼 실행의
    실패다(`growth_ledger.run_failed`, #420)."""
    result["errors"].append(f"{label}: {exc}")
    if isinstance(exc, (OSError, LedgerDamage)):
        result["faults"].append(f"{label}: {exc}")


def _ledger_sig(vault: Vault):
    p = growth_ledger.ledger_path(vault)
    try:
        st = p.stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _apply_domain(vault: Vault, entries: list[dict], manifest: str, result: dict) -> None:
    """Domain 검토 항목을 적용한다 — 완료 판정과 기록을 같은 변경 잠금 안에서 수행하고,
    대장 파일이 바뀌지 않았을 때만 파싱 결과를 재사용한다(#319)."""
    cached_sig, cached_rows = object(), None
    for entry in entries:
        key = entry["key"]
        try:
            with core.mutation_lock(vault):
                sig = _ledger_sig(vault)
                if sig != cached_sig or cached_rows is None:
                    cached_rows = growth_ledger.ledger_records(vault)
                    cached_sig = sig
                idx = growth_plan.node_index(vault)
                if growth_plan.completed(vault, key, cached_rows, idx):
                    result["domain"][key] = "already_complete"
                else:
                    written = review(vault, **entry, manifest=manifest, _locked=(cached_rows, idx))
                    cached_rows.append(written)
                    cached_sig = _ledger_sig(vault)
                    result["domain"][key] = "recorded"
        except (ValueError, OSError) as exc:
            _failed(result, f"Domain {key}", exc)


def _apply_scope(vault: Vault, entries: list[dict], planned: dict, result: dict) -> None:
    selected = _scope_jobs(planned)
    route = "fork" if str(planned.get("work_context", "")).startswith("stop:") else "batch"
    for entry in entries:
        key = entry["key"]
        try:
            job = selected[key]
            done = conversation_review.review_status(vault, job["harness"], job["conversation_id"], job["through"])
            if done["status"] == "complete":
                result["scope"][key] = "already_complete"
            else:
                reviewed = conversation_review.acknowledge(
                    vault, job["harness"], job["conversation_id"], job["through"],
                    entry["outcome"], entry["reason"], targets=entry.get("targets"),
                    lang=entry.get("lang"), folder_tip=entry.get("folder_tip"),
                    feedback=entry.get("feedback"), feedback_id=job.get("feedback_id"), route=route)
                if reviewed.get("display_error"):
                    result["notes"].append(f"Display preferences unchanged: {reviewed['display_error']}")
                result["scope"][key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Scope {key}", exc)


def _apply_organization(vault: Vault, entries: list[dict], planned: dict, result: dict) -> None:
    selected = _org_jobs(planned)
    for entry in entries:
        key = entry["key"]
        try:
            job = selected[key]
            with core.mutation_lock(vault):
                done = organization.status(vault, job)
                # A worker without the CLI cannot read a fresh snapshot, so it is held to the
                # one its plan gave it. Unit keys cover bodies, not references: any change in the
                # scope since the plan — another session's edges or the worker's own writes —
                # keeps the job from completing what was not reviewed. Units it checked that
                # are still unchanged stay as deferred progress, and the units its own writes
                # changed go to another reviewer (organization.review).
                payload = {"after": job["snapshot"], **entry, "scope": job["scope"]}
            if done["status"] != "complete":
                row = organization.review(vault, **payload)
                if row.get("skipped"):
                    result["notes"].append(f"Organization {key}: {len(row['skipped'])} checked unit(s) "
                                           "changed after reading and were not recorded")
            result["organization"][key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Organization {key}", exc)


def _apply_eviction(vault: Vault, entries: list[dict], planned: dict, result: dict) -> None:
    selected = _eviction_jobs(planned)
    for entry in entries:
        key = entry["key"]
        try:
            job = selected[key]
            of = job["of"]
            fields = {k: v for k, v in entry.items() if k != "key"}
            with core.mutation_lock(vault):
                done = growth_plan.eviction_status(vault, job)
                if done.get("reason"):
                    raise ValueError(done["reason"])
                record = {"kind": "eviction_review", "manifest": planned["manifest"], "of": of, **fields}
                if entry["outcome"] != "deferred":
                    last = done.get("settlement")
                    if last and any(last.get(k) != entry.get(k) for k in ("outcome", "target")):
                        raise ValueError("eviction already has a different disposition")
                    if not last:
                        last = evictions.settle_locked(
                            vault, of, entry["outcome"], entry.get("target"), entry["reason"])
                    record["settlement"] = last["rid"]
                previous = done.get("review") or {}
                if isinstance(previous.get("manifest"), str) and (
                        core.rid_key(previous["manifest"]) > core.rid_key(planned["manifest"])):
                    result["notes"].append(f"Eviction {key}: a newer selection already reviewed it; "
                                           "this report is kept as history and does not change it")
                if any(previous.get(k) != v for k, v in record.items()):
                    core.ledger_append(growth_ledger.ledger_path(vault), record)
                result["eviction"][key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Eviction {key}", exc)


def _apply_recheck(vault: Vault, entries: list[dict], planned: dict, result: dict) -> None:
    selected = _by_key(planned, "recheck_jobs")
    for entry in entries:
        key = entry["key"]
        try:
            job = selected[key]
            with core.mutation_lock(vault):
                now = rechecks.open_pair(vault, growth_plan.node_index(vault), job["id"], job["target_key"])
                if now is None:
                    result["notes"].append(f"Recheck {key}: already closed; nothing to record")
                    result.setdefault("recheck", {})[key] = "already_closed"
                    continue
                states = job
                if entry["outcome"] == "escalated" and now["loop"]:
                    # 고쳐 보다 풀지 못했어도 해소하지 못한 루프다 — 작업자가 남긴 지금 상태로 올린다
                    states = now
                elif (now["node_state"], now["target_state"]) != (job["node_state"], job["target_state"]):
                    # 보고는 선택 때의 두 상태에 대한 것으로 남는다. 올림이면 지금 상태와 달라
                    # 표시가 붙지 않아 그 쌍이 다시 선택되고, 보류면 다음 작업이 바뀐 사실을 함께 받는다.
                    result["notes"].append(f"Recheck {key}: the node or target changed since "
                                           "selection; the report is kept for the selected states")
                if "escalated" not in now:
                    core.ledger_append(growth_ledger.ledger_path(vault), {
                        "kind": "recheck_review", "manifest": planned["manifest"], **entry,
                        "node": job["node"], "target": job["target"],
                        "node_state": states["node_state"], "target_state": states["target_state"],
                        "recheck_head": rechecks.head(vault)})
            result.setdefault("recheck", {})[key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Recheck {key}", exc)


def _apply_recheck_claim(vault: Vault, entries: list[dict], planned: dict, result: dict) -> None:
    selected = _by_key(planned, "recheck_claim_jobs")
    for entry in entries:
        key = entry["key"]
        try:
            job = selected[key]
            with core.mutation_lock(vault):
                rechecks.record_claim(vault, job["target_key"], job["from_states"],
                                      job["target_state"], entry["result"], entry["reason"])
            result.setdefault("recheck_claim", {})[key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Recheck claim {key}", exc)


def _apply_reviews(vault: Vault, reviews: dict, planned: dict) -> dict:
    result = {"state": "applied", "domain": {}, "scope": {}, "organization": {}, "eviction": {},
              "errors": list(reviews.get("errors", [])), "faults": [], "notes": list(reviews.get("notes", []))}
    _apply_domain(vault, reviews.get("domain", []), planned["manifest"], result)
    _apply_scope(vault, reviews.get("scope", []), planned, result)
    for entry in reviews.get("person", []):
        key = entry["key"]
        try:
            with core.mutation_lock(vault):
                person_synthesis.record(vault, planned["manifest"], _by_key(planned, "person_jobs")[key], entry)
            result.setdefault("person", {})[key] = "recorded"
        except (ValueError, KeyError, OSError) as exc:
            _failed(result, f"Person {key}", exc)
    _apply_organization(vault, reviews.get("organization", []), planned, result)
    _apply_eviction(vault, reviews.get("eviction", []), planned, result)
    _apply_recheck_claim(vault, reviews.get("recheck_claim", []), planned, result)
    _apply_recheck(vault, reviews.get("recheck", []), planned, result)
    if result["errors"]:
        result["state"] = "incomplete"
    return result


def needs_review(vault: Vault, planned: dict, rows: list[dict], idx: graph.Index) -> bool:
    """선택한 작업 가운데 아직 열린 것이 있으면 작업자의 최종 결과 묶음을 적용한다 —
    다섯 큐 모두다. 재검토만 남은 실행도 올림과 보류를 그 묶음으로 보고한다."""
    return (any(not growth_plan.completed(vault, c["key"], rows, idx) for c in _jobs(planned, "candidates"))
            or any(conversation_review.review_status_locked(vault,
                j["harness"], j["conversation_id"], j["through"])["status"] != "complete"
                for j in _jobs(planned, "scope_jobs"))
            or any(person_synthesis.status(rows, j["key"])["status"] != "complete"
                   for j in _jobs(planned, "person_jobs"))
            or any(organization.status(vault, j, idx)["status"] != "complete"
                   for j in _jobs(planned, "organization_jobs"))
            or any(growth_plan.eviction_status(vault, j, idx)["status"] != "complete"
                   for j in _jobs(planned, "eviction_jobs"))
            or any(growth_plan.recheck_claim_status(vault, j, idx, growth_rows=rows)["status"] != "complete"
                   for j in _jobs(planned, "recheck_claim_jobs"))
            or any(growth_plan.recheck_status(vault, j, idx)["status"] != "complete"
                   for j in _jobs(planned, "recheck_jobs")))


def _validate_scope_briefs(packet: dict, manifest: str, expected: dict[str, dict]) -> dict:
    body = packet.get("osk_scope_briefs")
    if not isinstance(body, dict) or set(body) != {"manifest", "scope"}:
        raise ValueError("osk_scope_briefs must contain exact keys: manifest, scope")
    if not isinstance(body.get("manifest"), str) or body["manifest"] != manifest:
        raise ValueError("follow-up scope_brief manifest does not match this run")
    entries = body.get("scope")
    if not isinstance(entries, list):
        raise ValueError("osk_scope_briefs.scope must be a list")
    # Count keys before validating contents, so a malformed duplicate cannot select a winner by order.
    counts = Counter(_entry_id(entry) for entry in entries)
    duplicates = {key: "duplicate follow-up scope_brief entry" for key in expected if counts[key] > 1}
    errors = [f"scope_brief {key}: {reason}" for key, reason in duplicates.items()]
    valid, notes = [], []
    for entry in entries:
        if _entry_id(entry) in duplicates:
            continue
        try:
            _fields("scope_brief", entry, {"key", "status", "reason"}, {"targets"})
            key = entry["key"]
            if key not in expected:
                raise ValueError("unselected follow-up scope_brief key")
            item = dict(entry)
            if item["status"] not in {"updated", "not_needed"}:
                raise ValueError("follow-up scope_brief status must be updated or not_needed")
            if item["status"] == "updated":
                targets = item.get("targets")
                if not isinstance(targets, list) or not targets or not all(
                        isinstance(t, dict) and set(t) == {"text"}
                        and isinstance(t.get("text"), str) and t["text"].strip() for t in targets):
                    raise ValueError("scope_brief updated requires exact saved excerpts [{text:...}]")
            elif "targets" in item:
                item.pop("targets")
                notes.append(f"scope_brief {key}: not_needed closes no target; targets dropped")
            valid.append(item)
        except ValueError as exc:
            errors.append(str(exc))
    return {"entries": valid, "errors": errors, "notes": notes, "duplicates": duplicates}


def mark_scope_briefs_unjudged(vault: Vault, preserved_jobs: list[dict], reason: str) -> dict:
    """2턴 후속 판단을 실행·완료하지 못한 `preserved` 작업들에 `unjudged`와 사유를 기록한다."""
    recorded: dict[str, str] = {}
    errors: list[str] = []
    for job in preserved_jobs:
        key = job["key"]
        try:
            conversation_review.record_scope_brief(
                vault, job["harness"], job["conversation_id"], job["through"], "unjudged", reason)
            recorded[key] = "unjudged"
        except (ValueError, KeyError, OSError) as exc:
            errors.append(f"scope_brief {key}: {exc}")
    return {"state": "unjudged", "scope": recorded, "errors": errors, "notes": []}


def apply_scope_briefs(vault: Vault, output: Path, planned: dict, preserved_jobs: list[dict]) -> dict:
    """2턴 후속 메시지 출력에서 `osk_scope_briefs`를 읽어 각 `preserved` 리뷰에 기록한다."""
    expected = {j["key"]: j for j in preserved_jobs}
    try:
        packet = _final_packet(output, root_key="osk_scope_briefs")
        checked = _validate_scope_briefs(packet, planned["manifest"], expected)
    except UnreadablePacket as exc:
        out = mark_scope_briefs_unjudged(vault, preserved_jobs, str(exc))
        return {**out, "state": "rejected", "unreadable": True, "errors": [str(exc), *out["errors"]]}
    except (ValueError, OSError) as exc:
        out = mark_scope_briefs_unjudged(vault, preserved_jobs, str(exc))
        return {**out, "state": "rejected", "errors": [str(exc), *out["errors"]]}
    recorded: dict[str, str] = {}
    errors = list(checked["errors"])
    notes = list(checked["notes"])
    for item in checked["entries"]:
        key = item["key"]
        job = expected[key]
        try:
            conversation_review.record_scope_brief(
                vault, job["harness"], job["conversation_id"], job["through"],
                item["status"], item["reason"], item.get("targets"))
            recorded[key] = item["status"]
        except (ValueError, KeyError, OSError) as exc:
            errors.append(f"scope_brief {key}: {exc}")
            try:
                conversation_review.record_scope_brief(
                    vault, job["harness"], job["conversation_id"], job["through"], "unjudged", str(exc))
                recorded[key] = "unjudged"
            except (ValueError, KeyError, OSError):
                pass
    for key, job in expected.items():
        if key not in recorded:
            msg = checked["duplicates"].get(key)
            if msg is None:
                msg = "omitted from follow-up osk_scope_briefs packet"
                errors.append(f"scope_brief {key}: {msg}")
            try:
                conversation_review.record_scope_brief(
                    vault, job["harness"], job["conversation_id"], job["through"], "unjudged", msg)
                recorded[key] = "unjudged"
            except (ValueError, KeyError, OSError):
                pass
    state = "incomplete" if errors else "applied"
    return {"state": state, "scope": recorded, "errors": errors, "notes": notes}
