"""MCP 표면·엔진 인체공학 통합 개선(PR A: 공통 1~4 · 결정 1 · 결정 4-A) 격리 시험 수트.

- 공통 1: scope_job 완성 conversation 필드, 맨 conversation_id 자동 보완·WriteError 통일,
  cite_round 정수 turn(-1), growth.py 레거시(#424 이전) 문구 제거
- 공통 2: distill.hub 생략(대상 군집 허브 기본 적용)·전체 경로 말단 추출, distill.sources[i] 핀포인트 교정 안내
- 공통 3: 전 14도구 SkipJsonSchema session 수용, update_node/move_cluster id 별칭,
  move_nodes.names 단일 문자열 배열 변환, summary 앞뒤 공백·개행 strip 및 80자 초과 현재 글자 수 보고,
  create_node 독스트링 첫머리 `Run search first.`
- 공통 4: read_node(view=본문 인용) 공백·줄바꿈 정규화 탐색 + 원문 바이트 반환, 다중 일치 미리보기, 불일치 outline 동봉
- 결정 1: read_cited 유효 단건 좌표(native:..., #N) + through 관용 무시(ignored=["through"]),
  view=None→review, 모호 조합 양방향 거부, 독스트링 첫 줄 명시, 범위 분기 query/max_chars 처리
- 결정 4-A: update_node 단일 old_text/new_text 유지, Edges $defs 공용화·복합 nullable 압축·SCHEMA_BUDGET 여유
"""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory(prefix="osk-surface-ergo-test-")
ROOT = Path(_TMP.name) / "vault"
os.environ["OSK_VAULT_ROOT"] = str(ROOT)
os.environ["OSK_UPDATE_CHECK"] = "0"
sys.path.insert(0, str(ENGINE))

import fixed_engine  # noqa: E402,F401
from osk import (contract, conversation_capture, conversation_cite, conversation_state,  # noqa: E402
                 distillation, growth, raw, validate, write)
from osk.vault import Vault  # noqa: E402
import mcp_server  # noqa: E402

VAULT = Vault.open(ROOT)
PASS, FAIL = [], []


def check(label: str, cond, detail=None) -> None:
    if cond:
        PASS.append(label)
    else:
        FAIL.append(f"{label}: {detail!r}" if detail is not None else label)


def _node(nid: str, summary: str, body: str) -> str:
    return (
        f'---\nid: "{nid}"\ncreated: "2026-08-01 09:00 (KST)"\n'
        f'updated: "2026-08-01 09:00 (KST)"\nauthor: "agent"\ndrafter: "fable-5"\n'
        f'summary: "{summary}"\n---\n\n{body}\n'
    )


def _setup_vault() -> None:
    dom = VAULT.domain
    for rel in ("00_Scope/W1", "00_Scope/W1/Sub", "00_Scope/W2", "00_Scope/NoHub",
                f"{dom}/D1", "_governance", "_cited/.records"):
        (ROOT / rel).mkdir(parents=True, exist_ok=True)
    (ROOT / "00_Scope/W1/W1.md").write_text(
        _node("260801-hub1-0001", "W1 허브", "# W1\n\n- [[Sub]]"), encoding="utf-8")
    (ROOT / "00_Scope/W1/Sub/Sub.md").write_text(
        _node("260801-sub1-0002", "Sub 하위 허브", "# Sub\n\n하위 허브"), encoding="utf-8")
    (ROOT / "00_Scope/W2/W2.md").write_text(
        _node("260801-hub2-0003", "W2 허브", "# W2\n\nW2 허브"), encoding="utf-8")
    (ROOT / f"{dom}/D1/D1.md").write_text(
        _node("260801-dom1-0004", "D1 허브", "# D1\n\nD1 허브"), encoding="utf-8")
    (ROOT / "_governance/Mechanism.md").write_text(
        _node("260801-mech-0005", "외부 표면 규범",
              "## §6-2 외부 표면\n\n```\noverview search read_node run_validators "
              "create_node update_node rename_node move_nodes move_cluster delete_node record_candidate "
              "cite_round read_cited scope_memory\n```"),
        encoding="utf-8")


def _claude_jsonl(sid: str, pairs: list[tuple[str, str]]) -> str:
    rows = []
    for idx, (user_msg, agent_msg) in enumerate(pairs, 1):
        rows.append({
            "type": "user", "sessionId": sid, "uuid": f"u-{idx}",
            "timestamp": f"2026-08-0{min(idx, 9)}T01:00:00Z",
            "message": {"role": "user", "content": user_msg},
        })
        rows.append({
            "type": "assistant", "sessionId": sid, "uuid": f"a-{idx}",
            "timestamp": f"2026-08-0{min(idx, 9)}T01:01:00Z",
            "message": {"role": "assistant", "id": f"m-{idx}", "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": agent_msg}]},
        })
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _setup_tracked_talk(sid: str, pairs: list[tuple[str, str]], harness: str = "claude") -> tuple[Path, dict]:
    talk = Path(_TMP.name) / f"{harness}-{sid}.jsonl"
    talk.write_text(_claude_jsonl(sid, pairs), encoding="utf-8")
    st = conversation_capture.capture(VAULT, harness, sid, str(talk), f"repo/{sid}", "00_Scope/W1")
    return talk, st


def test_common1_cite_round_scope_job_and_growth_text() -> None:
    _, st = _setup_tracked_talk("talk-bare-01", [
        ("첫 질문 알파", "첫 답변 알파 상세 내용 " + ("A" * 900)),
        ("둘째 질문 베타", "둘째 답변 베타 상세 내용 " + ("B" * 900)),
    ])
    check("state_view에 완성 conversation 필드 포함",
          st.get("conversation") == "claude/talk-bare-01", st)

    plan = growth._reading_plan({
        "scope_jobs": [
            {"harness": "claude", "conversation_id": "talk-bare-01", "through": st["through"],
             "key": "k-1", "pending_refs": st["pending_refs"]},
        ],
        "organization_jobs": [],
    })
    check("growth._reading_plan scope_job에 완성 conversation 기본 포함",
          plan["scope_jobs"][0].get("conversation") == "claude/talk-bare-01", plan["scope_jobs"])
    check("growth.py에 #424 이전 레거시 문구 제거 및 루트 _cited/ 규약 반영",
          "first cite_round with space" not in growth._QUEUE_RULES
          and "root _cited/" in growth._QUEUE_RULES)

    # 슬래시 없는 맨 conversation_id 자동 보완
    cited_bare = mcp_server.cite_round(conversation="talk-bare-01", quote="첫 질문 알파")
    check("맨 conversation_id 유일 매칭 자동 보완 성공",
          cited_bare.get("ok") is True and cited_bare.get("turn") == "u-1", cited_bare)

    # 정수 turn=-1 (Pydantic arg_model 검증 + 실제 호출)
    cite_model = mcp_server.mcp._tool_manager._tools["cite_round"].fn_metadata.arg_model
    v_int = cite_model.model_validate({"conversation": "claude/talk-bare-01", "turn": -1, "session": "s1"})
    check("cite_round arg_model이 정수 turn=-1과 숨김 session 수용",
          v_int.turn == -1 and v_int.session == "s1", v_int)
    cited_int = mcp_server.cite_round(conversation="claude/talk-bare-01", turn=-1)
    check("cite_round 정수 turn=-1로 최신 턴 인용 성공",
          cited_int.get("ok") is True and cited_int.get("turn") == "u-2", cited_int)

    # 실패 시 날것 ValueError 대신 정식 WriteError(violations에 'ValueError:' 없음)
    bad_missing = mcp_server.cite_round(conversation="no-such-conv-xyz", quote="x")
    check("없는 맨 conversation_id 실패가 WriteError로 보고(ValueError 접두 없음)",
          bad_missing.get("ok") is False and bad_missing.get("violations")
          and not any(v.startswith("ValueError:") for v in bad_missing["violations"]), bad_missing)
    bad_turn = mcp_server.cite_round(conversation="claude/talk-bare-01", turn=2)
    check("존재하지 않는 숫자 턴 ID도 WriteError로 보고(ValueError 접두 없음)",
          bad_turn.get("ok") is False and not any(v.startswith("ValueError:") for v in bad_turn["violations"]),
          bad_turn)

    # 동일 ID가 두 하네스 상태 파일에 있으면 모호 거부
    dup_sid = "talk-dup-02"
    for h in ("claude", "codex"):
        sp = conversation_state.state_path(VAULT, h, dup_sid)
        sp.parent.mkdir(parents=True, exist_ok=True)
        conversation_state.save_state(sp, conversation_state.load_state(VAULT, sp, h, dup_sid))
    bad_ambig = mcp_server.cite_round(conversation=dup_sid, quote="x")
    check("복수 하네스에 같은 ID 존재 시 양쪽 후보와 함께 WriteError 거부",
          bad_ambig.get("ok") is False
          and any("claude/talk-dup-02" in v and "codex/talk-dup-02" in v for v in bad_ambig["violations"])
          and not any(v.startswith("ValueError:") for v in bad_ambig["violations"]), bad_ambig)


