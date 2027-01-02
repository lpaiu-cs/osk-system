"""Organization activity in this checkout. Only ordinary creations and deletions count."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from math import fsum, sqrt
from pathlib import Path
from uuid import uuid4

from . import core, graph, growth_ledger, nodefile, organization, person_review, placement, review_runner
from .vault import Vault

THRESHOLD = 7


def today() -> date:
    return datetime.now(core.KST).date()


def score(days: dict[str, int], through: date) -> float:
    """Sum sqrt(cumulative count) up to and including the last finished KST date."""
    # Group consecutive days with the same cumulative total. No midnight job.
    start = None
    total = 0
    terms = []
    for key, count in sorted(days.items()):
        day = date.fromisoformat(key)
        if day > through:
            break
        if start is not None:
            terms.append((day - start).days * sqrt(total))
        start = day
        total += count
    if start is not None:
        terms.append(((through - start).days + 1) * sqrt(total))
    return fsum(terms)


def _cluster_folder(vault, path):
    return vault.root.joinpath(*path.relative_to(vault.root).parts[:2])


def _queued(state):
    return {entry["cluster_id"] for entry in state.get("review_queue", [])}


def _add(state, hub, day, event):
    days = state.setdefault("activity", {}).setdefault(hub, {})
    counts = days.setdefault(day, {"created": 0, "deleted": 0})
    counts[event] += 1


def _total_score(days, through):
    return score({day: sum(counts.values()) for day, counts in days.items()}, through)


def _included(kind, path, profile):
    if kind[0] in ("scope", "domain"):
        return True
    return (kind[0] == "person" and kind[1] == profile and not path.stem.endswith("-law")
            and path.stem not in (person_review.PORTRAIT, person_review.PORTRAIT_MARKED))


def _profile(vault):
    if person_review.active_profile(vault):
        return person_review.law_path(vault).parent.name
    return None


def record_write(vault: Vault, idx: graph.Index, path: Path, nid: str, *, created: bool) -> dict:
    """Called only after a successful file change, under the caller's mutation lock."""
    if not nid:
        return {}
    try:
        state = organization.load_state(vault)
        last = state.get("last_node_locations")
        kind = placement.space_of(vault, path)
        profile = _profile(vault) if kind[0] == "person" else None
        hub = None
        if _included(kind, path, profile) and not placement.is_hub(path):
            parent = placement.hub_file(path.parent)
            if parent:
                hub = idx.node(parent).id
        assignment = review_runner.Assignment(vault, state)
        if assignment.rows and assignment.role != "owner":
            if hub:
                core.ledger_append(review_runner.journal(vault), {
                    "kind": "created" if created else "deleted", "node": nid, "hub": hub})
            return {}
        if assignment.incoming:
            _, roots = _inventory(graph.Index(vault))
            _receive(state, assignment, roots, today().isoformat())
        # No full inventory yet: keep the events but never seed a partial baseline.
        if hub and (not created or last is None or nid not in last):
            queued = _queued(state)
            root = placement.hub_file(_cluster_folder(vault, path)) if queued else None
            if not root or idx.node(root).id not in queued:
                day = today().isoformat()
                if not created and last is not None and nid not in last:
                    _add(state, hub, day, "created")
                _add(state, hub, day, "created" if created else "deleted")
        if last is not None:
            if created:
                last[nid] = hub
            else:
                last.pop(nid, None)
        elif not hub:
            return {}
        organization.save_state(vault, state)
    except (OSError, ValueError) as exc:
        # The node is already committed. Missing deltas can be seen on the next complete scan.
        return {"activity_warning": str(exc)}
    return {}


