"""osk.daemon_control — 갱신이 적용되는 동안 동기화 데몬을 세워 둔다 (Mechanism §1-2 7항).

데몬이 도는 채로 엔진 파일을 바꾸면 옛 코드가 새 파일 위에서 돈다. 데몬을 찾아 멈추고, 동기화
잠금을 쥔 채 적용한 뒤, 멈춘 데몬을 다시 띄운다."""
from __future__ import annotations
import base64, getopt, os, re, subprocess, time
from contextlib import contextmanager
from pathlib import Path
from .core import mutation_lock_path as core_mutation_lock_path
from ._portalock import lock_exclusive, unlock
from . import update_state
from . import sync_status
from .vault import Vault


@contextmanager
def exclusive(path: Path, busy: str):
    """비차단 배타 잠금 — 경합이면 `busy` 사유로 중단한다. **획득한 경우에만**
    해제한다(소유하지 않은 구간의 unlock은 Windows에서 실제 해제 연산이라
    원래 결과를 덮는 오류를 낸다)."""
    f = open(path, "w")
    ok = False
    try:
        try:
            lock_exclusive(f, blocking=False)
            ok = True
        except OSError:
            raise update_state.UpdateError(busy)
        yield
    finally:
        if ok:
            unlock(f)
        f.close()


def sync_lock_path(vault: Vault) -> Path:
    """엔진·데몬과 **공유하는 mutation 잠금** — 데몬 싱글턴 잠금이 아니다.
    노드 쓰기·보호영역 조작·데몬의 working-tree 구간이 모두 이 하나를 잡으므로,
    update가 이걸 잡으면 그 사이 누구도 혼합 상태를 만들거나 커밋·push하지
    못한다. 자리의 정의는 엔진에 한 벌뿐이다(core.mutation_lock_path)."""
    return core_mutation_lock_path(vault)


DAEMON_RESTART_WAIT = 30   # 초 — 멈춘 데몬이 다시 보일 때까지 기다리는 한도


def _daemon_script(vault: Vault) -> Path:
    return vault.root / "_governance" / "_engine" / "sync_daemon.py"


def _powershell(script: str, *, checked: bool = False) -> str:
    """인용 규칙을 거치지 않도록 EncodedCommand로 넘기고 UTF-8로 받는다."""
    if checked:
        script = "$ErrorActionPreference = 'Stop'\n" + script
    code = "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + script
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                        base64.b64encode(code.encode("utf-16-le")).decode()],
                       capture_output=True, timeout=10 if checked else 120, check=checked,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout.decode("utf-8", "replace")


def _daemon_argv(vault: Vault, executable: str, argv: list[str]) -> bool:
    """Only Python executing the daemon script, never readers or an argument to another script."""
    if not re.fullmatch(r"pythonw?(?:\d+(?:\.\d+)?)?t?(?:\.exe)?", Path(executable).name, re.I):
        return False
    # Stop at the first script, including after --. -c and -m run something else,
    # so neither is accepted, even in a bundle like -Bc. -X and -W take a value.
    try:
        _, args = getopt.getopt(argv[1:], "bBdEiIOPqsSuvxW:X:", ["check-hash-based-pycs="])
    except getopt.GetoptError:
        return False
    if not args:
        return False
    script = Path(args[0])
    target = _daemon_script(vault)
    if not script.is_absolute() or script.name.lower() != target.name or len(script.parents) < 3:
        return False
    # A second vault may share engine files. Compare the containing vault as well as the script.
    return script.parents[2].samefile(vault.root) and script.samefile(target)


def _matches_daemon(vault: Vault, proc) -> bool:
    if not _daemon_argv(vault, proc.exe(), proc.cmdline()):
        return False
    # Vault.open() honors an explicit root. A shared script can serve a different vault.
    root = proc.environ().get("OSK_VAULT_ROOT")
    if root:
        path = Path(root)
        if not path.is_absolute():
            path = Path(proc.cwd()) / path
        if not path.is_absolute() or not path.samefile(vault.root):
            return False
    return proc.is_running()


def daemon_processes(vault: Vault) -> dict[int, float]:
    """PID and start time of each matching interpreter, including Windows venv launchers."""
    try:
        import psutil
    except ImportError as exc:
        raise OSError("Checking the sync daemon requires psutil. Run setup to install dependencies.") from exc
    found = {}
    try:
        for pid in psutil.pids():
            try:
                proc = psutil.Process(pid)
                if os.name != "nt" and proc.uids().effective != os.geteuid():
                    continue
                if not proc.name().lower().startswith("python"):
                    continue
                if _matches_daemon(vault, proc):
                    found[pid] = proc.create_time()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError, ValueError):
                continue  # Unrelated, inaccessible or already gone. Never guess from flattened ps output.
    except psutil.Error as exc:
        raise OSError("Could not list processes for the sync daemon") from exc
    return found