def test_common2_distill_hub_defaults_and_sources_pinpoint() -> None:
    mcp_server.search("W1")  # search-first 게이트 통과
    src = write.create_node(VAULT, "ErgoSrc", "증류 출처", "출처 주장 본문", "fable-5", space="00_Scope/W1")
    check("증류 출처 노드 생성", src["ok"])

    # 1) create_node: distill.hub 생략 시 space 군집의 허브(Sub) 자동 적용
    c_omit = mcp_server.create_node(
        title="HubOmitCreate", summary="허브 생략 생성", body="하위 군집 증류 내용",
        drafter="fable-5", space="00_Scope/W1/Sub",
        distill={"key": "k-hub-omit-c", "sources": [src["id"]]})
    check("create_node distill.hub 생략 시 space 군집 허브(Sub) 자동 적용",
          c_omit.get("ok") is True and c_omit["distillation"]["status"] == "complete"
          and "[[HubOmitCreate]]" in contract.parse(ROOT / "00_Scope/W1/Sub/Sub.md").body, c_omit)

    # 2) create_node: distill.hub 전체 경로("00_Scope/W1/Sub") 전달 시 말단 허브명 추출
    c_path = mcp_server.create_node(
        title="HubFullPathCreate", summary="허브 전체경로 생성", body="전체 경로 허브 증류",
        drafter="fable-5", space="00_Scope/W1/Sub",
        distill={"key": "k-hub-path-c", "sources": [src["id"]], "hub": "00_Scope/W1/Sub"})
    check("distill.hub 전체 경로 전달 시 Sub 허브 자동 해석",
          c_path.get("ok") is True and c_path["distillation"]["status"] == "complete"
          and "[[HubFullPathCreate]]" in contract.parse(ROOT / "00_Scope/W1/Sub/Sub.md").body, c_path)

    # 3) update_node: distill.hub 생략 시 대상 노드 현재 군집 허브(Sub) 자동 적용
    u_omit = mcp_server.update_node(
        name="HubOmitCreate", old_text="하위 군집 증류 내용",
        new_text="하위 군집 증류 내용\n\n추가 갱신 문단",
        distill={"key": "k-hub-omit-u", "sources": [src["id"]]})
    check("update_node distill.hub 생략 시 대상 군집 허브 자동 적용",
          u_omit.get("ok") is True and u_omit["distillation"]["status"] == "complete", u_omit)

    # 4) 허브 없는 군집에서 distill.hub 생략 시 거부
    c_nohub = mcp_server.create_node(
        title="NoHubTarget", summary="허브 없음", body="본문",
        drafter="fable-5", space="00_Scope/NoHub",
        distill={"key": "k-hub-none", "sources": [src["id"]]})
    check("허브 없는 군집에서 distill.hub 생략 시 명확히 거부",
          c_nohub.get("ok") is False and any("distill.hub" in v for v in c_nohub["violations"]), c_nohub)

    # 5) distill.sources 핀포인트 오류(sources[i] 인덱스 + 교정 행동)
    err_native = mcp_server.create_node(
        title="BadSrcNative", summary="원시턴 오류", body="본문", drafter="fable-5", space="00_Scope/W1",
        distill={"key": "k-bad-nat", "sources": [src["id"], "native:claude:talk-bare-01:u-1"]})
    v_nat = "\n".join(err_native.get("violations", []))
    check("distill.sources에 native:... 전달 시 sources[1] 위치와 cite_round 교정 안내 명시",
          err_native.get("ok") is False and "sources[1]" in v_nat and "cite_round" in v_nat and "round_ref" in v_nat,
          err_native)

    err_miss = mcp_server.create_node(
        title="BadSrcMiss", summary="없는 출처", body="본문", drafter="fable-5", space="00_Scope/W1",
        distill={"key": "k-bad-miss", "sources": ["NoSuchSourceNode"]})
    v_miss = "\n".join(err_miss.get("violations", []))
    check("없는 출처 노드 실패 시 sources[0] 위치와 교정 행동 명시",
          err_miss.get("ok") is False and "sources[0]" in v_miss and "cite_round" in v_miss, err_miss)

    err_snap = mcp_server.create_node(
        title="BadSrcSnap", summary="잘못된 스냅숏", body="본문", drafter="fable-5", space="00_Scope/W1",
        distill={"key": "k-bad-snap", "sources": [{"ref": src["id"], "wrong": "x"}]})
    check("잘못된 출처 객체 형식 실패 시 sources[0] 위치 명시",
          err_snap.get("ok") is False and any("sources[0]" in v for v in err_snap["violations"]), err_snap)

    # 6) 허브 중복 ID·중복 이름 시 hub 생략·전체 경로 모두 대상/저널 쓰기 전에 거부
    sub_twin = ROOT / "00_Scope/W2/SubIdTwin.md"
    sub_dup_name = ROOT / "00_Scope/W2/Sub.md"
    try:
        sub_twin.write_text(_node("260801-sub1-0002", "중복 ID 사본", "본문"), encoding="utf-8")
        r_tid_omit = mcp_server.create_node(
            title="DupHubIdOmit", summary="중복 ID 생략", body="본문", drafter="fable-5",
            space="00_Scope/W1/Sub", distill={"key": "k-dupid-omit", "sources": [src["id"]]})
        r_tid_path = mcp_server.create_node(
            title="DupHubIdPath", summary="중복 ID 경로", body="본문", drafter="fable-5",
            space="00_Scope/W1/Sub", distill={"key": "k-dupid-path", "sources": [src["id"]], "hub": "00_Scope/W1/Sub"})
        check("허브 중복 ID 시 hub 생략·전체 경로 모두 쓰기·저널 생성 전 거부",
              r_tid_omit.get("ok") is False and r_tid_path.get("ok") is False
              and not (ROOT / "00_Scope/W1/Sub/DupHubIdOmit.md").exists()
              and not (ROOT / "00_Scope/W1/Sub/DupHubIdPath.md").exists()
              and distillation._load(VAULT, "k-dupid-omit") is None
              and distillation._load(VAULT, "k-dupid-path") is None, (r_tid_omit, r_tid_path))
        sub_twin.unlink()

        sub_dup_name.write_text(_node("260801-sub2-9999", "중복 이름 허브", "본문"), encoding="utf-8")
        r_tnm_omit = mcp_server.create_node(
            title="DupHubNmOmit", summary="중복 이름 생략", body="본문", drafter="fable-5",
            space="00_Scope/W1/Sub", distill={"key": "k-dupnm-omit", "sources": [src["id"]]})
        r_tnm_path = mcp_server.create_node(
            title="DupHubNmPath", summary="중복 이름 경로", body="본문", drafter="fable-5",
            space="00_Scope/W1/Sub", distill={"key": "k-dupnm-path", "sources": [src["id"]], "hub": "00_Scope/W1/Sub"})
        check("허브 중복 이름 시 hub 생략·전체 경로 모두 쓰기·저널 생성 전 거부",
              r_tnm_omit.get("ok") is False and r_tnm_path.get("ok") is False
              and not (ROOT / "00_Scope/W1/Sub/DupHubNmOmit.md").exists()
              and not (ROOT / "00_Scope/W1/Sub/DupHubNmPath.md").exists()
              and distillation._load(VAULT, "k-dupnm-omit") is None
              and distillation._load(VAULT, "k-dupnm-path") is None, (r_tnm_omit, r_tnm_path))
    finally:
        sub_twin.unlink(missing_ok=True)
        sub_dup_name.unlink(missing_ok=True)

    # 7) 구버전(summary_stripped 없음) 미완료 증류 저널의 공백 포함 summary 재시도 호환
    from osk import nodefile as nf
    orig_write = nf.write_file
    fail_once = {"hit": True}

    def fail_legacy_target(p, data):
        if Path(p).name == "LegacyPadSummary.md" and fail_once["hit"]:
            fail_once["hit"] = False
            raise OSError("injected pre-upgrade target fail")
        return orig_write(p, data)

    c_model = mcp_server.mcp._tool_manager._tools["create_node"].fn_metadata.arg_model
    padded = " 유효한 요약 "
    legacy_dist = {"key": "k-legacy-pad-sum", "sources": [src["id"]], "hub": "W1"}
    # 구버전처럼 공백 유지 바이트로 미완료 저널을 기록한 상태를 재현한다
    with mock.patch("osk.nodefile.write_file", side_effect=fail_legacy_target):
        with mock.patch("osk.write._clean_summary", side_effect=lambda s, raw_summary=False: s):
            pend_leg = mcp_server.create_node(
                title="LegacyPadSummary", summary=padded, body="구버전 증류 본문",
                drafter="fable-5", space="00_Scope/W1", distill=legacy_dist)
    j_leg = distillation._load(VAULT, "k-legacy-pad-sum")
    assert j_leg is not None
    j_leg.pop("summary_stripped", None)
    distillation._save(VAULT, j_leg)
    # 현행 arg_model 검증 + 동일 요청 재시도 시 결속과 예약 바이트가 모두 일치하며 완료되어야 한다
    val_leg = c_model.model_validate({
        "title": "LegacyPadSummary", "summary": padded, "body": "구버전 증류 본문",
        "drafter": "fable-5", "space": "00_Scope/W1", "distill": legacy_dist,
    })
    retry_leg = mcp_server.create_node(
        title=val_leg.title, summary=val_leg.summary, body=val_leg.body,
        drafter=val_leg.drafter, space=val_leg.space, distill=val_leg.distill)
    check("구버전 공백 포함 summary 증류 저널의 동일 요청 재시도가 결속·바이트 호환으로 완료됨",
          pend_leg.get("ok") is False and val_leg.summary == padded
          and retry_leg.get("ok") is True and retry_leg["distillation"]["status"] == "complete",
          (pend_leg, retry_leg))


