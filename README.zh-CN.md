<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <img src="public-docs/assets/readme/hero.svg" alt="osk-system — 让对话沉淀为知识。" width="100%">
</p>

<p align="center">
  <strong>让对话沉淀为知识。</strong><br>
  OSK 用本地 Markdown 文件保存记忆，把你和智能体的对话整理成有出处、相互关联的笔记，供下次工作时查用。
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-18232d?style=for-the-badge&amp;logo=python&amp;logoColor=efc875" alt="Python"></a>
  <a href="https://modelcontextprotocol.io/"><img src="https://img.shields.io/badge/MCP-18232d?style=for-the-badge&amp;logo=modelcontextprotocol&amp;logoColor=ffffff" alt="Model Context Protocol"></a>
  <a href="https://daringfireball.net/projects/markdown/"><img src="https://img.shields.io/badge/Markdown-18232d?style=for-the-badge&amp;logo=markdown&amp;logoColor=ffffff" alt="Markdown"></a>
  <a href="https://obsidian.md/"><img src="https://img.shields.io/badge/Obsidian-18232d?style=for-the-badge&amp;logo=obsidian&amp;logoColor=b6a0ef" alt="Obsidian"></a>
  <a href="https://git-scm.com/"><img src="https://img.shields.io/badge/Git-18232d?style=for-the-badge&amp;logo=git&amp;logoColor=f08d75" alt="Git"></a>
</p>

<p align="center">
  <a href="https://github.com/lpaiu-cs/osk-system/releases"><img src="https://img.shields.io/github/v/release/lpaiu-cs/osk-system?style=flat-square&amp;color=9bd8c4&amp;labelColor=18232d" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-e8c47c?style=flat-square&amp;labelColor=18232d" alt="MIT 许可证"></a>
  <img src="https://img.shields.io/badge/data-local%20files-9bd8c4?style=flat-square&amp;labelColor=18232d" alt="数据保存在本地文件中">
</p>

<p align="center">
  <a href="#快速上手">快速上手</a> ·
  <a href="#保存下来的笔记是什么样的">存储示例</a> ·
  <a href="#知识如何积累">工作原理</a> ·
  <a href="#基准测试与实测数据">基准测试</a> ·
  <a href="#支持的智能体与技术栈">支持的智能体</a> ·
  <a href="#治理机制">治理与文档</a>
</p>

---

**1. 选择你使用的应用。** 默认在本机创建笔记库，无需 GitHub 账号。

| 应用 | OSK 能自动跟踪对话吗？ |
|---|---|
| Antigravity、Claude Code（CLI 或桌面版的 Code 标签页）、交互式 Codex CLI、Kiro IDE、OpenCode 2 | 在各应用内设置并验证钩子后即可跟踪。 |
| Codex Desktop | 可以通过钩子跟踪。要在对话结束后回顾，还需单独设置定期运行。 |
| Gemini 网页版和移动版、Gemini Tasks、ChatGPT 网页版和移动版、Claude 普通聊天 | 不支持自动跟踪。 |
| 仅连接 MCP 工具的应用 | 可以让智能体搜索或保存笔记，系统不会自动跟踪对话。 |

**2. 把下面这句话发到支持的应用里。** 智能体会先检查设备环境，再列出安装计划，等你确认。

```text
请阅读 https://raw.githubusercontent.com/lpaiu-cs/osk-system/main/public-docs/INSTALL-AGENT.md 并在本机安装 osk-system。只修改相应文件夹的 Git 设置，只有在我明确要求时才启用同步。
```

