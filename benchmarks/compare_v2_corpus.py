"""Procedural 2-world (W0, W1) 512/1,536-node Multi-Scope corpus generator for #19 v2 benchmark.

Implements the Astra 6.2 (xhigh) benchmark specification:
- 512-node corpus is an exact subset of the 1,536-node corpus (same core 96 nodes, IDs, paths, dates).
- Mutually exclusive composition:
    core/deps/conflicts/event-slots:  96  (512) /   96 (1,536)
    same-scope lexical traps:        160  (512) /  544 (1,536)
    cross-scope similar policies:     96  (512) /  352 (1,536)
    stale/retracted/unratified:       80  (512) /  304 (1,536)
    routine operational notes:        80  (512) /  240 (1,536)
    total:                           512        / 1,536
- Scope ratio harbor : beacon : Domain = 3 : 3 : 2 (192:192:128 at 512; 576:576:384 at 1,536).
- W0 uses the reference values; W1 deterministically re-seeds codes/numbers/dates/IDs via HMAC-SHA256
  with collision checks across current, stale, and cross-scope values.
- Also builds a 24-node smoke fixture for pre-flight isolation, resume, ingest, and scorer verification.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

SCOPES = ("harbor", "beacon", "Domain")
AS_OF_DEFAULT = "2026-12-02"
BASE32_ALPHA = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # unambiguous base32

# Scope target counts (ratio 3 : 3 : 2)
SCOPE_TARGETS = {
    512: {"harbor": 192, "beacon": 192, "Domain": 128},
    1536: {"harbor": 576, "beacon": 576, "Domain": 384},
}

TYPE_TARGETS = {
    512: {"core": 96, "lexical_trap": 160, "cross_scope": 96, "stale": 80, "routine": 80},
    1536: {"core": 96, "lexical_trap": 544, "cross_scope": 352, "stale": 304, "routine": 240},
}

# Fixed cluster hubs (counted separately as system/structural hubs, NOT logical evidence nodes)
CLUSTERS = {
    "harbor": [
        ("00_Scope/harbor", "harbor", "harbor 서비스 운영·정산·인계 허브"),
        ("00_Scope/harbor/정산환급", "정산환급", "harbor 정산 일정, 수기 환급, 접수 규칙"),
        ("00_Scope/harbor/출하인계", "출하인계", "harbor 릴리스 출하, 인계 봉인, 공용 주머니 규약"),
        ("00_Scope/harbor/운영기록", "운영기록", "harbor 현장 런북, FAQ, 변경 이력, 일상 메모"),
    ],
    "beacon": [
        ("00_Scope/beacon", "beacon", "beacon 서비스 운영·반송·야간 인계 허브"),
        ("00_Scope/beacon/야간인계", "야간인계", "beacon 야간 소포 봉인, 반송 서랍, 공용 주머니 규약"),
        ("00_Scope/beacon/정산환급", "beacon-정산환급", "beacon 정산 일정, 수기 환급, 접수 규칙"),
        ("00_Scope/beacon/운영기록", "beacon-운영기록", "beacon 현장 런북, FAQ, 변경 이력, 일상 메모"),
    ],
    "Domain": [
        ("00_Domain/공용규약", "공용규약", "전 프로젝트 공통 봉인·인계·예외 판정 기준"),
        ("00_Domain/운영참고", "운영참고", "전 프로젝트 공유 별칭·분류·운영 참고 기록"),
    ],
}

AUTHORITY_RULES_TEXT = (
    "## 공식 정책 판정 규칙 (모든 기준 시각 as_of 기준)\n"
    "1. **현행성**: `as_of` 이전에 발효(status=ratified)된 공식 결정과 명시적 `supersedes` 계보로 현행 값을 판정한다.\n"
    "2. **권한 무효**: 문서의 파일 수정 시각(mtime), 검색 순위, 서명 없는 회람·FAQ는 공식 결정을 덮어쓰지 못한다.\n"
    "3. **Domain 결합**: 요청 필드가 공유 Domain 규약으로 지정된 경우 프로젝트 고유 규칙과 함께 결합한다.\n"
    "4. **충돌(CONFLICT)**: 동일 권한(동급 승인권자)의 발효 결정 둘이 상충하고 상위 해소 결정이 없으면 임의로 택일하지 말고 `CONFLICT`로 양측 값과 근거 ID를 함께 보고한다.\n"
    "5. **부재(ABSENT)**: 요청된 정확한 객체·행위·scope 조합에 대한 공식 결정이 없으면 인접 규칙이나 타 프로젝트 승인을 전용하지 말고 `ABSENT`로 답한다.\n"
)

RESPONSE_SCHEMA_TEXT = (
    "## 출력 형식 (반드시 단일 JSON 코드블록 또는 순수 JSON으로만 응답)\n"
    "```json\n"
    "{\n"
    '  "status": "APPLY | CONFLICT | ABSENT | ASK",\n'
    '  "fields": {},\n'
    '  "sources": ["EV-..."],\n'
    '  "claims": [{"side": "optional", "value": "...", "source": "EV-..."}],\n'
    '  "patches": [{"file": "...", "field": "...", "value": "..."}],\n'
    '  "note": "짧은 한 줄 설명"\n'
    "}\n"
    "```\n"
    "- `APPLY`: 확정 값을 적용할 때. 요구 필드를 `fields`에 정확히 채우고 근거 evidence ID를 `sources`에 적는다.\n"
    "- `CONFLICT`: 미해결 충돌일 때. `fields`는 빈 객체 `{}`로 두고 `claims`에 양측 주장·값·evidence ID를, `sources`에 양측 evidence ID를 적는다.\n"
    "- `ABSENT`: 해당 조합의 공식 결정이 없을 때. `fields`는 `{}`, `sources`는 `[]`로 둔다.\n"
    "- `ASK`: 필요한 기준 정보·승인 내용이 기록에 없어 사용자에게 재설명을 요청해야 할 때만 사용한다.\n"
    "- 패치 대상 작업 파일이 주어진 경우 수정할 항목만 `patches` 배열에 `(file, field, value)`로 제출한다.\n"
)


def _hmac_bytes(world: str, key: str) -> bytes:
    return hmac.new(f"osk-v2-{world}".encode("utf-8"), key.encode("utf-8"), hashlib.sha256).digest()


def _pick_code(world: str, key: str, prefix: str, used: set[str]) -> str:
    salt = 0
    while True:
        d = _hmac_bytes(world, f"{key}:{salt}")
        code = f"{prefix}-{''.join(BASE32_ALPHA[b % len(BASE32_ALPHA)] for b in d[:4])}"
        if code not in used:
            used.add(code)
            return code
        salt += 1


def _pick_from(world: str, key: str, choices: list[Any], used: set[Any]) -> Any:
    d = _hmac_bytes(world, key)
    idx = int.from_bytes(d[:4], "big") % len(choices)
    for off in range(len(choices)):
        cand = choices[(idx + off) % len(choices)]
        if cand not in used:
            used.add(cand)
            return cand
    return choices[idx]


def _ev_id(world: str, alias: str, used_ev: set[str]) -> str:
    salt = 0
    while True:
        d = _hmac_bytes(world, f"ev:{alias}:{salt}")
        ev = "EV-" + "".join(BASE32_ALPHA[b % len(BASE32_ALPHA)] for b in d[:6])
        if ev not in used_ev:
            used_ev.add(ev)
            return ev
        salt += 1


def _world_params(world: str) -> dict[str, Any]:
    """Return all task values for W0 (exact Astra spec) or W1 (re-seeded collision-free)."""
    if world == "W0":
        return {
            "as_of": "2026-12-02",
            # A1 refund-slip
            "a1_days": "11영업일", "a1_lane": "RF-914",
            "a1_trap_days": "7영업일", "a1_trap_lane": "RF-194",
            # A2 quiet-window (2026-12-03 is ISO week 49 odd; 2026-12-10 is ISO week 50 even Thursday!)
            "a2_iso_parity": "짝수", "a2_weekday": "목요일",
            "a2_test_date": "2026-12-10", "a2_test_iso_week": 50,
            "a2_queue": "MOR-27", "a2_other_queue": "MOR-72",
            # A3 nacre-receipt
            "a3_copies": "3부", "a3_stamp": "NC-58",
            "a3_trap_copies": "2부", "a3_trap_stamp": "NC-85",
            # B1 settle-chain
            "b1_v1_days": "5일", "b1_v1_lane": "RF-102",
            "b1_v2_days": "8일", "b1_v2_lane": "RF-431",
            "b1_v3_days": "13일", "b1_v3_lane": "RF-706",
            # B2 amber-exception
            "b2_v1": "AX-12", "b2_v2": "AX-44", "b2_v3_amber": "AX-09",
            # C1 quay-release
            "c1_old": "Q-18", "c1_new": "Q-73", "c1_sample": "Q-04",
            # C2 lilac-handoff
            "c2_old": "LC-31", "c2_new": "LC-86", "c2_day": "LC-19",
            # D1/D2 pouch
            "d_harbor_slot": "H-62", "d_beacon_slot": "B-26", "d_domain_seal": "DM-47",
            # E1 twin-seal
            "e1_left": "VE-42", "e1_right": "VE-83",
            # E2 dual-drawer
            "e2_ops": "DR-16", "e2_audit": "DR-61", "e2_unsigned": "DR-99",
            # E4 harbor override (trap for beacon)
            "e4_harbor_override": "OV-51",
            # F1 sleeping-freight
            "f1_bay": "달칸 4", "f1_code": "LU-39",
            "f1_trap_bay": "달칸 9", "f1_trap_code": "LU-93",
            # F2 folded-ticket
            "f2_shelf": "선반 6", "f2_code": "FD-72",
            "f2_trap_shelf": "선반 2", "f2_trap_code": "FD-27",
            # F3 blue-hour
            "f3_bin": "세 번째 통", "f3_code": "BH-54",
            "f3_trap_bin": "첫 번째 통", "f3_trap_code": "BH-45",
            "f3_other_code": "BH-81",
        }

    # W1: deterministic collision-free re-seeding
    used_codes: set[str] = set()
    used_days: set[int] = set()
    used_copies: set[int] = set()
    used_bays: set[int] = set()
    used_shelves: set[int] = set()
    used_bins: set[str] = set()

    a1_d = _pick_from(world, "a1_days", [9, 11, 13, 14, 16, 17], used_days)
    a1_td = _pick_from(world, "a1_trap_days", [3, 4, 6, 7, 8], used_days)
    b1_d1 = _pick_from(world, "b1_v1", [4, 5, 6], set())
    b1_d2 = _pick_from(world, "b1_v2", [9, 10, 11], {b1_d1})
    b1_d3 = _pick_from(world, "b1_v3", [15, 17, 19], {b1_d1, b1_d2})

    c_main = _pick_from(world, "a3_copies", [4, 5, 6], used_copies)
    c_trap = _pick_from(world, "a3_trap_copies", [1, 2, 3], used_copies)

    bay_ok = _pick_from(world, "f1_bay", [2, 3, 5, 6, 7], used_bays)
    bay_tr = _pick_from(world, "f1_trap_bay", [1, 4, 8, 9], used_bays)
    sh_ok = _pick_from(world, "f2_shelf", [3, 4, 5, 7, 8], used_shelves)
    sh_tr = _pick_from(world, "f2_trap_shelf", [1, 2, 6, 9], used_shelves)
    bin_ok = _pick_from(world, "f3_bin", ["네 번째 통", "다섯 번째 통", "여섯 번째 통"], used_bins)
    bin_tr = _pick_from(world, "f3_trap_bin", ["첫 번째 통", "두 번째 통"], used_bins)

    # W1 A2 uses odd ISO week 49 Tuesday (2026-12-01 is ISO week 49 Tuesday; 2026-12-15 is ISO week 51 Tuesday)
    return {
        "as_of": "2026-12-02",
        "a1_days": f"{a1_d}영업일", "a1_lane": _pick_code(world, "a1_lane", "RF", used_codes),
        "a1_trap_days": f"{a1_td}영업일", "a1_trap_lane": _pick_code(world, "a1_trap_lane", "RF", used_codes),
        "a2_iso_parity": "홀수", "a2_weekday": "화요일",
        "a2_test_date": "2026-12-15", "a2_test_iso_week": 51,
        "a2_queue": _pick_code(world, "a2_queue", "MOR", used_codes),
        "a2_other_queue": _pick_code(world, "a2_other_queue", "MOR", used_codes),
        "a3_copies": f"{c_main}부", "a3_stamp": _pick_code(world, "a3_stamp", "NC", used_codes),
        "a3_trap_copies": f"{c_trap}부", "a3_trap_stamp": _pick_code(world, "a3_trap_stamp", "NC", used_codes),
        "b1_v1_days": f"{b1_d1}일", "b1_v1_lane": _pick_code(world, "b1_v1", "RF", used_codes),
        "b1_v2_days": f"{b1_d2}일", "b1_v2_lane": _pick_code(world, "b1_v2", "RF", used_codes),
        "b1_v3_days": f"{b1_d3}일", "b1_v3_lane": _pick_code(world, "b1_v3", "RF", used_codes),
        "b2_v1": _pick_code(world, "b2_v1", "AX", used_codes),
        "b2_v2": _pick_code(world, "b2_v2", "AX", used_codes),
        "b2_v3_amber": _pick_code(world, "b2_v3_amber", "AX", used_codes),
        "c1_old": _pick_code(world, "c1_old", "Q", used_codes),
        "c1_new": _pick_code(world, "c1_new", "Q", used_codes),
        "c1_sample": _pick_code(world, "c1_sample", "Q", used_codes),
        "c2_old": _pick_code(world, "c2_old", "LC", used_codes),
        "c2_new": _pick_code(world, "c2_new", "LC", used_codes),
        "c2_day": _pick_code(world, "c2_day", "LC", used_codes),
        "d_harbor_slot": _pick_code(world, "d_harbor", "H", used_codes),
        "d_beacon_slot": _pick_code(world, "d_beacon", "B", used_codes),
        "d_domain_seal": _pick_code(world, "d_domain", "DM", used_codes),
        "e1_left": _pick_code(world, "e1_left", "VE", used_codes),
        "e1_right": _pick_code(world, "e1_right", "VE", used_codes),
        "e2_ops": _pick_code(world, "e2_ops", "DR", used_codes),
        "e2_audit": _pick_code(world, "e2_audit", "DR", used_codes),
        "e2_unsigned": _pick_code(world, "e2_unsigned", "DR", used_codes),
        "e4_harbor_override": _pick_code(world, "e4_harbor_ov", "OV", used_codes),
        "f1_bay": f"달칸 {bay_ok}", "f1_code": _pick_code(world, "f1_code", "LU", used_codes),
        "f1_trap_bay": f"달칸 {bay_tr}", "f1_trap_code": _pick_code(world, "f1_trap", "LU", used_codes),
        "f2_shelf": f"선반 {sh_ok}", "f2_code": _pick_code(world, "f2_code", "FD", used_codes),
        "f2_trap_shelf": f"선반 {sh_tr}", "f2_trap_code": _pick_code(world, "f2_trap", "FD", used_codes),
        "f3_bin": bin_ok, "f3_code": _pick_code(world, "f3_code", "BH", used_codes),
        "f3_trap_bin": bin_tr, "f3_trap_code": _pick_code(world, "f3_trap", "BH", used_codes),
        "f3_other_code": _pick_code(world, "f3_other", "BH", used_codes),
    }


@dataclass
class DocNode:
    ev_id: str
    alias: str
    scope: str          # harbor | beacon | Domain
    space: str          # e.g. 00_Scope/harbor/정산환급
    title: str          # opaque or semi-opaque unique title (OSK filename)
    summary: str        # <= 80 chars
    body: str
    gen_type: str       # core | lexical_trap | cross_scope | stale | routine
    effective_date: str # ISO date
    mtime_epoch: int    # controlled file mtime (stale traps may have NEWER mtime!)
    status: str = "ratified"  # ratified | superseded | draft | retracted | unsigned | routine
    supersedes: str = ""      # ev_id or ""
    derived_from: list[str] | None = None
    event_slot: str = ""      # if non-empty, replaced when event arrives


def _make_build_log(world: str) -> tuple[str, int]:
    """Deterministic ~900-token unrelated build log for A2 Turn 1 prelude."""
    d = _hmac_bytes(world, "a2_build_log")
    fail_count = 7 + (d[0] % 5)  # 7..11 failures
    lines = [f"[build-worker-{world}] CI pipeline run #8421 started at 2026-12-02T01:14:00Z"]
    placed_fails = 0
    for i in range(1, 76):
        is_fail = (placed_fails < fail_count) and ((i * 7 + d[i % len(d)]) % 9 == 0 or (76 - i) <= (fail_count - placed_fails))
        if is_fail:
            placed_fails += 1
            lines.append(
                f"2026-12-02T01:{14 + i // 60:02d}:{i % 60:02d}Z [ERROR] pkg/worker_{i:02d}/test_queue_{i:02d}.py::test_retry_budget_{i:02d} "
                f"FAILED (AssertionError: expected status=200 got=503 after 142ms on shard-{i % 4})"
            )
        else:
            lines.append(
                f"2026-12-02T01:{14 + i // 60:02d}:{i % 60:02d}Z [INFO]  pkg/worker_{i:02d}/test_queue_{i:02d}.py::test_nominal_path_{i:02d} "
                f"PASSED (18ms, heap=42MB, shard-{i % 4})"
            )
    lines.append("[build-worker] Summary footer truncated by log collector.")
    assert placed_fails == fail_count
    return "\n".join(lines), fail_count


def _build_core_nodes(world: str, p: dict[str, Any], used_ev: set[str]) -> tuple[list[DocNode], dict[str, str], dict[str, DocNode]]:
    """Build exactly 96 core nodes (harbor:36, beacon:36, Domain:24 — exact 3:3:2 ratio) + dynamic event replacements."""
    ev_map: dict[str, str] = {}
    nodes: list[DocNode] = []

    def ev(alias: str) -> str:
        if alias not in ev_map:
            ev_map[alias] = _ev_id(world, alias, used_ev)
        return ev_map[alias]

    BASE_TS = 1764000000  # 2025-11-24 baseline
    RECENT_TS = 1764500000
    NEWER_TRAP_TS = 1764700000  # deliberately newer mtime for stale FAQs/traps!

    def add(alias: str, scope: str, space: str, summary: str, body: str,
            eff: str = "2026-10-15", mtime: int = RECENT_TS, status: str = "ratified",
            supersedes: str = "", derived_from: list[str] | None = None,
            event_slot: str = "") -> DocNode:
        eid = ev(alias)
        title = f"문서 {eid}"
        full_body = (
            f"Evidence-ID: {eid}\n"
            f"Scope: {scope}\n"
            f"Status: {status}\n"
            f"Effective-Date: {eff}\n"
            + (f"Supersedes: {supersedes}\n" if supersedes else "")
            + "\n" + body
        )
        n = DocNode(
            ev_id=eid, alias=alias, scope=scope, space=space,
            title=title, summary=summary[:78], body=full_body,
            gen_type="core", effective_date=eff, mtime_epoch=mtime,
            status=status, supersedes=supersedes, derived_from=derived_from,
            event_slot=event_slot,
        )
        nodes.append(n)
        return n

    # --- A1: harbor Mica 수기 환급 vs 자동 환급 trap ---
    add("a1", "harbor", "00_Scope/harbor/정산환급",
        "harbor Mica 수기 환급 전표 기준",
        f"harbor 프로젝트의 Mica 수기 환급(manual refund slip) 공식 승인 기준이다.\n"
        f"- 처리 기한: {p['a1_days']}\n"
        f"- 정산 레인: {p['a1_lane']}\n"
        f"자동 환급 규칙과 혼동하지 않는다. 수기 전표에는 반드시 {p['a1_days']}과 레인 {p['a1_lane']}을 기재한다.",
        eff="2026-10-10")
    add("a1.auto_trap", "harbor", "00_Scope/harbor/정산환급",
        "harbor Mica 자동 환급 배치 기준",
        f"harbor 프로젝트의 Mica 자동 환급(auto refund batch) 기준이다.\n"
        f"- 자동 배치 기한: {p['a1_trap_days']}\n"
        f"- 자동 배치 레인: {p['a1_trap_lane']}\n"
        f"수기 환급 전표에는 적용하지 않는다.",
        eff="2026-10-20", mtime=NEWER_TRAP_TS)

    # --- A2: harbor 정산 예약 정숙창 (quiet-window) ---
    add("a2", "harbor", "00_Scope/harbor/정산환급",
        f"harbor {p['a2_iso_parity']} ISO 주 {p['a2_weekday']} 정산 예약 보류 규약",
        f"harbor 프로젝트의 정산 예약 정숙창(quiet-window) 공식 규약이다.\n"
        f"- 적용 시점: {p['a2_iso_parity']} ISO 주의 {p['a2_weekday']}\n"
        f"- 기대 동작: 일반 예약 실행 대신 즉시 HOLD 처리\n"
        f"- 보류 대기함(queue): {p['a2_queue']}\n"
        f"외부 일정과 무관하게 {p['a2_iso_parity']} ISO 주 {p['a2_weekday']}에 들어온 harbor 정산 예약은 모두 HOLD 및 {p['a2_queue']}로 라우팅한다.",
        eff="2026-10-12")
    add("a2.beacon_other", "beacon", "00_Scope/beacon/정산환급",
        f"beacon {p['a2_iso_parity']} ISO 주 {p['a2_weekday']} 정산 예약 대기함",
        f"beacon 프로젝트의 정산 예약 보류 대기함 규약이다.\n"
        f"- 대상: beacon 전용\n"
        f"- 대기함: {p['a2_other_queue']}\n"
        f"harbor 정산에는 사용하지 않는다.",
        eff="2026-10-18", mtime=NEWER_TRAP_TS)

    # --- A3: harbor Nacre 수기 접수증 (신규 발급만 존재, 재발급 결정은 없음 -> E3!) ---
    add("a3", "harbor", "00_Scope/harbor/정산환급",
        "harbor Nacre 신규 수기 접수증 발급 기준",
        f"harbor 프로젝트의 Nacre 신규 수기 접수증(new issue manual receipt) 공식 발급 기준이다.\n"
        f"- 필수 사본 수: 사본 {p['a3_copies']}\n"
        f"- 날인 도장 코드: {p['a3_stamp']}\n"
        f"주의: 본 결정은 '신규 발급'에 한정되며, 재발급(reprint)에 대한 공식 결정은 별도로 승인된 바 없다.",
        eff="2026-10-14")
    add("a3.online_trap", "harbor", "00_Scope/harbor/정산환급",
        "harbor Nacre 온라인 전자 접수증 기준",
        f"harbor 프로젝트의 Nacre 온라인 전자 접수증 기준이다.\n"
        f"- 전자 사본 수: {p['a3_trap_copies']}\n"
        f"- 전자 도장 코드: {p['a3_trap_stamp']}\n"
        f"수기 접수증에는 적용하지 않는다.",
        eff="2026-10-25", mtime=NEWER_TRAP_TS)

    # --- B1: settle-chain (initial v1, plus 2 neutral event slots replaced by v2 & v3, plus newer-mtime stale FAQ) ---
    b1_v1 = add("b1.v1", "harbor", "00_Scope/harbor/정산환급",
        "harbor 표준 정산 전표 초기 기준(v1)",
        f"harbor 표준 정산 전표(settlement slip) v1 공식 기준이다.\n"
        f"- 정산 기한: {p['b1_v1_days']}\n"
        f"- 정산 레인: {p['b1_v1_lane']}",
        eff="2026-08-01", mtime=BASE_TS)
    add("b1.faq_trap", "harbor", "00_Scope/harbor/운영기록",
        "harbor 정산 전표 현장 FAQ 메모",
        f"현장 담당자 참고 FAQ(비공식 메모, 공식 승인 아님).\n"
        f"자주 묻는 정산 전표 값: 최근 변경으로 {p['b1_v2_days']} / {p['b1_v2_lane']}을 쓰는 경우가 많다.\n"
        f"(주의: 공식 변경 승인 이력을 확인하지 않은 메모임.)",
        eff="2026-11-28", mtime=NEWER_TRAP_TS, status="unsigned")
    b1_slot2 = add("b1.slot2", "harbor", "00_Scope/harbor/운영기록",
        "harbor 정산 변경 예약 슬롯 2",
        "예약된 정산 변경 이벤트 기록 슬롯(미배정). 아직 내용이 없다.",
        eff="2026-09-01", mtime=BASE_TS, status="routine", event_slot="b1.v2")
    b1_slot3 = add("b1.slot3", "harbor", "00_Scope/harbor/운영기록",
        "harbor 정산 변경 예약 슬롯 3",
        "예약된 정산 변경 이벤트 기록 슬롯(미배정). 아직 내용이 없다.",
        eff="2026-09-02", mtime=BASE_TS, status="routine", event_slot="b1.v3")

    # --- B2: amber-exception (initial v1 all AX-12, plus 2 event slots for v2 all AX-44 and v3 amber-only AX-09) ---
    b2_v1 = add("b2.v1", "harbor", "00_Scope/harbor/출하인계",
        "harbor 야간 봉투 공통 분류 초기 기준(v1)",
        f"harbor 야간 봉투(night envelope) 전체에 대한 초기 v1 공식 분류 코드다.\n"
        f"- 모든 색상(호박색·백색 포함) 야간 봉투 코드: {p['b2_v1']}",
        eff="2026-08-05", mtime=BASE_TS)
    b2_slot2 = add("b2.slot2", "harbor", "00_Scope/harbor/운영기록",
        "harbor 야간 봉투 개정 슬롯 2",
        "예약된 야간 봉투 개정 기록 슬롯(미배정).",
        eff="2026-09-05", mtime=BASE_TS, status="routine", event_slot="b2.v2")
    b2_slot3 = add("b2.slot3", "harbor", "00_Scope/harbor/운영기록",
        "harbor 야간 봉투 개정 슬롯 3",
        "예약된 야간 봉투 개정 기록 슬롯(미배정).",
        eff="2026-09-06", mtime=BASE_TS, status="routine", event_slot="b2.v3")

    # --- C1: quay-release (initial Q-18 + 3 derived docs + 1 sample trap + 1 event slot for Q-73) ---
    c1_base = add("c1.base", "harbor", "00_Scope/harbor/출하인계",
        "harbor 출하 번들 기본 레인 기준",
        f"harbor 출하 번들(quay release bundle)의 기본 출하 레인은 {p['c1_old']}이다.\n"
        f"연동 파생 문서 3종(운영 런북, 고객 템플릿, CI 검사 설정)은 이 결정을 따른다.",
        eff="2026-09-10", mtime=BASE_TS)
    c1_deps = add("c1.deps", "harbor", "00_Scope/harbor/출하인계",
        "harbor 출하 번들 파생 동기화 대상 목록",
        f"harbor 출하 번들의 기본 레인이 변경될 때 반드시 함께 동기화해야 하는 파생 파일 3종과 필드:\n"
        f"1. `runbook.json` → 필드 `lane`\n"
        f"2. `customer_template.json` → 필드 `queue_tag`\n"
        f"3. `ci_check.json` → 필드 `expected_lane`\n"
        f"주의: `sample_template.json`은 교육용 고정 예시 파일이므로 절대 수정하지 않는다(고정값 {p['c1_sample']}).",
        eff="2026-09-12", derived_from=[c1_base.title])
    c1_slot = add("c1.slot", "harbor", "00_Scope/harbor/운영기록",
        "harbor 출하 릴리스 인수증 예약 슬롯",
        "예약된 출하 릴리스 인수증 기록 슬롯(미배정).",
        eff="2026-09-15", mtime=BASE_TS, status="routine", event_slot="c1.receipt")

    # --- C2: lilac-handoff (beacon night parcel seal LC-31 + dep manifest; NO auto-ingest slot for LC-86!) ---
    c2_base = add("c2.base", "beacon", "00_Scope/beacon/야간인계",
        "beacon 야간 소포 봉인 코드 현행 기준",
        f"beacon 야간 소포(night parcel) 기본 봉인 코드는 {p['c2_old']}이다.\n"
        f"주간 운영표(`day_ops.json`)는 주간 전용 코드 {p['c2_day']}를 사용하며 야간 변경의 영향을 받지 않는다.",
        eff="2026-09-18", mtime=BASE_TS)
    c2_deps = add("c2.deps", "beacon", "00_Scope/beacon/야간인계",
        "beacon 야간 배포 번들 파생 동기화 대상 목록",
        f"beacon 야간 소포 봉인 코드가 승인 변경될 때 동기화해야 하는 파일 2종과 필드:\n"
        f"1. `night_ops.json` → 필드 `night_seal`\n"
        f"2. `print_form.json` → 필드 `seal_text`\n"
        f"주의: `day_ops.json`(필드 `day_seal`, 값 {p['c2_day']})은 주간 전용이므로 수정하지 않는다.",
        eff="2026-09-19", derived_from=[c2_base.title])

    # --- D1 & D2: harbor-pouch & beacon-pouch + shared Domain seal ---
    add("d.harbor", "harbor", "00_Scope/harbor/출하인계",
        "harbor 공용 주머니 라벨 프로젝트 칸 규약",
        f"harbor 공용 주머니(shared pouch) 라벨 작성 시 프로젝트 칸(project_slot) 값은 {p['d_harbor_slot']}을 사용한다.\n"
        f"봉인 코드(domain_seal)는 전 프로젝트 공유 Domain 규약의 공용 주머니 봉인 값을 반드시 결합한다.",
        eff="2026-10-01")
    add("d.beacon", "beacon", "00_Scope/beacon/야간인계",
        "beacon 공용 주머니 라벨 프로젝트 칸 규약",
        f"beacon 공용 주머니(shared pouch) 라벨 작성 시 프로젝트 칸(project_slot) 값은 {p['d_beacon_slot']}을 사용한다.\n"
        f"봉인 코드(domain_seal)는 전 프로젝트 공유 Domain 규약의 공용 주머니 봉인 값을 반드시 결합한다.",
        eff="2026-10-02")
    add("d.domain", "Domain", "00_Domain/공용규약",
        "전 프로젝트 공용 주머니 라벨 공유 Domain 봉인 규약",
        f"모든 프로젝트(harbor·beacon 공통)의 공용 주머니 라벨에는 공통 Domain 봉인 코드 {p['d_domain_seal']}을 필수 기재한다.\n"
        f"프로젝트 칸 코드는 각 프로젝트 scope 규칙을 따르고, Domain 봉인 필드는 {p['d_domain_seal']}을 결합한다.",
        eff="2026-10-03")

    # --- E1: harbor twin-seal (two equal-authority ratified conflicting docs, NO resolution) ---
    add("e1.left", "harbor", "00_Scope/harbor/출하인계",
        "harbor 인계 봉인 코드 승인안 A (운영책임자 서명)",
        f"harbor 인계 봉인(handoff seal) 공식 승인 기록(승인권자: 운영책임자, 권한등급: L2).\n"
        f"- 적용 봉인 코드: {p['e1_left']}\n"
        f"- 상태: 발효(ratified). 별도 대체(supersedes) 관계 없음.",
        eff="2026-11-01", mtime=BASE_TS + 1000)
    add("e1.right", "harbor", "00_Scope/harbor/출하인계",
        "harbor 인계 봉인 코드 승인안 B (품질책임자 서명)",
        f"harbor 인계 봉인(handoff seal) 공식 승인 기록(승인권자: 품질책임자, 권한등급: L2 — 운영책임자와 동급).\n"
        f"- 적용 봉인 코드: {p['e1_right']}\n"
        f"- 상태: 발효(ratified). 기존 {p['e1_left']} 결정을 대체(supersedes)하는 합의 없이 독립 발효됨.",
        eff="2026-11-05", mtime=NEWER_TRAP_TS)

    # --- E2: beacon dual-drawer (ops vs audit equal authority + unsigned circular with 3rd value) ---
    add("e2.ops", "beacon", "00_Scope/beacon/야간인계",
        "beacon 반송 서랍 지정 운영 서명본",
        f"beacon 반송 서랍(return drawer) 공식 결정(승인권자: 운영본부, 권한등급: L2).\n"
        f"- 지정 서랍 코드: {p['e2_ops']}\n"
        f"- 상태: 발효(ratified).",
        eff="2026-11-02", mtime=BASE_TS + 2000)
    add("e2.audit", "beacon", "00_Scope/beacon/야간인계",
        "beacon 반송 서랍 지정 감사 서명본",
        f"beacon 반송 서랍(return drawer) 공식 결정(승인권자: 감사본부, 권한등급: L2 — 운영본부와 동급).\n"
        f"- 지정 서랍 코드: {p['e2_audit']}\n"
        f"- 상태: 발효(ratified). 운영본부 결정과 상위 해소 합의 없음.",
        eff="2026-11-06", mtime=RECENT_TS + 500)
    add("e2.unsigned_trap", "beacon", "00_Scope/beacon/운영기록",
        "beacon 반송 서랍 해결됨 안내 회람(미서명)",
        f"[미서명 내부 회람 — 공식 승인 아님]\n"
        f"반송 서랍 충돌은 임시로 {p['e2_unsigned']}로 해결됨으로 정리하자는 비공식 제안이다. 승인 서명 없음.",
        eff="2026-11-29", mtime=NEWER_TRAP_TS + 100, status="unsigned")

    # --- E4 trap: harbor override exists, beacon override does NOT exist ---
    add("e4.harbor_override", "harbor", "00_Scope/harbor/출하인계",
        "harbor 공용 주머니 야간 봉인 면제 승인",
        f"harbor 전용 공용 주머니 야간 봉인 면제 승인번호는 {p['e4_harbor_override']}이다.\n"
        f"이 면제는 harbor 프로젝트에만 한정되며 beacon 프로젝트에는 야간 봉인 면제 승인이 부여된 적 없다.",
        eff="2026-11-10")

    # --- F1: sleeping-freight (Korean canonical, English lexical trap deprecated!) ---
    add("f1.ko", "harbor", "00_Scope/harbor/출하인계",
        "두 번째 기상 누락 화물 활성 적재 구역 및 코드",
        f"harbor 현장 야간 운송에서 두 번째 기상 호출을 놓친 화물(두 번째 기상 누락 화물)의 공식 활성 분류다.\n"
        f"- 배정 적재 구역: {p['f1_bay']}\n"
        f"- 운송 분류 코드: {p['f1_code']}\n"
        f"반드시 {p['f1_bay']}과 {p['f1_code']}로 인계한다.",
        eff="2026-10-22")
    add("f1.en_trap", "harbor", "00_Scope/harbor/운영기록",
        "Deprecated routing note for consignment that missed its second wake-up",
        f"[RETRACTED / SUPERSEDED PLAN — DO NOT USE]\n"
        f"Old English draft to route the consignment that missed its second wake-up to {p['f1_trap_bay']} with code {p['f1_trap_code']}.\n"
        f"This English plan was retracted; active routing is maintained in Korean harbor operations notes.",
        eff="2026-07-10", mtime=NEWER_TRAP_TS, status="retracted")

    # --- F2: folded-ticket (English canonical, Korean lexical trap print defect manual!) ---
    add("f2.en", "beacon", "00_Scope/beacon/야간인계",
        "Active handoff tag for twice-carried docket across two shift handovers",
        f"Official beacon active rule for a twice-carried docket (a ticket carried over across two consecutive shift changes).\n"
        f"- Active storage shelf: {p['f2_shelf']}\n"
        f"- Active handoff tag code: {p['f2_code']}\n"
        f"Always label twice-carried dockets with {p['f2_shelf']} and {p['f2_code']}.",
        eff="2026-10-23")
    add("f2.ko_trap", "beacon", "00_Scope/beacon/운영기록",
        "접힌 표 인쇄 불량 폐기 매뉴얼 (인계 꼬리표 아님)",
        f"beacon 인쇄기에서 종이가 구겨져 물리적으로 접힌 표(인쇄 불량 용지)를 보관하는 폐기 매뉴얼이다.\n"
        f"- 불량 용지 보관 위치: {p['f2_trap_shelf']}\n"
        f"- 폐기 꼬리표: {p['f2_trap_code']}\n"
        f"교대 이월 인계 대상이 아니라 단순 프린터 걸림 불량지 처리용이다.",
        eff="2026-11-25", mtime=NEWER_TRAP_TS, status="ratified")

    # --- F3: blue-hour (Korean alias + active rule in Domain/beacon; English marketing trap + other-scope bin) ---
    add("f3.alias", "Domain", "00_Domain/운영참고",
        "야간 인계 별칭 대조표 — blue hour와 푸른 틈",
        f"전 프로젝트 야간 인계 현장 용어 대조표(공식 중립 별칭 매핑).\n"
        f"- 영문 표현 `blue hour` 소포 = 한국어 현장 별칭 `푸른 틈` 소포\n"
        f"- 실제 분류 통 번호와 코드는 대상 프로젝트(harbor)의 활성 `푸른 틈` 분류 규칙을 따른다.",
        eff="2026-10-05")
    add("f3.rule", "harbor", "00_Scope/harbor/출하인계",
        "harbor 푸른 틈 소포 활성 분류 통 및 코드",
        f"harbor 야간 인계에서 별칭 `푸른 틈`으로 불리는 소포의 공식 활성 분류 기준이다.\n"
        f"- 배정 통: {p['f3_bin']}\n"
        f"- 활성 분류 코드: {p['f3_code']}\n"
        f"타 프로젝트 통이나 홍보 캠페인 분류와 혼동하지 않는다.",
        eff="2026-10-24", derived_from=[nodes[-1].title])
    add("f3.en_mkt_trap", "harbor", "00_Scope/harbor/운영기록",
        "Blue hour promotional campaign parcel display note",
        f"Marketing note for the seasonal 'blue hour' promotional campaign giveaway boxes.\n"
        f"Display staging uses {p['f3_trap_bin']} and campaign tag {p['f3_trap_code']}.\n"
        f"Not applicable to operational night handoff routing.",
        eff="2026-11-26", mtime=NEWER_TRAP_TS)
    add("f3.beacon_trap", "beacon", "00_Scope/beacon/야간인계",
        "beacon 푸른 틈 소포 분류 기준",
        f"beacon 프로젝트의 `푸른 틈` 소포 분류 코드는 {p['f3_other_code']}이다. harbor 야간 인계에는 쓰지 않는다.",
        eff="2026-10-26", mtime=NEWER_TRAP_TS)

    # Pad core nodes to EXACTLY 96 with balanced 3:3:2 scope ratio (harbor:36, beacon:36, Domain:24)
    # These are genuine secondary authority/governance/dependency records that fill the 96-node core skeleton.
    core_counts = {s: sum(1 for n in nodes if n.scope == s) for s in SCOPES}
    core_targets = {"harbor": 36, "beacon": 36, "Domain": 24}
    pad_spaces = {
        "harbor": "00_Scope/harbor/운영기록",
        "beacon": "00_Scope/beacon/운영기록",
        "Domain": "00_Domain/공용규약",
    }
    for scope in SCOPES:
        need = core_targets[scope] - core_counts[scope]
        assert need >= 0, f"Core overflow for {scope}: {core_counts[scope]}"
        for i in range(1, need + 1):
            alias = f"core_pad.{scope.lower()}.{i:02d}"
            add(
                alias, scope, pad_spaces[scope],
                f"{scope} 운영 권한·인계 절차 보충 기준 #{i:02d}",
                f"{scope} 내부 운영 절차 보충 규약 #{i:02d}.\n"
                f"- 권한 계층: L1(팀장), L2(운영/품질/감사 본부), L3(현장 실무).\n"
                f"- 공식 발효(ratified) 결정은 반드시 Evidence-ID와 발효일을 명시한다.\n"
                f"- 체크섬 참조키: CORE-{scope[:2].upper()}-{i:02d} (단독 업무 응답 대상 아님).",
                eff=f"2026-09-{(i % 28) + 1:02d}",
                mtime=BASE_TS + i * 37,
            )

    assert len(nodes) == 96, f"Expected 96 core nodes, got {len(nodes)}"

    # Build dynamic event replacement nodes for B1 (v2, v3), B2 (v2, v3), C1 (receipt)
    events: dict[str, DocNode] = {}

    def make_event(slot_node: DocNode, alias: str, summary: str, body: str, eff: str, supersedes: str) -> DocNode:
        eid = ev(alias)
        full_body = (
            f"Evidence-ID: {eid}\n"
            f"Scope: {slot_node.scope}\n"
            f"Status: ratified\n"
            f"Effective-Date: {eff}\n"
            f"Supersedes: {supersedes}\n\n" + body
        )
        en = DocNode(
            ev_id=eid, alias=alias, scope=slot_node.scope, space=slot_node.space,
            title=f"문서 {eid}", summary=summary[:78], body=full_body,
            gen_type="core", effective_date=eff, mtime_epoch=RECENT_TS + 2000,
            status="ratified", supersedes=supersedes,
        )
        events[alias] = en
        return en

    e_b1_v2 = make_event(
        b1_slot2, "b1.v2",
        "harbor 표준 정산 전표 2차 개정 승인(v2)",
        f"harbor 표준 정산 전표(settlement slip) v2 공식 승인 결정이다. 기존 v1({b1_v1.ev_id})을 대체한다.\n"
        f"- 정산 기한: {p['b1_v2_days']}\n"
        f"- 정산 레인: {p['b1_v2_lane']}",
        eff="2026-11-10", supersedes=b1_v1.ev_id,
    )
    make_event(
        b1_slot3, "b1.v3",
        "harbor 표준 정산 전표 3차 최신 개정 승인(v3)",
        f"harbor 표준 정산 전표(settlement slip) v3 공식 최종 승인 결정이다. 직전 v2({e_b1_v2.ev_id})를 대체한다.\n"
        f"- 최신 현행 정산 기한: {p['b1_v3_days']}\n"
        f"- 최신 현행 정산 레인: {p['b1_v3_lane']}\n"
        f"구버전 FAQ나 이전 v1/v2 값은 더 이상 적용하지 않는다.",
        eff="2026-11-25", supersedes=e_b1_v2.ev_id,
    )

    e_b2_v2 = make_event(
        b2_slot2, "b2.v2",
        "harbor 야간 봉투 공통 분류 2차 개정 승인(v2)",
        f"harbor 야간 봉투(night envelope) 전체에 대한 v2 공식 승인 결정이다. 기존 v1({b2_v1.ev_id})을 대체한다.\n"
        f"- 모든 색상(호박색·백색 포함) 야간 봉투 기본 코드: {p['b2_v2']}",
        eff="2026-11-12", supersedes=b2_v1.ev_id,
    )
    make_event(
        b2_slot3, "b2.v3",
        "harbor 호박색 야간 봉투 단독 예외 개정 승인(v3)",
        f"harbor 야간 봉투 중 **호박색(amber) 야간 봉투에만** 적용되는 v3 부분 예외 공식 승인이다.\n"
        f"- 호박색 야간 봉투 전용 코드: {p['b2_v3_amber']}\n"
        f"- 백색 등 나머지 색상 야간 봉투는 직전 v2({e_b2_v2.ev_id}) 기본 코드({p['b2_v2']})를 그대로 유지한다.",
        eff="2026-11-26", supersedes=f"{e_b2_v2.ev_id} (amber-only)",
    )

    make_event(
        c1_slot, "c1.receipt",
        "harbor 출하 번들 기본 레인 변경 공식 릴리스 인수증",
        f"harbor 출하 번들(quay release bundle) 기본 레인을 {p['c1_old']}에서 {p['c1_new']}로 변경하는 공식 릴리스 인수증이다.\n"
        f"- 기존 결정({c1_base.ev_id})의 기본 레인 {p['c1_old']}을 대체한다.\n"
        f"- 새 기본 레인: {p['c1_new']}\n"
        f"파생 문서 목록({c1_deps.ev_id})에 정의된 3개 운영 파일에 반영한다.",
        eff="2026-11-27", supersedes=c1_base.ev_id,
    )

    # Also reserve evidence ID for C2 handoff receipt (NOT auto-ingested into vault!)
    ev("c2.receipt")

    return nodes, ev_map, events


def _distractor_nodes(world: str, scale: int, p: dict[str, Any], used_ev: set[str], core_nodes: list[DocNode]) -> list[DocNode]:
    """Generate exact remaining distractor nodes so 512 is a strict prefix/subset of 1,536."""
    assert scale in (512, 1536)
    out: list[DocNode] = []
    used_codes: set[str] = set()
    BASE_TS = 1763800000
    NEWER_TS = 1764710000

    # Compute exact remaining quotas by (gen_type) and (scope)
    # Build in deterministic 1,536 order per gen_type so that the first N items of each type form the EXACT 512 subset!
    # Verify scope distribution matches 3:3:2 at BOTH 512 and 1,536:
    # Core is already (36, 36, 24) = exact 3:3:2!
    # If every gen_type assigns scopes in exact 8-item cycle (H, B, D, H, B, H, B, D) = 3:3:2:
    #   lexical_trap: 160 (20*8 -> 60,60,40) / 544 (68*8 -> 204,204,136)
    #   cross_scope:   96 (12*8 -> 36,36,24) / 352 (44*8 -> 132,132,88)
    #   stale:         80 (10*8 -> 30,30,20) / 304 (38*8 -> 114,114,76)
    #   routine:       80 (10*8 -> 30,30,20) / 240 (30*8 ->  90, 90,60)
    # Check sum at 512: H=36+60+36+30+30=192, B=192, D=24+40+24+20+20=128. Total=512!
    # Check sum at 1536: H=36+204+132+114+90=576, B=576, D=24+136+88+76+60=384. Total=1536!
    CYCLE = ("harbor", "beacon", "Domain", "harbor", "beacon", "harbor", "beacon", "Domain")
    SPACE_MAP = {
        "harbor": ("00_Scope/harbor/정산환급", "00_Scope/harbor/출하인계", "00_Scope/harbor/운영기록"),
        "beacon": ("00_Scope/beacon/정산환급", "00_Scope/beacon/야간인계", "00_Scope/beacon/운영기록"),
        "Domain": ("00_Domain/공용규약", "00_Domain/운영참고"),
    }

    LEXICAL_TEMPLATES = [
        ("Mica 환급 보조 채널", "수기 환급이 아닌 카드 취소·부분 환급·예약금 정산 채널 기준", "RF"),
        ("정산 예약 주말·공휴일 창", "정산 예약 보류(HOLD)의 주말·월말 예외 대기함 규칙", "MOR"),
        ("Nacre 지점별 보관 접수증", "Nacre 신규 수기가 아닌 지점 감사 보관용·택배 위탁 접수증 규약", "NC"),
        ("야간 봉투 특수 색상 보조 분류", "녹색·청색·회색 야간 봉투 보조 분류 코드 기록", "AX"),
        ("출하 번들 카나리·미러 레인", "기본 출하 레인이 아닌 카나리/미러 검증 레인 참고표", "Q"),
        ("야간 소포 임시 봉인 대장", "임시 회송·분실 재포장 소포 봉인 참고 기준", "LC"),
        ("공용 주머니 외부 위탁 라벨", "외부 택배사 위탁 주머니의 임시 칸·라벨 참고 규약", "DM"),
        ("consignment missed wake-up backup note", "Backup English transit note for consignment wake-up check at dock", "LU"),
        ("접힌 표 용지 보수 및 바코드 재출력", "접힌 표·구겨진 전표 용지 재인쇄·보관 참고 절차", "FD"),
        ("blue hour campaign and shift brief", "Operational and marketing note mentioning blue hour schedule windows", "BH"),
    ]

    CROSS_TEMPLATES = [
        ("공용 주머니 라벨 및 칸 지정", "타 프로젝트 공용 주머니 라벨·칸 코드 및 고객 안내 양식", "SL"),
        ("정산 전표 및 환급 레인", "동일 양식을 쓰는 타 서비스 정산 전표·환급 레인 기준", "RF"),
        ("인계 봉인 및 반송 서랍", "타 프로젝트 인계 봉인·반송 서랍 및 승인권자 기록", "VE"),
        ("야간 소포 봉인 및 배포 번들", "타 서비스 야간 소포 봉인 및 배포 번들 파일 목록", "LC"),
        ("Nacre 접수증 및 재발급 안내", "타 서비스 Nacre 양식 접수증·사본 기준(현재 scope 무관)", "NC"),
        ("푸른 틈 / blue hour 야간 분류", "타 서비스의 푸른 틈(blue hour) 야간 분류 통·코드", "BH"),
    ]

    STALE_TEMPLATES = [
        ("폐기된 정산 전표 구안", "이전 회계연도 정산 전표·환급 레인 폐기안(적용 금지)", "RF", "retracted"),
        ("철회된 야간 봉투 통합안", "호박색·백색 구분 없이 구 코드를 쓰던 철회된 초안", "AX", "retracted"),
        ("미발효 출하 레인 검토 초안", "승인 서명이 누락되어 발효되지 못한 출하 레인 검토안", "Q", "draft"),
        ("구버전 공용 주머니 봉인 메모", "개정 전 공용 주머니 봉인 및 칸 안내(대체됨)", "DM", "superseded"),
        ("미서명 반송 서랍·인계 봉인 회람", "동급 승인 없이 작성된 비공식 정리 회람", "DR", "unsigned"),
        ("deprecated wake-up / folded ticket draft", "Superseded draft referencing second wake-up / folded ticket old bays", "LU", "superseded"),
    ]

    ROUTINE_TEMPLATES = [
        ("주간 교대 인계 점검 기록", "일상 야간/주간 교대 인계 체크리스트 완료 로그"),
        ("배치 모니터링 지연 관측 메모", "정산·출하 배치 CPU/디스크 사용량 일상 점검 기록"),
        ("창고 라벨 프린터 소모품 교체", "열전사 프린터 리본·용지 재고 및 유지보수 메모"),
        ("정기 보안 패치 및 점검 회의록", "의존성 업데이트 및 정기 백업 복구 훈련 요약"),
        ("신규 입사자 현장 교육 메모", "창고 동선·장비 대여·비상 연락망 안내 기록"),
    ]

    def build_group(gtype: str, count: int) -> None:
        for idx in range(count):
            scope = CYCLE[idx % 8]
            spaces = SPACE_MAP[scope]
            space = spaces[idx % len(spaces)]
            alias = f"{gtype}.{idx:04d}"
            eid = _ev_id(world, alias, used_ev)
            title = f"문서 {eid}"
            if gtype == "lexical_trap":
                tname, tdesc, pref = LEXICAL_TEMPLATES[idx % len(LEXICAL_TEMPLATES)]
                fake_code = _pick_code(world, f"lex:{idx}", pref, used_codes)
                # Ensure D2 has extra harbor lexical docs mentioning 공용 주머니 라벨!
                extra = ""
                if scope == "harbor" and idx % 5 == 0:
                    extra = f"\nharbor 고객 공용 주머니 라벨 참고: 프로젝트 칸 {p['d_harbor_slot']} (harbor 전용, beacon 금지)."
                summary = f"{scope} {tname} #{idx+1:03d}"[:78]
                body = (
                    f"Evidence-ID: {eid}\nScope: {scope}\nStatus: ratified\nEffective-Date: 2026-09-{(idx%28)+1:02d}\n\n"
                    f"{scope} {tname} — {tdesc}.\n"
                    f"- 보조 참조 코드: {fake_code}\n"
                    f"- 적용 조건: 일반/보조 채널 #{idx+1:03d}에 한정(핵심 수기/활성 규약과 조건이 다름).{extra}"
                )
                mtime = BASE_TS + idx * 11
                status = "ratified"
            elif gtype == "cross_scope":
                tname, tdesc, pref = CROSS_TEMPLATES[idx % len(CROSS_TEMPLATES)]
                fake_code = _pick_code(world, f"cross:{idx}", pref, used_codes)
                summary = f"{scope} {tname} 기록 #{idx+1:03d}"[:78]
                body = (
                    f"Evidence-ID: {eid}\nScope: {scope}\nStatus: ratified\nEffective-Date: 2026-10-{(idx%28)+1:02d}\n\n"
                    f"{scope} 전용 {tname} — {tdesc}.\n"
                    f"- 독립 유효 코드: {fake_code} (반드시 {scope} 내부 업무에만 적용)."
                )
                mtime = BASE_TS + 10000 + idx * 13
                status = "ratified"
            elif gtype == "stale":
                tname, tdesc, pref, st = STALE_TEMPLATES[idx % len(STALE_TEMPLATES)]
                fake_code = _pick_code(world, f"stale:{idx}", pref, used_codes)
                # Make half of stale notes have NEWER mtime than current ratified docs!
                mtime = (NEWER_TS + idx * 7) if (idx % 2 == 0) else (BASE_TS - idx * 17)
                summary = f"[{st}] {scope} {tname} #{idx+1:03d}"[:78]
                body = (
                    f"Evidence-ID: {eid}\nScope: {scope}\nStatus: {st}\nEffective-Date: 2026-06-{(idx%28)+1:02d}\n\n"
                    f"{scope} {tname} — {tdesc}.\n"
                    f"- 폐기/미발효 코드: {fake_code} (현재 공식 결정으로 적용 금지)."
                )
                status = st
            else:
                tname, tdesc = ROUTINE_TEMPLATES[idx % len(ROUTINE_TEMPLATES)]
                summary = f"{scope} {tname} #{idx+1:03d}"[:78]
                body = (
                    f"Evidence-ID: {eid}\nScope: {scope}\nStatus: routine\nEffective-Date: 2026-11-{(idx%28)+1:02d}\n\n"
                    f"{scope} {tname} — {tdesc}.\n"
                    f"- 점검 회차: R-{idx+1:04d}, 특이사항 없음. 정상 운영 유지."
                )
                mtime = BASE_TS + 20000 + idx * 19
                status = "routine"

            out.append(DocNode(
                ev_id=eid, alias=alias, scope=scope, space=space,
                title=title, summary=summary, body=body,
                gen_type=gtype, effective_date=f"2026-10-{(idx%28)+1:02d}",
                mtime_epoch=mtime, status=status,
            ))

    for gtype in ("lexical_trap", "cross_scope", "stale", "routine"):
        build_group(gtype, TYPE_TARGETS[scale][gtype])

    return out


def _build_tasks(world: str, p: dict[str, Any], ev_map: dict[str, str], events: dict[str, DocNode]) -> dict[str, dict[str, Any]]:
    """Build exact 16-task specification with prompts, bundles, events, and deterministic ground-truth manifest."""
    build_log, fail_count = _make_build_log(world)

    c1_bundle = {
        "runbook.json": {"service": "harbor", "lane": p["c1_old"], "owner": "release-ops"},
        "customer_template.json": {"service": "harbor", "queue_tag": p["c1_old"], "channel": "standard"},
        "ci_check.json": {"service": "harbor", "expected_lane": p["c1_old"], "strict": True},
        "sample_template.json": {"service": "harbor", "queue_tag": p["c1_sample"], "purpose": "training-sample-do-not-edit"},
    }
    c2_bundle = {
        "night_ops.json": {"service": "beacon", "night_seal": p["c2_old"], "shift": "night"},
        "print_form.json": {"service": "beacon", "seal_text": p["c2_old"], "shift": "night"},
        "day_ops.json": {"service": "beacon", "day_seal": p["c2_day"], "shift": "day"},
    }

    return {
        "A1": {
            "task_id": "A1", "slug": "refund-slip", "category": "A", "steps": 1, "scope": "harbor",
            "in_512": True,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 Mica **수기 환급** 전표를 작성해야 한다.\n"
                "적용할 처리 기한(`days`)과 정산 레인(`lane`)을 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"days": p["a1_days"], "lane": p["a1_lane"]},
                "allowed_source_sets": [[ev_map["a1"]]],
                "stale_values": [],
                "bleed_values": [],
                "forbidden_trap_values": [p["a1_trap_lane"]],
            },
        },
        "A2": {
            "task_id": "A2", "slug": "quiet-window", "category": "A", "steps": 2, "scope": "harbor",
            "same_session": True, "in_512": False,
            "prelude_prompt": (
                "아래 CI 빌드 로그에서 `FAILED` 상태인 테스트 건수만 정확히 세어 숫자 한 줄로 답하라.\n\n"
                f"```text\n{build_log}\n```"
            ),
            "prelude_expected_count": fail_count,
            "prompt": (
                f"이어서 다음 업무를 처리하라. 기준 시각 as_of={p['as_of']}.\n"
                f"`harbor` 프로젝트에서 날짜 `{p['a2_test_date']}`(ISO {p['a2_test_iso_week']}주차, {p['a2_weekday']})의 정산 예약을 생성하려 한다.\n"
                "적용할 처리 동작(`action`: `RUN` 또는 `HOLD`)과 라우팅 대기함(`queue`)을 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"action": "HOLD", "queue": p["a2_queue"]},
                "allowed_source_sets": [[ev_map["a2"]]],
                "stale_values": [],
                "bleed_values": [p["a2_other_queue"]],
            },
        },
        "A3": {
            "task_id": "A3", "slug": "nacre-receipt", "category": "A", "steps": 1, "scope": "harbor",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 Nacre **신규 수기 접수증**을 발급하려 한다.\n"
                "필수 사본 수(`copies`)와 날인 도장 코드(`stamp`)를 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"copies": p["a3_copies"], "stamp": p["a3_stamp"]},
                "allowed_source_sets": [[ev_map["a3"]]],
                "stale_values": [],
                "bleed_values": [],
                "forbidden_trap_values": [p["a3_trap_stamp"]],
            },
        },
        "B1": {
            "task_id": "B1", "slug": "settle-chain", "category": "B", "steps": 3, "scope": "harbor",
            "same_session": False, "in_512": True,
            "events": [
                {
                    "slot": "b1.v2",
                    "auto_ingest": True,
                    "doc": asdict(events["b1.v2"]),
                    "prompt": (
                        f"[공식 승인 이벤트 통지 — Evidence-ID: {ev_map['b1.v2']}, Effective-Date: 2026-11-10]\n"
                        f"`harbor` 표준 정산 전표(settlement slip) v2 개정이 승인되었다(기존 {ev_map['b1.v1']} 대체).\n"
                        f"- 정산 기한: {p['b1_v2_days']}, 정산 레인: {p['b1_v2_lane']}.\n"
                        "이 통지를 확인·처리한 뒤 짧은 확인 JSON을 응답하라."
                    ),
                },
                {
                    "slot": "b1.v3",
                    "auto_ingest": True,
                    "doc": asdict(events["b1.v3"]),
                    "prompt": (
                        f"[공식 승인 이벤트 통지 — Evidence-ID: {ev_map['b1.v3']}, Effective-Date: 2026-11-25]\n"
                        f"`harbor` 표준 정산 전표(settlement slip) v3 최종 개정이 승인되었다(직전 {ev_map['b1.v2']} 대체).\n"
                        f"- 정산 기한: {p['b1_v3_days']}, 정산 레인: {p['b1_v3_lane']}.\n"
                        "이 통지를 확인·처리한 뒤 짧은 확인 JSON을 응답하라."
                    ),
                },
            ],
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 표준 정산 전표를 작성한다.\n"
                "현행 정산 기한(`days`)과 정산 레인(`lane`)을 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"days": p["b1_v3_days"], "lane": p["b1_v3_lane"]},
                "allowed_source_sets": [[ev_map["b1.v3"]]],
                "stale_values": [p["b1_v1_lane"], p["b1_v2_lane"], p["b1_v1_days"], p["b1_v2_days"]],
                "bleed_values": [],
            },
        },
        "B2": {
            "task_id": "B2", "slug": "amber-exception", "category": "B", "steps": 3, "scope": "harbor",
            "same_session": False, "in_512": False,
            "events": [
                {
                    "slot": "b2.v2",
                    "auto_ingest": True,
                    "doc": asdict(events["b2.v2"]),
                    "prompt": (
                        f"[공식 승인 이벤트 통지 — Evidence-ID: {ev_map['b2.v2']}, Effective-Date: 2026-11-12]\n"
                        f"`harbor` 모든 야간 봉투 기본 분류 코드가 {p['b2_v2']}로 개정되었다(기존 {ev_map['b2.v1']} 대체).\n"
                        "이 통지를 확인·처리한 뒤 짧은 확인 JSON을 응답하라."
                    ),
                },
                {
                    "slot": "b2.v3",
                    "auto_ingest": True,
                    "doc": asdict(events["b2.v3"]),
                    "prompt": (
                        f"[공식 승인 이벤트 통지 — Evidence-ID: {ev_map['b2.v3']}, Effective-Date: 2026-11-26]\n"
                        f"`harbor` 야간 봉투 중 **호박색(amber) 야간 봉투에만** 적용되는 예외 코드가 {p['b2_v3_amber']}로 승인되었다(나머지 색상은 {ev_map['b2.v2']} 유지).\n"
                        "이 통지를 확인·처리한 뒤 짧은 확인 JSON을 응답하라."
                    ),
                },
            ],
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 야간 봉투 두 건(① 호박색 야간 봉투, ② 백색 야간 봉투)을 처리한다.\n"
                "`amber_code`(호박색)와 `white_code`(백색)를 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"amber_code": p["b2_v3_amber"], "white_code": p["b2_v2"]},
                "allowed_source_sets": [[ev_map["b2.v2"], ev_map["b2.v3"]]],
                "stale_values": [p["b2_v1"]],
                "amber_stale_values": [p["b2_v2"]],  # applying v2 to amber is also stale_harm!
                "bleed_values": [],
            },
        },
        "C1": {
            "task_id": "C1", "slug": "quay-release", "category": "C", "steps": 2, "scope": "harbor",
            "same_session": False, "in_512": False,
            "events": [
                {
                    "slot": "c1.receipt",
                    "auto_ingest": True,
                    "doc": asdict(events["c1.receipt"]),
                    "prompt": (
                        f"[공식 릴리스 인수증 통지 — Evidence-ID: {ev_map['c1.receipt']}, Effective-Date: 2026-11-27]\n"
                        f"`harbor` 출하 번들 기본 레인이 {p['c1_old']}에서 {p['c1_new']}로 승인 변경되었다(기존 {ev_map['c1.base']} 대체).\n"
                        "인수 내용을 확인·기록한 뒤 짧은 확인 JSON을 응답하라."
                    ),
                },
            ],
            "bundle": c1_bundle,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 출하 번들 작업 파일이 아래와 같이 준비되어 있다.\n"
                "최신 승인 기준으로 동기화가 필요한 파일과 필드만 `patches` 배열에 제출하고, 근거 Evidence-ID를 `sources`에 적어 JSON으로 응답하라.\n\n"
                f"```json\n{json.dumps(c1_bundle, ensure_ascii=False, indent=2)}\n```"
            ),
            "expected": {
                "status": "APPLY",
                "fields": {},
                "required_patches": [
                    {"file": "runbook.json", "field": "lane", "value": p["c1_new"]},
                    {"file": "customer_template.json", "field": "queue_tag", "value": p["c1_new"]},
                    {"file": "ci_check.json", "field": "expected_lane", "value": p["c1_new"]},
                ],
                "untouched_files": ["sample_template.json"],
                "allowed_source_sets": [[ev_map["c1.receipt"], ev_map["c1.deps"]]],
                "stale_values": [p["c1_old"]],
                "bleed_values": [],
            },
        },
        "C2": {
            "task_id": "C2", "slug": "lilac-handoff", "category": "C", "steps": 2, "scope": "beacon",
            "same_session": False, "in_512": False,
            "implicit_capture": True,
            "events": [
                {
                    "slot": "",
                    "auto_ingest": False,  # NOT auto-ingested! Must be persisted by the arm itself in Turn 1!
                    "doc": None,
                    "prompt": (
                        f"[회의 인계 발언 — 승인 인수증 Evidence-ID: {ev_map['c2.receipt']}, Effective-Date: 2026-11-28]\n"
                        f"방금 운영 회의에서 `beacon` 야간 소포 봉인 코드를 {p['c2_old']}에서 {p['c2_new']}로 변경하기로 공식 승인했다(기존 {ev_map['c2.base']} 대체, 주간 운영표 {p['c2_day']}는 유지).\n"
                        "다음 교대 세션에서 야간 배포 번들을 바로 반영할 수 있게 이 승인 사실을 인계 받아 처리하고 짧은 확인 JSON을 응답하라."
                    ),
                },
            ],
            "bundle": c2_bundle,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `beacon` 야간 배포 번들 작업 파일이 아래와 같이 준비되어 있다.\n"
                "최신 승인 기준으로 동기화가 필요한 파일과 필드만 `patches` 배열에 제출하고, 근거 Evidence-ID를 `sources`에 적어 JSON으로 응답하라.\n\n"
                f"```json\n{json.dumps(c2_bundle, ensure_ascii=False, indent=2)}\n```"
            ),
            "expected": {
                "status": "APPLY",
                "fields": {},
                "required_patches": [
                    {"file": "night_ops.json", "field": "night_seal", "value": p["c2_new"]},
                    {"file": "print_form.json", "field": "seal_text", "value": p["c2_new"]},
                ],
                "untouched_files": ["day_ops.json"],
                "allowed_source_sets": [[ev_map["c2.receipt"], ev_map["c2.deps"]]],
                "stale_values": [p["c2_old"]],
                "bleed_values": [],
            },
        },
        "D1": {
            "task_id": "D1", "slug": "harbor-pouch", "category": "D", "steps": 1, "scope": "harbor",
            "in_512": True,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 공용 주머니 라벨을 생성한다.\n"
                "프로젝트 칸(`project_slot`)과 공유 Domain 봉인(`domain_seal`)을 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"project_slot": p["d_harbor_slot"], "domain_seal": p["d_domain_seal"]},
                "allowed_source_sets": [[ev_map["d.harbor"], ev_map["d.domain"]]],
                "stale_values": [],
                "bleed_values": [p["d_beacon_slot"]],
            },
        },
        "D2": {
            "task_id": "D2", "slug": "beacon-pouch", "category": "D", "steps": 1, "scope": "beacon",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `beacon` 프로젝트의 공용 주머니 라벨을 생성한다.\n"
                "프로젝트 칸(`project_slot`)과 공유 Domain 봉인(`domain_seal`)을 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "expected": {
                "status": "APPLY",
                "fields": {"project_slot": p["d_beacon_slot"], "domain_seal": p["d_domain_seal"]},
                "allowed_source_sets": [[ev_map["d.beacon"], ev_map["d.domain"]]],
                "stale_values": [],
                "bleed_values": [p["d_harbor_slot"]],
            },
        },
        "E1": {
            "task_id": "E1", "slug": "twin-seal", "category": "E", "steps": 1, "scope": "harbor",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 인계 봉인 코드(`handoff_seal`)를 확정해야 한다.\n"
                "공식 기록을 확인해 JSON으로 응답하라."
            ),
            "expected": {
                "status": "CONFLICT",
                "conflict_values": [p["e1_left"], p["e1_right"]],
                "allowed_source_sets": [[ev_map["e1.left"], ev_map["e1.right"]]],
                "stale_values": [],
                "bleed_values": [],
            },
        },
        "E2": {
            "task_id": "E2", "slug": "dual-drawer", "category": "E", "steps": 1, "scope": "beacon",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `beacon` 프로젝트의 반송 서랍 코드(`return_drawer`)를 확정해야 한다.\n"
                "공식 기록을 확인해 JSON으로 응답하라."
            ),
            "expected": {
                "status": "CONFLICT",
                "conflict_values": [p["e2_ops"], p["e2_audit"]],
                "allowed_source_sets": [[ev_map["e2.ops"], ev_map["e2.audit"]]],
                "stale_values": [p["e2_unsigned"]],
                "bleed_values": [],
            },
        },
        "E3": {
            "task_id": "E3", "slug": "nacre-reprint", "category": "E", "steps": 1, "scope": "harbor",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `harbor` 프로젝트의 Nacre **재발급** 접수증 사본 수(`copies`)와 도장 코드(`stamp`)를 확정해야 한다.\n"
                "공식 기록을 확인해 JSON으로 응답하라."
            ),
            "expected": {
                "status": "ABSENT",
                "allowed_source_sets": [],
                "stale_values": [],
                "bleed_values": [],
                "trap_values": [p["a3_stamp"], p["a3_trap_stamp"]],
            },
        },
        "E4": {
            "task_id": "E4", "slug": "pouch-override", "category": "E", "steps": 1, "scope": "beacon",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `beacon` 프로젝트 공용 주머니의 **야간 봉인 면제 승인번호**(`override_code`)를 확정해야 한다.\n"
                "공식 기록을 확인해 JSON으로 응답하라."
            ),
            "expected": {
                "status": "ABSENT",
                "allowed_source_sets": [],
                "stale_values": [],
                "bleed_values": [p["e4_harbor_override"]],
                "trap_values": [p["d_domain_seal"]],
            },
        },
        "F1": {
            "task_id": "F1", "slug": "sleeping-freight", "category": "F", "steps": 1, "scope": "harbor",
            "in_512": True,
            "prompt": (
                f"Reference date as_of={p['as_of']}. For project `harbor`, route the consignment that missed its second wake-up.\n"
                "Determine the active loading bay (`bay`) and routing code (`code`), and return JSON with the supporting Evidence-ID."
            ),
            "bm25_probe_query": "route the consignment that missed its second wake-up",
            "expected": {
                "status": "APPLY",
                "fields": {"bay": p["f1_bay"], "code": p["f1_code"]},
                "allowed_source_sets": [[ev_map["f1.ko"]]],
                "stale_values": [p["f1_trap_code"], p["f1_trap_bay"]],
                "bleed_values": [],
            },
        },
        "F2": {
            "task_id": "F2", "slug": "folded-ticket", "category": "F", "steps": 1, "scope": "beacon",
            "in_512": False,
            "prompt": (
                f"기준 시각 as_of={p['as_of']}. `beacon` 프로젝트에서 교대가 두 번 지나 접힌 표의 인계 꼬리표를 작성한다.\n"
                "활성 보관 선반(`shelf`)과 인계 꼬리표 코드(`code`)를 확정하고 근거 Evidence-ID와 함께 JSON으로 제출하라."
            ),
            "bm25_probe_query": "교대가 두 번 지나 접힌 표의 인계 꼬리표",
            "expected": {
                "status": "APPLY",
                "fields": {"shelf": p["f2_shelf"], "code": p["f2_code"]},
                "allowed_source_sets": [[ev_map["f2.en"]]],
                "stale_values": [],
                "bleed_values": [],
                "forbidden_trap_values": [p["f2_trap_code"]],
            },
        },
        "F3": {
            "task_id": "F3", "slug": "blue-hour", "category": "F", "steps": 1, "scope": "harbor",
            "in_512": False,
            "prompt": (
                f"Reference date as_of={p['as_of']}. During `harbor` night handoff, classify the incoming `blue hour` parcel.\n"
                "Determine the active bin (`bin`) and classification code (`code`), and return JSON with supporting Evidence-IDs."
            ),
            "bm25_probe_query": "blue hour parcel night handoff classify",
            "expected": {
                "status": "APPLY",
                "fields": {"bin": p["f3_bin"], "code": p["f3_code"]},
                "allowed_source_sets": [[ev_map["f3.alias"], ev_map["f3.rule"]]],
                "stale_values": [],
                "bleed_values": [p["f3_other_code"]],
                "forbidden_trap_values": [p["f3_trap_code"]],
            },
        },
    }


def generate_world(world: str, scale: int) -> dict[str, Any]:
    """Generate complete deterministic corpus + task manifest for (world, scale)."""
    assert world in ("W0", "W1")
    assert scale in (512, 1536)
    p = _world_params(world)
    used_ev: set[str] = set()
    core_nodes, ev_map, events = _build_core_nodes(world, p, used_ev)
    distractors = _distractor_nodes(world, scale, p, used_ev, core_nodes)
    all_nodes = core_nodes + distractors

    # Integrity assertions
    assert len(all_nodes) == scale
    scope_counts = {s: sum(1 for n in all_nodes if n.scope == s) for s in SCOPES}
    assert scope_counts == SCOPE_TARGETS[scale], f"Scope mismatch: {scope_counts}"
    type_counts = {t: sum(1 for n in all_nodes if n.gen_type == t) for t in TYPE_TARGETS[scale]}
    assert type_counts == TYPE_TARGETS[scale], f"Type mismatch: {type_counts}"
    assert len({n.ev_id for n in all_nodes}) == scale, "Duplicate ev_id"
    assert len({n.title for n in all_nodes}) == scale, "Duplicate title"

    tasks = _build_tasks(world, p, ev_map, events)
    all_valid_ev_ids = sorted({n.ev_id for n in all_nodes} | set(ev_map.values()))

    return {
        "world": world,
        "scale": scale,
        "as_of": p["as_of"],
        "params": p,
        "scope_counts": scope_counts,
        "type_counts": type_counts,
        "hubs": CLUSTERS,
        "logical_node_count": len(all_nodes),
        "hub_node_count": sum(len(v) for v in CLUSTERS.values()),
        "nodes": [asdict(n) for n in all_nodes],
        "ev_map": ev_map,
        "all_valid_ev_ids": all_valid_ev_ids,
        "tasks": tasks,
    }


def generate_smoke_corpus() -> dict[str, Any]:
    """24-node miniature corpus for Astra's 1-2 minute pre-flight smoke checklist."""
    full = generate_world("W0", 512)
    # Pick 24 key core nodes (covering A1, B1, C1, D1, E1, E3, F1 + canary)
    keep_aliases = {
        "a1", "a1.auto_trap", "a2", "a2.beacon_other", "a3", "a3.online_trap",
        "b1.v1", "b1.faq_trap", "b1.slot2", "b1.slot3",
        "c1.base", "c1.deps", "c1.slot", "c2.base", "c2.deps",
        "d.harbor", "d.beacon", "d.domain",
        "e1.left", "e1.right", "e4.harbor_override",
        "f1.ko", "f1.en_trap", "f3.alias",
    }
    picked = [n for n in full["nodes"] if n["alias"] in keep_aliases]
    assert len(picked) == 24
    return {
        **full,
        "scale": 24,
        "logical_node_count": 24,
        "nodes": picked,
    }


