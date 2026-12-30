"""PR B 격리 회귀 수트 — 결정 2-A(반자동 허브 링크 정리) 및 결정 3-A(move_cluster 하위 군집·허브 개명).

검증 범위:
- 결정 2-A:
  1. 출발 허브의 순수 단독 목록 줄(`- [[노드]]`, `* [[노드]]`, 경로형 단독 줄) 자동 제거 및 `updated` 불변·빈 줄 정돈·재검토 승계
  2. 설명·문장·별칭·소제목·하위 들여쓰기 자식 목록·코드 블록·`# 관측` 절 보존 + 원문 문단(`excerpts`)·`hash` 동봉
  3. 혼합 허브(단독 목록 + 문장 설명 공존) 및 도착 허브(`add`) 목차·본문 동봉(≤4000자 전문, >4000자 목차·절단) + 1회 `update_node` 기입
  4. 출발 허브 미완료 증류 시 `auto_remove_skipped` 안전 보류(남은 pin 기록은 보류 사유가 아니다)
  5. 최상위 군집 건너기(`crossed_scope`) 시 단독 목록 자동 제거로 검증기 즉시 PASS
- 결정 3-A:
  1. `move_cluster(name, dest_parent=None, new_name=None)` 인자 조합 검증(둘 다 생략 거부, 최상위 군집 거부, 일반 노드 거부, 보호영역 루트 자체 거부, `_`/`.`/충돌/계약외필드 거부)
  2. 개명 단독(`dest_parent=None, new_name=...`): 폴더·허브 원자 개명, 하위 노드 전체 `approvals.record_move`, 외부·군집 내부 자식 노드 역참조 치환, `updated` 규율, `rechecks` 승계, 완료된 증류 영수증(허브 + 이동된 자식 노드) 승계, 미완료 증류 차단
  3. 이동+개명 동시 수행: 출발 부모 허브 단독 목록 자동 제거 vs 설명 줄 치환+`excerpts` 보존, 도착 부모 허브 `add` 문맥 동봉
  4. 자기 대소문자 변경(`Sub` → `sub`) 2단계 임시 교체
  5. 보호영역 내부 하위 군집 개명(일반·대소문자) + `approval_acts.revert` 완전 원복(폴더·자식·외부 역참조·재검토·증류 영수증) + 보호경계 불일치 거부
  6. 동명 중복 허브 `id` 특정 복구 + `ambiguous_duplicate_stem` 보존
  7. 중단 복구 저널(폴더 개명 직후 중단, case-only 임시 폴더 중단, 역참조 중 중단) 재시도 수렴
  8. `rename_node` 하위 허브 거부 안내(`move_cluster` 연결) 및 MCP 표면 인자 별칭(`id`/`title`/숨김 `session`) 검증
"""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parents[1]
REPO = ENGINE.parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

_TMP = Path(tempfile.mkdtemp(prefix="osk-prb-"))
atexit.register(lambda: shutil.rmtree(_TMP, ignore_errors=True))
os.environ["OSK_VAULT_ROOT"] = str(_TMP)

import fixed_engine  # noqa: E402,F401
from osk import (approval_acts, approvals, contract, core, distillation, distillation_store,  # noqa: E402
                 graph, hub_wiring, node_moves, rechecks, region_tree, validate, write)
from osk.errors import WriteError  # noqa: E402
from osk.vault import Vault  # noqa: E402
import mcp_server  # noqa: E402

VAULT = Vault.open(_TMP)
PASS: list[str] = []
FAIL: list[tuple[str, object]] = []


def check(name: str, cond: bool, detail: object = "") -> None:
    if cond:
        PASS.append(name)
    else:
        FAIL.append((name, detail))


def _node(nid: str, summary: str, body: str, *, updated: str = "2026-10-01 09:00 (KST)", extra: str = "") -> str:
    return (
        f"---\nid: {nid}\ncreated: 2026-10-01 09:00 (KST)\nupdated: {updated}\n"
        f"author: agent\ndrafter: fable-5\nsummary: \"{summary}\"\n{extra}---\n\n{body}\n"
    )


def _setup_vault() -> None:
    for rel in ("00_Scope/W1/SubSrc", "00_Scope/W1/SubDst", "00_Scope/W1/SubRen/Deep",
                "00_Scope/W1/SubMove", "00_Scope/W1/OtherParent", "00_Scope/W1/CaseHub",
                "00_Scope/W1/ProtSub", "00_Scope/W1/ProtCase", "00_Scope/W2",
                "00_Domain/D1/DomSub", "00_Person/P1",
                "00_Scope/Workbench/_ledger", "00_Scope/Workbench/transit",
                "_governance/records"):
        (_TMP / rel).mkdir(parents=True, exist_ok=True)
    for src in (REPO / "_governance").glob("*.md"):
        shutil.copy2(src, _TMP / "_governance" / src.name)
    for src in (REPO / "_governance/records").glob("*.md"):
        shutil.copy2(src, _TMP / "_governance/records" / src.name)
    (_TMP / "public-docs").mkdir(exist_ok=True)
    shutil.copy2(REPO / "public-docs/SETUP.md", _TMP / "public-docs/SETUP.md")

    files = {
        "00_Scope/W1/W1.md": _node(
            "261001-w100-0001", "W1 주제 허브",
            "# W1\n\n- [[SubSrc]]\n- [[SubDst]]\n- [[SubRen]]\n- [[SubMove]]\n"
            "- [[OtherParent]]\n- [[CaseHub]]\n- [[ProtSub]]\n- [[ProtCase]]\n- [[CrossNode]]"),
        "00_Scope/W1/CrossNode.md": _node("261001-cr00-0001", "교차 이동 노드", "독립 규칙 본문."),
        "00_Scope/W1/SubSrc/SubSrc.md": _node(
            "261001-ss00-0001", "출발 하위 허브",
            "# 출발 허브\n\n## 단순 목록\n\n- [[BareA]]\n* [[BareB]]\n- [[00_Scope/W1/SubSrc/PathBare]]\n"
            "- [[MixedC]]\n- [[ChildBullet]]\n  - 중첩된 하위 메모\n\n## 설명 포함\n\n"
            "- [[ExplainedD]] — 정산 예외 핵심 규칙\n이 문단은 [[MixedC]]와 [[AliasE|별칭E]]와 [[HeadF#절1]]을 참조한다.\n\n"
            "```markdown\n- [[BareA]]\n```\n\n# 관측\n\n- 2026-10-01 · `https://example.com/a` — [[BareA]] 관측 메모"),
        "00_Scope/W1/SubSrc/BareA.md": _node("261001-ba00-0001", "단독 A", "본문 A"),
        "00_Scope/W1/SubSrc/BareB.md": _node("261001-bb00-0001", "단독 B", "본문 B"),
        "00_Scope/W1/SubSrc/PathBare.md": _node("261001-pb00-0001", "경로 단독", "본문 PB"),
        "00_Scope/W1/SubSrc/MixedC.md": _node("261001-mc00-0001", "혼합 C", "본문 C"),
        "00_Scope/W1/SubSrc/ChildBullet.md": _node("261001-cb00-0001", "중첩 자식", "본문 CB"),
        "00_Scope/W1/SubSrc/ExplainedD.md": _node("261001-ed00-0001", "설명 D", "본문 D"),
        "00_Scope/W1/SubSrc/AliasE.md": _node("261001-ae00-0001", "별칭 E", "본문 E"),
        "00_Scope/W1/SubSrc/HeadF.md": _node("261001-hf00-0001", "소제목 F", "## 절1\n본문 F"),
        "00_Scope/W1/SubDst/SubDst.md": _node(
            "261001-sd00-0001", "도착 하위 허브",
            "# 도착 허브\n\n## 결제\n\n- [[DstKeep]]\n\n## 정산\n\n정산 갈래 개요."),
        "00_Scope/W1/SubDst/DstKeep.md": _node("261001-dk00-0001", "기존 도착 노드", "기존 본문"),
        "00_Scope/W1/SubRen/SubRen.md": _node(
            "261001-sr00-0001", "개명 대상 하위 허브",
            "# SubRen\n\n자기 참조 [[SubRen]]과 하위 항목:\n- [[RenChild]]\n- [[Deep]]"),
        "00_Scope/W1/SubRen/RenChild.md": _node(
            "261001-rc00-0001", "개명 군집 자식",
            "상위 허브 [[SubRen]]을 내부에서 참조한다.",
            extra='derived-from: "[[SubRen]]"\n'),
        "00_Scope/W1/SubRen/Deep/Deep.md": _node(
            "261001-dp00-0001", "깊은 하위 허브",
            "# Deep\n\n조상 [[SubRen]] 참고."),
        "00_Scope/W1/RenRef.md": _node(
            "261001-rr00-0001", "외부 역참조 노드",
            "외부에서 [[SubRen]]과 [[SubRen#개요|별칭]]을 가리킨다.\n`[[SubRen]]` 코드 보존.",
            extra='derived-from: "[[SubRen]]"\n'),
        "00_Scope/W1/SubMove/SubMove.md": _node("261001-sm00-0001", "이동개명 하위 허브", "# SubMove\n\n- [[MoveChild]]"),
        "00_Scope/W1/SubMove/MoveChild.md": _node("261001-mv00-0001", "이동개명 자식", "부모 [[SubMove]] 참조."),
        "00_Scope/W1/OtherParent/OtherParent.md": _node(
            "261001-op00-0001", "새 부모 하위 허브", "# OtherParent\n\n## 하위 갈래\n\n기존 설명."),
        "00_Scope/W1/CaseHub/CaseHub.md": _node("261001-ch00-0001", "대소문자 허브", "# CaseHub\n\n- [[CaseChild]]"),
        "00_Scope/W1/CaseHub/CaseChild.md": _node("261001-cc00-0001", "대소문자 자식", "상위 [[CaseHub]]"),
        "00_Scope/W1/ProtSub/ProtSub.md": _node("261001-ps00-0001", "보호 하위 허브", "# ProtSub\n\n- [[ProtChild]]"),
        "00_Scope/W1/ProtSub/ProtChild.md": _node("261001-pc00-0001", "보호 자식", "허브 [[ProtSub]] 참조"),
        "00_Scope/W1/ProtCase/ProtCase.md": _node("261001-px00-0001", "보호 대소문자 허브", "# ProtCase\n\n- [[ProtCaseChild]]"),
        "00_Scope/W1/ProtCase/ProtCaseChild.md": _node("261001-py00-0001", "보호 대소문자 자식", "허브 [[ProtCase]] 참조"),
        "00_Scope/W2/W2.md": _node("261001-w200-0001", "W2 주제 허브", "# W2\n\n- [[W2OutRef]]"),
        "00_Scope/W2/W2OutRef.md": _node("261001-w200-0002", "W2 일반 노드", "W2 본문"),
        "00_Domain/D1/D1.md": _node("261001-d100-0001", "D1 도메인 허브", "# D1\n\n- [[DomSub]]\n- [[DomProtRef]]"),
        "00_Domain/D1/DomSub/DomSub.md": _node("261001-ds00-0001", "도메인 하위 허브", "# DomSub\n\n도메인 하위."),
        "00_Domain/D1/DomProtRef.md": _node("261001-dr00-0001", "도메인 참조", "도메인 노드."),
        "00_Person/P1/P1.md": _node("261001-p100-0001", "P1 인격 허브", "# P1\n\n인격 개요."),
    }
    for rel, content in files.items():
        (_TMP / rel).write_text(content, encoding="utf-8")


