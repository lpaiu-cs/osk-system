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
3. 바로잡기(`normalize`) — 날짜와 내용은 갖췄는데 좌표 칸에 다른 글이 섞였거나 여러 줄로 깨진 줄.
   backtick 안의 표기가 좌표로 해석되면 2칸 공식 형식으로 줄을 다시 적고, 칸에 있던 나머지 글은 내용
   끝의 괄호로 옮긴다. vault에 없는 경로가 선언된 외부 루트 하나에만 있으면 별칭 좌표로 적는다. 손상
   줄에 `지지` 외의 입장 낱말(`조건`·`반례`·비표준)이 있었으면 내용 머리에 `<낱말>: ` 접두로 의미를
   보존한다. 관측 줄에 이어 적은 행은 그 줄의 내용 끝에 잇는다.
4. 내리기(`demote`, 고를 때만) — 그러고도 남은 위반을 본문의 `## 출처 미확인 관측` 절로 옮긴다. 글은
   그대로 남고 근거에서만 빠진다. 출처를 찾을 길이 없는 줄에도 수리가 끝나게 하는 마지막 길이다. 줄이
   남지 않은 관측 절도 제목은 둔다.

관측 절은 **단위**로 다룬다 — 증류의 영수증이 재는 단위(`prose.segment_texts`)와 같은 경계다. 목록 항목은
뒤따르는 행과 한 단위이고, 옮길 때는 단위째 옮기며 놓는 자리에서도 제 단위로 남게 뗀다. 단위가 달라지는
수리(바로잡기)는 옛 단위를 잇는 새 단위 **전부**를 저널에 이어 적는다. 무엇이 이었는지 모르는 단위가
사라지는 수리는 쓰지 않는다. 다른 노드가 제목으로 가리킨 범위가 달라지는 수리도 쓰지 않는다 — 제목
이행(`evidence_migration.heading_plan`)과 같은 규칙이다.

출처를 찾아야 하는 줄(대화를 다시 인용하거나 URL을 확인해야 하는 줄)은 여기서 고치지 않고 남은 것으로
보고한다. 남는 것마다 무엇을 기다리는지는 모양만으로 가른다(`rest`의 `kind`) — 이름으로 댄 대화, vault에
없는 인용 기록, 어디에도 없는 경로, 어긋난 날짜, 가운데 남은 절, 그 밖. 줄마다 할 일은 그 종류를 받아
`evidence_orders`가 지시서로 낸다. 날짜만 어긋난 줄과 유효한 구형 3칸 줄은 수리 대상에서 제외하며
`doctor --migrate`가 전담한다.

쓰기는 이행과 같은 규율이다(`evidence_migration`): 잠금 안에서 계획을 다시 세워 확인받은 대상과 견주고,
전수 목록과 대상별 전후를 `_ledger/migration/`에 먼저 남긴다. frontmatter와 수정시간은 그대로다. 본문이
바뀐 노드의 재검토·증류 기록은 새 상태로 이어 적는다 — 주장은 그대로이므로 재검토 후보가 생기면 안 된다.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from . import (approvals, contract, core, distillation_store, evidence, evidence_migration as em, graph, migration_ledger as ml,
               harness as adapters, node_checks, nodefile, prose, raw, rechecks, roots)
from .core import posix_rel, sha256_bytes
from .vault import Vault

RULE = "Observation section repair (Constitution Art. 8(6) · Bylaws §1(5))"
UNSOURCED = "Unverified observations"
UNSOURCED_NOTE = ("These lines were moved from the observation section because their sources could not be "
                  "verified. Once you find a source, rewrite the line in the required format there and "
                  "remove it here.")
STRAY_PROSE = "A non-final observation section contains other text. A person must identify the observation lines."
MALFORMED = "Malformed observation line"
SPLIT = ("Repair would split a unit preserved during distillation. The original grouping cannot be inferred "
         "automatically.")
LOST = ("Repair would remove a valid evidence line from the observation section. The moved text changes the "
        "section boundaries (for example, an unclosed code block). Fix that text manually first.")
ACTIONS = ("merge", "lift", "normalize", "demote")
LABEL = {"merge": "Merge observation sections", "lift": "Move link lines to the body", "normalize": "Correct lines",
         "demote": "Move to Unverified observations", "hold": "Deferred"}

