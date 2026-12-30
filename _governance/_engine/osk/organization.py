"""Persistent review of reference roles and the organization of a touched Scope.

The graph determines what is outstanding. Local assignments identify the
ranges offered to each reviewer, even across edits and concurrent reviews.
"""
from __future__ import annotations

from bisect import bisect_right
import json
import re
import time
import uuid
from pathlib import Path

from . import core, contract, graph, node_checks, nodefile, person_review, placement, prose, raw, routing, topology
from .errors import LedgerDamage, WriteError
from .organization_store import save as _save, state_path as _state_path, load_state
from .vault import Vault

REVIEW_CHARS = 4000  # Same bounded range returned by read_node.
REVIEW_UNITS = 3
HUB_TREE_CAP = 3000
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


def _retire_arrived_moves(vault: Vault, state: dict, idx) -> None:
    """Persist arrival, so a later legitimate placement cannot revive old intent."""
    for key, move in list(state.get("moves", {}).items()):
        remaining = []
        for item in move["items"]:
            # The destination is known; an ID lookup would parse the whole vault.
            path = core.resolve_in_root(vault, item["to"])
            if path is None or not path.is_file() or idx.node(path).id != item["id"]:
                remaining.append(item)
            else:
                state["locations"][item["id"]] = _location(vault, path)
        if remaining:
            move["items"] = remaining
        else:
            del state["moves"][key]


def record_move(vault: Vault, plans: list, hub_links: list, idx) -> str:
    """Caller holds mutation lock. Record intent before the first filesystem move."""
    items = [{"id": n.id, "name": src.stem, "from": core.posix_rel(src, vault.root),
              "to": core.posix_rel(dst, vault.root), "hash": core.sha256_file(src)}
             for src, dst, n in plans]
    key = core.sha256_bytes(json.dumps(items, sort_keys=True).encode())
    state = load_state(vault)
    # Also recover arrival if a previous process stopped before its checkpoint.
    _retire_arrived_moves(vault, state, idx)
    for item in items:
        state["locations"][item["id"]] = _location(vault, vault.root / item["from"])
    state["moves"][key] = {"items": items, "hub_links": hub_links}
    _save(vault, state)
    return key


def pending_moves(vault: Vault, scope: str, idx, *, state=None) -> list:
    result = []
    state = load_state(vault) if state is None else state
    for key, move in state["moves"].items():
        items = []
        for item in move["items"]:
            if Path(item["from"]).parts[:2] != scope_path(vault, scope).relative_to(vault.root).parts:
                continue
            path = nodefile.live_locate(vault, item["id"], idx)
            current = core.posix_rel(path, vault.root) if path else None
            if current and current != item["to"]:
                items.append(dict(item, current=current,
                                  intact=bool(path and core.sha256_file(path) == item["hash"])))
        if items:
            result.append({"key": key, "remaining": items, "hub_links": move["hub_links"]})
    return result


def checkpoint_moves(vault: Vault, idx) -> None:
    # ponytail: rewrite the small journal per arrival; batch/append progress if large moves make this costly.
    state = load_state(vault)
    _retire_arrived_moves(vault, state, idx)
    _save(vault, state)


def _index(vault: Vault):
    idx = graph.Index(vault)
    if idx.scan_errors or idx.broken or idx.dup_ids or idx.dup_stems:
        raise ValueError("organization needs a complete, unambiguous inventory")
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


def snapshot(vault: Vault, scope: str, idx=None, *, state=None) -> dict:
    """Read bytes once per node; do not combine cached bodies with current hashes."""
    base = scope_path(vault, scope)
    idx = _index(vault) if idx is None else idx
    records = raw.Records(vault)     # 근거 절 좌표의 기록 색인 — 노드마다 다시 짓지 않는다
    nodes, parsed, references, units = [], {}, [], []
    for name, (path, kind) in sorted(idx.nodes.items()):
        if not path.is_relative_to(base):
            continue
        data = path.read_bytes()
        node = contract.parse_bytes(path, data)
        parsed[path] = node
        digest = core.sha256_bytes(data)
        # read_node(view=...)가 이 바이트에서 돌려줄 view_hash다. unit 속 sha256은 구간
        # 내용 키라 view_hash와 같을 수 없다 — 작업자가 그것과 비교해 결정을 버렸다(10-04).
        units.extend({**u, "expect_view_hash": "view:" + digest} for u in _units(node))
        nodes.append({"id": node.id, "name": name, "path": core.posix_rel(path, vault.root),
                      "hash": digest, "summary": str(node.meta.get("summary", "")),
                      "hub": placement.is_hub(path), "has_body": bool(prose.norm_body(node.body)),
                      "body_chars": len(node.body), **node_checks.size_feedback(path, node.body), **node_checks.observation_signals(vault, path, node.body, records)})
        references.extend(topology.reference_review(vault, node, idx, records=records))
    links = {}
    for p, node in parsed.items():
        links[p] = {nodefile.live_locate(vault, ref, idx) for ref in node.wikilinks()}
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
            "pending_moves": pending_moves(vault, scope, idx, state=state)}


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


