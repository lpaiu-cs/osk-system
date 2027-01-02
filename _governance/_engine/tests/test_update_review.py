"""Direct release acceptance and one-use checkpoints for exceptional changesets."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ENGINE = Path(__file__).resolve().parents[1]


class UpdateReviewTests(unittest.TestCase):
    def test_restart_report_only_for_applied_endpoints_without_executing_proxy(self):
        import json
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import core, update, update_env, update_source
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = Vault.open(root / "vault")
            (vault.root / ".git").mkdir(parents=True)
            payload = {"scripts/publish-manifest.txt": "MAP _governance/ -> _governance/\n",
                       "mcp_server.py": "# old server"}

            def check(index, reload_state, reason=None):
                tag = f"v6.4.{index}"
                release = root / tag
                files = {}
                for name, text in payload.items():
                    target = release / "_governance/_engine" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text)
                    files[target.relative_to(release).as_posix()] = core.sha256_file(target)
                (release / "release.json").write_text(json.dumps({"version": tag, "files": files}))
                preview = update.run(vault, ref=tag)
                self.assertNotIn("restart_required", preview)
                self.assertNotIn("worker_reload", preview)
                report = update.run(vault, ref=tag, apply=True, review_id=preview["review_id"])
                self.assertTrue(report["applied"])
                self.assertEqual(report["review_id"], preview["review_id"])
                self.assertEqual(report["worker_reload"], reload_state)
                self.assertIs(report["restart_required"], reason is not None)
                self.assertEqual(report.get("restart_reason"), reason)

            with (mock.patch.object(update_source, "tag_exists", return_value=True),
                  mock.patch.object(update_source, "fetch_git", side_effect=lambda url, tag, dest: root / tag)):
                check(0, "restart_required", "proxy_not_installed")
                payload["mcp_proxy.py"] = "PROXY_PROTOCOL = 1\nraise AssertionError()"
                payload["mcp_server.py"] = "# now using the proxy"
                check(1, "restart_required", "proxy_not_installed")
                payload["mcp_proxy.py"] += "\n# compatible patch"
                check(2, "pending")
                payload["scripts/hooks/start.py"] = "# hook"
                check(3, "pending")
                payload["osk/example.py"] = "# engine"
                check(4, "pending")
                payload["guide.md"] = "Guide"
                payload["tests/test_example.py"] = "# test"
                check(5, "not_needed")
                with (mock.patch.object(update_env, "prepare", return_value={"generation": "new"}),
                      mock.patch.object(update_env, "activate") as activate):
                    check(6, "pending")
                    activate.assert_called_once()
                payload["mcp_proxy.py"] = "PROXY_PROTOCOL = 2"
                check(7, "restart_required", "proxy_protocol_changed")
                payload["mcp_proxy.py"] = "PROXY_PROTOCOL = True"
                check(8, "restart_required", "proxy_protocol_unknown")
                del payload["mcp_proxy.py"]
                check(9, "restart_required", "proxy_removed")

    def test_intermediate_engine_preserves_dependency_failure_across_processes(self):
        sys.path.insert(0, str(ENGINE))
        from osk import update_env, update_route, update_state
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            vault = Vault.open(Path(td) / "vault")
            package = vault.root / "_governance/_engine/osk"
            package.mkdir(parents=True)
            (package / "__init__.py").touch()
            child = package / "update.py"
            child.write_text("def _run_locked(**args):\n"
                             "    error = RuntimeError('installation failed')\n"
                             "    error.restart_reason = 'dependency_update_failed'\n"
                             "    raise error\n")
            with self.assertRaisesRegex(update_env.DependencyError, "installation failed"):
                update_route._installed_step(vault, Path(td), "approved")
            # An older engine can return an ordinary update failure with no restart metadata.
            child.write_text("def _run_locked(**args):\n    raise RuntimeError('journal damaged')\n")
            with self.assertRaisesRegex(update_state.UpdateError, "journal damaged") as failed:
                update_route._installed_step(vault, Path(td), "approved")
            self.assertNotIsInstance(failed.exception, update_env.DependencyError)

    def test_latest_and_configured_pin_require_review_before_apply(self):
        import json
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import core, update, update_source, update_state
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = Vault.open(root / "vault")
            (vault.root / ".git").mkdir(parents=True)
            tags = ["v6.3.0", "v6.3.1"]
            for tag in tags:
                release = root / tag
                manifest = release / "_governance/_engine/scripts/publish-manifest.txt"
                manifest.parent.mkdir(parents=True)
                manifest.write_text("MAP _governance/ -> _governance/\n")
                files = {manifest.relative_to(release).as_posix(): core.sha256_file(manifest)}
                (release / "release.json").write_text(json.dumps({"version": tag, "files": files}))

            with (mock.patch.object(update_source, "tag_exists", return_value=True),
                  mock.patch.object(update_source, "latest_release_tag", return_value=tags[0]) as latest,
                  mock.patch.object(update_source, "fetch_git", side_effect=lambda url, tag, dest: root / tag)):
                preview = update.run(vault)
                self.assertEqual(preview["approval_reasons"], ["version_not_specified"])
                self.assertIsNone(update.confirmed(vault))
                with mock.patch.object(update, "_run_measured") as measured:
                    for flags in (["--apply"], ["--to", tags[0]], ["--ack", tags[0]], ["--check"]):
                        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                            update.main([*flags, "--review-id", preview["review_id"]])
                    measured.assert_not_called()
                with self.assertRaisesRegex(update_state.UpdateError, "--to"):
                    update.run(vault, apply=True, review_id=preview["review_id"])
                first = update.run(vault, apply=True)
                self.assertTrue(first["approval_required"])
                self.assertEqual(first["review_id"], preview["review_id"])
                latest.return_value = tags[1]
                changed = update.run(vault, apply=True)
                self.assertTrue(changed["approval_required"])
                self.assertNotEqual(changed["review_id"], first["review_id"])
                self.assertIsNone(update_state.current_version(vault))
                self.assertTrue(update.run(vault, apply=True)["applied"])
                with mock.patch.object(update_state, "load_config", return_value={"upstream": {"pin": tags[1]}}):
                    pinned = update.run(vault, apply=True)
                self.assertEqual(pinned["approval_reasons"], ["version_not_specified"])
                self.assertTrue(pinned["approval_required"])

    def test_reviewed_plan_does_not_follow_replaced_release_or_installation(self):
        import json
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import core, update, update_source, update_state
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = Vault.open(root / "vault")
            (vault.root / ".git").mkdir(parents=True)
            tag = "v6.3.0"
            release = root / tag
            manifest = release / "_governance/_engine/scripts/publish-manifest.txt"
            manifest.parent.mkdir(parents=True)
            manifest.write_text("MAP _governance/ -> _governance/\n")
            files = {manifest.relative_to(release).as_posix(): core.sha256_file(manifest)}
            attest = release / "release.json"
            data = json.dumps({"version": tag, "files": files})
            attest.write_text(data)
            with (mock.patch.object(update_source, "tag_exists", return_value=True),
                  mock.patch.object(update_source, "latest_release_tag", return_value=tag),
                  mock.patch.object(update_source, "fetch_git", return_value=release)):
                preview = update.run(vault)
                self.assertEqual(preview["review_id"], update.run(vault, ref=tag)["review_id"])
                # Even the same tag and same files cannot silently acquire a different attestation.
                attest.write_text(data + " ")
                with self.assertRaisesRegex(update_state.UpdateError, "reviewed plan"):
                    update.run(vault, ref=tag, apply=True, review_id=preview["review_id"])
                self.assertIsNone(update.confirmed(vault))
                self.assertIsNone(update_state.current_version(vault))
                attest.write_text(data)
                local = vault.root / "release.json"
                local.write_text(data)
                baseline = update.run(vault, ref=tag)
                bundle = update.run(vault, ref=tag, bundle=str(release))
                with self.assertRaisesRegex(update_state.UpdateError, "baseline changed"):
                    update.run(vault, ref=tag, bundle=str(release), apply=True,
                               baseline_review_id=bundle["review_id"])
                self.assertIsNone(update.confirmed(vault))
                with self.assertRaisesRegex(update_state.UpdateError, "baseline changed"):
                    update.run(vault, ref=tag, apply=True, baseline_review_id=baseline["review_id"],
                               before_apply=lambda: local.write_text(data + " "))
                self.assertIsNone(update_state.current_version(vault))
                local.unlink()
                rep = update.run(vault, ref=tag, apply=True, review_id=preview["review_id"])
                self.assertTrue(rep["applied"])
                self.assertEqual(rep["review_id"], preview["review_id"])

    def test_retained_document_and_sidecar_content_are_bound_to_review(self):
        import json
        sys.path.insert(0, str(ENGINE))
        from osk import core, update
        from osk.vault import Vault
        with tempfile.TemporaryDirectory() as td:
            vault = Vault.open(Path(td) / "vault")
            bundle = Path(td) / "bundle"
            manifest = bundle / "_governance/_engine/scripts/publish-manifest.txt"
            manifest.parent.mkdir(parents=True)
            manifest.write_text("MAP _governance/ -> _governance/\nMAP docs/ -> docs/\n")
            (bundle / "docs").mkdir()
            incoming = bundle / "docs/guide.md"
            def plan(version):
                files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
                         for p in (manifest, incoming) if p.exists()}
                (bundle / "release.json").write_text(json.dumps({"version": version, "files": files}))
                return update.run(vault, bundle=str(bundle), apply=True)
            incoming.write_text("one")
            self.assertTrue(plan("v6.3.0")["approval_required"])
            self.assertTrue(plan("v6.3.0")["applied"])
            local = vault.root / "docs/guide.md"
            local.write_text("local")
            incoming.write_text("two")
            held = local.with_name("guide.md.upstream-v6.3.1")
            held.write_text("merge in progress")
            first = plan("v6.3.1")
            self.assertIn("sidecar_held", first["approval_reasons"])
            held.write_text("more work")
            self.assertTrue(plan("v6.3.1")["approval_required"])
            incoming.unlink()
            removed = plan("v6.3.2")
            self.assertIn("remove_conflict", removed["approval_reasons"])
            local.write_text("edited while waiting")
            self.assertTrue(plan("v6.3.2")["approval_required"])
            self.assertEqual(local.read_text(), "edited while waiting")

    def test_old_entry_omitting_unattested_still_checks_the_full_released_tree(self):
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import update_route, update_state
        steps = [("a", "v7.0.0"), ("b", "v7.1.0")]
        released = {"state": "unprotected", "base": None, "protect": "released", "after": "exact"}
        expected = [{"version": "v7.0.0"}, {"version": "v7.1.0",
                    "governance": {**released, "unattested": ["local.md"]}}]
        def first(*args, **kw):
            return {"review_id": "a", "version": "v7.0.0", **({"applied": True} if args[4] else {})}
        def older(v, tree, ticket):
            return {"review_id": "b", "version": "v7.1.0", "governance": dict(released),
                    **({"applied": True} if ticket else {})}
        with mock.patch.object(update_route, "_installed_step", side_effect=older):
            update_route._walk(None, steps, "v6.3.0", False, first, expected)
            released["after"] = "different"
            with self.assertRaisesRegex(update_state.UpdateError, "changeset"):
                update_route._walk(None, steps, "v6.3.0", False, first, expected)

    def test_official_release_checks_every_file_and_measures_the_first_apply(self):
        import json
        from types import SimpleNamespace
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import approvals, approval_acts, core, update, update_env, update_health, update_source, update_state
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = Vault.open(root / "vault")
            (vault.root / ".git").mkdir(parents=True)
            tags = ["v6.3.0", "v6.3.1", "v6.3.2"]
            for tag in tags:
                tree = root / tag
                manifest = tree / "_governance/_engine/scripts/publish-manifest.txt"
                manifest.parent.mkdir(parents=True)
                manifest.write_text("MAP _governance/ -> _governance/\n")
                policy = tree / "_governance/Policy.md"
                policy.write_text(tag)
                files = {p.relative_to(tree).as_posix(): core.sha256_file(p) for p in (manifest, policy)}
                (tree / "release.json").write_text(json.dumps({"version": tag, "files": files}))
            args = SimpleNamespace(to=tags[0], apply=True, source=None, bundle=None, adopt=False)
            installed = vault.root / "_governance/Policy.md"
            observed = []

            def measure(v, migrations=True):
                observed.append((migrations, update_state.current_version(v)))
                return {"verdict": "PASS", "failures": {}, "migrations": {}}

            with (mock.patch.object(update_source, "tag_exists", return_value=True),
                  mock.patch.object(update_source, "fetch_git", side_effect=lambda url, tag, dest: root / tag),
                  mock.patch.object(update_health, "measure", side_effect=measure)):
                self.assertTrue(update_source.official(update_state.DEFAULT_UPSTREAM))
                for url in ("file:///tmp/osk", "https://other.invalid/lpaiu-cs/osk-system.git",
                            "http://github.com/lpaiu-cs/osk-system.git", update_state.DEFAULT_UPSTREAM + "/other"):
                    self.assertFalse(update_source.official(url))
                plan = update.run(vault, ref=tags[0])
                self.assertEqual(plan["approval_reasons"], [])
                self.assertEqual(plan["governance"]["protect"], "establish")
                with self.assertRaisesRegex(update_state.UpdateError, "Baseline"):
                    update.run(vault, ref=tags[0], apply=True, baseline_review_id="a different plan")
                self.assertFalse(installed.exists())
                result = update._run_measured(vault, args)
                self.assertEqual(observed, [(False, None), (True, tags[0])])
                self.assertEqual(result["governance_protected"], "established")
                self.assertEqual(result["health"]["instruction"], update_health.CLEAR)
                self.assertIsNone(update.confirmed(vault))
                args.to = tags[1]
                with mock.patch.object(approval_acts.distillation_store, "iter_jobs",
                                       side_effect=AssertionError("scanned unrelated jobs")):
                    changed = update._run_measured(vault, args)
                self.assertTrue(changed["governance_accepted"])
                self.assertNotIn("timings", plan)
                self.assertNotIn("approval_scan_s", changed["timings"])
                for phase in ("check_before", "check_after", "file_apply", "approval", "approval_snapshot",
                              "approval_boundary", "total"):
                    self.assertGreaterEqual(changed["timings"][phase + "_s"], 0)
                self.assertEqual(approvals.records(vault)[-1]["provenance_seen"],
                                 approval_acts.provenance.boundary(vault))
                self.assertEqual(observed[-2:], [(False, tags[0]), (True, tags[1])])
                self.assertEqual(installed.read_text(), tags[1])
                self.assertIn("downgrade", update.run(vault, ref=tags[0])["approval_reasons"])
                self.assertIn("unverified_source", update.run(vault, bundle=str(root / tags[1]))["approval_reasons"])
                args.to = tags[2]
                pointer = vault.root / update_env.POINTER
                pointer.parent.mkdir(exist_ok=True)
                previous = b'{"generation":"previous"}'
                pointer.write_bytes(previous)
                def fail_switch(v, prepared):
                    pointer.write_bytes(b'{"generation":"new"}')
                    raise OSError("interrupted after switch")
                ledger = approvals.ledger_path(vault).read_bytes()
                with (mock.patch.object(update_env, "prepare", return_value={"generation": "new"}),
                      mock.patch.object(update_env, "activate", side_effect=fail_switch),
                      self.assertRaisesRegex(update_env.DependencyError, "rolled back")):
                    update.run(vault, ref=args.to, apply=True)
                with (mock.patch.object(update_env, "prepare", side_effect=update_state.UpdateError("pip failed")),
                      mock.patch.object(Vault, "open", return_value=vault),
                      mock.patch.object(update_health, "measure", return_value={}),
                      mock.patch("builtins.print") as output, self.assertRaises(SystemExit) as stopped):
                    update.main(["--to", args.to, "--apply"])
                self.assertEqual(stopped.exception.code, 1)
                failure = json.loads(output.call_args.args[0])
                self.assertFalse(failure["applied"])
                self.assertTrue(failure["restart_required"])
                self.assertEqual(failure["restart_reason"], "dependency_update_failed")
                self.assertEqual(failure["error"], "pip failed")
                self.assertNotIn("post_update", failure)
                self.assertEqual(pointer.read_bytes(), previous)
                self.assertEqual(installed.read_text(), tags[1])
                self.assertEqual(approvals.ledger_path(vault).read_bytes(), ledger)
                self.assertEqual(update_state.current_version(vault), tags[1])
                pointer.unlink()
                other = vault.root / "_governance/local-only.md"
                # Change between the initial check and the locked check.
                changed = update.run(vault, ref=args.to, apply=True, before_apply=lambda: other.write_text("local"))
                self.assertTrue(changed["approval_required"])
                self.assertIn("pending", changed["approval_reasons"])
                self.assertEqual(installed.read_text(), tags[1])
                self.assertEqual(approvals.state(vault, "_governance"), "pending")
                # Reproduce a protected and clean but unattested file.
                approval_acts.approve(vault, "_governance", changed["governance"]["base"],
                                      changed["governance"]["before"])
                self.assertEqual(approvals.state(vault, "_governance"), "clean")
                with mock.patch.object(update_env, "prepare", side_effect=AssertionError("unreviewed install")):
                    held = update._run_measured(vault, args)
                self.assertEqual(held["approval_reasons"], ["unattested"])
                self.assertIn("_governance/local-only.md", held["governance"]["unattested"])
                self.assertEqual(len(observed), 4)
                self.assertEqual(installed.read_text(), tags[1])
                approval_acts.unprotect(vault, "_governance")
                other.unlink()
                released = update.run(vault, ref=tags[2], apply=True)
                self.assertEqual(released["approval_reasons"], ["released"])
                self.assertTrue(released["approval_required"])
                approvals.ledger_path(vault).write_text('{"kind":"protect"}\n')
                with self.assertRaisesRegex(update_state.UpdateError, "approval ledger"):
                    update.run(vault, ref=args.to, apply=True)
                self.assertEqual(installed.read_text(), tags[1])

    def test_move_and_manual_approval_still_flush_governance_jobs(self):
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import approval_acts, approvals, core, distillation_store, region_tree
        from osk.vault import Vault
        with tempfile.TemporaryDirectory() as td:
            vault = Vault.open(Path(td))
            reg = "_governance"
            policy = vault.root / reg / "Policy.md"
            policy.parent.mkdir()
            policy.write_text("first")
            approval_acts.protect(vault, reg)
            core.ledger_append(approvals.moves_path(vault),
                               {"kind": "move", "node": "earlier", "from": "_governance/Old.md",
                                "to": vault.scope + "/W1/Old.md"})
            with mock.patch.object(distillation_store, "iter_jobs", return_value=()) as scan:
                policy.write_text("second")
                with core.mutation_lock(vault):
                    approval_acts.approve_locked(vault, reg, approvals.approved_hash(vault, reg),
                                                 region_tree.working_tree_hash(vault, reg), attested_update=True)
                scan.assert_called_once_with(vault)
                scan.reset_mock()
                policy.write_text("third")
                approval_acts.approve(vault, reg, approvals.approved_hash(vault, reg),
                                      region_tree.working_tree_hash(vault, reg))
                scan.assert_called_once_with(vault)

    def test_exception_at_a_single_intermediate_release_requires_review(self):
        sys.path.insert(0, str(ENGINE))
        from osk import update
        for field, value, reason in (("state", "pending", "pending"), ("unattested", ["extra"], "unattested")):
            plans = [{"version": tag, "governance": {"state": "clean"}} for tag in
                     ("v6.0.0", "v7.0.0", "v7.1.0")]
            plans[1]["governance"][field] = value
            out = {"steps": plans}
            update._policy(out, {"kind": "official"}, "v5.0.0", False)
            self.assertEqual(out["approval_reasons"], [reason])

    def test_release_entrypoint_accepts_noninteractive_apply(self):
        sys.path.insert(0, str(ENGINE))
        from osk import release
        from osk.vault import Vault
        from unittest import mock
        with mock.patch.object(release.sys.stdin, 'isatty', return_value=False), \
                mock.patch.object(release, 'run', return_value={'applied': True}) as run, \
                mock.patch('builtins.print'), \
                mock.patch('builtins.input', side_effect=AssertionError('interactive prompt')):
            release.main(['--version', 'v9.21.0', '--apply'])
        run.assert_called_once_with(Vault.open(), 'v9.21.0', True)

    def test_one_approval_covers_the_final_release_and_its_major_entry(self):
        import json
        from types import SimpleNamespace
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import core, epoch, publish, update, update_route, update_source, update_state, worker_preflight as wp
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = Vault.open(root / "vault")
            # Keep the fixture small while letting the installed entry updater run in a real child process.
            engine = vault.root / "_governance/_engine"
            shutil.copytree(ENGINE / "osk", engine / "osk", ignore=shutil.ignore_patterns("__pycache__"))
            tags = ("v6.2.8", "v7.0.0", "v7.2.3")
            for tag in tags:
                tree = root / tag
                manifest = tree / "_governance/_engine/scripts/publish-manifest.txt"
                manifest.parent.mkdir(parents=True)
                manifest.write_text("MAP _governance/ -> _governance/\n")
                payload = tree / "_governance/version.txt"
                payload.write_text(tag)
                updater = tree / "_governance/_engine/osk/update.py"
                updater.parent.mkdir()
                updater.write_bytes((ENGINE / "osk/update.py").read_bytes() + f"\n# {tag}\n".encode())
                files = {p.relative_to(tree).as_posix(): core.sha256_file(p) for p in (manifest, payload, updater)}
                for name in (["through-entry.md", "only-at-entry.md"] if tag == tags[1] else
                             ["through-entry.md"] if tag == tags[2] else []):
                    doc = tree / "_governance" / name
                    doc.write_text(name)
                    files[doc.relative_to(tree).as_posix()] = core.sha256_file(doc)
                if tag == tags[1]:
                    workflow = tree / ".github/workflows/ci.yml"
                    workflow.parent.mkdir(parents=True)
                    workflow.write_text("name: ci")
                    files[".github/workflows/ci.yml"] = core.sha256_file(workflow)
                (tree / "release.json").write_text(json.dumps({"version": tag, "files": files}))
            with (mock.patch.object(update_source, "tag_exists", side_effect=lambda url, tag: tag in tags),
                  mock.patch.object(update_source, "latest_release_tag", return_value=tags[-1]),
                  mock.patch.object(update_source, "fetch_git", side_effect=lambda url, tag, dest: root / tag)):
                (engine / "osk/update.py").write_bytes(
                    (root / tags[0] / "_governance/_engine/osk/update.py").read_bytes())
                (vault.root / update_state.ATTESTATION).write_bytes((root / tags[0] / "release.json").read_bytes())
                with mock.patch.object(update_route, "_installed_step", side_effect=AssertionError("unapproved engine")):
                    fresh = update.run(vault, adopt=True)
                self.assertEqual((fresh["current"], fresh["via"], fresh["version"]), (None, [tags[1]], tags[2]))
                self.assertTrue(update.run(vault, ref=tags[0], apply=True)["approval_required"])
                self.assertTrue(update.run(vault, ref=tags[0], apply=True)["applied"])
                # This evidence passes re-audit even at the entry release. Only the final engine may lift the block.
                args = SimpleNamespace(source=None, to=None, bundle=None, apply=True, adopt=False)
                output = ".osk/run/one"
                log = vault.root / output / "stdout.txt"
                log.parent.mkdir(parents=True)
                log.write_bytes(b'{"type":"result"}\n')

                def block():
                    return wp.record_containment_breach(vault, "claude", tags[0], ["old"], "blocked",
                                                        output, evidence=core.sha256_file(log))

                entry = block()
                with mock.patch.object(subprocess, "run", side_effect=AssertionError("unapproved process")):
                    first = update._run_measured(vault, args)
                self.assertEqual((first["current"], first["via"], first["version"]), (tags[0], [tags[1]], tags[2]))
                self.assertTrue(first["approval_required"])
                self.assertNotIn("post_update", first)
                self.assertNotIn("restart_required", first)
                self.assertTrue(all("restart_required" not in step for step in first["steps"]))
                self.assertEqual(wp.containment_breach(vault, "claude"), entry)
                self.assertIn("_governance/through-entry.md", first["add"])
                self.assertNotIn("_governance/only-at-entry.md", first["add"] + first["remove"])
                self.assertEqual(update_state.current_version(vault), tags[0])
                # A change to the destination, with the same entry tag, invalidates consent before any hop.
                final = root / tags[-1]
                file = final / "_governance/version.txt"
                file.write_text("final amended")
                att = json.loads((final / "release.json").read_text())
                att["files"]["_governance/version.txt"] = core.sha256_file(file)
                (final / "release.json").write_text(json.dumps(att))
                # The instance archive omits upstream workflows. It must never shadow a full offline bundle.
                offline = root / "offline"
                final = shutil.copytree(final, offline / tags[-1])
                via = root / tags[1]
                archive = offline / f"osk-system-{tags[1]}.tar.gz"
                publish.build_archive(vault, archive, root=via, require_attestation=True,
                                      manifest=via / "_governance/_engine/scripts/publish-manifest.txt")
                with self.assertRaisesRegex(update_state.UpdateError, "ci.yml"):
                    update.run(vault, bundle=str(archive))
                with self.assertRaisesRegex(update_state.UpdateError, "v7.0.0.tar.gz"):
                    update.run(vault, bundle=str(final))
                shutil.make_archive(str(offline / tags[1]), "gztar", root_dir=via)
                with mock.patch.object(subprocess, "run", side_effect=AssertionError("unapproved bundle code")):
                    revised = update.run(vault, bundle=str(final), apply=True)
                self.assertTrue(revised["approval_required"])
                self.assertNotEqual(revised["review_id"], first["review_id"])
                self.assertEqual(update_state.current_version(vault), tags[0])
                args.bundle = str(final)
                with (mock.patch.object(update_route, "_installed_step", wraps=update_route._installed_step) as worker,
                      mock.patch.object(wp, "clear_containment_breach", wraps=wp.clear_containment_breach) as clear):
                    result = update._run_measured(vault, args)
                    self.assertTrue(worker.called)
                    self.assertTrue(all(call.args[0].root == vault.root for call in worker.call_args_list))
                    clear.assert_called_once_with(vault, "claude", entry["at"], clean_evidence=entry["evidence"],
                                                  clean_output=output, installed_rev=epoch.measure_at(engine))
                self.assertEqual(result["health"]["containment_cleared"], ["claude"])
                self.assertTrue(result["post_update"]["offer_usage_check"])
                self.assertTrue(all("post_update" not in step for step in result["steps"]))
                self.assertEqual(result["restart_reason"], "proxy_not_installed")
                self.assertTrue(all("restart_required" not in step and "note" not in step for step in result["steps"]))
                self.assertIsNone(wp.containment_breach(vault, "claude"))
                self.assertTrue(result["applied"])
                self.assertEqual([s["version"] for s in result["steps"]], list(tags[1:]))
                self.assertEqual(update_state.current_version(vault), tags[-1])
                self.assertEqual((vault.root / "_governance/version.txt").read_text(), "final amended")
                # An interrupted final hop leaves a bootable, committed entry release.
                self.assertTrue(update.run(vault, ref=tags[0], apply=True)["approval_required"])
                self.assertTrue(update.run(vault, ref=tags[0], apply=True)["applied"])
                args.bundle = None
                entry = block()
                self.assertTrue(update._run_measured(vault, args)["approval_required"])
                installed_step = update_route._installed_step

                def interrupt(v, tree, ticket):
                    if v.root == vault.root and ticket:
                        raise update_state.UpdateError("injected interruption")
                    return installed_step(v, tree, ticket)

                with mock.patch.object(update_route, "_installed_step", side_effect=interrupt):
                    with self.assertRaisesRegex(update_state.UpdateError, "v7.0.0.*injected interruption"):
                        update._run_measured(vault, args)
                self.assertEqual(update_state.current_version(vault), tags[1])
                self.assertEqual(wp.containment_breach(vault, "claude"), entry)
                self.assertIsNone(update.confirmed(vault))
                self.assertTrue(update.run(vault, apply=True)["approval_required"])
                self.assertTrue(update.run(vault, apply=True)["applied"])
                self.assertEqual(update_state.current_version(vault), tags[-1])
                self.assertEqual(list(update_source.release_path("v5.9.0", "v8.3.1")),
                                 ["v6.0.0", "v7.0.0", "v8.0.0", "v8.3.1"])

    def test_checkpoint_and_governance_acceptance(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import json, time
from pathlib import Path
from unittest import mock
from osk import approvals, core, update, daemon_control, update_plan, update_source, update_state, update_txn, approval_acts, region_tree
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
(root / '_governance').mkdir(parents=True)
(root / '_governance/Policy.md').write_text('old')
approval_acts.protect(VAULT, '_governance')
bundle = root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
manifest = bundle / '_governance/_engine/scripts/publish-manifest.txt'
manifest.write_text('MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('new')
def attest(version):
    files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
             for p in bundle.rglob('*') if p.is_file() and p.name != 'release.json'}
    (bundle / 'release.json').write_text(json.dumps({'version': version, 'files': files}))
attest('v9.21.0')
def run(**kw):
    return update.run(VAULT, source='bundle', bundle=str(bundle), **kw)
preview = run(adopt=True)
assert preview['applied'] is False and 'review_id' in preview
assert not core.local_lock_path('osk-update-confirmation.json', VAULT.root).exists()
before = approvals.ledger_path(VAULT).read_bytes()
# First call does not acquire the daemon lock or write instance payloads.
with mock.patch('osk.sync_status.lock_path', side_effect=AssertionError('daemon touched')):
    first = run(ref='v9.21.0', apply=True, adopt=True, review_id=preview['review_id'])
assert first['approval_required'] and not first['ok']
assert 'explicit approval again' in first['instruction'] and 'restarted' in first['instruction']
assert (root / '_governance/Policy.md').read_text() == 'old'
assert approvals.ledger_path(VAULT).read_bytes() == before
assert not update_txn.txn_manifest(VAULT).exists()
# Local drift invalidates the checkpoint even for the same command.
(root / '_governance/Policy.md').write_text('changed while waiting')
second = run(apply=True, adopt=True)
assert second['approval_required'] and second['review_id'] != first['review_id']
# This retry represents the explicit user response to the new plan.
applied = run(apply=True, adopt=True)
assert applied['applied'] and applied['governance_accepted'], applied
assert 'approval_scan_s' in applied['timings'], applied   # local changes were included
assert approvals.state(VAULT, '_governance') == 'clean'
assert (root / '_governance/Policy.md').read_text() == 'new'
assert (root / '_governance/Policy.md.local-v9.21.0').read_text() == 'changed while waiting'
assert not core.local_lock_path('osk-update-confirmation.json', VAULT.root).exists()
# Each update asks again; a release label alone does not identify bytes.
(bundle / '_governance/Policy.md').write_text('next')
attest('v9.21.1')
third = run(apply=True)
assert third['approval_required']
(bundle / '_governance/Policy.md').write_text('different same version')
attest('v9.21.1')
fourth = run(apply=True)
assert fourth['approval_required'] and third['review_id'] != fourth['review_id']
# Expired or malformed tickets never authorize a write.
ticket = core.local_lock_path('osk-update-confirmation.json', VAULT.root)
ticket.write_text(json.dumps({'review_id': fourth['review_id'], 'at': time.time()-3601}))
assert run(apply=True)['approval_required']
ticket.write_text('[]')
assert run(apply=True)['approval_required']
# Failed verification must consume the retry before the source becomes available again.
with mock.patch.object(update_source, 'fetch_bundle', side_effect=update_state.UpdateError('offline')):
    try: run(apply=True)
    except update_state.UpdateError: pass
    else: raise AssertionError('expected unavailable source')
assert update.confirmed(VAULT) is None
assert run(apply=True)['approval_required']
# Consent is consumed even on an apply-lock failure.
with mock.patch('osk.sync_status.lock_path', side_effect=update_state.UpdateError('daemon busy')):
    try: run(apply=True)
    except update_state.UpdateError: pass
    else: raise AssertionError('expected lock failure')
assert run(apply=True)['approval_required']
# A failure after acceptance restores both approval and framework bytes.
old_ledger = approvals.ledger_path(VAULT).read_bytes()
old_policy = (root / '_governance/Policy.md').read_bytes()
real_accept = approval_acts.approve_locked
def fail_after_accept(*args, **kw):
    real_accept(*args, **kw)
    raise OSError('injected failure after approval')
with mock.patch.object(approval_acts, 'approve_locked', side_effect=fail_after_accept):
    try: run(apply=True)
    except update_state.UpdateError as e: assert 'rolled back' in str(e)
    else: raise AssertionError('expected rollback')
assert approvals.ledger_path(VAULT).read_bytes() == old_ledger
assert (root / '_governance/Policy.md').read_bytes() == old_policy
assert approvals.state(VAULT, '_governance') == 'clean'
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_apply_stops_and_restarts_the_vault_daemon(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import subprocess, sys
from unittest import mock
from osk import core, update, daemon_control, update_plan, update_source, update_state, update_txn
from osk.vault import Vault
VAULT = Vault.open()
from osk._portalock import lock_exclusive, unlock
engine = VAULT.root / '_governance/_engine'
engine.mkdir(parents=True)
fake = engine / 'sync_daemon.py'
fake.write_text("import time\nfrom osk import core\nfrom osk.vault import Vault\nVAULT = Vault.open()\nfrom osk._portalock import lock_exclusive\n"
                "f = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')\n"
                "lock_exclusive(f, blocking=False)\nprint('ready', flush=True)\ntime.sleep(300)\n")
daemon = subprocess.Popen([sys.executable, str(fake)], stdout=subprocess.PIPE, text=True)
try:
    assert daemon.stdout.readline().strip() == 'ready'
    assert daemon.pid in daemon_control.daemon_pids(VAULT)
    info = {}
    with mock.patch.object(daemon_control, 'DAEMON_RESTART_WAIT', 1):
        with daemon_control.daemon_stopped(VAULT, info):
            assert daemon.wait(timeout=30) is not None, 'daemon still running during apply'
            rival = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
            try:
                lock_exclusive(rival, blocking=False)
            except OSError:
                pass            # held by the update, so a relaunched daemon cannot start
            else:
                raise AssertionError('singleton not held during apply')
            finally:
                rival.close()
    assert daemon.pid in info['stopped'], info
    # A temp vault has no scheduled task or service, so the restart is reported, not faked.
    assert info['restarted'] is False and info['note'], info
    probe = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
    lock_exclusive(probe, blocking=False)
    unlock(probe)
    probe.close()
    # A held singleton with no matching daemon process is refused, not guessed at.
    holder = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
    lock_exclusive(holder, blocking=False)
    try:
        with daemon_control.daemon_stopped(VAULT, {}):
            raise AssertionError('entered without the singleton')
    except update_state.UpdateError as e:
        assert 'no sync_daemon.py process was found' in str(e), e
    finally:
        unlock(holder)
        holder.close()
finally:
    if daemon.poll() is None:
        daemon.kill()
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


    def test_health_formats_round_trip_without_changing_the_subject(self):
        sys.path.insert(0, str(ENGINE))
        from osk import health_keys

        for check, (old, new) in health_keys._CHECKS.items():
            rules = {**health_keys._RULES.get(check, {}), **health_keys._RULES['*']}
            for rule, (ko, en) in rules.items():
                with self.subTest(check=check, rule=rule):
                    args = tuple(f'value {i}' for i in range(ko.count('{}')))
                    key = (check, rule, args)
                    self.assertEqual(health_keys.identity(old, ko.format(*args)), key)
                    self.assertEqual(health_keys.identity(new, en.format(*args)), key)
                    wire = health_keys.wire({'failures': {new: [en.format(*args)]}})
                    self.assertEqual(wire['failures'], {old: [ko.format(*args)]})

    def test_health_preserves_existing_credit_errors_across_the_format_change(self):
        sys.path.insert(0, str(ENGINE))
        from osk import health_keys
        for rule in ('author', 'drafter_format'):
            current = health_keys._RULES['node'][rule][1]
            previous = ('{}: author must be user or agent: {} (Mechanism §2(4))' if rule == 'author'
                        else current.replace('user, agent, unknown,', 'user, agent,'))
            for template in (previous, current):
                self.assertEqual(health_keys.identity('Node contract', template.format('A', '42')),
                                 ('node', rule, ('A', '42')))

    def test_health_normalizes_each_broken_file_with_the_same_stem(self):
        sys.path.insert(0, str(ENGINE))
        from osk import cli, doctor, health_keys, update_health, validate
        from osk.vault import Vault

        with tempfile.TemporaryDirectory() as tmp:
            vault = Vault.open(Path(tmp))
            validate.make_mini_vault(vault, vault.root)
            a = vault.root / vault.scope / 'A; notes' / 'X.md'
            b = vault.root / vault.scope / 'B' / 'X.md'
            for path, text in ((a, 'no header'), (b, '---\nno end')):
                path.parent.mkdir()
                path.write_text(text, encoding='utf-8')

            current = doctor.health(vault, cli.published_tools, migrations=False)
            message, = current['failures']['Node contract']
            old = (f'X: 파싱 실패 {a.relative_to(vault.root)}: frontmatter 없음: {a}; '
                   f'{b.relative_to(vault.root)}: frontmatter 미종결: {b}')
            before = {**current, 'failures': {'노드 계약': [old]}}
            self.assertEqual(health_keys.identity('노드 계약', old), health_keys.identity('Node contract', message))
            self.assertEqual(health_keys.wire(current)['failures'], before['failures'])
            same = update_health.compare(before, current)
            self.assertEqual(same['preexisting'], {'Node contract': 1})
            self.assertEqual(same['introduced'], {})
            self.assertEqual(same['resolved'], 0)

            b.write_text('also missing', encoding='utf-8')
            changed = update_health.compare(before, doctor.health(vault, cli.published_tools, migrations=False))
            self.assertEqual(changed['introduced']['Node contract']['count'], 1)
            self.assertEqual(changed['resolved'], 1)
            self.assertEqual(changed['preexisting'], {})

    def test_health_matches_translated_violations_by_rule_and_arguments(self):
        sys.path.insert(0, str(ENGINE))
        from osk import health_keys, update_health, validate

        def health(failures):
            return {'verdict': 'FAIL', 'failures': failures, 'migrations': {}}

        self.assertEqual(set(health_keys.CHECK_NAMES.values()), {name for name, _ in validate.CHECKS})
        old = health({
            '노드 계약': ['A: 필수 필드 누락: summary', 'A: 필수 필드 누락: author',
                      'B: 파싱 실패 W1/B.md: frontmatter 없음: W1/B.md'],
            '근거 절': ['A: 없는 파일: docs/없는 파일.md'] * 2,
            '참조 위상': ['모호 참조(동명 노드 중복): A → B'],
        })
        new = health({
            'Node contract': ['A: Missing required field: summary', 'A: Missing required field: author',
                              'B: parse failed — W1/B.md: Missing frontmatter: W1/B.md'],
            'Evidence section': ['A: File not found: docs/없는 파일.md'] * 2,
            'Reference topology': ['Ambiguous reference (duplicate node name): A → B'],
        })
        # An already running v6.2 updater still compares the old JSON field literally.
        wire = health_keys.wire(new)
        self.assertEqual(wire['failures'], old['failures'])
        self.assertEqual(wire['failures_en'], new['failures'])
        result = update_health.compare(old, new)
        self.assertEqual(result['introduced'], {})
        self.assertEqual(result['resolved'], 0)
        self.assertEqual(result['preexisting'], {'Node contract': 3, 'Evidence section': 2, 'Reference topology': 1})

        # Same check, different subject or field. Keep duplicates, examples and unknown errors exact.
        new['failures']['Node contract'][:2] = ['B: Missing required field: summary', 'A: Missing required field: id']
        new['failures']['Evidence section'].append('A: File not found: docs/없는 파일.md')
        old['failures']['새 검사'] = ['unmapped 1']
        new['failures']['새 검사'] = ['unmapped 2']
        result = update_health.compare(old, new)
        self.assertEqual(result['resolved'], 3)
        self.assertEqual(result['preexisting'], {'Node contract': 1, 'Evidence section': 2, 'Reference topology': 1})
        self.assertEqual(result['introduced'], {
            'Node contract': {'count': 2, 'examples': new['failures']['Node contract'][:2]},
            'Evidence section': {'count': 1, 'examples': ['A: File not found: docs/없는 파일.md']},
            '새 검사': {'count': 1, 'examples': ['unmapped 2']},
        })

    def test_health_scan_is_local_and_only_skips_advisory_history(self):
        from unittest import mock
        sys.path.insert(0, str(ENGINE))
        from osk import cli, doctor, graph, rechecks, validate
        from osk.vault import Vault
        with tempfile.TemporaryDirectory() as td:
            vault = Vault.open(Path(td))
            with (mock.patch.object(rechecks, "report", return_value={}) as report,
                  mock.patch.object(graph, "Index", wraps=graph.Index) as index):
                after = doctor.health(vault, cli.published_tools)
                index.assert_called_once_with(vault)
                before = doctor.health(vault, cli.published_tools, migrations=False)
                self.assertEqual(index.call_count, 2)
                report.assert_not_called()
                full = validate.run(vault, cli.published_tools, full=True)
                report.assert_called_once()
            self.assertEqual(before["failures"], after["failures"])
            self.assertEqual(full["verdict"], after["verdict"])
            self.assertFalse(after["migrations_unread"])
            idx = graph.Index(vault)
            current = idx.records()
            self.assertIs(current, idx.records())
            self.assertIsNot(current, idx.records(legacy=True))
            idx.refresh_nonnode()
            self.assertIsNot(current, idx.records())

    def test_apply_reports_vault_health_before_and_after(self):
        """An applied update says which validator failures it brought and which were already there."""
        with tempfile.TemporaryDirectory() as td:
            script = r"""
