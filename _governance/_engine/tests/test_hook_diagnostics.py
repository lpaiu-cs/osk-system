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
second = prompt(sid, 'second')
assert '[osk session start' not in second and 'saved memory may not have loaded' not in second, second
assert 'some replies may not be saved yet' in second, second
assert conversation_capture.status(VAULT, 'claude', sid)['prompt_count'] == 2
assert '[osk session start' not in prompt('other-chat', 'first')
A.entered(VAULT, 'claude', 'ready', key, time.time(), snap)
A.started(VAULT, 'claude', 'ready', key, 'code', snap)
assert '[osk session start' not in prompt('ready', 'first')
A.entered(VAULT, 'claude', 'slow', key, time.time() - 30, snap)
slow = prompt('slow', 'first')
assert 'saved before the first prompt' in slow and 'session startup is still unconfirmed' in slow, slow
''')

    def test_codex_prompt_supplies_memory_on_start_and_resume_without_claiming_completion(self):
        self.check_case(r'''
from osk import scope_memory, write
from osk.harness import activation as A
key, sid = 'codex-project', 'codex-overlap'
proj = root.parent / key
proj.mkdir()
write.bind_session(VAULT, key, 'W1')
scope_memory.replace(VAULT, key, 'codex saved context', space='00_Scope/W1')
snap = {'known': True, 'events': list(harness.SCRIPTS), 'mcp': True, 'timeout':30}
path = rows(codex_home / 'sessions' / 'rollout.jsonl', {'type':'session_meta', 'payload':{'id':sid}})
def prompt(turn, text):
    env = {'session_id':sid, 'transcript_path':str(path), 'cwd':str(proj),
           'hook_event_name':'UserPromptSubmit', 'turn_id':turn, 'prompt':text}
    r = subprocess.run([py, str(tested_hooks / 'claude_prompt_submit.py')], cwd=proj,
                       input=json.dumps(env).encode(), capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout) if r.stdout.strip() else {}
    return out.get('hookSpecificOutput', {}).get('additionalContext', '') + out.get('systemMessage', '')
A.entered(VAULT, 'codex', sid, key, time.time(), snap)
first = prompt('t1', 'first')
assert '[osk session start' in first and 'codex saved context' in first and 'OSK warning' not in first, first
assert 'osk installation check' not in first and 'osk evidence recheck' not in first
steer = prompt('t1', 'steer before SessionStart finishes')
assert '[osk session start' not in steer and 'codex saved context' not in steer and 'OSK warning' not in steer, steer
row = runs.evidence(VAULT, 'codex')['chats'][sid]
assert row['waiting'] == 1 and 'start_completed' not in row and 'nonce' not in row
A.started(VAULT, 'codex', sid, key, 'code', snap)
assert '[osk session start' not in prompt('t1', 'steer')
A.stopped(VAULT, 'codex', sid, key)
A.entered(VAULT, 'codex', sid, key, time.time() - 30, snap)
late = prompt('t2', 'resume')
assert 'codex saved context' in late and 'session startup is still unconfirmed' in late, late
assert 'saved memory may not have loaded' not in late
row = runs.evidence(VAULT, 'codex')['chats'][sid]
assert row['start_input'] and 'start_completed' not in row and 'nonce' not in row
assert '[osk session start' not in prompt('t2', 'continue')
assert conversation_capture.status(VAULT, 'codex', sid)['prompt_count'] == 2, 'five inputs in two turns'
''')

    def test_start_memory_receipt_follows_output_and_expires_on_resume(self):
        self.check_case(r'''
import io, types
from osk import scope_memory, write
from osk.harness import activation as A
from osk.hook_text import Block
sys.path.insert(0, str(tested_hooks))
import claude_prompt_submit as prompt
import claude_session_start as start
key, sid = 'proj', 'layout'
proj = root.parent / key
proj.mkdir()
write.bind_session(VAULT, key, 'W1')
scope_memory.replace(VAULT, key, 'visible project memory', space='00_Scope/W1')
path = rows(codex_home / 'sessions' / 'layout.jsonl', {'type':'session_meta','payload':{'id':sid}})
snap = {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True, 'timeout':30}
def send(text):
    env = {'session_id':sid, 'transcript_path':str(path), 'cwd':str(proj), 'hook_event_name':'UserPromptSubmit',
           'prompt':text, 'turn_id':'turn'}
    output = types.SimpleNamespace(buffer=io.BytesIO())
    with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(env))), mock.patch.object(sys, 'stdout', output):
        prompt.main()
    return output.buffer.getvalue().decode()
