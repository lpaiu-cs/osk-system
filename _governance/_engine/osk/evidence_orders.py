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

ORDER = ("outside", "conversation", "record", "date", "rewrite", "section", "held")      # 지시서에 싣는 순서
TITLE = {"outside": "어디에도 없는 경로", "conversation": "대화를 이름으로 댄 줄", "record": "vault에 없는 인용 기록",
         "date": "날짜가 어긋난 줄", "rewrite": "꼴이나 좌표가 다른 줄", "section": "노드 가운데 남은 관측 절",
         "held": "수리가 쓰지 않은 노드"}
FORM = "- YYYY-MM-DD · `좌표` · 지지|조건|반례 — 보인 것"
HOW = (f"줄마다 출처를 찾아 관측 절에 형식대로 다시 적는다 — `{FORM}`. 한 줄씩 "
       "`update_node(name=<노드 제목>, old_text=<아래의 줄 그대로>, new_text=<고친 줄>)`로 바꾼다. 노드 제목은 "
       "경로의 파일 이름이다. 출처는 찾는 것이지 만드는 것이 아니다 — 줄이 적은 것을 실제로 보인 출처가 없으면 "
       "그 줄은 그대로 둔다.")
LAST = ("다 돌고도 남은 줄은 사용자에게 알린 뒤 `osk doctor --repair unsourced`로 내린다(글은 본문의 "
        "`## 출처 미확인 관측` 절에 남고 근거에서만 빠진다).")
