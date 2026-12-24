<p align="center">
  <a href="README.md">English</a> · <strong>한국어</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="public-docs/assets/readme/hero.svg" alt="osk-system — 쌓이는 세션이 지식이 되도록" width="100%">
</p>

<p align="center">
  <strong>쌓이는 세션이 지식이 되도록.</strong><br>
  에이전트와의 대화가 출처와 연결을 갖춘 지식으로 자라고, 다음 작업에서 다시 쓰이는 로컬 Markdown 기억
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-18232d?style=for-the-badge&amp;logo=python&amp;logoColor=efc875" alt="Python"></a>
  <a href="https://modelcontextprotocol.io/"><img src="https://img.shields.io/badge/MCP-18232d?style=for-the-badge&amp;logo=modelcontextprotocol&amp;logoColor=ffffff" alt="Model Context Protocol"></a>
  <a href="https://daringfireball.net/projects/markdown/"><img src="https://img.shields.io/badge/Markdown-18232d?style=for-the-badge&amp;logo=markdown&amp;logoColor=ffffff" alt="Markdown"></a>
  <a href="https://obsidian.md/"><img src="https://img.shields.io/badge/Obsidian-18232d?style=for-the-badge&amp;logo=obsidian&amp;logoColor=b6a0ef" alt="Obsidian"></a>
  <a href="https://git-scm.com/"><img src="https://img.shields.io/badge/Git-18232d?style=for-the-badge&amp;logo=git&amp;logoColor=f08d75" alt="Git"></a>
</p>

<p align="center">
  <a href="https://github.com/lpaiu-cs/osk-system/releases"><img src="https://img.shields.io/github/v/release/lpaiu-cs/osk-system?style=flat-square&amp;color=9bd8c4&amp;labelColor=18232d" alt="최신 릴리스"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-e8c47c?style=flat-square&amp;labelColor=18232d" alt="MIT 라이선스"></a>
  <img src="https://img.shields.io/badge/data-local%20files-9bd8c4?style=flat-square&amp;labelColor=18232d" alt="로컬 파일에 저장">
</p>

<p align="center">
  <a href="#시작하기">시작하기</a> ·
  <a href="#실제-저장되는-모습">저장 구조</a> ·
  <a href="#어떻게-자라나">동작 방식</a> ·
  <a href="#벤치마크와-실측-근거">벤치마크</a> ·
  <a href="#지원-하네스와-기술-스택">지원 하네스</a> ·
  <a href="#통치와-문서-지도">통치와 문서</a>
</p>

---

**1. 사용할 앱을 고르세요.** 기본 설치는 이 기기에 보관함을 만듭니다. GitHub 계정은 필요 없습니다.

| 사용 환경 | OSK가 대화를 자동으로 추적하나요? |
|---|---|
| Antigravity, Claude Code(CLI·데스크톱 Code 탭), 대화형 Codex CLI, Kiro IDE, OpenCode 2 | 각 앱에서 훅을 설정하고 확인하면 추적합니다. |
| Codex Desktop | 추적합니다. 대화가 끝난 뒤 검토하려면 정기 실행을 별도로 설정해야 합니다. |
| Gemini 웹·모바일 앱과 Gemini Tasks, ChatGPT 웹·모바일 앱, Claude 일반 채팅 | 자동 추적을 지원하지 않습니다. |
| MCP 도구만 연결한 앱 | 직접 요청한 검색·저장은 가능하지만 대화를 자동으로 추적하지 않습니다. |

**2. 지원 앱에 아래 한 줄을 붙여 넣으세요.** 에이전트가 기기 환경을 확인하고 설치 계획을 보여 준 뒤 동의를 받습니다.

```text
https://raw.githubusercontent.com/lpaiu-cs/osk-system/main/public-docs/INSTALL-AGENT.md 를 읽고 이 기기에 osk-system을 설치해 줘. Git 설정은 해당 폴더에서만 바꾸고 동기화는 내가 요청할 때만 켜 줘.
```

