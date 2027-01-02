# osk-system 설치·운용

인스턴스의 실행 방법. 규범이 아니라 **운용 문서**다.

처음 설치한다면 [시작 안내서](GETTING-STARTED.ko.md)([English](GETTING-STARTED.md))부터 따라간다.

체계 자체의 규범은 `_governance/`(헌법·시행령·Mechanism·Workbench 계약)에
있다. 그 **정본은 정본 저장소** <https://github.com/lpaiu-cs/osk-system> 이고,
각 인스턴스는 릴리스를 갱신으로 받는다(아래 '정본 릴리스와 갱신').

## 구성

```
_governance/
  Constitution.md 등   통치 문서 4종 + records/ (사료) — Space 밖 통치 구획의 특수 노드
  _engine/
    osk/               엔진 — 계약·승인·인과 DAG·검색·검증기·릴리스·갱신
    mcp_server.py      외부 표면(MCP, stdio) — 일반 연결 14종, 사용자상 검토 15종
    sync_daemon.py     동기화 데몬(git만; 검색·색인은 서빙하지 않는다)
    vault_sync.py      순수 git 헬퍼
    tests/             회귀 수트
    scripts/           설치 도구(setup.py), 발행 매니페스트, launchd/systemd 예시
00_Scope/ 00_Domain/ 00_Person/   지식 공간
00_Scope/Workbench/_ledger/     대장 — 승인·세션 라우팅·갱신 저널 (append-only)
```

## 준비

