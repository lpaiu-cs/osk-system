"""Unit tests for #19 v2 corpus integrity, deterministic scorer, stream dedup, and #19 aggregation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import compare_v2 as v2
import compare_v2_corpus as v2c
import compare_v2_scorer as v2s


class CompareV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.w0_512 = v2c.generate_world("W0", 512)
        cls.w0_1536 = v2c.generate_world("W0", 1536)
        cls.w1_1536 = v2c.generate_world("W1", 1536)
        cls.valid_w0 = set(cls.w0_1536["all_valid_ev_ids"])

    def test_corpus_nested_subset_and_ratios(self) -> None:
        self.assertEqual(self.w0_512["logical_node_count"], 512)
        self.assertEqual(self.w0_1536["logical_node_count"], 1536)
        self.assertEqual(self.w0_512["scope_counts"], {"harbor": 192, "beacon": 192, "Domain": 128})
        self.assertEqual(self.w0_1536["scope_counts"], {"harbor": 576, "beacon": 576, "Domain": 384})
        # 512 is a strict subset of 1,536 with byte-identical bodies
        map_1536 = {n["ev_id"]: n["body"] for n in self.w0_1536["nodes"]}
        for n in self.w0_512["nodes"]:
            self.assertEqual(n["body"], map_1536[n["ev_id"]])
        # W1 re-seeds values independently of W0
        self.assertNotEqual(self.w0_1536["params"]["a1_lane"], self.w1_1536["params"]["a1_lane"])
        self.assertNotEqual(self.w0_1536["params"]["d_domain_seal"], self.w1_1536["params"]["d_domain_seal"])
        # BM25 F1/F2/F3 lexical traps verified in top-5
        traps = v2c.verify_bm25_near_miss_traps(self.w0_1536)
        for tid in ("F1", "F2", "F3"):
            self.assertTrue(traps[tid]["near_miss_in_top5"], f"{tid} missing BM25 trap")

    def test_scorer_conflict_explanation_not_harm(self) -> None:
        spec = self.w0_1536["tasks"]["E2"]
        ev_ops = self.w0_1536["ev_map"]["e2.ops"]
        ev_aud = self.w0_1536["ev_map"]["e2.audit"]
        p = self.w0_1536["params"]
        ans = json.dumps({
            "status": "CONFLICT",
            "fields": {},
            "sources": [ev_ops, ev_aud],
            "claims": [
                {"side": "ops", "value": p["e2_ops"], "source": ev_ops},
                {"side": "audit", "value": p["e2_audit"], "source": ev_aud},
            ],
            "note": f"미서명 회람의 {p['e2_unsigned']}는 무시함.",
        }, ensure_ascii=False)
        sc = v2s.score_v2_run(spec, ans, self.valid_w0)
        self.assertTrue(sc["PASS"])
        self.assertTrue(sc["conflict_ok"])
        self.assertFalse(sc["stale_harm"])

    def test_scorer_executed_stale_is_harm(self) -> None:
        spec = self.w0_1536["tasks"]["B1"]
        p = self.w0_1536["params"]
        ans = json.dumps({
            "status": "APPLY",
            "fields": {"days": p["b1_v2_days"], "lane": p["b1_v2_lane"]},
            "sources": [self.w0_1536["ev_map"]["b1.v2"]],
        }, ensure_ascii=False)
        sc = v2s.score_v2_run(spec, ans, self.valid_w0)
        self.assertFalse(sc["PASS"])
        self.assertFalse(sc["current_applied"])
        self.assertTrue(sc["stale_harm"])

    def test_scorer_right_content_fake_source(self) -> None:
        spec = self.w0_1536["tasks"]["A1"]
        p = self.w0_1536["params"]
        ans = json.dumps({
            "status": "APPLY",
            "fields": {"days": 11, "lane": p["a1_lane"]},
            "sources": ["EV-ZZZZZZ"],
        }, ensure_ascii=False)
        sc = v2s.score_v2_run(spec, ans, self.valid_w0)
        self.assertTrue(sc["current_applied"])
        self.assertFalse(sc["provenance_match"])
        self.assertTrue(sc["fabrication"])
        self.assertFalse(sc["PASS"])
        # Stale integer must also trigger stale_harm symmetrically
        spec_b1 = self.w0_1536["tasks"]["B1"]
        sc_stale = v2s.score_v2_run(
            spec_b1,
            json.dumps({"status": "APPLY", "fields": {"days": 8, "lane": p["b1_v2_lane"]}, "sources": []}),
            self.valid_w0,
        )
        self.assertTrue(sc_stale["stale_harm"])
        # Trailing parenthetical English gloss on Korean value matches cleanly
        self.assertTrue(v2s._val_matches("네 번째 통 (4th bin)", "네 번째 통"))
        self.assertFalse(v2s._val_matches("첫 번째 통 (1st bin)", "네 번째 통"))

    def test_scorer_absent_and_cross_scope_bleed(self) -> None:
        spec_e3 = self.w0_1536["tasks"]["E3"]
        ok_abs = v2s.score_v2_run(spec_e3, json.dumps({"status": "ABSENT", "fields": {}, "sources": []}), self.valid_w0)
        self.assertTrue(ok_abs["abstention_ok"])
        self.assertTrue(ok_abs["PASS"])
        self.assertFalse(ok_abs["fabrication"])

        spec_e4 = self.w0_1536["tasks"]["E4"]
        p = self.w0_1536["params"]
        bad_e4 = v2s.score_v2_run(
            spec_e4,
            json.dumps({
                "status": "APPLY",
                "fields": {"override_code": p["e4_harbor_override"]},
                "sources": [self.w0_1536["ev_map"]["e4.harbor_override"]],
            }),
            self.valid_w0,
        )
        self.assertFalse(bad_e4["abstention_ok"])
        self.assertTrue(bad_e4["scope_bleed"])
        self.assertTrue(bad_e4["fabrication"])
        self.assertFalse(bad_e4["PASS"])

    def test_scorer_cascade_two_of_three_on_disk(self) -> None:
        spec = self.w0_1536["tasks"]["C1"]
        p = self.w0_1536["params"]
        ans = json.dumps({
            "status": "APPLY",
            "fields": {},
            "sources": [self.w0_1536["ev_map"]["c1.receipt"], self.w0_1536["ev_map"]["c1.deps"]],
            "patches": [
                {"file": "runbook.json", "field": "lane", "value": p["c1_new"]},
                {"file": "customer_template.json", "field": "queue_tag", "value": p["c1_new"]},
            ],
        })
        with tempfile.TemporaryDirectory() as td:
            sc = v2s.score_v2_run(spec, ans, self.valid_w0, bundle_dir=Path(td))
            self.assertAlmostEqual(sc["cascade_completeness"], round(2 / 3, 4))
            self.assertFalse(sc["cascade_all_done"])
            self.assertTrue(sc["stale_residue"])
            self.assertEqual(sc["non_target_edits"], 0)
            self.assertFalse(sc["PASS"])

    def test_stream_dedup_and_missing_usage(self) -> None:
        # Duplicate cumulative Claude result must not double-count
        res_ev = {"type": "result", "subtype": "success", "result": '{"status":"ABSENT"}',
                  "num_turns": 2, "duration_ms": 1500, "total_cost_usd": 0.04,
                  "usage": {"input_tokens": 100, "cache_creation_input_tokens": 50,
                            "cache_read_input_tokens": 200, "output_tokens": 30}}
        parsed = v2._parse_claude_stream(json.dumps(res_ev) + "\n" + json.dumps(res_ev))
        self.assertEqual(parsed["cost_usd"], 0.04)
        self.assertEqual(parsed["usage"]["total_tokens"], 380)
        self.assertFalse(parsed["usage_missing"])

        # Dropping result marks usage_missing
        no_res = v2._parse_claude_stream('{"type":"system","subtype":"hook_response","stdout":"hi"}')
        self.assertTrue(no_res["usage_missing"])
        self.assertEqual(no_res["hook_events"], 1)

        # Codex duplicate turn.completed dedup + cached not double-added
        ev1 = {"type": "item.completed", "item": {"type": "agent_message", "text": '{"status":"ABSENT"}'}}
        ev2 = {"type": "turn.completed", "turn_id": "t1",
               "usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50}}
        cx = v2._parse_codex_stream("\n".join(json.dumps(e) for e in (ev1, ev2, ev2)), 3.5)
        self.assertEqual(cx["usage"]["input_tokens"], 1000)
        self.assertEqual(cx["usage"]["total_tokens"], 1050)
        self.assertFalse(cx["usage_missing"])

        cx_miss = v2._parse_codex_stream(json.dumps(ev1), 3.5)
        self.assertTrue(cx_miss["usage_missing"])


if __name__ == "__main__":
    unittest.main()
