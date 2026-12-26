"""노드 개명(Issue #442, 안 B: 별도 MCP 도구 `rename_node` + CLI `osk rename`) 격리 시험 수트.

- 단독 개명, 역참조(본문·별칭·절·임베드·경로형·점 포함 제목·`# 관측`·frontmatter) 자동 치환
- 코드 펜스·인라인 코드·비마크다운 첨부·비노드(`_cited/`, `CASE-*.md`)·통치 문서 보호
- `updated` 규칙(당사자 갱신, 역참조 노드 불변) 및 `rechecks.jsonl` 비전파(`이어받음`)
- 자기 대소문자 개명 2단계 임시 파일 교체 및 보호영역 반려 복원
- 동명 노드 복구용 숨김 `id` 안내·해석 및 모호한 평문 `[[옛 제목]]` 보존
- 허브(최상위·하위 `move_cluster` 안내)·통치·계약외필드·금지 제목 거부, 남은 pin 기록 무시
- 미완료 `distillation` 거부, 완료 영수증 승계, 중단 복구 저널 재시도 수렴
- MCP 표준 nullable 압축(`SCHEMA_BUDGET = 8000` 내 14도구), 인자 별칭·숨김 `session`, CLI `osk rename`
"""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory(prefix="osk-rename-b-test-")
ROOT = Path(_TMP.name) / "vault"
os.environ["OSK_VAULT_ROOT"] = str(ROOT)
os.environ["OSK_UPDATE_CHECK"] = "0"
sys.path.insert(0, str(ENGINE))

import fixed_engine  # noqa: E402,F401
from osk import (approval_acts, approvals, contract, core, distillation, graph, hub_wiring,  # noqa: E402
                 node_moves, nodefile, rechecks, region_tree, validate, write)
from osk.vault import Vault  # noqa: E402
import mcp_server  # noqa: E402

VAULT = Vault.open(ROOT)
PASS, FAIL = [], []


def check(label: str, cond, detail=None) -> None:
    if cond:
        PASS.append(label)
    else:
        FAIL.append(f"{label}: {detail!r}" if detail is not None else label)


def _node(nid: str, summary: str, body: str, extra_fm: str = "", *,
          created: str = "2026-08-01 09:00 (KST)", updated: str = "2026-08-01 09:00 (KST)") -> str:
    return (
        f'---\nid: "{nid}"\ncreated: "{created}"\nupdated: "{updated}"\n'
        f'author: "agent"\ndrafter: "fable-5"\nsummary: "{summary}"\n'
        f'{extra_fm}---\n\n{body}\n'
    )


def _setup_vault() -> None:
    dom = VAULT.domain
    for rel in ("00_Scope/W1", "00_Scope/W1/SubHub", "00_Scope/W2", f"{dom}/D1",
                "_governance", "_cited/.records", "00_Scope/Workbench/_ledger/case"):
        (ROOT / rel).mkdir(parents=True, exist_ok=True)
    (ROOT / "00_Scope/W1/W1.md").write_text(
        _node("260801-hub1-0001", "W1 주제 허브", "# W1\n\n- [[SubHub]]"), encoding="utf-8")
    (ROOT / "00_Scope/W1/SubHub/SubHub.md").write_text(
        _node("260801-sub1-0006", "하위 군집 허브", "# SubHub\n\n하위 군집 설명"), encoding="utf-8")
    (ROOT / "00_Scope/W2/W2.md").write_text(
        _node("260801-hub2-0002", "W2 주제 허브", "# W2\n\n허브 설명"), encoding="utf-8")
    (ROOT / f"{dom}/D1/D1.md").write_text(
        _node("260801-dom1-0003", "D1 도메인 허브", "# D1\n\n도메인 허브"), encoding="utf-8")
    (ROOT / "_governance/GovRule.md").write_text(
        _node("260801-gov1-0004", "통치 문서", "참고: [[OldNode]]"), encoding="utf-8")
    (ROOT / "_governance/Mechanism.md").write_text(
        _node("260801-mech-0005", "외부 표면 규범",
              "## §6-2 외부 표면\n\n```\noverview search read_node run_validators "
              "create_node update_node rename_node move_nodes move_cluster delete_node record_candidate "
              "cite_round read_cited scope_memory\n```"),
        encoding="utf-8")


def _expect_write_error(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except write.WriteError as e:
        return e
    return None


def test_basic_rename_backlinks_and_updated_rules() -> None:
    old_p = ROOT / "00_Scope/W1/OldNode.md"
    old_p.write_text(
        _node("260801-old1-1001", "원래 요약",
              "자기 참조 [[OldNode#개요]] 와 코드 `[[OldNode]]`\n\n## 개요\n본문 내용",
              updated="2026-08-01 09:00 (KST)"),
        encoding="utf-8")
    # 허브 W1에 수동으로 옛 timestamp로 걸어 updated 불변을 엄밀히 검증한다
    w1_p = ROOT / "00_Scope/W1/W1.md"
    w1_p.write_text(
        _node("260801-hub1-0001", "W1 주제 허브", "# W1\n\n- [[SubHub]]\n- [[OldNode]]\n- [[Sibling]]",
              updated="2026-08-01 09:00 (KST)"),
        encoding="utf-8")
    sib_body = (
        "일반 [[OldNode]], 별칭 [[OldNode|표시]], 절 [[OldNode#개요]], "
        "절별칭 [[OldNode#개요|표시]], 임베드 ![[OldNode]], "
        "경로 [[00_Scope/W1/OldNode]], 확장자경로 [[00_Scope/W1/OldNode.md#개요]], "
        "비매칭 [[OldNode2]], 첨부 ![[00_Scope/W1/OldNode.png]], "
        "텍스트 [[00_Scope/W1/OldNode.txt]], 인라인 `[[OldNode]]`.\n\n"
        "```markdown\n[[OldNode]]\n```\n\n"
        "    [[OldNode]]\n\n"
        "# 관측\n"
        "- 2026-08-01 · `https://example.com/a` — [[OldNode]] 근거 확인"
    )
    sib_p = ROOT / "00_Scope/W1/Sibling.md"
    sib_p.write_text(
        _node("260801-sib1-1002", "참조자 요약", sib_body,
              'derived-from: "[[OldNode]]"\n', updated="2026-08-01 09:00 (KST)"),
        encoding="utf-8")
    # 비노드 파일(_cited/, CASE-*.md)은 건드리지 않아야 한다
    cited_p = ROOT / "_cited/.records/rec.txt"
    cited_p.write_text("## 1\nuser: [[OldNode]] 언급\n", encoding="utf-8")
    case_p = ROOT / "00_Scope/Workbench/_ledger/case/CASE-2026-1.md"
    case_p.write_text(
        "case_no: CASE-2026-1\nstatus: docketed\nparties: []\n"
        "docketed_at: 2026-08-01 09:00 (KST)\nverdict: \"\"\nverdict_at: \"\"\n"
        "applied: false\nschema_version: 1\n\n사건 본문 [[OldNode]]\n",
        encoding="utf-8")
    cited_before = cited_p.read_bytes()
    case_before = case_p.read_bytes()
    gov_before = (ROOT / "_governance/GovRule.md").read_bytes()

    res = node_moves.rename_node(VAULT, "OldNode", "NewNode")
    check("기본 개명 성공", res["ok"] and res["name"] == "NewNode" and res["renamed_from"] == "OldNode", res)
    check("옛 파일 삭제 · 새 파일 존재 · id 유지",
          not old_p.exists() and (ROOT / "00_Scope/W1/NewNode.md").is_file() and res["id"] == "260801-old1-1001")
    check("rewritten_refs에 Sibling·W1 포함, 통치 제외",
          res["rewritten_refs"] == ["Sibling", "W1"], res.get("rewritten_refs"))
    check("unrewritten_refs에 통치 문서 보고",
          any(u["name"] == "GovRule" and u["reason"] == "governance"
              for u in res.get("unrewritten_refs", [])), res.get("unrewritten_refs"))

    new_node = contract.parse(ROOT / "00_Scope/W1/NewNode.md")
    sib_after = contract.parse(sib_p)
    w1_after = contract.parse(w1_p)
    check("개명 당사자 노드의 updated 갱신됨", str(new_node.meta["updated"]) != "2026-08-01 09:00 (KST)", new_node.meta)
    check("역참조 노드(Sibling·W1)의 updated 불변",
          str(sib_after.meta["updated"]) == "2026-08-01 09:00 (KST)"
          and str(w1_after.meta["updated"]) == "2026-08-01 09:00 (KST)",
          (sib_after.meta["updated"], w1_after.meta["updated"]))
    check("당사자 자기링크 갱신 · 인라인 코드 유지",
          "[[NewNode#개요]]" in new_node.body and "`[[OldNode]]`" in new_node.body, new_node.body)
    check("Sibling frontmatter derived-from 갱신", sib_after.meta.get("derived-from") == "[[NewNode]]", sib_after.meta)
    check("Sibling 본문·관측 절 위키링크 변형 갱신 및 비대상 보존",
          all(tok in sib_after.body for tok in (
              "일반 [[NewNode]]", "별칭 [[NewNode|표시]]", "절 [[NewNode#개요]]",
              "절별칭 [[NewNode#개요|표시]]", "임베드 ![[NewNode]]",
              "경로 [[NewNode]]", "확장자경로 [[NewNode#개요]]",
              "`https://example.com/a` — [[NewNode]] 근거 확인",
              "비매칭 [[OldNode2]]", "![[00_Scope/W1/OldNode.png]]", "[[00_Scope/W1/OldNode.txt]]",
              "`[[OldNode]]`", "```markdown\n[[OldNode]]\n```", "\n    [[OldNode]]")),
          sib_after.body)
    check("부모 허브 W1 링크 자동 갱신", "[[NewNode]]" in w1_after.body and "[[OldNode]]" not in w1_after.body)
    check("비노드(_cited, CASE-*.md)와 통치 문서는 바이트 불변",
          cited_p.read_bytes() == cited_before and case_p.read_bytes() == case_before
          and (ROOT / "_governance/GovRule.md").read_bytes() == gov_before)

    noop = node_moves.rename_node(VAULT, "NewNode", "NewNode")
    check("동일 제목 개명은 no_change", noop["ok"] and noop.get("no_change") is True, noop)

    # 점(.) 포함 제목 경로형 치환
    dot_n = write.create_node(VAULT, "v6.2-spec", "점 포함 제목", "본문", "fable-5", space="00_Scope/W1")
    dot_r = write.create_node(VAULT, "DotRef", "점 경로 참조", "경로 [[00_Scope/W1/v6.2-spec]]",
                              "fable-5", space="00_Scope/W1")
    check("점 포함 제목 노드 생성", dot_n["ok"] and dot_r["ok"])
    rn_dot = node_moves.rename_node(VAULT, "v6.2-spec", "v6.3-spec")
    check("점 포함 제목 경로형 링크 치환",
          rn_dot["ok"] and "[[v6.3-spec]]" in contract.parse(ROOT / dot_r["path"]).body)


def test_self_case_only_rename_and_protected_revert() -> None:
    c_n = write.create_node(VAULT, "case-note", "대소문자 시험", "자기 [[case-note]]", "fable-5", space="00_Scope/W1")
    c_r = write.create_node(VAULT, "CaseRef", "대소문자 참조", "참조 [[case-note]] 및 [[00_Scope/W1/case-note]]",
                            "fable-5", space="00_Scope/W1")
    check("대소문자 시험 노드 생성", c_n["ok"] and c_r["ok"])
    approval_acts.protect(VAULT, "00_Scope/W1", reason="case rename")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")

    res = node_moves.rename_node(VAULT, "case-note", "Case-Note")
    entries = set(os.listdir(ROOT / "00_Scope/W1"))
    check("자기 대소문자 개명(2단계 임시 파일 교체) 성공 및 실제 파일명 대소문자 반영",
          res["ok"] and "Case-Note.md" in entries and "case-note.md" not in entries, (res, entries))
    check("대소문자 개명 후 백링크·허브 갱신",
          "[[Case-Note]]" in contract.parse(ROOT / c_r["path"]).body
          and "[[case-note]]" not in contract.parse(ROOT / c_r["path"]).body
          and "[[Case-Note]]" in contract.parse(ROOT / "00_Scope/W1/W1.md").body)
    check("보호영역 affected_protected_regions 보고",
          "00_Scope/W1" in res.get("affected_protected_regions", []), res)
    cs = approvals.changeset(VAULT, "00_Scope/W1")
    check("대소문자 개명이 변경집합 moves에 기록됨",
          any(m["from"] == "00_Scope/W1/case-note.md" and m["to"] == "00_Scope/W1/Case-Note.md"
              for m in (cs or {}).get("moves", [])), cs)

    # 다른 노드와의 대소문자 충돌은 여전히 거부
    check("타 노드와 대소문자 충돌 개명 거부",
          _expect_write_error(node_moves.rename_node, VAULT, "CaseRef", "case-note") is not None)

    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="revert case rename")
    entries_after = set(os.listdir(ROOT / "00_Scope/W1"))
    check("대소문자 개명 반려 시 정확히 case-note.md로 원복 · 중복 id 없음 · clean",
          "case-note.md" in entries_after and "Case-Note.md" not in entries_after
          and "[[case-note]]" in contract.parse(ROOT / c_r["path"]).body
          and not graph.Index(VAULT).dup_ids
          and approvals.state(VAULT, "00_Scope/W1") == "clean", entries_after)
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup case rename")