def _inventory(idx):
    """Track excluded IDs too, so a role change or a transit move cannot create activity."""
    if idx.scan_errors or idx.broken or idx.dup_ids or idx.dup_stems:
        raise ValueError("Hub activity needs a complete, unambiguous inventory")
    vault = idx.vault
    profile = _profile(vault)
    locations, members, hubs = {}, {}, {}
    for path, kind in idx.nodes.values():
        if kind[0] not in ("scope", "domain", "person", "workbench-transit"):
            continue
        nid = idx.node(path).id
        if not nid:
            continue  # Nothing to track until repair. `doctor --vault` reports the missing field.
        locations[nid] = None
        if not _included(kind, path, profile):
            continue
        if placement.is_hub(path):
            hubs[path.parent] = nid
        else:
            members[nid] = path.parent
    roots = {}
    for folder, hid in hubs.items():
        top = _cluster_folder(vault, folder)
        if cluster := hubs.get(top):
            roots[hid] = cluster
    for nid, folder in members.items():
        locations[nid] = hubs.get(folder)
    return locations, roots


def _receive(state, assignment, roots, day):
    """Apply unseen events before comparing files. The recipient may have synced other branches."""
    last = state["last_node_locations"]
    queued = _queued(state)
    for row in assignment.rows:
        if row["rid"] in assignment.seen or row["kind"] == "grant":
            continue
        nid, hub, kind = row["node"], row["hub"], row["kind"]
        if kind == "created":
            if nid in last:
                continue
            last[nid] = hub
        elif kind == "deleted":
            if nid not in last:
                continue
            del last[nid]
        else:
            raise ValueError("Unknown hub activity event")
        if hub in roots and roots[hub] not in queued:
            _add(state, hub, day, kind)
    state["activity_heads"] = core.heads(assignment.rows)


def _reconcile(state, idx, day, assignment=None):
    locations, roots = _inventory(idx)
    assignment = assignment or review_runner.Assignment(idx.vault, state)
    if assignment.incoming:
        _receive(state, assignment, roots, day)
    previous = state.get("last_node_locations")
    queued = _queued(state)
    if previous is not None:
        for event, source, other in (("created", locations, previous), ("deleted", previous, locations)):
            for nid in source.keys() - other.keys():
                hub = source[nid]
                if hub in roots and roots[hub] not in queued:
                    _add(state, hub, day, event)
    state["last_node_locations"] = locations
    # A retired hub no longer competes for selection. Queued roots cover all descendants.
    state["activity"] = {h: counts for h, counts in state.get("activity", {}).items()
                         if h in roots and roots[h] not in queued}
    return roots


def _candidates(state, roots, through):
    queued = _queued(state)
    return [{"cluster_id": roots[hid], "hub_id": hid, "through": through.isoformat(), "score": value}
            for hid, days in sorted(state.get("activity", {}).items())
            if hid in roots and roots[hid] not in queued and (value := _total_score(days, through)) >= THRESHOLD]


def _observe(vault, idx, state, assignment=None):
    before = state.get("activity_heads")
    day = today()
    previous = state.get("last_node_locations")
    old_hubs = set(state.get("activity", {}))
    roots = _reconcile(state, idx, day.isoformat(), assignment)
    if before != state.get("activity_heads") or previous != state["last_node_locations"] or old_hubs != state["activity"].keys():
        organization.save_state(vault, state)
    return roots, day - timedelta(days=1)


def refresh_locked(vault: Vault, idx: graph.Index) -> list[dict]:
    """Persist changes and offer only live, eligible roots in queue order."""
    state = organization.load_state(vault)
    roots, _ = _observe(vault, idx, state)
    return [job for job in state.get("review_queue", [])
            if roots.get(job["cluster_id"]) == job["cluster_id"]]


def counts(idx: graph.Index, state: dict) -> dict:
    """The status report can only show counts. Today's new events cannot affect yesterday's score."""
    _, roots = _inventory(idx)
    through = today() - timedelta(days=1)
    return {"candidate_hubs": len(_candidates(state, roots, through)),
            "queued_clusters": len(state.get("review_queue", []))}


def initialize_locked(vault: Vault, idx: graph.Index) -> None:
    """Install/upgrade baseline only. An existing baseline must not swallow external edits."""
    state = organization.load_state(vault)
    if "last_node_locations" not in state:
        state["last_node_locations"], _ = _inventory(idx)
        organization.save_state(vault, state)


def initialize(vault: Vault) -> None:
    with core.mutation_lock(vault):
        initialize_locked(vault, graph.Index(vault))