def warning():
    return A.warning(VAULT, 'codex', sid=sid, brief=True)[1]
first = time.time()
A.entered(VAULT, 'codex', sid, key, first, snap)
# Folding a lower-priority notice leaves all project memory visible.
with mock.patch.object(start, '_recovery', return_value=Block('recovery', 'x'*12000, 90)), \
     mock.patch.object(conversation_state, 'note_memory', wraps=conversation_state.note_memory) as recorded:
    out = send('first')
    assert 'visible project memory' in out and '[osk folded' in out and 'OSK warning' not in out, out[:500]
    recorded.assert_called_once()
assert not warning()
with mock.patch.object(A.time, 'time', return_value=first + 31):
    A.prompted(VAULT, 'codex', sid, key, 0, 2, False, turn_id='turn')
assert 'session startup is still unconfirmed' in warning()
A.entered(VAULT, 'codex', sid, key, time.time(), snap)
with mock.patch.object(start, '_budget', return_value=2100), mock.patch.object(conversation_state, 'note_memory') as recorded:
    out = send('tight budget')
    assert 'visible project memory' not in out and 'saved memory may not have loaded' in out, out[:500]
    recorded.assert_not_called()
A.note_start_memory(VAULT, 'codex', sid, first)  # late receipt from the previous start
assert 'saved memory may not have loaded' in warning()
A.entered(VAULT, 'codex', sid, key, time.time(), snap)
with mock.patch.object(scope_memory, 'read', side_effect=OSError('unreadable')):
    assert 'saved memory may not have loaded' in send('read failure')
assert 'saved memory may not have loaded' in warning()
A.entered(VAULT, 'codex', sid, key, time.time(), snap)
with mock.patch.object(start, 'emit_context', side_effect=[OSError('write failed'), False]), \
     mock.patch.object(conversation_state, 'note_memory') as recorded:
    send('output failure')
    recorded.assert_not_called()
assert 'saved memory may not have loaded' in warning()
''')

    def test_start_timeout_after_acknowledged_stop_warning(self):
        self.check_case(r'''
from osk import doctor
from osk.harness import activation as A
host, sid, key = 'codex', 'slow-resume', 'proj'
snap = {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True, 'timeout':30}
A.started(VAULT, host, sid, key, 'code', snap)
A.prompted(VAULT, host, sid, key, 0, 1, False, turn_id='previous')
start = time.time()
A.entered(VAULT, host, sid, key, start, snap)
def submit(seconds):
    with mock.patch.object(A.time, 'time', return_value=start + seconds):
        entered = A.prompted(VAULT, host, sid, key, 0, 2, False, turn_id='current')
    return A.warning(VAULT, host, sid=sid, brief=True, supplying_for=entered)
stop, message = submit(1)
assert 'some replies' in message and 'startup' not in message, message
A.note_start_memory(VAULT, host, sid, start)
assert doctor.told(VAULT, stop)['ok']
assert submit(10) == ('', '')
late, message = submit(31)
assert 'session startup is still unconfirmed' in message and 'some replies' not in message, message
assert late != stop and not doctor.told(VAULT, stop)['ok']
assert doctor.told(VAULT, late)['ok']
assert submit(32) == ('', '')
''')

    def test_codex_abort_only_replaces_the_matching_outstanding_stop(self):
        self.check_case(r'''
from osk.harness import activation as A, codex
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
host, key = 'codex', 'proj'
snap = {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True}
def event(kind, **kw):
    return {'type':'event_msg', 'payload':{'type':kind, **kw}}
def submit(turn):
    env = {'session_id':sid, 'transcript_path':str(path), 'turn_id':turn, 'prompt':'q'}
    with mock.patch.object(conversation_state, 'load_state', wraps=conversation_state.load_state) as reads:
        start._process_event(VAULT, env, key, False)
        assert reads.call_count == 1, reads.call_count