TODO = {
    "outside": ("좌표 칸의 경로가 vault에도 이 기기에 놓인 외부 루트에도 없다. vault 안에서 옮겨진 파일이면 지금의 "
                "경로로 줄을 고친다. 외부 저장소의 파일이면 사용자에게 그 저장소가 이 기기의 어디에 있는지 묻는다 — "
                "사용자가 `osk roots declare <별칭> --note <설명>`과 `osk roots mount <별칭> <위치>`로 올리면(둘 다 "
                "사용자의 명령이다) 다음 `osk doctor --repair`가 별칭 좌표로 바로잡는다. 웹에 있는 문서면 열어서 "
                "확인한 URL을 좌표로 적는다."),
    "conversation": ("줄이 대화를 이름으로 댔다. 대화는 인용해야 근거가 된다. (1) 아래 후보 턴을 "
                     "`read_cited(ref=<native:…>)`로 읽어, 줄이 적은 것을 실제로 보인 턴을 고른다. (2) "
                     "`cite_round(conversation=<대화>, turn=<턴 ID>)`로 인용한다 — 후보에 없으면 그 턴의 사용자 발화 "
                     "일부를 `quote`로 준다(응답이 끝나지 않은 마지막 턴은 읽히지 않아 후보에 싣지 않는다). (3) 응답의 "
                     "`observation_line`을 양식으로, 그 `coordinate`와 날짜로 줄을 "
                     "고친다. 줄이 적은 것을 보인 턴이 없으면 인용하지 않는다. 원본이 이 기기에 없는 대화는 그 대화를 "
                     "한 기기에서 `osk doctor --repair`를 다시 실행한다. 원본을 읽지 못한 대화는 그 까닭이 인용도 "
                     "막는다 — 까닭을 사용자에게 알린다."),
    "record": ("좌표가 가리키는 인용 기록이나 라운드가 vault에 없다. 다른 기기에서 인용하고 아직 동기화되지 않았으면 "
               "동기화한 뒤 다시 잰다. 어디에도 없으면 그 좌표는 되살릴 수 없다 — 어느 대화의 어느 턴이었는지 알면 "
               "`cite_round`로 다시 인용해 받은 `coordinate`로 줄을 고치고, 모르면 그대로 둔다."),
    "date": ("줄의 날짜가 인용한 턴의 날짜와 다르다. `osk doctor --migrate`의 날짜 맞춤이 고친다. 그 뒤에도 남으면 "
             "까닭에 적힌 날짜로 줄을 고친다."),
    "rewrite": ("꼴이 다르거나 좌표가 해석되지 않는다. 까닭을 읽고 줄을 형식대로 다시 적는다. 좌표는 넷 가운데 "
                "하나다 — 대화의 턴은 `cite_round`가 주는 `coordinate`, vault의 파일은 루트 기준 경로, 외부 저장소의 "
                "파일은 별칭 좌표(`<별칭>:<경로>`), 그 밖(PR·이슈·커밋·웹 문서)은 열어서 확인한 URL. 노드를 "
                "가리키는 줄은 관측 절에서 지우고 그 노드의 제목을 `derived-from`에 단다(`add_edges`). 대화를 "
                "가리키면서 어느 대화인지 적지 않은 줄은, 그 대화를 알 때만(지금의 대화이거나 사용자가 알려 주면) "
                "`cite_round`로 인용한다."),
    "section": ("노드 끝이 아닌 자리에 관측 절이 남았다. 줄이 아닌 글이 섞여 있거나 노드가 보류돼 기계가 합치지 "
                "않았다. 노드를 읽고, 관측인 줄은 끝의 관측 절로 옮기고 남은 글의 제목은 다른 이름으로 바꾼다."),
    "held": ("수리가 이 노드를 쓰지 않았다 — 쓰면 다른 노드가 가리킨 제목, 증류의 보존 단위, 서 있던 근거 줄 가운데 "
             "하나가 상한다. 까닭을 읽고 노드를 직접 정리한다. 가리킨 제목의 범위를 바꾸면 그 인용은 재검토 후보가 "
             "된다."),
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
    name = f"대화 `{order['conversation']}`"
    if order.get("unread"):
        return [f"  - {name} — 원본을 읽지 못했다: {order['unread']}"]
    if not order["on_device"]:
        return [f"  - {name} — 원본이 이 기기에 없다"]
    shown = order["candidates"]
    if order["exact"]:
        head = "줄이 댄 턴이 원본에 있다"
    elif shown:
        head = (f"사용자가 말한 턴 {order['turns']}개 가운데 줄의 날짜 앞뒤 {NEAR}일의 것 {len(shown) + order['more']}개"
                + (f"(앞의 {len(shown)}개만 싣는다)" if order["more"] else ""))
    else:
        head = (f"사용자가 말한 턴 {order['turns']}개 가운데 줄의 날짜 앞뒤 {NEAR}일의 것이 없다 — 사용자 발화의 "
                "일부를 알면 `quote`로 찾는다")
    key = (order["conversation"], tuple(c["ref"] for c in shown))
    if shown and key in listed:
        return [f"  - {name} — 원본이 이 기기에 있다. {head}. 후보는 위의 같은 대화 줄에 실은 것과 같다"]
    listed.add(key)
    return [f"  - {name} — 원본이 이 기기에 있다. {head}"] + [
        f"    - `{c['ref']}` · {c['turn_date'] or '날짜 모름'} · {c['user'] or '(하네스의 알림뿐인 턴)'}" for c in shown]


def _order_lines(order: dict, listed: set) -> list[str]:
    if order["kind"] == "held":
        return [f"- 쓰지 않은 까닭: {order['problem']}"] + ([f"  - 하려던 수리: {order['line']}"] if order["line"] else [])
    if order["kind"] == "section":
        return [f"- 절 제목 `{order['line']}`", f"  - 까닭: {order['problem']}"]
    # 줄은 적힌 그대로 싣는다 — `update_node`의 `old_text`로 쓰인다. 목록 항목이 아닌 글은 항목 아래에 둔다.
    rows = order["line"].split("\n")
    if not rows[0].startswith("- "):
        rows = ["- (목록 항목이 아닌 글)", *(f"  {row}" for row in rows)]
    out = rows + [f"  - 까닭: {order['problem']}"]
    if order.get("paths"):
        out.append("  - 없는 경로: " + ", ".join(f"`{p}`" for p in order["paths"]))
    return out + (_found(order, listed) if order["kind"] == "conversation" else [])


def _unmounted(vault: Vault) -> list[str]:
    """선언됐지만 이 기기에 위치가 없는 외부 루트 — 놓기만 하면 그 경로의 줄이 풀릴 수 있다."""
    decl, places = roots.declarations(vault), roots.locations(vault)
    return [alias for alias in sorted(decl) if alias not in places and roots.alias_problem(alias, decl) is None]


def lines(vault: Vault, found: list[dict], day: str, demote: bool = False) -> list[str]:
    """지시서의 글 — 종류마다 할 일을 한 번 적고, 그 아래 노드마다 줄과 까닭을 싣는다. `demote`는 출처 미확인
    줄까지 내린 뒤의 상태를 잰 것인가다 — 그때 남는 것은 출처를 찾는 일이 아니다."""
    n, listed = kinds(found), set()
    after = "`osk doctor --repair unsourced`가 출처 미확인 줄을 내리고도" if demote else "`osk doctor --repair`가 기계로 고치고도"
    out = [f"# 관측 절 수리 지시서 — {day}", "",
           f"{after} 남는 것 {len(found)}개다. " + HOW + ("" if demote else " " + LAST), "",
           "이 파일은 이 기기에서 잰 것이다 — 줄을 고친 뒤에는 `osk doctor --repair`를 다시 실행해 새로 받는다.", ""]
    for kind in n:
        out += [f"## {TITLE[kind]} — {n[kind]}개", "", TODO[kind], ""]
        if kind == "outside" and (idle := _unmounted(vault)):
            out += ["선언됐지만 이 기기에 놓이지 않은 외부 루트: " + ", ".join(f"`{a}`" for a in idle)
                    + " — 사용자가 `osk roots mount`로 놓으면 그 저장소의 경로가 풀린다.", ""]
        path = None
        for order in (o for o in found if o["kind"] == kind):
            if order["path"] != path:
                path = order["path"]
                out += [f"### `{path}`", ""]
            out += _order_lines(order, listed) + [""]
    return out
