"""Resolve retired Codex/Claude Desktop binaries within the configured installation."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess


SEMVER = r'\d+\.\d+\.\d+(?:-[\w.]+)?'
_MSIX_CODEX_RE = re.compile(r'openai\.codex_[^\\/:*?"<>|]+__([a-z0-9]+)', re.IGNORECASE)
_MSIX_FAMILY_RE = re.compile(r'openai\.codex_([a-z0-9]+)', re.IGNORECASE)
_MSIX_REG_KEY = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages'


def find(adapter) -> str | None:
    """Use the same CLI discovery for setup and its follow-up check."""
    found = max((p for p in adapter.cli_candidates() if p.is_file()),
                key=lambda p: p.stat().st_mtime, default=None)
    path = found or shutil.which(adapter.fork_cli or adapter.cli)
    return Path(path).as_posix() if path else None


def _legacy_codex(path: Path) -> bool:
    return bool(path.is_absolute() and path.name.lower() == 'codex.exe'
                and re.fullmatch(r'[0-9a-f]{16}', path.parent.name)
                and [p.name.lower() for p in list(path.parents)[1:4]] == ['bin', 'codex', 'openai'])


def _msix_codex_publisher(path: Path) -> str | None:
    parents = list(path.parents)
    if not (path.is_absolute() and path.name.lower() == 'codex.exe' and len(parents) >= 4
            and [p.name.lower() for p in parents[:2]] == ['resources', 'app']
            and parents[3].name.lower() == 'windowsapps'):
        return None
    match = _MSIX_CODEX_RE.fullmatch(parents[2].name)
    return match[1].lower() if match else None


def _managed_codex(path: Path) -> bool:
    return _legacy_codex(path) or bool(_msix_codex_publisher(path))


def _msix_publishers(local: Path | None) -> set[str]:
    packages = local / 'Packages' if local else None
    if not packages or not packages.is_dir():
        return set()
    out = set()
    for folder in packages.glob('OpenAI.Codex_*'):
        match = _MSIX_FAMILY_RE.fullmatch(folder.name) if folder.is_dir() else None
        if match:
            out.add(match[1].lower())
    return out


def _msix_dir_codex(publishers: set[str], apps_dir: Path, exe_name: str) -> list[Path]:
    try:
        entries = sorted(apps_dir.iterdir())
    except OSError:
        return []
    apps_resolved = apps_dir.resolve()
    found = []
    for pkg in entries:
        match = _MSIX_CODEX_RE.fullmatch(pkg.name)
        if not match or match[1].lower() not in publishers:
            continue
        candidate = pkg / 'app' / 'resources' / exe_name
        if candidate.is_file() and candidate.resolve().parents[3] == apps_resolved:
            found.append(candidate)
    return found


def _reg_package_root(repo, name: str) -> str | None:
    import winreg
    try:
        with winreg.OpenKey(repo, name) as pkg:
            root_str, _ = winreg.QueryValueEx(pkg, 'PackageRootFolder')
        return root_str if isinstance(root_str, str) else None
    except OSError:
        return None


def _msix_registry_codex(publishers: set[str], apps_dir: Path, exe_name: str) -> list[Path]:
    """Non-admin Windows blocks listing WindowsApps; read installed package roots from HKCU."""
    if os.name != 'nt' or not publishers:
        return []
    import winreg
    apps_resolved, found = apps_dir.resolve(), []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MSIX_REG_KEY) as repo:
            for i in range(winreg.QueryInfoKey(repo)[0]):
                name = winreg.EnumKey(repo, i)
                match = _MSIX_CODEX_RE.fullmatch(name)
                root_str = _reg_package_root(repo, name) if match and match[1].lower() in publishers else None
                candidate = Path(root_str) / 'app' / 'resources' / exe_name if root_str else None
                if candidate and candidate.is_file() and candidate.resolve().parents[3] == apps_resolved:
                    found.append(candidate)
    except OSError:
        return found
    return found


def msix_codex_candidates(local: Path | None = None, *, apps_dir: Path | None = None,
                          publishers: set[str] | None = None, exe_name: str = 'codex.exe') -> list[Path]:
    """Store(MSIX) Codex Desktop binaries (`WindowsApps/OpenAI.Codex_*/app/resources/codex.exe`)."""
    if publishers is None:
        base = local or (Path(os.environ['LOCALAPPDATA']) if os.environ.get('LOCALAPPDATA') else None)
        publishers = _msix_publishers(base)
    if not publishers:
        return []
    root = apps_dir or Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'WindowsApps'
    return _msix_dir_codex(publishers, root, exe_name) or _msix_registry_codex(publishers, root, exe_name)


def version_order(version: str) -> tuple:
    """Prefer a release over its prereleases, then numeric alpha/beta order."""
    base, _, suffix = version.partition('-')
    return (*map(int, base.split('.')), not bool(suffix),
            tuple((0, int(v)) if v.isdigit() else (1, v) for v in suffix.split('.')))


def codex_version(candidate, env=None) -> str | None:
    try:
        result = subprocess.run([str(candidate), '--version'], env=env, shell=False,
                                capture_output=True, text=True, encoding='utf-8', timeout=5,
                                creationflags=0x08000000 if os.name == 'nt' else 0)
        match = re.fullmatch(r'codex-cli (' + SEMVER + r')\s*', result.stdout)
        return match[1] if result.returncode == 0 and match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def process_table() -> dict[int, tuple[int, str]]:
    """Windows only: {pid: (parent pid, image name)} of the running processes; {} if no snapshot."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                    ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                    ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                    ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long),
                    ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = k32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == wintypes.HANDLE(-1).value:
        return {}
    table, entry = {}, Entry(dwSize=ctypes.sizeof(Entry))
    try:
        ok = k32.Process32FirstW(snapshot, entry)
        while ok:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            ok = k32.Process32NextW(snapshot, entry)
    finally:
        k32.CloseHandle(snapshot)
    return table


