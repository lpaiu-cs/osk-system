"""osk.node_moves — 노드와 군집의 이동, 노드의 삭제와 경유 노드의 폐기.

이동은 파일의 자리만 바꾼다 — id와 본문은 그대로다. 계획을 세워 한꺼번에 옮기고, 보호영역의 이동
기록과 허브의 Link를 함께 맞춘다. `write`와 같은 전역 변경 잠금 안에서 돈다."""
from __future__ import annotations
import hashlib
import json
import os
import re
from pathlib import Path
from .core import (ID_RE, canon_rel, local_lock_path, now_kst, posix_rel, resolve_in_root,
                   sha256_bytes, sha256_file)
from . import (approvals, cluster_gate, contract, distillation, distillation_store, evidence, graph,
               hub_activity, hub_wiring, node_checks, nodefile, organization, provenance, rechecks, scope_memory, placement)
from .errors import WriteError
from .naming import Listing, name_collision, nfc, portable_name_key, title_errors
from .vault import Vault


TRASH = ".trash/osk"        # 삭제한 노드의 자리 — Obsidian의 vault 휴지통 안이다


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
        raise WriteError(f"Node not found: {name} — nothing was moved")
    cluster_gate.reject_governance(placement.space_of(vault, path))
    # 허브 노드는 이름이 군집에 결박한다 (시행령 §3 6항) — 밖으로 나가면
    # 군집이 허브를 잃고, 도착지에는 남의 군집 이름을 단 노드가 앉는다.
    # 하위 허브도 같은 식으로 걸린다(`placement.is_hub`) — 하위 군집의 재편은
    # 허브만 옮기는 일이 아니라 폴더째 옮기는 일이므로 `move_cluster`가 맡는다.
    if placement.is_hub(path):
        raise WriteError(
            "A hub node must stay in its cluster — nothing was moved",
            [f"`{name}` is the hub of the cluster with the same name, `= …/{path.parent.name}` (Bylaws "
             "§3(6)). Use `move_cluster` to move the entire cluster."])
    target = dest_dir / path.name
    dst_kind = placement.space_of(vault, target)   # 소속은 노드 파일 경로로 판정한다
    cluster_gate.require_node_cluster(dst_kind, dest_space)
    clash = name_collision(dest_dir, path.stem)
    if clash is not None:
        raise WriteError(
            f"Name already exists at the destination: {clash} — names differing only in case or Unicode "
            "normalization resolve to the same path on NTFS and APFS")
    try:
        n = contract.parse(path)
    except (OSError, ValueError) as e:
        raise WriteError(f"Corrupt node — inspect it manually before proceeding: {name} ({e})")
    return path, target, n


def _apply_move(vault: Vault, path: Path, target: Path, n, idx) -> None:
    """검사를 통과한 이동 하나를 수행한다. 바이트 불변 — `updated` 갱신 없음."""
    # 마지막 방어선 — 목적지가 이미 차 있으면 덮지 않는다. 계획 단계의 검사는
    # 계획을 세울 때의 파일시스템을 보므로, **이 묶음의 앞선 이동이 방금 만든**
    # 파일은 보지 못한다. 대소문자를 접는 파일시스템에서 `Foo.md`가 놓인 자리에
    # `foo.md`를 rename하면 `os.replace`가 조용히 덮는다.
    if target.exists():
        raise WriteError(
            f"Destination already occupied: {posix_rel(target, vault.root)} — nothing was overwritten. This "
            "filesystem treats names that differ only in case or Unicode normalization as the same path")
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
        new_kind[nfc(src.stem)] = after[src]
        if n.id:
            new_kind[n.id] = after[src]

    gone = {Path(os.path.realpath(src)) for src in after}

    def resolve_after(name):
        r = idx.resolve(name)
        if r[0] != "node":
            return r
        if "/" in name:
            # 경로형은 옛 자리를 가리킨다 — 이동 뒤에는 끊긴 참조(경고)다.
            # 옛 소속으로 판정하면 함께 옮기는 두 노드 사이의 경로형 Link가
            # scope 간 위반으로 오판돼 이동이 거부됐다.
            return ("dangling",) if gone.intersection(graph.link_paths(vault, name, idx.candidates)) else r
        key = nfc(name)
        return ("node", new_kind[key]) if key in new_kind else r

    hub_keep = {h["hub"]: {nfc(s) for s in h["remove"]} for h in stale if "remove" in h}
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
            if pred is None and nfc(contract.target_stem(t)) in hub_keep.get(p.stem, ()):
                continue
            errs = node_checks.topology_of(vault, idx, k1, n, t, pred, resolve=resolve_after)
            if errs and not node_checks.topology_of(vault, idx, k0, n, t, pred):
                # 쓰기용 꼬리("옮기는 중이면 먼저 옮기고…")는 여기서 거꾸로 읽힌다
                out += [e.split(" — ", 1)[0] for e in errs]
    out += _move_provenance_errors(vault, moved, after)
    return list(dict.fromkeys(out))   # Link와 derived-from이 같은 줄을 낸다


def _move_provenance_errors(vault: Vault, moved: dict, after: dict) -> list[str]:
    """출처 원장에 활성 원료 라운드를 가진 노드의 Domain 이동을 차단한다(헌법 제8조 3항, #491)."""
    to_domain = [(src, n) for src, n in moved.items()
                 if after.get(src, (None,))[0] == "domain" and placement.space_of(vault, src)[0] != "domain"]
    if not to_domain:
        return []
    try:
        prov_raw = provenance.active_raw_refs_by_node(vault)
    except (OSError, ValueError) as e:
        raise WriteError(f"Could not read the provenance ledger. The Domain move did not proceed: {e}") from e
    return [f"Direct reference from Domain to a citation record (provenance ledger): {src.stem} → {ref}"
            for src, n in to_domain for ref in prov_raw.get(n.id, ())]


def move_node(vault: Vault, name: str, dest_space: str, *, _seen: dict | None = None) -> dict:
    """군집 재배정. 이동은 바이트 불변이라 CAS가 없다(경로는 상태, 동일성은
    id)."""
    r = move_nodes(vault, [name], dest_space, _seen=_seen)
    if not r["ok"]:
        return r
    one = r["moved"][0]
    return {"ok": True, "name": one["name"], "id": one["id"],
            "path": one["path"], "new_hash": one["new_hash"],
            "moved_from": one["moved_from"], "dangling": one["dangling"],
            "hub_links": r["hub_links"]}


def move_nodes(vault: Vault, names: list[str], dest_space: str, *,
               _seen: dict | None = None, _pre_check=None) -> dict:
    """노드 여럿을 한 군집으로 옮긴다 — 검사 실패는 전부 거부, I/O 중단은 이어서 복구.

    분화(시행령 §3 7항)의 실제 모양이 이것이다: 한 갈래를 통째로 하위 군집에
    내린다. 하나씩 부르면 잠금과 색인을 N번 짓고(v3.7.0이 세운 "쓰기 1회 =
    색인 1회"의 반대), 중간에 하나가 거부되면 절반만 내려간 상태가 남는다.

    검사를 **전부 먼저** 돌리고 하나라도 걸리면 아무것도 쓰지 않는다. 그 뒤의
    실행은 개별 `os.replace`라 원자적이지만 묶음은 아니다 — 실행 중 OSError는
    이미 옮긴 것을 되돌리지 않고 그대로 보고한다(자료는 어느 쪽에도 남아 있고,
    이동은 바이트 불변이라 되돌리기가 다시 옮기는 일이다)."""
    if not names:
        raise WriteError("No nodes to move")
    with nodefile.mutation(vault):
        idx = graph.Index(vault)                     # 이 이동이 쓰는 색인은 하나다
        nodefile.require_complete(idx)
        dest_dir = resolve_in_root(vault, dest_space)
        if _pre_check:
            _pre_check(idx, names, dest_dir)
        if dest_dir is None or not dest_dir.is_dir():
            dest_dir = cluster_gate.new_cluster_gate(vault, dest_space, dest_dir, "This move")
        seen, seen_keys, plans = set(), {}, []
        for name in names:
            plan = _plan_move(vault, name, dest_dir, dest_space, idx)
            src = plan[0]
            if src in seen:
                raise WriteError(f"Cannot move the same node twice: {name}")
            seen.add(src)
            key = portable_name_key(src.stem)
            if key in seen_keys:
                raise WriteError(
                    f"Cannot move these nodes together because their names collide: {seen_keys[key]} / "
                    f"{src.stem} — names that differ only in case or Unicode normalization resolve to the "
                    "same path on NTFS and APFS, so one file would overwrite the other. Nothing was moved")
            seen_keys[key] = src.stem
            plans.append(plan)
        srcs = {p.parent for p, _t, _n in plans}
        moved_stems = {p.stem for p, _t, _n in plans}
        moved_paths = {p.stem: (Path(os.path.realpath(p)), posix_rel(p, vault.root))
                       for p, _t, _n in plans}
        stale = hub_wiring.plan_hub_links(srcs - {dest_dir}, dest_dir, moved_stems, idx)
        bad = _move_topology(vault, plans, stale, idx)
        if bad:
            raise WriteError(
                "This move would break reference topology — nothing was moved", bad + [
                    "A node's path determines its membership (Constitution Art. 8(3)). After this move, "
                    "these references would violate the rules and block even unrelated writes to the "
                    "affected nodes. Remove the references first using `remove_edges` or `old_text` in `update_node`. "
                    "List nodes that must move together in the same `names` argument. To share knowledge "
                    "across scopes, distill it into a Domain node and reference that node."])
        dtop = dest_dir.relative_to(vault.root).parts[:2]
        crossed = sorted(p.stem for p, _t, _n in plans
                         if p.relative_to(vault.root).parts[:2] != dtop)
        out = []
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
                        "instruction": "The move stopped partway through. Read each node's ID, current "
                                       "location, and hash, then resume only the moves listed in remaining. "
                                       "Keep the move open in the organization review until the hub links "
                                       "are in place."}
            out.append({"name": path.stem, "id": n.id,
                        "path": posix_rel(target, vault.root), "new_hash": before,
                        "moved_from": posix_rel(path, vault.root),
                        "dangling": node_checks.dangling_of(vault, target, n.meta, n.body, idx)})
            organization.checkpoint_moves(vault, idx)
        settled = hub_wiring.settle_hub_links(
            vault, srcs - {dest_dir}, dest_dir, moved_stems, moved_paths, idx, seen=_seen)
        r = {"ok": True, "moved": out, "count": len(out),
             "dest": posix_rel(dest_dir, vault.root), "hub_links": settled, "move_key": move_key}
        if crossed:
            r["crossed_scope"] = {
                "nodes": crossed,
                "why": "The move crossed a top-level cluster boundary. Standalone list entries in the "
                       "source hub were removed automatically. Any remaining references become direct "
                       "cross-scope references that the validator blocks (Constitution Art. 8(3)). Address "
                       "the remaining `remove` and `add` entries in `hub_links`."}
        return r


