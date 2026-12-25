# Governance Summary (Non-Normative English Overview)

> **Canonical authority:** The governing texts in [`_governance/`](../_governance/) are written in Korean and remain the sole normative authority. This page is a concise 1-page English orientation; for the on-disk file and ledger schema see [FORMAT.md](FORMAT.md).

`osk-system` separates **rules that organize memory** (`_governance/`) from **the memory being organized** (`00_Scope/`, `00_Domain/`, `00_Person/`). Agents operate inside the MCP boundary; humans hold ratification, protection, and adjudication authority.

## The four governing documents

| Document | Role |
|---|---|
| [`_governance/Constitution.md`](../_governance/Constitution.md) | Core principles: user ownership, Spaces, nodes, reference topology, evidence, delegation, protected regions, conflict cases, and amendment rules |
| [`_governance/Bylaws.md`](../_governance/Bylaws.md) | Operational contracts: required frontmatter fields, `# Observations` / `# 관측` observation lines, cluster/hub hierarchy, and failure-as-hold rules |
| [`_governance/Mechanism.md`](../_governance/Mechanism.md) | Mechanical specs: file naming, IDs, KST timestamps, append-only ledgers, ordinary and review-only MCP tools, link syntax, recheck propagation, and secret filtering |
| [`_governance/Workbench-Contract.md`](../_governance/Workbench-Contract.md) | Operational Workbench scope (`_ledger/`, `_scope_memory/`, `transit/`), kept separate from citable long-term knowledge |

## Core principles in practice

1. **User ownership & local plain files.** Every knowledge node is a local Markdown file with a 6-field YAML header (`id`, `created`, `updated`, `author`, `drafter`, `summary`). The node's filename stem is its globally unique title; `id` is its permanent identity across renames and moves.
2. **Three knowledge Spaces + strict reference topology.**
   - `00_Scope/<project>/`: project-scoped knowledge. Nodes inside one scope **cannot directly reference another scope**; shared principles are distilled into `00_Domain/` and referenced there.
   - `00_Domain/<topic>/`: cross-project reusable knowledge. Domain nodes **cannot directly cite raw conversation turns** (`_cited/`); they derive from Scope/Domain nodes.
   - `00_Person/<area>/` stores personal records and the user's profile. Existing conversation reviews can record individual experiences. Periodic reviews interpret and organize them under Bylaws §4. The user may inspect, correct, exclude, stop or resume. Preserve the user's own writing and commissioned work.
   - Every cluster folder begins with a same-named **hub node** that links downward so every member node is reachable from its top-level hub.
3. **Separated evidence: nodes vs. observations.**
   - Node-to-node derivation goes in frontmatter `derived-from: [[Node Title]]`.
   - Non-node evidence (cited conversation rounds, local files, registered external roots, URLs) goes in a trailing `# Observations` section (also accepted as `# 관측`):
     ```markdown
     # Observations

     - 2026-12-03 · `3cb03a1b#1` — What this turn or source showed
     ```
     Full round provenance is tracked in `_ledger/provenance.jsonl` (queryable via `read_cited(node=...)`), so the observation section only needs human-readable highlights; reconfirming an existing claim uses `update_node(distill={key, sources, covered_by})` with zero `.md` changes.
4. **Search & rechecks.**
   - Search covers all knowledge Spaces (excluding `_governance/` and `Workbench/transit/`), ranking BM25 relevance multiplied by bounded recency, dependency centrality `D(v)`, and session scope locality (plus opt-in local `bge-m3` semantic RRF).
   - Work search includes journals and personal writing. Profile observations, statutes and indexes stay out of results. At most one relevant interpretation from an active profile appears as a hypothesis, matched by title and summary. It grants no authority to act.
   - Editing an upstream source marks downstream `derived-from` dependents as **recheck candidates** (`rechecks`), surfaced in `overview` and closed via `update_node(rechecked=...)`. A correction carries on to the next dependents until a check changes nothing; only a loop the daily review cannot settle goes to the user.
5. **Protected regions & human-only authority.**
   - The ordinary connection offers the 14 MCP tools in `Mechanism.md §6-2`. Single-chat, synthesis and organization reviews assigned the active profile also get `search_person`. They can **never** call `protect`, `unprotect`, `approve`, `revert`, or edit approval/root ledgers or the preserved signature/pin records.
   - Agent edits inside a user-protected knowledge cluster (such as `00_Domain/Principles/`) immediately apply to the working copy as a pending **changeset**, which remains pending until the user runs `approve` or `revert` in an interactive terminal.
   - `_governance/` is explicitly rejected on the MCP write surface (`cluster_gate.reject_governance`); governing documents and engine files update only through canonical release updates (`python -m osk.update`).
6. **Fail-closed, hold-and-report.**
   - Broken Markdown files, ambiguous duplicate names/IDs, stale running engines, and unreadable scans are never silently guessed around — writes refuse with explicit violations, and reads/validators isolate and report them.
7. **Conflict adjudication (`record_candidate` & cases).**
   - When an agent detects contradiction, duplication, competition, or delegation overlap between nodes, it records a candidate via `record_candidate` for human review rather than silently overwriting the other claim.
   - Candidates are disposed of with the `osk case` command, which asks for no confirmation — an agent acting on the user's instruction runs it too: `dismiss` (no case, the same basis is never raised again), `docket` (case number, case file, `conflicts` markers on the parties), and `adjudicate` with one of three verdicts — dismissed and revised remove the markers, coexistence swaps them for mutual links between the parties. Pending candidates surface in the session-start notice and `overview`'s `case_candidates`.
