"""Same-harness subscription forks; native completion and review receipts stay separate."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from contextlib import closing

if __name__ == "__main__":
    from . import env_boot
    env_boot.dispatch()

from . import (core, growth, health_check, integration, transcripts, native_cli, conversation_capture,
               conversation_state)
from . import harness as adapters
from ._portalock import lock_exclusive, unlock
from .vault import Vault
from . import worker_preflight, worker_usage, review_recovery
from .harness.base import engine_dir


def config_path(vault: Vault) -> Path:
    return vault.root / '.osk/response-growth.json'


containment_path = worker_preflight.containment_path
containment_breach = worker_preflight.containment_breach
record_containment_breach = worker_preflight.record_containment_breach


def _record_if_breached(vault: Vault, source: dict, result: dict) -> None:
    """The run's audit already recorded the breach with its run (`growth._finish_reviews`); this conversation
    turns to in-session review under that reason. The run's own error (a timeout) is not the reason."""
    containment = result.get('containment')
    if not isinstance(containment, dict) or containment.get('ok', True):
        return
    breach = containment_breach(vault, source['harness'])
    if breach is None:
        breach = record_containment_breach(
            vault, source['harness'], source.get('version'), containment.get('violations') or [],
            f"{source['harness']} fork tool containment violated: {', '.join(containment.get('violations') or [])}",
            output=result.get('output'))
    _remember(vault, source['harness'], source['conversation_id'], {'mode': 'foreground', 'reason': breach['reason']})


EVERY = 9
# A fork that starts but keeps failing must not leave the review nowhere: after this many
# consecutive unfinished fork reviews the conversation reviews in-session at turns 9 and 15,
# and the fork is tried again once RETRY_AFTER has passed since the last failure.
FALLBACK_AFTER = 2
RETRY_AFTER = 24 * 3600
# Results that say nothing about the fork itself (another worker, a missing CLI, raw not captured).
_NOT_FORK_FAILURES = {'busy', 'unavailable', 'capture_pending', 'running'}
# The 'off' route: no fork and no in-session review — the scheduled run integrates the
# conversation (Mechanism §9-4 3항). Only an explicit false selects it.
OFF = 'per-conversation review is turned off in .osk/response-growth.json'
NOT_CONFIGURED = 'subscription fork CLI is not configured'
AUTH_RACE = 'Failed to refresh OAuth token'
AUTH_RACE_WAIT = 60
# The fork CLI's version and login answers take seconds under load: `claude auth status` alone
# outran its 5 s limit on every prompt in 2026-10 and flipped the route each time (#192). The
# hooks read the verdict their worker last asked (`probe`) and have it asked again after
# PROBE_EVERY; the worker waits PROBE_TIMEOUT per query. The fork itself still asks right
# before inference (`command`).
PROBE_EVERY = 600
PROBE_TIMEOUT = 30


def settings(vault: Vault) -> dict:
    """A missing key needs setup, but an explicit null is the user's --no-fork choice."""
    if not config_path(vault).exists():
        return {}
    entries = json.loads(config_path(vault).read_text(encoding='utf-8-sig'))
    if not isinstance(entries, dict) or set(entries) - set(adapters.fork_names()):
        raise ValueError('response-growth.json must map harness names to native CLI paths')
    return entries


def _executable(entries: dict, harness: str) -> str | bool | None:
    executable = entries.get(harness)
    if executable is not None and executable is not False and (
            not isinstance(executable, str) or not executable.strip()):
        raise ValueError('response growth CLI path must be a nonempty string, or false to turn the review off')
    return executable


def configured(vault: Vault, harness: str) -> str | bool | None:
    """The harness's fork CLI path; False when its review is turned off (`OFF`), None when unset."""
    return _executable(settings(vault), harness)


def recovery_notice(harness: str) -> str:
    if harness not in worker_usage.PROVIDERS:
        return ''
    return (' A separate subscription session may review one other overdue chat on this device '
            'per 24 hours, up to 9 turns. See growth status.')


def _own_profile(vault: Vault, path: str | None, harness: str, sid: str) -> dict | None:
    """`profile`, or None before this conversation's first row: no file yet, or a fork's file that
    holds only its parent's rows and the fork's title."""
    if not path or not Path(path).exists():
        return None
    try:
        return profile(vault, path, harness, sid)
    except transcripts.OwnRowsMissing:
        return None


def initialize(vault: Vault, env: dict) -> dict | None:
    """Baseline once at startup/input. Neither event increments the Stop counter."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    if not configured(vault, harness):
        return None
    with conversation_state.state_lock(vault, harness, sid) as p:
        state = conversation_state.load_state(vault, p, harness, sid)
        saved = state.get('response_growth')
        if saved is None:
            source = _own_profile(vault, path, harness, sid)
            saved = {'counter': 'finals', 'seen': source['finals'] if source else [],
                     'count': 0, 'attempted_count': 0, 'history_baselined': source is not None}
            state['response_growth'] = saved
            conversation_state.save_state(p, state)
        return {k: v for k, v in saved.items() if k != 'seen'}


def route(vault: Vault, env: dict) -> dict:
    """Use the worker's last preflight without blocking a hook. Explicit settings win."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    verdict = check(vault, harness, sid, path, env.get('cwd') or os.getcwd(), ask=False)
    if verdict:
        verdict.pop('issue', None)  # Diagnostics do not change the stored route or its notification.
    with conversation_state.state_lock(vault, harness, sid) as p:
        state = conversation_state.load_state(vault, p, harness, sid)
        asked = state.get('response_growth_probe')
        previous = state.get('response_growth_route')
        # Earlier versions cached an automatic Desktop opt-out. Only check() can
        # select off now, so neither a stale probe nor a saved route can keep it.
        if asked and asked['mode'] == 'off':
            asked = None
            state.pop('response_growth_probe')
        if previous and previous['mode'] == 'off':
            previous = None
        due = verdict is None and _probe_due(state, path)
        if verdict is None and asked:
            verdict = {'mode': asked['mode'], 'reason': asked.get('reason')}
            if asked.get('warning'):
                verdict['warning'] = asked['warning']
        selected = verdict or previous or {'mode': 'background', 'reason': None}
        failed = (state.get('response_growth') or {}).get('failed') or {}
        if (selected['mode'] == 'background' and failed.get('count', 0) >= FALLBACK_AFTER
                and 0 <= time.time() - failed.get('at', 0) < RETRY_AFTER):
            selected = {'mode': 'foreground', 'reason': f"the last {failed['count']} subscription fork "
                        f"reviews did not finish ({failed.get('reason')}); the fork is tried again a day "
                        "after the last failure"}
        # A default nobody has checked yet is no news ("구독 CLI를 확인했다" would be false).
        changed = state.get('response_growth_route') != selected and bool(verdict or asked)
        state['response_growth_route'] = selected
        conversation_state.save_state(p, state)
    return {**selected, 'changed': changed, 'probe_due': due}