def install(vault, *, first):
    """Only setup of a new vault or an explicit migration can make the first grant."""
    with core.mutation_lock(vault):
        return _install_locked(vault, first=first)


def _install_locked(vault, *, first):
    review_runner.identity(vault, create=True)
    state = organization.load_state(vault)
    assignment = review_runner.Assignment(vault, state)
    if not first:
        if assignment.role == "unassigned":
            initialize_locked(vault, graph.Index(vault))
        return assignment.report()
    if assignment.role == "unassigned":
        _reconcile(state, graph.Index(vault), today().isoformat(), assignment)
        organization.save_state(vault, state)
        grant = assignment.designate(vault, assignment.local)
    elif assignment.role == "pending" and "snapshot" not in assignment.grant:
        grant = assignment.grant  # Retry just the initial receipt after an interrupted setup.
    else:
        raise ValueError("This vault already has a designated review runner")
    state["activity_heads"] = [grant["rid"]]
    organization.save_state(vault, state)
    return review_runner.status(vault)


def _review_runs(vault, context, through):
    """Group local assignments. Also name those whose last run finished too recently to report."""
    tracked = {r["key"]: cid for cid, r in context.get("reviews", {}).items()}
    if not tracked:
        return [], set()
    rows = growth_ledger.ledger_records(vault)
    days = {r["rid"]: r["daily"]["day"] for r in rows
            if r.get("kind") == "plan" and (r.get("daily") or {}).get("day")}
    grouped, recent = {}, set()
    for row in rows:
        if row.get("review_role") != "organization" or not (effort := row.get("organization_effort")):
            continue
        progress = row["progress"]
        key, = progress["made"] or progress["none"]
        day = days.get(row["manifest"])
        if key not in tracked or not day:
            continue
        if day <= through:
            grouped.setdefault(tracked[key], []).append({**effort, "day": day, "complete": row["ok"]})
        elif row["ok"]:
            recent.add(tracked[key])
    reports = []
    for cluster, runs in grouped.items():
        prior = context["reviews"][cluster]
        runs.sort(key=lambda r: r["day"])
        if runs[0]["day"] == runs[-1]["day"] or runs[-1]["day"] <= prior.get("through", ""):
            continue
        report = {"cluster_id": cluster, "runs": runs[-2:]}
        if len(runs) > 2:
            fields = ("calls", "reads", "split", "merge", "reassign", "moved", "single_reassign",
                      "repeated_route", "timeout", "budget_pause")
            report["totals"] = {k: sum(r.get(k, 0) for r in runs) for k in fields}
            report["totals"].update(runs=len(runs), initial_members=runs[0]["members"],
                                    seconds=round(fsum(r["seconds"] for r in runs), 1))
        reports.append(report)
    return reports, recent


def _memo_path(vault, cluster):
    folder = vault.root / ".osk" / "meta"
    if cluster is None:
        return folder / ".metacontext.md"
    if not re.fullmatch(core.ID_RE, cluster):
        raise ValueError("Invalid top-level hub ID")
    return folder / f"{cluster}.md"


def _read_memo(path):
    return core.read_shared(path) if path.exists() else ""


def _replace_memo(path, text):
    if text:
        nodefile.write_file(path, text.encode("utf-8"))
    else:
        path.unlink(missing_ok=True)


def _save_selection(vault, state, memos):
    """Keep the old memos if a file write or the queue update fails under the lock."""
    changed = {}
    try:
        for cluster, text in memos.items():
            path = _memo_path(vault, cluster)
            old = _read_memo(path)
            if old != text:
                _replace_memo(path, text)
                changed[path] = old
        organization.save_state(vault, state)
    except OSError:
        for path, old in changed.items():
            _replace_memo(path, old)
        raise


# Only review progress travels. Never export local settings, transcripts or unfinished edits.
_PORTABLE = ("activity", "last_node_locations", "review_queue", "meta_context",
             "structure_history", "pending_structure", "plans", "reviews", "coverage", "handoff")


def _not_moving(state):
    if state.get("moves") or any("edits" in p for p in state.get("pending_structure", {}).values()):
        raise ValueError("Finish interrupted moves before transferring shared reviews")