_ATX = re.compile(r"^ {0,3}(#{1,2})(?:[ \t]+(.*?))?[ \t]*$")
_LINK_LINE = re.compile(r"^- \[\[[^\[\]]+\]\][ \t]*$")
_LOOSE_HEAD = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · (.+)$")
_STANCE_TAIL = re.compile(r"^(.+) · ([^\s`]+)$")
_TICK = re.compile(r"`([^`]+)`")
# 줄이 이름으로 댄 대화 — 원본 턴의 좌표(`raw.native_ref`)이거나 훅이 보이는 `<하네스>/<대화 ID>`다. 뒤쪽은
# 경로와 모양이 겹치므로 더 이어지는 경로(`/`·확장자)는 받지 않는다.
_NATIVE = re.compile(r"native:(?P<harness>[a-z]+):(?P<sid>[A-Za-z0-9_.-]+):(?P<turn>[^\s`]+)")
_NAMED = re.compile(r"(?<![\w./-])(?P<harness>" + "|".join(map(re.escape, adapters.NAMES))
                    + r")/(?P<sid>[A-Za-z0-9_-]{8,160})(?![\w./-])")


class _Ctx(NamedTuple):
    """좌표와 참조를 해석할 때 드는 것 — 노드마다 다시 짓지 않는다."""
    vault: Vault
    idx: graph.Index
    records: raw.Records
    external: roots.Roots
    cited: dict            # 노드 id → 다른 노드가 제목으로 가리킨 제목들(`em.cited_headings`)


def _headings(body: str) -> list[tuple[int, int, str]]:
    """컨테이너 밖 `#`·`##` 제목의 (자리, 수준, 글) — 관측 절의 경계를 정하는 제목이다(`rechecks.evidence_span`)."""
    out = []
    for off, line, content, code, _cont in contract.md_lines(body):
        m = None if code or content != line.rstrip("\r").expandtabs(4) else _ATX.match(content)
        if m:
            out.append((off, len(m.group(1)), re.sub(r"(?:^|[ \t]+)#+$", "", m.group(2) or "").strip()))
    return out


def _section(body: str) -> tuple[str, str, list[str]] | None:
    """(관측 절 앞의 본문, 관측 절의 제목 행, 그 뒤의 행들) — 노드 끝에 관측 절이 없으면 None."""
    span = rechecks.evidence_span(body)
    if span is None:
        return None
    lines = body[span[0]:].split("\n")
    return body[:span[0]], lines[0], lines[1:]


def _groups(lines: list[str]) -> list[list[str]]:
    """행들을 증류가 재는 단위로 묶는다 — 경계는 `prose.segment_texts`와 같다. 목록 항목은 다음 항목·제목·빈
    행 전까지의 행과 한 단위이고, 제목과 빈 행은 홀로 한 묶음이다."""
    out: list[list[str]] = []
    for raw_line in lines:
        line, prev = raw_line.rstrip("\r"), out[-1][0].rstrip("\r") if out else ""
        if (prev.strip() and line.strip() and not prose.is_item(line) and not prose.is_heading(line)
                and not prose.is_heading(prev)):
            out[-1].append(raw_line)
        else:
            out.append([raw_line])
    return out


def _text(group: list[str]) -> str:
    """묶음의 단위 글 — `prose.segment_texts`가 재는 그 글이다."""
    return "\n".join(line.rstrip("\r") for line in group).strip()


def _spaced(groups: list[list[str]], prev: str) -> list[str]:
    """단위들을 놓을 행 — 목록 항목은 앞 행에 바로 잇고, 그 밖의 단위는 빈 행으로 뗀다. 떼지 않으면 앞
    항목에 이어진 행으로 읽혀 두 단위가 하나가 된다. `prev`는 놓을 자리 바로 앞의 행이다."""
    lines = []
    for group in groups:
        if prev.strip() and not prose.is_item(group[0]):
            lines.append("")
        lines.extend(line.rstrip("\r") for line in group)
        prev = group[-1]
    return lines