def test_common3_zero_byte_defenses_and_summary() -> None:
    tools = mcp_server.mcp._tool_manager._tools
    pub = {t["name"]: t for t in mcp_server.published_tools()}

    # 1) 전 14도구 session 수용 + SkipJsonSchema 도구는 스키마 비노출 + 미지 인자 거부
    minimal_args = {
        "search": {"query": "q"},
        "read_node": {"name": "W1"},
        "read_cited": {},
        "overview": {},
        "run_validators": {},
        "create_node": {"title": "T", "summary": "S", "body": "B", "drafter": "fable-5"},
        "update_node": {"name": "W1"},
        "rename_node": {"old_title": "A", "new_title": "B"},
        "move_nodes": {"names": ["A"], "dest_space": "00_Scope/W2"},
        "move_cluster": {"name": "Sub", "dest_parent": "00_Scope/W2"},
        "delete_node": {"name": "A", "expect_hash": "sha256:0"},
        "record_candidate": {"type": "duplication", "nodes": ["A", "B"]},
        "cite_round": {"conversation": "claude/x"},
        "scope_memory": {"session": "s"},
    }
    public_session_tools = {"search", "overview", "create_node", "scope_memory"}
    all_accept_session = True
    all_hide_skip_session = True
    all_forbid_extra = True
    for name, base_args in minimal_args.items():
        model = tools[name].fn_metadata.arg_model
        try:
            model.model_validate({**base_args, "session": "proj-sess"})
        except Exception:
            all_accept_session = False
        if name not in public_session_tools and "session" in pub[name]["inputSchema"]["properties"]:
            all_hide_skip_session = False
        try:
            model.model_validate({**base_args, "bogus_unknown_arg": 1})
            all_forbid_extra = False
        except Exception:
            pass
    check("전 14도구 session 수용 · 비공식 도구는 스키마 비노출(0바이트) · 미지 인자 거부 유지",
          len(tools) == 14 and all_accept_session and all_hide_skip_session and all_forbid_extra)

    # 2) update_node.name / move_cluster.name id 별칭, move_nodes.names 단일 문자열 배열 변환
    u_model = tools["update_node"].fn_metadata.arg_model
    mc_model = tools["move_cluster"].fn_metadata.arg_model
    mn_model = tools["move_nodes"].fn_metadata.arg_model
    u_v = u_model.model_validate({"id": "260801-hub1-0001", "summary": "  정리된 요약 \n ", "session": "s"})
    mc_v = mc_model.model_validate({"id": "260801-sub1-0002", "dest_parent": "00_Scope/W2"})
    mn_v = mn_model.model_validate({"names": "SingleNode", "dest_space": "00_Scope/W2"})
    check("update_node·move_cluster id 별칭 · move_nodes 단일 문자열 배열 변환",
          u_v.name == "260801-hub1-0001" and u_v.summary == "  정리된 요약 \n "
          and mc_v.name == "260801-sub1-0002" and mn_v.names == ["SingleNode"])

    # 3) summary 앞뒤 공백·개행 strip으로 정확히 80자는 통과, 80자 초과는 현재 글자 수 보고
    s80 = "가" * 80
    c_model = tools["create_node"].fn_metadata.arg_model
    c_v80 = c_model.model_validate({"title": "Sum80", "summary": f"  \n{s80}\n  ", "body": "본문", "drafter": "fable-5"})
    c_res80 = mcp_server.create_node(title="Sum80", summary=c_v80.summary, body="본문", drafter="fable-5", space="00_Scope/W1")
    check("앞뒤 공백 포함 84자(실제 80자) summary는 strip 후 정상 생성",
          c_res80.get("ok") is True and contract.parse(ROOT / c_res80["path"]).meta["summary"] == s80, c_res80)

    s85 = "나" * 85
    c_v85 = c_model.model_validate({"title": "Sum85", "summary": f"  {s85}\n", "body": "본문", "drafter": "fable-5"})
    c_res85 = mcp_server.create_node(title="Sum85", summary=c_v85.summary, body="본문", drafter="fable-5", space="00_Scope/W1")
    check("80자 초과 summary 거부 메시지에 현재 글자 수(85자) 포함",
          c_res85.get("ok") is False and any("85 characters" in v and "80" in v for v in c_res85["violations"]), c_res85)

    u_v83 = u_model.model_validate({"name": "Sum80", "summary": "  " + "다" * 83 + "\n"})
    u_res83 = mcp_server.update_node(name="Sum80", summary=u_v83.summary)
    check("update_node 80자 초과 summary 거부 메시지에도 현재 글자 수(83자) 포함",
          u_res83.get("ok") is False and any("83 characters" in v and "80" in v for v in u_res83["violations"]), u_res83)

    # 4) create_node 독스트링 첫머리 확인
    check("create_node 독스트링 첫머리에 `Run search first.` 명시",
          pub["create_node"]["description"].startswith("Run search first."),
          pub["create_node"]["description"][:40])


def test_common4_read_node_tolerant_quote_view() -> None:
    body = (
        "# 개요\n\n"
        "핵심   결정:\n  항목 A   세부  설명이다.\n\n"
        "## 첫째 반복\n\n"
        "반복   문구 여기 1번.\n\n"
        "## 둘째 반복\n\n"
        "반복\n문구 여기 2번.\n"
    )
    cr = write.create_node(VAULT, "ViewTolNode", "열람 관용 시험", body, "fable-5", space="00_Scope/W1")
    check("부분 열람 시험 노드 생성", cr["ok"])

    # 1) 연속 공백·줄바꿈 차이가 있어도 위치를 찾고, 반환 body는 원문 바이트 그대로(old_text 직결)
    r_norm = mcp_server.read_node(name="ViewTolNode", view="핵심 결정: 항목 A 세부 설명이다.")
    check("공백·줄바꿈 차이 인용을 정규화 탐색해 원문 바이트 그대로 반환",
          "error" not in r_norm and r_norm.get("normalized_match") is True
          and "핵심   결정:\n  항목 A   세부  설명이다." in r_norm.get("body", ""), r_norm)
    up = mcp_server.update_node(
        name="ViewTolNode", old_text=r_norm["body"],
        new_text=r_norm["body"].replace("항목 A", "항목 A-수정"))
    check("정규화 탐색으로 돌려받은 원문 body를 update_node.old_text에 바로 사용 성공",
          up.get("ok") is True and "항목 A-수정" in contract.parse(ROOT / cr["path"]).body, up)

    # 2) 다중 일치(2~5곳): views + matches(구간과 짧은 미리보기) 반환
    r_multi = mcp_server.read_node(name="ViewTolNode", view="반복 문구 여기")
    matches = r_multi.get("matches", [])
    check("다중 일치 시 각 구간의 시작:끝 범위와 짧은 미리보기 반환",
          "error" in r_multi and len(matches) == 2
          and all(":" in m["view"] and m["preview"] for m in matches)
          and "1번" in matches[0]["preview"] and "2번" in matches[1]["preview"], r_multi)

    # 3) 불일치 시 목차(outline) 동봉
    r_miss = mcp_server.read_node(name="ViewTolNode", view="전혀 존재하지 않는 문장")
    outline = r_miss.get("outline", {})
    titles = [h["title"] for h in outline.get("headings", [])]
    check("불일치 시 outline(목차·구간) 함께 동봉",
          "error" in r_miss and r_miss.get("views") == []
          and {"개요", "첫째 반복", "둘째 반복"} <= set(titles), r_miss)


def test_decision1_read_cited_ref_through_and_range() -> None:
    _, st = _setup_tracked_talk("talk-rc-01", [
        ("결정 알파 질문", "결정 알파 답변 " + ("X" * 1200)),
        ("결정 베타 질문", "결정 베타 답변 " + ("Y" * 1200)),
    ])
    native_ref = st["pending_refs"][0]
    through = st["through"]
    cited = mcp_server.cite_round(conversation="claude/talk-rc-01", quote="결정 알파 질문")
    cited2 = mcp_server.cite_round(conversation="claude/talk-rc-01", quote="결정 베타 질문")
    check("read_cited 시험용 인용 생성", cited.get("ok") is True and cited2.get("ok") is True, (cited, cited2))

    # 1) 독스트링 첫 줄 명시 확인
    pub = {t["name"]: t for t in mcp_server.published_tools()}
    first_line = pub["read_cited"]["description"].splitlines()[0]
    check("read_cited 독스트링 첫 줄에 `ref=단건, conversation+through=검토 범위` 명시",
          "ref=path#N" in first_line and "Range: conversation+through" in first_line, first_line)

    # 2) 유효 단건 좌표(native:..., round_ref #N, 짧은 coordinate #N) + through 동시 전달 관용 처리
    r_nat = mcp_server.read_cited(ref=native_ref, through=through)
    check("read_cited(ref=native:..., through=...) 관용 무시 및 ignored=['through'] 표시",
          r_nat.get("ok") is True and r_nat.get("ignored") == ["through"]
          and r_nat.get("ref") == native_ref, r_nat)

    r_round = mcp_server.read_cited(ref=cited["round_ref"], through=through)
    check("read_cited(ref=<경로>#N, through=...) 관용 무시 및 ignored=['through'] 표시",
          r_round.get("ok") is True and r_round.get("ignored") == ["through"], r_round)

    r_coord = mcp_server.read_cited(ref=cited["coordinate"], through=through)
    check("read_cited(ref=<짧은좌표>#N, through=...) 관용 무시 및 ignored=['through'] 표시",
          r_coord.get("ok") is True and r_coord.get("ignored") == ["through"], r_coord)

    # 3) view=None 전달 시 기본 review로 처리 (arg_model + 단건 + 범위)
    rc_model = mcp_server.mcp._tool_manager._tools["read_cited"].fn_metadata.arg_model
    rc_v = rc_model.model_validate({"ref": native_ref, "view": None, "through": through, "session": "s"})
    check("read_cited arg_model이 view=None과 숨김 session 수용", rc_v.view is None and rc_v.session == "s")
    r_vnone = mcp_server.read_cited(ref=native_ref, view=None)
    r_range_vnone = mcp_server.read_cited(conversation="talk-rc-01", through=through, view=None)
    check("view=None 전달 시 단건·범위 모두 review로 정상 처리",
          r_vnone.get("ok") is True and r_vnone.get("view") == "review"
          and r_range_vnone.get("ok") is True and len(r_range_vnone.get("turns", [])) == 2,
          (r_vnone, r_range_vnone))

    # 4) 모호한 조합은 양방향 안내로 거부
    ambig_cases = [
        ("ref에 대화 ID + through", dict(ref="claude/talk-rc-01", through=through)),
        ("ref에 맨 대화 ID + through", dict(ref="talk-rc-01", through=through)),
        ("ref에 #N 없는 기록 경로 + through", dict(ref=cited["path"], through=through)),
        ("ref에 복수 라운드 #1–2 + through", dict(ref=f"{cited['path']}#1–2", through=through)),
        ("ref에 복수 라운드 #1-2 + through", dict(ref=f"{cited['path']}#1-2", through=through)),
        ("ref에 짧은 복수 좌표 #1–2 + through", dict(ref=f"{cited['coordinate'].split('#')[0]}#1–2", through=through)),
        ("ref + conversation + through 동시", dict(ref=native_ref, conversation="claude/talk-rc-01", through=through)),
        ("conversation 단독(through 없음)", dict(conversation="claude/talk-rc-01")),
        ("through 단독(ref/conversation 없음)", dict(through=through)),
    ]
    for label, kw in ambig_cases:
        res = mcp_server.read_cited(**kw)
        msg = "\n".join(res.get("violations", []))
        check(f"모호 조합 양방향 거부 ({label})",
              res.get("ok") is False and "To recall one item, pass ref without through" in msg and "For a review range, pass conversation and through without ref" in msg,
              res)

    # 5) 범위 분기 view=full 거부 및 query·max_chars 경계값(200·399·400·500) 처리
    r_full = mcp_server.read_cited(conversation="claude/talk-rc-01", through=through, view="full")
    check("범위 분기 view=full 거부 문구에 view=review·query·max_chars 안내 일치",
          r_full.get("ok") is False and any("view=review" in v and "query" in v for v in r_full["violations"]),
          r_full)
    for lim in (200, 399, 400):
        r_lim = mcp_server.read_cited(conversation="claude/talk-rc-01", through=through, max_chars=lim)
        max_seen = max((len(t.get("text", "")) for t in r_lim.get("turns", [])), default=0)
        check(f"범위 분기 max_chars={lim} 요청 예산 비초과",
              r_lim.get("ok") is True and len(r_lim.get("turns", [])) == 2 and max_seen <= lim,
              (lim, max_seen, r_lim))
    r_too_small = mcp_server._guard(conversation_cite.read_review, VAULT, "claude/talk-rc-01", through, None, 199)
    check("범위 분기 max_chars=199 미만 거부", r_too_small.get("ok") is False, r_too_small)
    r_query = mcp_server.read_cited(conversation="claude/talk-rc-01", through=through, query="알파")
    check("범위 분기 query 필터 동작",
          r_query.get("ok") is True and any("알파" in t.get("text", "") for t in r_query["turns"]), r_query)