def _link_key(item: dict) -> tuple:
    return tuple(item.get(k) for k in ("id", "relation", "ref", "resolution"))


def _location(vault, path):
    parts = path.relative_to(vault.root).parts
    if len(parts) < 3 or parts[1] == "Workbench":
        return None
    if parts[0] == vault.scope:
        return parts[1]
    if parts[0] in (vault.domain, vault.person):
        return "/".join(parts[:2])
    return None


def _track(vault, state, idx, nodes):
    locations = state["locations"]
    for node in nodes:
        locations[node["id"]] = _location(vault, vault.root / node["path"])
    for move in state["moves"].values():
        for item in move["items"]:
            locations.setdefault(item["id"], _location(vault, vault.root / item["from"]))
    for ident in locations.keys() & idx.by_id.keys():
        scope = _location(vault, idx.by_id[ident][0])
        if scope:
            locations[ident] = scope


def missing(vault: Vault, idx=None, state=None) -> dict:
    state = load_state(vault) if state is None else state
    if not state["locations"] and not state["moves"]:
        return {}
    idx = _index(vault) if idx is None else idx
    _track(vault, state, idx, [])
    active = person_review.active_profile(vault)
    result = {}
    for ident, scope in state["locations"].items():
        if not scope or ident in idx.by_id:
            continue
        if scope.startswith(vault.person + "/") and (
                not active or scope != f"{vault.person}/{person_review.law_path(vault).parent.name}"):
            continue
        result.setdefault(scope, []).append(ident)
    return {k: sorted(v) for k, v in result.items()}


def review_scopes(vault: Vault, idx, state=None) -> set[str]:
    names = {k[1] if k[0] == "scope" else f"{vault.domain}/{k[1]}"
             for _, k in idx.nodes.values() if k[0] in {"scope", "domain"}}
    for scope in (state or {}).get("plans", {}):
        if not scope.startswith(vault.person + "/"):
            path = Path(scope) if "/" in scope else Path(vault.scope, scope)
            if (vault.root / path).is_dir():
                names.add(scope)
    if person_review.active_profile(vault):
        names.add(f"{vault.person}/{person_review.law_path(vault).parent.name}")
    return names


def _evaluate(current, state, lost):
    """One view of outstanding work, shared by planning, submission and reporting."""
    remaining = [u for u in current["units"] if u["unit"] not in state["coverage"]]
    now = time.time()
    offered = [u for u in remaining if u["unit"] not in state["handoff"]
               or now - state["handoff"][u["unit"]] >= HANDOFF_SECONDS]
    sizes = {n["id"]: n["body_chars"] for n in current["nodes"]}
    offered.sort(key=lambda u: -sizes[u["id"]])
    coverage = {"remaining": len(remaining), "total": len(current["units"])}
    if len(offered) < len(remaining):
        coverage["handoff"] = len(remaining) - len(offered)
    kept = {_link_key(i) for i in state["intentional"]}
    refs = [r for r in current["references"] if _link_key(r) not in kept]
    empty = any(not n["hub"] and not n["has_body"] for n in current["nodes"])
    if offered or empty or current["issues"] or refs or current["pending_moves"]:
        status = "pending"
    elif remaining:
        status = "handoff"
    else:
        status = "resolved" if lost else "complete"
    return dict(status=status, coverage=coverage, missing_ids=lost,
                review_units=offered[:REVIEW_UNITS], references=refs)


