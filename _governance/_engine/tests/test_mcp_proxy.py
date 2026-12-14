"""Exercise the registered command over real binary stdio with an isolated engine."""
import json
import os
from pathlib import Path
import py_compile
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import venv

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from osk import core, env_boot, update, update_txn, validate
from osk.vault import Vault


class ProxyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.root = home / "설치 시험"
        self.vault = Vault.open(self.root)
        validate.make_mini_vault(self.vault, self.root)
        (self.root / ".git").mkdir()
        self.engine = self.root / "_governance/_engine"
        shutil.copytree(ENGINE, self.engine, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        self.server = self.engine / "mcp_server.py"
        self.hook = self.engine / "scripts/hooks/capture_stop.py"
        self.env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), OSK_VAULT_ROOT=str(self.root),
                        OSK_UPDATE_CHECK="0", PYTHONUTF8="1", PYTHONPATH="")
        # Observe private state only in the disposable fixture, never as a published tool.
        self.edit(self.server, "state.update(worker_generation=",
                  "import os\n        state.update(start=_STARTED_AT, pid=os.getpid(), seen=dict(_SEEN), python=sys.prefix, "
                  "client=mcp.get_context().session.client_params.clientInfo.name, host=_HOST, worker_generation=")

    def edit(self, path, old, new):
        data = path.read_text(encoding="utf-8")
        self.assertIn(old, data)
        path.write_text(data.replace(old, new, 1), encoding="utf-8")

    def start(self, *args):
        # -S denies all installed packages to the supervisor, not the worker.
        self.proc = subprocess.Popen([sys.executable, "-B", "-I", "-S", str(self.server), *args],
                                     env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     cwd=self.root, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.lines = queue.Queue()
        def read():
            for line in self.proc.stdout:
                self.lines.put(line)
            self.lines.put(None)
        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        self.addCleanup(self.close)
        self.counter = 0
        init = self.request("initialize", dict(protocolVersion="2024-11-05", capabilities={},
                            clientInfo={"name": "codex-mcp-client", "version": "1"}))
        self.assertTrue(init["result"]["capabilities"]["tools"]["listChanged"], init)
        self.send("ping", {}, "early")
        self.send("notifications/initialized", {})
        self.assertEqual(self.receive()["id"], "early")
        self.assertEqual(len(self.request("tools/list")["result"]["tools"]), 13)

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            self.fail("supervisor did not exit on EOF")
        finally:
            self.reader.join(2)
            self.proc.stdout.close()
        self.assertEqual(self.proc.returncode, 0)

    def send(self, method, params, key=None):
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if key is not None:
            msg["id"] = key
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
        self.proc.stdin.flush()

    def receive(self):
        line = self.lines.get(timeout=45)
        self.assertIsNotNone(line, "supervisor closed")
        msg = json.loads(line)
        self.assertEqual(msg["jsonrpc"], "2.0")
        self.assertNotIn("seen", msg)
        return msg

    def request(self, method, params=None):
        self.counter += 1
        self.send(method, params or {}, self.counter)
        reply = self.receive()
        self.assertEqual(reply.get("id"), self.counter, reply)
        return reply

    def call(self, tool, **kwargs):
        msg = self.request("tools/call", {"name": tool, "arguments": kwargs})
        self.assertIn("result", msg)
        result = msg["result"]
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    def change(self):
        with self.hook.open("a", encoding="utf-8") as f:
            f.write("\n# new hook generation\n")

    def install(self, tag):
        # A full local bundle exercises the real apply / mutation-lock path,
        # including the separate approval required for an offline source.
        tree = self.root.parent / tag
        files = {}
        for path in (self.hook, self.engine / "scripts/publish-manifest.txt"):
            dest = tree / path.relative_to(self.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes() + b"\n# update\n" if path == self.hook and tag.endswith(".1")
                             else path.read_bytes())
            files[dest.relative_to(tree).as_posix()] = core.sha256_file(dest)
        (tree / "release.json").write_text(json.dumps(dict(version=tag, files=files)))
        self.assertTrue(update.run(self.vault, bundle=str(tree), apply=True)["approval_required"])
        return update.run(self.vault, bundle=str(tree), apply=True)

    def test_same_client_reads_and_writes_after_reload(self):
        self.install("v6.4.0")
        self.start("--tools-only")
        first = self.call("overview")
        self.assertEqual(first["worker_generation"], 1)
        self.assertEqual(first["host"], "tools-only")
        self.call("search", query="W1")
        original = self.call("read_node", name="W1")
        applied = self.install("v6.4.1")
        self.assertFalse(applied["restart_required"])
        self.assertEqual(applied["worker_reload"], "pending")
        created = self.call("create_node", title="연결 유지", summary="확인", body="첫 기록",
                            drafter="agent", space="00_Scope/W1")
        self.assertTrue(created["ok"], created)
        second = self.call("overview")
        self.assertEqual(second["worker_generation"], 2)
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertEqual(second["start"], first["start"])
        self.assertIn(original["id"], second["seen"])
        self.assertEqual(second["client"], "codex-mcp-client")
        self.assertFalse(second["engine_stale"])
        self.assertNotEqual(first["engine_rev"], second["engine_rev"])
        self.assertEqual(applied["engine_rev"], second["engine_rev"])
        self.assertEqual(second["worker_reload"], "reloaded")
        self.assertIn("첫 기록", self.call("read_node", name="연결 유지")["body"])
        (self.engine / "README.md").write_text("docs only")
        self.assertEqual(self.call("overview")["pid"], second["pid"])

    def write_in_flight(self, action):
        # Pause after a real commit, before the MCP response. Count attempts
        # independently of node uniqueness, so an erroneous retry is visible.
        self.edit(self.server, "return fn(*a, **kw)",
                  "with (_vault().root / 'attempts').open('a') as log: log.write('x')\n"
                  "        result = fn(*a, **kw)\n        " + action + "\n        return result")
        self.start("--tools-only")
        self.call("search", query="W1")
        args = dict(title="Saved", summary="round trip", drafter="agent", body="one", space="00_Scope/W1")
        self.send("tools/call", dict(name="create_node", arguments=args), "write")
        deadline = time.monotonic() + 15
        while not (self.root / "00_Scope/W1/Saved.md").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        return args

    def test_drain_write_and_cancel_queued_request(self):
        gate = self.root / "wait"
        gate.touch()
        args = self.write_in_flight("while (_vault().root / 'wait').exists(): time.sleep(0.01)")
        self.change()
        self.send("tools/call", dict(name="create_node", arguments=args), "write")
        self.send("tools/call", dict(name="create_node", arguments=args), 22)
        self.send("notifications/cancelled", {"requestId": 22})
        self.send("tools/call", dict(name="overview", arguments={}), 23)
        self.assertIn("duplicate_request", self.receive()["error"]["message"])
        self.assertIn("cancelled", self.receive()["error"]["message"])
        gate.unlink()
        saved = self.receive()
        self.assertEqual(saved["id"], "write")
        self.assertTrue(json.loads(saved["result"]["content"][0]["text"])["ok"])
        after = self.receive()
        self.assertEqual(after["id"], 23)
        self.assertEqual(json.loads(after["result"]["content"][0]["text"])["worker_generation"], 2)
        self.assertEqual((self.root / "attempts").read_text(), "x")

    def test_no_replay_on_lost_write_response(self):
        self.write_in_flight("import os; os._exit(19)")
        error = self.receive()
        self.assertEqual(error["id"], "write")
        self.assertIn("worker_lost", error["error"]["message"])
        self.assertEqual(self.call("overview")["worker_generation"], 2)
        self.assertEqual((self.root / "attempts").read_text(), "x")

    def test_change_after_admission_refuses_write_and_preserves_session(self):
        self.edit(self.server, "return fn(*a, **kw)",
                  "(_vault().root / 'entered').touch()\n"
                  "        while (_vault().root / 'wait').exists(): time.sleep(0.01)\n"
                  "        return fn(*a, **kw)")
        self.start("--tools-only")
        self.call("search", query="W1")
        args = dict(title="Before", summary="summary", body="body", space="00_Scope/W1", drafter="agent")
        gate = self.root / "wait"
        gate.touch()
        self.send("tools/call", dict(name="create_node", arguments=args), "stale")
        deadline = time.monotonic() + 10
        while not (self.root / "entered").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.change()
        gate.unlink()
        rejected = json.loads(self.receive()["result"]["content"][0]["text"])
        self.assertTrue(rejected["stale_engine"])
        self.assertFalse((self.root / "00_Scope/W1/Before.md").exists())
        self.assertEqual(self.call("overview")["worker_generation"], 2)
        self.assertTrue(self.call("create_node", **args)["ok"])

    def test_refresh_does_not_authorize_an_old_write_with_new_defaults(self):
        self.start("--tools-only")
        self.call("search", query="W1")
        self.edit(self.server, "def create_node(title: Title, summary: Summary, body: str, drafter: Drafter,",
                  'def create_node(title: Title, summary: Summary, body: str, drafter: Drafter, prefix: str = "New-",')
        self.edit(self.server, "return _guard(write.create_node, _vault(), title,",
                  "return _guard(write.create_node, _vault(), prefix + title,")
        args = dict(title="Demo", summary="sample", body="one", space="00_Scope/W1", drafter="agent")
        self.send("tools/call", dict(name="create_node", arguments=args), "old")
        self.send("tools/call", dict(name="create_node", arguments=args), "queued")
        self.assertEqual(self.receive()["method"], "notifications/tools/list_changed")
        self.send("tools/list", {}, "refresh")
        rejected = [self.receive(), self.receive()]
        self.assertEqual({r["id"] for r in rejected}, {"old", "queued"})
        for reply in rejected:
            self.assertEqual(reply["error"]["data"]["restart_reason"], "schema_not_refreshed")
        self.assertEqual(self.receive()["id"], "refresh")
        self.assertFalse(list(self.root.rglob("*Demo.md")))
        self.assertEqual(self.call("create_node", **args)["name"], "New-Demo")

    def test_second_update_cannot_defer_an_old_call_until_refresh_completes(self):
        from mcp_proxy import Connection

        conn = Connection(self.vault, [], time.time())
        conn.contract = conn.initialized = conn.needs_list = True
        conn.pending["refresh"] = "tools/list"
        self.vault.update_manifest.parent.mkdir(parents=True, exist_ok=True)
        self.vault.update_manifest.touch()
        conn._dispatch({"method": "tools/call", "id": "old"})
        self.assertEqual(conn.replies.popleft()["error"]["data"]["restart_reason"], "schema_not_refreshed")

    def test_calls_behind_a_blocked_list_are_rejected_before_refresh(self):
        from mcp_proxy import Busy, Connection

        conn = Connection(self.vault, [], time.time())
        conn.contract = conn.initialized = True
        conn.worker = mock.Mock()
        conn.stamp = None
        conn.pending["first"] = "tools/list"
        conn.needs_list = True
        conn._client({"jsonrpc": "2.0", "id": "next", "method": "tools/list"})
        with self.assertRaises(Busy):
            conn._dispatch(conn.waiting[0])
        conn._client({"jsonrpc": "2.0", "id": "old", "method": "tools/call"})
        conn._reply({"rpc": {"id": "first", "result": {"tools": []}}})
        self.assertEqual([r["id"] for r in conn.waiting], ["next"])
        self.assertEqual(conn.replies[0]["id"], "old")
        self.assertIn("schema_not_refreshed", conn.replies[0]["error"]["message"])
        conn.worker.send.assert_not_called()

    def test_metadata_waits_for_writes_and_reports_persistent_errors(self):
        from mcp_proxy import Busy, Connection, epoch

        conn = Connection(self.vault, [], time.time())
        conn.contract = conn.initialized = True
        conn.worker = mock.Mock()
        conn.stamp = core.mutation_lock_path(self.vault), epoch.metadata()
        request = {"method": "tools/list", "id": "list"}
        with mock.patch.object(epoch, "metadata", side_effect=FileNotFoundError) as scan:
            with core.device_lock(self.vault), self.assertRaises(Busy):
                conn._dispatch(request)
            scan.assert_not_called()
            with self.assertRaises(FileNotFoundError):
                conn._dispatch(request)
        conn.worker.send.assert_not_called()
        conn._dispatch(request)
        conn.worker.send.assert_called_once_with(request)

    def test_worker_bypasses_same_size_same_second_engine_bytecode(self):
        module = self.engine / "osk/epoch.py"
        with module.open("a", encoding="utf-8") as stream:
            stream.write("\nCACHE_PROBE = 'old'\n")
        py_compile.compile(str(module), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        before = module.stat()
        module.write_bytes(module.read_bytes().replace(b"CACHE_PROBE = 'old'", b"CACHE_PROBE = 'new'"))
        os.utime(module, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(before.st_size, module.stat().st_size)
        self.edit(self.server, "state.update(start=", "state.update(probe=epoch.CACHE_PROBE, start=")
        self.start("--tools-only")
        self.assertEqual(self.call("overview")["probe"], "new")

    def test_preparation_releases_mutation_lock_and_rejects_changed_candidate(self):
        from osk._portalock import lock_exclusive, unlock

        self.start("--tools-only")
        gate = self.root / "wait"
        gate.touch()
        self.edit(self.server, "    mcp.run()", """    Path("preparing").touch()
    while Path("wait").exists():
        time.sleep(0.01)
    mcp.run()""")
        self.edit(self.server, "state.update(start=", "state.update(probe='candidate', start=")
        self.send("tools/call", dict(name="overview", arguments={}), "check")
        try:
            deadline = time.monotonic() + 15
            while not (self.root / "preparing").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            with core.mutation_lock_path(self.vault).open("a+b") as lock:
                lock_exclusive(lock, blocking=False)
                try:
                    self.edit(self.server, "probe='candidate'", "probe='current'")
                finally:
                    unlock(lock)
        finally:
            gate.unlink()
        result = json.loads(self.receive()["result"]["content"][0]["text"])
        self.assertEqual(result["probe"], "current")
        self.assertEqual(result["worker_generation"], 2)

    def test_update_lock_then_incomplete_transaction(self):
        self.start("--harness", "codex")
        old = self.call("overview")
        manifest = update_txn.txn_manifest(self.vault)
        manifest.parent.mkdir(parents=True)
        with core.device_lock(self.vault):
            self.change()
            self.send("tools/call", {"name": "overview", "arguments": {}}, 45)
            with self.assertRaises(queue.Empty):
                self.lines.get(timeout=0.4)
            manifest.write_text("{}")
        with self.assertRaises(core.StaleEngineError):
            with core.mutation_lock(self.vault):
                self.fail("a worker admitted before a crash could write")
        with self.assertRaises(queue.Empty):
            self.lines.get(timeout=0.4)
        manifest.unlink()
        reply = self.receive()
        self.assertEqual(reply.get("id"), 45, reply)
        new = json.loads(reply["result"]["content"][0]["text"])
        self.assertNotEqual(old["pid"], new["pid"])
        self.assertEqual(new["host"], "codex")

    def test_new_environment_without_a_source_change(self):
        self.start("--tools-only")
        before = self.call("overview")
        generation = "1" * 24
        with mock.patch.object(Path, "home", return_value=self.root.parent):
            folder = env_boot.location(self.root, generation)
        venv.EnvBuilder(with_pip=False, symlinks=False).create(folder)
        packages = folder / ("Lib/site-packages" if os.name == "nt" else
                             f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
        # Use installed packages without downloading anything. Only the interpreter
        # and receipt are under test. The pip workflow has its own offline wheels.
        paths = [str(Path(p).resolve()) for p in sys.path if Path(p).name in ("site-packages", "dist-packages")]
        # Process the test runner's own .pth files too (pywin32 adds paths and
        # registers its DLL directory this way).
        (packages / "test.pth").write_text(
            "".join(f"import site; site.addsitedir({ascii(path)})\n" for path in paths), encoding="ascii")
        specs = {n: core.sha256_file(self.engine / n) for n in ("requirements.txt", "constraints.txt")}
        (folder / env_boot.RECEIPT).write_text(json.dumps(dict(generation=generation, specs=specs)))
        pointer = env_boot.pointer(self.root)
        pointer.parent.mkdir(exist_ok=True)
        pointer.write_text(json.dumps(dict(generation=generation)))
        after = self.call("overview")
        self.assertEqual(Path(after["python"]), folder)
        self.assertEqual(after["start"], before["start"])
        self.assertNotEqual(after["engine_rev"], before["engine_rev"])
        self.assertEqual(after["worker_generation"], 2)
        (self.engine / "requirements.txt").write_text("changed elsewhere")
        self.assertEqual(self.request("tools/list")["error"]["data"]["restart_reason"], "dependency_mismatch")

    def test_incompatible_instructions_do_not_reach_the_original_client(self):
        self.start()
        self.edit(self.server, '_Server("osk-system")', '_Server("osk-system", instructions="new contract")')
        failure = self.request("tools/list")["error"]["data"]
        self.assertTrue(failure["restart_required"])
        self.assertEqual(failure["restart_reason"], "negotiation_changed")

    def test_schema_must_be_refreshed_and_protocol_changes_require_reconnect(self):
        self.start()
        self.edit(self.server, "Check IDs, topology, ledger and parsing.", "Validate all node references.")
        self.send("tools/call", {"name": "overview", "arguments": {}}, 77)
        self.assertEqual(self.receive(), {"method": "notifications/tools/list_changed", "jsonrpc": "2.0"})
        refused = self.receive()
        self.assertEqual(refused["id"], 77)
        self.assertEqual(refused["error"]["data"]["restart_reason"], "schema_not_refreshed")
        tools = self.request("tools/list")["result"]["tools"]
        self.assertTrue(any(t["description"].startswith("Validate all node") for t in tools))
        self.assertEqual(self.call("overview")["worker_generation"], 2)
        self.edit(self.engine / "mcp_proxy.py", "PROXY_PROTOCOL = 1", "PROXY_PROTOCOL = 2")
        problem = self.request("tools/list")["error"]["data"]
        self.assertTrue(problem["restart_required"])
        self.assertEqual(problem["restart_reason"], "proxy_protocol_changed")


if __name__ == "__main__":
    unittest.main()
