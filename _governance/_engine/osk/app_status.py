"""One app, one verdict. Shared by setup and the read-only connection check."""
from __future__ import annotations

from . import app_selection, harness
from .vault import Vault


_TITLES = {"codex-desktop": "Codex Desktop", "codex-cli": "Codex CLI", "kiro": "Kiro IDE"}


def _apps(selected: list[str] | None, hosts: dict) -> list[str]:
    # Keep failed selections. An old run can suggest a legacy app, but must not
    # bring an explicitly removed app back after uninstall.
    apps = list(selected or [])
    covered = set(map(app_selection.host, apps))
    for name, h in hosts.items():
        if name not in covered and (h["registered"] or (selected is None and h["seen"])):
            apps.append(name)
    codex = hosts.get("codex")
    if "codex" in apps:
        i = apps.index("codex")
        variants = codex["codex_apps"]
        if variants:
            apps[i:i+1] = sorted(variants)
    elif codex and codex["registered"]:
        # The shared registration can be verified in a second app without rerunning setup.
        for name, status in codex["codex_apps"].items():
            if name not in apps and status["checks"]["mcp"]:
                apps.append(name)
    return apps


def _connection(app: str, host: dict) -> str:
    if host["config_unreadable"]:
        return "unknown"
    status = host["activation"]
    if app in app_selection.CODEX_APPS:
        status = host["codex_apps"].get(app, host["codex_registration"])
    state = status["state"]
    if state in ("unused", "hooks_only") or status.get("mcp_attributed") is None or host.get("mcp_failed"):
        return "connect"
    if state == "untrusted" or host.get("trust_needed"):
        return "trust"
    if host.get("hooks_failed") or state == "mcp_only":
        return "capture"
    if state == "partial":
        return "unknown" if status["mcp_attributed"] is False else "capture"
    if status["trust_unknown"] or status["mcp_attributed"] is False:
        return "unknown"
    if state == "pending":
        return "verify"
    if app == "codex" or state != "active":
        return "unknown"
    return "connected"


def _row(app: str, host: dict, current: str | None) -> dict:
    status = _connection(app, host)
    required = None if status == "connected" else status
    recommended = None
    adapter = harness.get(host["harness"])
    if adapter.fork and app not in ("codex", "codex-desktop"):
        issue = host.get("fork_issue")
        if issue:
            if not required:
                status = "fork_unknown" if issue == "unknown" else "fork_disconnected"
            if issue != "disabled":
                recommended = "check" if issue == "unknown" else issue
    return {"app": app, "title": _TITLES.get(app, adapter.title), "current": current == app,
            "status": status, "required": required, "recommended": recommended}


def build(vault: Vault, hosts: list[dict], current: str | None = None) -> dict:
    by_name = {h["harness"]: h for h in hosts}
    try:
        selected = app_selection.read(vault)
    except (ValueError, OSError):
        # An incomplete list cannot support the claim that every app works.
        return {"apps": [], "complete": False, "list_unreadable": True}
    rows = [_row(app, by_name[app_selection.host(app)], current) for app in _apps(selected, by_name)]
    connected = sum(r["status"] == "connected" for r in rows)
    warnings = sum(r["status"] == "fork_disconnected" for r in rows)
    return {"apps": rows, "connected": connected, "warnings": warnings,
            "needs_attention": len(rows) - connected - warnings,
            "complete": bool(rows) and connected == len(rows)}


_LABELS = {
    "connect": ("Not connected", "연결 안 됨"),
    "trust": ("Permission needed", "권한 확인 필요"),
    "capture": ("Tracking incomplete", "추적 안 됨"),
    "verify": ("Check in a new chat", "새 대화 확인 필요"),
    "unknown": ("Needs checking", "확인 필요"),
    "fork_unknown": ("Check fork", "fork 확인 필요"),
    "fork_disconnected": ("[Warning] Fork not connected", "[경고] fork 연결 안 됨"),
    "connected": ("Connected", "연결됨"),
}

_ACTIONS = {
    "connect": ("Ask to connect OSK.", "“OSK 연결해 줘”라고 요청하세요."),
    "trust": ("Check the app's permissions for OSK.", "앱에서 OSK 실행 권한을 확인하세요."),
    "capture": ("Ask to check conversation tracking.", "“OSK 대화 추적을 점검해 줘”라고 요청하세요."),
    "verify": ("Send “Verify OSK activation” first in a new chat. After the reply, ask “Is OSK working?”",
               "새 대화에서 “osk 활성화 확인”을 보내세요. 첫 답변 뒤 “OSK 지금 잘 돼?”라고 물어보세요."),
    "unknown": ("Ask to check the OSK connection.", "“OSK 연결을 점검해 줘”라고 요청하세요."),
    "install": ("Install the CLI for background review.", "자동 정리에 필요한 CLI를 설치하세요."),
    "login": ("Ask for help signing in to the CLI for background review.",
              "자동 정리를 쓰려면 “CLI 로그인 도와줘”라고 요청하세요."),
    "configure": ("Ask to set up background review.", "“OSK 자동 정리를 설정해 줘”라고 요청하세요."),
    "check": ("Ask to check background review.", "“OSK 자동 정리를 점검해 줘”라고 요청하세요."),
}


def text(report: dict, language: str = "en") -> str:
    """Plain lines also work in hosts without tables, colour or interactive controls."""
    ko = language == "ko"
    title = "OSK 사용 현황" if ko else "OSK app status"
    rows = report["apps"]
    n = len(rows)
    if not n:
        if report.get("list_unreadable"):
            return title + (" · 사용 앱 목록 확인 필요" if ko else " · Check the saved app list")
        return title + (" · OSK를 사용할 앱을 알려 주세요." if ko else " · Choose the apps to use with OSK.")
    if report["complete"]:
        summary = f"사용 앱 {n}개 모두 연결됨" if ko else f"All {n} apps connected"
    elif all(row["status"] == "verify" for row in rows):
        apps = f"사용 앱 {n}개" if ko else f"{n} app{'s' if n != 1 else ''}"
        summary = f"{apps} · {_LABELS['verify'][ko]}"
    else:
        ready = report["connected"]
        summary = f"사용 앱 {n}개 중 {ready}개 연결 확인" if ko else f"{ready}/{n} verified"
        if count := report["needs_attention"]:
            summary += f" · 확인 필요 {count}개" if ko else f" · Needs checking {count}"
        if count := report["warnings"]:
            summary += f" · 경고 {count}개" if ko else f" · Warnings {count}"
    lines = [title + " · " + summary, ""]
    for row in rows:
        app = row["title"]
        if row["current"]:
            app += " (이 대화)" if ko else " (this chat)"
        lines.append(f"- {app} — {_LABELS[row['status']][ko]}")
    for key, heading in (("required", "필수" if ko else "Required"),
                         ("recommended", "강력 권장" if ko else "Strongly recommended")):
        groups = {}
        for row in rows:
            if action := row[key]:
                groups.setdefault(action, []).append(row["title"])
        if groups:
            lines += ["", heading]
            lines += [f"- {', '.join(apps)} — {_ACTIONS[action][ko]}" for action, apps in groups.items()]
    if report["complete"]:
        lines += ["", "지금 할 일은 없어요." if ko else "No further steps needed."]
    return "\n".join(lines) + "\n"