def process_created(pid: int) -> int | None:
    """Windows only: when the process started (FILETIME ticks); None if it cannot be opened."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
    finally:
        k32.CloseHandle(handle)


def _ancestors():
    """(image name, full path or '') of this process's ancestors, nearest first."""
    if os.name != 'nt':
        return  # ponytail: managed Desktop binaries exist only in the Windows layout; add ps/proc with one.
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    table = process_table()
    pid, seen = os.getpid(), set()
    while pid in table and pid not in seen:
        seen.add(pid)
        pid = table[pid][0]
        if pid not in table or pid in seen:
            return
        path, handle = '', k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                buffer, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
                if k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                    path = buffer.value
            finally:
                k32.CloseHandle(handle)
        yield table[pid][1], path


def codex_ancestor() -> str | None:
    """The nearest Codex ancestor — the one that emitted this hook — when Desktop manages it."""
    for name, path in _ancestors():
        if name.lower() == 'codex.exe':
            return path if path and _managed_codex(Path(path)) else None
    return None


# A hook's detached worker no longer descends from Codex: the hook names the binary here.
DESKTOP_ENV = 'OSK_CODEX_DESKTOP'


def runtime_codex() -> str | None:
    """Codex hooks lack CODEX_VERSION. Only the nearest Codex ancestor emitted this hook;
    use it when it is Desktop-managed, otherwise stay with the transcript's version."""
    named = os.environ.get(DESKTOP_ENV)
    path = codex_ancestor() if named is None else named if _managed_codex(Path(named)) else None
    return codex_version(path) if path else None


def _claude_desktop(base: Path) -> bool:
    """Desktop's `claude-code` folder: under `Claude` (an installer's or the MSIX LocalCache's
    Roaming folder) or under `Claude-Data/claude_<package>` (app 3.16 and later)."""
    owner = base.parent.name.lower()
    return base.name.lower() == 'claude-code' and (
        owner == 'claude' or bool(re.fullmatch(r'claude_[a-z0-9]+', owner))
        and base.parent.parent.name.lower() == 'claude-data')