def _probe_due(state: dict, path: str | None = None) -> bool:
    asked = state.get('response_growth_probe') or {}
    if asked.get('unread') and path and Path(path).exists():
        return True  # The verdict came before the conversation's first row, which can overturn it.
    return not 0 <= time.time() - asked.get('at', 0) < PROBE_EVERY


def probe(vault: Vault, env: dict) -> dict:
    """Ask the fork CLI for route()'s verdict, off the hooks' time limit (their worker)."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    try:
        if configured(vault, harness):
            initialize(vault, env)
        verdict = check(vault, harness, sid, path, env.get('cwd') or os.getcwd(), timeout=PROBE_TIMEOUT)
        verdict.pop('issue', None)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        verdict = {'mode': 'foreground', 'reason': str(exc)}
    unread = verdict.pop('unread', False) or not (path and Path(path).exists())
    return _remember(vault, harness, sid, verdict, unread=unread)


def _remember(vault: Vault, harness: str, sid: str, verdict: dict, *, unread: bool = False) -> dict:
    with conversation_state.state_lock(vault, harness, sid) as p:
        state = conversation_state.load_state(vault, p, harness, sid)
        state['response_growth_probe'] = {**verdict, 'at': time.time(), **({'unread': True} if unread else {})}
        conversation_state.save_state(p, state)
    return verdict


def defer(vault: Vault, env: dict, session: str, *, probe_due: bool) -> bool:
    """Hand the hook's slow part to a detached worker (`after_hook`) when there is any: new
    transcript rows to capture, or a fork CLI verdict to ask again. Never waits on it.
    `OSK_HOOK_WORKER=0` keeps it from starting (the test suites drive its steps themselves)."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    if os.environ.get('OSK_HOOK_WORKER') == '0' or not probe_due and not conversation_capture.capture_due(vault, harness, sid, path):
        return False
    payload = {'defer': True, 'harness': harness, 'session_id': sid, 'transcript_path': path,
               'cwd': env.get('cwd'), 'session': session, 'space': env.get('space')}
    log = conversation_state.state_path(vault, harness, sid).with_suffix('.growth.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log.open('ab') as stderr:
            core.spawn_worker(vault, 'osk.response_growth', stderr=stderr,
                              env={'OSK_GROWTH_WORKER': '1', **runtime_env(harness, sid, ask=False)},
                              stdin=json.dumps(payload, ensure_ascii=False).encode('utf-8'))
    except OSError as exc:
        # No worker means no verdict and no background review either (Stop's `launch` starts the
        # same way): review in-session until the verdict is stale, then try again. Counts stay.
        _remember(vault, harness, sid, {'mode': 'foreground', 'reason': f'the hooks could not start their worker ({exc})'})
        return False
    return True


def after_hook(vault: Vault, env: dict) -> None:
    """The hooks' detached part: capture this conversation's new turns, then ask the fork CLI
    again when its verdict is due. Workers of one conversation take turns, and one that waited
    redoes only what is still due: a turn that Stop handed over while another worker was
    parsing is not dropped. Last, once a day, it turns on a validator rule that has no record
    and no violations (Bylaws §11(3)) — every install runs this worker, not every install the
    daily growth run — and measures the vault check again, so that a failure is told at the next
    session start (`health_check`)."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    lock_path = conversation_state.state_path(vault, harness, sid).with_suffix('.defer.lock')
    with lock_path.open('a+b') as lock:
        lock_exclusive(lock)
        try:
            if conversation_capture.capture_due(vault, harness, sid, path):
                conversation_capture.hook_capture(vault, env, env['session'])
            with conversation_state.state_lock(vault, harness, sid) as p:
                due = _probe_due(conversation_state.load_state(vault, p, harness, sid), path)
            if due:
                probe(vault, env)
        finally:
            unlock(lock)
    try:
        from . import validate
        validate.auto_activate(vault)
    except Exception:      # 격리: a rule that is not turned on stays report-only
        pass
    try:
        health_check.refresh(vault)
    except OSError:        # a check that could not be recorded is measured by a later worker
        pass


def check(vault: Vault, harness: str, sid: str | None, path: str | None, cwd: str, *, ask: bool = True,
          timeout: float = 5) -> dict | None:
    """route()'s decision without its state writes; shared with `fork doctor`. With `ask=False`
    it is None only when the worker must check the CLI and the source."""
    try:
        if not adapters.get(harness).fork:
            # B-grade host: in-session review is its design, not a missing setting.
            return {'mode': 'foreground', 'reason': f'{adapters.get(harness).title} has no subscription fork'}
        entries = settings(vault)
        executable = _executable(entries, harness)
        if executable is False:
            return {'mode': 'off', 'reason': OFF, 'issue': 'disabled'}
        breach = containment_breach(vault, harness)
        if breach is not None:
            return {'mode': 'foreground', 'reason': breach['reason'], 'issue': 'check'}
        missing = {'mode': 'foreground', 'reason': NOT_CONFIGURED,
                   'issue': 'disabled' if harness in entries else 'configure'}
        if not executable:
            return missing
        if not ask:
            return None
        # Before its first row a conversation names no folder; the hook names the one it runs in.
        own = _own_profile(vault, path, harness, sid)
        env = {**worker_preflight.subscription_env(), **runtime_env(harness, sid)}
        # An app-wide doctor run inside Codex still knows the invoking runtime.
        # Never borrow it for an explicit, potentially different conversation.
        if not sid and not path:
            sid = adapters.get(harness).ambient_session()
        source = {'harness': harness, 'conversation_id': sid, 'cwd': cwd, **(own or {})}
        worker_preflight.preflight(vault, source, executable, env, require_version=False, timeout=timeout)
        # The CLI version is in the conversation's own rows: without them the verdict is provisional.
        return {'mode': 'background', 'reason': None, **({'unread': True} if path and own is None else {})}
    except worker_preflight.VersionCheckFailed as exc:
        return {'mode': 'foreground', 'reason': str(exc), 'issue': 'check', 'warning': 'cli_version'}
    except worker_preflight.ForkIssue as exc:
        return {'mode': 'foreground', 'reason': str(exc), 'issue': exc.issue}
    except (OSError, json.JSONDecodeError, UnicodeError, subprocess.TimeoutExpired) as exc:
        return {'mode': 'foreground', 'reason': str(exc), 'issue': 'unknown'}
    except ValueError as exc:
        return {'mode': 'foreground', 'reason': str(exc), 'issue': 'check'}


def _shown(url) -> str | None:
    """Display only: userinfo, query and fragment can carry credentials."""
    return re.sub(r'//[^/?#]*@', '//', str(url)).split('?')[0].split('#')[0] if url else None


def _doctor_auth(harness: str, cli: str, folder: str | None, env: dict) -> tuple[str | dict, str | None]:
    """Return a summary and the sign-in issue. Raw output can name an account, organization or API key."""
    if harness == 'antigravity':
        r = worker_preflight.cli_query(cli, ['--version'], folder, env)
        summary = f'Antigravity CLI ({r.stdout.strip()})' if r.returncode == 0 else f'agy error (exit {r.returncode})'
        return summary, None
    r = worker_preflight.cli_query(cli, [*adapters.get(harness).login_status], folder, env)
    issue = worker_preflight.subscription_issue(harness, r)
    if harness == 'codex':
        return ('ChatGPT' if not issue else f'not a ChatGPT login (exit {r.returncode})'), issue
    status = json.loads(r.stdout or '{}')  # Shown even on a nonzero exit; preflight still refuses it.
    if not isinstance(status, dict):
        raise ValueError('Claude login status is not an object')
    return {'exit': r.returncode, **{k: status.get(k) for k in (
        'loggedIn', 'authMethod', 'apiProvider', 'subscriptionType')}}, issue


def _doctor_endpoint(harness: str, env: dict) -> dict:
    if harness == 'antigravity':
        return {'GEMINI_API_KEY': 'dropped for forks' if os.environ.get('GEMINI_API_KEY') else 'unset',
                'GOOGLE_API_KEY': 'dropped for forks' if os.environ.get('GOOGLE_API_KEY') else 'unset',
                'modelProvider': 'pinned to subscription ("")',
                'containment': 'isolated sandbox PreToolUse gate + request-review --settings'}
    base = os.environ.get('ANTHROPIC_BASE_URL')
    return {'ANTHROPIC_BASE_URL': _shown(base), 'fork': (
        'unset' if not base else 'kept; forks refuse it' if env.get('ANTHROPIC_BASE_URL')
        else 'first-party default; dropped for forks')}


def _doctor_source_keys(harness: str) -> tuple[str, ...]:
    if harness == 'codex':
        return ('cli_version', 'model', 'model_provider', 'effort', 'approval_policy', 'approvals_reviewer', 'sandbox_policy')
    return ('model',) if harness == 'antigravity' else ('version', 'model', 'permission_mode')


def doctor(vault: Vault, harness: str, sid: str | None = None, transcript: str | None = None) -> dict:
    """Read-only `fork doctor`: check()'s verdict plus the local facts behind it; no state writes."""
    if transcript and not sid:
        raise ValueError('--transcript needs the conversation ID (--session)')
    if sid:
        conversation_state.conversation_key(vault, harness, sid)
        transcript = transcript or conversation_capture.locate_transcript(vault, harness, sid)
    cwd = os.getcwd()
    report = {'harness': harness, 'verdict': check(vault, harness, sid, transcript, cwd),
              'conversation_id': sid, 'transcript': transcript}

    def fact(key, fn, into=report):
        """A failed local query is shown, never raised: the verdict above still prints."""
        try:
            into[key] = fn()
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            into[key] = f'error: {exc}'
            return None
        return into[key]

    source = None
    if transcript and Path(transcript).exists():
        source = fact('source', lambda: profile(vault, transcript, harness, sid))
    if source:
        keys = _doctor_source_keys(harness)
        report['source'] = {**{k: source.get(k) for k in keys}, 'finals': len(source['finals']),
                            'active': source['active']}
        cwd = source.get('cwd') or cwd
    env = {**worker_preflight.subscription_env(), **runtime_env(harness, sid)}
    expected = worker_preflight.source_version(source or {})
    if harness == 'codex':
        thread = env.get('CODEX_THREAD_ID')
        report['runtime_version'] = env.get('CODEX_VERSION') if thread and (not sid or thread == sid) else None
        expected = report['runtime_version'] or expected
    folder = cwd if Path(cwd).is_dir() else None
    executable = fact('configured', lambda: configured(vault, harness))
    cli = executable and fact('cli', lambda: native_cli.resolve(executable, version=expected, env=env))
    if cli and Path(cli).is_absolute() and Path(cli).is_file():
        fact('cli_version', lambda: worker_preflight.cli_query(cli, ['--version'], folder, env).stdout.strip())
        if auth := fact('auth', lambda: _doctor_auth(harness, cli, folder, env)):
            report['auth'], issue = auth
            # The user may have signed in between preflight and the local status query.
            if issue == report['verdict'].get('issue') == 'login':
                report['login_command'] = core.shell_join([cli, *adapters.get(harness).login.split()])
    config, layers = {}, {}
    if harness == 'codex':
        try:
            config, layers = worker_preflight.codex_config(env), worker_preflight.codex_layers(env, cwd)
        except (OSError, ValueError) as exc:
            report['config'] = f'error: {exc}'
        report['endpoint'] = {'pinned_for_forks': worker_preflight.OPENAI_ENDPOINT,
                              'top_level_overridden': _shown(config.get('openai_base_url')),
                              'env_dropped': _shown(os.environ.get('OPENAI_BASE_URL')),
                              'config_layers': ', '.join(layers) or None,
                              'refused': ', '.join(f'{k}={_shown(v)}' for k, v in worker_preflight.codex_unpinned(layers).items())
                              or None}
        report['provider'] = {'profile': config.get('profile'), 'config': config.get('model_provider'),
                              'fork': 'openai'}
    else:
        report['endpoint'] = _doctor_endpoint(harness, env)
    report['cwd'] = {'path': cwd, 'exists': bool(folder)}
    if folder:
        fact('git', lambda: worker_preflight.git_worktree(cwd, env), report['cwd'])
        if harness == 'codex':
            report['cwd']['trusted'] = worker_preflight.codex_trusted(cwd, config)
    return report


def launch(vault: Vault, env: dict, session: str) -> bool:
    """Detach only a small supervisor; Stop returns before native final markers flush."""
    harness, sid, path = conversation_capture.hook_source(vault, env)
    if containment_breach(vault, harness) is not None:
        return False
    with conversation_state.state_lock(vault, harness, sid) as p:
        state = conversation_state.load_state(vault, p, harness, sid)
        if state.get('response_growth_route', {}).get('mode') in ('foreground', 'off'):
            return False
    try:
        if not configured(vault, harness):
            return False
    except (OSError, ValueError):
        return False  # Input/startup routing reports the error; Stop still captures raw.
    payload = {'harness': harness, 'session_id': sid, 'transcript_path': path,
               'session': session, 'space': env.get('space'), 'permission_mode': env.get('permission_mode')}
    log = conversation_state.state_path(vault, harness, sid).with_suffix('.growth.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('ab') as stderr:
        core.spawn_worker(vault, 'osk.response_growth', stderr=stderr,
                          env={'OSK_GROWTH_WORKER': '1', **runtime_env(harness, sid, ask=False)},
                          stdin=json.dumps(payload, ensure_ascii=False).encode('utf-8'))
    return True


def runtime_env(harness: str, sid: str, *, ask: bool = True) -> dict:
    """Codex hooks lack CODEX_THREAD_ID/CODEX_VERSION; bind the emitting Desktop process's version.
    With `ask=False` a hook only names that Desktop binary for its detached worker, whose own
    ancestry no longer reaches Codex; the worker asks its version (`native_cli.runtime_codex`)."""
    if harness != 'codex' or not sid or os.environ.get('CODEX_THREAD_ID', sid) != sid:
        return {}  # Another thread's environment proves this process is not that hook.
    if not ask:
        return {'CODEX_THREAD_ID': sid, native_cli.DESKTOP_ENV: native_cli.codex_ancestor() or ''}
    version = native_cli.runtime_codex()
    return {'CODEX_THREAD_ID': sid, 'CODEX_VERSION': version} if version else {}


def _stop_gate(vault: Vault, harness: str, sid: str) -> tuple[str | None, dict | None]:
    executable = configured(vault, harness)
    if not executable:
        return None, {'ok': True, 'state': 'disabled'}
    breach = containment_breach(vault, harness)
    if breach is not None:
        _remember(vault, harness, sid, {'mode': 'foreground', 'reason': breach['reason']})
        return None, {'ok': False, 'state': 'blocked', 'error': breach['reason']}
    return executable, None


def process_stop(vault: Vault, env: dict, *, flush_timeout: float = 5) -> dict:
    """One native final completion, bounded flush wait, then the existing supervisor."""
    harness, sid, _ = conversation_capture.hook_source(vault, env)
    executable, gated = _stop_gate(vault, harness, sid)
    if gated is not None:
        return gated
    # ponytail: one worker per conversation; missed Stops catch up by native IDs.
    allow_recovery = False
    lock_path = conversation_state.state_path(vault, harness, sid).with_suffix('.growth.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as lock:
        try:
            lock_exclusive(lock, blocking=False)
        except OSError:
            return {'ok': False, 'state': 'busy'}
        try:
            deadline = time.monotonic() + flush_timeout
            while True:
                try:
                    _, _, path = conversation_capture.hook_source(vault, env)
                    if not path:
                        raise ValueError('native transcript is not available yet')
                    source = profile(vault, path, harness, sid)
                    source.setdefault('cwd', env.get('cwd') or str(vault.root))
                    if not source['active']:
                        break
                    error = 'native final answer is not flushed; review remains pending'
                except (OSError, ValueError) as exc:
                    error = str(exc)
                if time.monotonic() >= deadline:
                    raise ValueError(error)
                time.sleep(0.1)
            captured = conversation_capture.hook_capture(vault, env, env['session'])
            if not source['last_successful']:
                result = {'ok': True, 'state': 'not_final'}
            else:
                with conversation_state.state_lock(vault, harness, sid) as p:
                    state = conversation_state.load_state(vault, p, harness, sid)
                    if 'response_growth' not in state:
                        # First notification after installation counts once, never replays history.
                        state['response_growth'] = {'counter': 'finals', 'seen': source['finals'][:-1],
                                                    'count': 0, 'attempted_count': 0, 'history_baselined': True}
                        conversation_state.save_state(p, state)
                    before = state['response_growth']['count']
                clock = observe(vault, source)
                allow_recovery = (clock['count'] > before and not captured.get('capture_pending')
                                  and not captured.get('excluded')
                                  and ('permission_mode' not in source
                                       or env.get('permission_mode') == source['permission_mode']))
                if not clock['due']:
                    result = {'ok': not bool(captured['capture_error']), 'state': 'not_due', **clock}
                elif harness == 'claude' and env.get('permission_mode') != source.get('permission_mode'):
                    # A mode switch without a new prompt writes no row; Stop names the mode in force.
                    result = {'ok': False, 'state': 'unavailable', **clock,
                              'error': 'permission mode changed since the prompt; review remains pending'}
                else:
                    # EVERY says when to review, not how much: the turns an earlier review left join this one.
                    job = integration.prompt(vault, harness, sid, include_organization=False)
                    if job.get('session'):
                        from . import scope_memory
                        job['scope_recovery'] = scope_memory.recovery_block(vault, job['session'])
                    result = attempt(vault, source, job, executable)
        except Exception as exc:      # 격리: one failed review stays pending; the next Stop tries again
            result = {'ok': False, 'state': 'pending', 'error': f'{type(exc).__name__}: {exc}'}
        finally:
            unlock(lock)
    with conversation_state.state_lock(vault, harness, sid) as p:
        state = conversation_state.load_state(vault, p, harness, sid)
        state['response_growth_stop'] = {**{k: result[k] for k in ('ok', 'state', 'error') if k in result},
                                         'reviewed': _review_done(result)}
        conversation_state.save_state(p, state)
    # Stop already returned to the app. No other conversation shares the fork,
    # the triggering conversation's lock, or its result and failure counters.
    completed = bool(result.get('scope_outcomes')) and _review_done(result)
    if allow_recovery and (completed or result.get('state') == 'not_due' and result.get('ok')):
        try:
            review_recovery.consider(vault, source, completed, lambda: _recovery_worker(vault, source, executable),
                                     lambda: configured(vault, harness) == executable)
        except Exception as exc:  # 격리: 별도 복구의 실패는 이미 저장한 이 대화의 검토 결과를 바꾸지 않는다
            print(f'OSK recovery skipped: {type(exc).__name__}', file=sys.stderr)
    return result


def _ag_profile(native: Path, sid: str, result: dict) -> dict:
    parsed = transcripts.read(str(native), 'antigravity', sid)
    model = None
    with closing(transcripts.native_lines(str(native), 'antigravity', sid)) as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                result['active'] = True
                break
            if line.strip():
                row = json.loads(line)
                if row.get('type') == 'PLANNER_RESPONSE' and isinstance(row.get('model'), str):
                    model = row['model']
    result['finals'] = [r['id'] for r in parsed['rounds'] if r.get('completion') == 'completed']
    result['reverted'] = parsed['reverted']
    result['ag_revisions'] = {r['id']: r['occurrence'] for r in parsed['rounds'] if r['occurrence'] > 1}
    result['active'] = result['active'] or bool(parsed.get('pending_tail'))
    result['last_successful'] = bool(
        parsed['rounds'] and parsed['rounds'][-1].get('completion') == 'completed' and not result['active'])
    if model:
        result['model'] = model
    if not _source_unchanged(result):
        raise ValueError('native file changed during metadata read; retry after completion')
    return result


def profile(vault: Vault, path: str, harness: str, sid: str) -> dict:
    """Read native metadata locally, without copying history into a prompt or raw."""
    conversation_state.conversation_key(vault, harness, sid)
    native = Path(path).resolve()
    before = transcripts.native_fingerprint(str(native), harness, sid)
    result = {'harness': harness, 'conversation_id': sid, 'finals': [], 'active': False,
              'last_successful': False,
              'transcript_path': str(native), 'fingerprint': before,
              'reverted': transcripts.reverted(str(native), harness, sid)}
    finals, identified, context, turn, permission = set(), False, {}, None, None
    if harness == 'antigravity':
        return _ag_profile(native, sid, result)
    with closing(transcripts.native_lines(str(native), harness, sid, own_only=True)) as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                result['active'] = True
                break  # An unflushed JSONL tail is not a completed response.
            if not line.strip():
                continue
            row = json.loads(line)
            p = row.get('payload', {})
            if harness == 'codex':
                if row.get('type') == 'session_meta':
                    if p.get('id') != sid:
                        raise ValueError('native conversation identity mismatch')
                    identified = True
                    result['history_final_count'] = len(result['finals'])
                    result.update({k: p.get(k) for k in ('cwd', 'cli_version', 'source', 'originator', 'model_provider')})
                elif row.get('type') == 'turn_context':
                    result['active'] = True
                    context = {k: p.get(k) for k in (
                        'model', 'effort', 'cwd', 'approval_policy', 'approvals_reviewer', 'sandbox_policy')}
                elif row.get('type') == 'event_msg' and p.get('type') == 'task_started':
                    turn = p.get('turn_id')
                    result['active'] = True
                elif row.get('type') == 'event_msg' and p.get('type') == 'token_count':
                    info = p.get('info') or {}
                    total, last = info.get('total_token_usage'), info.get('last_token_usage')
                    if isinstance(total, dict):
                        result['usage'] = total
                    if isinstance(last, dict):
                        result['context'] = last.get('input_tokens', 0)  # The fork's first request holds at least this.
                elif row.get('type') == 'event_msg' and p.get('type') == 'task_complete':
                    identity = p.get('turn_id')
                    if turn and identity != turn:
                        raise ValueError('native completion turn identity mismatch')
                    result['active'] = False
                    result['last_successful'] = bool(identity and not p.get('error') and str(p.get('last_agent_message') or '').strip())
                    if result['last_successful'] and identity not in finals:
                        finals.add(identity)
                        result['finals'].append(identity)
                        result.update(context)
                elif row.get('type') == 'event_msg' and p.get('type') == 'turn_aborted':
                    result.update(active=False, last_successful=False)
            elif row.get('sessionId') == sid and not row.get('isSidechain') and not row.get('agentId'):
                identified = identified or bool(row.get('uuid'))  # A fork's title comes before its first row.
                result.update({k: row[k] for k in ('cwd', 'version') if row.get(k)})
                permission = row.get('permissionMode', permission)  # Prompt rows carry the mode in force.
                message = row.get('message') or {}
                model, identity = message.get('model'), message.get('id')
                if row.get('type') == 'user':
                    result['active'] = True
                if (row.get('type') == 'assistant' and identity and model and model != '<synthetic>'
                        and message.get('stop_reason')):
                    content = message.get('content', [])
                    has_text = bool(content.strip()) if isinstance(content, str) else any(
                        b.get('type') == 'text' and str(b.get('text') or '').strip()
                        for b in content if isinstance(b, dict))
                    successful = message['stop_reason'] == 'end_turn' and has_text
                    # Claude writes thinking/text parts of one message separately.
                    result['active'] = not (successful or identity in finals)
                    result['last_successful'] = not result['active']
                    if successful and identity not in finals:
                        finals.add(identity)
                        result['finals'].append(identity)
                        result.update(model=model, permission_mode=permission)
    if not identified:
        raise transcripts.OwnRowsMissing('native conversation identity was not found')
    if not _source_unchanged(result):
        raise ValueError('native file changed during metadata read; retry after completion')
    return result


def _source_unchanged(source: dict) -> bool:
    return transcripts.native_fingerprint(source['transcript_path'], source['harness'],
                                         source['conversation_id']) == source['fingerprint']


def _retained_finals(saved: dict, source: dict) -> list:
    """A rewind removes a comparison anchor, never a Stop from the running count.
    Antigravity reuses step numbers. An input at the same step is new only once,
    even though every future read of the file reports the historical rewind."""
    undone = set(source.get('reverted', ()))
    if source['harness'] != 'antigravity':
        return [i for i in saved['seen'] if i not in undone]
    current, previous = source.get('ag_revisions', {}), saved.get('ag_revisions')
    ids = source['finals']
    kept = []
    for i in saved['seen']:
        matches = len(kept) < len(ids) and ids[len(kept)] == i
        # A legacy cursor has only IDs. Baseline the matching prefix once.
        if i not in undone or matches and (previous is None or previous.get(i) == current.get(i)):
            kept.append(i)
    return kept


def observe(vault: Vault, source: dict) -> dict:
    """Deduplicate native completions; deployment/resume never replays old history."""
    harness, sid = source['harness'], source['conversation_id']
    ids = source['finals']
    if not isinstance(ids, list) or len(ids) != len(set(ids)):
        raise ValueError('completion identities must be unique')
    with conversation_state.state_lock(vault, harness, sid) as path:
        state = conversation_state.load_state(vault, path, harness, sid)
        saved = state.get('response_growth')
        if saved is None:
            saved = {'counter': 'finals', 'seen': ids, 'count': 0, 'attempted_count': 0,
                     'history_baselined': True}
            state['response_growth'] = saved
        else:
            seen = _retained_finals(saved, source)
            # Older versions saw only the current page. Restoring an explicit
            # history prefix must not count pre-installation finals as new Stops.
            start = (ids.index(seen[0]) if harness == 'codex' and seen
                     and source.get('fingerprint', {}).get('history')
                     and seen[0] in ids else 0)
            # A cursor with nothing left to anchor on — never baselined, or every turn it saw
            # reverted — takes the earlier pages' finals as seen.
            if harness == 'codex' and not seen and (saved['seen'] or not saved.get('history_baselined')):
                start = source.get('history_final_count', 0)
            if saved['counter'] != 'finals' or ids[start:start + len(seen)] != seen:
                raise ValueError('native completion prefix/counter changed; existing cursor was not reset')
            # Startup/resume is not a reset: unobserved completions still count.
            saved['count'] += len(ids) - start - len(seen)
            saved['seen'] = ids
            saved['history_baselined'] = True
        if harness == 'antigravity':
            saved['ag_revisions'] = source.get('ag_revisions', {})
        conversation_state.save_state(path, state)
        return {'count': saved['count'], 'attempted_count': saved['attempted_count'],
                'due': saved['count'] - saved['attempted_count'] >= EVERY,
                'counter': 'finals'}


def _review_done(result: dict) -> bool:
    """fork가 원대화의 검토를 마쳤는가 — 그 검토가 이 fork의 일이다. 함께 고른 정돈·재검토·
    퇴출이 남거나(여러 번에 나눠 끝난다, Mechanism §9-4 4항) 그 결정이 거부돼도 이 시도는
    진척했다. 남은 것을 실패로 세었더니 검토를 마친 fork가 두 번 만에 세션 안 검토로
    넘어갔다(v5.0.0 운영 관측). 원대화의 검토가 끝나지 않은 시도만 실패다."""
    if result.get('ok'):
        return True
    own = result.get('scope_outcomes') or {}
    return bool(own) and all(s.get('status') == 'complete' for s in own.values())


def attempt(vault: Vault, source: dict, job: dict, executable: str) -> dict:
    """The caller serializes one conversation; the shared growth lock limits cost."""
    harness, sid = source['harness'], source['conversation_id']
    clock = observe(vault, source)
    if not clock['due']:
        return {'ok': True, 'state': 'not_due', **clock}
    if job.get('capture_error') or job.get('capture_pending'):
        return {'ok': False, 'state': 'capture_pending', **clock}
    with conversation_state.state_lock(vault, harness, sid) as path:
        state = conversation_state.load_state(vault, path, harness, sid)
        saved = state['response_growth']
        if saved['count'] - saved['attempted_count'] < EVERY:
            return {'ok': True, 'state': 'already_claimed'}
        saved['attempted_count'] = clock['count']
        saved['last_result'] = {'ok': False, 'state': 'running'}
        conversation_state.save_state(path, state)  # A crashed worker is not relaunched in a tight loop.
    try:
        result = (run(vault, source, job, executable) if job.get('pending_refs') else
                  {'ok': True, 'state': 'already_reviewed'})
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        result = {'ok': False, 'state': 'blocked', 'error': str(exc)}
    with conversation_state.state_lock(vault, harness, sid) as path:
        state = conversation_state.load_state(vault, path, harness, sid)
        saved = state['response_growth']
        # `reviewed` keeps the fork's own verdict for the hook: an unfinished side job is not a
        # wait for this conversation (#228).
        done = _review_done(result)
        saved['last_result'] = {**{k: result[k] for k in ('ok', 'state', 'error', 'output', 'cache', 'containment') if k in result},
                                'reviewed': done}
        if done:
            saved.pop('failed', None)
        elif result.get('state') not in _NOT_FORK_FAILURES:
            count = (saved.get('failed') or {}).get('count', 0) + 1
            saved['failed'] = {'count': count, 'at': time.time(),
                               'reason': result.get('error') or result.get('state')}
        if result.get('state') in {'busy', 'unavailable'}:
            saved['attempted_count'] = clock['attempted_count']
        conversation_state.save_state(path, state)
    return result


def _recovery_worker(vault: Vault, source: dict, executable: str) -> tuple[list[str], dict]:
    """Verify the working subscription, then start fresh in this vault, with no parent ID."""
    env = {**worker_preflight.subscription_env(), **runtime_env(source['harness'], source['conversation_id'])}
    argv = command(vault, source, executable, env, recovery=True)
    for key in ('CODEX_THREAD_ID', 'CODEX_VERSION', native_cli.DESKTOP_ENV, 'CLAUDE_CODE_SESSION_ID'):
        env.pop(key, None)
    return argv, env


def command(vault: Vault, source: dict, executable: str, env: dict, *, recovery: bool = False) -> list[str]:
    """Fail closed before inference. Never fall back to API credentials or a cheaper model."""
    harness, sid = source['harness'], source['conversation_id']
    conversation_state.conversation_key(vault, harness, sid)
    breach = containment_breach(vault, harness)
    if breach is not None:
        raise ValueError(breach['reason'])
    # Preflight first: it names the ChatGPT Web route the model check would only reject generically.
    executable = worker_preflight.preflight(vault, source, executable, env)
    model = source.get('model')
    if not worker_preflight.valid_source_model(model):
        raise ValueError('actual source model is unavailable')
    if recovery:
        # Also check provider, login and tool controls in the actual working
        # directory. The old chat contributes no CLI, version, cwd or policy.
        if harness not in worker_usage.PROVIDERS or worker_usage.provider([executable]) != harness:
            raise ValueError('no verified recovery worker for this subscription')
        fresh = worker_preflight.preflight(vault, {'harness': harness, 'cwd': str(vault.root)},
                                            executable, env, require_version=False)
        if fresh != executable:
            raise ValueError('recovery executable changed during preflight')
        server = str(engine_dir(vault) / 'mcp_server.py')
    if harness == 'antigravity':
        return [executable, '--input-format', 'stream-json', '--output-format', 'stream-json',
                '--disable-slash-commands', '--model', model, '--settings', worker_preflight.AGY_FORK_SETTINGS]
    if harness == 'codex':
        if recovery:
            return [executable, 'exec', '--json', '--ignore-user-config', '--model', model,
                    *worker_preflight.codex_recovery_args(source, sys.executable, server, str(vault.root)), '-']
        # Validated persistent fallback. The worker first tries an in-memory app-server
        # fork so retries and the scope brief can share the same child.
        return [executable, 'exec', 'fork', '--json', '--model', model,
                *worker_preflight.codex_overrides(source), sid, '-']
    if recovery:
        argv = adapters.get(harness).growth_argv(executable, sys.executable, server, str(vault.root))
        argv[argv.index('--settings') + 1] = worker_preflight.CLAUDE_FORK_SETTINGS
        return adapters.get(harness).cap_effort_command([*argv, '--model', model], env, vault.root)[0]
    # Persist the forked Claude session briefly so preserved reviews can receive a Turn-2
    # scope_brief follow-up; growth.run cleans up the child fork transcript after the run.
    argv = [executable, '-p', '--resume', sid, '--fork-session',
            '--model', model, '--permission-mode', source['permission_mode'],
            '--output-format', 'stream-json', '--verbose', '--settings', worker_preflight.CLAUDE_FORK_SETTINGS]
    return adapters.get(harness).cap_effort_command(argv, env, Path(source.get('cwd') or vault.root))[0]


def _ag_cache_usage(events: list) -> dict:
    last = next((e.get('result') for e in reversed(events) if e.get('event') == 'result'), None)
    u = (last or {}).get('usage') or {}
    if not isinstance(last, dict) or last.get('status') != 'SUCCESS' or not u:
        return {'measured': False, 'reason': 'no successful Antigravity usage'}
    cached = u.get('cache_read_tokens', 0)
    inp = u.get('input_tokens', 0) + cached
    return {'measured': True, 'input_tokens': inp, 'cached_input_tokens': cached,
            'output_tokens': u.get('output_tokens', 0),
            'cached_fraction': cached / inp if inp else None,
            'scope': 'cold background review (no parent KV-cache inheritance)'}


def cache_usage(output: Path, source: dict) -> dict:
    """Child usage only. Codex fork JSONL includes the parent's cumulative counters."""
    events = [json.loads(line) for line in output.read_text(encoding='utf-8').split('\n') if line.strip()]
    if source['harness'] == 'antigravity':
        return _ag_cache_usage(events)
    if source['harness'] == 'codex':
        if events and events[0].get('ephemeral') is True:
            requests, partial = worker_usage.turn_requests(events)
            if not any(requests):
                return {'measured': False, 'reason': 'no per-request usage'}
            inp, cached, out = map(sum, zip(*filter(None, requests)))
            first = requests[0]
            return {'measured': True, 'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': out,
                    'cached_fraction': cached / inp if inp else None,
                    'first_request_hit': first[1] / first[0] if first and first[0] else None,
                    **({'partial': True} if partial else {})}
        last = next((e.get('usage') for e in reversed(events) if e.get('type') == 'turn.completed'), None)
        baseline = source.get('usage')
        if not isinstance(last, dict) or not isinstance(baseline, dict):
            return {'measured': False, 'reason': 'missing cumulative baseline or successful completion'}
        values = {k: last.get(k, 0) - baseline.get(k, 0) for k in ('input_tokens', 'cached_input_tokens', 'output_tokens')}
    else:
        last = next((e for e in reversed(events) if e.get('type') == 'result'), {})
        u = last.get('usage') or {}
        if last.get('is_error') is not False or not u:
            return {'measured': False, 'reason': 'no successful Claude usage'}
        values = dict(zip(('input_tokens', 'cached_input_tokens', 'output_tokens'), worker_usage.claude_tokens(u)))
    if any(v < 0 for v in values.values()) or values['cached_input_tokens'] > values['input_tokens']:
        return {'measured': False, 'reason': 'fork baseline did not match; cumulative usage is not a cache result'}
    result = {'measured': True, **values, 'cached_fraction': values['cached_input_tokens'] / values['input_tokens']
              if values['input_tokens'] else None, 'scope': 'whole worker turn, not proof of first-request reuse'}
    if source['harness'] == 'codex' and source.get('context'):
        # For cumulative CLI counters, the first request misses at most the whole
        # turn's uncached input and holds at least the parent's last request, so its hit rate is no lower.
        uncached = values['input_tokens'] - values['cached_input_tokens']
        result['first_request_floor'] = max(0.0, 1 - uncached / source['context'])
    return result


def _auth_race(vault: Vault, result: dict) -> bool:
    """The Claude CLI exits before inference while another Claude process refreshes the shared
    OAuth token ("usually transient; retry in a minute") — 14 of 86 forks, 2026-09-25..10-05.
    Only the CLI's own final result counts: a reviewed conversation may quote the message."""
    if result.get('returncode') in (0, None) or not result.get('output'):
        return False
    try:
        lines = (vault.root / result['output'] / 'stdout.txt').read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'result':
            return event.get('is_error') is True and str(event.get('result', '')).startswith(AUTH_RACE)
    return False


def run(vault: Vault, source: dict, job: dict, executable: str) -> dict:
    """Use the existing supervisor, manifest, deadline and receipt validation."""
    if any(job.get(k) != source.get(k) for k in ('harness', 'conversation_id')):
        raise ValueError('a fork may review only its own source conversation')
    breach = containment_breach(vault, source['harness'])
    if breach is not None:
        _remember(vault, source['harness'], source['conversation_id'], {'mode': 'foreground', 'reason': breach['reason']})
        return {'ok': False, 'state': 'blocked', 'error': breach['reason']}
    # Stop named its Codex Desktop binary (`launch`); its version is asked here, off the hook's clock.
    env = {**worker_preflight.subscription_env(), **runtime_env(source['harness'], source['conversation_id'])}
    for retry in (False, True):
        try:
            argv = command(vault, source, executable, env)
            # Native trailers (stop summary, title) land seconds after Stop and change only the file.
            fresh = profile(vault, source['transcript_path'], source['harness'], source['conversation_id'])
            fresh.setdefault('cwd', source.get('cwd') or str(vault.root))
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return {'ok': False, 'state': 'unavailable', 'error': str(exc)}
        if fresh['active'] or any(fresh.get(k) != source.get(k)
                                  for k in (fresh.keys() | source.keys()) - {'fingerprint', 'usage', 'context'}):
            # A new turn or changed model/policy never forks; retry, never spend the attempt.
            return {'ok': False, 'state': 'unavailable', 'error': 'source advanced before fork; review remains pending'}
        source = fresh  # Fork, and measure cache, from the snapshot just checked.
        result = growth.run(vault, argv, limit=1, timeout=adapters.get(source['harness']).fork_timeout,
                            scope_job=job, cwd=Path(source['cwd']),
                            worker_env=env, invocation='stop_hook',
                            codex_turn=source['finals'][-1] if source['harness'] == 'codex' and source.get('finals') else None)
        if retry or not _auth_race(vault, result):
            break
        time.sleep(AUTH_RACE_WAIT)  # once: a second race stays a failed attempt, as before
    _record_if_breached(vault, source, result)
    if result.get('output'):
        try:
            directory = vault.root / result['output']
            # The server supplies child-only counters even if the parent has advanced.
            result['cache'] = (cache_usage(directory / 'stdout.txt', source)
                               if (directory / 'app-server.json').exists() or _source_unchanged(source) else
                               {'measured': False, 'reason': 'source advanced; inherited usage baseline is unconfirmed'})
        except (ValueError, OSError) as exc:
            result['cache'] = {'measured': False, 'reason': str(exc)}
    return result


if __name__ == '__main__':
    # No conversation text is passed to this process; failures remain in local status.
    payload = json.load(sys.stdin)
    after_hook(Vault.open(), payload) if payload.get('defer') else process_stop(Vault.open(), payload)