for sid in ('captured', 'before-capture', 'completed', 'wrong-turn', 'older-gap'):
    aborted = event('turn_aborted', turn_id='other' if sid == 'wrong-turn' else 't1', reason='interrupted')
    terminal = event('task_complete', turn_id='t1', last_agent_message='answer') if sid == 'completed' else aborted
    path = rows(codex_home / 'sessions' / (sid + '.jsonl'), {'type':'session_meta', 'payload':{'id':sid}},
                event('task_started', turn_id='t1'), event('user_message', message='test'),
                {'type':'response_item', 'payload':{'type':'message','role':'assistant','phase':'commentary',
                 'content':[{'type':'output_text','text':'progress'}]}}, terminal)
    A.started(VAULT, host, sid, key, 'code', snap)
    if sid == 'older-gap':
        submit('t0')
    submit('t1')
    if sid in ('captured', 'completed'):
        s = conversation_capture.capture(VAULT, host, sid, str(path), key)
        assert s['ok'] and s['captured_rounds'] == 1
        with mock.patch.object(codex, 'turn_aborted', side_effect=AssertionError('already captured')):
            submit('t2')
    else:
        A.started(VAULT, host, sid, key, 'compact', snap)
        submit('t2')
    row = runs.evidence(VAULT, host)['chats'][sid]
    assert row['waiting_turn'] == 't2' and 'stop' not in row and 'last_stop' not in row, row
    gap = sid in ('completed', 'wrong-turn', 'older-gap')
    assert row['waiting'] == (2 if gap else 1), (sid, row)
    assert bool(A.warning(VAULT, host, sid=sid)[0]) == gap, sid
    A.stopped(VAULT, host, sid, key)
    assert not A.warning(VAULT, host, sid=sid)[0]
# Only complete native events from this chat count, even when messages quote event JSON.
meta = {'type':'session_meta','payload':{'id':sid}}
rows(path, meta, {'type':'response_item','payload':aborted})
assert not codex.turn_aborted(path, sid, 't1')
rows(path, meta, aborted)
assert not codex.turn_aborted(path, 'different', 't1')
path.write_bytes(path.read_bytes().rstrip())
assert not codex.turn_aborted(path, sid, 't1')
rows(path, meta, aborted, 'x' * (1 << 20))
assert not codex.turn_aborted(path, sid, 't1')
rows(path, meta, 'x' * (1 << 20), aborted, event('task_started', turn_id='t2'), 'y' * 975000)
assert codex.turn_aborted(path, sid, 't1')
''')

    def test_claude_interruption_only_replaces_the_matching_outstanding_stop(self):
        # Claude Code sends no Stop for a turn the user interrupts; the transcript names that turn (#597).
        self.check_case(r'''
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import claude_session_start as start
host, key = 'claude', 'proj'
snap = {'known':True, 'events':list(harness.SCRIPTS), 'mcp':True}
def said(text, prompt_id, **kw):
    return {'type':'user', 'sessionId':sid, 'uuid':f'{prompt_id}-{text}', 'isSidechain':False, 'promptId':prompt_id,
            'message':{'role':'user','content':[{'type':'text','text':text}]}, **kw}
def submit(prompt_id):
    env = {'session_id':sid, 'transcript_path':str(path), 'prompt_id':prompt_id, 'prompt':'q'}
    start._process_event(VAULT, start.normalize(env), key, False)
stop, tool = '[Request interrupted by user]', '[Request interrupted by user for tool use]'
cases = {'answer':(said, stop, 'P1', {}), 'tool':(said, tool, 'P1', {}), 'lost-stop':(None,),
         'other-turn':(said, stop, 'P0', {}), 'other-chat':(said, stop, 'P1', {'sessionId':'else'}),
         'subagent':(said, stop, 'P1', {'isSidechain':True}), 'agent':(said, stop, 'P1', {'agentId':'worker'}), 'quoted':(said, 'It printed ' + stop, 'P1', {})}
for sid, (build, *row) in cases.items():
    path = claude_home / 'projects' / 'p' / (sid + '.jsonl')
    rows(path, said('q', 'P1'), *([build(row[0], row[1], **row[2])] if build else []))
    A.started(VAULT, host, sid, key, 'code', snap)
    submit('P1')
    submit('P2')
    seen = runs.evidence(VAULT, host)['chats'][sid]
    interrupted = sid in ('answer', 'tool')
    assert seen['waiting_turn'] == 'P2' and 'last_stop' not in seen, seen
    assert seen['waiting'] == (1 if interrupted else 2), (sid, seen)
    assert bool(A.warning(VAULT, host, sid=sid)[0]) != interrupted, sid
    A.stopped(VAULT, host, sid, key)
    assert not A.warning(VAULT, host, sid=sid)[0]
