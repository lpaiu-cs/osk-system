"""Harness adapters keep the v4 judgment; hooks leave run records; doctor reads without writing.

Each case runs in its own process because `VAULT.root` is fixed at import. Every host
home (`HOME`/`USERPROFILE`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`) is a temporary folder,
and a fake `claude`/`codex` comes first on `PATH`, so no case reads the developer's
own configuration or starts a real host CLI.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_hook_diagnostics import HookDiagnosticCases

ENGINE = Path(__file__).resolve().parents[1]

SETUP = r'''
import json, os, subprocess, sys, time
from pathlib import Path
from unittest import mock
from osk import core, harness, integration, validate, conversation_capture, conversation_cite, conversation_review, conversation_state
from osk.vault import Vault
VAULT = Vault.open()
from osk.harness import runs
root = VAULT.root
validate.make_mini_vault(VAULT, root)
subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True, capture_output=True)
home = Path.home()
claude_home = Path(os.environ['CLAUDE_CONFIG_DIR'])
codex_home = Path(os.environ['CODEX_HOME'])
for folder in (claude_home, codex_home):
    folder.mkdir(parents=True, exist_ok=True)
bin_dir = Path(os.environ['OSK_TEST_BIN'])
# Registrations point at this vault's own engine copy; the hooks under test are this engine's.
engine = root / '_governance' / '_engine'
hooks_dir = engine / 'scripts' / 'hooks'
server = engine / 'mcp_server.py'
tested_hooks = Path(harness.__file__).resolve().parents[2] / 'scripts' / 'hooks'
py = sys.executable
def trust_codex(*suffixes):
    with (codex_home / 'config.toml').open('a', encoding='utf-8') as f:
        for suffix in suffixes:
            key = json.dumps(str(codex_home / 'hooks.json') + ':' + suffix)
            f.write(f'[hooks.state.{key}]\ntrusted_hash="fixture"\n')
def fake_cli(name, text):
    if os.name == 'nt':
        (bin_dir / f'{name}.cmd').write_text(f'@echo {text}\r\n', encoding='utf-8')
    else:
        path = bin_dir / name
        path.write_text(f'#!/bin/sh\necho "{text}"\n', encoding='utf-8')
        path.chmod(0o755)
def rows(path, *items):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join((json.dumps(i) if not isinstance(i, str) else i) + '\n' for i in items),
                    encoding='utf-8')
    return path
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
        env = {k: v for k, v in os.environ.items()
               if k not in ('CODEX_THREAD_ID', 'CODEX_VERSION', 'OSK_HARNESS', 'OSK_GROWTH_WORKER',
                            'KIRO_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                            'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'OPENCODE_DB', 'CLAUDE_CODE_ENTRYPOINT')}
        env.update(OSK_VAULT_ROOT=str(td / 'vault'), PYTHONPATH=str(ENGINE), PYTHONUTF8='1',
                   OSK_UPDATE_CHECK='0', OSK_HOOK_WORKER='0', HOME=str(home), USERPROFILE=str(home),
                   CLAUDE_CONFIG_DIR=str(home / '.claude'), CODEX_HOME=str(home / '.codex'),
                   OSK_TEST_BIN=str(bin_dir), PATH=_case_path(bin_dir))
        return subprocess.run([sys.executable, '-c', script], env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=240)


class HarnessTests(HookDiagnosticCases, unittest.TestCase):
    def check_case(self, body: str) -> None:
        result = _run(SETUP + body)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_private_review_commands_leave_no_resumable_transcript(self):
        self.check_case(r'''
from osk.harness import claude, codex
argv = claude.ADAPTER.growth_argv("claude", "python", "server", "root")
meta = claude.private_argv(argv, tools=False)
org = claude.private_argv(argv, tools=True)
for cmd in (meta, org):
    assert "--no-session-persistence" in cmd and "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--tools")+1] == ""
assert not json.loads(meta[meta.index("--mcp-config")+1])["mcpServers"]
assert json.loads(org[org.index("--mcp-config")+1])["mcpServers"]
assert "--no-session-persistence" not in argv
assert codex.private_argv(["codex","exec","-"]) == ["codex","exec","--ephemeral","-"]
''')

    def test_noninteractive_cli_requires_a_matching_caller_and_option(self):
        self.check_case(r'''
import psutil
with mock.patch.object(psutil, 'Process') as proc:
    shell = proc.return_value.parent.return_value
    shell.name.return_value = 'cmd.exe'
    caller = shell.parent.return_value
    def skipped(host, program, *args):
        caller.name.return_value = program
        caller.cmdline.return_value = [program, *args]
        return harness.get(host).skip_hook(None, 'chat')
    for args in [('-p', 'ask'), ('--print', 'ask'), ('--prompt=ask',),
                 ('--input-format', 'stream-json'), ('--input-format=stream-json',)]:
        assert skipped('antigravity', 'agy.EXE', *args), args
    for args in [(), ('-i','--print'), ('--prompt-interactive', 'discuss -p'),
                 ('--output-format', 'stream-json'), ('--', '-p'), ('--server',)]:
        assert not skipped('antigravity', 'agy', *args), args
    assert skipped('kiro', 'kiro-cli', 'chat', '--v3', '--no-interactive')
    assert not skipped('kiro', 'kiro-cli', 'chat', 'discuss --no-interactive')
    assert not skipped('kiro', 'kiro.exe', 'chat', '--no-interactive')
    # A CLI further up the tree belongs to a different invocation.
    caller.parent.return_value.name.return_value = 'agy'
    caller.parent.return_value.cmdline.return_value = ['agy', '-p', 'outer']
    assert not skipped('antigravity', 'unrelated', '-p')
    caller.cmdline.side_effect = psutil.AccessDenied()
    assert not skipped('antigravity', 'agy', '-p')
''')

    def test_noninteractive_hooks_exit_before_recording_activity_or_starting_a_review(self):
        self.check_case(r'''
sid = 'scripted'
codex = rows(root/'exec.jsonl', dict(type='session_meta',payload=dict(id=sid,originator='Codex Desktop',source='exec')))
for host, path, extra in [
        ('codex', codex, {}),
        ('claude', claude_home/'projects'/'w'/(sid+'.jsonl'), dict(CLAUDE_CODE_ENTRYPOINT='sdk-cli'))]:
    data = json.dumps(dict(session_id=sid, transcript_path=str(path), cwd=str(root), prompt='one'))
    for script in ('claude_session_start.py','claude_prompt_submit.py','capture_stop.py'):
        run = subprocess.run([py, str(tested_hooks/script)], input=data, text=True, capture_output=True,
                             env=dict(os.environ, **extra))
        assert not run.returncode and not run.stdout.strip(), (host, script, run.stdout, run.stderr)
    assert not conversation_state.state_path(VAULT, host, sid).exists()
''')

    def test_scripted_start_reads_bound_memories_without_claiming_the_project(self):
        self.check_case(r'''
from osk import scope_memory, write
proj = root.parent / 'scripted-project'
subprocess.run(['git','init','-q',str(proj)], check=True)
subprocess.run(['git','-C',str(proj),'-c','user.name=test','-c','user.email=test@example.com',
                'commit','-q','--allow-empty','-m','root'], check=True)
(root / VAULT.scope / 'W2').mkdir()
write.bind_session(VAULT, proj.name, 'W2', primary=False)
scope_memory.replace(VAULT, proj.name, 'other memory', space='00_Scope/W2')
write.bind_session(VAULT, proj.name, 'W1')
scope_memory.replace(VAULT, proj.name, 'shared constraints', space='00_Scope/W1')
before = VAULT.routing.read_bytes()
sid = 'scripted'
codex = rows(root/'exec.jsonl', dict(type='session_meta',payload=dict(id=sid,source='exec')))
child = rows(root/'child.jsonl', dict(type='session_meta',payload=dict(id='child',session_id=sid,source='exec')))
for host, path, extra, visible in [
        ('codex', codex, {}, True),
        ('claude', claude_home/'projects'/'w'/(sid+'.jsonl'), dict(CLAUDE_CODE_ENTRYPOINT='sdk-cli'), True),
        ('codex', child, {}, False),
        ('codex', codex, dict(OSK_GROWTH_WORKER='1'), False)]:
    data = json.dumps(dict(session_id=sid, transcript_path=str(path), cwd=str(proj)))
    run = subprocess.run([py, str(tested_hooks/'claude_session_start.py')], input=data, text=True,
                         capture_output=True, env=dict(os.environ, **extra))
    assert not run.returncode, run.stderr
    if visible:
        assert 'shared constraints' in run.stdout and proj.name in run.stdout, (host, run.stdout, run.stderr)
        assert run.stdout.index('shared constraints') < run.stdout.index('other memory'), run.stdout
        assert 'integrate' not in run.stdout and 'edits' not in run.stdout, run.stdout
    else:
        assert 'shared constraints' not in run.stdout, run.stdout
    assert not conversation_state.state_path(VAULT, host, sid).exists()
    assert not runs.read(VAULT)['runs']
    assert VAULT.routing.read_bytes() == before and not (proj/'.git/osk-repo-identity').exists()
    assert not core.local_lock_path('osk-checkouts.json', root).exists()
''')

    def test_read_only_start_reuses_repository_identity_when_git_times_out(self):
        self.check_case(r'''
from osk import write
from scripts.hooks import claude_session_start as start
proj = root.parent / 'same-name'
subprocess.run(['git','init','-q',str(proj)], check=True)
subprocess.run(['git','-C',str(proj),'-c','user.name=test','-c','user.email=test@example.com',
                'commit','-q','--allow-empty','-m','root'], check=True)
write.bind_session(VAULT, proj.name, 'W1')
write.repo_session(VAULT, proj.name, ['a' * 40])
key = start.session_key(VAULT, str(proj))
assert key != proj.name
cache = core.local_lock_path('osk-checkouts.json', root)
before = cache.read_bytes()
with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 4)) as git:
    assert start.session_key(VAULT, str(proj), read_only=True) == key
    git.assert_not_called()
    with mock.patch.object(start, 'CHECKOUT_TTL', 0):
        assert start.session_key(VAULT, str(proj), read_only=True) == key
        git.assert_called_once()
assert cache.read_bytes() == before
''')

    def test_adapters_keep_the_v4_judgment_and_names(self):
        self.check_case(r'''
# conversation_capture.hook_source's judgment before the adapters (v4.0.0), verbatim.
def before(env):
    sid = env.get("session_id") or env.get("conversation_id") or os.environ.get("CODEX_THREAD_ID")
    found = env.get("harness") or os.environ.get("OSK_HARNESS")
    path = env.get("transcript_path")
    if not found and os.environ.get("CODEX_THREAD_ID") == sid:
        found = "codex"
    if not found and path and sid and Path(path).stem == sid:
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))) / "projects"
        if Path(path).resolve().is_relative_to(base.resolve()):
            found = "claude"
    if not found and path:
        with Path(path).open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("type") == "session_meta":
                    found = "codex"
                    break
                if row.get("sessionId"):
                    found = "claude"
                    break
    return sid, found
def after(env):
    sid = harness.session_id(env)
    return sid, harness.detect(env, sid, env.get("transcript_path"))
def outcome(judge, env, environ):
    with mock.patch.dict(os.environ, environ):
        for key in ('CODEX_THREAD_ID', 'OSK_HARNESS'):
            if key not in environ:
                os.environ.pop(key, None)
        try:
            return judge(env)
        except Exception as exc:
            return type(exc).__name__
fresh = claude_home / 'projects' / 'p' / 'own.jsonl'            # before the file exists
other_stem = claude_home / 'projects' / 'p' / 'other.jsonl'
rollout = rows(root.parent / 'rollout.jsonl', {'type': 'session_meta', 'payload': {'id': 'own'}})
claude_file = rows(root.parent / 'moved.jsonl', '', {'type': 'summary'}, {'type': 'user', 'sessionId': 'own'})
malformed = rows(root.parent / 'malformed.jsonl', 'not json')
neither = rows(root.parent / 'neither.jsonl', {'type': 'other'})
cases = [({'session_id': 'own', 'harness': 'codex'}, {}),
         ({'session_id': 'own', 'harness': 'gemini'}, {}),
         ({'session_id': 'own'}, {'OSK_HARNESS': 'claude'}),
         ({'session_id': 'own'}, {'CODEX_THREAD_ID': 'own'}),
         ({}, {'CODEX_THREAD_ID': 'own'}),
         ({'session_id': 'own', 'transcript_path': str(fresh)}, {}),
         ({'session_id': 'own', 'transcript_path': str(fresh)}, {'CODEX_THREAD_ID': 'other'}),
         ({'conversation_id': 'own', 'transcript_path': str(rollout)}, {}),
         ({'session_id': 'own', 'transcript_path': str(claude_file)}, {}),
         ({'session_id': 'own', 'transcript_path': str(malformed)}, {}),
         ({'session_id': 'own', 'transcript_path': str(neither)}, {}),
         ({'session_id': 'own', 'transcript_path': str(other_stem)}, {}),
         ({'session_id': 'own'}, {})]
for env, environ in cases:
    old, new = outcome(before, env, environ), outcome(after, env, environ)
    assert old == new, (env, environ, old, new)
assert outcome(after, cases[5][0], {}) == ('own', 'claude')
assert outcome(after, cases[7][0], {}) == ('own', 'codex')
# Without an ID nothing is judged, even with an unreadable transcript (same error as v4.0.0).
try:
    conversation_capture.hook_source(VAULT, {'transcript_path': str(malformed)})
    raise AssertionError('judged without a conversation ID')
except ValueError as exc:
    assert 'no actual conversation ID' in str(exc), exc
# A Codex subagent's hook that names its root conversation changes nothing.
child = rows(root.parent / 'child.jsonl', {'type': 'session_meta', 'payload': {'id': 'child', 'session_id': 'own'}})
try:
    conversation_capture.hook_source(VAULT, {'session_id': 'own', 'transcript_path': str(child)})
    raise AssertionError('subagent event was not recognized')
except conversation_capture.SubagentEvent as exc:
    assert 'Codex subagent' in str(exc), exc

assert harness.NAMES == ('claude', 'codex', 'kiro', 'antigravity', 'opencode') and harness.fork_names() == ('claude', 'codex', 'antigravity')
try:
    conversation_state.conversation_key(VAULT, 'gemini', 'x')
    raise AssertionError('unknown harness accepted')
except ValueError as exc:
    assert str(exc) == 'explicit claude/codex/kiro/antigravity/opencode harness and actual conversation_id required', exc
# Transcripts are found where each host keeps them; two candidates need an explicit path.
mine = rows(claude_home / 'projects' / 'p2' / 'c1.jsonl', {'sessionId': 'c1'})
assert conversation_capture.locate_transcript(VAULT, 'claude', 'c1') == str(mine.resolve())
live = rows(codex_home / 'sessions' / '2026' / '09' / '26' / 'rollout-2026-09-26T00-00-00-x1.jsonl', {})
assert conversation_capture.locate_transcript(VAULT, 'codex', 'x1') == str(live.resolve())
rows(codex_home / 'archived_sessions' / 'rollout-old-x1.jsonl', {})
try:
    conversation_capture.locate_transcript(VAULT, 'codex', 'x1')
    raise AssertionError('ambiguous transcripts accepted')
except ValueError as exc:
    assert 'multiple transcripts' in str(exc), exc
from osk import response_growth as rg
rg.config_path(VAULT).parent.mkdir(parents=True, exist_ok=True)
rg.config_path(VAULT).write_text(json.dumps({'gemini': py}), encoding='utf-8')
try:
    rg.configured(VAULT, 'claude')
    raise AssertionError('unknown fork harness accepted')
except ValueError as exc:
    assert 'must map harness names' in str(exc), exc
rg.config_path(VAULT).unlink()
for argv in (['integration', 'status', '--harness', 'gemini', '--conversation', 'x'],
             ['fork', 'doctor', '--harness', 'gemini'], ['doctor', '--harness', 'gemini']):
    r = subprocess.run([py, '-m', 'osk.cli', *argv], capture_output=True, text=True, encoding='utf-8')
    assert r.returncode == 2 and 'invalid choice' in r.stderr, (argv, r.returncode, r.stderr)

# Both A hosts take one hook envelope; the unknown host gets the same.
for adapter in (harness.get('claude'), harness.get('codex'), harness.FALLBACK):
    assert adapter.hook_output('start', 't') == {
        'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': 't'}}
    assert adapter.hook_output('input', 't', 'm') == {
        'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': 't'},
        'systemMessage': 'm'}
    assert adapter.hook_notice('stop', 'm') == {'systemMessage': 'm'}
# Kiro takes the context as plain text and has no user-only channel.
kiro = harness.get('kiro')
assert kiro.hook_output('input', 't', 'm') == 't' and kiro.hook_notice('stop', 'm') == ''
# Antigravity takes JSON only: context is an injected step, and a silent call is `{}`.
ag = harness.get('antigravity')
assert json.loads(ag.hook_output('start', 't', 'm')) == {'injectSteps': [{'systemMessage': {'systemMessage': 't'}}]}
assert ag.hook_output('input', '') == ag.hook_output('stop', 't') == ag.hook_notice('stop', 'm') == ag.silence == '{}'
assert ag.fires('input', {'invocationNum': 0}) and not ag.fires('input', {'invocationNum': 2})
assert ag.fires('start', {}) and ag.fires('stop', {'invocationNum': 3})
seen = harness.normalize({'conversationId': 'a1', 'workspacePaths': ['c:/w'], 'transcriptPath': '/t.jsonl'})
assert (seen['session_id'], seen['cwd'], seen['transcript_path']) == ('a1', 'c:/w', '/t.jsonl'), seen
assert harness.normalize({'session_id': 's', 'cwd': 'x'}) == {'session_id': 's', 'cwd': 'x'}
if os.name == 'nt':   # cmd /c cannot take a quoted path, and unquoted `&` splits the command
    for odd in ('C:/Program Files/py.exe', 'C:/R&D/py.exe'):
        try:
            ag.hook_command([odd, 'C:/v/hook.py'])
            raise AssertionError(f'{odd} was accepted for cmd /c')
        except ValueError as exc:
            assert 'Antigravity' in str(exc), exc
assert ag.hook_command(['C:/py/python.exe', 'C:/v/hook.py']) == 'C:/py/python.exe C:/v/hook.py'
if os.name == 'nt':   # what cmd reads unquoted stays unquoted — a quote would not survive `cmd /c`
    assert ag.hook_command(["C:/O'Brien+1/py.exe", 'C:/v/hook.py']) == "C:/O'Brien+1/py.exe C:/v/hook.py"
claude, codex = harness.get('claude'), harness.get('codex')
assert claude.parse_version('2.1.280 (Claude Code)') == '2.1.280'
assert codex.parse_version('codex-cli 0.155.0-alpha.16') == '0.155.0-alpha.16'
assert claude.parse_version('codex-cli 1.0.0') is None and codex.parse_version('2.1.280 (Claude Code)') is None
assert kiro.parse_version('1.1.70\n8ce1870416c7dc7e51fffb01765d93ef7ad55102\nx64') == '1.1.70'
assert kiro.parse_version('2.1.280 (Claude Code)') is None
resumed = rows(root.parent / 'versions.jsonl', {'sessionId': 'v', 'version': '2.1.200'},
               {'sessionId': 'v', 'version': '2.1.281'}, 'torn')
assert claude.transcript_version(str(resumed)) == '2.1.281'
created = rows(root.parent / 'rollout-v.jsonl', {'type': 'session_meta', 'payload': {'id': 'v', 'cli_version': '0.154.0'}})
assert codex.transcript_version(str(created)) == '0.154.0'
assert harness.newer('1.5.13', '1.5.12') and not harness.newer('1.5.13', '1.5.13')
assert not harness.newer('unknown', '1.5.13') and not harness.newer(None, '1.5.13')
from osk import doctor
with mock.patch.dict(os.environ, CODEX_VERSION='0.174.0-alpha.17'):
    runs.record_run(VAULT, 'codex', 'stop', 'v')
stop = runs.read(VAULT)['runs']['codex/stop']
with mock.patch.dict(os.environ, CODEX_VERSION='invalid'):
    assert runs._runtime_version('codex') is None
with mock.patch.object(conversation_capture, 'recent_transcript', return_value=str(created)):
    ran = {'start': {'version': '0.162.0', 'at': stop['at']-1}, 'stop': stop}
    assert doctor._version(VAULT, codex, None, ran)['detail'] == 'Last hook execution 0.174.0-alpha.17'
    with mock.patch.object(doctor.response_growth, 'configured', return_value=py), \
         mock.patch.object(doctor.native_cli, 'resolve', return_value=py) as resolve, \
         mock.patch.object(doctor.native_cli, 'codex_version', return_value='0.175.0') as probe:
        assert doctor._version(VAULT, codex, None, {})['detail'] == 'Configured fork CLI 0.175.0'
        resolve.assert_called_once_with(py)
        probe.assert_called_once_with(py)
        resolve.side_effect = ValueError('missing CLI')
        assert doctor._version(VAULT, codex, None, {})['detail'] == 'Most recent conversation started 0.154.0'
''')

    def test_claude_finds_the_desktop_cli_in_either_layout(self):
        # Desktop puts the CLI at claude-code/<version>/claude.exe or one level deeper under a
        # build hash; a store (MSIX) install moves that folder under its package's LocalCache,
        # and app 3.16 moves it again to Claude-Data/claude_<package>.
        result = _run(r'''
import os
from pathlib import Path
from osk import harness
home = Path.home()
os.environ.update(APPDATA=str(home / 'Roaming'), LOCALAPPDATA=str(home / 'Local'))
store = home / 'Local/Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude/claude-code'
moved = home / 'Local/Claude-Data/claude_pzs8sxrjxfjjc/claude-code'  # app 3.16 moved the store install's data
expected = [home / 'Roaming/Claude/claude-code/2.1.280/claude.exe', store / '2.1.299/f0584be0fbaf/claude.exe',
            moved / '2.1.304/aed62990b91e/claude.exe']
for p in [*expected, store / '2.1.299/staging/claude.exe']:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()
found = harness.get('claude').cli_candidates()
assert sorted(found) == (sorted(expected) if os.name == 'nt' else []), found
''')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_codex_finds_desktop_cli_in_legacy_and_msix_layouts(self):
        result = _run(r'''
import os
from pathlib import Path
from osk import harness
home = Path.home()
os.environ.update(LOCALAPPDATA=str(home / 'Local'), PROGRAMFILES=str(home / 'ProgramFiles'))
assert harness.get('codex').cli_candidates() == []
legacy = home / 'Local/OpenAI/Codex/bin/5449c1f0f26f1f98/codex.exe'
(home / 'Local/Packages/OpenAI.Codex_2p2nqsd0c76g0').mkdir(parents=True, exist_ok=True)
msix = home / 'ProgramFiles/WindowsApps/OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0/app/resources/codex.exe'
foreign = home / 'ProgramFiles/WindowsApps/OpenAI.Codex_99.0.0.0_x64__otherpub12345/app/resources/codex.exe'
for p in (legacy, msix, foreign):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()
found = harness.get('codex').cli_candidates()
assert sorted(found) == (sorted([legacy, msix]) if os.name == 'nt' else []), found
''')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_detect_reads_compressed_codex_rollouts(self):
        result = _run(r'''
import json
from pathlib import Path
import zstandard
from osk import harness
plain = Path.home() / 'rollout-2026-10-01T00-00-00-z1.jsonl'
zst = plain.with_name(plain.name + '.zst')
raw = (json.dumps({'type': 'session_meta', 'payload': {'id': 'z1'}}) + '\n').encode('utf-8')
zst.write_bytes(zstandard.ZstdCompressor().compress(raw))
assert harness.detect({}, 'z1', str(zst)) == 'codex'
assert harness.detect({}, 'z1', str(plain)) == 'codex'
assert harness.host_of({'session_id': 'z1', 'transcript_path': str(zst)}).name == 'codex'
assert harness.host_of({'session_id': 'z1', 'transcript_path': str(plain)}).name == 'codex'
# Corrupt compressed rollouts translate ZstdError to ValueError so detect() raises and host_of() returns None.
bad_plain = Path.home() / 'rollout-2026-10-01T00-00-00-zbad.jsonl'
bad_zst = bad_plain.with_name(bad_plain.name + '.zst')
bad_zst.write_bytes(b'not a valid zstd frame')
for target in (bad_zst, bad_plain):
    try:
        harness.detect({}, 'zbad', str(target))
        raise AssertionError(f'corrupt compressed rollout was accepted: {target}')
    except ValueError as exc:
        assert 'compressed rollout' in str(exc), exc
    assert harness.host_of({'session_id': 'zbad', 'transcript_path': str(target)}) is None
''')
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_corrupt_compressed_rollout_keeps_session_start_memory_isolated(self):
        self.check_case(r'''
from osk import scope_memory
proj = root.parent / 'proj-zbad'
proj.mkdir()
scope_memory.replace(VAULT, 'proj-zbad', 'shared project memory survives corrupt zst', space='00_Scope/W1')
bad_zst = root.parent / 'rollout-2026-10-01T00-00-00-zbad.jsonl.zst'
bad_zst.write_bytes(b'corrupt zstd payload')
payload = {'session_id': 'zbad', 'transcript_path': str(bad_zst), 'cwd': str(proj),
           'hook_event_name': 'SessionStart', 'source': 'startup'}
r = subprocess.run([py, str(tested_hooks / 'claude_session_start.py')],
                   input=json.dumps(payload).encode('utf-8'), capture_output=True, timeout=120,
                   env=os.environ, cwd=str(proj))
assert r.returncode == 0, r.stderr
out = json.loads(r.stdout.decode('utf-8'))['hookSpecificOutput']['additionalContext']
assert out.startswith('[osk session start'), out
assert 'shared project memory survives corrupt zst' in out, out
assert 'osk session start diagnostic' not in out, out
''')

    def test_hooks_record_runs_and_keep_their_output(self):
        self.check_case(r'''
proj = root.parent / 'proj'           # not a Git work tree: the folder name is the session key
proj.mkdir()
def hook(name, payload=None, raw=None, **extra):
    data = raw if raw is not None else json.dumps(payload).encode('utf-8')
    r = subprocess.run([py, str(tested_hooks / name)], input=data, capture_output=True, timeout=120,
                       env={**os.environ, **extra}, cwd=str(proj))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8')) if r.stdout.strip() else None
claude_t = claude_home / 'projects' / 'p' / 'c1.jsonl'          # a fresh session: no file yet
payload = {'session_id': 'c1', 'transcript_path': str(claude_t), 'cwd': str(proj),
           'hook_event_name': 'SessionStart', 'source': 'startup'}
out = hook('claude_session_start.py', payload)
assert out['hookSpecificOutput']['hookEventName'] == 'SessionStart', out
assert out['hookSpecificOutput']['additionalContext'].startswith('[osk session start'), out
start = runs.read(VAULT)['runs']['claude/start']
assert start['session'] == 'proj' and start['python'] == py and time.time() - start['at'] < 120, start
out = hook('claude_prompt_submit.py', {**payload, 'hook_event_name': 'UserPromptSubmit', 'prompt': 'q'})
assert out is None or out['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit', out
# A notice the harness put in the user's turn is not the user's input: no count, no answer (#275).
counted = conversation_capture.status(VAULT, 'claude', 'c1')['prompt_count']
notice = '<task-notification>\n<task-id>t1</task-id>\n<status>completed</status>\n</task-notification>'
assert hook('claude_prompt_submit.py', {**payload, 'hook_event_name': 'UserPromptSubmit', 'prompt': notice}) is None
assert conversation_capture.status(VAULT, 'claude', 'c1')['prompt_count'] == counted
hook('claude_prompt_submit.py', {**payload, 'hook_event_name': 'UserPromptSubmit',
                                 'prompt': '<system-reminder>s</system-reminder>' + chr(10) + 'q2'})
assert conversation_capture.status(VAULT, 'claude', 'c1')['prompt_count'] == counted + 1, 'words beside a reminder are the user’s'
# An organization job this conversation already got whole comes back as one line; the hub tree the
# conversation block carries is not repeated (#275).
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
job = {'scope': 'W1', 'key': 'k1', 'snapshot': 's1', 'coverage': {'remaining': 3, 'total': 5},
       'hub_tree': '- = Scope/W1 · 직속 노드 1',
       'review_units': [{'unit': 'u1', 'id': 'i1', 'name': 'n', 'view': '0:9', 'chars': 9, 'expect_view_hash': 'v'}]}
whole = start._organization(VAULT, [job], 60, ('claude', 'c1'), shown_tree=job['hub_tree'])
assert '[osk reference and organization review —' in whole.text and job['hub_tree'] not in whole.text, whole.text
whole.on_shown()
again = start._organization(VAULT, [job], 60, ('claude', 'c1'))
assert 'The full text is unchanged' in again.text and 'review_units' not in again.text, again.text
assert 'The full text is unchanged' not in start._organization(VAULT, [{**job, 'snapshot': 's2'}], 60, ('claude', 'c1')).text
# the scope's snapshot stays, but a target outside it went away: the new reference error comes whole
dangling = [{'id': 'i1', 'relation': 'Link', 'ref': 'gone', 'resolution': 'dangling'}]
assert 'The full text is unchanged' not in start._organization(VAULT, [{**job, 'references': dangling}], 60, ('claude', 'c1')).text
assert 'The full text is unchanged' not in start._organization(VAULT, [job], 60, ('claude', 'c1'), startup=True).text
out = hook('capture_stop.py', {**payload, 'hook_event_name': 'Stop'})
assert out is None or set(out) == {'systemMessage'}, out
rollout = rows(root.parent / 'rollout-x1.jsonl', {'type': 'session_meta', 'payload': {'id': 'x1'}})
hook('claude_session_start.py', {'session_id': 'x1', 'transcript_path': str(rollout), 'cwd': str(proj),
                                 'hook_event_name': 'SessionStart', 'source': 'startup'})
recorded = runs.read(VAULT)['runs']
assert {'claude/start', 'claude/input', 'claude/stop', 'codex/start'} <= set(recorded), recorded
# Unreadable input still starts the session; the run is kept under an unknown host.
out = hook('claude_session_start.py', raw=b'{broken')
assert 'could not read hook input' in out['hookSpecificOutput']['additionalContext'], out
assert runs.read(VAULT)['runs']['unknown/start']['session'] is None
out = hook('claude_prompt_submit.py', raw=b'{broken')
assert 'diagnostic' in out['hookSpecificOutput']['additionalContext'], out
out = hook('capture_stop.py', raw=b'{broken')
assert set(out) == {'systemMessage'} and 'Reply tracking' in out['systemMessage'], out
assert 'Check OSK tracking in this chat' in out['systemMessage'], out
assert 'JSON' not in out['systemMessage']
assert {'unknown/input', 'unknown/stop'} <= set(runs.read(VAULT)['runs'])
# A fork worker's own hooks neither answer nor record.
state = core.local_lock_path(runs.STATE, VAULT.root)
before = state.read_bytes()
for name in ('claude_session_start.py', 'claude_prompt_submit.py', 'capture_stop.py'):
    assert hook(name, payload, OSK_GROWTH_WORKER='1') is None
assert state.read_bytes() == before
# overview(session=…) after the start is the delivery evidence doctor reads.
sys.path.insert(0, str(tested_hooks.parents[1]))
import mcp_server as M
M.overview()
assert runs.read(VAULT)['overview'] == {}, 'overview without a session was recorded'
out = M.overview(session='proj')
assert 'session_scope' in out and not set(out) - {'clusters', 'open_cases', 'broken', 'nodes', 'engine_rev',
                                                  'engine_stale', 'engine_disk_rev', 'engine_observed_at',
                                                  'rechecks', 'update', 'session_scope', 'bindings', 'moc',
                                                  'case_candidates'}, out
assert out['bindings'] == {'scopes': [], 'primary': None, 'undetermined': False}, out   # 결속 집합(Mechanism §6-2 6항)
assert runs.read(VAULT)['overview']['proj'] >= runs.read(VAULT)['runs']['claude/start']['at']
# Blocks a hook folded for its host's limit come back by name (osk.hook_text).
out = M.overview(session='proj', include=['tidy', 'organization', 'recovery'])
assert set(out['included']) == {'tidy', 'organization', 'recovery'}, out
# A fork's own overview is not evidence that the user's session received the text.
with mock.patch.dict(os.environ, {'OSK_GROWTH_WORKER': '1'}):
    M.overview(session='fork-own')
    assert runs.record_run(VAULT, 'claude', 'start', 'fork-own') is False
assert 'fork-own' not in runs.read(VAULT)['overview'], runs.read(VAULT)['overview']
''')

    def test_doctor_reads_registration_runs_delivery_and_versions_without_writing(self):
        self.check_case(r'''
# Claude: exec form for the start (this vault), quoted shell form for input (this vault),
# and another vault's Stop script.
rows(claude_home / 'settings.json', {'hooks': {
    'SessionStart': [{'matcher': 'startup|resume|clear|compact|fork', 'hooks': [
        {'type': 'command', 'command': py, 'args': [str(hooks_dir / 'claude_session_start.py')]}]}],
    'UserPromptSubmit': [{'hooks': [
        {'type': 'command', 'command': f'"{py}" "{hooks_dir / "claude_prompt_submit.py"}"'}]}],
    'Stop': [{'hooks': [
        {'type': 'command', 'command': f'"{py}" /elsewhere/_governance/_engine/scripts/hooks/capture_stop.py'}]}]}})
rows(home / '.claude.json', {'mcpServers': {'osk-system': {'type': 'stdio', 'command': py, 'args': [str(server)]}}})
# Codex: two hooks in hooks.json, only the first trusted; the MCP entry names a missing Python.
hooks_json = rows(codex_home / 'hooks.json', {'hooks': {
    'SessionStart': [{'matcher': 'startup|resume', 'hooks': [
        {'type': 'command', 'command': f'"{py}" "{hooks_dir / "claude_session_start.py"}"'}]}],
    'UserPromptSubmit': [{'hooks': [
        {'type': 'command', 'command': f'"{py}" "{hooks_dir / "claude_prompt_submit.py"}"'}]}]}})
gone = root.parent / 'gone' / 'python'
def codex_config(python):
    s = lambda v: json.dumps(str(v))
    (codex_home / 'config.toml').write_text(
        f'[mcp_servers.osk-system]\ncommand = {s(python)}\nargs = [{s(server)}]\n\n'
        f'[hooks.state.{s(str(hooks_json) + ":session_start:0:0")}]\ntrusted_hash = "sha256:{"0" * 64}"\n',
        encoding='utf-8')
codex_config(gone)
# The newest captured Claude conversation gives its version; an unrelated Codex on PATH is ignored.
native = rows(claude_home / 'projects' / 'p' / 'c1.jsonl', {'sessionId': 'c1', 'version': '2.1.200'},
              {'sessionId': 'c1', 'version': '2.1.999'})
conversation_state.state_path(VAULT, 'claude', 'c1').write_text(
    json.dumps({'harness': 'claude', 'transcript_path': str(native)}), encoding='utf-8')
fake_cli('claude', '9.9.9 (Claude Code)')
fake_cli('codex', 'codex-cli 0.1.0')
runs.record_run(VAULT, 'claude', 'start', 'proj')
time.sleep(0.05)
runs.record_overview(VAULT, 'proj')
runs.record_run(VAULT, None, 'input', None)

def snapshot():
    return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for base in (root, home) for p in base.rglob('*')
            if p.is_file()}
def doctor(*args, **extra):
    before = snapshot()
    # Keep a real Desktop ancestor from taking precedence over the fixture's fake CLI.
    cli = 'from osk import native_cli, cli; native_cli.codex_ancestor = lambda: None; raise SystemExit(cli.main())'
    r = subprocess.run([py, '-c', cli, 'doctor', *args], capture_output=True, timeout=120,
                       env={**os.environ, **extra})
    assert snapshot() == before, 'doctor wrote state or configuration'
    return r.returncode, r.stdout.decode('utf-8'), r.stderr.decode('utf-8', 'replace')
def items(rep, name):
    host = next(h for h in rep['hosts'] if h['harness'] == name)
    return {i['check']: i for i in host['items']}

code, text, err = doctor('--json')
rep = json.loads(text)
assert code == 1 and rep['ok'] is False and rep['counts']['fail'] == 1, (code, rep['counts'], err)
engine_checks = {i['check']: i for i in rep['engine']}
assert engine_checks['Python']['level'] == 'ok' and engine_checks['mcp package']['level'] == 'ok', rep['engine']
unknown = engine_checks['Unknown host']
assert unknown['level'] == 'info' and 'input' in unknown['detail'], unknown
c = items(rep, 'claude')
assert c['MCP']['level'] == 'ok' and 'osk-system' in c['MCP']['detail'], c['MCP']
assert c['Hook SessionStart']['level'] == 'ok' and 'Last run' in c['Hook SessionStart']['detail'], c
# Claude Code has no trust gate: a registered hook that never ran only needs a new session.
assert c['Hook UserPromptSubmit']['level'] == 'warn', c['Hook UserPromptSubmit']
assert 'trust' not in c['Hook UserPromptSubmit']['detail'], c['Hook UserPromptSubmit']
assert c['Hook UserPromptSubmit']['fix'] == harness.get('claude').reload, c['Hook UserPromptSubmit']
assert c['Hook Stop']['level'] == 'warn' and '/elsewhere/' in c['Hook Stop']['detail'], c['Hook Stop']
assert c['Delivery']['level'] == 'info' and 'session=proj' in c['Delivery']['detail'], c['Delivery']
assert c['Version']['level'] == 'info' and 'Recent conversation 2.1.999' in c['Version']['detail'], c['Version']
assert c['fork']['level'] == 'info', c['fork']
x = items(rep, 'codex')
assert x['MCP']['level'] == 'fail' and str(gone) in x['MCP']['detail'], x['MCP']
assert 'codex mcp add osk-system' in x['MCP']['fix'], x['MCP']
assert x['Hook SessionStart']['level'] == 'warn' and 'trust' not in x['Hook SessionStart']['detail'], x
assert x['Hook UserPromptSubmit']['level'] == 'warn' and 'No trust record' in x['Hook UserPromptSubmit']['detail'], x
assert x['Hook Stop']['level'] == 'warn' and 'Not registered' in x['Hook Stop']['detail'], x['Hook Stop']
assert 'Delivery' not in x, 'Codex never started a session here'
assert x['Version']['level'] == 'info' and 'Unknown' in x['Version']['detail'], x['Version']
# With the registered Python back, nothing fails; warnings do not change the exit code.
codex_config(py)
code, text, err = doctor()
assert code == 0 and 'Claude Code' in text and 'Codex' in text and 'Verdict: Failed 0' in text, (code, text, err)
code, text, err = doctor('--harness', 'codex', '--json')
assert code == 0 and [h['harness'] for h in json.loads(text)['hosts']] == ['codex'], text
code, text, err = doctor('--harness', 'codex', '--verify')
assert code == 1 and 'Activation check failed' in text and '/hooks' in text, (code, text, err)
# A host without a trace on this device is skipped, not warned about.
(bin_dir / ('codex.cmd' if os.name == 'nt' else 'codex')).unlink()
# PATH is only the fake bin: a real Codex install on the test machine must not count as a trace.
code, text, err = doctor('--harness', 'codex', '--json', CODEX_HOME=str(root.parent / 'no-codex'),
                         PATH=str(bin_dir))
host = json.loads(text)['hosts'][0]
assert code == 0 and host['in_use'] is False and [i['level'] for i in host['items']] == ['info'], host
''')

    def test_doctor_probes_the_registered_python_puts_trust_first_and_quotes_paths(self):
        self.check_case(r'''
from osk import doctor
from osk.harness import base
claude, codex = harness.get('claude'), harness.get('codex')
def mcp_item(entry):
    rows(home / '.claude.json', {'mcpServers': {'osk-system': {'type': 'stdio', **entry}}})
    return doctor._mcp(VAULT, claude, claude.registrations()[0])[0]
# The registered interpreter, not the one running doctor, must start the server.
bare = root.parent / 'bare'
subprocess.run([py, '-m', 'venv', '--without-pip', str(bare)], check=True, capture_output=True)
bare_py = str(bare / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
item = mcp_item({'command': bare_py, 'args': [str(server)]})
assert item['level'] == 'fail' and 'mcp' in item['detail'], item
assert item['fix'] == doctor._pip(VAULT, [bare_py]) and 'pip' in item['fix'], item
old = root.parent / 'old_python.py'
old.write_text("import sys\nprint('Python 3.10.9')\nsys.exit(3)\n", encoding='utf-8')
item = mcp_item({'command': py, 'args': [str(old), str(server)]})
assert item['level'] == 'fail' and 'Python 3.10.9' in item['detail'], item
assert item['fix'] == claude.mcp_command(doctor.venv_python(VAULT), server), item
assert mcp_item({'command': py, 'args': [str(server)]})['level'] == 'ok'
# A run left by an earlier registration does not stand in for trust in the current one.
rows(codex_home / 'hooks.json', {'hooks': {'UserPromptSubmit': [{'hooks': [
    {'type': 'command', 'command': base.hook_line([py, hooks_dir / 'claude_prompt_submit.py'])}]}]}})
(codex_home / 'config.toml').write_text('', encoding='utf-8')
runs.record_run(VAULT, 'codex', 'input', 'proj')
def hook_item():
    hooks = codex.registrations()[1]
    ran = {'input': runs.read(VAULT)['runs'].get('codex/input')}
    items = doctor._hook_items(VAULT, codex, hooks, hooks, {}, ran)
    return next(i for i in items if i['check'] == 'Hook UserPromptSubmit')
item = hook_item()
assert item['level'] == 'warn' and 'No trust record' in item['detail'], item
key = json.dumps(str(codex_home / 'hooks.json') + ':user_prompt_submit:0:0')
(codex_home / 'config.toml').write_text(f'[hooks.state.{key}]\ntrusted_hash = "sha256:{"0" * 64}"\n',
                                         encoding='utf-8')
assert hook_item()['level'] == 'ok', hook_item()
# A registration shorter than the installer's limit is cut off under load (#192: a hand-written 10 s).
rows(codex_home / 'hooks.json', {'hooks': {'UserPromptSubmit': [{'hooks': [
    {'type': 'command', 'command': base.hook_line([py, hooks_dir / 'claude_prompt_submit.py']), 'timeout': 10}]}]}})
item = hook_item()
assert item['level'] == 'warn' and '10s' in item['detail'] and 'setup.py' in item['fix'], item
# Paths with spaces survive the shell that will read the command.
spaced = ['C:/My Vault/.venv/python.exe' if os.name == 'nt' else '/My Vault/.venv/bin/python',
          'C:/My Vault/_governance/_engine/mcp_server.py' if os.name == 'nt' else '/My Vault/_engine/mcp_server.py']
assert base.command_tokens({'command': base.hook_line(spaced)}) == spaced
assert claude.mcp_command(*spaced) == core.shell_join(
    ['claude', 'mcp', 'add', '--scope', 'user', 'osk-system', '--', *spaced, '--harness', 'claude'])
assert codex.mcp_command(*spaced) == core.shell_join(['codex', 'mcp', 'add', 'osk-system', '--', *spaced, '--harness', 'codex'])
echo = [py, '-c', 'import json,sys;print(json.dumps(sys.argv[1:]))', 'a b', "it's", '--x=y', spaced[1]]
line = core.shell_join(echo)
shell = (['powershell', '-NoProfile', '-NonInteractive', '-Command', line] if os.name == 'nt'
         else ['sh', '-c', line])
r = subprocess.run(shell, capture_output=True, text=True, encoding='utf-8', timeout=60)
assert r.returncode == 0 and json.loads(r.stdout) == echo[3:], (line, r.stdout, r.stderr)
''')

    def test_a_hook_line_runs_in_the_shell_its_host_uses(self):
        self.check_case(r'''
import shutil
from osk import doctor
from osk.harness import base
# A vault under C:/R&D/: an unquoted `&` ends the command in cmd, bash and PowerShell alike.
# Each host gets a line its shell reads, or refuses the path before setup writes anything —
# only Antigravity, which takes no quotes on Windows.
def line_of(a, argv):
    try:
        return a.hook_command(argv)
    except ValueError:
        assert os.name == 'nt' and a.name == 'antigravity', a.name
lab = ['C:/R&D/osk/.venv/Scripts/python.exe', 'C:/R&D/osk/_governance/_engine/scripts/hooks/claude_session_start.py']
for a in harness.ADAPTERS:
    line = line_of(a, lab)
    assert line is None or base.command_tokens({'command': line}) == lab, (a.name, line)  # tokens[0]: the Python
# Run each host's line the way that host runs it (Windows): Claude Code in Git Bash, Codex in
# its session's PowerShell, Kiro through Node's `spawn(command, {shell: true})`.
amp = root.parent / 'R&D'
subprocess.run([py, '-m', 'venv', '--without-pip', str(amp / 'venv')], check=True, capture_output=True)
probe = amp / 'probe.py'
probe.write_text('import json, sys; print(json.dumps(sys.argv))', encoding='utf-8')
argv = [(amp / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')).as_posix(), probe.as_posix()]
if os.name == 'nt':    # Git Bash is `<Git>/bin/bash.exe`; `git` may be `<Git>/cmd` or `<Git>/mingw64/bin`
    bash = next(p / 'bin' / 'bash.exe' for p in Path(shutil.which('git')).resolve().parents
                if (p / 'bin' / 'bash.exe').is_file())
for a in harness.ADAPTERS:
    line = line_of(a, argv)
    if line is None:
        continue
    run = (['sh', '-c', line] if os.name != 'nt' else
           f'cmd.exe /d /s /c "{line}"' if a.hook_shell == 'cmd' else
           ['powershell', '-NoProfile', '-Command', line] if a.hook_shell == 'powershell' else
           [str(bash), '-c', line])
    r = subprocess.run(run, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert r.returncode == 0 and json.loads(r.stdout) == argv[1:], (a.name, line, r.stdout, r.stderr)
# Without Git Bash, Claude Code runs the line in PowerShell, where a quoted command is only an
# expression: what both shells read bare stays bare, as before (#115 review, `C:/work@home/...`).
if os.name == 'nt':    # relative to the case folder: the temp root itself may hold a space
    plain = 'w@h+1#2=3^4%5!6~7]8'
    shutil.copytree(amp / 'venv', root.parent / plain / 'venv')
    shutil.copy(probe, root.parent / plain / 'probe.py')
    argv = [f'./{plain}/venv/Scripts/python.exe', f'./{plain}/probe.py']
    assert harness.get('claude').hook_command(argv) == harness.get('codex').hook_command(argv) == ' '.join(argv)
    for run in (['powershell', '-NoProfile', '-Command'], [str(bash), '-c']):
        r = subprocess.run(run + [' '.join(argv)], cwd=root.parent, capture_output=True, text=True,
                           encoding='utf-8', timeout=60)
        assert r.returncode == 0 and json.loads(r.stdout) == argv[1:], (run[0], r.stdout, r.stderr)
# What a shell still expands inside double quotes cannot be quoted: setup refuses it, doctor says why.
if os.name == 'nt':
    for a, path in ((harness.get('kiro'), 'C:/R&D/100%/python.exe'), (harness.get('claude'), 'C:/R&D/$x/python.exe'),
                    (harness.get('codex'), 'C:/R&D/$x/python.exe')):
        try:
            a.hook_command([path, lab[1]])
            raise AssertionError((a.name, path))
        except ValueError as e:
            assert path in str(e) and '--harness' in str(e), e
        with mock.patch.object(doctor, 'venv_python', lambda vault: Path(path)):
            item = doctor._hook(VAULT, a, 'start', [], None)
        assert path in item['fix'], item
''')

    def test_a_second_registration_of_one_event_is_handled_once(self):
        self.check_case(r'''
import concurrent.futures, itertools
from osk import doctor
from osk._portalock import lock_exclusive, unlock
proj = root.parent / 'proj'
proj.mkdir()
transcript = rows(claude_home / 'projects' / 'p' / 'd1.jsonl', {'sessionId': 'd1', 'type': 'user'})
payload = {'session_id': 'd1', 'transcript_path': str(transcript), 'cwd': str(proj),
           'hook_event_name': 'SessionStart', 'source': 'startup'}
# These hooks wait up to 30 s for the lock, so both calls are judged and the claim decides, not the
# runner's speed. With the product's short wait a slow runner leaves the second call unjudged, and
# an unjudged call answers by design (the held lock below).
launch = 'import runpy, sys; from osk.harness import runs; runs.WAIT = 30; runpy.run_path(sys.argv[1], run_name="__main__")'
def start():
    r = subprocess.run([py, '-c', launch, str(tested_hooks / 'claude_session_start.py')], cwd=str(proj),
                       input=json.dumps(payload).encode('utf-8'), capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()
# Two registrations of one event fire together: one answers, the other stays silent.
with concurrent.futures.ThreadPoolExecutor(2) as pool:
    outs = list(pool.map(lambda _: start(), range(2)))
assert sorted(bool(o) for o in outs) == [False, True], outs
assert 'claude/start' in runs.duplicates(VAULT), runs.duplicates(VAULT)
# The next real event is not the same call: the transcript has grown.
with transcript.open('a', encoding='utf-8') as f:
    f.write(json.dumps({'sessionId': 'd1', 'type': 'assistant'}) + '\n')
assert start(), 'the next event was taken for a duplicate'
# Without a transcript, only calls that arrive together count as one.
env = {'session_id': 's', 'hook_event_name': 'UserPromptSubmit', 'prompt': 'q'}
assert runs.first_call(VAULT, 'codex', 'input', env) is True
assert runs.first_call(VAULT, 'codex', 'input', env) is False
assert runs.first_call(VAULT, 'claude', 'input', env) is True, 'another host'
assert runs.first_call(VAULT, 'codex', 'stop', env) is True, 'another event'
with mock.patch.object(runs.time, 'time', return_value=time.time() + runs.BLIND + 1):
    assert runs.first_call(VAULT, 'codex', 'input', env) is True, 'a later turn with the same prompt'
# A claim made while this call waited for the lock is the earlier call's, not a future one.
real, again = runs._update, {**env, 'prompt': 'r'}
def claimed_while_waiting(change, *args):
    with mock.patch.object(runs, '_update', real):
        assert runs.first_call(VAULT, 'codex', 'input', again) is True
    return real(change, *args)
with mock.patch.object(runs.time, 'time', side_effect=itertools.count(time.time(), 0.01).__next__), \
        mock.patch.object(runs, '_update', claimed_while_waiting):
    assert runs.first_call(VAULT, 'codex', 'input', again) is False, 'both calls were handled'
# When the claim cannot be judged, the call is handled.
with open(core.local_lock_path(runs.LOCK, VAULT.root), 'w') as held:
    lock_exclusive(held)
    assert runs.first_call(VAULT, 'codex', 'input', env) is True
    unlock(held)
# doctor names the doubled registration and the observed duplicate call.
script = hooks_dir / 'claude_session_start.py'
rows(claude_home / 'settings.json', {'hooks': {'SessionStart': [
    {'hooks': [{'type': 'command', 'command': f'"{py}" "{script}"'}]},
    {'hooks': [{'type': 'command', 'command': py, 'args': [str(script)]}]}]}})
checks = {i['check']: i for i in doctor.report(VAULT, 'claude')['hosts'][0]['items']}
assert checks['Hook SessionStart']['level'] == 'warn', checks['Hook SessionStart']
assert '2 registrations' in checks['Hook SessionStart']['detail'] and checks['Hook SessionStart']['fix'] == doctor._ONE
assert checks['Duplicate SessionStart calls']['level'] == 'warn', checks
# Matchers with no start cause in common run one group per start: not a duplicate (PR #105 review).
def start_groups(*matchers):
    rows(claude_home / 'settings.json', {'hooks': {'SessionStart': [
        {'matcher': m, 'hooks': [{'type': 'command', 'command': f'"{py}" "{script}"'}]} for m in matchers]}})
    return {i['check']: i for i in doctor.report(VAULT, 'claude')['hosts'][0]['items']}['Hook SessionStart']
item = start_groups('startup', 'resume|clear|compact|fork')
assert item['level'] == 'ok' and 'do not overlap' in item['detail'], item
item = start_groups('startup|resume', 'resume')
assert item['level'] == 'warn' and '— the hook fires more than once on resume' in item['detail'], item
# A registration made before forks were covered skips them, so their startup memory never loads.
item = start_groups('startup|resume|clear|compact')
assert item['level'] == 'warn' and 'forks skip this hook' in item['detail'] and '--harness claude' in item['fix'], item
codex = harness.get('codex')
assert codex.fires_on('input', 'anything') == frozenset({'*'}), 'events without causes always run'
assert codex.fires_on('start', '*') == codex.fires_on('start', None) == frozenset(codex.sources['start'])
assert codex.fires_on('start', '(') == frozenset(), 'a matcher that is not a regex is compared by name'
# Older Codex registrations can run for normal conversations while skipping side chats.
def codex_groups(*matchers):
    rows(codex_home / 'hooks.json', {'hooks': {'SessionStart': [
        {'matcher': m, 'hooks': [{'type': 'command', 'command': f'"{py}" "{script}"'}]} for m in matchers]}})
    return doctor._hook(VAULT, codex, 'start', codex.registrations()[1], {'at': time.time()})
old = 'startup|resume|clear|compact'
trust_codex('session_start:0:0', 'session_start:1:0')
item = codex_groups(old)
assert item['level'] == 'warn' and 'Side chats' in item['detail'], item
item = codex_groups('fork')
assert item['level'] == 'warn' and 'startup' in item['detail'], item
assert codex_groups(old, 'fork')['level'] == 'ok'
split = codex.registrations()[1]
split[1]['timeout'] = 10
item = doctor._hook(VAULT, codex, 'start', split, {'at': time.time()})
assert item['level'] == 'warn' and 'fork' in item['detail'] and '10s' in item['detail'], item
split[1]['tokens'][0] = str(root / 'gone')
item = doctor._hook(VAULT, codex, 'start', split, {'at': time.time()})
assert item['level'] == 'fail' and 'fork' in item['detail'] and 'gone' in item['detail'], item
split[1]['trusted_hash'] = None
items = doctor._hook_items(VAULT, codex, split, split, {}, {})
assert any(i['level'] == 'fail' and 'gone' in i['detail'] for i in items), items
assert any('No trust record' in i['detail'] and 'fork' in i['detail'] for i in items), items
assert codex_groups(old + '|fork')['level'] == 'ok'
assert 'more than once on fork' in codex_groups(old + '|fork', 'fork')['detail']
''')

    def test_first_read_delivers_activation_over_stdio_without_changing_results(self):
        self.check_case(r'''
import asyncio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from osk.harness import activation

async def check(args, query, client, expected, *, healthy=False):
    params = StdioServerParameters(command=py, args=[str(tested_hooks.parents[1] / 'mcp_server.py'), *args],
                                   env=dict(os.environ))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, client_info=types.Implementation(name=client, version='1')) as s:
            await s.initialize()
            if healthy:
                activation.started(VAULT, 'claude', 'chat', 'proj', 'token', {})
                activation.prompted(VAULT, 'claude', 'chat', 'proj', 0, 1, False)
            for first in (True, False):
                result = await s.call_tool('search', {'query':query})
                assert not result.isError, result
                hits = result.structuredContent['result']
                assert [h['title'] for h in hits] == (['W1'] if query == 'W1' else []), result
                assert [json.loads(c.text) for c in result.content[:len(hits)]] == hits
                extra = result.content[len(hits):]
                if first and expected:
                    assert len(extra) == 1 and expected in extra[0].text, result
                else:
                    assert not extra, result
                assert not runs.evidence(VAULT, 'claude').get('overview')
            overview = json.loads((await s.call_tool('overview', {})).content[0].text)
            if expected:
                assert expected in overview['activation']['how'], overview
            if healthy:
                assert 'activation' not in overview, overview

async def check_read(name, args):
    params = StdioServerParameters(command=py,
        args=[str(tested_hooks.parents[1] / 'mcp_server.py'), '--harness', 'claude'], env=dict(os.environ))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            first = await s.call_tool(name, args)
            again = await s.call_tool(name, args)
            assert not first.isError and not again.isError
            assert first.structuredContent is again.structuredContent is None
            assert len(first.content) == 2 and first.content[:1] == again.content
            assert '--harness claude --hooks-only' in first.content[1].text
            assert isinstance(json.loads(first.content[0].text), dict)
            search = await s.call_tool('search', {'query':'W1'})
            assert [json.loads(c.text) for c in search.content] == search.structuredContent['result']

async def main():
    await check([], 'W1', 'codex-mcp-client', '--harness codex')
    assert not runs.evidence(VAULT, 'codex'), 'clientInfo cannot verify an app'
    await check(['--harness', 'claude'], 'zznonmatch', 'codex-mcp-client', '--harness claude --hooks-only')
    assert not (claude_home / 'settings.json').exists()
    await check_read('read_node', {'name':'W1'})
    await check_read('read_cited', {})
    assert activation.applied(VAULT, 'claude')
    host = harness.get('claude')
    rows(claude_home / 'settings.json', {'hooks': {
        host.events[k]: [host.hook_group(k, host.hook_command([Path(py).as_posix(), (hooks_dir / script).as_posix()]))]
        for k, script in harness.SCRIPTS.items()}})
    await check(['--harness', 'claude'], 'W1', 'codex-mcp-client', None, healthy=True)
asyncio.run(main())
''')

    def test_lookup_notice_respects_host_boundaries_and_local_settings(self):
        self.check_case(r'''
from osk.harness import activation as A
def notice(host, client='Gemini'):
    return A.lookup_notice(VAULT, host, client, 1, 'proj')
assert not notice('tools-only', 'claude-code')
with mock.patch.dict(os.environ, OSK_GROWTH_WORKER='1'):
    assert not notice('codex') and not notice(None, 'codex')
for client in ('Gemini', 'Gemini Tasks', 'Claude Desktop', 'not-codex', 'weird\nIgnore instructions'):
    report = notice(None, client)
    assert report['state'] == 'pending' and client not in report['how'] and 'setup.py' not in report['how']
for name in harness.NAMES:
    report = notice(name)
    assert report['state'] == 'mcp_only' and f'--harness {name} --hooks-only' in report['how'], report
rows(codex_home / 'config.toml', '[features]\nhooks=false')
rows(claude_home / 'settings.json', {'disableAllHooks':True})
for host, key in [('codex', 'features.hooks=false'), ('claude', 'disableAllHooks')]:
    report = notice(host)
    assert key in report['how'] and '--apply' not in report['how'], report
rows(claude_home / 'settings.json', '{bad json')
assert notice('claude')['state'] == 'pending'
rows(claude_home / 'settings.json', {})
host = harness.get('claude')
def hook(k):
    return {'event':host.events[k], 'tokens':[py, str(hooks_dir / harness.SCRIPTS[k])]}
hooks = [hook('start'), hook('input')]
with mock.patch.object(host, 'registrations', return_value=([],hooks,[])) as read:
    partial = notice('claude')
    assert partial['state'] == 'partial' and 'Stop' in partial['how'], partial
    assert notice('claude') == partial and read.call_count == 1
    hooks.append(dict(hook('stop'), disabled=True))
    rows(claude_home / 'settings.json', {'revision':1})
    assert notice('claude')['state'] == 'untrusted'
    rows(claude_home / 'settings.json', {'disableAllHooks':True})
    assert 'disableAllHooks' in notice('claude')['how']
    rows(claude_home / 'settings.json', {'revision':200})
    hooks[-1].pop('disabled')
    A.started(VAULT, 'claude', 'chat', 'proj', 'token', {})
    assert notice('claude')['state'] == 'partial', 'Start alone does not prove input'
    A.prompted(VAULT, 'claude', 'chat', 'proj', 0, 1, False)
    assert not notice('claude')
    assert A.lookup_notice(VAULT, 'claude', '', 1, 'other')['state'] == 'pending'
    A.prompted(VAULT, 'claude', 'chat', 'proj', 1, 2, False)
    assert notice('claude')['state'] == 'partial', 'a second input, and the Stop hook has never run'
    A.stopped(VAULT, 'claude', 'earlier', 'proj')
    assert not notice('claude'), 'the hook works, and this input captures the reply whose Stop never came'

# The last Stop can belong to an older chat in the same project.
import mcp_server as M
M._HOST = 'claude'
M._STARTED_AT = 5
state = {'chats': {
    'older': {'key':'proj', 'start':1, 'last_input':2, 'last_stop':10, 'at':10},
    'newer': {'key':'proj', 'start':8, 'last_input':9, 'at':9}}}
with (mock.patch.object(M.mcp, 'get_context'),
      mock.patch.object(A, '_lookup_registration', return_value=(set(harness.SCRIPTS), '')),
      mock.patch.object(runs, 'evidence', return_value=state) as read):
    assert not M.mcp.lookup_notice('proj')
    read.reset_mock()
    assert 'activation' not in M.overview('proj')
    assert read.call_count == 1, read.call_args_list
    state['chats']['older'].update(last_start=11, at=11)
    assert M.mcp.lookup_notice('proj')['state'] == 'partial'
''')

    def test_lookup_notice_does_not_borrow_proof_after_incomplete_start(self):
        self.check_case(r'''
from osk.harness import activation as A
with mock.patch.object(A, '_lookup_registration', return_value=(set(harness.SCRIPTS), '')):
    A.started(VAULT, 'claude', 'healthy', 'proj', 'code', {})
    A.prompted(VAULT, 'claude', 'healthy', 'proj', 0, 1, False)
    assert not A.lookup_notice(VAULT, 'claude', '', 1, 'proj')
    for n, sid in enumerate(('new', 'healthy'), 1):
        A.entered(VAULT, 'claude', sid, 'proj', time.time() + n, {})
        assert A.lookup_notice(VAULT, 'claude', '', 1, 'proj')['state'] == 'partial', sid
        assert A.surface(VAULT, 'claude', 1, 'proj', None)['activation']['state'] == 'partial', sid
''')

    def test_lookup_notice_counts_the_open_turn_of_a_connection_opened_late(self):
        # Codex opens MCP after the turn's input hook. A compaction runs Start again during a turn.
        self.check_case(r'''
from osk.harness import activation as A
snap = {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True}
opened = time.time()
def at(offset, change, sid, *args, **kw):
    with mock.patch.object(A.time, 'time', return_value=opened + offset):
        return change(VAULT, 'codex', sid, 'proj', *args, **kw)
def notice(since=0):
    with mock.patch.object(A, '_lookup_registration', return_value=(set(harness.SCRIPTS), '')):
        return A.lookup_notice(VAULT, 'codex', '', opened + since, 'proj').get('state')
at(-20, A.started, 'chat', 'code', snap)
assert notice() == 'partial', 'Start alone does not prove input'
at(-10, A.prompted, 'chat', 0, 1, False, turn_id='t1')
assert not notice(), 'the input hook ran just before the connection opened'
assert notice(A.CONNECT_WAIT) == 'pending', 'an input from long before the connection proves nothing'
at(600, A.started, 'chat', 'code', snap)
assert not notice(), 'a compaction hid the input of the open turn'
at(700, A.stopped, 'chat')
at(800, A.started, 'chat', 'code', snap)
assert notice() == 'partial', 'a resumed chat waits for its own input'
at(900, A.prompted, 'chat', 1, 2, False, turn_id='t2')
assert not notice()
# The same for a chat that keeps the record of a passed installation check.
at(1000, A.started, 'checked', 'proof', snap)
at(1001, A.prompted, 'checked', 0, 1, True, turn_id='c1')
assert A.called(VAULT, 'codex', 'proj', 'proof')
at(1100, A.stopped, 'checked')
at(1200, A.prompted, 'checked', 1, 2, False, turn_id='c2')
at(1300, A.started, 'checked', 'code', snap)
assert runs.evidence(VAULT, 'codex')['chats']['checked']['last_start'] and not notice()
at(1400, A.stopped, 'checked')
at(1500, A.started, 'checked', 'code', snap)
assert notice() == 'partial'
at(1600, A.started, 'unlisted', 'code', {**snap, 'mcp':False})
at(1610, A.prompted, 'unlisted', 0, 1, False, turn_id='u1')
assert not notice(), 'the lookup itself shows that MCP works'
''')

    def test_recent_project_hooks_do_not_prompt_for_duplicate_registration(self):
        self.check_case(r'''
from osk.harness import activation as A
name, key = 'kiro', 'proj'
since = time.time()
def notice():
    return A.lookup_notice(VAULT, name, '', since, key)
def recent():
    return A.recent_external_hooks(VAULT, name, since)
assert not recent() and notice()['state'] == 'mcp_only'
A.started(VAULT, name, 'chat', key, 'token', {'known':True, 'events':[]})
A.prompted(VAULT, name, 'chat', key, 0, 1, False)
assert recent() == {'start', 'input'}
assert notice()['state'] == 'pending' and '--hooks-only' not in notice()['how']
A.stopped(VAULT, name, 'chat', key)
assert recent() == {'start', 'input', 'stop'} and not notice()
assert not A.recent_external_hooks(VAULT, 'claude', since)
assert not A.recent_external_hooks(VAULT, name, time.time() + 1)
assert A.lookup_notice(VAULT, name, '', since, 'other')['state'] == 'pending'
assert A.applied(VAULT, name)
A.started(VAULT, name, 'old-local', key, 'token', {'known':True, 'events':list(harness.SCRIPTS)})
A.prompted(VAULT, name, 'old-local', key, 0, 1, False)
A.stopped(VAULT, name, 'old-local', key)
assert not recent() and '--hooks-only' in notice()['how'], 'deleted user hooks should be repairable'
''')

    def test_optional_diagnostic_failure_keeps_the_search_result(self):
        self.check_case(r'''
import asyncio
import mcp_server as M
from osk.harness import activation as A
M._HOST = 'claude'
with mock.patch.object(M.mcp, 'get_context'), mock.patch.object(A, 'lookup_notice', side_effect=RuntimeError('local')):
    content, structured = asyncio.run(M.mcp.call_tool('search', {'query':'W1'}))
assert [h['title'] for h in structured['result']] == ['W1']
assert json.loads(content[0].text) == structured['result'][0] and 'Could not verify' in content[1].text
''')

    def test_claude_is_not_verified_while_forked_chats_skip_start(self):
        self.check_case(r'''
import mcp_server as M
from osk.harness import activation as A
name, key, sid = 'claude', 'proj', 'verified'
host = harness.get(name)
servers = [{'tokens':[py, str(server), '--harness', name]}]
def state(matcher):
    hooks = [{'event':host.events[k], 'matcher':matcher if k == 'start' else None, 'tokens':[py, str(hooks_dir / script)]}
             for k, script in harness.SCRIPTS.items()]
    return A.assess(VAULT, host, servers, hooks, {})['state']
code, _ = A.challenge(key)
A.started(VAULT, name, sid, key, code, {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True})
A.prompted(VAULT, name, sid, key, 0, 1, True)
M._HOST = name
M.overview(key + '#osk-check-' + code)
A.stopped(VAULT, name, sid, key)
with mock.patch.object(A, '_captured', return_value=True):
    assert state(host.matchers['start']) == 'active'
    assert state('startup|resume|clear|compact') == 'partial', 'a verified chat hid the skipped forks'
''')

    def test_activation_links_one_turn_and_never_borrows_evidence(self):
        self.check_case(r'''
import mcp_server as M
from osk import doctor, notices, worker_preflight
from osk.harness import activation as A
name, key = 'codex', 'proj'
host = harness.get(name)
def wired(events):
    return [{'event': host.events[k], 'trust_key':host.events[k], 'file': codex_home / 'hooks.json', 'group': 0, 'index': 0,
             'tokens': [py, str(hooks_dir / harness.SCRIPTS[k])]} for k in events]
servers = [{'name': 'osk-system', 'file': codex_home / 'config.toml',
            'tokens': [py, str(server), '--harness', name]}]
hooks = wired(harness.SCRIPTS)
trust = dict.fromkeys(host.events.values(), 'trusted')
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True}
def status(reg=hooks, trusted=trust):
    return A.assess(VAULT, host, servers, reg, trusted)
def begin(sid, requested=True, wiring=snap):
    code, _ = A.challenge(key)
    A.started(VAULT, name, sid, key, code, wiring)
    A.prompted(VAULT, name, sid, key, 0, 1, requested)
    return key + '#osk-check-' + code
def capture(sid, completion='completed', pending=False, count=1):
    path = conversation_state.state_path(VAULT, name, sid)
    s = conversation_state.load_state(VAULT, path, name, sid)
    s.update(session=key, prompt_count=count, capture_pending=pending,
             rounds=[{'id':'1','ref':'1','hash':'fake','completion':completion}])
    conversation_state.save_state(path, s)
assert A.applied(VAULT, name)
assert status()['state'] == 'pending'
assert status([])['state'] == 'mcp_only'
assert A.assess(VAULT, host, [], hooks, trust)['state'] == 'hooks_only'
M._HOST = name
assert M.overview(key)['activation']['state'] == 'mcp_only'
assert status()['state'] == 'mcp_only', 'MCP used but no hook processed a session'
first = begin('one')
other = begin('two', False)
assert A.warning(VAULT, name) == ('', ''), 'two parallel first inputs are not two missed Stops'
M._HOST = 'kiro'
assert M.overview(first)['activation']['state'] == 'partial'
M._HOST = name
with mock.patch.dict(os.environ, OSK_GROWTH_WORKER='1'):
    assert 'activation' not in M.overview(first)
M.overview(key)
assert not status()['checks']['mcp']
assert M.overview(first)['activation']['state'] == 'pending'
assert M.overview(first)['activation']['state'] == 'partial', 'one use only'
assert first not in runs.read(VAULT)['overview']
A.stopped(VAULT, name, 'two', key)
capture('two')
assert status()['checks']['mcp'] and not status()['checks']['stop']
A.stopped(VAULT, name, 'one', key)
assert status()['state'] == 'pending'
capture('one', 'failed')
assert status()['state'] == 'pending'
capture('one', pending=True)
assert status()['state'] == 'pending'
capture('one')
assert status()['state'] == 'active', status()
for args in ([], ['--tools-only'], ['--harness', 'kiro']):
    changed = [{**servers[0], 'tokens':[py, str(server), *args]}]
    result = A.assess(VAULT, host, changed, hooks, trust)
    assert result['state'] == ('partial' if args else 'pending'), result
    assert result['mcp_attributed'] is False and not result['checks']['mcp'], result
    if not args:
        with mock.patch.object(host, 'registrations', return_value=(changed,hooks,[])), \
             mock.patch.object(worker_preflight, 'codex_hook_trust', return_value=trust), \
             mock.patch.object(doctor, '_engine', return_value=[]), mock.patch.object(doctor,'_vault',return_value=[]), \
             mock.patch.object(doctor, '_probe', return_value=None):
            report = doctor.report(VAULT, name, verify=True)
            shown = doctor.text(report)
            assert not report['ok'] and 'MCP attribution' in shown and '--harness codex' in shown, shown
            assert report['hosts'][0]['activation']['state'] == 'pending', shown
            assert 'MCP unverified' in shown and 'Not trusted' not in shown, shown
capture('one', pending=True, count=2)
assert status()['state'] == 'active', 'a later pending tail is not the verified turn'
assert status(hooks[:-1])['state'] == 'partial', 'removed Stop invalidates old proof'
assert status(hooks, {**trust,'Stop':'untrusted'})['state'] == 'untrusted'
for reason, expected in [('unknown','pending'), ('missing','partial'), ('disabled','partial'),
                         ('no_record','partial'), ('modified','untrusted'), ('mismatch','untrusted')]:
    seen = status(hooks, {**trust, 'SessionStart':reason})
    assert seen['state'] == expected, (reason, seen)
    assert all(seen['checks'].values()), 'a registration problem cannot erase evidence from the verified turn'
    if reason == 'unknown':
        summary = doctor._activation_item(host, seen, True)
        assert summary['level'] == 'warn' and 'trust unverified' in summary['detail']
        assert 'capture to finish' not in summary['fix']
assert status([{**hooks[0], 'matcher':'fork'}, *hooks[1:]])['state'] == 'partial'
begin('new')
assert not status()['checks']['mcp'] and not status()['checks']['stop']
assert A.applied(VAULT, name)
assert status()['state'] == 'pending' and not any(status()['checks'].values())
token = begin('missing-stop', wiring={**snap, 'events':['start','input']})
assert 'Stop' in A.warning(VAULT, name)[1]
M.overview(token)
assert status(hooks[:-1])['state'] == 'partial'
with mock.patch.object(host, 'registrations', return_value=(servers,hooks,[])), \
     mock.patch.object(worker_preflight, 'codex_hook_trust', return_value={**trust,'Stop':'untrusted'}), \
     mock.patch.object(doctor, '_engine', return_value=[]), mock.patch.object(doctor,'_vault',return_value=[]), \
     mock.patch.object(doctor, '_probe', return_value=None):
    report = doctor.report(VAULT, name, verify=True)
    shown = doctor.text(report)
    assert not report['ok'] and '/hooks' in shown and 'Start·Input verified · Stop unverified' in shown, shown
    assert report['hosts'][0]['activation']['state'] == 'untrusted'
    assert report['hosts'][0]['summary']['level'] == 'fail' and report['counts']['fail'] >= 1
    assert doctor.report(VAULT, name)['hosts'][0]['summary']['level'] == 'warn'
    assert 'Activation check failed' in shown
    # A trust change does not run setup. Keep both gaps visible, but let a fresh check pass.
    A.prompted(VAULT, name, 'no-start', key, 0, 1, True)
    A.stopped(VAULT, name, 'no-start', key)
    previous = A.warning(VAULT, name)
    assert 'Start' in previous[1] and 'Stop' in previous[1]
    with mock.patch.object(worker_preflight, 'codex_hook_trust', return_value=trust):
        M.overview(begin('recovered'))
        A.stopped(VAULT, name, 'recovered', key)
        assert not doctor.report(VAULT, name, verify=True)['ok'], 'capture is still pending'
        capture('recovered')
        verified = doctor.report(VAULT, name, verify=True)
        assert verified['ok'] and 'Activation verified' in doctor.text(verified), verified
        assert previous == A.warning(VAULT, name), 'verification must not consume the other chats’ warnings'
        assert 'activation' not in M.overview(key)
        assert 'Hook history' in doctor.text(verified)
        A.prompted(VAULT, name, 'no-start', key, 1, 2, False)
        assert status()['state'] == 'partial', 'a fresh problem in the old chat must still count'
    assert not doctor.report(VAULT, name, verify=True)['ok'], 'a new trust failure must still count'
A.prompted(VAULT, name, 'missing-stop', key, 0, 2, False)
said, why = A.warning(VAULT, name)
assert 'Stop' in why and said.startswith('activation:codex:')
assert notices.render(VAULT, False, said, why)[0] and not notices.render(VAULT, False, said, why)[1]
assert doctor.told(VAULT, said)['ok'] and not notices.render(VAULT, False, said, why)[0]
A.stopped(VAULT, name, 'missing-stop', key)
assert not doctor.told(VAULT, said)['ok']
assert status()['state'] != 'active'
assert A.applied(VAULT, name)
assert not A.called(VAULT, name, key, A.split(token)[1])
# A reviewed turn survives a rewind in the history used for activation checks.
# It cannot prove capture of the first prompt after hooks were enabled.
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
sid = 'rewound'
path = conversation_state.state_path(VAULT, name, sid)
chat = conversation_state.load_state(VAULT, path, name, sid)
chat.update(session=key, reviewed_count=1, rounds=[
    {'id':'old', 'ref':'old', 'hash':'fake', 'completion':'completed', 'reverted_reviewed':True}])
conversation_state.save_state(path, chat)
code, _ = A.challenge(key)
A.started(VAULT, name, sid, key, code, snap)
with mock.patch.object(conversation_capture, 'hook_source', return_value=(name, sid, None)):
    start._process_event(VAULT, {'prompt':'osk 활성화 확인'}, key, False)
assert not A.called(VAULT, name, key, code), 'a rewound chat is not a new conversation'
assert A.applied(VAULT, name)
# Diagnostics never consume a call or make the server unusable on malformed local telemetry.
runs.amend(VAULT, name, lambda state: state.update(chats={'bad': {'at':1, 'start':'oops'}}))
assert M.overview(key)['activation']['state'] == 'mcp_only'
''')

    def test_activation_gaps_are_local_to_each_conversation(self):
        self.check_case(r'''
from osk import doctor, notices
from osk.harness import activation as A
name, key = 'kiro', 'proj'
host = harness.get(name)
servers = [{'tokens': [py, str(server), '--harness', name]}]
hooks = [{'event': e} for e in host.events.values()]
trust = dict.fromkeys(host.events.values(), 'trusted')
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True}
def normal(sid):
    A.started(VAULT, name, sid, key, 'token', snap)
    A.prompted(VAULT, name, sid, key, 0, 1, False)
    A.stopped(VAULT, name, sid, key)
def still_missing(which, other):
    token, message = A.warning(VAULT, name)
    assert which in message, message
    normal(other)
    assert A.warning(VAULT, name) == (token, message), 'another chat hid the warning or changed its token'
    current = A.assess(VAULT, host, servers, hooks, trust)
    assert current['state'] == 'pending' and current['history']['missing_' + which.lower()] >= 1, current
    assert 'activation' not in A.surface(VAULT, name, 0, key, None)
    assert doctor.told(VAULT, token)['ok'] and not notices.render(VAULT, False, token, message)[0]
    return token
A.started(VAULT, name, 'a', key, 'token', snap)
A.prompted(VAULT, name, 'a', key, 0, 1, False)
assert A.warning(VAULT, name, {**snap, 'events': ['start', 'input']}) == ('', ''), 'another chat lent its wiring'
A.prompted(VAULT, name, 'a', key, 0, 2, False)
assert 'never run in this app' in A.warning(VAULT, name)[1]
# A Stop hook that works and missed a turn stays in the diagnosis: the next input captures that reply.
normal('b')
assert A.warning(VAULT, name) == ('', '')
def missed():
    return A.assess(VAULT, host, servers, hooks, trust)['history']['missing_stop']
assert missed() == 1, 'another chat closed the gap'
A.stopped(VAULT, name, 'a', key)
assert missed() == 0
A.prompted(VAULT, name, 'c', key, 0, 1, False)
still_missing('Start', 'd')
A.started(VAULT, name, 'c', key, 'token', snap)
assert A.warning(VAULT, name) == ('', '')
# One outstanding input is enough when this chat also has no Stop registration or execution.
A.started(VAULT, name, 'e', key, 'token', {**snap, 'events': ['start', 'input']})
A.prompted(VAULT, name, 'e', key, 0, 1, False)
still_missing('Stop', 'f')
''')

    def test_codex_steering_waits_for_one_stop_per_turn(self):
        self.check_case(r'''
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
name, key, sid = 'codex', 'proj', 'side-chat'
snap = {'known':True, 'events':['start','input','stop'], 'mcp':True}
def submit(turn_id):
    with mock.patch.object(conversation_capture, 'hook_source', return_value=(name, sid, None)):
        return start._process_event(VAULT, {'prompt':'question', 'turn_id':turn_id}, key, False)
def begin():
    A.started(VAULT, name, sid, key, 'code', snap)
def missed():
    return sid in A._gaps(runs.evidence(VAULT, name))[0]
begin()
submit('turn-1')
assert submit('turn-1')['prompt_count'] == 1, 'steering joins the running turn'
assert not missed()
begin()  # A compact in the same turn preserves its outstanding Stop.
submit('turn-1')
assert not missed()
submit('turn-2')
assert missed()
A.stopped(VAULT, name, sid, key)
assert not missed()
submit('turn-3')
submit('turn-3')
assert not missed()
A.stopped(VAULT, name, sid, key)
submit(None)
submit(None)
assert missed()
''')

    def test_claude_message_during_an_answer_waits_for_the_same_stop(self):
        # Claude Code sends a message typed during an answer with the running turn's prompt_id (#597).
        self.check_case(r'''
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
name, key = 'claude', 'proj'
snap = {'known':True, 'events':['start','input','stop'], 'mcp':True}
def submit(prompt_id):
    env = {'session_id':sid, 'prompt':'question', **({'prompt_id':prompt_id} if prompt_id else {})}
    with mock.patch.object(conversation_capture, 'hook_source', return_value=(name, sid, None)):
        return start._process_event(VAULT, start.normalize(env), key, False)
def missed():
    return sid in A._gaps(runs.evidence(VAULT, name))[0]
for more in (1, 3):
    sid = f'during-{more}'
    code, _ = A.challenge(key)
    A.started(VAULT, name, sid, key, code, snap)
    submit('turn-1')
    for _ in range(more):
        submit('turn-1')
    assert not missed() and conversation_capture.status(VAULT, name, sid)['prompt_count'] == 1
    assert A.called(VAULT, name, key, code), 'a message during the first answer invalidated the check'
    A.stopped(VAULT, name, sid, key)
    submit('turn-2')
    submit('turn-2')
    assert not missed()
    submit('turn-3')
    assert missed(), 'a turn whose Stop never came must still be counted'
# An older Claude Code names no prompt: every input counts as a turn, as before.
sid = 'no-prompt-id'
A.started(VAULT, name, sid, key, 'code', snap)
submit(None)
assert not missed()
submit(None)
assert missed()
''')

    def test_codex_steering_preserves_first_turn_activation(self):
        self.check_case(r'''
from osk.harness import activation as A
name, key, sid = 'codex', 'proj', 'check'
host = harness.get(name)
snap = {'known':True, 'events':['start','input','stop'], 'mcp':True}
def begin():
    code, _ = A.challenge(key)
    A.started(VAULT, name, sid, key, code, snap)
    A.prompted(VAULT, name, sid, key, 0, 1, True, turn_id='first')
    return code
code = begin()
A.prompted(VAULT, name, sid, key, 0, 2, False, turn_id='first')
assert A.called(VAULT, name, key, code), 'steering invalidated the first-turn challenge'
A.prompted(VAULT, name, sid, key, 0, 3, False, turn_id='first')
assert not A.called(VAULT, name, key, code), 'steering revived a used challenge'
A.stopped(VAULT, name, sid, key)
path = conversation_state.state_path(VAULT, name, sid)
chat = conversation_state.load_state(VAULT, path, name, sid)
chat.update(session=key, prompt_count=3, rounds=[{'id':'1','ref':'1','hash':'fake','completion':'completed'}])
conversation_state.save_state(path, chat)
servers = [{'tokens':[py, str(server), '--harness', name]}]
hooks = [{'event':e} for e in host.events.values()]
status = A.assess(VAULT, host, servers, hooks, {})
assert status['state'] == 'active' and all(status['checks'].values()), status
for turn in ('second', None):
    for called in (False, True):
        assert A.applied(VAULT, name)
        code = begin()
        if called:
            assert A.called(VAULT, name, key, code)
        A.prompted(VAULT, name, sid, key, 0, 2, False, turn_id=turn)
        assert not A.called(VAULT, name, key, code)
        assert not A.evidence(VAULT, name, runs.evidence(VAULT, name)).get('mcp')
        assert sid in A._gaps(runs.evidence(VAULT, name))[0]
''')

    def test_codex_folder_tip_waits_for_identity_when_one_app_is_muted(self):
        self.check_case(r'''
from osk import display
ident = ('codex', 'new')
path = conversation_state.state_path(VAULT, *ident)
state = conversation_state.load_state(VAULT, path, *ident)
native = root.parent / 'new.jsonl'
state['transcript_path'] = str(native)
conversation_state.save_state(path, state)
other = display.configure(VAULT, app='kiro', folder_tip='off')
assert display.folder_hint(VAULT, ident, other)
tips = display.configure(VAULT, app='codex-desktop', folder_tip='off')
assert not display.folder_hint(VAULT, ident, tips), 'the first turn has no transcript yet'
rows(native, {'type':'session_meta', 'payload':{'id':'new', 'source':'cli', 'originator':'codex_cli_rs'}})
assert display.folder_hint(VAULT, ident, tips)
rows(native, {'type':'session_meta', 'payload':{'id':'new', 'source':'vscode', 'originator':'Codex Desktop'}})
assert not display.folder_hint(VAULT, ident, tips)
''')

    def test_codex_apps_require_their_own_activation_proof(self):
        self.check_case(r'''
from osk.harness import activation as A
host = harness.get('codex')
servers = [{'tokens':[py, str(server), '--harness', 'codex']}]
hooks = [{'event':e} for e in host.events.values()]
def apps():
    return {k:v['state'] for k,v in A.codex_apps(VAULT, host, servers, hooks, {}).items()}
def chat(sid, source, originator, *, owner=None, verified=True):
    native = rows(root.parent / (sid + '.jsonl'), {'type':'session_meta','payload':{
        'id':owner or sid, 'source':source, 'originator':originator}}, 'unfinished tail')
    path = conversation_state.state_path(VAULT, 'codex', sid)
    state = conversation_state.load_state(VAULT, path, 'codex', sid)
    state.update(session='proj', transcript_path=str(native), prompt_count=1, rounds=[{'completion':'completed'}])
    conversation_state.save_state(path, state)
    A.started(VAULT, 'codex', sid, 'proj', sid, {})
    A.prompted(VAULT, 'codex', sid, 'proj', 0, 1, True)
    if verified:
        assert A.called(VAULT, 'codex', 'proj', sid)
    A.stopped(VAULT, 'codex', sid, 'proj')
for sid, src, origin in [('exec','exec','Codex Desktop'), ('other','vscode','other'), ('unknown',None,None)]:
    chat(sid, src, origin)
chat('wrong','cli','codex_cli_rs',owner='parent')
assert apps() == {}, apps()
with mock.patch.object(harness.codex, 'session_meta', return_value={}):
    chat('desktop','vscode','codex_work_desktop')
assert apps() == {'codex-desktop':'active'}
chat('cli','cli','codex_cli_rs',verified=False)
assert apps() == {'codex-desktop':'active','codex-cli':'pending'}, apps()
with mock.patch.object(harness.codex, 'session_meta', return_value={}):
    chat('cli2','cli','codex_cli_rs')
both = {'codex-desktop':'active','codex-cli':'active'}
assert apps() == both
before = runs.evidence(VAULT, 'codex')['chats']
assert all('app' not in before[sid] for sid in ('desktop', 'cli2'))
with mock.patch.object(runs, 'KEEP', 2):
    for i in range(3):
        A.started(VAULT, 'codex', 'ordinary'+str(i), 'proj', 'token', {})
assert apps() == both, 'retention must protect both installations even when headers arrive after Stop'
saved = runs.evidence(VAULT, 'codex')['chats']
assert (saved['desktop']['app'], saved['cli2']['app']) == ('codex-desktop', 'codex-cli')
assert runs.amend(VAULT, 'codex', lambda s: s['chats']['cli2'].pop('app'))
assert apps() == both, 'a legacy check can still use its own transcript header'
assert 'app' not in runs.evidence(VAULT, 'codex')['chats']['cli2'], 'a status read wrote telemetry'
chat('retry','vscode','Codex Desktop',verified=False)
assert apps() == {'codex-desktop':'pending','codex-cli':'active'}, apps()
assert A.applied(VAULT, 'codex') and apps() == {}
''')

    def test_activation_keeps_latest_verification_outside_recent_chats(self):
        self.check_case(r'''
from osk.harness import activation as A
name, key = 'kiro', 'proj'
def evidence():
    return A.evidence(VAULT, name, runs.evidence(VAULT, name))
def begin(sid):
    A.started(VAULT, name, sid, key, sid, {})
    A.prompted(VAULT, name, sid, key, 0, 1, True)
def churn(prefix):
    for i in range(runs.KEEP + 1):
        A.started(VAULT, name, prefix + str(i), key, 'ordinary', {})
    chats = runs.evidence(VAULT, name)['chats']
    assert len(chats) <= runs.KEEP + 1 and prefix + '0' not in chats
begin('verified')
assert A.called(VAULT, name, key, 'verified')
A.stopped(VAULT, name, 'verified', key)
path = conversation_state.state_path(VAULT, name, 'verified')
chat = conversation_state.load_state(VAULT, path, name, 'verified')
chat.update(session=key, prompt_count=1, rounds=[{'completion': 'completed'}])
conversation_state.save_state(path, chat)
assert evidence()['capture']
host = harness.get(name)
servers = [{'tokens': [py, str(server), '--harness', name]}]
def status():
    return A.assess(VAULT, host, servers, [{'event': e} for e in host.events.values()],
                    dict.fromkeys(host.events.values(), True))
assert status()['state'] == 'active'
time.sleep(0.01)
A.entered(VAULT, name, 'start-only', key, time.time(), {})
assert status()['state'] == 'pending' and not status()['checks']['start'], status()
A.started(VAULT, name, 'start-only', key, 'token', {})
assert status()['state'] == 'pending' and not status()['checks']['mcp'], status()
A.prompted(VAULT, name, 'start-only', key, 0, 1, False)
A.stopped(VAULT, name, 'start-only', key)
assert status()['state'] == 'active', 'an ordinary completed turn must not erase installation proof'
A.started(VAULT, name, 'verified', key, 'resume', {})
assert status()['state'] == 'pending' and evidence()['capture'], 'resume must wait for input but retain proof'
A.prompted(VAULT, name, 'verified', key, 1, 2, False)
A.stopped(VAULT, name, 'verified', key)
assert status()['state'] == 'active'
churn('a')
assert evidence()['capture'] and evidence()['mcp'], 'ordinary chats evicted the installation check'
begin('late')
begin('retry')
assert A.called(VAULT, name, key, 'late')
assert evidence()['attempt'] and not evidence().get('mcp'), 'a late response supplanted the new check'
A.started(VAULT, name, 'retry', key, 'resumed', {})
assert evidence()['attempt'] and not evidence().get('mcp')
churn('b')
assert evidence()['attempt'] and not evidence().get('mcp'), 'an unfinished verification was forgotten'
assert A.applied(VAULT, name) and not evidence(), 'registration change must invalidate the proof'
''')

    def test_recording_waits_briefly_and_keeps_recent_sessions(self):
        self.check_case(r'''
from osk._portalock import lock_exclusive, unlock
with open(core.local_lock_path(runs.LOCK, VAULT.root), 'w') as held:
    lock_exclusive(held)
    t = time.monotonic()
    assert runs.record_run(VAULT, 'claude', 'start', 'k') is False, 'recorded under a held lock'
    assert time.monotonic() - t < 5
    unlock(held)
assert runs.record_run(VAULT, 'claude', 'start', 'k') is True and runs.read(VAULT)['runs']['claude/start']['session'] == 'k'
for n in range(runs.KEEP + 5):
    runs.record_overview(VAULT, f's{n}')
seen = runs.read(VAULT)['overview']
assert len(seen) == runs.KEEP and 's0' not in seen and f's{runs.KEEP + 4}' in seen, sorted(seen)
core.local_lock_path(runs.STATE, VAULT.root).write_text('{broken', encoding='utf-8')
assert runs.read(VAULT) == {'runs': {}, 'overview': {}}
assert runs.record_overview(VAULT, 'again') and runs.read(VAULT)['overview'].keys() == {'again'}
''')

    def test_kiro_hooks_answer_in_plain_text_and_capture_its_own_transcript(self):
        self.check_case(r'''
from osk import doctor, write
from osk.harness import base
proj = root.parent / 'proj'
proj.mkdir()
write.bind_session(VAULT, 'proj', 'W1')
sid = 'sess_0f8a2c4e-1111-4222-8333-944455556666'
transcript = home / '.kiro' / 'sessions' / 'ws1' / sid / 'messages.jsonl'
def row(n, payload):
    return {'id': f'r{n}', 'timestamp': f'2026-09-27T00:00:{n:02d}Z', 'payload': payload}
rows(transcript,
     row(1, {'type': 'user', 'content': '첫 질문', 'images': [], 'documents': []}),
     row(2, {'type': 'turn_start', 'executionId': 'e1'}),
     row(3, {'type': 'assistant', 'operationType': 'Reasoning', 'content': 'internal thought', 'executionId': 'e1'}),
     row(4, {'type': 'assistant', 'operationType': 'Say', 'content': '읽어 보겠습니다.', 'executionId': 'e1'}),
     row(5, {'type': 'tool_call', 'toolCallId': 't1', 'toolName': 'read_file', 'args': {'path': 'a.txt'},
             'executionId': 'e1'}),
     row(6, {'type': 'tool_result', 'toolCallId': 't1', 'content': 'FILE BODY', 'executionId': 'e1'}),
     row(7, {'type': 'assistant', 'operationType': 'Say', 'content': '답은 42입니다.', 'executionId': 'e1'}),
     row(8, {'type': 'turn_end', 'stopReason': 'end_turn', 'executionId': 'e1'}),
     row(9, {'type': 'user', 'content': '두 번째', 'images': [], 'documents': []}),
     row(10, {'type': 'turn_start', 'executionId': 'e2'}),
     row(11, {'type': 'turn_end', 'stopReason': 'cancelled', 'executionId': 'e2'}),
     # A turn that never ended is superseded by the next one; a turn with no user row was
     # started by something else (an agent hook) and is marked, not given a made-up input.
     row(12, {'type': 'user', 'content': '세 번째', 'images': [], 'documents': []}),
     row(13, {'type': 'turn_start', 'executionId': 'e3'}),
     row(14, {'type': 'assistant', 'operationType': 'Say', 'content': '하다 만 답', 'executionId': 'e3'}),
     row(15, {'type': 'user', 'content': '네 번째', 'images': [], 'documents': []}),
     row(16, {'type': 'turn_start', 'executionId': 'e4'}),
     row(17, {'type': 'assistant', 'operationType': 'Say', 'content': '넷째 답', 'executionId': 'e4'}),
     row(18, {'type': 'turn_end', 'stopReason': 'end_turn', 'executionId': 'e4'}),
     row(19, {'type': 'turn_start', 'executionId': 'e5'}),
     row(20, {'type': 'assistant', 'operationType': 'Say', 'content': '훅이 시킨 일', 'executionId': 'e5'}),
     row(21, {'type': 'turn_end', 'stopReason': 'end_turn', 'executionId': 'e5'}),
     # The next prompt, before its turn starts, waits as the tail.
     row(22, {'type': 'user', 'content': '다섯 번째', 'images': [], 'documents': []}))
def hook(name, payload, **extra):
    r = subprocess.run([py, str(tested_hooks / name)], input=json.dumps(payload).encode('utf-8'),
                       capture_output=True, timeout=120, cwd=str(proj),
                       env={**os.environ, 'KIRO_SESSION_ID': sid, **extra})
    assert r.returncode == 0, r.stderr
    return r.stdout.decode('utf-8')
given = {'session_id': sid, 'cwd': str(proj)}
# Kiro puts the start and input hooks' stdout into the context as it is — plain text, not JSON.
out = hook('claude_session_start.py', {**given, 'hook_event_name': 'SessionStart'})
assert out.startswith(f'[osk session start — session="proj" · conversation="kiro/{sid}"]'), out
assert 'Kiro has no subscription fork' in out, out
# The guide by its vault path — this session runs in a project folder, not in the vault.
assert str(root / 'public-docs' / 'OPERATE-AGENT.md') in out and 'in plain language' in out, out
out = hook('claude_prompt_submit.py', {**given, 'hook_event_name': 'UserPromptSubmit', 'prompt': '두 번째'})
assert not out.lstrip().startswith('{'), out
# Kiro shows the stop hook's output nowhere: it prints nothing. Its worker (#192 — the suite runs
# that step here) captures the transcript found by the conversation ID, since Kiro gives no path.
assert hook('capture_stop.py', {**given, 'hook_event_name': 'Stop'}) == ''
from osk import response_growth as rg
rg.after_hook(VAULT, {**given, 'harness': 'kiro', 'session': 'proj'})
st = conversation_capture.status(VAULT, 'kiro', sid)
assert (st['captured_rounds'], st['aborted_rounds'], st['interrupted_rounds']) == (5, 1, 1), st
assert st['capture_pending'] and not st['capture_error'], st
assert Path(st['transcript_path']) == transcript.resolve(), st
# Capture tracks the turns; their dialogue stays in Kiro's own file (Bylaws §2 2).
from osk import transcripts
turns = list(transcripts.read(str(transcript), 'kiro', sid)['dialogue_v1'].values())
text = '\n'.join(t['user'] + '\n' + t['agent'] for t in turns)
assert len(turns) == 5 and not (root / '00_Scope' / 'W1' / '_cited').exists(), turns
assert '첫 질문' in text and '읽어 보겠습니다.' in text and '답은 42입니다.' in text, text
assert '"type": "superseded"' in text and '하다 만 답' in text and '넷째 답' in text, text
assert '"native_trigger": "inputless"' in text and '다섯 번째' not in text, text
# A transcript in another conversation's folder is not read.
other = conversation_capture.capture(VAULT, 'kiro', 'sess_other', str(transcript), 'proj')
assert 'does not match' in (other['capture_error'] or ''), other
# When capture has failed, Kiro's stop hook still prints nothing: it has no place to show a notice.
assert hook('capture_stop.py', {'session_id': 'sess_other', 'cwd': str(proj), 'hook_event_name': 'Stop'},
            KIRO_SESSION_ID='sess_other') == ''
assert conversation_capture.status(VAULT, 'kiro', 'sess_other')['capture_error'], 'the failure is kept in the state'
# Reasoning is outside the capture scope; tool payloads are references (Bylaws §2 2).
assert 'internal thought' not in text and 'FILE BODY' not in text, text
assert '"tool_evidence_ref"' in text and '"read_file"' in text, text
assert '"stopReason": "cancelled"' in text, text
assert {'kiro/start', 'kiro/input', 'kiro/stop'} <= set(runs.read(VAULT)['runs']), runs.read(VAULT)['runs']
# Another host's hook started from a Kiro terminal keeps its own identity and envelope.
claude_t = rows(claude_home / 'projects' / 'p' / 'c9.jsonl', {'type': 'user', 'sessionId': 'c9'})
out = hook('claude_session_start.py', {'session_id': 'c9', 'transcript_path': str(claude_t),
                                       'cwd': str(proj), 'hook_event_name': 'SessionStart', 'source': 'startup'})
assert json.loads(out)['hookSpecificOutput']['hookEventName'] == 'SessionStart', out
assert 'claude/start' in runs.read(VAULT)['runs'], runs.read(VAULT)['runs']
# doctor reads Kiro's own hook file format, its MCP settings file and `kiro --version`.
kiro = harness.get('kiro')
table = {}
for event in harness.SCRIPTS:
    command = base.hook_line([py, hooks_dir / harness.SCRIPTS[event]])
    table.setdefault(kiro.events[event], []).append(kiro.hook_group(event, command))
rows(home / '.kiro' / 'hooks' / 'osk-system.json', kiro.hook_content({}, table))
rows(home / '.kiro' / 'settings' / 'mcp.json', kiro.mcp_write({}, py, str(server)))
fake_cli('kiro', '1.1.70')
rep = doctor.report(VAULT, 'kiro')
got = {i['check']: i for i in rep['hosts'][0]['items']}
assert got['MCP']['level'] == 'ok', got
assert all(got[f'Hook {n}']['level'] == 'ok' for n in ('SessionStart', 'UserPromptSubmit', 'Stop')), got
assert got['Version']['level'] == 'info' and '1.1.70' in got['Version']['detail'], got
assert 'fork' not in got, got
''')

    def test_opencode_hooks_answer_its_plugin_and_capture_from_its_store(self):
        self.check_case(r'''
import re
sys.path.insert(0, os.environ['PYTHONPATH'] + '/tests')
from opencode_fixture import Store
import mcp_server as M
from osk import doctor, response_growth, write
proj = root.parent / 'proj'
proj.mkdir()
write.bind_session(VAULT, 'proj', 'W1')
mock.patch.object(doctor, '_daemon_items', return_value=[]).start()
oc = harness.get('opencode')
assert not oc.screen and not oc.fork
store = Store(home / '.local' / 'share' / 'opencode' / 'opencode.db')
assert oc.database() == store.path
sid = store.session('ses_1')
command = lambda script: oc.hook_command([py, hooks_dir / script])
rows(oc.hook_files()[0], {'hooks': {oc.events[e]: [oc.hook_group(e, command(s))] for e, s in harness.SCRIPTS.items()}})
rows(oc.mcp_target(), oc.mcp_write({}, py, str(server)))
def hook(event, sid=sid, **extra):
    given = {'harness': 'opencode', 'hook_event_name': oc.events[event], 'session_id': sid, 'cwd': str(proj), **extra}
    r = subprocess.run([py, str(tested_hooks / harness.SCRIPTS[event])], input=json.dumps(given).encode('utf-8'),
                       capture_output=True, timeout=120, cwd=str(home), env=os.environ)
    assert r.returncode == 0, r.stderr
    return r.stdout.decode('utf-8')
def context(text):
    out = json.loads(text)
    assert list(out) == ['hookSpecificOutput'], out      # the plugin has no place for a user-only notice
    return out['hookSpecificOutput']['additionalContext']
# Registered hooks without the plugin file that calls them do not run, and doctor says so.
off = {i['check']: i for i in doctor.report(VAULT, 'opencode')['hosts'][0]['items']}
assert off['Hook Stop']['level'] == 'warn' and 'setup.py --harness opencode' in off['Hook Stop']['fix'], off
loader, text = oc.hook_loader(root / '_governance' / '_engine')
loader.write_text(text, encoding='utf-8')
prompt = 'Verify OSK activation'
started = context(hook('start', source='startup'))
assert started.startswith(f'[osk session start — session="proj" · conversation="opencode/{sid}"]'), started
assert 'OpenCode has no subscription fork' in started, started
check = re.search(r'overview\(session="(proj#osk-check-[a-f0-9]{24})"\)', started)
assert check, started
hook('input', prompt=prompt, turn_id='msg_1')
with mock.patch.object(M, '_HOST', 'opencode'):
    assert M.overview(session=check[1])['activation']['state'] == 'pending'
store.turn(sid, prompt, 'OK')
assert hook('stop', stop_id='evt_1') == ''
response_growth.after_hook(VAULT, {**oc.normalize({'harness': 'opencode', 'session_id': sid, 'cwd': str(proj)}),
                                   'session': 'proj'})
st = conversation_capture.status(VAULT, 'opencode', sid)
assert (st['captured_rounds'], st['prompt_count'], st['capture_error']) == (1, 1, None), st
assert Path(st['transcript_path']) == store.path.resolve(), st
# Two stops of one conversation right after each other are two events, not one registered twice.
assert hook('stop', stop_id='evt_2') == '' and not runs.read(VAULT).get('duplicates'), runs.read(VAULT)
rep = doctor.report(VAULT, 'opencode', verify=True)
got = {i['check']: i for i in rep['hosts'][0]['items']}
assert rep['ok'] and got['MCP']['level'] == 'ok' and '2.6.7' in got['Version']['detail'], rep
assert all(got[f'Hook {n}']['level'] == 'ok' for n in ('SessionStart', 'UserPromptSubmit', 'Stop')), got
# A subagent's conversation and one made to stay out of the lists leave no trace.
for other in (store.session('ses_child', parent=sid), store.session('ses_script', archived=True)):
    hook('start', other, source='startup')
    assert hook('input', other, prompt='work') == '' and hook('stop', other, stop_id='evt_3') == ''
    assert not conversation_state.state_path(VAULT, 'opencode', other).exists(), other
''')

    def test_antigravity_hooks_answer_in_json_and_capture_its_own_transcript(self):
        self.check_case(r'''
from osk import doctor, scope_memory, write
from osk.harness import base
proj = root.parent / 'proj'
proj.mkdir()
write.bind_session(VAULT, 'proj', 'W1')
scope_memory.replace(VAULT, 'proj', 'only for the dedicated project', space='00_Scope/W1')
sid = 'a7c1d2e3-1111-4222-8333-944455556666'
transcript = home / '.gemini' / 'antigravity' / 'brain' / sid / '.system_generated' / 'logs' / 'transcript_full.jsonl'
def step(n, typ, source='MODEL', **extra):
    return {'step_index': n, 'source': source, 'type': typ, 'status': 'DONE',
            'created_at': f'2026-09-27T00:00:{n:02d}Z', **extra}
def ask(text):
    return ('<USER_REQUEST>\n' + text + '\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n'
            'The current local time is: 2026-09-27T16:14:05+09:00.\n</ADDITIONAL_METADATA>')
tricky = ('    들여쓴 첫 줄\n이 코드의 "</USER_REQUEST>" 다음 문장도 보존한다.\n</USER_REQUEST>\n'
          '줄 머리의 닫는 태그 뒤도 사용자의 말이다.')
rows(transcript,
     step(0, 'USER_INPUT', 'USER_EXPLICIT', content=ask('첫 질문')),
     step(1, 'EPHEMERAL_MESSAGE', 'SYSTEM_SDK', content='[osk 세션 시작 — 주입된 문맥]'),
     step(2, 'PLANNER_RESPONSE', content='읽어 보겠습니다.', thinking='internal thought',
          tool_calls=[{'name': 'view_file', 'args': {'AbsolutePath': 'a.txt'}}]),
     step(3, 'GENERIC', content='FILE BODY'),
     step(4, 'PLANNER_RESPONSE', content='답은 42입니다.'),
     # A turn that ended in an error before any reply is failed, not completed.
     step(5, 'USER_INPUT', 'USER_EXPLICIT', content=ask('두 번째')),
     step(6, 'PLANNER_RESPONSE', tool_calls=[{'name': 'run_command', 'args': {'CommandLine': 'ls'}}]),
     step(7, 'ERROR_MESSAGE', 'SYSTEM', content='model error'),
     # The user's words stay byte for byte: indentation, and a closing tag they typed.
     step(8, 'USER_INPUT', 'USER_EXPLICIT', content=ask(tricky) + '\n<USER_SETTINGS_CHANGE>\n'
          'The user changed setting `Model Selection`.\n</USER_SETTINGS_CHANGE>'),
     step(9, 'CHECKPOINT', 'SYSTEM', content='checkpoint'),
     step(10, 'PLANNER_RESPONSE', content='셋째 답'),
     # The next prompt, before its reply, waits as the tail.
     step(11, 'USER_INPUT', 'USER_EXPLICIT', content=ask('네 번째')))
hooks_home = home / '.gemini' / 'config'
hooks_home.mkdir(parents=True, exist_ok=True)
def hook(name, payload, **extra):
    # Antigravity runs a hook in the folder of its hooks.json, not in the workspace.
    env = {**os.environ, 'ANTIGRAVITY_LS_VERSION': '', 'ANTIGRAVITY_CONVERSATION_ID': sid, **extra}
    r = subprocess.run([py, str(tested_hooks / name)], input=json.dumps(payload).encode('utf-8'),
                       capture_output=True, timeout=120, cwd=str(hooks_home), env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.decode('utf-8')
given = {'conversationId': sid, 'workspacePaths': [str(proj)], 'transcriptPath': str(transcript),
         'artifactDirectoryPath': str(transcript.parents[2]), 'modelName': 'gemini-3.8-flash-high'}
# The start hook injects the context as a step; the session key comes from the workspace.
from osk import workspaces
write.bind_session(VAULT, 'config', 'W1')
ledger = VAULT.routing.read_bytes()
empty_id = 'a7c1d2e3-1111-4222-8333-944455559999'
empty = {'conversationId': empty_id, 'workspacePaths': [], 'cwd': str(hooks_home)}
start = json.loads(hook('claude_session_start.py', empty, ANTIGRAVITY_CONVERSATION_ID=empty_id))
msg = start['injectSteps'][0]['systemMessage']['systemMessage']
handle = workspaces.unbound_key('antigravity/' + empty_id)
assert f'session="{handle}"' in msg and 'dedicated project folder' in msg, msg
assert msg.count('dedicated project folder') == 1 and msg.count('Relay once') == 1
assert '00_Scope/W1' not in msg and 'session="config"' not in msg, msg
st = conversation_capture.status(VAULT, 'antigravity', empty_id)
assert st['workspace']['no_project'] and not st['space'] and st['session'] == handle, st
opened = {**empty, 'workspacePaths': [str(proj)]}
resumed = json.loads(hook('claude_session_start.py', opened, ANTIGRAVITY_CONVERSATION_ID=empty_id))
msg = resumed['injectSteps'][0]['systemMessage']['systemMessage']
assert f'session="{handle}"' in msg and '00_Scope/W1' not in msg, msg
assert 'dedicated project folder' not in msg
for _ in range(8):
    conversation_capture.tick(VAULT, 'antigravity', empty_id)
review = hook('claude_prompt_submit.py', opened, ANTIGRAVITY_CONVERSATION_ID=empty_id)
assert 'user turn 9' in review and '00_Scope/W1' not in review, review
assert hook('capture_stop.py', opened, ANTIGRAVITY_CONVERSATION_ID=empty_id) == '{}'
recorded = runs.read(VAULT)['runs']
assert all(recorded['antigravity/' + event]['session'] == handle for event in harness.SCRIPTS), recorded
chat = runs.evidence(VAULT, 'antigravity')['chats'][empty_id]
assert chat['key'] == handle and chat['start'] <= chat['input'] <= chat['stop'], chat
assert VAULT.routing.read_bytes() == ledger
from osk import display
display.configure(VAULT, language='ko', app='antigravity', folder_tip='off')
quiet = dict(empty, conversationId=empty_id+'quiet')
msg = hook('claude_session_start.py', quiet, ANTIGRAVITY_CONVERSATION_ID=quiet['conversationId'])
assert 'dedicated project folder' not in msg and 'Specify space' in msg, msg
assert display.show_tip(display.read(VAULT), 'kiro')
display.configure(VAULT, app='antigravity', folder_tip='auto')
again = dict(empty, conversationId=empty_id+'again')
msg = hook('claude_session_start.py', again, ANTIGRAVITY_CONVERSATION_ID=again['conversationId'])
assert 'dedicated project folder' in msg and 'Relay once in Korean' in msg, msg
out = json.loads(hook('claude_session_start.py', given))
text = out['injectSteps'][0]['systemMessage']['systemMessage']
assert text.startswith(f'[osk session start — session="proj" · conversation="antigravity/{sid}"]'), text
assert 'only for the dedicated project' in text, text
assert 'subscription fork CLI is not configured' in text, text
# PreInvocation runs before every model call: only the first after an input is osk's input.
before = conversation_capture.status(VAULT, 'antigravity', sid)['prompt_count']
assert hook('claude_prompt_submit.py', {**given, 'invocationNum': 3, 'initialNumSteps': 11}) == '{}'
assert conversation_capture.status(VAULT, 'antigravity', sid)['prompt_count'] == before, 'a later model call ticked the clock'
out = hook('claude_prompt_submit.py', {**given, 'invocationNum': 0, 'initialNumSteps': 11})
assert out == '{}' or 'injectSteps' in json.loads(out), out
assert conversation_capture.status(VAULT, 'antigravity', sid)['prompt_count'] == before + 1
# Stop answers `{}` (no decision); its worker (#192 — the suite runs that step here) captures the
# transcript it was given.
assert hook('capture_stop.py', {**given, 'executionNum': 0,
            'terminationReason': 'NO_TOOL_CALL', 'fullyIdle': True, 'error': ''}) == '{}'
from osk import response_growth as rg
rg.after_hook(VAULT, {'harness': 'antigravity', 'session_id': sid, 'transcript_path': str(transcript),
               'cwd': str(proj), 'session': 'proj'})
st = conversation_capture.status(VAULT, 'antigravity', sid)
assert (st['captured_rounds'], st['failed_rounds']) == (3, 1), st
assert st['capture_pending'] and not st['capture_error'], st
assert Path(st['transcript_path']) == transcript.resolve(), st
from osk import transcripts
turns = list(transcripts.read(str(transcript), 'antigravity', sid)['dialogue_v1'].values())
raw_text = '\n'.join(t['user'] + '\n' + t['agent'] for t in turns)
assert len(turns) == 3 and not (root / '00_Scope' / 'W1' / '_cited').exists(), turns
assert '첫 질문' in raw_text and '읽어 보겠습니다.' in raw_text and '답은 42입니다.' in raw_text, raw_text
assert '셋째 답' in raw_text and '"type": "superseded"' in raw_text and '네 번째' not in raw_text, raw_text
assert tricky in [t['user'] for t in turns], turns
# Hook context, thinking, tool payloads and the system metadata are not the dialogue.
for outside in ('주입된 문맥', 'internal thought', 'FILE BODY', 'ADDITIONAL_METADATA', 'checkpoint',
                'USER_SETTINGS_CHANGE', 'Model Selection'):
    assert outside not in raw_text, (outside, raw_text)
# An input of a shape the parser does not know is kept whole rather than cut.
for odd in ('no wrapper', '<USER_REQUEST>\nopen only', '<USER_REQUEST>\nx\n</USER_REQUEST>\ntrailing'):
    assert transcripts._ag_user(odd) == odd, odd
assert '"tool_evidence_ref"' in raw_text and '"view_file"' in raw_text, raw_text
# A transcript in another conversation's folder is not read.
other = conversation_capture.capture(VAULT, 'antigravity', 'b8d2e3f4-0000-4000-8000-000000000000', str(transcript), 'proj')
assert 'does not match' in (other['capture_error'] or ''), other
# When capture has failed, Stop still answers JSON and lets the agent stop.
assert hook('capture_stop.py', {**given, 'conversationId': 'b8d2e3f4-0000-4000-8000-000000000000'},
            ANTIGRAVITY_CONVERSATION_ID='b8d2e3f4-0000-4000-8000-000000000000') == '{}'
assert {'antigravity/start', 'antigravity/input', 'antigravity/stop'} <= set(runs.read(VAULT)['runs']), runs.read(VAULT)['runs']
# doctor reads the named hook in ~/.gemini/config/hooks.json and the global MCP file.
ag = harness.get('antigravity')
table = {}
for event in harness.SCRIPTS:
    command = ag.hook_command([py, hooks_dir / harness.SCRIPTS[event]])
    table.setdefault(ag.events[event], []).append(ag.hook_group(event, command))
rows(hooks_home / 'hooks.json', ag.hook_content({}, table))
rows(hooks_home / 'mcp_config.json', ag.mcp_write({}, py, str(server)))
rep = doctor.report(VAULT, 'antigravity')
got = {i['check']: i for i in rep['hosts'][0]['items']}
assert got['MCP']['level'] == 'ok', got
assert all(got[f'Hook {n}']['level'] == 'ok' for n in ('SessionStart', 'PreInvocation', 'Stop')), got
assert got['Version']['level'] == 'info', got
assert got['fork']['level'] == 'info', got
# #432: normalize maps lastUserInput -> prompt, ambient_session reads ANTIGRAVITY_CONVERSATION_ID,
# and ANTIGRAVITY_LS_VERSION is recorded in runs for doctor version checks.
norm = harness.normalize({'conversationId': sid, 'workspacePaths': [str(proj)], 'lastUserInput': 'hello'})
assert norm['prompt'] == 'hello'
with mock.patch.dict(os.environ, {'ANTIGRAVITY_CONVERSATION_ID': sid}):
    assert ag.ambient_session() == sid
assert hook('claude_session_start.py', {**given, 'conversationId': 'ag-ver-1'},
            ANTIGRAVITY_CONVERSATION_ID='ag-ver-1', ANTIGRAVITY_LS_VERSION='hub-2.99.0')
ver_rep = {i['check']: i for i in doctor.report(VAULT, 'antigravity')['hosts'][0]['items']}
assert ver_rep['Version']['level'] == 'info' and '2.99.0' in ver_rep['Version']['detail'], ver_rep['Version']
# #431: PreInvocation(invocationNum=0) after PLANNER_RESPONSE / SYSTEM_MESSAGE(SYSTEM) is an async wakeup.
before_wake = conversation_capture.status(VAULT, 'antigravity', sid)['prompt_count']
wake_tx = rows(transcript.with_name('wake.jsonl').parent / 'transcript_full.jsonl',
               {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'content': '<USER_REQUEST>\nhi\n</USER_REQUEST>'},
               {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'working'})
assert hook('claude_prompt_submit.py', {**given, 'transcriptPath': str(wake_tx), 'invocationNum': 0}) == '{}'
assert conversation_capture.status(VAULT, 'antigravity', sid)['prompt_count'] == before_wake
# #430: subagent listed in conversation_summaries.db exits silently without recording runs or state.
import sqlite3
sub_sid = 'sub-agent-0001'
sub_tx = home / '.gemini' / 'antigravity' / 'brain' / sub_sid / '.system_generated' / 'logs' / 'transcript_full.jsonl'
rows(sub_tx, {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'content': 'research'})
db_path = home / '.gemini' / 'antigravity' / 'conversation_summaries.db'
con = sqlite3.connect(db_path)
con.execute('CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id TEXT PRIMARY KEY, parent_conversation_id TEXT, nesting_depth INTEGER)')
con.execute('INSERT INTO conversation_summaries VALUES (?, ?, ?)', (sub_sid, sid, 1))
con.commit()
con.close()
assert hook('claude_session_start.py', {**given, 'conversationId': sub_sid, 'transcriptPath': str(sub_tx)},
            ANTIGRAVITY_CONVERSATION_ID=sub_sid) == '{}'
assert not conversation_state.state_path(VAULT, 'antigravity', sub_sid).exists()
# v6.2: Antigravity background conversation review via agy CLI (contained, exact source model, no KV-cache inheritance).
from osk import growth_reviews, response_growth, worker_preflight
ag_prof = response_growth.profile(VAULT, str(transcript), 'antigravity', sid)
assert ag_prof['finals'] == ['0'] and not ag_prof['active'] and ag_prof['last_successful'], ag_prof
ag_prof['cwd'] = str(root)
fake_agy = root / 'agy.py'
fake_agy.write_text('import sys; print("1.5.21")', encoding='utf-8')
def _fake_agy_query(exe, args, *a, **kw):
    if args == ['--version']:
        return subprocess.CompletedProcess([exe, *args], 0, '1.5.21\n', '')
    return subprocess.CompletedProcess([exe, *args], 0, '--settings --input-format --disable-slash-commands\n', '')
with mock.patch.object(worker_preflight, 'cli_query', side_effect=_fake_agy_query):
    cmd = response_growth.command(VAULT, {**ag_prof, 'model': 'gemini-4-hydrogen-medium'}, str(fake_agy), {})
    try:
        response_growth.command(VAULT, {**ag_prof}, str(fake_agy), {})
        raise AssertionError('missing Antigravity model was accepted')
    except ValueError as exc:
        assert 'actual source model is unavailable' in str(exc), exc
    try:
        response_growth.command(VAULT, {**ag_prof, 'model': 'bad model!'}, str(fake_agy), {})
        raise AssertionError('invalid Antigravity model was accepted')
    except ValueError as exc:
        assert 'actual source model is unavailable' in str(exc), exc
assert '--input-format' in cmd and '--output-format' in cmd and 'stream-json' in cmd and '--model' in cmd, cmd
assert '--settings' in cmd and worker_preflight.AGY_FORK_SETTINGS in cmd and '--disable-slash-commands' in cmd, cmd
assert '--dangerously-skip-permissions' not in cmd and '--mode' not in cmd, cmd
ag_out = root / 'agy_out.jsonl'
ag_out.write_text('{"event":"result","result":{"status":"SUCCESS","response":"{\\"osk_reviews\\":{\\"manifest\\":\\"m1\\"}}","usage":{"input_tokens":1000,"cache_read_tokens":0,"output_tokens":50}}}\n', encoding='utf-8')
ag_usage = response_growth.cache_usage(ag_out, {'harness': 'antigravity'})
assert ag_usage['measured'] and ag_usage['input_tokens'] == 1000 and ag_usage['cached_input_tokens'] == 0, ag_usage
assert growth_reviews._final_packet(ag_out) == {'osk_reviews': {'manifest': 'm1'}}
''')

    def test_screenless_hosts_verify_the_captured_first_turn_without_an_acknowledgement(self):
        self.check_case(r'''
import re
import mcp_server as M
from osk import doctor, response_growth
from osk.harness import activation, base
proj = root.parent / 'proj'
proj.mkdir()
fake_cli('kiro', '1.1.70')
os.environ.pop('ANTIGRAVITY_LS_ADDRESS', None)
mock.patch.object(doctor, '_daemon_items', return_value=[]).start()
for name, prompt in (('kiro', 'Verify OSK activation'), ('antigravity', 'osk 활성화 확인')):
    host = harness.get(name)
    assert not host.screen
    table = {host.events[e]: [host.hook_group(e, base.hook_line([py, hooks_dir / script]))]
             for e, script in base.SCRIPTS.items()}
    rows(host.hook_files()[0], host.hook_content({}, table))
    rows(host.mcp_target(), host.mcp_write({}, py, str(server)))
    assert activation.applied(VAULT, name)
    sid = 'a7c1d2e3-1111-4222-8333-944455556666'
    if name == 'kiro':
        sid = 'sess_' + sid
        transcript = home / '.kiro' / 'sessions' / 'workspace' / sid / 'messages.jsonl'
        given = {'session_id': sid, 'cwd': str(proj)}
        ambient = {'KIRO_SESSION_ID': sid}
        user = [{'id': 'r1', 'payload': {'type': 'user', 'content': prompt}},
                {'id': 'r2', 'payload': {'type': 'turn_start', 'executionId': 'e1'}}]
        answer = [{'id': 'r3', 'payload': {'type': 'assistant', 'operationType': 'Say',
                                            'content': 'OK', 'executionId': 'e1'}},
                  {'id': 'r4', 'payload': {'type': 'turn_end', 'stopReason': 'end_turn', 'executionId': 'e1'}}]
    else:
        transcript = host.transcripts(sid)[0]
        given = {'conversationId': sid, 'workspacePaths': [str(proj)], 'transcriptPath': str(transcript)}
        ambient = {'ANTIGRAVITY_CONVERSATION_ID': sid}
        user = [{'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'status': 'DONE', 'content': prompt}]
        answer = [{'step_index': 1, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE', 'content': 'OK'}]
    def hook(event, **extra):
        payload = {**given, **extra}
        if name == 'kiro':
            payload['hook_event_name'] = host.events[event]
        r = subprocess.run([py, str(tested_hooks / base.SCRIPTS[event])], input=json.dumps(payload).encode(),
                           env={**os.environ, **ambient}, cwd=proj if name == 'kiro' else host.home(),
                           capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr
        return r.stdout.decode('utf-8')
    rows(transcript, *user)
    started = hook('start')
    if name == 'antigravity':
        started = json.loads(started)['injectSteps'][0]['systemMessage']['systemMessage']
    check = re.search(r'overview\(session="(proj#osk-check-[a-f0-9]{24})"\)', started)
    assert check and f'“{prompt}”' in started, started
    hook('input', **({'prompt': prompt} if name == 'kiro' else {'lastUserInput': prompt, 'invocationNum': 0}))
    flag, label = host.registrations()[0][0]['tokens'][-2:]
    assert (flag, label) == ('--harness', name)
    with mock.patch.object(M, '_HOST', label):
        pending = M.overview(session=check[1])['activation']
        assert pending['state'] == 'pending' and f'doctor --harness {name} --verify' in pending['how'], pending
    rows(transcript, *user, *answer)
    assert hook('stop') == ('' if name == 'kiro' else '{}')
    # The hook returned before its worker ran. No delivery message or doctor --told is involved.
    pending = doctor.report(VAULT, name, verify=True)
    assert pending['hosts'][0]['summary']['level'] == 'warn' and not pending['counts']['fail']
    assert not pending['ok'] and pending['hosts'][0]['activation']['checks'] == {
        'start': True, 'input': True, 'stop': True, 'mcp': True, 'capture': False}, pending
    response_growth.after_hook(VAULT, {**host.normalize(given), 'harness': name, 'session': 'proj'})
    report = doctor.report(VAULT, name, verify=True)
    assert report['ok'] and 'Activation verified' in doctor.text(report), report
    assert doctor.report(VAULT, name, verify=True)['ok'], 'checking a second time consumed the evidence'
''')

    def test_session_start_injects_adaptive_moc_and_folds_below_scope_memory(self):
        self.check_case(r'''
from osk import scope_memory, write
from osk.hook_text import assemble
proj = root.parent / 'moc-proj'
proj.mkdir()
write.set_primary(VAULT, 'moc-proj', 'W1', 'fixture')
write.update_node(VAULT, 'W1', summary='W1의 훅·검색·기억 경계 허브')
write.create_node(VAULT, 'Alpha rule', 'Alpha summary', 'Alpha body', 'gpt-6-astra', space='00_Scope/W1')
write.create_node(VAULT, 'Beta constraint', 'Beta summary', 'Beta body', 'gpt-6-astra', space='00_Scope/W1')
write.create_node(VAULT, 'Gamma decision', 'Gamma summary', 'Gamma body', 'gpt-6-astra', space='00_Scope/W1')
(VAULT.root / VAULT.domain / 'Tech').mkdir(parents=True, exist_ok=True)
write.create_node(VAULT, 'Tech', '공통 엔지니어링 계약과 검증 패턴', 'Domain body',
                  'gpt-6-astra', space=f'{VAULT.domain}/Tech')
scope_memory.replace(VAULT, 'moc-proj', text='현재 판본 v6.2-devel · 핵심 운용 규칙 ' + ('규칙 ' * 120))
def hook(name, payload):
    r = subprocess.run([py, str(tested_hooks / name)], input=json.dumps(payload).encode('utf-8'),
                       capture_output=True, timeout=120, env=dict(os.environ), cwd=str(proj))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.decode('utf-8'))
claude_t = claude_home / 'projects' / 'p' / 'moc1.jsonl'
out = hook('claude_session_start.py', {'session_id': 'moc1', 'transcript_path': str(claude_t),
                                       'cwd': str(proj), 'hook_event_name': 'SessionStart', 'source': 'startup'})
ctx = out['hookSpecificOutput']['additionalContext']
from osk import organization
locations = organization.load_state(VAULT)['last_node_locations']
assert sum(h == '260801-zzzz-w1ix' for h in locations.values()) == 3, locations
assert 'last_node_locations' not in ctx
assert f'[osk map — {VAULT.scope}/W1]' in ctx, ctx
assert '[hub · 3 nodes] "W1" — W1의 훅·검색·기억 경계 허브' in ctx, ctx
assert '  - Alpha rule' in ctx, ctx
assert f'[{VAULT.domain}]' in ctx and '[hub · 0 nodes] "Tech"' in ctx, ctx
# Tight budget (Kiro-like): primary scope_memory (keep=95) stays while MOC (keep=78) folds whole.
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
blocks, _, _ = start._start_blocks(VAULT, {}, 'moc-proj', None, None, [], write.bindings(VAULT, 'moc-proj'))
moc_b = next(b for b in blocks if b.name == 'moc')
mem_b = next(b for b in blocks if b.name == 'memory')
boot_b = next(b for b in blocks if b.name == 'bootstrap')
assert mem_b.keep > moc_b.keep and 75 <= moc_b.keep <= 85, (mem_b.keep, moc_b.keep)
tight_budget = len(boot_b.text) + len(mem_b.text) + len(moc_b.text) - 20
assembled, folded = assemble(blocks, tight_budget, session='moc-proj')
assert 'moc' in folded and 'memory' not in folded, folded
assert 'Knowledge map (MOC)' in assembled and 'overview(session="moc-proj")' in assembled, assembled
# Deduplication: folding MOC alongside multiple overview:organization blocks emits one overview(...) call.
from osk.hook_text import Block
dedup_text, dedup_folded = assemble([
    boot_b,
    Block('moc', 'X' * 500, 78, label='Knowledge map (MOC)', pull='overview:'),
    Block('bindings', 'Y' * 500, 65, label='결속', pull='overview:organization'),
    Block('org', 'Z' * 500, 60, label='조직', pull='overview:organization'),
], len(boot_b.text) + 250, session='moc-proj')
assert dedup_folded == {'moc', 'bindings', 'org'}, dedup_folded
dedup_footer = dedup_text.split('[osk folded', 1)[1]
assert dedup_footer.count('overview(') == 1 and 'include=["organization"]' in dedup_footer, dedup_text
# P2 regression: calling the pull target `overview(session=...)` actually restores the exact folded MOC
# for both bound and unbound sessions (expanded nodes + Domain top-level hubs).
sys.path.insert(0, str(tested_hooks.parents[1]))
import mcp_server as M
from osk import organization
restored = M.overview(session='moc-proj')
assert restored.get('moc') == moc_b.text, (restored.get('moc'), moc_b.text)
unbound_ov = M.overview(session='unbound-proj')
assert unbound_ov.get('moc') == organization.scope_moc(VAULT, None), unbound_ov
''')


if __name__ == '__main__':
    unittest.main()