def candidate(vault, scope, idx, state, lost, *, record=False):
    current = snapshot(vault, scope, idx, state=state)
    if record:
        _retain_current(state, current)
    current.update(_evaluate(current, state, lost))
    if current["status"] != "pending":
        return {k: current[k] for k in ("scope", "status", "coverage", "missing_ids")}
    prior = state["plans"].get(scope)
    if prior:
        if prior["closed"]:
            prefix = person_review.ORGANIZATION if scope.startswith(vault.person + "/") else "organization:"
            current["key"] = prefix + core.sha256_bytes((prior["key"] + current["snapshot"]).encode())
        else:
            current["key"] = prior["key"]
    current["base_units"] = [u["unit"] for u in current.pop("units")]
    current["hub_tree"] = hub_tree(vault, scope_path(vault, scope), idx)
    return current


def pending(vault: Vault, scopes=None, limit: int = 3, *, idx=None) -> list[dict]:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
        raise ValueError("organization limit must be 1..20")
    idx = _index(vault) if idx is None else idx
    state, jobs = load_state(vault), []
    available = review_scopes(vault, idx, state)
    if scopes is not None:
        available.intersection_update(scopes)
    lost = missing(vault, idx, state)
    for scope in sorted(available, key=lambda s: (state["plans"].get(s, {}).get("last_attempt", ""), s)):
        job = candidate(vault, scope, idx, state, lost.get(scope, []))
        if job["status"] == "pending":
            jobs.append(job)
            if len(jobs) == limit:
                break
    return jobs


TICKET_SECONDS = 7 * 86400


def auto_ticket(manifest, key):
    return f"{manifest}/{key}"


def _assignment(state, ticket):
    row = state["assignments"].get(ticket)
    if not row or time.time() - row["issued_at"] >= TICKET_SECONDS:
        raise ValueError("unknown or expired organization ticket")
    return row


def record_attempts(vault: Vault, jobs: list[dict], manifest: str | None = None, *, idx=None, state=None) -> None:
    """Register only final selections, under the caller's mutation lock."""
    if not jobs:
        return
    state = load_state(vault) if state is None else state
    idx = _index(vault) if idx is None else idx
    now = time.time()
    state["assignments"] = {t: a for t, a in state["assignments"].items()
                            if now - a["issued_at"] < TICKET_SECONDS}
    _retire_arrived_moves(vault, state, idx)
    _track(vault, state, idx, [n for j in jobs for n in j["nodes"]])
    for job in jobs:
        scope, key = job["scope"], job["key"]
        prior = state["plans"].get(scope, {})
        job["memos"] = prior.get("memos", [])
        state["plans"][scope] = dict(key=key, last_attempt=core.now_kst(), closed=False,
                                     memos=job["memos"] if prior.get("key") == key else [])
        row = dict(scope=scope, key=key, issued_at=now, base_units=job["base_units"],
                   review_units=[u["unit"] for u in job["review_units"]])
        if manifest:
            ticket = auto_ticket(manifest, key)
            row["accepted"] = False
        else:
            job["ticket"] = ticket = uuid.uuid4().hex
        state["assignments"][ticket] = row
    _save(vault, state)


def _live(vault, idx, selected):
    """Find the original ranges by content ID, including nodes moved to another cluster."""
    available = review_scopes(vault, idx)
    live = {}
    for ident in {u.split(":", 1)[0] for u in selected["review_units"]}:
        hit = idx.by_id.get(ident)
        if not hit or _location(vault, hit[0]) not in available:
            continue
        path = hit[0]
        data = path.read_bytes()
        view_hash = "view:" + core.sha256_bytes(data)
        for u in _units(contract.parse_bytes(path, data)):
            live[u["unit"]] = dict(u, path=core.posix_rel(path, vault.root), expect_view_hash=view_hash)
    return live


def plan(vault: Vault, scope: str | None = None, *, record: bool = True, ticket=None) -> dict:
    with core.mutation_lock(vault):
        state, idx = load_state(vault), _index(vault)
        if ticket:
            if record or scope:
                raise ValueError("use --preview --ticket without --scope")
            selected = _assignment(state, ticket)
            live = _live(vault, idx, selected)
            offered = selected["review_units"]
            return dict(scope=selected["scope"], ticket=ticket,
                        review_units=[live[u] for u in offered if u in live],
                        skipped=[dict(unit=u, reason=CHANGED) for u in offered if u not in live])
        scope_path(vault, scope)
        job = candidate(vault, scope, idx, state, missing(vault, idx, state).get(scope, []), record=record)
        if record:
            if job["status"] == "pending":
                record_attempts(vault, [job], idx=idx, state=state)
            elif job["status"] in {"complete", "resolved"} and scope in state["plans"]:
                state["plans"][scope]["closed"] = True
                _save(vault, state)
        job.pop("base_units", None)
        return job