def test_duplicate_stem_recovery_via_hidden_id() -> None:
    d1 = ROOT / "00_Scope/W1/DupTitle.md"
    d2 = ROOT / "00_Scope/W2/DupTitle.md"
    w1_path_ref = ROOT / "00_Scope/W1/DupPathRef.md"
    w1_plain_ref = ROOT / "00_Scope/W1/DupPlainRef.md"
    w2_ref = ROOT / "00_Scope/W2/DupW2Ref.md"
    w1_hub = ROOT / "00_Scope/W1/W1.md"
    w2_hub = ROOT / "00_Scope/W2/W2.md"
    try:
        d1.write_text(_node("260801-dup1-2001", "중복1", "자기 [[DupTitle]]"), encoding="utf-8")
        d2.write_text(_node("260801-dup2-2002", "중복2", "W2 중복 본문"), encoding="utf-8")
        w1_path_ref.write_text(_node("260801-dpr1-2003", "경로참조", "명시 [[00_Scope/W1/DupTitle]]"), encoding="utf-8")
        w1_plain_ref.write_text(_node("260801-dpl1-2004", "평문참조", "모호 [[DupTitle]]"), encoding="utf-8")
        w2_ref.write_text(_node("260801-dw2r-2005", "W2참조", "W2 [[DupTitle]]"), encoding="utf-8")
        w1_hub.write_text(w1_hub.read_text(encoding="utf-8") + "\n- [[DupTitle]]\n", encoding="utf-8")
        w2_hub.write_text(w2_hub.read_text(encoding="utf-8") + "\n- [[DupTitle]]\n", encoding="utf-8")

        err = _expect_write_error(node_moves.rename_node, VAULT, "DupTitle", "DupW1")
        joined = "\n".join(err.violations) if err else ""
        check("동명 노드 제목 호출 거부 및 각 후보 (경로, id)와 id 안내 포함",
              err is not None and "260801-dup1-2001" in joined and "260801-dup2-2002" in joined
              and "old_title" in joined and "id" in joined, joined)

        res = node_moves.rename_node(VAULT, "260801-dup1-2001", "DupW1")
        check("동명 노드 id로 특정 개명 성공", res["ok"] and res["name"] == "DupW1"
              and res["renamed_from"] == "DupTitle", res)
        check("W1 파일만 개명되고 W2 동명 노드는 그대로 유지",
              (ROOT / "00_Scope/W1/DupW1.md").is_file() and d2.is_file())
        check("명시적 경로 참조와 직속 부모 허브(W1)만 치환",
              "[[DupW1]]" in contract.parse(w1_path_ref).body
              and "[[DupW1]]" in contract.parse(w1_hub).body
              and "[[DupTitle]]" in contract.parse(w2_hub).body
              and "[[DupTitle]]" in contract.parse(w2_ref).body
              and "[[DupTitle]]" in contract.parse(w1_plain_ref).body)
        ambig_names = {u["name"] for u in res.get("unrewritten_refs", [])
                       if u["reason"] == "ambiguous_duplicate_stem"}
        check("남은 모호한 평문 [[DupTitle]] 참조는 unrewritten_refs로 보고",
              {"DupPlainRef", "DupW2Ref", "W2"} <= ambig_names, res.get("unrewritten_refs"))
    finally:
        for p in (d1, d2, ROOT / "00_Scope/W1/DupW1.md", w1_path_ref, w1_plain_ref, w2_ref):
            p.unlink(missing_ok=True)
        w1_hub.write_text(w1_hub.read_text(encoding="utf-8").replace("\n- [[DupW1]]\n", "\n"), encoding="utf-8")
        w2_hub.write_text(w2_hub.read_text(encoding="utf-8").replace("\n- [[DupTitle]]\n", "\n"), encoding="utf-8")


