"""프로젝트 결속에서 제외하는 대화와 작업 폴더(시행령 §3 10항).

판별은 작업 폴더의 경로 모양으로 한다(Mechanism §6-2 6항): 하네스가 관리하는 뿌리 폴더와
그 아래의 모양이며, 확인한 하네스 판본을 함께 적는다. 엔진의 규칙(`RULES`)과 동기화되는 대장
`_ledger/workspaces.jsonl`의 규칙(`kind: "rule"`)이 같은 형식이다. Git 저장소는 판별하지
않는다 — 그 키는 저장소 동일성으로 구별된다. 단, 범용 폴더와 하네스 설정 폴더 자체는
Git 여부와 무관하게 제외한다. 작업 폴더가 하나로 정해지지 않은 경우와 마찬가지로
훅은 프로젝트 키 대신 결속할 수 없는 대화별 표지를 건넨다.

일회성 작업 폴더의 프로젝트 키는 결속하지 않고 그 키에 선 결속도 따르지 않는다. 판별은 대화에 묶는다 —
포착이 그 대화의 작업 폴더로 한 번 판별해 커서에 고정하고, 포착·인용·검토가 그것을 쓴다. 프로젝트 키만
받는 쓰기 도구는 그 프로세스가 선 작업 폴더로 판정한다(`enter`·`is_one_off`). 같은 이름의 정상
저장소 키는 다른 프로세스의 일이라 영향을 받지 않는다.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

from . import core, env_boot
from .vault import Vault

# A slash cannot occur in a project folder's basename. Scope memory needs a
# session argument even when there is no project. Give each conversation a
# stable, non-bindable handle so MCP never has to guess from its process cwd.
_NO_PROJECT = "@osk/no-project/"
FOLDER_HINT = ("This chat has no project folder. To group future chats, open one dedicated project folder.")


def unbound_key(conversation: str) -> str:
    return _NO_PROJECT + hashlib.sha256(conversation.encode()).hexdigest()[:16]


def unbound(key: str | None) -> bool:
    return (key or "").strip().startswith(_NO_PROJECT)


def no_project() -> dict:
    return {"one_off": True, "no_project": True, "warning": FOLDER_HINT}


def ledger_path(vault: Vault) -> Path:
    """사용자가 더한 판별 규칙의 대장 — 동기화된다."""
    return vault.ledger / "workspaces.jsonl"


# 운영 기기(Windows)에서 확인한 규칙이다(2026-10-11, #179; Claude-Data는 2026-10-29).
RULES = (
    {"kind": "rule", "harness": "codex", "os": "nt", "version": "0.171.0-alpha.13.2",
     "root": "~/Documents/Codex", "shape": r"\d{4}-\d{2}-\d{2}(?:/(?:task(?:-\d+)?/)?[^/]+|-[^/]+)",
     "note": "Codex Desktop conversation folder — the same rule applies to Claude Code sessions run here"},
    {"kind": "rule", "harness": "claude", "os": "nt", "version": "2.1.281",
     "root": "%APPDATA%/Claude/scratch-workspaces",
     "shape": r"[0-9a-f-]{36}/[0-9a-f-]{36}/scratch-\d{4}-\d{2}-\d{2}-[0-9a-f]{6}",
     "note": "Claude Desktop scratch workspace"},
    {"kind": "rule", "harness": "claude", "os": "nt", "version": "2.1.308",
     "root": "%LOCALAPPDATA%/Claude-Data/claude_pzs8sxrjxfjjc/scratch-workspaces",
     "shape": r"[0-9a-f-]{36}/[0-9a-f-]{36}/scratch-\d{4}-\d{2}-\d{2}-[0-9a-f]{6}",
     "note": "Scratch workspace for Claude Desktop 3.16 and later — data for Store installations moved to "
             "Claude-Data"},
    {"kind": "rule", "harness": "antigravity", "os": "nt", "version": "2.36.0",
     "root": "~/.gemini/antigravity/playground", "shape": r"[a-z]+(?:-[a-z]+)+",
     "note": "Antigravity playground"},
)


# Reported paths, not locally verified builds. These roots can also contain
# ordinary projects. Only the generated shapes count until verified locally.
_DATE = r"[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])"
_SLUG = r"(?:task(?:-[0-9]+)?|[a-z0-9]+(?:-[a-z0-9]+)+)"
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def _defaults(platform: str) -> tuple:
    if platform not in ("darwin", "linux"):
        return RULES
    claude = "~/Library/Application Support" if platform == "darwin" else "~/.config"
    return (
        {"kind": "rule", "harness": "codex", "shape_only": True,
         "root": "~/Documents/Codex", "shape": rf"{_DATE}[-/]{_SLUG}",
         "note": "macOS reports openai/codex#54180 and #39678. Linux layout is inferred."},
        {"kind": "rule", "harness": "claude", "shape_only": True,
         "root": f"{claude}/Claude/scratch-workspaces",
         "shape": rf"(?:{_UUID}/){{1,2}}scratch-{_DATE}-[0-9a-f]{{6}}",
         "note": "Claude scratch folders reported in anthropics/claude-code#105076 and #98285."},
        {"kind": "rule", "harness": "antigravity", "shape_only": True,
         "root": "~/.gemini/antigravity/playground", "shape": r"[a-z]+(?:-[a-z]+)+",
         "note": "Antigravity playground reported in Google AI Developers Forum topics 129311 and 111708."},
    )


def rules(vault: Vault) -> list[dict]:
    """이 기기의 OS에 맞는 규칙. 대장의 규칙(나중 것부터)이 엔진 규칙보다 먼저다 — 같은 뿌리를 다시
    확인해 더한 규칙이 앞선다. 대장을 읽지 못하면 엔진 규칙만 쓴다."""
    try:
        extra = [r for r in core.ledger_read(ledger_path(vault)) if r.get("kind") == "rule"]
    except (OSError, ValueError):
        extra = []
    return [r for r in (*reversed(extra), *_defaults(sys.platform)) if r.get("os") in (None, os.name)]


def _clean_path(text: str) -> str:
    r"""Windows 확장 길이 접두어(`\\?\`, `\\?\UNC\`)를 벗긴다 — `Path.resolve()`의 앵커를 맞추기 위해서다."""
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _root(rule: dict) -> Path | None:
    text = _clean_path(os.path.expandvars(os.path.expanduser(str(rule.get("root") or ""))))
    if not text or "%" in text or "$" in text:     # 정의되지 않은 환경 변수
        return None
    try:
        root = env_boot.directory_spelling(Path(text).resolve())
    except OSError:
        return None
    # 드라이브·파일시스템 뿌리나 홈 폴더 자체는 일회성 작업 폴더의 뿌리가 아니다 — 모든 폴더가 걸린다
    return None if root == root.parent or root == env_boot.directory_spelling(Path.home().resolve()) else root


def _line(version) -> tuple:
    """판본의 주·부 번호. 고침 번호만 다른 판은 같은 판본으로 본다 — 작업 공간의 모양은 기능 판에서 바뀐다."""
    return tuple(int(n) for n in re.findall(r"\d+", str(version or ""))[:2])


def _redirected_folders():
    """Windows may move the user's folders to another drive or OneDrive."""
    if os.name != "nt":
        return
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            for name in ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}"):
                try:
                    value, kind = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                    path = Path(os.path.expandvars(value))
                    if path.is_absolute():
                        yield path
    except OSError:
        return


@lru_cache(maxsize=4)
def _general_folders(home: Path) -> set[Path]:
    # Exact matches only. A Git repository or ordinary topic inside Documents
    # is still a project. Do not put these folders in the subtree RULES.
    folders = {home, home / ".gemini/config", home / "Desktop", home / "Documents", home / "Downloads",
               *_redirected_folders()}
    for folder in tuple(folders):
        try:
            folders.add(env_boot.directory_spelling(folder.resolve()))
        except (OSError, RuntimeError, ValueError):
            continue
    return folders


def judge(vault: Vault, harness: str, cwd: str | None, version: str | None = None) -> dict | None:
    """작업 폴더가 어느 규칙의 뿌리 아래면 그 판정, 아니면 None. 뿌리 아래에서 규칙에 없는 모양이나
    규칙을 확인한 판본과 주·부 번호가 다른 하네스 판본은 일회성으로 둔 채 `warning`으로 알린다.
    실측 전인 추정 규칙은 모양이 맞을 때만 적용하고 판본을 비교하지 않는다.
    동기화된 규칙이 깨졌으면 그 규칙만 건너뛴다."""
    if not cwd:
        return None
    try:
        path = env_boot.directory_spelling(Path(_clean_path(cwd)).resolve())
        if path == path.parent or path in _general_folders(Path.home()):
            return no_project()
    except (OSError, RuntimeError, ValueError):
        return None
    for rule in rules(vault):
        try:
            root = _root(rule)
            rel = path.relative_to(root) if root else None
            fits = bool(rel and rel.parts) and re.match(rf"(?:{rule['shape']})(?:/|$)", rel.as_posix())
            name, confirmed = str(rule["harness"]), rule.get("version")
        except (ValueError, KeyError, TypeError, re.error):
            continue
        if rel is None or not rel.parts or (rule.get("shape_only") and not fits):
            continue
        if any((p / ".git").exists() for p in (path, *path.parents)):
            return None             # Git 저장소의 키는 저장소 동일성으로 구별된다
        out = {"one_off": True, "harness": name, "root": rule["root"], "cwd": str(path), "version": version}
        if not fits:
            out["warning"] = (f"The path {rel.as_posix()} under `{rule['root']}` does not match the "
                              "expected pattern — no binding was created. Recheck the rules for one-off "
                              "working folders (SETUP: one-off working folders).")
        elif confirmed and version and harness == name and _line(version) != _line(confirmed):
            out["warning"] = (f"{harness} {version} differs from the version used to verify the rules ("
                              f"{confirmed}) — recheck the rules for one-off working folders (SETUP: "
                              "one-off working folders).")
        return out
    return None


def add(vault: Vault, harness: str, root: str, shape: str, version: str, note: str = "") -> dict:
    """규칙 하나를 대장에 더한다 — 규칙이 없는 하네스의 일회성 작업 폴더을 설치하는 에이전트가
    적는다. 이 기기의 OS에 묶는다. 대장 행도 작업 트리의 변경이라 변경 잠금 안에서 쓴다."""
    re.compile(shape)
    if not all(isinstance(v, str) and v.strip() for v in (harness, root, shape, version)):
        raise ValueError("harness, root, shape and version are required")
    with core.mutation_lock(vault):
        return core.ledger_append(ledger_path(vault), {"kind": "rule", "harness": harness, "os": os.name,
                                           "version": version, "root": root, "shape": shape,
                                           "note": note})


# 저장소 → (이 프로세스가 선 작업 폴더의 키, 판별). 판별은 그 저장소의 규칙으로 하므로 저장소마다 둔다.
_here: dict[Vault, tuple[str, dict | None]] = {}


def enter(vault: Vault, cwd: str | None) -> dict | None:
    """이 프로세스가 선 작업 폴더를 판별해 둔다 — 훅은 그 대화의 작업 폴더로 부른다. 부르지 않은
    프로세스(MCP 서버 등)는 처음 물을 때 자기 작업 폴더로 정한다."""
    found = judge(vault, "", cwd) if cwd else None
    # A generic MCP cwd cannot hide a real project with the same basename.
    name = Path(_clean_path(cwd)).name if cwd and not (found or {}).get("no_project") else ""
    _here[vault] = (name, found)
    return found


def is_one_off(vault: Vault, key: str | None) -> bool:
    """`key`가 이 프로세스가 선 일회성 작업 폴더의 키인가. 키 문자열만으로 정하지 않는다 — 같은
    이름의 저장소 키가 다른 세션에 따로 있을 수 있다. 대화를 아는 자리(포착·인용·검토)는 그 대화에
    고정한 판별을 쓴다(`integration`)."""
    if unbound(key):
        return True
    if vault not in _here:
        enter(vault, os.getcwd())
    here, found = _here[vault]
    key = (key or "").strip()
    return bool(key) and key == here and bool((found or {}).get("one_off"))