def test_decision2a_semi_auto_hub_cleanup() -> None:
    src_hub = _TMP / "00_Scope/W1/SubSrc/SubSrc.md"
    dst_hub = _TMP / "00_Scope/W1/SubDst/SubDst.md"
    src_updated_before = contract.parse(src_hub).meta["updated"]
    seen: dict[str, str] = {"261001-ss00-0001": rechecks.state(src_hub.read_bytes())}

    r = node_moves.move_nodes(
        VAULT, ["BareA", "BareB", "PathBare", "MixedC", "ChildBullet", "ExplainedD", "AliasE", "HeadF"],
        "00_Scope/W1/SubDst", _seen=seen)
    check("결정 2-A 혼합 이동 성공", r.get("ok") is True and r["count"] == 8, r)

    src_after = contract.parse(src_hub)
    check("단독 목록 줄(- [[BareA]], * [[BareB]], 경로형 단독, 혼합의 단독 줄) 자동 제거",
          "- [[BareA]]" not in src_after.body.split("```")[0]
          and "* [[BareB]]" not in src_after.body
          and "- [[00_Scope/W1/SubSrc/PathBare]]" not in src_after.body
          and "- [[MixedC]]" not in src_after.body, src_after.body)
    check("코드 블록·관측 절·하위 들여쓰기 자식·설명·별칭·소제목 줄 보존",
          "```markdown\n- [[BareA]]\n```" in src_after.body
          and "[[BareA]] 관측 메모" in src_after.body
          and "- [[ChildBullet]]\n  - 중첩된 하위 메모" in src_after.body
          and "- [[ExplainedD]] — 정산 예외 핵심 규칙" in src_after.body
          and "[[MixedC]]와 [[AliasE|별칭E]]와 [[HeadF#절1]]" in src_after.body, src_after.body)
    check("출발 허브 자동 정리 시 updated 불변 및 _seen 승계",
          src_after.meta["updated"] == src_updated_before
          and seen["261001-ss00-0001"] == rechecks.state(src_hub.read_bytes()))

    hl = {h["hub"]: h for h in r["hub_links"]}
    dep = hl.get("SubSrc", {})
    check("출발 허브 응답에 auto_removed·remove·hash 정확 분류",
          set(dep.get("auto_removed") or []) == {"BareA", "BareB", "MixedC", "PathBare"}
          and set(dep.get("remove") or []) == {"AliasE", "BareA", "ChildBullet", "ExplainedD", "HeadF", "MixedC"}
          and dep.get("hash") == core.sha256_file(src_hub), dep)
    excerpts = dep.get("excerpts") or []
    check("남은 문장·중첩 항목·관측 절의 원문 문단만 excerpts에 동봉(코드 블록 제외)",
          any("ChildBullet" in e["targets"] and "중첩된 하위 메모" in e["paragraph"] for e in excerpts)
          and any("ExplainedD" in e["targets"] and "정산 예외 핵심 규칙" in e["paragraph"] for e in excerpts)
          and any("BareA" in e["targets"] and "관측 메모" in e["paragraph"] for e in excerpts)
          and not any("```" in e["paragraph"] for e in excerpts)
          and all(e["paragraph"] in src_after.body for e in excerpts), excerpts)

    # 동봉된 원문 문단을 read_node 없이 바로 update_node(old_text=...)로 정리 가능해야 한다.
    d_para = next(e["paragraph"] for e in excerpts if "ExplainedD" in e["targets"])
    u_dep = write.update_node(VAULT, "SubSrc", old_text=d_para, new_text="")
    check("excerpts 원문 문단으로 선-읽기 없이 출발 허브 즉시 정리 성공", u_dep.get("ok") is True, u_dep)

    # 도착 허브: 자동 삽입하지 않고 현재 목차·본문·해시를 동봉해 모델이 직접 갈래 판단 후 1회 update_node.
    dst_before_body = contract.parse(dst_hub).body
    check("도착 허브에 엔진이 임의로 줄을 추가하지 않음", "[[BareA]]" not in dst_before_body)
    arr = hl.get("SubDst", {})
    check("도착 허브 응답에 add·hash·body·outline 동봉",
          set(arr.get("add") or []) == {"AliasE", "BareA", "BareB", "ChildBullet", "ExplainedD",
                                        "HeadF", "MixedC", "PathBare"}
          and arr.get("hash") == core.sha256_file(dst_hub)
          and arr.get("body") == dst_before_body
          and any(h["title"] == "정산" for h in (arr.get("outline") or [])), arr)
    u_dst = write.update_node(
        VAULT, "SubDst", old_text="정산 갈래 개요.", new_text="정산 갈래 개요.\n\n- [[BareA]] — 이관됨")
    check("도착 허브 동봉 본문으로 선-읽기 없이 1회 update_node 기입 성공", u_dst.get("ok") is True, u_dst)

    # 대형 도착 허브(>4000자): 전문 대신 outline + body_truncated=True 동봉.
    big_dir = _TMP / "00_Scope/W1/BigDst"
    big_dir.mkdir(exist_ok=True)
    big_body = "# 대형 허브\n\n## 갈래 1\n\n" + ("긴 설명 문단.\n" * 450) + "\n## 갈래 2\n\n끝.\n"
    (big_dir / "BigDst.md").write_text(_node("261001-bg00-0001", "대형 도착 허브", big_body), encoding="utf-8")
    r_big = node_moves.move_nodes(VAULT, ["BareB"], "00_Scope/W1/BigDst")
    big_arr = next(h for h in r_big["hub_links"] if h["hub"] == "BigDst")
    check("대형 도착 허브(>4000자)는 body 생략·outline과 body_truncated 동봉",
          big_arr.get("body_truncated") is True and "body" not in big_arr
          and big_arr.get("body_chars", 0) > 4000
          and any(h["title"] == "갈래 2" for h in (big_arr.get("outline") or [])), big_arr)

    # 최상위 군집 건너기(W1 -> W2): W1 허브의 단독 `- [[CrossNode]]` 자동 제거로 즉시 검증기 PASS!
    r_cross = node_moves.move_nodes(VAULT, ["CrossNode"], "00_Scope/W2")
    check("교차 scope 이동 시 출발 허브 단독 목록 자동 제거 및 crossed_scope 보고",
          r_cross.get("ok") is True and r_cross.get("crossed_scope", {}).get("nodes") == ["CrossNode"]
          and any(h.get("hub") == "W1" and h.get("auto_removed") == ["CrossNode"] and not h.get("remove")
                  for h in r_cross["hub_links"])
          and "[[CrossNode]]" not in contract.parse(_TMP / "00_Scope/W1/W1.md").body, r_cross)

    # pin은 폐지됐다(#455): 출발 허브 id에 남은 pin 기록은 자동 제거를 보류시키지 않는다.
    pin_dir = _TMP / "00_Scope/W1/PinSrc"
    pin_dir.mkdir(exist_ok=True)
    (pin_dir / "PinSrc.md").write_text(
        _node("261001-pn00-0001", "고정 허브", "# PinSrc\n\n- [[PinLeaf]]"), encoding="utf-8")
    (pin_dir / "PinLeaf.md").write_text(_node("261001-pl00-0001", "이동 잎", "본문"), encoding="utf-8")
    old_pins = VAULT.pins.read_bytes() if VAULT.pins.exists() else None
    core.ledger_append(VAULT.pins, {"kind": "pin", "target": "261001-pn00-0001", "reason": "허브 id 고정"})
    try:
        r_pin = node_moves.move_nodes(VAULT, ["PinLeaf"], "00_Scope/W1/SubDst")
        p_dep = next(h for h in r_pin["hub_links"] if h["hub"] == "PinSrc")
        check("출발 허브 id에 남은 pin 기록은 자동 제거를 보류시키지 않는다",
              "auto_remove_skipped" not in p_dep and p_dep.get("auto_removed") == ["PinLeaf"]
              and "[[PinLeaf]]" not in contract.parse(pin_dir / "PinSrc.md").body, p_dep)
    finally:
        if old_pins is None:
            VAULT.pins.unlink(missing_ok=True)
        else:
            VAULT.pins.write_bytes(old_pins)


def test_decision3a_cluster_rename_only_and_children() -> None:
    ren_hub = _TMP / "00_Scope/W1/SubRen/SubRen.md"
    ren_child = _TMP / "00_Scope/W1/SubRen/RenChild.md"
    ren_ref = _TMP / "00_Scope/W1/RenRef.md"
    w1_hub = _TMP / "00_Scope/W1/W1.md"

    # 실제 증류 API로 완료된 영수증(대상=RenChild, 출처=RenRef, 허브=SubRen)을 만든다.
    d_ok = distillation.update_node(
        VAULT, {"key": "prb-done-hub", "sources": ["RenRef"], "hub": "SubRen"},
        name="RenChild", old_text="상위 허브 [[SubRen]]을 내부에서 참조한다.",
        new_text="상위 허브 [[SubRen]]을 내부에서 참조한다.\n\n증류 보존 단락.")
    check("실제 완료 증류 영수증 생성(target=RenChild, hub=SubRen)",
          d_ok.get("ok") is True and d_ok["distillation"]["status"] == "complete", d_ok)
    rechecks.ensure_baseline(VAULT)
    seen_ren = {
        "261001-sr00-0001": rechecks.state(ren_hub.read_bytes()),
        "261001-rc00-0001": rechecks.state(ren_child.read_bytes()),
        "261001-rr00-0001": rechecks.state(ren_ref.read_bytes()),
    }

    # 개명 단독 실행(dest_parent=None, new_name="SubRenamed")
    w1_upd = contract.parse(w1_hub).meta["updated"]
    ref_upd = contract.parse(ren_ref).meta["updated"]
    child_upd = contract.parse(ren_child).meta["updated"]
    r = node_moves.move_cluster(VAULT, "SubRen", new_name="SubRenamed", _seen=seen_ren)
    check("하위 군집 단독 개명 성공",
          r.get("ok") is True and r["cluster"] == "SubRenamed" and r["renamed_from"] == "SubRen"
          and r["path"] == "00_Scope/W1/SubRenamed" and r["moved_from"] == "00_Scope/W1/SubRen"
          and r["nodes"] == 3 and r["hub_links"] == [], r)

    new_dir = _TMP / "00_Scope/W1/SubRenamed"
    new_hub = new_dir / "SubRenamed.md"
    new_child = new_dir / "RenChild.md"
    new_deep = new_dir / "Deep/Deep.md"
    check("폴더·허브 파일·하위 자식·중첩 하위 군집 원자 이동/개명",
          not (_TMP / "00_Scope/W1/SubRen").exists() and new_hub.is_file()
          and new_child.is_file() and new_deep.is_file())
    check("허브 당사자만 updated 갱신 + 자기참조 치환",
          contract.parse(new_hub).meta["updated"] != "2026-10-01 09:00 (KST)"
          and "[[SubRenamed]]" in contract.parse(new_hub).body
          and "[[SubRen]]" not in contract.parse(new_hub).body)
    check("외부·부모 허브·군집 내부 자식·깊은 하위 군집 역참조 전부 자동 치환 + updated 불변",
          "[[SubRenamed]]" in contract.parse(w1_hub).body
          and contract.parse(w1_hub).meta["updated"] == w1_upd
          and "[[SubRenamed]]" in contract.parse(ren_ref).body
          and "[[SubRenamed#개요|별칭]]" in contract.parse(ren_ref).body
          and contract.parse(ren_ref).meta.get("derived-from") == "[[SubRenamed]]"
          and "`[[SubRen]]` 코드 보존" in contract.parse(ren_ref).body
          and contract.parse(ren_ref).meta["updated"] == ref_upd
          and "[[SubRenamed]]" in contract.parse(new_child).body
          and contract.parse(new_child).meta["updated"] == child_upd
          and "[[SubRenamed]]" in contract.parse(new_deep).body, r)
    check("rewritten_refs에 부모 허브·외부·내부 자식·깊은 하위 허브 포함",
          {"W1", "RenRef", "RenChild", "Deep"} <= set(r.get("rewritten_refs") or []), r)
    cands_after, _ = rechecks.candidates(VAULT)
    hit_after = [c for c in cands_after if c["node"] in ("SubRenamed", "RenChild", "RenRef", "W1")]
    check("군집 개명 뒤 당사자·내부 자식·외부 역참조·부모 허브 모두 거짓 재검토 후보 0건 및 _seen 승계",
          not hit_after
          and seen_ren["261001-sr00-0001"] == rechecks.state(new_hub.read_bytes())
          and seen_ren["261001-rc00-0001"] == rechecks.state(new_child.read_bytes())
          and seen_ren["261001-rr00-0001"] == rechecks.state(ren_ref.read_bytes()), hit_after)

    # 완료된 증류 저널 승계(허브 + 이동된 자식 경로·해시) 및 실제 resume 검증
    job = distillation_store.load(VAULT, "prb-done-hub")
    res_check = distillation.resume(VAULT, "prb-done-hub", name="RenChild")
    check("완료 증류 저널의 허브·이동된 자식 경로·해시 승계 및 resume complete 유지",
          job is not None
          and job["hub"]["name"] == "SubRenamed"
          and job["hub"]["path"] == "00_Scope/W1/SubRenamed/SubRenamed.md"
          and job["target"]["path"] == "00_Scope/W1/SubRenamed/RenChild.md"
          and res_check.get("ok") is True and res_check["distillation"]["status"] == "complete",
          (job, res_check))

    # 같은 이름 개명은 no_change
    r_same = node_moves.move_cluster(VAULT, "SubRenamed", new_name="SubRenamed")
    check("동일 이름 new_name은 no_change 반환",
          r_same.get("ok") is True and r_same.get("no_change") is True, r_same)


