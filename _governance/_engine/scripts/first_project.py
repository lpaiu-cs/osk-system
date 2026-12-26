"""Plan or apply a local Git identity or one new topic repository before installing dependencies."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from osk import core, naming, routing, workspaces
from osk.vault import Vault

DEFAULTS = {"user.name": "OSK User", "user.email": "osk@users.invalid"}


def _git(folder: Path, *args: str, optional: bool = False) -> str:
    # A tool shell may have inherited a different repository or index. Keep the
    # user's real config sources, never the shell's temporary repository settings.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")
           or k.upper() in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(["git", *args], cwd=folder, env=env, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=30, encoding="utf-8", errors="replace")
    if optional and result.returncode == 1:
        return ""
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"Git {args[0]} failed in {folder}")
    return result.stdout.removesuffix("\n")


def _check_repository(folder: Path) -> None:
    config = folder / ".git" / "config"
    if (not config.is_file() or config.resolve(strict=True) != config
            or os.path.lexists(config.parent / "commondir")
            or not folder.samefile(_git(folder, "rev-parse", "--show-toplevel"))):
        raise ValueError(f"Expected a standalone Git repository at {folder}. Run git init -b main there first.")


def _identity(folder: Path, apply: bool) -> dict:
    def configured(key: str) -> str:
        return _git(folder, "config", "--get", key, optional=True).strip()

    missing = {}
    for key, default in DEFAULTS.items():
        field = key.split(".")[1]
        if not configured(key) and not (configured(f"author.{field}") and configured(f"committer.{field}")):
            missing[key] = default
    if apply:
        for key, value in missing.items():
            _git(folder, "config", "--local", key, value)
        for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            _git(folder, "var", who)
    return missing


def _new_project(vault: Vault, path: Path) -> None:
    if (not path.is_absolute() or ".." in path.parts or path.drive.startswith("\\\\")
            or path.parent.resolve(strict=True) != path.parent or not path.parent.is_dir()):
        raise ValueError("Use an absolute local path with an existing parent and no links or '..'.")
    if (path.is_relative_to(vault.root) or os.path.lexists(path)
            or naming.name_collision(path.parent, path.name, suffix=None)):
        raise ValueError("Choose a new folder outside the vault. Existing folders are never reused.")
    name = path.name
    if (naming.title_errors(name) or routing.ephemeral_session_errors(name) or name.startswith(("_", "-"))
            or any(c in name for c in "&^%!$();,\u0060") or workspaces.judge(vault, "", str(path))):
        raise ValueError("Choose a dedicated topic folder with a simple name, outside temporary workspaces.")
    for parent in path.parents:
        if (os.path.lexists(parent / ".git") or parent.name.casefold() == ".git"
                or (parent / "HEAD").is_file() and (parent / "objects").is_dir()):
            raise ValueError(f"Choose a folder outside an existing Git repository ({parent}).")

    # Do not call repo_session here. It can claim an unowned binding by writing a ledger entry.
    records = core.ledger_read(vault.routing)
    if core.ledger_damage(records, vault.routing):
        raise ValueError("The project routing ledger is damaged. Check the vault before creating a folder.")
    key = naming.portable_name_key(name)
    for row in records:
        if row.get("kind") in ("bind", "alias") and any(
                naming.portable_name_key(str(row.get(field, ""))) == key for field in ("session", "canonical")):
            raise ValueError(f"{name} already appears in project bindings or aliases. Choose a different name.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--vault-identity", action="store_true", help="Fill missing Git settings in the vault only")
    action.add_argument("--project", type=Path, metavar="PATH", help="Absolute path of one new topic folder")
    parser.add_argument("--apply", action="store_true", help="Make changes. The default only shows the plan.")
    args = parser.parse_args(argv)
    out = {"ok": False, "applied": False}
    try:
        vault = Vault.open()
        if not (vault.root / vault.scope).is_dir():
            raise ValueError("Could not find the vault's scope folder.")
        folder = args.project or vault.root
        out["folder"] = str(folder)
        if args.project:
            _new_project(vault, folder)
            out.update(branch="main", project=folder.name)
            if args.apply:
                folder.mkdir()
                out["created"] = True
                _git(folder, "init", "-q", "-b", "main", "--template=")
        if not args.project or args.apply:
            _check_repository(folder)
        # Conditional Git includes can depend on the new repository path. Recheck
        # the actual configuration after init rather than trusting the preview.
        source = folder.parent if args.project and not args.apply else folder
        out["local_defaults"] = _identity(source, args.apply)
        if args.project and args.apply:
            # Distinct roots even with identical aliases, folder names and commit times.
            _git(folder, "-c", "core.hooksPath=.git/hooks", "commit", "--allow-empty", "-q",
                 "-m", f"Start {folder.name}", "-m", f"Project ID {uuid.uuid4().hex}")
            out["commit"] = _git(folder, "rev-parse", "--verify", "refs/heads/main")
        out.update(ok=True, applied=args.apply and bool(args.project or out["local_defaults"]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        out["error"] = str(exc)
        if out.get("created"):
            out["next"] = "The new folder was left in place. Inspect it before continuing."
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