如果想手动安装，请下载[官方 v7.1.1 安装包（ZIP）](https://github.com/lpaiu-cs/osk-system/releases/download/v7.1.1/osk-system-v7.1.1.zip)，然后按[第一步（英文）](public-docs/GETTING-STARTED.md#step-1-create-your-vault)操作。GitHub 的 **Code → Download ZIP** 提供的是开发用源码。

**3. 打开第一个项目文件夹。** 新建对话，第一条消息发送 **Verify OSK activation**。[检查连接（英文）](public-docs/INSTALL-AGENT.md#8-check-the-connection)后，在同一次对话中试着说“记住这个决定，给我看看保存的笔记”。[30 秒自查（英文）](public-docs/GETTING-STARTED.md#30-second-check)

问一句 **“OSK 现在正常吗？”**，就能查看这台设备上各个应用的连接状态和待办事项。**fork 未连接**表示对话跟踪正常，后台自动整理还没准备好。

## 为什么要做 OSK

起初，我让智能体帮我建一个 LLM 维基。结果文件组织得杂乱无章，摘要里塞满了用不上的信息，连我自己都很难读下去。没有明确的规则，任由智能体整理记忆，最后很容易得到一张**看似合理却经不起推敲的知识图谱**。要是把所有内容都塞进一个 `MEMORY.md`，等笔记积累到几百条，无关的细节就会挤占上下文，消耗大量 token。

所以，做 `osk-system` 时，我先写了一部宪法。**哪些内容值得保留，哪些可以舍弃，什么时候该把不同主题拆开，依据发生变化或出现矛盾时该如何复核**，都有明确的规则。智能体按这些规则整理记忆，逐步积累知识。

宪法的第一句话这样定义了这个系统（译自韩文）。

> osk-system 保存属于用户的记忆，连同其来源、上下文、关联和权限依据，让这些记忆在日后的理解、判断、审计和工作中再次发挥作用。

<p align="center">
  <a href="public-docs/assets/readme/obsidian-graph.png"><img src="public-docs/assets/readme/obsidian-graph.png" alt="在 Obsidian 中查看真实的 OSK 笔记库，绿色和紫色的笔记相互连接，形成多个主题群" width="680"></a>
  <br>
  <sub>一个真实的笔记库在 Obsidian 中形成的知识图谱。</sub>
</p>

## 快速上手

安装并[检查连接](public-docs/INSTALL-AGENT.md#8-check-the-connection)后，照常和智能体一起工作就可以了。

### 使用示例

**故障当天**

> **Claude Code**　凌晨 2 点，备份和销售额汇总同时运行，订单服务器停止了响应。暂停汇总后，订单又能正常处理了。备份到 3 点半才结束。
>
> **用户**　那以后就改到凌晨 4 点再汇总吧。

在 **Dreaming** 过程中，智能体会回顾对话，记录故障原因、恢复服务的办法，以及[为什么把汇总时间改到 4 点](#保存下来的笔记是什么样的)。你不用特意叮嘱它记下来。

**一个月后，换用连接到同一笔记库的 Codex**

> **用户**　能不能让我在凌晨 3 点前拿到销售报表？
>
> **Codex**　上次备份到 3 点半才结束，所以我们把汇总时间改到了 4 点。我先看看最近几次备份都是几点结束的。

## 知识如何积累

在 Claude Code 中启用后台回顾后，每当同一段对话累计 9 次完整答复，OSK 就会从当前对话分出一个继承上下文的临时会话（**fork**）。你可以继续工作，同一个模型会在临时会话中回顾之前的对话。[各应用的回顾方式](#支持的智能体与技术栈)

1. **捕获** — 钩子记录每轮对话的位置和哈希值。完整的对话记录保留在原应用中。
2. **回顾与提炼** — 智能体对照已有记忆阅读新增的对话，挑出以后还会用到的内容。作为依据引用的用户消息会保存在 `_cited/` 中。
3. **关联与整理** — 智能体先查找并补充同一主题的笔记。如果原有结论仍然成立，就可以只补充来源。随着主题不断扩展，智能体会把相关笔记组织起来，用一篇笔记作为整个主题的目录。
4. **回忆** — 新对话开始时，智能体会收到项目的简短备忘和知识地图，再按需查找笔记，阅读正文和依据。
5. **复核** — 作为依据的笔记正文有了变化，OSK 就会把依赖这条依据的决策列入待复核清单。

处理一次故障时查到的备份时间，以后安排库存汇总或服务器维护时也能派上用场。越来越多的决策依赖这条信息，它也就从一个细节变成了项目的关键知识。

## 保存下来的笔记是什么样的

下面是 OSK 在示例笔记库中创建的文件 `00_Scope/订单服务器/销售额汇总时间.md`。

```markdown
---
id: "261213-0q68-0rkm7xvn"
created: "2026-12-13 09:25 (KST)"
updated: "2026-12-13 09:25 (KST)"
author: "agent"
drafter: "fable-5"
summary: "等备份结束后，凌晨 4 点再开始汇总销售额。"
derived-from: "[[订单数据备份时间]]"
---

凌晨 2 点，备份和销售额汇总同时运行，订单服务器停止响应。暂停汇总后，服务恢复正常。为避免再次发生故障，我们把汇总时间改到了凌晨 4 点。
```

`derived-from` 把决策和依据关联起来。假设备份现在凌晨 1 点半就能结束。更新 `订单数据备份时间` 的正文后，OSK 会把 `销售额汇总时间` 列入待复核清单，原来的决定仍然保留。

[![在 Obsidian 中并排查看笔记和局部关系图](public-docs/assets/readme/obsidian-note-local-graph.png)](public-docs/assets/readme/obsidian-note-local-graph.png)

*真实笔记库中的一篇笔记及其关联文档。用普通文本编辑器也能打开这些文件。*

### 三个知识空间

| 空间 | 保存的内容 |
|---|---|
| **Scope** · `00_Scope/` | 特定项目的知识，例如订单服务器的故障原因、恢复办法和确定汇总时间的理由 |
| **Domain** · `00_Domain/` | 多个项目可以共用的知识，例如排查故障的方法和预防故障复发的原则 |
| **Person** · `00_Person/` | 你的个人记录、偏好，以及委托智能体处理的事项和相应条件 |

**从 v7 开始**，对话回顾可以记下你的一次经历。定期回顾会把多次经历联系起来，推测你可能需要什么。这些笔记会随你的知识库一起同步。试着问问智能体：“你记得关于我的哪些事？依据是什么？”[如何更正笔记或停止用户画像回顾（英文）](public-docs/UPGRADING.md)

## 治理机制

**记忆属于你。** 智能体可以回顾对话、创建和修改笔记。每篇笔记都会分别注明谁决定了内容（`author`），谁起草了文字（`drafter`）。

- **由你决定智能体可以做什么。** 智能体即使知道上次如何恢复服务，也不会因此获得停止生产服务器上某项任务的权限。对于长期委托，你需要明确委托事项、范围和条件，并亲自批准。
- **重要记录可以还原。** 为笔记文件夹开启保护后，OSK 会单独保存上次批准的版本。编辑立即生效。你可以查看变动的文件清单，再统一批准该文件夹的更改，或将其恢复到上次批准的版本。

### 治理文档与使用指南

管理记忆的规则单独存放在三个知识空间之外的 `_governance/` 目录中。正式文本为韩文。初次阅读时，可以先看[英文概览](public-docs/GOVERNANCE-SUMMARY.md)，再依次阅读宪法、实施细则和引擎规范。

| 文档 | 主要内容 |
|---|---|
| [宪法](_governance/Constitution.md) | 记忆的归属、知识结构、委托与批准、修改规则的程序 |
| [实施细则](_governance/Bylaws.md) | 如何撰写笔记、引用依据、建立关联，以及何时拆分主题、复核决策 |
| [引擎规范](_governance/Mechanism.md) | 文件格式、来源和批准记录、智能体工具、对话回顾流程 |
| [工作台约定](_governance/Workbench-Contract.md) | 如何保存和处理运行记录及整理中的资料 |

每个正式版本都在 `release.json` 中记录各个文件的哈希值。你请求更新时，OSK 会先列出变更，等你再次确认后才会执行。

[入门指南（英文）](public-docs/GETTING-STARTED.md) · [安装与设置（韩文）](public-docs/SETUP.md) · [让智能体检查配置（英文）](public-docs/OPERATE-AGENT.md) · [升级指南（英文）](public-docs/UPGRADING.md) · [文件格式（英文）](public-docs/FORMAT.md)

## 支持的智能体与技术栈

每次对话单独计数，几次短对话中的答复不会合并凑成 9 次。回顾后如果没有值得保留的内容，就不会生成新笔记。适配器等级按对话回顾能力与父会话 KV 缓存继承划分：**A**（钩子 + 继承缓存的后台 fork）、**B**（钩子 + 不继承缓存的后台独立会话或会话内回顾）、**C**（仅支持钩子与自动捕获，需单独配置定期运行在对话结束后回顾）。

| 使用环境 | 等级 | 对话回顾方式 |
|---|---|---|
| Claude Code（CLI · 桌面版 Code 标签页） | **A** | 满足订阅账号登录等条件时，每完成 9 次答复就在后台通过继承父会话 KV 缓存的 fork 回顾对话。 |
| 交互式 Codex CLI（`codex-cli`） | **A** | 按相同周期通过 `codex exec fork` 在后台回顾。为了追问一次，fork 会保留会话，因此可能无法继承父会话的 KV 缓存（[#588](https://github.com/lpaiu-cs/osk-system/issues/588)）。 |
| Antigravity | **B** | 可以使用 `agy` 时，按相同周期在不继承父会话 KV 缓存的全新独立会话中回顾对话。 |
| Kiro | **B** | 无后台 fork。用户发出第 9 条消息时在当前会话提示回顾，仍有未回顾内容则在第 15 条消息时再次提醒。 |
| OpenCode 2 | **B** | 与 Kiro 相同，在当前会话提示回顾。安装时会添加一个调用钩子的插件。不支持 OpenCode 1。 |
| Codex Desktop（`codex-desktop`） | **C** | 应用专有工具前缀（`codex_app`）导致 CLI fork 无法复用父会话 KV 缓存（`DESKTOP_OFF`），后台 fork 与会话内回顾均关闭；单独配置定期运行后在对话结束后回顾。 |

如果不满足后台运行条件，Claude Code、交互式 Codex CLI 和 Antigravity 会采用与 Kiro 和 OpenCode 相同的会话内提示。明确关闭对话回顾后，两种方式都会停用。

安装需要 Python 3.11 或更高版本以及 Git。搜索默认使用本地 BM25 索引，也可以接入 Ollama 和 `bge-m3` 来增加语义搜索。

## 使用须知

> **公开测试版** — 我每天都在 Windows 11 上使用 OSK。正式发布前，必须通过 Windows、Linux 和 macOS 三个平台的 CI 测试。详见 [macOS 验证范围与结果](public-docs/OPERATING.md#macos-verification)。

- **备份** — 如果丢失设备，本地笔记库和 Git 历史记录可能一起丢失。更新前请在其他地方保留一份副本。[Git 同步（英文）](public-docs/GETTING-STARTED.md#optional-sync-the-vault-with-git)是可选的。跨设备同步需要私有远程仓库。
- **对话回顾** — 自动捕获需要钩子，后台回顾会消耗订阅额度。智能体只记录它认为以后还会用到的内容。[回顾方式和运行条件](public-docs/response-growth.md)
- **复核范围** — OSK 会追踪作为依据的笔记正文的变化。服务器的实际配置有没有变化，还需要另行核实。
- **同步** — 引用的对话也可能随笔记一起同步。请勿在笔记中写入密钥等敏感信息，并使用自己的私有 Git 仓库。

## 基准测试与实测数据

[实验与复现方法](benchmarks/README.md) · [搜索性能测试](public-docs/performance-index.md)

[路线图](public-docs/v6-roadmap.md) · [发行版本](https://github.com/lpaiu-cs/osk-system/releases) · [MIT 许可证](LICENSE)
