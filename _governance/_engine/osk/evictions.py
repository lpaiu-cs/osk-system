"""osk.evictions — 퇴출 기록부 (Mechanism §9-2 12항)와 정돈 실행 (§9-3).

scope 기억의 상한 초과 거부 **직후의 첫 성공한 쓰기**가 저장본에서 덜어 낸
구간을 `evict`로 남기고, 그 처분을 `settle`로 남긴다. 엔진은 무엇도 자르거나
요약하지 않는다 — **호출자가 스스로 뺀 것을 적을 뿐**이고 저장본은 호출자가
보낸 그대로다. 거부와 무관한 평소의 정리는 기록하지 않는다 — 그것은 자리값
못하는 엔트리를 지우는 정상이고, 상한에 밀려 **무엇이든** 잘라 내는 것과
다르다.

왜 기록하는가: 거부문은 (1) 정리 → (2) 증류의 순서를 주는데 정리는 언제나
성공하므로 (2)에 닿는 일이 없었다(14일 실측: 정리 93% · 증류 7%). 처방은
"자를 수 없게"가 아니라 **"잘린 것이 사라지지 않게"**다 — 근거와 기준선은 사료
`2026-09-02-eviction-ledger`에 있다.

처분은 세션의 시작에서 한다(§9-3 1항). 별도 스케줄러가 아니라 SessionStart
훅이 오래된 것부터 K개를 싣고 첫 도구 호출에 처분을 함께 실으라고 지시한다.
벽이 아니다 — 본 작업이 먼저면 넘어가도 되고 항목은 대장에 남는다. 건너뛴
것은 `osk status`가 보이고, N일을 넘으면 훅이 "밀렸다"를 앞세우며, 그래도
밀리면 `osk tidy prompt`가 전용 세션의 프롬프트를 낸다(3항).

두 기록 모두 §3 1항의 공통 규율(rid·parents·union merge)을 따르고 어느 행도
지우지 않는다 — 처분 뒤에도 "무엇이 잘려 어디로 갔는가"가 남는다.
"""
from __future__ import annotations
import re
import time
from datetime import datetime

from .core import (RID_RE, ID_RE, ledger_read, ledger_damage, ledger_append, ledger_anchor_index,
                   mutation_lock, rid_parts, rid_key)
from . import graph
from .errors import LedgerDamage
from .vault import Vault

KINDS = ("evict", "settle")
OUTCOMES = ("node", "merged", "discarded")
K = 3            # §9-3 1항 — 세션 시작에 싣는 미처분 항목 수 (조문 개정으로 조정)
N_DAYS = 14      # §9-3 3항 — 이 나이를 넘으면 "정돈이 밀렸다"를 앞세운다
_DAY_MS = 86_400_000


# ── 덜어 낸 구간 ────────────────────────────────────────────────────────

def _lines(s: str) -> list[str]:
    return [ln.rstrip() for ln in s.split("\n") if ln.strip()]


def removed_lines(old: str, new: str) -> str:
    """`old`의 줄 중 `new`에 남지 않은 줄 — 순서를 지키고 같은 줄은 한 번.

    **두 쓰기 방식 모두 저장본의 전후로 잰다** — 전체 치환이든 앵커 일괄이든
    "저장본에서 덜어 낸 구간"(§9-2 12항)은 치환 전 정본과 치환 뒤 정본의
    차이이고, 원시 `edits`의 `old_text`가 아니다. 앵커 일괄은 앞 연산이 만든
    문자열을 뒤 연산의 앵커로 쓸 수 있어, `old_text`를 모으면 **저장된 적 없는
    중간 문자열**이 퇴출된 것처럼 적히고 그 문자열은 비밀값 필터를 지나지
    않았다(리뷰 P1). 저장본은 필터를 지난 것만 담는다.

    줄이 단위다. scope 기억은 줄 단위 엔트리이고, 고쳐 쓴 줄은 옛 줄 그대로
    남으므로 처분에서 폐기로 판정된다 — 잘린 것을 놓치는 쪽보다 그 편이 싸다."""
    keep = set(_lines(new))
    out: list[str] = []
    for ln in _lines(old):
        if ln not in keep and ln not in out:
            out.append(ln)
    return "\n".join(out)


