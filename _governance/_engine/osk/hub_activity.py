"""Organization activity in this checkout. Only ordinary creations and deletions count."""
from __future__ import annotations

import random
import re
from datetime import date, datetime, timedelta
from math import fsum, sqrt
from pathlib import Path
from uuid import uuid4

from . import core, graph, growth_ledger, growth_ops, nodefile, organization, person_review, placement, review_runner
from .vault import Vault

THRESHOLD = 7
OVERVIEW_CLUSTERS = 3
OVERVIEW_INTERVAL = timedelta(days=7)
UNDECIDED_WAIT = timedelta(days=7)
# ponytail: characters, not tokens. From past runs, Hangul alone would be about 225k tokens in Codex
# (272k context) and 380k in Claude (1M).
OVERVIEW_BUDGET = 250_000


class StaleAssignment(ValueError):
    """The assignment was valid when offered but is no longer current."""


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
        if not review_runner.shared(vault):
            return {}   # the designated checkout sees this write when it next compares the files
        state = organization.load_state(vault)
        last = state.get("last_node_locations")
        kind = placement.space_of(vault, path)
        profile = _profile(vault) if kind[0] == "person" else None
        hub = None
        if _included(kind, path, profile) and not placement.is_hub(path):
            parent = placement.hub_file(path.parent)
            if parent:
                hub = idx.node(parent).id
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
        growth_ops.observe_locked(vault, [("activity", "organization", "save.activity_write_failed")])
        return {"activity_warning": str(exc)}
    return {}


def _inventory(idx):
    """Track excluded IDs too, so a role change or a transit move cannot create activity."""
    idx.require_review_inventory("Hub activity")
    vault = idx.vault
    profile = _profile(vault)
    locations, members, hubs = {}, {}, {}
    for path, kind in idx.nodes.values():
        if kind[0] not in ("scope", "domain", "person", "workbench-transit"):
            continue
        nid = idx.node(path).id
        # A hub's ID also names its memo and its job, so the format matters there.
        if not nid or (placement.is_hub(path) and not re.fullmatch(core.ID_RE, nid)):
            continue  # Nothing to track until repair. `doctor --vault` reports the field.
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


def _reconcile(state, idx, day):
    locations, roots = _inventory(idx)
    previous = state.get("last_node_locations")
    queued = _queued(state)
    if previous is not None:
        for event, source, other in (("created", locations, previous), ("deleted", previous, locations)):
            for nid in source.keys() - other.keys():
                hub = source[nid]
                if hub in roots and roots[hub] not in queued:
                    _add(state, hub, day, event)
    state.update(last_node_locations=locations, last_hub_clusters=roots)
    # A retired hub no longer competes for selection. Queued roots cover all descendants.
    state["activity"] = {h: counts for h, counts in state.get("activity", {}).items()
                         if h in roots and roots[h] not in queued}
    return roots


def _candidates(state, roots, through):
    queued = _queued(state)
    return [{"cluster_id": roots[hid], "hub_id": hid, "through": through.isoformat()}
            for hid, days in sorted(state.get("activity", {}).items())
            if hid in roots and roots[hid] not in queued and _total_score(days, through) >= THRESHOLD]


def _observe(vault, idx, state):
    day = today()
    previous = state.get("last_node_locations"), state.get("last_hub_clusters")
    old_hubs = set(state.get("activity", {}))
    roots = _reconcile(state, idx, day.isoformat())
    if previous != (state["last_node_locations"], roots) or old_hubs != state["activity"].keys():
        organization.save_state(vault, state)
    growth_ops.observe_locked(vault, [("activity", "organization", None)])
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
        state["last_node_locations"], state["last_hub_clusters"] = _inventory(idx)
        organization.save_state(vault, state)


def install(vault, *, first):
    """Setup of a new vault designates its first checkout. Joining one never does."""
    with core.mutation_lock(vault):
        review_runner.identity(vault, create=True)
        if review_runner.status(vault)["role"] == "unassigned":
            if first:
                return _designate_locked(vault)
            initialize_locked(vault, graph.Index(vault))
        return review_runner.status(vault)


def take_over(vault):
    """The user chose this checkout for shared reviews. It starts from its own progress and the current notes."""
    with core.mutation_lock(vault):
        runner = review_runner.status(vault)
        return runner if runner["role"] == "owner" else _designate_locked(vault)


def _designate_locked(vault):
    """Save what this checkout has observed first. An interrupted designation can then simply run again."""
    state = organization.load_state(vault)
    _reconcile(state, graph.Index(vault), today().isoformat())
    organization.save_state(vault, state)
    review_runner.designate(vault)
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
    return folder / f".{cluster}.md"


