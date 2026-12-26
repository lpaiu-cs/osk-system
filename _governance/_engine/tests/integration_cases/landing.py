"""대화 포착과 검토의 수트의 한 갈래: 착지와 프로젝트 키 — 대화가 어느 scope에 놓이는가.

`tests/test_integration.py`의 `IntegrationTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from integration_cases.support import claude_round, ENGINE, evidenced, ROOT, TMP, VAULT
from osk import (core, integration as it, raw, scope_memory, write, conversation_capture,  # noqa: E402
                 conversation_cite, conversation_review, conversation_state)  # noqa: E402


class LandingCases:
    def test_scope_routing_changes_are_recorded_and_same_scope_keys_resume(self):
        self.transcript(claude_round(self.sid, 1))
        first = self.capture()
        write.bind_session(VAULT, self.sid + "-renamed", "Capture")
        resumed = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid + "-renamed")
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(first["pending_refs"], resumed["pending_refs"])
        write.alias_session(VAULT, self.sid + "-alias", self.sid + "-renamed")
        self.assertTrue(conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid + "-alias")["ok"])
        refused = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid + "-elsewhere", "00_Scope/W1")
        self.assertFalse(refused["ok"])
        self.assertTrue(conversation_capture.status(VAULT, "claude", self.sid)["capture_pending"])
        self.assertIn("scope changed", conversation_capture.status(VAULT, "claude", self.sid)["capture_error"])
        self.assertEqual(first["pending_refs"], refused["pending_refs"])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid + "-renamed")["ok"])

    def test_capture_normalizes_saved_and_requested_scope(self):
        self.transcript(claude_round(self.sid, 1))
        first = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), "capture-tests", "00_Scope/Capture/")
        self.assertTrue(first["ok"], first)
        # Also repair a successful cursor written with the previous spelling.
        path = conversation_state.state_path(VAULT, "claude", self.sid)
        state = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(state["space"], "00_Scope/Capture")
        state["space"] = "00_Scope/Capture/"
        path.write_text(json.dumps(state), encoding="utf-8")
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2))
        resumed = self.capture()
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(resumed["appended"], 1)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["space"], "00_Scope/Capture")

    def test_rejected_first_landing_does_not_pin_the_conversation(self):
        # A scope other than the key's primary is a legitimate landing now (Bylaws §3 10): it pins
        # the conversation's review context without touching the binding.
        self.transcript(claude_round(self.sid + "w", 1))
        other = conversation_capture.capture(VAULT, "claude", self.sid + "w", str(self.path), "capture-tests", "00_Scope/W1")
        self.assertTrue(other["ok"], other)
        self.assertEqual(other["space"], "00_Scope/W1")
        self.assertEqual(write.resolve_session(VAULT, "capture-tests"), "Capture")
        # 고정한 착지가 검토 문맥이다 — 허브 트리와 scope_brief 확인은 W1이지 주된 scope Capture가 아니다(#191 리뷰 2차)
        review = it.prompt(VAULT, "claude", self.sid + "w", include_organization=False)
        self.assertTrue(review["hub_tree"].startswith("- 00_Scope/W1 "), review["hub_tree"])
        pinned = scope_memory.replace(VAULT, "capture-tests", "- pinned scope brief", space="00_Scope/W1")
        conversation_review.acknowledge(VAULT, "claude", self.sid + "w", review["through"], "scope_brief", "fixture",
                       targets=[{"text": "pinned scope brief"}])
        self.assertEqual(conversation_capture.status(VAULT, "claude", self.sid + "w")["reviewed_rounds"], 1)
        scope_memory.replace(VAULT, "capture-tests", "", pinned["hash"], "00_Scope/W1")      # 다른 시험에 남기지 않는다
        write.unbind_session(VAULT, "capture-tests", "W1", "fixture")
        for n, space in enumerate(("00_Scope/Absent", "Capture")):
            sid = self.sid + str(n)
            self.transcript(claude_round(sid, 1))
            rejected = conversation_capture.capture(VAULT, "claude", sid, str(self.path), "capture-tests", space)
            self.assertFalse(rejected["ok"], rejected)
            self.assertTrue(rejected["capture_pending"])
            self.assertEqual(rejected["captured_rounds"], 0)
            state = json.loads(conversation_state.state_path(VAULT, "claude", sid).read_text(encoding="utf-8"))
            self.assertIsNone(state["space"])
            self.assertFalse(raw.record_path(VAULT, "Capture", rejected["record"]).exists())
            resumed = conversation_capture.capture(VAULT, "claude", sid, str(self.path), "capture-tests")
            self.assertTrue(resumed["ok"], resumed)
            self.assertEqual(resumed["appended"], 1)


    def test_unbound_conversation_can_choose_a_stable_session_without_binding_generic_key(self):
        self.transcript(claude_round(self.sid, 1))
        generic = self.sid + '-unbound'
        # Tracking does not wait for a landing (#179): the turns are tracked and nothing is bound.
        tracked = conversation_capture.capture(VAULT, 'claude', self.sid, str(self.path), generic)
        self.assertTrue(tracked['ok'], tracked)
        self.assertEqual((tracked['captured_rounds'], tracked['space']), (1, None))
        captured = conversation_capture.capture(VAULT, 'claude', self.sid, str(self.path), 'capture-tests', '00_Scope/Capture')
        self.assertTrue(captured['ok'], captured)
        self.assertEqual(captured['captured_rounds'], 1)
        self.assertIsNone(write.resolve_session(VAULT, generic))
        resumed = conversation_capture.hook_capture(VAULT, {'harness': 'claude', 'session_id': self.sid}, generic)
        self.assertTrue(resumed['ok'], resumed)
        self.assertEqual(resumed['session'], 'capture-tests')
        self.assertIsNone(write.resolve_session(VAULT, generic))
        other = conversation_capture.capture(VAULT, 'claude', self.sid + '-other', str(self.path), generic)
        self.assertFalse(other['ok'])
        self.assertIsNone(conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'claude', self.sid + '-other'),
                                  'claude', self.sid + '-other')['space'])
        self.assertFalse(conversation_capture.capture(VAULT, 'claude', self.sid, str(self.path), generic, '00_Scope/W1')['ok'])


    def test_unbound_incomplete_capture_retains_explicit_landing_for_catchup(self):
        self.transcript(claude_round(self.sid, 1, finished=False))
        pending = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/Capture")
        self.assertTrue(pending["capture_pending"])
        self.assertEqual(pending["capture_recovery"]["state"], "pending")
        self.assertEqual(it.prompt(VAULT, "claude", self.sid, include_organization=False)["raw_review"]["state"], "none")
        self.assertIsNone(write.resolve_session(VAULT, self.sid))
        self.transcript(claude_round(self.sid, 1))
        done = it.catchup(VAULT, 100)
        capture = next(c for c in done["captures"] if c["conversation_id"] == self.sid)
        self.assertEqual((capture["ok"], capture["appended"]), (True, 1))
        # Tracking writes nothing, so it binds nothing; citing writes the one root record and binds nothing
        # either — only a node written with a space adds that scope to the project's binding.
        self.assertIsNone(write.resolve_session(VAULT, self.sid))
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 1")
        self.assertTrue(cited["round_ref"].startswith("_cited/.records/"), cited)
        self.assertIsNone(write.resolve_session(VAULT, self.sid))
        self.assertEqual(conversation_capture.status(VAULT, "claude", self.sid)["space"], "00_Scope/Capture")   # the explicit landing stays

    def test_an_unlanded_conversation_is_tracked_and_its_first_citation_lands_it(self):
        key = self.sid + "-key"
        self.forget(self.sid)
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2))
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key)
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["captured_rounds"], st["space"]), (2, None))
        self.assertIsNone(write.resolve_session(VAULT, key))       # tracking writes nothing and binds nothing
        self.assertIn("Bylaws §3(9)", it.prompt(VAULT, "claude", self.sid, include_organization=False)["text"])
        # Citing needs no landing: the record is the one root `_cited/` (Constitution art. 4 §3).
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 1")
        self.assertTrue(cited["round_ref"].startswith("_cited/.records/"), cited)
        self.assertIsNone(conversation_capture.status(VAULT, "claude", self.sid)["space"])
        self.assertIsNone(write.resolve_session(VAULT, key))
        self.assertEqual(conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 2", space="00_Scope/W1")["path"],
                         cited["path"])                   # any named space: the same record
        # A node written with a space adds that scope to the project's binding without making it
        # primary (Mechanism §6-2 6); the primary scope is designated.
        if not (ROOT / "00_Scope/Capture/Capture.md").exists():        # a cluster's first node is its hub
            write.create_node(VAULT, "Capture", "Capture 허브", "시험 scope", "gpt-6-astra", space="00_Scope/Capture")
        made = write.create_node(VAULT, self.sid + " node", "summary", "body", "gpt-6-astra",
                                 session=key, space="00_Scope/Capture")
        self.assertTrue(made["ok"], made)
        self.assertEqual((made["bound_scope"], write.bindings(VAULT, key)["scopes"], write.resolve_session(VAULT, key)),
                         ("Capture", ["Capture"], None))
        with self.assertRaisesRegex(write.WriteError, "has no primary scope"):
            write.create_node(VAULT, self.sid + " node 2", "summary", "body", "gpt-6-astra", session=key)
        review = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        self.assertIn("no primary scope", review["text"])
        # 결속 지정이 실패하면 검토도 남지 않는다 — 같은 through로 재시도한다(#191 리뷰 P2)
        from unittest import mock as _mock
        with _mock.patch.object(write, "set_primary", side_effect=OSError("ledger refused")):
            with self.assertRaises(OSError):
                conversation_review.acknowledge(VAULT, "claude", self.sid, review["through"], "no_value", "fixture", primary_scope="00_Scope/Capture")
        self.assertEqual(conversation_capture.status(VAULT, "claude", self.sid)["reviewed_rounds"], 0)
        self.assertIsNone(write.resolve_session(VAULT, key))
        conversation_review.acknowledge(VAULT, "claude", self.sid, review["through"], "no_value", "fixture", primary_scope="00_Scope/Capture")
        self.assertEqual(write.resolve_session(VAULT, key), "Capture")
        self.assertTrue(write.create_node(VAULT, self.sid + " node 2", "summary", "body", "gpt-6-astra", session=key)["ok"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS directory spellings")
    def test_one_off_chat_under_aliased_codex_root_ignores_project_binding(self):
        from osk import workspaces
        from scripts.hooks import claude_session_start as hook
        from integration_cases.support import codex_round
        home = Path(TMP.name) / self.sid
        chat = home / "Documents/Codex/2026-12-26/new-chat"
        alias = home / "Documents/codex/2026-12-26/new-chat"
        chat.mkdir(parents=True)
        if not alias.exists() or not chat.samefile(alias):
            self.skipTest("A case-sensitive volume")
        self.addCleanup(workspaces._here.clear)
        write.bind_session(VAULT, "new-chat", "W1", "unrelated project")
        self.addCleanup(write.unbind_session, VAULT, "new-chat", "W1", "fixture")
        with mock.patch.dict(os.environ, HOME=str(home)):
            key = hook.session_key(VAULT, str(alias))
            self.transcript([{"type": "session_meta", "payload": {"id": self.sid, "cwd": str(alias)}},
                             *codex_round(1)])
            state = conversation_capture.capture(VAULT, "codex", self.sid, str(self.path), key)
            self.assertTrue(state["ok"], state)
            self.assertEqual((state["workspace"]["one_off"], state["space"]), (True, None))
            self.assertTrue(workspaces.unbound(hook.session_key(VAULT, str(home / "DOCUMENTS"))))
            (chat / ".git").mkdir()
            self.assertIsNone(workspaces.judge(VAULT, "codex", str(alias)))

    def test_no_project_handles_are_isolated_even_if_hook_and_mcp_cwds_differ(self):
        from osk import harness, workspaces
        from scripts.hooks import claude_session_start as hook
        self.addCleanup(workspaces._here.clear)
        home = Path(TMP.name) / self.sid
        cfg, dedicated = home / ".gemini/config", home / "Documents/config"
        other = home / "relocated"
        for folder in (cfg, dedicated, other):
            folder.mkdir(parents=True)
        write.bind_session(VAULT, "config", "Capture", "a different project of the same name")
        before = VAULT.routing.read_bytes()
        given = {"harness": "antigravity", "conversationId": self.sid, "cwd": str(cfg),
                 "transcriptPath": str(self.path)}

        def key_for(paths, **extra):
            return hook.hook_key(VAULT, harness.normalize({**given, "workspacePaths": paths, **extra}))

        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.object(workspaces, "_redirected_folders", return_value=[other]):
            key = key_for([])
            self.assertTrue(workspaces.unbound(key))
            self.assertNotEqual(key, key_for([], conversationId=self.sid + "-other"))
            for paths in (None, [], [None], [""], [" "], ["relative"], [str(dedicated), str(other)],
                          [str(cfg)], [str(home)], [str(other)], [home.anchor],
                          *([str(home / p)] for p in ("Desktop", "Documents", "Downloads"))):
                self.assertEqual(key_for(paths), key, paths)
            self.assertEqual(key_for([], cwd=str(dedicated)), key)
            self.assertEqual(hook.hook_key(VAULT, harness.normalize(given)), key)
            self.assertEqual(hook.hook_key(VAULT, harness.normalize({k: v for k, v in given.items()
                                                                   if k != "cwd"})), key)
            self.assertEqual(key_for([str(dedicated)]), "config")
            self.assertEqual(write.resolve_session(VAULT, "config"), "Capture")
            # A repository at a generic root does not make that root a project.
            (cfg / ".git").mkdir()
            self.assertEqual(key_for([str(cfg)]), key)
            # The MCP process may run in .gemini/config while the project is Documents/config.
            self.assertEqual(write.resolve_session(VAULT, "config"), "Capture")
            st = conversation_capture.hook_land(VAULT, harness.normalize({**given, "workspacePaths": []}), key)
            self.addCleanup(conversation_state.state_path(VAULT, "antigravity", self.sid).unlink, missing_ok=True)
            self.assertTrue(st["workspace"]["no_project"], st)
            self.assertIsNone(st["space"])

        # The MCP process knows only the handle supplied to the model.
        workspaces.enter(VAULT, str(dedicated))
        self.assertIsNone(write.resolve_session(VAULT, key))
        with self.assertRaises(write.WriteError):
            write.bind_session(VAULT, key, "W1")
        with self.assertRaises(write.WriteError):
            write.alias_session(VAULT, "config", key)
        with self.assertRaises(write.WriteError):
            write.unbind_session(VAULT, key, "W1")
        with self.assertRaisesRegex(write.WriteError, "one-off working folder"):
            write.create_node(VAULT, self.sid + " node", "summary", "body", "gpt-6-astra", session=key)
        space = "00_Scope/W1"
        node = write.create_node(VAULT, self.sid + " node", "summary", "body", "gpt-6-astra",
                                 session=key, space=space)
        self.assertEqual(node["binding"]["state"], "not_bound")
        memory = scope_memory.read(VAULT, key, space=space)
        edited = scope_memory.replace(VAULT, key, "- one chat", memory["hash"], space)
        self.assertTrue(edited["ok"], edited)
        scope_memory.replace(VAULT, key, memory["text"], edited["hash"], space)
        self.assertEqual(VAULT.routing.read_bytes(), before)

    def test_no_project_transition_drops_only_the_previous_binding_landing(self):
        from osk import workspaces
        write.bind_session(VAULT, "config", "Capture")
        before = VAULT.routing.read_bytes()
        primary, other = "00_Scope/Capture", "00_Scope/W1"
        for case, selected, expected in (("legacy-auto", None, None), ("legacy-other", other, other),
                                         ("legacy-one-off", primary, primary),
                                         ("auto", None, None), ("explicit", primary, primary)):
            with self.subTest(case=case):
                sid = self.sid + case
                path = conversation_state.state_path(VAULT, "antigravity", sid)
                self.addCleanup(path.unlink, missing_ok=True)
                env = {"harness": "antigravity", "session_id": sid, "transcript_path": str(self.path)}
                first = conversation_capture.hook_land(VAULT, {**env, "space": selected}, "config")
                self.assertEqual(first["space"], selected or primary)
                if case.startswith("legacy"):
                    state = conversation_state.load_state(VAULT, path, "antigravity", sid)
                    state.pop("space_from_binding", None)
                    state["workspace"] = {"one_off": case == "legacy-one-off"}
                    conversation_state.save_state(path, state)
                handle = workspaces.unbound_key("antigravity/" + sid)
                resumed = conversation_capture.hook_land(VAULT, env, handle)
                self.assertEqual((resumed["session"], resumed["space"]), (handle, expected))
                chosen = conversation_capture.hook_land(VAULT, {**env, "space": primary}, handle)
                self.assertEqual(chosen["space"], primary)
                self.assertEqual(conversation_capture.hook_land(VAULT, env, handle)["space"], primary)
        self.assertEqual(VAULT.routing.read_bytes(), before)

    def test_catchup_does_not_turn_an_automatic_landing_into_an_explicit_choice(self):
        from osk import workspaces
        self.forget(self.sid)
        self.transcript(claude_round(self.sid, 1, finished=False))
        self.assertEqual(self.capture()["space"], "00_Scope/Capture")
        self.transcript(claude_round(self.sid, 1))
        self.assertTrue(any(c["conversation_id"] == self.sid and c["appended"] for c in it.capture_known(VAULT)["captures"]))
        handle = workspaces.unbound_key("claude/" + self.sid)
        resumed = conversation_capture.capture(VAULT, "claude", self.sid, None, handle)
        self.assertIsNone(resumed["space"])
        review = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        self.assertFalse(review["hub_tree"])

    def test_no_project_capture_survives_detached_worker_and_resumed_chat(self):
        from osk import workspaces
        self.forget(self.sid)
        home = Path(TMP.name) / self.sid
        home.mkdir()
        self.transcript([{**r, "cwd": str(home)} for r in claude_round(self.sid, 1)])
        write.bind_session(VAULT, home.name, "Capture")
        before = VAULT.routing.read_bytes()
        with mock.patch.object(Path, "home", return_value=home):
            st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), home.name)
        self.assertTrue(st["ok"], st)
        self.assertIsNone(st["space"])
        self.assertTrue(workspaces.unbound(st["session"]))
        again = conversation_capture.capture(VAULT, "claude", self.sid, None, home.name, "00_Scope/W1")
        self.assertEqual((again["space"], again["session"]), ("00_Scope/W1", st["session"]))
        self.assertEqual(VAULT.routing.read_bytes(), before)

    def test_a_one_off_workspace_key_is_neither_bound_nor_followed(self):
        from osk import workspaces
        root = Path(TMP.name) / f"{self.sid}-root"
        core.ledger_append(workspaces.ledger_path(VAULT), {"kind": "rule", "harness": "claude", "version": "2.1.281",
                                               "root": str(root), "shape": r"\d{4}-\d{2}-\d{2}/[^/]+"})
        self.addCleanup(workspaces.ledger_path(VAULT).unlink, missing_ok=True)
        key = self.sid + "-chat"

        def talk(sid, folder, version="2.1.281"):
            cwd = root / folder
            cwd.mkdir(parents=True, exist_ok=True)
            path = Path(TMP.name) / f"{sid}.jsonl"
            path.write_text("".join(json.dumps({**r, "cwd": str(cwd), "version": version}) + "\n"
                                    for r in claude_round(sid, 1)), encoding="utf-8")
            self.forget(sid)
            return conversation_capture.capture(VAULT, "claude", sid, str(path), key)

        # The key also names an ordinary scope elsewhere: a binding made before the rule, or a
        # repository folder of the same name. The one-off conversation does not follow it.
        write.bind_session(VAULT, key, "Capture", "a binding of the same name")
        st = talk(self.sid, f"2026-10-11/{key}")
        self.assertTrue(st["ok"], st)
        self.assertEqual((st["workspace"]["one_off"], st["space"]), (True, None))
        self.assertNotIn("warning", st["workspace"])
        rows = len(core.ledger_read(VAULT.routing))
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 1", space="00_Scope/W1")
        self.assertTrue(cited["round_ref"].startswith("_cited/.records/"), cited)   # the one root record
        self.assertNotIn("binding", cited)
        self.assertEqual(len(core.ledger_read(VAULT.routing)), rows)          # nothing bound
        self.assertIsNone(conversation_capture.status(VAULT, "claude", self.sid)["space"])            # citing pins no landing
        # An explicit landing at capture is this conversation's review context only.
        self.assertEqual(conversation_capture.capture(VAULT, "claude", self.sid, None, key, "00_Scope/W1")["space"], "00_Scope/W1")
        self.assertEqual(len(core.ledger_read(VAULT.routing)), rows)          # still nothing bound
        # The judgment belongs to the conversation, not to the key: elsewhere the key keeps its scope.
        self.assertEqual(write.resolve_session(VAULT, key), "Capture")
        self.assertIsNone(talk(self.sid + "-other", f"2026-10-12/{key}")["space"])
        # A write tool takes only a key; a process standing in the one-off folder does not bind it.
        self.addCleanup(workspaces._here.clear)
        workspaces.enter(VAULT, str(root / f"2026-10-11/{key}"))
        self.assertIsNone(write.resolve_session(VAULT, key))
        with self.assertRaisesRegex(write.WriteError, "one-off working folder"):
            write.create_node(VAULT, self.sid + " node", "summary", "body", "gpt-6-astra", session=key)
        workspaces.enter(VAULT, str(TMP.name))
        self.assertEqual(write.resolve_session(VAULT, key), "Capture")
        odd = talk(self.sid + "-odd", "artifacts/x")
        self.assertTrue(odd["workspace"]["one_off"])
        self.assertIn("does not match the expected pattern", odd["workspace"]["warning"])
        self.assertIn("version", talk(self.sid + "-newer", f"2026-10-13/{key}", "9.9.9")["workspace"]["warning"])
        self.assertNotIn("warning", talk(self.sid + "-patch", f"2026-10-13/{key}-p", "2.1.295")["workspace"])
        workspaces.add(VAULT, "claude", str(root), r"\d{4}-\d{2}-\d{2}/[^/]+", "9.9.0", "re-checked")
        self.assertNotIn("warning", talk(self.sid + "-rechecked", f"2026-10-13/{key}-r", "9.9.9")["workspace"])
        (root / "2026-10-14" / "repo" / ".git").mkdir(parents=True)
        self.assertFalse(talk(self.sid + "-repo", "2026-10-14/repo")["workspace"]["one_off"])

    def test_posix_one_off_defaults_require_both_the_exact_root_and_a_generated_shape(self):
        from osk import workspaces
        account, org = str(uuid.uuid4()), str(uuid.uuid4())
        for platform, support, ids in (("darwin", "Library/Application Support", account),
                                       ("linux", ".config", f"{account}/{org}")):
            home = Path(TMP.name) / platform
            with self.subTest(platform=platform), mock.patch.object(sys, "platform", platform), \
                    mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
                codex = home / "Documents/Codex"
                claude = home / support / "Claude/scratch-workspaces"
                ag = home / ".gemini/antigravity/playground"
                chat = codex / "2026-12-14/task-2"
                scratch = f"{ids}/scratch-2026-12-14-1f0e92"
                for harness, path in (("codex", chat / "sub"), ("codex", codex / "2026-12-14-test-prompt"),
                                      ("codex", codex / "2026-12-14/test-prompt"), ("claude", claude / scratch),
                                      ("antigravity", ag / "ecliptic-belt")):
                    got = workspaces.judge(VAULT, harness, str(path), "9.9.9") or {}
                    self.assertEqual((got.get("one_off"), got.get("harness")), (True, harness), path)
                    self.assertNotIn("warning", got)  # No locally verified version to compare.
                for path in (codex, codex / "my-project", codex / "2026-12-14", codex / "2026-12-14/Notes",
                             codex / "2026-14-99/task", home / "Codex/2026-12-14/task",
                             home / "scratch-workspaces" / scratch, claude / "my-project",
                             claude / "scratch-2026-12-14-1f0e92", ag / "notes", home / "playground/ecliptic-belt"):
                    self.assertIsNone(workspaces.judge(VAULT, "", str(path)), path)
                (chat / ".git").mkdir(parents=True)
                self.assertIsNone(workspaces.judge(VAULT, "", str(chat / "sub")))
                ag.mkdir(parents=True)
                (ag / ".git").write_text("gitdir: elsewhere", encoding="ascii")
                self.assertIsNone(workspaces.judge(VAULT, "", str(ag / "ecliptic-belt")))

    def test_the_engine_rules_know_both_claude_scratch_roots(self):
        # Claude desktop 3.16 (CLI 2.1.308) moved the Store install's scratch workspaces from
        # %APPDATA%/Claude into %LOCALAPPDATA%/Claude-Data/claude_<package>.
        if os.name != "nt":
            self.skipTest("the Store-specific Claude rule is a Windows path")
        from osk import workspaces
        tail = "/" + "/".join([str(uuid.uuid4()), str(uuid.uuid4()), "scratch-2026-10-27-269921"])
        with tempfile.TemporaryDirectory() as roaming, tempfile.TemporaryDirectory() as local, \
                mock.patch.dict(os.environ, {"APPDATA": roaming, "LOCALAPPDATA": local}):
            new = Path(local + "/Claude-Data/claude_pzs8sxrjxfjjc/scratch-workspaces" + tail)
            for cwd, version in ((roaming + "/Claude/scratch-workspaces" + tail, "2.1.281"),
                                 (str(new), "2.1.308"), (str(new / "chiikawa-addon"), "2.1.309")):
                got = workspaces.judge(VAULT, "claude", cwd, version) or {}
                self.assertEqual((got.get("one_off"), got.get("warning")), (True, None), cwd)
            self.assertIsNone(workspaces.judge(VAULT, "claude", local + "/Claude-Data/claude_pzs8sxrjxfjjc/claude-code"))
            # A new scratch conversation starts unlanded even if its key was bound before the rule.
            new.mkdir(parents=True)
            write.bind_session(VAULT, new.name, "Capture", "bound before the rule")
            self.transcript([{**r, "cwd": str(new), "version": "2.1.308"} for r in claude_round(self.sid, 1)])
            st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), new.name)
            self.assertEqual((st["workspace"]["one_off"], st["space"]), (True, None), st)

    def test_codex_workspace_rule_normalizes_extended_prefix_and_dash_shape(self):
        if os.name != "nt":
            self.skipTest("the engine's Codex rule is a Windows path")
        from osk import workspaces
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"USERPROFILE": home, "HOME": home}):
            base = Path(home) / "Documents" / "Codex"
            for rel in ("2026-10-10/new-chat", "2026-10-04/task-3/gameplay-audio-integration", "2026-12-03-demo"):
                cwd = base / rel
                cwd.mkdir(parents=True, exist_ok=True)
                got = workspaces.judge(VAULT, "codex", "\\\\?\\" + str(cwd.resolve()), "0.171.0-alpha.13.2") or {}
                self.assertEqual((got.get("one_off"), got.get("warning")), (True, None), rel)
            repo = base / "2026-12-03-repo"
            (repo / ".git").mkdir(parents=True, exist_ok=True)
            self.assertIsNone(workspaces.judge(VAULT, "codex", "\\\\?\\" + str(repo.resolve()), "0.171.0-alpha.13.2"))

    def test_a_subfolder_of_the_starting_folder_keeps_the_conversation_key(self):
        # #271: a conversation started outside Git moves into a subfolder; the hooks' key stays
        # the starting folder's, so the next capture is not refused as a changed scope.
        import importlib
        from osk import workspaces
        sys.path.insert(0, str(ENGINE / "scripts/hooks"))
        hook = importlib.import_module("claude_session_start")
        self.addCleanup(workspaces._here.clear)
        start = Path(TMP.name) / f"{self.sid}-brain"
        sub, elsewhere = start / "wiki/courses/em2", Path(TMP.name) / f"{self.sid}-other"
        sub.mkdir(parents=True)
        elsewhere.mkdir()
        self.transcript([{**r, "cwd": str(start)} for r in claude_round(self.sid, 1)]
                        + [{**r, "cwd": str(sub)} for r in claude_round(self.sid, 2)])
        key = lambda cwd: hook.session_key(VAULT, hook.project_cwd(
            {"harness": "claude", "session_id": self.sid, "transcript_path": str(self.path), "cwd": str(cwd)}))
        self.assertEqual((key(start), key(sub), key(elsewhere)), (start.name, start.name, elsewhere.name))
        self.assertEqual(hook.project_cwd({"cwd": str(sub)}), str(sub))       # no transcript: the hook's folder
        self.assertTrue(conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key(start))["ok"])
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key(sub))
        self.assertTrue(st["ok"], st)
        self.assertIsNone(st["capture_error"])
        # Another repository below the starting folder is its own project: a repository under the
        # Git-less start, and a submodule of the repository a conversation started in.
        g = lambda *a, cwd: subprocess.run(
            ["git", "-c", "user.name=x", "-c", "user.email=x@x.invalid", "-c", "protocol.file.allow=always", *a],
            cwd=cwd, check=True, capture_output=True, stdin=subprocess.DEVNULL)
        inner, parent, child = start / "tools/inner", Path(TMP.name) / f"{self.sid}-up", Path(TMP.name) / f"{self.sid}-lib"
        for p in (inner, parent, child):
            p.mkdir(parents=True)
            g("init", "-q", cwd=p)
            g("commit", "-q", "--allow-empty", "-m", p.name, cwd=p)
        g("submodule", "add", "-q", str(child), "vendor/lib", cwd=parent)
        self.assertEqual(key(inner), hook.session_key(VAULT, str(inner)))
        self.assertNotEqual(key(inner), start.name)
        self.transcript([{**r, "cwd": str(parent)} for r in claude_round(self.sid, 1)])
        lib = parent / "vendor/lib"
        self.assertEqual(key(parent / "vendor"), key(parent))                 # a plain folder of the repository
        self.assertEqual(key(lib), hook.session_key(VAULT, str(lib)))
        self.assertNotEqual(key(lib), key(parent))

    def test_a_resumed_copy_of_a_landed_one_off_conversation_keeps_its_landing(self):
        # A copy of a conversation landed only by its first citation starts unlanded. The parent's
        # turns stay the parent's, and the copy continues in the parent's landing (#184 review).
        from osk import workspaces
        root = Path(TMP.name) / f"{self.sid}-root"
        core.ledger_append(workspaces.ledger_path(VAULT), {"kind": "rule", "harness": "claude", "version": "2.1.281",
                                               "root": str(root), "shape": r"[a-z]+-[a-z]+"})
        self.addCleanup(workspaces.ledger_path(VAULT).unlink, missing_ok=True)
        cwd = root / "silver-gravity"
        cwd.mkdir(parents=True)
        parent = self.sid + "-parent"
        self.forget(parent, self.sid)
        rows = [{**r, "cwd": str(cwd)} for r in claude_round(parent, 1)]
        rows[0]["uuid"] = str(uuid.uuid4())
        self.transcript(rows)
        self.assertTrue(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "silver-gravity")["workspace"]["one_off"])
        # the parent lands by an explicit capture landing; its citation goes to the one root record
        self.assertEqual(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "silver-gravity", "00_Scope/W1")["space"],
                         "00_Scope/W1")
        conversation_cite.cite(VAULT, f"claude/{parent}", quote="question 1")
        self.transcript([dict(r, sessionId=self.sid) for r in rows]
                        + [{**r, "cwd": str(cwd)} for r in claude_round(self.sid, 2)])
        copied = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), "silver-gravity")
        self.assertTrue(copied["ok"], copied)
        self.assertEqual((copied["inherited_rounds"], copied["captured_rounds"], copied["space"]),
                         (1, 1, "00_Scope/W1"), copied)

    def test_a_resumed_copy_of_an_unlanded_one_off_conversation_takes_no_binding_of_its_key(self):
        # The parent's landing is the parent's, judged by its own workspace: a process outside
        # that folder (a catch-up) must not read a same-named repository key's binding as it.
        from osk import workspaces
        root = Path(TMP.name) / f"{self.sid}-root"
        core.ledger_append(workspaces.ledger_path(VAULT), {"kind": "rule", "harness": "claude", "version": "2.1.281",
                                               "root": str(root), "shape": r"[a-z]+-[a-z]+"})
        self.addCleanup(workspaces.ledger_path(VAULT).unlink, missing_ok=True)
        cwd = root / "amber-quartz"
        cwd.mkdir(parents=True)
        write.bind_session(VAULT, "amber-quartz", "W1", "a repository key of the same name")
        parent = self.sid + "-parent"
        self.forget(parent, self.sid)
        rows = [{**r, "cwd": str(cwd)} for r in claude_round(parent, 1)]
        rows[0]["uuid"] = str(uuid.uuid4())
        self.transcript(rows)
        self.assertIsNone(conversation_capture.capture(VAULT, "claude", parent, str(self.path), "amber-quartz")["space"])
        self.transcript([dict(r, sessionId=self.sid) for r in rows]
                        + [{**r, "cwd": str(cwd)} for r in claude_round(self.sid, 2)])
        copied = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), "amber-quartz")
        self.assertTrue(copied["ok"], copied)
        self.assertEqual((copied["inherited_rounds"], copied["captured_rounds"], copied["space"]),
                         (1, 1, None), copied)

    def test_a_person_only_conversation_cites_and_distills_into_person_space(self):
        from osk import distillation
        key = self.sid + "-key"
        self.forget(self.sid)
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2))
        conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key)
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 1")
        self.assertTrue(cited["round_ref"].startswith("_cited/.records/"), cited)   # the one root record
        self.assertIsNone(conversation_capture.status(VAULT, "claude", self.sid)["space"])
        self.assertIsNone(write.resolve_session(VAULT, key))
        self.assertIn("question 1", raw.read_round(VAULT, cited["round_ref"])["text"])
        hub = ROOT / "00_Person" / "Habits" / "Habits.md"
        hub.parent.mkdir(parents=True, exist_ok=True)
        hub.write_text('---\nid: "260801-zzzz-hbit"\ncreated: "2026-08-01 00:00 (KST)"\n'
                       'updated: "2026-08-01 00:00 (KST)"\nauthor: "agent"\ndrafter: "sonnet-5"\n'
                       'summary: "Person 시험 facet 허브"\n---\n\n# Habits\n\n시험 facet.\n', encoding="utf-8")
        job = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        made = distillation.create_node(VAULT, {"key": job["key"] + ":habit", "sources": [cited["round_ref"]],
                                         "hub": "Habits"},
                                        title=self.sid + " habit", summary="a habit the user stated",
                                        body=evidenced("The user keeps a habit they stated.", cited["round_ref"]),
                                        drafter="gpt-6-astra",
                                        space="00_Person/Habits")
        self.assertEqual(made["distillation"]["status"], "complete", made)
        self.assertFalse(made.get("dangling"), made)
        done = conversation_review.acknowledge(VAULT, "claude", self.sid, job["through"], "preserved", "a Person fact",
                              [{"key": job["key"] + ":habit"}])
        self.assertEqual((done["reviewed_rounds"], done["space"]), (2, None))
        # The same conversation later lands in a scope: its new rounds join the same root record.
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2) + claude_round(self.sid, 3))
        conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key, "00_Scope/Capture")
        later = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 3")
        self.assertEqual(later["path"], cited["path"], later)
        self.assertTrue(raw.read_round(VAULT, cited["round_ref"])["ok"])
        # A record belongs to no scope: a Person node may be distilled from any cited round
        # (Constitution art. 8 §3).
        job2 = it.prompt(VAULT, "claude", self.sid, include_organization=False)
        made2 = distillation.create_node(VAULT, {"key": job2["key"] + ":scope-habit", "sources": [later["round_ref"]],
                                          "hub": "Habits"},
                                         title=self.sid + " scope habit", summary="from a later round",
                                         body=evidenced("A habit the user stated later.", later["round_ref"]),
                                         drafter="gpt-6-astra",
                                         space="00_Person/Habits")
        self.assertEqual(made2["distillation"]["status"], "complete", made2)
        listed = [r["path"] for r in raw.list_records(VAULT)["records"]]        # the root `_cited/` listing
        self.assertIn(cited["path"], listed)
