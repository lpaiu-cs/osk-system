"""Exercise the actual growth, distillation, recheck and ACK paths on a small profile."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osk import (contract, core, distillation, graph, growth, growth_ledger, growth_plan,
                 growth_reviews, person_review, person_synthesis, raw, rechecks, validate, write)
from osk.vault import Vault


class Synthesis(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.v = v = Vault.open(Path(home.name) / "test")
        validate.make_mini_vault(v, v.root)
        self.space = f"{v.person}/{person_review.PROFILE}"
        folder = v.root / self.space
        folder.mkdir()
        sample = (v.root / "00_Scope/W1/W1.md").read_text("utf8").split("# W1")[0]
        (folder / "사용자상.md").write_text(sample.replace("zzzz-w1ix", "zzzz-p001")
                                           + "# 사용자상\n\n[[사용자상-law]]\n", "utf8")
        self.law = person_review.law_path(v)
        self.law.write_text(sample.replace("zzzz-w1ix", "zzzz-p002")
                            + "# 사용자상-law\n\n" + person_review.DECLARATION, "utf8")
        self.sources = []
        for name in ("First trip", "Later trip"):
            n = write.create_node(v, name, name, "Stayed by the station.", "gpt-6", space=self.space)
            self.sources.append({"ref": n["id"], "hash": n["new_hash"]})
        self.job, = self.pending()
        self.key = self.job["key"] + ":access"
        self.spec = {"key": self.key, "sources": self.sources}
        self.args = dict(title="Stay nearby", summary="Possible reason", drafter="gpt-6",
                         body="They may want a short walk to transit.", space=self.space)

    def pending(self):
        return person_synthesis.pending(self.v, graph.Index(self.v), growth_ledger.ledger_records(self.v))

    def plan(self, job):
        plan = {"person_jobs": [job]}
        growth_plan.select_work(plan, 3, growth_ledger.ledger_records(self.v))
        r = core.ledger_append(growth_ledger.ledger_path(self.v), {"kind": "plan", **growth._ledger_plan(plan)})
        return dict(plan, manifest=r["rid"])

    def ack(self, plan, outcome, *keys):
        entry = {"key": plan["person_jobs"][0]["key"], "outcome": outcome, "reason": "Reviewed both."}
        if keys:
            entry["targets"] = [{"key": k} for k in keys]
        packet = {"osk_reviews": {"manifest": plan["manifest"], "domain": [], "scope": [], "person": [entry]}}
        output = self.v.root / "reply.txt"
        output.write_text(json.dumps(packet), "utf8")
        return growth_reviews.apply_final_reviews(self.v, output, plan)

    def test_isolation_and_closure(self):
        mixed = {"scope_jobs": [{"key": "scope"}], "person_jobs": [self.job]}
        self.assertFalse(person_review.job_key(self.v, mixed))
        growth_plan.select_work(mixed, 3, [])
        self.assertFalse(mixed["person_jobs"])
        plan = self.plan(self.job)
        prompt = growth.prompt(self.v, plan)
        self.assertIn(person_synthesis.ROLE, prompt)
        self.assertNotIn("snapshot", prompt)
        self.assertNotIn("Stayed by", prompt)
        self.assertTrue(self.ack(plan, "preserved", self.key)["errors"])
        self.assertFalse(self.ack(plan, "deferred")["errors"])
        job, = self.pending()
        self.assertEqual(job["key"], self.job["key"])
        self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
        self.assertFalse(self.pending())

    def test_profile_organization_is_a_separate_job_on_the_shared_queue(self):
        from osk import growth_status, organization
        v = self.v
        self.assertLess(person_review.guidance(v).index("independent claims"),
                        person_review.guidance(v).index("search_person"))
        note = v.root / self.space / "First trip.md"
        with note.open("a", encoding="utf8") as f:
            f.write("\n# Observations\n\n" + "".join(
                f"- 2026-08-01 · `external` — Train {n}\n" for n in range(12)))
        profile = organization.plan(v, self.space)
        self.assertEqual(profile["scope"], self.space)
        self.assertTrue(any(j["key"] == profile["key"] for j in growth_plan.plan(v, 20)["organization_jobs"]))
        status = growth_status._organization(v, graph.Index(v))
        self.assertIn(self.space, [r["scope"] for r in status["items"]])
        normal = {"key": "organization:ordinary"}
        for jobs in ([normal, profile], [profile, normal]):
            mixed = {"organization_jobs": jobs, "person_jobs": [self.job]}
            self.assertFalse(person_review.job_key(v, mixed))
            growth_plan.select_work(mixed, 3, [])
            self.assertEqual(mixed["organization_jobs"], jobs[:1])
            self.assertEqual(mixed["queued_not_selected"]["organization_jobs"], 1)
            self.assertEqual(person_review.job_key(v, mixed), profile["key"] if jobs[0] is profile else "")
        mixed = {"scope_jobs": [{"key": "conversation", "pending_refs": ["ref"]}],
                 "organization_jobs": [profile]}
        growth_plan.select_work(mixed, 3, [])
        self.assertFalse(mixed["organization_jobs"])
        self.assertEqual(person_review.job_key(v, mixed), "conversation")
        plan = {"organization_jobs": [profile]}
        growth_plan.select_work(plan, 2, [])
        prompt = growth.prompt(v, plan)
        self.assertIn("search_person", prompt)
        self.assertIn("read_cited(node=", prompt)
        self.assertNotIn(person_synthesis.ROLE, prompt)
        self.assertNotIn("Read the conversation once", prompt)
        self.law.write_text(self.law.read_text("utf8").replace(person_review.DECLARATION, "Disabled"), "utf8")
        self.assertFalse(person_review.job_key(v, plan))
        self.assertNotIn("First trip", growth.prompt(v, plan))
        self.assertNotIn(self.space, [j["scope"] for j in organization.pending(v, limit=20)])
        with self.assertRaises(ValueError):
            organization.plan(v, self.space)

    def test_stopped_profile_is_not_launched_or_acknowledged(self):
        active = self.law.read_text("utf8")
        original = person_review.job_key

        def stop(vault, plan):
            self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
            return original(vault, plan)

        with patch.object(person_review, "job_key", stop), patch.object(growth, "prompt", wraps=growth.prompt) as prompt, \
                patch.object(growth, "_launch", side_effect=AssertionError("inactive profile")) as launch:
            result = growth.run(self.v, [sys.executable, "-c", "pass"], limit=1,
                                queues=["person_jobs"], capture=False, invocation="user_request")
            self.assertEqual(result["state"], "skipped")
            prompt.assert_not_called()
            launch.assert_not_called()
        self.assertNotIn("First trip", growth.prompt(self.v, {"person_jobs": [self.job]}))
        self.law.write_text(active, "utf8")
        self.assertEqual(self.pending()[0]["key"], self.job["key"])

        build = growth.prompt
        def stop_after_prompt(*args, **kwargs):
            text = build(*args, **kwargs)
            self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
            return text

        with patch.object(growth, "prompt", stop_after_prompt), patch.object(growth, "_launch") as launch:
            result = growth.run(self.v, [sys.executable, "-c", "pass"], limit=1,
                                queues=["person_jobs"], capture=False, invocation="user_request")
            self.assertEqual(result["state"], "skipped")
            launch.assert_not_called()

    def test_stopped_profile_is_excluded_before_claim_diffs(self):
        v = self.v
        distillation.create_node(v, self.spec, **self.args)
        write.create_node(v, "Work source", "Work", "Local workflow.", "agent", space="00_Scope/W1")
        write.create_node(v, "Work result", "Work", "Use the workflow.", "agent", space="00_Scope/W1",
                          edges={"derived-from": "Work source"})
        for args in (["init"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@example.com",
                                              "commit", "-m", "baseline"]):
            subprocess.run(["git", *args], cwd=v.root, check=True, capture_output=True)
        write.update_node(v, "First trip", old_text="by the station", new_text="at a private address")
        write.update_node(v, "Work source", old_text="Local", new_text="Shared")
        active = self.law.read_text("utf8")
        self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
        plan = growth_plan.plan(v, 10)
        self.assertEqual([j["target_title"] for j in plan["recheck_claim_jobs"]], ["Work source"])
        self.assertNotIn("private address", growth.prompt(v, plan))
        self.assertFalse(plan["recheck_jobs"])
        self.law.write_text(active, "utf8")
        jobs = growth_plan.pick_recheck_claims(v, graph.Index(v), 10)
        self.assertEqual({j["target_title"] for j in jobs}, {"Work source", "First trip"})
        self.assertIn("private address", str(jobs))
        selected = {"recheck_claim_jobs": jobs}
        self.assertIn("private address", growth.prompt(v, selected))
        self.law.write_text(active.replace(person_review.DECLARATION, "Stopped"), "utf8")
        self.assertNotIn("private address", growth.prompt(v, selected))
        self.assertEqual(len(rechecks.claim_candidates(v, graph.Index(v))[0]), 2)  # Manual inspection.

    def test_profile_sources_and_recheck(self):
        v = self.v
        plan = self.plan(self.job)
        first = distillation.create_node(v, self.spec, **self.args)
        self.assertEqual(first["distillation"]["status"], "complete", first)
        self.assertTrue(distillation.create_node(v, self.spec, **self.args)["resumed"])
        retry, = self.pending()
        self.assertEqual(retry["previous_distillations"][0]["status"], "complete")
        result = self.ack(plan, "preserved", self.key)
        self.assertFalse(result["errors"], result)
        self.assertFalse(self.pending())
        self.assertFalse(growth_reviews.needs_review(v, plan, growth_ledger.ledger_records(v), graph.Index(v)))
        target = contract.parse(v.root / first["path"])
        self.assertEqual(len(target.meta["derived-from"]), 2)
        rechecks.ensure_baseline(v)
        write.update_node(v, "First trip", old_text="by the station", new_text="near the airport")
        changed, = self.pending()
        self.assertEqual([a["title"] for a in changed["changes"]], ["First trip"])
        self.assertIn(target.id, str(rechecks.classify(v)))
        self.assertEqual(distillation.status(v, self.key)["status"], "pending")
        update = {"key": changed["key"] + ":change", "sources": [
            {"ref": self.sources[0]["ref"], "hash": core.sha256_file(v.root / self.space / "First trip.md")}]}
        revised = distillation.update_node(v, update, name=target.path.stem,
                                           old_text="a short walk to transit", new_text="easy connections")
        self.assertEqual(revised["distillation"]["status"], "complete", revised)
        self.assertFalse(self.ack(self.plan(changed), "preserved", update["key"])["errors"])
        self.assertFalse(self.pending())

    def test_citation_between_synthesis_and_ack(self):
        plan = self.plan(self.job)
        saved = distillation.create_node(self.v, self.spec, **self.args)
        refs = raw.append_rounds(self.v, "repo/trip", "claude-trip" + "4" * 24,
                                 [("Next trip?", "At the same hotel.")])["round_refs"]
        spec = dict(key="other-visit", sources=refs, covered_by=self.args["body"])
        distillation.record_covered(self.v, spec, saved["id"])
        self.assertEqual(core.sha256_file(self.v.root / saved["path"]), saved["new_hash"])
        self.assertFalse(self.ack(plan, "preserved", self.key)["errors"])
        job, = self.pending()
        change, = job["changes"]
        self.assertEqual((change["id"], change["latest_citation"]), (saved["id"], refs[0]))
        self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
        self.assertFalse(self.pending())

    def test_external_edit_between_synthesis_and_ack(self):
        plan = self.plan(self.job)
        saved = distillation.create_node(self.v, self.spec, **self.args)
        node = contract.parse(self.v.root / saved["path"])
        write.update_node(self.v, saved["id"], body=node.body + "\n\nMy colleague booked it.",
                          expect_hash=saved["new_hash"])
        self.assertFalse(self.ack(plan, "preserved", self.key)["errors"])
        job, = self.pending()
        self.assertEqual([c["id"] for c in job["changes"]], [saved["id"]])

    def test_more_evidence_without_a_rewrite(self):
        v = self.v
        self.assertFalse(self.ack(self.plan(self.job), "no_value")["errors"])
        original = self.sources[0]
        refs = raw.append_rounds(v, "repo/trip", "claude-trip" + "4" * 24,
                                 [("Next trip?", "At the same hotel.")])["round_refs"]
        for attempt in ("one", "two"):
            spec = dict(key=attempt, sources=refs, covered_by="Stayed by the station.")
            receipt = distillation.record_covered(v, spec, "First trip")
            self.assertEqual(receipt["distillation"]["status"], "complete")
            self.assertEqual(core.sha256_file(v.root / self.space / "First trip.md"), original["hash"])
            if attempt == "one":
                job, = self.pending()
                change, = job["changes"]
                self.assertEqual(change["latest_citation"], refs[0])
                self.assertEqual(change["change"], "additional citation")
                self.assertFalse(self.ack(self.plan(job), "no_value")["errors"])
            self.assertFalse(self.pending())

    def test_checkpoint_and_explicit_revisit(self):
        plan = self.plan(self.job)
        entry = {"key": self.job["key"], "outcome": "no_value", "reason": "No new pattern."}
        packet = {"osk_reviews": {"manifest": plan["manifest"], "scope": [], "domain": [], "person": [entry]}}
        self.assertTrue(growth_reviews.checkpoint(self.v, packet)["ok"])
        self.assertFalse(self.pending())
        rows = growth_ledger.ledger_records(self.v)
        job, = person_synthesis.pending(self.v, graph.Index(self.v), rows, requested=True)
        self.assertNotEqual(job["key"], self.job["key"])
        self.assertTrue(all(c["change"] == "revisit" for c in job["changes"]))
        self.assertEqual(person_synthesis.status(rows, job["key"])["status"], "pending")

    def test_view_hash_selects_a_source_but_cannot_replace_it(self):
        v = self.v
        view = "view:" + self.sources[0]["hash"]
        with self.assertRaises(write.WriteError):
            write.update_node(v, "First trip", body="No longer true.", expect_hash=view)
        spec = dict(self.spec, sources=[dict(self.sources[0], hash=view), self.sources[1]])
        result = distillation.create_node(v, spec, **self.args)
        self.assertEqual(result["distillation"]["status"], "complete")
        proof = distillation.status(v, self.key)
        self.assertEqual([s["hash"] for s in proof["sources"]], [s["hash"] for s in self.sources])
        self.assertTrue(distillation.create_node(v, spec, **self.args)["resumed"])

    def test_source_boundary(self):
        for spec, space in [(self.spec, "00_Scope/W1"), (dict(self.spec, key="ordinary"), self.space),
                            (dict(self.spec, sources=[self.sources[0]["ref"]]), self.space),
                            (dict(self.spec, sources=[dict(self.sources[0], hash="wrong")]), self.space)]:
            with self.assertRaises(write.WriteError):
                distillation.create_node(self.v, spec, **dict(self.args, space=space))
        self.law.write_text(self.law.read_text("utf8").replace(person_review.DECLARATION, "Off"), "utf8")
        self.assertFalse(self.pending())
        with self.assertRaises(write.WriteError):
            distillation.create_node(self.v, self.spec, **self.args)


if __name__ == "__main__":
    unittest.main()