def _notebook(vault, cluster):
    path = _memo_path(vault, cluster)
    old = path.with_name(path.name[1:])  # v7.3.0
    if old.is_file():
        if path.exists():
            raise ValueError(f"Two meta notebooks for {cluster}")
        old.rename(path)
    return _read_memo(path)


def open_notebook(idx, name):
    """One memo on demand during an overview. Notes and lower hubs stay closed."""
    _, roots = _inventory(idx)
    hit = idx.by_id.get(name) or idx.nodes.get(name)
    cid = idx.node(hit[0]).id if hit else None
    if cid is None or roots.get(cid) != cid:
        raise ValueError("Only a top-level hub in the overview has a notebook")
    return {"name": hit[0].stem, "notebook": _read_memo(_memo_path(idx.vault, cid))}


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
    except (OSError, ValueError):  # ValueError for text that UTF-8 cannot hold.
        for path, old in changed.items():
            _replace_memo(path, old)
        raise


def _summary(idx, path):
    """Always text. YAML reads an unquoted date as a date, which JSON cannot carry."""
    return str(idx.node(path).meta.get("summary") or "")


def _overview_due(state):
    context = state.get("meta_context", {})
    last = context.get("overview")
    # An unfinished attempt waits just as long. Ordinary selection continues without it.
    tried = context.get("overview_tried") or (last and last["at"])
    if tried and datetime.fromisoformat(core.now_iso()) - datetime.fromisoformat(tried) < OVERVIEW_INTERVAL:
        return False
    history = state.get("structure_history", ())
    start = last["history_size"] if last else 0
    changed = {e["cluster_id"] for e in history[start:] if e.get("cluster_id")
               and e["kind"] in ("split", "merge", "reassign") and not e.get("from_overview")}
    return len(changed) >= OVERVIEW_CLUSTERS


def mark_overview(vault: Vault, *, started: bool) -> None:
    """Note an attempt before the call, so that one cut off half-way waits as well. Take it back only if
    the model did nothing. An accepted answer replaces it."""
    with core.mutation_lock(vault):
        state = organization.load_state(vault)
        context = state.setdefault("meta_context", {})
        if started:
            context["overview_tried"] = core.now_iso()
        else:
            context.pop("overview_tried", None)
        organization.save_state(vault, state)


def _list_notes(hubs, notes, start, end, budget):
    """Fit every title before any summary, most recently edited first. Count the titles left out."""
    budget -= len(str(hubs))
    listed = []
    for updated, title, summary, hid in sorted(notes, reverse=True):
        note = [title, "", updated[:10]] if start <= updated[:10] <= end else [title, ""]
        budget -= len(str(note))
        if budget < 0:
            hubs[hid]["unlisted"] = hubs[hid].get("unlisted", 0) + 1
        else:
            hubs[hid]["notes"].append(note)
            listed.append((note, summary))
    for note, summary in listed:
        budget -= len(summary)
        if budget < 0:
            break
        note[1] = summary


def _overview(idx, state, roots, through):
    """A current map, with recent changes for context. No trigger data or judgment text."""
    if not any(h in roots for h in state["last_node_locations"].values()):
        return None
    start, end = (through - timedelta(days=6)).isoformat(), through.isoformat()
    queued = _queued(state)
    folders = {idx.by_id[hid][0].parent: hid for hid in roots}
    hubs = {}
    for folder, hid in folders.items():
        path, kind = idx.by_id[hid]
        hub = {"title": path.stem, "summary": _summary(idx, path), "notes": []}
        if hid == roots[hid]:
            hub.update(space=kind[0], queued=hid in queued)
            scope = folder.name if kind[0] == "scope" else core.posix_rel(folder, idx.vault.root)
            if review := state["reviews"].get(scope):
                hub["review"] = [review["outcome"], review["at"][:10]]
        else:
            hub["parent"] = folders.get(folder.parent, roots[hid])
        counts = [n for d, n in state["activity"].get(hid, {}).items() if start <= d <= end]
        if counts:
            hub.update(created=sum(n["created"] for n in counts), deleted=sum(n["deleted"] for n in counts))
        hubs[hid] = hub
    for event in state.get("structure_history", ()):
        # Every review ends by keeping the top hub. That must not hide what it changed.
        day = event["at"][:10]
        mark = {"kept": day} if event["kind"] == "keep" else {"changed": [event["kind"], day]}
        parts = event.get("results") or [event]
        for hid in (event["hub_id"], event.get("target_id"), *(p["hub_id"] for p in parts),
                    *(m for p in parts for m in p.get("moved_ids", ()))):
            if hid in hubs:
                hubs[hid].update(mark)
    notes = []
    for nid, hid in state["last_node_locations"].items():
        if hid in hubs:
            path = idx.by_id[nid][0]
            notes.append((str(idx.node(path).meta.get("updated", "")), path.stem, _summary(idx, path), hid))
    _list_notes(hubs, notes, start, end, OVERVIEW_BUDGET)
    return {"hubs": hubs, "previous": state.get("meta_context", {}).get("overview", {}).get("report")}