def test_hub_governance_and_title_refusals() -> None:
    err_top = _expect_write_error(node_moves.rename_node, VAULT, "W1", "W1Renamed")
    check("최상위 허브 개명 거부 및 move_cluster/사용자 제안 안내",
          err_top is not None and "move_cluster" in "\n".join(err_top.violations), err_top)
    err_sub = _expect_write_error(node_moves.rename_node, VAULT, "SubHub", "SubHubRenamed")
    check("하위 허브 개명 거부 및 move_cluster 범위 구분 안내",
          err_sub is not None and "move_cluster" in "\n".join(err_sub.violations), err_sub)
    check("통치 노드 개명 거부", _expect_write_error(node_moves.rename_node, VAULT, "GovRule", "GovX") is not None)
    check("부모 폴더명(허브 자리) 개명 거부",
          _expect_write_error(node_moves.rename_node, VAULT, "NewNode", "W1") is not None)
    for bad in ("a/b", "a:b", "a#b", "a]b", "CON", ".dot", "trail ", "x" * 121):
        check(f"금지 제목 거부 ({bad[:10]!r})",
              _expect_write_error(node_moves.rename_node, VAULT, "NewNode", bad) is not None)

    # pin은 폐지됐다(#455) — 남은 pin 기록은 노드·군집 어느 쪽에 걸렸어도 개명을 막지 않는다.
    pin_n = write.create_node(VAULT, "PinNode", "핀 대상", "본문", "fable-5", space="00_Scope/W1")
    pins_before = VAULT.pins.read_bytes() if VAULT.pins.exists() else None
    try:
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": pin_n["id"], "reason": "test"})
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": "00_Scope/W1/", "reason": "test"})
        frozen = VAULT.pins.read_bytes()
        res = node_moves.rename_node(VAULT, "PinNode", "PinNew")
        check("남은 pin 기록은 노드 개명을 막지 않는다",
              res["ok"] and (ROOT / "00_Scope/W1/PinNew.md").is_file(), res)
        back = node_moves.rename_node(VAULT, "PinNew", "PinNode")
        check("되돌리는 개명도 막지 않고, pin 기록에 쓰지 않는다",
              back["ok"] and (ROOT / "00_Scope/W1/PinNode.md").is_file()
              and VAULT.pins.read_bytes() == frozen, back)
    finally:
        if pins_before is None:
            VAULT.pins.unlink(missing_ok=True)
        else:
            VAULT.pins.write_bytes(pins_before)

    # 계약 외 필드 노드 대상 거부 및 백링크 보고
    ext_t = ROOT / "00_Scope/W1/ExtraTarget.md"
    ext_t.write_text(_node("260801-ext1-3001", "외부필드대상", "본문", 'custom: "v"\n'), encoding="utf-8")
    ext_r = ROOT / "00_Scope/W1/ExtraBacklink.md"
    ext_r_txt = _node("260801-ext2-3002", "외부필드백링크", "본문", 'custom: "v"\nderived-from: "[[PinNode]]"\n')
    ext_r.write_text(ext_r_txt, encoding="utf-8")
    try:
        check("계약 외 필드가 있는 대상 노드 개명 거부",
              _expect_write_error(node_moves.rename_node, VAULT, "ExtraTarget", "ExtraTarget2") is not None)
        res = node_moves.rename_node(VAULT, "PinNode", "PinRenamed")
        check("계약 외 필드 백링크는 건드리지 않고 unrewritten_refs 보고",
              res["ok"] and ext_r.read_text(encoding="utf-8") == ext_r_txt
              and any(u["name"] == "ExtraBacklink" and u["reason"] == "extra_fields"
                      for u in res.get("unrewritten_refs", [])), res.get("unrewritten_refs"))
    finally:
        ext_t.unlink(missing_ok=True)
        ext_r.unlink(missing_ok=True)


def test_mcp_surface_compression_aliases_and_cli() -> None:
    errs = validate.surface_lint(VAULT, mcp_server.published_tools)
    check("14도구 표면 린트 통과 및 SCHEMA_BUDGET=8000 유지",
          not errs and validate.SCHEMA_BUDGET == 8000
          and validate._last_surface_cost["total"] <= 8000,
          (errs, validate._last_surface_cost))
    tools = {t["name"]: t for t in mcp_server.published_tools()}
    check("MCP 도구 14개 · rename_node 등록 · update_node에 new_title 없음",
          len(tools) == 14 and "rename_node" in tools
          and "new_title" not in tools["update_node"]["inputSchema"]["properties"])
    rn_props = tools["rename_node"]["inputSchema"]["properties"]
    check("rename_node 스키마에 old_title·new_title만 노출(session·id 비노출)",
          set(rn_props) == {"old_title", "new_title"}, rn_props)
    view_schema = tools["read_node"]["inputSchema"]["properties"]["view"]
    check("단순 스칼라 nullable이 표준 단축형 type:[string,null]으로 압축됨",
          view_schema == {"type": ["string", "null"]}, view_schema)

    # 별칭 및 명시적 null 검증
    rn_model = mcp_server.mcp._tool_manager._tools["rename_node"].fn_metadata.arg_model
    rd_model = mcp_server.mcp._tool_manager._tools["read_node"].fn_metadata.arg_model
    check("read_node 명시적 view=None 수용", rd_model.model_validate({"name": "NewNode", "view": None}).view is None)
    v1 = rn_model.model_validate({"name": "NewNode", "title": "T1", "session": "s1"})
    v2 = rn_model.model_validate({"old_name": "NewNode", "new_name": "T2"})
    check("rename_node 별칭(name/old_name, title/new_name) 및 숨김 session 수용",
          (v1.old_title, v1.new_title, v1.session) == ("NewNode", "T1", "s1")
          and (v2.old_title, v2.new_title) == ("NewNode", "T2"))
    bad_extra = False
    try:
        rn_model.model_validate({"old_title": "NewNode", "new_title": "T3", "foo": "bar"})
    except Exception:
        bad_extra = True
    check("rename_node 미지 인자 거부(extra=forbid)", bad_extra)

    res = mcp_server.rename_node(old_title="NewNode", new_title="McpNode")
    check("MCP rename_node 성공 및 read_node 캐시 즉시 갱신",
          res["ok"] and mcp_server.read_node(name="McpNode").get("name") == "McpNode"
          and "error" in mcp_server.read_node(name="NewNode"), res)

    env = {**os.environ, "PYTHONPATH": str(ENGINE), "OSK_VAULT_ROOT": str(ROOT), "OSK_UPDATE_CHECK": "0"}
    proc = subprocess.run([sys.executable, "-m", "osk.cli", "rename", "McpNode", "CliNode"],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
    cli_out = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else {}
    check("CLI `osk rename` 성공 및 JSON 응답",
          proc.returncode == 0 and cli_out.get("ok") is True and cli_out.get("name") == "CliNode"
          and cli_out.get("renamed_from") == "McpNode", (proc.returncode, proc.stdout, proc.stderr))


def test_rechecks_non_cascade_and_cross_space() -> None:
    base = write.create_node(VAULT, "RcBase", "최상위 근거", "원본 주장", "fable-5", space="00_Scope/W1")
    tgt = write.create_node(VAULT, "RcTarget", "개명 대상", "주장 본문\n\n자기 [[RcTarget]]",
                            "fable-5", space="00_Scope/W1", edges={"derived-from": "RcBase"})
    ch = write.create_node(VAULT, "RcChild", "직접 역참조", "참고 [[RcTarget]]\n\n## 절\n근거 [[RcTarget]]",
                           "fable-5", space="00_Scope/W1", edges={"derived-from": "RcTarget"})
    gr = write.create_node(VAULT, "RcGrand", "하위 노드", "중간에 기댐", "fable-5",
                           space="00_Scope/W1", edges={"derived-from": "RcChild"})
    hd = write.create_node(VAULT, "RcHead", "제목범위 하위", "절에 기댐", "fable-5",
                           space="00_Scope/W1", edges={"derived-from": "[[RcChild#절]]"})
    dom = write.create_node(VAULT, "DomOld", "도메인 근거", "도메인 본문", "fable-5", space=f"{VAULT.domain}/D1")
    sc = write.create_node(VAULT, "ScopeCiter", "도메인 인용", "도메인 [[DomOld]]", "fable-5",
                           space="00_Scope/W1", edges={"derived-from": "DomOld"})
    check("재검토 연쇄 노드 생성", all(x["ok"] for x in (base, tgt, ch, gr, hd, dom, sc)))
    rechecks.ensure_baseline(VAULT)

    seen = {
        tgt["id"]: rechecks.state((ROOT / tgt["path"]).read_bytes()),
        ch["id"]: rechecks.state((ROOT / ch["path"]).read_bytes()),
    }
    r1 = node_moves.rename_node(VAULT, "RcTarget", "RcTarget2", _seen=seen)
    cands1, _ = rechecks.candidates(VAULT)
    hit1 = [x for x in cands1 if x["node"] in ("RcTarget2", "RcChild", "RcGrand", "RcHead")]
    check("개명 뒤 당사자·역참조·하위·제목범위 노드 모두 재검토 후보 0건", r1["ok"] and not hit1, (r1, hit1))
    check("_seen이 당사자·역참조 노드의 기계적 링크 치환을 따라감",
          seen[tgt["id"]] == rechecks.state((ROOT / "00_Scope/W1/RcTarget2.md").read_bytes())
          and seen[ch["id"]] == rechecks.state((ROOT / ch["path"]).read_bytes()))

    r_dom = node_moves.rename_node(VAULT, "DomOld", "DomNew")
    cands2, _ = rechecks.candidates(VAULT)
    check("Domain 개명 시 Scope 역참조 치환 및 거짓 재검토 0건",
          r_dom["ok"] and "ScopeCiter" in r_dom["rewritten_refs"]
          and contract.parse(ROOT / sc["path"]).meta.get("derived-from") == "[[DomNew]]"
          and not [x for x in cands2 if x["node"] == "ScopeCiter"], (r_dom, cands2))


def test_distillation_pending_refusal_carryover_and_crash_resume() -> None:
    src = write.create_node(VAULT, "DistSrc", "증류 출처", "출처 주장 본문", "fable-5", space="00_Scope/W1")
    link_t = write.create_node(VAULT, "DistLink", "링크 대상", "대상 본문", "fable-5", space="00_Scope/W1")
    check("증류 출처·링크 노드 생성", src["ok"] and link_t["ok"])

    # 고아 노드를 증류하되 허브 배선에서 일부러 실패시켜 미완료(pending) 상태 생성
    orphan = ROOT / "00_Scope/W1/PendNode.md"
    orphan.write_text(_node("260801-pnd1-4001", "미완료 대상", "초기 문장"), encoding="utf-8")
    orig_write = nodefile.write_file
    fail_once = {"hit": True}

    def fail_hub(p, data):
        if Path(p).name == "W1.md" and fail_once["hit"]:
            fail_once["hit"] = False
            raise OSError("injected hub fail")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_hub):
        pend = distillation.update_node(
            VAULT, {"key": "k-pend-1", "sources": ["DistSrc"], "hub": "W1"},
            name="PendNode", old_text="초기 문장", new_text="초기 문장\n\n증류 문단 [[DistLink]]")
    check("미완료 증류 상태 조성 성공", pend["ok"] and pend["distillation"]["status"] == "pending", pend)
    err_t = _expect_write_error(node_moves.rename_node, VAULT, "PendNode", "PendRenamed")
    err_s = _expect_write_error(node_moves.rename_node, VAULT, "DistSrc", "DistSrcRenamed")
    check("미완료 증류가 걸린 대상·출처 노드 개명 거부",
          err_t is not None and "k-pend-1" in "\n".join(err_t.violations)
          and err_s is not None and "k-pend-1" in "\n".join(err_s.violations), (err_t, err_s))

    # 증류 완료(resume) 뒤에는 개명 허용 + 완료 영수증 승계
    done = distillation.resume(VAULT, "k-pend-1", name="PendNode")
    check("증류 재개 완료", done["ok"] and done["distillation"]["status"] == "complete", done)
    rn_link = node_moves.rename_node(VAULT, "DistLink", "DistLink2")
    rn_pend = node_moves.rename_node(VAULT, "PendNode", "PendDone")
    rn_src = node_moves.rename_node(VAULT, "DistSrc", "DistSrc2")
    check("증류 완료 후 링크·대상·출처 개명 모두 성공",
          rn_link["ok"] and rn_pend["ok"] and rn_src["ok"], (rn_link, rn_pend, rn_src))
    check("개명 뒤 완료된 증류 영수증 complete 유지",
          distillation.resume(VAULT, "k-pend-1", name="PendDone")["distillation"]["status"] == "complete")

    # 완료 뒤 일반 편집으로 문단이 진전된 과거 영수증은 개명을 막지 않는다
    ed = write.update_node(VAULT, "PendDone", old_text="증류 문단 [[DistLink2]]", new_text="개정된 문단 [[DistLink2]]")
    rn_after_edit = node_moves.rename_node(VAULT, "PendDone", "PendDone2")
    check("이후 일반 편집으로 진전된 과거 증류 저널이 개명을 영구 봉쇄하지 않음",
          ed["ok"] and rn_after_edit["ok"], (ed, rn_after_edit))

    # 중단 복구 저널 1: 파일 교체 직후 역참조 치환 도중 예외 발생 → 재시도로 수렴
    cr = write.create_node(VAULT, "CrashOld", "복구 대상", "본문", "fable-5", space="00_Scope/W1")
    cr_r1 = write.create_node(VAULT, "CrashRef1", "복구 참조1", "링크 [[CrashOld]]", "fable-5", space="00_Scope/W1")
    cr_r2 = write.create_node(VAULT, "CrashRef2", "복구 참조2", "링크 [[CrashOld]]", "fable-5", space="00_Scope/W1")
    check("복구 시험 노드 생성", cr["ok"] and cr_r1["ok"] and cr_r2["ok"])
    crashed = False
    with mock.patch("osk.node_moves._finish_rename_plan", side_effect=RuntimeError("injected mid-rename crash")):
        try:
            node_moves.rename_node(VAULT, "CrashOld", "CrashNew")
        except RuntimeError:
            crashed = True
    check("중단 시뮬레이션: 파일 교체 뒤 저널 잔존",
          crashed and (ROOT / "00_Scope/W1/CrashNew.md").is_file()
          and node_moves._load_rename_journal(VAULT) is not None)
    resumed = node_moves.rename_node(VAULT, "CrashOld", "CrashNew")
    check("중단 뒤 재시도로 역참조 치환 완료 · 저널 정리 · resumed=True",
          resumed["ok"] and resumed.get("resumed") is True
          and {"CrashRef1", "CrashRef2", "W1"} <= set(resumed["rewritten_refs"])
          and "[[CrashNew]]" in contract.parse(ROOT / cr_r1["path"]).body
          and "[[CrashNew]]" in contract.parse(ROOT / cr_r2["path"]).body
          and node_moves._load_rename_journal(VAULT) is None, resumed)


