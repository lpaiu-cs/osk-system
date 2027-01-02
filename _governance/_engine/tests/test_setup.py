"""setup connects this vault to the hosts on this device: only osk entries, backed up, idempotent.

Each case runs in its own process because `VAULT.root` is fixed at import. Every host
home (`HOME`/`USERPROFILE`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`) is a temporary folder, and
fake `claude`/`codex` CLIs come first on `PATH`: they log their arguments and write the
MCP entry the real CLI would write, so no case touches the developer's configuration.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv

ENGINE = Path(__file__).resolve().parents[1]

FAKE_CLI = r'''
import json, os, re, sys
from pathlib import Path
name, args = sys.argv[1], sys.argv[2:]
with open(os.environ['OSK_TEST_LOG'], 'a', encoding='utf-8') as f:
    f.write(json.dumps([name, *args]) + '\n')
if [name, *args] == ['claude', 'auth', 'status']:
    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'pro',
                      'email': 'do-not-print'}))
    sys.exit(0)
if [name, *args] == ['codex', 'login', 'status']:
    print('Logged in using ChatGPT', file=sys.stderr)
    sys.exit(0)
if name == 'claude':
    path = Path(os.environ['CLAUDE_CONFIG_DIR']) / '.claude.json'
    data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    servers = data.setdefault('mcpServers', {})
    if args[:2] == ['mcp', 'add']:
        cut = args.index('--')
        servers[args[cut - 1]] = {'type': 'stdio', 'command': args[cut + 1], 'args': args[cut + 2:]}
    elif args[:2] == ['mcp', 'remove']:
        servers.pop(args[-1], None)
    path.write_text(json.dumps(data), encoding='utf-8')
elif name == 'codex':
    path = Path(os.environ['CODEX_HOME']) / 'config.toml'
    text = path.read_text(encoding='utf-8') if path.is_file() else ''
    if args[:2] in (['mcp', 'add'], ['mcp', 'remove']):
        key = args[args.index('--') - 1] if '--' in args else args[-1]
        text = re.sub(r'\[mcp_servers\.' + re.escape(key) + r'\]\n(?:[^\[\n].*\n)*', '', text)
        if args[1] == 'add':
            cut = args.index('--')
            text += (f'[mcp_servers.{key}]\ncommand = {json.dumps(args[cut + 1])}\n'
                     f'args = {json.dumps(args[cut + 2:])}\n')
    path.write_text(text, encoding='utf-8')
'''

SETUP = r'''
import json, os, subprocess, sys, time
from pathlib import Path
from unittest import mock
from osk import core, harness, services, update, validate, daemon_control, update_plan, update_source, update_state, update_txn
from osk.vault import Vault
VAULT = Vault.open()
from osk import setup as S
from osk.harness import base, runs
root = VAULT.root
validate.make_mini_vault(VAULT, root)
subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True, capture_output=True)
home = Path.home()
harness.codex._MAC_CODEX = home / 'ChatGPT.app' / 'codex'
claude_home = Path(os.environ['CLAUDE_CONFIG_DIR'])
codex_home = Path(os.environ['CODEX_HOME'])
for folder in (claude_home, codex_home):
    folder.mkdir(parents=True, exist_ok=True)
bin_dir = Path(os.environ['OSK_TEST_BIN'])
log = Path(os.environ['OSK_TEST_LOG'])
py = sys.executable
engine = root / '_governance' / '_engine'
hooks_dir = engine / 'scripts' / 'hooks'
server = engine / 'mcp_server.py'
vpy = root / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
def fake_clis(names=('claude', 'codex')):
    for name in names:
        if os.name == 'nt':
            # What npm installs: a `.cmd`, and a `.ps1` that PowerShell prefers, handing `$args` on
            # the way npm's cmd-shim does.
            (bin_dir / f'{name}.cmd').write_text(f'@"{py}" "{bin_dir / "fake_cli.py"}" {name} %*\r\n',
                                                 encoding='utf-8')
            (bin_dir / f'{name}.ps1').write_text(f'& "{py}" "{bin_dir / "fake_cli.py"}" {name} $args\n',
                                                 encoding='utf-8')
        else:
            path = bin_dir / name
            path.write_text(f'#!/bin/sh\nexec "{py}" "{bin_dir / "fake_cli.py"}" {name} "$@"\n',
                            encoding='utf-8')
            path.chmod(0o755)
def native_codex():
    # Keep the PATH shim for MCP setup. Daily workers need the native CLI for hook arguments.
    if os.name == 'nt':
        folder = Path(os.environ['LOCALAPPDATA']) / 'OpenAI/Codex/bin/test'
        folder.mkdir(parents=True)
        (folder/'codex.exe').touch()
def calls():
    return [json.loads(l) for l in log.read_text(encoding='utf-8').splitlines()] if log.is_file() else []
def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))
def osk_entries(data, event):
    script = hooks_dir / base.SCRIPTS[event]
    return [h for g in data.get('hooks', {}).get(harness.get('claude').events[event], [])
            for h in g.get('hooks', []) if base.mentions(base.command_tokens(h), script)]
def baseline(version='v4.0.0'):
    core.ledger_append(update_state.journal_path(VAULT), {'kind': 'done', 'version': version,
                                               'attest': 'sha256:' + '0' * 64})
'''


FIRST_PROJECT = r'''
home = home.resolve()  # macOS /var and Windows short paths may alias the test directory.
helper = Path(S.__file__).resolve().parents[1] / 'scripts' / 'first_project.py'
global_config = home / '.gitconfig'
for key in list(os.environ):
    if key.upper().startswith('GIT_'):
        del os.environ[key]
os.environ.update(GIT_CONFIG_GLOBAL=str(global_config), GIT_CONFIG_NOSYSTEM='1')

def first(*args, success=True, **env):
    # No site packages, no vault .venv and no initial commit.
    r = subprocess.run([py, '-I', '-S', '-B', str(helper), *map(str, args)], cwd=home,
                       env={**os.environ, **env}, capture_output=True, encoding='utf-8')
    assert r.returncode == (0 if success else 1), (r.stdout, r.stderr)
    answer = json.loads(r.stdout)
    assert answer['ok'] == success, answer
    return answer

def git(folder, *args):
    return subprocess.run(['git', *args], cwd=folder, capture_output=True, encoding='utf-8',
                          check=True).stdout.strip()
'''


# The OS service manager, in memory: the same answers `osk.services` gets from a real one.
FAKE_SERVICES = r'''
class Fake(services.Backend):
    name = 'fake'
    rows = {}
    def ident(self, kind):
        return f'osk-{kind}-{services.tag(VAULT)}'
    def entries(self):
        return [dict(r) for r in self.rows.values()]
    def definition(self, kind, job):
        return {'argv': [job['python'], *job['args']], 'at': job['at']}
    def install(self, kind, job, stamp):
        i = self.ident(kind)
        self.rows[i] = {'id': i, 'name': i, 'tokens': [job['python'], *job['args']],
                        'definition': self.definition(kind, job)}
        return {'id': i, 'installed': True}
    def remove(self, entry, stamp):
        del self.rows[entry['id']]
        return {'id': entry['id'], 'removed': True, 'backup': str(home / 'backup')}
mock.patch.object(S.services, 'backend', lambda vault, run=None: Fake(vault)).start()
mock.patch.object(S, '_stop_daemon', return_value=[]).start()
'''


def _case_path(bin_dir: Path) -> str:
    """The case's PATH: fake CLIs first, and without the developer's Kiro and OpenCode — either one
    on PATH alone makes its app a host, so leaving it would make results depend on the device."""
    kept = [p for p in os.environ.get('PATH', '').split(os.pathsep)
            if p and not any(shutil.which(cli, path=p) for cli in ('kiro', 'opencode'))]
    return os.pathsep.join([str(bin_dir), *kept])


def _run(script: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        home, bin_dir = td / 'home', td / 'bin'
        home.mkdir()
        bin_dir.mkdir()
        (bin_dir / 'fake_cli.py').write_text(FAKE_CLI, encoding='utf-8')
        env = {k: v for k, v in os.environ.items()
               if k not in ('CODEX_THREAD_ID', 'CODEX_VERSION', 'OSK_HARNESS', 'OSK_GROWTH_WORKER',
                            'KIRO_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                            'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'OPENCODE_DB')}
        env.update(OSK_VAULT_ROOT=str(td / 'vault'), PYTHONPATH=str(ENGINE), PYTHONUTF8='1',
                   OSK_UPDATE_CHECK='0', HOME=str(home), USERPROFILE=str(home),
                   APPDATA=str(home / 'AppData' / 'Roaming'), LOCALAPPDATA=str(home / 'AppData' / 'Local'),
                   CLAUDE_CONFIG_DIR=str(home / '.claude'), CODEX_HOME=str(home / '.codex'),
                   OSK_TEST_BIN=str(bin_dir), OSK_TEST_LOG=str(td / 'cli.log'),
                   PATH=_case_path(bin_dir))
        return subprocess.run([sys.executable, '-c', script], env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=300)


class SetupTests(unittest.TestCase):
    def check_case(self, body: str) -> None:
        result = _run(SETUP + body)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS directory spellings')
    def test_alias_keeps_hook_trust_and_mcp_options(self):
        self.check_case(r'''
fake_clis()
baseline()
alias = Vault.open(root.with_name(root.name.upper()))
if not alias.root.exists() or not alias.root.samefile(root):
    sys.exit(0)  # A case-sensitive volume.
hosts = ['codex', 'claude']
assert S.run(VAULT, apply=True, only=hosts, fork=False)[1] == 0
config = codex_home / 'config.toml'
config.write_text(config.read_text() + 'disabled_tools = ["update_node"]\n')
claude = claude_home / '.claude.json'
data = read(claude)
data['mcpServers']['osk-system']['env'] = {'EXAMPLE': 'keep'}
claude.write_text(json.dumps(data))
files = [config, claude, *(harness.get(h).hook_files()[0] for h in hosts)]
before = [p.read_bytes() for p in files]
for remove, expected in [(False, 'keep'), (True, 'remove')]:
    for item in S.plan(alias, only=hosts, uninstall=remove, fork=False)['hosts']:
        assert item['mcp']['action'] == expected, item
        assert set(item['hooks']['events'].values()) == {expected}, item
assert S.run(alias, apply=True, only=hosts, fork=False)[1] == 0
assert [p.read_bytes() for p in files] == before
for h in hosts:
    app = harness.get(h)
    assert not S._missing_hooks(alias, app, app.hook_files()[0])['changed']
    assert not S._hooks(alias, app, False)['changed']
# An old registration without --harness still needs a manual edit under either spelling.
config.write_text(config.read_text().replace(', "--harness", "codex"', ''))
assert 'manual_edit' in S._mcp(alias, harness.get('codex'), False)
''')

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS directory spellings')
    def test_registered_paths_with_parent_components_respect_vault_ownership(self):
        self.check_case(r'''
(engine / 'scripts').mkdir(parents=True, exist_ok=True)
server.touch()
ordinary = engine / 'scripts' / '..' / server.name
assert base.mentions([str(ordinary)], server)
assert base.before(['python', str(ordinary)], server) == ['python']
# A symlink followed by .. can land in another vault even if both servers
# happen to use the same file.
other = root.parent / 'other' / '_governance' / '_engine'
(other / 'scripts').mkdir(parents=True)
os.link(server, other / server.name)
link = engine / 'via-other'
link.symlink_to(other / 'scripts', target_is_directory=True)
foreign = link / '..' / server.name
assert foreign.samefile(server)
assert not base.mentions([str(foreign)], server)
''')

    @unittest.skipUnless(os.name == 'posix', 'literal backslashes in filenames')
    def test_different_vaults_keep_separate_registrations(self):
        self.check_case(r'''
left, right = root / 'part' / 'vault', root / r'part\vault'
left.mkdir(parents=True)
right.mkdir()
a, b = Vault.open(left), Vault.open(right)
assert not left.samefile(right)
assert services.tag(a) != services.tag(b)
# Sharing a script or even the entire engine is not proof of owning its registration.
engine = base.engine_dir(a)
engine.mkdir(parents=True)
server = engine / 'mcp_server.py'
server.touch()
base.engine_dir(b).mkdir(parents=True)
other = base.engine_dir(b) / server.name
os.link(server, other)
assert not base.mentions([str(server)], other)
other.unlink()
base.engine_dir(b).rmdir()
base.engine_dir(b).symlink_to(engine, target_is_directory=True)
assert not base.mentions([str(server)], other)
assert not services.owns(b, 'sync', 'test', services.job(a, 'sync')['args'])
''')

    def test_first_identity_only_fills_missing_fields_in_the_vault(self):
        self.check_case(FIRST_PROJECT + r'''
defaults = {'user.name':'OSK User', 'user.email':'osk@users.invalid'}
cfg = root / '.git' / 'config'
before = cfg.read_bytes()
assert first('--vault-identity')['local_defaults'] == defaults
alias = root.with_name(root.name.upper())
if alias.is_dir() and root.samefile(alias):
    assert first('--vault-identity', OSK_VAULT_ROOT=str(alias))['local_defaults'] == defaults
assert cfg.read_bytes() == before and not global_config.exists()
assert first('--vault-identity', '--apply')['applied']
for k, v in defaults.items():
    assert git(root, 'config', '--local', '--get', k) == v
assert not global_config.exists() and not git(root, 'branch', '--list')
git(root, 'config', '--local', '--unset', 'user.name')
git(root, 'config', '--local', 'user.email', 'chosen@example.invalid')
global_config.write_text('[user]\n  name = Global Name\n', encoding='utf-8')
original = global_config.read_bytes()
before = cfg.read_bytes()
assert not first('--vault-identity', '--apply')['applied']
assert cfg.read_bytes() == before
git(root, 'config', '--local', '--unset', 'user.email')
assert first('--vault-identity', '--apply')['local_defaults'] == {'user.email':defaults['user.email']}
assert git(root, 'config', '--get', 'user.name') == 'Global Name'
assert global_config.read_bytes() == original
inside = root / 'nested'
(inside / VAULT.scope).mkdir(parents=True)
before = cfg.read_bytes()
first('--vault-identity', '--apply', success=False, OSK_VAULT_ROOT=str(inside))
assert cfg.read_bytes() == before
git(root, 'config', '--local', '--unset', 'user.email')
global_config.write_text('[author]\n name = A\n email = a@example.invalid\n'
                         '[committer]\n name = C\n email = c@example.invalid\n', encoding='utf-8')
before = cfg.read_bytes()
assert not first('--vault-identity', '--apply')['applied'] and cfg.read_bytes() == before
other = home / 'another'
git(root, 'init', '-q', '-b', 'main', str(other))
global_config.unlink()
other_cfg = other / '.git' / 'config'
other_before = other_cfg.read_bytes()
(cfg.parent / 'commondir').write_text(str(other_cfg.parent) + '\n', encoding='utf-8')
first('--vault-identity', '--apply', success=False)
assert cfg.read_bytes() == before and other_cfg.read_bytes() == other_before
''')

    def test_first_project_is_local_empty_and_has_its_own_root_commit(self):
        self.check_case(FIRST_PROJECT + r'''
folder = home / '공부'
before = (root / '.git/config').read_bytes()
plan = first('--project', folder)
assert plan['project'] == folder.name and not plan['applied'] and not folder.exists()
rep = first('--project', folder, '--apply', GIT_DIR=str(root / '.git'), GIT_WORK_TREE=str(root))
assert rep['applied'] and rep['created'] and rep['commit'] == git(folder, 'rev-parse', 'HEAD')
assert git(folder, 'branch', '--show-current') == 'main' and git(folder, 'rev-list', '--count', 'HEAD') == '1'
assert git(folder, 'log', '-1', '--format=%an <%ae>') == 'OSK User <osk@users.invalid>'
assert not git(folder, 'remote') and not git(folder, 'ls-tree', 'HEAD')
assert not global_config.exists() and not VAULT.routing.exists()
assert before == (root / '.git/config').read_bytes() and not git(root, 'branch', '--list')
first('--project', folder, '--apply', success=False)
assert rep['commit'] == git(folder, 'rev-parse', 'HEAD')
global_config.write_text('[user]\n  name = Chosen\n  email = chosen@example.invalid\n', encoding='utf-8')
second = home / 'other'
assert first('--project', second, '--apply')['local_defaults'] == {}
assert git(second, 'log', '-1', '--format=%an <%ae>') == 'Chosen <chosen@example.invalid>'
assert 'user.' not in git(second, 'config', '--local', '--list')
''')

    def test_first_project_refuses_existing_git_unsafe_paths_and_routing_collisions(self):
        self.check_case(FIRST_PROJECT + r'''
existing = home / 'existing'
existing.mkdir()
marker = existing / 'keep'
marker.write_bytes(b'unchanged')
git(existing, 'init', '-q', '-b', 'main')
for row in [dict(kind='bind', session='School', scope='W1'),
            dict(kind='alias', session='old', canonical='renamed')]:
    core.ledger_append(VAULT.routing, row)
before = VAULT.routing.read_bytes()
for folder in [root / 'inside', existing, existing / 'inside', home / 'missing' / 'topic',
               home / 'School', home / 'school', home / 'old', home / 'renamed',
               home / 'Desktop', home / '.hidden', home / 'bad&name', home / ('a' * 32),
               home / 'dir' / '..' / 'escape', Path('relative')]:
    first('--project', folder, '--apply', success=False)
    assert folder == existing or not folder.exists(), folder
assert not (home / 'missing').exists() and not (home / 'escape').exists()
assert before == VAULT.routing.read_bytes() and marker.read_bytes() == b'unchanged'
if os.name != 'nt':
    link = home / 'link'
    link.symlink_to(root, target_is_directory=True)
    first('--project', link / 'redirect', '--apply', success=False)
    assert not (root / 'redirect').exists()
VAULT.routing.write_bytes(b'{broken')
first('--project', home / 'new', '--apply', success=False)
assert not (home / 'new').exists() and not global_config.exists()
''')

    def test_the_launcher_runs_osk_cli_with_the_vaults_python_from_anywhere(self):
        """`osk-cli.cmd` / `osk-cli.sh` in the vault root: the vault's `.venv` Python, the engine on
        PYTHONPATH, the arguments as given, whatever the working directory. A stand-in `osk.cli`
        reports what it received, so the check needs no engine dependencies in the venv."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'vault'
            pkg = root / '_governance' / '_engine' / 'osk'
            pkg.mkdir(parents=True)
            (pkg / '__init__.py').write_text('', encoding='utf-8')
            (pkg / 'cli.py').write_text(
                'import json, os, sys\n'
                'print(json.dumps({"exe": sys.executable, "path": os.environ.get("PYTHONPATH"), "argv": sys.argv[1:]}))\n',
                encoding='utf-8')
            venv.EnvBuilder(with_pip=False).create(root / '.venv')
            name = 'osk-cli.cmd' if os.name == 'nt' else 'osk-cli.sh'
            shutil.copy(ENGINE.parents[1] / name, root / name)
            launcher = [str(root / name)] if os.name == 'nt' else ['sh', str(root / name)]
            r = subprocess.run([*launcher, 'search', 'two words', '--json'], capture_output=True, text=True,
                               encoding='utf-8', errors='replace', cwd=td, timeout=120,
                               env={k: v for k, v in os.environ.items() if k != 'PYTHONPATH'})
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            out = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertTrue(Path(out['exe']).resolve().is_relative_to((root / '.venv').resolve()), out)
            self.assertEqual(Path(out['path']).resolve(), (root / '_governance' / '_engine').resolve(), out)
            self.assertEqual(out['argv'], ['search', 'two words', '--json'], out)

    def test_single_apply_touches_only_this_vaults_entries_and_is_idempotent(self):
        self.check_case(r'''
fake_clis()
baseline()
settings = claude_home / 'settings.json'
others = {'theme': 'dark', 'hooks': {
    'PreToolUse': [{'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo mine'}]}],
    'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo other-tool'}]}],
    'Stop': [{'hooks': [{'type': 'command',
                         'command': f'"{py}" /elsewhere/_governance/_engine/scripts/hooks/capture_stop.py'}]}]}}
settings.write_text(json.dumps(others), encoding='utf-8')
original = settings.read_bytes()
# The plan changes nothing and names every step.
from osk import organization
rep, code = S.run(VAULT)
assert 'last_node_locations' not in organization.load_state(VAULT)
assert code == 0 and rep['changes'] and rep['baseline']['state'] == 'recorded', rep
c, x = rep['hosts']
assert (c['harness'], c['mcp']['action'], x['mcp']['action']) == ('claude', 'add', 'add'), rep
assert set(c['hooks']['events'].values()) == {'add'} and 'content' not in c['hooks'], c
assert any('/elsewhere/' in n for n in c['hooks']['notes']), c['hooks']
assert any('/hooks' in step and 'SessionStart, UserPromptSubmit, Stop' in step for step in rep['human']), rep
assert settings.read_bytes() == original and not calls() and not (codex_home / 'hooks.json').exists()
# A normal install never creates or consumes the uninstall ticket.
ticket = core.local_lock_path(S.TICKET, root)
assert not ticket.exists()
rep, code = S.run(VAULT, apply=True)
assert code == 0 and rep['ok'] and rep['applied'], rep
assert not ticket.exists() and 'approval_required' not in rep
assert '260801-zzzz-w1ix' in organization.load_state(VAULT)['last_node_locations']
assert 'settings applied' in rep['note'] and 'awaiting verification of the first turn' in S.text(rep), rep
assert '“Verify OSK activation”' in S.text(rep) and 'setup.py doctor --harness claude --verify' in S.text(rep)
assert 'MCP verified' in S.text(rep) and 'both checks succeed' in S.text(rep)
assert 'When you first use' in S.text(rep) and 'setup.py doctor --harness codex --verify' in S.text(rep)
applied = {host: runs.evidence(VAULT, host)['since'] for host in ('claude', 'codex')}
kept = read(settings)
assert kept['theme'] == 'dark' and kept['hooks']['PreToolUse'] == others['hooks']['PreToolUse'], kept
assert others['hooks']['SessionStart'][0] in kept['hooks']['SessionStart'], kept['hooks']['SessionStart']
assert others['hooks']['Stop'][0] in kept['hooks']['Stop'], 'another vault entry was touched'
for event in base.SCRIPTS:
    assert len(osk_entries(kept, event)) == 1, (event, kept)
backups = [Path(b) for b in rep['backups']]
assert [b.read_bytes() for b in backups if b.parent == claude_home] == [original], rep['backups']
codex_hooks = read(codex_home / 'hooks.json')['hooks']
assert codex_hooks['SessionStart'][0]['hooks'][0]['statusMessage'].startswith('osk:'), codex_hooks
matcher = codex_hooks['SessionStart'][0]['matcher']
assert matcher == 'startup|resume|clear|compact|fork', codex_hooks
assert 'fork' in harness.get('codex').fires_on('start', matcher)
assert any(g.get('matcher') == matcher for g in kept['hooks']['SessionStart']), 'Claude forks need Start too'
added = [c for c in calls() if c[1:3] == ['mcp', 'add']]
assert [c[0] for c in added] == ['claude', 'codex'], calls()
assert all(c[-4:] == [vpy.as_posix(), server.as_posix(), '--harness', c[0]] for c in added), added
assert '--scope' in added[0], added
# What setup wrote is what doctor reads as this vault's registration.
for name in ('claude', 'codex'):
    servers, hooks, errors = harness.get(name).registrations()
    assert not errors and [s['name'] for s in servers] == ['osk-system'], (name, servers, errors)
    assert base.mentions(servers[0]['tokens'], server), servers
    assert servers[0]['tokens'][-2:] == ['--harness', name], servers
    for event, script in base.SCRIPTS.items():
        assert sum(base.mentions(h['tokens'], hooks_dir / script) for h in hooks) == 1, (name, event)
# Running again finds nothing to do: no confirmation, no backup, no CLI call.
before = (len(calls()), sorted(p.name for p in claude_home.iterdir()))
rep, code = S.run(VAULT, apply=True)
assert code == 0 and not rep['changes'] and rep['applied'] is False, rep
assert 'already connected' not in rep['note'] and 'Verify activation' in rep['note'], rep
assert not any('/hooks' in step for step in rep['human']), rep
assert all(runs.evidence(VAULT, host)['since'] == t for host, t in applied.items())
assert all(v == 'keep' for h in rep['hosts'] for v in h['hooks']['events'].values()), rep
assert (len(calls()), sorted(p.name for p in claude_home.iterdir())) == before
# A stale entry of this vault is replaced, not duplicated.
data = read(settings)
for group in data['hooks']['SessionStart']:
    for h in group['hooks']:
        if base.mentions(base.command_tokens(h), hooks_dir / 'claude_session_start.py'):
            h['command'] = h['command'].replace(vpy.as_posix(), '/old/python')
settings.write_text(json.dumps(data), encoding='utf-8')
rep, _ = S.run(VAULT)
assert rep['hosts'][0]['hooks']['events']['SessionStart'] == 'replace', rep['hosts'][0]
rep, code = S.run(VAULT, apply=True)
assert code == 0 and rep['ok'], rep
assert len(osk_entries(read(settings), 'start')) == 1 and '/old/python' not in settings.read_text(encoding='utf-8')
assert runs.evidence(VAULT, 'claude')['since'] > applied['claude']
assert runs.evidence(VAULT, 'codex')['since'] == applied['codex']
# An osk entry that changed after the request needs a new confirmation.
S.run(VAULT, apply=True, uninstall=True)
data = read(settings)
data['hooks']['SessionStart'] = [g for g in data['hooks']['SessionStart'] if not any(
    base.mentions(base.command_tokens(h), hooks_dir / 'claude_session_start.py') for h in g['hooks'])]
settings.write_text(json.dumps(data), encoding='utf-8')
rep, code = S.run(VAULT, apply=True, uninstall=True)
assert code == 2 and rep['approval_required'], 'applied a plan the user had not seen'
# Other changes made after the request are kept: the write merges into the newest file
# (PR #106 review) — a permission rule and another tool's hook must not be lost.
data = read(settings)
data['permissions'] = {'deny': ['Bash(rm:*)']}
data['hooks']['PreToolUse'].append({'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'echo guard'}]})
settings.write_text(json.dumps(data), encoding='utf-8')
(codex_home / 'hooks.json').write_text(json.dumps({**read(codex_home / 'hooks.json'), 'note': 1}),
                                       encoding='utf-8')
# Uninstall takes out only this vault's entries.
rep, code = S.run(VAULT, apply=True, uninstall=True)
assert code == 0 and rep['ok'], rep
left = read(settings)
assert left['permissions'] == {'deny': ['Bash(rm:*)']} and len(left['hooks']['PreToolUse']) == 2, left
assert read(codex_home / 'hooks.json')['note'] == 1, read(codex_home / 'hooks.json')
assert left['theme'] == 'dark' and others['hooks']['PreToolUse'][0] in left['hooks']['PreToolUse'], left
assert others['hooks']['Stop'][0] in left['hooks']['Stop'], left
assert not any(osk_entries(left, e) for e in base.SCRIPTS), left
assert 'SessionStart' not in read(codex_home / 'hooks.json').get('hooks', {}), read(codex_home / 'hooks.json')
removed = [c[0] for c in calls() if c[1:3] == ['mcp', 'remove']]
assert removed[-2:] == ['claude', 'codex'], calls()
for name in ('claude', 'codex'):
    assert not harness.get(name).registrations()[0], name
''')

    def test_codex_split_registration_plans_only_uncovered_sources(self):
        self.check_case(r'''
codex = harness.get('codex')
path, config = codex.hook_files()
data = S._hooks(VAULT, codex, False)['content']
group = data['hooks']['SessionStart'][0]
group['matcher'] = 'startup|resume|clear|compact'
group['hooks'][0]['timeout'] = 60
cmd = json.dumps(group['hooks'][0]['command'])
path.write_text(json.dumps(data), encoding='utf8')
def other(matcher):
    config.write_text(f'[[hooks.SessionStart]]\nmatcher="{matcher}"\n[[hooks.SessionStart.hooks]]\n'
                      f'type="command"\ncommand={cmd}\ntimeout=30\n', encoding='utf8')
other('fork')
saved = [p.read_bytes() for p in (path,config)]
with mock.patch.object(base, 'read_config', wraps=base.read_config) as load:
    plan = S._hooks(VAULT, codex, False)
    load.assert_called_once_with(config)  # hooks.json is already open for the edit.
assert not plan['changed'] and 'review' not in plan, plan
assert [p.read_bytes() for p in (path,config)] == saved
config.write_text('', encoding='utf8')
add = S._hooks(VAULT, codex, False)
assert add['review'] == ['SessionStart (fork)']
assert add['content']['hooks']['SessionStart'][0] == group
other('fork')
assert not S._write_hooks(VAULT, codex, add, False, 'test')['ok']
assert path.read_bytes() == saved[0]
del data['hooks']['SessionStart']
path.write_text(json.dumps(data), encoding='utf8')
add = S._hooks(VAULT, codex, False)
assert add['review'] == ['SessionStart (startup|resume|clear|compact)'], add
assert add['content']['hooks']['SessionStart'][0]['matcher'] == group['matcher']
path.write_text(json.dumps(add['content']), encoding='utf8')
assert not S._hooks(VAULT, codex, False)['changed']
config.write_text('[',encoding='utf8')
assert 'error' in S._hooks(VAULT, codex, False)
''')

    def test_codex_split_registration_repairs_only_stale_local_start(self):
        self.check_case(r'''
codex = harness.get('codex')
path, config = codex.hook_files()
data = S._hooks(VAULT, codex, False)['content']
group = data['hooks']['SessionStart'][0]
group['matcher'] = 'startup|resume|clear|compact'
command = group['hooks'][0]['command']
group['hooks'][0]['command'] = command.replace(vpy.as_posix(), (root / 'gone' / 'python').as_posix())
path.write_text(json.dumps(data), encoding='utf8')
external = ('[[hooks.SessionStart]]\nmatcher="fork"\n[[hooks.SessionStart.hooks]]\n'
            f'type="command"\ncommand={json.dumps(command)}\ntimeout=30\n').encode()
config.write_bytes(external)
repair = S._hooks(VAULT, codex, False)
assert repair['events']['SessionStart'] == 'replace', repair
assert repair['review'] == ['SessionStart (startup|resume|clear|compact)'], repair
assert S._write_hooks(VAULT, codex, repair, False, 'test')['ok']
group['hooks'][0]['command'] = command
assert read(path) == data and config.read_bytes() == external
again = S._hooks(VAULT, codex, False)
assert not again['changed'] and 'review' not in again, again
# A trusted local group after the broken one must keep both its matcher and its position.
resume = {**group, 'matcher': 'resume'}
stale = {**group, 'hooks': [{**group['hooks'][0], 'timeout': 1}]}
data['hooks']['SessionStart'] = [stale, resume]
path.write_text(json.dumps(data), encoding='utf8')
repair = S._hooks(VAULT, codex, False)
assert repair['review'] == ['SessionStart (startup|clear|compact)'], repair
assert repair['content']['hooks']['SessionStart'] == [{**group, 'matcher': 'startup|clear|compact'}, resume]
config.write_bytes(external + b'enabled=false\n')
assert not S._hooks(VAULT, codex, False)['changed']
''')

    def test_codex_repairs_multiple_hooks_without_moving_trust_keys(self):
        self.check_case(r'''
codex = harness.get('codex')
path, config = codex.hook_files()
data = S._hooks(VAULT, codex, False)['content']
hook = data['hooks']['SessionStart'][0]['hooks'][0]
stale = {**hook, 'timeout': 1}
neighbor = {'type':'command', 'command':'echo other'}
groups = data['hooks']['SessionStart'] = [
    {'matcher':'startup', 'hooks':[stale]},
    {'matcher':'clear|compact', 'hooks':[stale]},
    {'matcher':'resume', 'hooks':[hook]}]
path.write_text(json.dumps(data), encoding='utf8')
key = json.dumps(str(path) + ':session_start:2:0')
external = ('[[hooks.SessionStart]]\nmatcher="fork"\n[[hooks.SessionStart.hooks]]\n'
            f'type="command"\ncommand={json.dumps(hook["command"])}\ntimeout=30\n'
            f'[hooks.state.{key}]\ntrusted_hash="fixture"\n').encode()
config.write_bytes(external)
def resume():
    return next(h for h in codex.registrations()[1] if h['matcher'] == 'resume')
before = resume()
repair = S._hooks(VAULT, codex, False)
assert S._write_hooks(VAULT, codex, repair, False, 'test')['ok']
assert resume() == before and before['trusted_hash'] == 'fixture', (before, resume())
assert repair['review'] == ['SessionStart (startup)', 'SessionStart (clear|compact)'], repair
assert read(path)['hooks']['SessionStart'] == [{**g, 'hooks':[hook]} for g in groups]
assert config.read_bytes() == external and not S._hooks(VAULT, codex, False)['changed']
# An unrelated command can share the group if its matcher does not change.
groups[0]['hooks'].append(neighbor)
path.write_text(json.dumps(data), encoding='utf8')
repair = S._hooks(VAULT, codex, False)
assert repair['content']['hooks']['SessionStart'][0]['hooks'] == [hook, neighbor]
# Narrowing this shared matcher would also change when the other command runs.
groups[0]['matcher'] = 'startup|fork'
path.write_text(json.dumps(data), encoding='utf8')
plan = S.plan(VAULT, ['codex'])
report = plan['hosts'][0]['hooks']
assert not report['changed'] and 'review' not in report, report
assert any('manually' in s and 'SessionStart' in s and 'group 1' in s for s in plan['human']), plan['human']
assert read(path) == data and config.read_bytes() == external
''')

    def test_codex_upgrade_preserves_trusted_start_groups_and_adds_only_fork(self):
        self.check_case(r'''
# Preserve the exact groups and positions already trusted on a pre-fork installation.
codex = harness.get('codex')
path = codex_home / 'hooks.json'
old = S._hooks(VAULT, codex, False)['content']
old['hooks']['SessionStart'][0]['matcher'] = 'startup|resume|clear|compact'
old['hooks']['SessionStart'].append({'hooks': [{'type':'command', 'command':'echo other'}]})
path.write_text(json.dumps(old), encoding='utf-8')
plan = S._hooks(VAULT, codex, False)
assert plan['events'] == {'SessionStart':'add', 'UserPromptSubmit':'keep', 'Stop':'keep'}, plan
assert plan['review'] == ['SessionStart (fork)']
steps = S._human(VAULT, [{'harness':'codex', 'mcp':{}, 'hooks':plan, 'title':'Codex'}], None, False, {})
assert any('/hooks' in step and 'SessionStart (fork)' in step and 'Stop' not in step for step in steps), steps
groups = plan['content']['hooks']['SessionStart']
assert groups[:-1] == old['hooks']['SessionStart'] and groups[-1] == {**groups[0], 'matcher':'fork'}
path.write_text(json.dumps(plan['content']), encoding='utf-8')
assert not S._hooks(VAULT, codex, False)['changed']
assert 'review' not in S._hooks(VAULT, codex, False)
assert any('No trust record for SessionStart (fork)' in n for n in S._hooks(VAULT, codex, False)['notes'])
config = codex_home / 'config.toml'
config.write_text(''.join(f'[hooks.state.{json.dumps(h["trust_key"])}]\ntrusted_hash="fixture"\n'
                          for h in codex.registrations()[1]), encoding='utf8')
assert not S._hooks(VAULT, codex, False).get('notes')
alias = root.with_name(root.name.upper())
if sys.platform == 'darwin' and alias.exists() and alias.samefile(root):
    alternate = Vault.open(alias)
    before = path.read_bytes(), config.read_bytes()
    check = S._hooks(alternate, codex, False)
    assert not check['changed'] and not check.get('review'), check
    # Mixed spellings are also possible if fork was added via a different spelling.
    split = read(path)
    last = split['hooks']['SessionStart'][-1]['hooks'][0]
    last['command'] = S._command(alternate, codex, 'start')
    path.write_text(json.dumps(split), encoding='utf-8')
    for vault in (VAULT, alternate):
        assert not S._hooks(vault, codex, False)['changed']
    last['timeout'] = 1
    path.write_text(json.dumps(split), encoding='utf-8')
    check = S._hooks(alternate, codex, False)
    assert check['review'] == ['SessionStart (fork)'], check
    path.write_bytes(before[0])
    assert config.read_bytes() == before[1]
assert S._hooks(VAULT, codex, True)['content']['hooks']['SessionStart'] == [groups[1]]
shared = read(path)
shared['hooks']['SessionStart'][0]['hooks'].insert(0, {'type':'command', 'command':'echo unrelated'})
path.write_text(json.dumps(shared), encoding='utf-8')
left = S._hooks(VAULT, codex, True)['content']['hooks']['SessionStart']
assert left == [{'matcher':groups[0]['matcher'], 'hooks':[{'type':'command', 'command':'echo unrelated'}]}, groups[1]], left
path.write_text(json.dumps(plan['content']), encoding='utf-8')
# Do not reset a disabled group while updating another event in the same file.
disabled = read(path)
disabled['hooks']['SessionStart'][-1]['hooks'][0]['enabled'] = False
del disabled['hooks']['Stop']
path.write_text(json.dumps(disabled), encoding='utf-8')
new = S._hooks(VAULT, codex, False)
assert new['review'] == ['Stop'] and new['content']['hooks']['SessionStart'] == disabled['hooks']['SessionStart']
assert any('Disabled SessionStart' in n for n in new['notes'])
path.write_text(json.dumps(plan['content']), encoding='utf-8')
# Stale or overlapping entries still need a replacement.
for change in ('stale', 'overlap'):
    bad = read(path)
    last = bad['hooks']['SessionStart'][-1]
    if change == 'stale':
        last['hooks'][0]['timeout'] = 1
    else:
        last['matcher'] = 'fork|resume'
    path.write_text(json.dumps(bad), encoding='utf-8')
    assert S._hooks(VAULT, codex, False)['events']['SessionStart'] == 'replace'
    path.write_text(json.dumps(plan['content']), encoding='utf-8')
''')

    def test_codex_legacy_mcp_requires_manual_edit_even_before_a_policy_is_added(self):
        self.check_case(r'''
fake_clis()
baseline()
codex = harness.get('codex')
path = codex_home / 'config.toml'
args = f'args = ["{server.as_posix()}"]'
original = (f'[mcp_servers.osk-system]\ncommand = "{vpy.as_posix()}"\n{args} # keep\n')
policy = '[mcp_servers.osk-system.tools.overview]\napproval_mode = "approve"\n'
latest = (original + policy.replace('approve', 'prompt') + '[other]\nvalue = "do-not-print"\n').encode()
for before in (original + policy, original):
    path.write_bytes(before.encode())
    plan = S.plan(VAULT, ['codex'])
    action = plan['hosts'][0]['mcp']
    assert 'manual_edit' in action and 'content' not in action and 'run' not in action, action
    assert '--harness' in action['manual_edit'] and 'restart Codex' in action['manual_edit']
    assert 'manual edit required' in S.text(S.report(plan))
    # A policy can change after the last check. Setup must never replace this file or remove the server.
    path.write_bytes(latest)
    with mock.patch.object(S, '_write_mcp', side_effect=AssertionError('unexpected MCP write')):
        result = S._apply(VAULT, plan)
    assert result['ok'] and path.read_bytes() == latest, result
    assert calls() == [['codex', 'login', 'status']], calls()
    assert not S._hooks(VAULT, codex, False)['changed']
    assert 'do-not-print' not in str(S.report(S.plan(VAULT, ['codex'])))
path.write_bytes(latest.replace(args.encode(), (args[:-1] + ', "--harness", "codex"]').encode()))
assert S._mcp(VAULT, codex, False)['action'] == 'keep'
''')

    def test_mcp_write_preserves_policy_changes_after_backup(self):
        self.check_case(r'''
fake_clis()
latest = b'{"mcpServers":{"other":{"command":"node","disabled":true}}}'
backup = S._backup
def edit_after_backup(path, stamp):
    saved = backup(path, stamp)
    path.write_bytes(latest)
    return saved

host = harness.get('kiro')
for before in (b'{}', None):
    path = host.mcp_target()
    path.parent.mkdir(parents=True, exist_ok=True)
    if before is None:
        path.unlink()
    else:
        path.write_bytes(before)
    approved = S._mcp(VAULT, host, False)
    with mock.patch.object(S, '_backup', side_effect=edit_after_backup):
        result = S._write_mcp(VAULT, host, approved, False, 'race')
    assert path.read_bytes() == latest and not calls(), result
    assert not result['ok'] and 'Re-plan setup' in result['error'], result
    if before is not None:
        assert Path(result['backup']).read_bytes() == before
''')

    def test_legacy_cli_labels_do_not_reset_user_policy(self):
        self.check_case(r'''
fake_clis()
baseline()
path = claude_home / '.claude.json'
def put(**policy):
    path.write_text(json.dumps({'mcpServers': {'osk-system': {
        'command': vpy.as_posix(), 'args': [server.as_posix()], **policy}}}), encoding='utf-8')
put()
p = S.plan(VAULT, ['claude'])
assert p['hosts'][0]['mcp']['action'] == 'replace'
# A policy set while the user reviews the migration must not be erased by remove/add.
put(env={'TOKEN': 'do-not-print'})
before = path.read_bytes()
res = S._apply(VAULT, p)
assert not res['ok'] and not calls() and path.read_bytes() == before, res
assert not runs.evidence(VAULT, 'claude'), res
rep, code = S.run(VAULT, apply=True, only=['claude'])
assert code == 0 and not rep['applied'] and not calls() and path.read_bytes() == before, rep
assert '--harness' in rep['hosts'][0]['mcp']['manual_edit'] and 'do-not-print' not in str(rep), rep
put()
rep, code = S.run(VAULT, apply=True, only=['claude'])
assert code == 0 and read(path)['mcpServers']['osk-system']['args'] == [server.as_posix(), '--harness', 'claude']
since = runs.evidence(VAULT, 'claude')['since']
# A change to the optional review setting and uninstall don't claim fresh user wiring.
for flags in ({'fork': False}, {'uninstall': True}):
    rep = S._apply(VAULT, S.plan(VAULT, ['claude'], **flags))
    assert rep['ok'] and 'note' not in rep and runs.evidence(VAULT, 'claude')['since'] == since, rep
''')

    def test_app_selection_tracks_apps_independently_of_their_shared_registration(self):
        self.check_case(r'''
from osk import app_selection as apps
fake_clis()
baseline()
only = ['codex-desktop', 'claude', 'codex-desktop']
plan, code = S.run(VAULT, only=only)
assert [h['harness'] for h in plan['hosts']] == ['codex', 'claude']
assert apps.read(VAULT) is None and plan['fork']['entries']['codex']['action']=='add', plan
result = subprocess.run([py, '-B', '-m', 'osk.setup', '--apply', '--harness', 'codex-desktop',
                         '--harness', 'claude'], capture_output=True, encoding='utf-8', check=True)
status = json.loads(result.stdout)['app_status']
assert apps.read(VAULT) == only[:2] == [r['app'] for r in status['apps']], status
assert not status['complete'] and 'Codex Desktop' in status['text'], status
# This fixture has no Python in the vault. With Python available, the
# remaining Codex step is to grant permission for the newly added hooks.
with mock.patch.object(S.doctor, '_runnable', return_value=True), mock.patch.object(S.doctor, '_probe', return_value=None):
    ready = S.doctor.apps(VAULT)
    assert ready['apps'][0]['status'] == 'trust', ready
since = runs.evidence(VAULT, 'codex')['since']
rep, code = S.run(VAULT, only=['codex'], apply=True)
assert code == 0 and not rep['applied'] and rep['fork']['entries']['codex']['action']=='keep', rep
rep, code = S.run(VAULT, only=['codex-cli', 'codex-desktop'], apply=True)
both = ['codex-desktop', 'claude', 'codex-cli']
assert code == 0 and apps.read(VAULT) == both, rep
assert len([c for c in calls() if c[:3] == ['codex', 'mcp', 'add']]) == 1
assert runs.evidence(VAULT, 'codex')['since'] == since
rep, code = S.run(VAULT, only=['codex'], apply=True)
assert code == 0 and not rep['applied'] and apps.read(VAULT) == both, rep
rep, code = S.run(VAULT, only=['codex-cli'], apply=True, uninstall=True)
assert code == 1 and apps.read(VAULT) == both, rep
rep, code = S.run(VAULT, only=['codex'], apply=True, uninstall=True)
assert code == 2 and apps.read(VAULT) == both, rep
rep, code = S.run(VAULT, only=['codex'], apply=True, uninstall=True)
assert code == 0 and apps.read(VAULT) == ['claude'], rep
rep, code = S.run(VAULT, only=['claude'], apply=True, uninstall=True)
assert code == 2 and apps.read(VAULT) == ['claude'], rep
rep, code = S.run(VAULT, only=['claude'], apply=True, uninstall=True)
assert code == 0 and apps.read(VAULT) == [], rep
''')

    @unittest.skipIf(os.name == 'nt', 'shutil.which finds codex.cmd only while sys.platform is win32')
    def test_macos_desktop_prefers_its_bundle_only_for_new_desktop_settings(self):
        self.check_case(r'''
from osk import response_growth
fake_clis()
baseline()
desktop = ['codex-desktop']
def cli(apps):
    return S.plan(VAULT, apps)['fork']['entries']['codex']['path']
with mock.patch.object(S.sys, 'platform', 'darwin'):
    fallback = cli(desktop)
    harness.codex._MAC_CODEX.parent.mkdir()
    harness.codex._MAC_CODEX.write_bytes(b'')
    harness.codex._MAC_CODEX.chmod(0o755)
    assert fallback and fallback != str(harness.codex._MAC_CODEX)
    assert cli(desktop) == str(harness.codex._MAC_CODEX)
    assert cli(['codex-cli']) == cli(desktop + ['codex-cli']) == fallback
    plan = S.plan(VAULT, desktop)['fork']
    assert S._write_fork(VAULT, plan, False, 'test')['ok']
    path = response_growth.config_path(VAULT)
    assert read(path)['codex'] == str(harness.codex._MAC_CODEX)
    for value in (fallback, None, False):
        path.write_text(json.dumps({'codex':value}))
        assert cli(desktop) == value
''')

    def test_desktop_and_cli_share_explicit_fork_choices(self):
        self.check_case(r'''
from osk import response_growth
fake_clis()
baseline()
cli, desktop = ['codex-cli'], ['codex-desktop']
assert S.run(VAULT, only=cli, apply=True)[1] == 0
path = response_growth.config_path(VAULT)
configured = read(path)['codex']
assert configured
rep, code = S.run(VAULT, only=desktop, fork=False, apply=True)
assert code == 0 and read(path)['codex'] is None, rep
assert S.run(VAULT, only=cli + desktop, fork=False, apply=True)[1] == 0
assert read(path)['codex'] is None
for options in ({}, {'fork':True}, {'fork':True, 'uninstall':True}):
    plan = S.plan(VAULT, desktop, **options)
    assert 'codex' in plan['fork']['entries'], plan
''')

    def test_app_selection_keeps_only_failed_and_manual_uninstalls(self):
        self.check_case(r'''
from osk import app_selection as apps
fake_clis()
baseline()
assert S.run(VAULT, only=['codex-cli','kiro','claude','codex-desktop'], apply=True)[1] == 0
which = S.shutil.which
with mock.patch.object(S.shutil, 'which', side_effect=lambda name: None if name=='claude' else which(name)):
    plan = S.plan(VAULT, ['claude','codex','kiro'], uninstall=True)
    assert plan['ok'] and plan['apps']['after'] == ['claude'], plan
    with mock.patch.object(S, '_apply_mcp_cli', return_value=([{'step':'codex mcp', 'ok':False}], [])):
        result = S._apply(VAULT, plan)
    assert not result['ok'] and apps.read(VAULT) == ['codex-cli','claude','codex-desktop'], result
assert S.run(VAULT, only=['claude'], apply=True)[1] == 0
with mock.patch.object(S, '_write_fork', side_effect=OSError('fork file locked')):
    result = S._apply(VAULT, S.plan(VAULT, ['claude','codex'], uninstall=True))
assert not result['ok'] and 'fork file locked' in str(result['steps']) and apps.read(VAULT) == [], result
''')

    def test_app_selection_survives_failed_connections_and_protects_existing_choices(self):
        self.check_case(r'''
from osk import app_selection as apps
fake_clis()
baseline()
with mock.patch.object(S, '_apply_mcp_cli', return_value=([{'step': 'codex mcp', 'ok': False}], [])):
    rep, code = S.run(VAULT, only=['codex'], apply=True)
assert code == 1 and apps.read(VAULT) == ['codex'], rep
rep, code = S.run(VAULT, only=['codex-desktop'], apply=True)
assert code == 0 and apps.read(VAULT) == ['codex-desktop'], rep
rep, code = S.run(VAULT, only=['claude'], hooks_only=True, apply=True)
assert code == 0 and apps.read(VAULT) == ['codex-desktop'], rep
path = root / '.osk/apps.json'
path.write_text('["unknown"]', encoding='utf-8')
rep, code = S.run(VAULT, only=['claude'], apply=True)
assert code == 1 and not rep['applied'] and read(path) == ['unknown'], rep
''')

    def test_developer_edition_is_explicit_local_and_applied_only_on_success(self):
        self.check_case(r'''
from io import BytesIO
from osk import developer
baseline()
def setup(*args, code=0):
    with mock.patch.object(sys, 'stdout') as out:
        out.buffer = BytesIO()
        assert S.main(['--harness', 'kiro', *args]) == code
        return json.loads(out.buffer.getvalue())

opt_in = ('--edition', 'developer')
for flag in ('--uninstall', '--hooks-only'):
    assert not setup(*opt_in, flag, '--apply', code=1)['applied']
preview = setup(*opt_in)
assert preview['edition'] == 'developer' and preview['review_id'] != setup()['review_id']
assert developer.status(VAULT)['edition'] == 'standard'
with mock.patch.object(developer, 'status', side_effect=ValueError('bad settings')):
    assert setup()['ok'] and not setup(*opt_in, '--apply', code=1)['applied']
with mock.patch.object(S, '_write_hooks', side_effect=OSError('cannot register')):
    failed = setup(*opt_in, '--apply', code=1)
assert not failed['ok'] and developer.status(VAULT)['edition'] == 'standard', failed
installed = setup(*opt_in, '--apply')
assert installed['edition'] == developer.status(VAULT)['edition'] == 'developer', installed
assert not setup(*opt_in, '--apply')['applied']
assert 'edition' not in setup('--apply') and developer.status(VAULT)['edition'] == 'developer'
assert setup('--edition', 'standard')['changes']
assert developer.status(VAULT)['edition'] == 'developer'
disabled = setup('--edition', 'standard', '--apply')
assert disabled['edition'] == developer.status(VAULT)['edition'] == 'standard'
assert [s['step'] for s in disabled['steps']] == ['Edition'], disabled
with mock.patch.object(developer, 'configure', side_effect=OSError('read only')):
    failed = setup(*opt_in, '--apply', code=1)
assert not failed['ok'] and 'read only' in str(failed['steps'])
assert developer.status(VAULT)['edition'] == 'standard'
''')

    def test_app_status_after_install_and_cli_share_one_read_only_verdict(self):
        self.check_case(r'''
from osk import app_selection, app_status, cli, doctor
from io import BytesIO
baseline()
fake_clis()
def output(command, *args):
    with mock.patch.object(sys, 'stdout') as out:
        out.buffer = BytesIO()
        assert not command(list(args))
        return out.buffer.getvalue().decode()
assert not doctor.apps(VAULT)['apps']   # CLI presence alone does not select an app.
with mock.patch.object(doctor, '_runnable', return_value=True), mock.patch.object(doctor, '_probe', return_value=None):
    args = ['--harness', 'kiro', '--harness', 'claude', '--no-fork']
    assert 'app_status' not in json.loads(output(S.main, *args))
    applied = json.loads(output(S.main, *args, '--apply'))
    status = applied['app_status']
    assert not status['complete'] and [r['app'] for r in status['apps']] == ['kiro','claude'], status
    assert all(r['status']=='verify' for r in status['apps']), status
    assert 'do-not-print' not in str(status)
    before = {p:p.read_bytes() for p in (root/app_selection.FILE, claude_home/'settings.json')}
    fresh = json.loads(output(cli.main, 'doctor', '--apps', '--json'))
    assert status == fresh, (status, fresh)
    assert status['text'] == output(cli.main, 'doctor', '--apps')
    assert status['text'].splitlines()[0] == 'OSK app status · 2 apps · Check in a new chat'
    report = json.loads(output(cli.main, 'doctor', '--apps','ko','--current-app','kiro','--json'))
    assert report['text'].count('이 대화') == 1 and report['text'].count('osk 활성화 확인') == 1, report
    assert 'Kiro IDE (이 대화)' in report['text'] and '강력 권장' not in report['text']
    assert report['needs_attention'] == 2
    assert report['text'].splitlines()[0] == 'OSK 사용 현황 · 사용 앱 2개 · 새 대화 확인 필요'
    assert all(p.read_bytes()==original for p,original in before.items())
    assert all(c[1:3] != ['auth','login'] for c in calls())
    with mock.patch.object(doctor,'_engine',return_value=[]), mock.patch.object(doctor,'_vault',return_value=[]):
        full = doctor.report(VAULT)
        assert full['app_status'] == doctor.apps(VAULT)

    # Setup seeds an automatic language, but a read and a later install never change a fixed one.
    from osk import display
    plan = json.loads(output(S.main, *args, '--language', 'ko'))
    assert plan['display_language'] == 'ko' and not (root/display.FILE).exists()
    installed = json.loads(output(S.main, *args, '--language', 'ko', '--apply'))
    assert 'OSK 사용 현황' in installed['app_status']['text']
    assert json.loads(output(cli.main, 'display'))['mode'] == 'auto'
    assert 'OSK app status' in output(cli.main, 'doctor', '--apps', 'en')
    assert 'OSK 사용 현황' in output(cli.main, 'doctor', '--apps')
    assert json.loads(output(cli.main, 'display', '--language', 'en'))['mode'] == 'fixed'
    installed = json.loads(output(S.main, *args, '--language', 'ko', '--apply'))
    assert 'OSK app status' in installed['app_status']['text']
    assert not json.loads(output(cli.main, 'display', '--language', 'auto'))['language']
    changed = json.loads(output(cli.main, 'display', '--app', 'kiro', '--folder-tip', 'off'))
    assert not changed['folder_tips']['kiro']['shown']
    assert json.loads(output(cli.main, 'display', '--app', 'kiro', '--folder-tip', 'auto'))['folder_tips']['kiro']['shown']
''')

    def test_app_status_rechecks_login_after_a_completed_verification(self):
        self.check_case(r'''
from osk import conversation_state, doctor, worker_preflight
from osk.harness import activation as A
fake_clis()
baseline()
result, code = S.run(VAULT, only=['claude'], apply=True)
assert code == 0, result
sid = 'verified'
path = conversation_state.state_path(VAULT, 'claude', sid)
chat = conversation_state.load_state(VAULT, path, 'claude', sid)
chat.update(session='proj', prompt_count=1, rounds=[{'completion':'completed'}])
conversation_state.save_state(path, chat)
A.started(VAULT, 'claude', sid, 'proj', 'code', {})
A.prompted(VAULT, 'claude', sid, 'proj', 0, 1, True)
assert A.called(VAULT, 'claude', 'proj', 'code')
A.stopped(VAULT, 'claude', sid, 'proj')
def check(auth):
    version = subprocess.CompletedProcess([], 0, '2.1.3', '')
    with mock.patch.object(doctor, '_runnable', return_value=True), mock.patch.object(doctor, '_probe', return_value=None), \
         mock.patch.object(worker_preflight, 'subscription_env', return_value={'CLAUDE_CONFIG_DIR':str(claude_home)}), \
         mock.patch.object(worker_preflight, 'cli_query', side_effect=[version, auth]):
        return doctor.apps(VAULT)
out = check(subprocess.CompletedProcess([], 1, '{"loggedIn":false}', ''))
assert out['warnings'] == 1 and out['apps'][0]['recommended'] == 'login', out
out = check(subprocess.CompletedProcess([], 1, 'unavailable', ''))
assert out['apps'][0]['status'] == 'fork_unknown' and out['apps'][0]['recommended'] == 'check', out
signed_in = '{"loggedIn":true,"authMethod":"claude.ai","subscriptionType":"pro"}'
out = check(subprocess.CompletedProcess([], 0, signed_in, ''))
assert out['complete'] and out['warnings'] == 0 and not out['apps'][0]['recommended'], out
''')

    def test_app_status_warns_instead_of_claiming_fork_is_ready(self):
        self.check_case(r'''
from osk import app_selection, app_status
def host(name):
    return dict(harness=name, registered=True, config_unreadable=False, seen=True, codex_registration={},
                activation=dict(state='active', trust_unknown=False, mcp_attributed=True), fork_issue=None)
claude, codex = host('claude'), host('codex')
hosts = [claude, codex, host('kiro'), host('antigravity')]
codex.update(codex_apps={'codex-desktop':codex['activation']}, fork_issue=None)
claude['fork_issue']='login'
selected = ['codex-desktop','claude','antigravity','kiro']
app_selection.apply(VAULT, None, selected)
def status():
    return app_status.build(VAULT, hosts)
out = status()
assert [r['app'] for r in out['apps']] == selected
assert (out['connected'],out['warnings'],out['needs_attention'],out['complete']) == (3,1,0,False)
ko = app_status.text(out,'ko')
assert 'Claude Code — [경고] fork 연결 안 됨' in ko and 'Claude Code — 연결됨' not in ko
assert ko.count('로그인') == 1 and '강력 권장' in ko and '모두 연결됨' not in ko
assert '기억 정리' not in ko and 'Kiro IDE — 연결됨' in ko and 'Codex Desktop — 연결됨' in ko
assert 'All 4 apps connected' not in app_status.text(out)
for issue,action in [('install','install'),('configure','configure'),('check','check'),('disabled',None)]:
    claude['fork_issue']=issue
    row = status()['apps'][1]
    assert row['status']=='fork_disconnected' and row['recommended']==action, row
claude['fork_issue']='unknown'
assert status()['apps'][1]['status']=='fork_unknown'
claude['fork_issue']=None
assert status()['complete'] and '사용 앱 4개 모두 연결됨' in app_status.text(status(),'ko')
assert len(status()['apps'])==4 and 'All 4 apps connected' in app_status.text(status())
claude['fork_issue']='login'
for state,expected in [('mcp_only','capture'),('partial','capture'),('hooks_only','connect'),
                       ('unused','connect'),('untrusted','trust'),('pending','verify')]:
    claude['activation']['state']=state
    row=status()['apps'][1]
    assert row['status']==expected and row['required']==expected and row['recommended']=='login', row
    assert not status()['complete'] and status()['warnings']==0
    assert '강력 권장' in app_status.text(status(),'ko') and '필수' in app_status.text(status(),'ko')
claude['config_unreadable']=True
assert status()['apps'][1]['status']=='unknown'
''')

    def test_app_status_does_not_borrow_the_other_codex_verification(self):
        self.check_case(r'''
from osk import app_selection, app_status
active = dict(state='active', trust_unknown=False, mcp_attributed=True, checks={'mcp':True})
host = dict(harness='codex', activation=active, codex_apps={}, codex_registration=dict(active, state='pending'), fork_issue='login',
            registered=True, config_unreadable=False, seen=True)
def status():
    return app_status.build(VAULT,[host])
assert status()['apps'][0]['status']=='unknown'
host['codex_apps']={'codex-desktop':active}
assert status()['apps'][0]['app']=='codex-desktop' and status()['apps'][0]['recommended']=='login'
apps = ['codex-cli','codex-desktop']
app_selection.apply(VAULT,None,apps)
assert [r['status'] for r in status()['apps']]==['verify','fork_disconnected']
host['activation'] = dict(active, state='partial')
assert status()['apps'][0]['status']=='verify', 'another app had a gap'
host['codex_apps']['codex-cli']=active
assert [r['status'] for r in status()['apps']]==['fork_disconnected','fork_disconnected']
app_selection.apply(VAULT,apps,['codex-desktop'])
assert [r['status'] for r in status()['apps']]==['fork_disconnected','fork_disconnected']
host['fork_issue']=None
assert status()['complete']
app_selection.apply(VAULT,['codex-desktop'],[])
host['registered']=False
assert not status()['apps'] and not status()['complete']
(root/app_selection.FILE).write_text('{',encoding='utf-8')
assert not status()['complete'] and status()['list_unreadable']
''')

    def test_interactive_selects_the_first_host_and_reports_verification(self):
        self.check_case(r'''
fake_clis()
baseline()
with mock.patch.object(sys.stdin, 'isatty', return_value=True), \
     mock.patch('builtins.input', side_effect=['codex', '', 'n', 'n']), mock.patch('builtins.print'):
    assert S.main(['--interactive']) == 1
assert not calls() and not (codex_home / 'hooks.json').exists()
assert S.app_selection.read(VAULT) is None
with mock.patch.object(sys.stdin, 'isatty', return_value=True), \
     mock.patch('builtins.input', side_effect=['codex', '', 'n', 'y']), mock.patch('builtins.print') as shown:
    assert S.main(['--interactive']) == 0
out = str(shown.call_args_list)
assert 'setup.py doctor --harness codex --verify' in out and 'awaiting verification of the first turn' in out, out
assert runs.evidence(VAULT, 'codex')['since'] and not runs.evidence(VAULT, 'claude')
assert {c[0] for c in calls()} == {'codex'}, calls()
assert S.app_selection.read(VAULT) == ['codex']
''')

    def test_without_a_cli_the_mcp_step_is_left_to_the_user(self):
        self.check_case(r'''
baseline()
os.environ['PATH'] = str(bin_dir)      # a real Codex CLI on the test machine must not be found
rep, code = S.run(VAULT, only=['codex'])
mcp = rep['hosts'][0]['mcp']
assert code == 0 and mcp['action'] == 'add' and 'run' not in mcp, mcp
assert mcp['manual'].startswith('codex mcp add osk-system -- '), mcp
assert mcp['manual'].endswith('--harness codex'), mcp
assert any(mcp['manual'] in step for step in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True, only=['codex'])
assert code == 0 and rep['ok'] and (codex_home / 'hooks.json').is_file() and not calls(), rep
# Unreadable settings are reported and left alone.
(codex_home / 'hooks.json').write_text('{broken', encoding='utf-8')
rep, code = S.run(VAULT, apply=True, only=['codex'])
assert code == 1 and not rep['ok'] and 'hooks' in rep['errors'][0], rep
assert (codex_home / 'hooks.json').read_text(encoding='utf-8') == '{broken'
''')

    def test_a_batch_file_cli_gets_a_command_line_cmd_reads(self):
        self.check_case(r'''
fake_clis()
baseline()
# npm installs the CLIs as `claude.cmd`/`codex.cmd`, like the fake ones here, and Windows runs a batch
# file through `cmd /c`. An unquoted `&` splits the command there: the CLI registers `C:/R`, and cmd
# tries to run `D/osk/...`.
odd = Path('C:/R&D/osk/.venv/Scripts/python.exe' if os.name == 'nt' else '/R&D/osk/.venv/bin/python')
with mock.patch.object(S, 'venv_python', lambda vault: odd):
    rep, code = S.run(VAULT, apply=True, only=['claude', 'codex'])
    assert code == 0 and rep['ok'], rep
    added = [c for c in calls() if c[1:3] == ['mcp', 'add']]
    assert [c[0] for c in added] == ['claude', 'codex'], calls()
    assert all(c[-4:] == [odd.as_posix(), server.as_posix(), '--harness', c[0]] for c in added), added
    rep, _ = S.run(VAULT, only=['claude', 'codex'])
    assert [h['mcp']['action'] for h in rep['hosts']] == ['keep', 'keep'], rep['hosts']
if os.name == 'nt':
    # cmd expands `%` and `!` even inside double quotes: the plan stops before anything runs or is written.
    state = lambda: (len(calls()), read(claude_home / '.claude.json'), (claude_home / 'settings.json').read_bytes())
    before = state()
    for bad in ('C:/100%/osk/python.exe', 'C:/Hi!/osk/python.exe'):
        with mock.patch.object(S, 'venv_python', lambda vault: Path(bad)):
            rep, code = S.run(VAULT, apply=True, only=['claude'])
        assert code == 1 and rep['applied'] is False, rep
        assert any('batch file' in e and '--harness' in e for e in rep['errors']), rep['errors']
    assert state() == before
    # Without a CLI on PATH the step is left to the user. PowerShell hands a `.cmd` CLI `C:/R&D/...`
    # unquoted, and npm's `.ps1`, which it prefers when scripts may run, `--%` as an argument (PR #116
    # review): the line must still reach the CLI the user installs afterwards.
    full, moved = os.environ['PATH'], Path('C:/R&D/moved/.venv/Scripts/python.exe')
    os.environ['PATH'] = str(bin_dir.parent)
    with mock.patch.object(S, 'venv_python', lambda vault: moved):
        rep, _ = S.run(VAULT, only=['claude'])
    os.environ['PATH'] = full
    manual = rep['hosts'][0]['mcp']['manual']
    r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                        '-Command', manual], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and calls()[-2:] == [
        ['claude', 'mcp', 'remove', '--scope', 'user', 'osk-system'],
        ['claude', 'mcp', 'add', '--scope', 'user', 'osk-system', '--', moved.as_posix(), server.as_posix(),
         '--harness', 'claude']], \
        (manual, r.stdout, r.stderr, calls()[-2:])
''')

    def test_baseline_requires_the_installed_attestation_even_when_a_tag_is_reused(self):
        self.check_case(r'''
fake_clis()
upstream = root.parent / 'official'
manifest = upstream / '_governance/_engine/scripts/publish-manifest.txt'
manifest.parent.mkdir(parents=True)
manifest.write_bytes(b'MAP _governance/ -> _governance/\n')
omitted = upstream / '.github/NOTICE'
omitted.parent.mkdir()
omitted.write_bytes(b'original')
def release():
    files = {p.relative_to(upstream).as_posix(): core.sha256_file(p) for p in (manifest, omitted)}
    data = (json.dumps({'version': 'v6.3.0', 'files': files}, indent=1) + '\n').encode()
    (upstream / 'release.json').write_bytes(data)
    return data
original = release()
archive = Vault.open(root.parent / 'installation')
local = archive.root / manifest.relative_to(upstream)
local.parent.mkdir(parents=True)
local.write_bytes(manifest.read_bytes())
(archive.root / '.git').mkdir()
att = archive.root / 'release.json'
att.write_bytes(original)
with (mock.patch.object(update_source, 'tag_exists', return_value=True),
      mock.patch.object(update_source, 'fetch_git', return_value=upstream) as fetch):
    # Installation archives omit .github but retain its entry in release.json.
    plan = S._baseline(archive, False)
    assert plan['state'] == 'record' and plan['attestation'] == core.sha256_bytes(original), plan
    omitted.write_bytes(b'other contents under the same tag')
    other = release()
    rep, code = S.run(archive, only=['claude'], apply=True)
    assert code == 1 and 'release.json' in rep['baseline']['error'], rep
    assert not update_state.has_history(archive) and not calls() and not (claude_home / 'settings.json').exists()
    omitted.write_bytes(b'original')
    release()
    att.write_bytes(other)
    assert not S._record_baseline(archive, plan)['ok'] and not update_state.has_history(archive)
    # A change during the updater's re-fetch must also invalidate the reviewed plan.
    att.write_bytes(original)
    def changed_during_fetch(*args):
        att.write_bytes(other)
        return upstream
    with mock.patch.object(update_source, 'fetch_git', side_effect=changed_during_fetch):
        assert not S._record_baseline(archive, plan)['ok'] and not update_state.has_history(archive)
    att.write_bytes(original.replace(b'\n', b'\r\n'))
    fetch.reset_mock()
    plan = S._baseline(archive, False)
    assert plan['state'] == 'record' and plan['attestation'] == core.sha256_bytes(original), plan
    result = S._record_baseline(archive, plan)
    assert fetch.call_count == 2, fetch.call_count  # preview once, then verify under the update lock
    assert result['ok'] and update_state.current_version(archive) == 'v6.3.0', result
    assert core.ledger_read(update_state.journal_path(archive))[-1]['attest'] == core.sha256_bytes(original)
''')

    def test_the_baseline_is_bound_to_the_update_plan(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
(root / 'release.json').write_text(json.dumps({'version': 'v4.0.0', 'files': {}}), encoding='utf-8')
ticket = core.local_lock_path(update.CONFIRMATION, VAULT.root)
ticket.write_bytes(b'unrelated pending update')
state, applied = {'id': 'r1'}, []
def fake_run(vault, source=None, ref=None, bundle=None, apply=False, adopt=False, baseline_review_id=None):
    # The updater's own gate: under its lock it plans again and applies only the confirmed plan.
    # A pending drift lands on the next call, whether a plan or that locked re-plan.
    if 'drift' in state:
        state['id'] = state.pop('drift')
    plan = {'ok': True, 'approval_reasons': state.get('reasons', []),
            'version': ref, 'origin': {'kind': 'official'}, 'attestation': core.sha256_file(root / 'release.json'),
            'review_id': state['id'], 'files': 133, 'rebaseline': ['a'], 'add': [], 'update': [],
            'conflict': [], 'governance': {'protect': 'establish'}}
    if not apply:
        return plan
    if baseline_review_id != plan['review_id']:
        raise update_state.UpdateError('The plan changed after confirmation')
    applied.append(plan['review_id'])
    baseline()
    return {'ok': True, 'governance_protected': 'established'}
record = S._record_baseline
def drifting(vault, b):
    state['drift'] = 'r2'
    return record(vault, b)
with mock.patch.object(S.update, 'run', fake_run):
    for reasons in (['pending'], ['unattested'], ['custom_source'], None):
        state['reasons'] = reasons
        rep, code = S.run(VAULT, apply=True, only=['claude'])
        assert code == 1 and rep['baseline']['approval_reasons'] == reasons and not calls(), rep
    state.pop('reasons')
    # A changed release plan aborts the entire installation before touching host files.
    with mock.patch.object(S, '_record_baseline', drifting):
        rep, code = S.run(VAULT, apply=True, only=['claude'])
    step = rep['steps'][0]
    assert code == 1 and step['step'] == 'baseline' and not step['ok'] and 'changed after confirmation' in step['error'], rep
    assert not applied and update_state.current_version(VAULT) is None
    assert not calls() and not (claude_home / 'settings.json').exists() and not rep['applied']
    assert ticket.read_bytes() == b'unrelated pending update'
    # A stable release plan is applied by one setup invocation.
    rep, _ = S.run(VAULT, only=['claude'])
    b = rep['baseline']
    assert (b['state'], b['version'], b['review_id'], b['governance']) == ('record', 'v4.0.0', 'r2', 'establish'), b
    assert any('update.jsonl' in step for step in rep['human']), rep['human']
    assert not Fake.rows and rep['schedule']['task']['action'] == 'add'
    assert rep['schedule']['at'] == '09:00' and rep['schedule']['command']['harness'] == 'claude'
    assert '--no-schedule' in S.text(rep) and '--uninstall --schedule' in S.text(rep)
    rep, code = S.run(VAULT, apply=True, only=['claude'])
    step = rep['steps'][0]
    assert code == 0 and step == {'step': 'baseline', 'ok': True, 'current': 'v4.0.0',
                                  'governance_protected': 'established'}, rep
    assert applied == ['r2'], applied
    assert len(Fake.rows) == 1 and '09:00' in S.text(rep), rep
    assert ticket.read_bytes() == b'unrelated pending update'
# Once recorded, the baseline is not planned again.
rep, _ = S.run(VAULT, only=['claude'])
assert rep['baseline'] == {'state': 'recorded', 'current': 'v4.0.0'}, rep['baseline']
assert 'schedule' not in rep
# An additional device has the same committed baseline but no local app selection.
Fake.rows.clear()
(root / S.app_selection.FILE).unlink()
rep, code = S.run(VAULT, only=['claude'], apply=True)
assert code == 0 and not Fake.rows and 'schedule' not in rep, rep
''')

    def test_first_daily_opt_out_and_wizard(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
fresh = {'state':'record', 'version':'v7.3.0', 'files':1}
with mock.patch.object(S, '_baseline', return_value=fresh), \
     mock.patch.object(S, '_record_baseline', return_value={'ok':True}), \
     mock.patch.object(sys.stdin, 'isatty', return_value=True), mock.patch('builtins.print') as shown:
    with mock.patch('builtins.input', side_effect=['off', 'n', 'n']):
        assert S.main(['--interactive', '--harness', 'claude']) == 1
    assert 'disabled' in str(shown.call_args_list).lower() and not Fake.rows
    with mock.patch('builtins.input', side_effect=['', 'n', '', '', 'y']):
        assert S.main(['--interactive', '--harness', 'claude']) == 0
    assert len(Fake.rows) == 1 and '09:00' in str(shown.call_args_list)
''')

    def test_no_schedule_preserves_fork_and_stays_off_on_reinstall(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
def record(*args):
    baseline()
    return {'ok':True}
with mock.patch.object(S, '_baseline', return_value={'state':'record'}), \
     mock.patch.object(S, '_record_baseline', record):
    assert S.main(['--harness','claude','--no-schedule','--apply']) == 0
assert not Fake.rows and not (root/'.osk'/'growth-command.json').exists()
from osk import review_runner
assert review_runner.status(VAULT)['role']=='owner'
assert read(root/'.osk'/'response-growth.json')['claude']
assert S.run(VAULT, apply=True, only=['claude'])[1] == 0 and not Fake.rows
''')

    def test_first_daily_unavailable_keeps_app_install_and_explicit_errors(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
with mock.patch.object(S, '_baseline', return_value={'state':'record'}), \
     mock.patch.object(S, '_record_baseline', return_value={'ok':True}):
    with mock.patch.object(services, 'backend', return_value=None):
        p = S.plan(VAULT, only=['claude'])
        assert p['ok'] and 'service manager' in p['schedule']['skipped'], p
        assert not S.plan(VAULT, only=['claude'], schedule='claude')['ok']
    # Claude is on PATH but was not selected for this install. Codex is unavailable.
    with mock.patch.object(S, '_native_cli', return_value=None):
        rep, code = S.run(VAULT, only=['codex-cli'], apply=True)
    assert code == 0 and 'not registered' in S.text(rep) and '--schedule' in S.text(rep), rep
    assert S.app_selection.read(VAULT) == ['codex-cli'] and not Fake.rows
    assert not (root/'.osk'/'growth-command.json').exists()
''')

    def test_first_daily_reuses_existing_command_and_keeps_explicit_time(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
path = root / '.osk' / 'growth-command.json'
path.parent.mkdir(exist_ok=True)
import shutil
content = json.dumps([shutil.which('codex'),'exec','-'])
path.write_text(content, encoding='utf-8')
with mock.patch.object(S, '_baseline', return_value={'state':'record'}), \
     mock.patch.object(S, '_record_baseline', return_value={'ok':True}):
    plan = S.plan(VAULT, only=['codex-cli'])
    assert plan['schedule']['command']['action'] == 'keep' and not Fake.rows
    assert plan['schedule']['command_files'] == [str(path)]
    assert 'claude_command' not in plan['schedule']
    result, code = S.run(VAULT, only=['codex-cli'], apply=True, at='07:15')
    assert code == 0 and len(Fake.rows) == 1 and '07:15' in S.text(result), result
    assert not (path.parent/'growth-command-claude.json').exists()
    assert path.read_text(encoding='utf-8') == content
    baseline()
    before = Fake.rows.copy()
    assert S.run(VAULT, only=['codex-cli'], apply=True, no_schedule=True)[1] == 0
    assert Fake.rows == before
''')

    def test_first_daily_missing_or_invalid_command_is_not_an_install_error(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
path = root / '.osk' / 'growth-command.json'
path.parent.mkdir(exist_ok=True)
with mock.patch.object(S, '_baseline', return_value={'state':'record'}):
    with mock.patch.object(S, '_native_cli', return_value=None):
        p = S.plan(VAULT, only=['claude'])
        assert p['ok'] and 'CLI' in p['schedule']['skipped'] and not path.exists()
    p = S.plan(VAULT, only=['claude'], fork=False)
    assert p['schedule']['command']['harness'] == 'claude' and p['fork']['enabled'] is False
    assert not S.plan(VAULT, only=['claude'], at='29:30')['ok']
    for invalid in ('{', '{}', '[null]', '[]'):
        path.write_text(invalid, encoding='utf-8')
        p = S.plan(VAULT, only=['claude'])
        assert p['ok'] and p['schedule']['skipped'] and not Fake.rows, p
        assert not S.plan(VAULT, only=['claude'], schedule='')['ok']
        assert path.read_text(encoding='utf-8') == invalid
''')

    def test_daily_codex_standalone_and_user_settings(self):
        self.check_case(FAKE_SERVICES + r'''
import tomllib
fake_clis()
native_codex()
with mock.patch.object(S, '_baseline', return_value={'state':'record'}):
    for apps in (['codex-desktop'], ['claude', 'codex-cli']):
        p = S.plan(VAULT, only=apps, fork=False)
        daily = p['schedule']
        assert len(daily['command_files']) == 1 and not Fake.rows, daily
        argv = daily['command']['argv']
        assert argv[1:4] == ['exec','--json','--ignore-user-config'] and argv[-1] == '-'
        assert argv[argv.index('--model')+1] == 'gpt-6.2-sol'
        assert harness.get('codex').subscription_only(argv)
        cfg = tomllib.loads(chr(10).join(v for k,v in zip(argv,argv[1:]) if k == '-c'))
        assert cfg['model_reasoning_effort'] == 'high' and cfg['approval_policy'] == 'on-request'
        assert cfg['forced_login_method'] == 'chatgpt' and cfg['sandbox_mode'] == 'read-only'
        assert cfg['hooks'] == S.worker_preflight.CODEX_FORK_HOOKS
        mcp, = cfg['mcp_servers'].values()
        assert mcp['args'] == [server.as_posix()] and mcp['env']['OSK_VAULT_ROOT'] == root.as_posix()
    (codex_home/'config.toml').write_text('model="my-model"\nmodel_reasoning_effort="medium"\n', encoding='utf-8')
    argv = S.plan(VAULT, only=['codex'])['schedule']['command']['argv']
    assert 'my-model' in argv and 'model_reasoning_effort="medium"' in argv
    assert not (root/'.osk'/'growth-command.json').exists()
''')

    def test_daily_usage_choice_and_per_app_overrides(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
native_codex()
os.environ.pop('CLAUDE_CODE_EFFORT_LEVEL', None)
os.environ.pop('ANTHROPIC_MODEL', None)
baseline()
# The chosen effort goes into the worker's own env. `--effort` would lose to the user's variable.
def chosen(argv):
    assert '--effort' not in argv and argv[-2] == '--model'
    return argv[-1], json.loads(argv[argv.index('--settings')+1])['env']['CLAUDE_CODE_EFFORT_LEVEL']
plan = S.plan(VAULT, schedule='auto')['schedule']
assert len(plan['command_files']) == 2 and not Fake.rows
assert chosen(plan['claude_command']['argv']) == ('claude-sonnet-5-6','xhigh')
(claude_home/'settings.json').write_text('{"model":"sonnet[1m]","effortLevel":"low","ultracode":true}', encoding='utf-8')
argv = S.plan(VAULT, schedule='claude')['schedule']['command']['argv']
assert chosen(argv) == ('sonnet[1m]','low')
(claude_home/'settings.json').write_text('{"env":{"CLAUDE_CODE_EFFORT_LEVEL":"high"},"ultracode":true}', encoding='utf-8')
assert chosen(S.plan(VAULT, schedule='claude')['schedule']['command']['argv'])[1] == 'high'
argv = S.plan(VAULT, schedule='claude', reviews={'claude':('sonnet','low')})['schedule']['command']['argv']
assert chosen(argv) == ('sonnet','low') and harness.get('claude').subscription_only(argv)
assert json.loads(argv[argv.index('--settings')+1])['ultracode'] is False
assert read(claude_home/'settings.json')['ultracode'] is True
assert not S.plan(VAULT, schedule='claude', reviews={'codex':('other','low')})['ok']
assert not S.plan(VAULT, schedule='codex', reviews={'codex':('other','bad')})['ok']
assert S.main(['--apply','--schedule','auto','--codex-review','mine','medium',
               '--claude-review','opus','high']) == 0
primary = root/'.osk'/'growth-command.json'
assert 'mine' in read(primary) and 'model_reasoning_effort="medium"' in read(primary)
assert chosen(read(primary.with_name('growth-command-claude.json'))) == ('opus','high')
assert len(S.plan(VAULT, schedule='codex')['schedule']['command_files']) == 1
assert not S.plan(VAULT, schedule='claude')['ok']
assert not S.plan(VAULT, schedule='codex', reviews={'codex':('replace','high')})['ok']
assert 'mine' in read(primary)
''')

    def test_daily_wizard_accepts_review_settings(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
baseline()
with mock.patch.object(sys.stdin, 'isatty', return_value=True), \
     mock.patch('builtins.input', side_effect=['claude','n','sonnet','medium','y']), mock.patch('builtins.print'):
    assert S.main(['--interactive','--harness','claude','--harness','codex-cli']) == 0
argv = read(root/'.osk'/'growth-command.json')
assert argv[-2:] == ['--model','sonnet'] and '"CLAUDE_CODE_EFFORT_LEVEL":"medium"' in argv[argv.index('--settings')+1]
''')

    def test_first_daily_uses_claude_when_codex_cannot_run(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
check = S.worker_process.check_command
def refuse(vault, argv, **kw):
    # As with an npm codex.cmd on Windows, whose arguments cmd.exe would change.
    if 'exec' in argv: return {'ok':False, 'executable':argv[0], 'violations':['use the native CLI']}
    return check(vault, argv, **kw)
with mock.patch.object(S, '_baseline', return_value={'state':'record'}), \
     mock.patch.object(S.worker_process, 'check_command', refuse):
    p = S.plan(VAULT, only=['claude','codex-cli'])
    assert p['schedule']['command']['harness'] == 'claude' and len(p['schedule']['command_files']) == 1, p['schedule']
    assert 'because Codex is unavailable' in S.text(S.report(p)) and 'native CLI' in S.text(S.report(p))
    only = S.plan(VAULT, only=['codex-cli'])
    assert only['ok'] and 'native CLI' in only['schedule']['skipped'] and 'claude' not in str(only['schedule'])
    assert not S.plan(VAULT, only=['claude','codex-cli'], schedule='codex')['ok']
''')

    def test_failed_registration_explains_how_to_retry(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
def record(*args):
    baseline()
    return {'ok':True}
def install(**options):
    with mock.patch.object(Fake, 'install', side_effect=OSError('Access is denied')):
        return S.run(VAULT, only=['claude'], apply=True, **options)
with mock.patch.object(S, '_baseline', return_value={'state':'record'}), mock.patch.object(S, '_record_baseline', record):
    rep, code = install()
said = S.text(rep)
# The user did not ask for the default, so the app install stands. The next install is no longer the first.
assert code == 0 and rep['ok'] and not Fake.rows and S.app_selection.read(VAULT) == ['claude'], said
assert 'not registered — OSError: Access is denied' in said and '--schedule claude' in said, said
assert 'at 09:00 local time' not in said, said
rep, code = install(schedule='claude')
assert code == 1 and not rep['ok'] and 'not registered' in S.text(rep), S.text(rep)
rep, code = S.run(VAULT, only=['claude'], apply=True, schedule='claude')
assert code == 0 and len(Fake.rows) == 1 and 'not registered' not in S.text(rep), S.text(rep)
''')

    def test_reregistering_one_subscription_says_the_fallback_goes(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
native_codex()
baseline()
assert S.run(VAULT, apply=True, schedule='auto')[1] == 0
said = lambda **k: S.text(S.report(S.plan(VAULT, **k)))
assert 'Use --schedule auto to keep both' in said(schedule='', at='07:00')
assert 'to keep both' not in said(schedule='auto', at='07:00')
assert S.run(VAULT, apply=True, schedule='codex')[1] == 0
assert 'to keep both' not in said(schedule='codex', at='07:00')     # already gone
''')

    def test_a_confirmed_plan_merges_into_the_newest_settings(self):
        self.check_case(r'''
fake_clis()
baseline()
settings = claude_home / 'settings.json'
settings.write_text(json.dumps({'hooks': {}}), encoding='utf-8')
p = S.plan(VAULT, ['claude'])
# While the user reads the plan, another tool tightens the settings (PR #106 review).
guard = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo guard'}]}
settings.write_text(json.dumps({'permissions': {'deny': ['Bash(rm:*)']}, 'hooks': {'PreToolUse': [guard]}}),
                    encoding='utf-8')
res = S._apply(VAULT, p)
kept = read(settings)
assert res['ok'] and kept['permissions'] == {'deny': ['Bash(rm:*)']}, (res, kept)
assert kept['hooks']['PreToolUse'] == [guard], kept
assert all(len(osk_entries(kept, e)) == 1 for e in base.SCRIPTS), kept
# If what the plan would change changed after the plan, nothing is written or run: here
# the osk hook appeared by hand, and another vault took the MCP name.
S.run(VAULT, apply=True, uninstall=True, only=['claude'])
S.run(VAULT, apply=True, uninstall=True, only=['claude'])
p = S.plan(VAULT, ['claude'])
start = harness.get('claude').hook_group('start', S._command(VAULT, harness.get('claude'), 'start'))
settings.write_text(json.dumps({'hooks': {'SessionStart': [start]}}), encoding='utf-8')
(claude_home / '.claude.json').write_text(json.dumps({'mcpServers': {'osk-system': {
    'command': py, 'args': ['/elsewhere/_governance/_engine/mcp_server.py']}}}), encoding='utf-8')
before, ran = settings.read_bytes(), len(calls())
res = S._apply(VAULT, p)
steps = {s['step']: s for s in res['steps']}
assert not res['ok'] and 'Re-plan setup' in steps['claude hooks']['error'], res
assert 'Re-plan setup' in steps['claude mcp']['error'] and len(calls()) == ran, (res, calls()[ran:])
assert settings.read_bytes() == before
''')

    def test_mcp_ownership_is_judged_in_the_file_the_cli_changes(self):
        self.check_case(r'''
fake_clis()
baseline()
elsewhere = '/elsewhere/_governance/_engine/mcp_server.py'
# The CLI changes $CLAUDE_CONFIG_DIR/.claude.json; ~/.claude.json holds an older entry of this
# vault (PR #106 review). Uninstall must not remove the other vault's current entry.
(home / '.claude.json').write_text(json.dumps({'mcpServers': {'osk-system': {
    'command': vpy.as_posix(), 'args': [server.as_posix()]}}}), encoding='utf-8')
(claude_home / '.claude.json').write_text(json.dumps({'mcpServers': {'osk-system': {
    'command': py, 'args': [elsewhere]}}}), encoding='utf-8')
rep, _ = S.run(VAULT, uninstall=True, only=['claude'])
mcp = rep['hosts'][0]['mcp']
assert mcp['action'] == 'absent' and 'run' not in mcp and 'manual' not in mcp, mcp
assert any(str(home / '.claude.json') in n for n in mcp['notes']), mcp
assert mcp['file'] == str(claude_home / '.claude.json'), mcp
# Installing replaces the other vault's entry only as a confirmed, named step.
rep, _ = S.run(VAULT, only=['claude'])
mcp = rep['hosts'][0]['mcp']
assert mcp['action'] == 'replace' and elsewhere in mcp['replaces'][0], mcp
# If a third vault took the name after the plan, the confirmed commands are the same but the
# entry they would remove is not: nothing runs (PR #114 review).
p = S.plan(VAULT, ['claude'])
third = '/third/_governance/_engine/mcp_server.py'
(claude_home / '.claude.json').write_text(json.dumps({'mcpServers': {'osk-system': {
    'command': py, 'args': [third]}}}), encoding='utf-8')
ran = len(calls())
res = S._apply(VAULT, p)
steps = {s['step']: s for s in res['steps']}
assert not res['ok'] and 'Re-plan setup' in steps['claude mcp']['error'] and len(calls()) == ran, (res, calls()[ran:])
assert read(claude_home / '.claude.json')['mcpServers']['osk-system']['args'] == [third]
''')

    def test_the_bootstrap_prepares_nothing_for_a_plan_and_hands_over_to_the_engine(self):
        self.check_case(r'''
import venv
baseline()
boot = Path(S.__file__).resolve().parents[1] / 'scripts' / 'setup.py'
def run_boot(*args):
    r = subprocess.run([py, str(boot), *args], capture_output=True, timeout=240, cwd=str(root))
    return r.returncode, r.stdout.decode('utf-8'), r.stderr.decode('utf-8', 'replace')
code, out, err = run_boot()
rep = json.loads(out)
assert code == 0 and rep['state'] == 'missing' and not (root / '.venv').exists(), (out, err)
assert 'install immediately' in rep['next'] and '--interactive' in rep['next'], rep
code, out, err = run_boot('--harness', 'claude', '--hooks-only', '--apply')
assert code == 1 and json.loads(out)['state'] == 'missing' and not (root / '.venv').exists(), (out, err)
# A venv that can import the server's packages is used as it is.
venv.EnvBuilder(system_site_packages=True, with_pip=False).create(root / '.venv')
if sys.prefix != sys.base_prefix:
    # Run from a venv, the new venv's "system" packages are the base install's, not this venv's
    # (where the server's packages are) — point it at ours, as CI's plain interpreter does.
    import site
    lib = next((root / '.venv').glob('Lib/site-packages' if os.name == 'nt' else 'lib/python*/site-packages'))
    (lib / 'osk-test-parent.pth').write_text(chr(10).join(site.getsitepackages()) + chr(10), encoding='utf-8')
code, out, err = run_boot()
rep = json.loads(out)
assert code == 0 and rep['python'] == str(vpy) and rep['root'] == str(root), (out, err)
# An installed legacy vault can still run doctor and hooks-only before normal setup stages a receipt.
import shutil
shutil.copytree(boot.parents[1], engine, dirs_exist_ok=True, ignore=shutil.ignore_patterns('tests', '__pycache__'))
boot = engine / 'scripts/setup.py'
code, out, err = run_boot('doctor', '--json')
assert code == 0 and 'hosts' in json.loads(out), (out, err)
code, out, err = run_boot('--harness', 'claude', '--hooks-only')
assert code == 0 and json.loads(out)['changes'] and not (claude_home / 'settings.json').exists(), (out, err)
code, out, err = run_boot('--harness', 'claude', '--hooks-only', '--apply')
assert code == 0 and json.loads(out)['applied'] and (claude_home / 'settings.json').is_file(), (out, err)
assert not (root / '.osk/active-env.json').exists()
''')

    def test_hooks_only_preserves_other_files_trust_custom_hooks_and_fork_opt_out(self):
        self.check_case(r'''
fake_clis()
fork = root / '.osk' / 'response-growth.json'
fork.parent.mkdir(exist_ok=True)
fork.write_bytes(b'{"codex":null, "claude":false}')
ticket = core.local_lock_path(S.TICKET, root)
ticket.write_bytes(b'pending other plan')
config = codex_home / 'config.toml'
codex = harness.get('codex')
config.write_text(f"""
[mcp_servers.osk-system]
command = {json.dumps(vpy.as_posix())}
args = [{json.dumps(server.as_posix())}, "--harness", "codex"]
[hooks.state."existing"]
trusted_hash = "untouched"
[[hooks.SessionStart]]
matcher = "startup"
[[hooks.SessionStart.hooks]]
type = "command"
command = {json.dumps(S._command(VAULT, codex, 'start'))}
""", encoding='utf-8')
path = codex_home / 'hooks.json'
group = codex.hook_group('input', S._command(VAULT, codex, 'input'))
group['hooks'][0].update(timeout=90, statusMessage='keep my message')
other = {'hooks': [{'type': 'command', 'command': 'echo unrelated'}]}
settings = {'hooks': {'UserPromptSubmit': [group], 'Stop': [other]}, 'misc': 'not-for-output'}
path.write_text(json.dumps(settings), encoding='utf-8')
before = {p: p.read_bytes() for p in (fork, ticket, config, path)}
args = dict(only=['codex'], hooks_only=True)
with mock.patch.object(base, 'read_config', wraps=base.read_config) as read_config:
    rep, code = S.run(VAULT, **args)
assert [c.args[0] for c in read_config.call_args_list] == [config], read_config.call_args_list
assert code == 0 and rep['changes'] and not rep['applied'] and 'not-for-output' not in str(rep), rep
assert rep['hosts'][0]['hooks']['events'] == {'SessionStart':'keep','UserPromptSubmit':'keep','Stop':'add'}, rep
assert 'fork' in S.text(rep) and 'Existing matchers are unchanged' in S.text(rep), rep
assert all(p.read_bytes() == b for p,b in before.items()) and not runs.evidence(VAULT, 'codex')
rep, code = S.run(VAULT, apply=True, **args)
assert code == 0 and rep['applied'] and not rep.get('approval_required') and '/hooks' in S.text(rep), rep
assert 'doctor --harness codex --verify' in S.text(rep) and 'not-for-output' not in str(rep), rep
assert [Path(f).read_bytes() for f in rep['backups']] == [before.pop(path)]
now = read(path)
assert now['hooks']['Stop'].pop() == codex.hook_group('stop', S._command(VAULT, codex, 'stop'))
assert now == settings, now
assert all(p.read_bytes() == b for p,b in before.items()) and not calls()
assert not (claude_home / 'settings.json').exists() and not update_state.journal_path(VAULT).exists()
since = runs.evidence(VAULT, 'codex')['since']
rep, code = S.run(VAULT, apply=True, **args)
assert code == 0 and not rep['applied'] and not rep['changes'] and not rep['backups'], rep
assert runs.evidence(VAULT, 'codex')['since'] == since
''')

    def test_opencode_gets_its_own_plugin_folder_and_its_config_stays_as_it_was(self):
        self.check_case(r'''
from osk import app_selection
fake_clis()
baseline()
config = home / '.config' / 'opencode'
plugins = config / 'plugins'
plugins.mkdir(parents=True)
theirs = {config / 'opencode.jsonc': '{\\n  // mine\\n  "mcp": {"osk-system": {"type": "local", "command": ["old"], "enabled": true},},\\n}\\n',
          plugins / 'mine.ts': 'export default { id: "mine", setup() {} }\\n'}
for path, text in theirs.items():
    path.write_bytes(text.encode('utf-8'))
def untouched():
    return all(path.read_bytes() == text.encode('utf-8') for path, text in theirs.items())
folder = plugins / 'osk-system'
index, hooks, mcp = folder / 'index.js', folder / 'hooks.json', folder / 'mcp.json'
assert 'opencode' in [a.name for a in S.hosts()]
rep, code = S.run(VAULT, only=['opencode'])
o = rep['hosts'][0]
assert (o['mcp']['action'], o['hooks']['loader']) == ('add', {'file': str(index), 'action': 'add'}), o
assert set(o['hooks']['events'].values()) == {'add'} and not folder.exists(), 'a preview writes nothing'
rep, code = S.run(VAULT, apply=True, only=['opencode'])
assert code == 0 and rep['ok'] and untouched(), rep
assert read(mcp)['servers']['osk-system'] == {'type': 'local', 'codemode': False,
    'command': [vpy.as_posix(), server.as_posix(), '--harness', 'opencode']}, read(mcp)
for event in ('start', 'input', 'stop'):
    assert len(osk_entries(read(hooks), event)) == 1, read(hooks)
assert (hooks_dir / 'opencode_plugin.js').resolve().as_uri() in index.read_text(encoding='utf-8')
assert app_selection.read(VAULT) == ['opencode']
rep, _ = S.run(VAULT, only=['opencode'])
o = rep['hosts'][0]
assert not rep['changes'] and (o['mcp']['action'], o['hooks']['loader']['action']) == ('keep', 'keep'), rep
# The plugin file alone, lost or left by an older engine, is put back.
for broken in (index.unlink, lambda: index.write_text('// older', encoding='utf-8')):
    broken()
    rep, code = S.run(VAULT, apply=True, only=['opencode'])
    assert code == 0 and 'opencode_plugin.js' in index.read_text(encoding='utf-8'), rep
    assert len(osk_entries(read(hooks), 'stop')) == 1, 'the hooks were registered twice'
# Another vault's hook in the same file stays, and so does the plugin file that calls it.
data = read(hooks)
other = {'hooks': [{'type': 'command', 'command': f'"{py}" /other/_governance/_engine/scripts/hooks/capture_stop.py'}]}
data['hooks']['Stop'].append(other)
hooks.write_text(json.dumps(data), encoding='utf-8')
def uninstall():
    S.run(VAULT, apply=True, uninstall=True, only=['opencode'])
    return S.run(VAULT, apply=True, uninstall=True, only=['opencode'])
rep, code = uninstall()
assert code == 0 and read(hooks) == {'hooks': {'Stop': [other]}} and index.is_file() and not mcp.exists(), rep
hooks.unlink()
index.unlink()
rep, code = S.run(VAULT, apply=True, only=['opencode'])
assert code == 0, rep
rep, code = uninstall()
assert code == 0 and untouched() and not [p for p in (index, hooks, mcp) if p.exists()], rep
assert app_selection.read(VAULT) == []
# --hooks-only writes what calls the hooks as well.
rep, code = S.run(VAULT, apply=True, only=['opencode'], hooks_only=True)
assert code == 0 and index.is_file() and len(osk_entries(read(hooks), 'start')) == 1 and untouched(), rep
''')

    def test_hooks_only_keeps_kiro_order_and_antigravity_sections(self):
        self.check_case(r'''
for host in ['kiro', 'antigravity']:
    adapter = harness.get(host)
    path = adapter.hook_files()[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    if host == 'kiro':
        old = [{'name': str(i), 'trigger': t, 'action': {'type': 'command', 'command': 'echo x'}}
               for i,t in enumerate(['Stop', 'SessionStart', 'Stop'])]
        settings = {'version':'v1', 'hooks': old}
        elsewhere = path.with_name('custom.json')
        elsewhere.write_text(json.dumps({'version':'v1', 'hooks': adapter.hook_group(
            'stop', S._command(VAULT, adapter, 'stop'))['hooks']}), encoding='utf-8')
        original = elsewhere.read_bytes()
    else:
        settings = {'other': {'enabled':False, 'tags':['keep']}, 'osk-system': {'enabled':True, 'other':[]}}
    path.write_text(json.dumps(settings), encoding='utf-8')
    rep, code = S.run(VAULT, only=[host], hooks_only=True, apply=True)
    assert code == 0 and rep['applied'], rep
    updated = read(path)
    if host == 'kiro':
        assert updated['hooks'][:3] == old and len(updated['hooks']) == 5 and elsewhere.read_bytes() == original
    else:
        assert updated['other'] == settings['other'] and updated['osk-system']['other'] == []
    assert not adapter.mcp_target().exists()
    assert len([h for h in adapter.registrations()[1] if any(
        base.mentions(h['tokens'], hooks_dir / name) for name in base.SCRIPTS.values())]) == 3
    assert not S.run(VAULT, only=[host], hooks_only=True, apply=True)[0]['applied']
''')

    def test_hooks_only_refuses_conflicts_and_disabled_settings_without_writes(self):
        self.check_case(r'''
claude = harness.get('claude')
path = claude.hook_files()[0]
def reject(host):
    rep, code = S.run(VAULT, only=[host], hooks_only=True, apply=True)
    assert code == 1 and rep['errors'] and not rep['applied'] and not rep['backups'], rep
    assert not runs.evidence(VAULT, host)
start = claude.hook_group('start', S._command(VAULT, claude, 'start'))
foreign = claude.hook_group('start', 'python /other/_governance/_engine/scripts/hooks/claude_session_start.py')
for data in [{'disableAllHooks':True}, {'hooks': {'Stop': {}}}, {'hooks': {'Stop':[{'hooks':[None]}]}},
             {'hooks': {'SessionStart': [foreign]}}, {'hooks': {'SessionStart': [start, start]}},
             {'hooks': {'SessionStart': [{**start, 'enabled':False}]}}]:
    path.write_text(json.dumps(data), encoding='utf-8')
    before = path.read_bytes()
    reject('claude')
    assert path.read_bytes() == before
path.write_bytes(b'{"hooks": {}, "hooks": {}}')
reject('claude')
path.unlink()
claude.mcp_target().write_bytes(b'{"mcpServers":{"osk-system":{"command":"/another/vault"}}}')
reject('claude')
claude.mcp_target().write_text(json.dumps({'mcpServers':{'osk-system':{
    'command':vpy.as_posix(), 'args':[server.as_posix(), '--harness=codex']}}}), encoding='utf-8')
reject('claude')
assert not path.exists()
for config in (b'[features]\nhooks = false', b'broken = '):
    (codex_home / 'config.toml').write_bytes(config)
    reject('codex')
    assert not (codex_home / 'hooks.json').exists()
agy = harness.get('antigravity').hook_files()[0]
agy.parent.mkdir(parents=True)
agy.write_bytes(b'{"osk-system":{"enabled":false}}')
reject('antigravity')
assert not list(home.rglob('*.osk-backup-*'))
''')

    def test_hooks_only_respects_concurrent_edits_and_rejects_combined_options(self):
        self.check_case(r'''
path = claude_home / 'settings.json'
args = dict(only=['claude'], hooks_only=True, apply=True)
for flags in [dict(only=[]), dict(only=['claude','codex']), dict(uninstall=True), dict(fork=True),
              dict(fork=False), dict(schedule='codex'), dict(sync=True), dict(at='18:00')]:
    rep, code = S.run(VAULT, **{**args, **flags})
    assert code == 1 and not rep['applied'], rep
for option in (['--interactive'], ['--at', '09:00']):
    try:
        S.main(['--hooks-only', '--harness','claude', *option])
        assert False
    except SystemExit as e:
        assert e.code == 2
assert not path.exists()
path.write_bytes(b'{}')
with mock.patch.object(S, '_backup', return_value=None):
    rep, code = S.run(VAULT, **args)
assert code == 1 and not rep['applied'] and path.read_bytes() == b'{}', rep
path.unlink()
for operation in ['atomic_create', 'atomic_write']:
    real = getattr(core, operation)
    def race(file, data, **kwargs):
        assert file == path
        file.write_bytes(b'{"disableAllHooks":true}')
        real(file, data, **kwargs)
    if operation == 'atomic_write':
        path.write_bytes(b'{}')
    with mock.patch.object(core, operation, race):
        rep, code = S.run(VAULT, **args)
    assert code == 1 and not rep['applied'] and path.read_bytes() == b'{"disableAllHooks":true}', rep
    assert not runs.evidence(VAULT, 'claude')
''')

    def test_hooks_only_respects_tools_only_and_reviews_partial_startup_matchers(self):
        self.check_case(r'''
config = codex_home / 'config.toml'
path = codex_home / 'hooks.json'
args = dict(only=['codex'], hooks_only=True)
for tail, text in [(['--tools-only'], '--tools-only'), (['--harness=codex'], 'two separate arguments'),
                   (['--harness','claude'], 'two separate arguments')]:
    original = (f'[mcp_servers.osk-system]\ncommand = {json.dumps(vpy.as_posix())}\n'
                f'args = {json.dumps([server.as_posix(), *tail])}\n').encode()
    config.write_bytes(original)
    for apply in [False, True]:
        rep, code = S.run(VAULT, apply=apply, **args)
        assert code == 1 and text in rep['errors'][0] and not rep['applied'], rep
        assert not path.exists() and config.read_bytes() == original
config.unlink()
codex = harness.get('codex')
group = codex.hook_group('start', S._command(VAULT, codex, 'start'))
existing = {'hooks':{'SessionStart':[{**group,'matcher':'resume'}]}}
path.write_text(json.dumps(existing), encoding='utf-8')
rep, code = S.run(VAULT, apply=True, **args)
assert code == 1 and 'startup' in rep['errors'][0] and not rep['backups'], rep
assert read(path) == existing and not runs.evidence(VAULT, 'codex')
# Together the two custom groups include startup. Neither matcher may be widened or replaced.
existing['hooks']['SessionStart'].append({**group,'matcher':'startup'})
path.write_text(json.dumps(existing), encoding='utf-8')
rep, code = S.run(VAULT, apply=True, **args)
assert code == 0 and rep['applied'] and read(path)['hooks']['SessionStart'] == existing['hooks']['SessionStart']
''')

    def test_hooks_only_checks_recent_project_hooks_before_registering_globally(self):
        self.check_case(r'''
from osk.harness import activation as A
path = claude_home / 'settings.json'
args = dict(only=['claude'], hooks_only=True, apply=True)
A.started(VAULT, 'claude', 'chat', 'proj', 'token', {'known':True, 'events':['start']})
A.prompted(VAULT, 'claude', 'chat', 'proj', 0, 1, False)
before = runs.evidence(VAULT, 'claude')
rep, code = S.run(VAULT, **args)
assert code == 1 and not rep['applied'] and not path.exists(), rep
assert 'UserPromptSubmit' in rep['errors'][0] and 'SessionStart' not in rep['errors'][0], rep
assert runs.evidence(VAULT, 'claude') == before
with mock.patch.object(time, 'time', return_value=time.time() + 90000):
    rep, code = S.run(VAULT, **args)
    assert code == 0 and rep['applied'], rep
# Removing an app-wide hook must not make a prior run look like a project registration.
path.unlink()
A.started(VAULT, 'claude', 'next', 'proj', 'token', {'known':True, 'events':['start']})
rep, code = S.run(VAULT, **args)
assert code == 0 and rep['applied'], rep
''')

    def test_fork_login_hints_only_check_approved_clis_and_discard_account_details(self):
        self.check_case(r'''
fake_clis()
baseline()
preview, code = S.run(VAULT)
assert code == 0 and preview['review_id'] and not calls(), preview
assert 'Sign in only if needed' in S.text(preview)
applied, code = S.run(VAULT, apply=True)
assert code == 0 and 'do-not-print' not in str(applied), applied
assert 'Sign in' not in S.text(applied) and S.text(applied).count('fork doctor') == 2, applied
assert [c for c in calls() if c[1] != 'mcp'] == [['claude', 'auth', 'status'], ['codex', 'login', 'status']]

cli = (bin_dir / 'example').as_posix()
fork = {'entries': {'claude': {'action': 'replace', 'path': cli}}}
with mock.patch.object(S.subprocess, 'run') as query:
    for case in ('[]', 'unreadable', '{"loggedIn":true,"authMethod":"api_key"}',
                 '{"loggedIn":"false","authMethod":"claude.ai","subscriptionType":"pro"}'):
        query.return_value = subprocess.CompletedProcess([], 0, case, 'do-not-print')
        assert 'Sign in only if needed' in S._fork_human(fork, check_login=True)[0]
    with mock.patch.dict(os.environ, OPENAI_API_KEY='do-not-print'):
        query.return_value = subprocess.CompletedProcess([], 1, 'Logged in using ChatGPT', '')
        assert not S._fork_signed_in('codex', cli)
    kwargs = query.call_args.kwargs
    assert kwargs['stdin'] == subprocess.DEVNULL and 0 < kwargs['timeout'] <= 2
    assert 'OPENAI_API_KEY' not in kwargs['env']
    query.side_effect = subprocess.TimeoutExpired('do-not-print', 2)
    hints = S._fork_human(fork, check_login=True)
    assert 'Sign in only if needed' in hints[0] and 'do-not-print' not in str(hints)
    query.reset_mock()
    assert not S._fork_signed_in('antigravity', cli)
    assert not S._fork_human({'entries': {'claude': {'action':'keep', 'path':cli},
                                         'codex': {'action':'replace', 'path':None}}}, check_login=True)
    query.assert_not_called()
''')

    def test_fork_opt_out_persists_and_uses_foreground_review(self):
        self.check_case(r'''
fake_clis(('claude', 'codex', 'agy'))
baseline()
from osk import response_growth

def cli(*args):
    cmd = [py, '-m', 'osk.setup', *args]
    result = subprocess.run(cmd, capture_output=True, encoding='utf-8')
    assert result.stdout, result.stderr
    return json.loads(result.stdout), result.returncode

rep, code = cli('--harness', 'antigravity', '--harness', 'kiro')
assert code == 0 and set(rep['fork']['entries']) == {'antigravity'}, rep
assert rep['fork']['entries']['antigravity']['action'] == 'add', rep

flags = ('--apply', '--harness', 'claude')
config_file = response_growth.config_path(VAULT)
assert not config_file.exists()
assert cli(*flags)[1] == 0 and Path(read(config_file)['claude']).is_file()
assert cli(*flags, '--no-fork')[1] == 0 and read(config_file) == {'claude': None}
assert cli(*flags)[1] == 0 and read(config_file) == {'claude': None}
assert response_growth.check(VAULT, 'claude', None, None, str(root), ask=False)['mode'] == 'foreground'
assert response_growth.check(VAULT, 'kiro', None, None, str(root), ask=False)['mode'] == 'foreground'
assert cli(*flags, '--fork')[1] == 0 and Path(read(config_file)['claude']).is_file()

with mock.patch.object(S, '_native_cli', return_value=None):
    rep, _ = S.run(VAULT, only=['codex'])
    assert rep['ok'] and rep['fork']['entries']['codex']['action'] == 'manual', rep
''')

    def test_chosen_features_apply_once_except_for_remote_destinations_and_uninstall(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
baseline()
# A preview never writes the default fork configuration.
rep, code = S.run(VAULT)
assert code == 0 and {n: e['action'] for n, e in rep['fork']['entries'].items()} == \
    {'claude': 'add', 'codex': 'add'}, rep.get('fork')
assert any('auth login' in s for s in rep['human']) and any('fork doctor' in s for s in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True)
config_file = root / '.osk' / 'response-growth.json'
config = read(config_file)
assert code == 0 and rep['ok'] and set(config) == {'claude', 'codex'} and Path(config['claude']).is_file(), rep
# A CLI the user chose stays chosen.
mine = bin_dir / 'my-claude.exe'
mine.write_text('', encoding='utf-8')
config_file.write_text(json.dumps({**config, 'claude': str(mine)}), encoding='utf-8')
rep, code = S.run(VAULT, apply=True)
assert code == 0 and not rep['changes'] and rep['fork']['entries']['claude'] == {'action': 'keep', 'path': str(mine)}, rep
assert 'schedule' not in rep and 'sync' not in rep, rep
# Daily run: the command is this vault's MCP only, the subscription only, no other tool.
rep, code = S.run(VAULT, schedule='claude', at='07:30')
argv = rep['schedule']['command']['argv']
assert code == 0 and rep['schedule']['command']['action'] == 'add' and not Fake.rows, rep
assert argv[1] == '-p' and argv[argv.index('--permission-mode') + 1] == 'dontAsk', argv
assert argv[argv.index('--allowedTools') + 1] == 'mcp__osk-system' and '--strict-mcp-config' in argv, argv
assert json.loads(argv[argv.index('--settings') + 1]) == {
    'forceLoginMethod': 'claudeai', 'maxEffortLevel': 'xhigh', 'ultracode': False,
    'env': {'CLAUDE_CODE_EFFORT_LEVEL': 'xhigh'}}, argv
assert argv[argv.index('--tools') + 1] == '', argv          # no built-in tool, whatever settings allow
assert harness.get('claude').subscription_only(argv), argv  # the runner applies the fork's credentials
server_entry = json.loads(argv[argv.index('--mcp-config') + 1])['mcpServers']['osk-system']
assert server_entry['args'] == [server.as_posix()] and server_entry['env'] == {'OSK_VAULT_ROOT': root.as_posix()}, argv
assert rep['schedule']['task']['action'] == 'add' and '07:30' in rep['schedule']['task']['command'], rep['schedule']
assert any('--limit 1' in s for s in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True, schedule='claude', at='07:30')
command_file = root / '.osk' / 'growth-command.json'
assert code == 0 and rep['ok'] and read(command_file) == argv, rep
assert Fake.rows[f'osk-growth-{services.tag(VAULT)}']['definition']['at'] == '07:30'
# A new time replaces the task and keeps the command file, which may carry the user's edits.
rep, code = S.run(VAULT, schedule='claude', at='08:00')
assert code == 0 and rep['schedule']['command']['action'] == 'keep' and rep['schedule']['task']['action'] == 'replace', rep
# Only the requested time is applied.
rep, code = S.run(VAULT, apply=True, schedule='claude', at='09:30')
assert code == 0 and Fake.rows[f'osk-growth-{services.tag(VAULT)}']['definition']['at'] == '09:30', rep
rep, _ = S.run(VAULT, schedule='claude', at='25:00')
assert not rep['ok'] and 'HH:MM' in rep['errors'][0], rep
# A custom command is kept. Only auto requests the second provider.
command_file.unlink()
import shutil
command_file.write_text(json.dumps([shutil.which('codex'), 'exec', '-']), encoding='utf-8')
rep, _ = S.run(VAULT, schedule='auto')
assert rep['ok'] and rep['schedule']['command']['action'] == 'keep', rep
# A Codex command gets the Claude worker that runs the day Codex is exhausted (#175): a second
# command file, registered with the first for the day's batches.
spare_file = root / '.osk' / 'growth-command-claude.json'
spare = rep['schedule']['claude_command']
assert spare['action'] == 'add' and harness.get('claude').subscription_only(spare['argv']), spare
assert rep['schedule']['command_files'] == [str(command_file), str(spare_file)], rep['schedule']
assert 'Fallback Claude worker when Codex runs out of quota' in S.text(rep), S.text(rep)
rep, code = S.run(VAULT, apply=True, schedule='auto')
assert code == 0 and rep['ok'] and read(spare_file) == spare['argv'] and read(command_file)[1] == 'exec', rep
assert Fake.rows[f'osk-growth-{services.tag(VAULT)}']['definition']['argv'][-5:] == [
    '--command-file', str(command_file), '--command-file', str(spare_file), '--daily'], Fake.rows
rep, _ = S.run(VAULT, schedule='auto')
assert rep['schedule']['claude_command'] == {'action': 'keep', 'file': str(spare_file)}, rep['schedule']
# The user later points the daily command at their own worker: the Claude file left behind is not
# registered, or Claude would run before that worker.
codex_argv = read(command_file)
command_file.write_text(json.dumps([sys.executable, '-c', 'pass']), encoding='utf-8')
rep, _ = S.run(VAULT, schedule='')
assert rep['ok'] and 'claude_command' not in rep['schedule'], rep['schedule']
assert rep['schedule']['command_files'] == [str(command_file)], rep['schedule']
command_file.write_text(json.dumps(codex_argv), encoding='utf-8')
# Sync: a local main; with an origin, a private one and a push that does not ask.
rep, _ = S.run(VAULT, sync=True)
assert not rep['ok'] and 'main' in rep['errors'][0], rep
git = lambda *a: subprocess.run(['git', '-C', str(root), *a], check=True, capture_output=True)
git('add', '-A')
git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'vault')
# The daemon commits on its own, so the repository must be able to name a committer.
git('config', 'user.useConfigOnly', 'true')
rep, _ = S.run(VAULT, sync=True)
assert not rep['ok'] and 'commit author' in rep['errors'][0], rep
git('config', 'user.name', 't')
git('config', 'user.email', 't@example.com')
# No origin: the daemon is registered to commit only, and the human steps say so.
rep, _ = S.run(VAULT, sync=True)
assert rep['ok'] and rep['sync']['origin'] is None and rep['sync']['task']['action'] == 'add', rep
assert rep['sync']['targets']['action'] == 'record', rep['sync']
assert any('only commits locally' in s for s in rep['human']), rep['human']
local = rep['sync']['targets_id']
rep, code = S.run(VAULT, sync=True, apply=True)
assert code == 0 and rep['ok'] and f'osk-sync-{services.tag(VAULT)}' in Fake.rows, rep
targets = root / '.osk' / 'sync-targets.json'
assert read(targets)['origin'] is None and read(targets)['push'] == []
Fake.rows.pop(f'osk-sync-{services.tag(VAULT)}')
git('remote', 'add', 'origin', 'git@github.com:LPAIU-CS/osk-system.git')
rep, _ = S.run(VAULT, sync=True)
assert not rep['ok'] and 'public upstream repository' in rep['errors'][0], rep
bare = root.parent / 'private.git'
git('remote', 'set-url', 'origin', str(bare))
rep, _ = S.run(VAULT, sync=True)
assert rep['ok'] and rep['sync']['origin'] == str(bare), rep  # planning does not touch the remote
selected = rep['sync']['targets_id']
assert selected != local
rep, code = S.run(VAULT, sync=True, apply=True, sync_targets=selected)
assert code == 1 and 'push' in rep['errors'][0] and read(targets)['origin'] is None, rep
subprocess.run(['git', 'init', '-q', '--bare', str(bare)], check=True, capture_output=True)
# The recorded targets are the precondition of the registration: if they cannot be written, no daemon.
with mock.patch.object(S, '_write_targets', return_value={'step': 'sync 전송 대상', 'ok': False, 'error': 'disk'}):
    rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=selected)
assert code == 1 and f'osk-sync-{services.tag(VAULT)}' not in Fake.rows, rep
for chosen in (None, local, None):
    rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=chosen)
    assert code == 1 and not rep['applied'] and read(targets)['origin'] is None, rep
assert rep['sync']['task']['action'] == 'add' and rep['sync']['origin'] == str(bare), rep
assert any('private repo' in s for s in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=selected)
assert code == 0 and rep['ok'] and f'osk-sync-{services.tag(VAULT)}' in Fake.rows, rep
assert json.loads(targets.read_text(encoding='utf-8'))['origin'] == str(bare), rep
rep, code = S.run(VAULT, apply=True, sync=True)
assert code == 0 and not rep['changes'], rep
# The transfer targets are part of what was confirmed: a changed origin is a change to confirm
# again, even though the task registration is kept, and the recorded file follows.
other = root.parent / 'other.git'
subprocess.run(['git', 'init', '-q', '--bare', str(other)], check=True, capture_output=True)
git('remote', 'set-url', 'origin', str(other))
rep, code = S.run(VAULT, apply=True, sync=True)
assert code == 1 and rep['sync']['task']['action'] == 'keep' and rep['sync']['targets']['action'] == 'record', rep['sync']
assert any('sync-targets' in s for s in rep['human']) and any('private repo' in s for s in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=rep['sync']['targets_id'])
assert code == 0 and json.loads(targets.read_text(encoding='utf-8'))['origin'] == str(other), rep
# Uninstalling one feature leaves the hosts and the other features.
import sync_daemon
status = core.local_lock_path(sync_daemon.STATUS, VAULT.root)
status.write_text(json.dumps({'at': time.time(), 'status': 'ok', 'since': None}), encoding='utf-8')
rep, code = S.run(VAULT, apply=True, uninstall=True, sync=True)
assert code == 2 and rep['hosts'] == [] and 'fork' not in rep and rep['sync']['task']['action'] == 'remove', rep
rep, code = S.run(VAULT, apply=True, uninstall=True, sync=True)
assert code == 0 and f'osk-sync-{services.tag(VAULT)}' not in Fake.rows and f'osk-growth-{services.tag(VAULT)}' in Fake.rows, rep
assert not targets.exists(), 'uninstalling sync left the recorded transfer targets'
assert not status.exists(), 'uninstalling sync left the daemon status, which would read as a stopped daemon'
assert osk_entries(read(claude_home / 'settings.json'), 'start'), 'uninstalling sync removed a hook'
# Uninstalling everything takes every osk registration of this vault, not the command file.
S.run(VAULT, apply=True, uninstall=True)
rep, code = S.run(VAULT, apply=True, uninstall=True)
assert code == 0 and rep['ok'] and not Fake.rows and not config_file.exists() and command_file.exists(), rep
assert not osk_entries(read(claude_home / 'settings.json'), 'start')
''')

    def test_a_feature_that_changed_after_confirmation_is_not_written(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
baseline()
p = S.plan(VAULT, fork=True, schedule='claude')
config_file = root / '.osk' / 'response-growth.json'
config_file.parent.mkdir(parents=True, exist_ok=True)
config_file.write_text(json.dumps({'claude': str(py)}), encoding='utf-8')
(root / '.osk' / 'growth-command.json').write_text('["x"]', encoding='utf-8')
result = S._apply(VAULT, p)
steps = {s['step']: s for s in result['steps']}
assert not result['ok'] and 'changed after confirmation' in steps['fork CLI']['error'], result
assert 'was created after' in steps['growth command']['error'] and not Fake.rows, result
assert read(config_file) == {'claude': str(py)}
''')

    def test_sync_checks_and_confirms_every_push_target(self):
        self.check_case(FAKE_SERVICES + r'''
fake_clis()
baseline()
S.run(VAULT, apply=True)
git = lambda *a: subprocess.run(['git', '-C', str(root), *a], check=True, capture_output=True)
git('add', '-A')
git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'vault')
private, second = root.parent / 'private.git', root.parent / 'second.git'
for bare in (private, second):
    subprocess.run(['git', 'init', '-q', '--bare', str(bare)], check=True, capture_output=True)
git('config', 'user.name', 't')
git('config', 'user.email', 't@example.com')
git('remote', 'add', 'origin', str(private))
# The fetch URL is private, but pushes go to the public canonical repository.
git('config', 'remote.origin.pushurl', 'https://github.com/lpaiu-cs/osk-system.git')
rep, code = S.run(VAULT, apply=True, sync=True)
assert code == 1 and 'public upstream repository' in rep['errors'][0] and not Fake.rows, rep
# Preview and unapproved calls never contact the remote. Repetition does not grant consent.
git('config', 'remote.origin.pushurl', str(private))
with mock.patch.object(S.update_source, 'git_unattended', side_effect=AssertionError('network')):
    for apply in (False, True, True):
        rep, code = S.run(VAULT, apply=apply, sync=True)
        assert code == int(apply) and rep['sync']['push'] == [str(private)], rep
        assert not Fake.rows and not core.local_lock_path(S.TICKET, root).exists()
selected = rep['sync']['targets_id']
git('config', '--add', 'remote.origin.pushurl', str(second))
rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=selected)
assert code == 1 and rep['sync']['push'] == [str(private), str(second)] and not Fake.rows, rep
assert any(str(second) in s for s in rep['human']), rep['human']
selected = rep['sync']['targets_id']
# A change after the preview and terminal approval also prevents writing the new destinations.
def changed(prompt):
    if prompt.startswith("Daily review"):
        return ""
    git('remote', 'set-url', 'origin', str(second))
    return 'y'
