"""Apply one structural decision within the assigned cluster under the node mutation lock.

Only unfinished work has a journal. Resume a partial write from the movement
paths and listing deltas. After arrival, only structural evidence matters.
"""
from __future__ import annotations

import json
import re
from collections import Counter

from . import (contract, core, distillation, hub_wiring, layout, node_checks, node_moves, nodefile,
               person_review, placement, scope_memory, write)
from .naming import name_collision, nfc, portable_name_key, title_errors


class Refused(ValueError):
    """The decision does not fit the live vault. Messages contain no node or model text."""


class Correction(Refused):
    """A proposal the current reviewer can fix."""


def fingerprint(key, change):
    return core.sha256_bytes(json.dumps([key, change], sort_keys=True).encode())


def _require(condition, message):
    if not condition:
        raise Refused(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _path(idx, nid):
    hit = idx.by_id.get(nid)
    _require(hit, "Missing structural member")
    return hit[0]


def _check_references(idx, moves, patches):
    """Name the affected move without exposing an incoming reference from another cluster."""
    moved = {idx.vault.root / m["from"]: m["id"] for m in moves}
    folders = {p.parent: nid for p, nid in moved.items() if placement.is_hub(p)}

    def check(node):
        for _, ref in node.references():
            if "/" in ref and (hit := idx.locate(ref.split("#", 1)[0].strip())):
                path = hit[0]
                nid = moved.get(path) or next((folders[p] for p in path.parents if p in folders), None)
                if nid:
                    raise Correction(f"A path link would break. Leave {nid} in place or defer.")

    for path, _ in idx.nodes.values():
        node = idx.node(path)
        if patch := patches.get(node.id):
            node = contract.Node(path, node.meta, patch["body"])
        check(node)
    for path in scope_memory.sm_dir(idx.vault).glob("*.md"):
        check(contract.Node(path, {}, path.read_text(encoding="utf-8")))


def _link_paths(idx, paths):
    return {nfc(p.stem): (p, core.posix_rel(p, idx.vault.root)) for p in paths}


def _strip(idx, hub, departing):
    paths = _link_paths(idx, departing)
    body, _ = hub_wiring.strip_bare_hub_lines(hub.body, idx.vault, set(paths).union(departing.values()), paths)
    return body


def _append(path, body, titles):
    result = write.add_hub_links(body, titles)
    if titles and not set(titles) <= set(contract.Node(path, {}, result).wikilinks()):
        raise Correction("These listings cannot be read as links. Revise the title or defer.")
    return result


def _listing(idx, hub, drop, add):
    """Edit plain listings only. Never erase a prose reference to force a move."""
    body = _strip(idx, hub, drop)
    node = contract.Node(hub.path, hub.meta, body)
    # Count both live links and links to the future path under one destination.
    planned = _link_paths(idx, add.values())
    retained = Counter()
    for ref in node.wikilinks():
        if hit := idx.locate(ref):
            if hit[0] in drop:
                raise Correction("An annotated listing cannot be removed automatically. Leave it in place.")
            if hit[0] in add:
                retained[add[hit[0]]] += 1
        else:
            stem = nodefile.match_old_path(idx.vault, ref, planned) if "/" in ref else nfc(ref)
            if stem in planned:
                retained[planned[stem][0]] += 1
    if any(count > 1 for count in retained.values()):
        raise Correction("A destination would list a member twice. Choose another destination or defer.")
    return _append(hub.path, body, [p.stem for p in add.values() if p not in retained])


def _new_branch(idx, source, branch, event, seen):
    _require(isinstance(branch, dict) and set(branch) == {"title", "summary", "reason", "moved_ids"}
             and all(_text(branch[k]) for k in ("title", "summary", "reason")), "Invalid split branch")
    title = nfc(branch["title"])
    if title_errors(title) or portable_name_key(title) in seen:
        raise Correction(f"Choose a unique title without slashes or colons for branch {len(event['results']) + 1}.")
    folder = source.parent / title
    if existing := name_collision(source.parent, title, suffix=None, unique=True):
        # A previous merge can leave only file-manager metadata in this directory.
        if (existing != title or placement.note_directory(idx.vault, folder) != folder
                or any(layout.is_data(p) for p in folder.iterdir())):
            raise Correction("This branch title is already in use. Choose another title.")
    if placement.space_of(idx.vault, source)[0] == "person":
        _require(not title.endswith("-law") and title not in (person_review.PORTRAIT, person_review.PORTRAIT_MARKED),
                 "Reserved profile title")
    seen.add(portable_name_key(title))
    new = dict(branch, title=title, hub_id=core.new_node_id())
    event["results"].append(new)
    return new, folder


def _drafter(model):
    if match := re.fullmatch(r"claude-([a-z]+-\d+)-(\d+)(?:-\d{8})?", model):
        return ".".join(match.groups())
    if model == "unknown" or model.startswith("claude-") or not re.fullmatch(core.DRAFTER_RE, model):
        return "agent"
    return model


def _creation(vault, folder, branch, event, titles):
    return dict(title=branch["title"], summary=branch["summary"],
                body=_append(folder / (branch["title"] + ".md"), "# " + branch["title"], titles),
                drafter=_drafter(event["model"]), space=core.posix_rel(folder, vault.root),
                _identity={"id": branch["hub_id"], "created": event["at"]})


def plan(idx, job, before, tree, change, model, *, interrupted=None):
    """Compile the direct deltas. Nothing here writes to the graph or the queue."""
    vault = idx.vault
    _require(isinstance(change, dict) and _text(change.get("reason")), "Missing structural rationale")
    kind, hid = change.get("kind"), change.get("hub_id")
    fields = {"kind", "hub_id", "reason"}
    if kind == "split":
        fields.add("results")
    elif kind in ("merge", "reassign"):
        fields.update(("target_id", "moved_ids"))
        if kind == "merge":
            fields.add("retire")
    else:
        raise ValueError("Unknown structural action")
    _require(set(change) == fields and _text(hid), "Invalid structural proposal")
    current = {h["hub_id"]: h for h in tree}
    shown = {h["hub_id"]: h for h in before["tree"]}

    def hub(nid):
        _require(_text(nid) and nid in current and current[nid] == shown.get(nid),
                 "Unknown or changed review hub")
        return _path(idx, nid)

    source = hub(hid)
    direct = {i["id"] for i in current[hid]["items"]}
    carried = {}
    if interrupted:
        # A revised merge must account for every earlier move, even those already at the destination.
        old = interrupted["event"]
        _require(kind == old["kind"] == "merge" and hid == old["hub_id"]
                 and change["target_id"] == old["target_id"], "Cannot redirect an interrupted merge")
        carried = {m["id"]: m for m in interrupted["moves"] if m["id"] != hid}
        direct.update(carried)
    event = dict(change, id=before["next_id"], at=core.now_kst(), model=model,
                 request_hash=fingerprint(job["key"], change))
    targets = []
    if kind == "split":
        _require(isinstance(change["results"], list) and change["results"], "Empty split")
        event["results"] = []
        seen = set()
        for branch in change["results"]:
            new, folder = _new_branch(idx, source, branch, event, seen)
            targets.append((new["hub_id"], folder, new))
    else:
        target = hub(change["target_id"])
        _require(source != target, "Source and destination are identical")
        targets.append((change["target_id"], target.parent, change))

    moves, edits, expected = [], {}, {}

    def edit(nid, *, drop=(), add=()):
        if nid not in expected:
            expected[nid] = {i["id"] for i in current[nid]["items"]} if nid in current else set()
        expected[nid].difference_update(drop)
        expected[nid].update(add)
        if nid in current:
            row = edits.setdefault(nid, {"drop": [], "add": []})
            row["drop"].extend(drop)
            row["add"].extend(add)

    def move(nid, dest):
        src = _path(idx, nid)
        moves.append({"id": nid, "from": core.posix_rel(src, vault.root), "to": core.posix_rel(dest, vault.root)})

    moved = set()
    for dest_id, folder, spec in targets:
        ids = spec["moved_ids"]
        _require(isinstance(ids, list) and (ids or kind == "merge") and all(_text(n) for n in ids)
                 and len(ids) == len(set(ids)) and set(ids) <= direct - moved,
                 "Duplicate, missing or misplaced member")
        moved.update(ids)
        for nid in ids:
            if nid in carried:
                moves.append(carried[nid])
            else:
                move(nid, node_moves.review_target(_path(idx, nid), folder))
        edit(dest_id, add=ids)
        if kind == "split":
            edit(hid, add=[dest_id])

    if kind == "merge":
        _require(hid != job["cluster_id"] and direct == moved, "Must merge a whole child hub")
        parent_path = placement.hub_file(source.parent.parent)
        _require(parent_path, "Retiring hub has no parent")
        parent = hub(idx.node(parent_path).id)
        _require(target == parent or target.parent.parent == source.parent.parent,
                 "Merge into the parent or a sibling")
        children = {_path(idx, n): n for n in direct}
        parent_id = idx.node(parent).id
        if change["retire"] == "note":
            dest = node_moves.review_target(source, target.parent, demote=True)
            if target != parent:
                edit(parent_id, drop=[hid])
            edit(change["target_id"], add=[hid])
        else:
            _require(change["retire"] == "archive", "Specify note or archive")
            if (_strip(idx, idx.node(source), children).strip() not in ("", "# " + source.stem)
                    or any(idx.node(source).edges(k) for k in contract.PREDICATES)):
                raise Correction("This hub contains information to preserve. Retain the entrance as a note.")
            dest = node_moves.archive_target(vault, hid, source)
            event["archive"] = core.posix_rel(dest, vault.root)
            edit(parent_id, drop=[hid])
        move(hid, dest)
    else:
        _require(kind != "split" or len(targets) > 1 or moved != direct, "Wrapping a hub is not a split")
        edit(hid, drop=sorted(moved))

    _require(not distillation.pending_for_nodes(vault, moved | set(edits) | {hid}, idx),
             "Finish pending distillation before structural review")
    pending = {"event": event, "moves": moves, "edits": edits,
               "expected": {k: sorted(v) for k, v in expected.items()}}
    if "archive" in event:
        pending["archive_hash"] = core.sha256_file(source)
    return pending


def _entrance(idx, event):
    destination = event.get("target_id", event["hub_id"])
    if destination not in idx.by_id:
        return False
    hub = _path(idx, destination)
    if len(hub.relative_to(idx.vault.root).parts) <= 3:
        return True
    try:
        write.node_placement(idx.vault, hub, idx)
    except write.WriteError:
        return False
    return True


def locate(idx, pending, tree, added=()):
    """Which recorded items arrived. Refuse a journal that no longer describes the live vault."""
    root, event = idx.vault.root, pending["event"]
    if not _entrance(idx, event):
        raise Correction("The destination is unreachable. Choose another destination or defer.")
    known = {h["hub_id"] for h in tree} | {b["hub_id"] for b in event.get("results", [])}
    _require(pending["expected"].keys() <= known, "Structural change left the assigned cluster")
    if event["kind"] == "merge":
        paths = {m["id"]: root / m["from"] for m in pending["moves"]}
        source = paths.pop(event["hub_id"])
        # A note may have arrived since an interrupted merge. Never leave it without a hub.
        accounted = {p.parent if placement.is_hub(p) else p
                     for p in [*paths.values(), *(_path(idx, n) for n in added)]}
        if source.parent.exists():
            contents = {p for p in source.parent.iterdir() if layout.is_data(p)}
            if not contents <= accounted | {source}:
                raise Correction("Other files remain in this folder. Keep the hub or defer.")
    arrived = set()
    for item in pending["moves"]:
        nid, src, target = item["id"], root / item["from"], root / item["to"]
        if target.is_file():
            archive = item["to"] == event.get("archive")
            _require(not src.exists() and (archive or _path(idx, nid) == target), "Ambiguous arrival")
            arrived.add(nid)
        else:
            _require(_path(idx, nid) == src, "Unconfirmed move has a different origin")
    return arrived


def prepare(idx, pending, tree):
    """Build this attempt from current bytes. Only the listing deltas survive an interruption."""
    vault, event = idx.vault, pending["event"]
    arrived = locate(idx, pending, tree)
    branches = event.get("results", [])
    new = {b["hub_id"] for b in branches}
    folders = {hid: _path(idx, hid).parent for hid in pending["expected"].keys() - new}
    paths = {m["id"]: vault.root / m["from"] for m in pending["moves"]}
    creates = []
    edits = pending["edits"].copy()
    for branch in branches:
        bid, title = branch["hub_id"], branch["title"]
        folder = folders[bid] = folders[event["hub_id"]] / title
        paths[bid] = folder / (title + ".md")
        if bid in idx.by_id:
            _require(_path(idx, bid) == paths[bid], "Split destination changed")
            edits[bid] = {"drop": [], "add": branch["moved_ids"]}
            continue
        args = _creation(vault, folder, branch, event, [paths[i].stem for i in branch["moved_ids"]])
        try:
            write.check_new_hub(idx, **args)
        except write.WriteError as exc:
            raise Correction("Cannot create a branch. Choose a unique title and a summary of up to 80 characters.") from exc
        creates.append(args)

    owners = {n: folders[hid] for hid, ids in pending["expected"].items() for n in ids}
    remaining, arrivals = [], {}
    for item in pending["moves"]:
        nid = item["id"]
        src, target = paths[nid], vault.root / item["to"]
        arrivals[nid] = target
        archive = item["to"] == event.get("archive")
        if not archive:
            folder = target.parent.parent if placement.is_hub(target) else target.parent
            _require(owners.get(nid) == folder, "Destination changed during recovery")
        if nid in arrived:
            paths[nid] = target
            continue
        if archive:
            _require(core.sha256_file(src) == pending["archive_hash"], "Retiring index changed")
            try:
                checked = node_moves.review_archive(idx, src, placement.hub_file(src.parent.parent))
            except write.WriteError as exc:
                raise Correction("This entrance cannot be archived. Retain it as a note or defer.") from exc
            _require(checked == target, "Archive changed")
        else:
            # First application and recovery share the same live permissions and placement checks.
            demote = placement.is_hub(src) and not placement.is_hub(target)
            try:
                checked = node_moves.check_review_move(idx, src, folder, demote=demote)
            except write.WriteError as exc:
                raise Correction(f"Move {nid} is not allowed. Check protection and destination or defer.") from exc
            _require(checked == target, "Move destination changed")
        remaining.append(item)

    patches = {}
    for nid, action in edits.items():
        path = _path(idx, nid)
        raw = path.read_bytes()
        node = contract.parse_bytes(path, raw)
        _require(node.id == nid, "Hub changed during review")
        add = {paths[i]: arrivals.get(i, paths[i]) for i in action["add"]}
        body = _listing(idx, node, {paths[i]: i for i in action["drop"]}, add)
        if body != node.body:
            _, errors = node_checks.validate_render(vault, path, node.meta, body, idx, node.body)
            if errors:
                raise Correction("An existing hub cannot be edited safely. Leave it unchanged or defer.")
            patches[nid] = {"before": core.sha256_bytes(raw), "body": body}
    if remaining:
        _check_references(idx, remaining, patches)
    return creates, patches, remaining


def execute(idx, pending, creates, patches, remaining):
    vault = idx.vault
    event = pending["event"]
    for args in creates:
        write.create_node_locked(vault, **args, _idx=idx)
    for nid, patch in patches.items():
        write.update_node_locked(vault, _path(idx, nid).stem, body=patch["body"], expect_hash=patch["before"], _idx=idx)
    for item in remaining:
        src, target = vault.root / item["from"], vault.root / item["to"]
        if item["to"] == event.get("archive"):
            node_moves.archive_hub_locked(vault, src, target)
        else:
            node_moves.review_move_locked(idx, src, target)
    if event["kind"] == "merge":
        old_dir = (vault.root / pending["moves"][-1]["from"]).parent
        # Preserve file-manager metadata in place. The absence of the hub closes the cluster.
        if old_dir.exists() and not any(old_dir.iterdir()):
            old_dir.rmdir()


def matches(idx, pending, tree) -> bool:
    """Compare the decision with live membership and navigation, independent of prose edits."""
    event = pending["event"]
    source = event["hub_id"]
    actual = {h["hub_id"]: {i["id"] for i in h["items"]} for h in tree}
    branches = event.get("results", [])
    moved = {n for part in branches or [event] for n in part["moved_ids"]}
    if not _entrance(idx, event) or not moved <= idx.by_id.keys():
        return False
    changed = moved | {r["hub_id"] for r in branches}
    if event["kind"] == "merge":
        if source in actual:
            return False
        if "archive" in event:
            target = idx.vault.root / event["archive"]
            if source in idx.by_id or not target.is_file() or core.sha256_file(target) != pending["archive_hash"]:
                return False
        else:
            changed.add(source)
    for hid, expected in pending["expected"].items():
        # Untouched siblings can be added or deleted. A move of a surviving sibling is unexpected.
        required = changed.intersection(expected)
        if hid not in actual or not (required | set(expected).intersection(idx.by_id)) <= actual[hid]:
            return False
        links = Counter(nodefile.linked_paths(idx, idx.node(_path(idx, hid))))
        if any(links[_path(idx, n)] != 1 for n in required):
            return False
        if hid == source and any(_path(idx, n) in links for n in moved):
            return False
    return True
