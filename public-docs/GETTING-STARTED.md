# Getting started with osk-system

**English** · [한국어](GETTING-STARTED.ko.md)

**You can start without a GitHub account.** Install Git and Python 3.11+
on this device, then [create your local vault](#step-1-create-your-vault).
Open your own project folder or make one for a topic. [Step 5](#step-5-your-first-session)
checks the connection and shows how to save and find your first memory.

To try OSK in a disposable vault first, [follow a refund decision through to the customer reply it affects](#try-a-decision-change).

For more detail on any step, follow the links to [SETUP.md](SETUP.md), the
operator reference (in Korean).

## 30-second check

1. **Check the app.** Use Claude Code (CLI or desktop Code tab), Codex (CLI or Desktop), Kiro IDE, OpenCode 2 or Antigravity. OSK cannot track chats in Gemini web or mobile apps, Gemini Tasks, ChatGPT web or mobile apps, or regular Claude chat.
2. **Check the connection.** Open one project folder. In a new chat, send **Verify OSK activation** first. After the reply, [verify all five steps](#step-5-your-first-session). Search alone only proves that the tools are connected. Ask the agent to **Check OSK** if any step is missing.
3. **Check the timing.** Capture tracks completed turns. [Review](#concepts-in-five-minutes) decides what to save. To save a decision now, ask the agent to remember it and show you the note.

Ask **“Check OSK”** or **“Is OSK working?”** for the same list of apps and remaining steps shown after installation.
**Fork not connected** means tracking works while background review is unavailable.
If sign-in is recommended, ask **“Help me sign in to the CLI.”** Sign in
privately, then say **“I'm signed in”** so the agent can check again.
Keep passwords and verification codes out of chat.
For an older release such as v6.3.0 without this list,
ask the agent to check each app.

You can ask **“Always show OSK notices in English”** or **“Choose the OSK
language automatically.”** When automatic, OSK can use the language of your
installation request and adjust it during regular conversation reviews.
You can also ask **“Stop suggesting a project folder in Antigravity”** or
**“Bring back folder reminders in Antigravity.”** These choices apply to
this device. Other warnings and your saved conversations are unaffected.

## Before you start

- **`<vault>`** is the absolute path of your vault folder, such as
  `/Users/you/my-osk-vault` or `C:/osk/my-osk-vault`. On Windows, write it
  with forward slashes, which work in PowerShell, JSON and TOML without escaping.
  Pick a path **without spaces or shell special characters** such as `&`, `%` or
  `$`: hook commands are plain command lines, and such a path needs no quoting in
  any shell. On Windows, a folder such as `C:/osk` also avoids a user name that
  contains a space.
- **`my-app`** stands for one of your project repositories.
- **Shells.** Windows commands are for PowerShell. macOS/Linux commands are for
  bash or zsh. Commands that start with `.venv` run from the vault root.
- **There is no `osk` command.** You run the engine with the vault's own Python:
  `python -m osk.cli …` and `python -m osk.update …`. On Windows, typing `osk`
  opens the On-Screen Keyboard. Where SETUP.md writes `osk validate`, read it as
  `python -m osk.cli validate`.
- **Message language.** The engine uses English for tool descriptions,
  common hook messages and command output. Some diagnostics and setup
  instructions still appear in Korean. Existing Korean notes remain readable.

## What you get

- **A vault you own.** It is a Git repository of plain Markdown files. You can
  read it in any editor or explore it as a graph in Obsidian.
- **An MCP server with 14 tools.** Your agents use them to search, read and write
  knowledge *nodes*. The engine validates every write.
- **Hooks for Claude Code and Codex** (Kiro, OpenCode and Antigravity too). They do three things:
  - give each new session its project's memory;
  - track each finished turn of the conversation, without copying it into the
    vault;
  - schedule reviews that turn conversations into knowledge.
- **Changes you can review and undo.** For any folder you protect, the engine
  keeps the last snapshot you approved. Agent edits still take effect at once;
  the difference stays as a changeset that only you can approve or revert.
- **Optional extras.** Local hybrid semantic search via Ollama (`bge-m3`, `osk search-index`),
  Git sync to your private remote, background reviews on your Claude or ChatGPT
  subscription, and a knowledge-only Obsidian graph.

## Concepts in five minutes

**Vault and releases.** Your vault is an *instance* of the canonical repository,
<https://github.com/lpaiu-cs/osk-system>. The framework files (`_governance/`,
`public-docs/`) change only through releases, which you apply with `osk.update`. Do not
edit engine files, and do not `git pull` from the public repository.

**Spaces.** Knowledge lives in three top-level folders:

| Folder | Holds |
|---|---|
| `00_Scope/` | Knowledge tied to one project or activity, one folder per *scope* |
| `00_Domain/` | Knowledge that applies across projects, organized by topic |
| `00_Person/` | Your own records, and knowledge about you: preferences, goals, notes |

Vaults created before v3.21 may still use the old names (`= Scope` and so on).
That is supported; see [space-layout-migration.md](space-layout-migration.md).

**Scopes and session keys.** Each project gets a scope, such as
`00_Scope/my-app/`.

- The hooks use the repository name as the project key. In
  `~/code/my-app`, the *session key* is `my-app`.
- A Git worktree gets the name of its main repository. A folder outside Git gets
  its own folder name. Moving into a subfolder during a conversation keeps the
  key of the folder the conversation started in; entering another repository or
  a submodule below it takes that repository's key.
- If another, unrelated repository already owns that name, the hook gives you
  `my-app-<first 8 hex of your root commit>` instead. The owner is the
  repository that first used the binding; its root commits are recorded with it.
- A successful write with a project key adds the chosen scope to the project.
  The [primary scope](#what-bound-scope-means) determines the default destination.
- OSK skips project bindings in a one-off folder, in your home folder, Desktop,
  Documents, Downloads, a drive root or `~/.gemini/config` itself, and when
  Antigravity has no single workspace. Open a dedicated subfolder to group
  memories by project. You can still save notes by naming a destination
  (`space`) for each write. Omit `session` from `create_node` in these cases.

**Nodes, clusters and hubs.** A *node* is one Markdown file with a small header
that the engine validates. It records the following information.

- an id
- timestamps
- who decided the content (`author`)
- who wrote the first draft (`drafter`)
- a one-line summary of at most 80 characters

A node's title is its file name, and no two nodes in the vault share a title.
Nodes link to each other with `[[Title]]`, just as in Obsidian. A folder of nodes
is a *cluster*. Each cluster has a *hub*: a node with the same name as the
folder, written before any other node in it. Writes through MCP are validated.
Files you edit by hand are not checked until you run `validate`.

**Cited records.** The hooks track each finished turn of a conversation on this
device; the conversation itself stays in the harness's transcript. When a node
needs a turn as evidence, the agent cites it with `cite_round`: the engine copies
your message from the transcript into the root `_cited/` folder and keeps the
agent's answer only as its location and hash. Cited records are append-only, and
search never returns them. Nodes cite a round by its coordinate, such as
`<record path>#12`. Records that older releases wrote to `_raw/` stay readable.

**Scope memory.** Each scope has one short note of at most 1,500 characters. It
holds the lessons that matter right now, and the hooks inject it at the start of
every session. When the note is full, lasting knowledge moves into nodes. Lines
removed to make room are logged and settled later, which the hooks call *tidy*.
Settling means turning the line into a node, merging it into one, or discarding
it.

**Protected regions.** You can protect a folder with the CLI's `protect` command.
From then on, any change to it shows as `pending` in `status`, whether an agent
or you made it. It stays pending until you `approve` or `revert` it in an
interactive terminal. Agents cannot approve anything through MCP. This protects
against honest mistakes. It is not security against someone who can write to
your disk.

**Reviews.** A review goes over the conversation's new turns, which the agent
already has in context, and saves what matters as nodes or scope memory. It
cites only the turns those nodes need.

- Setup enables background review by default for Claude Code, interactive
  Codex CLI, Codex Desktop and Antigravity. With a ready CLI, a review runs every **9 successful
  final answers in one conversation**. Short chats do not count toward each other.
- Kiro, OpenCode and hosts using in-session review prompt the agent at your 9th message
  and remind it at the 15th if work remains.
- Cache hit rates help track review costs. A cache miss does not stop a review.
  A review may produce no new note.

**Ledgers.** The operational scope, `00_Scope/Workbench/`, holds the engine's
append-only ledgers in `_ledger/*.jsonl`. They record scope bindings, approvals,
updates and evictions. It also holds the scope memories in `_scope_memory/`.
Never edit these files by hand.

## Prerequisites

- **Python 3.11 or newer.** The installation steps use 3.12 in their examples.
  Use your installed version. For a command starting with `python`, you may
  need `python3` on macOS/Linux or `py -3.12` on Windows.
- **Git** to keep history on this device. You can use a local alias for
  your commits. No remote repository is required.
- **A supported app.** This guide walks through Claude Code and Codex.
  For [Kiro IDE](#optional-connect-kiro), [OpenCode](#optional-connect-opencode) or
  [Antigravity](#optional-connect-antigravity),
  you can use the same setup wizard.

## Try a decision change

Your shop shortens its refund window. Which customer-facing note still promises the old terms? You can try this before installing OSK for your own projects.

**Prepare a disposable vault.** You need Git, Python 3.11+ and a signed-in Claude Code CLI. In a folder outside your projects, run:

```sh
git clone --depth 1 --branch v7.3.0 https://github.com/lpaiu-cs/osk-system.git osk-demo
cd osk-demo
```

On macOS/Linux run `python3 -m venv .venv`, then `.venv/bin/python -m pip install -r _governance/_engine/requirements.txt`.

In Windows PowerShell, check that `py -3 --version` reports Python 3.11 or newer. Then create the environment and install the dependencies.

```powershell
py -3 -m venv .venv
.venv/Scripts/python.exe -m pip install -r _governance/_engine/requirements.txt
```

Save the following as `demo-mcp.json` in `osk-demo`. On Windows use `.venv/Scripts/python.exe` for `command`.

```json
{
  "mcpServers": {
    "osk-demo": {
      "command": ".venv/bin/python",
      "args": ["_governance/_engine/mcp_server.py", "--tools-only"],
      "env": {"OSK_VAULT_ROOT": "."}
    }
  }
}
```

Start Claude from that same folder. This session uses the demo's MCP configuration. It needs no private remote, hooks or background jobs.

```sh
claude --setting-sources project --strict-mcp-config --mcp-config demo-mcp.json
```

**Send these four messages in order**, in the same chat. Allow the `osk-demo` tools when Claude asks.

1. **Record the decision.**

   > This is a fictional shop. Use the osk-demo tools and skip citing this chat. Check the overview and search first. Create the project home note refund-demo in 00_Scope/refund-demo with session key refund-demo. I approve creating that space if the tool asks twice. Save a separate note titled “Refund window” in this project. Customers can request a refund within 30 days of purchase.

   You should see the project home and a decision note whose body says **30 days**.

2. **Write a reply that relies on it.**

   > Save another note titled “Refund reply” with the customer-facing sentence “You can request a refund within 30 days of purchase.” Set “Refund window” as its source using the derived-from relation. Show me the saved relation and whether the reply appears in the overview’s rechecks field.

   The reply points to `[[Refund window]]`. The overview omits `rechecks` when the list is empty, as it should be here.

3. **Change the decision.**

   > We now accept refunds within 14 days of purchase to match our payment provider’s window. Update the body and summary of the existing “Refund window” note. Leave the reply for me to review.

   Read the two notes side by side. The decision now says **14 days** and the customer reply still says **30 days**.

4. **Find what needs attention.**

   > Use the OSK overview to show me which note needs review and why. Read the two notes and tell me exactly what the customer would be promised today.

   In `rechecks.items`, look for `node` = `Refund reply`, `target` = `[[Refund window]]`, and `why` = `Evidence changed`. The reply still promises 30 days, 16 more than the current policy allows. You can inspect both Markdown files under `00_Scope/refund-demo/`.

   To see the same finding directly, run `sh osk-cli.sh rechecks` in the demo folder (PowerShell: `.\osk-cli.cmd rechecks`).

## Step 1: Create your vault

Use the [official v7.3.0 installation ZIP](https://github.com/lpaiu-cs/osk-system/releases/download/v7.3.0/osk-system-v7.3.0.zip).
GitHub’s **Code → Download ZIP** and **Source code** links contain the
development tree. You can use a newer `osk-system-<tag>.zip` from
[Releases](https://github.com/lpaiu-cs/osk-system/releases) if you use the
same tag in Step 2.

1. Extract the installation ZIP to a **new** folder, for example
   `C:/osk/vault` on Windows or `~/osk-vault` on macOS and Linux.
   Open a terminal there. Check that you see `release.json` and
   `_governance/`. Run `git init -b main`.
2. **Set a local author for the history.** If the archive includes
   `_governance/_engine/scripts/first_project.py`, run the command below.
   It fills in missing settings for this vault only.

   ```bash
   python _governance/_engine/scripts/first_project.py --vault-identity --apply
   ```

   **For v6.3.0**, check `git config --get user.name` and
   `git config --get user.email`. Run only the line for a missing value.
   Commit history will show this name and address. Your global Git settings
   stay as they are.

   ```bash
   git config --local user.name "OSK User"
   git config --local user.email "osk@users.invalid"
   ```

3. **Record the local starting point.** Stop if a command fails.

   ```bash
   git add -A
   git commit -m "Initialize osk-system v7.3.0"
   git log -1 --oneline
   ```

**Check** that the last command shows a commit. `git remote -v` should
print nothing on a local install. The notes and history are both on this
device. Keep a backup elsewhere in case it fails. For multiple devices
you can [add a private remote later](OPERATE-AGENT.md#add-a-private-remote-later).
Never push your vault to the public OSK repository.

## Step 2: Install the engine and record the release baseline

**Use the wizard for Steps 2 to 4.** Run this in the vault root for Codex CLI.
For other apps, replace `codex-cli` with `codex-desktop`, `claude`, `kiro`, `opencode` or
`antigravity`. Repeat `--harness` for multiple apps. On v6.3.0 use `codex`
for either Codex app.

```bash
python _governance/_engine/scripts/setup.py --harness codex-cli --interactive
```

The wizard prepares `.venv` and installs the dependencies. From v7.3.0, press
Enter at the daily review prompt to accept the default on a new vault's first
device. The task runs at 09:00 local time and can use your subscription even
with the app closed. Enter `off` or pass `--no-schedule` to skip it. Press
Enter at the Git sync prompt to leave sync off.

Setup reuses an existing command. With both apps selected and available,
the default is Codex alone. Choose `claude` for Claude Code alone or `auto`
to let Claude cover Codex usage limits. The wizard asks for each new
worker's model and reasoning effort. Press Enter to keep your current
settings. Missing values default to GPT-6.2 Sol with high effort for Codex
and Sonnet 5.6 with xhigh effort for Claude. Setup saves these choices in
the daily command. If it cannot register a task, it explains why.
Additional devices, reinstalls and updates keep existing settings.
See [setup options](SETUP.md#설치-도구-setup) to enable daily review later.

Background chat review has its own default on supported apps. Use
`--no-fork` for in-session review. This also turns off the extra overdue
chat review that Claude Code and Codex can run after a reply once per day.

Check that `release.json` names the version you chose to install. Review the
plan before answering `y` at `Apply this plan?`. The wizard backs up changed
configuration files, records the initial baseline for that version and
registers the MCP server and three hooks for your app. Follow the
`Next step` instructions, including hook trust in Codex. Continue at
[Step 5](#step-5-your-first-session) to open the first project folder
and check the connection. See the [setup tool](SETUP.md#설치-도구-setup)
for details.

For a direct install, replace `--interactive` with `--apply`. This installs
immediately on newer versions. Omit both flags for a preview. Before the
first install, a preview may only report a missing `.venv`. On older versions
such as v6.3.0, if setup returns exit code 2 with `approval_required: true`,
review the plan and repeat the same command within an hour if you agree.
Uninstall still requires this confirmation.

**Manual alternative.** If you used the wizard, skip to Step 5.

macOS/Linux:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r _governance/_engine/requirements.txt
export PYTHONPATH=_governance/_engine
.venv/bin/python -m osk.cli validate
```

Windows (PowerShell):

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r _governance\_engine\requirements.txt
$env:PYTHONPATH = "_governance\_engine"
.venv\Scripts\python.exe -m osk.cli validate
```

`PYTHONPATH` lasts until you close the terminal. Set it again in each new
terminal before you run `osk.cli` or `osk.update`, and run them from the vault
root. The MCP server and the hooks do not need it.

**Check:** the JSON printed by `validate` ends with `"verdict": "PASS"`.

Now record the release baseline. A fresh clone has no record of which release
its files came from. Recording it lets future updates tell release files apart
from local edits. The updater downloads the release from GitHub to compare.
Check that this vault's `release.json` names the version you chose to install.
Replace the example `v7.3.0` with that version. Omit `--apply` to review the
changes, including the rules and engine in `_governance`.

macOS/Linux:

```bash
.venv/bin/python -m osk.update --to v7.3.0 --apply
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.update --to v7.3.0 --apply
```

On a fresh copy, matching files appear under `rebaseline`. The updater records
their version. A verified release with no review exceptions applies in one
run on newer engines. If the updater returns exit code 2 and
`"approval_required": true`, review the plan and repeat the same command
within an hour only if you agree. This includes v6.3.0's updater.
See [Keeping up to date](#keeping-up-to-date).

The same update protects `_governance`. On a clean clone the plan shows
`governance.protect` as `"establish"`, and the confirmed update reports
`"governance_protected": "established"`. If governance files differ from the
release, the plan shows `"protect": "withheld"` and lists them under
`unattested`, and the update leaves the folder unprotected. Review those files,
then protect the folder yourself:

macOS/Linux:

```bash
.venv/bin/python -m osk.cli protect _governance
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.cli protect _governance
```

Confirm with `y` yourself in the terminal. This records the current files as the
initial approved state.

Commit the baseline in `00_Scope/Workbench/_ledger/update.jsonl` locally.
If you opted into automatic commits, the daemon can do this for you.

```bash
git add -A
git commit -m "Record osk release baseline"
```

**Check:** `.venv/bin/python -m osk.update` reports the selected version as
`current` (`v7.3.0` in this example). On Windows, use
`.venv\Scripts\python.exe -m osk.update`. `git status` is clean.
`osk.cli status` shows `"protected_regions": {"_governance": "clean"}`.

## Step 3: Connect Claude Code

Skip this step if you only use Codex.

**3a. Register the MCP server** at user scope, so every project can use it.

macOS/Linux:

```bash
claude mcp add --scope user osk-system -- <vault>/.venv/bin/python <vault>/_governance/_engine/mcp_server.py --harness claude
```

Windows (PowerShell):

```powershell
claude mcp add --scope user osk-system -- <vault>/.venv/Scripts/python.exe <vault>/_governance/_engine/mcp_server.py --harness claude
```

**Check:** `claude mcp list` shows `osk-system: … - ✔ Connected`.

**3b. Register the hooks.** The MCP server gives the agent tools, but it does not
install the hooks. Add the three events below to the `"hooks"` object in
`~/.claude/settings.json` (Windows: `%USERPROFILE%\.claude\settings.json`).
Create the file if it does not exist. If it already has hooks, add these entries
beside them instead of replacing them. On Windows, change `.venv/bin/python` to
`.venv/Scripts/python.exe` in all three commands.

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume|clear|compact|fork",
        "hooks": [
          {
            "type": "command",
            "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_session_start.py",
            "timeout": 30
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_prompt_submit.py",
            "timeout": 30
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/capture_stop.py",
            "timeout": 30
          }
        ]
      }
    ]
  }
}
```

The same scripts serve Claude Code and Codex. The `claude_` prefix in two of the
file names is historical.

Claude Code also uses `fork` for forked chats. If an older `SessionStart` registration
omits `fork` from its `matcher`, forked chats start without their saved memory. Review
the plan from `setup.py --harness claude`, then apply it.

**Check:** first, run the session-start hook by hand from one of your project
repositories. It prints what a new session there would receive. On Windows, run
it in Git Bash with `.venv/Scripts/python.exe`. PowerShell can add a byte-order
mark to piped text, which the hook rejects.

```bash
cd ~/code/my-app
echo '{"session_id":"hook-test"}' | <vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_session_start.py
```

The output is one JSON line containing `[osk session start — session=\"my-app\"]`:
session start, with the key `my-app`. For this made-up session ID it also ends
with a `native harness/transcript unavailable` diagnostic, which is expected.
Then start a **new** Claude Code session, because hooks load at startup. `/hooks`
lists the three osk entries.

## Step 4: Connect Codex

Skip this step if you only use Claude Code.

**4a. Register the MCP server.**

macOS/Linux:

```bash
codex mcp add osk-system -- <vault>/.venv/bin/python <vault>/_governance/_engine/mcp_server.py --harness codex
```

Windows (PowerShell):

```powershell
codex mcp add osk-system -- <vault>/.venv/Scripts/python.exe <vault>/_governance/_engine/mcp_server.py --harness codex
```

This adds an `[mcp_servers.osk-system]` table with `command` and `args` to
`~/.codex/config.toml`. Codex reads TOML, so do not paste `public-docs/mcp.json.example`
into it.

**Check:** `codex mcp list` shows `osk-system` with status `enabled`.

**4b. Register the hooks** in `~/.codex/hooks.json` (Windows:
`%USERPROFILE%\.codex\hooks.json`). If the file exists, add these entries to its
event lists instead of overwriting it. On Windows, use `.venv/Scripts/python.exe`
again.

```json
{
  "hooks": {
    "SessionStart": [{
      "matcher": "startup|resume|clear|compact|fork",
      "hooks": [{
        "type": "command",
        "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_session_start.py",
        "timeout": 30,
        "statusMessage": "osk: loading scope memory"
      }]
    }],
    "UserPromptSubmit": [{
      "hooks": [{
        "type": "command",
        "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_prompt_submit.py",
        "timeout": 30,
        "statusMessage": "osk: checking review cadence"
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "<vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/capture_stop.py",
        "timeout": 30,
        "statusMessage": "osk: capturing the finished round"
      }]
    }]
  }
}
```

Codex uses `fork` for side chats and other forks. Check both `hooks.json`
and the `[hooks]` table in `config.toml`. If your existing osk
`SessionStart` groups omit `fork`, leave them in place and append one group
with the same command and `"matcher": "fork"`. This preserves trust in the existing groups.
Skip this step if either file already covers `fork`. If only `fork` is registered,
run setup to add the missing sources for regular chats.
Codex skips new or changed hook definitions until you trust them. Open
`/hooks`, check the commands for the entries listed by setup and trust them
if correct. If setup added only `SessionStart (fork)`, review just that entry.
Open a new conversation to verify the change.

Run `codex features list` and check that `hooks` is `true`. The manual test in
Step 3b also prints your repository's session key for Codex.

**Check both hosts at once:** after you have opened a new session in each host,
run `doctor` from the vault root with `PYTHONPATH` set (Step 2):
`.venv/bin/python -m osk.cli doctor`, or on Windows
`.venv\Scripts\python.exe -m osk.cli doctor`. For Claude Code and Codex it shows
whether MCP and the three hooks point at this vault, when each hook last ran on
this device, and whether the agent called `overview` after the session started.
In Codex, check the specific event and matcher named by `doctor`. A missing
run record alone cannot establish whether the hook was trusted. If you see
`MCP attribution`, keep your tool permissions and check that the server
arguments end with `mcp_server.py --harness codex`. Restart Codex after editing
the arguments. The read-only check in Step 5 verifies the full connection.

## Step 5: Your first session

**Prepare one project folder.** Already have one? Skip the folder creation
commands and open a new chat in that folder. Otherwise pick a topic,
such as `Study`, and make a **new** folder outside
the vault and other repositories. If the helper is present, run it from
the vault root. It checks for name conflicts, creates the new folder
and makes its first local commit. Omit `--apply` for a preview.

```bash
python _governance/_engine/scripts/first_project.py --project "$HOME/Study" --apply
```

**For v6.3.0**, pick an unused folder name. From the vault check
`sh osk-cli.sh routing show --project Study` (PowerShell
`.\osk-cli.cmd routing show --project Study`). Choose a different name
if any scopes are listed. Run `mkdir "$HOME/Study"`, `cd "$HOME/Study"`
and `git init -b main` one at a time. Stop on any error. Repeat the
[local author check](#step-1-create-your-vault) in this new repository.
Run `git commit --allow-empty -m "Start Study"` and check `git log -1 --oneline`.

Open **one new conversation in that folder**. The examples below use
`my-app`. Substitute the key from your app's start hook, such as `Study`.

**Verify automatic capture.** Send **Verify OSK activation** as the first message.
The agent should call `overview` with the one-time value from the start hook.
Allow the tool if prompted. Once the reply ends, run this from the vault root.

```bash
python _governance/_engine/scripts/setup.py doctor --harness codex --verify
```

Use `claude`, `kiro`, `opencode` or `antigravity` in place of `codex` for the other hosts.
Check that the new conversation reported “MCP verified”. Together with
exit code 0, this confirms that all three hooks ran, the agent called MCP and OSK
captured the completed first turn in the same conversation. If capture is
pending, wait briefly and run the command again.

If a step is missing, ask the agent to **Check OSK**. It can [restore missing
hooks for one app](OPERATE-AGENT.md#restore-missing-hooks) with your consent.
Review any trust prompts yourself, then repeat this check in a new chat.

**Try your first memory.** In the same chat, give the agent one decision you
want to keep. For example, “Remember that I start studying at 7 p.m. Find the
note and show it to me.” Check that it reads the saved note back. The longer
walkthrough below uses a software project as an example.

**What the hook tells the agent.** In a repository with no binding yet, the
session-start text begins like this:

```text
[osk session start — session="my-app" · conversation="claude/<conversation ID>"]
…
Call `overview(session="my-app")` once before you write your first node in this session … No scope binding yet. Do not guess the destination …
```

`conversation` names this conversation (`codex/…` in Codex); the agent passes it
to `cite_round` when it cites a turn.

A `[osk review warning …]` explains why the agent will review in the
current chat.

This conversation's turns are tracked even before the scope is bound: tracking
writes nothing to the vault. When something is worth keeping, the conversation's
review decides which scope it belongs to (Bylaws §3 9), and the conversation's
first citation fixes its landing. Keep specifying `space` until the project
has a primary scope.

1. **Look around.** Prompt:

   ```text
   Call the osk overview tool with this session's key and show me the result.
   ```

   **Check:** on a new vault the result shows `"clusters": []` and
   `"session_scope": null`.

2. **Create the project's scope.** Prompt:

   ```text
   Search osk for "my-app" first. Then create this project's scope in osk: a hub node titled
   "my-app" in space "00_Scope/my-app", with a one-line summary and a short description of the
   project. Use this session's key.
   ```

   Since v5.6 an agent must call `search` at least once in a session before it
   writes a new node, so that it finds similar notes in other scopes first. On
   a new vault the search returns nothing; that is expected. If the agent skips
   it, `create_node` is refused with a message that starts
   `Call search on this topic before creating a node`; the agent searches and sends the request again.

   After the search, the first attempt is still refused on purpose, with this
   message:

   > `00_Scope/my-app` does not exist yet. … will create a new cluster

   The rules allow the first node to open this project's scope (Bylaws §3 9).
   The agent checks the destination and sends the same request again within
   one hour. If it asks you for confirmation, reply as follows.

   ```text
   Yes, create it. Send the same request again.
   ```

   **Check:** the result shows `"ok": true`, `"path": "00_Scope/my-app/my-app.md"`
   and `"bound_scope": "my-app"`.

3. **Record something.** Prompt:

   ```text
   Record in osk, as its own node in 00_Scope/my-app, that the test suite runs with `make test`.
   ```

   Specify `space="00_Scope/my-app"` until a primary scope is set. The engine
   links the new node by appending a `- [[title]]` line to the hub body.

   **Check:** the result shows `"ok": true` and `"placed": ["my-app"]`. This time
   `bound_scope` is `null`, because it only reports new bindings.

4. **Find it and read it.** Prompt:

   ```text
   Search osk for "test suite", then read the node you found and quote its body.
   ```

   **Check:** `search` returns the node's title and summary. `read_node` returns
   its `body` and a `hash`. The agent needs that hash only to replace a whole
   body; small edits use `old_text` and `new_text`.

5. **Save a lesson in scope memory** (optional). Prompt:

   ```text
   Add one line to the osk scope memory for 00_Scope/my-app: "Tests run with make test."
   ```

   **Check:** the result shows `"ok": true` and `"limit": 1500`.

6. **Confirm from the terminal.** Run these from the vault root with
   `PYTHONPATH` set.

   macOS/Linux:

   ```bash
   ls 00_Scope/my-app
   .venv/bin/python -m osk.cli search "test suite"
   .venv/bin/python -m osk.cli sm show --session my-app --space 00_Scope/my-app
   ```

   Windows (PowerShell):

   ```powershell
   Get-ChildItem 00_Scope\my-app
   .venv\Scripts\python.exe -m osk.cli search "test suite"
   .venv\Scripts\python.exe -m osk.cli sm show --session my-app --space 00_Scope/my-app
   ```

   **Check:** the folder lists the hub and the new node, and `_cited/` appears
   at the vault root once the agent has cited a turn. `search` returns the new node. `sm show` prints
   your scope-memory line. For a key that is not bound yet, or a scope memory
   that is still empty, `sm show` prints nothing and exits 0; that is not an
   error.

Commit the new files with `git add -A` and `git commit`, or let the sync daemon
do it. If you saved a line in item 5, the next session in `my-app` starts with
that scope memory. The injected block begins with
`[osk scope memory — 00_Scope/my-app · N/1500 characters · M free]`: N characters used
out of 1,500, and M characters still free.

### What "bound scope" means

- The binding is a row in `00_Scope/Workbench/_ledger/routing.jsonl` that maps
  the session key `my-app` to the scope `my-app`. A project key may bind to
  multiple scopes, with one designated as its primary scope — the default
  landing place for writes without `space` (set by review assignment or
  `routing primary`; pre-v5.2 bindings count as primary).
- Later writes with that key land in the primary scope without a `space`
  argument (nodes and scope memory; cited conversation turns live in the root
  `_cited/`), from any conversation, device or worktree of the repository.
- To write to another scope, pass `space` explicitly; that scope is added to
  the key's bound set. Knowledge useful beyond one project belongs in
  `00_Domain/`, and knowledge about you in `00_Person/`. Every session can
  write to both.
- Manage bindings with `routing bind`, `routing unbind`, and `routing primary`.
  Several repositories can share one scope: give the first write from each one
  the same `space`.
- Never use a conversation ID as the key. A UUID-shaped key is refused with
  `one-off conversation ID`, because the next conversation
  could never find that memory again.

### Hook messages you will see

| Starts with | Meaning |
|---|---|
| `[osk session start — session="…" · conversation="…"]` | Session start. Shows the session key and this conversation's `<harness>/<ID>`, the value `cite_round` takes, and asks the agent to call `overview`. `No scope binding yet` means "not bound yet". |
| `[osk scope memory — 00_Scope/… · N/1500 characters · M free]` | The scope memory: characters used out of 1,500, characters free, then its hash and full text. |
| `[osk review warning — <reason>. …]` | Background fork reviews are not running, for the reason given. Reviews happen in this session at user turns 9 and 15. Normal if you have not set up fork reviews. |
| `[osk conversation review — …]` | Fork reviews are on: one runs after every 9 successful final answers. |
| `[osk review cadence — user turn N]` | A review is due. At turn 9 the agent reviews along with its next tool call. At turn 15 it may spend a whole turn on the review. |
| `[osk capture pending — <error>. …]` | Tracking this conversation's turns is stuck. The wait and the count are kept, and turns 9 and 15 carry the review text as usual. If it continues, see `capture_blocked` in the CLI `status`. |
| `[osk conversation integration pending — …]` | This conversation's review queue, with instructions for the agent. |
| `[osk reference and organization review]` | Work to tidy links and hubs among this scope's nodes. |
| `[osk tidy — …]`, `[osk tidy work overdue — …]` | Evicted scope-memory lines waiting to be settled. An item is overdue after 14 days. |
| `[osk scope memory recovery pending — …]` | The scope memory hit its limit. The agent should prune entries or move them into nodes. |
| `[OSK info]` about a release | A newer release is available. Ask for the changes before [updating](#keeping-up-to-date). |
| `[OSK warning]` about the last check | OSK found issues during its last check. You can continue working. To request repairs, ask “Clean up OSK”. |
| Warning about missing replies | Keep the original chat and ask “Check OSK tracking in this chat”. |
| App connection warning | Ask “Show OSK app status” to see which apps are connected and what to do next. |
| Anything containing `diagnostic` | A hook step failed. Your work continues, and nothing was marked done. See [Troubleshooting](#troubleshooting). |

## Everyday commands

Run these from the vault root with `PYTHONPATH` set. Prefix each one with
`.venv/bin/python -m osk.cli`, or on Windows with
`.venv\Scripts\python.exe -m osk.cli`. Or use the launcher in the vault root,
which sets both for you: `sh osk-cli.sh validate` (Windows:
`.\osk-cli.cmd validate`). It also takes `update`.

| Command | Use it to |
|---|---|
| `validate` | Check the whole vault: node contracts, links and ledgers. Expect `"verdict": "PASS"`. |
| `status` | See protected regions (`clean` or `pending`), unsettled evictions, and scope-memory recovery. |
| `search "<words>"` | Search the nodes. Cited records are not searched. |
| `sm show --session <key>` | Print a scope's memory. |
| `tidy list` | List evicted scope-memory lines that are not settled yet. |
| `integration list` | List review work for a run outside the conversation: the unreviewed turns of conversations whose oldest unreviewed request is more than 12 hours old (read from this device's transcript), rounds an older release stored in `_raw/`, and reviews reopened after a stored round was corrected. Before that, a conversation reviews its own turns. |
| `protect <folder>`, `approve <folder>`, `revert <folder>` | Protect a folder, or accept or undo its pending changeset. These ask `[y/N]` and refuse to run without an interactive terminal. |
| `fork doctor` | Check whether fork reviews can run. Read-only. |
| `doctor` | Check the app connection, hooks and recent activity. This is read-only. |
| `doctor --vault` | Check notes, pending migrations and review work. The result is recorded on this device. Newer releases also report activity by app and signs of a backup. Verify a separate copy yourself. |
| `doctor --migrate --plan` | Preview pending moves and format changes. |
| `doctor --repair --plan` | Preview observation repairs and any background review blocks eligible for removal. |

**Check `doctor --help` first.** If it lists `--plan`, omitting that flag
**applies changes immediately**. Only `doctor --repair unsourced` moves lines
without a verifiable source into the body, where they stop counting as evidence.
Preview that choice with `doctor --repair unsourced --plan`.

On v6.3.0 use `doctor --vault` for inspection. When you want to apply a change,
follow the installed version’s instructions. If it asks for approval (exit 2),
review the plan before repeating the command.

## Optional: connect Kiro

Kiro also uses the three hooks and its conversation transcript. It has no subscription
fork, so conversation reviews run inside the session at turns 9 and 15 instead of in a
background fork. The `setup` of step 2 also connects Kiro when this device has it (a
`~/.kiro` folder or `kiro` on PATH). By hand, it takes the two steps below. The file
contents are in 'Kiro에 잇는다' in [SETUP](SETUP.md).

**Ka. Register the MCP server.** Add an `osk-system` entry to `mcpServers` in
`~/.kiro/settings/mcp.json`. Kiro has no registration CLI.

**Kb. Register the hooks.** Put the three hooks (SessionStart, UserPromptSubmit and Stop)
in `~/.kiro/hooks/osk-system.json`. Their commands call the same scripts as in 3b.

Kiro runs hooks **only in trusted workspace folders**. After trusting your
project folder, follow [Step 5](#step-5-your-first-session) with `--harness kiro`.

## Optional: connect OpenCode

OSK supports OpenCode 2. Plugins written for OpenCode 1 do not run in it, and OSK does not
support OpenCode 1. Like Kiro, it has no OSK background fork, so conversation reviews run
inside the session at turns 9 and 15.

**Oa. Run setup.** OpenCode has no command hooks. `setup` adds a small plugin in
`~/.config/opencode/plugins/osk-system/` that runs the three hooks and registers the MCP
server. The `setup` of step 2 connects OpenCode when this device has it (a
`~/.config/opencode` folder or `opencode` on PATH). It never edits your `opencode.json(c)`
or your other plugins. If you already registered `osk-system` there, the plugin's entry is
used while OpenCode runs, unless you turned yours off.

Then follow [Step 5](#step-5-your-first-session) with `--harness opencode`. What the plugin
does is in 'OpenCode에 잇는다' in [SETUP](SETUP.md).

OSK's start memory is stored with your message in OpenCode. **A file from `opencode session
export` includes it.** Add `--sanitize` to leave it out, and check a shared conversation
before you share it.

## Optional: connect Antigravity

Antigravity (the 2.0 app) also uses the three hooks and its conversation transcript.
Without `agy` CLI configured, conversation reviews run inside the session at turns 9 and 15
like Kiro; starting in v6.2, configuring the optional `agy` CLI in `.osk/response-growth.json`
runs isolated fresh-session background reviews every 9 Stop events using the exact source
model (without parent KV-cache inheritance; falls back to turns 9 and 15 when unconfigured or
ineligible). Select `--harness antigravity` in setup for the Antigravity app. The
`~/.gemini/config` directory alone cannot identify the app. For manual setup, follow
the two steps below. The file contents are in
'Antigravity에 잇는다' in [SETUP](SETUP.md).

**Aa. Register the MCP server.** Add an `osk-system` entry to `mcpServers` in
`~/.gemini/config/mcp_config.json`. Antigravity has no registration CLI.

**Ab. Register the hooks.** Put the three hooks (SessionStart, PreInvocation and Stop)
under the hook name `osk-system` in `~/.gemini/config/hooks.json`. Their commands call the
same scripts as in 3b. On Windows the commands are written without quotes, so the Python
and vault paths must not contain spaces or cmd special characters such as `&`.

Verify automatic capture in [Step 5](#step-5-your-first-session) with `--harness antigravity`.

## Optional: browse the vault in Obsidian

The graph can show only knowledge nodes, without cited records or governance
files. To set that up, preview the change first and then apply it. If Obsidian
has this vault open, close it first: Obsidian writes the same settings file
itself when you use the graph.

macOS/Linux:

```bash
.venv/bin/python _governance/_engine/scripts/configure_obsidian_graph.py --vault-root .
.venv/bin/python _governance/_engine/scripts/configure_obsidian_graph.py --vault-root . --apply
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe _governance\_engine\scripts\configure_obsidian_graph.py --vault-root .
.venv\Scripts\python.exe _governance\_engine\scripts\configure_obsidian_graph.py --vault-root . --apply
```

**Check:** the second command prints `"applied": true`. It changes
`.obsidian/graph.json`, which stays on this device (Git ignores it). If that
file already existed, the old version is saved beside it as
`.obsidian/graph.before-osk-<hash>.json`. Git does not ignore this backup, so
`git add -A` and the sync daemon commit it.

Then, in Obsidian, choose *Open folder as vault* and pick `<vault>`.

## Optional: sync the vault with Git

Sync is off by default. When enabled, the daemon commits changes on
`main` every 15 minutes. With no remote, that gives you local history.
It cannot recover a lost device.

With a [private remote](OPERATE-AGENT.md#add-a-private-remote-later), the
daemon also rebases onto `origin main` and pushes. This can transfer cited
messages as well as notes. Use your own private repository and restrict write
access to trusted devices and accounts. Sync also carries executable OSK updates.

- For remote sync, Git must be able to push without prompting.
- The daemon requires `SYNC_ENABLED=1`. The setup tool configures this.
- Start the daemon with the **absolute path** of `sync_daemon.py`. `osk.update`
  finds and restarts the daemon by that path. It cannot find a daemon that was
  started with a relative path.

**Using the setup tool.** Keep the app options you chose in Step 2.
Run `python _governance/_engine/scripts/setup.py --harness codex --sync`
for a preview. With no remote, add `--apply` to register the local commit
service. For remote sync, inspect `sync.origin` and **every** entry in
`sync.push`. Make sure each repository is private and yours. For a new or
changed remote, add `--apply --sync-targets ID`, replacing `ID` with the
exact `sync.targets_id` you reviewed. If a target changes, check again.
Older releases such as v6.3.0 omit this ID. Use `--sync --apply`, review
all destinations and follow the confirmation prompt before rerunning it.
The [setup tool](SETUP.md#설치-도구-setup) registers and starts the service.
The steps below describe manual setup.

Try one round first.

macOS/Linux:

```bash
SYNC_ENABLED=1 .venv/bin/python <vault>/_governance/_engine/sync_daemon.py --once
```

Windows (PowerShell):

```powershell
$env:SYNC_ENABLED = "1"
.venv\Scripts\python.exe <vault>/_governance/_engine/sync_daemon.py --once
```

**Check:** it prints `ok`. If there were uncommitted changes, look for
`sync: <date> <time> (daemon)` in the local history and, if connected,
on the remote. Without the variable, the daemon exits with
`Sync disabled — set SYNC_ENABLED=1 …`.

To keep the daemon running in the background:

- **macOS (launchd):**

  ```bash
  cp _governance/_engine/scripts/launchd/com.ltm-vault-daemon.plist.example ~/Library/LaunchAgents/com.example.ltm-vault-daemon.plist
  # Edit the copy: replace <REPO> with your vault path and <HOME> with your home directory.
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.ltm-vault-daemon.plist
  launchctl list | grep ltm-vault-daemon
  ```

  The log is `~/Library/Logs/ltm-vault-daemon.log`. The template's `PATH`
  assumes Homebrew on Apple silicon (`/opt/homebrew/bin`); on an Intel Mac, use
  `/usr/local/bin`. To stop it, run
  `launchctl bootout gui/$(id -u)/com.example.ltm-vault-daemon`. Do not just
  delete `SYNC_ENABLED` from the plist: the daemon would exit and launchd would
  restart it in a loop.

- **Linux (systemd user service):**

  ```bash
  mkdir -p ~/.config/systemd/user
  cp _governance/_engine/scripts/systemd/ltm-vault-daemon.service.example ~/.config/systemd/user/ltm-vault-daemon.service
  # Edit the copy: replace every <REPO> with your vault path.
  systemctl --user daemon-reload
  systemctl --user enable --now ltm-vault-daemon.service
  loginctl enable-linger "$USER"
  systemctl --user status ltm-vault-daemon
  ```

  Read the log with `journalctl --user -u ltm-vault-daemon -f`. To stop it, run
  `systemctl --user disable --now ltm-vault-daemon.service`. Do not just delete
  the `SYNC_ENABLED` line: the daemon would exit and systemd would restart it in
  a loop.

- **Windows:** the repository ships no Task Scheduler template. You can run the
  daemon in a terminal you keep open: use the command above without `--once`,
  and press Ctrl+C to stop it.

  For an always-on daemon, register a task that starts at logon. Task Scheduler
  has no per-task environment variables, so the task runs `cmd.exe`, which sets
  `SYNC_ENABLED=1` and starts the vault's `pythonw.exe` with the **absolute
  path** of `sync_daemon.py`. Run this in PowerShell, with your own `<vault>`:

  ```powershell
  $vault = "C:/osk/my-osk-vault"
  $run = "$vault/.venv/Scripts/pythonw.exe $vault/_governance/_engine/sync_daemon.py"
  $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument ('/c set SYNC_ENABLED=1&& start "" ' + $run)
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries
  Register-ScheduledTask -TaskName "osk-sync-daemon" -Action $action -Trigger $trigger -Settings $settings
  Start-ScheduledTask -TaskName "osk-sync-daemon"
  ```

  - Keep `1&&` together. A space before `&&` becomes part of the value, and
    the daemon exits with `Sync disabled`.
  - `start ""` lets `cmd.exe` exit at once, so a console window only flashes
    when the task starts. `pythonw.exe` opens no window.
  - `-AllowStartIfOnBatteries` lets the task start on a laptop that runs on
    battery.
  - `osk.update` finds this task by the path in its action, and starts it
    again after an update.

  **Check:** this command lists the running daemon. A venv Python shows up as
  two processes.

  ```powershell
  Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object CommandLine -like '*sync_daemon.py*' | Select-Object ProcessId, CommandLine
  ```

  To stop the daemon, run `Stop-Process -Id <ProcessId>` for the processes
  listed with your vault's path. `Stop-ScheduledTask` does not stop it,
  because the task ends as soon as the daemon starts. To remove the task, run
  `Unregister-ScheduledTask -TaskName osk-sync-daemon`.

## Background fork reviews

In v7, existing conversation reviews can also remember what they learn about you.
Periodic reviews look for patterns across experiences. New profiles appear in
`00_Person/User Profile/`. Existing profiles stay where they are. The notes
follow your vault's sync settings. Ask “What do you remember about me?” or “Stop reviewing
my profile.” [See how to check sources, correct a note or resume reviews.](UPGRADING.md)

In Claude Code, Codex Desktop and interactive Codex CLI, the Stop hook launches a temporary *fork*
after every 9 successful final answers. The fork keeps the conversation's
harness, model, working folder and permission mode. It reviews up to 15 turns
that have not been reviewed yet, and writes knowledge through MCP. It runs on
your **subscription** login. If the CLI is unavailable, signed out or fails the
version or containment checks, reviews fall back to the session with a warning.
Kiro and OpenCode also review inside the session.

With background reviews enabled, Codex and Claude Code can use your subscription
for **one more chat every 24 hours per vault on this device**. After a successful
review, a fresh session can review up to nine turns from another chat in the
same harness whose first pending request is at least 12 hours old. If no chat
review has finished here in 24 hours, a successful answer in a short chat can
also trigger this check. OSK skips this step when it cannot confirm available
quota. See `growth status` for the result. Choosing `--no-fork` also disables
these extra reviews.

Setup does item 1 by default for Claude Code, Codex CLI, Codex Desktop and Antigravity.
Specify the app with `--harness`. For example, to keep reviews in the session
for Claude Code alone, run `setup.py --harness claude --apply --no-fork`.
Replace the last flag with `--fork` to enable background review again.
For Claude Code and both Codex apps, ask “Help me sign in to the CLI”
to have the agent prepare the command in step 2 and run step 3 after you sign in.

1. **Tell osk which CLI to use.** Create `<vault>/.osk/response-growth.json`.
   Everything under `.osk/` stays on this device: Git ignores it. The file may
   contain the keys `claude`, `codex`, and `antigravity`, and each value is the
   absolute path of a native CLI (`antigravity` points to `agy`, which runs an
   isolated fresh session without KV-cache inheritance). For the Windows desktop
   apps, the paths look like this:

   ```json
   {
     "claude": "C:/Users/you/AppData/Roaming/Claude/claude-code/2.1.280/claude.exe",
     "codex": "C:/Users/you/AppData/Local/OpenAI/Codex/bin/0123456789abcdef/codex.exe",
     "antigravity": "C:/path/to/agy.exe"
   }
   ```

   - The fork runs only when the CLI's version equals the version that
     recorded the conversation.
   - With the Windows desktop-app paths shown above, osk switches to the sibling
     folder that holds the matching version, if one is installed. Any other path
     is used exactly as written.
   - To find the desktop-app paths, run these in PowerShell. Any listed path
     works; copy one per harness into the file, with forward slashes.

     ```powershell
     (Get-ChildItem "$env:APPDATA\Claude\claude-code\*\claude.exe").FullName
     (Get-ChildItem "$env:LOCALAPPDATA\OpenAI\Codex\bin\*\codex.exe").FullName
     ```

   - If you use a standalone `claude` or `codex` CLI (on macOS, Linux or
     Windows), register the absolute path of the binary you run. On macOS or
     Linux, `command -v claude` prints it; in PowerShell,
     `(Get-Command claude).Source` does.
   - Use `null` for a harness you want to keep on in-session review, including
     on later setup runs.

2. **Log the CLI in with your subscription**, using the same binary.

   - **Claude:** run `<claude> auth login` and choose your claude.ai Pro, Max,
     Team or Enterprise account. On Windows, run it in a normal PowerShell
     window, outside the app:

     ```powershell
     & "C:/Users/you/AppData/Roaming/Claude/claude-code/2.1.280/claude.exe" auth login
     ```

     The desktop app's login does not carry over to the CLI. An API-key
     (Console) login is refused.
   - **Codex:** run `<codex> login` and sign in with ChatGPT. Then
     `<codex> login status` must report `Logged in using ChatGPT`. A Codex fork
     also needs the project folder to be a Git work tree, or a project marked
     trusted in Codex's `config.toml`.

3. **Check that forks can run.** The `fork doctor` command is read-only and
   starts no model. Run it from the vault root with `PYTHONPATH` set (Step 2).

   macOS/Linux:

   ```bash
   .venv/bin/python -m osk.cli fork doctor --harness claude
   .venv/bin/python -m osk.cli fork doctor --harness codex
   ```

   Windows (PowerShell):

   ```powershell
   .venv\Scripts\python.exe -m osk.cli fork doctor --harness claude
   .venv\Scripts\python.exe -m osk.cli fork doctor --harness codex
   ```

   **Check:** the first line reads `claude: background` or `codex: background`.
   A line like `foreground — <reason>` names what to fix; see
   [Troubleshooting](#troubleshooting).
   - Without `--session`, `fork doctor` checks the folder you run it from, here
     the vault, so it does not see `my-app`'s Git status, Codex trust or
     `.claude` settings.
   - Add `--session <conversation-id>` to check one real conversation, in its
     own folder.
     - For Claude, the ID is the transcript's file name without `.jsonl`,
       under `~/.claude/projects/`.
     - For Codex, it is the ID at the end of the `rollout-….jsonl` file name,
       under `~/.codex/sessions/`.
   - Add `--json` for the full report.

**Bridges, proxies and API keys.** The fork always removes `OPENAI_API_KEY`,
`CODEX_API_KEY`, `OPENAI_BASE_URL`, `ANTHROPIC_API_KEY` and
`ANTHROPIC_AUTH_TOKEN` from its environment.

- **Codex.** The fork pins the official backend,
  `https://chatgpt.com/backend-api/codex`, so it bypasses a local bridge or
  proxy set as the top-level `openai_base_url`. It refuses to run if any config
  layer sets one of the following. The layers are the system file, your
  `~/.codex/config.toml`, and each project `.codex/config.toml`.
  - an active profile that sets a key the fork pins;
  - a `model_providers.openai` base URL other than the official backend;
  - a `chatgpt_base_url` other than the official one.

  It also refuses a conversation whose model is a `chatgpt-web/…` bridge route.
- **Claude.** The fork refuses to run in either of these cases:
  - Your environment sets a non-first-party `ANTHROPIC_BASE_URL`, or
    `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` or
    `CLAUDE_CODE_USE_FOUNDRY`.
  - A `settings.json` (yours, or the project's `.claude/settings.json` or
    `.claude/settings.local.json`) sets `apiKeyHelper`, or puts an API key,
    base URL or provider switch under `env`.

`fork doctor` reports each of these. Fork results appear in `.osk/growth/runs/`.
To see one conversation's results, run
`.venv/bin/python -m osk.cli integration status --harness <claude|codex> --conversation <id>`
(Windows: `.venv\Scripts\python.exe`) the same way as `fork doctor`. For the
full design, see
[SETUP → 대화별 검토 훅](SETUP.md#대화별-검토-훅-최종-답변-stop-9회) and
[response-growth.md](response-growth.md).

## Keeping up to date

Choose the final version. When crossing a major version, the updater checks
each step and installs its first stable release internally. For example, choosing
`v6.1.4 → v7.2.3` installs `v7.0.0`, then its engine finishes the update to `v7.2.3`.
Within one major the update is direct. Offline, use the complete release tree
for both the entry and final releases. Preserve each tag's `release.json` and
every file it lists, including the original paths and bytes. Place the entry
directory (`v7.0.0/`) or `v7.0.0.tar.gz` beside the final bundle.
The new-install archive `osk-system-v7.0.0.tar.gz` omits upstream files
and cannot be used for updates.
For an older updater, use the engine from a verified, routing-aware release checkout
and point `OSK_VAULT_ROOT` at the existing vault.

You do not need to watch the releases page. Once a day, the session-start hook
and the MCP `overview` ask the canonical repository for its release tags
(`git ls-remote`; nothing from your vault is sent). When a newer release exists,
Claude Code and Codex show a warning such as
`New osk-system release v5.4.0 (this vault is on v5.3.0) — …`, ending with the link to
that release's notes, at every session start until the agent records that it
has taken the notice in. The agent does that by itself (`osk.update --ack`),
and the record reaches your other devices by sync. Tell your agent **“Update OSK”**
to see the version and changes, including intermediate releases and the rules
in `_governance`. After you review them, tell it which version to install.
[OPERATE-AGENT](OPERATE-AGENT.md) is the agent's own guide for this, and for
checks, features and removal. The
check runs in the background, so the notice appears from the session after the
check. To check right now, run `osk.update --check`, which only asks for the
tags. To turn the checks off, add `"update_check": false` to `.osk/config.json`.

The updater uses the official HTTPS repository by default, independently of your
vault's `origin`. A different source needs explicit review. In the second
command below, replace `vX.Y.Z` with the exact tag you reviewed in the first.
Run these from the vault root with `PYTHONPATH` set (Step 2). Before you move to
a new major version, such as from v3 to v4, read [Upgrading](UPGRADING.md).

macOS/Linux:

```bash
.venv/bin/python -m osk.update                           # preview only
.venv/bin/python -m osk.update --to vX.Y.Z --apply       # apply the reviewed release
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.update
.venv\Scripts\python.exe -m osk.update --to vX.Y.Z --apply
```

The first command previews the release. If `current` already equals `version`,
stop there. Review the changes before running the second command. If
`osk.update --help` lists `--review-id`, you can add `--review-id <ID>` to
the second command using the preview's `review_id`. It requires both `--to`
and `--apply`. If the ID no longer matches, preview and review the new plan.

- With an explicit `--to` and no exceptions, a verified official release
  can apply in one run, including its governance files. Check for exit code
  0 and `ok: true`. Omitting `--to` requires confirmation even if a `pin`
  selects the version in your settings.
- If you see exit code 2 and `approval_required: true`, stop and review the
  reasons and files. Examples include pending edits, conflicts, a custom
  source, a downgrade and `--adopt`. Repeat the same command once within an
  hour of the report only if you agree. A changed plan needs another review.
  The updater already installed on this device controls the procedure.
  For example, v6.3.0 still requires this confirmation when upgrading.
- On errors, resolve the reported problem first. Repeating the command
  cannot clear local engine edits or repair a damaged approval ledger.

What the apply step handles for you:

- **Sync daemon.** If this vault's daemon is running, the apply step stops it
  and starts it again afterwards. The report's `daemon` field shows `stopped`
  and `restarted`. If the restart fails, `daemon.note` tells you to start the
  daemon yourself. On Windows this happens when no scheduled task runs the
  daemon.
- **Documents you edited.** They are not overwritten. The new version is saved
  beside yours as `<file>.upstream-<version>`, for you to merge.
- **Engine files you edited.** A local edit to an engine file stops the whole
  update. Changes to the engine belong upstream.

After an update:

- **Check dependencies.** New updaters prepare and test a separate environment
  when needed and keep the previous one. The report shows `environment_updated`
  after a switch. An older updater such as v6.3.0 cannot do this on the first
  upgrade. Check dependencies after that upgrade. If they changed or imports
  fail, close running OSK sessions and run setup from the updated vault with
  the same app and feature options as in Step 2.
- **Check the connection.** If the report says `worker_reload: pending`,
  keep your session open. The next MCP request loads the updated engine.
  Ask the agent to call `overview` and check for a higher `worker_generation`,
  `worker_reload: reloaded` and `engine_stale: false`. With `not_needed`,
  no reload is necessary.
- **When to reconnect.** Reconnect the OSK MCP server once in each app if
  the previous server lacked this feature or the update reports
  `restart_required: true` (for example, after a protocol change).
  If dependency setup failed, fix it and finish the update before reconnecting.
- **Commit** the updated files, or let the daemon do it.
- **On other devices**, pull the files. Apply the release on only one device.
  If dependencies changed, run setup locally on the receiving device.
  If the sync daemon is running an older version without automatic reload,
  restart it **once**. On later updates it checks the approved files and update
  history between cycles and switches workers automatically. If the checks
  fail, sync pauses. Read the reason in `doctor`. Check MCP as above.

**Check:** `osk.update --to vX.Y.Z` without `--apply` now reports the same
value for `current` and `version`. The apply report's `health` section
compares a check of the vault before and after.
Failures under `preexisting` were there before the update. Failures under
`introduced` are ones only the new version's checks find, and that version's
upgrade notes say what to do about them. `migrations` counts what
`doctor --migrate` would move, and `repairs` what `doctor --repair` can fix
in observation sections by itself.

If an update is interrupted, the next `--apply` recovers first. If `osk.update`
itself no longer starts, run the recovery script. It uses only the standard
library.

- macOS/Linux: `python3 _governance/_engine/scripts/recover.py --apply`
- Windows: `py -3 _governance\_engine\scripts\recover.py --apply`

## Troubleshooting

**Installing and connecting**

| Symptom | Fix |
|---|---|
| Typing `osk` opens the On-Screen Keyboard, or says *command not found* | There is no `osk` command. Run `.venv/bin/python -m osk.cli …` (Windows: `.venv\Scripts\python.exe -m osk.cli …`) from the vault root, with `PYTHONPATH` set. |
| `No module named 'osk'` | `PYTHONPATH` is not set in this terminal, or you are not in the vault root (Step 2). |
| `No module named 'mcp.server.fastmcp'` | You are using a different Python, or mcp 2.x is installed. Use the vault's `.venv` Python and reinstall `_governance/_engine/requirements.txt`, which pins `mcp<2`. |
| Windows: `ZoneInfoNotFoundError` for `Asia/Seoul` | The venv lacks the `tzdata` package. Reinstall the requirements into it. |
| `claude mcp list` shows no *Connected*, or Codex cannot start the server | The registered command must use the vault's `.venv` Python (`.venv/Scripts/python.exe` on Windows). Run the same command in a terminal to see the error. A healthy server prints nothing and waits for a client; press Ctrl+C to stop it. |
| No osk text at session start | Claude Code loads hooks only at startup, so open a new session and check `/hooks`. In Codex, check the affected entry in `/hooks` and make sure `SessionStart` covers `fork` for side chats. In both, registering MCP does not install the hooks, and each hook command must use the vault's `.venv` Python. Run the hand test from Step 3b. `doctor` shows which hook is registered but never ran on this device. |
| Hook text repeats `No scope binding` | This repository's key is not bound yet. Create or choose its scope (Step 5, item 2). |

**Write refusals your agent may report**

| Text in the refusal | Meaning and fix |
|---|---|
| `does not exist yet. … will create a new cluster` | A new top-level cluster needs one confirmation. The agent sends the same request again within an hour when it opens the scope its session belongs to, or when a scheduled run forms a domain. Any other new top-level cluster, such as a scope opened by moving nodes, needs your consent first. |
| `Destination not set — specify space` | There is no default destination. Pass `space="00_Scope/<name>"` on each write. |
| `is bound to … but has no primary scope` | The project has no default destination. Specify `space` on each write. |
| `one-off conversation ID` | A conversation UUID was used as the session key. Use the key that the hook printed. |
| `The … cluster is empty` | A new cluster must start with its hub, named after the folder. Create the hub first. |
| `drafter must be a model name, not a harness name` | For both `author` and `drafter`, use the lowercase model name without a `provider:` prefix. See [how to credit each role](FORMAT.md). |
| `summary` with `limit 80` or `one line`, or *at most 80 characters* | A summary is one line of at most 80 characters, without `[[`. |
| `anchored edit` or `expect_hash` | Replacing a whole body needs the `hash` from `read_node`. For a small change, use `old_text`/`new_text`. |
| `Loaded version … ≠ version on disk` | After the update or pull finishes, ask the agent to check `overview`. Reconnect the OSK MCP server if the engine stays stale. |
| `schema_not_refreshed` | The tool definition changed and the request did not run. Refresh `tools/list` or reconnect, then check the new arguments and defaults before sending a new request. |
| `worker_lost` | A write may have finished before the connection failed. Check the vault before repeating it. Never retry automatically. |

**Updates and sync**

| Symptom | Fix |
|---|---|
| `osk.update --apply` exits with code 2 and `approval_required: true` | Review the selected version and changes. Only if you agree, repeat the same command once within an hour of the report. |
| `[Aborted] Engine files have local edits …` | Engine files differ from the recorded baseline, or there is no baseline at all. See the note after this table. |
| `The sync daemon lock is held, but no … process was found for this vault` | A daemon is running, but it was started with a relative path, so the updater cannot find it. Stop it, start it again with the absolute path, and rerun the update. |
| Daemon exits with `Sync disabled — set SYNC_ENABLED=1 …` | Set `SYNC_ENABLED=1` in the daemon's environment. For a Windows task, use the `cmd.exe` action from [the sync section](#optional-sync-the-vault-with-git). |
| Daemon refuses to sync, reporting another branch or no `main` | The daemon syncs only `main`, and it will not move edits you have not committed on another branch. Commit your work, then `git switch main`. |
| `<file>.upstream-<version>` files appear after an update | You had edited those documents, so the new version was saved beside yours. Merge the changes by hand, then delete the extra file. |

About the `Engine files have local edits` error:

- **The clone never recorded a baseline** because Step 2 was skipped or the
  clone came from `main`. Run `.venv/bin/python -m osk.update --apply --adopt`
  (Windows: `.venv\Scripts\python.exe -m osk.update --apply --adopt`), review
  the version and changes, then repeat the command once within an hour if
  you agree. Each replaced file is kept as `<file>.local-<version>`. Delete
  those copies if you never edited the files.
- **You edited engine files yourself.** Undo the edits. Changes to the engine
  belong upstream.

**Fork reviews** (the reason printed by `fork doctor` after `foreground —`)

| Reason | Fix |
|---|---|
| `subscription fork CLI is not configured` | There is no `.osk/response-growth.json`, or it has no entry for this harness. |
| `configure an existing absolute native CLI path`, or `[WinError 3] The system cannot find the path specified` | The path in `.osk/response-growth.json` does not exist. Find the real path (item 1 above) and correct the file. |
| `matching Claude Desktop CLI is unavailable` or `matching Codex Desktop CLI is unavailable` | The desktop app no longer has the CLI version that recorded this conversation. Its reviews stay in the session. Conversations recorded by an installed version are not affected. |
| `configured CLI version differs from the source harness` | A standalone CLI's version differs from the one that recorded the conversation. Register a binary of that version. |
| `… subscription login is required; no API fallback` | Log that CLI in with claude.ai (`auth login`) or ChatGPT (`login`). API keys are never used. |
| `not a Git worktree or trusted Codex project` | Run Codex in a Git repository, or trust the folder in Codex. |
| `non-first-party endpoint`, `unverified API/provider path` or `unverified provider` | A proxy, profile, provider or API setting would redirect the fork. See [Bridges, proxies and API keys](#background-fork-reviews). |

## Where to go next

- [SETUP.md](SETUP.md) (Korean) is the operator reference. Useful sections:
  - [MCP server](SETUP.md#mcp-서버)
  - [CLI command table](SETUP.md#cli)
  - [Scope-memory hook](SETUP.md#scope-기억-주입-훅-sm-show)
  - [Per-conversation reviews](SETUP.md#대화별-검토-훅-최종-답변-stop-9회)
  - [Codex hooks](SETUP.md#codex에도-훅을-등록한다)
  - [Daily Scope → Domain review](SETUP.md#scope에서-domain으로-정기-재검토)
  - [Sync daemon](SETUP.md#동기화-데몬)
  - [Releases and updates](SETUP.md#정본-릴리스와-갱신)
- [OPERATE-AGENT.md](OPERATE-AGENT.md) is what your agent reads when you ask it
  to update, check, change or remove osk-system.
- [response-growth.md](response-growth.md) explains how fork reviews work, with
  cache measurements and limits.
- [space-layout-migration.md](space-layout-migration.md) covers vaults with
  `= Scope` roots, and recovery from v3.20.1.
- [WINDOWS-SHELL.md](WINDOWS-SHELL.md) (Korean) explains how Git Bash rewrites
  path-like arguments to native tools.
- The governance documents (Korean) define the rules. Read them in this order:
  [Constitution](../_governance/Constitution.md),
  [Bylaws](../_governance/Bylaws.md), then
  [Mechanism](../_governance/Mechanism.md). The
  [Workbench contract](../_governance/Workbench-Contract.md) covers the
  operational scope.
- [FORMAT.md](FORMAT.md) describes the on-disk format in English: vault layout,
  node files, ledgers and the release attestation. It is a non-normative
  commentary on the Mechanism.
- The [engine README](../_governance/_engine/README.md) includes its
  [known limits](../_governance/_engine/README.md#알려진-한계).
- The [README](../README.md) gives the project overview and design rationale.
