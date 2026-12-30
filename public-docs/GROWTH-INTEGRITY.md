# 참조와 군집 조직의 지속 검토

지식을 저장한 뒤에도 잘못된 주소와 낡은 허브가 남을 수 있다. 저장 성공만으로 정돈을 완료 처리하지 않고, 기존 통합 훅과 성장 실행이 신호가 있는 Scope를 검토한다 — 허브 배선 문제, 미해결 참조, 옮기다 만 것, 본문이 빈 지식 노드, 고른 뒤 저장소에서 사라진 노드, 긴 노드(본문 12,000자, 입구 노드는 6,000자 초과)의 구간이다. 신호가 없으면 끝난 것이고, 신호와 무관한 쓰기는 다시 열지 않는다. 짧은 본문이 맞는지는 보존할 때의 판단과 재검토가 맡는다.

## 저장과 정돈

- 쓰기 응답의 `reference_review`는 미해석 Link·PE, 원료를 향한 항해, 없는 raw 라운드를 구분한다. 저장은 보존 우선으로 완료하고 미결 항목은 파일에서 다시 발견한다.
- 노드 주소는 정확한 제목 또는 지원되는 ID다. vault 원료는 루트 기준 경로와 실재하는 라운드, 외부 레포 문서는 확인한 URL을 사용한다. 가짜 빈 노드로 미해석 근거를 닫지 않는다.
- 통합 훅은 자기 Scope만 안내한다. 별도 성장 실행은 신호가 있는 Scope를 제한된 수만큼 순환한다. 정돈은 기존 본문을 읽고 구조 유지·입구 통합·하위 군집 분화 중 선택한다. 개수 임계값이나 모델 실행기를 추가하지 않는다.
- 같은 Scope의 배치는 시행령 §3의 상시 위임 범위다. 보호영역·최상위 군집 신설·경계 이동은 기존 규율을 따른다.

## 완료와 재개

```powershell
$env:OSK_VAULT_ROOT = (Get-Location).Path
$env:PYTHONPATH = '_governance/_engine'
& .venv/Scripts/python.exe -m osk.cli organization plan --scope <scope>
& .venv/Scripts/python.exe -m osk.cli organization plan --preview --ticket <ticket>
```

실제로 검토를 시작할 때 `plan --scope`를 실행한다. 같은 범위를 여러 사람이 맡아도 각자 처음 받은 `ticket`을 쓴다. 번호는 7일간 유효하다. `--preview`는 배정하지 않는다. `read_node`의 `view_hash`와 계획의 `expect_view_hash`가 다르면 두 번째 명령으로 원래 구간의 현재 위치를 다시 확인한다. 판독한 구간만 아래 형태의 UTF-8 JSON으로 `organization review`의 표준 입력에 보낸다.

```json
{"ticket":"<최초 배정 번호>","checked":[{"unit":"<구간 ID>","reason":"두 조건에서 결론이 유지된다."}],"intentional":[],"memo":"다음에는 예외 기간을 확인해 주세요."}
```

유효한 구간의 첫 사유를 보존하고 바뀐 구간은 `skipped`로 돌려준다. 수정한 경우에도 제출해야 새 구간을 다음 검토자에게 넘긴다. 인계한 구간은 처음부터 12시간 뒤 다시 배정할 수 있다. 같은 작업의 인계문은 중복을 빼고 모아 다음 작업 첫 배정에 한 번 더 보여 준다. 장기 판단은 글이나 판독 사유에 남긴다.

남은 배선 문제·미해결 참조·이동·빈 본문·판독 구간으로 상태를 계산한다. 지금 맡길 일이 있으면 `pending`, 유예 구간만 남으면 `handoff`, 분실만 남으면 `resolved`, 모두 끝났으면 `complete`다. 분실은 현황과 일일 점검에 범위별로 표시하며 계획의 `missing_ids`에서 확인한다. 상위 허브가 하위 구성원을 계속 직접 나열하면 재검토한다. 일반 노드의 교차 Link는 허용한다. 탐색 질문이나 의도된 원료 Link는 `intentional`에 `{id,relation:"Link",ref,resolution,reason}`을 남긴다. 현재 글과 해석 상태가 일치해야 하며 PE에는 적용하지 않는다.