def _locate_cluster_hub(vault: Vault, name: str, idx) -> tuple[Path, contract.Node, bool]:
    path, n, dup_rem = _locate_for_rename(vault, name, idx, tool_name="move_cluster", arg_name="name")
    if not placement.is_hub(path):
        raise WriteError(
            f"Not a cluster: {name} — to move or rename an entire cluster, specify its hub (the node with "
            "the same name as the folder). Use `move_nodes` to move ordinary nodes and `rename_node` to "
            "rename them")
    return path, n, dup_rem


def _reject_protected_region_root(vault: Vault, sdir: Path) -> None:
    sdir_rel = posix_rel(sdir, vault.root)
    recs = approvals.records(vault)
    regions = sorted({r.get("region") for r in recs if isinstance(r.get("region"), str) and r.get("region")})
    hit = [reg for reg in regions
           if (reg == sdir_rel or reg.startswith(sdir_rel + "/"))
           and approvals.state(vault, reg, recs) != "unprotected"]
    if hit:
        raise WriteError(
            "Cannot use move_cluster to move or rename the root of a protected region or a protected region "
            f"nested within the cluster: {hit}",
            ["Protection is bound to the region's path (Bylaws §6). First unprotect the region in the CLI "
             "with `osk unprotect`, then move or rename it and protect its new path."])


def _check_cluster_source(vault: Vault, src: Path) -> Path:
    sdir = src.parent
    cluster_gate.reject_governance(placement.space_of(vault, src))
    srel = sdir.relative_to(vault.root).parts
    if len(srel) <= 2:
        raise WriteError(
            f"Cannot move or rename a top-level cluster with move_cluster: {posix_rel(sdir, vault.root)}",
            ["Moving or renaming a top-level cluster (the root of a scope, domain, or Facet) affects "
             "project bindings and scope memory. OSK tools cannot make this change. Propose it to the user "
             "(Bylaws §3(1))."])
    _reject_protected_region_root(vault, sdir)
    return sdir


def _resolve_cluster_dest_parent(vault: Vault, sdir: Path, dest_parent: str | None) -> tuple[Path, bool]:
    if dest_parent is None:
        return sdir.parent, False
    ddir = resolve_in_root(vault, dest_parent)
    if ddir is None or not ddir.is_dir():
        raise WriteError(
            f"Destination cluster not found: {dest_parent} — you can move a cluster only into an existing "
            "cluster. Create the destination cluster first")
    cluster_gate.reject_governance(placement.space_of(vault, ddir / "x.md"))
    srel, drel = sdir.relative_to(vault.root).parts, ddir.relative_to(vault.root).parts
    if srel[:2] != drel[:2]:
        raise WriteError(
            f"Cannot cross a top-level cluster boundary: {posix_rel(sdir, vault.root)} → {dest_parent}",
            ["This move would change the membership of every node in the cluster at once, invalidating many "
             "existing references (Constitution Art. 8(3)). Sharing knowledge across scopes requires "
             "**distillation**. Distill it into a Domain node and reference that node instead of "
             "reorganizing the cluster."])
    if sdir in ddir.parents or sdir == ddir:
        raise WriteError(f"Cannot move a cluster into itself: {posix_rel(sdir, vault.root)} → {dest_parent}")
    if not placement.hub_file(ddir) and ddir.parent.resolve() not in {
            (vault.root / s).resolve() for s in placement.node_spaces(vault)}:
        raise WriteError(f"Cannot move into a cluster without a hub: {dest_parent}")
    return ddir, not graph.same_file(ddir, sdir.parent)


def _dir_entry_collision(directory: Path, wanted_name: str, *, skip_name: str | None = None) -> str | None:
    pkey = portable_name_key(wanted_name)
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return None
    for e in entries:
        if skip_name is not None and e.name == skip_name:
            continue
        if portable_name_key(e.name) == pkey:
            return e.name
    return None


def _check_cluster_rename_name(vault: Vault, src: Path, hub_node: contract.Node,
                               sdir: Path, target_name: str, idx) -> None:
    if not isinstance(target_name, str):
        raise WriteError("New cluster name must be a string — no changes made")
    errs = title_errors(target_name)
    if len(target_name) > 120:
        errs.append(f"Title exceeds the 120-character limit: {len(target_name)} characters")
    if errs:
        raise WriteError("Contract violation — no changes made", errs)
    extra = [k for k in hub_node.meta if k not in contract.ORDER and k not in contract.PREDICATES]
    if extra:
        raise WriteError("The OSK interface cannot rename this hub because the contract does not define "
                         f"these fields: {extra}",
                         [f"Field not defined in the contract: {k}" for k in extra])
    pkey = portable_name_key(target_name)
    for stem in idx.names:
        if stem == target_name or portable_name_key(stem) == pkey:
            if any(not graph.same_file(p, src) for p in idx.candidates(stem)):
                raise WriteError(
                    f"Name already in use or portability key collision: {stem} — nothing was changed. Names "
                    "that differ only in case or Unicode normalization also collide on NTFS and APFS")
    clash = _other_dir_collision(sdir, target_name, src.name) or _dir_entry_collision(
        sdir, f"{target_name}.md", skip_name=src.name)
    if clash is not None:
        raise WriteError(f"Name already exists in the cluster folder: {clash} — no changes made")


def _check_cluster_target(vault: Vault, src: Path, hub_node: contract.Node, sdir: Path,
                          ddir: Path, target_name: str, moving_parent: bool, renaming: bool,
                          idx) -> tuple[Path, bool, bool]:
    target_dir = ddir / target_name
    cluster_gate.require_node_cluster(
        placement.space_of(vault, target_dir / "x.md"), posix_rel(target_dir, vault.root))
    if renaming:
        _check_cluster_rename_name(vault, src, hub_node, sdir, target_name, idx)
    skip = sdir.name if not moving_parent else None
    clash = _dir_entry_collision(ddir, target_name, skip_name=skip)
    if clash is not None or (moving_parent and target_dir.exists()):
        raise WriteError(
            "A cluster or another entry with this name already exists at the destination: "
            f"{posix_rel(ddir / (clash or target_name), vault.root)} — subcluster names must be globally "
            "unique")
    case_only_dir = (not moving_parent and target_name != sdir.name
                     and portable_name_key(target_name) == portable_name_key(sdir.name))
    case_only_hub = renaming and portable_name_key(target_name) == portable_name_key(src.stem)
    return target_dir, case_only_dir, case_only_hub


def _check_cluster_protected_boundary(vault: Vault, src: Path, ddir: Path,
                                      planned_backlinks: list[dict], moving_parent: bool) -> None:
    src_regions = set(approvals.containing_regions(vault, src))
    dst_regions = set(approvals.containing_regions(vault, ddir / "x.md")) if moving_parent else src_regions
    if src_regions == dst_regions:
        _check_protected_boundary(vault, src, planned_backlinks)
        return
    if src_regions and dst_regions:
        raise WriteError(
            "Cannot rename a cluster while moving it between protected regions — no changes made",
            [f"Source protected regions: {sorted(src_regions)}, destination protected regions: "
             f"{sorted(dst_regions)}",
             "Move and rename the cluster in separate steps, or make sure the source and destination have "
             "the same protected region boundaries and try again."])
    mismatched = []
    for entry in planned_backlinks:
        p = resolve_in_root(vault, entry.get("pre_path") or entry["path"])
        if p is None:
            continue
        b_regions = set(approvals.containing_regions(vault, p))
        if b_regions:
            mismatched.append((entry["name"], entry.get("pre_path") or entry["path"], sorted(b_regions)))
    if mismatched:
        raise WriteError(
            "The cluster was neither moved nor renamed because incoming references cross a protected region "
            "boundary",
            [f"`{nm}` ({rel}): protected regions containing the incoming reference: {b_regs}" for nm, rel, b_regs in mismatched]
            + ["Move and rename the cluster in separate steps, or fix the references in the affected "
               "protected region first."])


