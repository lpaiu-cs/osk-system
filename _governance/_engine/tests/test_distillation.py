"""Real write-path recovery tests in a subprocess-owned temporary vault.

Faults are injected at disk-write boundaries; these are implementation tests,
not model-behavior or semantic-quality evaluations.
"""
from __future__ import annotations
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
from concurrent.futures import ThreadPoolExecutor
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent


CASES = ("Recovery", "Step1ProvenanceFoundation", "Step2aProofAndCoveredCore", "Step2bSwitchAndPublicCovered")


def _run(case):
    return subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--child", case],
                          capture_output=True, text=True, timeout=240 if os.name == "nt" else 120,
                          stdin=subprocess.DEVNULL)


def test_distillation():
    """묶음마다 제 저장소에서 나란히 돈다. 한 저장소에 이어 돌리면 노드가 쌓여 뒤로 갈수록 느리다."""
    with ThreadPoolExecutor(len(CASES)) as pool:        # 하나가 실패해도 나머지 자식이 끝난 뒤에 나온다
        runs = list(pool.map(_run, CASES))
    failed = [run.stdout + run.stderr for run in runs if run.returncode]
    assert not failed, "\n".join(failed)


def _child(only):
    with tempfile.TemporaryDirectory(prefix="osk-distillation-test-") as folder:
        os.environ["OSK_VAULT_ROOT"] = folder
        sys.path.insert(0, str(ENGINE))
        import fixed_engine  # noqa: F401
        from osk import core, contract, distillation as D, evidence, placement, raw, validate, write, nodefile
        from osk.vault import Vault
        VAULT = Vault.open()
        validate.make_mini_vault(VAULT, folder)
        assert VAULT.root == Path(folder).resolve()

        class Crash(BaseException):
            pass

        class Recovery(unittest.TestCase):
            def setUp(self):
                self.name = self._testMethodName
                self.key = "test-" + self.name
                self.source = write.create_node(VAULT, self.name + "-source", "source",
                                                "observed evidence", "fable-5", space="00_Scope/W1")
                self.spec = {"key": self.key,
                             "sources": [{"ref": self.source["id"], "hash": self.source["new_hash"]}],
                             "hub": "W1"}
                self.args = {"title": self.name + "-target", "summary": "retained decision",
                             "body": "Use a bounded operation because retries can lose their response.",
                             "drafter": "fable-5", "space": "00_Scope/W1"}
                self.hub = VAULT.root / "00_Scope/W1/W1.md"

            def tearDown(self):
                D._job_path(VAULT, self.key).unlink(missing_ok=True)

            def create(self):
                return D.create_node(VAULT, self.spec, **self.args)

            def fail_hub(self):
                atomic = nodefile.write_file
                def fail(path, data):
                    if path == self.hub:
                        raise OSError("injected hub failure")
                    return atomic(path, data)
                return mock.patch.object(nodefile, "write_file", side_effect=fail)

            def test_create_and_response_retry(self):
                self.args["author"] = "opus-5.6"
                out = self.create()
                self.assertTrue(out["ok"])
                self.assertEqual(out["distillation"]["status"], "complete")
                path = VAULT.root / out["path"]
                saved = path.read_bytes()
                meta = contract.parse(path).meta
                self.assertEqual((meta["author"], meta["drafter"]), ("opus-5.6", "fable-5"))
                again = self.create()
                self.assertTrue(again["resumed"])
                self.assertEqual(again["id"], out["id"])
                self.assertEqual(path.read_bytes(), saved)
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")

            def test_partial_hub_preserves_and_resumes(self):
                with self.fail_hub():
                    out = self.create()
                self.assertTrue(out["ok"])
                self.assertTrue(out["node_preserved"])
                self.assertEqual(out["distillation"]["status"], "pending")
                before = (VAULT.root / out["path"]).read_bytes()
                again = self.create()
                self.assertEqual(again["distillation"]["status"], "complete")
                self.assertEqual((VAULT.root / out["path"]).read_bytes(), before)

            def test_write_response_carries_only_the_receipt_state(self):
                # 출처·대상·허브는 보낸 요청의 되울림이다 — 응답은 끝난 단계의 상태만, 끝나지 않은
                # 단계는 남은 일을 싣는다. 온전한 영수증은 작업 기록이 그대로 갖는다.
                with self.fail_hub():
                    out = self.create()
                pending = out["distillation"]
                self.assertNotIn("sources", pending)
                self.assertEqual(pending["preservation"], {"status": "complete"})
                self.assertEqual(pending["placement"]["status"], "pending")
                self.assertIn("reason", pending["placement"])
                again = self.create()
                self.assertEqual(again["distillation"], {"key": self.key, "status": "complete",
                                 "preservation": {"status": "complete"}, "placement": {"status": "complete"}})
                full = D.status(VAULT, self.key)
                self.assertTrue({"sources", "target", "hub"} <= full.keys() and full["placement"]["hubs"], full)

            def test_resume_refuses_a_replaced_hub_whatever_its_extension_case(self):
                # The journal binds the selected hub's id. A hub replaced before resume stays
                # pending even when its extension case differs; hub_file below returns the name
                # on disk, as it does on a case-sensitive file system.
                with self.fail_hub():
                    out = self.create()
                self.assertEqual(out["distillation"]["status"], "pending")
                text = self.hub.read_text(encoding="utf-8")
                old_id = contract.parse(self.hub).id
                # Another valid hub: same creation date, different id.
                other_id = old_id[:-1] + ("y" if old_id[-1] != "y" else "z")
                def on_disk(d):
                    return next((Path(e.path) for e in os.scandir(d) if e.is_file()
                                 and e.name[:-3] == d.name and e.name[-3:].lower() == ".md"), None)
                link = "[[" + self.args["title"] + "]]"
                for name in ("W1.md", "W1.MD"):
                    replaced = self.hub.with_name(name)
                    self.hub.unlink()
                    replaced.write_text(text.replace(old_id, other_id), encoding="utf-8")
                    try:
                        with mock.patch.object(placement, "hub_file", side_effect=on_disk):
                            again = self.create()
                        self.assertEqual(again["distillation"]["status"], "pending", (name, again))
                        self.assertIn("hub identity changed", again["distillation"]["reason"], name)
                        self.assertNotIn(link, replaced.read_text(encoding="utf-8"), name)
                    finally:
                        replaced.unlink()
                        self.hub.write_text(text, encoding="utf-8")
                self.assertEqual(self.create()["distillation"]["status"], "complete")

            def test_crash_before_node_uses_reserved_identity(self):
                atomic = nodefile.write_file
                target = VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")
                def crash(path, data):
                    if path == target:
                        raise Crash()
                    return atomic(path, data)
                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        self.create()
                job = D._load(VAULT, self.key)
                self.assertFalse(target.exists())
                self.assertEqual(job["target"]["path"], target.relative_to(VAULT.root).as_posix())
                again = self.create()
                self.assertEqual(again["id"], job["target"]["id"])
                self.assertEqual(again["distillation"]["status"], "complete")

            def test_unicode_title_replays_reserved_path(self):
                from unicodedata import normalize
                for legacy, title in ((False, "새 제목"), (True, "옛 제목")):
                    self.key = self.spec["key"] = self.key + ("-old" if legacy else "-new")
                    self.args["title"] = normalize("NFD", title)
                    expected = self.args["title"] if legacy else title
                    target = self.hub.parent / f"{expected}.md"
                    # Simulate a job prepared by the old writer, before composing filenames.
                    compose = (lambda s: s) if legacy else write.nfc
                    atomic = nodefile.write_file

                    def crash(path, data):
                        if path == target:
                            raise Crash()
                        return atomic(path, data)

                    with mock.patch.object(write, "nfc", compose), mock.patch.object(
                            nodefile, "write_file", side_effect=crash):
                        with self.assertRaises(Crash):
                            self.create()
                    reserved = D._load(VAULT, self.key)["target"]
                    self.assertEqual(reserved["name"], expected)
                    result = self.create()
                    self.assertEqual(result["distillation"]["status"], "complete")
                    self.assertEqual(result["id"], reserved["id"])
                    self.assertEqual(result["path"], target.relative_to(VAULT.root).as_posix())
                    self.assertEqual(core.sha256_file(target), reserved["hash"])
                    self.assertIn(f"[[{expected}]]", self.hub.read_text(encoding="utf-8"))
                    D._job_path(VAULT, self.key).unlink()

            def test_crash_after_node_before_hub(self):
                atomic = nodefile.write_file
                target = VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")
                def crash(path, data):
                    atomic(path, data)
                    if path == target:
                        raise Crash()
                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        self.create()
                saved = target.read_bytes()
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")
                out = self.create()
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertEqual(target.read_bytes(), saved)

            def test_legacy_unwritten_journal_replays_reserved_bytes(self):
                # Frozen v1 serialization; the fixture never calls the new
                # legacy flag to construct its expected bytes. A v1 journal kept
                # stored record edges as wikilinks. Raw rounds are no longer
                # distillation edges (Constitution art. 8 §5), so the record edge
                # here is one the target held before the switch.
                def v1_links(vault, pred, targets, **_):
                    values = [str(t).strip() for t in write.as_list(targets)]
                    values = [s if s.startswith("[[") or (pred == "derived-from" and re.match(core.ID_RE, s))
                              else f"[[{s}]]" for s in values]
                    return values[0] if len(values) == 1 else values

                source = VAULT.root / self.source["path"]
                for operation in ("create", "update"):
                    with self.subTest(operation=operation):
                        name = self.name + "-" + operation
                        request = dict(self.args, title=name)
                        target = VAULT.root / "00_Scope/W1" / (name + ".md")
                        if operation == "update":
                            old = write.create_node(VAULT, name, "prior", "prior body", "test-model", space="00_Scope/W1")
                            raw_path = VAULT.root / "00_Scope/W1/_raw" / (name + "-raw.md")
                            raw_path.parent.mkdir(exist_ok=True)
                            raw_path.write_bytes(raw.round_block(1, "original source", "measured answer").encode())
                            legacy = f'derived-from: "[[00_Scope/W1/_raw/{name}-raw.md#1]]"\n'
                            target.write_bytes(target.read_bytes().replace(b"summary:", legacy.encode() + b"summary:", 1))
                            request = dict(name=old["id"], body=self.args["body"], expect_hash=core.sha256_file(target))
                        atomic, save = nodefile.write_file, D._save
                        reserved = []

                        def v1_save(vault, job):
                            job["version"] = 1
                            save(vault, job)

                        def crash(path, data):
                            if path == target:
                                reserved.append(data)
                                raise Crash()
                            return atomic(path, data)

                        with mock.patch.object(write, "_as_links", side_effect=v1_links),\
                                mock.patch.object(D, "_save", side_effect=v1_save),\
                                mock.patch.object(nodefile, "write_file", side_effect=crash):
                            with self.assertRaises(Crash):
                                D._execute(VAULT, operation, self.spec, request)
                        journal = D._job_path(VAULT, self.key).read_bytes()
                        job = D._load(VAULT, self.key)
                        self.assertEqual(job["target"]["hash"], core.sha256_bytes(reserved[0]))
                        raw.consolidate(VAULT, apply=True)
                        evidence = source.read_bytes()
                        source.write_bytes(evidence.replace(b"observed evidence", b"changed evidence"))
                        failed = D._execute(VAULT, operation, self.spec, request)
                        self.assertEqual(failed["distillation"]["status"], "pending")
                        self.assertIn("source", failed["distillation"]["reason"])
                        source.write_bytes(evidence)
                        with self.assertRaises(write.WriteError):
                            D._execute(VAULT, operation, self.spec, dict(request, body="different request"))
                        # A forged expected hash cannot be replaced by retry.
                        job["target"]["hash"] = "sha256:" + "0" * 64
                        D._save(VAULT, job)
                        failed = D._execute(VAULT, operation, self.spec, request)
                        self.assertEqual(failed["distillation"]["status"], "pending")
                        self.assertIn("prepared target changed", failed["distillation"]["reason"])
                        D._job_path(VAULT, self.key).write_bytes(journal)
                        result = D._execute(VAULT, operation, self.spec, request)
                        self.assertEqual(result["distillation"]["status"], "complete")
                        self.assertEqual(target.read_bytes(), reserved[0])
                        self.assertEqual(D._job_path(VAULT, self.key).read_bytes(), journal)
                        D._job_path(VAULT, self.key).unlink()

            def test_new_raw_journal_retries_with_its_evidence_line(self):
                record = raw.append_rounds(VAULT, self.name, self.name + "-raw", [{"user": "q", "agent": "a"}], "00_Scope/W1")
                self.spec["sources"] = [record["round_refs"][0]]
                self.args["body"] += ("\n\n# 관측\n\n- 2026-10-31 · `"
                                      + raw.coordinate(VAULT, record["path"], 1) + "` — q")
                atomic = nodefile.write_file
                target = VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")
                reserved = []

                def crash(path, data):
                    if path == target:
                        reserved.append(data)
                        raise Crash()
                    return atomic(path, data)

                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        self.create()
                self.assertEqual(D._load(VAULT, self.key)["version"], 2)
                out = self.create()
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertEqual(target.read_bytes(), reserved[0])
                self.assertNotIn("derived-from", contract.parse(target).meta)   # the line binds the round
                self.assertEqual(D.discover(VAULT, [record["round_refs"][0]])["proofs"][0]["key"], self.key)

            def test_source_mutation_blocks_resume(self):
                with self.fail_hub():
                    out = self.create()
                before = (VAULT.root / out["path"]).read_bytes()
                write.update_node(VAULT, self.source["id"], body="evidence was corrected",
                                  expect_hash=self.source["new_hash"])
                again = self.create()
                self.assertEqual(again["distillation"]["status"], "pending")
                self.assertIn("source", again["distillation"]["reason"])
                self.assertEqual((VAULT.root / out["path"]).read_bytes(), before)
                self.assertNotIn(self.args["title"], contract.parse(self.hub).wikilinks())

            def test_concurrent_target_update_is_not_overwritten(self):
                with self.fail_hub():
                    out = self.create()
                target = VAULT.root / out["path"]
                write.update_node(VAULT, out["id"], body="another conversation revised this",
                                  expect_hash=core.sha256_file(target))
                concurrent = target.read_bytes()
                again = self.create()
                self.assertFalse(again["ok"])
                self.assertEqual(again["distillation"]["status"], "pending")
                self.assertEqual(target.read_bytes(), concurrent)

            def test_invalid_hub_ref_and_empty_body(self):
                for spec in (
                    dict(self.spec, hub="missing-hub"),
                    dict(self.spec, hub=self.source["name"]),
                    dict(self.spec, sources=["missing-source"]),
                    dict(self.spec, sources=["[[00_Scope/W1/_raw/missing.md#1]]"]),
                    dict(self.spec, sources=[dict(self.spec["sources"][0], hash="stale")]),
                ):
                    with self.assertRaises(write.WriteError):
                        D.create_node(VAULT, spec, **self.args)
                with self.assertRaises(write.WriteError):
                    D.create_node(VAULT, self.spec, **dict(self.args, body=" \n"))
                self.assertIsNone(D._load(VAULT, self.key))
                self.assertFalse((VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")).exists())

            def test_key_cannot_bind_different_request(self):
                out = self.create()
                with self.assertRaises(write.WriteError):
                    D.create_node(VAULT, self.spec, **dict(self.args, body="different conclusion"))
                self.assertEqual(D.status(VAULT, self.key)["target"]["hash"], out["new_hash"])

            def test_update_records_before_hash(self):
                existing = write.create_node(VAULT, self.args["title"], "old", "old knowledge",
                                             "fable-5", space="00_Scope/W1")
                out = D.update_node(VAULT, self.spec, name=existing["id"],
                                    body=self.args["body"], expect_hash=existing["new_hash"])
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertEqual(D.status(VAULT, self.key)["target"]["before_hash"], existing["new_hash"])
                again = D.update_node(VAULT, self.spec, name=existing["id"],
                                      body=self.args["body"], expect_hash=existing["new_hash"])
                self.assertEqual(again["distillation"]["status"], "complete")
                self.assertEqual(again["id"], existing["id"])

            def test_mcp_update_rechecks_use_observed_states(self):
                import mcp_server as M
                from osk import rechecks

                for case in ("fresh", "source_changed", "target_changed", "unread"):
                    with self.subTest(case=case):
                        M._SEEN.clear()
                        existing = write.create_node(VAULT, self.args["title"] + "-" + case,
                            "old", "old knowledge", "fable-5", space="00_Scope/W1",
                            edges={"derived-from": self.source["id"]})
                        if case != "unread":
                            M.read_node(self.source["id"])
                            M.read_node(existing["id"])
                        if case == "source_changed":
                            write.update_node(VAULT, self.source["id"], old_text="observed evidence",
                                              new_text="corrected evidence")
                        if case == "target_changed":
                            write.update_node(VAULT, existing["id"], old_text="old knowledge",
                                              new_text="old knowledge\nConcurrent addition.")
                        spec = dict(self.spec, sources=[self.source["id"]])
                        request = dict(name=existing["id"], old_text="old knowledge",
                                       new_text="revised knowledge", distill=spec,
                                       rechecked=[self.source["id"]])
                        # A recorded read must still hold; a side never read closes as stated.
                        stale = case in ("source_changed", "target_changed")

                        def pending():
                            return [r for r in rechecks.candidates(VAULT)[0] if r["id"] == existing["id"]]

                        try:
                            out = M.update_node(**request)
                            self.assertTrue(out["ok"], out)
                            self.assertEqual(out["distillation"]["status"], "complete")
                            self.assertEqual(bool(out.get("recheck_unread")), stale, out)
                            self.assertEqual(bool(pending()), stale)
                            # Process-local reads must not change the persisted request binding.
                            M._SEEN.clear()
                            again = M.update_node(**request)
                            self.assertTrue(again["resumed"], again)
                            self.assertEqual(again["new_hash"], out["new_hash"])
                            resumed = M.update_node(existing["id"], distill={"resume": self.key})
                            self.assertTrue(resumed["resumed"], resumed)
                            self.assertEqual(bool(pending()), stale)
                            M.read_node(self.source["id"])
                            M.read_node(existing["id"])
                            closed = M.update_node(existing["id"], rechecked=[self.source["id"]])
                            self.assertTrue(closed.get("rechecked"), closed)
                            self.assertFalse(pending())
                        finally:
                            D._job_path(VAULT, self.key).unlink(missing_ok=True)
                            M._SEEN.clear()

            def test_mcp_retry_keeps_the_binding_of_a_create_without_author(self):
                import mcp_server as M
                M._searched = True
                first = D.create_node(VAULT, self.spec, **self.args, session=None, edges=None, settle=None)
                self.assertTrue(first["ok"], first)
                again = M.create_node(**self.args, distill=self.spec)
                self.assertTrue(again.get("resumed"), again)
                changed = M.create_node(**self.args, author="user", distill=self.spec)
                self.assertFalse(changed["ok"], changed)
                self.assertIn("different request", str(changed))

            def test_mcp_retry_keeps_the_binding_of_a_request_without_rechecked(self):
                import mcp_server as M
                existing = write.create_node(VAULT, self.args["title"], "old", "old knowledge",
                                             "fable-5", space="00_Scope/W1")
                # The request exactly as the surface sent it before `rechecked` existed: a job
                # journaled then must resume, not count as a different request.
                first = D.update_node(VAULT, self.spec, name=existing["id"], body=None, expect_hash=None,
                                      summary=None, add_edges=None, remove_edges=None,
                                      old_text="old knowledge", new_text="revised knowledge",
                                      settle=None)
                self.assertEqual(first["distillation"]["status"], "complete", first)
                again = M.update_node(existing["id"], old_text="old knowledge",
                                      new_text="revised knowledge", distill=self.spec)
                self.assertTrue(again.get("resumed"), again)

            def test_update_crash_after_node_before_hub_resumes_without_rewrite(self):
                # M3: an update stopped after the body is saved resumes linking under the same
                # key; the saved body is neither lost nor written again.
                existing = write.create_node(VAULT, self.args["title"], "old", "old knowledge",
                                             "fable-5", space="00_Scope/W1")
                # A plain write hangs the node on its hub; this case resumes an unlinked one.
                write.update_node(VAULT, "W1", old_text="\n\n- [[" + self.args["title"] + "]]", new_text="")
                target = VAULT.root / existing["path"]
                request = dict(name=existing["id"], body=self.args["body"],
                               expect_hash=existing["new_hash"])
                atomic = nodefile.write_file
                def crash(path, data):
                    atomic(path, data)
                    if path == target:
                        raise Crash()
                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        D.update_node(VAULT, self.spec, **request)
                saved = target.read_bytes()
                self.assertIn(self.args["body"].encode(), saved)
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")
                out = D.update_node(VAULT, self.spec, **request)
                self.assertEqual(out["distillation"]["status"], "complete", out)
                self.assertEqual(out["id"], existing["id"])
                self.assertEqual(target.read_bytes(), saved)

            def test_receipt_rereads_every_entry_up_to_the_top_cluster(self):
                # M3: completion re-reads the local hub and every upper entry, not the write's ok.
                (VAULT.root / "00_Scope/W1/Sub").mkdir()
                write.create_node(VAULT, "Sub", "sub entry", "Sub cluster entry.", "fable-5",
                                  space="00_Scope/W1/Sub")
                out = D.create_node(VAULT, dict(self.spec, hub="Sub"),
                                    **dict(self.args, space="00_Scope/W1/Sub"))
                self.assertEqual(out["distillation"]["status"], "complete", out)
                self.assertEqual([h["path"] for h in D.status(VAULT, self.key)["placement"]["hubs"]],
                                 ["00_Scope/W1/Sub/Sub.md", "00_Scope/W1/W1.md"])
                # The upper entry stops linking the sub-cluster: the receipt is pending again,
                # the body stays preserved, and reading the status repairs nothing.
                write.update_node(VAULT, "W1", old_text="[[Sub]]", new_text="Sub")
                top = (VAULT.root / "00_Scope/W1/W1.md").read_bytes()
                status = D.status(VAULT, self.key)
                self.assertEqual(status["status"], "pending", status)
                self.assertEqual(status["preservation"]["status"], "complete", status)
                self.assertIn("does not link", status["reason"])
                self.assertEqual((VAULT.root / "00_Scope/W1/W1.md").read_bytes(), top)

            def test_domain_distillation_uses_scope_provenance(self):
                domain = VAULT.root / "00_Domain" / self.name
                domain.mkdir()
                write.create_node(VAULT, self.name, "domain hub", "general reusable knowledge",
                                  "fable-5", space=domain.relative_to(VAULT.root).as_posix())
                self.spec["hub"] = self.name
                self.args["space"] = domain.relative_to(VAULT.root).as_posix()
                out = self.create()
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertEqual(D.status(VAULT, self.key)["sources"][0]["ref"], self.source["id"])

            def test_a_round_source_needs_no_hash_and_a_wrong_one_is_not_called_a_change(self):
                # #442: cite_round returns no round hash, so workers passed the turn's hash or
                # agent_sha256 and were told the source had changed. It had not.
                from osk import graph
                ref = raw.append_rounds(VAULT, self.name, self.name,
                    [{"user": "an observation", "agent": "its result"}], space="00_Scope/W1")["round_refs"][0]
                idx = graph.Index(VAULT)
                alone = D._sources(VAULT, [ref], idx)
                self.assertEqual(D._sources(VAULT, [{"ref": ref, "hash": alone[0]["hash"]}], idx), alone)
                with self.assertRaises(write.WriteError) as refused:
                    D._sources(VAULT, [{"ref": ref, "hash": "sha256:" + "0" * 64}], idx)
                self.assertIn("does not match the cited round; pass the round_ref alone", str(refused.exception))
                self.assertNotIn("changed", str(refused.exception))
                # A node can change after it was selected, and that refusal still says so.
                with self.assertRaises(write.WriteError) as stale:
                    D._sources(VAULT, [{"ref": self.source["id"], "hash": "sha256:" + "0" * 64}], idx)
                self.assertIn("sources[0]", str(stale.exception))
                self.assertIn("source changed since selection; pending", str(stale.exception))

            def test_exact_raw_anchor_and_append_stability(self):
                record = raw.append_rounds(VAULT, self.name, self.name,
                    [{"user": "first observation", "agent": "first result"},
                     {"user": "second observation", "agent": "second result"}], space="00_Scope/W1")
                self.spec["sources"] = [record["round_refs"][0]]
                line = "- 2026-10-31 · `{}` — first observation"
                first, second = (raw.coordinate(VAULT, record["path"], n) for n in (1, 2))
                self.args["body"] += "\n\n# 관측\n\n" + line.format(first)
                out = self.create()
                self.assertEqual(out["distillation"]["status"], "complete")
                node = contract.parse(VAULT.root / out["path"])
                self.assertEqual(evidence.cited_rounds(VAULT, node.body), {raw.canonical_ref(VAULT, record["round_refs"][0])})
                raw.append_rounds(VAULT, self.name, self.name,
                    [{"user": "third observation", "agent": "third result"}])
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")
                # Step 2b: raw provenance lives in _ledger/provenance.jsonl, so editing # 관측 stays complete.
                write.update_node(VAULT, out["id"], old_text=line.format(first), new_text=line.format(second))
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")
                # Isolate legacy exact-anchor verification: for pre-Step2 receipts without ledger proof,
                # even a matching target byte receipt cannot turn round #2 into evidence from round #1.
                job = D._load(VAULT, self.key)
                job["target"].pop("paragraphs", None)
                job["target"].pop("paragraphs_scope", None)
                job.pop("provenance_event_id", None)
                job["target"]["hash"] = core.sha256_file(VAULT.root / out["path"])
                D._save(VAULT, job)
                checked = D.status(VAULT, self.key)
                self.assertEqual(checked["status"], "pending")
                self.assertIn("provenance", checked["reason"])


            def test_later_worker_resumes_without_original_request(self):
                with self.fail_hub():
                    out = self.create()
                target = VAULT.root / out["path"]
                before = target.read_bytes()
                resumed = D.update_node(VAULT, {"resume": self.key}, name=out["id"],
                                        body=None, expect_hash=None, summary=None,
                                        add_edges=None, remove_edges=None, old_text=None,
                                        new_text=None, settle=None)
                self.assertEqual(resumed["distillation"]["status"], "complete")
                self.assertEqual(target.read_bytes(), before)

            def test_resume_rejects_wrong_name_and_mutations(self):
                with self.fail_hub():
                    out = self.create()
                with self.assertRaises(write.WriteError):
                    D.update_node(VAULT, {"resume": self.key}, name=self.source["id"])
                for extra in ({"body": "mutation"}, {"summary": "mutation"},
                              {"add_edges": {}}, {"old_text": "old", "new_text": "new"},
                              {"settle": "anything"}, {"expect_hash": out["new_hash"]}):
                    with self.assertRaises(write.WriteError):
                        D.update_node(VAULT, {"resume": self.key}, name=out["id"], **extra)

            def test_later_worker_cannot_create_missing_reserved_target(self):
                atomic = nodefile.write_file
                target = VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")
                def crash(path, data):
                    if path == target:
                        raise Crash()
                    return atomic(path, data)
                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        self.create()
                job = D._load(VAULT, self.key)
                out = D.update_node(VAULT, {"resume": self.key}, name=job["target"]["id"])
                self.assertFalse(out["ok"])
                self.assertEqual(out["distillation"]["status"], "pending")
                self.assertIn("original request", out["distillation"]["reason"])
                self.assertFalse(target.exists())

            def test_shared_receipt_survives_local_journal_loss(self):
                out = self.create()
                receipt = D.status(VAULT, self.key)     # 동기화되는 영수증은 작업 기록의 온전한 판이다
                D._job_path(VAULT, self.key).unlink()
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")
                self.assertEqual(D.verify_receipt(VAULT, receipt)["status"], "complete")
                target = VAULT.root / out["path"]
                write.update_node(VAULT, out["id"], body="changed after synchronization",
                                  expect_hash=core.sha256_file(target))
                self.assertEqual(D.verify_receipt(VAULT, receipt)["status"], "pending")

            def test_unrelated_edit_keeps_the_distilled_paragraph_receipt(self):
                # 파일 전체에 결속한 영수증은 무관한 편집 하나에도 깨져, 이미 보존한 내용을
                # 다시 증류하는 형식 수정이 되풀이됐다(10-04 repair-1~8).
                out = self.create()
                receipt = D.status(VAULT, self.key)
                self.assertTrue(receipt["target"].get("paragraphs"))
                target = VAULT.root / out["path"]
                body = contract.parse(target).body
                write.update_node(VAULT, out["id"], body=body.rstrip() + "\n\nA later, unrelated note.\n",
                                  expect_hash=core.sha256_file(target))
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")
                self.assertEqual(D.verify_receipt(VAULT, receipt)["status"], "complete")
                # 같은 요청을 다시 보내면 옛 판이 아니라 지금 판의 해시를 준다(PR #135 리뷰)
                again = self.create()
                self.assertTrue(again["resumed"])
                self.assertEqual(again["new_hash"], core.sha256_file(target))
                write.update_node(VAULT, out["id"], old_text="bounded operation", new_text="bounded retry")
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")

            def test_list_item_receipt_survives_an_edit_of_another_item(self):
                existing = write.create_node(VAULT, self.args["title"], "list", "- first fact\n- second fact",
                                             "fable-5", space="00_Scope/W1")
                out = D.update_node(VAULT, self.spec, name=existing["id"], old_text="- second fact",
                                    new_text="- second fact\n- distilled third fact")
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertEqual(len(D.status(VAULT, self.key)["target"]["paragraphs"]), 1)
                write.update_node(VAULT, existing["id"], old_text="- first fact", new_text="- first fact, corrected")
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")
                write.update_node(VAULT, existing["id"], old_text="distilled third fact",
                                  new_text="third fact, rewritten")
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")

            def test_distilled_heading_is_a_unit_of_the_receipt(self):
                # 결론이 제목에만 있으면 문단만 재는 영수증은 그 제목을 지워도 보존으로 남았다(#138 리뷰 P2).
                out = D.create_node(VAULT, self.spec, **dict(
                    self.args, body="## Retry only idempotent requests\n\nVerified on Linux."))
                self.assertEqual(out["distillation"]["status"], "complete")
                full = D.status(VAULT, self.key)
                self.assertEqual(len(full["target"]["paragraphs"]), 2)
                write.update_node(VAULT, out["id"], old_text="## Retry only idempotent requests",
                                  new_text="### Retry only idempotent requests")
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")  # 단계만 바꿨다
                # 이 수정 전에 만든 영수증은 문단만 결속했고, 그대로 맞는다
                earlier = dict(full, target=dict(
                    full["target"], paragraphs=[core.sha256_bytes(b"Verified on Linux.")]))
                self.assertEqual(D.verify_receipt(VAULT, earlier)["status"], "complete")
                write.update_node(VAULT, out["id"], old_text="### Retry only idempotent requests", new_text="")
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")
                self.assertEqual(D.verify_receipt(VAULT, full)["status"], "pending")

            def test_journal_saved_before_heading_units_replays_its_binding(self):
                # 업그레이드 전에 저장하고 쓰기 전에 끊긴 저널은 문단만 결속했다(#141 리뷰 P2).
                atomic = nodefile.write_file
                target = VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")
                def crash(path, data):
                    if path == target:
                        raise Crash()
                    return atomic(path, data)
                args = dict(self.args, body="## Retry only idempotent requests\n\nVerified on Linux.")
                with mock.patch.object(nodefile, "write_file", side_effect=crash):
                    with self.assertRaises(Crash):
                        D.create_node(VAULT, self.spec, **args)
                job = D._load(VAULT, self.key)
                self.assertFalse(target.exists())
                job["target"].pop("paragraphs_scope", None)
                job["target"]["paragraphs"] = [core.sha256_bytes(b"Verified on Linux.")]  # the earlier engine's
                D._save(VAULT, job)
                again = D.create_node(VAULT, self.spec, **args)
                self.assertEqual(again["distillation"]["status"], "complete")
                self.assertEqual(again["id"], job["target"]["id"])
                self.assertEqual(D.status(VAULT, self.key)["target"]["paragraphs"], job["target"]["paragraphs"])

            def test_legacy_whole_file_receipt_keeps_its_binding(self):
                out = self.create()
                legacy = D.status(VAULT, self.key)
                legacy["target"] = {k: v for k, v in legacy["target"].items() if k not in ("paragraphs", "paragraphs_scope")}
                target = VAULT.root / out["path"]
                body = contract.parse(target).body
                write.update_node(VAULT, out["id"], body=body.rstrip() + "\n\nA later, unrelated note.\n",
                                  expect_hash=core.sha256_file(target))
                self.assertEqual(D.verify_receipt(VAULT, legacy)["status"], "pending")

            def test_two_jobs_same_hub_keep_receipts_complete(self):
                self.create()
                second_key = self.key + "-second"
                try:
                    second = D.create_node(VAULT, dict(self.spec, key=second_key),
                                           **dict(self.args, title=self.args["title"] + "-second"))
                    self.assertEqual(second["distillation"]["status"], "complete")
                    self.assertEqual(D.status(VAULT, self.key)["status"], "complete")
                finally:
                    D._job_path(VAULT, second_key).unlink(missing_ok=True)

            def test_resume_preserves_concurrent_hub_addition(self):
                with self.fail_hub():
                    self.create()
                prior = contract.parse(self.hub).body
                write.update_node(VAULT, "W1", body=prior + "\\n- [[" + self.source["name"] + "]]",
                                  expect_hash=core.sha256_file(self.hub))
                out = self.create()
                self.assertEqual(out["distillation"]["status"], "complete")
                links = contract.parse(self.hub).wikilinks()
                self.assertIn(self.source["name"], links)
                self.assertIn(self.args["title"], links)

            def test_hub_link_removal_invalidates_receipt(self):
                self.create()
                write.update_node(VAULT, "W1", old_text="- [[" + self.args["title"] + "]]",
                                  new_text="")
                self.assertEqual(D.status(VAULT, self.key)["status"], "pending")

            def test_unrelated_existing_citation_survives(self):
                # A citation the target held before v5.4 — a record section, which is no
                # longer a derived-from target — need not be a valid distillation input.
                record = VAULT.root / "00_Scope/W1/_raw/legacy-reference.md"
                record.parent.mkdir(exist_ok=True)
                record.write_text("legacy section content", encoding="utf-8")
                existing = write.create_node(VAULT, self.args["title"], "old", "old retained knowledge",
                                             "fable-5", space="00_Scope/W1")
                path = VAULT.root / existing["path"]
                legacy = b'derived-from: "[[00_Scope/W1/_raw/legacy-reference.md#section]]"\n'
                path.write_bytes(path.read_bytes().replace(b"summary:", legacy + b"summary:", 1))
                out = D.update_node(VAULT, self.spec, name=existing["id"], body=self.args["body"],
                                    expect_hash=core.sha256_file(path))
                self.assertEqual(out["distillation"]["status"], "complete")

            def test_anchor_normalization_noop_is_rejected(self):
                existing = write.create_node(VAULT, self.args["title"], "old", "retained knowledge",
                                             "fable-5", space="00_Scope/W1")
                with self.assertRaises(write.WriteError):
                    D.update_node(VAULT, self.spec, name=existing["id"],
                                  old_text="retained knowledge", new_text="retained knowledge  ")
                self.assertIsNone(D._load(VAULT, self.key))
                self.assertEqual(core.sha256_file(VAULT.root / existing["path"]), existing["new_hash"])

            def test_required_provenance_alias_cannot_be_removed(self):
                existing = write.create_node(VAULT, self.args["title"], "old", "old retained knowledge",
                                             "fable-5", space="00_Scope/W1")
                alias = "[[" + self.name + "-source|근거]]"
                with self.assertRaises(write.WriteError):
                    D.update_node(VAULT, self.spec, name=existing["id"], body="new retained knowledge",
                                  expect_hash=existing["new_hash"],
                                  remove_edges={"derived-from": alias})
                self.assertIsNone(D._load(VAULT, self.key))
                self.assertEqual(core.sha256_file(VAULT.root / existing["path"]), existing["new_hash"])

            def test_malformed_evidence_line_is_refused(self):
                # The distill path passes the same write check as a plain write (#321).
                self.args["body"] += "\n\n# 관측\n\n- 2026-11-09 · 사용자 대화 · 지지 — not a coordinate"
                with self.assertRaises(write.WriteError) as caught:
                    self.create()
                self.assertTrue(any(v.startswith("Malformed observation line") for v in caught.exception.violations),
                                caught.exception.violations)
                self.assertFalse((VAULT.root / "00_Scope/W1" / (self.args["title"] + ".md")).exists())

            def test_required_provenance_cannot_be_removed(self):
                existing = write.create_node(VAULT, self.args["title"], "old", "old retained knowledge",
                                             "fable-5", space="00_Scope/W1")
                with self.assertRaises(write.WriteError):
                    D.update_node(VAULT, self.spec, name=existing["id"], body="new retained knowledge",
                                  expect_hash=existing["new_hash"],
                                  remove_edges={"derived-from": self.source["id"]})
                self.assertIsNone(D._load(VAULT, self.key))
                self.assertEqual(core.sha256_file(VAULT.root / existing["path"]), existing["new_hash"])

            def test_review_summary_followup_without_distill_preserves_receipt(self):
                existing = write.create_node(
                    VAULT, self.args["title"], "수동 승인 뒤 적용",
                    "스테이징은 수동 승인 뒤에 적용한다.", "fable-5", space="00_Scope/W1")
                out = D.update_node(
                    VAULT, self.spec, name=existing["id"],
                    old_text="스테이징은 수동 승인 뒤에 적용한다.",
                    new_text="결정 STG-42. 스테이징은 CI dry-run 통과 시 자동 적용한다.")
                self.assertEqual(out["distillation"]["status"], "complete")
                self.assertIn("review_summary", out)
                self.assertEqual(out["review_summary"]["summary"], "수동 승인 뒤 적용")
                self.assertIn("omit distill", out["review_summary"]["note"])
                # Reusing the same distill key for the summary follow-up is refused.
                with self.assertRaises(write.WriteError) as caught:
                    D.update_node(
                        VAULT, self.spec, name=existing["id"],
                        expect_hash=out["new_hash"], summary="CI dry-run 통과 시 자동 적용")
                self.assertIn("already bound", str(caught.exception))
                # Calling plain update_node without distill updates summary and keeps receipt complete.
                fixed = write.update_node(
                    VAULT, name=existing["id"],
                    expect_hash=out["new_hash"], summary="CI dry-run 통과 시 자동 적용")
                self.assertTrue(fixed["ok"])
                self.assertNotIn("review_summary", fixed)
                self.assertEqual(D.status(VAULT, self.key)["status"], "complete")

        class Step1ProvenanceFoundation(unittest.TestCase):
            """#491 Step 1: prose 분리, 복수 좌표·2칸 읽기 파서, 추적 원장, 구형 판정기, read_cited(node)."""

            def test_prose_split_observations_edge_cases(self):
                from osk import prose, rechecks
                self.assertIs(rechecks.evidence_span, prose.evidence_span)
                body = "주장 본문.\n\n# 관측\n\n- 2026-11-09 · `a#1` · 지지 — ok\n"
                main, obs = prose.split_observations(body)
                self.assertEqual(main.strip(), "주장 본문.")
                self.assertTrue(obs.startswith("# 관측"))
                self.assertEqual(prose.main_prose(body), "주장 본문.")
                # 코드 펜스 안의 `# 관측`은 관측 절이 아니다
                fenced = "주장.\n\n```markdown\n# 관측\n\n- fake\n```\n"
                self.assertIsNone(prose.evidence_span(fenced))
                self.assertEqual(prose.split_observations(fenced), (fenced, ""))
                # 앞선 `# 관측` 뒤에 다른 최상위 절이 있고 끝에 진짜 `# 관측`이 있으면 끝 절만 분리
                dup = "주장.\n\n# 관측\n\n옛 줄\n\n## 후속\n\n남는 절.\n\n# 관측\n\n- 2026-11-09 · `a#1` · 지지 — 끝\n"
                m2, o2 = prose.split_observations(dup)
                self.assertIn("## 후속", m2)
                self.assertTrue(o2.startswith("# 관측\n\n- 2026-11-09"))
                # `# 관측` 뒤에 다른 `# 절`이 오면 관측 절이 아니다
                trailing = "주장.\n\n# 관측\n\n- x\n\n# 다른절\n\n끝\n"
                self.assertIsNone(prose.evidence_span(trailing))
                # 본문 맨 앞 `# 관측`은 노드 제목이지 관측 절이 아니다
                title_only = "# 관측\n\n관측이라는 개념의 설명."
                self.assertIsNone(prose.evidence_span(title_only))

            def test_remaining_derived_round_is_read_only_for_v1(self):
                from types import SimpleNamespace
                from osk import distillation_store as store, graph
                rec = raw.append_rounds(VAULT, "repo/legacy", "old-derived", [("question", "answer")])
                ref = rec["round_refs"][0]
                n = SimpleNamespace(meta={"derived-from": [f"[[{ref}]]"]}, body="Claim.")
                idx = graph.Index(VAULT)
                with mock.patch.object(raw, "read_exact", side_effect=AssertionError("unexpected record read")):
                    self.assertEqual(store.cited_sources(VAULT, n, idx), set())
                self.assertEqual(store.cited_sources(VAULT, n, idx, legacy=True), {raw.canonical_ref(VAULT, ref)})

            def test_multi_round_coord_and_dual_read_parser(self):
                from osk import evidence, raw
                self.assertEqual(raw.parse_round_coord("c38d8ef2#12,45–47,88"),
                                 ("c38d8ef2", [(12, 12), (45, 47), (88, 88)]))
                self.assertEqual(raw.parse_round_coord("c38d8ef2#12,45-47,88"),
                                 ("c38d8ef2", [(12, 12), (45, 47), (88, 88)]))
                self.assertEqual(raw.format_round_coord("c38d8ef2", [88, 46, 12, 45, 47, 12]),
                                 "c38d8ef2#12,45–47,88")
                # 역순, 0, 초대형 DoS 범위, 항목 상한 초과는 None으로 거부
                for bad in ("c38d8ef2#5–2", "c38d8ef2#0", "c38d8ef2#1–999999999999",
                            "c38d8ef2#" + ",".join(str(i) for i in range(1, 66))):
                    self.assertIsNone(raw.parse_round_coord(bad), bad)
                # 범위 내 결번·없는 라운드는 무음 누락 없이 None 반환
                self.assertIsNone(raw.expand_round_coord("c38d8ef2#1–3", {1, 3}))
                self.assertIsNone(raw.expand_round_coord("c38d8ef2#1,99", {1, 2, 3}))
                self.assertEqual(raw.expand_round_coord("c38d8ef2#1,3–4", {1, 2, 3, 4}),
                                 ("c38d8ef2", [1, 3, 4]))
                # 실제 기록에서 복수 라운드 read_round 및 없는 라운드 거부 확인
                rec_name = "claude-491multi" + "a" * 24
                r1 = raw.append_rounds(VAULT, "repo/491", rec_name, [
                    ("질문 1", "답변 1"), ("질문 2", "답변 2"), ("질문 3", "답변 3")])
                short = raw.Records(VAULT).short(rec_name)
                got = raw.read_round(VAULT, f"{short}#1,3", max_chars=4000, view="full")
                self.assertTrue(got["ok"])
                self.assertEqual(got["indices"], [1, 3])
                self.assertEqual([x["index"] for x in got["rounds"]], [1, 3])
                with self.assertRaises(write.WriteError):
                    raw.read_round(VAULT, f"{short}#1,99", max_chars=4000, view="full")
                with self.assertRaises(write.WriteError):
                    raw.read_round(VAULT, f"{short}#1–999999999999", max_chars=4000, view="full")
                # 2칸 공식 문법 vs 구형 3칸 읽기 호환 파서 분리 (Step 2b)
                mixed = (
                    "주장.\n\n# 관측\n\n"
                    f"- 2026-11-09 · `{short}#1,3` · 지지 — 구형 3칸\n"
                    f"- 2026-11-10 · `{short}#2` — 신형 2칸\n"
                )
                self.assertEqual(len(evidence.malformed(mixed)), 0)
                self.assertEqual(len([m for _, m in evidence.scan(mixed, compat=False) if m]), 1)
                self.assertEqual(len(evidence.legacy_3col_lines(mixed)), 1)
                compat = evidence.lines(mixed)
                self.assertEqual(len(compat), 2)
                self.assertEqual((compat[0].group(1), compat[0].group(2), compat[0].group(3), compat[0].group(4)),
                                 ("2026-11-09", f"{short}#1,3", "지지", "구형 3칸"))
                self.assertEqual((compat[1].group(1), compat[1].group(2), compat[1].group(3), compat[1].group(4)),
                                 ("2026-11-10", f"{short}#2", None, "신형 2칸"))
                self.assertEqual(len(evidence.cited_rounds(VAULT, mixed, compat=True)), 3)
                self.assertEqual(len(evidence.cited_rounds(VAULT, mixed, compat=False)), 1)

            def test_provenance_ledger_crash_union_conflict_and_revert(self):
                from osk import approval_acts, approvals, cli, provenance, region_tree, validate
                src = write.create_node(VAULT, "ProvSrc491", "src", "source claim 491",
                                        "fable-5", space="00_Scope/W1")
                key = "prov-491-crash-test"
                spec = {"key": key, "sources": [src["id"]], "hub": "W1"}
                # 1) 노드·허브 저장 후 provenance append 실패 시 ACK 차단(pending), resume으로 복구
                with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                    failed = D.create_node(VAULT, spec, title="ProvCrash491", summary="crash",
                                           body="claim saved before ledger", drafter="fable-5",
                                           space="00_Scope/W1")
                self.assertEqual(failed["distillation"]["status"], "pending")
                self.assertEqual(failed["distillation"]["preservation"]["status"], "complete")
                self.assertEqual(D.status(VAULT, key)["status"], "pending")
                resumed = D.resume(VAULT, key)
                self.assertEqual(resumed["distillation"]["status"], "complete")
                self.assertEqual(D.status(VAULT, key)["status"], "complete")
                # 최소 스키마 검증: 기기 로컬 필드 미포함, 비보호 영역은 region_heads 생략
                rows = provenance.read_rows(VAULT)
                mine = [r for r in rows if r.get("node_id") == failed["id"]]
                self.assertEqual(len(mine), 1)
                self.assertFalse({"path", "native", "native_user", "binding", "paragraphs", "region_heads"} & set(mine[0]))
                # 2) 동일 페이로드 중복(merge=union)은 검증 통과 및 논리 중복 제거
                eid = mine[0]["event_id"]
                core.ledger_append(VAULT.provenance, {
                    "version": 1, "event_id": eid, "kind": "distilled",
                    "node_id": failed["id"], "sources": mine[0]["sources"],
                })
                self.assertEqual(provenance.schema_errors(provenance.read_rows(VAULT)), [])
                self.assertEqual(len(provenance.index_events(provenance.read_rows(VAULT))[failed["id"]]), 1)
                # 3) 보호영역 revert 시 append-only 취소 이벤트 기록 및 재사용 거부
                approval_acts.protect(VAULT, "00_Scope/W1", "test revert revocation")
                try:
                    rev_key = "prov-491-revert-test"
                    rev_out = D.create_node(VAULT, {"key": rev_key, "sources": [src["id"]], "hub": "W1"},
                                            title="ProvRevert491", summary="rev",
                                            body="will be reverted", drafter="fable-5", space="00_Scope/W1")
                    self.assertEqual(rev_out["distillation"]["status"], "complete")
                    rev_job = D._load(VAULT, rev_key)
                    rev_eid = rev_job["provenance_event_id"]
                    rev_heads = rev_job.get("provenance_region_heads")
                    self.assertIn("00_Scope/W1", rev_heads or {})
                    self.assertTrue(provenance.has_active_event(
                        VAULT, rev_eid, rev_out["id"], rev_job["sources"], region_heads=rev_heads))
                    base = approvals.approved_hash(VAULT, "00_Scope/W1")
                    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
                    approval_acts.revert(VAULT, "00_Scope/W1", base, work, "revert test")
                    self.assertFalse(provenance.has_active_event(
                        VAULT, rev_eid, rev_out["id"], rev_job["sources"], region_heads=rev_heads))
                    idx_ev = provenance.index_events(provenance.read_rows(VAULT))[rev_out["id"]]
                    self.assertEqual(idx_ev[0]["status"], "revoked")
                    with self.assertRaises(write.WriteError):
                        provenance.record_distilled(
                            VAULT, rev_key, rev_out["id"], rev_job["sources"],
                            event_id=rev_eid, region_heads=rev_heads)
                    # 3b) 보호영역 append 실패 → 승인 → resume → 무관한 변경(및 자기 미승인 편집) 반려 시 보존,
                    #     반대로 승인 없이 resume한 미승인 이벤트는 반려 시 정상 취소
                    import mcp_server as m
                    unrel = write.create_node(VAULT, "ProvCrashUnrel491", "u", "unrelated body",
                                              "fable-5", space="00_Scope/W1")
                    approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "seed unrelated")
                    ca_key = "prov-491-crash-approve-resume"
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        ca_fail = D.create_node(
                            VAULT, {"key": ca_key, "sources": [src["id"]], "hub": "W1"},
                            title="ProvCrashApprove491", summary="ca",
                            body="approved before provenance resume", drafter="fable-5", space="00_Scope/W1")
                    self.assertEqual(ca_fail["distillation"]["status"], "pending")
                    self.assertEqual(ca_fail["distillation"]["preservation"]["status"], "complete")
                    q_ca = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve before resume")
                    ca_job = D._load(VAULT, ca_key)
                    ca_eid = ca_job["provenance_event_id"]
                    # Step 2a A2: 승인 직전 미완료 로컬 증류 출처를 먼저 원장에 flush해 provenance_seen에 정식 포함한다
                    self.assertIn(
                        ca_eid,
                        provenance.accepted_event_ids(provenance.read_rows(VAULT), set(q_ca.get("provenance_seen") or ())))
                    ca_res = D.resume(VAULT, ca_key)
                    self.assertEqual(ca_res["distillation"]["status"], "complete")
                    ca_receipt = D.status(VAULT, ca_key)
                    self.assertEqual(ca_receipt["provenance_event_id"], ca_eid)
                    # 무관한 노드 수정 후 반려: 승인 후 복구된 출처와 영수증은 active/complete로 유지돼야 한다
                    write.update_node(VAULT, unrel["id"], body="unrelated pending edit",
                                      expect_hash=core.sha256_file(VAULT.root / unrel["path"]))
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert unrelated after resume")
                    ca_evs = {e["event_id"]: e for e in provenance.index_events(provenance.read_rows(VAULT))[ca_fail["id"]]}
                    self.assertEqual(ca_evs[ca_eid]["status"], "active")
                    self.assertEqual(D.verify_receipt(VAULT, ca_receipt)["status"], "complete")
                    self.assertIn(src["id"], {s["ref"] for s in m.read_cited(node=ca_fail["id"])["sources"]
                                              if s["status"] == "active"})
                    # 같은 노드 자체를 미승인 편집한 뒤 승인본 Q로 반려해도 복구된 출처는 여전히 active다
                    write.update_node(VAULT, ca_fail["id"], body="unapproved overwrite of resumed node",
                                      expect_hash=core.sha256_file(VAULT.root / ca_fail["path"]))
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert self edit back to Q")
                    ca_evs2 = {e["event_id"]: e for e in provenance.index_events(provenance.read_rows(VAULT))[ca_fail["id"]]}
                    self.assertEqual(ca_evs2[ca_eid]["status"], "active")
                    self.assertEqual(D.verify_receipt(VAULT, ca_receipt)["status"], "complete")
                    # 반대로 승인 없이 append 실패 → resume → 반려하면 미승인 이벤트는 정상 취소된다
                    cu_key = "prov-491-crash-unapproved-resume"
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        cu_fail = D.create_node(
                            VAULT, {"key": cu_key, "sources": [src["id"]], "hub": "W1"},
                            title="ProvCrashUnapproved491", summary="cu",
                            body="never approved before resume", drafter="fable-5", space="00_Scope/W1")
                    self.assertEqual(cu_fail["distillation"]["status"], "pending")
                    self.assertEqual(D.resume(VAULT, cu_key)["distillation"]["status"], "complete")
                    cu_eid = D._load(VAULT, cu_key)["provenance_event_id"]
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert unapproved resumed")
                    cu_evs = {e["event_id"]: e for e in provenance.index_events(provenance.read_rows(VAULT))[cu_fail["id"]]}
                    self.assertEqual(cu_evs[cu_eid]["status"], "revoked")
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")

                # 4) 같은 event_id에 다른 출처 충돌 시 거부 및 schema_errors 적발
                bad_rows = provenance.read_rows(VAULT) + [{
                    "version": 1, "event_id": eid, "kind": "distilled",
                    "node_id": failed["id"], "sources": [{"ref": "other", "hash": "sha256:00"}],
                }]
                self.assertTrue(any("event_id conflict" in e for e in provenance.schema_errors(bad_rows)))
                with self.assertRaises(write.WriteError):
                    provenance.record_distilled(VAULT, key, failed["id"],
                                                [{"ref": "other", "hash": "sha256:00"}], event_id=eid)

            def test_provenance_readded_paragraph_with_new_source_is_revoked_on_revert(self):
                """문단 제거 후 새 출처로 같은 문단을 재증류·반려할 때 기존 승인본의 문단 일치로 오인증하지 않는다."""
                import mcp_server as m
                from osk import approval_acts, approvals, graph, provenance, region_tree
                target = write.create_node(
                    VAULT, "ProvReadd491", "readd",
                    "Paragraph A stays.\n\nParagraph B originally without source.",
                    "fable-5", space="00_Scope/W1")
                new_src = write.create_node(
                    VAULT, "ProvReaddNewSrc491", "ns", "brand new source S",
                    "fable-5", space="00_Scope/W1")
                approval_acts.protect(VAULT, "00_Scope/W1", "baseline with A and B")
                try:
                    tpath = VAULT.root / target["path"]
                    # 1) 미승인 편집으로 문단 B 제거
                    write.update_node(VAULT, target["id"], body="Paragraph A stays.",
                                      expect_hash=core.sha256_file(tpath))
                    # 2) 새 출처 S로 문단 B를 다시 추가하는 정상 증류
                    readd_key = "prov-491-readd-b-new-src"
                    out = D.update_node(
                        VAULT, {"key": readd_key, "sources": [new_src["id"]], "hub": "W1"},
                        name=target["id"],
                        body="Paragraph A stays.\n\nParagraph B originally without source.",
                        expect_hash=core.sha256_file(tpath))
                    self.assertEqual(out["distillation"]["status"], "complete")
                    rec = D.status(VAULT, readd_key)
                    readd_eid = rec["provenance_event_id"]
                    # 기존 승인본은 증류 이전 세대이자 출처 S를 인용하지 않으므로 accepted_regions에 기록되면 안 된다
                    self.assertNotIn("provenance_accepted_regions", rec)
                    row = next(r for r in provenance.read_rows(VAULT) if r.get("event_id") == readd_eid)
                    self.assertNotIn("accepted_regions", row)
                    # 3) 반려 시 새 출처 S의 인용이 사라지므로 원장 이벤트도 반드시 revoked 되어야 한다
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert readd")
                    evs = {e["event_id"]: e for e in provenance.index_events(provenance.read_rows(VAULT))[target["id"]]}
                    self.assertEqual(evs[readd_eid]["status"], "revoked")
                    cited = m.read_cited(node=target["id"])
                    self.assertTrue(cited["ok"], cited)
                    self.assertNotIn(new_src["id"], {s["ref"] for s in cited["sources"] if s["status"] == "active"})
                    self.assertIn(new_src["id"], {s["ref"] for s in cited["sources"] if s["status"] == "revoked"})
                    # 4) append 실패 후 후속 승인 Q가 문단 B는 담았지만 출처 S 인용이 빠진 경우에도 승인본으로 인정 금지
                    write.update_node(VAULT, target["id"], body="Paragraph A stays.",
                                      expect_hash=core.sha256_file(tpath))
                    c_key = "prov-491-readd-no-cite-in-Q"
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        c_fail = D.update_node(
                            VAULT, {"key": c_key, "sources": [new_src["id"]], "hub": "W1"},
                            name=target["id"],
                            body="Paragraph A stays.\n\nParagraph B originally without source.",
                            expect_hash=core.sha256_file(tpath))
                    self.assertEqual(c_fail["distillation"]["status"], "pending")
                    write.update_node(
                        VAULT, target["id"],
                        body="Paragraph A stays.\n\nParagraph B originally without source.\n\nExtra approved note.",
                        remove_edges={"derived-from": [new_src["id"]]},
                        expect_hash=core.sha256_file(tpath))
                    approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve B without S")
                    c_job = D._load(VAULT, c_key)
                    self.assertEqual(D._approved_target_regions(VAULT, c_job, graph.Index(VAULT)), {})
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")


            def test_provenance_revert_cross_device_and_preserves_approved_history(self):
                import mcp_server as m
                from osk import approval_acts, approvals, distillation_store as ds, provenance, region_tree
                src1 = write.create_node(VAULT, "ProvCrossSrc1", "s1", "source one",
                                         "fable-5", space="00_Scope/W1")
                src2 = write.create_node(VAULT, "ProvCrossSrc2", "s2", "source two",
                                         "fable-5", space="00_Scope/W1")
                other = write.create_node(VAULT, "ProvOtherUnrel", "o", "unrelated node",
                                          "fable-5", space="00_Scope/W1")
                approval_acts.protect(VAULT, "00_Scope/W1", "cross-device revert test")
                try:
                    # 1) 과거 승인된 증류: 이후 정상 편집으로 원 문단이 바뀌어도 무관한 반려에서 보존돼야 한다
                    keep_out = D.create_node(
                        VAULT, {"key": "prov-cross-keep", "sources": [src1["id"]], "hub": "W1"},
                        title="ProvCrossKeep", summary="keep",
                        body="original distilled paragraph", drafter="fable-5", space="00_Scope/W1")
                    keep_id = keep_out["id"]
                    keep_eid = D._load(VAULT, "prov-cross-keep")["provenance_event_id"]
                    b1 = approvals.approved_hash(VAULT, "00_Scope/W1")
                    w1 = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
                    r1 = approval_acts.approve(VAULT, "00_Scope/W1", b1, w1, "approve initial distill")
                    # 원 증류 문단을 아예 교체하는 후속 승인 편집(로컬 저널 target_matches_disk()는 False가 된다)
                    keep_hash = core.sha256_file(VAULT.root / keep_out["path"])
                    write.update_node(VAULT, keep_id, body="completely rewritten after approval",
                                      expect_hash=keep_hash)
                    b2 = approvals.approved_hash(VAULT, "00_Scope/W1")
                    w2 = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
                    r2 = approval_acts.approve(VAULT, "00_Scope/W1", b2, w2, "approve rewrite")
                    # 무관한 노드를 고친 뒤 반려 — 과거 승인된 ProvCrossKeep의 출처는 절대 취소되면 안 된다
                    other_hash = core.sha256_file(VAULT.root / other["path"])
                    write.update_node(VAULT, other["id"], body="unrelated pending edit",
                                      expect_hash=other_hash)
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert unrelated edit")
                    evs_after_unrel = {e["event_id"]: e for e in provenance.index_events(provenance.read_rows(VAULT))[keep_id]}
                    self.assertEqual(evs_after_unrel[keep_eid]["status"], "active")
                    # 2) 다른 기기(로컬 저널 없음)에서의 반려: 신규 생성 + 기존 노드 증류 추가 모두 취소돼야 한다
                    new_out = D.create_node(
                        VAULT, {"key": "prov-cross-new", "sources": [src2["id"]], "hub": "W1"},
                        title="ProvCrossNew", summary="new",
                        body="unapproved new node", drafter="fable-5", space="00_Scope/W1")
                    new_eid = D._load(VAULT, "prov-cross-new")["provenance_event_id"]
                    keep_hash2 = core.sha256_file(VAULT.root / keep_out["path"])
                    upd_out = D.update_node(
                        VAULT, {"key": "prov-cross-upd", "sources": [src2["id"]], "hub": "W1"},
                        name=keep_id,
                        body="completely rewritten after approval\n\nunapproved distilled addition",
                        expect_hash=keep_hash2)
                    self.assertEqual(upd_out["distillation"]["status"], "complete")
                    upd_eid = D._load(VAULT, "prov-cross-upd")["provenance_event_id"]
                    # 다른 clone/기기 환경을 모사하기 위해 기기 로컬 증류 저널을 전부 제거한다
                    for jpath, _job in list(ds.iter_jobs(VAULT)):
                        jpath.unlink(missing_ok=True)
                    self.assertEqual(list(ds.iter_jobs(VAULT)), [])
                    # 승인 경계 확인: r2까지의 승인 기록만 provenance_seen에 포함된다
                    acc_heads = approvals.accepted_provenance_heads(VAULT, "00_Scope/W1")
                    self.assertTrue(acc_heads)
                    self.assertIn(keep_eid, provenance.accepted_event_ids(provenance.read_rows(VAULT), acc_heads))
                    self.assertNotIn(new_eid, provenance.accepted_event_ids(provenance.read_rows(VAULT), acc_heads))
                    self.assertNotIn(upd_eid, provenance.accepted_event_ids(provenance.read_rows(VAULT), acc_heads))
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "cross-device revert")
                    by_node = provenance.index_events(provenance.read_rows(VAULT))
                    new_evs = {e["event_id"]: e for e in by_node[new_out["id"]]}
                    keep_evs = {e["event_id"]: e for e in by_node[keep_id]}
                    self.assertEqual(new_evs[new_eid]["status"], "revoked")
                    self.assertEqual(keep_evs[upd_eid]["status"], "revoked")
                    self.assertEqual(keep_evs[keep_eid]["status"], "active")
                    # read_cited(node=...)에서도 취소된 출처는 active로 나오지 않고, 승인된 출처만 active로 남는다
                    cited = m.read_cited(node=keep_id)
                    self.assertTrue(cited["ok"], cited)
                    active_refs = {s["ref"] for s in cited["sources"] if s["status"] == "active"}
                    revoked_refs = {s["ref"] for s in cited["sources"] if s["status"] == "revoked"}
                    self.assertIn(src1["id"], active_refs)
                    self.assertNotIn(src2["id"], active_refs)
                    self.assertIn(src2["id"], revoked_refs)
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")


            def test_provenance_concurrent_two_device_approve_merge_revert(self):
                """두 기기가 같은 승인본 P에서 독립 변경 후 A가 Q를 승인하고, 병합 뒤 B의 미승인 증류를 반려하는 회귀시험."""
                import json
                import mcp_server as m
                from osk import approval_acts, approvals, distillation_store as ds, provenance, region_tree
                src_a = write.create_node(VAULT, "ConcSrcA", "sa", "source A", "fable-5", space="00_Scope/W1")
                src_b = write.create_node(VAULT, "ConcSrcB", "sb", "source B", "fable-5", space="00_Scope/W1")
                node_a = write.create_node(VAULT, "ConcNodeA", "na", "base body A", "fable-5", space="00_Scope/W1")
                node_b = write.create_node(VAULT, "ConcNodeB", "nb", "base body B", "fable-5", space="00_Scope/W1")
                p_rec = approval_acts.protect(VAULT, "00_Scope/W1", "shared base P")
                try:
                    # 공통 기준 P의 provenance.jsonl 및 NodeB 스냅샷 저장
                    prov_at_p = VAULT.provenance.read_bytes() if VAULT.provenance.exists() else b""
                    node_b_path = VAULT.root / node_b["path"]
                    node_b_at_p = node_b_path.read_bytes()
                    # 기기 B (P 기준, A의 승인을 모름): NodeB에 미승인 증류 추가
                    b_out = D.update_node(
                        VAULT, {"key": "conc-device-b", "sources": [src_b["id"]], "hub": "W1"},
                        name=node_b["id"], body="base body B\n\ndevice B unapproved distill",
                        expect_hash=core.sha256_bytes(node_b_at_p))
                    self.assertEqual(b_out["distillation"]["status"], "complete")
                    b_eid = D._load(VAULT, "conc-device-b")["provenance_event_id"]
                    b_prov_row = next(r for r in provenance.read_rows(VAULT) if r.get("event_id") == b_eid)
                    self.assertEqual((b_prov_row.get("region_heads") or {}).get("00_Scope/W1"), p_rec["rid"])
                    node_b_after_b = node_b_path.read_bytes()
                    # 기기 A 상태로 복구(B의 변경과 로컬 저널을 아직 받지 않은 상태)
                    D._job_path(VAULT, "conc-device-b").unlink(missing_ok=True)
                    VAULT.provenance.write_bytes(prov_at_p)
                    node_b_path.write_bytes(node_b_at_p)
                    # 기기 A (P 기준): NodeA에 증류 후 승인본 Q 확정
                    node_a_path = VAULT.root / node_a["path"]
                    a_out = D.update_node(
                        VAULT, {"key": "conc-device-a", "sources": [src_a["id"]], "hub": "W1"},
                        name=node_a["id"], body="base body A\n\ndevice A approved distill",
                        expect_hash=core.sha256_file(node_a_path))
                    self.assertEqual(a_out["distillation"]["status"], "complete")
                    a_eid = D._load(VAULT, "conc-device-a")["provenance_event_id"]
                    a_prov_row = next(r for r in provenance.read_rows(VAULT) if r.get("event_id") == a_eid)
                    q_rec = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "device A approves Q")
                    self.assertIn(a_prov_row["rid"], q_rec.get("provenance_seen") or ())
                    self.assertNotIn(b_prov_row["rid"], q_rec.get("provenance_seen") or ())
                    # Git 병합(merge=union + B의 작업본 반영, 로컬 저널 없음)
                    with open(VAULT.provenance, "a", encoding="utf-8") as f:
                        f.write(json.dumps(b_prov_row, ensure_ascii=False) + "\n")
                    node_b_path.write_bytes(node_b_after_b)
                    for jpath, _job in list(ds.iter_jobs(VAULT)):
                        jpath.unlink(missing_ok=True)
                    # 병합 후 B의 미승인 증류를 승인본 Q로 반려
                    approval_acts.revert(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert B after Q")
                    by_node = provenance.index_events(provenance.read_rows(VAULT))
                    self.assertEqual({e["event_id"]: e["status"] for e in by_node[node_b["id"]]}[b_eid], "revoked")
                    self.assertEqual({e["event_id"]: e["status"] for e in by_node[node_a["id"]]}[a_eid], "active")
                    cited_b = m.read_cited(node=node_b["id"])
                    self.assertTrue(cited_b["ok"], cited_b)
                    self.assertEqual([s for s in cited_b["sources"] if s["status"] == "active"], [])
                    self.assertEqual({s["ref"] for s in cited_b["sources"] if s["status"] == "revoked"}, {src_b["id"]})
                    cited_a = m.read_cited(node=node_a["id"])
                    self.assertTrue(cited_a["ok"], cited_a)
                    self.assertIn(src_a["id"], {s["ref"] for s in cited_a["sources"] if s["status"] == "active"})
                    self.assertEqual(node_b_path.read_bytes(), node_b_at_p)
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")


            def test_growth_review_and_verify_receipt_block_revoked_and_conflicted_provenance(self):
                """성장 기록부와 verify_receipt가 취소·충돌 출처를 재활성화·우회하지 않고 구형 호환은 유지하는지 검증."""
                import mcp_server as m
                from osk import approval_acts, approvals, growth_ledger, provenance, region_tree
                dom_space = f"{VAULT.domain}/Dom491"
                dom_dir = VAULT.root / dom_space
                dom_dir.mkdir(parents=True, exist_ok=True)
                write.create_node(VAULT, "Dom491", "domain hub", "Dom491 hub", "fable-5", space=dom_space)
                dom_node = write.create_node(VAULT, "DomNode491", "dom", "initial domain claim",
                                             "fable-5", space=dom_space)
                src_rev = write.create_node(VAULT, "DomSrcRev491", "sr", "revoked domain source",
                                            "fable-5", space="00_Scope/W1")
                src_conf = write.create_node(VAULT, "DomSrcConf491", "sc", "conflict domain source",
                                             "fable-5", space="00_Scope/W1")
                src_leg = write.create_node(VAULT, "DomSrcLeg491", "sl", "legacy growth source",
                                            "fable-5", space="00_Scope/W1")
                approval_acts.protect(VAULT, dom_space, "protect domain")
                orig_growth = growth_ledger.ledger_path(VAULT).read_bytes() if growth_ledger.ledger_path(VAULT).exists() else None
                try:
                    # 1) 보호된 Domain 기존 노드에 증류 추가 → 영수증이 provenance 결속 필드를 보존해야 한다
                    dom_path = VAULT.root / dom_node["path"]
                    upd = D.update_node(
                        VAULT, {"key": "dom-491-rev", "sources": [src_rev["id"]], "hub": "Dom491"},
                        name=dom_node["id"], body="initial domain claim\n\nadded domain distillation",
                        expect_hash=core.sha256_file(dom_path))
                    self.assertEqual(upd["distillation"]["status"], "complete")
                    receipt_rev = D.status(VAULT, "dom-491-rev")
                    self.assertTrue(receipt_rev.get("provenance_event_id"))
                    self.assertTrue(receipt_rev.get("provenance_sources"))
                    self.assertIn(dom_space, receipt_rev.get("provenance_region_heads") or {})
                    self.assertEqual(D.verify_receipt(VAULT, receipt_rev)["status"], "complete")
                    # 성장 기록부에 preserved 리뷰 저장 + 구형(pre-#491) preserved 리뷰 1건 추가
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {
                        "kind": "review", "key": "growth-rev-491", "manifest": "m1",
                        "outcome": "preserved", "target": "DomNode491", "reason": "preserved before revert",
                        "distillation": receipt_rev,
                    })
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {
                        "kind": "review", "key": "growth-leg-491", "manifest": "m0",
                        "outcome": "preserved", "target": "DomNode491", "reason": "legacy pre-491 review",
                        "distillation": {
                            "key": "legacy-pre-491-only",
                            "target": {"id": dom_node["id"], "name": "DomNode491", "path": dom_node["path"]},
                            "sources": [{"ref": src_leg["id"], "hash": src_leg["new_hash"]}],
                        },
                    })
                    # 반려 수행: 원장 이벤트는 revoked가 되고, 성장 기록부 경유로 active 재노출되면 안 된다
                    approval_acts.revert(
                        VAULT, dom_space, approvals.approved_hash(VAULT, dom_space),
                        region_tree.working_tree_hash(VAULT, dom_space), "revert domain distill")
                    cited = m.read_cited(node=dom_node["id"])
                    self.assertTrue(cited["ok"], cited)
                    active_refs = {s["ref"] for s in cited["sources"] if s["status"] == "active"}
                    revoked_refs = {s["ref"] for s in cited["sources"] if s["status"] == "revoked"}
                    self.assertNotIn(src_rev["id"], active_refs)
                    self.assertIn(src_rev["id"], revoked_refs)
                    # 구형 pre-#491 성장 기록부 호환은 그대로 유지된다
                    self.assertIn(src_leg["id"], active_refs)
                    # 2) 파일이 그대로라도 원장이 revoked·conflict이면 verify_receipt가 실패해야 하며,
                    #    신규 영수증에서 provenance_event_id를 떼어 구형 경로로 우회할 수 없어야 한다
                    upd_c = D.update_node(
                        VAULT, {"key": "dom-491-conf", "sources": [src_conf["id"]], "hub": "Dom491"},
                        name=dom_node["id"], body="initial domain claim\n\nconflict verify body",
                        expect_hash=core.sha256_file(dom_path))
                    self.assertEqual(upd_c["distillation"]["status"], "complete")
                    receipt_conf = D.status(VAULT, "dom-491-conf")
                    conf_eid = receipt_conf["provenance_event_id"]
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {
                        "kind": "review", "key": "growth-conf-491", "manifest": "m2",
                        "outcome": "preserved", "target": "DomNode491", "reason": "before conflict",
                        "distillation": receipt_conf,
                    })
                    orig_prov = VAULT.provenance.read_bytes()
                    try:
                        # 원장 event_id 충돌 주입(파일 본문·허브는 그대로 유지)
                        core.ledger_append(VAULT.provenance, {
                            "version": 1, "event_id": conf_eid, "kind": "distilled",
                            "node_id": dom_node["id"],
                            "sources": [{"ref": "tampered-src", "hash": "sha256:00"}],
                        })
                        self.assertEqual(D.verify_receipt(VAULT, receipt_conf)["status"], "pending")
                        stripped = {k: v for k, v in receipt_conf.items()
                                    if k not in ("provenance_event_id", "provenance_sources", "provenance_region_heads")}
                        self.assertEqual(D.verify_receipt(VAULT, stripped)["status"], "pending")
                        cited_c = m.read_cited(node=dom_node["id"])
                        self.assertTrue(cited_c["ok"], cited_c)
                        self.assertIn(conf_eid, [c["event_id"] for c in cited_c.get("conflicts") or ()])
                        self.assertNotIn(src_conf["id"], {s["ref"] for s in cited_c["sources"] if s["status"] == "active"})
                    finally:
                        VAULT.provenance.write_bytes(orig_prov)
                    # 정리용 반려 후 보호 해제
                    approval_acts.revert(
                        VAULT, dom_space, approvals.approved_hash(VAULT, dom_space),
                        region_tree.working_tree_hash(VAULT, dom_space), "cleanup dom")
                finally:
                    if orig_growth is None:
                        growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
                    else:
                        growth_ledger.ledger_path(VAULT).write_bytes(orig_growth)
                    if approvals.is_protected(VAULT, dom_space):
                        approval_acts.unprotect(VAULT, dom_space, "cleanup")

            def test_legacy_receipt_classifier_conservative_dry_run(self):
                from osk import distillation_store as ds, prose, raw
                rec = raw.append_rounds(VAULT, "repo/491leg", "claude-491leg" + "b" * 24, [("q", "a")])
                coord = raw.coordinate(VAULT, rec["path"], 1)
                obs_line = f"- 2026-11-09 · `{coord}` — observed"
                out = D.create_node(VAULT, {"key": "leg-491-main", "sources": [rec["round_refs"][0]], "hub": "W1"},
                                    title="Leg491Main", summary="leg",
                                    body=f"Original claim.\n\n# 관측\n\n{obs_line}\n",
                                    drafter="fable-5", space="00_Scope/W1")
                job = ds.load(VAULT, "leg-491-main")
                # Step 2 이전 전체 본문 결속 구형 저널 모사
                job["target"].pop("paragraphs_scope", None)
                job["target"]["paragraphs"] = sorted(
                    core.sha256_bytes(t.encode()) for t in prose.segment_texts(contract.parse(VAULT.root / out["path"]).body))
                ds.save(VAULT, job)
                # 원 파일 해시 일치: main과 obs 귀속이 정확히 분리된다
                c1 = ds.classify_legacy_job(VAULT, job)
                self.assertEqual(c1["status"], "ready_main_prose")
                self.assertEqual(c1["kept_main"], [core.sha256_bytes(b"Original claim.")])
                self.assertTrue(c1["dropped_obs"])
                # 본문 문단을 지우고 같은 문구를 관측 절에만 남긴 변조: 오인증 금지 → uncertain_keep_legacy
                target = VAULT.root / out["path"]
                raw_txt = target.read_text(encoding="utf-8")
                target.write_text(
                    raw_txt.replace("Original claim.", "Different body.", 1) + "\nOriginal claim.\n",
                    encoding="utf-8")
                c2 = ds.classify_legacy_job(VAULT, job)
                self.assertEqual(c2["status"], "uncertain_keep_legacy")
                # 전체 파일 구형 및 빈 paragraphs는 obs_only로 자동 해석 금지
                self.assertEqual(ds.classify_legacy_job(VAULT, {**job, "target": {
                    k: v for k, v in job["target"].items() if k != "paragraphs"}})["status"], "whole_file_legacy")
                self.assertEqual(ds.classify_legacy_job(VAULT, {**job, "target": {
                    **job["target"], "paragraphs": []}})["status"], "empty_invalid")
                # dry-run은 읽기 전용으로 저널을 고치지 않는다
                before_job = ds.load(VAULT, "leg-491-main")
                summary = ds.dry_run_legacy_paragraphs(VAULT)
                self.assertGreaterEqual(summary["total"], 1)
                self.assertEqual(ds.load(VAULT, "leg-491-main"), before_job)

            def test_read_cited_node_sources_pagination_and_exclusions(self):
                import json
                import mcp_server as m
                from osk import provenance, provenance_query, raw
                pairs = [(f"질문 {i}", f"답변 {i}") for i in range(1, 13)]
                rec = raw.append_rounds(VAULT, "repo/491q", "claude-491q" + "c" * 24, pairs)
                short = raw.Records(VAULT).short("claude-491q" + "c" * 24)
                obs_lines = [f"- 2026-11-09 · `{short}#1,3–4` — multi"]
                obs_lines.append(f"- 2026-11-09 · `{short}#5` · 지지 — legacy three col")
                obs_lines += [f"- 2026-11-09 · `{short}#{i}` — two col" for i in range(6, 13)]
                # 공식 2칸으로 증류 생성 뒤, 구형 3칸 읽기 호환 + 다수 2칸 줄은 파일에 보강
                n = D.create_node(
                    VAULT, {"key": "query-491-node", "sources": [rec["round_refs"][0], rec["round_refs"][2]], "hub": "W1"},
                    title="Query491Node", summary="q",
                    body=f"본문.\n\n# 관측\n\n- 2026-11-09 · `{short}#1,3–4` — multi\n",
                    drafter="fable-5", space="00_Scope/W1")
                p = VAULT.root / n["path"]
                p.write_text(p.read_text(encoding="utf-8") + "\n".join(obs_lines[1:]) + "\n", encoding="utf-8")
                # 동일 ref에 서로 다른 hash가 있는 보조 원장 이벤트는 합치지 않고 분리 유지
                provenance.record_distilled(VAULT, "query-491-diffhash", n["id"],
                                            [{"ref": rec["round_refs"][0], "hash": "sha256:deadbeef"}])
                # 상호 배타 인자 거부
                self.assertFalse(m.read_cited(node="Query491Node", ref=f"{short}#1")["ok"])
                self.assertFalse(m.read_cited(cursor="0")["ok"])
                # 페이지네이션: 작은 max_chars로 끝까지 순회 시 중복·누락 0
                collected, cursor = [], None
                pages = 0
                while True:
                    res = m.read_cited(node=n["id"], max_chars=500, cursor=cursor)
                    self.assertTrue(res["ok"], res)
                    self.assertLessEqual(len(json.dumps(res, ensure_ascii=False)), 500)
                    collected.extend(res["sources"])
                    pages += 1
                    if not res["truncated"]:
                        self.assertNotIn("next_cursor", res)
                        break
                    cursor = res["next_cursor"]
                    self.assertLess(pages, 30)
                self.assertGreater(pages, 1)
                self.assertEqual(len(collected), res["total"])
                # round 1은 observation+provenance+local_journal로 합쳐지고, 다른 hash 항목은 별도 유지
                r1_rows = [s for s in collected if s["ref"] == rec["round_refs"][0]]
                self.assertEqual(len(r1_rows), 2)
                self.assertTrue(any({"observation", "provenance", "local_journal"} <= set(s["origin"]) for s in r1_rows))
                self.assertTrue(any(s.get("hash") == "sha256:deadbeef" and s["origin"] == ["provenance"] for s in r1_rows))
                # 잘못된 cursor 거부
                self.assertFalse(m.read_cited(node=n["id"], cursor="not-a-number")["ok"])
                self.assertFalse(m.read_cited(node=n["id"], cursor="9999")["ok"])

            def test_read_cited_reports_conflicted_event_id_and_enforces_max_chars(self):
                import json
                import re
                import mcp_server as m
                from osk import provenance, provenance_query
                src = write.create_node(VAULT, "ProvConfSrc491", "s", "conflict source body",
                                        "fable-5", space="00_Scope/W1")
                out = D.create_node(
                    VAULT, {"key": "prov-491-conflict-query", "sources": [src["id"]], "hub": "W1"},
                    title="ProvConflictQuery491", summary="conf",
                    body="conflict query node body", drafter="fable-5", space="00_Scope/W1")
                nid = out["id"]
                eid = D._load(VAULT, "prov-491-conflict-query")["provenance_event_id"]
                orig_prov = VAULT.provenance.read_bytes() if VAULT.provenance.exists() else None
                try:
                    # merge=union 이후 동일 event_id에 서로 다른 페이로드가 충돌한 상태
                    core.ledger_append(VAULT.provenance, {
                        "version": 1, "event_id": eid, "kind": "distilled",
                        "node_id": nid, "sources": [{"ref": "other-conflict-src", "hash": "sha256:deadbeef"}],
                    })
                    rows = provenance.read_rows(VAULT)
                    by_node, conflicts_by_node = provenance.inspect_events(rows)
                    self.assertNotIn(eid, [e["event_id"] for e in by_node.get(nid, ())])
                    self.assertIn(eid, [c["event_id"] for c in conflicts_by_node.get(nid, ())])
                    self.assertNotIn(eid, [e["event_id"] for e in provenance.index_events(rows).get(nid, ())])
                    res = m.read_cited(node=nid)
                    self.assertTrue(res["ok"], res)
                    self.assertEqual([c["event_id"] for c in res.get("conflicts") or ()], [eid])
                    self.assertTrue(any("event_id conflict" in w for w in res.get("warnings") or ()))
                    # 충돌한 이벤트는 원장·로컬 저널 어느 경로로도 정상 active 출처로 반환되면 안 된다
                    self.assertEqual(res["sources"], [])
                finally:
                    if orig_prov is None:
                        VAULT.provenance.unlink(missing_ok=True)
                    else:
                        VAULT.provenance.write_bytes(orig_prov)
                # max_chars 엄격 상한: 1) 첫 항목이 예산 초과 시 최소 예산 명시 오류
                too_small = m.read_cited(node=nid, max_chars=200)
                self.assertFalse(too_small["ok"], too_small)
                msg = "; ".join(too_small.get("violations") or ())
                m_min = re.search(r"Set it to at least (\d+)", msg)
                self.assertIsNotNone(m_min, msg)
                needed = int(m_min.group(1))
                self.assertGreater(needed, 200)
                exact = m.read_cited(node=nid, max_chars=needed)
                self.assertTrue(exact["ok"], exact)
                self.assertLessEqual(len(json.dumps(exact, ensure_ascii=False)), needed)
                self.assertEqual(len(exact["sources"]), 1)
                # 2) 빈 페이지(출처 0건)에서도 메타데이터가 max_chars를 넘으면 최소 예산 명시 오류
                long_title = "LongMetadataNode491_" + ("x" * 90)
                empty_node = write.create_node(VAULT, long_title, "empty", "no sources here",
                                               "fable-5", space="00_Scope/W1")
                empty_small = m.read_cited(node=empty_node["id"], max_chars=200)
                self.assertFalse(empty_small["ok"], empty_small)
                msg_empty = "; ".join(empty_small.get("violations") or ())
                m_empty = re.search(r"Set it to at least (\d+)", msg_empty)
                self.assertIsNotNone(m_empty, msg_empty)
                empty_needed = int(m_empty.group(1))
                self.assertGreater(empty_needed, 200)
                empty_ok = m.read_cited(node=empty_node["id"], max_chars=empty_needed)
                self.assertTrue(empty_ok["ok"], empty_ok)
                self.assertEqual(empty_ok["sources"], [])
                self.assertLessEqual(len(json.dumps(empty_ok, ensure_ascii=False)), empty_needed)
                # 3) MIN_MAX_CHARS 미만 직접 호출 거부
                with self.assertRaises(write.WriteError):
                    provenance_query.node_sources(VAULT, nid, max_chars=50)

        class Step2aProofAndCoveredCore(unittest.TestCase):
            """#491 Step 2a: main_prose/digest 결속, A2 승인 전 flush, A3 명시적 전환, B1-B4 covered 경로 회귀시험."""

            def _make_claude_transcript(self, sid: str, count: int) -> Path:
                import json
                rows = []
                for n in range(1, count + 1):
                    rows += [
                        {"type": "user", "sessionId": sid, "uuid": f"{sid}-u-{n}", "isSidechain": False,
                         "message": {"role": "user", "content": f"step2a question {n}", "id": None, "stop_reason": None}},
                        {"type": "assistant", "sessionId": sid, "uuid": f"{sid}-a-{n}", "isSidechain": False,
                         "message": {"role": "assistant", "content": [{"type": "text", "text": f"step2a answer {n}"}],
                                     "id": f"{sid}-m-{n}", "stop_reason": "end_turn"}},
                    ]
                tp = Path(folder) / f"{sid}.jsonl"
                tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
                return tp

            def test_step2a_main_prose_delete_only_digest_structure_and_single_scan(self):
                import json
                from osk import (conversation_capture, conversation_cite, conversation_review,
                                 distillation_store as ds, graph, prose, provenance)
                rec = raw.append_rounds(VAULT, "repo/s2a-mp", "claude-s2a-mp" + "1" * 24,
                                        [("q1", "a1"), ("q2", "a2"), ("q3", "a3")])
                src_node = write.create_node(VAULT, "S2aMainSrc", "ms", "main source body",
                                             "fable-5", space="00_Scope/W1")
                # 1) main_prose 문단 결속 + 원장 출처 증명 (노드 끝 # 관측 없이도 _verify/structure 통과)
                target = write.create_node(
                    VAULT, "S2aMainTarget", "mt",
                    "첫 번째 주장 문단입니다.\n\n두 번째 주장 문단입니다.\n\n# 관측\n\n- 2026-11-09 · `초기 메모` — 초기 관측\n",
                    "fable-5", space="00_Scope/W1", edges={"derived-from": [src_node["id"]]})
                tp = VAULT.root / target["path"]
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                r1_ref = rec["round_refs"][0]
                r1_src = D._source(VAULT, r1_ref, graph.Index(VAULT))
                n_src = D._source(VAULT, src_node["id"], graph.Index(VAULT))
                srcs = [r1_src, n_src]
                key_mp = "s2a-main-prose-para"
                eid_mp = provenance.record_distilled(VAULT, key_mp, target["id"], srcs)
                receipt_mp = {
                    "version": 2, "key": key_mp, "sources": srcs,
                    "provenance_event_id": eid_mp,
                    "provenance_sources": provenance.canonical_sources(srcs),
                    "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                            "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                    "target": {
                        "name": "S2aMainTarget", "id": target["id"], "path": target["path"],
                        "hash": core.sha256_file(tp),
                        "paragraphs_scope": "main_prose",
                        "paragraphs": [core.sha256_bytes("두 번째 주장 문단입니다.".encode())],
                    },
                }
                self.assertEqual(D.verify_receipt(VAULT, receipt_mp)["status"], "complete")
                self.assertIsNone(D.structure(VAULT, receipt_mp))
                # # 관측을 편집하거나 통째로 삭제해도 main_prose 결속은 그대로 유지된다
                write.update_node(VAULT, target["id"],
                                  body="첫 번째 주장 문단입니다.\n\n두 번째 주장 문단입니다.",
                                  expect_hash=core.sha256_file(tp))
                self.assertEqual(D.verify_receipt(VAULT, receipt_mp)["status"], "complete")
                self.assertIsNone(D.structure(VAULT, receipt_mp))
                # 2) 삭제 전용 main_prose_hash 폴백: # 관측 편집은 통과, main_prose 변경은 실패
                del_key = "s2a-main-prose-delete-only"
                r2_src = D._source(VAULT, rec["round_refs"][1], graph.Index(VAULT))
                eid_del = provenance.record_distilled(VAULT, del_key, target["id"], [r2_src])
                del_receipt = {
                    "version": 2, "key": del_key, "sources": [r2_src],
                    "provenance_event_id": eid_del,
                    "provenance_sources": provenance.canonical_sources([r2_src]),
                    "hub": receipt_mp["hub"],
                    "target": {
                        "name": "S2aMainTarget", "id": target["id"], "path": target["path"],
                        "hash": core.sha256_file(tp),
                        "paragraphs_scope": "main_prose",
                        "main_prose_hash": prose.main_prose_digest(contract.parse(tp).body),
                    },
                }
                self.assertEqual(D.verify_receipt(VAULT, del_receipt)["status"], "complete")
                write.update_node(
                    VAULT, target["id"],
                    body="첫 번째 주장 문단입니다.\n\n두 번째 주장 문단입니다.\n\n# 관측\n\n- 2026-11-10 · `메모` — 새 관측\n",
                    expect_hash=core.sha256_file(tp))
                self.assertEqual(D.verify_receipt(VAULT, del_receipt)["status"], "complete")
                self.assertTrue(ds.target_matches_bytes(del_receipt["target"], tp, tp.read_bytes()))
                # 빈 paragraphs=[] 만 있고 main_prose_hash 없으면 무조건 거부
                empty_target = {**del_receipt["target"], "paragraphs": []}
                empty_target.pop("main_prose_hash")
                self.assertFalse(ds.target_matches_bytes(empty_target, tp, tp.read_bytes()))
                self.assertEqual(D.verify_receipt(VAULT, {**del_receipt, "target": empty_target})["status"], "pending")
                # main_prose 본문 변경 시 main_prose_hash 와 paragraphs 결속 모두 _verify 실패, 단 structure는 유지
                write.update_node(VAULT, target["id"],
                                  body="첫 번째 주장 문단입니다.\n\n수정된 두 번째 문단입니다.",
                                  expect_hash=core.sha256_file(tp))
                self.assertEqual(D.verify_receipt(VAULT, del_receipt)["status"], "pending")
                self.assertEqual(D.verify_receipt(VAULT, receipt_mp)["status"], "pending")
                self.assertIsNone(D.structure(VAULT, del_receipt))
                self.assertIsNone(D.structure(VAULT, receipt_mp))
                # 3) structure() 정밀 원장 매칭 + provenance_event_id 없는 위조 covered 영수증 거부
                r3_src = D._source(VAULT, rec["round_refs"][2], graph.Index(VAULT))
                self.assertIsNotNone(D.structure(VAULT, {**del_receipt, "sources": [r2_src, r3_src],
                                                         "provenance_sources": provenance.canonical_sources([r2_src, r3_src])}))
                self.assertIsNotNone(D.structure(VAULT, {**del_receipt, "kind": "covered"}))
                forged_cov = {
                    "key": "s2a-forged-no-eid", "kind": "covered", "sources": [r3_src],
                    "hub": receipt_mp["hub"],
                    "target": {"name": "S2aMainTarget", "id": target["id"], "path": target["path"],
                               "hash": core.sha256_file(tp), "covered_by": "첫 번째 주장 문단입니다."},
                }
                self.assertEqual(D.verify_receipt(VAULT, forged_cov)["status"], "pending")
                # 4) conversation_review._review_state_locked 원장 1회 스캔 확인 (영수증 3건)
                sid = "s2a-single-scan-conv"
                tp_tr = self._make_claude_transcript(sid, 3)
                st = conversation_capture.capture(VAULT, "claude", sid, str(tp_tr), "repo/s2a-scan")
                cited_refs = [
                    conversation_cite.cite(VAULT, f"claude/{sid}", turn=f"{sid}-u-{i + 1}",
                                           note=f"r{i}", space="00_Scope/W1")["round_ref"]
                    for i in range(3)
                ]
                node_s = write.create_node(
                    VAULT, "S2aScanTarget", "sc",
                    "스캔 검증을 위한 충분히 긴 본문 첫 문장입니다.\n\n두 번째 스캔 검증용 고유 문장입니다.\n\n세 번째 스캔 검증용 고유 문장입니다.",
                    "fable-5", space="00_Scope/W1")
                quotes = [
                    "스캔 검증을 위한 충분히 긴 본문 첫 문장입니다.",
                    "두 번째 스캔 검증용 고유 문장입니다.",
                    "세 번째 스캔 검증용 고유 문장입니다.",
                ]
                keys = []
                for i in range(3):
                    k = f"s2a-scan-cov-{i}"
                    res = D.record_covered(VAULT, {"key": k, "sources": [cited_refs[i]], "covered_by": quotes[i]},
                                           name=node_s["id"])
                    self.assertTrue(res["ok"], res)
                    keys.append({"key": k})
                conversation_review.acknowledge(VAULT, "claude", sid, st["through"], "preserved",
                                                "three covered receipts", keys)
                with mock.patch.object(provenance, "read_rows", wraps=provenance.read_rows) as spy:
                    rst = conversation_review.review_status(VAULT, "claude", sid, st["through"])
                    self.assertEqual(rst["status"], "complete")
                    self.assertNotIn("structure", rst)
                    self.assertEqual(spy.call_count, 1)

            def test_step2a_explicit_upgrade_legacy_paragraphs_and_carry_helpers(self):
                from osk import distillation_store as ds, node_moves, prose, provenance
                rec = raw.append_rounds(VAULT, "repo/s2a-upg", "claude-s2a-upg" + "2" * 24,
                                        [("q1", "a1"), ("q2", "a2")])
                coord1 = raw.coordinate(VAULT, rec["path"], 1)
                coord2 = raw.coordinate(VAULT, rec["path"], 2)
                # ready_main_prose 구형 저널 (pre-#491 모사: paragraphs_scope·provenance_event_id 제거)
                n_ready = D.create_node(
                    VAULT, {"key": "s2a-upg-ready", "sources": [rec["round_refs"][0]], "hub": "W1"},
                    title="S2aUpgReady", summary="ur",
                    body=f"핵심 주장 문단.\n\n# 관측\n\n- 2026-11-09 · `{coord1}` — obs1\n",
                    drafter="fable-5", space="00_Scope/W1")
                j_ready = ds.load(VAULT, "s2a-upg-ready")
                j_ready["target"].pop("paragraphs_scope", None)
                j_ready["target"]["paragraphs"] = sorted(
                    core.sha256_bytes(t.encode()) for t in prose.segment_texts(contract.parse(VAULT.root / n_ready["path"]).body))
                j_ready.pop("provenance_event_id", None)
                j_ready.pop("provenance_sources", None)
                ds.save(VAULT, j_ready)
                # ready_obs_only 구형 저널 (pre-#491 관측 줄만 추가된 update 모사)
                n_obs = write.create_node(VAULT, "S2aUpgObsOnly", "uo", "기존 본문만 있음.",
                                          "fable-5", space="00_Scope/W1")
                n_obs_p = VAULT.root / n_obs["path"]
                obs_only_tail = f"# 관측\n\n- 2026-11-09 · `{coord2}` — obs2\n"
                write.update_node(VAULT, n_obs["id"],
                                  body=f"기존 본문만 있음.\n\n{obs_only_tail}",
                                  expect_hash=core.sha256_file(n_obs_p))
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                ds.save(VAULT, {
                    "version": 2, "key": "s2a-upg-obs", "binding": "b-s2a-upg-obs",
                    "sources": [{"ref": rec["round_refs"][1], "path": rec["path"], "hash": "sha256:00"}],
                    "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                            "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                    "target": {"name": "S2aUpgObsOnly", "id": n_obs["id"], "path": n_obs["path"],
                               "hash": core.sha256_file(n_obs_p),
                               "paragraphs": sorted(core.sha256_bytes(t.encode()) for t in prose.segment_texts(obs_only_tail))},
                })
                j_obs_before = ds.load(VAULT, "s2a-upg-obs")
                # dry_run=True 는 어떤 저널도 변경하지 않는다
                dr = ds.upgrade_legacy_paragraphs(VAULT, dry_run=True)
                self.assertTrue(dr["dry_run"])
                self.assertEqual(dr["upgraded"], [])
                self.assertNotIn("paragraphs_scope", ds.load(VAULT, "s2a-upg-ready")["target"])
                # dry_run=False 는 ready_main_prose 만 전환하고 ready_obs_only 는 보존한다
                applied = ds.upgrade_legacy_paragraphs(VAULT, dry_run=False)
                self.assertFalse(applied["dry_run"])
                self.assertIn("s2a-upg-ready", applied["upgraded"])
                self.assertNotIn("s2a-upg-obs", applied["upgraded"])
                j_after = ds.load(VAULT, "s2a-upg-ready")
                self.assertEqual(j_after["target"]["paragraphs_scope"], "main_prose")
                self.assertEqual(j_after["target"]["paragraphs"], [core.sha256_bytes("핵심 주장 문단.".encode())])
                self.assertEqual(ds.load(VAULT, "s2a-upg-obs"), j_obs_before)
                # 업그레이드된 구형 영수증(provenance_event_id 없음)은 마크다운 출처 인용 검사를 여전히 강제한다
                self.assertIsNone(D.structure(VAULT, j_after))
                n_ready_p = VAULT.root / n_ready["path"]
                write.update_node(VAULT, n_ready["id"], body="핵심 주장 문단.",
                                  expect_hash=core.sha256_file(n_ready_p))
                self.assertEqual(D.structure(VAULT, j_after), "target no longer cites its source")
                # carry_date_fix 는 main_prose paragraphs/main_prose_hash 를 건드리지 않는다
                linked_peer = write.create_node(VAULT, "S2aLinkPeerOld", "lp", "peer",
                                                "fable-5", space="00_Scope/W1")
                n_carry = write.create_node(
                    VAULT, "S2aCarryMain", "cm",
                    f"참조 문단 [[S2aLinkPeerOld]].\n\n# 관측\n\n- 2026-11-01 · `{coord1}` — old date\n",
                    "fable-5", space="00_Scope/W1")
                cp = VAULT.root / n_carry["path"]
                old_h = core.sha256_file(cp)
                k_para, k_hash = "s2a-carry-mp-para", "s2a-carry-mp-hash"
                for k, tgt_extra in (
                    (k_para, {"paragraphs_scope": "main_prose",
                              "paragraphs": [core.sha256_bytes("참조 문단 [[S2aLinkPeerOld]].".encode())]}),
                    (k_hash, {"paragraphs_scope": "main_prose",
                              "main_prose_hash": prose.main_prose_digest(contract.parse(cp).body)}),
                ):
                    ds.save(VAULT, {
                        "version": 2, "key": k, "binding": "b-" + k,
                        "sources": [{"ref": rec["round_refs"][0], "path": rec["path"], "hash": "sha256:00"}],
                        "hub": {"name": "W1", "id": "h", "path": "00_Scope/W1/W1.md", "hash": "sha256:00"},
                        "target": {"name": "S2aCarryMain", "id": n_carry["id"], "path": n_carry["path"],
                                   "hash": old_h, **tgt_extra},
                    })
                ds.carry_date_fix(
                    VAULT, n_carry["id"], old_h, "sha256:newdate",
                    [(f"- 2026-11-01 · `{coord1}` — old date",
                      f"- 2026-11-09 · `{coord1}` — old date")])
                self.assertEqual(ds.load(VAULT, k_para)["target"]["paragraphs"],
                                 [core.sha256_bytes("참조 문단 [[S2aLinkPeerOld]].".encode())])
                self.assertEqual(ds.load(VAULT, k_hash)["target"]["main_prose_hash"],
                                 prose.main_prose_digest(contract.parse(cp).body))
                # 실제 노드 개명(carry_rename)은 현행 main_prose_hash만 승계하고, 이미 무효화된(stale) 해시는 부활시키지 않는다
                k_stale = "s2a-carry-mp-stale-hash"
                ds.save(VAULT, {
                    "version": 2, "key": k_stale, "binding": "b-" + k_stale,
                    "sources": [{"ref": rec["round_refs"][0], "path": rec["path"], "hash": "sha256:00"}],
                    "hub": {"name": "W1", "id": "h", "path": "00_Scope/W1/W1.md", "hash": "sha256:00"},
                    "target": {"name": "S2aCarryMain", "id": n_carry["id"], "path": n_carry["path"],
                               "hash": old_h, "paragraphs_scope": "main_prose",
                               "main_prose_hash": "sha256:stale_diverged_hash"},
                })
                j_ph = ds.load(VAULT, k_para)
                j_ph["target"]["hash"] = old_h
                ds.save(VAULT, j_ph)
                j_hh = ds.load(VAULT, k_hash)
                j_hh["target"]["hash"] = old_h
                ds.save(VAULT, j_hh)
                node_moves.rename_node(VAULT, linked_peer["id"], "S2aLinkPeerNew")
                self.assertTrue(ds.target_matches_disk(VAULT, ds.load(VAULT, k_para)["target"]))
                self.assertTrue(ds.target_matches_disk(VAULT, ds.load(VAULT, k_hash)["target"]))
                self.assertEqual(ds.load(VAULT, k_stale)["target"]["main_prose_hash"], "sha256:stale_diverged_hash")
                self.assertFalse(ds.target_matches_disk(VAULT, ds.load(VAULT, k_stale)["target"]))

            def test_step2a_pre_approve_flush_fail_closed_cross_device_and_revoked_resume(self):
                from osk import (approval_acts, approvals, distillation_store as ds,
                                 graph, prose, provenance, region_tree)
                rec = raw.append_rounds(VAULT, "repo/s2a-a2", "claude-s2a-a2" + "3" * 24,
                                        [("q1", "a1"), ("q2", "a2")])
                unrel = write.create_node(VAULT, "S2aA2Unrel", "u", "unrelated", "fable-5", space="00_Scope/W1")
                approval_acts.protect(VAULT, "00_Scope/W1", "step2a a2 protect")
                try:
                    # 1) main_prose 전용 미완료 증류(# 관측 없음) + approve 시 flush 실패 → fail-closed 중단
                    t1 = write.create_node(VAULT, "S2aA2Main1", "m1", "관측 없는 본문 주장 1.",
                                           "fable-5", space="00_Scope/W1")
                    t1p = VAULT.root / t1["path"]
                    hub_p = VAULT.root / "00_Scope/W1/W1.md"
                    s1 = D._source(VAULT, rec["round_refs"][0], graph.Index(VAULT))
                    k1 = "s2a-a2-local-flush"
                    eid1 = provenance.event_id_for("distilled", k1, t1["id"])
                    j1 = {
                        "version": 2, "key": k1, "binding": "b-" + k1, "sources": [s1],
                        "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                                "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                        "target": {"name": "S2aA2Main1", "id": t1["id"], "path": t1["path"],
                                   "before_hash": None, "hash": core.sha256_file(t1p),
                                   "paragraphs_scope": "main_prose",
                                   "paragraphs": [core.sha256_bytes("관측 없는 본문 주장 1.".encode())]},
                        "provenance_event_id": eid1,
                        "provenance_sources": provenance.canonical_sources([s1]),
                        "provenance_region_heads": approvals.binding_region_heads(VAULT, t1["path"], t1["id"]),
                    }
                    ds.save(VAULT, j1)
                    recs_before = len(approvals.records(VAULT))
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("ledger write failed")):
                        with self.assertRaises(OSError):
                            approval_acts.approve(
                                VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "must fail closed")
                    # fail-closed 확인: approvals.jsonl 에 어떤 행도 추가되지 않았다
                    self.assertEqual(len(approvals.records(VAULT)), recs_before)
                    # 디스크 복구 후 승인 재시도: flush + provenance_seen 포함 성공
                    q1 = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "flush succeeds")
                    self.assertIn(eid1, provenance.accepted_event_ids(
                        provenance.read_rows(VAULT), set(q1.get("provenance_seen") or ())))
                    self.assertEqual(D.resume(VAULT, k1)["distillation"]["status"], "complete")
                    # 무관한 편집 반려 + 자기 편집 반려 모두 보존
                    write.update_node(VAULT, unrel["id"], body="unrel dirty",
                                      expect_hash=core.sha256_file(VAULT.root / unrel["path"]))
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert unrel")
                    self.assertEqual(
                        {e["event_id"]: e["status"] for e in provenance.index_events(provenance.read_rows(VAULT))[t1["id"]]}[eid1],
                        "active")
                    write.update_node(VAULT, t1["id"], body="self overwrite",
                                      expect_hash=core.sha256_file(t1p))
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert self")
                    self.assertEqual(
                        {e["event_id"]: e["status"] for e in provenance.index_events(provenance.read_rows(VAULT))[t1["id"]]}[eid1],
                        "active")
                    # 2) 다기기 폴백: 다른 기기에서 로컬 저널 없이 approve 후 이 기기에서 resume해도 보존된다
                    t2 = write.create_node(VAULT, "S2aA2Main2", "m2", "다기기 폴백 본문 주장 2.",
                                           "fable-5", space="00_Scope/W1")
                    t2p = VAULT.root / t2["path"]
                    s2 = D._source(VAULT, rec["round_refs"][1], graph.Index(VAULT))
                    k2 = "s2a-a2-cross-device-fallback"
                    eid2 = provenance.event_id_for("distilled", k2, t2["id"])
                    j2 = {
                        "version": 2, "key": k2, "binding": "b-" + k2, "sources": [s2],
                        "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                                "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                        "target": {"name": "S2aA2Main2", "id": t2["id"], "path": t2["path"],
                                   "before_hash": None, "hash": core.sha256_file(t2p),
                                   "paragraphs_scope": "main_prose",
                                   "paragraphs": [core.sha256_bytes("다기기 폴백 본문 주장 2.".encode())]},
                        "provenance_event_id": eid2,
                        "provenance_sources": provenance.canonical_sources([s2]),
                        "provenance_region_heads": approvals.binding_region_heads(VAULT, t2["path"], t2["id"]),
                    }
                    # 다른 기기 승인 모사: 로컬 저널이 없는 상태에서 approve 수행 후 저널 복원 → resume
                    q2 = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "remote device approve")
                    ds.save(VAULT, j2)
                    res2 = D.resume(VAULT, k2)
                    self.assertEqual(res2["distillation"]["status"], "complete")
                    self.assertEqual((D.status(VAULT, k2).get("provenance_accepted_regions") or {}).get("00_Scope/W1"),
                                     q2["rid"])
                    write.update_node(VAULT, unrel["id"], body="unrel dirty 2",
                                      expect_hash=core.sha256_file(VAULT.root / unrel["path"]))
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert after fallback")
                    self.assertEqual(
                        {e["event_id"]: e["status"] for e in provenance.index_events(provenance.read_rows(VAULT))[t2["id"]]}[eid2],
                        "active")
                    # 3) 이미 revoked 된 event_id 의 resume 은 허브를 수리(변이)하지 않고 거부해야 한다
                    t3 = write.create_node(VAULT, "S2aRevNoHub", "rnh", "취소 후 허브 미변이 검증 본문.",
                                           "fable-5", space="00_Scope/W1")
                    t3p = VAULT.root / t3["path"]
                    k3 = "s2a-revoked-no-hub-repair"
                    eid3 = provenance.record_distilled(VAULT, k3, t3["id"], [s1])
                    provenance.record_revoked(VAULT, eid3, t3["id"], reason="revert")
                    # 허브에서 S2aRevNoHub 링크 제거
                    hub_txt = contract.parse(hub_p).body
                    cleaned_hub = "\n".join(ln for ln in hub_txt.splitlines() if "[[S2aRevNoHub]]" not in ln)
                    write.update_node(VAULT, hub_p.stem, body=cleaned_hub, expect_hash=core.sha256_file(hub_p))
                    hub_bytes_before = hub_p.read_bytes()
                    ds.save(VAULT, {
                        "version": 2, "key": k3, "binding": "b-" + k3, "sources": [s1],
                        "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                                "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                        "target": {"name": "S2aRevNoHub", "id": t3["id"], "path": t3["path"],
                                   "before_hash": None, "hash": core.sha256_file(t3p),
                                   "paragraphs_scope": "main_prose",
                                   "paragraphs": [core.sha256_bytes("취소 후 허브 미변이 검증 본문.".encode())]},
                        "provenance_event_id": eid3,
                        "provenance_sources": provenance.canonical_sources([s1]),
                    })
                    res3 = D.resume(VAULT, k3)
                    self.assertEqual(res3["distillation"]["status"], "pending")
                    self.assertEqual(hub_p.read_bytes(), hub_bytes_before)
                    # 정리용 반려
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "cleanup a2")
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")


            def test_step2a_pre_approve_flush_enforces_legacy_raw_citation_and_accepted_regions(self):
                """PR #516 R1 회귀시험: (1) Step 1·구형 저널은 관측 인용이 삭제되면 flush 금지,
                (2) 저널에 확정된 provenance_accepted_regions는 승인 전 flush에도 그대로 전달해 conflict를 막는다."""
                from osk import (approval_acts, approvals, distillation_store as ds,
                                 graph, provenance, region_tree)
                rec = raw.append_rounds(VAULT, "repo/s2a-r1", "claude-s2a-r1" + "6" * 24,
                                        [("q1", "a1"), ("q2", "a2")])
                coord1 = raw.coordinate(VAULT, rec["path"], 1)
                obs1 = f"- 2026-11-10 · `{coord1}` — existing obs"
                # 1) 기존 관측 줄이 이미 있는 노드에서 주장 문단만 추가하는 Step 1 증류 → 원장 실패 →
                #    관측 줄만 삭제한 상태로 approve 시, 문단 결속은 통과해도 원료 라운드 인용이 없으므로 flush 금지!
                n1 = write.create_node(
                    VAULT, "S2aR1LegacyCite", "lc",
                    f"기존 문단.\n\n# 관측\n\n{obs1}\n",
                    "fable-5", space="00_Scope/W1")
                n1p = VAULT.root / n1["path"]
                approval_acts.protect(VAULT, "00_Scope/W1", "r1 flush checks")
                try:
                    k_leg = "s2a-r1-legacy-obs-removed"
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        fail_leg = D.update_node(
                            VAULT, {"key": k_leg, "sources": [rec["round_refs"][0]], "hub": "W1"},
                            name=n1["id"],
                            body=f"기존 문단.\n\n새 주장 문단.\n\n# 관측\n\n{obs1}\n",
                            expect_hash=core.sha256_file(n1p))
                    self.assertEqual(fail_leg["distillation"]["status"], "pending")
                    j_leg = ds.load(VAULT, k_leg)
                    # Step 1·구형 저널(paragraphs_scope 없음) 모사
                    j_leg["target"].pop("paragraphs_scope", None)
                    ds.save(VAULT, j_leg)
                    eid_leg = j_leg["provenance_event_id"]
                    # 새 주장 문단만 남기고 관측 줄을 삭제한 채 승인
                    write.update_node(VAULT, n1["id"], body="기존 문단.\n\n새 주장 문단.",
                                      expect_hash=core.sha256_file(n1p))
                    self.assertTrue(ds.target_matches_bytes(j_leg["target"], n1p, n1p.read_bytes()))
                    q_leg = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve without obs cite")
                    rows_after_leg = provenance.read_rows(VAULT)
                    self.assertEqual(provenance.event_state_for_id(rows_after_leg, eid_leg), "absent")
                    self.assertNotIn(eid_leg, provenance.accepted_event_ids(
                        rows_after_leg, set(q_leg.get("provenance_seen") or ())))

                    # 2) 저널에 provenance_accepted_regions가 저장된 직후 원장 append 실패 →
                    #    같은 영역의 후속 승인(Q2)에서 flush가 accepted_regions를 보존해 conflict 없이 복구된다
                    t2 = write.create_node(VAULT, "S2aR1AccReg", "ar", "accepted_regions 보존 검증 본문.",
                                           "fable-5", space="00_Scope/W1")
                    t2p = VAULT.root / t2["path"]
                    hub_p = VAULT.root / "00_Scope/W1/W1.md"
                    s2 = D._source(VAULT, rec["round_refs"][1], graph.Index(VAULT))
                    k_acc = "s2a-r1-accepted-regions-flush"
                    eid_acc = provenance.event_id_for("distilled", k_acc, t2["id"])
                    j_acc = {
                        "version": 2, "key": k_acc, "binding": "b-" + k_acc, "sources": [s2],
                        "hub": {"name": "W1", "id": contract.parse(hub_p).id,
                                "path": "00_Scope/W1/W1.md", "hash": core.sha256_file(hub_p)},
                        "target": {"name": "S2aR1AccReg", "id": t2["id"], "path": t2["path"],
                                   "before_hash": None, "hash": core.sha256_file(t2p),
                                   "paragraphs_scope": "main_prose",
                                   "paragraphs": [core.sha256_bytes("accepted_regions 보존 검증 본문.".encode())]},
                        "provenance_event_id": eid_acc,
                        "provenance_sources": provenance.canonical_sources([s2]),
                        "provenance_region_heads": approvals.binding_region_heads(VAULT, t2["path"], t2["id"]),
                    }
                    # 다른 기기 승인 Q1 (로컬 저널 부재)
                    q1 = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "remote Q1")
                    ds.save(VAULT, j_acc)
                    # resume 중 _ensure_provenance가 accepted_regions를 저널에 저장한 직후 record_distilled가 실패
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        res_fail = D.resume(VAULT, k_acc)
                    self.assertEqual(res_fail["distillation"]["status"], "pending")
                    j_saved = ds.load(VAULT, k_acc)
                    self.assertEqual((j_saved.get("provenance_accepted_regions") or {}).get("00_Scope/W1"), q1["rid"])
                    # 복구 후 같은 영역에 다른 변경을 승인(Q2) → flush가 accepted_regions 포함 페이로드로 기록
                    write.create_node(VAULT, "S2aR1Other", "or1", "other edit",
                                      "fable-5", space="00_Scope/W1")
                    q2 = approval_acts.approve(
                        VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                        region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "local Q2 flush")
                    rows_q2 = provenance.read_rows(VAULT)
                    self.assertIn(eid_acc, provenance.accepted_event_ids(rows_q2, set(q2.get("provenance_seen") or ())))
                    # 후속 resume/status가 conflict 없이 complete로 수렴
                    res_ok = D.resume(VAULT, k_acc)
                    self.assertEqual(res_ok["distillation"]["status"], "complete")
                    self.assertEqual(D.status(VAULT, k_acc)["status"], "complete")
                    self.assertEqual(provenance.schema_errors(provenance.read_rows(VAULT)), [])

                    # 3) 증류 쓰기(원장 실패) 이후 다기기 동기화로 무관한 기존 derived-from 대상이
                    #    동명 중복(live_locate WriteError)이 돼도 필수 출처가 유효하면 승인 전 flush가 정상 통과한다 (PR #516 R2 회귀)
                    src_ok = write.create_node(VAULT, "S2aR2SrcOk", "ok", "valid src body",
                                               "fable-5", space="00_Scope/W1")
                    dup_a = write.create_node(VAULT, "S2aR2DupRef", "da", "dup a",
                                              "fable-5", space="00_Scope/W1")
                    t_dup = write.create_node(
                        VAULT, "S2aR2TargetWithDup", "td", "base with unrelated derived-from",
                        "fable-5", space="00_Scope/W1", edges={"derived-from": ["[[S2aR2DupRef]]"]})
                    t_dupp = VAULT.root / t_dup["path"]
                    k_dup = "s2a-r2-unrelated-dup-derived"
                    with mock.patch.object(provenance, "record_distilled", side_effect=OSError("disk full")):
                        f_dup = D.update_node(
                            VAULT, {"key": k_dup, "sources": [src_ok["id"]], "hub": "W1"},
                            name=t_dup["id"],
                            body="base with unrelated derived-from\n\nadded valid claim",
                            expect_hash=core.sha256_file(t_dupp))
                    self.assertEqual(f_dup["distillation"]["status"], "pending")
                    eid_dup = ds.load(VAULT, k_dup)["provenance_event_id"]
                    # 다기기 동기화로 다른 폴더에 동명 노드 유입 모사 (live_locate가 WriteError를 던지는 상태)
                    dup_b_path = VAULT.root / "00_Scope/W2/S2aR2DupRef.md"
                    dup_b_path.parent.mkdir(parents=True, exist_ok=True)
                    dup_b_path.write_text(
                        (VAULT.root / dup_a["path"]).read_text(encoding="utf-8").replace(
                            dup_a["id"], "261212-9999-dupclone"),
                        encoding="utf-8")
                    try:
                        q_dup = approval_acts.approve(
                            VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                            region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve with unrelated dup")
                        self.assertIn(eid_dup, provenance.accepted_event_ids(
                            provenance.read_rows(VAULT), set(q_dup.get("provenance_seen") or ())))
                    finally:
                        dup_b_path.unlink(missing_ok=True)
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        b_clean = approvals.approved_hash(VAULT, "00_Scope/W1")
                        w_clean = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
                        if b_clean and w_clean and b_clean != w_clean:
                            approval_acts.revert(VAULT, "00_Scope/W1", b_clean, w_clean, "cleanup revert")
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")

            def test_step2a_record_covered_validation_idempotency_and_37_rounds_zero_bloat(self):
                import mcp_server as m
                from osk import distillation_store as ds, provenance
                pairs = [(f"재확인 질문 {i}", f"재확인 답변 {i}") for i in range(1, 38)]
                rec = raw.append_rounds(VAULT, "repo/s2a-cov", "claude-s2a-cov" + "4" * 24, pairs)
                r1 = rec["round_refs"][0]
                src_node = write.create_node(VAULT, "S2aCovNodeSrc", "cns", "node source", "fable-5", space="00_Scope/W1")
                body = (
                    "## 고유한 제목 전용 문구입니다\n\n"
                    "이 결정은 보호영역 승인 시\n출처 원장을 먼저 기록한다.\n\n"
                    "승인 직전 미완료 출처는 `_ledger/provenance.jsonl`에 먼저 기록한다.\n\n"
                    "> 인용 블록 안의 고유한 정책 문장입니다.\n\n"
                    "이슈 #491은 2칸 관측 문법으로 전환한다.\n\n"
                    "중복 문장이 두 번 이상 등장합니다.\n\n"
                    "중복  문장이 두 번 이상 등장합니다.\n\n"
                    "```python\n"
                    "code_only_sentence = '코드 블록 전용 고유 문장입니다'\n"
                    "```\n\n"
                    "# 관측\n\n"
                    "- 2026-11-09 · `외부` — 관측 절에만 존재하는 고유 문구입니다\n"
                )
                target = write.create_node(VAULT, "S2aCovTarget", "ct", body, "fable-5", space="00_Scope/W1")
                tp = VAULT.root / target["path"]
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                before_target = tp.read_bytes()
                before_hub = hub_p.read_bytes()
                before_rows = len(provenance.read_rows(VAULT))

                # 1) 모든 거부 규칙 검증 (실패 시 저널·원장·파일 0바이트 변경)
                bad_calls = [
                    ({"key": "bad-mut", "sources": [r1], "covered_by": "인용 블록 안의 고유한 정책 문장입니다."},
                     {"body": "mutate"}),
                    ({"key": "bad-mut2", "sources": [r1], "covered_by": "인용 블록 안의 고유한 정책 문장입니다."},
                     {"add_edges": {"derived-from": [src_node["id"]]}}),
                    ({"key": "bad-hubk", "sources": [r1], "covered_by": "인용 블록 안의 고유한 정책 문장입니다.", "hub": "W1"},
                     {}),
                    ({"key": "bad-nodesrc", "sources": [src_node["id"]], "covered_by": "인용 블록 안의 고유한 정책 문장입니다."},
                     {}),
                    ({"key": "bad-short", "sources": [r1], "covered_by": "짧은문구"}, {}),
                    ({"key": "bad-decor", "sources": [r1], "covered_by": "** ---   abc   --- **"}, {}),
                    ({"key": "bad-zw", "sources": [r1], "covered_by": "abc" + "\u200b" * 15}, {}),
                    ({"key": "bad-long", "sources": [r1], "covered_by": "가" * 201}, {}),
                    ({"key": "bad-nul", "sources": [r1], "covered_by": "충분히 긴 문구입니다\x00끝"}, {}),
                    ({"key": "bad-obs", "sources": [r1], "covered_by": "관측 절에만 존재하는 고유 문구입니다"}, {}),
                    ({"key": "bad-head", "sources": [r1], "covered_by": "고유한 제목 전용 문구입니다"}, {}),
                    ({"key": "bad-code", "sources": [r1], "covered_by": "코드 블록 전용 고유 문장입니다"}, {}),
                    ({"key": "bad-dup", "sources": [r1], "covered_by": "중복 문장이 두 번 이상 등장합니다."}, {}),
                ]
                for dist_arg, extra_kw in bad_calls:
                    with self.assertRaises(write.WriteError, msg=dist_arg["key"]):
                        D.record_covered(VAULT, dist_arg, name=target["id"], **extra_kw)
                    self.assertIsNone(ds.load(VAULT, dist_arg["key"]))
                # 허브 대상 거부
                with self.assertRaises(write.WriteError):
                    D.record_covered(VAULT, {"key": "bad-hub-target", "sources": [r1],
                                             "covered_by": "충분히 긴 허브 문장입니다"}, name="W1")
                self.assertEqual(tp.read_bytes(), before_target)
                self.assertEqual(hub_p.read_bytes(), before_hub)
                self.assertEqual(len(provenance.read_rows(VAULT)), before_rows)

                # 2) 정상 통과: 줄바꿈 공백 관용, 인용 블록, 숫자 태그 정규화
                ok1 = D.record_covered(
                    VAULT, {"key": "s2a-cov-ok1", "sources": [r1],
                            "covered_by": "이 결정은 보호영역 승인 시 출처 원장을 먼저 기록한다."},
                    name=target["id"])
                self.assertTrue(ok1["ok"] and ok1["covered"], ok1)
                self.assertEqual(ok1["distillation"]["kind"], "covered")
                self.assertEqual(ok1["distillation"]["status"], "complete")
                ok2 = D.record_covered(
                    VAULT, {"key": "s2a-cov-ok2", "sources": [rec["round_refs"][1]],
                            "covered_by": "인용 블록 안의 고유한 정책 문장입니다."},
                    name=target["id"])
                self.assertTrue(ok2["ok"] and ok2["covered"], ok2)
                ok3 = D.record_covered(
                    VAULT, {"key": "s2a-cov-ok3", "sources": [rec["round_refs"][2]],
                            "covered_by": "이슈 #491은 2칸 관측 문법으로 전환한다."},
                    name=target["id"])
                self.assertTrue(ok3["ok"] and ok3["covered"], ok3)
                ok4 = D.record_covered(
                    VAULT, {"key": "s2a-cov-ok4", "sources": [rec["round_refs"][4]],
                            "covered_by": "승인 직전 미완료 출처는 `_ledger/provenance.jsonl`에 먼저 기록한다."},
                    name=target["id"])
                self.assertTrue(ok4["ok"] and ok4["covered"], ok4)
                # 0바이트 수정 보증
                self.assertEqual(tp.read_bytes(), before_target)
                self.assertEqual(hub_p.read_bytes(), before_hub)

                # 3) 멱등 재시도 (중복 행 0) + 다른 요청 키 재사용 거부
                rows_after_ok = len(provenance.read_rows(VAULT))
                retry = D.record_covered(
                    VAULT, {"key": "s2a-cov-ok1", "sources": [r1],
                            "covered_by": "이 결정은 보호영역 승인 시 출처 원장을 먼저 기록한다."},
                    name=target["id"])
                self.assertTrue(retry["ok"] and retry.get("resumed"))
                self.assertEqual(len(provenance.read_rows(VAULT)), rows_after_ok)
                with self.assertRaises(write.WriteError):
                    D.record_covered(
                        VAULT, {"key": "s2a-cov-ok1", "sources": [rec["round_refs"][3]],
                                "covered_by": "이 결정은 보호영역 승인 시 출처 원장을 먼저 기록한다."},
                        name=target["id"])
                with self.assertRaises(write.WriteError):
                    D.update_node(VAULT, {"key": "s2a-cov-ok1", "sources": [r1], "hub": "W1"},
                                  name=target["id"], body="try reuse covered key as distilled",
                                  expect_hash=core.sha256_file(tp))

                # 4) 저널 저장 직후 원장 append 장애 → pending → 재시도/resume으로 0바이트 복구
                with mock.patch.object(provenance, "record_covered", side_effect=OSError("disk full")):
                    crashed = D.record_covered(
                        VAULT, {"key": "s2a-cov-crash", "sources": [rec["round_refs"][3]],
                                "covered_by": "인용 블록 안의 고유한 정책 문장입니다."},
                        name=target["id"])
                self.assertFalse(crashed["ok"])
                self.assertEqual(crashed["distillation"]["status"], "pending")
                resumed = D.resume(VAULT, "s2a-cov-crash", name=target["id"])
                self.assertTrue(resumed["ok"])
                self.assertEqual(resumed["distillation"]["status"], "complete")
                self.assertEqual(tp.read_bytes(), before_target)
                self.assertEqual(hub_p.read_bytes(), before_hub)

                # 5) 37라운드 연속 재확인(covered) 0바이트 비대화 수용 시험
                bloat_node = write.create_node(
                    VAULT, "S2aZeroBloat37", "zb",
                    "장기 세션에서 서른일곱 번 재확인되는 핵심 아키텍처 기준입니다.",
                    "fable-5", space="00_Scope/W1")
                bp = VAULT.root / bloat_node["path"]
                bp_before = bp.read_bytes()
                hub_before_37 = hub_p.read_bytes()
                for i, rref in enumerate(rec["round_refs"], 1):
                    out = D.record_covered(
                        VAULT, {"key": f"s2a-37-{i}", "sources": [rref],
                                "covered_by": "장기 세션에서 서른일곱 번 재확인되는 핵심 아키텍처 기준입니다."},
                        name=bloat_node["id"])
                    self.assertTrue(out["ok"], out)
                self.assertEqual(bp.read_bytes(), bp_before)
                self.assertEqual(hub_p.read_bytes(), hub_before_37)
                # 페이지네이션으로 37건 전부 복구 검증
                got, cur = [], None
                while True:
                    page = m.read_cited(node=bloat_node["id"], max_chars=2500, cursor=cur)
                    self.assertTrue(page["ok"], page)
                    got.extend(page["sources"])
                    if not page["truncated"]:
                        break
                    cur = page["next_cursor"]
                self.assertEqual(len(got), 37)
                self.assertEqual({s["ref"] for s in got if s["status"] == "active"}, set(rec["round_refs"]))
                self.assertTrue(all(s.get("covered_by") for s in got))

            def test_step2a_covered_protected_region_revert_matrix(self):
                from osk import approval_acts, approvals, distillation_store as ds, provenance, region_tree
                rec = raw.append_rounds(VAULT, "repo/s2a-b3", "claude-s2a-b3" + "5" * 24,
                                        [(f"q{i}", f"a{i}") for i in range(1, 8)])
                s_app = "승인본에 이미 확정된 영구 핵심 결정 문장입니다."
                s_dup = "반려 복원 시 두 번 등장하게 되는 모호 문장입니다."
                s_unapp = "미승인 편집으로 임시 추가된 작업 문장입니다."
                s_hist = "승인 후 후속 개정으로 삭제될 과거 역사 문장입니다."
                target = write.create_node(
                    VAULT, "S2aB3Target", "b3",
                    f"{s_app}\n\n{s_dup}\n\n{s_dup}",
                    "fable-5", space="00_Scope/W1")
                other = write.create_node(VAULT, "S2aB3Other", "o", "other node", "fable-5", space="00_Scope/W1")
                tp = VAULT.root / target["path"]
                op = VAULT.root / other["path"]
                approval_acts.protect(VAULT, "00_Scope/W1", "b3 protect")
                try:
                    def ev_status(eid: str) -> str:
                        evs = {e["event_id"]: e["status"]
                               for e in provenance.index_events(provenance.read_rows(VAULT)).get(target["id"], ())}
                        return evs[eid]

                    # Case 1: clean 영역 승인 문장 covered + 무관한 revert → 보존(active)
                    c1 = D.record_covered(VAULT, {"key": "b3-clean-app", "sources": [rec["round_refs"][0]],
                                                  "covered_by": s_app}, name=target["id"])
                    self.assertTrue(c1["ok"])
                    eid1 = ds.load(VAULT, "b3-clean-app")["provenance_event_id"]
                    write.update_node(VAULT, other["id"], body="other dirty", expect_hash=core.sha256_file(op))
                    # 다기기 모사: 로컬 저널 삭제 후 revert
                    for jp, _j in list(ds.iter_jobs(VAULT)):
                        jp.unlink(missing_ok=True)
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "case 1 revert")
                    self.assertEqual(ev_status(eid1), "active")

                    # Case 2+3+4 (dirty 영역 동시 검증 + 다기기 로컬 저널 부재):
                    #   - 승인 문장 s_app covered → 보존(active)
                    #   - 미승인 문장 s_unapp covered → 소멸하므로 revoked
                    #   - 임시 유일화된 s_dup covered → revert 복원 후 hits==2(중복)이므로 revoked!
                    write.update_node(VAULT, target["id"], body=f"{s_app}\n\n{s_dup}\n\n{s_unapp}",
                                      expect_hash=core.sha256_file(tp))
                    self.assertTrue(D.record_covered(
                        VAULT, {"key": "b3-dirty-app", "sources": [rec["round_refs"][1]], "covered_by": s_app},
                        name=target["id"])["ok"])
                    self.assertTrue(D.record_covered(
                        VAULT, {"key": "b3-unapp", "sources": [rec["round_refs"][2]], "covered_by": s_unapp},
                        name=target["id"])["ok"])
                    self.assertTrue(D.record_covered(
                        VAULT, {"key": "b3-dup-restore", "sources": [rec["round_refs"][3]], "covered_by": s_dup},
                        name=target["id"])["ok"])
                    eid2 = ds.load(VAULT, "b3-dirty-app")["provenance_event_id"]
                    eid3 = ds.load(VAULT, "b3-unapp")["provenance_event_id"]
                    eid4 = ds.load(VAULT, "b3-dup-restore")["provenance_event_id"]
                    for jp, _j in list(ds.iter_jobs(VAULT)):
                        jp.unlink(missing_ok=True)
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "case 2-4 revert")
                    self.assertEqual(ev_status(eid2), "active")
                    self.assertEqual(ev_status(eid3), "revoked")
                    self.assertEqual(ev_status(eid4), "revoked")

                    # Case 5: 승인된 covered 이력(provenance_seen 포함)은 이후 정상 편집으로 문장이 사라져도
                    # 무관한 revert에서 과거 원장 이력은 active로 보존되고, 현재 재사용(status/structure)은 거부된다
                    write.update_node(VAULT, target["id"], body=f"{s_app}\n\n{s_hist}",
                                      expect_hash=core.sha256_file(tp))
                    self.assertTrue(D.record_covered(
                        VAULT, {"key": "b3-hist-app", "sources": [rec["round_refs"][4]], "covered_by": s_hist},
                        name=target["id"])["ok"])
                    hist_receipt = D.status(VAULT, "b3-hist-app")
                    eid5 = hist_receipt["provenance_event_id"]
                    approval_acts.approve(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                          region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve s_hist")
                    write.update_node(VAULT, target["id"], body=f"{s_app}", expect_hash=core.sha256_file(tp))
                    approval_acts.approve(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                          region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "approve delete s_hist")
                    write.update_node(VAULT, other["id"], body="other dirty 5", expect_hash=core.sha256_file(op))
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "case 5 revert")
                    self.assertEqual(ev_status(eid5), "active")
                    self.assertEqual(D.status(VAULT, "b3-hist-app")["status"], "pending")
                    self.assertIsNotNone(D.structure(VAULT, hist_receipt))
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")


            def test_revert_interruption_does_not_reapprove_rejected_provenance(self):
                from osk import (approval_acts as acts, approvals, conversation_capture, conversation_cite,
                                 conversation_review, provenance, provenance_query, region_tree)
                reg = "00_Scope/W1"

                def work():
                    return region_tree.working_tree_hash(VAULT, reg)

                for phase in ("before_record", "before_marker", "before_cancel", "partial", "after_record"):
                    sid = "revert-" + phase
                    transcript = self._make_claude_transcript(sid, 1)
                    st = conversation_capture.capture(VAULT, "claude", sid, str(transcript), "test/revert")
                    src = conversation_cite.cite(VAULT, "claude/" + sid, turn=sid + "-u-1",
                                                 note="one", space=reg)["round_ref"]
                    target = write.create_node(VAULT, sid, "test", "Approved text.", "fable-5", space=reg)
                    nid, path = target["id"], VAULT.root / target["path"]
                    base = acts.protect(VAULT, reg)["accepted"]
                    D.update_node(VAULT, {"key": sid, "sources": [src], "hub": "W1"}, name=nid,
                                  body="This unapproved decision will be rejected.", expect_hash=core.sha256_file(path))
                    receipt = D.status(VAULT, sid)
                    eid = receipt["provenance_event_id"]
                    ack = conversation_review.acknowledge(
                        VAULT, "claude", sid, st["through"], "preserved", "test", [{"key": sid}])
                    self.assertFalse(ack["pending"])
                    self.assertIsNone(D.structure(VAULT, receipt))
                    if phase == "before_marker":
                        # 예약만 남고 본문 복원에 들어가지 못했다면 출처는 여전히 유효하다.
                        with mock.patch.object(acts, "_apply_tree", side_effect=Crash), self.assertRaises(Crash):
                            acts.revert(VAULT, reg, base, work())
                        self.assertNotEqual(work(), base)
                        self.assertIsNone(D.structure(Vault.open(), receipt))
                    if phase == "partial":
                        D.record_covered(VAULT, {"key": sid + "-covered", "sources": [src],
                                                "covered_by": "This unapproved decision"}, name=nid)
                        second = D.status(VAULT, sid + "-covered")["provenance_event_id"]
                    hook = {"before_marker": (acts, "_record_revert"),
                            "before_record": (acts, "ledger_append"),
                            "after_record": (acts, "ledger_append")}.get(phase, (provenance, "record_revoked"))
                    original = getattr(*hook)

                    def interrupt(*args, **kwargs):
                        if phase in ("partial", "after_record"):
                            original(*args, **kwargs)
                        raise Crash()

                    with mock.patch.object(*hook, side_effect=interrupt), self.assertRaises(Crash):
                        acts.revert(VAULT, reg, base, work())
                    self.assertEqual(work(), base)
                    head = approvals.region_record(VAULT, reg)
                    self.assertEqual(head["kind"], "revert" if phase == "after_record" else "protect")
                    rejected_ids = {eid, second} if phase == "partial" else {eid}
                    disk = core.ledger_read(VAULT.provenance)
                    self.assertEqual(sum(r.get("revokes") in rejected_ids for r in disk),
                                     int(phase in ("before_record", "after_record", "partial")))
                    journal = provenance.revert_plan_path(VAULT)
                    self.assertTrue(journal.exists())
                    if phase == "after_record":
                        journal.unlink()  # 다른 기기에는 동기화된 두 대장만 있다.
                    reopened = Vault.open()
                    disk_before = reopened.provenance.read_bytes()
                    self.assertIn("revoked", D.structure(reopened, receipt) or "", phase)
                    self.assertEqual({s["status"] for s in provenance_query.node_sources(reopened, nid)["sources"]},
                                     {"revoked"})
                    rs = conversation_review.review_status(reopened, "claude", sid, st["through"])
                    self.assertTrue(rs.get("structure"), rs)
                    self.assertEqual(reopened.provenance.read_bytes(), disk_before)
                    if phase == "partial":
                        import sync_daemon
                        with mock.patch.object(sync_daemon, "_once_locked", return_value=("ok", None)) as sync:
                            with mock.patch.object(provenance, "record_revoked", side_effect=OSError("disk full")):
                                with self.assertRaises(OSError):
                                    sync_daemon._apply(reopened.root)
                            sync.assert_not_called()
                            self.assertEqual(sync_daemon._apply(reopened.root), ("ok", None))
                        disk = core.ledger_read(reopened.provenance)
                        self.assertEqual(sum(r.get("revokes") in rejected_ids for r in disk), 2)
                        self.assertFalse(journal.exists())
                    if phase == "before_cancel":
                        # 외부 편집으로 새 차이가 생겨도, 취소가 실패하는 동안은 승인·재반려를 막는다.
                        path.write_bytes(path.read_bytes().replace(b"Approved text.", b"Unrelated external edit."))
                        self.assertNotEqual(work(), base)
                        with mock.patch.object(provenance, "record_revoked", side_effect=OSError("disk full")):
                            with self.assertRaises(OSError):
                                acts.approve(reopened, reg, base, work())
                            with self.assertRaises(OSError):
                                acts.revert(reopened, reg, base, work())
                        self.assertEqual(approvals.region_record(reopened, reg), head)
                        self.assertTrue(journal.exists())
                        acts.revert(reopened, reg, base, work())
                        self.assertFalse(journal.exists())
                    followup = sid + "-later"
                    D.update_node(reopened, {"key": followup, "sources": [src], "hub": "W1"}, name=nid,
                                  body="A separate later edit.", expect_hash=core.sha256_file(path))
                    later = D.status(reopened, followup)["provenance_event_id"]
                    self.assertFalse(journal.exists())
                    accepted = acts.approve(reopened, reg, base, work())["accepted"]
                    write.update_node(reopened, nid, body="Another change.", expect_hash=core.sha256_file(path))
                    acts.revert(reopened, reg, accepted, work())
                    disk = core.ledger_read(reopened.provenance)
                    for rejected in rejected_ids:
                        self.assertEqual(sum(r.get("revokes") == rejected for r in disk), 1)
                    self.assertEqual(provenance.event_index(disk)["by_eid"][later]["status"], "active")
                    acts.unprotect(reopened, reg)

            def test_revert_before_marker_then_another_file_changes(self):
                import sync_daemon
                from osk import approval_acts as acts, approvals, node_moves, provenance, region_tree

                reg = "00_Scope/W1"
                for change in ("move", "rename", "external"):
                    with self.subTest(change=change), tempfile.TemporaryDirectory() as root:
                        v = Vault.open(root)
                        validate.make_mini_vault(v, root)
                        dest = "00_Scope/W2"
                        (v.root / dest).mkdir()
                        write.create_node(v, "W2", "hub", "Destination.", "fable-5", space=dest)
                        other = write.create_node(v, "Other", "test", "Other text.", "fable-5", space=reg)
                        base = acts.protect(v, reg)["accepted"]
                        added = write.create_node(v, "Discard", "test", "Discard me.", "fable-5", space=reg)
                        # 복원 후 사라진 노드다. 재반려 때 현재 파일만 보면 취소 대상을 잃는다.
                        eid = provenance.record_distilled(v, change, added["id"], [{"ref": "src", "hash": "h"}])
                        work = region_tree.working_tree_hash(v, reg)
                        with mock.patch.object(acts, "_record_revert", side_effect=Crash), self.assertRaises(Crash):
                            acts.revert(v, reg, base, work)

                        v = Vault.open(root)
                        plan = provenance.revert_plan_path(v)
                        self.assertFalse((v.root / added["path"]).exists())
                        if change == "external":
                            path = v.root / other["path"]
                            path.write_bytes(path.read_bytes() + b"External edit.\n")
                            work = region_tree.working_tree_hash(v, reg)
                            before = plan.read_bytes()
                            with self.assertRaisesRegex(ValueError, reg):
                                acts.approve(v, reg, base, work)
                            with mock.patch.object(sync_daemon, "_once_locked") as sync, self.assertRaisesRegex(ValueError, reg):
                                sync_daemon._apply(v.root)
                            sync.assert_not_called()
                            self.assertEqual(plan.read_bytes(), before)
                            self.assertEqual(approvals.region_record(v, reg)["kind"], "protect")
                            # 재시도까지 중단돼도 지금의 외부 편집을 복원 전 상태로 오인하지 않는다.
                            with mock.patch.object(acts, "_apply_tree", side_effect=Crash), self.assertRaises(Crash):
                                acts.revert(v, reg, base, work)
                            with self.assertRaisesRegex(ValueError, reg):
                                provenance.read_rows(v)
                            self.assertEqual(len(core.ledger_read(v.provenance)), 1)
                            acts.revert(v, reg, base, work)
                        else:
                            if change == "move":
                                node_moves.move_node(v, other["id"], dest)
                            else:
                                node_moves.rename_node(v, "Other", "Renamed")
                            self.assertFalse(plan.exists())
                            acts.approve(v, reg, base, region_tree.working_tree_hash(v, reg))
                            with mock.patch.object(sync_daemon, "_once_locked", return_value=("ok", None)):
                                self.assertEqual(sync_daemon._apply(v.root), ("ok", None))
                        self.assertFalse(plan.exists())
                        rows = core.ledger_read(v.provenance)
                        self.assertEqual([r.get("revokes") for r in rows if r["kind"] == "revoked"], [eid])

            def test_revert_recovery_reviews_changed_and_forked_approvals(self):
                import json
                from osk import approval_acts as acts, approvals, cli, cli_parser, provenance, region_tree

                reg = "00_Scope/W1"
                for fork in (False, True):
                    with self.subTest(fork=fork), tempfile.TemporaryDirectory() as root:
                        v = Vault.open(root)
                        validate.make_mini_vault(v, root)
                        prior = acts.protect(v, reg)
                        added = write.create_node(v, "Discard", "test", "Discard me.", "fable-5", space=reg)
                        src = [{"ref": "src", "hash": "hash"}]
                        keep = provenance.record_distilled(v, "accepted", added["id"], src)
                        seen = core.heads(core.ledger_read(v.provenance))
                        drop = provenance.record_distilled(v, "other", added["id"], src)
                        work = region_tree.working_tree_hash(v, reg)
                        base = prior["accepted"]
                        with mock.patch.object(acts, "_record_revert", side_effect=Crash), self.assertRaises(Crash):
                            acts.revert(v, reg, base, work)

                        # 다른 기기의 승인 유입. 한 갈래에서만 수용한 출처도 보존한다.
                        path = approvals.ledger_path(v)
                        remote = core.ledger_append(path, {"region": reg, "kind": "approve", "base": base,
                                                           "accepted": base, "provenance_seen": seen})
                        one = provenance.recovery_review(v, reg)
                        if fork:
                            other = dict(remote, rid=core._next_rid(remote["rid"]), provenance_seen=[])
                            with path.open("a", encoding="utf-8") as f:
                                f.write(json.dumps(other) + "\n")
                            with self.assertRaisesRegex(ValueError, "Review again"):
                                provenance.recover_revert(v, reg, one)
                        branches = approvals.divergence(v, reg)
                        self.assertEqual(len(branches), 2 if fork else 1)
                        original = path.read_bytes()
                        with self.assertRaisesRegex(ValueError, "--recover"):
                            provenance.finish_revert(v)
                        review = provenance.recovery_review(v, reg)
                        self.assertEqual(review["targets"], {drop: added["id"]})
                        args = cli_parser.build_parser().parse_args(["revert", reg, "--recover"])
                        with mock.patch("builtins.print") as shown, mock.patch.object(sys.stdin, "isatty", return_value=False):
                            with self.assertRaises(SystemExit):
                                cli._revert_cmd(v, args)
                        output = str(shown.call_args_list)
                        for value in [keep, drop, "src", *(r["rid"] for r in branches)]:
                            self.assertIn(value, output)
                        self.assertTrue(provenance.revert_plan_path(v).exists())
                        self.assertEqual(len(core.ledger_read(v.provenance)), 2)
                        with mock.patch("builtins.print"), mock.patch.object(cli, "_confirm") as confirm:
                            cli._revert_cmd(v, args)
                            confirm.assert_called_once()
                        self.assertEqual(path.read_bytes(), original)
                        self.assertEqual(region_tree.working_tree_hash(v, reg), base)
                        self.assertFalse(provenance.revert_plan_path(v).exists())
                        if fork:
                            acts.approve(v, reg, None, base, seal_heads=[r["rid"] for r in branches])
                        else:
                            write.create_node(v, "Later", "test", "Later change.", "fable-5", space=reg)
                            acts.revert(v, reg, base, region_tree.working_tree_hash(v, reg))
                        events = provenance.event_index(provenance.read_rows(v))["by_eid"]
                        self.assertEqual(events[keep]["status"], "active")
                        self.assertEqual(events[drop]["status"], "revoked")

            def test_revert_idle_path_skips_approval_history(self):
                from osk import approvals, provenance
                with mock.patch.object(approvals, "records", side_effect=AssertionError("unexpected approval scan")):
                    with mock.patch.object(provenance, "ledger_read", return_value=[{"event_id": "existing"}]) as read:
                        self.assertEqual(provenance.read_rows(VAULT), [{"event_id": "existing"}])
                        read.assert_called_once_with(VAULT.provenance)
                    with mock.patch.object(provenance, "ledger_read", side_effect=AssertionError("unexpected read")):
                        provenance.finish_revert(VAULT)

            def test_step2a_covered_conversation_review_discover_ack_and_reopen(self):
                from osk import conversation_capture, conversation_cite, conversation_review
                sid = "s2a-b4-review-conv"
                tp_tr = self._make_claude_transcript(sid, 2)
                st = conversation_capture.capture(VAULT, "claude", sid, str(tp_tr), "repo/s2a-b4")
                c1 = conversation_cite.cite(VAULT, f"claude/{sid}", turn=f"{sid}-u-1",
                                            note="turn1", space="00_Scope/W1")
                c2 = conversation_cite.cite(VAULT, f"claude/{sid}", turn=f"{sid}-u-2",
                                            note="turn2", space="00_Scope/W1")
                coord1 = c1["coordinate"]
                # 1) 혼합 범위: 턴1은 일반 distilled, 턴2는 covered로 하나의 preserved ACK 닫기
                d_out = D.create_node(
                    VAULT, {"key": "s2a-b4-dist", "sources": [c1["round_ref"]], "hub": "W1"},
                    title="S2aB4Dist", summary="d",
                    body=f"새로 증류한 결정입니다.\n\n# 관측\n\n- 2026-11-10 · `{coord1}` — turn1\n",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(d_out["distillation"]["status"], "complete")
                cov_node = write.create_node(
                    VAULT, "S2aB4Cov", "c", "기존 노드가 이미 품고 있는 고유 결정 문장입니다.",
                    "fable-5", space="00_Scope/W1")
                cov_out = D.record_covered(
                    VAULT, {"key": "s2a-b4-cov", "sources": [c2["round_ref"]],
                            "covered_by": "기존 노드가 이미 품고 있는 고유 결정 문장입니다."},
                    name=cov_node["id"])
                self.assertTrue(cov_out["ok"], cov_out)
                # discover가 유효한 covered 증명 반환
                disc = D.discover(VAULT, [c2["round_ref"]])
                self.assertEqual([p["key"] for p in disc["proofs"]], ["s2a-b4-cov"])
                # 허브 링크가 끊긴 covered 저널은 discover proofs에 절대 포함되지 않는다
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                hub_before = hub_p.read_text(encoding="utf-8")
                write.update_node(
                    VAULT, "W1",
                    body="\n".join(ln for ln in contract.parse(hub_p).body.splitlines() if "[[S2aB4Cov]]" not in ln),
                    expect_hash=core.sha256_file(hub_p))
                disc_unwired = D.discover(VAULT, [c2["round_ref"]])
                self.assertEqual(disc_unwired["proofs"], [])
                self.assertTrue(any(e.get("key") == "s2a-b4-cov" for e in disc_unwired["errors"]))
                # 허브 링크 복구 후 혼합 ACK
                hub_p.write_text(hub_before, encoding="utf-8")
                ack = conversation_review.acknowledge(
                    VAULT, "claude", sid, st["through"], "preserved", "mixed distilled + covered",
                    [{"key": "s2a-b4-dist"}, {"key": "s2a-b4-cov"}])
                self.assertFalse(ack["pending"])
                rs1 = conversation_review.review_status(VAULT, "claude", sid, st["through"])
                self.assertEqual(rs1["status"], "complete")
                self.assertNotIn("structure", rs1)
                # covered_by 문장이 본문에서 제거되면 review_status의 structure 경고만 올라가고 검토는 유지된다
                cov_p = VAULT.root / cov_node["path"]
                write.update_node(VAULT, cov_node["id"], body="문장이 완전히 다른 내용으로 교체되었습니다.",
                                  expect_hash=core.sha256_file(cov_p))
                rs2 = conversation_review.review_status(VAULT, "claude", sid, st["through"])
                self.assertEqual(rs2["status"], "complete")
                self.assertTrue(any(b["key"] == "s2a-b4-cov" for b in rs2.get("structure") or ()))
                # discover도 더 이상 무효화된 covered 저널을 재사용 증명으로 돌려주지 않는다
                self.assertEqual(D.discover(VAULT, [c2["round_ref"]])["proofs"], [])
                # covered 영수증이 인용한 라운드 정정 시 reopen이 검토를 정상 재개장한다
                reopened = conversation_review.reopen(VAULT, "claude", sid, [c2["round_ref"]],
                                                      "correction on covered round")
                self.assertTrue(reopened["pending"])
                rs3 = conversation_review.review_status(VAULT, "claude", sid, st["through"])
                self.assertEqual(rs3["status"], "pending")
                self.assertTrue(rs3.get("repair_pending"))

        class Step2bSwitchAndPublicCovered(unittest.TestCase):
            """#491 Step 2b: 구형 3칸 신규 차단·기존 호환, 2칸 생성·수리, main_prose 증류 전환, 공개 MCP covered_by."""

            def test_step2b_legacy_3col_blocked_on_write_while_existing_survives_validate_and_revert(self):
                from osk import approval_acts, approvals, cli, node_checks, region_tree, validate
                rec = raw.append_rounds(VAULT, "repo/s2b-3col", "claude-s2b-3col" + "1" * 24,
                                        [("q1", "a1"), ("q2", "a2")])
                c1 = raw.coordinate(VAULT, rec["path"], 1)
                c2 = raw.coordinate(VAULT, rec["path"], 2)
                # 1) 신규 create_node 에서 3칸(지지/조건/반례)은 모두 즉시 차단
                for stance in ("지지", "조건", "반례"):
                    with self.assertRaises(write.WriteError) as caught:
                        write.create_node(
                            VAULT, f"S2bBlock3Col_{stance}", "block",
                            f"본문.\n\n# 관측\n\n- 2026-11-10 · `{c1}` · {stance} — 차단 대상\n",
                            "fable-5", space="00_Scope/W1")
                    self.assertTrue(any("legacy three-column observation line" in v for v in caught.exception.violations),
                                    caught.exception.violations)
                    self.assertIn(node_checks.EVIDENCE_FORMAT, caught.exception.violations)
                    self.assertFalse((VAULT.root / f"00_Scope/W1/S2bBlock3Col_{stance}.md").exists())
                # 2) 디스크에 이미 존재하는 구형 3칸 노드는 v6.3 필수 이행 검사(구형 3칸 관측 줄)에서 FAIL하되,
                #    `근거 절` 수리 오류는 오염시키지 않으며 무관한 편집·2칸 추가·삭제·반려는 통과한다(#491 Step 4)
                base = write.create_node(VAULT, "S2bLegacy3ColHost", "legacy host", "초기 본문.",
                                         "fable-5", space="00_Scope/W1")
                p = VAULT.root / base["path"]
                leg1 = f"- 2026-11-10 · `{c1}` · 지지 — 기존 3칸 지지"
                leg2 = f"- 2026-11-10 · `{c2}` · 반례 — 기존 3칸 반례"
                raw_bytes = p.read_bytes()
                p.write_bytes(raw_bytes[:contract.body_offset(raw_bytes)]
                              + f"초기 본문.\n\n# 관측\n\n{leg1}\n{leg2}\n".encode("utf-8"))
                rep = validate.run(VAULT, cli.published_tools)
                self.assertEqual(rep["verdict"], "FAIL", rep)
                self.assertTrue(any(validate.LEGACY_3COL_CHECK in d for d in rep.get("fail") or ()), rep.get("fail"))
                self.assertTrue(any("S2bLegacy3ColHost:" in e for d in rep.get("fail") or ()
                                    for e in d.get(validate.LEGACY_3COL_CHECK, ())), rep.get("fail"))
                leg_rep = rep.get("evidence_section_legacy_3col") or {}
                self.assertEqual(leg_rep.get("fix"), "osk doctor --migrate")
                self.assertGreaterEqual(leg_rep.get("nodes", 0), 1)
                self.assertGreaterEqual(leg_rep.get("lines", 0), 2)
                self.assertEqual(validate.evidence_errors(VAULT, contract.parse(p).body, []), [])
                self.assertNotIn("S2bLegacy3ColHost", rep.get("evidence_section") or {})
                self.assertFalse(any(name == "Evidence section" or name.startswith("Node contract (")
                                     for group in rep["fail"] for name in group), rep["fail"])
                # 무관한 본문 수정 통과
                u1 = write.update_node(VAULT, base["id"], old_text="초기 본문.", new_text="개정된 본문.")
                self.assertTrue(u1["ok"], u1)
                # 기존 3칸 옆에 신형 2칸 추가 통과
                two_col = f"- 2026-11-10 · `{c1}` — 신규 2칸 관측"
                u2 = write.update_node(VAULT, base["id"], old_text=leg2, new_text=f"{leg2}\n{two_col}")
                self.assertTrue(u2["ok"], u2)
                # 기존 3칸과 동일한 3칸 줄을 하나 더 복사 추가하거나, 기존 3칸을 3칸으로 수정하면 차단
                with self.assertRaises(write.WriteError) as dup3:
                    write.update_node(VAULT, base["id"], old_text=leg1, new_text=f"{leg1}\n{leg1}")
                self.assertTrue(any("legacy three-column observation line" in v for v in dup3.exception.violations))
                with self.assertRaises(write.WriteError) as mod3:
                    write.update_node(VAULT, base["id"], old_text=leg1,
                                      new_text=f"- 2026-11-10 · `{c1}` · 조건 — 수정된 3칸")
                self.assertTrue(any("legacy three-column observation line" in v for v in mod3.exception.violations))
                # 기존 3칸을 2칸으로 전환하거나 삭제하는 수정은 통과
                u3 = write.update_node(VAULT, base["id"], old_text=leg1,
                                       new_text=f"- 2026-11-10 · `{c1}` — 2칸으로 전환")
                self.assertTrue(u3["ok"], u3)
                # 3) 보호영역 revert 가 승인본의 기존 3칸 줄을 정상 복원
                approval_acts.protect(VAULT, "00_Scope/W1", "s2b revert legacy 3col")
                try:
                    write.update_node(VAULT, base["id"], old_text=leg2, new_text="")
                    self.assertNotIn(leg2, contract.parse(p).body)
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "restore legacy 3col")
                    self.assertIn(leg2, contract.parse(p).body)
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup")

            def test_step2b_distill_main_prose_without_obs_delete_only_and_obs_only_rejection(self):
                from osk import distillation_store as ds, prose, provenance
                rec = raw.append_rounds(VAULT, "repo/s2b-mp", "claude-s2b-mp" + "2" * 24,
                                        [("q1", "a1"), ("q2", "a2"), ("q3", "a3")])
                r1, r2, r3 = rec["round_refs"]
                c1 = raw.coordinate(VAULT, rec["path"], 1)
                c2 = raw.coordinate(VAULT, rec["path"], 2)
                # 1) # 관측 절이 아예 없는 원료 라운드 증류 생성 성공 + paragraphs_scope="main_prose"
                created = D.create_node(
                    VAULT, {"key": "s2b-noobs-create", "sources": [r1], "hub": "W1"},
                    title="S2bNoObsNode", summary="no obs create",
                    body="첫째 핵심 주장입니다.\n\n둘째 보조 문단입니다.",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(created["distillation"]["status"], "complete", created)
                j_create = ds.load(VAULT, "s2b-noobs-create")
                self.assertEqual(j_create["target"].get("paragraphs_scope"), "main_prose")
                self.assertTrue(j_create["target"].get("paragraphs"))
                # 이후 2칸 # 관측을 추가·수정·삭제해도 status/structure 모두 complete/None 유지
                tp = VAULT.root / created["path"]
                write.update_node(
                    VAULT, created["id"],
                    body=f"첫째 핵심 주장입니다.\n\n둘째 보조 문단입니다.\n\n# 관측\n\n- 2026-11-10 · `{c1}` — 첫 하이라이트\n",
                    expect_hash=core.sha256_file(tp))
                self.assertEqual(D.status(VAULT, "s2b-noobs-create")["status"], "complete")
                self.assertIsNone(D.structure(VAULT, j_create))
                # 2) # 관측만 바꾸는 distill update (anchor·full-body 모두) 거부 + covered_by 안내 + 부작용 0
                before_bytes = tp.read_bytes()
                before_rows = len(provenance.read_rows(VAULT))
                with self.assertRaises(write.WriteError) as anc_obs:
                    D.update_node(
                        VAULT, {"key": "s2b-obs-only-anc", "sources": [r2], "hub": "W1"},
                        name=created["id"],
                        old_text=f"- 2026-11-10 · `{c1}` — 첫 하이라이트",
                        new_text=f"- 2026-11-10 · `{c1}` — 첫 하이라이트\n- 2026-11-10 · `{c2}` — 관측만 추가")
                self.assertTrue(any("changed main_prose" in v and "covered_by" in v for v in anc_obs.exception.violations),
                                anc_obs.exception.violations)
                with self.assertRaises(write.WriteError) as full_obs:
                    D.update_node(
                        VAULT, {"key": "s2b-obs-only-full", "sources": [r2], "hub": "W1"},
                        name=created["id"],
                        body=f"첫째 핵심 주장입니다.\n\n둘째 보조 문단입니다.\n\n# 관측\n\n- 2026-11-10 · `{c2}` — 관측만 교체\n",
                        expect_hash=core.sha256_file(tp))
                self.assertTrue(any("changed main_prose" in v and "covered_by" in v for v in full_obs.exception.violations),
                                full_obs.exception.violations)
                self.assertEqual(tp.read_bytes(), before_bytes)
                self.assertEqual(len(provenance.read_rows(VAULT)), before_rows)
                self.assertIsNone(ds.load(VAULT, "s2b-obs-only-anc"))
                self.assertIsNone(ds.load(VAULT, "s2b-obs-only-full"))
                # 3) 삭제 전용 distill update(old_text + new_text=""): main_prose_hash 결속 + # 관측 편집 생존
                deleted = D.update_node(
                    VAULT, {"key": "s2b-delete-only", "sources": [r2], "hub": "W1"},
                    name=created["id"], old_text="\n\n둘째 보조 문단입니다.", new_text="")
                self.assertEqual(deleted["distillation"]["status"], "complete", deleted)
                j_del = ds.load(VAULT, "s2b-delete-only")
                self.assertEqual(j_del["target"].get("paragraphs_scope"), "main_prose")
                self.assertNotIn("paragraphs", j_del["target"])
                self.assertEqual(j_del["target"].get("main_prose_hash"),
                                 prose.main_prose_digest(contract.parse(tp).body))
                # # 관측을 삭제해도 삭제 전용 영수증은 complete 유지
                write.update_node(VAULT, created["id"], body="첫째 핵심 주장입니다.", expect_hash=core.sha256_file(tp))
                self.assertEqual(D.status(VAULT, "s2b-delete-only")["status"], "complete")
                # 4) main_prose 전체 삭제 시 거부
                with self.assertRaises(write.WriteError) as empty_del:
                    D.update_node(
                        VAULT, {"key": "s2b-delete-all", "sources": [r3], "hub": "W1"},
                        name=created["id"], old_text="첫째 핵심 주장입니다.", new_text="")
                self.assertTrue(any("no retained body" in v for v in empty_del.exception.violations),
                                empty_del.exception.violations)
                # main_prose 변경 시 삭제 전용 영수증은 pending으로 무효화
                write.update_node(VAULT, created["id"], old_text="첫째 핵심 주장입니다.", new_text="첫째 주장 개정.")
                self.assertEqual(D.status(VAULT, "s2b-delete-only")["status"], "pending")

            def test_step2b_public_mcp_update_node_covered_by_and_2col_repair(self):
                import json
                import mcp_server as m
                from osk import (conversation_capture, conversation_cite, conversation_review,
                                 evidence_repair as er, provenance)
                # 1) cite_round 가 공식 2칸 observation_line 을 내놓는지 확인
                sid = "s2b-public-mcp-cov"
                rows = [
                    {"type": "user", "sessionId": sid, "uuid": f"{sid}-u-1", "isSidechain": False,
                     "timestamp": "2026-11-10T01:00:00Z",
                     "message": {"role": "user", "content": "공개 MCP covered_by 확인 질문"}},
                    {"type": "assistant", "sessionId": sid, "uuid": f"{sid}-a-1", "isSidechain": False,
                     "timestamp": "2026-11-10T01:00:05Z",
                     "message": {"role": "assistant", "content": [{"type": "text", "text": "확인 완료"}],
                                 "id": f"{sid}-m-1", "stop_reason": "end_turn"}},
                ]
                tp_tr = Path(folder) / f"{sid}.jsonl"
                tp_tr.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
                st = conversation_capture.capture(VAULT, "claude", sid, str(tp_tr), "repo/s2b-mcp")
                cited = conversation_cite.cite(VAULT, f"claude/{sid}", turn=f"{sid}-u-1",
                                               note="2칸 확인", space="00_Scope/W1")
                obs_sample = cited["observation_line"].replace("<보인 것>", "2칸 확인")
                self.assertIsNotNone(evidence.LINE_2COL.match(obs_sample), cited["observation_line"])
                self.assertIsNone(evidence.LEGACY_3COL.match(obs_sample), cited["observation_line"])

                # 2) 공개 MCP update_node(distill={key, sources, covered_by}) 0바이트 성공·멱등·가드·ACK·read_cited
                quote = "공개 MCP update_node 경유 재확인용 고유 결정 문장입니다."
                node_res = write.create_node(VAULT, "S2bMcpCovTarget", "mcp cov", quote, "fable-5", space="00_Scope/W1")
                np = VAULT.root / node_res["path"]
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                before_np, before_hub = np.read_bytes(), hub_p.read_bytes()

                # create_node 는 covered_by 를 거부한다
                m._searched = True
                bad_create = m.create_node(
                    title="S2bBadCreateCov", summary="bad", body=quote, drafter="fable-5", space="00_Scope/W1",
                    distill={"key": "s2b-bad-create-cov", "sources": [cited["round_ref"]], "covered_by": quote})
                self.assertFalse(bad_create["ok"], bad_create)
                # update_node + covered_by 와 변이 인자 혼용 거부
                for mut in ({"body": "x"}, {"old_text": quote, "new_text": "y"}, {"summary": "s"},
                            {"rechecked": ["S2bMcpCovTarget"]}, {"settle": "rid-1"}):
                    bad_mut = m.update_node(
                        name=node_res["id"],
                        distill={"key": "s2b-bad-mut", "sources": [cited["round_ref"]], "covered_by": quote},
                        **mut)
                    self.assertFalse(bad_mut["ok"], (mut, bad_mut))
                # 정상 공개 MCP 호출
                cov_ok = m.update_node(
                    name=node_res["id"],
                    distill={"key": "s2b-mcp-cov-1", "sources": [cited["round_ref"]], "covered_by": quote})
                self.assertTrue(cov_ok["ok"] and cov_ok["covered"], cov_ok)
                self.assertEqual(cov_ok["distillation"]["kind"], "covered")
                self.assertEqual(cov_ok["distillation"]["status"], "complete")
                self.assertEqual(np.read_bytes(), before_np)
                self.assertEqual(hub_p.read_bytes(), before_hub)
                # 멱등 재시도
                rows_before_retry = len(provenance.read_rows(VAULT))
                cov_retry = m.update_node(
                    name=node_res["id"],
                    distill={"key": "s2b-mcp-cov-1", "sources": [cited["round_ref"]], "covered_by": quote})
                self.assertTrue(cov_retry["ok"] and cov_retry.get("resumed"), cov_retry)
                self.assertEqual(len(provenance.read_rows(VAULT)), rows_before_retry)
                # read_cited(node=...) 및 conversation_review.acknowledge 연동
                rc = m.read_cited(node=node_res["id"])
                self.assertTrue(rc["ok"] and any(s.get("covered_by") == quote for s in rc["sources"]), rc)
                ack = conversation_review.acknowledge(
                    VAULT, "claude", sid, st["through"], "preserved", "mcp covered ack", [{"key": "s2b-mcp-cov-1"}])
                self.assertFalse(ack["pending"], ack)
                self.assertEqual(conversation_review.review_status(VAULT, "claude", sid, st["through"])["status"], "complete")

                # 3) evidence_repair: 유효 3칸은 건드리지 않고, 손상 3칸·손상 2칸은 2칸(+입장 접두 보존)으로 수리
                c1 = cited["coordinate"]
                rep_node = write.create_node(VAULT, "S2bRepairStance", "rep", "수리 본문.", "fable-5", space="00_Scope/W1")
                rp = VAULT.root / rep_node["path"]
                rbytes = rp.read_bytes()
                damaged = (
                    "수리 본문.\n\n# 관측\n\n"
                    f"- 2026-11-10 · `{c1}` · 지지 — 유효 구형 3칸은 무변경\n"
                    f"- 2026-11-10 · 기록 `{c1}` · 지지 — 손상 3칸 지지 탈락\n"
                    f"- 2026-11-10 · 기록 `{c1}` · 조건 — 손상 3칸 조건 보존\n"
                    f"- 2026-11-10 · 기록 `{c1}` · 반례 — 반례: 중복 접두 방지\n"
                    f"- 2026-11-10 · 메모 `{c1}` — 손상 2칸 수리\n"
                )
                rp.write_bytes(rbytes[:contract.body_offset(rbytes)] + damaged.encode("utf-8"))
                er.apply(VAULT)
                fixed_body = contract.parse(rp).body
                self.assertIn(f"- 2026-11-10 · `{c1}` · 지지 — 유효 구형 3칸은 무변경", fixed_body)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 손상 3칸 지지 탈락 (기록)", fixed_body)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 조건: 손상 3칸 조건 보존 (기록)", fixed_body)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 반례: 중복 접두 방지 (기록)", fixed_body)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 손상 2칸 수리 (메모)", fixed_body)

            def test_step2b_round2_domain_raw_block_and_crlf_guards(self):
                import json
                from osk import (conversation_capture, conversation_cite, distillation_store as ds,
                                 graph, node_moves, provenance, topology)
                rec = raw.append_rounds(VAULT, "repo/s2b-r2-dom", "claude-s2b-r2dom" + "1" * 24,
                                        [("dq1", "da1"), ("dq2", "da2")])
                r1, r2 = rec["round_refs"]
                c1 = raw.coordinate(VAULT, rec["path"], 1)
                dom_space = f"{VAULT.domain}/DomR2"
                (VAULT.root / dom_space).mkdir(parents=True, exist_ok=True)
                write.create_node(VAULT, "DomR2", "dom hub", "DomR2 hub", "fable-5", space=dom_space)
                dom_node = write.create_node(
                    VAULT, "DomR2Existing", "dom existing", "기존 Domain 결정 문장이 여기에 있습니다.",
                    "fable-5", space=dom_space)
                scope_src = write.create_node(
                    VAULT, "ScopeSrcForDomR2", "scope src", "Scope 출처 본문.",
                    "fable-5", space="00_Scope/W1")
                before_rows = len(provenance.read_rows(VAULT))
                # 1) P1-1: Domain 대상에 원료 라운드 직접 증류(생성·수정·혼합)·covered_by 모두 차단
                with self.assertRaises(write.WriteError) as d_create:
                    D.create_node(
                        VAULT, {"key": "r2-dom-raw-create", "sources": [r1], "hub": "DomR2"},
                        title="DomR2RawCreate", summary="bad", body="Domain raw 금지.",
                        drafter="fable-5", space=dom_space)
                self.assertTrue(any("Domain nodes cannot directly distill or reaffirm citation records" in v for v in d_create.exception.violations))
                with self.assertRaises(write.WriteError) as d_mixed:
                    D.update_node(
                        VAULT, {"key": "r2-dom-mixed-upd", "sources": [scope_src["id"], r1], "hub": "DomR2"},
                        name=dom_node["id"], body="기존 Domain 결정 문장이 여기에 있습니다.\n\n혼합 시도.",
                        expect_hash=core.sha256_file(VAULT.root / dom_node["path"]))
                self.assertTrue(any("Domain nodes cannot directly distill or reaffirm citation records" in v for v in d_mixed.exception.violations))
                with self.assertRaises(write.WriteError) as d_cov:
                    D.record_covered(
                        VAULT, {"key": "r2-dom-raw-cov", "sources": [r1],
                                "covered_by": "기존 Domain 결정 문장이 여기에 있습니다."},
                        name=dom_node["id"])
                self.assertIn("Domain nodes cannot directly distill or reaffirm citation records", str(d_cov.exception))
                self.assertEqual(len(provenance.read_rows(VAULT)), before_rows)
                # Scope 노드만 출처로 삼는 Domain 증류는 정상 허용
                d_ok = D.create_node(
                    VAULT, {"key": "r2-dom-node-ok", "sources": [scope_src["id"]], "hub": "DomR2"},
                    title="DomR2NodeOk", summary="ok", body="Scope 노드를 통한 정상 Domain 증류.",
                    drafter="fable-5", space=dom_space)
                self.assertEqual(d_ok["distillation"]["status"], "complete", d_ok)
                # 2) P1-1: 원장에만 원료 라운드 출처가 남은 Scope 노드의 Domain 이동 차단
                ledger_only = D.create_node(
                    VAULT, {"key": "r2-scope-ledger-only", "sources": [r1], "hub": "W1"},
                    title="ScopeLedgerOnlyR2", summary="lo", body="관측 절 없는 원장 출처 Scope 노드.",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(ledger_only["distillation"]["status"], "complete", ledger_only)
                with self.assertRaises(write.WriteError) as mv_err:
                    node_moves.move_nodes(VAULT, [ledger_only["id"]], dom_space)
                self.assertTrue(any("Direct reference from Domain to a citation record (provenance ledger)" in v for v in mv_err.exception.violations),
                                mv_err.exception.violations)
                # 3) P1-1: topology_check 가 Domain 노드의 활성 원료 provenance 를 전역 위반으로 잡는다
                s_r2 = D._source(VAULT, r2, graph.Index(VAULT))
                bad_eid = provenance.record_distilled(VAULT, "r2-manual-dom-prov", dom_node["id"], [s_r2])
                topo_errs = topology.topology_check(VAULT, graph.Index(VAULT))
                self.assertTrue(any("Direct reference from Domain to a citation record (provenance ledger)" in e and "DomR2Existing" in e
                                    for e in topo_errs), topo_errs)
                # 승인본 blob 매칭도 Domain+raw 를 거부한다
                self.assertFalse(ds.approved_blob_matches(
                    VAULT, {"sources": [s_r2], "target": {"id": dom_node["id"], "paragraphs_scope": "main_prose",
                                                          "paragraphs": [core.sha256_bytes("기존 Domain 결정 문장이 여기에 있습니다.".encode())]},
                            "provenance_event_id": bad_eid},
                    dom_node["path"], (VAULT.root / dom_node["path"]).read_bytes(), graph.Index(VAULT)))
                # 취소(revoked) 후에는 활성 위반이 사라진다
                provenance.record_revoked(VAULT, bad_eid, dom_node["id"], reason="cleanup test")
                topo_after = topology.topology_check(VAULT, graph.Index(VAULT))
                self.assertFalse(any("DomR2Existing" in e for e in topo_after), topo_after)

                # 4) P1-6: 단독 CR(\r) · CRLF(\r\n) 본문으로 구형 3칸·Domain 참조·날짜 정렬 우회 불가
                with self.assertRaises(write.WriteError) as cr_3col:
                    write.create_node(
                        VAULT, "CrBypass3Col", "cr",
                        f"주장.\r\r# 관측\r\r- 2026-11-10 · `{c1}` · 지지 — CR 우회 시도",
                        "fable-5", space="00_Scope/W1")
                self.assertTrue(any("legacy three-column observation line" in v for v in cr_3col.exception.violations),
                                cr_3col.exception.violations)
                with self.assertRaises(write.WriteError) as cr_dom:
                    write.create_node(
                        VAULT, "CrBypassDom", "cr dom",
                        f"주장.\r\r# 관측\r\r- 2026-11-10 · `{c1}` — CR Domain 우회",
                        "fable-5", space=dom_space)
                self.assertTrue(any("Direct reference from Domain to a citation record" in v for v in cr_dom.exception.violations),
                                cr_dom.exception.violations)
                # CR 단독 개행에서도 update_node 의 날짜 자동 정렬(sync_round_dates)이 정상 동작한다
                sid = "r2-cr-date-sync"
                cr_rows = [
                    {"type": "user", "sessionId": sid, "uuid": f"{sid}-u-1", "isSidechain": False,
                     "timestamp": "2026-11-10T01:00:00Z",
                     "message": {"role": "user", "content": "cr date question"}},
                    {"type": "assistant", "sessionId": sid, "uuid": f"{sid}-a-1", "isSidechain": False,
                     "timestamp": "2026-11-10T01:00:05Z",
                     "message": {"role": "assistant", "content": [{"type": "text", "text": "cr date answer"}],
                                 "id": f"{sid}-m-1", "stop_reason": "end_turn"}},
                ]
                tp_tr = Path(folder) / f"{sid}.jsonl"
                tp_tr.write_text("\n".join(json.dumps(r) for r in cr_rows) + "\n", encoding="utf-8")
                conversation_capture.capture(VAULT, "claude", sid, str(tp_tr), "repo/r2-cr")
                cited_d = conversation_cite.cite(VAULT, f"claude/{sid}", turn=f"{sid}-u-1",
                                                 note="cr date", space="00_Scope/W1")
                cr_node = write.create_node(VAULT, "CrDateNode", "crd", "초기.", "fable-5", space="00_Scope/W1")
                cr_upd = write.update_node(
                    VAULT, cr_node["id"],
                    body=f"갱신.\r\r# 관측\r\r- 2026-12-31 · `{cited_d['coordinate']}` — CR 날짜",
                    expect_hash=cr_node["new_hash"])
                self.assertTrue(cr_upd["ok"] and cr_upd.get("observation_dates_adjusted"), cr_upd)
                self.assertIn(f"- {cited_d['turn_date']} · `{cited_d['coordinate']}` — CR 날짜",
                              contract.parse(VAULT.root / cr_node["path"]).body)

            def test_step2b_round2_legacy_replay_revoked_retry_and_discover_guards(self):
                import json
                from osk import (approval_acts, approvals, distillation_store as ds,
                                 graph, node_moves, nodefile, prose, provenance, region_tree)
                rec = raw.append_rounds(VAULT, "repo/s2b-r2-rep", "claude-s2b-r2rep" + "2" * 24,
                                        [("rq1", "ra1"), ("rq2", "ra2"), ("rq3", "ra3"), ("rq4", "ra4")])
                r1, r2, r3, r4 = rec["round_refs"]
                c1 = raw.coordinate(VAULT, rec["path"], 1)
                c2 = raw.coordinate(VAULT, rec["path"], 2)
                hub_p = VAULT.root / "00_Scope/W1/W1.md"
                idx = graph.Index(VAULT)
                hub_rec = D._hub(VAULT, "W1", idx)

                # 1) P1-3: Step 2 이전 미완료 로컬 저널(create with 3-col + obs-only update)의 정확한 재시도 재생
                create_distill = {"key": "r2-legacy-create-replay", "sources": [r1], "hub": "W1"}
                create_req = {
                    "title": "LegacyReplayCreateR2", "summary": "leg create",
                    "body": f"구형 생성 본문.\n\n# 관측\n\n- 2026-11-10 · `{c1}` · 지지 — 구형 3칸 관측\n",
                    "drafter": "fable-5", "space": "00_Scope/W1",
                }
                create_binding = core.sha256_bytes(json.dumps(
                    ["create", create_distill, create_req], ensure_ascii=False, sort_keys=True).encode())
                leg_id = core.new_node_id()
                leg_ts = core.now_kst()
                leg_meta = {"id": leg_id, "created": leg_ts, "updated": leg_ts, "author": "agent",
                            "drafter": "fable-5", "summary": "leg create"}
                leg_bytes = nodefile.render(leg_meta, create_req["body"])
                s1 = D._source(VAULT, r1, idx)
                ds.save(VAULT, {
                    "version": 2, "key": create_distill["key"], "binding": create_binding,
                    "sources": [s1], "hub": hub_rec,
                    "identity": {"id": leg_id, "created": leg_ts}, "stamp": leg_ts,
                    "summary_stripped": True, "drafter_normalized": True,
                    "target": {
                        "name": "LegacyReplayCreateR2", "id": leg_id,
                        "path": "00_Scope/W1/LegacyReplayCreateR2.md",
                        "before_hash": None, "hash": core.sha256_bytes(leg_bytes),
                        "paragraphs": D._added_segments("", contract.parse_bytes(
                            VAULT.root / "00_Scope/W1/LegacyReplayCreateR2.md", leg_bytes).body),
                    },
                })
                rep_create = D.create_node(VAULT, create_distill, **create_req)
                self.assertEqual(rep_create["distillation"]["status"], "complete", rep_create)
                self.assertIn(f"- 2026-11-10 · `{c1}` · 지지 — 구형 3칸 관측",
                              contract.parse(VAULT.root / rep_create["path"]).body)

                # 구형 obs-only update 미완료 저널(main_prose 무변경 + 3칸 추가)도 정확한 재시도 시 완료된다
                upd_p = VAULT.root / rep_create["path"]
                before_upd_bytes = upd_p.read_bytes()
                before_upd_hash = core.sha256_bytes(before_upd_bytes)
                old_node = contract.parse_bytes(upd_p, before_upd_bytes)
                upd_body = old_node.body.rstrip() + f"\n- 2026-11-10 · `{c2}` · 조건 — 구형 관측만 추가\n"
                upd_distill = {"key": "r2-legacy-update-replay", "sources": [r2], "hub": "W1"}
                upd_req = {"name": leg_id, "body": upd_body, "expect_hash": before_upd_hash}
                upd_binding = core.sha256_bytes(json.dumps(
                    ["update", upd_distill, upd_req], ensure_ascii=False, sort_keys=True).encode())
                upd_ts = core.now_kst()
                upd_meta = {**old_node.meta, "updated": upd_ts}
                upd_bytes = nodefile.render(upd_meta, upd_body)
                s2 = D._source(VAULT, r2, graph.Index(VAULT))
                ds.save(VAULT, {
                    "version": 2, "key": upd_distill["key"], "binding": upd_binding,
                    "sources": [s2], "hub": D._hub(VAULT, "W1", graph.Index(VAULT)),
                    "stamp": upd_ts, "summary_stripped": True, "drafter_normalized": True,
                    "target": {
                        "name": "LegacyReplayCreateR2", "id": leg_id,
                        "path": "00_Scope/W1/LegacyReplayCreateR2.md",
                        "before_hash": before_upd_hash, "hash": core.sha256_bytes(upd_bytes),
                        "paragraphs": D._added_segments(old_node.body, contract.parse_bytes(upd_p, upd_bytes).body),
                    },
                })
                rep_upd = D.update_node(VAULT, upd_distill, **upd_req)
                self.assertEqual(rep_upd["distillation"]["status"], "complete", rep_upd)
                self.assertIn(f"- 2026-11-10 · `{c2}` · 조건 — 구형 관측만 추가", contract.parse(upd_p).body)

                # 2) P1-4: 보호영역 revert 후 취소된 증류의 원본 요청 재시도는 노드를 덮어쓰지 않고 거부 + rename 미차단
                rev_base = write.create_node(VAULT, "RevRetryR2", "rev retry", "초기 보호 본문.",
                                             "fable-5", space="00_Scope/W1")
                rev_p = VAULT.root / rev_base["path"]
                approval_acts.protect(VAULT, "00_Scope/W1", "r2 protect revert retry")
                try:
                    before_rev_bytes = rev_p.read_bytes()
                    before_rev_hash = core.sha256_bytes(before_rev_bytes)
                    rev_distill = {"key": "r2-revoked-orig-retry", "sources": [r3], "hub": "W1"}
                    rev_req = {"name": rev_base["id"], "body": "초기 보호 본문.\n\n반려될 증류 문단.",
                               "expect_hash": before_rev_hash}
                    done_rev = D.update_node(VAULT, rev_distill, **rev_req)
                    self.assertEqual(done_rev["distillation"]["status"], "complete", done_rev)
                    approval_acts.revert(VAULT, "00_Scope/W1", approvals.approved_hash(VAULT, "00_Scope/W1"),
                                         region_tree.working_tree_hash(VAULT, "00_Scope/W1"), "revert distill")
                    self.assertEqual(rev_p.read_bytes(), before_rev_bytes)
                    # 원본 요청 그대로 재시도해도 노드 바이트를 다시 쓰지 않고 즉시 거부
                    with self.assertRaises(write.WriteError) as retry_err:
                        D.update_node(VAULT, rev_distill, **rev_req)
                    self.assertIn("revoked", str(retry_err.exception))
                    self.assertEqual(rev_p.read_bytes(), before_rev_bytes)
                    # _job_in_flight / pending_for_nodes 에서 제외되어 rename_node 를 막지 않는다
                    self.assertEqual(D.pending_for_node(VAULT, rev_base["id"], graph.Index(VAULT)), [])
                    ren = node_moves.rename_node(VAULT, rev_base["id"], "RevRetryR2Renamed")
                    self.assertTrue(ren["ok"], ren)
                finally:
                    if approvals.is_protected(VAULT, "00_Scope/W1"):
                        appr = approvals.approved_hash(VAULT, "00_Scope/W1")
                        cur = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
                        if cur != appr:
                            approval_acts.approve(VAULT, "00_Scope/W1", appr, cur, "cleanup approve r2")
                        approval_acts.unprotect(VAULT, "00_Scope/W1", "cleanup r2")

                # 3) P2-5 & P3-2: discover()는 허브 링크가 빠진 revoked 작업을 proofs에 넣지 않고 원장 1회 공유
                disc_node = D.create_node(
                    VAULT, {"key": "r2-disc-revoked-unlinked", "sources": [r4], "hub": "W1"},
                    title="DiscRevUnlinkedR2", summary="disc", body="디스커버 취소 테스트 본문.",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(disc_node["distillation"]["status"], "complete", disc_node)
                disc_job = ds.load(VAULT, "r2-disc-revoked-unlinked")
                # 허브 링크 제거 + provenance 취소 동시 발생
                hub_node = contract.parse(hub_p)
                write.update_node(VAULT, "W1",
                                  body=hub_node.body.replace("- [[DiscRevUnlinkedR2]]\n", ""),
                                  expect_hash=core.sha256_file(hub_p))
                provenance.record_revoked(VAULT, disc_job["provenance_event_id"], disc_node["id"], reason="r2 test")
                with mock.patch.object(provenance, "read_rows", wraps=provenance.read_rows) as spy_rows:
                    found = D.discover(VAULT, [r1, r4])
                self.assertFalse(any(p["key"] == "r2-disc-revoked-unlinked" for p in found["proofs"]), found)
                self.assertTrue(any(e.get("key") == "r2-disc-revoked-unlinked" and "revoked" in e.get("reason", "")
                                    for e in found["errors"]), found)
                self.assertEqual(spy_rows.call_count, 1)

            def test_moved_target_is_not_an_unwritten_job(self):
                from osk import graph, node_moves
                write.create_node(VAULT, "MovedTargetHub", "하위 허브", "- [[W1]]",
                                  "fable-5", space="00_Scope/W1/MovedTargetHub")
                src = write.create_node(VAULT, "MovedTargetSource", "출처", "처음 출처 본문.",
                                        "fable-5", space="00_Scope/W1")
                done = D.create_node(
                    VAULT, {"key": "moved-target", "sources": [src["id"]], "hub": "W1"},
                    title="MovedTarget", summary="증류", body="출처에서 증류한 문단.",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(done["distillation"]["status"], "complete", done)
                old_p = VAULT.root / done["path"]
                old_bytes = old_p.read_bytes()
                moved = node_moves.move_nodes(VAULT, [done["id"]], "00_Scope/W1/MovedTargetHub")
                self.assertTrue(moved["ok"], moved)
                self.assertFalse(old_p.exists())
                write.update_node(VAULT, src["id"], old_text="처음 출처 본문.", new_text="나중에 고친 출처 본문.")

                # 증류가 끝난 뒤 노드가 옮겨지고 출처가 바뀌었다 — 옛 경로가 비었어도 미완료가 아니다
                for nid in (done["id"], src["id"]):
                    self.assertEqual(D.pending_for_node(VAULT, nid, graph.Index(VAULT)), [])

                # 대상이 어디에도 없으면 여전히 쓰기를 기다리는 작업이다
                new_p = graph.Index(VAULT).by_id[done["id"]][0]
                new_p.unlink()
                self.assertTrue(D.pending_for_node(VAULT, src["id"], graph.Index(VAULT)))
                new_p.write_bytes(old_bytes)

            def test_step2b_round2_prose_covered_repair_heading_and_dedup_guards(self):
                from osk import (distillation_store as ds, evidence_migration as em,
                                 evidence_repair as er, graph, prose)
                rec = raw.append_rounds(VAULT, "repo/s2b-r2-misc", "claude-s2b-r2misc" + "3" * 24,
                                        [("mq1", "ma1"), ("mq2", "ma2")])
                r1, r2 = rec["round_refs"]
                c1 = raw.coordinate(VAULT, rec["path"], 1)

                # 1) P2-1: 기존 # 관측 절이 있는 노드에서 앞쪽 주장을 전부 삭제하거나 빈 줄만 바꾸는 증류 차단
                p21 = write.create_node(
                    VAULT, "P21ObsOnlyNode", "p21",
                    f"첫 주장 문단.\n\n둘째 주장 문단.\n\n# 관측\n\n- 2026-11-10 · `{c1}` — 기존 관측\n",
                    "fable-5", space="00_Scope/W1")
                p21_p = VAULT.root / p21["path"]
                with self.assertRaises(write.WriteError) as del_prose:
                    D.update_node(
                        VAULT, {"key": "r2-p21-only-obs", "sources": [r1], "hub": "W1"},
                        name=p21["id"],
                        body=f"# 관측\n\n- 2026-11-10 · `{c1}` — 기존 관측\n",
                        expect_hash=core.sha256_file(p21_p))
                self.assertTrue(any("no retained body" in v for v in del_prose.exception.violations),
                                del_prose.exception.violations)
                with self.assertRaises(write.WriteError) as blank_only:
                    D.update_node(
                        VAULT, {"key": "r2-p21-blank-only", "sources": [r1], "hub": "W1"},
                        name=p21["id"],
                        body=f"첫 주장 문단.\n\n\n둘째 주장 문단.\n\n# 관측\n\n- 2026-11-10 · `{c1}` — 기존 관측\n",
                        expect_hash=core.sha256_file(p21_p))
                self.assertTrue(any("changed main_prose" in v for v in blank_only.exception.violations),
                                blank_only.exception.violations)
                # 진짜 제목이 `# 관측`인 노드의 정상 개정은 허용된다
                real_obs_title = write.create_node(
                    VAULT, "RealObsTitleNode", "rot", "# 관측\n\n원래 주장 문단.",
                    "fable-5", space="00_Scope/W1")
                ok_rot = D.update_node(
                    VAULT, {"key": "r2-p21-real-title", "sources": [r1], "hub": "W1"},
                    name=real_obs_title["id"], body="# 관측\n\n개정된 주장 문단.",
                    expect_hash=real_obs_title["new_hash"])
                self.assertEqual(ok_rot["distillation"]["status"], "complete", ok_rot)

                # 2) P2-2: 인라인 코드(`#491은 ...`)와 일반 문장(#491 은 ...)에 각 1회씩 나타나면 모호(2회)로 거부
                ambig_body = "코드 `#491은 정책 적용 문구` 및 일반 #491 은 정책 적용 문구."
                self.assertEqual(prose.covered_match_count(ambig_body, "#491은 정책 적용 문구"), 2)
                self.assertIsNotNone(prose.validate_covered_by(ambig_body, "#491은 정책 적용 문구")[1])

                # 3) P1-5 & P2-3: evidence_repair 본문 백틱 오승격 방지 + 멀티라인 3칸 접기의 2칸 직렬화
                rep_n = write.create_node(VAULT, "R2RepairEdge", "rep", "수리 테스트.", "fable-5", space="00_Scope/W1")
                rep_p = VAULT.root / rep_n["path"]
                rbytes = rep_p.read_bytes()
                prose_bt = f"- 2026-11-10 · 미인용 대화 — 본문에 `{c1}` 와 · 결과 — 설명"
                edge_body = (
                    "수리 테스트.\n\n# 관측\n\n"
                    f"{prose_bt}\n"
                    f"- 2026-11-10 · 메모 `{c1}` — 본문에 · 결과 — 설명\n"
                    f"- 2026-11-10 · `{c1}` · 지지 — 지지 첫줄\n  지지 둘째줄\n"
                    f"- 2026-11-10 · `{c1}` · 조건 — 조건 첫줄\n  조건 둘째줄\n"
                    f"- 2026-11-10 · `{c1}` · 반례 — 반례 첫줄\n  반례 둘째줄\n"
                )
                rep_p.write_bytes(rbytes[:contract.body_offset(rbytes)] + edge_body.encode("utf-8"))
                er.apply(VAULT)
                repaired = contract.parse(rep_p).body
                self.assertIn(prose_bt, repaired)  # 본문 백틱이 출처 좌표로 오승격되지 않음
                self.assertIn(f"- 2026-11-10 · `{c1}` — 본문에 · 결과 — 설명 (메모)", repaired)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 지지 첫줄 지지 둘째줄", repaired)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 조건: 조건 첫줄 조건 둘째줄", repaired)
                self.assertIn(f"- 2026-11-10 · `{c1}` — 반례: 반례 첫줄 반례 둘째줄", repaired)

                # 4) P2-4: heading_apply(## 근거 → # 관측)가 미ACK 구형 저널과 하위 출처 해시를 보존한다
                h_node = write.create_node(VAULT, "R2HeadingCarry", "hc", "제목 이행 주장.", "fable-5",
                                           space="00_Scope/W1")
                hp = VAULT.root / h_node["path"]
                # 쓰기는 옛 제목의 절을 새로 받지 않는다(#455) — 옛 엔진이 남긴 것처럼 디스크에 둔다
                hp.write_bytes(nodefile.render(
                    contract.parse(hp).meta,
                    f"제목 이행 주장.\n\n## 근거\n\n- 2026-11-10 · `{c1}` — 구형 제목 관측\n"))
                h_before = core.sha256_file(hp)
                hub_rec = D._hub(VAULT, "W1", graph.Index(VAULT))
                s1 = D._source(VAULT, r1, graph.Index(VAULT))
                ds.save(VAULT, {
                    "version": 2, "key": "r2-heading-legacy-j", "binding": "b-r2-hl",
                    "sources": [s1], "hub": hub_rec,
                    "target": {
                        "name": "R2HeadingCarry", "id": h_node["id"], "path": h_node["path"],
                        "hash": h_before,
                        "paragraphs": sorted(core.sha256_bytes(t.encode())
                                             for t in prose.segment_texts(contract.parse(hp).body)),
                    },
                })
                down = D.create_node(
                    VAULT, {"key": "r2-heading-downstream", "sources": [h_node["id"]], "hub": "W1"},
                    title="R2HeadingDown", summary="hd", body="R2HeadingCarry에 의존하는 하위 노드.",
                    drafter="fable-5", space="00_Scope/W1")
                self.assertEqual(down["distillation"]["status"], "complete", down)
                # 옛 제목의 절은 읽히지 않는다(#455) — 출처 라운드가 그 절에만 인용된 작업은 제목 이행 전에는 미완이다
                self.assertEqual(D.status(VAULT, "r2-heading-legacy-j")["status"], "pending")
                em.heading_apply(VAULT)
                self.assertIn("# 관측", contract.parse(hp).body)
                self.assertEqual(D.status(VAULT, "r2-heading-legacy-j")["status"], "complete")
                self.assertEqual(D.status(VAULT, "r2-heading-downstream")["status"], "complete")
                self.assertTrue(ds.load(VAULT, "r2-heading-legacy-j").get("rename_snapshots"))
                self.assertTrue(ds.load(VAULT, "r2-heading-downstream").get("rename_snapshots"))

            def test_issue491_final_acceptance_37_rounds_zero_bloat_and_counterexample_branch(self):
                import mcp_server as m
                from osk import provenance
                # #491 최종 인수 검증:
                # 1) 본문에 이미 반영된 37개 라운드 처리 시 노드 증가 0줄 · 영수증에서 37개 전부 회수 · 재실행 중복 0건
                # 2) 결론에 어긋나는 반례 라운드 투입 시 covered_by 거부 → 본문 개정 또는 충돌 상정 유도
                rec = raw.append_rounds(
                    VAULT, "repo/acc491", "claude-49149149" + "0" * 24,
                    [(f"재확인 질문 {i}", f"기존 결정 일치 {i}") for i in range(1, 38)]
                    + [("반례 질문 38", "기존 결정과 모순되는 반례 관측")],
                )
                self.assertEqual(len(rec["round_refs"]), 38)
                quote = "표준 정책은 모든 쓰기 경로에서 관측 절 하드 상한을 두지 않고 원장으로 이력을 보존한다."
                target = write.create_node(
                    VAULT, "Acceptance491Node", "acc491", quote, "fable-5", space="00_Scope/W1")
                peer = write.create_node(
                    VAULT, "Acceptance491Conflict", "acc491c", "하드 상한 5줄을 강제해야 한다.",
                    "fable-5", space="00_Scope/W1")
                tp = VAULT.root / target["path"]
                before_bytes = tp.read_bytes()
                m._searched = True

                # 37개 라운드를 공개 MCP update_node(covered_by=...)로 1건씩 처리
                for i in range(37):
                    res = m.update_node(
                        name=target["id"],
                        distill={"key": f"acc491-cov-{i + 1:02d}",
                                 "sources": [rec["round_refs"][i]], "covered_by": quote},
                    )
                    self.assertTrue(res["ok"] and res["covered"], (i, res))
                # 노드 파일 변화 0바이트 (# 관측 증가 0줄)
                self.assertEqual(tp.read_bytes(), before_bytes)
                self.assertEqual(evidence.lines(contract.parse(tp).body), [])

                # 재실행 시 원장 중복 0건
                rows_after_37 = len(provenance.read_rows(VAULT))
                for i in (0, 18, 36):
                    retry = m.update_node(
                        name=target["id"],
                        distill={"key": f"acc491-cov-{i + 1:02d}",
                                 "sources": [rec["round_refs"][i]], "covered_by": quote},
                    )
                    self.assertTrue(retry["ok"] and retry.get("resumed"), retry)
                self.assertEqual(len(provenance.read_rows(VAULT)), rows_after_37)

                # read_cited(node=...) 페이지네이션으로 37개 라운드 출처 전부 회수 가능
                recovered, cursor = set(), None
                for _ in range(10):
                    page = m.read_cited(node=target["id"], max_chars=4000, cursor=cursor)
                    self.assertTrue(page["ok"], page)
                    for item in page["sources"]:
                        if item.get("ref"):
                            recovered.add(item["ref"])
                    cursor = page.get("next_cursor")
                    if not cursor:
                        break
                self.assertIsNone(cursor)
                self.assertEqual(recovered, set(rec["round_refs"][:37]))

                # 반례 라운드(38번)를 본문에 없는 반례 문구로 covered_by 덮기 시도 → 거부
                bad_cov = m.update_node(
                    name=target["id"],
                    distill={"key": "acc491-counter-bad",
                             "sources": [rec["round_refs"][37]],
                             "covered_by": "하드 상한 5줄을 강제하는 예외가 적용된다."},
                )
                self.assertFalse(bad_cov["ok"], bad_cov)
                # 본문 개정(distill update) 또는 충돌 상정(record_candidate)으로 정상 분기
                revised = m.update_node(
                    name=target["id"],
                    body=quote + "\n\n예외: 초대형 턴 폭주 시에는 관측 절 대신 원장만 기록한다.",
                    expect_hash=core.sha256_file(tp),
                    distill={"key": "acc491-counter-revise",
                             "sources": [rec["round_refs"][37]], "hub": "W1"},
                )
                self.assertTrue(revised["ok"] and revised["distillation"]["status"] == "complete", revised)
                cand = write.record_candidate(VAULT, "contradiction", [target["id"], peer["id"]],
                                              "반례 38번 기반 상충 정책 심의 상정")
                self.assertTrue(cand["ok"], cand)

        cases = {case.__name__: case for case in
                 (Recovery, Step1ProvenanceFoundation, Step2aProofAndCoveredCore, Step2bSwitchAndPublicCovered)}
        assert set(cases) == set(CASES)
        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(cases[only]))
        return result.wasSuccessful()


if __name__ == "__main__":
    if "--child" in sys.argv:
        raise SystemExit(0 if _child(sys.argv[-1]) else 1)
    test_distillation()
