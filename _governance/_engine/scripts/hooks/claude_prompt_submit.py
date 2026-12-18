"""Claude/Codex UserPromptSubmit: capture own completed rounds and durable review cadence."""
import json
import os
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINE))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> None:
    if os.environ.get("OSK_GROWTH_WORKER") == "1":
        from claude_session_start import worker_silence
        worker_silence()
        return
    from claude_session_start import (_budget, activation_notice, capture_blocks, emit_context, first_call, is_subagent,
                                      hook_key, normalize, note_run, open_vault)
    try:
        env = json.load(sys.stdin)
        if not isinstance(env, dict):
            raise ValueError("hook input must be a JSON object")
    except Exception as exc:
        note_run(None, "input", None, None)
        emit_context("input", f"[osk hook diagnostic - {type(exc).__name__}: {exc}; user work may continue.]")
        return
    env = normalize(env)
    host = None
    try:
        vault = open_vault()
        if is_subagent(env):
            return
        key = hook_key(vault, env)
        host = note_run(vault, "input", env, key)
        # A host may call its input event more than once per user turn (Antigravity's
        # PreInvocation fires before every model call); only the first is osk's input.
        if host is not None and not host.fires("input", env):
            return
        if not first_call(vault, "input", env, host):
            return
        from osk import display, notices
        from osk.harness import activation
        from osk.hook_text import layout, Block
        found = capture_blocks(vault, env, key)
        if found is None:
            return
        blocks, ident, supplement = found
        language = display.preferences(vault).get("language")
        direct = display.direct(language, host)
        budget = _budget(env, host)

        def compose(entered):
            text, shown, receipt = activation_notice(vault, host, ident, direct=direct, supplying_for=entered)
            parts = [Block("activation", text), *blocks] if text else blocks
            return layout(parts, budget, session=key, language=language), shown, receipt

        # Only a folded or unavailable part of the startup context requires revisiting the warning.
        entered, required = supplement or (None, ())
        result, shown, receipt = compose(entered)
        if any(b.unavailable or b not in result.visible for b in required):
            entered = None
            result, shown, receipt = compose(None)
        if result.text or shown:
            delivered = emit_context("input", result.text, shown, host)
            if entered is not None:
                activation.note_start_memory(vault, *ident, entered)
            result.note_shown()
            if delivered and receipt:
                notices.mark(vault, receipt)
    except Exception as exc:
        body = f"[osk hook diagnostic - {type(exc).__name__}: {exc}; user work may continue.]"
        emit_context("input", body, host=host)


if __name__ == "__main__":
    from osk import env_boot
    env_boot.dispatch()
    main()
    from claude_session_start import finish
    finish()
