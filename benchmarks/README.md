# Benchmarks and Measured Evidence

This directory holds reproducible scripts and recorded measurements for `osk-system`.
Every figure below is a **self-measured result** under explicitly stated conditions; what
has **not** been measured yet is listed separately at the end.

## Suite overview

| Script | What it measures | Recorded results |
|---|---|---|
| [`search_paraphrase.py`](search_paraphrase.py) | BM25 vs. opt-in local hybrid search (`Ollama bge-m3:latest`) on exact, cross-lingual, paraphrase, and negative-control queries (`task_fixture.json`, 26 nodes) | [`results/search-paraphrase-20261202.json`](results/search-paraphrase-20261202.json) |
| [`task_baseline.py`](task_baseline.py) | End-to-end agent execution on 7 fixed tasks over the public 26-node vault ([`task_fixture.json`](task_fixture.json)) using only OSK MCP tools and hooks | [v6.1 milestones](../docs/v6.1-milestones.md#과업의-기준선--에이전트를-돌려-잰다) (Korean) |
| [`recall_shadow.py`](recall_shadow.py) | Replay of historical transcripts to measure search hit rates for nodes actually read or updated in each turn | [v6.1 milestones](../docs/v6.1-milestones.md#선제-회상의-기준선--기록으로-잰다) (Korean) |
| [`bench_index.py`](bench_index.py) · [`paired_index.py`](paired_index.py) | Cold/warm `read_node`, `overview`, and `search` wall time at 5,000 and 25,000 synthetic nodes | [`results/index-20260922.csv`](results/index-20260922.csv), [`results/index-20261017-workers.csv`](results/index-20261017-workers.csv), [index report](../docs/performance-index.md) |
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

Measured on Windows 11 / Ryzen 7 9800X3D / NTFS / Python 3.11.9
([`results/index-20260922.csv`](results/index-20260922.csv), [docs/performance-index.md](../docs/performance-index.md)):

| Vault size | Cold `read_node` | Warm `read_node` | Warm `overview` | Cold `search` (BM25 build) | Warm `search` | `search` after non-node change |
|---|---:|---:|---:|---:|---:|---:|
| **5,000 nodes** | 68.6 ms | 16.8 ms | 27.7 ms | 1,974.4 ms | 32.9 ms | 63.8–75.2 ms |
| **25,000 nodes** | 627.9 ms | 74.1 ms | 108.7 ms | 14,696.8 ms | 179.5 ms | 266.8–590.5 ms |

- **Known remaining cost**: Lexical BM25 index is still built per process on first search (and rebuilt on node-body changes); persistent lexical indexing is deferred on the [v6 roadmap](../docs/v6-roadmap.md).

---

## What is NOT measured yet (explicit non-claims)

- **External standard benchmarks**: No LoCoMo, LongMemEval, or MemDev-Bench scores exist for `osk-system`.
- **Head-to-head comparison against other memory systems**: No controlled evaluation comparing `osk-system` against native `MEMORY.md`, Basic Memory, Obsidian Mind, Claude-Mem, Graphiti, or Mem0 on a shared multi-month coding corpus.
- **Long-term autonomous growth impact**: Whether background/periodic growth measurably improves downstream decision quality or reduces stale-decision reuse over months remains open ([issue #19](https://github.com/lpaiu-cs/osk-system/issues/19) and [#178](https://github.com/lpaiu-cs/osk-system/issues/178); earlier eviction-lever measurement in closed [#20](https://github.com/lpaiu-cs/osk-system/issues/20)).
- **Semantic claim verification**: The engine verifies structural citation coordinates and contracts (`validate`), not whether a cited turn semantically entails a node's claim.
