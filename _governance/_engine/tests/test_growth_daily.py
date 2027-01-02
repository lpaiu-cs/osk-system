"""Run with python tests/test_growth_daily.py; every check owns a subprocess mini-vault.

The scheduled run's day (#175, decision of 2026-10-18): Codex limit reads, waits instead of
failures, batches, the weekly limit, and per-batch tokens and cache hits."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_growth import BOOT, ENGINE  # the mini-vault fixture only; its cases run in their own process

DAILY = BOOT + """
import os, subprocess, time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from osk import growth_daily, integration, services, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_usage
def shell(name, script):
    # A native-looking executable (`codex`, `claude`) that runs a Python fixture.
    fake = VAULT.root / (name + '-fake.py')
    fake.write_text(script, encoding='utf-8')
    if os.name == 'nt':
        cli = VAULT.root / (name + '.cmd')
        cli.write_text('@"' + sys.executable + '" "' + str(fake) + '" %*' + chr(13) + chr(10), encoding='utf-8')
    else:
        cli = VAULT.root / name
        cli.write_text('#!/bin/sh' + chr(10) + 'exec "' + sys.executable + '" "' + str(fake) + '" "$@"' + chr(10),
                       encoding='utf-8')
        cli.chmod(0o755)
    return str(cli)
def lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
    return path
def adjustment(limit, at=None, **budgets):
    return {'at': (at or datetime.now(timezone.utc).astimezone()).isoformat(timespec='seconds'), 'limit': limit,
            'providers': {p: {'budget': b} for p, b in budgets.items()}}
# The day resolves argv[0] as the runner does; these cases name executables that do not exist.
def no_rechecks(run):
    # Nothing waits for a recheck: those batches find an empty queue and stay out of `run`'s sight.
    def wrapped(vault, command, **args):
        if args['queues'] == growth_daily.RECHECK:
            return {'ok': True, 'state': 'skipped', 'selected': 0}
        return run(vault, command, **args)
    return wrapped