# ── 대장 ─────────────────────────────────────────────────────────────────

def record_evict(vault: Vault, scope: str, session: str, text: str) -> dict:
    """거부 직후의 첫 성공한 쓰기가 덜어 낸 구간. 잠금 순서는 호출부가 쥔
    mutation → 대장이다(`ledger_append`가 대장 잠금을 잡는다)."""
    return ledger_append(vault.evictions, {"kind": "evict", "scope": scope,
                                     "session": session, "text": text})


def records(vault: Vault) -> list[dict]:
    """전 기록. 구조 손상이면 판정을 세우지 않는다(§3 2항 — fail-closed)."""
    recs = ledger_read(vault.evictions)
    dmg = ledger_damage(recs, vault.evictions)
    if dmg:
        raise LedgerDamage("Eviction ledger corrupted — manual recovery required (Mechanism §3(8)): "
                         + "; ".join(dmg[:3]))
    return recs


def row_ms(r: dict) -> int | None:
    """기록의 시각 — rid(UUIDv7)의 앞 48비트가 정본이고 `at`은 예비다.
    계기(`osk_turn_ledger.py`)와 같은 판정이라 둘이 같은 나이를 낸다."""
    rid = str(r.get("rid", ""))
    if re.match(RID_RE, rid):
        return rid_parts(rid)[0]
    at = r.get("at")
    if at:
        try:
            return int(datetime.fromisoformat(str(at)).timestamp() * 1000)
        except ValueError:
            return None
    return None


def unsettled(vault: Vault, scope: str | None = None,
              recs: list[dict] | None = None) -> list[dict]:
    """미처분 `evict` — 오래된 것부터. 처분은 그 rid를 `of`로 가리키는 `settle`이
    하나라도 있는 것이다(둘이면 다기기 동시 처분이고 손상이 아니다 — §9-3 4항)."""
    recs = records(vault) if recs is None else recs
    done = {r.get("of") for r in recs if r.get("kind") == "settle"}
    rows = [r for r in recs
            if r.get("kind") == "evict" and r.get("rid") not in done
            and (scope is None or r.get("scope") == scope)]
    rows.sort(key=lambda r: rid_key(r["rid"]))
    return rows


