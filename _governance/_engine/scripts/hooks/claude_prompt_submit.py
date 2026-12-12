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
                                      normalize, note_run, open_vault, project_cwd, session_key)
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
        key = session_key(vault, project_cwd(env))
        host = note_run(vault, "input", env, key)
        # A host may call its input event more than once per user turn (Antigravity's
        # PreInvocation fires before every model call); only the first is osk's input.
        if host is not None and not host.fires("input", env):
            return
        if not first_call(vault, "input", env, host):
            return
        from osk import notices
        from osk.hook_text import assemble, Block
        found = capture_blocks(vault, env, key)
        if found is None:
            return
        blocks, ident = found
        text, shown, receipt = activation_notice(vault, host, ident)
        if text:
            blocks.insert(0, Block("activation", text))
        body, _ = assemble(blocks, _budget(env, host), session=key)
        if body or shown:
            emit_context("input", body, shown, host)
            if receipt:
                notices.mark(vault, receipt)
    except Exception as exc:
        body = f"[osk hook diagnostic - {type(exc).__name__}: {exc}; user work may continue.]"
        emit_context("input", body, host=host)


if __name__ == "__main__":
    main()
    from claude_session_start import finish
    finish()