with mock.patch.object(sys.stdin, 'isatty', return_value=True), mock.patch('builtins.input', side_effect=changed), \
     mock.patch('builtins.print') as shown:
    assert S.main(['--interactive', '--harness', 'claude', '--sync']) == 1
    messages = ' '.join(c.args[0] for c in shown.call_args_list)
    assert str(second) in messages and 'changed' in messages, messages
assert not Fake.rows
git('remote', 'set-url', 'origin', str(private))
targets = root / '.osk' / 'sync-targets.json'
def drift(*args, **kwargs):
    git('config', '--unset-all', 'remote.origin.pushurl')
    return 0, '', ''
with mock.patch.object(S.update_source, 'git_unattended', side_effect=drift):
    rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=selected)
    assert code == 1 and not Fake.rows and not targets.exists(), rep
git('config', 'remote.origin.pushurl', str(private))
git('config', '--add', 'remote.origin.pushurl', str(second))
rep, code = S.run(VAULT, apply=True, sync=True, sync_targets=selected)
assert code == 0 and rep['ok'] and f'osk-sync-{services.tag(VAULT)}' in Fake.rows, rep
# The daemon will transfer to exactly the push targets that were shown and confirmed.
assert json.loads((root / '.osk' / 'sync-targets.json').read_text(encoding='utf-8'))['push'] == [str(private), str(second)]
''')

    def test_uninstall_without_a_service_manager_still_removes_the_hosts(self):
        self.check_case(r'''