def _available(overview):
    return {hid for hid, hub in overview["hubs"].items() if hub.get("queued") is False}


def choices(offered, overview):
    """Clusters that may be skipped, and clusters that may be enqueued."""
    candidates = {item["cluster_id"] for item in offered}
    return candidates, candidates | (_available(overview) if overview else set())


def _seen(state, roots):
    """Clusters already queued, selected or kept. One of their hubs is enough."""
    hubs = (_queued(state) | state.get("meta_context", {}).get("hubs", {}).keys()
            | {e["hub_id"] for e in state.get("structure_history", ()) if e["kind"] == "keep"})
    return {roots.get(h) for h in hubs}


def _initial_roots(state, roots, through):
    """Clusters with notes that await their first look. Activity brings a cluster up by itself."""
    eligible = {roots[h] for h in state.get("last_node_locations", {}).values() if h in roots}
    # Asking again the next day would show much the same titles.
    since = (through - UNDECIDED_WAIT).isoformat()
    waiting = {c for c, day in state.get("meta_context", {}).get("undecided", {}).items() if day > since}
    return eligible - _seen(state, roots) - waiting - {roots.get(h) for h in state.get("activity", {})}


def _sample(titles, budget):
    shown = []
    for title in titles:
        if len(title) > budget:
            break
        shown.append(title)
        budget -= len(title)
    return shown


def _initial_candidate(idx, state, roots, through, budget):
    eligible = _initial_roots(state, roots, through)
    if not eligible:
        return None
    # An undecided cluster goes behind the others.
    undecided = state.get("meta_context", {}).get("undecided", {})
    cid = min(eligible, key=lambda c: (undecided.get(c, ""), c))
    titles = sorted(idx.by_id[n][0].stem for n, h in state["last_node_locations"].items() if roots.get(h) == cid)
    # Names in order often share one topic. Shuffle before cutting, and show others on a later day.
    random.Random(f"{cid} {through}").shuffle(titles)
    return {"cluster_id": cid, "hub_id": cid, "through": through.isoformat(), "initial": True,
            "member_count": len(titles), "sample_titles": _sample(titles, budget)}