def _strip_md_ext(rel: str) -> str:
    return re.sub(r"\.md$", "", rel, flags=re.IGNORECASE)


def _child_path_rules(vault: Vault, move_pairs: list, src: Path) -> list[dict]:
    rules = []
    for p, _k, dst_p in move_pairs:
        if graph.same_file(p, src):
            continue
        rules.append({
            "old_stem": p.stem,
            "old_real": str(Path(os.path.realpath(p))),
            "old_rel": posix_rel(p, vault.root),
            "new_target": _strip_md_ext(posix_rel(dst_p, vault.root)),
        })
    return rules


def _rules_from_dicts(items: list[dict] | None) -> list[tuple]:
    return [(r["old_stem"], Path(r["old_real"]), r["old_rel"], r["new_target"], True)
            for r in (items or ())]


def _plan_cluster_backlinks(vault: Vault, idx, src: Path, old_real: Path, sdir: Path,
                            target_dir: Path, new_hub: Path, dup_stem_remaining: bool,
                            extra_rules: list[tuple] = ()) -> tuple[list[dict], list[dict]]:
    old_stem, old_rel = src.stem, posix_rel(src, vault.root)
    direct_hub = placement.hub_file(sdir.parent) if dup_stem_remaining else None
    planned, unrewritten = [], []
    for p in idx.mentioning([old_stem]):
        if graph.same_file(p, src) or graph.same_file(p, new_hub):
            continue
        path_only = dup_stem_remaining and not (direct_hub is not None and graph.same_file(p, direct_hub))
        status, info, ambig = _plan_one_backlink(
            vault, p, old_stem, old_real, old_rel, new_hub.stem,
            path_only=path_only, extra_rules=extra_rules)
        post_p = (target_dir / p.relative_to(sdir)) if sdir in p.parents else p
        post_rel = posix_rel(post_p, vault.root)
        if status == "planned" and info is not None:
            info["pre_path"] = info["path"]
            info["path"] = post_rel
            planned.append(info)
        elif status == "unrewritten" and info is not None:
            info["path"] = post_rel
            unrewritten.append(info)
        if ambig:
            unrewritten.append({"name": p.stem, "path": post_rel, "reason": "ambiguous_duplicate_stem"})
    return planned, unrewritten


def _swap_cluster_dir(sdir: Path, target_dir: Path, case_only_dir: bool, tmp_dir: Path | None) -> None:
    if case_only_dir:
        assert tmp_dir is not None
        os.replace(sdir, tmp_dir)
        os.replace(tmp_dir, target_dir)
        return
    os.replace(sdir, target_dir)


def _prune_auto_removed_hub_from_rewritten(report: dict, hub_links: list[dict]) -> None:
    if not report.get("rewritten_refs"):
        return
    cleared = {h["hub"] for h in hub_links if h.get("auto_removed") and not h.get("remove")}
    if cleared:
        report["rewritten_refs"] = [nm for nm in report["rewritten_refs"] if nm not in cleared]


def _record_departure_strip_plan(vault: Vault, plan: dict, old_parent: Path, new_stem: str,
                                 moved_paths: dict[str, tuple[Path, str]]) -> None:
    """출발 허브 단독 목록 자동 제거 직전 상태를 저널에 남겨 배선 중·직후 중단 시에도 승계·응답을 재생한다."""
    if plan.get("departure_strip"):
        return
    dep_hub = placement.hub_file(old_parent)
    if dep_hub is None:
        return
    try:
        raw_before = dep_hub.read_bytes()
        dep_node = contract.parse_bytes(dep_hub, raw_before)
    except (OSError, ValueError):
        return
    off = contract.body_offset(raw_before)
    cand_body, bare_hits = hub_wiring.strip_bare_hub_lines(
        raw_before[off:].decode("utf-8"), vault, {new_stem}, moved_paths)
    if not bare_hits:
        return
    new_bytes = raw_before[:off] + cand_body.encode("utf-8")
    plan["departure_strip"] = {
        "hub": dep_hub.stem, "path": posix_rel(dep_hub, vault.root), "id": dep_node.id,
        "old_hash": sha256_bytes(raw_before), "new_hash": sha256_bytes(new_bytes),
        "old_text": raw_before.decode("utf-8"), "new_text": new_bytes.decode("utf-8"),
        "auto_removed": bare_hits,
    }
    _save_rename_journal(vault, plan)


def _reconcile_departure_strip(vault: Vault, idx, plan: dict, hlinks: list[dict],
                               seen: dict | None) -> list[dict]:
    """배선 정리 중·직후 중단 뒤 재개 시 이미 자동 제거된 출발 허브의 승계와 `hub_links` 항목을 재생한다."""
    dep = plan.get("departure_strip")
    if not isinstance(dep, dict):
        return hlinks
    hub_name = dep.get("hub", "")
    existing = next((h for h in hlinks if h.get("hub") == hub_name), None)
    if existing is not None and existing.get("auto_removed"):
        return hlinks
    dep_p = resolve_in_root(vault, dep.get("path") or "")
    if dep_p is None or not dep_p.is_file() or sha256_file(dep_p) != dep.get("new_hash"):
        return hlinks
    old_b, new_b = dep["old_text"].encode("utf-8"), dep["new_text"].encode("utf-8")
    nid = dep.get("id") or ""
    if seen is not None and nid and seen.get(nid) == rechecks.state(old_b):
        seen[nid] = rechecks.state(new_b)
    if nid:
        rechecks.carry_mechanical_edits(vault, idx, {nid: (old_b, new_b)})
        distillation_store.carry_hash_change(vault, nid, dep["old_hash"], dep["new_hash"])
    if existing is not None:
        existing["auto_removed"] = list(dep["auto_removed"])
        return hlinks
    return [{"hub": hub_name, "hash": dep["new_hash"], "auto_removed": list(dep["auto_removed"])}, *hlinks]


def _complete_cluster_rename(vault: Vault, idx, plan: dict, new_hub: Path, *,
                             seen: dict | None, resuming: bool) -> tuple[dict, list[dict]]:
    """정상 실행과 복구 실행이 공유하는 군집 이동·개명 완료 절차 — 허브 배선 정리 뒤에 저널을 지운다."""
    report = _finish_rename_plan(vault, idx, plan, seen=seen, resuming=resuming)
    hlinks: list[dict] = []
    if plan.get("moving_parent"):
        old_parent = resolve_in_root(vault, plan.get("old_parent_path") or "")
        dest_p = resolve_in_root(vault, plan.get("dest_parent_path") or "")
        if old_parent is not None and dest_p is not None:
            moved_paths = {new_hub.stem: (Path(plan["old_real"]), plan["old_path"])}
            _record_departure_strip_plan(vault, plan, old_parent, new_hub.stem, moved_paths)
            hlinks = hub_wiring.settle_hub_links(
                vault, {old_parent}, dest_p, {new_hub.stem}, moved_paths, idx, seen=seen)
            hlinks = _reconcile_departure_strip(vault, idx, plan, hlinks, seen)
    _prune_auto_removed_hub_from_rewritten(report, hlinks)
    _clear_rename_journal(vault)
    return report, hlinks