# Interrupting twice in a row is still no missing Stop.
sid = 'twice'
path = claude_home / 'projects' / 'p' / (sid + '.jsonl')
rows(path, said('q', 'P1'), said(stop, 'P1'), said('q', 'P2'), said(stop, 'P2'))
A.started(VAULT, host, sid, key, 'code', snap)
for prompt_id in ('P1', 'P2', 'P3'):
    submit(prompt_id)
assert not A.warning(VAULT, host, sid=sid)[0], runs.evidence(VAULT, host)['chats'][sid]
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

    def test_changing_folders_in_a_chat_keeps_its_start_record(self):
        self.check_case(r'''
import io, types
from osk import scope_memory, write
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import capture_stop, claude_prompt_submit, claude_session_start
host = 'claude'
adapter = harness.get(host)
home_dir, unbound, other = (root.parent / name for name in ('harbor', 'unbound-folder', 'other-project'))
(VAULT.root / '00_Scope' / 'W2').mkdir(parents=True, exist_ok=True)
for folder in (home_dir, unbound, other):
    folder.mkdir()
write.bind_session(VAULT, 'harbor', 'W1')
write.bind_session(VAULT, 'other-project', 'W2')
scope_memory.replace(VAULT, 'harbor', 'harbor memory', space='00_Scope/W1')
servers = [{'tokens':[py, str(server), '--harness', host]}]
hooks = [{'event':adapter.events[k], 'tokens':[py, str(hooks_dir / script)]} for k,script in harness.SCRIPTS.items()]
def fire(sid, module, event, folder, **extra):
    env = {'session_id':sid, 'transcript_path':str(claude_home / 'projects' / 'p' / (sid + '.jsonl')),
           'cwd':str(folder), 'hook_event_name':event, **extra}
    output = types.SimpleNamespace(buffer=io.BytesIO())
    with mock.patch.object(adapter, 'registrations', return_value=(servers, hooks, [])), \
         mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(env))), mock.patch.object(sys, 'stdout', output):
        module.main()
    return output.buffer.getvalue().decode()
def ask(sid, folder, text):
    return fire(sid, claude_prompt_submit, 'UserPromptSubmit', folder, prompt=text)
def stop(sid, folder):
    fire(sid, capture_stop, 'Stop', folder)
def answered(sid, *turns):
    rows(claude_home / 'projects' / 'p' / (sid + '.jsonl'), *[
        {'type':role, 'sessionId':sid, 'uuid':f'{role}-{n}', 'isSidechain':False, 'cwd':str(folder),
         'message':{'role':role, 'id':f'm{n}', 'content':[{'type':'text','text':f'{role} {n}'}],
                    'stop_reason':'end_turn' if role == 'assistant' else None}}
        for n, folder in enumerate(turns, 1) for role in ('user', 'assistant')])
def row(sid):
    return runs.evidence(VAULT, host)['chats'][sid]
def capture(sid, folder):
    env = {'session_id':sid, 'transcript_path':str(claude_home / 'projects' / 'p' / (sid + '.jsonl')), 'cwd':str(folder)}
    return conversation_capture.hook_capture(VAULT, env, folder.name)
for away in (unbound, other):
    sid = 'moved-to-' + away.name
    assert 'harbor memory' in fire(sid, claude_session_start, 'SessionStart', home_dir, source='startup')
    begun = {k:row(sid)[k] for k in ('key','start','start_entered','start_completed','wiring')}
    assert begun['key'] == 'harbor' and 'OSK warning' not in ask(sid, home_dir, 'user 1')
    # A Bash `cd` in the first turn persists, so its Stop and the next input report the other folder.
    answered(sid, home_dir)
    stop(sid, away)
    said = ask(sid, away, 'user 2')
    assert 'OSK warning' not in said, said
    answered(sid, home_dir, away)
    # Landing is unchanged: an unbound folder continues the pinned scope, another project's scope is refused.
    seen = capture(sid, away)
    assert seen['ok'] == (away == unbound) and ('scope changed' in (seen['capture_error'] or '')) == (away == other), seen
    stop(sid, home_dir)
    assert {k:row(sid)[k] for k in begun} == begun, row(sid)
    assert row(sid)['input'] < row(sid)['last_input'] and row(sid)['waiting'] == 0
    assert A.warning(VAULT, host, sid=sid) == ('', '')
    seen = capture(sid, home_dir)
    assert seen['ok'] and seen['captured_rounds'] == 2 and not seen['capture_error'], seen
    assert (seen['session'], seen['space']) == ('harbor', '00_Scope/W1'), seen
# A chat whose Start never ran is still told, once, wherever it goes next.
sid = 'no-start'
first = ask(sid, home_dir, 'user 1')
assert 'saved memory may not have loaded' in first and 'doctor --told' not in first, first
token, _ = A.warning(VAULT, host, sid=sid)
answered(sid, home_dir)
stop(sid, unbound)
said = ask(sid, unbound, 'user 2')
assert 'saved memory may not have loaded' not in said and A.warning(VAULT, host, sid=sid)[0] == token, said
# A Start in another folder loads that folder's memory, so it begins a new record there.
sid = 'moved-to-other-project'
fire(sid, claude_session_start, 'SessionStart', other, source='resume')
assert row(sid)['key'] == 'other-project' and row(sid)['start'] > begun['start'] and 'input' not in row(sid), row(sid)
''')

    def test_branched_side_chats_inherit_start_across_harnesses(self):
        self.check_case(r'''
import io, types
from osk import display, scope_memory, write
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import capture_stop, claude_prompt_submit, claude_session_start
display.configure(VAULT, language='ko')
proj = root.parent / 'side-proj'
proj.mkdir()
write.bind_session(VAULT, 'side-proj', 'W1')
scope_memory.replace(VAULT, 'side-proj', 'shared side memory', space='00_Scope/W1')

def fire(host, module, env):
    adapter = harness.get(host)
    servers = [{'tokens':[py, str(server), '--harness', host]}]
    hooks = [{'event':adapter.events[k], 'tokens':[py, str(hooks_dir / script)]} for k,script in harness.SCRIPTS.items()]
    output = types.SimpleNamespace(buffer=io.BytesIO())
    with mock.patch.object(adapter, 'registrations', return_value=(servers, hooks, [])), \
         mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(env))), mock.patch.object(sys, 'stdout', output):
        module.main()
    return output.buffer.getvalue().decode()

# 1. Antigravity: side question starting at step_index > 0 inherits parent SessionStart.
ag_parent = 'ag-parent-0001'
ag_parent_tx = home / '.gemini' / 'antigravity' / 'brain' / ag_parent / '.system_generated' / 'logs' / 'transcript_full.jsonl'
rows(ag_parent_tx, {'step_index':0, 'source':'USER_EXPLICIT', 'type':'USER_INPUT', 'status':'DONE', 'content':'hi'})
fire('antigravity', claude_session_start, {
    'conversationId':ag_parent, 'workspacePaths':[str(proj)], 'transcriptPath':str(ag_parent_tx)})
fire('antigravity', claude_prompt_submit, {
    'conversationId':ag_parent, 'workspacePaths':[str(proj)], 'transcriptPath':str(ag_parent_tx),
    'invocationNum':0, 'lastUserInput':'hi'})
fire('antigravity', capture_stop, {
    'conversationId':ag_parent, 'workspacePaths':[str(proj)], 'transcriptPath':str(ag_parent_tx)})

ag_side = 'ag-side-0001'
ag_side_tx = home / '.gemini' / 'antigravity' / 'brain' / ag_side / '.system_generated' / 'logs' / 'transcript_full.jsonl'
rows(ag_side_tx, {'step_index':84, 'source':'USER_EXPLICIT', 'type':'USER_INPUT', 'status':'DONE', 'content':'btw 1'})
ag_env = {'conversationId':ag_side, 'workspacePaths':[str(proj)], 'transcriptPath':str(ag_side_tx),
          'invocationNum':0, 'lastUserInput':'btw 1'}
out1 = fire('antigravity', claude_prompt_submit, ag_env)
assert 'saved memory may not have loaded' not in out1 and 'OSK warning' not in out1, out1
fire('antigravity', capture_stop, ag_env)
out2 = fire('antigravity', claude_prompt_submit, {**ag_env, 'lastUserInput':'btw 2'})
assert 'saved memory may not have loaded' not in out2 and 'OSK warning' not in out2, out2
assert runs.evidence(VAULT, 'antigravity')['chats'][ag_side].get('inherited_start') is True
assert A.warning(VAULT, 'antigravity', sid=ag_side) == ('', '')
assert A._history(runs.evidence(VAULT, 'antigravity'))['missing_start'] == 0
# Side question must not hide the parent's Start evidence or trigger a partial MCP lookup notice.
assert A.evidence(VAULT, 'antigravity', runs.evidence(VAULT, 'antigravity')).get('start')
assert A.lookup_notice(VAULT, 'antigravity', None, 0, 'side-proj') == {}
# A genuine missing Stop in the side question still warns once (not repeated on the next turn).
out3 = fire('antigravity', claude_prompt_submit, {**ag_env, 'lastUserInput':'btw 3 no stop'})
assert 'some replies may not be saved yet' in out3 and 'doctor --told' not in out3, out3
out4 = fire('antigravity', claude_prompt_submit, {**ag_env, 'lastUserInput':'btw 4 still no stop'})
assert 'some replies may not be saved yet' not in out4, out4
# A normal Antigravity chat (step_index == 0) whose Start never ran still warns once.
ag_broken = 'ag-broken-0001'
ag_broken_tx = home / '.gemini' / 'antigravity' / 'brain' / ag_broken / '.system_generated' / 'logs' / 'transcript_full.jsonl'
rows(ag_broken_tx, {'step_index':0, 'source':'USER_EXPLICIT', 'type':'USER_INPUT', 'status':'DONE', 'content':'first'})
broken_out = fire('antigravity', claude_prompt_submit, {
    'conversationId':ag_broken, 'workspacePaths':[str(proj)], 'transcriptPath':str(ag_broken_tx),
    'invocationNum':0, 'lastUserInput':'first'})
assert 'saved memory may not have loaded' in broken_out, broken_out
assert A._history(runs.evidence(VAULT, 'antigravity'))['missing_start'] == 1

# 2. Claude Code: forked session with derived-from via="fork" inherits parent Start.
cl_fork = 'cl-fork-0001'
cl_fork_tx = claude_home / 'projects' / 'p' / f'{cl_fork}.jsonl'
rows(cl_fork_tx,
     {'type':'custom-title', 'sessionId':cl_fork},
     {'type':'derived-from', 'v':1, 'sessionId':cl_fork,
      'sessions':[{'type':'claude_code_session', 'id':'cl-parent-0001', 'via':'fork'}]})
cl_out = fire('claude', claude_prompt_submit, {
    'session_id':cl_fork, 'transcript_path':str(cl_fork_tx), 'cwd':str(proj),
    'hook_event_name':'UserPromptSubmit', 'prompt':'side question'})
assert 'saved memory may not have loaded' not in cl_out and 'OSK warning' not in cl_out, cl_out
assert A._history(runs.evidence(VAULT, 'claude'))['missing_start'] == 0
# derived-from via="subprocess" is not a user fork and still warns once when Start is missing.
cl_sub = 'cl-sub-0001'
cl_sub_tx = claude_home / 'projects' / 'p' / f'{cl_sub}.jsonl'
rows(cl_sub_tx, {'type':'derived-from', 'v':1, 'sessionId':cl_sub,
                 'sessions':[{'type':'claude_code_session', 'id':'cl-parent-0001', 'via':'subprocess'}]})
cl_sub_out = fire('claude', claude_prompt_submit, {
    'session_id':cl_sub, 'transcript_path':str(cl_sub_tx), 'cwd':str(proj),
    'hook_event_name':'UserPromptSubmit', 'prompt':'hello'})
assert 'saved memory may not have loaded' in cl_sub_out, cl_sub_out

# 3. Codex: forked side thread with forked_from_id in session_meta inherits parent Start.
cx_fork = 'cx-fork-0001'
cx_fork_tx = codex_home / 'sessions' / f'rollout-{cx_fork}.jsonl'
rows(cx_fork_tx, {'type':'session_meta', 'payload':{'id':cx_fork, 'forked_from_id':'cx-parent-0001'}})
cx_out = fire('codex', claude_prompt_submit, {
    'session_id':cx_fork, 'transcript_path':str(cx_fork_tx), 'cwd':str(proj),
    'hook_event_name':'UserPromptSubmit', 'prompt':'forked question', 'turn_id':'t1'})
assert 'saved memory may not have loaded' not in cx_out and 'OSK warning' not in cx_out, cx_out
assert A._history(runs.evidence(VAULT, 'codex'))['missing_start'] == 0
# Normal Codex thread without forked_from_id still warns once when Start is missing.
cx_plain = 'cx-plain-0001'
cx_plain_tx = codex_home / 'sessions' / f'rollout-{cx_plain}.jsonl'
rows(cx_plain_tx, {'type':'session_meta', 'payload':{'id':cx_plain}})
cx_plain_out = fire('codex', claude_prompt_submit, {
    'session_id':cx_plain, 'transcript_path':str(cx_plain_tx), 'cwd':str(proj),
    'hook_event_name':'UserPromptSubmit', 'prompt':'hello', 'turn_id':'t1'})
assert 'saved memory may not have loaded' in cx_plain_out, cx_plain_out
''')

    def test_per_chat_activation_warning_is_injected_once_without_doctor_told(self):
        self.check_case(r'''
import io, types
from osk import display, notices
from osk.harness import activation as A
sys.path.insert(0, str(tested_hooks))
import capture_stop, claude_prompt_submit, claude_session_start
display.configure(VAULT, language='ko')
proj = root.parent / 'ko-proj'
proj.mkdir()
host, sid = 'claude', 'ko-no-start'
adapter = harness.get(host)
servers = [{'tokens':[py, str(server), '--harness', host]}]
hooks = [{'event':adapter.events[k], 'tokens':[py, str(hooks_dir / script)]} for k,script in harness.SCRIPTS.items()]

def fire(module, event, **extra):
    tx = claude_home / 'projects' / 'p' / f'{sid}.jsonl'
    env = {'session_id':sid, 'transcript_path':str(tx),
           'cwd':str(proj), 'hook_event_name':event, **extra}
    output = types.SimpleNamespace(buffer=io.BytesIO())
    with mock.patch.object(adapter, 'registrations', return_value=(servers, hooks, [])), \
         mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(env))), mock.patch.object(sys, 'stdout', output):
        module.main()
    return output.buffer.getvalue().decode()

turn_n = [0]
def stop():
    turn_n[0] += 1
    tx = claude_home / 'projects' / 'p' / f'{sid}.jsonl'
    tx.parent.mkdir(parents=True, exist_ok=True)
    with tx.open('a', encoding='utf-8') as f:
        f.write(json.dumps({'type':'assistant', 'sessionId':sid, 'uuid':f'a-{turn_n[0]}'}) + '\n')
    fire(capture_stop, 'Stop')

# Turn 1 fails to emit: warning is NOT marked shown and retries on Turn 2.
with mock.patch.object(claude_session_start, 'emit_context', side_effect=[OSError('write failed'), False]):
    fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 0')
stop()

# Turn 1 (real emit): injected once in Korean relay format, without requiring doctor --told.
t1 = fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 1')
assert 'Relay once in Korean' in t1 and 'saved memory may not have loaded' in t1, t1
assert 'doctor --told' not in t1, t1
stop()

# Turn 2 without calling doctor --told: same warning is NOT re-injected.
t2 = fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 2')
assert 'saved memory may not have loaded' not in t2 and 'OSK warning' not in t2, t2

# Turn 3 skips Stop (waiting == 2): the NEW Stop warning IS injected once.
t3 = fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 3')
assert 'some replies may not be saved yet' in t3 and 'doctor --told' not in t3, t3

# Turn 4 still waiting (waiting == 3): same Stop warning is NOT re-injected.
t4 = fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 4')
assert 'some replies may not be saved yet' not in t4 and 'OSK warning' not in t4, t4

# After Stop recovers, Turn 5 does NOT replay the already-shown Start warning.
stop()
t5 = fire(claude_prompt_submit, 'UserPromptSubmit', prompt='turn 5')
assert 'saved memory may not have loaded' not in t5 and 'OSK warning' not in t5, t5

# Vault-wide notices.render still requires doctor --told by default (confirm=True).
wide_tok, wide_msg = A.warning(VAULT, host)
rendered, _, _ = notices.render(VAULT, False, wide_tok, wide_msg)
assert 'doctor --told' in rendered, rendered
''')
