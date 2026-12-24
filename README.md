<p align="center">
  <strong>English</strong> · <a href="README.ko.md">한국어</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="public-docs/assets/readme/hero.svg" alt="osk-system — Let your sessions grow into knowledge." width="100%">
</p>

<p align="center">
  <strong>Let your sessions grow into knowledge.</strong><br>
  A local Markdown memory for your agents. Conversations become linked notes with sources, ready for the next time you need them.
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-18232d?style=for-the-badge&amp;logo=python&amp;logoColor=efc875" alt="Python"></a>
  <a href="https://modelcontextprotocol.io/"><img src="https://img.shields.io/badge/MCP-18232d?style=for-the-badge&amp;logo=modelcontextprotocol&amp;logoColor=ffffff" alt="Model Context Protocol"></a>
  <a href="https://daringfireball.net/projects/markdown/"><img src="https://img.shields.io/badge/Markdown-18232d?style=for-the-badge&amp;logo=markdown&amp;logoColor=ffffff" alt="Markdown"></a>
  <a href="https://obsidian.md/"><img src="https://img.shields.io/badge/Obsidian-18232d?style=for-the-badge&amp;logo=obsidian&amp;logoColor=b6a0ef" alt="Obsidian"></a>
  <a href="https://git-scm.com/"><img src="https://img.shields.io/badge/Git-18232d?style=for-the-badge&amp;logo=git&amp;logoColor=f08d75" alt="Git"></a>
</p>

<p align="center">
  <a href="https://github.com/lpaiu-cs/osk-system/releases"><img src="https://img.shields.io/github/v/release/lpaiu-cs/osk-system?style=flat-square&amp;color=9bd8c4&amp;labelColor=18232d" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-e8c47c?style=flat-square&amp;labelColor=18232d" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/data-local%20files-9bd8c4?style=flat-square&amp;labelColor=18232d" alt="Stored in local files">
</p>

<p align="center">
  <a href="#getting-started">Getting started</a> ·
  <a href="#what-gets-saved">Storage</a> ·
  <a href="#how-knowledge-grows">How it works</a> ·
  <a href="#benchmarks-and-measurements">Benchmarks</a> ·
  <a href="#supported-agents-and-tools">Supported agents</a> ·
  <a href="#governance">Governance and docs</a>
</p>

---

**1. Choose your app.** Your vault starts on this device. You don't need a GitHub account.

| App | Does OSK track conversations automatically? |
|---|---|
| Antigravity, Claude Code (CLI or the desktop Code tab), interactive Codex CLI, Kiro IDE, OpenCode 2 | Yes, after you set up and verify hooks in each app. |
| Codex Desktop | Yes, with hooks. Reviewing finished chats requires a separate periodic run. |
| Gemini web and mobile apps, Gemini Tasks, ChatGPT web and mobile apps, regular Claude chats | Automatic capture is unsupported. |
| Apps connected through MCP tools alone | You can ask the agent to search or save a note. Conversations are not tracked automatically. |

**2. Paste one line into a supported app.** The agent checks your computer and shows the plan for you to approve.

```text
Read https://raw.githubusercontent.com/lpaiu-cs/osk-system/main/public-docs/INSTALL-AGENT.md and install osk-system locally. Keep Git settings local and leave sync off unless I request it.
```

