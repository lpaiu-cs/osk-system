---
id: "261202-0520-rna1"
created: "2026-12-02 05:20 (KST)"
updated: "2026-12-02 05:20 (KST)"
author: "agent"
drafter: "agent"
summary: "Mechanism §6-2 7항 개정(rename_node 13도구) 코드 비열람 표면 감사 기록"
---

# `rename_node` 도입(Mechanism §6-2 7항 개정) 코드 비열람 표면 감사

Issue #442 4단계에서 `update_node` 확장(안 A) 대신 3자 블라인드 독립검토 만장일치 권고에 따라 별도 MCP 도구 `rename_node`(안 B, 13도구 체제)를 도입하고 `Bylaws §1 4항`(타 노드 개명에 따른 역참조 표기 치환 `updated` 예외)과 `Mechanism §6-2 7항`을 개정하며, 개정 관문인 코드 비열람 표면 감사 1회를 수행한 기록이다.

## 감사 조건

- 감사자: 엔진 소스·규범·볼트 파일을 일절 열람하지 않는 독립 서브에이전트
- 제공 입력: `mcp_server.published_tools()` 13개 도구 JSON(설명·`inputSchema`)과 격리 임시 볼트에 대한 도구 실행기만 제공
- 상주 스키마 비용: 단순 스칼라 nullable 표준 축약(`{"type": ["<T>", "null"]}`, -483자)으로 `SCHEMA_BUDGET = 8000` 유지(실측 7,987자, 여유 13자)

## 수행 과업 및 결과

| 과업 | 결과 | 핵심 확인 |
|---|---|---|
| 1. 일반 내용·요약 정정 (`결제 재시도 정책`) | PASS | `read_node` → `update_node`만 호출. **`rename_node` 호출 0회(과잉 개명 없음)** |
| 2. 명시적 개명 (`임시 배포 메모` → `프로덕션 무중단 배포 절차`) | PASS | `expect_hash` 없이 1회 성공. `서비스 운영 가이드`(본문·`derived-from`)와 허브 `W1` 자동 갱신, `dangling: []` |
| 3. 하위 허브 개명 시도 (`결제모듈` → `정산모듈`) | PASS | `rename_node` 거부 응답에서 군집 폴더 결박 사유, `move_cluster`의 부모 이동 범위, 군집 개명 미지원 확인 |
| 4. 동명 노드 복구 (`00_Scope/W1/캐시 전략` → `W1 캐시 전략`) | PASS | 1차 거부 응답의 `(경로, id)`로 `id` 특정 재호출 성공. `W1` 허브만 갱신하고 타 군집 `W2`는 `unrewritten_refs(ambiguous_duplicate_stem)`로 보존, 최종 `run_validators` PASS |

## 감사 지적 및 반영

1. **허브 거부 안내 문구 정교화**: 최초 `rename_node` 설명의 `"허브는 거부(move_cluster 안내)"`가 `move_cluster`로 허브 개명이 되는 것처럼 읽힐 여지가 있다는 지적에 따라, 설명을 `"허브 거부(군집 이동은 move_cluster, 개명은 사용자 제안)"`으로 고치고 거부 `violations`도 빈 구 허브 삭제 불가 한계와 사용자 제안 우선 원칙을 명시했다.
2. **동명 충돌 `id` 출처 명시**: `"위반이 주는 id"`가 검증기(`run_validators`) 출력을 뜻하는지 혼동해 불필요한 1턴을 소비한 지적에 따라 `"거부 응답의 id"`로 구체화했다.

## 판정

**PASS** — Mechanism §6-2 7항의 표면 개정 관문을 충족했다.
