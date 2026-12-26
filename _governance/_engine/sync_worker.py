"""Keep the registered daemon and its singleton alive across peer updates.

Only the service process schedules cycles. A replacement uses the same private
pipe and parent-death cleanup as the MCP worker. It never schedules a cycle,
fetches a public release, installs software or changes service registration.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import sys
import time

import vault_sync
from mcp_process import Worker
from osk import approvals, core, env_boot, epoch, update_source, update_state
from osk._portalock import lock_exclusive, lock_rw, unlock_rw
from osk.sync_status import lock_path
from osk.vault import Vault


_SPECS = ("requirements.txt", "constraints.txt")


def _specs():
    return {name: core.sha256_file(epoch.ENGINE_ROOT / name) for name in _SPECS}


_START_SPECS = _specs()


def _check_release(vault: Vault) -> None:
    """Accept only the coherent, already-applied update of this shared vault.

    The journal and approved tree are consistency checks, not independent
    authentication. As for MCP, all devices writing the vault must be trusted.
    """
    if vault.update_manifest.exists() or vault_sync.in_progress(vault.root, 10):
        raise RuntimeError("Unfinished update or Git operation")
    if vault_sync.current_branch(vault.root) != vault_sync.SYNC_BRANCH:
        raise RuntimeError("The sync branch is not checked out")
    records = core.ledger_read(update_state.journal_path(vault))
    version = update_state.current_version(vault, records)
    done = core.causal_maxima(records, "done", field="kind")
    if (not version or not update_source.semver(version) or core.ledger_damage(records) or not done
            or any(not re.fullmatch(r"sha256:[0-9a-f]{64}", str(r.get("attest"))) for r in done)):
        raise RuntimeError("No unambiguous, completed release in the update journal")
    if approvals.state(vault, "_governance") != "clean":
        raise RuntimeError("The engine does not match the approved governance tree")
    engine = vault.root / "_governance/_engine"
    if engine.resolve() != epoch.ENGINE_ROOT or engine != epoch.ENGINE_ROOT:
        raise RuntimeError("The engine does not belong to this vault")
    # Non-regular entries are excluded from governance snapshots. They must
    # not supply imports, even when the rest of the snapshot is clean.
    prefix = "_governance/_engine/"
    expected = {key: sha for key, sha in update_state.managed_paths(records).items()
                if key.startswith(prefix) and (key.endswith(".py") or key[len(prefix):] in _SPECS)}
    actual = {}
    for folder, dirs, files in os.walk(engine, onerror=_fail_walk):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in dirs + files:
            path = Path(folder) / name
            if path.resolve() != path or path.is_symlink():
                raise RuntimeError("Linked file or folder in engine")
        for name in files:
            path = Path(folder) / name
            key = path.relative_to(vault.root).as_posix()
            if not path.is_file() or path.suffix.lower() in {".so", ".pyd", ".pyc", ".dll", ".pyw"}:
                raise RuntimeError("Unexpected file in engine")
            if name.lower().endswith(".py") or key[len(prefix):] in _SPECS:
                actual[key] = core.sha256_file(path)
    if prefix + "sync_daemon.py" not in actual or actual != expected:
        raise RuntimeError("Engine files do not match the installed release journal")


def _fail_walk(error):
    raise error


def _python(root: Path) -> str:
    """No pip on a pull. Only the device-local environment may supply Python."""
    receipt = env_boot.active(root)
    python = Path(sys.executable)
    if receipt is not None:
        python = env_boot.selected(root)
    elif (root / ".venv" / env_boot.RECEIPT).is_file():
        receipt = json.loads((root / ".venv" / env_boot.RECEIPT).read_bytes())
    # Before receipts existed the only known working contract is the one
    # the supervisor started with. Fail closed on a changed specification.
    installed = _START_SPECS if receipt is None else receipt.get("specs") if isinstance(receipt, dict) else None
    if installed != _specs():
        raise RuntimeError("Update this device's Python environment with setup before syncing")
    # A Windows service runs via pythonw. The worker needs redirected stdio,
    # and the transport already requests CREATE_NO_WINDOW.
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return str(python)


def _receive(events, timeout=45, stopping=lambda: False):
    deadline = time.monotonic() + timeout
    while True:
        try:
            _, data = events.get(timeout=1)
            break
        except queue.Empty:
            now = time.monotonic()
            if stopping():
                deadline = min(deadline, now + 20)
            if now >= deadline:
                raise RuntimeError("Sync worker timed out")
    if data is None:
        raise RuntimeError("Sync worker stopped without a result")
    return data


def check_parent(root: Path):
    """Refuse a manually started worker or a request without a singleton owner."""
    if not os.environ.pop("OSK_SYNC_WORKER", None) or not sys.stdin or sys.stdin.isatty():
        raise SystemExit("Expected a private sync worker pipe")
    with lock_path(root).open("a+b") as lock:
        try:
            lock_exclusive(lock, blocking=False)
        except BlockingIOError:
            return
        except PermissionError:
            if os.name == "nt":  # msvcrt.locking reports lock contention as EACCES.
                return
            raise
    raise SystemExit("Missing sync daemon singleton")


class Replacement:
    def __init__(self, vault: Vault, revision: str):
        self.revision = revision
        self.events = queue.Queue()
        # A read lock prevents a new update between validation and import.
        with core.local_lock_path("osk-mutation.lock", vault.root).open("a+b") as lock:
            lock_rw(lock, blocking=False)
            try:
                _check_release(vault)
                if epoch.on_disk() != revision:
                    raise RuntimeError("The engine changed during reload")
                command = [_python(vault.root), "-I", "-B", str(epoch.ENGINE_ROOT / "sync_daemon.py"), "--worker"]
                env = {**os.environ, "OSK_VAULT_ROOT": str(vault.root), "OSK_SYNC_WORKER": "1"}
                self.child = Worker(command, env, self.events)
                try:
                    if (_receive(self.events, 45) != {"ready": revision}
                            or epoch.on_disk() != revision or vault.update_manifest.exists()):
                        raise RuntimeError("The replacement did not load the expected engine")
                except BaseException:
                    self.close()
                    raise
            finally:
                unlock_rw(lock)

    def cycle(self, stopping) -> str:
        self.child.send({"cycle": self.revision})
        result = _receive(self.events, timeout=1800, stopping=stopping)
        if not isinstance(result.get("status"), str):
            raise RuntimeError("Invalid sync worker response")
        return result["status"]

    def close(self):
        self.child.close()
