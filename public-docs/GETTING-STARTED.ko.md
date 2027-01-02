# osk-system 시작 안내서

[English](GETTING-STARTED.md) · **한국어**

**GitHub 계정 없이 시작할 수 있다.** 이 기기에 Git과 Python 3.11 이상을 설치한 뒤
[로컬 보관함을 만든다](#1단계-vault-만들기). 작업하던 프로젝트 폴더를 열거나 주제별로
새 폴더를 만든다. [5단계](#5단계-첫-세션)에서 연결을 확인하고 첫 기억을 저장한 뒤 찾아본다.

먼저 예제 보관함에서 [환불 기한을 바꾸고 어떤 고객 답변을 다시 봐야 하는지](#결정-변경-따라하기) 확인해 볼 수 있다.

단계마다 더 자세한 내용은 운용 참고서인 [SETUP.md](SETUP.md)로 이어지는 링크를
따라가면 된다.

## 30초 자가 점검

1. **앱을 확인한다.** Claude Code(CLI·데스크톱 Code 탭), Codex(CLI·Desktop), Kiro IDE, OpenCode 2, Antigravity를 지원한다. Gemini 웹·모바일 앱과 Gemini Tasks, ChatGPT 웹·모바일 앱, Claude 일반 채팅은 OSK가 자동으로 추적하지 못한다.
2. **연결을 확인한다.** 프로젝트 폴더 하나를 열고 새 대화의 첫 메시지로 **osk 활성화 확인**을 보낸다. 답변이 끝나면 “OSK 지금 잘 돼?”라고 물어 [연결 확인](#5단계-첫-세션)을 마친다. 검색이 돼도 추적은 꺼져 있을 수 있다.
3. **검토 시점을 확인한다.** 포착은 끝난 대화 턴을 추적한다. 무엇을 남길지는 [검토](#5분-개념-정리) 때 정한다. 지금 남길 결정은 “이걸 기억하고 저장한 노트를 보여 줘”라고 요청한다.

설치 직후, 또는 **“OSK 점검해 줘”**, **“OSK 사용 현황 보여 줘”**라고 요청하면 사용하는 앱별로 상태가 한 줄씩 나온다.
필수 작업과 강력 권장 작업을 함께 확인한다. `[경고] fork 연결 안 됨`이면 해당 앱의 대화 추적은
작동하며 백그라운드 자동 정리는 쓸 수 없는 상태다. 로그인을 권하면 **“CLI 로그인 도와줘”**라고
요청한다. 안내한 창에서 직접 로그인한 뒤 **“로그인했어”**라고만 답하면 에이전트가
다시 확인한다. 비밀번호나 인증 코드는 대화에 보내지 않는다.
v6.3.0처럼 앱 목록 표시가 없는 버전은 에이전트에게 앱마다 연결을 확인해 달라고 요청한다.

설치할 때 쓴 언어로 안내를 시작하고, 자동 설정이면 평소 대화 검토 중에 언어를 조정할 수 있다.
**“앞으로 OSK는 한국어로 안내해 줘”**, **“OSK 언어는 다시 자동으로 해 줘”**처럼 바꿀 수 있다.
**“Antigravity에서는 폴더 안내 그만해 줘”**, **“Antigravity 폴더 안내를 다시 켜 줘”**처럼
앱별로 폴더 권유만 조절할 수도 있다. 이 기기에만 적용되며 다른 경고와 대화 추적은 유지된다.

## 시작하기 전에

- **`<vault>`**: vault 폴더의 절대 경로(`/Users/you/my-osk-vault`,
  `C:/osk/my-osk-vault` 등). Windows에서도 슬래시(`/`)로 적는다 —
  PowerShell·JSON·TOML 어디서나 이스케이프 없이 통한다. 경로에는 **공백이나 `&`·`%`·`$`
  같은 셸 특수문자를 넣지 않는다.** 훅 명령은 평범한 명령줄이라, 그런 글자가 없는 경로여야
  어느 셸에서도 따옴표가 필요 없다. Windows에서 `C:/osk` 같은 폴더를 쓰면 공백이 든 사용자
  이름도 피할 수 있다.
- **`my-app`**: 자신의 프로젝트 저장소 하나를 가리키는 예시 이름.
- **셸.** Windows 명령은 PowerShell용이고, macOS/Linux 명령은 bash나 zsh용이다.
  `.venv`로 시작하는 명령은 vault 루트에서 실행한다.
- **`osk`라는 명령은 없다.** 엔진은 vault 자신의 Python으로 실행한다 —
  `python -m osk.cli …`, `python -m osk.update …`. Windows에서 `osk`를 치면 화상
  키보드가 뜬다. SETUP.md에 `osk validate`라고 적힌 곳은
  `python -m osk.cli validate`로 읽는다.
- **화면 문구.** 도구 설명, 훅 메시지와 명령 출력은 주로 영어다. 아래 표는 영어 문구 옆에 뜻을 한국어로 덧붙였다.

## 얻게 되는 것

- **직접 소유하는 vault.** 평범한 Markdown 파일로 된 Git 저장소다. 어떤 편집기로도
  읽을 수 있고, Obsidian에서는 그래프로 둘러볼 수 있다.
- **도구 14종을 갖춘 MCP 서버.** 에이전트는 이 도구들로 지식 *노드*를 검색하고
  읽고 쓴다. 모든 쓰기는 엔진이 검증한다.
- **Claude Code·Codex용 훅**(Kiro·OpenCode·Antigravity도). 하는 일은 셋이다.
  - 새 세션마다 그 프로젝트의 기억을 건넨다.
  - 끝난 대화 턴을 vault로 옮기지 않고 하나하나 추적한다.
  - 대화를 지식으로 바꾸는 검토의 시점을 잡는다.
- **검토하고 되돌릴 수 있는 변경.** 보호로 지정한 폴더는 사용자가 마지막으로 승인한
  상태를 엔진이 따로 보존한다. 에이전트의 수정은 곧바로 반영되고, 그 차이가 변경집합으로
  남아 승인하거나 반려하는 것은 사용자만 할 수 있다.
- **선택 기능.** 로컬 Ollama(`bge-m3`, `osk search-index`) 기반 하이브리드 의미 검색,
  개인 원격과의 Git 동기화, Claude나 ChatGPT 구독으로 도는 백그라운드 검토,
  지식만 보여 주는 Obsidian 그래프.

## 5분 개념 정리

**vault와 릴리스.** 내 vault는 정본 저장소
<https://github.com/lpaiu-cs/osk-system> 의 *인스턴스*다. 프레임워크 파일
(`_governance/`, `public-docs/`)은 릴리스로만 바뀌고, 릴리스는 `osk.update`로 적용한다.
엔진 파일을 직접 고치지 않으며, 공개 저장소에서 `git pull`하지도 않는다.

**Space.** 지식은 최상위 폴더 세 곳에 담긴다.

| 폴더 | 담는 것 |
|---|---|
| `00_Scope/` | 한 프로젝트나 활동에 딸린 지식. *scope*마다 폴더가 하나다 |
| `00_Domain/` | 여러 프로젝트에 두루 통하는 지식. 주제별로 정리한다 |
| `00_Person/` | 자신의 기록과 자신에 관한 지식: 선호, 목표, 메모 |

v3.21 이전에 만든 vault는 옛 이름(`= Scope` 등)을 그대로 쓰고 있을 수 있다. 그래도
지원된다. [space-layout-migration.md](space-layout-migration.md)(영문)를 본다.

**scope와 프로젝트 키.** 프로젝트마다 `00_Scope/my-app/` 같은 scope가 하나씩 생긴다.

- 훅은 저장소 이름을 프로젝트 키로 쓴다. `~/code/my-app`에서라면
  *프로젝트 키*는 `my-app`이다.
- Git 워크트리는 본 저장소의 이름을 받는다. Git 밖의 폴더는 자기 폴더 이름을 쓴다.
  대화 중에 하위 폴더로 옮겨도 대화를 시작한 폴더의 키를 그대로 쓴다. 그 아래의 다른
  저장소나 서브모듈로 들어가면 그 저장소의 키를 쓴다.
- 무관한 다른 저장소가 이미 그 이름을 소유했으면 훅은 `my-app-<뿌리 커밋 앞 8자>`를
  준다. 소유자는 그 결속을 처음 쓴 저장소이며, 그 뿌리 커밋이 결속과 함께 기록된다.
- 프로젝트 키와 함께 쓰면 해당 scope가 프로젝트에 연결된다.
  기본 저장 위치는 [주된 scope](#결속된-scope란)가 정한다.
- 일회성 작업 폴더와 홈·바탕 화면·문서·다운로드·드라이브 루트·`~/.gemini/config`
  자체에서는 프로젝트를 연결하지 않는다. Antigravity에서 작업 폴더를 열지 않았거나
  여러 개 연 경우도 같다. 프로젝트별로 묶으려면 전용 하위 폴더를 연다. 이 상태에서도
  쓸 때마다 저장 위치(`space`)를 지정해 노트를 남길 수 있다. `create_node`에는
  `session`을 생략한다.

**노드, 군집, 허브.** *노드*는 엔진이 검증하는 짧은 머리말(frontmatter)이 달린
Markdown 파일 하나다. 머리말에는 다음이 들어간다.

- id
- 생성·수정 시각
- 내용을 결정한 주체(`author`)
- 초안을 쓴 주체(`drafter`)
- 80자 이내의 한 줄 요약(`summary`)

노드의 제목은 곧 파일 이름이며, 한 vault 안에서 두 노드가 같은 제목을 가질 수
없다. 노드끼리는 Obsidian처럼 `[[제목]]`으로 링크한다. 노드가 모인 폴더가
*군집*이다. 군집마다 *허브*가 있다 — 폴더와 이름이 같은 노드로, 그 폴더에서 가장
먼저 쓴다. MCP를 거친 쓰기는 검증되지만, 손으로 고친 파일은 `validate`를 돌리기
전까지 검사되지 않는다.

**인용 기록.** 훅은 끝난 대화 턴을 이 기기에서 추적만 하고, 대화는 하네스의 전사에
남는다. 노드가 어떤 턴을 근거로 삼아야 하면 에이전트가 `cite_round`로 그 턴을
인용한다. 그러면 엔진이 전사에서 사용자의 메시지를 루트 `_cited/` 폴더로 옮기고,
에이전트의 답변은 위치와 해시로만 남긴다. 인용 기록은 덧붙이기만 할 수
있고(append-only) 검색에는 나오지 않는다. 노드는 `<기록 경로>#12` 같은 좌표로
라운드를 근거로 인용한다. 이전 릴리스가 `_raw/`에 남긴 기록도 계속 읽힌다.

**scope 기억.** scope마다 1,500자 이내의 짧은 메모가 하나 있다. 지금 중요한 배울
점을 담으며, 훅이 모든 세션의 시작에 넣어 준다. 메모가 차면 오래 갈 지식은 노드로
옮긴다. 자리를 내려고 덜어 낸 줄은 기록해 두었다가 나중에 처분하는데, 훅은 이 일을
*정돈*이라 부른다. 처분은 그 줄을 노드로 증류하거나, 기존 노드에 합치거나, 폐기하는
것이다.

**보호영역.** CLI의 `protect` 명령으로 폴더를 보호할 수 있다. 그 뒤로 그 폴더의 모든
변경은 에이전트가 했든 사용자가 했든 `status`에 `pending`으로 나타나고, 대화형
단말에서 `approve`하거나 `revert`할 때까지 대기한다. 에이전트는 MCP로 무엇도 승인할
수 없다. 선의의 실수를 막는 장치이지, 디스크에 쓸 수 있는 사람을 막는 보안 장치는
아니다.

**검토.** 검토는 에이전트의 문맥에 이미 있는 대화의 새 턴을 살펴 중요한 것을 노드나
scope 기억으로 남기고, 그 노드에 필요한 턴만 인용한다.

- 설치 도구는 Claude Code·대화형 Codex CLI·Codex Desktop·Antigravity의 백그라운드 검토를
  기본으로 켠다. CLI가 준비되면 **한 대화에서 성공한 최종 답변 9회마다** 검토한다.
  짧은 대화 여러 개를 합산하지 않는다.
- Kiro·OpenCode 등 세션 안에서 검토하는 앱은 사용자 입력 9회째에 검토를 요청하고,
  미검토분이 남으면 15회째에 다시 알린다.
- 캐시 적중률은 검토 비용을 확인하는 지표다. 캐시 미스가 나도 검토를 마친다.
  어느 앱에서든 검토 후 남길 내용이 없으면 새 노트가 생기지 않는다.

**대장.** 운영 scope인 `00_Scope/Workbench/`는 엔진의 append-only 대장을
`_ledger/*.jsonl`에 둔다. scope 결속, 승인, 갱신, 퇴출이 여기에 기록된다. scope
기억도 이곳의 `_scope_memory/`에 있다. 이 파일들은 절대 손으로 고치지 않는다.

## 준비물

- **Python 3.11 이상.** 예시의 3.12는 설치한 버전으로 바꿔 쓴다. `python`으로 시작하는
  명령에서 필요하면 macOS/Linux는 `python3`, Windows는 `py -3.12`로 바꾼다.
- **Git.** 이 기기에 변경 이력을 남길 때 쓴다. 작성자 이름은 별칭을 써도 된다.
  원격 저장소는 선택 사항이다.
- **지원 앱 한 가지.** 이 안내서는 Claude Code와 Codex를 예로 든다.
  [Kiro IDE](#선택-kiro-연결), [OpenCode](#선택-opencode-연결), [Antigravity](#선택-antigravity-연결)도 같은 설치 마법사를 쓴다.

## 결정 변경 따라하기

가게의 환불 기한을 줄였다. 고객에게 예전 기한을 약속하는 문서는 어디에 남아 있을까? 개인 프로젝트에 OSK를 설치하기 전에 빈 보관함으로 확인할 수 있다.

**예제 보관함 준비.** Git, Python 3.11 이상, 로그인한 Claude Code CLI가 필요하다. 평소 쓰는 프로젝트 바깥 폴더에서 실행한다.

```sh
git clone --depth 1 --branch v7.3.0 https://github.com/lpaiu-cs/osk-system.git osk-demo
cd osk-demo
```

macOS/Linux에서는 `python3 -m venv .venv`를 실행한 뒤 `.venv/bin/python -m pip install -r _governance/_engine/requirements.txt`를 실행한다.

Windows PowerShell에서는 `py -3 --version`으로 Python 3.11 이상인지 확인한다. 이어서 가상환경을 만들고 의존성을 설치한다.

```powershell
py -3 -m venv .venv
.venv/Scripts/python.exe -m pip install -r _governance/_engine/requirements.txt
```

아래 내용을 `osk-demo` 폴더에 `demo-mcp.json`으로 저장한다. Windows라면 `command` 값은 `.venv/Scripts/python.exe`로 쓴다.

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

같은 폴더에서 Claude를 시작한다. 이 대화는 예제용 MCP 설정을 쓴다. 개인 원격 저장소나 훅, 백그라운드 작업을 설정할 필요가 없다.

```sh
claude --setting-sources project --strict-mcp-config --mcp-config demo-mcp.json
```

**같은 대화에서 다음 네 문장을 차례로 입력한다.** Claude가 물으면 `osk-demo` 도구 사용을 허용한다.

1. **결정을 기록한다.**

   > 가상의 가게 예제니까 대화 인용은 생략하고 osk-demo 도구를 써 줘. 전체 현황을 보고 검색한 뒤, 세션 키 refund-demo로 00_Scope/refund-demo에 프로젝트 첫 문서 refund-demo를 만들어 줘. 새 공간을 만드는 데 동의해. 이 프로젝트에 ‘환불 기한’이라는 별도 문서로 구매 후 30일 이내에 환불을 신청할 수 있다는 결정을 기록해 줘.

   프로젝트 첫 문서와, 본문에 **30일**이라고 적힌 결정 문서가 생긴다.

2. **결정을 근거로 고객 답변을 쓴다.**

   > ‘환불 안내 답변’ 문서를 만들고 “구매 후 30일 이내에 환불을 신청할 수 있습니다.”라고 적어 줘. ‘환불 기한’을 이 답변의 근거(derived-from)로 연결해 줘. 저장한 연결과 전체 현황의 rechecks 항목에 이 답변이 나오는지 보여 줘.

   답변의 근거가 `[[환불 기한]]`으로 표시된다. 재검토 목록이 비어 있으면 전체 현황에서 `rechecks` 항목이 생략된다. 이 단계에서 기대하는 결과다.

3. **결정을 바꾼다.**

   > 결제사의 접수 기한에 맞춰 구매 후 14일 이내로 환불 기한을 줄였어. 기존 ‘환불 기한’ 문서의 본문과 요약을 갱신해 줘. 안내 답변은 내가 검토할 수 있게 그대로 둬.

   두 문서를 열어 보면 결정에는 **14일**, 고객 답변에는 **30일**이 적혀 있다.

4. **어느 문서를 왜 다시 봐야 하는지 확인한다.**

   > OSK 전체 현황에서 다시 볼 문서와 그 이유를 찾아 줘. 두 문서를 읽고 지금 고객에게 어떤 약속을 하게 되는지 짚어 줘.

   `rechecks.items`에서 `node`는 `환불 안내 답변`, `target`은 `[[환불 기한]]`, `why`는 `Evidence changed`로 나온다. 고객에게는 현재 기한보다 16일 더 긴 환불을 약속하고 있다. 두 Markdown 파일은 `00_Scope/refund-demo/`에서 직접 열어 볼 수 있다.

   같은 결과를 직접 보려면 예제 폴더에서 `sh osk-cli.sh rechecks`를 실행한다. PowerShell에서는 `.\osk-cli.cmd rechecks`를 쓴다.

## 1단계: vault 만들기

[공식 v7.3.0 설치용 ZIP](https://github.com/lpaiu-cs/osk-system/releases/download/v7.3.0/osk-system-v7.3.0.zip)을 받는다.
GitHub의 **Code → Download ZIP**과 **Source code**는 개발용 소스 묶음이다.
[릴리스 페이지](https://github.com/lpaiu-cs/osk-system/releases)에서 더 새 판의
`osk-system-<태그>.zip`을 받았다면 2단계에서도 같은 태그를 쓴다.

1. Windows는 `C:/osk/vault`, macOS와 Linux는 `~/osk-vault`처럼 **새 폴더**에
   압축을 푼다. 이 폴더에서 터미널을 연다. `release.json`과 `_governance/`가 보이면
   `git init -b main`을 실행한다.
2. **변경 이력에 쓸 이름을 정한다.** 설치 파일에 `_governance/_engine/scripts/first_project.py`가
   있으면 아래 명령으로 이 저장소에 빠진 값만 채운다.

   ```bash
   python _governance/_engine/scripts/first_project.py --vault-identity --apply
   ```

   **v6.3.0**에서는 `git config --get user.name`과 `git config --get user.email`로
   확인한 뒤 값이 없는 항목에 해당하는 줄만 실행한다. 이 이름과 주소가 커밋 이력에 남는다.
   전역 Git 설정은 바뀌지 않는다.

   ```bash
   git config --local user.name "OSK User"
   git config --local user.email "osk@users.invalid"
   ```

3. **이 기기에 초기 상태를 기록한다.** 명령이 실패하면 멈춘다.

   ```bash
   git add -A
   git commit -m "Initialize osk-system v7.3.0"
   git log -1 --oneline
   ```

마지막 명령에서 커밋 한 건이 보이고 로컬 설치에서는 `git remote -v`에 아무것도
나오지 않는다. 기기가 고장 나면 노트와 변경 이력을 함께 잃을 수 있으니 별도 사본을 둔다.
여러 기기에서 쓰려면 [비공개 원격 저장소를 나중에 연결](OPERATE-AGENT.md#add-a-private-remote-later)해도
된다. 개인 보관함을 OSK 공개 저장소에 올리지 않는다.

## 2단계: 엔진 설치와 릴리스 기준선 기록

**2~4단계를 마법사로 진행한다.** 보관함 루트에서 실행한다. 예시는 Codex CLI용이다.
다른 앱은 `codex-cli` 자리에 `codex-desktop`, `claude`, `kiro`, `opencode`, `antigravity`를 넣는다.
여러 앱은 `--harness`를 반복한다. v6.3.0에서는 두 Codex 앱 모두 `codex`를 쓴다.

```bash
python _governance/_engine/scripts/setup.py --harness codex-cli --interactive
```

마법사가 `.venv`를 만들고 의존성을 설치한다. v7.3.0부터 새 보관함의 첫 기기에서
정기 실행 질문에 Enter를 누르면 매일 현지 시각 09:00에 검토하도록 등록한다.
앱이 닫혀 있어도 구독 사용량을 쓸 수 있다. 건너뛰려면 `off`를 입력하거나
설치 명령에 `--no-schedule`을 붙인다. Git 동기화 질문에서 Enter를 누르면 건너뛴다.

기존 정기 실행 명령이 있으면 그대로 쓴다. 두 앱을 모두 선택했고 실행할 수 있다면
기본은 Codex 단독이다. Claude Code만 쓰려면 `claude`, Codex 사용량 한도에 따라
Claude로 전환하려면 `auto`를 고른다. 새 명령을 만들 때는 앱마다 모델과 추론 강도를 묻는다.
Enter를 누르면 현재 사용자 설정을 쓰고, 빈 항목은 권장값으로 채운다.
Codex는 GPT-6.2 Sol과 high, Claude Code는 Sonnet 5.6과 xhigh를 권장한다.
선택한 값은 정기 실행 명령에 저장된다. 등록할 수 없으면 앱 설치를 계속하고 이유를 알린다.
추가 기기 연결과 재설치, 갱신은 기존 선택을 유지한다. 나중에 정기 실행을 켜는 방법은
[설치 도구](SETUP.md#설치-도구-setup)에 있다.

지원 앱의 백그라운드 대화 검토는 별도로 기본 활성화된다. Claude Code와 Codex는 답변 뒤
24시간에 한 번까지 밀린 대화 한 건도 검토할 수 있다. `--no-fork`를 붙이면 세션 안에서
검토하고 밀린 대화의 추가 검토는 꺼진다.

설치하려는 판본과 `release.json`의 판본이 일치하는지 확인한다. 계획을 검토하고
`Apply this plan?`에 `y`로 답하면 변경할 설정 파일을 백업하고, 그 판본의 초기 기준선을
기록한 뒤 선택한 앱에 MCP 서버와 훅 세 개를 등록한다. `Next step`에 나온
안내(Codex 훅 신뢰 등)를 따르고 [5단계](#5단계-첫-세션)에서 첫 작업 폴더를 열어
연결을 확인한다. 자세한 내용은 [설치 도구](SETUP.md#설치-도구-setup) 절을 본다.

바로 설치하려면 `--interactive` 대신 `--apply`를 쓴다. 두 옵션을 모두 빼면 계획만 본다.
첫 설치 전에는 `.venv`가 없다는 안내만 나올 수 있다. v6.3.0 등 구버전에서 종료코드 2와
`approval_required: true`가 나오면 계획을 읽고 동의할 때만 한 시간 안에 같은 명령을
한 번 더 실행한다. 새 버전에서도 등록 해제는 이 확인 절차를 거친다.

**수동 설치 방법.** 마법사를 썼다면 5단계로 건너뛴다.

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

`PYTHONPATH`는 터미널을 닫으면 사라진다. 새 터미널에서 `osk.cli`나 `osk.update`를
실행하기 전에는 다시 설정하고, 둘 다 vault 루트에서 실행한다. MCP 서버와 훅에는
필요 없다.

**확인:** `validate`가 출력하는 JSON이 `"verdict": "PASS"`로 끝난다.

이제 릴리스 기준선을 기록한다. 갓 clone한 저장소에는 파일이 어느 릴리스에서 왔는지
기록이 없다. 이것을 기록해 두어야 이후의 갱신이 릴리스 파일과 로컬 수정을 구별한다.
갱신기는 대조하려고 GitHub에서 릴리스를 내려받는다.
설치하려는 판본과 보관함 `release.json`의 판본이 같은지 확인하고 예시의 `v7.3.0`을
그 판본으로 바꾼다. `--apply`를 빼면 통치 구획(`_governance`)을 포함한 변경을 미리 본다.

macOS/Linux:

```bash
.venv/bin/python -m osk.update --to v7.3.0 --apply
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.update --to v7.3.0 --apply
```

새 설치에서 릴리스와 내용이 같은 파일은 `rebaseline`에 올라가고 기준선만 기록된다.
새 갱신기는 검토할 예외가 없는 정식 릴리스를 한 번에 적용한다. v6.3.0 갱신기 등에서
종료코드 2와 `"approval_required": true`가 나오면 계획을 읽고 동의할 때만
한 시간 안에 같은 명령을 한 번 더 실행한다.
[최신 릴리스로 갱신하기](#최신-릴리스로-갱신하기)를 참고한다.

같은 갱신이 `_governance`를 보호영역으로 지정한다. 깨끗한 clone의 계획에는
`governance.protect`가 `"establish"`로 나오고, 확인한 적용은
`"governance_protected": "established"`를 보고한다. 통치 파일이 릴리스와 다르면
계획에 `"protect": "withheld"`와 차이 파일의 `unattested`가 나오고, 갱신은 그 구획을
보호하지 않은 채 남긴다. 해당 파일을 검토한 뒤 직접 지정한다.

macOS/Linux:

```bash
.venv/bin/python -m osk.cli protect _governance
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.cli protect _governance
```

터미널에서 직접 `y`로 확인한다. 현재 파일이 초기 승인본이 된다.

기준선은 `00_Scope/Workbench/_ledger/update.jsonl`에 기록된다. 이 기기에 직접 커밋한다.
자동 커밋을 선택했다면 데몬에 맡길 수 있다.

```bash
git add -A
git commit -m "Record osk release baseline"
```

**확인:** `.venv/bin/python -m osk.update`의 `current`가 선택한 버전을 가리킨다
(위 예제에서는 `v7.3.0`).
Windows에서는 `.venv\Scripts\python.exe -m osk.update`를 쓴다. `git status`는
깨끗하다. `osk.cli status`가 `"protected_regions": {"_governance": "clean"}`을
보여 준다.

## 3단계: Claude Code 연결

Codex만 쓴다면 이 단계는 건너뛴다.

**3a. MCP 서버를 user scope로 등록한다.** 그래야 모든 프로젝트에서 쓸 수 있다.

macOS/Linux:

```bash
claude mcp add --scope user osk-system -- <vault>/.venv/bin/python <vault>/_governance/_engine/mcp_server.py --harness claude
```

Windows (PowerShell):

```powershell
claude mcp add --scope user osk-system -- <vault>/.venv/Scripts/python.exe <vault>/_governance/_engine/mcp_server.py --harness claude
```

**확인:** `claude mcp list`에 `osk-system: … - ✔ Connected`가 보인다.

**3b. 훅을 등록한다.** MCP 서버는 에이전트에게 도구를 줄 뿐, 훅을 설치하지는
않는다. 아래 세 이벤트를 `~/.claude/settings.json`(Windows:
`%USERPROFILE%\.claude\settings.json`)의 `"hooks"` 객체에 넣는다. 파일이 없으면
만든다. 이미 훅이 있다면 바꿔치지 말고 그 옆에 항목을 추가한다. Windows에서는 세
명령 모두 `.venv/bin/python`을 `.venv/Scripts/python.exe`로 바꾼다.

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

같은 스크립트가 Claude Code와 Codex를 함께 맡는다. 두 파일 이름에 붙은 `claude_`는
예전 이름이 남은 것이다.

Claude Code도 갈라진 대화를 `fork`로 시작한다. 예전에 등록한 `SessionStart`의 `matcher`에
`fork`가 없으면 갈라진 대화는 시작 기억을 받지 못한다. `setup.py --harness claude`로 계획을
보고 적용한다.

**확인:** 먼저 프로젝트 저장소 하나에서 세션 시작 훅을 손으로 실행해 본다. 그곳의
새 세션이 받을 내용이 출력된다. Windows에서는 Git Bash에서
`.venv/Scripts/python.exe`로 실행한다. PowerShell은 파이프로 넘기는 텍스트 앞에
BOM(byte-order mark)을 붙일 수 있는데, 훅은 그것을 거부한다.

```bash
cd ~/code/my-app
echo '{"session_id":"hook-test"}' | <vault>/.venv/bin/python <vault>/_governance/_engine/scripts/hooks/claude_session_start.py
```

출력은 `[osk session start — session=\"my-app\"]`이 든 JSON 한 줄이다. 키 `my-app`으로
세션이 시작됐다는 뜻이다. 지어낸 세션 ID로 실행했으므로 끝에
`native harness/transcript unavailable` 진단이 붙는데, 예상된 결과다. 그다음 Claude
Code 세션을 **새로** 시작한다. 훅은 시작할 때만 읽히기 때문이다. `/hooks`에 osk
항목 셋이 보인다.

## 4단계: Codex 연결

Claude Code만 쓴다면 이 단계는 건너뛴다.

**4a. MCP 서버를 등록한다.**

macOS/Linux:

```bash
codex mcp add osk-system -- <vault>/.venv/bin/python <vault>/_governance/_engine/mcp_server.py --harness codex
```

Windows (PowerShell):

```powershell
codex mcp add osk-system -- <vault>/.venv/Scripts/python.exe <vault>/_governance/_engine/mcp_server.py --harness codex
```

이 명령은 `~/.codex/config.toml`에 `command`와 `args`를 담은
`[mcp_servers.osk-system]` 테이블을 추가한다. Codex는 TOML을 읽으므로
`public-docs/mcp.json.example`을 이 파일에 붙여 넣지 않는다.

**확인:** `codex mcp list`에 `osk-system`이 `enabled` 상태로 보인다.

**4b. 훅을 등록한다.** 위치는 `~/.codex/hooks.json`(Windows:
`%USERPROFILE%\.codex\hooks.json`)이다. 파일이 이미 있다면 덮어쓰지 말고 이벤트
목록에 이 항목들을 추가한다. Windows에서는 여기서도 `.venv/Scripts/python.exe`를
쓴다.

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

Codex는 사이드 챗과 일반 분기 대화를 `fork`로 시작한다. `hooks.json`과 `config.toml`의
`[hooks]` 표를 함께 확인한다. 기존 osk 등록에 `fork`가
빠졌다면 기존 묶음은 그대로 두고 같은 명령에 `"matcher": "fork"`를 지정한 묶음을
`SessionStart` 목록 끝에 하나만 추가한다. 어느 한 파일에라도 `fork`가 있으면 이 단계는 건너뛴다.
`fork`만 등록돼 있으면 설치 도구로 일반 대화에 필요한 원인만 추가한다.
Codex는 새로 추가되거나 바뀐 훅 정의를 사용자가 신뢰하기 전까지 건너뛴다. Codex를
시작해 `/hooks`에서 설치 도구가 나열한 항목의 명령을 확인하고 신뢰한다.
`SessionStart (fork)`만 추가됐다면 해당 항목만 검토한다. 새 대화에서 변경 사항을 확인한다.

`codex features list`에서 `hooks`가 `true`인지 확인한다. Codex에서도 3b처럼
훅을 손으로 실행하면 저장소의 프로젝트 키를 볼 수 있다.

**두 호스트를 한 번에 확인:** 각 호스트에서 새 세션을 한 번 연 뒤, `PYTHONPATH`를
설정한 채(2단계) vault 루트에서 `doctor`를 실행한다: `.venv/bin/python -m osk.cli doctor`,
Windows는 `.venv\Scripts\python.exe -m osk.cli doctor`. Claude Code와 Codex마다 MCP와
세 훅이 이 vault를 가리키는지, 훅마다 이 기기에서 마지막으로 불린 시각, 세션 시작 뒤
에이전트가 `overview`를 불렀는지를 보인다. Codex에서는 `doctor`가 지정한 이벤트와
matcher를 확인한다. 실행 기록만으로 신뢰 여부를 판단할 수는 없다. `MCP attribution`이
나오면 도구 권한은 그대로 두고 서버 인자가 `mcp_server.py --harness codex`로 끝나는지
확인한다. 인자를 수정했다면 Codex 재시작 후 5단계에서 연결을 확인한다. `doctor`는 읽기만 한다.

## 5단계: 첫 세션

**작업 폴더 하나를 준비한다.** 기존 프로젝트 폴더가 있다면 아래 폴더 생성 명령을
건너뛰고 그 폴더에서 새 대화를 연다.
없다면 `Study`처럼 주제 이름을 하나 정하고 보관함과 다른 저장소 바깥에 **새 폴더**를 만든다.
설치 파일에 도우미가 있으면 보관함 루트에서 아래 명령을 실행한다. 도우미가 이름이
겹치는지 확인하고 새 폴더와 첫 커밋을 만든다. `--apply`를 빼면 계획만 본다.

```bash
python _governance/_engine/scripts/first_project.py --project "$HOME/Study" --apply
```

**v6.3.0**에서는 쓰지 않는 폴더 이름을 고른다. 보관함에서
`sh osk-cli.sh routing show --project Study`(PowerShell은
`.\osk-cli.cmd routing show --project Study`)를 실행한다. 연결된 scope가 있으면
다른 이름을 고른다. `mkdir "$HOME/Study"`, `cd "$HOME/Study"`, `git init -b main`을
차례로 실행하고 오류가 나면 멈춘다. 이 폴더에서도 [1단계의 작성자 설정](#1단계-vault-만들기)을
확인한다. `git commit --allow-empty -m "Start Study"`를 실행한 뒤 `git log -1 --oneline`으로
첫 커밋을 확인한다.

**해당 폴더에서 새 대화 하나를 연다.** 아래 예시의 `my-app`은 `Study` 등 시작 훅이
알려주는 프로젝트 키로 바꿔 쓴다.

**자동 포착 확인.** 첫 메시지로 **Verify OSK activation**을 보낸다. 에이전트가 시작 훅에서
받은 일회용 값으로 `overview`를 호출한다. 도구 사용 허가를 요청하면 허용한다.
답변이 끝나면 vault 루트에서 다음 명령을 실행한다.

```bash
python _governance/_engine/scripts/setup.py doctor --harness codex --verify
```

앱에 따라 `codex` 자리에 `claude`, `kiro`, `opencode`, `antigravity`를 쓴다.
**새 대화에서 “MCP verified”를 확인하고 명령의 종료 코드가 0이면**
같은 대화에서 세 훅이 모두 실행되고 에이전트가 MCP를 호출했으며 OSK가 완료된
첫 턴을 포착했다는 뜻이다. 포착 대기 중이면 잠시 뒤 같은 명령을 다시 실행한다.

빠진 단계가 있으면 “OSK 점검해 줘”라고 요청한다. 사용자가 동의하면 에이전트가
[선택한 앱의 누락된 훅만 복구](OPERATE-AGENT.md#restore-missing-hooks)할 수 있다.
앱에서 신뢰 여부를 물으면 직접 확인한 뒤 새 대화에서 다시 검증한다.

**첫 기억을 남겨 본다.** 검증한 대화에서 실제로 남기고 싶은 결정을 하나 말한다.
예를 들면 “저녁 7시에 공부를 시작하기로 했어. 이 결정을 기억하고 저장한 노트를 찾아서 보여 줘.”
에이전트가 저장한 노트를 다시 읽는지 확인한다. 아래는 소프트웨어 프로젝트를 예로 든 상세 절차다.

아래 예시 프롬프트는 영어로 적었다. 6번의 터미널 확인이 영어 검색어 `test suite`로
노드를 찾기 때문이다. 한국어로 요청해도 되며, 그때는 4번과 6번의 검색어를 노드에
실제로 적힌 낱말로 바꾼다.

**훅이 에이전트에게 건네는 말.** 아직 결속이 없는 저장소라면 세션 시작 문구는
이렇게 시작한다.

```text
[osk session start — session="my-app" · conversation="claude/<conversation ID>"]
…
Call `overview(session="my-app")` once before you write your first node in this session … No scope binding yet. Do not guess the destination …
```

프로젝트 키가 `my-app`이니 노드를 처음 쓰기 전에 `overview`를 한 번 부르고, 아직 scope 결속이
없으니 쓸 곳을 짐작하지 말고 프로젝트부터 확인하라는 지시다. `conversation`은 이 대화의 이름이다
(Codex에서는 `codex/…`). 에이전트가 턴을 인용할 때 `cite_round`에 이 값을 넘긴다.

`[osk review warning …]`이 뜨면 현재 대화 안에서 검토하는 이유를 읽어 본다.

scope가 결속되기 전에도 이 대화의 턴은 추적된다 — 추적은 vault에 아무것도 쓰지 않는다.
남길 것이 나오면 대화 검토가 소속 scope를 정하고(시행령 §3 9항), 그 대화의 첫 인용이 착지를
고정한다. 주된 scope가 정해지기 전에는 쓸 때마다 `space`를 지정한다.

1. **둘러보기.** 프롬프트:

   ```text
   Call the osk overview tool with this session's key and show me the result.
   ```

   **확인:** 새 vault라면 결과에 `"clusters": []`와 `"session_scope": null`이
   보인다.

2. **프로젝트의 scope 만들기.** 프롬프트:

   ```text
   Search osk for "my-app" first. Then create this project's scope in osk: a hub node titled
   "my-app" in space "00_Scope/my-app", with a one-line summary and a short description of the
   project. Use this session's key.
   ```

   v5.6부터 에이전트는 한 세션에서 새 노드를 쓰기 전에 `search`를 한 번은 불러야 한다 — 다른
   scope의 비슷한 노드부터 찾게 하려는 것이다. 새 vault라면 검색 결과가 비어 있으며, 그것이
   정상이다. 에이전트가 검색을 건너뛰면 `create_node`가 요청을 거절한다.
   `Call search on this topic before creating a node`라는 메시지를 받으면 검색한 뒤
   같은 요청을 다시 보낸다.

   검색한 뒤의 첫 시도도 일부러 거부되며, 이런 메시지가 나온다.

   > `00_Scope/my-app` does not exist yet. … will create a new cluster

   새 최상위 군집을 만드는 요청이니 그 신설이 규칙이 맡긴 것인지 확인한 뒤, 한 시간
   안에 같은 요청을 다시 보내라는 뜻이다. 노드를 써서 이 세션의 소속 scope를 여는 것은
   허용되므로(시행령 §3 9항) 에이전트가 같은 요청을 다시 보낸다. 에이전트가 대신 물어보면
   이렇게 답한다.

   ```text
   Yes, create it. Send the same request again.
   ```

   **확인:** 결과에 `"ok": true`, `"path": "00_Scope/my-app/my-app.md"`,
   `"bound_scope": "my-app"`이 보인다.

3. **기록하기.** 프롬프트:

   ```text
   Record in osk, as its own node in 00_Scope/my-app, that the test suite runs with `make test`.
   ```

   주된 scope를 정할 때까지 `space="00_Scope/my-app"`을 지정한다. 엔진은
   허브 본문 끝에 `- [[제목]]` 줄을 더해 새 노드를 연결한다.

   **확인:** 결과에 `"ok": true`와 `"placed": ["my-app"]`이 보인다. 이번에는
   `bound_scope`가 `null`이다 — 새로 생긴 결속만 알려 주는 필드이기 때문이다.

4. **찾아서 읽기.** 프롬프트:

   ```text
   Search osk for "test suite", then read the node you found and quote its body.
   ```

   **확인:** `search`는 노드의 제목과 요약을 돌려준다. `read_node`는 `body`와
   `hash`를 돌려준다. 그 hash는 본문 전체를 바꿀 때만 필요하고, 작은 수정은
   `old_text`와 `new_text`로 한다.

5. **scope 기억에 배울 점 남기기**(선택). 프롬프트:

   ```text
   Add one line to the osk scope memory for 00_Scope/my-app: "Tests run with make test."
   ```

   **확인:** 결과에 `"ok": true`와 `"limit": 1500`이 보인다.

6. **터미널에서 확인하기.** `PYTHONPATH`를 설정한 채 vault 루트에서 실행한다.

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

   **확인:** 폴더에 허브와 새 노드가 보이고, 에이전트가 턴을 한 번이라도
   인용했다면 vault 루트에 `_cited/`가 생긴다. `search`가 새 노드를 돌려준다. `sm show`는
   scope 기억에 넣은 줄을 출력한다. 아직 결속되지 않은 키이거나 scope 기억이 아직 비어 있다면
   `sm show`는 아무것도 출력하지 않고 0으로 끝나는데, 오류가 아니다.

새 파일은 `git add -A`와 `git commit`으로 커밋하거나 동기화 데몬에 맡긴다.
5번에서 한 줄을 남겼다면 `my-app`의 다음 세션은 그 scope 기억을 받고 시작한다.
주입되는 블록은 `[osk scope memory — 00_Scope/my-app · N/1500 characters · M free]`로
시작한다. 1,500자 가운데 N자를 썼고 M자가 남았다는 뜻이다.

### 결속된 scope란

- 결속은 `00_Scope/Workbench/_ledger/routing.jsonl`의 행으로, 프로젝트 키 `my-app`을
  scope `my-app`에 잇는다. 한 프로젝트는 여러 scope에 결속될 수 있고 그중 하나가 주된
  scope다 — `space`를 뺀 쓰기가 가는 곳. 주된 scope는 대화 검토의 소속 판정이나
  `routing primary`가 지정한다(v5.2 전의 결속은 주된 scope로 읽는다).
- 그 키로 하는 이후의 쓰기는 `space` 인자 없이도 주된 scope에 착지한다. 노드, scope
  기억이 그렇고, 인용한 대화 턴은 루트 `_cited/`에 남는다. 그 저장소의 어느 대화·기기·
  워크트리에서 왔든 같다.
- 다른 scope에 쓰려면 `space`를 명시하면 되며, 그 scope도 프로젝트 키의 결속 집합에
  더해진다. 한 프로젝트를 넘어 쓸모 있는 지식은 `00_Domain/`에, 자신에 관한 지식은
  `00_Person/`에 둔다. 이 두 곳에는 어느 세션이든 쓸 수 있다.
- 결속을 조정할 때는 `routing bind`·`routing unbind`·`routing primary`를 쓴다. 여러
  저장소가 scope 하나를 함께 쓸 수도 있다 — 저장소마다 첫 쓰기에 같은 `space`를
  주면 된다.
- 대화 ID를 키로 쓰지 않는다. UUID 모양의 키는 `one-off conversation ID`라는 문구와 함께
  거부된다. 다음 대화가 그 기억을 다시 찾을 길이 없기 때문이다.

### 자주 보게 될 훅 메시지

| 시작 문구 | 뜻 |
|---|---|
| `[osk session start — session="…" · conversation="…"]` | 세션 시작. 프로젝트 키와 이 대화의 `<하네스>/<ID>`(`cite_round`에 넘기는 값)를 보여 주고 에이전트에게 `overview`를 부르라고 한다. `No scope binding yet`이 붙으면 아직 결속 전이다. |
| `[osk scope memory — 00_Scope/… · N/1500 characters · M free]` | scope 기억. 1,500자 중 쓴 글자 수와 남은 글자 수, 이어서 hash와 전문이 나온다. |
| `[osk review warning — <reason>. …]` | 적힌 이유로 백그라운드 fork 검토가 돌지 않는다. 검토는 이 세션 안에서 user 턴 9와 15에 이뤄진다. fork 검토를 설정하지 않았다면 정상이다. |
| `[osk conversation review — …]` | fork 검토가 켜져 있다. 성공한 최종 답변 9회마다 한 번씩 돈다. |
| `[osk review cadence — user turn N]` | 검토할 때가 됐다. 9턴에는 에이전트가 다음 도구 호출에 검토를 함께 싣는다. 15턴에는 한 턴을 통째로 검토에 써도 된다. |
| `[osk capture pending — <error>. …]` | 이 대화의 턴 추적이 막혔다. 대기와 계수는 유지되고 9·15턴에는 평소대로 검토 문구가 실린다. 계속되면 CLI `status`의 `capture_blocked`를 본다. |
| `[osk conversation integration pending — …]` | 이 대화의 검토 대기열과 에이전트에게 주는 지시. |
| `[osk reference and organization review]` | 이 scope 노드들의 링크와 허브를 정돈하는 작업. |
| `[osk tidy — …]`, `[osk tidy work overdue — …]` | 처분을 기다리는 퇴출된 scope 기억 줄. `overdue`는 가장 오래된 항목이 14일을 넘겼다는 뜻이다. |
| `[osk scope memory recovery pending — …]` | scope 기억이 상한에 닿았다. 에이전트가 항목을 정리하거나 노드로 옮겨야 한다. |
| 새 버전 안내 | 새 버전이 나왔다. [업데이트](#최신-릴리스로-갱신하기) 전에 변경 내용을 물어볼 수 있다. |
| 지난 점검에 대한 경고 | 작업은 계속할 수 있다. 문제를 고치려면 “OSK 정리해 줘”라고 요청한다. |
| 답변 저장에 대한 경고 | 원래 대화를 지우지 말고 그 대화에서 “이 대화 추적을 점검해 줘”라고 요청한다. |
| 앱 연결에 대한 경고 | “OSK 사용 현황 보여 줘”라고 하면 앱별 연결 상태와 필요한 조치를 볼 수 있다. |
| `diagnostic`이 든 문구 | 훅의 한 단계가 실패했다. 작업은 계속되며, 무엇도 완료로 처리되지 않았다. [문제 해결](#문제-해결)을 본다. |

## 자주 쓰는 명령

`PYTHONPATH`를 설정한 채 vault 루트에서 실행한다. 각 명령 앞에
`.venv/bin/python -m osk.cli`를, Windows에서는 `.venv\Scripts\python.exe -m osk.cli`를
붙인다. vault 루트의 런처를 써도 된다 — 둘 다 대신 설정한다: `sh osk-cli.sh validate`
(Windows: `.\osk-cli.cmd validate`). `update`도 받는다.

| 명령 | 쓰임 |
|---|---|
| `validate` | vault 전체를 검사한다: 노드 계약, 링크, 대장. `"verdict": "PASS"`가 나와야 한다. |
| `status` | 보호영역(`clean` 또는 `pending`), 미처분 퇴출, scope 기억 복구 상태를 본다. |
| `search "<검색어>"` | 노드를 검색한다. 인용 기록은 검색되지 않는다. |
| `sm show --session <키>` | scope 기억을 출력한다. |
| `tidy list` | 아직 처분하지 않은 퇴출된 scope 기억 줄을 나열한다. |
| `integration list` | 대화 밖의 일괄 실행이 맡을 검토를 나열한다: 검토하지 않은 첫 요청이 12시간을 넘긴 대화의 미검토 턴(이 기기의 원본 전사에서 읽는다), 이전 릴리스가 `_raw/`에 저장한 라운드, 저장 라운드 정정으로 다시 연 검토. 그 전에는 대화가 자기 턴을 스스로 검토한다. |
| `protect <폴더>`, `approve <폴더>`, `revert <폴더>` | 폴더를 보호하거나, 대기 중인 변경집합을 승인하거나 반려한다. `[y/N]`으로 묻고, 대화형 단말이 아니면 실행을 거부한다. |
| `fork doctor` | fork 검토가 돌 수 있는지 점검한다. 읽기 전용이다. |
| `doctor` | 앱 연결과 훅 등록·실행 기록을 읽기만 한다. |
| `doctor --vault` | 노트와 남은 이행·검토를 점검하고 결과를 이 기기에 기록한다. 새 판에서는 앱별 활동과 백업 흔적도 보여 준다. 다른 곳에 남긴 사본은 별도로 확인한다. |
| `doctor --migrate --plan` | 옮길 자료와 바뀔 형식을 미리 본다. |
| `doctor --repair --plan` | 고칠 관측 절과 해제할 백그라운드 검토 차단을 미리 본다. |

**먼저 `doctor --help`에서 `--plan` 지원 여부를 확인한다.** 지원하는 판에서
이행·수리 명령에 `--plan`을 빼면 **즉시 적용한다.** 출처를 확인할 수 없는 줄은
`doctor --repair unsourced`를 명시할 때만 본문으로 옮겨 근거에서 제외한다.
이 변경은 `doctor --repair unsourced --plan`으로 미리 본다.

v6.3.0에서는 `doctor --vault`로 점검한다. 변경을 원하면 설치된 판의 안내를 따른다.
승인을 요청하며 종료코드 2로 멈췄다면 먼저 계획을 검토한 뒤 같은 명령을 다시 실행한다.

## 선택: Kiro 연결

Kiro도 세 훅과 대화 전사를 쓴다. 구독 fork는 없어서, 대화 검토는 백그라운드 fork 대신
세션 안에서 9·15턴으로 한다. 2단계의 `setup`은 이 기기에 Kiro(`~/.kiro` 폴더나 PATH의
`kiro`)가 있으면 Kiro도 잇는다. 손으로 할 때는 아래 두 단계다. 파일 내용은
[SETUP](SETUP.md)의 'Kiro에 잇는다'에 있다.

**Ka. MCP 서버를 등록한다.** `~/.kiro/settings/mcp.json`의 `mcpServers`에
`osk-system` 항목을 더한다. Kiro에는 등록 CLI가 없다.

**Kb. 훅을 등록한다.** `~/.kiro/hooks/osk-system.json`에 SessionStart·
UserPromptSubmit·Stop 훅 세 개를 둔다. 명령은 3b와 같은 스크립트를 부른다.

Kiro는 **신뢰한 작업 폴더에서만** 훅을 돌린다. 프로젝트 폴더를 신뢰한 뒤
[5단계](#5단계-첫-세션)에서 `--harness kiro`로 자동 포착을 확인한다.

## 선택: OpenCode 연결

OpenCode 2를 지원한다. OpenCode 1의 플러그인은 2에서 돌지 않으며, OSK도 OpenCode 1은
지원하지 않는다. Kiro처럼 백그라운드 fork가 없어 대화 검토는 세션 안에서 9·15턴으로 한다.

**Oa. `setup`을 실행한다.** OpenCode에는 명령을 부르는 훅이 없다. `setup`이
`~/.config/opencode/plugins/osk-system/`에 작은 플러그인을 두고, 그 플러그인이 세 훅을 부르고
MCP 서버를 등록한다. 2단계의 `setup`은 이 기기에 OpenCode(`~/.config/opencode` 폴더나 PATH의
`opencode`)가 있으면 함께 잇는다. 사용자의 `opencode.json(c)`와 다른 플러그인은 고치지 않는다.
거기에 이미 `osk-system`을 등록했다면 OpenCode가 도는 동안에는 플러그인의 등록을 쓴다. 꺼 둔
등록은 꺼진 채로 둔다.

그다음 [5단계](#5단계-첫-세션)에서 `--harness opencode`로 자동 포착을 확인한다. 플러그인이
하는 일은 [SETUP](SETUP.md)의 'OpenCode에 잇는다'에 있다.

OSK의 시작 기억은 OpenCode에 사용자 메시지와 함께 저장된다. **`opencode session export`로
내보낸 파일에도 들어간다.** 빼려면 `--sanitize`를 붙이고, 대화를 공유하기 전에 내용을 확인한다.

## 선택: Antigravity 연결

Antigravity(2.0 앱)도 세 훅과 대화 전사를 쓴다. `agy` CLI를 연결하지 않으면 Kiro처럼
세션 안에서 9·15턴으로 검토하며, v6.2부터 `.osk/response-growth.json`에 `agy` CLI를
등록하면 Stop 9회마다 원본 모델과 동일한 모델로 격리된 새 세션 백그라운드 대화 검토를
수행한다. KV 캐시를 승계하지 않으며 실행 조건이 맞지 않으면 세션 안에서 검토한다.
`~/.gemini/config` 폴더만으로 사용 앱을 알 수 없다. Antigravity 앱을 쓸 때
`setup`에서 `--harness antigravity`를 고른다. 손으로 할 때는 아래 두 단계다. 파일 내용은 [SETUP](SETUP.md)의
'Antigravity에 잇는다'에 있다.

**Aa. MCP 서버를 등록한다.** `~/.gemini/config/mcp_config.json`의 `mcpServers`에
`osk-system` 항목을 더한다. Antigravity에는 등록 CLI가 없다.

**Ab. 훅을 등록한다.** `~/.gemini/config/hooks.json`의 `osk-system` 이름 아래에
SessionStart·PreInvocation·Stop 훅 세 개를 둔다. 명령은 3b와 같은 스크립트를 부른다.
Windows에서는 명령을 따옴표 없이 쓰므로 Python과 vault 경로에 공백과 `&` 같은 cmd
특수문자가 없어야 한다.

[5단계](#5단계-첫-세션)에서 `--harness antigravity`로 자동 포착을 확인한다.

## 선택: Obsidian으로 vault 둘러보기

그래프가 인용 기록이나 통치 파일 없이 지식 노드만 보여 주게 할 수 있다. 먼저
변경을 미리 본 뒤 적용한다. Obsidian이 이 vault를 열고 있다면 먼저 닫는다 —
Obsidian도 그래프를 쓰는 동안 같은 설정 파일을 직접 고쳐 쓴다.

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

**확인:** 두 번째 명령이 `"applied": true`를 출력한다. 바뀌는 파일은
`.obsidian/graph.json`이고, 이 파일은 이 기기에만 남는다(Git이 무시한다). 그
파일이 이미 있었다면 이전 판이 `.obsidian/graph.before-osk-<해시>.json`으로 옆에
저장된다. 이 백업은 Git이 무시하지 않으므로 `git add -A`와 동기화 데몬이 함께
커밋한다.

그다음 Obsidian에서 *Open folder as vault*로 `<vault>` 폴더를 보관함으로 연다.

## 선택: Git으로 vault 동기화하기

동기화는 기본적으로 꺼져 있다. 켜면 데몬이 15분마다 `main`에 변경 사항을 커밋한다.
원격 저장소가 없는 경우 이력도 이 기기에만 남으므로 기기를 잃으면 복구할 수 없다.

[비공개 원격 저장소](OPERATE-AGENT.md#add-a-private-remote-later)를 연결하면
`origin main` 위로 rebase한 뒤 push한다. 노트와 함께 인용한 대화도 전송될 수 있으므로
본인 소유의 비공개 저장소를 쓴다. 실행 가능한 OSK 갱신 파일도 동기화되므로
신뢰하는 기기와 계정에만 쓰기 권한을 준다.

- 원격 동기화를 선택했을 때만 Git이 묻지 않고 push할 수 있도록 설정한다.
- 데몬이 쓰는 환경 변수 `SYNC_ENABLED=1`은 설치 도구가 설정한다.
- 데몬은 `sync_daemon.py`의 **절대 경로**로 시작한다. `osk.update`는 그 경로로
  데몬을 찾아 다시 띄우므로, 상대 경로로 시작한 데몬은 찾지 못한다.

**설치 도구를 쓸 때**는 2단계의 앱 선택 옵션을 유지한다.
`python _governance/_engine/scripts/setup.py --harness codex --sync`로 계획을 본다.
원격이 없으면 `--apply`를 붙여 로컬 커밋 서비스를 등록한다. 원격을 쓸 때는
`sync.origin`과 `sync.push`의 **모든 주소**가 자신의 비공개 저장소인지 확인한다.
원격이 새로 생겼거나 바뀌었다면 `--apply --sync-targets ID`를 붙인다. `ID`에는 검토한
`sync.targets_id` 값을 그대로 쓴다. 주소가 달라지면 다시 확인한다.
이 값이 없는 v6.3.0 등 구버전은 `--sync --apply`로 대상 전체를 확인하고 동의할 때만
같은 명령을 반복한다. [설치 도구](SETUP.md#설치-도구-setup)가 이 기기에 서비스를
등록해 띄운다. 아래는 같은 일을 손으로 하는 절차다.

먼저 한 번만 돌려 본다.

macOS/Linux:

```bash
SYNC_ENABLED=1 .venv/bin/python <vault>/_governance/_engine/sync_daemon.py --once
```

Windows (PowerShell):

```powershell
$env:SYNC_ENABLED = "1"
.venv\Scripts\python.exe <vault>/_governance/_engine/sync_daemon.py --once
```

**확인:** `ok`가 출력된다. 커밋되지 않은 변경이 있었다면 로컬 이력에서
`sync: <날짜> <시각> (daemon)` 커밋을 볼 수 있다. 원격이 연결돼 있다면 그곳에도 남는다.
변수 없이 실행하면 데몬은 `Sync disabled — set SYNC_ENABLED=1 …`을 내고 끝난다.

데몬을 백그라운드에서 계속 돌리려면:

- **macOS (launchd):**

  ```bash
  cp _governance/_engine/scripts/launchd/com.ltm-vault-daemon.plist.example ~/Library/LaunchAgents/com.example.ltm-vault-daemon.plist
  # Edit the copy: replace <REPO> with your vault path and <HOME> with your home directory.
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.ltm-vault-daemon.plist
  launchctl list | grep ltm-vault-daemon
  ```

  복사본에서 `<REPO>`는 vault 경로로, `<HOME>`은 홈 디렉터리로 바꾼다. 로그는
  `~/Library/Logs/ltm-vault-daemon.log`에 남는다. 템플릿의 `PATH`는 Apple silicon의
  Homebrew(`/opt/homebrew/bin`)를 가정하므로, Intel Mac에서는 `/usr/local/bin`을
  쓴다. 멈추려면 `launchctl bootout gui/$(id -u)/com.example.ltm-vault-daemon`을
  실행한다. plist에서 `SYNC_ENABLED`만 지우면 안 된다 — 데몬이 종료하고 launchd가
  다시 띄우기를 끝없이 되풀이한다.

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

  복사본의 `<REPO>`는 모두 vault 경로로 바꾼다. 로그는
  `journalctl --user -u ltm-vault-daemon -f`로 읽는다. 멈추려면
  `systemctl --user disable --now ltm-vault-daemon.service`를 실행한다.
  `SYNC_ENABLED` 줄만 지우면 안 된다 — 데몬이 종료하고 systemd가 다시 띄우기를
  끝없이 되풀이한다.

- **Windows:** 저장소에 작업 스케줄러 템플릿은 없다. 열어 둔 터미널에서 데몬을 돌릴
  수는 있다. 위 명령에서 `--once`를 빼고 실행하고, 멈출 때는 Ctrl+C를 누른다.

  늘 켜져 있는 데몬이 필요하면 로그온할 때 시작하는 작업을 등록한다. 작업
  스케줄러에는 작업별 환경 변수가 없으므로, 작업은 `cmd.exe`를 실행해
  `SYNC_ENABLED=1`을 설정한 뒤 vault의 `pythonw.exe`로 `sync_daemon.py`를 **절대
  경로**로 띄운다. PowerShell에서 `<vault>`만 자기 것으로 바꿔 실행한다.

  ```powershell
  $vault = "C:/osk/my-osk-vault"
  $run = "$vault/.venv/Scripts/pythonw.exe $vault/_governance/_engine/sync_daemon.py"
  $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument ('/c set SYNC_ENABLED=1&& start "" ' + $run)
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries
  Register-ScheduledTask -TaskName "osk-sync-daemon" -Action $action -Trigger $trigger -Settings $settings
  Start-ScheduledTask -TaskName "osk-sync-daemon"
  ```

  - `1&&`는 붙여 쓴다. `&&` 앞에 공백이 있으면 그 공백까지 값이 되어 데몬이
    `Sync disabled`를 내고 끝난다.
  - `start ""` 덕분에 `cmd.exe`가 곧바로 끝나므로, 콘솔 창은 작업이 시작될 때
    잠깐 깜빡일 뿐이다. `pythonw.exe`는 창을 띄우지 않는다.
  - `-AllowStartIfOnBatteries`가 있어야 배터리로 도는 노트북에서도 작업이
    시작된다.
  - `osk.update`는 동작(action)에 든 그 경로로 이 작업을 찾아, 갱신 뒤 다시
    실행한다.

  **확인:** 아래 명령이 실행 중인 데몬을 보여 준다. venv의 Python은 프로세스 두
  개로 보인다.

  ```powershell
  Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object CommandLine -like '*sync_daemon.py*' | Select-Object ProcessId, CommandLine
  ```

  데몬을 멈추려면 목록에서 자기 vault 경로가 보이는 프로세스마다
  `Stop-Process -Id <ProcessId>`를 실행한다. 작업은 데몬을 띄우자마자 끝나므로
  `Stop-ScheduledTask`로는 멈추지 않는다. 작업을 지우려면
  `Unregister-ScheduledTask -TaskName osk-sync-daemon`을 실행한다.

## 백그라운드 fork 검토

v7부터 기존 대화 검토에서 사용자에 관해 알게 된 점도 기록할 수 있다. 별도 설정은 필요 없다.
주기 검토가 여러 경험을 종합한다. 새 글은 `00_Person/User Profile/`에 모으고, 기존
`사용자상` 폴더가 있으면 그곳을 계속 쓴다. 이 글도 보관함의 동기화 설정을 따른다.
“나에 대해 뭘 기억해?”라고 묻거나 “나에 대한 분석을 멈춰 줘”라고 요청할 수 있다.
[기억의 근거 확인과 정정, 중지와 재개](UPGRADING.ko.md)

Claude Code, Codex Desktop, 대화형 Codex CLI에서 백그라운드 검토를 켜면
Stop 훅이 성공한 최종 답변 9회마다 대화의 숨은 일회성 *fork*를 띄운다. fork는 원래
대화의 하네스, 모델, 작업 폴더, 권한 모드를 그대로 이어받는다. 아직 검토하지 않은
턴을 최대 15개 검토하고, 지식은 MCP로 쓴다. 실행에는 **구독** 로그인만 쓴다.
CLI를 찾지 못하거나 로그인·판본·격리 검사에 실패하면 경고와 함께 세션 안 검토로
전환한다. Kiro와 OpenCode도 세션 안에서 검토한다.

설치 도구는 Claude Code·Codex CLI·Codex Desktop·Antigravity에 대해 1번을 기본으로 한다.
변경할 앱을 `--harness`로 지정한다. 예를 들어 Claude Code만 세션 안에서 검토하려면
`setup.py --harness claude --apply --no-fork`를 실행한다. 다시 켜려면 마지막 옵션을
`--fork`로 바꾼다. Claude Code와 Codex 두 앱에서는
“CLI 로그인 도와줘”라고 요청하면 에이전트가 2번의 명령을 준비하고 로그인 뒤 3번을 확인한다.

1. **osk에 쓸 CLI를 알려 준다.** `<vault>/.osk/response-growth.json`을 만든다.
   `.osk/` 아래의 모든 것은 이 기기에만 남는다(Git이 무시한다). 이 파일에는
   `claude`·`codex`·`antigravity` 키를 둘 수 있고, 각 값은 네이티브 CLI의 절대 경로다
   (Antigravity는 `agy` CLI 경로이며 KV 캐시 승계 없이 격리된 새 세션으로 실행된다). Windows
   데스크톱 앱이라면 경로는 이런 모양이다.

   ```json
   {
     "claude": "C:/Users/you/AppData/Roaming/Claude/claude-code/2.1.280/claude.exe",
     "codex": "C:/Users/you/AppData/Local/OpenAI/Codex/bin/0123456789abcdef/codex.exe",
     "antigravity": "C:/path/to/agy.exe"
   }
   ```

   - fork는 CLI의 버전이 그 대화를 기록한 버전과 같을 때만 돈다.
   - 위와 같은 Windows 데스크톱 앱 경로라면, 버전이 맞는 형제 폴더가 설치돼 있을 때
     osk가 그 폴더로 바꿔 쓴다. 다른 모양의 경로는 적힌 그대로 쓴다.
   - 데스크톱 앱 경로는 PowerShell에서 아래 명령으로 찾는다. 나온 경로 가운데
     어느 것이든 되며, 하네스마다 하나를 슬래시(`/`)로 바꿔 파일에 적는다.

     ```powershell
     (Get-ChildItem "$env:APPDATA\Claude\claude-code\*\claude.exe").FullName
     (Get-ChildItem "$env:LOCALAPPDATA\OpenAI\Codex\bin\*\codex.exe").FullName
     ```

   - 따로 설치한 `claude`나 `codex` CLI를 쓴다면(macOS, Linux, Windows 모두) 실제로
     실행하는 바이너리의 절대 경로를 등록한다. macOS나 Linux에서는
     `command -v claude`가, PowerShell에서는 `(Get-Command claude).Source`가 그
     경로를 알려 준다.
   - 세션 안 검토를 유지할 하네스는 `null`로 적는다. 설치 도구를 다시 실행해도 유지된다.

2. **같은 바이너리로 구독 로그인을 한다.**

   - **Claude:** `<claude> auth login`을 실행하고 claude.ai의 Pro, Max, Team,
     Enterprise 계정 가운데 하나를 고른다. Windows에서는 앱 밖의 일반 PowerShell
     창에서 실행한다.

     ```powershell
     & "C:/Users/you/AppData/Roaming/Claude/claude-code/2.1.280/claude.exe" auth login
     ```

     데스크톱 앱의 로그인은 CLI로 이어지지 않는다. API 키(Console) 로그인은
     거부된다.
   - **Codex:** `<codex> login`을 실행해 ChatGPT로 로그인한다. 그다음
     `<codex> login status`가 `Logged in using ChatGPT`를 보고해야 한다. Codex
     fork는 프로젝트 폴더가 Git 작업 트리이거나, Codex의 `config.toml`에서 신뢰
     표시(trusted)된 프로젝트여야 돈다.

3. **fork가 돌 수 있는지 확인한다.** `fork doctor` 명령은 읽기 전용이며 모델을
   띄우지 않는다. `PYTHONPATH`를 설정한 채(2단계) vault 루트에서 실행한다.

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

   **확인:** 첫 줄이 `claude: background` 또는 `codex: background`다.
   `foreground — <이유>` 같은 줄은 고칠 것을 알려 준다.
   [문제 해결](#문제-해결)을 본다.
   - `--session` 없이 실행하면 `fork doctor`는 실행한 폴더, 여기서는 vault를
     점검한다. 그래서 `my-app`의 Git 상태, Codex 신뢰, `.claude` 설정은 보지
     못한다.
   - 실제 대화 하나를 그 대화의 폴더에서 점검하려면 `--session <대화ID>`를
     붙인다.
     - Claude에서는 `~/.claude/projects/` 아래 전사 파일의 이름에서 `.jsonl`을 뗀
       것이 ID다.
     - Codex에서는 `~/.codex/sessions/` 아래 `rollout-….jsonl` 파일 이름 끝의
       ID다.
   - 전체 보고는 `--json`을 붙여 본다.

**브리지, 프록시, API 키.** fork는 환경에서 `OPENAI_API_KEY`, `CODEX_API_KEY`,
`OPENAI_BASE_URL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`을 언제나 지운다.

- **Codex.** fork는 공식 백엔드 `https://chatgpt.com/backend-api/codex`로 고정되므로,
  최상위 `openai_base_url`로 걸어 둔 로컬 브리지나 프록시를 거치지 않는다. 설정 층
  가운데 하나라도 아래 중 하나를 정하면 실행을 거부한다. 층은 시스템 파일, 사용자의
  `~/.codex/config.toml`, 각 프로젝트의 `.codex/config.toml`이다.
  - fork가 고정하는 키를 정하는 활성 profile
  - 공식 백엔드가 아닌 `model_providers.openai` base URL
  - 공식이 아닌 `chatgpt_base_url`

  모델이 `chatgpt-web/…` 브리지 경로인 대화도 거부한다.
- **Claude.** 다음 가운데 하나에 해당하면 fork가 실행을 거부한다.
  - 환경에 퍼스트파티가 아닌 `ANTHROPIC_BASE_URL`이 있거나,
    `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`가
    설정돼 있다.
  - `settings.json`(사용자 것, 또는 프로젝트의 `.claude/settings.json`·
    `.claude/settings.local.json`)이 `apiKeyHelper`를 정하거나, `env` 아래에 API
    키·base URL·공급자 전환을 둔다.

`fork doctor`는 이 경우들을 모두 보고한다. fork 결과는 `.osk/growth/runs/`에
남는다. 대화 하나의 결과를 보려면
`.venv/bin/python -m osk.cli integration status --harness <claude|codex> --conversation <대화ID>`
(Windows: `.venv\Scripts\python.exe`)를 `fork doctor`와 같은 방식으로 실행한다.
전체 설계는
[SETUP → 대화별 검토 훅](SETUP.md#대화별-검토-훅-최종-답변-stop-9회)과
[response-growth.md](response-growth.md)(영문)를 본다.

## 최신 릴리스로 갱신하기

최종 버전을 고른다. 메이저를 건너면 갱신기가 각 단계를 검사하고 메이저마다 첫 정식판을 거친다.
예를 들어 `v6.1.4`에서 `v7.2.3`을 선택하면 `v7.0.0`을 먼저 적용하고 그 엔진으로 `v7.2.3`까지 마친다.
같은 메이저 안에서는 목적 버전으로 바로 간다. 오프라인 갱신에는 최종판과 경유판 모두 정식 태그의
전체 파일이 필요하다. 각 판의 `release.json`과 거기에 적힌 파일의 경로·내용을 그대로 보존한다.
최종 꾸러미 옆에 경유판 디렉터리(`v7.0.0/`)나 `v7.0.0.tar.gz`를 함께 둔다.
`osk-system-v7.0.0.tar.gz`는 정본 전용 파일을 뺀 신규 설치용이므로 갱신에 쓸 수 없다.
구 업데이터로 메이저를 건널 때는 경유 기능이 있는 정식판 체크아웃의
엔진을 사용하고 `OSK_VAULT_ROOT`를 기존 인스턴스로 지정한다.

릴리스 페이지를 지켜볼 필요는 없다. 세션 시작 훅과 MCP `overview`가 하루에 한 번
정본 저장소에 릴리스 태그를 묻는다(`git ls-remote` — vault의 내용은 보내지 않는다).
새 릴리스가 있으면 Claude Code·Codex 화면에
`osk-system 새 릴리스 v5.4.0 (이 vault는 v5.3.0) — …` 같은 경고가 에이전트가 받았다고
기록할 때까지 세션 시작마다 뜬다. 경고 끝에 그 판의 릴리스 노트 주소가 붙는다. 기록은
에이전트가 스스로 하고(`osk.update --ack`), 동기화로 다른 기기에도 닿는다.
에이전트에게 **“OSK 업데이트해 줘”**라고 하면 최종 판본과 경유판, 통치 구획(`_governance`)의
변경을 먼저 보여 준다. 검토한 뒤 어느 판본을 적용할지 지시한다. 에이전트용 안내는
[OPERATE-AGENT](OPERATE-AGENT.md)이고, 점검·기능·제거도 같은 문서다. 확인은 백그라운드에서 돌므로
알림은 확인한 다음 세션부터 보인다. 지금 확인하려면 `osk.update --check`를 실행한다
(태그만 묻는다). 확인을 끄려면 `.osk/config.json`에 `"update_check": false`를 둔다.

갱신기는 보관함의 `origin`과 별개로 공식 HTTPS 저장소를 기본으로 쓴다.
다른 출처는 별도 확인이 필요하다. 아래 둘째 명령의 `vX.Y.Z`는 첫 명령에서 검토한
정확한 판본으로 바꾼다. `PYTHONPATH`를 설정한 채(2단계) vault 루트에서 실행한다.
v3에서 v4처럼 메이저 판을 올릴 때는 먼저
[판 올리기](UPGRADING.ko.md)를 읽는다.

macOS/Linux:

```bash
.venv/bin/python -m osk.update                          # 계획만 보기
.venv/bin/python -m osk.update --to vX.Y.Z --apply      # 검토한 판 적용
```

Windows (PowerShell):

```powershell
.venv\Scripts\python.exe -m osk.update
.venv\Scripts\python.exe -m osk.update --to vX.Y.Z --apply
```

첫 줄은 계획만 보여 준다. `current`(지금 판본)가 이미 `version`(목표 판본)과
같으면 여기서 멈춘다. 변경을 검토한 뒤 둘째 명령을 실행한다. `osk.update --help`에
`--review-id`가 있으면 미리 본 보고의 `review_id`를 둘째 명령에 `--review-id <ID>`로
덧붙일 수 있다. 이 옵션은 `--to`와 `--apply`가 모두 필요하다. ID가 다르면 새 계획을 검토한다.

- 검토한 정본의 정식판을 `--to`로 지정하고 예외가 없으면 통치 문서까지 한 번에 적용한다.
  종료코드 0과 `ok: true`를 확인한다. `--to`를 생략하면 설정에 `pin`으로 판본을
  고정했어도 확인을 요청한다.
- 종료코드 2와 `approval_required: true`가 나오면 멈추고 사유와 파일 목록을 읽는다.
  미승인 수정, 충돌, 다른 출처, 이전 판으로 내리기, `--adopt` 등이 해당한다.
  동의할 때만 보고 시점부터 한 시간 안에 같은 명령을 한 번 반복한다. 계획이 달라지면 다시 확인한다.
  이 절차는 현재 기기에 설치된 갱신기가 결정하므로 v6.3.0에서 새 판으로 올릴 때도
  기존 확인이 필요하다.
- 오류가 나면 먼저 표시된 문제를 해결한다. 명령을 반복해도 엔진의 로컬 수정이나
  손상된 승인 대장이 해결되지는 않는다.

적용 단계가 알아서 처리하는 것:

- **동기화 데몬.** 이 vault의 데몬이 돌고 있으면 적용 단계가 멈췄다가 끝난 뒤 다시
  띄운다. 보고의 `daemon` 필드에 `stopped`와 `restarted`가 보인다. 다시 띄우지
  못하면 `daemon.note`가 직접 띄우라고 알려 준다. Windows에서 데몬을 띄우는 예약
  작업이 없을 때 이렇게 된다.
- **사용자가 고친 문서.** 덮어쓰지 않는다. 새 판은 `<파일>.upstream-<버전>`으로 옆에
  저장되니 직접 병합한다.
- **사용자가 고친 엔진 파일.** 엔진 파일에 로컬 수정이 있으면 갱신 전체가 멈춘다.
  엔진은 정본에서 고친다.

갱신 뒤에는:

- **의존성을 점검한다.** 새 갱신기는 필요하면 별도 실행 환경을 만들어 시험한 뒤
  전환하고 직전 환경을 보존한다. 전환한 경우 보고에 `environment_updated`가 보인다.
  v6.3.0 등 구형 갱신기로 처음 새 판을 받을 때는 이 기능을 쓸 수 없으므로 갱신 후
  의존성을 확인한다. 의존성이 바뀌었거나 모듈 로딩에 실패하면 OSK 세션을 닫고
  갱신된 보관함에서 2단계와 같은 앱·기능 옵션으로 설치 도구를 실행한다.
- **연결을 확인한다.** 보고에 `worker_reload: pending`이 보이면 세션을 유지한다.
  다음 MCP 요청에서 새 엔진을 불러온다. 에이전트에게 `overview`를 호출해
  `worker_generation`이 증가했고 `worker_reload: reloaded`, `engine_stale: false`가
  표시되는지 확인해 달라고 한다. `not_needed`면 새로 불러올 필요가 없다.
- **다시 연결할 때.** 이 기능이 없는 구판에서 처음 갱신했거나 프로토콜 변경 등으로
  `restart_required: true`가 표시되면 앱마다 OSK MCP 서버를 한 번 다시 연결한다.
  의존성 준비에 실패했다면 문제를 해결하고 갱신을 마친 뒤 다시 연결한다.
- 갱신된 파일을 **커밋**하거나 데몬에 맡긴다.
- 갱신은 한 기기에서만 적용한다. **다른 기기**에서는 파일을 받아 오고, 의존성이
  바뀌었으면 그 기기에서 설치 도구를 실행한다. MCP 연결은 위와 같이 확인한다.
  자동 교체 기능이 없는 구형 동기화 데몬이 실행 중이면 **한 번만** 다시 띄운다.
  이후에는 주기 사이에 승인본과 갱신 이력을 확인하고 자동으로 워커를 교체한다.
  확인에 실패하면 동기화가 보류된다. `doctor`에서 사유를 확인한다.

**확인:** `--apply` 없이 실행한 `osk.update --to vX.Y.Z`가 `current`와 `version`에 같은 값을
보고한다. 갱신을 적용한 실행의 보고에는 `health`가 실린다. 갱신 앞뒤에 vault를
점검해 견준 결과다. `preexisting`의 위반은 갱신 전부터 있던 것이다. `introduced`의
위반은 새 판의 검사만 잡는 것이고, 할 일은 그 판의 판 올리기 안내에 있다.
`migrations`는 `doctor --migrate`가 옮길 대상의 수이고, `repairs`는 관측 절에서
`doctor --repair`가 스스로 고칠 수 있는 것의 수다.

갱신이 중간에 끊기면 다음 `--apply`가 먼저 복구한다. `osk.update` 자체가 시작되지
않으면 복구 스크립트를 실행한다. 이 스크립트는 표준 라이브러리만 쓴다.

- macOS/Linux: `python3 _governance/_engine/scripts/recover.py --apply`
- Windows: `py -3 _governance\_engine\scripts\recover.py --apply`

## 문제 해결

**설치와 연결**

| 증상 | 해결 |
|---|---|
| `osk`를 치면 화상 키보드가 뜨거나 *command not found*가 나온다 | `osk` 명령은 없다. `PYTHONPATH`를 설정한 채 vault 루트에서 `.venv/bin/python -m osk.cli …`(Windows: `.venv\Scripts\python.exe -m osk.cli …`)를 실행한다. |
| `No module named 'osk'` | 이 터미널에 `PYTHONPATH`가 설정되지 않았거나, vault 루트가 아닌 곳에서 실행했다(2단계). |
| `No module named 'mcp.server.fastmcp'` | 다른 Python을 쓰고 있거나 mcp 2.x가 설치돼 있다. vault의 `.venv` Python을 쓰고, `mcp<2`로 묶인 `_governance/_engine/requirements.txt`를 다시 설치한다. |
| Windows: `Asia/Seoul`에 대한 `ZoneInfoNotFoundError` | venv에 `tzdata` 패키지가 없다. 의존성을 그 venv에 다시 설치한다. |
| `claude mcp list`에 *Connected*가 없거나, Codex가 서버를 시작하지 못한다 | 등록한 명령이 vault의 `.venv` Python(Windows는 `.venv/Scripts/python.exe`)을 써야 한다. 같은 명령을 터미널에서 직접 실행해 오류를 본다. 정상 서버는 아무것도 출력하지 않고 클라이언트를 기다린다. Ctrl+C로 멈춘다. |
| 세션 시작에 osk 문구가 없다 | Claude Code는 시작할 때만 훅을 읽으므로 새 세션을 열고 `/hooks`를 확인한다. Codex에서는 `/hooks`에서 해당 항목을 확인하고 사이드 챗이면 `SessionStart`가 `fork`도 포함하는지 본다. 두 하네스 모두 MCP 등록만으로는 훅이 설치되지 않으며, 훅 명령마다 vault의 `.venv` Python을 써야 한다. 3b의 손 실행 시험을 돌려 본다. `doctor`는 등록됐지만 이 기기에서 한 번도 불리지 않은 훅을 가려 준다. |
| 훅 문구에 `No scope binding yet`이 되풀이된다 | 이 저장소의 키가 아직 결속되지 않았다. scope를 만들거나 고른다(5단계 2번). |

**에이전트가 전하는 쓰기 거부**

| 거부 문구 | 뜻과 해결 |
|---|---|
| `does not exist yet. … will create a new cluster` | 새 최상위 군집에는 한 번의 확인이 필요하다. 세션의 소속 scope를 열거나 정기 실행이 domain을 만들 때는 에이전트가 한 시간 안에 같은 요청을 다시 보낸다. 노드를 옮겨 scope를 여는 것 등 그 밖의 최상위 군집은 먼저 사용자의 허락을 받는다. |
| `Destination not set — specify space` | 기본 저장 위치가 없다. 쓸 때마다 `space="00_Scope/<이름>"`을 지정한다. |
| `is bound to … but has no primary scope` | 프로젝트에 기본 저장 위치가 없다. 쓸 때마다 `space`를 지정한다. |
| `one-off conversation ID` | 대화 UUID를 프로젝트 키로 썼다. 훅이 출력한 키를 쓴다. |
| `The … cluster is empty` | 새 군집은 폴더 이름과 같은 허브로 시작해야 한다. 허브부터 만든다. |
| `drafter must be a model name, not a harness name` | `author`와 `drafter`에 모델명을 적을 때는 `provider:` 접두사 없이 모델명만 소문자로 쓴다. [저작 표기 규칙](FORMAT.md)을 참고한다. |
| `summary`와 함께 `limit 80`이나 `one line`, 또는 *at most 80 characters* | 요약은 80자 이내의 한 줄이며 `[[`를 넣을 수 없다. |
| `anchored edit` 또는 `expect_hash` | 본문 전체를 바꾸려면 `read_node`의 `hash`가 필요하다. 작은 수정은 `old_text`/`new_text`로 한다. |
| `Loaded version … ≠ version on disk` | 갱신이나 pull이 끝난 뒤 에이전트에게 `overview` 확인을 요청한다. 여전히 구판이면 OSK MCP 서버를 다시 연결한다. |
| `schema_not_refreshed` | 도구 정의가 바뀌어 요청을 실행하지 않았다. `tools/list`로 목록을 갱신하거나 서버를 다시 연결한 뒤 새 인자와 기본값을 확인하고 다시 요청한다. |
| `worker_lost` | 응답이 끊기기 전에 쓰기가 끝났을 수 있다. 자동 재시도하지 말고 먼저 보관함을 확인한다. |

**갱신과 동기화**

| 증상 | 해결 |
|---|---|
| `osk.update --apply`가 종료코드 2와 `approval_required: true`를 보인다 | 선택된 판본과 변경을 검토한다. 동의할 때만 보고 시점부터 한 시간 안에 같은 명령을 한 번 더 실행한다. |
| `[Aborted] Engine files have local edits …` | 엔진 파일이 기록된 기준선과 다르거나, 기준선이 아예 없다. 표 아래 설명을 본다. |
| `The sync daemon lock is held, but no … process was found for this vault` | 데몬이 돌고 있지만 상대 경로로 시작돼 갱신기가 찾지 못한다. 데몬을 멈추고 절대 경로로 다시 시작한 뒤 갱신을 다시 실행한다. |
| 데몬이 `Sync disabled — set SYNC_ENABLED=1 …`로 끝난다 | 데몬의 환경에 `SYNC_ENABLED=1`을 설정한다. Windows 작업이라면 [동기화 절](#선택-git으로-vault-동기화하기)의 `cmd.exe` 동작을 쓴다. |
| 데몬이 다른 브랜치나 `main` 부재를 들어 동기화를 거부한다 | 데몬은 `main`만 동기화하며, 다른 브랜치에서 커밋하지 않은 수정을 옮기지 않는다. 작업을 커밋한 뒤 `git switch main`을 실행한다. |
| 갱신 뒤 `<파일>.upstream-<버전>` 파일이 생겼다 | 그 문서를 고친 적이 있어서 새 판을 옆에 저장한 것이다. 변경을 손으로 병합한 뒤 여분 파일을 지운다. |

`엔진 파일에 로컬 수정이 있다` 오류의 원인은 둘 중 하나다.

- **clone이 기준선을 기록한 적이 없다.** 2단계를 건너뛰었거나 `main`에서 clone한
  경우다. `.venv/bin/python -m osk.update --apply --adopt`(Windows:
  `.venv\Scripts\python.exe -m osk.update --apply --adopt`)를 실행해 판본과 변경을
  검토한다. 동의할 때만 한 시간 안에 같은 명령을 한 번 더 실행한다. 교체되는 파일은 각각
  `<파일>.local-<버전>`으로 남는다. 그 파일들을 고친 적이 없다면 사본은 지운다.
- **엔진 파일을 직접 고쳤다.** 수정을 되돌린다. 엔진은 정본에서 고친다.

**fork 검토** (`fork doctor`가 `foreground —` 뒤에 출력하는 이유)

| 이유 | 해결 |
|---|---|
| `subscription fork CLI is not configured` | `.osk/response-growth.json`이 없거나, 이 하네스의 항목이 없다. |
| `configure an existing absolute native CLI path`, 또는 `[WinError 3] The system cannot find the path specified` | `.osk/response-growth.json`의 경로가 존재하지 않는다. 실제 경로를 찾아(위 1번) 파일을 고친다. |
| `matching Claude Desktop CLI is unavailable` 또는 `matching Codex Desktop CLI is unavailable` | 이 대화를 기록한 CLI 버전이 데스크톱 앱에 더는 없다. 이 대화의 검토는 세션 안에서 이뤄진다. 설치돼 있는 버전으로 기록된 대화는 영향이 없다. |
| `configured CLI version differs from the source harness` | 따로 설치한 CLI의 버전이 대화를 기록한 버전과 다르다. 그 버전의 바이너리를 등록한다. |
| `… subscription login is required; no API fallback` | 그 CLI로 claude.ai(`auth login`) 또는 ChatGPT(`login`) 로그인을 한다. API 키는 절대 쓰이지 않는다. |
| `not a Git worktree or trusted Codex project` | Codex를 Git 저장소에서 실행하거나, Codex에서 그 폴더를 신뢰한다. |
| `non-first-party endpoint`, `unverified API/provider path`, `unverified provider` | 프록시, profile, 공급자, API 설정이 fork를 다른 곳으로 보낼 수 있다. [브리지, 프록시, API 키](#백그라운드-fork-검토)를 본다. |

## 다음으로 읽을 것

- [SETUP.md](SETUP.md)는 운용 참고서다. 먼저 볼 만한 절:
  - [MCP 서버](SETUP.md#mcp-서버)
  - [CLI 명령표](SETUP.md#cli)
  - [scope 기억 주입 훅](SETUP.md#scope-기억-주입-훅-sm-show)
  - [대화별 검토 훅](SETUP.md#대화별-검토-훅-최종-답변-stop-9회)
  - [Codex 훅 등록](SETUP.md#codex에도-훅을-등록한다)
  - [Scope에서 Domain으로 정기 재검토](SETUP.md#scope에서-domain으로-정기-재검토)
  - [동기화 데몬](SETUP.md#동기화-데몬)
  - [정본 릴리스와 갱신](SETUP.md#정본-릴리스와-갱신)
- [response-growth.md](response-growth.md)(영문)는 fork 검토가 어떻게 도는지를 캐시
  실측과 한계와 함께 설명한다.
- [space-layout-migration.md](space-layout-migration.md)(영문)는 `= Scope` 루트를
  쓰는 vault와 v3.20.1에서의 복구를 다룬다.
- [WINDOWS-SHELL.md](WINDOWS-SHELL.md)는 Git Bash가 네이티브 도구에 넘기는 경로
  모양의 인자를 어떻게 바꾸는지 설명한다.
- 규칙은 통치 문서가 정한다. [헌법](../_governance/Constitution.md),
  [시행령](../_governance/Bylaws.md), [Mechanism](../_governance/Mechanism.md)
  순서로 읽는다. [Workbench 계약](../_governance/Workbench-Contract.md)은 운영
  scope를 다룬다.
- [엔진 README](../_governance/_engine/README.md)에는
  [알려진 한계](../_governance/_engine/README.md#알려진-한계)가 정리돼 있다.
- [README](README.ko.md)는 프로젝트 개요와 설계의 배경을 담는다.