기본 설치는 기기 안에 Git 보관함을 만든다. GitHub 계정이나 원격 저장소는 필요 없다.
[설치용 ZIP과 첫 커밋 절차](GETTING-STARTED.ko.md#1단계-vault-만들기)를 따른다.
설치 전 Python·Git과 실제 사용 앱, 해당 앱의 CLI와 로그인 상태를 확인한다.
자동 검토가 가능한 앱에서는 백그라운드 검토를 기본 구성한다. 새 보관함의 첫 기기에서는
매일 09:00에 도는 정기 실행도 기본 등록한다. 무인 명령을 준비할 수 없으면 이유를 알린다. `--sync`는 사용자가
선택할 때만 쓴다. 원격이 없으면 자동 커밋을 켜도 사본은 이 기기에만 남는다.
기기 고장에 대비해 별도 사본을 두고 여러 기기에서 쓸 때는 본인 소유의
[비공개 원격을 연결](OPERATE-AGENT.md#add-a-private-remote-later)한다.

### 보관함과 첫 작업 폴더

`first_project.py`는 `setup.py`와 별개다. 두 명령 모두 보관함 루트에서 실행하고
`--apply`를 빼면 JSON 계획만 본다.

1. 보관함에서 `git init -b main` 직후, 첫 커밋 전에
   `python _governance/_engine/scripts/first_project.py --vault-identity --apply`를 실행한다.
   이미 쓰는 이름과 이메일을 유지하고, 빠진 항목만 해당 저장소의 `--local` 설정에
   `OSK User`와 `osk@users.invalid`로 채운다. 이 값은 커밋 이력에 남는다.
2. 설치를 마친 뒤 검증할 프로젝트가 없다면
   `python _governance/_engine/scripts/first_project.py --project "$HOME/Study" --apply`로
   주제 폴더를 만든다. `Study`는 주제에 맞게 바꾼다. 기존 상위 폴더 아래에 새 폴더
   하나를 만들고 그곳에도 같은 작성자 기준을 적용해 첫 커밋을 남긴다. 보관함이나 다른
   저장소 안, 이미 있는 폴더, 임시 작업 폴더, 기존 결속·별칭과 겹치는 이름은 피한다.
   `ok`와 `commit`을 확인한다. 실패로 새 폴더가 남았다면 먼저 그 내용을 확인한다.
3. **작업 폴더에서 새 대화**를 열고 [연결 점검](#연결-점검-doctor)을 마친다.
   같은 대화에서 기억할 결정을 하나 알려 주고 저장한 노트를 찾아 읽어 달라고 한다.

v6.3.0에는 이 도우미가 없다. [첫 작업 폴더 수동 절차](GETTING-STARTED.ko.md#5단계-첫-세션)에
따라 새 저장소마다 작성자를 확인하고 전역 설정은 그대로 둔다.

### 실행 환경

Python 3.11 이상(명령 예시는 3.12 기준이니 설치한 판본으로 바꿔 쓴다).
실행에는 `mcp`, `pydantic`, `PyYAML`, `rank-bm25`, `numpy`(선택적 로컬 의미 색인의 벡터 연산),
`zstandard`(Codex가 압축한 대화 기록 읽기), `psutil`(훅을 호출한 CLI의 실행 방식 확인)이 필요하다.

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r _governance/_engine/requirements.txt
```

`mcp`는 1.x의 `FastMCP`를 쓰므로 `>=1.28,<2`로 제한한다.
위 명령은 수동 설치용이다. **설치 도구를 쓸 때는 환경 준비도 도구에 맡긴다.**

`requirements.txt`는 허용 범위다. CI가 수트를 통과시킨 **정확한 판**은
`_governance/_engine/constraints.txt`에 있다. 설치 도구와 갱신기는 두 파일을 함께 쓴다.
수동 환경도 아래 명령으로 같은 판을 설치할 수 있다.

```bash
.venv/bin/pip install -r _governance/_engine/requirements.txt -c _governance/_engine/constraints.txt
```

## 설치 도구 (`setup`)

`_governance/_engine/scripts/setup.py`가 준비·기준선·하네스 연결을 한 명령으로 한다.
에이전트에게 붙여 넣는 설치 프롬프트([INSTALL-AGENT](INSTALL-AGENT.md)), 선택
마법사(`--interactive`), 이 문서의 수동 절차가 모두 같은 결과에 닿는다. vault 루트에서
시스템 Python(3.11 이상)으로 실행한다:

```bash
python _governance/_engine/scripts/setup.py                 # 계획을 본다 — 아무것도 바꾸지 않는다
python _governance/_engine/scripts/setup.py --apply         # 요청한 설치를 한 번에 적용한다
python _governance/_engine/scripts/setup.py --interactive   # 단말에서 확인받아 적용한다
python _governance/_engine/scripts/setup.py --apply --no-fork   # 세션 안에서 대화 검토
python _governance/_engine/scripts/setup.py --apply --no-schedule   # 첫 설치에서 정기 실행 등록 생략
python _governance/_engine/scripts/setup.py --uninstall --schedule --apply   # 정기 실행만 해제
python _governance/_engine/scripts/setup.py --apply --schedule claude --sync   # 고른 기능도 함께
python _governance/_engine/scripts/setup.py --uninstall --apply   # 이 vault의 osk 등록만 걷어 낸다
python _governance/_engine/scripts/setup.py doctor          # 연결을 점검한다(읽기만)
python _governance/_engine/scripts/setup.py --harness HOST --hooks-only --apply  # 동의 후 한 앱의 누락된 훅만 추가
```

- **준비.** 가상환경이 없으면 계획 조회에서는 준비가 필요하다고만 알린다. 일반 설치의
  `--apply`와 `--interactive`는 먼저 환경을 준비한다. 이미 있는 환경에서 필수 패키지가 빠졌거나
  선택한 환경과 의존성 명세가 다르면 별도 환경에서 검사한 뒤 전환한다.
  병행 설치된 시스템 Python 중 어느 것으로 명령을 실행해도 선택한 환경의 Python을 기준으로 검사한다.
- **구형 환경.** 설치 기록(`osk-environment.json`)이 없는 `.venv`는 설치 당시의 명세를
  확인할 수 없다. 새 도구로 처음 일반 설치나 갱신을 적용할 때 기기마다 한 번
  `~/.osk/envs/` 아래에 의존성을 새로 설치한다. 패키지 다운로드와 추가 디스크 공간이
  필요할 수 있다. 검사를 통과하면 `.osk/active-env.json`에 선택을 기록하고 기존 `.venv`와
  앱에 등록된 실행 경로는 유지한다. `doctor`와 `--hooks-only`는 구형 환경에서도 필수 모듈을
  불러올 수 있으면 그대로 실행하며 환경을 설치하지 않는다.
- **기준선.** 사용자가 설치를 지시한 판본과 `release.json`의 판본이 일치하는지 확인한다.
  갱신 저널에 기록이 없으면 그 판본에 한해 `osk.update --to <판>`을 계획하고,
  설치본의 `release.json`과 정본 비준증빙이 일치하는지 대조한다.
  설치 도구가 이 계획의 `review_id`를 갱신기에 직접 건넨다. 갱신은 적용 직전 잠금 안에서도 같은
  계획인지 확인한다. 별도 검토 대상이거나 변경된 계획이면 설치를 중단한다. 예외 확인표를
  만들거나 대신 사용하지 않는다. 최초 보호 지정도 같은 갱신 안에서 처리한다.
- **사용 앱 목록.** 일반 설치를 적용하면 선택한 앱을 이 보관함의 기기별 `.osk/apps.json`에
  순서대로 기록한다. 앱 등록 실행이 실패해도 목록에 남긴다. 설치 계획만 보면 기록하지 않는다.
  Codex를 쓴다면 `--harness codex-desktop` 또는 `--harness codex-cli`로 고른다. 둘 다 쓰면 두 옵션을
  함께 준다. 설정은 공유하며 해제할 때는 `--uninstall --harness codex`로 둘 다 해제한다.
  개별 앱의 첫 대화에서 연결을 검증한다. 기존 `--harness codex`와 호환된다.
- **사용 현황.** 설치 결과의 `app_status`와 `python _governance/_engine/scripts/setup.py doctor --apps ko`는
  같은 기준으로 앱마다 한 줄을 보여 준다. `--apps`는 기기에 저장한 언어를 따르고,
  영어로 한 번만 보려면 `--apps en`, 구조화된 출력은 `--apps --json`을 쓴다.
  `--current-app claude`처럼 질문한 앱을 표시할 수 있다. 이 표시는 판정에 영향을 주지 않는다.
  일반 `doctor --json`에도 전체 앱 요약이 포함된다. 앱별 첫 연결을 검증하는
  `doctor --harness HOST --verify`의 종료 기준은 그대로다.
  연결과 추적이 정상이어도 지원하는 fork가 준비되지 않으면 경고한다.
  Kiro IDE, OpenCode는 fork 대상에서 제외한다. 앱 구분이 불확실하면 확인을 요청한다.
- **표시 설정.** 일반 설치에 `--language ko` 또는 `--language en`을 더하면 선택이 없는 기기에만
  초기 언어를 정한다. `display`로 현재 설정을 확인하고 `display --language ko|en|auto`로
  고정하거나 자동으로 되돌린다. 자동 전환에는 서로 다른 대화의 판단 두 건이 필요하다.
  `display --app antigravity --folder-tip off|on|auto`로 폴더 안내를 앱별로 조절한다.
  자동 모드에서는 기존 대화 검토가 분명한 선호를 확인하면 30일간 해당 앱의 권유를 쉰다.
  설정은 이 기기의 `.osk/display.json`에만 남으며 추적, 저장 위치, 경고에는 영향을 주지 않는다.
- **개발자판.** 처음 설치할 때 요청한 경우에만 일반 설치 명령에 `--edition developer`를
  더한다. 예를 들어 `python _governance/_engine/scripts/setup.py --harness claude --edition developer --apply`로
  설치한다. 옵션을 생략하면 새 설치는 일반판이며 재연결은 기존 선택을 유지한다.
  이미 설치했다면 앱 등록을 바꾸지 않고 `developer enable`로 켠다.
  [대화별 평가 확인과 삭제](#개발자판의-대화별-평가)를 참고한다.
- **하네스.** 이 기기에 설정 폴더나 CLI가 있는 호스트를 잇는다. Claude Code(CLI·데스크톱 Code 탭)와
  Codex(CLI·Desktop)는 원 대화의 캐시를 이어받을 수 있는 백그라운드 검토를 지원한다(A 등급).
  Antigravity는 캐시 승계 없이 백그라운드에서, Kiro와 OpenCode 2는 세션 안에서 검토한다(B 등급).
  Antigravity는 앱 설정 파일이나 앱 전용 폴더가 있을 때만 자동으로 제안한다.
  `--harness claude`처럼 고를 수 있다. 등록은 이 vault의 엔진 사본과 `.venv`의 Python을
  부른다. 훅 명령 한 줄은 그 호스트가 훅을 돌리는 셸의 인용으로 쓴다 — Windows에서 Claude
  Code는 Git Bash, Codex는 PowerShell, Kiro와 OpenCode는 `cmd.exe`다. 공백이나 `&` 같은 셸 특수문자가
  든 경로는 쌍따옴표로 싸고, PowerShell에는 명령 앞에 `&`를 둔다(Antigravity는 따옴표를 받지
  못해 그런 경로를 거부한다). Claude Code는 Git Bash가 없으면 PowerShell로 돌리므로, 그런
  기기에서는 따옴표가 필요한 경로의 훅이 돌지 않는다 — 두 셸이 모두 그대로 읽는 `@` `+` `#`
  같은 글자는 싸지 않는다. 쌍따옴표 안에서도 그 셸이
  푸는 글자(cmd의 `%` `!`, bash·PowerShell의 `$` `` ` ``)가 든 경로면 아무것도 쓰기 전에
  멈춘다 — 그 호스트를 빼려면 `--harness`로 나머지를 고른다.
- **확인.** 일반 설치는 사용자가 선택한 항목을 `--apply` 한 번으로 적용한다. `--interactive`는
  단말에서 계획을 확인한다. 제거는 `--uninstall --apply`로 계획을 보고 별도 동의 후 1시간 안에
  같은 명령을 다시 실행한다. v6.3.0의 설치 도구는 일반 설치도 이 절차를 따른다.
- **누락된 훅만 복구.** 이미 설치한 vault에서 `HOST`를 `claude`·`codex`·`kiro`·`opencode`·`antigravity` 중
  하나로 바꾼다. 위 명령에서 `--apply`를 빼면 계획을 본다. 사용자가 동의한 뒤 `--apply`를 붙이면
  한 번에 빠진 훅만 추가한다. 기존 훅·MCP·다른 앱·`--no-fork` 선택과 릴리스 기준선을 유지한다.
  실행 환경이 없거나 등록이 충돌하면 보고에 따라 먼저 해결한다. 사용자가 직접 신뢰 설정을
  확인하고 새 대화로 [자동 포착을 검증](#연결-점검-doctor)한다.
- **백그라운드 대화 검토.** Claude Code·Codex·Antigravity에서 기본으로 CLI를 찾아
  `.osk/response-growth.json`에 적는다. Windows 데스크톱 앱의 CLI가 있으면 가장 새로
  설치된 것을 쓴다. macOS에서 Codex 앱 중 데스크톱만 고르면 `/Applications/ChatGPT.app`에
  포함된 실행 파일을 우선한다. 해당 파일이 없으면 PATH에서 찾는다. 이미 설정한 유효한
  경로는 유지한다. 버전 경고가 뜨면 해당 기기에서 `fork doctor --harness codex --session <대화ID>`로
  대화의 버전과 실제 검토에 쓸 실행 파일의 버전을 대조한다.
  구독 로그인은 사용자가 직접 한다. [CLI 로그인 도움](OPERATE-AGENT.md#cli-sign-in-help)을
  요청하면 에이전트가 로그인 뒤 `fork doctor`로 확인한다. CLI가 없거나 준비 검사에 실패하면
  경고와 함께 9·15턴 세션 안 검토로 전환한다. Kiro와 OpenCode는 세션 안에서 검토한다.
  자세한 조건은 [대화별 검토 훅](#대화별-검토-훅-최종-답변-stop-9회)을 본다.
  `--no-fork`는 선택한 호스트의 세션 안 검토를 유지하고, `--fork`는 백그라운드 검토를 다시 켠다.
- **정기 실행과 동기화.** 새 보관함의 첫 기기에서는 정기 실행을 기본 등록한다.
  마법사에서 Enter를 누르면 이 기본값을 쓰고, Git 동기화는 건너뛴다.
  - 최초 릴리스 기준선을 기록하고 이 기기에 사용 앱 목록이 없을 때만 기본 등록한다.
    추가 기기에는 기준선 커밋까지 동기화한 뒤 연결한다. 재설치나 갱신으로 기존 선택을 바꾸지 않는다.
    기존 명령이 없으면 선택한 앱 중 CLI가 있는 Codex와 Claude Code를 확인한다.
    둘 다 있으면 Codex 단독이 기본이다. Codex 명령을 쓸 수 없으면(예: Windows의 npm판 `codex.cmd`)
    고른 앱 중 Claude로 등록하고 이유를 알린다. 둘 다 쓰려면 사용량에 따른 전환을 선택한다.
    명령이나 운영체제의 작업 관리자를 사용할 수 없거나 등록이 거부되면 앱 설치를 계속하고 미등록 사유를
    알린다. 다음 설치는 첫 설치가 아니므로 기본 등록을 다시 하지 않는다. 안내대로 `--schedule`로 켠다.
  - `--no-schedule` 또는 마법사의 `off`로 기본 등록을 건너뛴다. 이미 등록했다면
    `--uninstall --schedule --apply`로 해제한다. 어느 쪽도 대화별 백그라운드 검토와
    밀린 대화 한 건의 추가 검토 설정을 바꾸지 않는다.
  - `--schedule codex` 또는 `--schedule claude`로 한 구독을 선택한다. `--schedule auto`는
    두 명령을 등록해 매 묶음마다 Codex를 먼저 확인하고 사용량에 따라 Claude로 전환한다.
    현지 시각은 `--at HH:MM`으로 정한다(기본 09:00).
  - 새 명령을 만들 때 마법사가 모델과 추론 강도를 묻는다. 권장값을 명시하려면
    `--schedule codex --codex-review gpt-6.2-sol high` 또는
    `--schedule claude --claude-review claude-sonnet-5-6 xhigh`를 쓴다.
    `--schedule auto`에는 두 앱의 옵션을 함께 줄 수 있다. 생략한 값은 설치 시점의
    사용자 설정에서 가져오고, 거기에도 없으면 권장값을 쓴다. 검토 강도의 상한은 xhigh다.
  - 기존 `.osk/growth-command.json`은 `--schedule`로 그대로 등록한다. 두 구독을
    계속 쓰려면 `--schedule auto`로 `.osk/growth-command-claude.json`도 등록한다. 다른 값으로 다시
    등록해 Claude 전환이 빠지면 계획에서 알린다.
    설치기는 기존 명령을 덮지 않는다. 지정한 앱이 다르거나 기존 명령에 새 모델을
    지정하면 해당 파일을 확인하라고 알린다.
  - Codex는 밀린 대화 검토와 같은 독립 실행 방식을 쓴다. 읽기 전용으로 시작하고 이
    보관함의 MCP만 연결하며 다른 도구를 차단한다. Claude는 내장 도구를 끄고
    이 보관함의 MCP만 연결한다. Windows에서 배치 파일이 검토 인자를 바꿀 수 있으면
    네이티브 CLI(`codex.exe` 또는 `claude.exe`)를 쓴다.
    여러 기기에서 예약할 수 있다. 각 기기는 자기 기기의 미검토 대화를 처리하고,
    첫 설치 사본만 메타 선별과 조직 검토 등 공용 작업을 맡는다. 추가 기기의 예약은 선택 사항이다.
    기존 보관함은 담당을 지정하기 전까지 전과 같이 사본마다 공용 작업도 한다. 둘째 기기에서 예약하기 전에
    기존 검토를 이어갈 한 사본에서 `osk growth takeover`를 실행하고 동기화한다.
    [기기별 실행량과 담당 변경](multi-device-review-design.md)을 참고한다.
  - `--sync` — 동기화 데몬(아래 '동기화 데몬')을 상시 서비스로 등록하고 띄운다. 먼저
    vault가 저장소 루트인지, 로컬 `main`이 있는지, 커밋할 작성자 정보가 있는지, `origin`의 fetch 주소와 모든 push 대상
    (`pushurl`·`pushInsteadOf`를 푼 실제 전송 자리)이 공개 정본이 아닌지, 묻지 않고 push할
    수 있는지(`git push --dry-run`)를 확인한다. 미리 보기에는 원격 접속이 필요 없다.
    `setup.py --sync`가 보여 주는 `sync.origin`과 `sync.push`의 주소를 모두 확인한다. 새 원격이나 변경된
    원격은 전부 비공개이고 사용자가 선택한 목적지일 때만 `--sync --apply --sync-targets <sync.targets_id>`로
    등록한다. 주소가 바뀌면 계획을 다시 확인한다. 원격이 없는 `--sync --apply`는 로컬 커밋만 등록한다.
    확인한 fetch·push 대상은 적용 때 `.osk/sync-targets.json`에 적는다(`targets`) — 데몬은 그
    대상으로만 보내므로, origin이나 push 대상을 바꾸면 작업 등록이 `keep`이어도 다시 확인할
    변경이다. 기록에 실패하면 데몬을 등록하지 않고, 해제는 데몬을 걷은 뒤에 기록을 지운다.
- **해제.** `--uninstall`만 주면 이 vault의 osk 등록 전체를 제거하는 계획이 나온다. fork 설정의 항목, 정기
  실행 작업, 동기화 데몬(Windows는 떠 있는 데몬도 멈춘다)까지다. 명령 파일은 남긴다.
  기능 플래그를 함께 주면 그 기능만, `--harness`를 주면 그 호스트의 것만 걷는다.

vault 밖에서 쓰는 파일은 아래뿐이다(Mechanism §1-2 8항). 설정 폴더는
`CLAUDE_CONFIG_DIR`·`CODEX_HOME`을 따른다.

| 호스트 | 항목 | 파일 | 쓰는 방법 |
|---|---|---|---|
| Claude Code | MCP 서버 | `~/.claude.json`(설정 폴더를 옮겼으면 그 안의 `.claude.json`) | `claude mcp add --scope user osk-system` |
| Claude Code | 훅 세 개 | `~/.claude/settings.json` | `hooks`에 병합 |
| Codex | MCP 서버 | `~/.codex/config.toml` | 새 등록은 `codex mcp add osk-system`, 이 vault의 기존 등록 변경은 `manual_edit` 안내 |
| Codex | 훅 세 개 | `~/.codex/hooks.json` | `hooks`에 병합 |
| Kiro | MCP 서버 | `~/.kiro/settings/mcp.json` | `mcpServers`에 병합 — 등록 CLI가 없다 |
| Kiro | 훅 세 개 | `~/.kiro/hooks/osk-system.json` | osk의 훅 파일 — 사용자 항목은 남기고, 비면 지운다 |
| OpenCode | MCP 서버 | `~/.config/opencode/plugins/osk-system/mcp.json` | osk의 플러그인 폴더 — `opencode.json(c)`는 고치지 않는다 |
| OpenCode | 훅 세 개 | 같은 폴더의 `hooks.json`과 `index.js` | `index.js`가 훅을 부른다. 다른 vault의 훅이 없으면 함께 지운다 |
| Antigravity | MCP 서버 | `~/.gemini/config/mcp_config.json` | `mcpServers`에 병합 — 등록 CLI가 없다 |
| Antigravity | 훅 세 개 | `~/.gemini/config/hooks.json` | 훅 이름 `osk-system` 아래 — 다른 이름은 남기고, 비면 지운다 |

- 쓰기 전에 원래 파일을 옆에 `<이름>.osk-backup-<YYYYMMDD-HHMMSS>`로 복사한다.
- 이 vault의 osk 항목만 더하거나 바꾸거나 걷어 낸다 — 명령이 이 vault의 스크립트·서버를
  부르는지로 알아본다. 다른 항목과 다른 vault의 osk 항목은 그대로 두고 계획의 `notes`로
  알린다.
- 훅 파일은 쓰기 직전에 다시 읽어, 그 최신 내용에 osk 항목만 병합한다. 확인을 기다리는
  사이 다른 도구나 사용자가 고친 것(권한 제한·다른 훅)은 그대로 남는다. 확인한 osk
  조치 자체가 그 사이 달라졌으면 쓰지 않고 다시 확인을 요구한다.
- MCP 등록이 이 vault의 것인지는 호스트 CLI가 고치는 파일의 등록으로만 가린다 —
  Claude Code는 설정 폴더를 옮겼으면 그 안의 `.claude.json`이다. 다른 파일의 등록은
  `notes`로 알리고 건드리지 않는다. 확인한 명령이 실행 직전에도 같은지 다시 본다.
  Codex에 이미 등록한 이 vault의 MCP 서버를 고쳐야 하면 `manual_edit`로 안내한다.
  Codex가 저장 직전에도 권한을 바꿀 수 있어 설치 도구는 이 등록을 교체하지 않는다.
  앱 이름만 빠졌다면 기존 권한을 유지하고 `args` 끝에 `"--harness", "codex"`를 추가한 뒤 Codex를 재시작한다.
  Kiro·Antigravity는 등록 CLI가 없어 MCP 설정 파일에 직접 쓴다 — 훅 파일처럼 쓰기 직전의 최신 파일에
  osk 서버 항목만 병합하고, 확인한 조치와 그것이 바꿀 남의 등록이 그대로일 때만 쓴다.
  항목을 바꿀 때 사용자가 건 정책(`disabled`·`disabledTools`·`autoApprove`·`timeout` 등)은
  남긴다 — 이 vault의 옛 항목은 실행 경로만 바꾸고, 다른 vault의 항목은 그 환경·작업 폴더를
  버리고 정책만 남긴다.
  `kiro` 명령(IDE 실행기)은 판본을 물을 때(`doctor`)만 부른다.
- 다시 실행하면 이미 맞는 항목은 `keep`이다. 이 vault의 옛 항목(다른 Python 등)은 새
  항목으로 바꾼다 — 겹쳐 만들지 않는다.
- 호스트 CLI가 PATH에 없으면 MCP 등록은 사람이 할 명령(`manual`)으로 남긴다.
- Windows에서 PATH의 CLI가 배치 파일(npm이 까는 `claude.cmd`·`codex.cmd`)이면 Windows가 그것을
  `cmd /c`로 돌린다. setup은 공백과 cmd 특수문자(`&` `|` `<` `>` `^` `(` `)` `,` `;` `=`)가 든
  인자를 쌍따옴표로 싸서 넘긴다 — 인용 없는 `&`는 명령을 갈라 `C:/R`을 등록한다. 쌍따옴표
  안에서도 cmd가 푸는 `"` `%` `!`가 든 경로는 계획의 오류로 멈추고 아무것도 쓰지 않는다.
  PowerShell도 공백 없는 인자는 `.cmd`에 인용 없이 넘기고, npm이 함께 까는 `.ps1`을 먼저 고른다.
  그래서 `manual`과 doctor가 안내하는 등록 명령은 그런 인자가 있으면
  `cmd /d /c --% claude mcp add … -- "C:/R&D/…"`처럼 cmd로 실행 대상을 정해 cmd의 인용으로 쓰고,
  명령이 여럿이면 cmd의 `&`로 잇는다. cmd는 `.exe`·`.cmd`만 찾으며 실행 정책과도 무관하다.
- 사람이 할 일은 보고의 `human`에 있다: Codex 훅 신뢰(`/hooks`), Kiro 작업 폴더 신뢰,
  세션 재시작, 기준선 커밋, 새 세션 뒤의 연결 점검, 고른 기능의 구독 로그인·첫 정기
  실행·origin 확인.

고른 기능의 운영체제 등록은 아래뿐이다(`osk.services`). `<해시>`는 vault 경로의 해시
여덟 자리다 — 한 기기의 여러 vault가 겹치지 않는다.

| 운영체제 | 등록 | 자리 | 쓰는 방법 |
|---|---|---|---|
| Windows | 정기 실행(매일)·동기화 데몬(로그온할 때) | 작업 스케줄러의 `osk-growth-<해시>`·`osk-sync-<해시>` | `Register-ScheduledTask` |
| macOS | 〃 | `~/Library/LaunchAgents/com.osk-system.{growth,sync}.<해시>.plist` | `launchctl bootstrap` |
| Linux | 〃 | `~/.config/systemd/user/osk-growth-<해시>.{service,timer}`·`osk-sync-<해시>.service` | `systemctl --user enable --now` |

- 기기가 꺼져 예정 시각을 넘기면 Windows는 작업 스케줄러의 `StartWhenAvailable`,
  Linux는 systemd 타이머의 `Persistent=true`로 다음 기회에 한 번 실행한다.
  macOS는 매일 정해진 시각(`StartCalendarInterval`)과 로그인할 때(`RunAtLoad`)에
  `growth run --daily --due HH:MM`으로 확인한다. 시각은 기기의 현지 시각이다.
- Mac에서는 마지막 예정 시각이 등록·교체(plist 수정 시각)보다 앞서거나, 그 예정 시각
  이후 끝난 정기 실행이 `.osk/growth/days.jsonl`에 있으면 `not_due`로 끝난다.
  일괄 실행(`--backlog`)은 세지 않는다. 며칠을 놓쳐도 한 번만 돌고 하루 한도는 그대로다.
  [기존 Mac의 예약 갱신](UPGRADING.ko.md#macos-정기-실행).
- 같은 기기에서 같은 vault의 정기 실행이 이미 돌고 있으면 다음 호출은 `busy`로 끝난다.
  수동 `--daily`도 같은 하루 예산을 쓰므로 겹쳐 돌지 않는다. `--due`가 없으면 예정 시각
  판정만 건너뛴다.
- 이 vault의 등록인지는 명령이 이 vault의 `growth_run.py`·`sync_daemon.py`를 부르는지로
  가린다. 옛 안내서의 이름(`osk-domain-growth`·`osk-sync-daemon`, 예시의
  `com.example.ltm-vault-daemon`·`ltm-vault-daemon`)으로 손수 만든 등록도 명령이 이 vault
  안의 파일을 부르면 이 vault의 것이다 — 걷어 내고 위의 이름으로 만든다(`replace`).
  이 vault를 부르는 다른 등록은 `notes`로 알리고 건드리지 않는다.
- 바꾸거나 걷어 내는 등록의 원래 정의는 먼저 `~/.osk-system/backups/`에 남긴다(Windows
  작업은 내보낸 XML). 서비스 관리자의 폴더에 두면 관리자가 백업까지 읽는다.
- Windows 작업은 `pythonw.exe`로 돌아 창이 뜨지 않는다. 정기 실행의 보고는 실행마다
  `.osk/growth/scheduler/<시각>.log`에, 데몬의 알림은 git 디렉터리의 `osk-sync-daemon.log`에
  남는다. 동기화 작업은 `cmd.exe`로 `SYNC_ENABLED=1`을 세우고 데몬을 떼어 띄운다.
- Windows 작업은 우선순위 5(보통 등급)로 등록한다. 작업 스케줄러의 기본 7은 BELOW_NORMAL이라,
  다른 일이 CPU를 채우면 작업과 그 git이 굶은 채 mutation 잠금을 쥔다. 우선순위가 다른 이
  vault의 작업은 다시 등록한다.
- 실행 직전에 다시 계획해, 확인한 뒤 등록이 바뀌었으면 하지 않는다.
- 정의가 같아도 서비스 관리자에 올라가 실제로 돌고 있지 않으면 다시 등록한다 — 등록
  명령이 실패해 파일만 남았거나 사용자가 꺼 둔 경우다. launchd는 `launchctl print`,
  작업 스케줄러는 작업의 사용 여부를 본다. systemd는 `is-enabled`와 `is-active`를 함께
  본다 — `enable --now`는 링크를 만든 뒤 시작에서 실패할 수 있다. 정기 실행은 timer를
  본다(oneshot service는 실행 사이에 늘 꺼져 있다).
- 서비스 관리자가 없는 기기에서는 등록하지 못한다(오류). 해제는 걷을 등록이 없다고 알리고
  다른 해제를 계속한다.

## Windows

엔진은 Windows에서도 돈다(잠금은 `msvcrt`, tz는 `tzdata` 패키지로 보충한다).
이 문서의 명령은 POSIX 표기이니 아래 셋만 바꿔 읽는다.

Git Bash에서 Windows 네이티브 도구를 쓰면 `/repos/...`·`/sdcard/...` 인자가
경로로 변환될 수 있다. [네이티브 명령 경계](WINDOWS-SHELL.md)의 호출별 예외,
출력 보존, 쓰기 후 본문·해시 검증 규칙을 따른다. OSK 버전 회귀와는 별개다.

| | POSIX | Windows (PowerShell) |
|---|---|---|
| 인터프리터 | `python3.12` | `py -3.12` |
| venv 실행 파일 | `.venv/bin/python` | `.venv\Scripts\python.exe` |
| 환경변수 + 명령 | `VAR=값 명령` | `$env:VAR="값"; 명령` |

준비와 CLI는 이렇게 된다:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r _governance\_engine\requirements.txt
$env:PYTHONPATH="_governance\_engine"; .venv\Scripts\python.exe -m osk.cli validate
```

환경변수는 그 세션에만 남는다. 여러 명령을 이어 쓸 것이면 `$env:PYTHONPATH`를
한 번만 두고 이후 명령에서는 생략한다. `cmd.exe`라면 `set VAR=값`을 별도 줄에
쓴다(`set` 뒤 값에 따옴표를 붙이면 따옴표까지 값이 된다).

데몬의 상시 실행은 `scripts/`의 launchd·systemd 예시에 해당하는 것이 없다 —
**작업 스케줄러**에 로그온 작업으로 등록한다. `sync_daemon.py`는 **절대 경로**로
띄운다(`osk.update`는 그 경로로 데몬 프로세스와 작업을 찾는다). 작업 스케줄러에는
작업별 환경변수가 없으므로 동작을
`cmd.exe /c set SYNC_ENABLED=1&& start "" <REPO>/.venv/Scripts/pythonw.exe <REPO>/_governance/_engine/sync_daemon.py`로
둔다. `setup --sync`가 이 작업을 만든다(위 '설치 도구'). 손으로 하는 등록 명령은
[시작 안내서](GETTING-STARTED.ko.md#선택-git으로-vault-동기화하기)에 있다.

## MCP 서버

에이전트가 이 체계를 다루는 **유일한 외부 표면**이다. 일반 연결의 도구는 열넷이며 그
목록의 정본은 Mechanism §6-2 7항이다 —
`overview` `search` `read_node` `run_validators` `create_node` `update_node`
`rename_node` `move_nodes` `move_cluster` `delete_node` `record_candidate` `cite_round`
`read_cited` `scope_memory`.

활성 율령에 따라 사용자상을 살피는 단독 대화 검토·사용자 종합 검토·사용자상 정리 검토에만
`search_person`이 추가된다. 이 연결에서 해당 율령 전문을 읽고 나서 쓴다.

대화 원문은 하네스 전사에 남고 vault로 옮기지 않는다(시행령 §2 2항). 노드의 근거가
필요한 턴만 `cite_round`가 `_cited/`에 남긴다 — 엔진이 전사에서 사용자 발화를 옮기고,
에이전트 응답은 원본 위치와 해시(필요하면 요지)로 둔다. 호출자는 훅이 준
`conversation="<하네스>/<대화 ID>"`와 그 턴 사용자 발화의 짧은 일부(`quote`) 또는 턴
ID(`turn`, `-1`=최신)만 보낸다(아래 [대화 추적과 인용](#대화-추적과-인용-integration-capture--cite_round)).
턴 ID는 그 대화에서 한 턴만 가리키는 앞 8자 이상이면 된다. 대화 안 검토와 Stop fork 검토는 범위를
위치와 짧은 ID로 알린다. 압축 등으로 그 턴이 문맥에 없으면 `read_cited(conversation=…, through=<검토 snapshot>)`가
검토 범위의 턴을 한 번에 연다 — 턴마다 발화와 응답을 각 1500자까지 고른 선별본이다.

인용 기록은 작업 검색에서 빠지므로(헌법 11조 3항) `read_cited`는 질의가 아니라
**좌표**를 받는다. 노드 관측 절의 좌표(`c38d8ef2#46`)나 옛 `derived-from`의 `경로#N`을
그대로 넣으면 그 라운드가 열린다 — 근거에서 증거로 가는 데 번역이 끼지 않는다. 좌표를 모르면 인자 없는 `read_cited`로
루트 기록 목록부터(옛 scope 자리는 `space`), 경로만으로 라운드 목차부터 본다.

새 기록의 물리 저장소는 **루트** `_cited/.records/*.txt`다 — Space 밖의 상설 비노드 구획이며
scope나 Person 아래에 두지 않는다(헌법 4조 3항). 구판이 scope 아래 `_cited/`·`_raw/`와
`00_Person/_cited/`에 남긴 기록과 그 좌표(`.md` 포함)도 계속 읽으며, 같은 이름의 옛 기록은
정본으로 남아 새 인용을 받는다. 옛 자리의 기록을 루트로 옮기는 일은 별도 변경집합이다. 구
`.md` 기록을 옮길 때는 [숨김 원료 이관 절차](raw-storage-migration.md)를 따른다.

보호영역 권위와 pin은 **표면에 영구히 노출하지 않는다**(Mechanism §6-2 2항).
지정·해제·승인·반려의 발의는 사용자 전속이므로 아래 CLI에만 있다.

**도구만 사용**하려면 `public-docs/mcp.json.example`의 `<REPO>`를 바꿔 연결한다.
**자동 포착까지 확인**하려면 해당 앱의 MCP 등록에 `--harness`와 앱 이름을 넣고 훅 세 개도 등록한다.
새 대화 첫 입력으로 **Verify OSK activation**을 보내고, 답변이 끝난 뒤 아래 [연결 점검](#연결-점검-doctor)을 따른다.

Claude Code에 user scope로 등록:

```bash
claude mcp add --scope user osk-system -- <REPO>/.venv/bin/python <REPO>/_governance/_engine/mcp_server.py --harness claude
```

JSON 설정 파일을 직접 쓰는 클라이언트(Antigravity의
`~/.gemini/config/mcp_config.json` 등)는 `public-docs/mcp.json.example`에서
`<REPO>`를 바꾼다. 자동 포착을 확인하려면 `"--tools-only"`도
`"--harness", "antigravity"`나 `"--harness", "kiro"`로 바꾼다. Codex는 TOML(`~/.codex/config.toml`)을 읽으므로 JSON을 베끼지
않고 `codex mcp add osk-system -- <REPO>/.venv/bin/python <REPO>/_governance/_engine/mcp_server.py --harness codex`로
등록한다. 전송은 stdio다.

Windows에서는 두 경로의 실행 파일 부분이 `.venv\Scripts\python.exe`가 되고,
JSON 안의 역슬래시는 `\\`로 이스케이프한다 —
`"command": "C:\\vault\\.venv\\Scripts\\python.exe"`.

대상 인스턴스는 `OSK_VAULT_ROOT`로 바꿀 수 있다. 지정하지 않으면
`_governance/_engine/`에서 두 단계 위(= `_governance`의 부모)를 vault 루트로 본다.

Claude Code는 서버가 30초 안에 연결되지 않으면 그 세션에 osk 도구를 싣지 않는다. 서버의 기동은 평소 1초
남짓이지만, 기계가 바쁜 순간에는 프로세스가 뜨는 것 자체가 열 배 넘게 느려져 이 제한을 넘을 수 있다(#261).
그런 세션이 보이면 환경 변수 `MCP_TIMEOUT`(밀리초)으로 제한을 늘린다 — 예: `MCP_TIMEOUT=60000`.

## CLI

```bash
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli --help
sh osk-cli.sh --help       # vault 루트의 런처 — 같은 것(Windows: .\osk-cli.cmd)
```

| 명령 | 하는 일 |
|---|---|
| `validate` | 검증기 수트 전체 |
| `status` | 체계 현황 |
| `search` / `view` | 작업 검색 / 열람 검색 |
| `search-index` | 로컬 Ollama의 bge-m3로 검색용 제목·요약 색인을 준비하거나 갱신 |
| `check` | 권한 사전 검사 |
| `rename` | 노드 개명 — 같은 군집 안에서 제목·파일명을 바꾸고 들어오는 링크를 자동 갱신 |
| `validators` | 검증기 활성화 현황. 기록이 없는 규칙은 위반이 0이면 엔진이 켜고(하루 한 번 잰다), 해제·재활성화는 **사용자 전속**이다 (시행령 §11 3항 · Mechanism §6-1) |
| `integration capture` / `integration status` / `integration prompt` / `integration review` | 실제 대화별 포착·통합 대기·검토 결과 |
| `integration list` / `integration catchup` | 알려진 대화의 통합 대기 목록·종료 꼬리 따라잡기 |
| `integration reopen` | 저장·인용 라운드를 정정한 쪽이 그 라운드를 읽은 검토를 다시 연다(`--ref` 반복, `--reason`) |
| `developer status` / `developer enable` / `developer disable` | 이 기기와 보관함의 판 확인, 새 대화부터 평가 시작, 평가 중지 |
| `developer show` / `developer exclude` / `developer delete` | 대화별 검토 결과 조회, 한 대화의 평가 삭제와 제외, 모든 평가 삭제 |
| `developer report` | 이 기기에 남아 있는 피드백 집계와 개선 과제 검토 |
| `growth plan` / `growth prompt` / `growth run` / `growth review` / `growth checkpoint` | Scope 비교 후보·미리보기·한정 실행·Domain 검토 결과·개별 작업 즉시 기록 |
| `growth takeover` | 이 사본을 [공용 검토 담당으로 지정](multi-device-review-design.md#3-담당-변경) |
| `growth status` | 이 사본의 담당 여부, 현재 대기량과 기간별 성장 근거를 구분하는 읽기 전용 보고서 — [분모·판독 한계](growth-status.md) |
| `fork unseal` | 원본을 확인할 수 없는 과거 차단을 직접 검토한 사용자가 대화형 터미널에서만 해제한다. `--harness <이름>` 필수 |
| `fork doctor` | 구독 fork 준비 점검 — 시작/입력 훅과 같은 판정과 근거, 상태·설정을 쓰지 않는다 (아래) |
| `display` | 인자 없이 이 기기의 표시 설정을 조회한다. `--language ko`로 언어를 고정하고 `--language auto`로 자동 판단을 다시 켠다. `--app APP --folder-tip off`로 해당 앱의 폴더 권유만 끈다. |
| `doctor` | 이 기기의 하네스 연결과 vault 이행 점검 — MCP·훅 등록, 훅 실행 기록, 문맥 전달, 판본, fork 판정, 남은 일괄 이행. 읽기만 한다 (아래). `--vault`는 vault 내용 점검 — 남은 이행, 기록 충돌, 검증기 위반, 허브 요약 점검, 로컬 의미 색인 상태(`의미 색인`), 대장 크기(`대장 크기`), 정기 검토의 잔재(재검토 후보·포착 막힘·scope 복구·정돈·보호영역 대기), 대화 검토 적체(예상 토큰과 `growth run --daily --backlog`). `doctor --help`에 `--plan`이 있으면 `--migrate`, `--repair`, `--repair unsourced`는 한 번에 적용한다. 미리 보려면 해당 명령에 `--plan`을 붙인다. `--told <표>`는 점검 실패 알림을 사용자에게 전했다고 적는다 — 사용자 화면이 없는 호스트에서 에이전트가 알림에 실린 명령 그대로 부른다. `--health`는 갱신이 앞뒤를 견주려고 읽는 상태(검증기 위반 전수, 남은 이행과 수리할 것의 수)를 JSON으로 낸다 — `checks`를 붙이면 이행과 수리는 세지 않는다 |
| `organization plan` / `organization review` | 선택한 Scope·기존 Domain의 긴 노드 구간 검토와 참조·허브·분화 완료 확인 |
| `sm show` / `sm write` | scope 기억 — SessionStart 훅 경로(아래) |
| `routing show` / `routing bind` / `routing unbind` / `routing primary` / `routing keep` | 프로젝트 결속 — 결속 집합·주된 scope 조회(생략하면 검토 대상), 집합 증감, 주된 scope 지정(**사용자 전속** — 단말 확인을 거치며, 검토의 결정 묶음은 실행기가 적용), 결속 검토의 유지 판정(조직 검토 작업이 없는 프로젝트) (Mechanism §6-2 6항) |
| `roots show` / `roots declare` / `roots retire` / `roots mount` / `roots unmount` | 외부 루트 — 별칭마다 선언·이 기기의 위치 조회, 별칭의 선언·해제(대장, 모든 기기), 이 기기의 위치 지정·삭제(`.osk/roots.json`). 조회 밖은 **사용자 전속** — 단말 확인을 거친다 (시행령 §2 8항 · Mechanism §1 6항) |
| `rechecks` | 근거 재검토 후보 전체 — 근거가 바뀐 참조 노드 (시행령 §7 2항, 아래) |
| `tidy list` / `tidy prompt` / `tidy settle` / `tidy discard` | 정돈 — 미처분 퇴출 항목의 목록·전용 세션 프롬프트·처분 기록, 경유 노드 폐기 (Mechanism §9-3 · Workbench 계약 §3, 아래) |
| `protect` / `unprotect` | **사용자 전속** — 보호영역 지정·해제 |
| `approve` / `revert` | **사용자 전속** — 변경집합 승인·반려 |
| `case list` / `case dismiss` / `case docket` / `case adjudicate` | 사건부 — 심의를 기다리는 충돌 후보와 열린 사건의 목록, 후보의 각하·입건, 사건의 판결(기각·수정·존치). 확인을 묻지 않으므로 에이전트도 실행한다 (헌법 제12조 · 시행령 §9 · Mechanism §4) |
| `store-reconcile` | 내용 주소 저장소를 파일 이름 기준으로 판독·이행 (EOL 이행) |
| `update` / `release` | 갱신 / 릴리스 선언 — 인자를 그대로 위임한다 |

**로컬 의미 검색**을 사용하려면 Ollama가 같은 기기의 `127.0.0.1:11434`에서 실행 중일 때
`ollama pull bge-m3` 후 vault 루트에서 `sh osk-cli.sh search-index`를 한 번 실행한다
(Windows PowerShell은 `.\osk-cli.cmd search-index`).
이후 일반 `search`와 `view`, MCP `search`가 어휘 순위의 첫 세 결과를 앞에 두고 여덟 번째까지
어휘 상위 40건과 코사인 유사도 `0.42` 이상인 의미 상위 40건의 역순위 합(`Σ 1/(60+순위)`)으로
결합한다. 반환 순서가 결합 순위이며 `score`는 기존 어휘 점수다. 어휘 일치가 없는 후보의 `score`는
0이다. 색인은 무시되는 로컬 파일 `.osk/search-vectors.sqlite3`에 두며 `osk doctor --vault`로
색인 상태를 점검할 수 있다. 제목·요약이 바뀌면 현재 내용의 벡터만 쓴다. 미색인 변경이 24개 이하면
검색 때 갱신하며, 그보다 많은 일괄 변경이나 모델 교체·파일 손상 후에는 `search-index`를 다시
실행한다. 색인이 없거나 로컬 모델을 쓸 수 없을 때는 어휘 검색으로 답한다.

보호영역 권위(`protect`·`unprotect`·`approve`·`revert`)는 MCP로 노출되지 않는다.
헌법 10조 1~2항이 지정·해제·승인·반려를 사용자에게 전속시키고, 표면은 그 경계를
물리적으로 지킨다(Mechanism §6-2 2항). 이 명령들은 대화형 단말을 요구하며,
표준입력이 단말이 아니면 묻지 않고 중단한다 — 파이프로 무인 승인이 성립하지
않게 한다.

사건부의 처분(`case dismiss`·`case docket`·`case adjudicate`)은 이와 달리 단말 확인을
거치지 않는다. 처분은 사용자의 것이지만 에이전트는 사용자의 지시로 움직이므로, 엔진은 실행을
사용자의 지시로 보아 묻지도 경고하지도 않는다 — 에이전트가 셸에서 실행해도 된다(MCP 도구는
아니다). 처분을 기다리는 후보가 있으면 세션 시작 안내와 `overview`의 `case_candidates`가
알린다. 입건은 사건 기록(`_ledger/case/CASE-<연도>-<일련>.md`)을 만들고 당사자
노드에 `conflicts` 표지를 단다. 판결의 기각·수정은 표지를 떼고, 존치는 표지를 상대 당사자로
서로 치환한다. 수정 판결의 변경은 판결 전에 평소의 쓰기로 노드에 반영하고, 판결문(`--text`)에
무엇을 고쳤는지 적는다.

`osk case list`와 `doctor --vault`에서 중단된 입건과 판결을 확인한다. `incomplete`에
`command`가 있으면 기존 처분과 당사자를 확인한 뒤 그 명령을 다시 실행한다. 이미 기록된
수정 판결은 판결문을 다시 입력할 필요가 없다. 같은 후보에 대해 기기마다 서로 다른 처분을
기록했고 어느 쪽이 나중인지 확인되지 않으면 `conflicts`에 두 기록의 식별자가 표시된다.
이때는 관련 처분과 판결을 멈추고 병합된 대장과 사건 기록을 검토한다. 파일의 줄 순서만으로
처분을 정하거나 기록을 지우지 않는다.

`check`는 적용 봉투를 기계로 평가할 수 있기 전까지 **언제나 보류를 낸다**. 강제할
수 없는 것을 강제한 척하지 않는다.

### v7의 사용자상 검토

대화 검토를 사용하고 있다면 v7부터 따로 설정할 필요가 없다. 예를 들어 “오늘은 회의가 있어서
점심은 간단히 먹었어”라고 말한 일도 기억할 수 있다. 주기 검토는 여러 경험을 함께 살펴
어떤 상황에서 무엇을 바랄지 짐작하고, 새 경험에 비추어 그 해석을 다시 살핀다.

- **확인** — “OSK가 나에 대해 뭘 기억해? 왜 그렇게 생각했는지도 보여 줘.”
- **정정** — “그건 내 취향이 아니라 그날 일정 때문이었어. 기억을 고쳐 줘.”
- **범위 변경** — “앞으로 여행 이야기는 사용자상에 기록하지 마.”
- **중지와 재개** — “나에 대한 분석을 멈춰 줘.” 또는 “지금부터 다시 시작해 줘.”

첫 단독 대화 검토 때 `00_Person/User Profile/`에 목차와 검토 규칙이 생긴다.
기존 `사용자상` 폴더가 있으면 이름과 내용을 그대로 쓰며 새 폴더를 만들지 않는다. 이 규칙과
저장한 글은 보관함을 동기화하는 기기와 앱에서 공유한다. 기존에 제외하거나 중지한 범위는
유지된다. 중지해도 이미 저장한 글은 열람·정정할 수 있다. 재개하면 그때부터 다시 살핀다.
앱별로 꺼 둔 검토가 켜지지 않으며 개발자판의 평가 기능과도 독립적이다.

일지·메모·저작은 평소처럼 찾을 수 있고, 주기 검토는 이 글에서도 성향을 추론할 수 있다. 일반 검색에서는 개별 관찰을 빼고 작업과 관련된
해석을 가설로 최대 한 편 보여 준다. 가설만으로 에이전트가 사용자를 대신해 행동할 수는 없다.
[검토 절차](person-review.md)와 [검색 범위](person-search.md)를 참고한다.

### 개발자판의 대화별 평가

이 기기의 같은 보관함을 쓰는 앱 전체에 적용한다. 일반판과 같은 엔진을 쓰며
개발자판을 선택해도 개인 기억 권한이나 검토 주기는 바뀌지 않는다. 평가 때문에
대화를 다시 읽거나 모델을 따로 실행하지 않는다.

| 요청 | 기존 설치에서 실행할 명령 |
|---|---|
| 현재 판과 보존 기간 확인 | `developer status` |
| 지금부터 시작하는 대화의 평가 켜기 | `developer enable` |
| 모든 대화를 구분해 보기 | `developer show` |
| 특정 대화 보기 | `developer show --harness HOST --conversation ID` |
| 피드백을 모아 다음 개발 과제 제안받기 | `developer report` |
| 한 대화의 평가를 지우고 계속 제외 | `developer exclude --harness HOST --conversation ID` |
| 수집과 조회 중지 | `developer disable` |
| 저장된 평가 전체 삭제 | `developer delete` |

대화가 시작된 시각을 확인할 수 없거나 선택 이전부터 진행 중이었다면 평가하지 않는다.
해제 후 다시 켜거나 켠 채로 전체 삭제하면 그 뒤에 시작하는 대화만 대상으로 삼는다.
대화별 제외 설정은 유지한다. 전체 삭제는 평가만 지우며 일반 기억과 검토 이력은 유지한다.

대화 안 검토, 답변 후 별도 검토, 일괄 검토에서 보존 판단을 먼저 내린 뒤
`feedback`에 개발에 도움이 될 이야기를 자유롭게 쓴다. 대화 속 구체적인 사례나
검토 중 검색해 본 내용도 담을 수 있다. 새로 저장할 지식이 없어도 피드백을
남길 수 있다. OSK가 검토 구간을 자동으로 연결한다.

> 지난번에 정한 마감일 표기법을 찾아서 초안에 바로 쓸 수 있었다. 그런데 그 아래에
> 같은 규칙을 안내하는 문단까지 붙어서 사용자가 지웠다. 초안에 이미 반영했다면
> 안내를 생략해도 좋겠다.

검토가 보류되면 평가도 남지 않는다. 완료된 검토의 `state`는 아래처럼 구분한다.

| 값 | 의미 |
|---|---|
| `recorded` | 검토자가 작성한 피드백을 저장함 |
| `not_submitted` | 검토자가 평가를 제출하지 않음 |
| `invalid` | 피드백이 문자열이 아니거나 검토 구간이 달라짐 |
| `unobservable` | 평가할 수 있는 완료된 사용자 요청이 없음 |
| `source_unverified` | 원본이 없거나 최근 확인한 상태와 달라져 평가 내용을 숨김 |

평가 파일은 대화 추적 정보와 같은 기기 로컬 영역에 둔다. Git 저장소에서는 Git 내부
디렉터리, 그 외에는 기기의 임시 디렉터리에 둔다. 파일명은 `osk-developer-*`로 시작한다.
대화는 불투명한 키로 구분한다. 피드백에 개인적인 사례를 포함할 수 있다.
엔진은 저장 전에 API 키 등 알려진 형식의 비밀값을 가린다.
OSK는 피드백을 개발자에게 전송하지 않으며 평가 파일은 Git 동기화 대상에서도 제외된다.
30일이 지난 평가는 다음 평가 자료 조회·기록 때 지운다. 원래 앱의 대화 기록과 기기 내
작업자 로그(`.osk/growth/runs/`)에는 평가 응답이 남을 수 있다. 평가 삭제는 이들 기록에
손대지 않는다. 피드백은 일반 검색, 프로젝트 요약, 동기화 대장에 넣지 않는다.

### 피드백으로 다음 개발 과제 찾기

에이전트에게 **“최근 피드백을 보면 OSK에서 뭘 먼저 개선해야 해?”**라고 묻는다.
OSK가 이 기기에 남아 있는 최근 30일간의 피드백을 집계한다. 요청을 받은 에이전트가
사례를 읽고 반복되는 문제, 지켜야 할 성공 사례와 반례를 찾아 개선안과 검증 방법을 제안한다.
별도로 보고서를 저장하거나 이슈를 올리지 않는다.

예를 들어 이미 적용한 규칙을 또 안내해 사용자가 지운 기록이 세 구간에 있어도
모두 같은 대화라면 영향을 받은 대화는 하나다. 아직 적용하지 않은 규칙을 알려 줘
실수를 막은 사례까지 있다면, 이미 적용된 경우에만 안내를 생략하는 실험을 제안할 수 있다.
검토 구간 수만으로 실제 사건 수나 사용자 수를 추정하지 않는다.

`developer report`는 집계와 근거를 에이전트에게 제공한다. 평가 누락·원본 미확인은
사례와 구분하며, 진행 중이거나 검토가 남은 대화는 따로 센다. 개발자판을 켜기 전 대화,
제외하거나 삭제한 자료는 집계하지 않는다. [보고 절차](OPERATE-AGENT.md#developer-report)에서
근거별 집계와 판본 비교의 한계를 확인할 수 있다.

### scope 기억 주입 훅 (`sm show`)

scope 기억은 그 scope에서 **지금 살아 있는 배울 점**이며 상한이 있다(Mechanism §9-2).
모든 세션과 기기가 같은 것을 보므로 **세션 한정 작업 상태는 적지 않는다.**
상한은 저장 용량의 제한이 아니라 **승격의 문턱**이다 — 넘기면 쓰기를 거부하고, 자리값
못하는 엔트리를 먼저 정리한 뒤 그래도 모자라면 노드로 올리게 한다.

**전문이 세션 시작에 문맥에 있어야 이 압력이 작동한다.** 도구를 불러야 보이는 것이면
보이지 않고, 보이지 않는 것은 통합되지 않는다. `CLAUDE.md`에 "쓰라"고 적어 두는
것으로는 부족하다 — 지시는 읽히지만 눈앞에 없으면 쓰이지 않는다.

```bash
.venv/bin/python -m osk.cli sm show --session <프로젝트 키>
```

**프로젝트 키는 훅이 작업 폴더에서 정한다**(`open-hwp`·`rhwp` 꼴) — 세션(대화)과 다른 것이다.
하네스가 주는 1회용 대화 id(UUID)는 프로젝트 키가 아니라 쓰기 표면이 거부한다(Mechanism §6-2
6항). 한 프로젝트는 여러 scope에 결속될 수 있고 그중 하나가 주된 scope다(시행령 §3 10항):
`space`를 뺀 쓰기는 주된 scope에, 다른 scope를 명시한 쓰기는 그 scope에 가며 결속에 더해진다.
주된 scope는 쓰기가 아니라 지정으로 생긴다 — 대화 검토의 소속 판정(`integration review`의
`primary_scope`)이나 `routing primary`가 적는다. v5.2 전의 결속 기록은 주된 scope로 읽는다.
동봉된 훅은 **본 저장소 디렉터리 이름**을 키로 쓴다(워크트리는 `git-common-dir`의 부모로
접히므로 워크트리마다 키가 갈리지 않는다. 서브모듈·bare 저장소는 자기 이름). 결속 행에는
저장소의 뿌리 커밋(`repo`)이 함께 적히고, 그 키의 첫 소유자와 뿌리가 겹치지 않는 저장소는
`<이름>-<뿌리 앞 8자>` 키를 받는다. 뿌리는 체크아웃한 브랜치가 아니라 브랜치·원격 추적
브랜치 전체의 뿌리 합집합이다(stash·notes 제외). 사본마다 `<git 공통 디렉터리>/osk-repo-identity`에
캐시되고, 브랜치 끝점이 바뀌면 새 커밋만 걸어 뿌리를 더한다. 한 번 배정된 파생 키는 결속 행에
그 저장소의 뿌리와 함께 기록되어, 뒤에 받은 브랜치가 뿌리를 더해도 바뀌지 않는다.

**출력은 JSON이 아니라 전문 그대로다.** 훅이 이 값을 문맥에 그대로 넣으므로, 감싸는
껍데기가 있으면 훅마다 벗기는 코드를 쓰게 된다. 결속이 없으면 빈 출력이고 주입할 것도
없다 — 오류가 아니다. 상태 전체가 필요하면 `--json`을 준다.

결속이 아직 없으면 **빈 출력에 종료코드 0**이다 — 새 저장소의 첫 세션이 그 상태이므로
오류가 아니다. 훅은 stdout을 그대로 쓰면 된다.

**같은 훅이 정돈도 싣는다**(Mechanism §9-3). scope 기억의 상한 초과 거부 직후에 잘려 나간
줄은 퇴출 기록부 `_ledger/evictions.jsonl`에 `evict`로 남는다(§9-2 12항) — 엔진은 자르지
않으며 호출자가 스스로 뺀 것을 적을 뿐이고, 거부와 무관한 평소의 정리는 적지 않는다.
결속이 선 세션이 시작되면 훅은 그 scope의 미처분 항목 중 **오래된 것부터 3건**과
Workbench의 경유 노드를 함께 실어 첫 도구 호출에 처분을 함께 실으라고 지시한다. 벽이
아니다 — 본 작업이 먼저면 넘어가도 되고 항목은 대장에 남는다. 출구는 노드로 증류·기존
노드에 통합·폐기이며, 어느 쪽이든 `settle`을 적어야 처분이다. 판단 이유는 `--reason`으로
남기고, 한 조각이 여러 노드로 갔으면 `--target`을 되풀이한다(대상마다 `settle`이 하나씩
적힌다):

```bash
.venv/bin/python -m osk.cli tidy list                                  # scope별 미처분·나이
.venv/bin/python -m osk.cli tidy settle <rid> node --target "<노드 제목>" --reason "<이유>"   # 증류 (통합은 merged)
.venv/bin/python -m osk.cli tidy settle <rid> discarded --reason "<이유>"                    # 폐기
```

경유 노드의 출구는 넷이다(Workbench 계약 §3) — Domain 이동·scope 이동·통합·폐기. 정리
세션이 내용을 정본 노드로 옮기고 경유지에 남긴 노드도 있으므로, 착지시키기 전에 경유지에
온 경위(vault git 이력)를 본다. 폐기는 들어오는 참조와 scope 기억의 언급이 없을 때만 되고,
사용자가 확인한 판에서만 지운다 — 기록은 vault의 git 이력이 맡는다:

```bash
.venv/bin/python -m osk.cli tidy discard "<경유 노드 제목>"                    # 지울 판의 해시를 알린다
.venv/bin/python -m osk.cli tidy discard "<경유 노드 제목>" --confirm <hash>   # 확인받은 판을 지운다
```

건너뛴 것은 `osk status`의 `evictions`에 보인다. 가장 오래된 항목이 **14일**을 넘으면
훅이 "정돈이 밀렸다"를 주입문 맨 앞에 세우고, 그래도 밀리면 `tidy prompt`가 **전용 정돈
세션의 프롬프트**를 낸다 — 새 세션에 붙여 넣으면 되며, 스케줄러가 있으면 그 프롬프트로
`claude -p`를 띄울 수 있다(전용 세션은 그 scope를 `space`로 명시한다, 승인은 우회하지 않는다).

쓰기는 stdin으로 전문을 받아 **전체 치환**한다. 기존 내용이 있으면 `--expect-hash`가
필수다. **이 명령은 git을 부르지 않는다** — 동기화는 데몬이 맡는다.

```bash
printf '%s' "$새전문" | .venv/bin/python -m osk.cli sm write   --session <키> --expect-hash <방금 받은 hash>
```

### 대화별 검토 훅 (최종 답변 Stop 9회)

구독 fork 실행기를 연결한 하네스는 **성공한 최종 답변의 Stop 9회마다** 자기 대화의
미검토 완료 라운드를 최대 15개 골라 백그라운드 검토한다. 도구 호출·중간 질문·실패·
중단은 계수하지 않으며 완료 ID로 중복 Stop을 제거한다. SessionStart와 UserPromptSubmit은
최초 기준점 설정과 포착만 맡고 이 계수를 올리지 않는다. 시작·입력·Stop 훅은 전사 전체를
분석하지 않는다. Claude Code와 Codex의 입력 훅은 앞선 턴의 종료 신호가 없고 저장 기록으로
중단 여부를 확인할 수 없을 때만 전사 끝에서 중단 기록을 찾는다.
전사가 바뀌었을 때만(크기·시각) 분리 작업자가 포착하고(fork를 띄우는 Stop은 그
실행기가 포착한다), 세션 시작은 대화의 착지만 고정하고 마지막 포착 때의 대기를 싣는다. 기존 대화를 처음 연결할 때
과거 답변을 몰아서 실행하지 않으며, 이후 같은 대화의 재개는 계수를 초기화하지 않는다.
UserPromptSubmit의 입력 계수는 별도로 계속 올려 fallback에 대비한다. 이 입력 계수가
백그라운드 모델 실행을 트리거하지는 않는다.

**밀린 대화 한 건의 추가 검토.** Codex와 Claude Code는 원 대화의 검토가 끝나면
같은 기기에서 같은 하네스로 나눈 다른 대화를 별도 구독 세션으로 검토할 수 있다.
짧은 대화만 이어져 이 기기·저장소에서 24시간 동안 완료한 대화 검토가 없으면
9회에 이르기 전에도 새 최종 답변이 성공한 뒤 확인한다. 이때 대기 목록은 하네스별로
한 시간에 한 번까지 확인한다. 사용자의 입력이나 Stop 훅에서 기다리지 않는다.

- 검토하지 않은 첫 요청이 12시간 이상 지난 대화만 고른다. 시각을 알 수 없으면 대화가
  12시간 조용해질 때까지 기다린다. 예전 버전이 자동으로 끈 Codex 앱 대화와 실행에
  실패한 대화, 보류한 대화, 짧은 대화 순으로 살피고 같은 순위에서는 오래된 것부터 고른다.
- 한 기기의 한 저장소에서 두 하네스를 합해 24시간마다 한 번, 한 대화의 최대 9턴만 처리한다.
  같은 범위가 계속 남으면 2일, 4일, 이후 7일 간격으로 재시도한다. 다른 대화는 그동안에도
  고를 수 있다. 원본이 없거나 포착이 끝나지 않은 대화와 제외한 대화는 건너뛴다.
- 현재 구독의 사용량이 90%에 닿았거나 확인할 수 없으면 쉰다. Codex는 5시간과 주간
  사용률을 모두 확인하고 일반 구독 사용이 허용될 때만 실행한다. Claude Code는 최근 실행에
  남은 주간 한도 정보가 유효할 때만 실행한다. API 키나 다른 제공자로 대신하지 않는다.
- `--no-fork`나 `false`를 선택하면 추가 검토도 실행하지 않는다. `growth status`의
  `recovery`에서 이 기기의 마지막 판단을, `runs.items`의 `invocation=recovery`에서
  실행 결과와 사용량을 확인한다. 추가 검토는 정기 실행으로 세지 않는다.

인스턴스의 기기 로컬 `.osk/response-growth.json`에 **사용할 하네스만** 등록한다.
아래 경로는 예시이며 원대화 하네스와 같은 버전의 실제 네이티브 CLI 경로로 바꾼다.
명령 문자열이나 모델을 설정하는 파일이 아니다. 활성화 전 같은 출발 환경에서
구독 인증·실제 MCP 쓰기·캐시 적중을 확인한다.

Windows Codex 앱은 `OpenAI/Codex/bin/<16자리 해시>/codex.exe`가 실제 앱 판본이다.
이 형식의 경로를 등록하면 앱 갱신 후 같은 설치 폴더의 형제 경로에서 **원 전사와
정확히 같은 CLI 버전**을 찾는다. 없으면 기존 세션 내 검토로 돌아간다. 이름이 고정된
`bin/codex.exe`나 별도 설치 CLI가 최신 앱 판본이라는 보장은 없다. 다른 형식의
명시 경로는 자동 교체하지 않는다. Claude 앱의 `Claude/claude-code/<버전>/claude.exe`
경로도 원 전사의 `version`과 정확히 같은 형제 폴더만 사용하며, 없으면 세션 내 검토로
돌아간다. 전사 판본이 아직 없으면 등록 경로를 검사하고, 앱이 그 판본을 지웠으면 설치된
최신 형제로 준비 상태만 확인한다. 실행은 항상 전사 판본과 정확히 일치해야 한다.

```json
{
  "codex": "C:/path/to/codex.exe",
  "claude": "C:/Users/<사용자>/AppData/Roaming/Claude/claude-code/<버전>/claude.exe",
  "antigravity": "C:/path/to/agy.exe"
}
```

`setup --no-fork`는 경로 자리에 `null`을 적어 세션 안 9·15턴 검토를 유지한다.
하네스의 대화별 검토를 모두 끄려면 `false`를 둔다(`"codex": false`). 설치 도구는
`false`를 유지한다. 이 경우 [정기 실행](#scope에서-domain으로-정기-재검토)이 대화를 통합한다. Codex Desktop과 CLI는 이 설정을 공유한다.

**Claude fork 준비.** fork는 Claude 앱의 호스트 인증을 넘겨받지 않고 CLI 자체의 claude.ai
로그인만 쓴다. 앱 안의 세션이 로그인돼 있어도 CLI 로그인은 따로 필요하다.

1. `"claude"`에 `%APPDATA%\Claude\claude-code\<버전>\claude.exe`의 절대 경로를 등록한다.
   `<버전>`은 원대화의 판본과 같아야 한다.
2. Claude 앱 밖의 일반 PowerShell에서 `& "$env:APPDATA\Claude\claude-code\<버전>\claude.exe" auth login`을
   실행해 Pro/Max/Team/Enterprise claude.ai 계정으로 로그인한다. API 키 로그인은 거부된다.
3. `fork doctor --harness claude`(아래)에서 `auth`가 `authMethod=claude.ai`, 구독 종류
   `pro`·`max`·`team`·`enterprise`이고 `cli_version`이 원 전사 판본과 같은지 확인한다.
   `loggedIn=False`이면 2단계를 다시 한다.
4. Claude fork는 원본과 CLI의 판본이 일치하는지 확인하고, 실행 뒤 `stdout.txt`의
   비-OSK `tool_use`를 사후 감사(`audit_claude_fork`)한다. 위반이 감지되면 검토 묶음을 거부하고
   `.osk/fork-containment.json`에 기록해 해당 하네스를 즉시 인세션 검토로 전환한다. 시작 훅은 새 차단과
   재판정 변경을 한 번 알린다. 에이전트가 대신 전할 때는 사용자에게 알린 뒤 안내된 `doctor --told`로 확인한다.
   `overview`에도 차단된 호스트가 나온다. `doctor`의 `fork 봉쇄` 항목에서 실행 폴더와 적발 도구를 확인한다.
   - 기록 당시의 SHA-256과 같은 `stdout.txt`를 새 엔진이 재감사해 위반이 없을 때만 해제할 수 있다.
     이 기능을 지원하는 갱신기로 승인된 갱신을 마치면 그 기기에서만 자동 해제하고 결과를 보고한다.
     다른 기기나 이전 갱신기에서 넘어온 경우 `doctor --vault`로 상태를 확인한다.
     `doctor --help`에 `--plan`이 있으면 `doctor --repair --plan`으로 해제 대상과 관측 절 수리를
     미리 본다. `doctor --repair`는 두 변경을 한 번에 적용한다.
   - 여전히 위반이면 차단을 유지한다. 해시가 없는 옛 기록, 바뀌었거나 없는 원본은 자동 해제하지 않는다.
     사용자가 위험을 검토하고 직접 터미널에서 `fork unseal --harness <이름>`으로 그 기록만 확인한다.
     에이전트는 이 명령을 실행하지 않는다.

**사용 전 점검 — `fork doctor`.** 등록 뒤 모델 호출 없이 판정을 미리 본다(`--harness claude|codex|antigravity`). 시작/입력 훅의
분리 작업자가 묻는 것과 같은 검사로 백그라운드 fork 여부와 거부 사유를 내고, 등록 CLI·실제 선택
파일과 판본, 원 전사의 판본·모델·권한(Claude 권한 모드, Codex 샌드박스·승인), 로그인
요약(계정·토큰 제외), 엔드포인트(Codex 최상위 주소는 fork에서 고정값으로 대체,
`OPENAI_BASE_URL`은 제거, 고정을 덮는 설정은 층별 경로와 함께 거부; Claude `ANTHROPIC_BASE_URL`
처리), 작업 폴더의 Git·신뢰 여부를 보여준다. 상태·설정 파일은 쓰지 않는다.
Claude Code와 Codex CLI에서 두 검사 모두 로그아웃으로 확인되면 실제 선택한 실행 파일로
만든 `login_command`를 제공한다. 사용자가 로그인한 뒤 `fork doctor`의 `verdict.mode`가
`background`인지 확인하고 `doctor --apps ko`로 전체 앱의 연결과 추적 상태를 다시 본다.
`--session`을 생략하면 현재 폴더의 새 대화 기준이다. Codex 재개 대화의 현재 앱 판본은
그 대화의 훅 안에서만 알 수 있으므로, 밖에서 실행한 doctor는 전사 판본으로 판정한다.

```powershell
$env:PYTHONPATH='_governance/_engine'
.venv/Scripts/python.exe -m osk.cli fork doctor --harness codex --session <대화ID> [--transcript <전사JSONL>] [--json]
```

기존 세 훅 등록 경로는 유지한다. Stop은 숨김 프로세스를 띄우고 즉시 반환한다.
자식은 전사의 최종 완료 표식을 최대 5초 기다린 뒤 원대화와 같은 실제 모델·cwd의
일회성 fork를 실행한다. Codex는 원대화의 추론 강도(최대 `xhigh`)와 권한도 유지한다. CLI 버전·
구독 인증이 확인되지 않으면 실행하지 않으며 API 키/다른 모델로 대체하지 않는다.
Codex fork는 `-c openai_base_url`로 공식 백엔드(`https://chatgpt.com/backend-api/codex`)를
고정하고 `OPENAI_BASE_URL`을 넘기지 않으므로 최상위 로컬 브리지·프록시를 거치지 않는다. 고정을
덮을 수 있는 설정 — 활성 profile이 정한 provider·주소·추론 강도·승인·샌드박스 값,
`model_providers.openai`의 다른 주소, 공식이 아닌 `chatgpt_base_url` — 과 `chatgpt-web/` 모델은
실행하지 않는다. 사용자 `config.toml`뿐 아니라 `%ProgramData%\OpenAI\Codex\config.toml`과
프로젝트 루트(기본 `.git`)부터 작업 폴더까지의 `.codex/config.toml`도 층마다 따로 검사한다.
Claude fork는 원대화의 권한 모드를 그대로 쓰며, 입력 뒤 모드를 바꿔 Stop의 모드가 전사와
다르면 실행하지 않는다. 실행 인수는 정리 전까지 run 폴더의 `argv.json`에서 확인할 수 있다.
Codex 앱의 전사는 앱용 도구 정의도 보존한다. 쓰기 가능 경로·네트워크·임시 폴더
제외 플래그와 구조화된 승인 정책을 명시적으로 전달하며, 표현할 수 없는 제한은
실행하지 않는다. Codex 작업 폴더가 Git 작업 트리도, `config.toml`의 `trusted` 프로젝트(Codex가
쓰는 정규화 키)도
아니면 세션 내 검토로 돌린다.
세션 시작/입력 훅은 CLI를 기다리지 않는다. 훅이 띄운 분리 작업자가 모델 호출 없이 CLI
로그인·판본을 확인하고(10분에 한 번, 질의마다 30초 제한), 훅은 그 마지막 판정을 읽는다 —
처음 답하기 전에는 fork 경로다. 부하에서 `auth status`만 8초를 넘겨 입력 훅이 10초 제한에
걸렸기 때문이다(#192). CLI 미설정·미설치·
미로그인·인증 불확실·판본 불일치·설정/권한 오류·Codex 비Git·미신뢰 작업 폴더는 검토 경고와 함께 기존 세션의
UserPromptSubmit 9·15턴 주입으로 라우팅한다. 전환 시 9턴 이상 밀렸으면 그 입력에서
즉시 검토를 안내하며, 이후 같은 상태에서는 매 턴 재촉하지 않는다. fork가 시작은 되지만
원대화의 검토를 끝내지 못한 실행(최종 검토 거부·비정상 종료·차단·보류)이 연속 2회면 같은
경고와 함께 세션 안 검토로 돌리고, 마지막 실패에서 하루가 지나면 fork를 다시 시도한다. 끝까지
간 fork 검토는 이 기록을 지운다. 원대화의 검토를 마쳤으면 함께 고른 정돈·재검토가 남거나 그
결정이 거부돼도 끝까지 간 것이다 — 정돈은 여러 번에 나눠 끝나는 작업이다. 다른 작업자가 돌고
있거나, CLI를 쓸 수 없거나, 대화 추적이 막힌 실행은 fork의 실패로 세지 않는다. 포착/검토 커서와
Stop/입력 계수는 전환·재개로 지우지 않는다. 작업자가 CLI가 복구됐음을 확인하면 다음
시작/입력에서 Stop 실행으로 돌아가고, 실제 fork 직전에도 다시 구독 인증을 확인한다.
Codex가 업데이트 뒤 오래된 대화를 재개하면 전사의 생성 시점 `cli_version`은
그대로 남을 수 있다. 훅·분리 작업자 환경의 `CODEX_THREAD_ID`가 원 대화와 같을
때만 `CODEX_VERSION`을 현재 하네스 판본으로 사용하고, 선택한 실행 파일의
`--version`과 정확히 대조한다. 다른 대화·외부 실행의 환경을 원 대화에 적용하지
않으며 현재 판본 정보가 없으면 전사 판본의 엄격한 검사를 유지한다. Codex 훅 환경에는
이 변수가 없으므로, 훅은 가장 가까운 Codex 조상 프로세스가 앱 관리 `codex.exe`일 때만
그 `--version`을 이 대화에 묶어 확인과 분리 작업자에 넘긴다. 부모 `session_id`와 자식
전사를 함께 보내는 Codex 하위 에이전트 훅은 어떤 대화 상태도 바꾸지 않는다.
OSK 훅은 유지보수 대화를 추적하지 않는다. 검토가 노드를 남기면 같은 세션에 scope 요약을
고칠지 한 번 더 묻는다. Claude의 fork 세션 파일은 실행이 끝나면 지운다. Codex는
`app-server`의 임시 사본을 후속 질문까지 유지한다. 임시 분기 요청이 지원되지 않으면
기존 영속 사본을 쓸 수 있다. 캐시 적중률은 비용을 살피는 데만 쓰고, 캐시 미스가 나도
검토를 마친다([사용량 기록](response-growth.md#codex-review-and-cache-usage)).

Stop의 한 작업자는 원 대화 검토를 그 하네스의 시한(`fork_timeout`) 안에 처리한다 — 600초, 원 대화 문맥을 잇지 못해 대화를 처음부터 다시 읽는 Antigravity는 1200초다(2026-12-02 실측: 600초 상한에 596초·90단계에서 쓰던 중 잘렸다). 다른 대화나 Domain을 붙이지 않는다. 정기 실행은 그 잠금을 가장 긴 시한까지 60초마다 다시 시도하며 기다린다(하루 예산 안에서만).
조직 검토는 정기 실행이 맡는다. 같은 실행에서 대화 검토가 그 Scope에 노드를 쓰면 조직 검토는 판정 없이
미뤄야 하고, 쓰지 않아도 대화 검토에 밀려 손대지 못하기 때문이다. 정기 실행이 최근 3일 안에 재검토를
맡지 못한 설치에서만 Stop 작업자가 **같은 Scope의 조직 작업 1건**을 함께 맡는다 — 그때는 그것이 유일한
길이다. 근거 재검토를 넘기는 조건과 같다(#301). 정기 실행은 `work_order` 순서로
작업하고 매번 첫 차례를 순환하므로, 조직 검토를 항상 마지막으로 미루지 않는다.
조직 작업은 긴 노드의 구간에서 최대 3개·구간당 4000자를 선택한다. `checked=[{unit,reason}]`로
각 구간의 주장·조건·유지/분화 이유를 기록하며, 미검토 구간이 남으면 `deferred`로
부분 진척을 남긴다. 이전의 포괄적인 완료 기록은 구간별 검토를 대신하지 않는다.

대화 검토는 노드의 분할과 자리를 정하고, 조직 검토는 허브의 분화를 맡는다(Mechanism §9-4 3항).
두 검토에는 그 scope의 허브 트리가 실린다 — 허브마다 군집 경로·직속 노드 수·허브 요약을 한 줄로,
들여쓰기로 상하를 보인다. 대화 검토는 이 트리에서 최상위 허브부터 주제를 덮는 가장 깊은 허브를 골라
노드를 잇고(시행령 §3 8항), 하위 군집을 열지 않는다. 분화가 필요해 보이면 검토 사유에 그 제안을 남긴다.
조직 검토는 허브마다 직속 노드 수를 보고 현재 구조 유지·기존 입구 통합·분화 중 본문에 맞는 선택을 한다.

검토 밖의 일반 쓰기도 같은 트리를 본다. 결속된 세션의 `overview(session=…)`는 그 scope의 허브 트리를
`hub_tree`로 돌려주고, 세션 시작 안내가 그것을 가리킨다. 표면은 한 세션에서 `search`를 한 번도 부르지 않았으면
`create_node`를 거부한다 — 새 노드를 쓰기 전에 다른 scope와 Domain의 비슷한 노드부터 찾게 한다(시행령 §3 8항,
Mechanism §6-2 10항). `create_node`는 새 노드를 같은 쓰기 안에서 자리에
건다 — 착지 군집의 허브부터 최상위 허브까지, 아래 고리를 가리키지 않는 허브의 본문 끝에 `- [[제목]]` 줄을
더하고 그 허브들을 `placed`로 알린다. `space`를 생략한 결속 세션의 노드는 scope 뿌리에 앉아 최상위 허브에
걸린다. 허브 쓰기가 실패하면 노드는 그대로 두고, 아직 아래 고리를 가리키지 않는 허브를 `hub_links`로,
사유를 `placement_error`로 알린다. Workbench는 자체 계약이라 걸지 않는다. 갈래 안의 정리와 허브의 분화는
조직 검토가 맡는다.

한 번의 시도는 기존 성장 실행기의 하네스별 상한(위)·최종 결정·저장 영수증 검증을 쓴다.
계수와 검토 커서는 별개다. 실패/보류는 검토를 완료하지 않고, 다음 9회 또는 기존
일일 catchup에서 이어간다. 모델 호출 전 가용성 검사 실패는 Stop 시도 횟수도 소비하지
않으므로 로그인 복구 뒤 다음 Stop에서 재시도할 수 있다. 이미 실행 중이면 추가 모델을
띄우지 않으며 대기는 남는다. Claude CLI가 다른 Claude 프로세스의 OAuth 토큰 갱신과 겹쳐
추론 전에 끝나면(`Failed to refresh OAuth token`) 60초 뒤 한 번만 다시 띄운다. 그 전에 원
대화가 나아가지 않았는지 다시 확인하며, 두 번째도 같으면 위의 실패로 센다.
`integration status --harness <하네스> --conversation <ID>`의 `response_growth`와
`response_growth_stop`에서 계수·실행 실패를, `response_growth_route`에서 현재 경로와
fallback 사유를, 실행 결과의 `cache`에서 자식 사용량을
확인한다. 다음 시작/입력 훅에 실패 진단을 한 번 싣는다 — 같은 진단은 다시 싣지 않고(새 세션의
시작은 다시 싣는다) `integration status`에 남는다. 로그는 기기 로컬 상태와
`.osk/growth/runs/`에 남는다. 실행 폴더에는 아래의 [보존 기준](growth-ledger-design.md#원문과-파일-보존)을 적용한다.

캐시는 조건부다. CLI끼리의 적중은 앱에서 출발한 fork의 적중을 증명하지 않는다.
실제 앱의 최종 답변 직후 Sol→Sol로 시험하면 앱용 도구 정의를 맞춘 첫 fork는
98.74%, 같은 원세션의 기본 CLI 구성은 0%, 수정된 실행기의 재검사는 99.90%였다.
실험은 고정 답변만 요청했다. 실제 증류 성과와 다른 모델·판본의 적중은 별도 검증한다.
자세한 실측과 한계는 [실험 기록](response-growth.md)을 따른다.

설정에 없는 하네스는 기존 동작을 유지한다. **UserPromptSubmit** 훅이 user 턴을
세어(응답 중 추가 입력은 진행 중인 턴에 든다), **9턴**에 기억의 지금 전문·해시·여유·프로젝트 키를 주입하며 "다음 도구 호출에
**함께** 실어라"를 지시하고, **15턴**까지 갱신이 없으면 다시 주입하되 단독 턴을
허용한다. 공유 기억의 해시 변화는 이 대화가 통합됐다는 증거가 아니다.
완료된 원문과 실제 검토 결과를 대화별로 확인하며, 같은 대화의 재개에도 대기를 유지한다.

```
<인스턴스>/.venv/Scripts/python.exe <인스턴스>/_governance/_engine/scripts/hooks/claude_prompt_submit.py
```

- 대화 추적이 막히면(포착 오류) 9·15턴 사이에는 `[osk 포착 대기 — <오류>]` 한 줄을
  처음 한 번만 싣는다. 새로 추적한 턴이 없는데 검토 전문을 매 턴 다시 싣지 않는다. 대기와 계수는
  유지되고, 9·15턴에는 평소처럼 상태·scope 기억과 함께 싣는다. 막힌 대화는 CLI
  `status`의 `capture_blocked`에 마지막 관측 시점과 함께 보인다.
- 훅 문맥은 **호스트가 받는 길이 안에** 싣는다. Claude Code는 1만 자를 넘는 문맥을
  파일로 빼고 모델에 앞 2KB만 보이며, Kiro는 3,000자를 넘으면 파일로 빼고 앞부분만 싣는다.
  그래서 호스트별 예산(Claude Code·Codex·OpenCode·Antigravity 9,500자, Kiro 2,800자) 안에 블록 단위로 싣고, 넘치면
  우선순위가 낮은 블록부터 통째로 접어 끝의 `[osk 접음 — …]` 한 줄에 건수와 읽는
  곳을 남긴다. 접는 순서는 새 릴리스·근거 재검토 안내, 조직 검토, 대화 검토 대기,
  정돈, scope 복구 대기, scope 기억이다. 검토 턴의 대화 검토 대기는 가장 늦게 접는다.
  밀림 경고·프로젝트 키·케이던스 줄은 접지 않는다. 접은 정돈·조직 검토·복구 대기는
  `overview(session=…, include=[…])`로, 대화 검토 지시는 CLI `integration prompt`의
  `text`로 읽는다. 접었다는 사실은 처분도 검토 완료도 아니다.
- 검토 턴의 scope 기억은 이 대화에 같은 해시의 전문을 이미 실었으면 해시 한 줄로 싣고,
  해시가 바뀌면 다시 전문을 싣는다. 주된 scope 밖의 결속 scope 기억도 뒤따라 싣고, 그 해시
  줄은 scope마다 따로 접는다. 세션 시작(압축 뒤 포함)과 scope 복구 대기 중에는
  늘 전문이다 — 복구는 현재 엔트리를 정리하는 일이라 앵커를 베낄 전문이 필요하다.
- 조직 검토는 훅에 착수·완료 조건과 판정이 결속되는 값(key·snapshot·coverage·
  review_units, previous_deferral, 채워진 references·issues)만 싣는다. review_units의 각
  구간은 `expect_view_hash`(`'view:'`+그 노드의 파일 해시)를 싣는다. `read_node`가 돌려준
  `view_hash`가 그 값과 다르면 선택 뒤 본문이 바뀐 것이니 새 plan으로 범위를 다시 확인한다.
  unit 문자열 속 sha256은 구간 내용 키라 비교 대상이 아니다. 전체 규칙과
  군집·노드 목록은 CLI `organization plan`의 `guidance`와 본문이 준다. 별도 실행기가
  없는 경로에서는 포착 대기와 따로, 세션 시작에도 싣는다. 정기 실행이 최근 3일 안에 재검토를 맡았으면
  조직 검토는 그쪽이 맡으므로 이 경로에서도 싣지 않는다.
- 계수·검토 대기는 **기기 로컬**이다(vault 루트·하네스·실제 대화 ID 단위).
  지식과 원문은 vault에 남는다. 기억이 비어 있어도 통합 시점은 알린다.
- 두 훅 모두 **엔진을 import한다** — 등록한 인터프리터가
  인스턴스의 `.venv`여야 한다(의존이 없으면 조용히 아무것도 하지 않는다).
- 두 훅 모두 주입문에 **그 프로젝트의 키**를 싣고, 세션 시작 훅은 대화 좌표
  `conversation="<하네스>/<대화 ID>"`도 싣는다. `scope_memory`의 `session`과
  `cite_round`의 `conversation`에 그 값을 그대로 쓴다 — 지어낸 키는 결속 대장에 다시
  오지 않을 행을 남긴다.

상한 초과 뒤에는 **복구 대기**를 세션 시작과 위 방식의 검토 시점에 싣는다. 복구할 때는 새
요약 추가 대신 현재 저장본의 엔트리를 골라 정리하고, 남길 지식은 기존 노드에
먼저 보존한다. 아직 덜어 낸 줄이 없어 `evict`가 0건이어도 동작한다. 복구 대기는
CLI `status`의 `scope_recovery`에 별도로 보이며, 읽기·주입·같은 내용의 재저장으로
사라지지 않는다. 이는 거부된 새 초안을 보관하는 기능이 아니다.

### Codex에도 훅을 등록한다

대화형 Codex CLI(`codex-cli`)와 Codex Desktop(`codex-desktop`) 모두 A 등급이다.
시작·입력·종료 훅과 대화 전사 추적을 지원하며, 성공한 최종 답변 9회마다 검토한다.

Codex의 MCP 등록과 훅 등록은 별개다. `~/.codex/hooks.json`에 다음처럼 등록한다.
`<PYTHON>`은 인스턴스 가상환경의 실행 파일, `<ENGINE>`은 그 인스턴스의
`_governance/_engine` 절대 경로로 바꾼다. 명령은 해당 기기의 셸에서 실행
가능해야 한다. 기존 hooks.json이 있으면 이벤트 목록에 추가하며 덮어쓰지 않는다.

```json
{
  "hooks": {
    "SessionStart": [{
      "matcher": "startup|resume|clear|compact|fork",
      "hooks": [{
        "type": "command",
        "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_session_start.py",
        "timeout": 30,
        "statusMessage": "osk scope 기억과 복구 확인"
      }]
    }],
    "UserPromptSubmit": [{
      "hooks": [{
        "type": "command",
        "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_prompt_submit.py",
        "timeout": 30,
        "statusMessage": "osk 기억 통합 시점 확인"
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "<PYTHON> <ENGINE>/scripts/hooks/capture_stop.py",
        "timeout": 30,
        "statusMessage": "osk 완료된 턴 추적"
      }]
    }]
  }
}
```

파일명의 `claude_`는 기존 등록 경로를 유지하기 위한 이름이다. 두 하네스 모두
stdin의 `cwd`·`session_id`를 주며, 두 훅은 stdout에
`{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"…"}}`
형태의 JSON을 출력한다. 케이던스 훅의 `hookEventName`은 `UserPromptSubmit`이다.
`additionalContext` 안의 본문을 문맥에 싣는다. `[osk …]`로 시작하는 평문은
Codex 0.153.4에서 JSON 출력으로 오인되어 주입에 실패하므로 이 봉투를 유지한다.
케이던스에 도달하지 않은 턴은 빈 stdout으로 성공한다.
SessionStart는 노드를 처음 쓰기 전의 `overview` 호출과 프로젝트 키, 결속(주된 scope와 그 밖의 결속 scope)도
안내하고 결속된 scope 전부의 기억을 싣는다(주된 scope 먼저). 결속이나 주된 scope가 없으면
착지를 추측하지 말고 확인하라고 지시한다.

Codex는 사이드 챗과 일반 분기 대화를 `fork`로 시작한다. 설치 도구는 신규 등록에
위와 같이 한 묶음을 쓴다. 기존 기본 등록에서 `fork`만 빠졌다면 신뢰한 정의와 순서를
보존하고 같은 명령의 `"matcher": "fork"` 묶음을 `SessionStart` 목록 끝에 추가한다.
`hooks.json`과 `config.toml`의 등록을 합쳐 판단한다. 두 파일에 나뉘어 있어도 같은
원인을 다시 등록하지 않는다. `fork`만 있으면 일반 대화에 빠진 원인만 추가한다.
기존 훅의 실행 경로나 제한 시간을 복구할 때는 묶음과 훅의 순번을 유지한다. 중복을 없애려면
다른 등록의 순번이나 실행 조건까지 바꿔야 하는 경우에는 해당 사건의 등록을 그대로 두고
`manual_edit`에 파일과 묶음·훅 번호를 표시한다.
Codex는 새로 추가하거나 바뀐 훅 정의를 사용자가 신뢰하기 전까지 건너뛴다.
`/hooks`에서 설치 보고가 지정한 항목의 명령을 확인하고 신뢰한 뒤 새 세션에서 주입을 확인한다.
기존 기본 등록에 `fork`만 더했다면 `SessionStart (fork)`만 검토한다.
설정 파일 존재만으로 실제 실행을 판정하지 않는다. 큰 출력은 기본 문맥 상한에서
파일로 넘겨질 수 있으므로 주입 메시지의 저장 경로가 보이면 그 전문도 확인한다.
계약과 설정 형식은 [Codex Hooks 문서](https://learn.chatgpt.com/docs/hooks)를 따른다.

Personalization에는 저장 경계를 간단히 두어도 된다. 다만 훅의 설치·신뢰·새 세션
실행을 확인하기 전에는 `overview`·scope 읽기와 주기적 통합 안내를 제거하지 않는다.

### Kiro에 잇는다

Kiro는 B 등급이다 — 시작·입력·종료 훅과 대화 전사는 있고, 구독 fork는 없다. 대화
검토는 fork 대신 이 세션에서 9·15턴으로 한다. Kiro는 훅 출력이 3,000자를 넘으면 전문을
파일로 빼고 앞부분만 문맥에 싣는다. 그래서 osk는 2,800자 안에 블록 단위로 싣고 나머지는 한 줄로
접는다(위 UserPromptSubmit 절). `setup`이 아래 두 파일을 쓰고, 손으로 할 때도 같다.
`<PYTHON>`·`<ENGINE>`은 Codex 절과 같다.

`~/.kiro/settings/mcp.json`:

```json
{"mcpServers": {"osk-system": {"command": "<PYTHON>", "args": ["<ENGINE>/mcp_server.py", "--harness", "kiro"]}}}
```

`~/.kiro/hooks/osk-system.json`:

```json
{
  "version": "v1",
  "hooks": [
    {"name": "osk start", "trigger": "SessionStart",
     "action": {"type": "command", "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_session_start.py"}},
    {"name": "osk input", "trigger": "UserPromptSubmit",
     "action": {"type": "command", "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_prompt_submit.py"}},
    {"name": "osk stop", "trigger": "Stop",
     "action": {"type": "command", "command": "<PYTHON> <ENGINE>/scripts/hooks/capture_stop.py"}}
  ]
}
```

- Kiro는 `~/.kiro/hooks/`의 JSON을 모두 읽고, 작업 폴더의 `.kiro/hooks/`도 읽는다. 훅은
  **신뢰한 작업 폴더에서만** 돈다. 명령은 셸로 돈다(Windows는 `cmd.exe`) — 공백이나 `&`
  같은 셸 특수문자가 든 경로는 쌍따옴표로 싼다. 제한 시간은 기본 60초다.
- 훅은 stdin JSON으로 `session_id`·`hook_event_name`·`cwd`(입력 훅은 `prompt`도)를
  받고, 환경에 `KIRO_SESSION_ID`가 있다. 그것이 `session_id`와 같을 때 osk는 Kiro의
  훅으로 안다.
- 시작·입력 훅이 0으로 끝나면 stdout 평문이 그대로 문맥에 실린다(`<HOOK_INSTRUCTION>`에
  싸인다). 그래서 Kiro에는 JSON 봉투가 아닌 평문을 낸다. 사용자 화면만의 자리는 없고,
  종료 훅의 평문은 어디에도 실리지 않는다. 입력 훅이 2로 끝나거나 차단 결정
  JSON(`{"decision": "block"}`)을 내면 입력이 막히고, 종료 훅이 1로 끝나거나 그 JSON을 내면
  에이전트가 한 번 더 일한다. osk의 훅은 어느 쪽도 쓰지 않는다.
- Kiro는 전사 경로를 주지 않는다. 훅이 대화 ID로
  `~/.kiro/sessions/<작업 폴더 해시>/<대화 ID>/messages.jsonl`을 찾아 포착한다. 발화와
  답변(`Say`)은 그대로 남기고, 도구 호출·결과·하위 에이전트·도구 승인은 해시 참조 한
  줄로 대신한다(dialogue-v1). 추론(`Reasoning`)과 문맥 압축 요약은 싣지 않는다. 턴이
  `end_turn`으로 끝나지 않았으면 그 종료 기록을 남긴다 — 취소는 aborted, 오류·거부는
  failed, 그 밖은 interrupted다. 체크포인트로 되돌린 턴(`checkpoint_revert`)은 검토 대상에서
  빠지고, 이미 검토한 턴이면 그 기록은 남는다. 문맥 압축(`summarization`)이 덮은 턴은 그대로다.
- 확인한 판은 Kiro 1.7.76(에이전트 확장 1.1.1565)이다 — 번들의 훅 실행기와 세 턴짜리 대화
  하나로 확인했다. 도구 승인과 하위 에이전트를 쓴 턴은 그전 판의 로컬 전사에서만 봤다.
  `doctor`는 판본을 `kiro --version`으로 읽는다. Kiro 전사에는 판본이 없다.

### OpenCode에 잇는다

OpenCode는 B 등급이다 — 훅과 대화 전사는 있고, 구독 fork는 쓰지 않는다. 대화 검토는 이 세션에서
9·15턴으로 한다. **OpenCode 2만 지원한다.** OpenCode 1의 플러그인은 2에서 돌지 않는다.

OpenCode에는 명령을 부르는 훅이 없다. 서버가 `~/.config/opencode/plugins/`의 플러그인을 불러오므로,
`setup`이 거기에 `osk-system` 폴더를 두고 파일 셋을 쓴다. 손으로 만들지 말고 `setup`을 쓴다.

| 파일 | 내용 |
|---|---|
| `index.js` | 엔진의 플러그인(`scripts/hooks/opencode_plugin.js`)을 불러온다 |
| `hooks.json` | 세 훅의 명령. Claude Code의 `hooks`와 같은 형식이다 |
| `mcp.json` | osk MCP 서버의 명령 |

- **설정 파일은 그대로다.** `opencode.json(c)`는 읽지도 쓰지도 않는다. 거기에 같은 이름의 MCP
  등록이 있으면 OpenCode가 도는 동안 플러그인의 등록이 대신한다. 꺼 둔 등록은 꺼진 채로 둔다.
- **훅.** 플러그인이 입력마다 입력 훅을, 실행이 끝날 때마다 종료 훅을 부른다. 시작 훅은 대화의 첫
  입력과 압축 뒤의 첫 입력에서 부른다. 턴 도중 자동으로 압축되면 시작 기억은 다음 입력에서
  돌아온다. 훅이 실패하거나 제한 시간을 넘겨도 사용자의 입력은 그대로 나간다.
- **문맥.** 훅이 낸 문맥은 사용자 메시지의 `metadata`에 저장되고, 모델에 요청할 때마다 그 메시지
  뒤에 붙는다. 저장된 사용자의 글은 바뀌지 않고, 늘 같은 자리에 붙으므로 프롬프트 캐시도 유지된다.
  `opencode session export`로 내보낸 파일에는 이 문맥이 들어간다. `--sanitize`를 붙이면 빠진다.
- **전사.** 대화는 `~/.local/share/opencode/opencode.db`(SQLite)에 있고 osk는 읽기 전용으로 연다.
  `XDG_CONFIG_HOME`·`XDG_DATA_HOME`·`OPENCODE_DB`를 따른다. 발화와 답변은 그대로 남기고 도구
  호출과 결과는 해시 참조 한 줄로 대신한다(dialogue-v1). 추론은 싣지 않는다.
- **턴.** 사용자의 메시지가 턴을 연다. 도구를 쓰는 사이에 보낸 말은 그 턴에 든다. 중단은 aborted,
  오류는 failed다. 되돌린 턴은 검토 대상에서 빠지고, 이미 검토한 턴이면 그 기록은 남는다. 분기한
  대화는 분기한 뒤의 턴만 제 것으로 본다. 하위 에이전트의 대화는 추적하지 않는다.
- **형식이 바뀌면 멈춘다.** 이 저장소의 표는 공개된 계약이 아니다. 표나 열이 달라지면 짐작하지 않고
  읽지 못했다고 남긴다. 원본은 OpenCode에 남아 있으므로 엔진을 고치면 다시 포착한다.
- 확인한 판은 Windows의 OpenCode 2.6.7이다 — 임시 홈의 가짜 모델 서버와, 실제 모델과의 세 턴짜리 대화
  하나로 확인했다. 데스크톱 앱에서는 확인하지 않았다.

### Antigravity에 잇는다

Antigravity(2.0 앱)는 **B 등급**이다 — 시작·입력·종료 훅과 대화 전사를 지원하고, v6.2부터
`.osk/response-growth.json`에 `agy` CLI를 두면 Stop 9회마다 백그라운드 새 세션으로 대화
검토를 수행해 원세션 컨텍스트 오염을 막는다(`agy` 미설정 시 9·15턴 인-세션 fallback).
다만 `agy`는 앱 대화의 KV 캐시를 승계하지 않고(`fork` 없음), Windows `cmd /c` 경로 인용
제약이 있다. `setup`이 아래 두 파일을 쓰고, 손으로 할 때도 같다.
`<PYTHON>`·`<ENGINE>`은 Codex 절과 같다.

`~/.gemini/config/mcp_config.json`:

```json
{"mcpServers": {"osk-system": {"command": "<PYTHON>", "args": ["<ENGINE>/mcp_server.py", "--harness", "antigravity"]}}}
```

`~/.gemini/config/hooks.json`:

```json
{
  "osk-system": {
    "SessionStart": [{"type": "command", "timeout": 30,
                      "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_session_start.py"}],
    "PreInvocation": [{"type": "command", "timeout": 30,
                       "command": "<PYTHON> <ENGINE>/scripts/hooks/claude_prompt_submit.py"}],
    "Stop": [{"type": "command", "timeout": 30,
              "command": "<PYTHON> <ENGINE>/scripts/hooks/capture_stop.py"}]
  }
}
```

- 최상위 키는 훅 이름이다. osk는 `osk-system` 이름 아래만 고치고, 다른 이름과 그
  `enabled`는 그대로 둔다. 앱 안내문은 훅을 customization root의 `hooks.json`에 두라고
  하며, 전역 root가 `~/.gemini/config/`다. 작업 폴더의 `.agents/hooks.json`도 같은
  형식으로 읽힌다 — 실측은 이 자리로 했다. 훅은 턴마다 다시 읽힌다.
- 명령은 Windows에서 `cmd /c`, 그 밖에서 `sh -c`로 돌고, 작업 폴더는 `hooks.json`이 있는
  폴더다. 제한 시간은 기본 30초다. Windows에서는 명령 속 큰따옴표가 `\"`로 넘어가 cmd가
  경로를 찾지 못하므로 명령을 인용 없이 쓴다. 그래서 인터프리터와 vault 경로에 공백과 cmd
  특수문자(`&` `|` `<` `>` `^` `%` `!` `(` `)` `,` `;` `=`)가 없어야 한다 — 인용 없는 `&`는
  명령을 가른다. 그런 경로면 setup은 쓰기 전에 멈춘다. 다른 호스트만 이으려면 `--harness`로
  고른다.
- SessionStart는 첫 입력이 전사에 기록된 뒤 한 번 불린다(서브에이전트 호출은 `SubagentEvent`로
  조기 차단한다). PreInvocation은 모델 호출과 비동기 `SYSTEM_MESSAGE` 재개마다
  `invocationNum=0`으로 불리므로, osk는 `USER_INPUT` 직후의 첫 호출만 입력으로 처리한다.
  Stop은 최종 답변이 전사에 기록된 뒤 불린다.
- stdin JSON은 camelCase다(`conversationId`·`workspacePaths`·`transcriptPath`·`lastUserInput`). 환경의
  `ANTIGRAVITY_CONVERSATION_ID`가 `conversationId`와 같을 때 osk는 Antigravity의 훅으로
  안다. `workspacePaths`로 작업 폴더 하나를 확인할 수 있을 때만 프로젝트를 정한다.
  비어 있거나 모호하면 훅 실행 위치인 `~/.gemini/config`나 목록의 첫 폴더로 대체하지 않는다.
  Gemini 모델 사용이나 `~/.gemini` 폴더만으로는 앱을 식별할 수 없다. Gemini 앱의 Tasks는
  OSK의 포착 대상에 들지 않는다.
- 문맥은 `{"injectSteps": [{"systemMessage": {"systemMessage": …}}]}`로 싣는다(구 `ephemeralMessage`는
  deprecated). 실린 단계는 전사에 남아 다음 턴에도 문맥에 있다. 16,040자까지 그대로 닿았으므로 예산은
  기본 9,500자다. 실을 것이 없으면 `{}`를 낸다. 사용자 화면만의 자리는 없고, 종료 훅은 종료를 막지 않는다.
- 전사는 `transcriptPath`(`~/.gemini/antigravity/brain/<대화 ID>/.system_generated/logs/transcript_full.jsonl`)다.
  사용자 요청(`<USER_REQUEST>` 안쪽)과 답변은 그대로 남기고, 도구 호출·결과는 해시 참조
  한 줄로 대신한다(dialogue-v1). 요청은 바이트 그대로다 — 래퍼의 끝은 호스트 블록만 뒤따르는
  마지막 닫는 태그라서 사용자가 친 닫는 태그도 요청에 남고, 모르는 형식의 입력은 통째로
  남긴다. 추론, 주입된 문맥, 체크포인트, 요청에 붙는 메타데이터는 싣지 않는다. rewind로 `step_index`가
  역행하면 덮어써진 미검토 라운드는 정리하고 기검토 라운드 역행은 거절한다. 최종 답변 없이 다음 입력을 만난 턴은 그 종료 기록을 남긴다 — 오류가 있으면
  failed, 그 밖은 interrupted다.
- Antigravity 훅 실행 시 `ANTIGRAVITY_LS_VERSION`을 `runs`에 기록해 `doctor`가 판본을 표시한다.
- **백그라운드 검토(`agy` CLI) 격리·모델 검증(v6.2).** `.osk/response-growth.json`의
  `"antigravity"`에 `agy` 경로를 두고 `fork doctor --harness antigravity`로 준비 상태를 점검한다.
  실행은 다음 3중 봉쇄와 사전 검증을 모두 통과해야 시작되며, 하나라도 만족하지 않으면 현재 세션
  9·15턴 통합으로 자동 전환된다:
  1. **세션 전용 `--settings`**: `--dangerously-skip-permissions`·`--mode auto` 없이
     `agentMode: ""`, `toolPermission: "request-review"`, `allowNonWorkspaceAccess: false`,
     `modelProvider: ""`, `useG1Credits: false`, `permissions.deny`(`command(*)`, `unsandboxed(*)`,
     `write_file(*)`, `read_url(*)`, `execute_url(*)`)와 `permissions.allow`(`mcp(osk-system/*)`)를
     고정하고 `GEMINI_API_KEY`·`GOOGLE_API_KEY` 및 호스트 LS 토큰을 환경에서 제거한다.
  2. **실행별 격리 작업 폴더 `PreToolUse` 관문**: 원본 작업 폴더 대신 임시 격리 폴더에
     `.agents/hooks.json`(`PreToolUse`, `matcher: "*"` → `scripts/hooks/agy_fork_gate.py`)을 두고
     실행해, `osk-system` MCP 14개 도구와 `~/.gemini/antigravity-cli/mcp/osk-system/` 직속 스키마
     파일, 그리고 이 실행 자신의 도구 출력(`~/.gemini/antigravity-cli/brain/<관문 입력의 conversationId>/
     .system_generated/steps/<n>/output.txt` — `agy`는 큰 도구 출력을 여기 두고 모델에는 앞부분만 보인다)
     외 모든 도구(`run_command`, `write_file`, `search_web`, `invoke_subagent`, 타 MCP 등)를
     실행 전에 차단한다.
  3. **사후 `stream-json` 감사·판본/모델 게이트**: `agy` 판본(`1.5.13` 이상 — 상한은 두지 않는다), 필수 플래그
     (`--settings`·`--input-format`·`--disable-slash-commands`), Windows `cmd /c` 경로 안전성,
     원본 전사의 실제 모델 식별자(`valid_source_model`)를 검증한다. 실행 후 `audit_antigravity_fork`가
     관문이 허용하는 것 밖의 도구/서브에이전트 호출이나 예상 밖 `permission_mode`를 감지하면 검토 묶음을
     거부하고 `.osk/fork-containment.json`에 그 실행 폴더와 함께 기록해 인세션 검토로 전환한다(풀기는 위
     Claude 4단계와 같다). 관문이 거부한 호출도 위반으로 센다 — 거부 문구는 실행된 도구도 낼 수 있어
     증거가 되지 못한다.

### 연결 점검 (`doctor`)

`osk doctor`는 이 기기에서 하네스가 osk에 이어졌는지 호스트(Claude Code·Codex·Kiro·OpenCode·Antigravity)마다,
그리고 이 vault의 노드가 지금 체제의 표기를 따르는지 읽기만 하며 점검한다. 상태와 설정을 쓰지 않는다. `--json`은 같은 결과를 JSON으로
내고, `--harness`는 호스트 하나로 좁힌다. 설정이 osk를 띄우지 못하는 경우(Python
3.11 미만, `mcp` 패키지 없음, 등록 명령의 Python 없음, 등록한 MCP Python이 서버를
띄우지 못함)만 실패이며 종료코드 1이다.
맨 위의 앱별 활성화 상태를 먼저 본다. 사용하지 않는 앱은 정보로만 보인다.
첫 조회가 `search`라면 도구 결과의 안내를, `overview`라면 `activation`을 확인한다.
클라이언트 이름은 앱을 추정하는 참고 정보다. 등록에 `--harness`가 없으면 해당 앱의
MCP 등록을 확인한다. Claude Code의 `disableAllHooks`, Codex의 `features.hooks=false`와
`/hooks` 신뢰, Kiro의 폴더 신뢰는 사용자가 직접 확인한다.

처음 쓸 앱을 계획 전에 정해 계획과 적용에 같은 `--harness`를 준다.
등록과 신뢰를 마치고 새 대화에서 첫 메시지로 **Verify OSK activation**을 보낸다.
첫 답변이 끝나면 다음처럼 검증한다.
`codex` 대신 `claude`, `kiro`, `opencode`, `antigravity`도 쓸 수 있다.

```bash
python _governance/_engine/scripts/setup.py doctor --harness codex --verify
```

`--verify`는 같은 대화의 시작·입력·종료 훅, MCP 실호출, 완료된 첫 턴 포착을 모두 확인해야 성공한다.
비동기 포착 중에는 잠시 기다렸다가 다시 실행한다. 도구만 연결됨(`mcp_only`), 훅만 연결됨(`hooks_only`),
등록·실행 누락이나 비활성화(`partial`), 미신뢰 또는 신뢰한 정의와의 불일치(`untrusted`),
확인 대기(`pending`)에서는 1로 끝난다.
기본 점검은 기존 종료코드를 유지한다. 시작·입력에서 활성화 경고를 에이전트가 전해야 할 때는
안내문을 사용자에게 전한 뒤에만 지정된 `doctor --told` 명령을 실행한다.

- **등록.** MCP 서버와 세 훅이 이 vault의 엔진 사본(`<vault>/_governance/_engine`)을
  부르는지 본다 — 훅과 서버는 자기 파일 자리로 vault를 찾으므로 다른 자리의 엔진을
  부르는 등록은 이 vault가 아니다. 읽는 자리는 Claude Code가 `~/.claude.json`(MCP)과
  `~/.claude/settings.json`(훅), Codex가 `~/.codex/config.toml`(MCP·`[hooks]` 표)과
  `~/.codex/hooks.json`(훅), Kiro가 `~/.kiro/settings/mcp.json`(MCP)과
  `~/.kiro/hooks/*.json`(훅), OpenCode가 `~/.config/opencode/plugins/osk-system/`의
  `mcp.json`(MCP)과 `hooks.json`(훅), Antigravity가 `~/.gemini/config/mcp_config.json`(MCP)과
  `~/.gemini/config/hooks.json`(훅)이며 `CLAUDE_CONFIG_DIR`·`CODEX_HOME`을 따른다. 실행 형식
  (`command`와 `args`)과 셸 형식 한 줄을 모두 읽는다. MCP 등록의 Python은 한 번 띄워
  판본과 서버가 import하는 패키지를 본다 — 이 명령을 돌리는 Python이 아니라 등록된
  Python이 서버를 띄운다. 안내하는 명령은 공백 든 경로도 그대로 쓰도록 인용한다 —
  터미널에 붙일 명령은 PowerShell·POSIX 규칙으로, 훅 설정에 넣을 한 줄은 setup과 같이
  그 호스트가 훅을 돌리는 셸의 규칙으로('설치 도구'의 하네스).
- **실행.** 세 훅은 불릴 때마다 호스트·사건별 마지막 시각을 이 기기에 남긴다(Git
  디렉터리의 `osk-hook-runs.json`, 동기화되지 않는다). 대화별로 시작 훅 진입·완료 시각과
  설정에서 확인한 제한 시간을 구분한다. 완료 기록 없이 첫 입력이 제한 시간 근처에 오면
  `Possible timeout`으로 표시한다. 실제 종료 원인은 호스트 로그로 확인한다.
  Codex에서는 같은 `turn_id`의 추가 입력에 종료 훅을 하나만 기다리고 첫 입력의 확인 코드와 MCP 검증 결과를 유지한다.
  대화 추적이나 기억 접근이 불완전하다는 경고는 해당 대화에서만, 사용자가 할 일이 있을 때만 알린다. 종료 훅이
  시작할 때 등록되지 않았거나 이 앱에서 한 번도 돌지 않았을 때, MCP가 등록되지 않았을 때, 기억이 실렸는지 확인하지
  못했을 때다. 돌던 종료 훅이 놓친 답변은 다음 입력이나 하루 묶음이 포착하므로 알리지 않는다. 정기 실행이 없는
  기기에서는 그 대화를 다시 열 때 포착한다. 포착이 실제로 실패하면 답변이 빠졌을 수 있다고 따로 알린다.
  `Hook history`에는 보관 중인 대화에서 아직 해소되지 않은 누락 건수와 마지막 관측 시각을 모두 표시한다.
  새 대화에서 검증이 끝나도 앞선 대화의 기록은 남는다.
  Codex는 가능하면 `hooks/list`에서 등록 위치와 matcher별로 현재 해시와 신뢰·활성 여부를 대조한다.
  특정 항목의 신뢰 상태만 확인되지 않으면 `pending`으로 남긴다. 해당 항목을 `/hooks`에서 확인한다.
  CLI를 조회할 수 없으면 등록 파일의 신뢰 기록을 검사하고, 확인용 대화에서 실행 증거를 요구한다.
  문서의 자리 밖(프로젝트 설정·플러그인)에 등록한 훅도 실행 기록으로 드러나고,
  입력을 읽지 못해 호스트를 알아보지 못한 실행은 엔진 항목에 따로 보인다. 기록은 이
  판의 훅이 처음 불린 때부터 쌓인다.
- **MCP 호출 확인.** `MCP attribution`이 뜨면 도구 호출을 앱과 연결할 수 없는 상태다.
  서버 실행 인자에서 `mcp_server.py` 다음에 `--harness codex`처럼 해당 앱을 지정한다.
  기존 도구 권한은 보존하고 인자를 바꿨으면 앱을 재시작한 뒤 새 대화에서 검증한다.
- **중복.** 같은 사건이 두 자리에 등록되면 호스트는 훅을 같은 입력으로 두 번 띄운다.
  osk는 두 번째 호출을 한 번 처리한 것으로 보고 아무것도 내지 않는다 — 문맥을 두 번
  싣거나 검토 계수를 두 번 올리거나 검토 fork를 두 번 띄우지 않는다. 같은 호출은 호스트·
  사건·입력과 전사 크기가 같고 2분 안에 온 것이다. 다음 턴은 전사가 자라 입력이
  달라진다. 전사 크기를 잴 수 없는 입력은 5초 안에 함께 온 것만 같은 호출로 본다. 판정
  기록은 Git 디렉터리의 `osk-hook-claims.json`이며, 판정하지 못하면 처리한다. doctor는
  문서의 자리에서 같은 호출에 함께 걸리는 등록이 둘 이상이거나, 지난 7일 안에 중복
  호출이 있었으면 경고한다. SessionStart는 묶음의 matcher가 고르는 시작 원인(`startup`·
  `resume`·`clear`·`compact`·`fork`)이 겹칠 때만 함께 걸린다 — `startup` 묶음과 `resume` 묶음에
  따로 둔 등록은 중복이 아니다.
- **전달.** 첫 대화 확인에만 시작 문맥의 일회용 값을 붙여 `overview`를 호출한다.
  서버는 등록 인자의 앱 이름과 대화별 확인값을 대조하고 본래 프로젝트 키로 조회한다.
  기기 로컬 실행 기록에는 앱과 대화 ID, 키, 시각, 확인값과 포착 위치를 남긴다.
  Claude Code와 Codex에서 시작 훅보다 첫 입력이 앞서면 입력 훅이 시작 안내와 프로젝트
  기억을 함께 싣는다. 두 내용이 온전히 출력되면 시작 훅이 끝나지 않았어도 기억이 빠졌다고
  알리지 않는다. 끝나지 않은 시작 훅과 시간 초과는 `Hook history`에 남긴다. 점검·백업·새 릴리스 안내는 시작 훅만
  전하므로, 마지막 세 대화의 시작 훅이 모두 제한 시간 안에 끝나지 않으면 알린다.
  조회 도구는 MCP 연결 직전 2분 안의 입력도 실행 증거로 센다. Codex는 입력 훅을 마친 뒤에 MCP를 연결할 수 있다.
  턴 도중의 압축으로 시작 훅이 다시 돌아도 그 턴의 입력을 그대로 센다.
  Claude Code와 Codex에서 응답 중 추가 입력이 오면 같은 턴 ID(`prompt_id`·`turn_id`)에 대해
  종료 훅을 한 번만 기다린다. 턴 ID가 오지 않으면 입력마다 새 턴으로 센다.
  다음 턴에 앞선 턴의 종료 훅이 오지 않았으면 사용자가 중단한 턴인지 확인한다. Codex는
  저장된 중단 기록을 먼저 보고, 아직 포착하지 못했으면 전사 끝의 최대 1 MiB에서 같은
  대화·턴의 `turn_aborted` 사건을 찾는다. Claude Code는 같은 범위에서 그 턴의
  `[Request interrupted by user]` 행을 찾는다. 중단이 확인된 턴만 종료 훅 대기에서 빼고,
  다른 턴의 누락은 `Hook history`에 남긴다.
  이 판정에 쓰는 턴 ID는 종료 훅이 오면 지운다. 개별 입력은 계속 센다.
  프로젝트 키만 같은 다른 대화나 작업자 호출로는 확인되지 않는다.
- **판본.** 관측한 판본과 출처를 참고 정보로 표시한다. Codex와 Antigravity는 판본이 기록된
  가장 최근 훅 실행을 본다. Codex는 기록이 없으면 설정된 fork CLI의 판본을 조회하고,
  조회할 수 없으면 최근 대화의 생성 판본을 표시한다.
  Claude Code, Kiro, OpenCode는 최근 대화, 그다음 PATH의 CLI를 본다. 판본을 모르면 알 수 없다고 적는다.
- **fork.** 백그라운드 검토 CLI를 설정했으면 `fork doctor`와 같은 판정(`response_growth.check`)을
  한 줄로 싣는다(Claude Code·Codex·Antigravity). 인증·판본·봉쇄 조건을 조회하되 추론은 띄우지
  않는다. 백그라운드 검토 CLI가 없는 Kiro와 OpenCode에는 이 항목이 없다.
- **vault 이행.** 판이 바뀌어 옛 표기·자리의 자료를 옮겨야 하는 일괄 이행마다 옮길 대상의 수를 싣는다.
  남았으면 경고다. 엔진은 옛 형식 — 옛 자리와 `.md` 저장본의 인용 기록, 관측 절 제목 `## 근거`,
  `derived-from`의 비노드 대상 — 을 읽지 않는다. 남은 것은 검증기의 `옛 형식` 검사가 자리마다 실패로
  알리고(`validate`의 `old_formats`가 종류마다의 수다), 갱신의 앞뒤 점검이 남은 이행으로 싣는다.
  **먼저 `doctor --help`에 `--plan`이 있는지 본다.** 지원하는 판에서 `doctor --migrate --plan`은
  이행 대상과 해시(`plan.migrations`), 필수 이행의 보류 사유와 관련 보호영역을 JSON으로 보여 준다.
  **`--plan`을 빼면 즉시 적용한다.** 적용 명령은 현재 상태로 계획을 새로 세우고 쓰기 잠금 안에서
  대상을 다시 대조한다. 앞선 이행이 쓴 노드는 그 결과 해시로 확인한다. 이행마다 전수 목록과
  대상별 전후를 `_ledger/migration/`에 남긴다(Mechanism §5). 보호영역의 변경은 사용자 승인
  대상으로 남는다. 필수 이행이 보류되면 종료코드 1로 끝나므로 `applied`와 `held`를 함께 본다.

  `--plan`이 없는 v6.3.0에서는 조회에 `doctor --vault`를 쓴다. 이행·수리 명령은 이전 실행의
  확인표가 남아 있으면 바로 적용될 수 있다. 변경하려는 경우에만 실행한다. 종료코드 2와
  `"approval_required": true`가 나오면 계획을 설명하고 사용자가 확인한 뒤 1시간 안에 같은 명령을
  다시 실행한다. 계획이 달라지면 새 확인이 필요하다.

  현재 이행은 다음 일곱 가지를 순서대로 진행한다.

  - 비노드 `derived-from` → 관측 절의 2칸 줄(v5.4). 라운드 날짜를 기록의 지금 경로에 대한
    `git blame`으로 정하므로 기록 이관보다 먼저다.
  - 옛 자리(scope·Person 아래 `_cited/`·`_raw/`)의 인용 기록과 `.md` 저장본 → 루트 `_cited/.records/`의
    `.txt`. 바이트 그대로 옮기고 노드는 고치지 않는다 — 옛 자리의 표기로 적은 좌표는 기록 이름으로 계속
    해석된다. 같은 이름이 다른 자리에도 있으면 그 사본은 옮기지 않고 `doctor --vault`가 `기록 충돌`로 알리며,
    사본이 남은 옛 자리의 표기는 풀리지 않는다. 옮기기
    전에는 같은 이름의 새 라운드를 쓰지 않는다 — 루트에 같은 이름의 두 번째 기록이 생기지 않게 한다.
  - 관측 절 제목 `## 근거` → `# 관측`(v5.6). 제목 행만 바꾸며 frontmatter·수정시간·관련 상태는
    그대로다. 적용 전에 옛 정의로 적은 재검토 기록을 지금 정의로 이어 적으므로 재검토 후보가 생기지
    않는다. 다음 노드는 보류하고 옛 제목으로 둔다 — 그 절은 관측 절로 읽히지 않으므로 손으로 고친다.
    - 본문이 `## 근거`로 시작하는 노드: 바꾸면 `# 관측`이 노드 제목으로 읽힌다.
    - 다른 노드가 `derived-from`이나 본문 링크로 제목(`[[노드#제목]]`)을 가리키고, 그 범위가 바뀌는
      노드: `#근거`는 사라지고, H1 `# 관측`이 앞 H1의 범위를 닫는다.
    파일 바이트는 바뀌므로, 파일 전체를 재는 성장 비교는 한 번 다시 후보가 될 수 있다.
  - 관측 줄 날짜를 원본 턴의 날로 맞춤(v6.2). 과거 검토에서 실행일로 적힌 인용 라운드 관측 줄의
    날짜를 원본 턴의 날(KST)로 교정한다. 원본 전사가 없는 기기의 줄은 건드리지 않으며, `updated`·
    재검토 상태·완료된 증류 영수증(반려 스냅샷 포함)을 보존한다.
  - 포크 사본 중복 관측 줄 묶기(v6.2). 서로 다른 포크 기록에서 같은 Claude `(UUID, user_sha256)`를
    가리키는 중복 관측 줄 가운데 입장·내용이 모두 같은 줄은 제거하고, 입장이나 문구가 다른 줄은
    문구를 보존한 채 정본 기록 좌표(및 그 턴의 날짜)로 통일한다. `updated`·재검토·증류 영수증을
    보존한다.
  - 구형 3칸 관측 줄 → 2칸 공식 형식(v6.3). `- 날짜 · \`좌표\` · 지지|조건|반례 — 내용`을 무손실 1:1
    치환한다(`지지` 제거, `조건`·`반례`는 같은 접두어가 없을 때만 내용 머리에 `조건: `·`반례: ` 보존).
    `updated`·`rechecks.state`·완료된 로컬 증류 영수증(반려 스냅샷 포함)·제목 범위 참조 재검토를
    보존하며, 장부는 Obsidian 잡음을 막기 위해 `_ledger/migration/observation-2col-YYYY-MM-DD.txt`로
    남기고 원래 입장이 `반례`이면서 날짜가 노드 생성일보다 늦은 줄은 그 `.txt` 장부의 `## 사후 반례 참고`
    절에 별도로 적는다. 미완료 증류 작업이 걸린 노드나 연속 행으로 깨진 3칸 줄 등은 보류로 남기며,
    보류만 남아도 `--vault`와 `--migrate`가 사유와 복구 경로를 노출한다. v6.3 검증기는 활성화 여부와
    무관하게 구형 3칸 잔재를 즉시 `FAIL`(`구형 3칸 관측 줄`)로 잡는다.
  - 이행·수리 장부 `.md` → `.txt`(v6.3). `_ledger/migration/` 바로 아래의 기존 장부 중 파일명과
    첫 제목의 종류·날짜가 일치하고 `## 결과`에 요약이 있는 파일을 같은 자리에서 옮긴다. 파일 내용과
    `events.jsonl`의 기존 행은 유지한다. 장부 이름이 노드에 나오거나, 동명 파일이나 충돌 표시가 있거나,
    결과가 불완전하거나, Git이 새 이름을 무시하면 보류한다. `doctor --vault`에서 경로와 사유를 확인한다.
    여러 기기에서는 한 곳에서만 이행한 뒤 동기화한다. 이후 이행·수리 장부도 모두 `.txt`로 쓴다.
- **노드의 필수 항목 복구와 신규 등록.** 요약만 빠졌으면 본문을 읽고 `update_node(summary=…)`를 쓴다.
  그 밖에는 `doctor --help`에 `frontmatter`가 있는지 확인한 뒤 한 편씩 처리한다.
  `osk doctor --repair frontmatter --plan`의 표준 입력에 UTF-8 JSON `{"name":"Hand note"}`를 보낸다.
  파일 경로, 원본 해시(`expect_hash`), 분류와 근거, 채울 값(`fill`), 추가로 필요한 항목(`required`)과
  보호영역을 확인한다. 미리보기에서는 ID를 발급하지 않는다.
  - 복구(`recovery`)는 원래 ID를 유지한다. 이전 판본이나 승인본에서 확인한 ID가 표시되면 그대로 복원한다.
    다른 자료에서 같은 글의 ID를 확인했다면 `id`에 그 값을 보낸다. 생성 시각은 원래 값을 확인해 쓴다.
  - `previous_ids`가 나오면 같은 경로에 본문이 다른 글이 그 ID로 있었다는 뜻이다. 이전 판본과 비교해 고쳐 쓴
    같은 글이면 그 값을 `id`로 보낸다. 기록된 생성 시각과 저작 정보는 엔진이 채운다. 새 ID를 발급하면 원래
    글을 기다리는 검토가 끝나지 않는다.
  - 신규 등록 후보(`registration`)는 이전 동일성을 확인하지 못한 글이다. 등록하려면 본문을 읽고
    `osk doctor --repair frontmatter`에 예를 들어
    `{"name":"Hand note","expect_hash":"sha256:…","id":"new","summary":"보관한 기록의 저작자 표기 방법"}`을
    보낸다. 해시는 미리보기 값으로 교체한다. 원문의 결정자와 기초자 중 미상인 항목만 `unknown`이 된다.
  - 적용 후 `osk doctor --vault`로 재진단한다. 보호영역은 사용자 승인이 필요하다.
    [필드별 처리와 이전 판본 확인 범위](frontmatter-repair-design.md)를 참고한다.
- **관측 절 수리.** `doctor --vault`의 `Observation section repair`에서 자동으로 고칠 항목과
  그 뒤에도 남는 위반의 수를 본다. 미리 보기를 지원하는 판에서는 `doctor --repair --plan`으로
  수리할 노드와 보류 사유(`nodes`), 줄별 전후(`details`), 해제 대상(`containment`)을 확인한다.
  미리 보기는 기기의 계획서나 수리 지시서도 바꾸지 않는다.
  **`doctor --repair`는 즉시 수리한다.** 관측 절을 고치며, 백그라운드 검토가 차단된 앱에서 당시의
  원본 출력이 그대로이고 현재 엔진의 검사도 통과하면 차단을 해제한다. 실제 해제 목록은
  `containment_cleared`에서 확인한다. 차단 기록이나 원본이 달라지면 해제하지 않는다.

  변경 전에 `.osk/evidence-repair-plan.md`에 계획을 남긴다. 계획서를 쓰지 못하면 중단한다.
  잠금 안에서 원본과 수리할 결과의 해시를 다시 대조한다. 글은 버리지 않고 frontmatter와
  수정시간은 유지한다. 노드마다 전후를 `_ledger/migration/`에 남기고 본문이 바뀐 노드의
  재검토·증류 기록을 새 상태로 이어 적는다. 노드 하나에 이 순서로 한다.

  - 합치기. 끝이 아닌 자리에 남은 관측 절의 줄을 노드 끝 관측 절의 앞에 넣고 그 제목을 걷는다. 줄이
    아닌 글이 든 절은 보류한다 — 어디까지가 관측인지 사람이 가른다.
  - 올리기. 관측 절에 든 노드 링크 줄(`- [[제목]]`)을 본문 끝으로 올린다.
  - 바로잡기. 날짜·내용은 갖췄는데 좌표 칸에 다른 글이 섞였거나 손상된 줄을, backtick 안의 표기가
    좌표로 해석될 때 2칸 공식 형식으로 다시 적는다. 칸의 나머지 글은 내용 끝의 괄호로 옮긴다. vault에
    없는 경로가 이 기기에 놓인 외부 루트 하나에만 있으면 별칭 좌표로 적는다 — vault에 있는 파일의 없는
    제목이나 노드를 가리키는 좌표는 외부 루트에서 찾지 않고 위반으로 둔다. 손상 줄에 `지지` 외의 입장
    낱말(`조건`·`반례`·비표준)이 있었으면 내용 머리에 `<낱말>: ` 접두로 의미를 보존한다. 유효한 한 줄
    구형 3칸 줄은 수리 대상에서 제외해 `--migrate`가 전담한다. 관측 줄 아래에 이어 적은 행은 그 줄의
    내용 끝에 잇는다 — 관측 절에서는 줄 하나가 근거 하나다.
  - 내리기. 출처를 확인할 수 없는 줄은 `doctor --repair unsourced --plan`으로 미리 본다.
    사용자가 원할 때만 `doctor --repair unsourced`로 적용한다. 앞의 기계 수리와 함께 남은 줄을
    본문 `## Unverified observations`로 옮긴다. 끝에 `## 출처 미확인 관측` 절이 있으면 그곳을 쓴다.
    글은 남고 근거에서만 빠진다. 이 모드에서는 백그라운드 검토 차단을 해제하지 않는다.
    줄이 남지 않은 관측 절도 제목은 둔다 — 제목은 증류 영수증이 재는 단위다. 날짜만 어긋난 줄은 내리지 않는다(이행의 날짜 맞춤이
    맡는다).

  관측 절은 증류 영수증이 재는 **단위**(`prose.segment_texts` — 목록 항목은 뒤따르는 행과 한 단위)로
  다룬다. 옮길 때는 단위째 옮기고, 놓는 자리에서도 제 단위로 남게 뗀다. 단위의 글이 달라지는 바로잡기는 옛
  단위를 잇는 새 줄 **전부**를 로컬 증류 저널에 이어 적는다 — 한 줄이 두 줄이 됐으면 둘 다 보존 대상이다.
  다음 노드는 쓰지 않고 까닭과 함께 보류로 낸다.
  - 무엇이 이었는지 기계가 말할 수 없는 단위가 사라지는 수리.
  - 다른 노드가 `derived-from`이나 링크로 가리킨 제목의 범위가 달라지는 수리 — 제목 이행과 같은 규칙이다
    (`evidence_migration.cited_headings`). 가운데 남은 `# 관측`을 다른 노드가 `[[노드#관측]]`으로 가리키면
    합치지 않는다. 옛 제목 `## 근거`는 관측 절이 아니므로 수리가 보지 않는다 — 이행(`--migrate`)이 맡는다.
  - 근거로 서던 줄이 관측 절에서 빠지는 수리. 옮기는 글이 Markdown 구획을 연 채로 끝나면(닫히지 않은 코드
    펜스) 그 뒤의 관측 절이 통째로 코드로 읽힌다 — 검증기에는 위반이 없어진 것으로 보이므로 따로 막는다.
    손대지 않은 줄뿐 아니라 합쳐 옮긴 줄과 바로잡아 새로 적은 줄도 고친 본문에서 근거로 읽혀야 한다.
  - 쓰기가 거부할 노드가 되는 수리. 쓰기 경로가 노드 하나에 하는 판정(계약과 나가는 참조의 위상,
    `node_checks.node_errors`)을 수리 앞뒤에 견준다 — 줄을 바로 적으면 그 좌표가 참조로 서고, Domain 노드가
    인용 기록을 직접 가리키게 되는 것처럼 다른 규칙을 어길 수 있다.

  남는 것에 할 일은 **수리 지시서**로 낸다(`osk.evidence_orders`). 남는 줄은 출처를 찾아야 하고 그 일은
  노드와 출처를 읽는 에이전트가 한다 — 남은 수만 알리면 줄마다 무엇이 틀렸고 어디서 출처를 찾는지부터 다시
  알아내야 한다. `--repair`를 적용할 때마다 수리한 뒤의 상태를 두고 남는 것을 종류로 가르고, 종류마다 할
  일과 그 아래 노드별 줄·까닭을 `.osk/evidence-repair-orders.md`에 적는다. 보고에는 그 파일
  (`work_order.file`)과 종류별 수(`work_order.kinds`)가 실리고, 남는 것이 없으면 파일을 지운다. 종류는 줄의
  모양만으로 가른다.
  - `outside` — 좌표 칸의 경로가 vault에도 이 기기에 놓인 외부 루트에도 없다. vault 안에서 옮겨진 파일이면
    지금의 경로로 고치고, 외부 저장소의 파일이면 사용자가 그 저장소를 외부 루트로 올린 뒤의 `--repair`가
    별칭 좌표로 바로잡는다. 선언됐지만 이 기기에 놓이지 않은 외부 루트가 있으면 지시서가 그 별칭을 댄다.
  - `conversation` — 줄이 대화(`<하네스>/<대화 ID>`)나 원본 턴(`native:…`)을 이름으로 댔다. 인용할 턴을
    골라 `cite_round`로 인용하고 받은 좌표로 줄을 고친다.
  - `record` — 라운드 좌표의 인용 기록이 vault에 없다. 동기화한 뒤 다시 재고, 어디에도 없으면 대화를 알 때만
    다시 인용한다.
  - `date` — 날짜가 인용한 턴의 날짜와 다르다. `--migrate`의 날짜 맞춤이 고친다.
  - `rewrite` — 그 밖. 까닭을 읽고 형식대로 다시 적는다(PR·이슈·커밋·웹 문서는 확인한 URL, 노드를 가리키는
    줄은 `derived-from`).
  - `section` — 줄이 아닌 글이 든 관측 절이 노드 가운데 남았다. `held` — 수리가 쓰지 않은 노드와 그 까닭.

  대화를 댄 줄에는 엔진만 아는 것을 채운다 — 그 대화의 원본이 이 기기에 있는지, 있으면 줄의 날짜와 그 앞뒤
  하루에 사용자가 말한 턴의 좌표(`native:…`)·날짜·발화 앞머리. 그날의 턴이 먼저 온다. 응답까지 끝난 턴만
  싣는다 — 끝나지 않은 마지막 턴은 `read_cited`로 읽히지 않는다(발화의 일부를 알면 `quote`로 인용할 수 있다). 대화의 턴을 훑는 도구가
  표면에 없으므로 이 좌표가 인용할 턴을 고르는 길이다 — `read_cited(ref=…)`로 읽고 `cite_round(turn=…)`로
  인용한다. 줄이 턴까지 댔으면 그 턴 하나만 싣는다. 원본을 읽지 못했으면(같은 ID의 원본이 여럿인 때 등) 없다고
  하지 않고 그 까닭을 싣는다 — 같은 까닭이 인용도 막는다. 발화 앞머리는 비밀 거르개를 거친 뒤에 자르고, 한 줄에
  30개까지 싣는다. 어느 턴이 그 줄이 적은 것을 보였는지는 에이전트가 읽고 정한다 — 지시서는 노드를 쓰지
  않고, 맞는 턴이 없으면 인용하지 않는다. 지시서는 이 기기의 원본에서 읽은 글을 담으므로 `.osk/`에만 둔다.
  출처를 끝내 찾지 못한 줄은 `unsourced`로 내린다 — 그 뒤에 남는 종류는 `date`·`section`·`held`다.
- **관측 절 위반을 새로 들이지 않는 쓰기 검사.** 쓰기(`create_node`·`update_node`)는 검증기와 같은 판정
  (`evidence.violations`)으로 쓰기 앞뒤의 본문을 재고, 이번 쓰기가 더한 위반만 본다. 이미 있던 위반은 쓰기를
  막지 않는다 — 남이 만든 위반 때문에 내 쓰기가 막히면 안 된다. 같은 위반을 하나 더 더하는 것은 더한 것이다.
  잘못 놓인 절은 절마다 하나로 세고 제목 행으로 가린다 — 이미 그런 절이 있는 노드에 하나를 더하거나, 하나를
  걷으며 다른 하나를 만드는 쓰기도 더한 것이다.
  위반의 종류마다 하는 일이 다르다.
  - 거부한다 — 관측 절 뒤에 다른 절을 두거나 관측 절을 둘 두는 쓰기(`section`), 꼴이 다른 줄(`form`), 노드를
    가리키는 줄(`node`, 노드 근거는 `derived-from`이다). `derived-from`의 비노드 대상도 거부한다 — 그것은 옛 형식이라
    이 규칙이 아니라 늘 도는 `옛 형식` 검사가 알리고 `osk doctor --migrate`가 옮긴다.
  - 고쳐 적는다 — 인용한 턴의 날짜와 다른 날짜(`date`).
  - 받고 보고한다 — 해석되지 않는 좌표(`reference`). 미결 참조는 저장 실패로 바꾸지 않는다(Mechanism §9-4
    1항). 응답의 `reference_review`에서 항목별 원인(`items[].problem`)과 공통 안내(`instruction`)를 확인한다.
    `reference_review.validation`은 이 노드에 저장된 미해결 관측 줄을 신규(`new`)와 기존(`existing`)으로
    나눈다. 같은 좌표도 별도 줄에 남으면 각각 세고, 합쳐진 라운드는 한 줄로 센다. `evidence-section`이
    활성 상태면 두 수의 합이 전체 검증 실패에 포함된다(`fail_count`). 비활성 상태면 보고만 하고
    `fail_count`는 0이다. 이 수는 해당 노드의 미해결 관측 출처만 나타낸다. 검증 설정을 읽지 못하면
    `active`와 `fail_count`는 `null`이며 저장 결과는 그대로 유지한다.

  켜지는 규칙(`cluster-overview`·`evidence-section`)의 위반 종류마다 이 셋 가운데 무엇인지와 이미 있는 위반을
  고치는 길이 `validate.COVER`에 한 행씩 있다. 규칙이 켜지면 위반은 verdict를 FAIL로 만들므로, 새 위반을 막는
  장치와 고치는 길이 없는 규칙은 켤 수 없어야 한다 — 관측 절 규칙은 쓰기 검사보다 보름 먼저 켜졌고 고치는
  길은 한 달 뒤에 왔다. 구조 시험이 표의 행마다 그 위반을 만드는 쓰기를 실제로 해 보고 규칙의 위반 수가 표가
  말한 대로 움직이는지 본다. 새 규칙과 새 위반 종류는 표의 행과 그 시험의 사례 없이는 통과하지 못한다.
  `cluster-overview`의 `unreachable`은 새 노드에 한한다 — 허브 본문에서 Link를 지우는 쓰기는 막지 않는다.

호스트마다 다른 것 — 판별, 전사 위치, 훅 출력 형식, MCP·훅 등록 자리, 신뢰 기록,
판본 해석 — 은 엔진의 `osk/harness/` 어댑터 한 곳에 있다. 포착과 훅 스크립트와
`doctor`는 이 등록부를 사용한다. 전사 형식 해석
(`osk/transcripts.py`)과 구독 fork(`osk/response_growth.py`)는 제 모듈에 있고,
어댑터는 fork 지원 여부만 선언한다.

### 대화 추적과 인용 (`integration capture` · `cite_round`)

대화 원문은 하네스 전사에 남는다(시행령 §2 2항). 훅의 `integration capture`는 완료된
턴을 **원본 좌표**(`native:<하네스>:<대화 ID>:<턴 ID>`)와 해시로 기기 로컬 커서에만
적는다. vault에는 아무것도 쓰지 않으므로 세션을 결속하지도 않는다. 같은 대화를 몇 번
다시 포착해도 같은 좌표가 나오고, 로컬 커서를 잃으면 같은 좌표로 다시 추적한다.
미완료 턴·손상·지원하지 않는 전사 형식은 포착 완료로 세지 않는다. 착지가 없는 대화
(결속 없는 키에 `space`도 없음)도 추적한다 — 추적은 vault에 쓰지 않고, 착지는 노드 쓰기에
필요하다(Mechanism §9-4 3항). 인용 기록은 루트 `_cited/` 한 자리라 착지 없이도 인용한다. 그런
대화는 검토가 시행령 §3 9항에 따라 소속을 정한다. 남길 것이 없으면 소속 없이 `no_value`로
닫는다. 닫음은 검토한 턴까지이고, 새 턴이 오면 그 대화를 다시 검토한다. 남길 것이 있으면
소속 scope를 정해 노드를 그 scope에 쓴다(`create_node(..., space="00_Scope/<이름>")`) —
프로젝트 키를 쓰는 폴더라면 성공한 쓰기가 그 scope를 프로젝트의 결속에 더한다. 한 대화가
여러 scope의 활동을 품으면 활동마다 그 scope에 쓴다. 이어지는 활동 없이 Person에 둘 것만
남으면 scope를 열지 않고 Person Space에 쓴다. 이 판 전에 착지 미정으로 남은 대화는 다음
훅이나 정기 실행이 한 번 다시 포착한다.

검토는 그 대화, 또는 같은 대화의 Stop fork가 한다. 원본 턴은 검토자의 문맥에 있으므로
다시 읽지 않고, 노드로 옮길 지식이 나온 턴만 인용한다.

```text
cite_round(conversation="claude/<대화 ID>", quote="그 턴 사용자 발화의 짧은 일부")
```

엔진이 전사에서 그 턴을 찾아 사용자 발화를 `_cited/`에 옮기고, 에이전트 응답은 원본
위치와 해시로 남긴다(`note`로 요지를 덧붙일 수 있다). 응답의 `round_ref`를 증류의
`sources`로 쓰고, `coordinate`로 노드 끝 `# 관측` 절에 줄을 단다 — `derived-from`은 노드만
받고, 증류는 출처를 이 줄로 확인한다. 같은 턴의 같은 발화를 다시 인용하면 쓰지 않고 같은 `round_ref`를 돌려준다.
같은 턴 ID에서 발화가 바뀌었으면 새 라운드로 인용하고 응답의 `supersedes`에 앞선 좌표를 적는다. 진행
중인 턴도 인용할 수 있으며 끝난 뒤의 같은 턴과 좌표가 같다. 원본 전사를 읽을 수 없을
때만 `user`로 발화를 직접 주고, 그 라운드는 `user_by: caller`로 표시된다. 인용 기록은
비밀값 치환·숫자 H2 escape·append-only 규칙을 그대로 따른다. 인용은 결속을 세우지 않는다 —
결속은 노드 쓰기가 더한다.

검토하지 않은 첫 사용자 발화로부터 12시간이 지난 대화는 이어지고 있어도 정기 실행이나
[밀린 대화의 추가 검토](#대화별-검토-훅-최종-답변-stop-9회)가 맡을 수 있다(#534, #653).
진행 중인 턴은 끝난 뒤에 읽는다. 원본 전사에서 그 발화의 시각을 알 수 없으면 대화가 12시간 넘게
조용해진 뒤에 맡는다. 조용해졌는지는 전사 파일의 수정 시각으로 본다. 다만 Claude
Code는 대화가 이어지지 않아도 세션 파일을 다시 고치므로, 최근에 바뀐 Claude 전사는 마지막
사용자 발화(턴이 도는 동안 보낸 말 포함)나 응답의 시각으로 본다(#464). 실행 에이전트는
그 대화의 미검토 턴만 MCP `read_cited`로 이 기기의 원본 전사에서 읽는다.

```text
read_cited(ref="native:claude:<대화 ID>:<턴 ID>")
```

턴마다 6000자 선별본과 바로 앞 턴의 `previous`가 온다. 선별본에는 사용자의 말, 질문 도구에서 고른 답(Claude Code와
Antigravity), 에이전트의 마지막 메시지가 든다. 그 앞의 중간 글은 빼고 수만 `omitted_events.in_between`에 적으며, `query`로
찾을 수 있다. 중간 글이 모두 3000자를 넘는 긴 턴에서는 남는 자리에 뒤의 것부터 싣는다. 돌려주는 글은 인용처럼 비밀값 필터를
거치고(`filtered`), `hash`는 원문의 해시다. 앞선 맥락은 판단에 필요할 때만
`previous`를 같은 방식으로 한 턴씩 거슬러 읽고 대화 전체를 읽지 않는다. 쓰기는 없다. 미검토 턴이 없는 대화는 읽지
않고, 검토하지 않은 첫 발화가 12시간을 넘기기 전에는 대화 자신의 검토 주기에 맡긴다.

비대화형 CLI 실행으로 확인된 대화는 추적과 검토에서 제외한다. Codex와 Claude Code는 전사의
실행 표지로도 확인한다. Antigravity와 Kiro는 훅을 직접 부른 CLI의 실행 옵션을 확인한다.
`codex exec`, `claude -p`, `agy -p`, `agy --input-format stream-json`,
`kiro-cli chat --no-interactive` 등이 해당한다. OpenCode는 `--archived`로 만든 대화만 제외한다 —
`opencode run`은 표지를 남기지 않아 대화형과 가려내지 못한다. 대화형 CLI와 실행 방식을 확인할 수 없는
대화는 그대로 추적한다. 이전 판에서 이미 추적한 턴은 검토 대상으로 유지한다.
일반 비대화형 실행도 시작할 때 기존 프로젝트에 연결된 기억을 주된 scope부터 읽어 온다.
새 연결이나 대화 기록은 만들지 않는다. OSK 내부 검토 작업과 하위 에이전트에는 이 문맥을 싣지 않는다.

구판이 `_raw/`에 저장한 라운드와
정정으로 다시 연 검토도 정기 실행이 맡는다. 정기 실행은 먼저 기다리는 대화를 모두 포착하고(모델
비용이 없다), 따라잡은 커서로 순서를 세워 작업을 고른다 — 새 턴으로 다시 열린 대화도 추적되어 그
턴의 시각으로 줄에 선다. 대화는 지금 자리에서 고른 횟수가 적은 것부터, 같으면
다음 미검토 턴이 이른 것부터 고른다 — 진척 없이 끝난 대화가 예산을 계속 차지하지 않고, 옛 내용이
새 내용 뒤에 쓰이지 않는다. 고른 횟수는 정기 실행의 시도만 센다 — 대화 검토 fork의 시도, 한도
거절·잠금으로 기다린 실행, 결과가 없는 실행은 세지 않는다. 작업자가 실패한 실행은 최근 7일 것만
센다. 실패를 부르는 대화는 다른 대화에 차례를 넘기되, 오래전 한 번의 실패로 맨 뒤에 묶이지 않는다. 원본을 잃는 등 작업을 만들 수 없는 대화는 건너뛰고 다음 대화를 고른다.
구판 커서의 저장 라운드는
그대로 검토 대기에 남고, 새 턴은 그 뒤에 원본 좌표로 붙는다. 대화가 추적한 턴을 모두
검토하면 — 그 대화 안에서든 Stop fork나 정기 실행에서든 — 그 대화의 Stop·user 턴 계수는
0부터 다시 센다.

Claude가 복제한 과거 대화(resume·fork)는 같은 scope의 부모 커서가 같은 턴을 추적하면
그 턴을 자식의 검토 대상에서 뺀다. 결과 위치에 박힌 대화 ID의 차이는 무시하고 내용
해시로 대조한다. 부모의 검토 상태를 자식에 넘기지 않으며, 부모 sessionId가 남은 전사는
자식의 parentUuid가 과거 계보에 연결돼 있어야 한다. 같은 scope로 결속된 키의 이름
변경은 이어가지만 다른 scope로 옮겨 추적하지 않는다. 새 Claude 전사 파일이 아직 없으면
파일이 생긴 뒤의 훅(작업자) 또는 catchup으로 따라잡는다. Codex의 `UserMessage` 입력과
goal·heartbeat 같은 실행 계기도 턴으로 읽으며, 늦게 인식된 과거 턴은 이미 추적한 턴
뒤에 붙는다. 별도 실행기 없는 Stop 훅은 포착을 분리 작업자에게 넘기기만 하며 작업을 강제로
연장하지 않는다. 이전 작업자의 포착 실패가 확인되면 화면 출력이 가능한 앱은 다음 Stop에서
한 번 알린다. 한국어 설정이면 한국어로, 그 외에는 영어로 알린다. 화면 출력이 불가능한
앱에서는 다음 입력 때 에이전트가 전한다.

답변 누락 경고가 뜨면 해당 대화의 `integration status --harness <하네스> --conversation <ID>`로
점검한다. `capture_recovery`는 마지막 포착 상태다. `tracking`은 원본을 다시 읽어 저장된
기록과 대조한 결과이며, 점검만으로는 기록을 바꾸지 않는다. `state`가 `current`면 완료된 턴이
일치하고, `behind`면 새로 포착할 완료 턴 수(`uncaptured_rounds`)를 확인한다. 이 수가 0이면
이전 턴에 변경이 있다. `pending_tail`은 아직 열린 턴이므로 누락으로 세지 않는다.
`skipped_turns`는 끝났지만 입력이나 답변을 읽을 수 없어 저장하지 않은 턴의 수다. 이런 턴이 있어도
같은 대화의 나머지 턴은 저장하고 검토한다. vault 전체의 수는 `doctor --vault`의 `Turns not captured`에 나온다.
대조할 수 없거나 오류가 있으면 원본 대화를 보존한다.

Stop이 전사의 최종 완료 표식보다 먼저 실행되거나 생략되면 `integration catchup`이 이미
등록된 대화의 꼬리를 따라잡는다. Claude의 Stop에도 같은 `scripts/hooks/capture_stop.py`를
등록한다. 중단·실패한 턴은 그 사실과 함께 추적하며 정상 종료나 증류 성공으로 세지 않는다.
Claude 전사에는 버려진 턴을 끝내는 기록이 없다. 그래서 최종 답 없이 12시간 넘게 멈춘 Claude
턴은 마지막 행에서 interrupted로 닫고, 그 절단 지점을 커서에 남겨 대화가 다시 이어져도 경계를
바꾸지 않는다. 같은 턴이 뒤늦게 이어지면 그 행들은 새 라운드가 된다. 작업 도중 보낸 사용자
메시지(Claude Code가 `queued_command` 첨부로 남기고 그 턴에 흡수한 것)는 그 턴의 사용자
발화로 읽고 라운드를 늘리지 않는다. 두 규칙은 이 판이 처음 추적한 뒤의 턴부터 적용하며,
그 앞에 추적한 턴은 기존 경계와 표현 그대로 읽는다.
도구 호출로 끝난 턴(데스크톱 앱의 다음 단계 상자, `ScheduleWakeup`)에는 `end_turn`이 없다.
그래서 다른 `promptId`의 프롬프트가 오면, 그 앞 마지막 행에서 턴을 닫는다. 마지막 행이 도구
결과나 끝난 응답(`end_turn`·`stop_sequence`)이면 completed, 아니면 interrupted다. 같은
프롬프트의 중단 표식은 그 턴에 남는다. 이 규칙은 v5.3이 처음 추적한 뒤의 턴부터 적용한다.

```powershell
$env:PYTHONPATH='_governance/_engine'
.venv/Scripts/python.exe -m osk.cli integration capture --harness codex --conversation <대화ID> --session <고정키> --transcript <전사JSONL>
.venv/Scripts/python.exe -m osk.cli integration prompt --harness codex --conversation <대화ID>
```

검토는 원본 턴과 기존 scope 기억을 함께 보고, 검색으로 기존 노드 갱신을 우선한다.
MCP `create_node`·`update_node`의 `distill`에 `{key,sources,hub}`를 주면 근거와
허브 연결까지 확인한다. `key`는 검토 작업의 고정 키, `sources`는 노드 또는 정확한
인용 라운드 참조(`cite_round`의 `round_ref`, 구 `_raw/` 라운드도 된다. 선정 시 해시가
있으면 `{ref,hash}`), `hub`는 기존 착지 허브다. 노드 출처는 증류가 `derived-from`에 달고,
인용 라운드는 본문 끝 관측 절의 줄이 있어야 쓴다. 인용 라운드는 그것이 가리키는 원본
턴의 검토를 `preserved`로 닫는다.
쓰기 응답의 `distillation`은 키·상태와, 끝나지 않은 단계의 남은 일만 싣는다 — 출처·대상·허브는
보낸 요청의 되울림이라 응답에서 빼고, 온전한 영수증은 작업 기록에 남는다.
본문 저장 뒤 연결 실패는 `distillation.status="pending"`이다. 같은 요청을 재시도하면
같은 노드에서 이어간다. 다음 worker는 `update_node(name=<기존 id>,distill={resume:<키>})`로
저장된 본문을 재작성하지 않고 연결을 복구한다. `settle`과 `distill`은 함께 주지 않고
증류 완료 뒤 퇴출을 처분한다.

`integration review`의 stdin은 `{through,outcome,reason,targets}` JSON이다.
`through`는 prompt가 낸 snapshot이며, 이후 대화가 늘어도 그 snapshot까지만 닫는다.
`preserved`의 targets는 `[{key:<완료된 증류 키>}]`, `scope_brief`(구 `summary` 호환)는
`[{text:<실제 scope 기억의 발췌>}]`다. `no_value`는 배울 것이 없다는 판단,
`deferred`는 보류 사유와 다음 조치다. scope 브리프·배울 것 없음·보류를 노드 성장으로 세지 않는다.
다른 대화가 같은 scope를 저장해도 이 검토 결과를 대신할 수 없다.

ACK 뒤에는 대상 노드·최상위 군집·출처 링크만 본다. 본문 편집·허브 이동·scope 기억 정리는
닫힌 검토를 다시 열지 않는다. 구조 신호가 깨지면 `review_status`의 `structure`와 `growth status`에
보고만 한다. 저장 기록이나 인용 기록을 정정했다면 정정한 쪽이 `integration reopen --ref <라운드> --reason <사유>`로
그 라운드를 읽은 검토를 다시 연다 — 대화가 추적한 라운드든, 그 라운드를 출처로 쓴 보존 영수증이든 같다. 구판
커서의 좌표 표기도 받는다. 다시 연 검토가 닫히기 전에 또 정정하면 새 토큰으로 옮겨, 앞선 판을 읽은 ACK는
그 검토를 닫지 못한다. 다시 연 검토는 정정한 좌표(`repair.corrected`)와 그 라운드를 출처로 쓴 노드(`repair.targets`)를
지니고, 대화 안 검토 안내와 작업자의 작업에 함께 실린다 — 인용 라운드는 그 검토의 refs에 없기 때문이다.
이전 릴리스의 상시 재확인이 남긴 복구 대기는 그 대화를 처음 볼 때 닫힌다.

### 프로젝트를 정하지 않는 대화

홈·바탕 화면(`Desktop`)·문서(`Documents`)·다운로드(`Downloads`)·드라이브 루트나
`~/.gemini/config` 자체에서 연 대화는 기존 결속을 따르거나 새 결속을 만들지 않는다.
그 자리에 Git 저장소가 있어도 같다. 이 규칙은 해당 경로에만 적용하므로 전용 하위 폴더를
열면 프로젝트별로 묶을 수 있다. Antigravity에서 작업 폴더가 없거나 여러 개라 모호한
대화도 결속 없이 추적한다. 쓸 때마다 `space`로 저장할 곳을 지정한다. `create_node`는
`session`을 빼고, `scope_memory`는 시작 훅이 준 `session`을 그대로 쓴다.

### 일회성 작업 폴더

앱이 대화마다 새로 만드는 폴더는 이름이 같아도 무관한 대화끼리 섞이지 않도록 프로젝트에
결속하지 않는다(시행령 §3 10항, Mechanism §6-2 6항). 예전 결속도 따르지 않는다.
대화를 처음 포착할 때 원본 전사에 적힌 작업 폴더(없으면 훅의 작업 폴더)로 판별하고 그 대화에
고정한다. 같은 이름의 다른 저장소에는 영향을 주지 않는다. 매번 저장 위치(`space`)를 지정하고,
`create_node`에서는 `session`을 생략한다. `scope_memory`처럼 `session`이 필수인 도구에는
훅이 준 값을 그대로 쓴다.

**설치할 때 규칙을 직접 등록할 필요는 없다.** 아래 경로라도 Git 저장소 안에서는 일회성으로
판별하지 않는다. 단, 홈·바탕 화면·문서·다운로드·드라이브 루트·`~/.gemini/config` 자체는
Git 여부와 관계없이 결속하지 않는다. 한 주제의 대화를 모으려면 전용 폴더 하나를 연다.

**Windows에서 확인한 규칙**

| 하네스 | 일회성 작업 폴더 | 확인한 판본 |
|---|---|---|
| Codex 데스크톱 | `~\Documents\Codex\<YYYY-MM-DD>\<제목>`, `…\<YYYY-MM-DD>\task-N\<제목>`, `…\<YYYY-MM-DD>-<제목>` | 0.171.0-alpha.13.2 |
| Claude 데스크톱 | `%APPDATA%\Claude\scratch-workspaces\<uuid>\<uuid>\scratch-<YYYY-MM-DD>-<hex6>` | 2.1.281 |
| Claude 데스크톱 3.16 이후(Store 설치) | `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\scratch-workspaces\<uuid>\<uuid>\scratch-<YYYY-MM-DD>-<hex6>` | 2.1.308 |
| Antigravity | `~\.gemini\antigravity\playground\<단어-단어>` | 2.36.0 |

**macOS와 Linux의 추정 규칙**

v6.3.0 이후 추가된 규칙이다. 공개된 경로 사례를 참고했으며 실제 앱에서 검증한 판본은 없다.
Codex의 Linux 경로는 macOS 사례를 바탕으로 추정했다. 다음 모양의 경로와 그 하위 폴더만
일회성으로 판별한다. 다른 모양은 건너뛰고 판본 차이도 경고하지 않는다.

| 하네스 | 뿌리 폴더 | 그 아래 경로 |
|---|---|---|
| Codex 데스크톱 | `~/Documents/Codex` | `YYYY-MM-DD/<이름>` 또는 `YYYY-MM-DD-<이름>`. 이름은 `task`, `task-숫자` 또는 `study-plan`처럼 하이픈으로 이은 영문 소문자·숫자 조합 |
| Claude 데스크톱 | macOS는 `~/Library/Application Support/Claude/scratch-workspaces`, Linux는 `~/.config/Claude/scratch-workspaces` | UUID 폴더 한두 단계 아래 `scratch-YYYY-MM-DD-<16진수 6자리>` |
| Antigravity | `~/.gemini/antigravity/playground` | `blue-moon`처럼 하이픈으로 이은 영문 소문자 단어 |

판별 기준은 폴더다. 예를 들어 Codex가 만든 폴더에서 연 Claude Code 대화에도 같은 규칙이
적용된다. `00_Scope/Workbench/_ledger/workspaces.jsonl`에 따로 등록된 규칙은 이 기기에
해당하는 것부터 최신순으로 보고 내장 규칙보다 우선한다. Windows 내장 규칙과 직접 등록한
규칙에서는 뿌리 아래의 경로 모양이 예상과 달라도 결속을 막고 규칙을 다시 확인하라고 알린다.
확인한 앱 판본의 주·부 번호가 달라지면 경고한다.

### Scope에서 Domain으로 정기 재검토

`growth plan`과 `growth prompt`는 쓰기 없는 미리보기다. `growth run`은 알려진 대화의
미포착 꼬리를 따라잡고, 검토할 snapshot과 비교할 Scope 노드 집합·해시를 고정한 뒤
제한된 외부 에이전트 실행에 그 입력을 준다. Scope 통합으로는 검토하지 않은 첫 발화가 12시간을 넘긴 대화의
미검토 턴(원본 전사에서 그 턴만 읽는다), 구판이 저장한 라운드, 정정으로 다시 연 검토를 맡는다.
짧게 끝난 대화와 며칠씩 이어지는 대화도 여기서 증류 기회를 갖는다. 12시간이 지나기 전의 턴은 그 대화와
Stop fork에 남긴다. 이번 실행에서 생긴 Scope 노드는 다음 실행의 Domain 후보가 된다.
한 번의 실행(`--limit`, 기본 3)은 Scope 통합·Domain 비교·참조 정돈·14일 초과 퇴출·근거
재검토를 **합쳐 최대 `--limit`건**이다. 각 작업군은 기록된 시도 순서에 따라 돌아가며 기회를
받는다. Scope 통합은 새 원문 최대 9라운드씩, Domain 비교는 후보당 최대 8개
노드다. 선택하지 않은 대기와 뒤의 라운드는 완료하지 않는다. 복구도 최대 9라운드씩 별도
확인하며 모든 묶음의 증거가 유효해야 원래 snapshot이 완료된다. 원대화의 새 완료 커서는
되감지 않는다.
기존 Scope와 새 Scope의 조합도 비교하며,
같은 입력 집합의 완료된 검토는 반복하지 않는다. 프로세스 종료코드 0만으로 완료하지 않고
실제 Domain 본문·근거·허브와 입력 해시를 확인해야 한다.
결과의 `ok`는 고른 작업을 모두 끝냈는가다. 여러 번에 나눠 끝나는 조직 검토는 남은 구간을
줄였으면 이 실행의 몫을 끝낸 것으로 본다 — 줄이지 못했으면 `incomplete`다. `growth run`의 종료 코드는
실행 자체가 실패했을 때(돌지 못함·작업자 비정상 종료·결과 묶음 거절이나 미적용·적용 중 저장소 오류)만
0이 아니다 — 작업이 남은 실행을 운영체제 스케줄러가 실패로 남기지 않는다. 결과 묶음에서 판정이 틀린
항목 하나를 받지 않은 것(`final_reviews.errors`)은 그 항목만 진척이 없는 것이라 실패가 아니다
(#420). 적용하다 디스크·잠금·기록부 오류가 난 항목은 `final_reviews.faults`에도 남고, 그것은 실패다.
다른 실행이 잠금을 쥔 것(`busy`)과 한도 거절(`limited`)도 실패가 아니라 대기다(#173). 한도
거절은 Claude가 `rate_limit_event`로 `rejected`를 낸 것, 또는 끝나지 못한 Codex 작업자 뒤에 다시
조회한 Codex가 소진인 것이다. 그 조회가 답하지 못하면 거절이 아니라 작업자 실패로 남는다.

정기 실행은 `growth run --daily`다(#175, 2026-10-18 결정). 하루 한도 L을 묶음으로 나눠 돈다.

- **묶음.** Scope 통합은 한 묶음에 최대 9턴, 900초를 배정하고 L에 한 작업으로 센다.
  같은 프로젝트의 다른 대화도 남은 턴 안에 대기분 전체가 들어가면 함께 검토한다.
  프로젝트가 정해지지 않은 대화와 사용자상 검토 대상 대화는 각각 단독으로 검토한다.
  사용자상 검토 대상이 나오면 그 뒤의 대화는 다음 묶음에서 준비한다. 나머지 큐는 3개씩 600초다.
  Scope 통합이 첫 차례를 갖고, 이어 나머지 큐 묶음 하나, 그다음 Scope 통합이 L−3건까지,
  남은 자리는 나머지 큐가 쓴다. 근거 재검토는 아래와 같이 따로 돈다. 포착은 하루 시작에 한 번, 공급자를 고르기 전에 한다 — 모델을
  부르지 않으므로 모든 공급자가 소진인 날에도 새 턴을 vault에 옮긴다.
- **재검토.** 논지 판정과 재검토는 L에 세지 않는다(2026-12-24 결정). 재검토만의 묶음(3개씩 600초)이
  Scope 통합의 첫 차례 뒤로 다른 묶음과 번갈아 돌고, 다른 묶음이 끝나면 대기열이 빌 때까지 잇는다.
  그래서 재검토가 고친 노드에서 이어지는 연쇄와, 그날 대화 검토가 고친 노드의 재검토를 같은 날 처리한다.
  재검토 대기열이 비면 묶음마다 다시 확인하지 않고, 다른 묶음이 모두 끝난 뒤 한 번 더 확인한다. 하루 벽시계
  예산, 사용률 0.9의 휴식, 진척 없던 작업을 그날 다시 고르지 않는 규칙은 재검토에도 같다. 예산이
  끝나 남은 재검토는 다음 날 잇는다.
  재검토 묶음이 작업자 이상이나 항목 오류로 멈추면, L을 다 쓴 날에도 `daily_limit`이 아니라 그 까닭을 남긴다.
- **한도 조회.** 묶음마다 `codex app-server`의 `account/rateLimits/read`로 Codex 한도를 읽는다.
  모델을 부르지 않는다. 실행기가 띄울 바이너리로 묻는다 — Desktop이 갱신돼 명령 파일의 경로가
  사라졌으면 실행기처럼 새 판을 따른다. 소진은 크레딧까지 바닥난 상태다 — 주간 창이 100%여도
  크레딧이 있으면 소진이 아니다. 조회에 실패하면 `no_signal`로 대기한다. 설치기가 만든 명령은
  이때 같은 CLI로 `codex login status`를 확인한다. 로그아웃 상태이거나 API 키로 로그인한 경우
  `skipped.codex`에 `subscription_required`가 표시된다. Codex만 쓰면 `unavailable`로 끝난다.
  해당 CLI에서 `codex login`으로 ChatGPT에 로그인한다.
  `setup --schedule auto`로 Claude도 등록했다면 Codex의 인증·한도 문제나 휴식 중에
  두 번째 명령 파일(`.osk/growth-command-claude.json`)로 같은 묶음을 대신 실행한다.
- **사용률 0.9에서 쉰다.** 공급자별 예산은 두지 않는다(#306 D3). 대신 공급자의 주간 사용률이 0.9에
  닿으면 그 공급자는 쉰다 — 남은 몫은 사용자의 것이다. Codex는 위 조회의 주간 창(크레딧이 있어도 쉰다),
  Claude는 가장 최근 Claude 실행(정기 묶음·대화 검토 fork) 출력의 한도 알림에 실린 7일 사용률을 본다.
  Claude에는 모델을 부르지 않는 조회가 없어서, 그 값은 마지막 Claude 실행 때의 것이다. 그 창이 이미
  새로 열렸으면 읽은 값을 쓰지 않는다. 모든 공급자가 쉬면 그날은 `rest`로 끝난다 — 실패가 아니다.
- **멈춤.** 진척 없던 작업은 그날 다시 고르지 않고 다음 작업으로 잇는다. 진척은 작업을
  닫았거나(보존·무가치·완료·올림) 정돈의 남은 단위를 줄인 것이다 — 보류는 진척이 아니지만, 보류나
  한 번의 무진척으로 그날을 멈추지는 않는다. 작업자 이상(비정상 종료·시한 초과·결과 묶음 거절·적용 중
  저장소 오류)이면 그 큐만 그날 멈춘다(`worker_fault`) — 대화 검토가 멈춰도 재검토·정돈·퇴출 묶음은
  차례를 받는다. 결과 묶음에서 받지 못한 항목(판정 검증 오류)은 그 항목만 그날 빼고 잇는다. 다만 진척
  없이 항목 오류만 낸 묶음이 같은 큐에서 연달아 둘이면 그 큐를 멈춘다(`item_fault`) — 같은 원인이
  묶음마다 되풀이되면 하루 한도를 헛되이 쓰기 때문이다. 진척한 묶음이 나오면 다시 세고, 보류만 한
  묶음은 세지 않는다. 이 규칙은 적체 일괄 실행(`--backlog`)에도 같다. 받지 못한 항목 수는 하루
  결과와 기기 기록의 `item_errors`에 남는다(#420). 고를 작업이 없으면 그날 멈춘다. 하루 벽시계 예산은 1.5시간이며, 넘기면 새 묶음을 띄우지 않는다. 같은 날 다시 실행하면(수동 실행·재시작) 그날 앞선 묶음의 작업 수와 시간까지 더해 L과
  예산을 지킨다. `busy`면 10분 기다렸다가 한 번 다시 시도한다.
- **공백 안내.** 하루 실행마다 멈춘 까닭과 묶음 수를 기기 기록 `.osk/growth/days.jsonl`에 남긴다.
  묶음을 하나도 돌지 못한 날이 오늘까지 이어지면 세션 시작이 그 날들과 마지막 까닭을 알린다.
  기록이 없는 날(정기 실행이 시작되지 않은 날)도 센다. 고를 작업이 없던 날은 쉰 날로 세지 않고,
  적체 일괄 실행(`--backlog`)은 정기 실행이 아니라 판정에 넣지 않는다.
- **결과 묶음 판독.** 작업자의 최종 메시지는 결과 묶음뿐이어야 한다. 다만 메시지 끝까지 가는 끝
  블록 하나가 통째로 결과 묶음이면 설명 줄 뒤에 와도 그것을 읽는다. 끝 블록은 행 머리에서 시작하는
  JSON이거나 메시지의 하나뿐인 코드 펜스다. 산문 가운데의 JSON, 코드 안의 JSON, 닫히지 않았거나 뒤에
  글이 더 있는 펜스, 코드가 그 펜스 하나가 아닌 메시지는 읽지 않는다. 코드인지는 노드 본문과 같은
  판정으로 가린다.
- **결과 묶음 다시 묻기.** 최종 메시지는 성공했는데 결과 묶음으로 읽히지 않으면, 작업자의 세션을 이어
  결과 묶음만 한 번 더 묻는다. 그 턴은 묶음 시한 안에서 많아야 5분이고, 남은 시한이 30초보다 적거나
  작업자가 한도에 막혔으면 묻지 않는다. 작업자 턴의 실패, 읽힌 묶음의 오류(manifest 불일치 등),
  다시 연결할 수 없는 사본, 옮기는 법을 모르는 인자가 든 명령(예를 들어 `--sandbox`와
  `-c sandbox_mode`를 함께 적은 Codex 명령)은 다시 묻지 않는다. 그 턴의 명령과 출력은 실행
  폴더의 `retry/`에, 기록부의 실행 행에는 `retry`로 남고, 토큰은 그 묶음의 쓰임에 더해진다
  (`usage.retry`, 재지 못하면 `usage.partial`로 표시되어 묶음 단가에 넣지 않는다).
- **포착 실패.** 묶음은 막지 않지만 그날 실행의 실패다(종료 코드 1). 이미 적힌 같은 오류(원본
  전사가 지워진 대화 등)는 날마다 다시 세지 않는다 — 대화 상태와 `integration status`에 남아
  있고, 하루 결과의 `capture.known_errors`가 그 수다.
- **주간 한도 조정.** L은 마지막 조정 날로부터 7일째 날의 첫 실행이 다시 정한다. 주는 시각이 아니라
  날짜로 센다 — 조정 시각은 포착을 마친 뒤에 적혀 날마다 달라진다. N = 지난 7일 유입 가운데 정기 실행 몫(대화마다
  9라운드 작업 수) + ⌈7일보다 오래된 대기 작업 ÷ 4⌉, S = ⌈N ÷ 7⌉, L = max(6, S + 3)이다.
  공급자 예산으로 S를 자르지 않는다. 늘릴 때는 바로 늘리고, 줄일 때는 절반까지만 줄이며, 차가 3보다
  작으면 그대로 둔다. 판단 근거(N·유입·공급자별 작업 토큰·이전과 새 L)는 그 주 첫 묶음 계획의
  `daily.adjustment`에, 묶음마다의 공급자·한도 조회·건너뛴 까닭은 `daily`에 남는다. 작업 토큰은 이
  vault가 추적하는 대화의 원본 전사에서 잰다.
- **적체 일괄 실행.** `osk doctor --vault`가 대화 검토 적체 — 지금 정기 실행이 검토할 수 있는 대화와 턴, 묶음
  수의 추정, 예상 토큰 — 를 보인다. 예상 토큰은 최근 실측한 정기 Scope 묶음(많아야 20개)의 평균 단가에
  묶음 수를 곱한 값이고, 실측이 없으면 묶음당 15만으로 잡는다. 적체를 한 번에 돌리려면
  `growth run --daily --backlog`를 쓴다 — 주간 조정·하루 한도·벽시계 예산 없이 Scope 묶음만, 대기열이
  비거나 작업자 이상이 나거나 모든 공급자가 쉴 때까지 돈다. 묶음 하나가 10분 안팎이라 오래 걸린다.
- **토큰과 캐시.** 실행 기록(`run`)마다 `usage`를 남긴다. 토큰은 캐시 읽기를 뺀 값(캐시 아닌
  입력 + 캐시 쓰기 + 출력)이다. 적중률(캐시 읽기 ÷ 입력)이 0.9보다 낮은 요청은 `misses`에
  남는다. 정기 묶음의 첫 요청은 구조적으로 식은 냉시작이라 `cold_start`에 따로 적고 판정에서
  뺀다. 대화별 검토의 첫 요청은 원 대화의 캐시를 이어받아야 하므로 판정에 넣는다. Claude는
  `result.usage`를 쓴다(`modelUsage`는 이어받은 원 대화의 누계다). Codex는 작업자 자신의 세션
  기록에서 요청별로 읽는다.

전용 에이전트는 osk MCP 도구만 쓰고 osk CLI나 셸을 실행하지 않는다. 샌드박스 안의
에이전트는 CLI를 실행할 수 없고, 시도할 때마다 시간 예산을 쓴다. 판단한 결정은 prompt가
지정한 `osk_reviews` JSON 하나로 마지막 응답에 모아 반환한다. 실행 중 MCP로 쓴 노드·인용·
보존 영수증·처분은 남지만, 결과 묶음으로만 전하는 결정(Scope 통합 ACK, Domain
no_value·deferred, 정돈·퇴출 판정, 재검토 상신)은 시간 초과로 끊기면 사라진다. 그래서
시간 제한 전에 남은 작업을 보류로 담아 응답을 끝낸다. 실행기는 성공한 최종 응답에서 이
결정을 읽어 기존 `integration review`·`growth review`·정돈 검토 검증을 샌드박스 밖에서
적용한다. 정돈 결정은 snapshot 없이 받고, 에이전트가 읽은 뒤 바뀐 검토 단위는 거절한다.
도구 출력 속 JSON이나 다른 manifest·선정하지 않은 대화의 결정은 받아들이지 않으며,
`preserved`라는 선언만으로 저장을 인정하지 않는다. 사람이 셸에서 직접 검토할 때는
`growth review --manifest <plan rid>`로 같은 검증을 거치고, 작업 한 건씩
`growth checkpoint --file <파일>`로 기록할 수 있다.

에이전트 명령은 JSON argv 배열 파일로 둔다. 명령은 stdin으로 프롬프트를 읽고 종료해야
하며, 이 인스턴스의 osk MCP에 연결돼 있어야 한다. 셸 문자열은 실행하지 않는다.
우선 격리 mini-vault에서 실제 도구 호출을 확인한 뒤 인스턴스에 등록한다.

설치기가 만든 Codex와 Claude 명령은 구독 로그인만 쓴다. Codex는 ChatGPT 로그인과
공급자, 도구 차단 훅을 확인한다. 도구 차단 훅 없이 직접 만든 명령은 이 확인을 거치지 않는다. Claude는 `forceLoginMethod`를 `claudeai`로 고정한다. 실행기는 API 자격
변수(`ANTHROPIC_API_KEY` 등)를 걷고, 모델을 부르기 전에 claude.ai 구독 로그인(`auth
status`), 설정의 `apiKeyHelper`·API 환경 키, 공급자 전환 변수를 확인한다. 확인하지 못하면
계획도 모델 호출도 없이 `unavailable`로 끝난다 — API 과금으로 대체하지 않는다.


Codex의 ChatGPT 구독 로그인으로 실행할 때는 `codex login status`가 ChatGPT 로그인을
보고하는지 먼저 확인한다. 별도 API 키나 다른 모델 공급자를 연결하지 않고, 다음처럼
인증 방식을 제한한다. 실제 사용 중인 Codex 실행 파일과 이 인스턴스의 MCP 설정을 쓴다.

```json
[
  "codex", "exec", "--json", "--sandbox", "read-only",
  "-c", "forced_login_method=\"chatgpt\"",
  "-c", "approval_policy=\"on-request\"",
  "-c", "mcp_servers.osk-system.default_tools_approval_mode=\"approve\"",
  "--model", "gpt-6.2-sol",
  "-"
]
```

설치기는 새 명령에 모델과 강도를 저장한다. Codex는 사용자 `config.toml`의 `model`과
`model_reasoning_effort`, Claude는 `ANTHROPIC_MODEL`과 `CLAUDE_CODE_EFFORT_LEVEL`
(셸 또는 `settings.json`의 `env`), 이어서 `model`과 `effortLevel`을 확인한다.
이후 앱의 전역 설정을 바꿔도 저장된 명령은 유지된다.

직접 명령을 만들 때도 모델을 적는다. `--model`이 빠지면 작업자에게 정확한
`drafter` 모델명을 알려주지 못한다. 추론 강도는 따로 적지 않으면 전역 설정을 물려받는다 — Codex는
`~/.codex/config.toml`의 `model_reasoning_effort`, Claude는 `CLAUDE_CODE_EFFORT_LEVEL`(셸이나
`~/.claude/settings.json`의 `env`)이다. `low`는 `low`로 돈다. Claude의 `effortLevel`은 정기 실행 같은
`-p` 실행에 적용되지 않았다(2.1.332 실측).

정기 실행과 대화별 검토 fork의 상한은 `xhigh`다. 12월 한 인스턴스에서 `ultra`를 물려받은 Scope
묶음은 중앙값 약 4분이 걸려, 하루 한도 27묶음을 채우기 전에 벽시계 예산 1.5시간이 16~20묶음에서
먼저 닿았다.

- **Codex.** 엔진이 `config.toml`과 명령의 `-c`에서 `xhigh`를 넘는 값(`max`·`ultra`·`persistent`)을
  보면 명령 끝에 `xhigh`를 덧붙인다. `-p <이름>`으로 고르는 프로필 파일은 읽지 않으므로, 정기 실행
  명령에 프로필을 쓴다면 강도를 `-c model_reasoning_effort=...`로 함께 적는다.
- **Claude.** 명령의 `--settings`에 든 `"maxEffortLevel":"xhigh"`를 Claude Code가 적용한다(2.1.267부터).
  `CLAUDE_CODE_EFFORT_LEVEL=max`도 이 상한을 넘지 못한다. 예전 `setup`이 저장한 명령에는 실행할 때
  엔진이 이 값을 넣는다. `--settings`를 직접 고쳐 쓴다면 `maxEffortLevel`도 함께 적는다.
  Ultracode는 추론 강도와 독립적이다. OSK가 구성한 대화 검토 포크와 밀린 대화 추가 검토,
  정기 실행은 `"ultracode":false`로 시작한다. 원 대화와 사용자 설정 파일은 그대로 둔다.
  설치 때 고른 추론 강도는 명령의 `--settings`에 든 `env`의 `CLAUDE_CODE_EFFORT_LEVEL`로 저장한다.
  `--effort`는 셸이나 사용자 설정의 같은 변수에 지기 때문이다(2.1.332 실측).
  정기 실행 모델에 붙은 `[1m]`도 유지한다. 직접 작성한 별도 설정에는 이 옵션을 직접 지정한다.

`exec`의 승인 정책은 `-c approval_policy=...`로 전달한다. 상위 명령의
`-a on-request`만 붙이면 실제 실행은 `never`로 남아 `cite_round`·`read_cited`를 거절할 수 있다.
이 설정은 해당 실행에만 적용되며 전역 승인 설정을 바꾸지 않는다. osk MCP 도구만
`default_tools_approval_mode="approve"`로 승인한다. 명령이 MCP 서버를 `-c mcp_servers={...}`로
직접 싣는다면 그 표 안에 `default_tools_approval_mode="approve"`를 둔다. 자동 검토
(`approvals_reviewer="auto_review"`)는 쓰지 않는다 — 10월에 osk 호출 4,044번을 심사해 모두
허용하면서 정기 실행 토큰의 27~29%를 썼다(#175). 셸 쓰기는 읽기 전용 샌드박스가 계속 막고,
보호영역 변경이 변경집합으로 승인받는 장치도 그대로다. 실제 원문 읽기와 노드 저장 결과까지 확인한다.
`forced_login_method`는 ChatGPT 인증으로 제한하며, 사용량은 구독의 Codex 한도에 포함된다.
Windows에서 앱과 함께 갱신하려면 위의 실제 앱 실행 경로를 등록한다. 정기 실행은
그 설치 폴더의 가장 새 CLI를, Stop fork는 원 세션과 정확히 같은 판본을 선택한다.
별도 설치 CLI/PATH를 명시하면 그 선택을 유지하므로 별도 업데이트가 필요하다.
다음 사전검사는 경로와 로컬 판본만 확인하며 모델 호출·포착·대장 쓰기를 하지 않는다. 로그인·MCP 권한·실제 증류 검사를
대신하지는 않는다. PowerShell이 UTF-8 BOM을 붙인 JSON 명령 파일도 읽는다.

```powershell
.venv/Scripts/python.exe _governance/_engine/scripts/growth_run.py --command-file .osk/growth-command.json --check
```

아래 명령은 한 번만 실행한다. 정기 실행이 필요할 때만 뒤의 스케줄러를 별도로 등록한다.

```powershell
.venv/Scripts/python.exe _governance/_engine/scripts/growth_run.py --command-file .osk/growth-command.json --limit 3 --timeout 600
```

하루 정기 실행을 손으로 돌릴 때는 공급자마다 명령 파일을 준다(최대 1.5시간):

```powershell
.venv/Scripts/python.exe _governance/_engine/scripts/growth_run.py --command-file .osk/growth-command.json --command-file .osk/growth-command-claude.json --daily
```

후보가 없으면 모델을 띄우지 않는다. 실패·보류는 완료로 접지 않으며 후속 실행에서
다시 검토할 수 있다. 입력 집합을 읽었다는 사실과 모든 입력을 같은 결론의 근거로
인용하는 것은 다르다. 의미 판정·적용 범위·반례는 에이전트가 설명해야 한다.
실행 계획과 결과는 Workbench `_ledger/growth.jsonl`에 남는다. 정기 실행은 종료 후 24시간이 지난
`.osk/growth/runs/`의 알려진 입력·출력 파일을 정리한다. 실패한 실행은 원인을 찾을 수 있게 30일 동안 남긴다.
미종결 실행, 미해결 격리 위반의 증거, 지연 제출할 피드백의 입력, 이전 판의 사용률 계산에 필요한 출력은 보존한다.
아직 풀리지 않은 운영 문제는 이 기기의 `.osk/growth/operations.json`에 있고 `growth status`의 `operations`에서 본다.
로그인이 필요하거나 같은 문제가 되풀이되면 세션 시작의 점검 안내에도 나온다.
명령에 `--model`(`-m`)이 있으면 실행 계획에 그 이름을 적고, 작업자가 새로 만드는 노드의
`drafter`로 쓰게 지시한다. 같은 모델이 내용도 결정하면 그 이름이 `author`에도 들어간다.
내용을 결정한 주체가 다르면 `author`를 따로 지정한다. Codex 작업자는 자기 정확한 모델명을 알지 못한다. Claude API 이름
(`claude-…`)은 vault 표기(`opus-5.5`)와 달라 넣지 않는다.
검토하는 턴은 현행 노드보다 오래됐을 수 있다. 작업자는 옛 사실을 날짜를 붙인 이력으로만 더하고,
현행 주장을 옛 내용으로 바꾸거나 약화·재배열하지 않는다. 이미 노드에 있는 주장을 받치기만 하는 턴은
본문을 고쳐 쓰지 않고 그 노드 끝 `# 관측` 절에 한 줄을 단다([형식](FORMAT.md#22-body)). 대화 안의
검토 안내도 같은 규칙을 싣는다.
한 번의 실행은 600초 기본 상한을 유지한다. 저장 기록 조회는 전체를 출력하지 않고 `read_cited`의 기본
`view="review"`로 사용자 발화와 답변 선별본(최대 6000자)을 읽는다. 발화와 응답은 이 예산을
나눠 쓴다. 각자 절반을 보장받고, 한쪽이 덜 쓰면 남는 만큼 다른 쪽이 쓴다. 그래서 짧은 요청 뒤의
긴 답은 예산 안에서 통째로 보인다(#442). 필요한 주장·반례만
`query`로 전체 라운드에서 검색한다. 공백으로 나눈 검색어는 모두 포함해야 하며,
최근 일치부터 발췌한다. 암호화 reasoning·실행 메타데이터는 기본 선별본에서 제외한다.
원본 바이트는 보존하며 `hash`는 선별본이 아닌 원본 라운드를 가리킨다.
인용 라운드를 `distill.sources`에 넣을 때는 `cite_round`가 준 `round_ref`만 넣는다. 그 라운드의
해시는 엔진이 읽는다(#442).
`view="full"`은 원문 포렌식용 명시 선택이다. 잘렸다고 `max_chars`를 계속 늘리거나
셸로 전사 전체를 출력하지 않는다. 선별본에서 빠진 것이 무가치하다는 뜻은 아니다.
근거를 좁혀도 판정할 수 없으면 검토 범위·미확인 주장·다음 확인을 `deferred`로 남긴다.
정기 실행의 Scope 작업은 최대 9라운드이며, 원대화의 문맥이 있는 Stop 검토와 세션 안
9·15 user 턴 검토의 최대 15라운드와 별개다. fork 자체는 원대화의 문맥을 상속하므로
기록 조회 상한이 fork 입력 전체를 제한하지 않는다. 캐시 미적중이면 그 상속 문맥이
그대로 비용이 된다. 설치·실행 성공과 캐시 적중을 따로 확인한다.

포착은 대화를 vault에 옮기지 않는다. 턴의 해시는 사용자 발화와 사용자에게 보이는 에이전트
응답의 `dialogue-v1` 표현에서 계산하며, 하네스 내부 추론·암호문·전송 메타데이터는 빼고
도구 인자/결과는 원래 식별자와 해시 참조로 대신한다. 인용 기록은 사용자 발화와 응답의
해시·요지만 담으므로 도구 원문이 vault에 들어가지 않는다. 구판이 `_raw/`에 남긴 라운드는
그대로 두고 다시 쓰지 않는다 — 바이트·번호·출처 해시·검토 영수증을 재작성하지 않는다.
전용 실행은 `OSK_GROWTH_WORKER=1`을 자식 프로세스에 전달한다. OSK의 세 훅은 이때
유지보수 대화를 새 통합 대기로 포착하지 않는다. 실행 기록과 저장 노드·근거는 그대로 남는다.
새 Domain 군집에 필요한 사용자 확인은 자동 실행이 대신하지 않는다. 기존 착지가 없으면
제안할 군집·노드 제목과 필요한 확인을 `deferred`로 남긴다.

운영체제의 매일 작업은 `setup --schedule`이 등록한다(위 '설치 도구' — Windows·macOS·
Linux). 손으로 등록하려면 Windows는 아래 스크립트를 **별도로 실행할 때** 활성화된다.
기존 동일 이름 작업을 덮어쓰지 않으며 로그인된 사용자 권한으로 하루 한 번 `--daily`로 실행한다.
작업 시간 제한은 엔진의 벽시계 예산(1.5시간)에 30분을 더한 2시간이다. 작업은 python을 직접
띄운다 — PowerShell 래퍼가 `Start-Process`로 python을 따로 띄우면 제한이 python에 닿지 않는다
(2026-10-18 실행이 15분 제한에서 22.1분 돌았다). `setup --schedule`은 이 vault를 부르는 옛 이름의
래퍼 작업(`osk-domain-growth`)을 걷어 내고 이 형태로 다시 등록한다.
실제 릴리스·인스턴스 갱신·새 MCP 재시작과 이 등록은 구현/시험과 구별한다.

```powershell
./_governance/_engine/scripts/register_growth_task.ps1 -Python "$PWD/.venv/Scripts/python.exe" -CommandFile "$PWD/.osk/growth-command.json" -ClaudeCommandFile "$PWD/.osk/growth-command-claude.json" -At '09:00'
```

기본은 공유 지식의 연속성이다. 다른 작업의 대화·미완료 요청을 현재 대화에 합치지는
않지만, 그 작업에서 이미 증류된 지식은 다음 일반 작업에서도 읽을 수 있다. 이는 독립
검토자가 앞선 결론을 보게 될 수 있다는 비용을 갖는다. 독립 검토가 명시된 실행은 별도
고정 입력 vault와 새 하네스 문맥으로 수행한다. 새 대화 ID만으로 정보 격리가 보장되지는 않는다.

### 근거 재검토 (`rechecks`)

`derived-from` 대상의 본문이 바뀌면 그 대상을 인용한 노드가 재검토 후보가 된다(시행령
§7 2·3항 · Mechanism §4-1). 대상은 노드와 그 안의 `#제목` 범위다. 노드는
본문만 보므로 요약·배선만 바뀐 노드는 후보를 만들지 않는다. 본문 끝의 관측 절(`# 관측`)도 보지 않으므로,
관측 줄을 더해도 그 노드를 인용한 노드가 후보가 되지 않는다. 옛 제목 `## 근거` 아래는 관측 절이 아니라 본문으로
잰다 — `osk doctor --migrate`가 제목을 바꾸면 그 전에 적은 재검토 기록이 그대로 맞는다. 비노드 근거(인용
라운드·파일·URL)는 재지 않는다.

- **보는 곳:** `overview`의 `rechecks`(후보 수·앞 5건·닫는 법), 검증기 경고 `rechecks`,
  `osk rechecks`(전체). 세션 시작 알림은 Git 이력을 읽기 전의 논지 판정 후보를
  대상과 시작 상태가 같은 묶음 수와 인용 쌍 수로 보여 준다. 이력이 없거나 변경량이
  너무 큰 쌍은 실제 판정에서 바로 재검토로 넘어간다. 최종 분류는 `overview`에서 확인한다.
- **처리하는 곳:** 정기 실행이 후보를 `recheck_jobs`로 받아 처리한다. 다른 일을 하던
  세션에는 맡기지 않는다. 최근 3일 안의 최신 정기 실행일에 재검토를 맡지 못했으면 — 재검토
  묶음이 그날 차례를 받지 못했거나, 고른 재검토를 닫거나 보류로 판정하지 못했으면 — 세션 시작에
  경고를 싣고, 대화 검토(fork)가 그 대화 scope의 후보를 맡는다. 정돈이 남은 것은 넘길 까닭이
  아니다. 경고는 정기
  실행이 돌았는지(돌았다면 그 시각)와 돌지 않았는지를 가른다. Domain의 후보와 루프는 정기 실행만
  맡는다.
- **전파:** 재검토가 노드를 고치면 그 노드를 인용한 노드들이 차례로 후보가 된다. 변경 없음으로
  닫으면 재검토는 전파되지 않는다. 몇 단계를 가든 에이전트가 끝까지 처리한다. 정기 실행은 하루에 처리할
  재검토의 수를 정해 두지 않는다 — 하루 벽시계 예산 안에서 연쇄가 끝날 때까지 잇는다.
- **루프와 사용자 검토:** 변경 전파의 연쇄가 전파를 시작한 노드로 되돌아오면 작업의 `loop`에
  그 루프의 노드가 실린다. 정기 실행이 그 노드들을 함께 읽고 한 번에 해소한다. 정기 실행이 해소하지 못한
  루프만 사용자에게 올린다. 정기 실행이 고친 뒤에도 같은 루프를 돌아 다시 열렸거나 두 번 맡고도 닫지 못한 것도 여기에 든다. 올린 항목은
  `overview`의 `rechecks.escalated`와 세션 시작 알림에 보이고, `rechecked`에 그 근거를 적으면
  닫힌다. 그때 노드를 고치면 새 변경이 되어, 나머지 노드는 다시 에이전트가 맡는다.
- **판단하지 못함:** 에이전트가 판단하지 못한 재검토는 닫지 않는다. 결과 묶음에 이유를 적은
  보류(`deferred`)로 남기면, 그 쌍의 다음 작업이 그 이유를 `previous_deferral`로 받는다.
  그 사이 노드나 근거가 바뀌었으면 `state_changed`가 알린다.
- **닫는 법:** 근거를 읽고 노드를 확인한 뒤 `update_node(name, rechecked=[target])`로 점검을
  적는다. 같은 호출에서 본문을 고치면 `updated`, 그대로 두면 `unchanged`가 `rechecks.jsonl`에
  남는다. `add_edges`로 근거를 다시 넣는 것만으로는 닫히지 않는다. 그 세션이 `read_node`로
  읽은 판(전문이나 필요한 범위)은 쓰기 직전과 같아야 한다 — 읽은 뒤 어느 쪽 본문이 바뀌었으면
  응답의 `recheck_unread`가 알리고 후보로 남는다. 읽은 기록이 없으면 적은 대로 닫힌다. 이 노드의 근거가
  아닌 항목은 `recheck_unmatched`가 알린다. 근거가 더는 맞지 않으면 `remove_edges`로 뺀다.
- **기록:** 새 배선은 `bound`다. 엔진으로 노드의 본문을 고치면 완료였던 근거는 완료로
  이어진다. 이름 바꾸기로 링크 표기만 바뀌면 닫힌 쌍은 닫힌 채, 열린 쌍은 열린 채 남는다.
  엔진 밖에서 본문을 고치거나 반려로 옛 본문이 돌아오면 다시 후보다.
- **기준선:** 기록이 하나도 없는 대장이면 첫 세션 시작·쓰기·성장 실행이 그때의 근거를
  `bound`(사유 `기준선`)로 한 번 적는다.

## 회귀 수트

```bash
.venv/bin/python _governance/_engine/tests/test_regression.py
```

수트는 자기 프로세스 안에서 임시 mini-vault를 `OSK_VAULT_ROOT`로 가리킨다 —
실 vault를 읽지도 쓰지도 않는다. 검토 세션에서 발견한 결함을 재현하는 시험도 여기에 남긴다.
개발 중에는 바꾼 곳의 시험 모듈을 각각 별도 프로세스로 돌린다. 전체 회귀의 실행 시점은
[정본 릴리스와 갱신](#정본-릴리스와-갱신)의 판 개발 브랜치와 검증 시점을 따른다.

## 동기화 데몬

git 동기화만 한다. 검색·색인 서빙은 하지 않는다 — 그것은 엔진과 MCP 서버의 일이다.
**결과는 기기에 남는다.** 데몬은 주기마다 결과를 기기 로컬 `osk-sync-status.json`(git 디렉터리 안,
`core.local_lock_path`)에 적는다. 세션 시작 훅과 `doctor`가 그것을 읽어 전송 보류는 곧바로, 그 밖의
실패는 하루 넘게 이어졌을 때, 하루 넘게 갱신되지 않은 기록은 돌지 않는 데몬으로 알린다
(`sync_daemon.trouble`). 동기화를 해제하면 기록도 지운다. 로그에만 남기면 사용자는 백업이 멈춘
줄 모른다.

`osk-sync-status.json`의 `pid`는 결과를 기록한 프로세스의 번호다. 워커 교체 뒤에는
서비스를 다시 띄우지 않아도 이 번호가 바뀔 수 있다. 갱신 파일을 받은 주기에는 실행 중인 판
`engine_rev`와 디스크에서 읽은 판 `engine_disk_rev`가 다를 수 있다. 다음 주기가
성공하고 두 값이 일치하면 실행 중인 워커가 디스크의 판을 쓰고 있는 것이다.

**명시적 opt-in**이라 `SYNC_ENABLED`가 없으면 즉시 종료한다. 데몬에게 원격은 `origin`뿐이다.
`origin`이 없으면 커밋만 한다(`ok (로컬 커밋만 — 원격 없음)`). 전송은 `setup --sync`가 확인해
`.osk/sync-targets.json`에 적은 fetch·push 대상으로만 한다 — origin이나 push 대상(`pushurl`·
`pushInsteadOf`를 푼 값)이 그것과 다르면 커밋만 하고 `전송 보류`를 알린다. 그래서 원격 없이
등록한 데몬은 나중에 더한 원격으로, setup이 확인하기 전에는 보내지 않는다. 그 파일이 없어도
보내지 않는다 — v5.4 전에 등록한 데몬과 손으로 등록한 데몬은 `setup --sync`를 한 번 돌려 적거나,
`{"origin": "<fetch 주소>", "push": ["<push 대상>"]}`를 직접 둔다. fetch·push 대상 어디에든
공개 정본이 있으면 어느 경우에도 보내지 않는다(`update_state.is_canonical`).

```bash
SYNC_ENABLED=1 .venv/bin/python _governance/_engine/sync_daemon.py --interval 900
```

잠금은 실제 git 디렉터리 안의 `osk-sync.lock`에 둔다(추적 트리로 폴백하지 않는다 —
데몬 자신의 `git add -A`가 잠금 파일을 커밋해 버리기 때문이다).

**동기화 대상은 `main` 고정이다**(`vault_sync.SYNC_BRANCH`). 데몬은 HEAD를 따라가지
않는다 — 어떤 세션이 다른 브랜치를 checkout해 둔 사이에 그 브랜치가 vault의 정본인
것처럼 커밋·push되면 정본이 조용히 갈라지기 때문이다. fetch·push도 `origin main`을
명시하므로 upstream이 잘못 걸려 있어도 엉뚱한 곳으로 새지 않는다.

fetch·push의 네트워크 대기는 `osk-mutation.lock` 밖에서 수행한다. fetch 결과는
호출마다 다른 임시 ref로 붙잡고, 잠금 안에서 브랜치·미완료 갱신·진행 중 Git 작업을
다시 확인한 뒤 로컬 커밋과 rebase를 한다. 전송 중 들어온 쓰기도 여기서 함께 보존한다.
잠금을 푼 뒤에는 그 안에서 확인한 커밋 SHA만 push한다. 이후 쓰기는 다음 주기에 싣는다.
push가 거부되면 새 fetch부터 한 번 재시도하며, 충돌은 기존 원복 규칙을 따른다.
임시 ref는 정상 종료·실패 시 정리한다. 강제 종료로 남아도 노트나 다음 실행에 쓰이지 않는다.

HEAD가 `main`이 아니면 적용 직전에 되돌린다. 되돌릴 수 없는 경우에는 **작업 트리를
변경하지 않고** 사유를 낸다.

| 상태 | 동작 |
|---|---|
| `main` | 그대로 동기화 |
| 다른 브랜치·detached, 추적 파일 수정 없음 | `main`으로 전환 후 동기화 (미추적 새 노드는 함께 넘어간다) |
| 다른 브랜치·detached, 추적 파일 수정 있음 | **거부** — 진행 중 작업일 수 있어 옮기지도 감추지도 않는다 |
| 로컬에 `main` 없음 | 거부 |

상시 서비스는 `setup --sync`가 운영체제마다 등록한다(위 '설치 도구'). 손으로 쓰는
launchd/systemd 예시는 `_governance/_engine/scripts/`에 있다.

### 한글 폴더에 새 노트 추가

예전 기기가 한글 폴더명을 자모 단위로 나눠 저장했어도 같은 이름을 완성된 글자로 입력할 수 있다.
노트를 만들거나 경로로 찾을 때 각 단계에서 표기가 일치하는 폴더가 하나인지 확인한다.
맥의 Git이 상위 폴더명을 조합해 보여도 데몬은 기존 Git 경로에 새 노트를 추가한다.
오프라인 커밋에도 같은 규칙을 적용한다. 기존 폴더명이나 기기의 Git 설정은 바꾸지 않는다.
서로 다른 두 폴더가 같은 이름으로 보이거나 실제 파일을 구분할 수 없으면 동기화를 보류한다.

이전 판이 오프라인에서 새 노트를 커밋한 맥은 한 폴더가 Git에 두 표기로 들어 있을 수 있다.
로컬 커밋은 계속되지만 원격 동기화는 `paths collide on another device`로 멈춘다. vault 루트에서
아래 두 명령을 차례로 실행하면 다음 주기가 그 노트를 원래 폴더로 다시 커밋해 보낸다. 첫 명령은
아직 보내지 않은 로컬 커밋을 하나로 묶고, 둘째 명령은 조합된 표기의 항목만 Git 목록에서 뺀다.
둘 다 노트 파일은 바꾸지 않는다. 첫 명령을 빠뜨리면 두 표기가 섞인 커밋이 재적용되다 멈출 수 있다.

```bash
git reset --soft "$(git merge-base HEAD origin/main)"
git rm -r --cached -- "00_Scope/폴더 이름"
```

두 기기가 같은 폴더에 서로 다른 노트를 추가하면 그 폴더의 허브 노트에 각각 링크가 생긴다.
이 목록 하나만 충돌했을 때 데몬은 원래 본문이 그대로인지, 양쪽에서 추가한 링크가 각각
실제로 새로 생긴 노트를 가리키는지 확인한다. 확인되면 두 링크를 함께 남긴다.
오프라인에서 여러 커밋이 쌓였어도 순서대로 처리한다.
기존 링크나 본문까지 서로 다르게 고쳤거나 같은 이름이 겹치는 등 판단할 수 없는 충돌은
원복하고 보고한다. 충돌 당시의 파일을 기록하지 않는 오래된 Git에서도 합치지 않고 원복한다.
자동으로 합치는 도중 외부 편집이 감지되면 편집을 보존하기 위해 리베이스를 그대로 두고 수동
처리를 요청한다.

### Obsidian 그래프 배율 충돌

`.obsidian/graph.json`을 추적하는 vault라면(기본 `.gitignore`는 이 파일을
무시한다) 그래프 확대·축소만 해도 `scale`이 바뀐다.
데몬의 pull-rebase에서 **유일한 충돌 파일이 이것이고, 양쪽 JSON이 `scale` 외에는
같으면** 재적용 중인 로컬 커밋의 파일을 그대로 보존하고 계속한다. 여러 로컬
커밋이 쌓여 있어도 순서대로 처리하며 자동 해결 건수를 로그에 남긴다.

검색식·색상 등 다른 설정이 다르거나 노트 충돌이 함께 있으면 자동 선택하지 않는다.
추가/삭제·파일 종류 변경·잘못된 JSON·중복 키·유효하지 않은 배율도 수동 확인
대상이다. 이 경우 rebase 전체를 원복하고 충돌 파일명을 보고한다. 사용자가 이미
시작한 merge/rebase는 기존처럼 건드리지 않는다.

이 예외는 `.obsidian/` 전체를 덮거나 노트에 `ours`/`theirs`를 적용하는 정책이
아니다. 그래프 설정을 공유하는 기존 정책을 유지하면서 배율만으로 동기화가
막히는 것을 막는다. 갱신이 데몬을 다시 띄운 뒤부터 적용된다.

## 줄바꿈(EOL) 이행 — 기기마다 한 번, 승인은 한 번

`.gitattributes`가 저장소 전체를 **LF로 못박는다**. 이 체계의 여러 판정이 파일의
raw 바이트에 걸려 있어서다 — 갱신의 프레임워크 대조, 보호영역의 승인본
tree(Mechanism §3 4항). 기기마다 다른 줄바꿈으로 체크아웃되면 그 판정이 기기에
의존한다.

**단, 바이트가 걸려 있다고 다 LF로 못박는 것은 아니다.** 인용 기록(`_cited/`, 호환
`_raw/`)은 append-only이고 쓰기가 기존 바이트를 접두부로 보존하는 것을 계약으로 삼는다(§9 4항).
`_scope_memory/`의 CAS 해시도 개행에 민감하다(`canon`은 NFC와 앞뒤 공백만
다룬다). 이 둘은 **쓰인 바이트가 그대로 남아야** 하므로 `.gitattributes`가
`-text`로 변환 밖에 둔다 — 아래 이행 절차가 그 자리를 건드리지 않는 근거다.

**증상.** `core.autocrlf=true`(Git for Windows 설치 기본값)인 기기에서는 노드가
CRLF로 체크아웃되어 그 기기의 **모든 보호영역이 "전 파일 수정" pending**이 된다.
거기서 승인하면 반대편 기기가 pending이 되는 핑퐁이다. `git diff`는 빈 출력이라
원인이 보이지 않는다.

**pull만으로는 이행되지 않는다.** `.gitattributes`가 바뀌어도 git은 blob이 그대로인
파일을 다시 체크아웃하지 않는다. 그리고 이 문제를 겪는 기기에서는 blob이 이미
LF인 경우가 대부분이다(`core.autocrlf=true`는 커밋할 때 LF로 정규화하고 체크아웃할
때 CRLF로 되돌린다) — 그래서 이행 기기의 `git add --renormalize .`가 **아무 파일도
바꾸지 않는다.** 실측: `autocrlf=true` 클론이 새 `.gitattributes`를 pull한 뒤에도
작업 트리는 CRLF 그대로였고 `git status`는 clean이었다. 재전개(아래 3단계)를 그
기기에서 직접 돌려야 LF가 된다. 그래서 **승인은 한 기기에서 한 번**이지만
**재전개는 기존 클론마다 한 번**이다. 새로 clone하는 기기는 처음부터 LF로
받으므로 할 일이 없다.

### A. 이행 기기에서 — 한 번

```bash
# 0) 전제 — 진행 중 작업이 없어야 한다
git status --porcelain          # 비어 있어야 한다
osk validate                    # 지금의 protected_regions를 적어 둔다

# 1) 데몬과 MCP 서버를 멈춘다
#    (mutation 잠금 경합과 중간 상태 커밋을 막는다)

# 2) 색인을 새 규칙으로 다시 만든다 — **byte-exact 구획은 빼고**
#    `-text`를 받은 구획은 clean 필터가 사라져, 여기에 포함하면 **작업 트리의
#    바이트가 그대로 새 blob이 된다.** `autocrlf=true` 기기에서는 blob은 LF인데
#    작업 트리가 CRLF인 인용 기록이 clean 상태로 있을 수 있어(체크아웃이
#    바꿔 놓은 것이다), 그 CRLF가 stage되어 **과거 append-only 기록의 blob을
#    소급 수정한다** — 그리고 다른 기기가 그 CRLF를 정확히 받는다(실측:
#    blob LF → CRLF). 이 구획은 blob을 그대로 두고 3단계에서 `-text`로
#    정확히 되펼치는 것이 맞다.
git add --renormalize -- . ':(exclude)**/_cited/**' ':(exclude)**/_raw/**' ':(exclude)**/_scope_memory/**' ':(exclude)**/_ledger/approved/objects/**'
git status --short              # 줄바꿈만 바뀐 파일 목록

# 2b) 승인 객체는 **파일 이름을 심판으로** 이행한다
#     승인 객체에는 어느 쪽을 무조건 택해도 틀리는 두 경우가 다 있다:
#       · 정상 LF 객체 — blob이 옳은데 구판 checkout이 작업 트리만 CRLF로
#         펼쳐 놓았다. stage하면 옳던 blob이 깨져 승인본이 해석 불능이 된다.
#       · 원본이 CRLF인 객체 — 구판 정규화로 blob이 이미 깨졌고 작업 트리가
#         옳다. 빼 두면 재전개가 깨진 blob으로 작업 트리를 덮어 양쪽 다 잃는다.
#     내용 주소에는 심판이 있다 — **파일 이름이 곧 내용의 sha256이다.**
#     맞는 쪽만 남기고, 둘 다 아니면 아무것도 바꾸지 않고 멈춘다.
osk store-reconcile              # 먼저 판독만 해서 무엇을 할지 본다
osk store-reconcile --apply      # 색인·작업 트리를 이름에 맞춘다

git commit -m "chore: 줄바꿈을 LF로 정규화"
#    변경이 없으면 이 커밋은 건너뛴다 — blob이 이미 LF라는 뜻이고 정상이다.
#    2b가 "판정 불능"으로 멈추면 그 객체는 이 이행 **전에** 이미 깨져 있었다는
#    뜻이다 — 그 객체를 참조하는 승인본은 해제 후 재지정이 회복 경로다.

# 3) 작업 트리를 실제로 LF로 펼친다
#    `--renormalize`는 **색인만** 고친다. 엔진은 작업 트리 바이트를 읽으므로
#    이 단계가 없으면 그 기기는 계속 CRLF를 본다.
git rm --cached -r . -q
git reset --hard

# 4) 어긋난 영역을 한 번 승인한다
osk status                      # pending인 영역이 보인다
osk approve "<영역>"            # 변경집합이 "줄바꿈만 다름"으로 표시한다

# 5) **승인 결과를 커밋한다** — 이게 없으면 다른 기기에 도달하지 않는다
#    `osk approve`는 `00_Scope/Workbench/_ledger/approvals.jsonl`에 행을 더하고
#    `_ledger/approved/objects/`에 새 manifest·blob을 쓰지만 **git commit은 하지
#    않는다.** 1단계에서 데몬을 멈췄으므로 대신 커밋해 줄 것도 없다. 그대로
#    push하면 2단계의 정규화 커밋만 올라가고, 다른 기기는 정규화된 파일만 받고
#    대응하는 승인본을 못 받아 pending에 머문다.
git add -A
git commit -m "chore: 줄바꿈 이행 — 새 승인본"

# 6) 확인하고 올린다
osk validate                    # 전 영역 clean
git push
```

3단계의 순서가 중요하다. `git checkout --force -- .`로는 **바뀌지 않는다** —
git이 색인과 작업 트리를 같다고 보기 때문이다(실측). `git rm --cached`는 색인만
비우므로 디스크가 빈 순간이 없고, 이어지는 `git reset --hard`가 전 파일을
필터를 거쳐 다시 펼친다.

4단계에서 `osk approve`는 **줄바꿈만 다른 파일을 그렇게 표시한다** — 내용이
그대로임을 보고 승인하는 것이지, 무엇이 바뀌었는지 모르는 채 승인하는 것이
아니다.

### B. 나머지 기존 클론마다 — 한 번씩

승인은 하지 않는다. A가 세운 승인본을 받고, 작업 트리를 그 기준으로 펼치기만
한다.

```bash
# 0) 데몬과 MCP 서버를 멈춘다

# 1) 미커밋 변경을 먼저 정리한다 — 다음 단계가 그것을 버린다
git status --porcelain          # 비어 있어야 한다
#    남은 것이 있으면 버릴 것이 아닌 한 먼저 커밋한다(내용은 보존된다 —
#    새 규칙이 색인에 넣을 때 LF로 정규화하고, 재전개가 그대로 되펼친다).

# 2) A의 정규화·승인본을 받는다
git pull --ff-only

# 3) **이 기기에서도** 작업 트리를 다시 펼친다 — pull은 이걸 하지 않는다
git rm --cached -r . -q
git reset --hard

# 4) 확인 — 승인할 것이 없어야 한다
osk validate                    # 전 영역 clean
```

4단계에서 pending이 남으면 그 영역은 줄바꿈이 아닌 실제 차이가 있다는 뜻이다.
평소대로 검토해 승인하거나 반려한다 — 이행의 일부가 아니다.

**승인본 blob과 원자료는 이 이행에서 변환되지 않는다.** `_ledger/approved/objects/`는
파일 이름이 곧 내용의 sha256이라, 인용 기록(`_cited/`·`_raw/`)과 `_scope_memory/`는 쓰인
바이트가 그대로 남아야 하므로 `.gitattributes`가 모두 `-text`로 못박는다. 다만 `-text`는 **변환을
멈출 뿐 이미 어긋난 것을 고르지는 못한다** — 승인 객체만 이름이라는 심판을 가지고
있어 2b단계가 그것으로 가른다. 그
줄이 없으면 CRLF를 담은 blob이 이행 중에 바뀌어 그 승인본이 통째로 해석
불능이 된다(실측). 이행 뒤 `osk validate`가 "승인본 미해석"을 보고하면 그
영역은 이 이행 **전에** 이미 그렇게 됐다는 뜻이다 — 그때는 해제 후 재지정이
회복 경로다.

## 정본 릴리스와 갱신

프레임워크(통치 문서·엔진·운용 문서)의 **정본은 정본 저장소**
<https://github.com/lpaiu-cs/osk-system> 다(Mechanism §1-2). 엔진·통치 문서의
저작은 정본에서 하고, 모든 인스턴스는 — 기초자의 것을 포함해 — 릴리스를
**갱신**으로 받아들인다. 데이터 동기화 데몬(위)과는 다른 축이다 — 데몬은
인스턴스 자신의 원격만 다루고 정본에 닿지 않는다.

**정본에서 — 판 개발 브랜치와 검증 시점** (2026-10-19 사용자 결정).

- 판(vX.Y)을 시작하면 `main`에서 `vX.Y-devel` 브랜치를 만든다(예: `v5.2-devel`). 그 판의
  PR은 모두 이 브랜치를 대상으로 하고, `main`에는 릴리스 PR(`vX.Y-devel` → `main`)만
  들어간다.
- 릴리스 PR은 병합 커밋(Create a merge commit, `gh pr merge --merge`)으로만 병합한다. 스쿼시나
  리베이스로 병합하면 커밋 해시가 달라져, 계속 쓰는 개발 브랜치와 `main`의 이력이 갈라지고
  이미 낸 커밋이 다음 릴리스 PR에 다시 나온다. GitHub의 `main` 규칙은 관리자에게도 병합 커밋만
  허용하고 직접 push를 거부한다(2026-12-22 사용자 결정).
- 개발 브랜치로 가는 커밋에는 `[skip ci]`를 붙이고, 로컬에서 바꾼 곳의 시험 모듈만
  하나씩 별도 프로세스로 돌린다.
- 릴리스 후보는 **발행 검사**(`release` workflow)를 통과해야 한다. 정식 회귀와 업그레이드 검사, [적대적
  하네스](#적대적-하네스)를 Ubuntu에서 전부 돌리고, Windows와 macOS에서는 OS에 따라 달라질 수 있는 것을 모두
  돌린다(2026-12-26 사용자 결정). 노드와 대장의 판정만 보는 수트와 `ubuntu-latest`에서만 도는 발행 단계의 시험은
  Ubuntu에서만 돈다. 그 목록이 `tests/regression/suites.py`의 `PORTABLE`이다. 새 수트가 프로세스·잠금·경로·git을
  시험하면 넣지 않는다. 한 수트에 섞여 있으면 그 시험만 세 OS에서 도는 다른 파일이 돌게 한다. 개발 기기의 로컬 정식
  회귀는 전부 돈다.
- 같은 파일은 한 번만 검사한다 — 병합하기 전에 개발 브랜치에서 검사하고, 병합한 뒤에는 그 결과로
  발행한다(2026-12-26 사용자 결정).
- 릴리스가 아닌 `main` 대상 PR은 `ci` workflow가 발행 검사와 같은 OS와 묶음으로 검사한다. 한쪽에만 있는
  조건은 다른 쪽을 통과한 뒤에야 깨지기 때문이다. README·기여 안내·GitHub 템플릿만 바뀐 PR은 건너뛴다.
  같은 PR에 새 커밋이 올라오면 이전 실행을 취소한다. 릴리스 PR에서는 돌지 않는다.
- CI는 러너 여럿에 나눠 돌고, 걸리는 시간은 가장 늦게 끝나는 잡이 정한다. 공개 저장소의 표준 러너는
  무료이므로 사용량을 줄이려고 잡을 합치지 않는다(2026-12-26 사용자 결정). 가장 늦은 잡이 10분을 넘으면
  로그의 "단위별 소요(초)"로 `tests/regression/suites.py`의 무게를 다시 재거나 묶음을 늘린다.
- 업그레이드 검사에서 새 메이저 첫 정식판은 직전 메이저의 모든 정식판에서 올린다. 마이너·패치는 해당 메이저의 첫 판과
  직전 정식판에서 올리고 두 출발판이 같으면 한 번만 돈다. 첫 판의 vault에는 직전 메이저에서 쓰던 데이터도 이어 온다.
  각 출발판은 `= Scope`와 `00_Scope` 두 형식으로 검사한다. 마이너·패치의 Windows와 macOS는 네 조합 대신 첫 판은
  `= Scope`로, 직전 판은 `00_Scope`로 한 번씩만 거친다(2026-12-26 사용자 결정). 임시 vault는 빈 폴더를 해당 형식으로
  준비한 뒤 출발판의 엔진으로 데이터를 기록한다. 출발판은 정식 태그로 찾으며 후보 자신과 이후 판은 제외한다.
  로컬에서도 `OSK_MATRIX=full`과 `OSK_MATRIX_CANDIDATE=vX.Y.Z=<후보 SHA>`로 같은 검사를 실행할 수 있다.
  병합 후 `main` push로 CI를 반복하지 않는다.
- CI의 Python은 어느 잡이든 3.11 하나다 — 지원하는 가장 낮은 판이다. 개발 기기는 3.12에서 정식
  회귀를 돌리므로, 3.12에서만 되는 문법은 CI가 잡고 3.12 자체는 개발 기기가 본다. 3.12 이상의 판을
  CI가 따로 보지는 않는다(2026-11-11 사용자 결정).

**정본에서 — 릴리스 순서** (2026-12-26 사용자 결정). 자세한 내용은 아래 항목에 있다.

1. 릴리스 전 점검을 마치고, 개발 브랜치에 `main`을 합친 뒤 선언해 push한다.
2. 발행 검사, 릴리스 PR, 필요하면 사본 시험을 한꺼번에 시작한다. 로컬 정식 회귀(Python 3.12)도 이때
   나란히 돌린다. PR을 열기 전에 먼저 돌리지 않는다.
3. 발행 검사와 사본 시험이 통과하면 PR을 병합한다. 로컬 회귀가 끝나기를 기다리지는 않지만, 그때까지 시간
   초과가 아닌 실패가 나왔으면 원인부터 확인한다. 자동 리뷰의 지적은 `reviewDecision`에 나타나지 않으므로
   PR의 리뷰 스레드를 직접 확인한다.
4. `main`에서 `release` workflow를 다시 불러 발행한다. 병합한 뒤에 로컬 회귀가 실패했으면, 아직 발행하지
   않았을 때는 멈추고 고치며 발행했을 때는 다음 패치에서 고친다.

선언부터 발행까지는 개발 브랜치에 다른 PR을 병합하지 않는다. 파일이 달라지면 검사를 처음부터 다시 한다.

발행 검사가 실패하면 로그로 원인부터 가린다. 시험이 실패했으면 다시 돌리지 않고, 개발 브랜치에서 고쳐 다시
선언한 뒤 2번부터 한다. 열어 둔 PR은 그대로 쓴다. 가끔만 실패하는 시험도 원인을 고친다. 러너나 통신 장애처럼
후보와 무관하면 개발 브랜치에서 발행 검사를 새로 부른다. 실패한 잡만 이어 돌려 통과한 실행은 `main`이 쓰지
않으므로, 그렇게 하면 병합한 뒤에 전부 다시 검사하게 된다. `main`의 발행 단계만 그런 이유로 실패했을 때는
`gh run rerun <실행 ID> --failed`로 그 잡을 다시 돌린다.

**정본에서 — 릴리스 전 점검.** 발행 노트는 workflow가 PR 목록으로 자동으로 만든다.
그래서 사용자가 읽어야 할 안내는 노트가 아니라 문서에 먼저 쓴다.

- README와 시작 안내서(영·한)의 설치 태그(인스턴스 아카이브 다운로드 URL·`osk.update --to`)를 새
  버전으로 올린다. [INSTALL-AGENT](INSTALL-AGENT.md)와 README의 설치 프롬프트는 태그를
  적지 않는다 — 에이전트가 정본의 최신 정식 태그를 찾아 인스턴스 아카이브를 내려받는다.
- 형식이나 기본 동작이 비호환으로 바뀌면 [판 올리기](UPGRADING.ko.md)에 이행 안내를 쓴다
  — 무엇이 더는 받아들여지지 않는지, 사용자가 무엇을 해야 하는지. 발행 노트는 이
  문서를 가리킨다.

**정본에서 — 릴리스 선언** (에이전트의 비대화형 실행 가능, 별도 버전 승인 없음).
`main`은 직접 push를 받지 않으므로 **릴리스 PR을 병합하기 전에 개발 브랜치에서** 선언해, 비준증빙
커밋을 그 PR에 담는다. 선언 전에 `main`을 개발 브랜치에 병합해 둔다. `main`에만 있는 변경이 남으면
병합 결과가 증빙과 달라진다.

```bash
git switch vX.Y-devel
git fetch origin
git merge origin/main
PYTHONPATH=_governance/_engine python3 -m osk.release --version vX.Y.Z --apply
```

깨끗한 작업 트리·검증기 PASS·비밀값 스캔을 전제로, 릴리스 전 파일의 내용
해시 목록인 **비준증빙**(`release.json`)을 만들어 커밋·태그한다. 전제 검사와
증빙은 모두 **그 커밋의 스냅샷**에서 수행되고, 커밋은 작업 트리를 거치지 않고
object로 만들어 **원자적 교체**로 설치된다 — 그 사이 다른 커밋이 들어오면
실패하고 아무것도 남지 않는다. 버전은 불변이다: 같은 태그의 재선언은 거부되고,
인스턴스도 같은 버전에 다른 증빙이 오면 거부한다(태그 force-move 방어).

선언은 **작업 트리를 건드리지 않는다**(외부 수정을 덮지 않기 위해서다). 그래서
선언 직후 작업 트리에는 새 `release.json`이 없다. 작업 트리를 맞추고, 선언이 만든 로컬 태그는
지운다. 공개 태그는 이 커밋이 아니라 `main`의 병합 커밋에 붙으므로, 남겨 두면 원격 태그와 어긋난다.

```bash
git checkout HEAD -- release.json
git tag -d vX.Y.Z
```

로컬 태그를 원격에 push하지 않는다. updater는 GitHub Release 화면이 아닌
git 태그를 읽으므로, 태그를 먼저 공개하면 발행 검사가 끝나기 전에 갱신 후보가 된다.
정식 릴리스는 비준증빙 커밋이 담긴 릴리스 PR을 `main`에 병합한 뒤 `release` workflow로 공개한다.
선언한 뒤 개발 브랜치나 `main`의 파일이 바뀌면 증빙이 낡는다. 병합하기 전에 위 순서로 다시 선언한다.

workflow는 GitHub가 제공하는 `GITHUB_TOKEN`을 사용하고, 검사 통과 뒤 실행되는
발행 job에만 **Contents: write**를 부여한다. 별도 App·변수·secret 등록은 필요 없다.
발행 직전 원격 `main`의 SHA와 발행할 커밋의 SHA를 비교한다. 다르거나 조회에
실패하면 태그·Release를 만들지 않는다. 이 경우 새 후보로 다시 한다.
기본 토큰은 Workflows 쓰기 권한이 없으므로, 후보와 기본 브랜치의 workflow가
다른 상태까지 발행하지 않는다
([GitHub 발행 API](https://docs.github.com/en/rest/releases/releases#create-a-release)).

**정본에서 — 발행 검사와 발행.** 비준증빙 커밋을 개발 브랜치로 보내고, 발행 검사와 릴리스 PR을
함께 시작한다:

```bash
git push origin vX.Y-devel
gh workflow run release.yml --ref vX.Y-devel -f version=vX.Y.Z
gh pr create --base main --head vX.Y-devel
```

`main`이 아닌 브랜치에서 부르면 부를 때마다 전부 검사하고 발행하지 않는다. 버전을 잘못 적었거나 증빙이 낡았으면
시험을 돌리기 전에 멈춘다. 고친 후보로 다시 부르면 그 브랜치에서 돌던 같은 버전의 검사는 취소된다.

통과하면 그 실행이 검사한 커밋만 병합 커밋으로 병합한다. 그사이 PR에 다른 커밋이 올라왔으면 `gh`가 거부한다.
병합된 `main`의 파일이 선언한 커밋과 같은지 확인하고 `main`에서 다시 부른다. `git diff`가 차이를 내면
발행하지 않는다:

```bash
gh pr merge <PR 번호> --merge --match-head-commit <검사를 통과한 커밋 SHA>
git fetch origin
git diff --exit-code vX.Y-devel origin/main
gh workflow run release.yml --ref main -f version=vX.Y.Z
```

`main`의 실행은 파일이 완전히 같은 커밋(git 트리가 같은 커밋)을 통과시킨 `release` 실행을 찾고, 있으면
시험을 다시 돌리지 않고 발행한다. 한 번에 통과한 실행만 쓴다. 다시 돌려 통과했으면 가끔 나는 결함일 수
있으므로 한 번 더 검사한다. 그 실행 뒤에 새 정식판이 나왔으면 업그레이드 검사의 출발판이 달라지므로 역시
다시 검사한다. 찾지 못했거나 조회에 실패해도 전부 검사한 뒤 발행한다. 어느 쪽이든 발행하는 커밋의 파일은
검사를 통과한 파일과 같다.

업그레이드 행렬을 실행할 이력이 없으면 실패다. 필수 검사를 통과한 뒤에만 그 `main` 커밋에
원격 태그와 정식 GitHub Release를 함께 만든다. 실행 중 `main`이 움직여도 대상을
바꾸지 않고 발행을 중단한다. `vX.Y.Z` 정식 형식을 그대로 쓰며 별도 RC 판본은 만들지 않는다.
실패한 발행을 재시도할 때는 `main`의 같은 병합 커밋에서 실행한다.

발행이 끝나면 개발 브랜치에 `main`의 병합 커밋을 합친다. 다음 판도 같은 브랜치에서 이어갈 수 있다:

```bash
git pull --ff-only origin vX.Y-devel
git merge origin/main
git push origin vX.Y-devel
```

**정본에서 — 사본 시험.** 릴리스 PR을 병합하기 전에 후보를 실제 인스턴스의 사본에 적용해 데이터 보존과
재시작 후 재검토 기준선을 확인한다. 원본 인스턴스의 갱신 승인은 아래 절차로 따로 받는다.

시험 코드·CI·문서·비준증빙만 바뀐 후보에는 다시 하지 않는다(2026-12-26 사용자 결정). 사본 시험을 통과한
커밋을 릴리스 PR에 적어 두고, 고친 후보를 그 커밋과 견준다. 첫 후보는 사본 시험을 통과한 직전 릴리스와
견준다. 아래 명령이 성공하고 파일을 하나도 내지 않을 때만 생략한다:

```bash
git diff --name-only <통과한 커밋> HEAD -- . ':(exclude)_governance/_engine/tests' ':(exclude).github' ':(exclude)public-docs' ':(exclude)benchmarks' ':(exclude)release.json' ':(exclude,glob)*.md'
```

사본의 엔진은 복사해 온 대화 커서를 그대로는 보지 못한다(#242). 커서는 git 디렉터리에
두는 기기 로컬 상태이고, vault의 절대 경로를 열쇠로 쓴다. 파일 이름(`conversation_state.state_path`,
v5까지는 `integration.state_path`)과
내용의 `root`가 모두 그 경로다. 갱신만 적용하면 사본의 `growth status`는
`integration.conversations` 0을 보이고, 재검토 기준선은 확인되지 않는다. 다른 경로에서 연
vault도 같은 이유로 기존 커서를 보지 못한다. 기준선은 다음 순서로 확인한다.

1. 사본의 git 디렉터리에 복사된 커서(`osk-integration-<원본 경로 열쇠>-*.json`)와 성장
   로그(`*.growth.log`)를 사본 경로의 열쇠로 옮긴다. 내용의 `root`를 사본 경로로 고치고,
   이름을 사본의 엔진이 내는 `state_path`의 값으로 바꾼다. 원본 인스턴스의
   파일은 건드리지 않는다.
2. 옛 엔진으로 모든 커서를 강제 포착한다(커서마다 `conversation_capture.capture`, v5까지는
   `integration.capture`).
3. 사본에 갱신을 적용한다.
4. 새 엔진으로 다시 모든 커서를 강제 포착한다.
5. 커서마다 오류, 포착·상속 라운드, 검토 대기를 견준다. 달라진 커서는 원인을 확인한 뒤에
   병합한다.

증류 작업 파일(`distillation._job_path`)은 기록된 `key`로 이름이 다시 나오지 않아 옮기지
못한다. 포착은 이 파일을 읽지 않으므로 이 비교에는 영향이 없다.

**인스턴스에서 — 갱신** (메이저 판을 올릴 때는 먼저 [판 올리기](UPGRADING.ko.md)를 읽는다).

사용자가 지시한 최종 버전에 대해 전 경로를 검사한다. 메이저를 건너면 업데이터가 내부적으로 각 메이저의 첫 정식판을 거친다.
예를 들어 `v6.1.4`에서 `v7.2.3`을 승인하면 `v7.0.0`을 먼저 적용하고 그 엔진으로 `v7.2.3`까지 마친다.
같은 메이저 안에서는 목적 버전으로 바로 간다. 오프라인 갱신에는 최종판과 경유판 모두 정식 태그의
전체 파일이 필요하다. 각 판의 `release.json`과 거기에 적힌 파일의 경로·내용을 그대로 보존한다.
최종 꾸러미 옆에 경유판 디렉터리(`v7.0.0/`)나 `v7.0.0.tar.gz`를 함께 둔다.
`osk-system-v7.0.0.tar.gz`는 정본 전용 파일을 뺀 신규 설치용이므로 갱신에 쓸 수 없다.
구 업데이터로 메이저를 건널 때는 경유 기능이 있는 정식판 체크아웃의
엔진을 사용하고 `OSK_VAULT_ROOT`를 기존 인스턴스로 지정한다.
계획을 보여줄 때는 현재 실행 중인 엔진이 임시 사본에서 전체 변경을 계산한다. 실제 경유판 엔진은
승인 후에 실행하며, 그 엔진이 계산한 변경이 승인한 계획과 다르면 현재 설치된 판을 알리고 멈춘다.

사용자가 **“최신으로 업데이트해 줘”**라고만 하면 `--apply` 없이 계획부터 본다.
최종 판본과 각 경유판의 변경 사항, 통치 구획(`_governance`)의 변경과 충돌을 설명한다.
사용자가 검토한 판본을 적용하라고 지시한 뒤에만 둘째 명령의 `vX.Y.Z`를 그 판본으로 바꿔 실행한다.

```bash
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.update                         # 계획만 보기
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.update --to vX.Y.Z --apply    # 검토한 판본 적용
```

`osk.cli`를 거쳐도 같다 — `... -m osk.cli update --to vX.Y.Z --apply`. 위임 명령은 인자를
해석하지 않고 그대로 넘긴다(`--help`도 위임 대상의 사용법이 나온다).
에이전트가 미리 본 계획을 적용할 때는 `osk.update --help`에 `--review-id`가 있으면
둘째 명령에 그 보고의 `review_id`를 `--review-id <ID>`로 덧붙인다. 이 옵션은 `--to`와
`--apply`가 모두 필요하다. ID가 다르면 두 적용 옵션(`--apply`, `--review-id`)을 빼고
새 계획을 보여 준 뒤 다시 지시를 기다린다.

**한 번에 적용할 수 있는 경우.** 사용자가 검토하고 지정한 정본 HTTPS 정식판을
`--to`로 명시하고 검토할 예외가 없어야 한다. 기존 승인본이 깨끗하거나 지정 이력이 없는
경우에만 가능하다. 모든 경유판에서 적용 뒤 통치 구획 전체가 증빙과 같은지 확인한다.

**별도 확인이 필요한 경우.** `--to`를 생략한 `--apply`는 설정에 `pin`이 있어도
검토를 요청하고 멈춘다. 정본에서 판본을 생략한 경우 보고의 `approval_reasons`에
`version_not_specified`가 표시된다. 다른 Git 저장소와 오프라인 묶음, 최초 편입, 하향 갱신, 기존 로컬
변경이나 명시 해제, 충돌·증빙 밖 파일도 별도로 검토한다. 손상된 대장, 판정할 수 없는
승인본, 엔진 로컬 수정, 사본을 잃을 위험은 먼저 해소한다.

종료코드 2와 `approval_required: true`를 받으면 **멈추고** 변경 사항과 주의할 점을
설명한다. 사용자가 명시적으로 재승인한 뒤 보고 시점부터 1시간 안에 같은 명령을 한 번만
반복한다. v6.3.0에서 새 판으로 올라오는 첫 갱신은 기존 엔진이 수행하므로 이 확인이 여전히 필요하다.

적용 단계가 이 vault의 동기화 데몬을 멈추고, 끝나면(실패해도) 다시
띄운다. 데몬은 `sync_daemon.py`를 절대 경로로 실행 중인 프로세스로 찾고, 작업 트리
변경 잠금을 쥔 채 끝내므로 변경 도중에 끊기지 않는다. 재기동은 Windows에서는
그 데몬을 띄우는 예약 작업을 실행하고, launchd(`KeepAlive`)·systemd
(`Restart=always`)에서는 서비스 관리자가 스스로 다시 띄운다. 결과는 보고의
`daemon`(`stopped`·`restarted`)에 남는다. 다시 띄우지 못했으면 `note`대로 직접
띄운다. 잠금은 잡혀 있는데 데몬 프로세스를 찾지 못하면 추측으로 끝내지 않고 중단한다.
예외 확인은 1시간 동안 그 출처와 릴리스 증빙과 정확한 로컬 변경집합에만 유효하며 재시도에서
소비된다. 대상 변경·만료·실패 후에는 다시 확인한다. 이 표식은 사용자 발화의
인증 수단이 아니라 선의의 에이전트가 한 번 멈추도록 하는 확인 지점이다.

**가상환경.** 이 기능이 있는 갱신기로 새 엔진을 적용할 때 의존성 파일의 해시와 필수 모듈을
확인한다. 변경 또는 누락이 있으면 `~/.osk/envs/` 아래에 별도 환경을 만들고 검증한
`requirements.txt`·`constraints.txt`를 사용한다. 패키지 설치와 `pip check`, 필수 모듈 불러오기,
서버 기동 검사가 모두 성공한 뒤에만 기기별 `.osk/active-env.json`을 바꾼다. 기존 `.venv`의
등록 경로는 유지한다. 적용 실패 시 선택 기록도 함께 복원한다. 이전 환경은 지우지 않는다.
구판 갱신기로 올라왔거나 다른 기기에서 파일만 받아온 경우 설치한 판의 `scripts/setup.py`로
환경을 확인한다. 설치 옵션을 적용하면 앱 등록도 바뀔 수 있으므로 대상 앱을 명시한다.

**한글 Windows(CP949)에서의 의존성 설치.** 새 엔진으로 전환하기 전에 기존 갱신기가
새 판의 `requirements.txt`와 `constraints.txt`를 pip에 넘긴다. pip 24.2는 인코딩 선언이
없으면 한글 주석을 CP949로 읽다가 실패할 수 있어 두 파일 모두 첫 줄에 UTF-8을 명시한다.
새 갱신기는 환경을 만들 때 Python의 격리 모드(`-I`)를 유지한다. 이 모드에서는
`PYTHONUTF8` 환경 변수가 무시되므로 `-X utf8`으로 UTF-8 모드를 켠다.

**갱신 후 MCP 연결.** 최종 적용 보고의 `worker_reload`를 확인한다.

- `not_needed`면 그대로 사용한다. `pending`이면 기존 연결에서 다음 MCP 요청을 받을 때
  워커를 교체한다. `overview`로 `worker_generation` 증가와 `worker_reload: reloaded`,
  `engine_stale: false`를 확인한다.
- 워커 교체를 지원하지 않는 구판에서 처음 올라오거나 프록시 호환 문제로
  `restart_required: true`가 표시되면 연결된 앱마다 OSK MCP 서버를 한 번 다시 연결한다.
  새 연결의 첫 워커는 `ready`다. `dependency_update_failed`면 환경 문제를 해결하고
  갱신을 마친 뒤 다시 연결한다.
- `notifications/tools/list_changed`를 보내도 앱이 새 도구 목록을 읽었는지는 알 수 없다.
  `schema_not_refreshed`면 요청은 실행되지 않았다. `tools/list`로 목록을 다시 받거나
  앱을 재연결한 뒤 바뀐 인자와 기본값을 확인하고 새로 요청한다.
  `worker_lost`면 쓰기 결과가 불확실하므로 자동 재시도하지 말고 보관함부터 확인한다.

적용한 실행은 보고에 `health`를 싣는다. 적용 직전과 직후에 `osk doctor --health`를
**그때 이 vault에 설치된 판의 엔진으로** 따로 띄워 받아 견준 것이다(`osk.update_health`).
갱신을 돌리는 엔진이 다른 자리(검토한 체크아웃)에 있어도 재는 것은 이 vault의
`_governance/_engine`이다 — 갱신이 바꾸는 것이 그 엔진이기 때문이다.
갱신은 노트를 바꾸지 않으므로 앞뒤의 차이는 새 판의 검사가 만든 것이다. 위반은 검사의
등록부 이름 아래 싣는다 — `doctor --vault`가 보이는 이름에서 노드·행의 수를 뺀 것이다.

- `introduced` — 뒤에만 있는 위반. 새 판의 검사가 새로 잡았다. 검사마다 건수와 앞의 세 건을 싣는다.
- `preexisting` — 앞뒤에 다 있는 위반. 갱신 전부터 있던 것이고 이번 갱신 때문이 아니다.
- `resolved` — 앞에만 있던 위반의 수.
- `migrations` — 새 판에서 남은 이행과 그 대상의 수. `doctor --migrate`가 옮긴다.
- `migrations_unread` — 대상을 세지 못한 이행과 그 까닭. 있을 때만 싣는다.
- `repairs` — 관측 절에서 `doctor --repair`가 기계로 고칠 것(`mechanical`)과 그 뒤에도 남는 위반
  (`unsourced`)의 수. 고칠 것이나 남는 것이 있을 때만 싣는다.
- `instruction` — 위 결과로 에이전트가 할 일.

앞뒤가 같은 노트를 같은 조건으로 봤다고 말할 수 없으면 가르지 않는다. 뒤를 못 쟀으면 `error`만 싣는다.
앞을 못 쟀거나(재는 기능이 없던 판에서 올라온 경우, vault에 설치된 엔진이 없던 경우) 두 점검 사이에
노트나 기록이 바뀌었으면, 까닭을 `before.error`에 적고 지금의 위반을 `unsplit`으로 싣는다. 바뀌었는지는
세 공간 아래 `.md`, 인용 기록(`_cited`·`_raw` 아래), 검증기 활성화 기록, 외부 루트의 선언과 이 기기의 위치,
그리고 노트의 관측 좌표가 가리키는 파일(vault의 원자료와 외부 루트의 파일 — 좌표의 해석이 그 파일의 존재와
제목을 읽는다)의 자리·크기·수정 시각을 두 점검의 앞뒤에서 재어 본다 — 갱신은 거기에 쓰지 않는다.
그 가운데 읽히지 않는 것이 있으면(깨진 `.osk/roots.json` 등) 같다고 말할 수 없으므로 가르지 않는다 — 갱신은 그대로 적용한다.
점검은 갱신을 막지 않는다 — 받지 못해도 적용은 그대로다. 계획만 내는 실행과 설치 도구가 부르는
적용은 재지 않는다. 검증 두 번과 이행 계획 한 번이 더 드므로 노드 2천6백 개인 vault에서 적용이
30~40초 길어진다.

앞뒤를 모두 측정해 이상이 없을 때만 두 점검이 깨끗하다고 알린다. 앞에서만 발견된 위반은
`resolved`로 구분한다. 설치된 판본이 실제로 바뀐 최종 적용이 성공하면
`post_update.offer_usage_check`와 `question`을 싣는다. 에이전트가 한 번 묻고 사용자가 원하면
`doctor --json`과 `doctor --vault --json`으로 자동 기록과 검토 적체를 확인한다. 갱신 명령은 입력을
기다리지 않으며, 이 점검으로 대화 검토나 수리·이행을 시작하지 않는다.

v3.20.x의 updater에는 이 관문이 없다. 최초 전환 때는 **검토한 v3.21.1 이상
체크아웃의 엔진**을 `PYTHONPATH`로 지정하고 `OSK_VAULT_ROOT`는 실제 인스턴스로
지정해 `-m osk.update --to v3.21.1 --apply`를 실행한다. 인스턴스에 코드를 먼저
복사하거나 이미 실행 중인 MCP를 중단할 필요는 없다. 데몬도 적용 단계가 멈추고
다시 띄운다.

- 출처는 둘이다: `git`(기본 — 정본을 태그로 얕게 받는다. `--to vX.Y.Z`로
  버전 고정) · `bundle`(`--from <경로>` — 디렉터리·tar 오프라인 반입).
  로컬 설정은 `.osk/config.json`의 `{"upstream": {"source", "url", "pin"}}`.
- 릴리스는 **비준증빙과 전수 대조**한 뒤에만 적용된다 — 증빙 파일의 누락·해시
  불일치·증빙 부재는 중단이고, 증빙 밖의 미추적 파일은 적용하지 않는다(막지도
  않는다). 적용은 오직 증빙이 모는 파일만 하고 하나하나를 해시로 검증한다.
- 적용 범위는 릴리스 안의 발행 매니페스트가 정하고(별도 갱신 매니페스트
  없음), **인스턴스 소유 바닥**(`00_` 및 기존 호환 Space·`_ledger/`·`_cited/`·`_raw/`·`_sources/`·
  `.osk/`)에는 릴리스 파일을 배포하지 않는다.
- 로컬 수정이 있는 문서는 덮지 않고 `<이름>.upstream-<버전>` 사본을 옆에
  둔다(병합은 수동). **엔진 파일의 로컬 수정은 갱신 전체를 중단한다** —
  엔진을 고치는 자리는 정본이다. 기존 인스턴스의 최초 편입은 `--adopt`.
- `--adopt`는 방향이 반대다 — "현재 릴리스를 기준선 삼는다"는 뜻이므로 로컬
  수정을 **덮는다.** 대신 덮기 전 내용을 `<이름>.local-<버전>`으로 남기고,
  보고의 `adopted`에 그 경로들을 따로 싣는다. 성공하면 pre-image는 지워지므로
  (`update_txn.txn_clear`) 그 사이드카가 유일한 회수 경로다 — 편입 뒤 `adopted`를 보고
  필요한 것을 되살린 다음 사이드카를 지운다. 같은 이름의 사이드카가 이미 있고
  내용이 다르면 **편입을 시작하지 않는다** — 그 사이드카를 쓰지 못한 채 원본을
  덮으면 지금 파일의 수정이 어디에도 남지 않기 때문이다. 그 파일을 확인해
  필요한 것을 챙긴 뒤 옮기거나 지우고 다시 실행한다.
- 보호 중인 통치 구획은 적용 전 보고의 `governance`에 기존 로컬 차이까지
  포함한다. 확인한 작업본이 그대로 적용되면 같은 트랜잭션에서 **수용 기록**을
  남기므로 별도의 적용 후 `approve _governance`는 필요 없다. stale은 먼저
  해소해야 한다. 다른 보호영역의 승인 절차와 최초 보호 지정은 그대로다.
- 통치 구획에 지정 이력이 없으면(새 설치·지정 전의 기존 설치) 확인한 적용이
  같은 트랜잭션에서 그 구획을 **보호영역으로 지정한다** — 적용 뒤 구획이 비준증빙의
  내용과 정확히 같을 때만이고, 보고의 `governance.protect`가 `establish`, 결과의
  `governance_protected`가 `established`다. 로컬 차이(고친 통치 문서·충돌 사이드카·
  증빙 밖 파일)가 있으면 `withheld`로 지정하지 않고 그 경로를 `governance.unattested`에
  싣는다 — 검토한 뒤 `osk protect _governance`로 직접 지정한다. 사용자가 해제한
  구획은 다시 지정하지 않는다(`released`). 미보호 통치 구획은 `status`의 `warnings`와
  `validate`의 `warnings.governance_unprotected`로 알린다(FAIL이 아니다). 이
  지정을 모르는 이전 엔진이 갱신을 수행한 설치는 MCP 서버 재시작 뒤 **같은 태그로**
  `osk.update --to <태그> --apply`를 한 번 더 적용하면 파일은 그대로 두고
  지정만 기록된다. 동기화하는 기기 중 **한 기기에서만** 한다 — 동기화 전에 두
  기기가 각각 지정하면 비교 불능 분기(stale)가 되어 사용자 봉합이 필요하다.
- 새 배포판은 `00_Scope`·`00_Domain`·`00_Person`을 쓴다. 기존 vault는 대장·승인본·
  원료 좌표가 가리키는 물리 이름을 유지한다. [경로 호환 규칙](space-layout-migration.md)을 따른다.
- 갱신 이력은 `_ledger/update.jsonl`(운영 저널)에 남는다. 이 기기의 데몬은 갱신이 다시 띄운다.
- **갱신은 인스턴스당 한 번이다.** 한 인스턴스를 여러 기기에서 쓰더라도
  `osk.update`는 정본→인스턴스 경계를 넘을 때만 돌린다 — 프레임워크 파일도,
  현재 판본을 정하는 갱신 저널도 인스턴스 자신의 저장소가 추적하므로, 나머지
  기기는 **평소의 동기화(pull)만으로 같은 판본이 된다**. 판본 판정이 로컬
  상태 파일이 아니라 union 병합되는 저널의 인과 극대이기 때문이다. 다른 기기에서는
  가상환경과 MCP 연결을 점검한다. 의존성이 바뀌었으면 해당 기기에서만 기존 앱·기능
  옵션으로 설치 도구를 실행한다.
- **수신 기기의 동기화 데몬.** 자동 교체 기능이 없는 구판이 실행 중이면 한 번 다시
  띄운다. 이후 상주 데몬은 주기 사이에 갱신 저널과 통치 구획 승인본을 확인하고
  새 엔진으로 워커를 교체한다. 확인이나 기동에 실패하면 동기화를 보류하고 다음
  주기에 재시도한다. 사유는 `doctor`와 [동기화 상태 기록](#동기화-데몬)에서 확인한다.
  코드와 승인 기록이 같은 보관함으로 전달되므로 모든 쓰기 권한자를 신뢰할 수 있어야 한다.
- 적용은 **크래시-안전 트랜잭션**이다. 갱신이 도중에 죽으면 다음 `--apply`가
  자동 복구한다. 엔진이 반쯤 교체돼 `osk.update` 자체가 안 돌면 엔진과 독립된
  복구 부트스트랩을 쓴다(표준 라이브러리만 사용):

```bash
python3 _governance/_engine/scripts/recover.py --apply
```

  기본은 보고다. 커밋된 트랜잭션은 파일을 두고 표식만 정리하고(roll-forward),
  미커밋이면 pre-image로 되돌린다(rollback). 백업이 없거나 손상되면 아무것도
  지우지 않고 중단한다. 복구가 끝나기 전에는 동기화 데몬도 tick을 거부한다.

**vault 점검 알림** (`osk.health_check`). 세션 시작은 이 기기에 남긴 결과만 읽는다. 문제가 없으면
알림이 없다. 점검은 노트와 대화 내용을 바꾸지 않는다.

- **시점.** 지난 점검에서 하루가 지나면 다음 훅의 분리 작업(`response_growth.after_hook`)이
  `doctor --health full`로 검증과 남은 이행을 재고 사용 상태를 모은다. 실패한 시각과 직전 결과는
  보존하고 한 시간 뒤부터 재시도한다. `doctor --json`의 `measurement.state`는 미측정(`unmeasured`),
  측정 중(`running`), 최신(`current`), 하루 경과(`stale`), 실패(`failed`)를 구분한다.
- **대화.** `doctor --vault --json`은 즉시 다시 재고 `usage`를 돌려준다. `growth.apps`에는 이 기기에
  남아 있는 대화를 앱별로 모아 입력 수, 포착한 턴, 지금 검토할 수 있는 턴, 기록된 검토 결정,
  선별 결과와 실제 생성·갱신을 따로 센다. 같은 저장 확인 키는 앱마다 한 번 센다. 남길 내용이 없다는
  결정도 검토에 포함한다. 알리는 것은 사용자가 풀어야 하는 포착 차단(없어진 저장 위치, 빠진 의존성,
  하나로 정하지 못한 원본)과 원본 파일이 4주 이상 바뀌지 않은 검토 대화다. 엔진이 다시 시도하거나 스스로 닫는
  포착 차단, 미검토 턴이 남은 반복 실패(2회 이상), 일주일 이상 바뀌지 않은 검토 대화는 `doctor --vault`에만
  보인다. 정기 실행은 오래된 대화를 4주에 나눠 처리한다. 관측 기록이 없거나 읽지 못한 경우에는 건수를 추정하지 않는다.
  앱별 사용량에서 제외한 자동 실행이라도 이전 엔진이 저장한 검토 가능 턴은 대기열에 남는다.
  이 턴 수는 `growth.legacy_eligible_turns`에 따로 표시한다.
- **백업과 환경.** 로컬 커밋, 원격 설정, 마지막으로 기록된 전송 성공과 실패가 지속된 시점을 구분한다.
  최신 외부 사본의 존재는 확인할 수 없다. 원격 `origin`과 자동 커밋이 모두 없고 같은 커밋에서
  미커밋 변경이 하루 이상 간격으로 관측되면 주의를 알린다. 설치 환경의 누락 모듈, 갱신 때 남긴
  `.upstream-<판본>`·`.local-<판본>` 파일, 남은 이행과 읽지 못한 이행 계획도 표시한다.
- **기록.** Git 디렉터리의 `osk-health-<키>.json`은 작업 트리마다 따로 두고 동기화하지 않는다.
  대화 본문은 넣지 않는다. 잠금 안에서 점검 시작 시각을 비교해 더 늦게 시작한 점검의 결과를 보존한다.
  손상된 점검 기록은 다음 측정에서 대체한다.
- **전달.** 문제가 있으면 세션 시작과 일반 `overview`의 `health`에 알린다. `verdict`는 검증기 판정이며
  측정 상태(`measurement`)와 사용 경고(`alerts`)를 함께 본다. 포착 차단과 의존성 누락은 먼저 알린다.
  사용자에게는 새 종류의 문제가 생기거나, 검증 실패·로그인이 필요한 공급자·빠진 의존성이 늘었을 때만 알린다.
  대기 건수가 달라졌거나 문제가 줄어든 것은 알리지 않는다. 풀린 문제가 다시 생기면 새 문제로 본다.
  훅은 `systemMessage` 출력과 버퍼 비우기가 성공한 뒤에만 전달을 기록한다. 화면이 없거나 번역이 필요하면
  에이전트가 사용자에게 알린 뒤 안내된 `doctor --told <표>`를 실행한다. 그 사이 결과가 바뀌면 새 알림은 그대로 남는다.

**새 릴리스 알림** (`osk.update_check`). 인스턴스는 정본의 새 정식 릴리스를 스스로
알아차려 알린다. 적용은 사용자가 검토한 판본을 지정해 지시할 때 진행한다.

- **확인.** 정본에 태그 목록만 묻는다(`git ls-remote` — vault의 내용은 보내지 않는다).
  출처는 갱신과 같은 `.osk/config.json`의 upstream이다. 세션 시작 훅과 MCP `overview`가
  지난 확인이 하루(실패했으면 한 시간)보다 오래됐을 때 분리 프로세스로 띄우고 기다리지
  않는다 — 그 결과는 다음 세션부터 보인다. 분리 프로세스는 자격 증명을 묻지 않고
  콘솔 창을 띄우지 않는다. 결과는 기기 로컬(Git 디렉터리의 `osk-release-check.json`)이며
  동기화되지 않는다. 지금 확인하려면 `osk.update --check`를 쓴다 — 받지도 적용하지도
  않고, 다른 선택지와 함께 쓰지 않는다.
- **비교.** 판본은 갱신 저널(`current`)에서 매번 다시 읽는다. 다른 기기가 갱신하고 그
  저널이 동기화로 들어오면 확인을 다시 하지 않아도 알림이 사라진다.
- **알림.** 새 릴리스가 있으면 에이전트가 받았다고 기록할 때까지 세션 시작마다 알린다.
  Claude Code·Codex에서 표시 언어가 영어면 시작 훅이 사용자 화면에 직접 표시한다.
  언어 미정, 한국어 또는 Kiro·OpenCode·Antigravity에서는 에이전트가 사용자에게 전한다.
  에이전트용 문맥에는 갱신 명령과 받음 기록 명령을 싣는다. 출처가 GitHub 저장소이면
  릴리스 노트 주소도 포함한다. 입력 훅은 싣지 않는다. `overview`는 새 릴리스가 있는 동안
  `update` 필드(`latest`·`current`·`how`, GitHub 출처면 `notes`)를 싣고, 받음 기록이 없으면
  `notify`를, 있으면 `acked`를 더한다 — 훅이 없는 MCP 클라이언트도 이 길로 안다. 정기
  실행과 fork의 `overview`는 사용자에게 닿지 않으므로 `notify`를 싣지 않는다. `status`는
  언제나 `update`에 판본과 마지막 확인을, 새 릴리스가 있으면 `acked`를 싣는다.
- **받음 기록.** 에이전트는 알림을 받으면(전달을 맡았을 때는 사용자에게 전한
  뒤) 스스로 `osk.update --ack <새 판>`을 실행한다 — 사용자의 확인을 묻지 않는다. 지금 알리는
  판이 아니면 거부하고, 다른 선택지와 함께 쓰지 않는다. 기록은 이 기기(Git 디렉터리의
  `osk-release-ack.json`)와 동기화 대장 `_ledger/release.jsonl` 두 곳에 남아, 한 기기에서
  받으면 동기화로 다른 기기의 알림도 멈춘다. 대장에 못 적으면 이 기기의 알림만 멈추고
  종료코드 1과 `synced: false`로 알린다. 받음은 그 판까지만 덮는다 — 더 새 판이 나오면 다시
  알린다. 기록은 갱신이 아니다.
- **적용.** 알림이나 받음 기록만으로는 적용하지 않는다. 사용자가 판본을 정하지 않았으면
  위의 미리 보기로 변경 사항과 판본을 설명하고 그 판본의 적용 지시를 기다린다.
- **끄기.** `.osk/config.json`에 `"update_check": false`를 두거나 환경에
  `OSK_UPDATE_CHECK=0`을 둔다(회귀 수트가 이 값을 쓴다). 판본을 고정했거나(`pin`)
  출처가 `bundle`이면 확인하지도 알리지도 않는다. 갱신 저널에서 판본을 정할 수 없는
  설치(기준선 미기록·갈라진 저널)도 비교할 것이 없어 하지 않는다 — `status`의
  `update.auto_off`가 이유를 보인다.

## 적대적 하네스

회귀 수트가 **알려진** 결함을 고정한다면, 이 하네스는 아직 모르는 결함을
찾는다 — 갱신 프로세스를 실제로 강제 종료하고(POSIX는 SIGKILL, Windows는
TerminateProcess), 악의 릴리스와 동시 데몬을 조합해 돌린 뒤 불변식을 검사한다.
갱신은 사용자의 흐름대로 부른다 — 첫 호출의 계획을 받고, 같은 호출을 다시 해 적용한다.
임시 폴더의 저장소만 쓴다.

```bash
.venv/bin/python _governance/_engine/tests/test_adversarial.py --trials 3 --seed 7
```

정본의 두 판과 첫 편입은 한 번만 만들고, 시행마다 그 인스턴스를 복사해 쓴다. 크래시는 죽이는 시점 셋(파일을
바꾸는 중, 저널에 적는 중, 확정한 직후)을 차례로 고르고, 복구하기 전에 데몬을 돌려 본다. 기본값인 3회면 모두 한
번씩 거친다. 더 돌리면 다음 셋은 데몬 없이 복구한다. 악의 릴리스는 한 번이고 여섯 공격을 함께 담는다.

시행마다 제 위험 구간을 때려야 통과한다. 크래시는 정한 시점에 죽은 상태가 남고 그에 맞는 방향으로
복구돼야 하며, 데몬은 거부하고, 악의 릴리스에서는 여섯 공격만 모두 막혀야 한다. 죽일 시점을 놓치면
그 시행만 새로 하고, 거듭 놓치면 실패다. 첫 편입이나 재승인한 적용이 되지 않은 시행도 실패다.
보고 끝의 **커버리지** 줄은 구간마다 때린 횟수와 시점을 놓친 횟수(`kill_missed`)다.

로컬 정식 회귀에는 들어 있지 않다. 발행 검사와 `main` 대상 PR의 CI는 seed(`OSK_ADVERSARIAL_SEED`)를 주어 OS마다
회귀와 함께 돌린다. seed는 실행마다 다르다. CI에서 실패하면 보고에 적힌 seed로 이 기기에서 다시 돌려 원인을
찾는다.

신규 설치는 버전 0에서의 첫 갱신이다 — 빈 디렉터리에서 `--apply --adopt`로
시작하거나, 정본을 clone한 뒤 자기 원격으로 갈아탄다.

## 배경 기록

참조 주소·원료 표시·변경 Scope의 지속 정돈은 [참조와 군집 조직의 지속 검토](GROWTH-INTEGRITY.md)를 따른다.

구 데몬(검색 서빙 + 동기화 혼성)과 DuckDB 색인은 v2에서 폐기됐다. 그 판단과 경위는
결정 노드에 있다 — `00_Person/Decisions/2026-07-02-lavalink-swap-lock-and-daemon-demotion.md`.