def test_crash_recovery_all_phases() -> None:
    orig_write = nodefile.write_file

    # 1-pre) case-only rename: 저널 저장 직후 첫 파일 교체 전 중단(Windows realpath 대소문자 함정)
    pc = write.create_node(VAULT, "pre-case", "교체전 중단", "자기 [[pre-case]]", "fable-5", space="00_Scope/W1")
    pc_r = write.create_node(VAULT, "PreCaseRef", "교체전 참조", "참조 [[pre-case]]",
                             "fable-5", space="00_Scope/W1")
    check("case-only 교체전 중단 시험 노드 생성", pc["ok"] and pc_r["ok"])
    crashed_pre = False
    with mock.patch("osk.approvals.record_move", side_effect=RuntimeError("injected pre-swap crash")):
        try:
            node_moves.rename_node(VAULT, "pre-case", "Pre-Case")
        except RuntimeError:
            crashed_pre = True
    pre_entries = set(os.listdir(ROOT / "00_Scope/W1"))
    check("case-only 교체전 중단 시 원본 pre-case.md 유지 · 저널 잔존",
          crashed_pre and "pre-case.md" in pre_entries and "Pre-Case.md" not in pre_entries
          and node_moves._load_rename_journal(VAULT) is not None, pre_entries)
    res_pc = node_moves.rename_node(VAULT, "pre-case", "Pre-Case")
    pc_after = set(os.listdir(ROOT / "00_Scope/W1"))
    check("case-only 교체전 중단 뒤 재시도에서 ready 오판 없이 실제 파일명 Pre-Case.md 교체 완료",
          res_pc["ok"] and res_pc.get("resumed") is not True
          and "Pre-Case.md" in pc_after and "pre-case.md" not in pc_after
          and "[[Pre-Case]]" in contract.parse(ROOT / "00_Scope/W1/Pre-Case.md").body
          and "[[Pre-Case]]" in contract.parse(ROOT / pc_r["path"]).body
          and node_moves._load_rename_journal(VAULT) is None, (res_pc, pc_after))

    # 1a) case-only rename: os.replace(path, tmp) 직후 tmp 쓰기에서 중단 → 재시도로 복구
    cc = write.create_node(VAULT, "case-crash", "대소문자 중단", "자기 [[case-crash]]", "fable-5", space="00_Scope/W1")
    cc_r = write.create_node(VAULT, "CaseCrashRef", "대소문자 중단 참조", "참조 [[case-crash]]",
                             "fable-5", space="00_Scope/W1")
    check("case-only 중단 시험 노드 생성", cc["ok"] and cc_r["ok"])
    crashed_case = False

    def fail_on_tmp(p, data):
        if Path(p).name.startswith(".osk-rename-"):
            raise RuntimeError("injected case-only tmp crash")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_on_tmp):
        try:
            node_moves.rename_node(VAULT, "case-crash", "Case-Crash")
        except RuntimeError:
            crashed_case = True
    tmp_name = f".osk-rename-{cc['id']}.tmp"
    w1_entries = set(os.listdir(ROOT / "00_Scope/W1"))
    check("case-only 중단 시 .tmp에 고립 · 저널 잔존",
          crashed_case and tmp_name in w1_entries
          and "case-crash.md" not in w1_entries and "Case-Crash.md" not in w1_entries
          and node_moves._load_rename_journal(VAULT) is not None, w1_entries)
    res_cc = node_moves.rename_node(VAULT, "case-crash", "Case-Crash")
    w1_after = set(os.listdir(ROOT / "00_Scope/W1"))
    check("case-only 중단 뒤 재시도로 Case-Crash.md 복구 · .tmp 제거 · 백링크 치환",
          res_cc["ok"] and res_cc.get("resumed") is True
          and "Case-Crash.md" in w1_after and tmp_name not in w1_after
          and "[[Case-Crash]]" in contract.parse(ROOT / "00_Scope/W1/Case-Crash.md").body
          and "[[Case-Crash]]" in contract.parse(ROOT / cc_r["path"]).body
          and node_moves._load_rename_journal(VAULT) is None, (res_cc, w1_after))

    # 1b) 일반 rename: write_file(dst) 직후 path.unlink() 전 중단(중복 id) → 재시도로 old 삭제·수렴
    dc = write.create_node(VAULT, "DupCrashOld", "중복중단", "본문", "fable-5", space="00_Scope/W1")
    dc_r = write.create_node(VAULT, "DupCrashRef", "중복중단 참조", "참조 [[DupCrashOld]]",
                             "fable-5", space="00_Scope/W1")
    check("pre-unlink 중단 시험 노드 생성", dc["ok"] and dc_r["ok"])
    orig_unlink = Path.unlink
    crashed_unlink = False

    def fail_old_unlink(self, *args, **kwargs):
        if self.name == "DupCrashOld.md":
            raise RuntimeError("injected pre-unlink crash")
        return orig_unlink(self, *args, **kwargs)

    with mock.patch.object(Path, "unlink", fail_old_unlink):
        try:
            node_moves.rename_node(VAULT, "DupCrashOld", "DupCrashNew")
        except RuntimeError:
            crashed_unlink = True
    check("pre-unlink 중단 시 구·신 파일 공존(중복 id) · 저널 잔존",
          crashed_unlink and (ROOT / "00_Scope/W1/DupCrashOld.md").is_file()
          and (ROOT / "00_Scope/W1/DupCrashNew.md").is_file()
          and dc["id"] in graph.Index(VAULT).dup_ids
          and node_moves._load_rename_journal(VAULT) is not None)
    res_dc = node_moves.rename_node(VAULT, "DupCrashOld", "DupCrashNew")
    check("pre-unlink 중단 뒤 재시도로 구 파일 제거 · 중복 id 해소 · 백링크 치환",
          res_dc["ok"] and res_dc.get("resumed") is True
          and not (ROOT / "00_Scope/W1/DupCrashOld.md").exists()
          and (ROOT / "00_Scope/W1/DupCrashNew.md").is_file()
          and not graph.Index(VAULT).dup_ids
          and "[[DupCrashNew]]" in contract.parse(ROOT / dc_r["path"]).body
          and node_moves._load_rename_journal(VAULT) is None, res_dc)

    # 1c) 백링크 일부(MidRef1) 치환 뒤 MidRef2 직전 중단 → 재시도로 target+MidRef1+MidRef2 전부 rechecks·distillation 승계
    mo = write.create_node(VAULT, "MidOld", "부분중단 대상", "자기 [[MidOld]] 본문", "fable-5", space="00_Scope/W1")
    m1 = write.create_node(VAULT, "MidRef1", "부분중단 참조1", "기반 [[MidOld]]", "fable-5",
                           space="00_Scope/W1", edges={"derived-from": "MidOld"})
    m2 = write.create_node(VAULT, "MidRef2", "부분중단 참조2", "기반 [[MidOld]]", "fable-5",
                           space="00_Scope/W1", edges={"derived-from": "MidOld"})
    check("부분 백링크 중단 시험 노드 생성", mo["ok"] and m1["ok"] and m2["ok"])
    md_dist = distillation.update_node(
        VAULT, {"key": "k-mid-crash", "sources": ["MidOld"], "hub": "W1"},
        name="MidRef1", old_text="기반 [[MidOld]]", new_text="기반 [[MidOld]]\n\n증류 근거 [[MidOld]]")
    check("부분 중단용 증류 완료", md_dist["ok"] and md_dist["distillation"]["status"] == "complete", md_dist)
    rechecks.ensure_baseline(VAULT)
    crashed_mid = False

    def fail_on_ref2(p, data):
        if Path(p).name == "MidRef2.md":
            raise RuntimeError("injected mid-backlink crash")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_on_ref2):
        try:
            node_moves.rename_node(VAULT, "MidOld", "MidNew")
        except RuntimeError:
            crashed_mid = True
    check("부분 백링크 중단: MidRef1은 이미 치환 · MidRef2는 미치환 · 저널 잔존",
          crashed_mid and "[[MidNew]]" in contract.parse(ROOT / m1["path"]).body
          and "[[MidOld]]" in contract.parse(ROOT / m2["path"]).body
          and node_moves._load_rename_journal(VAULT) is not None)
    res_mid = node_moves.rename_node(VAULT, "MidOld", "MidNew")
    cands_mid, _ = rechecks.candidates(VAULT)
    mid_hits = [c for c in cands_mid if c["node"] in ("MidNew", "MidRef1", "MidRef2")]
    dist_after = distillation.resume(VAULT, "k-mid-crash", name="MidRef1")
    check("부분 백링크 재개 후 모든 역참조·재검토(0건)·증류 영수증(complete) 승계",
          res_mid["ok"] and res_mid.get("resumed") is True
          and {"MidRef1", "MidRef2", "W1"} <= set(res_mid["rewritten_refs"])
          and "[[MidNew]]" in contract.parse(ROOT / m2["path"]).body
          and not mid_hits and dist_after["distillation"]["status"] == "complete"
          and node_moves._load_rename_journal(VAULT) is None,
          (res_mid, mid_hits, dist_after))


