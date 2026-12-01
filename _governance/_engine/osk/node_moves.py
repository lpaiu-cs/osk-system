"""osk.node_moves — 노드와 군집의 이동, 경유 노드의 폐기.

이동은 파일의 자리만 바꾼다 — id와 본문은 그대로다. 계획을 세워 한꺼번에 옮기고, 보호영역의 이동
기록과 허브의 Link를 함께 맞춘다. `write`와 같은 전역 변경 잠금 안에서 돈다."""
from __future__ import annotations
import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path
from .core import (ID_RE, local_lock_path, mutation_lock, now_kst, posix_rel, resolve_in_root,
                   sha256_bytes, sha256_file)
from . import (approvals, cluster_gate, contract, distillation, distillation_store, evidence, graph,
               node_checks, nodefile, rechecks, scope_memory, placement)
from .errors import WriteError
from .naming import Listing, name_collision, portable_name_key, title_errors
from .vault import Vault


def _plan_move(vault: Vault, name: str, dest_dir: Path, dest_space: str, idx):
    """이동 하나의 **검사만** 수행하고 (원본, 목표, 노드)를 낸다 — 아무것도
    쓰지 않는다.

    `move_nodes`가 전부-아니면-전무이려면 **검사를 전부 먼저** 돌려야 한다.
    검사와 실행이 한 덩이면 절반 옮긴 상태가 남고, 그 상태는 허브 배선이
    어중간해 사람이 무엇을 되돌릴지 알기 어렵다."""
    path = nodefile.live_locate(vault, name, idx)
    if path is None or not path.is_file():
        # 결과를 함께 말한다 — "전부 아니면 전무"를 문안으로만 약속하면 받는
        # 쪽이 못 믿고 확인 질의를 한 번 더 한다(표면 감사 실측).
        raise WriteError(f"노드 없음: {name} — 아무것도 옮기지 않았다")
    cluster_gate.reject_governance(placement.space_of(vault, path))
    # 허브 노드는 이름이 군집에 결박한다 (시행령 §3 6항) — 밖으로 나가면
    # 군집이 허브를 잃고, 도착지에는 남의 군집 이름을 단 노드가 앉는다.
    # 하위 허브도 같은 식으로 걸린다(`placement.is_hub`) — 하위 군집의 재편은
    # 허브만 옮기는 일이 아니라 폴더째 옮기는 일이므로 `move_cluster`가 맡는다.
    if placement.is_hub(path):
        raise WriteError(
            "허브 노드는 군집 밖으로 이동할 수 없다 — 옮기지 않았다",
            [f"`{name}`은 `= …/{path.parent.name}` 군집의 동명 허브 노드다"
             f"(시행령 §3 6항). 군집째 옮기려면 `move_cluster`를 쓴다"])
    target = dest_dir / path.name
    dst_kind = placement.space_of(vault, target)   # 소속은 노드 파일 경로로 판정한다
    cluster_gate.require_node_cluster(dst_kind, dest_space)
    clash = name_collision(dest_dir, path.stem)
    if clash is not None:
        raise WriteError(
            f"목적지에 이미 있는 이름이다: {clash} — 대소문자나 유니코드 "
            f"정규화만 달라도 NTFS·APFS에서 같은 경로가 된다")
    try:
        n = contract.parse(path)
    except (OSError, ValueError) as e:
        raise WriteError(f"파손된 노드다 — 수동 확인이 먼저다: {name} ({e})")
    # pin은 **군집 경로 또는 노드 id**를 대상으로 한다(Mechanism §6 1항 ·
    # 시행령 §3 4항 "필요하면 개별 노드의 배치에도 붙일 수 있다"). 구판은
    # 디렉토리만 대조해 노드 pin이 이동에서 조용히 무시됐다. 판독을 위로
    # 옮겨 id를 손에 쥔 뒤 함께 본다.
    if cluster_gate.pinned(vault, posix_rel(path.parent, vault.root) + "/",
               posix_rel(dest_dir, vault.root) + "/", n.id):
        raise WriteError(
            "pin으로 고정됐거나 pin 판정이 미확정이다 — 자동 재배정에서 제외된다 "
            "(시행령 §3 4항). 사용자 발의로만 옮긴다")
    return path, target, n


def _apply_move(vault: Vault, path: Path, target: Path, n, idx) -> None:
    """검사를 통과한 이동 하나를 수행한다. 바이트 불변 — `updated` 갱신 없음."""
    # 마지막 방어선 — 목적지가 이미 차 있으면 덮지 않는다. 계획 단계의 검사는
    # 계획을 세울 때의 파일시스템을 보므로, **이 묶음의 앞선 이동이 방금 만든**
    # 파일은 보지 못한다. 대소문자를 접는 파일시스템에서 `Foo.md`가 놓인 자리에
    # `foo.md`를 rename하면 `os.replace`가 조용히 덮는다.
    if target.exists():
        raise WriteError(
            f"목적지가 이미 차 있다: {posix_rel(target, vault.root)} — 덮지 않았다 "
            f"(대소문자·정규화만 다른 이름이 같은 경로가 되는 파일시스템이다)")
    # 이동을 이동으로 기록한다(시행령 §6 4항) — 기록이 없으면 반려가 이동을
    # 추가+삭제로 보아 노드를 지우거나 복제한다. 실패한 이동의 잔행은
    # 무해하므로(그 자리에 그 id가 없으면 안 쓰인다) 이동 **전에** 적는다.
    approvals.record_move(vault, n.id, path, target)
    os.replace(path, target)
    # 손에 든 색인은 이동 **전** 경로를 쥐고 있다. 갱신하지 않으면 아래
    # `node_checks.dangling_of`가 옛 경로를 열려다 실패해 이 노드의 자기링크를
    # dangling으로 오보한다 — `create_node`가 `register_new`로 막는 것과
    # 같은 실패이고, 오타가 아닌 것을 오타라고 알리게 된다.
    idx.retarget(path, target, placement.space_of(vault, target))


def _hub_links(srcs: set, dest: Path, moved: set, idx) -> list:
    """이동으로 손봐야 할 허브를 **양쪽 다** 보고한다 — 뺄 것(`remove`)과
    더할 것(`add`).

    도달은 본문 Link로만 성립하므로(v3.6.0), 노드가 다른 군집으로 가면 출발지
    허브의 Link는 죽은 줄이 되고 **도착지 허브에는 그 노드로 가는 줄이 없다.**
    기계가 대신 고칠 수 없다 — 항해는 큐레이션이라 어느 갈래에 걸지가
    판단이다(시행령 §3 7항). 그래서 고치지 않고 알린다.

    구판은 **출발지만** 알렸다. 표면 감사에서 감사자가 그 안내대로 출발지
    링크를 지웠더니 그 노드가 도착지에서 고아가 됐고, 허브 검사가 비활성이라
    `verdict`는 PASS였다 — **안내를 따르면 vault가 나빠지는데 아무도 말해
    주지 않았다.** 절반만 아는 안내는 안 하느니만 못하다.

    허브의 손잡이는 **제목**으로 낸다 — 이 표면의 다른 모든 손잡이가 제목인데
    여기만 경로를 내면 호출자가 변환을 스스로 해야 한다(감사 지적)."""
    out = []
    for h in sorted(srcs):
        hub = placement.hub_file(h)
        if hub is None:
            continue
        try:
            n = idx.node(hub)
        except (OSError, ValueError):
            continue
        gone = sorted({contract.target_stem(t) for t in n.wikilinks()} & moved)
        if gone:
            out.append({"hub": hub.stem, "remove": gone})
    dhub = placement.hub_file(dest)
    if dhub:
        try:
            have = {contract.target_stem(t) for t in idx.node(dhub).wikilinks()}
            need = sorted(moved - have)
        except (OSError, ValueError):
            need = sorted(moved)
        if need:
            out.append({"hub": dhub.stem, "add": need})
    return out


