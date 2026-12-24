"""Device-local display choices. Reviews can suggest two values, never settings or prose."""
from __future__ import annotations

import json
import time

from . import conversation_state, core, workspaces
from .harness import activation, codex
from .vault import Vault

FILE = ".osk/display.json"
LANGUAGES = ("en", "ko")
_MONTH = 30 * 86400


def read(vault: Vault) -> dict:
    try:
        data = json.loads((vault.root / FILE).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if (not isinstance(data, dict) or data.get("language") not in (None, *LANGUAGES)
            or not isinstance(data.get("at", 0), (int, float))
            or not isinstance(data.get("tips", {}), dict)
            or any(not isinstance(tip, dict) or tip.get("mode") not in ("on", "off", "auto")
                   or not isinstance(tip.get("at"), (int, float))
                   for tip in data.get("tips", {}).values())):
        raise ValueError(f"Invalid display settings in {FILE}")
    return data


def preferences(vault: Vault) -> dict:
    """A broken optional setting must not prevent a hook or a read-only check."""
    try:
        return read(vault)
    except (OSError, ValueError):
        return {}


def _save(vault: Vault, data: dict) -> None:
    core.atomic_write(vault.root / FILE, (json.dumps(data, sort_keys=True) + "\n").encode())


def configure(vault: Vault, *, language=None, app=None, folder_tip=None, initial=False) -> dict:
    if language not in (None, "auto", *LANGUAGES) or folder_tip not in (None, "auto", "on", "off"):
        raise ValueError("Invalid display choice")
    if bool(app) != bool(folder_tip) or app == "codex":
        raise ValueError("Specify --folder-tip with --app. Choose codex-cli or codex-desktop separately.")
    if not (language or folder_tip):
        return read(vault)
    with core.device_lock(vault):
        data = read(vault)
        if initial and ("at" in data or data.get("language")):
            return data
        now = time.time()
        if language:
            data.pop("candidate", None)
            data.update(language=None if language == "auto" else language,
                        fixed=not initial and language != "auto", at=now)
        if folder_tip:
            data.setdefault("tips", {})[app] = {"mode": folder_tip, "at": now}
        _save(vault, data)
        return data


def app_of(vault: Vault, harness: str, sid: str) -> str | None:
    """그 대화가 도는 앱 — Codex는 대화마다 CLI와 Desktop을 가린다. 가리지 못하면 None이다."""
    return activation.codex_app(vault, sid) if harness == "codex" else harness


def show_tip(data: dict, app: str | None) -> bool:
    tip = data.get("tips", {}).get(app, {})
    return tip.get("mode") != "off" and not (tip.get("quiet") and time.time() < tip["at"] + _MONTH)


def folder_hint(vault: Vault, ident: tuple | None, data: dict) -> bool:
    if not ident or not data.get("tips"):
        return True
    app = app_of(vault, *ident)
    if app is None:  # Codex may not have written the transcript header yet.
        return all(show_tip(data, name) for name in codex.APPS)
    return show_tip(data, app)


def direct(language: str | None, host) -> bool:
    """The direct notice text is English. Wait for the user if the language is unknown."""
    return language == "en" and (host is None or host.screen)


def observe(s: dict, rounds: list, parsed: dict) -> None:
    """Only a cheap eligibility signal. Keep it outside the hashed review snapshot."""
    s.pop("display_source", None)
    at = parsed.get("last_turn_at")
    if not at or not rounds or s.get("inherited"):
        return
    count = len(s["rounds"]) - s["reviewed_count"]
    if count <= 0:
        return
    own = [r["user"] for r in rounds[-min(count, conversation_state.MAX_REVIEW_ROUNDS):]
           if r["user"].strip() and '"native_trigger":' not in r["user"]]
    if not own:
        return
    # Quoted code may invite a review, but can never by itself change the language.
    scripts = []
    for text in own:
        if any("가" <= c <= "힣" for c in text):
            scripts.append("ko")
        elif any(c.isascii() and c.isalpha() for c in text):
            scripts.append("en")
    if not scripts and not workspaces.unbound(s.get("session")):
        return
    s["display_source"] = {"at": at, "repeated": [x for x in LANGUAGES if scripts.count(x) >= 2]}


def _eligible(vault: Vault, s: dict, through: str, data: dict) -> tuple[bool, str | None]:
    source = s.get("display_source")
    if (not source or s.get("capture_error") or through in s.get("repair_pending", {})
            or s["snapshots"].get(through, {}).get("count") != len(s["rounds"])):
        return False, None
    at = source["at"]
    current = data.get("language")
    lang = (not data.get("fixed") and at > data.get("at", 0)
            and (not current or data.get("candidate") or any(x != current for x in source["repeated"])))
    app = None
    if workspaces.unbound(s.get("session")) or (s.get("workspace") or {}).get("no_project"):
        app = app_of(vault, s["harness"], s["conversation_id"])
        tip = data.get("tips", {}).get(app, {})
        if tip.get("mode", "auto") != "auto" or tip.get("at", 0) >= at or not show_tip(data, app):
            app = None
    return bool(lang), app


def instruction(vault: Vault, s: dict, through: str) -> str:
    lang, app = _eligible(vault, s, through, preferences(vault))
    parts = []
    if lang:
        parts.append("If clear from the user's requests, add lang (ko/en). Ignore quotes, code and output language.")
    if app:
        parts.append("Only for a clear preference about project-folder reminders add folder_tip (off/on). "
                     "Silence or a missing folder is insufficient.")
    return " ".join(parts)


def reviewed(vault: Vault, s: dict, through: str, lang, folder_tip) -> None:
    """Called under the conversation and mutation locks, after the review itself was saved."""
    data = read(vault)
    eligible, app = _eligible(vault, s, through, data)
    change_lang = eligible and lang in LANGUAGES
    change_tip = app and folder_tip in ("off", "on")
    if not (change_lang or change_tip):
        return
    at = s["display_source"]["at"]
    if change_lang:
        # A language switch needs independent conversations. A retry or another
        # nine rounds of the same chat cannot corroborate the first observation.
        chat = conversation_state.record_name(s["harness"], s["conversation_id"])
        previous = data.get("candidate")
        if not data.get("language") or data["language"] == lang or (previous and previous != chat):
            data.update(language=lang, fixed=False)
            data.pop("candidate", None)
        else:
            data["candidate"] = chat
        data["at"] = at
    if change_tip:
        data.setdefault("tips", {})[app] = {"mode": "auto", "quiet": folder_tip == "off", "at": at}
    _save(vault, data)
