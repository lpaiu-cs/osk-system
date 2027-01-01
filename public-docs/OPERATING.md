# Operating & Troubleshooting Guide

This is the concise English operational reference for running, checking, and troubleshooting an `osk-system` vault. For step-by-step first-time setup see [GETTING-STARTED.md](GETTING-STARTED.md); for the full Korean operator manual see [SETUP.md](SETUP.md); for the 1-page governance summary see [GOVERNANCE-SUMMARY.md](GOVERNANCE-SUMMARY.md).

## macOS verification

On December 12, 2026, we checked one Apple silicon Mac running macOS 26.5
with case-insensitive APFS and Python 3.12.4. The existing v6.2.7 installation
provided the daily-use observations. Installation, file changes and upgrades
ran in disposable vaults.

| Check | What we observed |
|---|---|
| Existing installation | Codex and Claude Code had run all three hooks. A session start was followed by an MCP `overview` call for the same project. The sync LaunchAgent was running and its latest cycle succeeded. |
| Connection diagnostics | `doctor` reported zero failures and seven warnings on the existing installation. Three concerned unobserved Kiro hooks, two concerned newer host versions, one concerned Claude background review login and one concerned a pending date migration. |
| Fresh v6.2.8 installation | Setup registered Codex in a temporary home. A second plan found no changes. A client connected over stdio, listed 13 tools and called `overview` and `search`. |
| Capture and diagnostics | We invoked the installed SessionStart, UserPromptSubmit and Stop commands with a synthetic Codex conversation. The background worker captured one completed turn without error. All 22 vault checks passed. The fresh profile still required user trust for the hooks in Codex. |
| APFS and local sync | The daemon committed creation, atomic replacement and deletion of a Korean filename. NFC and NFD spellings resolved to the same file. A second daemon could not acquire the lock. A separate FSEvents observer saw renames and removal. The daemon itself polls Git. |
| Upgrade from v6.2.7 to v6.2.8 | The upgrade suite passed 35/35 checks with `00_Scope` and 37/37 with `= Scope`. A repeat update applied zero files in both layouts. |

These checks cover one Mac. They do not establish long-term reliability on other
Macs, Intel or case-sensitive volumes. The isolated sync test had no remote.
Kiro had registrations but no observed hook runs. On a new Codex install, trust
the hooks in `/hooks`. Send **Verify OSK activation** as the first message in a new
conversation. After the reply finishes, run
`python _governance/_engine/scripts/setup.py doctor --harness codex --verify` to
check all three hooks, the MCP call and capture of that first turn.

To repeat the upgrade checks, use a development checkout of `v6.2.8` with
both release tags and dependencies installed. The suite creates temporary
repositories and uses synthetic records.

```sh
OSK_MATRIX_CELLS='v6.2.7/00_,v6.2.7/=' OSK_MATRIX_CANDIDATE=v6.2.8 \
  .venv/bin/python _governance/_engine/tests/test_upgrade_matrix.py
```

## 1. Vault layout at a glance

```text
<vault>/
  00_Scope/                 Project-scoped knowledge (one cluster folder per scope)
    Workbench/
      _ledger/              Append-only operational ledgers (never edit by hand)
      _scope_memory/        Shared per-scope memory notes (<= 1,500 chars each)
  00_Domain/                Cross-project, domain-level knowledge
  00_Person/                User-specific preferences, records, and personal context
  _cited/                   Append-only cited conversation rounds (never returned by search)
  _governance/              Governing documents + engine (_governance/_engine/)
  .osk/                     Device-local state, recovery backups, config, and search caches (not committed to Git)
    search-lexical.sqlite3  Rebuildable lexical BM25 + centrality cache (auto-maintained)
    search-vectors.sqlite3  Rebuildable opt-in local semantic vector cache (Ollama bge-m3)
    txn/                    Update transaction manifest & pre-image backups (preserve for `recover.py`)
    roots.json              Device-local external root mount paths (preserve; not auto-rebuildable)
    config.json             Optional device-local upstream/update settings (preserve)
```

