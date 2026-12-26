"""Select a local virtual environment before importing third-party modules or reading stdin."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if sys.platform == "darwin":
    import fcntl
else:
    fcntl = None

POINTER = ".osk/active-env.json"
PYTHON = "Scripts/python.exe" if os.name == "nt" else "bin/python"
RECEIPT = "osk-environment.json"
RECOVERY = "Run python _governance/_engine/scripts/setup.py --apply from the vault root."


def _direct(path: Path) -> Path:
    """Reject aliases even when a link or junction points back into the same tree."""
    try:
        if path.resolve() == path and not path.is_symlink():
            return path
    except RuntimeError as exc:
        raise ValueError("Circular link in the environment path") from exc
    raise ValueError(f"Unexpected link in the environment path: {path}")


def pointer(root: Path) -> Path:
    path = _direct(root.resolve() / POINTER)
    if path.exists() and not path.is_file():
        raise ValueError("The environment selector is not a regular file")
    return path


def directory_spelling(path: Path) -> Path:
    """Return an existing directory's on-disk spelling on macOS, including its parents.

    resolve() follows symlinks but preserves the caller's case and Unicode form.
    Ask the filesystem instead of guessing whether the volume is case-sensitive.
    """
    if fcntl is not None:
        try:
            fd = os.open(path, os.O_EVTONLY | os.O_DIRECTORY)
            try:
                raw = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
                found = Path(os.fsdecode(raw.split(b"\0", 1)[0]))
                if found.is_absolute() and found.samefile(path):
                    return found
            finally:
                os.close(fd)
        except OSError:
            pass  # A missing or inaccessible folder doesn't establish another spelling.
    return path


def _location(root: Path, generation: str) -> Path:
    key = hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()[:16]
    home = directory_spelling(Path.home().resolve())
    return _direct(home / ".osk" / "envs" / key / generation)


def location(root: Path, generation: str) -> Path:
    """No executable path from Git or user configuration. The ID names a local copy only."""
    if not isinstance(generation, str) or not re.fullmatch("[0-9a-f]{24}", generation):
        raise ValueError("Invalid OSK environment ID")
    root = root.resolve()
    physical = directory_spelling(root)
    folder = _location(root, generation)
    # Keep existing generations at their original path. A new generation always
    # starts under the physical spelling, even if setup was run from an alias.
    if physical != root and not folder.exists():
        folder = _location(physical, generation)
    if folder.is_relative_to(root) or folder.is_relative_to(physical):
        raise ValueError("The local environment directory would be inside the vault")
    return folder


def receipt(root: Path, generation: str) -> dict:
    folder = location(root, generation)
    data = json.loads(_direct(folder / RECEIPT).read_bytes())
    if (not isinstance(data, dict) or data.get("generation") != generation
            or not _direct(folder / PYTHON).is_file() or not _direct(folder / "pyvenv.cfg").is_file()):
        raise ValueError("The selected OSK environment is incomplete")
    return data


def active(root: Path) -> dict | None:
    path = pointer(root)
    if not path.exists():
        return None
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or set(data) != {"generation"}:
        raise ValueError("Invalid OSK environment selector")
    return receipt(root, data["generation"])


def selected(root: Path) -> Path:
    entry = active(root)
    return (location(root, entry["generation"]) if entry else root / ".venv") / PYTHON


def redirect(root: Path) -> Path | None:
    """Only retarget the vault launcher and generations belonging to this exact vault."""
    prefix = Path(sys.prefix)
    # A launcher may reach the same vault through a parent alias such as /var on macOS.
    prefix = prefix.parent.resolve() / prefix.name
    launcher = root / ".venv"
    if (prefix != launcher and prefix.name == ".venv"
            and directory_spelling(prefix.parent) == directory_spelling(root)):
        prefix = launcher
    if prefix != launcher:
        if not re.fullmatch("[0-9a-f]{24}", prefix.name) or prefix != location(root, prefix.name):
            return None
    py = selected(root)
    if py.parent.parent == prefix:
        return None
    if os.name == "nt" and Path(sys.executable).name.lower() == "pythonw.exe":
        return _direct(py.with_name("pythonw.exe"))
    return py


def dispatch() -> None:
    """Recheck at startup, including commands saved before the last update.

    Hosts, hooks and agents exchange UTF-8 with every entry point that starts here. Windows would
    open the pipes in the device's code page instead, such as CP949 (#573)."""
    for stream in filter(None, (sys.stdin, sys.stdout)):    # pythonw.exe has neither
        stream.reconfigure(encoding="utf-8")
    if sys.stderr:
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")     # diagnostics never raise
    try:
        py = redirect(Path(__file__).resolve().parents[3])
        if py is None:
            return
        args = [str(py), *sys.orig_argv[1:]]
        if os.name == "nt":
            # Keep the Windows launcher alive for the lifetime of the original stdio connection.
            flags = 0 if sys.stdin and sys.stdin.isatty() else subprocess.CREATE_NO_WINDOW
            raise SystemExit(subprocess.run(args, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                                            creationflags=flags).returncode)
        os.execv(str(py), args)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"OSK could not start the selected environment ({exc}). {RECOVERY}") from exc
