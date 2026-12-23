"""osk.scope_memory — scope 기억.

**모든 세션과 기기가 같은 것을 본다.** 이름이 그것을 말해야 한다 — 구명
working_memory는 인지과학 은유(한 마음의 사유물)라 "내 세션의 스크래치패드"로
읽혔고, 실측으로 세션 한정 상태("push 대기"류)가 섞여 들어왔다. scope의 공유
기억이므로 세션 한정 상태는 적지 않는다.

구현 근거: Workbench 계약 2.1(작업 상태 — 노드가 아닌 임시 데이터, 작업 종료 시
보존 판별), 헌법 9조 3항("일회적 작업 상태는 Workbench 계약에 맡기고" + 보존
판별의 기준), 시행령 §11 1항(파일이 정본).

**상한은 저장 용량의 제한이 아니라 승격의 문턱이다.** 상한이 없으면 scope 기억이
자라고, 자라는 scope 기억은 노드를 만들 이유를 없앤다 — 필요한 것이 이미 거기 다
있기 때문이다. 그러면 지식은 영원히 주변부에 머물고 헌법 2조("연결과 통섭을 통해
중심부로 자라난다")가 작동하지 않는다. 넘치는 순간이 곧 "이건 이 세션의 것이
아니다"라는 신호이고, 그 신호가 노드화를 부른다.

그래서 초과는 **거부한다.** 자동 절단·자동 요약을 두면 그 신호가 조용히 소비되어
아무 일도 일어나지 않는다. 에러 자체가 통합 트리거이므로 별도 요약 파이프라인이
없고, 통합할 때마다 자리값 못하는 엔트리가 퇴출되므로 decay 스케줄러도 없다.
"""
from __future__ import annotations
import hashlib
import json
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from .core import local_lock_path, mutation_lock, now_iso, posix_rel, sha256_bytes
from . import evictions, nodefile, notices, prose, routing, secrets, workspaces, placement
from .errors import WriteError
from .vault import Vault

# 계수는 mechanism이 정한다(시행령 서문). 한 세션의 배울 점을 적기에는 충분하고
# 두 세션어치를 쌓아두기에는 모자란 크기여야 압력이 선다.
LIMIT = 1500

# 연속 상한 초과 거부의 상한 (§9-2 4항). 넘으면 재시도 지시를 거두고 "접고
# 가라"를 싣는다 — 실패한 기억 갱신이 본 작업을 막아서는 안 된다. 프로젝트 키
# 단위로, 이 프로세스 안에서만 센다(엔진은 하네스 턴을 보지 못한다). 성공이
# 지운다. Hermes의 _MAX_CONSOLIDATION_FAILURES_PER_TURN과 같은 자리다.
OVERFLOW_STOP = 3
_OVERFLOW_RUNS: dict[str, int] = {}

# 복구·퇴출 대기 표식 (§9-2 4·12항) — 상한 초과 거부가 세우고 **내용을 바꾼 성공**이
# 지운다. 연속 계수와 다른 표식이다: 계수는 읽기도 지우지만(읽기는 새 시도의
# 시작), 이 표식은 읽기에 살아남아야 한다 — 거부 → 읽기 → 잘라서 통과가 바로
# "상한에 밀려 자른" 경로이고, 그 사이의 읽기는 무엇을 자를지 보는 일이다.
#
# **프로세스 메모리에 두지 않는다**(리뷰 P1). 3회째 거부는 "접고 다음 통합으로
# 넘기라"고 지시하고, 그 다음 통합은 흔히 새 세션 — 새 MCP 프로세스 — 에서
# 온다. 표식이 메모리에만 있으면 그 첫 성공한 쓰기가 줄을 덜어 내도 적히지
# 않아, 이 조문이 막으려는 손실이 정확히 그 자리에서 난다. 자리는 잠금과 같은
# 기기 로컬 디렉터리(추적 트리 밖)다 — 거부는 이 기기의 사본 위에서 났고,
# 프로젝트 키는 기기를 넘지 않는다.


def _pending_path(vault: Vault, key: str) -> Path:
    # 키에 **이 작업 트리**를 넣는다(리뷰 2차 P1). 잠금 자리는 linked worktree
    # 사이에 공유되는데(`commondir`), 프로젝트 키도 worktree를 본 저장소 이름으로
    # 접으므로, 트리를 빼면 A 트리의 거부를 B 트리의 평범한 성공이 소비한다 —
    # 거부는 그 트리의 사본 위에서 났고, 덜어 내는 쓰기도 그 사본에 온다.
    h = hashlib.sha256(f"{vault.root.resolve()}\n{key}".encode("utf-8")).hexdigest()[:16]
    return local_lock_path(f"osk-pending-evict-{h}", vault.root)


