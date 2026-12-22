"""Stage release dependencies off-tree and atomically select a verified local generation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import core, env_boot, update_source, update_state, update_txn
from .vault import Vault

POINTER = env_boot.POINTER
ENGINE = "_governance/_engine"
SPECS = ("requirements.txt", "constraints.txt")
PROBE = ("import sys,zoneinfo,mcp.server.fastmcp,pydantic,yaml,rank_bm25,numpy,zstandard,psutil\n"
         "if sys.version_info < (3, 11): sys.exit(1)\n"
         "zoneinfo.ZoneInfo('Asia/Seoul')\n")
_RUNTIME = ("import json,platform,sys\n"
            "print(json.dumps(dict(python=sys.version_info[:3], platform=sys.platform, "
            "machine=platform.machine(), implementation=sys.implementation.name)))")
_START = "import sys; sys.path.insert(0,sys.argv[1]); import osk.cli,mcp_server"
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class DependencyError(update_state.UpdateError):
    """An approved update failed to prepare or select its local environment."""

    restart_reason = "dependency_update_failed"


def python(vault: Vault) -> Path:
    """Use this device's generation for a new process, including intermediate releases."""
    try:
        py = env_boot.selected(vault.root)
    except (OSError, ValueError):
        py = vault.root / ".venv" / env_boot.PYTHON
    return py if py.is_file() else Path(sys.executable)


def _specs(engine: Path) -> dict:
    return {name: core.sha256_file(engine / name) for name in SPECS}