def _execute_cluster_rename(vault: Vault, idx, src: Path, hub_node: contract.Node, sdir: Path,
                            ddir: Path, target_dir: Path, inside: list, moving_parent: bool,
                            case_only_dir: bool, case_only_hub: bool, dup_rem: bool,
                            seen: dict | None) -> dict:
    old_bytes = src.read_bytes()
    old_real, old_rel = Path(os.path.realpath(src)), posix_rel(src, vault.root)
    new_hub = target_dir / f"{target_dir.name}.md"
    move_pairs = [(p, k, (new_hub if graph.same_file(p, src) else target_dir / p.relative_to(sdir)))
                  for p, k in inside]
    child_rule_dicts = _child_path_rules(vault, move_pairs, src)
    extra_rules = _rules_from_dicts(child_rule_dicts)
    new_bytes = _prepare_target_bytes(
        vault, src, new_hub, hub_node, old_bytes, old_real, old_rel, extra_rules=extra_rules)
    planned_bl, unrewritten = _plan_cluster_backlinks(
        vault, idx, src, old_real, sdir, target_dir, new_hub, dup_rem, extra_rules=extra_rules)
    _check_cluster_protected_boundary(vault, src, ddir, planned_bl, moving_parent)
    inside_ids = {idx.node(p).id for p, _k in inside if idx.node(p).id}
    affected_ids = inside_ids | {b["id"] for b in planned_bl if b.get("id")}
    _check_pending_distillations(vault, affected_ids, idx)
    moved_children = {idx.node(p).id: [dst_p.stem, posix_rel(dst_p, vault.root)]
                      for p, _k, dst_p in move_pairs if not graph.same_file(p, src) and idx.node(p).id}
    tmp_dir = (ddir / f".osk-cluster-rename-{hub_node.id}.tmp") if case_only_dir else None
    tmp_hub = _rename_tmp_path(new_hub, hub_node.id) if case_only_hub else None
    plan = {
        "kind": "cluster", "node_id": hub_node.id, "old_stem": src.stem, "new_stem": new_hub.stem,
        "old_path": old_rel, "new_path": posix_rel(new_hub, vault.root), "old_real": str(old_real),
        "sdir_path": posix_rel(sdir, vault.root), "target_dir_path": posix_rel(target_dir, vault.root),
        "old_parent_path": posix_rel(sdir.parent, vault.root), "dest_parent_path": posix_rel(ddir, vault.root),
        "moving_parent": moving_parent, "dup_stem_remaining": dup_rem,
        "case_only_dir": case_only_dir, "case_only": case_only_hub,
        "tmp_dir_path": posix_rel(tmp_dir, vault.root) if tmp_dir is not None else None,
        "old_hub_in_target_path": posix_rel(target_dir / src.name, vault.root),
        "tmp_path": posix_rel(tmp_hub, vault.root) if tmp_hub is not None else None,
        "nodes_count": len(inside), "moved_children": moved_children,
        "child_path_rules": child_rule_dicts,
        "target": {"old_hash": sha256_bytes(old_bytes), "new_hash": sha256_bytes(new_bytes),
                   "old_text": old_bytes.decode("utf-8"), "new_text": new_bytes.decode("utf-8")},
        "backlinks": planned_bl, "unrewritten_refs": unrewritten, "started_at": now_kst(),
    }
    _save_rename_journal(vault, plan)
    for p, _k, dst_p in move_pairs:
        approvals.record_move(vault, idx.node(p).id, p, dst_p,
                              path_rewritten=not graph.same_file(p, src))
    _swap_cluster_dir(sdir, target_dir, case_only_dir, tmp_dir)
    _swap_target_file(target_dir / src.name, new_hub, new_bytes, case_only_hub, tmp=tmp_hub)
    for p, k, dst_p in move_pairs:
        idx.retarget(p, dst_p, k)
    report, hlinks = _complete_cluster_rename(vault, idx, plan, new_hub, seen=seen, resuming=False)
    new_node = contract.parse_bytes(new_hub, new_bytes)
    return {"ok": True, "cluster": target_dir.name, "name": new_hub.stem, "id": hub_node.id,
            "path": posix_rel(target_dir, vault.root), "moved_from": posix_rel(sdir, vault.root),
            "new_hash": sha256_bytes(new_bytes), "nodes": len(inside), "hub_links": hlinks,
            **report, "dangling": node_checks.dangling_of(vault, new_hub, new_node.meta, new_node.body, idx)}


def _cluster_inside(idx, sdir: Path) -> list[tuple[Path, tuple]]:
    try:
        inside = idx.entries_under(sdir)
    except ValueError as exc:
        raise WriteError(str(exc)) from None
    dup_in = [nid for p, _k in inside if (nid := idx.node(p).id) and nid in idx.dup_ids]
    if dup_in:
        raise WriteError("A node in the cluster has a duplicate ID — the cluster was neither moved nor renamed",
                         [f"{nid}: {idx.dup_ids[nid]}" for nid in sorted(set(dup_in))])
    return inside


def _relocate_directory(vault, idx, inside, sdir, target_dir):
    for p, _k in inside:
        approvals.record_move(vault, idx.node(p).id, p, target_dir / p.relative_to(sdir))
    os.replace(sdir, target_dir)
    for p, k in inside:
        idx.retarget(p, target_dir / p.relative_to(sdir), k)


def review_target(src: Path, dest: Path, *, demote=False) -> Path:
    if placement.is_hub(src) and not demote:
        dest = dest / src.parent.name
    return dest / src.name


def check_review_move(idx, src: Path, dest: Path, *, demote=False) -> Path:
    """Validate a direct member move, including into a not-yet-created split branch."""
    vault = idx.vault
    if src.relative_to(vault.root).parts[:2] != dest.relative_to(vault.root).parts[:2]:
        raise WriteError("A review cannot cross clusters")
    if set(approvals.containing_regions(vault, src)) != set(approvals.containing_regions(vault, dest / src.name)):
        raise WriteError("Review move crosses a protected boundary")
    if not placement.is_hub(src):
        return _plan_move(vault, src.stem, dest, posix_rel(dest, vault.root), idx)[1]
    folder = _check_cluster_source(vault, src)
    if dest.is_relative_to(folder):
        raise WriteError("Cannot move a hub into its own subtree")
    if demote:
        if name_collision(dest, src.stem):
            raise WriteError("Retired hub name already occupied")
        return review_target(src, dest, demote=True)
    _cluster_inside(idx, folder)
    if name_collision(dest, folder.name, suffix=None) or (dest / folder.name).exists():
        raise WriteError("Cluster destination already occupied")
    return review_target(src, dest)


def review_move_locked(idx, src: Path, target: Path) -> None:
    """The enclosing decision journals all direct moves and edits both sides of the index."""
    if placement.is_hub(src) and placement.is_hub(target):
        _relocate_directory(idx.vault, idx, _cluster_inside(idx, src.parent), src.parent, target.parent)
    else:
        _apply_move(idx.vault, src, target, idx.node(src), idx)


def move_cluster(vault: Vault, name: str, dest_parent: str | None = None,
                 new_name: str | None = None, *, _seen: dict | None = None, _pre_check=None) -> dict:
    """하위 군집을 폴더째 이동하거나 개명한다(둘 중 하나 이상 필수, 동시 수행 허용).

    - 하위 군집에 한해 허용하며 최상위 군집(Scope/Domain/Facet 루트)은 거부한다.
    - 이동만 하면 바이트 불변으로 폴더째 옮기고 출발·도착 허브 링크를 반자동 정리한다(결정 2-A).
    - 개명(`new_name`)이 포함되면 폴더와 동명 허브 파일을 원자적으로 개명하고, 하위 전체 노드의
      `approvals.record_move`와 전 노드의 `[[옛 허브명]]` 역참조 치환·재검토 승계를 수행한다(결정 3-A)."""
    if dest_parent is None and new_name is None:
        raise WriteError("Specify dest_parent, new_name, or both — nothing was changed")
    with nodefile.mutation(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        if _pre_check:
            _pre_check(idx, [name], resolve_in_root(vault, dest_parent) if dest_parent else None)
        resumed, idx = _recover_rename_journal(vault, idx, name, new_name, _seen, for_cluster=True,
                                               dest_parent=dest_parent)
        if resumed is not None:
            return resumed
        src, hub_node, dup_rem = _locate_cluster_hub(vault, name, idx)
        sdir = _check_cluster_source(vault, src)
        ddir, moving_parent = _resolve_cluster_dest_parent(vault, sdir, dest_parent)
        target_name = sdir.name if new_name is None else new_name
        renaming = new_name is not None and new_name != sdir.name
        if not moving_parent and not renaming:
            if dest_parent is not None and new_name is None:
                raise WriteError(f"Already at that location: {posix_rel(sdir, vault.root)}")
            inside = _cluster_inside(idx, sdir)
            return {"ok": True, "no_change": True, "cluster": sdir.name, "name": src.stem,
                    "id": hub_node.id, "path": posix_rel(sdir, vault.root),
                    "new_hash": sha256_file(src), "nodes": len(inside), "hub_links": []}
        target_dir, case_only_dir, case_only_hub = _check_cluster_target(
            vault, src, hub_node, sdir, ddir, target_name, moving_parent, renaming, idx)
        inside = _cluster_inside(idx, sdir)
        if renaming:
            return _execute_cluster_rename(
                vault, idx, src, hub_node, sdir, ddir, target_dir, inside, moving_parent,
                case_only_dir, case_only_hub, dup_rem, _seen)
        old_hub_real, old_hub_rel = Path(os.path.realpath(src)), posix_rel(src, vault.root)
        _relocate_directory(vault, idx, inside, sdir, target_dir)
        settled = hub_wiring.settle_hub_links(
            vault, {sdir.parent}, ddir, {sdir.name},
            {sdir.name: (old_hub_real, old_hub_rel)}, idx, seen=_seen)
        return {"ok": True, "cluster": sdir.name,
                "path": posix_rel(target_dir, vault.root),
                "moved_from": posix_rel(sdir, vault.root),
                "nodes": len(inside),
                "hub_links": settled}


def _references_to(vault: Vault, path: Path, idx) -> tuple[list[Path], list[str]]:
    """그 노드를 가리키는 노드(Link·Predicate Edge)와, 제목이나 id를 적은 scope 기억."""
    name, nid = path.stem, idx.node(path).id
    inbound = []
    for p in idx.mentioning([name, nid]):
        if p == path:
            continue
        try:
            n = idx.node(p)
        except (OSError, ValueError):
            continue          # 판독되지 않는 파일은 참조를 말하지 않는다
        if hub_wiring.references_to(n, path, idx):
            inbound.append(p)
    memory = sorted(f.stem for f in scope_memory.sm_dir(vault).glob("*.md")
                    if any(k in nfc(f.read_text(encoding="utf-8", errors="replace"))
                           for k in (nfc(name), nid)))
    return sorted(inbound, key=lambda p: p.stem), memory


def archive_target(vault, nid, path):
    return vault.root / TRASH / nid / path.name


def review_archive(idx, path: Path, parent: Path) -> Path:
    """Only a pure table of contents whose last listing is being removed may be archived."""
    vault, nid = idx.vault, idx.node(path).id
    _check_cluster_source(vault, path)
    _check_pending_distillations(vault, {nid}, idx, "hub retirement")
    inbound, memory = _references_to(vault, path, idx)
    parent_edge = parent in inbound and any(
        relation != "Link" and (hit := idx.locate(ref.split("#", 1)[0].strip())) and hit[0] == path
        for relation, ref in idx.node(parent).references())
    if (any(p != parent for p in inbound) or parent_edge or memory
            or any(e["status"] == "active" for e in provenance.index_events(provenance.read_rows(vault)).get(nid, []))):
        raise WriteError("Retain the referenced hub as an ordinary note")
    target = archive_target(vault, nid, path)
    if canon_rel(vault.root, posix_rel(target, vault.root)) is None or target.exists():
        raise WriteError("Cannot reserve a recoverable archive location")
    return target


def archive_hub_locked(vault, path, target):
    nid = contract.parse(path).id
    with organization.forget_node(vault, nid):
        distillation_store.close_target(vault, nid)
        _to_trash(vault, path, target=target)


def _to_trash(vault: Vault, path: Path, *, target: Path | None = None) -> Path:
    """노드를 vault의 휴지통으로 옮긴다. 되돌리려면 그 파일을 도로 옮긴다. 휴지통은 스스로를 git에서 뺀다 —
    `.gitignore`를 고쳐 쓴 vault에서도 삭제한 글이 동기화에 실리지 않는다."""
    folder = vault.root / TRASH
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".gitignore").write_text("*\n", encoding="utf-8")
    if target is None:
        target, n = folder / path.name, 2
        while target.exists():
            target, n = folder / f"{path.stem} ({n}){path.suffix}", n + 1
    else:
        target.parent.mkdir(exist_ok=True)
    os.replace(path, target)
    return target


