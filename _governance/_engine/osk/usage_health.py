"""Read-only diagnostics for doctor and the existing daily check. Cache counts, never chat text."""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path

from . import conversation_capture, daemon_control, env_boot, growth_ledger, growth_ops, placement, sync_status, transcripts
from .harness.base import engine_dir, venv_python
from .vault import Vault

DAY = 86400
# The daily run works off older chats over four weeks (`growth_daily.OLD_SHARE`). Only a longer wait is a problem.
IDLE = "Unreviewed chats idle for four weeks"
IDLE_NO_LOG = IDLE + " with no daily review log on this device"
SIGN_IN, PACKAGES = "Review sign-in required", "Missing dependencies"
EACH = (SIGN_IN, PACKAGES)  # One more provider or package is one more step for the user.
_RUNS = "Recurring scheduled run problems"
# What each part of the measurement looks for.
_FINDS = {"growth": (IDLE, IDLE_NO_LOG, "Blocked capture"), "backup": ("Uncommitted changes without automatic backup",),
          "environment": ("Missing vault environment", PACKAGES), "conflicts": ("Update files to reconcile",),
          "operations": (SIGN_IN, _RUNS)}
# A chat's own review falls back to the chat and is tried again (`response_growth.route`). It is no scheduled run.
_CHAT_REVIEWS = {"stop_hook", "recovery"}
_FAILED = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError, subprocess.SubprocessError)
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _growth(vault: Vault, now: float, queue=None) -> dict:
    """All retained cursors on this device, grouped by app. The queue is a current snapshot.

    A review is an acknowledged decision, not a CLI exit. A receipt may cover a
    previous decision, or be shared by several reviews. Count its write once per app.
    """
    apps, writes, legacy = {}, {}, 0
    for s, view, source, eligible in conversation_capture.review_queue(vault):
        if queue is not None:
            queue.append((s, eligible))
        if s.get("excluded"):
            legacy += eligible
            continue
        name = s["harness"]
        if not (s["prompt_count"] or s["rounds"] or s["reviews"] or s["capture_error"]):
            continue
        counts = apps.setdefault(name, Counter())
        counts["conversations"] += 1
        counts["inputs"] += s["prompt_count"]
        counts["projectless"] += bool((s.get("workspace") or {}).get("no_project"))
        counts["captured_turns"] += view["captured_rounds"]
        recovery = view["capture_recovery"]
        counts["blocked"] += recovery["state"] in ("action_required", "refused")
        counts["blocked_needs_user"] += conversation_capture.needs_user(vault, s, recovery)
        counts["lost_turns"] += len((s.get("source_lost") or {}).get("refs", []))
        counts["skipped_turns"] += len((s.get("coverage") or {}).get("skipped_turns", ()))
        refs = view["pending_refs"]
        counts["pending_turns"] += len(refs)
        counts["eligible_turns"] += eligible
        counts["eligible_chats"] += bool(eligible)
        if source:
            idle = now - transcripts.changed_at(source, name, s["conversation_id"])
            counts["idle_week"] += idle >= 7 * DAY
            counts["idle_four_weeks"] += idle >= 28 * DAY
        failed = (s.get("response_growth") or {}).get("failed") or {}
        counts["repeated_failures"] += bool(refs and failed.get("count", 0) >= 2)
        counts["reviews"] += len(s["reviews"])
        counts["reviewed_chats"] += bool(s["reviews"])
        for r in s["reviews"]:
            outcome = r["outcome"]
            if outcome == "summary":
                outcome = "scope_brief"
            if outcome not in ("no_value", "deferred", "scope_brief", "preserved"):
                raise ValueError("unknown review outcome")
            counts[outcome] += 1
            if outcome == "preserved":
                sb = r.get("scope_brief")
                if isinstance(sb, dict) and sb.get("status") in ("updated", "not_needed", "unjudged"):
                    counts[f"preserved_brief_{sb['status']}"] += 1
                if not r.get("receipts"):
                    counts["unknown_writes"] += 1
                for rec in r.get("receipts", []):
                    if rec.get("kind") == "covered":
                        counts["already_covered"] += 1
                    elif rec.get("key") and rec.get("status") == "complete" and "before_hash" in rec.get("target", {}):
                        # Distillation records the old bytes before the write.
                        # A null before_hash means that no target existed.
                        if rec["key"] not in writes.setdefault(name, set()):
                            writes[name].add(rec["key"])
                            counts["created" if rec["target"]["before_hash"] is None else "updated"] += 1
                    else:
                        counts["unknown_writes"] += 1
    for name, counts in apps.items():
        counts["create_or_update"] = len(writes.get(name, ()))
        for field in ("no_value", "deferred", "scope_brief", "preserved", "already_covered", "unknown_writes",
                      "idle_week", "idle_four_weeks", "created", "updated",
                      "preserved_brief_updated", "preserved_brief_not_needed", "preserved_brief_unjudged"):
            counts.setdefault(field, 0)
    return {"state": "observed" if apps or legacy else "unobserved", "apps": apps,
            "legacy_eligible_turns": legacy,
            "basis": "All retained conversations on this device. Eligible turns are pending now. "
                     "Reviews are recorded decisions. Writes are distinct completed receipt keys per app."}


def _git(vault: Vault, *args: str) -> bytes:
    # A hook may inherit another repository's worktree, index or object directory.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")
           or k.upper() in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")}
    result = subprocess.run(["git", "--no-optional-locks", *args], cwd=vault.root, env=env,
                            capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                            creationflags=_HIDDEN)
    if args[0] == "rev-parse" and result.returncode == 1:
        return b""  # Unborn branch
    result.check_returncode()
    return result.stdout