CHANGED = "body or range boundary changed, or node no longer available"


def _retain_current(state, current):
    """Only retire evidence for nodes actually inspected here. A move preserves identity."""
    here = {n["id"] for n in current["nodes"]}
    live = {u["unit"] for u in current["units"]}
    for bucket in ("coverage", "handoff"):
        for unit in list(state[bucket]):
            if unit.split(":", 1)[0] in here and unit not in live:
                del state[bucket][unit]
    refs = {_link_key(r) for r in current["references"] if r["relation"] == "Link"}
    state["intentional"] = [i for i in state["intentional"] if i["id"] not in here or _link_key(i) in refs]
    return refs


def review(vault: Vault, ticket: str, *, checked=None, intentional=None, memo="", bindings=None,
           **legacy) -> dict:
    checked = [] if checked is None else checked
    intentional = [] if intentional is None else intentional
    bindings = [] if bindings is None else bindings
    if legacy.keys() - {"outcome", "after", "reason"}:
        raise ValueError("unexpected organization fields")
    if not isinstance(memo, str) or not all(isinstance(x, list) for x in (checked, intentional, bindings)):
        raise ValueError("expected lists of decisions and a text memo")
    with core.mutation_lock(vault):
        state = load_state(vault)
        selected = _assignment(state, ticket)
        scope = selected["scope"]
        idx = _index(vault)
        current = snapshot(vault, scope, idx, state=state)
        _retire_arrived_moves(vault, state, idx)
        _track(vault, state, idx, current["nodes"])
        refs = _retain_current(state, current)
        live = {u["unit"] for u in current["units"]}
        if checked and not live.issuperset(selected["review_units"]):
            live.update(_live(vault, idx, selected))
        skipped, accepted = [], []
        for item in checked:
            unit = item.get("unit") if isinstance(item, dict) else None
            if unit not in selected["review_units"]:
                skipped.append(dict(unit=unit, reason="outside this assignment"))
            elif unit not in live:
                skipped.append(dict(unit=unit, reason=CHANGED))
            elif not isinstance(item.get("reason"), str) or not item["reason"].strip():
                skipped.append(dict(unit=unit, reason="assessment required"))
            elif unit not in state["coverage"]:
                state["coverage"][unit] = dict(reason=item["reason"].strip(), at=core.now_kst())
                state["handoff"].pop(unit, None)
                accepted.append(item)
        kept = {_link_key(i) for i in state["intentional"]}
        for item in intentional:
            if (not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip()
                    for k in ("id", "relation", "ref", "resolution", "reason")) or _link_key(item) not in refs):
                skipped.append(dict(link=item, reason="current unresolved Link, resolution and reason required"))
            elif _link_key(item) not in kept:
                state["intentional"].append({k: item[k] for k in ("id", "relation", "ref", "resolution", "reason")})
                kept.add(_link_key(item))
        work = state["plans"][scope]
        if work["key"] == selected["key"]:
            if memo.strip() and memo.strip() not in work["memos"]:
                work["memos"].append(memo.strip())
            new = {u["unit"] for u in current["units"]}.difference(selected["base_units"], state["coverage"])
            now = time.time()
            for unit in new:
                state["handoff"].setdefault(unit, now)
        if "accepted" in selected:
            selected["accepted"] = True
        result = _evaluate(current, state, missing(vault, idx, state).get(scope, []))
        if work["key"] == selected["key"] and result["status"] in {"resolved", "complete"}:
            work["closed"] = True
        row = dict(key=selected["key"], scope=scope, status=result["status"], checked=accepted,
                   skipped=skipped, remaining_units=result["coverage"]["remaining"],
                   missing_ids=result["missing_ids"])
        if legacy:
            row["notes"] = ["Ignored legacy fields: " + ", ".join(sorted(legacy))]
        if bindings:
            row["bindings"] = apply_binding_decisions(vault, bindings, state)
            skipped.extend(i for i in row["bindings"] if "skipped" in i)
        _save(vault, state)
        return row


