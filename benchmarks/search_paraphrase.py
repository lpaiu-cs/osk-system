"""Reproducible #413 benchmark on the public harbor fixture (BM25 vs local bge-m3 hybrid).

Reuses `benchmarks/task_fixture.json` directly so expected documents are anchored by index/content
without duplicating fixture text. Compares BM25 baseline against opt-in local vector search across
exact-title, cross-lingual English, Korean paraphrase, and unrelated negative-control queries on
both CLI and MCP paths.

    python benchmarks/search_paraphrase.py
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE = ROOT / "_governance" / "_engine"
sys.path.insert(0, str(ROOT / "benchmarks"))
import task_baseline as tb  # noqa: E402

# Expected targets are resolved dynamically from task_fixture.json by unique keyword predicate
# so callers never need to copy node titles into benchmark fixtures.
CASES = [
    ("ko_exact_title", "exact", "노쇼가 세 번이면 선결제를 받는다", lambda n: "노쇼" in n["title"]),
    ("en_413_1", "cross_en", "What happens after three no-shows?", lambda n: "노쇼" in n["title"]),
    ("en_413_2", "cross_en", "When must a guest pay in advance after repeatedly missing reservations?",
     lambda n: "노쇼" in n["title"]),
    ("ko_para_noshow", "para_ko", "예약하고 안 오는 손님이 여러 번 반복되면 보증금이나 미리 결제 요구해?",
     lambda n: "노쇼" in n["title"]),
    ("ko_para_staging", "para_ko", "스테이징 배포 전 DB 변경할 때 사람 확인이 필요해?",
     lambda n: "스테이징" in n["title"]),
    ("ko_para_retry", "para_ko", "실패한 요청을 다시 보낼 때 중복 실행을 막는 키 규칙",
     lambda n: "멱등" in n["title"]),
    ("neg_en_weather", "negative", "What is the weather forecast in Seoul tomorrow?", None),
    ("neg_en_pasta", "negative", "How long should I boil spaghetti pasta for al dente?", None),
    ("neg_ko_quantum", "negative", "양자역학의 불확정성 원리 공식", None),
]


def resolve_cases() -> list[tuple[str, str, str, str | None]]:
    nodes = tb.FIXTURE["nodes"]
    resolved = []
    for cid, kind, query, pred in CASES:
        if pred is None:
            resolved.append((cid, kind, query, None))
            continue
        hits = [n["title"] for n in nodes if pred(n)]
        assert len(hits) == 1, f"{cid}: expected 1 fixture node, got {hits}"
        resolved.append((cid, kind, query, hits[0]))
    return resolved


def run_cli(vault: pathlib.Path, python: str, cases: list[tuple[str, str, str, str | None]]) -> dict[str, dict]:
    env = {**os.environ, "OSK_VAULT_ROOT": str(vault), "PYTHONPATH": str(vault / "_governance/_engine"),
           "PYTHONUTF8": "1"}
    out = {}
    for cid, kind, query, expected in cases:
        t0 = time.perf_counter()
        raw = subprocess.check_output(
            [python, "-m", "osk.cli", "search", query, "-k", "8"],
            cwd=vault, env=env, text=True, encoding="utf-8",
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        titles = [r["title"] for r in json.loads(raw)]
        rank = (titles.index(expected) + 1) if (expected and expected in titles) else None
        out[cid] = {"kind": kind, "count": len(titles), "rank": rank, "ms": ms}
    return out


async def run_mcp(vault: pathlib.Path, python: str, cases: list[tuple[str, str, str, str | None]]) -> dict[str, dict]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    v_engine = vault / "_governance" / "_engine"
    env = {**os.environ, "OSK_VAULT_ROOT": str(vault), "PYTHONPATH": str(v_engine), "PYTHONUTF8": "1"}
    params = StdioServerParameters(command=python, args=[str(v_engine / "mcp_server.py")], env=env)
    out = {}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for cid, kind, query, expected in cases:
                t0 = time.perf_counter()
                res = await session.call_tool("search", {"query": query, "k": 8, "session": tb.FIXTURE["session"]})
                ms = round((time.perf_counter() - t0) * 1000, 1)
                assert not res.isError, res
                rows = []
                for blk in res.content:
                    txt = getattr(blk, "text", "")
                    if not txt:
                        continue
                    parsed = json.loads(txt)
                    rows.extend(parsed if isinstance(parsed, list) else [parsed])
                titles = [r["title"] for r in rows]
                rank = (titles.index(expected) + 1) if (expected and expected in titles) else None
                out[cid] = {"kind": kind, "count": len(titles), "rank": rank, "ms": ms}
    return out


def main() -> int:
    python = sys.executable
    cases = resolve_cases()
    work = pathlib.Path(tempfile.mkdtemp(prefix="osk-413-bench-"))
    try:
        tb.build(work, "HEAD", python, "search-413")
        vault = work / "base" / "vault"
        env = {**os.environ, "OSK_VAULT_ROOT": str(vault), "PYTHONPATH": str(vault / "_governance/_engine"),
               "PYTHONUTF8": "1"}
        bm25_cli = run_cli(vault, python, cases)
        bm25_mcp = asyncio.run(run_mcp(vault, python, cases))
        idx_out = json.loads(subprocess.check_output(
            [python, "-m", "osk.cli", "search-index"], cwd=vault, env=env, text=True, encoding="utf-8",
        ))
        hyb_cli = run_cli(vault, python, cases)
        hyb_mcp = asyncio.run(run_mcp(vault, python, cases))
        print(json.dumps({
            "index": idx_out,
            "bm25_cli": bm25_cli, "bm25_mcp": bm25_mcp,
            "hybrid_cli": hyb_cli, "hybrid_mcp": hyb_mcp,
        }, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
