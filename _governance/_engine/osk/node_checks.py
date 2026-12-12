"""osk.node_checks — 노드를 쓰기 전의 검사와, 쓴 뒤 돌려주는 되먹임.

엣지와 근거의 계약(시행령 §1), 참조 위상(헌법 8조), 대상 없는 링크, 본문 치환의 관측 증명(CAS,
Mechanism §6-2 4항)을 본다. 쓰기(`write`)와 이동(`node_moves`)이 같은 검사를 쓴다."""
from __future__ import annotations
import os, re, tempfile
from collections import Counter
from pathlib import Path
from .core import ID_RE, CASE_RE, now_kst, sha256_file
from . import contract, evidence, graph, nodefile, prose, raw, rechecks, placement, topology, validate
from .errors import WriteError
from .vault import Vault


def open_cases(vault: Vault) -> list[str]:
    """열린(docketed) 사건 번호 — conflicts 거부에 실어 보낸다."""
    return sorted(no for no, c in graph.load_cases(vault).items()
                  if str(c.get("status")) == "docketed")


WORKBENCH_STATE = ("Workbench의 작업 상태(scope 기억 포함)는 근거 또는 권위의 출처로 참조하지 "
                   "않는다(Workbench 계약 4.2). 근거는 그 지식이 나온 곳이다.")


def check_edges(vault: Vault, edges: dict | None, idx, *, adding: bool = True) -> list[str]:
    """술어와 **대상 값의 형**을 함께 본다. 스키마(표면)와 통로(여기) 이중으로
    거는 이유는 CLI·Bash 경유가 스키마를 통과하지 않기 때문이다 — 검증은
    통로에, 교육은 스키마에(10차 정정 ①).

    `derived-from`은 노드만 받는다(헌법 제8조 5항). 더하는 비노드 대상은 거부하고 근거 절로
    보낸다 — 빼는 것(`adding=False`)은 받는다. 이행 전의 옛 비노드 대상을 지울 수 있어야 한다.

    `idx`는 호출부가 잠금 안에서 **한 번 지어** 내려보낸다 (v3.7.0). 기본값을
    두지 않는 것은 규율이다 — 기본값이 있으면 새 호출부가 색인을 또 짓는 것이
    언제나 가능해지고, 증폭은 조용히 돌아온다."""
    errs = []
    for pred, targets in (edges or {}).items():
        if pred not in contract.PREDICATES:
            errs.append(f"계약 외 술어: {pred} "
                        f"(쓸 수 있는 것: {', '.join(contract.PREDICATES)})")
            continue
        for t in (targets if isinstance(targets, list) else [targets]):
            if not isinstance(t, str) or not t.strip():
                errs.append(f"엣지 대상은 비어 있지 않은 문자열이어야 한다: "
                            f"{pred} → {t!r}")
                continue
            if pred == "derived-from" and not re.match(ID_RE, t.strip()):
                # 노드 근거는 **제목 위키링크**로 단다(Mechanism §8 2항).
                #
                # 경로 표기는 쓰지 않는다. 근거로 삼았던 "경로·이름은 상태라
                # 끊어진다"는 이름에 대해서는 사실이 아니다 — `move_node`는
                # 디렉토리만 바꾸고 이름 색인은 경로와 무관하다. 오히려
                # **경로형이 이동에 끊어진다**(resolve의 `/` 갈래는 그 자리에
                # 파일이 없으면 dangling). 게다가 `contract.target_stem`이
                # 경로형과 이름형을 같은 키로 접으므로 resolve 밖에서는
                # 구별되지도 않는다. 제목은 전역에서 유일하니 경로가 필요 없다.
                s = t.strip()
                inner = s[2:-2].strip() if s.startswith("[[") and s.endswith("]]") else s
                target = inner.split("|", 1)[0].strip()
                found = idx.resolve(target.split("#", 1)[0].strip())
                if "/" in inner and idx.resolve(inner)[0] == "node":
                    errs.append(
                        f"derived-from의 노드 근거에 경로 표기는 쓰지 않는다: {t} — "
                        f"경로는 이동에 끊어진다. 그 노드의 **제목**을 쓰라")
                elif adding and found[0] == "nonnode" and found[1][0] == "workbench":
                    # 근거 절로 옮겨도 안 된다 — 진단은 계약 4.2가 맡는다
                    errs.append(f"작업 상태는 근거로 쓰지 않는다: {t} — {WORKBENCH_STATE}")
                elif adding and found[0] != "node" and (
                        found[0] in ("nonnode", "external") or evidence.kind(target) != "name"):
                    # 인용 기록·라운드 좌표·URL·별칭 좌표·경로는 모양으로, 이름은 해석으로 가른다
                    errs.append(
                        f"derived-from은 노드만 받는다: {t} — 비노드 근거는 노드 끝 `# 관측` 절에 "
                        f"`- 날짜 · `좌표` — 보인 것` 한 줄로 적는다(헌법 제8조 5·6항). "
                        f"인용 라운드의 좌표는 cite_round·read_cited가 주는 coordinate다")
                continue
            if pred == "conflicts" and not re.match(CASE_RE, t.strip()):
                # 존치 상호 치환은 표면으로 만들 수 없다(닭-달걀) — 에이전트가 달 수
                # 있는 conflicts는 열린 사건 참조뿐이다 (설계 rev.3 §5)
                opened = open_cases(vault)
                errs.append(
                    f"conflicts는 열린 사건 번호(CASE-<연도>-<일련>)만 표면에서 달 수 "
                    f"있다: {t} — 지금 열린 사건: "
                    f"{', '.join(opened) if opened else '없음'} "
                    f"(노드 간 존치 상호 치환은 판결 적용 절차의 일이다)")
    return errs


