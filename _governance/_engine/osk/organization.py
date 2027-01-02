"""Persistent review of reference roles and the organization of a touched Scope.

Knowledge files themselves retain unresolved work. A version-bound review only
suppresses the exact inspected state; no new model runner or graph store exists.
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import core, contract, graph, node_checks, nodefile, person_review, placement, prose, raw, routing, topology
from .errors import LedgerDamage
from .vault import Vault

REVIEW_CHARS = 4000  # Same bounded range returned by read_node.
REVIEW_UNITS = 3
# 계획 뒤 검토자가 고친 구간은 다른 검토자에게 넘긴다. update_node는 검토자 신원을
# 싣지 않으므로 시간으로 가른다 — 정기 실행은 하루 간격이고 한 세션은 반나절 안이다.
# ponytail: 시간 냉각은 신원의 근사다. 쓰기가 검토자를 싣게 되면 신원으로 가른다.
HANDOFF_SECONDS = 12 * 3600
# 문단 경계가 없는 긴 문단에서 쓸 차선의 경계 — 줄바꿈이나 문장 끝.
_SOFT_BREAK = re.compile(r"\n|[.!?。](?=\s)")


def _units(node) -> list[dict]:
    """Stable paragraph-bounded excerpts; appending does not invalidate earlier pages."""
    # 구간은 긴 노드(organization_advice가 붙는 노드)에서만 만든다. 짧은 본문이 맞는지는 보존할 때의
    # 판단과 재검토가 맡는다 — 모든 본문을 다시 읽게 하면 쓰기마다 대상이 다시 생겨 끝나지 않았다.
    if not (node_checks.size_feedback(node.path, node.body)
            or node_checks.needs_observation_review(node.path, node.body)):
        return []
    body, result, start, occurrences = node.body, [], 0, {}
    breaks = [m.end() for m in re.finditer(r"\n\n+|\n(?=#{1,6} )", body)]
    while start < len(body):
        end = min(start + REVIEW_CHARS, len(body))
        if end < len(body):
            cut = bisect_right(breaks, end)
            if cut and breaks[cut - 1] > start:
                end = breaks[cut - 1]
            else:
                # 창 안에 문단 경계가 없다 — 문장 중간에서 자르지 않도록 마지막 줄바꿈이나
                # 문장 끝에서 자르고, 그것도 없을 때만 REVIEW_CHARS에서 끊는다.
                soft = [m.end() for m in _SOFT_BREAK.finditer(body, start, end)]
                if soft and soft[-1] > start:
                    end = soft[-1]
        text = body[start:end]
        if text.strip():
            # The summary belongs to the first range. Updating it must not
            # invalidate every already-reviewed historical section.
            context = str(node.meta.get("summary", "")) + "\0" if not result else ""
            digest = core.sha256_bytes((context + text).encode())
            count = occurrences.get(digest, 0)
            occurrences[digest] = count + 1
            result.append({"unit": f"{node.id}:{digest}:{count}", "id": node.id,
                           "name": node.path.stem, "view": f"{start}:{end}", "chars": len(text)})
        start = end
    return result


def _remaining(current: dict, state: dict) -> list[dict]:
    covered = state.get("coverage", {}).get(current["scope"], {})
    return [u for u in current["units"] if u["unit"] not in covered]


def _state_path(vault: Vault) -> Path:
    # A checkout keeps its review progress even if Git sync is enabled later.
    return vault.root / ".osk" / "organization.json"


def load_state(vault: Vault) -> dict:
    p = _state_path(vault)
    if not p.exists():
        # v7.3.0 kept the queue beside the mutation lock. The next save uses the checkout.
        root = os.path.normcase(str(vault.root.resolve()))
        key = hashlib.sha256(root.encode()).hexdigest()[:16]
        p = core.local_lock_path(f"osk-organization-{key}.json", vault.root)
        if not p.exists():
            return {"version": 1, "plans": {}, "reviews": {}}
    state = json.loads(core.read_shared(p))
    if state.get("version") != 1 or not all(isinstance(state.get(k), dict) for k in ("plans", "reviews")):
        raise ValueError("organization state is damaged; pending")
    return state


class StateWriteError(OSError):
    """The queue file itself failed. Rotating a job would write the same file again."""


def save_state(vault: Vault, state: dict) -> None:
    try:
        nodefile.write_file(_state_path(vault), json.dumps(state, ensure_ascii=False, sort_keys=True).encode())
    except OSError as exc:
        raise StateWriteError(str(exc)) from exc


def _retire_arrived_moves(vault: Vault, state: dict, idx) -> None:
    """Persist arrival, so a later legitimate placement cannot revive old intent."""
    for key, move in list(state.get("moves", {}).items()):
        remaining = []
        for item in move["items"]:
            # The destination is known; an ID lookup would parse the whole vault.
            path = core.resolve_in_root(vault, item["to"])
            if path is None or not path.is_file() or idx.node(path).id != item["id"]:
                remaining.append(item)
        if remaining:
            move["items"] = remaining
        else:
            del state["moves"][key]


def record_move(vault: Vault, plans: list, hub_links: list, idx) -> str:
    """Caller holds mutation lock; record intent before the first filesystem move."""
    items = [{"id": n.id, "name": src.stem, "from": core.posix_rel(src, vault.root),
              "to": core.posix_rel(dst, vault.root), "hash": core.sha256_file(src)}
             for src, dst, n in plans]
    key = core.sha256_bytes(json.dumps(items, sort_keys=True).encode())
    state = load_state(vault)
    # Also recover arrival if a previous process stopped before its checkpoint.
    _retire_arrived_moves(vault, state, idx)
    state.setdefault("moves", {})[key] = {"items": items, "hub_links": hub_links}
    save_state(vault, state)
    return key


def pending_moves(vault: Vault, scope: str, idx) -> list:
    result = []
    for key, move in load_state(vault).get("moves", {}).items():
        items = []
        for item in move["items"]:
            if Path(item["from"]).parts[:2] != scope_path(vault, scope).relative_to(vault.root).parts:
                continue
            path = nodefile.live_locate(vault, item["id"], idx)
            current = core.posix_rel(path, vault.root) if path else None
            if current != item["to"]:
                items.append(dict(item, current=current,
                                  intact=bool(path and core.sha256_file(path) == item["hash"])))
        if items:
            result.append({"key": key, "remaining": items, "hub_links": move["hub_links"]})
    return result


def checkpoint_moves(vault: Vault, idx) -> None:
    # ponytail: rewrite the small journal per arrival; batch/append progress if large moves make this costly.
    state = load_state(vault)
    _retire_arrived_moves(vault, state, idx)
    save_state(vault, state)


@contextmanager
def forget_node(vault: Vault, node_id: str):
    """Caller holds the mutation lock and deletes the node inside this block. A deleted node is not a lost one
    (`_lost`). A failed deletion restores the plans, so a later accidental loss is still noticed."""
    state = load_state(vault)
    plans = {key: {**plan, "nodes": [n for n in plan["nodes"] if n["id"] != node_id]}
             for key, plan in state["plans"].items()}
    save_state(vault, {**state, "plans": plans})
    try:
        yield
    except Exception:
        save_state(vault, state)
        raise


def _index(vault: Vault):
    idx = graph.Index(vault)
    idx.require_review_inventory("organization")
    return idx


def scope_path(vault: Vault, scope: str) -> Path:
    if isinstance(scope, str) and scope.startswith(vault.person + "/"):
        folder = person_review.law_path(vault).parent
        if scope != f"{vault.person}/{folder.name}" or not person_review.active_profile(vault):
            raise ValueError("Person organization requires the active profile statute")
        return folder
    if not isinstance(scope, str) or not scope or "\\" in scope:
        raise ValueError("scope must name one existing Scope or Domain cluster")
    parts = scope.split("/") if scope.startswith((vault.domain + '/')) else [vault.scope, scope]
    if len(parts) != 2 or not parts[1] or "/" in parts[1] or parts[1] in {".", "..", "Workbench"}:
        raise ValueError("organization requires an existing top-level Scope or Domain cluster")
    p = core.resolve_in_root(vault, Path(*parts))
    if p is None or not p.is_dir():
        raise ValueError("organization requires an existing Scope or Domain cluster")
    return p


def snapshot(vault: Vault, scope: str, idx=None) -> dict:
    """Read bytes once per node; do not combine cached bodies with current hashes."""
    base = scope_path(vault, scope)
    idx = _index(vault) if idx is None else idx
    records = raw.Records(vault)     # 근거 절 좌표의 기록 색인 — 노드마다 다시 짓지 않는다
    nodes, parsed, references, units = [], {}, [], []
    for name, (path, kind) in sorted(idx.nodes.items()):
        if not path.is_relative_to(base):
            continue
        data = path.read_bytes()
        node = contract.parse_bytes(path, data, allow_plain=True)
        parsed[path] = node
        digest = core.sha256_bytes(data)
        # read_node(view=...)가 이 바이트에서 돌려줄 view_hash다. unit 속 sha256은 구간
        # 내용 키라 view_hash와 같을 수 없다 — 작업자가 그것과 비교해 결정을 버렸다(10-04).
        # Units and reference decisions are keyed by ID. Keep every path for hub wiring below.
        if node.id:
            references.extend(topology.reference_review(vault, node, idx, records=records))
            units.extend({**u, "expect_view_hash": "view:" + digest} for u in _units(node))
        nodes.append({"id": node.id, "name": name, "path": core.posix_rel(path, vault.root),
                      "hash": digest, "summary": str(node.meta.get("summary", "")),
                      "hub": placement.is_hub(path), "has_body": bool(prose.norm_body(node.body)),
                      "body_chars": len(node.body), **node_checks.size_feedback(path, node.body), **node_checks.observation_signals(vault, path, node.body, records)})
    links = {p: set(nodefile.linked_paths(idx, node)) for p, node in parsed.items() if placement.is_hub(p)}
    clusters, issues = [], []
    directories = {d for p in parsed for d in p.parents if d.is_relative_to(base)}
    for directory in sorted(directories):
        hub = directory / (directory.name + ".md")
        local = {p for p in parsed if p.parent == directory and p != hub}
        children = {p for p in parsed if placement.is_hub(p) and p.parent.parent == directory}
        wanted = local | children
        linked = links.get(hub, set())
        missing = sorted(p.stem for p in wanted - linked)
        bypass = sorted(p.stem for p in linked if p in parsed and p != hub and p not in wanted)
        item = {"path": core.posix_rel(directory, vault.root),
                "hub": hub.stem if hub in parsed else None,
                "local_nodes": len(local), "child_hubs": sorted(p.stem for p in children),
                "missing_links": missing, "branch_bypass": bypass}
        clusters.append(item)
        if hub not in parsed or missing or bypass:
            issues.append(item)
    version = core.sha256_bytes(json.dumps(
        sorted((n["id"], n["path"], n["hash"]) for n in nodes), separators=(",", ":")).encode())
    prefix = person_review.ORGANIZATION if base.parent.name == vault.person else "organization:"
    return {"scope": scope, "key": prefix + version, "snapshot": version,
            "nodes": nodes, "units": units, "clusters": clusters, "issues": issues, "references": references,
            "pending_moves": pending_moves(vault, scope, idx)}


def hub_tree(vault: Vault, base: Path, idx=None) -> str:
    """그 scope의 허브 트리(Mechanism §9-4 3항) — 허브가 있는 군집마다 군집 경로·직속 노드 수·
    허브 요약을 한 줄로 싣고, 들여쓰기로 상하를 보인다. 노드는 수만 센다. 허브 없는 폴더는
    군집이 아니므로(자리가 될 수 없다) 싣지 않는다."""
    idx = _index(vault) if idx is None else idx
    members: dict[Path, list[Path]] = {}
    for _name, (path, _kind) in idx.nodes.items():
        if path.is_relative_to(base):
            members.setdefault(path.parent, []).append(path)
    lines = []
    for d in sorted(members, key=lambda p: p.relative_to(base).parts):
        # 허브 판정은 placement.is_hub 그대로다 — 확장자의 대소문자를 가리지 않는다(Mechanism §1 4항)
        hub = next((p for p in members[d] if placement.is_hub(p)), None)
        if hub is None:
            continue
        try:
            summary = str(idx.node(hub).meta.get("summary", ""))
        except (OSError, ValueError):
            summary = ""
        lines.append("  " * len(d.relative_to(base).parts)
                     + f"- {core.posix_rel(d, vault.root)} · direct node count: {len(members[d]) - 1} — {summary}")
    shown, size = [], 0
    for line in lines:
        # ponytail: 실측 최대 허브 9개·852자다. 넘치면 깊은 순서를 따라 자르고 남은 수만 알린다.
        if size + len(line) > HUB_TREE_CAP:
            shown.append(f"… {len(lines) - len(shown)} more hubs")
            break
        shown.append(line)
        size += len(line) + 1
    return "\n".join(shown)


MOC_BUDGET = 1200


def _scan_members(vault: Vault, root: Path, idx=None) -> dict[Path, list[tuple[Path, contract.Node]]]:
    """`root` 아래 판독에 성공한 노드만 디렉터리별로 모은다. `idx`가 없으면 이 구획만 훑되
    `contract.parse`로 파손·비노드 Markdown을 걸러 `idx.nodes`와 같은 집합을 낸다(#437)."""
    if not root.is_dir():
        return {}
    members: dict[Path, list[tuple[Path, contract.Node]]] = {}
    if idx is not None:
        for _name, (path, _kind) in idx.nodes.items():
            if path.is_relative_to(root):
                try:
                    members.setdefault(path.parent, []).append((path, idx.node(path)))
                except (OSError, ValueError):
                    continue
        return members
    rel = root.relative_to(vault.root).parts
    for e, parts in placement.scan(root, rel):
        if not placement.is_md(e.name):
            continue
        p = Path(e.path)
        kind = placement.space_of(vault, p) if placement.is_reparse(e) else placement.space_of_parts(vault, parts)
        if placement.is_node_home(kind):
            try:
                members.setdefault(p.parent, []).append((p, contract.parse(p)))
            except (OSError, ValueError):
                continue
    return members


def _hub_entries(vault: Vault, base: Path, idx=None, *, top_only: bool = False) -> list[dict]:
    """`base` 아래 정상 허브 디렉터리마다 직속 일반 노드 목록·하위 허브 수·요약을 모은다."""
    members = _scan_members(vault, base, idx)
    hub_of = {}
    for d, files in members.items():
        hub = next(((p, n) for p, n in files if placement.is_hub(p)), None)
        if hub is not None:
            hub_of[d] = hub
    entries = []
    for d in sorted(hub_of, key=lambda p: p.relative_to(base).parts):
        depth = len(d.relative_to(base).parts)
        if top_only and depth != 1:
            continue
        hub, hnode = hub_of[d]
        ordinary = sorted(p.stem for p, _n in members[d] if p != hub)
        subhubs = sum(1 for sub in hub_of if sub != d and sub.parent == d)
        summary = " ".join(str(hnode.meta.get("summary", "")).split())
        entries.append({"depth": depth, "name": hub.stem, "nodes": ordinary,
                        "subhubs": subhubs, "summary": summary})
    return entries


def _format_hub_line(entry: dict, *, indent: int = 0) -> str:
    n, m = len(entry["nodes"]), entry["subhubs"]
    counts = f"{n} {'node' if n == 1 else 'nodes'}"
    if m:
        counts += f", {m} {'subhub' if m == 1 else 'subhubs'}"
    head = f"{'  ' * indent}[hub · {counts}] \"{entry['name']}\""
    return f"{head} — {entry['summary']}" if entry["summary"] else head


def _render_moc_section(entries: list[dict], *, expand: bool, base_depth: int = 0) -> list[str]:
    lines = []
    for e in entries:
        indent = max(0, e["depth"] - base_depth)
        lines.append(_format_hub_line(e, indent=indent))
        if expand:
            pad = "  " * (indent + 1)
            lines.extend(f"{pad}- {title}" for title in e["nodes"])
    return lines


def _join_moc(sections: list[tuple[str, list[str]]]) -> str:
    return "\n".join(line for header, lines in sections if lines for line in (header, *lines))


def _moc_reserve(sections: list[tuple[str, list[str]]], after: int) -> str:
    notes = [f"{hdr} … +{len(ls)} hubs" for hdr, ls in sections[after + 1:] if ls]
    return ("\n" + "\n".join(notes)) if notes else ""


def _cap_moc(sections: list[tuple[str, list[str]]], budget: int) -> str:
    full = _join_moc(sections)
    if len(full) <= budget:
        return full
    out, shown = [], [0] * len(sections)
    for si, (header, lines) in enumerate(sections):
        if not lines:
            continue
        reserve = _moc_reserve(sections, si)
        tail_first = (f"\n… +{len(lines) - 1} hubs" if len(lines) > 1 else "") + reserve
        if len("\n".join([*out, header, lines[0]])) + len(tail_first) > budget:
            break
        out.append(header)
        for line in lines:
            rem = len(lines) - shown[si] - 1
            tail = (f"\n… +{rem} hubs" if rem else "") + reserve
            if len("\n".join([*out, line])) + len(tail) > budget:
                break
            out.append(line)
            shown[si] += 1
        if shown[si] < len(lines):
            out.append(f"… +{len(lines) - shown[si]} hubs")
            break
    for si, (header, lines) in enumerate(sections):
        if lines and shown[si] == 0:
            note = f"{header} … +{len(lines)} hubs"
            if out and len("\n".join([*out, note])) <= budget:
                out.append(note)
    return "\n".join(out) if out else full[:budget]


def scope_moc(vault: Vault, scope: str | None, idx=None, *, budget: int = MOC_BUDGET) -> str:
    """세션 시작용 적응형 지식 지도(MOC) — 주된 Scope 지도 + Domain 최상위 허브(#437).

    행동 유도 문구 없이 순수 상태 지형도만 표시한다. Scope 전체 노드 제목이 `budget` 안에
    들어가면 허브 아래에 전 노드를 펼치고, 넘치면 폴더 편애 없이 순수 허브 트리만 싣는다."""
    scope_entries = []
    if scope:
        try:
            scope_entries = _hub_entries(vault, scope_path(vault, scope), idx)
        except ValueError:
            scope_entries = []
    domain_root = vault.root / vault.domain
    domain_entries = _hub_entries(vault, domain_root, idx, top_only=True) if domain_root.is_dir() else []
    if not scope_entries and not domain_entries:
        return ""
    domain_lines = _render_moc_section(domain_entries, expand=False, base_depth=1)
    if not scope_entries:
        return _cap_moc([(f"[osk map — {vault.domain}]", domain_lines)], budget)
    scope_header = f"[osk map — {vault.scope}/{scope}]"
    domain_sec = (f"[{vault.domain}]", domain_lines)
    expanded = _join_moc([(scope_header, _render_moc_section(scope_entries, expand=True)), domain_sec])
    if len(expanded) <= budget:
        return expanded
    return _cap_moc([(scope_header, _render_moc_section(scope_entries, expand=False)), domain_sec], budget)


def _ref_key(item: dict) -> tuple:
    return item["id"], item["relation"], item["ref"]


def _unresolved(current: dict, intentional: list) -> list:
    accepted = {_ref_key(item) for item in intentional}
    return [item for item in current["references"]
            if not (item["relation"] == "Link" and _ref_key(item) in accepted)]


def _complete(scope: str, state: dict, current: dict, lost: list) -> bool:
    """신호가 없으면 끝났다 — 배선 문제, 옮기다 만 것, 긴 노드의 남은 구간, 미해결 참조, 본문이 빈 노드, 고른 뒤
    사라진 노드(`_lost`). 마지막 검토의 snapshot과 견주지 않는다. 그러면 신호와 무관한 쓰기도 scope를 다시 열었다."""
    intentional = state["reviews"].get(scope, {}).get("intentional", [])
    return not (current["issues"] or current["pending_moves"] or _remaining(current, state)
                or _unresolved(current, intentional) or _bodiless(current) or lost)


def _ids(snapshot: dict) -> set[str]:
    # Older plans may have saved an empty ID for an unregistered file.
    return {n["id"] for n in snapshot["nodes"] if n["id"]}


def _lost(state: dict, current: dict, idx) -> list[str]:
    """고른 계획에 적힌 노드 가운데 저장소 어디에도 없는 것. 다른 scope로 옮겨 간 노드는 살아 있으니 세지 않는다.
    허브의 링크까지 함께 사라진 노드는 배선도 참조도 어긋나지 않아, 여기서 잡지 않으면 아무도 보지 못한다."""
    prior = next((p for p in state["plans"].values() if p["scope"] == current["scope"]), {"nodes": []})
    return sorted(_ids(prior) - _ids(current) - idx.by_id.keys())


def _bodiless(current: dict) -> bool:
    """본문이 빈 지식 노드가 있다. 쓰기 표면은 빈 본문을 받으므로, 실수로 비운 지식을 잡는 자리가 여기뿐이다 —
    구간이 없어 읽을 것도 없으니 신호로 두지 않으면 scope가 끝난 것으로 남는다."""
    return any(n["id"] and not n["hub"] and not n["has_body"] for n in current["nodes"])


def _cooling(state: dict, scope: str) -> set:
    """넘김 중인 구간 — 계획 뒤 검토자가 고친 노드의 구간으로, 아직 냉각 시간 안이다."""
    now = time.time()
    return {unit for unit, at in state.get("handoff", {}).get(scope, {}).items()
            if isinstance(at, (int, float)) and now - at < HANDOFF_SECONDS}


def review_scopes(vault: Vault, idx, state: dict) -> set[str]:
    names = {k[1] if k[0] == "scope" else f"{vault.domain}/{k[1]}"
             for _, k in idx.nodes.values() if k[0] in {"scope", "domain"}}
    names.update(p["scope"] for p in state["plans"].values())
    # A plan can outlive the profile it was issued for.
    names.difference_update(f"{vault.person}/{name}" for name in person_review.PROFILES)
    if person_review.active_profile(vault):
        names.add(f"{vault.person}/{person_review.law_path(vault).parent.name}")
    return names


def _applying_structure(state, current):
    """Do not repair a temporary gap between a listing edit and its corresponding move."""
    pending = state.get("pending_structure", {})
    applying = {job["cluster_id"] for job in state.get("review_queue", [])
                if "edits" in pending.get(job["key"], {})}
    return bool(applying) and any(n["id"] in applying for n in current["nodes"])


def pending(vault: Vault, scopes=None, limit: int = 3, *, idx=None, record: bool = False) -> list[dict]:
    """Caller holds the vault lock. Pending references survive missing local state."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
        raise ValueError("organization limit must be 1..20")
    idx = _index(vault) if idx is None else idx
    state, jobs = load_state(vault), []
    available = review_scopes(vault, idx, state)
    scopes = sorted(available if scopes is None else available.intersection(scopes))
    attempts = {p["scope"]: p.get("last_attempt", "") for p in state["plans"].values()}
    scopes.sort(key=lambda name: (attempts.get(name, ""), name))
    # ponytail: Scope inventories are read on maintenance, never on every write.
    # Use persisted change hints only if this bounded readout becomes costly.
    for scope in scopes:
        prior = next((p for p in state["plans"].values() if p["scope"] == scope), None)
        reviewed = state["reviews"].get(scope, {})
        unfinished = prior and not (reviewed.get("key") == prior["key"] and reviewed.get("outcome") == "complete")
        current = snapshot(vault, scope, idx)
        if _applying_structure(state, current):
            continue
        missing_ids = sorted(_ids(prior) - _ids(current)) if prior else []
        if missing_ids:
            current["missing_ids"] = missing_ids
        if _complete(scope, state, current, _lost(state, current, idx)):
            continue
        remaining = _remaining(current, state)
        sizes = {n["id"]: n["body_chars"] for n in current["nodes"]}
        remaining.sort(key=lambda u: -sizes[u["id"]])
        cooling = _cooling(state, scope)
        offered = [u for u in remaining if u["unit"] not in cooling]
        if (remaining and not offered and not current["issues"] and not current["references"]
                and not current["pending_moves"]):
            continue  # 남은 구간이 모두 넘김 중이다 — 고친 검토자가 아닌 다음 검토자의 몫
        current["review_units"] = offered[:REVIEW_UNITS]
        current["coverage"] = {"remaining": len(remaining), "total": len(current.pop("units"))}
        if len(offered) < len(remaining):
            current["coverage"]["handoff"] = len(remaining) - len(offered)
        current["reason"] = "wiring, references, moves, empty or vanished nodes, or long-node ranges need review"
        current["review_command"] = "python -m osk.cli organization review (UTF-8 JSON stdin)"
        if unfinished or missing_ids:
            current["key"] = prior["key"]
        if reviewed.get("outcome") == "deferred":
            current["previous_deferral"] = {
                k: reviewed[k] for k in ("key", "reason", "after", "at")}
            current["previous_deferral"]["snapshot_changed"] = reviewed["after"] != current["snapshot"]
        current["hub_tree"] = hub_tree(vault, scope_path(vault, scope), idx)
        jobs.append(current)
        if len(jobs) == limit:
            break
    if record:
        record_attempts(vault, jobs)
    return jobs


def record_attempts(vault: Vault, jobs: list[dict]) -> None:
    """Caller holds the vault lock; register only the jobs actually selected."""
    if not jobs:
        return
    state = load_state(vault)
    for current in jobs:
        scope, key = current["scope"], current["key"]
        # The selected key retains the original unfinished snapshot across edits.
        state["plans"] = {k: p for k, p in state["plans"].items() if p["scope"] != scope or k == key}
        state["plans"].setdefault(key, dict(current))
        # Preserve every identity selected during an unfinished review, including
        # destinations created by an earlier batch of the same review.
        state["plans"][key]["nodes"] = list({n["id"]: n for n in
            state["plans"][key]["nodes"] + current["nodes"] if n["id"]}.values())
        state["plans"][key]["review_units"] = current["review_units"]
        state["plans"][key]["last_attempt"] = core.now_kst()
    save_state(vault, state)


def plan(vault: Vault, scope: str, *, record: bool = True) -> dict:
    with core.mutation_lock(vault):
        scope_path(vault, scope)
        jobs = pending(vault, [scope], limit=1, record=record)
        if jobs:
            return jobs[0]
        # 남은 구간이 모두 넘김 중이라 고르지 않은 것은 완료가 아니다 — 다음 검토자의 차례다
        state = load_state(vault)
        current = snapshot(vault, scope)
        if _applying_structure(state, current):
            return {"scope": scope, "status": "pending", "reason": "Finish the interrupted hub move before repair"}
        waiting = [u for u in _remaining(current, state) if u["unit"] in _cooling(state, scope)]
        if waiting:
            return {"scope": scope, "status": "handoff", "handoff": len(waiting),
                    "reason": "remaining ranges were corrected by their last reviewer; "
                              "another reviewer takes them after the cooling period"}
        return {"scope": scope, "status": "complete"}


def review(vault: Vault, key: str, scope: str, outcome: str, reason: str, after: str = "",
           intentional: list | None = None, checked: list | None = None,
           bindings: list | None = None) -> dict:
    """Check saved state, not a claim that a plan was executed. `bindings`는 결속 검토의 판정
    목록이다(`apply_binding_decisions`) — 군집 검토와 함께 한 묶음으로 낸다."""
    if outcome not in {"complete", "deferred"} or not isinstance(reason, str) or not reason.strip():
        raise ValueError("organization outcome and concrete reason required")
    intentional = [] if intentional is None else intentional
    checked = [] if checked is None else checked
    if (not isinstance(checked, list) or len(checked) > REVIEW_UNITS or any(
            not isinstance(i, dict) or set(i) != {"unit", "reason"} or
            not all(isinstance(v, str) and v.strip() for v in i.values()) for i in checked)
            or len({i["unit"] for i in checked}) != len(checked)):
        raise ValueError("checked must contain at most three distinct units and their claim/conditions assessment")
    if not isinstance(intentional, list) or any(
            not isinstance(i, dict) or set(i) != {"id", "relation", "ref", "reason"} or
            i["relation"] != "Link" or not all(isinstance(v, str) and v.strip() for v in i.values())
            for i in intentional):
        raise ValueError("only individual exploratory/source Links may have an explicit retention reason")
    with core.mutation_lock(vault):
        state = load_state(vault)
        selected = state["plans"].get(key)
        if not selected or selected["scope"] != scope:
            raise ValueError("organization review has no selected scope snapshot")
        current = snapshot(vault, scope)
        allowed = {u["unit"] for u in selected.get("review_units", [])}
        live = {u["unit"] for u in current["units"]}
        skipped = [i["unit"] for i in checked if i["unit"] not in allowed & live]
        if skipped and outcome == "complete":
            raise ValueError("unselected or changed review unit; inspect a fresh plan")
        # 구간 키가 본문을 묶으므로, 바뀌지 않은 구간의 판단은 그 뒤 scope가 바뀌어도(이
        # 검토자의 쓰기 포함) 보류 진척으로 남긴다. 바뀌었거나 고르지 않은 구간은 기록하지
        # 않고 돌려준다. 완료만 판독한 snapshot과 모든 구간을 요구한다(아래).
        checked = [i for i in checked if i["unit"] not in skipped]
        coverage = state.setdefault("coverage", {}).setdefault(scope, {})
        for item in checked:
            coverage[item["unit"]] = {"reason": item["reason"].strip(), "at": core.now_kst()}
        state["coverage"][scope] = {k: v for k, v in coverage.items() if k in live}
        if outcome == "complete":
            if after != current["snapshot"]:
                raise ValueError("organization changed after inspection; pending")
            if not _ids(selected) <= _ids(current):
                raise ValueError("selected knowledge disappeared or crossed Scope; pending")
            if _bodiless(current):
                raise ValueError("knowledge body is empty; pending")
            available = {_ref_key(i) for i in current["references"]}
            if any(_ref_key(i) not in available for i in intentional):
                raise ValueError("intentional Link is not a current review item")
            if current["issues"] or current["pending_moves"] or _unresolved(current, intentional):
                raise ValueError("reference or local hub wiring remains unfinished")
            if _remaining(current, state):
                raise ValueError("unreviewed content remains; checkpoint checked units as deferred")
        row = {"key": key, "scope": scope, "outcome": outcome, "reason": reason.strip(),
               "after": current["snapshot"], "intentional": intentional, "checked": checked,
               "remaining_units": len(_remaining(current, state)), "at": core.now_kst()}
        if skipped:
            row["skipped"] = skipped
        state["reviews"][scope] = row
        if outcome == "complete":
            state["moves"] = {k: m for k, m in state.get("moves", {}).items()
                              if any(Path(i["from"]).parts[:2] != scope_path(vault, scope).relative_to(vault.root).parts
                                     for i in m["items"])}
        # 계획 뒤 바뀌거나 새로 생긴 노드는 이 검토자가 고친 것이다 — 그 구간은 자기
        # 정정을 스스로 검토하지 않도록 냉각 시간 동안 다른 검토자에게 넘긴다(넘김).
        planned = {n["id"]: n["hash"] for n in selected["nodes"]}
        edited = {n["id"] for n in current["nodes"] if planned.get(n["id"]) != n["hash"]}
        covered = state["coverage"][scope]
        handoff = {u: at for u, at in state.get("handoff", {}).get(scope, {}).items()
                   if u in live and u not in covered}
        now = time.time()
        for u in current["units"]:
            if u["id"] in edited and u["unit"] not in covered:
                handoff.setdefault(u["unit"], now)
        state.setdefault("handoff", {})[scope] = handoff
        if bindings:
            # 결속 기록은 검토 저장 **앞에** — 대장 쓰기가 실패하면 검토도 남지 않는다(#191 리뷰)
            row["bindings"] = apply_binding_decisions(vault, bindings, state)
        save_state(vault, state)
        return row


def status(vault: Vault, job: dict, idx=None) -> dict:
    # 이 key의 검토 행을 요구한다 — 그래야 작업자가 쓰기로 신호를 다 없앤 실행에서도 결과 묶음(결속 판정
    # 포함)이 적용된다(`growth_reviews.needs_review`). 다른 경로로 신호가 사라진 작업은 그 실행에서만
    # pending이고, 신호가 없으니 `pending()`이 다시 고르지 않는다.
    idx = _index(vault) if idx is None else idx
    current = snapshot(vault, job["scope"], idx)
    state = load_state(vault)
    row = state["reviews"].get(job["scope"], {})
    good = row.get("key") == job["key"] and _complete(job["scope"], state, current, _lost(state, current, idx))
    remaining = {u["unit"] for u in _remaining(current, state)}
    # 구간의 키는 본문을 묶는다 — 맡긴 구간이 남은 것에 없으면 확인했거나 고친 것이다. 지금 상태를 본 검토가
    # 기록됐을 때만 센다: 고치기만 하고 결과를 내지 않으면 고친 구간이 다음 검토자에게 넘어가지 않는다.
    # 미완료 작업은 key를 이어 쓰므로 key만으로는 앞 실행의 기록과 가리지 못한다.
    recorded = row.get("key") == job["key"] and row.get("after") == current["snapshot"]
    settled = [u for u in job["review_units"] if recorded and u["unit"] not in remaining]
    return {"key": job["key"], "scope": job["scope"],
            "status": "complete" if good else "pending", "snapshot": current["snapshot"],
            "remaining_units": len(remaining), "settled_units": len(settled)}


def readout(jobs: list[dict]) -> list[dict]:
    """The full identity inventory stays in the manifest, not in every prompt."""
    result = []
    for job in jobs:
        selected = {u["id"] for u in job.get("review_units", [])}
        nodes = [n for n in job["nodes"] if n["id"] in selected or n["hub"]]
        result.append({**job, "nodes": nodes, "other_nodes": len(job["nodes"]) - len(nodes)})
    return result


def guidance(*, cli: bool = True) -> str:
    """The whole rule text — growth prompts (`cli=False`) and `plan` (`cli=True`) carry it; hooks carry `HOOK_GUIDANCE`."""
    return ("Saving content and completing the reference and organization review are separate steps. First "
            "inspect the summaries, sizes, and reference lists for the selected clusters below. Review only "
            "the segments in review_units (up to 3 segments of at most 4000 characters each). Read each "
            "with read_node(name=id, view=view). If the returned view_hash differs from the segment's "
            "expect_view_hash, verify the range in a new plan before reading it again. The sha256 in unit "
            "identifies the segment's content. Do not compare it with view_hash. The segments cover parts "
            "of long nodes (organization_advice). You are not reviewing the entire cluster. If a condition "
            "or source falls outside the segment, retrieve only the segment containing the evidence you "
            "need. Start with the questions and evidence requested in the previous deferred entry. If you "
            "cannot reach a decision within budget, leave that segment out of checked and put the sections "
            "and questions you still need in deferred. Avoid repeatedly reading long bodies in full. If "
            "previous_deferral.snapshot_changed is true, check the current content of the target ID before "
            "deciding. The earlier judgment no longer counts toward completion. "
            + node_checks.CLAIM_GUIDANCE +
            "Use hub_tree for navigation. Leave structural decisions to the assigned cluster reviewer. "
            "If organization_advice is present, check for a buildup of run logs and for "
            "content duplicated in the hub body. If observation_advice flags obs_dense, obs_unmerged or "
            "umbrella_bloat, split independent claims. The ledger keeps the history. In # Observations "
            "combine rounds only within a record, e.g. ``- YYYY-MM-DD · `42cf0fc0#2,5–7` — finding``. Keep the hub "
            "useful for navigating the current structure. Avoid turning it into a step-by-step report. "
            "Preserve conclusions, the conditions under which they apply, and their sources. Revise "
            "existing conclusions in place without appending a progress log each time. Cite the "
            "repository's documentation for instructions on running its code. If you cannot resolve "
            "something within budget, leave it intact and pending. Put the next node ID, section, and "
            "question in deferred. Move nodes as needed within the same top-level cluster and report the "
            "changes. Respect protected regions, and top-level boundaries. Store lasting conclusions in "
            "nodes. Treat transcripts and repository documents as source material. Never promote raw "
            "Markdown to a knowledge node or hub. Cite external repository documents by verified URL and "
            "raw material in the vault by root-relative path and exact round. Use actual evidence to repair "
            "unresolved PE entries. You may keep a Link that represents an exploratory question if you give "
            "a reason for that specific Link. When editing a hub, use summary (up "
            "to 80 characters) to show how the child topics relate. Avoid generic phrases such as 'subcluster' "
            "or 'cluster overview'. If interrupted, first locate the same node by ID, then resume the "
            "remaining work. A job with missing_ids cannot be marked complete. Submit the segments you "
            "assessed as deferred. "
            + ("Before marking a job complete, run organization plan --scope <scope> --preview to read the "
               "latest snapshot. " if cli else "")
            + ("For each reviewed segment, record its claim, the conditions under which it applies, and "
               "the reason for splitting or keeping it in checked=[{unit,reason}]. Each checked entry is "
               "bound to the current text of its selected segment. At review time, segments of nodes "
               "created or edited since the plan are handed off to another reviewer and excluded from "
               "plans for 12 hours (coverage.handoff). This lets another reviewer check your corrections. "
               "If coverage.remaining exceeds the number of checked entries in this review, save your "
               "partial progress as deferred. List exploratory question Links to keep in "
               "intentional=[{id,relation:Link,ref,reason}]. ")
            + ("Send the originally selected key, the latest after=snapshot, scope, "
               "outcome=complete|deferred, reason, checked, and intentional to organization review as JSON "
               "on stdin. "
               if cli else "")
            + ("If no tidying is needed, record why the current structure fits. If work remains, leave the "
               "review deferred."))


def prompt(vault: Vault, jobs: list[dict], *, inventory: bool = True) -> str:
    if not jobs:
        return ""
    head = "\n[osk reference and organization review]\n" + guidance(cli=inventory) + "\n"
    if inventory:
        return (head + "Execution command prefix: " + core.cli_command(vault, "organization") + "\n"
                + json.dumps(readout(jobs), ensure_ascii=False))
    return head + "The list is in organization_jobs below.\n"


# 훅에 싣는 몫 — 착수와 완료의 조건, 판정이 결속되는 값. 나머지 규칙과 군집·노드 목록은
# 작업 직전에 `plan`이 준다(2026-09-27 독립 검토: 규칙은 문서가 아니라 쓰는 순간에).
HOOK_GUIDANCE = (
    "Saving content and completing the reference and organization review are separate steps. Review only "
    "the segments listed in review_units below. They cover parts of long nodes, not whole clusters. Read "
    "them with `read_node(name=id, view=view)` and determine whether their claims and conditions of "
    "applicability are still valid. If the returned view_hash differs from the segment's expect_view_hash, "
    "the body has changed since selection. Check the segment's bounds in a fresh plan before reading it "
    "again. The unit's sha256 identifies the segment content and is not the hash to compare. If "
    "previous_deferral.snapshot_changed is true, check the current content without carrying over the "
    "earlier judgment. Correct errors in place, preserve the judgments and sources from before and after "
    "the correction, and leave the edited segment for the next review. Do not delete or mark complete "
    "anything you could not assess. Preserve protected regions, and top-level boundaries. Do not promote "
    "raw material to nodes or hubs. Use hub_tree for navigation. Leave structural decisions to the assigned cluster reviewer. "
    "When editing a hub, summarize how its "
    "specific subtopics relate instead of boilerplate. Before submitting, read the latest snapshot with prefix + `plan "
    "--scope <scope> --preview` and put it in after. If coverage.remaining exceeds the number of checked "
    "entries, submit outcome=deferred and record the next target (node ID, section, and question) in "
    "reason. Send {key, after, scope, outcome: complete|deferred, reason, checked: [{unit, reason}], "
    "intentional: [{id, relation: Link, ref, reason}]} as JSON on stdin to prefix + `review`. If "
    "interrupted, resume by reading the plan again with the same key. The full rules are in the plan "
    "response's guidance.")
_FLAGGED = (" Use actual evidence to resolve any problems listed in references or issues. In intentional, "
            "keep only Link entries for exploratory questions and give each its own reason. This exception "
            "cannot resolve an outstanding PE entry.")
_LIST_CAP = 10
HUB_TREE_CAP = 3000


def hook_readout(job: dict) -> dict:
    """훅에 싣는 계획 — 판정이 결속되는 값과 채워진 목록만, 필드 이름은 `plan`과 같다."""
    out = {k: job[k] for k in ("scope", "key", "snapshot", "coverage", "hub_tree") if k in job}
    # 구간의 view는 선택 당시 파일의 위치다. read_node의 view_hash와 맞춰 볼 expect_view_hash는
    # 남긴다 — 없으면 다른 세션의 삽입으로 밀린 구간을 읽고도 제출이 통과한다.
    out["review_units"] = [{k: u[k] for k in ("unit", "id", "name", "view", "chars", "expect_view_hash")
                            if k in u} for u in job.get("review_units", [])]
    prior = job.get("previous_deferral")
    if prior:
        out["previous_deferral"] = {k: prior[k] for k in ("snapshot_changed", "at", "reason") if k in prior}
    broken = [c for c in job.get("clusters", []) if c.get("missing_links") or c.get("branch_bypass")]
    obs_nodes = [{"id": n["id"], "name": n["name"],
                  "signals": n["observation_advice"]["signals"],
                  "obs_lines": n["observation_advice"]["obs_lines"]}
                 for n in job.get("nodes", []) if "observation_advice" in n]
    for name, items in (("issues", job.get("issues")), ("references", job.get("references")),
                        ("pending_moves", job.get("pending_moves")), ("missing_ids", job.get("missing_ids")),
                        ("clusters", broken), ("observation_nodes", obs_nodes)):
        if items:
            out[name] = items[:_LIST_CAP]
            if len(items) > _LIST_CAP:
                out[name + "_total"] = len(items)
    return out


BINDING_LIMIT = 3       # 결속 검토 임계 — 시행령 §3 10항(기계 상한이 아니라 검토 임계)


def bindings_audit(vault: Vault, project: str | None = None) -> list[dict]:
    """프로젝트 결속의 검토 대상(시행령 §3 10항 · Mechanism §9-4 3항) — 결속이 셋을 넘거나, 지난
    검토 뒤 늘어났거나, 주된 scope가 없거나, 없는 scope(개명·삭제)에 결속된 프로젝트. `project`를
    주면 그 프로젝트만 본다. 판정은 라우팅 대장에서 다시 계산하고, '지난 검토'는 이 기기의 조직 검토
    상태가 기억한다."""
    try:
        recs = core.ledger_read(vault.routing)
    except (OSError, LedgerDamage):
        return []
    keys = sorted({str(r.get("session")) for r in recs
                   if r.get("kind") in ("bind", "unbind") and r.get("session")})
    keys = [k for k in keys if routing.canonical_session(vault, k, recs) == k]       # 별칭은 정본 키로 접힌다
    if project is not None:
        keys = [k for k in keys if k == (routing.canonical_session(vault, project, recs) or project)]
    try:
        seen = load_state(vault).get("bindings_seen", {})
    except ValueError:
        seen = {}
    names, out = set(placement.scope_names(vault)), []
    for key in keys:
        b = routing.bindings(vault, key, recs)
        if not b["scopes"]:
            continue
        flags = []
        if len(b["scopes"]) > BINDING_LIMIT:
            flags.append("over_limit")
        if key in seen and len(b["scopes"]) > seen[key]:
            flags.append("grew")
        if b["primary"] is None:
            flags.append("undetermined" if b["undetermined"] else "no_primary")
        if any(s not in names for s in b["scopes"]):
            flags.append("missing_scope")
        if flags:
            out.append({"project": key, "scopes": b["scopes"], "primary": b["primary"], "flags": flags})
    return out


def bindings_prompt(vault: Vault, project: str | None = None) -> str:
    """결속 검토의 훅 블록 — 검토 대상이 없으면 빈 문자열이다. 판정 넷 중 하나를 보고한다:
    유지·노드 이동 뒤 해제·scope 분리 제안·주된 scope 지정(시행령 §3 10항)."""
    items = bindings_audit(vault, project)
    if not items:
        return ""
    head = " · ".join(f"{i['project']} · scope bindings: {len(i['scopes'])} ({', '.join(i['flags'])})" for i in items)
    return (f"[osk project binding review — {head}]\nEach project listed here has more than three bindings, "
            "has gained bindings, lacks a primary scope, or is bound to a missing scope (Bylaws §3(10)). "
            "Remove bindings to missing scopes (`missing_scope`). For each project, choose whether to keep "
            "the binding, move the nodes and then unbind, propose a scope split with the user's permission, "
            "or set a primary scope. Set the primary scope only after confirming that the project's own "
            "activity belongs there. Submit decisions in bindings([{project, scope, action: "
            "keep|unbind|primary, reason}]) via prefix + `review`, or record them with the `routing` "
            "command.\n"
            + json.dumps(items, ensure_ascii=False))


def apply_binding_decisions(vault: Vault, decisions: list | None, state: dict | None = None) -> list[dict]:
    """조직 검토가 낸 결속 판정을 적용한다 — `keep`은 지금 결속 수를 '지난 검토'로 기억하고, `unbind`는
    집합에서 빼며, `primary`는 주된 scope를 지정한다. 호출자가 변경 잠금을 쥔다. 묶음을 먼저 검증해
    하나라도 틀리면(없는 scope의 지정) 아무것도 적지 않는다. 적용은 **멱등**이다 — 이미 뺀 scope와 이미 주된
    scope는 다시 적지 않으므로, 중간에 실패한 묶음은 같은 묶음의 재시도가 남은 판정부터 잇는다(기록은
    append-only라 되돌릴 수 없고, 되돌릴 필요도 없다). 없는 scope의 해제는 받는다 — 개명·삭제된 scope를
    결속에서 빼는 길이고, 결속에 없으면 적지 않으므로 재시도도 멱등이다. `state`를 받으면 그 상태에
    적고 저장은 호출자가 한다."""
    if not decisions:
        return []
    if not isinstance(decisions, list) or any(
            not isinstance(d, dict) or not {"project", "action", "reason"} <= set(d)
            or d["action"] not in ("keep", "unbind", "primary")
            or not all(isinstance(d.get(k), str) and d[k].strip() for k in ("project", "reason"))
            or (d["action"] != "keep" and not (isinstance(d.get("scope"), str) and d["scope"].strip()))
            for d in decisions):
        raise ValueError("bindings decisions are [{project, action: keep|unbind|primary, scope?, reason}]")
    scopes = placement.scope_names(vault)
    for d in decisions:
        if d["action"] == "primary" and d["scope"].strip() not in scopes:
            raise ValueError(f"{d['action']} names a scope that does not exist: {d['scope'].strip()}")
    own = state is None
    state = load_state(vault) if own else state
    seen = state.setdefault("bindings_seen", {})
    applied = []
    for d in decisions:
        project, action = routing.canonical_session(vault, d["project"].strip()), d["action"]   # 별칭은 정본 키로
        current = routing.bindings(vault, project)
        if action == "unbind" and d["scope"].strip() in current["scopes"]:
            routing.unbind_session(vault, project, d["scope"].strip(), d["reason"].strip())
        elif action == "primary" and current["primary"] != d["scope"].strip():
            routing.set_primary(vault, project, d["scope"].strip(), d["reason"].strip())
        seen[project] = len(routing.bindings(vault, project)["scopes"])
        applied.append({"project": project, "action": action, "scope": d.get("scope")})
    if own:
        save_state(vault, state)
    return applied


def hook_prompt(vault: Vault, jobs: list[dict], shown_tree: str = "") -> str:
    """조직 검토의 훅 블록. 빈 목록이면 빈 문자열이다. `shown_tree`는 같은 주입의 대화 검토
    블록이 이미 실은 허브 트리다 — 같은 트리는 한 번만 싣는다(#275)."""
    if not jobs:
        return ""
    head = " · ".join(f"scope {j['scope']} ({j['coverage']['remaining']}/{j['coverage']['total']} segments left)"
                      for j in jobs)
    flagged = any(j.get("references") or j.get("issues") for j in jobs)
    readouts = [hook_readout(j) for j in jobs]
    for r in readouts:
        if shown_tree and r.get("hub_tree") == shown_tree:
            r["hub_tree"] = "Same as the hub tree in the conversation review above"
    return (f"[osk reference and organization review — {head}]\n" + HOOK_GUIDANCE + (_FLAGGED if flagged else "") + "\n"
            + "Execution command prefix: " + core.cli_command(vault, "organization") + "\n"
            + json.dumps(readouts, ensure_ascii=False))


def hook_mark(jobs: list[dict]) -> str:
    """훅 블록이 같은지 가리는 지문 — 싣는 내용(`hook_readout`) 그대로를 잰다(#275). 제출로 구간이
    바뀌거나, scope 밖 대상이 바뀌어 참조 오류가 새로 생기면 다시 전문을 싣는다."""
    return core.sha256_bytes(json.dumps([hook_readout(j) for j in jobs], ensure_ascii=False,
                                        sort_keys=True).encode("utf-8"))
