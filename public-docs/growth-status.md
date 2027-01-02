# 성장 상태 판독

`growth status`는 현재 대기량과 기간별 기록을 JSON으로 읽는다. 포착·복구 접수·검토 승인·노드
쓰기를 수행하지 않고, 성장 worker도 실행하지 않는다. 보고서의 `ok`는 각 구역을 읽었는지 뜻한다.
백로그가 없다는 뜻이나 지식이 유용하게 성장했다는 뜻으로 쓰지 않는다.

vault 루트에서 실행한다. Windows 예시는 다음과 같다.

```powershell
$env:PYTHONPATH = '_governance/_engine'
.venv\Scripts\python.exe -B -m osk.cli growth status --since '2026-10-01T00:00:00+09:00' --until '2026-10-03T00:00:00+09:00'
```

POSIX에서는 `PYTHONPATH=_governance/_engine .venv/bin/python -B -m osk.cli growth status`를 쓴다.
`--since`를 생략하면 읽을 수 있는 전체 이력, `--until`을 생략하면 관측 시작 시각까지다.
시각에는 시간대가 필요하며 시작은 포함하고 끝은 제외한다. 현재 대기량과 이 기기의 `operations`에는 이 기간 필터를 적용하지 않는다.

`operations`는 아직 풀리지 않은 문제를 증상과 작업별로 묶어 발생 횟수, 대상 수, 첫 관측과 최근 관측 시각을 보여 준다.
같은 대상이 다시 성공하면 사라진다. 실행별 `error`에는 새 기록부터 단계와 원인을 합친 코드가 들어간다.

## 분모와 완료 경계