def _move_topology(vault: Vault, plans, stale, idx) -> list[str]:
    """이동 **후**의 참조 위상 중 이 이동이 **새로 만드는** 위반.

    소속은 노드 파일의 경로로 정해지므로(`space_of`) 옮긴 노드에서 나가는
    참조와 그 노드로 들어오는 참조의 판정이 함께 바뀐다. 구판은 이것을 보지
    않고 `ok`를 냈다 — 검증기는 FAIL(scope 간 Link·derived-from, Domain의
    `_raw` 근거)이었고 그 노드들의 무관한 다음 쓰기가 거부됐다. 같은 간선을
    `create_node`·`update_node`는 처음부터 거부한다(2026-09-24 재현).

    이미 있던 위반은 이 이동의 몫이 아니므로 세지 않는다(설계 D10 — 남이 만든
    위반 때문에 내 쓰기가 막히면 안 된다). 출발지 허브의 Link는 `hub_links`의
    `remove`가 닫으므로 뺀다. 들어오는 참조의 후보는 바이트에서 고르고
    (`mentioning`), 판정은 판독한 노드로 한다 — 전수 판독을 부르지 않는다."""
    after = {src: placement.space_of(vault, dst) for src, dst, _n in plans}
    moved = {src: n for src, _dst, n in plans if after[src] != placement.space_of(vault, src)}
    if not moved:
        return []                     # 소속이 그대로면 판정도 그대로다
    new_kind = {}
    for src, n in moved.items():
        new_kind[src.stem] = after[src]
        if n.id:
            new_kind[n.id] = after[src]

    gone = {Path(os.path.realpath(src)) for src in after}

    class _After:                     # `node_checks.topology_of`가 색인에 묻는 것은 해석뿐이다
        @staticmethod
        def resolve(name):
            r = idx.resolve(name)
            if r[0] != "node":
                return r
            if "/" in name:
                # 경로형은 옛 자리를 가리킨다 — 이동 뒤에는 끊긴 참조(경고)다.
                # 옛 소속으로 판정하면 함께 옮기는 두 노드 사이의 경로형 Link가
                # scope 간 위반으로 오판돼 이동이 거부됐다.
                p = resolve_in_root(vault, name)
                return ("dangling",) if p is not None and {p, p.with_suffix(".md")} & gone else r
            return ("node", new_kind[name]) if name in new_kind else r

    hub_keep = {h["hub"]: set(h["remove"]) for h in stale if "remove" in h}
    out = []
    for p in dict.fromkeys([*moved, *idx.mentioning(new_kind)]):
        if not idx._readable(p):
            continue                  # 판독 불가 파일은 참조를 말하지 않는다
        n = idx.parsed[p]
        k0 = placement.space_of(vault, p)
        k1 = after.get(p, k0)
        refs = [(t, pred) for pred in contract.PREDICATES for t in n.edges(pred)]
        refs += [(t, None) for t in n.wikilinks()]
        refs += [(t, rechecks.EVIDENCE) for t in evidence.coordinates(n.body)]
        for t, pred in refs:
            if pred is None and contract.target_stem(t) in hub_keep.get(p.stem, ()):
                continue
            errs = node_checks.topology_of(vault, _After, k1, p.stem, t, pred, n.id)
            if errs and not node_checks.topology_of(vault, idx, k0, p.stem, t, pred, n.id):
                # 쓰기용 꼬리("옮기는 중이면 먼저 옮기고…")는 여기서 거꾸로 읽힌다
                out += [e.split(" — ", 1)[0] for e in errs]
    return list(dict.fromkeys(out))   # Link와 derived-from이 같은 줄을 낸다


def move_node(vault: Vault, name: str, dest_space: str) -> dict:
    """군집 재배정. 이동은 바이트 불변이라 CAS가 없다(경로는 상태, 동일성은
    id). pin된 군집은 출발·도착 어느 쪽이든 거부한다(시행령 §3 4항)."""
    r = move_nodes(vault, [name], dest_space)
    if not r["ok"]:
        return r
    one = r["moved"][0]
    return {"ok": True, "name": one["name"], "id": one["id"],
            "path": one["path"], "new_hash": one["new_hash"],
            "moved_from": one["moved_from"], "dangling": one["dangling"],
            "hub_links": r["hub_links"]}