EVIDENCE_FORMAT = ("관측 줄의 꼴은 `- YYYY-MM-DD · `좌표` — 내용`이다(시행령 §1 5항). "
                   "구형 3칸(`· 지지|조건|반례`)은 새로 쓸 수 없다. 대화 근거의 좌표는 cite_round가 돌려준 coordinate를 쓴다")


SECTION_AT_END = ("관측 절은 노드 끝에 하나만 둔다(헌법 제8조 6항) — 새 줄은 끝의 `# 관측` 절에 더하고, 다른 절은 "
                  "그 앞에 둔다. 관측 절 뒤에 절을 두면 그 줄들은 근거로 읽히지 않는다")
# 쓰기가 새로 들이지 않는 관측 절 위반 — 본문만 고치면 풀리는 것이다. 해석되지 않는 좌표(`reference`)는
# 여기 없다: 미결 참조는 저장 실패로 바꾸지 않고 응답과 검토에 보고한다(Mechanism §9-4 1항). 날짜(`date`)는
# 쓰기가 인용한 턴의 날짜로 맞춰 적는다(`evidence.sync_round_dates`).
OLD_HEADING = ("관측 절의 제목은 `# 관측`이다 — `## 근거`는 옛 제목이라 엔진이 관측 절로 읽지 않는다. 관측은 노드 끝 "
               "`# 관측` 절에 적고, 산문 절이면 다른 제목을 쓴다. 옛 제목으로 열린 절이 남은 노드에는 `# 관측` 절을 "
               "덧붙이지 않는다 — 옛 줄들이 근거에서 빠진다. `osk doctor --migrate`로 먼저 옮긴다")
GUARDED = {"section": SECTION_AT_END, "form": EVIDENCE_FORMAT, "node": ""}
# 옛 형식의 제목은 관측 절 규칙의 위반이 아니다(`validate.COVER`) — 규칙의 활성과 무관하게 따로 막는다
_HOW = {**GUARDED, evidence.OLD_HEAD_KIND: OLD_HEADING}


