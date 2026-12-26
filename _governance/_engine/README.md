# _engine — osk-system 엔진 (v2 체제 네이티브)

구체제 엔진은 삭제됨(git 이력이 보존). 동기화는 `sync_daemon.py`(얇은 재작성,
`vault_sync.py` 재사용)가 담당하며 검색·색인은 서빙하지 않는다.

## 조문 → 모듈 매핑

| 모듈 | 구현 조문 |
|---|---|
| `osk/core.py` | Mechanism §1~§3 공통 — 루트·시각·id·rid·대장 append 규율 |
| `osk/contract.py` | 시행령 §1·Mechanism §2 — 노드 계약 파싱·검증(2술어·순서·형식·정합) |
| `osk/placement.py`·`graph.py`·`topology.py` | Mechanism §1·헌법 8조·4조 5항·11조 2항 — 배치(`placement`), 색인과 id 해석(`graph`), 참조 위상·중심성(`topology`) |
| `osk/approvals.py`·`region_tree.py`·`approval_acts.py` | 헌법 10조·시행령 §6·Mechanism §3 — 보호영역: 승인 기록부와 그 판정(`approvals`), 영역의 tree와 승인본 보관(`region_tree`), 사용자 전속인 지정·승인·반려·해제의 발의(`approval_acts`) |
| `osk/signatures.py` | 헌법 14조 6항 — 구체제 서명 기록부(사료 판독) + id·사건 헤더 헬퍼 |
| `osk/authority.py` | 헌법 7조·시행령 §5·Mechanism §7 — 위임 전수·승인본 반영·3값·fail-closed |
| `osk/secrets.py` | 시행령 §2 3항·Mechanism §9 — 비밀값 필터 + fixture |
| `osk/search.py`·`search_vectors.py` | 헌법 11조 3~4항·시행령 §7 4항·Mechanism §8 8항 — 작업/열람 검색(최신성·중심성·locality 노출 순위)·로컬 의미 벡터 RRF 결합(`search_vectors`)·summary 확장 |
| `osk/validate.py` | 시행령 §11 — 검증기 수트(보고 전용 + 자동 활성화 규칙) |
| `osk/cli.py` | 사용자 명령 — protect·unprotect·approve·revert는 대화형 확인 강제(사용자 전속) |
| `osk/cli_parser.py` | 명령의 문법 — 무엇을 칠 수 있는지. 검증기가 운용 안내문의 CLI 표를 이것과 대조한다 |
| `osk/write.py` | Mechanism §6-2 3항 — 노드 쓰기의 단일 통로: 생성·갱신·충돌 후보 기록 |
| `osk/nodefile.py` | 시행령 §1·Mechanism §6-2 3항 — 노드 파일의 해석(이름 → 파일)과 직렬화, 디스크 쓰기의 한 자리 |
| `osk/cluster_gate.py` | Mechanism §6-2 3항 — 군집의 자리 규칙(통치 구획)과 신설 관문 |
| `osk/node_checks.py` | 시행령 §1·헌법 8조·Mechanism §6-2 4항 — 쓰기 전 검사(엣지·참조 위상·CAS)와 되먹임 |
| `osk/node_moves.py`·`hub_wiring.py` | Mechanism §6-2 3항·시행령 §3 — 노드·하위 군집의 이동과 개명(`rename_node`·`move_cluster`), 요청받은 노드의 삭제(`delete_node`, `.trash/osk/`로 옮긴다), 반자동 허브 링크 정리(`hub_wiring`) |
| `osk/distillation.py`·`distillation_store.py` | Mechanism §9-4 — 증류 출처 검증·영수증 저널·개명/이행 반려 스냅샷 |
| `osk/evidence.py`·`evidence_migration.py` | 시행령 §1 5항·Mechanism §5 — `# 관측` 줄 파싱·날짜 대조·일괄 이행(날짜 맞춤·포크 중복 정리) |
| `osk/raw.py` | 헌법 4조 3~4항·Mechanism §9 4~9항 — 인용 기록(`_cited/`, 호환 `_raw/`) append와 좌표 회상 |
| `osk/integration.py`·`osk/conversation_*.py`·`osk/turn_replay.py` | Mechanism §9-4·§9 9항 — 대화 통합: 대화 하나의 커서 파일(`conversation_state`), 전사의 포착(`conversation_capture`), 추적하던 턴과 전사의 대조(`turn_replay`), 검토 닫기(`conversation_review`), 원본 턴 인용(`conversation_cite`), 밀린 대화의 목록·따라잡기와 검토 안내(`integration`) |
| `osk/growth.py`·`growth_ledger.py`·`growth_plan.py`·`growth_reviews.py`·`worker_*.py` | Mechanism §9-4 — 성장의 한 묶음: 기록부(`growth_ledger`), 후보 선택(`growth_plan`), 판정 적용(`growth_reviews`), 작업자 프로세스·사전 점검/봉쇄·사용량·상시 계측(`worker_process`·`worker_preflight`·`worker_usage`·`worker_metrics`), 지시문과 실행(`growth`) |
| `osk/scope_memory.py` | Mechanism §9-2 — scope 기억(상한·앵커 일괄·거부 계약) |
| `osk/evictions.py` | Mechanism §9-2 12항·§9-3 — 퇴출 기록부(evict·settle)와 정돈 실행(훅 주입·`status`·`tidy`) |
| `osk/epoch.py` | 판본 관문 — 이 프로세스가 적재한 엔진과 디스크의 대조 |
| `osk/update.py`·`osk/release.py` | Mechanism §1-2 — 정본 릴리스와 인스턴스 갱신. 갱신은 받은 것의 기록(`update_state`), 릴리스를 받고 비준증빙과 대조하기(`update_source`), 무엇을 쓸 수 있는지와 계획(`update_plan`), 크래시-안전 트랜잭션(`update_txn`), 적용하는 동안 데몬 세워 두기(`daemon_control`), 계획과 적용(`update`)으로 나뉜다 |
| `osk/update_check.py` | 새 릴리스 알림 — 태그만 묻는 하루 한 번의 분리 확인, 에이전트가 `--ack`로 받을 때까지 세션 시작마다 알림, `overview`·`status` 표시(적용하지 않는다) |
| `osk/harness/` | 하네스 어댑터 — 호스트(Claude Code·Codex·Kiro·Antigravity)마다 다른 판별·전사 위치·훅 출력·등록 자리·신뢰·판본 해석과 턴 이름의 한 자리, 훅 실행 기록(`runs.py`) |
| `osk/doctor.py` | `osk doctor` — 이 기기의 하네스 연결 점검(등록·실행·전달·판본·fork, 읽기 전용) |
| `osk/setup.py`·`scripts/setup.py` | Mechanism §1-2 8항 — 설치 도구: `.venv` 준비(부트스트랩), 릴리스 기준선, 하네스 MCP·훅 등록과 해제(확인한 계획만, 백업, 이 vault의 osk 항목만), 고를 때만 fork CLI·정기 실행·동기화 데몬 |
| `osk/services.py` | 운영체제 서비스 등록 — 정기 실행·동기화 데몬을 작업 스케줄러·launchd·systemd에(이 vault의 스크립트를 부르는 등록만, 원래 정의 백업) |
| `osk/publish.py` | Mechanism §1 1항 — 공개 미러 발행(allowlist) |
| `mcp_server.py` | MCP 노출 — 조회·검증·노드 쓰기·충돌 후보 기록(보호영역 권위 미노출) |

