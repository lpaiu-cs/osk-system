"""Apply one structural decision within the assigned cluster under the node mutation lock.

Only unfinished work has a journal. Its paths and hashes let us resume after a
partial write. The history retains the direct source, destinations and IDs.
"""
from __future__ import annotations

import json

from . import (contract, core, distillation, hub_wiring, node_moves, nodefile,
               person_review, placement, write)
from .naming import name_collision, nfc, portable_name_key, title_errors


def fingerprint(change):
    return core.sha256_bytes(json.dumps(change, sort_keys=True).encode())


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
            node = contract.parse_bytes(path, nodefile.render(node.meta, patch["body"]))
        for _, ref in node.references():
            if "/" in ref and (hit := idx.locate(ref.split("#", 1)[0].strip())):
                _require(hit[0] not in moved and folders.isdisjoint(hit[0].parents),
                         "Resolve incoming path links before moving a node")


def _strip(idx, hub, departing):
    paths = {p.stem: (p, core.posix_rel(p, idx.vault.root)) for p in departing}
    body, _ = hub_wiring.strip_bare_hub_lines(idx.node(hub).body, idx.vault, set(paths), paths)
    return body


def _listing(idx, path, drop, add):
    """Edit plain listings only. Never erase a prose reference to force a move."""
    body = _strip(idx, path, drop)
    retained = _links(idx, contract.parse_bytes(path, nodefile.render(idx.node(path).meta, body)))
    _require(not set(drop).intersection(retained), "Resolve annotated departure links first")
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


def _creation(vault, folder, branch, event, titles):
    return dict(title=branch["title"], summary=branch["summary"],
                body=write.add_hub_links("# " + branch["title"], titles),
                drafter=event["model"], space=core.posix_rel(folder, vault.root),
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
    event = dict(change, id=before["next_id"], job_key=job["key"], at=core.now_kst(), model=model,
                 request_hash=fingerprint(change))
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
        moves.append({"id": nid, "from": core.posix_rel(src, vault.root),
                      "to": core.posix_rel(dest, vault.root), "hash": core.sha256_file(src)})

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
            args = _creation(vault, folder, spec, event, [_path(idx, n).stem for n in ids])
            write.check_new_hub(idx, **args)
            edit(hid, add=[dest_id])

    if kind == "merge":
        _require(hid != job["cluster_id"] and direct == moved, "Must merge a whole child hub")
        parent_path = placement.hub_file(source.parent.parent)
        _require(parent_path, "Retiring hub has no parent")
        parent = hub(idx.node(parent_path).id)
        _require(target == parent or target.parent.parent == source.parent.parent,
                 "Merge into the parent or a sibling")
        children = [_path(idx, n) for n in direct]
        entries = {p.parent if placement.is_hub(p) else p for p in children}
        _require(set(source.parent.iterdir()) == entries | {source}, "Unaccounted files in retiring cluster")
        parent_id = idx.node(parent).id
        if change["retire"] == "note":
            dest = node_moves.check_review_move(idx, source, target.parent, demote=True)
            if target != parent:
                edit(parent_id, drop=[hid])
            edit(change["target_id"], add=[hid])
        else:
            _require(change["retire"] == "archive", "Specify note or archive")
            _require(_strip(idx, source, children).strip() in ("", "# " + source.stem)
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
    paths = {n: _path(idx, n) for n in moved | {hid}}
    for branch in event.get("results", []):
        paths[branch["hub_id"]] = source.parent / branch["title"] / (branch["title"] + ".md")
    patches = {}
    for nid, action in edits.items():
        path = hub(nid)
        body = _listing(idx, path, [paths[i] for i in action["drop"]], [paths[i] for i in action["add"]])
        if body != idx.node(path).body:
            patches[nid] = {"before": core.sha256_file(path), "body": body}
    _check_references(idx, moves, patches)
    return {"event": event, "moves": moves, "patches": patches,
            "expected": {k: sorted(v) for k, v in expected.items()}}


def verify(idx, pending, tree):
    """Observe the graph independently of the writes, also at the reviewer's confirmation."""
    nodefile.require_complete(idx)
    root = idx.vault.root
    event = pending["event"]
    for item in pending["moves"]:
        target = root / item["to"]
        if item["to"] == event.get("archive"):
            _require(item["id"] not in idx.by_id and target.is_file(), "Archive not verified")
        else:
            _require(_path(idx, item["id"]) == target, "Review move did not arrive")
        _require(core.sha256_file(target) == item["hash"], "Moved content changed")
    if event["kind"] == "merge":
        old = root / pending["moves"][-1]["from"]
        _require(not old.parent.exists(), "Retired entrance still present")
    changed = {m["id"] for m in pending["moves"]} | {r["hub_id"] for r in event.get("results", [])}
    actual = {h["hub_id"]: {i["id"] for i in h["items"]} for h in tree}
    for hid, expected in pending["expected"].items():
        # A new note can arrive while the reviewer is inspecting the result.
        _require(hid in actual and set(expected) <= actual[hid], "Unexpected membership change")
        links = _links(idx, idx.node(_path(idx, hid)))
        # Old wiring defects belong to integrity repair, not to this decision.
        _require(all(links.count(_path(idx, n)) == 1 for n in changed.intersection(expected)),
                 "Missing or duplicate entrance")
        if hid == event["hub_id"]:
            _require(all(root / m["to"] not in links for m in pending["moves"]), "Stale departure link")


def execute(idx, pending):
    """Idempotent at each filesystem boundary, including the last directory removal."""
    vault = idx.vault
    event = pending["event"]
    for branch in event.get("results", []):
        folder = _path(idx, event["hub_id"]).parent / branch["title"]
        if branch["hub_id"] in idx.by_id:
            _require(_path(idx, branch["hub_id"]) == folder / (branch["title"] + ".md"),
                     "Split destination changed")
            continue
        titles = [_path(idx, i).stem for i in branch["moved_ids"]]
        args = _creation(vault, folder, branch, event, titles)
        write.create_node_locked(vault, **args, _idx=idx)

    # Before resuming a partially applied operation, bind destinations by ID again.
    owners = {nid: _path(idx, hid).parent for hid, ids in pending["expected"].items() for nid in ids}
    for item in pending["moves"]:
        if item["to"] == event.get("archive"):
            continue
        target = vault.root / item["to"]
        folder = target.parent.parent if placement.is_hub(target) else target.parent
        _require(owners.get(item["id"]) == folder, "Destination changed during recovery")

    for nid, patch in pending["patches"].items():
        path = _path(idx, nid)
        if idx.node(path).body.strip() != patch["body"].strip():
            write.update_node_locked(vault, path.stem, body=patch["body"], expect_hash=patch["before"], _idx=idx)

    for item in pending["moves"]:
        src, target = vault.root / item["from"], vault.root / item["to"]
        if target.is_file():
            _require(core.sha256_file(target) == item["hash"] and not src.exists(), "Ambiguous arrival")
            continue
        _require(_path(idx, item["id"]) == src and core.sha256_file(src) == item["hash"],
                 "Unconfirmed move has a different origin or body")
        if item["to"] == event.get("archive"):
            parent = placement.hub_file(src.parent.parent)
            _require(node_moves.review_archive(idx, src, parent) == target, "Archive changed")
            node_moves.archive_hub_locked(vault, src, target)
        else:
            node_moves.review_move_locked(idx, src, target)
    if event["kind"] == "merge":
        old_dir = (vault.root / pending["moves"][-1]["from"]).parent
        if old_dir.exists():
            old_dir.rmdir()