def _added_legacy_3col(body: str, previous_body: str | None) -> list[str]:
    """이번 쓰기가 새로 더하거나 수정한 구형 3칸(`· 지지|조건|반례`) 관측 줄 — 즉시 차단 대상(#491). 옛 제목
    `## 근거`로 열린 절의 줄도 같은 셈에 넣는다(`MIGRATION_HEADS`) — 이미 있던 줄은 제목만 `# 관측`으로 고쳐도
    새 줄이 아니고, 옛 절에 새로 적는 3칸 줄은 제목 이행 뒤 관측 줄이 된다."""
    heads = rechecks.MIGRATION_HEADS
    after = evidence.legacy_3col_lines(body, heads)
    if not after:
        return []
    added = Counter(after) - Counter(evidence.legacy_3col_lines(previous_body or "", heads))
    out = []
    for line in after:
        if added[line] > 0:
            added[line] -= 1
            out.append(f"구형 3칸 관측 줄은 새로 쓸 수 없다: {line[:60]}")
    return out


def new_violations(vault: Vault, body: str, previous_body: str | None, idx,
                   *, allow_legacy_3col: bool = False) -> list[str]:
    """이번 쓰기가 더하거나 고친 관측 절 위반 — 검증기와 같은 판정으로 잰다(`evidence.violations`). 이미
    있던 것은 막지 않는다 — 남이 만든 위반 때문에 내 쓰기가 막히면 안 된다(설계 D10). 그것은 응답이 알린다.
    구형 3칸 줄도 기존 노드에 그대로 남은 것은 허용하되 신규 추가·수정은 즉시 차단한다(#491).
    옛 제목 `## 근거`도 같은 셈으로 막는다(`evidence.old_heads`) — 쓰기가 받은 것을 검증기가 옛 형식으로
    세거나, 옛 절의 줄을 이행이 옮기지 못하게 가리는 쓰기다."""
    def found(text):
        return ([v for v in evidence.violations(vault, text, idx) if v.kind in GUARDED]
                + evidence.old_heads(text))
    after = found(body)
    errs, how = [], []
    if after:
        # 수로 견준다 — 이미 있던 위반과 같은 것을 하나 더 더한 것도 이번 쓰기가 더한 것이다
        added = Counter(v.key for v in after) - Counter(v.key for v in found(previous_body or ""))
        for v in after:
            if added[v.key] > 0:
                added[v.key] -= 1
                errs.append(v.text)
                if _HOW[v.kind] and _HOW[v.kind] not in how:
                    how.append(_HOW[v.kind])
    legacy_errs = [] if allow_legacy_3col else _added_legacy_3col(body, previous_body)
    if legacy_errs:
        errs.extend(legacy_errs)
        if EVIDENCE_FORMAT not in how:
            how.append(EVIDENCE_FORMAT)
    return errs + how


def validate_render(vault: Vault, path: Path, meta: dict, body: str,
                     idx, previous_body: str | None = None,
                     *, _allow_legacy_3col: bool = False) -> tuple[bytes, list[str]]:
    """**렌더된 바이트를 되읽어** 검증한다 — 쓰려던 것이 아니라 쓸 것을
    검증해야 한다(7차 중대 A). 직렬화가 깨뜨린 것은 dict 검사로는 안 보인다.
    `previous_body`는 고치기 전 본문이다 — 만들기는 없다."""
    data = nodefile.render(meta, body)
    fd, tmp = tempfile.mkstemp(suffix=".md")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            back = contract.parse(Path(tmp))
        except (OSError, ValueError) as e:
            return data, [f"직렬화 왕복 실패 — 쓰지 않았다: {e}"]
        # 되읽은 노드에 **목적지 경로**를 씌운다 — contract.validate가 stem을 보므로
        # 임시 파일명을 그대로 두면 stem에 걸린 규칙이 통째로 무력화된다(7차 계열)
        back = contract.Node(path=path, meta=back.meta, body=back.body,
                             fm_keys=back.fm_keys)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    # 왕복 비교는 **논리값**으로 한다 — Predicate Edge의 단일 원소 리스트
    # `[x]`와 스칼라 `x`는 대상이 하나로 같다. _edge_value가 단일 목록을
    # 맨값으로 접으므로, 표현 차이(리스트↔스칼라)를 불일치로 오판하면 손으로
    # 쓴 `derived-from: [<id>]` 노드가 무관한 갱신마다 거부된다.
    def _norm(m):
        out = {}
        for k, v in m.items():
            if k in contract.PREDICATES and isinstance(v, list) and len(v) == 1:
                v = v[0]
            out[k] = str(v)
        return out
    if _norm(back.meta) != _norm(meta):
        return data, [f"직렬화 왕복 불일치 — 쓰지 않았다: {sorted(back.meta)} vs {sorted(meta)}"]
    return data, (node_errors(vault, path, back, back.body, idx)
                  + new_violations(vault, back.body, previous_body, idx, allow_legacy_3col=_allow_legacy_3col))


