"""노드 개명(Issue #442, 안 A) 격리 시험 수트.

`update_node(new_title=...)` / MCP `title` 별칭 / CLI `osk rename`의 단독·동시 편집,
백링크 자동 갱신(코드 블록·인라인 코드·통치 문서 보호), 재검토 비전파, 보호영역
이동 기록·반려 복원, 증류 동시 호출·기존 저널 승계를 독립 임시 vault에서 검증한다.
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
_TMP = tempfile.TemporaryDirectory(prefix="osk-rename-test-")
ROOT = Path(_TMP.name) / "vault"
os.environ["OSK_VAULT_ROOT"] = str(ROOT)
os.environ["OSK_UPDATE_CHECK"] = "0"
sys.path.insert(0, str(ENGINE))

from osk import (approval_acts, approvals, contract, core, distillation, graph, nodefile, rechecks,  # noqa: E402
                 region_tree, validate, write)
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
    for rel in ("00_Scope/W1", "00_Scope/W2", f"{dom}/D1", "_governance", "_ledger/case"):
        (ROOT / rel).mkdir(parents=True, exist_ok=True)
    (ROOT / "00_Scope/W1/W1.md").write_text(
        _node("260801-hub1-0001", "W1 주제 허브", "# W1\n\n허브 설명"), encoding="utf-8")
    (ROOT / "00_Scope/W2/W2.md").write_text(
        _node("260801-hub2-0002", "W2 주제 허브", "# W2\n\n허브 설명"), encoding="utf-8")
    (ROOT / f"{dom}/D1/D1.md").write_text(
        _node("260801-dom1-0003", "D1 도메인 허브", "# D1\n\n도메인 허브"), encoding="utf-8")
    (ROOT / "_governance/GovRule.md").write_text(
        _node("260801-gov1-0004", "통치 문서", "참고: [[OldNode]]"), encoding="utf-8")
    (ROOT / "_governance/Mechanism.md").write_text(
        _node("260801-mech-0005", "외부 표면 규범",
              "## §6-2 외부 표면\n\n```\noverview search read_node run_validators "
              "create_node update_node move_nodes move_cluster record_candidate "
              "cite_round read_cited scope_memory\n```"),
        encoding="utf-8")


def _expect_write_error(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except write.WriteError as e:
        return e
    return None


def test_standalone_rename_and_backlinks() -> None:
    r = write.create_node(VAULT, "OldNode", "원래 요약",
                          "자기 참조 [[OldNode#개요]] 와 코드 `[[OldNode]]`\n\n## 개요\n본문 내용",
                          "fable-5", space="00_Scope/W1")
    check("OldNode 생성 성공", r["ok"], r)
    old_id = r["id"]
    old_updated = contract.parse(ROOT / r["path"]).meta["updated"]

    # Sibling: frontmatter derived-from + 다양한 위키링크 + 코드 구획 보존 검사
    sib_body = (
        "일반 [[OldNode]], 별칭 [[OldNode|표시]], 절 [[OldNode#개요]], "
        "절별칭 [[OldNode#개요|표시]], 임베드 ![[OldNode]], "
        "경로 [[00_Scope/W1/OldNode]], 확장자경로 [[00_Scope/W1/OldNode.md#개요]], "
        "비매칭 [[OldNode2]], 인라인 `[[OldNode]]`.\n\n"
        "```markdown\n[[OldNode]]\n```\n\n"
        "    [[OldNode]]\n"
    )
    sib = write.create_node(VAULT, "Sibling", "참조자 요약", sib_body, "fable-5",
                            space="00_Scope/W1", edges={"derived-from": "OldNode"})
    check("Sibling 생성 성공", sib["ok"], sib)
    sib_path = ROOT / sib["path"]
    sib_updated = contract.parse(sib_path).meta["updated"]
    hub_updated = contract.parse(ROOT / "00_Scope/W1/W1.md").meta["updated"]
    gov_before = (ROOT / "_governance/GovRule.md").read_bytes()

    # 단독 개명 — expect_hash 불필요
    res = write.update_node(VAULT, "OldNode", new_title="NewNode")
    check("단독 개명 성공", res["ok"] and res["name"] == "NewNode", res)
    check("단독 개명 메타 필드", res["renamed_from"] == "OldNode"
          and res["path"] == "00_Scope/W1/NewNode.md"
          and res["id"] == old_id and res["updated_kept"] is True, res)
    check("옛 파일 삭제 · 새 파일 존재",
          not (ROOT / "00_Scope/W1/OldNode.md").exists() and (ROOT / "00_Scope/W1/NewNode.md").is_file())
    check("rewritten_refs에 Sibling·W1 포함, 자기자신·통치 제외",
          res["rewritten_refs"] == ["Sibling", "W1"], res.get("rewritten_refs"))
    check("unrewritten_refs에 통치 문서 보고",
          any(u["name"] == "GovRule" and u["reason"] == "governance"
              for u in res.get("unrewritten_refs", [])), res.get("unrewritten_refs"))
    check("통치 문서는 바이트 불변", (ROOT / "_governance/GovRule.md").read_bytes() == gov_before)

    new_node = contract.parse(ROOT / "00_Scope/W1/NewNode.md")
    check("순수 개명 시 자기링크 갱신 · 인라인 코드 유지",
          "[[NewNode#개요]]" in new_node.body and "`[[OldNode]]`" in new_node.body, new_node.body)
    check("순수 개명 시 updated 유지(대상·백링크·허브)",
          new_node.meta["updated"] == old_updated
          and contract.parse(sib_path).meta["updated"] == sib_updated
          and contract.parse(ROOT / "00_Scope/W1/W1.md").meta["updated"] == hub_updated)

    sib_after = contract.parse(sib_path)
    check("frontmatter derived-from 위키링크 갱신",
          sib_after.meta.get("derived-from") == "[[NewNode]]", sib_after.meta)
    check("본문 위키링크 변형(별칭·절·임베드·경로형) 모두 갱신",
          all(tok in sib_after.body for tok in (
              "일반 [[NewNode]]", "별칭 [[NewNode|표시]]", "절 [[NewNode#개요]]",
              "절별칭 [[NewNode#개요|표시]]", "임베드 ![[NewNode]]",
              "경로 [[NewNode]]", "확장자경로 [[NewNode#개요]]", "비매칭 [[OldNode2]]")),
          sib_after.body)
    check("인라인·펜스·들여쓰기 코드 안 [[OldNode]] 보존",
          "`[[OldNode]]`" in sib_after.body
          and "```markdown\n[[OldNode]]\n```" in sib_after.body
          and "\n    [[OldNode]]" in sib_after.body, sib_after.body)
    check("부모 허브 W1 링크 자동 갱신",
          "[[NewNode]]" in contract.parse(ROOT / "00_Scope/W1/W1.md").body
          and "[[OldNode]]" not in contract.parse(ROOT / "00_Scope/W1/W1.md").body)

    # 동일 제목 개명은 no_change
    noop = write.update_node(VAULT, "NewNode", new_title="NewNode")
    check("동일 제목 개명은 no_change", noop["ok"] and noop.get("no_change") is True, noop)

    # id 핸들로도 개명 가능
    by_id = write.update_node(VAULT, old_id, new_title="ByIdNode")
    check("id 핸들 개명 성공", by_id["ok"] and by_id["name"] == "ByIdNode"
          and by_id["renamed_from"] == "NewNode", by_id)
    check("id 개명 후 백링크 연쇄 갱신",
          contract.parse(sib_path).meta.get("derived-from") == "[[ByIdNode]]")


def test_mcp_alias_and_cli_rename() -> None:
    tool = mcp_server.mcp._tool_manager._tools["update_node"]
    model = tool.fn_metadata.arg_model
    props = tool.parameters["properties"]
    check("MCP 스키마에 new_title만 노출, title 별칭 비노출",
          "new_title" in props and "title" not in props and "title" not in props["new_title"], props)
    check("MCP validation_alias: new_title 수용",
          model.model_validate({"name": "ByIdNode", "new_title": "X"}).new_title == "X")
    check("MCP validation_alias: title 별칭 수용",
          model.model_validate({"name": "ByIdNode", "title": "Y"}).new_title == "Y")
    bad_extra = False
    try:
        model.model_validate({"name": "ByIdNode", "unknown_arg": "Z"})
    except Exception:
        bad_extra = True
    check("MCP 미지 인자는 여전히 거부(extra=forbid)", bad_extra)

    # MCP 서버 경유 호출 + 직후 read_node 캐시 무효화 확인
    res = mcp_server.update_node(name="ByIdNode", new_title="McpRenamed")
    check("MCP update_node 개명 성공", res["ok"] and res["name"] == "McpRenamed", res)
    read_new = mcp_server.read_node(name="McpRenamed")
    read_old = mcp_server.read_node(name="ByIdNode")
    check("개명 직후 MCP read_node 새 제목 성공 · 옛 제목 부재",
          read_new.get("name") == "McpRenamed" and "error" in read_old, (read_new, read_old))

    # CLI `osk rename`
    env = {**os.environ, "PYTHONPATH": str(ENGINE), "OSK_VAULT_ROOT": str(ROOT), "OSK_UPDATE_CHECK": "0"}
    proc = subprocess.run([sys.executable, "-m", "osk.cli", "rename", "McpRenamed", "CliRenamed"],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
    cli_out = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else {}
    check("CLI `osk rename` 성공 및 JSON 응답",
          proc.returncode == 0 and cli_out.get("ok") is True and cli_out.get("name") == "CliRenamed"
          and cli_out.get("renamed_from") == "McpRenamed", (proc.returncode, proc.stdout, proc.stderr))


def test_simultaneous_edits_and_atomic_preflight() -> None:
    r = write.create_node(VAULT, "SimOld", "초기 요약", "초기 본문 문장 하나", "fable-5", space="00_Scope/W1")
    check("SimOld 생성", r["ok"], r)
    # 앵커 편집 + 요약 + 개명 동시 호출 (expect_hash 불필요)
    res = write.update_node(VAULT, "SimOld", summary="바뀐 요약",
                            old_text="문장 하나", new_text="문장 둘과 [[SimOld]]", new_title="SimMid")
    check("앵커+요약+개명 동시 성공", res["ok"] and res["name"] == "SimMid"
          and res["renamed_from"] == "SimOld" and res.get("replaced_summary") == "초기 요약", res)
    mid = contract.parse(ROOT / "00_Scope/W1/SimMid.md")
    check("동시 편집 시 자기링크도 새 제목으로 정리",
          "문장 둘과 [[SimMid]]" in mid.body and "[[SimOld]]" not in mid.body, mid.body)

    # body + new_title인데 expect_hash 없으면 거부 (파일 불변)
    h_before = core.sha256_file(ROOT / "00_Scope/W1/SimMid.md")
    err = _expect_write_error(write.update_node, VAULT, "SimMid", body="전문 치환", new_title="SimNoHash")
    check("body+new_title에 expect_hash 없으면 거부", err is not None)
    check("거부 시 파일·해시 불변",
          (ROOT / "00_Scope/W1/SimMid.md").is_file()
          and core.sha256_file(ROOT / "00_Scope/W1/SimMid.md") == h_before)

    # body + new_title + 올바른 expect_hash → 성공
    res2 = write.update_node(VAULT, "SimMid", body="전문 치환 완료", expect_hash=h_before, new_title="SimNew")
    check("body+expect_hash+new_title 동시 성공", res2["ok"] and res2["name"] == "SimNew", res2)

    # 잘못된 new_title + 유효한 summary/old_text → 사전 검사 실패로 본문·요약 미변경
    h_sim = core.sha256_file(ROOT / "00_Scope/W1/SimNew.md")
    err_bad = _expect_write_error(write.update_node, VAULT, "SimNew", summary="쓰이면 안됨",
                                  old_text="완료", new_text="오염", new_title="bad:title")
    check("잘못된 new_title 동시 호출 사전 거부", err_bad is not None)
    check("사전 거부 시 본문·요약 전혀 미변경", core.sha256_file(ROOT / "00_Scope/W1/SimNew.md") == h_sim)

    # 유효한 new_title + 위상 위반 body(타 scope 직접 참조) → 개명 전에 실패
    w2_n = write.create_node(VAULT, "W2Only", "W2 노드", "W2 본문", "fable-5", space="00_Scope/W2")
    check("W2Only 생성", w2_n["ok"], w2_n)
    err_topo = _expect_write_error(write.update_node, VAULT, "SimNew",
                                   old_text="완료", new_text="타 scope [[W2Only]]", new_title="SimBroken")
    check("위상 위반 동시 호출 거부", err_topo is not None)
    check("위상 위반 시 개명 미발생",
          (ROOT / "00_Scope/W1/SimNew.md").is_file() and not (ROOT / "00_Scope/W1/SimBroken.md").exists())


def test_refusals_and_extra_fields_backlink() -> None:
    check("허브 개명 거부", _expect_write_error(write.update_node, VAULT, "W1", new_title="W1X") is not None)
    check("통치 노드 개명 거부", _expect_write_error(write.update_node, VAULT, "GovRule", new_title="GovX") is not None)
    check("부모 폴더명(허브 자리) 개명 거부",
          _expect_write_error(write.update_node, VAULT, "SimNew", new_title="W1") is not None)
    check("대소문자만 다른 자기 개명 거부",
          _expect_write_error(write.update_node, VAULT, "SimNew", new_title="simnew") is not None)
    check("타 군집과 이식성 키 충돌 거부",
          _expect_write_error(write.update_node, VAULT, "SimNew", new_title="w2only") is not None)
    for bad in ("a/b", "a:b", "a#b", "a]b", "CON", ".dot", "trail "):
        check(f"금지 제목 거부 ({bad!r})",
              _expect_write_error(write.update_node, VAULT, "SimNew", new_title=bad) is not None)

    # pin된 노드와 pin된 군집 개명 거부
    pin_node = write.create_node(VAULT, "PinTarget", "핀 대상", "본문", "fable-5", space="00_Scope/W1")
    pins_before = VAULT.pins.read_bytes() if VAULT.pins.exists() else None
    try:
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": pin_node["id"], "reason": "test"})
        check("pin된 노드 개명 거부",
              _expect_write_error(write.update_node, VAULT, "PinTarget", new_title="PinMoved") is not None)
        core.ledger_append(VAULT.pins, {"kind": "unpin", "target": pin_node["id"], "reason": "test"})
        core.ledger_append(VAULT.pins, {"kind": "pin", "target": "00_Scope/W1/", "reason": "test"})
        check("pin된 군집 안 노드 개명 거부",
              _expect_write_error(write.update_node, VAULT, "PinTarget", new_title="PinMoved") is not None)
    finally:
        if pins_before is None:
            VAULT.pins.unlink(missing_ok=True)
        else:
            VAULT.pins.write_bytes(pins_before)

    # 계약 밖 필드가 있는 백링크 노드의 frontmatter derived-from은 건드리지 않고 unrewritten_refs 보고
    ext_path = ROOT / "00_Scope/W1/ExtraRef.md"
    ext_text = _node("260801-extr-0001", "계약외필드", "본문",
                     'custom_tag: "keep"\nderived-from: "[[PinTarget]]"\n')
    ext_path.write_text(ext_text, encoding="utf-8")
    try:
        res = write.update_node(VAULT, "PinTarget", new_title="PinRenamed")
        check("extra_fields 백링크가 있어도 개명은 성공", res["ok"], res)
        check("extra_fields 백링크를 unrewritten_refs로 보고",
              any(u["name"] == "ExtraRef" and u["reason"] == "extra_fields"
                  for u in res.get("unrewritten_refs", [])), res.get("unrewritten_refs"))
        check("extra_fields 노드는 손상 없이 원본 유지", ext_path.read_text(encoding="utf-8") == ext_text)
    finally:
        ext_path.unlink(missing_ok=True)


def test_rechecks_non_cascade_and_semantic_cascade() -> None:
    a = write.create_node(VAULT, "RcA", "근거 A", "주장 A1\n\n자기 [[RcA]]", "fable-5", space="00_Scope/W1")
    b = write.create_node(VAULT, "RcB", "중간 B", "본문 [[RcA]]\n\n## 요약\n근거 [[RcA]]",
                          "fable-5", space="00_Scope/W1", edges={"derived-from": "RcA"})
    c = write.create_node(VAULT, "RcC", "하위 C", "B에 기댐", "fable-5",
                          space="00_Scope/W1", edges={"derived-from": "RcB"})
    d = write.create_node(VAULT, "RcD", "제목범위 D", "B 요약에 기댐", "fable-5",
                          space="00_Scope/W1", edges={"derived-from": "[[RcB#요약]]"})
    check("재검토 연쇄 노드 4개 생성", all(x["ok"] for x in (a, b, c, d)))
    rechecks.ensure_baseline(VAULT)
    cands0, _ = rechecks.candidates(VAULT)
    check("기준선 직후 재검토 후보 0건", not [x for x in cands0 if x["node"] in ("RcB", "RcC", "RcD")], cands0)

    # 순수 개명 RcA -> RcA2 (자기링크 + B 본문/제목범위/frontmatter 백링크 갱신)
    r1 = write.update_node(VAULT, "RcA", new_title="RcA2")
    check("RcA 순수 개명 성공", r1["ok"] and "RcB" in r1["rewritten_refs"], r1)
    cands1, _ = rechecks.candidates(VAULT)
    rc_nodes = [x for x in cands1 if x["node"] in ("RcB", "RcC", "RcD")]
    check("순수 개명 뒤 (RcB,RcA2)·(RcC,RcB)·(RcD,RcB#요약) 거짓 재검토 0건", not rc_nodes, rc_nodes)

    # 의미 수정 + 개명 동시 수행: RcA2 -> RcA3 (주장 변경)
    seen = {b["id"]: rechecks.state((ROOT / b["path"]).read_bytes())}
    r2 = write.update_node(VAULT, "RcA2", old_text="주장 A1", new_text="주장 A2 변경",
                           new_title="RcA3", _seen=seen)
    check("의미 수정+개명 성공", r2["ok"] and r2["name"] == "RcA3", r2)
    cands2, _ = rechecks.candidates(VAULT)
    by_node = {x["node"]: x for x in cands2 if x["node"] in ("RcB", "RcC", "RcD")}
    check("의미 수정 시 RcB는 정상적으로 재검토 후보가 된다",
          "RcB" in by_node and by_node["RcB"]["why"] == "근거가 바뀌었다", by_node)
    check("의미 수정 시에도 기계적 백링크만 바뀐 RcB의 하위 RcC·RcD는 거짓 후보가 되지 않는다",
          "RcC" not in by_node and "RcD" not in by_node, by_node)

    # _seen이 기계적 백링크 갱신을 따라가므로 RcB 재검토 닫기가 recheck_unread 없이 통과
    seen[a["id"]] = rechecks.state((ROOT / "00_Scope/W1/RcA3.md").read_bytes())
    closed = write.update_node(VAULT, "RcB", rechecked=["RcA3"], _seen=seen)
    check("기계적 백링크 갱신 후 _seen 유지로 recheck 닫기 성공",
          closed["ok"] and not closed.get("recheck_unread") and closed.get("rechecked"), closed)


def test_protected_region_move_record_and_revert() -> None:
    p1 = write.create_node(VAULT, "ProtOld", "보호 대상", "보호 본문", "fable-5", space="00_Scope/W1")
    p2 = write.create_node(VAULT, "ProtRef", "보호 참조", "참조 [[ProtOld]]", "fable-5", space="00_Scope/W1")
    check("보호 시험 노드 생성", p1["ok"] and p2["ok"])
    approval_acts.protect(VAULT, "00_Scope/W1", reason="rename test")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")
    res = write.update_node(VAULT, "ProtOld", new_title="ProtNew")
    check("보호영역 안 개명 성공 및 affected_protected_regions 보고",
          res["ok"] and "00_Scope/W1" in res.get("affected_protected_regions", []), res)
    cs = approvals.changeset(VAULT, "00_Scope/W1")
    check("변경집합 moves에 개명이 이동으로 기록됨",
          any(m["from"] == "00_Scope/W1/ProtOld.md" and m["to"] == "00_Scope/W1/ProtNew.md"
              for m in (cs or {}).get("moves", [])), cs)
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="revert rename")
    check("반려 후 ProtOld 복원 · ProtNew 제거 · 백링크 원복 · 중복 id 없음",
          (ROOT / "00_Scope/W1/ProtOld.md").is_file()
          and not (ROOT / "00_Scope/W1/ProtNew.md").exists()
          and "[[ProtOld]]" in contract.parse(ROOT / "00_Scope/W1/ProtRef.md").body
          and not graph.Index(VAULT).dup_ids
          and approvals.state(VAULT, "00_Scope/W1") == "clean")
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup")


def test_distillation_with_rename_and_carryover() -> None:
    src = write.create_node(VAULT, "DistSrc", "증류 출처", "출처 주장 본문", "fable-5", space="00_Scope/W1")
    tgt = write.create_node(VAULT, "DistOld", "증류 대상", "기존 주장", "fable-5", space="00_Scope/W1")
    check("증류 시험 노드 생성", src["ok"] and tgt["ok"])

    # 1) distill={resume} + new_title 거부
    err_res = _expect_write_error(
        distillation.update_node, VAULT, {"resume": "k-rename-1"}, name="DistOld", new_title="DistNew")
    check("distill={resume} + new_title 거부", err_res is not None)

    # 2) 실패 후 재시도까지 포함한 distill + new_title 동시 호출
    req = dict(name="DistOld", old_text="기존 주장", new_text="기존 주장\n\n새로 증류한 주장",
               new_title="DistNew")
    distill_arg = {"key": "k-rename-1", "sources": ["DistSrc"], "hub": "W1"}
    orig_write = nodefile.write_file
    calls = {"n": 0}

    def fail_first_node_write(p, data):
        if Path(p).name == "DistNew.md" and calls["n"] == 0:
            calls["n"] += 1
            raise OSError("injected disk error")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_first_node_write):
        first = distillation.update_node(VAULT, distill_arg, **req)
    check("첫 쓰기 실패 시 DistOld 유지 · DistNew 미생성 · 영수증 pending",
          not first["ok"] and first["distillation"]["status"] == "pending"
          and (ROOT / "00_Scope/W1/DistOld.md").is_file()
          and not (ROOT / "00_Scope/W1/DistNew.md").exists(), first)

    retry = distillation.update_node(VAULT, distill_arg, **req)
    check("같은 distill+new_title 요청 재시도 성공 및 complete",
          retry["ok"] and retry["name"] == "DistNew"
          and retry["distillation"]["status"] == "complete"
          and (ROOT / "00_Scope/W1/DistNew.md").is_file()
          and not (ROOT / "00_Scope/W1/DistOld.md").exists(), retry)
    again = distillation.update_node(VAULT, distill_arg, **req)
    check("완료된 distill+new_title 재호출 멱등 성공",
          again["ok"] and again.get("resumed") is True
          and again["distillation"]["status"] == "complete", again)

    # 3) 기존 로컬 증류 저널이 백링크 개명·대상 개명 뒤에도 보존됨
    other = write.create_node(VAULT, "LinkTarget", "링크 대상", "대상 본문", "fable-5", space="00_Scope/W1")
    keep = write.create_node(VAULT, "KeepNode", "보존 대상", "원본 문장", "fable-5", space="00_Scope/W1")
    check("보존 시험 노드 생성", other["ok"] and keep["ok"])
    d_keep = distillation.update_node(
        VAULT, {"key": "k-carry-1", "sources": ["DistSrc"], "hub": "W1"},
        name="KeepNode", old_text="원본 문장", new_text="원본 문장\n\n참조 문단 [[LinkTarget]]")
    check("k-carry-1 증류 완료", d_keep["ok"] and d_keep["distillation"]["status"] == "complete", d_keep)
    # KeepNode를 출처로 삼는 Domain 증류 영수증도 생성
    d_dom = distillation.create_node(
        VAULT, {"key": "k-carry-dom", "sources": ["KeepNode"], "hub": "D1"},
        title="DomCarry", summary="도메인 승계", body="KeepNode에서 증류",
        drafter="fable-5", space=f"{VAULT.domain}/D1")
    check("k-carry-dom 증류 완료", d_dom["ok"] and d_dom["distillation"]["status"] == "complete", d_dom)

    # LinkTarget -> LinkTarget2 개명 (KeepNode의 문단 해시·파일 해시가 기계적으로 바뀜)
    rn1 = write.update_node(VAULT, "LinkTarget", new_title="LinkTarget2")
    check("LinkTarget 개명 시 KeepNode 백링크 갱신", rn1["ok"] and "KeepNode" in rn1["rewritten_refs"], rn1)
    # KeepNode 자체도 KeepNode2로 개명
    rn2 = write.update_node(VAULT, "KeepNode", new_title="KeepNode2")
    check("KeepNode 개명 성공", rn2["ok"] and rn2["name"] == "KeepNode2", rn2)

    res_keep = distillation.resume(VAULT, "k-carry-1", name="KeepNode2")
    res_dom = distillation.resume(VAULT, "k-carry-dom", name="DomCarry")
    check("백링크·대상 개명 뒤 k-carry-1 영수증 complete 유지",
          res_keep["ok"] and res_keep["distillation"]["status"] == "complete", res_keep)
    check("출처 백링크·출처 개명 뒤 k-carry-dom 영수증 complete 유지",
          res_dom["ok"] and res_dom["distillation"]["status"] == "complete", res_dom)


def test_adversarial_edge_cases() -> None:
    # 1) 점(.)이 든 제목 경로형 링크 갱신 + 동명 비마크다운 첨부(.png/.txt) 오매칭 방지
    dot_n = write.create_node(VAULT, "v6.2-plan", "점 포함 제목", "본문", "fable-5", space="00_Scope/W1")
    dot_ref = write.create_node(
        VAULT, "DotRef", "첨부·점 링크 시험",
        "노드 [[00_Scope/W1/v6.2-plan]], 첨부 ![[00_Scope/W1/v6.2-plan.png]], "
        "텍스트 [[00_Scope/W1/v6.2-plan.txt]].",
        "fable-5", space="00_Scope/W1")
    check("점 포함 제목 노드 생성", dot_n["ok"] and dot_ref["ok"])
    r_dot = write.update_node(VAULT, "v6.2-plan", new_title="v6.3-plan")
    dot_body = contract.parse(ROOT / dot_ref["path"]).body
    check("점 포함 제목 경로형 링크 갱신 및 .png/.txt 비마크다운 첨부 보존",
          r_dot["ok"] and "노드 [[v6.3-plan]]" in dot_body
          and "![[00_Scope/W1/v6.2-plan.png]]" in dot_body
          and "[[00_Scope/W1/v6.2-plan.txt]]" in dot_body, dot_body)

    # 2) 개명과 동시에 add_edges로 옛 제목 자기참조 거부
    err_self = _expect_write_error(
        write.update_node, VAULT, "v6.3-plan", new_title="v6.4-plan",
        add_edges={"derived-from": "v6.3-plan"})
    check("개명과 동시 옛 제목 자기참조 derived-from 거부", err_self is not None)
    check("자기참조 거부 시 개명 미발생", (ROOT / "00_Scope/W1/v6.3-plan.md").is_file())

    # 3) 공간 횡단(Domain 개명 → Scope 백링크 자동 갱신 + 재검토 비전파)
    dom_n = write.create_node(VAULT, "DomOld", "도메인 근거", "도메인 본문", "fable-5",
                              space=f"{VAULT.domain}/D1")
    sc_n = write.create_node(VAULT, "ScopeCiter", "도메인 인용", "도메인 [[DomOld]] 참고", "fable-5",
                             space="00_Scope/W1", edges={"derived-from": "DomOld"})
    check("Domain·Scope 횡단 노드 생성", dom_n["ok"] and sc_n["ok"])
    r_dom = write.update_node(VAULT, "DomOld", new_title="DomNew")
    cands, _ = rechecks.candidates(VAULT)
    check("Domain 개명 시 Scope 백링크 갱신 및 거짓 재검토 0건",
          r_dom["ok"] and "ScopeCiter" in r_dom["rewritten_refs"]
          and contract.parse(ROOT / sc_n["path"]).meta.get("derived-from") == "[[DomNew]]"
          and not [x for x in cands if x["node"] == "ScopeCiter"], (r_dom, cands))

    # 4) 보호영역 내 2단 연속 개명(A -> B -> C) 뒤 반려로 A 원복
    mh = write.create_node(VAULT, "HopA", "다단 개명", "본문", "fable-5", space="00_Scope/W1")
    check("HopA 생성", mh["ok"])
    approval_acts.protect(VAULT, "00_Scope/W1", reason="multi-hop")
    base = approvals.approved_hash(VAULT, "00_Scope/W1")
    check("HopA -> HopB", write.update_node(VAULT, "HopA", new_title="HopB")["ok"])
    check("HopB -> HopC", write.update_node(VAULT, "HopB", new_title="HopC")["ok"])
    work = region_tree.working_tree_hash(VAULT, "00_Scope/W1")
    approval_acts.revert(VAULT, "00_Scope/W1", base, work, reason="revert multi-hop")
    check("다단 개명 반려 후 HopA 복원 · HopB/HopC 부재 · 중복 id 없음",
          (ROOT / "00_Scope/W1/HopA.md").is_file()
          and not (ROOT / "00_Scope/W1/HopB.md").exists()
          and not (ROOT / "00_Scope/W1/HopC.md").exists()
          and not graph.Index(VAULT).dup_ids)
    approval_acts.unprotect(VAULT, "00_Scope/W1", reason="cleanup multi-hop")

    # 5) 본문 변경 없는 순수 개명에 distill 결합 거부 + 허브 배선 실패 뒤 재시도 복구
    err_nobody = _expect_write_error(
        distillation.update_node, VAULT, {"key": "k-nobody", "sources": ["DistSrc"], "hub": "W1"},
        name="HopA", new_title="HopA2")
    check("본문 변경 없는 순수 개명 + distill 거부", err_nobody is not None)

    orphan = ROOT / "00_Scope/W1/OrphOld.md"
    orphan.write_text(_node("260801-orph-0001", "고아 노드", "기존 고아 본문"), encoding="utf-8")
    req_o = dict(name="OrphOld", old_text="기존 고아 본문", new_text="기존 고아 본문\n\n증류 내용",
                 new_title="OrphNew")
    d_arg = {"key": "k-hub-retry", "sources": ["DistSrc"], "hub": "W1"}
    orig_write = nodefile.write_file
    hub_fail = {"once": True}

    def fail_hub_once(p, data):
        if Path(p).name == "W1.md" and hub_fail["once"]:
            hub_fail["once"] = False
            raise OSError("injected hub write failure")
        return orig_write(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_hub_once):
        r_fail = distillation.update_node(VAULT, d_arg, **req_o)
    check("허브 배선 실패 시 OrphNew 보존 · 영수증 pending",
          r_fail["ok"] and r_fail.get("node_preserved") is True
          and r_fail["distillation"]["status"] == "pending"
          and (ROOT / "00_Scope/W1/OrphNew.md").is_file(), r_fail)
    r_ok = distillation.update_node(VAULT, d_arg, **req_o)
    check("허브 배선 실패 뒤 동일 요청 재시도로 complete 완료",
          r_ok["ok"] and r_ok["name"] == "OrphNew"
          and r_ok["distillation"]["status"] == "complete"
          and "[[OrphNew]]" in contract.parse(ROOT / "00_Scope/W1/W1.md").body, r_ok)


def main() -> int:
    _setup_vault()
    for fn in (test_standalone_rename_and_backlinks, test_mcp_alias_and_cli_rename,
               test_simultaneous_edits_and_atomic_preflight, test_refusals_and_extra_fields_backlink,
               test_rechecks_non_cascade_and_semantic_cascade,
               test_protected_region_move_record_and_revert,
               test_distillation_with_rename_and_carryover,
               test_adversarial_edge_cases):
        fn()
    rep = validate.run(VAULT, mcp_server.published_tools)
    check("전체 시나리오 뒤 검증기 PASS", rep["verdict"] == "PASS", rep.get("fail"))
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for item in FAIL:
        print("FAIL:", item)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