def test_crash_recovery_conflict_preservation() -> None:
    orig_write = nodefile.write_file
    # 2a) case-only .tmp 중단 사이 목적지에 타 노드 생성 → 덮어쓰기 거부 · 저널/임시/신규 파일 모두 보존
    tc = write.create_node(VAULT, "tmp-col", "충돌 시험", "원본 내용", "fable-5", space="00_Scope/W1")
    check("tmp 충돌 시험 노드 생성", tc["ok"])

    def fail_tmp_col(p, data):
        if Path(p).name.startswith(".osk-rename-"):
            raise RuntimeError("injected tmp-col crash")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_tmp_col):
        try:
            node_moves.rename_node(VAULT, "tmp-col", "Tmp-Col")
        except RuntimeError:
            pass
    tmp_p = ROOT / "00_Scope/W1" / f".osk-rename-{tc['id']}.tmp"
    interloper = ROOT / "00_Scope/W1/Tmp-Col.md"
    interloper.write_text(_node("260801-intr-7001", "끼어든 노드", "새로 만든 노드"), encoding="utf-8")
    err_col = _expect_write_error(node_moves.rename_node, VAULT, "tmp-col", "Tmp-Col")
    check("case-only 복구 시 목적지에 생긴 타 노드를 덮어쓰지 않고 저널·임시파일 보존",
          err_col is not None and tmp_p.is_file()
          and "새로 만든 노드" in contract.parse(interloper).body
          and node_moves._load_rename_journal(VAULT) is not None, err_col)
    interloper.unlink()
    rec_tc = node_moves.rename_node(VAULT, "tmp-col", "Tmp-Col")
    check("목적지 충돌 해소 뒤 재시도로 tmp-col → Tmp-Col 복구 완료",
          rec_tc["ok"] and rec_tc.get("resumed") is True
          and not tmp_p.exists() and (ROOT / "00_Scope/W1/Tmp-Col.md").is_file()
          and node_moves._load_rename_journal(VAULT) is None, rec_tc)

    # 2b) 일반 개명 pre-unlink 중단 사이 원본 편집 → 변경된 원본 삭제 거부 · 저널/양쪽 파일 보존
    ec = write.create_node(VAULT, "EditColOld", "편집충돌", "원래 본문", "fable-5", space="00_Scope/W1")
    check("pre-unlink 편집충돌 시험 노드 생성", ec["ok"])
    orig_unlink = Path.unlink

    def fail_ec_unlink(self, *args, **kwargs):
        if self.name == "EditColOld.md":
            raise RuntimeError("injected ec unlink crash")
        return orig_unlink(self, *args, **kwargs)

    with mock.patch.object(Path, "unlink", fail_ec_unlink):
        try:
            node_moves.rename_node(VAULT, "EditColOld", "EditColNew")
        except RuntimeError:
            pass
    old_ec = ROOT / "00_Scope/W1/EditColOld.md"
    new_ec = ROOT / "00_Scope/W1/EditColNew.md"
    old_ec.write_text(old_ec.read_text(encoding="utf-8") + "\n사용자가 추가한 문장\n", encoding="utf-8")
    err_ec = _expect_write_error(node_moves.rename_node, VAULT, "EditColOld", "EditColNew")
    check("pre-unlink 복구 시 중단 사이 편집된 원본 삭제 거부 · 저널/양쪽 파일 보존",
          err_ec is not None and old_ec.is_file() and new_ec.is_file()
          and "사용자가 추가한 문장" in old_ec.read_text(encoding="utf-8")
          and node_moves._load_rename_journal(VAULT) is not None, err_ec)
    # 후속 테스트용 정리(중복 id 및 저널 제거)
    new_ec.unlink()
    node_moves._clear_rename_journal(VAULT)


