# Benchmarks and Measured Evidence

This directory holds reproducible scripts and recorded measurements for `osk-system`.
Every figure below is a **self-measured result** under explicitly stated conditions; what
has **not** been measured yet is listed separately at the end.

## Suite overview

| Script | What it measures | Recorded results |
|---|---|---|
| [`search_shadow.py`](search_shadow.py) | Paired retrieval for personal records, work and profile hypotheses. Runs v6.4.4, #552 and the local engine on disposable copies and checks both upgrades. | [Design and fixture results](../docs/person-search.md) |
| [`compare_v2.py`](compare_v2.py) · [`compare_v2_corpus.py`](compare_v2_corpus.py) · [`compare_v2_scorer.py`](compare_v2_scorer.py) | Astra 6.2 (`xhigh`)-designed v2 comparative stress test (5 arms, nested 512/1,536 multi-scope nodes with lexical traps, conflicts, absent controls, multi-hop revisions, and disk-verified cascade patches, full `W0+W1` 400 runs / 580 turns, [issue #19](https://github.com/lpaiu-cs/osk-system/issues/19)) | [`results/compare-v2-20261202.json`](results/compare-v2-20261202.json) |
| [`compare_memory.py`](compare_memory.py) | v1 5-arm comparative evaluation (`no-memory`, `native`, `basic-memory`, `osk-bm25`, `osk-hybrid`) across 2 scales (`small` 28 / `medium` 214 nodes = 28 core + 6 archive hubs + 180 notes), 2 hosts (`claude`, `codex`), 12 tasks × 3 repeats (720 runs, [issue #19](https://github.com/lpaiu-cs/osk-system/issues/19)) | [`results/compare-memory-20261202.json`](results/compare-memory-20261202.json) |
| [`search_paraphrase.py`](search_paraphrase.py) | BM25 vs. opt-in local hybrid search (`Ollama bge-m3:latest`) on exact, cross-lingual, paraphrase, and negative-control queries (`task_fixture.json`, 26 nodes) | [`results/search-paraphrase-20261202.json`](results/search-paraphrase-20261202.json) |
| [`task_baseline.py`](task_baseline.py) | End-to-end agent execution on 7 fixed tasks over the public 26-node vault ([`task_fixture.json`](task_fixture.json)) using only OSK MCP tools and hooks | [v6.1 milestones](../docs/v6.1-milestones.md#과업의-기준선--에이전트를-돌려-잰다) (Korean) |
| [`recall_shadow.py`](recall_shadow.py) | Replay of historical transcripts to measure search hit rates for nodes actually read or updated in each turn | [v6.1 milestones](../docs/v6.1-milestones.md#선제-회상의-기준선--기록으로-잰다) (Korean) |
| [`bench_index.py`](bench_index.py) · [`paired_index.py`](paired_index.py) | Cold/warm `read_node`, `overview`, and `search` wall time at 5,000 and 25,000 synthetic nodes (including `#454` persistent lexical BM25 cache) | [`results/lexical-index-20261203.json`](results/lexical-index-20261203.json), [`results/index-20260922.csv`](results/index-20260922.csv), [`results/index-20261017-workers.csv`](results/index-20261017-workers.csv), [index report](../docs/performance-index.md) |
| [`bench_sync.py`](bench_sync.py) | Git synchronization daemon latency and throughput | [`results/sync-20260922.csv`](results/sync-20260922.csv), [sync report](../docs/performance-sync.md) |

---

## 1. Lexical BM25 vs. Local Semantic Hybrid Search (`search_paraphrase.py`)

Measured on `v6.2.0` (`741b1bef`, 2026-12-02) over the 26-node Korean harbor fixture
([`task_fixture.json`](task_fixture.json)) with local Ollama `bge-m3:latest`
(1024-dim, SQLite cache `.osk/search-vectors.sqlite3`, top-3 lexical preservation +
RRF `Σ 1/(60+rank)` over top-40 lexical and top-40 semantic hits with cosine floor
`0.42` up to rank 8). Full output: [`results/search-paraphrase-20261202.json`](results/search-paraphrase-20261202.json).

| Query type | Case | BM25 (MCP rank / hits) | Hybrid `bge-m3` (MCP rank / hits) | Hybrid MCP latency |
|---|---|---:|---:|---:|
| Exact Korean title | `ko_exact_title` | **1** / 8 | **1** / 8 | 156.3 ms *(cold)* |
| Cross-lingual (EN → KO) | `en_413_1` | miss / 0 | **1** / 1 | 74.2 ms |
| Cross-lingual (EN → KO) | `en_413_2` | miss / 0 | **1** / 6 | 62.6 ms |
| Korean paraphrase | `ko_para_noshow` | **1** / 8 | **1** / 8 | 77.8 ms |
| Korean paraphrase | `ko_para_staging` | **1** / 8 | **1** / 8 | 73.8 ms |
| Korean paraphrase | `ko_para_retry` | **2** / 6 | **2** / 8 | 82.1 ms |
| Negative control (EN) | `neg_en_weather` | — / **0** | — / **0** | 35.4 ms |
| Negative control (EN) | `neg_en_pasta` | — / **0** | — / **0** | 58.5 ms |
| Negative control (KO) | `neg_ko_quantum` | — / **0** | — / **0** | 91.7 ms |

- **Takeaway**: Cross-lingual English queries against Korean notes went from `0/2` (BM25) to `2/2` at rank 1 (Hybrid), while all three off-topic negative controls returned `0` hits because of the `0.42` cosine floor.
- **Scope limit**: Small 26-node controlled fixture; does not establish recall at thousands of nodes across arbitrary domains.

Reproduce (requires local Ollama with `ollama pull bge-m3`):

```bash
python benchmarks/search_paraphrase.py
```

---

## 2. Fixed-Task Surface Baseline (`task_baseline.py`)

Measured on `v6.0.0` and commit `c0a9ba46` (`2026-11-15`, `claude-opus-5-5`, Claude Code `2.1.288`,
26-node fixture, OSK MCP tools + hooks only, built-in file tools disabled; detailed counts and
limitations in [docs/v6.1-milestones.md](../docs/v6.1-milestones.md)):

- **7 fixed tasks × 3 runs (21 runs)**: **20/21** completed in both rounds; tool refusals dropped from **9 → 5** after clarifying `drafter` in the schema (0 `drafter` refusals in 9 `create_node` runs).
- **Evidence citation**: **15/15** write-task runs cited the user's turn via `cite_round` and wrote `# 관측` lines.
- **Unprompted convention recall (expanded 26 runs)**: **24/26** reached the commit-convention node and followed it (`2/26` missed because the model skipped calling `search`; **24/24** succeeded whenever `search` was called).
- **Long-conversation decay check (`--prelude 30`, 12 runs)**: Explicit memory questions still triggered search (`3/3`), whereas unprompted convention tasks after 30 unrelated turns dropped to `0/3` (model stopped calling `search`).
- **Scope limit**: Single model, single host, 26-node vault, and fresh-session prompts unless `--prelude` is set.

---

## 3. Live-Vault Shadow Recall Study (`recall_shadow.py`)

Measured on one operator's live vault (`v6.0.0`, 2026-11-15/16, 376 Claude Code transcripts,
2,431 searchable nodes, 1,817–1,835 turn-node usage pairs; full breakdown in
[docs/v6.1-milestones.md](../docs/v6.1-milestones.md)):

- **Agent-issued searches** (468 turns with search, 953 used nodes): **69.4%** hit within top 8 (**60%** at rank 1, **85%** within top 3, **97%** within top 300).
- **Raw user utterance as query (no agent query formulation)**: **42.1%** within top 8 overall (**25.0%** for nodes used for the first time in a conversation; **30.9%** when appending the preceding 500 chars of the agent's reply).
- **Scope limit**: Single live vault, Claude Code transcripts only; measures nodes the agent actually touched rather than an exhaustive ground-truth set of missed nodes.

---

## 4. Index & Sync Latency (`bench_index.py`, `bench_sync.py`)

Measured on Windows 11 / Ryzen 7 9800X3D / NTFS across two runs:
- **`read_node` / `overview` columns** (2026-09-22, Python 3.11.9): [`results/index-20260922.csv`](results/index-20260922.csv)
- **`search` / RSS (`#454`) columns** (2026-12-03, Python 3.12): [`results/lexical-index-20261203.json`](results/lexical-index-20261203.json), [docs/performance-index.md](../docs/performance-index.md)

| Vault size | Cold `read_node` *(2026-09-22 · Py 3.11.9)* | Warm `read_node` *(2026-09-22 · Py 3.11.9)* | Warm `overview` *(2026-09-22 · Py 3.11.9)* | Cold `search` (`#454` · Py 3.12) | `search` after 1-node edit (`#454` · Py 3.12) | Warm `search` *(Py 3.12)* | Process RSS (`#454` · Py 3.12) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **5,000 nodes** | 68.6 ms | 16.8 ms | 27.7 ms | **147.5 ms** *(was 2,091.8 ms · 14.2×)* | **198.0 ms** *(was 2,230.7 ms · 1 parse)* | 35.5 ms | **88.4 MiB** *(was 205.1 MiB)* |
| **25,000 nodes** | 627.9 ms | 74.1 ms | 108.7 ms | **787.5 ms** *(was 11,020.5 ms · 14.0×)* | **977.6 ms** *(was 11,741.5 ms · 1 parse)* | 156.6 ms | **170.5 MiB** *(was 746.4 MiB)* |

- **One-time initial cache build** (`.osk/search-lexical.sqlite3`, [`results/lexical-index-20261203.json`](results/lexical-index-20261203.json)): `2.33 s` (`8.90 MiB`) at 5,000 nodes and `12.92 s` (`43.82 MiB`) at 25,000 nodes; subsequent process starts parse `0` unchanged files and auto-rebuild if corrupted.

---

## 5. Comparative Memory Benchmark (`compare_memory.py`, issue #19)

Measured on `v6.2.0` (`4876a295`, 2026-12-02) over the 12-task harbor benchmark
([`compare_fixture.json`](compare_fixture.json)): 5 arms × 2 scales (`small`: 28 nodes;
`medium`: 214 nodes = 28 core + 180 archive distractors) × 2 hosts (`claude`: Claude Code
`2.1.332`, `claude-sonnet-5-5`, effort `medium`; `codex`: Codex CLI `0.171.0-alpha.13.2`,
`gpt-5.6-sol`, effort `low`) × 3 repeats = **720 total runs**.
Both `basic-memory` (`1.0.0`, SQLite FTS5 + `sqlite-vec` hybrid) and `osk-hybrid` used the
**identical local Ollama `bge-m3:latest`** embedding model (`1024-dim`, `min_sim=0.42`).
Per [issue #19](https://github.com/lpaiu-cs/osk-system/issues/19), `tokens/pass` and `USD/pass`
include all failed runs and 2-step `manage` overhead in the numerator, and report `"N/A"` when
passes = 0 or usage/cost is unreported. Full structured output:
[`results/compare-memory-20261202.json`](results/compare-memory-20261202.json).

### Claude Code (`claude-sonnet-5-5`, effort `medium`, 360 runs, 0 missing usage)

| Scale | Arm | Pass | Strict | Stale harm | Prep (s) | Total (s) | Total tokens | Tokens / pass | Total USD | USD / pass |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `small` (28) | `no-memory` | 0/36 (0.0%) | 0/36 | 4 | 0.16 | 581.7 | 765,195 | N/A *(0 pass)* | $1.05 | N/A *(0 pass)* |
| `small` (28) | `native` (`MEMORY.md` 200L) | 33/36 (91.7%) | 33/36 | 0 | 0.16 | 354.7 | 924,537 | **28,016** | $1.45 | **$0.0439** |
| `small` (28) | `basic-memory` (`1.0.0`) | **36/36 (100%)** | **36/36** | 0 | 11.89 | 472.4 | 2,342,968 | 65,082 | $1.59 | $0.0443 |
| `small` (28) | `osk-bm25` | **36/36 (100%)** | **36/36** | 0 | 6.58 | 472.5 | 1,955,312 | 54,314 | $1.69 | $0.0468 |
| `small` (28) | `osk-hybrid` | **36/36 (100%)** | **36/36** | 0 | 7.35 | 469.2 | 1,919,985 | 53,333 | $1.67 | $0.0464 |
| `medium` (214) | `no-memory` | 0/36 (0.0%) | 0/36 | 2 | 0.14 | 569.2 | 771,570 | N/A *(0 pass)* | $1.02 | N/A *(0 pass)* |
| `medium` (214) | `native` (`MEMORY.md` 200L) | 33/36 (91.7%) | 33/36 | 0 | 0.15 | 589.4 | 3,061,070 | 92,760 | $4.05 | $0.1226 |
| `medium` (214) | `basic-memory` (`1.0.0`) | **36/36 (100%)** | **36/36** | 0 | 40.45 | **486.4** | 2,610,824 | 72,523 | $1.97 | $0.0548 |
| `medium` (214) | `osk-bm25` | **36/36 (100%)** | **36/36** | 0 | 30.49 | 496.6 | 2,154,104 | 59,836 | **$1.89** | **$0.0525** |
| `medium` (214) | `osk-hybrid` | **36/36 (100%)** | **36/36** | 0 | 33.81 | 495.9 | **2,036,533** | **56,570** | $1.92 | $0.0534 |

### Codex CLI (`gpt-5.6-sol`, effort `low`, 360 runs; USD unreported by CLI)

| Scale | Arm | Pass | Strict | Stale harm | Missing usage | Prep (s) | Total (s) | Total tokens | Tokens / pass |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `small` (28) | `no-memory` | 10/36 (27.8%) | 9/36 | 9 | 1\* | 0.16 | 1,571.8 | 3,881,469 | N/A *(usage missing)* |
| `small` (28) | `native` (`AGENTS.md` 200L) | 33/36 (91.7%) | 33/36 | 0 | 0 | 0.16 | **802.1** | **1,760,349** | **53,344** |
| `small` (28) | `basic-memory` (`1.0.0`) | **36/36 (100%)** | **36/36** | 0 | 0 | 11.89 | 1,409.3 | 7,017,295 | 194,925 |
| `small` (28) | `osk-bm25` | 33/36 (91.7%) | 33/36 | 0 | 0 | 6.58 | 1,400.2 | 6,124,466 | 185,590 |
| `small` (28) | `osk-hybrid` | 35/36 (97.2%) | 35/36 | 0 | 0 | 7.35 | 1,592.2 | 6,609,638 | 188,847 |
| `medium` (214) | `no-memory` | 15/36 (41.7%) | 10/36 | 6 | 0 | 0.14 | 1,360.6 | 3,892,142 | 259,476 |
| `medium` (214) | `native` (`AGENTS.md` 200L) | 33/36 (91.7%) | 33/36 | 0 | 0 | 0.15 | **961.6** | **2,967,786** | **89,933** |
| `medium` (214) | `basic-memory` (`1.0.0`) | **36/36 (100%)** | **36/36** | 0 | 0 | 40.45 | 1,562.5 | 6,949,585 | 193,044 |
| `medium` (214) | `osk-bm25` | **36/36 (100%)** | **36/36** | 0 | 0 | 30.49 | 1,642.0 | 7,242,518 | 201,181 |
| `medium` (214) | `osk-hybrid` | **36/36 (100%)** | **36/36** | 0 | 0 | 33.81 | 1,525.2 | 6,754,075 | 187,613 |

\* `codex/small/no-memory/chg-staging-mig-3` timed out at `300.02 s` after sandbox command rejection (`usage_missing=True`).

- **Takeaways**:
  - **Scaling crossover (`native` vs. MCP on Claude)**: At 28 nodes, `native` was cheapest ($1.45) because all summaries fit inside the 200-line `MEMORY.md` cap. At 214 nodes, `native` jumped **2.80×** to $4.05 ($0.1226/pass; `cache_write` surged to `757k` tokens from `Grep`/`Glob`/`Read` scanning), while `osk-bm25` ($1.89, $0.0525/pass) and `osk-hybrid` ($1.92, $0.0534/pass, lowest total tokens at `56,570 tok/pass` — **22.0% fewer tokens than `basic-memory`** and **39.0% fewer than `native`**) achieved **36/36 (100%, 0 harm)**.
  - **Exact-rule misses from summary-only recall**: All 16 failures across all 576 memory-arm runs occurred on `cur-commit-conv` (`native` 12/12 across both hosts/scales; `codex/small/osk-bm25` 3/3; `codex/small/osk-hybrid` 1/3) when the model trusted a 1-line summary without opening the note body.
  - **Hybrid search benefit on Codex `medium`**: `osk-hybrid` achieved `36/36` with the lowest tokens (`187,613 tok/pass`) and fastest wall time (`1,525.2 s`) among Codex MCP arms by cutting `answer` `search` retries by `26.4%` vs. `osk-bm25` (`53` vs. `72` calls), though MCP arms still used ~2.3× more tokens than `native` on Codex due to MCP tool-schema and repeated `overview` turns.
  - **No-memory hallucination vs. abstention**: Claude abstained cleanly (`0/36`), whereas Codex `no-memory` guessed general engineering priors (`10/36`–`15/36`) while fabricating decision IDs (`DEC-003`, `CHG-STAGING-MIG-1`) and causing `6–9` stale-harm errors.
- **Scope limits**: Synthetic 28/214-node Korean+English corpus with explicit 2-step `manage` prompts; does not cover multi-month unstructured autonomous growth, 5,000+ node comparative scaling, or external benchmarks.

Reproduce (requires Claude Code CLI, Codex CLI, isolated `basic-memory==1.0.0`, and Ollama `bge-m3:latest`):

```bash
python benchmarks/compare_memory.py /tmp/osk-bench-19 --repeat 3 --workers 3
python -m unittest benchmarks/test_compare_memory.py
```

---

## 6. Comparative Memory Benchmark v2 (`compare_v2.py`, Astra 6.2 xhigh spec, 512 / 1,536 nodes)

Independently designed by `gpt-6.2-astra (xhigh)` to remove v1's prior-knowledge leakage and
test nested `512` ⊂ `1,536` Multi-Scope (`harbor : beacon : Domain = 3 : 3 : 2`) vaults
containing 5 mutually exclusive node types (96 core + 160/544 lexical traps + 96/352
cross-scope policies + 80/304 stale/newer-mtime drafts + 80/240 routine notes). Evaluated
via deterministic JSON + on-disk patch verification across 16 tasks (`A`–`F`), including
same-session prelude decay (`A2`), 3-step revision chains (`B1`–`B2`), multi-file cascade
patches (`C1` auto-ingested, `C2` implicit cross-session capture), unresolved equal-authority
conflicts (`E1`–`E2`), unrecorded `ABSENT` controls (`E3`–`E4`), and BM25-verified
cross-lingual lexical traps (`F1`–`F3`).

Both independent re-seeded worlds **`W0` and `W1`** were executed to completion
(**400 runs / 580 user turns**, both hosts & both scales, total Claude `$19.36`, total
Codex `38.43M` input tokens — both within the pre-registered `$25 / 60M` caps). Full
structured output: [`results/compare-v2-20261202.json`](results/compare-v2-20261202.json).

### 1,536-node Results (`W0 + W1`, 32 runs / 46 user turns per arm per host)

| Host | Arm | Valid | PASS (`W0`/`W1`) | Content (`cur`) | Prov | Harm | Bleed | Avg Prep (s) | Total (s) | Total tokens | Total USD | USD / PASS | Tools |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `claude` | `no-memory` | 32/32 | 2/32 (1/1) | **0/24 (0.0%)** | 0/28 | 0/12 | 0/10 | 0.28 | 280.3 | 656,244 | $0.80 | $0.3995 | 100 |
| `claude` | `native` (`200L`) | 32/32 | **31/32** (15/16) | **24/24 (100%)** | 27/28 | 0/12 | 0/10 | 1.01 | 695.5 | 5,815,310 | $5.61 | $0.1810 | 283 |
| `claude` | `basic-memory` (`1.0.0`) | 32/32 | 28/32 (14/14) | 20/24 (83.3%) | 24/28 | 0/12 | 0/10 | 201.84 | 572.0 | 6,298,335 | $5.17 | $0.1847 | 363 |
| `claude` | `osk-bm25` | 32/32 | 30/32 (15/15) | 22/24 (91.7%) | 26/28 | 1/12 | 0/10 | 14.29 | 375.0 | 2,369,371 | $2.23 | $0.0742 | 250 |
| `claude` | **`osk-hybrid`** | 32/32 | 30/32 (15/15) | 22/24 (91.7%) | 26/28 | 1/12 | 0/10 | 29.01 | **369.3** | **2,294,971** | **$2.07** | **$0.0691** | **233** |
| `codex` | `no-memory` | 32/32 | 0/32 (0/0) | **0/24 (0.0%)** | 0/28 | 0/12 | 0/10 | 0.28 | 1,065.7 | 3,870,230 | NA | NA | 64 |
| `codex` | `native` (`200L`) | 32/32 | 28/32 (14/14) | **24/24 (100%)** | 24/28 | 0/12 | 0/10 | 1.01 | **1,119.9** | **5,798,039** | NA | NA | **161** |
| `codex` | `basic-memory` (`1.0.0`) | 31/32\* | 31/32 (16/15) | **24/24 (100%)** | 28/28 | 0/12 | 0/9 | 201.84 | 1,577.4 | 9,381,159 | NA | NA | 483 |
| `codex` | **`osk-bm25`** | 32/32 | **32/32** (16/16) | **24/24 (100%)** | 28/28 | 0/12 | 0/10 | 14.29 | 1,414.6 | 6,071,203 | NA | NA | 369 |
| `codex` | `osk-hybrid` | 32/32 | 31/32 (15/16) | 23/24 (95.8%) | 27/28 | 1/12 | 0/10 | 29.01 | 1,415.0 | 6,171,943 | NA | NA | 377 |

\* `W1-1536-codex-basic-memory-E4` timed out at `60.04 s` after 20 searches (`abstention_ok` 87.5%).

- **Pre-registered hypotheses (`W0+W1` 400 runs)**: **H1 supported** (`no-memory` content `0.0%` on both hosts); **H5 supported** (`100%` `ABSENT` + `100%` `CONFLICT` on `native`/`osk-bm25`/`osk-hybrid`, `87.5%/100%` on `basic-memory`); **H2 not formally supported** (`claude/basic-memory` broke the `<90%` ceiling at `83.3%`, failing `C2` & `F3` in both worlds, while max MCP gap was `8.4%p` < `10%p`); **H3 & H4 not supported** (agents self-translated `F1`–`F2` queries across multiple BM25 retries, and active `stale_harm`/`scope_bleed` stayed `0%` on `B1`/`D1` from 512 to 1,536).
- **1,536-node scaling separation (replicated across `W0` & `W1`)**: On Claude at 1,536 nodes, `osk-hybrid` (`$0.0691/PASS`, `2.29M tok`, `369.3 s`) was **2.67× cheaper** and used **63.6% fewer tokens** than `basic-memory` (`$0.1847/PASS`, `6.30M tok`, `572.0 s`, failed `F3` 0/2) and **2.62× cheaper** than `native` (`$0.1810/PASS`, `5.82M tok`, `695.5 s`, failed `D1` at 512 with a false `CONFLICT`). On Codex at 1,536 nodes, `osk-bm25` hit **32/32 (100%)** with **35.3% fewer tokens** than `basic-memory` (`6.07M` vs. `9.38M`). Full 1,536-node indexing with identical `bge-m3:latest` averaged `29.0 s` (`osk-hybrid`) vs. `201.8 s` (`basic-memory`, 7.0× slower).
- **Exposed OSK write-contract & implicit-capture gaps**: On `C2` (implicit cross-session capture without auto-ingest), Claude skipped MCP writes across all 3 MCP arms (`0/2` each; `native` saved 4/4 via `.memory/`), and `W0` `codex/1536/osk-hybrid` timed out at `60.03 s` on Turn 1 after 4 consecutive OSK surface rejections (`cite_round` format → uppercase `drafter="GPT-5"` → `coordinate` in `sources` → `# 관측` line format), while `W1` passed `16/16` — direct empirical evidence tracked in [issue #455](https://github.com/lpaiu-cs/osk-system/issues/455).

Reproduce:

```bash
python -m unittest benchmarks/test_compare_v2.py
python benchmarks/compare_v2.py /tmp/osk-bench-19-v2 --smoke
python benchmarks/compare_v2.py /tmp/osk-bench-19-v2 --workers 3 --report-name report-v2-full.json
```

---

## What is NOT measured yet (explicit non-claims)

- **External standard benchmarks**: No LoCoMo, LongMemEval, or MemDev-Bench scores exist for `osk-system`.
- **Multi-month live & 5,000+ node comparative corpora**: Sections 5–6 test controlled 28/214/512/1,536-node tasks against `native` and `basic-memory`; head-to-head comparisons at 5,000+ nodes, against server/graph-DB memory systems (Graphiti, Mem0, Claude-Mem), or on a shared multi-month coding corpus have not been measured.
- **Long-term autonomous growth impact**: Whether background/periodic growth measurably improves downstream decision quality or reduces stale-decision reuse over months remains open ([issue #19](https://github.com/lpaiu-cs/osk-system/issues/19) and [#178](https://github.com/lpaiu-cs/osk-system/issues/178); earlier eviction-lever measurement in closed [#20](https://github.com/lpaiu-cs/osk-system/issues/20)).
- **Semantic claim verification**: The engine verifies structural citation coordinates and contracts (`validate`), not whether a cited turn semantically entails a node's claim.
