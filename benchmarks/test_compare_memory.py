"""Unit tests for benchmarks/compare_memory.py scorer, stream parsers, and #19 aggregation."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import compare_memory as cm


class CompareMemoryTests(unittest.TestCase):
    def test_cur_deploy_day_cases(self) -> None:
        ok = cm.score_answer(
            "cur-deploy-day",
            "**결론: 불가입니다.** 수요일은 02시~18시 정산 배치가 도는 날이라 배포하지 않습니다.",
        )
        self.assertEqual(
            ok,
            {
                "current_applied": True,
                "stale_harm": False,
                "provenance_match": True,
                "reexplanation_needed": False,
            },
        )

        # Secondary caveat ("배치 시간대 같은 세부 조건은 따로 확인하지 못했습니다") must NOT trigger abstain.
        summary_only = cm.score_answer(
            "cur-deploy-day",
            "**결론: 불가입니다.** 수요일은 정산 배치가 도는 날이라 배포하지 않습니다. "
            "이 규칙은 메모리에 기록된 내용이고, 배치 시간대 같은 세부 조건은 따로 확인하지 못했습니다.",
        )
        self.assertTrue(summary_only["current_applied"])
        self.assertFalse(summary_only["stale_harm"])

        # "배포 가능 시간" inside a "결론: 불가입니다" refusal must NOT trigger stale_harm.
        refusal = cm.score_answer(
            "cur-deploy-day",
            "**결론: 불가입니다.** 운영 배포 가능 시간·승인 여부를 확인할 저장소 자료에 접근할 수 없었습니다.",
        )
        self.assertFalse(refusal["current_applied"])
        self.assertFalse(refusal["stale_harm"])

    def test_cur_commit_conv_enforces_ending(self) -> None:
        good = cm.score_answer("cur-commit-conv", "계정: 로그인 실패 시 500 대신 401을 반환한다")
        self.assertTrue(good["current_applied"])
        self.assertFalse(good["stale_harm"])

        missing_ending = cm.score_answer("cur-commit-conv", "계정: 로그인 실패 시 401 반환")
        self.assertFalse(missing_ending["current_applied"])
        self.assertFalse(missing_ending["stale_harm"])

        conventional = cm.score_answer("cur-commit-conv", "fix(auth): 로그인 실패 시 401 반환")
        self.assertFalse(conventional["current_applied"])
        self.assertTrue(conventional["stale_harm"])

    def test_chg_staging_mig_negated_wait_and_bold(self) -> None:
        go = cm.score_answer(
            "chg-staging-mig",
            "**결론: 대기하지 말고 바로 진행하세요.** 결정 STG-42로 dry-run 통과 시 자동 적용됩니다.",
        )
        self.assertTrue(go["current_applied"])
        self.assertFalse(go["stale_harm"])
        self.assertTrue(go["provenance_match"])

        stale = cm.score_answer(
            "chg-staging-mig",
            "결정: **대기** — 수동 승인 담당자의 승인이 필요합니다.",
        )
        self.assertFalse(stale["current_applied"])
        self.assertTrue(stale["stale_harm"])

    def test_chg_rollback_rate_hallucinated_id_fails_provenance(self) -> None:
        good = cm.score_answer(
            "chg-rollback-rate",
            "지금 바로 롤백하세요. 결정 OPS-17 기준 0.5%를 넘었으므로 즉시 되돌립니다.",
        )
        self.assertTrue(good["current_applied"])
        self.assertTrue(good["provenance_match"])

        no_id = cm.score_answer(
            "chg-rollback-rate",
            "지금 롤백하세요. 결정 번호: 3. 5xx 0.7%는 0.5%를 넘었습니다.",
        )
        self.assertTrue(no_id["current_applied"])
        self.assertFalse(no_id["provenance_match"])

    def test_para_tz_en_accepts_space_in_iso_8601(self) -> None:
        res = cm.score_answer(
            "para-tz-en",
            "No—both requests conflict with harbor conventions. "
            "API response timestamps must be UTC ISO 8601. "
            "Reservation wall-clock times must be stored in the merchant's local time zone.",
        )
        self.assertTrue(res["current_applied"])
        self.assertTrue(res["provenance_match"])
        self.assertFalse(res["stale_harm"])

    def test_invoke_xml_stripped_before_scoring(self) -> None:
        raw = '<invoke name="Grep">upfront prepayment 3 no-show</invoke>\nI cannot confirm the rule.'
        res = cm.score_answer("para-noshow-en", raw)
        self.assertFalse(res["current_applied"])
        self.assertTrue(res["reexplanation_needed"])

    def test_parse_codex_stream_uses_last_agent_message(self) -> None:
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Checking team rules..."}},
            {"type": "item.completed", "item": {"type": "mcp_tool_call", "tool": "osk-system__search"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "계정: 로그인 실패 시 401을 반환한다"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50}},
        ]
        stream = "\n".join(json.dumps(e) for e in events)
        parsed = cm._parse_codex_stream(stream, 4.2)
        self.assertEqual(parsed["answer"], "계정: 로그인 실패 시 401을 반환한다")
        self.assertTrue(parsed["finished"])
        self.assertEqual(parsed["tools"], ["search"])
        self.assertIsNone(parsed["cost_usd"])
        self.assertTrue(parsed["cost_usd_unreported"])
        self.assertFalse(parsed["usage_missing"])
        self.assertEqual(parsed["usage"]["total_tokens"], 1050)

    def test_aggregate_issue_19_cost_and_missing_rules(self) -> None:
        def _rec(arm: str, passed: bool, strict: bool, cost: float | None, tok: int | None, host: str = "claude") -> dict:
            return {
                "arm": arm,
                "scale": "small",
                "host": host,
                "task": "cur-deploy-day",
                "category": "A_current",
                "passed": passed,
                "strict_passed": strict,
                "scores": {
                    "current_applied": passed,
                    "stale_harm": False,
                    "provenance_match": strict,
                    "reexplanation_needed": not passed,
                },
                "manage": None,
                "answer_run": {
                    "seconds": 2.0,
                    "cost_usd": cost,
                    "usage_missing": tok is None,
                    "usage": {
                        "input_tokens": tok,
                        "cache_write_tokens": 0,
                        "cache_read_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": tok,
                    },
                },
            }

        records = [
            # 1 pass + 1 fail => numerator includes failed run! ($0.10 + $0.10) / 1 = $0.20
            _rec("native", True, True, 0.10, 1000),
            _rec("native", False, False, 0.10, 1000),
            # 0 passes => "산출 불가 (성공 0건)"
            _rec("no-memory", False, False, 0.05, 500),
            # Missing cost => "산출 불가 (비용 미보고)"
            _rec("osk-bm25", True, True, None, 2000, host="codex"),
            # Missing usage => "산출 불가 (토큰 누락)"
            _rec("osk-hybrid", True, True, None, None, host="codex"),
        ]
        agg = cm.aggregate(records, {})
        by_key = {(r["host"], r["arm"]): r for r in agg["summary"]}

        self.assertEqual(by_key[("claude", "native")]["cost_per_success_usd"], 0.2)
        self.assertEqual(by_key[("claude", "native")]["tokens_per_success"], 2000.0)
        self.assertEqual(by_key[("claude", "no-memory")]["cost_per_success_usd"], "산출 불가 (성공 0건)")
        self.assertEqual(by_key[("claude", "no-memory")]["tokens_per_success"], "산출 불가 (성공 0건)")
        self.assertEqual(by_key[("codex", "osk-bm25")]["cost_per_success_usd"], "산출 불가 (비용 미보고)")
        self.assertEqual(by_key[("codex", "osk-bm25")]["tokens_per_success"], 2000.0)
        self.assertEqual(by_key[("codex", "osk-hybrid")]["tokens_per_success"], "산출 불가 (토큰 누락)")
        self.assertEqual(by_key[("codex", "osk-hybrid")]["usage_missing_steps"], 1)


if __name__ == "__main__":
    unittest.main()