def _tidy(lines: list[str]) -> list[str]:
    """절의 행 — 제목 뒤 빈 행 하나, 이어진 빈 행은 하나로, 끝의 빈 행은 없이. 빈 행을 줄일 뿐 없애지는
    않으므로 단위의 경계는 그대로다."""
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
    """줄들을 노드 끝 관측 절의 맨 앞에 넣는다 — 앞 절의 줄이 먼저 적힌 것이다. 절이 없으면 끝에 연다.
    뒤따르는 행이 항목이 아니면 빈 행으로 뗀다 — 떼지 않으면 넣은 마지막 줄에 이어진 행이 된다."""
    span = rechecks.evidence_span(body)
    if span is None:
        return body.rstrip("\n") + f"\n\n# {rechecks.OBSERVATION}\n\n" + "\n".join(lines) + "\n"
    head_line, _, rest = body[span[0]:].partition("\n")
    rest = rest.lstrip("\n")
    gap = "\n" if not rest or prose.is_item(rest.split("\n", 1)[0]) else "\n\n"
    return body[:span[0]] + head_line + "\n\n" + "\n".join(lines) + gap + rest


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
    parts = _section(body)
    if parts is None or not parts[0].strip():
        return body, []
    head, head_line, lines = parts
    kept, lifted = [head_line], []
    for group in _groups(lines):       # 이어진 행이 딸린 링크 항목은 한 단위다 — 첫 줄만 올리면 단위가 갈린다
        if len(group) == 1 and _LINK_LINE.match(group[0].rstrip("\r")):
            lifted.append(group[0].rstrip("\r"))
        else:
            kept.extend(group)
    if not lifted:
        return body, []
    head = head.rstrip("\n")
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


def _split_em_dash(rest: str) -> tuple[str, str] | None:
    """백틱 바깥의 첫 ` — ` 경계로 `(좌표·입장 영역, 내용)`을 가른다. 닫히지 않은 백틱은 거부한다."""
    in_tick = False
    for i, ch in enumerate(rest):
        if ch == "`":
            in_tick = not in_tick
        elif not in_tick and rest.startswith(" — ", i):
            left, right = rest[:i], rest[i + 3:]
            return (left, right) if left and right and not right[0].isspace() else None
    return None


def _parse_loose(line: str) -> tuple[str, str, str | None, str] | None:
    if m := evidence.PARSE_LINE.match(line):
        return m.group(1), f"`{m.group(2)}`", m.group(3), m.group(4)
    head = _LOOSE_HEAD.match(line)
    if not head:
        return None
    parts = _split_em_dash(head.group(2))
    if not parts:
        return None
    left, text = parts
    if (sm := _STANCE_TAIL.match(left)) and "`" in sm.group(1):
        return head.group(1), sm.group(1), sm.group(2), text
    return head.group(1), left, None, text


def _problem(ctx: _Ctx, line: str) -> str | None:
    """관측 줄이 근거로 설 수 없는 까닭 — 꼴이 다르거나 좌표가 해석되지 않는다. 날짜만 어긋난 줄은 아니다.
    유효한 구형 3칸 줄은 수리 대상에서 제외해 그대로 둔다(#491)."""
    m = evidence.PARSE_LINE.match(line)
    if not m:
        return MALFORMED
    return evidence.check(ctx.vault, m.group(2), ctx.idx, ctx.records, ctx.external)


def _normal_lines(ctx: _Ctx, line: str) -> list[str] | None:
    """근거로 설 수 없는 손상 줄을 2칸 공식 형식으로 바로 적은 줄들 — 좌표마다 한 줄.
    기계로 바로잡을 수 없으면 None이다. 손상 줄에 `지지` 외의 입장 낱말(`조건`·`반례`·비표준)이
    있었으면 내용 머리에 `<낱말>: ` 접두로 의미를 보존한다(#491)."""
    parsed = _parse_loose(line)
    if not parsed:
        return None
    day, middle, stance, text = parsed
    text = evidence.to_two_col_text(stance, text)
    coords, rest = [], middle
    for token in _TICK.findall(middle):
        coord = _coordinate(ctx, token)
        if coord and coord not in coords:
            coords.append(coord)
            rest = rest.replace(f"`{token}`", "", 1)
    if not coords:
        return None
    rest = re.sub(r"\s+,", ",", " ".join(rest.split())).strip(" ,·")       # 좌표 칸에 있던 나머지 글
    new = [f"- {day} · `{coord}` — {text}" + (f" ({rest})" if rest else "") for coord in coords]
    clean = all(evidence.LINE.match(n) for n in new) and not any(
        evidence.check_date(ctx.vault, day, coord, ctx.records) for coord in coords)
    return new if clean else None