def delete_node(vault: Vault, name: str, expect_hash: str, *, _seen: dict | None = None,
                 _pre_check=None) -> dict:
    """사용자가 삭제를 요청한 노드 하나를 휴지통으로 옮긴다(Mechanism §6-2 3항).

    읽은 판의 해시(`expect_hash`)가 지금 판과 같을 때만 옮긴다. 그 노드의 허브에서 목록 줄은 함께 빼고, 다른
    노드나 scope 기억이 아직 가리키면 아무것도 바꾸지 않는다 — 가리키는 문장에도 지울 값이 적혀 있을 수 있어
    부른 쪽이 읽고 고쳐야 한다. 인용한 대화 라운드(`_cited/`)는 다른 근거와 함께 쓰이므로 남는다."""
    with nodefile.mutation(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        if _pre_check:
            _pre_check(idx, [name])
        path = nodefile.live_locate(vault, name, idx)
        if path is None or not path.is_file():
            raise WriteError(f"Node not found: {name} — nothing was deleted")
        kind = placement.space_of(vault, path)
        cluster_gate.reject_governance(kind)
        if kind[0] not in ("scope", "domain", "person"):
            raise WriteError(f"`{path.stem}` is not a Scope, Domain or Person node — nothing was deleted")
        if placement.is_hub(path):
            raise WriteError(f"`{path.stem}` is the hub of its cluster — nothing was deleted. No tool deletes a "
                             "cluster. Remove a statement from the hub with `update_node`, or delete the "
                             "cluster's nodes one by one.")
        if canon_rel(vault.root, f"{TRASH}/.gitignore") is None:
            # 링크를 따라가면 지운 글이 vault 밖이나 다른 군집에 놓이고, 그 자리의 `.gitignore`를 덮는다
            raise WriteError(f"`{TRASH}` leads to another place — part of the path is a link or junction, or its letter "
                             "case differs. Nothing was deleted. Ask the user to replace it with an ordinary folder, "
                             "then retry.")
        data = path.read_bytes()
        if sha256_bytes(data) != expect_hash:
            raise WriteError(f"`{path.stem}` is not the version you read — nothing was deleted. Read it again "
                             "with `read_node` and pass its hash as expect_hash.")
        try:
            n = contract.parse_bytes(path, data)
        except ValueError as e:
            raise WriteError(f"Corrupt node — inspect it manually before proceeding: {name} ({e})")
        # 이 노드를 쓰던 작업은 아래에서 끝낸다. 이 노드를 근거로 쓰는 다른 작업만 먼저 마쳐야 한다.
        _check_pending_distillations(vault, {n.id}, idx, "deletion", roles=("source",))
        hub = placement.hub_file(path.parent)
        inbound, memory = _references_to(vault, path, idx)
        blocking = [f"node `{p.stem}`" for p in inbound if hub is None or not graph.same_file(p, hub)]
        blocking += [f"scope memory `{m}` (edit it with `scope_memory`)" for m in memory]
        hub_before = hub.read_bytes() if hub is not None else None
        if not blocking and hub is not None:
            blocking = [f"hub `{hub.stem}`: {text}" for text in hub_wiring.unlist(vault, hub, path, idx, seen=_seen)]
        if blocking:
            said = ("Nothing was deleted — these places still refer to the node. Remove what the user wants "
                    "forgotten from each of them, then retry.")
            raise WriteError(said, [said, *blocking])       # MCP 응답은 위반 목록만 싣는다
        try:
            # 옮기기가 맨 뒤다. 옮긴 뒤에 적을 것이 남으면, 그 사이에 프로세스가 죽었을 때 되풀이된 증류 요청이 노드를
            # 다시 만들고 정돈 검토는 없는 노드를 계속 찾는다. 옮기지 못하면 저널의 표시는 뜻이 없고
            # (`distillation._deleted`) 검토 계획은 `forget_node`가 되돌린다.
            distillation_store.close_target(vault, n.id)
            with organization.forget_node(vault, n.id):
                trash = _to_trash(vault, path)
        except Exception:
            if hub is not None:
                nodefile.write_file(hub, hub_before)
            raise
        if _seen is not None:
            _seen.pop(n.id, None)
        kept = "The node is now in the trash at `trash`, on this device only"
        if evidence.coordinates(n.body):
            kept += ", and the conversation turns it cited stay in _cited"
        activity = hub_activity.record_write(vault, idx, path, n.id, created=False)
        return {"ok": True, **activity, "deleted": {"title": path.stem, "id": n.id, "path": posix_rel(path, vault.root)},
                "unlisted_from": hub.stem if hub in inbound else None, "trash": posix_rel(trash, vault.root),
                "kept": f"{kept}. Tell the user."}


def discard_transit(vault: Vault, title: str, confirm: str | None = None) -> dict:
    """경유 노드의 폐기 — Workbench 계약 §3의 통합·폐기 출구를 실행한다.

    들어오는 참조(Link·Predicate Edge)가 남았거나 scope 기억이 그 노드를 가리키면
    거부한다 — 재배선·정정이 먼저다. `confirm` 없이 부르면 지울 판(해시)만 알린다.
    사용자에게 확인받은 그 해시로 다시 부를 때만 지운다 — 확인한 뒤 바뀐 판은 지우지
    않는다. 새 대장은 두지 않는다. 지우기 전 판은 이 기기에 사본으로 남긴다 — 동기화
    전의 판은 vault git 이력에 없을 수 있다."""
    with nodefile.mutation(vault):
        idx = graph.Index(vault)
        if not idx.complete:
            raise ValueError("Could not inspect the entire vault — nothing was discarded: "
                             + "; ".join(idx.scan_errors[:3]))
        hit = idx.locate(title)
        if not hit or hit[1][0] != "workbench-transit":
            raise ValueError(f"`{title}` is not a Workbench transit node — only transit nodes can be "
                             "discarded (Workbench Contract §3)")
        path = hit[0]
        # 입력이 id·경로여도 실제 제목과 id로 찾는다 — 참조와 기억은 그 둘로 적힌다
        name, nid = path.stem, idx.node(path).id
        inbound, memory = _references_to(vault, path, idx)
        where = []
        if inbound:
            where.append("node " + ", ".join(p.stem for p in inbound))
        if memory:
            where.append("scope memory " + ", ".join(memory))
        if where:
            raise ValueError("Node not discarded — first redirect or correct these references to it: "
                             + "; ".join(where))
        plan = {"title": name, "id": nid, "path": posix_rel(path, vault.root), "hash": sha256_file(path)}
        if confirm is None:
            return {"ok": False, "plan": plan, "next": (
                "Get confirmation from the user, then rerun the same command with --confirm <hash>. To "
                "recover a deleted version, use the local copy identified by the copy field in the "
                "response. If the version was synced, you can also restore it from the vault's Git history.")}
        if confirm != plan["hash"]:
            raise ValueError("The current version differs from the one the user confirmed — nothing was "
                             "discarded. Ask the user to confirm again.")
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
        rel = entry.get("pre_path") or entry["path"]
        p = resolve_in_root(vault, rel)
        if p is None:
            continue
        b_regions = set(approvals.containing_regions(vault, p))
        if b_regions and b_regions != target_regions:
            mismatched.append((entry["name"], rel, sorted(b_regions)))
    if mismatched:
        t_label = ", ".join(sorted(target_regions)) if target_regions else "unprotected"
        raise WriteError(
            "Incoming references cross a protected-region boundary, so the node was not renamed. Reverting "
            "one region independently would break referential integrity.",
            [f"`{name}` ({rel}): protected regions containing the incoming reference: {b_regs}, protected "
             f"regions containing the rename target: {t_label}"
             for name, rel, b_regs in mismatched]
            + ["Make sure the rename target and its incoming references belong to the same protected "
               "regions, or fix the references in the affected region first. Then retry the rename."])


def _locate_for_rename(vault: Vault, old_title: str, idx, *,
                       tool_name: str = "rename_node",
                       arg_name: str = "old_title") -> tuple[Path, contract.Node, bool]:
    hits = idx.candidates(old_title)
    if len(hits) > 1:
        details = []
        for p in sorted(hits):
            try:
                nid = idx.node(p).id or "(no id)"
            except (OSError, ValueError):
                nid = "(unreadable)"
            details.append(f"{posix_rel(p, vault.root)} (id: {nid})")
        raise WriteError(
            f"Found {len(hits)} nodes with the same name — nothing was renamed because the target is ambiguous",
            details + [f"Retry `{tool_name}` by passing the target node's `id` as `{arg_name}` instead of "
                       "its title."])
    if not hits and re.match(ID_RE, str(old_title).strip()):
        nid = str(old_title).strip()
        if nid in idx.dup_ids:
            paths = sorted(idx.dup_ids[nid])
            raise WriteError(f"Found {len(paths)} nodes with the same ID — nothing was renamed: {paths}",
                             [graph.DUP_ID_ADVICE])
        hit = idx.by_id.get(nid)
        hits = [hit[0]] if hit else []
    if not hits or not hits[0].is_file():
        raise WriteError(f"Node not found: {old_title} — nothing was renamed")
    path = hits[0]
    twins = idx.id_twins(path)
    if twins:
        raise WriteError(f"Found {len(twins)} nodes with the same ID — nothing was renamed: {twins}",
                         [graph.DUP_ID_ADVICE])
    try:
        n = contract.parse(path)
    except (OSError, ValueError) as e:
        raise WriteError(f"Corrupt node — inspect it manually before proceeding: {old_title} ({e})")
    dup_stem_remaining = any(not graph.same_file(p, path) for p in idx.candidates(path.stem))
    return path, n, dup_stem_remaining


def _check_rename_source(vault: Vault, path: Path, n: contract.Node, idx) -> None:
    cluster_gate.reject_governance(placement.space_of(vault, path))
    if placement.is_hub(path):
        rel_dir = posix_rel(path.parent, vault.root)
        depth = len(path.parent.relative_to(vault.root).parts)
        if depth <= 2:
            raise WriteError(
                "Cannot rename a hub node on its own with `rename_node` — nothing was renamed",
                [f"`{path.stem}` is the hub of the top-level cluster `{rel_dir}` and shares its name "
                 "(Bylaws §3(6)).",
                 "Renaming a top-level cluster (a scope, domain, or Facet) affects project bindings and "
                 "scope memory. Neither `rename_node` nor `move_cluster` can rename it. Propose the change "
                 "to the user (Bylaws §3(1))."])
        raise WriteError(
            "Cannot rename a hub node on its own with `rename_node` — nothing was renamed",
            [f"`{path.stem}` is the hub of the subcluster `{rel_dir}` and shares its name (Bylaws §3(6)). "
             "Renaming only the hub would leave it with a different name from the cluster folder.",
             "Use `move_cluster(name=..., new_name=...)` to rename a subcluster and its hub — it renames "
             "both the folder and the hub file and updates all incoming references in the same operation."])
    extra = [k for k in n.meta if k not in contract.ORDER and k not in contract.PREDICATES]
    if extra:
        raise WriteError(
            f"The OSK interface cannot rename this node because the contract does not define these fields: {extra}",
            [f"Field not defined in the contract: {k}" for k in extra])


def _check_pending_distillations(vault: Vault, node_ids: set[str], idx, change: str = "rename", *,
                                 roles: tuple[str, ...] = ("target", "hub", "source")) -> None:
    pending = [p for p in distillation.pending_for_nodes(vault, node_ids, idx) if p["role"] in roles]
    if pending:
        raise WriteError(
            f"A node affected by this {change} has a pending distillation job — finish the distillation first",
            [f"Job `{p['key']}` (node `{p['node']}`, {p['role']}): {p['reason']} — complete it by passing `distill={{resume: '"
             f"{p['key']}'}}` to `update_node` or by retrying the original request"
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
        raise WriteError("Title must be a string — nothing was renamed")
    errs = title_errors(new_title)
    if len(new_title) > 120:
        errs.append(f"Title exceeds the 120-character limit: {len(new_title)} characters")
    if errs:
        raise WriteError("Contract violation — nothing was renamed", errs)
    dst = path.parent / f"{new_title}.md"
    if placement.is_hub(dst) or portable_name_key(new_title) == portable_name_key(path.parent.name):
        raise WriteError(
            f"Cannot give the node the same name as its cluster folder: {new_title} — that name is reserved "
            "for the hub")
    pkey = portable_name_key(new_title)
    for stem in idx.names:
        if stem == new_title or portable_name_key(stem) == pkey:
            if any(not graph.same_file(p, path) for p in idx.candidates(stem)):
                raise WriteError(
                    f"Name already in use or portability key collision: {stem} — nothing was renamed. Names "
                    "that differ only in case or Unicode normalization also collide on NTFS and APFS")
    clash = _other_dir_collision(path.parent, new_title, path.name)
    if clash is not None or (dst.exists() and not graph.same_file(path, dst)):
        raise WriteError(f"Name already in use in this cluster: {clash or dst.name} — nothing was renamed")
    case_only = pkey == portable_name_key(path.stem)
    return dst, case_only


def _rewrite_text_rules(text: str, vault: Vault, rules: list[tuple]) -> tuple[str, bool]:
    cur, changed = text, False
    for old_stem, old_real, old_rel, new_target, path_only in rules:
        cur, hit = nodefile.rewrite_wikilinks(
            cur, vault, old_stem, old_real, old_rel, new_target, path_only=path_only)
        changed = changed or hit
    return cur, changed


def _render_multi_backlink(vault: Vault, p: Path, raw_before: bytes, node: contract.Node,
                           rules: list[tuple]) -> tuple[str, bytes | None]:
    cur_bytes, cur_node, changed = raw_before, node, False
    for old_stem, old_real, old_rel, new_target, path_only in rules:
        status, nxt = nodefile.render_backlink_bytes(
            p, cur_bytes, cur_node, vault, old_stem, old_real, old_rel, new_target, path_only=path_only)
        if status == "skip":
            continue
        if status != "ok" or nxt is None:
            return status, None
        cur_bytes = nxt
        cur_node = contract.parse_bytes(p, cur_bytes)
        changed = True
    return ("ok", cur_bytes) if changed else ("skip", None)


def _prepare_target_bytes(vault: Vault, path: Path, dst: Path, n: contract.Node,
                          old_bytes: bytes, old_real: Path, old_rel: str, *,
                          extra_rules: list[tuple] = ()) -> bytes:
    off = contract.body_offset(old_bytes)
    raw_body = old_bytes[off:].decode("utf-8")
    rules = [(path.stem, old_real, old_rel, dst.stem, False), *extra_rules]
    new_raw_body, _ = _rewrite_text_rules(raw_body, vault, rules)
    new_meta = dict(n.meta)
    for o_stem, o_real, o_rel, n_tgt, p_only in rules:
        new_meta, _ = nodefile.rewrite_meta_edges(new_meta, vault, o_stem, o_real, o_rel, n_tgt, path_only=p_only)
    new_meta["updated"] = now_kst()
    data = nodefile.frontmatter(new_meta).encode("utf-8") + new_raw_body.encode("utf-8")
    try:
        parsed = contract.parse_bytes(dst, data)
    except ValueError as e:
        raise WriteError(f"Could not serialize the node for renaming — nothing was renamed: {e}")
    errs = contract.validate(parsed)
    if errs:
        raise WriteError("Contract violation — nothing was renamed", errs)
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
                       new_stem: str, *, path_only: bool = False,
                       extra_rules: list[tuple] = ()) -> tuple[str, dict | None, bool]:
    rules = [(old_stem, old_real, old_rel, new_stem, path_only), *extra_rules]
    try:
        raw_before = p.read_bytes()
    except OSError:
        return "skip", None, False
    try:
        node = contract.parse_bytes(p, raw_before)
    except ValueError:
        _, hit = _rewrite_text_rules(raw_before.decode("utf-8", errors="replace"), vault, rules)
        if hit:
            return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": "parse_error"}, False
        return "skip", None, False
    body_raw = raw_before[contract.body_offset(raw_before):].decode("utf-8")
    ambig = path_only and nodefile.has_plain_stem_ref(node, body_raw, old_stem)
    status, new_bytes = _render_multi_backlink(vault, p, raw_before, node, rules)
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
    direct_hub = (placement.hub_file(old_path.parent)
                  if dup_stem_remaining and not (old_path.parent / old_stem).is_dir() else None)
    planned, unrewritten = [], []
    for p in idx.mentioning([old_stem]):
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
                         new_stem: str, *, path_only: bool = False,
                         extra_rules: list[tuple] = ()) -> tuple[str, dict | None, bool]:
    rules = [(old_stem, old_real, old_rel, new_stem, path_only), *extra_rules]
    try:
        raw_before = p.read_bytes()
    except OSError:
        return "skip", None, False
    try:
        node = contract.parse_bytes(p, raw_before)
    except ValueError:
        _, hit = _rewrite_text_rules(raw_before.decode("utf-8", errors="replace"), vault, rules)
        if hit:
            return "unrewritten", {"name": p.stem, "path": posix_rel(p, vault.root), "reason": "parse_error"}, False
        return "skip", None, False
    ambig = path_only and nodefile.has_plain_stem_ref(
        node, raw_before[contract.body_offset(raw_before):].decode("utf-8"), old_stem)
    status, new_bytes = _render_multi_backlink(vault, p, raw_before, node, rules)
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
                                old_rel: str, new_stem: str, dst: Path, *,
                                extra_rules: list[tuple] = ()) -> tuple[str, dict | None]:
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
        vault, idx, p, old_stem, old_real, old_rel, new_stem,
        path_only=bool(entry.get("path_only")), extra_rules=extra_rules)
    return status, info