직접 설치하려면 [공식 v7.1.0 설치용 ZIP](https://github.com/lpaiu-cs/osk-system/releases/download/v7.1.0/osk-system-v7.1.0.zip)을 받아 [1단계](public-docs/GETTING-STARTED.ko.md#1단계-vault-만들기)를 따르세요. GitHub의 **Code → Download ZIP**은 개발용 소스 묶음입니다.

**3. 첫 작업 폴더를 여세요.** 새 대화에 **osk 활성화 확인**을 첫 메시지로 보내세요. 답변이 끝나면 **“OSK 지금 잘 돼?”**라고 물어보세요. 에이전트가 [연결을 확인](public-docs/INSTALL-AGENT.md#8-check-the-connection)합니다. [30초 자가 점검](public-docs/GETTING-STARTED.ko.md#30초-자가-점검)

## 왜 만들었나

처음엔 에이전트에게 "LLM wiki를 만들어 달라" 요청했었다. 하지만 돌아온 것은 일관성 없는 파일 구조, 비대하고 불필요한 요약 덩어리, 사람이 읽기 불편한 구조였다. 규칙 없이 AI에게 방임한 기억 시스템은 결국 **그럴듯하기만 한 그래프** 꼴로 흘러간다. 반대로 `MEMORY.md` 한 파일에 때려 넣는 방식은 노트가 몇 백 개만 넘어가도 토큰과 오염이 급증한다.

그래서 `osk-system`은 헌법부터 썼다. **무엇을 남기고 무엇을 버릴지, 주제가 다른 내용은 어떻게 나눌지, 근거가 바뀌고 모순이 생기면 어떻게 검토할지** 규범으로 정해 두고, 에이전트가 그 규칙 안에서 기억과 지식을 자라게 한다.

헌법은 첫 문장에서 이 체계를 이렇게 정의한다.

> osk-system은 사용자에게 속한 기억을 출처·맥락·관계·권위와 함께 지속시키고,
> 이후의 이해·판단·감사·작업에 다시 작동시키는 system이다.

<p align="center">
  <a href="public-docs/assets/readme/obsidian-graph.png"><img src="public-docs/assets/readme/obsidian-graph.png" alt="실제 osk-system 보관함의 Obsidian 전체 그래프: 초록색과 보라색 지식 노드들이 군집을 이루며 연결된 모습" width="680"></a>
  <br>
  <sub>지식이 자란 실제 보관함의 Obsidian 그래프 예시 이미지.</sub>
</p>

## 시작하기

설치와 [연결 점검](public-docs/INSTALL-AGENT.md#8-check-the-connection)을 마치면 평소처럼 에이전트와 일하면 된다.

**“OSK 사용 현황 보여 줘”**라고 물으면 이 기기에서 사용하는 앱별 연결 상태와 남은 작업을 한 번에 볼 수 있다. `fork 연결 안 됨`은 대화를 추적하지만 백그라운드 자동 정리가 준비되지 않았다는 뜻이다.

첫 기억을 남기려면 **“이 결정을 기억하고 저장한 노트를 보여 줘”**라고 요청해 보자.

### 사용 예시

**장애 당일**

> **Claude Code**　새벽 2시에 백업과 매출 집계가 겹쳐 주문 서버가 멈췄어요. 집계를 중단하니 주문이 다시 들어왔고, 백업은 3시 반에 끝났어요.
>
> **사용자**　그럼 앞으로 매출 집계는 새벽 4시에 돌리자.

**Dreaming**을 통해 에이전트가 대화를 검토하고 장애 원인과 복구 방법, [집계 시간을 바꾼 이유](#실제-저장되는-모습)를 기록한다. 따로 저장을 요청할 필요가 없다.

**한 달 뒤, 같은 보관함을 쓰는 Codex에서**

> **사용자**　매출 보고서를 새벽 3시까지 받을 수 있을까?
>
> **Codex**　지난번엔 백업이 3시 반까지 걸려서 집계를 4시로 옮겼어요. 요즘은 백업이 몇 시에 끝나는지 먼저 확인할게요.

## 어떻게 자라나

Claude Code에서 백그라운드 검토를 켜면 최종 답변 9회마다 OSK가 현재 대화의 문맥을 이어받은 일회성 세션을 연다(**fork**). 사용자가 작업을 이어가는 동안 같은 모델이 그 세션에서 대화를 검토한다. [앱별 검토 방식](#지원-하네스와-기술-스택)

1. **포착** — 훅이 각 문답의 위치와 해시를 추적한다. 대화 전문은 원래 앱의 기록에 남는다.
2. **검토·증류** — 에이전트가 새 대화 내용과 기존 기억을 함께 읽고 다시 쓸 내용을 고른다. 근거로 인용한 사용자 메시지는 `_cited/`에 보관한다.
3. **연결·정돈** — 같은 주제의 노트를 찾아 보완한다. 결론이 같으면 출처만 보태고, 주제가 커지면 관련 노트를 묶어 목차 역할을 하는 허브를 만든다.
4. **회상** — 새 대화에서 에이전트는 프로젝트의 공유 메모와 지식 지도를 받는다. 필요한 노트를 찾아 본문과 근거를 읽는다.
5. **재검토** — 근거 노트의 본문이 바뀌면 OSK가 그 근거에 의존하는 결정을 재검토 목록에 올린다.

한 번의 장애를 복구하며 알아낸 백업 시간은 이후 재고 집계나 서버 점검 일정을 잡을 때도 쓰인다. 여러 결정이 같은 지식에 의존하면서 주변에서 시작한 지식이 점차 중심으로 자란다.

## 실제 저장되는 모습

예제 보관함에서 OSK가 만든 `00_Scope/주문 서버/매출 집계 시작 시각.md` 파일이다.

```markdown
---
id: "261213-0ovp-bptagwi7"
created: "2026-12-13 08:57 (KST)"
updated: "2026-12-13 08:57 (KST)"
author: "agent"
drafter: "fable-5"
summary: "매출 집계는 백업이 끝난 뒤인 새벽 4시에 시작한다."
derived-from: "[[주문 데이터 백업 시간]]"
---

새벽 2시에 백업과 매출 집계가 겹쳐 주문 서버가 멈췄다. 집계를 중단해 복구했고, 재발을 막기 위해 집계를 새벽 4시로 옮겼다.
```

`derived-from`은 결정과 근거를 잇는다. 백업이 새벽 1시 반에 끝나도록 바뀌어 `주문 데이터 백업 시간` 노트를 고치면, OSK는 `매출 집계 시작 시각`을 재검토 목록에 올린다. 기존 결정은 그대로 남는다.

[![Obsidian에서 노트와 그 노트에 연결된 문서를 나란히 열어 본 모습](public-docs/assets/readme/obsidian-note-local-graph.png)](public-docs/assets/readme/obsidian-note-local-graph.png)

*실제 보관함에서 노트와 주변 문서를 함께 읽는 모습이다. 파일은 일반 텍스트 편집기로도 열 수 있다.*

### 세 가지 지식 공간

| 공간 | 무엇을 남기나 |
|---|---|
| **Scope** · `00_Scope/` | 주문 서버의 장애 원인, 복구 방법, 매출 집계 시각을 정한 이유 등 프로젝트별 지식 |
| **Domain** · `00_Domain/` | 여러 프로젝트에 적용할 수 있는 장애 진단법과 재발 방지 원칙 |
| **Person** · `00_Person/` | 사용자의 기록과 선호, 에이전트에게 맡긴 일과 그 조건 |

**v7부터** 대화 검토는 한 번 겪은 일도 기억할 수 있고, 주기 검토는 여러 경험을 연결해 사용자가 무엇을 원하는지 추론합니다. 이 글도 보관함과 함께 동기화됩니다. “나에 대해 뭘 기억해? 근거도 보여 줘”라고 물어보세요. [잘못된 기억을 고치거나 사용자상 검토를 멈추는 방법](public-docs/UPGRADING.ko.md)

## Governance

**기억은 사용자에게 속한다.** 에이전트는 대화를 검토해 노트를 만들고 고칠 수 있다. 노트에는 누가 내용을 결정했는지(`author`)와 누가 초안을 썼는지(`drafter`)를 구분해 적는다.

- **기억과 권한을 구분한다.** 지난 장애의 복구 방법을 안다고 해서 운영 서버의 작업을 중단할 권한까지 생기지는 않는다. 지속적으로 맡길 일은 사용자가 위임의 대상·범위·조건을 정하고 승인한다.
- **중요한 기록은 되돌릴 수 있다.** 사용자가 노트 폴더를 보호 대상으로 지정하면 OSK가 마지막 승인본을 따로 보관한다. 편집은 바로 반영되고, 사용자는 바뀐 파일 목록을 검토한 뒤 그 폴더의 변경을 한꺼번에 승인하거나 마지막 승인본으로 되돌릴 수 있다.

### 통치와 문서 지도

기억을 다루는 규칙은 세 지식 공간과 분리해 `_governance/`에 둔다. 처음 읽는다면 헌법, 시행령, 엔진 명세 순서를 권한다.

| 문서 | 무엇을 정하나 |
|---|---|
| [헌법](_governance/Constitution.md) | 기억의 소유권, 지식의 구조, 위임과 승인, 규칙을 고치는 절차 |
| [시행령](_governance/Bylaws.md) | 노트와 근거를 쓰고 연결하는 법, 주제를 나누고 다시 검토하는 기준 |
| [엔진 명세](_governance/Mechanism.md) | 파일 형식, 출처와 승인 이력, 에이전트 도구와 대화 검토 절차 |
| [Workbench 계약](_governance/Workbench-Contract.md) | 운영 기록과 정리 중인 자료를 보관하고 처리하는 규칙 |

정식 릴리스는 `release.json`에 파일별 해시를 기록한다. 사용자가 갱신을 요청하면 먼저 변경 내역을 보여 주고, 다시 확인받은 뒤에 적용한다.

[시작 안내서](public-docs/GETTING-STARTED.ko.md) · [설치와 설정](public-docs/SETUP.md) · [에이전트로 점검하기](public-docs/OPERATE-AGENT.md) · [판 올리기](public-docs/UPGRADING.ko.md) · [파일 형식](public-docs/FORMAT.md)

## 지원 하네스와 기술 스택

검토 시점을 정할 때는 한 대화 안의 답변이나 입력만 센다. 짧은 대화 여러 개를 합산하지 않는다. 검토를 마쳐도 남길 내용이 없으면 새 노트가 생기지 않는다. 하네스 등급은 대화 검토 지원과 부모 KV 캐시 승계 기준이다 — **A**(훅 + 캐시 승계 백그라운드 fork), **B**(훅 + 비캐시 백그라운드 또는 세션 내 검토), **C**(훅·자동 포착만 지원, 별도 정기 실행으로 사후 검토).

| 사용 환경 | 등급 | 대화 검토 방식 |
|---|---|---|
| Claude Code (CLI · 데스크톱 Code 탭) | **A** | 구독 로그인 등 실행 조건을 충족하면 최종 답변 9회마다 부모 KV 캐시를 승계하는 백그라운드 fork로 검토한다. |
| 대화형 Codex CLI (`codex-cli`) | **A** | 같은 주기에 `codex exec fork`로 백그라운드에서 검토한다. 후속 질문을 한 번 보내려고 fork의 세션을 남기므로 부모 KV 캐시를 이어받지 못할 수 있다([#588](https://github.com/lpaiu-cs/osk-system/issues/588)). |
| Antigravity | **B** | `agy`를 쓸 수 있으면 같은 주기에 부모 KV 캐시를 승계하지 않는 독립된 새 세션에서 검토한다. |
| Kiro | **B** | 백그라운드 fork가 없다. 현재 대화에서 사용자 입력 9회째에 검토를 요청하고, 미검토분이 남으면 15회째에 다시 알린다. |
| OpenCode 2 | **B** | Kiro처럼 현재 대화에서 검토를 요청한다. 설치하면 훅을 부르는 플러그인을 더한다. OpenCode 1은 지원하지 않는다. |
| Codex Desktop (`codex-desktop`) | **C** | 앱 전용 도구 접두부(`codex_app`) 차이로 CLI fork의 부모 KV 캐시 승계가 불가능해(`DESKTOP_OFF`) 백그라운드 fork와 세션 내 검토를 모두 끈다. 별도로 정기 실행을 설정하면 대화가 끝난 뒤 검토한다. |

Claude Code, 대화형 Codex CLI, Antigravity에서 백그라운드 실행 조건이 맞지 않으면 Kiro와 OpenCode처럼 현재 대화에서 검토를 요청한다. 대화 검토를 명시적으로 끈 경우에는 두 방식 모두 동작하지 않는다.

설치에는 Python 3.11 이상과 Git이 필요하다. 검색은 기본으로 로컬 어휘 색인(BM25)을 쓰고, 선택적으로 Ollama와 `bge-m3`를 연결해 의미 검색을 더할 수 있다.

## 사용 전에 알아둘 점

> **공개 베타** — 관리자가 Windows 11에서 매일 쓰고 있습니다. 정식 릴리스는 Windows·Linux·macOS에서 모두 CI를 통과해야 합니다. [macOS 검증 범위와 결과](public-docs/OPERATING.md#macos-verification)도 확인할 수 있습니다.

- **백업** — 기기를 잃으면 보관함과 그 안의 Git 이력도 함께 잃을 수 있다. 갱신 전에 다른 곳에 사본을 보관한다. [Git 동기화](public-docs/GETTING-STARTED.ko.md#선택-git으로-vault-동기화하기)는 선택 사항이며 여러 기기에서 쓰려면 개인 비공개 원격 저장소가 필요하다.
- **대화 검토** — 자동 포착에는 훅이 필요하고 백그라운드 검토에는 구독 사용량이 든다. 에이전트가 다시 쓸 만한 내용을 찾았을 때만 기록한다. [검토 방식과 실행 조건](public-docs/response-growth.md)
- **재검토 범위** — OSK는 근거로 연결한 노트의 변경을 추적한다. 실제 서버 설정이 바뀌었는지는 별도로 확인해야 한다.
- **동기화** — 인용한 대화도 동기화될 수 있다. 노트에 비밀값을 적지 말고 본인의 비공개 Git 저장소를 사용한다.

## 벤치마크와 실측 근거

[자체 실험과 재현 방법](benchmarks/README.md) · [검색 속도 측정](public-docs/performance-index.md)

[로드맵](public-docs/v6-roadmap.md) · [릴리스](https://github.com/lpaiu-cs/osk-system/releases) · [MIT 라이선스](LICENSE)