def _fixed(ctx: _Ctx, group: list[str]) -> list[str] | None:
    """한 단위를 바로 적은 줄들 — 고칠 것이 없거나 기계로 고칠 수 없으면 None이다. 관측 줄에 이어 적은 행은
    그 줄의 내용 끝에 잇는다: 관측 절에서는 줄 하나가 근거 하나다(시행령 §1 5항).
    유효한 한 줄 구형 3칸 줄은 그대로 두되, 여러 줄로 깨져 다시 쓰는 줄은 2칸 공식 형식으로 직렬화한다(#491)."""
    first = group[0].rstrip("\r")
    if not first.startswith("- "):
        return None
    line = " ".join([first.rstrip(), *(more.strip() for more in group[1:])])
    if len(group) == 1 and _problem(ctx, line) is None:
        return None
    if len(group) > 1 and evidence.LINE_2COL.match(line) and _problem(ctx, line) is None:
        return [line]
    return _normal_lines(ctx, line)


def _normalize(ctx: _Ctx, body: str) -> tuple[str, list[dict]]:
    parts = _section(body)
    if parts is None:
        return body, []
    head, head_line, lines = parts
    out, actions = [head_line], []
    for group in _groups(lines):
        new = _fixed(ctx, group) if group[0].strip() else None
        if new is None:
            out.extend(group)
        else:
            cr = "\r" if group[0].endswith("\r") else ""
            out.extend(n + cr for n in new)
            actions.append({"action": "normalize", "old": _text(group), "new": new})
    # 관측 절만 바뀐다 — 그 앞의 바이트(관련 상태)는 그대로다
    return (head + "\n".join(out) if actions else body), actions


def _outside_paths(ctx: _Ctx, line: str) -> list[str]:
    """좌표 칸에 적힌, vault에도 이 기기에 놓인 외부 루트에도 없는 경로 — 그 저장소를 외부 루트로 올리면
    바로잡기가 별칭 좌표로 고친다. 선언과 위치는 사용자만 적는다(`osk roots`)."""
    parsed = _parse_loose(line)
    return [t for t in (_TICK.findall(parsed[1]) if parsed else [])
            if evidence.kind(t) == "path" and not _in_vault(ctx, t.split("#", 1)[0].strip())
            and _coordinate(ctx, t) is None]


def _why(ctx: _Ctx, group: list[str]) -> str | None:
    """단위가 근거로 설 수 없는 까닭 — 관측 절에 설 수 있는 단위는 근거로 서는 한 줄뿐이다."""
    if not group[0].strip():
        return None
    return MALFORMED if len(group) > 1 else _problem(ctx, group[0].rstrip("\r"))


def _kind(ctx: _Ctx, line: str, one_row: bool) -> dict:
    """근거로 설 수 없는 단위가 무엇을 기다리는가 — 모양만으로 가른다. 이 기기에서 찾을 수 있는 것(대화의
    원본, 그 날짜의 턴)은 지시서가 채운다(`evidence_orders`). `line`은 단위의 행을 이은 것이다. 여러 행인
    단위는 첫 행의 좌표가 멀쩡해도 꼴이 틀린 것이므로 없는 인용 기록으로 가르지 않는다."""
    if m := _NATIVE.search(line):
        return {"kind": "conversation", "conversation": f"{m['harness']}/{m['sid']}",
                "turn": m["turn"].rstrip(".,;:)")}
    if m := _NAMED.search(line):
        return {"kind": "conversation", "conversation": f"{m['harness']}/{m['sid']}"}
    fit = evidence.PARSE_LINE.match(line) if one_row else None
    if fit and evidence.kind(fit.group(2)) == "round":
        return {"kind": "record"}
    paths = _outside_paths(ctx, line)
    return {"kind": "outside", "paths": paths} if paths else {"kind": "rewrite"}