프로젝트 연결의 유지·해제·기본 위치 지정은 `routing show --project <project>`가 보여 준 `bind_rids`에서 해당 범위의 ID를 쓴다. `bindings`에 `{project,scope,bind_rid,action,reason}`을 넣거나, 별도 검토에서는 `routing keep` 또는 `routing unbind`에 `--project`, `--scope`, `--bind-rid`, `--reason`을 준다. 재전송에는 처음 본 ID를 그대로 쓴다. 변경된 연결은 다시 검토한다.

자동 응답은 `ticket` 대신 배정된 `key`와 실행 묶음의 `manifest`를 쓴다. 프로젝트 설정은 자동 응답에 넣지 않는다. 완료 여부를 직접 선언하지 않는다. 이 검사는 의미 보존을 증명하지 않는다. 짧지만 틀린 본문, 근거와 무관한 주장, 부적절한 분화는 에이전트의 판독과 별도 평가 대상이다.

`move_nodes`는 실행 전 전부 검사하지만 여러 파일 이동은 하나의 트랜잭션이 아니다. I/O 중단 시 이동 의도와 이미 옮긴 항목·남은 항목을 보존한다. ID의 현재 위치를 확인해 남은 작업만 이어가고 `hub_links` 양쪽을 반영한다.

증류 영수증의 역사적 원료·대상 기록은 변경하지 않는다. 영수증은 그 증류가 더하거나 바꾼 문단(목록이면 항목 하나씩, 제목은 줄 하나씩)에 결속하고, 쓰기와 ACK가 출처·대상·출처 링크·허브를 실제 파일로 확인한다. 결론이 제목에만 있을 수 있어 제목도 단위이고, 표식(`#`)을 떼고 재므로 단계만 바꾼 것은 그대로 둔다. 이 결속 이전에 만든 영수증은 노드 파일 전체에 결속한 그대로 확인한다.

ACK 뒤에는 구조 신호 세 가지만 본다. 대상 노드가 남았는가, 같은 최상위 군집에 있는가, `derived-from`이 출처를 아직 다는가. 걸려도 대화 검토를 다시 열지 않고 `review_status`의 `structure`와 `growth status`의 `preservation`에 보고한다. 문단 편집·허브 이동·scope 기억 정리는 보존을 무르지 않는다. 저장 기록은 append-only라 출처 라운드는 바뀌지 않는다. 정정은 예외이고, 정정하는 쪽이 `integration reopen`으로 그 라운드를 읽은 검토를 다시 연다. 조직 점검 오류는 기존 대화 통합 안내를 삼키지 않는다.

## Obsidian 지식 그래프

Obsidian 기본 그래프는 내부 링크로 연결된 Markdown을 그린다. 구판 raw의 Markdown 형식은 원문 보존 형식이며 OSK 노드라는 뜻이 아니다.

```powershell
& .venv/Scripts/python.exe _governance/_engine/scripts/configure_obsidian_graph.py --vault-root .
& .venv/Scripts/python.exe _governance/_engine/scripts/configure_obsidian_graph.py --vault-root . --apply
```

첫 명령은 미리보기다. 적용은 `.obsidian/graph.json`의 검색식·미해석 대상 표시·태그 표시만 바꾸고 기존 바이트 백업과 적용 후 hash를 남긴다. Scope·Domain·Person 안의 `id`·`summary` 보유 문서를 투영하고 `_` 경로의 원료를 제외한다. 기존 확대·색상·고립 노드 표시 등은 유지한다. 파일 자체나 일반 검색의 제외 목록은 바꾸지 않는다.

이는 노드 계약 전체 검사나 dangling 수리를 대신하지 않는다. 원료를 도표에서 감추는 것과 실제 주소를 고치는 것은 각각 검증한다. 설정 파일 적용과 실제 Obsidian 화면 확인도 별개로 보고한다.

## 검증 경계

격리 vault의 경계 시험과 실제 MCP를 사용하는 독립 에이전트 실험을 구분한다. 대화→Scope와 다음 독립 세션의 Scope→Domain에서 실제 본문 판독·변경·근거 배선·후속 재사용을 확인해야 성장 증거다. 명시적으로 요청한 백테스트는 자연 발생한 훅 실행의 자율성 증거로 세지 않는다.