def node_errors(vault: Vault, path: Path, node, body: str, idx) -> list[str]:
    """계약 + 그 노드에서 **나가는 참조**의 위상. 전역 검사는 하지 않는다 —
    남이 만든 위반 때문에 내 쓰기가 막히면 안 된다 (설계 D10). 쓰기와, 노드를 고쳐 쓰는 수리
    (`evidence_repair`)가 같은 판정을 쓴다."""
    errs = list(contract.validate(node))
    kind = placement.space_of(vault, path)
    for pred in contract.PREDICATES:
        for t in node.edges(pred):
            errs += topology_of(vault, idx, kind, path.stem, t, pred, node.id)
    for t in node.wikilinks():
        errs += topology_of(vault, idx, kind, path.stem, t, None, node.id)
    for t in evidence.coordinates(body):
        errs += topology_of(vault, idx, kind, path.stem, t, rechecks.EVIDENCE, node.id)
    return errs


def topology_of(vault: Vault, idx, kind, stem, name, pred, node_id=None) -> list[str]:
    if pred == rechecks.EVIDENCE:
        # 근거 절의 좌표도 참조다(헌법 제8조 2·3항). 인용 기록은 모양으로 가린다 — 줄인 좌표는
        # 경로가 아니라 색인이 해석하지 못한다. vault의 비노드 파일은 Link와 같은 규칙을 지나고,
        # URL·외부 루트는 vault 밖이다.
        k = evidence.kind(name)
        if k == "round":
            return ([f"Domain의 인용 기록 직접 참조(근거 절): {stem} → {name} — 근거는 노드로 "
                     f"증류해 derived-from으로 참조한다(헌법 8조 3항)"] if kind[0] == "domain" else [])
        if k != "path":
            return []
        name = name.split("#", 1)[0].strip()
    if pred == "conflicts":
        # 사건 표지는 참조 위상의 예외다(헌법 8조). 표면에서는 열린 사건에
        # 당사자로서 다는 것만 허용한다 — 전역 topology_check와 같은 의미론.
        case = graph.load_cases(vault).get(name)
        if not case:
            return [f"실재하지 않는 사건 참조: {stem} → {name}"]
        if str(case.get("status")) != "docketed":
            return [f"열린 사건이 아니다: {stem} → {name} ({case.get('status')})"]
        if node_id not in [str(x) for x in (case.get("parties") or [])]:
            return [f"그 사건의 당사자가 아니다: {stem} → {name} (헌법 12조 5항)"]
        return []
    r = idx.resolve(name)
    if r[0] in ("external", "dangling"):
        # 대상이 아직 없어도 **경로가 소속을 말한다.** 헌법 8조 3항의 금지는
        # 파일의 실재를 조건으로 걸지 않는데, 구판은 dangling을 먼저 걸러
        # "없는 `_raw` 라운드"를 Domain 노드에 다는 것이 통과했다(그 파일이
        # 생기는 순간 검증기 FAIL이 된다).
        if r[0] == "dangling" and kind[0] == "domain" and placement.is_record_ref(str(name)):
            return [f"Domain의 인용 기록 직접 참조: {stem} → {name} — 대상이 아직 "
                    f"없어도 그 자리는 인용 기록 구획이다. 근거는 노드로 증류해 "
                    f"참조한다(헌법 8조 3항)"]
        return []                       # dangling은 경고이지 위반이 아니다
    if r[0] == "ambiguous":
        return [f"모호 참조(같은 이름 또는 같은 id의 노드가 여럿): {stem} → {name}"]
    tkind = r[1]
    # 작업 상태는 **소속과 무관하게** 근거가 되지 못한다 — Workbench 계약 4.2의
    # 주어에는 소속 제한이 없다("Workbench의 작업 상태(비노드)는 근거 또는
    # 권위의 출처로 참조하지 않는다"). 구판은 이 검사가 아래 `scope` 갈래 **안**에
    # 있어 Domain·Person 노드가 작업 상태·scope 기억을 근거로 걸 수 있었다.
    if tkind[0] == "workbench":
        return [f"작업 상태는 근거로 쓰지 않는다: {stem} → {name} — {WORKBENCH_STATE}"]
    if kind[0] == "domain" and tkind[0] == "raw":
        return [f"Domain의 인용 기록 직접 참조: {stem} → {name}"]
    if kind[0] == "scope":
        # 비노드(인용 기록·원자료·대장)에는 소속 제약이 없다(헌법 8조 3항, 2026-10-13 개정).
        # 대장은 Workbench 아래에 있어도 작업 상태가 아니라 비노드 제도 기록이다(Workbench 계약 2.3)
        ok = ((tkind[0] == "scope" and tkind[1] == kind[1])
              or tkind[0] in ("raw", "domain", "person", "workbench-transit",
                              "sources", "governance", "ledger"))
        if not ok:
            # (작업 상태 갈래는 소속과 무관하므로 위로 올라갔다.)
            # 무엇을 하라는 말이 없으면 받는 쪽이 scope를 바꿔 보다 두 번
            # 거부당한다(표면 감사 실측). 옮기는 중이면 순서가 답이다 —
            # 노드를 먼저 옮기고 그 다음에 잇는다. 아니면 domain 경유다.
            return [f"scope 간 직접 참조: [{kind[1]}] {stem} → {name} {tkind} — "
                    f"옮기는 중이면 노드를 먼저 옮기고 그 다음에 이어라. "
                    f"scope를 넘어 공유할 지식이면 domain 노드로 증류해 경유한다"
                    f"(헌법 8조 3항)"]
    return []