## 사용

엔진의 실경로는 `<vault>/_governance/_engine`이다.

```bash
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli validate   # 검증기 전체
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli status
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli search "질의"
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli protect "00_Person/Delegation" --reason "..."  # 사용자 전속
PYTHONPATH=_governance/_engine .venv/bin/python -m osk.cli approve "00_Person/Delegation" --reason "..."  # 사용자 전속
# 동기화 데몬: SYNC_ENABLED=1 nohup .venv/bin/python _governance/_engine/sync_daemon.py &
```

## 검색·선택 열람·성장 후보

검색은 정확한 제목 일치를 먼저, 앞뒤 공백·대소문자 차이만 있는 일치를 그다음으로
둔다. 그 밖의 질의는 BM25 관련성에 최신성·중심성·locality 노출 순위(Mechanism §8 8항)를
곱하며, 로컬 의미 색인(`osk search-index`)이 준비된 인스턴스는 어휘 상위 3건 뒤에 8번째
자리까지 어휘 상위 40건과 코사인 유사도 0.42 이상인 의미 상위 40건의 RRF(`Σ 1/(60+순위)`)로
결합한다. 응답의 `score`는 기존 BM25 점수이며 의미 전용 후보는 `0.0`이다.

`read_node(name)`은 기존처럼 전문·메타데이터·쓰기용 `hash`를 준다. 긴 노드는
`read_node(name, view="outline")`으로 먼저 목차를 볼 수 있다. ATX 제목(`#`~`######`)
40개까지, 제목당 80자까지 반환하고 잘렸으면 `outline_truncated`가 참이다. 코드
블록(펜스·들여쓰기) 안의 제목은 제외한다. 각 항목의 `view`는 그 제목부터 다음 제목 직전까지다.

