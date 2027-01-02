"""Repair the six required fields on one existing Markdown file, without rewriting its body."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime

from . import (approvals, cluster_gate, contract, core, graph, migration_ledger, node_checks,
               nodefile, placement, rechecks, region_tree)
from .errors import WriteError
from .vault import Vault


def _versions(vault, rel, regions):
    for region in regions:
        tree = approvals.approved_hash(vault, region)
        if not tree:
            continue
        files = region_tree.tree_table_for_region(vault, region, tree)
        if files is None:
            raise ValueError(f"Cannot read the approved baseline for {region}")
        if rel in files:
            data = region_tree.store_get(vault, files[rel])
            if data is None:
                raise ValueError(f"Cannot read the approved copy of {rel}")
            yield "approved", data
    for data in rechecks.recent_versions(vault, rel):
        yield "git", data


def _previous(vault, node, rel, regions):
    """Identify the note, and list the other IDs this path has held.
    A matching path alone cannot identify a replacement file, so those are for a person to compare."""
    matches, others = {}, {}
    for source, data in _versions(vault, rel, regions):
        try:
            old = contract.parse_bytes(node.path, data)
        except ValueError:
            continue
        if not old.id or contract.field_errors({'id': old.id}):
            continue
        missing = contract.missing_fields(old.meta)
        fields = {k: v for k, v in old.meta.items() if k not in missing}
        if node.id:
            if node.id == old.id:
                matches.setdefault(old.id, (source, fields))
        elif node.body.strip() and node.body == old.body:
            matches.setdefault(old.id, (source, fields))
        else:
            # The same ID can span different bodies. Reuse a summary only after a full body match.
            fields.pop('summary', None)
            others.setdefault(old.id, (source, fields))
    if len(matches) > 1:
        raise ValueError("Prior copies identify different nodes. Resolve the conflicting IDs before repair.")
    return next(iter(matches.values()), (None, {})), others


def _plan(vault, idx, node, data, request):
    rel = core.posix_rel(node.path, vault.root)
    missing = contract.missing_fields(node.meta)
    editable = set(missing) - {'updated'}
    if not missing:
        raise ValueError("No required fields are missing")
    extra = set(node.meta).difference(contract.ORDER, contract.PREDICATES)
    if extra:
        raise ValueError(f"Preserve or relocate unsupported fields before repair: {list(extra)}")
    supplied = {k: v for k, v in request.items() if k not in ('name', 'expect_hash')}
    if invalid := set(supplied) - editable:
        raise ValueError(f"Only missing fields may be supplied. The engine sets updated: {sorted(invalid)}")
    if any(not isinstance(v, str) or not v.strip() for v in supplied.values()):
        raise ValueError("Supply nonblank strings for missing fields")
    new = supplied.get('id') == 'new'
    if new:
        del supplied['id']
    regions = approvals.containing_regions(vault, node.path)
    # The current ID does not show that the body is unchanged, so it cannot restore a summary.
    restore = editable if not node.id else editable - {'summary'}
    (source, prior), others = _previous(vault, node, rel, regions) if restore else ((None, {}), {})
    if not prior and supplied.get('id') in others:
        source, prior = others[supplied['id']]      # the caller compared the copies and confirmed this one
    if new and prior:
        raise ValueError("The confirmed original ID must be restored. Preview the repair again.")
    nid = node.id or prior.get('id') or supplied.get('id')
    now = core.now_kst()
    if nid:
        fill = {k: prior[k] for k in restore if k in prior}
        if any(k in fill and fill[k] != v for k, v in supplied.items()):
            raise ValueError("Supplied values conflict with a confirmed previous copy")
    else:
        defaults = {'created': now, 'author': 'unknown', 'drafter': 'unknown'}
        fill = {k: v for k, v in defaults.items() if k in editable}
    fill.update(supplied)
    # Check existing values, including any nonblank updated, before stamping the repair.
    present = {k: v for k, v in node.meta.items() if k not in missing}
    if errors := contract.field_errors({**present, **fill}):
        raise WriteError(errors[0], errors)
    if nid and nid in idx.by_id and idx.by_id[nid][0] != node.path:
        raise ValueError(f"ID already used by another node: {nid}")
    fill['updated'] = now
    required = [k for k in missing if k not in fill and not (k == 'id' and new)]
    # An ID that lives on elsewhere was not lost with this header.
    previous = [] if nid else [{'id': i, 'evidence': s} for i, (s, _) in others.items() if i not in idx.by_id]
    return {'ok': True, 'name': node.path.stem, 'path': rel, 'expect_hash': core.sha256_bytes(data),
            'classification': 'recovery' if nid else 'registration',
            'evidence': 'current ID' if node.id else source or ('supplied ID' if nid else 'no confirmed ID'),
            'missing': missing, 'fill': fill, 'required': required, 'protected_regions': regions,
            **({'previous_ids': previous} if previous else {})}


def _render(vault, idx, node, data, fill):
    meta = {**node.meta, **fill}
    if 'id' not in fill and not node.id:
        meta['id'] = core.new_node_id(datetime.strptime(meta['created'], core.TS_FMT))
        if meta['id'] in idx.by_id:
            raise ValueError("The generated ID is already in use")
    body = data[contract.body_offset(data):]
    result = nodefile.frontmatter(meta).encode('utf-8') + body
    saved = contract.parse_bytes(node.path, result)
    errors = node_checks.node_errors(vault, node.path, saved, saved.body, idx)
    if errors:
        raise WriteError(errors[0], errors)
    if (result[contract.body_offset(result):] != body
            or any(saved.meta[k] != meta[k] for k in contract.REQUIRED)
            or any(contract.stored_edges(saved.meta.get(k)) != contract.stored_edges(meta.get(k))
                   for k in contract.PREDICATES)):
        raise ValueError("The repaired note would change existing content or references")
    return saved.id, result


def repair(vault: Vault, request: dict, *, plan_only: bool = False) -> dict:
    if not isinstance(request, dict) or not isinstance(request.get('name'), str) or not request['name'].strip():
        raise ValueError('Pass one JSON object with a node name on stdin')
    with nullcontext() if plan_only else nodefile.mutation(vault):
        idx = graph.Index(vault)
        nodefile.require_complete(idx)
        path = nodefile.live_locate(vault, request['name'], idx)
        if not path:
            raise ValueError(f"Node not found: {request['name']}")
        cluster_gate.require_node_cluster(placement.space_of(vault, path), path.stem)
        data = path.read_bytes()
        if not plan_only and request.get('expect_hash') != core.sha256_bytes(data):
            raise ValueError(f"Missing or stale expect_hash. Run {contract.REPAIR_PLAN} again.")
        node = contract.parse_bytes(path, data, allow_plain=True)
        plan = _plan(vault, idx, node, data, request)
        if plan_only:
            return plan
        if plan['required']:
            raise ValueError(f"Still required: {', '.join(plan['required'])}. "
                             "Use the confirmed original ID or id=new for registration only.")
        nid, result = _render(vault, idx, node, data, plan['fill'])
        day = plan['fill']['updated'][:10]
        manifest = migration_ledger.fresh(vault, f"frontmatter-repair-{day}")
        rel = plan['path']
        detail = f"{plan['classification']} {nid} ({plan['evidence']}) — {', '.join(plan['missing'])}"
        summary = f"# Frontmatter repair · {day}\n\n{rel} · {plan['expect_hash']}\n{detail}\n"
        if plan['protected_regions']:
            summary += f"Requires user approval: {', '.join(plan['protected_regions'])}\n"
        core.atomic_write(manifest, summary.encode('utf-8'))
        after = migration_ledger.transform(vault, rel, plan['expect_hash'], result, 'Frontmatter repair', detail)
        core.atomic_write(manifest, (summary + f"\nWritten · {after}\n").encode('utf-8'))
        return {**plan, 'id': nid, 'after': after, 'manifest': core.posix_rel(manifest, vault.root)}
