"""osk.turn_replay — 추적하던 턴과 지금 읽은 전사를 견준다.

추적하던 턴이 그대로인가, 이어졌는가, 다시 보낸 입력으로 바뀌었는가, 되감겨 사라졌는가를 여기서만 정한다. 파일도
커서도 하네스 이름도 모른다. 형식마다 다른 것은 `Reading`이 사실로 말하고, 결과를 검토에 어떻게 반영할지는
`conversation_capture`가 정한다."""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field

MISMATCH = "native round identity prefix changed; the review cursor was not moved"


@dataclass(frozen=True)
class Turn:
    """지금 읽은 끝난 턴 하나."""
    id: str
    ref: str                       # 인용과 검토가 이 턴을 부르는 좌표
    completion: str
    hashes: tuple[str, ...]        # 첫째가 이 턴의 것이고, 나머지는 사본이 지닐 수 있는 다른 행 순서의 것이다
    cut: object = None
    occurrence: int | None = None  # 같은 ID의 몇 번째 입력인가 — ID를 다시 쓰는 형식만 센다

    def entry(self) -> dict:
        """처음 추적할 때 커서에 적는 항목."""
        return {"id": self.id, "ref": self.ref, "completion": self.completion, "hash": self.hashes[0],
                **({"cut": self.cut} if self.cut else {}), **self._numbered()}

    def update(self, entry: dict) -> dict:
        """이미 추적하던 항목을 지금 읽은 것으로."""
        return {**entry, "id": self.id, "completion": self.completion, "hash": self.hashes[0], **self._numbered()}

    def _numbered(self) -> dict:
        return {} if self.occurrence is None else {"occurrence": self.occurrence}


@dataclass(frozen=True)
class Reading:
    """전사가 지금 말하는 것. 뒤의 넷은 그 형식이 턴에 대해 말할 수 있는 것이다(`harness.base.Adapter`)."""
    turns: Sequence[Turn]                          # 이 대화의 끝난 턴 — 원본 순서. 부모에게 이어받은 턴은 없다
    open: str | None = None                        # 진행 중인 턴의 ID
    reverted: Collection[str] = ()                 # 언제든 되감겨 빠진 적이 있는 턴의 ID
    identity: Callable[[str], str] = str           # 라운드 ID에서 다시 읽어도 그대로인 부분
    resumes: bool = False                          # 끝난 턴이 이어질 수 있다
    recovers: bool = False                         # 전에 놓친 턴이 이미 추적한 턴 사이에서 나타날 수 있다
    vanishes: bool = False                         # 되감긴 턴은 지워져 이름을 댈 수 없다. 사라진 턴은 되감긴 것이다

    def holds(self, entry: dict) -> bool:
        """`entry`가 추적한 바로 그 입력과 답변이 전사에 있는가."""
        turn = next((t for t in self.turns if self.identity(t.id) == self.identity(entry["id"])), None)
        return turn is not None and entry["hash"] in turn.hashes and not sent_again(entry, turn, self.reverted)


@dataclass
class Replay:
    """견준 결과. 자리는 `rounds`의 것이고, `gone`만 견주기 전 목록의 것이다."""
    rounds: list[dict]                             # 새 추적 목록. 되감긴 검토 완료 턴은 제자리에 표시로 남는다
    appended: int = 0
    changed: list[int] = field(default_factory=list)      # 검토 전에 바뀐 턴
    gone: list[int] = field(default_factory=list)         # 되감겨 빠진 턴
    resumed: list[dict] = field(default_factory=list)     # 다시 검토할 검토 완료 턴
    retired: set[str] = field(default_factory=set)        # 되감겨 빠진 검토 완료 턴의 좌표
    replaced: set[str] = field(default_factory=set)       # `resumed` 가운데 새 입력으로 바뀐 것의 좌표
    resurfaced: bool = False                       # 사본에 남기고 떠난 턴 뒤로 원래 대화가 이어졌다


def sent_again(entry: dict, turn: Turn, reverted: Collection[str]) -> bool:
    """`turn`이 `entry`가 추적한 입력이 이어진 것이 아니라 같은 ID로 다시 보낸 입력인가. 순번을 적지 않던 엔진의
    항목은 ID가 다시 쓰인 적이 있으면(`reverted`) 어느 입력이었는지 알 수 없으므로 바뀐 것으로 본다."""
    if turn.occurrence is None:
        return False
    return entry["occurrence"] != turn.occurrence if "occurrence" in entry else turn.id in reverted


