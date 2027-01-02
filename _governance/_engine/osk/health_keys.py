"""Stable identities for health failures across the v6.2 Korean and v6.3 English reports.

Old updaters compare the original wire strings byte for byte. Keep both spellings here,
scoped to a check. Only the template identifies a rule; its arguments are opaque data.
Unknown diagnostics compare verbatim. Never translate arbitrary substrings of user input.
"""
from __future__ import annotations

import re

from . import layout

# Permanent check ID -> (legacy label, current label).
_CHECKS = {
    "node": ('노드 계약', 'Node contract'),
    "layout": ('공간 배치·`_` 규칙', 'Space layout and `_` rule'),
    "raw": ('raw 저장 경계', 'raw storage boundary'),
    "legacy": ('옛 형식', 'Legacy formats'),
    "topology": ('참조 위상', 'Reference topology'),
    "dup": ('동명 노드 중복', 'Duplicate node names'),
    "dangling": ('미해석 참조 경고', 'Unresolved reference warnings'),
    "rechecks": ('근거 재검토 후보', 'Evidence recheck candidates'),
    "approval": ('승인 기록부', 'Approval ledger'),
    "ledger": ('대장 JSON 무결', 'Ledger JSON integrity'),
    "rid": ('대장 rid 유일·형식', 'Ledger rid uniqueness and format'),
    "delegation": ('위임 3요건', 'Three delegation requirements'),
    "filter": ('비밀값 필터 양성/음성', 'Positive and negative tests for the secret filter'),
    "patterns": ('비밀값 패턴이 규범과 동치', 'Secret patterns match the specification'),
    "integrity": ('승인 기록부 정합(stale·승인본 해석)', 'Approval ledger integrity (stale regions and approved snapshot resolution)'),
    "approval_schema": ('승인 대장 스키마', 'Approval ledger schema'),
    "eviction": ('퇴출 기록부 스키마', 'Eviction ledger schema'),
    "provenance": ('출처 원장 스키마', 'Provenance ledger schema'),
    "case": ('사건 파일 헤더', 'Case file headers'),
    "disposition": ('사건 처분', 'Case disposition'),
    "secrets": ('인용 기록·_scope_memory 비밀값 미기록', 'No secrets recorded in citation records or _scope_memory'),
    "conflict": ('정합성 검사(충돌 후보 없음)', 'Consistency check (no conflict candidates)'),
    "surface": ('외부 표면 계약(도구 목록·권위 비노출)', 'External interface contract (tool list and prohibition on exposing authority operations)'),
    "lint": ('표면 린트(스키마 건전·가르침)', 'Interface lint (schema validity and usage guidance)'),
    "guide": ('운용 안내문 대조(도구 목록·CLI 표)', 'Setup guide cross-check (tool list and CLI table)'),
    "hub": ('군집 허브 노드', 'Cluster hub nodes'),
    "evidence": ('근거 절', 'Evidence section'),
    "three_col": ('구형 3칸 관측 줄', 'Legacy three-column observation lines'),
}
CHECK_NAMES = {old: new for old, new in _CHECKS.values()}
_LABELS = {label: (code, lang) for code, labels in _CHECKS.items() for lang, label in enumerate(labels)}