def _rest(ctx: _Ctx, body: str) -> list[dict]:
    """이 본문에 남는 위반마다 글(`line`)·까닭(`problem`)·기다리는 것(`kind`). 검증기가 세는 것을 증류의
    단위로 묶은 것이다 — 여러 행인 단위는 하나로, 가운데 남은 관측 절은 절마다 하나로 싣는다."""
    out = [{"kind": "section", "line": body[off:end].split("\n", 1)[0].rstrip("\r"), "problem": em.NOT_AT_END}
           for off, end in _stray_sections(body)]
    parts = _section(body)
    for group in _groups(parts[2]) if parts else []:
        line = " ".join(row.strip() for row in group)
        fit = evidence.PARSE_LINE.match(line) if len(group) == 1 else None
        why, late = _why(ctx, group), None
        if fit and why is None:
            late = evidence.check_date(ctx.vault, fit.group(1), fit.group(2), ctx.records)
        if why or late:
            out.append({"line": _text(group), "problem": why or late,
                        **({"kind": "date"} if late else _kind(ctx, line, len(group) == 1))})
    return out


def _unsourced(head: str, groups: list[list[str]]) -> str:
    """본문 끝의 출처 미확인 절(두 언어)에 단위들을 잇는다. 없으면 영어로 연다."""
    heads = _headings(head)
    head = head.rstrip("\n")
    if heads and heads[-1][1:] in ((2, UNSOURCED), (2, "출처 미확인 관측")):
        return head + "\n" + "\n".join(_spaced(groups, head.rsplit("\n", 1)[-1]))
    return head + f"\n\n## {UNSOURCED}\n\n{UNSOURCED_NOTE}\n\n" + "\n".join(_spaced(groups, ""))


def _demote(ctx: _Ctx, body: str) -> tuple[str, list[dict]]:
    parts = _section(body)
    if parts is None or not parts[0].strip():
        return body, []
    head, head_line, lines = parts
    kept, gone, actions = [head_line], [], []
    for group in _groups(lines):
        why = _why(ctx, group)      # 근거로 설 수 없는 단위는 딸린 행까지 단위째 내린다
        if why is None:
            kept.extend(group)
        else:
            gone.append(group)
            actions.append({"action": "demote", "old": _text(group), "reason": why})
    if not gone:
        return body, []
    return _rebuild(_unsourced(head, gone), kept), actions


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
    return [v.text for v in evidence.violations(ctx.vault, body, ctx.idx, ctx.records, ctx.external)]


def _unit_map(old_body: str, new_body: str, actions: list[dict]) -> dict[str, list[str]] | None:
    """증류가 재는 단위 가운데 수리로 사라지는 것 → 그것을 잇는 단위들. 옮기기만 한 단위는 글이 같아 여기
    없다. 바로잡은 단위는 고친 줄 **전부**가 잇고, 걷은 관측 절 제목은 노드 끝 관측 절의 제목이 잇는다.
    무엇이 이었는지 모르는 단위가 사라지면 None이다 — 그 수리는 쓰지 않는다."""
    rewritten = {a["old"]: a["new"] for a in actions if a["action"] == "normalize"}
    after, end = set(prose.segment_texts(new_body)), _section(new_body)
    title = prose.segment_texts(end[1])[0] if end else None
    out: dict[str, list[str]] = {}
    for unit in prose.segment_texts(old_body):
        if unit in after:
            continue
        if unit in rewritten:
            out[unit] = rewritten[unit]
        elif title and (1, unit) in rechecks.SECTION_HEADS:
            out[unit] = [title]
        else:
            return None
    return out