def _run(py: Path, args: list, step: str, timeout: int = 90) -> bytes | None:
    # Do not let a pip target/prefix override redirect writes into the running environment.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "PIP_", "VIRTUAL_ENV"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    try:
        # Isolated Python ignores PYTHONUTF8. Older pip otherwise reads UTF-8 comments in the system code page.
        return subprocess.run([str(py), "-I", "-B", "-X", "utf8", *args], check=True, timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_HIDDEN,
                              stdout=subprocess.PIPE if args[0] == "-c" else subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise update_state.UpdateError(
            f"OSK environment {step} failed ({type(exc).__name__}). The previous environment was kept.") from exc


def _profile(py: Path, *, imports: bool = True) -> dict:
    # System setup and the selected environment can use different versions of Python.
    code = PROBE + _RUNTIME if imports else _RUNTIME
    return json.loads(_run(py, ["-c", code], "imports" if imports else "runtime"))


def ready(py: Path, runtime: dict | None = None) -> bool:
    if not py.is_file():
        return False
    try:
        actual = _profile(py)
        return runtime is None or runtime == actual
    except (ValueError, update_state.UpdateError):
        return False


def _staging_copy(tree: Path, files: dict, dest: Path) -> Path:
    """Only attested code may run in the startup test. Ignore extra bundle contents."""
    engine = dest / ENGINE
    for rel, digest in files.items():
        if not rel.startswith(ENGINE + "/"):
            continue
        tail = rel[len(ENGINE) + 1:]
        if tail not in SPECS and (not tail.endswith(".py") or tail.startswith("tests/")):
            continue
        if core.canon_rel(tree, rel) != rel or core.canon_rel(dest, rel) != rel:
            raise update_state.UpdateError(f"Unsafe release path: {rel}")
        data = (tree / rel).read_bytes()
        if core.sha256_bytes(data) != digest:
            raise update_state.UpdateError(f"Release file changed while staging: {rel}")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        (dest / rel).write_bytes(data)
    return engine


def _build(folder: Path, engine: Path, generation: str | None, timings=None) -> dict:
    """Build at the permanent absolute path. A venv must never be renamed."""
    folder.mkdir(mode=0o700, parents=True)
    py = folder / env_boot.PYTHON
    try:
        specs = _specs(engine)
        with core.timed(timings, "env_create"):
            _run(Path(sys.executable), ["-m", "venv", "--copies", str(folder)], "creation", 180)
        with core.timed(timings, "env_install"):
            _run(py, ["-m", "pip", "--disable-pip-version-check", "--no-input", "install",
                      "-r", str(engine / SPECS[0]), "-c", str(engine / SPECS[1])], "pip install", 600)
        with core.timed(timings, "env_verify"):
            _run(py, ["-m", "pip", "check"], "pip check")
            runtime = _profile(py)
            _run(py, ["-c", _START, str(engine)], "MCP startup")
        if _specs(engine) != specs:
            raise update_state.UpdateError("The environment inputs changed while installing. Retry setup.")
        entry = {"generation": generation, "specs": specs, "runtime": runtime}
        update_txn.write_atomic(folder / env_boot.RECEIPT, json.dumps(entry).encode())
        return entry
    except (OSError, ValueError, update_state.UpdateError):
        # Only our fresh, unselected directory can be discarded. A locked file may remain.
        if generation and folder.resolve() == folder:
            shutil.rmtree(folder, ignore_errors=True)
        raise


def _stage(vault: Vault, engine: Path, timings=None) -> dict:
    generation = os.urandom(12).hex()
    return _build(env_boot.location(vault.root, generation), engine, generation, timings)


def initialize(vault: Vault, engine: Path) -> Path:
    """Only a first install creates the fixed .venv. Never write to an existing one."""
    folder = vault.root / ".venv"
    if folder.exists() or folder.is_symlink():
        raise update_state.UpdateError("The .venv launcher is incomplete. Move it aside before running setup again.")
    _build(folder, engine, None)
    return folder / env_boot.PYTHON


def prepare(vault: Vault, tree: Path, *, timings=None) -> dict | None:
    """Called after attestation and approval, before txn_begin. Never change the active pair."""
    try:
        if not (vault.root / ".venv" / env_boot.PYTHON).is_file():
            return None  # External checkout or a planning copy, with no registered launcher.
        files = update_source.load_release(tree)["files"]
        if f"{ENGINE}/osk/env_boot.py" not in files:
            return None  # Old entry releases cannot dispatch a generation.
        if any(f"{ENGINE}/{name}" not in files for name in (*SPECS, "mcp_server.py", "osk/cli.py")):
            raise update_state.UpdateError("The attestation does not cover all environment inputs")
        specs = {name: files[f"{ENGINE}/{name}"] for name in SPECS}
        env_boot.pointer(vault.root)
        if compatible(vault, specs):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            engine = _staging_copy(tree, files, Path(tmp).resolve())
            return _stage(vault, engine, timings)
    except (OSError, ValueError) as exc:
        raise update_state.UpdateError(f"Could not prepare the OSK environment: {exc}") from exc


def compatible(vault: Vault, specs: dict | None = None, *, allow_legacy: bool = False) -> bool:
    """An unrecorded .venv may run diagnostics and hooks. Establish its contract on the first install/update."""
    try:
        active = env_boot.active(vault.root)
        if active is None:
            initial = vault.root / ".venv" / env_boot.RECEIPT
            if not initial.is_file():
                return allow_legacy and ready(initial.parent / env_boot.PYTHON)
            active = json.loads(initial.read_bytes())
        return (isinstance(active, dict) and isinstance(active.get("runtime"), dict)
                and active.get("specs") == (specs or _specs(vault.root / ENGINE))
                and ready(env_boot.selected(vault.root), active["runtime"]))
    except (OSError, ValueError):
        return False


def activate(vault: Vault, prepared: dict) -> None:
    """The update transaction includes POINTER in its pre-image, alongside the engine files."""
    generation = prepared["generation"]
    py = env_boot.location(vault.root, generation) / env_boot.PYTHON
    if (env_boot.receipt(vault.root, generation) != prepared
            or _specs(vault.root / ENGINE) != prepared["specs"]
            or prepared["runtime"] != _profile(py, imports=False)):
        raise ValueError("The staged OSK environment does not match the installed engine")
    update_txn.write_atomic(env_boot.pointer(vault.root), json.dumps({"generation": generation}).encode())


def repair(vault: Vault) -> Path:
    """System Python setup fallback for an incomplete installation or a Git-only update."""
    with core.device_lock(vault):
        if update_txn.txn_manifest(vault).exists():
            raise update_state.UpdateError("Recover the interrupted update before repairing the environment")
        env_boot.pointer(vault.root)
        prepared = _stage(vault, vault.root / ENGINE)
        activate(vault, prepared)
        return env_boot.selected(vault.root)