def _backup(vault: Vault, now: float, previous: dict) -> dict:
    if not (vault.root / ".git").exists():
        return {"state": "no_repository"}
    origin = b"origin" in _git(vault, "remote").splitlines()
    dirty = bool(_git(vault, "status", "--porcelain=v1", "-z", "--untracked-files=normal"))
    head = _git(vault, "rev-parse", "--quiet", "--verify", "HEAD").strip().decode("ascii")
    rec = sync_status.last(vault.root) or {}
    info = {"state": "observed", "origin": origin, "has_commit": bool(head), "dirty": dirty,
            "last_push": rec.get("last_push"), "sync_failing_since": rec.get("since"),
            "external_copy": "unverified"}
    if not origin and dirty:
        if sync_status.lock_path(vault.root).exists() and daemon_control.daemon_pids(vault, checked=True):
            info["local_commits"] = "running"
        else:
            since = previous.get("dirty_since") if previous.get("head") == head else None
            info.update(local_commits="off", head=head,
                        dirty_since=since if type(since) in (int, float) and 0 <= since <= now else now)
    return info


def _environment(vault: Vault) -> dict:
    if not (engine_dir(vault) / "requirements.txt").is_file():
        return {"state": "unobserved"}
    python = venv_python(vault)
    if not python.is_file():
        return {"state": "missing_venv"}
    if (vault.root / env_boot.POINTER).exists():
        python = env_boot.selected(vault.root)
    # Probe the vault interpreter even when the caller runs in another environment.
    code = ("import importlib.util as u,json,sys\n"
            "mods=['mcp','pydantic','yaml','rank_bm25','numpy','zstandard','psutil']\n"
            "if sys.platform=='win32': mods.append('tzdata')\n"
            "print(json.dumps([m for m in mods if u.find_spec(m) is None]))")
    result = subprocess.run([str(python), "-I", "-B", "-c", code], check=True, timeout=15,
                            capture_output=True, stdin=subprocess.DEVNULL, creationflags=_HIDDEN)
    return {"state": "observed", "missing": json.loads(result.stdout)}


def _sidecars(vault: Vault) -> dict:
    def fail(exc):
        raise exc
    count = 0
    for folder, dirs, files in os.walk(vault.root, onerror=fail):
        dirs[:] = [d for d in dirs if d not in (".git", ".venv", "__pycache__", "node_modules")
                   and not placement.is_reparse(Path(folder) / d)]
        count += sum(bool(re.search(r"\.(?:upstream|local)-v\d+\.\d+\.\d+\Z", f)) for f in files)
    return {"state": "observed", "files": count}


def unseen(usage: dict) -> set[str]:
    """The alerts that a failed part of this measurement could not look for. They may still be open."""
    return {label for part, labels in _FINDS.items() if (usage.get(part) or {}).get("state") == "unknown"
            for label in labels}


def collect(vault: Vault, now: float, previous: dict, migrations: dict, unread: dict, *, queue=None) -> dict:
    """An unavailable measurement is distinct from zero. Nothing here repairs or sends data.

    An alert needs a person. What OSK retries, closes or works off by itself stays in `growth`, for doctor only.
    """
    out = {"at": now, "migrations": {"pending": sum(migrations.values()), "unread": len(unread)}}
    for name, read in (("growth", lambda: _growth(vault, now, queue)),
                       ("backup", lambda: _backup(vault, now, previous.get("backup") or {})),
                       ("environment", lambda: _environment(vault)),
                       ("conflicts", lambda: _sidecars(vault))):
        try:
            out[name] = read()
        except _FAILED as exc:
            out[name] = {"state": "unknown", "error": type(exc).__name__}
    alerts = {}
    def flag(label, count, priority="attention"):
        if count:
            alerts[label] = {"count": count, "priority": priority}
    env = out["environment"]
    flag("Missing vault environment", int(env["state"] == "missing_venv"), "urgent")
    flag(PACKAGES, len(env.get("missing", [])), "urgent")
    apps = out["growth"].get("apps", {})
    try:
        problems = growth_ops.status(vault)
        flag(SIGN_IN, sum(i["affected"] for i in problems if i["code"] == growth_ops.SIGN_IN), "urgent")
        # One failure can pass on its own.
        out["run_problems"] = sorted({i["code"] for i in problems if i["count"] > i["affected"]
                                      and i["code"] != growth_ops.SIGN_IN and not _CHAT_REVIEWS.issuperset(i["work"])})
        flag(_RUNS, len(out["run_problems"]))
    except _FAILED:
        out["operations"] = {"state": "unknown"}
        flag("Could not check scheduled run problems", 1)
    flag("Blocked capture", sum(a["blocked_needs_user"] for a in apps.values()), "urgent")
    # A missing log alone is normal on a second device. Only surface it with
    # an actual local backlog. No shared completion can read these originals.
    idle = sum(a["idle_four_weeks"] for a in apps.values())
    if idle:
        flag(IDLE if (vault.root / growth_ledger.LOCAL_DAYS).is_file() else IDLE_NO_LOG, idle)
    backup = out["backup"]
    if "dirty_since" in backup and now - backup["dirty_since"] >= DAY:
        flag("Uncommitted changes without automatic backup", 1)
    flag("Update files to reconcile", out["conflicts"].get("files"))
    flag("Pending migrations", out["migrations"]["pending"])
    flag("Unread migration plans", len(unread))
    for section in ("growth", "backup", "environment", "conflicts"):
        if out[section]["state"] == "unknown":
            flag(f"Could not check {section}", 1)
    out["alerts"] = alerts
    return out
