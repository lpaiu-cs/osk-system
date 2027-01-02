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

    def start(self, *args, expected_tools=14):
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
        tools = self.request("tools/list")["result"]["tools"]
        self.assertEqual(len(tools), expected_tools)
        if expected_tools == 15:
            shutil.copyfile(ENGINE.parent / "Mechanism.md", self.root / "_governance/Mechanism.md")
            public = [{k: t[k] for k in ("name", "description", "inputSchema")} for t in tools]
            self.assertFalse(validate.surface_lint(self.vault, lambda: public, person_tool=True))
            self.assertTrue(validate.surface_lint(self.vault, lambda: public))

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

    def test_meta_worker_cannot_call_graph_tools(self):
        self.env.update(OSK_GROWTH_WORKER="1", OSK_HUB_REVIEW="meta")
        self.start("--tools-only", expected_tools=0)
        denied = self.request("tools/call", {"name": "read_node", "arguments": {"name": "W1"}})
        self.assertTrue(denied["result"]["isError"], denied)

    def test_overview_opens_cluster_memos_and_no_notes(self):
        from osk import contract
        hub = self.root / self.vault.scope / "W1/W1.md"
        source = hub.read_text("utf8")
        root = contract.parse(hub).id
        memo = self.root / ".osk/meta" / f".{root}.md"
        memo.parent.mkdir(parents=True, exist_ok=True)
        memo.write_text("Repeated edits did not help.", "utf8")
        for path, tag in ((hub.parent / "Note.md", "note"), (hub.parent / "Lower/Lower.md", "lowr")):
            path.parent.mkdir(exist_ok=True)
            path.write_text(source.replace("w1ix", tag).split("# W1")[0] + f"# {path.stem}\n\nNOTE BODY", "utf8")
        self.env.update(OSK_GROWTH_WORKER="1", OSK_HUB_REVIEW="meta:overview")
        self.start("--tools-only", expected_tools=1)
        for name in (root, "W1"):
            self.assertEqual(self.call("read_node", name=name),
                             {"name": "W1", "notebook": "Repeated edits did not help."})
        for name in ("Note", "260801-zzzz-note", "Lower", "Missing"):
            closed = self.call("read_node", name=name)
            self.assertEqual(list(closed), ["error"])
            self.assertNotIn("NOTE BODY", str(closed))
        denied = self.request("tools/call", {"name": "search", "arguments": {"query": "W1"}})
        self.assertTrue(denied["result"]["isError"], denied)

    def test_cluster_reader_has_one_tool_bound_to_the_live_assignment(self):
        from osk import contract, organization
        root = contract.parse(self.root / self.vault.scope / "W1/W1.md").id
        state = organization.load_state(self.vault)
        state["review_queue"] = [{"cluster_id": root, "key": "assignment"}]
        state["structure_history"] = [{"hub_id": root, "kind": "keep", "reason": "kept this hub"}]
        state["meta_context"] = {"common": "selection only"}
        organization.save_state(self.vault, state)
        self.env.update(OSK_GROWTH_WORKER="1", OSK_HUB_REVIEW="assignment")
        self.start("--tools-only", expected_tools=1)
        payload = self.call("read_node", name="W1")
        self.assertEqual(payload["structure_history"], state["structure_history"])
        self.assertNotIn("selection only", str(payload))
        denied = self.request("tools/call", {"name": "move_nodes", "arguments": {}})
        self.assertTrue(denied["result"]["isError"], denied)
        state["review_queue"].clear()
        organization.save_state(self.vault, state)
        self.assertIn("error", self.call("read_node", name="W1"))

    def test_ordinary_search_opens_personal_original_without_review(self):
        folder = self.root / self.vault.person / "일지"
        folder.mkdir(parents=True)
        source = (self.root / "00_Scope/W1/W1.md").read_text("utf8").split("# W1")[0]
        (folder / "산책.md").write_text(source.replace("zzzz-w1ix", "zzzz-j001") +
                                      "# 산책\n\n등대 옆에 노란 우산을 두었다.", "utf8")
        self.start("--tools-only")
        hit = self.call("search", query="노란 우산")
        self.assertEqual(hit["title"], "산책")
        self.assertIn("등대 옆에", self.call("read_node", name=hit["title"])["body"])
        self.assertTrue(self.call("rename_node", old_title="산책", new_title="등대 산책")["ok"])
        self.assertTrue(self.call("move_nodes", names=["등대 산책"], dest_space="00_Scope/W1")["ok"])

    def test_synthesis_reads_passages_and_cites_their_versions(self):
        from osk import contract, person_review
        v = self.vault
        root = self.root / v.person / person_review.PROFILE
        (root / "Trips").mkdir(parents=True)
        head = (self.root / "00_Scope/W1/W1.md").read_text("utf8").split("# W1")[0]

        def fixture(name, suffix, summary, body):
            path = root / (name + ".md")
            meta = head.replace("zzzz-w1ix", "zzzz-" + suffix).replace("W1 군집 허브 — 시험 골격", summary)
            path.write_text(meta + body, "utf8")
            return path

        fixture("User Profile", "p001", "Activities", "# User Profile\n\n[[User Profile-law]]\n\n[[Trips]]")
        fixture("User Profile-law", "p002", "Statute", "# User Profile-law\n\n" + person_review.EN_DECLARATION)
        fixture("Trips/Trips", "p003", "Where the user stays and why", "# Trips\n\n[[Hotel]]")
        main = "Chose a hotel near the station."
        tail = "# Observations\n\n- 2026-08-01 · `external` — A late train"
        source = fixture("Trips/Hotel", "p004", "Hotel choice", main + "\n\n" + tail)
        (root.parent / "일지").mkdir()
        fixture("../일지/Sunday", "p005", "A slow day", "Walked home instead of taking the bus.")
        key = person_review.SYNTHESIS + "test"
        self.env.update(OSK_GROWTH_WORKER="1", OSK_PERSON_REVIEW=key)
        self.start("--tools-only", expected_tools=15)
        law = self.call("read_node", name="User Profile-law")
        contents = law["person_brief"]["contents"]
        self.assertEqual(contents["count"], 1)
        self.assertIn("Where the user stays and why", contents["hubs"])
        self.assertNotIn("titles", contents)
        hits = self.call("search_person", query="Hotel")
        self.assertIn("Hotel", str(hits))
        self.assertNotIn("score", str(hits))
        args = dict(title="Walk to transit", summary="May prefer a short walk", drafter="gpt-6",
                    space=f"{v.person}/{root.name}/Trips", body="Transit may matter on late arrivals.")
        spec = dict(key=key + ":walk", sources=[hits["id"]])
        unread = self.call("create_node", **args, distill=spec)
        self.assertFalse(unread["ok"])
        self.assertIn("read_node", str(unread))
        portrait = dict(args, title="Portrait", space=f"{v.person}/{root.name}")
        for unread in ("W1", contract.parse(self.root / "00_Scope/W1/W1.md").id):
            refused = self.call("create_node", **portrait, distill=dict(key=key + ":unread", sources=[unread]))
            self.assertIn("read the note again", str(refused))
        compact = self.call("read_node", name="Hotel")
        full = self.call("read_node", name="Hotel", view="full")
        self.assertEqual(compact["body"].strip(), main)
        self.assertNotIn("hash", compact)
        self.assertNotIn("meta", compact)
        self.assertEqual(compact["view_hash"], "view:" + full["hash"])
        passage = self.call("read_node", name="Hotel", view=compact["observations_view"])
        self.assertEqual(passage["body"].strip(), tail)
        self.assertEqual(compact["body"] + passage["body"], full["body"])
        self.assertNotIn("view_hash", full)
        self.assertIn("hash", self.call("read_node", name="W1"))
        self.assertNotIn("hash", self.call("read_node", name="W1", view="main_prose"))
        snippet = self.call("read_node", name="Hotel", view="0:30")
        explicit = dict(key=key + ":passage", sources=[{"ref": compact["id"], "hash": snippet["view_hash"]}])
        made = self.call("create_node", **args, distill=spec)
        self.assertTrue(made["ok"], made)
        self.assertEqual(made["distillation"]["status"], "complete")
        self.assertEqual(self.call("read_node", name="Hotel", view="full")["body"], full["body"])
        self.edit(source, "A late train", "An early train")
        stale = self.call("create_node", **dict(args, title="Second inference"),
                          distill=dict(spec, key=key + ":second"))
        self.assertFalse(stale["ok"])
        self.assertIn("source changed", str(stale))
        latest = self.call("read_node", name=compact["id"], view="0:30")
        self.assertNotEqual(latest["view_hash"], snippet["view_hash"])
        old = self.call("create_node", **dict(args, title="Second inference"), distill=explicit)
        self.assertIn("source changed", str(old))
        project = self.call("read_node", name="W1")
        self.assertIn("Sunday", str(self.request("tools/call", {"name": "search", "arguments": {"query": "Sunday"}})))
        diary = self.call("read_node", name="Sunday")
        both = dict(key=key + ":portrait", sources=[compact["id"], project["id"], diary["id"]])
        self.edit(self.root / "00_Scope/W1/W1.md", "시험 군집의 허브 노드.", "고친 허브 노드.")
        self.assertIn("source changed", str(self.call("create_node", **portrait, distill=both)))
        self.call("read_node", name="W1")
        drawn = self.call("create_node", **portrait, distill=both)
        self.assertEqual(drawn["distillation"]["status"], "complete", drawn)
        updated = self.call("update_node", name=made["id"], old_text="late arrivals",
                            new_text="early departures", distill=dict(spec, key=key + ":early"))
        self.assertTrue(updated["ok"], updated)

    def test_profile_organization_uses_private_search_and_keeps_split_sources(self):
        from osk import contract, distillation, organization, person_review, raw
        v = self.vault
        space = f"{v.person}/사용자상"
        folder = v.root / space
        folder.mkdir(parents=True)
        head = (self.root / "00_Scope/W1/W1.md").read_text("utf8").split("# W1")[0]
        for i, (title, body) in enumerate([
            ("사용자상", "[[사용자상-law]]\n[[Late trains]]\n[[Two plans]]"),
            ("사용자상-law", person_review.DECLARATION),
            ("Late trains", "Late arrival near a station."),
            ("Two plans", "Keep a map. Stay close to the station.\n\n" + "Trip detail. " * 960)
        ]):
            (folder / (title + ".md")).write_text(
                head.replace("zzzz-w1ix", f"zzzz-p00{i}") + f"# {title}\n\n{body}", "utf8")
        diary = v.root / v.person / "일지/Monday.md"
        diary.parent.mkdir()
        diary.write_text(head.replace("zzzz-w1ix", "zzzz-d001") + "# Monday\n\nPrivate day.", "utf8")
        refs = raw.append_rounds(v, "repo/trip", "claude-trip" + "4" * 24,
                                 [("Late train", "Stay close to the station.")])["round_refs"]
        distillation.record_covered(v, {"key": "trip", "sources": refs,
                                        "covered_by": "Stay close to the station."}, "Two plans")
        job = organization.plan(v, space)
        unit = next(u for u in job["review_units"] if u["view"].startswith("0:"))
        key = person_review.job_key(v, {"organization_jobs": [job]})
        self.env.update(OSK_GROWTH_WORKER="1", OSK_PERSON_REVIEW=key)
        self.start("--tools-only", expected_tools=15)
        self.call("read_node", name="사용자상-law")
        read = self.call("read_node", name=unit["id"], view=unit["view"])
        self.assertEqual(read["view_hash"], unit["expect_view_hash"])
        source = self.call("read_cited", node=unit["id"])["sources"][0]["ref"]
        proposal = dict(title="Night transit", summary="Walk from the station", drafter="gpt-6",
                        space=space, body="Stay close to the station after a late train.")
        self.assertFalse(self.call("create_node", **proposal)["ok"])
        self.assertIn("Late trains", str(self.call("search_person", query="Late trains")))
        based = self.call("read_node", name="Late trains", view="0:18")
        project = self.call("read_node", name="W1")
        proof = dict(key=key + ":night", sources=[source, based["id"], project["id"]])
        saved = self.call("create_node", **proposal, distill=proof)
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(saved["distillation"]["status"], "complete")
        self.assertIn(source, str(self.call("read_cited", node=saved["id"])))
        self.assertEqual(contract.parse(v.root / saved["path"]).meta["derived-from"], ["[[Late trains]]", "[[W1]]"])
        self.assertIn("Night transit", (folder / "사용자상.md").read_text("utf8"))
        # Local edits and hubs need no distill. New evidence does, since only its sources are checked.
        edit = dict(name=unit["id"], old_text="Stay close to the station.", new_text="See [[Night transit]].")
        hub = dict(title="Trips", summary="Trips", drafter="gpt-6", space=space + "/Trips", body="Places to visit.")
        for title in ("Monday", "W1"):
            evidence = {"derived-from": title}
            self.assertFalse(self.call("update_node", **edit, add_edges=evidence)["ok"])
            self.assertFalse(self.call("create_node", **hub, edges=evidence)["ok"])
        for tool, change in (("update_node", edit), ("create_node", hub)):
            made = self.call(tool, **change)
            self.assertTrue(made["ok"], made)
        self.assertIn("Keep a map.", self.call("read_node", name=unit["id"])["body"])
        self.assertEqual(distillation.status(v, proof["key"])["status"], "complete")
        dropped = self.call("update_node", name=saved["id"], remove_edges={"derived-from": "W1"})
        self.assertTrue(dropped["ok"], dropped)
        self.assertFalse(self.call("update_node", name="W1", summary="Outside the profile")["ok"])
        self.assertFalse(self.call("update_node", name="사용자상-law", summary="Not editable")["ok"])
        public = self.request("tools/call", {"name": "search", "arguments": {"query": "Night transit"}})
        self.assertNotIn("Night transit", str(public))

    def test_unassigned_worker_cannot_collect_after_stop(self):
        from osk import person_review, person_setup, write
        v = self.vault
        with core.mutation_lock(v):
            jobs = [{"key": "demo", "pending_refs": ["x"]}]
            since = person_setup.assign_refs(v, jobs)
            key = person_setup.prepare_locked(v, {"scope_jobs": jobs}, since)
        self.assertEqual(key, "demo")
        write.update_node(v, "User Profile-law", old_text=person_review.EN_DECLARATION, new_text="Stopped")
        self.env.update(OSK_GROWTH_WORKER="1", OSK_PERSON_REVIEW="")
        self.start("--tools-only")
        self.request("tools/call", {"name": "search", "arguments": {"query": "Lunch"}})
        made = self.call("create_node", title="Lunch", body="Lunch", summary="Lunch",
                         drafter="agent", space=f"{v.person}/User Profile")
        self.assertFalse(made["ok"])
        self.assertFalse(self.call("update_node", name="User Profile-law", old_text="Stopped",
                                   new_text=person_review.EN_DECLARATION)["ok"])
        self.assertFalse(person_review.active_profile(v))

    def test_profile_moves_stay_in_the_active_profile(self):
        from osk import person_review, write
        v = self.vault
        profile, diary = f"{v.person}/사용자상", f"{v.person}/일지"
        for space, title, body in [
                (profile, "사용자상", "[[사용자상-law]]"),
                (profile, "사용자상-law", person_review.DECLARATION),
                (profile, "Train", "A short walk."),
                (profile + "/Trips", "Trips", "Destinations."),
                (diary, "일지", "My journal."),
                (diary, "Visit", "A late train."),
                (diary + "/Plans", "Plans", "Next visit.")]:
            (v.root / space).mkdir(parents=True, exist_ok=True)
            write.create_node(v, title, title, body, "agent", space=space)
        self.env.update(OSK_GROWTH_WORKER="1", OSK_PERSON_REVIEW=person_review.ORGANIZATION + "trips")
        self.start("--tools-only", expected_tools=15)
        self.assertFalse(self.call("rename_node", old_title="Train", new_title="Transit")["ok"])
        law = self.call("read_node", name="사용자상-law")
        self.assertFalse(self.call("move_nodes", names=["Train"], dest_space=diary)["ok"])
        self.assertFalse(self.call("move_nodes", names=["Train", "Visit"], dest_space=profile + "/Trips")["ok"])
        self.assertTrue((v.root / profile / "Train.md").is_file())
        self.assertFalse(self.call("rename_node", old_title="Visit", new_title="Review")["ok"])
        self.assertFalse(self.call("rename_node", old_title=law["id"], new_title="Old law")["ok"])
        self.assertFalse(self.call("move_nodes", names=["사용자상-law"], dest_space=profile + "/Trips")["ok"])
        self.assertFalse(self.call("move_cluster", name="Plans", new_name="Travel")["ok"])
        self.assertFalse(self.call("move_cluster", name="Trips", dest_parent=diary)["ok"])
        self.assertTrue(self.call("move_cluster", name="Trips", new_name="Travel")["ok"])
        self.assertTrue(self.call("move_nodes", names=["Train"], dest_space=profile + "/Travel")["ok"])
        self.assertTrue(self.call("rename_node", old_title="Train", new_title="Transit")["ok"])
        self.assertTrue((v.root / profile / "Travel/Transit.md").is_file())
        self.edit(person_review.law_path(v), person_review.DECLARATION, "Stopped")
        self.assertFalse(self.call("move_nodes", names=["Transit"], dest_space=profile)["ok"])

    def test_person_review_uses_ordinary_mcp(self):
        from osk import (conversation_capture, conversation_state, growth, growth_reviews,
                         integration, person_review)

        # Exercise the published server itself, without the proxy tests' inspection hook.
        shutil.copyfile(ENGINE / "mcp_server.py", self.server)
        sid = "pair"
        transcript = self.root.parent / "pair.jsonl"
        rows = []
        for i, (user, answer) in enumerate([
            ("Review both open changes.", "Reviewed A and B."),
            ("Recheck.", "Rechecked A."),
            ("B too.", "Rechecked B."),
        ], 1):
            for role, text in (("user", user), ("assistant", answer)):
                message = dict(role=role, content=text)
                if role == "assistant":
                    message.update(id=f"reply-{i}", stop_reason="end_turn",
                                   content=[dict(type="text", text=text)])
                rows.append(dict(sessionId=sid, type=role, uuid=f"{role}-{i}", message=message))
        transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        captured = conversation_capture.capture(self.vault, "claude", sid, str(transcript),
                                                "pair", space="00_Scope/W1")
        self.assertTrue(captured.get("ok"), captured)
        job = integration.prompt(self.vault, "claude", sid, include_organization=False)
        plan = dict(scope_jobs=[job], candidates=[], organization_jobs=[], manifest="person-integration")
        self.assertFalse(person_review.job_key(self.vault, plan))
        space = self.root / self.vault.person / person_review.FACET
        space.mkdir()
        sample = (self.root / "00_Scope/W1/W1.md").read_text(encoding="utf8")
        hub = sample.replace("zzzz-w1ix", "zzzz-p001").replace("W1", space.name)
        (space / "선호.md").write_text(hub + "\n[[선호-law]]\n", encoding="utf8")
        law = sample.replace("zzzz-w1ix", "zzzz-p002").replace("# W1", "# 선호-law")
        law = law.split("# 선호-law")[0] + "# 선호-law\n\n" + person_review.DECLARATION
        (space / "선호-law.md").write_text(law, encoding="utf8")
        self.assertEqual(person_review.job_key(self.vault, plan), job["key"])
        mixed = dict(plan, scope_jobs=[job, job])
        self.assertFalse(person_review.job_key(self.vault, mixed))
        guidance = person_review.guidance(self.vault)
        self.assertIn("search_person", guidance)
        self.assertEqual(growth.prompt(self.vault, plan).count(guidance), 1)
        self.assertNotIn("search_person", growth.prompt(self.vault, mixed))
        self.env.update(OSK_GROWTH_WORKER="1", OSK_PERSON_REVIEW=person_review.job_key(self.vault, plan),
                        OSK_PERSON_REFS=json.dumps(dict.fromkeys(job["pending_refs"])))
        self.start("--tools-only", expected_tools=15)
        def search(name):
            return self.request("tools/call", {"name": name, "arguments": {"query": "recheck"}})["result"]

        self.assertTrue(search("search_person").get("isError"))
        self.assertNotIn("person_brief", self.call("read_node", name="선호-law", view="outline"))
        self.assertTrue(search("search_person").get("isError"))
        result = self.call("read_node", name="선호-law", view="full")
        self.assertEqual(result["person_brief"]["contents"]["count"], 0)
        self.assertFalse(search("search_person").get("isError"))
        conversation = "claude/" + sid
        raw = self.call("read_cited", conversation=conversation, through=job["through"])
        self.assertIn("B too.", str(raw))
        ref = self.call("cite_round", conversation=conversation, turn="user-2", note="Only A.")["round_ref"]
        proof = {"key": job["key"] + ":first", "sources": [ref]}
        title = "Recheck outstanding changes"
        create = dict(title=title, body="The user issued a brief recheck request.", drafter="gpt-6",
                      space=f"{self.vault.person}/선호", distill=proof)
        too_long = self.call("create_node", **create, summary="x" * 81)
        self.assertFalse(too_long["ok"], too_long)
        self.assertIn("81", str(too_long))
        made = self.call("create_node", **create, summary="A brief follow-up")
        self.assertTrue(made["ok"], made)
        self.assertIn(title, str(search("search_person")))
        self.assertNotIn(title, str(search("search")))
        second = self.call("cite_round", conversation=conversation, turn="user-3")["round_ref"]
        delta = {"key": job["key"] + ":both", "sources": [second]}
        before = self.call("read_node", name=title)
        self.assertEqual(self.call("read_node", name=title, view="full"), before)
        updated = self.call("update_node", name=title, old_text="a brief recheck request.",
                            new_text="a brief recheck request and then named B. Both may still be in scope."
                                     "\n\n## Review question\nWhat if A was closed?",
                            summary="A short follow-up may cover both open changes", distill=delta)
        self.assertTrue(updated["ok"], updated)
        self.assertNotEqual(before["hash"], self.call("read_node", name=title)["hash"])
        self.assertEqual(self.call("read_cited", node=title)["total"], 2)
        latest = self.call("read_node", name=title)
        first = self.call("cite_round", conversation=conversation, turn="user-1")["round_ref"]
        held = {"key": job["key"] + ":scope", "sources": [first],
                "covered_by": "Both may still be in scope."}
        self.assertTrue(self.call("update_node", name=title, distill=held)["ok"])
        self.assertEqual(self.call("read_node", name=title)["hash"], latest["hash"])
        self.assertEqual(self.call("read_cited", node=title)["total"], 3)
        brief = self.call("read_node", name="선호-law")["person_brief"]
        self.assertEqual(brief["open_questions"][0]["question"], "What if A was closed?")
        self.assertEqual(brief["recent"][0]["title"], title)
        output = self.root.parent / "review.json"
        entry = dict(key=job["key"], outcome="preserved", reason="The correction changed the scope.",
                     # Only the current revision can close the review. The earlier draft stays in the ledger.
                     targets=[{"key": p["key"]} for p in (delta, held)])
        output.write_text(json.dumps({"osk_reviews": {"manifest": plan["manifest"], "domain": [],
                                                     "scope": [entry]}}), encoding="utf8")
        applied = growth_reviews.apply_final_reviews(self.vault, output, plan)
        path = conversation_state.state_path(self.vault, "claude", sid)
        state = conversation_state.load_state(self.vault, path, "claude", sid)
        self.assertEqual(state["reviewed_count"], 3, applied)
        self.assertEqual(len(state["reviews"][-1]["receipts"]), 2)
        # A new profile folder supersedes the statute already read by this worker.
        profile = space.parent / person_review.PROFILE
        profile.mkdir()
        stale = {"key": job["key"] + ":stale", "sources": [ref]}
        update = self.call("update_node", name=title, old_text="Both may still be in scope.",
                           new_text="Both are settled.", distill=stale)
        self.assertFalse(update["ok"], update)
        late = dict(create, title="Late entry", distill=dict(stale, key=job["key"] + ":late"))
        self.assertFalse(self.call("create_node", **late, summary="Late entry")["ok"])
        self.assertFalse((space / "Late entry.md").exists())
        self.assertEqual(self.call("read_node", name=title)["hash"], latest["hash"])
        self.assertTrue(self.call("create_node", title="Scope work", summary="Current project",
                                  body="Still in scope.", space="00_Scope/W1", drafter="gpt-6")["ok"])
        profile.rmdir()
        person_review.law_path(self.vault).write_text(sample, encoding="utf8")
        self.assertTrue(search("search_person").get("isError"))
        stopped = self.call("update_node", name=title, summary="Do not save", distill=delta)
        self.assertFalse(stopped["ok"])

    def test_profile_recheck_closes_only_the_assigned_pair(self):
        from osk import graph, growth, growth_plan, person_review, rechecks, write
        v = self.vault
        space = f"{v.person}/사용자상"
        (v.root / space).mkdir()
        for title, body in [("사용자상", "[[사용자상-law]]"), ("사용자상-law", person_review.DECLARATION),
                            ("Journey", "An early train."), ("Stay", "A quiet room.")]:
            write.create_node(v, title, title, body, "agent", space=space)
        saved = write.create_node(v, "Travel", "Travel", "Stay close.", "agent", space=space,
                                  edges={"derived-from": ["Journey", "Stay"]})
        rechecks.ensure_baseline(v)
        write.update_node(v, "Journey", old_text="early", new_text="evening")
        job, = growth_plan.pick_rechecks(v, graph.Index(v), 3)

        def worker(vault, command, text, env, cwd, timeout, directory):
            self.env.update({k: val for k, val in env.items() if k.startswith("OSK_")})
            self.start("--tools-only")
            check = dict(name="Travel", rechecked=["Journey"])
            self.assertFalse(self.call("update_node", **check)["ok"])
            self.call("read_node", name="사용자상-law")
            self.call("read_node", name="Travel")
            self.call("read_node", name="Journey")
            self.assertFalse(self.call("update_node", name="Travel", rechecked=["Stay"])["ok"])
            self.assertFalse(self.call("update_node", name="Travel", summary="Unassigned")["ok"])
            closed = self.call("update_node", **check)
            self.assertEqual(closed.get("rechecked"), [job["target"]], closed)
            self.assertEqual(core.sha256_file(v.root / saved["path"]), saved["new_hash"])
            self.assertIn("사용자상-law", text)
            self.edit(person_review.law_path(v), person_review.DECLARATION, "Stopped")
            self.assertFalse(self.call("update_node", **check)["ok"])
            (directory / "stdout.txt").write_text("", encoding="utf8")
            return None, 0, None

        with mock.patch.object(growth, "_launch", worker):
            growth.run(v, [sys.executable, "-c", "pass"], queues=["recheck_jobs"], capture=False)
        self.assertEqual(growth_plan.recheck_status(v, job, graph.Index(v))["status"], "complete")
        write.update_node(v, "Stay", old_text="quiet", new_text="shared")
        self.assertFalse(growth_plan.pick_rechecks(v, graph.Index(v), 3))
        self.edit(person_review.law_path(v), "Stopped", person_review.DECLARATION)
        self.assertEqual([j["target"] for j in growth_plan.pick_rechecks(v, graph.Index(v), 3)], ["[[Stay]]"])

    def test_a_loop_job_may_close_what_its_profile_notes_cite_inside_the_loop(self):
        # Plan -> Travel (profile) -> Memo -> Plan. The job names Plan and Memo; Travel sits between them.
        from osk import graph, growth, growth_plan, person_review, rechecks, write
        v = self.vault
        space = f"{v.person}/{person_review.PROFILE}"
        (v.root / space).mkdir()
        for title, body, folder, bases in [
                ("User Profile", "[[User Profile-law]]", space, None), ("User Profile-law", person_review.DECLARATION, space, None),
                ("Stay", "A quiet room.", space, None), ("Plan", "Go by train.", "00_Scope/W1", None),
                ("Travel", "Prefers trains.", space, ["Plan", "Stay"]), ("Memo", "Book trains.", "00_Scope/W1", ["Travel"])]:
            made = write.create_node(v, title, title, body, "agent", space=folder,
                                     edges={"derived-from": bases} if bases else None)
            self.assertTrue(made["ok"], made)
        write.update_node(v, "Plan", add_edges={"derived-from": ["Memo"]})
        write.update_node(v, "Plan", old_text="train", new_text="bus")
        write.update_node(v, "Travel", old_text="trains", new_text="buses", rechecked=["Plan"])
        write.update_node(v, "Memo", old_text="trains", new_text="buses", rechecked=["Travel"])
        jobs = lambda: growth_plan.pick_rechecks(v, graph.Index(v), 9)
        job, = jobs()
        self.assertEqual((job["node"], job["loop"], job["statute"]), ("Plan", ["Memo", "Plan", "Travel"], "User Profile-law"))
        # Stopped, nobody rechecks Travel: the chain ends there and Plan is an ordinary recheck.
        self.edit(person_review.law_path(v), person_review.DECLARATION, "Stopped")
        stopped, = jobs()
        self.assertEqual((stopped["node"], stopped["loop"], stopped.get("statute")), ("Plan", [], None))
        self.edit(person_review.law_path(v), "Stopped", person_review.DECLARATION)

        def worker(vault, command, text, env, cwd, timeout, directory):
            self.env.update({k: val for k, val in env.items() if k.startswith("OSK_")})
            self.start("--tools-only")
            for name in ("User Profile-law", "Plan", "Travel", "Memo"):
                self.call("read_node", name=name)
            # corrected in one call and closed in the next: the session remembers that it was one correction
            self.assertTrue(self.call("update_node", name="Plan", old_text="bus", new_text="night bus")["ok"])
            self.assertEqual(self.call("update_node", name="Plan", rechecked=["Memo"]).get("rechecked"), ["[[Memo]]"])
            self.assertEqual(core.ledger_read(rechecks.ledger_path(v))[-1]["result"], "updated")
            # the profile note's other basis is not part of the loop
            self.assertFalse(self.call("update_node", name="Travel", rechecked=["Stay"])["ok"])
            self.assertFalse(self.call("update_node", name="Travel", old_text="buses", new_text="night buses")["ok"])
            self.assertFalse(self.call("update_node", name="Stay", old_text="quiet", new_text="shared")["ok"])
            self.call("read_node", name="Plan")
            settled = self.call("update_node", name="Travel", old_text="buses", new_text="night buses", rechecked=["Plan"])
            self.assertEqual(settled.get("rechecked"), ["[[Plan]]"], settled)
            self.call("read_node", name="Travel")
            self.assertTrue(self.call("update_node", name="Memo", rechecked=["Travel"])["ok"])
            (directory / "stdout.txt").write_text("", encoding="utf8")
            return None, 0, None

        with mock.patch.object(growth, "_launch", worker):
            growth.run(v, [sys.executable, "-c", "pass"], queues=["recheck_jobs"], capture=False)
        self.assertFalse(rechecks.report(v, graph.Index(v)))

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
            with core.device_lock(self.vault), self.assertRaisesRegex(Busy, "vault_locked"):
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