def dangling_of(vault: Vault, path: Path, meta: dict, body: str, idx) -> list[str]:
    """그 노드의 미해석 참조 — 위반이 아니라 경고. 응답에 실어 에이전트가
    조용히 dangling을 쌓지 않게 한다(`list_nodes` 제거의 부작용 차단)."""
    node = meta if isinstance(meta, contract.Node) else\
        contract.Node(path=path, meta=meta, body=body)
    return sorted({r["ref"].split("#", 1)[0] for r in topology.reference_review(vault, node, idx)
                   if r["resolution"] == "dangling"})


CLAIM_GUIDANCE = (
    "기존 노드 갱신은 같은 주장과 적용 조건을 정정할 때 우선한다. 같은 프로젝트·절차의 다음 단계라는 "
    "이유만으로 한 노드에 합치지 않는다. 독립적으로 검증·재사용할 결론은 기존 또는 새 노드에 보존한다. "
    "노드의 분할은 대상에 결론·조건·근거를 먼저 보존하고 쓰기 응답으로 저장을 확인한 뒤 허브 양쪽을 연결하고, 마지막에 원문의 "
    "해당 구간만 짧은 결론과 링크로 접는다. 사실과 변경 이유를 보존하되 중복 문단을 영구히 쌓지 않는다. "
)


OBS_DENSE_LINES = 12
UMBRELLA_PROSE_CHARS = 10_000
UMBRELLA_OBS_LINES = 6


def needs_observation_review(path: Path, body: str) -> bool:
    """관측 절 과밀(`obs_dense`) 또는 비대 우산 노드(`umbrella_bloat`)로 조직 검토 대상인가(#491)."""
    obs_lines = len(evidence.lines(body))
    if obs_lines >= OBS_DENSE_LINES:
        return True
    return (not placement.is_hub(path) and obs_lines >= UMBRELLA_OBS_LINES
            and len(prose.main_prose(body)) >= UMBRELLA_PROSE_CHARS)