def _direct_hub_for_plan(vault: Vault, plan: dict, dst: Path) -> Path | None:
    if not plan.get("dup_stem_remaining"):
        return None
    if plan.get("kind") == "cluster":
        op = resolve_in_root(vault, plan.get("old_parent_path") or "")
        return placement.hub_file(op) if op is not None else None
    old_parent = (resolve_in_root(vault, plan["old_path"]) or dst).parent
    return placement.hub_file(old_parent) if not (old_parent / plan["old_stem"]).is_dir() else None


def _scan_uncovered_backlinks(vault: Vault, idx, plan: dict, dst: Path, already: set[str],
                              rewritten: list[str], unrewritten: list[dict],
                              regions: set[str], mechanical: list[dict]) -> None:
    old_stem, old_rel = plan["old_stem"], plan["old_path"]
    old_real = Path(plan["old_real"])
    dup_rem = bool(plan.get("dup_stem_remaining"))
    direct_hub = _direct_hub_for_plan(vault, plan, dst)
    extra_rules = _rules_from_dicts(plan.get("child_path_rules"))
    dst_regions = set(approvals.containing_regions(vault, dst))
    for p in idx.mentioning([old_stem]):
        rel = posix_rel(p, vault.root)
        if rel in already or graph.same_file(p, dst):
            continue
        if set(approvals.containing_regions(vault, p)) != dst_regions:
            unrewritten.append({"name": p.stem, "path": rel, "reason": "protected_boundary"})
            continue
        path_only = dup_rem and not (direct_hub is not None and graph.same_file(p, direct_hub))
        status, info, ambig = _apply_live_backlink(
            vault, idx, p, old_stem, old_real, old_rel, dst.stem,
            path_only=path_only, extra_rules=extra_rules)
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
    extra_rules = _rules_from_dicts(plan.get("child_path_rules"))
    rewritten: list[str] = []
    unrewritten: list[dict] = list(plan.get("unrewritten_refs") or ())
    regions: set[str] = set()
    mechanical: list[dict] = []
    covered: set[str] = set()
    for entry in plan.get("backlinks") or ():
        covered.add(entry["path"])
        status, info = _reconcile_planned_backlink(
            vault, idx, entry, old_stem, old_real, old_rel, dst.stem, dst, extra_rules=extra_rules)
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