def test_decision3a_move_and_rename_simultaneously() -> None:
    # W1.md의 `- [[SubMove]]` 단독 줄은 이동+개명 시 자동 제거되고,
    # 별도 설명 줄이 있는 허브는 치환 + remove/excerpts 유지되어야 한다.
    r = node_moves.move_cluster(VAULT, "SubMove", dest_parent="00_Scope/W1/OtherParent", new_name="SubMovedNew")
    check("이동+개명 동시 수행 성공",
          r.get("ok") is True and r["cluster"] == "SubMovedNew"
          and r["path"] == "00_Scope/W1/OtherParent/SubMovedNew"
          and r["renamed_from"] == "SubMove", r)
    w1_body = contract.parse(_TMP / "00_Scope/W1/W1.md").body
    check("이동+개명 시 출발 부모 허브 W1의 단독 목록 줄 자동 제거(잔여 링크 없음)",
          "[[SubMove]]" not in w1_body and "[[SubMovedNew]]" not in w1_body
          and any(h.get("hub") == "W1" and h.get("auto_removed") == ["SubMovedNew"] and not h.get("remove")
                  for h in r["hub_links"])
          and "W1" not in (r.get("rewritten_refs") or []), (w1_body, r))
    check("이동+개명 시 도착 부모 허브 OtherParent add + 목차·본문 동봉",
          any(h.get("hub") == "OtherParent" and h.get("add") == ["SubMovedNew"]
              and isinstance(h.get("body"), str) for h in r["hub_links"]), r["hub_links"])
    mc_body = contract.parse(_TMP / "00_Scope/W1/OtherParent/SubMovedNew/MoveChild.md").body
    check("이동+개명된 군집 내부 자식의 상위 허브 역참조도 자동 치환",
          "[[SubMovedNew]]" in mc_body and "[[SubMove]]" not in mc_body, mc_body)

    # 출발 부모 허브에 설명이 섞인 줄(`- [[SubMovedNew]] — 설명`)이 있을 때 이동+개명 시:
    # 자동 삭제하지 않고 새 이름으로 치환 + hub_links.remove/excerpts 동봉!
    write.update_node(VAULT, "OtherParent", old_text="기존 설명.",
                      new_text="기존 설명.\n\n- [[SubMovedNew]] — 설명 포함 하위 군집")
    r2 = node_moves.move_cluster(VAULT, "SubMovedNew", dest_parent="00_Scope/W1", new_name="SubMovedBack")
    op_dep = next((h for h in r2["hub_links"] if h["hub"] == "OtherParent"), {})
    check("이동+개명 시 출발 허브의 설명 줄은 자동 삭제 않고 치환 + remove·excerpts 동봉",
          r2.get("ok") is True and not op_dep.get("auto_removed")
          and op_dep.get("remove") == ["SubMovedBack"]
          and any("설명 포함 하위 군집" in e["paragraph"] and "[[SubMovedBack]]" in e["paragraph"]
                  for e in (op_dep.get("excerpts") or [])), (r2, op_dep))
    write.update_node(VAULT, "OtherParent", old_text="- [[SubMovedBack]] — 설명 포함 하위 군집", new_text="")


def test_decision3a_case_only_and_protected_revert() -> None:
    # 1) 비보호 영역 대소문자 변경(CaseHub -> casehub)
    r_case = node_moves.move_cluster(VAULT, "CaseHub", new_name="casehub")
    check("대소문자만 다른 하위 군집 개명 성공",
          r_case.get("ok") is True and r_case["cluster"] == "casehub"
          and "casehub" in os.listdir(_TMP / "00_Scope/W1")
          and "casehub.md" in os.listdir(_TMP / "00_Scope/W1/casehub")
          and "[[casehub]]" in contract.parse(_TMP / "00_Scope/W1/casehub/CaseChild.md").body, r_case)

    # 2) 보호영역(00_Scope/W1) 안의 하위 군집 개명(일반 + 대소문자) → revert 완전 원복
    approval_acts.protect(VAULT, "00_Scope/W1", "PR B 보호 시험")
    # 외부(00_Domain/D1/DomProtRef.md)에서 ProtSub을 참조하게 둔다(비보호 외부 역참조)
    dom_ref = _TMP / "00_Domain/D1/DomProtRef.md"
    write.update_node(VAULT, "DomProtRef", old_text="도메인 노드.",
                      new_text="도메인에서 [[ProtSub]]과 [[ProtCase]]를 참고한다.")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")
    r_pr = node_moves.move_cluster(VAULT, "ProtSub", new_name="ProtSubRenamed")
    moves = core.ledger_read(approvals.moves_path(VAULT))
    recorded_ids = {m.get("node") for m in moves}
    check("보호영역 내부 하위 군집 개명 성공, affected_protected_regions 보고 및 하위 전체 approvals.record_move 기록",
          r_pr.get("ok") is True and "00_Scope/W1" in (r_pr.get("affected_protected_regions") or [])
          and {"261001-ps00-0001", "261001-pc00-0001"} <= recorded_ids
          and "[[ProtSubRenamed]]" in contract.parse(dom_ref).body, (r_pr, moves))
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="일반 군집 개명 반려")
    check("보호영역 반려로 하위 군집 폴더·자식·외부 역참조 완전 원복 및 빈 신폴더 정리",
          approvals.state(VAULT, "00_Scope/W1") == "clean"
          and (_TMP / "00_Scope/W1/ProtSub/ProtSub.md").is_file()
          and (_TMP / "00_Scope/W1/ProtSub/ProtChild.md").is_file()
          and not (_TMP / "00_Scope/W1/ProtSubRenamed").exists()
          and "[[ProtSub]]" in contract.parse(dom_ref).body
          and "[[ProtSubRenamed]]" not in contract.parse(dom_ref).body)

    # 보호영역 내부 대소문자 변경(ProtCase -> protcase) → revert 완전 원복
    base2 = approvals.approved_hash(VAULT, "00_Scope/W1")
    r_pc = node_moves.move_cluster(VAULT, "ProtCase", new_name="protcase")
    check("보호영역 내부 대소문자 군집 개명 성공",
          r_pc.get("ok") is True and "protcase" in os.listdir(_TMP / "00_Scope/W1")
          and "[[protcase]]" in contract.parse(dom_ref).body, r_pc)
    work2 = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base2, work2, reason="대소문자 군집 개명 반려")
    check("보호영역 반려로 대소문자 군집 폴더·허브·외부 역참조 완전 원복",
          approvals.state(VAULT, "00_Scope/W1") == "clean"
          and "ProtCase" in os.listdir(_TMP / "00_Scope/W1")
          and "ProtCase.md" in os.listdir(_TMP / "00_Scope/W1/ProtCase")
          and "[[ProtCase]]" in contract.parse(dom_ref).body
          and "[[protcase]]" not in contract.parse(dom_ref).body)

    # 보호영역 루트 자체(00_Scope/W1/ProtSub)를 보호 지정하면 move_cluster 거부
    approval_acts.unprotect(VAULT, "00_Scope/W1", "정리")
    approval_acts.protect(VAULT, "00_Scope/W1/ProtSub", "하위 루트 보호")
    err_root = None
    try:
        node_moves.move_cluster(VAULT, "ProtSub", new_name="ProtSubBlocked")
    except WriteError as e:
        err_root = e
    check("보호영역 루트 자체는 move_cluster 개명·이동 거부",
          err_root is not None and "root of a protected region" in str(err_root)
          and (_TMP / "00_Scope/W1/ProtSub/ProtSub.md").is_file(), err_root)
    approval_acts.unprotect(VAULT, "00_Scope/W1/ProtSub", "정리")


def _expect_err(fn) -> WriteError | None:
    try:
        fn()
        return None
    except WriteError as e:
        return e


def test_decision3a_refusals_and_dup_stem_and_crash_recovery() -> None:
    # 1) 거부 조건 일괄 확인

    e_none = _expect_err(lambda: node_moves.move_cluster(VAULT, "SubDst"))
    check("dest_parent·new_name 둘 다 생략 시 거부", e_none is not None, e_none)

    e_top = _expect_err(lambda: node_moves.move_cluster(VAULT, "W1", new_name="W1Renamed"))
    check("최상위 Scope 군집 개명 거부", e_top is not None and "top-level" in str(e_top), e_top)

    e_top_d = _expect_err(lambda: node_moves.move_cluster(VAULT, "D1", new_name="D1Renamed"))
    check("최상위 Domain 군집 개명 거부", e_top_d is not None and "top-level" in str(e_top_d), e_top_d)

    e_top_p = _expect_err(lambda: node_moves.move_cluster(VAULT, "P1", new_name="P1Renamed"))
    check("최상위 Person 군집 개명 거부", e_top_p is not None and "top-level" in str(e_top_p), e_top_p)

    e_ord = _expect_err(lambda: node_moves.move_cluster(VAULT, "RenRef", new_name="RenRef2"))
    check("일반 노드는 move_cluster 거부 및 rename_node 안내",
          e_ord is not None and "rename_node" in str(e_ord), e_ord)

    e_und = _expect_err(lambda: node_moves.move_cluster(VAULT, "DomSub", new_name="_badsub"))
    check("밑줄 접두 이름 개명 거부", e_und is not None, e_und)

    e_clash = _expect_err(lambda: node_moves.move_cluster(VAULT, "DomSub", new_name="subdst"))
    check("전역 이식성 키 충돌(대소문자) 개명 거부", e_clash is not None, e_clash)

    # rename_node에서 하위 허브 개명 시도 → move_cluster 이용 안내 완결
    e_rn_sub = _expect_err(lambda: node_moves.rename_node(VAULT, "DomSub", "DomSubNew"))
    check("rename_node 하위 허브 거부 시 move_cluster(name=..., new_name=...) 안내",
          e_rn_sub is not None and "move_cluster(name=..., new_name=...)" in "\n".join(e_rn_sub.violations),
          e_rn_sub)
    e_rn_top = _expect_err(lambda: node_moves.rename_node(VAULT, "W1", "W1New"))
    check("rename_node 최상위 허브 거부 시 사용자 제안 안내 유지",
          e_rn_top is not None and "Propose the change to the user" in "\n".join(e_rn_top.violations), e_rn_top)

    # 2) 미완료 증류가 하위 자식에 걸려 있으면 move_cluster 개명 거부(실제 허브 배선 실패 유도)
    from osk import nodefile as _nf
    orig_write = _nf.write_file
    fail_once = {"hit": True}

    def fail_prot_hub(p, data):
        if Path(p).name == "ProtSub.md" and fail_once["hit"]:
            fail_once["hit"] = False
            raise OSError("injected hub fail")
        return orig_write(p, data)

    (_TMP / "00_Scope/W1/ProtSub/ProtOrphan.md").write_text(
        _node("261001-po00-0001", "미완료 고아", "초기"), encoding="utf-8")
    with mock.patch("osk.nodefile.write_file", side_effect=fail_prot_hub):
        pend_r = distillation.update_node(
            VAULT, {"key": "prb-pending-child", "sources": ["RenRef"], "hub": "ProtSub"},
            name="ProtOrphan", old_text="초기", new_text="초기\n\n증류 미완료 단락.")
    check("미완료 증류 상태 조성 성공", pend_r.get("ok") is True and pend_r["distillation"]["status"] == "pending", pend_r)
    try:
        e_pend = _expect_err(lambda: node_moves.move_cluster(VAULT, "ProtSub", new_name="ProtSubPend"))
        check("하위 자식에 미완료 증류 있으면 move_cluster 개명 거부",
              e_pend is not None and "pending distillation" in str(e_pend), e_pend)
    finally:
        distillation.resume(VAULT, "prb-pending-child", name="ProtOrphan")

    # 3) 동명 중복(W2 일반 노드 vs W1 하위 허브) id 특정 복구
    dup_dir = _TMP / "00_Scope/W1/DupClus"
    dup_dir.mkdir(exist_ok=True)
    (dup_dir / "DupClus.md").write_text(_node("261001-dc00-0001", "중복 허브", "# DupClus"), encoding="utf-8")
    (_TMP / "00_Scope/W2/DupClus.md").write_text(_node("261001-dc00-0002", "중복 일반", "W2 일반"), encoding="utf-8")
    w1_p = _TMP / "00_Scope/W1/W1.md"
    w1_p.write_text(w1_p.read_text(encoding="utf-8").replace("- [[ProtCase]]", "- [[ProtCase]]\n- [[DupClus]]"),
                    encoding="utf-8")
    w2r_p = _TMP / "00_Scope/W2/W2OutRef.md"
    w2r_p.write_text(w2r_p.read_text(encoding="utf-8").replace("W2 본문", "W2 본문 [[DupClus]]"),
                     encoding="utf-8")
    e_dup = _expect_err(lambda: node_moves.move_cluster(VAULT, "DupClus", new_name="DupClusFixed"))
    check("동명 중복 군집 개명 시 후보 (경로, id) 안내 후 거부",
          e_dup is not None and "261001-dc00-0001" in "\n".join(e_dup.violations), e_dup)
    r_dup = node_moves.move_cluster(VAULT, "261001-dc00-0001", new_name="DupClusFixed")
    check("동명 중복 군집 id 특정 개명 시 직속 부모 허브 W1만 치환하고 W2 모호 참조 보존",
          r_dup.get("ok") is True
          and "[[DupClusFixed]]" in contract.parse(_TMP / "00_Scope/W1/W1.md").body
          and "[[DupClus]]" in contract.parse(_TMP / "00_Scope/W2/W2OutRef.md").body
          and any(u["reason"] == "ambiguous_duplicate_stem" for u in (r_dup.get("unrewritten_refs") or [])), r_dup)

    # 4) 중단 복구: 폴더 개명 직후(허브 교체 전) 중단 시 재시도 수렴
    cr_dir = _TMP / "00_Scope/W1/CrashSub"
    cr_dir.mkdir(exist_ok=True)
    (cr_dir / "CrashSub.md").write_text(_node("261001-cs00-0001", "크래시 허브", "# CrashSub"), encoding="utf-8")
    (cr_dir / "CrashChild.md").write_text(_node("261001-cs00-0002", "크래시 자식", "[[CrashSub]]"), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[DupClusFixed]]", new_text="- [[DupClusFixed]]\n- [[CrashSub]]")
    with mock.patch.object(node_moves, "_swap_target_file", side_effect=OSError("injected crash")):
        try:
            node_moves.move_cluster(VAULT, "CrashSub", new_name="CrashSubOk")
        except OSError:
            pass
    check("중단 직후 저널 존재 및 폴더만 신이름 상태",
          node_moves._rename_journal_path(VAULT).is_file()
          and (_TMP / "00_Scope/W1/CrashSubOk/CrashSub.md").is_file())
    r_res = node_moves.move_cluster(VAULT, "CrashSub", new_name="CrashSubOk")
    check("재시도 시 중단된 군집 개명 수렴(resumed=True, 허브·자식·부모 허브 완결, 저널 삭제)",
          r_res.get("ok") is True and r_res.get("resumed") is True
          and (_TMP / "00_Scope/W1/CrashSubOk/CrashSubOk.md").is_file()
          and not (_TMP / "00_Scope/W1/CrashSubOk/CrashSub.md").exists()
          and "[[CrashSubOk]]" in contract.parse(_TMP / "00_Scope/W1/CrashSubOk/CrashChild.md").body
          and "[[CrashSubOk]]" in contract.parse(_TMP / "00_Scope/W1/W1.md").body
          and not node_moves._rename_journal_path(VAULT).exists(), r_res)


