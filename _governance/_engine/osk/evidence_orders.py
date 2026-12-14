"""osk.evidence_orders — 기계가 고치지 못한 관측 줄의 수리 지시서(`osk doctor --repair`).

구현 근거: 헌법 제8조 6항(관측 절), 시행령 §1 5항(줄의 꼴)·§2 2항(원본 턴의 인용), Mechanism §9 9항(인용과 회상).

`evidence_repair`는 판단 없이 고칠 수 있는 것만 고친다. 남는 줄은 출처를 찾아야 하고, 그 일은 노드와 출처를
읽을 수 있는 쪽(에이전트)이 한다. 남은 수만 알리면 받는 쪽은 줄마다 무엇이 틀렸고 어디서 출처를 찾는지부터
다시 알아내야 한다. 여기서는 그것을 줄마다 지시로 낸다 — 왜 근거로 설 수 없는지, 무엇을 기다리는지, 어느
도구를 어떤 값으로 부르는지.

엔진만 아는 것은 엔진이 채운다. 줄이 이름으로 댄 대화의 원본이 이 기기에 있는지, 있으면 그 줄의 날짜 앞뒤에
사용자가 말한 턴이 무엇인지 — 대화의 턴을 훑는 도구는 표면에 없으므로, 여기서 턴의 좌표를 주지 않으면
인용할 턴을 고를 길이 없다. 어느 턴이 그 줄이 적은 것을 보였는지는 읽는 쪽이 정한다.

지시서는 읽기만 한다. 고치는 것은 평소의 쓰기 경로(`cite_round`·`update_node`)이고, 출처를 끝내 찾지 못한
줄은 `osk doctor --repair unsourced`가 내린다.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import date

from . import conversation_cite, evidence_migration as em, evidence_repair as er, roots, secrets
from .vault import Vault

ORDER = ("outside", "conversation", "record", "date", "rewrite", "section", "mixed", "held")      # 지시서에 싣는 순서
TITLE = {"outside": "Paths not found", "conversation": "Lines that name a conversation", "record": "Citation records missing from the vault",
         "date": "Lines with mismatched dates", "rewrite": "Lines with format or coordinate errors", "section": "Observation sections left in the middle of a node",
         "mixed": "English headings that need a decision", "held": "Nodes left unchanged by repair"}
FORM = "- YYYY-MM-DD · `coordinate` — what it showed"
HOW = (f"Find the source for each line and rewrite it in the observation section using this format: ``{FORM}``. "
       "Replace one line at a time with `update_node(name=<node title>, old_text=<exact line below>, "
       "new_text=<corrected line>)`. The node title is the file name in the path. Never invent a source. "
       "Leave the line unchanged if no source actually shows what it says.")
LAST = ("After checking the lines, ask the user before moving unverifiable lines out of evidence "
        "with `osk doctor --repair unsourced`. The text stays in the body under `## Unverified "
        "observations` and no longer counts as evidence.")
TODO = {
    "outside": ("The path in the coordinate is missing from both the vault and the external roots mounted "
                "on this device. If the file moved within the vault, update the line with its current path. "
                "For a file in an external repository, ask the user where that repository is on this "
                "device. Only the user may run `osk roots declare <alias> --note <description>` and `osk "
                "roots mount <alias> <location>`. Once they do, the next `osk doctor --repair` will convert "
                "the path to an alias coordinate. For a web document, open it and use the verified URL as "
                "the coordinate."),
    "conversation": ("The line names a conversation. Cite a turn before using it as evidence. (1) Read the "
                     "candidate turns below with `read_cited(ref=<native:…>)` and select a turn that "
                     "actually shows what the line says. (2) Cite it with `cite_round(conversation=<conversation>, "
                     "turn=<turn ID>)`. If the turn is missing from the list, supply part of the user’s "
                     "message as `quote`. An unfinished final turn cannot be read and is omitted. (3) Use "
                     "the returned `observation_line` as a template and correct the line with its `coordinate` "
                     "and date. Do not cite a turn if none supports the line. If the original conversation "
                     "is missing here, rerun `osk doctor --repair` on the device where it took place. If "
                     "the original is unreadable, tell the user why. The same issue prevents citation."),
    "record": ("The citation record or round at this coordinate is missing from the vault. If the citation "
               "was made on another device and has yet to sync, sync and check again. If the record is "
               "missing everywhere, the coordinate cannot be recovered. If you know the conversation and "
               "turn, cite it again with `cite_round` and update the line with the returned `coordinate`. "
               "Otherwise, leave the line unchanged."),
    "date": ("The date on the line differs from the date of the cited turn. Run `osk doctor --migrate` to "
             "align the dates. If the mismatch persists, use the date in the explanation to correct the "
             "line."),
    "rewrite": ("The line has an unexpected format or its coordinate cannot be resolved. Read the "
                "explanation and rewrite the line in the required format. Use one of four coordinates. For "
                "a conversation turn, use the `coordinate` from `cite_round`. For a vault file, use a path "
                "relative to the vault root. For a file in an external repository, use an alias coordinate "
                "(`<alias>:<path>`). For anything else (PR, issue, commit or web document), open it and "
                "verify the URL. If a line points to a node, remove it from the observation section and add "
                "the node title to `derived-from` with `add_edges`. If the line refers to an unnamed "
                "conversation, use `cite_round` only when you know which one it was (the current "
                "conversation or one the user identifies)."),
    "section": ("An observation section remains before the end of the node. Automatic merging was skipped "
                "because the section includes other text or the node is on hold. Read the node, move "
                "observation lines to the final observation section and rename the heading over the "
                "remaining text."),
    "mixed": ("Ask the user which lines are observations. If this section is ordinary prose, rename its "
              "heading. Otherwise, keep prose in the body and move only confirmed observation rows to "
              "the final `# Observations` or `# 관측` section. Run `osk doctor --repair --plan` to check the result."),
    "held": ("Repair skipped this node to protect a heading another node references, a unit preserved "
             "during distillation or a valid evidence line. Read the explanation and fix the node manually. "
             "Changing the extent of a referenced section makes the citation a candidate for recheck."),
}
NEAR = 1        # 줄의 날짜 앞뒤로 후보에 드는 날 수 — 줄을 적은 날과 턴의 날은 자정을 사이에 두고 하루 어긋나곤 한다
SHOWN = 30      # 한 줄에 싣는 후보 턴의 상한
_DAY = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · ")


def _day(text: str | None) -> date | None:
    m = _DAY.match(text or "")
    try:
        return date.fromisoformat(m.group(1) if m else text or "")
    except ValueError:
        return None


def _candidate(turn: dict) -> dict:
    """후보 턴 — 좌표, 날짜, 사용자 발화의 앞머리(`em.shown`). 발화는 비밀 거르개를 거친 뒤에 자른다 — 잘린
    비밀은 거르개에 걸리지 않는다."""
    return {"ref": turn["ref"], "turn": turn["turn"], "turn_date": turn["turn_date"],
            "user": em.shown(secrets.filter_text(turn["user"])[0])}


def _conversation(vault: Vault, order: dict, seen: dict) -> dict:
    """줄이 댄 대화에서 이 기기가 찾은 것 — 원본이 있는지(`on_device`), 사용자가 말한 턴의 수(`turns`), 인용할
    후보(`candidates`). 줄이 턴까지 댔으면 그 턴 하나가 후보이고(`exact`), 아니면 줄의 날짜 앞뒤 `NEAR`일의
    턴이다 — 그날의 턴이 먼저이고, 그 안에서는 대화의 순서다. 원본을 읽지 못했으면 있는지 없는지 말하지
    않고 그 까닭을 싣는다(`unread`) — 같은 까닭이 인용도 막는다. `seen`은 대화마다 한 번 읽은 턴이다."""
    name = order["conversation"]
    if name not in seen:
        try:
            seen[name] = conversation_cite.spoken_turns(vault, name)
        except (OSError, ValueError) as e:      # 받지 않는 대화 이름, 같은 ID의 원본 여럿, 읽히지 않는 원본
            seen[name] = str(e)
    turns = seen[name]
    if isinstance(turns, str):
        return {"on_device": None, "unread": turns}
    if turns is None:
        return {"on_device": False}
    day = _day(order["line"])
    named = [t for t in turns if t["turn"] == order.get("turn")]
    away = [(abs((at - day).days), t) for t in turns if day and (at := _day(t["turn_date"]))]
    picked = named or [t for gap in range(NEAR + 1) for far, t in away if far == gap]
    return {"on_device": True, "turns": len(turns), "exact": bool(named),
            "candidates": [_candidate(t) for t in picked[:SHOWN]], "more": max(0, len(picked) - SHOWN)}


def orders(vault: Vault, items: list[dict]) -> list[dict]:
    """수리 계획(`evidence_repair.plan`)이 남기는 것마다 지시 하나 — 노드의 경로(`path`), 종류(`kind`), 글
    (`line`), 까닭(`problem`), 그리고 대화를 댄 줄에는 이 기기의 원본에서 찾은 턴. 쓰지 않은 노드는 그 까닭과
    하려던 수리를 `held`로 싣는다. 읽기만 한다."""
    out, seen = [], {}
    for it in items:
        for rest in it["rest"]:
            order = {"path": it["path"], **rest}
            if rest["kind"] == "conversation":
                order.update(_conversation(vault, order, seen))
            out.append(order)
        if it.get("reason"):
            done = Counter(a["action"] for a in it["actions"])
            out.append({"path": it["path"], "kind": "held", "problem": it["reason"],
                        "line": " · ".join(f"{er.LABEL[a]} {done[a]}" for a in er.ACTIONS if done[a])})
    return out


def kinds(found: list[dict]) -> dict[str, int]:
    """종류마다의 수 — 지시서에 싣는 순서로."""
    n = Counter(o["kind"] for o in found)
    return {kind: n[kind] for kind in ORDER if n[kind]}


def _found(order: dict, listed: set) -> list[str]:
    """대화를 댄 줄 아래에 적는 것 — 원본이 있는지와 후보 턴. 같은 대화의 같은 후보는 한 번만 싣는다
    (`listed`) — 한 대화를 댄 줄이 여럿이면 후보가 줄마다 되풀이된다."""
    name = f"Conversation `{order['conversation']}`"
    if order.get("unread"):
        return [f"  - {name} — Could not read the original: {order['unread']}"]
    if not order["on_device"]:
        return [f"  - {name} — The original is missing from this device"]
    shown = order["candidates"]
    if order["exact"]:
        head = "The original contains the turn named in the line"
    elif shown:
        head = (f"{len(shown) + order['more']} of {order['turns']} turns with user messages fall within "
                f"{NEAR} days of the line date"
                + (f"(showing the first {len(shown)} only)" if order["more"] else ""))
    else:
        head = (f"None of the {order['turns']} turns with user messages falls within {NEAR} days of the "
                "line date. If you know part of the user’s message, search with `quote`")
    key = (order["conversation"], tuple(c["ref"] for c in shown))
    if shown and key in listed:
        return [(f"  - {name} — The original is on this device. {head}. See the same candidates above for this "
                 "conversation")]
    listed.add(key)
    return [f"  - {name} — The original is on this device. {head}"] + [
        f"    - `{c['ref']}` · {c['turn_date'] or 'date unknown'} · {c['user'] or '(harness notifications only)'}" for c in shown]


def _order_lines(order: dict, listed: set) -> list[str]:
    if order["kind"] == "held":
        return [f"- Reason for skipping the write: {order['problem']}"] + ([f"  - Planned repair: {order['line']}"] if order["line"] else [])
    if order["kind"] in ("section", "mixed"):
        return [f"- Section heading `{order['line']}`", f"  - Reason: {order['problem']}"]
    # 줄은 적힌 그대로 싣는다 — `update_node`의 `old_text`로 쓰인다. 목록 항목이 아닌 글은 항목 아래에 둔다.
    rows = order["line"].split("\n")
    if not rows[0].startswith("- "):
        rows = ["- (text outside a list item)", *(f"  {row}" for row in rows)]
    out = rows + [f"  - Reason: {order['problem']}"]
    if order.get("paths"):
        out.append("  - Missing path: " + ", ".join(f"`{p}`" for p in order["paths"]))
    return out + (_found(order, listed) if order["kind"] == "conversation" else [])


def _unmounted(vault: Vault) -> list[str]:
    """선언됐지만 이 기기에 위치가 없는 외부 루트 — 놓기만 하면 그 경로의 줄이 풀릴 수 있다."""
    decl, places = roots.declarations(vault), roots.locations(vault)
    return [alias for alias in sorted(decl) if alias not in places and roots.alias_problem(alias, decl) is None]


def lines(vault: Vault, found: list[dict], day: str, demote: bool = False) -> list[str]:
    """지시서의 글 — 종류마다 할 일을 한 번 적고, 그 아래 노드마다 줄과 까닭을 싣는다. `demote`는 출처 미확인
    줄까지 내린 뒤의 상태를 잰 것인가다 — 그때 남는 것은 출처를 찾는 일이 아니다."""
    n, listed = kinds(found), set()
    after = "after `osk doctor --repair unsourced` moved unverified lines out of evidence" if demote else "after automatic fixes by `osk doctor --repair`"
    how = ""
    if set(n) - {"mixed"}:
        how = " " + HOW + ("" if demote else " " + LAST)
        if "mixed" in n:
            how += " The source checks above do not apply to mixed sections. Review those with the user."
    out = [f"# Observation section repair instructions — {day}", "",
           f"Items remaining {after}: {len(found)}." + how, "",
           "These results are specific to this device. Preview remaining work with `osk doctor --repair --plan`. "
           "Running `osk doctor --repair` applies current fixes and refreshes this file.", ""]
    for kind in n:
        out += [f"## {TITLE[kind]} — count: {n[kind]}", "", TODO[kind], ""]
        if kind == "outside" and (idle := _unmounted(vault)):
            out += ["External roots declared but not mounted on this device: " + ", ".join(f"`{a}`" for a in idle)
                    + " — Once the user runs `osk roots mount`, paths in that repository will resolve.", ""]
        path = None
        for order in (o for o in found if o["kind"] == kind):
            if order["path"] != path:
                path = order["path"]
                out += [f"### `{path}`", ""]
            out += _order_lines(order, listed) + [""]
    return out