def test_backlink_pending_distillation_refusal() -> None:
    orig_write = nodefile.write_file
    bl_t = write.create_node(VAULT, "BlTarget", "역참조 증류 대상", "대상 본문", "fable-5", space="00_Scope/W1")
    bl_s = write.create_node(VAULT, "BlSrc", "역참조 증류 출처", "출처 본문", "fable-5", space="00_Scope/W1")
    bl_b1 = write.create_node(VAULT, "BlBacklink1", "역참조 노드1", "초기 [[BlTarget]]",
                              "fable-5", space="00_Scope/W1")
    check("역참조 미완료 증류 시험 노드 생성", bl_t["ok"] and bl_s["ok"] and bl_b1["ok"])

    # 2a) 백링크 노드(BlBacklink1)에 대상 쓰기 실패로 미완료 증류가 걸려 있을 때 BlTarget 개명 거부
    fail_b1 = {"hit": True}

    def fail_bl_target_write(p, data):
        if Path(p).name == "BlBacklink1.md" and fail_b1["hit"]:
            fail_b1["hit"] = False
            raise OSError("injected backlink target write fail")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_bl_target_write):
        pend_w = distillation.update_node(
            VAULT, {"key": "k-bl-write", "sources": ["BlSrc"], "hub": "W1"},
            name="BlBacklink1", old_text="초기 [[BlTarget]]", new_text="초기 [[BlTarget]]\n\n증류1")
    check("백링크 대상 쓰기 실패 증류(pending) 조성",
          pend_w.get("ok") is False and pend_w["distillation"]["status"] == "pending", pend_w)
    refuse_w = _expect_write_error(node_moves.rename_node, VAULT, "BlTarget", "BlTarget2")
    check("백링크 미완료 증류(target write pending) 시 BlTarget 개명 거부 · 디스크 무변",
          refuse_w is not None and "k-bl-write" in "\n".join(refuse_w.violations)
          and (ROOT / "00_Scope/W1/BlTarget.md").is_file()
          and not (ROOT / "00_Scope/W1/BlTarget2.md").exists(), refuse_w)

    done_w = distillation.update_node(
        VAULT, {"key": "k-bl-write", "sources": ["BlSrc"], "hub": "W1"},
        name="BlBacklink1", old_text="초기 [[BlTarget]]", new_text="초기 [[BlTarget]]\n\n증류1")
    check("백링크 증류 재시도 완료", done_w["ok"] and done_w["distillation"]["status"] == "complete", done_w)

    # 2b) 다른 백링크 노드(BlBacklink2)에 허브 배선 미완료 증류가 걸려 있을 때도 BlTarget 개명 거부
    bl_b2 = ROOT / "00_Scope/W1/BlBacklink2.md"
    bl_b2.write_text(_node("260801-blb2-5002", "역참조 고아", "고아 [[BlTarget]]"), encoding="utf-8")
    fail_hub = {"hit": True}

    def fail_bl_hub_write(p, data):
        if Path(p).name == "W1.md" and fail_hub["hit"]:
            fail_hub["hit"] = False
            raise OSError("injected hub fail for bl2")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_bl_hub_write):
        pend_h = distillation.update_node(
            VAULT, {"key": "k-bl-hub", "sources": ["BlSrc"], "hub": "W1"},
            name="BlBacklink2", old_text="고아 [[BlTarget]]", new_text="고아 [[BlTarget]]\n\n증류2")
    check("백링크 허브 미완료 증류 조성", pend_h["ok"] and pend_h["distillation"]["status"] == "pending", pend_h)
    refuse_h = _expect_write_error(node_moves.rename_node, VAULT, "BlTarget", "BlTarget2")
    check("백링크 미완료 증류(hub wiring pending) 시 BlTarget 개명 거부",
          refuse_h is not None and "k-bl-hub" in "\n".join(refuse_h.violations)
          and (ROOT / "00_Scope/W1/BlTarget.md").is_file(), refuse_h)

    done_h = distillation.resume(VAULT, "k-bl-hub", name="BlBacklink2")
    rn_ok = node_moves.rename_node(VAULT, "BlTarget", "BlTarget2")
    check("백링크 증류 완료 뒤 BlTarget 개명 성공 · 두 영수증 모두 complete 유지",
          done_h["distillation"]["status"] == "complete" and rn_ok["ok"]
          and {"BlBacklink1", "BlBacklink2"} <= set(rn_ok["rewritten_refs"])
          and distillation.resume(VAULT, "k-bl-write", name="BlBacklink1")["distillation"]["status"] == "complete"
          and distillation.resume(VAULT, "k-bl-hub", name="BlBacklink2")["distillation"]["status"] == "complete",
          rn_ok)


def test_protected_region_revert_cross_region_and_distillation() -> None:
    dom_dir = f"{VAULT.domain}/D1"
    rd = write.create_node(VAULT, "RevDomOld", "반려 도메인", "자기 [[RevDomOld]] 본문",
                           "fable-5", space=dom_dir)
    rc = write.create_node(VAULT, "RevScopeCiter", "교차 반려 인용", "도메인 [[RevDomOld]]",
                           "fable-5", space="00_Scope/W1", edges={"derived-from": "RevDomOld"})
    rc_p = ROOT / rc["path"]
    check("교차 반려 시험 노드 생성", rd["ok"] and rc["ok"])
    cross_dist = distillation.update_node(
        VAULT, {"key": "k-rev-cross", "sources": ["RevDomOld"], "hub": "W1"},
        name="RevScopeCiter", old_text="도메인 [[RevDomOld]]",
        new_text="도메인 [[RevDomOld]]\n\n교차 증류 [[RevDomOld]]")
    check("교차 반려용 증류 완료", cross_dist["ok"] and cross_dist["distillation"]["status"] == "complete", cross_dist)
    updated_before = str(contract.parse(rc_p).meta["updated"])

    approval_acts.protect(VAULT, dom_dir, reason="cross-region rename revert")
    base = approvals.approved_hash(VAULT, dom_dir)
    rn = node_moves.rename_node(VAULT, "RevDomOld", "RevDomNew")
    check("보호 도메인 개명 시 비보호 Scope 역참조 치환 · 증류 승계",
          rn["ok"] and "RevScopeCiter" in rn["rewritten_refs"]
          and "[[RevDomNew]]" in contract.parse(rc_p).body
          and distillation.resume(VAULT, "k-rev-cross", name="RevScopeCiter")["distillation"]["status"] == "complete",
          rn)
    work = region_tree.working_tree_hash(VAULT, dom_dir)
    approval_acts.revert(VAULT, dom_dir, base, work, reason="revert cross-region rename")
    rc_after = contract.parse(rc_p)
    cands_rev, _ = rechecks.candidates(VAULT)
    rev_hits = [c for c in cands_rev if c["node"] in ("RevDomOld", "RevScopeCiter")]
    cross_after = distillation.resume(VAULT, "k-rev-cross", name="RevScopeCiter")
    check("보호 도메인 반려 후 영역 밖 역참조 원복 · updated 불변 · dangling 0 · 재검토 0 · 증류 영수증 complete 복원",
          (ROOT / dom_dir / "RevDomOld.md").is_file()
          and not (ROOT / dom_dir / "RevDomNew.md").exists()
          and "[[RevDomOld]]" in rc_after.body and "[[RevDomNew]]" not in rc_after.body
          and rc_after.meta.get("derived-from") == "[[RevDomOld]]"
          and str(rc_after.meta["updated"]) == updated_before
          and not rev_hits and cross_after["distillation"]["status"] == "complete",
          (rc_after.meta, rc_after.body, rev_hits, cross_after))
    approval_acts.unprotect(VAULT, dom_dir, reason="cleanup cross-region rename revert")

    # 시나리오 B: 비보호 Domain 개명이 보호 Scope 역참조를 건드리면 계획 단계에서 거부
    # 서로 다른 보호영역(보호 D1 + 보호 W1) 사이 교차 개명도 계획 단계에서 거부
    approval_acts.protect(VAULT, "00_Scope/W1", reason="scenario B boundary")
    err_b1 = _expect_write_error(node_moves.rename_node, VAULT, "RevDomOld", "RevDomBlocked")
    check("비보호 대상 → 보호 역참조(시나리오 B) 개명 사전 거부 · 디스크 무변",
          err_b1 is not None and "00_Scope/W1" in "\n".join(err_b1.violations)
          and (ROOT / dom_dir / "RevDomOld.md").is_file()
          and not (ROOT / dom_dir / "RevDomBlocked.md").exists(), err_b1)
    approval_acts.protect(VAULT, dom_dir, reason="separate protected regions")
    err_b2 = _expect_write_error(node_moves.rename_node, VAULT, "RevDomOld", "RevDomBlocked")
    check("별개 보호영역(D1 vs W1) 교차 역참조 개명 사전 거부",
          err_b2 is not None and "00_Scope/W1" in "\n".join(err_b2.violations), err_b2)
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup scenario B")

    # 영역 밖 역참조 역치환 중 파일 잠금(OSError) 발생 시 fail-closed(반려 미기록 · 재시도 성공)
    base2 = approvals.approved_hash(VAULT, dom_dir)
    rn2 = node_moves.rename_node(VAULT, "RevDomOld", "RevDomLock")
    work2 = region_tree.working_tree_hash(VAULT, dom_dir)
    orig_write = nodefile.write_file

    def fail_outside_lock(p, data):
        if Path(p).name == "RevScopeCiter.md":
            raise OSError("simulated file lock")
        return orig_write(p, data)

    lock_raised = False
    with mock.patch("osk.nodefile.write_file", side_effect=fail_outside_lock):
        try:
            approval_acts.revert(VAULT, dom_dir, base2, work2, reason="locked revert")
        except ValueError:
            lock_raised = True
    check("영역 밖 역치환 쓰기 실패 시 fail-closed: 반려 미기록 · 영역 pending 유지 · 작업본 무변",
          rn2["ok"] and lock_raised and approvals.state(VAULT, dom_dir) == "pending"
          and region_tree.working_tree_hash(VAULT, dom_dir) == work2
          and (ROOT / dom_dir / "RevDomLock.md").is_file()
          and "[[RevDomLock]]" in contract.parse(rc_p).body)
    approval_acts.revert(VAULT, dom_dir, base2, work2, reason="retry after lock cleared")
    check("잠금 해소 뒤 동일 반려 재시도 성공 · 영역 clean · 영역 밖 역참조 원복",
          approvals.state(VAULT, dom_dir) == "clean"
          and (ROOT / dom_dir / "RevDomOld.md").is_file()
          and "[[RevDomOld]]" in contract.parse(rc_p).body
          and "[[RevDomLock]]" not in contract.parse(rc_p).body)

    # _unmove_replace 성공 뒤 _apply_tree에서 OSError 발생 → 외부 역참조 오롤백 방지 및 반려 재시도 수렴
    base3 = approvals.approved_hash(VAULT, dom_dir)
    rn3 = node_moves.rename_node(VAULT, "RevDomOld", "RevDomApplyFail")
    work3 = region_tree.working_tree_hash(VAULT, dom_dir)
    orig_atomic = approval_acts.atomic_write

    def fail_apply_tree(p, data):
        if Path(p).name == "RevDomOld.md":
            raise OSError("injected apply_tree write fail")
        return orig_atomic(p, data)

    apply_failed = False
    with mock.patch("osk.approval_acts.atomic_write", side_effect=fail_apply_tree):
        try:
            approval_acts.revert(VAULT, dom_dir, base3, work3, reason="apply_tree crash")
        except OSError:
            apply_failed = True
    check("_unmove_replace 뒤 _apply_tree OSError 시 외부 역참조를 되돌리지 않고 pending·저널 유지",
          rn3["ok"] and apply_failed and approvals.state(VAULT, dom_dir) == "pending"
          and (ROOT / dom_dir / "RevDomOld.md").is_file()
          and not (ROOT / dom_dir / "RevDomApplyFail.md").exists()
          and "[[RevDomOld]]" in contract.parse(rc_p).body
          and "[[RevDomApplyFail]]" not in contract.parse(rc_p).body
          and approval_acts._load_revert_journal(VAULT, dom_dir, base3) is not None)
    work3_retry = region_tree.working_tree_hash(VAULT, dom_dir)
    approval_acts.revert(VAULT, dom_dir, base3, work3_retry, reason="retry after apply_tree fail")
    rc_after3 = contract.parse(rc_p)
    cands_rev3, _ = rechecks.candidates(VAULT)
    rev3_hits = [c for c in cands_rev3 if c["node"] in ("RevDomOld", "RevScopeCiter")]
    cross_after3 = distillation.resume(VAULT, "k-rev-cross", name="RevScopeCiter")
    check("_apply_tree 실패 뒤 반려 재시도 수렴 · clean · 외부 역참조·재검토(0건)·증류(complete)·저널 정리",
          approvals.state(VAULT, dom_dir) == "clean"
          and (ROOT / dom_dir / "RevDomOld.md").is_file()
          and "[[RevDomOld]]" in contract.parse(ROOT / dom_dir / "RevDomOld.md").body
          and "[[RevDomOld]]" in rc_after3.body and "[[RevDomApplyFail]]" not in rc_after3.body
          and rc_after3.meta.get("derived-from") == "[[RevDomOld]]"
          and not rev3_hits and cross_after3["distillation"]["status"] == "complete"
          and approval_acts._load_revert_journal(VAULT, dom_dir, base3) is None,
          (rc_after3.meta, rc_after3.body, rev3_hits, cross_after3))
    approval_acts.unprotect(VAULT, dom_dir, reason="cleanup lock revert")


