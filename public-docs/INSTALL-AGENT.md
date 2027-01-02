# Installing osk-system — instructions for an agent

The user asked you to install osk-system on this device. Follow the steps in
order. Where a step requires a decision, wait for the user’s answer.

- Speak to the user in the user's language, in plain words. The user may not
  be a developer: say what each step does for them, and do not pass osk's own
  words (scope, binding, cluster, hub, protected region) to the user without
  their everyday meaning. The [glossary](OPERATE-AGENT.md#glossary) has them.
- Never push the vault to the public repository.
- Do not edit harness configuration by hand. `setup.py` does it, backs up each
  file first, and touches only this vault's osk entries.
- `setup.py --apply` installs the requested configuration in one run. Before
  applying it, explain which apps will change. If an older release returns
  `"approval_required": true` and exit code 2, follow step 6.
- Everything after the install — updates, connection checks, optional features,
  a backup remote, removal — is in [OPERATE-AGENT](OPERATE-AGENT.md).

## 1. Check what the device has

- Check for Python 3.11 or newer with `python3 --version` on macOS/Linux or
  `py -3 --version` on Windows. Also check `python --version` if needed.
- Git (`git --version`). The default local install needs no GitHub account,
  private remote, real name or email address. Check commit settings in each
  new repository after `git init`. Never change global Git settings.
- Identify the app that will capture conversations. OSK supports Claude Code
  (CLI or the desktop Code tab), Codex (CLI or Desktop), Kiro IDE, OpenCode 2
  and Antigravity. A Gemini model or a `~/.gemini` folder alone cannot identify
  Antigravity. Gemini web and mobile apps, Gemini Tasks, ChatGPT web and mobile
  apps, and regular Claude chats have no OSK capture hooks.

Check installed apps and CLI paths before asking. Use the user's selected app
or a clearly identified current app. An installed CLI alone cannot tell you
where the user chats. For Claude Code or interactive Codex CLI, use the
post-install app report to check the CLI that OSK actually selected. For
Antigravity, check `agy --version`. Report only readiness. Leave sign-in to
the user and keep account details out of the report. If the current app lacks capture
hooks, explain which apps support them.

If Python or Git is missing, offer to install the missing program. Proceed
only with permission.

| Missing | Windows | macOS | Debian or Ubuntu |
|---|---|---|---|
| Python | `winget install --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements` | `brew install python@3.12`; without Homebrew, the user runs the installer from python.org | Debian 12, Ubuntu 24.04 or newer: `sudo apt install python3 python3-venv`. Ubuntu 22.04, whose `python3` is 3.10: `sudo add-apt-repository ppa:deadsnakes/ppa`, then `sudo apt install python3.12 python3.12-venv` |
| Git | `winget install --id Git.Git --accept-source-agreements --accept-package-agreements` | `xcode-select --install`, or `brew install git` | `sudo apt install git` |

A shell that was open before the install does not see the new program. Use the
interpreter you installed in every command below (`py -3.12` on Windows,
`python3.12` from Homebrew or the PPA), or open a new shell.

## 2. Choose defaults and confirm only what is missing

- **Apps.** Use the apps the user wants on this device. Ask only if unclear.
  For setup, substitute `claude`, `codex-desktop`, `codex-cli`, `kiro`, `opencode` or
  `antigravity` for HOST. Repeat `--harness` in the user's order, including
  both Codex apps if requested. They share a registration. Use `codex` for
  MCP server arguments and `doctor --harness`, and on older installers
  without these choices. Verify the two apps in separate chats.
- **Location.** Suggest `C:/osk/vault` on Windows or `~/osk-vault` elsewhere.
  Before downloading, check that the full path has no spaces or shell special
  characters, the destination is new, and its parent is writable and outside
  other repositories. Create the parent folder first if needed.
  If OSK is already registered, identify its vault before creating another.
- **Storage.** Explain that the default keeps the vault on this device. If
  the device fails, the user can lose both notes and local history. Recommend
  a separate backup. Leave `--sync` off unless the user opts in. With no
  remote it saves local commits every 15 minutes. For multiple devices, the
  user can [connect a private remote](OPERATE-AGENT.md#add-a-private-remote-later).
  Mention that cited messages can travel with the notes. Ask for a private
  URL only if the user chooses remote storage.
- **Daily review.** From v7.3.0, explain before installation that a new vault
  defaults to daily review at 09:00 local time on its first device. It can use
  the user's subscription even when the app is closed. It reviews pending chats
  and can reorganize note folders. If both Codex and Claude Code are available,
  ask which subscription to use. Offer Codex alone (default), Claude alone,
  or Codex first with Claude as a fallback when usage limits intervene. Only
  use both with the user's agreement. Ask which model and reasoning effort to
  use for each new daily command. Show the user's settings and the recommendations
  in step 4 together. Keep choices already made. Name the worker and time, and offer
  `--no-schedule` to skip registration. Keep Git sync a separate choice.
  Leave existing settings alone on other devices, reinstalls and upgrades.
  Each device reviews its own chats. The first checkout handles shared reviews
  even if the user skips scheduling. Sync its `Workbench/_ledger/review_owner.jsonl`
  with the vault before adding devices. Never copy the local `.osk/` folder.
  An existing vault on one device needs no designation. Before scheduling a second
  device, ask the user which one keeps [the shared reviews](multi-device-review-design.md).
- **Background review.** Keep its default unless the user opts out. It can
  review an overdue chat after a reply, even if daily review is off. See
  [Turn a feature on or off](OPERATE-AGENT.md#turn-a-feature-on-or-off).

## 3. Download the selected release archive

Use the **installation archive** named `osk-system-<tag>.tar.gz` or
`osk-system-<tag>.zip` in the release assets. GitHub's **Code → Download ZIP**
and **Source code** links contain the development tree. The installation
archive includes `release.json` and omits the upstream history and `.github/`.
Use the tag the user chose. If they have not chosen one, look up the
newest stable tag in the canonical repository and show them the version
and its release notes. Get their instruction to install that version
before proceeding.

```bash
python -c "import re,subprocess;t=subprocess.run(['git','ls-remote','--tags','--refs','https://github.com/lpaiu-cs/osk-system.git'],capture_output=True,text=True,check=True).stdout;print(max(re.findall(r'refs/tags/(v\d+\.\d+\.\d+)$',t,re.M),key=lambda v:tuple(map(int,v[1:].split('.')))))"
```

Use a new directory for `<folder>` and a fresh download location. Stop on
any error. Extract the archive and initialize a local Git repository on
`main`.

macOS/Linux:

```bash
mkdir <folder>
curl -fsSL https://github.com/lpaiu-cs/osk-system/releases/download/<tag>/osk-system-<tag>.tar.gz | tar -xz -C <folder>
cd <folder>
git init -b main
```

Windows (PowerShell):

```powershell
Invoke-WebRequest https://github.com/lpaiu-cs/osk-system/releases/download/<tag>/osk-system-<tag>.zip -OutFile osk.zip
Expand-Archive osk.zip -DestinationPath <folder>
Remove-Item osk.zip
cd <folder>
git init -b main
```

Check that `release.json` names the selected tag and `.github/` is absent.
If the archive includes the helper below, run it here before the first
commit. It fills missing author settings for this vault only. Explain
that the name and email appear in commit history.

```bash
python _governance/_engine/scripts/first_project.py --vault-identity --apply
```

**Manual fallback for v6.3.0.** The [v6.3.0 installation ZIP](https://github.com/lpaiu-cs/osk-system/releases/download/v6.3.0/osk-system-v6.3.0.zip)
predates the helper. Check `git config --get user.name` and
`git config --get user.email` inside each new repository. For each missing
value, run its corresponding line only. Preserve any existing name or email.

```bash
git config --local user.name "OSK User"
git config --local user.email "osk@users.invalid"
```

Create the first local commit and check that it succeeded.

```bash
git add -A
git commit -m "Initialize osk-system <tag>"
git log -1 --oneline
```

Leave `origin` unset by default. Only if the user explicitly chose remote
storage, confirm the destination is their own empty private repository before
`git remote add origin <private-url>`. Inspect `git remote get-url origin` and
`git remote get-url --push --all origin`. Only run `git push -u origin main`
when the user has approved every actual private destination.

## 4. Plan the installation

Use the vault root and the Python from step 1. Replace `HOST` with the
selected app. Background review is on by default for Claude Code, interactive
Codex CLI, Codex Desktop and Antigravity (`agy` CLI). Keep the same options throughout,
including `--no-fork` if the user chose in-session review.

For Claude Code and Codex, explain that background reviews can also use the
subscription for one overdue chat on this device every 24 hours per vault,
up to nine turns. Choosing `--no-fork` disables that extra review. Periodic
runs have their own setting. To skip both on a new vault, pass both
`--no-fork` and `--no-schedule` to the preview and installation.

From v7.3.0, omit `--schedule` for first-device defaults. Setup reuses this
device's `.osk/growth-command.json` if present. For a new command it prefers
Codex among selected apps with a CLI and falls back to Claude when the
Codex command can't run, as with an npm `codex.cmd` on Windows. If no worker
is available or the system refuses the task, explain why, give the
`--schedule` command from the guidance and continue app setup. Keep the user's app selection.

For an explicit choice, use `--schedule codex`, `--schedule claude` or
`--schedule auto`. The last option registers both subscriptions. It tries
Codex first for each batch and can switch to Claude when Codex has exhausted
its allowance, its limit cannot be read or weekly usage reaches 90%.
Both providers rest at 90% weekly usage. Use `--at HH:MM` for a different time.

| Worker | Recommended model and effort | Flags for that choice |
| --- | --- | --- |
| Codex | GPT-6.2 Sol, high | `--codex-review gpt-6.2-sol high` |
| Claude Code | Sonnet 5.6, xhigh | `--claude-review claude-sonnet-5-6 xhigh` |

Pass the chosen model ID and effort with the matching `--schedule` option.
For `auto`, include each pair the user specifies. Omit a pair to use that
app's settings at setup time, with the recommendation for missing values.
Preview the resolved choices and use the same flags when applying. Existing
command files are kept. Do not replace one to change providers or models.
Earlier installers require explicit scheduling and lack these new choices.

For an optional preview, run the command without `--apply`.

```bash
python _governance/_engine/scripts/setup.py --harness HOST
```

On a fresh install the preview may only report a missing `.venv`. Step 5
prepares it. Setup records the initial baseline only for the release the
user asked to install. Check that `release.json` matches that tag. Explain
that setup protects the matching `_governance` files, backs up changed
settings next to the originals and registers OSK's MCP server and three
hooks in each selected app. Add `--sync` only for an explicitly chosen
local commit service with no remote. For remote sync use step 6.

## 5. Install the selected apps

Run once with the chosen options. If the user's own requests clearly
indicate Korean or English, add `--language ko` or `--language en` to
regular setup and its optional preview. This seeds an automatic choice
on installation and keeps existing preferences. Omit it when unclear.

Only if the user chooses the **developer edition**, add `--edition developer`
to regular setup and its preview. This enables [local review feedback](OPERATE-AGENT.md#developer-edition)
for new chats across apps using this vault on this device. Omitting the flag
preserves any existing choice. A new install defaults to standard.

```bash
python _governance/_engine/scripts/setup.py --harness HOST --apply
```

Pip writes to standard error. Read the JSON on standard output. Proceed on
exit code 0 with `ok: true`. Immediately show the [app status](OPERATE-AGENT.md#app-status)
from `app_status.text` in the user's language, including the entire app
list and all remaining actions. Translate only when needed. Keep any required app trust or manual
steps from `human` alongside those actions. If the report is missing on
an older installer, follow its `human` steps and check each selected app.
If registration failed, keep that app visible. Report the installation
outcome separately from the first chat check. For a fresh v7 installation, include
the [Person review notice](OPERATE-AGENT.md#person-review) with the report.
An unchanged configuration still needs the first conversation check in
step 8. If baseline review is required, review the [update plan](OPERATE-AGENT.md)
for the downloaded tag separately. Resolve errors before continuing.

Report the actual daily review outcome from the steps and `human` guidance.
If setup skipped it, explain why and how to enable it later. A registered
task may still need CLI sign-in. To remove just that task later, follow
[the removal instructions](OPERATE-AGENT.md#turn-a-feature-on-or-off).

## 6. Handle older releases and optional remote sync

- **Older setup such as v6.3.0.** On exit 2 with `approval_required: true`,
  show the baseline and governance protection, each app's MCP and hook
  changes, selected features, backups, notes and manual steps. Wait for
  explicit confirmation. Repeat the same command within an hour. A changed
  plan needs fresh confirmation. Use this procedure for older sync plans too.
- **Remote sync.** Only if requested, run the preview below and review
  `sync.origin` and **every** address in `sync.push` with the user. Verify
  that every destination is their private repository. Authentication alone
  cannot establish privacy. On versions with `sync.targets_id`, use the
  second command only after consent. Replace `ID` with that exact value.
  A changed target requires another review. If the user chose local
  commits only, stop on any remote address.

```bash
python _governance/_engine/scripts/setup.py --harness HOST --sync
python _governance/_engine/scripts/setup.py --harness HOST --sync --sync-targets ID --apply
```

If the user asks for [CLI sign-in help](OPERATE-AGENT.md#cli-sign-in-help),
guide them through sign-in and recheck the result. Explain the remaining
applicable `human` steps. For Codex, have the user check the
listed commands in `/hooks`. For Kiro, explain the trust prompt when opening
the project folder. Commit the release baseline in the vault.

```bash
git add -A
git commit -m "Record osk release baseline"
```

Push only to the private remote the user chose, if any. Before connecting a
second device, make sure it has this baseline commit. Setup uses the shared
release history to recognize an existing vault.

## 7. Prepare the first project folder

Keep the vault and project paths distinct. Avoid home, Desktop, Documents,
Downloads, drive roots and temporary chat folders as the project itself.
In Antigravity open just one folder. On releases with built-in [one-off
workspace rules](SETUP.md#일회성-작업-폴더), use them as supplied. If the app
creates a folder layout the installed release does not recognize, use a
dedicated project folder. For projectless chats [specify a destination](OPERATE-AGENT.md#project-folders)
on each write.

If the user has a dedicated project folder, keep it as is and skip to
step 8. Otherwise use the user's topic or ask for one, such as “Study”.
Suggest a new folder under an existing writable parent, outside the vault
and other Git repositories. Show the absolute path. Keep shell syntax and
path separators out of the topic name.
Use the vault's helper when present. Run from the vault root and substitute
the chosen absolute path for the example. Omit `--apply` for a preview.

```bash
python _governance/_engine/scripts/first_project.py --project "$HOME/Study" --apply
```

Check `ok` and `commit`. On a name conflict, choose another name with the
user. If creation failed after making a directory, inspect it first. Keep
existing folders intact. Only use this next procedure for a release without
the helper, including v6.3.0.

1. Check the folder does not exist and the name is free. From the vault,
   use `sh osk-cli.sh routing show --project Study` or
   `.\osk-cli.cmd routing show --project Study` in PowerShell. If the key
   is bound or uncertain, use a different name.
2. Run `mkdir "$HOME/Study"`, then `cd "$HOME/Study"` and `git init -b main`,
   one at a time. Stop on any error.
3. Repeat the local Git identity check from step 3 in **this folder**.
   The vault's local settings stay in the vault. Run
   `git commit --allow-empty -m "Start Study"` and check `git log -1 --oneline`.
   Return to the vault root for the verification command.

## 8. Check the connection

Before switching sessions, give the user these two steps and the vault
path. Installation is complete for HOST only after the check succeeds.

1. Open a **new** conversation in the chosen project. Send
   **Verify OSK activation** (Korean **osk 활성화 확인**) as the first message.
   The agent should call the
   verification form of `overview` exactly as the start hook shows it and
   report whether that call returned “MCP verified”. Use the one-time value
   only for this call. If the value or confirmation is missing, check the
   three hook registrations and host trust. An older successful check cannot
   confirm this installation.
2. After that answer ends, the user can ask **Is OSK working?** (Korean
   **OSK 지금 잘 돼?**) in the same chat. The agent runs the following
   from the vault root. Allow time for asynchronous capture. For either
   Codex app use `codex` here, then check its own row in the app status.

```bash
python _governance/_engine/scripts/setup.py doctor --harness HOST --verify
```

Require both “MCP verified” in the new conversation and exit 0. Together
they confirm that the same conversation received the startup context,
processed real input, called MCP, fired Stop and captured a completed turn.
If capture is pending, wait briefly and repeat the command. Follow the fix for the named
event and matcher. For `MCP attribution`, preserve existing permissions, check
the server's `--harness HOST` arguments and restart the app after a change.
If hooks are missing, [restore missing hooks](OPERATE-AGENT.md#restore-missing-hooks)
with consent on versions that support `--hooks-only`. For v6.3.0, preview
regular setup for that app and follow steps 4 to 6. Leave trust decisions
to the user. Then verify in a new chat.
If tools work but capture is unverified, say so and give the next step.

Show the [app status](OPERATE-AGENT.md#app-status) again. A successful
shared Codex check cannot verify the other app. Keep the status report
focused on connections and next steps. If asked about review timing,
use the following guidance.
With a ready CLI in Claude Code, Codex Desktop, interactive Codex CLI or Antigravity,
background review runs every nine successful final answers
**in that chat**. Short chats count separately. Kiro, OpenCode and in-session fallback
prompt the agent on user input 9 and again on 15 if work remains.
A review may produce no note. For an immediate save, the user can ask
the agent to remember a decision and show the note.

## 9. Save and find the first memory

Continue in the same verified chat. Suggest a real preference or decision
the user wants to keep. For example, the user might say “Remember that my
study sessions start at 7. Find the note and show it to me.”

Check `overview`, search for related notes and use the hook's project key.
Update a matching note if possible. For a new topic, specify its `space`
and create the hub first. If the tool reports that the new cluster needs
confirmation, verify the destination and repeat the same request within
one hour. Search for the saved decision, read the note back and show the
user where it is stored. [Step 5](GETTING-STARTED.md#step-5-your-first-session)
walks through this.

## Later

When the user asks to update, check, fix, change or remove osk-system, read
[OPERATE-AGENT](OPERATE-AGENT.md).