fake_clis()
baseline()
S.run(VAULT, apply=True)
assert osk_entries(read(claude_home / 'settings.json'), 'start')
mock.patch.object(S.services, 'backend', lambda vault, run=None: None).start()
rep, code = S.run(VAULT, apply=True, uninstall=True)
assert code == 2 and rep['approval_required'] and 'errors' not in rep, rep
assert (rep['schedule']['task']['action'], rep['sync']['task']['action']) == ('absent', 'absent'), rep
rep, code = S.run(VAULT, apply=True, uninstall=True)
assert code == 0 and rep['ok'] and not osk_entries(read(claude_home / 'settings.json'), 'start'), rep
# Registering a feature still needs one.
rep, _ = S.run(VAULT, schedule='claude')
assert not rep['ok'] and 'service manager' in rep['errors'][0], rep
''')

    def test_a_path_the_hook_shell_would_split_is_quoted_or_refused_before_writing(self):
        self.check_case(r'''
fake_clis()
baseline()
(home / '.kiro').mkdir()
mock.patch.object(S, '_mcp', lambda vault, adapter, uninstall: {'action': 'keep'}).start()   # hooks only
# A vault under C:/R&D/: setup writes each host the line its shell reads (test_harness runs them),
# and reads it back as osk's own — the next plan keeps everything.
lab = Path('C:/R&D/osk/.venv/Scripts/python.exe')
with mock.patch.object(S, 'venv_python', lambda vault: lab):
    rep, code = S.run(VAULT, apply=True)
    assert code == 0 and rep['ok'], rep
    rep, _ = S.run(VAULT)
    assert not rep['changes'] and all(set(h['hooks']['events'].values()) == {'keep'} for h in rep['hosts']), rep
    quoted = f'"{lab.as_posix()}"' if os.name == 'nt' else f"'{lab.as_posix()}'"
    for adapter in S.hosts():
        table = adapter.hook_table(read(adapter.hook_files()[0]))
        lines = [h.get('command') or h['action']['command'] for g in sum(table.values(), []) for h in g['hooks']]
        assert len(lines) == 3 and all(quoted in line for line in lines), (adapter.name, lines)
        assert all(h['tokens'][0] == lab.as_posix() for h in adapter.registrations()[1]), adapter.name