import contextlib, io, json, time
from types import SimpleNamespace
from unittest import mock
from osk import cli, core, doctor, epoch, update, update_health, validate
from osk.vault import Vault
VAULT = Vault.open()
VAULT.root.mkdir(parents=True, exist_ok=True)

# The validator keeps the shown list short but reports the real count; doctor shows that count.
errs = [f'n{i}: bad' for i in range(25)]
s = validate._Suite(VAULT, cli.published_tools)
s.ok('근거 절', errs)
assert len(s.rep['fail'][0]['근거 절']) == 20 and s.rep['fail_counts'] == {'근거 절': 25}, s.rep
s = validate._Suite(VAULT, cli.published_tools, full=True)
s.ok('근거 절', errs)
assert len(s.rep['fail'][0]['근거 절']) == 25 and s.rep['fail_counts'] == {'근거 절': 25}, s.rep
capped = {'pass': [], 'fail': [{'근거 절': errs[:20]}], 'fail_counts': {'근거 절': 25}, 'skipped': [],
          'verdict': 'FAIL'}
with mock.patch.object(validate, 'run', return_value=capped):
    items = doctor.vault(VAULT, cli.published_tools)[0]['items']
shown = next(i for i in items if i['check'] == 'Validation: 근거 절')['detail']
assert shown == 'Errors: 25 — n0: bad / n1: bad / n2: bad and 22 more', shown

