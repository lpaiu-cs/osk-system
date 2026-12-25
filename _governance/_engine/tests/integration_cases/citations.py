"""대화 포착과 검토의 수트의 한 갈래: 인용과 비밀값 — 턴을 근거로 남기는 일.

`tests/test_integration.py`의 `IntegrationTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from integration_cases.support import claude_round, claude_row, codex_round, codex_user_item, ENGINE, evidenced, ROOT, TMP, VAULT
from osk import (core, raw, transcripts, write, conversation_capture, conversation_cite,  # noqa: E402
                 conversation_review, conversation_state)  # noqa: E402


class CitationCases:
    def test_recited_turn_reports_the_stored_record_and_what_it_sees_now(self):
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2, finished=False))
        self.capture()
        first = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="user-2")
        self.assertIsNone(first["agent_sha256"])  # the open turn has no reply yet
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2))
        again = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="user-2", note="a later gist")
        self.assertEqual((again["reused"], again["round_ref"]), (True, first["round_ref"]))
        # The record is append-only: the answer reports what it holds, this read apart.
        self.assertIsNone(again["agent_sha256"])
        self.assertTrue(again["observed"]["agent_sha256"])
        self.assertFalse(again["note_saved"])
        _, header = raw.find_cited(ROOT / again["path"], raw.native_ref("claude", self.sid, "user-2"))
        self.assertIsNone(header["agent_sha256"])
        # Words the caller supplied while the transcript was away stay the caller's.
        away = self.path.with_suffix(".away")
        self.path.rename(away)
        kept = conversation_cite.cite(VAULT, f"claude/{self.sid}", user="question 1", turn="user-1")
        self.assertEqual(kept["user_by"], "caller")
        away.rename(self.path)
        back = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="user-1")
        self.assertEqual((back["reused"], back["user_by"]), (True, "caller"))
        self.assertEqual(back["observed"]["user_by"], "engine")
        self.assertNotIn("note_saved", back)


    def test_secret_dictionary_key_collision_does_not_drop_evidence(self):
        collision = {"ghp_" + "a" * 36: "first", "ghp_" + "b" * 36: "second"}
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                sid = self.sid + "-" + harness
                path = Path(TMP.name) / (sid + ".jsonl")
                if harness == "claude":
                    rows = claude_round(sid, 1)
                    rows[0]["message"]["content"] = [{"type":"text", "text":json.dumps(collision)}]
                    rows[1]["message"]["content"][0]["input"] = collision
                else:
                    rows = [{"type": "session_meta", "payload": {"id": sid}}] + codex_round(1)
                    rows[4]["payload"]["message"] = json.dumps(collision)
                    rows[5]["payload"]["arguments"] = json.dumps(collision)
                native = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
                path.write_bytes(native)
                st = conversation_capture.capture(VAULT, harness, sid, str(path), sid, "00_Scope/W1")
                self.assertTrue(st["ok"], st)
                self.assertFalse(st["capture_pending"])
                self.assertEqual(st["captured_rounds"], 1)
                cited = conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1")
                saved = (ROOT / cited["path"]).read_bytes()
                self.assertEqual(saved.count(b"[FILTERED:github-token]"), 2)
                self.assertIn(b"first", saved)
                self.assertIn(b"second", saved)
                self.assertLess(saved.index(b"first"), saved.index(b"second"))
                for token in collision:
                    self.assertNotIn(token.encode(), saved)
                self.assertEqual(path.read_bytes(), native)


    def test_secret_in_duplicate_encoded_json_key_does_not_leak(self):
        tokens = ["ghp_" + letter * 36 for letter in "de"]
        encoded = (' { "same" : ' + json.dumps("before\n" + tokens[0])
                   + ', "same" : "' + tokens[1]
                   + '", "same" : "benign", "escaped" : "\\u0061" } ')
        expected = encoded
        for token in tokens:
            expected = expected.replace(token, "[FILTERED:github-token]")
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                sid = self.sid + "-" + harness
                path = Path(TMP.name) / (sid + ".jsonl")
                if harness == "claude":
                    rows = claude_round(sid, 1)
                    rows[0]["message"]["content"] = [{"type":"text", "text":encoded}]
                    rows[1]["message"]["content"][0]["input"] = {"encoded": encoded}
                else:
                    rows = [{"type": "session_meta", "payload": {"id": sid}}] + codex_round(1)
                    rows[4]["payload"]["message"] = encoded
                    rows[5]["payload"]["arguments"] = encoded
                native = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
                path.write_bytes(native)
                st = conversation_capture.capture(VAULT, harness, sid, str(path), sid, "00_Scope/W1")
                self.assertTrue(st["ok"], st)
                self.assertFalse(st["capture_pending"])
                self.assertEqual(st["captured_rounds"], 1)
                cited = conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1")
                saved = (ROOT / cited["path"]).read_bytes()
                # Exact encoded content retains all duplicate pairs and whitespace.
                self.assertIn(json.dumps(expected).encode(), saved)
                self.assertEqual(saved.count(b"[FILTERED:github-token]"), 2)
                for token in tokens:
                    self.assertNotIn(token.encode(), saved)
                self.assertEqual(path.read_bytes(), native)


    def test_duplicate_json_dialogue_preserves_content_and_later_rounds(self):
        dialogue = ' { "status" : "old", "status" : "new", "escaped" : "\\u0061" } '
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                sid = self.sid + "-" + harness
                path = Path(TMP.name) / (sid + ".jsonl")
                if harness == "claude":
                    rows = claude_round(sid, 1)
                    rows[0]["message"]["content"] = dialogue
                    later = claude_round(sid, 2)
                else:
                    rows = [{"type": "session_meta", "payload": {"id": sid}}] + codex_round(1)
                    rows[4]["payload"]["message"] = dialogue
                    later = codex_round(2)
                native = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
                path.write_bytes(native)
                first = conversation_capture.capture(VAULT, harness, sid, str(path), sid, "00_Scope/W1")
                self.assertTrue(first["ok"], first)
                self.assertFalse(first["capture_pending"])
                self.assertEqual(first["appended"], 1)
                cited = conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1")
                saved_first = (ROOT / cited["path"]).read_bytes()
                self.assertEqual(transcripts._dump(dialogue), dialogue)
                # raw.round_block already strips trailing whitespace from whole sections.
                expected = dialogue.rstrip() if harness == "claude" else json.dumps(dialogue)
                self.assertIn(expected.encode(), saved_first)
                self.assertEqual(path.read_bytes(), native)
                native += "".join(json.dumps(row) + "\n" for row in later).encode("utf-8")
                path.write_bytes(native)
                second = conversation_capture.capture(VAULT, harness, sid, str(path), sid, "00_Scope/W1")
                self.assertTrue(second["ok"], second)
                self.assertFalse(second["capture_pending"])
                self.assertEqual((second["captured_rounds"], second["appended"]), (2, 1))
                self.assertEqual(conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1")["index"], 2)
                saved = (ROOT / cited["path"]).read_bytes()
                self.assertTrue(saved.startswith(saved_first))
                self.assertIn(b"question 2", saved)
                self.assertNotIn(b"answer 2", saved)
                self.assertEqual(path.read_bytes(), native)


    def test_json_literal_redaction_preserves_escapes_and_nested_secrets(self):
        token = "ghp_" + "f" * 36
        encoded = ('{"same":"\\ud800\\n\\u0067' + token[1:]
                   + '","same":"benign"}')
        nested = json.dumps({"encoded": encoded})
        filtered = transcripts._dump(nested)
        filtered.encode("utf-8")  # changed literals must not emit lone surrogates
        retained = json.loads(filtered)["encoded"]
        pairs = json.loads(retained, object_pairs_hook=list)
        self.assertEqual(pairs, [("same", "\ud800\n[FILTERED:github-token]"),
                                 ("same", "benign")])
        self.assertNotIn(token[1:], filtered)
        clean = " \t" + json.dumps(
            {"quoted": '"backslash\\ /"', "unicode": "\ud800 한글 😀"},
            ensure_ascii=True, indent=2).replace("/", "\\/") + "\n"
        self.assertEqual(transcripts._dump(clean), clean)

    def test_secret_filter_preserves_native_reference_hash_and_clean_json(self):
        import hashlib
        token = "ghp_" + "h" * 36
        original = {"text": "result\n" + token}
        reference = transcripts._result_content(
            {"name": "read_file", "input": {"path": "safe.txt"}}, original, "native:reference")
        rendered = json.loads(transcripts._dump(reference))
        expected = hashlib.sha256(json.dumps(original, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        self.assertEqual(rendered["sha256"], expected)
        self.assertNotIn(token, json.dumps(rendered))
        unchanged = ' { "items" : [ "normal text", "ghp_short" ], "n": 3 } '
        self.assertEqual(transcripts._dump(unchanged), unchanged)

    def test_cited_record_index_previews_skip_only_recorder_headers(self):
        rows = [{"type": "session_meta", "payload": {"id": self.sid}}]
        for n in (1, 2):
            turn = codex_round(n)
            turn[3] = codex_user_item(self.sid, n, f"question {n}")
            rows += turn
        self.transcript(rows)
        self.assertTrue(self.capture("codex")["ok"])
        refs = [conversation_cite.cite(VAULT, f"codex/{self.sid}", quote=f"question {n}")["round_ref"] for n in (1, 2)]
        name = raw.parse_ref(refs[0])[0]
        path = raw.raw_file(VAULT, name)
        before = path.read_bytes()
        toc = raw.read_round(VAULT, name)["index"]
        self.assertEqual(len(toc), 2)
        for n, item in enumerate(toc, 1):
            self.assertIn(f"question {n}", item["preview"])
            self.assertNotIn("osk-cited", item["preview"])
            recalled = raw.read_round(VAULT, f"{name}#{n}")
            self.assertEqual(raw.cited_header(recalled["text"])["turn"], f"turn-{n}")
            self.assertEqual(item["chars"], recalled["chars"])
        self.assertEqual(path.read_bytes(), before)
        # A user can quote a recorder header. Skip only the header, not matching user
        # content or all HTML comments, in the cited and the older stored formats.
        for stamp in ("", raw._CODEX_V2 + "\n\n", raw.DIALOGUE_V1 + '"turn-1" -->\n\n',
                      raw._CITED + '{"conversation": "c", "harness": "codex", "turn": "t"} -->\n\n'):
            block = f"## 1\n\n{stamp}### user\n\n{raw._CODEX_V2}\n\n### agent\n\nreply\n"
            self.assertEqual(raw._preview(block), raw._CODEX_V2)
            crlf = f"## 1\n\n{stamp}### user\n\nCRLF question\n\n### agent\n\nreply\n".replace("\n", "\r\n")
            self.assertEqual(raw._preview(crlf), "CRLF question")

    def test_cited_round_filters_secrets_and_a_later_hand_edit_does_not_reopen_review(self):
        from osk import distillation as D, graph
        token = "ghp_" + "a" * 36
        rows = claude_round(self.sid, 1)
        rows[0]["message"]["content"] = "## 12\nsecret " + token
        self.transcript(rows)
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1", note="the question that carried a secret")
        stored = (ROOT / cited["path"]).read_text(encoding="utf-8")
        self.assertNotIn(token, stored)
        self.assertIn("[FILTERED:github-token]", stored)
        self.assertIn("\\## 12", stored)  # a numeric H2 in the words is escaped, not a round
        self.assertNotIn(token, conversation_state.state_path(VAULT, "claude", self.sid).read_text(encoding="utf-8"))
        source = D._source(VAULT, cited["round_ref"], graph.Index(VAULT))
        self.assertEqual(source["native"], st["pending_refs"][0])
        saved = D.create_node(VAULT, {"key": self.sid, "sources": [cited["round_ref"]], "hub": "W1"},
                              title=self.sid, summary="cited question",
                              body=evidenced("The question is kept with its cited turn.", cited["round_ref"]),
                              drafter="test-model",
                              space="00_Scope/W1")
        self.assertEqual(saved["distillation"]["status"], "complete")
        conversation_review.acknowledge(VAULT, "claude", self.sid, st["through"], "preserved", "Cited and kept.", [{"key": self.sid}])
        self.assertEqual(conversation_review.review_status(VAULT, "claude", self.sid, st["through"])["status"], "complete")
        # Records are append-only; ACK checked the round, and nothing rechecks it later. A real
        # correction is registered by its corrector (reopen), which a hand edit skips.
        path = ROOT / cited["path"]
        path.write_bytes(path.read_bytes().replace(b"secret", b"tampered"))
        self.assertEqual(conversation_review.review_status(VAULT, "claude", self.sid, st["through"])["status"], "complete")
        self.assertFalse(conversation_capture.status(VAULT, "claude", self.sid)["pending"])

    def test_original_turn_read_filters_secrets_and_hashes_the_original(self):
        # Antigravity keeps the user's words and its replies as written; only a citation filtered them.
        token = "ghp_" + "c" * 36
        step = lambda i, typ, text: {"step_index": i, "source": "x", "type": typ, "status": "DONE", "content": text}
        path = self.antigravity(self.sid, [step(0, "USER_INPUT", f"<USER_REQUEST>\nuse {token}\n</USER_REQUEST>"),
                                           step(1, "PLANNER_RESPONSE", f"stored {token}")])
        st = conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), self.sid, "00_Scope/W1")
        tracked = json.loads(conversation_state.state_path(VAULT, "antigravity", self.sid).read_text(encoding="utf-8"))["rounds"][0]["hash"]
        for view in ("full", "review"):
            got = conversation_cite.read_turns(VAULT, st["pending_refs"], view=view)["turns"][0]
            self.assertNotIn(token, json.dumps(got, ensure_ascii=False))
            self.assertEqual(got["filtered"], ["github-token"])
            self.assertEqual(got["hash"], tracked)  # the original is what was tracked

    def test_review_reads_the_whole_last_message_and_the_answers_picked_in_the_question_tool(self):
        # #534: an answer is several paragraphs or rows, and a pick is recorded as a tool result.
        text = lambda words, uid, mid, stop: claude_row(self.sid, "assistant", [{"type": "text", "text": words}], uid, stop, mid)
        ask = claude_row(self.sid, "assistant", [{"type": "tool_use", "id": "q", "name": "AskUserQuestion", "input": {}}], "a2", "tool_use", "m1")
        picked = {**claude_row(self.sid, "user", [{"type": "tool_result", "tool_use_id": "q", "content": "answered"}], "r1"),
                  "toolUseResult": {"questions": [{"question": "Which way?"}], "answers": {"Which way?": "the\nsmall one"}}}
        self.transcript([claude_row(self.sid, "user", "fix it", "u1"), text("Looking first.", "a1", "m1", "tool_use"), ask, picked,
                         text("Fixed the cause.", "a3", "final", "end_turn"), text("Not tested on Linux.", "a4", "final", "end_turn")])
        self.assertTrue(self.capture()["ok"])
        step = lambda i, typ, words, **more: {"step_index": i, "source": "x", "type": typ, "status": "DONE", "content": words, **more}
        questions = {"name": "ask_question", "args": {"questions": [{"question": "Which way?"}]}}
        path = self.antigravity(self.sid, [
            step(0, "USER_INPUT", "<USER_REQUEST>\nfix it\n</USER_REQUEST>"),
            step(1, "PLANNER_RESPONSE", "Looking first.", tool_calls=[{"name": "view", "args": {}}, questions]),
            step(2, "GENERIC", "file text\nA1: the big one"), step(3, "GENERIC", "Completed At: now\nA1: the small one"),
            step(4, "PLANNER_RESPONSE", "Fixed the cause.\n\nNot tested on Linux. ")])
        conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), self.sid, "00_Scope/W1")
        for harness in ("claude", "antigravity"):
            s = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, harness, self.sid), harness, self.sid)
            [turn] = s["rounds"]
            [seen] = conversation_cite.read_turns(VAULT, [turn["ref"]])["turns"]
            for words in ("fix it", "Picked in the question tool: Which way? → the small one", "Fixed the cause.", "Not tested on Linux."):
                self.assertIn(words, seen["text"], harness)
            self.assertNotIn("Looking first.", seen["text"], harness)
            self.assertEqual(seen["omitted_events"].get("in_between"), 1, harness)
            [full] = conversation_cite.read_turns(VAULT, [turn["ref"]], view="full")["turns"]
            self.assertIn("Looking first.", full["text"], harness)
            self.assertNotIn("Picked in the question tool", full["text"], harness)   # the original, as hashed
            self.assertEqual((seen["hash"], full["hash"]), (turn["hash"], turn["hash"]), harness)

    def test_only_the_question_tools_own_result_is_read_as_the_users_pick(self):
        step = lambda i, typ, words, **more: {"step_index": i, "source": "x", "type": typ, "status": "DONE", "content": words, **more}
        ask = lambda questions: [{"name": "ask_question", "args": {"questions": questions}}]
        path = self.antigravity(self.sid, [
            step(0, "USER_INPUT", "first"), step(1, "PLANNER_RESPONSE", "", tool_calls=ask([{"question": "Publish now?"}])),
            # The user wrote instead of answering: the question is over, and the step it waited for is another tool's.
            step(2, "USER_INPUT", "wait"), step(3, "PLANNER_RESPONSE", "", tool_calls=[{"name": "view", "args": {}}]),
            step(4, "GENERIC", "A1: YES"), step(5, "PLANNER_RESPONSE", "Waiting."),
            # A malformed call fails in the app; the turn around it is still a turn.
            step(6, "USER_INPUT", "again"), step(7, "PLANNER_RESPONSE", "", tool_calls=ask(5)),
            step(8, "GENERIC", "A1: YES"), step(9, "PLANNER_RESPONSE", "Done.")])
        st = conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), self.sid, "00_Scope/W1")
        self.assertEqual((st["ok"], st["captured_rounds"]), (True, 3), st)
        for turn in conversation_cite.read_turns(VAULT, st["pending_refs"])["turns"]:
            self.assertNotIn("Picked in the question tool", turn["text"])

    def test_turn_hash_keeps_the_locators_a_user_writes(self):
        said = lambda target: {"id": "u1:m1", "user": f"retarget native:claude:{target}:turn-1", "agent": "done"}
        self.assertNotEqual(conversation_capture.turn_hashes(said("session-A")), conversation_capture.turn_hashes(said("session-B")))
        # A resumed copy rewrites only the result locators the parser wrote.
        copy = lambda sid: {"id": "u1:m1", "user": "q", "agent": json.dumps(
            {"type": "tool_evidence_ref", "native_result": f"claude:{sid}:m1"})}
        self.assertEqual(conversation_capture.turn_hashes(copy("parent")), conversation_capture.turn_hashes(copy("child")))

    def test_changed_words_under_one_turn_id_are_cited_anew_and_unbind_the_old_receipt(self):
        from osk import distillation as D
        rows = claude_round(self.sid, 1)
        rows[0]["message"]["content"] = "apply the rule to project A only"
        self.transcript(rows)
        conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        first = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1")
        again = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1")
        self.assertTrue(again["reused"])
        self.assertEqual(again["round_ref"], first["round_ref"])
        saved = D.create_node(VAULT, {"key": self.sid, "sources": [first["round_ref"]], "hub": "W1"},
                              title=self.sid, summary="scope of a rule",
                              body=evidenced("The rule applies to project A only.", first["round_ref"]),
                              drafter="test-model", space="00_Scope/W1")
        self.assertEqual(saved["distillation"]["status"], "complete")
        rows[0]["message"]["content"] = "apply the rule to every project"
        self.transcript(rows)
        changed = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        with self.assertRaisesRegex(ValueError, "words changed after it was cited"):  # the receipt cited the earlier words
            conversation_review.acknowledge(VAULT, "claude", self.sid, changed["through"], "preserved", "Kept.", [{"key": self.sid}])
        second = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="-1")
        self.assertFalse(second["reused"])
        self.assertEqual(second["supersedes"], first["round_ref"])
        self.assertNotEqual(second["round_ref"], first["round_ref"])
        self.assertIn("every project", (ROOT / second["path"]).read_text(encoding="utf-8"))

    def test_numeric_turn_ids_name_turns_and_only_minus_counts_back(self):
        # Antigravity turn IDs are step numbers. The ID read_cited returns must cite that turn,
        # even where the same words repeat and a quote cannot tell the turns apart.
        step = lambda i, typ, text: {"step_index": i, "source": "x", "type": typ, "status": "DONE", "content": text}
        path = self.antigravity(self.sid, [step(0, "USER_INPUT", "<USER_REQUEST>\nretry\n</USER_REQUEST>"),
                                           step(1, "PLANNER_RESPONSE", "first"),
                                           step(2, "USER_INPUT", "<USER_REQUEST>\nretry\n</USER_REQUEST>"),
                                           step(3, "PLANNER_RESPONSE", "second")])
        st = conversation_capture.capture(VAULT, "antigravity", self.sid, str(path), self.sid, "00_Scope/W1")
        read = conversation_cite.read_turns(VAULT, st["pending_refs"], view="full")["turns"]
        self.assertEqual([t["turn"] for t in read], ["0", "2"])
        conversation = f"antigravity/{self.sid}"
        for t, ref in zip(read, st["pending_refs"]):
            first = conversation_cite.cite(VAULT, conversation, turn=t["turn"])
            self.assertEqual(first["turn"], t["turn"])
            for same in (int(t["turn"]), ref):
                self.assertEqual(conversation_cite.cite(VAULT, conversation, turn=same)["round_ref"], first["round_ref"])
        for relative in (-1, "-1"):
            self.assertEqual(conversation_cite.cite(VAULT, conversation, turn=relative)["turn"], "2")
        for other in (1, "native:antigravity:another:0", f"native:claude:{self.sid}:2"):
            with self.assertRaisesRegex(ValueError, "0 turns match"):
                conversation_cite.cite(VAULT, conversation, turn=other)

    def test_record_identity_survives_vault_copy(self):
        import shutil
        self.transcript(claude_round(self.sid, 1))
        code = """import json, os, sys
