"""Open problems of the scheduled runs on this device, and the cleanup of their local files.
The shared ledger keeps one code for each failed run. This record says which problems are still open."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path

from . import containment, core, growth_ledger, worker_usage
from .vault import Vault


SIGN_IN = "worker.auth_failed"
CAPTURE = "plan.capture_failed"
KEEP = timedelta(days=1)            # callers still read the output just after a run
KEEP_FAILED = timedelta(days=30)    # the ledger has the code, only these files have the details
_RECORD = Path(".osk/growth/operations.json")


def _load(vault):
    try:
        return json.loads((vault.root / _RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _save(vault, state):
    path = vault.root / _RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    core.atomic_write(path, json.dumps(state, ensure_ascii=False).encode())


def observe_locked(vault: Vault, checks: list) -> None:
    """Under the device/mutation lock. None means verified recovery, missing means unobserved."""
    try:
        state = _load(vault)
        issues = state.setdefault("issues", {})
        now = datetime.now(timezone.utc).isoformat()
        changed = False
        for target, work, code in checks:
            key = core.sha256_bytes(target.encode())
            old = issues.get(key)
            if not code:
                if not old:
                    continue
                del issues[key]
            elif old and old["code"] == code:
                old["last"] = now
                old["count"] += 1
                if work not in old["work"]:
                    old["work"].append(work)
            else:
                issues[key] = dict(code=code, work=[work], first=now, last=now, count=1)
            changed = True
        if changed:
            _save(vault, state)
    except (OSError, ValueError):
        # Diagnostics must not turn a committed graph write or a saved receipt into a failure.
        return


def observe(vault, checks):
    if not any(code for _, _, code in checks) and not (vault.root / _RECORD).exists():
        return
    try:
        with core.device_lock(vault):
            observe_locked(vault, checks)
    except OSError:
        return


def sign_in_required(vault, provider, work):
    """The CLI itself said so. The provider's next successful run closes it (`run_locked`)."""
    observe(vault, [("auth:" + provider, work, SIGN_IN)])


def capture(vault, result):
    """A capture can succeed without appending a turn. Only close a known, attempted recovery."""
    checks = []
    unknown = False
    for item in (*result.get("captures", []), *result.get("errors", [])):
        if not item.get("conversation_id"):
            unknown = True
            continue
        target = f"capture:{item.get('harness')}:{item.get('conversation_id')}"
        checks.append((target, "scope", None if item.get("ok") else CAPTURE))
    checks.append(("inventory", "scope", "plan.inventory_failed" if unknown else None))
    observe(vault, checks)


def run_locked(vault, plan, row):
    role = row.get("review_role")
    if row.get("state") in growth_ledger.WAITS:
        return
    work = role or (plan.get("daily") or {}).get("kind") or plan.get("invocation", "unknown")
    provider = row.get("provider") or "worker"
    error = row.get("error")
    if error and error.startswith("worker.auth_"):
        observe_locked(vault, [("auth:" + provider, work, error)])
        return
    # A later success with the same provider establishes that it can authenticate.
    checks = [("auth:" + provider, work, None)] if row.get("returncode") == 0 else []
    target = provider + ":" + work
    if role == "organization":
        progress = row["progress"]
        target += ":" + (progress["made"] or progress["none"])[0]
    if error or row.get("ok"):
        checks.append((target, work, error))
    observe_locked(vault, checks)


def status(vault):
    """Group the same problem of the same work. Targets stay hashed."""
    grouped = {}
    for issue in _load(vault).get("issues", {}).values():
        work = sorted(issue["work"])
        item = grouped.setdefault((issue["code"], *work), dict(code=issue["code"], work=work, count=0, affected=0,
                                                               first=issue["first"], last=issue["last"]))
        item["count"] += issue["count"]
        item["affected"] += 1
        item["first"] = min(item["first"], issue["first"])
        item["last"] = max(item["last"], issue["last"])
    return list(grouped.values())


def prune(vault, rows, now):
    """Only known artifacts of finished local runs. Never trust a path from the shared ledger."""
    base = vault.root / ".osk/growth/runs"
    if not base.is_dir() or core.resolve_within(vault.root, ".osk/growth/runs") != base:
        return 0
    breaches = containment.entries(vault)
    protected = set(worker_usage.recent_outputs(rows))
    for item in breaches.values():
        output = item.get("output")
        if not isinstance(output, str):
            return 0
        ids = [part for part in Path(output).parts if re.fullmatch(core.RID_RE, part)]
        if len(ids) != 1:
            return 0  # Legacy or ambiguous evidence.
        protected.add(ids[0])
    plans = {row["rid"]: row for row in rows if row.get("kind") == "plan"}
    finished = {r["manifest"]: r for r in rows if r.get("kind") == "run" and r.get("manifest") in plans}
    removed = 0
    for folder in base.iterdir():
        run = finished.get(folder.name)
        if not run or folder.name in protected or not re.fullmatch(core.RID_RE, folder.name):
            continue
        try:
            keep = KEEP_FAILED if growth_ledger.run_failed(run) else KEEP
            if (datetime.fromisoformat(run["at"]) > now - keep
                    or folder.resolve() != folder or not folder.is_dir()):
                continue
            # Some feedback can be submitted after a worker exit. Never lose its input window.
            outcomes = run.get("scope_outcomes", {})
            if (not outcomes and plans[folder.name].get("scope_jobs")
                    or any(j.get("status") != "complete" for j in outcomes.values())):
                prompt = folder / "prompt.txt"
                if prompt.is_file() and (prompt.resolve() != prompt or
                                         '"feedback_enabled"' in prompt.read_text(encoding="utf-8")):
                    continue
            for part in (folder / "retry", folder / "followup", folder):
                if part.resolve() != part or not part.is_dir():
                    continue
                found = False
                for name in ("stdout.txt", "stderr.txt", "server.stderr.txt", "app-server.json",
                             "argv.json", "prompt.txt", "fork-fallback.txt"):
                    file = part / name
                    if file.is_file() and not file.is_symlink():
                        found = True
                        file.unlink()
                if part == folder and found:
                    removed += 1
                if not any(part.iterdir()):
                    part.rmdir()
        except (KeyError, TypeError, ValueError, OSError):
            continue
    return removed