# The stamp moves with what decides a verdict and an update never writes: notes, cited records in
# the root and in the old places, and the validator activations. Other ledgers leave it alone.
mark = update_health.stamp(VAULT)
assert mark == update_health.stamp(VAULT)
cluster = VAULT.root / VAULT.scope / 'W1'
cluster.mkdir(parents=True)
(cluster / 'side.jsonl').write_text('{}')
VAULT.ledger.mkdir(parents=True)
(VAULT.ledger / 'growth.jsonl').write_text('{}')
assert update_health.stamp(VAULT) == mark
(cluster / 'n.md').write_text('no frontmatter')
grown = update_health.stamp(VAULT)
assert grown != mark
(cluster / 'n.md').write_text('no frontmatter, edited')
assert update_health.stamp(VAULT) != grown
for shout in ('', 'edited'):                # `Note.MD` is a note on every host (`placement.is_md`)
    upper = update_health.stamp(VAULT)
    (cluster / 'Shout.MD').write_text('upper-case extension ' + shout)
    assert update_health.stamp(VAULT) != upper, shout
(cluster / 'Shout.MD').unlink()
records = VAULT.root / '_cited/.records'
for record in (records / 'claude-0000.txt', cluster / '_raw/.records/old-place.txt', VAULT.validators):
    before_it = update_health.stamp(VAULT)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('arrived')
    assert update_health.stamp(VAULT) != before_it, record
    record.unlink()