def _moved(base: Path) -> Path:
    """The same installation after Desktop moved it. App 3.16 moved a store install's data from
    `Packages/Claude_<package>/LocalCache/Roaming/Claude` to `%LOCALAPPDATA%/Claude-Data/claude_<package>`
    and left the old folder empty, so a pin into it follows that package's new folder (10-21).
    A pin written inside the package saw that folder as `%APPDATA%/Claude`, which does not exist
    outside it (the scheduled task): it names no package, so it follows the one Claude-Data install
    when there is exactly one (#257)."""
    package = next((p.name for p in base.parents if p.parent.name.lower() == 'packages'
                    and p.name.lower().startswith('claude_')), None)
    local = os.environ.get('LOCALAPPDATA')
    if base.is_dir() or not local:
        return base
    if package:
        moved = Path(local) / 'Claude-Data' / package.lower() / 'claude-code'
        return moved if moved.is_dir() else base
    if base.parent.parent.name.lower() == 'roaming':
        found = [p for p in (Path(local) / 'Claude-Data').glob('claude_*/claude-code') if p.is_dir()]
        return found[0] if len(found) == 1 else base
    return base  # ponytail: only these two moves are known; follow others once one is seen.


def _codex_siblings(path: Path) -> list[Path]:
    pub = _msix_codex_publisher(path)
    if pub:
        return msix_codex_candidates(apps_dir=path.parents[3], publishers={pub}, exe_name=path.name)
    found = []
    if path.parent.parent.is_dir():
        root = path.parent.parent.resolve()
        for directory in sorted(path.parent.parent.iterdir()):
            candidate = directory / path.name
            if (re.fullmatch(r'[0-9a-f]{16}', directory.name) and candidate.is_file()
                    and candidate.resolve().parent.parent == root):
                found.append(candidate)
    if os.name == 'nt' and os.environ.get('LOCALAPPDATA'):
        local = Path(os.environ['LOCALAPPDATA'])
        # A `%LOCALAPPDATA%/OpenAI/Codex/bin/<hash>` pin also sees the one installed MSIX package.
        if len(path.parents) > 4 and path.parents[4].resolve() == local.resolve() and len(_msix_publishers(local)) == 1:
            found.extend(msix_codex_candidates(local, exe_name=path.name))
    return found


def _resolve_codex(executable: str, path: Path, version: str | None, env) -> str:
    if version is not None and path.is_file() and codex_version(path, env) == version:
        return executable
    matches = []
    for candidate in _codex_siblings(path):
        found = codex_version(candidate, env)
        if found and (version is None or found == version):
            matches.append((version_order(found), str(candidate)))
    if not matches:
        raise ValueError('matching Codex Desktop CLI is unavailable; review remains pending')
    return max(matches)[1]


def resolve(executable: str, *, version: str | None = None, env=None) -> str:
    path = Path(executable)
    # Desktop uses <version>/claude.exe or <version>/<build hash>/claude.exe.
    # Follow only the source's version within the configured installation.
    release = path.parent
    if re.fullmatch(r'[0-9a-f]{12}', release.name):
        release = release.parent
    base = release.parent
    if (path.is_absolute() and path.name.lower() in ('claude', 'claude.exe')
            and re.fullmatch(SEMVER, release.name) and _claude_desktop(base)):
        if version is not None and not re.fullmatch(SEMVER, version):
            raise ValueError('matching Claude Desktop CLI is unavailable; review remains pending')
        if (version is None or version == release.name) and path.is_file() and (
                path.resolve() == base.resolve() / path.relative_to(base)):
            return executable
        base = _moved(base)
        if not base.is_dir():
            raise ValueError('matching Claude Desktop CLI is unavailable; review remains pending')
        installed = []
        for directory in ([base / version] if version else base.iterdir()):
            if not re.fullmatch(SEMVER, directory.name):
                continue
            for candidate in [directory / path.name, *directory.glob('*/' + path.name)]:
                if candidate.parent != directory and not re.fullmatch(r'[0-9a-f]{12}', candidate.parent.name):
                    continue
                if candidate.is_file() and candidate.resolve() == base.resolve() / candidate.relative_to(base):
                    installed.append((version_order(directory.name), str(candidate)))
        if not installed:
            raise ValueError('matching Claude Desktop CLI is unavailable; review remains pending')
        newest = max(v for v, _ in installed)
        choices = [p for v, p in installed if v == newest]
        if len(choices) != 1:
            raise ValueError('matching Claude Desktop CLI is ambiguous; pin the source build explicitly')
        return choices[0]
    # Only Desktop's versioned directory is relocatable. PATH entries and other
    # installations remain explicitly pinned; bin/codex.exe may be much older.
    if not _managed_codex(path):
        return executable
    return _resolve_codex(executable, path, version, env)