def meta_input(vault: Vault, *, title_budget: int = 1600) -> dict:
    """Private input for meta selection. Never put these rows in the daily worker plan."""
    with core.mutation_lock(vault):
        state = organization.load_state(vault)
        # A scan adds events dated today. Only stored activity can qualify through yesterday.
        through = today() - timedelta(days=1)
        context = state.get("meta_context", {})
        due = _overview_due(state)
        unseen = _initial_roots(state, state.get("last_hub_clusters", {}), through)
        if not due and not unseen and not any(_total_score(days, through) >= THRESHOLD
                                             for days in state.get("activity", {}).values()):
            return {}
        idx = graph.Index(vault)
        roots, through = _observe(vault, idx, state)
        rows = _candidates(state, roots, through)
        if initial := _initial_candidate(idx, state, roots, through, title_budget):
            rows.append(initial)
        overview = _overview(idx, state, roots, through) if due else None
        if not rows and not overview:
            return {}
        # Inspect prior work only when there is a decision to make.
        released = context.get("reviews", {}).keys() - _queued(state)
        reports, recent = _review_runs(vault, context, through.isoformat())
        # Forget vanished or unrecorded jobs, retaining completions too recent to report.
        ending = recent | {r["cluster_id"] for r in reports if r["runs"][-1]["complete"]}
        stale = {cid for cid in released if cid not in ending or roots.get(cid) != cid}
        for cid in stale:
            del context["reviews"][cid]
        if stale:
            organization.save_state(vault, state)
        reports = [r for r in reports if r["cluster_id"] not in stale and roots.get(r["cluster_id"]) == r["cluster_id"]]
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
                children[parent].append({"name": path.stem, "summary": _summary(idx, path)})
        for row in rows:
            hid = row["hub_id"]
            path = idx.by_id[hid][0]
            row.update(cluster=idx.by_id[row["cluster_id"]][0].stem, path=core.posix_rel(path, vault.root),
                       summary=_summary(idx, path), direct_count=len(members[hid]),
                       children=children[hid])
            if row.get("initial"):
                continue
            previous = context.get("hubs", {}).get(hid)
            days = state["activity"][hid]
            counts = [n for key, n in days.items() if key <= row["through"]]
            recent = sorted(((str(idx.node(p).meta.get("created", "")), p.stem) for p in members[hid]),
                            reverse=True)
            first = (date.fromisoformat(previous["through"]) + timedelta(days=1)).isoformat() if previous else min(days)
            titles = [name for stamp, name in recent if first <= stamp[:10] <= row["through"]]
            row.update(created=sum(n["created"] for n in counts), deleted=sum(n["deleted"] for n in counts),
                       recent_count=len(titles), recent_titles=_sample(titles, title_budget))
        clusters = dict.fromkeys(r["cluster_id"] for r in rows + reports)
        common = _read_memo(_memo_path(vault, None))
        notebooks = {cid: _notebook(vault, cid) for cid in clusters}
        data = {"candidates": rows, "common": common, "notebooks": notebooks}
        if overview:
            # Rewriting every memo would make the answer as long as the vault is wide. Only say which exist.
            for cid, hub in overview["hubs"].items():
                if "queued" in hub and cid not in clusters and (note := _notebook(vault, cid)):
                    hub["notebook"] = len(note)
            data.update(overview=overview, history_size=len(state["structure_history"]))
        if reports:
            data["review_runs"] = reports
        return data


def select(vault: Vault, offered: list[dict], *, enqueue: list[str], skip: list[str],
           reports=(), memos: dict | None = None, overview=None, overview_report=None, history_size=None) -> None:
    """Apply the meta reviewer's response to the engine's original offer."""
    decisions = enqueue + skip
    candidates, allowed = choices(offered, overview)
    if len(set(decisions)) != len(decisions) or not set(skip) <= candidates or not set(enqueue) <= allowed:
        raise ValueError("Only offered clusters may be selected once")
    if not decisions and not reports and not memos and not overview:
        return
    with core.mutation_lock(vault):
        state = organization.load_state(vault)
        context = state.setdefault("meta_context", {})
        roots = _reconcile(state, graph.Index(vault), today().isoformat())
        if memos and any(roots.get(cid) != cid for cid in memos if cid is not None):
            raise StaleAssignment("Review is no longer in scope")
        if set(decisions) & _queued(state):
            raise StaleAssignment("Cluster already queued")
        if overview:
            if (history_size <= context.get("overview", {}).get("history_size", 0)
                    or any(roots.get(cid) != cid for cid in enqueue)):
                raise StaleAssignment("Overview is no longer current")
            context["overview"] = {"at": core.now_iso(), "history_size": history_size, "report": overview_report}
            context.pop("overview_tried", None)
        days = state["activity"]
        for item in offered:
            cluster, hub = item["cluster_id"], item["hub_id"]
            if cluster not in decisions:
                if item.get("initial"):
                    context.setdefault("undecided", {})[cluster] = item["through"]
                continue
            through = date.fromisoformat(item["through"])
            # Notes that arrive after an initial offer count toward later activity. This decision stands.
            eligible = (cluster not in _seen(state, roots) if item.get("initial") else
                        _total_score(days.get(hub, {}), through) >= THRESHOLD)
            if roots.get(hub) != cluster or not eligible:
                raise StaleAssignment("Hub selection is no longer current")
            context.setdefault("hubs", {})[hub] = {"through": item["through"]}
            if cluster in skip and not item.get("initial"):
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
        queue = state.setdefault("review_queue", [])
        for cluster in enqueue:
            job = {"cluster_id": cluster, "key": uuid4().hex}
            if cluster not in candidates:
                job["from_overview"] = True
            queue.append(job)
        _save_selection(vault, state, memos or {})


def release_locked(state: dict, idx: graph.Index, job: dict) -> dict:
    """Reconcile while still excluded. Caller persists the decision and removal together."""
    roots = _reconcile(state, idx, today().isoformat())
    if job not in state.get("review_queue", []) or roots.get(job["cluster_id"]) != job["cluster_id"]:
        raise StaleAssignment("Organization assignment is no longer active")
    state["review_queue"].remove(job)
    return roots