(cluster / '_raw/.records').rmdir()
(cluster / '_raw').rmdir()

# What a coordinate points at decides a verdict too: the check reads that file's headings, in the vault
# or in an external root. A file that stops existing, or starts to, counts. A file nobody cites does not.
from osk import roots
source = VAULT.root / '_sources'
source.mkdir(exist_ok=True)
(source / 'cited.md').write_bytes(b'# Results')
(source / 'idle.md').write_bytes(b'nobody cites this')
outside = VAULT.root.parent / 'ext-root'
(outside / 'notes').mkdir(parents=True)
(outside / 'notes/report.md').write_bytes(b'# Report')
for step in (lambda: roots.declare(VAULT, 'lab', 'the lab repository'),
             lambda: roots.mount(VAULT, 'lab', str(outside))):
    before_it = update_health.stamp(VAULT)
    step()
    assert update_health.stamp(VAULT) != before_it, 'a root that was declared or mounted reads differently'
(cluster / 'cites.md').write_bytes(('---\nid: "260801-zzzz-stmp"\n---\nClaim.\n\n# 관측\n\n'
                                   '- 2026-11-09 · `_sources/cited.md#Results` · 지지 — a\n'
                                   '- 2026-11-09 · `lab:notes/report.md` · 지지 — b\n'
                                   '- 2026-11-09 · `_sources/later.md` · 지지 — c\n').encode('utf-8'))
