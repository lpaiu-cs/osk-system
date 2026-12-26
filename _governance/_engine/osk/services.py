"""운영체제 서비스 등록 — 설치 도구(`osk.setup`)가 이 vault의 정기 실행과 동기화 데몬을
이 기기의 서비스 관리자에 잇는다(Mechanism §1-2 8항). Windows는 작업 스케줄러, macOS는
launchd LaunchAgent, Linux는 systemd 사용자 유닛이다.

  · 이 vault의 등록인지는 명령이 이 vault의 스크립트(`growth_run.py`·`sync_daemon.py`)를
    부르는지로 가린다. 옛 안내서의 이름(`osk-domain-growth`·`osk-sync-daemon`, 예시의
    `com.example.ltm-vault-daemon`·`ltm-vault-daemon`)으로 손수 만든 등록도 명령이 이
    vault 안의 파일을 부르면 이 vault의 것으로 본다 — 그대로 두고 새로 만들면 같은 일이
    두 번 돈다.
  · 새 등록의 이름에는 vault 경로의 해시를 단다 — 한 기기에 vault가 여럿이어도 겹치지
    않는다. 이 vault의 옛 등록은 걷어 내고 그 이름으로 새로 만든다(`replace`).
  · 바꾸거나 걷어 내기 전에 원래 정의를 `~/.osk-system/backups/`에 남긴다. 서비스 관리자의
    폴더(LaunchAgents 등)에 두면 관리자가 백업까지 읽을 수 있다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from xml.parsers.expat import ExpatError

from . import core
from .harness import base
from .vault import Vault

KINDS = ("growth", "sync")
LEGACY = {"growth": {"osk-domain-growth"},
          "sync": {"osk-sync-daemon", "com.example.ltm-vault-daemon", "ltm-vault-daemon"}}
GROWTH_ARGS = ("--daily",)
SCHEDULE_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
# 정기 실행 하루의 상한 — 엔진이 지키는 벽시계 예산(1.5시간)에, 마지막 묶음(최대 900초)과 그
# 앞뒤 포착·계획의 여유 30분을 더한다(#175). 예산을 넘기면 엔진이 새 묶음을 띄우지 않는다.
GROWTH_MINUTES = 90 + 30
# 작업 스케줄러 우선순위 — 기본 7은 BELOW_NORMAL이라, 보통 등급의 일이 CPU를 채우면 등록한
# 일과 그 git이 굶은 채 mutation 잠금을 쥔다(2026-10-12 실측: `rev-parse` 83초). 5는 보통 등급.
TASK_PRIORITY = 5
LAUNCHD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def tag(vault: Vault) -> str:
    """등록 이름에 다는 경로 해시. 다른 표기로 등록한 항목의 소속은 owns가 판정한다."""
    return hashlib.sha256(base.fold(str(vault.root)).encode("utf-8")).hexdigest()[:8]


def script(vault: Vault, kind: str) -> Path:
    engine = base.engine_dir(vault)
    return engine / "scripts" / "growth_run.py" if kind == "growth" else engine / "sync_daemon.py"


def interpreter(vault: Vault) -> Path:
    """등록이 부를 Python — Windows는 창을 띄우지 않는 `pythonw.exe`다."""
    python = base.venv_python(vault)
    quiet = python.with_name("pythonw.exe")
    return quiet if os.name == "nt" and quiet.is_file() else python


def job(vault: Vault, kind: str, *, command_files: list[Path] = (), at: str | None = None) -> dict:
    """등록할 일 — 해석기·인자·시각(정기 실행). 명령 파일은 공급자마다 하나다(Codex, 대신 돌 Claude)."""
    args = [str(script(vault, kind))]
    if kind == "growth":
        args += [part for f in command_files for part in ("--command-file", str(f))] + list(GROWTH_ARGS)
    return {"python": str(interpreter(vault)), "args": args, "at": at}


def owns(vault: Vault, kind: str, name: str, tokens: list[str]) -> bool:
    """그 등록이 이 vault의 `kind`인가."""
    target = script(vault, kind)
    if base.mentions(tokens, target):
        return True
    if sys.platform == "darwin":
        # APFS의 한글 조합·대소문자 차이는 실제 폴더로 판정한다. 엔진 파일은
        # 다른 저장소와 공유할 수 있으므로 명령에서 그 위의 저장소 루트를 찾는다.
        suffix = target.relative_to(vault.root).parts
        for token in tokens:
            path = Path(token)
            if not path.is_absolute() or path.parts[-len(suffix):] != suffix:
                continue
            try:
                if path.parents[len(suffix) - 1].samefile(vault.root):
                    return True
            except (OSError, ValueError):
                continue  # 삭제됐거나 읽을 수 없는 경로로는 소속을 확인할 수 없다.
    inside = base.fold(str(vault.root)) + "/"
    return name in LEGACY[kind] and any(base.fold(t).startswith(inside) for t in tokens)


def backups() -> Path:
    return Path.home() / ".osk-system" / "backups"


def _keep(source: Path, name: str, stamp: str) -> str:
    dest = backups() / f"{name}.osk-backup-{stamp}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    return str(dest)


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=120, stdin=subprocess.DEVNULL,
                          creationflags=_NO_WINDOW)


def _text(data) -> str:
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else (data or "")


class Backend:
    """서비스 관리자 하나. `entries`는 이 vault와 관련될 수 있는 등록 — 각 행은 `id`,
    `name`, 명령 `tokens`, 비교할 `definition`을 싣는다."""
    name = ""

    def __init__(self, vault: Vault, run=None):
        self.vault = vault
        self._run = run or _run

    def ident(self, kind: str) -> str:
        raise NotImplementedError

    def entries(self) -> list[dict]:
        raise NotImplementedError

    def definition(self, kind: str, job: dict):
        raise NotImplementedError

    def install(self, kind: str, job: dict, stamp: str) -> dict:
        raise NotImplementedError

    def remove(self, entry: dict, stamp: str) -> dict:
        raise NotImplementedError

    def active(self, kind: str) -> bool:
        """이 vault의 등록이 서비스 관리자에 올라가 켜져 있는가. 정의 파일만으로는 알 수 없다 —
        등록 명령이 실패하면 파일만 남고, 그때 `keep`으로 보면 다시 등록하지 않는다."""
        return True

    def _ok(self, argv: list[str]) -> bool:
        try:
            return self._run(argv).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _call(self, argv: list[str], *, check: bool = True) -> str:
        r = self._run(argv)
        out, err = _text(r.stdout), _text(r.stderr)
        if check and r.returncode:
            raise OSError(f"{' '.join(argv[:3])} failed (exit {r.returncode}): {(err or out).strip()[-300:]}")
        return out


# ── Windows: 작업 스케줄러 ────────────────────────────────────────────────
_LIST = r"""
$root = '__ROOT__'
$rows = @(Get-ScheduledTask | ForEach-Object {
  $acts = @($_.Actions | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskExecAction' } |
    ForEach-Object { [pscustomobject]@{ execute = [string]$_.Execute; arguments = [string]$_.Arguments;
                                        workdir = [string]$_.WorkingDirectory } })
  $text = (($acts | ForEach-Object { $_.execute + ' ' + $_.arguments + ' ' + $_.workdir }) -join ' ')
  if ($text.ToLower().Replace('/', '\').Contains($root)) {
    [pscustomobject]@{ path = [string]$_.TaskPath; name = [string]$_.TaskName; actions = $acts;
      triggers = @($_.Triggers | ForEach-Object { [pscustomobject]@{
        kind = [string]$_.CimClass.CimClassName; start = [string]$_.StartBoundary } });
      battery = [bool]$_.Settings.DisallowStartIfOnBatteries;
      limit = [string]$_.Settings.ExecutionTimeLimit; enabled = [bool]$_.Settings.Enabled;
      priority = [int]$_.Settings.Priority }
  }
})
ConvertTo-Json -InputObject $rows -Depth 6 -Compress
"""

_REGISTER = r"""
$s = '__SPEC__' | ConvertFrom-Json
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $s.execute -Argument $s.arguments -WorkingDirectory $s.workdir
if ($s.at) { $trigger = New-ScheduledTaskTrigger -Daily -At $s.at }
else { $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user }
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::FromMinutes([int]$s.minutes)) `
  -Priority ([int]$s.priority)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $s.name -TaskPath '\' -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Description $s.description -Force | Out-Null
if ($s.start) { Start-ScheduledTask -TaskName $s.name -TaskPath '\' }
"""


def _ps_literal(text: str) -> str:
    return text.replace("'", "''")


def _win_tokens(execute: str, arguments: str) -> list[str]:
    """작업 동작의 토큰 — 실행 호스트와 무관하게 Windows 명령줄 규칙으로 가른다."""
    try:
        tokens = shlex.split(f"{execute} {arguments}", posix=False)
    except ValueError:
        tokens = f"{execute} {arguments}".split()
    return [t.strip('"').replace("\\", "/") for t in tokens]


class TaskScheduler(Backend):
    name = "task-scheduler"

    def ident(self, kind: str) -> str:
        return f"osk-{kind}-{tag(self.vault)}"

    def _ps(self, script: str) -> str:
        code = ("$ErrorActionPreference = 'Stop'\n"
                "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + script)
        return self._call(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                           base64.b64encode(code.encode("utf-16-le")).decode()])

    # 네 호출만 PowerShell에 닿는다 — 시험은 이 넷을 바꿔 끼운다.
    def _list(self) -> list[dict]:
        root = str(self.vault.root).replace("/", "\\").lower()
        return json.loads(self._ps(_LIST.replace("__ROOT__", _ps_literal(root))) or "[]")

    def _register(self, spec: dict) -> None:
        self._ps(_REGISTER.replace("__SPEC__", _ps_literal(json.dumps(spec))))

    def _export(self, path: str, name: str) -> str:
        return self._ps(f"Export-ScheduledTask -TaskName '{_ps_literal(name)}' -TaskPath '{_ps_literal(path)}'")

    def _unregister(self, path: str, name: str) -> None:
        self._ps(f"Unregister-ScheduledTask -TaskName '{_ps_literal(name)}' "
                 f"-TaskPath '{_ps_literal(path)}' -Confirm:$false")

    def entries(self) -> list[dict]:
        out = []
        for row in self._list():
            actions = [{"execute": a.get("execute", ""), "arguments": a.get("arguments", ""),
                        "workdir": a.get("workdir", "")} for a in row.get("actions") or []]
            triggers = row.get("triggers") or []
            trigger = None
            if len(triggers) == 1:
                at = re.search(r"T(\d\d:\d\d)", triggers[0].get("start") or "")
                daily = triggers[0].get("kind") == "MSFT_TaskDailyTrigger"
                trigger = [triggers[0].get("kind"), at.group(1) if daily and at else None]
            out.append({"id": row["path"] + row["name"], "name": row["name"], "path": row["path"],
                        "tokens": [t for a in actions for t in _win_tokens(a["execute"], a["arguments"])],
                        "definition": {"actions": actions, "trigger": trigger,
                                       "battery": bool(row.get("battery")), "limit": row.get("limit"),
                                       "enabled": row.get("enabled", True) is not False,
                                       "priority": row.get("priority")}})
        return out

    def _spec(self, kind: str, job: dict) -> dict:
        if kind == "growth":
            execute, arguments = job["python"], subprocess.list2cmdline(job["args"])
        else:
            # 작업에는 작업별 환경 변수가 없다 — `cmd.exe`가 켜는 키를 세우고 데몬을 떼어 띄운다.
            # `1&&`는 붙여 쓴다: 앞에 공백이 있으면 그 공백까지 값이 된다(GETTING-STARTED).
            execute = "cmd.exe"
            arguments = '/c set SYNC_ENABLED=1&& start "" "{}" "{}"'.format(job["python"], job["args"][0])
        return {"name": self.ident(kind), "execute": execute, "arguments": arguments,
                "workdir": str(self.vault.root), "at": job["at"],
                "minutes": GROWTH_MINUTES if kind == "growth" else 0, "priority": TASK_PRIORITY,
                "description": f"osk-system {kind} — {self.vault.root}", "start": kind == "sync"}

    def definition(self, kind: str, job: dict) -> dict:
        s = self._spec(kind, job)
        # 작업 스케줄러가 돌려주는 표기로 적는다 — 120분은 `PT2H`, 90분은 `PT1H30M`이다.
        # `PT120M`으로 적으면 등록한 작업이 늘 달라 보여 매번 다시 등록한다.
        hours, minutes = divmod(s["minutes"], 60)
        limit = "PT" + (f"{hours}H" if hours else "") + (f"{minutes}M" if minutes else "")
        return {"actions": [{"execute": s["execute"], "arguments": s["arguments"], "workdir": s["workdir"]}],
                "trigger": (["MSFT_TaskDailyTrigger", s["at"]] if kind == "growth"
                            else ["MSFT_TaskLogonTrigger", None]),
                "battery": False, "limit": limit if s["minutes"] else "PT0S",
                "enabled": True,          # 꺼 둔 작업은 다시 등록해 켠다 — 사용자가 고른 기능이다
                "priority": s["priority"]}    # 기본 7로 등록된 옛 작업도 다시 등록해 올린다

    def install(self, kind: str, job: dict, stamp: str) -> dict:
        spec = self._spec(kind, job)
        self._register(spec)
        return {"id": "\\" + spec["name"], "installed": True, **({"started": True} if spec["start"] else {})}

    def remove(self, entry: dict, stamp: str) -> dict:
        dest = backups() / f"{entry['name']}.osk-backup-{stamp}.xml"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(self._export(entry["path"], entry["name"]), encoding="utf-8")
        self._unregister(entry["path"], entry["name"])
        return {"id": entry["id"], "removed": True, "backup": str(dest)}


# ── macOS: launchd LaunchAgent ───────────────────────────────────────────
class Launchd(Backend):
    name = "launchd"

    def folder(self) -> Path:
        return Path.home() / "Library" / "LaunchAgents"

    def ident(self, kind: str) -> str:
        return f"com.osk-system.{kind}.{tag(self.vault)}"

    def plist(self, kind: str) -> Path:
        return self.folder() / f"{self.ident(kind)}.plist"

    def last_due(self, at: str, now: datetime | None = None) -> float | None:
        """기기 현지 시각으로 가장 최근에 지난 예정. 처음 등록·교체한 시각보다 앞서면 보충하지 않는다."""
        if not SCHEDULE_TIME.fullmatch(at):
            raise ValueError("--due expects HH:MM (00:00–23:59)")
        now = now or datetime.now()
        hour, minute = map(int, at.split(":"))
        slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)
        if slot.timestamp() > now.timestamp():
            # 어제의 같은 시각은 일광 절약 시간 전환일이면 24시간 전과 다르다.
            slot -= timedelta(days=1)
        since = slot.timestamp()
        try:
            if self.plist("growth").stat().st_mtime > since:
                return None
        except FileNotFoundError:
            pass  # 등록 없이 --due를 직접 부른 경우는 하루 기록만 본다.
        return since

    def _domain(self) -> str:
        return f"gui/{os.getuid() if hasattr(os, 'getuid') else 0}"

    def active(self, kind: str) -> bool:
        return self._ok(["launchctl", "print", f"{self._domain()}/{self.ident(kind)}"])

    def entries(self) -> list[dict]:
        out = []
        for file in sorted(self.folder().glob("*.plist")):
            try:
                raw = file.read_bytes()
                data = plistlib.loads(raw)
            except (OSError, ValueError, plistlib.InvalidFileException, ExpatError, LookupError, OverflowError):
                data = None
            label = data.get("Label") if isinstance(data, dict) else None
            if not isinstance(label, str) or not label or "/" in label or "\0" in label:
                # Keep the occupied filename visible even if we cannot identify its owner.
                out.append({"id": None, "name": None, "file": str(file), "tokens": [], "definition": None})
                continue
            args = data.get("ProgramArguments")
            tokens = [a for a in args if isinstance(a, str)] if isinstance(args, list) else (
                [data["Program"]] if isinstance(data.get("Program"), str) else [])
            out.append({"id": label, "name": label, "tokens": tokens, "file": str(file), "definition": data,
                        "digest": hashlib.sha256(raw).digest()})
        return out

    def conflict(self, kind: str, rows: list[dict], mine: list[dict]) -> str | None:
        """A label identifies a loaded job. Its filename is a separate resource."""
        counts = Counter(row["id"] for row in rows)
        labels = {row["id"] for row in mine}
        for label in sorted(labels | {self.ident(kind)}):
            if counts[label] > 1 or (counts[label] and label not in labels):
                return f"LaunchAgent label {label} is already in use. Check the conflicting registrations."
        target = self.plist(kind)
        if os.path.lexists(target) and not any(Path(row["file"]) == target for row in mine):
            return f"Cannot establish ownership of {target}. Inspect the existing file before continuing."
        if any(Path(row["file"]).is_symlink() for row in mine):
            return "A LaunchAgent file is a symbolic link. Inspect the registration before continuing."
        return None

    def definition(self, kind: str, job: dict) -> dict:
        log = str(Path.home() / "Library" / "Logs" / f"osk-{kind}-{tag(self.vault)}.log")
        env = {"PATH": LAUNCHD_PATH, "OSK_VAULT_ROOT": str(self.vault.root)}
        data = {"Label": self.ident(kind), "ProgramArguments": [job["python"], *job["args"]],
                "WorkingDirectory": str(self.vault.root), "EnvironmentVariables": env,
                "StandardOutPath": log, "StandardErrorPath": log, "ProcessType": "Background"}
        if kind == "sync":
            env["SYNC_ENABLED"] = "1"
            data.update(RunAtLoad=True, KeepAlive=True)
        else:
            hour, minute = job["at"].split(":")
            data["RunAtLoad"] = True
            data["ProgramArguments"] += ["--due", job["at"]]
            data["StartCalendarInterval"] = {"Hour": int(hour), "Minute": int(minute)}
        return data

    def install(self, kind: str, job: dict, stamp: str) -> dict:
        data = self.definition(kind, job)
        file = self.plist(kind)
        # A job can be loaded from outside ~/Library/LaunchAgents. Never adopt it by label.
        target = f"{self._domain()}/{data['Label']}"
        status = self._run(["launchctl", "print", target])
        if status.returncode != 113:
            reason = "already loaded" if not status.returncode else "could not verify availability"
            raise OSError(f"Cannot register LaunchAgent {target} — {reason}")
        payload = plistlib.dumps(data)
        core.atomic_create(file, payload)
        # Keep an open descriptor through bootstrap so even a same-content replacement is distinct.
        identity = None
        try:
            with file.open("rb") as created:
                identity = os.fstat(created.fileno())
                self._call(["launchctl", "bootstrap", self._domain(), str(file)])
        except OSError:
            # A timeout may leave an in-flight request, so let it propagate with the plist intact.
            # Even a reported failure only permits cleanup after confirming the service is absent.
            if (identity is not None and self._run(["launchctl", "print", target]).returncode == 113
                    and file.is_file() and os.path.samestat(identity, file.lstat()) and file.read_bytes() == payload):
                file.unlink()
            raise
        return {"id": data["Label"], "installed": True, "file": str(file)}

    def remove(self, entry: dict, stamp: str) -> dict:
        file = Path(entry["file"])
        def check_file():
            if file.is_symlink() or hashlib.sha256(file.read_bytes()).digest() != entry["digest"]:
                raise OSError(f"The LaunchAgent changed during removal. Inspect {file} and re-plan setup.")
        check_file()
        backup = _keep(file, file.name, stamp)
        target = f"{self._domain()}/{entry['id']}"
        result = self._run(["launchctl", "bootout", target])
        # A stale plist may already be unloaded. Only an explicit service-not-found (113)
        # confirms this. Missing access to the domain or failed bootout must retain the file.
        if result.returncode and self._run(["launchctl", "print", target]).returncode != 113:
            detail = _text(result.stderr or result.stdout).strip()[-300:]
            raise OSError(f"launchctl bootout {target} failed (exit {result.returncode}) — {detail}")
        check_file()
        file.unlink()
        return {"id": entry["id"], "removed": True, "backup": backup}


# ── Linux: systemd 사용자 유닛 ────────────────────────────────────────────
def _sd_quote(arg: str) -> str:
    """ExecStart의 인자 하나 — systemd는 `%`(지정자)와 `$`(환경 변수)를 먼저 푼다."""
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def _sd_value(text: str) -> str:
    return text.replace("%", "%%")


class Systemd(Backend):
    name = "systemd"

    def folder(self) -> Path:
        config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(config) / "systemd" / "user"

    def ident(self, kind: str) -> str:
        return f"osk-{kind}-{tag(self.vault)}"

    def active(self, kind: str) -> bool:
        # 켜짐 링크(`is-enabled`)만으로는 모른다 — `enable --now`는 링크를 만든 뒤 시작에서
        # 실패할 수 있다. 정기 실행은 timer를 본다(oneshot service는 실행 사이에 늘 꺼져 있다).
        unit = self.ident(kind) + (".timer" if kind == "growth" else ".service")
        return (self._ok(["systemctl", "--user", "is-enabled", unit])
                and self._ok(["systemctl", "--user", "is-active", unit]))

    def entries(self) -> list[dict]:
        out = []
        for file in sorted(self.folder().glob("*.service")):
            try:
                text = file.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            line = next((l.partition("=")[2] for l in text.splitlines()
                         if l.strip().startswith("ExecStart=")), "")
            try:
                tokens = shlex.split(line.strip().lstrip("-@:+!"))
            except ValueError:
                tokens = line.split()
            tokens = [t.replace("%%", "%").replace("$$", "$") for t in tokens]   # _sd_quote의 역
            files = {file.name: text}
            timer = file.with_suffix(".timer")
            if timer.is_file():
                files[timer.name] = timer.read_text(encoding="utf-8")
            out.append({"id": file.stem, "name": file.stem, "tokens": tokens,
                        "files": [str(file.parent / n) for n in files], "definition": files})
        return out

    def definition(self, kind: str, job: dict) -> dict:
        unit, root = self.ident(kind), _sd_value(str(self.vault.root))
        start = " ".join(_sd_quote(a) for a in [job["python"], *job["args"]])
        env = f'Environment="OSK_VAULT_ROOT={root}"\n'
        if kind == "sync":
            service = ("[Unit]\nDescription=osk-system sync daemon (git only)\n"
                       "After=network-online.target\nWants=network-online.target\n\n"
                       f"[Service]\nType=simple\nWorkingDirectory={root}\n{env}"
                       f"Environment=SYNC_ENABLED=1\nExecStart={start}\nRestart=always\nRestartSec=5\n\n"
                       "[Install]\nWantedBy=default.target\n")
            return {f"{unit}.service": service}
        service = ("[Unit]\nDescription=osk-system daily growth run\n\n"
                   f"[Service]\nType=oneshot\nWorkingDirectory={root}\n{env}"
                   f"ExecStart={start}\nTimeoutStartSec={GROWTH_MINUTES}min\n")
        timer = ("[Unit]\nDescription=osk-system daily growth run\n\n"
                 f"[Timer]\nOnCalendar=*-*-* {job['at']}:00\nPersistent=true\nUnit={unit}.service\n\n"
                 "[Install]\nWantedBy=timers.target\n")
        return {f"{unit}.service": service, f"{unit}.timer": timer}

    def install(self, kind: str, job: dict, stamp: str) -> dict:
        files = self.definition(kind, job)
        self.folder().mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            core.atomic_write(self.folder() / name, text.encode("utf-8"))
        unit = self.ident(kind) + (".timer" if kind == "growth" else ".service")
        self._call(["systemctl", "--user", "daemon-reload"])
        self._call(["systemctl", "--user", "enable", "--now", unit])
        return {"id": self.ident(kind), "installed": True, "files": [str(self.folder() / n) for n in files]}

    def remove(self, entry: dict, stamp: str) -> dict:
        backup = [_keep(Path(f), Path(f).name, stamp) for f in entry["files"]]
        units = sorted((Path(f).name for f in entry["files"]), key=lambda n: not n.endswith(".timer"))
        self._call(["systemctl", "--user", "disable", "--now", *units], check=False)
        for f in entry["files"]:
            Path(f).unlink(missing_ok=True)
        self._call(["systemctl", "--user", "daemon-reload"], check=False)
        return {"id": entry["id"], "removed": True, "backup": backup}


def backend(vault: Vault, run=None) -> Backend | None:
    """이 기기의 서비스 관리자 — 없으면 None(수동 절차를 따른다)."""
    if os.name == "nt":
        return TaskScheduler(vault, run)
    if sys.platform == "darwin":
        return Launchd(vault, run)
    return Systemd(vault, run) if shutil.which("systemctl") else None


def display(manager: Backend, kind: str, job: dict) -> str:
    """확인할 계획에도 launchd가 더하는 --due와 시각을 그대로 보인다."""
    args = (manager.definition(kind, job)["ProgramArguments"] if isinstance(manager, Launchd)
            else [job["python"], *job["args"]])
    return core.shell_join(args)


def plan(vault: Vault, manager: Backend | None, kind: str, job: dict | None, uninstall: bool) -> dict:
    """등록 하나의 조치 — `keep`·`add`·`replace`·`remove`·`absent`. 이 vault의 옛 등록은
    `remove`에 싣고, 이 vault를 부르지만 osk 등록이 아닌 것은 `notes`로 알린다."""
    if manager is None:
        # 등록할 수 없다는 뜻이지 걷을 것이 있다는 뜻이 아니다 — 해제는 다른 등록의 해제를 막지 않는다.
        if uninstall:
            return {"action": "absent", "notes": ["No service manager found on this device — there is no OS registration to remove"]}
        return {"action": "error", "error": (
            "Could not find a service manager on this device (Task Scheduler, launchd, systemd) — follow "
            "the manual steps in SETUP")}
    out: dict = {"backend": manager.name, "id": manager.ident(kind)}
    try:
        rows = manager.entries()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {**out, "action": "error", "error": f"Failed to read registration: {e}"}
    return _plan_entries(vault, manager, kind, job, uninstall, rows)


def _plan_entries(vault: Vault, manager: Backend, kind: str, job: dict | None, uninstall: bool,
                  rows: list[dict]) -> dict:
    out = {"backend": manager.name, "id": manager.ident(kind)}
    mine = [r for r in rows if owns(vault, kind, r["name"], r["tokens"])]
    if isinstance(manager, Launchd):
        if invalid := sum(r["definition"] is None for r in rows):
            out["notes"] = [f"Skipped unreadable or invalid LaunchAgent files ({invalid})."]
        if error := manager.conflict(kind, rows, mine):
            return {**out, "action": "error", "error": error}
    inside = base.fold(str(vault.root)) + "/"
    others = [r["id"] for r in rows if not any(owns(vault, k, r["name"], r["tokens"]) for k in KINDS)
              and any(base.fold(t).startswith(inside) for t in r["tokens"])]
    if others:
        out.setdefault("notes", []).extend(f"{i}: Another registration targets this vault — leaving it untouched"
                                           for i in others)
    if uninstall:
        out["action"] = "remove" if mine else "absent"
    elif (len(mine) == 1 and mine[0]["name"] == manager.ident(kind)
          and mine[0]["definition"] == manager.definition(kind, job) and manager.active(kind)):
        out["action"] = "keep"
    else:
        out["action"] = "replace" if mine else "add"
    if mine and out["action"] != "keep":
        out["remove"] = [r["id"] for r in mine]
    if job and not uninstall:
        out["command"] = display(manager, kind, job) + (f" — daily at {job['at']}" if job.get("at") else " — at login")
    return out


def apply(vault: Vault, manager: Backend, kind: str, job: dict | None, approved: dict, uninstall: bool,
          stamp: str) -> dict:
    """확인한 조치를 한다 — 실행 직전에 다시 계획해, 확인한 것과 다르면 하지 않는다."""
    step = {"step": f"{kind} ({manager.name})"}
    # Recheck and act on one listing. A second scan could substitute another file with the same label.
    entries = manager.entries()
    now = _plan_entries(vault, manager, kind, job, uninstall, entries)
    if now.get("error"):
        return {**step, "ok": False, "error": now["error"]}
    if (now.get("action"), now.get("remove")) != (approved.get("action"), approved.get("remove")):
        return {**step, "ok": False, "error": (
            "Registration changed after confirmation — no changes were applied. Re-plan setup and get "
            "confirmation again")}
    done, backups_ = [], []
    rows = {r["id"]: r for r in entries}
    for ident in now.get("remove", []):
        result = manager.remove(rows[ident], stamp)
        done.append(result["id"])
        backups_ += result["backup"] if isinstance(result["backup"], list) else [result["backup"]]
    if not uninstall and now["action"] in ("add", "replace"):
        done.append(manager.install(kind, job, stamp)["id"])
    return {**step, "ok": True, "action": now["action"], "done": done,
            **({"backups": backups_} if backups_ else {})}