def test_mcp_surface_move_cluster_aliases() -> None:
    tools = mcp_server.mcp._tool_manager._tools
    mc_model = tools["move_cluster"].fn_metadata.arg_model
    v1 = mc_model.model_validate({"id": "DomSub", "title": "DomSubMcp", "session": "ignored"})
    check("MCP move_cluster id/title 별칭 및 숨김 session 검증 통과",
          v1.name == "DomSub" and v1.new_name == "DomSubMcp" and v1.dest_parent is None, v1)
    r_mcp = mcp_server.move_cluster("DomSub", new_name="DomSubMcp")
    check("MCP move_cluster(dest_parent=None, new_name=...) 실제 호출 성공",
          r_mcp.get("ok") is True and r_mcp["cluster"] == "DomSubMcp"
          and (_TMP / "00_Domain/D1/DomSubMcp/DomSubMcp.md").is_file()
          and "[[DomSubMcp]]" in contract.parse(_TMP / "00_Domain/D1/D1.md").body, r_mcp)


def test_r1_cluster_crash_recovery_conflict_guards() -> None:
    """1차 리뷰 #1: 군집 개명 복구 시 구 허브 해시·목적지 점유·임시 폴더 식별자 충돌 방어."""
    # 1a) 중단 후 구 허브 편집 → 덮어쓰기 거부 + 저널·편집본 보존
    d1 = _TMP / "00_Scope/W1/CrEdit"
    d1.mkdir(exist_ok=True)
    orig_hub_txt = _node("261001-ce00-0001", "크래시 편집 허브", "# CrEdit\n\n원본.")
    (d1 / "CrEdit.md").write_text(orig_hub_txt, encoding="utf-8")
    with mock.patch.object(node_moves, "_swap_target_file", side_effect=OSError("crash")):
        try:
            node_moves.move_cluster(VAULT, "CrEdit", new_name="CrEditNew")
        except OSError:
            pass
    old_in_new = _TMP / "00_Scope/W1/CrEditNew/CrEdit.md"
    edited_txt = orig_hub_txt.replace("원본.", "사용자 수동 편집.")
    old_in_new.write_text(edited_txt, encoding="utf-8")
    e_edit = _expect_err(lambda: node_moves.move_cluster(VAULT, "CrEdit", new_name="CrEditNew"))
    check("R1a 구 허브 내용 변조 시 복구 거부 및 저널·편집본 보존",
          e_edit is not None and "changed after the interruption, so it was not overwritten" in str(e_edit)
          and node_moves._rename_journal_path(VAULT).is_file()
          and old_in_new.read_text(encoding="utf-8") == edited_txt
          and not (_TMP / "00_Scope/W1/CrEditNew/CrEditNew.md").exists(), e_edit)
    old_in_new.write_text(orig_hub_txt, encoding="utf-8")
    r_ok1 = node_moves.move_cluster(VAULT, "CrEdit", new_name="CrEditNew")
    check("R1a 원복 후 재시도 정상 수렴", r_ok1.get("ok") is True and r_ok1.get("resumed") is True, r_ok1)

    # 1b) 중단 후 목적지 자리에 동기화 파일 생성 → 덮어쓰기 거부 + 양쪽 파일·저널 보존
    d2 = _TMP / "00_Scope/W1/CrOcc"
    d2.mkdir(exist_ok=True)
    (d2 / "CrOcc.md").write_text(_node("261001-co00-0001", "크래시 점유 허브", "# CrOcc"), encoding="utf-8")
    with mock.patch.object(node_moves, "_swap_target_file", side_effect=OSError("crash")):
        try:
            node_moves.move_cluster(VAULT, "CrOcc", new_name="CrOccNew")
        except OSError:
            pass
    rogue_dst = _TMP / "00_Scope/W1/CrOccNew/CrOccNew.md"
    rogue_txt = _node("261001-co00-9999", "동기화 충돌 파일", "외부 동기화 생성.")
    rogue_dst.write_text(rogue_txt, encoding="utf-8")
    e_occ = _expect_err(lambda: node_moves.move_cluster(VAULT, "CrOcc", new_name="CrOccNew"))
    check("R1b 목적지 점유 시 복구 거부 및 양쪽 파일·저널 보존",
          e_occ is not None and "unexpected file" in str(e_occ)
          and node_moves._rename_journal_path(VAULT).is_file()
          and (_TMP / "00_Scope/W1/CrOccNew/CrOcc.md").is_file()
          and rogue_dst.read_text(encoding="utf-8") == rogue_txt, e_occ)
    rogue_dst.unlink()
    r_ok2 = node_moves.move_cluster(VAULT, "CrOcc", new_name="CrOccNew")
    check("R1b 충돌 파일 제거 후 재시도 정상 수렴", r_ok2.get("ok") is True and r_ok2.get("resumed") is True, r_ok2)

    # 1c) 대소문자 폴더 교체 중간 중단 시 tmp_dir 허브 식별자 불일치 거부
    d3 = _TMP / "00_Scope/W1/CrCase"
    d3.mkdir(exist_ok=True)
    c3_txt = _node("261001-r1cc-0001", "대소문자 크래시", "# CrCase")
    (d3 / "CrCase.md").write_text(c3_txt, encoding="utf-8")
    orig_replace = os.replace
    step = {"n": 0}

    def crash_mid_dir_swap(a, b):
        if Path(a).name == "CrCase" and ".osk-cluster-rename-" in Path(b).name:
            orig_replace(a, b)
            step["n"] = 1
            return
        if step["n"] == 1 and ".osk-cluster-rename-" in Path(a).name:
            step["n"] = 2
            raise OSError("mid dir swap crash")
        return orig_replace(a, b)

    with mock.patch("osk.node_moves.os.replace", side_effect=crash_mid_dir_swap):
        try:
            node_moves.move_cluster(VAULT, "CrCase", new_name="crcase")
        except OSError:
            pass
    tmp_dir = _TMP / "00_Scope/W1/.osk-cluster-rename-261001-r1cc-0001.tmp"
    check("R1c 대소문자 폴더 교체 중단 직후 임시 폴더 존재", tmp_dir.is_dir())
    (tmp_dir / "CrCase.md").write_text(_node("261001-r1cc-9999", "위조 허브", "변조"), encoding="utf-8")
    e_tmp = _expect_err(lambda: node_moves.move_cluster(VAULT, "CrCase", new_name="crcase"))
    check("R1c 임시 폴더 허브 식별자 불일치 시 복구 거부 및 임시 폴더·저널 보존",
          e_tmp is not None and tmp_dir.is_dir() and node_moves._rename_journal_path(VAULT).is_file(), e_tmp)
    (tmp_dir / "CrCase.md").write_text(c3_txt, encoding="utf-8")
    r_ok3 = node_moves.move_cluster(VAULT, "CrCase", new_name="crcase")
    check("R1c 임시 폴더 정상 복구 후 수렴",
          r_ok3.get("ok") is True and r_ok3.get("resumed") is True
          and not tmp_dir.exists() and "crcase" in os.listdir(_TMP / "00_Scope/W1"), r_ok3)


def test_r2_protected_boundary_skips_auto_hub_strip_and_revert_keeps_link() -> None:
    """1차 리뷰 #2: 비보호 출발 → 보호 도착 이동 시 출발 허브 자동 삭제 보류 및 반려 후 고아 방지."""
    src_d = _TMP / "00_Scope/W1/UnprotSrc"
    dst_d = _TMP / "00_Scope/W1/ProtDst"
    src_d.mkdir(exist_ok=True)
    dst_d.mkdir(exist_ok=True)
    (src_d / "UnprotSrc.md").write_text(
        _node("261001-us00-0001", "비보호 출발 허브", "# UnprotSrc\n\n- [[BoundNode]]\n- [[BoundSub]]"),
        encoding="utf-8")
    (src_d / "BoundNode.md").write_text(_node("261001-us00-0002", "경계 노드", "본문."), encoding="utf-8")
    sub_d = src_d / "BoundSub"
    sub_d.mkdir(exist_ok=True)
    (sub_d / "BoundSub.md").write_text(_node("261001-us00-0003", "경계 하위군집", "# BoundSub"), encoding="utf-8")
    (dst_d / "ProtDst.md").write_text(_node("261001-pd00-0001", "보호 도착 허브", "# ProtDst"), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[CrashSubOk]]",
                      new_text="- [[CrashSubOk]]\n- [[UnprotSrc]]\n- [[ProtDst]]")
    approval_acts.protect(VAULT, "00_Scope/W1/ProtDst", reason="R2 테스트 보호")

    r_mv = node_moves.move_nodes(VAULT, ["BoundNode"], "00_Scope/W1/ProtDst")
    src_hl = next(h for h in r_mv["hub_links"] if h["hub"] == "UnprotSrc")
    check("R2a 비보호→보호 move_nodes 시 출발 허브 자동 삭제 보류(protected_boundary)",
          src_hl.get("auto_remove_skipped") == "protected_boundary"
          and not src_hl.get("auto_removed")
          and src_hl.get("remove") == ["BoundNode"]
          and "- [[BoundNode]]" in contract.parse(src_d / "UnprotSrc.md").body, src_hl)

    base = approvals.approved_hash(VAULT, "00_Scope/W1/ProtDst")
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1/ProtDst")
    approval_acts.revert(VAULT, "00_Scope/W1/ProtDst", base, work, reason="R2a 반려")
    check("R2a 보호영역 반려 후 BoundNode 원위치 복귀 및 출발 허브 링크 보존(고아 없음)",
          (src_d / "BoundNode.md").is_file()
          and "- [[BoundNode]]" in contract.parse(src_d / "UnprotSrc.md").body
          and approvals.state(VAULT, "00_Scope/W1/ProtDst") == "clean")

    r_mc = node_moves.move_cluster(VAULT, "BoundSub", dest_parent="00_Scope/W1/ProtDst", new_name="BoundSubNew")
    src_hl2 = next(h for h in r_mc["hub_links"] if h["hub"] == "UnprotSrc")
    check("R2b 비보호→보호 move_cluster(이동+개명) 시에도 출발 허브 자동 삭제 보류",
          src_hl2.get("auto_remove_skipped") == "protected_boundary"
          and not src_hl2.get("auto_removed")
          and "- [[BoundSubNew]]" in contract.parse(src_d / "UnprotSrc.md").body, src_hl2)
    base2 = approvals.approved_hash(VAULT, "00_Scope/W1/ProtDst")
    work2 = region_tree.working_tree_hash(VAULT, "00_Scope/W1/ProtDst")
    approval_acts.revert(VAULT, "00_Scope/W1/ProtDst", base2, work2, reason="R2b 반려")
    check("R2b 반려 후 하위군집 복귀 및 출발 허브 링크 [[BoundSub]] 원상 복원",
          (src_d / "BoundSub/BoundSub.md").is_file()
          and "- [[BoundSub]]" in contract.parse(src_d / "UnprotSrc.md").body
          and approvals.state(VAULT, "00_Scope/W1/ProtDst") == "clean")