`view="0:4000"`처럼 본문의 0기반 문자 범위(끝 제외)를 주면 최대 4,000자씩 읽는다.
좌표는 frontmatter를 제외하고 줄바꿈을 LF로 정규화한 본문 기준이며 바이트·토큰
좌표가 아니다. 큰 범위는 `next_view`로 이어 읽는다. `body_chars`로 전체 길이를
알 수 있어 목차 없는 본문과 목차 상한 밖도 열람할 수 있다. 부분 응답의
`view_hash`가 달라지면 목차·좌표부터 다시 확인한다. 이 표식은 전문 덮어쓰기용
해시가 아니며, 전문 교체 전에는 기본 `read_node(name)`으로 다시 읽어야 한다.

`view`에 그 밖의 문자열을 주면 본문 인용으로 본다. 인용이 정확히 한 곳에 맞으면
그 문단과 앞뒤 한 문단씩을 `body`로 준다. 문단은 제목·목록 항목·표 행, 또는 빈 줄
뒤의 줄에서 시작한다. 이웃 문단은 창이 4,000자 안일 때만 붙는다. 창은 인용 앞뒤의
공백·줄바꿈에서 시작하거나 끝나지 않는다 — 고친 판이 그것을 빠뜨리면 두 문단이 붙는다. 이 `body`는
유일한 앵커이므로 그대로 `update_node`의 `old_text`가 된다. 세부를 빼면서 앞뒤 문장의
연결어까지 한 번에 고칠 수 있어, 전문을 읽지 않는 큰 노드의 편집은 이 창을 쓴다.
인용이 여러 곳에 맞으면 맞는 곳마다의 창을 `views`(범위)로 준다. 앵커가 여러 곳에
맞아 거부된 `update_node`도 같은 `views`를 준다.

성장기는 등록된 과거 계획에 없던 Scope 노드 판본(id·파일 해시)을 우선한다.
기존 판본의 비교에도 한 자리를 남기고, `limit=1`이면 등록된 계획마다 우선순위와
순환 선택을 번갈아 적용한다. 직전 계획의 즉시 재시도는 다른 후보 뒤로 보낸다.
처음에는 모든 판본이 미관측 상태이며, 계획에 실렸다는 사실을 실제 열람·증류
완료로 보지 않는다. 완료 판단은 기존의 현재 상태 검증과 처분 영수증이 맡는다.
노드가 한 번 선택됐어도 새 노드와의 조합은 계속 검토 대상이다.

이 선택은 에이전트에게 보내는 자료의 우선순위를 정한다. 전체 색인 스캔과
군집 배치 쌍의 열거 비용은 그대로이며, 자율 사용률·실제 토큰 절약·Domain 성장
효과는 배포 후 별도로 관측해야 한다.

## 근거 재검토