# What a host's shell expands even inside double quotes is refused before anything is written.
if os.name == 'nt':
    files = {p: p.read_bytes() for a in S.hosts() for p in a.hook_files() if p.is_file()}
    with mock.patch.object(S, 'venv_python', lambda vault: Path('C:/R&D/100%/.venv/Scripts/python.exe')):
        rep, code = S.run(VAULT, apply=True)
        assert code == 1 and not rep['applied'], rep
        assert [e for e in rep['errors'] if e.startswith('Kiro hooks:') and '100%' in e] == rep['errors'], rep
        assert S.plan(VAULT, ['kiro'], uninstall=True)['ok'], 'uninstall does not need a line it cannot write'
        rep, code = S.run(VAULT, only=['claude', 'codex'])
        assert code == 0 and rep['ok'] and rep['changes'], 'the other hosts can still be connected'
    assert {p: p.read_bytes() for p in files} == files
''')

    def test_kiro_gets_its_own_hook_file_and_a_merged_mcp_entry(self):
        self.check_case(r'''
fake_clis(('claude', 'codex', 'kiro'))   # `kiro` is the IDE launcher: setup must never run it
baseline()
kiro_home = home / '.kiro'
hooks = kiro_home / 'hooks'
hooks.mkdir(parents=True)
mcp_json = kiro_home / 'settings' / 'mcp.json'
mcp_json.parent.mkdir(parents=True)
other = {'command': 'node', 'args': ['other.js'], 'disabled': True}
mcp_json.write_text(json.dumps({'mcpServers': {'other': other}, 'note': 'kept'}), encoding='utf-8')
mine = hooks / 'osk-system.json'
lint = hooks / 'lint.json'
lint.write_text(json.dumps({'version': 'v1', 'hooks': [{'name': 'lint', 'trigger': 'PostFileSave',
                'action': {'type': 'command', 'command': 'npm run lint'}}]}), encoding='utf-8')
