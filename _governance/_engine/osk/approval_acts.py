"""osk.approval_acts — 지정·승인·반려·해제의 발의 (헌법 10조, 시행령 §6, Mechanism §3 7항).

사용자 전속이다. 대화형 단말에서 발의하고, 업데이트의 통치 구획 수용과 최초 지정만 변경집합 재승인 뒤
비대화형으로 기록한다. 이 모듈의 함수는 MCP 표면에 노출하지 않는다(§6-2 2항) — 표면 검사가 네 이름
(`protect`·`approve`·`revert`·`unprotect`)의 호출을 막는다."""
from __future__ import annotations
import contextlib, hashlib, json, os, re, unicodedata, uuid
from pathlib import Path
from .core import (posix_rel, atomic_write, fsync_dir, mkdirs_durable, resolve_in_root, ledger_append,
                   causal_maxima, ledger_read, mutation_lock, rid_key, canon_rel, local_lock_path, sha256_bytes, timed)
from . import (approvals, contract, distillation_store, graph, nodefile, organization_store, placement, prose, provenance, raw, rechecks,
               region_tree, signatures)
from .vault import Vault


def protect(vault: Vault, region: str, reason: str = "", *, expect_work: str | None = None,
            _locked: bool = False) -> dict:
    """보호영역 지정 — 지정 시점 작업본을 **초기 승인본**으로 삼는다
    (시행령 §6 5항). 이미 보호 중이면 거부(이중 지정은 승인·반려로 한다).

    갱신은 트랜잭션 내내 mutation 잠금을 쥐고(`_locked`) 확인받은 통치 구획
    tree를 `expect_work`로 건다 — 박제한 작업본이 그와 다르면 지정하지 않는다
    (작업본 측 CAS, 단일 판독: 검사한 tree가 곧 박제한 tree다)."""
    with (contextlib.nullcontext() if _locked else mutation_lock(vault)):
        d = resolve_in_root(vault, region)
        if d is None or not d.is_dir():
            raise ValueError(f"Region is not a directory inside the vault: {region}")
        reg = posix_rel(d, Path(os.path.realpath(vault.root)))
        # **성립할 수 없는 영역을 받지 않는다.** `region_tree.SKIP_DIRS`는 영역 **안**의
        # 하위 디렉터리에만 걸리고 루트 자신에는 걸리지 않아, 대장 구획을 영역으로
        # 지정하면 승인본이 자기 자신을 담는 순환이 된다 — 지정 직후 pending,
        # 승인해도 곧바로 pending, 해제는 pending이라 거부되어 대장을 손으로
        # 고치기 전에는 빠져나올 수 없다(실측). vault 루트(`.`)도 같다: region
        # key가 `"."`이 되어 `containing_regions`의 접두 대조가 어떤 파일도 덮지
        # 못하고 changeset이 해석되지 않는다.
        if reg == "." or set(Path(reg).parts) & region_tree.SKIP_DIRS:
            raise ValueError(
                f"Cannot protect this directory: {reg} — protecting the vault root or a directory reserved "
                f"for ledgers or repository maintenance ({', '.join(sorted(region_tree.SKIP_DIRS))}) would "
                "make the approved snapshot include itself, invalidating the check")
        recs = approvals.records(vault)
        if approvals.state(vault, reg, recs) == "stale":
            # is_protected는 stale에서 False라 이중지정 거부를 통과한다 — 분기
            # 영역을 검토 없이 재봉인하지 않도록 stale을 먼저 막는다.
            raise ValueError(f"Region is stale — resolve causal divergence first: {reg}")
        if approvals.is_protected(vault, reg, recs):
            raise ValueError(f"Region already protected: {reg}")
        accepted = region_tree.store_tree(vault, d)
        if expect_work is not None and accepted != expect_work:
            raise ValueError(
                "The working copy changed after confirmation — protection was not enabled (working-copy CAS)")
        return ledger_append(approvals.ledger_path(vault), {
            "kind": "protect", "region": reg, "base": None,
            "accepted": accepted, "moves_seen": approvals.moves_boundary(vault),
            "provenance_seen": provenance.boundary(vault), "reason": reason},
            # 잠금 안에서 본문과 같은 전제를 다시 본다 — `not is_protected`로는
            # 부족하다(is_protected는 stale에서도 False다). 스냅샷 중 비교 불능
            # 기록이 유입돼 stale이 되면, 그 분기가 표면화되지 않고 새 초기
            # 승인본으로 조용히 봉합된다.
            #
            # 작업본 쪽은 보지 않는다. 스냅샷 직후의 정상 동시 편집은 지정을
            # 무효로 만들 사고가 아니라 **다음 변경집합**이다 — 영역이 곧바로
            # pending으로 드러나고 사용자가 승인하거나 반려하면 된다. 그것을
            # 하드 오류로 바꾸면 자가 치유되는 상태를 재시도로 바꿀 뿐이다
            # (반려처럼 파괴적인 조작에만 작업본 결속을 건다).
            expect=lambda recs2: (
                None if approvals.state(vault, reg, recs2) == "unprotected" else
                "The state changed when records arrived from another device — "
                f"{approvals.state(vault, reg, recs2)}: {reg}"))


def approve(vault: Vault, region: str, base: str, expect_work: str,
            reason: str = "", seal_heads: list[str] | None = None) -> dict:
    """승인 — **양측 CAS**(시행령 §6 3항): 검토가 전제한 승인본(`base`)이
    현행이고(승인본 측), 검토한 작업본(`expect_work`)이 승인 시점에도 그대로일
    때만(작업본 측) 성립한다. 어느 한쪽이 그 사이 달라지면 승인하지 않고 사용자의
    새 검토로 넘긴다 — 검토 뒤 에이전트가 더 쓴 변경까지 승인되는 일이 없게 한다.
    승인본을 검토한 작업본으로 갱신한다.

    `base`·`expect_work`는 **필수**다. 둘 중 하나가 None이면 CAS가 빈 비교가
    되므로 승인이 성립하지 않는다 — 영역을 판정할 수 없을 때(`approved_hash`·
    `working_tree_hash`가 None) CLI가 그 None을 그대로 넘기는 경로가 실제로
    있으므로, 그 자리에서 거부한다. 다만 **경로 진단이 먼저다** — 영역 자체가
    성립하지 않는 것이 원인이면 인자 탓으로 보고하지 않는다.

    예외는 **봉합 승인**뿐이다. stale(인과 극대 비유일)에서는 현행 승인본이
    하나로 정해지지 않아 걸 `base`가 없으므로 `base=None`으로 부르되, 대신
    사용자가 검토한 **갈래 집합**(`seal_heads` — 갈래 기록들의 rid)을 건다 —
    일반 승인의 `base`가 하던 "검토한 승인 상태에만 성립"을 봉합에서는 이
    집합이 맡는다. 프롬프트 사이 동기화로 새 갈래가 유입되면 집합이 어긋나
    거부된다 — 사용자가 본 적 없는 갈래를 함께 봉합하지 않는다. 성립한 기록이
    그 모든 head를 이어 분기를 봉합한다(Mechanism §3 5항 · 시행령 §6 3항의
    "해소는 사용자의 새 검토")."""
    with mutation_lock(vault):
        return approve_locked(vault, region, base, expect_work, reason, seal_heads)