`derived-from` 대상의 본문 또는 지정한 제목 범위가 바뀌면 참조 노드를 재검토
후보로 표시한다. 요약·배선만 바뀐 노드는 전파하지 않는다. 완료 기록은
`_ledger/rechecks.jsonl`에 남기며, `overview`·`osk rechecks`·검증기에서 상태를 본다.
정기 성장 실행과 대화 검토 fork가 후보를 처리하며, 노드를 고치면 그 노드의 참조
노드로 이어지고, 변경 없음으로 닫으면 전파되지 않는다. 연쇄가 전파를 시작한 노드로
되돌아온 루프는 정기 성장 실행이 해소하고, 해소하지 못한 루프만 사용자 검토로 올린다. 본문 Link는 재검토 전파에 포함하지 않는다.
상태·기준선·완료 절차는 [FORMAT §4.10](../../public-docs/FORMAT.md#410-rechecks)과
[SETUP](../../public-docs/SETUP.md)을 따른다.

## 미구현 (후속 개정 대상)

- 정합성 주기 스캔·충돌 후보 감지(사건부 자동 채널) — 근거 키 계산기만 예약
- 브리핑 4채널 생성기
- 정돈의 **출구 자동화** — §9-3의 정돈 실행(세션 시작 훅 주입·`osk tidy`)은
  구현됐으나, 경유 노드의 출구(Domain·scope 이동·통합·폐기) 판정과 수행은 에이전트가
  한다. 폐기는 사용자 확인 뒤 `osk tidy discard`가 지운다
- 추가 검증 규칙의 자동 집행 확대 — `cluster-overview`·`evidence-section` 2규칙은
  무위반 확인 시 자동 활성화(`osk validators`)되며, 나머지 규칙은 보고 전용이다

## 알려진 한계

**보호는 선의의 실수를 되돌리는 장치다**(시행령 §6 7항). 이 엔진은 vault에 임의로
쓸 수 있는 상대를 위협 모델에 두지 않는다 — 그런 상대는 작업본·승인본 객체·승인
기록부를 직접 고칠 수 있으므로 보호영역은 애초에 그에 대한 권한 경계가 아니다.
그래서 이 층에는 권한 경계를 두지 않는다. 신뢰 밖 입력 방어는 동기화 충돌·디스크
손상·부분 기록처럼 **사고로 생기는 것**까지다. (갱신·대장 경로의 봉쇄와 symlink
재지정 거부는 별개다 — 그쪽은 Mechanism §1-2 5항이 명하고 `core.resolve_in_root`·
`update`가 구현한다. 다기기 병합으로 임의의 경로가 대장에 실려 오기 때문이다.)

**영역 경로가 디렉터리가 아닌 것으로 바뀌면 수동 정리가 먼저다.** 영역이 통째로
사라진 사고는 반려가 자동 복구한다(승인본에서 디렉터리와 파일을 되살린다). 그러나
같은 경로에 일반 파일·심볼릭 링크가 놓이면 상태는 `pending`으로 정확히 드러나되
반려는 거부한다 — 그 객체는 어떤 승인본에도 없던 사용자의 물건이고, 엔진이 승인본
밖 물건을 대신 지우는 것은 반려의 범위가 아니다(영역 **안**에서만 하는 일이다).
삭제 사고와 달리 여기서는 사용자가 치울 것이 눈앞에 있다 — `rm` 뒤에 반려하면
복원된다. 영역 경로가 심볼릭 링크가 되면 대장의 region key와 실제 경로가 갈리므로
판정도 그 링크를 먼저 걷어낸 뒤에 한다.

**대소문자만 다른 경로가 한 영역에 있으면 그 영역이 고착될 수 있다.** 대소문자를
구분하는 기기(Linux 등)에서 `Note.md`와 `note.md`를 같은 보호영역에 두고 승인하면,
구분하지 않는 기기(macOS·Windows)에서는 파일이 하나만 실재하므로 작업본 tree가
승인본과 영원히 같아지지 않는다 — 영역은 계속 `pending`, `revert`는 매번 실패,
`unprotect`는 pending이라 거부된다. `integrity()`는 이 상태를 평범한 pending과
구별하지 못한다(탐지기를 두면 오탐이 더 크다). 회복은 Mechanism §3의 수동 복구다.
예방은 한 영역 안에 대소문자만 다른 이름을 두지 않는 것.
