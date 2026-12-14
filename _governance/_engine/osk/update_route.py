"""Review a whole major upgrade once, then replay its attested steps under the update lock."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

from . import update_env, update_plan, update_source, update_state
from .core import canon_rel, ledger_read, sha256_file
from .vault import Vault


def _copy(src: Path, dest: Path) -> None:
    # A preview must never follow a junction or symlink back into the live instance.
    entry = src.lstat()
    if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & 0x400:
        raise update_state.UpdateError(f"Cannot copy a link into the directory used to plan the update: {src}")
    if src.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        for child in src.iterdir():
            if child.name not in (".git", "__pycache__"):
                _copy(child, dest / child.name)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)


def _preview_vault(vault: Vault, steps, dest: Path) -> Vault:
    # Copy managed framework paths and governance state. User notes, raw records,
    # the virtual environment and Git history are not needed to plan an update.
    dest.mkdir()
    (dest / ".git").mkdir()  # private location for the rehearsal's locks
    heads = {"_governance", update_state.ATTESTATION}
    managed = update_state.managed_paths(ledger_read(update_state.journal_path(vault)))
    heads.update(p.split("/", 1)[0] for p in managed if p != "." and canon_rel(vault.root, p))
    for tree, _ in steps:
        targets, _, _ = update_plan.apply_set(vault, tree, update_source.load_release(tree))
        heads.update(path.split("/", 1)[0] for _, path in targets)
    root_files = [name for name in heads if (vault.root / name).is_file()]
    for name in root_files:
        for _, tag in steps:
            heads.update((f"{name}.upstream-{tag}", f"{name}.local-{tag}"))
    for name in heads - set(update_plan.FLOOR_HEADS):
        src = vault.root / name
        if src.exists():
            if dest.is_relative_to(src):
                raise update_state.UpdateError("Place the temporary update directory outside the framework "
                                               "directory")
            _copy(src, dest / name)
    for name in vault.space_roots.values():
        if (vault.root / name).is_dir():
            (dest / name).mkdir(exist_ok=True)
    shadow = Vault.open(dest)
    for name in ("update.jsonl", "approvals.jsonl", "moves.jsonl", "approved"):
        src = vault.ledger / name
        if src.exists():
            _copy(src, shadow.ledger / name)
    return shadow


# Use the just-installed engine in a new interpreter. The parent already holds
# both locks on the live vault. Older published engines obtained their vault
# from OSK_VAULT_ROOT rather than a Vault parameter.
_WORKER = """
import inspect, json, sys
from osk import update
args = json.load(sys.stdin)
if 'vault' in inspect.signature(update._run_locked).parameters:
    from osk.vault import Vault
    args['vault'] = Vault.open()
try:
    report = update._run_locked(**args)
except RuntimeError as exc:
    # A published entry engine may predate structured dependency errors.
    if not getattr(exc, "restart_reason", None):
        raise
    report = {"error": str(exc), "restart_reason": exc.restart_reason}