def test_decision4a_single_edit_and_schema_budget() -> None:
    pub = {t["name"]: t for t in mcp_server.published_tools()}
    up_schema = pub["update_node"]["inputSchema"]
    props = up_schema["properties"]
    check("update_node 단일 old_text/new_text 유지 및 edits 비도입",
          "old_text" in props and "new_text" in props and "edits" not in props)
    check("update_node Edges $defs 공용화 및 $ref 적용",
          "Edges" in up_schema.get("$defs", {})
          and props["add_edges"] == {"$ref": "#/$defs/Edges"}
          and props["remove_edges"] == {"$ref": "#/$defs/Edges"}, up_schema)

    errs = validate.surface_lint(VAULT, mcp_server.published_tools)
    cost = validate._last_surface_cost
    check("SCHEMA_BUDGET=8000 유지 및 압축으로 안전 여유분(>=200자) 확보",
          not errs and validate.SCHEMA_BUDGET == 8000 and cost["total"] <= 7800,
          (errs, cost))

    u_model = mcp_server.mcp._tool_manager._tools["update_node"].fn_metadata.arg_model
    v_edges = u_model.model_validate({
        "name": "W1", "add_edges": {"derived-from": "ErgoSrc"}, "remove_edges": None,
    })
    check("update_node $defs.Edges 압축 후 실제 dict/None 인자 검증 정상",
          v_edges.add_edges == {"derived-from": "ErgoSrc"} and v_edges.remove_edges is None)


def test_issue455_normalization_batch_errors_and_cli_help() -> None:
    from osk import cli_parser, evidence
    from osk.harness import runs as hook_runs

    tools = mcp_server.mcp._tool_manager._tools
    pub = {t["name"]: t for t in mcp_server.published_tools()}

    # 1) Drafter auto-normalization (trim + lowercase) while keeping schema pattern & harness rejection
    c_model = tools["create_node"].fn_metadata.arg_model
    check("create_node.drafter JSON 스키마 pattern 유지",
          "pattern" in pub["create_node"]["inputSchema"]["properties"]["drafter"])
    v_dr = c_model.model_validate({
        "title": "DrafterNorm", "summary": "정규화 시험", "body": "본문", "drafter": "  GPT-5.6-Sol \n",
    })
    r_dr = mcp_server.create_node(
        title=v_dr.title, summary=v_dr.summary, body=v_dr.body, drafter=v_dr.drafter, space="00_Scope/W1")
    check("대문자·공백 drafter 자동 소문자 정규화 후 생성 성공",
          r_dr.get("ok") is True and contract.parse(ROOT / r_dr["path"]).meta["drafter"] == "gpt-5.6-sol", r_dr)

    v_har = c_model.model_validate({
        "title": "DrafterHarness", "summary": "하네스 거부", "body": "본문", "drafter": "Claude",
    })
    r_har = mcp_server.create_node(
        title=v_har.title, summary=v_har.summary, body=v_har.body, drafter=v_har.drafter, space="00_Scope/W1")
    check("대문자 하네스명(Claude)은 정규화 후에도 하네스명 거부 유지",
          r_har.get("ok") is False and any("harness name" in v for v in r_har.get("violations", [])), r_har)

    # 2) cite_round observation_line template + distill.sources short coordinate auto-resolution
    cited = mcp_server.cite_round(conversation="claude/talk-bare-01", quote="첫 질문 알파")
    obs_line = cited.get("observation_line", "")
    check("cite_round가 evidence.LINE 형식의 복사 가능한 observation_line 반환",
          cited.get("ok") is True and bool(evidence.LINE.match(obs_line)) and cited["coordinate"] in obs_line, cited)

    r_coord = mcp_server.create_node(
        title="ShortCoordDistill", summary="짧은 좌표 증류",
        body=f"핵심 결론.\n\n# 관측\n\n{obs_line.replace('<보인 것>', '첫 질문 확인')}",
        drafter="Claude-Sonnet-5-5", space="00_Scope/W1",
        distill={"key": "k-short-coord-455", "sources": [cited["coordinate"]]})
    check("distill.sources에 cite_round의 짧은 coordinate 전달 시 자동 해소 및 증류 완료",
          r_coord.get("ok") is True and r_coord["distillation"]["status"] == "complete"
          and contract.parse(ROOT / r_coord["path"]).meta["drafter"] == "claude-sonnet-5-5", r_coord)

    # 3) Batch validation (fail-all, not fail-one) on create_node + distill
    r_batch = mcp_server.create_node(
        title="BatchCreateFail", summary="가" * 90,
        body="주장\n\n# 관측\n- 2026-12-03 | bad | 지지 - wrong sep",
        drafter="Claude", space="00_Scope/W1",
        edges={"derived-from": "https://example.com"},
        distill={"key": "k-batch-455", "sources": ["NoSuchSrcA", "native:claude:talk-bare-01:u-1", cited["coordinate"]]})
    bv = "\n".join(r_batch.get("violations", []))
    check("create_node+distill 다중 위반을 1회 호출에 일괄 반환(파일·저널 미생성)",
          r_batch.get("ok") is False
          and "sources[0]" in bv and "sources[1]" in bv
          and "harness name" in bv and "90 characters" in bv
          and "Malformed observation line" in bv and "derived-from accepts only nodes" in bv
          and not (ROOT / "00_Scope/W1/BatchCreateFail.md").exists()
          and distillation._load(VAULT, "k-batch-455") is None, r_batch)

    # 4) Batch validation on update_node (missing expect_hash + long summary + malformed obs + bad edge)
    r_ubatch = mcp_server.update_node(
        name="DrafterNorm",
        body="새 본문\n\n# 관측\n- bad obs line",
        summary="나" * 88,
        add_edges={"derived-from": "https://example.com"})
    ubv = "\n".join(r_ubatch.get("violations", []))
    check("update_node 다중 위반을 1회 호출에 일괄 반환",
          r_ubatch.get("ok") is False
          and "hash" in ubv and "88 characters" in ubv
          and "Malformed observation line" in ubv and "derived-from accepts only nodes" in ubv, r_ubatch)

    # 5) Guidance clarity, CLI --help layering, and strict doctor overview semantics
    check("MCP 도구 설명 명확화(read_node / search / observation_line)",
          "read_node" in pub["search"]["description"]
          and "search" in pub["overview"]["description"]
          and "observation_line" in pub["cite_round"]["description"])
    check("스키마를 생략한 안내에도 요약 상한과 원본 참조가 보인다",
          all("80 chars" in pub[name]["description"] for name in ("create_node", "update_node"))
          and "native ref" in pub["cite_round"]["description"])
    help_txt = cli_parser.build_parser().format_help()
    commands = validate.cli_commands()[1]
    check("osk --help 4계층 안내와 개발자판을 포함한 63개 명령 확인",
          all(lbl in help_txt for lbl in ("Everyday commands", "Protection & governance", "Workflow & automation", "Migration & maintenance"))
          and "display" in help_txt.split("Everyday commands", 1)[1].split("Protection & governance", 1)[0]
          and "developer" in help_txt.split("Workflow & automation", 1)[1].split("Migration & maintenance", 1)[0]
          and len(commands) == 63 and "growth takeover" in commands and "display" in commands and "fork unseal" in commands
          and "developer report" in commands)
    # search(session=...) must NOT record overview delivery for doctor
    sess_key = "read-only-no-ov-455"
    hook_runs.record_run(VAULT, "claude", "start", sess_key)
    mcp_server.search("DrafterNorm", session=sess_key)
    ov_after_search = hook_runs.read(VAULT).get("overview", {})
    check("search(session=...) 호출이 doctor overview 전달 기록을 오염시키지 않음",
          sess_key not in ov_after_search, ov_after_search)