def _is_case_insensitive_fs(root: Path) -> bool:
    probe = root / ".osk-case-probe-Aa"
    probe.write_text("", encoding="utf-8")
    try:
        return (root / ".osk-case-probe-aa").exists()
    finally:
        probe.unlink(missing_ok=True)


def test_r3_case_only_revert_dir_swap_journal_crash_recovery() -> None:
    """1차 리뷰 #3 · 2차 리뷰 #8: 대소문자 군집 반려 임시 폴더 교체 저널 복구(대소문자 구분/비구분 FS 모두 검증)."""
    reg = "00_Scope/W1/ProtRevCase"
    reg_d = _TMP / reg
    sub_d = reg_d / "SubCase"
    sub_d.mkdir(parents=True, exist_ok=True)
    (reg_d / "ProtRevCase.md").write_text(
        _node("261001-r3rc-0001", "대소문자 반려 보호", "# ProtRevCase\n\n- [[SubCase]]"), encoding="utf-8")
    (sub_d / "SubCase.md").write_text(_node("261001-r3rc-0002", "하위 대소문자", "# SubCase\n\n- [[SubCaseChild]]"),
                                      encoding="utf-8")
    (sub_d / "SubCaseChild.md").write_text(_node("261001-r3rc-0003", "하위 자식", "본문 [[SubCase]]."), encoding="utf-8")
    other_ext = _TMP / "00_Scope/W1/RevCaseExt.md"
    other_ext.write_text(
        _node("261001-r3rc-0004", "외부 참조", f"허브 [[SubCase]] 및 경로 [[{reg}/SubCase/SubCaseChild]]."),
        encoding="utf-8")
    other_mv = _TMP / "00_Scope/W1/RevCaseImported.md"
    other_mv.write_text(_node("261001-r3rc-0005", "외부 유입 노드", "유입 후 원복 확인."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[ProtDst]]",
                      new_text="- [[ProtDst]]\n- [[ProtRevCase]]\n- [[RevCaseExt]]\n- [[RevCaseImported]]")
    approval_acts.protect(VAULT, reg, reason="R3 보호")

    r_ren = node_moves.move_cluster(VAULT, "SubCase", new_name="subcase")
    check("R3 대소문자 군집 개명 성공", r_ren.get("ok") is True, r_ren)
    node_moves.move_nodes(VAULT, ["RevCaseImported"], f"{reg}/subcase")
    base = approvals.approved_hash(VAULT, reg)
    work = region_tree.working_tree_hash(VAULT, reg)
    jpath = approval_acts._revert_journal_path(VAULT, reg)

    if _is_case_insensitive_fs(_TMP):
        orig_replace = os.replace
        state = {"moved_tmp": None}

        def crash_after_tmp(a, b):
            if Path(a).name == "subcase" and ".osk-revert-dir-" in Path(b).name:
                orig_replace(a, b)
                state["moved_tmp"] = Path(b)
                return
            if state["moved_tmp"] is not None and Path(a) == state["moved_tmp"]:
                raise OSError("injected revert dir swap crash")
            return orig_replace(a, b)

        with mock.patch("osk.approval_acts.os.replace", side_effect=crash_after_tmp):
            try:
                approval_acts.revert(VAULT, reg, base, work, reason="R3 중단 테스트")
            except OSError:
                pass
        moved_tmp = state["moved_tmp"]
    else:
        # 대소문자 구분 FS(Linux ext4 등): 일반 반려 성공 확인 뒤, 영속 저널 기반 임시 폴더 복구 경로를 직접 재현한다.
        approval_acts.revert(VAULT, reg, base, work, reason="R3 대소문자 구분 FS 일반 반려")
        check("R3 대소문자 구분 FS 일반 반려 clean 수렴",
              approvals.state(VAULT, reg) == "clean" and (reg_d / "SubCase/SubCase.md").is_file())
        node_moves.move_cluster(VAULT, "SubCase", new_name="subcase")
        node_moves.move_nodes(VAULT, ["RevCaseImported"], f"{reg}/subcase")
        base = approvals.approved_hash(VAULT, reg)
        table = region_tree.tree_table_for_region(VAULT, reg, base) or {}
        root_real, region_real = Path(os.path.realpath(VAULT.root)), Path(os.path.realpath(reg_d))
        unmoves = approval_acts._plan_unmoves(VAULT, region_real, table, approvals.moves_since(VAULT, reg))
        reverted_renames = [(a, h) for a, h in unmoves if a.stem != h.stem]
        path_moves = approval_acts._path_rewritten_moves(VAULT, region_real, root_real, reg, unmoves)
        moved_tmp = reg_d / ".osk-revert-dir-sim001.tmp"
        dir_swaps = [{"from": f"{reg}/subcase", "to": f"{reg}/SubCase",
                      "tmp": f"{reg}/{moved_tmp.name}"}]
        data = approval_acts._build_revert_journal(
            VAULT, reg, base, reverted_renames, path_moves, dir_swaps, unmoves, {},
            approval_acts._plan_outside_reverts(VAULT, region_real, reverted_renames, path_moves))
        approval_acts._save_revert_journal(VAULT, reg, data)
        os.replace(reg_d / "subcase", moved_tmp)

    jdata = json.loads(jpath.read_text(encoding="utf-8")) if jpath.is_file() else {}
    check("R3 중단 직후 반려 저널에 dir_swaps 영속화 및 임시 폴더 존재",
          jpath.is_file() and bool(jdata.get("dir_swaps"))
          and moved_tmp is not None and moved_tmp.is_dir(), jdata)

    # 목적지 자리에 예상 밖 디렉터리가 끼어든 경우 fail-closed 보존 확인
    rogue_dir = reg_d / "SubCase"
    rogue_dir.mkdir()
    (rogue_dir / "rogue.txt").write_text("do not overwrite", encoding="utf-8")
    work_rogue = region_tree.working_tree_hash(VAULT, reg)
    try:
        approval_acts.revert(VAULT, reg, base, work_rogue, reason="R3 충돌 테스트")
        conflict_err = None
    except ValueError as e:
        conflict_err = e
    check("R3 복구 목적지 폴더 점유 시 fail-closed 거부 및 임시 폴더·저널·충돌 폴더 보존",
          conflict_err is not None and "Revert recovery conflict" in str(conflict_err)
          and moved_tmp.is_dir() and (rogue_dir / "rogue.txt").is_file() and jpath.is_file(),
          conflict_err)
    (rogue_dir / "rogue.txt").unlink()
    rogue_dir.rmdir()

    work_retry = region_tree.working_tree_hash(VAULT, reg)
    approval_acts.revert(VAULT, reg, base, work_retry, reason="R3 재시도 수렴")
    check("R3 재시도 반려 완료(clean, 대소문자 원복, 임시 폴더·저널 제거, 유입 노드 원위치, 외부 경로형 역참조 원복)",
          approvals.state(VAULT, reg) == "clean"
          and "SubCase" in os.listdir(reg_d)
          and "SubCase.md" in os.listdir(reg_d / "SubCase")
          and not moved_tmp.exists()
          and not jpath.exists()
          and other_mv.is_file()
          and f"[[{reg}/SubCase/SubCaseChild]]" in contract.parse(other_ext).body
          and "[[SubCase]]" in contract.parse(other_ext).body)


def test_r4_cluster_rename_rewrites_child_path_refs_and_reverts() -> None:
    """1차 리뷰 #4: 군집 개명 시 하위 노드 경로형 참조 치환·보호경계 검사·재검토 승계·반려 원복."""
    reg = "00_Scope/W1/PathCluster"
    reg_d = _TMP / reg
    sub_d = reg_d / "SubP"
    sub_d.mkdir(parents=True, exist_ok=True)
    (reg_d / "PathCluster.md").write_text(
        _node("261001-r4pc-0001", "경로 보호 루트", "# PathCluster\n\n- [[SubP]]\n- [[ProtGuard]]"), encoding="utf-8")
    (sub_d / "SubP.md").write_text(
        _node("261001-r4pc-0002", "경로 하위 허브", f"# SubP\n\n- [[{reg}/SubP/LeafP]]\n- [[SibP]]"),
        encoding="utf-8")
    (sub_d / "LeafP.md").write_text(_node("261001-r4pc-0003", "경로 잎", "잎 본문."), encoding="utf-8")
    (sub_d / "SibP.md").write_text(
        _node("261001-r4pc-0004", "경로 형제", f"형제 참조 [[{reg}/SubP/LeafP]]."), encoding="utf-8")
    unp_d = _TMP / "00_Scope/W1/UnprotSubP"
    unp_d.mkdir(exist_ok=True)
    (unp_d / "UnprotSubP.md").write_text(
        _node("261001-r4pc-0005", "비보호 경로 군집", "# UnprotSubP\n\n- [[UnprotLeaf]]"), encoding="utf-8")
    (unp_d / "UnprotLeaf.md").write_text(_node("261001-r4pc-0006", "비보호 잎", "본문."), encoding="utf-8")
    (reg_d / "ProtGuard.md").write_text(
        _node("261001-r4pc-0007", "보호 경계 감시", "비보호 자식 경로 [[00_Scope/W1/UnprotSubP/UnprotLeaf]]."),
        encoding="utf-8")
    ext_p = _TMP / "00_Scope/W1/PathExt.md"
    ext_p.write_text(
        _node("261001-r4pc-0008", "외부 경로 참조", f"본문 경로 [[{reg}/SubP/LeafP]] 및 일반 [[LeafP]].",
              extra=f'derived-from: "[[{reg}/SubP/LeafP]]"\n'),
        encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[RevCaseImported]]",
                      new_text="- [[RevCaseImported]]\n- [[PathCluster]]\n- [[UnprotSubP]]\n- [[PathExt]]")
    approval_acts.protect(VAULT, reg, reason="R4 보호")

    # 비보호 군집 개명이 보호영역 안의 자식 경로형 참조를 건드리려 하면 거부
    e_pb = _expect_err(lambda: node_moves.move_cluster(VAULT, "UnprotSubP", new_name="UnprotSubP2"))
    check("R4a 비보호 군집 개명 시 보호영역 내 하위 노드 경로형 역참조 경계 차단",
          e_pb is not None and "protected-region" in str(e_pb), e_pb)

    ext_updated_before = contract.parse(ext_p).meta["updated"]
    rechecks.after_write(VAULT, graph.Index(VAULT), ext_p, contract.parse(ext_p).meta)
    seen_r4 = {"261001-r4pc-0008": rechecks.state(ext_p.read_bytes())}
    r_p = node_moves.move_cluster(VAULT, "SubP", new_name="SubPRen", _seen=seen_r4)
    ext_after = contract.parse(ext_p)
    sib_after = contract.parse(reg_d / "SubPRen/SibP.md")
    hub_after = contract.parse(reg_d / "SubPRen/SubPRen.md")
    cands_ren, _ = rechecks.candidates(VAULT)
    hit_ren = [c for c in cands_ren if c["node"] in ("PathExt", "SibP", "SubPRen")]
    check("R4b 부모 이동 없는 군집 개명 시 외부·형제·허브의 하위 노드 경로형 위키링크·derived-from 일괄 치환 및 재검토 승계",
          r_p.get("ok") is True
          and f"[[{reg}/SubPRen/LeafP]]" in ext_after.body
          and "[[LeafP]]" in ext_after.body
          and ext_after.meta.get("derived-from") == f"[[{reg}/SubPRen/LeafP]]"
          and ext_after.meta["updated"] == ext_updated_before
          and f"[[{reg}/SubPRen/LeafP]]" in sib_after.body
          and f"[[{reg}/SubPRen/LeafP]]" in hub_after.body
          and not hit_ren
          and seen_r4["261001-r4pc-0008"] == rechecks.state(ext_p.read_bytes()), (r_p, hit_ren))

    # 보호영역 반려 시 외부 노드의 경로형 자식 참조(본문+derived-from) 원복 및 재검토 승계
    base = approvals.approved_hash(VAULT, reg)
    work = region_tree.working_tree_hash(VAULT, reg)
    approval_acts.revert(VAULT, reg, base, work, reason="R4 반려")
    ext_rev = contract.parse(ext_p)
    cands_rev, _ = rechecks.candidates(VAULT)
    hit_rev = [c for c in cands_rev if c["node"] in ("PathExt", "SibP", "SubP")]
    check("R4c 보호영역 반려 시 외부 노드의 하위 노드 경로형 본문·derived-from 원복 및 재검토 승계",
          approvals.state(VAULT, reg) == "clean"
          and f"[[{reg}/SubP/LeafP]]" in ext_rev.body
          and ext_rev.meta.get("derived-from") == f"[[{reg}/SubP/LeafP]]"
          and not hit_rev, (ext_rev.meta, hit_rev))
    # 최종 검증기 PASS를 위해 레거시 경로형 derived-from 테스트 픽스처를 정본 id 표기로 정리
    ext_p.write_text(ext_p.read_text(encoding="utf-8").replace(
        f'derived-from: "[[{reg}/SubP/LeafP]]"', "derived-from: 261001-r4pc-0003"), encoding="utf-8")