assert 'kiro' in [a.name for a in S.hosts()]
rep, code = S.run(VAULT, only=['kiro'])
k = rep['hosts'][0]
assert (k['mcp']['action'], k['mcp']['file']) == ('add', str(mcp_json)), k
assert k['hooks']['file'] == str(mine) and set(k['hooks']['events'].values()) == {'add'}, k
assert 'content' not in k['mcp'] and 'content' not in k['hooks'], 'the plan shows no file bodies'
assert rep['changes'] and any('trust' in s for s in rep['human']), rep['human']
rep, code = S.run(VAULT, apply=True, only=['kiro'])
assert code == 0 and rep['ok'], rep
data = read(mcp_json)
assert data['note'] == 'kept' and data['mcpServers']['other'] == other, data
args = [server.as_posix(), '--harness', 'kiro']
assert data['mcpServers']['osk-system'] == {'command': vpy.as_posix(), 'args': args}, data
assert any(b.startswith(str(mcp_json) + '.osk-backup-') for b in rep['backups']), rep['backups']
written = read(mine)
assert written['version'] == 'v1', written
assert [h['trigger'] for h in written['hooks']] == ['SessionStart', 'UserPromptSubmit', 'Stop'], written
for h, event in zip(written['hooks'], ('start', 'input', 'stop')):
    assert h['action']['type'] == 'command' and base.mentions(base.command_tokens(h), hooks_dir / base.SCRIPTS[event]), h