cited = update_health.stamp(VAULT)
(source / 'idle.md').write_bytes(b'edited, and still not cited')
assert update_health.stamp(VAULT) == cited
for target in (source / 'cited.md', outside / 'notes/report.md', source / 'later.md'):
    before_it = update_health.stamp(VAULT)
    target.write_bytes(b'# A heading that was renamed, or a file that has just arrived')
    assert update_health.stamp(VAULT) != before_it, target
there = update_health.stamp(VAULT)
(source / 'later.md').unlink()
assert update_health.stamp(VAULT) != there, 'a cited file that went away'
(cluster / 'cites.md').unlink()              # leave the vault as the checks below expect it
for left in source.iterdir():
    left.unlink()
source.rmdir()
roots.unmount(VAULT, 'lab')

# A shown check name carries counts ("노드 계약 (1개)"), so it changes between two runs of one check.
# The full report is keyed by the registry name, and a failure that stayed is not split into
# "resolved" and "introduced" when the count in the name moves.
registry = {name for name, _ in validate.CHECKS}
assert any(name.startswith('Node contract (') for f in validate.run(VAULT, cli.published_tools)['fail'] for name in f)
first = doctor.health(VAULT, cli.published_tools, migrations=False)
assert set(first) == {'verdict', 'failures', 'migrations', 'migrations_unread'}, first
assert 'Node contract' in first['failures'] and set(first['failures']) <= registry, first
assert first['migrations'] == {} and first['migrations_unread'] == {}, first
(cluster / 'm.md').write_text('another broken note')
second = doctor.health(VAULT, cli.published_tools, migrations=False)
moved = update_health.compare(first, second)
assert moved['resolved'] == 0 and moved['preexisting']['Node contract'] == len(first['failures']['Node contract']), moved
assert moved['introduced']['Node contract']['count'] >= 1, moved
for leftover in ('n.md', 'm.md', 'side.jsonl'):
    (cluster / leftover).unlink()