| 구역 | 단위와 판정 |
|---|---|
| `integration` | 이 기기·vault의 저장된 대화 커서. 포착 라운드, 최초 검토 대기, 정정으로 다시 연 검토, 포착 대기·오류를 분리 |
| `recovery` | 밀린 대화 한 건을 추가 검토할지 이 기기에서 마지막으로 판단한 결과. `checked_at`과 `attempted_at`은 Unix 초, `delayed`는 재시도 대기 중인 범위 수 |
| `reviews` | 기간 안에 기록한 대화 검토 결정. `preserved`, `scope_brief`(구 기록은 `summary`), `no_value`, `deferred`를 그대로 구별 |
| `runs` | 기간 안에 결과가 기록된 성장 실행. 선택 작업 수, 기록된 `ok`, native 종료 코드, 작업별 처분을 별도 표시 |
| `preservation` | 기간 안의 보존 결정이 참조한 서로 다른 저장 영수증. ACK 뒤의 구조 신호(대상 노드·최상위 군집·출처 링크)를 실제 파일에 대조 |
| `runner` | [공용 검토 담당](multi-device-review-design.md). 이 사본의 `runner_id`, 동기화한 담당 `owner_id`, 지정 상태 `role`, 공용 검토를 맡는지 나타내는 `shared` |
| `organization.overview` | 공용 검토를 맡는 사본의 [전체 조망](meta-review-design.md#최초-선별과-전체-조망) 성공 시각 `at`과 사용자용 평가 `report`. 마친 조망이 없으면 `null`. 실패한 조망은 `operations`에 작업 종류 `overview`로 나온다 |
| `organization` | 공용 검토를 맡지 않는 사본은 `null`. 맡은 사본에서 현재 정돈 대기 군집의 긴 노드 본문 구간. `remaining_units`의 분모는 `units_in_pending_scopes` |
| `evictions` | 현재 미처분 퇴출 항목과 전체 이력의 처분 기록. 노드 보존이나 의미 판단의 성공률이 아님 |
| `recheck_history` | 기간 안의 기준선·새 근거 결속·자동 이어받음·직접 판독 유지·본문 수정 기록 |
| `rechecks` | 현재 노드와 근거 상태의 후보 쌍. 기준선 대기와 사용자 상신도 표시 |

`review_pending_rounds`는 최초 검토 대기와 복구 검토의 합집합이다. 두 집합에 든 라운드는 한 번만 센다.
`repair_jobs`는 작업 수이고 `repair_rounds`는 원문 라운드 수다. 아직 포착하지 못한 native 꼬리는
저장 커서만으로 셀 수 없어 `uncaptured_rounds: null`로 낸다. 포착 대기 대화 수를 라운드 수에 더하지 않는다.
기존 커서를 읽은 값이며 보고서는 상태를 쓰지 않는다. ACK 뒤 구조 신호가 깨진 영수증은
`preservation`에 나타나고, 검토를 다시 열지 않는다.

`integration.capture_recovery_states`는 포착 대기·오류 대화의 안내 상태를,
`capture_failure_phases`는 오류 대화의 실패 단계를 집계한다. 각 `items[].capture_recovery`에
같은 분류·판정 근거(`basis`)·다음 행동을 싣는다. 단계가 없는 구 오류는 저장된 오류 문구로
추정한다. 원본 부재(`source`) 오류는 기록된 단계든 추정한 단계든 같은 ID의 파일(평문과 Codex
압축본)을 재탐색한다. 내용 파싱·포착·상태 쓰기는 하지 않는다.
원본 후보가 있는 `retryable`은 신원·접두부를 검증할 다음 capture가 필요하다. 입력·라운드·지문이
모두 비어 있고 재탐색에서도 파일이 없을 때만 입력 미관측으로 분류한다. `pending`은 저장된 꼬리
상태이며 새 엔진으로 재판독해도 열린 꼬리라는 증거가 아니다. 알 수 없는 오류는 `unknown`으로 남긴다.
`refused`는 엔진이 원본을 다 읽고 거부한 포착이다(읽기·되풀이 단계의 검증 거부) — 같은 원본은 같은
엔진이 다시 읽어도 같은 자리에서 거부되므로 대화마다 고치지 않고, `doctor --vault`의 `포착 막힘`이
종류별로 센다. 엔진은 릴리스 판이 아니라 실은 코드의 판(`epoch.loaded`)으로 알아본다. 지금 엔진이 거부했다고 보일 수 없는 것(다른 코드가 거부했거나 표시 없는 옛 커서)은 `retryable`이다: 원본이 그대로여도 다음 하루 묶음이 지금
엔진으로 한 번 다시 포착한다. 쓰이는 중이던 파일과 읽기 실패는 거부가 아니다.

`native_exit_zero`는 모델 프로세스가 0으로 종료된 실행 수다. `recorded_nonempty_complete`는
과거 실행이 빈 선택 없이 완료로 기록된 수다. 당시 결과를 소급 정정하거나 지금도 유효하다고 인증하는 값은
아니다. 현재 구조 신호와 별도로 읽는다. 허브 연결이 사라져도 구조 신호는 `intact`다. 허브 배치는
정돈이 맡는다.

재검토 작업은 근거 제거, 대상 소실, dangling, 사용자 상신으로도 큐에서 닫힐 수 있다.
`runs.items[].queues.recheck`는 이 사유를 구별하며 직접 판독 성공에 더하지 않는다.
퇴출 큐인 `runs.items[].queues.eviction`은 완료 상태(`by_status`), 검토 결정(`by_review`),
처분(`by_settlement`)을 각각 집계한다. `node`·`merged`·`discarded`·`deferred`와 검토 미기록
(`unreviewed`)을 구별하며, 처분 미기록은 `unsettled`다. 처분 뒤에도 검토가 없거나 보류되면
완료 상태는 `pending`일 수 있다. 세 집계는 같은 작업의 서로 다른 분류이므로 합산하지 않는다.
노드 수, 영수증 수, `no_value` 결정을 의미적 성장이나 후속 재사용 횟수로 바꾸지 않는다.
이 보고서에서 `semantic_growth`·`downstream_reuse`는 `not_measured`다.

## Codex 압축본 (#203)

Codex는 시작할 때 7일 동안 바뀌지 않은 대화 기록(`rollout-….jsonl`)을 제자리에서 `.jsonl.zst`로
압축하고 평문을 지운다. 수정 시각과 평문 크기는 그대로 두고, 대화를 재개하면 평문으로 되돌린다.
엔진은 두 형태를 한 기록으로 읽는다. 포착 커서, history_base의 `end_byte_offset`, 지문은 모두 푼
바이트로 센다. 그래서 압축이나 복원만으로는 새 턴이 생기지 않는다. 압축본을 풀려면 `zstandard`가
필요하다. 없는 기기에서는 그 대화만 `phase: dependency`(`action_required`)로 막힌다.

v5.1 이하 엔진은 압축본을 원본 유실로 기록했다(`capture_error`가 `FileNotFoundError`, `phase:
source`). 새 엔진으로 이 대화들을 검토 대기로 되돌리는 순서는 다음과 같다.

1. 기기마다 의존성을 다시 설치한다.
   `.venv\Scripts\python.exe -m pip install -r _governance\_engine\requirements.txt -c _governance\_engine\constraints.txt`
2. 포착 전에 `growth status`를 읽는다. `integration.capture_recovery_states`의 `retryable`이 같은
   ID의 원본을 다시 찾은 대화다(`items[].capture_recovery.basis: source_lookup`). 원본이 정말 없는
   대화는 `action_required`로 남는다.
3. 다시 포착한다. 다음 정기 실행을 기다려도 되고, 바로 `osk.cli integration catchup --limit 1`을
   불러도 된다. 모델은 돌지 않는다. 포착 오류가 남은 대화는 지문이 그대로여도 다시 포착한다.
4. 포착 뒤에 `growth status`를 다시 읽는다. `retryable`은 0이 되고, `capture_error_conversations`가
   그만큼 준다. 되돌아온 라운드는 `review_pending_rounds`에 든다. 포착한 뒤 원본 접두부가 달라진
   대화는 `phase: replay`로 남는다. 이것은 압축과 별개의 문제다.

## 대화를 되돌렸을 때

되돌린 턴이 아직 검토 전이면 추적 목록에서 빼고 그 턴을 담은 미완료 검토 요청을 무효화한다.
검토를 마친 뒤라면 당시의 ID·해시와 검토 결과를 보존한다. 같은 질문을 다시 보냈더라도 새 턴은
별도로 검토한다. 이전 검토에서 남긴 기억과 인용은 그대로 두며, 다음 검토에서 관련 근거를
대조해 유지·보완·정정 여부를 판단한다. 되돌린 사실만으로 사용자 의도가 달라졌다고 보지 않는다.

`integration status`에서 `captured_rounds`와 `reviewed_rounds`는 현재 대화에 남은 턴 수다.
과거에 검토를 마친 뒤 현재 대화에서 사라진 턴 수는 `reverted_reviewed`로 따로 보인다.
검토할 새 답변은 `pending_refs`에 한 번만 들어간다. 새 답변이 아직 작성 중이면
`capture_pending`이 켜진 채로 끝을 기다린다. 되돌린 근거 없이 턴이 사라지면
`native round identity prefix changed`로 포착을 거부한다.

### Codex 되돌리기 (#208)

Codex의 되돌리기(`thread/revert`)는 옛 기록 파일을 그대로 두고 새 페이지를 만든다. 새 페이지의
`history_base`는 옛 페이지를 어느 턴 앞까지 이어받는지 바이트로 적는다. 엔진은 그 경계까지만
읽는다. 경계 뒤에서 시작한 같은 대화의 턴은 되돌린 턴이다. fork 부모의 뒷 턴은 부모의 것이라
여기에 들지 않는다.

이전 엔진에서 `Codex reverted a reviewed turn`으로 멈춘 대화는 마지막으로 읽은 옛 페이지가
남아 있어도 다음 포착 때 이어지는 페이지를 찾는다. `history_base`로 연결된 끝 페이지가 하나이고,
실제로 검토한 턴을 되돌렸음이 확인돼야 이어 간다. 갈래가 여러 개이거나 파일이 빠졌으면
포착을 보류한다. 수정 시각으로 추측하거나 옛 페이지를 다시 읽은 것만으로 오류를 지우지 않는다.

### Claude Code와 Antigravity

- Claude Code는 `last-prompt`에 `rewound`와 되감은 위치가 함께 남은 경우에 버린 턴을 판별한다.
  사본에서 이어진 경우 사본의 새 턴을 그쪽에서 검토하며 원래 대화의 완료 기록을 유지한다.
- Antigravity는 같은 `step_index`를 다시 쓸 수 있다. 같은 자리에 그대로 남은 턴은 다시 검토하지
  않는다. 답변이 바뀌면 그 턴의 검토를 다시 열고, 사라진 턴의 예전 검토 요청으로는 새 답변을
  완료 처리할 수 없다. 단계 번호와 질문이 같아도 예전 답변의 저장 증빙으로 닫을 수 없다.
  답변을 교체한 턴의 증빙은 검토에서 받은 작업 키에 대상별 접미사를 붙인 `distill.key`로 확인한다.
  저장 직후 검토 완료 신호가 유실돼도, 해당 답변을 포함한 검토 요청이 여전히 유효하면
  다음 검토 범위가 넓어져도 저장한 증빙을 재사용한다.

되돌리기 전 요청의 완료 신호가 늦게 도착해도 새 비교 자료는 남는다. `rewind_context`를
전달받은 검토가 완료되면 해당 자료를 대기 목록에서 뺀다. 보류한 검토에는 다시 보여 준다.

## 기동 원인과 버전

기존 `work_context="daily"`는 일괄 검토 큐를 선택하는 코드 경로다. 수동 호출에도 쓰였으므로
과거의 그 값만으로 예약 기동이라고 판단하지 않는다. 원인 기록이 없는 일괄 실행은 `unknown`,
옛 Stop 문맥은 `legacy_stop_context`로 분류한다.

새 실행은 기존 plan에 `invocation`과 적재한 `engine_rev`를 추가로 남긴다. 새 원장을 만들지 않는다.
원 대화의 Stop 검토는 `stop_hook`, 별도로 실행한 밀린 대화 검토는 `recovery`를 기록한다.
`recovery.state`가 `recent`면 지난 24시간 안에 검토한 대화가 있고, `empty`면 조건에 맞는
대화가 없었다. `unavailable`은 실행기 확인 실패, `no_signal`은 구독 여유 확인 실패,
`rest`는 사용률 상한 도달, `busy`는 실행 잠금 경합을 뜻한다. `reserved`는 실행 전에
한도를 확보한 상태다. 완료 여부와 토큰 사용량은 `runs.items`에서 확인한다.
명시적인 일괄 실행은 기존 `growth run`에
`--invocation manual` 또는 사용자의 보존 요청에 따른 실행이면 `--invocation user_request`를 붙일 수 있다.
생략하면 `unknown`이다. `scheduled`도 명시한 원인 값일 뿐이며, 이 옵션은 작업을 등록하거나 켜지 않는다.
기동 원인 선언은 사용자 발화의 실제 의도나 OS 스케줄러의 호출을 독립 검증한 증거가 아니다.
Stop 전에 사용자가 저장을 직접 요청했는지는 별도 원문 판독이 필요하다.

`runtime`은 이 조회를 실행한 **CLI 프로세스**의 적재 엔진·디스크 엔진·실제 코드 경로를 표시한다.
`applied_version`은 인스턴스 갱신 기록, `manifest_version`은 릴리스 선언 파일의 값이다.
작업 트리에서 엔진을 수정했을 때 그 둘을 현재 코드의 판본으로 오해하지 않는다.

연결된 MCP는 같은 관측 구간에 `overview`로 확인한다. MCP 응답의 `engine_rev`, `engine_disk_rev`,
`engine_observed_at`, `engine_stale`를 보관하고 CLI의 판독과 구별한다. 디스크 판독 실패나 적재판 미상은
`engine_stale: null`이며, 최신 엔진임을 확인한 결과가 아니다. 오래된 서버에 새 필드가 없으면
그 필드를 CLI의 값으로 채워 넣지 않는다.

`--preflight`는 기존 `fork doctor`로 하네스별 CLI 버전·구독 인증·fallback 사유도 조회한다.
모델 추론은 실행하지 않는다. 이 일반 준비 점검은 특정 대화의 모델·권한·전사 동일성 검증을 대신하지 않는다.

## 재현과 제한

`items`의 대화·작업 식별자와 원장 rid를 통해 집계 근거를 찾는다. 원문이나 노드 본문은 출력하지 않지만
운영 경로와 식별자가 포함되므로 실 인스턴스 보고서는 공개 저장소에 커밋하지 않는다.
날짜를 판독할 수 없는 이력은 `unknown_time`, 기간 밖 기록은 `outside_window`에 분리한다.
손상된 구역은 `null`과 `errors`로 표시하고 명령은 실패 코드로 끝난다. 손상을 0건으로 처리하지 않는다.
커서 디렉터리가 비어 있으면 0건이지만, 목록을 읽을 권한이 없으면 대화·검토·보존 구역은 판독 불가다.

관측은 `started_at`부터 `finished_at`까지의 읽기 구간이며 원자적 snapshot이 아니다.
다른 프로세스가 그 사이에 쓴 결과가 섞일 수 있다. 시점 고정 비교에는 동결한 fixture 또는 별도 복제본을 쓴다.
`tests/test_growth_status.py`는 익명 입력을 고정하고, 재판독의 동일 결과와 파일 바이트·mtime 불변을
검사한다. 일반 조회가 기존 `integration status`의 복구 쓰기로 우회하지 않는지도 확인한다.
