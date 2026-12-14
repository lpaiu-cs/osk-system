"""Exercise private worker pipes and process ownership without starting an MCP engine."""
import ctypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import time
import unittest

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from mcp_process import Worker

PYTHON = [sys.executable, "-X", "utf8", "-I", "-S", "-B", "-u", "-c"]
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Exercise the actual venv launchers, not just a single interpreter process.
_TREE = """
import json, os, subprocess, sys, time
leaf = subprocess.Popen([sys.executable, "-I", "-S", "-B", "-u", "-c",
    "import os,time; print(os.getpid()); time.sleep(20)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
print(json.dumps({"pids": [os.getpid(), leaf.pid, int(leaf.stdout.readline())]}))
time.sleep(20)
"""
_PROXY = """
import json, os, queue, sys
sys.path.insert(0, sys.argv[1])
from mcp_process import Worker
events = queue.Queue()
w = Worker(sys.argv[2:], dict(os.environ), events)
owner, message = events.get(timeout=8)
assert owner is w
"""


def _gone(pid):
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel.OpenProcess(0x100000, False, pid))  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 87  # PID no longer exists
        try:
            return kernel.WaitForSingleObject(handle, 0) == 0
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    # In minimal containers PID 1 may not reap an orphaned zombie immediately.
    status = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                            capture_output=True, timeout=2, text=True)
    return status.stdout.lstrip().startswith("Z")


class WorkerTests(unittest.TestCase):
    def start(self, code):
        self.events = queue.Queue()
        self.worker = Worker([*PYTHON, code], dict(os.environ), self.events)
        self.addCleanup(self.worker.close)

    def check_tree(self, pids):
        deadline = time.monotonic() + 4
        remaining = set(pids)
        while remaining and time.monotonic() < deadline:
            remaining = {pid for pid in remaining if not _gone(pid)}
            if remaining:
                time.sleep(0.05)
        self.assertFalse(remaining, f"Worker processes still running: {remaining}")

    def test_newline_json_in_order_then_eof_and_graceful_shutdown(self):
        self.start("""
import json,sys
for line in sys.stdin.buffer:
    assert line.endswith(b"\\n") and b"\\r" not in line
    print(json.dumps(json.loads(line), ensure_ascii=False))
print('{"bye":true}')
""")
        sent = [{"id": 0, "text": "한글\n\r\n🐍"}, {"id": 1, "data": "x" * 256000}, {"id": 2}]
        for item in sent:
            self.worker.send(item)
        for item in sent:
            self.assertEqual(self.events.get(timeout=8), (self.worker, item))
        self.worker.close()
        self.worker.close()
        self.assertEqual(self.events.get(timeout=1), (self.worker, {"bye": True}))
        self.assertEqual(self.events.get(timeout=1), (self.worker, None))
        self.assertTrue(self.events.empty())
        self.assertEqual(self.worker.process.returncode, 0)
        for stream in (self.worker.process.stdin, self.worker.process.stdout, self.worker.process.stderr):
            self.assertTrue(stream.closed)

    def test_bad_input_never_becomes_a_message_or_diagnostic_payload(self):
        script = _PROXY + """
assert message is None
w.close()
assert events.empty()
"""
        command = [*PYTHON, script, str(ENGINE), *PYTHON, "print('private_invalid_json'); print('{}')"]
        result = subprocess.run(command, capture_output=True, timeout=12, creationflags=HIDDEN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"private_invalid_json", result.stderr)

    def test_hung_stderr_consumer_does_not_block_stdout(self):
        script = _PROXY + """
assert message == {"id": 42}
w.close()
print(message["id"])
"""
        worker = """
import sys
sys.stderr.buffer.write(b'diagnostic:' + b'x' * (4 * 1024 * 1024))
sys.stderr.buffer.flush()
print('{"id":42}')
"""
        # Don't read either pipe until the supervisor exits.
        command = [*PYTHON, script, str(ENGINE), *PYTHON, worker]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=HIDDEN) as proxy:
            try:
                proxy.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proxy.kill()
                raise
            out, err = proxy.communicate(timeout=3)
        self.assertEqual(proxy.returncode, 0, err[:1024])
        self.assertEqual(out.splitlines(), [b"42"])
        self.assertTrue(err.startswith(b"diagnostic:"), err[:128])

    def test_blocked_input_and_uncooperative_descendants(self):
        self.start(_TREE)
        _, message = self.events.get(timeout=8)
        start = time.monotonic()
        self.worker.send({"payload": "x" * (2 * 1024 * 1024)})
        self.worker.send({"id": 2})
        self.assertLess(time.monotonic() - start, 2)
        self.worker.close()
        self.assertLess(time.monotonic() - start, 5)
        self.check_tree([self.worker.process.pid, *message["pids"]])
        self.assertEqual(self.events.get(timeout=1), (self.worker, None))
        self.assertTrue(self.events.empty())

    @unittest.skipUnless(os.name == "nt", "Windows suspended launcher")
    def test_proxy_death_between_process_creation_and_worker_job_assignment(self):
        # Only opt into a process-lifetime job inside a disposable child.
        # Our own worker job also contains the suspended process if the test fails.
        self.start(f"""
import json, os, queue, subprocess, sys
sys.path.insert(0, {str(ENGINE)!r})
from mcp_process import Worker, protect_supervisor

protect_supervisor()
protect_supervisor()
launch = subprocess.Popen

def interrupt(*args, **kwargs):
    child = launch(*args, **kwargs)
    print(json.dumps(dict(pid=child.pid)), flush=True)
    os._exit(23)

subprocess.Popen = interrupt
Worker([sys.executable, "-I", "-B", "-c", "pass"], dict(os.environ), queue.Queue())
""")
        _, message = self.events.get(timeout=8)
        self.assertEqual(self.worker.process.wait(timeout=5), 23)
        self.check_tree([message["pid"]])

    def test_abrupt_supervisor_death_reaps_worker_and_grandchildren(self):
        script = _PROXY + """
print(json.dumps([w.process.pid, *message["pids"]]), flush=True)
os._exit(19)  # no finally blocks, destructors or atexit handlers
"""
        cmd = [*PYTHON, script, str(ENGINE), *PYTHON, _TREE]
        result = subprocess.run(cmd, capture_output=True, timeout=12, creationflags=HIDDEN)
        self.assertEqual(result.returncode, 19, result.stderr)
        self.check_tree(json.loads(result.stdout))


if __name__ == "__main__":
    unittest.main()