def approve_locked(vault: Vault, region: str, base: str, expect_work: str,
                    reason: str = "", seal_heads: list[str] | None = None, *,
                    attested_update: bool = False, timings: dict | None = None) -> dict:
    """Shared CAS; updater already owns the mutation lock across its transaction."""
    d = resolve_in_root(vault, region)
    if d is None or not d.is_dir():
        raise ValueError(f"Region is not a directory inside the vault: {region}")
    reg = posix_rel(d, Path(os.path.realpath(vault.root)))
    recs = approvals.records(vault)
    st = approvals.state(vault, reg, recs)
    if st == "unprotected":
        raise ValueError(f"Not protected: {reg}")
    sealing = (st == "stale")
    if expect_work is None or (base is None) != sealing\
            or (seal_heads is not None) != sealing or (sealing and not seal_heads):
        raise ValueError(
            "To join the approval branches of a stale region, use base=None and pass the reviewed branch "
            f"heads in seal_heads — there is no single current approved snapshot: {reg}"
            if sealing else
            "Both base (the approved snapshot you reviewed) and expect_work (the working copy you reviewed) "
            "are required — neither CAS check can be skipped (use base=None with seal_heads only to join "
            "the approval branches of a stale region)")
    if sealing:
        now_heads = {r["rid"] for r in causal_maxima(recs, reg, None, "region")}
        if now_heads != set(seal_heads):
            raise ValueError(
                "The approval branches changed when records arrived from another device — review the "
                f"branches again before joining them: reviewed={sorted(seal_heads)} current="
                f"{sorted(now_heads)}")
    cur = approvals.approved_hash(vault, reg, recs)
    if not sealing and cur != base:
        raise ValueError(
            "The approved snapshot used for the review is no longer current (approved-snapshot CAS): "
            f"expected={base} current={cur}")
    # 작업본을 **한 번** 읽어 박제하고, 그 **같은** tree를 작업본 측 CAS에
    # 쓴다 — 검사한 상태와 박제한 상태가 언제나 동일해야 검토하지 않은 변경이
    # 끼어들 창(TOCTOU)이 없다. 별도 판독으로 검사하고 또 다른 판독을 박제하면
    # 그 사이 에이전트가 쓴 상태가 승인본이 된다.
    with timed(timings, "approval_snapshot"):
        accepted = region_tree.store_tree(vault, d)
    if accepted != expect_work:
        raise ValueError(
            "The working copy has changed since the review — review it again (working-copy CAS)")
    if not sealing and accepted == cur:
        raise ValueError("No changeset — no pending diff to approve")
    # 승인본 측 CAS를 **대장 잠금 안에서 다시** 본다 — 위 검사와 append 사이에
    # 영역 전수 판독(`region_tree.store_tree`)이 있어 창이 길다. 그 사이 다른 기기의 승인이
    # 동기화로 들어오면, 못 본 채 붙은 이 행이 그 기록의 인과 자식이 되어
    # 사용자가 검토한 적 없는 승인본을 조용히 대체하고 행의 base도 거짓이 된다.
    moves_seen = approvals.moves_boundary(vault)
    # Only Scope, Domain and Person can receive distillations. Keep the ordinary
    # flush for local edits, manual approvals and jobs bound through earlier moves.
    if attested_update and reg == "_governance" and not approvals.moves_since(vault, reg, recs):
        with timed(timings, "approval_boundary"):
            seen = provenance.boundary(vault)
    else:
        seen = _flush_and_provenance_boundary(vault, reg, accepted, timings=timings)
    return ledger_append(approvals.ledger_path(vault), {
        "kind": "approve", "region": reg, "base": base,
        "accepted": accepted, "moves_seen": moves_seen,
        "provenance_seen": seen, "reason": reason},
        expect=lambda recs2: (
            None if ({r["rid"] for r in causal_maxima(recs2, reg, None,
                                                      "region")}
                     == set(seal_heads) if sealing
                     else approvals.approved_hash(vault, reg, recs2) == base) else
            "The approved snapshot changed when records arrived from another device — review it again "
            f"(approved-snapshot CAS): expected={base} current={approvals.approved_hash(vault, reg, recs2)}"))


def _exact(vault: Vault, rel: str, names: dict | None = None) -> Path:
    """반려가 쓰거나 지울 rel의 실경로 — rel이 **바로 그 자리**일 때만.

    realpath가 다른 이름을 내면(대소문자만 바뀐 이름, 정션·링크 너머, vault 밖)
    그 경로로 쓰고 지우는 일은 사용자가 검토한 적 없는 다른 파일을 바꾼다 —
    방금 복원한 파일을 삭제 순회가 지우거나 남의 구획을 덮는다(실측). 판정은
    갱신과 같은 계약(core.canon_rel)이고, 어긋나면 쓰기 전에 반려 전체를 멈춘다.

    POSIX realpath는 대소문자·정규화를 접지 않는다(macOS 등 대소문자 무시 FS) —
    그래서 이미 있는 구성요소는 디렉터리 목록에 **그 이름 그대로** 있는지도 본다.
    `names`는 한 반려 안의 목록 캐시다."""
    c = canon_rel(vault.root, rel)
    names = {} if names is None else names
    q = Path(os.path.realpath(vault.root))
    for part in Path(c).parts if c else ():
        if not os.path.lexists(q / part):
            break                         # 여기부터는 새로 만든다 — 그 이름 그대로 생긴다
        if q not in names:
            names[q] = set(os.listdir(q))
        if part not in names[q]:
            c = None
            break
        q = q / part
    if c is None:
        raise ValueError(
            "Cannot revert this path as specified — its case or normalization differs, it crosses a "
            "junction or link, or it lies outside the vault. No changes were made. Restore the approved "
            f"name, remove the link, or approve the current state: {rel}")
    return Path(os.path.realpath(vault.root)) / c


def _case_only_same_target(vault: Vault, src: Path, origin: str) -> Path | None:
    """대소문자 비구분 FS에서 파일 또는 상위 폴더의 대소문자만 바뀐 원위치 경로를 복원한다."""
    orig_p = Path(origin)
    if orig_p.is_absolute() or any(part in ("", ".", "..") for part in orig_p.parts):
        return None
    resolved = resolve_in_root(vault, origin)
    if resolved is None or not resolved.exists() or not graph.same_file(src, resolved):
        return None
    root_real = Path(os.path.realpath(vault.root))
    cur = root_real
    for part in orig_p.parts:
        cur = cur / part
        if os.path.islink(cur):
            return None
    return cur if graph.same_file(src, cur) else None


def _resolve_unmove_pair(vault: Vault, at: str, origin: str, targets: set) -> tuple[Path, Path]:
    src = _exact(vault, at)
    case_cand = _case_only_same_target(vault, src, origin)
    if case_cand is not None and at != origin:
        if str(case_cand) in targets:
            raise ValueError(
                f"The original path is already occupied — clear it so the revert can undo the move: {origin}")
        return src, case_cand
    dst = _exact(vault, origin)
    if dst.exists() or str(dst) in targets:
        raise ValueError(
            f"The original path is already occupied — clear it so the revert can undo the move: {origin}")
    return src, dst


def _strip_md_ext(rel: str) -> str:
    return re.sub(r"\.md$", "", rel, flags=re.IGNORECASE)


def _rewrite_rel_prefix(rel: str, old_prefix: str, new_prefix: str) -> str:
    if rel == old_prefix:
        return new_prefix
    if rel.startswith(old_prefix + "/"):
        return new_prefix + rel[len(old_prefix):]
    return rel


def _plan_case_only_dir_swaps(unmoves: list[tuple[Path, Path]],
                              region_real: Path, root_real: Path) -> list[dict]:
    """대소문자 비구분 FS에서 상위 폴더 대소문자 개명(`sub/` → `Sub/`)의 영속 교체 계획을 세운다."""
    swaps: dict[tuple[str, str], tuple[Path, Path]] = {}
    for now_at, home in unmoves:
        for a, h in zip(now_at.parents, home.parents):
            if str(a) == str(h):
                break
            if (graph.same_file(a.parent, h.parent) and a.name != h.name
                    and a.is_dir() and h.is_dir() and graph.same_file(a, h)
                    and Path(os.path.realpath(a)).is_relative_to(region_real)):
                swaps[(str(a), str(h))] = (a, h)
    ordered = sorted(swaps.values(), key=lambda pair: len(pair[0].parts))
    planned: list[dict] = []
    for cur_dir, want_dir in ordered:
        cur_rel, want_rel = posix_rel(cur_dir, root_real), posix_rel(want_dir, root_real)
        for prev in planned:
            cur_rel = _rewrite_rel_prefix(cur_rel, prev["from"], prev["to"])
        tmp_rel = posix_rel(want_dir.parent / f".osk-revert-dir-{uuid.uuid4().hex[:12]}.tmp", root_real)
        planned.append({"from": cur_rel, "to": want_rel, "tmp": tmp_rel})
    return planned


def _run_one_dir_swap(vault: Vault, swap: dict, region_real: Path) -> None:
    from_rel, to_rel, tmp_rel = swap["from"], swap["to"], swap["tmp"]
    tmp_exact = nodefile.exact_rel_dir_exists(vault, tmp_rel)
    cur_exact = nodefile.exact_rel_dir_exists(vault, from_rel)
    want_exact = nodefile.exact_rel_dir_exists(vault, to_rel)
    want_path = nodefile.exact_rel_path(vault, to_rel)
    tmp_path = nodefile.exact_rel_path(vault, tmp_rel)
    if tmp_exact is not None:
        if (want_path is None or os.path.lexists(want_path) or cur_exact is not None
                or not Path(os.path.realpath(tmp_exact)).is_relative_to(region_real)):
            raise ValueError(
                "Revert recovery conflict — an unexpected entry at the destination folder path was left "
                "intact (journal and temporary folder preserved)")
        os.replace(tmp_exact, want_path)
        fsync_dir(want_path.parent)
        return
    if cur_exact is None or not Path(os.path.realpath(cur_exact)).is_relative_to(region_real):
        return
    if want_exact is not None and not graph.same_file(cur_exact, want_exact):
        raise ValueError(
            "Revert recovery conflict — an unexpected entry at the destination folder path was left intact "
            "(journal and folder preserved)")
    if tmp_path is None or want_path is None or os.path.lexists(tmp_path):
        raise ValueError(
            "Revert recovery conflict — an unexpected entry at the temporary folder path was left intact "
            "(journal and folder preserved)")
    os.replace(cur_exact, tmp_path)
    fsync_dir(tmp_path.parent)
    os.replace(tmp_path, want_path)
    fsync_dir(want_path.parent)


