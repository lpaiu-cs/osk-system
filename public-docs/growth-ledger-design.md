# 실행 원장과 운영 점검

[이슈 #676](https://github.com/lpaiu-cs/osk-system/issues/676) · v7.3.0 이후의 기록 방식

실행 중에는 작업자가 계획 전문을 읽고 호출자는 결과 전체를 돌려받는다.
공유하는 `growth.jsonl`에는 그중 다음 선택과 제출 검증, 복구, 비용 산정, 상태 보고에 쓸 값을 저장한다.
[계획을 저장할 때](../_governance/_engine/osk/growth.py)는 선택 당시의 값과 순서를 유지한다.
[결과를 저장할 때](../_governance/_engine/osk/growth_ledger.py)는 전체 응답으로 실패 여부를 먼저 판정한다.
기존 원장 행과 별도의 결정 행은 고치지 않는다.

| 대상 | 새 행에 남길 필드 | 생략하는 대표 내용 |
|---|---|---|
| `plan.organization_jobs[]` 정돈 | `key, scope, snapshot, review_units[].unit` | 글 목록과 허브 트리, 본문 구간 설명 |
| 같은 배열의 조직 검토 | `key, cluster_id` | 이 두 값으로 이미 충분하다. 정돈 작업에 빈 cluster_id를 추가하지 않는다. |
| `plan.scope_jobs[]` 대화 | `key, harness, conversation_id, through, reviewed_rounds, reverted_reviewed, repair_pending` | 턴 목록, 세션·파일 정보, 복구 안내, 이전 검토 내용 |
| `plan.recheck_jobs[]` 인용 관계 재검토 | `key, id, target_key, node_state, target_state, loop`의 참·거짓 및 현행 제출에 필요한 `node, target` | 변경 본문, 연쇄 설명, 이전 보류, 지침 |
| `run.scope_outcomes[key]` | `status, outcome` | `review` 전문과 계획에서 얻을 수 있는 대화 식별 정보 |
| `plan.recheck_claim_jobs[]` | `key, target_key, from_states, target_state` | 본문과 검토 지침 |
| `run.final_reviews` | `state` | 항목별 오류와 적용 사본. 실행 중 계산한 항목 오류 수는 하루 기록으로 남긴다. |

## 표본 검증

기존 원장 3,245행을 메모리에서 새 저장 함수로 변환하고 동일한 JSON 형식과 UTF-8 바이트로 비교했다.
옛 실행의 상세 원인을 역추론하지 않았다. 새 운영 점검 호출과 기기별 자료는 아래 크기에 포함하지 않았다.

| 비교 구간 | 행 수 | 기존 바이트 | 변환 바이트 | 감소 |
|---|---:|---:|---:|---:|
| 최근 14일 전체 | 901 | 8,914,844 | 2,053,230 | 77.0% |
| 그중 실패나 수집 오류 없는 성공 실행에 속한 행 | 778 | 6,568,478 | 1,617,748 | 75.4% |
| 전체에서 같은 대화의 같은 수집 오류가 반복된 실행에 속한 행 | 46 | 1,249,462 | 158,058 | 87.3% |

최근 14일만 바꾼 경우와 전체를 바꾼 경우 모두 원장 연결·손상 판정, 상태 집계(오류 문구 제외),
실패·검토 완료, 일일 상태, 재검토 완료, 반복 검토, 하루 사용량, 비용 조정, 정체 판정,
대화별 시도 위치, 사용자상 검토 범위가 일치했다. 과거 행은 계속 읽으므로 이 수치가 현재 파일 크기나
파싱 시간의 감소를 뜻하지는 않는다.

## 운영 오류의 기록과 전달

### 실패 한 건에 코드 하나

**기존 `run.error`를 재사용한다.** 예를 들어 로그인 갱신 충돌은 `"error": "worker.auth_refresh_conflict"`로 끝난다. 앞부분이 단계, 뒷부분이 원인이다. 별도 `failure` 객체, 단계 필드, 설명문, 심각도, 재시도 권고는 추가하지 않는다. 시각·공급자·작업 구분은 기존 계획과 실행 행을 사용한다.

1. 전체 반환값에 [기존 `run_failed`](../_governance/_engine/osk/growth_ledger.py)를 먼저 적용한다. 거짓이면 저장 사본의 `error`를 생략한다. 대기, 정상 보류, 작업을 여러 차례에 나누는 경우, 항목 하나의 거절이 여기에 해당한다. 참이면 실행을 막은 원인을 코드로 남긴다. `run_failed(원래 결과) == run_failed(저장 사본)`을 검사한다.
2. 원인을 확인한 지점에서 분류한다. 작업자가 죽어서 결과를 적용할 수 없으면 작업자 실패 한 건이다. 후속 교정이 성공하면 처음 응답의 판독 오류는 남기지 않는다. 원인을 확인하지 못한 실행은 단계별 기본 코드로 남긴다. 옛 예외 문장 전체를 해석하는 변환기는 만들지 않는다.
3. 실행을 막지 않은 사건은 별개로 본다. `abandoned`는 실제로 포기한 이동의 결정 ID·종류·사유 코드·도착 및 잔여 수를 유지한다. 프로세스 정리 미확인은 한 실행에 한 번만 표시한다. 일반 항목 거절은 실행 중 `item_errors`와 기존 하루 기록으로 다룬다. 대화 수집 문제가 무관한 묶음을 실패로 바꾸지 않는다.

| 단계 | 메타 검토에 필요한 구분 | 판정 근거 |
|---|---|---|
| `plan` | 기준 목록 생성, 수집, 실행 전 점검 | 해당 작업을 수행한 함수. 기준 목록 두 종류는 실제로 실패한 호출로 구분한다. |
| `worker` | 인증 갱신 충돌, 인증 필요, 공급자 오류, 시작 실패, 시간 초과, 기타 이상 종료 | [기존 갱신 충돌 판독](../_governance/_engine/osk/response_growth.py), 공급자가 반환한 오류와 실행기의 종료 신호. 검토 본문에 인용된 문자열은 근거로 쓰지 않는다. |
| `parse` | 최종 응답을 읽지 못함, 형식 불일치 | 일반 결과와 `growth_reviews.hub_packet`의 판독 결과 |
| `apply` | 배정 만료, 변경 거절, 격리 위반 | 배정 검증, 교정 후 최종 처리, 격리 감사 결과 |
| `save` | 검토 상태·원장·활동 집계 저장 실패 | 쓰기에 실패한 지점. 같은 원장에 다시 써서 실패를 기록하지 않는다. |

### 기록할 위치

- **완료된 실행**의 실패 코드는 해당 `run`에 남긴다. `growth status`는 기존 `error`를 표시한다. 과거 문구는 기존 판독을 유지한다. 운영 점검에 과거 원문을 넘기지 않는다.
- **계획 전에 중단된 일일 실행**은 `growth_daily._run_day`에서 수집·판독 전에 날짜를 잡고 `days.jsonl`에 한 건만 남긴다. 예외로 끝나면 실제 묶음 수, `state=aborted`, 같은 형식의 오류 코드를 적고 예외를 다시 전달한다. `_completed_since`는 중단 행을 완료에서 제외한다. `idle`은 실제 묶음 수와 사유를 본다. 로컬 기록까지 실패하면 원래 오류를 가리지 않는다.
- **수집 오류**는 [`integration.capture_known`](../_governance/_engine/osk/integration.py)의 대상별 결과와 `new_error`로 관측한다. 일일 실행은 [묶음 전에 한 번](../_governance/_engine/osk/growth_daily.py) 수집한다. 수동 실행도 실제로 수집한 경우에만 반영한다. 기기에 남은 대화 상태를 참조하고, 같은 실패를 묶음 수만큼 복사하지 않는다. 수집이 실패해도 다른 작업을 실행했으면 일일 실행 중단으로 적지 않는다.
- **세션 시작·노드 쓰기의 경고**는 [기준 목록 초기화](../_governance/_engine/scripts/hooks/claude_session_start.py)와 [활동 저장](../_governance/_engine/osk/hub_activity.py)에서 관측한다. 기기의 현재 문제만 갱신하고 일일 실행 행은 만들지 않는다. 이미 끝난 노드 쓰기와 `activity_warning` 반환을 유지한다. 전체 집계가 다시 성공했다는 사실만으로 과거의 누락까지 복구됐다고 판단하지 않는다.

### 메타 검토에 전달할 최소 정보

[운영 점검](../_governance/_engine/osk/growth_ops.py)은 기기별로 점검할 문제와 마지막 메모만 `.osk/meta/operations.json`에 둔다. 별도 사건 이력이나 각 실행의 사본을 쌓지 않는다. 다른 기기에서 동기화된 성공으로 이 기기의 문제를 닫지 않는다. `.metacontext.md`와 최상위 허브 메모, 검토 큐는 건드리지 않는다.

| 소비자 | 남기거나 전달하는 값 |
|---|---|
| 엔진 | 같은 문제를 대조할 대상의 해시와 코드, 최초·최근 관측 시각과 횟수, 마지막 점검에서 확인한 변화. 수집은 대화, 인증은 공급자, 구조 작업은 배정, 기준 목록은 기기 단위로 구분한다. |
| 메타 검토자 | **변화가 있는 문제만** 코드, 영향받은 작업 종류·범위, 최초·최근 시각, 횟수, 변화 및 확인 근거를 받는다. 같은 종류는 묶고 `abandoned`는 이동에 미친 영향만 전한다. 대화 ID, 개별 실행 키, 원문, 이전 검토자의 판단은 전달하지 않는다. |
| 다음 점검 | 메타 검토자의 짧은 관찰과 다음 확인 조건만 이어 쓴다. 엔진이 계산할 수 있는 표를 다시 쓰지 않는다. 해결 확인을 접수한 항목은 정리한다. |

기존 정기 실행 때 새로 생긴 문제, 범위·원인 변화, 확인된 해결, 재발을 한 번에 모은다. 같은 오류의 횟수·최근 시각만 바뀌면 호출하지 않는다. 확인 전에 이미 회복한 일시적 실패는 실행 기록만 남긴다. 이전에 점검한 문제는 같은 대상의 재시도 성공이나 유효한 재검사로 해결을 확인한다. 미실행은 해결 근거가 아니다. 해결 후 재발하면 처음부터 다시 센다. 이동 포기는 다른 작업이 성공해도 취소되지 않는다.

정기 실행의 가벼운 작업 차례에 군집 선별이 없으면 별도 문맥에서 운영 점검을 실행한다. 두 문자열 `observation`과 `next`를 합쳐 800자까지 받는다. 메모 저장이 성공해야 점검이 끝난다. 인증 실패가 반복되거나 점검한 인증 실패가 남아 있을 때만 기존 상태 안내에 재로그인 필요를 표시한다. 인증 갱신 충돌은 이 안내를 띄우지 않는다. 별도 로그 해설 화면, 자동 수리, doctor 실행, 버전 갱신, 다중 기기 조정은 추가하지 않는다.

### 원문과 파일 보존

진단용으로 제목·경로·응답·명령줄·예외 문자열을 공용 원장에 복사하지 않는다. 메타 검토자에게 원문 로그를 통째로 제공하지 않는다. 원인 판독은 실행기에 자료가 있을 때 처리한다.

공유 원장의 모든 제목과 경로를 없애지는 않는다. 재검토 관계의 `node, target`, 정돈 범위,
Domain 비교 대상의 `name, path`, 밀려난 메모의 `scope, text`와 결정 근거는 지연 제출 검증과 출처 확인에 쓰인다.
이 값을 지우려면 선택 당시의 근거를 다시 확인하는 계약부터 바꿔야 한다.

정기 실행은 종료 후 24시간 이상 지난 로컬 실행의 알려진 입력과 출력만 정리한다.
종료 직후 호출자가 인증 충돌과 캐시 사용량을 판독할 시간을 둔다. 별도 타이머나 작업별 만료 시각은 없다.

- 로컬 실행 폴더의 이름이 유효한 계획 ID이고 원장에 계획과 결과가 모두 있어야 한다. 원장에 적힌 경로를 삭제 대상으로 쓰지 않는다.
- 미완료 피드백 입력, 격리 위반 조사에 쓰는 출력, 최근 Claude 사용률을 확인하는 데 필요한 이전 판의 출력은 보존한다. 미해결 위반의 출력 위치가 모호하면 정리를 건너뛴다.
- 본 실행과 `retry`, `followup`의 지정 파일만 지운다. 알 수 없는 파일과 링크는 따라가지 않는다.

## v7.3.0 소비처 조사

아래 표는 변경 전 형식과 그 의존 관계를 정리한 것이다. 경로는 [엔진](../_governance/_engine/osk/) 기준이다. 원장 이름과 경로 함수에서 출발해 `rows`를 넘겨받는 함수, 큐 이름을 조립하는 조회, CLI·훅, 로컬 파일, 테스트 및 [공개 형식](FORMAT.md)을 대조했다. 저장소 밖의 개인 분석 스크립트는 확인할 수 없다. 아래에서 **필수**는 동작·검증·복구, **보고**는 상태 출력·감사 계약, **생략**은 새 공용 행에서만 줄일 수 있다는 뜻이다. **전환**은 기존 소비처를 함께 바꿔야 한다.

### 기록 경로와 공통 필드

| 기록 | 생성 위치 | 저장 후 소비 |
|---|---|---|
| `plan` 1,531행 | [growth.run](../_governance/_engine/osk/growth.py)의 비공개 메타 계획과 일반 `_ledger_plan` | [growth_plan](../_governance/_engine/osk/growth_plan.py)의 다음 선택, [growth_reviews.checkpoint](../_governance/_engine/osk/growth_reviews.py)의 지연 제출, 일일 한도와 인계, 상태 보고 |
| `run` 1,530행 | [growth._run_record](../_governance/_engine/osk/growth.py), `_hub_batch`, 계획 이후 저장 실패 처리 | [growth_ledger](../_governance/_engine/osk/growth_ledger.py), [growth_daily](../_governance/_engine/osk/growth_daily.py), [growth_status](../_governance/_engine/osk/growth_status.py), 작업자 사용률·격리 검증, 조직 검토 경과 |
| 결정 184행 | 아래 네 종류 | 다음 작업을 고르거나 과거 판단을 검증할 때 직접 읽는다. 이번 축소에서 그대로 둔다. |

**필수**인 공통 필드는 `kind, rid, parents, at` 및 결과·결정이 계획을 가리키는 `manifest`다. [core.ledger_extend](../_governance/_engine/osk/core.py)는 잠금 안에서 기존 행 전체를 읽고 손상과 상위 기록을 확인한 뒤 새 행에 식별자와 연결을 넣는다. `growth_ledger.ledger_records`와 `validate`는 형식과 무결성을 검사한다. 결과가 없는 계획도 미종결로 보인다. 임의로 성공·실패를 채우지 않는다. 표본에도 결과가 없는 계획이 한 건 있다.

`latest_report`는 같은 대상을 선택한 계획의 선후 관계를 따지고, 동시에 남긴 판정은 `rid, parents, at`을 제외한 내용 전체가 같아야 같은 판단으로 본다. 결정 행에 실행별 진단을 섞거나 일부만 바꾸면 동일 판정이 충돌할 수 있다.

### 계획 행 `plan`

| 필드 | 실제 소비와 처리 |
|---|---|
| `work_context, invocation, engine_rev` | **필수·보고**. `select_work, scope_tried, daily_status, _apply_scope`가 정기·대화 종료·복구 경로를 구별한다. `growth_status._invocation, _runs`는 호출 계기와 엔진 버전을 표시한다. `daily`만 보고 예약 실행으로 추정하지 않는다. |
| 일곱 큐의 배열, 각 `key`, `work_order[].queue,index` | **필수**. `growth_plan.select_work`가 큐별 마지막 등장과 첫 순번을 본다. 정돈과 군집 검토의 교대는 직전 첫 항목의 `cluster_id` **존재**로 구분한다. 저장 후에는 첫 queue만 소비한다. 나머지 순번·index는 작업자용이지만 작아서 첫 단계에서는 유지한다. |
| `queued_not_selected, recheck_head` | **필수**. `daily_status`가 선택하지 못한 `recheck_jobs` 수까지 본다. `loop_runs`는 계획과 결과 양쪽의 재검토 원장 위치를 쓴다. 나머지 대기 수는 설명용이다. |
| `daily.day, kind, batch, backlog` | **필수·보고**. `_spent_today, _scope_unit, daily_status, _runs, hub_activity._review_runs`가 일자·묶음·분류·적체 실행을 구별한다. 재검토 전용 묶음 우선, 대화 묶음 제외, 당일 재시작 예산을 보존한다. |
| `daily.adjustment.at, limit` 및 `N, S, target, previous, inflow, work` | **필수**인 앞 두 값은 `_adjustments, _week_limit, adjust`의 다음 계산에 사용한다. 나머지는 한도 변경 근거로 보존한다. |
| `daily.provider, limit, limits, skipped`, 과거 `budget_left` | **보고**. 해당 묶음의 공급자 선택·건너뜀·예산 근거다. 현재 한도를 다시 정할 때는 과거 측정값을 그대로 쓰지 않는다. |
| `limit, max_sources_per_candidate, source_count, cluster_count, domain_count, scope_remaining, stalled, timeout_seconds, drafter` | **생략 가능**. 작업 분량·선택 조건·실행 설명이다. 과거 행에서 재판정하는 소비처는 확인되지 않았다. 시간 제한과 모델 식별 정보는 장애 분석에 유용하고 작아서 유지한다. 이 값이 실제 응답 모델을 보증하지 않는다. |
| `scope_jobs` | **필수**. `growth_reviews._scope_jobs, _apply_scope`가 키·앱·대화 ID·끝 턴으로 제출을 검증하고 이미 끝난 범위는 재적용하지 않는다. `scope_tried`는 검토한 라운드 수와 되감은 수의 합, 정렬한 복구 대기 키를 사용한다. `repair_pending` 값은 키만 필요하지만 첫 변경에서는 형태를 유지한다. |
| 대화의 나머지 필드 | **생략**. `conversation, session, space, workspace, transcript_path, record, range, pending_refs, person_refs, hub_tree, previous_distillations, proof_discovery, rewind_context, repair, raw_review, capture_recovery, scope_recovery` 및 수집·대기·검토 횟수와 범위 설명, 포착 오류, 경로 안내, 과거 중첩 작업은 실행 입력이다. 기존 `prompt, text, last_review, optional_fields, feedback_id`도 이미 제외한다. `_feedback_windows`가 재제출 시 쓰는 `feedback_enabled, pending_refs`는 로컬 프롬프트에서 온다. |
| `organization_jobs` | **필수**. [구간 검증](../_governance/_engine/osk/growth_reviews.py)이 `review_units[].unit`으로 제출 범위를 제한하고 `_apply_organization`이 `scope, snapshot`을 확인한다. 전용 군집 검토의 큐 식별에는 `cluster_id, key`를 쓴다. `organization.record_attempts`에는 원래 작업을 전달한다. |
| 정돈 작업의 나머지 필드 | **생략**. `nodes, clusters, coverage, hub_tree, issues, last_attempt, missing_ids, pending_moves, previous_deferral, reason, references, review_command`와 구간의 `id, name, chars, view, expect_view_hash`는 공용 계획 재조회에 필요하지 않다. 작업자에게 읽기 범위와 해시를 주는 동작은 유지한다. |
| `recheck_jobs` | **필수**. `pick_rechecks`가 key별 마지막 시도를, `stalled`가 당시 두 상태를 본다. `_check_recheck, _apply_recheck, loop_runs`가 인용 쌍과 반복 여부로 사용자에게 올려도 되는지, 무엇이 바뀌었는지 확인한다. `node, target`은 제출 후 결정에 복사된다. `why, cascade, change, next, previous_deferral, statute, profile_pairs` 등은 실행 때만 필요하다. |
| `recheck_claim_jobs` | **필수**. `pick_recheck_claims, _apply_recheck_claim, _rechecks_done`에 `key, target_key, from_states, target_state`가 필요하다. **생략 가능**한 `citing_nodes, oldest_from_state, pair_count, statute, target, target_title`과 이미 제외하는 `change`는 비교 자료다. 실제 논지 판정은 재검토 원장에 쓴다. |
| `eviction_jobs` | **필수**. `_eviction_jobs, _apply_eviction, eviction_status`가 `key, of`로 고르고, 원래 밀려난 메모와 선택 당시 `scope, text` 및 최종 처리 기록을 대조한다. `age_days, previous_settlement`은 **생략 가능**. 본문은 원본과 같은지 확인하는 해시 비교로 전환한 뒤에 뺄 수 있다. |
| `person_jobs` | **필수**. 현재 이미 `key, snapshot`만 적는다. `person_synthesis.pending, record`가 시도와 검토 당시 글별 본문·근거 지문을 확인한다. 전체를 한 해시로 합치면 어느 글이 바뀌었는지 잃는다. |
| `candidates` | **필수**. `_domain_candidates`가 `key, sources[].id/hash, distill_key`와 과거 시도를 본다. `_review_locked, _current, preservation, completed`가 `sources, domains`의 `id, hash, name, path`, `previous_distillations`의 영수증으로 출처·비교 대상·보존 결과를 재검증한다. `grouping, other_domains, previous_deferral` 및 각 `summary, scope`는 설명용이다. 후보가 결정 행에도 복사되므로 이번에는 한 덩어리로 유지한다. |

### 실행 행 `run`

| 필드 | 실제 소비와 처리 |
|---|---|
| `ok, state, returncode, error, final_reviews.state` | **필수**. [실패 판정](../_governance/_engine/osk/growth_ledger.py), 일일 인계, 시도 순서, 재검토 반복과 상태 보고가 공유한다. `ok`는 전부 마쳤다는 뜻이다. `busy, limited`는 대기다. `incomplete`만으로 실패를 판단하지 않는다. 저장할 때 `error`의 유무는 기존 `run_failed` 결과와 맞춘다. |
| `final_reviews.errors/faults` 등 내부 값 | **실행 중 필수·저장 후 생략**. [일일 검토](../_governance/_engine/osk/growth_daily.py)에서 부분 적용 시 `len(errors) - len(faults)`로 항목 수를 센다. 두 배열은 실행 중에만 쓰고, 실제 저장 장애는 실행 실패 코드에 반영한다. 큐별 적용 목록, `notes, unreadable`과 두 건수는 새 행에 넣지 않는다. `item_errors`는 실행 중 반환값에서 계산하고 하루 합계만 기기에 남긴다. |
| `selected, progress.made/none` | **필수**. `_counted, _spent_today, _excluded_today, stalled, _review_runs`가 처리량·재선택 제외·정체 해제·배정별 경과를 복원한다. 메타는 성공한 키, 일반 작업은 진척 없는 키를 제외한다. `domain_selected, scope_selected`는 **생략 가능**한 중복 수치다. |
| `domain_outcomes, outcomes` | **보고**. `growth_status._runs`가 작업별 결론을 센다. 표본에서 두 필드가 다르게 저장된 경우는 없었다. 두 필드가 같은 새 행의 `outcomes`는 **생략 가능**하다. 기존 행은 대체 필드로 계속 읽는다. |
| `scope_outcomes` | **보고**. 상태와 판정 종류로 집계한다. `response_growth._review_done`은 방금 돌려받은 결과의 `ok` 또는 각 `status`를 본다. `review_recovery`는 반환 결과의 `ok`와 결과 유무를 확인한다. 둘 다 저장된 판정문 전문을 다시 읽지 않는다. 대화의 실제 검토 사실은 대화 상태에 남는다. |
| `organization_outcomes, eviction_outcomes` | **보고**. 정돈은 status를, 밀려난 메모는 `status, review.outcome, settlement.outcome`을 각각 센다. 판정과 실제 처리가 다른 경우가 있다. 나머지 구간 목록·스냅샷·결정 사본·`semantic_verified`는 실행 후 **생략 가능**하다. |
| `recheck_outcomes, recheck_claim_outcomes, recheck_head` | **필수**. `_rechecks_done`은 선택한 두 종류 모두 작업 키별 status가 필요하다. 인용 재검토의 보류는 해당 계획의 결정 행도 살핀다. `loop_runs`가 결과 위치까지 쓴다. 상태 보고는 `node gone, basis removed, basis dangling, escalated to the user`를 별도 분류한다. 이 네 값만 허용하고 임의 reason은 복사하지 않는다. 논지의 result 사본은 **생략 가능**하다. |
| `person_outcomes` | **생략 가능**. 현재 실행의 완료·진척에 쓰인다. 저장 후에는 `person_review`가 판단 근거다. `_runs`의 다섯 큐 집계에는 사용자상과 논지 판정이 없다. |
| `provider, usage, metrics` | **필수·보고**. `_scope_unit`은 최근 최대 20개 실측 대화 묶음의 `measured, tokens, partial`을 본다. `growth_status, worker_metrics.aggregate_by_provider`가 요청·캐시·미적중·재시도·후속 호출 및 인용 거절·잘린 턴·중복·날짜 보정·인용 재사용·해시 오류 지표를 제공한다. 보고용 수치는 유지한다. 새 진단에 원문을 복사하지 않는다. |
| `seven_day, output, retry, followup` | **전환**. [worker_usage.claude_week](../_governance/_engine/osk/worker_usage.py)가 `utilization, resetsAt` 또는 최근 Claude 출력 최대 20건에서 후속 → 재시도 → 본 실행 순으로 읽는다. 이전 행은 기존 경로를 그대로 읽는다. 새 행은 출력에서 추출한 창이나 null을 저장한다. 재시도·후속 사유와 오류·인수·메모 사본을 따로 보존하지 않는다. |
| `containment.ok/violations`, 과거 `output` | **필수**. [worker_preflight._audit_failed_at](../_governance/_engine/osk/worker_preflight.py)과 `_breach_run`이 공급자·시각·위반 도구·실행 위치로 옛 격리 위반을 연결한다. doctor·CLI·업데이트 복구가 해당 턴 출력과 증거를 검증한다. 후속 호출의 별도 위반 기록도 보호한다. |
| `review_role, organization_effort` | **필수**. `local_incomplete`와 메타 작업 제외에 역할을 쓴다. [hub_activity._review_runs](../_governance/_engine/osk/hub_activity.py)가 배정 키와 날짜로 묶고 최근 두 실행과 합계를 만든다. `members, calls, reads, seconds, split, merge, reassign, moved, single_reassign, repeated_route, timeout, budget_pause, pending`는 과검토 판단 자료다. |
| `abandoned` | **보고**. 중단된 이동을 포기할 때 `decision, kind, reason, arrived, remaining`을 남긴다. 현재 `_runs`에 노출된다. 사유를 코드화하고 운영 점검에도 전달한다. 같은 실행이 나중에 성공해도 이미 포기한 이동은 별도로 보인다. |
| `capture, cleanup_error` | **생략·축소**. `_ledger_capture`가 만든 `jobs, job_keys, ok, remaining, awaiting_native, deduped_turns, captures, errors`를 저장 후 판정에 쓰지 않는다. 대화 수집 장애는 실제 수집 시점에 한 번 집계한다. 프로세스 정리 실패는 남은 프로세스의 영향이 별개이므로 발생 시에만 `cleanup_error=true`를 보존한다. |

#### 묶어서 표시한 필드의 세부 내역

- 대화 계획의 실행 전용 값은 `ok, pending, excluded, source_lost, coverage, capture_error, capture_pending, captured_through, reviewed_through, prompt_count, reviewed_prompt_count, aborted_rounds, captured_rounds, deduped_rounds, failed_rounds, inherited_rounds, interrupted_rounds, remaining_rounds, review_scope, response_growth, response_growth_route, response_growth_stop`도 포함한다. 옛 행에만 보이는 값도 있다. 수집 문제의 종류와 건수는 기기에서만 집계한다.
- 대화 결과의 `harness, conversation_id, through, repair_pending, semantic_verified`와 정돈 결과의 `key, scope, snapshot, remaining_units, settled_units`는 실행 시 사용하거나 이미 계획에 있다. 과거 정돈 진행은 `progress`로 판정한다.
- `usage.cache_read, requests, misses, cold_start, ephemeral, retry, followup`은 공급자별 측정·진단용이다. `usage.reason`은 공급자가 요청별 수치를 주지 않은 경우와 재개한 기록이 늘지 않은 경우의 기존 고정값을 유지한다. [계측 예외](../_governance/_engine/osk/worker_usage.py)는 `measured=false`만 남기고 `str(exc)`를 저장하지 않는다. `metrics`의 `cite_refusals, cited_truncated_turns, duplicate_turn_observations, observation_dates_adjusted, reused_citations, reused_preexisting, title_date_notes, wrong_hash_kind`는 상태 보고 지표다.
- `retry, followup`의 `state, returncode, skipped, reason`은 재질문·후속 처리 여부를 설명한다. `error, errors, cleanup_error, notes, scope`는 상세 결과다. `capture.captures[]`의 `harness, conversation_id`는 대상을 식별하고 `ok, appended, capture_error, capture_recovery`는 수집 결과를 설명한다. `capture.errors[].phase/state/error`도 같은 수집의 진단 자료다. 두 배열 길이를 무조건 합산하지 말고 실제 수집 지점에서 같은 실패를 한 번 센다.

`_observe → _complete → _progress`와 `_finish_reviews`에서는 계속 전체 정보를 쓴다. 저장용 사본을 만들 때 `core.ledger_append`가 붙이는 `rid, parents, at`도 호출자에게 돌려준다. 공용 저장을 줄이면서 호출자의 결과 형식까지 바꾸지 않는다.

### 결정 행과 기기 자료

| 종류 | 보존 이유 |
|---|---|
| `review` 141행 | `growth_reviews._review_locked`가 `key, candidate, outcome, target, reason, distillation, omitted_sources`를 기록한다. 완료 재검증, 보류 사유 전달, `growth_status.report`와 `provenance_query`의 출처·미인용 원본 확인에 사용한다. |
| `eviction_review` 18행 | `_apply_eviction`의 `of, outcome, target, reason, settlement`가 원본과 실제 처리 기록을 잇는다. 처리만 끝났거나 뒤에 보류한 경우를 구별한다. |
| `recheck_review` 12행 | `_apply_recheck`와 `rechecks._carry_reports`가 `key, node, target, node_state, target_state, recheck_head, outcome, reason, proposal`을 기록·이관한다. 보류·사용자 판단 요청과 변경 후 재선택의 근거다. |
| `person_review` 13행 | `person_synthesis.record, _reviewed, status`가 `key, outcome, seen`으로 검토 범위를 복원한다. 보존·무가치 판단만 진척이다. `targets, reason`은 판단 근거다. |
| `.osk/growth/days.jsonl` 52행 | `growth_daily._note_day`가 `day, at, state, batches, backlog, item_errors`를 쓴다. `_completed_since`는 시각·적체 여부로 중복 실행을 막고 `idle`은 날짜·실행 수·종료 이유로 정기 검토 공백을 센다. `usage_health`는 파일 유무도 구별한다. 항목 오류 합계는 해당 날짜에 대기열이 멈춘 원인을 해석할 때 쓴다. |
| `.osk/growth/runs/<manifest>/` 6,341파일 | 총 302,623,615바이트 중 stdout이 271,124,352바이트다. `prompt.txt`는 선택 입력과 피드백 범위, `stdout.txt`는 응답·재질문·계측·격리 근거다. `stderr.txt, argv.json`은 기기 진단용이다. `retry/, followup/`도 같은 실행에 속한다. 비공개 메타·조직 검토는 `_scratch`에서 끝내므로 원문을 새로 보관하지 않는다. |

`setup`과 세션 시작 훅도 `daily_status`의 실행 유무와 인계 가능 여부를 각각 사용한다. 단순한 조회 화면만 비교하면 설치 직후 실행, 재시작, 대화 종료 시 인계를 놓친다.