def test_protected_region_multi_hop_revert() -> None:
    mh = write.create_node(VAULT, "HopA", "다단 개명", "초기 본문", "fable-5", space="00_Scope/W1")
    check("HopA 생성", mh["ok"])
    hop_dist = distillation.update_node(
        VAULT, {"key": "k-hop-dist", "sources": ["RcBase"], "hub": "W1"},
        name="HopA", old_text="초기 본문", new_text="초기 본문\n\n다단 증류 문단")
    check("다단 개명용 증류 완료", hop_dist["ok"] and hop_dist["distillation"]["status"] == "complete", hop_dist)
    approval_acts.protect(VAULT, "00_Scope/W1", reason="multi-hop")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")
    check("HopA -> HopB", node_moves.rename_node(VAULT, "HopA", "HopB")["ok"])
    check("HopB -> HopC", node_moves.rename_node(VAULT, "HopB", "HopC")["ok"])
    check("다단 개명 뒤 증류 영수증 complete 유지",
          distillation.resume(VAULT, "k-hop-dist", name="HopC")["distillation"]["status"] == "complete")
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="revert multi-hop")
    hop_after = distillation.resume(VAULT, "k-hop-dist", name="HopA")
    check("다단 개명 반려 후 HopA 복원 · HopB/HopC 부재 · 중복 id 없음 · 증류 영수증 complete 복원",
          (ROOT / "00_Scope/W1/HopA.md").is_file()
          and not (ROOT / "00_Scope/W1/HopB.md").exists()
          and not (ROOT / "00_Scope/W1/HopC.md").exists()
          and not graph.Index(VAULT).dup_ids
          and hop_after["distillation"]["status"] == "complete", hop_after)
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup multi-hop")


def test_partial_out_of_order_cross_region_revert_preserves_distillation() -> None:
    """PR #453 5차 리뷰: 서로 다른 보호영역의 두 노드(A·B)를 같은 증류 문단에서 참조한 뒤
    A→A2, B→B2 순차 개명 후 먼저 수행한 A 보호영역만 부분 반려해도 증류 영수증이 complete를 유지한다."""
    dom_a = f"{VAULT.domain}/D1/PartDomA"
    dom_b = f"{VAULT.domain}/D1/PartDomB"
    (ROOT / dom_a).mkdir(parents=True, exist_ok=True)
    (ROOT / dom_b).mkdir(parents=True, exist_ok=True)
    (ROOT / dom_a / "PartDomA.md").write_text(
        _node("260801-pda0-0001", "부분반려 도메인A", "# PartDomA\n\n- [[PartA]]"), encoding="utf-8")
    (ROOT / dom_b / "PartDomB.md").write_text(
        _node("260801-pdb0-0001", "부분반려 도메인B", "# PartDomB\n\n- [[PartB]]"), encoding="utf-8")
    pa = write.create_node(VAULT, "PartA", "부분반려 원천A", "원천 A 근거.", "fable-5", space=dom_a)
    pb = write.create_node(VAULT, "PartB", "부분반려 원천B", "원천 B 근거.", "fable-5", space=dom_b)
    write.update_node(VAULT, "D1", old_text="도메인 허브",
                      new_text="도메인 허브\n\n- [[PartDomA]]\n- [[PartDomB]]")
    pt = write.create_node(VAULT, "PartTarget", "부분반려 증류 대상", "초기 문단.", "fable-5", space="00_Scope/W1")
    pc = write.create_node(VAULT, "PartConsumer", "부분반려 하류 대상", "하류 초기.", "fable-5", space="00_Scope/W1")
    check("PartA·PartB·PartTarget·PartConsumer 생성", pa["ok"] and pb["ok"] and pt["ok"] and pc["ok"])
    d_ab = distillation.update_node(
        VAULT, {"key": "k-part-ab", "sources": ["PartA", "PartB"], "hub": "W1"},
        name="PartTarget", old_text="초기 문단.",
        new_text="초기 문단.\n\n통합 결론: [[PartA]]와 [[PartB]]를 함께 적용한다.")
    d_down = distillation.update_node(
        VAULT, {"key": "k-part-downstream", "sources": ["PartTarget"], "hub": "W1"},
        name="PartConsumer", old_text="하류 초기.",
        new_text="하류 초기.\n\n하류 요약은 [[PartTarget]]에 근거한다.")
    check("두 원천 증류 및 하류 증류 완료",
          d_ab["ok"] and d_ab["distillation"]["status"] == "complete"
          and d_down["ok"] and d_down["distillation"]["status"] == "complete", (d_ab, d_down))
    approval_acts.protect(VAULT, dom_a, reason="PartDomA 보호")
    approval_acts.protect(VAULT, dom_b, reason="PartDomB 보호")
    base_a = approvals.approved_hash(VAULT, dom_a)
    base_b = approvals.approved_hash(VAULT, dom_b)

    check("PartA -> PartA2", node_moves.rename_node(VAULT, "PartA", "PartA2")["ok"])
    check("PartB -> PartB2", node_moves.rename_node(VAULT, "PartB", "PartB2")["ok"])
    check("순차 개명 뒤 PartTarget 본문 [[PartA2]]·[[PartB2]] 및 양쪽 영수증 complete",
          "[[PartA2]]와 [[PartB2]]" in contract.parse(ROOT / "00_Scope/W1/PartTarget.md").body
          and distillation.resume(VAULT, "k-part-ab", name="PartTarget")["distillation"]["status"] == "complete"
          and distillation.resume(VAULT, "k-part-downstream", name="PartConsumer")["distillation"]["status"] == "complete")

    # 먼저 수행한 A 보호영역만 부분 반려 → 디스크 문단은 과거 어느 스냅숏에도 없는 `[[PartA]]와 [[PartB2]]`
    work_a = region_tree.working_tree_hash(VAULT, dom_a)
    approval_acts.revert(VAULT, dom_a, base_a, work_a, reason="PartDomA만 부분 반려")
    body_mid = contract.parse(ROOT / "00_Scope/W1/PartTarget.md").body
    res_mid_ab = distillation.resume(VAULT, "k-part-ab", name="PartTarget")
    res_mid_down = distillation.resume(VAULT, "k-part-downstream", name="PartConsumer")
    check("A만 부분 반려 후 과거 스냅숏에 없던 [[PartA]]·[[PartB2]] 조합에서도 증류·하류 영수증 모두 complete 유지",
          "[[PartA]]와 [[PartB2]]" in body_mid
          and res_mid_ab["distillation"]["status"] == "complete"
          and res_mid_down["distillation"]["status"] == "complete",
          (body_mid, res_mid_ab, res_mid_down))

    # 이어서 B 보호영역까지 반려해도 양쪽 영수증 모두 complete 유지
    work_b = region_tree.working_tree_hash(VAULT, dom_b)
    approval_acts.revert(VAULT, dom_b, base_b, work_b, reason="PartDomB 마저 반려")
    body_end = contract.parse(ROOT / "00_Scope/W1/PartTarget.md").body
    res_end_ab = distillation.resume(VAULT, "k-part-ab", name="PartTarget")
    res_end_down = distillation.resume(VAULT, "k-part-downstream", name="PartConsumer")
    check("B까지 반려 후 원상 [[PartA]]·[[PartB]]에서도 증류·하류 영수증 모두 complete 유지",
          "[[PartA]]와 [[PartB]]" in body_end
          and res_end_ab["distillation"]["status"] == "complete"
          and res_end_down["distillation"]["status"] == "complete",
          (body_end, res_end_ab, res_end_down))
    approval_acts.unprotect(VAULT, dom_a, reason="cleanup PartDomA")
    approval_acts.unprotect(VAULT, dom_b, reason="cleanup PartDomB")



