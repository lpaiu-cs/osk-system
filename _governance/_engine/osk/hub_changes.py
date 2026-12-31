"""Apply one structural decision within the assigned cluster under the node mutation lock.

Only unfinished work has a journal. Resume a partial write from the movement
paths and listing deltas. After arrival, only structural evidence matters.
"""
from __future__ import annotations

import json
import re

from . import (contract, core, distillation, hub_wiring, node_checks, node_moves, nodefile,
               person_review, placement, write)
from .naming import name_collision, nfc, portable_name_key, title_errors


class Correction(ValueError):
    """A proposal the current reviewer can fix. Messages contain no node or model text."""


def fingerprint(key, change):
    return core.sha256_bytes(json.dumps([key, change], sort_keys=True).encode())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _path(idx, nid):
    hit = idx.by_id.get(nid)
    _require(hit, "Missing structural member")
    return hit[0]


def _links(idx, node):
    return [hit[0] for ref in node.wikilinks() if (hit := idx.locate(ref))]


def _check_references(idx, moves, patches):
    """ID and title links survive moves. Decline path links that would become dangling."""
    moved = {idx.vault.root / m["from"] for m in moves}
    folders = {p.parent for p in moved if placement.is_hub(p)}
    for path, _ in idx.nodes.values():
        node = idx.node(path)
        if patch := patches.get(node.id):
            node = contract.Node(path, node.meta, patch["body"])
        for _, ref in node.references():
            if "/" in ref and (hit := idx.locate(ref.split("#", 1)[0].strip())):
                if hit[0] in moved or not folders.isdisjoint(hit[0].parents):
                    raise Correction("A path link would break. Leave this move out or defer it.")


def _link_paths(idx, paths):
    return {nfc(p.stem): (p, core.posix_rel(p, idx.vault.root)) for p in paths}


def _strip(idx, hub, departing):
    paths = _link_paths(idx, departing)
    body, _ = hub_wiring.strip_bare_hub_lines(hub.body, idx.vault, set(paths), paths)
    return body


def _listing(idx, hub, drop, add):
    """Edit plain listings only. Never erase a prose reference to force a move."""
    body = _strip(idx, hub, drop)
    node = contract.Node(hub.path, hub.meta, body)
    retained = _links(idx, node)
    # A link to a new branch can already exist, even though the index cannot resolve it yet.
    planned = _link_paths(idx, (p for p in add if not p.exists()))
    if planned:
        for ref in node.wikilinks():
            stem = nodefile.match_old_path(idx.vault, ref, planned) if "/" in ref else nfc(ref)
            if stem in planned:
                retained.append(planned[stem][0])
    if set(drop).intersection(retained):
        raise Correction("An annotated listing cannot be removed automatically. Leave it in place.")
    _require(all(retained.count(p) <= 1 for p in add), "Duplicate destination listing")
    return write.add_hub_links(body, [p.stem for p in add if p not in retained])


def _new_branch(idx, source, branch, event, seen):
    _require(isinstance(branch, dict) and set(branch) == {"title", "summary", "reason", "moved_ids"}
             and all(_text(branch[k]) for k in ("title", "summary", "reason")), "Invalid split branch")
    title = nfc(branch["title"])
    _require(not title_errors(title) and portable_name_key(title) not in seen
             and not name_collision(source.parent, title, suffix=None), "Invalid or occupied hub title")
    if placement.space_of(idx.vault, source)[0] == "person":
        _require(not title.endswith("-law") and title not in (person_review.PORTRAIT, person_review.PORTRAIT_MARKED),
                 "Reserved profile title")
    seen.add(portable_name_key(title))
    new = dict(branch, title=title, hub_id=core.new_node_id())
    event["results"].append(new)
    return new, source.parent / title


def _drafter(model):
    if match := re.fullmatch(r"claude-([a-z]+-\d+)-(\d+)(?:-\d{8})?", model):
        return ".".join(match.groups())
    if model == "unknown" or model.startswith("claude-") or not re.fullmatch(core.DRAFTER_RE, model):
        return "agent"
    return model


def _creation(vault, folder, branch, event, titles):
    return dict(title=branch["title"], summary=branch["summary"],
                body=write.add_hub_links("# " + branch["title"], titles),
                drafter=_drafter(event["model"]), space=core.posix_rel(folder, vault.root),
                _identity={"id": branch["hub_id"], "created": event["at"]})


def plan(idx, job, before, tree, change, model):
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
        _require(isinstance(ids, list) and ids and all(_text(n) for n in ids)
                 and len(ids) == len(set(ids)) and set(ids) <= direct - moved,
                 "Duplicate, missing or misplaced member")
        moved.update(ids)
        for nid in ids:
            move(nid, node_moves.check_review_move(idx, _path(idx, nid), folder))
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
        children = [_path(idx, n) for n in direct]
        parent_id = idx.node(parent).id
        if change["retire"] == "note":
            dest = node_moves.check_review_move(idx, source, target.parent, demote=True)
            if target != parent:
                edit(parent_id, drop=[hid])
            edit(change["target_id"], add=[hid])
        else:
            _require(change["retire"] == "archive", "Specify note or archive")
            _require(_strip(idx, idx.node(source), children).strip() in ("", "# " + source.stem)
                     and not any(idx.node(source).edges(k) for k in contract.PREDICATES),
                     "Hub contains information to preserve")
            dest = node_moves.review_archive(idx, source, parent)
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


