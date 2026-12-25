# Response-triggered growth: implementation and experiment status

The runner and approved Mechanism §9-3 amendment shipped in v3.17.0.
Automatic fork configuration remains an explicit per-instance choice.

The current change adds a same-harness fork runner to the existing growth supervisor.
It preserves the source model, Codex reasoning effort, source working directory, tool
definitions and approval policy or permission mode, and narrows what the tools may do
(see [Fork tool restriction](#fork-tool-restriction-85)). It requires a matching native
CLI version and confirmed subscription authentication before inference. Codex uses `exec fork`; Claude uses
`--resume --fork-session`. Since v7.1.0 the fork keeps its session, because a review that saved
something gets one follow-up about the scope brief. OSK deletes Claude's fork session after the
run; Codex keeps the fork's thread. Maintenance processes retain the
existing `OSK_GROWTH_WORKER=1` exclusion from conversation tracking.

Codex Desktop sources (native `source=vscode` plus `originator=Codex Desktop` or
`originator=codex_work_desktop`) do not fork:
see [Codex Desktop sources no longer fork](#codex-desktop-sources-no-longer-fork-2026-10).
The source model is never replaced.

Because cache-preserving background forks depend on the originating host's request prefix,
Codex CLI and Codex Desktop carry separate harness grades: **Grade A** covers Claude Code
(both CLI and desktop Code tab) and interactive Codex CLI (`codex exec fork`, whose cache reuse is open in [#588](https://github.com/lpaiu-cs/osk-system/issues/588));
**Grade B** covers Antigravity (`agy` cold background review, no parent KV-cache reuse),
and Kiro and OpenCode 2 (in-session review); **Grade C** covers Codex Desktop (`DESKTOP_OFF` — hooks and
capture work, while both background forks and in-session review stay off in favor of
separate periodic `growth` runs).

Each fork is limited to its original conversation's frozen review snapshot. The daily
Domain queue remains separate. The existing 600-second process-tree deadline, final
packet parser and stored body/source/hub receipt checks are reused. A failed attempt
does not advance the integration review cursor. The response counter and the review
cursor are deliberately separate.

## Execution boundary

Successful final answers count once per native turn/message ID. On the ninth Stop,
the hook detaches a supervisor and returns. The supervisor waits up to five seconds
for the final native record, captures completed dialogue, and selects the oldest
unreviewed rounds from that conversation, at most fifteen. Nine is how often a review
runs, not how much it reads: after a failed review or an interrupted turn more than nine
rounds wait, and a nine-round review would stay that far behind for the rest of the
conversation. Tool requests, intermediate questions,
failed/aborted turns, duplicate notifications and Claude sidechains do not count.
In Claude Code an answer can start without a prompt: another session's message, a scheduled
wake-up or a compaction summary. It counts, and it is a round without the user's words.
Rounds an earlier engine tracked keep their boundaries.
SessionStart/UserPromptSubmit establish the initial baseline; input adds zero to the
Stop counter. Its separate input counter advances once per user turn, including in background
mode, so losing CLI access cannot restart the fallback's overdue work at zero. A message sent
during an answer carries the running turn's ID and joins that turn. Resume retains
both counters. Enabling the feature does not replay all old answers.

Rewinding a conversation preserves its completed reviews, citations and cumulative
Stop count. Only turns the host identifies as withdrawn leave the active review range.
The next review can compare the replacement with earlier evidence in `rewind_context`.
Codex counts completions on the conversation's own pages, excluding the declared fork
parent. Claude Code keeps earlier messages in the transcript and marks a rewind.
Antigravity can reuse a step number, so the counter tracks repeated inputs at that
step and counts a replacement once, even across repeated reads.

Start/input hooks never wait on the CLI: a detached worker they start runs the local
authentication/version queries (at most every 10 minutes, 30 s per query), with no
inference, and the hooks read its last verdict — the fork route until it first answers.
Under load `auth status` alone took over 8 s and the input hook hit its 10 s limit (#192).
No hook reads the transcript: the start, input and in-session Stop hooks hand its capture
to the same worker when its size or time changed (a forking Stop's supervisor captures it).
SessionStart only pins the conversation's landing and shows the waits as of the last capture. Missing
configuration, a missing CLI, logout, uncertain subscription auth, version mismatch or
invalid settings route to in-session UserPromptSubmit 9/15 review with a warning. A host
turned off (`false` in `.osk/response-growth.json`) and a Codex Desktop source take the
`off` route instead: no fork and no in-session review. Codex
also requires a Git worktree or a project trusted in Codex `config.toml` under Codex's
normalized key, no active profile that sets a key the fork pins (provider, base URL,
effort, approval or sandbox), no `model_providers.openai` or `chatgpt_base_url` other than
the first-party one in any config layer (system, user, or project `.codex/` from the
project root down to cwd), a source model outside the `chatgpt-web/` bridge route, and a
native permission policy the fork can preserve or narrow once a final answer recorded it.
The fork pins `openai_base_url` to `https://chatgpt.com/backend-api/codex` and drops
`OPENAI_BASE_URL`, so a top-level local bridge or proxy is bypassed; each run folder keeps
its `argv.json`. Granular approval policies use TOML inline tables, not JSON objects. An
unknown approval policy, an external sandbox or an unknown sandbox field refuses the fork at
routing and again before inference (see below). A Claude fork runs
with the source conversation's permission mode (`permissionMode` in force at its last
final answer) passed verbatim as `--permission-mode`, with no extra bypass flag; a missing
or unknown mode, or one that changes before launch, refuses the fork. A switch after the
prompt writes no transcript row, so a Stop whose `permission_mode` differs also refuses. A switch
after nine unreviewed inputs surfaces the pending review immediately. Login recovery
restores Stop scheduling without resetting review state. Authentication is checked again
just before inference; failure there preserves the due Stop attempt for a later retry.
`response_growth_route` exposes the selected mode and reason in integration status.

The existing supervisor receives one Scope job including recovery instructions. It does
not select another conversation or a Domain batch. Busy execution defers work; native
IDs let a later Stop catch up. The daily run takes original turns only after the conversation has ended, reading just its unreviewed turns from the transcript. A new turn
or changed source metadata before launch refuses the fork without spending the Stop
attempt, preserving the pending review; native trailer rows written after Stop do not. Source movement
during execution also makes cumulative cache accounting unconfirmed. A harness upgrade
can require updating the configured native CLI path.

### Fork tool restriction (#85)

A fork reads the source conversation's untrusted text with the source's credentials. In
2026-10 measurements (63 forks) no fork used a tool outside the osk MCP, so the restriction
costs no function. It never changes the tool definitions or the Claude permission mode the
source used: either would turn the cached parent prefix (median about 450k tokens) into a
cache write on every fork.

- **Claude.** The `--settings` the fork already passes adds a PreToolUse hook that denies
  every tool call except `mcp__osk-system__*` and `ToolSearch` (which loads the deferred
  osk tools). The deny holds in every permission mode, `bypassPermissions` included; the
  model reads its reason and continues with the osk tools. `--tools`/`--strict-mcp-config`
  and a switch to `--permission-mode default` with `--allowedTools` were rejected: the first
  changes the tool definitions, the second may change the system prompt.
- **Codex.** The same deny rides in as a `-c hooks=…` PreToolUse hook. Codex runs it before
  every shell command, `apply_patch`, MCP tool and app connector (`mcp__codex_apps__*`), and
  spares only `mcp__osk_system__*` (Codex turns every character outside `[A-Za-z0-9_]` in a
  server name into `_`). Its `tool_search` never reaches the hook, so it needs no exception.
  Three details keep the hook from being skipped silently:
  - The matcher is a Rust regex, which has no lookahead, so it spells out every name that
    leaves the osk prefix.
  - The override carries the hook's own trust, `hooks.state.<session-flags key>.trusted_hash`.
    Codex hashes the normalized hook. `--dangerously-bypass-hook-trust` would also run untrusted
    project hooks in the source's folder.
  - `features.hooks=true` overrides a user who turned hooks off.
  - Preflight (routing and again before inference) asks native `app-server` `hooks/list` with
    the same hook overrides, in the source folder, without inference. The fork runs only if
    the hook is listed enabled and trusted under its own hash; otherwise the conversation takes
    in-session review. That covers what `-c` cannot win: a managed `allow_managed_hooks_only`
    (the hook is not listed), a user's disabled state for that key, a Codex change to the trust
    hash and a config Codex refuses to load. Profiles come only from `--profile`, which the
    fork never passes; a legacy `profile =` key fails the config load.
  The fork also runs with `sandbox_mode="read-only"`: if the hook were ever skipped, shell
  commands still could not write or reach the network, and under an approval policy of `never`
  a blocked command fails without asking. Tool definitions and the approval policy stay the
  source's. Read-only still reads the whole disk, so it narrows only the known source policies
  (`read-only`, `workspace-write`, `danger-full-access` and their write/network fields). An
  external sandbox or an unknown field, such as a read limit, refuses the fork as before.
  Per-server `approval_mode` was rejected: it denies only the servers it names. Any plugin
  server or app connector it misses stays open.

The daily growth workers start fresh, with no parent prefix to keep, and restrict their own
tools (Claude `--tools ""` with `--strict-mcp-config`; Codex `--sandbox read-only` in the
command [SETUP.md](SETUP.md) gives).

### 로컬 브리지·프록시

Tools such as codex-chatgpt-web write a top-level `openai_base_url` (for example
`http://127.0.0.1:17841/v1`) into Codex `config.toml`. The bridge's safety cannot be
verified from osk. The fork therefore bypasses it instead of trusting it: `-c openai_base_url`
pins the Codex backend and `OPENAI_BASE_URL` is dropped. Account, model and subscription
limits stay the source's. Settings that win over `-c` remain refusals, in every config
layer: any key the fork pins that an active profile sets, `model_providers.openai.base_url`
unless it names the backend, and a `chatgpt_base_url` other than `https://chatgpt.com/backend-api/`.
A `chatgpt-web/*` source model runs through the bridge's ChatGPT Web route, not the Codex
backend. It is refused by name at routing, before any native query. `osk fork doctor` shows these
facts and the routing verdict without writing state or settings. It does not install or remove a bridge.

### Codex paginated history

Desktop can resume the same conversation in a new rollout file whose `history_base`
names an ancestor and an exclusive byte offset. Capture and Stop counting follow
only that declared chain, checking the conversation identity on every page. They do
not combine nearby files or other tasks. Missing/ambiguous ancestors, cycles, foreign
identities and offsets inside a JSONL record remain errors; existing raw is retained.

Previously tracked turns, stored raw coordinates, hashes and review receipts keep their
order. A historical turn recognized later follows them for review and is not marked done.
Recovering a prefix before an existing Stop baseline adds no retroactive Stops. A
legacy empty baseline excludes ancestor completions once; a baseline that already
observed the full history continues counting subsequent completions normally. A
completed native compaction with no user input or assistant trace is maintenance,
not a missing dialogue round. User turns without a response still remain pending.
Native lookup errors remain visible, but rounds an older engine stored in raw remain in
both the review inventory and the scheduled catch-up queue.

## Codex Desktop sources no longer fork (2026-10)

In Codex 0.162 and later, Codex Desktop forks recompute the parent context on their first
request rather than continuing the parent's prompt cache.

Codex 0.162 sends each request's tool definitions as the first input item (`additional_tools`),
before the base instructions and the history:

- The Desktop serves its `codex_app` tools to its app-server over a pipe
  (`CODEX_APP_TOOLS_PIPE_PATH`). They are never deferred, so they sit in that first item. Outside
  the Desktop the server fails to start: "Codex did not provide CODEX_APP_TOOLS_PIPE_PATH". The
  parent's code-mode calls use `mcp__codex_app__*`; no fork request defines them.
- The Desktop also sets runtime feature flags that differ from the CLI (for example, `tool_suggest`
  is on in the CLI and off in the Desktop, adding `request_plugin_install` to the fork's first item).

Deferred tools (`multi_agent_v1`, MCP servers) are listed in the history's world state and replay
unchanged, but the app tools stay with the running Desktop.

A Desktop source therefore takes the `off` route: no fork and no in-session review. The scheduled
run integrates the conversation after it ends (Mechanism §9-4 3항). This holds without a
configured CLI too. Only the hooks' worker reads the transcript, which appears after the first turn.
It asks again as soon as the transcript exists, and its Desktop verdict outranks the missing CLI. An
instance can also turn a host off with `false` in `.osk/response-growth.json`. Codex CLI sources
keep forking.

Codex gives only an ephemeral root fork the parent's cache key: `prompt_cache_key` and the
`session-id` header (openai/codex#44862). A persistent fork sends its own thread ID and misses the
parent cache. Until v7.0.1 forks were therefore ephemeral and left no rollout. Since v7.1.0 they
are persistent, so a review may miss the parent cache ([#588](https://github.com/lpaiu-cs/osk-system/issues/588)).
This has not been measured again on current CLI versions.

OSK reads only whole-turn usage of a fork. Its first request holds at least the parent's last
request input (`context`). It misses at most the whole turn's uncached input. Each run's
`cache.first_request_floor` (1 − uncached ÷ context) is therefore a lower bound on the first
request's hit rate. Below 0.9 it cannot confirm a hit.

## Cache lifetime and limits

Current [OpenAI prompt caching documentation](https://developers.openai.com/api/docs/guides/prompt-caching)
states that GPT-5.6 and later use a default/minimum 30-minute lifetime after the most
recent write or reuse. Older models' in-memory caches typically last 5–10 idle minutes,
up to an hour. This API documentation is not a measured subscription-app TTL guarantee.

[Claude's documentation](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
describes a default five-minute cache and optional one-hour cache. Lifetime starts at
request start, so generation time consumes it. Our Max CLI experiment actually reported
one-hour writes; we did not run a timed expiry test. Reuse refreshes lifetime.

Stop-triggering avoids waiting for the next user input but cannot guarantee a hit.
Model, rendered system/tool/message prefix, thinking settings and execution environment
must agree. A fork inherits conversation context even though extra raw reads are bounded.
A miss can therefore process the full inherited context. This is not a nine-round total
token cap. Whole-worker cache usage also includes self-reuse during its own tool loop;
it alone does not prove first-request reuse of the parent.

References: [Codex hooks](https://learn.chatgpt.com/docs/hooks),
[Codex app-server](https://learn.chatgpt.com/docs/app-server),
[Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[Claude CLI reference](https://code.claude.com/docs/en/cli-reference),
[Claude authentication](https://code.claude.com/docs/en/authentication).
