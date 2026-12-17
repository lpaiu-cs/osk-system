"""Per-conversation hook diagnostics, run with the isolated fixtures in test_harness."""


class HookDiagnosticCases:
    def test_update_names_local_codex_gaps_without_touching_the_install(self):
        self.check_case(r'''
from osk import doctor, update_health
host = harness.get('codex')
table = {host.events[k]:[host.hook_group(k, host.hook_command([py, str(hooks_dir / script)]))]
         for k,script in harness.SCRIPTS.items()}
table['SessionStart'][0]['matcher'] = 'startup|resume|clear|compact'
config = codex_home / 'config.toml'
def register(*args):
    cmd = json.dumps(py)
    argv = json.dumps([str(server), *args])
    config.write_text(f'[mcp_servers.osk-system]\ncommand = {cmd}\nargs = {argv}\n', encoding='utf8')
    trust_codex('session_start:0:0', 'user_prompt_submit:0:0', 'stop:0:0')
register('--tools-only')
assert doctor._codex_setup(VAULT) == []
register()
path = rows(codex_home / 'hooks.json', {'hooks':table})
files = {p:p.read_bytes() for p in (path,config)}
with mock.patch.object(doctor.validate, 'run', return_value={'fail':[], 'verdict':'PASS'}), \
     mock.patch.object(doctor, '_due', return_value=([],{})), \
     mock.patch.object(doctor, '_repair_counts', return_value={}), \
     mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('update health launched a process')):
    before = doctor.health(VAULT, None, migrations=False)
    assert 'codex_setup' not in before
    after = doctor.health(VAULT, None)
    report = update_health.compare(before, after)
    assert report['codex_setup'] == ['SessionStart (fork) missing','MCP attribution unverified'], report
    assert 'doctor --harness codex' in report['instruction'] and update_health.CLEAR not in report['instruction']
    assert all(p.read_bytes() == data for p,data in files.items())
    table['SessionStart'].append({**table['SessionStart'][0], 'matcher':'fork'})
    rows(path, {'hooks':table})
    register('--harness','codex')
    assert doctor._codex_setup(VAULT) == ['SessionStart (fork) has no local trust record']
    trust_codex('session_start:1:0')
    assert 'codex_setup' not in update_health.compare(after, doctor.health(VAULT, None))
    table['SessionStart'].pop(0)
    rows(path, {'hooks':table})
    assert doctor._codex_setup(VAULT) == ['SessionStart (startup|resume|clear|compact) missing']
    path.write_text('{', encoding='utf8')
    config.write_text('[', encoding='utf8')
    assert doctor._codex_setup(VAULT) == ['Configuration unreadable']
''')

    def test_hook_notices_follow_the_chat_and_do_not_replay_other_gaps(self):
        self.check_case(r'''
from osk import doctor, notices
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
host, key = 'codex', 'private-project'
adapter = harness.get(host)
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True}
def notice(sid, snapshot=None):
    return start.activation_notice(VAULT, adapter, (host, sid), snapshot, direct=True)
for sid in ('private-session-a', 'private-session-b'):
    A.prompted(VAULT, host, sid, key, 0, 1, False)
    text, message, receipt = notice(sid)
    assert not text and 'this chat' in message and 'memory' in message
    assert 'Show OSK app status' in message and not any(x in message for x in ('SessionStart', 'MCP', 'doctor'))
    assert 'No SessionStart registration' in A.warning(VAULT,host,sid=sid)[1]
    assert key not in message + receipt and sid not in message + receipt
    assert notice(sid)[2] == receipt, 'an undelivered warning must be retried'
    with mock.patch.object(adapter,'registrations',side_effect=AssertionError('re-read settings')):
        assert doctor.told(VAULT, receipt)['ok']
        assert notice(sid) == ('', '', '')
assert notice('private-session-a') == ('', '', '')
assert notice('healthy') == ('', '', '')
prior = 'private-session-a'
A.prompted(VAULT, host, prior, key, 0, 2, False)
_, combined, both = notice(prior)
assert 'replies' in combined and 'memory' in combined and notices.mark(VAULT, both)
A.stopped(VAULT, host, prior, key)
assert notice(prior) == ('', '', ''), 'temporary Stop warning replayed the previous Start warning'
assert notice(sid, snap) == ('', '', ''), 'do not replay old failures as Start is completing'
A.started(VAULT, host, sid, key, 'code', snap)
assert not doctor.told(VAULT, receipt)['ok']
assert notice(sid) == ('', '', '')
assert 'activation' not in A.surface(VAULT, host, 0, key, None)
assert A.warning(VAULT, host)[0], 'the other gap is still in the history'
assert notice('healthy', {**snap,'mcp':False})[1], 'report missing MCP for the affected chat'
with mock.patch.object(notices, '_CHAT_RECEIPTS', 2):
    assert notices.mark(VAULT, 'containment:keep') and notices.mark(VAULT, 'activation:kiro:other:keep')
    for n in range(3):
        assert notices.mark(VAULT, f'activation:codex:c{n}:test')
    data = notices._read(VAULT)
    assert data['containment'] == 'containment:keep' and 'activation:kiro:other' in data
    assert sorted(k for k in data if k.startswith('activation:codex:')) == ['activation:codex:c1', 'activation:codex:c2']
''')

    def test_missing_start_reports_only_local_facts_in_the_input_warning(self):
        self.check_case(r'''
from osk.harness import activation as A
host = harness.get('codex')
original = host.hook_group('start', host.hook_command([py, str(hooks_dir / harness.SCRIPTS['start'])]))
original['matcher'] = 'startup|resume|clear|compact'
fork = {**original, 'matcher':'fork'}
A.prompted(VAULT, 'codex', 'side', 'proj', 0, 1, False)
def warning(*groups):
    rows(codex_home / 'hooks.json', {'hooks':{'SessionStart':list(groups)}})
    with mock.patch.object(subprocess,'Popen',side_effect=AssertionError('input launched a process')):
        return A.warning(VAULT,'codex',sid='side')[1]
assert 'need a fork matcher' in warning(original)
trust_codex('session_start:0:0')
text = warning(original, fork)
assert 'No local trust record for SessionStart (fork)' in text and '/hooks' in text, text
assert 'side chat command' in text and 'trust it if correct' in text, text
assert 'is disabled' in warning(original, {**fork, 'enabled':False})
trust_codex('session_start:1:0')
text = warning(original, fork)
assert '/hooks' in text and 'fork' in text and 'trust' not in text and 'timeout' not in text
text = warning(fork)
assert 'skips startup' in text and 'need a fork matcher' not in text, text
''')

    def test_claude_first_prompt_carries_memory_if_start_is_still_running(self):
        self.check_case(r'''
from osk import scope_memory
from osk.harness import activation as A
key, sid = 'early-project', 'early-chat'
proj = root.parent / key
proj.mkdir()
scope_memory.replace(VAULT, key, 'saved before the first prompt', space='00_Scope/W1')
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True, 'timeout':30}
def prompt(sid, question):
    payload = {'session_id':sid, 'transcript_path':str(claude_home / 'projects' / 'p' / (sid + '.jsonl')),
               'cwd':str(proj), 'hook_event_name':'UserPromptSubmit', 'prompt':question}
    r = subprocess.run([py, str(tested_hooks / 'claude_prompt_submit.py')], cwd=proj,
                       input=json.dumps(payload).encode(), capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout) if r.stdout.strip() else {}
    return out.get('hookSpecificOutput', {}).get('additionalContext', '') + out.get('systemMessage', '')
A.entered(VAULT, 'claude', sid, key, time.time(), snap)
first = prompt(sid, 'first')
assert '[osk session start' in first and 'saved before the first prompt' in first, first
assert 'OSK warning' not in first and 'doctor --told' not in first, first
assert 'osk installation check' not in first and 'osk evidence recheck' not in first
row = runs.evidence(VAULT, 'claude')['chats'][sid]
assert row['start_input'] and 'start_completed' not in row and 'nonce' not in row
assert '[osk session start' not in prompt(sid, 'second')
assert conversation_capture.status(VAULT, 'claude', sid)['prompt_count'] == 2
assert '[osk session start' not in prompt('other-chat', 'first')
A.entered(VAULT, 'claude', 'ready', key, time.time(), snap)
A.started(VAULT, 'claude', 'ready', key, 'code', snap)
assert '[osk session start' not in prompt('ready', 'first')
A.entered(VAULT, 'claude', 'slow', key, time.time() - 30, snap)
slow = prompt('slow', 'first')
assert 'saved before the first prompt' in slow and 'session startup is still unconfirmed' in slow, slow
''')

    def test_late_start_resolves_only_the_matching_input_warning(self):
        self.check_case(r'''
import time
from osk import doctor, notices
from osk.harness import activation as A
host, sid, key = 'claude', 'fast-input', 'proj'
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True}
A.entered(VAULT, host, sid, key, time.time(), snap)
A.prompted(VAULT, host, sid, key, 0, 1, False)
token, message = A.warning(VAULT, host, sid=sid)
assert token and message and A.warning_status(VAULT, host, token) == 'current'
A.started(VAULT, host, sid, key, 'code', snap)
assert A.warning(VAULT, host, sid=sid) == ('', '')
with mock.patch.object(notices, 'mark', side_effect=AssertionError('must not acknowledge an old warning')):
    assert doctor.told(VAULT, token) == {'ok':True, 'status':'already_resolved', 'recorded':False}
    assert not doctor.told(VAULT, token + '1')['ok']
    A.entered(VAULT, host, sid, key, time.time(), snap)
    assert not doctor.told(VAULT, token)['ok']
    A.prompted(VAULT, host, sid, key, 1, 2, False)
    assert not doctor.told(VAULT, token)['ok']
new, _ = A.warning(VAULT, host, sid=sid)
assert new and new != token and doctor.told(VAULT, new)['ok']
''')

    def test_hook_start_entry_survives_interruption_and_times_the_correct_registration(self):
        self.check_case(r'''
import io
from osk import doctor, rechecks
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
host, sid, key = 'codex', 'side', 'proj'
adapter = harness.get(host)
proj = root.parent / key
proj.mkdir()
path = rows(proj / 'rollout.jsonl', {'type':'session_meta', 'payload':{'id':sid}})
env = {'session_id':sid, 'transcript_path':str(path), 'cwd':str(proj),
       'hook_event_name':'SessionStart', 'source':'fork'}
servers = [{'tokens':[py, str(server), '--harness', host]}]
hooks = [{'event':adapter.events[k], 'tokens':[py, str(hooks_dir / script)]}
         for k,script in harness.SCRIPTS.items()]
initial = next(h for h in hooks if h['event'] == 'SessionStart')
initial.update(matcher='startup', timeout=60)
hooks.append({**initial, 'matcher':'fork', 'timeout':12})
trust = {}
def history():
    return A.assess(VAULT, adapter, servers, hooks, trust)['history']
with mock.patch.object(adapter,'registrations',return_value=(servers,hooks,[])), \
     mock.patch.object(sys,'stdin',io.StringIO(json.dumps(env))), \
     mock.patch.object(rechecks,'ensure_baseline',side_effect=KeyboardInterrupt):
    try:
        start.main()
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError('the hook never reached the interrupted work')
row = runs.evidence(VAULT, host)['chats'][sid]
assert row['start_timeout'] == 12 and 'start' not in row and 'nonce' not in row
assert A.warning(VAULT,host,sid=sid) == ('',''), 'entry alone is not failure'
t = row['start_entered']
with mock.patch.object(A.time, 'time', return_value=t+12.2):
    A.prompted(VAULT, host, sid, key, 0, 1, False)
token, message = A.warning(VAULT,host,sid=sid)
assert 'Possible timeout' in message and '12s limit' in message and '12.2s' in message, message
assert 'Open a new chat' in message and '/hooks' not in message, message
assert history()['incomplete_start'] == history()['possible_timeout'] == 1
assert history()['missing_start'] == 0 and history()['latest_gap_at'] == t+12.2
item, = doctor._hook_history({'history':history()})
assert item['level'] == 'info' and 'Possible timeouts: 1' in item['detail'] and 'Last observed' in item['detail']
assert sid not in item['detail'] and key not in item['detail']
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True, 'timeout':12}
with mock.patch.object(A.time, 'time', return_value=t+23):
    A.entered(VAULT, host, sid, key, t+20, snap)
    A.started(VAULT, host, sid, key, 'code', snap)
assert A.warning(VAULT,host,sid=sid) == ('','')
assert history()['last_start_seconds'] == 3 and not history()['incomplete_start']
assert A.warning_status(VAULT, host, token) == 'stale'
# A prior successful Start cannot obscure a failed resume. A much later input cannot time it.
A.stopped(VAULT, host, sid, key)
A.entered(VAULT, host, sid, key, t-3600, snap)
A.prompted(VAULT, host, sid, key, 1, 2, False)
token, message = A.warning(VAULT,host,sid=sid)
assert 'completion is unconfirmed' in message and 'timeout' not in message, message
assert not history()['possible_timeout']
''')
