"""Stop hands completion's capture to a detached worker and, when configured, starts a
background review.

Neither reads the transcript in the hook (#192): the review supervisor waits briefly for the
native final marker, the hooks' worker captures what changed. Daily catchup retries missed
tails. No blocking decision or forced continuation of the parent turn.
"""
import json
import os
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINE))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _notice(host, message: str) -> None:
    """User-visible diagnostic only: no decision:block and a success exit. Without a
    known host (or engine), the envelope both A hosts accept."""
    try:
        output = host.hook_notice("stop", message) if host else {"systemMessage": message}
    except Exception:
        output = {"systemMessage": message}
    # 평문 호스트(Kiro)는 종료 훅의 출력을 어디에도 싣지 않는다 — 어댑터가 빈 문자열을 준다.
    data = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    try:
        from claude_session_start import emit_raw
        emit_raw(data)
    except Exception:
        sys.stdout.buffer.write(data.encode("utf-8"))


def main() -> None:
    if os.environ.get("OSK_GROWTH_WORKER") == "1":
        from claude_session_start import worker_silence
        worker_silence()
        return
    host = None
    try:
        from claude_session_start import first_call, hook_key, is_subagent, normalize, note_run, open_vault
        try:
            env = json.load(sys.stdin)
            if not isinstance(env, dict):
                raise ValueError("hook input must be a JSON object")
        except Exception:
            note_run(None, "stop", None, None)
            raise
        from osk import response_growth, conversation_capture, conversation_state, display, notices
        vault = open_vault()
        env = normalize(env)
        if is_subagent(env):
            return
        key = hook_key(vault, env)
        host = note_run(vault, "stop", env, key)
        if not first_call(vault, "stop", env, host):
            return
        try:
            from osk.harness import activation
            harness, sid, _ = conversation_capture.hook_source(vault, env)
            activation.stopped(vault, harness, sid, key)
            if response_growth.launch(vault, env, key):
                return
            response_growth.defer(vault, env, key, probe_due=False)
            seen = conversation_capture.status(vault, harness, sid)
        except conversation_capture.SubagentEvent:
            return  # The root conversation's own Stop owns its state.
        # The worker's result lands after this hook: say the last capture's standing failure,
        # once as the input hook does — a new conversation's missing file is no failure.
        standing = seen["capture_error"] if seen["capture_recovery"]["state"] != "awaiting_input" else None
        # Without a direct display, leave notice_once for the next input hook.
        if (standing and display.direct(display.preferences(vault).get("language"), host)
                and conversation_state.notice_once(vault, harness, sid, standing)):
            _notice(host, notices.CAPTURE)
    except Exception:
        _notice(host, "- [OSK warning] Reply tracking could not be confirmed. Ask “Check OSK tracking in this chat”.")


if __name__ == "__main__":
    from osk import env_boot
    env_boot.dispatch()
    main()
    from claude_session_start import finish
    finish()