def _snapshot_vault_side_effects(v: Vault, extra_files: list[Path], seen: dict) -> dict:
    from osk import cluster_gate, distillation_store
    ack_p = cluster_gate._ack_file(v)
    ledger_dir = v.ledger
    ledgers = {}
    if ledger_dir.is_dir():
        for p in sorted(ledger_dir.rglob("*")):
            if p.is_file():
                ledgers[p.relative_to(ledger_dir).as_posix()] = p.read_bytes()
    jobs = {p.name: p.read_bytes() for p, _job in distillation_store.iter_jobs(v)}
    dirs = sorted(p.relative_to(v.root).as_posix() for p in (v.root / v.scope).rglob("*") if p.is_dir())
    files = {p.relative_to(v.root).as_posix(): (p.read_bytes() if p.is_file() else None) for p in extra_files}
    return {
        "files": files, "dirs": dirs,
        "ack": ack_p.read_bytes() if ack_p.is_file() else None,
        "ledgers": ledgers, "jobs": jobs, "seen": dict(seen),
    }


def test_p0_refused_side_effects_and_create_overwrite_guard() -> None:
    from osk import core, distillation_store, nodefile, rechecks

    with tempfile.TemporaryDirectory(prefix="osk-p0-sidefx-") as d:
        (Path(d) / ".git").mkdir()
        v = Vault.open(d)
        w1 = v.root / v.scope / "W1"
        w1.mkdir(parents=True, exist_ok=True)
        (v.root / "_cited/.records").mkdir(parents=True, exist_ok=True)
        hub = w1 / "W1.md"
        src = w1 / "Src.md"
        child = w1 / "Child.md"
        hub.write_text(_node("260801-hub9-0001", "W1 허브", "# W1\n\n- [[Src]]\n- [[Child]]"), encoding="utf-8")
        src.write_text(_node("260801-src9-0002", "원본", "초기 내용 v1"), encoding="utf-8")

        # Create a real cited round with known turn_date so sync_round_dates reverts an observation-date-only anchor edit.
        talk = Path(d) / "claude-p0-talk.jsonl"
        talk.write_text(_claude_jsonl("p0-talk", [("기준 결정이다", "확인했습니다")]), encoding="utf-8")
        conversation_capture.capture(v, "claude", "p0-talk", str(talk), "repo/p0", "00_Scope/W1")
        cited = conversation_cite.cite(v, "claude/p0-talk", quote="기준 결정이다")
        tdate = cited["turn_date"]
        obs_orig = f"- {tdate} · `{cited['coordinate']}` — 기준 확인"
        child.write_text(
            f'---\nid: "260801-chd9-0003"\ncreated: "2026-08-01 09:00 (KST)"\n'
            f'updated: "2026-08-01 09:00 (KST)"\nauthor: "agent"\ndrafter: "fable-5"\n'
            f'summary: "하위 노드"\nderived-from: "[[Src]]"\n---\n\n초기 하위 본문\n\n# 관측\n\n{obs_orig}\n',
            encoding="utf-8",
        )
        # Note: NO recheck baseline exists yet in `v`!
        seen = {"260801-chd9-0003": rechecks.state(child.read_bytes())}
        tracked = [hub, src, child]

        # 1) Refused update_node (CAS mismatch) with rechecked -> zero side effects (including NO _baseline!).
        before = _snapshot_vault_side_effects(v, tracked, seen)
        r_cas = mcp_server._guard(
            write.update_node, v, "Child", body="새 본문", expect_hash="sha256:wrong",
            rechecked=["Src"], _seen=seen)
        after = _snapshot_vault_side_effects(v, tracked, seen)
        check("CAS 실패 update_node+rechecked가 기준선·대장·파일·_SEEN에 부작용 없음",
              r_cas.get("ok") is False and after == before, (r_cas, before, after))

        # 2) Refused distill update_node (bad source) with rechecked -> zero side effects.
        before = _snapshot_vault_side_effects(v, tracked, seen)
        r_dsrc = mcp_server._guard(
            distillation.update_node, v, {"key": "k-p0-badsrc", "sources": ["NoSuchSrc"]},
            name="Child", old_text="초기 하위 본문", new_text="수정 하위 본문",
            rechecked=["Src"], _seen=seen)
        after = _snapshot_vault_side_effects(v, tracked, seen)
        check("출처 오류 distill update_node+rechecked가 기준선·대장·저널·파일에 부작용 없음",
              r_dsrc.get("ok") is False and after == before, (r_dsrc, before, after))

        # 3) Distill update_node whose anchor edit only alters observation date (reverted by sync_round_dates)
        #    combined with rechecked -> must FAIL cleanly with ZERO recheck completion or baseline write!
        # First create baseline AFTER updating Src in a separate check? No, keep baseline absent first,
        # AND also verify when a recheck IS pending!
        before = _snapshot_vault_side_effects(v, tracked, seen)
        obs_wrong_day = f"- 2026-09-09 · `{cited['coordinate']}` — 기준 확인"
        r_noop_d = mcp_server._guard(
            distillation.update_node, v, {"key": "k-p0-noop", "sources": [cited["coordinate"]]},
            name="Child", old_text=obs_orig, new_text=obs_wrong_day,
            rechecked=["Src"], _seen=seen)
        after = _snapshot_vault_side_effects(v, tracked, seen)
        check("날짜 보정으로 무변경이 된 distill update_node+rechecked가 부작용 없이 실패",
              r_noop_d.get("ok") is False
              and any("changed main_prose" in m for m in r_noop_d.get("violations", []))
              and after == before, (r_noop_d, before, after))

        # Now actually establish a pending recheck (edit Src), confirm failed distill no_change does NOT close it,
        # while ordinary update_node(rechecked=["Src"]) DOES close it!
        r_src = write.update_node(v, "Src", old_text="초기 내용 v1", new_text="변경된 내용 v2")
        check("전제: Src 갱신 성공", r_src.get("ok") is True, r_src)
        # Verify pending recheck actually exists before ordinary no-change completion,
        # stays pending after failed distill no_change, and ACTUALLY closes after ordinary update_node!
        from osk import graph as _graph
        pend_before = [p["node"] for p in rechecks.candidates(v, _graph.Index(v))[0]]
        check("전제: Child가 pending recheck 목록에 존재", "Child" in pend_before, pend_before)
        before_rc = _snapshot_vault_side_effects(v, tracked, seen)
        r_noop_d2 = mcp_server._guard(
            distillation.update_node, v, {"key": "k-p0-noop2", "sources": [cited["coordinate"]]},
            name="Child", old_text=obs_orig, new_text=obs_wrong_day,
            rechecked=["Src"], _seen=seen)
        after_rc = _snapshot_vault_side_effects(v, tracked, seen)
        check("대기 중 recheck가 있어도 무변경 distill 실패가 recheck를 완료하지 않음",
              r_noop_d2.get("ok") is False and after_rc == before_rc, (r_noop_d2, before_rc, after_rc))
        r_ord_rc = write.update_node(v, "Child", rechecked=["Src"], _seen=seen)
        pend_after = [p["node"] for p in rechecks.candidates(v, _graph.Index(v))[0]]
        check("일반 무변경 update_node(rechecked=...)가 실제로 대기 쌍을 완료 닫음",
              r_ord_rc.get("ok") is True and r_ord_rc.get("no_change") is True
              and "Child" not in pend_after, (r_ord_rc, pend_after))

        # 4) Rejected sub-cluster creation (non-hub first node) leaves ZERO empty directory!
        before_sub = _snapshot_vault_side_effects(v, tracked, seen)
        r_sub = mcp_server._guard(
            write.create_node, v, "NotSubHub", "하위 거부", "본문", "fable-5", space="00_Scope/W1/SubBad")
        after_sub = _snapshot_vault_side_effects(v, tracked, seen)
        check("실패할 하위 군집 생성이 빈 디렉터리를 남기지 않음",
              r_sub.get("ok") is False and not (w1 / "SubBad").exists() and after_sub == before_sub,
              (r_sub, after_sub["dirs"]))

        # 4b) R2 Medium #6a: destination path occupied by regular file is rejected BEFORE ACK.
        file_dest = v.root / v.scope / "FileNotDir"
        file_dest.write_text("regular file", encoding="utf-8")
        before_f = _snapshot_vault_side_effects(v, tracked, seen)
        r_fdest = mcp_server._guard(
            write.create_node, v, "FileNotDir", "파일 경로 거부", "본문", "fable-5", space="00_Scope/FileNotDir")
        after_f = _snapshot_vault_side_effects(v, tracked, seen)
        check("착지 경로가 일반 파일이면 ACK를 기록하지 않고 거부",
              r_fdest.get("ok") is False and after_f["ack"] == before_f["ack"], (r_fdest, after_f["ack"]))
        file_dest.unlink()

        # 4c) R2 Medium #6b: directory appears concurrently after _collect_create_validation -> _check_cluster_entry still runs!
        mid_dir = v.root / v.scope / "MidAppear"
        orig_collect = write._collect_create_validation
        def appear_dir_after_collect(*a, **kw):
            res = orig_collect(*a, **kw)
            mid_dir.mkdir(parents=True, exist_ok=True)
            return res
        with mock.patch.object(write, "_collect_create_validation", side_effect=appear_dir_after_collect):
            r_mid = mcp_server._guard(
                write.create_node, v, "NotMidHub", "중간 출현", "본문", "fable-5", space="00_Scope/MidAppear")
        check("검사 도중 디렉터리 출현 시에도 _check_cluster_entry가 kind·허브 규칙을 확정",
              r_mid.get("ok") is False and any("hub node" in m for m in r_mid.get("violations", [])), r_mid)

        # 4d) R3 Item ⑤: existing sub-cluster vanishes after validation and is recreated by new_cluster_gate ->
        #     hub rule MUST still reject a non-hub first node even though `kind` was already set!
        vanish_dir = w1 / "VanishSub"
        vanish_dir.mkdir(parents=True, exist_ok=True)
        (vanish_dir / "VanishSub.md").write_text(_node("260801-van9-0001", "사라질 허브", "# VanishSub"), encoding="utf-8")
        def vanish_after_collect(*a, **kw):
            res = orig_collect(*a, **kw)
            import shutil
            shutil.rmtree(vanish_dir)
            return res
        with mock.patch.object(write, "_collect_create_validation", side_effect=vanish_after_collect):
            r_van = mcp_server._guard(
                write.create_node, v, "ChildOfVanished", "재생성 우회 방어", "본문", "fable-5", space="00_Scope/W1/VanishSub")
        check("군집이 중간에 사라져 관문이 재생성해도 첫 노드 허브 규칙이 우회되지 않음",
              r_van.get("ok") is False and any("hub node" in m for m in r_van.get("violations", [])), r_van)

        # 4e) R4 Item 2: Existing sub-cluster vanishes AFTER create_node_locked passes cluster check
        #     (during _baseline) -> atomic_create(create_parents=False) MUST NOT silently recreate parent dir!
        vanish_late = w1 / "VanishLate"
        vanish_late.mkdir(parents=True, exist_ok=True)
        (vanish_late / "VanishLate.md").write_text(
            _node("260801-van9-0002", "늦게 사라질 허브", "# VanishLate"), encoding="utf-8")
        orig_base_v = write._baseline
        def vanish_during_baseline(vault_arg, idx_arg):
            import shutil
            if vanish_late.exists():
                shutil.rmtree(vanish_late)
            return orig_base_v(vault_arg, idx_arg)
        with mock.patch.object(write, "_baseline", side_effect=vanish_during_baseline):
            r_vlate = mcp_server._guard(
                write.create_node, v, "ChildLateVanish", "늦은 소멸 방어", "본문", "fable-5",
                space="00_Scope/W1/VanishLate")
        check("군집 검사 뒤 _baseline 중 디렉터리가 사라져도 atomic_create가 재생성하지 않고 거부",
              r_vlate.get("ok") is False and not vanish_late.exists(), (r_vlate, vanish_late.exists()))

        # 4f) R5 Item 1: Existing sub-cluster is replaced with an EMPTY directory during _baseline ->
        #     _create_node_bytes MUST re-check first-node hub rule and reject non-hub child!
        swap_dir = w1 / "SwapEmpty"
        swap_dir.mkdir(parents=True, exist_ok=True)
        (swap_dir / "SwapEmpty.md").write_text(
            _node("260801-swp9-0001", "교체될 허브", "# SwapEmpty"), encoding="utf-8")
        def swap_for_empty_during_baseline(vault_arg, idx_arg):
            import shutil
            shutil.rmtree(swap_dir)
            swap_dir.mkdir(parents=True, exist_ok=True)
            return orig_base_v(vault_arg, idx_arg)
        with mock.patch.object(write, "_baseline", side_effect=swap_for_empty_during_baseline):
            r_swap = mcp_server._guard(
                write.create_node, v, "ChildInSwappedEmpty", "빈 디렉터리 교체 방어", "본문", "fable-5",
                space="00_Scope/W1/SwapEmpty")
        check("검사 뒤 _baseline 중 군집이 빈 디렉터리로 교체돼도 일반 노드가 첫 노드로 설치되지 않음",
              r_swap.get("ok") is False
              and any("hub node" in m for m in r_swap.get("violations", []))
              and not (swap_dir / "ChildInSwappedEmpty.md").exists(), r_swap)

        # 5) P0-3 & R3 Item ③: External file appears concurrently; atomic_create without hard links fails cleanly before touching path!
        race_path = w1 / "RaceCreate.md"
        ext_bytes = b"EXTERNAL USER FILE MUST SURVIVE\n"
        orig_prepare = distillation._Distilling.prepare
        def appear_before_prepare(self, path, data):
            if path == race_path and not race_path.exists():
                race_path.write_bytes(ext_bytes)
            return orig_prepare(self, path, data)
        with mock.patch.object(distillation._Distilling, "prepare", appear_before_prepare):
            r_race = mcp_server._guard(
                distillation.create_node, v, {"key": "k-p0-race", "sources": [cited["coordinate"]]},
                title="RaceCreate", summary="경합 방어",
                body=f"핵심 내용.\n\n# 관측\n\n{obs_orig}", drafter="fable-5", space="00_Scope/W1")
        check("증류 create prepare 직전 외부 파일 출현 시 덮어쓰지 않고 저널 미생성",
              r_race.get("ok") is False
              and any("target changed before write" in m for m in r_race.get("violations", []))
              and race_path.read_bytes() == ext_bytes
              and distillation._load(v, "k-p0-race") is None, r_race)

        # Plain create_node atomic_create also refuses overwriting a concurrently appeared file.
        race2 = w1 / "RacePlain.md"
        orig_base = write._baseline
        def appear_before_create(vault_arg, idx_arg):
            if not race2.exists():
                race2.write_bytes(ext_bytes)
            return orig_base(vault_arg, idx_arg)
        with mock.patch.object(write, "_baseline", side_effect=appear_before_create):
            r_race2 = mcp_server._guard(
                write.create_node, v, "RacePlain", "경합 방어2", "본문", "fable-5", space="00_Scope/W1")
        check("일반 create_node도 쓰기 직전 출현 파일을 덮어쓰지 않음",
              r_race2.get("ok") is False and race2.read_bytes() == ext_bytes, r_race2)

        # R3 Item ③: Real atomic_create (os.link) + hardlink-unsupported FS fails BEFORE creating partial/empty file.
        real_exist = w1 / "RealExist.md"
        real_exist.write_bytes(ext_bytes)
        real_fresh = w1 / "RealFresh.md"
        real_existed_err = False
        try:
            core.atomic_create(real_exist, b"MUST NOT OVERWRITE")
        except FileExistsError:
            real_existed_err = True
        core.atomic_create(real_fresh, b"COMPLETE ATOMIC")
        check("실제 atomic_create가 기존 파일은 보존하고 신규 파일은 완전한 바이트로 생성",
              real_existed_err and real_exist.read_bytes() == ext_bytes
              and real_fresh.read_bytes() == b"COMPLETE ATOMIC")

        nolink_existing = w1 / "NoLinkExist.md"
        nolink_existing.write_bytes(ext_bytes)
        nolink_fresh = w1 / "NoLinkFresh.md"
        with mock.patch.object(core.os, "link", side_effect=NotImplementedError("no hardlinks")):
            nl_exist_err, nl_fresh_err = False, False
            try:
                core.atomic_create(nolink_existing, b"MUST NOT OVERWRITE")
            except OSError:
                nl_exist_err = True
            try:
                core.atomic_create(nolink_fresh, b"MUST NOT LEAVE PARTIAL")
            except OSError:
                nl_fresh_err = True
        check("하드링크 미지원 분기가 기존 파일을 보존하고 최종 경로에 빈·불완전 파일을 남기지 않음",
              nl_exist_err and nl_fresh_err and nolink_existing.read_bytes() == ext_bytes
              and not nolink_fresh.exists(), (nl_exist_err, nl_fresh_err, nolink_fresh.exists()))

        # R3 Item ①: External edit H2 injected (a) during ordinary update validation (before _commit_update_bytes)
        #            and (b) right after tmp fsync, immediately before os.replace -> H2 MUST survive in BOTH cases!
        ext_h2_a = child.read_text(encoding="utf-8") + "\n외부 편집 H2-A (검증 중)\n"
        orig_val_bytes = write._validate_update_bytes
        def external_edit_during_val(*a, **kw):
            res = orig_val_bytes(*a, **kw)
            child.write_text(ext_h2_a, encoding="utf-8")
            return res
        with mock.patch.object(write, "_validate_update_bytes", side_effect=external_edit_during_val):
            r_h2_a = mcp_server._guard(
                write.update_node, v, "Child", old_text="초기 하위 본문", new_text="일반 수정 시도")
        check("일반 update의 검증 도중 외부 편집 H2-A가 발생하면 덮어쓰지 않음",
              r_h2_a.get("ok") is False and child.read_text(encoding="utf-8") == ext_h2_a, r_h2_a)

        # (b) R4 Item 1: External edit H2 between _locate_update_node and prepare() on distill update ->
        #     must preserve H2 AND NOT save any journal with before_hash=H2!
        ext_h2_mid = child.read_text(encoding="utf-8") + "\n외부 편집 H2-MID (저널 전)\n"
        def external_edit_before_journal(*a, **kw):
            res = orig_val_bytes(*a, **kw)
            child.write_text(ext_h2_mid, encoding="utf-8")
            return res
        with mock.patch.object(write, "_validate_update_bytes", side_effect=external_edit_before_journal):
            r_h2_mid = mcp_server._guard(
                distillation.update_node, v, {"key": "k-r4-midh2", "sources": [cited["coordinate"]]},
                name="Child", old_text="초기 하위 본문", new_text="증류 중간 충돌")
        check("증류 update의 판독과 저널 저장 사이 외부 편집 H2-MID 시 덮어쓰지 않고 저널도 미생성",
              r_h2_mid.get("ok") is False and child.read_text(encoding="utf-8") == ext_h2_mid
              and distillation._load(v, "k-r4-midh2") is None, r_h2_mid)

        # (c) External edit H2-B injected specifically during target node's atomic_write fsync
        #     (NOT journal fsync!), right before os.replace!
        ext_h2_b = child.read_text(encoding="utf-8") + "\n외부 편집 H2-B (대상 교체 직전)\n"
        orig_fsync = core.os.fsync
        orig_atomic_write = core.atomic_write
        arm_target = {"armed": False, "fired": False}
        def wrap_atomic_write(p_arg, d_arg, **kw):
            if Path(p_arg) == child:
                arm_target["armed"] = True
            try:
                return orig_atomic_write(p_arg, d_arg, **kw)
            finally:
                arm_target["armed"] = False
        def external_edit_on_target_fsync(fd):
            orig_fsync(fd)
            if arm_target["armed"] and not arm_target["fired"]:
                arm_target["fired"] = True
                child.write_text(ext_h2_b, encoding="utf-8")
        with mock.patch.object(nodefile, "atomic_write", new=wrap_atomic_write), \
             mock.patch.object(nodefile, "write_file", new=wrap_atomic_write), \
             mock.patch.object(core.os, "fsync", side_effect=external_edit_on_target_fsync):
            r_h2_b = distillation.update_node(
                v, {"key": "k-r3-h2replace", "sources": [cited["coordinate"]]},
                name="Child", old_text="초기 하위 본문", new_text="증류 새 본문")
        check("증류 update의 대상 노드 임시 파일 fsync 직후(os.replace 직전) 외부 편집 H2-B도 덮어쓰지 않음",
              arm_target["fired"] and r_h2_b.get("ok") is False
              and child.read_text(encoding="utf-8") == ext_h2_b, (arm_target, r_h2_b))

        # R2 Medium #7: Failure in _save() leaves self.job=None and raises directly instead of returning failed().
        with mock.patch.object(distillation, "_save", side_effect=OSError("disk full before journal")):
            raised_os = False
            try:
                distillation.create_node(
                    v, {"key": "k-r2-savefail", "sources": [cited["coordinate"]]},
                    title="SaveFailNode", summary="저장 실패",
                    body=f"핵심 내용.\n\n# 관측\n\n{obs_orig}", drafter="fable-5", space="00_Scope/W1")
            except OSError:
                raised_os = True
        check("저널 _save 실패 시 self.job이 None으로 남아 가짜 영수증 없이 예외 전파",
              raised_os and distillation._load(v, "k-r2-savefail") is None, raised_os)

        # R2 Low #1: Failed anchor on distill update does NOT emit bogus "changed retained body" violation.
        r_bad_anc = mcp_server._guard(
            distillation.update_node, v, {"key": "k-r2-badanc", "sources": [cited["coordinate"]]},
            name="Child", old_text="존재하지 않는 앵커 문자열", new_text="전혀 다른 새 문장")
        bav = "\n".join(r_bad_anc.get("violations", []))
        check("실패한 anchor 증류 update가 허위 changed main_prose 위반을 덧붙이지 않음",
              r_bad_anc.get("ok") is False and "changed main_prose" not in bav, r_bad_anc)