from pathlib import Path
sys.path.insert(0, os.environ['OSK_PROBE_ENGINE'])
from osk import core, integration as it, raw, validate, conversation_capture, conversation_cite, conversation_review, conversation_state
from osk.vault import Vault
VAULT = Vault.open()
if not (VAULT.root / '00_Scope/W1').is_dir():
    validate.make_mini_vault(VAULT, VAULT.root)
sid = os.environ['OSK_PROBE_SID']
st = conversation_capture.capture(VAULT, 'claude', sid, os.environ['OSK_PROBE_TRANSCRIPT'], 'copy-session', '00_Scope/W1')
assert st['ok'], st
cited = conversation_cite.cite(VAULT, 'claude/' + sid, turn='-1')
print(json.dumps({'record': st['record'], 'refs': st['pending_refs'], 'appended': st['appended'],
                  'state_path': str(conversation_state.state_path(VAULT, 'claude', sid)), 'cited': cited['round_ref'],
                  'reused': cited['reused']}))
"""
        with tempfile.TemporaryDirectory(prefix="osk-vault-copy-test-") as folder:
            first, second = Path(folder) / "original", Path(folder) / "copy"
            first.mkdir()
            results = []
            for root in (first, second):
                env = {**os.environ, "OSK_VAULT_ROOT": str(root), "OSK_PROBE_ENGINE": str(ENGINE),
                       "OSK_PROBE_SID": self.sid, "OSK_PROBE_TRANSCRIPT": str(self.path)}
                result = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                results.append(json.loads(result.stdout))
                if root == first:
                    shutil.copytree(first, second)
            self.assertEqual(results[0]["record"], results[1]["record"])
            self.assertEqual(results[0]["refs"], results[1]["refs"])
            self.assertNotEqual(results[0]["state_path"], results[1]["state_path"])
            # The local cursor stays behind; the copied record already holds the citation.
            self.assertEqual([r["appended"] for r in results], [1, 1])
            self.assertEqual(results[0]["cited"], results[1]["cited"])
            self.assertEqual([r["reused"] for r in results], [False, True])

    def test_cite_keeps_user_words_and_points_at_the_original_turn(self):
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2)
                        + claude_round(self.sid, 3, finished=False))
        st = self.capture()
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["pending_refs"], [raw.native_ref("claude", self.sid, f"user-{n}") for n in (1, 2)])
        self.assertFalse(raw.record_path(VAULT, "Capture", st["record"]).exists())
        conversation = f"claude/{self.sid}"
        cited = conversation_cite.cite(VAULT, conversation, quote="  question\n1 ")
        self.assertTrue(cited["round_ref"].startswith("_cited/.records/"), cited)
        # The 근거 line's coordinate: the record hash shortened, and the round (Mechanism §8 9항).
        self.assertRegex(cited["coordinate"], r"^[0-9a-f]{8}#1$")
        self.assertEqual(raw.read_round(VAULT, cited["coordinate"])["round_ref"], cited["round_ref"])
        self.assertEqual((cited["turn"], cited["user_by"], cited["reused"]), ("user-1", "engine", False))
        text = raw.read_round(VAULT, cited["round_ref"])["text"]
        self.assertIn("question 1", text)
        self.assertNotIn("answer 1", text)  # the reply stays in the transcript, kept as its hash
        header = raw.cited_header(text)
        self.assertEqual((header["harness"], header["conversation"], header["turn"]), ("claude", self.sid, "user-1"))
        self.assertEqual(header["agent_sha256"], cited["agent_sha256"])
        self.assertEqual(raw.cited_native(text), st["pending_refs"][0])
        # The same turn, named again either way, keeps its one coordinate.
        again = conversation_cite.cite(VAULT, conversation, turn="user-1")
        self.assertEqual((again["round_ref"], again["reused"]), (cited["round_ref"], True))
        # The open turn is citable before it finishes and agrees with its finished round.
        open_turn = conversation_cite.cite(VAULT, conversation, turn="-1", note="decision under discussion")
        self.assertEqual((open_turn["turn"], open_turn["agent_sha256"]), ("user-3", None))
        self.assertIn("decision under discussion", raw.read_round(VAULT, open_turn["round_ref"])["text"])
        review = raw.read_round(VAULT, open_turn["round_ref"], view="review")
        self.assertIn("· assistant - summarized]\ndecision under discussion", review["text"])
        self.assertIn("· user]", review["text"])
        self.assertNotIn("summarized", raw.read_round(VAULT, open_turn["round_ref"])["text"])
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2) + claude_round(self.sid, 3))
        self.capture()
        self.assertEqual(conversation_cite.cite(VAULT, conversation, quote="question 3")["round_ref"], open_turn["round_ref"])
        with self.assertRaisesRegex(ValueError, "3 turns match"):
            conversation_cite.cite(VAULT, conversation, quote="question")
        for turn in (2, "2"):
            with self.assertRaisesRegex(ValueError, "0 turns match"):
                conversation_cite.cite(VAULT, conversation, turn=turn)
        with self.assertRaisesRegex(ValueError, "transcript is readable"):
            conversation_cite.cite(VAULT, conversation, user="words supplied by the caller")
        with self.assertRaisesRegex(ValueError, "harness"):
            conversation_cite.cite(VAULT, "claude:" + self.sid, quote="question 1")

    def test_cite_without_transcript_marks_caller_supplied_words(self):
        self.transcript(claude_round(self.sid, 1))
        self.capture()
        self.path.unlink()
        conversation = f"claude/{self.sid}"
        with self.assertRaisesRegex(ValueError, "pass user="):
            conversation_cite.cite(VAULT, conversation, quote="question 1")
        cited = conversation_cite.cite(VAULT, conversation, user="question 1, as the agent recalls it", turn="user-1:final-1")
        self.assertEqual((cited["user_by"], cited["turn"], cited["agent_sha256"]), ("caller", "user-1", None))
        self.assertEqual(raw.cited_header(raw.read_round(VAULT, cited["round_ref"])["text"])["user_by"], "caller")
        self.assertTrue(conversation_cite.cite(VAULT, conversation, user="anything", turn="user-1")["reused"])

    def test_caller_cites_distinct_native_refs_without_transcript(self):
        conversation = f"antigravity/{self.sid}"
        prefix = f"native:antigravity:{self.sid}:"
        first = conversation_cite.cite(VAULT, conversation, user="first question", turn=prefix + "0")
        second = conversation_cite.cite(VAULT, conversation, user="second question", turn=prefix + "2")
        self.assertEqual((first["turn"], second["turn"]), ("0", "2"))
        self.assertNotEqual(first["coordinate"], second["coordinate"])
        self.assertIn("second question", raw.read_round(VAULT, second["round_ref"])["text"])
        self.assertTrue(conversation_cite.cite(VAULT, conversation, user="first question", turn=0)["reused"])
        for ref in [prefix, f"native:claude:{self.sid}:0", "native:antigravity:other:0"]:
            with self.assertRaisesRegex(ValueError, "native"):
                conversation_cite.cite(VAULT, conversation, user="wrong source", turn=ref)

    def test_untracked_conversation_cites_from_disk_transcript_or_caller_words(self):
        # Issue #424: a session whose hooks have not written a local cursor yet (e.g. Claude
        # Desktop Code tab) still cites from its on-disk transcript or caller-supplied `user=`.
        base = Path(TMP.name) / f"{self.sid}-desktop"
        native = base / "projects" / "reels-map" / f"{self.sid}.jsonl"
        native.parent.mkdir(parents=True, exist_ok=True)
        native.write_text("".join(json.dumps(r) + "\n" for r in claude_round(self.sid, 1)), encoding="utf-8")
        self.forget(self.sid)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(base)}, clear=False):
            cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 1")
            self.assertEqual((cited["user_by"], cited["turn"], cited["reused"]), ("engine", "user-1", False))
            self.assertRegex(cited["coordinate"], r"^[0-9a-f]{8}#1$")
            self.assertFalse(conversation_state.state_path(VAULT, "claude", self.sid).exists())
            # Without an on-disk transcript, omitting `user=` gives an actionable refusal, and
            # passing `user=` records caller-supplied evidence into root `_cited/`.
            missing_id = self.sid + "-absent"
            self.forget(missing_id)
            with self.assertRaisesRegex(ValueError, "pass user="):
                conversation_cite.cite(VAULT, f"claude/{missing_id}", quote="anything")
            caller = conversation_cite.cite(VAULT, f"claude/{missing_id}", user="keep Jev and relay keys",
                                            note="decision from desktop session")
            self.assertEqual((caller["user_by"], caller["reused"]), ("caller", False))
            self.assertRegex(caller["coordinate"], r"^[0-9a-f]{8}#1$")
            self.assertTrue(conversation_cite.cite(VAULT, f"claude/{missing_id}",
                                                   user="keep Jev and relay keys")["reused"])

    def test_native_secret_strings_never_reach_cursor_or_cited_record(self):
        tokens = ["ghp_" + letter * 36 for letter in "uakv"]
        fence = chr(96) * 3
        block = lambda token: fence + "text\n" + token + "\n" + fence
        nested = {"items": [{"\n" + tokens[2]: block(tokens[3])}], "benign": "ghp_short"}
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                sid = self.sid + "-" + harness
                path = Path(TMP.name) / (sid + ".jsonl")
                if harness == "claude":
                    rows = claude_round(sid, 1)
                    rows[0]["message"]["content"] = [{"type": "text", "text": block(tokens[0])}]
                    rows[1]["message"]["content"][0]["input"] = nested
                    rows[2]["message"]["content"][0]["content"] = {"result": [block(tokens[3])]}
                    rows[-1]["message"]["content"][0]["text"] = block(tokens[1])
                else:
                    rows = [{"type": "session_meta", "payload": {"id": sid}}] + codex_round(1)
                    rows[4]["payload"]["message"] = block(tokens[0])
                    rows[5]["payload"]["arguments"] = json.dumps(nested)
                    rows[6]["payload"]["output"] = json.dumps({"result": [block(tokens[3])]})
                    rows[7]["payload"]["content"][0]["text"] = block(tokens[1])
                native = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
                path.write_bytes(native)
                st = conversation_capture.capture(VAULT, harness, sid, str(path), sid, "00_Scope/W1")
                self.assertTrue(st["ok"], st)
                self.assertEqual(st["captured_rounds"], 1)
                with mock.patch.object(raw, "write_raw", wraps=raw.write_raw) as sink:
                    cited = conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1", note="the reply is kept as its hash")
                self.assertEqual(sink.call_count, 1)  # mandatory final filter still runs
                saved = (ROOT / cited["path"]).read_bytes()
                cursor = conversation_state.state_path(VAULT, harness, sid).read_bytes()
                for token in tokens:
                    self.assertNotIn(token.encode(), saved)
                    self.assertNotIn(token.encode(), cursor)
                self.assertEqual(saved.count(b"[FILTERED:github-token]"), 1)  # the user's words only
                self.assertTrue(cited["agent_sha256"])
                self.assertEqual(path.read_bytes(), native)  # native evidence is not edited
                again = conversation_cite.cite(VAULT, f"{harness}/{sid}", turn="-1")
                self.assertTrue(again["reused"])
                self.assertEqual((ROOT / cited["path"]).read_bytes(), saved)

    def test_a_citation_appends_to_the_one_root_record_whatever_space_is_named(self):
        # 기록은 루트 `_cited/` 한 자리다(헌법 4조 3항) — 인용은 착지를 고정하지도, 다른 space를
        # 거부하지도 않는다. `space`는 호환 인자다.
        key = self.sid + "-key"
        self.forget(self.sid)
        self.transcript(claude_round(self.sid, 1) + claude_round(self.sid, 2))
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key)
        raw.append_rounds(VAULT, key, st["record"], [{"user": "question 1", "agent": ""}], "00_Scope/Capture",
                          cited={"harness": "claude", "conversation": self.sid, "turn": "user-1"}, bind=False)
        second = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote="question 2", space="00_Scope/W1")
        self.assertTrue(second["round_ref"].startswith("_cited/.records/"), second)
        self.assertEqual(second["index"], 2)
        self.assertIsNone(conversation_capture.status(VAULT, "claude", self.sid)["space"])
        self.assertIsNone(write.resolve_session(VAULT, key))                 # citing binds nothing

    def test_concurrent_first_citations_land_the_conversation_once(self):
        # The landing check, the write and the pin are one step under the conversation's lock:
        # two first citations into different scopes cannot both land. A one-off workspace has no
        # binding to stop the second one, so only that step does.
        import threading
        from osk import workspaces
        root = Path(TMP.name) / f"{self.sid}-root"
        core.ledger_append(workspaces.ledger_path(VAULT), {"kind": "rule", "harness": "claude", "version": "2.1.281",
                                               "root": str(root), "shape": r"[a-z]+-[a-z]+"})
        self.addCleanup(workspaces.ledger_path(VAULT).unlink, missing_ok=True)
        (root / "fusion-orion").mkdir(parents=True)
        key = "fusion-orion"
        self.forget(self.sid)
        self.transcript([{**r, "cwd": str(root / "fusion-orion")}
                         for r in claude_round(self.sid, 1) + claude_round(self.sid, 2)])
        self.assertTrue(conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), key)["workspace"]["one_off"])
        original, inside, outcomes = raw.append_rounds, threading.Event(), {}

        def slow(*args, **kwargs):
            inside.set()
            time.sleep(0.5)             # the other citation tries to land meanwhile
            return original(*args, **kwargs)

        def cite(name, space, quote):
            try:
                outcomes[name] = conversation_cite.cite(VAULT, f"claude/{self.sid}", quote=quote, space=space)
            except ValueError as exc:
                outcomes[name] = exc

        with mock.patch.object(raw, "append_rounds", slow):
            first = threading.Thread(target=cite, args=("first", "00_Scope/Capture", "question 1"))
            first.start()
            self.assertTrue(inside.wait(10))
            second = threading.Thread(target=cite, args=("second", "00_Scope/W1", "question 2"))
            second.start()
            first.join(30)
            second.join(30)
        # Both citations append to the one root record under the conversation's lock: no second
        # record anywhere, and the named spaces decide nothing (Constitution art. 4 §3).
        self.assertTrue(outcomes["first"]["round_ref"].startswith("_cited/.records/"), outcomes)
        self.assertEqual(outcomes["second"]["path"], outcomes["first"]["path"], outcomes)
        self.assertEqual({outcomes["first"]["index"], outcomes["second"]["index"]}, {1, 2}, outcomes)
        self.assertFalse(any((ROOT / "00_Scope/W1/_cited").glob(f".records/{conversation_capture.status(VAULT, 'claude', self.sid)['record']}*")))
        self.assertIsNone(conversation_capture.status(VAULT, "claude", self.sid)["space"])

    def test_cite_userless_turn_carries_previous_user_words_and_binds_receipt(self):
        # #442 stage 2: a turn started by a harness notice has no user words of its own.
        # Citing it carries the nearest preceding user turn's words into `### user`, records both
        # `turn` and `user_turn` plus the actual turn's KST `turn_date` in the header, aligns the
        # observation line date on write, and binds the distillation receipt to the actual turn.
        from integration_cases.support import claude_row
        from osk import contract, distillation as D
        prompted = lambda rows, pid, ts: [{**r, "promptId": pid, "timestamp": ts} for r in rows]
        rows = (prompted(claude_round(self.sid, 1), "p1", "2026-10-10T10:00:00Z")
                + [{**self.notice("n-2", "pn2"), "timestamp": "2026-10-10T16:00:00Z"},
                   {**claude_row(self.sid, "assistant", [{"type": "text", "text": "benchmark merged score 99"}],
                                 "after-2", "end_turn", "final-n2"), "timestamp": "2026-10-10T16:00:05Z"}])
        self.transcript(rows)
        st = conversation_capture.capture(VAULT, "claude", self.sid, str(self.path), self.sid, "00_Scope/W1")
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["captured_rounds"], 2)
        read = conversation_cite.read_turns(VAULT, st["pending_refs"], view="review")["turns"]
        self.assertEqual([t["turn_date"] for t in read], ["2026-10-10", "2026-10-11"])

        cited = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="n-2", note="benchmark merged")
        self.assertEqual((cited["turn"], cited["user_turn"], cited["turn_date"], cited["reused"]),
                         ("n-2", "user-1", "2026-10-11", False))
        recalled = raw.read_round(VAULT, cited["round_ref"])
        self.assertEqual(recalled["turn_date"], "2026-10-11")
        self.assertIn("question 1", recalled["text"])
        self.assertIn("benchmark merged", recalled["text"])
        hdr = raw.cited_header(recalled["text"])
        self.assertEqual((hdr["turn"], hdr["user_turn"], hdr["turn_date"]), ("n-2", "user-1", "2026-10-11"))
        self.assertEqual(raw.cited_native(recalled["text"]), raw.native_ref("claude", self.sid, "n-2"))

        # Re-citing reuses the round and reports the stored user_turn and turn_date.
        again = conversation_cite.cite(VAULT, f"claude/{self.sid}", turn="n-2")
        self.assertEqual((again["reused"], again["round_ref"], again["user_turn"], again["turn_date"]),
                         (True, cited["round_ref"], "user-1", "2026-10-11"))

        # Distillation with a wrong execution-day date gets auto-aligned and binds the review ACK to n-2.
        body = f"Merged with score 99.\n\n# 관측\n\n- 2026-12-01 · `{cited['coordinate']}` — benchmark merged"
        saved = D.create_node(VAULT, {"key": self.sid + "-n2", "sources": [cited["round_ref"]], "hub": "W1"},
                              title=self.sid + "-n2", summary="merged score 99", body=body,
                              drafter="test-model", space="00_Scope/W1")
        self.assertEqual(saved["distillation"]["status"], "complete")
        self.assertEqual(saved["observation_dates_adjusted"],
                         [{"coordinate": cited["coordinate"], "was": "2026-12-01", "fixed": "2026-10-11"}])
        saved_body = contract.parse(ROOT / saved["path"]).body
        self.assertIn(f"- 2026-10-11 · `{cited['coordinate']}` — benchmark merged", saved_body)
        conversation_review.acknowledge(VAULT, "claude", self.sid, st["through"], "preserved",
                                        "Merged result recorded.", [{"key": self.sid + "-n2"}])
        self.assertEqual(conversation_review.review_status(VAULT, "claude", self.sid, st["through"])["status"], "complete")

        # A conversation whose very first turn has no user words refuses cleanly.
        sid0 = self.sid + "-first-notice"
        p0 = Path(TMP.name) / (sid0 + ".jsonl")
        notice0 = {**claude_row(sid0, "user", "<task-notification><status>done</status></task-notification>", "n-0"),
                   "promptId": "pn0", "timestamp": "2026-10-10T10:00:00Z"}
        reply0 = {**claude_row(sid0, "assistant", [{"type": "text", "text": "only notice"}],
                               "a-0", "end_turn", "f-0"), "timestamp": "2026-10-10T10:00:01Z"}
        p0.write_text("".join(json.dumps(r) + "\n" for r in (notice0, reply0)), encoding="utf-8")
        conversation_capture.capture(VAULT, "claude", sid0, str(p0), sid0, "00_Scope/W1")
        with self.assertRaisesRegex(ValueError, "no earlier user turn"):
            conversation_cite.cite(VAULT, f"claude/{sid0}", turn="n-0")

    def test_turn_dates_across_codex_antigravity_and_kiro(self):
        # A citation header can name a harness this engine does not know. Its date stays unknown.
        self.assertEqual(conversation_capture.turn_dates("other-host", self.sid, None, {"turn-1"}), {})
        # Codex UUIDv7 (UTC 2025-10-14T16:00:00Z -> KST 2025-10-15) and non-UUIDv7 with row timestamp.
        sid_c = self.sid + "-cxdate"
        uuidv7 = "0199e3c4-5c00-7000-8000-000000000001"
        expected_v7 = conversation_capture.epoch_to_kst_date(int(uuidv7.replace("-", "")[:12], 16) / 1000)
        t1 = [{**r, "payload": {**r["payload"], "turn_id": uuidv7} if "turn_id" in r["payload"] else r["payload"]}
              for r in codex_round(1)]
        t2 = [{**r, "timestamp": "2026-10-20T15:30:00Z"} for r in codex_round(2)]
        p_c = Path(TMP.name) / (sid_c + ".jsonl")
        p_c.write_text("".join(json.dumps(r) + "\n" for r in ([{"type": "session_meta", "payload": {"id": sid_c}}] + t1 + t2)),
                       encoding="utf-8")
        st_c = conversation_capture.capture(VAULT, "codex", sid_c, str(p_c), sid_c, "00_Scope/W1")
        self.assertTrue(st_c["ok"], st_c)
        c1 = conversation_cite.cite(VAULT, f"codex/{sid_c}", turn=uuidv7)
        c2 = conversation_cite.cite(VAULT, f"codex/{sid_c}", turn="turn-2")
        self.assertEqual((c1["turn_date"], c2["turn_date"]), (expected_v7, "2026-10-21"))

        # Antigravity USER_INPUT created_at (including rewind keeping the later created_at).
        sid_a = self.sid + "-agdate"
        step = lambda i, typ, text, ts: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                         "content": text, "created_at": ts}
        p_a = self.antigravity(sid_a, [step(0, "USER_INPUT", "<USER_REQUEST>\nold\n</USER_REQUEST>", "2026-10-01T01:00:00Z"),
                                       step(1, "PLANNER_RESPONSE", "r1", "2026-10-01T01:00:01Z"),
                                       step(0, "USER_INPUT", "<USER_REQUEST>\nrewound\n</USER_REQUEST>", "2026-10-05T16:00:00Z"),
                                       step(1, "PLANNER_RESPONSE", "r2", "2026-10-05T16:00:01Z")])
        st_a = conversation_capture.capture(VAULT, "antigravity", sid_a, str(p_a), sid_a, "00_Scope/W1")
        self.assertTrue(st_a["ok"], st_a)
        ca = conversation_cite.cite(VAULT, f"antigravity/{sid_a}", turn="0")
        self.assertEqual(ca["turn_date"], "2026-10-06")

        # Kiro turn_start timestamp.
        sid_k = self.sid + "-kirodate"
        kdir = Path(TMP.name) / "kiro" / "ws" / sid_k
        kdir.mkdir(parents=True, exist_ok=True)
        p_k = kdir / "messages.jsonl"
        krows = [{"id": "r1", "timestamp": "2026-09-27T15:00:00Z", "payload": {"type": "user", "content": "hi"}},
                 {"id": "r2", "timestamp": "2026-09-27T15:00:01Z", "payload": {"type": "turn_start", "executionId": "ex-1"}},
                 {"id": "r3", "timestamp": "2026-09-27T15:00:02Z", "payload": {"type": "assistant", "operationType": "Say", "content": "ok", "executionId": "ex-1"}},
                 {"id": "r4", "timestamp": "2026-09-27T15:00:03Z", "payload": {"type": "turn_end", "stopReason": "end_turn", "executionId": "ex-1"}}]
        p_k.write_text("".join(json.dumps(r) + "\n" for r in krows), encoding="utf-8")
        st_k = conversation_capture.capture(VAULT, "kiro", sid_k, str(p_k), sid_k, "00_Scope/W1")
        self.assertTrue(st_k["ok"], st_k)
        ck = conversation_cite.cite(VAULT, f"kiro/{sid_k}", turn="ex-1")
        self.assertEqual(ck["turn_date"], "2026-09-28")

    def test_claude_fork_cite_reuses_other_record_and_binds_review_and_discover(self):
        # #442 stage 3-2: secondary fallback in cite_round reuses an existing cited round from
        # another record when (claude, 36-char UUID, user_sha256) matches, without duplicating
        # the record. Both distillation.discover and conversation_review.acknowledge accept it.
        import uuid as _uuid
        from osk import distillation as D
        parent, child, diff = self.sid + "-fp", self.sid + "-fc", self.sid + "-fd"
        self.forget(parent, child, diff)
        rows = claude_round(parent, 1)
        for r in rows:
            r["uuid"] = str(_uuid.uuid5(_uuid.NAMESPACE_URL, self.sid + "-fork-" + r["uuid"]))
            r["timestamp"] = "2026-10-12T05:00:00Z"
        uid = rows[0]["uuid"]
        p_parent = Path(TMP.name) / f"{parent}.jsonl"
        p_child = Path(TMP.name) / f"{child}.jsonl"
        p_diff = Path(TMP.name) / f"{diff}.jsonl"
        # Capture child BEFORE parent, and give parent a distinct first turn so _inherited_rounds does not link them.
        p_child.write_text("".join(json.dumps(dict(r, sessionId=child)) + "\n" for r in rows), encoding="utf-8")
        st_child = conversation_capture.capture(VAULT, "claude", child, str(p_child), child, "00_Scope/W1")
        self.assertEqual((st_child["inherited_rounds"], st_child["captured_rounds"]), (0, 1))
        p_head = claude_round(parent, 90)
        for r in p_head:
            r["uuid"] = str(_uuid.uuid5(_uuid.NAMESPACE_URL, self.sid + "-phead-" + r["uuid"]))
            r["timestamp"] = "2026-10-12T04:59:00Z"
        p_parent.write_text("".join(json.dumps(r) + "\n" for r in (p_head + rows)), encoding="utf-8")
        st_parent = conversation_capture.capture(VAULT, "claude", parent, str(p_parent), parent, "00_Scope/W1")
        self.assertTrue(st_parent["ok"], st_parent)

        # Parent cites the turn first.
        c_parent = conversation_cite.cite(VAULT, f"claude/{parent}", turn=uid, note="parent gist")
        self.assertFalse(c_parent["reused"])
        # Child cites the same UUID with identical user words -> reuses parent's record round!
        c_child = conversation_cite.cite(VAULT, f"claude/{child}", turn=uid, note="child gist")
        self.assertTrue(c_child["reused"], c_child)
        self.assertEqual(c_child["round_ref"], c_parent["round_ref"])
        self.assertEqual(c_child["coordinate"], c_parent["coordinate"])
        self.assertIsNone(raw.locate_record(VAULT, conversation_state.record_name("claude", child)))

        # Different user words under the same UUID must NOT reuse parent's round,
        # AND distillation.discover must NOT advertise parent/child's un-ACKable proof before diff cites.
        d_head = claude_round(diff, 91)
        for r in d_head:
            r["uuid"] = str(_uuid.uuid5(_uuid.NAMESPACE_URL, self.sid + "-dhead-" + r["uuid"]))
            r["timestamp"] = "2026-10-12T04:59:00Z"
        rows_diff = json.loads(json.dumps([dict(r, sessionId=diff) for r in rows]))
        rows_diff[0]["message"]["content"] = "completely different words"
        p_diff.write_text("".join(json.dumps(r) + "\n" for r in (d_head + rows_diff)), encoding="utf-8")
        st_diff = conversation_capture.capture(VAULT, "claude", diff, str(p_diff), diff, "00_Scope/W1")
        self.assertTrue(st_diff["ok"], st_diff)

        # Child distills using the reused round: discover finds it for child (same user_sha256),
        # does NOT return it for diff (different user_sha256), and child ACK accepts it!
        dkey = self.sid + "-fork-distill"
        self.addCleanup(D._job_path(VAULT, dkey).unlink, missing_ok=True)
        saved = D.create_node(VAULT, {"key": dkey, "sources": [c_child["round_ref"]], "hub": "W1"},
                              title=self.sid + "-fork-node", summary="reused fork evidence",
                              body=evidenced("Preserved via reused fork citation.", c_child["round_ref"]),
                              drafter="test-model", space="00_Scope/W1")
        self.assertEqual(saved["distillation"]["status"], "complete", saved)
        disc_child = D.discover(VAULT, st_child["pending_refs"])
        self.assertTrue(any(p["key"] == dkey for p in disc_child["proofs"]), disc_child)
        disc_diff = D.discover(VAULT, st_diff["pending_refs"])
        self.assertFalse(any(p["key"] == dkey for p in disc_diff["proofs"]), disc_diff)
        conversation_review.acknowledge(VAULT, "claude", child, st_child["through"], "preserved",
                                        "Preserved via reused fork round.", [{"key": dkey}])
        self.assertEqual(conversation_review.review_status(VAULT, "claude", child, st_child["through"])["status"],
                         "complete")

        # Now diff cites its own changed turn -> creates its own round instead of reusing parent's.
        c_diff = conversation_cite.cite(VAULT, f"claude/{diff}", turn=uid)
        self.assertFalse(c_diff["reused"], c_diff)
        self.assertNotEqual(c_diff["round_ref"], c_parent["round_ref"])

        # Antigravity numeric step IDs ("0") must NEVER cross-reuse across conversations.
        ag1, ag2 = self.sid + "-ag1", self.sid + "-ag2"
        step = lambda i, typ, text: {"step_index": i, "source": "x", "type": typ, "status": "DONE",
                                     "content": text, "created_at": "2026-10-12T05:00:00Z"}
        for ag in (ag1, ag2):
            pa = self.antigravity(ag, [step(0, "USER_INPUT", "<USER_REQUEST>\nsame text\n</USER_REQUEST>"),
                                       step(1, "PLANNER_RESPONSE", "ok")])
            self.assertTrue(conversation_capture.capture(VAULT, "antigravity", ag, str(pa), ag, "00_Scope/W1")["ok"])
        ca1 = conversation_cite.cite(VAULT, f"antigravity/{ag1}", turn="0")
        ca2 = conversation_cite.cite(VAULT, f"antigravity/{ag2}", turn="0")
        self.assertFalse(ca2["reused"])
        self.assertNotEqual(ca1["round_ref"], ca2["round_ref"])