def prepare(idx, pending, tree):
    """Build this attempt from current bytes. Only the listing deltas survive an interruption."""
    vault, event = idx.vault, pending["event"]
    branches = event.get("results", [])
    assigned = {h["hub_id"] for h in tree}
    new = {b["hub_id"] for b in branches}
    _require(not pending["expected"].keys() - new - assigned, "Structural change left the assigned cluster")
    folders = {hid: _path(idx, hid).parent for hid in pending["expected"].keys() - new}
    paths = {m["id"]: vault.root / m["from"] for m in pending["moves"]}
    if event["kind"] == "merge":
        source = paths[event["hub_id"]]
        # A note may have arrived since an interrupted merge. Never leave it without a hub.
        accounted = {p.parent if placement.is_hub(p) else p for p in paths.values() if p != source}
        if source.parent.exists():
            _require(set(source.parent.iterdir()) <= accounted | {source}, "Unaccounted files in retiring cluster")
    creates = []
    for branch in branches:
        bid, title = branch["hub_id"], branch["title"]
        folder = folders[bid] = folders[event["hub_id"]] / title
        paths[bid] = folder / (title + ".md")
        if bid in idx.by_id:
            _require(_path(idx, bid) == paths[bid], "Split destination changed")
            continue
        args = _creation(vault, folder, branch, event, [paths[i].stem for i in branch["moved_ids"]])
        try:
            write.check_new_hub(idx, **args)
        except write.WriteError as exc:
            raise Correction("Cannot create a branch. Choose a unique title and a summary of up to 80 characters.") from exc
        creates.append(args)

    owners = {n: folders[hid] for hid, ids in pending["expected"].items() for n in ids}
    remaining = []
    for item in pending["moves"]:
        nid = item["id"]
        src, target = paths[nid], vault.root / item["to"]
        archive = item["to"] == event.get("archive")
        if not archive:
            folder = target.parent.parent if placement.is_hub(target) else target.parent
            _require(owners.get(nid) == folder, "Destination changed during recovery")
        if target.is_file():
            _require(not src.exists() and (archive or _path(idx, nid) == target), "Ambiguous arrival")
            paths[nid] = target
            continue
        _require(_path(idx, nid) == src, "Unconfirmed move has a different origin")
        if archive:
            _require(core.sha256_file(src) == pending["archive_hash"], "Retiring index changed")
            _require(node_moves.review_archive(idx, src, placement.hub_file(src.parent.parent)) == target,
                     "Archive changed")
        remaining.append(item)

    patches = {}
    for nid, action in pending["edits"].items():
        path = _path(idx, nid)
        raw = path.read_bytes()
        node = contract.parse_bytes(path, raw)
        _require(node.id == nid, "Hub changed during review")
        body = _listing(idx, node, [paths[i] for i in action["drop"]], [paths[i] for i in action["add"]])
        if body != node.body:
            _, errors = node_checks.validate_render(vault, path, node.meta, body, idx, node.body)
            if errors:
                raise write.WriteError("Cannot update the existing hub", errors)
            patches[nid] = {"before": core.sha256_bytes(raw), "body": body}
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
        original = core.sha256_file(src)
        if item["to"] == event.get("archive"):
            node_moves.archive_hub_locked(vault, src, target)
        else:
            node_moves.review_move_locked(idx, src, target)
        _require(core.sha256_file(target) == original, "Moved content changed")
    if event["kind"] == "merge":
        old_dir = (vault.root / pending["moves"][-1]["from"]).parent
        if old_dir.exists():
            old_dir.rmdir()


def verify(idx, pending, tree):
    """After arrival, verify structural identity. Later edits to live notes are legitimate."""
    event = pending["event"]
    source = event["hub_id"]
    actual = {h["hub_id"]: {i["id"] for i in h["items"]} for h in tree}
    branches = event.get("results", [])
    moved = {n for part in branches or [event] for n in part["moved_ids"]}
    changed = moved | {r["hub_id"] for r in branches}
    if event["kind"] == "merge":
        _require(source not in actual, "Retired entrance still present")
        if "archive" in event:
            target = idx.vault.root / event["archive"]
            _require(source not in idx.by_id and target.is_file()
                     and core.sha256_file(target) == pending["archive_hash"], "Archive not verified")
        else:
            changed.add(source)
    for hid, expected in pending["expected"].items():
        # Untouched siblings can be added or deleted. A move of a surviving sibling is unexpected.
        required = changed.intersection(expected)
        _require(hid in actual and required <= actual[hid] and set(expected).intersection(idx.by_id) <= actual[hid],
                 "Unexpected membership change")
        links = _links(idx, idx.node(_path(idx, hid)))
        _require(all(links.count(_path(idx, n)) == 1 for n in required), "Missing or duplicate entrance")
        if hid == source:
            _require(not any(_path(idx, n) in links for n in moved), "Stale departure link")
