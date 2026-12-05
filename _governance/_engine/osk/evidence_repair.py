"""osk.evidence_repair — 관측 절의 위반을 기계로 고친다(`osk doctor --repair`).

구현 근거: 헌법 제8조 6항(관측 절), 시행령 §1 5항(줄의 꼴), Mechanism §5(이행 기록)·§6-1 4항(검증기).

검증기(`validate.evidence_errors`)가 잡는 위반은 쓰기 검사가 생기기 전에 들어왔거나 쓰기 검사가 보지 않는
자리로 들어온 것이다. 받는 쪽이 노드를 하나씩 읽고 손으로 고쳐야만 풀린다면 검증은 영영 FAIL로 남는다.
여기서는 판단 없이 고칠 수 있는 것만 고친다 — 글은 한 자도 버리지 않고, 고친 것은 줄마다 전후를 남긴다.

노드 하나에 이 순서로 한다.
1. 합치기(`merge`) — 끝이 아닌 자리에 남은 관측 절의 줄을 노드 끝 관측 절로 옮긴다. 줄이 아닌 글이 든 절은
   보류한다(어디까지가 관측인지는 사람이 가른다).
2. 올리기(`lift`) — 관측 절에 든 노드 링크 줄(`- [[제목]]`)을 본문 끝으로 올린다. 허브에 구성원을 잇는
   줄이 관측 절 뒤에 붙은 것이다.
3. 바로잡기(`normalize`) — 날짜·입장·내용은 갖췄는데 좌표 칸에 다른 글이 섞인 줄. backtick 안의 표기가
   좌표로 해석되면 그 좌표로 줄을 다시 적고, 칸에 있던 나머지 글은 내용 끝의 괄호로 옮긴다. vault에 없는
   경로가 선언된 외부 루트 하나에만 있으면 별칭 좌표로 적는다. 입장 낱말이 셋(지지·조건·반례) 밖이면
   중심성에 0으로 드는 `조건`으로 적고 그 낱말은 내용 앞에 남긴다 — 좌표가 사는 줄을 버리지 않는다.
4. 내리기(`demote`, 고를 때만) — 그러고도 남은 위반 줄을 본문의 `## 출처 미확인 관측` 절로 옮긴다. 글은
   그대로 남고 근거에서만 빠진다. 출처를 찾을 길이 없는 줄에도 수리가 끝나게 하는 마지막 길이다. 줄이
   남지 않은 관측 절도 제목은 둔다.

출처를 찾아야 하는 줄(대화를 다시 인용하거나 URL을 확인해야 하는 줄)은 여기서 고치지 않고 남은 것으로
보고한다. 날짜만 어긋난 줄은 `doctor --migrate`의 날짜 맞춤이 맡는다.

쓰기는 이행과 같은 규율이다(`evidence_migration`): 잠금 안에서 계획을 다시 세워 확인받은 대상과 견주고,
전수 목록과 대상별 전후를 `_ledger/migration/`에 먼저 남긴다. frontmatter와 수정시간은 그대로다. 본문이
바뀐 노드의 재검토·증류 기록은 새 상태로 이어 적는다 — 주장은 그대로이므로 재검토 후보가 생기면 안 된다.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from . import (approvals, contract, core, distillation_store, evidence, evidence_migration as em, graph, raw,
               rechecks, roots, topology, validate)
from .core import posix_rel, sha256_bytes
from .vault import Vault

RULE = "관측 절 수리 (헌법 제8조 6항 · 시행령 §1 5항)"
UNSOURCED = "출처 미확인 관측"
UNSOURCED_NOTE = ("관측 절에 있었으나 출처를 확인할 수 없어 옮긴 줄이다. 출처를 찾으면 관측 절에 형식대로 "
                  "다시 적고 여기서 지운다.")
STRAY_PROSE = "끝이 아닌 자리의 관측 절에 줄이 아닌 글이 있다 — 어디까지가 관측인지 사람이 가른다"
MALFORMED = "형식이 다른 관측 줄"
ACTIONS = ("merge", "lift", "normalize", "demote")
LABEL = {"merge": "관측 절 합치기", "lift": "링크 줄을 본문으로", "normalize": "줄 바로잡기",
         "demote": "출처 미확인으로 내리기", "hold": "보류"}

_ATX = re.compile(r"^ {0,3}(#{1,2})(?:[ \t]+(.*?))?[ \t]*$")
_LINK_LINE = re.compile(r"^- \[\[[^\[\]]+\]\][ \t]*$")
_LOOSE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · (.+?) · (\S+) — (\S.*)$")
NEUTRAL = "조건"       # 지지도 반례도 아닌 입장 — 중심성에 0으로 든다(`topology.OBSERVATION_SIGN`)
_TICK = re.compile(r"`([^`]+)`")


class _Ctx(NamedTuple):
    """좌표를 해석할 때 드는 것 — 노드마다 다시 짓지 않는다."""
    vault: Vault
    idx: graph.Index
    records: raw.Records
    external: roots.Roots


def _headings(body: str) -> list[tuple[int, int, str]]:
    """컨테이너 밖 `#`·`##` 제목의 (자리, 수준, 글) — 관측 절의 경계를 정하는 제목이다(`rechecks.evidence_span`)."""
    out = []
    for off, line, content, code, _cont in contract.md_lines(body):
        m = None if code or content != line.rstrip("\r").expandtabs(4) else _ATX.match(content)
        if m:
            out.append((off, len(m.group(1)), re.sub(r"(?:^|[ \t]+)#+$", "", m.group(2) or "").strip()))
    return out


def _tidy(lines: list[str]) -> list[str]:
    """절의 행 — 제목 뒤 빈 행 하나, 이어진 빈 행은 하나로, 끝의 빈 행은 없이."""
    out = [lines[0]]
    for line in lines[1:]:
        if line.strip() or out[-1].strip():
            out.append(line)
    while len(out) > 1 and not out[-1].strip():
        out.pop()
    if len(out) > 1 and out[1].strip():
        out.insert(1, "")
    return out


def _rebuild(head: str, section: list[str]) -> str:
    """본문(`head`)과 관측 절의 행으로 본문을 다시 짓는다. 줄이 남지 않은 절도 제목은 둔다 — 제목은 증류
    영수증이 재는 단위여서(`prose.segment_texts`), 없애면 그 절을 만든 증류의 보존 확인이 깨진다."""
    return head.rstrip("\n") + "\n\n" + "\n".join(_tidy(section)) + "\n"


def _stray_sections(body: str) -> list[tuple[int, int]]:
    """끝이 아닌 자리의 관측 절 — (제목 행의 자리, 다음 `#`·`##` 제목의 자리)."""
    heads, span = _headings(body), rechecks.evidence_span(body)
    out = []
    for i, (off, level, title) in enumerate(heads):
        if (level, title) not in rechecks.SECTION_HEADS or (span is not None and off == span[0]):
            continue
        if level == 1 and not body[:off].strip():      # 본문 맨 앞의 `# 관측`은 노드 제목이다
            continue
        out.append((off, heads[i + 1][0] if i + 1 < len(heads) else len(body)))
    return out


def _into_section(body: str, lines: list[str]) -> str:
    """줄들을 노드 끝 관측 절의 맨 앞에 넣는다 — 앞 절의 줄이 먼저 적힌 것이다. 절이 없으면 끝에 연다."""
    span = rechecks.evidence_span(body)
    if span is None:
        return body.rstrip("\n") + f"\n\n# {rechecks.OBSERVATION}\n\n" + "\n".join(lines) + "\n"
    head_line, _, rest = body[span[0]:].partition("\n")
    return body[:span[0]] + head_line + "\n\n" + "\n".join(lines) + "\n" + rest.lstrip("\n")


def _merge_strays(body: str) -> tuple[str, list[dict]]:
    actions, moved, held = [], [], 0
    while len(strays := _stray_sections(body)) > held:      # 뒤에서부터 — 하나를 걷으면 자리를 다시 잰다
        off, end = strays[-1 - held]
        head_line, _, rest = body[off:end].partition("\n")
        lines = [line for line in rest.split("\n") if line.strip()]
        if any(not line.startswith("- ") for line in lines):
            actions.append({"action": "hold", "old": head_line.rstrip("\r"), "reason": STRAY_PROSE})
            held += 1
            continue
        left, right = body[:off].rstrip("\n"), body[end:].lstrip("\n")
        body = left + "\n\n" + right if left and right else (left or right).rstrip("\n") + "\n"
        moved[:0] = lines
        actions.append({"action": "merge", "old": head_line.rstrip("\r"),
                        "new": [line.rstrip("\r") for line in lines]})
    return (_into_section(body, moved) if moved else body), actions[::-1]


def _lift_links(body: str) -> tuple[str, list[dict]]:
    span = rechecks.evidence_span(body)
    if span is None or not body[:span[0]].strip():
        return body, []
    lines = body[span[0]:].split("\n")
    lifted = [line.rstrip("\r") for line in lines[1:] if _LINK_LINE.match(line.rstrip("\r"))]
    if not lifted:
        return body, []
    kept = [lines[0]] + [line for line in lines[1:] if not _LINK_LINE.match(line.rstrip("\r"))]
    head = body[:span[0]].rstrip("\n")
    joint = "\n" if head.rsplit("\n", 1)[-1].startswith("- ") else "\n\n"      # 목록 끝이면 그 목록을 잇는다
    return _rebuild(head + joint + "\n".join(lifted), kept), [{"action": "lift", "old": line} for line in lifted]


def _in_root(external: roots.Roots, alias: str, rel: str) -> bool:
    try:
        return external.file(alias, rel) is not None
    except (OSError, ValueError):      # 해제됐거나 갈린 별칭, 루트 안에 없는 파일
        return False


def _in_vault(ctx: _Ctx, rel: str) -> bool:
    """그 경로가 vault에 있는가 — 노드로 해석되거나 그 자리에 무엇이든 있으면 있는 것이다."""
    p = core.resolve_in_root(ctx.vault, rel)
    return ctx.idx.resolve(rel)[0] == "node" or (p is not None and p.exists())


def _coordinate(ctx: _Ctx, token: str) -> str | None:
    """backtick 안의 표기가 가리키는 좌표 — 그대로 해석되면 그대로, vault에 없는 경로가 이 기기에 놓인
    외부 루트 **하나에만** 있으면 그 별칭 좌표. 해석되지 않으면 None이다. 이름은 좌표가 아니다."""
    if evidence.kind(token) == "name":
        return None
    if evidence.check(ctx.vault, token, ctx.idx, ctx.records, ctx.external) is None:
        return token
    rel = token.split("#", 1)[0].strip()
    # 외부 루트는 그 경로가 vault에 **없을 때만** 찾는다. vault에 있는 파일의 없는 제목이나 노드를 가리키는
    # 좌표는 그 까닭대로 위반으로 남는다 — 같은 경로의 다른 문서로 바꿔 이으면 끊긴 출처가 고쳐진 것처럼 보인다.
    if evidence.kind(token) != "path" or _in_vault(ctx, rel):
        return None
    found = [alias for alias in sorted(ctx.external.decl) if _in_root(ctx.external, alias, rel)]
    coord = f"{found[0]}:{token}" if len(found) == 1 else None
    if coord and evidence.check(ctx.vault, coord, ctx.idx, ctx.records, ctx.external) is None:
        return coord
    return None


def _normal_lines(ctx: _Ctx, line: str) -> list[str] | None:
    """근거로 설 수 없는 줄을 바로 적은 줄들 — 좌표마다 한 줄. 기계로 바로잡을 수 없으면 None이다."""
    m = _LOOSE.match(line)
    if not m:
        return None
    day, middle, stance, text = m.groups()
    if stance not in topology.OBSERVATION_SIGN:      # 셋 밖의 입장 낱말은 내용 앞에 남기고 0으로 드는 입장으로 적는다
        stance, text = NEUTRAL, f"{stance}: {text}"
    coords, rest = [], middle
    for token in _TICK.findall(middle):
        coord = _coordinate(ctx, token)
        if coord and coord not in coords:
            coords.append(coord)
            rest = rest.replace(f"`{token}`", "", 1)
    if not coords:
        return None
    rest = re.sub(r"\s+,", ",", " ".join(rest.split())).strip(" ,·")       # 좌표 칸에 있던 나머지 글
    new = [f"- {day} · `{coord}` · {stance} — {text}" + (f" ({rest})" if rest else "") for coord in coords]
    clean = all(evidence.LINE.match(n) for n in new) and not any(
        evidence.check_date(ctx.vault, day, coord, ctx.records) for coord in coords)
    return new if clean and new != [line] else None


def _normalize(ctx: _Ctx, body: str) -> tuple[str, list[dict]]:
    span = rechecks.evidence_span(body)
    if span is None:
        return body, []
    lines = body[span[0]:].split("\n")
    out, actions = [lines[0]], []
    for raw_line in lines[1:]:
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line
        new = _normal_lines(ctx, line) if line.strip() and _problem(ctx, line) else None
        if new is None:
            out.append(raw_line)
        else:
            out.extend(n + cr for n in new)
            actions.append({"action": "normalize", "old": line, "new": new})
    # 관측 절만 바뀐다 — 그 앞의 바이트(관련 상태)는 그대로다
    return (body[:span[0]] + "\n".join(out) if actions else body), actions


def _problem(ctx: _Ctx, line: str) -> str | None:
    """관측 줄이 근거로 설 수 없는 까닭 — 꼴이 다르거나 좌표가 해석되지 않는다. 날짜만 어긋난 줄은 아니다."""
    m = evidence.LINE.match(line)
    if not m:
        return MALFORMED
    return evidence.check(ctx.vault, m.group(2), ctx.idx, ctx.records, ctx.external)


def _outside(ctx: _Ctx, body: str) -> int:
    """vault에도 선언된 외부 루트에도 없는 경로를 좌표 칸에 적은 줄의 수 — 그 저장소를 외부 루트로 선언하면
    바로잡기가 별칭 좌표로 고친다. 선언과 위치는 사용자만 적는다(`osk roots`)."""
    n = 0
    for line, _m in evidence.scan(body):
        loose = _LOOSE.match(line) if _problem(ctx, line) else None
        tokens = _TICK.findall(loose.group(2)) if loose else []
        n += any(evidence.kind(t) == "path" and not _in_vault(ctx, t.split("#", 1)[0].strip())
                 and _coordinate(ctx, t) is None for t in tokens)
    return n


def _unsourced(head: str, lines: list[str]) -> str:
    """본문 끝의 `## 출처 미확인 관측` 절에 줄을 잇는다 — 없으면 연다."""
    heads = _headings(head)
    if heads and heads[-1][1:] == (2, UNSOURCED):
        return head.rstrip("\n") + "\n" + "\n".join(lines)
    return head.rstrip("\n") + f"\n\n## {UNSOURCED}\n\n{UNSOURCED_NOTE}\n\n" + "\n".join(lines)


def _demote(ctx: _Ctx, body: str) -> tuple[str, list[dict]]:
    span = rechecks.evidence_span(body)
    if span is None or not body[:span[0]].strip():
        return body, []
    lines = body[span[0]:].split("\n")
    kept, gone, actions = [lines[0]], [], []
    for raw_line in lines[1:]:
        line = raw_line.rstrip("\r")
        why = _problem(ctx, line) if line.strip() else None
        if why is None:
            kept.append(raw_line)
        else:
            gone.append(line)
            actions.append({"action": "demote", "old": line, "reason": why})
    if not gone:
        return body, []
    return _rebuild(_unsourced(body[:span[0]], gone), kept), actions


def _repaired(ctx: _Ctx, body: str, demote: bool) -> tuple[str, list[dict]]:
    body, actions = _merge_strays(body)
    body, done = _lift_links(body)
    actions += done
    body, done = _normalize(ctx, body)
    actions += done
    if demote:
        body, done = _demote(ctx, body)
        actions += done
    return body, actions


def _errors(ctx: _Ctx, body: str) -> list[str]:
    """검증기가 이 본문의 관측 절에서 잡는 위반 — `derived-from`의 잔재는 이행(`--migrate`)의 일이라 뺀다."""
    return validate.evidence_errors(ctx.vault, body, None, ctx.idx, ctx.records, ctx.external)


def _unsafe(path: Path, old: bytes, new: bytes, errs: list[str], left: list[str]) -> str | None:
    """고친 바이트를 쓰면 안 되는 까닭 — 없으면 None."""
    if len(left) > len(errs):
        return "수리한 뒤 위반이 늘어난다"
    try:
        broke = set(contract.validate(contract.parse_bytes(path, new))) - set(
            contract.validate(contract.parse_bytes(path, old)))
    except ValueError as e:
        return f"수리한 본문이 노드로 읽히지 않는다: {e}"
    return f"수리한 노드가 계약을 어긴다: {sorted(broke)[0]}" if broke else None


def _item(ctx: _Ctx, path: Path, demote: bool) -> dict | None:
    try:
        data = path.read_bytes()
        off = contract.body_offset(data)
        body = data[off:].decode("utf-8")
        node_id = contract.parse_bytes(path, data).id
    except (OSError, ValueError):      # UnicodeDecodeError는 ValueError다
        return None
    errs = _errors(ctx, body)
    if not errs:
        return None
    new_body, actions = _repaired(ctx, body, demote)
    item = {"path": posix_rel(path, ctx.vault.root), "id": node_id, "before": sha256_bytes(data),
            "new": None, "actions": actions, "remaining": _errors(ctx, new_body),
            "outside": _outside(ctx, new_body)}
    if new_body != body:
        new = data[:off] + new_body.encode("utf-8")
        why = _unsafe(path, data, new, errs, item["remaining"])
        item.update({"reason": why, "remaining": errs} if why else {"new": new})
    return item


def plan(vault: Vault, demote: bool = False) -> list[dict]:
    """관측 절에 위반이 있는 노드마다 고칠 것(`actions`)과 고친 뒤에도 남는 위반(`remaining`). `new`는
    고친 바이트이고, 고칠 것이 없거나 쓰면 안 되면 None이다(`reason`). 읽기만 한다."""
    idx = graph.Index(vault)
    ctx = _Ctx(vault, idx, raw.Records(vault), roots.Roots(vault))
    items = []
    for _name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        if item := _item(ctx, path, demote):
            items.append(item)
    return items


def counts(items: list[dict]) -> dict:
    """계획의 수 — 쓸 노드, 수리 종류마다의 수, 보류, 남는 위반과 그 노드."""
    done = Counter(a["action"] for it in items if it["new"] is not None for a in it["actions"])
    return {"nodes": sum(it["new"] is not None for it in items),
            **{name: done[name] for name in ACTIONS},
            "hold": sum(a["action"] == "hold" for it in items for a in it["actions"])
                    + sum(it["new"] is None and bool(it.get("reason")) for it in items),
            "remaining": sum(len(it["remaining"]) for it in items),
            "remaining_nodes": sum(bool(it["remaining"]) for it in items),
            "outside": sum(it["outside"] for it in items)}


def targets(items: list[dict]) -> list[list[str]]:
    """확인이 묶이는 대상 — 쓸 노드마다 [경로, 원본 해시, 고친 해시]. 좌표의 해석은 이 기기의 기록과 외부
    루트에 달렸으므로 보인 결과(고친 해시)까지 묶는다."""
    return [[it["path"], it["before"], sha256_bytes(it["new"])] for it in items if it["new"] is not None]


def manifest_lines(items: list[dict], day: str) -> list[str]:
    """전수 목록 — 노드마다 고칠 줄의 전후, 보류, 남는 위반. 계획을 보일 때와 적용할 때 같은 글이다."""
    c = counts(items)
    head = [f"# 관측 절 수리 — {day}", "",
            f"규칙 `{RULE}`. 글은 버리지 않는다 — 줄을 옮기거나 좌표 칸을 바로 적을 뿐이다. frontmatter와 "
            "수정시간은 그대로다.", "",
            f"## 대상 — 노드 {c['nodes']}개 · " + " · ".join(f"{LABEL[a]} {c[a]}" for a in ACTIONS)
            + f" · 보류 {c['hold']} · 남는 위반 {c['remaining']}건", ""]
    for it in items:
        head.append(f"### `{it['path']}`" + (f" — 쓰지 않는다: {it['reason']}" if it.get("reason") else ""))
        for a in it["actions"]:
            head.append(f"- {LABEL[a['action']]}: {a['old']}" + (f" — {a['reason']}" if a.get("reason") else ""))
            head.extend(f"  - → {new}" for new in a.get("new", []))
        head.extend(f"- 남는 위반: {e}" for e in it["remaining"])
        head.append("")
    return head


def _confirmed(planned: list[list[str]], expect) -> None:
    """잠금 안에서 다시 세운 계획이 확인받은 대상(`targets`) 안에 있어야 쓴다 — 확인 뒤 노드나 좌표의
    해석이 바뀌었으면 아무것도 쓰기 전에 새 확인을 받는다. 대상이 줄어든 것은 받는다."""
    if expect is None:
        return
    ok = {tuple(e) for e in expect}
    extra = sorted(t[0] for t in planned if tuple(t) not in ok)
    if extra:
        raise RuntimeError("확인받지 않았거나 확인 뒤 바뀐 노드가 수리 계획에 들었다 — 쓰지 않았다. "
                           "`osk doctor --repair`로 새 확인을 받는다: " + ", ".join(extra))


def _fresh(directory: Path, stem: str) -> Path:
    path, k = directory / f"{stem}.md", 1
    while path.exists():
        k += 1
        path = directory / f"{stem}-{k}.md"
    return path


def _carry_receipts(vault: Vault, it: dict, after: str) -> None:
    """고친 노드를 로컬 증류 저널에 이어 적는다. 영수증은 증류가 더한 단위(목록은 항목 하나씩)의 해시를
    재므로, 바로잡은 줄은 옛 줄의 해시를 새 줄의 것으로 옮겨야 미ACK 영수증이 깨지지 않는다 — 한 줄이 여러
    줄이 되면 그 첫 줄이 옛 줄을 잇는다. 옮기기만 한 줄(합치기·올리기·내리기)은 글이 같아 해시도 같다.
    파일 전체의 해시(대상·출처·허브)는 수리 종류와 무관하게 잇는다."""
    pairs = [(a["old"], a["new"][0]) for a in it["actions"] if a["action"] == "normalize"]
    distillation_store.carry_date_fix(vault, it["id"], it["before"], after, pairs)
    distillation_store.carry_hash_change(vault, it["id"], it["before"], after)


def apply(vault: Vault, expect=None, demote: bool = False) -> dict:
    """계획대로 고친다. 전수 목록과 노드마다의 이행 기록을 먼저 남기고 쓴다(Mechanism §5 1·3항). 본문이
    바뀐 노드의 재검토·증류 기록을 새 상태로 이어 적는다. `expect`는 확인받은 대상이다(`targets`)."""
    with core.mutation_lock(vault):
        items = plan(vault, demote)
        todo = [it for it in items if it["new"] is not None]
        _confirmed(targets(items), expect)
        day = core.now_kst()[:10]
        manifest = _fresh(em.events_path(vault).parent, f"evidence-repair-{day}")
        head = manifest_lines(items, day)
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        rewritten = {}
        for it in todo:
            path = vault.root / it["path"]
            old = path.read_bytes()
            if sha256_bytes(old) != it["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {it['path']}")
            after = sha256_bytes(it["new"])
            done = Counter(a["action"] for a in it["actions"])
            core.ledger_append(em.events_path(vault), {
                "kind": "transform", "source": it["path"], "dest": it["path"], "before": it["before"],
                "after": after, "rule": RULE,
                "note": " · ".join(f"{LABEL[a]} {done[a]}" for a in ACTIONS if done[a])})
            core.atomic_write(path, it["new"])
            _carry_receipts(vault, it, after)
            rewritten[it["id"]] = (old, it["new"])
        carried = rechecks.carry_mechanical_edits(vault, graph.Index(vault), rewritten)
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        close = ["## 결과", "", f"- 쓴 노드 {len(todo)}개 · 이어 적은 재검토 기록 {carried}행",
                 "- 보호영역: " + (", ".join(regions) + " — 사용자 승인(`osk approve`)이 필요하다"
                                  if regions else "없음"), ""]
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, **counts(items), "rechecks_carried": carried, "protected_regions": regions,
            "manifest": posix_rel(manifest, vault.root),
            "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}
