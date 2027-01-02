# osk-system on-disk format

> **Non-normative commentary.** This document explains the
> [`_governance/Mechanism.md`](../_governance/Mechanism.md) of the release it
> ships with, as a commentary under [Bylaws](../_governance/Bylaws.md) §10 5.
> The Mechanism, written in Korean, governs. Where this text and the Mechanism
> conflict, the Mechanism wins.

Citations such as "Mechanism §3 1" name a section and its numbered item. Other
governing documents are cited by name: [Constitution](../_governance/Constitution.md),
[Bylaws](../_governance/Bylaws.md) and the
[Workbench contract](../_governance/Workbench-Contract.md). A statement without
a citation describes what the engine in `_governance/_engine/osk/` does where
the Mechanism leaves the detail open. Paths are relative to the vault root and
use `/`.

| Term | Meaning |
|---|---|
| Space | One of three top-level knowledge areas: Scope, Domain, Person |
| scope, domain, facet | A top-level cluster in the Scope, Domain or Person Space |
| cluster | A directory of nodes; clusters nest |
| hub | The node named like its cluster directory |
| node | A Markdown file in a node location with the frontmatter of section 2 |
| Predicate Edge | A typed reference in frontmatter: `derived-from` or `conflicts` |
| ledger | An append-only JSON Lines file under `_ledger/` |
| region | A directory under approval control (a protected region) |
| cited record | The append-only record of one session's conversation rounds that nodes cite |
| scope memory | One short shared note per scope |

