"""시험이 쓰는 OpenCode 저장소 — `osk.opencode_store`가 읽는 표와 열만 지닌 합성 데이터베이스.

2.6.7이 임시 홈에 만든 저장소의 꼴을 따른다: 메시지는 대화마다 느는 `seq`를 지니고, 답변의 조각은
`session_part`에 있고, 실행이 끝나면 `idle`이 적힌다. 되돌리기를 확정하면 그 메시지부터의 행이 지워지고 `seq`는
되돌아가지 않는다. 분기는 부모의 메시지를 새 ID와 같은 `seq`·시각으로 복사하고 알림(`synthetic`)을 더한다."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA = """
CREATE TABLE session_v2 (id text PRIMARY KEY, parent_id text, fork_session_id text, version text NOT NULL,
  time_created integer NOT NULL, time_updated integer NOT NULL, time_archived integer);
CREATE TABLE session_message (id text PRIMARY KEY, session_id text NOT NULL, type text NOT NULL,
  seq integer NOT NULL, time_created integer NOT NULL, time_updated integer NOT NULL, data text NOT NULL);
CREATE TABLE session_part (message_id text NOT NULL, session_id text NOT NULL, ordinal integer NOT NULL,
  type text NOT NULL, data text NOT NULL, PRIMARY KEY (message_id, ordinal));
"""
START = 1_798_000_000_000     # 첫 시각(ms). 메시지마다 1초씩 는다


class Store:
    def __init__(self, path: Path, start: int = START):
        self.path, self.clock, self.seq = Path(path), start, {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)

    def db(self):
        return closing(sqlite3.connect(self.path, isolation_level=None))

    def tick(self) -> int:
        self.clock += 1000
        return self.clock

    def session(self, sid: str, *, parent=None, fork=None, archived=False, version="2.6.7") -> str:
        at = self.tick()
        with self.db() as db:
            db.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?)",
                       (sid, parent, fork, version, at, at, at if archived else None))
        self.seq[sid] = 0
        return sid

    def add(self, sid: str, kind: str, parts=(), **data) -> str:
        """메시지 하나. 조각은 2.x처럼 따로 둔다. 1.x에서 옮겨 온 꼴은 `content=`로 준다."""
        at = self.tick()
        self.seq[sid] += 1
        mid = f"msg_{sid.removeprefix('ses_')}_{self.seq[sid]}"
        with self.db() as db:
            db.execute("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                       (mid, sid, kind, self.seq[sid], at, at, json.dumps({"time": {"created": at}, **data})))
            for n, part in enumerate(parts):
                db.execute("INSERT INTO session_part VALUES (?,?,?,?,?)", (mid, sid, n, part["type"], json.dumps(part)))
            db.execute("UPDATE session_v2 SET time_updated = ? WHERE id = ?", (at, sid))
        return mid

    def user(self, sid: str, text: str, **data) -> str:
        return self.add(sid, "user", text=text, **data)

    def reply(self, sid: str, text: str = "", finish: str | None = "stop", tool: str | None = None, **data) -> str:
        parts = [{"type": "reasoning", "text": "internal thought"}]
        if text:
            parts.append({"type": "text", "text": text})
        if tool:
            parts.append({"type": "tool", "id": f"call_{self.clock}", "name": tool, "state": {
                "status": "completed", "input": {"path": "a.txt"}, "content": [{"type": "text", "text": "FILE BODY"}]}})
        return self.add(sid, "assistant", parts, content=[], **({"finish": finish} if finish else {}), **data)

    def idle(self, sid: str, outcome: str = "succeeded", **data) -> str:
        return self.add(sid, "idle", outcome=outcome, **data)

    def turn(self, sid: str, question: str, answer: str = "answer", outcome: str = "succeeded") -> str:
        mid = self.user(sid, question)
        self.reply(sid, answer, "stop" if outcome == "succeeded" else "error")
        self.idle(sid, outcome)
        return mid

    def revert(self, sid: str, mid: str) -> None:
        """그 메시지로 되돌리기를 확정한다."""
        with self.db() as db:
            seq, = db.execute("SELECT seq FROM session_message WHERE id = ?", (mid,)).fetchone()
            db.execute("DELETE FROM session_part WHERE message_id IN"
                       " (SELECT id FROM session_message WHERE session_id = ? AND seq >= ?)", (sid, seq))
            db.execute("DELETE FROM session_message WHERE session_id = ? AND seq >= ?", (sid, seq))

    def fork(self, sid: str, child: str) -> str:
        self.session(child, fork=sid)
        with self.db() as db:
            db.execute("INSERT INTO session_message SELECT 'msg_copy_' || ? || '_' || seq, ?, type, seq, time_created,"
                       " time_updated, data FROM session_message WHERE session_id = ?", (child, child, sid))
            db.execute("INSERT INTO session_part SELECT 'msg_copy_' || ? || '_' || m.seq, ?, p.ordinal, p.type, p.data"
                       " FROM session_part p JOIN session_message m ON m.id = p.message_id WHERE p.session_id = ?",
                       (child, child, sid))
        self.seq[child] = self.seq[sid]
        self.add(child, "synthetic", text="<fork-notice>")
        return child

    def delete(self, sid: str) -> None:
        with self.db() as db:
            for table in ("session_part", "session_message"):
                db.execute(f"DELETE FROM {table} WHERE session_id = ?", (sid,))
            db.execute("DELETE FROM session_v2 WHERE id = ?", (sid,))
