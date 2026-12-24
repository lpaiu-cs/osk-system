"""osk.opencode_store — OpenCode 2의 대화를 그 앱의 SQLite 저장소에서 읽는다.

2026-12-24 이 기기의 OpenCode 2.6.7이 임시 홈에 만든 저장소로 확인했다. 모든 대화가 `opencode.db`(WAL) 하나에
있다: 대화는 `session_v2`, 메시지는 `session_message`(대화마다 `seq` 순), 답변의 조각은 `session_part`의 행이다.
OpenCode 1에서 옮겨 온 메시지는 조각을 제 행의 `content`에 지니고, 실행의 끝(`idle`)이 없다.

이 표들은 공개된 계약이 아니다. 표나 열이 다르면 짐작하지 않고 모르는 형식(ValueError)이라고 말한다.
연결은 읽기 전용이고, WAL의 읽기는 앱의 쓰기를 막지 않는다."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

# `idle` 행의 `outcome` → 턴이 끝난 꼴
_OUTCOMES = {"succeeded": "completed", "failed": "failed", "interrupted": "aborted"}


@dataclass
class Turn:
    """사용자의 말로 열린 턴 하나. 알림(`synthetic`)이 연 턴에는 사용자의 말이 없다."""
    id: str                                        # 턴을 연 메시지의 ID
    at: float                                      # 그 메시지의 시각(epoch 초)
    words: list[tuple[str, list]] = field(default_factory=list)   # (글, 첨부)
    said: list[str] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    finish: str | None = None                      # 마지막 답변이 끝난 까닭. "tool-calls"면 아직 이어진다
    completion: str | None = None                  # None이면 진행 중이다
    terminal: dict | None = None                   # 성공이 아닌 끝의 기록
    end: int = 0                                   # 턴의 마지막 행이 이 대화의 몇 번째인가
    ended_at: float = 0.0

    @property
    def answered(self) -> bool:
        return bool(self.said or self.tools)

    @property
    def answering(self) -> bool:
        """사용자의 말에 아직 답하는 중인가 — 답변 전이거나 도구를 쓰는 사이다."""
        return bool(self.words) and (self.finish == "tool-calls" or not (self.finish or self.answered))


@contextmanager
def _open(path):
    """읽기 전용 연결. 파일이 없으면 FileNotFoundError, 바쁘거나 열지 못하면 OSError(다시 하면 된다), 표나 열이
    다르거나 데이터베이스가 아니면 ValueError다."""
    file = Path(path).resolve()
    file.stat()
    try:
        with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            yield db
    except sqlite3.OperationalError as exc:
        unknown = exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_ERROR
        raise (ValueError if unknown else OSError)(f"OpenCode store: {exc}") from exc
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"OpenCode store: {exc}") from exc


def session(path, sid: str) -> dict | None:
    """대화의 제 행. 이 저장소에 없는 대화면 None이다."""
    with _open(path) as db:
        row = db.execute("SELECT parent_id, fork_session_id, time_created, time_archived FROM session_v2"
                         " WHERE id = ?", (sid,)).fetchone()
    return dict(zip(("parent", "fork", "created", "archived"), row)) if row else None


def holds(path, sid: str) -> bool:
    return session(path, sid) is not None


def latest_version(path) -> str | None:
    """가장 최근에 이어진 대화를 만든 OpenCode의 판본."""
    with _open(path) as db:
        row = db.execute("SELECT version FROM session_v2 ORDER BY time_updated DESC LIMIT 1").fetchone()
    return row[0] if row else None


def fingerprint(path, sid: str) -> dict:
    """이 대화의 메시지가 바뀌었는지 견줄 값. 다른 대화의 행은 이 값을 바꾸지 않는다."""
    with _open(path) as db:
        seq, updated, messages = db.execute(
            "SELECT max(seq), max(time_updated), count(*) FROM session_message WHERE session_id = ?",
            (sid,)).fetchone()
    return {"seq": seq, "updated": updated, "messages": messages}


def changed_at(path, sid: str) -> float:
    """이 대화가 마지막으로 이어진 시각(epoch 초)."""
    updated = fingerprint(path, sid)["updated"]
    if updated is None:
        own = session(path, sid)
        if own is None:
            raise FileNotFoundError(f"OpenCode store has no conversation {sid}")
        updated = own["created"]
    return updated / 1000


def message_times(path, sid: str) -> dict[str, float]:
    """메시지 ID → 처음 쓰인 시각(epoch 초)."""
    with _open(path) as db:
        return {mid: at / 1000 for mid, at in db.execute(
            "SELECT id, time_created FROM session_message WHERE session_id = ?", (sid,))}


def _messages(path, sid: str) -> list[dict]:
    """이 대화가 낳은 메시지를 순서대로. 분기한 대화는 부모의 메시지를 새 ID로 복사해 지니는데, 복사본의 시각은
    분기한 때보다 이르다 — 부모의 것이므로 뺀다."""
    with _open(path) as db:
        db.execute("BEGIN")            # 두 표를 같은 시점의 것으로 읽는다
        own = db.execute("SELECT fork_session_id, time_created FROM session_v2 WHERE id = ?", (sid,)).fetchone()
        if own is None:
            raise FileNotFoundError(f"OpenCode store has no conversation {sid}")
        since = own[1] if own[0] else 0
        rows = db.execute("SELECT id, type, time_created, data FROM session_message"
                          " WHERE session_id = ? AND time_created >= ? ORDER BY seq", (sid, since)).fetchall()
        parts: dict[str, list] = {}
        for mid, data in db.execute("SELECT message_id, data FROM session_part WHERE session_id = ?"
                                    " ORDER BY message_id, ordinal", (sid,)):
            parts.setdefault(mid, []).append(json.loads(data))
    found = []
    for mid, kind, at, data in rows:
        row = json.loads(data)
        found.append({**row, "id": mid, "type": kind, "at": at / 1000,
                      "content": parts.get(mid) or row.get("content") or []})
    return found


def _reply(turn: Turn, message: dict) -> None:
    turn.finish = message.get("finish")
    for part in message["content"]:
        if part["type"] == "text" and part["text"].strip():
            turn.said.append(part["text"])
        elif part["type"] == "tool":           # 생각(`reasoning`)은 대화가 아니다
            state = part["state"]
            done = state["status"] in ("completed", "error")
            turn.tools.append({"id": part["id"], "name": part["name"], "input": state.get("input"), "done": done,
                               "result": state.get("content") or state.get("error") if done else None})


def turns(path, sid: str) -> tuple[list[Turn], Turn | None]:
    """(끝난 턴, 진행 중인 턴).

    `user` 메시지가 턴을 열고, 실행의 끝(`idle`)이 그 결과로 닫는다. 도구를 쓰는 사이에 보낸 말은 그 턴에 든다 —
    이어지는 답변이 두 말에 함께 답한다. 답변이 끝난 뒤의 말은 실행이 끝나기 전에 왔어도 새 턴이다. 되돌린
    메시지는 저장소에서 지워지므로 여기 나타나지 않는다."""
    ended: list[Turn] = []
    turn = None

    def close(completion: str, end: int, at: float, terminal: dict | None = None) -> None:
        turn.completion, turn.end, turn.ended_at = completion, end, at
        turn.terminal = None if completion == "completed" and turn.said else terminal
        ended.append(turn)

    before = 0.0
    for n, message in enumerate(_messages(path, sid), 1):
        kind = message["type"]
        if kind == "user":
            if not (turn and turn.answering):
                if turn and (turn.words or turn.answered):
                    close("completed" if turn.finish == "stop" else "interrupted", n - 1, before,
                          {"type": "superseded", "next_turn_id": message["id"]})
                turn = Turn(message["id"], message["at"])
            turn.words.append((message["text"], message.get("files") or []))
        elif kind == "synthetic" and turn is None:
            turn = Turn(message["id"], message["at"])
        elif kind == "assistant" and turn:
            _reply(turn, message)
        elif kind == "idle" and turn:
            if turn.words or turn.answered:
                close(_OUTCOMES.get(message["outcome"], "interrupted"), n, message["at"],
                      {k: message[k] for k in ("type", "outcome", "error") if k in message})
            turn = None
        before = message["at"]
    return ended, turn if turn and turn.words else None
