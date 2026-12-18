"""훅 문맥의 조립 — 호스트가 받는 길이 안에 블록 단위로 싣는다(Mechanism §9-3 1항).

Claude Code는 1만 자를 넘는 훅 문맥을 파일로 빼고 모델에 앞 2KB만 보이고, Kiro는
3천 자에서 자른다(호스트별 예산은 `Adapter.hook_budget`). 잘리면 뒤쪽 블록의 지시가
통째로 사라진다. 그래서 예산을 넘으면 우선순위가 낮은 블록부터 **통째로** 접고,
접은 블록은 끝의 한 줄에 건수와 조회 경로로 남긴다. 블록 중간은 자르지 않는다.
접었다는 사실은 처분이나 검토 완료가 아니다 — 대기는 그대로 남는다."""
from __future__ import annotations

import json
from dataclasses import dataclass
from collections.abc import Callable     # `typing`의 import를 입력 훅이 치르지 않게(#192)

from . import notices

SEP = "\n\n"
KEEP = 100          # 접지 않는 블록 — 프로젝트 키·밀림 경고·케이던스처럼 짧고 늘 필요한 것


@dataclass(eq=False)
class Block:
    name: str
    text: str
    keep: int = KEEP    # 낮을수록 먼저 접는다
    label: str = ""     # 접었을 때 끝 줄에 남는 말 — 건수·나이와 할 일
    pull: str = ""      # 접은 내용을 돌려주는 곳 — `overview:<섹션>` 또는 명령
    on_shown: Callable[[], None] | None = None  # 전문이 실제로 실렸을 때(예: 기억 해시 기록)
    unavailable: bool = False  # 요청한 내용 대신 읽기 실패 안내를 담은 블록


def _pulls(folded: list[Block], session: str | None) -> list[str]:
    has_overview = any(b.pull.startswith("overview:") for b in folded)
    sections = list(dict.fromkeys(
        sec for b in folded if b.pull.startswith("overview:") and (sec := b.pull.split(":", 1)[1])))
    out = []
    if has_overview:
        sess = json.dumps(session, ensure_ascii=False)
        out.append(f"`overview(session={sess}, include={json.dumps(sections, ensure_ascii=False)})`"
                   if sections else f"`overview(session={sess})`")
    return out + [b.pull for b in folded if b.pull and not b.pull.startswith("overview:")]


def fold_line(folded: list[Block], budget: int, session: str | None = None) -> str:
    if not folded:
        return ""
    labels = [b.label or b.name for b in folded]
    pulls = _pulls(folded, session)
    return (f"[osk folded — items that exceeded the {budget:,}-character hook limit: " + " · ".join(labels)
            + (". Read via: " + " · ".join(pulls) if pulls else "") + "]")


@dataclass
class Layout:
    text: str
    visible: list[Block]
    folded: set[str]

    def note_shown(self) -> None:
        for block in self.visible:
            if block.on_shown:
                try:
                    block.on_shown()
                except Exception:      # 격리: 기록을 못 하면 다음 검토 턴이 전문을 다시 실을 뿐이다
                    pass


def layout(blocks: list[Block], budget: int | None, *,
           session: str | None = None, language: str | None = None) -> Layout:
    """실제 문맥과 온전히 실린 블록을 구한다. 경고까지 확정한 호출자가 한 번만 전달을 기록한다."""
    live = [b for b in blocks if b.text]
    folded: list[Block] = []
    place = {id(b): i for i, b in enumerate(blocks)}

    def visible() -> list[str]:
        # Fold a notice with its delivery command. Never interpret memory or
        # transcript text as a notice, even when it begins with the same label.
        shown, items = [], []
        for b in live:
            body = b.text
            if (b.name in {"activation", "containment", "health", "sync", "workflows", "case", "notice",
                           "folder", "blocked", "recovery", "route"}
                    and body.startswith((notices.WARNING, notices.INFO, notices.REVIEW))):
                item, _, body = body.partition("\n")
                if not items:
                    slot = len(shown)
                items.append(item)
            if body:
                shown.append(body)
        if items:
            shown.insert(slot, notices.relay(items, language))
        return shown

    def render() -> str:
        shown = visible()
        kept = sorted(folded, key=lambda b: place[id(b)])
        return SEP.join(shown + ([fold_line(kept, budget, session)] if kept else []))

    text = render()
    if budget:
        order = sorted((b for b in live if b.keep < KEEP),
                       key=lambda b: (b.keep, -place[id(b)]))
        for b in order:
            if len(text) <= budget:
                break
            live.remove(b)
            folded.append(b)
            text = render()
        if len(text) > budget:
            # Optional notices must never displace mandatory instructions.
            text = SEP.join(visible())
            if len(text) > budget:
                marker = "\n[osk omitted — hook limit]"
                cut = text.rfind("\n", 0, max(0, budget - len(marker) + 1))
                return Layout(text[:max(cut, 0)] + marker[:budget], [], {b.name for b in folded})
            pulls = _pulls(sorted(folded, key=lambda b: place[id(b)]), session)
            compact = "[osk folded" + (": " + " · ".join(pulls) if pulls else "") + "]"
            for notice in (compact, "[osk folded]"):
                suffix = (SEP if text else "") + notice
                if len(text) + len(suffix) <= budget:
                    text += suffix
                    break
    return Layout(text, live, {b.name for b in folded})


def assemble(blocks: list[Block], budget: int | None, *,
             session: str | None = None, language: str | None = None) -> tuple[str, set[str]]:
    """(문맥, 접은 블록 이름). 순서는 받은 그대로다 — 밀림 경고가 맨 앞이라는 조문의
    순서(§9-3 3항)를 호출자가 정한다."""
    result = layout(blocks, budget, session=session, language=language)
    result.note_shown()
    return result.text, result.folded
