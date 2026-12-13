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
- `setup.py --apply` stops once with `"approval_required": true` and exit code 2.
  Explain the plan and wait for the user's explicit yes before you run the same
  command again. Never re-run it on your own.
- Everything after the install — updates, connection checks, optional features,
  a backup remote, removal — is in [OPERATE-AGENT](OPERATE-AGENT.md).

## 1. Check what the device has

- Check for Python 3.11 or newer with `python3 --version` on macOS/Linux or
  `py -3 --version` on Windows. Also check `python --version` if needed.
- Git (`git --version`). The default local install needs no GitHub account,
  private remote, real name or email address. Check commit settings in each
  new repository after `git init`. Never change global Git settings.
- Identify the app that will capture conversations. OSK supports Claude Code
  (CLI or the desktop Code tab), Codex (CLI or Desktop), Kiro IDE and
  Antigravity. A Gemini model or a `~/.gemini` folder alone cannot identify
  Antigravity. Gemini web and mobile apps, Gemini Tasks, ChatGPT web and mobile
  apps, and regular Claude chats have no OSK capture hooks.

Check installed apps and CLI paths before asking. Use the user's selected app
or a clearly identified current app. An installed CLI alone cannot tell you
where the user chats. For Claude Code or Codex, check subscription login with
`claude auth status` or `codex login status` when available. For Antigravity,
check `agy --version`. Report only readiness. Leave sign-in to the user and
keep account details out of the report. If the current app lacks capture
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

- **App.** Substitute `claude`, `codex`, `kiro` or `antigravity` for HOST.
  Ask only if the choice is unclear. For several requested apps, repeat
  `--harness` for them in both installation commands and verify each separately.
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
- **Review.** Keep the default background review settings. For optional
  features the user requests, follow [Turn a feature on or off](OPERATE-AGENT.md#turn-a-feature-on-or-off).
  Leave periodic runs off by default.

## 3. Download the newest release archive

Use the **installation archive** named `osk-system-<tag>.tar.gz` or
`osk-system-<tag>.zip` in the release assets. GitHub's **Code → Download ZIP**
and **Source code** links contain the development tree. The installation
archive includes `release.json` and omits the upstream history and `.github/`.
Find the newest stable tag of the canonical repository.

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
`git remote add origin <private-url>` and `git push -u origin main`.

## 4. Plan the installation

Run the following command from the vault root with the Python from step 1.
Add `--sync` only if chosen in step 2. Include only other requested options.
Setup enables subscription-based background reviews by default for Claude
Code, interactive Codex CLI and Antigravity
(`agy` CLI). Pass `--no-fork` in both steps if the user prefers in-session review.

```bash
python _governance/_engine/scripts/setup.py --harness HOST --apply
```

The initial run prepares `.venv`. Pip writes to standard error. Standard
output is a JSON report. Exit code 2 with `"approval_required": true` means
the plan is ready and app registrations have yet to change.

## 5. Show the plan and ask for confirmation

Summarize the report for the user:

- `baseline`: the release version it records and whether `_governance` gets
  protected (`governance`).
- For each entry in `hosts`: the MCP `action`, and the hook `events` with the
  file they go into. Mention every `notes` line.
- That each changed file is copied next to itself as
  `<name>.osk-backup-<time>` first.
- For the chosen features:
  - `fork`: the CLI each host's fork will run (`entries`).
  - `schedule`: the daily command (`command.argv`), the time (`at`), and what
    happens to the OS task (`task`).
  - `sync`: the `origin`, every `push` target the daemon will push to (all must
    be private), and the OS service (`task`). An `origin` of `null` means the
    daemon will only commit.
  - An OS registration that `task.remove` lists is this vault's older one; it is
    replaced. Its definition is kept first in `~/.osk-system/backups/`.
- The `human` steps the user will have to do.

Ask the user to confirm. If `errors` is present, show it and stop.

## 6. Apply

After the user says yes, run the same command, with the same flags, within an
hour:

```bash
python _governance/_engine/scripts/setup.py --harness HOST --apply
```

The report lists `steps`, `backups` and `human`. An applied or unchanged
configuration still needs the first conversation check in step 8. If it asks for
approval again, the plan changed in between: show the new plan and ask again.

Explain the applicable `human` steps. For Codex, have the user check the
listed commands in `/hooks`. For Kiro, explain the trust prompt when opening
the project folder. Commit the release baseline in the vault.

```bash
git add -A
git commit -m "Record osk release baseline"
```

Push only to the private remote the user chose, if any.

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
   **Verify OSK activation** as the first message. The agent should call the
   verification form of `overview` exactly as the start hook shows it and
   report whether that call returned “MCP verified”. Use the one-time value
   only for this call. If the value or confirmation is missing, check the
   three hook registrations and host trust. An older successful check cannot
   confirm this installation.
2. After that answer ends, run the following from the vault root. The
   agent in that same chat can run it on the next turn. Allow time for
   asynchronous capture.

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

After success, name the verified app and explain when it reviews a conversation.
With a ready CLI in Claude Code, interactive Codex CLI or Antigravity,
background review runs every nine successful final answers
**in that chat**. Short chats count separately. Kiro and in-session fallback
prompt the agent on user input 9 and again on 15 if work remains. Codex Desktop
captures turns but needs a separately configured periodic run to review ended
chats. A review may produce no note. For an immediate save, the user can ask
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
