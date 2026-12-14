"""The registered MCP process. Hold one client connection across engine generations.

Only the standard library and the engine's dependency-free lock, version and
path primitives may be loaded here. Workers speak MCP inside private frames.
The event loop owns both directions and never replays a client tool call.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time

from mcp_process import Worker, protect_supervisor
from osk import core, env_boot, epoch
from osk._portalock import lock_exclusive, unlock
from osk.vault import Vault

PROXY_PROTOCOL = 1
START_TIMEOUT = 45
LOCK_TIMEOUT = 15
ROOT = Path(__file__).resolve().parent


class Restart(RuntimeError):
    """This connection cannot safely use the replacement worker."""


class Busy(RuntimeError):
    """An installer owns a lock or has left an incomplete transaction."""


def _send(message):
    sys.stdout.buffer.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _read_client(events):
    try:
        for line in sys.stdin.buffer:
            try:
                packet = json.loads(line)
                if not isinstance(packet, dict):
                    raise ValueError()
                events.put((None, packet))
            except (ValueError, RecursionError):
                events.put((None, {}))
    except OSError:
        pass
    finally:
        events.put((None, None))


@contextmanager
def _try_lock(path):
    with path.open("a+b") as stream:
        try:
            lock_exclusive(stream, blocking=False)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise Busy("update_in_progress") from exc
            raise
        try:
            yield
        finally:
            unlock(stream)


def _contract(result):
    # The server implementation version is expected to change. Instructions
    # and the negotiated protocol cannot be silently changed mid-session.
    return (result.get("protocolVersion"), result.get("capabilities"),
            result.get("instructions"), result.get("serverInfo", {}).get("name"))


def _command(args):
    # Ignore bytecode from before an update, even for same-second, same-size edits.
    root = ROOT.parent.parent
    python = sys.executable
    receipt = env_boot.active(root)
    if receipt:
        python = env_boot.location(root, receipt["generation"]) / env_boot.PYTHON
    elif Path(sys.executable).parent.parent == root / ".venv":
        original = root / ".venv" / env_boot.RECEIPT
        if original.is_file():
            receipt = json.loads(original.read_bytes())
    # A Git-only update from another device may leave the old local environment.
    if receipt is not None:
        specs = {name: core.sha256_file(ROOT / name) for name in ("requirements.txt", "constraints.txt")}
        if not isinstance(receipt, dict) or receipt.get("specs") != specs:
            raise Restart("dependency_mismatch")
    cache = os.path.join(tempfile.gettempdir(), "osk-mcp-" + os.urandom(12).hex())
    return [str(python), "-B", "-X", "pycache_prefix=" + cache, str(ROOT / "mcp_server.py"), "--worker", *args]


class Connection:
    def __init__(self, vault, args, started_at):
        self.vault = vault
        self.args = args
        self.events = queue.Queue()
        self.waiting = deque()
        self.replies = deque()
        self.pending = {}
        self.outbound = set()
        self.session = dict(started_at=started_at, generation=0, seen={}, searched=False, checked=False)
        self.worker = None
        self.initialize = self.initialized = None
        self.contract = self.schema = self.stamp = None
        self.needs_list = False
        self.refresh_until = 0.0
        self.admitting = None
        self.cancelled = False
        self.restart = None
        self.busy_since = None

    def _reject(self, request, reason, *, restart=False):
        if "id" not in request:
            return
        data = {"restart_required": restart, "worker_reload": "restart_required" if restart else "pending"}
        if restart:
            data["restart_reason"] = reason
        text = {
            "schema_not_refreshed": "Tool definitions changed. Refresh tools/list or reconnect this MCP server.",
            "worker_lost": "Worker exited. The outcome is unknown. Check the vault before repeating a write.",
            "unfinished_update": "Recover the interrupted update before using this vault.",
            "dependency_mismatch": "Run setup.py --apply to repair this device's environment, then reconnect.",
            "update_in_progress": "Update in progress. Try again after it finishes.",
            "cancelled": "Request cancelled before dispatch.",
        }.get(reason, "Reconnect this MCP server." if restart else "Request not sent to the worker.")
        self.replies.append({"jsonrpc": "2.0", "id": request["id"],
                             "error": {"code": -32001, "message": reason + ": " + text, "data": data}})

    def _client(self, request):
        if request is None:
            raise EOFError
        method = request.get("method")
        key = request.get("id")
        if (("id" in request and type(key) not in (int, str)) or request.get("jsonrpc") != "2.0"
                or ("method" in request and (not method or not isinstance(method, str)))):
            self.replies.append({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
        elif not method:
            if key in self.outbound:
                self.outbound.remove(key)
                self.worker.send(request)
        elif method == "notifications/cancelled":
            params = request.get("params")
            target = params.get("requestId") if isinstance(params, dict) else None
            if not isinstance(target, (str, int)):
                return
            if target in self.pending:
                self.worker.send(request)
            elif target == self.admitting:
                self.cancelled = True
            else:
                for item in self.waiting:
                    if item.get("id") == target:
                        self.waiting.remove(item)
                        self._reject(item, "cancelled")
                        break
        elif key is not None and (key == self.admitting or key in self.pending
                                  or any(item.get("id") == key for item in self.waiting)):
            self._reject(request, "duplicate_request")
        elif method == "ping" and key is not None:
            # Pings exercise this connection and must not race its initial catalog query.
            self.replies.append({"jsonrpc": "2.0", "id": key, "result": {}})
        elif self.needs_list and method == "tools/list":
            self.waiting.appendleft(request)
        else:
            self.waiting.append(request)

    def _exchange(self, worker, packet, deadline):
        """Private startup exchange. Queue arrivals, including EOF, without touching the old worker."""
        worker.send(packet)
        while True:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise Restart("worker_timeout")
            try:
                sender, frame = self.events.get(timeout=timeout)
            except queue.Empty as exc:
                raise Restart("worker_timeout") from exc
            if sender is None:
                self._client(frame)
            elif sender is worker:
                if not frame:
                    raise Restart("worker_start_failed")
                if "generation" in packet:
                    return frame
                rpc = frame.get("rpc", {})
                if "method" in rpc and "id" not in rpc:
                    continue
                if rpc.get("id") != packet["id"] or not isinstance(rpc.get("result"), dict):
                    raise Restart("worker_handshake_failed")
                return rpc

    def _tools(self, worker, deadline):
        req = {"jsonrpc": "2.0", "id": "osk:catalog", "method": "tools/list"}
        tools = []
        while True:
            result = self._exchange(worker, req, deadline)["result"]
            tools.extend(result["tools"])
            if not result.get("nextCursor"):
                break
            req["params"] = {"cursor": result["nextCursor"]}
        encoded = json.dumps(sorted(tools, key=lambda t: t["name"]), sort_keys=True)
        return hashlib.sha256(encoded.encode()).digest()

    def _replace(self):
        # No admission lock is held while draining. Never acquire the daemon
        # singleton here: a healthy background daemon normally owns it.
        mutation = core.local_lock_path("osk-mutation.lock", self.vault.root)
        with _try_lock(core.local_lock_path("osk-reload.lock", self.vault.root)), _try_lock(mutation):
            if self.vault.update_manifest.exists():
                raise Busy("unfinished_update")
            if epoch.proxy_protocol(ROOT) != PROXY_PROTOCOL:
                raise Restart("proxy_protocol_changed")
            stamp = epoch.metadata()
            revision = epoch.on_disk()
            params = self.initialize.get("params", {})
            client = params.get("clientInfo", {}) if isinstance(params, dict) else {}
            name = client.get("name") if isinstance(client, dict) else ""
            hint = name[:128].replace("\0", "") if isinstance(name, str) else ""
            env = dict(os.environ, OSK_MCP_CLIENT_NAME=hint, OSK_VAULT_ROOT=str(self.vault.root), PYTHONUTF8="1")
            child = Worker(_command(self.args), env, self.events)
            try:
                deadline = time.monotonic() + START_TIMEOUT
                generation = self.session["generation"] + 1
                ready = self._exchange(child, dict(self.session, generation=generation), deadline)
                if epoch.on_disk() != revision or epoch.metadata() != stamp:
                    raise Busy("update_in_progress")
                if ready != {"ready": revision, "protocol": PROXY_PROTOCOL}:
                    raise Restart("worker_version_mismatch")
                reply = self._exchange(child, self.initialize, deadline)
                result = reply["result"]
                result["capabilities"]["tools"]["listChanged"] = True
                contract = _contract(result)
                if self.contract is not None and self.contract != contract:
                    raise Restart("negotiation_changed")
                schema = self.schema
                if self.initialized:
                    child.send(self.initialized)
                    schema = self._tools(child, deadline)
                if (epoch.on_disk() != revision or epoch.metadata() != stamp
                        or mutation != core.local_lock_path("osk-mutation.lock", self.vault.root)
                        or self.vault.update_manifest.exists()):
                    raise Busy("update_in_progress")
                previous = self.worker
                self.worker = child
                self.mutation = mutation
                self.stamp = stamp
                self.session["generation"] = generation
                self.contract = contract
            finally:
                if self.worker is not child:
                    child.close()
        if previous:
            previous.close()
        if schema != self.schema:
            self.schema = schema
            self.needs_list = True
            self.refresh_until = time.monotonic() + 1
            self.replies.append({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        return reply

    def _reply(self, frame):
        if not frame or not isinstance(frame.get("rpc"), dict):
            # Even if the worker died after committing, the supervisor has no
            # evidence that a retry is safe. Only subsequent requests can run.
            for key in self.pending:
                self._reject({"id": key}, "worker_lost")
            self.pending.clear()
            self.outbound.clear()
            self.worker.close()
            self.worker = None
            self.stamp = None
            return
        for key in ("seen", "searched", "checked"):
            if key in frame:
                self.session[key] = frame[key]
        if frame.get("stale"):
            self.stamp = None
        rpc = frame["rpc"]
        key = rpc.get("id")
        if "method" in rpc:
            if "id" in rpc:
                self.outbound.add(key)
        else:
            method = self.pending.pop(key, None)
            if method is None:
                return
            if method == "tools/list" and "tools" in rpc.get("result", {}):
                self.needs_list = False
        self.replies.append(rpc)

    def _dispatch(self, request):
        method = request["method"]
        if self.restart:
            self._reject(request, self.restart, restart=True)
            return
        if method == "initialize":
            if self.contract:
                self._reject(request, "already_initialized")
                return
            self.initialize = request
            self.replies.append(self._replace())
            return
        if not self.contract:
            self._reject(request, "initialize_first")
            return
        if method == "notifications/initialized":
            if not self.initialized:
                if not self.worker:
                    self._replace()
                self.initialized = request
                self.worker.send(request)
                self.schema = self._tools(self.worker, time.monotonic() + START_TIMEOUT)
            return
        if not self.initialized:
            self._reject(request, "initialization_incomplete")
            return
        if (self.vault.update_manifest.exists() or self.stamp != epoch.metadata()
                or self.mutation != core.local_lock_path("osk-mutation.lock", self.vault.root)):
            if self.pending or self.outbound:
                raise Busy("draining")
            self._replace()
        if self.cancelled:
            self._reject(request, "cancelled")
            return
        if method == "tools/call" and self.needs_list:
            if time.monotonic() < self.refresh_until:
                raise Busy("refreshing")
            self._reject(request, "schema_not_refreshed", restart=True)
            return
        if "id" in request:
            self.pending[request["id"]] = method
        self.worker.send(request)

    def run(self):
        threading.Thread(target=_read_client, args=(self.events,), daemon=True).start()
        try:
            while True:
                # The host can stop consuming stdout. Never block on its pipe
                # while the mutation/reload locks protect a startup exchange.
                while self.replies:
                    _send(self.replies.popleft())
                timeout = None
                if self.waiting:
                    request = self.waiting.popleft()
                    self.admitting = request.get("id")
                    self.cancelled = False
                    try:
                        self._dispatch(request)
                    except Busy as exc:
                        # Allow cancellation, client responses and worker output
                        # to pass while admissions are paused.
                        self.busy_since = self.busy_since or time.monotonic()
                        if self.cancelled:
                            self._reject(request, "cancelled")
                        elif str(exc) in ("draining", "refreshing") or time.monotonic() - self.busy_since < LOCK_TIMEOUT:
                            self.waiting.appendleft(request)
                            timeout = 0.05
                        else:
                            self._reject(request, str(exc))
                    except (Restart, OSError, ValueError, KeyError, TypeError, epoch.EpochError) as exc:
                        self.restart = str(exc) if isinstance(exc, Restart) else "worker_unavailable"
                        self._reject(request, self.restart, restart=True)
                    finally:
                        self.admitting = None
                    if timeout is None:
                        self.busy_since = None
                        continue
                try:
                    sender, frame = self.events.get(timeout=timeout)
                except queue.Empty:
                    continue
                if sender is None:
                    self._client(frame)
                elif sender is self.worker:
                    self._reply(frame)
        except (EOFError, BrokenPipeError):
            pass
        finally:
            if self.worker:
                self.worker.close()


def main(args, started_at):
    if args and args != ["--tools-only"] and not (len(args) == 2 and args[0] == "--harness"):
        sys.exit("Expected --harness NAME or --tools-only")
    protect_supervisor()
    Connection(Vault.open(), args, started_at).run()