# Permanent rule IDs and the complete diagnostic formats, including the subject.
_RULES = {
    "node": {
        "order": ('{}: 필드 순서 위반: {}', '{}: Fields are out of order: {}'),
        "id_format": ('{}: id 형식 위반: {}', '{}: Invalid id format: {}'),
        "date_mismatch": ('{}: id·created 시간 정합 위반: {} vs {}', '{}: Date mismatch between id and created: {} vs {}'),
        "summary_blank": ('{}: summary 부재·공백 (내용을 한 줄로 축약해야 한다)',
                          '{}: summary is missing or blank — summarize the content in one line'),
        "author": ('{}: author는 user 또는 agent: {} (Mechanism §2 4항)',
                   '{}: author must be user, agent, unknown, or a model name: {} (Mechanism §2(4))'),
        "drafter_count": ('{}: drafter는 대표 기초자 하나(단수)', '{}: drafter must identify exactly one lead drafter'),
        "duplicate_field": ('{}: frontmatter 중복 필드: {}', '{}: Duplicate field in frontmatter: {}'),
        "missing_field": ('{}: 필수 필드 누락: {}', '{}: Missing required field: {}'),
        "extra_field": ('{}: 계약 외 필드: {}', '{}: Field not defined in the contract: {}'),
        "timestamp": ('{}: {} 시각 형식 위반: {}', '{}: Invalid timestamp format in {}: {}'),
        "summary_length": ('{}: summary {}자 (한도 80)', '{}: summary is {} characters long (limit 80)'),
        "summary_link": ('{}: summary에 Link·Predicate Edge 금지',
                         '{}: summary must not contain a Link or Predicate Edge'),
        "summary_lines": ('{}: summary는 물리적 한 줄이어야 한다', '{}: summary must be a single physical line'),
        "drafter_prefix": ('{}: drafter는 접두 없는 모델명: {} (Mechanism §2 4항)',
                           '{}: drafter must be a model name without a prefix: {} (Mechanism §2(4))'),
        "drafter_host": ('{}: drafter는 하네스명이 아니라 모델명: {}',
                         '{}: drafter must be a model name, not a harness name: {}'),
        "self_reference": ('{}: {}가 자기 자신을 가리킨다', '{}: {} points to itself'),
        "drafter_format": ('{}: drafter 형식 위반: {} — 소문자로 시작하는 소문자·숫자·`.`·`-` 40자 이내의 모델명, 또는 user·agent (Mechanism §2 4항)',
                           '{}: Invalid drafter format: {} — use user, agent, unknown, or a model name of up to 40 characters. A model name must start with a lowercase letter and contain only lowercase letters, digits, `.`, and `-` (Mechanism §2(4))'),
        "no_header": ('{}: 파싱 실패 {}: frontmatter 없음: {}', '{}: parse failed — {}: Missing frontmatter: {}'),
        "unclosed_header": ('{}: 파싱 실패 {}: frontmatter 미종결: {}',
                            '{}: parse failed — {}: Unterminated frontmatter: {}'),
        "not_mapping": ('{}: 파싱 실패 {}: frontmatter가 매핑이 아님: {}',
                        '{}: parse failed — {}: Frontmatter is not a mapping: {}'),
        "deep_header": ('{}: 파싱 실패 {}: frontmatter 중첩이 너무 깊다: {} — 깊이 {}(상한 {}). 노드 frontmatter는 평평하다',
                        '{}: parse failed — {}: Frontmatter nesting is too deep: {} — depth {} (max {}). Node frontmatter must be flat.'),
        "indented_header": ('{}: 파싱 실패 {}: frontmatter 중첩이 너무 깊다: {} — 줄 머리 {}칸(상한 {}). 노드 frontmatter는 평평하다',
                            '{}: parse failed — {}: Frontmatter nesting is too deep: {} — {} leading characters (whitespace or YAML block indicators, max {}). Node frontmatter must be flat.'),
        "duplicate_key": ('{}: 파싱 실패 {}: frontmatter 파싱 실패: {} — frontmatter 중복 키: {}',
                          '{}: parse failed — {}: Failed to parse frontmatter: {} — Duplicate key in frontmatter: {}'),
        "invalid_yaml": ('{}: 파싱 실패 {}: frontmatter 파싱 실패: {} — {}',
                         '{}: parse failed — {}: Failed to parse frontmatter: {} — {}'),
        "parse": ('{}: 파싱 실패 {}', '{}: parse failed — {}'),
        "linked_id": ('id 중복 {}: {} & {} — 같은 파일로 가는 링크다: 링크를 지워 한 자리만 남긴다',
                      'Duplicate ID {}: {} & {} — both paths point to the same file. Remove the link so only one path remains'),
        "duplicate_id": ('id 중복 {}: {} & {}', 'Duplicate ID {}: {} & {}'),
        "bare_missing": ('필수 필드 누락: {}', 'Missing required field: {}'),
    },
    "layout": {
        "nonnode": ('비노드 구획에 노드형 파일: {} ({})',
                    'File that looks like a node in an area reserved for non-node files: {} ({})'),
    },
    "legacy": {
        "records": ('{}: 옛 자리나 `.md` 저장본의 인용 기록 (v5.2) — `osk doctor --migrate`로 옮긴다 — 엔진은 옛 형식을 읽지 않는다',
                    '{}: Citation records in legacy locations or stored as `.md` (v5.2) — Migrate with `osk doctor --migrate`. The engine does not read legacy formats'),
        "headings": ('{}: 관측 절을 여는 옛 제목 `## 근거` (v5.6) — `osk doctor --migrate`로 옮긴다 — 엔진은 옛 형식을 읽지 않는다',
                     '{}: Legacy observation section headings `## 근거` or `## Evidence` (v5.6) — Migrate with `osk doctor --migrate`. The engine does not read legacy formats'),
        "derived": ('{}: `derived-from`에 남은 비노드 대상 (v5.4) — `osk doctor --migrate`로 옮긴다 — 엔진은 옛 형식을 읽지 않는다',
                    '{}: Non-node targets in `derived-from` (v5.4) — Migrate with `osk doctor --migrate`. The engine does not read legacy formats'),
    },
    "topology": {
        "path": ('derived-from 노드 대상에 경로 표기는 쓰지 않는다: {} → {} (제목을 쓰라)',
                 'Use the node title instead of a path in derived-from: {} → {}'),
        "ambiguous": ('모호 참조(동명 노드 중복): {} → {}', 'Ambiguous reference (duplicate node name): {} → {}'),
        "workbench": ('작업 상태는 근거로 쓰지 않는다: {} → {} (Workbench 계약 4.2)',
                      'Do not use work in progress as evidence: {} → {} (Workbench Contract 4.2)'),
        "domain": ('Domain의 인용 기록 직접 참조: {} → {}', 'Direct reference from Domain to a citation record: {} → {}'),
        "domain_evidence": ('Domain의 인용 기록 직접 참조(근거 절): {} → {}',
                            'A Domain node directly references a cited record in its evidence section: {} → {}'),
        "cross_scope": ('scope 간 직접 참조: {}', 'Direct reference across scopes: {}'),
        "domain_provenance": ('Domain의 인용 기록 직접 참조(출처 원장): {} → {}',
                              'Direct reference from Domain to a citation record (provenance ledger): {} → {}'),
        "conflict_target": ('conflicts 대상 부적격: {} → {} ({})', 'Ineligible conflicts target: {} → {} ({})'),
        "closed_case": ('conflicts 대상 부적격(열린 사건 아님): {} → {}',
                        'Ineligible conflicts target (not an open case): {} → {}'),
        "not_party": ('conflicts 대상 부적격(사건의 당사자 아님): {} → {}',
                      'Ineligible conflicts target (the source node is not a party to the case): {} → {}'),
        "bilateral": ('conflicts 존치 결속 실패: {} → {} (상호={}, 존치 사건={})',
                      'Invalid conflicts link for a "both stand" verdict: {} → {} (reciprocal={}, "both stand" case={})'),
    },
    "approval": {
        "bad_record": ('대장 손상(기록이 아닌 행) {}:{} — 수동 복구 절차 필요',
                       'Corrupt ledger at {}:{} (line is not a record) — manual recovery required'),
        "partial": ('대장 손상(부분 행) {}:{} — 수동 복구 절차 필요',
                    'Corrupt ledger at {}:{} (incomplete or unparseable line) — manual recovery required'),
        "utf8": ('대장 손상(UTF-8이 아닌 바이트 {}) {} — 수동 복구 절차 필요',
                 'Corrupt ledger (invalid UTF-8 at byte offset {}) in {} — manual recovery required'),
    },
    "ledger": {
        "bad_record": ('대장 손상(기록이 아닌 행) {}:{} — 수동 복구 절차 필요',
                       'Corrupt ledger at {}:{} (line is not a record) — manual recovery required'),
        "partial": ('대장 손상(부분 행) {}:{} — 수동 복구 절차 필요',
                    'Corrupt ledger at {}:{} (incomplete or unparseable line) — manual recovery required'),
        "utf8": ('대장 손상(UTF-8이 아닌 바이트 {}) {} — 수동 복구 절차 필요',
                 'Corrupt ledger (invalid UTF-8 at byte offset {}) in {} — manual recovery required'),
    },
    "rid": {
        "absent": ('{} rid 부재 (node={})', '{}: missing rid (node={})'),
        "format": ('{} rid 형식 위반: {}', '{}: invalid rid format: {}'),
        "duplicate": ('{} rid 중복: {} (앞선 행 {})', '{}: duplicate rid: {} (previously seen on line {})'),
    },
    "delegation": {
        "failed": ('위임 검사 실패: {}', 'Delegation check failed: {}'),
        "invalid": ('{}: 절={} 승인본={}', '{}: valid delegation clause={}, matches approved snapshot={}'),
    },
    "filter": {
        "missing": ('양성 fixture 미등재: {} (§9 2항)', 'Missing positive test fixture: {} (§9(2))'),
        "missing_adjacent": ('직결 양성 fixture 미등재: {} (§9 2항)',
                             'Missing positive test fixture with adjacent non-ASCII text: {} (§9(2))'),
        "false_positive": ('음성 오탐: {} → {}', 'False positive on negative sample: {} → {}'),
        "undetected": ('양성 미탐: {}', 'Positive sample not detected: {}'),
        "unredacted": ('양성 무치환: {}', 'Positive sample not redacted: {}'),
        "adjacent_undetected": ('직결 양성 미탐: {}', 'Positive sample with adjacent non-ASCII text not detected: {}'),
        "adjacent_unredacted": ('직결 양성 무치환: {}', 'Positive sample with adjacent non-ASCII text not redacted: {}'),
    },
    "patterns": {
        "unreadable": ('Mechanism §9 1항의 패턴 표를 읽지 못했다 — 필터의 정본 부재',
                       'Could not read the pattern table in Mechanism §9(1) — no canonical source for the filter'),
        "missing": ('규범에 선언된 패턴이 구현에 없다: {}',
                    'Pattern declared in the specification is missing from the implementation: {}'),
        "extra": ('선언되지 않은 패턴이 구현에 있다: {}', 'Undeclared pattern found in the implementation: {}'),
        "mismatch": ('패턴이 규범과 다르다: {}\n    규범: {}\n    구현: {}',
                     'Pattern differs from the specification: {}\n    Specification: {}\n    Implementation: {}'),
    },
    "integrity": {
        "read": ('승인 기록부 판독 실패: {}', 'Failed to read the approval ledger: {}'),
        "kind": ('행{}: 미정의 kind {}', 'Row {}: unknown kind {}'),
        "region": ('행{}: region 부재', 'Row {}: missing region'),
        "stale": ('영역 stale(인과 극대 비유일) — 사용자 봉합 필요: {}',
                  'Region is stale (no unique causally maximal record) — the user must join the approval branches: {}'),
        "manifest": ('승인본 manifest 해석 불가(부재·영역 불일치): {} ({})',
                     'The approved snapshot manifest is missing or refers to a different region: {} ({})'),
        "blobs": ('승인본 blob 부재(복원 불가): {} — {}',
                  'Cannot restore the approved snapshot — missing blobs for these files: {} — {}'),
    },
    "approval_schema": {
        "required": ('행{}: 필수 필드 누락 {}', 'Row {}: Missing required field: {}'),
        "rid": ('행{}: rid 형식 위반 {}', 'Row {}: Invalid rid format: {}'),
        "kind": ('행{}: 미정의 kind {}', 'Row {}: Unknown kind: {}'),
        "parents": ('행{}: parents 부재', 'Row {}: parents must be a list and may be empty only on the first row'),
        "parent_type": ('행{}: parents 원소가 문자열이 아님 {}', 'Row {}: Each item in parents must be a string: {}'),
        "unknown_parent": ('행{}: 미지의 parent {}', 'Row {}: Unknown parent: {}'),
    },
    "eviction": {
        "rid": ('행{}: rid 형식 위반 {}', 'Line {}: invalid rid format: {}'),
        "kind": ('행{}: 미정의 kind {}', 'Line {}: undefined kind {}'),
        "required": ('행{}: 필수 필드 누락 {}', 'Line {}: missing required field {}'),
        "outcome": ('행{}: 미정의 outcome {}', 'Line {}: undefined outcome {}'),
        "evict": ('행{}: 미지의 evict {}', 'Line {}: unknown evict entry {}'),
        "parents": ('행{}: parents 부재', 'Line {}: missing parents'),
        "target": ('행{}: target은 폐기에는 없고 그 밖에는 있어야 한다',
                   'Line {}: target must be omitted for discarded and present for all other outcomes'),
        "parent_type": ('행{}: parents 원소가 문자열이 아님 {}', 'Line {}: expected a string in parents, got {}'),
        "unknown_parent": ('행{}: 미지의 parent {}', 'Line {}: unknown parent {}'),
    },
    "provenance": {
        "version": ('행{}: 지원하지 않는 version {}', 'Line {}: unsupported version {}'),
        "missing_id": ('행{}: event_id 부재', 'Line {}: missing event_id'),
        "required": ('행{}: 필수 필드 위반(kind={})', 'Line {}: required field violation (kind={})'),
        "conflicting_id": ('행{}: event_id 충돌 {} — 같은 논리 이벤트에 서로 다른 페이로드',
                           'Line {}: event_id conflict {} — different payloads for the same logical event'),
    },
    "case": {
        "number": ('{}: 사건 번호 형식 위반', '{}: Invalid case number format'),
        "parse": ('{}: 헤더 파싱 실패', '{}: Failed to parse header'),
        "filename": ('{}: case_no≠파일명 ({})', '{}: case_no does not match the filename ({})'),
        "status": ('{}: 미정의 status {}', '{}: Unknown status: {}'),
        "verdict": ('{}: 미정의 verdict {}', '{}: Unknown verdict: {}'),
        "parties": ('{}: parties가 목록이 아님', '{}: parties is not a list'),
        "required": ('{}: 필수 필드 누락 {}', '{}: Missing required field: {}'),
    },
    "disposition": {
        "collision": ('후보 {}의 사건번호 충돌 {} — {}. 대장의 갈래를 확인한다',
                      'Candidate {}: Case number conflict: {} — {}. Check the ledger branches.'),
        "unresolved": ('후보 {}의 처분 미확정 — {}. 대장의 갈래를 확인한다',
                       'Candidate {}: Disposition unresolved — {}. Check the ledger branches.'),
        "docket": ('{}: 입건 기록의 사건번호 또는 후보 확인 필요 — {}',
                   '{}: Check the case number or candidate in the docket entry. — {}'),
        "file": ('{}: 사건 기록 판독 불가 — {}', '{}: Cannot read the case file — {}'),
        "create": ('{}: 사건 기록 생성 미완료 — {}', '{}: Case file creation incomplete — {}'),
        "parties": ('{}: 사건 번호 또는 당사자가 입건 기록과 다름 — {}',
                    '{}: The case number or parties differ from the docket entry. — {}'),
        "verdict": ('{}: 판결 확인 필요 — {}', '{}: Verify the verdict — {}'),
        "status": ('{}: 사건 상태 확인 필요 — {}', '{}: Verify the case status — {}'),
        "duplicate": ('{}: 당사자 ID 중복 — {}', '{}: Duplicate party ID — {}'),
        "markers": ('{}: 입건 표지 미완료 — {}', '{}: Docket markers incomplete — {}'),
        "dismissed": ('{}: 판결 표지 적용 미완료 — osk case adjudicate {} 기각',
                      '{}: Verdict markers not fully applied — osk case adjudicate {} dismissed'),
        "revise": ('{}: 판결 표지 적용 미완료 — osk case adjudicate {} 수정',
                   '{}: Verdict markers not fully applied — osk case adjudicate {} revise'),
        "both": ('{}: 판결 표지 적용 미완료 — osk case adjudicate {} 존치',
                 '{}: Verdict markers not fully applied — osk case adjudicate {} "both stand"'),
    },
    "secrets": {
        "read": ('{}: 판독 실패 {}', '{}: Failed to read file — {}'),
    },
    "surface": {
        "tools": ('Mechanism §6-2의 도구 목록을 읽지 못했다 — 표면의 정본 부재',
                  'Could not read the tool list in Mechanism §6-2 — no canonical source for the external interface'),
        "extra": ('선언되지 않은 도구가 표면에 있다: {}', 'The external interface exposes an undeclared tool: {}'),
        "missing": ('선언된 도구가 구현에 없다: {}', 'Declared tool missing from the implementation: {}'),
        "read": ('표면 판독 실패: {} — {}', 'Failed to read the interface module: {} — {}'),
        "forbidden": ('표면이 권위 심벌을 호출한다: {}',
                      'The external interface calls a forbidden authority symbol: {}'),
        "write": ('표면이 권위 대장에 기록한다: {}', 'The external interface writes to an authority ledger: {}'),
    },
    "lint": {
        "budget": ('상주 스키마 예산 초과: {}자 > {}', 'Resident schema budget exceeded: {} characters > {}'),
        "read": ('표면 판독 실패: {}', 'Failed to read the published tool definitions: {}'),
        "required": ('{}: required가 properties를 벗어난다: {}', '{}: required lists keys missing from properties: {}'),
        "undeclared": ('선언되지 않은 도구가 등록부에 있다: {}', 'Undeclared tool in the registry: {}'),
        "missing": ('선언된 도구가 등록부에 없다: {}', 'Declared tool missing from the registry: {}'),
        "clusters": ('군집 거부 문구가 유효 목록을 싣지 않는다',
                     'Cluster rejection message does not include the list of valid clusters'),
        "message": ('거부 문구 판독 실패: {}', 'Failed to read the cluster rejection message: {}'),
        "title": ('{}.{}: 자동 생성 title 주석 잔존', '{}.{}: Auto-generated title annotation remains'),
        "argument": ('{}.{}: 필수인데 설명에도 스키마 제약에도 없다',
                     '{}.{}: Required argument has no schema constraints and is missing from the tool description'),
        "updated": ('search 결과 계약 누락: "updated"', 'The search result contract is missing "updated"'),
        "signed": ('search 결과에 폐지된 signed 필드 잔존', 'The retired signed field still appears in search results'),
        "search": ('search 계약 판독 실패: {}', 'Failed to read the search result contract: {}'),
        "limit": ('scope_memory 설명의 상한 수치가 계수({}자)와 다르다',
                  'The limit in the scope_memory description differs from the constant ({} characters)'),
        "compare": ('상한 수치 대조 실패: {}', 'Failed to compare the character limits: {}'),
    },
    "guide": {
        "tools": ('안내문에서 도구 목록 문단을 찾지 못했다 — 검사 불성립',
                  'Could not find the paragraph listing the tools in the setup guide — cannot run the check'),
        "count": ('안내문의 도구 수 표기가 규범과 다르다 — 선언 {}종',
                  'The tool count in the setup guide differs from the specification, which declares {} tools'),
        "parser": ('CLI 명령을 파서에서 만들지 못했다 — 검사 불성립: {}',
                   'Could not get the CLI command list from the parser — cannot run the check: {}'),
        "cli": ('안내문에서 CLI 표를 찾지 못했다 — 검사 불성립(표 머리글은 `| 명령 | 하는 일 |`이어야 한다)',
                'Could not find the CLI table in the setup guide — cannot run the check (the table header must be `| 명령 | 하는 일 |`)'),
        "missing_tool": ('안내문의 도구 목록에 없다: {} (Mechanism §6-2 7항)',
                         "Tool missing from the setup guide's list: {} (Mechanism §6-2(7))"),
        "stale_tool": ('안내문이 규범에 없는 도구를 적는다: {}',
                       'The setup guide lists a tool that is missing from the specification: {}'),
        "missing_command": ('안내문의 CLI 표에 없는 명령이다: {}', 'Command missing from the CLI table in the setup guide: {}'),
        "stale_command": ('안내문의 CLI 표에 없어진 명령이 남아 있다: {}',
                          'Removed command still listed in the CLI table in the setup guide: {}'),
    },
    "hub": {
        "missing": ('{}: 동명 허브 노드 없음', "{}: No hub node shares the cluster's name"),
        "children": ('{}: 허브 없는 하위 군집 {}개 — {}', '{}: Subclusters without a hub ({}) — {}'),
        "unreachable": ('{}: 허브 미도달 {}개', '{}: Nodes unreachable from the hub: {}'),
    },
    "evidence": {
        "end": ('{}: 관측 절이 노드 끝에 있지 않다', '{}: Observation section is not at the end of the node'),
        "node": ('{}: 노드를 가리키는 근거 줄: {} — 노드 근거는 derived-from으로 옮긴다',
                 '{}: Evidence line pointing to a node: {} — move the node reference to derived-from'),
        "unknown": ('{}: 알 수 없는 좌표: {}', '{}: Unknown coordinate: {}'),
        "file": ('{}: 없는 파일: {}', '{}: File not found: {}'),
        "heading": ('{}: 없는 제목: {}', '{}: Section heading not found: {}'),
        "round": ('{}: 없는 라운드: {}', '{}: Round not found: {}'),
        "number": ('{}: 라운드가 없는 기록 좌표: {}', '{}: Missing round number in record coordinate: {}'),
        "ambiguous": ('{}: 모호한 좌표: {} — 기록 여럿에 걸린다', '{}: Ambiguous coordinate: {} matches multiple records'),
        "record": ('{}: 없는 기록: {}', '{}: Record not found: {}'),
        "malformed": ('{}: 형식이 다른 관측 줄: {}', '{}: Malformed observation line: {}'),
        "date": ('{}: 관측 날짜 불일치: `{}`는 {} 턴인데 {}로 적혀 있다',
                 '{}: Observation date mismatch: the turn at `{}` is dated {} but was recorded as {}'),
        "external": ('{}: 루트 안으로 해석되지 않는 경로: {}', '{}: Path does not resolve within the root: {}'),
        "undeclared": ('{}: 선언되지 않은 별칭: {}', '{}: Undeclared alias: {}'),
        "conflicting": ('{}: 선언이 갈린 별칭: {}', '{}: Conflicting alias declarations: {}'),
        "retired": ('{}: 해제된 별칭: {}', '{}: Retired alias: {}'),
    },
    "three_col": {
        "migrate": ('{}: 구형 3칸 관측 줄이 남아 있다 — `osk doctor --migrate`로 2칸 형식으로 옮긴다',
                    '{}: Legacy three-column observation lines remain. Run `osk doctor --migrate` to convert them to two columns'),
    },
    "*": {
        "check_failed": ('검사 자체 실패: {}', 'Check execution failed: {}'),
    },
}


