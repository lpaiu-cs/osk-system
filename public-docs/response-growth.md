# Response-triggered growth: implementation and experiment status

The runner and approved Mechanism §9-3 amendment shipped in v3.17.0.
Setup enables background review by default for Claude Code, Codex Desktop, interactive
Codex CLI and Antigravity. An explicit opt-out is preserved. The fork requires a matching
native CLI and verified subscription login. It keeps the source model, working directory
and reasoning effort (up to `xhigh`), and restricts tool use ([details](#fork-tool-restriction-85)).
Maintenance processes set `OSK_GROWTH_WORKER=1` to exclude the review from conversation tracking.

Claude Code and both Codex apps support background forks with parent cache reuse (Grade A).
Claude uses `--resume --fork-session` and removes its temporary session after the review.
[Codex keeps a temporary fork open](#codex-review-and-cache-usage) for follow-up turns.
Antigravity uses a cold background review, while Kiro and OpenCode 2 review in-session (Grade B).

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
turned off (`false` in `.osk/response-growth.json`) takes the
`off` route instead: no fork and no in-session review. Codex
also requires a Git worktree or a project trusted in Codex `config.toml` under Codex's
normalized key, no active profile that sets a key the fork pins (provider, base URL,
effort, approval or sandbox), no `model_providers.openai` or `chatgpt_base_url` other than
the first-party one in any config layer (system, user, or project `.codex/` from the
project root down to cwd), a source model outside the `chatgpt-web/` bridge route, and a
native permission policy the fork can preserve or narrow once a final answer recorded it.
The fork pins `openai_base_url` to `https://chatgpt.com/backend-api/codex` and drops
`OPENAI_BASE_URL`, so a top-level local bridge or proxy is bypassed; the run folder holds
`argv.json` until cleanup. A daily run removes known artifacts 24 hours after completion, or 30 days
after a failed run, and preserves [evidence still in use](growth-ledger-design.md#원문과-파일-보존). Granular approval policies use TOML inline tables, not JSON objects. An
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

The fork receives one Scope job including recovery instructions. Its snapshot contains
only the original conversation. Busy execution defers work. Native
IDs let a later Stop catch up. The daily run takes a conversation's finished turns once its oldest unreviewed
request is twelve hours old, even while the conversation goes on, and reads just those turns from the transcript. A new turn
or changed source metadata before launch refuses the fork without spending the Stop
attempt, preserving the pending review; native trailer rows written after Stop do not. Source movement
during execution also makes cumulative cache accounting unconfirmed. A harness upgrade
can require updating the configured native CLI path.

### Recovery of an overdue conversation (#653)

After recording the original review and releasing its lock, the detached worker
can start a separate subscription session in the vault. If this device has gone
24 hours without a completed chat review, a new successful final answer before
the ninth Stop also qualifies. These early checks scan at most hourly per harness.
The worker uses the current verified CLI and model. It inherits neither chat's
session. An old transcript's CLI version is irrelevant to this fresh session.

Only other conversations from the same local vault and harness with a readable
source and completed capture qualify. The daily twelve-hour rule applies. Old
automatic Desktop exclusions and failed reviews take priority over deferred
reviews, then short chats. Explicit off and in-session settings stop recovery.
The worker rechecks the oldest pending turn under the shared execution lock
before selecting up to nine turns. It runs no other queue. A normal receipt
closes only the reviewed range.

Codex and Claude Code share one extra attempt per rolling 24 hours per device
and vault. OSK requires ordinary Codex allowance and both five-hour and weekly
usage below 90%, or a Claude weekly reading below 90% from an unexpired window.
Unknown limits stop recovery. A failed range waits two, four, then seven days.
The local clock stores timestamps, outcomes and hashed retry keys. The existing
growth ledger reports usage and results under `invocation=recovery`. This work
does not count as a daily run or activate a second scheduler.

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

## Codex review and cache usage

The Stop worker launches a dedicated `codex app-server` with the same preflighted CLI,
subscription provider, read-only sandbox, tool restrictions and MCP settings as the CLI fork.
It calls `thread/fork` at the last completed turn with `ephemeral=true` and `excludeTurns=true`.
The child can reuse the original session’s cache routing. The review, any request to repair
an unreadable result and the scope brief follow-up use `turn/start` on that same child.
The worker closes the server after the review. If the server rejects the fork protocol
before inference, the worker can use the persistent `exec fork` and `exec resume` path.
It never restarts a submitted turn because of a cache miss.

The run records the actual server invocation in `app-server.json` and child usage from
`thread/tokenUsage/updated`. The first request’s hit rate is `cache.first_request_hit`.
When only CLI cumulative usage is available, subtract the parent baseline and report a
lower bound in `cache.first_request_floor`. The 90% line labels low-hit requests in
cost reports. It never controls review eligibility, completion or retries. Missing cache
telemetry also leaves review and receipt checks unchanged.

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