> **Rule of thumb:** Markdown files in `00_Scope/`, `00_Domain/`, `00_Person/`, `_cited/`, and `_governance/` are the source of truth. Inside `.osk/`, only the derived search caches (`search-lexical.sqlite3`, `search-vectors.sqlite3`) are safely rebuildable — never wipe `.osk/` wholesale, because `.osk/txn/` holds pre-image backups required to recover interrupted updates and `.osk/roots.json` / `.osk/config.json` hold device-local user configuration.

## 2. Everyday CLI commands

Run commands from the vault root using the vault's `.venv` Python (`PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli <cmd>`, or on Windows PowerShell `$env:PYTHONPATH="_governance/_engine"; .venv\Scripts\python.exe -m osk.cli <cmd>`):

### Daily core
| Command | Purpose |
|---|---|
| `doctor` | Read-only check of harness MCP/hook registration, hook delivery, engine version, and fork readiness |
| `doctor --vault` | Read-only check of vault health: pending migrations, validator status, search indexes, review backlog |
| `doctor --migrate` | Plan and apply pending vault migrations (two-step confirm: exit code 2 to preview, re-run to apply) |
| `status` | Summary of node count, protected region changesets, effective delegations, and update availability |
| `search "<query>" [-k N]` | Lexical BM25 search (automatically combined with local `bge-m3` vectors if prepared) |
| `search-index` | Prepare or refresh the opt-in local semantic vector index (requires local Ollama + `bge-m3`) |
| `validate` | Run the full global validator suite (duplicate IDs, topology, ledgers, broken files, surface lint) |
| `rechecks` | List nodes whose upstream evidence changed and need rechecking |
| `rename <old> <new>` | Rename a node within its cluster and automatically rewrite incoming links and hub entries |
| `update` | Check or apply an official `osk-system` release (delegates to `osk.update`) |

### Governance & protection (`[user-only]`, interactive terminal)
| Command | Purpose |
|---|---|
| `protect <region>` / `unprotect <region>` | Protect or unprotect a folder region |
| `approve <region>` / `revert <region>` | Approve pending changesets into the accepted snapshot, or revert to the last accepted snapshot |
| `validators [--activate\|--deactivate RULE]` | Inspect or toggle optional validator rules |
| `roots show\|declare\|retire\|mount\|unmount` | Manage external file roots (declarations sync; local mount paths stay device-local) |
| `routing show\|bind\|unbind\|primary\|keep` | Inspect or edit project-to-scope bindings and primary scope |

### Workflow, automation & one-time migrations
- **Workflow / automation:** `tidy` (settle evicted scope memory lines), `growth` (periodic Scope -> Domain review), `organization` (hub/reference cleanup), `integration` (conversation review queue), `fork doctor` (background fork readiness), `sm` (scope memory CLI).
- **One-time migrations:** `doctor --migrate` (old formats: non-node `derived-from`, old-place and `.md` cited records, the `## 근거` and `## Evidence` headings), `store-reconcile`.

Run `python -m osk.cli --help` to see all layers and subcommands.

## 3. Search & local indexes