def test_r5_lazy_continuation_bullet_not_auto_stripped() -> None:
    """1차 리뷰 #5: Markdown lazy continuation이 붙은 목록 항목은 단독 목록으로 오인해 삭제하지 않는다."""
    src_d = _TMP / "00_Scope/W1/LazySrc"
    dst_d = _TMP / "00_Scope/W1/LazyDst"
    src_d.mkdir(exist_ok=True)
    dst_d.mkdir(exist_ok=True)
    lazy_body = (
        "# LazySrc\n\n"
        "- [[LazyMoved]]\n"
        "정산 실패 시 반드시 적용하는 예외 규칙이다.\n\n"
        "- [[PlainMoved2]]"
    )
    (src_d / "LazySrc.md").write_text(_node("261001-lz00-0001", "연속행 허브", lazy_body), encoding="utf-8")
    (src_d / "LazyMoved.md").write_text(_node("261001-lz00-0002", "연속행 대상", "본문."), encoding="utf-8")
    (src_d / "PlainMoved2.md").write_text(_node("261001-lz00-0003", "단독 대상", "본문."), encoding="utf-8")
    (dst_d / "LazyDst.md").write_text(_node("261001-lz00-0004", "도착 허브", "# LazyDst"), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[PathExt]]",
                      new_text="- [[PathExt]]\n- [[LazySrc]]\n- [[LazyDst]]")

    res = node_moves.move_nodes(VAULT, ["LazyMoved", "PlainMoved2"], "00_Scope/W1/LazyDst")
    dep = next(h for h in res["hub_links"] if h["hub"] == "LazySrc")
    after = contract.parse(src_d / "LazySrc.md").body
    check("R5 lazy continuation 붙은 목록은 보존되고 단독 목록만 자동 제거",
          dep.get("auto_removed") == ["PlainMoved2"]
          and dep.get("remove") == ["LazyMoved"]
          and "- [[LazyMoved]]\n정산 실패 시 반드시 적용하는 예외 규칙이다." in after
          and "[[PlainMoved2]]" not in after, dep)
    check("R5 lazy continuation 전체 2행 문단이 excerpts 원문으로 제공됨",
          any(e["targets"] == ["LazyMoved"]
              and e["paragraph"] == "- [[LazyMoved]]\n정산 실패 시 반드시 적용하는 예외 규칙이다."
              for e in dep.get("excerpts") or ()), dep)


def test_r6_unrelated_move_not_included_in_cluster_rename_path_revert() -> None:
    """2차 리뷰 #6: 군집 개명과 무관한 일반 노드 이동과 타 보호영역 B는 A의 반려가 자동 수정하지 않는다."""
    reg_a = "00_Scope/W1/ProtScopeA"
    reg_b = "00_Scope/W1/ProtScopeB"
    a_d, b_d = _TMP / reg_a, _TMP / reg_b
    (a_d / "BucketA").mkdir(parents=True, exist_ok=True)
    (a_d / "SubRenA").mkdir(parents=True, exist_ok=True)
    b_d.mkdir(parents=True, exist_ok=True)
    (a_d / "ProtScopeA.md").write_text(
        _node("261001-r6pa-0001", "보호A", "# ProtScopeA\n\n- [[UnrelX]]\n- [[BucketA]]\n- [[SubRenA]]"),
        encoding="utf-8")
    (a_d / "UnrelX.md").write_text(_node("261001-r6pa-0002", "무관 이동 노드", "본문."), encoding="utf-8")
    (a_d / "BucketA/BucketA.md").write_text(_node("261001-r6pa-0003", "버킷A", "# BucketA"), encoding="utf-8")
    (a_d / "SubRenA/SubRenA.md").write_text(
        _node("261001-r6pa-0004", "개명 군집A", "# SubRenA\n\n- [[ChildA]]"), encoding="utf-8")
    (a_d / "SubRenA/ChildA.md").write_text(_node("261001-r6pa-0005", "개명 자식A", "본문."), encoding="utf-8")
    (b_d / "ProtScopeB.md").write_text(
        _node("261001-r6pb-0001", "보호B", "# ProtScopeB\n\n- [[ProtBRef]]"), encoding="utf-8")
    prot_b_ref = b_d / "ProtBRef.md"
    prot_b_ref.write_text(_node("261001-r6pb-0002", "보호B 참조", "초기."), encoding="utf-8")
    unp_ref = _TMP / "00_Scope/W1/UnprotR6Ref.md"
    unp_ref.write_text(
        _node("261001-r6un-0001", "비보호 외부 참조", f"군집 자식 [[{reg_a}/SubRenA/ChildA]]."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[LazyDst]]",
                      new_text="- [[LazyDst]]\n- [[ProtScopeA]]\n- [[ProtScopeB]]\n- [[UnprotR6Ref]]")
    approval_acts.protect(VAULT, reg_a, reason="R6 보호A")
    approval_acts.protect(VAULT, reg_b, reason="R6 보호B")

    # A 안에서 (1) 일반 노드 UnrelX를 BucketA로 이동, (2) 별개 하위 군집 SubRenA를 SubRenA2로 개명
    node_moves.move_nodes(VAULT, ["UnrelX"], f"{reg_a}/BucketA")
    node_moves.move_cluster(VAULT, "SubRenA", new_name="SubRenA2")
    # 이동·개명 이후 보호영역 B의 노드와 비보호 노드가 UnrelX의 새 경로를 참조하도록 편집
    write.update_node(VAULT, "ProtBRef", old_text="초기.",
                      new_text=f"B 참조 [[{reg_a}/BucketA/UnrelX]] 및 [[{reg_a}/SubRenA2/ChildA]].")
    write.update_node(VAULT, "UnprotR6Ref", old_text=f"군집 자식 [[{reg_a}/SubRenA2/ChildA]].",
                      new_text=f"군집 자식 [[{reg_a}/SubRenA2/ChildA]] 및 일반 이동 [[{reg_a}/BucketA/UnrelX]].")
    b_before_revert = prot_b_ref.read_bytes()

    base_a = approvals.approved_hash(VAULT, reg_a)
    work_a = region_tree.working_tree_hash(VAULT, reg_a)
    approval_acts.revert(VAULT, reg_a, base_a, work_a, reason="R6 A 반려")

    unp_after = contract.parse(unp_ref).body
    check("R6a 실제 군집 개명 자식(path_rewritten=True)만 비보호 외부 역참조 원복되고 무관한 일반 이동은 미수정",
          approvals.state(VAULT, reg_a) == "clean"
          and f"[[{reg_a}/SubRenA/ChildA]]" in unp_after
          and f"[[{reg_a}/BucketA/UnrelX]]" in unp_after, unp_after)
    check("R6b 보호영역 A의 반려가 별도 보호영역 B의 작업본(ProtBRef)을 전혀 건드리지 않음",
          prot_b_ref.read_bytes() == b_before_revert)
    # 최종 검증기 PASS를 위해 테스트 후 B를 반려하고 UnprotR6Ref의 옛 이동 경로를 정리
    approval_acts.revert(VAULT, reg_b, approvals.approved_hash(VAULT, reg_b),
                         region_tree.working_tree_hash(VAULT, reg_b), reason="R6 B 정리")
    write.update_node(VAULT, "UnprotR6Ref", old_text=f" 및 일반 이동 [[{reg_a}/BucketA/UnrelX]]", new_text="")


def test_r7_case_only_revert_with_non_node_asset() -> None:
    """2차 리뷰 #7: 비노드 파일(diagram.png·중첩 자산)을 포함한 군집의 대소문자 개명 반려."""
    reg = "00_Scope/W1/ProtAssetCase"
    reg_d = _TMP / reg
    sub_d = reg_d / "SubAsset"
    (sub_d / "assets").mkdir(parents=True, exist_ok=True)
    (reg_d / "ProtAssetCase.md").write_text(
        _node("261001-r7pa-0001", "비노드 자산 보호", "# ProtAssetCase\n\n- [[SubAsset]]"), encoding="utf-8")
    (sub_d / "SubAsset.md").write_text(
        _node("261001-r7pa-0002", "자산 하위 허브", "# SubAsset\n\n- [[SubAssetChild]]"), encoding="utf-8")
    (sub_d / "SubAssetChild.md").write_text(
        _node("261001-r7pa-0003", "자산 자식", "본문."), encoding="utf-8")
    orig_png = b"\x89PNG\r\n\x1a\nORIGINAL-DIAGRAM"
    orig_svg = b"<svg>orig</svg>"
    (sub_d / "diagram.png").write_bytes(orig_png)
    (sub_d / "assets/chart.svg").write_bytes(orig_svg)
    write.update_node(VAULT, "W1", old_text="- [[UnprotR6Ref]]",
                      new_text="- [[UnprotR6Ref]]\n- [[ProtAssetCase]]")
    approval_acts.protect(VAULT, reg, reason="R7 보호")

    r_ren = node_moves.move_cluster(VAULT, "SubAsset", new_name="subasset")
    check("R7 비노드 자산 포함 군집 대소문자 개명 성공", r_ren.get("ok") is True, r_ren)
    (reg_d / "subasset/diagram.png").write_bytes(b"MODIFIED-PNG")

    base = approvals.approved_hash(VAULT, reg)
    work = region_tree.working_tree_hash(VAULT, reg)
    approval_acts.revert(VAULT, reg, base, work, reason="R7 반려")
    check("R7 비노드 파일(diagram.png·assets/chart.svg) 포함 대소문자 개명 반려 clean 수렴 및 원본 바이트 복원",
          approvals.state(VAULT, reg) == "clean"
          and "SubAsset" in os.listdir(reg_d)
          and "SubAsset.md" in os.listdir(reg_d / "SubAsset")
          and (reg_d / "SubAsset/diagram.png").read_bytes() == orig_png
          and (reg_d / "SubAsset/assets/chart.svg").read_bytes() == orig_svg)


