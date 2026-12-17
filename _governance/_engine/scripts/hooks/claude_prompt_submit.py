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
        from osk.hook_text import assemble, Block
        found = capture_blocks(vault, env, key)
        if found is None:
            return
        blocks, ident = found
        language = display.preferences(vault).get("language")
        direct = display.direct(language, host)
        budget = _budget(env, host)
        # Only the early first input carries a bootstrap. Count a full memory block as
        # supplied only when it can fit without folding any of the input blocks.
        supplied = (any(b.name == "bootstrap" for b in blocks)
                    and all(b.on_shown for b in blocks if b.text and b.name.partition(":")[0] == "memory")
                    and (not budget or sum(len(b.text) + 2 for b in blocks) <= budget))
        text, shown, receipt = activation_notice(vault, host, ident, direct=direct, memory_supplied=supplied)
        if text:
            blocks.insert(0, Block("activation", text))
        body, _ = assemble(blocks, budget, session=key, language=language)
        if body or shown:
            delivered = emit_context("input", body, shown, host)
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