def _match(tracked: list[dict], live: dict[str, Turn], reading: Reading) -> tuple[list[dict], list[int]]:
    """추적 목록에서 (지금도 있는 항목, 되감겨 빠진 자리). 빠진 턴은 원본이 되감았다고 밝히거나, 되감은
    턴을 지우는 형식일 때만 받는다."""
    undone = {reading.identity(rid) for rid in reading.reverted}
    # 앞에 다른 입력이 끼어든 뒤 다시 쓰인 ID는 새 턴이다. 제자리에 다시 선 것만 이어진다.
    places = {rid: i for i, rid in enumerate(live)}
    if reading.resumes and reading.open:
        places[reading.identity(reading.open)] = len(live)
    kept, gone = [], []
    for i, entry in enumerate(tracked):
        rid = reading.identity(entry["id"])
        if entry.get("reverted_reviewed"):
            if rid in live and live[rid].occurrence is None:
                raise ValueError("previously reverted turn returned; the review cursor was not moved")
        elif places.get(rid) == len(kept) or reading.recovers and rid in live:
            kept.append(entry)
        elif rid in undone or reading.vanishes and rid not in live:
            gone.append(i)
        else:
            raise ValueError(MISMATCH)
    return kept, gone


def reconcile(tracked: list[dict], reviewed: int, reading: Reading, *, waiting: Collection[str] = (),
              abandoned: Sequence[str] | None = None) -> Replay:
    """`tracked`(앞의 `reviewed`개는 검토를 마쳤다)를 `reading`에 맞춘 새 목록과 그 사이에 일어난 일. 맞지 않으면
    올리고, 받은 것은 고치지 않는다. 대조는 지금의 대화 순서로 하고, 검토를 마친 턴은 그 자리에 둔다.

    `waiting`은 다시 검토하려고 열어 둔 턴의 좌표다: 그 요청은 새로 보낸 입력의 것이 아니므로 답변이 같아도 다시
    연다. `abandoned`는 사본으로 되감으며 원래 대화에 남긴 턴의 ID다. 그 뒤로 이어지지 않은 동안은 추적하지 않는다."""
    live = {reading.identity(t.id): t for t in reading.turns}
    if len(live) != len(reading.turns):
        raise ValueError(MISMATCH)
    kept, gone = _match(tracked, live, reading)
    turns = list(reading.turns)
    if reading.recovers:           # 이미 정한 검토 순서를 지키고, 늦게 읽힌 턴은 앞의 것이어도 뒤에 붙인다
        known = dict.fromkeys(reading.identity(r["id"]) for r in kept)
        turns = [live[rid] for rid in known] + [t for rid, t in live.items() if rid not in known]
    resurfaced = False
    if abandoned is not None:
        later = [t.id for t in turns[len(kept):]]
        resurfaced = later != list(abandoned[:len(later)])
        turns = turns if resurfaced else turns[:len(kept)]

    prefix = tracked[:reviewed]
    found = Replay([], gone=gone, resurfaced=resurfaced)
    for i in gone:
        if i < reviewed:
            found.retired.add(prefix[i]["ref"])
            prefix[i] = {**prefix[i], "reverted_reviewed": True}
    hidden = sum(bool(r.get("reverted_reviewed")) for r in prefix)
    prior = {reading.identity(r["id"]): r for r in kept}
    now = []
    for i, turn in enumerate(turns):
        entry = prior.get(reading.identity(turn.id))
        if entry is None:
            entry = turn.entry()
        elif entry["ref"] == turn.ref:             # 옛 저장 라운드의 좌표는 다르다 — 그 기록이 정본이다
            differs, again = entry["hash"] not in turn.hashes, sent_again(entry, turn, reading.reverted)
            if i >= reviewed - hidden:
                if differs or again:
                    entry = turn.update(entry)
                    found.changed.append(i + hidden)
            elif reading.resumes and (differs or again and entry["ref"] in waiting):
                entry = turn.update(entry)
                found.resumed.append(entry)
                if again:
                    found.replaced.add(entry["ref"])
            elif again and "occurrence" in entry:
                entry = turn.update(entry)         # 같은 답변이라 검토는 그대로다. 옛 엔진의 항목은 키를 지킨다
        now.append(entry)
    now += kept[len(turns):]                       # 끝났다가 다시 진행 중인 턴
    found.appended = len(now) - len(kept)
    current = iter(now)
    found.rounds = [r if r.get("reverted_reviewed") else next(current) for r in prefix] + list(current)
    return found