def _pending(vault: Vault, key: str) -> bool:
    return _pending_path(vault, key).is_file()


def _pending_set(vault: Vault, key: str, scope: str | None = None, base_hash: str | None = None) -> None:
    p = _pending_path(vault, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        return                              # 재거부로 대기 시작을 늦추지 않는다
    # 초안은 저장하지 않는다. 기존 표식에 복구할 자리·시점만 붙인다.
    nodefile.write_file(p, json.dumps({
        "session": key, "scope": scope, "since": now_iso(), "base_hash": base_hash,
    }, ensure_ascii=False).encode("utf-8"))


def _pending_clear(vault: Vault, key: str) -> None:
    _pending_path(vault, key).unlink(missing_ok=True)


RECOVERY_NOTE = (
    "Make room in the saved copy by removing whole entries. Avoid repeated retries that trim just a few "
    "characters. Clear out duplicates and status notes for completed tasks, along with superseded entries "
    "and past history already preserved in Scope nodes. For knowledge worth keeping, "
    "first use `search` to find a node with the same claim and conditions. If you find one, preserve the "
    "knowledge there with `update_node`. Do not keep appending independent claims just because they concern "
    "the same project or procedure. Use `create_node` only if no node matches, then link the new node to "
    "the hub. **If you have evidence**, link it. For knowledge from an existing node, use its `id`. For a "
    "potentially disputable claim first learned in this conversation, use `cite_round` to cite only the "
    "relevant turn and add a line with its `coordinate` to the observation section. If this is the first "
    "record and you have no source material, leave the evidence blank and describe in the body when and "
    "where you learned it. Scope memory holds information temporarily and cannot serve as evidence. After "
    "preserving the knowledge, leave only a scope brief in scope memory — what the next session must know "
    "immediately (current state, active constraints, immediate pitfalls). Include removals and additions in a "
    "single `edits` list. Do not create nodes for items that are not worth keeping. If you cannot do this "
    "now, you may continue the main task. The next hook will show that recovery is still pending. The "
    "rejected draft was never saved. The recovery marker does not contain it.")


def recovery(vault: Vault, session: str) -> dict | None:
    """이 사본·정본 세션의 미완료 통합. 읽기는 소비하지 않는다.

    v3.12.0의 키만 든 표식도 읽는다. 그 파일의 mtime은 마지막으로 관측한
    거부 시점일 뿐 최초 실패 시점이라고 소급해서 주장하지 않는다.
    """
    key = _runs_key(vault, session)
    p = _pending_path(vault, key)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    if raw == key:
        try:
            modified = p.stat().st_mtime
        except FileNotFoundError:
            return None                     # 읽는 사이 성공한 쓰기가 끝냈다
        record = {"scope": routing.resolve_session(vault, key), "base_hash": None,
                  "since": datetime.fromtimestamp(modified, timezone.utc).isoformat(),
                  "legacy": True}
    else:
        record = json.loads(raw)
        if not isinstance(record, dict) or record.get("session") != key:
            raise ValueError("The scope memory recovery marker belongs to a different session")
    scope = record.get("scope") or routing.resolve_session(vault, key)
    bound = routing.resolve_session(vault, key)
    return {"session": key, "scope": scope, "since": record["since"],
            "legacy": record.get("legacy", False), "base_hash": record.get("base_hash"),
            "binding_changed": bool(bound and scope and bound != scope)}


def recovery_status(vault: Vault) -> list[dict]:
    """evict와 별도로 현황에 싣는다. 공통 git 디렉터리의 다른 사본은 제외한다."""
    rows = []
    for p in sorted(_pending_path(vault, "").parent.glob("osk-pending-evict-*")):
        try:
            raw = p.read_text(encoding="utf-8")
        except FileNotFoundError:             # 동시에 성공한 쓰기가 표식을 끝냈다
            continue
        key = json.loads(raw)["session"] if raw.startswith("{") else raw
        if _pending_path(vault, key) != p:
            continue
        row = recovery(vault, key)
        if row:
            rows.append(row)
    return sorted(rows, key=lambda r: (r["since"], r["session"]))


def recovery_block(vault: Vault, session: str) -> str:
    row = recovery(vault, session)
    if not row:
        return ""
    head = (f"[osk scope memory recovery pending — {row['scope'] or 'destination needs confirmation'} · "
            f"session={json.dumps(session, ensure_ascii=False)} · observed {row['since']}]\n")
    if row["binding_changed"]:
        return (notices.REVIEW + "The project changed. Confirm where to restore the saved memory.\n"
                + head + "The scope binding has changed since the failure. Do not apply recovery to another scope.")
    return head + session_note(vault, session, row["scope"]) + "\n" + RECOVERY_NOTE

_CONFINE = ("Each scope has its own shared memory. Do not copy a session's content into another scope —")

# 이 문장이 응답에 늘 실린다. 호출자의 기본 성향은 "지우면 안 된다"라서, 퇴출이
# 정상임을 말해 주지 않으면 쌓기만 하고 상한이 압력이 아니라 벽이 된다.
# 원료가 있는 증류에는 근거를 잇는다(헌법 9조 1항). 처음 작성하는 지식까지
# 가짜 원료를 만들지는 않는다. 대화의 기계 포착은 별도 훅의 일이며, 현행
# 헌법 4조 3항의 포착 범위를 이 주석이나 scope 기억 응답으로 축소하지 않는다.
EVICTION_NOTE = ("Entries compete for space — keep only what the next session must know immediately "
                 "(current state, active constraints, immediate pitfalls). It is normal to remove entries that "
                 "are superseded or already preserved in Scope nodes. Low or zero free space is not a reason "
                 f"to skip: the {LIMIT}-character limit applies only to the final net length of one `edits` "
                 "batch, so remove stale or already-preserved entries and insert new ones together. Preserve "
                 "lasting knowledge by updating existing nodes first, then leave only a scope brief in scope "
                 "memory. **If you have evidence**, link it. Make room by removing whole entries. Avoid "
                 "repeated retries that trim just a few characters.")


def _runs_key(vault: Vault, session: str) -> str:
    """연속 거부 계수의 키 — **정본 프로젝트 키**로 접는다.

    구판은 호출자가 보낸 원문으로 키잡았다. 별칭(구 저장소 이름)으로 들어온
    같은 세션이 다른 계수를 갖게 되어, `OVERFLOW_STOP`이 세 번째에 서지 않거나
    엉뚱한 자리에서 섰다."""
    try:
        return routing.canonical_session(vault, session) or session
    except Exception:      # 격리: 대장 판독 실패는 계수의 문제가 아니다
        return session


def sm_dir(vault: Vault) -> Path:
    return vault.root / vault.scope / "Workbench" / "_scope_memory"


def sm_path(vault: Vault, scope: str) -> Path:
    """`00_Scope/Workbench/_scope_memory/<scope>.md`. scope의 지도가 scope 밖에 사는 것은
    scope 디렉토리를 노드만으로 깔끔히 두기 위해서이고, 접근이 어차피 엔진을
    지나므로 물리 자리가 사용성을 좌우하지 않는다."""
    return sm_dir(vault) / f"{scope}.md"


def canon(text: str) -> str:
    """scope 기억의 **정본 형태** — NFC 정규화 + 앞뒤 공백 제거.

    길이·해시·전문이 전부 이 형태 위에서 돈다. 정규화가 없으면 같은 글이
    기기에 따라 두 배로 세어진다(macOS 유래 NFD 한글은 코드포인트가 두 배다) —
    상한이 기기 의존이 되면 그것은 상한이 아니다. 저장은 여기에 개행 하나를
    붙이지만 그 개행은 계수에 들지 않는다 — 호출자가 보내지 않은 글자를 세면
    "몇 자를 지워야 하는가"의 답이 틀린다."""
    return unicodedata.normalize("NFC", text).strip()


def _read(p: Path) -> str:
    """저장본을 **바이트 그대로** 읽어 정본 형태로 접는다.

    `read_text`의 universal newlines를 쓰면 읽기와 쓰기가 다른 문자열을 본다 —
    쓰기(`nodefile.write_file`)는 `\\r`을 그대로 저장하는데 읽기만 접으므로, 성공
    응답의 `hash`와 다음 CAS가 재는 `hash`가 갈린다. 그러면 자기가 방금 쓴
    해시로 다시 부른 호출자가 "다른 기기의 통합이 들어왔다"는 거짓 진단을
    받는다(실측 재현 — PowerShell 파이프가 CRLF를 내므로 `sm write` 훅 경로가
    그대로 밟는다)."""
    return canon(p.read_bytes().decode("utf-8")) if p.is_file() else ""


def session_note(vault: Vault, session: str, scope: str | None) -> str:
    """훅과 도구 응답이 같은 호출 키를 이어 준다. scope 이름은 키가 아니다. 주된 scope 밖의 기억은
    수정 안내에도 `space`를 명시한다 — 빠지면 `edits`가 주된 scope의 기억을 고친다(#191 리뷰)."""
    arg = f"`session={json.dumps(session, ensure_ascii=False)}`"
    if session and scope and routing.resolve_session(vault, session) != scope:
        return (f"When calling `scope_memory`, pass `space=\"{vault.scope}/{scope}\"` along with {arg}. "
                "This scope is not the project's primary scope, so omitting `space` would direct reads and `edits` "
                "to a different scope's memory.")
    return (f"Use {arg} as-is with `scope_memory`. `{vault.scope}/{scope}` is the storage location, not a "
            "substitute for the session key.")


def _state(vault: Vault, session: str, scope: str, text: str, *, full: bool = True, **extra) -> dict:
    """**잔여는 늘, 전문은 읽기와 거부에만** 싣는다(§9-2 5항).

    잔여가 매 응답에 실려야 호출자가 넘치기 전에 정리한다 — 호출자는 글자를 셀
    수 없다. 14일 실측에서 상한 초과폭의 중앙값은 49자였고 33%가 25자 이내였다.

    전문은 다르다. 성공한 쓰기의 전문은 호출자가 **방금 보낸 바이트 그대로**라
    정보가 아니고, "무엇이 들어 있는지"는 세션 시작 주입이 이미 세션당 한 번
    싣는다(`scripts/hooks/claude_session_start.py`). 같은 실측에서 이 에코가
    154,955토큰 — osk 도구 비용 전체의 10.4% — 을 썼다.

    거부에는 싣는다. 시도가 반려됐으므로 호출자는 실제 저장 상태를 모른다.
    특히 해시 불일치는 다른 기기의 통합이 들어왔다는 뜻이라(§9-2 8항) 전문
    없이는 그 위에서 다시 통합할 수 없다."""
    text = canon(text)
    st = {"session": session, "canonical_session": _runs_key(vault, session),
          "session_note": session_note(vault, session, scope),
          "scope": scope, "path": posix_rel(sm_path(vault, scope), vault.root)}
    if full:
        st["text"] = text
    st.update({"chars": len(text), "limit": LIMIT,
               "remaining": LIMIT - len(text),
               "hash": sha256_bytes(text.encode("utf-8")),
               "eviction": EVICTION_NOTE, **extra})
    return st


def _landing(vault: Vault, session: str, space: str | None) -> tuple[str, str | None]:
    """`(scope, bound)` — 첫 쓰기가 결속을 세워야 하므로 결속 여부도 함께 낸다.

    거부에도 전문과 잔여를 싣는다(§9-2 5항). 결속을 아는 거부 — 교차 scope 같은
    경우 — 는 낼 수 있는데 안 내면, 호출자가 고쳐 보내려고 다시 읽어야 한다."""
    try:
        scope, bound = routing.resolve_landing(vault, session, space, _CONFINE)
    except WriteError as e:
        b = routing.resolve_session(vault, session)
        if b:
            raise WriteError(str(e), e.violations,
                                   **_state(vault, session, b, _read(sm_path(vault, b)))) from None
        raise
    if not scope:
        raise WriteError(
            "Destination scope not set — no action taken",
            [f"Session `{session}` has no scope binding. Pass `space` to use the scope memory at that "
             f"location. Valid values for space: {placement.space_list(vault)}"])
    if scope not in placement.scope_names(vault):
        raise WriteError(
            "Bound scope does not exist — no action taken",
            [f"Session `{session}` is bound to `{vault.scope}/{scope}`, but that scope does not exist. "
             f"Valid values for space: {placement.space_list(vault)}"])
    return scope, bound


def read(vault: Vault, session: str, space: str | None = None) -> dict:
    """그 scope의 scope 기억 전문. 결속이 없고 `space`도 없으면 거부한다."""
    scope, _ = _landing(vault, session, space)     # 읽기는 결속을 세우지 않는다
    # 성공한 읽기도 **연속**을 끊는다. §9-2 4항의 상한은 "연속 3회 거부"인데,
    # 구판은 성공한 쓰기만 계수를 지워서 사이에 낀 읽기·앵커 불일치·해시
    # 불일치가 연속으로 세어졌다. 읽기는 호출자가 저장본을 다시 본 순간이니
    # 그 다음 시도는 새 시도다. (계수는 프로세스 안에만 산다 — 이 초기화가
    # 없으면 서버를 대화 사이에 유지하는 클라이언트에서 지난 대화의 거부가
    # 다음 대화의 첫 초과를 곧장 "3회째"로 만든다.)
    _OVERFLOW_RUNS.pop(_runs_key(vault, session), None)
    pending = recovery(vault, session)
    extra = {"recovery": pending} if pending else {}
    return {"ok": True, **_state(vault, session, scope, _read(sm_path(vault, scope)), **extra)}


def _check_shape(text: str | None, edits: list | None) -> None:
    """요청의 형태 — `text`와 `edits` 가운데 하나이고, `edits`의 항목은 바뀌는 것이 있는 문자열 쌍이다.
    앵커는 저장본과 같은 정본 형태(NFC)로 접어 둔다."""
    # 형태 검사는 잠금 **밖**에서 — 틀린 요청이 잠금을 잡을 이유가 없다.
    if (text is None) == (edits is None):
        raise WriteError(
            "Provide exactly one of `text` (full replacement) or `edits` (a batch of anchored edits) — "
            "nothing written",
            ["Without either argument, there is nothing to write. If you pass both, the response cannot "
             "tell you which took precedence. For a read, omit both."])
    if edits is not None:
        if not isinstance(edits, list) or not edits:
            raise WriteError(
                "`edits` is empty — nothing written",
                ["Provide a `[{old_text, new_text}, …]` list. To delete, set `new_text` to an empty string."])
        for i, e in enumerate(edits, 1):
            if not isinstance(e, dict) or "old_text" not in e or "new_text" not in e:
                raise WriteError(
                    f"Invalid format for `edits[{i}]` — nothing written",
                    ["Each item must have the form `{old_text, new_text}`. Both fields are needed to "
                     "identify the original text and its replacement."])
            if not all(isinstance(e[k], str) for k in ("old_text", "new_text")):
                # 문자열이 아니면 아래 `count`·`replace`가 원시 `TypeError`를
                # 내고, 그 예외 문구가 그대로 위반 목록에 실려 호출자는 무엇을
                # 고쳐야 할지 모른다. 계약 위반은 계약의 말로 낸다.
                raise WriteError(
                    f"Non-string value in `edits[{i}]` — nothing written",
                    ["`old_text` and `new_text` must be strings representing portions of the body. To "
                     "delete text, set `new_text` to an empty string."])
            # 앵커는 저장본과 **같은 정본 형태**로 맞춘다 — 저장본은 NFC인데
            # (§9-2 9항) 앵커만 NFD로 오면(macOS 유래) 눈에 같은 글자가 맞지
            # 않아 "앵커가 없다"가 된다.
            e["old_text"] = unicodedata.normalize("NFC", e["old_text"])
            e["new_text"] = unicodedata.normalize("NFC", e["new_text"])
            if not e["old_text"]:
                raise WriteError(
                    f"`edits[{i}]` has an empty anchor — nothing written",
                    ["An empty anchor matches every position and cannot pinpoint where to edit. Provide the "
                     "exact text you want to replace."])
            if e["old_text"] == e["new_text"]:
                raise WriteError(
                    f"`edits[{i}]` is a no-op — nothing written",
                    ["`old_text` and `new_text` are identical."])


def _check_seen(vault: Vault, session: str, scope: str, cur: str, expect_hash: str | None,
                edits: list | None) -> None:
    """보지 않은 상태를 덮지 않는다 — 전체 치환은 읽은 판의 해시를 대야 하고, 댄 해시는 지금 판과 같아야 한다."""
    if cur and expect_hash is None and edits is None:
        raise WriteError(
            "expect_hash missing — nothing written",
            ["Content already exists. Read the current state and pass its `hash` as `expect_hash` — this "
             "prevents overwriting state you have not seen."],
            **_state(vault, session, scope, cur))
    if expect_hash is not None and expect_hash != sha256_bytes(cur.encode("utf-8")):
        raise WriteError(
            "State mismatch — nothing written",
            ["`expect_hash` does not match the current state. Another device may have integrated changes. "
             "Repeat the integration using the full text below."],
            **_state(vault, session, scope, cur))


def _edited(vault: Vault, session: str, scope: str, cur: str, edits: list) -> str:
    """앵커 일괄을 적용한 본문. 전부 아니면 전무다."""
    # 앵커 일괄 (§9-2 4항). 각 앵커는 **그 시점의 작업본**에 정확히 한 번 —
    # 앞 연산이 만든 자리를 뒤 연산이 앵커로 쓸 수 있다. 전부 아니면
    # 전무: 하나라도 안 맞으면 아무것도 쓰지 않는다. 그때 저장본은
    # 호출자가 모르는 것이 돼 있다는 뜻이므로 전문을 싣는다(5항 — 해시
    # 불일치와 같은 자리). 유일성이 안전 계약의 전부다 — 여러 곳에
    # 맞으면 어디를 고칠지 호출자가 정한 바가 없다.
    if not cur:
        raise WriteError(
            "Empty memory — nothing written",
            ["`edits` only updates an existing body. Pass `text` for the first write."],
            **_state(vault, session, scope, cur))
    work = cur
    for i, e in enumerate(edits, 1):
        n = work.count(e["old_text"])
        if n == 0 and (spaced := prose.space_numeric_tags(e["old_text"])) != e["old_text"]:
            # 저장본은 태그 방어로 `#숫자` 뒤를 띄웠다(아래) — 쓴 글 그대로의 앵커도 맞춘다(#292)
            e["old_text"], n = spaced, work.count(spaced)
        if n != 1:
            raise WriteError(
                (f"`edits[{i}]` anchor not found — nothing written" if n == 0 else
                 f"The anchor in `edits[{i}]` matches {n} locations — nothing written"),
                (["`old_text` is missing from the saved copy, which may have changed since you read it. "
                  "Copy the exact passage from the full text below, including all whitespace and line "
                  "breaks."]
                 if n == 0 else
                 ["It is unclear which occurrence to edit. Add context lines above and below so the anchor "
                  "is **unique**."]),
                **_state(vault, session, scope, cur))
        work = work.replace(e["old_text"], e["new_text"], 1)
    return work


def _refuse_overflow(vault: Vault, session: str, scope: str, cur: str, body: str, edits: list | None) -> None:
    """상한을 넘는 쓰기를 거부한다 — 언제나 `WriteError`다. 연속 거부를 세고 복구 대기를 세운다."""
    key = _runs_key(vault, session)
    runs = _OVERFLOW_RUNS.get(key, 0) + 1
    _OVERFLOW_RUNS[key] = runs
    _pending_set(vault, key, scope, sha256_bytes(cur.encode("utf-8")))
    # §9-2 4항은 3회째에 "**재시도 지시를 거두고** … 다음 통합으로
    # 넘긴다"고 정한다. 구판은 거두지 않고 "접고 가라"를 덧붙이기만 해서
    # 상반된 두 지시가 한 응답에 실렸다 — 거두는 것이 조문이다.
    stop = runs >= OVERFLOW_STOP
    retry = ("" if stop else
             ("Resubmit the removals and insertions together **in one `edits` list**. The limit applies "
              "only to the final length." if edits is not None else
              "Then resubmit what remains. Use `edits` to remove and insert text in one call instead of "
              "resending the entire body each time it exceeds the limit."))
    v = [f"The draft is {len(body)} characters long, exceeding the {LIMIT}-character limit by "
         f"{len(body) - LIMIT} characters. Recovery key: `session={json.dumps(session, ensure_ascii=False)}`. "
         f"Storage path: `{vault.scope}/{scope}`."]
    if not stop:
        v.append(RECOVERY_NOTE + " " + retry)
    if stop:
        # 재시도 지시를 거둔다(§9-2 4항) — 실패한 기억 갱신이 본 작업을
        # 막아서는 안 된다. 기억은 그대로이니 신호를 소비하는 것이 아니라
        # 미루는 것이다.
        v.append(f"Consecutive refusals: {runs}. **Set this integration aside** and return to the main "
                 "task. Do not resubmit. Memory is unchanged. The unfinished integration remains pending "
                 "for recovery. The next session start or cadence hook will flag it again.")
    # 이미 덜어 낸 것과 아직 못 쓴 초안의 보존 범위를 구분한다.
    v.append("Removed lines are not lost. After this refusal, the first successful write that changes the "
             "content records any lines it removes in the eviction ledger. The next session start will list "
             "them for disposition (§9-2(12), §9-3). The saved copy remains available for recovery until "
             "you remove it. The rejected draft was never saved.")
    raise WriteError(
        "Over limit — nothing written", v,
        # 상한 초과에는 전문을 싣지 않는다(§9-2 5항). 이 거부는 **디스크를
        # 바꾸지 않았고**, 호출자가 다듬을 것은 저장본이 아니라 방금 보낸
        # 자기 초안이다. 해시 불일치와 다른 점이 그것이다 — 거기서는 다른
        # 기기의 통합이 들어와 저장본이 호출자가 모르는 것이 돼 있다.
        # `hash`·`remaining`·넘긴 자수는 그대로 온다.
        **_state(vault, session, scope, cur, full=False, rejected_chars=len(body),
                 recovery=recovery(vault, session)))


def _evicted(vault: Vault, session: str, scope: str, cur: str, body: str, key: str,
             pending: dict | None) -> tuple:
    """상한에 밀려 덜어 낸 것을 퇴출 기록부에 적는다 — `(덜어 낸 글, 그 기록)`. 적을 것이 없으면 `("", None)`."""
    # 퇴출 기록 (§9-2 12항) — 상한 초과 거부 직후의 첫 성공한 쓰기가 덜어
    # 낸 구간. 엔진은 자르지 않는다: 호출자가 뺀 것을 적을 뿐이다. 거부와
    # 무관한 정리는 표식이 없어 적히지 않는다. **파일보다 먼저** 적는다 —
    # 파일이 먼저면 대장 손상 때 잘린 것이 기록 없이 사라지고, 그것이 이
    # 조문이 막는 유일한 손실이다. 대장이 거부하면 아무것도 쓰지 않는다.
    removed = ""
    if pending and (not pending["scope"] or pending["scope"] == scope):
        # 전체 치환이든 앵커 일괄이든 **저장본의 전후**로 잰다 — 원시
        # `edits`의 중간 문자열은 저장된 적이 없고 비밀값 필터도 지나지
        # 않았다(리뷰 P1). `cur`는 필터를 지나 저장된 것이지만, 대장은
        # 동기화되므로 한 번 더 거른다 — 손으로 고친 저장본을 믿지 않는다.
        removed, _ = secrets.filter_text(evictions.removed_lines(cur, body))
    ev = None
    if removed:
        try:
            ev = evictions.record_evict(vault, scope, key, removed)
        except ValueError as e:
            raise WriteError(
                "Could not write to the eviction ledger — nothing written",
                [f"Could not write to the eviction ledger — {e}. Content removed to meet the limit must be "
                 "recorded (§9-2(12)). Restore the ledger, then resubmit. The saved copy is unchanged."],
                **_state(vault, session, scope, cur, full=False)) from None
    return removed, ev


def _written_notes(vault: Vault, session: str, cur: str, body: str, hits: list, removed: str,
                   ev: dict | None) -> dict:
    """성공한 쓰기의 응답에 싣는 것 — 치환된 비밀값, 남은 복구 대기, 퇴출 기록, 크게 줄었을 때의 직전 전문."""
    # 크게 줄어든 쓰기에는 **사라진 전문**을 함께 돌려준다. 전체 치환이라
    # 직전 상태가 남지 않고 표면에 복구 수단도 없는데, 자리가 모자라 다급한
    # 호출자가 가장 손대기 쉬운 것이 `text:""`다 — 가장 위험한 버튼이 가장
    # 가까운 순간에 놓여 있다. 금지하는 대신(비울 수 없는 scope 기억은 작업
    # 기억이 아니다) 같은 턴 안에서 되돌릴 수 있게 한다.
    extra = {"filtered": sorted(set(hits)), "changed": body != cur}
    remaining_recovery = recovery(vault, session)
    if remaining_recovery:
        extra["recovery"] = remaining_recovery
    if ev:
        # 잘린 것이 어디 남았는지 — 처분은 다음 세션 시작이 싣는다(§9-3 1항)
        extra["evicted"] = ev["rid"]
        extra["evicted_chars"] = len(removed)
    # 성공이 전문을 싣지 않으므로(§9-2 5항) 치환된 결과가 보이지 않는다.
    # 상주 스키마는 여유가 4자뿐이라 표면에 못 적는다 — 실제로 치환이 일어난
    # 때만 싣는다. 안 적으면 호출자의 기억과 저장본이 갈린 채로 다음 통합이
    # 그 위에 얹힌다.
    if hits:
        extra["filtered_note"] = (
            "A secret was redacted, so the saved copy differs from what you sent. Before the next "
            "integration, read the saved copy once without `text` and continue from that version.")
    if cur and len(body) * 2 < len(cur):
        extra["replaced_text"] = cur
        extra["note"] = (
            f"This write reduced the character count by {len(cur) - len(body)}. If the cleanup was "
            "intentional, leave it as is. If it was a mistake, resend `replaced_text` verbatim — this "
            "response is the only place the previous state remains.")
    return extra


def replace(vault: Vault, session: str, text: str | None = None,
            expect_hash: str | None = None, space: str | None = None,
            edits: list | None = None) -> dict:
    """scope 기억을 쓴다 — **전체 치환**(`text`) 또는 **앵커 일괄**(`edits`).

    앵커 일괄은 `[{old_text, new_text}, …]`이며 해시를 요구하지 않는다 — 앵커가
    "고칠 자리를 봤다"는 증거다(§6-2 4항이 부분 변경을 그렇게 가른다). 각
    앵커는 **그 시점의 작업본**에 정확히 한 번 나와야 하고, 목록은 전부 아니면
    전무로 적용되며, 상한은 중간 상태가 아니라 **순결과**에만 건다(§9-2 4항).
    그래야 비우는 연산과 채우는 연산이 한 호출에 실려, 넘칠 때마다 전문을 다시
    보내고 문맥 전체를 다시 읽히는 왕복이 사라진다. 부분 연산을 금했던
    근거 — 상한에 닿는 쪽이 엔진이 되어 무엇을 버릴지 모른다 — 는 그대로다:
    버리는 결정은 호출자가 같은 호출 안에서 하고, 엔진은 어떤 경우에도 스스로
    버리지 않는다. 파일은 파싱하지 않는다 — 원소는 호출자가 앵커로 그때 정한다.

    `expect_hash`는 기존 내용이 있을 때 필수다(Mechanism §6-2 4항의 규율) —
    데몬의 주기 pull이 다른 기기의 통합을 끌어오므로 보지 않은 상태를 덮는 일이
    실제로 일어난다. 그 불일치가 곧 §9-2 8항의 통합 신호다.

    **이 계층은 git을 부르지 않는다.** 동기화의 계약(`ensure_branch → commit →
    pull → push`)은 데몬이 소유한다. 그 순서를 여기서 복제하면 브랜치 고정이
    빠져 남의 feature 브랜치를 rebase하고, `git add -A`가 진행 중이던 작업까지
    쓸어 담아 push한다(리뷰에서 실측). 네트워크 I/O를 `mutation_lock` 안에서
    하는 것도 표면 전체를 최대 수 분 세운다."""
    _check_shape(text, edits)
    errs = routing.ephemeral_session_errors(session)
    if errs:
        raise WriteError("Invalid project key — nothing was written", errs)
    with mutation_lock(vault):
        scope, bound = _landing(vault, session, space)
        p = sm_path(vault, scope)
        cur = _read(p)
        _check_seen(vault, session, scope, cur, expect_hash, edits)

        # 비밀값 필터의 적용 지점이 여기다. 전사는 vault 밖이라 필터가 닿지
        # 않지만, scope 기억은 vault 안이고 에이전트가 쓴다 — 요약에 섞이면
        # 그대로 커밋된다. 상한은 **치환 뒤** 길이로 잰다(치환문이 원본보다
        # 길어질 수 있고, 저장되는 것이 세어져야 한다).
        if edits is not None:
            text = _edited(vault, session, scope, cur, edits)
        filtered, hits = secrets.filter_text(text)
        # 옵시디언 태그 방어 (Mechanism §8 7항) — scope 기억도 vault의 md라
        # 옵시디언이 렌더한다. 상한은 변환 **뒤** 길이로 잰다(저장되는 것이
        # 세어져야 한다 — 비밀값 치환과 같은 이유).
        body = canon(prose.space_numeric_tags(filtered))

        if body.startswith("---"):
            # `---`로 시작하면 색인이 frontmatter로 읽어 이 파일을 노드형으로
            # 본다 — 표면 도구 하나가 vault를 검증기 FAIL 상태로 만든다.
            raise WriteError(
                "Leading `---` is not allowed — nothing written",
                ["Scope memory is not a node and must have no frontmatter (Mechanism §9-2(1)). The index "
                 "treats a leading `---` as frontmatter, causing validation to fail. Start with a different "
                 "line."],
                **_state(vault, session, scope, cur))

        if len(body) > LIMIT:
            _refuse_overflow(vault, session, scope, cur, body, edits)

        key = _runs_key(vault, session)
        pending = recovery(vault, session)
        removed, ev = _evicted(vault, session, scope, cur, body, key, pending)
        # 결속을 **쓰기 전에** 세운다. 뒤에 두면 대장이 손상됐을 때 파일은
        # 남고 결속은 안 서서, 표면이 "아무것도 쓰지 않았다"고 보고하는데도
        # 호출자가 방금 쓴 것에 닿지 못하는 상태가 된다(부분 성공 금지).
        # 집합에 없는 scope만 더하고 주된 scope는 정하지 않는다(Mechanism §6-2 6항). 일회성 작업 폴더는 결속하지 않는다.
        if not workspaces.is_one_off(vault, session) and scope not in routing.bindings(vault, session)["scopes"]:
            routing.bind_session(vault, session, scope, "A scope memory write added this scope to the binding", primary=False)
        p.parent.mkdir(parents=True, exist_ok=True)
        nodefile.write_file(p, (body + chr(10)).encode("utf-8") if body else b"")
        _OVERFLOW_RUNS.pop(key, None)       # 성공이 연속 계수를 지운다
        if body != cur and pending and (not pending["scope"] or pending["scope"] == scope):
            _pending_clear(vault, key)             # no-op·다른 scope의 성공은 복구가 아니다
        extra = _written_notes(vault, session, cur, body, hits, removed, ev)
        # 성공에는 전문을 싣지 않는다(§9-2 5항) — 호출자가 방금 보낸 것이다.
        # `hash`는 남는다: 다음 쓰기가 재읽기 없이 연쇄한다.
        return {"ok": True, **_state(vault, session, scope, body, full=False, **extra)}