Prefer manual setup? Download the [official v7.1.0 installation ZIP](https://github.com/lpaiu-cs/osk-system/releases/download/v7.1.0/osk-system-v7.1.0.zip) and follow [Step 1](public-docs/GETTING-STARTED.md#step-1-create-your-vault). GitHub’s **Code → Download ZIP** contains the source tree.

**3. Open your first project folder.** Send **Verify OSK activation** as the first message in a new chat. After the [connection check](public-docs/INSTALL-AGENT.md#8-check-the-connection), ask the agent in that chat to remember a decision and show you the note. [30-second check](public-docs/GETTING-STARTED.md#30-second-check)

## Why I built OSK

I started by asking an agent to build me an LLM wiki. I got an inconsistent file structure, bloated summaries, and a wiki I struggled to read. Leave an agent to organize its own memory without rules and you can end up with **a graph that only looks convincing**. Put everything in a single `MEMORY.md` and after a few hundred notes, irrelevant details start crowding the context and eating up tokens.

So I started `osk-system` with a constitution. It sets out **what to keep and what to discard, when to split topics, and how to revisit decisions when evidence changes or conflicts**. Agents follow those rules as they build on what they know.

Here’s how the constitution defines OSK in its opening sentence (translated from Korean).

> osk-system preserves the memory that belongs to the user, together with its sources, context, relationships, and authority. It brings that memory back into use when the user needs to understand, decide, audit, or act.

<p align="center">
  <a href="public-docs/assets/readme/obsidian-graph.png"><img src="public-docs/assets/readme/obsidian-graph.png" alt="Obsidian graph of a real OSK vault, with clusters of linked green and purple notes" width="680"></a>
  <br>
  <sub>How a real vault has grown, seen in Obsidian.</sub>
</p>

## Getting started

Once you’ve installed OSK and [checked the connection](public-docs/INSTALL-AGENT.md#8-check-the-connection), work with your agent as usual.

Ask **“Is OSK working?”** to see every app you use on this device and any remaining steps. **Fork not connected** means conversation tracking works but background review needs attention.

### Example

**The day of an outage**

> **Claude Code** — The order server stopped responding when the backup and sales report ran together at 2 a.m. Orders started coming through again when we stopped the report. The backup finished at 3:30.
>
> **You** — Let’s run the sales report at 4 a.m. from now on.

During **Dreaming**, the agent reviews the conversation and records what caused the outage, how service was restored, and [why the report moved to 4 a.m.](#what-gets-saved). You don’t have to ask it to remember.

**A month later, in Codex using the same vault**

> **You** — Could I get the sales report by 3 a.m.?
>
> **Codex** — We moved the report to 4 a.m. because the backup ran until 3:30 last time. I’ll check when the last few backups finished.

## How knowledge grows

With background review enabled in Claude Code, OSK opens a temporary session (a **fork**) after every nine completed answers in a conversation. The fork inherits the conversation’s context. While you keep working, the same model reviews the conversation in that separate session. [How review works in each app](#supported-agents-and-tools)

1. **Capture** — Hooks record the location and hash of each exchange. The full transcript stays in the original app.
2. **Review and distill** — The agent reads new exchanges alongside existing notes and picks out what’s worth reusing. OSK keeps the user messages it cites in `_cited/`.
3. **Connect and organize** — The agent updates notes on the same topic. If a conclusion still holds, a new source may be all it needs. As a topic grows, a hub groups related notes into a table of contents.
4. **Recall** — At the start of a conversation, the agent gets a short project brief and a map of related knowledge. It looks up the notes it needs and reads them along with their sources.
5. **Revisit** — When the body of a source note changes, OSK flags decisions that depend on it for review.

The backup window you discovered during one outage may later guide inventory runs and server maintenance. As more decisions depend on a detail, it becomes central to the project.

## What gets saved

OSK created this file in an example vault at `00_Scope/Order server/Sales report schedule.md`.

```markdown
---
id: "261213-0q67-cktg13kn"
created: "2026-12-13 09:25 (KST)"
updated: "2026-12-13 09:25 (KST)"
author: "agent"
drafter: "fable-5"
summary: "Run the sales report at 4 a.m., after the backup finishes."
derived-from: "[[Order data backup window]]"
---

At 2 a.m. the backup and the sales report ran at the same time. The order server stopped responding. Stopping the report restored service, so we moved it to 4 a.m. to prevent another outage.
```

`derived-from` links the decision to its basis. Suppose the backup now finishes at 1:30 a.m. When you update the body of `Order data backup window`, OSK flags `Sales report schedule` for review. The original decision stays in place.

[![An Obsidian note alongside a graph of its links](public-docs/assets/readme/obsidian-note-local-graph.png)](public-docs/assets/readme/obsidian-note-local-graph.png)

*A note and its neighbors in a real vault. You can also open the files in any text editor.*

### Three knowledge spaces

| Space | What it holds |
|---|---|
| **Scope** · `00_Scope/` | Project knowledge, such as what caused the outage, how service was restored, and why the report runs at 4 a.m. |
| **Domain** · `00_Domain/` | Knowledge you can reuse across projects, such as how to diagnose outages and prevent them from recurring |
| **Person** · `00_Person/` | Your records, preferences, and the tasks you’ve delegated to agents under specific conditions |

**In v7**, conversation reviews can remember one-off experiences. Periodic reviews connect those experiences to infer what you might want. These notes sync with your vault. Ask “What do you remember about me, and why?” [Learn how to correct a note or stop profile reviews.](public-docs/UPGRADING.md)

## Governance

**Your memory belongs to you.** Agents can review conversations and create or edit notes. Each note identifies who decided the content (`author`) and who wrote the first draft (`drafter`).

- **You decide what the agent may do.** Knowing how you recovered from an outage gives an agent no authority to stop a job on a production server. For ongoing tasks, you define and approve what you delegate, its scope, and its conditions.
- **You can restore important records.** When you protect a folder, OSK keeps a separate copy of the last approved version. Edits take effect immediately. You can review the list of changed files and approve or revert the folder’s changes as a unit.

### Governing documents and guides

The rules live in `_governance/`, separate from the three knowledge spaces. The original texts are in Korean. Start with the [English overview](public-docs/GOVERNANCE-SUMMARY.md), then read the Constitution, Bylaws, and engine specification in order.

| Document | What it covers |
|---|---|
| [Constitution](_governance/Constitution.md) | Ownership of memory, knowledge structure, delegation, approval, and amendments |
| [Bylaws](_governance/Bylaws.md) | Writing notes, citing sources, connecting and splitting topics, and reviewing decisions |
| [Engine specification](_governance/Mechanism.md) | File formats, source and approval history, agent tools, and conversation review |
| [Workbench contract](_governance/Workbench-Contract.md) | Handling operational records and material still being organized |

Each official release records a hash for every file in `release.json`. When you request an update, OSK shows you the proposed changes and waits for your confirmation before applying them.

[Getting started](public-docs/GETTING-STARTED.md) · [Setup (Korean)](public-docs/SETUP.md) · [Agent-assisted checks](public-docs/OPERATE-AGENT.md) · [Upgrades](public-docs/UPGRADING.md) · [File format](public-docs/FORMAT.md)

## Supported agents and tools

OSK counts each conversation separately. Short chats do not add up to nine answers. A review may find nothing worth saving. Harness grades reflect conversation-review support and parent KV-cache reuse: **A** (hooks + cache-preserving background fork), **B** (hooks + cold background review or in-session review, no parent KV-cache fork), and **C** (hooks + automatic capture only; review requires separate periodic runs).

| Environment | Grade | How conversations are reviewed |
|---|---|---|
| Claude Code (CLI · desktop Code tab) | **A** | A background fork inherits the parent KV cache and reviews the conversation every nine completed answers when requirements such as subscription sign-in are met. |
| Interactive Codex CLI (`codex-cli`) | **A** | Every nine completed answers, `codex exec fork` reviews the conversation in the background. The fork keeps its session for one follow-up, so it may not reuse the parent KV cache ([#588](https://github.com/lpaiu-cs/osk-system/issues/588)). |
| Antigravity | **B** | When `agy` is available, a new isolated session reviews the conversation every nine completed answers without parent KV-cache inheritance. |
| Kiro | **B** | No background fork; the agent gets an in-session review prompt on your ninth message and a reminder on your fifteenth if anything remains unreviewed. |
| OpenCode 2 | **B** | Same in-session prompts as Kiro. Setup adds a plugin that runs the hooks. OpenCode 1 is not supported. |
| Codex Desktop (`codex-desktop`) | **C** | App-only tool prefixes (`codex_app`) prevent CLI forks from reusing the parent KV cache (`DESKTOP_OFF`). Both background forks and in-session review stay off; configure periodic runs to review finished chats. |

If Claude Code, interactive Codex CLI, or Antigravity can’t run a background review, they use the same in-session prompts as Kiro and OpenCode. Explicitly disabling conversation review turns off both routes.

OSK requires Python 3.11 or later and Git. Search uses a local BM25 index by default. You can add semantic search with Ollama and `bge-m3`.

## Things to know

> **Public beta** — I use OSK daily on Windows 11. Releases must pass CI on Windows, Linux, and macOS. See [what we tested on macOS](public-docs/OPERATING.md#macos-verification).

- **Backups** — A local vault and its Git history can both be lost with the device. Keep a separate copy before updating. [Git sync](public-docs/GETTING-STARTED.md#optional-sync-the-vault-with-git) is optional. To sync across devices, use a private remote.
- **Conversation review** — Automatic capture requires hooks. Background reviews count against your subscription usage. The agent saves only what it expects to reuse. [Review requirements](public-docs/response-growth.md)
- **What triggers a review** — OSK tracks changes to notes linked as sources. You still need to check whether the server configuration has actually changed.
- **Sync** — Cited messages can sync along with notes. Keep secrets out of notes and use your own private Git repository.

## Benchmarks and measurements

[Experiments and how to reproduce them](benchmarks/README.md) · [Search performance](public-docs/performance-index.md)

[Roadmap](public-docs/v6-roadmap.md) · [Releases](https://github.com/lpaiu-cs/osk-system/releases) · [MIT license](LICENSE)