def age_days(r: dict, now_ms: int | None = None) -> int:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    ms = row_ms(r)
    return 0 if ms is None else max(0, (now_ms - ms) // _DAY_MS)


def status(vault: Vault, now_ms: int | None = None) -> dict[str, dict]:
    """scope별 미처분 수·가장 오래된 나이·밀림 여부 (§9-3 3항). 미처분이 있는
    scope만 싣는다."""
    out: dict[str, dict] = {}
    for r in unsettled(vault):
        s = out.setdefault(r["scope"], {"unsettled": 0, "oldest_days": 0})
        s["unsettled"] += 1
        s["oldest_days"] = max(s["oldest_days"], age_days(r, now_ms))
    for s in out.values():
        s["overdue"] = s["oldest_days"] > N_DAYS
    return out


def require_evict(vault: Vault, of: str) -> None:
    """보존 요청의 원본을 쓰기 전에 확인한다. 호출부는 변경 잠금을 쥔다."""
    if not isinstance(of, str) or not re.fullmatch(RID_RE, of):
        raise ValueError("For settle, provide the rid of the evict entry whose content you preserved")
    why = _missing_evict(records(vault), of)
    if why:
        raise ValueError(why)


def _missing_evict(recs: list[dict], of: str) -> str | None:
    if not any(r.get("kind") == "evict" and r.get("rid") == of for r in recs):
        return f"`{of}` is not an evict record in the eviction ledger — run `osk tidy list` to check"
    return None


def require_target(target: str, idx) -> None:
    """대장의 target은 제목이다 — id로 갱신할 때도 그 제목은 비모호해야 한다."""
    if not idx.complete:
        raise ValueError("Could not inspect the entire vault — no disposition was recorded: "
                         + "; ".join(idx.scan_errors[:3])
                         + ". Check permissions and locks, then resubmit")
    r = idx.resolve(target)
    if r[0] == "ambiguous":
        raise ValueError(f"Multiple nodes share the title `{target}`, so the target is ambiguous — no "
                         "disposition was recorded")
    if r[0] != "node":
        raise ValueError(f"Node `{target}` does not exist (a damaged file is not a node) — record the "
                         "disposition only after the node exists. Use the exact filename as the title, "
                         "without a path")


def _record_settle(vault: Vault, of: str, outcome: str, target: str | None, reason: str | None = None) -> dict:
    """변경 잠금·대상 검증을 끝낸 호출부 전용. 대장 잠금 안에서 원본을 재확인."""
    rec = {"kind": "settle", "of": of, "outcome": outcome}
    if target:
        rec["target"] = target
    if reason:
        rec["reason"] = reason
    return ledger_append(vault.evictions, rec, expect=lambda recs: _missing_evict(recs, of))


def after_node_write(vault: Vault, result: dict, of: str | None, outcome: str, target: str) -> dict:
    """노드 저장 뒤의 영수증. 기록 실패 때문에 보존한 지식을 되돌리지 않는다.

    fsync/응답 실패는 이미 기록된 뒤에도 생긴다. 미기록이라고 단정하거나
    노드를 되돌리면 실제 settle만 남을 수 있으므로 확인 불가로 보고한다.
    내용 보존의 판독은 호출자의 일이며, 기록 성공을 자율 성장으로 판정하지 않는다.
    """
    if of is not None:
        receipt = {"of": of, "outcome": outcome, "target": target}
        try:
            row = _record_settle(vault, of, outcome, target)
            receipt.update(state="recorded", rid=row["rid"])
        except Exception as e:      # 격리: 노드는 저장됐다 — 처분 기록의 실패를 저장의 실패로 만들지 않는다
            receipt.update(state="unconfirmed", error=str(e), note=(
                "The node was saved, but the disposition could not be verified. Do not write the node "
                "again. Check the CLI output from tidy list or status, then use tidy settle to record the "
                "disposition if needed."))
        result["settlement"] = receipt
    return result


def settle(vault: Vault, of: str, outcome: str, target: str | None = None, reason: str | None = None) -> dict:
    with mutation_lock(vault):
        return settle_locked(vault, of, outcome, target, reason)


def settle_locked(vault: Vault, of: str, outcome: str, target: str | None = None, reason: str | None = None) -> dict:
    """처분 기록. `outcome`은 node·merged·discarded, `target`은 노드 제목이며
    폐기에는 없다. 노드가 서 있지 않으면 적지 않는다 — 처분은 한 일의 기록이지
    하겠다는 약속이 아니다. `of`는 잠금 안에서 다시 확인한다."""
    return _record_settle(vault, of, outcome, _check_settle(vault, outcome, target, reason), reason)


def settle_many(vault: Vault, of: str, outcome: str, targets: list | None = None,
                reason: str | None = None) -> list[dict]:
    """대상이 여럿인 처분 — 대상마다 `settle`을 하나씩 적는다. 같은 항목의 `settle`
    여럿은 §9-3 4항의 union이 이미 허용하므로 기록 형식은 그대로다. 대상을 전부
    확인한 뒤에야 적는다 — 일부만 적히는 처분을 만들지 않는다."""
    with mutation_lock(vault):
        idx = graph.Index(vault)
        checked = [_check_settle(vault, outcome, t, reason, idx) for t in (targets or [None])]
        if len(set(checked)) != len(checked):
            raise ValueError("Do not specify the same target twice")
        return [_record_settle(vault, of, outcome, t, reason) for t in checked]


def _check_settle(vault: Vault, outcome: str, target: str | None, reason: str | None, idx=None) -> str | None:
    """처분의 형식과 대상 노드를 확인하고 정규화한 target을 돌려준다."""
    if outcome not in OUTCOMES:
        raise ValueError(f"Expected one of {'·'.join(OUTCOMES)}, but got `{outcome}`.")
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError("settlement reason must be nonempty text")
    target = (target or "").strip() or None
    if outcome == "discarded" and target:
        raise ValueError("Omit target for discarded — a discarded item has no destination")
    if outcome != "discarded" and not target:
        raise ValueError(f"{outcome} requires a target (node title) — the disposition records where the item went")
    if target and ("/" in target or "\\" in target or re.match(ID_RE, target)):
        # 계약은 **제목**이다(리뷰 2차 P2). `resolve()`는 경로형·id형도 풀지만
        # 경로형은 파일을 파싱하지 않고 존재만 보며 동명 판정도 우회한다 —
        # 파손 파일 하나를 경로로 지목하면 증류된 적 없는 조각이 큐에서 빠진다.
        raise ValueError(f"target must be a node **title** (the exact filename) — not a path or id: `{target}`")

    # 노드 확인은 **변경 잠금 안**에서, 그리고 후보 파일이 아니라 **판독되는
    # 비모호 노드**로 한다(리뷰 P2). 파손 파일 하나가 그 이름의 임자가 되면
    # 증류된 적 없는 조각이 정돈 큐에서 영구히 빠진다. 잠금 순서는 다른
    # 모듈과 같다 — 변경 잠금 → 대장 잠금.
    if target:
        require_target(target, idx or graph.Index(vault))
    return target


def schema_errors(recs: list[dict]) -> list[str]:
    """검증기용 — 기록 동일성·kind별 필수 필드는 전 구간, parents 계약은 앵커
    이후(승인 기록부와 같은 규율). `settle`의 `of`는 어느 행이든 evict여야
    하고, `target`은 폐기에는 없고 그 밖에는 있어야 한다."""
    errs: list[str] = []
    anchor = ledger_anchor_index(recs)
    known: set[str] = set()
    evicts = {r.get("rid") for r in recs if r.get("kind") == "evict"}
    for i, r in enumerate(recs):
        where = f"Line {i+1}"
        rid = r.get("rid")
        if not re.match(RID_RE, str(rid)):
            errs.append(f"{where}: invalid rid format: {rid}")
        kind = r.get("kind")
        if kind not in KINDS:
            errs.append(f"{where}: undefined kind {kind}")
        need = (("scope", "session", "text", "at") if kind == "evict"
                else ("of", "outcome", "at"))
        for k in need:
            if k not in r:
                errs.append(f"{where}: missing required field {k}")
        if kind == "settle":
            if r.get("outcome") not in OUTCOMES:
                errs.append(f"{where}: undefined outcome {r.get('outcome')}")
            elif (r["outcome"] == "discarded") == bool(r.get("target")):
                errs.append(f"{where}: target must be omitted for discarded and present for all other outcomes")
            if r.get("of") not in evicts:
                errs.append(f"{where}: unknown evict entry {r.get('of')}")
        if anchor is not None and i >= anchor:
            if not isinstance(r.get("parents"), list) or (not r["parents"] and i != 0):
                errs.append(f"{where}: missing parents")
            else:
                for pp in r["parents"]:
                    if not isinstance(pp, str):
                        errs.append(f"{where}: expected a string in parents, got {pp!r}")
                    elif pp not in known:
                        errs.append(f"{where}: unknown parent {pp}")
        if isinstance(rid, str):
            known.add(rid)
    return errs


# ── 정돈 문안 — 훅과 전용 세션이 같은 말을 쓴다 ──────────────────────────

def transit_titles(vault: Vault) -> list[str]:
    """Workbench의 경유 노드 제목 — 정돈의 다른 대상(Workbench 계약 §3)."""
    idx = graph.Index(vault)
    return sorted(stem for stem, (_p, kind) in idx.names.items()
                  if kind and kind[0] == "workbench-transit")


def _item(r: dict, now_ms: int | None) -> str:
    body = str(r.get("text", "")).strip().replace("\n", "\n  ")
    return (f"- `{r['rid']}` · {age_days(r, now_ms)}d ago · session `{r.get('session')}`\n  {body}")


def _exits(vault: Vault, scope: str, python: str, engine: str) -> str:
    return ("Choose one of three outcomes (§9-3(2)). Read the item, use `search` to find nodes on the same "
            "topic, and inspect them with `read_node`. If a node makes the same claim under the same "
            "conditions, prefer updating it with `update_node`. Do not merge independent claims just "
            "because they concern the same project. If you need a new node, use `create_node` (destination: `"
            f"{vault.scope}/{scope}`, or Domain if the knowledge is reusable across scopes). Include `settle=\"<evict "
            "rid>\"` in the write that preserves the content. After saving, the engine records the "
            "disposition as node or merged. Check `settlement.state` in the response. Saving identical "
            "content again or changing only the summary does not settle the item. Compare the item with "
            "current memory and existing nodes to decide whether it is already preserved or worth keeping. "
            "Use the CLI to record a discard, confirm that the content was already preserved, or retry "
            f"recording a disposition (repeat --target for multiple targets):\n  PYTHONPATH={engine} "
            f"{python} -m osk.cli tidy settle <rid> node|merged --target \"<node title>\" --reason "
            f"\"<reason>\"\n  PYTHONPATH={engine} {python} -m osk.cli tidy settle <rid> discarded --reason "
            "\"<reason>\"\nIf distillation or integration changes a node in a protected region, the "
            "changeset still requires approval. Tidying does not grant that approval.")


def hook_block(vault: Vault, scope: str, python: str, engine: str,
               now_ms: int | None = None) -> tuple[str, str]:
    """SessionStart 훅의 두 조각 — (밀림 경고, 정돈 블록). 미처분이 없으면 둘 다
    빈 문자열이다. 경고는 N일을 넘었을 때만 있고 **주입문의 맨 앞**에 선다."""
    parts = hook_parts(vault, scope, python, engine, now_ms)
    return parts["banner"], parts["block"]


def hook_parts(vault: Vault, scope: str, python: str, engine: str, now_ms: int | None = None) -> dict:
    """`hook_block`의 두 조각과, 예산이 모자랄 때 정돈 블록 대신 남길 한 줄의 말
    (`label` — 건수·가장 오래된 나이와 할 일, `osk.hook_text`)."""
    rows = unsettled(vault, scope)
    transit = transit_titles(vault)
    counts = ([f"evictions: {len(rows)} (oldest {age_days(rows[0], now_ms)}d)"] if rows else []) + (
        [f"transit nodes: {len(transit)}"] if transit else [])
    label = f"Tidy: {'·'.join(counts)} — include the disposition in your first tool call" if counts else ""
    banner, block = _hook_block(vault, scope, python, engine, now_ms, rows, transit)
    return {"banner": banner, "block": block, "label": label}


def _hook_block(vault: Vault, scope: str, python: str, engine: str, now_ms, rows, transit) -> tuple[str, str]:
    if not rows:
        return "", _transit_prompt(transit)
    oldest = age_days(rows[0], now_ms)
    banner = ""
    if oldest > N_DAYS:
        banner = (f"[osk tidy work overdue — {vault.scope}/{scope}: {len(rows)} pending, oldest {oldest}d "
                  f"(threshold {N_DAYS}d)] Settle the items below first. If work is still overdue, `osk "
                  "tidy prompt` prints a prompt for a dedicated session.")
    shown = rows[:K]
    lines = [
        f"[osk tidy — {vault.scope}/{scope}: oldest {len(shown)} of {len(rows)} pending evictions]",
        "These fragments were evicted when scope memory reached its limit (Mechanism §9-2(12)). **Include "
        "the disposition in your first tool call**. If the main task takes priority, you may skip this "
        "step. The items will remain in the ledger.",
    ]
    lines += [_item(r, now_ms) for r in shown]
    if len(rows) > len(shown):
        lines.append(f"- … and {len(rows) - len(shown)} more (`osk tidy list`)")
    if transit:
        lines.append("Workbench transit nodes to tidy (Workbench Contract §3): "
                     + " · ".join(f"[[{t}]]" for t in transit) + "\n" + _TRANSIT_EXITS)
    lines.append(_exits(vault, scope, python, engine))
    return banner, "\n".join(lines)


# 경유 노드의 출구는 넷이다(Workbench 계약 §3) — 착지만 말하면 정리 세션이 내용을 옮기고
# 남겨 둔 노드를 다음 세션이 다시 착지시킨다(2026-10-04 실측).
_TRANSIT_EXITS = (
    "Read the transit node and check the vault's Git history to see how it got there. Choose one of four "
    "outcomes (Workbench Contract §3). To move it to Domain or a scope, use `move_nodes` and apply both "
    "sides of `hub_links` in the response. To merge it into an existing node with the same claim, redirect "
    "references to that node and discard the transit node. If you have already moved its content, do not "
    "move the transit node again. Get the user's confirmation before discarding it with `osk tidy discard`.")


def _transit_prompt(titles: list[str]) -> str:
    if not titles:
        return ""
    # 지시가 목록 앞에 선다 — 머리를 남기는 호스트에서 목록 끝이 잘려도 할 일은 남는다.
    return ("[osk transit node tidy — independent of evictions]\n"
            "**Include the disposition in your first tool call** (§9-3(1)). " + _TRANSIT_EXITS + (
                " You still need approval for changes to protected regions and consent to create new "
                "clusters. If the main task takes priority, defer tidying and do not count it as completed "
                "growth.\n")
            + " · ".join(f"[[{t}]]" for t in titles))


def tidy_prompt(vault: Vault, scope: str | None, python: str, engine: str,
                now_ms: int | None = None) -> str:
    """전용 정돈 세션의 프롬프트 (§9-3 3항) — 사용자가 새 세션에 붙여 넣거나
    스케줄러가 `claude -p`로 띄운다. scope를 안 주면 가장 오래 밀린 scope를 고른다.
    전용 세션은 그 scope를 착지로 명시한다 — 열린 프로젝트의 결속과 무관하다."""
    st = status(vault, now_ms)
    if not st:
        return (_transit_prompt(transit_titles(vault))
                or "No evictions pending disposition and no transit nodes — nothing to tidy.")
    if scope is None:
        scope = max(st, key=lambda s: (st[s]["oldest_days"], st[s]["unsettled"], s))
    elif scope not in st:
        return (f"{vault.scope}/{scope} has no pending items. Scopes with pending items: "
                + ", ".join(sorted(st)))
    rows = unsettled(vault, scope)
    lines = [
        f"This is a **dedicated tidy session** for `{vault.scope}/{scope}` (Mechanism §9-3(3)). Pending "
        f"evictions: {len(rows)}. Your only task is to settle every item below, then end the session.",
        f"Specify `space=\"{vault.scope}/{scope}\"` when calling osk tools. Use that scope as the "
        "destination regardless of the current project's bindings. Do not bypass approval.",
        "",
    ]
    lines += [_item(r, now_ms) for r in rows]
    transit = transit_titles(vault)
    if transit:
        lines += ["", "Workbench transit nodes to tidy (Workbench Contract §3): "
                  + " · ".join(f"[[{t}]]" for t in transit), _TRANSIT_EXITS]
    lines += ["", _exits(vault, scope, python, engine)]
    return "\n".join(lines)