def test_unicode_note_names() -> None:
    """Git으로 파일명만 조합되거나 옛 분해형 파일이 남아도 같은 노드를 찾는다."""
    def nfd(title):
        return unicodedata.normalize("NFD", title)

    with tempfile.TemporaryDirectory() as d:
        vault = Vault.open(d)
        validate.make_mini_vault(vault, vault.root)
        scope = vault.root / "00_Scope/W1"
        domain = vault.root / vault.domain / "D1"
        domain.mkdir()
        title, new = "Leaf 한글노트", "Leaf 다른제목"
        body = f"원문 {nfd('보존')}"
        result = write.create_node(vault, nfd(title), "요약", body, "fable-5", space="00_Scope/W1")
        path = vault.root / result["path"]
        idx = graph.Index(vault)
        check("분해형 생성은 조합형 파일명·원문 보존",
              result["name"] == path.stem == title and body in contract.parse(path).body, result)
        check("조합 차이는 허용, 대소문자는 별개",
              idx.locate(nfd(title))[0] == path and idx.resolve(title.lower()) == ("dangling",))
        duplicate = _expect_write_error(write.create_node, vault, title, "중복", body, "fable-5", space="00_Scope/W1")
        check("기존 파일에 대한 중복 제목 거부", duplicate is not None)

        # 보호된 영역의 링크는 일부 음절만 분해돼 있어도 사전 검사에 포함돼야 한다.
        mixed = title[:-2] + nfd(title[-2:])
        ref = domain / "Ref.md"
        original = _node("260801-zzzz-f301", "역참조", f"[[{mixed}#절|표시]] 및 `[[{nfd(title)}]]`")
        ref.write_text(original, encoding="utf-8")
        refused = _expect_write_error(node_moves.delete_node, vault, nfd(title), result["new_hash"])
        check("혼합형 역참조가 있는 삭제도 사전 거부",
              refused is not None and "Ref" in " ".join(refused.violations) and path.is_file(), refused)
        region = domain.relative_to(vault.root).as_posix()
        approval_acts.protect(vault, region, reason="unicode backlink")
        blocked = _expect_write_error(node_moves.rename_node, vault, nfd(title), nfd(new))
        check("혼합형 역참조도 보호 경계 준수",
              blocked is not None and region in " ".join(blocked.violations)
              and path.exists() and ref.read_text(encoding="utf-8") == original, blocked)
        approval_acts.unprotect(vault, region, reason="cleanup")
        renamed = node_moves.rename_node(vault, nfd(title), nfd(new))
        check("분해형 개명은 새 조합형 파일명·혼합형 역참조 치환·코드 보존",
              renamed["name"] == new and (scope / f"{new}.md").is_file()
              and f"[[{new}#절|표시]] 및 `[[{nfd(title)}]]`" in contract.parse(ref).body, renamed)

        # 기존 파일명은 수정 때 그대로 두며, 다른 폴더에 동명이 생기면 id로만 구별한다.
        legacy = nfd("이전 한글")
        composed = "이전 한글"
        old = scope / f"{legacy}.md"
        nid = "260801-zzzz-f302"
        old.write_text(_node(nid, "이전", body), encoding="utf-8")
        edited = write.update_node(vault, composed, old_text="원문", new_text="수정")
        check("조합형 이름으로 분해형 파일 수정·그 외 내용 보존",
              edited["name"] == legacy and body.replace("원문", "수정") in contract.parse(old).body, edited)
        check("동일한 논리 제목으로 개명은 옛 파일명 보존",
              node_moves.rename_node(vault, composed, legacy).get("no_change"))
        with mock.patch.object(mcp_server, "_vault", return_value=vault), \
                mock.patch.object(mcp_server, "_idx", return_value=graph.Index(vault)):
            read = mcp_server.read_node(composed)
            check("MCP도 옛 파일을 조합형 제목으로 읽음", read.get("id") == nid and read.get("name") == legacy, read)
        other = domain / f"{composed}.md"
        other.write_text(_node("260801-zzzz-f303", "다른 파일", "다른 원문"), encoding="utf-8")
        idx = graph.Index(vault)
        check("양방향 모호성·중복 검출·id 식별",
              idx.resolve(composed) == idx.resolve(legacy) == ("ambiguous",)
              and len(idx.dup_stems.get(composed, [])) == 2 and idx.locate(nid)[0] == old)
        error = _expect_write_error(write.update_node, vault, legacy, old_text="수정", new_text="실수")
        check("정확한 철자라도 모호한 수정 거부", error is not None and "실수" not in contract.parse(old).body)
        recovered = node_moves.rename_node(vault, nid, nfd("복구 완료"))
        check("모호한 이름도 ID로 개명 복구", recovered["name"] == "복구 완료"
              and graph.Index(vault).locate(legacy)[0] == other, recovered)


def test_unicode_path_disambiguation() -> None:
    """경로형 링크는 다른 군집의 동명 노드와 구별하고 같은 폴더의 중복 별칭은 추측하지 않는다."""
    with tempfile.TemporaryDirectory() as d:
        vault = Vault.open(d)
        validate.make_mini_vault(vault, vault.root)
        work = vault.root / vault.scope / "W1"
        title = "낙엽기록"
        nfd = unicodedata.normalize("NFD", title)
        mixed = title[:2] + unicodedata.normalize("NFD", title[2:])
        target = work / f"{nfd}.md"
        nid = "260801-path-1101"
        target.write_text(_node(nid, "노트", "내용"), encoding="utf-8")
        hub = work / "W1.md"

        def unreachable(link):
            hub.write_text(_node("260801-path-1102", "허브", f"[[{link}]]"), encoding="utf-8")
            return validate.cluster_overview_report(vault, graph.Index(vault))["00_Scope/W1"]["unreachable"]

        check("없는 폴더의 경로는 도달 불가", unreachable(f"00_Scope/Missing/{title}") == 1)
        other = work.parent / "W2" / f"{title}.md"
        other.parent.mkdir()
        other.write_text(_node("260801-path-1103", "동명 노트", "내용"), encoding="utf-8")
        check("다른 군집의 실존 동명 경로도 도달 불가", unreachable(f"00_Scope/W2/{nfd}") == 1)
        check("다른 군집과 동명이어도 유일한 경로로 도달", unreachable(f"00_Scope/W1/{title}") == 0)

        # APFS에는 양쪽 이름이 공존하지 못하므로 두 파일을 열거하는 디렉터리를 모사한다.
        lines = "".join(f"- [[00_Scope/W1/{s}]]\n" for s in (nfd, title, mixed))
        paths = {nfd: (target, target.relative_to(vault.root).as_posix())}
        with mock.patch.object(os, "listdir", return_value=[target.name, other.name]):
            kept, _ = hub_wiring.strip_bare_hub_lines(lines, vault, {nfd}, paths)
        check("동일 폴더의 다른 정확한 경로와 모호한 별칭은 남김",
              kept == "".join(lines.splitlines(keepends=True)[1:]), kept)
        ref = work / "Ref.md"
        rest = f"[[{title}]] [[00_Scope/W2/{nfd}]]"
        ref.write_text(_node("260801-path-1104", "참조자", f"[[00_Scope/W1/{title}.md#절|표시]] {rest}"),
                       encoding="utf-8")
        node_moves.rename_node(vault, nid, "바뀐이름")
        check("id 개명은 유일한 경로만 치환하고 모호한 이름과 다른 군집 경로는 보존",
              f"[[바뀐이름#절|표시]] {rest}" in contract.parse(ref).body, contract.parse(ref).body)


def main() -> int:
    _setup_vault()
    for fn in (test_unicode_note_names,
               test_unicode_path_disambiguation,
               test_basic_rename_backlinks_and_updated_rules,
               test_self_case_only_rename_and_protected_revert,
               test_duplicate_stem_recovery_via_hidden_id,
               test_hub_governance_and_title_refusals,
               test_mcp_surface_compression_aliases_and_cli,
               test_rechecks_non_cascade_and_cross_space,
               test_distillation_pending_refusal_carryover_and_crash_resume,
               test_crash_recovery_all_phases,
               test_crash_recovery_conflict_preservation,
               test_backlink_pending_distillation_refusal,
               test_protected_region_revert_cross_region_and_distillation,
               test_protected_region_multi_hop_revert,
               test_partial_out_of_order_cross_region_revert_preserves_distillation):
        fn()
    rep = validate.run(VAULT, mcp_server.published_tools)
    check("전체 시나리오 뒤 검증기 PASS", rep["verdict"] == "PASS", rep.get("fail"))
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for item in FAIL:
        print("FAIL:", item)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
