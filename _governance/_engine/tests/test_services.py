"""services registers this vault's daily run and sync daemon with the OS service manager.

Each case runs in its own process because `VAULT.root` is fixed at import. The home folder is
temporary and the service manager's commands (`launchctl`, `systemctl`, PowerShell's task
cmdlets) are recorded fakes, so no case touches this device's scheduler. The one exception is
`test_real_task_scheduler`, which registers and removes a real Windows task and runs only when
`OSK_TEST_REAL_TASKS=1` (CI's Windows jobs).
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ENGINE = Path(__file__).resolve().parents[1]

PRELUDE = r'''
import json, os, plistlib, subprocess, sys
from pathlib import Path
from osk import core, services
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
engine = root / '_governance' / '_engine'
growth_py, daemon_py = engine / 'scripts' / 'growth_run.py', engine / 'sync_daemon.py'
calls = []
def run(argv):
    calls.append(argv)
    if argv[:2] == ['launchctl', 'print']:
        label = argv[2].rsplit('/', 1)[-1]
        if not (Path.home() / 'Library/LaunchAgents' / (label + '.plist')).exists():
            return subprocess.CompletedProcess(argv, 113, b'', b'No such service')
    return subprocess.CompletedProcess(argv, 0, b'', b'')
command_file = root / '.osk' / 'growth-command.json'
growth = services.job(VAULT, 'growth', command_files=[command_file], at='07:30')
sync = services.job(VAULT, 'sync')
home = Path.home()
'''


def _run(script: str, *, vault: str = 'vault') -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home = td / 'home'
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k != 'XDG_CONFIG_HOME'}
        env.update(OSK_VAULT_ROOT=str(td / vault), PYTHONPATH=str(ENGINE), PYTHONUTF8='1',
                   OSK_UPDATE_CHECK='0', HOME=str(home), USERPROFILE=str(home))
        (td / vault).mkdir()
        return subprocess.run([sys.executable, '-c', PRELUDE + script], env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=300)


class ServicesTests(unittest.TestCase):
    def check_case(self, body: str, **kw) -> None:
        result = _run(body, **kw)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_doctor_distinguishes_missing_sync_status_from_an_unused_daemon(self):
        self.check_case(r'''
from unittest import mock
from osk import daemon_control, doctor, sync_status
from osk.harness import base
assert doctor.engine_dir is base.engine_dir and doctor.venv_python is base.venv_python
mine = {'name': 'my-job', 'tokens': sync['args']}
other = {'name': 'osk-sync-daemon', 'tokens': ['/another-vault/_governance/_engine/sync_daemon.py']}
unrelated = {'name': 'my-job', 'tokens': growth['args']}
def daemon():
    return [it for it in doctor._engine(VAULT, {'runs': {}}) if it['check'] == 'Sync Daemon']
with mock.patch.object(services, 'backend') as manager, \
        mock.patch.object(daemon_control, 'daemon_pids') as pids, \
        mock.patch.object(doctor.update_check, 'report', return_value={}):
    entries = manager.return_value.entries
    entries.return_value, pids.return_value = [other, unrelated], []
    assert daemon() == []
    entries.return_value = [other, mine]
    item, = daemon()
    assert item['level'] == 'warn' and 'Service registration' in item['detail'] and 'Last sync unknown' in item['detail'], item
    pids.side_effect = subprocess.TimeoutExpired('ps', 1)
    item, = daemon()
    assert item['level'] == 'warn' and 'Process lookup failed' in item['detail'], item
    pids.side_effect, pids.return_value = None, [123]
    entries.side_effect = PermissionError('cannot list services')
    item, = daemon()
    assert item['level'] == 'warn' and 'Running process' in item['detail'] and 'Service lookup failed' in item['detail'], item
    manager.return_value = None
    item, = daemon()
    assert item['level'] == 'warn' and 'Running process' in item['detail'], item
    assert not list(root.iterdir()) and sync_status.last(root) is None
    # A status file suffices; neither OS probe should run on this path.
    pids.reset_mock()
    manager.reset_mock()
    sync_status.record(root, 'ok')
    try:
        item, = daemon()
        assert item['level'] == 'ok', item
        manager.assert_not_called()
        pids.assert_not_called()
    finally:
        sync_status.lock_path(root, sync_status.STATUS).unlink(missing_ok=True)
''')

    def test_disabled_registrations_keep_their_identity_and_active_entries_keep_their_shape(self):
        self.check_case(r'''
from osk import harness
def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
os.environ.update(CODEX_HOME=str(home / 'codex'), CLAUDE_CONFIG_DIR=str(home / 'claude'))
codex, claude = harness.get('codex'), harness.get('claude')
hook, config = codex.hook_files()
write(hook, {'hooks': {'Stop': [{'hooks': [{'command': 'stop'}]}]}})
write(config, '[features]\nhooks = false\n[mcp_servers.osk-system]\ncommand = "python"\nenabled = false\n')
servers, hooks, errors = codex.registrations()
assert not errors and servers[0]['disabled'] and hooks[0]['disabled'] and hooks[0]['file'] == hook
write(config, '[features]\nhooks = true\n[mcp_servers.osk-system]\ncommand = "python"\nenabled = true\n')
servers, hooks, errors = codex.registrations()
assert not errors and 'disabled' not in servers[0] and 'disabled' not in hooks[0]
write(claude.mcp_files()[0], {'mcpServers': {'osk-system': {'command': 'python', 'disabled': True}}})
data = {'disableAllHooks': True, 'hooks': {'Stop': [{'hooks': [{'command': 'one'}, {'command': 'two', 'disabled': True}]}]}}
write(claude.hook_files()[0], data)
servers, hooks, errors = claude.registrations()
assert not errors and servers[0]['disabled'] and [h['disabled'] for h in hooks] == [True, True]
write(claude.hook_files()[0], {**data, 'disableAllHooks': False})
_, hooks, _ = claude.registrations()
assert 'disabled' not in hooks[0] and hooks[1]['disabled'] and hooks[1]['index'] == 1
# Only Antigravity puts hooks under a named section. The same key means nothing to the others.
for name in ('off', {'x': 1}):
    for host in (claude, codex):
        write(host.hook_files()[0], {'off': {'enabled': False}, 'hooks': {'Stop': [
            {'_name': name, 'hooks': [{'command': 'stop'}]}]}})
        _, hooks, errors = host.registrations()
        assert not errors and 'disabled' not in hooks[0], (host.name, name, hooks)
agy = harness.get('antigravity')
write(agy.hook_files()[0], {'my-hook': {'enabled': False, agy.events['stop']: [{'command': 'stop'}]}})
assert agy.registrations()[1][0]['disabled']
kiro = harness.get('kiro')
write(kiro.hook_files()[0], {'hooks': [{'trigger': kiro.events['stop'], 'disabled': True,
                                       'action': {'type': 'command', 'command': 'stop'}}]})
assert kiro.registrations()[1][0]['disabled']
''')

    def test_launchd_collisions_never_remove_or_overwrite_either_file(self):
        self.check_case(r'''
m = services.Launchd(VAULT, run)
m.folder().mkdir(parents=True)
target = m.plist('sync')
own = plistlib.dumps(m.definition('sync', sync))
foreign = plistlib.dumps({'Label': m.ident('sync'), 'ProgramArguments': ['/other/program']})
target.write_bytes(own)
approved = services.plan(VAULT, m, 'sync', None, True)
for filename in ('a.plist', 'z.plist'):
    other = target.with_name(filename)
    other.write_bytes(foreign)
    assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'error'
    assert services.plan(VAULT, m, 'sync', None, True)['action'] == 'error'
    assert not services.apply(VAULT, m, 'sync', None, approved, True, 'test')['ok']
    assert target.read_bytes() == own and other.read_bytes() == foreign
    other.unlink()
target.unlink()
add = services.plan(VAULT, m, 'sync', sync, False)
for data in (plistlib.dumps({'Label': 'another.app'}), b'<?xml version="1.0"?><plist><dict>'):
    target.write_bytes(data)
    assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'error'
    assert not services.apply(VAULT, m, 'sync', sync, add, False, 'test')['ok']
    assert target.read_bytes() == data
    target.unlink()
assert calls == []
''')

    def test_launchd_does_not_claim_an_external_job_or_leave_a_failed_bootstrap_owned(self):
        self.check_case(r'''
def launch(argv):
    calls.append(argv[1])
    if argv[1] == 'print':
        if replace and len(calls) == 3:
            # At the second probe the bootstrap handle is closed even on Windows.
            # Swap in a different file with identical bytes before the ownership check.
            other = target.with_suffix('.other')
            other.write_bytes(target.read_bytes())
            replacement.append(other.stat())
            other.replace(target)
        return subprocess.CompletedProcess(argv, status, b'', b'')
    assert argv[1] == 'bootstrap'
    return subprocess.CompletedProcess(argv, 5, b'', b'bootstrap failed')
m = services.Launchd(VAULT, launch)
target = m.plist('sync')
replacement = []
for status, replace in [(0, False), (1, False), (113, False), (113, True)]:
    calls.clear()
    try:
        m.install('sync', sync, 'test')
    except OSError as exc:
        if status == 113:
            assert 'bootstrap failed' in str(exc), exc
    else:
        raise AssertionError('bootstrap was reported as successful')
    assert calls == (['print', 'bootstrap', 'print'] if status == 113 else ['print']), calls
    assert target.exists() == replace, (status, replace)
    if replace:
        assert os.path.samestat(target.stat(), replacement[0])
    else:
        assert services.plan(VAULT, m, 'sync', None, True)['action'] == 'absent'
''')

    def test_uncertain_bootstrap_keeps_the_registration_for_recovery(self):
        self.check_case(r'''
def launch(argv):
    calls.append(argv[1])
    if argv[1] == 'print':
        status = 113 if len(calls) == 1 else after
        return subprocess.CompletedProcess(argv, status, b'', b'')
    assert argv[1] == 'bootstrap'
    if timeout:
        raise subprocess.TimeoutExpired(argv, 120)
    return subprocess.CompletedProcess(argv, 5, b'', b'bootstrap failed')
m = services.Launchd(VAULT, launch)
file = m.plist('sync')
for timeout, after in [(True, 0), (False, 0), (False, 1)]:
    calls.clear()
    try:
        m.install('sync', sync, 'test')
    except (OSError, subprocess.TimeoutExpired):
        pass
    else:
        raise AssertionError('inconclusive bootstrap reported as success')
    assert file.is_file() and 'bootout' not in calls, (timeout, after, calls)
    assert services.plan(VAULT, m, 'sync', None, True)['action'] == 'remove'
    file.unlink()
''')

    def test_unrelated_truncated_plist_does_not_block_plans_or_diagnosis(self):
        self.check_case(r'''
from osk import daemon_control, doctor
from unittest import mock
m = services.Launchd(VAULT, run)
m.folder().mkdir(parents=True)
broken = m.folder() / 'broken.plist'
broken.write_bytes(b'<?xml version="1.0"?><plist><dict>')
for kind, job in [('growth', growth), ('sync', sync)]:
    plan = services.plan(VAULT, m, kind, job, False)
    assert plan['action'] == 'add' and 'invalid' in plan['notes'][0], plan
    assert services.plan(VAULT, m, kind, None, True)['action'] == 'absent'
m.plist('sync').write_bytes(plistlib.dumps(m.definition('sync', sync)))
with mock.patch.object(services, 'backend', return_value=m), mock.patch.object(daemon_control, 'daemon_pids', return_value=[]):
    item, = doctor._daemon_items(VAULT)
    assert 'Service registration' in item['detail'], item
assert broken.exists()
''')

    def test_launchd_only_removes_after_bootout_or_confirmed_absence(self):
        self.check_case(r'''
def launch(argv):
    status = 1 if argv[1] == 'bootout' else print_status
    return subprocess.CompletedProcess(argv, status, b'', b'Operation not permitted')
m = services.Launchd(VAULT, launch)
m.folder().mkdir(parents=True)
target = m.plist('sync')
original = plistlib.dumps(m.definition('sync', sync))
target.write_bytes(original)
plan = services.plan(VAULT, m, 'sync', None, True)
for print_status in (0, 1, 112):
    try:
        services.apply(VAULT, m, 'sync', None, plan, True, 'test')
    except OSError as error:
        assert 'Operation not permitted' in str(error), error
    else:
        raise AssertionError('bootout failure was reported as success')
    assert target.read_bytes() == original
print_status = 113
assert services.apply(VAULT, m, 'sync', None, plan, True, 'test')['ok']
assert not target.exists()
# Another app replaces the file while launchctl is busy.
target.write_bytes(original)
def swap(argv):
    target.write_bytes(b'changed')
    return run(argv)
m = services.Launchd(VAULT, swap)
try:
    services.apply(VAULT, m, 'sync', None, plan, True, 'test')
except OSError:
    assert target.read_bytes() == b'changed'
else:
    raise AssertionError('removed a different file after bootout')
''')

    @unittest.skipUnless(os.name == 'posix', 'launchd uses POSIX executable paths')
    def test_schedule_checks_the_launchd_path_and_preserves_existing_command(self):
        self.check_case(r'''
from osk import setup
m = services.Launchd(VAULT, run)
executable = home / '.local' / 'bin' / 'test-osk-worker'
executable.parent.mkdir(parents=True)
executable.write_text('#!/bin/sh\nexit 0\n')
executable.chmod(0o700)
os.environ['PATH'] = str(executable.parent) + ':' + services.LAUNCHD_PATH
command_file.parent.mkdir(parents=True)
command_file.write_text(json.dumps([executable.name]))
plan = setup._schedule(VAULT, m, None, '07:30', False)
assert 'absolute' in plan['error'] and 'launchd' in plan['error'], plan
assert json.loads(command_file.read_text()) == [executable.name]
for command in (str(executable), 'sh'):
    command_file.write_text(json.dumps([command]))
    plan = setup._schedule(VAULT, m, None, '07:30', False)
    assert plan['task']['action'] == 'add', plan
assert not calls
''')

    def test_daemon_argv_and_pid_reuse(self):
        self.check_case(r'''
from unittest import mock
import psutil
from osk import daemon_control as dc
engine.mkdir(parents=True)
daemon_py.touch()
for exe in ('python3.12', 'pythonw.exe', 'python.exe'):
    assert dc._daemon_argv(VAULT, exe, [exe, '-u', str(daemon_py), '--interval', '60'])
for flags in (['-Xutf8'], ['-Wignore', '-IB'], ['-B', '-X', 'utf8', '-W', 'default'],
              ['-bqPXutf8'], ['--check-hash-based-pycs', 'default', '--']):
    assert dc._daemon_argv(VAULT, 'python', ['python', *flags, str(daemon_py)]), flags
for argv in (['tail', '-f', str(daemon_py)], ['python', '-c', 'pass', str(daemon_py)],
             ['python', '-Xutf8', '-Bc', 'pass', str(daemon_py)], ['python', '-mmain', str(daemon_py)],
             ['python', '-m', 'other', str(daemon_py)], ['python', 'reader.py', str(daemon_py)]):
    assert not dc._daemon_argv(VAULT, argv[0], argv)
with mock.patch.object(psutil, 'Process') as process, mock.patch.object(dc.subprocess, 'run') as taskkill:
    proc = process.return_value
    proc.exe.return_value = sys.executable
    proc.cmdline.return_value = [sys.executable, str(daemon_py)]
    proc.create_time.return_value = 200.
    assert dc.kill_processes({123: 100.}, VAULT) == []
    proc.cmdline.return_value = [sys.executable, 'other.py', str(daemon_py)]
    assert dc.kill_processes({123: 200.}, VAULT) == []
    proc.kill.assert_not_called()
    taskkill.assert_not_called()
    proc.cmdline.return_value = [sys.executable, str(daemon_py)]
    proc.environ.return_value = {}
    with mock.patch.object(dc, 'os') as win:
        win.name = 'nt'
        taskkill.return_value.returncode = 0
        assert dc.kill_processes({123: 200.}, VAULT) == [123]
        assert taskkill.call_args.args[0] == ['taskkill', '/PID', '123', '/T', '/F']
        taskkill.return_value.returncode = 1
        try:
            dc.kill_processes({123: 200.}, VAULT)
        except OSError:
            pass
        else:
            raise AssertionError('taskkill failure was reported as success')
''')

    def test_real_daemon_detection_ignores_readers_and_locale(self):
        self.check_case(r'''
from osk import daemon_control as dc
from unittest import mock
import unicodedata
engine.mkdir(parents=True)
daemon_py.write_text("import time\nprint('ready', flush=True)\ntime.sleep(60)\n")
reader = root / 'reader.py'
reader.write_text(daemon_py.read_text())
python = Path(sys._base_executable)
if os.name != 'nt':
    python = root / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
children = []
try:
    for args, cwd, folder in (([str(daemon_py)], root, '.'), ([str(reader), str(daemon_py)], root, root),
                              ([str(daemon_py)], home, '.'), ([str(daemon_py)], root, home)):
        p = subprocess.Popen([str(python), *args], stdout=subprocess.PIPE, cwd=cwd,
                             env=dict(os.environ, OSK_VAULT_ROOT=str(folder)))
        children.append(p)
        assert p.stdout.readline().strip() == b'ready'
    for alias in (root, root.with_name(root.name.upper()), root.with_name(unicodedata.normalize('NFD', root.name))):
        if alias.exists() and alias.samefile(root):
            with mock.patch.dict(os.environ, LC_ALL='C', LANG='C'):
                assert dc.daemon_pids(Vault.open(alias), checked=True) == [children[0].pid]
finally:
    for p in children:
        if p.poll() is None:
            p.terminate()
        p.wait(timeout=15)
''', vault='Mac 백업')

    def test_launchd_latest_local_slot_excludes_the_time_before_registration(self):
        self.check_case(r'''
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
m = services.Launchd(VAULT, run)
slot = datetime(2026, 3, 8, 7, 30, tzinfo=ZoneInfo('America/New_York'))
yesterday = slot - timedelta(days=1)
assert slot.timestamp() - yesterday.timestamp() == 23 * 3600
assert m.last_due('07:30', slot - timedelta(seconds=1)) == yesterday.timestamp()
assert m.last_due('07:30', slot) == slot.timestamp()
file = m.plist('growth')
file.parent.mkdir(parents=True)
file.touch()
os.utime(file, (slot.timestamp() + 1,) * 2)
assert m.last_due('07:30', slot + timedelta(hours=2)) is None
assert m.last_due('07:30', slot + timedelta(days=1)) == (slot + timedelta(days=1)).timestamp()
''')

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS LaunchAgent path aliases')
    def test_launchd_recognizes_vault_aliases_but_not_a_shared_engine(self):
        self.check_case(r'''
import unicodedata
m = services.Launchd(VAULT, run)
other = Vault.open(root.with_name('other'))
for kind in services.KINDS:
    # Two distinct vaults can share the engine files. Only the root identifies the job.
    target = services.script(VAULT, kind)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch()
    shared = services.script(other, kind)
    shared.parent.mkdir(parents=True, exist_ok=True)
    shared.hardlink_to(target)
    other_manager = services.Launchd(other, run)
    other_manager.install(kind, services.job(other, kind, at='07:30'), 'start')
    job = services.job(VAULT, kind, at='07:30')
    m.install(kind, job, 'start')
    for name in (unicodedata.normalize('NFD', root.name), root.name.upper()):
        path = root.with_name(name)
        path.mkdir(exist_ok=True)
        alias = Vault.open(path)
        manager = services.Launchd(alias, run)
        remove = services.plan(alias, manager, kind, None, True)
        if not path.samefile(root):
            assert remove['action'] == 'absent', remove
            continue
        assert remove.get('remove') == [m.ident(kind)], remove
        alias_job = services.job(alias, kind, at='07:30')
        plan = services.plan(alias, manager, kind, alias_job, False)
        assert plan['action'] == 'replace' and plan['remove'] == remove['remove'], plan
        assert services.apply(alias, manager, kind, alias_job, plan, False, 'alias')['ok']
        assert services.plan(alias, manager, kind, alias_job, False)['action'] == 'keep'
        assert services.plan(VAULT, m, kind, None, True)['remove'] == [manager.ident(kind)]
        manager.plist(kind).unlink()
        m.install(kind, job, 'reset')
    assert other_manager.plist(kind).is_file()
''', vault='Mac 한글')

    def test_launchd_agents_are_this_vaults_and_replace_the_example(self):
        self.check_case(r'''
m = services.Launchd(VAULT, run)
agents = home / 'Library' / 'LaunchAgents'
# The example from `scripts/launchd/`, filled in for this vault: this vault's daemon, another label.
agents.mkdir(parents=True)
(agents / 'com.example.ltm-vault-daemon.plist').write_bytes(plistlib.dumps(
    {'Label': 'com.example.ltm-vault-daemon', 'ProgramArguments': ['/usr/bin/python3', str(daemon_py)]}))
# Another vault's agent and an unrelated agent stay untouched.
(agents / 'com.other.plist').write_bytes(plistlib.dumps(
    {'Label': 'com.other', 'ProgramArguments': ['/x/other-vault/_governance/_engine/sync_daemon.py']}))
p = services.plan(VAULT, m, 'sync', sync, False)
assert (p['action'], p['remove']) == ('replace', ['com.example.ltm-vault-daemon']), p
result = services.apply(VAULT, m, 'sync', sync, p, False, '20260927-090000')
assert result['ok'] and result['done'] == ['com.example.ltm-vault-daemon', m.ident('sync')], result
assert not (agents / 'com.example.ltm-vault-daemon.plist').exists()
assert Path(result['backups'][0]).parent == home / '.osk-system' / 'backups', result
assert plistlib.loads(Path(result['backups'][0]).read_bytes())['Label'] == 'com.example.ltm-vault-daemon'
data = plistlib.loads((agents / f"{m.ident('sync')}.plist").read_bytes())
assert data['ProgramArguments'] == [sync['python'], str(daemon_py)], data
assert data['KeepAlive'] is True and data['EnvironmentVariables']['SYNC_ENABLED'] == '1', data
assert data['EnvironmentVariables']['OSK_VAULT_ROOT'] == str(root), data
assert ['launchctl', 'bootstrap'] == calls[-1][:2] and calls[-1][-1] == str(agents / f"{m.ident('sync')}.plist"), calls
assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'keep'
assert (agents / 'com.other.plist').is_file()
# The daily run fires at the chosen minute.
p = services.plan(VAULT, m, 'growth', growth, False)
assert p['action'] == 'add' and '--due 07:30' in p['command'], p
services.apply(VAULT, m, 'growth', growth, p, False, '20260927-090001')
data = plistlib.loads((agents / f"{m.ident('growth')}.plist").read_bytes())
assert data['StartCalendarInterval'] == {'Hour': 7, 'Minute': 30} and 'KeepAlive' not in data, data
assert data['ProgramArguments'][1:4] == [str(growth_py), '--command-file', str(command_file)], data
assert data['RunAtLoad'] and data['ProgramArguments'][4:] == ['--daily', '--due', '07:30'], data
assert '--due' not in growth['args'] and '--due' not in m.definition('sync', sync)['ProgramArguments']
assert services.plan(VAULT, m, 'growth', growth, False)['action'] == 'keep'
# An earlier calendar-only registration must be replaced even if the time stays the same.
del data['RunAtLoad'], data['ProgramArguments'][-2:]
m.plist('growth').write_bytes(plistlib.dumps(data))
assert services.plan(VAULT, m, 'growth', growth, False)['action'] == 'replace'
m.plist('growth').write_bytes(plistlib.dumps(m.definition('growth', growth)))
# A changed minute is a replacement; uninstalling removes both and backs them up.
later = services.job(VAULT, 'growth', command_files=[command_file], at='08:00')
assert services.plan(VAULT, m, 'growth', later, False)['action'] == 'replace'
for kind in ('growth', 'sync'):
    p = services.plan(VAULT, m, kind, None, True)
    assert p['action'] == 'remove', p
    assert services.apply(VAULT, m, kind, None, p, True, '20260927-090002')['ok']
assert sorted(f.name for f in agents.iterdir()) == ['com.other.plist']
assert services.plan(VAULT, m, 'growth', None, True)['action'] == 'absent'
''')

    def test_systemd_units_quote_paths_and_pair_the_timer(self):
        self.check_case(r'''
m = services.Systemd(VAULT, run)
units = home / '.config' / 'systemd' / 'user'
units.mkdir(parents=True)
# The example service from `scripts/systemd/`, filled in for this vault.
(units / 'ltm-vault-daemon.service').write_text(
    f'[Service]\nExecStart=/usr/bin/python3 "{daemon_py}"\n', encoding='utf-8')
p = services.plan(VAULT, m, 'sync', sync, False)
assert (p['action'], p['remove']) == ('replace', ['ltm-vault-daemon']), p
assert services.apply(VAULT, m, 'sync', sync, p, False, '20260927-090000')['ok']
assert ['systemctl', '--user', 'disable', '--now', 'ltm-vault-daemon.service'] in calls, calls
assert calls[-1] == ['systemctl', '--user', 'enable', '--now', f"{m.ident('sync')}.service"], calls
text = (units / f"{m.ident('sync')}.service").read_text(encoding='utf-8')
assert 'Environment=SYNC_ENABLED=1' in text and 'Restart=always' in text, text
# The vault path has a space and a percent sign: ExecStart round-trips to the same files.
entry = next(e for e in m.entries() if e['id'] == m.ident('sync'))
assert services.owns(VAULT, 'sync', entry['name'], entry['tokens']), entry
assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'keep'
calls.clear()
p = services.plan(VAULT, m, 'growth', growth, False)
services.apply(VAULT, m, 'growth', growth, p, False, '20260927-090001')
timer = (units / f"{m.ident('growth')}.timer").read_text(encoding='utf-8')
assert 'OnCalendar=*-*-* 07:30:00' in timer and 'Persistent=true' in timer, timer
assert f"Unit={m.ident('growth')}.service" in timer, timer
assert calls[-1] == ['systemctl', '--user', 'enable', '--now', f"{m.ident('growth')}.timer"], calls
p = services.plan(VAULT, m, 'growth', None, True)
result = services.apply(VAULT, m, 'growth', None, p, True, '20260927-090002')
assert len(result['backups']) == 2 and not (units / f"{m.ident('growth')}.timer").exists(), result
assert any('OnCalendar' in Path(b).read_text(encoding='utf-8') for b in result['backups']), result
assert calls[-2][:4] == ['systemctl', '--user', 'disable', '--now'] and calls[-2][4].endswith('.timer'), calls
''', vault='va ult %1')

    def test_task_scheduler_keeps_its_own_task_and_retires_the_manual_ones(self):
        self.check_case(r'''
class Tasks(services.TaskScheduler):
    """The four PowerShell calls, answered as Get-ScheduledTask would after registration."""
    store = {}
    def _list(self):
        return list(self.store.values())
    def _register(self, spec):
        start = f"2026-09-27T{spec['at']}:00" if spec['at'] else ''
        self.store['\\' + spec['name']] = {
            'path': '\\', 'name': spec['name'],
            'actions': [{'execute': spec['execute'], 'arguments': spec['arguments'], 'workdir': spec['workdir']}],
            'triggers': [{'kind': 'MSFT_TaskDailyTrigger' if spec['at'] else 'MSFT_TaskLogonTrigger', 'start': start}],
            # Get-ScheduledTask reads the limit back normalized: 120 minutes is PT2H, not PT120M.
            'battery': False, 'limit': {120: 'PT2H', 0: 'PT0S'}[spec['minutes']],
            'priority': spec['priority']}
    def _export(self, path, name):
        return '<Task/>'
    def _unregister(self, path, name):
        del self.store[path + name]
m = Tasks(VAULT, run)
vault = str(root)
# What the manual guides produced on this user's device: a wrapper under .osk and a cmd.exe daemon.
m.store['\\osk-domain-growth'] = {'path': '\\', 'name': 'osk-domain-growth', 'battery': True, 'limit': 'PT15M',
    'actions': [{'execute': 'powershell.exe', 'workdir': '',
                 'arguments': f'-NoProfile -File "{vault}\\.osk\\run-growth-scheduled.ps1"'}],
    'triggers': [{'kind': 'MSFT_TaskDailyTrigger', 'start': '2026-09-14T09:00:00+09:00'}]}
m.store['\\osk-sync-daemon'] = {'path': '\\', 'name': 'osk-sync-daemon', 'battery': True, 'limit': 'PT72H',
    'actions': [{'execute': 'cmd.exe', 'workdir': '',
                 'arguments': f'/c set "SYNC_ENABLED=1" && "{vault}\\.venv\\Scripts\\pythonw.exe" "{daemon_py}" --interval 900'}],
    'triggers': [{'kind': 'MSFT_TaskLogonTrigger', 'start': ''}]}
# A task that only opens the vault in an editor is reported, not touched.
m.store['\\open-notes'] = {'path': '\\', 'name': 'open-notes', 'battery': True, 'limit': 'PT1H',
    'actions': [{'execute': 'notepad.exe', 'arguments': f'"{vault}\\README.md"', 'workdir': ''}], 'triggers': []}
p = services.plan(VAULT, m, 'growth', growth, False)
assert (p['action'], p['remove']) == ('replace', ['\\osk-domain-growth']), p
assert any('open-notes' in n for n in p['notes']), p
result = services.apply(VAULT, m, 'growth', growth, p, False, '20260927-090000')
assert result['ok'] and Path(result['backups'][0]).name == 'osk-domain-growth.osk-backup-20260927-090000.xml', result
assert Path(result['backups'][0]).read_text(encoding='utf-8') == '<Task/>'
task = m.store['\\' + m.ident('growth')]
assert task['actions'][0]['execute'] == growth['python'], task
assert subprocess.list2cmdline(growth['args']) == task['actions'][0]['arguments'], task
# The task starts python itself with the day's batches, so its time limit — the engine's 1.5-hour
# budget plus 30 minutes — stops the runner. The wrapper's Start-Process python outlived its 15 minutes.
assert growth['args'][-1] == '--daily' and task['limit'] == 'PT2H', task
assert services.plan(VAULT, m, 'growth', growth, False)['action'] == 'keep'
# The Claude worker that runs on a day Codex is exhausted is a second command file: a new registration.
both = services.job(VAULT, 'growth', command_files=[command_file, root / '.osk' / 'growth-command-claude.json'], at='07:30')
assert both['args'][1:6] == ['--command-file', str(command_file), '--command-file',
                             str(root / '.osk' / 'growth-command-claude.json'), '--daily'], both
assert services.plan(VAULT, m, 'growth', both, False)['action'] == 'replace'
p = services.plan(VAULT, m, 'sync', sync, False)
assert (p['action'], p['remove']) == ('replace', ['\\osk-sync-daemon']), p
services.apply(VAULT, m, 'sync', sync, p, False, '20260927-090001')
action = m.store['\\' + m.ident('sync')]['actions'][0]
assert action['execute'] == 'cmd.exe', action
assert action['arguments'] == f'/c set SYNC_ENABLED=1&& start "" "{sync["python"]}" "{daemon_py}"', action
# `osk.update` finds the task that starts this daemon by the daemon path in its action.
assert str(daemon_py).lower().replace('/', '\\') in (action['execute'] + ' ' + action['arguments']).lower().replace('/', '\\')
assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'keep'
# A task switched off in Task Scheduler is registered again: the user chose the feature.
m.store['\\' + m.ident('sync')]['enabled'] = False
assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'replace'
m.store['\\' + m.ident('sync')]['enabled'] = True
# A task at Task Scheduler's default priority 7 (BELOW_NORMAL) starves under a full CPU while it
# holds the mutation lock: it is registered again at the normal priority.
assert m.store['\\' + m.ident('sync')]['priority'] == services.TASK_PRIORITY == 5
m.store['\\' + m.ident('sync')]['priority'] = 7
assert services.plan(VAULT, m, 'sync', sync, False)['action'] == 'replace'
m.store['\\' + m.ident('sync')]['priority'] = 5
# A registration that appears after the confirmation is not overwritten.
p = services.plan(VAULT, m, 'growth', None, True)
m.store['\\osk-domain-growth'] = dict(m.store['\\' + m.ident('growth')], name='osk-domain-growth')
result = services.apply(VAULT, m, 'growth', None, p, True, '20260927-090002')
assert not result['ok'] and 'changed after confirmation' in result['error'], result
assert '\\' + m.ident('growth') in m.store
''')

    def test_a_failed_activation_is_retried_not_kept(self):
        self.check_case(r'''
# The service manager, with state. Like systemctl, `enable --now` links the unit before it starts
# it, so a failed start leaves the unit enabled but not running.
enabled, running, failing = set(), set(), {'enable', 'bootstrap'}
def manager(argv):
    calls.append(argv)
    verb = argv[2] if argv[0] == 'systemctl' else argv[1]
    units = [a for a in argv[3:] if a != '--now']
    if verb == 'enable':
        enabled.update(units)
        if 'enable' in failing:
            failing.discard('enable')
            return subprocess.CompletedProcess(argv, 1, b'', b'Job for the unit failed to start')
        running.update(units)
    elif verb == 'disable':
        enabled.difference_update(units)
        running.difference_update(units)
    elif verb == 'bootstrap':
        if 'bootstrap' in failing:
            failing.discard('bootstrap')
            return subprocess.CompletedProcess(argv, 1, b'', b'Bootstrap failed')
        running.add(plistlib.loads(Path(argv[3]).read_bytes())['Label'])
    elif verb == 'bootout':
        running.discard(argv[2].rsplit('/', 1)[-1])
    elif verb == 'is-enabled':
        return subprocess.CompletedProcess(argv, 0 if argv[-1] in enabled else 1, b'', b'')
    elif verb in ('is-active', 'print'):
        missing = 113 if verb == 'print' else 1
        return subprocess.CompletedProcess(argv, 0 if argv[-1].rsplit('/', 1)[-1] in running else missing, b'', b'')
    return subprocess.CompletedProcess(argv, 0, b'', b'')
for m, kind in ((services.Systemd(VAULT, manager), 'growth'), (services.Launchd(VAULT, manager), 'sync')):
    job = growth if kind == 'growth' else sync
    p = services.plan(VAULT, m, kind, job, False)
    try:
        services.apply(VAULT, m, kind, job, p, False, '20260927-090000')
        raise AssertionError('the failed activation was reported as done')
    except OSError:
        pass
    if kind == 'growth':      # the timer is linked though its start failed
        assert m._ok(['systemctl', '--user', 'is-enabled', m.ident(kind) + '.timer'])
    # systemd leaves its unit enabled. A failed bootstrap cleans up only the new plist.
    p = services.plan(VAULT, m, kind, job, False)
    if kind == 'growth':
        assert any(e['name'] == m.ident(kind) for e in m.entries())
        assert (p['action'], p['remove']) == ('replace', [m.ident(kind)]), p
    else:
        assert 'bootstrap' not in failing and not m.plist(kind).exists()
        assert p['action'] == 'add' and 'remove' not in p, p
    assert services.apply(VAULT, m, kind, job, p, False, '20260927-090001')['ok']
    assert services.plan(VAULT, m, kind, job, False)['action'] == 'keep'
# Without a service manager nothing can be registered, and nothing needs removing.
assert services.plan(VAULT, None, 'sync', None, True)['action'] == 'absent'
assert services.plan(VAULT, None, 'sync', sync, False)['action'] == 'error'
''')

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('OSK_TEST_REAL_TASKS') == '1',
                         'registers a real Windows task; CI Windows jobs set OSK_TEST_REAL_TASKS=1')
    def test_real_task_scheduler(self):
        self.check_case(r'''
m = services.TaskScheduler(VAULT)
p = services.plan(VAULT, m, 'growth', growth, False)
assert p['action'] == 'add', p
try:
    assert services.apply(VAULT, m, 'growth', growth, p, False, '20260927-090000')['ok']
    assert services.plan(VAULT, m, 'growth', growth, False)['action'] == 'keep', m.entries()
finally:
    p = services.plan(VAULT, m, 'growth', None, True)
    result = services.apply(VAULT, m, 'growth', None, p, True, '20260927-090001')
assert result['ok'] and Path(result['backups'][0]).read_text(encoding='utf-8').lstrip().startswith('<'), result
assert services.plan(VAULT, m, 'growth', None, True)['action'] == 'absent'
''')


if __name__ == '__main__':
    unittest.main()
