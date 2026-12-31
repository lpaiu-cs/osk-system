# Upgrading osk-system

**English** · [한국어](UPGRADING.ko.md)

Read this before you apply a release with a new major version, or a release
listed below. Routine updates are covered in
[Getting started, Keeping up to date](GETTING-STARTED.md#keeping-up-to-date)
and in [SETUP](SETUP.md) (Korean).

## From v7.2.2 to v7.3.0

No data migration is required.

**The daily run now splits and merges crowded folders.** When notes keep piling up in
one folder, its contents page gets long and things get hard to find. The daily run
picks folders like that and splits them into subfolders. If a subfolder turns out not
to be useful, it gets merged back. Folders that work as they are stay put.

- Notes move, but their text doesn't change. `[[Title]]` links still work. A note that
  another note links to by path stays where it is.
- Notes never move to a different project or subject area. Changes in protected folders
  still need your approval.
- Merging a folder leaves its contents page behind. If the page has text of its own, it
  becomes an ordinary note. If it is only a list, it goes to `.trash/osk/`.
- Nothing moves right after you update. OSK starts counting from the notes you add or
  delete after that.
- You won't get a notice when notes move. If you sync with Git, the history shows it.

**If the daily run is off, OSK no longer splits folders on its own.** Chat reviews
sometimes did this before. Now only the daily run does. To turn it on, see
[SETUP](SETUP.md#scope에서-domain으로-정기-재검토) (Korean). For a one-time cleanup,
ask your agent, “This folder has too many notes. Split it up.”

**Your profile folder is included** if profile review is on. If you paused it, OSK
leaves the folder alone.

**New vaults start with the daily run on.** This applies only to the first device you
set up. If you already use OSK, your current setting stays. Codex users can now turn on
the daily run without writing the command file by hand.

- If Claude takes over when Codex hits its limit, add `--schedule auto` when you register
  the daily run again. A plain re-registration keeps only Codex. If you don't
  re-register, nothing changes.
- Reviews that run on Claude no longer use Ultracode. Your own chats keep your setting.

**The daily limits haven't changed.** The number of jobs and the 90-minute cap are the
same. On days when folders get reorganized, other work may wait until the next day.

## From v7.2.0 to v7.2.1

No data migration is required.

**If you sync several devices, restart the sync daemon once on each of the others.**
Daemons up to v7.2.0 keep running their old code after they receive updated files.
From this release on, the daemon checks the approved files and the update history,
then switches to the new code by itself. If a check fails, remote sync pauses and
`doctor` shows the reason. As before, apply the update on only one device.

**Remote sync pauses when a file name can't be used on another device.** This covers
attachments as well as notes, and files you already have as well as new ones. Such
names used to be sent anyway, which could stop a Windows device from receiving the
vault at all.

- Characters such as `:` or `?`, a trailing period or space, and names Windows
  reserves such as `CON`
- Files or folders whose names differ only in letter case or in how Hangul is encoded,
  so they become the same name on another device

The session start notice and `doctor` name the path. Local commits on this device
continue in the meantime. Rename the file and sync resumes on the next cycle. If a
Mac on an earlier release added notes to a Hangul-named folder while offline, you may
need the commands in
[SETUP](SETUP.md#한글-폴더에-새-노트-추가) (Korean).

**Sync no longer removes a file you took out of Git on this device.** If another
device still had the file, sync could silently delete your copy. Remote sync now
pauses and names the path. Move the file out of the vault for a moment, then put it
back once sync succeeds.

**OSK won't delete a note while `.trash` is a link.** If the trash points to another
folder, a deleted note could leave the vault. Replace the link with an ordinary folder,
then ask again. This release also fixes a v7.2.0 defect that could bring a note back if
the app closed while OSK was deleting it.

## From v7.1.1 to v7.2.0

No data migration is required.

**Your profile stays in its original folder.** If you already have a `사용자상` folder,
leave it in place. OSK uses `User Profile` under Person for new profiles. Updating alone
doesn't create a profile.

- When profile review starts for the first time, it can include chats from before the
  update that still await review. Existing start dates, exclusions and pauses stay in
  effect. OSK skips the time a review was paused, even after you resume it.
- Periodic reviews can draw on project notes and personal writing such as journals to
  put together an `About Me` note for you. They leave the original writing intact.
  Ask “What do you remember about me?” or “Stop reviewing my profile.”

**Codex Desktop now reviews chats in the background by default** when a matching CLI
is ready. Desktop and CLI share the same setting. If you turned reviews off, they stay
off. A review runs every nine successful final answers and can cover up to 15 turns.
Cache misses can increase usage and no longer stop reviews. Once the oldest unreviewed
request is over 12 hours old, the daily run can pick up completed turns even in an
active chat.

**You can ask OSK to forget a note.** If another note or a project summary still
points to it, those references need attention first. OSK moves the note to
`.trash/osk/`. Cited chat excerpts remain in `_cited/`.

## From v7.1.0 to v7.1.1

No migration is required. You don't need to reconnect apps or trust the hooks again.

**Rechecks no longer wait for a share of the daily run.** When a note changes, the notes that
rely on it are rechecked. The daily run used to take only a few of these a day, however many
were waiting. It now goes on until none are left, so a correction usually reaches the whole
chain the same night.

- Rechecks take turns with the review of your chats. The run still ends after 90 minutes, and
  what is left goes on the next day.
- **The first days may use more of your allowance** while OSK works through the rechecks that
  have piled up. It still rests once your weekly usage reaches 90%. To see how many are waiting,
  ask your agent **“How many OSK rechecks are waiting?”**
- Without a daily run nothing changes. To turn it on, see
  [Daily Scope → Domain review](SETUP.md#scope에서-domain으로-정기-재검토) (Korean).

**Mechanism §4-1 now spells out how records carry over** when OSK only changes how a note is
written, for example when it renames a link. OSK has worked this way since v7.1.0.

## From v7.0.1 to v7.1.0

No migration is required. You don't need to reconnect apps or trust the hooks again.

**OpenCode 2 is supported.** Ask your agent to **“Connect OSK to OpenCode.”** Setup adds a small
plugin and leaves `opencode.json` alone. OSK's memory is stored there with your messages, so
add `--sanitize` when you export a chat to share it. See
[Connect OpenCode](GETTING-STARTED.md#optional-connect-opencode).

**A correction now reaches every note that relies on it.** This changes Bylaws §7 and
Mechanism §4-1. When a recheck corrects a note, OSK goes on to the notes that cite it, until
nothing more changes. Before, the second correction in a chain was left to you.

- A chain can lead back to the note where it started. The daily run reads the notes of such
  a loop together and settles them. Only a loop it cannot settle comes to you. Without a
  daily run, loops stay on the list.
- Notes that the old rule sent to you return to the agent.
- Renaming a note no longer reopens evidence that was already judged. What earlier renames
  reopened stays on the list until it is rechecked.

**Reviews also look after the brief a new chat starts with.** When a review saves a note, it
now decides whether the project's brief needs a change too. Renaming a note updates its
links in the brief.

**Background reviews of Codex CLI may use more of your allowance.** That second step keeps
the review's session open, and Codex may then not reuse the cached conversation. The review
sessions also remain in Codex. To review inside the chat instead, ask your agent to
**“Turn off background review for Codex.”**

**Fewer false warnings.** In Claude Code, OSK no longer warns about missing replies or memory
because you sent a message during an answer, interrupted one, moved to another folder or
branched a chat in the desktop app. Turns you revert in Kiro are left out of review.

**The guides moved from `docs/` to `public-docs/`.** The update removes the old copies it
installed. Files you added or changed in `docs/` stay.

## From v7.0.0 to v7.0.1

No migration is required. You don't need to reconnect apps or trust the hooks again.

This update fixes how OSK reads names on Windows devices whose system encoding
is not UTF-8, such as Korean Windows (code page 949).

- If your user name or working folder contained Korean or other non-ASCII characters,
  OSK could not load memory into new chats or save replies. The update
  restores both.
- When a note with such a name conflicted during sync, conflict markers stayed in
  the note. They may have been committed and sent to your other devices.
- If the path to your vault contained such characters, sync setup refused it, saying
  that the vault was not the root of the Git repository.
- The recovery script for interrupted updates could fail while printing its result,
  after it had already restored the files.

If you use sync on such a device, ask your agent after the update to **“Find notes
that still contain conflict markers starting with `<<<<<<<`.”** OSK does not remove
markers that are already there. The text between them holds both devices' versions,
so decide what to keep before you edit the note.

On Windows, whatever the system encoding, a hook failed when it read a chat's state
at the moment OSK was saving it. You saw the warning “Reply tracking could not be
confirmed” and the reply was saved only at your next message, or OSK's notes for that
message were missing. Hooks now wait briefly for the save to finish.

Updates now report that installation is complete as soon as the files are in place and
sync has restarted, before the vault is checked. Approval also skips unrelated work
records. The updater already on your device runs the step from v7.0.0 to v7.0.1, so
later updates get the full benefit.

## From v6 to v7.0.0

Existing conversation reviews can remember one-off experiences alongside project work.
Periodic reviews compare experiences and organize the resulting interpretations. No
separate setup is required. Updating leaves existing writing and disabled reviews alone.
The first eligible single-chat review creates the profile hub and statute under
`User Profile` in Person. Existing `사용자상` folders keep their names and rules.
The profile follows the vault's sync settings, as do the notes.

- Existing exclusions, refusals and stops stand. A previous profile review under
  `선호-law` keeps its conversation-only scope. Chats from a stopped interval
  stay outside the review. Through v7.1.1, so did chats from before the update.
- Sensitive topics such as relationships, health, finances, location and emotions
  are now included by default. In v6 you had to turn them on explicitly. To leave
  one out, ask for example “Don't record anything about my health”.
- Ordinary preferences in an older `선호` folder stay searchable. If the statute
  could also mean you stopped reviewing your profile, confirm the folder's purpose
  with your agent before OSK includes it in search or starts a new profile.
- Ordinary search finds your journals, writing and memos. Profile observations
  stay out of work results. At most one related interpretation appears as a
  hypothesis. It grants no authority to act.
- Ask “What do you remember about me and why?”, “That was someone else's
  choice. Please correct it”, “Skip travel”, “Stop reviewing my profile” or
  “Resume from now”. You can still inspect and correct saved notes after stopping.
  See [Person review](OPERATE-AGENT.md#person-review).
- Conversations run non-interactively, such as `claude -p`, `agy -p` or
  `kiro-cli chat --no-interactive`, are no longer tracked or reviewed. v6 excluded
  only `codex exec`. Turns tracked before the update are still reviewed. These runs
  still load the memory of a project that is already linked.

## From v6.4.3 to v6.4.4

The standard edition stays on after the update. No migration or app
reconnection is required.

If pip failed to read Korean comments in the dependency files on Windows
with code page 949, you can update directly to v6.4.4. Both files now
declare UTF-8. OSK may rebuild its environment once because the files
changed, even though the package versions stayed the same.

OSK no longer reads Git history to count evidence rechecks when a chat
starts. If Claude Code or Codex processes the first prompt while startup is still
running, the input hook supplies the startup instructions and project memory.
When you interrupt a Codex reply, OSK checks for the interruption before
warning about a missing reply on your next prompt.

To see when OSK helped or got in the way, ask your agent to **“Turn on the
OSK developer edition.”** Reviewers can then leave free-form notes at the end
of regular reviews for new chats across apps using this vault on this device.
Later, ask **“What should OSK improve next based on recent feedback?”**

Notes can include personal examples. OSK keeps them on this device and
removes assessments older than 30 days the next time it reads or writes them.
See [Developer edition](OPERATE-AGENT.md#developer-edition) for instructions
on excluding a chat or deleting the assessments.

## From v6.4.2 to v6.4.3

This update fixes a regression that could stop OSK from saving replies
in a branched Codex chat when v6.4.2 recovered a missing turn in its parent.

Keep the original chats available for the next capture. OSK still checks
the source, order and content of previously saved turns and keeps your
review history. No data migration is required.

## From v6.4.1 to v6.4.2

No data migration is required. OSK could miss the first reply when Codex
started a new chat at another chat’s request or resumed an interrupted task.
This update fixes both cases.

At the next sync, OSK retries incomplete reads if the original Codex
transcript is still available. It queues recovered replies for review
and keeps your existing review history.

## From v6.4.0 to v6.4.1

No data migration is required. If OSK warns that replies may be missing,
ask it to check tracking for that chat. An app can be connected even when
OSK cannot save a reply. This update corrects the guidance and does not
recover missing replies automatically.

Ask **“Use English for OSK notices”** or **“Stop folder tips in Codex Desktop”**
to change reminders on this device. Turning off folder tips keeps tracking
and warnings active. Codex now respects the setting even before OSK can
tell which Codex app started the chat.

## From v6.3 to v6.4

v6.4.0 changes setup, app checks and updates. Keep your existing vault.
Review the changes to the Bylaws and Mechanism covering project selection,
update approval and connection handling. The Constitution is unchanged.

After upgrading, reconnect OSK in each app and ask **“Is OSK working?”**
In each app that needs a new chat check, send **“Verify OSK activation”**
as the first message of a new chat. Ask **“Is OSK working?”** after the
first reply. If sign-in is recommended, ask **“Help me sign in to the CLI”**.
Sign in privately, then say **“I'm signed in”** for a fresh check.

### Check the installed command before applying changes

For a preview, omit `--apply` from setup and update. The new installer can
apply immediately and record the baseline for the requested release.
Review the exact version, intermediate releases and governance changes.
Use `osk.update --to vX.Y.Z --apply` only for the version you reviewed and
chose to install. A verified official release without exceptions can apply
in one run. Omitting `--to` requires confirmation even with a configured
`pin`. On exit 2 with `approval_required: true`, review the plan and repeat
the same command once within an hour only with explicit consent.

For doctor, check `doctor --help` and use `--migrate --plan` or
`--repair --plan` when available. Without `--plan` these commands can
change files immediately. Use `--repair unsourced` only when explicitly requested.
On v6.3.0 the first apply still requests confirmation. Follow the installed
engine's report and never retry an approval request without consent.

The new updater stages changed dependencies locally. After using an older
updater or pulling files from another device, check the environment with
`python _governance/_engine/scripts/setup.py`. If the old environment has
no install record (`osk-environment.json`), the first regular install or
update with the new tools reinstalls dependencies once per device under
`~/.osk/envs/`. This may require downloads and extra disk space. After
verification, the tools switch environments and keep the original `.venv`
and registered launch paths. Both `doctor` and `--hooks-only` can still use
the old environment without reinstalling if the required imports work.

### Check the MCP connection after upgrading

Reconnect the OSK MCP server once in each app when coming from an engine
without worker reload support or if `restart_required: true` signals a
protocol mismatch. Fix dependency failures and complete the upgrade before
reconnecting. For `worker_reload: pending`, keep the connection open and call
`overview`. Look for a higher `worker_generation`, `worker_reload: reloaded`
and `engine_stale: false`. With `schema_not_refreshed`, the call did not run.
Refresh `tools/list` or reconnect. Check the new arguments and defaults
before sending a new request. After `worker_lost`, check the vault before
repeating a write. Never retry automatically.

### Codex side chats

After updating the engine, check each device that uses Codex. An older
updater may omit the `codex_setup` section of the health report.

```sh
python _governance/_engine/scripts/setup.py doctor --harness codex
```

If `SessionStart` skips side chats, run
`python _governance/_engine/scripts/setup.py --harness codex` to see
the plan. For the previous default setup, the only hook addition is
`SessionStart (fork)`. Review the whole plan, then add `--apply` with consent. In Codex
open `/hooks`, inspect the command for the added entry, and trust it if correct.
For `MCP attribution`, setup leaves this vault's existing server registration
in place. Follow `manual_edit` in the plan. If only the host name is missing,
append `"--harness", "codex"` to the server's `args` array in `config.toml`.
Keep your tool permissions and restart Codex after changing the arguments.
Then [verify activation in a new conversation](GETTING-STARTED.md#step-5-your-first-session).

## macOS daily schedule

If you already schedule daily reviews on this Mac, the engine update leaves
the existing LaunchAgent in place. To pick up a missed run at the next login,
register the schedule again once after updating. Keep the existing
`.osk/growth-command.json` and substitute your usual local time for `09:00`.

```sh
.venv/bin/python _governance/_engine/scripts/setup.py --schedule --at 09:00
```

Check the plan, including any other changes. The old calendar-only job shows
`replace`. After confirmation, add `--apply`.
An active job with the new definition shows `keep`. The new schedule starts
at registration and skips earlier dates. If you schedule reviews on another
device, leave this Mac unscheduled.

## Vaults that committed `.osk/`

`.osk/` holds device-local settings. In an older vault whose ignore rules lack
`.osk/`, the sync daemon committed what lives there (run records, and
`response-growth.json` with this device's CLI paths) and sent it to every
device. The daemon now puts an ignore rule inside `.osk/` that keeps only
itself, and stops tracking what was already committed. The files stay on the
device.

- **Update every device together.** An updated device stops tracking its own
  `.osk/` before it takes another device's untracking, so its files stay. A
  device that has not been updated loses the `.osk/` files it tracked when it
  takes that change, or its sync stops on a conflict. If files were removed,
  run `osk setup` on that device to recreate its settings. Run records remain
  in Git history.
- **Pull before the daemon on a device that has been off for a while.** An
  older daemon commits before it pulls, so it can commit that device's `.osk/`
  files again. Before you start the daemon, run `git pull` to take the ignore
  rule (`.osk/.gitignore`) first, or update the engine first.

## From v6.2 to v6.3

v6.3.0 retires the stance column (`지지` / `조건` / `반례`) in `# 관측` sections in favor of the official 2-column format (`- YYYY-MM-DD · \`coordinate\` — note`) backed by a Git-tracked provenance ledger (`_ledger/provenance.jsonl`, #491). Governance documents changed (`Constitution Art. 8 §6 & Art. 9 §2`, `Bylaws §1 paras 4–5, §7 paras 1–2, §11 para 2`, and `Mechanism §5 paras 3–4, §6-1 paras 4–5, §8 paras 6, 8, 9`); approve the governance region update when applying the release.

- **English headings (#465).** Runtime guidance is now in English. Keep existing Korean headings.
  A final `# Observations` or legacy `## Evidence` section counts as observations only when it has
  at least one row and every nonblank line uses the two- or three-column format. Ordinary prose
  stays searchable. If a section mixes prose and observations, separate them manually before migration.
- **Mandatory immediate validation for legacy 3-column observation lines (`구형 3칸 관측 줄`, #491 Step 4).** Regardless of whether `evidence-section` is activated, v6.3 validators immediately fail on remaining legacy 3-column observation lines to enforce one-shot migration via `osk doctor --migrate`. Valid 3-column lines are never touched by `doctor --repair`.
- **Lossless 1:1 rewrite and `.txt` migration manifest.** The 6th migration (`구형 3칸 관측 줄 → 2칸 공식 형식 (v6.3)`) rewrites `· 지지 — X` → `— X`, `· 조건 — X` → `— 조건: X`, and `· 반례 — X` → `— 반례: X` (skipping duplicate prefixes), while keeping `updated`, `rechecks.state`, heading-range rechecks, and completed local distillation receipts intact. Its manifest is written to `_ledger/migration/observation-2col-YYYY-MM-DD.txt` (plain `.txt` to avoid Obsidian search/graph noise) and lists migrated `반례` lines dated after the node's `created` date under `## 사후 반례 참고` without adding any section to knowledge notes.
- **Migration and repair manifests (#525).** All new manifests in `_ledger/migration/` use `.txt`.
  Updating alone leaves old files in place. The seventh step of `osk doctor --migrate` moves recognized,
  completed `.md` manifests to `.txt` after approval, preserving their bytes and recording each move in
  `events.jsonl`. Check `doctor --vault` for references in notes, unfinished manifests, name conflicts and Git ignore rules.
  Run the migration on one device and sync the result to the rest.
- **Multi-device, local receipt, and protected-region notes:**
  - v6.2 engines cannot parse 2-column observation lines. **Upgrade every write device to v6.3 and restart host sessions first**, then run `doctor --migrate` once on a single device.
  - Finish any **in-flight distillation jobs** on each write device before migrating (nodes with in-flight distillations are held automatically, and un-ACKed local receipts on other devices cannot be carried over from the migrating device).
  - Protected-region nodes rewritten by migration require `osk approve` to make the 2-column version the baseline; running `osk revert` restores the legacy 3-column baseline and re-triggers the mandatory validator failure.
- **Recommended upgrade sequence:**
  1. Upgrade the engine to v6.3 on all write devices and restart host sessions.
  2. Check that no in-flight distillation jobs remain on any write device.
  3. Run `osk doctor --vault` to inspect pending migrations and validation status.
  4. Preview with `osk doctor --migrate --plan` on newer versions. On v6.3.0 use `osk doctor --migrate` for the preview (exit 2). With consent run `osk doctor --migrate`.
  5. If any node is held due to wrapped multi-line 3-column items or malformed lines, run `osk doctor --repair` first and then re-run `osk doctor --migrate`.
  6. Review protected-region changesets and run `osk approve`.
  7. Verify a clean vault with `osk doctor --vault` and `osk validate`.

- **Rewound conversations (#512, #495).** A rewind keeps the review history of completed
  reviews. `integration status` reports those removed turns as `reverted_reviewed`.
  A new answer gets its own review. To verify a new installation, start a new conversation
  and follow [the first-turn check](INSTALL-AGENT.md#8-check-the-connection).
- **Blocked background reviews (#513).** On each device upgraded with the v6.2 updater
  or through sync, check `doctor`. If it reports a false positive, review the
  `doctor --repair` plan before approving it. Starting with the v6.3 updater, an approved
  update can lift a block on that device after the final engine finds no violation and
  the original output still matches its recorded SHA-256. Missing or changed evidence
  keeps the block in place.

- **Pin is retired (#455). Governance documents changed.** Bylaws §3 paragraphs 1, 4 and 5,
  Mechanism §1 3, §6, §6-2 2–3 and §9-4 3, and Workbench contract 2.3. To fix a cluster, protect
  it with the CLI's `protect` command: changes inside it stay a pending changeset until you
  approve them, and `move_cluster` does not move or rename its root. Moves and renames no longer
  read `_ledger/pins.jsonl`, so a pin left there, or a damaged file, no longer blocks
  `move_nodes`, `move_cluster`, `rename_node` or `osk rename`. The file stays as a preserved
  record that nothing appends to. If you pinned a cluster, protect it instead. Approve the change
  to the governance region when you apply the update.
- **The engine no longer reads old formats (#455). Run `osk doctor --migrate` first.** The three
  formats are records in old locations or stored as `.md` (v5.2), the `## 근거` observation heading
  (v5.6), and non-node targets in `derived-from` (v5.4). Search, rechecks, writes and citation now
  read only root `_cited/.records/*.txt`, `# 관측` and observation lines. Only `osk doctor --migrate`
  still reads the old formats and converts them, and the validator's new `옛 형식` check fails for
  each one left. Skip these three if you already ran the v5.2, v5.4 and v5.6 migrations. If
  `osk doctor --vault` lists pending migrations, run `osk doctor --migrate` (plan, then confirm) on
  v6.2 before you update, or right after. Coordinates written with an old path still resolve by
  record name to the root record — except while a copy remains at that old place (a copy the
  migration held as `기록 충돌` may be a different record of the same name). Writes take in no
  old format: one that adds a `## 근거` heading is refused, and so is one that appends a `# 관측`
  section to a note that still ends in a `## 근거` section. `osk raw migrate`, `osk evidence migrate` and `read_cited`'s
  `space` argument are gone; `doctor --migrate` covers them. Governance: Bylaws §2 7, Mechanism
  §4-1 1, §5 4, §6-1 4, §8 2, §8 9 and §9 5.
- **Conflict cases can now be disposed of (#455).** The new `osk case` command lists
  waiting conflict candidates and open cases, and lets you dismiss or docket a candidate and
  adjudicate a case (dismissed, revised or coexistence). It asks for no confirmation, so an
  agent can run it for you. Docketing writes the case file and the
  parties' `conflicts` markers; adjudication applies the verdict to them, skipping a party
  deleted since. When candidates wait,
  the session-start hook says so and `overview` returns `case_candidates`. Case markers inside a
  protected region now show in its changeset like any other change. Governance: Bylaws §6 4 and
  §9 4, Mechanism §4 1, 6 and 7.

## From v6.1 to v6.2

v6.2.0 adds opt-in local semantic search (`osk search-index`, #413), an adaptive session-start knowledge map (MOC) with derived hub link previews in `read_node` and write-time hub summary hygiene (#437), engine-aligned observation dates, citations for user-less turns, fork-copy deduplication, routine worker metrics, and dedicated node rename (`rename_node`, #442), leaner growth ledger records (#319), Claude fork tool containment auditing (#323), Antigravity background conversation review via `agy` CLI (#436), clearer distillation-free summary review guidance (#406), MCP surface/engine ergonomics improvements (#451), and semi-automatic hub link cleanup with `move_cluster` sub-cluster/hub rename (#452). Governance documents changed (`Mechanism §6-2 para 7` adding `rename_node` as the 13th MCP tool, `Mechanism §8 para 8` specifying local semantic index hybrid ranking and the `0.42` similarity floor, `Mechanism §9-3 para 1` covering isolated fresh-session background reviews, and `Bylaws §1 para 4` documenting the `updated` exception for backlink rewrites and departure-hub standalone list auto-removal); approve the governance region update when applying the release.

- **Opt-in local semantic search (`osk search-index`, #413, #419, #428, #438).** Installations that run local Ollama (`127.0.0.1:11434`, `bge-m3:latest`, 1024-dim) and build a rebuildable SQLite vector cache (`.osk/search-vectors.sqlite3`) with `osk search-index` combine lexical and semantic rankings under `Mechanism §8 para 8` (top 3 lexical results followed by RRF `Σ 1/(60+rank)` over the top 40 lexical hits and top 40 semantic hits with cosine similarity ≥ `0.42` up to rank 8), with automatic lexical fallback when Ollama is offline, and `doctor --vault` reports index health. `requirements.txt` now lists `numpy` explicitly (already required by `rank-bm25` and pinned in `constraints.txt`, so existing installs stay compatible).
- **Leaner growth ledger (#319, #429) and Claude fork tool containment audit (#323, #441).** New `growth.jsonl` rows omit repeated bulk prompt/spec payloads and avoid redundant full-ledger parses. Claude fork runs fail closed on any non-OSK `tool_use` across fork execution boundaries and gate unverified newer CLI versions.
- **Antigravity background conversation review via `agy` CLI and Grade B upgrade (#436).** Configuring `agy` CLI in `.osk/response-growth.json` runs conversation review in an isolated fresh background session every 9 Stop hooks using the exact source model so the main session context stays clean (restricted to `osk-system` MCP tools via a per-run `PreToolUse` gate, session-only `--settings`, post-hoc `stream-json` containment auditing, and a verified CLI version gate; without KV-cache inheritance; falls back to in-session review at turns 9 and 15 when `agy` is unconfigured, the source model is unavailable, or containment cannot be guaranteed).
- **SessionStart now shows an adaptive MOC (`[osk 지도 — …]`, #437).** For a primary Scope whose full node titles fit within 1,200 characters, every ordinary node is listed under its hub; larger Scopes display the pure hub tree alongside top-level Domain hubs. On tight-budget hosts, the block folds below `scope_memory` and can be retrieved verbatim via `overview(session=...)`.
- **Hub `read_node` adds a derived `preview` field (#437).** Reading a hub expands `[[target]]` links to `[[target]](: summary)` in `preview` while leaving `body` and CAS `hash` untouched for `expect_hash` and `old_text` edits.
- **Engine-owned observation dates and user-less turn citations (#442).** `cite_round` records each turn's KST date (`turn_date`) in the citation header; node writes automatically align round observation dates to `turn_date` and validators check mismatches. Turns without user words (such as background-task wakeups) carry the nearest preceding user turn's words and record `user_turn` in the header while keeping receipts bound to the actual turn.
- **Fork-copy deduplication and routine worker metrics (#442).** `integration.catchup` closes Claude fork turns whose `(UUID, hash)` was already reviewed in another conversation without spawning a worker, and `cite_round` reuses an existing `(Claude UUID, user_sha256)` round across records as a secondary guard. Each `growth.jsonl` run record now includes routine worker `metrics` (wrong hash kind, observation date adjustments, cite refusals, truncated-turn citations, citation reuse, and fork duplicate observations), aggregated per provider (`metrics_by_provider`) in `osk growth status`.
- **Dedicated `rename_node` MCP tool and `osk rename` CLI (#442, #450).** Ordinary nodes can now be renamed in place via `rename_node(old_title, new_title)` (accepting `name`/`old_name`, `title`/`new_name`, and hidden `session`, with no `expect_hash`) or CLI `osk rename <old_title> <new_title>`, including self case-only renames via 2-step temporary swap. Duplicate-stem refusals list each candidate's `(path, id)` and accept `id` in `old_title` for recovery. Hub, governance, pinned, and in-flight distillation nodes are refused. Renaming updates `updated` on the renamed node itself without creating false recheck candidates, rewrites non-governance backlinks/hub links/frontmatter edges while keeping `updated` untouched and carrying over `rechecks.jsonl` and completed distillation journals, records protected-region moves (`approvals.record_move`), and writes a crash-recovery journal. Simple scalar nullable schemas are compressed to standard `{"type": ["<T>", "null"]}` form, fitting all 13 tools within `SCHEMA_BUDGET = 8000`.
- **MCP surface and engine ergonomics improvements (#451).** `scope_job` includes a ready-to-pass `"conversation"` field and `cite_round` accepts bare conversation IDs and integer `turn` values; `distill.hub` defaults to the target cluster hub (extracting the leaf name from full paths) and `sources` failures pinpoint `sources[i]` with corrective actions; all tools accept hidden `session`, `name`/`id` aliases, single-string `move_nodes.names`, and auto-strip `summary` while reporting character counts on overflow. `read_node(view=quote)` normalizes whitespace/newlines while returning verbatim bytes, previews 2–5 multi-matches, and includes `outline` on misses; `read_cited` tolerantly ignores a stray `through` on single-turn `ref` calls (`ignored: ["through"]`).
- **Semi-automatic hub link cleanup and `move_cluster` sub-cluster/hub rename (#452).** After `move_nodes` or `move_cluster`, bare single-line bullets (`- [[Node]]`) in the departure hub are auto-removed while respecting protected-region boundaries, pins, pending distillations, and Markdown lazy continuations; remaining annotated paragraphs (`excerpts`) and destination hub context (`outline`/`body`/`hash`) are returned inline for single-shot `update_node` wiring. `move_cluster(name, dest_parent=None, new_name=None)` atomically renames sub-cluster folders, matching hubs, and path-qualified child backlinks with protected-region revert parity and crash-recovery journaling.
- **Clearer distill-free summary follow-up (#406, #439).** When `update_node` returns `review_summary`, the note explicitly explains sending `expect_hash` and `summary` alone without `distill`.
- **Post-update steps — boilerplate hub summaries, historical observation dates, and fork duplicate lines.** Older hubs with placeholder summaries now appear verbatim in the session-start MOC, historical observation lines dated by review day can be aligned wherever the native transcript is on this device, and cross-record duplicate observation lines from Claude forks can be collapsed in place. After applying the update and restarting host sessions, run:

  ```bash
  python _governance/_engine/scripts/setup.py doctor --vault
  ```

  - If the report warns on `관측 줄 날짜를 원본 턴의 날로 맞춤 (v6.2)` or `포크 사본 중복 관측 줄 묶기 (v6.2)`, run `python _governance/_engine/scripts/setup.py doctor --migrate` (inspect the plan, then rerun after approval) to clean them in place without altering `updated`, triggering rechecks, or breaking distillation receipts; lines without a local transcript are left untouched, and fork cleanup drops only lines with identical stance and text while unifying the coordinate on lines with distinct text or stances (`지지` vs `조건`/`반례`) without losing observations.
  - If the report includes a `허브 요약` item, inspect each listed hub's child nodes and update its `summary` (≤80 characters) to concrete child topic keywords with `update_node(name=..., summary=...)`, then run `run_validators`. New or edited hubs with boilerplate summaries also receive a non-blocking `hub_summary_note` hint on write.

### v6.2.1

Apply the update as usual. No governance documents changed and your notes need no migration.

- **Persistent lexical BM25 index (`.osk/search-lexical.sqlite3`, #454).** Unchanged sealed nodes are verified via `(path, mtime_ns, size, symlink target)` with `0` Markdown parses, cutting cold `search` from `2,091.8 → 147.5 ms` (`14.2×`, RSS `-56.9%`) at 5,000 nodes and `11,020.5 → 787.5 ms` (`14.0×`, RSS `-77.2%`) at 25,000 nodes while preserving exact BM25 + recency + centrality + RRF parity. Reads run inside a single explicit SQLite transaction with generation-keyed cache invalidation, and corruption, read-only filesystems, or transient locks auto-rebuild or fall back cleanly to in-memory BM25.
- **Surface ergonomics, fail-all validation, and core English docs (#455).** `drafter` is automatically trimmed and lowercased (`"GPT-5"` → `"gpt-5"`), `distill.sources` resolves unambiguous short `cite_round` coordinates (`3cb03a1b#1`), `cite_round` returns a copy-ready `observation_line`, `create_node`/`update_node`/`distill` return all contract and distillation violations in one response (`violations`), `osk --help` groups all 51 subcommands into 4 layers, and concise English docs (`public-docs/OPERATING.md`, `public-docs/GOVERNANCE-SUMMARY.md`) are added.
- **Codex Desktop & Local Work compatibility fixes (#456).** Excludes nested `codex exec` (`source="exec"`) runs from ordinary conversation capture, reads 7-day-old compressed `.jsonl.zst` rollouts while isolating corrupt zstd streams as `ValueError`, routes Local Work (`codex_work_desktop`) alongside Codex Desktop, adds Windows Store (MSIX) `codex.exe` discovery and migration, and normalizes Windows extended-length paths (`\\?\`).

### v6.2.2

Setup now configures background conversation reviews by default for Claude Code,
Codex and Antigravity (#467). Use `setup.py --apply --no-fork` to keep reviews
inside the session. Updating the engine leaves this device's review settings in
place. To use the new default on an existing device, run setup after updating.

### v6.2.3

Claude Code background reviews run again on current Claude Code (#470). From v6.2.0, a
Claude fork was refused whenever the running Claude Code was newer than the pinned
`2.1.281`, so every Claude conversation fell back to in-session review at turns 9 and 15.
That upper version bound is gone. A fork still runs only on the CLI of the conversation's
own version, and the PreToolUse deny and the fork tool audit stay. `osk doctor` still warns
when Claude Code is newer than the checked version (`2.1.335`), but the warning no longer
turns forks off. Nothing to migrate: restart Claude Code sessions after updating so the
hooks load the new engine.

### v6.2.4

This release is about validator failures that nobody saw and nobody could clear (#472 to
#476). A vault can hold observation lines that the validator's `근거 절` check fails: lines
written before the write check existed, or in a place the write check did not look at.
Until now they showed only to someone who ran the validator, and the only fix was to edit
each note by hand.

After updating, run the vault check once and, if it reports `검증 근거 절`, the repair:

```bash
python _governance/_engine/scripts/setup.py doctor --vault
python _governance/_engine/scripts/setup.py doctor --repair
```

- **The update report has `health`.** `osk.update --apply` measures the validators before
  and after and says which failures the update introduced and which were there before. The
  report of this update has no `health` yet: the engine you update from does the measuring.
- **`doctor --repair` fixes what needs no judgment.** It is two steps, like the update: the
  first run prints the plan and exits with code 2, the same command within an hour applies
  it. It merges an observation section left in the middle of a note, moves link lines out
  of the section, and rewrites a line whose coordinate resolves but whose form is off. It
  deletes no text and keeps `updated`.
- **What is left gets a work order.** Every run writes `.osk/evidence-repair-orders.md`:
  each remaining line, why it fails, and what to do. For a line that names a conversation
  it lists the turns to cite from. Your agent follows it when you ask.
- **`doctor --repair unsourced` is the last step.** Lines whose source cannot be found move
  into a body section, `## 출처 미확인 관측`. The words stay; they stop counting as
  evidence. After it the check passes.
- **A failing check is told at session start.** The engine now runs the validators once a
  day in the background. When the last result is a failure, the session start says so in
  one line; your screen shows it when the failure is new or has changed.

One behaviour changes for writes. `create_node` and `update_node` now refuse a write that
adds an observation-section violation of these kinds: a section after the observation
section (or a second observation section), and a line that points at a note. The refusal
says how to write it instead. Violations that are already in a note do not block edits to
that note. A coordinate that does not resolve is still saved and reported for review.
Nothing to migrate.

### v6.2.5

Antigravity background reviews run again on current `agy` CLI. From v6.2.0, an
Antigravity fork was refused whenever the configured `agy` was newer than the pinned
`1.5.21`, so every Antigravity conversation fell back to in-session review at turns 9
and 15. v6.2.3 removed the same bound for Claude Code (#470) but left this one. It is
gone now. The `1.5.13` floor and the check for the containment flags (`--settings`,
`--input-format`, `--disable-slash-commands`) stay, as do the session `--settings` deny,
the `PreToolUse` gate in the isolated folder and the fork tool audit. Nothing to migrate.

### v6.2.6

Conversations whose capture was stuck for good, and so never reached review, capture again
(#481, #483). There were five causes. After cited records moved to the root `_cited/`, the
inheritance check of a resumed conversation always refused it as crossing scope. A mid-turn
auto-compaction leaves a parent link to a message never written, which broke the lineage of a
copy of a copy. A copy whose original branched inside a turn, or whose transcript changed after
review, carries other text under the same turn ID and was refused. Antigravity compared old
`start:end` turn IDs as they were, and took a message sent again at the same step for a rewind.
A copy that cannot be proven is now captured as the conversation's own from the turn where it
diverges, and turns another conversation already reviewed with the same text close without a
worker.

- **Nothing to do after updating.** The next daily run reads the captures an older engine
  refused again with the current engine. Their unreviewed turns join the backlog from that day.
- **`doctor --vault` reports capture blocks one line per kind:** ended conversations, whether
  the transcripts are still on the device, and the turns no cursor tracks (a lower bound counted
  by turn ID). It says nothing is lost only for kinds whose transcripts remain.
- **Ended conversations (#464).** A Claude conversation no longer drops out of the daily review
  and the backlog for 12 hours when Claude adds metadata to its transcript: the time of the last
  user or assistant row decides. The definition sentence in the governing Mechanism changed, so
  the update plan shows a protected-region change.
- **Daily review replies (#478, #482).** A scope reply that echoes the job's `conversation` is
  accepted when the value matches the job, so `growth run --daily --backlog` no longer stops on
  `item_fault`.

Nothing to migrate. Restart host sessions after updating.

### v6.2.7

Antigravity background reviews come back on a device where a false containment breach had
turned them off (#487). An `agy` review keeps a large tool output in its own
`brain/<conversation>/.system_generated/steps/<n>/output.txt` and shows the model only its
head. Reading that file back was denied, and the fork audit recorded the attempt as a breach.
That breach turned every Antigravity conversation to in-session review for good, and its stated
reason was the review's timeout.

- **The gate and the audit allow the run's own tool outputs.** They allow reads of that
  conversation's own step outputs and nothing else. Every other tool stays denied, and a denied
  call still counts as a breach.
- **`doctor` shows a breach (`fork 봉쇄`):** when it was recorded, which tools, and how the current
  engine judges its run. A new record keeps the run and the hash of the stdout it audited.
  `doctor --repair` clears it, in its usual two steps, when those same bytes pass the current audit.
- **A record from v6.2.6 or older is yours to judge.** It has no hash, and names its tools without
  counts, so no re-audit can show its stdout is whole. `doctor` shows how the old and the new
  rules judge its run, and repair leaves it. Look at the flagged calls in that run's
  `stdout.txt`. If they read the run's own step outputs, delete that host's entry from
  `.osk/fork-containment.json`.
- **An Antigravity review gets 1200 s.** It cannot inherit the conversation and reads it again,
  so the measured review was cut off at 600 s while still writing. Other hosts keep 600 s. The
  daily run waits for a lock held by such a review by trying every 60 s, up to the longest limit
  and within its day budget.

Nothing to migrate. Restart host sessions after updating.

### v6.2.8

Fixes the false-positive secret scan on approved engine copies and stops upstream CI from
running in personal vaults (#496, #497, #498, #499, #500, #501).

- **No false positives on `secrets.py` or its approved copies (#496, #497, #498).** Built-in
  fixture tokens in `_governance/_engine/osk/secrets.py` are now assembled by concatenation so
  the source itself produces zero hits. Historical approved copies of `secrets.py` from releases
  v2.1.0–v6.2.7 left under `_ledger/approved/objects/` are exempted only when both the path and
  the exact SHA-256 hash match one of the 7 released revisions.
- **Safety net and cleanup guidance for existing cloned vaults (#499).** Personal vaults created
  with `git clone` may still carry `.github/workflows/ci.yml`, which triggers upstream CI on
  every push. Upstream `ci.yml` now guards `push` runs to `lpaiu-cs/osk-system`. While an
  unguarded legacy `ci.yml` remains in a personal vault, the sync daemon attaches `[skip ci]`
  automatically to stop unexpected Actions usage, and `setup.py doctor`, `setup.py --sync`, the
  session-start hook, and `osk.update` reports surface a removal notice.
- **Instance release archives for new installs (#500, #501).** Starting with v6.2.8, each GitHub
  Release attaches `osk-system-v6.2.8.tar.gz` and `.zip` without upstream `.github/` workflows
  or commit history. New-install guides now initialize from those archives instead of cloning.

Nothing to migrate. Restart host sessions after updating. If your existing vault was cloned from
the canonical repository and still has `.github/workflows/ci.yml`, remove it with
`git rm .github/workflows/ci.yml && git commit -m "chore: remove upstream osk CI workflow"` (the
sync daemon stops attaching `[skip ci]` as soon as the legacy workflow is gone).

## From v6.0 to v6.1

v6.1.0 cuts what responses and background review spend. There is
no data to migrate. v6.0.1 was not released: the four fixes planned for it (#320, #321, #324, #386) are in this
release.

- **A governance document changed.** Mechanism §9-4 (continuing review of references and organization),
  paragraphs 3, 4 and 5. The organization review belongs to the daily growth run, and it looks only at scopes
  with a signal: hub wiring problems, unresolved references, unfinished moves, a knowledge node whose body is
  empty, a selected node that has vanished from the vault, or ranges of long nodes. Approve the change to the governance region when you apply the update.
- **Write responses changed shape.** The MCP `update_node` response carries `edges` only when the call
  changed edges. The `distillation` in `create_node` and `update_node` responses carries the key, the status
  and, for a step that is not finished, what is left. Scripts that read those fields from the response need a
  fix. What is stored is unchanged.
- **Replace the block you put in your harness instructions.** If you copied the block from
  [Windows native commands](WINDOWS-SHELL.md) (Korean) into an instruction file, replace it
  with the new one. The old block told agents to read a node back with `read_node` after an OSK write. The
  write response already confirms the save, so that read is not needed.
- **Conversation-review runs no longer carry the organization review.** Where a daily growth run is active,
  it carries it. Installations whose daily run does not take rechecks behave as before.
- **New.** The CLI command `routing keep` (the keep decision of a binding review). `read_node` accepts `id`
  and `session`.

v6.1.1 needs nothing beyond applying the update. `growth status` reads each citation-record folder once
per run instead of once per record reference: on a copy of a real vault with 1,225 receipts it went from
16–25 minutes to about 15 seconds, with the same output (#402). The release check gives the full upgrade
matrix more time (#404).

### v6.1.2

Apply the update as usual. Your notes need no migration.

- Search results put the saved summary first. An old title still opens the same note. If you replace or
  remove existing text and omit the summary, `update_node` can return `review_summary`. Compare it with
  the new decision. If it needs correcting, send the new summary with the write response’s `new_hash`
  as `expect_hash`.
- The session-start message shows the installed version recorded in the update journal.
- `validate` reports that it checks URL format and leaves the assessment of whether a source supports a
  claim to the reader. The [refund example](GETTING-STARTED.md#try-a-decision-change) shows how a policy
  change flags an earlier customer reply for review.

### v6.1.3

Apply the update as usual. Your notes need no migration. The scheduled growth run no longer stops the day's
conversation review because of one batch (#420).

- A worker that ends its message with its review packet inside one code fence is read. If the packet still
  cannot be read, the runner resumes the worker's session and asks once more for the packet alone. That turn
  is kept under `retry/` in the run's folder.
- An item the packet got wrong is dropped for the day and the queue goes on. Two batches in a row with item
  errors and no progress stop that queue (`item_fault`). The day's result counts the dropped items in
  `item_errors`.
- A single `growth run` that only dropped items now exits with 0. A store error while applying the packet is
  kept in `final_reviews.faults` and still fails the run (exit code 1).

### v6.1.4

Apply the update as usual. Your notes need no migration. This patch fixes hub/citation consistency and
Antigravity harness bugs, and adjusts the Antigravity harness grade to match measured capabilities.

- Fixed hub link generation and untracked conversation citation recording (#424).
- Prevented the Antigravity conversation capture cursor from getting stuck when round IDs change on async
  wakeup (#425).
- Fixed Antigravity harness parity issues (#430, #431, #432): subagent session isolation, async
  `PreInvocation` filtering, rewind `step_index` handling, `turn_at`/`growth_daily` inflow, `systemMessage`
  injection, and the `hub-2.36.0` version check.
- Adjusted Antigravity from B Grade to C Grade to reflect the lack of background `fork` KV-cache
  inheritance and Windows `cmd /c` path-quoting constraints (#434).

### v6.1.5

Apply the update as usual. Your notes need no migration. This patch fixes two places where a conversation
review worker in the scheduled growth run was refused a write or could not see the middle of an answer (#442).

- A cited round in `distill.sources` no longer needs a hash. The worker instruction asks for the `round_ref`
  that `cite_round` returned, and nothing else. It used to ask for a hash as well, which `cite_round` does not
  return, so workers passed some other hash and were refused with `source changed since selection`. In the
  operating instance, 24 of the Claude worker's 41 deferrals came from this refusal.
- A hash that does not match a cited round is now reported as not being that round's hash. A node source
  that no longer matches is still refused with `source changed since selection; pending`.
- The default selection of `read_cited` (a single turn, no query) no longer cuts each event at 1,200
  characters. The user's words and the response share the budget (6,000 characters by default): each is sure
  of half and may use what the other leaves. A long answer after a short request is shown whole within the
  budget. Range reads and `query` reads are unchanged.

## From v5.6 to v6.0

v5.7.0 was not released. v6.0.0 adds no feature: it restructures the engine.

- **Nothing to do.** The governing documents did not change and there is no
  data to move. The 12 MCP tools and 48 CLI commands keep the names and
  arguments they had in v5.6.0. Older notations and older locations still read
  as before.
- **Scripts that call engine functions directly need a fix.** This means
  scripts that put the engine on `PYTHONPATH` and call functions of `osk`. If
  you only use the MCP tools or the `osk` commands, nothing changes for you.
  - A function that uses the vault takes it as its first argument. Open it with
    `Vault.open()` after `from osk.vault import Vault` and pass it. Before, the
    vault was fixed once when the engine was imported.
  - The large modules were split (`write`, `integration`, `growth`, `update`,
    `approvals`, `graph`). Read a moved function from its new module.
  - Underscore names that other modules used lost the underscore.
  - The one-line commands in [SETUP](SETUP.md) already have the new shape.
- **A few errors surface in a different place.** A healthy vault does not show
  any of these.
  - A ledger with a deeply nested row or bytes that are not UTF-8 is reported
    as damaged. Where the error type is printed, it reads `LedgerDamage:`
    instead of `ValueError:`.
  - Frontmatter with deeply nested blocks is a parse failure of that one file.
    Before, the parser crashed.
  - An exception raised while reading a node that is not a parse failure is no
    longer dropped quietly as a "broken file". It fails that call.
  - The validator no longer dies when one check raises an unexpected exception.
    It records the failure for that check and goes on. Two or more stale
    regions are reported in name order.
  - In a scheduled growth run's result packet, a recheck item of the wrong type
    is refused on its own. Before, the whole packet was refused.
- **The validator report loses "보호영역 생애 fixture".** It runs 24 checks
  instead of 25. That check ran the designate, approve, revert and release
  cycle of a protected region in a temporary vault on every validation. It
  tested the engine, not your vault. The engine's test suite runs the same
  cycle.

## From v5.5 to v5.6

v5.5.1 was not released. Its changes ship in v5.6.0.

- **The constitution redefines knowledge and centrality (#309, #310).**
  Knowledge is a hypothesis that explains observations, and centrality has two
  axes: explanatory centrality E and dependency centrality D. Search ranking
  still uses D (incoming dependency) only. References made by hubs no longer
  count toward D, so nodes that hubs list may rank slightly lower.
- **The evidence section is now the observation section `# 관측`.** New
  sections use `# 관측`. The old `## 근거` still reads, so nothing is needed
  right away. After the update, `osk doctor` reports how many nodes to move and
  `osk doctor --migrate` renames the headings in one go. Only the heading line
  changes and `updated` stays. Recheck records are carried to the current
  definition first, so no recheck candidates appear; a node referenced by
  heading range (`derived-from` or a body link) and a node whose body opens
  with `## 근거` are held. Growth comparisons
  that hash the whole file may come up once more. Nodes in a protected region
  remain as a changeset (`osk approve`).
- From now on, bulk migrations that come with an upgrade are checked by
  `osk doctor` and applied with `--migrate`. Its first run only lists what it
  would move and exits with code 2; run the same command again within an hour,
  after confirming, to apply. Moving cited records from their old places into
  the root `_cited/` is part of the same command.
- **An agent searches before it writes a new node (#273, #314).** `create_node`
  is refused until `search` has been called once in that session (one osk MCP
  server process). The instructions tell agents to search the topic first and
  to link a found node only when they rely on its claim. A script that calls
  the MCP surface directly calls `search` first.
- **The scheduled growth run rests instead of keeping a budget (#301, #306).**
  Nothing to do.
  - The weekly budget per provider is gone. A provider rests once its weekly
    use reaches 90%: Codex by its weekly window (even with credits left), Claude
    by the weekly figure in the latest Claude run's rate-limit notice. When
    every provider rests, the day ends as `rest`, not as a failure.
  - A worker fault stops only that queue for the day. One batch without
    progress no longer stops the day.
  - A Scope batch takes small tails of the same scope's conversations along,
    up to 9 turns.
  - Each day's run is logged in `.osk/growth/days.jsonl`. When days pass without
    a batch, including days the run never started, the session start says so.
  - The conversation-review fork takes over rechecks only on a day the
    scheduled run did not finish its recheck queue.
- **`osk doctor --vault` checks the vault's content (#308).** It reads only:
  migrations still due, record conflicts, validator findings, work the
  scheduled review left, and the conversation-review backlog with estimated
  tokens. `osk growth run --daily --backlog` works through that backlog with
  Scope batches only, outside the daily limit.

## From v5.4 to v5.5

- v5.5.0 changes anchor edits on large nodes and the evidence-line rule, and
  fixes four defects in reading Claude transcripts. Nothing to do.
  - Give `read_node` a quote from the body as `view`. When the quote matches
    one place, you get that paragraph and one paragraph on each side, and that
    text works as `old_text` for `update_node`. An `update_node` refused
    because its anchor matches several places returns the range of each match
    as `views`.
  - The distillation and conversation-review instructions changed: an evidence
    line without a body change is only for support (`지지`). A condition
    (`조건`) or counterexample (`반례`) changes the body too.
  - Capturing a Claude copy that wrote its parent's U+2028 as a line end no
    longer stops (#252, #262). A background task's notice no longer counts as
    your turn (#275), and turns a rewind left behind leave review, also when
    the app rewinds into a copy (#235). Rounds already tracked stay as they are.

## From v5.3 to v5.4

- **Sync daemon users: run the setup tool for sync once after the update.**
  v5.4 lets `setup --sync` register the daemon on a vault without a remote (it
  then only commits), and makes the daemon transfer only to the fetch and push
  targets that setup checked and recorded in `.osk/sync-targets.json`. A daemon
  registered before v5.4 has no such record, so after the update it commits but
  does not fetch or push, and logs `전송 보류` each round, until you run
  `python _governance/_engine/scripts/setup.py --apply --sync` (two steps, as at
  install): it checks and records the current `origin` and push targets. A
  daemon you registered by hand needs the file itself:
  `{"origin": "<fetch URL>", "push": ["<push URL>"]}`. Until then, every session
  start says so on your screen (`osk-system 동기화가 멈췄다 — 전송 보류 …`) and
  `doctor` warns about `동기화 데몬`.
- **Move older non-node `derived-from` entries with the migration command.** In
  v5.4 `derived-from` takes nodes only (Constitution Art. 8(5)–(6)). Older
  entries are still read, but the `evidence-section` validator reports them as
  left over.
  - `osk evidence migrate` only plans. It writes what happens to each
    node to `.osk/evidence-section-plan.md`.
  - `--apply` moves them (v5.4.0 asks for a terminal confirmation first): each entry becomes a
    `지지` line at the node end and leaves the frontmatter. The date is that of
    the commit that brought the round (for a file or URL, the commit that first
    added the entry), so the vault needs its Git history.
  - The migration record goes to `_ledger/migration/`. An entry that cannot
    become a line stays in the frontmatter as held, with its reason in the
    result.
  - A moved node gets a new `updated`, so search ranks it as recent for about a
    month. The body before the evidence section is unchanged, so no recheck
    candidate appears.
  - From v5.4.1 the engine turns the validator on once it has no violations.
    On v5.4.0 you turn it on with
    `osk validators --activate evidence-section`.
- v5.4.1 takes steps off your hands (Bylaws §11(3) as amended). Nothing to do.
  - Once a day the engine checks each validator rule that has no record yet
    (`cluster-overview`, `evidence-section`) and activates it when it finds no
    violations. A rule you already turned on or off stays as it is; turn one
    back on with `osk validators --activate <rule>`.
  - `osk evidence migrate --apply` no longer asks for confirmation. If the
    migration is still pending, the agent plans and applies it right after the
    update.
  - The input hook no longer counts a turn the harness inserted, such as a
    background task's completion notice, as your input, and an organization
    review this conversation already got whole comes back as one line until it
    changes (#275). Restart the harness after the update.
- v5.4.2 fixes two defects. Nothing to do.
  - Anchor edits (`old_text` of `update_node`, the scope memory's `edits`) also
    match text whose `#number` the tag defence spaced off when it was stored, so
    an anchor copied from what you just wrote is no longer refused (#292).
  - A Scope node may cite a ledger (`_ledger/`) record as evidence.
    Constitution Art. 8(3) puts no scope limit on non-nodes; only the ledger was
    missing from the allow list and was refused as a cross-scope reference.

## From v5.2 to v5.3

v5.3 adds recency, centrality and locality to search ranking (Bylaws §8 3, Mechanism §8 8). It
also fixes conversation review where the live instance showed it falling short.

- It moves or rewrites no notes or records, so there is nothing to migrate and nothing to do.
  After the update, restart the harness so that its MCP server loads the new engine.
- Updating from v5.2.0 also brings the v5.2.1 fixes: subscription fork review is restored (#221),
  and a backlogged review's range can be read at once (#219·#220).
- v5.3.1 adds two capture fixes, with nothing to migrate either:
  - A Claude record whose string newlines were written unescaped, splitting it over several lines,
    no longer stops the whole conversation's capture (#243). The rejoined lines are listed in
    `coverage.rejoined_lines`.
  - A cursor whose native transcript stays missing for seven days closes as lost (#244). The daily
    batch stops retrying and listing it, and its unreviewed native turns move from the review queue
    to `source_lost.refs`. The clock starts when the daily batch first sees the cursor after the
    update. If the transcript comes back, the cursor reopens.
- v5.3.2 fixes the scheduled growth run's Claude worker fallback (#257), with nothing to migrate either.
  - Inside the Store package of Claude Desktop, setup wrote the Claude command's CLI as
    `%APPDATA%/Claude/claude-code`. The scheduled run cannot see that folder, so on days Codex was
    spent the Claude worker never ran.
  - Such a pin now follows the one Claude-Data install. The command file needs no edit.
- v5.3.3 fixes two defects of the scheduled growth run, with nothing to migrate either.
  - The weekly limit adjustment counts dates (#258). Its time is written after capture, so it used to
    fall a few minutes short on the seventh day and slip a day.
  - A conversation review no longer picks an organization or recheck job that ended twice without
    progress this week, and lists the skipped jobs in the plan's `stalled` (#259). Its own
    conversation's review job is never skipped.

- **Search ranking changes (#170).** Relevance (character-bigram BM25) is multiplied by
  `1 + recency + centrality + locality`.
  - A node whose name equals the query still comes first.
  - `search` takes `session` (the project key). Nodes in its bound scopes are pulled forward and
    never filtered out. The session-start text points to `search(session=…)`.
  - The `score` in results is now this exposure score.
- **A Claude turn that ends in a tool call closes at the next prompt (#218).**
  - A turn ended by the desktop app's next-step box or by `ScheduleWakeup` has no `end_turn`, so the
    next human prompt joined it.
  - Now a prompt with another `promptId` closes the open turn before it.
  - The rule applies to turns tracked after this release first reads a conversation. Turns tracked
    before that keep their boundaries.
- **Conversation review is blocked less often (#226·#227·#228).**
  - A Stop fork reads the pending turns that compaction dropped from its context with one range
    read (`read_cited(conversation=…, through=…)`).
  - Proof lookup scans receipts only when a pending turn was cited, and skips receipts older than
    the earliest pending turn. A long receipt history alone no longer reads as "incomplete".
  - The notice "[osk 백그라운드 검토 대기 — …]" (background review pending) appears only while that
    conversation's own review is unfinished.
- **Rebinding records from before v5.2 read as replacements (#216).**
  - Back then a rebinding replaced the binding, so a scope's old name no longer returns to the
    binding set.
  - A binding to a scope that no longer exists goes to the organization review to be released.

## From v5.1 to v5.2

v5.2 keeps cited records in one place and makes bindings belong to the project
rather than to the session (Constitution art. 4 §3 and art. 8 §3, Bylaws §2 and
§3 9–10, Mechanism §6-2 6 and §9 5). It also runs the scheduled growth run as
daily batches sized each week, and narrows conversation review: no fork for
conversations started in the Codex app, and only the osk tools inside a fork.
It moves or rewrites no notes or records; there is nothing to migrate. On the device that hosts the scheduled run, register it again
(below).

- **Cited records are written to the root `_cited/`.** New records are created
  as `_cited/.records/<record>.txt`, not under a scope or under Person. Records
  under a scope's `_cited/` or `_raw/` and under `00_Person/_cited/` are read
  where they are as records of the same name, and new rounds of the same name
  are appended there. Old coordinates (`00_Scope/<scope>/_cited/…#N` and the
  like) still resolve. Moving legacy records to the root is a separate change
  set.
- **`cite_round` lost its `space` argument.** Citing needs no landing; a
  conversation without a scope cites right away, and scope is decided when a
  node is written. `read_cited` with no arguments lists the root records.
- **Bindings are a set per project.** The key the hook derives from the working
  folder (the former "session key") is the project key. A node or scope-memory
  write with an explicit `space` is no longer refused for a scope outside the
  binding; it adds that scope to the binding. A write without `space` goes to
  the primary scope. The primary scope is designated, not written into
  existence: a conversation review passes `primary_scope` in its
  `integration review` JSON, or run
  `osk routing primary --project <key> --scope <scope>`. **Binding records from
  before v5.2 read as the primary scope**, so existing projects keep their
  default landing.
- **The SessionStart hook injects the memory of every bound scope** (primary
  first). A project without a primary scope is told to pass `space` on every
  write.
- **The organization review audits bindings.** Projects with more than three
  bindings, with bindings that grew, or without a primary scope are listed;
  the review records keep / unbind after moving nodes / propose a split /
  designate the primary as `bindings` in `organization review`.
  `osk routing show` lists the candidates.
- **A Scope node may cite any cited record** (Constitution art. 8 §3). Moving a
  node born in another scope no longer requires rewiring its evidence. Domain's
  ban on citing records directly stands.
- **Codex compressed rollouts are read (#203).** Codex compresses a
  conversation log left untouched for 7 days to `.jsonl.zst` in place. Engines
  up to v5.1 took that for a lost source and blocked its capture and review.
  This release finds and decompresses them; byte bounds and fingerprints count
  the plain bytes, so compression alone is no new turn. Decompressing needs
  `zstandard`: **reinstall `requirements.txt` on every device.** The next
  scheduled run or `integration catchup` captures the blocked conversations
  again (procedure in [growth-status.md](growth-status.md#codex-압축본-203),
  Korean).
- **Codex reverted turns are accepted (#208).** Editing and resending a sent
  turn in Codex (`thread/revert`) takes that turn out of the conversation.
  Engines up to v5.1 then refused capture and the response growth count for
  good if the turn was already tracked. This release drops an unreviewed
  reverted turn from the cursor; nothing to do, the next capture continues
  ([growth-status.md](growth-status.md#codex-되돌리기-208), Korean).
- **The scheduled run works in daily batches (#175).** It is now
  `growth run --daily`: capture once, then batches (a Scope job alone for 900
  s, other queues three at a time for 600 s) until the day's limit or a
  1.5-hour budget. The limit is set again every 7 days from the week's inflow,
  backlog and usage. Before each batch the run reads the Codex limits without
  inference; on a day Codex is exhausted, credits included, a Claude worker
  runs the batch instead. Limit rejections are waits, not failures. **On the
  device that hosts the scheduled run, run
  `python _governance/_engine/scripts/setup.py --interactive --schedule` once,**
  with `--at HH:MM` if the run was not at 09:00 (re-registering sets the time
  again). It replaces the older task that calls this vault (an
  `osk-domain-growth` task included) with one that runs Python directly with
  `--daily`, limited to two hours under Task Scheduler and systemd. When the
  command is Codex and a Claude CLI is found, it also creates
  `.osk/growth-command-claude.json` for that worker; the Claude adapter now
  also finds the desktop app's CLI under its build-hash folder (#206). Existing command files are kept: in a Codex
  command, replace `approvals_reviewer="auto_review"` with
  `mcp_servers.osk-system.default_tools_approval_mode="approve"`. Automatic
  review approved every osk call and spent 27–29% of the scheduled run's tokens
  ([SETUP](SETUP.md), Korean, "Scope에서 Domain으로 정기 재검토").
- **Conversations started in the Codex app are not reviewed during the
  conversation (#204, Mechanism §9-3 1).** A fork could not reuse their cache, so they get neither
  a fork nor the in-session 9/15 review; the scheduled run integrates them after
  they end. `false` in place of a path in `.osk/response-growth.json` turns a
  harness off the same way.
- **Forks use only the osk tools (#85).** A Claude fork denies every call except
  the osk MCP tools and `ToolSearch`. A Codex fork runs read-only and denies
  calls outside the osk MCP with a hook, and starts only when Codex reports that
  hook enabled and trusted; otherwise the conversation falls back to the
  in-session review. Tool definitions stay as the source had them, so the cache
  holds ([response-growth.md](response-growth.md#fork-tool-restriction-85)).
- **Hooks no longer read transcripts (#192).** The start, input and Stop hooks
  hand capture and the CLI checks to a detached worker and return. `doctor`
  warns about a hook registered with a limit under 30 seconds; the
  `setup.py --interactive` run above replaces it.
- **Update every device together.** A v5.1 engine does not read the root
  `_cited/` as cited records, so nodes citing them show unresolved references
  there, and it refuses writes outside the binding.
- **Ratification.** This release ratifies the amendments to Constitution art. 3
  §6, 4 §3, 5 §2, 8 §3 and 11 §3, Bylaws §1, §2, §3 9–10 and §7 2, Mechanism
  §1, §4-1, §6-1 4, §6-2 6, §8 2, §9 5, §9-2, §9-3 and §9-4 3, and Workbench
  Contract 2–3. The reasons are in the record
  `2026-10-13-cited-root-and-project-binding`, in #189 and #190, and for
  Mechanism §9-3 1 in #175 and #211.

## From v5.0 to v5.1

v5.1 also tracks conversations that have no scope yet, and their review decides
where they belong (Bylaws §3 9). v5.1 does not move or rewrite your notes and
records, and there is nothing to migrate.

- **Conversations without a landing are reviewed.** Earlier releases did not
  track a conversation whose session key was not bound. Now its turns are
  tracked, and the review first decides whether anything is worth keeping. If
  nothing is, the conversation is closed without a scope. If something is, the
  conversation's first citation fixes its landing. After the update, the first
  hook or scheduled run captures the conversations left without a landing once
  more.
- **`cite_round` takes `space`.** A conversation without a scope lands where its
  first citation names `00_Scope/<name>`. A conversation that keeps only what
  belongs to Person cites with `00_Person`, into `00_Person/_cited/`, and writes
  Person nodes only under the facet's active statute.
- **One-off workspaces do not bind their session key.** A session opened in a
  Codex desktop chat folder, a Claude desktop scratch workspace or an
  Antigravity playground does not follow its key's binding, even an existing
  one. Give `space` on each write in such a conversation, and no `session`. The
  engine's rules apply only on Windows; for another OS or harness, add rules as
  described in [SETUP](SETUP.md) (Korean), "일회성 작업 폴더".
- **Recheck marks recorded before v5.0 (v4.x) hold.** The carry at session start and in
  scheduled runs now also rewrites, in the current definition, that a version was
  made by a recheck (`cascade`) and that a correction waits for your review.
  Editing only a `## 근거` section no longer releases either mark.
- **Update every device together.** A v5.0 engine reads what v5.1 writes, except
  the records in `00_Person/_cited/`, which it does not read as cited records (Person
  nodes that cite them show dangling references there). It also binds the keys of
  one-off workspaces and does not track conversations without a scope.
- **Ratification.** This release ratifies the amendments to Constitution
  Article 6 (8), Bylaws §2 8, §3 1 and §3 9, and Mechanism §1, §4-1 2, §6-2 3,
  §6-2 6, §9 5 and §9-4 3. Their reasons are in #179 and #177.

## From v4.1 to v5.0

v5.0 stops copying conversations into the vault. The hooks track each finished
turn on the device, and the conversation stays in the harness's transcript. A
node cites only the turns it needs: the new MCP tool `cite_round` copies your
words from the transcript into `00_Scope/<scope>/_cited/`. v5.0 does not move or
rewrite your notes and records, and there is nothing to migrate.

- **Rename the tools in client settings.** `cite_round` and `read_cited`
  replace `append_raw` and `read_raw`; `read_cited` takes the same arguments as
  `read_raw`. If an MCP client's allow or deny list names the old tools, such
  as `autoApprove` or `disabledTools`, a Claude Code permission rule like
  `mcp__osk-system__read_raw`, or a Codex approval setting, change it to the
  new names. The CLI commands `raw append` and `raw status` are gone;
  `raw migrate` stays.
- **`_raw/` stays.** Records that earlier releases wrote under `_raw/` stay
  where they are and stay readable, and the coordinates that nodes cite keep
  resolving. A conversation that already has a `_raw/` record adds its new
  citations there. Rounds stored before the update and not yet reviewed stay in
  the review queue.
- **New turns are reviewed in their conversation.** The conversation reviews
  them at turns 9 and 15, or its Stop fork does. A conversation that ends
  before its review is picked up by the daily or explicit `growth run`, which
  reads only its unreviewed turns from this device's transcript through
  `read_cited`. The run also reviews rounds stored in `_raw/`.
- **Stalled Claude turns are reviewed too.** A Claude turn left without a final
  answer for 12 hours closes as an interrupted round and goes to review, and a
  message you send while a turn runs stays among that turn's words. Turns tracked
  before the update keep their boundaries and wording.
- **Closed reviews stay closed.** After a review is acknowledged, osk checks
  only that its node still exists, stays in its top-level cluster and still
  cites its source; a break is reported in `growth status`, not reopened.
  Editing the node, moving its hub link or pruning shared memory no longer
  sends the conversation back for review. Repair entries that the earlier
  recheck left are closed the first time osk sees that conversation. If you
  correct a stored or cited round, register it with `integration reopen`.
  Scripted `codex exec` runs, osk's own scheduled runs included, are neither
  tracked nor reviewed.
- **Full-body edits show what they dropped.** A full-body `update_node` also
  returns `dropped`: the paragraphs, list items and headings of the old body that
  the new body no longer contains word for word. Anything dropped by mistake can
  be restored with an anchor edit.
- **Update every device together.** A recheck that the agent could not judge
  is recorded in the growth ledger as a deferral (`outcome: deferred`). A v4.1
  engine reads that record as ledger damage and stops its growth runs, so bring
  every device that syncs the vault to this release before you use it.
- **Ratification.** The amendment to the governing documents behind this
  change takes effect only when a release ratifies it. Its reasons are recorded
  in `_governance/records/2026-10-04-cited-capture.md`.

## From v3.x to v4

v4 keeps reading every layout and ledger that v3 wrote
([FORMAT §8](FORMAT.md#8-compatibility-promise)). It stops accepting a few
placements and values that v3 let through, and it records a few things that v3
did not. It does not move or rewrite your notes and records.

Run the commands from the vault root with `PYTHONPATH` set, as in
[Getting started, Step 2](GETTING-STARTED.md#step-2-install-the-engine-and-record-the-release-baseline).
The examples use the macOS/Linux form (`.venv/bin/python`). On Windows, use
`.venv\Scripts\python.exe`. Where a path starts with `00_Scope`, use your own
Space root (`00_Scope`, `Scope` or `= Scope`). Do not rename legacy roots by
hand ([space-layout migration](space-layout-migration.md)).

### Update

1. Push the vault to your private remote, or back it up.
2. Update one device as usual: `.venv/bin/python -m osk.update --to v4.0.0 --apply`,
   read the plan, then run the same command again to apply it. Coming from
   v3.20.x, follow the first-transition note in [SETUP](SETUP.md) instead.
3. Restart every Claude Code and Codex session, and reinstall the requirements
   if `requirements.txt` was updated.
4. **Record the protection of `_governance`** if `.venv/bin/python -m osk.cli status`
   does not list it under `protected_regions`. The v3 updater that applied v4
   cannot designate it. Run the same-tag update once more, plan and confirm:
   `.venv/bin/python -m osk.update --to v4.0.0 --apply`, twice. It changes no
   files and reports `"governance_protected": "established"`. Do this on one
   device only. If the plan says `"protect": "withheld"`, the files listed under
   `unattested` differ from the release. Often they are `<file>.local-<version>`
   copies left by an earlier `--adopt`: keep what you need elsewhere, delete
   them, and run the same-tag update again. If you changed a governance document
   on purpose, review it and protect the folder yourself with
   `.venv/bin/python -m osk.cli protect _governance`.
5. Run `.venv/bin/python -m osk.cli validate` and fix what it reports (below).
6. Commit. On the other devices: pull, restart the sessions, and reinstall the
   requirements if they changed. Update every device that writes to the vault.
   A v3 device can still create what v4 rejects.

### What v4 records on its first run

All of it is appended, never rewritten. Commit it, or let the sync daemon.

- `00_Scope/Workbench/_ledger/routing.jsonl`: one ownership row for a session
  key, written by the first session start under v4 in a Git repository
  (reason `저장소 동일성 기록`), and not again.
- `approvals.jsonl`: one `protect` row for `_governance` (step 4), with its
  content-addressed objects in `_ledger/approved/objects/`.
- `rechecks.jsonl` (new): one `bound` row with reason `기준선` for each
  `derived-from` pair, written once by the first session start, node write or
  growth run. From then on, when what a node cites changes, the citing node
  becomes a recheck candidate: the body of a cited node, the content of a cited
  file, or the section of a cited heading. A change to a node's summary or links
  alone does not count. See the recheck section of [SETUP](SETUP.md).
- `osk-repo-identity` in the Git directory of each project repository: a cache
  outside the vault that Git does not track.

### What v4 no longer accepts

`validate` names every case. The files stay as they are until you act.

| v3 let it through | v4 | What to do |
|---|---|---|
| Nodes in a folder whose name begins with `_` or `.` (`_inbox`, `W1/_drafts`), or a node file whose name begins with `.` | Not a node place: not indexed, read, searched or written. `validate` fails with `비노드 구획에 노드형 파일: <path>` ("node-shaped file in a non-node area") | [Move them](#moving-nodes-out-of-underscore-and-dot-folders) |
| A node file directly under a Space root (`00_Scope/note.md`) | Not a node place; `validate` reports it | Move it into a cluster |
| `author` other than `user` or `agent`; a `drafter` that is not a lowercase model name; a `created` or `updated` time that does not exist on the calendar | Contract violation: `validate` fails and the node cannot be updated | Fix the value in the frontmatter |
| Two files with the same `id`, or one node file reachable at two places through a file-system link | Reading, writing and moving it are refused by name as well as by id; the refusal says how to resolve it | Keep one copy; remove the other copy or the link |
| A move that breaks a reference rule (a Scope node linking another scope, a Domain node citing `_raw`) | `move_nodes` refuses it before writing | Fix the references, then move |

### Session keys

- Repositories that share a folder name but not a root commit no longer share a
  session key. The first of them to start a session under v4 keeps the name; the
  others get `<name>-<first 8 characters of the root commit>` and start unbound.
- Git submodules and worktrees of bare repositories now use their own name
  instead of `modules`, and also start unbound.
- To keep writing into the scope such a repository used before, give that scope
  as `space` on its first write; several keys may share one scope. Folders
  outside Git still share a key by name.

### Moving nodes out of underscore and dot folders

v4 does not move them for you: a rename changes paths that ledgers, approvals
and `_raw` coordinates record. For each folder that `validate` reports:

1. If the folder is a Scope, settle its pending evictions first. List them with
   `.venv/bin/python -m osk.cli tidy list` and record each disposition with
   `tidy settle`.
2. Check protected regions before you move anything. `protected_regions` in
   `.venv/bin/python -m osk.cli status` lists each region and its state.
   - If the folder itself, or a folder under it, is a protected region, first
     settle each such region's pending changeset with `approve` or `revert`.
     Then release it with `.venv/bin/python -m osk.cli unprotect <old path>`.
     A protection is tied to its path and does not follow a move. If you move
     the folder without releasing the protection, three things are blocked. The
     old path can no longer be approved, because the directory is gone. It
     cannot be released either, because its changes are pending. The new path
     stays unprotected.
   - If only a folder above it is a protected region, there is nothing to do
     here.
3. Rename the folder and its hub to a name without the prefix. The hub is the
   node named like its folder:

   ```bash
   git mv "00_Scope/W1/_drafts" "00_Scope/W1/drafts"
   git mv "00_Scope/W1/drafts/_drafts.md" "00_Scope/W1/drafts/drafts.md"
   ```

   Right away, protect each region you released in step 2 again, at its new
   path: `.venv/bin/python -m osk.cli protect <new path>`. The working copy at
   that moment becomes the initial approved state, so do this before you change
   anything else. Later edits then become that region's changeset, which you
   review in step 5.

   The hub's title changes with its file name, so update the links to it, such
   as `[[_drafts]]` in the parent hub.
4. If you renamed a top-level Scope, such as `00_Scope/_inbox` to
   `00_Scope/inbox`:
   - Rename its scope memory, `00_Scope/Workbench/_scope_memory/_inbox.md`, to
     `inbox.md`.
   - Its `_raw/` moved with it, so `derived-from` coordinates that spell the old
     path (`00_Scope/_inbox/_raw/…#N`) no longer resolve. `validate` lists them
     under `dangling_refs`; replace the old path in each.
   - Rebind each session key that was bound to it. The key is the `session="…"`
     shown at session start. There is no command for this, so call the engine
     function that appends the new binding (Mechanism §6-2 6: a binding changes
     by a new row):

     ```bash
     .venv/bin/python -c "from osk import write; from osk.vault import Vault; print(write.bind_session(Vault.open(), '<key>', 'inbox', 'v4 upgrade'))"
     ```

5. Review the changesets of protected regions. In a region that contains the
   folder, the move is the changeset. In a region you protected again in step 3,
   the links and coordinates you fixed afterwards are. Review each, then approve
   it with `.venv/bin/python -m osk.cli approve <region>`.
6. Commit, restart the sessions, and run `validate` again.

If you already moved a protected folder without releasing it, rename the folder
and its hub back, then start again from step 2.

For a node file whose name begins with `.`, rename the file without the dot.

### Other changes you may notice

- In v3, `update_node` treated every heading of one node as the same basis:
  adding `[[X#B]]` next to `[[X#A]]` changed nothing, and removing one removed
  both. v4 keeps each heading. If a node relies on several sections of another
  node, check that all of them are still cited.
- A node id given as `derived-from` is stored as the node's title link.
- New warnings, not failures: `governance_unprotected`, `duplicate_edges` and
  `rechecks`.
- The MCP server does not start if the installed `mcp` package cannot refuse
  unknown arguments. `_governance/_engine/constraints.txt` pins the versions that
  CI tested.