def _rewrite_scope_memories(vault: Vault, dst: Path, plan: dict) -> list[str]:
    """노드·허브 개명 시 `_scope_memory/*.md` 안의 `[[제목]]` 링크도 자동 갱신한다(노드 백링크로 집계하지 않음).
    새 제목이 길어 1,500자를 일시 초과하더라도 노드 개명을 막지 않으며, 다음 `scope_memory` 편집에서 정리된다."""
    sdir = scope_memory.sm_dir(vault)
    if not sdir.is_dir():
        return []
    old_stem, old_rel, old_real = plan["old_stem"], plan["old_path"], Path(plan["old_real"])
    dup_rem = bool(plan.get("dup_stem_remaining"))
    dst_kind = placement.space_of(vault, dst)
    own_scope = dst_kind[1] if dst_kind[0] == "scope" and len(dst_kind) > 1 else None
    child_rules = _rules_from_dicts(plan.get("child_path_rules"))
    updated: list[str] = []
    for sm_p in sorted(sdir.glob("*.md")):
        try:
            raw_text = sm_p.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        path_only = dup_rem and sm_p.stem != own_scope
        rules = [(old_stem, old_real, old_rel, dst.stem, path_only), *child_rules]
        new_text, hit = _rewrite_text_rules(raw_text, vault, rules)
        if not hit:
            continue
        canon = scope_memory.canon(new_text)
        nodefile.write_file(sm_p, (canon + "\n").encode("utf-8") if canon else b"")
        updated.append(sm_p.stem)
    return updated


def _finish_rename_plan(vault: Vault, idx, plan: dict, *, seen: dict | None = None,
                        resuming: bool = False) -> dict:
    old_stem, old_rel, old_real = plan["old_stem"], plan["old_path"], Path(plan["old_real"])
    dst = nodefile.exact_rel_exists(vault, plan["new_path"]) or resolve_in_root(vault, plan["new_path"])
    assert dst is not None
    rewritten_refs, unrewritten_refs, affected_regions, mechanical = _apply_planned_backlinks(
        vault, idx, plan, dst, resuming=resuming)
    rewritten_sm = _rewrite_scope_memories(vault, dst, plan)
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
    extra_moved = {k: (v[0], v[1]) for k, v in (plan.get("moved_children") or {}).items()
                   if isinstance(v, (list, tuple)) and len(v) == 2}
    all_rules = [(old_stem, old_real, old_rel, dst.stem, False), *_rules_from_dicts(plan.get("child_path_rules"))]
    distillation_store.carry_rename(
        vault, plan["node_id"], dst.stem, posix_rel(dst, vault.root), mechanical,
        lambda s: _rewrite_text_rules(s, vault, all_rules),
        extra_moved=extra_moved or None)
    out: dict = {"renamed_from": old_stem, "rewritten_refs": sorted(set(rewritten_refs))}
    if rewritten_sm:
        out["rewritten_scope_memories"] = sorted(set(rewritten_sm))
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
            "Rename recovery conflict — the temporary file does not match the contents recorded in the "
            "journal. Nothing was overwritten (journal and files preserved)",
            [f"Temporary file: {tmp_p.name} (current={tmp_h})"])
    if os.path.lexists(dst_path):
        if dst_exact is not None and _file_node_id(dst_exact) == nid and sha256_file(dst_exact) == new_h:
            tmp_p.unlink(missing_ok=True)
            return "rebuilt"
        raise WriteError(
            "Rename recovery conflict — an unexpected file at the destination was left intact (journal and "
            "files preserved)",
            [f"Destination: {dst_path.name}", f"Temporary file: {tmp_p.name}"])
    new_text = target_info.get("new_text")
    if new_text and tmp_h != new_h:
        nodefile.write_file(tmp_p, new_text.encode("utf-8"))
    os.replace(tmp_p, dst_path)
    return "rebuilt"


def _reconcile_dup_old(old_p: Path, dst_p: Path, target_info: dict) -> str:
    old_h, new_h = target_info.get("old_hash"), target_info.get("new_hash")
    if sha256_file(old_p) != old_h or sha256_file(dst_p) != new_h:
        raise WriteError(
            "Rename recovery conflict — the old or new file has changed since the interruption and no "
            "longer matches the journal. Nothing was deleted (journal and files preserved)",
            [f"Old file: {old_p.name}", f"New file: {dst_p.name}"])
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
            raise WriteError("Rename recovery conflict — the temporary file's node ID differs from the one "
                             "in the journal, or the destination path cannot be resolved (journal and files "
                             "preserved)")
        return _reconcile_case_tmp(tmp_exact, dst_path, dst_exact, nid, target_info)
    has_old, has_dst = _file_node_id(old_exact) == nid, _file_node_id(dst_exact) == nid
    if not plan.get("case_only") and has_old and has_dst and old_exact is not None and dst_exact is not None:
        if not graph.same_file(old_exact, dst_exact):
            return _reconcile_dup_old(old_exact, dst_exact, target_info)
    return "ready" if has_dst else "not_started"


def _finish_cluster_hub_swap(vault: Vault, old_exact: Path, dst_path: Path,
                             plan: dict, target_info: dict) -> str:
    old_h, new_text = target_info.get("old_hash"), target_info.get("new_text")
    if not new_text or not old_h:
        raise WriteError("Cluster rename recovery conflict — the journal is missing the original hub's hash "
                         "or the new body text (journal and files preserved)")
    cur_h = sha256_file(old_exact)
    if cur_h != old_h:
        raise WriteError(
            "Cluster rename recovery conflict — the old hub changed after the interruption, so it was not "
            "overwritten (journal and files preserved)",
            [f"Old hub: {old_exact.name} (current={cur_h})"])
    case_only = bool(plan.get("case_only"))
    if os.path.lexists(dst_path) and not (case_only and graph.same_file(old_exact, dst_path)):
        raise WriteError(
            "Cluster rename recovery conflict — an unexpected file at the destination was left intact "
            "(journal and files preserved)",
            [f"Destination: {dst_path.name}", f"Old hub: {old_exact.name}"])
    tmp_rel = plan.get("tmp_path") or ""
    tmp_p = nodefile.exact_rel_path(vault, tmp_rel) if tmp_rel else None
    if case_only and tmp_p is not None and os.path.lexists(tmp_p):
        raise WriteError(
            "Cluster rename recovery conflict — an unexpected file at the temporary file path was left "
            "intact (journal and files preserved)",
            [f"Temporary file: {tmp_p.name}"])
    _swap_target_file(old_exact, dst_path, new_text.encode("utf-8"), case_only, tmp=tmp_p)
    return "rebuilt"