assert read(lint)['hooks'][0]['name'] == 'lint'
assert not [c for c in calls() if c[0] == 'kiro'], calls()
# Planned again, everything is kept.
rep, _ = S.run(VAULT, only=['kiro'])
k = rep['hosts'][0]
assert k['mcp']['action'] == 'keep' and set(k['hooks']['events'].values()) == {'keep'}, k
assert not rep['changes'], rep
# An MCP change alone is still a change to apply.
data = read(mcp_json)
del data['mcpServers']['osk-system']
mcp_json.write_text(json.dumps(data), encoding='utf-8')
rep, _ = S.run(VAULT, only=['kiro'])
assert rep['hosts'][0]['mcp']['action'] == 'add' and rep['changes'], rep
rep, code = S.run(VAULT, apply=True, only=['kiro'])
assert code == 0 and 'osk-system' in read(mcp_json)['mcpServers'], (rep, read(mcp_json))
# Another vault's registration under the name is replaced only as confirmed: if it changed
# after the plan, nothing is written.
elsewhere = {'command': py, 'args': ['/elsewhere/_governance/_engine/mcp_server.py']}
data = read(mcp_json)
data['mcpServers']['osk-system'] = elsewhere
mcp_json.write_text(json.dumps(data), encoding='utf-8')
p = S.plan(VAULT, ['kiro'])
assert p['hosts'][0]['mcp']['action'] == 'replace' and p['hosts'][0]['mcp']['replaces'], p['hosts'][0]['mcp']
data['mcpServers']['osk-system'] = {'command': py, 'args': ['/third/_governance/_engine/mcp_server.py']}
mcp_json.write_text(json.dumps(data), encoding='utf-8')
before = mcp_json.read_bytes()
res = S._apply(VAULT, p)
steps = {s['step']: s for s in res['steps']}
assert not res['ok'] and 'Re-plan setup' in steps['kiro mcp']['error'] and mcp_json.read_bytes() == before, res
rep, code = S.run(VAULT, apply=True, only=['kiro'])
assert code == 0 and read(mcp_json)['mcpServers']['osk-system']['args'] == args, read(mcp_json)
# A path update does not lift the user's policy on the entry (PR #108 review). This vault's
# entry run by another Python keeps every field but its command, including a restriction
# added while the plan waited for confirmation.
policy = {'disabled': True, 'disabledTools': ['append_raw'], 'autoApprove': ['search'], 'timeout': 60000}
data = read(mcp_json)
data['mcpServers']['osk-system'] = {'command': '/old/python', 'args': [server.as_posix()],
                                    'env': {'A': '1'}, **policy}