def _lost(old_body: str, new_body: str, actions: list[dict]) -> bool:
    """수리 뒤에 근거로 서야 할 줄이 고친 본문에서는 근거 줄로 읽히지 않는가. 서야 할 줄은 셋이다 — 수리가
    손대지 않은 근거 줄, 합쳐서 끝의 절로 옮긴 줄, 바로잡아 새로 적은 줄. 바로잡거나 내린 단위의 옛 행은
    일부러 없앤 것이라 뺀다. 옮긴 글이 Markdown 구획을 연 채로 끝나면(닫히지 않은 코드 펜스) 그 뒤의 관측
    절이 통째로 코드가 된다 — 검증기에는 위반이 없어진 것으로 보이고, 근거는 좌표와 중심성에서 조용히
    빠진다. 단위의 글만 견주는 `_unit_map`은 이것을 못 본다."""
    def rows(names: tuple, side: str) -> Counter:
        return Counter(row for a in actions if a["action"] in names
                       for row in (a[side].split("\n") if side == "old" else a["new"]) if evidence.PARSE_LINE.match(row))
    stood = Counter(m.group(0) for m in evidence.lines(old_body)) + rows(("merge",), "new")
    due = stood - rows(("normalize", "demote"), "old") + rows(("normalize",), "new")
    return bool(due - Counter(m.group(0) for m in evidence.lines(new_body)))


def _unsafe(ctx: _Ctx, path: Path, node_id: str, old: bytes, new: bytes, grew: bool) -> str | None:
    """고친 바이트를 쓰면 안 되는 까닭 — 없으면 None."""
    if grew:
        return "Repair would increase the violation count"
    def errors(data: bytes) -> set:      # 쓰기 경로가 노드 하나에 하는 판정 — 계약과 나가는 참조의 위상
        node = contract.parse_bytes(path, data)
        return set(node_checks.node_errors(ctx.vault, path, node, node.body, ctx.idx))
    try:
        broke = errors(new) - errors(old)
    except ValueError as e:
        return f"The repaired body cannot be parsed as a node: {e}"
    if broke:       # 줄을 바로 적으면 그 좌표가 참조로 서고, 그 참조가 다른 규칙을 어길 수 있다(Domain의 인용 기록 등)
        return f"The repaired node violates a contract or reference topology rule: {sorted(broke)[0]}"
    moved = sorted(h for h in ctx.cited.get(node_id, ())
                   if rechecks.heading_range(old, h) != rechecks.heading_range(new, h))
    if moved:       # 제목 이행과 같은 규칙이다 — 확인을 받아도, 재검토 기록을 이어 적어도 끊긴 참조는 돌아오지 않는다
        return ("Referenced by heading (" + ", ".join(f"`#{h}`" for h in moved)
                + (") — Repair would change the section boundaries (citations would need rechecking and "
                   "links would lose their targets)"))
    return None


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
    left = _errors(ctx, new_body)
    item = {"path": posix_rel(path, ctx.vault.root), "id": node_id, "before": sha256_bytes(data), "new": None,
            "actions": actions, "remaining": left, "rest": [], "units": {}}
    if new_body != body:
        new, units = data[:off] + new_body.encode("utf-8"), _unit_map(body, new_body, actions)
        why = (SPLIT if units is None else LOST if _lost(body, new_body, actions)
               else _unsafe(ctx, path, node_id, data, new, len(left) > len(errs)))
        item.update({"reason": why, "remaining": errs} if why else {"new": new, "units": units})
    item["rest"] = _rest(ctx, body if item["new"] is None else new_body)      # 디스크에 남을 본문에서 잰다
    return item


def plan(vault: Vault, demote: bool = False) -> list[dict]:
    """관측 절에 위반이 있는 노드마다 고칠 것(`actions`)과 고친 뒤에도 남는 위반 — 검증기의 문구
    (`remaining`)와, 그것을 단위로 묶어 무엇을 기다리는지 가른 것(`rest`). `new`는 고친 바이트이고, 고칠
    것이 없거나 쓰면 안 되면 None이다(`reason`). 읽기만 한다."""
    idx = graph.Index(vault)
    ctx = _Ctx(vault, idx, raw.Records(vault), roots.Roots(vault), em.cited_headings(idx))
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
            "outside": sum(r["kind"] == "outside" for it in items for r in it["rest"])}


def targets(items: list[dict]) -> list[list[str]]:
    """확인이 묶이는 대상 — 쓸 노드마다 [경로, 원본 해시, 고친 해시]. 좌표의 해석은 이 기기의 기록과 외부
    루트에 달렸으므로 보인 결과(고친 해시)까지 묶는다."""
    return [[it["path"], it["before"], sha256_bytes(it["new"])] for it in items if it["new"] is not None]