def _notebooks(vault):
    yield None
    for path in _memo_path(vault, None).parent.glob("*.md"):
        if re.fullmatch(core.ID_RE, path.stem):
            yield path.stem


def handoff(vault, *, initial=False, target=None, output=None, source=None):
    """Explicit one-way switch. The grant retires the sender; its receipt enables the receiver."""
    with review_runner.paused(vault):
        if initial:
            return _install_locked(vault, first=True)
        state = organization.load_state(vault)
        assignment = review_runner.Assignment(vault, state)
        if target:
            if assignment.role != "owner" or target == assignment.local or not output:
                raise ValueError("Only the current owner can hand off to another runner with --out")
            if not review_runner.valid_id(target):
                raise ValueError("Use the destination runner_id from growth status")
            output = Path(output).resolve()
            if output.is_relative_to(vault.root.resolve()) or output.exists():
                raise ValueError("Choose a new private file outside the vault for the handoff")
            _not_moving(state)
            _observe(vault, graph.Index(vault), state, assignment)
            data = {"state": {k: state[k] for k in _PORTABLE if k in state},
                    "memos": {key or "global": _read_memo(_memo_path(vault, key)) for key in _notebooks(vault)}}
            payload = json.dumps(data, ensure_ascii=False).encode()
            core.atomic_write(output, payload)
            assignment.designate(vault, target, core.sha256_bytes(payload))
        else:
            payload = Path(source).read_bytes()
            grant = assignment.grant
            if (not grant or grant["target"] != assignment.local
                    or grant.get("snapshot") != core.sha256_bytes(payload)):
                raise ValueError("This handoff does not match the current grant. Check the recipient and sync.")
            if assignment.role == "owner":
                return assignment.report()
            _not_moving(state)
            data = json.loads(payload)
            for key in _PORTABLE:
                state.pop(key, None)
                if key in data["state"]:
                    state[key] = data["state"][key]
            state["activity_heads"] = [grant["rid"]]
            memos = dict.fromkeys(_notebooks(vault), "")
            memos.update({None if key == "global" else key: value for key, value in data["memos"].items()})
            _save_selection(vault, state, memos)
        return {**review_runner.status(vault), "queued": len(state.get("review_queue", [])),
                "unconfirmed": len(state.get("pending_structure", {}))}


def meta_input(vault: Vault, *, title_budget: int = 1600) -> dict:
    """Private input for meta selection. Never put these rows in the daily worker plan."""
    with core.mutation_lock(vault):
        state = organization.load_state(vault)
        # A scan adds events dated today. Only stored activity can qualify through yesterday.
        through = today() - timedelta(days=1)
        context = state.get("meta_context", {})
        # Active work can accompany selection, but never wake the reviewer on its own.
        released = context.get("reviews", {}).keys() - _queued(state)
        assignment = review_runner.Assignment(vault, state)
        if not assignment.incoming and not released and not any(_total_score(days, through) >= THRESHOLD
                                    for days in state.get("activity", {}).values()):
            return {}
        idx = graph.Index(vault)
        roots, through = _observe(vault, idx, state, assignment)
        rows = _candidates(state, roots, through)
        reports, recent = _review_runs(vault, context, through.isoformat())
        # A released review stays only while its last run can still be reported. Otherwise it would
        # wake this scan forever, as when the cluster is gone or the completed run was never recorded.
        ending = recent | {r["cluster_id"] for r in reports if r["runs"][-1]["complete"]}
        stale = {cid for cid in released if cid not in ending or roots.get(cid) != cid}
        for cid in stale:
            del context["reviews"][cid]
        if stale:
            organization.save_state(vault, state)
        reports = [r for r in reports if r["cluster_id"] not in stale and roots.get(r["cluster_id"]) == r["cluster_id"]
                   and (rows or r["runs"][-1]["complete"])]
        if not rows and not reports:
            return {}
        members = {row["hub_id"]: [] for row in rows}
        for nid, hid in state["last_node_locations"].items():
            if hid in members:
                members[hid].append(idx.by_id[nid][0])
        children = {hid: [] for hid in members}
        by_dir = {idx.by_id[hid][0].parent: hid for hid in members}
        for hid in roots:
            path = idx.by_id[hid][0]
            parent = by_dir.get(path.parent.parent)
            if parent:
                children[parent].append({"name": path.stem, "summary": idx.node(path).meta.get("summary", "")})
        for row in rows:
            hid = row["hub_id"]
            path = idx.by_id[hid][0]
            previous = context.get("hubs", {}).get(hid)
            days = state["activity"][hid]
            counts = [n for key, n in days.items() if key <= row["through"]]
            recent = sorted(((str(idx.node(p).meta.get("created", "")), p.stem) for p in members[hid]),
                            reverse=True)
            first = (date.fromisoformat(previous["through"]) + timedelta(days=1)).isoformat() if previous else min(days)
            titles = [name for stamp, name in recent if first <= stamp[:10] <= row["through"]]
            shown, remaining = [], title_budget
            for title in titles:
                if len(title) > remaining:
                    break
                shown.append(title)
                remaining -= len(title)
            row.update(cluster=idx.by_id[row["cluster_id"]][0].stem, path=core.posix_rel(path, vault.root),
                       summary=idx.node(path).meta.get("summary", ""), direct_count=len(members[hid]),
                       created=sum(n["created"] for n in counts), deleted=sum(n["deleted"] for n in counts),
                       children=children[hid], recent_count=len(titles), recent_titles=shown)
        clusters = dict.fromkeys(r["cluster_id"] for r in rows + reports)
        common = _read_memo(_memo_path(vault, None))
        notebooks = {cid: _read_memo(_memo_path(vault, cid)) for cid in clusters}
        return {"candidates": rows, "common": common, "notebooks": notebooks,
                **({"review_runs": reports} if reports else {})}


