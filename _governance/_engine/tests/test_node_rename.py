"""노드 개명(Issue #442, 안 B: 별도 MCP 도구 `rename_node` + CLI `osk rename`) 격리 시험 수트.

- 단독 개명, 역참조(본문·별칭·절·임베드·경로형·점 포함 제목·`# 관측`·frontmatter) 자동 치환
- 코드 펜스·인라인 코드·비마크다운 첨부·비노드(`_cited/`, `CASE-*.md`)·통치 문서 보호
- `updated` 규칙(당사자 갱신, 역참조 노드 불변) 및 `rechecks.jsonl` 비전파(`이어받음`)
- 자기 대소문자 개명 2단계 임시 파일 교체 및 보호영역 반려 복원
- 동명 노드 복구용 숨김 `id` 안내·해석 및 모호한 평문 `[[옛 제목]]` 보존
- 허브(최상위·하위 `move_cluster` 안내)·통치·pin·계약외필드·금지 제목 거부
- 미완료 `distillation` 거부, 완료 영수증 승계, 중단 복구 저널 재시도 수렴
- MCP 표준 nullable 압축(`SCHEMA_BUDGET = 8000` 내 13도구), 인자 별칭·숨김 `session`, CLI `osk rename`
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory(prefix="osk-rename-b-test-")
ROOT = Path(_TMP.name) / "vault"
os.environ["OSK_VAULT_ROOT"] = str(ROOT)
os.environ["OSK_UPDATE_CHECK"] = "0"
sys.path.insert(0, str(ENGINE))

from osk import (approval_acts, approvals, contract, core, distillation, graph, node_moves, nodefile,  # noqa: E402
                 rechecks, region_tree, validate, write)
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
              "create_node update_node rename_node move_nodes move_cluster record_candidate "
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
        "- 2026-08-01 · `https://example.com/a` · 지지 — [[OldNode]] 근거 확인"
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
              "지지 — [[NewNode]] 근거 확인",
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


def test_hub_governance_pin_and_title_refusals() -> None:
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

    pin_n = write.create_node(VAULT, "PinNode", "핀 대상", "본문", "fable-5", space="00_Scope/W1")
    pins_before = VAULT.pins.read_bytes() if VAULT.pins.exists() else None
    try:
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": pin_n["id"], "reason": "test"})
        check("pin된 노드 개명 거부",
              _expect_write_error(node_moves.rename_node, VAULT, "PinNode", "PinNew") is not None)
        core.ledger_append(VAULT.pins, {"kind": "unpin", "target": pin_n["id"], "reason": "test"})
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": "00_Scope/W1/", "reason": "test"})
        check("pin된 군집 안 노드 개명 거부",
              _expect_write_error(node_moves.rename_node, VAULT, "PinNode", "PinNew") is not None)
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
    check("13도구 표면 린트 통과 및 SCHEMA_BUDGET=8000 유지",
          not errs and validate.SCHEMA_BUDGET == 8000
          and validate._last_surface_cost["total"] <= 8000,
          (errs, validate._last_surface_cost))
    tools = {t["name"]: t for t in mcp_server.published_tools()}
    check("MCP 도구 13개 · rename_node 등록 · update_node에 new_title 없음",
          len(tools) == 13 and "rename_node" in tools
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

    # 중단 복구 저널: 파일 교체 직후 역참조 치환 도중 예외 발생 → 재시도로 수렴
    cr = write.create_node(VAULT, "CrashOld", "복구 대상", "본문", "fable-5", space="00_Scope/W1")
    cr_r1 = write.create_node(VAULT, "CrashRef1", "복구 참조1", "링크 [[CrashOld]]", "fable-5", space="00_Scope/W1")
    cr_r2 = write.create_node(VAULT, "CrashRef2", "복구 참조2", "링크 [[CrashOld]]", "fable-5", space="00_Scope/W1")
    check("복구 시험 노드 생성", cr["ok"] and cr_r1["ok"] and cr_r2["ok"])
    crashed = False
    with mock.patch("osk.node_moves._finish_backlinks", side_effect=RuntimeError("injected mid-rename crash")):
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


def test_protected_region_multi_hop_revert() -> None:
    mh = write.create_node(VAULT, "HopA", "다단 개명", "본문", "fable-5", space="00_Scope/W1")
    check("HopA 생성", mh["ok"])
    approval_acts.protect(VAULT, "00_Scope/W1", reason="multi-hop")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")
    check("HopA -> HopB", node_moves.rename_node(VAULT, "HopA", "HopB")["ok"])
    check("HopB -> HopC", node_moves.rename_node(VAULT, "HopB", "HopC")["ok"])
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="revert multi-hop")
    check("다단 개명 반려 후 HopA 복원 · HopB/HopC 부재 · 중복 id 없음",
          (ROOT / "00_Scope/W1/HopA.md").is_file()
          and not (ROOT / "00_Scope/W1/HopB.md").exists()
          and not (ROOT / "00_Scope/W1/HopC.md").exists()
          and not graph.Index(VAULT).dup_ids)
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup multi-hop")


def main() -> int:
    _setup_vault()
    for fn in (test_basic_rename_backlinks_and_updated_rules,
               test_self_case_only_rename_and_protected_revert,
               test_duplicate_stem_recovery_via_hidden_id,
               test_hub_governance_pin_and_title_refusals,
               test_mcp_surface_compression_aliases_and_cli,
               test_rechecks_non_cascade_and_cross_space,
               test_distillation_pending_refusal_carryover_and_crash_resume,
               test_protected_region_multi_hop_revert):
        fn()
    rep = validate.run(VAULT, mcp_server.published_tools)
    check("전체 시나리오 뒤 검증기 PASS", rep["verdict"] == "PASS", rep.get("fail"))
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for item in FAIL:
        print("FAIL:", item)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