cluster.rmdir()
(VAULT.ledger / 'growth.jsonl').unlink()
# One check reporting twice lands under one name.
twice = {'pass': [], 'fail': [{'가': ['1']}, {'가': ['2']}], 'fail_counts': {'가': 2}, 'skipped': [], 'verdict': 'FAIL'}
with mock.patch.object(validate, 'run', return_value=twice):
    assert doctor.health(VAULT, cli.published_tools, migrations=False)['failures'] == {'가': ['1', '2']}

# A migration that could not be counted is a reason, not a count: it is kept apart and still reported.
due = [('센 이행', 3), ('못 센 이행', 'PermissionError: denied'), ('없는 이행', 0)]
with mock.patch.object(doctor, '_due', return_value=(due, [], [])):
    counted = doctor.health(VAULT, cli.published_tools)
assert counted['migrations'] == {'센 이행': 3}, counted
assert counted['migrations_unread'] == {'못 센 이행': 'PermissionError: denied'}, counted
PASS = {'verdict': 'PASS', 'failures': {}, 'migrations': {}}
mixed = update_health.compare(PASS, {**PASS, 'migrations': counted['migrations'],
                                     'migrations_unread': counted['migrations_unread']})
assert mixed['migrations'] == {'센 이행': 3}, mixed
assert mixed['migrations_unread'] == {'못 센 이행': 'PermissionError: denied'}, mixed
assert 'Pending migrations by type: 1. Total items: 3' in mixed['instruction'] and 'migrations_unread' in mixed['instruction'], mixed
half_read = update_health.compare({'error': 'old engine'}, {**PASS, 'migrations_unread': {'못 센 이행': 'x'}})
assert half_read['migrations_unread'] == {'못 센 이행': 'x'} and 'migrations_unread' in half_read['instruction']

# Failures only the new engine reports are `introduced`; those on both sides are `preexisting`.
# The same wording twice is two failures.
B = {'verdict': 'FAIL', 'failures': {'근거 절': ['a: x', 'a: x', 'b: y']}, 'migrations': {}}
A = {'verdict': 'FAIL', 'failures': {'근거 절': ['a: x', 'a: x', 'a: x', 'c: z'], '새 검사': ['n: new']},
     'migrations': {'이행': 4}}
c = update_health.compare(B, A)
assert c['before'] == {'verdict': 'FAIL', 'failures': 3} and c['after'] == {'verdict': 'FAIL', 'failures': 5}, c
assert c['introduced'] == {'근거 절': {'count': 2, 'examples': ['a: x', 'c: z']},
                           '새 검사': {'count': 1, 'examples': ['n: new']}}, c
assert c['preexisting'] == {'근거 절': 2} and c['resolved'] == 1 and c['migrations'] == {'이행': 4}, c
assert all(word in c['instruction'] for word in ('introduced', 'preexisting', 'doctor --migrate')), c
assert 'migrations_unread' not in c, c
many = update_health.compare({**B, 'failures': {}}, {**B, 'failures': {'근거 절': [f'n{i}' for i in range(9)]}})
assert many['introduced'] == {'근거 절': {'count': 9, 'examples': ['n0', 'n1', 'n2']}}, many
clean = update_health.compare(PASS, PASS)
assert clean['introduced'] == {} and clean['preexisting'] == {} and clean['resolved'] == 0, clean
assert clean['instruction'] == 'The checks found no issues before or after the update.', clean
resolved = update_health.compare(B, PASS)
assert resolved['resolved'] == 3 and 'no longer' in resolved['instruction'], resolved
assert update_health.CLEAR not in resolved['instruction'], resolved
same = update_health.compare(B, B)
assert same['introduced'] == {} and 'introduced' not in same['instruction'], same
assert 'The update did not cause them' in same['instruction'], same
# A side that could not be measured is said so, never guessed.
assert update_health.compare(B, {'error': 'boom'}) == {'error': 'boom', 'instruction': update_health.UNCHECKED}
half = update_health.compare({'error': 'old engine'}, A)
assert half['before'] == {'error': 'old engine'} and half['unsplit'] == {'근거 절': 4, '새 검사': 1}, half
assert 'introduced' not in half and 'preexisting' not in half and half['migrations'] == {'이행': 4}, half
assert half['instruction'].startswith(update_health.UNSPLIT) and 'doctor --migrate' in half['instruction'], half
for reason in ('old engine', update_health.MOVED):
    after_only = update_health.compare({'error': reason}, PASS)
    assert after_only['before'] == {'error': reason} and after_only['unsplit'] == {}, after_only
    assert after_only['after'] == {'verdict':'PASS', 'failures':0}, after_only
    assert 'comparison is unavailable' in after_only['instruction'] and 'before.error' in after_only['instruction']
    assert update_health.CLEAR not in after_only['instruction'], after_only
assert update_health.AFTER_ONLY in half_read['instruction'], half_read

# A live confirmation ticket permits a single retry of an exceptional plan.
ticket = core.local_lock_path(update.CONFIRMATION, VAULT.root)
assert update.confirmed(VAULT) is None
update.confirm(VAULT, 'rid')
assert update.confirmed(VAULT) == 'rid'
ticket.write_text(json.dumps({'review_id': 'rid', 'at': time.time() - 3601}))
assert update.confirmed(VAULT) is None
ticket.write_text('[]')
assert update.confirmed(VAULT) is None
update.withdraw(VAULT)

# Only a run that can apply measures, and only an applied run reports. Notes that changed between
# the two measurements, or a side that was not measured, leave the failures unsplit.
calls, marks, sides = [], [], []
def measure(vault, migrations=True):
    calls.append(migrations)
    return sides.pop(0)
args = SimpleNamespace(source=None, to=None, bundle=None, apply=True, adopt=False)
for lang, notice in [('ko', '적용 완료'), ('en', 'applied')]:
    status = io.StringIO()
    def commit(*a, **kw):
        kw['before_apply']()
        assert not status.getvalue()
        return {'applied': True, 'version': 'v7.0.1'}
    def health(vault, migrations=True):
        assert bool(status.getvalue()) == migrations
        return {'error': 'timeout'} if migrations else B
    with contextlib.redirect_stderr(status), mock.patch.object(update, 'run', side_effect=commit), \
            mock.patch.object(update.display, 'preferences', return_value={'language': lang}), \
            mock.patch.object(update_health, 'measure', side_effect=health) as checks:
        done = update._run_measured(VAULT, args, progress=True)
    assert done['applied'] and done['health']['error'] == 'timeout' and checks.call_count == 2
    assert notice in status.getvalue() and 'v7.0.1' in status.getvalue()