Contents: [1. Vault layout](#1-vault-layout) ·
[2. Node files](#2-node-files) · [3. Identity](#3-identity) ·
[4. Ledgers](#4-ledgers) · [5. Approval store](#5-approval-store) ·
[6. Cited records and scope memory](#6-cited-records-and-scope-memory) ·
[7. Release attestation and updates](#7-release-attestation-and-updates) ·
[8. Compatibility promise](#8-compatibility-promise)

## 1. Vault layout

A vault is one self-contained directory tree, normally a Git repository
(Mechanism §1 1).

| Path | Contents | Nodes |
|---|---|---|
| `00_Scope/<scope>/` | a scope: nodes and sub-clusters (engines before v5.2 also kept `_cited/` here; section 6.1) | yes |
| `00_Scope/Workbench/` | the operational scope (table below) | in `transit/` only |
| `00_Domain/<domain>/` | a domain | yes |
| `00_Person/<facet>/` | a facet | yes |
| `00_Person/_cited/` | v5.1 cited records awaiting migration to `_cited/.records/` (section 6.1) | no |
| `_cited/` | the cited records, outside every Space (Constitution art. 4 §3; section 6.1) | no |
| `_governance/` | the governing documents and `records/` | yes, special |
| `_governance/_engine/` | the engine, sync tools and test suite | no |
| `_sources/` | shared source material such as images and PDFs | no |
| `.osk/` | device-owned configuration, update transactions and run outputs (section 7) | no |
| any other top-level directory (`public-docs/`, …) | support files | no |

(Mechanism §1 2 and §1 4.)

**Space roots.** The roots are `00_Scope`, `00_Domain` and `00_Person`
(Mechanism §1 4). The engine also reads a Space root whose prefix differs
(`= Scope`, `Scope`, and likewise for Domain and Person) and uses, per Space,
the root that contains data. A root that contains only `.gitkeep` or
file-manager metadata (`.DS_Store`, `Thumbs.db`, `desktop.ini`, `._*` files)
counts as empty. If two roots of one Space contain data, the engine stops and
merges nothing. A Space root is a local directory, not a symbolic link or
junction. Engine updates never rename a root, and paths stored in ledgers,
approval objects and record coordinates are never rewritten; a stored path that
begins with any of the three spellings resolves to the root in use. Renaming a
root, or moving data between roots, is a separate reviewed change.

**Clusters and hubs.** A cluster is a directory. A directory directly under a
Space root is a top-level cluster; a directory inside a cluster is a
sub-cluster, to any depth. A node belongs to its top-level cluster however deep
it sits (Mechanism §1 2). The hub of a cluster is the node whose file name
equals the directory name, as in `00_Domain/Chess/Chess.md`; nothing inside
the file marks it (Bylaws §3 6–7). Nodes live only inside clusters: a file
directly in a Space root is not a node. Outside Workbench, the first node the
engine creates in an empty cluster is that cluster's hub. It opens a sub-cluster
only inside a cluster that has a hub (Mechanism §6-2 3).

**Workbench.** `00_Scope/Workbench/` is a scope with a fixed inner layout
(Mechanism §1 3; Workbench contract §2):

| Path | Contents |
|---|---|
| files directly in `Workbench/` | work state, not nodes |
| `transit/` | transit nodes, the only nodes in Workbench |
| `_ledger/` | the ledgers (section 4) and the approval store (section 5) |
| `_scope_memory/` | one scope-memory file per scope (section 6.2) |

**Where nodes live.** Nodes live in the node compartments: the clusters of the
three Spaces, `Workbench/transit/`, and `_governance/` (Mechanism §1 4). Inside
them, these are not node locations and not clusters:

- a directory whose name begins with `_` or `.`, and everything below it;
- a file whose name begins with `.`. A leading dot marks a non-node even when
  the filename ends in `.md`. The meta reviewer uses this convention for both
  private notes in `.osk/meta/` (the shared `.metacontext.md` and each
  `.<top-level hub ID>.md`).

A file whose name begins with `_` is a node. The `.md` extension matches in any
letter case, on every operating system: `Note.MD` is a node. Governance nodes
follow the node contract, are never written through the MCP surface, and do
not count in search or centrality (Mechanism §1 4).

Outside the node compartments, a Markdown file whose first line is `---` is a
layout violation: `_sources/`, `_ledger/`, the Workbench root, `public-docs/` and the
engine directory never contain node-shaped files. Directories at the vault
root whose names begin with `.` (`.git`, `.obsidian`, …) are not scanned.

**Device-owned state.** Locks, confirmation markers, recovery markers, work
queues, release-check results and hook-run records are not part of the vault. They live in the repository's Git directory
(the common directory for worktrees), or in the system temporary directory when
the vault has no Git directory, and they are never synchronized. `.osk/`
inside the vault is untracked.

**Git attributes.** The vault's `.gitattributes` checks every text file out
with LF line endings (`* text=auto eol=lf`), because approval trees and update
checks hash raw bytes. It exempts `_ledger/approved/objects/`, `_cited/`,
`_raw/` and `_scope_memory/` from conversion (`-text`), because their bytes are
content. It merges `_ledger/**/*.jsonl` with `merge=union`, so that lines
appended on two devices both survive (Mechanism §3 1).

## 2. Node files

A node is a UTF-8 file without a byte-order mark, named `<title>.md`. It
begins with YAML frontmatter between two `---` lines; the body follows.

```text
---
id: "260802-1720-k7f2m9x3"
created: "2026-08-02 15:30 (KST)"
updated: "2026-08-02 15:30 (KST)"
author: "opus-5.5"
drafter: "opus-5.5"
summary: "One line, at most 80 characters, without links"
derived-from: ["[[Source node]]"]
---

Body in Markdown, with links such as [[Another node]].

# Observations

- 2026-08-02 · `3f9c2a7e#2` — what the cited round showed
```

### 2.1 Frontmatter

Reading rules:

- CR LF and a lone CR read as LF.
- The first line is exactly `---`. The frontmatter ends at the next line that
  is exactly `---` and is followed by a newline.
- The frontmatter is a YAML mapping. A duplicate key is an error. Flow
  collections nest at most 32 levels of `[` and `{`, counting brackets inside
  quoted strings.
- A file that breaks these rules is *broken*. The validator and the
  `overview` tool list it; it is not a node for search, reads or writes.

Fields (Mechanism §2; Bylaws §1):

| Field | Required | Value |
|---|---|---|
| `id` | yes | `YYMMDD-ssss-rrrrrrrr`, see below |
| `created` | yes | `YYYY-MM-DD hh:mm (KST)`, a real calendar time |
| `updated` | yes | same format as `created` |
| `author` | yes | Who decided the content. A model name, `user`, `agent`, or `unknown` |
| `drafter` | yes | Who wrote the first draft. A model name, `user`, `agent`, or `unknown` |
| `summary` | yes | one non-empty line, at most 80 characters, no `[[` |
| `derived-from` | no | one target or a list of targets (section 2.3) |
| `conflicts` | no | one target or a list of targets (section 2.3) |

The six required fields come first, in this order; the Predicate Edges follow
in any order (Mechanism §2 5). No other key is allowed.

- **`id`** (Mechanism §2 1): the creation date as six digits, a hyphen, the
  seconds since midnight in base 36 (`0-9a-z`) padded to four characters, a
  hyphen, and eight random lowercase base-36 characters. A random part of four
  characters is also valid. The date part equals the date of `created`: both
  come from the same KST clock. The engine assigns ids.
- **`created`, `updated`** (Mechanism §2 2): minute precision, with the fixed
  suffix `(KST)`. `updated` changes when the node's content changes. Moving a
  node does not change it, and neither does attaching or removing a `conflicts`
  case marker (Bylaws §1 4).
- **`author` and `drafter`** (Mechanism §2 4) each identify one party. Use
  `user` for the user or the model name alone for a known model (`fable-5`,
  `gpt-5.6-sol`). Use `agent` only when an agent is known to have filled that
  role but its model is unknown. Use `unknown` when the party is unknown.
  Both fields match `^[a-z][a-z0-9.\-]{0,39}$`. Harness names (`claude`,
  `codex`, `claude-code`, `gemini-cli`) and prefixes like `agent:` are invalid.
  When the same model decides and drafts a new note, pass just `drafter` to
  `create_node`. Set `author` explicitly if the roles differ or if the user
  decided the content. A user draft alone leaves `author` as `unknown`.
  Simply accepting a draft does not confer authorship. Edits preserve both values.
- **`summary`** (Bylaws §1 2): at most 80 characters counted as Unicode code
  points, spaces included; one physical line; no Link or Predicate Edge.

When the engine writes a node, it writes each required value as a double-quoted
JSON string. The Predicate Edges follow: one target as a scalar, several as a
flow list, a `derived-from` target stored as an id unquoted and every other
target double-quoted. Then come the closing `---`, one blank line, and the body
with line endings converted to LF, leading newlines and trailing whitespace
removed, the tag guard of section 2.2 applied, and one final newline.
Hand-written nodes may use any YAML the reader accepts, such as unquoted values
and block lists.

### 2.2 Body

The body is Markdown, as Obsidian reads it.

- **Links** (Mechanism §8 1): `[[Target]]`; `[[Target#Heading]]` points into a
  heading. `[[Target|shown text]]` is a link to `Target`.
- **Embeds** (Mechanism §8 5): `![[file]]` displays a file, such as an image in
  `_sources/`, and counts as a Link.
- **Code regions** are fenced code blocks (three or more backticks or tildes),
  indented code blocks, and inline code spans. Inside a code region, `[[…]]`
  is not a Link and `#…` is not a tag. A fence that is never closed runs to the
  end of the body, or to the end of the list item or block quote that
  contains it.
- **Tag guard** (Mechanism §8 7): when the engine writes a node body or a scope
  memory, it inserts one space after `#<digits>` when a character that would
  extend an Obsidian tag follows directly: a letter, `_`, `-`, `/` or `·`. So
  `#1227은` is written `#1227 은`. Code regions and cited records are left
  unchanged.
- **Delegation clause** (Mechanism §7). A standing delegation node in
  `00_Person/Delegation/` uses a `## Delegation` section with four list items.
  `- Action:` names the delegated act. `- Boundary:` specifies where it applies.
  `- Conditions:` and `- End condition:` take `None` when none apply.
  The Korean form uses `## 위임` with `대상`, `범위`, `조건`, `종료`, and `없음`.
  Use one complete set of labels per clause. Both colon widths are accepted.
  A missing section or field grants nothing.
- **Observation section**. A claim node may end with `# Observations` or
  `# 관측`. Both headings identify the same section. Keep the existing
  heading when editing a node. Write one item per observation in the form
  ``- <date> · `<coordinate>` — <what it showed>`` (Constitution
  Article 8 6, Bylaws §1 5, Mechanism §8 9). Legacy three-column lines
  with a stance (`지지`, `조건`, `반례` or `supports`, `conditional`, `counterexample`)
  between the coordinate and the dash remain readable
  but fail validation under `구형 3칸 관측 줄` in v6.3, even when the
  `evidence-section` rule is inactive. New writes cannot add or modify
  these lines. Use `osk doctor --migrate` to convert them to two columns.
  When the node reads the observation
  in its own terms, the same line carries that reading (Constitution Article 9 3).
  The legacy headings `## 근거` and `## Evidence` open no section. The validator
  reports them under `옛 형식`. `osk doctor --migrate` promotes them to
  `# 관측` and `# Observations`, respectively. The engine rejects writes that
  introduce a legacy heading or append a new section after a legacy observation
  section. Otherwise, the old lines would drop out of both evidence and migration.
  A first-line `# Observations` or `# 관측` is the node title.
  Write the coordinate as inline code. It takes
  one of four forms. A cited round is the record hash shortened to its first 8
  hex characters (longer when two records share them) and the round number,
  such as `42cf0fc0#1`; consecutive or multiple rounds from the same record that make one point share a line
  (`42cf0fc0#41–42`, `42cf0fc0#12,45–47,88`), and `cite_round` and `read_cited` return the coordinate as
  `coordinate`. A record without a hash name keeps its whole name. A vault
  non-node file is its root-relative path, with `#<heading>` when needed; a
  registered external root's file is `<alias>:<path>` (section 4.13); a web
  page is its URL.
  OSK keeps the full history of distilled sources and reconfirmations in
  `_ledger/provenance.jsonl` (Mechanism §8 10). Retrieve it with `read_cited(node=...)`.
  In Scope, Domain and Person, use the body for the claim, its reasons, conditions and
  important counterexamples. Cite the sources supporting this revision in `distill.sources`.
  A change in scope can be a short `update_node(old_text=..., new_text=...)` edit.
  If an existing claim still holds under the same conditions, the reviewer can cite an
  unchanged passage with `update_node(distill={key, sources, covered_by})`. An independent
  observation from the same exchange can still deserve a separate entry.
  A Domain node cites no round here either (Constitution Article 8 3),
  and a coordinate that does not resolve is reported with the write and in
  reference reviews (Mechanism §9-4 1). The section is not part of the node's
  state for rechecks (Bylaws §7 2):
  adding a line does not make the nodes that cite this one recheck candidates. The
  validator rule `evidence-section` checks each line's form, resolves local
  coordinates, and checks a URL's format. It also reports a line that points
  at a node and a non-node still left in `derived-from` (Mechanism §6-1 4).
  It reports until activated.

  The CLI and MCP validation reports include `evidence_section_checks`.
  For example, `https://source.invalid/policy` passes the URL format check
  (`url: format_only`). To assess support (`claim_support: not_checked`),
  open the source and compare the passage with the claim. The v6.1.1
  installation guide supports “OSK requires Python 3.11 or newer.” Its
  prerequisites give no evidence for a shop's refund deadline. If the source
  is unavailable, record what still needs checking in the note body.
  [OSK v6.1.1 prerequisites](https://github.com/lpaiu-cs/osk-system/blob/v6.1.1/docs/GETTING-STARTED.md#prerequisites)

### 2.3 Predicate Edges

`derived-from` names the nodes the node comes from (Constitution Article 8 5,
Mechanism §8 2). Non-node evidence is a line in the evidence section instead
(section 2.2):

| Target | Stored form |
|---|---|
| a node | its title as a quoted wikilink: `"[[Title]]"` |

- A node target never uses a path: paths break when nodes move, and titles are
  unique.
- A node cannot cite itself.
- The engine also reads a node target written as the bare id
  (`derived-from: 260802-1720-k7f2m9x3`). A target it receives as an id is
  stored as the title wikilink; an id that resolves to no node, or to several,
  is stored as given.
- **Older non-node targets.** Nodes written before v5.4 may still list a cited
  round (`"_cited/.records/<record>.txt#N"`, or an older coordinate under a
  scope's `_cited/` or `_raw/` or under `00_Person/_cited/`, also as a wikilink
  or with a `.md` record path; section 6.1) or another non-node file
  (`"[[_sources/plan.pdf]]"`). They are an old format: the engine does not read
  them as evidence, and a write may remove them, but no write adds one. The
  validator's `옛 형식` check reports each node that holds one, whatever rule is
  activated, and `osk doctor --migrate` moves them as 2-column observation lines.

`conflicts` is a case marker (Mechanism §8 2; Bylaws §9 4). Its target is
either `"[[CASE-<year>-<n>]]"`, an open (`docketed`) case that lists the node as
a party, or, after a `존치` (both stand) verdict, the other party's title. In
the second form both nodes name each other, and an `adjudicated` case with
verdict `존치` lists both as parties. The MCP surface writes only the open-case
form.

**Resolving a name.** For Links and Predicate Edges alike:

1. An `http://` or `https://` URL is external.
2. A name under `_cited/` (the root compartment, or a legacy scope or Person
   location) or under `_raw/` is a cited record.
3. A name matching the id pattern is a node id.
4. A name containing `/` is a vault-relative path, tried as given and with
   `.md` appended, confined to the vault.
5. Any other name is a node title. When no readable node has that title, it
   is matched against the names of files under `_sources/`, the record
   directories (`_cited/`, `_raw/`) and `_ledger/`, with or without the
   extension; this is how `[[CASE-<year>-<n>]]` finds its case file.

An embed therefore resolves when written with its file name, as Obsidian writes
it (`![[diagram.png]]`), or with its vault path (`![[_sources/diagram.png]]`).

Two readable nodes with the same title or id make the name ambiguous, and it
resolves to neither. A name that resolves to nothing is *dangling*: a warning,
not an error. Which references are permitted between Spaces is a governance
rule (Constitution Article 8), checked on writes and by the validator; this
document covers only the syntax.

## 3. Identity

- **The id is the identity.** The file name is the title; renaming or moving a
  file changes the title or the location, not the node (Mechanism §2 3). A move
  keeps the file's bytes.
- **Ids are unique.** Uniqueness rests on the width of the random part and on
  the validator's full comparison (Mechanism §2 1). When two readable node files
  carry the same id, the engine chooses neither: reads and writes by id or by
  title are refused until a person resolves it. This applies to copies
  (duplicated files, restored backups, merge results) and equally to two paths
  that are the same file, such as a hard link or a symbolic link to another
  node file: one node in two places is a duplicate.
- **Titles are unique** across the vault (Mechanism §8 2). Two readable nodes
  with the same file name make that name ambiguous, and reads and writes by it
  are refused. The engine also refuses to create a title that matches an
  existing one after NFC normalization when letter case is ignored (Python
  `str.casefold`), because such names are the same path on NTFS and APFS.
- **Title rules.** A title is a file name on every device that syncs the vault.
  The engine refuses a title that:
  - is empty, or has leading or trailing whitespace;
  - contains any of `< > : " | ? * \ /`, `#` or `]` (they break `[[…]]`), a
    C0 control character (below U+0020), or U+0085, U+2028, U+2029;
  - begins with `.`, or ends with `.` or a space;
  - is a Windows device name (`CON`, `PRN`, `AUX`, `NUL`, `CONIN$`, `CONOUT$`,
    `COM1`–`COM9`, `LPT1`–`LPT9`, and `COM`/`LPT` followed by `¹`, `²` or `³`),
    compared without letter case on the part before the first `.`, trailing
    spaces ignored;
  - makes `<title>.md` longer than 255 bytes in UTF-8.

  The MCP surface also limits a title to 120 characters.
- **Cluster names** follow the title rules and do not begin with `_` or `.`
  (Mechanism §6-2 3). A hub carries its cluster's name, so renaming a cluster
  renames its hub (Bylaws §3 6).

## 4. Ledgers

### 4.1 Common rules

Every `*.jsonl` file under `00_Scope/Workbench/_ledger/` is a ledger
(Mechanism §3 1–2).

- **Lines.** UTF-8 JSON Lines: one JSON object per line, each line ending in
  `\n`. Only `\n` separates records; blank lines are skipped. The engine writes
  JSON with `", "` and `": "` separators, non-ASCII characters unescaped, and
  U+0085, U+2028 and U+2029 escaped as `\u0085`, `\u2028` and `\u2029`, so that
  no line contains a character that other line splitters treat as a break.
- **Append only.** Records are never edited or deleted. On one device, appends
  are serialized by an exclusive lock on the ledger file. Each append writes
  one complete line and fsyncs it; when the file does not end in a newline, the
  new record starts on a new line. The append that creates a ledger also makes
  its directory entry durable (on POSIX).
- **Common fields.** The engine adds three fields to each record, after the
  record's own fields:

| Field | Value |
|---|---|
| `at` | append time in ISO 8601 with seconds and offset, in KST: `YYYY-MM-DDThh:mm:ss+09:00` (Mechanism §2 2) |
| `rid` | record id: a UUIDv7 in lowercase hex, `xxxxxxxx-xxxx-7xxx-xxxx-xxxxxxxxxxxx` |
| `parents` | the rids of every head at append time; `[]` in a ledger's first record |

- **`rid`.** The first 48 bits are Unix time in milliseconds, the 12 bits after
  the version digit are a sequence number, the variant bits are `10`, and the
  last 62 bits are random. Under the lock the engine reads the largest rid in
  the file (by time, then sequence) and issues a larger one: the current
  millisecond with sequence 0 when the clock has passed it, otherwise the same
  millisecond with the next sequence number (Mechanism §3 1). Rids therefore
  increase even when merged lines are out of order in the file.
- **Causal maxima.** A *head* is a record that no record names as a parent.
  Normally a record has one parent; the first record after a multi-device
  merge names every head and so joins the branches. State comes from causal
  maxima, not from rid order or line order. Among the records about one subject
  (the key field in the table below), a record is a maximum when no other such
  record descends from it. A single maximum is the current state. Several
  maxima leave the subject unresolved, and the engine treats it conservatively
  until a later record that descends from all of them is the single maximum
  (Mechanism §3 1).
- **Records without `parents`.** Records before the first record that carries
  `parents` take line order as causal order. After that record, a record
  without `parents` is an isolated root.
- **Invalid parents.** A parent that is the record itself, an unknown rid, or a
  record on a later line is dropped, so the graph is always acyclic. A record
  left without a valid parent is an isolated root (Mechanism §3 2).
- **Damage.** A line that is not JSON (such as a partial line), a line that is
  not a JSON object, and a missing, malformed or duplicate rid are structural
  damage (Mechanism §3 2). The engine treats the affected subjects as
  unresolved and refuses every further append to that ledger.
- **Manual repair** (Mechanism §3 8). Ledgers are readable without the engine.
  After a merge conflict, the repaired file is the union of both sides' lines,
  with one copy of each rid. A later user record whose `parents` lists every
  head then joins the branches.

| File under `_ledger/` | Record kinds | Subject key | Appended by | Mechanism |
|---|---|---|---|---|
| `approvals.jsonl` | `protect`, `approve`, `revert`, `unprotect` | `region` | CLI (user); updater | §3 |
| `routing.jsonl` | `bind`, `alias` | `session` | first writes; session hooks | §6-2 6 |
| `moves.jsonl` | `move` | none (section 4.4) | node and cluster moves | §1 3 |
| `case/candidates.jsonl` | `candidate`, `dismiss`, `docket` | `basis` | MCP `record_candidate` (`candidate`); CLI `osk case` (`dismiss`, `docket`) | §4 1–2, 6 |
| `evictions.jsonl` | `evict`, `settle` | `of` names the evict | scope-memory writes (`evict`); node writes, `osk tidy settle`, growth runner (`settle`) | §9-2 12 |
| `update.jsonl` | `begin`, `apply`, `remove`, `skip`, `done`, `rollback` | `path` | updater | §1-2 7 |
| `validators.jsonl` | `activate`, `deactivate` | `rule` | hook worker (`activate` of a rule without records); `osk validators` (user) | §6-1 |
| `growth.jsonl` | `plan`, `review`, `run`, `eviction_review`, `recheck_review`, `person_review` | `key` (reviews) | growth runner | none |
| `review_owner.jsonl` | `grant` | the latest `grant` | setup of a new vault; `osk growth takeover` (user) | §9-4 3 |
| `rechecks.jsonl` | `complete` | (`node`, `target`) | node writes; session start | §4-1 |
| `workspaces.jsonl` | `rule` | none | `workspaces.add` (an installing agent) | §6-2 6 |
| `release.jsonl` | `ack` | none (section 4.12) | `osk.update --ack` (an agent) | none |
| `roots.jsonl` | `declare`, `retire` | `alias` | `osk roots` (user) | §1 6 |
| `provenance.jsonl` | `distilled`, `covered`, `revoked` | `event_id` | distillation, `covered_by`, `revert` | §8 10 |
| `migration/events.jsonl` | `archive`, `move`, `transform`, `hold`, `drop` | none | `osk doctor --migrate`, `osk doctor --repair` | §5 |
| `signatures.jsonl` | preserved records | none | never appended | §3 9 |
| `pins.jsonl` | preserved `pin`, `unpin` records | none | never appended | §6 |

The validator checks every ledger in the table for valid JSON and for the
presence, format and uniqueness of rids. Optional fields below are marked
"opt.".

### 4.2 Approvals

`approvals.jsonl` records protected regions (Mechanism §3 3):

| `kind` | `base` | `accepted` | `discarded` | `moves_seen` |
|---|---|---|---|---|
| `protect` | `null` | tree at protection: the first approved snapshot | absent | yes |
| `approve` | approved tree the review assumed (`null` when joining branches) | reviewed working tree: the new approved snapshot | absent | yes |
| `revert` | approved tree that remains | absent | working tree that was discarded | yes |
| `unprotect` | approved tree at release | `null` | absent | absent |

Every record also has `region`, the vault-relative POSIX path of the region
directory (for example `_governance` or `00_Person/Delegation`), and `reason`,
free text that is empty when none was given. Tree values are
`sha256:<64 hex>` tree hashes (section 5). `moves_seen` lists the heads of
`moves.jsonl` when the record was written; it bounds which moves a later revert
undoes. A record without `moves_seen` is bounded by rid time instead.
`protect` and `approve` records also carry `provenance_seen` (opt.), the heads
of `provenance.jsonl` at approval time (after flushing any already-approved
pending local distillations); a later `revert` uses it to decide which
unapproved provenance events to append as `revoked` (Mechanism §8 10).

Before restoring files, a revert with affected provenance saves the rejected
`event_id` and `node_id` pairs in one local recovery file per working tree.
After verifying the restored tree, it appends the `revoked` events, writes
the `revert` row last, then removes the file. Both ledgers sync as usual.

After interruption, readers reflect confirmed cancellations without writing.
If the completion marker is missing, compare the original approval head and
the working tree with the saved hashes. A match with the restored tree confirms
the cancellations. A match with the pre-revert tree leaves the events intact.
Node changes (including moves and renames), approval and sync finish confirmed
cancellations under the mutation lock before proceeding.

If neither tree matches, keep the plan and stop provenance reads, node changes,
approval and sync. Back up any intervening edits, review the current changes
and retry `revert` for the same region. The retry carries forward the original
targets, even across another interruption.

If another device changed or forked the approval history before the marker
was saved, run `osk revert REGION --recover` in a terminal. Review the
current changes against each branch and the proposed action for each original
event. Events accepted on any branch and events from an unchanged pre-revert
tree stay intact. Confirm only if the listed cancellations should stand.
The command rechecks the plan, approval heads, working tree and provenance
under the mutation lock. It changes neither node files nor approvals. Review
any remaining changes or divergent approvals separately.

- **State** (Mechanism §3 5): the single causal maximum for a `region` decides
  it. After `protect` or `approve` the approved snapshot is `accepted`; after
  `revert` it is `base`; after `unprotect` the region is unprotected. Several
  maxima make the region *stale*, and approval and revert wait for a user
  record that joins the branches: an `approve` with `base: null` whose
  `parents` include every branch. Structural damage anywhere in the ledger makes
  every region named in it stale.
- **Order** (Mechanism §3 6): `approve` is appended only when `base` still
  equals the approved snapshot, checked again under the ledger lock, and
  `accepted`, the working tree as stored, equals the tree the user reviewed.
  `revert` is appended only after the working copy has been restored and its
  entries made durable.
- **Writers** (Mechanism §3 7): the interactive CLI, and the updater for
  `_governance` inside a confirmed update (section 7.2). No MCP tool appends
  to this ledger.

### 4.3 Routing

`routing.jsonl` binds session keys to scopes (Mechanism §6-2 6). A session key
names a working context that stays the same across sessions, such as a
repository name.

| `kind` | Fields |
|---|---|
| `bind` | `session` (the key), `scope` (a scope name), `reason`; opt. `repo`: the sorted root-commit SHAs of the repository |
| `alias` | `session` (another name), `canonical` (the key it maps to), `reason` |

- The single causal maximum among records with a given `session` decides that
  key. A `bind` binds it to `scope`. An `alias` maps it to `canonical`; the
  engine follows a chain of aliases for at most 8 steps and ignores a chain that
  loops. Several maxima leave the key unbound, and writes must then name their
  landing scope.
- A write in a bound session lands in its scope, and a request that names a
  different scope is refused. The first successful write of an unbound session
  into a scope appends its `bind`, unless the session runs in a one-off workspace
  (below). Rebinding is a new record. No MCP tool or CLI command appends an
  `alias`.
- A key shaped like a one-off conversation id (a UUID with or without hyphens,
  or 32 hex digits) is refused before anything is written.
- **One-off workspaces.** A folder that a harness creates for each conversation
  or task (a Codex desktop chat folder, a Claude desktop scratch workspace, an
  Antigravity playground) is judged by its path shape (Mechanism §6-2 6). Its key
  is never bound, and an existing binding of that key is not followed: a write
  names its landing, and that landing applies to the conversation only. The
  judgment belongs to the conversation and is fixed when the conversation is
  first captured; a write tool, which takes only a key, judges by the work folder
  of the process it runs in. Git repositories are not judged. The engine has
  rules for Windows; `workspaces.jsonl` adds `rule` records with `harness`, `os`
  (`nt` or `posix`), `version` (the harness version the shape was checked on),
  `root` (may use `~` and environment variables), `shape` (a regular expression
  matched against the start of the path under the root, joined with `/`) and an
  optional `note`. Ledger rules come before the engine's, newest first. A folder
  under a root that no shape matches, or a harness whose major.minor version
  differs from the rule's, is reported and still not bound.
- **Keys from hooks.** Inside a Git repository, the key is the main
  repository's directory name: a worktree takes its main repository's name, and
  a submodule or bare repository uses its own name. Outside Git, the key is the
  directory name.
- **Repository identity (`repo`).** The sorted union of the root commits
  (`git rev-list --max-parents=0`) reachable from local branches and
  remote-tracking branches. Directories outside Git, repositories without
  commits and shallow clones have no identity.
- **Ownership.** Among the `bind` records of a key that carry `repo`, the one
  with the smallest rid is the key's owner. The first repository with an
  identity to meet an unowned binding appends an owner record: a `bind` that
  repeats the current scope and adds `repo`. A repository whose roots share
  none with the owner's uses the derived key `<name>-<first 8 hex of a root>`:
  a derived key whose owner shares one of its roots; failing that, a derived
  key made from one of its roots that is bound but has no owner; failing that,
  one made from its smallest root. A derived key stays the same when roots are
  added. When the owner's key has branched into several maxima that all bind
  the same scope, the owner appends one record that joins them. Hook records
  never choose a scope, and ownership never moves. Identity helps resolve keys;
  it is not a security boundary.

### 4.4 Moves

`moves.jsonl` records node moves that a revert must be able to undo
(Bylaws §6 4):

| Field | Value |
|---|---|
| `kind` | `move` |
| `node` | the node's id |
| `from`, `to` | vault-relative POSIX paths of the file before and after |

A record is appended before the rename, for every move whose source or
destination lies in a protected region, and for every later move of a node
that already appears in the ledger. It is a log of physical events, not a
ledger of decisions. A revert reads a node's records, within the lifetime
bounded by `moves_seen` (section 4.2), as one chain:

- the node returns to the source of the first record in the chain that touches
  the region;
- the node's current position is the destination of the latest record that
  still holds a file with that id. A destination without that file, such as
  the target of a rename that failed or a place the node has since left, is
  skipped for this lookup only; its record still counts for the return
  position.

### 4.5 Case docket

`case/candidates.jsonl` lists conflict candidates (Mechanism §4 1–3):

| Field | Value |
|---|---|
| `kind` | `candidate` (appended by `record_candidate`), or `dismiss` / `docket` (appended by `osk case`) |
| `basis` | `sha256:` of the UTF-8 string `v1\|<type>\|<id>@<file hash>,…`, one entry per party, sorted |
| `basis_version` | `1` |
| `type` | `contradiction`, `duplication`, `competition` or `delegation-overlap` |
| `nodes` | the party ids, sorted |
| `reason` | opt. text |
| `case_no` | `docket` only: the case number given |

A record with the same `basis` and `basis_version` already in the ledger
suppresses a repeat. Each basis has at most one candidate and one
disposition (`dismiss` or `docket`). The ledger is the record of the
disposition; the case file and the party markers apply it. When a party's file changes, its hash, and so the basis,
changes too (Mechanism §4 2).

Case files are `case/CASE-<year>-<n>.md` (Mechanism §4 4). A case file starts
with a header of `key: value` YAML lines that ends at the first blank line;
prose follows. The header is not frontmatter and has no `---` fences. Its
fields are `case_no` (equal to the file name), `status` (`docketed` or
`adjudicated`), `parties` (a list of ids), `docketed_at`, `verdict` (`기각`,
`수정`, `존치`, or null), `verdict_at`, `applied` and `schema_version`. A case
file that contains `pre_sign` keeps it. Links inside a case file are for
display only (Mechanism §4 5).

`osk case docket` writes new case files with `schema_version: 2` and no
`pre_sign`, lists and nulls in JSON flow style, and a body with the parties as
links, the basis and the course of review. `osk case adjudicate` closes the
header, adds `- <time> 판결: <verdict>` and a `## 판결` section with the
judgment text, then applies the verdict to the parties: `기각` and `수정`
remove the case marker, `존치` replaces it with links to the other parties
(Mechanism §4 6). The command also accepts `dismissed`, `revise`, and
`"both stand"`, respectively. The case file retains the Korean verdict codes.

### 4.6 Evictions

`evictions.jsonl` keeps what callers removed from a scope memory under
pressure of its size limit (Mechanism §9-2 12):

| `kind` | Fields |
|---|---|
| `evict` | `scope`; `session` (the canonical key); `text`, the removed lines |
| `settle` | `of` (the rid of an `evict`); `outcome`: `node`, `merged` or `discarded`; `target`, a node title, absent for `discarded`; opt. `reason` |

- After an over-limit refusal, the first successful scope-memory write that
  changes the memory, for the same session key on the same device, records the
  lines it removed, if any, as an `evict` before the memory file changes. Its
  `text` lists those lines of the stored memory in order, once each, after
  secret filtering.
- An `evict` with at least one `settle` is settled. Two settles from two
  devices are both valid (Mechanism §9-3 4).

### 4.7 Validators and pins

- **`validators.jsonl`** (Mechanism §6-1): `kind` (`activate` or `deactivate`),
  `rule`, `reason`. The rule's single causal maximum decides; a rule without
  records, or with several maxima, is inactive. The rules are
  `cluster-overview` and `evidence-section`. The hooks' background worker
  checks a rule without records once a day and activates it when it has no
  violations (reason `위반 0 — 자동 활성화`); after that only the user changes
  it.
- **`pins.jsonl`** (Mechanism §6): the preserved record of the retired pin.
  Its rows have `kind` (`pin` or `unpin`), `target` (a vault-relative cluster
  path or a node id) and opt. `reason`. Nothing appends to it and no decision
  reads it: moves and renames ignore it, damaged or not. To keep a cluster's
  placement and name under your approval, protect it (Bylaws §3 4, §6).

### 4.8 Update journal

`update.jsonl` records what the updater applied (Mechanism §1-2 7):

| `kind` | Fields |
|---|---|
| `begin` | `txn`, `version`, `adopt` (boolean) |
| `apply` | `txn`, `version`, `path`, `hash` (the file's hash after applying) |
| `remove` | `txn`, `version`, `path` |
| `skip` | `txn`, `version`, `skipped_path`, `why` |
| `done` | `txn`, `version`, `attest` (hash of the release's `release.json`), `applied`, `removed`, `conflicts` (counts) |
| `rollback` | `why`; opt. `txn` and `version` |

- `txn` is 16 lowercase hex digits and ties one transaction's records together.
  An `apply` or `remove` counts only when a `done` with the same `txn` exists;
  one without `txn` counts as committed.
- A path's state is its committed causal maximum: `apply` means the path is
  managed and `hash` is its baseline; `remove` means it is not managed. Several
  maxima that agree on kind and hash count as one.
- `skip` names its path in `skipped_path`, so that it never changes a path's
  state.
- The installed version is the `version` of the single causal maximum among
  `done` records; several maxima count as one version when their `version` and
  `attest` agree.

### 4.9 Growth ledger

`growth.jsonl` is the work record of the Scope-to-Domain growth runner
(Mechanism §1 3, §9-4); `osk/growth.py` defines the payloads.

| `kind` | Fields |
|---|---|
| `plan` | the run manifest: selected `candidates`, `scope_jobs`, `organization_jobs`, `eviction_jobs`, `recheck_jobs`, `recheck_claim_jobs`, `person_jobs` and bookkeeping; its `rid` names the run; `recheck_head` with `recheck_jobs` |
| `review` | `key`, `manifest` (a plan rid), `candidate`, `outcome` (`preserved`, `no_value` or `deferred`), `target`, `reason`, `distillation` (a receipt or null); opt. `omitted_sources` |
| `run` | `manifest`, `ok`, `state`, counts, progress and compact per-queue outcomes, optional failure code in `error`, `recheck_head` with `recheck_jobs` |
| `eviction_review` | `manifest`, `of`, `outcome` (`node`, `merged`, `discarded` or `deferred`); opt. `target`, `reason`, `settlement` (a settle rid) |
| `recheck_review` | `key` (`recheck:<node id>:<target key>`), `manifest`, `outcome` (`escalated` or `deferred`), `reason`, `node`, `target`, `node_state`, `target_state`, `recheck_head`; `proposal` with `escalated` |
| `person_review` | `key`, `manifest`, `outcome`, `seen` and decision evidence |

The [execution ledger](growth-ledger-design.md) retains the selection and validation keys for
late submissions. Worker input, live results and saved rows have different shapes. Older rows
can include full job descriptions, output paths and error text. New diagnostics use codes.
The run folder on the device is `.osk/growth/runs/<plan rid>/`. New regular Claude runs record
a numeric `seven_day` window or null. An absent field on an older run allows a local output lookup.

A candidate `key` is `sha256:` of the compact JSON list of `[id, file hash]`
pairs of its source nodes, sorted. A candidate's decision is the single causal
maximum among `review` records with that key. `recheck_head` is the last `rid` of
`rechecks.jsonl` when the record was written; it tells which checks a run made.

### 4.10 Rechecks

`rechecks.jsonl` records completed checks of `derived-from` pairs
(Mechanism §4-1; Bylaws §7 2–3):

| Field | Value |
|---|---|
| `kind` | `complete` |
| `node` | the citing node's id |
| `node_state` | `sha256:` of the citing node's body as written |
| `target` | a node id, with `#<heading>` appended for a heading range |
| `target_state` | `sha256:` of a node target's body or of the heading range |
| `result` | `bound`, `updated` or `unchanged` |
| `reason` | opt. text |

A `claim` row says whether one change of a target altered what it claims, once
for every pair that rests on it (Mechanism §4-1 1):

| Field | Value |
|---|---|
| `kind` | `claim` |
| `target` | as above |
| `from_states`, `to_state` | the target's states before the change, as a list, and after it |
| `result` | `unchanged` or `changed` |
| `reason` | text |

- **Tracked targets.** Nodes and heading ranges in them. A
  heading range runs from the first byte of its heading line to the byte before
  the next heading of the same or a higher level, or to the end of the file.
  Lines in code regions are not headings, and a heading text that occurs twice
  does not resolve (Mechanism §8 4). Non-node targets left in `derived-from`
  from before v5.4 are not tracked; records an older engine wrote for them,
  with a vault-relative file path as `target`, stay as ledger history. A hub node, the node named after its cluster
  folder, is the entrance to a branch, so a change to it is not a change of
  evidence: a hub target is not tracked, even through a heading range (Bylaws §7
  2). A target whose file does not resolve gets no
  record and is reported as dangling. A heading that is gone or duplicated in
  a file that exists keeps the pair tracked without a state: it is a candidate
  that no record can complete.
- **Relevant state** (Mechanism §4-1 1, Bylaws §7). Both states hash raw bytes
  without normalization. A node's state is its body: the bytes after the line
  that closes its frontmatter, without its final evidence section, and a
  heading range's is the range. A change to a node's summary or edges changes
  neither its state as a target nor as a citing node, since the body carries a
  claim's content and reasons (Constitution art. 8).
- **State.** A pair (`node`, `target`) is complete when its single causal
  maximum matches both current states; several maxima that agree on both states
  count as one. It is also complete when `node_state` matches and `unchanged`
  claims lead from the recorded `target_state` to the current one, unless a
  `changed` claim leads there too. Any other pair makes the citing node a recheck
  candidate, listed by `overview`, the validator's warnings and `osk rechecks`.
- **Writers** (Mechanism §4-1 2–3). A node write appends `bound` for each pair
  it wires. An `update_node` whose `rechecked` names an existing target appends
  `updated` when the same session changed the node's body while that pair was open,
  in this call or an earlier one, and `unchanged` otherwise; this closes a
  candidate. Naming the target in `add_edges` again does
  not. A recorded view must still hold: the node's and the target's body as
  read with `read_node` in that session, in full or in part, must equal its
  state just before the write. A side with no recorded read closes as the
  reviewer stated. A write through the surface carries the state it wrote
  forward when the caller had read the state it replaced. When a recorded view
  differs, the response reports `recheck_unread` and the pair stays a candidate.
  A `rechecked` entry that is not a measurable target of the node is reported in
  `recheck_unmatched`, and the rest of the call still applies. These read states
  only bind a check: a partial read still gives no `hash` for `expect_hash`. When an engine write changes a node's body, every
  other pair of that node that was complete before is appended again with the
  new `node_state`, as `unchanged` with reason `carried forward` (formerly `이어받음`). A pair that only claims
  had closed keeps its `target_state`, so that a `changed` claim from another
  device still reopens it. A ledger without records
  receives one `bound` record with reason `baseline` (formerly `기준선`) for every tracked pair that has
  a state, at the first session start, node write or growth run. A ledger that
  cannot be read or is damaged records nothing; its pairs stay candidates and
  node writes proceed.
- **Edits that only respell a body.** An engine edit such as a rename that rewrites
  links, the rejection of one or `osk doctor --repair` leaves every pair as it was.
  Complete pairs are carried forward as above, with the new `target_state` where
  the record matched the old one. An open pair gets no record. For each target
  whose state moved, one `claim` leads from the old state to the new one, as
  `unchanged` with reason `carried forward`. Nobody judged that change: the row
  lets the claims before it reach the new state.
- **Propagation** (Bylaws §7 2; Mechanism §4-1 4). The scheduled growth run takes
  candidates as `recheck_jobs`. A correction makes the nodes that cite the
  corrected node candidates in turn, however long the chain. A check that leaves
  the node `unchanged` ends the propagation there.
- **Loops** (Bylaws §7 2; Mechanism §4-1 4). Every changed node starts a
  propagation. When the chain returns to the node that started it, the job's
  `loop` lists the nodes on every path it took; otherwise it is empty.
  The engine starts from the `updated` records of the target that came after the
  pair was last complete, by a record or by a `claim`. For each of them it goes on
  in the same way to the `updated` records of the evidence that asked for it, until
  it meets a change of the citing node itself. What came after what follows
  `parents`: records that two devices wrote before a sync did not know each other.
  Evidence that had not changed since the previous record, `carried forward`
  records and pairs the node no longer cites lead nowhere. A heading range counts
  any correction of its node. A check that a rejection voided no longer counts, nor
  does a record carried forward for a pair that only claims had closed, once
  another device has judged that change `changed`. States that differ only in
  spelling, joined by a carried forward `claim`, count as one when judgements are
  compared.
  Only the scheduled run takes a loop, and it settles all the nodes in one job.
  The job's `profile_pairs` are the pairs (`[node id, target key]`) of profile
  notes in the loop that it may close. A Person note that workers do not recheck
  ends the chain, so the job is then an ordinary one with an empty `loop`.
  A loop the run cannot settle is recorded as a growth `recheck_review` (section 4.9)
  with `outcome` `escalated`. A pair is also held for the user, without a job and
  unless a `claim` closes it first, when a scheduled run corrected it as a loop job
  and the change went around the same pairs and opened it again, when that
  correction was rejected, and when it is still open after two such runs. A session
  other than a growth worker that corrects such a pair records `updated` with reason
  `user decision`: that change starts a propagation of its own. While the recorded
  `node_state` and `target_state` still hold, an escalated pair stays out of the
  agent's queue and is listed under `overview` `rechecks.escalated`; naming the
  target again closes it. An `escalated` record without `recheck_head`, or of a pair
  that was not in a loop at that time, holds nothing: up to v7.0 every second
  correction was escalated.
- **Deferral** (Bylaws §7 2; Mechanism §4-1 4). A recheck the agent could not
  judge is recorded as a `recheck_review` with `outcome` `deferred` and its
  reason. The pair stays a candidate in the agent's queue; its next job carries
  the reason as `previous_deferral`, with `state_changed` true when the node or
  the target changed since.

### 4.11 Migration and signatures

The engine reads these for the integrity checks of section 4.1. It appends to
`migration/events.jsonl` only while a bulk migration runs (`osk doctor
--migrate`, `osk doctor --repair`), and never to `signatures.jsonl`.

- **`migration/events.jsonl`** (Mechanism §5 2): `kind`, `source`, `dest`
  (path or null), `before`, `after` (hash or null), `rule`, opt. `note`. A
  migration or repair writes a `.txt` manifest in `migration/` and closes it when
  finished (Mechanism §5 3). The final step of `doctor --migrate` can move
  older `.md` manifests byte for byte. This does not change case files or
  scope memory.
- **`signatures.jsonl`** (Mechanism §3 9): a preserved record set. Nothing is
  appended to it and no decision reads it.

### 4.12 Release acknowledgements

`release.jsonl` records that an agent has taken in a new-release notice
(section 7.2, release check):

| `kind` | Fields |
|---|---|
| `ack` | `version` (the announced `vX.Y.Z`) |

An acknowledgement is never withdrawn, so the ledger has no subject key. A
release is acknowledged when any `ack` names it or a newer version. The device
that acknowledges also keeps its own record in device-owned state
(`osk-release-ack.json`), so the notice stops there even when the append
fails. A ledger that cannot be read counts as no acknowledgement.

### 4.13 External roots

A file outside the vault is evidence only inside an external root the user
registered (Bylaws §2 8, Mechanism §1 6). The declaration goes to every device;
the location stays on one:

- **`roots.jsonl`**: `kind` (`declare` or `retire`), `alias`, `note`, opt.
  `origin` (where the shared original lives). The alias's single causal maximum
  decides; with several maxima the alias is unresolved until the next record. A
  root that exists on one device only is still declared.
- **`.osk/roots.json`**: `{"<alias>": "<absolute path>"}` for this device.
- **Aliases** match `[a-z][a-z0-9-]+` and are never `http`, `https` or
  `native`, so `C:` and URLs stay apart from `<alias>:<path>`.
- **Locations** inside the vault, or containing it, are refused. A coordinate
  resolves inside its location only; a symlink in a path component below the
  location is refused, as are `..` and absolute paths.
- **Commands.** `osk roots show` lists each alias's declaration and this
  device's location. `declare`, `retire`, `mount` and `unmount` are the user's
  and ask for confirmation at a terminal; no MCP tool writes either file.

An `<alias>:<path>` coordinate is broken when the alias is not declared (or is
retired, or its declaration is split) or when the file or heading is missing
from a root that is here. A declared root that is not on this device is held
instead: the validator reports it once per root in `evidence_section_held`,
and not as a violation.

## 5. Approval store

A protected region's approved snapshot is kept as content-addressed objects
(Mechanism §3 4).

- **Tree.** The list of `[path, hash]` pairs for every regular file in the
  region: `path` is the vault-relative POSIX path, `hash` is `sha256:` of the
  file's raw bytes, sorted by path in code-point order.
- **Manifest.** The tree serialized as compact UTF-8 JSON: no spaces,
  non-ASCII characters unescaped, as in `[["a/b.md","sha256:…"],…]`. The
  tree hash is `sha256:` of the manifest bytes. A region that is empty or
  deleted has the tree `[]`.
- **Exclusions.** Below the region root, the tree leaves out directories named
  `.git`, `.venv`, `__pycache__`, `_ledger`, `_cited`, `_raw` or
  `_scope_memory`; every file or directory whose name begins with `.`;
  symbolic links and special files; and directories whose real path differs
  from their path (links and junctions). The name of the region root itself is
  not tested.
- **Region roots.** A region cannot be the vault root or a path with `.git`,
  `.venv`, `__pycache__`, `_ledger`, `_cited`, `_raw` or `_scope_memory` as a
  component. A region root whose name begins with `.` is allowed.
- **Objects.** Every file's bytes and every manifest are stored at
  `00_Scope/Workbench/_ledger/approved/objects/<first 2 hex>/<remaining 62 hex>`
  of their SHA-256. The same content is stored once, and merging two devices'
  stores is a plain union. A reader checks an object's hash before using it and
  treats a mismatch as missing; storing an object whose path contains other
  bytes replaces them.
- **Durability order.** An object is written to a temporary file, fsynced and
  renamed into place. On POSIX, each directory created for it and the directory
  that owns its entry are fsynced too. Only then is the ledger record that names
  the object appended. On Windows the engine does not fsync directories: NTFS
  journals directory entries, so after a power loss an entry is either the
  earlier or the later one, and the last change can be lost (Mechanism §1-2 7).
- **Reading with the exclusions.** An approved manifest that lists paths under
  the excluded names is read without them. A revert of such a region restores
  only the remaining files and records the re-derived tree as its `base`.
- **States.** `clean` when the working tree hash equals the approved one,
  `pending` when it differs, `stale` when the approvals ledger has several
  maxima for the region, `unprotected` otherwise. The changeset lists the
  added, removed and modified paths, and moved nodes.

## 6. Cited records and scope memory

### 6.1 Cited records

Cited records keep, in append-only files, the conversation rounds needed for
citation and verification (Constitution Article 4 3–4; Bylaws §2;
Mechanism §8 3, §9). The conversation itself stays in the harness's
transcript: the hooks track each finished turn only in a device-local cursor,
as `native:<harness>:<conversation ID>:<turn ID>` with a hash, and a round
enters a record only when the MCP tool `cite_round` cites that turn
(Mechanism §9 9).

- **Path.** `_cited/.records/<record>.txt`, at the vault root, outside every
  Space (Constitution art. 4 §3). When `<record>.txt` would be longer than 255
  bytes, the record is `_cited/.records/<record>/record.txt` (Mechanism §9 5).
  A record belongs to no scope: which scopes a conversation's knowledge belongs
  to is a judgement about its nodes, not about the record.
- **Legacy locations.** Records that engines before v5.2 wrote under
  `00_Scope/<scope>/_cited/`, `00_Scope/<scope>/_raw/` (in the same two layouts
  or as `00_Scope/<scope>/_raw/<record>.md`) and `00_Person/_cited/`, and any
  `.md` record, are an old format. The engine neither reads nor appends to them,
  and it refuses a citation whose record name exists only there — a second root
  record would give the old coordinates two meanings. The validator's
  `옛 형식` check names each such file, and `osk doctor --migrate` moves them,
  bytes unchanged, to `_cited/.records/` (Mechanism §5 4, §9 5). When one name
  has several copies, only one is the record — the root copy, or failing that
  the copy in the first old place — and the others stay where they are and are
  reported as `Record conflict`; nothing is overwritten or merged. A coordinate written
  with an old-place or `.md` path names the root record of the same name
  (Mechanism §8 9), except while a copy still sits at that old place, or a
  root `.md` copy sits beside the `.txt` record of the same name: then it
  resolves to nothing, because the copy may be a different record.
- **Names.** The engine names a conversation's record
  `<harness>-<32 hex digits>`, derived from the harness and the conversation
  ID. Record names follow the title rules of section 3; two names that match
  after NFC normalization with letter case ignored are the same record
  (Mechanism §9 5).
- **Encoding.** UTF-8, with bytes kept exactly: no line-ending conversion on
  reading, writing or checkout.
- **Layout.** A round is one user message and the record of the agent reply
  that belongs to it (Bylaws §2 7). Rounds are separated by one blank line. In
  a cited round, the agent section is empty or holds a short gist:

```text
## 1

<!-- osk-cited: {"agent_sha256": "sha256:…", "conversation": "<conversation ID>", "harness": "claude", "source": "<transcript path>", "turn": "<turn ID>", "user_by": "engine"} -->

### user

<user message>

### agent

<empty, or a short gist>

## 2

…
```

- **Round headings.** A round begins with the line `## <n>`, where `<n>` is a
  positive decimal index; the reader allows trailing spaces, tabs or a CR. The
  engine assigns indexes: they start at 1 and strictly increase. They number
  the record's rounds, not the turns of the conversation (Bylaws §2 7). A
  record whose indexes do not start at 1 or do not strictly increase takes no
  further appends (Mechanism §9 6).
- **Escaping.** A message line that looks like a round heading (`## <digits>`,
  possibly after backslashes) is stored with one more `\` in front, and reading
  a round removes it again (Mechanism §8 3).
- **Citation header.** A cited round carries the line
  `<!-- osk-cited: {…} -->` and a blank line after its heading. The JSON
  object names the original turn, with sorted keys: `agent_sha256` (`sha256:`
  of the agent's reply; null for a turn still in progress and for a round whose
  words the caller supplied), `conversation` (the conversation ID), `harness`,
  `source` (the transcript the engine read, or null), `turn` (the turn ID) and
  `user_by`. `user_by` is `engine` when the engine copied the user's words from
  the transcript, and `caller` when the transcript was unreadable and the
  caller supplied them. Rounds that older engines captured carry
  `<!-- osk-capture: dialogue-v1 "<id>" -->` in the same place, and such a
  record may begin with a one-line header
  `<!-- osk-capture: claude-inherited-v1 {…} -->` and a blank line; the
  validator reports rounds stamped `codex-user-items-v2` or `codex-terminal-v3`.
- **Coordinates.** `<record path>#<n>`, with one `#` (Mechanism §8 3).
  `[[<record path>#<n>]]`, the `.md` record path and `_raw/` record paths also
  resolve. A round runs from the first byte of its heading line to the byte
  before the next round heading, or to the end of the file.
- **Round hash.** The hash that `read_cited` reports and that distillation
  receipts store is `sha256:` of the round's UTF-8 bytes without trailing
  newlines, so that appending a round leaves the hash of the round before it
  unchanged.
- **Append only** (Mechanism §9 4). A write succeeds only when the file's
  current bytes are a prefix of the new bytes, compared after secret filtering.
  A citation appends one round. Citing a turn that the record already cites,
  including one cited while still in progress, writes nothing and returns that
  round's coordinate (Mechanism §9 9). A round whose body equals the record's
  last round is refused as a retry (Mechanism §9 7).
- **Secret filter** (Mechanism §9 1–3). Before writing, matches of seven
  patterns are replaced with `[FILTERED:<name>]`: `pem-private-key`,
  `aws-access-key`, `github-token`, `openai-style-key`, `slack-token`,
  `google-api-key` and `bearer-header`. Mechanism §9 1 lists the Python `re`
  patterns; token boundaries are ASCII word characters only. The validator
  reports any match found in `_cited/`, `_raw/` or `_scope_memory/`.

### 6.2 Scope memory

- **Path.** `00_Scope/Workbench/_scope_memory/<scope>.md`, one per scope,
  shared by every session and device (Mechanism §9-2 1).
- **Not a node.** No frontmatter; the text cannot begin with `---`. It is not
  searched and not counted in centrality (Mechanism §9-2 1, §9-2 10).
- **Canonical form.** NFC-normalized, with leading and trailing whitespace
  removed. The limit is 1500 characters (code points) of the canonical form,
  measured after secret filtering and the tag guard (Mechanism §9-2 2, §9-2 9,
  §9-2 11).
- **Stored bytes.** The canonical form and one `\n`; an empty memory is an
  empty file. The bytes are exempt from Git line-ending conversion.
- **Hash.** `sha256:` of the canonical form in UTF-8, without the final
  newline. Replacing a non-empty memory as a whole requires the hash the caller
  read (Mechanism §9-2 4).

## 7. Release attestation and updates

### 7.1 `release.json`

The canonical repository declares a release with an attestation at its root
(Mechanism §1-2 2):

```json
{
 "version": "vX.Y.Z",
 "at": "<ISO 8601 time, KST>",
 "files": {
  "<path>": "sha256:<64 hex>"
 }
}
```

- `version` is exactly `v<major>.<minor>.<patch>` in decimal digits. A version
  is declared once and never reused.
- `files` maps every file of the released commit except `release.json` itself
  to the SHA-256 of its committed content, in Git's path order. Only regular
  files without the executable bit (mode `100644`) can be released; symbolic
  links, submodules and executable files are refused.
- The file is JSON with one-space indentation, non-ASCII characters
  unescaped, and a final newline.
- The release is a commit that adds `release.json` on top of the verified
  commit, tagged `vX.Y.Z`.

### 7.2 Updating an instance

- **Source** (Mechanism §1-2 3). By default, the newest `vX.Y.Z` tag of the
  canonical repository. A pinned version must be an existing tag, and the
  fetched `version` must equal it. A local directory or tar bundle is verified
  the same way.
- **Verification.** Every file listed in `files` exists in the fetched tree
  with the listed hash, or nothing is applied. The SHA-256 of `release.json`
  itself is the release's identity (`attest` in the journal); a release whose
  version was applied before with another identity is refused.
- **Scope of an update** (Mechanism §1-2 4). The publish manifest inside the
  release (`_governance/_engine/scripts/publish-manifest.txt`, itself attested)
  maps release paths to instance paths (`MAP`), skips canonical-only files
  (`KEEP`), excludes path fragments (`DENY`), and creates empty Space roots
  (`SKEL`). A file managed by the previous release and missing from this one is
  deleted, unless it was changed locally.
- **Instance-owned floor** (Mechanism §1-2 5). The updater never writes or
  deletes below any Space root in any spelling (apart from creating an empty
  top-level root), nor in `_ledger/`, `_cited/`, `_raw/`, `_sources/`, `.osk/`
  or `.git/`.
- **Local changes** (Mechanism §1-2 6). A managed file equal to its baseline is
  replaced. A locally changed document stays, and the release's copy is placed
  beside it as `<path>.upstream-<version>`. A locally changed engine file stops
  the whole update. `--adopt`, for a first adoption only, takes the release as
  the baseline and keeps each overwritten local file as `<path>.local-<version>`.
- **Transaction** (Mechanism §1-2 7). Before touching any target, the updater
  writes pre-images to `.osk/txn/backup/<six-digit index>` and then
  `.osk/txn/manifest.json`, with `txn`, `version`, `entries` (each with `rel`,
  `backup`, `existed`, `hash` and `mode`) and `dirs` (directories the
  transaction may create). The journal's `done` for that `txn` is the commit
  point. The next update run, or
  `_governance/_engine/scripts/recover.py --apply`, which does not import the
  engine, finishes an interrupted transaction: with `done` it clears the marker
  (roll forward), without `done` it restores the pre-images and removes the
  empty directories it created (roll back).
- **Governance region** (Mechanism §1-2 6, §3 7). When `_governance` is
  protected and the update changes it, the confirmed update appends an
  `approve` inside the transaction, with the reason
  `osk.update <version>; user confirmation: <review id>`. When
  `_governance` has no approval records and the updated region equals the
  attested files exactly, the update appends `protect` instead.
- **`.osk/config.json`.**
  `{"upstream": {"source": "git" | "bundle", "url": "<repository URL>", "pin": "<version>" | null}, "update_check": true | false}`.
  Without it, the source is the canonical Git repository, with no pin.
  `update_check` is optional; `false` turns off the release check below.
- **Release check.** When the last check is a day old (an hour, if it failed),
  the session-start hook and `overview` start a background
  `git ls-remote --tags` on the upstream URL. The newest `vX.Y.Z` tag,
  compared with the journal's current version, is announced at every session
  start until an agent acknowledges it with `osk.update --ack <version>`, and is
  never applied. The acknowledgement goes to this device's
  `osk-release-ack.json` and to `release.jsonl` (section 4.12), so it reaches
  the other devices by sync. The check result and this device's
  acknowledgement are device-owned state (`osk-release-check.json`,
  `osk-release-ack.json`). There is no check with a pin, a `bundle` source, or
  no known current version.

## 8. Compatibility promise

For the v4 line:

1. Within v4.x, the engine does not change the format in this document
   incompatibly. A change is incompatible when a vault valid under v4.0.0 fails
   validation, a stored value takes on another meaning, a stored path moves, or
   a field, record kind or file that readers depend on disappears.
2. An incompatible change requires a new major version and a documented
   migration.
3. Every form this document lists as read continues to be read: the
   `= Scope` and `Scope` Space-root spellings (likewise for Domain and
   Person), four-character id random parts, bare-id
   `derived-from` targets, `_raw/` records (`.md` records included) and
   wikilink record coordinates, ledger records without `parents`, update
   records without `txn`, approval records without `moves_seen`, case files
   with `pre_sign`, and `signatures.jsonl`.

New ledgers and new optional fields in ledger records are compatible, since
v4 readers ignore fields they do not use. A new record kind in an existing
ledger is not, because the approvals, evictions and growth readers reject
unknown kinds. Neither is a new frontmatter field, because the node contract
admits no other keys.
