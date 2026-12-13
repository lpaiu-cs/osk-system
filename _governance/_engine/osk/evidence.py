"""osk.evidence — 근거 절의 줄과 좌표.

구현 근거: 헌법 제8조 6항(관측 절), 시행령 §1 5항(줄마다 날짜·좌표·보인 것),
Mechanism §8 9항(줄과 좌표의 형식)·§6-1 4항(검증기)·§9 8항(회상은 좌표로).

좌표는 대상에 따라 넷이다 — 인용 기록의 라운드, vault의 비노드 파일, 외부 루트의 파일, URL.
종류는 모양만으로 갈린다. 라운드는 기록 이름 해시의 앞자리로 줄여 쓰므로(`c38d8ef2#46`)
그 앞자리를 기록으로 되돌리는 색인이 있다(`raw.Records`). 대응표는 두지 않는다 — 기록 이름의 해시가
곧 정체이고, 자리·접두·확장자는 파일 목록에서 다시 계산된다.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import NamedTuple

from .core import posix_rel
from . import contract, graph, placement, raw, rechecks, roots
from .vault import Vault

STANCE_ALIASES = {"supports": "지지", "conditional": "조건", "counterexample": "반례"}
STANCES = tuple(STANCE_ALIASES.values())                            # 구형 3칸 관측 줄의 입장 낱말(읽기 호환용)
# 공식 2칸 관측 줄 — `- YYYY-MM-DD · `좌표` — 내용` (헌법 제8조 6항 · 시행령 §1 5항 · Mechanism §8 9항)
LINE_2COL = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · `([^`]+)` — (\S.*)$")
# 구형 3칸 관측 줄 — 읽기·이행·반려 호환용으로 해석하되, 신규 쓰기는 차단하고 v6.3 검증기는 즉시 FAIL로 잡는다(#491).
_STANCE = "(" + "|".join((*STANCES, *STANCE_ALIASES)) + ")"
LEGACY_3COL = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · `([^`]+)` · " + _STANCE + r" — (\S.*)$")
LEGACY_3COL_CHECK = "Legacy three-column observation lines"
LINE = LINE_2COL
# 읽기 호환 파서 — 신형 2칸과 구형 3칸을 모두 읽는다.
# 그룹 번호(1=날짜, 2=좌표, 3=구형 입장 또는 None, 4=내용).
PARSE_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · `([^`]+)`(?: · " + _STANCE + r")? — (\S.*)$")
URL = re.compile(r"^https?://\S+$")
# 해석은 되지만 자리가 틀린 줄 — 미해석 참조가 아니다
NODE_LINE = "Evidence line pointing to a node"
NOT_AT_END = "Observation section is not at the end of the node"


KINDS = ("section", "form", "node", "reference", "date")      # 관측 절 위반의 종류 — `violations`가 내는 전부다


class Violation(NamedTuple):
    """관측 절의 위반 하나. `kind`는 종류(`KINDS`), `text`는 보고할 문구, `key`는 그 위반의 정체다 — 쓰기
    앞뒤의 본문을 견줄 때 같은 위반이 그대로 남은 것인지 가른다."""
    kind: str
    text: str
    key: str


def scan(text: str, heads=rechecks.SECTION_HEADS, *, compat: bool = True) -> list[tuple[str, re.Match | None]]:
    """노드 끝 관측 절의 빈 줄이 아닌 줄마다 (줄, 매치 또는 None). 빈 줄 밖의 모든 줄이 근거 줄이다 —
    하위 목록·문단·다른 표지도 형식 위반이다(시행령 §1 5항). 기본(`compat=True`)은 신형 2칸과 구형 3칸을
    모두 읽고(`PARSE_LINE`), `compat=False`는 공식 2칸(`LINE`)만 받는다. `heads`는 절을 여는 제목이다
    (`rechecks.evidence_span`) — 이행만 옛 제목을 준다."""
    span = rechecks.evidence_span(text, heads)
    if span is None:
        return []
    rx = PARSE_LINE if compat else LINE
    out = []
    for line in text[span[0]:].split("\n")[1:]:
        line = line.rstrip("\r")
        if line.strip():
            out.append((line, rx.match(line)))
    return out


def lines(text: str, heads=rechecks.SECTION_HEADS) -> list[re.Match]:
    """노드 끝 관측 절에서 유효한 줄(신형 2칸·구형 3칸 읽기 호환, 시행령 §1 5항)."""
    return [m for _, m in scan(text, heads) if m]


def legacy_3col_lines(text: str, heads=rechecks.SECTION_HEADS) -> list[str]:
    """노드 끝 관측 절에 적힌 구형 3칸(`· 지지|조건|반례`) 줄 목록 — 신규 쓰기 차단과 이행·검증에 쓴다(#491)."""
    return [line for line, m in scan(text, heads) if m and m.group(3) is not None]


def to_two_col_text(stance: str | None, text: str) -> str:
    """구형 입장 낱말을 2칸 내용 평문으로 옮긴다(#491). `지지`는 떼고, 그 밖은 이미
    `<낱말>:`로 시작하지 않을 때만 `<낱말>: ` 접두를 붙인다."""
    if stance and stance not in ("지지", "supports") and not text.startswith(f"{stance}:"):
        return f"{stance}: {text}"
    return text


def convert_legacy_3col(line: str) -> tuple[str, str, bool] | None:
    """유효한 구형 3칸 관측 줄을 2칸 공식 형식으로 1:1 변환한다(#491 Step 4).
    `(새 줄, 원래 입장, 접두어 부착 여부)` — 3칸이 아니면 None."""
    m = LEGACY_3COL.match(line)
    if not m:
        return None
    day, coord, stance, text = m.group(1), m.group(2), m.group(3), m.group(4)
    new_text = to_two_col_text(stance, text)
    return f"- {day} · `{coord}` — {new_text}", stance, new_text != text


def malformed(text: str) -> list[str]:
    """노드 끝 관측 절에서 형식이 다른 줄."""
    return [line for line, m in scan(text) if m is None]


def coordinates(text: str, heads=rechecks.SECTION_HEADS) -> list[str]:
    """관측 절 줄의 좌표(신형 2칸·구형 3칸 읽기 호환)."""
    return [m[2] for m in lines(text, heads)]


def cited_rounds(vault: Vault, text: str, records: raw.Records | None = None,
                 heads=rechecks.SECTION_HEADS, *, compat: bool = True) -> set[str]:
    """근거 절의 줄이 가리키는 인용 라운드 — `raw.canonical_ref` 꼴. 해석되는 좌표만 담는다 —
    범위·복수 목록은 기록에 다 있을 때만 펴므로 펴는 수가 기록의 라운드 수를 넘지 않는다."""
    records = records or raw.Records(vault)
    out = set()
    coords = [m[2] for _, m in scan(text, heads, compat=compat) if m]
    for coord in coords:
        if kind(coord) != "round" or check(vault, coord, records=records) is not None:
            continue
        parsed = raw.parse_round_coord(coord)
        if parsed is None:
            continue
        p = records.file(parsed[0])
        expanded = raw.expand_round_coord(coord, records.rounds(p))
        if expanded is None:
            continue
        rel = posix_rel(p, vault.root)
        out |= {raw.canonical_ref(vault, f"{rel}#{n}", records) for n in expanded[1]}
    return out


def kind(coord: str) -> str:
    """좌표의 종류 — `round`·`path`·`external`·`url`, 그 밖은 `name`."""
    if URL.match(coord):
        return "url"
    if roots.split(coord):
        return "external"
    if placement.is_record_ref(coord) or "/" not in coord and raw.ROUND_SPEC.match(coord):
        return "round"
    return "path" if "/" in coord else "name"


def check(vault: Vault, coord: str, idx: "graph.Index | None" = None, records: raw.Records | None = None,
          external: "roots.Roots | None" = None) -> str | None:
    """좌표 하나를 해석한다(Mechanism §6-1 4항 (b)). 문제가 없으면 None, 있으면 보고할 문구.
    이 기기에 없는 외부 루트는 문제가 아니라 보류다 — `external.held`가 루트마다 모은다."""
    k = kind(coord)
    if k == "url":
        return None
    if k == "external":
        alias, rest = roots.split(coord)
        rel, _, heading = rest.partition("#")
        try:
            p = (external or roots.Roots(vault)).file(alias, rel.strip())
            if p and heading.strip() and rechecks.heading_range(p.read_bytes(), heading.strip()) is None:
                return f"Section heading not found: {coord}"
        except (OSError, ValueError) as e:
            return f"{e}: {coord}"
        return None
    if k == "round":
        parsed = raw.parse_round_coord(coord)
        if parsed is None:
            return (f"Round not found: {coord}" if raw.ROUND_SPEC.match(coord)
                    else f"Missing round number in record coordinate: {coord}")
        records = records or raw.Records(vault)
        try:
            p = records.file(parsed[0])
            have = records.rounds(p)
        except (OSError, ValueError) as e:     # WriteError는 ValueError다
            return (f"Ambiguous coordinate: {coord} matches multiple records" if e.args[:1] == ("Ambiguous coordinate",)
                    else f"Record not found: {coord}")
        if raw.expand_round_coord(coord, have) is None:
            return f"Round not found: {coord}"
        return None
    target = coord.split("#", 1)[0].strip()
    found = (idx or graph.Index(vault)).resolve(target)[0]
    if found == "node":
        return f"{NODE_LINE}: {coord} — move the node reference to derived-from"
    if k == "name":
        return f"Unknown coordinate: {coord}"
    from .core import resolve_in_root
    p = resolve_in_root(vault, target)
    if found != "nonnode" or p is None or not p.is_file():     # 색인은 디렉터리도 비노드로 본다
        return f"File not found: {coord}"
    heading = coord.partition("#")[2].strip()
    if heading and rechecks.heading_range(p.read_bytes(), heading) is None:
        return f"Section heading not found: {coord}"
    return None


def _stray_heads(text: str, start: int | None, heads=rechecks.SECTION_HEADS) -> list[int]:
    """관측 절이 아닌 자리의 절 제목(`heads`) — 그 아래 줄들은 관측이 아니게 된다. 본문 맨 앞의
    `# 관측`은 노드 제목이다(`rechecks.evidence_span`) — 세지 않는다."""
    pats = [(n, re.compile(r"^ {0,3}" + "#" * n + r"[ \t]+" + title + r"[ \t#]*$")) for n, title in heads]
    return [o for o, line, c, code, _ in contract.md_lines(text)
            if not code and c == line.rstrip("\r").expandtabs(4) and o != start
            and any(p.match(c) and (n > 1 or text[:o].strip()) for n, p in pats)]


def violations(vault: Vault, text: str, idx: "graph.Index | None" = None, records: raw.Records | None = None,
               external: "roots.Roots | None" = None, heads=rechecks.SECTION_HEADS) -> list[Violation]:
    """본문의 관측 절이 어기는 것(Mechanism §6-1 4항) — 절의 자리, 줄의 꼴, 좌표의 해석, 날짜. 검증기와
    쓰기 검사와 수리가 이 판정 하나를 쓴다: 판정이 갈리면 쓰기가 받은 것을 검증기가 실패로 센다.
    `heads`는 절을 여는 제목이다(`scan`) — 이행만 옛 제목을 준다."""
    span = rechecks.evidence_span(text, heads)
    # 잘못 놓인 절마다 하나다. 노드당 하나로 줄이면 이미 그런 절이 있는 노드에 하나를 더하는 쓰기가 새 위반으로
    # 보이지 않는다 — 끝의 관측 절 뒤에 절을 붙여 그 절까지 근거에서 빼는 쓰기가 그렇다. 정체는 제목 행이다.
    out = [Violation("section", NOT_AT_END, NOT_AT_END + ": " + text[o:].split("\n", 1)[0].strip())
           for o in _stray_heads(text, span[0] if span else None, heads)]
    if span is None:
        return out
    records = records or raw.Records(vault)
    for line, m in scan(text, heads):
        if not m:
            out.append(Violation("form", f"Malformed observation line: {line[:60]}", line))
            continue
        problem = check(vault, m.group(2), idx, records, external)
        if problem:
            out.append(Violation("node" if problem.startswith(NODE_LINE) else "reference", problem, problem))
        elif late := check_date(vault, m.group(1), m.group(2), records):
            out.append(Violation("date", late, late))
    return out


OLD_HEAD = "Legacy observation heading (## 근거 or ## Evidence)"
OLD_HEAD_KIND = "old-heading"       # `KINDS`에 없다 — 관측 절 규칙의 위반이 아니라 옛 형식이다
_OLD_HEADS = rechecks.MIGRATION_HEADS - rechecks.SECTION_HEADS
_OLD_HEAD_LINE = re.compile(r"^ {0,3}##[ \t]+(근거|Evidence)[ \t#]*(?=\r?$)", re.M)


def old_heading(text: str) -> re.Match | None:
    """노드 끝 절을 여는 옛 제목 행만 찾는다. 줄바꿈은 원래 바이트로 남긴다."""
    if not _OLD_HEAD_LINE.search(text):
        return None
    span = rechecks.evidence_span(text, _OLD_HEADS)
    return _OLD_HEAD_LINE.match(text, span[0]) if span else None


def old_heads(text: str) -> list[Violation]:
    """옛 제목 `## 근거`가 절 제목 자리에 놓인 곳 — 이행이 관측 절의 제목으로 읽을 행이다
    (`rechecks.MIGRATION_HEADS`). 지금 엔진은 그 절을 관측 절로 읽지 않으므로 쓰기가 새로 들이지 않는다.
    노드 끝 절을 여는 것(`끝`)과 그 밖(`앞`)을 정체로 가른다 — 옛 절 뒤에 `# 관측`을 붙이는 쓰기는 같은
    제목 행을 `끝`에서 `앞`으로 옮기고, 그러면 그 절의 줄들은 근거에서도 제목 이행의 대상에서도 빠진다.
    `violations`와 따로 둔다 — 이미 남은 옛 절은 검증기가 옛 형식으로 알린다(`old_formats`)."""
    if "##" not in text or not any(title in text for _, title in _OLD_HEADS):
        return []
    heading = old_heading(text)
    out = []
    if heading:
        out.append(Violation(OLD_HEAD_KIND, OLD_HEAD + " opens a section at the end of the node", OLD_HEAD + ": end"))
    out += [Violation(OLD_HEAD_KIND, OLD_HEAD + " occurs before the end of the node", OLD_HEAD + ": earlier")
            for _ in _stray_heads(text, heading.start() if heading else None, _OLD_HEADS)]
    return out


def valid_round_span(m, have) -> range | None:
    """실제 기록에 존재하는 라운드 집합(`have`) 안에 닫힌 유효 범위만 `range`로 돌려준다.
    `#1–100000000` 같은 비정상 범위가 검증 전에 무제한 전개되는 것을 막는다(#442)."""
    if m is None or not have:
        return None
    first, last = int(m["first"]), int(m["last"] or m["first"])
    if last < first or first not in have or last not in have or last - first + 1 > len(have):
        return None
    span = range(first, last + 1)
    return span if all(n in have for n in span) else None


def round_dates(vault: Vault, coord: str, records: raw.Records | None = None) -> list[str]:
    """라운드 좌표가 가리키는 모든 라운드의 `turn_date` 목록(#442). 하나라도 `turn_date`가
    없으면 빈 목록을 돌려준다 — 구판 인용·옛 `_raw/` 라운드는 강제하지 않는다."""
    if kind(coord) != "round":
        return []
    parsed = raw.parse_round_coord(coord)
    if parsed is None:
        return []
    records = records or raw.Records(vault)
    try:
        path = records.file(parsed[0])
        rd = records.round_dates(path)
    except (OSError, ValueError):
        return []
    expanded = raw.expand_round_coord(coord, rd)
    return [rd[n] for n in expanded[1]] if expanded is not None else []


def check_date(vault: Vault, day: str, coord: str, records: raw.Records | None = None) -> str | None:
    """관측 줄의 날짜가 인용 라운드 머리말의 `turn_date`와 맞는가(#442)."""
    dates = round_dates(vault, coord, records)
    if not dates:
        return None
    lo, hi = min(dates), max(dates)
    if lo <= day <= hi:
        return None
    want = lo if lo == hi else f"{lo}..{hi}"
    return f"Observation date mismatch: the turn at `{coord}` is dated {want} but was recorded as {day}"


def sync_round_dates(vault: Vault, body: str, records: raw.Records | None = None, *,
                     previous_body: str | None = None) -> tuple[str, list[dict]]:
    """관측 절의 라운드 줄 날짜를 인용 머리말의 `turn_date`로 맞춘다(#442).
    `previous_body`가 있으면 이미 있던 줄은 건드리지 않고 이번에 새로 더하거나 고친 줄만
    맞춰 기존 증류 영수증을 깨뜨리지 않는다."""
    span = rechecks.evidence_span(body)
    if span is None:
        return body, []
    records = records or raw.Records(vault)
    prior = Counter(line for line, m in scan(previous_body) if m) if previous_body is not None else None
    head, section = body[:span[0]], body[span[0]:]
    raw_lines = section.split("\n")
    out, changed = [raw_lines[0]], []
    for raw_line in raw_lines[1:]:
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line
        m = PARSE_LINE.match(line)
        if m and prior is not None and prior.get(line, 0) > 0:
            prior[line] -= 1
        elif m:
            day, coord = m.group(1), m.group(2)
            dates = round_dates(vault, coord, records)
            if dates and not (min(dates) <= day <= max(dates)):
                fixed = max(dates)
                line = f"- {fixed}" + line[len(f"- {day}"):]
                changed.append({"coordinate": coord, "was": day, "fixed": fixed})
        out.append(line + cr)
    return (head + "\n".join(out), changed) if changed else (body, [])


_MAX_NORM_EXPAND = 512


def _expand_bounded_coord(coord: str) -> tuple[str, list[int]] | None:
    """라운드 좌표를 기록 I/O 없이 상한(`_MAX_NORM_EXPAND`) 안에서 전개한다."""
    parsed = raw.parse_round_coord(coord)
    if parsed is None:
        return None
    record, ranges = parsed
    if sum(b - a + 1 for a, b in ranges) > _MAX_NORM_EXPAND:
        return None
    nums: set[int] = set()
    for a, b in ranges:
        nums.update(range(a, b + 1))
    return record, sorted(nums)


def _record_key(records: raw.Records, record: str):
    try:
        return records.file(record)
    except (OSError, ValueError):
        return record


def has_continuation(raw_lines: list[str], idx: int) -> bool:
    if idx + 1 >= len(raw_lines):
        return False
    nxt = raw_lines[idx + 1].rstrip("\r")
    return bool(nxt.strip()) and not nxt.startswith("- ")


def _try_merge_round(out: list[str], round_slots: dict[tuple, list], changes: list[dict],
                     day: str, record: str, rec_key, nums: list[int], coord: str, text: str, cr: str) -> None:
    rkey = (day, rec_key, text)
    slot = round_slots.get(rkey)
    if slot is not None:
        merged_nums = sorted(slot[2] | set(nums))
        merged_coord = raw.format_round_coord(slot[1], merged_nums)
        if raw.parse_round_coord(merged_coord) is not None:
            slot[2] = set(merged_nums)
            out[slot[0]] = f"- {day} · `{merged_coord}` — {slot[3]}" + slot[4]
            changes.append({"kind": "merged", "coordinate": merged_coord, "removed": coord})
            return
    norm_coord = raw.format_round_coord(record, nums)
    if norm_coord != coord:
        changes.append({"kind": "coord", "was": coord, "fixed": norm_coord})
    slot_idx = len(out)
    out.append(f"- {day} · `{norm_coord}` — {text}" + cr)
    round_slots.setdefault(rkey, [slot_idx, record, set(nums), text, cr])


def _is_dedup_nonround(coord: str, idx: "graph.Index | None") -> bool:
    """비-라운드 좌표 중 노드를 가리키는 위반 줄(`node`)을 제외한 유효 비노드 좌표인가."""
    k = kind(coord)
    if k in ("url", "external"):
        return True
    if k != "path":
        return False
    return idx is None or idx.resolve(coord.split("#", 1)[0].strip())[0] != "node"


def normalize_observations(vault: Vault, body: str, records: raw.Records | None = None, *,
                           previous_body: str | None = None,
                           idx: "graph.Index | None" = None) -> tuple[str, list[dict]]:
    """쓰기 시점 결정론적 관측 절 정규화(#491 Step 5):
    1. 공식 2칸 라운드 좌표의 오름차순·중복 제거·인접 범위화(`#12,13,14 → #12–14`, `-` → `–`).
    2. 유효 비노드 2칸 줄의 완전 중복 제거(노드 좌표 위반 줄은 건드리지 않고 검증기에 넘긴다).
    3. 같은 `(날짜, 기록, 내용)`의 2칸 라운드 줄 중 모든 라운드가 실재하는 줄끼리만 자동 병합.
    구형 3칸 줄과 손상·연속 줄, 관측 절을 건드리지 않은 편집은 그대로 보존한다."""
    span = rechecks.evidence_span(body)
    if span is None:
        return body, []
    if previous_body is not None:
        prev_span = rechecks.evidence_span(previous_body)
        if prev_span is not None and body[span[0]:].strip() == previous_body[prev_span[0]:].strip():
            return body, []
    head, section = body[:span[0]], body[span[0]:]
    raw_lines = section.split("\n")
    out, changes, round_slots, seen_exact = [raw_lines[0]], [], {}, set()
    for i in range(1, len(raw_lines)):
        raw_line = raw_lines[i]
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line
        m = LINE_2COL.match(line)
        if not m or has_continuation(raw_lines, i):
            out.append(raw_line)
            continue
        day, coord, text = m.group(1), m.group(2), m.group(3)
        expanded = _expand_bounded_coord(coord) if kind(coord) == "round" else None
        if expanded is None:
            ekey = (day, coord, text)
            if _is_dedup_nonround(coord, idx) and ekey in seen_exact:
                changes.append({"kind": "dedup", "coordinate": coord})
            else:
                seen_exact.add(ekey)
                out.append(raw_line)
            continue
        record, nums = expanded
        records = records or raw.Records(vault)
        # 목록 중 한 라운드라도 없으면 출처 조회가 좌표 전체를 건너뛴다.
        if check(vault, coord, records=records) is not None:
            out.append(raw_line)
            continue
        _try_merge_round(out, round_slots, changes, day, record, records.file(record), nums, coord, text, cr)
    return (head + "\n".join(out), changes) if changes else (body, [])


def observation_stats(vault: Vault, body: str, records: raw.Records | None = None) -> dict:
    """관측 절의 유효 줄 수와 미병합·인접·중복 라운드 쌍 수(`obs_unmerged`·`obs_dense`용, #491)."""
    matched = lines(body)
    if not matched:
        return {"obs_lines": 0, "unmerged_pairs": 0}
    unmerged = 0
    by_rec: dict = {}
    for m in matched:
        coord = m.group(2)
        if kind(coord) != "round":
            continue
        expanded = _expand_bounded_coord(coord)
        if expanded is None:
            continue
        record, nums = expanded
        if raw.format_round_coord(record, nums) != coord:
            unmerged += 1
        records = records or raw.Records(vault)
        by_rec.setdefault(_record_key(records, record), []).append(set(nums))
    for groups in by_rec.values():
        for i in range(len(groups)):
            ni = groups[i]
            for j in range(i + 1, len(groups)):
                nj = groups[j]
                if (ni & nj) or any((n + 1) in nj or (n - 1) in nj for n in ni):
                    unmerged += 1
    return {"obs_lines": len(matched), "unmerged_pairs": unmerged}