def _problems(job):
    """Identities of non-range work, independent of titles and reference resolution."""
    ids = {n["name"]: n["id"] for n in job["nodes"]}
    items = {("empty", n["id"]) for n in job["nodes"] if not n["hub"] and not n["has_body"]}
    items.update(("ref", r["id"], r["relation"], r["ref"]) for r in job["references"])
    for c in job["issues"]:
        if not c["hub"]:
            items.add(("folder", c["path"]))
        else:
            for kind in ("missing_links", "branch_bypass"):
                items.update((kind, ids[c["hub"]], ids[name]) for name in c[kind])
    return items


def status(vault: Vault, job: dict, idx=None, *, manifest=None) -> dict:
    """Compare only work offered in this run. Disappeared nodes are neutral."""
    idx = _index(vault) if idx is None else idx
    state = load_state(vault)
    scope, key = job["scope"], job["key"]
    selected = state["assignments"].get(auto_ticket(manifest, key) if manifest else job.get("ticket"))
    if scope not in review_scopes(vault, idx, state):
        return dict(key=key, scope=scope, status="resolved", progress=False, outstanding=False, unhanded=False)
    current = snapshot(vault, scope, idx, state=state)
    result = _evaluate(current, state, missing(vault, idx, state).get(scope, []))
    current.update(result)
    here = {n["id"] for n in current["nodes"]}
    folders = {c["path"] for c in current["clusters"]}
    before = {item for item in _problems(job)
              if (item[1] in folders if item[0] == "folder" else item[1] in here)
              and (item[0] not in {"missing_links", "branch_bypass"} or item[2] in here)}
    after = _problems(current)
    outstanding, settled = bool(before & after), bool(before - after)
    pending_moves = {(m["key"], i["id"]) for m in current["pending_moves"] for i in m["remaining"]}
    for move in job["pending_moves"]:
        for item in move["remaining"]:
            hit = idx.by_id.get(item["id"])
            if hit and core.posix_rel(hit[0], vault.root) == item["to"]:
                settled = True
            elif (move["key"], item["id"]) in pending_moves:
                outstanding = True
    units = {u["unit"] for u in current["units"]}
    new = units.difference(job.get("base_units", (selected or {}).get("base_units", ())),
                           state["coverage"], state["handoff"])
    changed = {u.split(":", 1)[0] for u in new}
    unhanded = False
    count = 0
    for u in job["review_units"]:
        if u["id"] not in here:
            continue
        unit = u["unit"]
        if unit not in units and u["id"] in changed:
            unhanded = outstanding = True
        elif unit not in units or unit in state["coverage"] or (
                unit in state["handoff"] and time.time() - state["handoff"][unit] < HANDOFF_SECONDS):
            count += 1
        else:
            outstanding = True
    accepted = bool(selected and selected.get("accepted"))
    return dict(key=key, scope=scope, status=result["status"], outstanding=outstanding,
                progress=accepted and (settled or count > 0), unhanded=unhanded,
                remaining_units=result["coverage"]["remaining"], settled_units=count)


def readout(jobs: list[dict]) -> list[dict]:
    """The full identity inventory stays in the manifest, not in every prompt."""
    result = []
    for job in jobs:
        selected = {u["id"] for u in job.get("review_units", [])}
        nodes = [n for n in job["nodes"] if n["id"] in selected or n["hub"]]
        result.append({**{k: v for k, v in job.items() if k != "base_units"}, "nodes": nodes, "other_nodes": len(job["nodes"]) - len(nodes)})
    return result


