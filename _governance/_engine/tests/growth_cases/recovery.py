"""Device-local, single-conversation recovery (#653). No real CLI or subscription."""
import private_tmp  # noqa: F401
import textwrap

PRELUDE = """
import os, time
from datetime import datetime, timezone
from unittest.mock import patch, Mock
from osk import conversation_capture as capture, conversation_state as cursors, growth_status, integration
from osk import response_growth as rg, review_recovery as recovery, worker_preflight, worker_usage
source = {'harness':'claude', 'conversation_id':'trigger'}
def chat(sid, count=1, hours=14, **metadata):
    path = VAULT.root.parent / (sid + '.jsonl')
    at = time.time() - hours * 3600
    rows = []
    for i in range(count):
        row = {'sessionId':sid, 'timestamp':datetime.fromtimestamp(at, timezone.utc).isoformat()}
        rows.extend([dict(row, type='user', uuid=sid+'u'+str(i), permissionMode='bypassPermissions',
                          message={'role':'user','content':'question '+sid+str(i)}),
                     dict(row, type='assistant', uuid=sid+'a'+str(i),
                          message={'role':'assistant','id':sid+'m'+str(i),'model':'parent-model',
                                   'content':[{'type':'text','text':'answer '+sid+str(i)}],'stop_reason':'end_turn'})])
    path.write_text(''.join(json.dumps(r)+chr(10) for r in rows), encoding='utf-8')
    os.utime(path, (at, at))
    result = capture.capture(VAULT, 'claude', sid, str(path), sid+'-project', space='00_Scope/W1')
    assert result['ok'], result
    with cursors.state_lock(VAULT, 'claude', sid) as p:
        state = cursors.load_state(VAULT, p, 'claude', sid)
        state.update(metadata)
        cursors.save_state(p, state)
    return path
def cursor(sid):
    return cursors.load_state(VAULT, cursors.state_path(VAULT,'claude',sid), 'claude',sid)
def pick():
    return recovery._pick(VAULT, cursors.inventory(VAULT), source, {}, time.time())
def check(done=True, prepare=lambda: ([sys.executable, '-c', packet_worker()], dict(os.environ)), enabled=lambda: True):
    return recovery.consider(VAULT, source, done, prepare, enabled)
clock = recovery._path(VAULT)
"""