def _reconcile_cluster_case_tmp(vault: Vault, plan: dict, dst_path: Path | None,
                                dst_exact: Path | None) -> str | None:
    tmp_rel = plan.get("tmp_path") or ""
    if not (plan.get("case_only") and tmp_rel):
        return None
    tmp_exact = nodefile.exact_rel_exists(vault, tmp_rel)
    if tmp_exact is None:
        return None
    nid = plan.get("node_id", "")
    if _file_node_id(tmp_exact) != nid or dst_path is None:
        raise WriteError("Cluster rename recovery conflict — the temporary hub's node ID differs from the "
                         "one in the journal, or the destination path cannot be resolved (journal and files "
                         "preserved)")
    return _reconcile_case_tmp(tmp_exact, dst_path, dst_exact, nid, plan.get("target") or {})


def _reconcile_cluster_hub_in_target(vault: Vault, plan: dict) -> str:
    nid = plan.get("node_id", "")
    old_in_t = plan.get("old_hub_in_target_path") or ""
    new_rel = plan.get("new_path", "")
    old_exact = nodefile.exact_rel_exists(vault, old_in_t) if old_in_t else None
    dst_exact = nodefile.exact_rel_exists(vault, new_rel)
    dst_path = nodefile.exact_rel_path(vault, new_rel)
    case_res = _reconcile_cluster_case_tmp(vault, plan, dst_path, dst_exact)
    if case_res is not None:
        return case_res
    has_old, has_dst = _file_node_id(old_exact) == nid, _file_node_id(dst_exact) == nid
    if old_exact is not None and not has_old:
        raise WriteError("Cluster rename recovery conflict — a file with a different identifier exists at "
                         "the old hub path (journal and files preserved)")
    if has_old and has_dst:
        if graph.same_file(old_exact, dst_exact):
            return "ready"
        return _reconcile_dup_old(old_exact, dst_exact, plan.get("target") or {})
    if has_old:
        if dst_path is None:
            raise WriteError("Cluster rename recovery conflict — cannot resolve the destination path "
                             "(journal and files preserved)")
        return _finish_cluster_hub_swap(vault, old_exact, dst_path, plan, plan.get("target") or {})
    if not has_dst and dst_exact is not None:
        raise WriteError("Cluster rename recovery conflict — a file with a different identifier exists at "
                         "the destination (journal and files preserved)")
    return "ready" if has_dst else "not_started"


def _tmp_dir_matches_hub(tmp_dir: Path, plan: dict) -> bool:
    nid = plan.get("node_id", "")
    old_name = Path(plan.get("old_hub_in_target_path") or "").name
    new_name = Path(plan.get("new_path") or "").name
    return any(nm and _file_node_id(tmp_dir / nm) == nid for nm in (old_name, new_name))


def _reconcile_cluster_rename(vault: Vault, plan: dict) -> str:
    target_rel = plan.get("target_dir_path") or ""
    tmp_dir_rel = plan.get("tmp_dir_path") or ""
    target_dir_exact = nodefile.exact_rel_dir_exists(vault, target_rel)
    tmp_dir_exact = nodefile.exact_rel_dir_exists(vault, tmp_dir_rel) if tmp_dir_rel else None
    rebuilt_dir = False
    if plan.get("case_only_dir") and tmp_dir_exact is not None:
        target_dir_path = nodefile.exact_rel_path(vault, target_rel)
        sdir_rel = plan.get("sdir_path") or ""
        sdir_exact = nodefile.exact_rel_dir_exists(vault, sdir_rel) if sdir_rel else None
        if (target_dir_path is None or os.path.lexists(target_dir_path) or sdir_exact is not None
                or not _tmp_dir_matches_hub(tmp_dir_exact, plan)):
            raise WriteError("Cluster rename recovery conflict — recovery stopped because the temporary and "
                             "destination folders do not match the state recorded in the journal (journal "
                             "and files preserved)")
        os.replace(tmp_dir_exact, target_dir_path)
        target_dir_exact = target_dir_path
        rebuilt_dir = True
    if target_dir_exact is None:
        return "not_started"
    hub_state = _reconcile_cluster_hub_in_target(vault, plan)
    return "rebuilt" if (rebuilt_dir or hub_state == "rebuilt") else hub_state


def _cluster_recovery_response(vault: Vault, idx, active: dict, new_p: Path, report: dict,
                               hlinks: list[dict], *, for_cluster: bool, name: str,
                               new_name: str | None, dest_parent: str | None) -> dict | None:
    nid = active.get("node_id", "")
    moving_parent = bool(active.get("moving_parent"))
    dest_p = resolve_in_root(vault, active.get("dest_parent_path") or "")
    want_dest = posix_rel(dest_p, vault.root) if dest_p else None
    same_parent = (dest_parent is None and not moving_parent) or (
        dest_parent is not None and want_dest is not None
        and dest_parent.strip("/") == want_dest)
    same_req = (for_cluster and name in (active.get("old_stem"), nid, active.get("new_stem"))
                and new_name == active.get("new_stem") and same_parent)
    if not same_req:
        return None
    node = contract.parse(new_p)
    return {"ok": True, "resumed": True, "cluster": new_p.stem, "name": new_p.stem, "id": nid,
            "path": active.get("target_dir_path") or posix_rel(new_p.parent, vault.root),
            "moved_from": active.get("sdir_path"), "new_hash": sha256_file(new_p),
            "nodes": active.get("nodes_count", 1), "hub_links": hlinks,
            **report, "dangling": node_checks.dangling_of(vault, new_p, node.meta, node.body, idx)}


def _recover_rename_journal(vault: Vault, idx, old_title: str, new_title: str | None,
                            seen: dict | None, *, for_cluster: bool = False,
                            dest_parent: str | None = None) -> tuple[dict | None, graph.Index]:
    active = _load_rename_journal(vault)
    if not isinstance(active, dict):
        return None, idx
    is_cluster = active.get("kind") == "cluster"
    state = _reconcile_cluster_rename(vault, active) if is_cluster else _reconcile_rename_target(vault, active)
    if state == "not_started":
        _clear_rename_journal(vault)
        return None, idx
    if state == "rebuilt":
        idx = graph.Index(vault)
    new_p = nodefile.exact_rel_exists(vault, active.get("new_path", "")) or resolve_in_root(
        vault, active.get("new_path", ""))
    assert new_p is not None
    if is_cluster:
        report, hlinks = _complete_cluster_rename(vault, idx, active, new_p, seen=seen, resuming=True)
        res = _cluster_recovery_response(
            vault, idx, active, new_p, report, hlinks,
            for_cluster=for_cluster, name=old_title, new_name=new_title, dest_parent=dest_parent)
        return (res, idx) if res is not None else (None, graph.Index(vault))
    report = _finish_rename_plan(vault, idx, active, seen=seen, resuming=True)
    _clear_rename_journal(vault)
    nid = active.get("node_id", "")
    same_req = (not for_cluster
                and nfc(old_title) in (nfc(active["old_stem"]), nid, nfc(active["new_stem"]))
                and new_title == nfc(active["new_stem"]))
    if not same_req:
        return None, graph.Index(vault)
    node = contract.parse(new_p)
    return {"ok": True, "resumed": True, "name": new_p.stem, "id": nid,
            "path": posix_rel(new_p, vault.root), "new_hash": sha256_file(new_p),
            **report, "dangling": node_checks.dangling_of(vault, new_p, node.meta, node.body, idx)}, idx


def rename_node(vault: Vault, old_title: str, new_title: str, *,
                _seen: dict | None = None, _pre_check=None) -> dict:
    """같은 군집 안에서 일반 노드의 제목·파일명을 바꾸고 비통치 역참조를 자동 치환한다(#442).

    - 개명된 당사자 노드의 `updated`는 갱신하되 재검토 후보로 만들지 않는다.
    - 역참조만 치환된 다른 노드의 `updated`는 건드리지 않고, 직전 완료 재검토 기록을 `이어받음` 승계한다.
    - 허브·통치·미완료 증류(당사자·역참조 전체)·보호경계 불일치·이름 충돌은 쓰기 전에 거부한다.
    - 파일 교체·역참조·승계 전체 계획을 저널에 선기록해 어느 단계에서 중단돼도 재시도로 수렴한다."""
    with nodefile.mutation(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        if _pre_check:
            _pre_check(idx, [old_title])
        if isinstance(new_title, str):
            new_title = nfc(new_title)
        resumed, idx = _recover_rename_journal(vault, idx, old_title, new_title, _seen)
        if resumed is not None:
            return resumed
        path, n, dup_stem_remaining = _locate_for_rename(vault, old_title, idx)
        if new_title == nfc(path.stem):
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
