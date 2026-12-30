# 조직 검토를 함께 진행할 때의 접수와 인계

> 설계와 구현 · 2026-12-30 · `v7-devel` · 변경 전 기준 `bff62de9`
>
> 현재 운용은 [조직 검토 안내](GROWTH-INTEGRITY.md)와 [Mechanism §9-4](../_governance/Mechanism.md#L1214)를 따른다.

**다른 사람이 같은 일을 맡아도 원문이 그대로인 구간의 판독은 살린다.** A와 B가 1–3번을 함께 맡았다고 하자. B가 1번을 판독하고 3번을 고쳐 인계한 뒤 A가 세 구간을 모두 제출한다. 엔진은 1번의 첫 사유를 보존하고 2번만 새로 기록한다. 3번은 본문이 바뀌었으므로 다시 읽을 대상으로 남긴다.

## 1. 해결할 문제

[변경 전 선택 기록](https://github.com/lpaiu-cs/osk-system/blob/bff62de9756abf7fe39d7626e839c07a91fcc9d9/_governance/_engine/osk/organization.py#L511)은 같은 작업을 다시 고르면 마지막에 선택한 구간만 남겼다. [접수](https://github.com/lpaiu-cs/osk-system/blob/bff62de9756abf7fe39d7626e839c07a91fcc9d9/_governance/_engine/osk/organization.py#L561)도 이 목록으로 모든 사람의 판독을 검사했다. 다음은 기준 커밋의 임시 보관함에서 확인한 사례다. 실제 발생 빈도를 측정하지는 않았다.

| 사건 | 변경 전 관측 | 변경 후 동작 |
|---|---|---|
| A가 읽는 중 더 긴 글이 생기고 B가 그 글을 맡음 | 원문이 그대로인 A의 세 구간이 모두 제외됨 | A에게 제시한 세 구간을 받는다. |
| B가 1번을 판독한 뒤 A가 1–3번을 제출 | 1번 사유가 바뀜 | 2·3번만 추가한다. |
| B가 링크를 유지하기로 한 뒤 A가 빈 목록을 제출 | 사유가 사라지고 다시 미결이 됨 | 해당 링크가 그대로면 사유를 보존한다. |
| 사용자가 기본 위치를 바꾼 뒤 이전 검토 응답이 다시 도착 | 기본 위치가 과거 값으로 돌아감 | 달라진 설정만 건너뛴다. |

프로젝트·도메인·사용자상에 같은 규칙을 쓴다. [선의의 검토자](../_governance/Constitution.md#L22)가 동시에 작업하거나 응답을 다시 보내도 유효한 판단을 보존하고 수정한 구간을 다음 검토자에게 넘긴다. 같은 글을 두 번 읽거나 달라진 설정을 다시 확인하는 비용은 감수한다. 파일 편집·이동과 승인 절차, 허브 분화와 통합의 판단은 이 설계의 범위 밖이다.

## 2. 작업과 배정

**작업**은 한 범위에 남은 일을 여러 번에 걸쳐 마칠 때까지 이어진다. **배정**은 그중 한 사람이 실제로 받은 몫이다. 같은 작업에 여러 배정이 공존한다. B에게 새 번호를 발급해도 A의 번호와 판독은 그대로 둔다.

[시작 안내](../_governance/_engine/scripts/hooks/claude_session_start.py#L534)와 [대화 통합](../_governance/_engine/osk/integration.py#L902)에는 후보 범위와 남은 양, 분실 수, 시작 명령을 한 줄로 싣는다. 훅 안내의 표시 이력은 추적하지 않는다. MCP·상태 조회, `--preview`와 [후보 계산](../_governance/_engine/osk/organization.py#L470)은 읽기 전용이다. 아래 두 경로만 변경 잠금 안에서 [실제 선택](../_governance/_engine/osk/organization.py#L502)을 등록하고 지침과 메모를 준다.

| 실제 선택 | 제출할 때 식별하는 값 |
|---|---|
| [CLI](../_governance/_engine/osk/cli.py#L347)의 `organization plan --scope W1` | 최초 배정 번호인 `ticket`으로 제출한다. 범위와 작업 키는 등록된 배정에서 읽는다. |
| [자동 실행](../_governance/_engine/osk/growth.py#L1041)의 최종 선택 | 기존 `manifest`와 작업 `key`의 쌍이 배정 번호다. [수동 중간 접수](../_governance/_engine/osk/growth_reviews.py#L417)와 자동 최종 응답이 같은 배정을 쓴다. |

### 기기별 조직 검토 파일에 남기는 값

| 위치 | 필요한 정보와 용도 |
|---|---|
| `plans[scope]` | 최근 작업 키, 마지막 실제 선택 시각, 종료 여부, 인계 메모. 다음 선택의 순서와 작업 키를 정한다. |
| `assignments[ticket]` | 범위, 작업 키, 발급 시각, 제시한 구간 ID(`review_units`), 당시 범위 전체 구간 ID(`base_units`). 자동 배정은 중간 제출을 포함해 접수했는지도 표시한다. |
| `coverage`, `handoff` | 구간 ID별 첫 판독 사유와 최초 인계 시각. 글이 이동해도 이어받는다. |
| `intentional` | 현재도 유효한 개별 Link 유지 사유. |
| `locations`, `moves` | 글 ID별 마지막 확인 범위와 기존 이동 복구 자료. |
| `reviewed_bindings` | 프로젝트별로 검토한 연결의 기록 ID. |

배정에는 본문·요약·목차·파일 해시나 요청별 응답을 복사하지 않는다. 배정 번호로 원래 제시한 구간을 찾을 수 있다. 열람 여부와 판단의 타당성은 검토자가 책임진다.

**작업 키**는 남은 일을 다 처리할 때까지 유지해 [정체 횟수](../_governance/_engine/osk/growth_plan.py#L442)를 이어 간다. 최초 키는 [기존 방식](../_governance/_engine/osk/organization.py#L191)을 쓴다. 작업이 끝난 뒤 새 일이 생기면 직전 키와 현재 파일 버전을 함께 해시해 뒷부분만 바꾼다. 매번 `organization:` 또는 [`organization:person:`](../_governance/_engine/osk/growth_plan.py#L485) 접두사를 유지한다. 그래야 사용자상 전용 실행과 [중지 확인](../_governance/_engine/osk/growth.py#L340)이 계속 적용된다.

**배정 기한**은 발급 시각부터 7일(168시간)이다. 조회·접수로 연장하지 않는다. 기한이 지난 번호는 즉시 거절하고 행은 다음 배정 등록 때 함께 지운다. 이때 판독·유예·링크 사유·이동 복구 자료는 지우지 않는다. 자동 제출은 원래 실행 계획과 로컬 배정이 모두 있어야 한다.

## 3. 한 번의 제출로 판독과 인계를 처리한다

[CLI](../_governance/_engine/osk/organization.py#L586)와 [자동 응답](../_governance/_engine/osk/growth.py#L286)은 아래 형식을 공유한다. 자동 응답의 조직 항목에는 `ticket` 자리에 `key`를 쓰고 실행기가 `manifest`를 결합한다.

```json
{
  "ticket": "T",
  "checked": [{"unit": "U", "reason": "두 예외 모두 같은 조건에서 성립한다."}],
  "intentional": [{"id": "X", "relation": "Link", "ref": "후속 질문", "resolution": "dangling", "reason": "아직 쓰지 않은 후속 글을 가리킨다."}],
  "memo": "다음 검토에서 예외가 적용되는 기간을 확인해 주세요."
}
```

기존 변경 잠금 안에서 등록된 배정을 찾는다. 번호가 유효하지 않거나 목록을 읽을 수 없으면 해당 조직 제출을 거절한다. 항목별로 판단을 반영하고 5절에 따라 완료 여부를 계산한 뒤 로컬 상태를 한 번에 저장한다. [다른 큐](../_governance/_engine/osk/growth_reviews.py#L255)의 형식은 유지한다. 조직 항목의 옛 `outcome`·`after`·최상위 `reason`은 무시하고 알린다.

### 판독과 링크

- `checked`에는 배정한 `review_units` 중 지금도 유효한 [구간 ID](../_governance/_engine/osk/organization.py#L54)만 받는다. **처음 받은 유효한 사유가 남는다.** 한 제출 안의 중복도 같은 방식으로 처리한다. 판독·링크·연결 판단마다 `reason`을 적는다. 사유가 없거나 대상이 달라진 항목만 `skipped`에 이유와 함께 돌려준다.
- 글 ID·본문·같은 내용의 출현 순서가 구간을 식별하며 첫 구간은 요약도 포함한다. [문단 경계](../_governance/_engine/osk/organization.py#L38)가 밀리면 수정하지 않은 뒷문장도 다른 구간에 걸칠 수 있다. 사라진 ID는 ‘본문 또는 구간 경계 변경’으로 알린다.
- **Link의 유지 여부는 지금 그 글에 있는 참조로 판단한다.** `intentional`의 `id`, `relation`, `ref`, `resolution`이 배정 범위의 현재 미해결 Link와 같아야 한다. 글을 나눠 새로 만든 글의 Link도 대상이다. 검토할 때 본 `resolution`이 빠지면 그 항목만 제외한다. [Link의 분류](../_governance/_engine/osk/topology.py#L177)는 이 값으로 정해지므로 `issue`를 따로 받지 않는다. 기존 사유는 같은 Link가 남아 있는 동안 보존한다. [미해결 PE](../_governance/Mechanism.md#L1284)는 유지 사유로 닫지 못한다.
- 글이 W1에서 W2로 옮겨져도 판독·유예·링크 사유는 해당 글에 남는다. 늦게 온 판독은 [전체 색인](../_governance/_engine/osk/graph.py#L391)에서 배정 구간을 찾아 현재도 [검토 대상](../_governance/_engine/osk/organization.py#L131)이면 받는다. W2의 새 링크 판단은 W2에서 맡는다. W1에서 빠졌다는 이유로 기록을 지우지 않는다. 해당 글을 확인해 사라진 구간과 사라지거나 상태가 달라진 링크의 기록만 정리한다.

[파일 버전](../_governance/_engine/osk/organization.py#L546)이 달라졌다면 `organization plan --preview --ticket T`로 원래 구간을 다시 찾는다. 그대로인 구간은 현재 위치와 파일 해시를, 나머지는 제외 사유를 받는다. [다음 후보](../_governance/_engine/osk/organization.py#L451)를 다시 뽑지 않는다. 최초 번호로 제출하고, [자동 작업자](../_governance/_engine/osk/growth.py#L97)도 현재 원문을 확인하지 못한 구간은 판독에서 뺀다.

### 수정한 구간과 인계 메모

**인계할 구간**은 배정 뒤 새로 생겨 아직 판독하거나 넘기지 않은 구간이다. 현재 범위의 구간 ID에서 `base_units`, `coverage`, `handoff`에 있는 ID를 뺀다. 접수할 때 그 구간에만 [12시간 유예](../_governance/_engine/osk/organization.py#L631)를 건다. 최초 시각을 유지하므로 재전송으로 연장되지 않는다. 유예가 지나면 다시 배정할 수 있고, 판독이 끝나면 유예 기록을 걷는다. `derived-from`만 고쳐 본문 구간이 그대로면 유예가 생기지 않는다. 다른 사람이 새로 쓴 구간도 함께 유예될 수 있다.

**`memo`는 다음 사람이 참고할 짧은 인계문이다.** 현재 작업에 서로 다른 문구만 모은다. A가 Y에 관한 메모를 쓰고 B가 X에 관해 써도 두 문구가 모두 남는다. 같은 문구를 다시 제출하면 한 번만 보여 준다. 생략하거나 비워도 지우지 않는다. 수동·자동 제출 모두 같다. 이미 해결한 내용이 함께 보일 수 있으므로 남은 일은 현재 파일에서 확인한다.

작업을 끝낸 마지막 제출에도 메모가 있을 수 있다. 같은 범위의 다음 작업에서 **첫 실제 배정에 이전 메모를 한 번 싣고** 그 배정을 등록하면서 비운다. 미리보기로 소진되지 않는다. 첫 검토자가 중단해도 열람이나 재전달을 추적하지 않는다. 메모는 완료와 진척에 영향을 주지 않는다. 장기 보존이 필요한 판단은 해당 글이나 판독 사유에 남긴다. 폴더 이름이 수동으로 바뀌면 글에 묶인 판독과 링크 사유는 이어지지만 범위의 메모는 자동 이전하지 않는다.

**늦은 제출**에서도 유효한 개별 판단을 받는다. 이미 새 작업이 시작됐다면 옛 배정으로 새 작업의 메모·유예·종료 표시를 바꾸지 않는다. 저장에 성공한 뒤 현재 상태와 남은 구간 수, 분실 ID, 건너뛴 항목을 돌려준다.

## 4. 프로젝트 설정은 쓰기 직전에 확인한다

프로젝트의 기본 저장 위치는 다른 범위의 검토자도 바꿀 수 있다. 그래서 배정 번호만으로 예전 판단을 적용할 수는 없다.

[검토 안내](../_governance/_engine/osk/organization.py#L819)와 [`routing show`](../_governance/_engine/osk/cli.py#L400)는 정본 프로젝트의 [현재 연결](../_governance/_engine/osk/routing.py#L122)마다 **마지막으로 연결하거나 기본 위치로 지정한 행의 ID**(`bind_rid`)를 보여 준다. [저장소 소유 정보만 되풀이하는 행](../_governance/_engine/osk/routing.py#L278)은 이 ID를 바꾸지 않는다.

`organization review`의 `bindings`에 `project`, `scope`, `bind_rid`, `action`, `reason`을 넣는다. 재전송할 때도 처음 본 값을 쓴다. 자동 작업자의 응답에는 이 항목을 추가하지 않는다.

| 판단 | 같은 연결 ID일 때 처리 |
|---|---|
| `keep` | 해당 연결을 검토했다고 기록한다. |
| `unbind` | 그 위치만 해제한다. 폴더가 없어도 가능하다. |
| `primary` | 이미 연결된 폴더가 있고 기본 위치가 비어 있을 때만 지정한다. [동시 지정이 갈린 상태](../_governance/_engine/osk/routing.py#L147)는 미확정으로 알린다. |

- 한 위치에 상충하는 판단이 있거나 한 프로젝트에 기본 위치를 여럿 제안하면 그 프로젝트의 설정 판단만 건너뛰고 이유를 알린다. 해제 후 지정 순서로 적용한다. [대장에 쓸 때](../_governance/_engine/osk/core.py#L798) `expect`로 해당 연결과 지정 조건을 다시 확인한다. 이미 바뀐 대상은 쓰지 않고 현재 상태를 알린다. 나머지 판독은 받는다. 대장 손상·입출력 오류는 실패로 보고하고 로컬 상태를 저장하지 않는다. 이미 쓴 대장 행은 남으므로 재전송 때 같은 조건으로 확인한다.
- [배정 없이 검토할 때](../_governance/Mechanism.md#L1263)도 `routing keep`·`routing unbind` 안내에 `--bind-rid`를 채워 준다. `--bind-rid` 없이 직접 실행할 때는 [단말에서 현재 대상을 확인](../_governance/_engine/osk/cli.py#L25)한다. 비대화형 검토에는 ID가 필요하다.
- [미확인 연결](../_governance/_engine/osk/organization.py#L782)을 찾을 때도 같은 ID를 쓴다. 유지한 ID와 새로 지정한 행의 ID를 검토한 집합에 더하고 더 이상 유효하지 않은 ID를 뺀다. 연결 수가 같아도 교체를 알 수 있다. 사용자가 같은 위치를 다시 지정하면 한 번 더 확인할 수 있다.

**보장 범위는 쓰는 순간 대장에 보이는 변경까지다.** 대상 ID를 공유 대장에 복사하거나 병합 때 검토 판단을 다시 평가하지 않는다. 두 기기가 서로의 변경을 보기 전에 같은 위치를 각각 연결해도 [기존 라우팅 규칙](../_governance/Mechanism.md#L706)으로 병합한다. [사용자 지정](../_governance/_engine/osk/cli.py#L404)과 [대화 검토의 소속 판정](../_governance/_engine/osk/conversation_review.py#L188)도 그대로 둔다.

## 5. 범위의 완료와 한 실행의 진척

### 현재 범위에서 할 일

[현재 남은 판독 구간](../_governance/_engine/osk/organization.py#L427), 빈 본문, 목차 문제, 미해결 참조와 이어서 처리할 수 있는 이동을 한 번 구한다. 이미 유효한 유지 사유가 있는 Link는 미결에서 뺀다.

| 남은 일 | 반환 상태 | 처리 |
|---|---|---|
| 지금 맡길 일이 있음 | `pending` | 본문 구간이 없어도 링크·목차 등을 배정한다. |
| 유예 중인 구간만 남음 | `handoff` | 기다리며 작업 키를 유지한다. |
| 할 일이 없고 분실만 남음 | `resolved` | 작업을 끝내고 분실을 별도로 알린다. |
| 할 일도 분실도 없음 | `complete` | 작업을 끝낸다. |

이 네 값은 현재 자료에서 계산한다. 실제 선택이나 접수 때 `resolved` 또는 `complete`인 범위는 다음 작업 키를 구별할 수 있도록 종료를 표시한다. 조회와 실행 집계는 이를 따로 기록하지 않는다. 그사이 새 일이 생기면 이전 작업으로 이어질 수 있다.

**분실은 다시 배정해도 해결되지 않는다.** 선택·접수 때 확인한 글의 마지막 범위를 `locations`에 남긴다. 옮긴 글은 [전체 색인](../_governance/_engine/osk/organization.py#L396)의 현재 위치를 따른다. 보관함 어디에도 없을 때만 마지막 범위에 한 번 센다. [현황](../_governance/_engine/osk/growth_status.py#L174)에서 범위별 수를, 계획에서 `missing_ids`를 보여 준다. 분실만 남아 검토 후보에서 빠져도 기존 [일일 상태 점검](../_governance/_engine/osk/usage_health.py)이 같은 수를 시작 안내에 올린다. 자동 검토가 켜져 있거나 대화 통합이 실행되지 않아도 이 경로를 쓴다.

- [이동 도중](../_governance/_engine/osk/organization.py#L99) 글이 사라지면 출발지를 단서로 이동 기록을 남기고 분실만 센다. 다시 나타나면 [도착한 항목](../_governance/_engine/osk/organization.py#L66)을 정리하고 남은 이동을 이어간다.
- [승인 삭제](../_governance/_engine/osk/node_moves.py#L760)·[반려](../_governance/_engine/osk/approval_acts.py#L563)·[경유 글 폐기](../_governance/_engine/osk/node_moves.py#L819)로 실제 없어진 ID만 `locations`와 이동 목록에서 뺀다. 제거에 실패한 글, 반려로 복원한 글, 같은 묶음의 나머지 글은 계속 추적한다. [추적 해제](../_governance/_engine/osk/organization_store.py#L88)에 필요한 저장 처리를 [저장 계층](../_governance/_engine/tests/test_architecture.py#L35)에서 공유해 반려가 상위 검토 모듈을 호출하지 않게 한다.
- 다른 기기나 외부 편집기의 삭제는 복구 전까지 분실로 보일 수 있다. 사라진 폴더를 건너뛰고 다른 후보를 고른다. [비활성 사용자상](../_governance/_engine/osk/organization.py#L131)은 제외한다. 접근 오류나 [불완전한 색인](../_governance/_engine/osk/organization.py#L124)은 분실로 간주하지 않는다.

### 자동 실행에서 응답이 더 필요한가

[실행 계획](../_governance/_engine/osk/growth.py#L34)에 실린 **배정 당시 미결이었던 항목**만 대조한다. 제시한 구간·빈 글은 각각의 ID, 참조는 글 ID·관계·참조, [목차](../_governance/_engine/osk/organization.py#L176)는 허브와 대상 글의 ID 및 문제 종류(누락·우회), 이동은 이동 키와 글 ID로 비교한다. 허브가 아예 없으면 그 폴더 한 건이다. 이미 유지하기로 한 Link는 처음부터 빼고, 같은 참조가 여전히 미결이면 상태만 바뀌어도 해결로 세지 않는다.

**원래 구간이 사라졌어도 인계가 남아 있을 수 있다.** 같은 글에서 배정 뒤 생긴 구간에 3절의 인계가 아직 필요하면 그 수정은 미결이다. 그 글의 새 구간마다 판독이나 인계 기록이 있으면 해결로 센다. 글이 짧아져 검토 구간이 없어졌다면 인계할 것도 없다. 분실·확인된 제거·범위 밖 이동으로 대조할 수 없는 항목은 해결과 잔여 양쪽에서 뺀다. 맡은 이동의 실제 도착은 해결로 센다.

어느 큐에든 [맡은 일이 남아 있으면](../_governance/_engine/osk/growth_reviews.py#L616) 기존 응답 검사와 재시도를 유지한다. 예를 들어 세 구간을 모두 고쳤어도 새 구간을 넘기기 전에 최종 응답을 읽지 못했다면 [기존 재시도 조건에 따라 다시 묻는다](../_governance/_engine/osk/growth.py#L753). 끝내 인계하지 못하면 실행은 미완료다. 모든 큐에서 제출할 일이 없어졌다면 다시 묻지 않는다. 이때도 읽을 수 있는 정상 응답은 접수한다. 작업자 실패나 보관함 오류는 그대로 보고한다.

### 이번 실행에서 무엇이 진척됐는가

[집계](../_governance/_engine/osk/growth.py#L450)는 다음 순서로 한 번 한다. 별도 진척 목록이나 작업자별 기여 기록은 두지 않는다.

1. 이 배정에서 접수한 적이 있고 비교 대상 중 하나라도 해결됐으면 진척이다. 같은 목차의 누락 5건 중 3건을 고쳐 제출한 경우도 포함한다. 다른 사람의 수리가 일부 포함될 수 있다.
2. 그 외에 맡은 일이 남지 않았으면 [실행 완료](../_governance/_engine/osk/growth.py#L853)를 막지 않고 진척·무진척 양쪽에서 뺀다. 다른 사람이 먼저 끝낸 일로 [당일 제외](../_governance/_engine/osk/growth_daily.py#L271)나 정체 횟수를 늘리지 않는다.
3. 나머지는 무진척이다.

부분 진척이 있어도 위의 인계 실패를 실행 성공으로 바꾸지 않는다. 집계부터 [실행 결과 기록](../_governance/_engine/osk/growth.py#L1091)까지 같은 변경 잠금을 쓴다. 이후 늦은 제출은 받아도 끝난 실행의 집계를 다시 쓰지 않는다.

## 6. 기존 자료와 회귀 검사

[기기별 상태 파일](../_governance/_engine/osk/organization_store.py#L58)에서 `plans`의 키가 작업에서 범위로 바뀐다. 두 형식을 명확히 구분하려고 새 버전을 v2로 표시한다. v1은 읽을 때 변환하고 이동·삭제를 포함한 첫 정상 쓰기 때 기존 잠금 안에서 저장한다. 기존 이동 복구 자료는 그대로 잇는다. 조회만으로 파일을 바꾸거나 옛 배정 번호를 소급 발급하지 않는다. 이후 구버전으로 돌아가 새 상태를 사용하는 경로는 지원하지 않는다.

- [옛 계획](../_governance/_engine/osk/organization_store.py#L30)에서 범위별 최근 키와 선택 시각을 잇는다. 같은 키의 완료만 종료로 읽고 [보류 사유](../_governance/_engine/osk/organization_store.py#L33)는 해당 작업의 메모로 가져온다. 글의 현재 위치가 없으면 마지막으로 선택한 범위를 쓴다.
- 구간별 첫 판독 사유와 최초 유예 시각을 보존하고 판독된 구간의 유예는 뺀다. [옛 링크 사유](../_governance/_engine/osk/organization_store.py#L48)는 같은 글·관계·참조가 여전히 미해결 Link일 때 현재 `resolution`을 최초 기준으로 삼는다. 검토 당시 상태는 알 수 없다.
- 옛 `bindings_seen`의 숫자만으로 검토한 대상을 추정하지 않는다. 검토 이력이 없거나 개수만 남은 프로젝트는 첫 설정 제출 직전의 기본 위치만 초기 집합에 넣는다. 나머지는 한 번 더 확인할 수 있다.

[코드 규범](CODE-STANDARD.md#L141)에 따라 기존 검사에 재현 사례를 먼저 추가하고 임시 보관함에서 검증했다. [조직 검토 안내](GROWTH-INTEGRITY.md#L21)와 [Mechanism §9-4](../_governance/Mechanism.md#L1248)에도 같은 규칙을 반영했다.

| 단계 | 통과해야 할 사례 |
|---|---|
| [선택·승계](../_governance/_engine/tests/test_organization.py) | 조회만으로 배정이 바뀌지 않는다. 구형 보류와 판독을 보존하고 종료 때 남긴 메모를 다음 작업 첫 배정에만 싣는다. 새 작업도 사용자상 접두사를 유지한다. 만료된 번호는 등록 전에도 거절한다. |
| 판독·링크·메모 | 1절의 동시 제출과 재전송, 중복 구간, 구간 경계 변경, 같은 범위에서 나눈 새 글의 Link, 상태 누락·변경, 이동 후 사유 보존을 확인한다. 메모 X·Y·X는 두 문구만 남긴다. |
| [설정](../_governance/_engine/tests/regression/write.py#L779) | 해제 후 재연결, 사용자 재지정, 중간 쓰기 실패 뒤 재전송에서 새 설정을 보호한다. 소유 정보만 추가되면 원래 판단이 여전히 유효하다. |
| [분실과 이동](../_governance/_engine/tests/test_organization.py#L104) | 이동 중 한 글을 반려하면 해당 글만 뺀다. 분실만 남아도 자동 검토 설정과 무관하게 현황과 일일 점검에 표시하고 반복 배정하지 않는다. |
| [자동 실행](../_governance/_engine/tests/growth_cases/packets.py#L307) | 전부 수정한 직후 읽히지 않은 응답과 이미 인계된 경우를 구별한다. 부분 수리, 다른 사람의 완료, 중간 접수 뒤 최종 응답의 진척을 확인한다. |
