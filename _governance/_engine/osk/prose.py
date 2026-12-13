"""osk.prose — 본문을 저장될 형태로 접는다.

구현 근거: Mechanism §8 7항(옵시디언 태그 방어). 노드 본문과 scope 기억이 같은 변환을 쓰고,
앵커 대조도 같은 변환을 따른다 — 쓰는 자리와 읽는 자리가 같은 형태를 봐야 한다.

본문을 보존 확인의 단위(문단·목록 항목·제목)로 가르는 것도 여기 있다(`segment_texts`). 쓰기의
되먹임과 증류의 영수증이 같은 단위를 쓴다.
"""
from __future__ import annotations

import re
import unicodedata

from . import contract
from .core import sha256_bytes

# 옵시디언 태그 방어 (Mechanism §8 7항). `#1227` 같은 순수 숫자 참조는
# 옵시디언 태그가 아니지만(태그는 비숫자 문자 1개 이상 필요), 조사·가운뎃점이
# **붙는 순간**(`#1227은`·`#1227·1228`) 그 문자가 태그를 유효하게 만들어 의도
# 없는 태그가 태그판을 오염한다(실측 확인). 거부하는 대신 숫자 뒤에 공백
# 하나를 넣어 참조 의미를 보존한 채 태그화만 끊는다 — 규범이 아니라 옵시디언
# 네이티브 계약을 지키는 방어 기제다. 이어지는 문자의 판정은 옵시디언 태그
# 문자 집합을 따른다: 유니코드 문자·밑줄([^\W\d])과 `-`·`/`·`·`(U+00B7).
# 마침표·쉼표·괄호·공백·전각 대시 등은 태그를 끝내므로 건드리지 않는다.
_TAG_SPACE_RE = re.compile(r"(#\d+)(?=[^\W\d]|[-/·])")


def space_numeric_tags(text: str) -> str:
    """본문의 `#<숫자>` 직결 태그화를 공백 삽입으로 끊는다.

    코드 구획(펜스·들여쓰기 코드·인라인)은 옵시디언이 태그로 읽지 않으므로
    건드리지 않는다 — 위험이 없는 코드를 고치면 그건 방어가 아니라 변조다.
    구획 판정은 `wikilinks()`·목차와 같은 `contract.split_code`를 쓴다."""
    return "".join(seg if i % 2 else _TAG_SPACE_RE.sub(r"\1 ", seg)
                   for i, seg in enumerate(contract.split_code(text)))