def test_p1_mcp_dispatch_edge_validations_and_stability() -> None:
    import asyncio
    import re
    from osk import core, distillation_store

    pub = {t["name"]: t for t in mcp_server.published_tools()}
    pat = pub["create_node"]["inputSchema"]["properties"]["drafter"]["pattern"]
    check("create_node.drafter 공개 JSON Schema pattern이 대문자·공백 입력도 클라이언트 단에서 허용",
          bool(re.fullmatch(pat, "GPT-5.6-Sol")) and bool(re.fullmatch(pat, "  Claude-Sonnet-5-5  ")), pat)

    # Real FastMCP dispatch (mcp.call_tool) for drafter edge cases
    async def _call(tool_name: str, args: dict):
        res = await mcp_server.mcp.call_tool(tool_name, args)
        if isinstance(res, tuple):
            res = res[1]
        if isinstance(res, dict):
            return res
        if isinstance(res, list) and res and hasattr(res[0], "text"):
            return json.loads(res[0].text)
        return res

    mcp_server._searched = True
    r_disp_ok = asyncio.run(_call("create_node", {
        "title": "McpDispatchDrafter", "summary": "디스패치 정규화", "body": "본문",
        "drafter": "  GPT-5.6-Sol  ", "space": "00_Scope/W1",
    }))
    check("실제 MCP dispatch에서 정규화한 모델명을 두 필드에 저장",
          r_disp_ok.get("ok") is True
          and all(contract.parse(ROOT / r_disp_ok["path"]).meta[k] == "gpt-5.6-sol"
                  for k in ("author", "drafter")), r_disp_ok)

    for i, author in enumerate(("user", "  Opus-5.6  ", "unknown", "agent")):
        created = asyncio.run(_call("create_node", {
            "title": f"AuthorChoice{i}", "summary": "저작자", "body": "본문",
            "author": author, "drafter": "fable-5", "space": "00_Scope/W1",
        }))
        meta = contract.parse(ROOT / created["path"]).meta if created.get("ok") else {}
        check(f"MCP 저작자와 기초자 구분: {author}",
              (meta.get("author"), meta.get("drafter")) == (author.strip().lower(), "fable-5"), created)
    for drafter, expected in (("user", "unknown"), ("unknown", "unknown"), ("agent", "agent")):
        created = asyncio.run(_call("create_node", {
            "title": f"Credit-{drafter}", "summary": "저작 정보", "body": "본문",
            "drafter": drafter, "space": "00_Scope/W1",
        }))
        meta = contract.parse(ROOT / created["path"]).meta
        check(f"모델명 없는 기초자 표기: {drafter}",
              (meta["author"], meta["drafter"]) == (expected, drafter), meta)
    revised = asyncio.run(_call("update_node", {"name": "AuthorChoice1", "summary": "바뀐 요약"}))
    saved = contract.parse(ROOT / "00_Scope/W1/AuthorChoice1.md").meta
    check("갱신 시 별개 모델명 두 개를 보존", revised.get("ok") is True
          and (saved["author"], saved["drafter"]) == ("opus-5.6", "fable-5"), revised)
    rejected = asyncio.run(_call("create_node", {
        "title": "BadAuthor", "summary": "저작자", "body": "본문",
        "author": "Codex", "drafter": "fable-5", "space": "00_Scope/W1",
    }))
    check("MCP는 저작자 자리에 하네스명도 거절", rejected.get("ok") is False, rejected)

    r_disp_blank = asyncio.run(_call("create_node", {
        "title": "McpDispatchBlank", "summary": "빈 drafter", "body": "본문",
        "drafter": "   ", "space": "00_Scope/W1",
    }))
    check("실제 MCP dispatch에서 정규화 후 빈 drafter 거부",
          r_disp_blank.get("ok") is False, r_disp_blank)

    r_disp_har = asyncio.run(_call("create_node", {
        "title": "McpDispatchHar", "summary": "하네스", "body": "본문",
        "drafter": "Codex", "space": "00_Scope/W1",
    }))
    check("실제 MCP dispatch에서 대문자 하네스명(Codex) 거부",
          r_disp_har.get("ok") is False and len(r_disp_har.get("violations", [])) == 1
          and "harness name" in r_disp_har["violations"][0], r_disp_har)

    non_str_rejected = False
    try:
        r_ns = asyncio.run(_call("create_node", {
            "title": "McpDispatchNonStr", "summary": "비문자열", "body": "본문",
            "drafter": 123, "space": "00_Scope/W1",
        }))
        non_str_rejected = r_ns.get("ok") is False
    except Exception:
        non_str_rejected = True
    check("실제 MCP dispatch에서 비문자열 drafter 거부", non_str_rejected)

    # Medium #14: existing extra frontmatter field does NOT mask remaining fail-all violations
    extra_p = ROOT / "00_Scope/W1/ExtraFieldNode.md"
    extra_p.write_text(
        '---\nid: "260801-ext9-0001"\ncreated: "2026-08-01 09:00 (KST)"\n'
        'updated: "2026-08-01 09:00 (KST)"\nauthor: "agent"\ndrafter: "fable-5"\n'
        'summary: "원래 요약"\ncustom_tag: "manual"\n---\n\n원래 본문\n',
        encoding="utf-8",
    )
    r_ext = mcp_server.update_node(
        name="ExtraFieldNode",
        body="새 본문\n\n# 관측\n- bad obs line",
        expect_hash=core.sha256_file(extra_p),
        summary="가" * 90,
    )
    ev = "\n".join(r_ext.get("violations", []))
    check("extra_keys가 있어도 긴 summary·관측 줄 위반이 fail-all에서 누락되지 않음",
          r_ext.get("ok") is False and "Field not defined in the contract" in ev and "90 characters" in ev and "Malformed observation line" in ev, r_ext)
    extra_p.unlink()  # keep main vault validator clean

    # Medium #13a: hub literally named "placeholder" + invalid title="" produces no bogus hub-self violation
    ph_dir = ROOT / "00_Scope/placeholder"
    ph_dir.mkdir(parents=True, exist_ok=True)
    (ph_dir / "placeholder.md").write_text(
        _node("260801-ph09-0001", "placeholder 허브", "# placeholder"), encoding="utf-8")
    cited = mcp_server.cite_round(conversation="claude/talk-bare-01", quote="첫 질문 알파")
    r_ph = mcp_server.create_node(
        title="", summary="제목 오류", body="본문", drafter="fable-5",
        space="00_Scope/placeholder",
        distill={"key": "k-p1-ph", "sources": [cited["coordinate"]]})
    ph_v = "\n".join(r_ph.get("violations", []))
    check("허브 이름이 placeholder여도 제목 오류 시 허위 target 위반 미발생",
          r_ph.get("ok") is False and "knowledge node under the selected hub" not in ph_v, r_ph)

    # Medium #13b: unchanged full-body distill update emits no bogus "target changed before write"
    target_p = ROOT / "00_Scope/W1/McpDispatchDrafter.md"
    target_node = contract.parse(target_p)
    r_same = mcp_server.update_node(
        name="McpDispatchDrafter", body=target_node.body, expect_hash=core.sha256_file(target_p),
        distill={"key": "k-p1-same", "sources": [cited["coordinate"]]})
    sv = "\n".join(r_same.get("violations", []))
    check("무변경 전문 증류 update가 허위 target changed before write를 덧붙이지 않음",
          r_same.get("ok") is False
          and "changed main_prose" in sv and "target changed before write" not in sv, r_same)

    # Low #1: caller-supplied cite_round reused next day keeps stable observation_line date
    with mock.patch.object(core, "now_kst", return_value="2026-12-03 10:00 (KST)"):
        c_day1 = conversation_cite.cite(VAULT, "claude/caller-only-conv", user="내일 다시 인용할 발화")
    with mock.patch.object(core, "now_kst", return_value="2026-12-04 10:00 (KST)"):
        c_day2 = conversation_cite.cite(VAULT, "claude/caller-only-conv", user="내일 다시 인용할 발화")
    check("turn_date 없는 caller 인용의 다음 날 재사용 시 observation_line 날짜 불변",
          c_day2.get("reused") is True and c_day1["observation_line"] == c_day2["observation_line"]
          and "2026-12-03" in c_day2["observation_line"], (c_day1, c_day2))

    # Low #2: uppercase .MD hub recognized by _has_md_file
    with tempfile.TemporaryDirectory(prefix="osk-upper-md-") as ud:
        up_dir = Path(ud) / "CaseHub"
        up_dir.mkdir()
        (up_dir / "CaseHub.MD").write_text(_node("260801-up09-0001", "대문자 허브", "# CaseHub"), encoding="utf-8")
        check("대문자 .MD 허브 파일이 비어 있지 않은 군집으로 인식됨", write._has_md_file(up_dir))

    # Short coordinate ambiguity, identical request retry, and pre-normalized v2 journal replay
    rec_dir = ROOT / "_cited/.records"
    amb_a = rec_dir / "claude-abcdef12000000000000000000000001.txt"
    amb_b = rec_dir / "claude-abcdef12000000000000000000000002.txt"
    amb_a.write_text("## 1\n\n### user\n\na\n\n### agent\n\nb\n", encoding="utf-8")
    amb_b.write_text("## 1\n\n### user\n\nc\n\n### agent\n\nd\n", encoding="utf-8")
    r_amb = mcp_server.create_node(
        title="AmbCoordNode", summary="모호 좌표", body="본문", drafter="fable-5",
        space="00_Scope/W1", distill={"key": "k-p1-amb", "sources": ["abcdef12#1"]})
    check("모호한 짧은 좌표(abcdef12#1)는 sources[0] 오류로 거부",
          r_amb.get("ok") is False and any("sources[0]" in v and "2 records match" in v for v in r_amb.get("violations", [])), r_amb)
    amb_a.unlink()
    amb_b.unlink()

    # Identical retry of completed distill create_node resumes cleanly
    obs_ok = cited["observation_line"].replace("<보인 것>", "재시도 확인")
    req_args = dict(title="RetrySameCoord", summary="동일 재시도",
                    body=f"결정.\n\n# 관측\n\n{obs_ok}", drafter="GPT-5", space="00_Scope/W1",
                    distill={"key": "k-p1-retry", "sources": [cited["coordinate"]]})
    r_r1 = mcp_server.create_node(**req_args)
    r_r2 = mcp_server.create_node(**req_args)
    check("짧은 좌표·대문자 drafter 동일 요청 재시도 시 resumed=True로 수렴",
          r_r1.get("ok") is True and r_r2.get("ok") is True and r_r2.get("resumed") is True
          and r_r1["id"] == r_r2["id"], (r_r1, r_r2))

    # R2 Low #2: Legacy pre-upgrade caller record lacking both turn_date and cited_date emits <YYYY-MM-DD>.
    leg_out = {"coordinate": "abcd1234#1"}
    check("날짜 없는 구버전 인용 기록은 당일 날짜를 꾸며내지 않고 <YYYY-MM-DD> 자리 표시",
          "<YYYY-MM-DD>" in conversation_cite._observation_line(leg_out, None))

    # R3 Item ⑧: Real pre-#455 v2 journal replay WITHOUT mocking contract.validate!
    # Legacy journals lacked both `summary_stripped` and `drafter_normalized`; raw padded summary
    # passes real contract.validate while producing distinct bytes from normalized summary.
    obs_leg = cited["observation_line"].replace("<보인 것>", "구저널 재생")
    leg_args = dict(title="LegacyJournalNode", summary="  구저널 재생  ",
                    body=f"재생 본문.\n\n# 관측\n\n{obs_leg}", drafter="fable-5", space="00_Scope/W1")
    with mock.patch.object(distillation, "_wire_hub", side_effect=OSError("pause after save")):
        r_leg1 = mcp_server._guard(
            distillation.create_node, VAULT, {"key": "k-p1-leg", "sources": [cited["coordinate"]]}, **leg_args)
    job_leg = distillation._load(VAULT, "k-p1-leg")
    check("전제: 구저널 테스트용 저널 생성됨", job_leg is not None, (r_leg1, job_leg))
    if job_leg is not None:
        leg_file = ROOT / job_leg["target"]["path"]
        norm_hash = core.sha256_file(leg_file)
        raw_bytes = leg_file.read_bytes().replace(
            'summary: "구저널 재생"'.encode("utf-8"),
            'summary: "  구저널 재생  "'.encode("utf-8"),
        )
        assert raw_bytes != leg_file.read_bytes()
        raw_hash = core.sha256_bytes(raw_bytes)
        job_leg["target"]["hash"] = raw_hash
        job_leg.pop("summary_stripped", None)
        job_leg.pop("drafter_normalized", None)
        distillation._save(VAULT, job_leg)
        leg_file.unlink()
        # Real replay through full contract.validate (ZERO validator mocks!), spying _raw_drafter forwarding
        with mock.patch.object(write, "create_node_locked", wraps=write.create_node_locked) as spy_create:
            r_leg_replay = distillation.create_node(
                VAULT, {"key": "k-p1-leg", "sources": [cited["coordinate"]]}, **leg_args)
            passed_raw_drafter = spy_create.call_args.kwargs.get("_raw_drafter")
        check("구버전 v2 저널이 실제 contract.validate와 _raw_drafter=True 전달로 반환·디스크 모두 예약 hash 재생",
              r_leg_replay.get("ok") is True
              and passed_raw_drafter is True
              and r_leg_replay["new_hash"] == raw_hash == core.sha256_file(leg_file)
              and raw_hash != norm_hash
              and r_leg_replay["distillation"]["status"] == "complete",
              (passed_raw_drafter, r_leg_replay, raw_hash, norm_hash))
        raw = write._build_create_meta(VAULT, "원래 표기", "  GPT-5 ", None, None,
                                       author="agent", _raw_drafter=True)
        check("예약된 구버전 저작 정보 재현", (raw["author"], raw["drafter"]) == ("agent", "  GPT-5 "))

    # #491 Step 2b: Real FastMCP dispatch of update_node(distill={key, sources, covered_by})
    cov_quote = "실제 FastMCP update_node 경유 covered_by 0바이트 재확인 문장입니다."
    r_cov_node = mcp_server.create_node(
        title="McpDispatchCovered", summary="covered 대상", body=cov_quote,
        drafter="fable-5", space="00_Scope/W1")
    check("전제: covered 대상 노드 생성", r_cov_node.get("ok") is True, r_cov_node)
    cov_p = ROOT / r_cov_node["path"]
    cov_before = cov_p.read_bytes()
    r_disp_cov = asyncio.run(_call("update_node", {
        "name": r_cov_node["id"],
        "distill": {"key": "k-p1-mcp-cov", "sources": [cited["coordinate"]], "covered_by": cov_quote},
    }))
    check("실제 FastMCP dispatch에서 update_node(distill={key,sources,covered_by}) 0바이트 통과",
          r_disp_cov.get("ok") is True and r_disp_cov.get("covered") is True
          and r_disp_cov.get("distillation", {}).get("kind") == "covered"
          and cov_p.read_bytes() == cov_before, r_disp_cov)


def main() -> int:
    _setup_vault()
    for fn in (test_common1_cite_round_scope_job_and_growth_text,
               test_common2_distill_hub_defaults_and_sources_pinpoint,
               test_common3_zero_byte_defenses_and_summary,
               test_common4_read_node_tolerant_quote_view,
               test_decision1_read_cited_ref_through_and_range,
               test_decision4a_single_edit_and_schema_budget,
               test_issue455_normalization_batch_errors_and_cli_help,
               test_p0_refused_side_effects_and_create_overwrite_guard,
               test_p1_mcp_dispatch_edge_validations_and_stability):
        fn()
    rep = validate.run(VAULT, mcp_server.published_tools)
    check("전체 시나리오 뒤 검증기 PASS", rep["verdict"] == "PASS", rep.get("fail"))
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
    for item in FAIL:
        print("FAIL:", item)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