def _rewrite_unmoves_for_swaps(unmoves: list[tuple[Path, Path]], swaps: list[dict],
                               root_real: Path) -> list[tuple[Path, Path]]:
    if not swaps:
        return unmoves
    rewritten: list[tuple[Path, Path]] = []
    for now_at, home in unmoves:
        rel = posix_rel(now_at, root_real)
        for sw in swaps:
            rel = _rewrite_rel_prefix(rel, sw["from"], sw["to"])
        rewritten.append((root_real / rel, home))
    return rewritten


def _collect_journal_unmoves(vault: Vault, saved: dict | None,
                             unmoves: list[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """중단된 반려 저널에 남은 대소문자 폴더 교체 후속 이동(`sub.md`→`Sub.md`·영역 밖 원복)을 합친다."""
    if not saved or not saved.get("unmoves"):
        return unmoves
    root_real = Path(os.path.realpath(vault.root))
    swaps = saved.get("dir_swaps") or []
    seen_targets = {str(h) for _a, h in unmoves}
    out = list(unmoves)
    for raw_a, raw_h in saved["unmoves"]:
        cur_rel = raw_a
        for sw in swaps:
            cur_rel = _rewrite_rel_prefix(cur_rel, sw["from"], sw["to"])
        if cur_rel == raw_h or str(root_real / raw_h) in seen_targets:
            continue
        if nodefile.exact_rel_exists(vault, cur_rel) is None:
            continue
        src, dst = _resolve_unmove_pair(vault, cur_rel, raw_h, seen_targets)
        out.append((src, dst))
        seen_targets.add(str(dst))
    return out


def _apply_case_only_dir_swaps(vault: Vault, ctx: dict | None,
                               unmoves: list[tuple[Path, Path]],
                               region_real: Path) -> list[tuple[Path, Path]]:
    """저널에 영속화된 `dir_swaps`를 실행·복구하고, 후속 이동 경로를 갱신한다."""
    swaps = list((ctx or {}).get("dir_swaps") or ())
    if not swaps:
        return unmoves
    root_real = Path(os.path.realpath(vault.root))
    for sw in swaps:
        _run_one_dir_swap(vault, sw, region_real)
    rewritten = _rewrite_unmoves_for_swaps(unmoves, swaps, root_real)
    return _collect_journal_unmoves(vault, ctx, rewritten)


def _prune_empty_dirs(dirs: set[Path], region_real: Path) -> None:
    for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        cur = d
        while cur != region_real and Path(os.path.realpath(cur)).is_relative_to(region_real):
            try:
                cur.rmdir()
                fsync_dir(cur.parent)
            except OSError:
                break
            cur = cur.parent


def _unmove_replace(now_at: Path, home: Path) -> None:
    if str(now_at) == str(home):
        return
    if now_at.parent == home.parent and now_at.name != home.name and home.exists() and graph.same_file(now_at, home):
        tmp = home.parent / f".osk-revert-{uuid.uuid4().hex}.tmp"
        os.replace(now_at, tmp)
        os.replace(tmp, home)
    else:
        os.replace(now_at, home)


def _plan_unmoves(vault: Vault, region_dir: Path, table: dict[str, str],
                  rows: list[dict]) -> list[tuple[Path, Path]]:
    """반려가 되돌릴 **이동**의 목록 — (지금 자리, 원위치) 쌍. 계획만 하고
    아무것도 건드리지 않는다. 되돌릴 수 없는 이동이 있으면 거부한다.

    해석 단위는 rel이 아니라 **노드**다 — 한 노드의 이동 사슬(rows는 이미 생애
    경계로 잘려 있다)을 통째로 읽어 계획을 노드당 하나만 세운다. rel별로 두
    방향을 따로 해석하면 나갔다가 다른 자리로 재진입한 노드에 계획이 둘 잡혀
    복원이 중도에 깨진다.

    - **원위치** = 사슬에서 영역에 닿는(어느 끝이든 영역 안) **최초 hop의
      출발지** — 이 영역의 변경집합(시행령 §6 4항)이 노드를 처음 옮긴 자리다.
      영역에 닿지 않는 hop(밖↔밖 방랑)은 이 영역이 되돌릴 일이 아니다.
    - **현재 위치** = 사슬 마지막 hop의 도착지(실물·id 확인). 실물이 없으면
      승인본 재생성으로 족하다.
    - 원위치가 영역 안인데 승인본에 없으면 영역 안 생성분이다 — 이동이 아니라
      생성의 반려이므로 평소대로 지운다.
    - 원위치가 차 있으면 반려를 거부한다(사용자 파일을 덮지 않는다 — 치우면
      진행된다)."""
    if not rows:
        return []
    region_real = Path(os.path.realpath(region_dir))

    def _inside_rel(rel: str | None) -> bool:
        p = resolve_in_root(vault, rel or "")
        return p is not None and (p == region_real
                                  or str(p).startswith(str(region_real) + os.sep))

    cur = {rel: p for rel, p in region_tree.region_files(vault, region_dir)}
    cand = set()                          # 이 영역의 변경집합에 연루된 노드
    for rel in set(cur) - set(table):     # 추가분 — 이동으로 들어온 노드
        row = approvals.latest_move(rows, "to", rel)
        if row and signatures.id_of(cur[rel]) == row.get("node"):
            cand.add(row["node"])
    for rel in set(table) - set(cur):     # 소실분 — 이동으로 나간 노드
        row = approvals.latest_move(rows, "from", rel)
        if row and row.get("node"):
            cand.add(row["node"])
    plan, targets = [], set()
    for node in sorted(cand):
        chain = sorted((r for r in rows if r.get("node") == node),
                       key=lambda r: rid_key(r["rid"]))
        touching = [r for r in chain
                    if _inside_rel(r.get("from")) or _inside_rel(r.get("to"))]
        if not touching:
            continue
        origin = touching[0].get("from")  # 변경집합이 처음 옮긴 자리
        at = approvals.chain_position(vault, node, chain) # 실물로 확인한 현재 위치
        if at is None:
            continue                      # 실물 없음 — 승인본 재생성으로 족하다
        if origin == at:
            continue                      # 제자리 순환 — 되돌릴 위치 변화 없음
        if _inside_rel(origin) and origin not in table:
            continue                      # 영역 안 생성분 — 생성의 반려(삭제)
        src, dst = _resolve_unmove_pair(vault, at, origin or "", targets)
        plan.append((src, dst))
        targets.add(str(dst))
    return plan


def _plan_revert_unmoves(vault: Vault, region_dir: Path, reg: str, base: str,
                         table: dict[str, str], recs: list[dict]) -> list[tuple[Path, Path]]:
    unmoves = _plan_unmoves(vault, region_dir, table, approvals.moves_since(vault, reg, recs))
    return _collect_journal_unmoves(vault, _load_revert_journal(vault, reg, base), unmoves)


def revert(vault: Vault, region: str, base: str, expect_work: str, reason: str = "") -> dict:
    """반려 — 작업본을 승인본으로 **원상 복원**한다(시행령 §6 6항 · Mechanism
    §3 6항: 파일 복원을 마친 뒤에만 기록한다 — 기록에 실패해도 작업본이
    승인본과 같아졌으므로 clean으로 수렴할 뿐이다).

    `base`·`expect_work`는 **필수**다 — 반려는 파괴적이므로 사용자가 확인한
    그 변경집합(승인본 base → 작업본 expect_work)에만 성립해야 한다. 확인
    프롬프트 사이에 에이전트가 더 쓴 변경까지 '사용자가 승인한 반려'로 묶여
    사라지면 안 된다(approve의 양측 CAS와 같은 이유·같은 결속).

    영역 디렉터리가 통째로 사라진 경우도 복원 대상이다 — 승인본이 유효하면
    디렉터리를 다시 만들어 되돌린다. 보호가 되돌려야 할 가장 기본적인 사고가
    영역 삭제인데 그것만 수동 복구를 요구하면 장치의 뜻이 무너진다.

    반면 그 경로에 **디렉터리가 아닌 무언가가 있으면** 거부한다(pending으로
    남는다). 삭제와 달리 이쪽은 사용자가 치울 것이 눈앞에 있고(`rm` 한 번),
    엔진이 승인본에 없던 객체를 말없이 지우는 것은 반려의 범위가 아니다 —
    승인본 밖 물건을 지우는 것은 영역 **안**에서만 하는 일이다."""
    with mutation_lock(vault):   # 엔진이 내는 변경을 직렬화
        d = resolve_in_root(vault, region)
        if d is None:
            raise ValueError(f"Region is not a path inside the vault: {region}")
        if d.exists() and not d.is_dir():
            # 경로 진단이 인자 검사보다 **먼저**다 — 이 상태에서는 작업본을 판정할
            # 수 없어 호출부가 expect_work=None을 넘기게 되는데, 그때 인자 탓으로
            # 보고하면 사용자가 실제 원인(치울 객체)을 못 본다.
            raise ValueError(
                "An item at the region path is not a directory — remove it (rm) so the revert can restore "
                "the approved snapshot. The engine will not delete items outside the approved snapshot for "
                f"you: {region}")
        if base is None or expect_work is None:
            raise ValueError(
                "Both base (the approved snapshot you reviewed) and expect_work (the working copy you "
                "reviewed) are required — revert is destructive")
        reg = posix_rel(d, Path(os.path.realpath(vault.root)))
        recs = approvals.records(vault)
        st = approvals.state(vault, reg, recs)
        if st == "stale":
            raise ValueError(f"Region is stale — resolve causal divergence first: {reg}")
        if st == "unprotected":
            raise ValueError(f"Not protected: {reg}")
        cur = approvals.approved_hash(vault, reg, recs)
        if cur != base:
            raise ValueError(
                "Approved snapshot check failed — the snapshot used for the review is no longer current: "
                f"expected={base} current={cur}")
        table = region_tree.tree_table_for_region(vault, reg, base)
        if table is None:
            raise ValueError(
                "Cannot restore the approved snapshot — its manifest is missing or refers to a different "
                f"region: {base}")
        # 개정 전 형상의 승인본이면 **파괴 전에** 멈춘다(§3 4항). 제외 구획
        # 항목은 위에서 걸러졌으므로 복원이 그 자리를 덮지는 않지만, 그 승인본은
        # 새 규칙의 작업본 tree와 결코 같아질 수 없어 마지막 확인에서 어차피
        # 실패한다 — 그때는 다른 파일이 이미 되돌려진 뒤이고 기록은 남지 않는다.
        # 사용자가 할 일은 한 번의 승인이므로 그것을 말해 준다.
        # 개정 전 형상의 승인본이면 **반려하면서 이행한다**(§3 4항 마지막 문단).
        # 막지 않는다 — 막으면 그 영역의 일반 파일 변경을 버릴 길이 사라져,
        # 버리려던 것을 승인해야만 벗어나는 정반대 결과가 된다(리뷰 지적).
        # 제외 구획은 복원이 건드리지 않고(위 `table`에서 이미 걸러졌다),
        # 그 복원을 기록하는 `revert`가 다시 해석한 tree를 `base`로 적는다.
        stale_rels = region_tree.legacy_excluded(vault, base, reg)
        # **걸러내기가 작업본 스캔보다 많이 지우려 하면 멈춘다.** `table`은 승인본을
        # 지금 규칙으로 해석한 것이고 삭제 순회는 `region_files`가 연다 — 같은
        # 규칙을 두 곳에서 읽으므로 갈릴 수 있고, 갈리면 복원이 **승인본에 든 살아
        # 있는 파일을** 지운다. 그 뒤의 최종 확인은 잡지 못한다: 지운 결과로 다시
        # 계산한 해시가 같은 table에서 다시 유도한 해시와 맞아떨어져 삭제를
        # 확정해 버린다(4차 리뷰의 실측 경로). 그래서 파괴 전에, 두 해석을 서로
        # 대조해 한 번 확인한다 — 승인본에 있고 지금도 영역 파일로 열거되는
        # 자리는 복원 계획에 반드시 남아 있어야 한다.
        stored = region_tree.tree_table(vault, base) or {}
        live = {rel for rel, _ in region_tree.region_files(vault, d)}
        lost = sorted((live & set(stored)) - set(table))
        if lost:
            raise ValueError(
                "Revert aborted — the exclusion check and the working copy scan disagree. The restore plan "
                "would delete existing files listed in the approved snapshot: "
                + ", ".join(lost[:5]) + (" and others" if len(lost) > 5 else ""))
        discarded = region_tree.working_tree_hash(vault, reg)    # 복원 **전** — 실제로 버려지는 상태(감사)
        if discarded != expect_work:
            raise ValueError(
                "Working copy check failed — the changeset to discard differs from the one you reviewed. "
                f"Review it again: reviewed={expect_work} current={discarded}")

        unmoves = _plan_revert_unmoves(vault, d, reg, base, table, recs)  # 이동 복원 계획(무변)
        staged = _stage_tree(vault, d, table, unmoves)     # 준비 — 아직 아무것도 건드리지 않았다
        plan = _plan_provenance_revert(vault, d, reg, recs, table, unmoves, staged, discarded)
        # 준비를 마치고 **첫 쓰기 직전에** 두 전제를 다시 본다. 복원은 파괴적이므로
        # 전제는 기록의 정직성만이 아니라 파일을 건드리기 전에 유효해야 한다 —
        # 사후 검사는 기록만 막을 뿐 파괴는 이미 끝난 뒤다.
        if approvals.approved_hash(vault, reg) != base:
            raise ValueError("The approved snapshot changed when records arrived from another device — the "
                             f"working copy was left untouched: {reg}")
        work = region_tree.working_tree_hash(vault, reg)
        if work != expect_work:
            raise ValueError("Working copy check failed — the changeset to discard has changed since the "
                             f"review. Review it again: reviewed={expect_work} current={work}")
        # 여기부터 파괴적이다. 이동의 원상 복원이 먼저다 — 안으로 온 노드는
        # 삭제 순회가 보기 전에 원위치로 나가고, 밖으로 간 노드는 승인본 내용
        # 쓰기가 덮기 전에 제자리로 돌아온다(순서가 뒤면 밖의 내용이 승인본을
        # 덮거나 이동 노드가 삭제된다).
        discarded_ids = _region_node_ids(vault, d)
        revert_ctx = _apply_revert_files(vault, d, table, unmoves, staged, reg, base, plan)
        # 복원 완료 최종 확인 — 작업본 tree가 실제로 승인본과 일치할 때만 기록한다.
        # 삭제·쓰기가 부분 실패해 작업본이 여전히 pending인데도 '복원을 마친 뒤에만
        # 기록한다'(Mechanism §3 6항)는 계약이 지켜진 것처럼 감사 대장에 남지 않게
        # 한다(fail-closed) — 실패는 미기록으로 남아 다음 revert가 다시 시도한다.
        now = region_tree.working_tree_hash(vault, reg)
        record_base = base
        if now != base and stale_rels:
            # **이행.** 개정 전 승인본을 지금 규칙으로 다시 해석한 tree가 곧
            # 복원된 작업본이면, 그것이 이 영역의 승인본이다 — 내용은 하나도
            # 바뀌지 않고 manifest에서 제외 구획 항목만 빠진다. 저장소에 넣어야
            # 다음 판독이 해석할 수 있다(blob은 이미 전부 들어 있다).
            rederived = region_tree.store_put(vault, region_tree.manifest_blob(
                [[rel, table[rel]] for rel in sorted(table)]))
            if rederived == now:
                record_base = rederived
        if now != record_base:
            raise ValueError(
                "Restored state does not match the approved snapshot — revert was not recorded (fail-closed)")
        row = _record_revert(vault, reg, base, record_base, discarded, reason, plan)
        _post_revert_renames(vault, reg, revert_ctx)
        # Restoration may have returned a moved node to a different region.
        # A local receipt failure must not undo or obscure an already recorded revert.
        try:
            if discarded_ids and organization_store.state_path(vault).exists():
                idx = graph.Index(vault)
                if idx.scan_errors or idx.broken:
                    raise ValueError("incomplete node inventory")
                organization_store.forget(vault, discarded_ids.difference(idx.by_id))
        except (OSError, ValueError) as exc:
            row = dict(row, organization_warning=f"Reverted, but could not retire local tracking: {exc}")
        return row


def _record_revert(vault: Vault, reg: str, base: str, record_base: str, discarded: str,
                   reason: str, plan: dict | None) -> dict:
    """출처 취소까지 내구화한 뒤에만 동기화되는 반려 기록을 남긴다."""
    changed = f"The approved snapshot changed when records arrived from another device — check it again: {reg}"
    if plan:
        if (approvals.region_record(vault, reg) or {}).get("rid") != plan["prior"]:
            raise ValueError(changed)
        plan["restored"] = True
        atomic_write(provenance.revert_plan_path(vault), json.dumps(plan).encode())
        provenance.apply_revocations(vault, plan["targets"])
    row = ledger_append(approvals.ledger_path(vault), {
        "kind": "revert", "region": reg, "base": record_base, "discarded": discarded,
        "moves_seen": approvals.moves_boundary(vault), "reason": reason},
        expect=lambda recs: None if approvals.approved_hash(vault, reg, recs) == base else changed)
    if plan:
        provenance.revert_plan_path(vault).unlink(missing_ok=True)
    return row


def unprotect(vault: Vault, region: str, reason: str = "") -> dict:
    """보호영역 해제 — 미처리 변경집합이 있으면 승인 또는 반려로 먼저 처분한다
    (시행령 §6 5항). 상설 보호영역(위임 Facet·통치 구획·모듈 Facet)의 해제는
    제도 개정과 함께 한다 — 그 정책 판정은 사용자·CLI가 지고, 이 함수는 물리만
    본다."""
    with mutation_lock(vault):   # 엔진이 내는 변경을 직렬화
        d = resolve_in_root(vault, region)
        reg = posix_rel(d, Path(os.path.realpath(vault.root))) if d else str(region).rstrip("/")
        recs = approvals.records(vault)
        st = approvals.state(vault, reg, recs)
        if st == "stale":
            raise ValueError(f"Region is stale — resolve causal divergence first: {reg}")
        if st == "unprotected":
            raise ValueError(f"Not protected: {reg}")
        if st == "pending":
            raise ValueError(
                "A changeset is pending — approve or revert it before unprotecting the region (Bylaws §6(5))")
        provenance.finish_revert(vault)
        base = approvals.approved_hash(vault, reg, recs)
        return ledger_append(approvals.ledger_path(vault), {
            "kind": "unprotect", "region": reg,
            "base": base, "accepted": None, "reason": reason},
            expect=lambda recs2: (            # 유입된 승인을 해제로 덮지 않는다
                None if (approvals.state(vault, reg, recs2) == "clean"
                         and approvals.approved_hash(vault, reg, recs2) == base) else
                "The approval record changed when records arrived from another device — check it again "
                f"before unprotecting the region: {reg}"))


def _stage_path(vault: Vault, rel: str, names: dict, case_homes: dict[str, Path],
                dir_swaps: list[dict], root_real: Path) -> Path:
    if rel in case_homes:
        return case_homes[rel]
    pre_rel = rel
    for sw in reversed(dir_swaps):
        pre_rel = _rewrite_rel_prefix(pre_rel, sw["to"], sw["from"])
    if pre_rel != rel:
        _exact(vault, pre_rel, names)
        return root_real / rel
    return _exact(vault, rel, names)


def _stage_tree(vault: Vault, region_dir: Path, table: dict[str, str],
                unmoves: list[tuple[Path, Path]] = ()) -> list[tuple[Path, bytes]]:
    """복원할 내용을 **전부 메모리에 올린다** — 아직 아무것도 건드리지 않는다.

    blob이 없거나 **작업본의 경로 구조가 승인본과 충돌하면**(파일↔디렉터리가
    뒤바뀐 자리) 여기서 거부한다. **부분 복원**을 만들지 않는 것이 요점이다
    (반쯤 되돌아간 영역은 사용자가 검토할 수 없다). 준비와 반영을
    가르는 이유는 그 사이가 호출부가 전제를 마지막으로 확인할 자리이기
    때문이다 — 파괴가 시작된 뒤의 확인은 기록만 막을 뿐이다.

    table의 rel이 영역 안이라는 것은 `tree_table_for_region`이 이미 보장한다
    (그 함수를 거치지 않은 table은 복원의 근거가 아니다)."""
    root_real = Path(os.path.realpath(vault.root))
    region_real = Path(os.path.realpath(region_dir))
    dir_swaps = _plan_case_only_dir_swaps(unmoves, region_real, root_real)
    case_homes = {posix_rel(home, root_real): home for now_at, home in unmoves
                  if str(now_at) != str(home) and now_at.exists() and home.exists() and graph.same_file(now_at, home)}
    staged: list[tuple[Path, bytes]] = []
    names: dict = {}
    for rel, h in sorted(table.items()):
        p = _stage_path(vault, rel, names, case_homes, dir_swaps, root_real)  # 정체성 훼손·vault 밖은 여기서 거부
        # 구조 충돌은 **쓰기 전에** 잡는다. 작업본에서 파일↔디렉터리가 뒤바뀐
        # 평범한 재구성(예: `sub/` 디렉터리를 지우고 파일 `sub`를 만듦)이면,
        # 반영 도중 mkdir·replace가 실패해 앞선 파일만 덮인 **부분 복원**이 된다.
        if p.is_dir():
            raise ValueError(
                f"A directory occupies the restore path — fix the directory structure first: {rel}")
        for anc in p.parents:
            if anc == region_real:
                break
            if anc.exists() and not anc.is_dir():
                raise ValueError(
                    "An ancestor of the restore path is not a directory — fix the directory structure "
                    f"first: {rel} ({posix_rel(anc, Path(os.path.realpath(vault.root)))})")
        data = region_tree.store_get(vault, h)
        if data is None:
            raise ValueError(f"Cannot restore the file — a blob is missing from the approved snapshot: {rel} {h}")
        staged.append((p, data))
    return staged


def _apply_tree(vault: Vault, region_dir: Path, table: dict[str, str],
                staged: list[tuple[Path, bytes]]) -> None:
    """준비된 내용을 실제로 반영한다 — **여기부터가 파괴적이다.**

    영역째 사라진 경우의 디렉터리 재생성이 첫 mutation이다. 쓰기 도중 외부에서
    들어오는 변경까지 막지는 못한다 — 그 잔여 창은 이 프로세스 밖(git pull 등)
    이라 닫을 수 없고, 그때는 영역이 pending으로 남아 다음 반려가 새 승인본으로
    복원한다."""
    mkdirs_durable(region_dir)
    # 2) 승인본 내용으로 원자 교체 — 엔트리까지 내구화한다(revert 기록이 뒤따른다)
    for p, data in staged:
        atomic_write(p, data)
    # 3) manifest에 없는 현재 파일 제거 (에이전트가 추가한 것)
    #    삭제 실패(권한 등)는 삼키지 않는다 — 조용히 넘기면 작업본이 승인본과
    #    다른 채로 남는데도 revert가 완료된 것처럼 기록될 수 있다.
    for rel, p in region_tree.region_files(vault, region_dir):
        if rel not in table:
            try:
                p.unlink()
            except FileNotFoundError:
                pass                      # 이미 없음 — 정상
            except OSError as e:
                raise ValueError(
                    f"Restore incomplete — failed to delete a file outside the approved snapshot: {rel} ({e})") from e
            fsync_dir(p.parent)           # 삭제 엔트리 내구화


def _snapshot_pre_revert(reverted_renames: list[tuple[Path, Path]],
                         staged: list[tuple[Path, bytes]]) -> dict[str, tuple[Path, bytes]]:
    pre: dict[str, tuple[Path, bytes]] = {}
    for now_at, home in reverted_renames:
        try:
            raw = now_at.read_bytes()
            nid = contract.parse_bytes(now_at, raw).id
        except (OSError, ValueError):
            continue
        if nid:
            pre[nid] = (home, raw)
    for p, data in staged:
        try:
            if not p.is_file() or p.name not in os.listdir(p.parent):
                continue
            raw = p.read_bytes()
            if raw == data:
                continue
            nid = contract.parse_bytes(p, raw).id
        except (OSError, ValueError):
            continue
        if nid and nid not in pre:
            pre[nid] = (p, raw)
    return pre


def _rel_in_region(vault: Vault, rel: str | None, region_real: Path) -> bool:
    p = resolve_in_root(vault, rel or "")
    return p is not None and (p == region_real or str(p).startswith(str(region_real) + os.sep))


def _node_path_rewritten_hops(vault: Vault, chain: list[dict], region_real: Path,
                              root_real: Path) -> list[tuple[Path, Path]]:
    first = next((i for i, r in enumerate(chain)
                  if _rel_in_region(vault, r.get("from"), region_real)
                  or _rel_in_region(vault, r.get("to"), region_real)), None)
    if first is None:
        return []
    hops: list[tuple[Path, Path]] = []
    for hop in reversed(chain[first:]):
        if hop.get("path_rewritten") and hop.get("to") and hop.get("from") and hop["to"] != hop["from"]:
            hops.append((root_real / hop["to"], root_real / hop["from"]))
    return hops


def _path_rewritten_moves(vault: Vault, region_real: Path, root_real: Path, reg: str,
                          unmoves: list[tuple[Path, Path]]) -> list[tuple[Path, Path]]:
    """`_plan_unmoves`가 되돌리는 사슬(영역 최초 접촉 hop 이후) 중 실제 `path_rewritten=True` hop을 역순 추출한다."""
    rows = approvals.moves_since(vault, reg)
    if not rows:
        return []
    out: list[tuple[Path, Path]] = []
    for now_at, home in unmoves:
        if now_at.stem != home.stem or str(now_at) == str(home):
            continue
        nid = signatures.id_of(now_at)
        if not nid:
            continue
        chain = sorted((r for r in rows if r.get("node") == nid), key=lambda r: rid_key(r["rid"]))
        out.extend(_node_path_rewritten_hops(vault, chain, region_real, root_real))
    return out


def _collect_outside_for_one(vault: Vault, idx, region_real: Path, root_real: Path,
                             region_regs: set[str], now_at: Path, home: Path,
                             staged: dict[Path, list], *, force_path_only: bool = False,
                             exiting_reals: set[Path] = frozenset()) -> None:
    old_stem = now_at.stem
    new_target = _strip_md_ext(posix_rel(home, root_real)) if force_path_only else home.stem
    old_rel = posix_rel(now_at, root_real)
    path_only = force_path_only or any(not graph.same_file(c, now_at) for c in idx.candidates(old_stem))
    tokens = list(dict.fromkeys((old_stem, unicodedata.normalize("NFC", old_stem),
                                 unicodedata.normalize("NFD", old_stem))))
    for p in idx.mentioning(tokens):
        p_real = Path(os.path.realpath(p))
        if p_real.is_relative_to(region_real) and p_real not in exiting_reals:
            continue
        if set(approvals.containing_regions(vault, p)) - region_regs:
            continue
        if p in staged:
            raw_before = staged[p][1]
        else:
            try:
                raw_before = p.read_bytes()
            except OSError as e:
                raise ValueError(
                    "Revert aborted — could not read a back-reference outside the region: "
                    f"{posix_rel(p, vault.root)} ({e})") from e
        try:
            node = contract.parse_bytes(p, raw_before)
        except ValueError:
            continue
        status, new_bytes = nodefile.render_backlink_bytes(
            p, raw_before, node, vault, old_stem, now_at, old_rel, new_target, path_only=path_only)
        if status != "ok" or new_bytes is None:
            continue
        if p in staged:
            staged[p][1] = new_bytes
        else:
            staged[p] = [raw_before, new_bytes, node.id]


def _plan_outside_reverts(vault: Vault, region_dir: Path,
                          reverted_renames: list[tuple[Path, Path]],
                          path_moves: list[tuple[Path, Path]] = (),
                          unmoves: list[tuple[Path, Path]] = ()) -> list[tuple[Path, bytes, bytes, str]]:
    if not reverted_renames and not path_moves:
        return []
    idx = graph.Index(vault)
    root_real = Path(os.path.realpath(vault.root))
    region_real = Path(os.path.realpath(region_dir))
    region_regs = set(approvals.containing_regions(vault, region_dir / "x.md"))
    exiting = {Path(os.path.realpath(a)) for a, h in unmoves
               if not Path(os.path.realpath(h)).is_relative_to(region_real)}
    staged: dict[Path, list] = {}
    for now_at, home in reverted_renames:
        _collect_outside_for_one(vault, idx, region_real, root_real, region_regs, now_at, home, staged,
                                 exiting_reals=exiting)
    for now_at, home in path_moves:
        _collect_outside_for_one(vault, idx, region_real, root_real, region_regs, now_at, home, staged,
                                 force_path_only=True, exiting_reals=exiting)
    return [(p, orig_b, cur_b, nid) for p, (orig_b, cur_b, nid) in staged.items() if cur_b != orig_b]


def _revert_journal_path(vault: Vault, reg: str) -> Path:
    root = os.path.normcase(os.path.realpath(vault.root))
    key = hashlib.sha256(f"{root}\0{reg}".encode()).hexdigest()[:16]
    return local_lock_path(f"osk-revert-{key}.json", vault.root)


def _load_revert_journal(vault: Vault, reg: str, base: str) -> dict | None:
    p = _revert_journal_path(vault, reg)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1:
        return None
    if data.get("region") != reg or data.get("base") != base:
        _clear_revert_journal(vault, reg)
        return None
    return data


def _save_revert_journal(vault: Vault, reg: str, data: dict) -> None:
    nodefile.write_file(_revert_journal_path(vault, reg),
                        json.dumps(data, ensure_ascii=False, sort_keys=True).encode())


def _clear_revert_journal(vault: Vault, reg: str) -> None:
    try:
        _revert_journal_path(vault, reg).unlink(missing_ok=True)
    except OSError:
        pass


def _build_revert_journal(vault: Vault, reg: str, base: str,
                          reverted_renames: list[tuple[Path, Path]],
                          path_moves: list[tuple[Path, Path]],
                          dir_swaps: list[dict],
                          unmoves: list[tuple[Path, Path]],
                          pre_revert: dict[str, tuple[Path, bytes]],
                          outside_plan: list[tuple[Path, bytes, bytes, str]]) -> dict:
    root_real = Path(os.path.realpath(vault.root))
    return {
        "version": 1, "region": reg, "base": base,
        "renames": [[posix_rel(now_at, root_real), posix_rel(home, root_real)]
                    for now_at, home in reverted_renames],
        "path_moves": [[posix_rel(now_at, root_real), posix_rel(home, root_real)]
                       for now_at, home in path_moves],
        "dir_swaps": dir_swaps,
        "unmoves": [[posix_rel(now_at, root_real), posix_rel(home, root_real)]
                    for now_at, home in unmoves],
        "pre_revert": {nid: [posix_rel(p, root_real), raw.decode("utf-8")]
                       for nid, (p, raw) in pre_revert.items()},
        "outside": [{"path": posix_rel(p, vault.root), "id": nid,
                     "old_hash": sha256_bytes(orig_b), "new_hash": sha256_bytes(new_b),
                     "old_text": orig_b.decode("utf-8"), "new_text": new_b.decode("utf-8")}
                    for p, orig_b, new_b, nid in outside_plan],
    }


def _new_rel_pairs(pairs: list[tuple[Path, Path]], existing: list | None,
                   root_real: Path) -> list[tuple[Path, Path]]:
    seen = {tuple(x) for x in existing or ()}
    return [(a, h) for a, h in pairs if (posix_rel(a, root_real), posix_rel(h, root_real)) not in seen]


def _extend_revert_journal(vault: Vault, d: Path, reg: str, base: str, saved: dict,
                           reverted_renames: list[tuple[Path, Path]],
                           path_moves: list[tuple[Path, Path]],
                           dir_swaps: list[dict],
                           unmoves: list[tuple[Path, Path]],
                           staged: list[tuple[Path, bytes]]) -> None:
    root_real = Path(os.path.realpath(vault.root))
    extra_r = _new_rel_pairs(reverted_renames, saved.get("renames"), root_real)
    extra_p = _new_rel_pairs(path_moves, saved.get("path_moves"), root_real)
    extra_u = _new_rel_pairs(unmoves, saved.get("unmoves"), root_real)
    seen_s = {(s["from"], s["to"]) for s in saved.get("dir_swaps") or ()}
    extra_s = [s for s in dir_swaps if (s["from"], s["to"]) not in seen_s]
    if not (extra_r or extra_p or extra_s or extra_u):
        return
    if extra_r or extra_p:
        more = _build_revert_journal(
            vault, reg, base, extra_r, extra_p, [], [],
            _snapshot_pre_revert([*extra_r, *extra_p], staged),
            _plan_outside_reverts(vault, d, extra_r, extra_p, unmoves))
        saved.setdefault("renames", []).extend(more["renames"])
        saved.setdefault("path_moves", []).extend(more["path_moves"])
        for nid, val in more["pre_revert"].items():
            saved.setdefault("pre_revert", {}).setdefault(nid, val)
        have_paths = {e["path"] for e in saved.get("outside") or ()}
        saved.setdefault("outside", []).extend(e for e in more["outside"] if e["path"] not in have_paths)
    if extra_s:
        saved.setdefault("dir_swaps", []).extend(extra_s)
    if extra_u:
        saved.setdefault("unmoves", []).extend(
            [posix_rel(a, root_real), posix_rel(h, root_real)] for a, h in extra_u)
    _save_revert_journal(vault, reg, saved)


def _merge_revert_journal(vault: Vault, d: Path, reg: str, base: str,
                          unmoves: list[tuple[Path, Path]],
                          staged: list[tuple[Path, bytes]]) -> tuple[dict | None, bool]:
    saved = _load_revert_journal(vault, reg, base)
    root_real, region_real = Path(os.path.realpath(vault.root)), Path(os.path.realpath(d))
    reverted_renames = [(a, h) for a, h in unmoves if a.stem != h.stem]
    path_moves = _path_rewritten_moves(vault, region_real, root_real, reg, unmoves)
    dir_swaps = _plan_case_only_dir_swaps(unmoves, region_real, root_real)
    if saved is None:
        if not reverted_renames and not dir_swaps and not path_moves:
            return None, False
        outside_plan = _plan_outside_reverts(vault, d, reverted_renames, path_moves, unmoves)
        pre_revert = _snapshot_pre_revert([*reverted_renames, *path_moves], staged)
        data = _build_revert_journal(
            vault, reg, base, reverted_renames, path_moves, dir_swaps, unmoves, pre_revert, outside_plan)
        _save_revert_journal(vault, reg, data)
        return data, True
    _extend_revert_journal(vault, d, reg, base, saved, reverted_renames, path_moves, dir_swaps, unmoves, staged)
    return saved, False


def _rollback_outside_reverts(written: list[tuple[Path, bytes]]) -> None:
    for wp, orig_b in reversed(written):
        try:
            nodefile.write_file(wp, orig_b)
        except OSError:
            pass


def _live_reverse_outside(vault: Vault, p: Path, cur_bytes: bytes,
                          renames: list[tuple[Path, Path]],
                          path_moves: list[tuple[Path, Path]] = ()) -> tuple[bytes, str] | None:
    try:
        node = contract.parse_bytes(p, cur_bytes)
    except ValueError:
        return None
    root_real = Path(os.path.realpath(vault.root))
    raw = cur_bytes
    rules = [*(
        (a.stem, a, posix_rel(a, root_real), h.stem, False) for a, h in renames
    ), *(
        (a.stem, a, posix_rel(a, root_real), _strip_md_ext(posix_rel(h, root_real)), True) for a, h in path_moves
    )]
    for old_stem, now_at, old_rel, new_target, path_only in rules:
        status, new_b = nodefile.render_backlink_bytes(
            p, raw, node, vault, old_stem, now_at, old_rel, new_target, path_only=path_only)
        if status == "ok" and new_b is not None:
            raw = new_b
            node = contract.parse_bytes(p, raw)
    return (raw, node.id) if raw != cur_bytes else None


def _verify_outside_boundary(vault: Vault, p: Path, alt_path: str | None,
                             region_regs: set[str]) -> None:
    for cand in (p, resolve_in_root(vault, alt_path) if alt_path else None):
        if cand is None:
            continue
        other = set(approvals.containing_regions(vault, cand)) - region_regs
        if other:
            raise ValueError(
                "Aborted while resuming the revert journal — a back-reference outside the region belongs to "
                f"another protected region (journal preserved): {posix_rel(cand, vault.root)} ("
                f"{', '.join(sorted(other))})")


def _reconcile_outside_entry(vault: Vault, entry: dict,
                             renames: list[tuple[Path, Path]],
                             path_moves: list[tuple[Path, Path]] = (),
                             alt_path: str | None = None) -> tuple[Path | None, bytes, bytes, str, bool]:
    p = resolve_in_root(vault, entry["path"])
    if (p is None or not p.is_file()) and alt_path:
        p = resolve_in_root(vault, alt_path)
    if p is None or not p.is_file():
        return None, b"", b"", "", False
    try:
        cur_bytes = p.read_bytes()
    except OSError as e:
        raise ValueError(
            f"Revert aborted — could not read a back-reference outside the region: {entry['path']} ({e})") from e
    old_b, new_b = entry["old_text"].encode("utf-8"), entry["new_text"].encode("utf-8")
    cur_h, expected_id = sha256_bytes(cur_bytes), entry.get("id") or ""
    if cur_h == entry["new_hash"]:
        return p, old_b, new_b, expected_id, False
    try:
        cur_node = contract.parse_bytes(p, cur_bytes)
    except ValueError as e:
        if expected_id:
            raise ValueError(
                "Aborted while resuming the revert journal — cannot read the back-reference node outside "
                f"the region (journal preserved): {posix_rel(p, vault.root)} ({e})") from e
        return None, b"", b"", "", False
    if expected_id and cur_node.id != expected_id:
        raise ValueError(
            "Aborted while resuming the revert journal — the back-reference node outside the region has a "
            f"different ID (journal preserved): {posix_rel(p, vault.root)} (expected={expected_id}, current="
            f"{cur_node.id})")
    if cur_h == entry["old_hash"]:
        return p, old_b, new_b, expected_id or cur_node.id, True
    live = _live_reverse_outside(vault, p, cur_bytes, renames, path_moves)
    return (p, cur_bytes, live[0], live[1], True) if live is not None else (None, b"", b"", "", False)


def _apply_outside_journal(vault: Vault, d: Path, ctx: dict, reg: str, *,
                           rollback_on_fail: bool) -> dict[str, tuple[bytes, bytes]]:
    root_real = Path(os.path.realpath(vault.root))
    region_regs = set(approvals.containing_regions(vault, d / "x.md"))
    renames = [(root_real / a, root_real / h) for a, h in ctx.get("renames") or ()]
    path_moves = [(root_real / a, root_real / h) for a, h in ctx.get("path_moves") or ()]
    unmove_map = {a: h for a, h in ctx.get("unmoves") or ()}
    ops: list[tuple[Path, bytes, bytes, str, bool]] = []
    for entry in ctx.get("outside") or ():
        alt_path = unmove_map.get(entry["path"])
        op = _reconcile_outside_entry(vault, entry, renames, path_moves, alt_path=alt_path)
        if op[0] is None:
            continue
        if op[4]:
            _verify_outside_boundary(vault, op[0], alt_path, region_regs)
        ops.append(op)
    written: list[tuple[Path, bytes]] = []
    mech: dict[str, tuple[bytes, bytes]] = {}
    for p, orig_b, new_b, nid, need_write in ops:
        if need_write:
            try:
                nodefile.write_file(p, new_b)
            except OSError as e:
                if rollback_on_fail:
                    _rollback_outside_reverts(written)
                    _clear_revert_journal(vault, reg)
                raise ValueError(
                    "Revert aborted — could not restore a back-reference outside the region: "
                    f"{posix_rel(p, vault.root)} ({e})") from e
            written.append((p, orig_b))
        if nid:
            mech[nid] = (orig_b, new_b)
    return mech


def _region_node_ids(vault: Vault, region_dir: Path, unmoves: list[tuple[Path, Path]] = ()) -> set[str]:
    out: set[str] = set()
    for _rel, p in region_tree.region_files(vault, region_dir):
        if p.suffix.lower() == ".md" and (nid := signatures.id_of(p)):
            out.add(nid)
    for now_at, _home in unmoves:
        if now_at.suffix.lower() == ".md" and now_at.is_file() and (nid := signatures.id_of(now_at)):
            out.add(nid)
    return out


def _apply_revert_files(vault: Vault, d: Path, table: dict[str, str],
                        unmoves: list[tuple[Path, Path]],
                        staged: list[tuple[Path, bytes]],
                        reg: str, base: str, plan: dict | None) -> dict | None:
    ctx, is_fresh = _merge_revert_journal(vault, d, reg, base, unmoves, staged)
    if plan:
        atomic_write(provenance.revert_plan_path(vault), json.dumps(plan).encode())
    if ctx is not None:
        ctx["outside_mech"] = _apply_outside_journal(vault, d, ctx, reg, rollback_on_fail=is_fresh)
    region_real = Path(os.path.realpath(d))
    leftover_dirs = {now_at.parent for now_at, home in unmoves if str(now_at.parent) != str(home.parent)}
    unmoves = _apply_case_only_dir_swaps(vault, ctx, unmoves, region_real)
    for now_at, home in unmoves:
        if str(now_at) == str(home):
            continue
        mkdirs_durable(home.parent)
        _unmove_replace(now_at, home)
        fsync_dir(home.parent)        # revert 기록보다 엔트리가 먼저 내구화
        fsync_dir(now_at.parent)
    _apply_tree(vault, d, table, staged)
    _prune_empty_dirs(leftover_dirs, region_real)
    return ctx


def _is_mechanical_revert_body(vault: Vault, root_real: Path,
                               reverted_renames: list[tuple[Path, Path]],
                               pre_b: bytes, post_b: bytes,
                               path_moves: list[tuple[Path, Path]] = ()) -> bool:
    pre_body = pre_b[contract.body_offset(pre_b):].decode("utf-8", errors="replace")
    post_body = post_b[contract.body_offset(post_b):].decode("utf-8", errors="replace")
    if pre_body == post_body:
        return False
    rewritten = pre_body
    for now_at, home in reverted_renames:
        rewritten, _ = nodefile.rewrite_wikilinks(
            rewritten, vault, now_at.stem, now_at, posix_rel(now_at, root_real), home.stem)
    for now_at, home in path_moves:
        rewritten, _ = nodefile.rewrite_wikilinks(
            rewritten, vault, now_at.stem, now_at, posix_rel(now_at, root_real),
            _strip_md_ext(posix_rel(home, root_real)), path_only=True)
    return rewritten == post_body


def _outside_region_node_ids(idx: graph.Index, region_real: Path, destinations: dict[Path, Path]) -> set[str]:
    def outside(p):
        return not Path(os.path.realpath(destinations.get(p, p))).is_relative_to(region_real)

    out: set[str] = set()
    for nid, (p, _meta) in idx.by_id.items():
        if outside(p):
            out.add(nid)
    for nid, paths in idx.dup_ids.items():
        if any(outside(p) for p in paths):
            out.add(nid)
    return out


def _approved_blob_for_job(vault: Vault, table: dict[str, str], job: dict,
                           idx_box: list, rec_box: list) -> bool:
    rel = job["target"].get("path")
    order = ([rel] if isinstance(rel, str) and rel in table else []) + [
        k for k in table if k != rel and k.endswith(".md")]
    for entry_rel in order:
        blob = region_tree.store_get(vault, table[entry_rel])
        if blob is None or not distillation_store.target_matches_bytes(job["target"], Path(entry_rel), blob):
            continue
        if not idx_box:
            idx_box.append(graph.Index(vault))
        if not rec_box:
            rec_box.append(raw.Records(vault))
        if distillation_store.approved_blob_matches(vault, job, entry_rel, blob, idx_box[0], rec_box[0]):
            return True
    return False


def _flush_one_pending(vault: Vault, reg: str, table: dict[str, str],
                       rows: list[dict], job: dict, idx_box: list, rec_box: list) -> str | None:
    if job.get("kind") == "covered":
        return None
    eid, target = job.get("provenance_event_id"), job.get("target")
    if not (isinstance(eid, str) and eid and isinstance(target, dict) and target.get("id")):
        return None
    if provenance.event_state_for_id(rows, eid) != "absent":
        return None
    tpath = str(target.get("path") or "")
    if not (reg in (job.get("provenance_region_heads") or {}) or tpath == reg or tpath.startswith(reg + "/")):
        return None
    if not _approved_blob_for_job(vault, table, job, idx_box, rec_box):
        return None
    srcs = job.get("provenance_sources") or job["sources"]
    return provenance.record_distilled(
        vault, job["key"], target["id"], srcs,
        event_id=eid, region_heads=job.get("provenance_region_heads"),
        accepted_regions=job.get("provenance_accepted_regions"))


def _flush_and_provenance_boundary(vault: Vault, reg: str, accepted: str, *, timings=None) -> list[str]:
    """승인 직전 이 영역 승인본에 이미 반영된 로컬 미완료 증류 출처를 먼저 원장에 flush해
    `provenance_seen`에 정식 포함한다(#491 Step 2a). flush나 경계 포함이 실패하면 승인을 중단한다."""
    table = region_tree.tree_table_for_region(vault, reg, accepted) or {}
    rows = provenance.read_rows(vault)
    flushed: set[str] = set()
    idx_box: list = []
    rec_box: list = []
    with timed(timings, "approval_scan"):
        for _jpath, job in distillation_store.iter_jobs(vault):
            eid = _flush_one_pending(vault, reg, table, rows, job, idx_box, rec_box)
            if eid:
                flushed.add(eid)
    with timed(timings, "approval_boundary"):
        b = provenance.boundary(vault)
    if flushed and not (flushed <= provenance.accepted_event_ids(provenance.read_rows(vault), set(b))):
        raise ValueError("Could not verify the provenance ledger boundary before approval. Nothing was approved.")
    return b


def _covered_survives_fn(vault: Vault, staged: list[tuple[Path, bytes]]):
    """복원 직후의 본문은 이미 준비한 승인본 바이트다. 중복 ID에는 유일한 근거가 없다."""
    bodies = {}
    for path, data in staged:
        if not placement.is_md(path.name) or not placement.is_node_home(placement.space_of(vault, path)):
            continue
        try:
            node = contract.parse_bytes(path, data)
        except ValueError:
            continue
        bodies[node.id] = node.body if node.id not in bodies else None

    def _check(nid: str, covered_by: str) -> bool:
        body = bodies.get(nid)
        return body is not None and prose.validate_covered_by(body, covered_by)[1] is None

    return _check


def _plan_provenance_revert(vault: Vault, region_dir: Path, reg: str, pre_recs: list[dict],
                            table: dict[str, str], unmoves: list[tuple[Path, Path]],
                            staged: list[tuple[Path, bytes]], discarded: str) -> dict | None:
    """이동의 최종 위치와 복원될 본문으로 취소할 이벤트를 첫 쓰기 전에 정한다."""
    pending = provenance.finish_revert(vault, retry_region=reg)
    rows = ledger_read(vault.provenance)
    if not rows and not pending:
        return None
    accepted_heads, accepted_rids = approvals.accepted_provenance_state(vault, reg, pre_recs)
    idx = graph.Index(vault)
    region_real = Path(os.path.realpath(region_dir))
    outside = _outside_region_node_ids(idx, region_real, dict(unmoves))
    targets = provenance.revert_targets(
        rows, reg, accepted_heads, outside, _region_node_ids(vault, region_dir, unmoves),
        accepted_region_rids=accepted_rids,
        covered_survives=_covered_survives_fn(vault, staged))
    targets.update(pending)
    if not targets:
        return None
    return {"targets": targets, "region": reg, "prior": approvals.region_record(vault, reg, pre_recs)["rid"],
            # 재시도도 중단될 수 있다. 부분 복원된 tree를 미실행의 증거로 쓰지 않는다.
            "before_tree": None if pending else discarded,
            "target_tree": sha256_bytes(region_tree.manifest_blob(sorted(table.items()))), "restored": False}


def _post_revert_renames(vault: Vault, reg: str, revert_ctx: dict | None) -> None:
    """보호영역 반려로 되돌려진 개명에 맞춰 재검토 승계와 로컬 증류 영수증을 정합화한다(#442)."""
    if revert_ctx is not None:
        idx = graph.Index(vault)
        root_real = Path(os.path.realpath(vault.root))
        reverted_renames = [(root_real / a, root_real / h) for a, h in revert_ctx.get("renames") or ()]
        path_moves = [(root_real / a, root_real / h) for a, h in revert_ctx.get("path_moves") or ()]
        mechanical: dict[str, tuple[bytes, bytes]] = dict(revert_ctx.get("outside_mech") or {})
        for nid, (rel_p, pre_text) in (revert_ctx.get("pre_revert") or {}).items():
            restored_p = root_real / rel_p
            if not restored_p.is_file():
                continue
            try:
                post_b = restored_p.read_bytes()
            except OSError:
                continue
            pre_b = pre_text.encode("utf-8")
            if _is_mechanical_revert_body(vault, root_real, reverted_renames, pre_b, post_b, path_moves):
                mechanical[nid] = (pre_b, post_b)
        if mechanical:
            rechecks.carry_mechanical_edits(vault, idx, mechanical)
        distillation_store.restore_on_revert(vault, mechanical=mechanical)
        _clear_revert_journal(vault, reg)
        return
    distillation_store.restore_on_revert(vault)