- **Persistent lexical index (`.osk/search-lexical.sqlite3`):** Built and incrementally updated automatically on `search`. Unchanged sealed files are verified via `(path, mtime_ns, size, symlink target, metadata signature)` without reparsing Markdown, while racy-window, future/clock-skew, and transient I/O-failed files stay unsealed and re-check on the next open. Corrupt SQLite files, schema/version mismatches, and missing tables or `meta` keys auto-rebuild under a local lock on the next open; query-time corruption marks the cache for rebuild on the next open, and truncated/out-of-range row BLOBs auto-rebuild when that row is next modified or deleted. If the filesystem is read-only or the DB is transiently locked (`SQLITE_BUSY`), search falls back to in-memory BM25 without discarding a healthy cache.
- **Opt-in local hybrid semantic search (`.osk/search-vectors.sqlite3`):** Requires local [Ollama](https://ollama.com/) with `ollama pull bge-m3`. Run `python -m osk.cli search-index` once; afterwards small edits refresh inline during search, and lexical top-3 order is always preserved while semantic matches fill up to top-8. Check status anytime with `doctor --vault`.

## 4. MCP surface overview (14 tools)

- **Read:** `search`, `read_node`, `read_cited`, `overview`, `run_validators`
  - Start read-only memory questions with `search(session=...)`. Call `read_node` before applying rules/formats or quoting body details rather than relying on the 1-line `summary`.
  - Call `overview(session=...)` once before the first write in a session (or when you need `clusters`, `hub_tree`, `open_cases`, or folded hook sections via `include`).
- **Write:** `create_node` (requires prior `search` in the session), `update_node` (`old_text`/`new_text` anchor edit preferred; full `body` requires `expect_hash`), `rename_node`, `move_nodes`, `move_cluster`, `delete_node` (moves one node the user asked to delete to `.trash/osk/`, which Git ignores; move the file back to restore it)
  - Set `drafter` to the model that wrote the draft. If someone else decided the content, set `author` separately. Use `user` for the user, `agent` for an agent whose model is unknown, and `unknown` for an unidentified party. Both fields are trimmed and lowercased. Harness names like `claude` and `codex` are invalid.
  - `distill.sources` accepts either full `round_ref` paths or unambiguous short `cite_round` coordinates (e.g., `"3cb03a1b#1"`).
  - Write validation collects all contract, topology, observation-line, and distillation violations in a single response (`violations`) so callers can fix everything in one retry.
- **Cite & session state:** `cite_round` (returns `round_ref`, `coordinate`, and a copy-ready `observation_line` for `# Observations` or `# 관측`), `scope_memory`, `record_candidate`.
  - `record_candidate` only raises a conflict candidate. Dismissing, docketing and adjudicating go through the `osk case` command (`dismiss`, `docket`, `adjudicate`), which asks for no confirmation, so run it when the user asks; when candidates are waiting, `overview` returns `case_candidates` and the session-start hook says so — relay it to the user.

## 5. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `doctor` cannot confirm delivery | The project key alone does not confirm that the agent received the hook | Send **Verify OSK activation** in a new conversation and follow the verification steps in [Getting started](GETTING-STARTED.md) |
| `StaleEngineError` on MCP write | The loaded engine differs from the one on disk | Check `overview` after the update finishes. If the engine stays stale, reconnect the OSK MCP server. |
| `create_node` rejected with `violations` | One or more contract/distillation rules failed (all violations are returned together) | Fix every listed violation in one retry; copy `observation_line` from `cite_round` for `# Observations` entries |
| `search-index` or semantic search falls back to lexical | Ollama is offline, `bge-m3` is missing, or the model digest changed | Start Ollama, ensure `bge-m3` is pulled, and re-run `python -m osk.cli search-index` |
| Corrupt local cache in `.osk/` | Power loss or interrupted write in `.osk/*.sqlite3` | Lexical cache auto-rebuilds on next `search`; for vectors re-run `osk.cli search-index` (or delete `.osk/search-*.sqlite3`) |
| `update_node` reports missing fields | An existing note lost metadata or a file has yet to be registered | For a missing summary alone, supply `summary`. Otherwise preview [single-note recovery or registration](OPERATE-AGENT.md) with `osk doctor --repair frontmatter --plan` and UTF-8 JSON such as `{"name":"Hand note"}` on stdin. |
| `validate` reports broken files or duplicate IDs | Manual edit created invalid YAML frontmatter or copied a node file | Fix the file's frontmatter or remove the duplicate copy after comparing contents; never edit ledgers under `_ledger/` |
| Windows hook fails on paths with spaces or `& % $` | Shell quoting differences across Git Bash, PowerShell, and `cmd.exe` (especially Antigravity) | Move the vault to a plain path such as `C:/osk/my-vault` and re-run `setup.py --apply` |

## 6. Updates & backups

Back up the vault first, using a private remote if you have one. Preview the
update, including any intermediate releases and changes to `_governance/`.

```bash
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.update
```

After reviewing the changes, run the same command with `--to vX.Y.Z --apply`
using the exact tag you reviewed. A verified official release can apply
immediately. Omitting `--to` requires confirmation even with a configured
`pin`. If the updater reports `approval_required: true` (exit 2), review
the plan and repeat the same command once within an hour only if you agree.
The v6.3.0 updater always asks. Reconnect the OSK MCP server once when
upgrading from an engine without worker reload support. For
`worker_reload: pending`, call `overview` on the existing connection and
check for `worker_reload: reloaded` and `engine_stale: false`.
See [UPGRADING.md](UPGRADING.md) for version-specific migration notes.