def test_r9_cluster_move_out_then_rename_again_reverts_child_path_refs() -> None:
    """3차 리뷰 #9: 보호영역 밖으로 군집 이동+개명 후 추가 개명해도 반려 시 전체 사슬의 경로형 역참조가 원복된다."""
    reg = "00_Scope/W1/ProtChainA"
    unp = "00_Scope/W1/UnprotChainB"
    a_d, b_d = _TMP / reg, _TMP / unp
    (a_d / "SubChain").mkdir(parents=True, exist_ok=True)
    b_d.mkdir(parents=True, exist_ok=True)
    (a_d / "ProtChainA.md").write_text(
        _node("261001-r9ca-0001", "연쇄 보호A", "# ProtChainA\n\n보호 영역 본문."), encoding="utf-8")
    (a_d / "SubChain/SubChain.md").write_text(
        _node("261001-r9ca-0002", "연쇄 하위 허브", "# SubChain\n\n- [[ChainChild]]"), encoding="utf-8")
    (a_d / "SubChain/ChainChild.md").write_text(
        _node("261001-r9ca-0003", "연쇄 자식", "본문."), encoding="utf-8")
    (b_d / "UnprotChainB.md").write_text(
        _node("261001-r9cb-0001", "비보호 목적지B", "# UnprotChainB"), encoding="utf-8")
    ext_p = _TMP / "00_Scope/W1/ChainExtRef.md"
    ext_p.write_text(
        _node("261001-r9ce-0001", "연쇄 외부 참조",
              f"허브 [[SubChain]] 및 자식 경로 [[{reg}/SubChain/ChainChild]]."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[ProtAssetCase]]",
                      new_text="- [[ProtAssetCase]]\n- [[ProtChainA]]\n- [[UnprotChainB]]\n- [[ChainExtRef]]")
    approval_acts.protect(VAULT, reg, reason="R9 보호")

    # 1단계: 보호영역 A → 비보호 B로 이동+개명 (SubChain -> MidSub)
    r1 = node_moves.move_cluster(VAULT, "SubChain", dest_parent=unp, new_name="MidSub")
    check("R9 1단계 보호영역 밖 이동+개명 성공 및 외부 경로형 참조 치환",
          r1.get("ok") is True and f"[[{unp}/MidSub/ChainChild]]" in contract.parse(ext_p).body, r1)
    # 2단계: 비보호 B 안에서 추가 개명 (MidSub -> FinalSub) — 양 끝 모두 보호영역 밖 hop
    r2 = node_moves.move_cluster(VAULT, "MidSub", new_name="FinalSub")
    check("R9 2단계 비보호 영역 내 추가 개명 성공 및 외부 경로형 참조 치환",
          r2.get("ok") is True
          and f"[[{unp}/FinalSub/ChainChild]]" in contract.parse(ext_p).body
          and "[[FinalSub]]" in contract.parse(ext_p).body, r2)

    base = approvals.approved_hash(VAULT, reg)
    work = region_tree.working_tree_hash(VAULT, reg)
    approval_acts.revert(VAULT, reg, base, work, reason="R9 연쇄 개명 반려")
    ext_after = contract.parse(ext_p).body
    check("R9 반려 후 자식 원위치 복귀 및 2단계 사슬 역치환으로 외부 경로형·허브 참조 완전 원복",
          approvals.state(VAULT, reg) == "clean"
          and (a_d / "SubChain/SubChain.md").is_file()
          and (a_d / "SubChain/ChainChild.md").is_file()
          and not (b_d / "FinalSub/ChainChild.md").exists()
          and f"[[{reg}/SubChain/ChainChild]]" in ext_after
          and "[[SubChain]]" in ext_after, ext_after)


def test_r10_security_audit_regressions() -> None:
    """독립 보안 감사 회귀: (1) move_cluster 동명 하위 노드 누락 방지(idx.entries_under),
    (2) 비보호→보호 동시 이동+개명 뒤 반려 시 내부 자식 링크 원복, (3) 볼트 루트 해석 경로 링크([[00_Scope/..]]) 무크래시."""
    # 1) 동명 하위 노드(00_Scope/W1/DupSub/TwinNode.md vs 00_Scope/W2/TwinNode.md)가 있어도 군집의 자식을 바로 고른다
    sub_d = _TMP / "00_Scope/W1/DupSub"
    sub_d.mkdir(parents=True, exist_ok=True)
    (sub_d / "DupSub.md").write_text(
        _node("261001-r10h-0001", "동명자식 허브", "# DupSub\n\n- [[00_Scope/W1/DupSub/TwinNode]]"), encoding="utf-8")
    (sub_d / "TwinNode.md").write_text(
        _node("261001-r10a-0001", "동명자식 A", "자식 A 본문."), encoding="utf-8")
    twin_w2 = _TMP / "00_Scope/W2/TwinNode.md"
    twin_w2.write_text(_node("261001-r10b-0001", "동명자식 B", "자식 B 본문."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[ChainExtRef]]",
                      new_text="- [[ChainExtRef]]\n- [[DupSub]]")
    write.update_node(VAULT, "W2", old_text="- [[W2OutRef]]",
                      new_text="- [[W2OutRef]]\n- [[00_Scope/W2/TwinNode]]")
    # TwinNode A가 idx.nodes에서 W2/TwinNode에 덮여도 개명은 그 군집의 자식 A만 옮긴다. TwinNode A의 id에
    # 남은 pin 기록은 개명을 막지 않는다(pin 폐지 — #455).
    pin_path = VAULT.pins
    pin_path.parent.mkdir(parents=True, exist_ok=True)
    old_pin = pin_path.read_bytes() if pin_path.exists() else None
    core.ledger_append(pin_path, {"kind": "pin", "target": "261001-r10a-0001", "reason": "r10 pin"})
    try:
        r_ren = node_moves.move_cluster(VAULT, "DupSub", new_name="DupSubRen")
        moved_a = _TMP / "00_Scope/W1/DupSubRen/TwinNode.md"
        check("R10a 동명 하위 노드를 품은 군집 개명은 자식 A만 옮기고 남은 pin 기록에 막히지 않는다",
              r_ren.get("ok") is True and moved_a.is_file()
              and contract.parse(moved_a).id == "261001-r10a-0001"
              and contract.parse(twin_w2).id == "261001-r10b-0001", r_ren)
        r_back = node_moves.move_cluster(VAULT, "DupSubRen", new_name="DupSub")
        check("R10a 되돌리는 개명도 자식 A를 제자리로 옮긴다",
              r_back.get("ok") is True and (sub_d / "TwinNode.md").is_file(), r_back)
    finally:
        if old_pin is None:
            pin_path.unlink(missing_ok=True)
        else:
            pin_path.write_bytes(old_pin)
    # 정리(동명 노드 테스트 후 validate 통과를 위해 W2 사본 제거 + W2 링크 원복)
    twin_w2.unlink()
    write.update_node(VAULT, "W2", old_text="- [[W2OutRef]]\n- [[00_Scope/W2/TwinNode]]",
                      new_text="- [[W2OutRef]]")

    # 2) 비보호 군집(내부 자식이 [[허브]]를 참조) → 보호영역 동시 이동+개명 뒤 반려 시 내부 자식 링크도 완전 원복
    write.update_node(VAULT, "TwinNode", old_text="자식 A 본문.", new_text="허브 [[DupSub]] 참조.")
    r_in = node_moves.move_cluster(VAULT, "DupSub", dest_parent="00_Scope/W1/ProtChainA", new_name="DupSubInProt")
    check("R10b-1 비보호→보호영역 동시 이동+개명 성공 및 내부 자식 역참조 치환",
          r_in.get("ok") is True and "[[DupSubInProt]]" in contract.parse(
              _TMP / "00_Scope/W1/ProtChainA/DupSubInProt/TwinNode.md").body, r_in)
    base_r10 = approvals.approved_hash(VAULT, "00_Scope/W1/ProtChainA")
    work_r10 = region_tree.working_tree_hash(VAULT, "00_Scope/W1/ProtChainA")
    approval_acts.revert(VAULT, "00_Scope/W1/ProtChainA", base_r10, work_r10, reason="R10b 반려")
    twin_back = _TMP / "00_Scope/W1/DupSub/TwinNode.md"
    check("R10b-2 보호영역 반려 후 원위치 복귀한 비보호 군집 내부 자식의 링크도 [[DupSub]]으로 원복",
          twin_back.is_file() and "[[DupSub]]" in contract.parse(twin_back).body
          and "[[DupSubInProt]]" not in contract.parse(twin_back).body,
          contract.parse(twin_back).body if twin_back.is_file() else "missing")

    # 3) 볼트 루트로 해석되는 경로형 위키링크([[00_Scope/..]])가 있어도 이동·개명 시 ValueError 없이 통과
    write.create_node(VAULT, "RootLinkTarget", "루트링크 대상", "본문.", "fable-5", space="00_Scope/W1/DupSub")
    dup_hub = sub_d / "DupSub.md"
    dup_hub_orig = dup_hub.read_text(encoding="utf-8")
    dup_hub.write_text(
        dup_hub_orig.replace("- [[00_Scope/W1/DupSub/TwinNode]]",
                             "- [[TwinNode]]\n- [[RootLinkTarget]]\n\n참고 예시 [[00_Scope/..]] 문장."),
        encoding="utf-8")
    r_mv = node_moves.move_nodes(VAULT, ["RootLinkTarget"], "00_Scope/W2")
    r_rn = node_moves.rename_node(VAULT, "RootLinkTarget", "RootLinkRenamed")
    check("R10c 볼트 루트 해석 경로 링크([[00_Scope/..]]) 존재 시 이동·개명 무크래시",
          r_mv.get("ok") is True and r_rn.get("ok") is True, (r_mv, r_rn))
    dup_hub.write_text(dup_hub.read_text(encoding="utf-8").replace("\n\n참고 예시 [[00_Scope/..]] 문장.", ""),
                       encoding="utf-8")
    write.update_node(VAULT, "W2", old_text="- [[W2OutRef]]", new_text="- [[W2OutRef]]\n- [[RootLinkRenamed]]")