print(json.dumps(report, ensure_ascii=True))
"""


def _installed_step(vault, tree, reviewed):
    engine = vault.root / "_governance/_engine"
    if not (engine / "osk/update.py").is_file():
        raise update_state.UpdateError(f"Updater missing from the intermediate version: {engine}")
    args = dict(source="bundle", ref=None, bundle=str(tree), apply=reviewed is not None,
                adopt=False, reviewed=reviewed)
    env = dict(os.environ, OSK_VAULT_ROOT=str(vault.root), PYTHONPATH=str(engine), PYTHONUTF8="1")
    result = subprocess.run([str(update_env.python(vault)), "-B", "-s", "-c", _WORKER], cwd=engine, env=env,
                            input=json.dumps(args), capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise update_state.UpdateError(f"Update failed at an intermediate version: {result.stderr.strip()[-1600:]}")
    report = json.loads(result.stdout)
    if report.get("restart_reason") == update_env.DependencyError.restart_reason:
        raise update_env.DependencyError(report["error"])
    return report


def _path_set(reports):
    paths = set()
    for report in reports:
        for key in ("add", "update", "rebaseline", "remove", "remove_conflict",
                    "conflict", "adopted", "sidecar_held"):
            paths.update(report.get(key, []))
        for key, suffix in (("conflict", "upstream"), ("adopted", "local")):
            paths.update(f"{p}.{suffix}-{report['version']}" for p in report.get(key, []))
    return paths


def _walk(vault, steps, current, adopt, first_step, expected=None):
    plans, results = [], []
    for n, (tree, tag) in enumerate(steps):
        def step(ticket):
            # Before approval every release is input data for the running engine.
            # Only the approved live update may execute an installed entry engine.
            if expected is None or n == 0:
                prior = steps[n - 1][1] if n else current
                return first_step(vault, tree, tag, prior, ticket is not None, adopt and n == 0, ticket,
                                  rehearsal=expected is None)
            return _installed_step(vault, tree, ticket)

        plan = step(None)
        ticket = plan.pop("review_id")
        if expected is not None and n:
            # Older installed updaters omit this diagnostic for protected regions.
            # Require the identical approved base, complete before/after hashes and
            # all other fields. The parent already checked every file in the rehearsal.
            gov, prior = plan["governance"], expected[n]["governance"]
            if ("unattested" not in gov and "unattested" in prior
                    and (prior.get("base") or prior.get("protect") == "released")):
                gov["unattested"] = prior["unattested"]
        if plan["version"] != tag or (expected is not None and plan != expected[n]):
            raise update_state.UpdateError(f"Stopping because the changeset for {tag} differs from the "
                                           "approved update path")
        plans.append(plan)
        result = step(ticket)
        if not result.get("applied") or result["version"] != tag:
            raise update_state.UpdateError(f"The plan changed while applying {tag}. Review the update again")
        results.append(result)
    return plans, results


def _net_changes(vault, shadow, plans):
    changes = {"add": [], "update": [], "remove": []}
    paths = {p for plan in plans for key in changes for p in plan[key]}
    for p in sorted(paths):
        if canon_rel(vault.root, p) != p:
            raise update_state.UpdateError(f"Update path differs from the planning copy: {p}")
        old, new = vault.root / p, shadow.root / p
        if new.is_file() and not old.is_file():
            changes["add"].append(p)
        elif old.is_file() and not new.is_file():
            changes["remove"].append(p)
        elif old.is_file() and sha256_file(old) != sha256_file(new):
            changes["update"].append(p)
    return changes


def preview(vault, steps, current, adopt, directory, first_step):
    shadow = _preview_vault(vault, steps, directory / "preview")
    plans, _ = _walk(shadow, steps, current, adopt, first_step)
    # Each hop's immutable release and changeset, including intermediate-only
    # sidecars, is part of the single review of the final version.
    report = dict(plans[-1], current=current, via=[tag for _, tag in steps[:-1]], steps=plans)
    report.update(_net_changes(vault, shadow, plans))
    for key in ("conflict", "adopted", "remove_conflict", "sidecar_held"):
        report[key] = sorted({p for plan in plans for p in plan.get(key, [])})
    report["governance"] = dict(plans[0]["governance"], after=plans[-1]["governance"]["after"])
    paths = _path_set(plans)
    if any(canon_rel(vault.root, path) != path for path in paths):
        raise update_state.UpdateError("The paths to update differ from those in the planning copy")
    return report, paths


def apply(vault, steps, report, adopt, first_step):
    _, applied = _walk(vault, steps, report["current"], adopt, first_step, expected=report["steps"])
    return dict(report, applied=True, steps=applied, applied_files=sum(s["applied_files"] for s in applied),
                sidecars=[p for s in applied for p in s.get("sidecars", [])],
                removed=[p for s in applied for p in s.get("removed", [])], note=applied[-1].get("note"))