# v6.3–v7.3.0 reports use these English forms for the same two rules.
_PREVIOUS_NODE_MESSAGES = {
    "author": "{}: author must be user or agent: {} (Mechanism §2(4))",
    "drafter_format": "{}: Invalid drafter format: {} — use user, agent, or a model name of up to 40 "
                      "characters. A model name must start with a lowercase letter and contain only lowercase "
                      "letters, digits, `.`, and `-` (Mechanism §2(4))",
}


def _arguments(template: str, message: str) -> tuple | None:
    """Match the entire template in one pass, including multiline values."""
    first, *rest = template.split("{}")
    if not rest:
        return () if message == first else None
    last = rest.pop()
    if not message.startswith(first) or not message.endswith(last) or len(message) < len(first) + len(last):
        return None
    tail = message[len(first):len(message) - len(last)]
    args = []
    for separator in rest:
        value, found, tail = tail.partition(separator)
        if not found:
            return None
        args.append(value)
    return (*args, tail)


# Index.broken joins failures for a single stem. A bare "; " can also be part of a path.
_ROOTS = ["_governance", *(p + k for p in layout.PREFIXES for k in layout.KINDS)]
_NEXT_PATH = re.compile(r"; (?=(?:" + "|".join(map(re.escape, _ROOTS)) + r")[/\\])")