def observation_signals(vault: Vault, path: Path, body: str, records: raw.Records | None = None) -> dict:
    """관측 절 비차단 소프트 신호(`obs_unmerged`·`obs_dense`·`umbrella_bloat`) — 하드 상한 금지(#491)."""
    stats = evidence.observation_stats(vault, body, records)
    obs_lines, unmerged = stats["obs_lines"], stats["unmerged_pairs"]
    if obs_lines == 0:
        return {}
    signals: list[str] = []
    if unmerged > 0:
        signals.append("obs_unmerged")
    if obs_lines >= OBS_DENSE_LINES:
        signals.append("obs_dense")
    main_chars = len(prose.main_prose(body))
    if not placement.is_hub(path) and main_chars >= UMBRELLA_PROSE_CHARS and obs_lines >= UMBRELLA_OBS_LINES:
        signals.append("umbrella_bloat")
    if not signals:
        return {}
    advice: dict = {
        "signals": signals, "obs_lines": obs_lines, "main_prose_chars": main_chars,
        "instruction": (
            "관측 절 정리·분할 신호다(하드 상한 없음, 전체 이력은 출처 원장이 보존). "
            "인접·중복 관측은 복수 좌표로 압축하고, 비대한 주장은 독립 노드로 분할한다."
        ),
    }
    if unmerged > 0:
        advice["unmerged_pairs"] = unmerged
    return {"observation_advice": advice}


def size_feedback(path, body: str) -> dict:
    """Reading-cost hint, not a storage cap or permission to discard knowledge."""
    hub = placement.is_hub(path)
    # ponytail: fixed triage thresholds; calibrate from review costs if they become noisy.
    if len(body) <= (6000 if hub else 12000):
        return {}
    return {"organization_advice": {
        "body_chars": len(body), "hub": hub, "read_view": "outline",
        # 짧게만 싣는다. 이 안내는 긴 노드를 고칠 때마다 응답에 붙어 대화에 쌓이고, 주장을 가르는
        # 자세한 기준(`CLAIM_GUIDANCE`)은 정리 검토와 대화 검토의 지시문에 이미 실린다. "삭제의 근거가
        # 아니다"는 남긴다 — 길다는 말만 들으면 지식을 덜어 내는 쪽으로 읽힐 수 있다.
        "instruction": "본문이 길다 — 길이는 삭제의 근거가 아니다. 목차(view=outline)와 필요한 절만 읽고, "
                       "진행 일지를 덧붙이지 말고 독립 주장은 별도 노드로 증류한다."}}


def edge_report(node) -> dict:
    """응답의 엣지 — 저장된 근거를 **좌표째** 싣는다. `Node.edges`는 해석용이라
    raw 라운드 앵커를 버린다. 그래서 한 기록의 다른 라운드들이 같은 경로로
    되풀려 보였다(2026-09-25 실측: `#42`·`#34`·`#41`이 같은 경로 셋으로 보고됐다)."""
    refs = node.references()
    return {p: [r for rel, r in refs if rel == p] for p in contract.PREDICATES}


_HUB_BOILERPLATE_PHRASES = (
    "주제별 기록으로 이어지는 하위 군집", "이어지는 하위 군집", "주제별 기록 모음",
    "주제별 기록", "하위 군집", "상위 군집", "최상위 군집", "군집 개요", "군집 허브",
    "허브 개요", "허브 노드", "관련 기록", "관련 문서", "관련 노트", "지식 모음",
    "기록 모음", "탐색 지도",
)
_HUB_GENERIC_TOKENS = frozenset({
    "허브", "군집", "개요", "목차", "지도", "모음", "정리", "기록", "노드", "문서", "노트",
    "관련", "하위", "상위", "최상위", "주제", "주제별", "지식", "영역", "폴더", "입구", "의",
    "hub", "cluster", "subcluster", "overview", "summary", "index", "notes", "records",
    "entry", "branch", "section", "scope", "domain", "folder", "root", "for", "of",
    "the", "and", "in", "to", "a", "an",
})
_KO_PARTICLE_RE = re.compile(r"(으로|에서|까지|부터|처럼|보다|의|을|를|은|는|이|가|에|로|과|와|및|들)$")
_WORD_RE = re.compile(r"[0-9A-Za-z가-힣]+")