def manifest_lines(items: list[dict], day: str) -> list[str]:
    """전수 목록 — 노드마다 고칠 단위의 전후, 보류, 남는 위반. 계획을 보일 때와 적용할 때 같은 글이다.
    여러 행인 단위는 행마다 들여 적는다."""
    c = counts(items)
    head = [f"# Observation section repair — {day}", "",
            f"Rule `{RULE}`. All text is preserved. Only line placement and the coordinate field may "
            "change. Frontmatter and modification time stay unchanged.", "",
            f"## Targets — nodes: {c['nodes']} · " + " · ".join(f"{LABEL[a]} {c[a]}" for a in ACTIONS)
            + f" · deferred: {c['hold']} · violations left: {c['remaining']}", ""]
    for it in items:
        head.append(f"### `{it['path']}`" + (f" — Write skipped: {it['reason']}" if it.get("reason") else ""))
        for a in it["actions"]:
            first, *more = a["old"].split("\n")
            head.append(f"- {LABEL[a['action']]}: {first}" + (f" — {a['reason']}" if a.get("reason") else ""))
            head.extend(f"  {line}" for line in more)
            head.extend(f"  - → {new}" for new in a.get("new", []))
        head.extend(f"- Remaining violation: {e}" for e in it["remaining"])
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
        raise RuntimeError("The repair plan includes nodes that were never confirmed or changed after "
                           "confirmation. Nothing was written. Run `osk doctor --repair` for a new "
                           "confirmation: " + ", ".join(extra))


def _carry_receipts(vault: Vault, it: dict, after: str) -> None:
    """고친 노드를 로컬 증류 저널에 이어 적는다. 영수증은 증류가 더한 단위의 해시를 재므로, 사라진 단위는
    그것을 잇는 단위 전부로 옮긴다(`_unit_map`) — 하나라도 빠지면 그 줄이 뒤에 지워져도 보존으로 남는다.
    파일 전체의 해시(대상·출처·허브)는 수리 종류와 무관하게 잇는다."""
    distillation_store.carry_units(vault, it["id"], it["before"], after, list(it["units"].items()))
    distillation_store.carry_hash_change(vault, it["id"], it["before"], after)


def apply(vault: Vault, expect=None, demote: bool = False) -> dict:
    """계획대로 고친다. 전수 목록과 노드마다의 이행 기록을 먼저 남기고 쓴다(Mechanism §5 1·3항). 본문이
    바뀐 노드의 재검토·증류 기록을 새 상태로 이어 적는다. `expect`는 확인받은 대상이다(`targets`)."""
    with nodefile.mutation(vault):
        items = plan(vault, demote)
        todo = [it for it in items if it["new"] is not None]
        _confirmed(targets(items), expect)
        day = core.now_kst()[:10]
        manifest = ml.fresh(vault, f"evidence-repair-{day}")
        head = manifest_lines(items, day)
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        rewritten = {}
        for it in todo:
            path = vault.root / it["path"]
            old = path.read_bytes()
            if sha256_bytes(old) != it["before"]:
                raise RuntimeError(f"Migration stopped — the node changed after the plan was created: {it['path']}")
            after = sha256_bytes(it["new"])
            done = Counter(a["action"] for a in it["actions"])
            core.ledger_append(em.events_path(vault), {
                "kind": "transform", "source": it["path"], "dest": it["path"], "before": it["before"],
                "after": after, "rule": RULE,
                "note": " · ".join(f"{LABEL[a]} {done[a]}" for a in ACTIONS if done[a])})
            core.atomic_write(path, it["new"], expect_hash=it["before"])
            _carry_receipts(vault, it, after)
            rewritten[it["id"]] = (old, it["new"])
        carried = rechecks.carry_mechanical_edits(vault, graph.Index(vault), rewritten)
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        close = ["## Results", "", f"- Nodes written: {len(todo)} · recheck records appended: {carried}",
                 "- Protected regions: " + (", ".join(regions) + " — user approval (`osk approve`) is required"
                                  if regions else "None"), ""]
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, **counts(items), "rechecks_carried": carried, "protected_regions": regions,
            "manifest": posix_rel(manifest, vault.root),
            "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}