def guidance(*, cli: bool = True) -> str:
    refresh = ("Use organization plan --preview --ticket T to locate your original ranges. "
               if cli else "Omit any range you cannot verify in the current text. ")
    return ("Saving content and completing the reference and organization review are separate steps. First "
            "inspect the summaries, sizes, and reference lists for the selected clusters below. Review only "
            "the segments in review_units (up to 3 segments of at most 4000 characters each). Read each "
            "with read_node(name=id, view=view). If the returned view_hash differs from the segment's "
            "expect_view_hash, recheck before reporting it. " + refresh +
            "The sha256 in unit identifies segment content. Do not compare it with view_hash. "
            "Review these ranges, not the entire cluster. Retrieve only additional evidence you need. "
            "Check memos against current files. Some questions may already be resolved. "
            + node_checks.CLAIM_GUIDANCE +
            "This review also handles hub splits (Bylaws §3(7)). hub_tree lists the hubs in the scope and "
            "the number of nodes directly under each hub. Use the content to decide whether to keep the "
            "current structure, consolidate existing entry points, or split a hub. Never split on node "
            "count alone. If organization_advice is present, check for a buildup of run logs and for "
            "content duplicated in the hub body. If observation_advice flags obs_dense, obs_unmerged or "
            "umbrella_bloat, split independent claims. The ledger keeps the history. In # Observations "
            "combine rounds only within a record, e.g. ``- YYYY-MM-DD · `42cf0fc0#2,5–7` — finding``. Keep the hub "
            "useful for navigating the current structure. Avoid turning it into a step-by-step report. "
            "Preserve conclusions, the conditions under which they apply, and their sources. Revise "
            "existing conclusions in place without appending a progress log each time. Cite the "
            "repository's documentation for instructions on running its code. If you cannot resolve "
            "something within budget, leave it intact and pending. Put the next node ID, section, and "
            "question in memo. Move nodes as needed within the same top-level cluster and report the "
            "changes. Respect protected regions, and top-level boundaries. Store lasting conclusions in "
            "nodes. Treat transcripts and repository documents as source material. Never promote raw "
            "Markdown to a knowledge node or hub. Cite external repository documents by verified URL and "
            "raw material in the vault by root-relative path and exact round. Use actual evidence to repair "
            "unresolved PE entries. You may keep a Link that represents an exploratory question if you give "
            "a reason for that specific Link. When splitting a hub, create the subcluster, its hub, and its "
            "members, then update both sides of hub_links. When creating or editing a hub, use summary (up "
            "to 80 characters) to show how the child topics relate. Avoid generic phrases such as 'subcluster' "
            "or 'cluster overview'. If interrupted, first locate the same node by ID, then resume the "
            "remaining work. Report checked=[{unit,reason}] with each claim, its conditions, and your "
            "decision. Leave unread or changed units out. Send a receipt even after edits so that new "
            "ranges pass to the next reviewer after 12 hours. List kept exploratory Links in "
            "intentional=[{id,relation:Link,ref,resolution,reason}] using the observed resolution. "
            "Leave an optional memo for the next reviewer. "
            + ("Send ticket, checked, intentional, memo and optional bindings as JSON on stdin to "
               "organization review. Keep the original ticket when retrying. For binding_review use "
               "{project,scope,bind_rid,action:keep|unbind|primary,reason} with the observed bind_rids[scope]."
               if cli else ""))


def prompt(vault: Vault, jobs: list[dict], *, inventory: bool = True) -> str:
    if not jobs:
        return ""
    if inventory:
        return "\n" + hook_prompt(vault, jobs)
    return "\n[osk reference and organization review]\n" + guidance(cli=False) + "\n"


BINDING_LIMIT = 3       # 결속 검토 임계 — 시행령 §3 10항(기계 상한이 아니라 검토 임계)