with mock.patch.object(update_health, 'measure', side_effect=measure), \
        mock.patch.object(update_health, 'stamp', side_effect=lambda vault: marks.pop(0)), \
        mock.patch.object(update, 'run') as run:
    run.return_value = {'approval_required': True}
    rep = update._run_measured(VAULT, args)             # no ticket: this run only plans
    assert calls == [] and 'health' not in rep, (calls, rep)
    def eligible(*a, **kw):
        kw['before_apply']()
        return run.return_value
    run.side_effect = eligible
    marks[:], sides[:] = ['s'], [B]
    rep = update._run_measured(VAULT, args)             # confirmed, but the plan changed under the lock
    assert calls == [False] and 'health' not in rep and not marks, (calls, rep)
    calls.clear()
    marks[:], sides[:], run.return_value = ['s', 's'], [B, A], {'applied': True}
    rep = update._run_measured(VAULT, args)             # before without migrations, after with them
    assert calls == [False, True] and rep['health'] == update_health.compare(B, A), (calls, rep)
    marks[:], sides[:], run.return_value = ['s', 't'], [B, A], {'applied': True}
    rep = update._run_measured(VAULT, args)             # a note changed in between
    assert rep['health'] == update_health.compare({'error': update_health.MOVED}, A), rep
    assert rep['health']['unsplit'] == {'근거 절': 4, '새 검사': 1} and 'introduced' not in rep['health'], rep
    marks[:], sides[:], run.return_value = ['s', 't'], [{'error': 'old engine'}, A], {'applied': True}
    rep = update._run_measured(VAULT, args)             # the first reason is the one reported
    assert rep['health']['before'] == {'error': 'old engine'}, rep
    calls.clear()
    run.side_effect = None
    args.apply, marks[:], run.return_value = False, [], {'applied': True}
    assert 'health' not in update._run_measured(VAULT, args) and calls == []    # a report-only run never measures
# With the real stamp: the notes stay as they are, and a cited record or a validator activation
# arrives while the update runs. Neither "introduced" nor "resolved" is claimed.
args.apply = True
for arriving in (records / 'claude-1111.txt', VAULT.validators):
    def applying(*a, **k):
        k['before_apply']()
        arriving.write_text('synced from another device')
        return {'applied': True}
    with mock.patch.object(update_health, 'measure', side_effect=[B, A]), \
            mock.patch.object(update, 'run', side_effect=applying):
        h = update._run_measured(VAULT, args)['health']
    assert h['before'] == {'error': update_health.MOVED} and h['unsplit'] == {'근거 절': 4, '새 검사': 1}, h
    assert 'introduced' not in h and 'resolved' not in h and 'preexisting' not in h, h
    arriving.unlink()
def apply_without_edits(*a, **kw):
    kw['before_apply']()
    return {'applied': True}
with mock.patch.object(update_health, 'measure', side_effect=[B, A]), \
        mock.patch.object(update, 'run', side_effect=apply_without_edits):
    assert 'introduced' in update._run_measured(VAULT, args)['health']      # nothing arrived: split as usual
# A device setting that cannot be read does not stop the update. The stamp cannot say that the two
# checks saw the same thing, so the update is applied and its failures are left unsplit.
config = roots.config_path(VAULT)
config.parent.mkdir(exist_ok=True)
config.write_text('{not json', encoding='utf-8')
assert update_health.stamp(VAULT) != update_health.stamp(VAULT)
with mock.patch.object(update_health, 'measure', side_effect=[B, A]), \
        mock.patch.object(update, 'run', side_effect=apply_without_edits) as ran:
    h = update._run_measured(VAULT, args)['health']
assert ran.called and h['before'] == {'error': update_health.MOVED}, h
assert h['unsplit'] == {'근거 절': 4, '새 검사': 1} and 'introduced' not in h, h
config.unlink()
update.withdraw(VAULT)

# The engine that measures is the one installed in the vault being updated, not the one running the
# update: an update run from another checkout replaces the vault's engine, not its own.
def engine_files(home, health):
    (home / 'osk').mkdir(parents=True, exist_ok=True)
    (home / 'osk/__init__.py').write_text('')
    (home / 'osk/cli.py').write_text(
        'import json, sys\n'
        f'health = json.loads({json.dumps(health)!r})\n'
        'if isinstance(health, dict):\n'
        '    health["argv"] = sys.argv[1:]\n'
        'sys.stdout.buffer.write(json.dumps(health).encode())\n', encoding='utf-8')
OTHER = Vault.open(VAULT.root.parent / 'other')
assert 'No engine is installed' in update_health.measure(OTHER)['error']
installed = OTHER.root / '_governance/_engine'
engine_files(installed, {'verdict': 'FAIL', 'failures': {'가': ['a: x']}, 'migrations': {'이행': 2}})
seen = update_health.measure(OTHER)
assert seen['failures'] == {'가': ['a: x']} and seen['argv'] == ['doctor', '--health', 'full'], seen
assert update_health.measure(OTHER, migrations=False)['argv'] == ['doctor', '--health', 'checks']
from osk import health_keys
english = {'Node contract': ['n: Missing required field: summary']}
engine_files(installed, health_keys.wire({'verdict': 'FAIL', 'failures': english, 'migrations': {}}))
assert update_health.measure(OTHER)['failures'] == english
# What another version's engine prints is checked before it is compared.
for bad in ({'verdict': 'FAIL', 'failures': {'가': ['a']}, 'migrations': {'이행': 'PermissionError: x'}},
            {'verdict': 'FAIL', 'failures': {}, 'failures_en': {'x': 'bad'}, 'migrations': {}},
            {'verdict': 'FAIL', 'failures': {'가': 'a'}, 'failures_en': {}, 'migrations': {}},
            {'verdict': 'FAIL', 'failures': {'가': 'a'}, 'migrations': {}},
            {'verdict': 'FAIL', 'failures': {}}, ['not', 'a', 'report']):
    engine_files(installed, bad)
    assert update_health.measure(OTHER) == {'error': 'Unexpected check output format'}, bad
# An engine from before this check answers with its usage; the last line is the reason.
(installed / 'osk/cli.py').write_text(
    'import sys\nsys.exit("usage: osk ...\\nosk: error: unrecognized arguments: --health full")\n')
assert update_health.measure(OTHER) == {'error': 'osk: error: unrecognized arguments: --health full'}

# End to end. This updater's engine is the repository's; the vault's engine comes from the release.
OLD = {'verdict': 'FAIL', 'failures': {'가': ['old: x', 'both: y']}, 'migrations': {}}
NEW = {'verdict': 'FAIL', 'failures': {'가': ['both: y', 'new: z']}, 'migrations': {'이행': 2}}
bundle = VAULT.root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
(bundle / '_governance/_engine/scripts/publish-manifest.txt').write_text(
    'MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('v1')
def release(version, health):
    engine_files(bundle / '_governance/_engine', health)
    files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
             for p in bundle.rglob('*') if p.is_file() and p.name != 'release.json'}
    (bundle / 'release.json').write_text(json.dumps({'version': version, 'files': files}))
def command():
    out, code = io.StringIO(), 0
    with contextlib.redirect_stdout(out), mock.patch('builtins.input', side_effect=AssertionError('prompt')), \
            mock.patch.object(doctor, 'vault', side_effect=AssertionError('usage check without consent')), \
            mock.patch.object(doctor, 'report', side_effect=AssertionError('connection check without consent')):
        try:
            update.main(['--from', str(bundle), '--apply'])
        except SystemExit as e:
            code = e.code
    return code, json.loads(out.getvalue())