def daemon_pids(vault: Vault, *, checked: bool = False) -> list[int]:
    # Keep the checked keyword for callers. Process enumeration failures now always propagate.
    return list(daemon_processes(vault))


def kill_processes(snapshot: dict[int, float], vault: Vault) -> list[int]:
    """The mutation lock may take two minutes. Recheck identity and argv after waiting for it."""
    import psutil
    stopped = []
    for pid, started in snapshot.items():
        try:
            proc = psutil.Process(pid)
            if proc.create_time() != started or not _matches_daemon(vault, proc):
                continue
            if os.name == "nt":  # /T includes the venv launcher's child interpreter.
                killed = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                        capture_output=True, timeout=60)
                if killed.returncode and proc.is_running():
                    raise OSError(f"taskkill could not stop the sync daemon (PID {pid})")
            else:
                proc.kill()
            stopped.append(pid)
        except psutil.NoSuchProcess:
            continue
        except psutil.Error as exc:
            raise OSError(f"Could not stop the sync daemon (PID {pid})") from exc
    return stopped


def lock_within(f, seconds: float, busy: str) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            return lock_exclusive(f, blocking=False)
        except OSError:
            if time.monotonic() > deadline:
                raise update_state.UpdateError(busy)
            time.sleep(0.05)


def _start_daemon(vault: Vault) -> dict:
    """멈춘 데몬을 다시 띄우고 돌아왔는지 보고한다. Windows는 그 데몬을 띄우는
    예약 작업을 실행하고, launchd KeepAlive·systemd Restart=always는 잠금이
    풀리면 스스로 다시 띄운다."""
    via = "launchd KeepAlive / systemd Restart=always"
    if os.name == "nt":
        path = str(_daemon_script(vault)).lower().replace("'", "''")
        task = _powershell(
            "$p = '__P__'\n"
            "$t = Get-ScheduledTask | Where-Object { (($_.Actions | ForEach-Object "
            "{ \"$($_.Execute) $($_.Arguments)\" }) -join ' ').ToLower().Replace('/', '\\')"
            ".Contains($p) } | Select-Object -First 1\n"
            "if ($t) { Start-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath; "
            "$t.TaskPath + $t.TaskName }".replace("__P__", path)).strip()
        if not task:
            return {"restarted": False,
                    "note": "No scheduled task found to start this vault's daemon — starting the daemon directly"}
        via = f"scheduled task {task}"
    deadline = time.monotonic() + DAEMON_RESTART_WAIT
    while time.monotonic() < deadline:
        if daemon_pids(vault):
            return {"restarted": True, "via": via}
        time.sleep(2)
    return {"restarted": False, "via": via,
            "note": f"The daemon did not restart within {DAEMON_RESTART_WAIT} seconds — starting it directly"}


@contextmanager
def daemon_stopped(vault: Vault, info: dict):
    """적용 내내 데몬 싱글턴(osk-sync.lock)을 쥔다. 이 vault의 데몬이 쥐고
    있으면 **mutation 잠금을 먼저 잡고** 그 데몬을 끝낸다 — 그러면 데몬은
    작업 트리 변경 구간 안에 있지 않고, Git 전송 중 강제 종료는 데몬이 이미
    견딘다(SETUP 동기화 데몬). 풀리는 즉시 싱글턴을 넘겨받아, 서비스 관리자가
    먼저 띄운 구판 데몬이 적용 도중 끼어들지 못하게 한다. 끝나면(실패해도)
    멈춘 데몬을 다시 띄우고 결과를 `info`에 남긴다."""
    f = open(sync_status.lock_path(vault.root, "osk-sync.lock"), "w")
    held = False
    try:
        try:
            lock_exclusive(f, blocking=False)
            held = True
        except OSError:
            snapshot = daemon_processes(vault)
            if not snapshot:
                raise update_state.UpdateError(
                    "The sync daemon lock is held, but no sync_daemon.py process was found for this vault — "
                    "stop the daemon and try again")
            m = open(sync_lock_path(vault), "w")
            try:
                lock_within(m, 120, "Working tree modification lock has not cleared after more than 2 "
                                    "minutes — retry shortly")
                try:
                    stopped = kill_processes(snapshot, vault)
                    if stopped:
                        info["stopped"] = stopped
                    lock_within(f, 30, "The daemon stopped, but the singleton lock is still held — try again")
                    held = True
                finally:
                    unlock(m)
            finally:
                m.close()
        yield
    finally:
        if held:
            unlock(f)
        f.close()
        if "stopped" in info:
            info.update(_start_daemon(vault))