def bindings_audit(vault: Vault, project: str | None = None) -> list[dict]:
    """프로젝트 결속의 검토 대상(시행령 §3 10항 · Mechanism §9-4 3항) — 결속이 셋을 넘거나,
    검토하지 않은 연결이 있거나, 주된 scope가 없거나, 없는 scope(개명·삭제)에 결속된 프로젝트. `project`를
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
        seen = load_state(vault).get("reviewed_bindings", {})
    except ValueError:
        seen = {}
    names, out = set(placement.scope_names(vault)), []
    for key in keys:
        b = routing.bindings(vault, key, recs, with_ids=True)
        if not b["scopes"]:
            continue
        flags = []
        if len(b["scopes"]) > BINDING_LIMIT:
            flags.append("over_limit")
        if set(b["bind_rids"].values()) - set(seen.get(key, [b["bind_rids"].get(b["primary"])])):
            flags.append("grew")
        if b["primary"] is None:
            flags.append("undetermined" if b["undetermined"] else "no_primary")
        if any(s not in names for s in b["scopes"]):
            flags.append("missing_scope")
        if flags:
            out.append({"project": key, **b, "flags": flags})
    return out


def bindings_prompt(vault: Vault, project: str | None = None) -> str:
    """결속 검토의 훅 블록 — 검토 대상이 없으면 빈 문자열이다. 판정 넷 중 하나를 보고한다:
    유지·노드 이동 뒤 해제·scope 분리 제안·주된 scope 지정(시행령 §3 10항)."""
    items = bindings_audit(vault, project)
    if not items:
        return ""
    head = " · ".join(f"{i['project']} · scope bindings: {len(i['scopes'])} ({', '.join(i['flags'])})" for i in items)
    commands = [core.cli_command(vault, "routing", "keep", "--project", i["project"], "--scope", scope,
                                 "--bind-rid", rid, "--reason", "<reason>")
                for i in items for scope, rid in i["bind_rids"].items()]
    return (f"[osk project binding review — {head}]\n"
            "Check each binding. Keep it, move nodes then unbind, propose a split with permission, or "
            "set a primary scope if empty and confirmed. For organization review use bindings entries "
            "{project, scope, bind_rid, action: keep|unbind|primary, reason}. Keep the original ID on retry. "
            "For standalone review replace keep with unbind to remove a binding.\n"
            + json.dumps(items, ensure_ascii=False) + "\n" + "\n".join(commands))


def _apply_binding(vault, project, decision):
    scope, action = decision["scope"], decision["action"]

    def check(rows):
        current = routing.bindings(vault, project, rows, with_ids=True)
        if (current["bind_rids"].get(scope) != decision["bind_rid"]
                or (action == "primary" and (current["primary"] or current["undetermined"]
                                             or scope not in placement.scope_names(vault)))):
            raise WriteError("Binding changed or primary unavailable", changed=True)

    if action == "keep":
        check(core.ledger_read(vault.routing))
        return decision["bind_rid"]
    append = routing.unbind_session if action == "unbind" else routing.bind_session
    row = append(vault, project, scope, decision["reason"], expect=check)
    return row["rid"] if action == "primary" else None


def apply_binding_decisions(vault: Vault, decisions: list, state: dict | None = None) -> list[dict]:
    """Check the observed connection under the routing ledger lock, without changing its schema."""
    own = state is None
    if own:
        state = load_state(vault)
    rows = core.ledger_read(vault.routing)
    groups, results = {}, []
    for d in decisions:
        if (not isinstance(d, dict) or d.get("action") not in ("keep", "primary", "unbind")
                or any(not isinstance(d.get(k), str) or not d[k].strip()
                       for k in ("project", "scope", "bind_rid", "reason"))):
            results.append({"decision": d, "skipped": "project, scope, bind_rid, action and reason required"})
            continue
        project = routing.canonical_session(vault, d["project"].strip(), rows)
        groups.setdefault(project, []).append(d)
    for project, group in groups.items():
        if (len({(d["scope"], d["action"]) for d in group}) > len({d["scope"] for d in group})
                or len({d["scope"] for d in group if d["action"] == "primary"}) > 1):
            results.append(dict(project=project, skipped="conflicting binding decisions"))
            continue
        initial = routing.bindings(vault, project, rows, with_ids=True)
        seen = set(state["reviewed_bindings"].get(project, [initial["bind_rids"].get(initial["primary"])]))
        for d in sorted(group, key=lambda item: item["action"] != "unbind"):
            item = dict(project=project, scope=d["scope"], action=d["action"])
            try:
                rid = _apply_binding(vault, project, d)
                if rid:
                    seen.add(rid)
            except WriteError as exc:
                if not exc.extra.get("changed"):
                    raise
                item["skipped"] = str(exc)
            results.append(item)
        current = routing.bindings(vault, project, core.ledger_read(vault.routing), with_ids=True)
        state["reviewed_bindings"][project] = sorted(seen.intersection(current["bind_rids"].values()))
        for item in results:
            if item.get("project") == project and "skipped" in item:
                item["current"] = current
    if own:
        _save(vault, state)
    return results


def hook_prompt(vault: Vault, jobs: list[dict]) -> str:
    return "\n".join(
        f"[osk reference and organization review — scope {j['scope']} "
        f"({j['coverage']['remaining']}/{j['coverage']['total']} segments left, "
        f"{len(j.get('missing_ids', []))} missing). Start with "
        f"`{core.cli_command(vault, 'organization', 'plan', '--scope', j['scope'])}`]"
        for j in jobs)