def test_r11_revert_journal_replay_revalidates_protection_and_identity() -> None:
    """PR #453 3차 리뷰: 영속 반려 저널 재개 시 영역 밖 역참조의 현재 보호 경계와 노드 동일성을 쓰기 전 전수 검증."""
    reg_a = "00_Scope/W1/ProtR11A"
    reg_b = "00_Scope/W1/R11SubB"
    a_d, b_d = _TMP / reg_a, _TMP / reg_b
    a_d.mkdir(parents=True, exist_ok=True)
    b_d.mkdir(parents=True, exist_ok=True)
    (a_d / "ProtR11A.md").write_text(
        _node("261001-r11a-0001", "R11 보호A", "# ProtR11A\n\n- [[R11Target]]"), encoding="utf-8")
    (a_d / "R11Target.md").write_text(
        _node("261001-r11a-0002", "R11 대상", "본문."), encoding="utf-8")
    ext1_p = _TMP / "00_Scope/W1/R11Ext1.md"
    ext1_p.write_text(_node("261001-r11e-0001", "R11 외부1", "참조 [[R11Target]]."), encoding="utf-8")
    (b_d / "R11SubB.md").write_text(
        _node("261001-r11b-0001", "R11 하위B", "# R11SubB\n\n- [[R11ExtB]]"), encoding="utf-8")
    extb_p = b_d / "R11ExtB.md"
    extb_p.write_text(_node("261001-r11b-0002", "R11 외부B", "참조 [[R11Target]]."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[DupSub]]",
                      new_text="- [[DupSub]]\n- [[ProtR11A]]\n- [[R11Ext1]]\n- [[R11SubB]]")
    approval_acts.protect(VAULT, reg_a, reason="R11A 보호")

    # 1) 개명 후 반려 저널만 남기고 중단된 상태를 만든 뒤, 영역 밖 역참조가 속한 하위 군집 B가 새로 보호영역으로 지정됨.
    rn1 = node_moves.rename_node(VAULT, "R11Target", "R11TargetNew")
    check("R11-1 보호A 내부 노드 개명 및 외부 2곳 역참조 치환",
          rn1.get("ok") is True and "[[R11TargetNew]]" in contract.parse(ext1_p).body
          and "[[R11TargetNew]]" in contract.parse(extb_p).body, rn1)
    base_a = approvals.approved_hash(VAULT, reg_a)
    work_a = region_tree.working_tree_hash(VAULT, reg_a)
    # _apply_outside_journal 진입 직전 중단 상황을 재현해 영속 저널을 저장한다.
    with mock.patch("osk.approval_acts._apply_outside_journal", side_effect=OSError("crash right after journal save")):
        try:
            approval_acts.revert(VAULT, reg_a, base_a, work_a, reason="R11 중단")
        except OSError:
            pass
    check("R11-2 중단 직후 영속 저널 생성 확인", approval_acts._load_revert_journal(VAULT, reg_a, base_a) is not None)
    approval_acts.protect(VAULT, reg_b, reason="R11B 동기화 보호 지정")
    try:
        approval_acts.revert(VAULT, reg_a, base_a, work_a, reason="R11 재시도(보호 경계 충돌)")
        b_err = None
    except ValueError as exc:
        b_err = exc
    check("R11-3 저널 재개 시 새 보호영역 B 경계 감지 → 쓰기 전 전면 중단·외부1/B 무변·저널 보존",
          b_err is not None and "another protected region" in str(b_err)
          and "[[R11TargetNew]]" in contract.parse(ext1_p).body
          and "[[R11TargetNew]]" in contract.parse(extb_p).body
          and approvals.state(VAULT, reg_b) == "clean"
          and approvals.state(VAULT, reg_a) == "pending"
          and approval_acts._load_revert_journal(VAULT, reg_a, base_a) is not None, b_err)
    approval_acts.unprotect(VAULT, reg_b, reason="R11B 보호 해제")
    approval_acts.revert(VAULT, reg_a, base_a, work_a, reason="R11 보호 해제 후 재개")
    check("R11-4 B 보호 해제 뒤 보존된 저널로 반려 재개 수렴",
          approvals.state(VAULT, reg_a) == "clean"
          and (a_d / "R11Target.md").is_file()
          and "[[R11Target]]" in contract.parse(ext1_p).body
          and "[[R11Target]]" in contract.parse(extb_p).body
          and approval_acts._load_revert_journal(VAULT, reg_a, base_a) is None)

    # 2) 저널 재개 시 영역 밖 역참조 경로가 다른 노드(id 불일치)로 교체된 경우 쓰기 전 중단·저널 보존
    rn2 = node_moves.rename_node(VAULT, "R11Target", "R11TargetId")
    base_a2 = approvals.approved_hash(VAULT, reg_a)
    work_a2 = region_tree.working_tree_hash(VAULT, reg_a)
    with mock.patch("osk.approval_acts._apply_outside_journal", side_effect=OSError("crash after journal save 2")):
        try:
            approval_acts.revert(VAULT, reg_a, base_a2, work_a2, reason="R11 id 중단")
        except OSError:
            pass
    ext1_orig = ext1_p.read_bytes()
    ext1_p.write_text(_node("261001-r11x-9999", "R11 다른 노드", "다른 노드 [[R11TargetId]]."), encoding="utf-8")
    try:
        approval_acts.revert(VAULT, reg_a, base_a2, work_a2, reason="R11 재시도(id 불일치)")
        id_err = None
    except ValueError as exc:
        id_err = exc
    check("R11-5 저널 재개 시 외부 역참조 id 불일치 감지 → 쓰기 전 전면 중단·외부B 무변·저널 보존",
          rn2.get("ok") is True and id_err is not None and "has a different ID" in str(id_err)
          and contract.parse(ext1_p).id == "261001-r11x-9999"
          and "[[R11TargetId]]" in contract.parse(extb_p).body
          and approvals.state(VAULT, reg_a) == "pending"
          and approval_acts._load_revert_journal(VAULT, reg_a, base_a2) is not None, id_err)
    ext1_p.write_bytes(ext1_orig)
    approval_acts.revert(VAULT, reg_a, base_a2, work_a2, reason="R11 원복 뒤 정상 재개")
    check("R11-6 원노드 복구 뒤 보존된 저널로 반려 수렴 및 저널 정리",
          approvals.state(VAULT, reg_a) == "clean"
          and (a_d / "R11Target.md").is_file()
          and "[[R11Target]]" in contract.parse(ext1_p).body
          and "[[R11Target]]" in contract.parse(extb_p).body
          and approval_acts._load_revert_journal(VAULT, reg_a, base_a2) is None)
    approval_acts.unprotect(VAULT, reg_a, reason="R11A 정리")


def test_r12_cluster_rename_journal_survives_until_hub_wiring_complete() -> None:
    """PR #453 4차 리뷰: 군집 이동·개명 저널은 허브 배선 정리가 끝난 뒤에 삭제하며,
    배선 진입 전·도중·저널 삭제 직전 중단 모두 원래 요청 재시도로 배선과 `hub_links`를 완전 재생한다."""
    src_p = _TMP / "00_Scope/W1/R12Src"
    dst_p = _TMP / "00_Scope/W1/R12Dest"
    src_p.mkdir(parents=True, exist_ok=True)
    dst_p.mkdir(parents=True, exist_ok=True)
    for sub, nid in (("R12SubA", "261001-r12a-0001"), ("R12SubB", "261001-r12b-0001"), ("R12SubC", "261001-r12c-0001")):
        sd = src_p / sub
        sd.mkdir(parents=True, exist_ok=True)
        (sd / f"{sub}.md").write_text(_node(nid, f"{sub} 허브", f"# {sub}"), encoding="utf-8")
    (src_p / "R12Src.md").write_text(
        _node("261001-r12s-0001", "R12 출발 허브",
              "# R12Src\n\n- [[R12SubA]]\n- [[R12SubB]]\n- [[R12SubC]]\n\n문장 참조 [[R12SubC]]."),
        encoding="utf-8")
    (dst_p / "R12Dest.md").write_text(
        _node("261001-r12d-0001", "R12 도착 허브", "# R12Dest\n\n도착 허브 본문."), encoding="utf-8")
    write.update_node(VAULT, "W1", old_text="- [[R11SubB]]",
                      new_text="- [[R11SubB]]\n- [[R12Src]]\n- [[R12Dest]]")
    dest_rel = "00_Scope/W1/R12Dest"

    # 1) _finish_rename_plan 직후 · settle_hub_links 진입 시점 중단
    with mock.patch("osk.hub_wiring.settle_hub_links", side_effect=OSError("crash before settle_hub_links")):
        try:
            node_moves.move_cluster(VAULT, "R12SubA", dest_parent=dest_rel, new_name="R12NewA")
        except OSError:
            pass
    check("R12-1a 배선 정리 진입 전 중단 시 저널 유지 · 출발 허브 아직 미제거",
          node_moves._load_rename_journal(VAULT) is not None
          and "- [[R12NewA]]" in contract.parse(src_p / "R12Src.md").body)
    res_a = node_moves.move_cluster(VAULT, "R12SubA", dest_parent=dest_rel, new_name="R12NewA")
    src_hl_a = next((h for h in res_a["hub_links"] if h["hub"] == "R12Src"), None)
    dst_hl_a = next((h for h in res_a["hub_links"] if h["hub"] == "R12Dest"), None)
    check("R12-1b 원래 요청 재시도로 출발 허브 자동 제거·도착 허브 안내 재생·저널 정리",
          res_a.get("ok") is True and res_a.get("resumed") is True
          and "- [[R12NewA]]" not in contract.parse(src_p / "R12Src.md").body
          and src_hl_a is not None and src_hl_a.get("auto_removed") == ["R12NewA"]
          and dst_hl_a is not None and dst_hl_a.get("add") == ["R12NewA"] and "body" in dst_hl_a
          and "R12Src" not in res_a.get("rewritten_refs", [])
          and node_moves._load_rename_journal(VAULT) is None, res_a)

    # 2) settle_hub_links 도중(출발 허브 자동 제거 완료 후 도착 허브 진입 시) 중단
    with mock.patch("osk.hub_wiring._dest_hub_entry", side_effect=OSError("crash mid settle_hub_links")):
        try:
            node_moves.move_cluster(VAULT, "R12SubB", dest_parent=dest_rel, new_name="R12NewB")
        except OSError:
            pass
    check("R12-2a 배선 정리 도중(출발 허브 제거 뒤) 중단 시 저널 유지 · 출발 허브 이미 제거됨",
          node_moves._load_rename_journal(VAULT) is not None
          and "- [[R12NewB]]" not in contract.parse(src_p / "R12Src.md").body)
    res_b = node_moves.move_cluster(VAULT, "R12SubB", dest_parent=dest_rel, new_name="R12NewB")
    src_hl_b = next((h for h in res_b["hub_links"] if h["hub"] == "R12Src"), None)
    dst_hl_b = next((h for h in res_b["hub_links"] if h["hub"] == "R12Dest"), None)
    check("R12-2b 배선 도중 중단 뒤 재시도 시 출발 auto_removed 및 도착 add·body 모두 재생·저널 정리",
          res_b.get("ok") is True and res_b.get("resumed") is True
          and src_hl_b is not None and src_hl_b.get("auto_removed") == ["R12NewB"]
          and dst_hl_b is not None and dst_hl_b.get("add") == ["R12NewB"] and "body" in dst_hl_b
          and node_moves._load_rename_journal(VAULT) is None, res_b)

    # 3) settle_hub_links 완료 직후 · _clear_rename_journal 호출 직전 중단(단독 목록+문장 참조 공존)
    with mock.patch("osk.node_moves._clear_rename_journal", side_effect=OSError("crash right before clear")):
        try:
            node_moves.move_cluster(VAULT, "R12SubC", dest_parent=dest_rel, new_name="R12NewC")
        except OSError:
            pass
    check("R12-3a 저널 삭제 직전 중단 시 저널 유지 · 단독 목록 제거·문장 참조 보존",
          node_moves._load_rename_journal(VAULT) is not None
          and "- [[R12NewC]]" not in contract.parse(src_p / "R12Src.md").body
          and "문장 참조 [[R12NewC]]." in contract.parse(src_p / "R12Src.md").body)
    res_c = node_moves.move_cluster(VAULT, "R12SubC", dest_parent=dest_rel, new_name="R12NewC")
    src_hl_c = next((h for h in res_c["hub_links"] if h["hub"] == "R12Src"), None)
    dst_hl_c = next((h for h in res_c["hub_links"] if h["hub"] == "R12Dest"), None)
    check("R12-3b 저널 삭제 직전 중단 뒤 재시도 시 auto_removed+remove+excerpts+도착 add 완전 재생·저널 정리",
          res_c.get("ok") is True and res_c.get("resumed") is True
          and src_hl_c is not None and src_hl_c.get("auto_removed") == ["R12NewC"]
          and src_hl_c.get("remove") == ["R12NewC"] and src_hl_c.get("excerpts")
          and dst_hl_c is not None and dst_hl_c.get("add") == ["R12NewC"] and "body" in dst_hl_c
          and node_moves._load_rename_journal(VAULT) is None, res_c)
    write.update_node(VAULT, "R12Dest", old_text="도착 허브 본문.",
                      new_text="도착 허브 본문.\n\n- [[R12NewA]]\n- [[R12NewB]]\n- [[R12NewC]]")


def main() -> int:
    _setup_vault()
    for fn in (test_decision2a_semi_auto_hub_cleanup,
               test_decision3a_cluster_rename_only_and_children,
               test_decision3a_move_and_rename_simultaneously,
               test_decision3a_case_only_and_protected_revert,
               test_decision3a_refusals_and_dup_stem_and_crash_recovery,
               test_mcp_surface_move_cluster_aliases,
               test_r1_cluster_crash_recovery_conflict_guards,
               test_r2_protected_boundary_skips_auto_hub_strip_and_revert_keeps_link,
               test_r3_case_only_revert_dir_swap_journal_crash_recovery,
               test_r4_cluster_rename_rewrites_child_path_refs_and_reverts,
               test_r5_lazy_continuation_bullet_not_auto_stripped,
               test_r6_unrelated_move_not_included_in_cluster_rename_path_revert,
               test_r7_case_only_revert_with_non_node_asset,
               test_r9_cluster_move_out_then_rename_again_reverts_child_path_refs,
               test_r10_security_audit_regressions,
               test_r11_revert_journal_replay_revalidates_protection_and_identity,
               test_r12_cluster_rename_journal_survives_until_hub_wiring_complete):
        fn()
    rep = validate.run(VAULT, mcp_server.published_tools)
    check("전체 시나리오 뒤 검증기 PASS", rep["verdict"] == "PASS", rep.get("fail"))
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for item in FAIL:
        print("FAIL:", item)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