def _norm_token(token: str) -> str:
    low = token.lower()
    m = _KO_PARTICLE_RE.search(low)
    return low[:m.start()] if m and m.start() >= 1 else low


def hub_summary_feedback(path: Path, summary: str) -> dict:
    """허브 쓰기 시점의 비차단 요약 안내(#437) — 동어반복·상투어만 알리고 쓰기를 막지 않는다."""
    if not placement.is_hub(path):
        return {}
    text = (summary or "").strip()
    if text and "주제별 기록으로 이어지는 하위 군집" not in text:
        cleaned = text
        for phrase in _HUB_BOILERPLATE_PHRASES:
            cleaned = cleaned.replace(phrase, " ")
        title_tokens = {_norm_token(t) for t in _WORD_RE.findall(path.stem)}
        residual = [tok for raw_t in _WORD_RE.findall(cleaned)
                    if (tok := _norm_token(raw_t)) not in title_tokens and tok not in _HUB_GENERIC_TOKENS]
        if residual:
            return {}
    return {"hub_summary_note": (
        "허브 summary가 비어 있거나 동어반복·상투어다 — 세션 시작 지도(MOC)에 그대로 표시되므로 "
        "하위 노드들이 다루는 구체적 주제어(80자 이내)를 적어라."
    )}


def _title_has_date(title: str, today: str) -> bool:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", today):
        return False
    _, mm, dd = today.split("-")
    return bool(re.search(rf"(?<!\d){re.escape(today)}(?!\d)", title)
                or re.search(rf"(?<![\d\-]){mm}-{dd}(?!\d)", title))


def title_date_feedback(vault: Vault, title: str, body: str, today: str) -> dict:
    """제목에 실행일이 있고 인용한 라운드가 모두 그 이전이면 비차단 알림(#442)."""
    if not _title_has_date(title, today):
        return {}
    coords = [m.group(2) for m in evidence.lines(body) if evidence.kind(m.group(2)) == "round"]
    if not coords:
        return {}
    records = raw.Records(vault)
    dates = []
    for coord in coords:
        ds = evidence.round_dates(vault, coord, records)
        if not ds:
            return {}
        dates.extend(ds)
    latest = max(dates)
    if latest >= today:
        return {}
    return {"title_date_note": (
        f"제목에 실행일({today})이 들어 있으나 인용한 라운드는 모두 그 이전({latest})이다 — "
        "원본 대화의 날짜를 뜻한 제목이라면 확인하라."
    )}


def _pending_references(vault: Vault, refs: list[dict]) -> dict:
    """저장한 노드의 미해결 관측만 센다. 일반 링크 경고는 전체 검증의 실패 수에 들지 않는다."""
    review = {"status": "pending", "items": refs}
    pending = [r for r in refs if r["issue"] == "evidence_unresolved"]
    impact = ""
    if pending:
        added = sum(r["new"] for r in pending)
        existing = len(pending) - added
        try:
            active = validate.validator_active(vault, "evidence-section", strict=True)
        except (OSError, ValueError, TypeError):  # 저장은 끝났다. 대장 판독·행 해석 실패는 영향만 미확정이다.
            active = failures = None
            effect = "검증 설정을 읽지 못해 전체 검증에 미치는 영향을 확인할 수 없다."
        else:
            failures = len(pending) if active else 0
            effect = ("전체 검증에서 근거 절 실패(FAIL)로 집계된다." if active else
                      "근거 절 규칙이 비활성이라 전체 검증에서 보고만 한다.")
        review["validation"] = {"rule": "evidence-section", "active": active,
                                "new": added, "existing": existing, "fail_count": failures}
        impact = (f"미해결 관측 출처 {len(pending)}건(신규 {added}건, 기존 {existing}건). {effect} "
                  "Git 축약 표기(owner/repo@sha:path)는 내부 파일 경로로 해석된다. ")
    review["instruction"] = (
        f"내용은 저장됐다. 참조 검토는 미결이다. {impact}노드 근거는 search/read_node의 정확한 제목으로 "
        "derived-from에, 비노드 근거는 관측 절에 적는다. 대화는 cite_round의 coordinate, "
        "내부 파일은 루트 기준 경로, 외부 파일은 연결한 별칭:상대경로 또는 확인한 URL을 쓴다. "
        "원료는 지식 노드나 허브가 아니다. 빈 가짜 노드를 만들지 말라. "
        "organization plan --scope <scope>가 다음 검토로 이어받는다.")
    return review