# First install: the vault has no engine yet, so there is no "before" and nothing is split.
release('v9.51.0', OLD)
code, rep = command()
assert code == 2 and rep['approval_required'] and 'health' not in rep and 'post_update' not in rep, rep
code, rep = command()
assert not code and rep['applied'] and 'post_update' not in rep, rep
assert rep['engine_rev'] == epoch.measure_at(VAULT.root / '_governance/_engine') != epoch.UNKNOWN
h = rep['health']
assert 'No engine is installed' in h['before']['error'] and h['unsplit'] == {'가': 2}, h
assert h['after'] == {'verdict': 'FAIL', 'failures': 2} and 'introduced' not in h, h
# Next version: "before" is what the installed engine saw, "after" what the new one sees.
release('v9.52.0', NEW)
code, rep = command()
assert code == 2 and 'post_update' not in rep, rep
code, rep = command()
assert not code and rep['applied'], rep
assert rep['post_update']['offer_usage_check'] is True and '?' in rep['post_update']['question'], rep
h = rep['health']
assert set(h) == {'before', 'after', 'introduced', 'preexisting', 'resolved', 'migrations', 'instruction'}, h
assert h['before'] == {'verdict': 'FAIL', 'failures': 2} and h['after'] == {'verdict': 'FAIL', 'failures': 2}, h
assert h['introduced'] == {'가': {'count': 1, 'examples': ['new: z']}} and h['preexisting'] == {'가': 1}, h
assert h['resolved'] == 1 and h['migrations'] == {'이행': 2}, h
# Reapplying the same version records no new usage-check invitation.
assert command()[0] == 2
code, rep = command()
assert not code and rep['applied'] and rep['current'] == rep['version'] and 'post_update' not in rep, rep
"""
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


    def test_only_the_applied_engines_clean_unchanged_evidence_can_lift_a_block(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import json
from types import SimpleNamespace
from unittest import mock
from osk import cli, core, doctor, epoch, update, update_health, worker_preflight as wp
from osk.vault import Vault
vault = Vault.open()
output = '.osk/run/one'
log = vault.root / output / 'stdout.txt'
log.parent.mkdir(parents=True)
original = b'{"type":"result"}\n'
log.write_bytes(original)
entry = wp.record_containment_breach(vault, 'claude', 'v1', ['old'], 'blocked', output, evidence=core.sha256_bytes(original))
status = wp.containment_path(vault)
recorded = status.read_bytes()
row = {'harness': 'claude', 'basis': 'clean', 'output': output, 'at': entry['at'], 'evidence': entry['evidence']}
assert 'containment' not in doctor.health(vault, cli.published_tools, migrations=False)
health = doctor.health(vault, cli.published_tools)
actual, = health['containment']
assert row.items() <= actual.items(), actual
assert status.read_bytes() == recorded

# Health from an installed engine crosses a process boundary. Even a seemingly clean verdict
# from a failing process, or one without an unambiguous identity, must never authorize a write.
engine = vault.root / '_governance/_engine'
(engine / 'osk').mkdir(parents=True)
rules = engine / 'osk/rules.py'
rules.write_text('version = 1')
with mock.patch.object(epoch, 'ENGINE_ROOT', engine):
    installed = epoch.on_disk()
assert installed != epoch.loaded()  # the updater can run from a separate checkout
old = {'verdict': 'PASS', 'failures': {}, 'migrations': {}}
def measure(payload, code=0):
    proc = SimpleNamespace(returncode=code, stdout=json.dumps(payload).encode())
    with mock.patch.object(update_health.subprocess, 'run', return_value=proc):
        return update_health.measure(vault)
clean = {**old, 'containment': [row], 'containment_epoch': installed}
assert measure(old) == old and measure(clean) == clean
assert 'error' in measure(clean, 1)
for bad in (None, {}, [None], [row, row], [{**row, 'at': True}], [{**row, 'at': None}],
            [{**row, 'basis': 'unknown'}], [{**row, 'harness': []}], [{**row, 'evidence': 'sha256:bad'}],
            [{**row, 'evidence': None}], [{**row, 'output': ''}], [{**row, 'output': 3}]):
    assert 'error' in measure({**old, 'containment': bad}), bad
seen = update_health.compare(old, clean)
assert seen['containment'] == [row] and 'containment_cleared' not in seen and 'doctor --repair' in seen['instruction']
assert 'containment' not in update_health.compare(clean, old)  # no carry-over from the old engine

args = SimpleNamespace(source=None, to=None, bundle=None, apply=True, adopt=False)
def applied(before, after, accepted=True, revision=installed):
    def eligible(*a, **kw):
        kw['before_apply']()
        return {'applied': accepted, 'engine_rev': revision}
    with mock.patch.object(update, 'run', side_effect=eligible), \
            mock.patch.object(update_health, 'measure', side_effect=[before, after]):
        return update._run_measured(vault, args)
assert 'health' not in applied(clean, clean, accepted=False)
assert 'error' in applied(clean, {'error': 'not measured'})['health']
assert 'containment' not in applied(clean, old)['health']
for basis in ('legacy', 'changed', 'missing', 'breach'):
    block = {**row, 'basis': basis}
    after = {**old, 'containment': [block], 'failures': {'test': ['violation']}}
    h = applied({'error': 'old engine'}, measure(after))['health']
    assert h['unsplit'] == {'test': 1} and h['instruction'].startswith(update_health.UNSPLIT), h
    assert h['containment'] == [block] and h['containment_cleared'] == [] and basis in h['instruction'], h
assert status.read_bytes() == recorded

# Swap the engine after the child reports clean but before the device lock is granted.
from contextlib import contextmanager
lock = core.device_lock
@contextmanager
def sync_between_checks(v):
    with lock(v):
        rules.write_text('version = 2')
        yield
with mock.patch.object(core, 'device_lock', sync_between_checks):
    assert applied(old, clean)['health']['containment_cleared'] == []
assert status.read_bytes() == recorded
rules.unlink()
assert applied(old, clean)['health']['containment_cleared'] == []
rules.write_text('version = 1')
assert health['containment_epoch'] == epoch.loaded()
assert applied(old, clean, revision='b' * 12)['health']['containment_cleared'] == []
for reported in ({}, {'containment_epoch': epoch.UNKNOWN}, {'containment_epoch': 'a' * 12}):
    assert applied(old, {**old, **reported, 'containment': [row]})['health']['containment_cleared'] == []
assert status.read_bytes() == recorded

# Same time and identical bytes at a different path are insufficient. So are different bytes
# in the same location, or a new record written between the post-update audit and the lock.
for other in ({**entry, 'at': entry['at'] + 1}, {**entry, 'output': '.osk/run/two'}):
    copy = vault.root / other['output'] / 'stdout.txt'
    copy.parent.mkdir(exist_ok=True)
    copy.write_bytes(original)
    status.write_text(json.dumps({'claude': other}))
    assert applied(old, clean)['health']['containment_cleared'] == []
    assert wp.containment_breach(vault, 'claude') == other
status.write_bytes(recorded)
log.write_bytes(original + b'changed')
h = applied(old, clean)['health']
assert h['containment_cleared'] == [] and 'doctor --vault' in h['instruction'], h
log.write_bytes(original)
with mock.patch.object(wp, 'clear_containment_breach', side_effect=OSError('read only')):
    report = applied(old, clean)
assert report['applied'] and report['health']['containment_cleared'] == []
assert status.read_bytes() == recorded

held = wp.record_containment_breach(vault, 'antigravity', 'v1', ['other'], 'still blocked')
mixed = {**clean, 'containment': [row, {'harness': 'antigravity', 'at': held['at'], 'basis': 'legacy',
                                      'evidence': None, 'output': None}]}
h = applied({'error': 'before unavailable'}, measure(mixed))['health']
assert h['containment'] == mixed['containment'] and h['containment_cleared'] == ['claude'], h
assert 'Background review unblocked' in h['instruction'] and 'antigravity(legacy)' in h['instruction'], h
assert update_health.CLEAR not in h['instruction'] and json.loads(status.read_bytes()) == {'antigravity': held}
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_governance_protection_is_part_of_the_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import json
from unittest import mock
from osk import approvals, core, update, daemon_control, update_plan, update_source, update_state, update_txn, approval_acts, region_tree
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
bundle = root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
(bundle / '_governance/_engine/scripts/publish-manifest.txt').write_text(
    'MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('v1')
files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
         for p in bundle.rglob('*') if p.is_file()}
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.0', 'files': files}))
for rel in files:                      # a fresh clone: same bytes, no baseline yet
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes((bundle / rel).read_bytes())
def run():
    rep = update.run(VAULT, source='bundle', bundle=str(bundle), apply=True)
    return update.run(VAULT, source='bundle', bundle=str(bundle), apply=True) \
        if rep.get('approval_required') else rep
# An install that an older engine already baselined (no protect step) gets
# protected by rerunning the same release: nothing to write but the protect row.
real_review = update._governance_review
def older_engine(*a):
    out = real_review(*a)
    out.pop('protect', None)
    return out
with mock.patch.object(update, '_governance_review', side_effect=older_engine):
    rep = run()
assert rep['applied'] and rep['governance_protected'] is None, rep
assert approvals.state(VAULT, '_governance') == 'unprotected'
real = approval_acts.protect
def fail_after_protect(*a, **kw):
    real(*a, **kw)
    raise OSError('injected failure after protect')
with mock.patch.object(approval_acts, 'protect', side_effect=fail_after_protect):
    try: run()
    except update_state.UpdateError as e: assert 'rolled back' in str(e), e
    else: raise AssertionError('expected rollback')
assert not approvals.ledger_path(VAULT).exists() and approvals.state(VAULT, '_governance') == 'unprotected'
assert update_state.current_version(VAULT) == 'v9.41.0'
rep = run()
assert rep['governance_protected'] == 'established' and rep['applied_files'] == 0, rep
assert approvals.state(VAULT, '_governance') == 'clean'
# A later update of a protected region is acceptance, not a second protect.
(bundle / '_governance/Policy.md').write_text('v2')
files['_governance/Policy.md'] = core.sha256_file(bundle / '_governance/Policy.md')
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.1', 'files': files}))
rep = run()
assert rep['governance_accepted'] and rep['governance_protected'] is None, rep
assert [r['kind'] for r in approvals.records(VAULT)] == ['protect', 'approve']
# A region the user released is not re-protected by an update.
approval_acts.unprotect(VAULT, '_governance')
(bundle / '_governance/Policy.md').write_text('v3')
files['_governance/Policy.md'] = core.sha256_file(bundle / '_governance/Policy.md')
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.2', 'files': files}))
rep = run()
assert rep['governance_protected'] == 'released', rep
assert approvals.state(VAULT, '_governance') == 'unprotected'
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

if __name__ == '__main__':
    unittest.main()
