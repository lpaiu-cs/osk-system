"""Private stdio transport for a replaceable MCP worker. Standard library only."""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time


def _write(fd, data):
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        if not count:
            raise BrokenPipeError
        view = view[count:]


# A host may stop consuming stderr. Never block a worker on diagnostics or
# accumulate unbounded output. Share one relay across worker replacements.
_diagnostics = queue.Queue(maxsize=128)
_relay_lock = threading.Lock()
_relay = None


def _forward():
    while True:
        chunk = _diagnostics.get()
        try:
            _write(2, chunk)
        except OSError:
            pass  # The host may have closed stderr independently.
        finally:
            _diagnostics.task_done()


def _log(chunk):
    global _relay
    with _relay_lock:
        if _relay is None:
            _relay = threading.Thread(target=_forward, daemon=True, name="mcp-diagnostics")
            _relay.start()
    try:
        _diagnostics.put_nowait(chunk)
    except queue.Full:
        pass  # Continue draining the worker even when the host is stuck.


if os.name == "nt":
    import ctypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32),
                    ("working_set", ctypes.c_size_t * 2), ("active", ctypes.c_uint32),
                    ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32),
                    ("scheduling", ctypes.c_uint32)]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [("basic", _BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                    ("memory", ctypes.c_size_t * 4)]

    def _kill_job():
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            kernel.CloseHandle(job)
            raise error
        return kernel, job

    def _spawn(command, **kwargs):
        kernel, job = _kill_job()
        started = False
        child = None
        try:
            # Assign before the first instruction: a venv's python.exe can
            # immediately launch another interpreter and retain all three pipes.
            child = subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW | 0x04,
                                     **kwargs)  # CREATE_SUSPENDED
            handle = ctypes.c_void_p(int(child._handle))
            if not kernel.AssignProcessToJobObject(job, handle):
                raise ctypes.WinError(ctypes.get_last_error())
            # Popen already closed the initial thread handle. Resume via the process handle.
            if ctypes.WinDLL("ntdll").NtResumeProcess(handle) != 0:
                raise OSError("Could not start the MCP worker")
            started = True
            return child, lambda: kernel.CloseHandle(job)
        finally:
            if not started:
                kernel.CloseHandle(job)
                if child is not None:
                    with child:
                        child.kill()

else:
    # Keep the group leader alive until the supervisor closes its private
    # pipe, including on SIGKILL. A hung worker need never read its own stdin.
    _WATCH = ("import os, signal\n"
              "os.read(0, 1)\n"
              "os.killpg(os.getpgrp(), signal.SIGKILL)\n")

    def _spawn(command, **kwargs):
        guard = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", _WATCH],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, process_group=0, shell=False)

        def stop():
            try:
                os.killpg(guard.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            guard.stdin.close()
            guard.wait(timeout=1)

        child = None
        try:
            child = subprocess.Popen(command, process_group=guard.pid, **kwargs)
            return child, stop
        finally:
            if child is None:
                stop()


_supervisor_job = None


def protect_supervisor():
    """Only the dedicated proxy opts in, before spawning its first worker."""
    global _supervisor_job
    if os.name != "nt" or _supervisor_job is not None:
        return
    # Cover the gap between CreateProcess and the per-worker job assignment.
    # Only this process owns the non-inheritable handle. Let Windows close it
    # on process exit: closing it ourselves would terminate the proxy too.
    kernel, job = _kill_job()
    if kernel.AssignProcessToJobObject(job, ctypes.c_void_p(-1)):  # current process
        _supervisor_job = job
    else:
        # A host with UI restrictions can forbid nesting. Retain worker jobs.
        kernel.CloseHandle(job)
        _log(b"MCP supervisor job unavailable. Using individual worker jobs.\n")


class Worker:
    """The supervisor consumes (worker, message) events, ending in one (worker, None)."""

    def __init__(self, command: list[str], env: dict, events: queue.Queue):
        self._events = events
        self._outbox = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._closed = self._ended = False
        self.process, self._stop = _spawn(command, env=env, shell=False, stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False)
        self._threads = []
        for action in (self._read, self._drain, self._write):
            thread = threading.Thread(target=action, daemon=True, name=f"mcp{action.__name__}")
            thread.start()
            self._threads.append(thread)

    def _emit(self, message):
        with self._lock:
            if not self._ended:
                self._ended = message is None
                self._events.put((self, message))

    def _read(self):
        try:
            with self.process.stdout as stream:
                for line in stream:
                    message = json.loads(line.decode("utf-8"))
                    if not isinstance(message, dict) or not line.endswith(b"\n"):
                        raise ValueError
                    self._emit(message)
        except (ValueError, OSError, RecursionError):
            _log(b"MCP worker response stream failed.\n")
        finally:
            self._emit(None)

    def _drain(self):
        try:
            with self.process.stderr as stream:
                while chunk := stream.read1(4096):
                    _log(chunk)
        except OSError:
            _log(b"MCP worker diagnostic stream failed.\n")

    def _write(self):
        try:
            with self.process.stdin as stream:
                while (data := self._outbox.get()) is not None:
                    _write(stream.fileno(), data)
        except OSError:
            if not self._closed:
                _log(b"MCP worker input stream failed.\n")
                self._emit(None)

    def send(self, message: dict):
        """Snapshot the request now. Only the writer thread can block on the pipe."""
        data = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        with self._lock:
            if not self._closed and not self._ended:
                self._outbox.put(data)

    def close(self):
        """Request EOF, then reap the entire tree, even if the launcher exited first."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._outbox.put(None)
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        try:
            self._stop()
            self.process.wait(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            _log(b"MCP worker termination was not confirmed.\n")
        deadline = time.monotonic() + 0.5
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        self._emit(None)