resolved = patch.object(worker_process, 'check_command', lambda vault, command, **k: {'ok': True, 'executable': command[0]})
"""


class DailyTests(unittest.TestCase):
    def check_case(self, source):
        with tempfile.TemporaryDirectory(prefix="osk-growth-daily-") as directory:
            env = dict(os.environ, OSK_VAULT_ROOT=directory, PYTHONPATH=str(ENGINE), CODEX_HOME=directory + "/codex",
                       PYTHONDONTWRITEBYTECODE="1", TEMP=directory, TMP=directory, OSK_HOOK_WORKER="0")
            result = subprocess.run([sys.executable, "-B", "-c", DAILY + textwrap.dedent(source)],
                                    env=env, cwd=directory, capture_output=True,
                                    text=True, encoding="utf-8", timeout=150,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_compact_manifest_and_run_keep_decisions(self):
        self.check_case("""
            job = dict(key='org',scope='W1',snapshot='hash',nodes=['PRIVATE'],
                       review_units=[dict(unit='ok',view='PRIVATE')])
            chat = dict(key='chat',harness='abc',conversation_id='sid',through='t',reviewed_rounds=3,
                        reverted_reviewed=1,repair_pending={'x':1},pending_refs=['PRIVATE'])
            pair = dict(key='pair',id='i',target_key='j',node='a',target='b',node_state='ns',
                        target_state='ts',loop=['PRIVATE'],change='PRIVATE')
            p = growth._ledger_plan(dict(scope_jobs=[chat],recheck_jobs=[pair],
                                        organization_jobs=[job,{'key':'h','cluster_id':'c'}]))
            assert 'PRIVATE' not in str(p) and chat['pending_refs']
            assert p['scope_jobs'][0]['reverted_reviewed']==1 and p['recheck_jobs'][0]['loop'] is True
            assert p['organization_jobs'][1]=={'key':'h','cluster_id':'c'}
            entry = dict(key='org',outcome='complete',reason='read',checked=[{'unit':'ok'},{'unit':'no'}])
            assert growth_reviews._check_organization(entry,p,[],'org')['checked']==[{'unit':'ok'}]
            r = dict(kind='run', manifest='m', ok=False, returncode=0, state='incomplete',
                     scope_outcomes={'chat':dict(status='complete',review='PRIVATE',reason='PRIVATE')},
                     retry=dict(output='run/retry',reason='PRIVATE'),capture={'errors':['PRIVATE']},
                     final_reviews=dict(state='incomplete',errors=['PRIVATE'],faults=[]))
            for fields, reason in [({},None), (dict(state='limited',returncode=1),None),
                    (dict(returncode=7),'worker.abnormal_exit'),
                    (dict(final_reviews=dict(state='incomplete',errors=['PRIVATE'],faults=['PRIVATE'])),
                     'save.state_write_failed')]:
                original = dict(r,**fields)
                saved = growth_ledger.compact_run(original)
                assert saved.get('error')==reason and 'PRIVATE' not in str(saved), saved
                assert saved['scope_outcomes']['chat']=={'status':'complete'}
                assert growth_ledger.run_failed(saved)==growth_ledger.run_failed(original)
            assert growth_ledger.item_errors(r)==1 and r['retry']['reason']=='PRIVATE'
        """)

    def test_operations_list_problems_until_they_recover(self):
        self.check_case("""
            from osk import growth_ops as ops, growth_status, usage_health
            def observe(code, target='PRIVATE'):
                ops.observe(VAULT,[(target,'scope',code)])
            def alerts():
                return usage_health.collect(VAULT,0,{},{},{})
            observe('worker.timeout')
            assert not alerts()['alerts'].get('Recurring scheduled run problems')   # it can pass on its own
            observe('worker.timeout')
            found=alerts()
            assert found['run_problems']==['worker.timeout'] and 'Recurring scheduled run problems' in found['alerts'],found
            item,=growth_status.report(VAULT)['operations']
            assert (item['code'],item['work'],item['count'],item['affected'])==('worker.timeout',['scope'],2,1),item
            assert 'PRIVATE' not in str(item) and item['first']<=item['last']
            observe(None)
            assert not ops.status(VAULT) and not alerts()['run_problems']
            observe('worker.timeout')
            assert ops.status(VAULT)[0]['count']==1
            observe(None)
            # A chat's own review goes back to the chat and is tried again. It is listed, but is no scheduled run.
            def failed(invocation):
                with core.device_lock(VAULT):
                    ops.run_locked(VAULT,{'invocation':invocation},dict(state='failed',ok=False,provider='claude',error='worker.timeout'))
            for work in ('stop_hook','recovery'):
                failed(work); failed(work)
            assert [i['count'] for i in ops.status(VAULT)]==[2,2] and not alerts()['run_problems'],ops.status(VAULT)
            failed('scheduled'); failed('scheduled')
            assert alerts()['run_problems']==['worker.timeout']
            # Listing a problem never starts a worker.
            with patch.object(growth,'_launch',side_effect=AssertionError('unexpected worker')):
                day=growth_daily.daily(VAULT,[[sys.executable,'-c','pass']],invocation='manual')
            assert day['ok'],day
            (VAULT.root/ops._RECORD).write_text('{',encoding='utf-8')
            found=alerts()
            assert 'Could not check scheduled run problems' in found['alerts'],found
            assert usage_health.unseen(found)=={'Review sign-in required','Recurring scheduled run problems'},found
        """)

    def test_operations_count_overview_failures_in_a_row_whatever_stopped_them(self):
        self.check_case("""
            from osk import growth_ops as ops, usage_health
            def ended(provider,error=None,*,overview=True):
                row=dict(review_role='meta',provider=provider,error=error,ok=not error,returncode=int(bool(error)))
                with core.mutation_lock(VAULT):
                    ops.run_locked(VAULT,{},row,overview)
            def announced():
                return usage_health.collect(VAULT,0,{},{},{})['run_problems']
            ended('codex','worker.timeout')
            ended('codex',overview=False)   # ordinary selection works in between
            assert [(p['work'],p['count']) for p in ops.status(VAULT)]==[(['overview'],1)] and not announced()
            ended('claude','parse.unreadable')
            assert announced()==['parse.unreadable']
            for _ in range(2):
                ended('codex','worker.timeout',overview=False)
            assert announced()==['parse.unreadable','worker.timeout']
            ended('codex')   # the overview carried the same candidates
            assert not ops.status(VAULT)
        """)

    def test_operations_aborted_day_is_retryable(self):
        self.check_case("""
            from osk import growth_status
            with patch.object(growth_daily,'_week_limit',side_effect=ValueError('PRIVATE')):
                try: growth_daily.daily(VAULT,[['worker']])
                except ValueError as exc: assert 'PRIVATE' in str(exc)
                else: assert False
            day=json.loads((VAULT.root/growth_daily.DAYS).read_text(encoding='utf8'))
            assert day['state']=='aborted' and day['error'].startswith('plan.') and 'PRIVATE' not in str(day)
            assert not growth_daily._completed_since(VAULT,0)
            assert day['error'] in str(growth_status.report(VAULT)['operations'])
            assert not growth_ledger.ledger_records(VAULT)
        """)

    def test_operations_worker_exit_and_hub_failures(self):
        self.check_case("""
            from osk import hub_review, hub_activity
            def launch(vault,command,text,env,cwd,timeout,directory):
                lines(directory/'stdout.txt',[answer])
                return None,exitcode,None
            def run():
                with patch.object(growth,'_launch',side_effect=launch):
                    growth._hub_batch(VAULT,['claude'],None,None,100,{'rid':'m'},
                                      {'candidates':[],'notebooks':{},'common':''})
                row=growth_ledger.ledger_records(VAULT)[-1]
                assert 'PRIVATE' not in str(row), row
                return row['error']
            from osk import worker_usage
            missing=VAULT.root/'missing'
            assert worker_usage.failure(missing,1,'Codex review turn did not complete')=='worker.abnormal_exit'
            assert worker_usage.failure(missing,1,'Codex review deadline expired')=='worker.timeout'
            with patch.object(worker_usage,'pause_reason',side_effect=[
                    ('no_signal',dict(signal=False,error='PRIVATE')), (None,None)]):
                who,limits,skipped=growth_daily._choose(VAULT,{'codex':[], 'claude':[]},{})
            assert who=='claude' and limits=={'signal':False} and skipped=={'codex':'no_signal'}
            exitcode=1
            answer=dict(type='result',is_error=True,result='Failed to refresh OAuth token PRIVATE')
            assert run()=='worker.auth_refresh_conflict'
            exitcode=0
            answer={'PRIVATE':1}
            assert run().startswith('parse.')
            answer={'osk_meta':{'enqueue':['PRIVATE'],'skip':[]}}
            with patch.object(hub_review,'apply_selection',side_effect=hub_activity.StaleAssignment('PRIVATE')):
                assert run()=='apply.stale_assignment'
            with patch.object(hub_review,'apply_selection',side_effect=ValueError('PRIVATE')):
                assert run()=='apply.change_rejected'
        """)

    def test_operations_cleanup_preserves_evidence_and_unfinished_work(self):
        self.check_case("""
            from osk import growth_ops, containment
            rows=[]
            now=datetime.now(timezone.utc)
            def run(number, age=25, **fields):
                rid=f'00000000-0000-7000-8000-{number:012x}'
                plan={'kind':'plan','rid':rid}
                rows.extend([plan,dict(dict(kind='run',manifest=rid,returncode=0,at=(now-timedelta(hours=age)).isoformat()),**fields)])
                folder=VAULT.root/'.osk/growth/runs'/rid
                lines(folder/'stdout.txt',[{'sample':'local'}])
                return folder
            eligible=run(1)
            lines(eligible/'retry'/'stderr.txt',[])
            lines(eligible/'other.txt',[])
            fresh=run(2,23)
            protected=run(3)
            lines(protected/'followup'/'stdout.txt',[])
            lines(containment.containment_path(VAULT),[{'claude':{'reason':'audit',
                  'output':(protected/'followup').relative_to(VAULT.root).as_posix()}}])
            legacy=run(4,provider='claude',output='local')
            pending=run(5)
            rows.pop()
            feedback=run(6,scope_outcomes={'chat':{'status':'pending'}})
            lines(feedback/'prompt.txt',[{'scope_jobs':[{'feedback_enabled':True}]}])
            failed=run(7,24*29,returncode=3,error='worker.abnormal_exit')
            lines(failed/'stderr.txt',[{'only':'here'}])
            stale=run(8,24*31,returncode=3,error='worker.abnormal_exit')
            assert growth_ops.prune(VAULT,rows,now)==2
            assert not stale.exists() and (failed/'stderr.txt').is_file()
            assert not (eligible/'stdout.txt').exists() and not (eligible/'retry').exists()
            assert (eligible/'other.txt').exists()
            for folder in [fresh,protected/'followup',legacy,pending,feedback]:
                assert (folder/'stdout.txt').is_file(),folder
            assert growth_ops.prune(VAULT,rows,now)==0
        """)

    def test_operations_notice_a_failed_activity_write_until_the_next_scan(self):
        self.check_case("""
            from osk import growth_ops as ops, hub_activity, growth_status
            with patch.object(organization,'save_state',side_effect=OSError('PRIVATE')):
                node('Written')
            shown=growth_status.report(VAULT)['operations']
            assert [i['code'] for i in shown]==['save.activity_write_failed'] and 'PRIVATE' not in str(shown),shown
            with core.mutation_lock(VAULT):
                hub_activity.refresh_locked(VAULT,graph.Index(VAULT))
            assert not ops.status(VAULT)
        """)

    def test_operations_ask_for_sign_in_only_when_the_cli_says_so(self):
        self.check_case("""
            from osk import usage_health, worker_preflight
            def alert():
                return usage_health.collect(VAULT,0,{},{},{})['alerts'].get('Review sign-in required')
            def message(text, error=None):
                # Claude Code 2.1.332: the message names the cause, the result event does not.
                return [dict(type='assistant',message=dict(content=[dict(type='text',text=text)]),**({'error':error} if error else {})),
                        dict(type='result',subtype='success',is_error=True,result=text)]
            def launch(vault,command,text,env,cwd,timeout,directory,*live):
                lines(directory/'stdout.txt',output)
                return None,code,None
            node('Seed')
            def run():
                with patch.object(growth,'_launch',side_effect=launch):
                    growth.run(VAULT,['claude','-p'],queues=['candidates'],limit=1,capture=False)
                return growth_ledger.ledger_records(VAULT)[-1].get('error')
            with resolved:
                code=1
                output=message('Failed to refresh OAuth token: another process','server_error')
                assert run()=='worker.auth_refresh_conflict' and not alert()
                output=message('API Error: 500','server_error')
                assert run()=='worker.provider_error' and not alert()
                output=message('Failed to authenticate: OAuth session expired','authentication_failed')
                assert run()=='worker.auth_failed' and alert()['priority']=='urgent'
                # A quoted failure is not one.
                output=message('x','authentication_failed')[:1]+[dict(type='assistant',message={}),dict(type='result',is_error=True,result='y')]
                assert run()=='worker.provider_error'
                code,output=0,[dict(type='result',is_error=False,result='{}')]
                run()
                assert not alert()
                # codex exec prints no event when it is signed out. The status check before the run reports it.
                command=worker_preflight.codex_standalone('codex',sys.executable,'server.py',str(VAULT.root),'gpt-6.2-sol','high')
                signed_out=subprocess.CompletedProcess([],1,'','Not logged in')
                with patch.object(worker_usage,'codex_limits',return_value={'signal':False,'exhausted':True}), \\
                        patch.object(worker_preflight,'cli_query',return_value=signed_out):
                    day=growth_daily.daily(VAULT,[command],invocation='manual')
                    assert day['state']=='unavailable' and alert(),day
                subscribed=['claude','-p','--settings',json.dumps({'forceLoginMethod':'claudeai'})]
                with patch.object(worker_preflight,'preflight',side_effect=worker_preflight.ForkIssue('login','sign in')):
                    res=growth.run(VAULT,subscribed,queues=['candidates'],capture=False)
                    assert res['state']=='unavailable' and res['sign_in'],res
                with patch.object(worker_preflight,'preflight',side_effect=worker_preflight.ForkIssue('unknown','no answer')):
                    res=growth.run(VAULT,subscribed,queues=['candidates'],capture=False)
                    assert res['state']=='unavailable' and 'sign_in' not in res,res
        """)

    def test_operations_weekly_window_outlives_outputs(self):
        self.check_case("""
            from osk import growth_ops, worker_usage
            window={'utilization':0.6,'resetsAt':time.time()+3600}
            p=core.ledger_append(growth_ledger.ledger_path(VAULT),{'kind':'plan'})
            directory=VAULT.root/'.osk/growth/runs'/p['rid']
            for name,usage in [('',.2), ('retry',.4), ('followup',.6)]:
                lines(directory/name/'stdout.txt', [dict(type='rate_limit_event',
                    rate_limit_info={'unifiedWindows':{'seven_day':dict(window,utilization=usage)}})])
            run=dict(kind='run',provider='claude',manifest=p['rid'],state='complete',ok=True,
                     returncode=0,output=str(directory),retry={'output':str(directory/'retry')},
                     followup={'output':str(directory/'followup')})
            with core.mutation_lock(VAULT): growth._save_run(VAULT,p,run)
            rows=growth_ledger.ledger_records(VAULT)
            assert rows[-1]['seven_day']==window and 'output' not in rows[-1] and 'retry' not in rows[-1]
            assert run['output'] and run['rid']==rows[-1]['rid']
            assert growth_ops.prune(VAULT, rows, datetime.now(timezone.utc)+timedelta(days=2))==1
            assert not directory.exists() and worker_usage.claude_week(VAULT,rows)==.6
            previous=dict(run,manifest='legacy')
            assert worker_usage.recent_outputs([previous]+[rows[-1]]*19)==['legacy']
            assert worker_usage.recent_outputs([previous]+[rows[-1]]*20)==[]
        """)

    def test_secondary_only_runs_its_own_conversation_batches(self):
        self.check_case("""
            from osk import hub_activity, review_runner
            from osk.vault import Vault
            import shutil
            hub_activity.install(VAULT,first=True)
            b=Vault.open(VAULT.root/'peer')
            shutil.copytree(VAULT.root/VAULT.scope,b.root/b.scope)
            # An existing scheduled checkout can receive the update without reinstalling.
            who=review_runner.status(b)
            assert who['role']=='secondary' and not who['runner_id']
            def run(v,cmd,**kw):
                assert kw['queues']==('scope_jobs',)
                return {'kind':'run','manifest':'m','state':'complete','ok':True,'returncode':0,'selected':1,
                        'progress':{'made':['s'],'none':[]}}
            with resolved, patch.object(growth,'run',side_effect=run) as worker, patch.object(
                    worker_usage,'codex_limits',return_value={'signal':True,'exhausted':False,'weekly':2}):
                day=growth_daily.daily(b,[['C:/x/codex.exe','exec']])
            assert worker.call_count==3 and day['done']=={'scope':3,'light':0,'recheck':0},day
            assert day['runner']==review_runner.status(b) and day['state']=='daily_limit',day
            assert day['runner']['runner_id'] and day['runner']['owner_id']==who['owner_id']
        """)

    def test_local_run_never_selects_or_reports_shared_work(self):
        self.check_case("""
            from osk import hub_activity
            from osk.vault import Vault
            import shutil
            hub_activity.install(VAULT,first=True)
            b=Vault.open(VAULT.root/'peer')
            shutil.copytree(VAULT.root/VAULT.scope,b.root/b.scope)
            hub_activity.install(b,first=False)
            command=[sys.executable,'-c','pass']
            with patch.object(hub_activity, 'meta_input') as meta:
                result=growth.run(b,command,queues=['organization_jobs'],daily={'kind':'light'},capture=False)
                assert result['state']=='skipped' and result['runner']['role']=='secondary',result
                meta.assert_not_called()
            # A direct run does not get the scheduler's daily metadata.
            job=dict(key='chat',harness='claude',conversation_id='example',pending_refs=[])
            class Planned(Exception): pass
            def inspect(plan):
                assert plan['scope_jobs'] and not any(plan[q] for q in growth_ledger.QUEUES if q!='scope_jobs')
                row=dict(plan,kind='plan',rid='job',at=datetime.now(timezone.utc).isoformat())
                assert not growth_ledger.daily_status(b,rows=[row])['ran'],row['work_context']
                raise Planned
            with patch.object(integration,'catchup',return_value=dict(ok=True,jobs=[job])), \\
                 patch.object(growth,'_ledger_plan',side_effect=inspect):
                try: growth.run(b,command,capture=False)
                except Planned: pass
                else: raise AssertionError('no local review')
        """)

    def test_shared_ledger_separates_device_budgets_but_retains_meta_exclusion(self):
        self.check_case("""
            rows=[]
            now=datetime.now(timezone.utc)
            day=now.date().isoformat()
            for n,(actor,k,duration) in enumerate([('A','light',91),('B','scope',240),('A','scope',52)]):
                start=now-timedelta(minutes=(3-n)*10)
                rows.extend([dict(kind='plan',rid=str(n),work_context='meta' if k=='light' else ('local' if actor=='B' else 'daily'),
                                  daily=dict(runner_id=actor,kind=k,day=day),at=start.isoformat()),
                             dict(kind='run',manifest=str(n),at=(start+timedelta(seconds=duration)).isoformat(),
                                  state='complete',ok=True,selected=1,review_role='meta' if k=='light' else 'scope',
                                  progress={'made':['meta'] if k=='light' else [],'none':[] if k=='light' else [actor]})])
            skip,done,spent=growth_daily._spent_today(rows,day,'A')
            assert spent==143 and skip=={'meta','A'} and done['scope']==1
            skip,done,spent=growth_daily._spent_today(rows,day,'B')
            assert spent==240 and skip=={'meta','B'} and done['light']==0
            assert not growth_ledger.daily_status(VAULT,rows=rows[:4])['ran']
            assert not growth_ledger.daily_status(VAULT,rows=rows)['active']
        """)

    def test_login_coalesces_missed_days_and_a_run_spanning_the_next_slot(self):
        self.check_case("""
            path = VAULT.root / growth_daily.DAYS
            slot = datetime(2026, 12, 8, 9, tzinfo=timezone(timedelta(hours=9)))
            def due(at):
                return growth_daily.daily(VAULT, [['worker']], since=at)['state']
            def row(when, **extra):
                return {'day': when.date().isoformat(), 'at': when.astimezone(timezone.utc).isoformat(), **extra}
            def run(*args, **kw):
                # The login worker still owns the lock when the next calendar event arrives.
                assert due(slot.timestamp()) == 'busy'
                lines(path, [row(slot, day='2026-12-07', state='empty')])
                return {'ok': True, 'state': 'empty'}
            with patch.object(growth_daily, '_run_day', side_effect=run) as worker:
                assert due(slot.timestamp()) == 'empty'  # no file, first eligible day
                assert due(slot.timestamp()) == 'not_due'  # finished at the exact minute
                assert worker.call_count == 1
                lines(path, [row(slot - timedelta(days=5)), row(slot + timedelta(minutes=1), backlog=True)])
                assert due(slot.timestamp()) == 'empty'
                assert worker.call_count == 2
                with path.open('a', encoding='utf-8') as f:
                    f.write('{')
                assert due(slot.timestamp()) == 'not_due'
                assert due((slot - timedelta(days=1)).timestamp()) == 'not_due'
                assert worker.call_count == 2
        """)

    def test_manual_and_login_run_cannot_spend_the_same_daily_budget(self):
        self.check_case("""
            commands = [['worker']]
            def manual():
                return growth_daily.daily(VAULT, commands, invocation='manual')['state']
            def login():
                return growth_daily.daily(VAULT, commands, since=0)['state']
            def inside(*args, **kw):
                assert manual() == login() == 'busy'
                return {'ok': True, 'state': 'empty'}
            with patch.object(growth_daily, '_run_day', side_effect=inside) as worker:
                assert login() == 'empty'
                assert manual() == 'empty'
                assert worker.call_count == 2
            assert not (VAULT.root / growth_daily.DAYS).exists()
            # A completed scheduled run suppresses a second login, not a manual request.
            lines(VAULT.root / growth_daily.DAYS, [{'at': datetime.now(timezone.utc).isoformat()}])
            with patch.object(growth_daily, '_run_day', return_value={'state': 'empty'}) as worker:
                assert login() == 'not_due' and manual() == 'empty'
                assert worker.call_count == 1
        """)

    def test_due_cli_skips_without_touching_capture_or_the_day_log(self):
        self.check_case("""
            path = lines(VAULT.root / growth_daily.DAYS, [{'at': datetime.now(timezone.utc).isoformat()}])
            before = path.read_bytes()
            command = lines(VAULT.root / 'command.json', [['no-such-worker']])
            def invoke(*flags):
                return subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run',
                                       '--command-file', str(command), *flags], capture_output=True,
                                      text=True, encoding='utf-8', timeout=60)
            args = ('--daily', '--due', '00:00')
            p = invoke(*args)
            assert p.returncode == 0 and json.loads(p.stdout) == {'ok': True, 'state': 'not_due'}, p
            for flags in (args[1:], (*args, '--backlog'), (*args, '--check'), (*args[:2], '24:00')):
                p = invoke(*flags)
                assert p.returncode == 1 and '--due' in p.stdout, p
            assert path.read_bytes() == before
        """)

    def test_codex_limit_read_counts_credits_and_treats_silence_as_exhausted(self):
        self.check_case("""
            # The app-server's JSON-RPC: initialize, then account/rateLimits/read; no model call.
            codex = shell('codex', chr(10).join([
                "import json, os, sys",
                "assert sys.argv[1:] == ['app-server'], sys.argv",
                "answer = os.environ['OSK_TEST_LIMITS']",
                "for line in sys.stdin:",
                "    m = json.loads(line)",
                "    if m.get('id') == 0: print(json.dumps({'id': 0, 'result': {}}), flush=True)",
                "    if m.get('id') == 1:",
                "        assert m['method'] == 'account/rateLimits/read', m",
                "        if answer == 'silent': sys.exit(0)",
                "        print(json.dumps({'id': 1, **json.loads(answer)}), flush=True)"]))
            def read(answer):
                os.environ['OSK_TEST_LIMITS'] = json.dumps(answer) if answer != 'silent' else answer
                return worker_usage.codex_limits(VAULT, codex)
            week = {'usedPercent': 100, 'windowDurationMins': 10080, 'resetsAt': 1}
            hour = {'usedPercent': 3, 'windowDurationMins': 300, 'resetsAt': 1}
            snap = lambda **k: {'primary': hour, 'secondary': week, 'rateLimitReachedType': None,
                                'spendControlReached': False, **k}
            # A full weekly window still runs on credits: exhaustion means the credits are gone too.
            got = read({'result': {'ordinaryUsageAllowed': False, 'rateLimits': snap(
                credits={'hasCredits': True, 'unlimited': False, 'balance': '11594.3'})}})
            assert got['signal'] and not got['exhausted'] and got['weekly'] == 100 and got['five_hour'] == 3, got
            assert got['credits'] == '11594.3', got
            got = read({'result': {'ordinaryUsageAllowed': True, 'rateLimits': snap(credits=None)}})
            assert not got['exhausted'], got
            for depleted in ({'ordinaryUsageAllowed': False, 'rateLimits': snap(
                                 credits={'hasCredits': False, 'unlimited': False})},
                             {'ordinaryUsageAllowed': True, 'rateLimits': snap(
                                 rateLimitReachedType='workspace_member_credits_depleted')},
                             {'ordinaryUsageAllowed': True, 'rateLimits': snap(spendControlReached=True)},
                             {'ordinaryUsageAllowed': None, 'rateLimits': snap(credits=None)}):
                got = read({'result': depleted})
                assert got['signal'] and got['exhausted'], (depleted, got)
            # No answer is no signal, handled as exhausted.
            for answer in ('silent', {'error': {'code': -32600, 'message': 'not logged in'}}):
                started = time.monotonic()
                got = read(answer)
                assert not got['signal'] and got['exhausted'], got
                assert time.monotonic() - started < 25, 'an exited app-server must not wait out the timeout'
            got = worker_usage.codex_limits(VAULT, str(VAULT.root / 'no-such-codex.exe'))
            assert not got['signal'] and got['exhausted'], got
            # The day asks the binary the runner will start. After a Desktop update the command file's
            # path is gone and the runner follows to the new one; the limit read must not stay behind.
            from osk import native_cli
            os.environ['OSK_TEST_LIMITS'] = json.dumps({'result': {'ordinaryUsageAllowed': True,
                                                                   'rateLimits': snap(credits=None, secondary={**week, 'usedPercent': 40})}})
            old = str(VAULT.root / 'Codex' / 'bin' / 'old' / 'codex.exe')
            with patch.object(native_cli, 'resolve', side_effect=lambda p: codex if p == old else p):
                who, limits, skipped = growth_daily._choose(VAULT, {'codex': [old, 'exec']}, {})
            assert who == 'codex' and limits['signal'] and not limits['exhausted'] and not skipped, (who, limits, skipped)
            # #306 D3: at 0.9 of the week Codex rests, credits or not — what is left is its user's.
            os.environ['OSK_TEST_LIMITS'] = json.dumps({'result': {'ordinaryUsageAllowed': False, 'rateLimits': snap(
                credits={'hasCredits': True, 'unlimited': False, 'balance': '11594.3'})}})
            with patch.object(native_cli, 'resolve', side_effect=lambda p: codex if p == old else p):
                who, limits, skipped = growth_daily._choose(VAULT, {'codex': [old, 'exec']}, {})
            assert who is None and skipped == {'codex': 'rest'} and limits['weekly'] == 100, (who, skipped)
        """)

    def test_daily_distinguishes_codex_sign_in_from_an_unreadable_limit(self):
        self.check_case("""
            from osk import worker_preflight
            command = worker_preflight.codex_standalone('codex', sys.executable, 'server.py',
                                                       str(VAULT.root), 'gpt-6.2-sol', 'high')
            missing = {'signal': False, 'exhausted': True}
            def status(message, code=1):
                return subprocess.CompletedProcess([], code, '', message)
            with resolved, patch.object(worker_usage, 'codex_limits', return_value=missing), \\
                    patch.object(worker_preflight, 'cli_query') as query, patch.object(growth, 'run') as run:
                for reply in (status('Not logged in'), status('Logged in using an API key - private', 0)):
                    query.return_value = reply
                    day = growth_daily.daily(VAULT, [command])
                    assert day['state'] == 'unavailable' and not day['ok'], day
                    assert day['skipped'] == {'codex': 'subscription_required'}, day
                    assert 'ChatGPT' in day['errors'][0]['error'] and 'private' not in str(day)
                    assert query.call_args.args[1] == ['login', 'status']
                    who, _, skipped = growth_daily._choose(VAULT, {'codex': command, 'claude': ['claude']}, {})
                    assert who == 'claude' and skipped == day['skipped']
                for reply in (status('Logged in using ChatGPT', 0), status('unknown'), OSError('offline')):
                    query.side_effect = [reply]
                    day = growth_daily.daily(VAULT, [command])
                    assert day['ok'] and day['state'] == 'limited' and day['skipped'] == {'codex': 'no_signal'}, day
                query.reset_mock()
                day = growth_daily.daily(VAULT, [['codex', 'exec', '-']])
                assert day['ok'] and day['skipped'] == {'codex': 'no_signal'}
                query.assert_not_called()
                run.assert_not_called()
        """)

    def test_usage_counts_tokens_without_cache_reads_and_flags_misses(self):
        self.check_case("""
            claude, codex = ['/x/claude.exe', '-p'], ['/x/codex.exe', 'exec']
            # Claude stream-json writes each part of a message with its usage; totals are result.usage.
            # result.modelUsage inherits a resumed conversation's totals and is never read.
            first = {'input_tokens': 10, 'cache_creation_input_tokens': 30000, 'cache_read_input_tokens': 0}
            out = lines(VAULT.root / 'claude.txt', [
                {'type': 'assistant', 'message': {'id': 'a1', 'usage': {**first, 'output_tokens': 5}}},
                {'type': 'assistant', 'message': {'id': 'a1', 'usage': {**first, 'output_tokens': 20}}},
                {'type': 'assistant', 'message': {'id': 'a2', 'usage': {'input_tokens': 5, 'cache_creation_input_tokens': 100,
                                                                        'cache_read_input_tokens': 30000, 'output_tokens': 50}}},
                {'type': 'assistant', 'message': {'id': 'a3', 'usage': {'input_tokens': 2000, 'cache_creation_input_tokens': 5000,
                                                                        'cache_read_input_tokens': 20000, 'output_tokens': 10}}},
                {'type': 'result', 'is_error': False, 'usage': {'input_tokens': 2015, 'cache_creation_input_tokens': 35100,
                                                                'cache_read_input_tokens': 50000, 'output_tokens': 80},
                 'modelUsage': {'claude-opus-5-5': {'inputTokens': 9999999, 'cacheReadInputTokens': 99999999}}}])
            got = worker_usage.usage(out, claude, cold_first=True)
            assert got == {'measured': True, 'tokens': 2015 + 35100 + 80, 'cache_read': 50000, 'requests': 3,
                           'misses': [[2, 0.741]], 'cold_start': {'tokens': 30030, 'hit': 0.0}}, got
            # A conversation review's first request must reuse the parent's cache: it is judged.
            got = worker_usage.usage(out, claude, cold_first=False)
            assert got['misses'] == [[0, 0.0], [2, 0.741]] and 'cold_start' not in got, got
            # Codex: the worker's own rollout, by the thread id its exec output names. A fork's rollout
            # carries the parent's rows; only rows from its own session_meta on count.
            tid = '01a14c65-fdfc-7ab3-b80d-f51373bf1720'
            out = lines(VAULT.root / 'codex.txt', [{'type': 'thread.started', 'thread_id': tid}, {'type': 'turn.started'},
                                                  {'type': 'turn.completed', 'usage': {'input_tokens': 10**7}}])
            count = lambda at, i, c, o: {'timestamp': at, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'last_token_usage': {'input_tokens': i, 'cached_input_tokens': c, 'output_tokens': o}}}}
            lines(Path(os.environ['CODEX_HOME']) / 'sessions/2026/10/18' / ('rollout-2026-10-18T09-25-15-' + tid + '.jsonl'), [
                {'timestamp': '2026-10-18T00:25:21Z', 'type': 'session_meta', 'payload': {'id': tid}},
                count('2026-10-17T00:00:00Z', 900000, 0, 900),      # the parent's, copied
                count('2026-10-18T00:25:37Z', 31107, 6912, 532),    # cold start
                count('2026-10-18T00:26:00Z', 101409, 97536, 2679),
                count('2026-10-18T00:27:00Z', 50000, 40000, 10)])
            got = worker_usage.usage(out, codex, cold_first=True)
            tokens = (31107 - 6912 + 532) + (101409 - 97536 + 2679) + (50000 - 40000 + 10)
            assert got == {'measured': True, 'tokens': tokens, 'cache_read': 6912 + 97536 + 40000, 'requests': 3,
                           'misses': [[2, 0.8]], 'cold_start': {'tokens': 31107 - 6912 + 532, 'hit': 0.222}}, got
            assert not worker_usage.usage(out, ['/x/worker.exe'], cold_first=True)['measured']
            assert not worker_usage.usage(VAULT.root / 'missing.txt', claude, cold_first=True)['measured']
        """)

    def test_limit_rejections_and_busy_wait_instead_of_failing(self):
        self.check_case("""
            node('A')
            # Claude's organization turned overage off: at 100% the CLI is rejected and says so.
            event = lambda status: {'type': 'rate_limit_event', 'rate_limit_info': {'status': status}}
            rejected = lines(VAULT.root / 'rejected.txt', [event('rejected'), {'type': 'result', 'is_error': True,
                                                                                 'result': "You've hit your limit"}])
            allowed = lines(VAULT.root / 'allowed.txt', [event('allowed_warning')])
            assert worker_usage.limited(VAULT, rejected, ['claude.exe']) and not worker_usage.limited(VAULT, allowed, ['claude.exe'])
            with patch.object(worker_usage, 'codex_limits', return_value={'signal': True, 'exhausted': True}):
                assert worker_usage.limited(VAULT, allowed, ['codex.exe'])
            with patch.object(worker_usage, 'codex_limits', return_value={'signal': True, 'exhausted': False}):
                assert not worker_usage.limited(VAULT, allowed, ['codex.exe'])
            # An unanswered query after a failed worker is no rejection: the failure stays a failure.
            with patch.object(worker_usage, 'codex_limits', return_value={'signal': False, 'exhausted': True}):
                assert not worker_usage.limited(VAULT, allowed, ['codex.exe'])
            # A worker rejected by its limit leaves a waiting run, not a failed one, and the CLI exits 0.
            cli = shell('claude', chr(10).join([
                'import json, sys', 'sys.stdin.read()',
                "print(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected'}}))",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': True, 'result': 'limit'}))",
                'sys.exit(1)']))
            command = VAULT.root / 'claude-command.json'
            command.write_text(json.dumps([cli]), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run', '--command-file',
                                   str(command), '--limit', '1'], capture_output=True, text=True, encoding='utf-8',
                                  timeout=120)
            result = json.loads(proc.stdout)
            assert result['state'] == 'limited' and result['provider'] == 'claude', result
            assert proc.returncode == 0 and not growth_ledger.run_failed(result), (proc.returncode, result)
            assert growth_ledger.run_failed({**result, 'state': 'incomplete'})
            assert not growth_ledger.run_failed({'ok': False, 'state': 'busy'})
            assert not growth_ledger.run_failed({'ok': False, 'state': 'limited'})
            assert growth_ledger.run_failed({'ok': False, 'state': 'unavailable'})
        """)

    def test_weekly_limit_follows_inflow_and_change_rules(self):
        self.check_case("""
            now = datetime(2026, 10, 19, 9, 0, tzinfo=timezone.utc)
            def measured(new_jobs, old_jobs, codex=0, claude=0):
                return {'work': {'codex': codex, 'claude': claude},
                        'inflow': {'new_rounds': 0, 'new_jobs': new_jobs, 'old_rounds': 0, 'old_jobs': old_jobs, 'unread': 0}}
            def adjust(rows, m, providers=('codex', 'claude')):
                with patch.object(growth_daily, '_measure', return_value=m):
                    return growth_daily.adjust(VAULT, rows, list(providers), now)
            # N = new jobs + ⌈old jobs ÷ 4⌉, S = ⌈N ÷ 7⌉, L = max(6, S + 3); before any adjustment L was 3.
            got = adjust([], measured(70, 20, codex=66_310_000, claude=145_000_000))
            assert (got['N'], got['S'], got['target'], got['previous'], got['limit']) == (75, 11, 14, 3, 14), got
            assert got['work'] == {'codex': 66_310_000, 'claude': 145_000_000} and 'providers' not in got, got
            # #306 D3: no provider budget cuts S — a week with no work still follows the inflow (it was 6).
            assert adjust([], measured(70, 0))['limit'] == 13
            # Larger is immediate; smaller halves at most; a difference under 3 keeps the current L.
            prior = lambda limit: [{'kind': 'plan', 'rid': 'p', 'daily': {'adjustment': {'limit': limit}}}]
            assert adjust(prior(20), measured(0, 0))['limit'] == 10
            assert adjust(prior(7), measured(0, 0))['limit'] == 7
            assert adjust(prior(6), measured(30, 0))['limit'] == 6      # target 8
            assert adjust(prior(6), measured(70, 0))['limit'] == 13
            assert list(adjust([], measured(1, 0), providers=['claude'])['work']) == ['claude']
            # The Scope batch unit (for the backlog estimate) is the mean of measured daily Scope batches.
            rows = [{'kind': 'plan', 'rid': 's1', 'daily': {'kind': 'scope'}},
                    {'kind': 'run', 'manifest': 's1', 'usage': {'measured': True, 'tokens': 100_000}},
                    {'kind': 'plan', 'rid': 's2', 'daily': {'kind': 'scope'}},
                    {'kind': 'run', 'manifest': 's2', 'usage': {'measured': True, 'tokens': 140_000}},
                    {'kind': 'plan', 'rid': 'l1', 'daily': {'kind': 'light'}},
                    {'kind': 'run', 'manifest': 'l1', 'usage': {'measured': True, 'tokens': 50_000}},
                    {'kind': 'plan', 'rid': 'fork', 'work_context': 'stop:W1'},
                    {'kind': 'run', 'manifest': 'fork', 'usage': {'measured': True, 'tokens': 9_999_999}}]
            assert growth_daily._scope_unit(rows) == (120_000, 2)
            assert growth_daily._scope_unit([]) == (growth_daily.SCOPE_UNIT_COST, 0)
        """)

    def test_claude_week_checks_followup_then_retry_before_the_initial_output(self):
        self.check_case("""
            def event(used, reset):
                return {'type':'rate_limit_event', 'rate_limit_info':{'unifiedWindows':{
                    'seven_day':{'utilization':used, 'resetsAt':reset}}}}
            row = {'kind':'run', 'provider':'claude', 'output':'job', 'retry':{'output':'job/retry'},
                   'followup':{'output':'job/followup'}}
            core.ledger_append(growth_ledger.ledger_path(VAULT), row)
            future = time.time() + 3600
            lines(VAULT.root / 'job/stdout.txt', [event(.89, future)])
            lines(VAULT.root / 'job/retry/stdout.txt', [event(.90, future)])
            def pause():
                return worker_usage.pause_reason(VAULT, 'claude', ['claude'], extra=True)[0]
            assert pause() == 'rest'
            followup = VAULT.root / 'job/followup/stdout.txt'
            lines(followup, [event(.91, future), event(.12, future)])
            assert pause() is None
            lines(followup, [event(.91, time.time()-1)])
            assert pause() == 'no_signal'
            # A private selection retains only the numeric window. It still counts toward rest.
            lines(followup, [event(.92, future) | {'private':'not for the ledger'}])
            window = worker_usage.weekly_window(followup)
            assert window == {'utilization':.92,'resetsAt':future}
            followup.unlink()
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'run','provider':'claude','seven_day':window})
            assert pause() == 'rest'
        """)

    def test_a_provider_rests_at_nine_tenths_and_the_backlog_runs_scope_only(self):
        self.check_case("""
            # #306 D3: provider budgets are gone; a provider whose week reaches 0.9 rests and leaves the
            # rest to its user. Claude reports its week in each rate-limit event of a run.
            future, past = int(time.time()) + 3600, int(time.time()) - 3600
            def claude_run(rid, utilization, resets):
                lines(VAULT.root / '.osk/growth/runs' / rid / 'stdout.txt', [
                    {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed', 'unifiedWindows': {
                        'five_hour': {'utilization': 0.1, 'resetsAt': future}}}},
                    {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed_warning', 'unifiedWindows': {
                        'seven_day': {'utilization': utilization, 'resetsAt': resets}}}}])
                core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': rid, 'provider': 'claude',
                                                   'output': '.osk/growth/runs/' + rid})
            assert growth_daily.claude_week(VAULT, growth_ledger.ledger_records(VAULT)) is None
            claude_run('r1', 0.95, future)
            assert growth_daily.claude_week(VAULT, growth_ledger.ledger_records(VAULT)) == 0.95
            claude_run('r2', 0.95, past)
            assert growth_daily.claude_week(VAULT, growth_ledger.ledger_records(VAULT)) is None, 'the window has reset since'
            claude_run('r3', 0.92, future)
            commands = {'codex': ['C:/x/codex.exe', 'exec'], 'claude': ['C:/x/claude.exe', '-p']}
            week = lambda used: patch.object(worker_usage, 'codex_limits',
                                             return_value={'signal': True, 'exhausted': False, 'weekly': used})
            with resolved, week(91):
                who, _, skipped = growth_daily._choose(VAULT, commands, {})
            assert who is None and skipped == {'codex': 'rest', 'claude': 'rest'}, skipped
            with resolved, week(40):
                assert growth_daily._choose(VAULT, commands, {})[0] == 'codex'
            claude_run('r4', 0.5, future)
            with resolved, week(91):
                assert growth_daily._choose(VAULT, commands, {})[:3:2] == ('claude', {'codex': 'rest'})
            # With every provider resting the day waits: not a failure.
            claude_run('r5', 0.9, future)
            with resolved, week(95), patch.object(growth, 'run', side_effect=AssertionError('ran')), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [commands['codex'], commands['claude']])
            assert day['state'] == 'rest' and day['ok'] and not day['batches'], day
            # The backlog runs Scope batches only, past the daily limit and the wall clock, until nothing is left.
            calls = []
            def fake(vault, command, **args):
                calls.append(args)
                if len(calls) > 8:
                    return {'ok': True, 'state': 'skipped', 'selected': 0}
                return {'kind': 'run', 'manifest': 'm' + str(len(calls)), 'state': 'complete', 'returncode': 0,
                        'selected': 2, 'provider': None, 'progress': {'made': ['k' + str(len(calls))], 'none': []},
                        'usage': {'measured': False}}
            with patch.object(growth, 'run', side_effect=fake), patch.object(growth_daily, 'DAY_SECONDS', 0), \\
                    patch.object(growth_daily, 'adjust', side_effect=AssertionError('the backlog measures no week')):
                day = growth_daily.daily(VAULT, [['worker']], backlog=True)
            assert day['state'] == 'empty' and day['backlog'] and len(day['batches']) == 8, day
            assert {c['queues'] for c in calls} == {('scope_jobs',)} and all(c['daily']['backlog'] for c in calls)
            assert all(c['scope_bundle'] == 9 for c in calls)
            # #312 review: the backlog's batches do not spend the scheduled day's L or wall clock — the
            # light queues still get their turn that day. Its no-progress jobs stay out, though.
            day_of = datetime.now(timezone.utc).astimezone().date().isoformat()
            begun = datetime.now(timezone.utc).astimezone() - timedelta(hours=3)
            for n in range(10):
                plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'at': begun.isoformat(timespec='seconds'),
                                                          'work_context': 'daily', 'daily': {
                                                              'day': day_of, 'kind': 'scope', 'backlog': True}})
                core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': plan['rid'], 'state': 'incomplete',
                                                   'at': (begun + timedelta(minutes=15)).isoformat(timespec='seconds'),
                                                   'selected': 1, 'progress': {'made': [], 'none': ['stuck' + str(n)]}})
            calls.clear()
            def light_only(vault, command, **args):
                calls.append(args)
                if args['queues'] == ('scope_jobs',) or len(calls) > 3:
                    return {'ok': True, 'state': 'skipped', 'selected': 0}
                return {'kind': 'run', 'manifest': 'l' + str(len(calls)), 'state': 'complete', 'returncode': 0,
                        'selected': 3, 'provider': None, 'progress': {'made': ['x'], 'none': []}, 'usage': {'measured': False}}
            with patch.object(growth, 'run', side_effect=no_rechecks(light_only)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert any(c['queues'] == growth_daily.LIGHT for c in calls) and day['done'] == {'scope': 0, 'light': 6, 'recheck': 0}, (calls, day)
            assert day['day_seconds'] < 60 * 60 and 'stuck3' in calls[0]['exclude'], (day, calls[0]['exclude'])
            # The CLI keeps --backlog to the daily run.
            command = VAULT.root / 'command.json'
            command.write_text(json.dumps(['worker']), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run', '--backlog',
                                   '--command-file', str(command)], capture_output=True, text=True, encoding='utf-8',
                                  timeout=60)
            assert proc.returncode == 1 and '--daily' in proc.stdout, proc.stdout
        """)

    def test_measure_reads_work_and_splits_pending_rounds_by_week(self):
        self.check_case("""
            from osk import growth_status
            now = time.time()
            iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')
            since = now - 7 * 86400
            # Claude: the asked rounds' times come from their user rows; each message counts once.
            claude = lines(VAULT.root / 'claude.jsonl', [
                {'type': 'user', 'uuid': 'u-old', 'timestamp': iso(now - 9 * 86400)},
                {'type': 'user', 'uuid': 'u-new', 'timestamp': iso(now - 86400)},
                {'type': 'assistant', 'uuid': 'r1', 'timestamp': iso(now - 9 * 86400),
                 'message': {'id': 'old', 'usage': {'input_tokens': 10**6, 'output_tokens': 1}}},
                {'type': 'assistant', 'uuid': 'r2', 'timestamp': iso(now - 3600), 'message': {'id': 'm', 'usage': {
                    'input_tokens': 4, 'cache_creation_input_tokens': 10, 'cache_read_input_tokens': 900, 'output_tokens': 1}}},
                {'type': 'assistant', 'uuid': 'r3', 'timestamp': iso(now - 3600), 'message': {'id': 'm', 'usage': {
                    'input_tokens': 4, 'cache_creation_input_tokens': 10, 'cache_read_input_tokens': 900, 'output_tokens': 6}}}])
            # Codex: a turn id is a UUIDv7 and carries its own time.
            def turn(t):
                h = format(int(t * 1000), '012x')
                return h[:8] + '-' + h[8:] + '-7000-8000-000000000000'
            codex = lines(VAULT.root / 'codex.jsonl', [
                {'timestamp': iso(now - 9 * 86400), 'type': 'session_meta', 'payload': {'id': 'x'}},
                {'timestamp': iso(now - 60), 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                    'last_token_usage': {'input_tokens': 100, 'cached_input_tokens': 60, 'output_tokens': 5}}}},
                {'timestamp': iso(now - 8 * 86400), 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                    'last_token_usage': {'input_tokens': 10**6, 'cached_input_tokens': 0, 'output_tokens': 0}}}}])
            def state(harness, sid, path, ids, native=True):
                rounds = [{'id': i, 'ref': ('native:' if native else '00_Scope/W1/_raw/x.txt#') + str(n)}
                          for n, i in enumerate(ids)]
                return {'harness': harness, 'conversation_id': sid, 'transcript_path': str(path), 'rounds': rounds,
                        'reviewed_count': 0}
            states = [state('claude', 'c', claude, ['u-old:a', 'u-new:a']),
                      state('codex', 'x', codex, [turn(now - 3600)] + [turn(now - 9 * 86400)] * 10),
                      # no original: its native rounds cannot be reviewed; stored rounds still can
                      state('claude', 'gone', VAULT.root / 'gone.jsonl', ['g1:a', 'g2:a']),
                      state('claude', 'stored', VAULT.root / 'gone.jsonl', ['s1:a'], native=False)]
            locate = lambda vault, h, sid, saved=None: saved if Path(saved).exists() else None
            with patch.object(growth_status, 'conversation_states', return_value=states), \\
                    patch.object(conversation_capture, 'locate_transcript', side_effect=locate):
                got = growth_daily._measure(VAULT, since)
            assert got['work'] == {'claude': 4 + 10 + 6, 'codex': 100 - 60 + 5}, got
            assert got['inflow'] == {'new_rounds': 2, 'new_jobs': 2, 'old_rounds': 12, 'old_jobs': 4, 'unread': 0}, got
        """)

    def test_measure_dates_waiting_rounds_of_harnesses_without_a_budget(self):
        self.check_case("""
            from osk import growth_status
            now = time.time()
            iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')
            at = {'old': now - 9 * 86400, 'new': now - 86400}
            antigravity = lines(VAULT.root / 'antigravity.jsonl', [
                {'type': 'USER_INPUT', 'step_index': n, 'created_at': iso(t), 'content': 'ask'}
                for n, t in enumerate(at.values())])
            kiro = lines(VAULT.root / 'kiro.jsonl', [
                {'timestamp': iso(t), 'payload': {'type': 'turn_start', 'executionId': name}} for name, t in at.items()])
            state = lambda harness, path, ids: {
                'harness': harness, 'conversation_id': 'c', 'transcript_path': str(path), 'reviewed_count': 0,
                'rounds': [{'id': i, 'ref': 'native:' + i} for i in ids]}
            for harness, path, ids in (('antigravity', antigravity, ['0', '1']), ('kiro', kiro, ['old', 'new'])):
                with patch.object(growth_status, 'conversation_states', return_value=[state(harness, path, ids)]), \\
                        patch.object(conversation_capture, 'locate_transcript', return_value=str(path)):
                    got = growth_daily._measure(VAULT, now - 7 * 86400)
                assert (got['inflow']['new_rounds'], got['inflow']['old_rounds']) == (1, 1), (harness, got)
                assert got['work'] == {'claude': 0, 'codex': 0}, (harness, got)
        """)

    def test_day_runs_scope_first_then_light_and_goes_on_past_a_batch_without_progress(self):
        self.check_case("""
            calls = []
            def fake(vault, command, **args):
                calls.append(args)
                kind = 'scope' if args['queues'] == ('scope_jobs',) else 'light'
                n = len(calls)
                if n > 4:
                    return {'ok': True, 'state': 'skipped', 'selected': 0}
                made, none = {1: (['s1'], []), 2: (['d1', 'd2'], ['o1']), 3: (['s2', 's2-tail'], []), 4: ([], ['s3'])}[n]
                return {'kind': 'run', 'manifest': 'm' + str(n), 'state': 'incomplete', 'returncode': 0,
                        'selected': len(made + none), 'provider': 'codex', 'progress': {'made': made, 'none': none},
                        'usage': {'measured': True, 'tokens': 1000}}
            fixed = {**adjustment(8, codex=10**6), 'N': 1}
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), resolved, \\
                    patch.object(growth_daily, 'adjust', return_value=fixed), \\
                    patch.object(integration, 'capture_known', wraps=integration.capture_known) as capture, \\
                    patch.object(worker_usage, 'codex_limits', return_value={'signal': True, 'exhausted': False, 'weekly': 2}):
                day = growth_daily.daily(VAULT, [['C:/x/codex.exe', 'exec']])
            # #306 D2: a batch without progress (a hold, too) does not end the day — the next batch runs
            # without the jobs that made none, until the queues have nothing left to pick.
            assert day['state'] == 'empty' and day['ok'], day
            assert [c['queues'] for c in calls] == [('scope_jobs',), growth_daily.LIGHT, ('scope_jobs',), ('scope_jobs',),
                                                    ('scope_jobs',), growth_daily.LIGHT], calls
            assert 's3' in calls[4]['exclude'], calls[4]
            # One Scope job a batch, 9 rounds, 900 s; the other queues three at a time, 600 s.
            assert {(c['limit'], c['timeout'], c['scope_rounds']) for c in calls if c['queues'] == ('scope_jobs',)} == {(1, 900, 9)}
            # #306 D5: a Scope batch bundles its scope's small tails up to nine turns and counts once toward L
            # (batch 3 took two conversations).
            assert {c['scope_bundle'] for c in calls if c['queues'] == ('scope_jobs',)} == {9}
            assert {c['scope_bundle'] for c in calls if c['queues'] != ('scope_jobs',)} == {0}
            assert (calls[1]['limit'], calls[1]['timeout']) == (3, 600)
            # Capture runs once, before any batch; a job without progress is not picked again today.
            assert capture.call_count == 1 and [c['capture'] for c in calls] == [False] * 6, calls
            assert day['capture'] == {'ok': True, 'appended': 0, 'failed': 0, 'known_errors': 0}, day
            assert 'o1' not in calls[1]['exclude'] and 'o1' in calls[2]['exclude'], calls
            # Each plan records its batch, the provider and the limit read; the week's evidence goes once.
            assert [c['daily']['batch'] for c in calls[:4]] == [1, 2, 3, 4]
            assert calls[0]['daily']['adjustment'] == fixed and all('adjustment' not in c['daily'] for c in calls[1:])
            assert calls[0]['daily']['limits']['weekly'] == 2 and calls[0]['daily']['provider'] == 'codex'
            assert 'budget_left' not in day and day['done'] == {'scope': 3, 'light': 3, 'recheck': 0}, day
            # The daily limit and the wall-clock budget stop the day; so does running out of work.
            calls.clear()
            done = lambda vault, command, **args: (calls.append(args), {
                'kind': 'run', 'manifest': 'm', 'state': 'complete', 'returncode': 0, 'selected': args['limit'],
                'provider': None, 'progress': {'made': ['k'], 'none': []}, 'usage': {'measured': False}})[1]
            with patch.object(growth, 'run', side_effect=no_rechecks(done)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [['worker']])
            # L = 6: Scope takes L − 3 jobs, one at a time; the light batch keeps its three places.
            assert day['state'] == 'daily_limit' and day['done'] == {'scope': 3, 'light': 3, 'recheck': 0}, day
            assert [(c['limit'], c['queues'] == growth_daily.LIGHT) for c in calls] == [
                (1, False), (3, True), (1, False), (1, False)], calls
            with patch.object(growth, 'run', side_effect=no_rechecks(done)), patch.object(growth_daily, 'DAY_SECONDS', 0), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                assert growth_daily.daily(VAULT, [['worker']])['state'] == 'time_budget'
            skipped = lambda vault, command, **args: {'ok': True, 'state': 'skipped', 'selected': 0}
            with patch.object(growth, 'run', side_effect=skipped), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert day['state'] == 'empty' and day['ok'] and not day['batches'], day
            assert services.GROWTH_MINUTES == growth_daily.DAY_SECONDS // 60 + 30
        """)

    def test_rechecks_take_turns_outside_the_daily_limit_until_none_wait(self):
        self.check_case("""
            # Decision of 2026-12-24: with L = 27 the light queues shared three places a day, so a vault with 68
            # waiting pairs rechecked about one a day. Rechecks no longer count toward L: they alternate with
            # the other batches after Scope's first turn and go on alone until the queue is empty.
            SCOPE, LIGHT, RECHECK = growth_daily.QUEUES['scope'], growth_daily.LIGHT, growth_daily.RECHECK
            assert set(RECHECK) == {'recheck_claim_jobs', 'recheck_jobs'} and not set(RECHECK) & set(LIGHT)
            def day_with(waiting, limit=6, arrive=0):
                calls, left = [], [waiting]
                def fake(vault, command, **args):
                    calls.append((args['queues'], args['limit'], args['timeout']))
                    if args['queues'] == RECHECK:
                        if not left[0]:
                            return {'ok': True, 'state': 'skipped', 'selected': 0}
                        n = min(args['limit'], left[0])
                        left[0] -= n
                    else:
                        n = args['limit']
                        if args['queues'] == SCOPE:
                            left[0] += arrive        # the conversation review corrects nodes others cite
                    return {'kind': 'run', 'manifest': 'm' + str(len(calls)), 'state': 'complete', 'returncode': 0,
                            'selected': n, 'provider': None, 'progress': {'made': ['k'], 'none': []},
                            'usage': {'measured': False}}
                growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
                with patch.object(growth, 'run', side_effect=fake), \\
                        patch.object(growth_daily, 'adjust', return_value=adjustment(limit)):
                    return growth_daily.daily(VAULT, [['worker']]), calls, left[0]
            day, calls, left = day_with(20)
            assert [q for q, _, _ in calls] == [SCOPE, RECHECK, LIGHT, RECHECK, SCOPE, RECHECK, SCOPE, RECHECK, RECHECK,
                                                RECHECK, RECHECK, RECHECK], calls
            assert day['state'] == 'daily_limit' and day['ok'] and not left, (day, left)
            # The others keep all of L, three light places among them.
            assert day['done'] == {'scope': 3, 'light': 3, 'recheck': 20}, day
            assert {(n, t) for q, n, t in calls if q == RECHECK} == {(3, 600)}, calls
            # An empty queue is not asked after every batch, only once more when the others are done — what they
            # changed is rechecked the same day.
            day, calls, left = day_with(0, arrive=2)
            assert [q for q, _, _ in calls] == [SCOPE, RECHECK, LIGHT, RECHECK, SCOPE, SCOPE, RECHECK, RECHECK, RECHECK], calls
            assert not left and day['done'] == {'scope': 3, 'light': 3, 'recheck': 6}, (day, left)
            # #611 review: rechecks have no part in L, so their fault is not hidden behind a spent limit.
            for state, final in (('worker_fault', {}), ('item_fault', {'state': 'incomplete', 'errors': ['Recheck r: x'], 'faults': []})):
                def faulty(vault, command, **args):
                    if args['queues'] != RECHECK:
                        return {'kind': 'run', 'manifest': 'm', 'state': 'complete', 'returncode': 0, 'selected': args['limit'],
                                'provider': None, 'progress': {'made': ['k'], 'none': []}, 'usage': {'measured': False}}
                    failed = args['daily']['batch'] > 6
                    return {'kind': 'run', 'manifest': 'r', 'state': 'incomplete' if failed else 'complete', 'selected': 3,
                            'returncode': 1 if failed and not final else 0, 'provider': None, 'usage': {'measured': False},
                            'final_reviews': final if failed else {},
                            'progress': {'made': [] if failed else ['k'], 'none': ['r'] if failed else []}}
                growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
                with patch.object(growth, 'run', side_effect=faulty), \\
                        patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                    day = growth_daily.daily(VAULT, [['worker']])
                assert day['done']['scope'] + day['done']['light'] == 6 and day['state'] == state and not day['ok'], day
                logged = (VAULT.root / growth_daily.DAYS).read_text(encoding='utf-8').splitlines()[-1]
                assert json.loads(logged)['state'] == state, logged
            # The wall clock still ends the day.
            with patch.object(growth_daily, 'DAY_SECONDS', 0):
                day, calls, left = day_with(20)
            assert day['state'] == 'time_budget' and not calls and left == 20, (day, calls)
        """)

    def test_a_day_rechecks_every_dependent_and_the_whole_chain(self):
        self.check_case("""
            from osk import write
            def mk(title, *bases):
                assert write.create_node(VAULT, title, title, title + ' relies on its bases.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': list(bases)} if bases else None)['ok']
            # Seven nodes cite Root and three more hang below the first of them, one under another.
            mk('Root')
            for n in range(7):
                mk('Leaf' + str(n), 'Root')
            mk('Second', 'Leaf0'); mk('Third', 'Second'); mk('Fourth', 'Third')
            assert write.update_node(VAULT, 'Root', old_text='Root ', new_text='Root changed ')['ok']
            waiting = lambda: sorted(j['node'] for j in growth_plan._recheck_jobs(VAULT, graph.Index(VAULT)))
            assert waiting() == ['Leaf' + str(n) for n in range(7)], waiting()
            # The worker corrects each node it is given and closes that recheck.
            change = ("from osk import write; [write.update_node(VAULT, j['node'], old_text=j['node'] + ' ', "
                      "new_text=j['node'] + ' corrected ', rechecked=[j['target'].strip('[]')]) for j in p['recheck_jobs']]")
            day = growth_daily.daily(VAULT, [[sys.executable, '-c', packet_worker(change)]])
            assert day['ok'] and not waiting(), (day, waiting())
            assert day['done']['recheck'] == 10 and day['done']['scope'] + day['done']['light'] <= day['limit'], day
            bodies = [(VAULT.root / '00_Scope/W1' / (t + '.md')).read_text(encoding='utf-8') for t in ('Second', 'Third', 'Fourth')]
            assert all(' corrected ' in b for b in bodies), bodies
        """)

    def test_day_turns_to_claude_when_codex_is_exhausted_or_rejected(self):
        self.check_case("""
            commands = [['C:/x/codex.exe', 'exec'], ['C:/x/claude.exe', '-p']]
            seen = []
            def fake(vault, command, **args):
                who = worker_usage.provider(command)
                seen.append((who, args['daily']['kind']))
                if len(seen) > 4:
                    return {'ok': True, 'state': 'skipped', 'selected': 0}
                if who == 'codex' and len(seen) == 2:
                    return {'kind': 'run', 'manifest': 'r', 'state': 'limited', 'returncode': 1, 'selected': 1,
                            'provider': who, 'progress': {'made': [], 'none': ['x']}, 'usage': {'measured': False}}
                return {'kind': 'run', 'manifest': 'r', 'state': 'incomplete', 'returncode': 0, 'selected': args['limit'],
                        'provider': who, 'progress': {'made': ['k'] if len(seen) < 4 else [], 'none': []},
                        'usage': {'measured': False}}
            reads = iter([{'signal': True, 'exhausted': True}, {'signal': True, 'exhausted': False},
                          {'signal': True, 'exhausted': False}])
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), resolved, \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(8)), \\
                    patch.object(worker_usage, 'codex_limits', side_effect=lambda vault, exe: next(reads)):
                day = growth_daily.daily(VAULT, commands)
            # Exhausted Codex → Claude; next batch Codex again; Codex rejected mid-run → the same light
            # batch again on Claude, and Codex stays off for the day.
            assert seen[:4] == [('claude', 'scope'), ('codex', 'light'), ('claude', 'light'), ('claude', 'scope')], seen
            assert all(who == 'claude' for who, _ in seen[4:]) and day['state'] == 'empty' and day['ok'], (seen, day)
            # A failed read is no signal: the day runs on Claude; without a Claude worker it waits.
            # Capture costs no model call, so the new turns still reach the vault that day.
            path = lines(VAULT.root / 'native.jsonl', [])
            def turns(n):
                return [row for i in range(n) for row in (
                    {'type': 'user', 'sessionId': 'c1', 'uuid': 'u' + str(i), 'message': {'role': 'user', 'content': 'q' + str(i)}},
                    {'type': 'assistant', 'sessionId': 'c1', 'uuid': 'a' + str(i), 'message': {
                        'role': 'assistant', 'id': 'm' + str(i), 'content': [{'type': 'text', 'text': 'a' + str(i)}],
                        'stop_reason': 'end_turn'}})]
            lines(path, turns(2))
            conversation_capture.capture(VAULT, 'claude', 'c1', str(path), 'c1-project', space='00_Scope/W1')
            rounds = lambda: len(conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'claude', 'c1'), 'claude', 'c1')['rounds'])
            assert rounds() == 2
            lines(path, turns(5))
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), resolved, \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)), \\
                    patch.object(worker_usage, 'codex_limits', return_value={'signal': False, 'exhausted': True}):
                seen.clear()
                day = growth_daily.daily(VAULT, commands[:1])
            assert day['state'] == 'limited' and day['ok'] and not seen and day['skipped'] == {'codex': 'no_signal'}, day
            assert rounds() == 5 and day['capture'] == {'ok': True, 'appended': 1, 'failed': 0, 'known_errors': 0}, (rounds(), day)
            # A capture that fails is the day's failure even when the batches succeed; the same error
            # again the next time is the conversation's known state, not a new failure every day.
            path.unlink()
            ran = lambda vault, command, **args: {'kind': 'run', 'manifest': 'r', 'state': 'complete', 'returncode': 0,
                                           'selected': args['limit'], 'provider': None,
                                           'progress': {'made': ['k'], 'none': []}, 'usage': {'measured': False}}
            with patch.object(growth, 'run', side_effect=no_rechecks(ran)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [['worker']])
                again = growth_daily.daily(VAULT, [['worker']])
            assert day['batches'] and not day['ok'] and day['capture']['failed'] == 1, day
            assert [c['conversation_id'] for e in day['errors'] for c in e.get('capture', [])] == ['c1'], day['errors']
            assert again['ok'] and again['capture'] == {'ok': True, 'appended': 0, 'failed': 0, 'known_errors': 1}, again
            # #306 D3: last week's work no longer sets a budget — a week of no Codex work still runs Codex.
            seen.clear()
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), resolved, \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6, codex=0, claude=-5)), \\
                    patch.object(worker_usage, 'codex_limits', return_value={'signal': True, 'exhausted': False, 'weekly': 21}):
                day = growth_daily.daily(VAULT, commands)
            assert seen and seen[0][0] == 'codex' and day['state'] != 'budget', (seen, day)
        """)

    def test_a_worker_fault_stops_its_queue_and_the_day_is_logged(self):
        self.check_case("""
            # #306 D2: 11-06 and 11-07 stopped at the first Scope batch, so no recheck batch ran. A worker
            # fault (non-zero exit, timeout, rejected packet) stops that queue only; the light queues still run.
            calls = []
            def fake(vault, command, **args):
                calls.append(args['queues'])
                failed = args['queues'] == ('scope_jobs',) or len(calls) > 3
                return {'kind': 'run', 'manifest': 'm' + str(len(calls)), 'state': 'incomplete', 'selected': 1,
                        'returncode': 1 if failed else 0, 'provider': None, 'usage': {'measured': False},
                        'progress': {'made': [] if failed else ['r1'], 'none': ['k' + str(len(calls))] if failed else []}}
            with patch.object(growth, 'run', side_effect=fake), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(9)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert calls == [('scope_jobs',), growth_daily.RECHECK, growth_daily.LIGHT, growth_daily.RECHECK,
                             growth_daily.LIGHT], calls
            assert day['state'] == 'worker_fault' and not day['ok'] and len(day['errors']) == 3, day
            # #306 D6: each day leaves its stop and batch count; a run of days without a batch is reported.
            log = VAULT.root / growth_daily.DAYS
            assert [json.loads(l)['state'] for l in log.read_text(encoding='utf-8').splitlines()] == ['worker_fault']
            assert growth_daily.idle(VAULT) is None, 'a day with batches is not idle'
            def days(*rows):
                lines(log, [{'day': d, 'state': s, 'batches': b} for d, s, b in rows])
            days(('2026-11-01', 'limited', 0), ('2026-11-02', 'budget', 0), ('2026-11-02', 'unavailable', 0),
                 ('2026-11-03', 'limited', 0))
            assert growth_daily.idle(VAULT, '2026-11-03') == {'days': 3, 'first': '2026-11-01', 'last': '2026-11-03',
                                                       'state': 'limited'}
            days(('2026-11-01', 'limited', 0), ('2026-11-02', 'daily_limit', 4), ('2026-11-03', 'unavailable', 0))
            assert growth_daily.idle(VAULT, '2026-11-03') == {'days': 1, 'first': '2026-11-03', 'last': '2026-11-03',
                                                       'state': 'unavailable'}
            days(('2026-11-01', 'limited', 0), ('2026-11-02', 'empty', 0))
            assert growth_daily.idle(VAULT, '2026-11-02') is None, 'nothing to pick is not idleness'
            # #313 review: days without a record (the scheduler stopped) count; today counts only once it ran.
            days(('2026-11-01', 'daily_limit', 4))
            assert growth_daily.idle(VAULT, '2026-11-05') == {'days': 3, 'first': '2026-11-02', 'last': '2026-11-04',
                                                       'state': 'missing'}, growth_daily.idle(VAULT, '2026-11-05')
            # A backlog run is not the daily run: its batches do not end the gap.
            lines(log, [{'day': '2026-11-01', 'state': 'daily_limit', 'batches': 4},
                        {'day': '2026-11-02', 'state': 'limited', 'batches': 0},
                        {'day': '2026-11-02', 'state': 'empty', 'batches': 5, 'backlog': True}])
            assert growth_daily.idle(VAULT, '2026-11-02') == {'days': 1, 'first': '2026-11-02', 'last': '2026-11-02',
                                                       'state': 'limited'}, growth_daily.idle(VAULT, '2026-11-02')
            sys.path.insert(0, str(Path(growth.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            from datetime import date, timedelta
            today = date.today()
            days(((today - timedelta(days=1)).isoformat(), 'limited', 0), (today.isoformat(), 'unavailable', 0))
            text = hook._daily_note(VAULT)
            assert f'{today - timedelta(days=1):%m-%d}~{today:%m-%d}. Consecutive days without a batch: 2' in text and 'no workers available' in text, text
            days((today.isoformat(), 'complete', 3))
            assert hook._daily_note(VAULT) == ''
            # An update asks nothing. Only two designations wait for the user.
            from osk import review_runner
            assert review_runner.status(VAULT)['role'] == 'unassigned'
            with patch.object(review_runner, 'status', return_value={'role': 'conflict'}):
                assert 'growth takeover' in hook._daily_note(VAULT)
        """)

    def test_an_item_error_goes_on_and_two_in_a_row_stop_the_queue(self):
        self.check_case("""
            # #420: 11-12, 11-14 and 11-17 stopped the conversation review at the batch whose packet left one
            # item rejected. Such an item is dropped for the day and the queue goes on; two batches in a row with
            # item errors and no progress stop the queue, as a recurring cause would spend the day's limit (or a
            # whole backlog run). Progress counts again from zero; a batch that only deferred does not count.
            def fake_for(script):
                calls = []
                def fake(vault, command, **args):
                    calls.append(args['queues'])
                    n = len(calls)
                    step = (script[sum(q == ('scope_jobs',) for q in calls) - 1] if args['queues'] == ('scope_jobs',)
                            else 'made')
                    errors = ['Scope k' + str(n) + ': cites no turn of this review'] if step == 'error' else []
                    return {'kind': 'run', 'manifest': 'm' + str(n), 'state': 'incomplete', 'selected': 1,
                            'returncode': 0, 'provider': None, 'usage': {'measured': False},
                            'final_reviews': {'state': 'incomplete' if errors else 'applied', 'errors': errors,
                                              'faults': []},
                            'progress': {'made': ['k' + str(n)] if step == 'made' else [],
                                         'none': [] if step == 'made' else ['k' + str(n)]}}
                return calls, fake
            calls, fake = fake_for(['error', 'made', 'error', 'deferred', 'error'])
            with patch.object(growth, 'run', side_effect=fake):
                day = growth_daily.daily(VAULT, [['worker']], backlog=True)
            assert calls == [('scope_jobs',)] * 5, calls
            assert day['state'] == 'item_fault' and not day['ok'] and day['item_errors'] == 3, day
            assert [e['state'] for e in day['errors']] == ['item_fault'], day['errors']
            log = VAULT.root / growth_daily.DAYS
            assert json.loads(log.read_text(encoding='utf-8').splitlines()[-1])['item_errors'] == 3
            # In the daily run the light queues keep their turn after the conversation review stops.
            calls, fake = fake_for(['error', 'error'])
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(9)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert calls.count(('scope_jobs',)) == 2 and len(calls) == 9, calls
            assert day['state'] == 'daily_limit' and [e['state'] for e in day['errors']] == ['item_fault'], day
            # The fork skips a place whose item errors kept it from progress (#259); a store error does not count.
            from osk import growth_plan
            at = datetime.now(timezone.utc).isoformat()
            def row(rid, faults):
                return [{'kind': 'plan', 'rid': rid, 'organization_jobs': [{'key': 'o1'}]},
                        {'kind': 'run', 'manifest': rid, 'at': at, 'state': 'incomplete', 'returncode': 0,
                         'final_reviews': {'state': 'incomplete', 'errors': ['Organization o1: x'], 'faults': faults},
                         'progress': {'made': [], 'none': ['o1']}}]
            assert growth_plan.stalled(row('p1', []) + row('p2', [])) == {('o1', None, None)}
            assert growth_plan.stalled(row('p1', ['Organization o1: x']) + row('p2', ['Organization o1: x'])) == set()
        """)

    def test_day_polls_a_busy_lock_up_to_the_longest_fork_limit(self):
        self.check_case("""
            from osk import harness
            # A Stop fork holds the growth lock up to its harness's limit; the day waits that long at most.
            assert growth_daily.BUSY_WAIT == max(a.fork_timeout for a in harness.ADAPTERS if a.fork)
            assert growth_daily.BUSY_WAIT >= harness.get('antigravity').fork_timeout > harness.get('claude').fork_timeout
            from types import SimpleNamespace
            # The day's clock, seen only by growth_daily: a sleep moves it, and so does each try, whose checks
            # before the lock (the worker's file, the subscription login) take time of their own.
            clock = SimpleNamespace(now=1000.0, cost=0.0, sleeps=[])
            def sleep(seconds):
                clock.sleeps.append(seconds)
                clock.now += seconds
            day_time = SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep, time=time.time)
            answers = []
            def fake(vault, command, **args):
                clock.now += clock.cost
                return answers.pop(0)
            ok = {'kind': 'run', 'manifest': 'm', 'state': 'complete', 'returncode': 0, 'selected': 1,
                  'provider': None, 'progress': {'made': [], 'none': ['k']}, 'usage': {'measured': False}}
            busy = {'ok': False, 'state': 'busy'}
            skipped = {'ok': True, 'state': 'skipped', 'selected': 0}
            with patch.object(growth, 'run', side_effect=fake), patch.object(growth_daily, 'time', day_time), \\
                    patch.object(growth_daily, 'BUSY_WAIT', 120), patch.object(growth_daily, 'BUSY_POLL', 50), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                # A short holder costs one poll, not the whole wait.
                answers[:] = [busy, ok, skipped, skipped, skipped]
                day = growth_daily.daily(VAULT, [['worker']])
                assert day['state'] == 'empty' and len(day['batches']) == 1 and not answers, day
                assert clock.sleeps == [50], clock.sleeps
                # A holder past the wait ends the day busy after polling up to it (50 + 50 + 20 = 120 s).
                clock.sleeps.clear()
                answers[:] = [busy, busy, busy, busy]
                day = growth_daily.daily(VAULT, [['worker']])
                assert day['state'] == 'busy' and day['ok'] and not day['batches'] and not answers, day
                assert clock.sleeps == [50, 50, 20], clock.sleeps
                # Each try spends 30 s before the lock: the wait is the clock's, not the sum of the sleeps.
                clock.sleeps.clear()
                clock.cost = 30.0
                answers[:] = [busy, busy, busy]
                start = clock.now
                assert growth_daily._batch(VAULT, ['worker'], 'scope', 1, until=float('inf'))['state'] == 'busy'
                assert clock.sleeps == [50, 10] and not answers and clock.now - start == 150, (clock.sleeps, clock.now - start)
                # The day's budget ends inside the wait: no try after it, though the lock comes free then.
                clock.sleeps.clear()
                clock.cost = 0.0
                answers[:] = [busy, busy, ok]
                assert growth_daily._batch(VAULT, ['worker'], 'scope', 1, until=clock.now + 70)['state'] == 'busy'
                assert clock.sleeps == [50, 20] and answers == [ok], (clock.sleeps, answers)
                # With no budget left one try ends it.
                clock.sleeps.clear()
                answers[:] = [busy]
                assert growth_daily._batch(VAULT, ['worker'], 'scope', 1, until=0)['state'] == 'busy'
                assert clock.sleeps == [] and not answers, clock.sleeps
        """)

    def test_week_is_measured_once_and_todays_stalled_jobs_stay_out(self):
        self.check_case("""
            calls = []
            def fake(vault, command, **args):
                calls.append(args)
                return {'kind': 'run', 'manifest': 'm', 'state': 'incomplete', 'returncode': 0, 'selected': 1,
                        'provider': None, 'progress': {'made': [], 'none': []}, 'usage': {'measured': False}}
            now = datetime.now(timezone.utc).astimezone()
            today, yesterday = now.date().isoformat(), (now - timedelta(days=1)).date().isoformat()
            def ledger(adjusted_days_ago):
                growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
                for rid, day, stalled in (('p1', yesterday, 'old-job'), ('p2', today, 'stalled-job')):
                    plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'work_context': 'daily', 'daily': {
                        'day': day, 'adjustment': adjustment(7, now - timedelta(days=adjusted_days_ago))}})
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': plan['rid'], 'ok': False,
                                                       'progress': {'made': [], 'none': [stalled]}})
            measure = patch.object(growth_daily, 'adjust', return_value=adjustment(9))
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), measure as adjust:
                ledger(2)
                day = growth_daily.daily(VAULT, [['worker']])
                assert not adjust.called and day['limit'] == 7 and 'adjustment' not in calls[-1]['daily'], day
                assert calls[-1]['exclude'] == {'stalled-job'}, calls[-1]
                ledger(7)
                first = len(calls)
                day = growth_daily.daily(VAULT, [['worker']])
                assert adjust.called and day['limit'] == 9 and calls[first]['daily']['adjustment']['limit'] == 9, day
            # #258: the week counts dates. An adjustment written later in its day than today's run (capture
            # took longer that day) is still seven days old on the seventh day, not a few minutes short.
            late = (now - timedelta(days=7)).replace(hour=23, minute=59, second=0, microsecond=0)
            if late > now - timedelta(days=7):
                with patch.object(growth, 'run', side_effect=no_rechecks(fake)), \\
                        patch.object(growth_daily, 'adjust', return_value=adjustment(9)) as adjust:
                    growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
                    plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'work_context': 'daily', 'daily': {
                        'day': late.date().isoformat(), 'adjustment': adjustment(7, late)}})
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': plan['rid'], 'ok': False,
                                                       'progress': {'made': [], 'none': []}})
                    day = growth_daily.daily(VAULT, [['worker']])
                    assert adjust.called and day['limit'] == 9, day
            # A week that cannot be measured is not recorded: the last L holds and the next run measures again.
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), \\
                    patch.object(growth_daily, '_measure', side_effect=ValueError('state damaged')):
                day = growth_daily.daily(VAULT, [['worker']])
            assert not day['ok'] and day['limit'] == 7 and 'adjustment' not in calls[-1]['daily'], day
        """)

    def test_a_second_run_the_same_day_keeps_the_days_limit_and_time(self):
        self.check_case("""
            now = datetime.now(timezone.utc).astimezone()
            today = now.date().isoformat()
            def batch(kind, selected, minutes_ago, state='incomplete'):
                begun = now - timedelta(minutes=minutes_ago)
                plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'at': begun.isoformat(timespec='seconds'),
                                                          'work_context': 'daily', 'daily': {'day': today, 'kind': kind}})
                core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': plan['rid'], 'state': state,
                                                   'at': (begun + timedelta(minutes=10)).isoformat(timespec='seconds'),
                                                   'selected': selected, 'progress': {'made': ['k'], 'none': []}})
            # The 09:00 run did three Scope jobs and three light ones; a light batch Codex refused
            # was run again on Claude, so its jobs are not counted twice. Five batches, 50 minutes.
            for minutes_ago in (90, 80, 70):
                batch('scope', 1, minutes_ago)
            batch('light', 3, 60)
            batch('light', 3, 50, state='limited')
            calls = []
            def fake(vault, command, **args):
                calls.append(args)
                return {'kind': 'run', 'manifest': 'm', 'state': 'complete', 'returncode': 0, 'selected': args['limit'],
                        'provider': None, 'progress': {'made': ['k'], 'none': []}, 'usage': {'measured': False}}
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(6)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert day['state'] == 'daily_limit' and not calls and day['done'] == {'scope': 3, 'light': 3, 'recheck': 0}, day
            with patch.object(growth, 'run', side_effect=no_rechecks(fake)), \\
                    patch.object(growth_daily, 'adjust', return_value=adjustment(9)):
                day = growth_daily.daily(VAULT, [['worker']])
            # L = 9 leaves three places: Scope takes them up to L − 3.
            assert day['state'] == 'daily_limit' and [c['queues'] for c in calls] == [('scope_jobs',)] * 3, (day, calls)
            calls.clear()
            # The earlier runs spent the whole budget (50 of 50 minutes). On a coarse clock the check reads the same
            # tick as the start; 1000.0628 - 3000 + 3000 rounds past 1000.0628, so the end of the budget must be
            # the start plus what is left, or the day runs on (Windows CI, 12-08).
            from types import SimpleNamespace
            frozen = SimpleNamespace(monotonic=lambda: 1000.0628, sleep=time.sleep, time=time.time)
            with patch.object(growth, 'run', side_effect=fake), patch.object(growth_daily, 'DAY_SECONDS', 50 * 60), \\
                    patch.object(growth_daily, 'time', frozen), patch.object(growth_daily, 'adjust', return_value=adjustment(9)):
                day = growth_daily.daily(VAULT, [['worker']])
            assert day['state'] == 'time_budget' and not calls and day['day_seconds'] >= 50 * 60, day
        """)

    def test_cli_day_records_batches_progress_and_usage(self):
        self.check_case("""
            node('A')
            node('B')
            command = VAULT.root / 'command.json'
            command.write_text(json.dumps([sys.executable, '-c', packet_worker(wrapper='claude')]), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run', '--daily',
                                   '--command-file', str(command), '--invocation', 'scheduled'],
                                  capture_output=True, text=True, encoding='utf-8', timeout=120)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            day = json.loads(proc.stdout)
            assert day['ok'] and day['state'] in {'empty', 'daily_limit'} and day['limit'] == 6, day
            rows = core.ledger_read(growth_ledger.ledger_path(VAULT))
            plans = [r for r in rows if r['kind'] == 'plan']
            runs = [r for r in rows if r['kind'] == 'run']
            # No conversation is waiting, so the first batch is a light one: three jobs, 600 s.
            assert plans and all(p['daily']['kind'] == 'light' and p['timeout_seconds'] == 600 for p in plans), plans
            assert not any(p['scope_jobs'] for p in plans) and len(plans[0]['work_order']) <= 3, plans[0]
            assert plans[0]['daily']['adjustment']['limit'] == 6 and 'adjustment' not in plans[-1]['daily'] or len(plans) == 1
            assert plans[0]['invocation'] == 'scheduled' and plans[0]['daily']['batch'] == 1, plans[0]
            assert all({'provider', 'usage', 'progress'} <= set(r) for r in runs), runs
            assert runs[0]['progress']['made'] and runs[0]['usage'] == {'measured': False, 'reason': 'no per-request usage'}, runs[0]
            # The runner's evidence stays out of the worker's prompt; growth status shows it per batch.
            prompt = (VAULT.root / '.osk/growth/runs' / runs[0]['manifest'] / 'prompt.txt').read_text(encoding='utf-8')
            assert 'budget_left' not in prompt and 'adjustment' not in prompt, prompt[-500:]
            from osk import growth_status
            item = growth_status.report(VAULT, until=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())['runs']['items'][0]
            assert item['batch'] == {'day': day['day'], 'batch': 1, 'kind': 'light'} and item['usage'] == runs[0]['usage'], item
            # Several command files go only with --daily.
            proc = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run', '--command-file',
                                   str(command), '--command-file', str(command)], capture_output=True, text=True,
                                  encoding='utf-8', timeout=60)
            assert proc.returncode == 1 and '--daily' in proc.stdout, proc.stdout
            # The day's exit code is its `ok`. A day that ended waiting (every provider limited) with a
            # failed capture still fails; a day that only waited does not.
            from osk import cli
            for result, code in (({'ok': False, 'state': 'limited', 'errors': [{'capture': [{'conversation_id': 'c'}]}]}, 1),
                                 ({'ok': True, 'state': 'limited', 'errors': []}, 0)):
                with patch.object(growth_daily, 'daily', return_value=result):
                    try:
                        cli.main(['growth', 'run', '--daily', '--command-file', str(command)])
                        got = 0
                    except SystemExit as exc:
                        got = exc.code or 0
                assert got == code, (result, got)
        """)

    def test_profile_reviews_complete_one_conversation_per_worker(self):
        self.check_case("""
            for sid in ('a', 'b'):
                path = lines(VAULT.root / (sid + '.jsonl'), [
                    dict(type='user', sessionId=sid, uuid=sid+'u', message=dict(role='user', content='question')),
                    dict(type='assistant', sessionId=sid, uuid=sid+'a', message=dict(role='assistant', id=sid+'m',
                         content=[dict(type='text', text='answer')], stop_reason='end_turn'))])
                os.utime(path, (time.time() - 86400,) * 2)
                conversation_capture.capture(VAULT, 'claude', sid, str(path), sid, space='00_Scope/W1')
            assert len(integration.catchup(VAULT, limit=1, bundle=9, capture_new=False)['jobs']) == 2
            assert growth_daily.backlog(VAULT)['batches'] == 2
            check = "import os; [j]=json.loads(worker_input.splitlines()[-1])['scope_jobs']; assert os.environ['OSK_PERSON_REVIEW']==j['key']; "
            check += "assert list(json.loads(os.environ['OSK_PERSON_REFS']))==j['pending_refs']"
            for left in (1, 0):
                with patch.object(integration, 'prompt', wraps=integration.prompt) as prepare:
                    result = growth.run(VAULT, [sys.executable, '-c', packet_worker(check)], limit=1,
                                        queues=('scope_jobs',), scope_bundle=9, capture=False)
                # A dedicated worker cannot take another chat. Don't prepare or snapshot it.
                assert prepare.call_count == 1, prepare.call_count
                plan = [r for r in growth_ledger.ledger_records(VAULT) if r['kind'] == 'plan'][-1]
                assert result['ok'] and result['selected'] == 1 and plan['scope_remaining'] == left, result
                assert 'search_person' in (VAULT.root / result['output'] / 'prompt.txt').read_text('utf8')
                assert growth_daily.backlog(VAULT)['conversations'] == left
        """)

    def test_profile_restart_allows_an_older_bundle_before_the_first_dedicated_chat(self):
        self.check_case("""
            import uuid
            for day, sid in enumerate(('a','b','c','d'), 1):
                at = f'2020-01-0{day}T00:00:00Z'
                path = lines(VAULT.root / (sid + '.jsonl'), [
                    dict(type='user', sessionId=sid, timestamp=at, uuid=str(uuid.uuid4()),
                         message=dict(role='user', content='question')),
                    dict(type='assistant', sessionId=sid, timestamp=at, uuid=str(uuid.uuid4()),
                         message=dict(role='assistant', id=sid, content=[dict(type='text', text='answer')],
                                      stop_reason='end_turn'))])
                os.utime(path, (time.time() - 86400,) * 2)
                conversation_capture.capture(VAULT, 'claude', sid, str(path), sid, space='00_Scope/W1')
            with patch.object(growth.person_setup, 'review_start', return_value='2020-01-03T00:00:00Z'), \\
                    patch.object(integration, 'prompt', wraps=integration.prompt) as prepare:
                result = growth.run(VAULT, [sys.executable, '-c', packet_worker()], limit=1,
                                    queues=('scope_jobs',), scope_bundle=9, capture=False)
            plan = [r for r in growth_ledger.ledger_records(VAULT) if r['kind'] == 'plan'][-1]
            assert result['ok'] and plan['scope_remaining'] == 2, result
            assert [j['conversation_id'] for j in plan['scope_jobs']] == ['a','b']
            # c needs its own worker. Don't inspect d after that boundary.
            assert [call.args[2] for call in prepare.call_args_list] == ['a','b','c']
        """)

    def test_scope_batch_bundles_small_tails_of_its_scope(self):
        self.check_case("""
            import os, time
            # #306 D5: thirty of thirty-two daily Scope batches were one-turn tails, each paying the batch's
            # fixed cost. A Scope batch takes its head conversation and then that scope's small tails —
            # conversations whose whole wait fits the turns left — up to nine turns in all.
            node('A')
            node('B', 'W2')
            now = time.time()
            for n, (sid, turns, scope) in enumerate((('a', 2, 'W1'), ('b', 1, 'W2'), ('c', 3, 'W1'),
                                                     ('d', 6, 'W1'), ('e', 4, 'W1'))):
                path = VAULT.root / (sid + '.jsonl')
                rows = []
                for i in range(turns):
                    rows += [{'type': 'user', 'sessionId': sid, 'uuid': sid + '-u' + str(i),
                              'message': {'role': 'user', 'content': 'question ' + str(i)}},
                             {'type': 'assistant', 'sessionId': sid, 'uuid': sid + '-a' + str(i),
                              'message': {'role': 'assistant', 'id': sid + '-m' + str(i),
                                          'content': [{'type': 'text', 'text': 'answer ' + str(i)}], 'stop_reason': 'end_turn'}}]
                path.write_text(''.join(json.dumps(row) + chr(10) for row in rows), encoding='utf-8')
                conversation_capture.capture(VAULT, 'claude', sid, str(path), sid + '-project', space='00_Scope/' + scope)
                legacy(sid, path, scope)
            def queue():
                # These cursors have no turn times, so they queue by state mtime — and building a job saves
                # its cursor. Put the order back before each pick.
                for n, sid in enumerate('abcde'):
                    os.utime(conversation_state.state_path(VAULT, 'claude', sid), (now - 1000 + n, now - 1000 + n))
            def pick(**options):
                queue()
                return [j['conversation_id'] for j in integration.catchup(VAULT, limit=1, max_rounds=9, capture_new=False,
                                                                          **options)['jobs']]
            assert pick() == ['a']
            # a (2) + c (3) + e (4): b is another scope, d (6) no longer fits after c
            got = pick(bundle=9)
            assert got == ['a', 'c', 'e'], got
            queue()
            head = integration.catchup(VAULT, limit=1, max_rounds=9, capture_new=False)['jobs'][0]
            got = pick(bundle=9, exclude={head['key']})
            assert got == ['b'], ('a stalled head gives way; its scope has no tails', got)
            worker = [sys.executable, '-c', 'import sys; sys.stdin.read()']
            queue()
            result = growth.run(VAULT, worker, limit=1, timeout=900, queues=('scope_jobs',), daily={'kind': 'scope'},
                                scope_bundle=9)
            plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
            assert [j['conversation_id'] for j in plan['scope_jobs']] == ['a', 'c', 'e'], plan['scope_jobs']
            assert result['selected'] == 3 and growth_daily._counted('scope', result) == 1, result
            # The backlog: 5 conversations, 16 turns; W1's tails 6, 4, 3, 2 fill two batches (6+3, 4+2), W2's one.
            b = growth_daily.backlog(VAULT)
            assert (b['conversations'], b['turns'], b['batches']) == (5, 16, 3), b
            assert b['unit_tokens'] == growth_daily.SCOPE_UNIT_COST and b['tokens'] == 3 * b['unit_tokens'], b
            from osk import cli, doctor
            item = next(i for i in doctor._vault_items(VAULT, cli.published_tools) if i['check'] == 'Conversation review backlog')
            assert 'estimated Scope batches: 3' in item['detail'] and 'estimated tokens: 450,000' in item['detail'], item
            assert '--backlog' in item['fix'] and '0.9' in item['fix'], item
        """)

    def test_scope_batch_takes_nine_rounds_and_light_batch_skips_capture(self):
        self.check_case("""
            node('A')
            path = VAULT.root / 'native.jsonl'
            rows = []
            for i in range(12):
                rows += [{'type':'user','sessionId':'long','uuid':'u'+str(i),'message':{'role':'user','content':'question '+str(i)}},
                         {'type':'assistant','sessionId':'long','uuid':'a'+str(i),'message':{'role':'assistant','id':'m'+str(i),
                          'content':[{'type':'text','text':'answer '+str(i)}],'stop_reason':'end_turn'}}]
            path.write_text(''.join(json.dumps(row)+chr(10) for row in rows), encoding='utf-8')
            conversation_capture.capture(VAULT, 'claude','long',str(path),'long-project',space='00_Scope/W1')
            legacy('long', path)
            worker = [sys.executable, '-c', 'import sys; sys.stdin.read()']
            result = growth.run(VAULT, worker, limit=1, timeout=900, queues=('scope_jobs',), daily={'kind': 'scope'})
            plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
            assert [k for k in growth_ledger.QUEUES if plan[k]] == ['scope_jobs'], plan
            prompt = VAULT.root / result['output'] / 'prompt.txt'
            job = json.loads(prompt.read_text(encoding='utf8').splitlines()[-1])['scope_jobs'][0]
            assert job['key'] == plan['scope_jobs'][0]['key']
            assert len(job['pending_refs']) == 9 and job['remaining_rounds'] == 3, job
            from osk import review_runner
            assert plan['timeout_seconds'] == 900
            assert plan['daily'] == {'kind': 'scope', 'runner_id': review_runner.identity(VAULT)}, plan
            assert result['progress'] == {'made': [], 'none': [job['key']]}, result
            # The stalled job stays out; with nothing else waiting the Scope batch has nothing to run.
            assert growth.run(VAULT, worker, limit=1, queues=('scope_jobs',), exclude={job['key']})['state'] == 'skipped'
            # A light batch neither captures nor selects conversations, and a batch measures only its own queues.
            with patch.object(integration, 'catchup', side_effect=AssertionError('captured')), \\
                    patch.object(growth_plan, '_growth_rechecks', side_effect=AssertionError('scanned rechecks')):
                result = growth.run(VAULT, worker, limit=3, queues=growth_daily.LIGHT, capture=False)
            plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
            assert not plan['scope_jobs'] and result['selected'] >= 1, (plan, result)
            with patch.object(growth_plan, '_domain_candidates', side_effect=AssertionError('compared Domain')), \\
                    patch.object(growth_plan, '_growth_rechecks', wraps=growth_plan._growth_rechecks) as scan:
                result = growth.run(VAULT, worker, limit=3, queues=growth_daily.RECHECK, capture=False)
            assert result['state'] == 'skipped' and scan.call_count == 1, (result, scan.call_count)
            # Selection without capture does not read new turns.
            with patch.object(conversation_capture, 'capture', side_effect=AssertionError('captured')):
                assert integration.catchup(VAULT, limit=1, max_rounds=9, capture_new=False)['jobs']
        """)

    def test_measure_counts_antigravity_inflow_rounds(self):
        self.check_case("""
            now = datetime.now(timezone.utc)
            recent_ts = (now - timedelta(hours=2)).isoformat().replace('+00:00', 'Z')
            old_ts = (now - timedelta(days=10)).isoformat().replace('+00:00', 'Z')
            ag = VAULT.root / 'brain' / 'ag-inflow-1' / '.system_generated' / 'logs' / 'transcript_full.jsonl'
            ag.parent.mkdir(parents=True)
            rows = [
                {'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': old_ts, 'content': '<USER_REQUEST>\\nold\\n</USER_REQUEST>'},
                {'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': old_ts, 'content': 'old-a'},
                {'step_index': 2, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'created_at': recent_ts, 'content': '<USER_REQUEST>\\nnew\\n</USER_REQUEST>'},
                {'step_index': 3, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'created_at': recent_ts, 'content': 'new-a'},
            ]
            ag.write_text(''.join(json.dumps(r) + '\\n' for r in rows), encoding='utf-8')
            conversation_capture.capture(VAULT, 'antigravity', 'ag-inflow-1', str(ag), 'proj', space='00_Scope/W1')
            got = growth_daily._measure(VAULT, (now - timedelta(days=7)).timestamp())
            assert got['inflow']['new_rounds'] == 1 and got['inflow']['old_rounds'] == 1, got
        """)


if __name__ == "__main__":
    unittest.main()
