"""One Codex app-server and one in-memory child per Stop review.

Only a protocol incompatibility before the first turn allows exec fork instead.
Once turn/start is sent, the model may already have written receipts.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import threading

from . import worker_metrics, worker_process


class UnsupportedFork(ValueError):
    """The app server does not implement the fork protocol."""


class Fork:
    def __init__(self, command: list[str], last_turn: str):
        # Only response_growth.command generates this form. Carry every preflight
        # override, including subscription, sandbox, hook trust and MCP env names.
        if (command[1:5] != ["exec", "fork", "--json", "--model"] or command[-1] != "-"
                or any(a != "-c" for a in command[6:-2:2]) or len(command) % 2):
            raise ValueError("unexpected Codex Stop command")
        self.argv = [command[0], *command[6:-2], "app-server", "--listen", "stdio://"]
        self.model = command[5]
        self.parent = command[-2]
        self.last_turn = last_turn
        self.proc = None
        self.child = None
        self.fallback = False
        self.serial = 0
        self.cleanup_error = None

    def _send(self, obj: dict) -> None:
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
        self.proc.stdin.flush()

    def _read(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            raise ValueError("Codex app-server closed the stream")
        message = json.loads(line)
        if not isinstance(message, dict):
            raise ValueError("invalid app-server message")
        if "method" in message and "id" in message:
            # An unattended review cannot grant approvals or handle interactive prompts.
            self._send({"id": message["id"], "error": {"code": -32601, "message": "unavailable in review"}})
        return message

    def _rpc(self, method: str, params: dict) -> dict:
        self.serial += 1
        self._send({"method": method, "params": params, "id": self.serial})
        while True:
            msg = self._read()
            if "method" in msg or msg.get("id") != self.serial:
                continue
            if "error" in msg:
                code = msg["error"].get("code")
                if method == "thread/fork" and code in (-32601, -32602):
                    raise UnsupportedFork(f"thread/fork unsupported ({code})")
                raise ValueError(f"Codex {method} failed ({code})")
            return msg["result"]

    def _start(self, env: dict, cwd: Path, directory: Path) -> None:
        with (directory / "server.stderr.txt").open("wb") as err:
            self.proc = subprocess.Popen(self.argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=err, start_new_session=os.name != "nt",
                                         creationflags=0x08000200 if os.name == "nt" else 0)
        self._rpc("initialize", {"clientInfo": {"name": "osk_review", "version": "1"},
                                 "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})
        params = {"threadId": self.parent, "lastTurnId": self.last_turn, "model": self.model,
                  "cwd": str(cwd), "sandbox": "read-only", "ephemeral": True, "excludeTurns": True}
        fork = self._rpc("thread/fork", params)
        thread, policy = fork["thread"], fork["sandbox"]
        child = thread["id"]
        if (not isinstance(child, str) or not child or child == self.parent or thread.get("ephemeral") is not True
                or fork["model"] != self.model or policy["type"] != "readOnly" or policy.get("networkAccess")):
            raise ValueError("Codex did not confirm a separate, read-only ephemeral child on the parent model")
        self.child = child

    def _turn(self, prompt: str, out) -> None:
        def emit(kind, **fields):
            out.write(json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n")

        emit("thread.started", thread_id=self.child, ephemeral=True)
        response = self._rpc("turn/start", {"threadId": self.child, "input": [{"type": "text", "text": prompt}]})
        turn = response["turn"]["id"]
        emit("turn.started", turn_id=turn)
        last_total = None
        while True:
            msg = self._read()
            method, p = msg.get("method"), msg.get("params") or {}
            if not isinstance(p, dict) or p.get("threadId") != self.child:
                continue
            if method == "turn/completed" and p["turn"]["id"] == turn:
                if p["turn"]["status"] != "completed" or p["turn"].get("error"):
                    raise ValueError("Codex review turn did not complete")
                emit("turn.completed")
                return
            if p.get("turnId") != turn:
                continue
            if method == "item/completed":
                item = p["item"]
                # Preserve the last-item check in growth_reviews, including trailing tools.
                # Older models omit phase. Only explicit final answers or legacy text qualify.
                if item["type"] == "agentMessage" and item.get("phase") in (None, "final_answer"):
                    record = {"type": "agent_message", "text": item["text"]}
                elif item["type"] == "mcpToolCall":
                    record = worker_metrics.codex_mcp_item(item)
                else:
                    record = {"type": "other"}
                emit("item.completed", item=record)
            elif method == "thread/tokenUsage/updated":
                # Record each turn independently, even if the stream later fails. A gap must
                # not make the next request look like the first one.
                usage = p.get("tokenUsage") if isinstance(p.get("tokenUsage"), dict) else {}
                total = usage.get("total")
                if total is not None and total == last_total:
                    continue
                last_total = total
                last = usage.get("last") if isinstance(usage.get("last"), dict) else {}
                values = [last.get(k) for k in ("inputTokens", "cachedInputTokens", "outputTokens")]
                valid = all(type(n) is int and n >= 0 for n in values) and values[0] >= values[1]
                emit("request.usage", tokens=values if valid else None)
                out.flush()

    def _stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.cleanup_error = worker_process.stop_tree(self.proc)

    def close(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            self._stop()
        finally:
            self.proc.stdout.close()
            self.proc = None

    def launch(self, text: str, env: dict, cwd: Path, timeout: int, directory: Path) -> tuple | None:
        """Return None only before inference, to use the preflighted persistent CLI."""
        if self.fallback:
            return None
        if timeout <= 0:
            (directory / "stdout.txt").touch()
            return "Codex review deadline expired", 1, None
        timer = threading.Timer(timeout, self._stop)
        timer.start()
        try:
            if self.proc is None:
                self._start(env, cwd, directory)
            audit = {"argv": self.argv, "parent": self.parent, "lastTurnId": self.last_turn,
                     "child": self.child, "ephemeral": True}
            (directory / "app-server.json").write_text(json.dumps(audit), encoding="utf-8")
            with (directory / "stdout.txt").open("w", encoding="utf-8") as out:
                self._turn(text, out)
            return None, 0, None
        except UnsupportedFork as exc:
            self.fallback = True
            (directory / "fork-fallback.txt").write_text(str(exc), encoding="utf-8")
            self.close()
            return None
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
            (directory / "stdout.txt").touch()
            return str(exc), 1, self.cleanup_error
        finally:
            timer.cancel()
            timer.join()