def move_nodes(vault: Vault, names: list[str], dest_space: str) -> dict:
    """노드 여럿을 한 군집으로 옮긴다 — 검사 실패는 전부 거부, I/O 중단은 이어서 복구.

    분화(시행령 §3 7항)의 실제 모양이 이것이다: 한 갈래를 통째로 하위 군집에
    내린다. 하나씩 부르면 잠금과 색인을 N번 짓고(v3.7.0이 세운 "쓰기 1회 =
    색인 1회"의 반대), 중간에 하나가 거부되면 절반만 내려간 상태가 남는다.

    검사를 **전부 먼저** 돌리고 하나라도 걸리면 아무것도 쓰지 않는다. 그 뒤의
    실행은 개별 `os.replace`라 원자적이지만 묶음은 아니다 — 실행 중 OSError는
    이미 옮긴 것을 되돌리지 않고 그대로 보고한다(자료는 어느 쪽에도 남아 있고,
    이동은 바이트 불변이라 되돌리기가 다시 옮기는 일이다)."""
    if not names:
        raise WriteError("옮길 노드가 없다")
    with mutation_lock(vault):
        idx = graph.Index(vault)                     # 이 이동이 쓰는 색인은 하나다
        nodefile.require_complete(idx)
        dest_dir = resolve_in_root(vault, dest_space)
        if dest_dir is None or not dest_dir.is_dir():
            dest_dir = cluster_gate.new_cluster_gate(vault, dest_space, dest_dir, "이 이동이")
        # 중복 판정은 **해석된 경로**로 한다. 이름 문자열로만 보면 같은 노드를
        # 제목과 id로 두 번 줬을 때 통과해, 첫 rename 뒤 둘째가 부재로 죽는다 —
        # 이미 옮긴 것은 남으므로 "전부 아니면 전무"가 깨진다.
        #
        # 그리고 **이식성 키**로도 본다. 대소문자·정규화만 다른 두 노드를 한
        # 군집으로 옮기면 목적지 검사(`_plan_move`의 `name_collision`)는 아직
        # 그 파일이 없으니 통과시키고, `os.replace`가 둘째로 첫째를 덮는다 —
        # 노드 하나가 소실되는데 응답은 `ok:true`였다(실측 재현).
        seen, seen_keys, plans = set(), {}, []
        for name in names:
            plan = _plan_move(vault, name, dest_dir, dest_space, idx)
            src = plan[0]
            if src in seen:
                raise WriteError(f"같은 노드를 두 번 옮길 수 없다: {name}")
            seen.add(src)
            key = portable_name_key(src.stem)
            if key in seen_keys:
                raise WriteError(
                    f"한 번에 옮길 수 없는 이름 충돌이다: {seen_keys[key]} / "
                    f"{src.stem} — 대소문자나 유니코드 정규화만 다른 이름은 "
                    f"NTFS·APFS에서 같은 경로가 되어 한쪽이 덮인다. 아무것도 "
                    f"옮기지 않았다")
            seen_keys[key] = src.stem
            plans.append(plan)
        srcs = {p.parent for p, _t, _n in plans}
        moved_stems = {p.stem for p, _t, _n in plans}
        stale = _hub_links(srcs - {dest_dir}, dest_dir, moved_stems, idx)
        # 최상위 군집을 건너는 것 자체는 막지 않는다 — 노드 하나를 다른 scope로
        # 재배정하는 것은 정당한 행위다. 막는 것은 이동이 **새로 만드는** 참조
        # 위반이다(`_move_topology`). 출발지 허브의 Link만은 예외로 두고
        # `hub_links`의 `remove`로 닫는다 — 이동 전에 지우면 허브 검사가 고아를
        # 부르고, 이동 뒤 한 번의 편집으로 닫히는 것이 알려진 순서다.
        #
        # 건넜다는 사실은 침묵하지 않는다. 표면 감사에서 감사자가 이 이동을 하고
        # `ok:true`를 받은 뒤 검증기 FAIL로 알게 됐다.
        bad = _move_topology(vault, plans, stale, idx)
        if bad:
            raise WriteError(
                "옮기면 참조 위상이 깨진다 — 아무것도 옮기지 않았다", bad + [
                    "소속은 경로가 정하므로(헌법 8조 3항) 이 참조들은 이동 뒤 "
                    "위반이 되고, 그 노드들의 무관한 다음 쓰기까지 거부된다. "
                    "옮기기 전에 걷어내라(`update_node`의 `remove_edges`·"
                    "`old_text`). 함께 가야 할 노드면 같은 `names`에 넣는다. "
                    "scope를 넘어 공유할 지식이면 domain 노드로 증류해 경유한다"])
        dtop = dest_dir.relative_to(vault.root).parts[:2]
        crossed = sorted(p.stem for p, _t, _n in plans
                         if p.relative_to(vault.root).parts[:2] != dtop)
        out = []
        from . import organization
        move_key = organization.record_move(vault, plans, stale, idx)
        for path, target, n in plans:
            before = sha256_file(path)
            try:
                _apply_move(vault, path, target, n, idx)
            except (OSError, WriteError) as exc:
                return {"ok": False, "moved": out, "count": len(out),
                        "dest": posix_rel(dest_dir, vault.root), "hub_links": stale,
                        "move_key": move_key, "reason": str(exc),
                        "remaining": [q.stem for q, t, _n in plans if q.is_file()],
                        "instruction": "일부 이동 뒤 중단됐다. ID·현재 위치·hash를 읽고 remaining만 재개하라. "
                                       "허브 배선까지 organization 검토의 미결로 유지한다."}
            out.append({"name": path.stem, "id": n.id,
                        "path": posix_rel(target, vault.root), "new_hash": before,
                        "moved_from": posix_rel(path, vault.root),
                        "dangling": node_checks.dangling_of(vault, target, n.meta, n.body, idx)})
            organization.checkpoint_moves(vault, idx)
        r = {"ok": True, "moved": out, "count": len(out),
             "dest": posix_rel(dest_dir, vault.root), "hub_links": stale, "move_key": move_key}
        if crossed:
            r["crossed_scope"] = {
                "nodes": crossed,
                "why": "최상위 군집을 건넜다 — 출발지 허브가 이 노드들을 계속 "
                       "가리키면 scope 간 직접 참조가 되어 검증기가 막는다"
                       "(헌법 8조 3항). `hub_links`의 `remove`를 먼저 하라"}
        return r