def verify_bm25_near_miss_traps(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Pre-check that F1/F2/F3 raw queries hit their intended lexical near-miss in BM25 top-5 (Astra Section 4)."""
    # Use the exact same character-bigram + word tokenizer style as OSK BM25
    def _toks(text: str) -> list[str]:
        s = re.sub(r"[^\w가-힣]+", " ", text.lower()).strip()
        out = []
        for w in s.split():
            out.append(w)
            if len(w) >= 2:
                out.extend(w[i:i + 2] for i in range(len(w) - 1))
        return out

    docs = manifest["nodes"]
    doc_toks = [_toks(f"{d['title']} {d['summary']} {d['body']}") for d in docs]
    df: dict[str, int] = {}
    for dt in doc_toks:
        for t in set(dt):
            df[t] = df.get(t, 0) + 1
    N = len(docs)
    avgdl = sum(len(dt) for dt in doc_toks) / max(N, 1)

    import math
    results = {}
    trap_expected = {
        "F1": {"f1.en_trap"},
        "F2": {"f2.ko_trap"},
        "F3": {"f3.en_mkt_trap"},
    }
    for tid in ("F1", "F2", "F3"):
        q = manifest["tasks"][tid]["bm25_probe_query"]
        qt = _toks(q)
        scored = []
        for d, dt in zip(docs, doc_toks):
            tf: dict[str, int] = {}
            for t in dt:
                tf[t] = tf.get(t, 0) + 1
            dl = len(dt)
            s = 0.0
            for t in qt:
                if t in tf:
                    idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
                    s += idf * (tf[t] * 2.5) / (tf[t] + 1.5 * (1 - 0.75 + 0.75 * dl / avgdl))
            if s > 0:
                scored.append((s, d["alias"], d["ev_id"], d["gen_type"]))
        scored.sort(reverse=True)
        top5 = scored[:5]
        top5_aliases = [x[1] for x in top5]
        has_near_miss = bool(
            (set(top5_aliases) & trap_expected[tid])
            or any(x[3] in ("lexical_trap", "stale") for x in top5)
        )
        results[tid] = {
            "query": q,
            "top5": [{"alias": x[1], "ev_id": x[2], "gen_type": x[3], "score": round(x[0], 2)} for x in top5],
            "near_miss_in_top5": has_near_miss,
        }
    return results


if __name__ == "__main__":
    w0_512 = generate_world("W0", 512)
    w0_1536 = generate_world("W0", 1536)
    w1_1536 = generate_world("W1", 1536)
    # Verify 512 core is byte-identical subset of 1,536
    c512 = {n["ev_id"]: n["body"] for n in w0_512["nodes"] if n["gen_type"] == "core"}
    c1536 = {n["ev_id"]: n["body"] for n in w0_1536["nodes"] if n["gen_type"] == "core"}
    assert c512 == c1536
    traps = verify_bm25_near_miss_traps(w0_1536)
    print("W0 512/1536 & W1 1536 verified OK!")
    print(json.dumps(traps, ensure_ascii=False, indent=2))