def select(vault: Vault, offered: list[dict], *, enqueue: list[str], skip: list[str],
           reports=(), memos: dict | None = None) -> None:
    """Apply the meta reviewer's response to the engine's original offer."""
    decisions = enqueue + skip
    if (len(set(decisions)) != len(decisions)
            or not set(decisions) <= {item["cluster_id"] for item in offered}):
        raise ValueError("Only offered clusters may be selected once")
    if not decisions and not reports and not memos:
        return
    with core.mutation_lock(vault):
        state = organization.load_state(vault)
        context = state.setdefault("meta_context", {})
        roots = _reconcile(state, graph.Index(vault), today().isoformat())
        if memos and any(roots.get(cid) != cid for cid in memos if cid is not None):
            raise ValueError("Review is no longer in scope")
        if set(decisions) & _queued(state):
            raise ValueError("Cluster already queued")
        days = state["activity"]
        for item in offered:
            cluster, hub = item["cluster_id"], item["hub_id"]
            if cluster not in decisions:
                continue
            through = date.fromisoformat(item["through"])
            if roots.get(hub) != cluster or _total_score(days.get(hub, {}), through) < THRESHOLD:
                raise ValueError("Hub selection is no longer current")
            context.setdefault("hubs", {})[hub] = {"through": item["through"]}
            if cluster in skip:
                remaining = {d: n for d, n in days[hub].items() if d > item["through"]}
                if remaining:
                    days[hub] = remaining
                else:
                    del days[hub]
        for hid in list(days):
            if roots[hid] in enqueue:
                del days[hid]
        for report in reports:
            cluster = report["cluster_id"]
            last = report["runs"][-1]
            if last["complete"]:
                del context["reviews"][cluster]
            else:
                context["reviews"][cluster]["through"] = last["day"]
        state.setdefault("review_queue", []).extend(
            {"cluster_id": cluster, "key": uuid4().hex} for cluster in enqueue)
        _save_selection(vault, state, memos or {})


def release_locked(state: dict, idx: graph.Index, job: dict) -> dict:
    """Reconcile while still excluded. Caller persists the decision and removal together."""
    roots = _reconcile(state, idx, today().isoformat())
    if job not in state.get("review_queue", []) or roots.get(job["cluster_id"]) != job["cluster_id"]:
        raise ValueError("Organization assignment is no longer active")
    state["review_queue"].remove(job)
    return roots