def _single(code: str, lang: int, message: str) -> tuple:
    for group in (_RULES.get(code, {}), _RULES["*"]):
        for rule, formats in group.items():
            args = _arguments(formats[lang], message)
            if args is not None:
                return code, rule, args
    if code == "node" and lang == 1:
        for rule, template in _PREVIOUS_NODE_MESSAGES.items():
            args = _arguments(template, message)
            if args is not None:
                return code, rule, args
    return code, None, (message,)


def identity(check: str, message: str) -> tuple:
    label = _LABELS.get(check)
    if label is None:
        return None, check, (message,)
    code, lang = label
    if code == "node" and "; " in message:
        parse = _RULES["node"]["parse"][lang]
        parsed = _arguments(parse, message)
        if parsed:
            stem, detail = parsed
            parts = _NEXT_PATH.split(detail)
            if len(parts) > 1:
                entries = tuple(_single(code, lang, parse.format(stem, p)) for p in parts)
                return code, "parse_group", (stem, entries)
    return _single(code, lang, message)


def _legacy(code, rule, args) -> str:
    if rule == "parse_group":
        stem, entries = args
        prefix = _RULES["node"]["parse"][0].format(stem, "")
        return prefix + "; ".join(_legacy(*entry).removeprefix(prefix) for entry in entries)
    formats = _RULES.get(code, {}).get(rule) or _RULES["*"][rule]
    return formats[0].format(*args)


def wire(report: dict) -> dict:
    """v6.2 compares failures in the old process, even after installing the new engine."""
    legacy = {}
    for check, errors in report["failures"].items():
        for error in errors:
            code, rule, args = identity(check, str(error))
            label = _CHECKS[code][0] if code else check
            if code and rule:
                error = _legacy(code, rule, args)
            legacy.setdefault(label, []).append(error)
    if legacy == report["failures"]:
        return report
    return {**report, "failures": legacy, "failures_en": report["failures"]}
