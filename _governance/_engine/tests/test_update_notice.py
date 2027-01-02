"""A new release is announced, never applied: tag-only checks, notices until the agent acks.

Each case runs in its own process because `VAULT.root` is fixed at import. The
canonical repository is a local Git repository with tags, so no case touches the
network. The regression runner disables automatic checks for every other suite
(`OSK_UPDATE_CHECK=0`); these cases remove that switch unless they test it.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ENGINE = Path(__file__).resolve().parents[1]

SETUP = r'''
import json, os, subprocess, sys, time
from pathlib import Path
from unittest import mock
from osk import cli, core, update, update_check, validate, daemon_control, update_plan, update_source, update_state, update_txn
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
validate.make_mini_vault(VAULT, root)
def git(*a, cwd):
    subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True)
git('init', '-q', '-b', 'main', str(root), cwd=root.parent)
up = root.parent / 'upstream'
git('init', '-q', '-b', 'main', str(up), cwd=root.parent)
git('-c', 'user.email=t@t', '-c', 'user.name=t', '-c', 'commit.gpgsign=false',
    'commit', '-q', '--allow-empty', '-m', 'release', cwd=up)
# Numeric order (v4.10.0 > v4.9.0); a pre-release, a non-version tag and a branch
# that looks like a version are not releases.
for tag in ('v4.0.0', 'v4.1.0', 'v4.9.0', 'v4.10.0', 'v4.11.0-rc.1', 'latest'):
    git('tag', tag, cwd=up)
git('branch', 'v9.9.9', cwd=up)
config = root / '.osk/config.json'
config.parent.mkdir()
def configure(**upstream):
    config.write_text(json.dumps({'upstream': {'source': 'git', 'url': str(up), 'pin': None,
                                               **upstream}}), encoding='utf-8')
configure()
def done(version, fill):
    core.ledger_append(update_state.journal_path(VAULT), {'kind': 'done', 'version': version,
                                               'attest': 'sha256:' + fill * 64})
state_path = core.local_lock_path(update_check.STATE, VAULT.root)
def cached(**over):
    state = {'at': time.time(), 'url': str(up), 'latest': 'v4.10.0', 'error': None, **over}
    state_path.write_text(json.dumps(state), encoding='utf-8')
    return state
'''


def _run(script: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        env = {k: v for k, v in os.environ.items() if k != 'OSK_UPDATE_CHECK'}
        env.update(OSK_VAULT_ROOT=str(Path(td) / 'vault'), PYTHONPATH=str(ENGINE),
                   PYTHONUTF8='1')
        return subprocess.run([sys.executable, '-c', script], env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=180)


class UpdateNoticeTests(unittest.TestCase):
    def check_case(self, body: str) -> None:
        result = _run(SETUP + body)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_check_notices_every_session_until_acked_and_clears_when_the_journal_catches_up(self):
        self.check_case(r'''
done('v4.0.0', '0')
assert update_state.current_version(VAULT) == 'v4.0.0'
# The first surface asks nothing of the network itself: it starts a detached check.
assert update_check.available(VAULT) is None
proc = update_check.ensure_fresh(VAULT)
assert proc is not None and proc.args[-1] == 'osk.update_check', proc
assert proc.wait(timeout=90) == 0
state = json.loads(state_path.read_text(encoding='utf-8'))
assert state['latest'] == 'v4.10.0' and state['error'] is None and state['url'] == str(up), state
assert update_check.ensure_fresh(VAULT) is None, 'a fresh check was started again'
# Every session until the agent records that it got the notice.
command = core.cli_command(VAULT, 'update', '--to', 'v4.10.0', '--apply')
ack = core.cli_command(VAULT, 'update', '--ack', 'v4.10.0')
agent, user = update_check.session_notice(VAULT)
assert 'v4.10.0' in user and 'v4.0.0' in user and 'update osk' in user, user
assert agent.startswith('[osk new release — v4.10.0 · this vault v4.0.0]'), agent
assert command in agent and ack in agent, agent
assert 'preview without --apply' in agent and 'wait for the user' in agent, agent
assert '--review-id' in agent and 'including governance' in agent, agent
assert update_check.session_notice(VAULT) == (agent, user), 'the next session hears it again'
seen = update_check.surface(VAULT)
assert seen['latest'] == 'v4.10.0' and seen['current'] == 'v4.0.0', seen
assert ack in seen['notify'] and command in seen['how'], seen
assert 'notify' in update_check.surface(VAULT), 'the surface tells until the ack too'
# The command the agent is given runs from any folder in the host's own shell,
# without PYTHONPATH or OSK_VAULT_ROOT in its environment.
bare = {k: v for k, v in os.environ.items() if k not in ('OSK_VAULT_ROOT', 'PYTHONPATH')}
probe = core.cli_command(VAULT, 'update', '--check')
shell = (['powershell', '-NoProfile', '-NonInteractive', '-Command', probe] if os.name == 'nt'
         else ['sh', '-c', probe])
r = subprocess.run(shell, capture_output=True, text=True, encoding='utf-8', errors='replace',
                   cwd=str(root.parent), env=bare, timeout=90)
assert r.returncode == 0 and json.loads(r.stdout)['latest'] == 'v4.10.0', (r.returncode, r.stdout, r.stderr)
# `status` shows the comparison; `--check` asks again and is exclusive.
r = subprocess.run([sys.executable, '-m', 'osk.cli', 'status'], capture_output=True,
                   text=True, encoding='utf-8')
assert r.returncode == 0, r.stderr
st = json.loads(r.stdout)['update']
assert st['latest'] == 'v4.10.0' and st['available'] and 'auto_off' not in st, st
assert st['checked_at'] and st['checked_at'].endswith('(KST)'), st
r = subprocess.run([sys.executable, '-m', 'osk.update', '--check'], capture_output=True,
                   text=True, encoding='utf-8')
assert r.returncode == 0, r.stderr
rep = json.loads(r.stdout)
assert (rep['latest'], rep['current'], rep['available']) == ('v4.10.0', 'v4.0.0', True), rep
r = subprocess.run([sys.executable, '-m', 'osk.update', '--check', '--apply'],
                   capture_output=True, text=True, encoding='utf-8')
assert r.returncode != 0 and '--check' in r.stderr, (r.returncode, r.stderr)
# `--ack` takes only the release being announced, alone, and records it here and in the ledger.
def ack_run(*args):
    return subprocess.run([sys.executable, '-m', 'osk.update', *args], capture_output=True,
                          text=True, encoding='utf-8')
r = ack_run('--ack', 'v4.9.0')
assert r.returncode != 0 and 'v4.10.0' in r.stderr, (r.returncode, r.stderr)
r = ack_run('--ack', 'v4.10.0', '--check')
assert r.returncode != 0 and '--ack' in r.stderr, (r.returncode, r.stderr)
assert update_check.session_notice(VAULT)[0], 'a refused ack recorded nothing'
r = ack_run('--ack', 'v4.10.0')
assert r.returncode == 0 and json.loads(r.stdout) == {'acked': 'v4.10.0', 'synced': True}, (r.stdout, r.stderr)
assert json.loads(core.local_lock_path(update_check.ACK, VAULT.root).read_text(encoding='utf-8'))['version'] == 'v4.10.0'
assert [x['version'] for x in core.ledger_read(update_check.acks_path(VAULT))] == ['v4.10.0']
assert update_check.session_notice(VAULT) == ('', '')
seen = update_check.surface(VAULT)
assert seen['acked'] is True and 'notify' not in seen and command in seen['how'], seen
assert update_check.report(VAULT)['acked'] is True
assert 'Ledger JSON integrity' in validate.run(VAULT, cli.published_tools)['pass']
# A newer release is not covered by the ack of an older one.
cached(latest='v4.12.0')
assert update_check.session_notice(VAULT)[0].startswith('[osk new release — v4.12.0'), 'newer release'
cached()
# Another device updated and the synced journal arrived: nothing is left to announce.
done('v4.10.0', '1')
assert update_state.current_version(VAULT) == 'v4.10.0'
assert update_check.available(VAULT) is None and update_check.surface(VAULT) is None
assert update_check.session_notice(VAULT) == ('', '')
''')

    def test_notice_links_the_release_notes_of_a_github_source(self):
        self.check_case(r'''
done('v4.0.0', '0')
# The local test source has no release page, so no link is made up.
cached()
agent, user = update_check.session_notice(VAULT)
assert user and 'releases/tag' not in user + agent, (user, agent)
assert 'OPERATE-AGENT.md' in agent, agent          # the agent's own guide, whatever the source
assert 'notes' not in update_check.surface(VAULT)
link = 'https://github.com/o/r/releases/tag/v4.10.0'
for url in ('https://github.com/o/r.git', 'git@github.com:o/r.git', 'https://github.com/o/r'):
    configure(url=url)
    cached(url=url)
    agent, user = update_check.session_notice(VAULT)
    assert user.endswith(' Release notes: ' + link), (url, user)
    assert link in agent and 'upgrade guide' in agent and 'OPERATE-AGENT.md' in agent, (url, agent)
    assert update_check.surface(VAULT)['notes'] == link, url
''')

    def test_switches_pins_and_failures(self):
        self.check_case(r'''
# Without a known version there is nothing to compare, so nothing is checked.
assert update_check.off_reason(VAULT) and update_check.ensure_fresh(VAULT) is None
done('v4.0.0', '0')
fresh = cached()
assert update_check.available(VAULT) == {'latest': 'v4.10.0', 'current': 'v4.0.0'}
cached(at=time.time() - update_check.CHECK_EVERY - 1)
def blocked():
    with mock.patch.object(core, 'spawn_worker', side_effect=AssertionError('spawned')):
        assert update_check.ensure_fresh(VAULT) is None
    return (update_check.available(VAULT) is None and update_check.surface(VAULT) is None
            and update_check.session_notice(VAULT) == ('', ''))
os.environ['OSK_UPDATE_CHECK'] = '0'
assert blocked(), 'environment switch'
del os.environ['OSK_UPDATE_CHECK']
config.write_text(json.dumps({'upstream': {'source': 'git', 'url': str(up)},
                              'update_check': False}), encoding='utf-8')
assert blocked(), 'configuration switch'
configure(source='bundle')
assert blocked(), 'bundle source'
configure(pin='v4.0.0')
assert blocked(), 'pinned version'
assert 'pin' in update_check.report(VAULT)['auto_off'], update_check.report(VAULT)
# A result from another source is not announced, and that source is due.
configure(url=str(up) + '-mirror')
assert update_check.available(VAULT) is None
assert update_check.due(fresh, str(up) + '-mirror')
# A failed check is recorded, keeps the last result, and is retried after an hour.
missing = str(root.parent / 'missing.git')
configure(url=missing)
cached(url=missing)
rep = update_check.check(VAULT)
st = json.loads(state_path.read_text(encoding='utf-8'))
assert st['error'] and rep['error'] and st['latest'] == 'v4.10.0', st
assert not update_check.due(st, missing)
assert update_check.due(st, missing, now=st['at'] + update_check.RETRY_AFTER)
assert not update_check.due(dict(st, error=None), missing, now=st['at'] + update_check.RETRY_AFTER)
assert update_check.due(dict(st, error=None), missing, now=st['at'] - 60), 'clock moved back'
r = subprocess.run([sys.executable, '-m', 'osk.update', '--check'], capture_output=True,
                   text=True, encoding='utf-8')
assert r.returncode == 1 and json.loads(r.stdout)['error'], (r.returncode, r.stdout)
''')

    def test_unattended_query_and_detached_worker_hold_no_terminal(self):
        self.check_case(r'''
seen = {}
TAGS = 'x\trefs/tags/v1.2.3\ny\trefs/tags/v1.2\n'
def fake_run(cmd, **kw):
    seen.clear()
    seen.update(kw, cmd=cmd)
    if hasattr(kw.get('stdout'), 'write'):      # unattended: output goes to a file
        kw['stdout'].write(TAGS.encode())
        return subprocess.CompletedProcess(cmd, 0)
    return subprocess.CompletedProcess(cmd, 0, TAGS, '')
os.environ['GIT_ASKPASS'] = os.environ['SSH_ASKPASS'] = 'ask'
with mock.patch.object(update_source.subprocess, 'run', side_effect=fake_run):
    assert update_source.latest_release_tag('U', timeout=5, unattended=True) == 'v1.2.3'
    assert seen['cmd'][:3] == ['git', '-c', 'core.askPass='], seen['cmd']
    assert not {'GIT_ASKPASS', 'SSH_ASKPASS'} & set(seen['env']), seen
    assert seen['stdin'] is subprocess.DEVNULL and seen['timeout'] == 5, seen
    # No pipe: a lingering grandchild cannot hold the timed-out wait open.
    assert hasattr(seen['stdout'], 'write') and hasattr(seen['stderr'], 'write'), seen
    assert 'capture_output' not in seen, seen
    assert seen['env']['GIT_TERMINAL_PROMPT'] == '0', seen
    assert seen['env']['GCM_INTERACTIVE'] == 'never', seen
    assert seen['creationflags'] == (0x08000000 if os.name == 'nt' else 0), seen
    assert update_source.latest_release_tag('U') == 'v1.2.3'
    assert seen['cmd'][:2] == ['git', 'ls-remote'], seen['cmd']
    assert 'env' not in seen and 'stdin' not in seen and seen['timeout'] == 60, seen
    assert seen['capture_output'] is True, seen
# A real timeout ends the check with a recorded error instead of hanging.
def slow_run(cmd, **kw):
    raise subprocess.TimeoutExpired(cmd, kw['timeout'])
done('v4.0.0', '0')
with mock.patch.object(update_source.subprocess, 'run', side_effect=slow_run):
    rep = update_check.check(VAULT, unattended=True)
assert rep['error'] and 'TimeoutExpired' in rep['error'], rep
with mock.patch.object(core.subprocess, 'Popen') as popen:
    core.spawn_worker(VAULT, 'osk.update_check')
kw = popen.call_args.kwargs
assert popen.call_args.args[0][1:] == ['-m', 'osk.update_check'], popen.call_args
assert all(kw[k] is subprocess.DEVNULL for k in ('stdin', 'stdout', 'stderr')), kw
assert kw['env']['OSK_VAULT_ROOT'] == str(VAULT.root) and kw['cwd'] == VAULT.root, kw
assert kw['start_new_session'] == (os.name != 'nt'), kw
assert kw['creationflags'] == (0x08000200 if os.name == 'nt' else 0), kw
''')

    def test_unattended_query_never_asks_for_credentials(self):
        self.check_case(r'''
import http.server, threading
class Deny(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="osk"')
        self.send_header('Content-Length', '0')
        self.end_headers()
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Deny)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = 'http://127.0.0.1:%d/osk.git' % server.server_address[1]
# An askpass that answers and notes each prompt. Git finds a script's
# interpreter by name on PATH on Windows and by its path elsewhere.
asked = root.parent / 'asked.txt'
askpass = root.parent / 'askpass.py'
askpass.write_text('#!' + Path(sys.executable).as_posix() + '\n'
                   'import os, sys\n'
                   'with open(os.environ["OSK_ASKED"], "a", encoding="utf-8") as f:\n'
                   '    f.write(sys.argv[-1] + "\\n")\n'
                   'print("secret")\n', encoding='utf-8')
askpass.chmod(0o755)
gitconfig = root.parent / 'gitconfig'
# No system or user credential helper, and no terminal prompt even when attended:
# a harness that cannot reach the askpass fails here instead of waiting for input.
os.environ.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM='1',
                  GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', OSK_ASKED=str(asked),
                  NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                  PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
def prompts(route, unattended):
    """The prompts one denied query put to the askpass reached through `route`."""
    gitconfig.write_text('[core]\n\taskPass = %s\n' % askpass.as_posix()
                         if route == 'core.askPass' else '', encoding='utf-8')
    for name in ('GIT_ASKPASS', 'SSH_ASKPASS'):
        if name == route:
            os.environ[name] = str(askpass)
        else:
            os.environ.pop(name, None)
    asked.unlink(missing_ok=True)
    try:
        update_source.latest_release_tag(url, timeout=60, unattended=unattended)
    except update_state.UpdateError as e:
        return (asked.read_text(encoding='utf-8') if asked.exists() else ''), str(e)
    raise AssertionError('a denied query returned tags')
for route in ('GIT_ASKPASS', 'core.askPass', 'SSH_ASKPASS'):
    shown, _ = prompts(route, unattended=False)
    assert 'Username' in shown, (route, 'the harness did not reach the askpass', shown)
    shown, error = prompts(route, unattended=True)
    assert shown == '', (route, shown)
    assert 'could not read Username' in error, (route, error)
server.shutdown()
''')

    def test_one_relay_for_combined_notices_without_an_english_screen_copy(self):
        self.check_case(r'''
from osk import display, health_check, hook_text, notices
from scripts.hooks import claude_session_start as start
import io
display.configure(VAULT, language="ko")
done("v4.0.0", "0")
cached()
usage = {"alerts": {"Blocked capture": {"count": 7, "priority": "urgent"},
                    "Recurring scheduled run problems": {"count": 1, "priority": "attention"},
                    "Unreviewed chats idle for four weeks": {"count": 47, "priority": "attention"}}}
health_check.record(VAULT, "FAIL", {"근거 절": 8, "구형 3칸 관측 줄": 7}, usage=usage)
payload = {"session_id": "chat", "harness": "claude", "cwd": str(root), "hook_event_name": "SessionStart"}
with mock.patch('sys.stdin', io.StringIO(json.dumps(payload))), mock.patch.object(start, 'emit_raw') as emitted, \
        mock.patch('osk.response_growth.defer'):
    start.main()
out = json.loads(emitted.call_args.args[0])
assert 'systemMessage' not in out, out
ctx = out['hookSpecificOutput']['additionalContext']
assert ctx.count("Relay once in Korean") == ctx.count('Clean up OSK') == 1, ctx
assert 'doctor --apps' in ctx and '--told' in ctx and '--ack' in ctx
assert ctx.index('[OSK warning]') < ctx.index('[OSK info]')
line = next(x for x in ctx.splitlines() if 'Blocked capture' in x)
assert 'review on this device' in line and 'scheduled review runs elsewhere' in line, line
assert 'review on this device' in health_check.session_notice(VAULT)[1]
assert 'doctor' not in line and all(x in line for x in ('(7)', '(1)', '(47)', 'Evidence section: 8', 'lines: 7'))
assert health_check.session_notice(VAULT)[2], "sending context is not delivery"
assert not update_check.acked(VAULT, 'v4.10.0')
block = hook_text.Block
text, folded = hook_text.assemble([block("memory", notices.WARNING + "not a command"),
                                  block("notice", notices.INFO + "x"*300, 40)], 140)
assert "Relay once" not in text and "notice" in folded, text
''')

    def test_session_start_shows_the_user_and_briefs_the_agent_until_acked(self):
        self.check_case(r'''
from osk import display
display.configure(VAULT, language='en')
done('v4.0.0', '0')
cached()
project = root.parent / 'my-app'
project.mkdir()
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'
def start(session='hook-release'):
    payload = {'session_id': session, 'cwd': str(project),
               'hook_event_name': 'SessionStart', 'source': 'startup'}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))
first = start()
text = first['hookSpecificOutput']['additionalContext']
assert text.startswith('[osk session start'), text[:200]
assert text.index('[osk new release — v4.10.0 · this vault v4.0.0]') > 0, text
assert 'v4.10.0' in first['systemMessage'], first
assert 'update osk' in first['systemMessage'], first
assert core.cli_command(VAULT, 'update', '--ack', 'v4.10.0') in text, text
second = start('hook-release-later')      # the next session: no ack yet, so it comes again
assert 'v4.10.0' in second['systemMessage'], second
assert '[osk new release' in second['hookSpecificOutput']['additionalContext'], second
update_check.ack(VAULT, 'v4.10.0')
third = start('hook-release-acked')
assert 'systemMessage' not in third, third
assert '[osk new release' not in third['hookSpecificOutput']['additionalContext'], third
''')

    def test_session_start_tells_a_failing_vault_check_and_the_user_hears_it_once(self):
        self.check_case(r'''
from osk import display
display.configure(VAULT, language='en')
from osk import health_check
done('v4.0.0', '0')
cached()
health_check.record(VAULT, 'FAIL', {'근거 절': 33})
project = root.parent / 'my-app'
project.mkdir()
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'
def start(session):
    payload = {'session_id': session, 'cwd': str(project),
               'hook_event_name': 'SessionStart', 'source': 'startup'}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))
first = start('hook-health')
text = first['hookSpecificOutput']['additionalContext']
assert '[osk check — validation failures: 33 · Evidence section: 33' in text, text
assert '[OSK warning]' in first['systemMessage'] and 'Evidence section: 33' in first['systemMessage'], first
second = start('hook-health-later')       # the agent hears it again; the user was told once
assert '[osk check — validation failures: 33' in second['hookSpecificOutput']['additionalContext'], second
assert '[OSK warning]' not in second.get('systemMessage', ''), second
health_check.record(VAULT, 'PASS', {})
third = start('hook-health-sound')
assert '[osk check' not in third['hookSpecificOutput']['additionalContext'], third
''')

    def test_start_separates_the_installed_version_from_historical_memory(self):
        self.check_case(r'''
from osk import routing, scope_memory
os.environ.update(OSK_UPDATE_CHECK='0', OSK_HOOK_WORKER='0')
project = root.parent / 'W1'
project.mkdir()
routing.set_primary(VAULT, 'W1', 'W1', 'fixture')
old = '지난 점검 당시 OSK 설치판은 v3.1.0이었다.'
scope_memory.replace(VAULT, 'W1', old, scope_memory.read(VAULT, 'W1')['hash'])
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'
def header(session):
    payload = {'cwd': str(project), 'session_id': session, 'hook_event_name': 'SessionStart', 'source': 'startup'}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload), text=True, encoding='utf-8',
                       capture_output=True, timeout=90, check=True)
    text = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
    assert old in text and scope_memory.read(VAULT, 'W1')['text'] == old
    return text.split(old, 1)[0].splitlines()

assert 'Installed OSK version (from the update journal): Unknown' in header('no-history')
done('v4.0.0', '0')
assert 'Installed OSK version (from the update journal): v4.0.0' in header('installed')
done('v4.1.0', '1')
assert 'Installed OSK version (from the update journal): v4.1.0' in header('updated')
update_state.journal_path(VAULT).write_text('{damaged\n', encoding='utf-8')
assert 'Installed OSK version (from the update journal): Unknown' in header('unreadable')
''')

    def test_session_start_and_doctor_tell_a_sync_daemon_that_stopped(self):
        self.check_case(r'''
from osk import display
display.configure(VAULT, language='en')
import sync_daemon
from osk import doctor
project = root.parent / 'my-app'
project.mkdir()
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'
def start(session):
    payload = {'session_id': session, 'cwd': str(project),
               'hook_event_name': 'SessionStart', 'source': 'startup'}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))
quiet = start('sync-none')                # a device without the daemon hears nothing
assert '[osk sync has stalled' not in quiet['hookSpecificOutput']['additionalContext'], quiet
assert not any(i['check'] == 'Sync Daemon' for i in doctor._engine(VAULT, {'runs': {}}))
sync_daemon._record(root, '전송 보류 — setup이 확인해 적은 전송 대상이 없다(로컬 커밋만)')
told = start('sync-held')
text = told['hookSpecificOutput']['additionalContext']
assert '[osk sync has stalled — 전송 보류' in text and str(root / 'public-docs' / 'OPERATE-AGENT.md') in text, text
assert 'Check OSK backup' in told['systemMessage'] and '전송 보류' not in told['systemMessage'], told
item = {i['check']: i for i in doctor._engine(VAULT, {'runs': {}})}['Sync Daemon']
assert item['level'] == 'warn' and 'setup.py --sync' in item['fix'], item
assert 'sync.targets_id' in item['fix'] and '--sync-targets' in item['fix'], item
assert 'setup.py --apply --sync' not in item['fix'], item
sync_daemon._record(root, 'ok')
assert '[osk sync has stalled' not in start('sync-ok')['hookSpecificOutput']['additionalContext']
assert {i['check']: i for i in doctor._engine(VAULT, {'runs': {}})}['Sync Daemon']['level'] == 'ok'
''')

    def test_a_host_without_a_user_screen_relays_the_notice_through_the_agent(self):
        self.check_case(r'''
done('v4.0.0', '0')
cached()
project = root.parent / 'my-app'
project.mkdir()
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'
def start(sid):
    # Antigravity: camelCase input; the context comes back only as an injected step.
    payload = {'conversationId': sid, 'workspacePaths': [str(project)],
               'transcriptPath': str(root.parent / sid / 'transcript_full.jsonl')}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90,
                       env={**os.environ, 'ANTIGRAVITY_CONVERSATION_ID': sid})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))
first = start('a1')
assert 'systemMessage' not in first, first
text = first['injectSteps'][0]['systemMessage']['systemMessage']
line = text[text.index('[osk new release — v4.10.0 · this vault v4.0.0]'):]
assert "Relay once in the user's language" in text and 'update osk' in text, line
assert 'once you have relayed it to the user, run ' + core.cli_command(VAULT, 'update', '--ack', 'v4.10.0') in line.replace('`', ''), line
second = start('a2')      # shown, but not acked: the next conversation hears it again
assert '[osk new release' in second['injectSteps'][0]['systemMessage']['systemMessage'], second
''')

    def test_the_ack_is_kept_on_this_device_and_reaches_the_others_by_sync(self):
        self.check_case(r'''
done('v4.0.0', '0')
cached()
# A growth worker's overview reaches no user: it is not told to relay the notice (PR #114 review).
with mock.patch.dict(os.environ, {'OSK_GROWTH_WORKER': '1'}):
    seen = update_check.surface(VAULT)
assert seen['latest'] == 'v4.10.0' and 'notify' not in seen and 'acked' not in seen, seen
assert update_check.session_notice(VAULT)[0], 'the worker spent nothing'
# Another device acked and its ledger row arrived by sync: this device has no record of its own.
core.ledger_append(update_check.acks_path(VAULT), {'kind': 'ack', 'version': 'v4.10.0'})
assert not core.local_lock_path(update_check.ACK, VAULT.root).exists()
assert update_check.session_notice(VAULT) == ('', '') == update_check.session_notice(VAULT, screen=False)
assert update_check.surface(VAULT)['acked'] is True
# The ledger cannot take the row: this device still stops on its own record, and the CLI says so.
cached(latest='v4.12.0')
with mock.patch.object(core, 'ledger_append', side_effect=OSError('read-only')):
    rep = update_check.ack(VAULT, 'v4.12.0')
assert rep['acked'] == 'v4.12.0' and rep['synced'] is False and 'read-only' in rep['error'], rep
assert update_check.session_notice(VAULT) == ('', '')
# A damaged ledger is read as no ack: without this device's record the notice stays.
core.local_lock_path(update_check.ACK, VAULT.root).unlink()
with update_check.acks_path(VAULT).open('a', encoding='utf-8') as f:
    f.write('{"kind": "ack", "vers\n')
assert update_check.session_notice(VAULT)[0].startswith('[osk new release — v4.12.0'), 'damaged ledger'
assert any('release.jsonl' in str(f) for f in validate.run(VAULT, cli.published_tools)['fail']), 'the validator reads it'
r = subprocess.run([sys.executable, '-m', 'osk.update', '--ack', 'v4.12.0'], capture_output=True,
                   text=True, encoding='utf-8')
assert r.returncode == 1 and json.loads(r.stdout)['synced'] is False, (r.returncode, r.stdout)
assert update_check.session_notice(VAULT) == ('', ''), 'recorded on this device'
''')

    def test_overview_carries_the_release_for_hosts_without_hooks(self):
        self.check_case(r'''
done('v4.0.0', '0')
cached()
sys.path.insert(0, str(Path(update.__file__).resolve().parents[1]))
import mcp_server as M
o = M.overview()
assert o['update']['latest'] == 'v4.10.0' and 'notify' in o['update'], o.get('update')
assert core.cli_command(VAULT, 'update', '--to', 'v4.10.0', '--apply') in o['update']['how'], o['update']
assert core.cli_command(VAULT, 'update', '--ack', 'v4.10.0') in o['update']['notify'], o['update']
update_check.ack(VAULT, 'v4.10.0')
o = M.overview()['update']
assert o['acked'] is True and 'notify' not in o, o
done('v4.10.0', '1')
assert 'update' not in M.overview()
''')


    def test_containment_notice_and_recheck_are_bound_to_the_block(self):
        self.check_case(r'''
from osk import display
display.configure(VAULT, language='en')
from osk import doctor, harness, notices, worker_preflight as w, hook_text
from scripts.hooks import claude_session_start as start
import mcp_server as M
done('v4.0.0', '0')
cached()
assert 'containment' not in M.overview()
assert start._containment_notice(VAULT, None) == ('', '', '')
folder = root / 'old'
folder.mkdir()
log = folder / 'stdout.txt'
log.write_text('{"message":{"content":[{"type":"tool_use","name":"bad"}]}}')
entry = w.record_containment_breach(VAULT, 'claude', None, ['bad'], 'r', output='old', evidence=w.audit_run('claude', log)[1])
assert M.overview()['containment']['blocked'] == ['claude']
with mock.patch.dict(os.environ, OSK_GROWTH_WORKER='1'):
    assert 'containment' not in M.overview()
def call():
    payload = {'session_id': str(time.time_ns()), 'cwd': str(root), 'harness': 'claude',
               'hook_event_name': 'SessionStart', 'source': 'startup'}
    import io
    with mock.patch('sys.stdin', io.StringIO(json.dumps(payload))), mock.patch.object(start, 'emit_raw') as emitted, \
            mock.patch('osk.response_growth.defer'):
        start.main()
    return json.loads(emitted.call_args.args[0]).get('systemMessage', '')
assert 'blocked for claude' in call()
assert 'blocked for claude' not in call()
# Same bytes with an engine whose new audit accepts them, as on a second device.
with mock.patch.object(w, 'audit_fork', return_value={'ok': True, 'violations': []}):
    text, user, ack = start._containment_notice(VAULT, True)
    assert 'Recheck passed' in user and 'doctor --repair' not in user and not text and ack.startswith('containment:'), (text, user, ack)
    for host in ('kiro', 'antigravity'):
        agent, screen, silent = start._containment_notice(VAULT, harness.get(host).screen)
        assert ack in agent and '[OSK warning]' in agent and not screen and not silent
        kept, _ = hook_text.assemble([hook_text.Block("containment", agent), hook_text.Block("body", "x"*3000, 95)], 2800)
        assert ack in kept
    assert doctor.told(VAULT, ack)['ok']
    assert start._containment_notice(VAULT, None) == ('', '', '')
    assert w.containment_breach(VAULT, 'claude') == entry
assert not doctor.told(VAULT, ack)['ok']
assert 'blocked for claude' in call()
assert 'blocked for claude' not in call()
w.record_containment_breach(VAULT, 'claude', None, ['bad'], 'r', output='old', evidence=w.audit_run('claude', log)[1])
assert 'blocked for claude' in call()
assert w.containment_status(VAULT)[0]['basis'] == 'breach'
log.write_text('{}')
assert w.containment_status(VAULT)[0]['basis'] == 'changed'
# A replacement between the first audit and persistence must never become the original evidence.
log.write_text('{"message":{"content":[{"type":"tool_use","name":"bad"}]}}')
audit, digest = w.audit_run('claude', log)
assert digest and not audit['ok']
log.write_text('{}')
w.record_containment_breach(VAULT, 'claude', None, audit['violations'], 'r', 'old', evidence=digest)
assert w.containment_status(VAULT)[0]['basis'] == 'changed'
# A fixed nesting depth can hit JSONDecodeError or RecursionError depending
# on the interpreter and stack size. Neither can clear the original block.
deep = '[' * 3000
log.write_text(deep)
assert w.containment_status(VAULT)[0]['basis'] in ('changed', 'missing')
# Preview without acknowledging. If the real decoder already raised
# RecursionError the next check has the same notice identity.
assert 'blocked for claude' in start._containment_notice(VAULT, True)[1]

# Exercise the specific unreadable-evidence path on every supported runtime.
def nested_json(line, *args, **kwargs):
    if line == deep:
        raise RecursionError('nested JSON')
    return json.loads(line, *args, **kwargs)

with mock.patch.object(w, 'json', wraps=json) as decoder:
    decoder.loads.side_effect = nested_json
    assert w.containment_status(VAULT)[0]['basis'] == 'missing'
    assert w.audit_run('claude', log)[1] is None
    assert 'blocked for claude' in call()
    assert 'blocked for claude' not in call()
log.write_text('{}')
log.unlink()
assert w.containment_status(VAULT)[0]['basis'] == 'missing'
''')

    def test_overview_carries_a_failing_vault_check_for_hosts_without_hooks(self):
        self.check_case(r'''
from osk import health_check
done('v4.0.0', '0')
cached()          # a release check that is not due: the overview starts no detached worker
sys.path.insert(0, str(Path(update.__file__).resolve().parents[1]))
import mcp_server as M
assert 'health' not in M.overview()
health_check.record(VAULT, 'FAIL', {'근거 절': 33})
o = M.overview()['health']
assert o['verdict'] == 'FAIL' and o['failures'] == {'근거 절': 33} and 'doctor --repair' in o['how'], o
health_check.record(VAULT, 'PASS', {})
assert 'health' not in M.overview()
''')


    def test_doctor_warns_when_canonical_workflows_remain_in_personal_vault(self):
        self.check_case(r'''
from osk import doctor, setup
wf_dir = root / '.github' / 'workflows'
wf_dir.mkdir(parents=True)
ci_yml = wf_dir / 'ci.yml'
rel_yml = wf_dir / 'release.yml'
ci_yml.write_text('name: ci\nrun: python _governance/_engine/tests/test_regression.py\n', encoding='utf-8')
rel_yml.write_text('name: release\nuses: ./.github/workflows/ci.yml\nfile: release.json\n', encoding='utf-8')
# Without update history (e.g. canonical checkout), doctor stays quiet.
assert doctor.canonical_workflows(VAULT) == []
assert not any(i['check'] == 'Upstream workflows' for i in doctor._engine(VAULT, {'runs': {}}))
# Once this vault has update history (personal instance), only push-triggered ci.yml is flagged (never workflow_dispatch release.yml).
done('v6.2.7', '0')
assert doctor.canonical_workflows(VAULT) == ['.github/workflows/ci.yml']
item = {i['check']: i for i in doctor._engine(VAULT, {'runs': {}})}['Upstream workflows']
assert item['level'] == 'warn', item
assert 'git rm .github/workflows/ci.yml`' in item['fix'], item
assert 'release.yml' not in item['fix'] and 'git rm -r' not in item['fix'] and 'Check for local edits first' in item['fix'], item
# Already-guarded canonical ci.yml does not run on personal push and stays quiet.
ci_yml.write_text(
    "name: ci\nif: github.event_name != 'push' || github.repository == 'lpaiu-cs/osk-system'\n"
    "run: python _governance/_engine/tests/test_regression.py\n",
    encoding='utf-8',
)
assert doctor.canonical_workflows(VAULT) == []
ci_yml.write_text('name: ci\nrun: python _governance/_engine/tests/test_regression.py\n', encoding='utf-8')
# Canonical git origin suppresses the warning.
subprocess.run(['git', '-C', str(root), 'init', '-q', '-b', 'main'], check=True)
subprocess.run(['git', '-C', str(root), 'remote', 'add', 'origin', 'https://github.com/lpaiu-cs/osk-system.git'], check=True)
assert doctor.canonical_workflows(VAULT) == []
# Personal private remote with coexisting custom workflow targets ONLY ci.yml.
subprocess.run(['git', '-C', str(root), 'remote', 'set-url', 'origin', 'https://github.com/someone/my-vault.git'], check=True)
backup_yml = wf_dir / 'backup.yml'
backup_yml.write_text('name: my-backup\nrun: echo backup\n', encoding='utf-8')
assert doctor.canonical_workflows(VAULT) == ['.github/workflows/ci.yml']
item = {i['check']: i for i in doctor._engine(VAULT, {'runs': {}})}['Upstream workflows']
assert 'git rm .github/workflows/ci.yml`' in item['fix'], item
assert 'backup.yml' not in item['fix'] and 'git rm -r' not in item['fix'], item
# setup._sync surfaces the same targeted note when canonical and custom workflows coexist.
with mock.patch.object(setup, '_sync_checks', return_value=(None, [], [])), \
     mock.patch.object(setup.services, 'plan', return_value={'action': 'keep'}):
    sync_plan = setup._sync(VAULT, None, False)
assert sync_plan.get('notes'), sync_plan
note = sync_plan['notes'][0]
assert 'git rm .github/workflows/ci.yml`' in note and 'backup.yml' not in note and 'git rm -r' not in note, note
# Damaged update.jsonl never crashes doctor or setup.
with update_state.journal_path(VAULT).open('a', encoding='utf-8') as f:
    f.write('{"kind": "done", "broken\n')
assert doctor.canonical_workflows(VAULT) == []
eng_items = doctor._engine(VAULT, {'runs': {}})
assert any(i['check'] == 'Python' for i in eng_items), eng_items
# release.yml alone or user's own custom workflow is never flagged.
update_state.journal_path(VAULT).unlink()
done('v6.2.7', '0')
ci_yml.write_text('name: my-notes-check\nrun: echo ok\n', encoding='utf-8')
assert doctor.canonical_workflows(VAULT) == []
assert not any(i['check'] == 'Upstream workflows' for i in doctor._engine(VAULT, {'runs': {}}))
''')

    def test_session_start_hook_warns_about_canonical_workflows_on_screen_and_headless_hosts(self):
        self.check_case(r'''
from osk import display
display.configure(VAULT, language='en')
done('v6.2.7', '0')
cached(latest='v6.2.7')
wf_dir = root / '.github' / 'workflows'
wf_dir.mkdir(parents=True)
ci_yml = wf_dir / 'ci.yml'
ci_yml.write_text('name: ci\nrun: python _governance/_engine/tests/test_regression.py\n', encoding='utf-8')
(wf_dir / 'backup.yml').write_text('name: my-backup\nrun: echo ok\n', encoding='utf-8')
project = root.parent / 'my-app'
project.mkdir()
hook = Path(update.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py'

def start_claude(sid):
    payload = {'session_id': sid, 'cwd': str(project),
               'hook_event_name': 'SessionStart', 'source': 'startup'}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))

def start_agy(sid):
    payload = {'conversationId': sid, 'workspacePaths': [str(project)],
               'transcriptPath': str(root.parent / sid / 'transcript_full.jsonl')}
    r = subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                       capture_output=True, timeout=90,
                       env={**os.environ, 'ANTIGRAVITY_CONVERSATION_ID': sid})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))

c_out = start_claude('wf-claude-1')
ctx = c_out['hookSpecificOutput']['additionalContext']
sys_msg = c_out.get('systemMessage', '')
assert '[osk upstream workflows still present — .github/workflows/ci.yml]' in ctx, ctx
assert 'git rm .github/workflows/ci.yml`' in ctx and 'backup.yml' not in ctx and 'git rm -r' not in ctx, ctx
assert 'Upstream GitHub Actions' in sys_msg and 'git rm' not in sys_msg, sys_msg

a_out = start_agy('wf-agy-1')
assert 'systemMessage' not in a_out, a_out
a_msg = a_out['injectSteps'][0]['systemMessage']['systemMessage']
assert '[osk upstream workflows still present — .github/workflows/ci.yml]' in a_msg, a_msg
assert 'Relay once in English' in a_msg and 'git rm .github/workflows/ci.yml`' in a_msg and 'backup.yml' not in a_msg, a_msg

ci_yml.unlink()
(wf_dir / 'release.yml').write_text('name: release\nuses: ./.github/workflows/ci.yml\nfile: release.json\n', encoding='utf-8')
quiet_c = start_claude('wf-claude-2')
assert '[osk upstream workflows still present' not in quiet_c['hookSpecificOutput']['additionalContext'], quiet_c
assert 'Upstream GitHub Actions workflows' not in quiet_c.get('systemMessage', ''), quiet_c
''')

    def test_update_report_warns_when_canonical_workflows_remain(self):
        self.check_case(r'''
import hashlib
(root / '_governance').mkdir(exist_ok=True)
wf_dir = root / '.github' / 'workflows'
wf_dir.mkdir(parents=True)
ci_yml = wf_dir / 'ci.yml'
ci_yml.write_text('name: ci\nrun: python _governance/_engine/tests/test_regression.py\n', encoding='utf-8')
(wf_dir / 'backup.yml').write_text('name: my-backup\nrun: echo ok\n', encoding='utf-8')

bundle = root.parent / 'bundle-v628'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
(bundle / 'docs').mkdir()
man_bytes = b'MAP docs/ -> docs/\nSKEL 00_Scope/\n'
doc_bytes = b'# updated guide\n'
(bundle / '_governance/_engine/scripts/publish-manifest.txt').write_bytes(man_bytes)
(bundle / 'docs/GUIDE.md').write_bytes(doc_bytes)
att = {
    'version': 'v6.2.8',
    'at': '2026-12-11T00:00:00+09:00',
    'files': {
        '_governance/_engine/scripts/publish-manifest.txt': 'sha256:' + hashlib.sha256(man_bytes).hexdigest(),
        'docs/GUIDE.md': 'sha256:' + hashlib.sha256(doc_bytes).hexdigest(),
    },
}
(bundle / 'release.json').write_text(json.dumps(att), encoding='utf-8')

preview = update.run(VAULT, source='bundle', bundle=str(bundle), apply=False)
assert preview['canonical_workflows']['files'] == ['.github/workflows/ci.yml'], preview
assert 'git rm .github/workflows/ci.yml`' in preview['canonical_workflows']['fix'], preview
assert 'backup.yml' not in preview['canonical_workflows']['fix'] and 'git rm -r' not in preview['canonical_workflows']['fix']

ask = update.run(VAULT, source='bundle', bundle=str(bundle), apply=True)
assert ask.get('approval_required') is True, ask
assert ask['canonical_workflows']['files'] == ['.github/workflows/ci.yml'], ask
assert 'Upstream workflows (.github/workflows/ci.yml)' in ask['instruction'], ask['instruction']
assert 'git rm .github/workflows/ci.yml`' in ask['instruction'], ask['instruction']

applied = update.run(VAULT, source='bundle', bundle=str(bundle), apply=True)
assert applied.get('applied') is True, applied
assert applied['canonical_workflows']['files'] == ['.github/workflows/ci.yml'], applied
assert 'upstream workflows still present (.github/workflows/ci.yml)' in applied['note'], applied['note']
assert 'git rm .github/workflows/ci.yml`' in applied['note'], applied['note']

ci_yml.unlink()
clean = update.run(VAULT, source='bundle', bundle=str(bundle), apply=False)
assert 'canonical_workflows' not in clean, clean
''')


if __name__ == '__main__':
    unittest.main()