def reference_feedback(vault: Vault, path, meta, body, idx, previous=None) -> dict:
    node = contract.Node(path=path, meta=meta, body=body)
    refs = topology.reference_review(vault, node, idx, previous)
    out = {"dangling": sorted({r["ref"].split("#", 1)[0] for r in refs
                               if r["resolution"] == "dangling"})}
    if bad := evidence.malformed(body):      # 이미 있던 위반 — 새 위반은 validate_render가 거부했다
        out["malformed_evidence"] = bad
    if refs:
        out["reference_review"] = _pending_references(vault, refs)
    today = (str(meta.get("created") or "")[:10] or now_kst()[:10]) if previous is None else now_kst()[:10]
    return {**out, **size_feedback(path, body), **observation_signals(vault, path, body),
            **hub_summary_feedback(path, str(meta.get("summary", ""))),
            **title_date_feedback(vault, path.stem, body, today)}


def cas(path: Path, expect_hash: str | None, body_given: bool, *, current_hash: str | None = None) -> None:
    """CAS는 **본문 전체 치환**에 결속한다 (Mechanism §6-2 4항). 서명이
    폐지됐으므로 부분 변경(엣지 델타·summary)에는 expect_hash를 요구하지
    않는다 — 보호영역의 승인/반려는 별도 표면(대화형 단말)의 일이다.
    거부 응답에 현재 해시를 담지 않는다 — 관측 증명이 연극이 되지 않게."""
    if expect_hash:
        # 응답은 언제나 `sha256:<hex>`를 주지만, 접두를 떼어 보내는 호출자가
        # 있다. 그대로 비교하면 "그 사이 노드가 변경됐다"는 **거짓 진단**이 되어
        # 멀쩡한 상태를 다시 읽게 만든다 — 값이 같은지는 여전히 그대로 본다.
        expect_hash = expect_hash.strip()
        if re.fullmatch(r"[0-9a-fA-F]{64}", expect_hash):
            expect_hash = "sha256:" + expect_hash.lower()
    if body_given and not expect_hash:
        # **값을 주지 않는다.** 주면 읽지 않고도 통과할 수 있어 "해시는 관측의
        # 증거"(Mechanism §6-2 4항)가 연극이 된다 — 실제로 거부문의 해시를 그대로
        # 되보내는 것으로 전문 덮기가 성립했다.
        #
        # 구판이 값을 실은 것은 표면 감사의 지적("이름만 주고 값을 안 주면
        # `read_node`로만 빠져나올 수 있는데 그 도구는 그걸 금한다") 때문이었다.
        # 그 곤경은 실재했으나, v3.10.0이 **앵커 편집**을 열어 답이 달라졌다 —
        # 부분 편집이면 해시가 아예 필요 없다. 전문을 통째로 갈아야 하는 경우는
        # 읽는 것이 옳고, 그때의 `read_node`는 "해시만 알려고" 부르는 것이 아니다.
        raise WriteError(
            "본문 전체 치환에는 읽은 상태의 해시(expect_hash)가 필요하다 — "
            "쓰지 않았다",
            ["고칠 자리가 정해져 있으면 `old_text`/`new_text` 앵커 편집을 쓰라 "
             "— 해시가 필요 없다. `read_node(view=고칠 문장)`이 그 자리를 앞뒤 문단째 "
             "주고, 그 `body`가 곧 `old_text`다. 전문을 통째로 갈아야 하면 `read_node`로 지금 "
             "본문을 읽고 그 응답의 `hash`를 그대로 넣어라."])
    actual = current_hash if current_hash is not None else sha256_file(path)
    if expect_hash and actual != expect_hash:
        raise WriteError(
            "그 사이 노드가 변경됐다 — 다시 읽고 재시도하라 (CAS 불일치)")