class RecoveryCases:
    def recovery_case(self, code):
        self.check_case(PRELUDE + textwrap.dedent(code))

    def test_recovery_owns_only_one_old_range_and_never_a_daily_run(self):
        self.recovery_case("""
            stop_profile()
            node('Pending')
            chat('trigger', hours=100)
            chat('short', hours=80)
            chat('failed', 12, response_growth={'failed':{'count':2}})
            assert pick()['conversation_id'] == 'failed'
            before = cursor('trigger'), cursor('short')
            with patch.object(worker_usage, 'claude_week', return_value=.2), \\
                    patch.object(integration, 'catchup', side_effect=AssertionError('daily capture')), \\
                    patch.object(growth, '_fork_scope', side_effect=AssertionError('fork work')):
                result = check()
            records = growth_ledger.ledger_records(VAULT)
            plan, = [r for r in records if r['kind']=='plan']
            run, = [r for r in records if r['kind']=='run']
            assert run['ok'] and run['state'] == result, run
            assert plan['work_context'] == plan['invocation'] == 'recovery', plan
            assert [k for k in growth_ledger.QUEUES if plan[k]] == ['scope_jobs'], plan
            prompt = VAULT.root / '.osk/growth/runs' / plan['rid'] / 'prompt.txt'
            job = json.loads(prompt.read_text(encoding='utf-8').splitlines()[-1])['scope_jobs'][0]
            assert 'pending_refs' not in plan['scope_jobs'][0]
            assert job['conversation_id'] == 'failed' and len(job['pending_refs']) == 9, job
            assert job['remaining_rounds'] == 3, job
            assert len(cursors.pending_refs(cursor('failed'))) == 3
            assert before == (cursor('trigger'), cursor('short'))
            assert not growth_ledger.daily_status(VAULT)['ran']
            report = growth_status.report(VAULT, until=datetime.fromtimestamp(time.time()+1,timezone.utc).isoformat())
            assert report['runs']['by_invocation'] == {'recovery':1}, report['runs']
            assert report['recovery']['state'] == result and report['recovery']['attempted_at']
            assert check(prepare=None) == 'budget'
            assert 'failed' not in clock.read_text() and 'question' not in clock.read_text()
        """)

    def test_recovery_priorities_exclusions_and_revalidation(self):
        self.recovery_case("""
            chat('trigger', hours=50)
            chat('recent', hours=11)
            chat('pending', hours=24, capture_pending=True)
            chat('broken', hours=24, capture_error='broken')
            chat('excluded', hours=24, excluded=True)
            chat('missing', hours=24).unlink()
            chat('optout', hours=24, response_growth_route={'mode':'off','reason':'user disabled'})
            assert not pick()
            assert not recovery._pick(VAULT, cursors.inventory(VAULT), dict(source, harness='codex'), {}, time.time())
            chat('short', hours=48)
            assert pick()['conversation_id'] == 'short'
            chat('deferred', hours=24, reviews=[{'outcome':'deferred'}])
            assert pick()['conversation_id'] == 'deferred'
            chat('legacy', response_growth_route={'mode':'off','reason':recovery._LEGACY_DESKTOP})
            target = pick()
            assert target['conversation_id'] == 'legacy', target
            assert not integration.recovery_job(VAULT, dict(target, first='stale'), 9)
            with cursors.state_lock(VAULT, 'claude', 'legacy') as p:
                state = cursor('legacy')
                state['capture_pending'] = True
                cursors.save_state(p, state)
            assert not integration.recovery_job(VAULT, target, 9)
            assert not growth_ledger.ledger_records(VAULT)
        """)

    def test_recovery_follows_reopened_ranges_even_after_a_deferred_split(self):
        self.recovery_case("""
            from osk import conversation_review
            sid = 'repair'
            chat(sid, 17, reviewed_count=17)
            # IDs sort u10 before u2. After a split either child token can sort first.
            for indices in (range(2,17), [2,10]):
                with cursors.state_lock(VAULT, 'claude', sid) as p:
                    s = cursor(sid)
                    turns = [s['rounds'][i] for i in indices]
                    capture._reopen_resumed(s, turns, set())
                    cursors.save_state(p, s)
                if len(turns) > 9:
                    first = integration.prompt(VAULT, 'claude', sid, max_rounds=9, include_organization=False)
                    assert len(first['pending_refs']) == 9
                    conversation_review.acknowledge(VAULT, 'claude', sid, first['through'], 'deferred', 'Try again.')
                remaining = {t['ref'] for t in turns}
                while remaining:
                    target = pick()
                    job = integration.recovery_job(VAULT, target, 9)
                    assert job and job['pending_refs'][0] == target['first'], target
                    reviewed = set(job['pending_refs'])
                    assert 0 < len(reviewed) <= 9 and reviewed <= remaining
                    conversation_review.acknowledge(VAULT, 'claude', sid, job['through'], 'no_value', 'Checked.')
                    remaining -= reviewed
                assert not pick()
        """)

    def test_recovery_short_chats_need_a_quiet_day_and_preflight(self):
        self.recovery_case("""
            chat('other', reviews=[{'outcome':'no_value','at':core.now_iso()}])
            assert check(False, prepare=None) == 'recent'
            assert check(False, prepare=None) == 'throttled'
            assert recovery.consider(VAULT, dict(source, harness='codex'), False, None, lambda:True) == 'recent'
            assert check(True, prepare=Mock(side_effect=ValueError('no login'))) == 'unavailable'
            assert recovery.status(VAULT)['attempted_at'] is None
            with patch.object(worker_usage, 'claude_week', return_value=None):
                assert check() == 'no_signal'
            with patch.object(worker_usage, 'claude_week', return_value=.90):
                assert check() == 'rest'
            assert check(prepare=None, enabled=lambda:False) == 'disabled'
            with patch.object(worker_usage, 'claude_week', return_value=.45):
                assert check(enabled=Mock(side_effect=[True,False])) == 'disabled'
                later = time.time() + recovery.DAY + 2
                with patch.object(time,'time', return_value=later), patch.object(growth,'run',return_value={'state':'busy'}) as worker:
                    assert check(False) == 'busy'
                    assert worker.call_args.kwargs['invocation'] == 'recovery'
                    assert recovery.status(VAULT)['attempted_at'] is None
            assert not growth_ledger.ledger_records(VAULT)
        """)

    def test_recovery_nonblocking_and_failed_ranges_yield_to_other_chats(self):
        self.recovery_case("""
            chat('one', hours=48)
            chat('two')
            attempts = []
            def fail(vault, command, **kw):
                attempts.append(kw['scope_job']['conversation_id'])
                assert check(prepare=None) == 'busy'
                return {'ok':False, 'state':'incomplete'}
            start = time.time()
            with patch.object(worker_usage, 'claude_week', return_value=.2), patch.object(growth,'run', side_effect=fail):
                for day, expected in [(0,'one'), (1,'two'), (2,'one'), (3,'two')]:
                    with patch.object(time, 'time', return_value=start + day * recovery.DAY):
                        assert check() == 'incomplete'
                        assert attempts[-1] == expected
                        assert check(prepare=None) == 'budget'
                with patch.object(time, 'time', return_value=start + 4 * recovery.DAY):
                    assert check(prepare=None) == 'empty'
                    assert recovery.status(VAULT)['delayed'] == 2
                with patch.object(time, 'time', return_value=start + 6 * recovery.DAY):
                    assert check() == 'incomplete'
                    assert recovery._read(clock)['delays'][pick()['key']]['until'] == start + 13 * recovery.DAY
            assert attempts == ['one','two','one','two','one']
        """)

    def test_recovery_codex_requires_both_windows_and_ordinary_usage(self):
        self.recovery_case("""
            good = dict(signal=True, exhausted=False, weekly=83, five_hour=89, ordinary=True)
            for change, reason in [({},None), ({'weekly':90},'rest'), ({'five_hour':90},'rest'),
                                   ({'ordinary':False,'has_credits':True},'no_signal'),
                                   ({'exhausted':True},'exhausted'), ({'signal':False},'no_signal'),
                                   ({'weekly':None},'no_signal'), ({'five_hour':-1},'no_signal')]:
                with patch.object(worker_usage,'codex_limits',return_value={**good,**change}):
                    assert worker_usage.pause_reason(VAULT, 'codex', [sys.executable], extra=True)[0] == reason, change
            assert recovery.consider(VAULT, dict(source, harness='antigravity'), True, None, lambda:True) == 'disabled'
        """)

    def test_recovery_starts_fresh_on_the_verified_subscription(self):
        self.recovery_case("""
            import tomllib
            for name in ('codex', 'claude'):
                exe = str(VAULT.root / name)
                current = dict(source, harness=name, cwd=str(VAULT.root.parent), model='original-model',
                               sandbox_policy={'type':'read-only'}, approval_policy='never', effort='high')
                with patch.object(worker_preflight,'preflight',return_value=exe) as verify, \\
                        patch.object(rg,'runtime_env',return_value={'CODEX_THREAD_ID':'trigger','CODEX_VERSION':'1.2.3'}), \\
                        patch.dict(os.environ, OPENAI_API_KEY='secret',ANTHROPIC_API_KEY='secret',CLAUDE_CODE_SESSION_ID='trigger'):
                    argv, env = rg._recovery_worker(VAULT, current, exe)
                assert len(verify.call_args_list) == 2
                assert verify.call_args_list[0].args[1] == current
                assert verify.call_args.args[1] == {'harness':name,'cwd':str(VAULT.root)}
                assert verify.call_args.kwargs['require_version'] is False
                assert {'fork','--fork-session','--resume','resume','trigger'}.isdisjoint(argv)
                assert {'OPENAI_API_KEY','ANTHROPIC_API_KEY','CODEX_VERSION','CODEX_THREAD_ID','CLAUDE_CODE_SESSION_ID'}.isdisjoint(env)
                assert argv[argv.index('--model')+1] == current['model']
                if name == 'claude':
                    assert '--strict-mcp-config' in argv and argv[argv.index('--tools')+1] == ''
                    assert worker_preflight.claude_fork_command(argv)
                else:
                    assert '--ignore-user-config' in argv
                    overrides = tomllib.loads(chr(10).join(b for a,b in zip(argv,argv[1:]) if a == '-c'))
                    assert overrides['forced_login_method'] == 'chatgpt' and overrides['sandbox_mode'] == 'read-only'
                    server, = overrides['mcp_servers'].values()
                    assert server['env']['OSK_VAULT_ROOT'] == str(VAULT.root) and overrides['hooks']
        """)

    def test_recovery_only_after_a_new_final_and_preserves_the_stop_result(self):
        self.recovery_case("""
            sid = source['conversation_id']
            assert 'per 24 hours' in rg.recovery_notice('codex') and not rg.recovery_notice('antigravity')
            native = VAULT.root.parent / (sid+'.jsonl')
            config = rg.config_path(VAULT)
            config.parent.mkdir(exist_ok=True)
            env = {'harness':'claude','session_id':sid,'transcript_path':str(native),
                   'session':sid+'-project','permission_mode':'bypassPermissions'}
            for off in (False,None):
                config.write_text(json.dumps({'claude':off}), encoding='utf-8')
                with patch.object(recovery,'consider') as extra:
                    assert rg.process_stop(VAULT,env)['state'] == 'disabled' and not extra.called
            config.write_text(json.dumps({'claude':sys.executable}), encoding='utf-8')
            rg.initialize(VAULT, env)
            calls = []
            def consider(vault, src, done, prepare, enabled):
                calls.append(done)
                assert enabled() and src['conversation_id'] == sid
                state = cursor(sid)
                assert state['response_growth_stop']['state'] == ('complete' if done else 'not_due')
                if done:
                    raise RuntimeError('failed in independent recovery')
            success = {'ok':True,'state':'complete','scope_outcomes':{'own':{'status':'complete'}}}
            with patch.object(recovery,'consider',side_effect=consider), patch.object(rg,'run',return_value=success) as own:
                chat(sid, 1, hours=0)
                assert rg.process_stop(VAULT,env)['state'] == 'not_due'
                rg.process_stop(VAULT,env)
                assert calls == [False] and not own.called
                chat(sid, 9, hours=0)
                assert rg.process_stop(VAULT,env) == success
                rg.process_stop(VAULT,env)
                assert calls == [False,True] and own.call_count == 1
                assert cursor(sid)['response_growth']['attempted_count'] == 9
                chat(sid, 18, hours=0)
                own.return_value = {'ok':False,'state':'incomplete'}
                assert rg.process_stop(VAULT,env)['state'] == 'incomplete'
                assert calls == [False,True] and own.call_count == 2
        """)

    def test_recovery_codex_old_desktop_does_not_resume_either_session(self):
        self.recovery_case("""
            stop_profile()
            sid = 'old-desktop'
            path = VAULT.root.parent / (sid + '.jsonl')
            old = datetime.fromtimestamp(time.time()-13*3600, timezone.utc).isoformat()
            rows = [
                ('session_meta',dict(id=sid,source='vscode',originator='Codex Desktop',cli_version='0.1.0')),
                ('event_msg',dict(type='task_started',turn_id='one')),
                ('turn_context',dict(turn_id='one')),
                ('response_item',dict(type='message',role='user',content=[dict(type='input_text',text='old topic')])),
                ('event_msg',dict(type='user_message',message='old topic',images=[])),
                ('response_item',dict(type='message',role='assistant',content=[dict(type='output_text',text='old answer')])),
                ('event_msg',dict(type='agent_message',phase='final_answer',message='old answer')),
                ('event_msg',dict(type='task_complete',turn_id='one',last_agent_message='old answer'))]
            path.write_text(''.join(json.dumps(dict(type=t,payload=p,timestamp=old))+chr(10) for t,p in rows),encoding='utf-8')
            cap = capture.capture(VAULT, 'codex', sid, str(path), 'earlier', space='00_Scope/W1')
            assert cap['ok'] and cap['captured_rounds'] == 1, cap
            with cursors.state_lock(VAULT, 'codex', sid) as p:
                state = cursors.load_state(VAULT,p,'codex',sid)
                state['response_growth_route'] = dict(mode='off', reason=recovery._LEGACY_DESKTOP)
                cursors.save_state(p,state)
            # Another device's scheduled review in the shared ledger cannot consume this device's opportunity.
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'plan','work_context':'daily','invocation':'scheduled'})
            source.update(harness='codex', conversation_id='current-chat-93', model='current-model',
                          cli_version='1.2.3', cwd=str(VAULT.root), sandbox_policy={'type':'read-only'},
                          approval_policy='never', effort='high')
            cli = str(VAULT.root / 'codex')
            def prepare():
                return rg._recovery_worker(VAULT, source, cli)
            def launch(vault, command, text, env, cwd, timeout, directory, *args):
                assert command[1] == 'exec' and not {'resume','fork',source['conversation_id'],sid}.intersection(command)
                assert env['OSK_GROWTH_WORKER'] == '1' and 'CODEX_THREAD_ID' not in env
                assert any('.env_vars=' in arg and 'OSK_GROWTH_WORKER' in arg for arg in command)
                assert 'native:codex:old-desktop:one' in text and source['conversation_id'] not in text
                assert 'Read each one with read_cited' in text
                (directory / 'stdout.txt').write_text('', encoding='utf-8')
                return None, 0, None
            quota = dict(signal=True,exhausted=False,ordinary=True,weekly=0,five_hour=0)
            with patch.object(worker_preflight,'preflight',return_value=cli) as verify, \\
                    patch.object(rg,'runtime_env',return_value={}), \\
                    patch.object(worker_process,'check_command',return_value={'ok':True,'executable':cli}), \\
                    patch.object(worker_usage,'codex_limits',return_value=quota), \\
                    patch.object(growth,'_launch',side_effect=launch) as called:
                assert check(False,prepare=prepare) == 'incomplete'
                assert called.call_count == 1
                assert [c.args[1].get('cli_version') for c in verify.call_args_list] == ['1.2.3',None]
            assert len(cursors.pending_refs(cursors.load_state(VAULT,p,'codex',sid))) == 1
            assert recovery.status(VAULT)['delayed'] == 1
        """)