def norm_newlines(text: str) -> str:
    """`\\r\\n`·`\\r`을 `\\n`으로 — **파서가 읽을 형태**로 접는다.

    `contract.parse_bytes`가 판독 시 이미 접으므로(universal newlines), 접지
    않고 쓰면 쓴 바이트를 되읽을 수 없다: `new_text`에 CRLF를 담아 앵커 편집을
    하면 파일에는 `\\r`이 들어가는데 다음 `read_node`의 본문에는 없어, 같은
    `old_text`로 다시 부르면 "앵커가 본문에 없다"가 된다(실측 재현). 쓰는 자리가
    읽는 자리와 같은 형태를 쓰면 그 창이 닫힌다."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def norm_body(body: str) -> str:
    """`nodefile.render`가 쓸 형태로 접는다 — 변경 여부는 **쓰일 형태**로 판정해야
    앞뒤 공백 차이가 헛 변경으로 잡히지 않고, 태그 방어(위)도 쓰일 형태에
    이미 반영되어 같은 입력의 재전송이 헛 변경을 만들지 않는다."""
    return space_numeric_tags(norm_newlines(body).lstrip("\n").rstrip())


_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])\s")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_HEADING_MARKS = re.compile(r"^ {0,3}#{1,6}(?:\s+|$)|\s+#+\s*$")   # 여는 표식과 닫는 `#`열
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
STANCE_ALIASES = {"supports": "지지", "conditional": "조건", "counterexample": "반례"}
STANCES = tuple(STANCE_ALIASES.values())                            # 구형 3칸 관측 줄의 입장 낱말(읽기 호환용)
_STANCE = "(" + "|".join((*STANCES, *STANCE_ALIASES)) + ")"
LEGACY_3COL = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · `([^`]+)` · " + _STANCE + r" — (\S.*)$")
# 읽기 호환 파서 — 신형 2칸과 구형 3칸을 모두 읽는다.
# 그룹 번호(1=날짜, 2=좌표, 3=구형 입장 또는 None, 4=내용).
PARSE_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) · `([^`]+)`(?: · " + _STANCE + r")? — (\S.*)$")

EVIDENCE = "근거"   # 관측 절의 참조 표지이자 이행 전 제목 `## 근거`
OBSERVATION = "Observations"
# 같은 끝 절의 두 표기다. 기존 한국어 노드의 절 경계와 바이트는 바꾸지 않는다.
SECTION_HEADS = frozenset({(1, OBSERVATION), (1, "관측")})
# 이행(`osk doctor --migrate`)만 읽는 제목 — v5.6 전의 `## 근거`도 관측 절을 연다(Mechanism §5 4항)
MIGRATION_HEADS = SECTION_HEADS | {(2, EVIDENCE), (2, "Evidence")}


def section_headings(text: str) -> list[tuple[int, int, str]]:
    """Positions, levels and names of top-level Markdown headings outside code and containers."""
    out = []
    for off, line, content, code, _cont in contract.md_lines(text):
        top = not code and content == line.rstrip("\r").expandtabs(4)
        h = _ATX.match(content) if top else None
        if h and len(h.group(1)) <= 2:
            title = re.sub(r"(?:^|[ \t]+)#+$", "", h.group(2) or "").strip()
            out.append((off, len(h.group(1)), title))
    return out


def observation_sections(text: str, heads=MIGRATION_HEADS):
    """Yield (start, end, heading, ambiguous) for observation sections and mixed English sections.

    Before v6.3 the English headings were ordinary Markdown. A heading alone cannot
    remove prose from search or the recheck hash. Only a nonempty set of observation
    rows identifies an English section. Mixed content stays in prose for manual review.
    """
    headings = section_headings(text)
    for i, (off, level, title) in enumerate(headings):
        if (level, title) not in heads or (level == 1 and not text[:off].strip()):
            continue  # An initial H1 is the node title.
        end = headings[i + 1][0] if i + 1 < len(headings) else len(text)
        mixed = False
        if title in (OBSERVATION, "Evidence"):
            rows = [s.rstrip("\r") for s in text[off:end].split("\n")[1:] if s.strip()]
            if not any(re.match(r"^- \d{4}-\d{2}-\d{2} · ", s) for s in rows):
                continue
            mixed = not all(PARSE_LINE.fullmatch(s) for s in rows)
        yield off, end, (level, title), mixed


def evidence_span(text: str, heads=SECTION_HEADS) -> tuple[int, int] | None:
    """Only the final, unambiguous section can be excluded from the claim."""
    for off, end, _, mixed in observation_sections(text, heads):
        if end == len(text) and not mixed:
            return off, end
    return None


def split_observations(body: str) -> tuple[str, str]:
    """본문을 `(주장 본문, 끝 관측 절)`로 나눈다. 끝 관측 절이 없으면 `(body, "")`다."""
    span = evidence_span(body)
    return (body, "") if span is None else (body[:span[0]], body[span[0]:])


def main_prose(body: str) -> str:
    """끝 관측 절을 뺀 정규화 주장 본문 — `norm_body`와 같은 정규화를 적용한다."""
    return norm_body(split_observations(body)[0])


def main_prose_digest(body: str) -> str:
    """끝 관측 절을 뺀 정규화 주장 본문(`main_prose`)의 결정적 SHA-256 해시(#491)."""
    return sha256_bytes(main_prose(body).encode("utf-8"))


COVERED_MIN_CHARS = 10
COVERED_MAX_CHARS = 200
_COVERED_DECOR_RE = re.compile(r"[\s*_~`#>\-|\[\]()\"'.,:;!?·—–/\\]+")


def covered_searchable(body: str) -> str:
    """`covered_by` 대조용 `main_prose` 텍스트 — 코드 블록(펜스·들여쓰기 코드)과 제목 행을 분리자로
    치환한다(#491). 일반 문장 안의 인라인 코드(경로·식별자·플래그)는 서술의 일부로 남긴다."""
    mp = unicodedata.normalize("NFC", main_prose(body))
    out = []
    for _off, line, content, code, _cont in contract.md_lines(mp):
        out.append("\x00" if code or _ATX.match(content) else line.rstrip("\r"))
    return "\n".join(out)


def covered_match_count(body: str, quote: str) -> int:
    """`covered_searchable(body)`에서 `quote`가 공백 관용 일치로 매칭되는 고유 시작 위치 수."""
    hay = covered_searchable(body)
    q = unicodedata.normalize("NFC", norm_newlines(quote)).strip()
    if not q or "\x00" in q:
        return 0
    starts: set[int] = set()
    for cand in dict.fromkeys((q, space_numeric_tags(q))):
        tokens = cand.split()
        if not tokens:
            continue
        pat = r"\s+".join(re.escape(tok) for tok in tokens)
        starts.update(m.start() for m in re.finditer(f"(?={pat})", hay))
    return len(starts)


def validate_covered_by(body: str, covered_by: str) -> tuple[str | None, str | None]:
    """`covered_by` 구절 검증 — 성공 시 `(정규화 구절, None)`, 실패 시 `(None, 오류 문구)`(#491)."""
    if not isinstance(covered_by, str):
        return None, "covered_by must be a nonempty string"
    q = unicodedata.normalize("NFC", norm_newlines(covered_by)).strip()
    if not q or "\x00" in q or len(q) > COVERED_MAX_CHARS:
        return None, f"covered_by must be 1–{COVERED_MAX_CHARS} characters long"
    substantive = "".join(
        ch for ch in _COVERED_DECOR_RE.sub("", q)
        if unicodedata.category(ch) not in ("Cf", "Cc", "Zs"))
    if len(substantive) < COVERED_MIN_CHARS:
        return None, (f"covered_by must contain at least {COVERED_MIN_CHARS} meaningful characters, excluding "
                      "whitespace and decoration")
    hits = covered_match_count(body, q)
    if hits == 0:
        return None, ("The covered_by passage is missing from the current node body (main_prose). Quote a "
                      "passage that appears exactly once in the body or revise the body")
    if hits > 1:
        return None, "The covered_by passage appears more than once in the body. Quote a longer, unique passage"
    return q, None


def is_item(line: str) -> bool:
    """목록 항목을 여는 행인가 — `segment_texts`가 단위를 가르는 그 판정이다."""
    return bool(_ITEM.match(line))


def is_heading(line: str) -> bool:
    """제목 행인가 — `segment_texts`가 단위를 가르는 그 판정이다."""
    return bool(_HEADING.match(line))


def segment_texts(body: str, headings: bool = True) -> list[str]:
    """보존 확인의 단위 — 빈 줄로 나뉜 문단이고, 목록은 항목 하나씩, 제목은 줄 하나씩이다.
    항목을 하나씩 재는 것은 목록에 한 줄 덧붙인 증류가 같은 목록의 다른 항목이 고쳐질 때마다
    깨지지 않게 하려는 것이다. 제목도 단위다 — 증류한 결론이 제목에만 있으면 문단만 재는
    영수증은 그 제목이 지워져도 보존으로 남는다(#138 리뷰 P2). 제목은 표식(`#`)을 떼고 재어
    단계만 바꾼 것은 잃은 것으로 보지 않는다."""
    out, cur = [], []
    for block in re.split(r"\n[ \t]*\n", body):
        for line in block.splitlines():
            if _HEADING.match(line) or (_ITEM.match(line) and cur):
                out.append(cur)
                cur = []
            if _HEADING.match(line):
                if headings:
                    out.append([_HEADING_MARKS.sub("", line)])
            else:
                cur.append(line)
        out.append(cur)
        cur = []
    texts = ("\n".join(s).strip() for s in out)
    return [t for t in texts if t]