def move_cluster(vault: Vault, name: str, dest_parent: str) -> dict:
    """하위 군집을 **폴더째** 옮긴다 — 재편(승격·강등·자리 바꾸기).

    `name`은 하위 군집의 이름(= 그 폴더명 = 그 허브의 이름)이고 `dest_parent`는
    새 부모 군집의 경로다. 폴더가 통째로 가므로 **그 아래의 하위 군집도 함께
    간다** — 재귀 처리가 따로 필요 없다.

    **같은 최상위 군집 안에서만** 옮긴다. `placement.space_of_parts`가 소속을 `parts[1]`
    로 정하므로 최상위를 건너면 그 안 노드 **전부의 scope가 한꺼번에 바뀌고**,
    그러면 기존 참조가 무더기로 헌법 8조 3항 위반이 된다. scope를 건너는 것은
    재편이 아니라 **증류**이며(헌법 8조 3항 — "scope 사이에 공유되는 지식은
    domain 노드로 증류하여 경유한다") 다른 문으로 간다.

    노드는 바이트가 안 바뀌고 소속도 안 바뀐다(최상위가 같으므로). 그래서
    위상 검사를 다시 돌릴 필요가 없다 — 기존 참조가 전부 그대로 유효하다.
    이동 대장은 노드마다 남긴다(시행령 §6 4항 — 반려가 이동을 추가+삭제로
    오독하지 않게)."""
    with mutation_lock(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        src = nodefile.live_locate(vault, name, idx)
        if src is None or not src.is_file():
            raise WriteError(f"노드 없음: {name}")
        if not placement.is_hub(src):
            raise WriteError(
                f"군집이 아니다: {name} — 군집의 허브(폴더와 동명인 노드)만 "
                f"군집째 옮길 수 있다. 노드 하나를 옮기려면 `move_nodes`를 쓴다")
        sdir = src.parent
        cluster_gate.reject_governance(placement.space_of(vault, src))
        ddir = resolve_in_root(vault, dest_parent)
        if ddir is None or not ddir.is_dir():
            raise WriteError(
                f"목적지 군집이 없다: {dest_parent} — 재편은 이미 있는 군집 "
                f"안으로만 한다(먼저 그 군집을 만든다)")
        cluster_gate.reject_governance(placement.space_of(vault, ddir / "x.md"))
        cluster_gate.require_node_cluster(placement.space_of(vault, ddir / sdir.name / "x.md"),
                              dest_parent)
        srel, drel = sdir.relative_to(vault.root).parts, ddir.relative_to(vault.root).parts
        if srel[:2] != drel[:2]:
            raise WriteError(
                f"최상위 군집을 건널 수 없다: {posix_rel(sdir, vault.root)} → "
                f"{dest_parent}",
                ["그 안 노드 전부의 소속이 한꺼번에 바뀌어 기존 참조가 무더기로 "
                 "위반이 된다(헌법 8조 3항). scope 사이의 지식 이동은 재편이 "
                 "아니라 **증류**다 — domain 노드로 증류하여 경유한다"])
        if ddir == sdir.parent:
            raise WriteError(f"이미 그 자리다: {posix_rel(sdir, vault.root)}")
        if sdir in ddir.parents or sdir == ddir:
            raise WriteError(
                f"자기 안으로 옮길 수 없다: {posix_rel(sdir, vault.root)} → {dest_parent}")
        if not placement.hub_file(ddir)\
                and ddir.parent.resolve() not in {
                    (vault.root / s).resolve() for s in placement.node_spaces(vault)}:
            raise WriteError(
                f"허브 없는 군집 안으로는 옮길 수 없다: {dest_parent}")
        target = ddir / sdir.name
        if target.exists():
            raise WriteError(
                f"목적지에 같은 이름의 군집이 이미 있다: {posix_rel(target, vault.root)} "
                f"— 하위 군집 이름은 전역에서 유일하다")
        inside = [(p, k) for p, k in idx.nodes.values() if sdir in p.parents]
        if cluster_gate.pinned(vault, posix_rel(sdir, vault.root), posix_rel(ddir, vault.root),
                   *(idx.node(p).id for p, _k in inside),
                   subtree=posix_rel(sdir, vault.root)):
            raise WriteError(
                "pin으로 고정됐거나 pin 판정이 미확정인 군집·노드가 있다 "
                "— 사용자 발의로만 옮긴다 (시행령 §3 4항)")
        for p, _k in inside:
            approvals.record_move(vault, idx.node(p).id, p,
                                  target / p.relative_to(sdir))
        os.replace(sdir, target)          # 같은 볼륨 — 원자적 rename
        for p, k in inside:
            idx.retarget(p, target / p.relative_to(sdir), k)
        return {"ok": True, "cluster": name,
                "path": posix_rel(target, vault.root),
                "moved_from": posix_rel(sdir, vault.root),
                "nodes": len(inside),
                "hub_links": _hub_links(
                    {sdir.parent}, ddir, {sdir.name}, idx)}


def discard_transit(vault: Vault, title: str, confirm: str | None = None) -> dict:
    """경유 노드의 폐기 — Workbench 계약 §3의 통합·폐기 출구를 실행한다.

    들어오는 참조(Link·Predicate Edge)가 남았거나 scope 기억이 그 노드를 가리키면
    거부한다 — 재배선·정정이 먼저다. `confirm` 없이 부르면 지울 판(해시)만 알린다.
    사용자에게 확인받은 그 해시로 다시 부를 때만 지운다 — 확인한 뒤 바뀐 판은 지우지
    않는다. 새 대장은 두지 않는다. 지우기 전 판은 이 기기에 사본으로 남긴다 — 동기화
    전의 판은 vault git 이력에 없을 수 있다."""
    with mutation_lock(vault):
        idx = graph.Index(vault)
        if not idx.complete:
            raise ValueError("vault를 전부 관측하지 못했다 — 폐기하지 않았다: "
                             + "; ".join(idx.scan_errors[:3]))
        hit = idx.locate(title)
        if not hit or hit[1][0] != "workbench-transit":
            raise ValueError(f"`{title}`는 Workbench 경유 노드가 아니다 — 폐기는 경유 노드의 "
                             f"출구다(Workbench 계약 §3)")
        path = hit[0]
        # 입력이 id·경로여도 실제 제목과 id로 찾는다 — 참조와 기억은 그 둘로 적힌다
        name, nid = path.stem, idx.node(path).id
        inbound = []
        for p in idx.mentioning([name, nid]):
            if p == path:
                continue
            try:
                n = idx.node(p)
            except (OSError, ValueError):
                continue          # 판독되지 않는 파일은 참조를 말하지 않는다
            # 그래프와 같은 해석(`Index.locate` — 제목·id·경로, 제목 속 `.md` 포함)으로 대조한다
            for _relation, text in n.references():
                found = idx.locate(text.split("#", 1)[0].strip())
                if found and graph.same_file(found[0], path):
                    inbound.append(p.stem)
                    break
        memory = sorted(f.stem for f in scope_memory.sm_dir(vault).glob("*.md")
                        if any(k in f.read_text(encoding="utf-8", errors="replace")
                               for k in (name, nid)))
        where = []
        if inbound:
            where.append("노드 " + ", ".join(sorted(inbound)))
        if memory:
            where.append("scope 기억 " + ", ".join(memory))
        if where:
            raise ValueError("폐기하지 않았다 — 이 노드를 가리키는 곳을 먼저 재배선·정정하라: "
                             + "; ".join(where))
        plan = {"title": name, "id": nid, "path": posix_rel(path, vault.root), "hash": sha256_file(path)}
        if confirm is None:
            return {"ok": False, "plan": plan, "next": (
                "사용자에게 확인받은 뒤 같은 명령에 --confirm <hash>를 붙여 다시 실행한다. "
                "지운 판은 이 기기의 사본(응답의 copy)이나, 동기화된 판이면 vault git 이력에서 되살린다")}
        if confirm != plan["hash"]:
            raise ValueError("확인한 판과 지금 판이 다르다 — 폐기하지 않았다. 다시 확인받아라")
        # 사본 이름은 확인받은 판의 해시다 — frontmatter의 id는 검증 전 값이라 경로 문자가
        # 들어 있으면 vault 밖을 가리키고, 같은 id의 다른 판(다른 worktree, 다시 만든 노드)은
        # 앞 사본을 덮는다(#138 리뷰 P1).
        copy = local_lock_path(f"osk-discarded-{plan['hash'].removeprefix('sha256:')}.md", vault.root)
        nodefile.write_file(copy, path.read_bytes())
        path.unlink()
        return {"ok": True, "discarded": plan, "copy": str(copy)}


# ── 노드 개명과 역참조 자동 치환 (#442, 안 B) ─────────────────────────────

rewrite_wikilinks = nodefile.rewrite_wikilinks


def _rename_journal_path(vault: Vault) -> Path:
    root = os.path.normcase(os.path.realpath(vault.root))
    key = hashlib.sha256(root.encode()).hexdigest()[:16]
    return local_lock_path(f"osk-rename-{key}.json", vault.root)


def _load_rename_journal(vault: Vault) -> dict | None:
    p = _rename_journal_path(vault)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data.get("active") if isinstance(data, dict) and data.get("version") in (1, 2) else None
    except (OSError, ValueError):
        return None


def _save_rename_journal(vault: Vault, active: dict) -> None:
    nodefile.write_file(_rename_journal_path(vault),
                        json.dumps({"version": 2, "active": active}, ensure_ascii=False, sort_keys=True).encode())


def _clear_rename_journal(vault: Vault) -> None:
    try:
        _rename_journal_path(vault).unlink(missing_ok=True)
    except OSError:
        pass


def _file_node_id(p: Path | None) -> str | None:
    if p is None:
        return None
    try:
        return contract.parse(p).id
    except (OSError, ValueError):
        return None


def _rename_tmp_path(path: Path, node_id: str) -> Path:
    return path.parent / f".osk-rename-{node_id}.tmp"


def _check_protected_boundary(vault: Vault, path: Path, planned_backlinks: list[dict]) -> None:
    target_regions = set(approvals.containing_regions(vault, path))
    mismatched = []
    for entry in planned_backlinks:
        p = resolve_in_root(vault, entry["path"])
        if p is None:
            continue
        b_regions = set(approvals.containing_regions(vault, p))
        if b_regions and b_regions != target_regions:
            mismatched.append((entry["name"], entry["path"], sorted(b_regions)))
    if mismatched:
        t_label = ", ".join(sorted(target_regions)) if target_regions else "비보호"
        raise WriteError(
            "보호영역 경계를 넘는 역참조가 있어 개명하지 않았다 — 영역별 반려 시 참조 정합성이 깨진다",
            [f"`{name}` ({rel}): 역참조 보호영역={b_regs}, 개명 대상 보호영역={t_label}"
             for name, rel, b_regs in mismatched]
            + ["개명 대상과 역참조의 보호 경계를 맞추거나, 해당 보호영역의 참조를 먼저 정리한 뒤 다시 개명하라."])


def _locate_for_rename(vault: Vault, old_title: str, idx) -> tuple[Path, contract.Node, bool]:
    hits = idx.candidates(old_title)
    if len(hits) > 1:
        details = []
        for p in sorted(hits):
            try:
                nid = idx.node(p).id or "(id 없음)"
            except (OSError, ValueError):
                nid = "(판독 실패)"
            details.append(f"{posix_rel(p, vault.root)} (id: {nid})")
        raise WriteError(
            f"같은 이름의 노드가 {len(hits)}개다 — 어느 것인지 정해지지 않아 개명하지 않았다",
            details + ["개명할 노드의 제목 대신 `old_title` 자리에 해당 노드의 `id`를 넣어 "
                       "`rename_node`를 다시 호출하라."])
    if not hits and re.match(ID_RE, str(old_title).strip()):
        nid = str(old_title).strip()
        if nid in idx.dup_ids:
            paths = sorted(idx.dup_ids[nid])
            raise WriteError(f"같은 id의 노드가 {len(paths)}개다 — 개명하지 않았다: {paths}",
                             [graph.DUP_ID_ADVICE])
        hit = idx.by_id.get(nid)
        hits = [hit[0]] if hit else []
    if not hits or not hits[0].is_file():
        raise WriteError(f"노드 없음: {old_title} — 개명하지 않았다")
    path = hits[0]
    twins = idx.id_twins(path)
    if twins:
        raise WriteError(f"같은 id의 노드가 {len(twins)}개다 — 개명하지 않았다: {twins}",
                         [graph.DUP_ID_ADVICE])
    try:
        n = contract.parse(path)
    except (OSError, ValueError) as e:
        raise WriteError(f"파손된 노드다 — 수동 확인이 먼저다: {old_title} ({e})")
    dup_stem_remaining = any(not graph.same_file(p, path) for p in idx.candidates(path.stem))
    return path, n, dup_stem_remaining


def _check_rename_source(vault: Vault, path: Path, n: contract.Node, idx) -> None:
    cluster_gate.reject_governance(placement.space_of(vault, path))
    if placement.is_hub(path):
        rel_dir = posix_rel(path.parent, vault.root)
        depth = len(path.parent.relative_to(vault.root).parts)
        if depth <= 2:
            raise WriteError(
                "허브 노드는 `rename_node`로 단독 개명할 수 없다 — 개명하지 않았다",
                [f"`{path.stem}`은 최상위 군집 `{rel_dir}`의 동명 허브 노드다(시행령 §3 6항).",
                 "최상위 군집(scope·domain·facet)의 개명은 프로젝트 결속·scope 기억에 영향이 있어 "
                 "`rename_node`·`move_cluster`로 수행하지 않는다 — 사용자에게 제안하라(시행령 §3 1항)."])
        raise WriteError(
            "허브 노드는 `rename_node`로 단독 개명할 수 없다 — 개명하지 않았다",
            [f"`{path.stem}`은 `{rel_dir}` 하위 군집의 동명 허브 노드다(시행령 §3 6항). "
             f"허브만 개명하면 군집 폴더명과 어긋난다.",
             "하위 군집의 부모를 바꾸는 이동은 `move_cluster`를 쓴다. 하위 군집의 폴더·허브 "
             "동시 개명과 빈 구 허브 삭제는 표면 도구가 지원하지 않으므로, 사용자에게 군집 개명을 "
             "제안하는 것이 정석이다."])
    if cluster_gate.pinned(vault, posix_rel(path.parent, vault.root) + "/", n.id):
        raise WriteError(
            "pin으로 고정됐거나 pin 판정이 미확정이다 — 개명할 수 없다 "
            "(시행령 §3 4항). 사용자 발의로만 바꾼다")
    extra = [k for k in n.meta if k not in contract.ORDER and k not in contract.PREDICATES]
    if extra:
        raise WriteError(
            f"계약 밖 필드가 있는 노드다 — 표면으로 개명할 수 없다: {extra}",
            [f"계약 외 필드: {k}" for k in extra])


def _check_pending_distillations(vault: Vault, node_ids: set[str], idx) -> None:
    pending = distillation.pending_for_nodes(vault, node_ids, idx)
    if pending:
        raise WriteError(
            "미완료 증류 작업이 걸린 노드가 개명 범위에 있다 — 증류를 마친 뒤 개명하라",
            [f"작업 `{p['key']}` (노드 `{p['node']}`, {p['role']}): {p['reason']} — "
             f"`update_node`에 `distill={{resume: '{p['key']}'}}` 또는 원래 요청 재시도로 완료하라"
             for p in pending])


def _other_dir_collision(dest_dir: Path, new_title: str, self_name: str) -> str | None:
    pkey = portable_name_key(new_title)
    try:
        entries = list(os.scandir(dest_dir))
    except OSError:
        return None
    for e in entries:
        if e.name == self_name:
            continue
        p = Path(e.name)
        if p.suffix.lower() == ".md" and portable_name_key(p.stem) == pkey:
            return e.name
    return None


def _check_rename_target(vault: Vault, path: Path, new_title: str, idx) -> tuple[Path, bool]:
    if not isinstance(new_title, str):
        raise WriteError("제목은 문자열이어야 한다 — 개명하지 않았다")
    errs = title_errors(new_title)
    if len(new_title) > 120:
        errs.append(f"제목이 120자를 넘는다: {len(new_title)}자")
    if errs:
        raise WriteError("계약 위반 — 개명하지 않았다", errs)
    dst = path.parent / f"{new_title}.md"
    if placement.is_hub(dst) or portable_name_key(new_title) == portable_name_key(path.parent.name):
        raise WriteError(
            f"군집 폴더와 같은 이름으로는 개명할 수 없다: {new_title} — 허브 자리와 겹친다")
    pkey = portable_name_key(new_title)
    for stem in idx.names:
        if stem == new_title or portable_name_key(stem) == pkey:
            if any(not graph.same_file(p, path) for p in idx.candidates(stem)):
                raise WriteError(
                    f"이미 있는 이름(또는 이식성 키 충돌)이다: {stem} — "
                    f"대소문자나 유니코드 정규화만 다른 이름도 NTFS·APFS에서 충돌하므로 개명하지 않았다")
    clash = _other_dir_collision(path.parent, new_title, path.name)
    if clash is not None or (dst.exists() and not graph.same_file(path, dst)):
        raise WriteError(f"같은 군집에 이미 있는 이름이다: {clash or dst.name} — 개명하지 않았다")
    case_only = pkey == portable_name_key(path.stem)
    return dst, case_only


def _prepare_target_bytes(vault: Vault, path: Path, dst: Path, n: contract.Node,
                          old_bytes: bytes, old_real: Path, old_rel: str) -> bytes:
    off = contract.body_offset(old_bytes)
    raw_body = old_bytes[off:].decode("utf-8")
    new_raw_body, _ = nodefile.rewrite_wikilinks(raw_body, vault, path.stem, old_real, old_rel, dst.stem)
    new_meta, _ = nodefile.rewrite_meta_edges(n.meta, vault, path.stem, old_real, old_rel, dst.stem)
    new_meta["updated"] = now_kst()
    data = nodefile.frontmatter(new_meta).encode("utf-8") + new_raw_body.encode("utf-8")
    try:
        parsed = contract.parse_bytes(dst, data)
    except ValueError as e:
        raise WriteError(f"개명 직렬화 실패 — 개명하지 않았다: {e}")
    errs = contract.validate(parsed)
    if errs:
        raise WriteError("계약 위반 — 개명하지 않았다", errs)
    return data


def _swap_target_file(path: Path, dst: Path, data: bytes, case_only: bool, tmp: Path | None = None) -> None:
    if case_only:
        assert tmp is not None
        os.replace(path, tmp)
        nodefile.write_file(tmp, data)
        os.replace(tmp, dst)
        return
    nodefile.write_file(dst, data)
    path.unlink()


def _plan_one_backlink(vault: Vault, p: Path, old_stem: str, old_real: Path, old_rel: str,
                       new_stem: str, *, path_only: bool = False) -> tuple[str, dict | None, bool]:
    try:
        raw_before = p.read_bytes()
    except OSError:
        return "skip", None, False
    try:
        node = contract.parse_bytes(p, raw_before)
    except ValueError:
        text = raw_before.decode("utf-8", errors="replace")
        _, hit = nodefile.rewrite_wikilinks(text, vault, old_stem, old_real, old_rel, new_stem, path_only=path_only)
        if hit:
            return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": "parse_error"}, False
        return "skip", None, False
    body_raw = raw_before[contract.body_offset(raw_before):].decode("utf-8")
    ambig = path_only and nodefile.has_plain_stem_ref(node, body_raw, old_stem)
    status, new_bytes = nodefile.render_backlink_bytes(
        p, raw_before, node, vault, old_stem, old_real, old_rel, new_stem, path_only=path_only)
    if status == "skip":
        return "skip", None, ambig
    if status != "ok" or new_bytes is None:
        return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": status}, ambig
    return "planned", {
        "path": posix_rel(p, vault.root), "name": p.stem, "id": node.id,
        "old_hash": sha256_bytes(raw_before), "new_hash": sha256_bytes(new_bytes),
        "old_text": raw_before.decode("utf-8"), "new_text": new_bytes.decode("utf-8"),
        "path_only": path_only,
    }, ambig


def _plan_backlinks(vault: Vault, idx, old_path: Path, old_real: Path, dst: Path,
                    dup_stem_remaining: bool) -> tuple[list[dict], list[dict]]:
    old_stem, old_rel = old_path.stem, posix_rel(old_path, vault.root)
    tokens = list(dict.fromkeys((old_stem, unicodedata.normalize("NFC", old_stem),
                                 unicodedata.normalize("NFD", old_stem))))
    direct_hub = (placement.hub_file(old_path.parent)
                  if dup_stem_remaining and not (old_path.parent / old_stem).is_dir() else None)
    planned, unrewritten = [], []
    for p in idx.mentioning(tokens):
        if graph.same_file(p, old_path) or graph.same_file(p, dst):
            continue
        path_only = dup_stem_remaining and not (direct_hub is not None and graph.same_file(p, direct_hub))
        status, info, ambig = _plan_one_backlink(
            vault, p, old_stem, old_real, old_rel, dst.stem, path_only=path_only)
        if status == "planned" and info is not None:
            planned.append(info)
        elif status == "unrewritten" and info is not None:
            unrewritten.append(info)
        if ambig:
            unrewritten.append({"name": p.stem, "path": posix_rel(p, vault.root),
                                "reason": "ambiguous_duplicate_stem"})
    return planned, unrewritten


def _mech_record(vault: Vault, p: Path, old_b: bytes, new_b: bytes, nid: str) -> dict:
    return {
        "path": p, "name": p.stem, "id": nid,
        "old_bytes": old_b, "new_bytes": new_b,
        "old_hash": sha256_bytes(old_b), "new_hash": sha256_bytes(new_b),
        "old_body": contract.parse_bytes(p, old_b).body,
        "new_body": contract.parse_bytes(p, new_b).body,
        "regions": approvals.containing_regions(vault, p),
    }


def _apply_live_backlink(vault: Vault, idx, p: Path, old_stem: str, old_real: Path, old_rel: str,
                         new_stem: str, *, path_only: bool = False) -> tuple[str, dict | None, bool]:
    try:
        raw_before = p.read_bytes()
    except OSError:
        return "skip", None, False
    try:
        node = contract.parse_bytes(p, raw_before)
    except ValueError:
        text = raw_before.decode("utf-8", errors="replace")
        _, hit = nodefile.rewrite_wikilinks(text, vault, old_stem, old_real, old_rel, new_stem, path_only=path_only)
        if hit:
            return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": "parse_error"}, False
        return "skip", None, False
    ambig = path_only and nodefile.has_plain_stem_ref(
        node, raw_before[contract.body_offset(raw_before):].decode("utf-8"), old_stem)
    status, new_bytes = nodefile.render_backlink_bytes(
        p, raw_before, node, vault, old_stem, old_real, old_rel, new_stem, path_only=path_only)
    if status == "skip":
        return "skip", None, ambig
    if status != "ok" or new_bytes is None:
        return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": status}, ambig
    try:
        nodefile.write_file(p, new_bytes)
    except OSError as e:
        return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": f"write_error: {e}"}, ambig
    idx.invalidate(p)
    return "rewritten", _mech_record(vault, p, raw_before, new_bytes, node.id), ambig


def _reconcile_planned_backlink(vault: Vault, idx, entry: dict, old_stem: str, old_real: Path,
                                old_rel: str, new_stem: str, dst: Path) -> tuple[str, dict | None]:
    p = resolve_in_root(vault, entry["path"])
    if p is None or not p.is_file() or graph.same_file(p, dst):
        return "skip", None
    try:
        cur_bytes = p.read_bytes()
    except OSError as e:
        return "unrewritten", {"name": p.stem, "path": entry["path"], "reason": f"read_error: {e}"}
    cur_hash = sha256_bytes(cur_bytes)
    old_b = entry["old_text"].encode("utf-8")
    new_b = entry["new_text"].encode("utf-8")
    if cur_hash == entry["new_hash"]:
        return "rewritten", _mech_record(vault, p, old_b, new_b, entry.get("id", ""))
    if cur_hash == entry["old_hash"]:
        try:
            nodefile.write_file(p, new_b)
        except OSError as e:
            return "unrewritten", {"name": p.stem, "path": entry["path"], "reason": f"write_error: {e}"}
        idx.invalidate(p)
        return "rewritten", _mech_record(vault, p, old_b, new_b, entry.get("id", ""))
    status, info, _ = _apply_live_backlink(
        vault, idx, p, old_stem, old_real, old_rel, new_stem, path_only=bool(entry.get("path_only")))
    return status, info


def _scan_uncovered_backlinks(vault: Vault, idx, plan: dict, dst: Path, already: set[str],
                              rewritten: list[str], unrewritten: list[dict],
                              regions: set[str], mechanical: list[dict]) -> None:
    old_stem, old_rel = plan["old_stem"], plan["old_path"]
    old_real = Path(plan["old_real"])
    dup_rem = bool(plan.get("dup_stem_remaining"))
    old_parent = (resolve_in_root(vault, old_rel) or dst).parent
    direct_hub = (placement.hub_file(old_parent)
                  if dup_rem and not (old_parent / old_stem).is_dir() else None)
    tokens = list(dict.fromkeys((old_stem, unicodedata.normalize("NFC", old_stem),
                                 unicodedata.normalize("NFD", old_stem))))
    for p in idx.mentioning(tokens):
        rel = posix_rel(p, vault.root)
        if rel in already or graph.same_file(p, dst):
            continue
        path_only = dup_rem and not (direct_hub is not None and graph.same_file(p, direct_hub))
        status, info, ambig = _apply_live_backlink(
            vault, idx, p, old_stem, old_real, old_rel, dst.stem, path_only=path_only)
        if status == "rewritten" and info is not None:
            rewritten.append(info["name"])
            regions.update(info["regions"])
            mechanical.append(info)
        elif status == "unrewritten" and info is not None:
            unrewritten.append(info)
        if ambig:
            unrewritten.append({"name": p.stem, "path": rel, "reason": "ambiguous_duplicate_stem"})


def _update_seen(seen: dict | None, items: list[dict]) -> None:
    if seen is None:
        return
    for item in items:
        nid = item.get("id")
        if nid and seen.get(nid) == rechecks.state(item["old_bytes"]):
            seen[nid] = rechecks.state(item["new_bytes"])


def _apply_planned_backlinks(vault: Vault, idx, plan: dict, dst: Path, *,
                             resuming: bool) -> tuple[list[str], list[dict], set[str], list[dict]]:
    old_stem, old_rel, old_real = plan["old_stem"], plan["old_path"], Path(plan["old_real"])
    rewritten: list[str] = []
    unrewritten: list[dict] = list(plan.get("unrewritten_refs") or ())
    regions: set[str] = set()
    mechanical: list[dict] = []
    covered: set[str] = set()
    for entry in plan.get("backlinks") or ():
        covered.add(entry["path"])
        status, info = _reconcile_planned_backlink(
            vault, idx, entry, old_stem, old_real, old_rel, dst.stem, dst)
        if status == "rewritten" and info is not None:
            rewritten.append(info["name"])
            regions.update(info["regions"])
            mechanical.append(info)
        elif status == "unrewritten" and info is not None:
            unrewritten.append(info)
    if resuming:
        already = covered | {u["path"] for u in unrewritten if isinstance(u, dict) and u.get("path")}
        _scan_uncovered_backlinks(
            vault, idx, plan, dst, already, rewritten, unrewritten, regions, mechanical)
    return rewritten, unrewritten, regions, mechanical


def _finish_rename_plan(vault: Vault, idx, plan: dict, *, seen: dict | None = None,
                        resuming: bool = False) -> dict:
    old_stem, old_rel, old_real = plan["old_stem"], plan["old_path"], Path(plan["old_real"])
    dst = nodefile.exact_rel_exists(vault, plan["new_path"]) or resolve_in_root(vault, plan["new_path"])
    assert dst is not None
    rewritten_refs, unrewritten_refs, affected_regions, mechanical = _apply_planned_backlinks(
        vault, idx, plan, dst, resuming=resuming)
    target_info = plan.get("target")
    if isinstance(target_info, dict) and target_info.get("old_text") and target_info.get("new_text"):
        t_rec = _mech_record(vault, dst, target_info["old_text"].encode("utf-8"),
                             target_info["new_text"].encode("utf-8"), plan["node_id"])
        affected_regions.update(t_rec["regions"])
        mechanical.insert(0, t_rec)
    else:
        affected_regions.update(approvals.containing_regions(vault, dst))
    _update_seen(seen, mechanical)
    mech_bytes = {c["id"]: (c["old_bytes"], c["new_bytes"]) for c in mechanical if c.get("id")}
    rechecks.carry_mechanical_edits(vault, idx, mech_bytes)
    distillation_store.carry_rename(
        vault, plan["node_id"], dst.stem, posix_rel(dst, vault.root), mechanical,
        lambda s: nodefile.rewrite_wikilinks(s, vault, old_stem, old_real, old_rel, dst.stem))
    out: dict = {"renamed_from": old_stem, "rewritten_refs": sorted(set(rewritten_refs))}
    if unrewritten_refs:
        out["unrewritten_refs"] = sorted(unrewritten_refs, key=lambda r: (r["path"], r["reason"]))
    if affected_regions:
        out["affected_protected_regions"] = sorted(affected_regions)
    return out


def _reconcile_case_tmp(tmp_p: Path, dst_path: Path, dst_exact: Path | None,
                        nid: str, target_info: dict) -> str:
    old_h, new_h = target_info.get("old_hash"), target_info.get("new_hash")
    tmp_h = sha256_file(tmp_p)
    if tmp_h not in (old_h, new_h):
        raise WriteError(
            "개명 복구 충돌 — 임시 파일 내용이 저널과 달라 덮어쓰지 않았다(저널·파일 보존)",
            [f"임시 파일: {tmp_p.name} (현재={tmp_h})"])
    if os.path.lexists(dst_path):
        if dst_exact is not None and _file_node_id(dst_exact) == nid and sha256_file(dst_exact) == new_h:
            tmp_p.unlink(missing_ok=True)
            return "rebuilt"
        raise WriteError(
            "개명 복구 충돌 — 목적지 자리에 예상 밖 파일이 있어 덮어쓰지 않았다(저널·파일 보존)",
            [f"목적지: {dst_path.name}", f"임시 파일: {tmp_p.name}"])
    new_text = target_info.get("new_text")
    if new_text and tmp_h != new_h:
        nodefile.write_file(tmp_p, new_text.encode("utf-8"))
    os.replace(tmp_p, dst_path)
    return "rebuilt"


def _reconcile_dup_old(old_p: Path, dst_p: Path, target_info: dict) -> str:
    old_h, new_h = target_info.get("old_hash"), target_info.get("new_hash")
    if sha256_file(old_p) != old_h or sha256_file(dst_p) != new_h:
        raise WriteError(
            "개명 복구 충돌 — 중단 사이 구·신 파일 내용이 저널과 달라 삭제하지 않았다(저널·파일 보존)",
            [f"구 파일: {old_p.name}", f"신 파일: {dst_p.name}"])
    old_p.unlink()
    return "rebuilt"


def _reconcile_rename_target(vault: Vault, plan: dict) -> str:
    nid = plan.get("node_id", "")
    old_rel, new_rel, tmp_rel = plan.get("old_path", ""), plan.get("new_path", ""), plan.get("tmp_path") or ""
    old_exact = nodefile.exact_rel_exists(vault, old_rel)
    dst_exact = nodefile.exact_rel_exists(vault, new_rel)
    dst_path = nodefile.exact_rel_path(vault, new_rel)
    tmp_exact = nodefile.exact_rel_exists(vault, tmp_rel) if tmp_rel else None
    target_info = plan.get("target") or {}
    if plan.get("case_only") and tmp_exact is not None:
        if _file_node_id(tmp_exact) != nid or dst_path is None:
            raise WriteError("개명 복구 충돌 — 임시 파일 식별자가 저널과 다르다(저널·파일 보존)")
        return _reconcile_case_tmp(tmp_exact, dst_path, dst_exact, nid, target_info)
    has_old, has_dst = _file_node_id(old_exact) == nid, _file_node_id(dst_exact) == nid
    if not plan.get("case_only") and has_old and has_dst and old_exact is not None and dst_exact is not None:
        if not graph.same_file(old_exact, dst_exact):
            return _reconcile_dup_old(old_exact, dst_exact, target_info)
    return "ready" if has_dst else "not_started"


def _recover_rename_journal(vault: Vault, idx, old_title: str, new_title: str,
                            seen: dict | None) -> tuple[dict | None, graph.Index]:
    active = _load_rename_journal(vault)
    if not isinstance(active, dict):
        return None, idx
    state = _reconcile_rename_target(vault, active)
    if state == "not_started":
        _clear_rename_journal(vault)
        return None, idx
    if state == "rebuilt":
        idx = graph.Index(vault)
    new_p = nodefile.exact_rel_exists(vault, active.get("new_path", "")) or resolve_in_root(
        vault, active.get("new_path", ""))
    assert new_p is not None
    nid = active.get("node_id", "")
    report = _finish_rename_plan(vault, idx, active, seen=seen, resuming=True)
    _clear_rename_journal(vault)
    same_req = (old_title in (active.get("old_stem"), nid, active.get("new_stem"))
                and new_title == active.get("new_stem"))
    if not same_req:
        return None, graph.Index(vault)
    node = contract.parse(new_p)
    return {"ok": True, "resumed": True, "name": new_p.stem, "id": nid,
            "path": posix_rel(new_p, vault.root), "new_hash": sha256_file(new_p),
            **report, "dangling": node_checks.dangling_of(vault, new_p, node.meta, node.body, idx)}, idx


def rename_node(vault: Vault, old_title: str, new_title: str, *, _seen: dict | None = None) -> dict:
    """같은 군집 안에서 일반 노드의 제목·파일명을 바꾸고 비통치 역참조를 자동 치환한다(#442).

    - 개명된 당사자 노드의 `updated`는 갱신하되 재검토 후보로 만들지 않는다.
    - 역참조만 치환된 다른 노드의 `updated`는 건드리지 않고, 직전 완료 재검토 기록을 `이어받음` 승계한다.
    - 허브·통치·pin·미완료 증류(당사자·역참조 전체)·보호경계 불일치·이름 충돌은 쓰기 전에 거부한다.
    - 파일 교체·역참조·승계 전체 계획을 저널에 선기록해 어느 단계에서 중단돼도 재시도로 수렴한다."""
    with mutation_lock(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        resumed, idx = _recover_rename_journal(vault, idx, old_title, new_title, _seen)
        if resumed is not None:
            return resumed
        path, n, dup_stem_remaining = _locate_for_rename(vault, old_title, idx)
        if new_title == path.stem:
            return {"ok": True, "no_change": True, "name": path.stem, "id": n.id,
                    "path": posix_rel(path, vault.root), "new_hash": sha256_file(path),
                    "dangling": node_checks.dangling_of(vault, path, n.meta, n.body, idx)}
        _check_rename_source(vault, path, n, idx)
        dst, case_only = _check_rename_target(vault, path, new_title, idx)
        old_bytes = path.read_bytes()
        old_real, old_rel = Path(os.path.realpath(path)), posix_rel(path, vault.root)
        new_bytes = _prepare_target_bytes(vault, path, dst, n, old_bytes, old_real, old_rel)
        planned_backlinks, unrewritten_refs = _plan_backlinks(
            vault, idx, path, old_real, dst, dup_stem_remaining)
        _check_protected_boundary(vault, path, planned_backlinks)
        affected_ids = {n.id} | {b["id"] for b in planned_backlinks if b.get("id")}
        _check_pending_distillations(vault, affected_ids, idx)
        tmp_p = _rename_tmp_path(path, n.id) if case_only else None
        plan = {
            "node_id": n.id, "old_stem": path.stem, "new_stem": dst.stem,
            "old_path": old_rel, "new_path": posix_rel(dst, vault.root),
            "old_real": str(old_real), "dup_stem_remaining": dup_stem_remaining,
            "case_only": case_only,
            "tmp_path": posix_rel(tmp_p, vault.root) if tmp_p is not None else None,
            "target": {"old_hash": sha256_bytes(old_bytes), "new_hash": sha256_bytes(new_bytes),
                       "old_text": old_bytes.decode("utf-8"), "new_text": new_bytes.decode("utf-8")},
            "backlinks": planned_backlinks, "unrewritten_refs": unrewritten_refs,
            "started_at": now_kst(),
        }
        _save_rename_journal(vault, plan)
        approvals.record_move(vault, n.id, path, dst)
        _swap_target_file(path, dst, new_bytes, case_only, tmp=tmp_p)
        idx.retarget(path, dst, placement.space_of(vault, dst))
        report = _finish_rename_plan(vault, idx, plan, seen=_seen, resuming=False)
        _clear_rename_journal(vault)
        new_node = contract.parse_bytes(dst, new_bytes)
        return {"ok": True, "name": dst.stem, "id": n.id,
                "path": posix_rel(dst, vault.root), "new_hash": sha256_bytes(new_bytes),
                **report, "dangling": node_checks.dangling_of(vault, dst, new_node.meta, new_node.body, idx)}
