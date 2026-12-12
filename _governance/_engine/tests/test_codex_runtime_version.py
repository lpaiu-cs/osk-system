"""Runtime version evidence must beat stale transcript creation and PATH metadata."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from osk import doctor, harness, native_cli
from osk.harness import runs


CURRENT = "0.174.0-alpha.17"


class CodexRuntimeVersionTests(unittest.TestCase):
    def test_background_worker_does_not_probe_or_record_runtime(self):
        with mock.patch.dict(os.environ, {"OSK_GROWTH_WORKER": "1"}, clear=True), \
                mock.patch.object(runs, "_runtime_version", side_effect=AssertionError("worker must not probe")):
            self.assertFalse(runs.record_run(None, "codex", "input", "thread"))

    def test_codex_hook_records_trimmed_runtime_version(self):
        state = {"runs": {}}

        def update(vault, change):
            change(state)
            return True

        with mock.patch.dict(os.environ, {"CODEX_VERSION": f"  {CURRENT}  "}, clear=True), \
                mock.patch.object(runs, "_update", side_effect=update), \
                mock.patch.object(native_cli, "runtime_codex") as desktop:
            self.assertTrue(runs.record_run(None, "codex", "input", "thread"))
        self.assertEqual(state["runs"]["codex/input"].get("version"), CURRENT)
        desktop.assert_not_called()

    def test_codex_uses_managed_runtime_when_environment_is_absent(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(native_cli, "runtime_codex", return_value=CURRENT) as desktop:
            self.assertEqual(runs._runtime_version("codex"), CURRENT)
        desktop.assert_called_once_with()

    def test_blank_runtime_is_not_recorded_without_a_managed_binary(self):
        with mock.patch.dict(os.environ, {"CODEX_VERSION": "  "}, clear=True), \
                mock.patch.object(native_cli, "runtime_codex", return_value=None):
            self.assertIsNone(runs._runtime_version("codex"))

    def test_antigravity_normalization_and_other_hosts_are_unchanged(self):
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_LS_VERSION": " hub-2.99.0 "}, clear=True), \
                mock.patch.object(native_cli, "runtime_codex") as desktop:
            self.assertEqual(runs._runtime_version("antigravity"), "2.99.0")
            self.assertIsNone(runs._runtime_version("claude"))
        desktop.assert_not_called()

    def report(self, records, transcript="0.162.0-alpha.2", name="codex", executable="/old/codex"):
        adapter = harness.get(name)
        cli = subprocess.CompletedProcess(["codex", "--version"], 0, "codex-cli 0.154.0\n", "")
        with mock.patch.object(doctor.conversation_capture, "recent_transcript",
                               return_value=Path("old.jsonl") if transcript else None) as recent, \
                mock.patch.object(adapter, "transcript_version", return_value=transcript), \
                mock.patch.object(doctor.subprocess, "run", return_value=cli) as process:
            result = doctor._version(None, adapter, executable, records)
        return result, recent, process

    def test_newest_hook_wins_over_stale_start_transcript_and_path(self):
        result, recent, process = self.report({
            "start": {"at": 10, "version": "0.162.0-alpha.2"},
            "input": {"at": 30, "version": CURRENT},
            "stop": {"at": 20, "version": "0.173.0-alpha.4.1"},
        })
        self.assertEqual(result["level"], "ok")
        self.assertIn(f"최근 훅 실행 {CURRENT}", result["detail"])
        recent.assert_not_called()
        process.assert_not_called()

    def test_invalid_and_blank_records_do_not_hide_valid_runtime(self):
        result, _, _ = self.report({
            "start": {"at": 10, "version": CURRENT},
            "input": {"at": 40, "version": "not-a-version"},
            "stop": {"at": 50, "version": "  "},
        })
        self.assertIn(f"최근 훅 실행 {CURRENT}", result["detail"])

    def test_bad_timestamps_do_not_override_newer_valid_evidence(self):
        result, _, _ = self.report({
            "start": {"at": float("nan"), "version": "0.162.0-alpha.2"},
            "input": {"at": 30, "version": CURRENT},
            "stop": {"at": "later", "version": "0.173.0-alpha.4.1"},
        })
        self.assertIn(f"최근 훅 실행 {CURRENT}", result["detail"])

    def test_transcript_remains_fallback_without_runtime_record(self):
        result, recent, process = self.report({})
        self.assertIn("최근 대화 0.162.0-alpha.2", result["detail"])
        recent.assert_called_once()
        process.assert_not_called()

    def test_invalid_runtime_without_fallback_is_not_reported_as_valid(self):
        result, _, process = self.report({"input": {"at": 30, "version": "not-a-version"}},
                                         transcript=None, executable=None)
        self.assertEqual(result["level"], "info")
        self.assertNotIn("not-a-version", result["detail"])
        process.assert_not_called()

    def test_oversized_timestamp_does_not_crash_or_hide_valid_runtime(self):
        result, _, _ = self.report({
            "start": {"at": 10 ** 1000, "version": "0.162.0-alpha.2"},
            "input": {"at": 30, "version": CURRENT},
        })
        self.assertIn(f"최근 훅 실행 {CURRENT}", result["detail"])

    def test_path_remains_fallback_without_runtime_or_transcript(self):
        result, _, process = self.report({}, transcript=None)
        self.assertIn("PATH CLI 0.154.0", result["detail"])
        process.assert_called_once()

    def test_genuinely_newer_runtime_still_warns(self):
        result, _, _ = self.report({"input": {"at": 30, "version": "0.175.0"}})
        self.assertEqual(result["level"], "warn")
        self.assertIn("0.175.0", result["detail"])

    def test_other_harness_retains_transcript_precedence(self):
        result, recent, _ = self.report({"start": {"at": 30, "version": "2.1.1"}},
                                       transcript="2.1.999", name="claude")
        self.assertIn("최근 대화 2.1.999", result["detail"])
        recent.assert_called_once()

    def test_verified_baseline_has_owner_report_provenance(self):
        self.assertEqual(harness.get("codex").verified, CURRENT)


if __name__ == "__main__":
    unittest.main()