mcp_json.write_text(json.dumps(data), encoding='utf-8')
p = S.plan(VAULT, ['kiro'])
assert p['hosts'][0]['mcp']['action'] == 'replace', p['hosts'][0]['mcp']
data['mcpServers']['osk-system']['disabledTools'].append('create_node')
mcp_json.write_text(json.dumps(data), encoding='utf-8')
res = S._apply(VAULT, p)
assert res['ok'], res
assert read(mcp_json)['mcpServers']['osk-system'] == {
    'command': vpy.as_posix(), 'args': args, 'env': {'A': '1'},
    **policy, 'disabledTools': ['append_raw', 'create_node']}, read(mcp_json)
# Another vault's entry keeps only the policy: its environment points at that vault.
data = read(mcp_json)
data['mcpServers']['osk-system'] = {'command': py, 'args': ['/elsewhere/_governance/_engine/mcp_server.py'],
                                    'env': {'OSK_VAULT_ROOT': '/elsewhere'}, 'cwd': '/elsewhere', **policy}
mcp_json.write_text(json.dumps(data), encoding='utf-8')
rep, code = S.run(VAULT, apply=True, only=['kiro'])
assert code == 0 and read(mcp_json)['mcpServers']['osk-system'] == {
    'command': vpy.as_posix(), 'args': args, **policy}, (rep, read(mcp_json))
# A hook the user added to osk's file stays, even one Kiro cannot read; osk's own entries are
# replaced, not doubled.
added = {'name': 'mine too', 'trigger': 'Stop', 'action': {'type': 'command', 'command': 'echo hi'}}
odd = {'name': 'no trigger'}
drifted = read(mine)
drifted['hooks'] += [added, odd]
drifted['hooks'][0]['action']['command'] = base.hook_line(['/old/python', hooks_dir / base.SCRIPTS['start']])
mine.write_text(json.dumps(drifted), encoding='utf-8')
rep, _ = S.run(VAULT, only=['kiro'])
assert rep['hosts'][0]['hooks']['events'] == {'SessionStart': 'replace', 'UserPromptSubmit': 'keep',
                                              'Stop': 'keep'}, rep['hosts'][0]
rep, code = S.run(VAULT, apply=True, only=['kiro'])
assert code == 0 and rep['ok'], rep
now = read(mine)['hooks']
assert added in now and odd in now and sum(
    base.mentions(base.command_tokens(h), hooks_dir / base.SCRIPTS['start']) for h in now) == 1, now
# Uninstall takes out only osk's entries: the user's hooks keep osk's file alive.
S.run(VAULT, apply=True, uninstall=True, only=['kiro'])
rep, code = S.run(VAULT, apply=True, uninstall=True, only=['kiro'])
assert code == 0 and read(mine)['hooks'] == [added, odd], read(mine)
assert read(mcp_json) == {'mcpServers': {'other': other}, 'note': 'kept'}, read(mcp_json)
# Without other entries the file goes — an empty Kiro hook file fails Kiro's schema.
mine.write_text(json.dumps({'version': 'v1', 'hooks': [kiro_hook for kiro_hook in drifted['hooks'][:1]]}),
                encoding='utf-8')
S.run(VAULT, apply=True, uninstall=True, only=['kiro'])
rep, code = S.run(VAULT, apply=True, uninstall=True, only=['kiro'])
assert code == 0 and not mine.exists() and lint.exists(), rep
assert any(p.name.startswith('osk-system.json.osk-backup-') for p in hooks.iterdir())
assert not [c for c in calls() if c[0] == 'kiro'], calls()
''')

    def test_antigravity_gets_its_own_hook_name_and_a_merged_mcp_entry(self):
        self.check_case(r'''
fake_clis()
baseline()
config = home / '.gemini' / 'config'
config.mkdir(parents=True)
assert 'antigravity' not in [a.name for a in S.hosts()]
assert [a.name for a in S.hosts(['antigravity'])] == ['antigravity']
mcp_json, hooks_json = config / 'mcp_config.json', config / 'hooks.json'
other = {'command': 'node', 'args': ['other.js']}
mcp_json.write_text(json.dumps({'mcpServers': {'other': other}}), encoding='utf-8')
lint = {'PostToolUse': [{'matcher': 'run_command', 'hooks': [{'type': 'command', 'command': 'npm run lint'}]}]}
quiet = {'enabled': False, 'Stop': [{'type': 'command', 'command': 'echo bye'}]}
hooks_json.write_text(json.dumps({'lint': lint, 'quiet': quiet}), encoding='utf-8')
assert 'antigravity' in [a.name for a in S.hosts()]
rep, code = S.run(VAULT, only=['antigravity'])
a = rep['hosts'][0]
assert (a['mcp']['action'], a['mcp']['file']) == ('add', str(mcp_json)), a
assert a['hooks']['file'] == str(hooks_json) and a['hooks']['events'] == {
    'SessionStart': 'add', 'PreInvocation': 'add', 'Stop': 'add'}, a
rep, code = S.run(VAULT, apply=True, only=['antigravity'])
assert code == 0 and rep['ok'], rep
assert read(mcp_json) == {'mcpServers': {'other': other, 'osk-system': {
    'command': vpy.as_posix(), 'args': [server.as_posix(), '--harness', 'antigravity']}}}, read(mcp_json)
written = read(hooks_json)
assert (written['lint'], written['quiet']) == (lint, quiet), written
mine = written['osk-system']
assert set(mine) == {'SessionStart', 'PreInvocation', 'Stop'}, mine
for event in ('start', 'input', 'stop'):
    [h] = mine[harness.get('antigravity').events[event]]
    # The flat events hold handlers, not matcher groups, and Windows' `cmd /c` gets no quotes.
    assert h['type'] == 'command' and '"' not in h['command'], h
    assert base.mentions(base.command_tokens(h), hooks_dir / base.SCRIPTS[event]), h
# Planned again, everything is kept.
rep, _ = S.run(VAULT, only=['antigravity'])
a = rep['hosts'][0]
assert a['mcp']['action'] == 'keep' and set(a['hooks']['events'].values()) == {'keep'}, a
assert not rep['changes'], rep
# On Windows a path cmd would split — a space, or `&` and the like without one — cannot be
# registered: setup refuses before writing anything, and says how to connect the other hosts.
# Removing osk's hooks never needs the path.
if os.name == 'nt':
    before = hooks_json.read_bytes()
    for odd in ('C:/Program Files/Python/python.exe', 'C:/R&D/Python/python.exe'):
        with mock.patch.object(S, 'venv_python', lambda vault: Path(odd)):
            rep, code = S.run(VAULT, apply=True, only=['antigravity'])
            assert code == 1 and any('--harness' in e for e in rep['errors']), (odd, rep)
            rep, _ = S.run(VAULT, uninstall=True, only=['antigravity'])
            assert rep['ok'] and set(rep['hosts'][0]['hooks']['events'].values()) == {'remove'}, rep
    assert hooks_json.read_bytes() == before
# Uninstall takes out only osk's name; with nothing else left the file goes.
S.run(VAULT, apply=True, uninstall=True, only=['antigravity'])
rep, code = S.run(VAULT, apply=True, uninstall=True, only=['antigravity'])
assert code == 0 and read(hooks_json) == {'lint': lint, 'quiet': quiet}, read(hooks_json)
assert read(mcp_json) == {'mcpServers': {'other': other}}, read(mcp_json)
hooks_json.write_text(json.dumps({'osk-system': mine}), encoding='utf-8')
S.run(VAULT, apply=True, uninstall=True, only=['antigravity'])
rep, code = S.run(VAULT, apply=True, uninstall=True, only=['antigravity'])
assert code == 0 and not hooks_json.exists(), rep
''')


if __name__ == '__main__':
    unittest.main()
