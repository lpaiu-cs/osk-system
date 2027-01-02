"""Anonymous fixed evidence and real-file, read-only growth status regressions."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ENGINE = Path(__file__).resolve().parent.parent
BOOT = '''
import json, os, sys
from pathlib import Path
from unittest.mock import patch
from osk import core, growth, growth_status as S, integration, validate, write, conversation_capture, conversation_cite, conversation_review, conversation_state, growth_ledger, growth_plan, growth_reviews, worker_process
from osk.vault import Vault
VAULT = Vault.open()
validate.make_mini_vault(VAULT, VAULT.root)
(VAULT.root / '.git').mkdir(exist_ok=True)
START = '2026-10-01T00:00:00+09:00'
AT = '2026-10-01T12:00:00+09:00'
END = '2026-10-02T00:00:00+09:00'
def cursor(sid, rounds=0, reviewed=0, **extra):
    p = conversation_state.state_path(VAULT, 'claude', sid)
    state = conversation_state.load_state(VAULT, p, 'claude', sid)
    state.update(rounds=[{'id':str(n),'ref':'anonymous#'+str(n),'completion':'complete'} for n in range(rounds)],
                 reviewed_count=reviewed, **extra)
    conversation_state.save_state(p,state)
    return p,state
def report():
    return S.report(VAULT, since=START,until=END)
def files():
    return {str(p.relative_to(VAULT.root)):(p.read_bytes(),p.stat().st_mtime_ns)
            for p in VAULT.root.rglob('*') if p.is_file()}
'''


class GrowthStatusTests(unittest.TestCase):
    def check_case(self, code):
        with tempfile.TemporaryDirectory(prefix='osk-status-test-') as folder:
            # The subprocess and its cursors belong only to this disposable vault.
            env = {**os.environ, 'OSK_VAULT_ROOT': folder, 'PYTHONPATH': str(ENGINE),
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
            result = subprocess.run([sys.executable, '-B', '-c', BOOT + textwrap.dedent(code)],
                                    cwd=folder, env=env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_idle_chats_explain_missing_local_log_without_requiring_a_schedule(self):
        self.check_case('''
            from osk import usage_health as U, health_check as H, doctor
            import time
            now = time.time()
            def observe():
                with patch.object(U, "_backup", return_value={"state":"no_repository"}):
                    return U.collect(VAULT, now, {}, {}, {})
            assert not observe()['alerts']
            original = VAULT.root / 'chat.jsonl'
            original.write_text('{}')
            cursor('short', 2, 0, prompt_count=2, transcript_path=str(original))
            assert not observe()['alerts']
            def idle(days):
                os.utime(original, (now - days * U.DAY, now - days * U.DAY))
                return observe()
            # The daily run works off older chats over four weeks. Until then only doctor shows them.
            for days in (8, 27):
                data = idle(days)
                assert not data['alerts'] and data['growth']['apps']['claude']['idle_week'] == 1, data
                shown, = [i for i in doctor._usage_items(data) if i['check'] == 'Unreviewed chats idle for a week']
                assert shown['level'] == 'info' and 'Chats: 1 (four weeks or longer: 0)' in shown['detail'], shown
            data = idle(28)
            assert list(data['alerts']) == [U.IDLE_NO_LOG], data
            H.record(VAULT, 'PASS', {}, usage=data)
            agent, user, receipt = H.session_notice(VAULT)
            assert 'no daily review log' in user and 'on this device' in user, user
            H.mark_told(VAULT, receipt)
            assert not H.session_notice(VAULT)[1]
            log = VAULT.root / growth_ledger.LOCAL_DAYS
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(json.dumps({'day':'2026-10-01','batches':1}))
            data = observe()
            assert list(data['alerts']) == [U.IDLE]
            H.record(VAULT, 'PASS', {}, usage=data)
            assert not H.session_notice(VAULT)[1], 'setting up the daily run told the same wait again'
        ''')

    def test_each_provider_that_needs_sign_in_is_news(self):
        self.check_case('''
            from osk import usage_health as U, health_check as H, growth_ops
            import time
            def told():
                with patch.object(U, "_backup", return_value={"state":"no_repository"}), \\
                     patch.object(U, "_environment", return_value={"state":"unobserved"}):
                    H.record(VAULT, 'PASS', {}, usage=U.collect(VAULT, time.time(), {}, {}, {}))
                _, user, news = H.session_notice(VAULT)
                H.mark_told(VAULT, news or {})
                return user
            growth_ops.sign_in_required(VAULT, 'codex', 'scope')
            assert U.SIGN_IN + ' (1)' in told() and not told()
            growth_ops.sign_in_required(VAULT, 'claude', 'scope')
            assert U.SIGN_IN + ' (2)' in told() and not told()
            growth_ops.observe(VAULT, [('auth:claude', 'scope', None)])
            assert not told()
            growth_ops.sign_in_required(VAULT, 'claude', 'scope')
            assert U.SIGN_IN + ' (2)' in told(), 'signed out again'
        ''')

    def test_usage_separates_decisions_receipts_and_capture_errors(self):
        self.check_case('''
            from osk import usage_health as U, health_check as H, doctor
            import time
            def observe():
                with patch.object(U, "_backup", return_value={"state":"no_repository"}):
                    return U.collect(VAULT, time.time(), {}, {}, {})
            assert observe()['growth']['state'] == 'unobserved'
            for i in range(30):
                cursor(f'chat-{i}', 1, 1, prompt_count=1,
                       reviews=[dict(at=AT, outcome='no_value', reason='private text')])
            data = observe()
            a = data['growth']['apps']['claude']
            assert (a['conversations'], a['inputs'], a['captured_turns'], a['reviews']) == (30, 30, 30, 30), a
            assert a['eligible_turns'] == a['create_or_update'] == 0 and a['no_value'] == 30, a
            assert 'private text' not in json.dumps(data) and not data['alerts'], data
            H.record(VAULT, 'PASS', {}, usage=data)
            assert H.session_notice(VAULT) == ('', '', None) and H.surface(VAULT) is None
            assert '30 with nothing to save' in str(doctor._usage_items(data))
            before = files()
            assert observe()['growth'] == data['growth'] and before == files()
            created = dict(key='A', status='complete', target={'before_hash': None})
            updated = dict(key='B', status='complete', target={'before_hash': 'prior'})
            covered = dict(key='C', status='complete', kind='covered')
            cursor('write', 2, 2, reviews=[dict(outcome='preserved', receipts=[created, updated, covered]),
                                           dict(outcome='preserved', receipts=[created])])
            cursor('stalled', 3, 1, prompt_count=5, capture_pending=True, capture_error='read failed',
                   capture_failure_phase='read', response_growth={'failed':{'count':2}},
                   workspace={'no_project':True})
            data = observe()
            a = data['growth']['apps']['claude']
            assert (a['created'], a['updated'], a['already_covered']) == (1, 1, 1), a
            assert a['eligible_turns'] == 2 and a['blocked'] == a['repeated_failures'] == a['projectless'] == 1, a
            # OSK reads the source again and retries the review. A missing source closes by itself, a refused
            # one needs an engine fix, and the daily run captures a chat that moved folders under its own key.
            # Only doctor shows these.
            cursor('refused', prompt_count=1, capture_error='ValueError: source rejected',
                   capture_failure_phase='read', capture_refused={'engine':conversation_capture.epoch.loaded()})
            cursor('deleted-source', prompt_count=1, capture_error='FileNotFoundError: gone', capture_failure_phase='source')
            def landing(sid, scope):
                return cursor(sid, prompt_count=1, session='project', space=f'{VAULT.scope}/{scope}',
                              capture_error='ValueError: conversation scope changed', capture_failure_phase='landing')[0]
            moved = landing('moved', 'W1')
            before = moved.read_bytes()
            data = observe()
            assert not data['alerts'] and data['growth']['apps']['claude']['blocked'] == 4, data
            assert moved.read_bytes() == before, 'the check landed the chat'
            shown, = [i for i in doctor._usage_items(data) if i['check'] == 'Repeated review failures']
            assert shown['level'] == 'info' and 'Chats: 1.' in shown['detail'], shown
            # A turn that Codex ended without a reply has nothing for the user to do either.
            assert 'Turns not captured' not in str(doctor._usage_items(data))
            cursor('gap', 1, 1, prompt_count=1, coverage={'skipped_turns':[{'id':'t','reason':'missing native trace'}]})
            data = observe()
            shown, = [i for i in doctor._usage_items(data) if i['check'] == 'Turns not captured']
            assert shown['level'] == 'info' and 'Turns: 1.' in shown['detail'] and not data['alerts'], shown
            H.record(VAULT, 'PASS', {}, usage=data)
            assert H.session_notice(VAULT) == ('', '', None)
            # These wait for the user: a destination that is gone, a missing package, two copies of one source.
            def waiting():
                return observe()['alerts'].get('Blocked capture')
            landing('homeless', 'Removed')
            assert waiting() == {'count':1, 'priority':'urgent'}
            package, _ = cursor('compressed', prompt_count=1, capture_error='ZstdMissing: zstandard', capture_failure_phase='dependency')
            assert waiting()['count'] == 2
            with patch.object(conversation_capture, 'locate_transcript', side_effect=ValueError('multiple transcripts for this ID')):
                assert waiting()['count'] == 3
            package.unlink()
            H.record(VAULT, 'PASS', {}, usage=observe())
            agent, user, news = H.session_notice(VAULT)
            assert 'Blocked capture (1)' in user and 'doctor --repair' not in agent
            assert H.acknowledge(VAULT, H.token(news))['ok']
            assert not H.session_notice(VAULT)[1]
            # Another chat of the same kind is no news. The kind coming back after it was gone is.
            landing('homeless-too', 'Removed')
            H.record(VAULT, 'PASS', {}, usage=observe())
            agent, user, news = H.session_notice(VAULT)
            assert 'Blocked capture (2)' in agent and not user and news is None, (agent, user)
            told = json.loads(H._path(VAULT).read_text(encoding='utf-8'))
            H.record(VAULT, 'PASS', {})
            assert H.session_notice(VAULT) == ('', '', None)
            H.record(VAULT, 'PASS', {}, usage=observe())
            assert 'Blocked capture (2)' in H.session_notice(VAULT)[1]
            # An earlier engine recorded the count it told. That notice is not repeated either.
            H._path(VAULT).write_text(json.dumps({**told, 'told':{'usage/Blocked capture':7}}), encoding='utf-8')
            assert not H.session_notice(VAULT)[1]
            bad, _ = cursor('bad')
            bad.write_text('{', encoding='utf-8')
            unknown = observe()
            assert unknown['growth']['state'] == 'unknown' and 'apps' not in unknown['growth']
            assert 'Could not check growth' in unknown['alerts']
            # What could not be read is not solved.
            H.record(VAULT, 'PASS', {}, usage=unknown)
            _, user, news = H.session_notice(VAULT)
            assert 'Could not check growth (1)' in user
            H.mark_told(VAULT, news)
            bad.unlink()
            H.record(VAULT, 'PASS', {}, usage=observe())
            agent, user, _ = H.session_notice(VAULT)
            assert 'Blocked capture (2)' in agent and not user, user
            # It says nothing about what the other parts did read: a solved sign-in that comes back is news.
            signed_out = {'alerts': {U.SIGN_IN: {'count':1, 'priority':'urgent'}}}
            for usage in (signed_out, {}, signed_out):
                H.record(VAULT, 'PASS', {}, usage={**unknown, 'alerts': {**unknown['alerts'], **usage.get('alerts', {})}})
                _, user, news = H.session_notice(VAULT)
                assert (U.SIGN_IN in user) == bool(usage), (usage, user)
                H.mark_told(VAULT, news or {})
            # Every alert of a part is known to belong to it.
            with patch.object(U, '_growth', side_effect=OSError), patch.object(U, '_backup', side_effect=OSError), \\
                 patch.object(U, '_environment', return_value={'state':'unknown'}), patch.object(U, '_sidecars', side_effect=OSError), \\
                 patch.object(U.growth_ops, 'status', side_effect=OSError):
                blind = U.collect(VAULT, time.time(), {}, {}, {})
            assert U.unseen(blind) == {label for labels in U._FINDS.values() for label in labels} and not U.unseen(observe())
        ''')

    def test_usage_tallies_scope_brief_and_legacy_summary_outcomes(self):
        self.check_case('''
            from osk import usage_health as U, doctor
            import time
            cursor('briefs', 2, 2, prompt_count=2, reviews=[
                dict(through='t1', at=AT, outcome='scope_brief', reason='canonical'),
                dict(through='t2', at=AT, outcome='summary', reason='historical cursor'),
            ])
            with patch.object(U, "_backup", return_value={"state": "no_repository"}):
                data = U.collect(VAULT, time.time(), {}, {}, {})
            a = data['growth']['apps']['claude']
            assert a['reviews'] == 2 and a['scope_brief'] == 2 and 'summary' not in a, a
            rendered = str(doctor._usage_items(data))
            assert '2 scope briefs' in rendered, rendered
            # Cached usage from before the rename still renders without KeyError.
            legacy_app = {**a, 'summary': 3}
            legacy_app.pop('scope_brief')
            legacy_usage = {**data, 'growth': {**data['growth'], 'apps': {'claude': legacy_app}}}
            assert '3 scope briefs' in str(doctor._usage_items(legacy_usage))
            rep = report()
            assert rep['reviews']['outcomes'] == {'scope_brief': 1, 'summary': 1}, rep['reviews']
        ''')

    def test_doctor_uses_one_queue_and_keeps_legacy_turns_out_of_app_activity(self):
        self.check_case('''
            from osk import cli, doctor, health_check
            p = conversation_state.state_path(VAULT, 'codex', 'old-exec')
            s = conversation_state.load_state(VAULT, p, 'codex', 'old-exec')
            s.update(excluded='codex_exec', prompt_count=1,
                     rounds=[dict(id='1', ref='stored#1', completion='complete')])
            conversation_state.save_state(p, s)
            with patch.object(conversation_state, 'inventory', wraps=conversation_state.inventory) as inventory, \\
                 patch.object(conversation_state, 'cursors', side_effect=AssertionError('reopened cursors')), \\
                 patch.object(conversation_capture, 'overdue_source', return_value=None) as overdue:
                rep, _ = doctor.vault(VAULT, cli.published_tools)
            assert inventory.call_count == overdue.call_count == 1
            growth = rep['usage']['growth']
            assert not growth['apps'] and growth['legacy_eligible_turns'] == 1, growth
            lines = doctor.vault_text(rep)
            assert 'No activity recorded' not in lines and '1 stored turn' in lines, lines
            assert 'Conversations due for scheduled review: 1 · turns: 1' in lines
            assert 'old-exec' not in health_check._path(VAULT).read_text(encoding='utf-8')
        ''')

    def test_usage_distinguishes_restore_points_dependencies_and_migrations(self):
        self.check_case('''
            from osk import usage_health as U, sync_status, doctor
            import subprocess, time
            subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=VAULT.root, check=True)
            now = time.time()
            (VAULT.root / 'topic.md').write_text('changed', encoding='utf-8')
            sync_status.lock_path(VAULT.root).touch()
            inherited = {**os.environ, 'GIT_DIR': str(VAULT.root / 'wrong-repository')}
            with patch.object(U.daemon_control, 'daemon_pids', return_value=[]), patch.object(os, 'environ', inherited):
                a = U.collect(VAULT, now, {}, {}, {})
                assert not a['backup']['origin'] and a['backup']['dirty'], a
                warning = 'Uncommitted changes without automatic backup'
                assert warning not in a['alerts']
                later = U.collect(VAULT, now + U.DAY, a, {}, {})
                assert warning in later['alerts'], later
                with patch.object(U.daemon_control, 'daemon_pids', return_value=[123]):
                    assert warning not in U.collect(VAULT, now + U.DAY, a, {}, {})['alerts']
                with patch.object(U.daemon_control, 'daemon_pids', side_effect=OSError):
                    unknown = U.collect(VAULT, now + U.DAY, a, {}, {})
                    assert warning not in unknown['alerts'] and unknown['backup']['state'] == 'unknown'
            subprocess.run(['git','remote','add','origin','https://example.invalid/unused'], cwd=VAULT.root, check=True)
            sync_status.record(VAULT.root, 'ok (local commits only — no remote)')
            assert not sync_status.last(VAULT.root).get('last_push')
            sync_status.record(VAULT.root, 'ok')
            pushed = sync_status.last(VAULT.root)['at']
            sync_status.record(VAULT.root, 'Push failed')
            for n in ('a.md.local-v6.3.1', 'b.py.upstream-v7.0.0', 'other.local-note',
                      'study.local-v1.2.3.md', 'README.upstream-v6.3.0.bak', 'draft.local-v1.2.3-rc'):
                (VAULT.root / n).touch()
            with patch.object(U, '_environment', return_value={'state':'observed','missing':['zstandard']}):
                b = U.collect(VAULT, now + U.DAY, a, {'older':3}, {'newer':'unreadable'})
            assert b['backup']['last_push'] == pushed and b['backup']['sync_failing_since']
            assert warning not in b['alerts'] and b['backup']['external_copy'] == 'unverified'
            assert b['conflicts']['files'] == 2 and b['migrations'] == {'pending':3, 'unread':1}
            assert 'zstandard' in str(doctor._usage_items(b))
            assert b['alerts']['Missing dependencies']['priority'] == 'urgent'
        ''')

    def test_sidecars_ignore_linked_directories_outside_the_vault(self):
        self.check_case('''
            from osk import usage_health
            import subprocess
            root, outside = VAULT.root / 'vault', VAULT.root / 'outside'
            (root / 'docs').mkdir(parents=True)
            outside.mkdir()
            (root / 'docs' / 'inside.md.local-v1.2.3').touch()
            (outside / 'outside.md.upstream-v1.2.3').touch()
            link = root / 'docs' / 'linked'
            if os.name == 'nt':
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], check=True, capture_output=True)
            else:
                link.symlink_to(outside, target_is_directory=True)
            result = usage_health._sidecars(Vault.open(root))
            assert result == {'state':'observed', 'files':1}, result
        ''')

    def test_doctor_reports_the_vault_interpreter_and_handles_broken_history(self):
        self.check_case('''
            from osk import cli, doctor, health_check as H, usage_health as U
            import subprocess
            subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=VAULT.root, check=True)
            engine = U.engine_dir(VAULT)
            engine.mkdir(parents=True, exist_ok=True)
            (engine / 'requirements.txt').touch()
            assert U._environment(VAULT)['state'] == 'missing_venv'
            with patch.object(U, 'venv_python', return_value=Path(sys.executable)):
                observed = U._environment(VAULT)
                assert observed['state'] == 'observed' and isinstance(observed['missing'], list)
            cursor('broken')[0].write_text('[]', encoding='utf-8')
            report, _ = doctor.vault(VAULT, cli.published_tools)
            usage = report['usage']
            assert usage['growth']['state'] == 'unknown'
            assert 'Missing vault environment' in usage['alerts']
            assert H.surface(VAULT)['alerts'] == usage['alerts']
            assert H.status(VAULT)['state'] == 'current'
            assert 'Could not check growth' in json.dumps(report['items'])
        ''')

    def test_measurement_freshness_and_delivery_after_flush_only(self):
        self.check_case('''
            from osk import health_check as H, harness, update_health, hook_text
            from scripts.hooks import claude_session_start as hook
            from types import SimpleNamespace
            import io
            assert H.status(VAULT)['state'] == 'unmeasured'
            for invalid in ({'usage':{'alerts':[{}]}}, {'usage':{'alerts':{'broken':{}}}},
                            {'failures':{'bad':[]}}, {'at':1e99},
                            *({'at':1, 'verdict':'FAIL', 'failures':{'Evidence section':1}, 'told':told}
                              for told in ([], {'Evidence section':'1'}))):
                H._path(VAULT).write_text(json.dumps(invalid), encoding='utf-8')
                assert H.status(VAULT)['state'] == 'unmeasured'
                assert H.surface(VAULT) is None and H.session_notice(VAULT) == ('', '', None)
            with patch.object(update_health, 'measure', return_value={'error':'unavailable'}):
                assert not H.refresh(VAULT, now=100)
            assert H.status(VAULT, 101)['state'] == 'failed' and H.surface(VAULT)['measured'] is None
            assert 'Latest check failed' in H.session_notice(VAULT)[0]
            H.record(VAULT, 'PASS', {}, 105)
            assert H.status(VAULT, 106)['state'] == 'current' and not H.surface(VAULT)
            assert H.status(VAULT, 105 + H.EVERY)['state'] == 'stale'
            H.record(VAULT, 'FAIL', {'Evidence section':1}, 106)
            host = harness.get('claude')
            agent, shown, receipt = hook._health_notice(VAULT, host.screen)
            def pending():
                return H.session_notice(VAULT)[2]
            assert pending() == receipt
            def send(stream):
                with patch.object(hook.sys, 'stdout', SimpleNamespace(buffer=stream)):
                    hook._emit_start(VAULT, [hook_text.Block('bootstrap', agent)], shown, {}, host,
                                     None, 'project', {}, receipt)
            class Broken(io.BytesIO):
                def flush(self):
                    raise OSError('not delivered')
            with patch.object(hook_text, 'layout', return_value=hook_text.Layout('', [], set())):
                send(io.BytesIO())
            assert pending() == receipt
            try:
                send(Broken())
            except OSError:
                pass
            else:
                raise AssertionError('missing flush failure')
            assert pending() == receipt
            with patch.object(host, 'hook_output', return_value={'text':'agent only'}):
                send(io.BytesIO())
            assert pending() == receipt
            H.record(VAULT, 'FAIL', {'Evidence section':2}, 107)
            send(io.BytesIO())
            assert pending() == {'Evidence section':2}, 'an old notice hid a new result'
            agent, shown, receipt = hook._health_notice(VAULT, host.screen)
            stream = io.BytesIO()
            send(stream)
            assert json.loads(stream.getvalue())['systemMessage'] == shown and pending() is None
        ''')

    def test_denominators_do_not_count_uncaptured_tails_or_repairs_twice(self):
        self.check_case('''
            cursor('a',4,2,capture_pending=True,capture_error='native source missing',
                   repair_pending={'repair':{'refs':['anonymous#0','anonymous#2']}})
            cursor('b',capture_pending=True)
            result=report()
            assert result['ok'],result
            counts=result['integration']
            assert counts['conversations']==2 and counts['captured_rounds']==4,counts
            assert counts['unreviewed_rounds']==2 and counts['repair_rounds']==2,counts
            assert counts['review_pending_rounds']==3,counts
            assert counts['capture_pending_conversations']==2,counts
            assert counts['conversations_with_review_pending']==1,counts
            assert counts['uncaptured_rounds'] is None,counts
            assert result['meaning']=={'ok':'report sections were read, not growth success',
                 'semantic_growth':'not_measured','downstream_reuse':'not_measured','autonomy':'not_inferred'}
        ''')

    def test_legacy_capture_reasons_are_counted_without_repair_or_reclassification_writes(self):
        self.check_case('''
            cursor('empty',capture_pending=True,capture_error='ValueError: native transcript path unavailable')
            cursor('landing',capture_pending=True,capture_error='WriteError: 착지 미정')
            cursor('fork',capture_pending=True,capture_error='ValueError: Codex history identity mismatch')
            cursor('prefix',capture_pending=True,capture_error='ValueError: native round identity prefix changed')
            cursor('tail',capture_pending=True)
            before=files()
            with patch.object(conversation_capture,'locate_transcript',return_value=None), \\
                 patch.object(conversation_state,'save_state',side_effect=AssertionError('report must not save')):
                result=report()
            assert result['ok'],result
            counts=result['integration']
            assert counts['capture_failure_phases']=={'awaiting_native':1,'landing':1,'read':1,'replay':1},counts
            assert counts['capture_recovery_states']=={'awaiting_input':1,'action_required':1,'retryable':2,'pending':1},counts
            assert files()==before
            assert all(i['capture_recovery']['next_action'] for i in counts['items'])
        ''')

    def test_recorded_exit_success_empty_selection_and_dispositions_are_distinct(self):
        self.check_case('''
            rows=[]
            triggers=[None,'manual','scheduled','user_request','stop_hook','unknown']
            for n,trigger in enumerate(triggers):
                plan={'kind':'plan','rid':'p'+str(n),'work_context':'daily','at':AT}
                if trigger is not None: plan['invocation']=trigger
                rows += [plan,{'kind':'run','rid':'r'+str(n),'manifest':plan['rid'],'at':AT,
                    'selected':0 if n==1 else 1,'returncode':0,'ok':n in (1,2),
                    'state':'complete' if n in (1,2) else 'incomplete',
                    'recheck_outcomes':{'removed':{'status':'complete','reason':'basis removed'},
                        'gone':{'status':'complete','reason':'node gone'},
                        'dangling':{'status':'complete','reason':'basis dangling'},
                        'held':{'status':'complete','reason':'escalated to the user'}}}]
            rows += [{'kind':'plan','rid':'legacy-stop','work_context':'stop:W1','at':AT},
                     {'kind':'run','rid':'last','manifest':'legacy-stop','at':AT,'selected':1,'returncode':1,'ok':False},
                     {'kind':'plan','rid':'unfinished','work_context':'daily','at':AT}]
            out=S._runs(rows,S._time(START),S._time(END))
            assert out['by_invocation']=={'unknown':2,'manual':1,'scheduled':1,'user_request':1,
                                          'stop_hook':1,'legacy_stop_context':1},out
            assert out['native_exit_zero']==6 and out['recorded_nonempty_complete']==1,out
            assert out['empty_selection']==1 and out['unfinished_plan_ids']==['unfinished'],out
            assert out['items'][0]['engine_rev'] is None,out
            assert out['items'][0]['queues']['recheck']=={
                'basis_removed':1,'node_gone':1,'basis_dangling':1,'escalated':1},out
        ''')

    def test_recheck_history_separates_baselines_carry_and_direct_judgments(self):
        self.check_case('''
            from osk import rechecks
            # A version a recheck made is carried as updated (#177): still a carry, not a direct judgment.
            values=[('bound',rechecks.BASELINE),('bound',None),('unchanged',rechecks.CARRIED),
                    ('unchanged',None),('updated',None),('updated',rechecks.CARRIED)]
            rows=[{'rid':str(n),'at':AT,'result':result,'reason':reason}
                  for n,(result,reason) in enumerate(values)]
            # Evidence a rename only respelled was not judged either.
            judged=[('unchanged',rechecks.CARRIED),('unchanged','wording'),('changed','scope')]
            rows += [{'rid':'c'+str(n),'kind':'claim','at':AT,'result':result,'reason':reason}
                     for n,(result,reason) in enumerate(judged)]
            rows += [{'rid':'unclocked','result':'updated'},
                     {'rid':'boundary','result':'updated','at':END}]
            out=S._recheck_history(rows,S._time(START),S._time(END))
            assert out['by_category']=={'baseline':1,'binding':1,'carried':3,'claim_unchanged':1,'claim_changed':1,
                                       'explicit_unchanged':1,'explicit_updated':1},out
            assert out['records']==9 and out['outside_window']==1,out
            assert out['unknown_time']==['unclocked'],out
        ''')

    def test_eviction_reports_real_review_settlement_and_completion_separately(self):
        self.check_case('''
            from osk import evictions
            saved=write.create_node(VAULT, 'Retained','retained','A reusable claim.','test',space='00_Scope/W1')
            assert saved['ok'],saved
            cases={'node':'node','merged':'merged','discarded':'discarded','deferred':'deferred',
                   'unreviewed':None,'settled_unreviewed':None,'settled_deferred':'deferred'}
            with patch.object(core,'now_iso',return_value=AT):
                jobs={}
                for name in cases:
                    row=evictions.record_evict(VAULT, 'W1','test','Anonymous source '+name)
                    jobs[name]={'key':'eviction:'+row['rid'],'of':row['rid'],
                                'scope':row['scope'],'text':row['text']}
                plan=core.ledger_append(growth_ledger.ledger_path(VAULT),{'kind':'plan','candidates':[],
                    'scope_jobs':[],'eviction_jobs':list(jobs.values())})
                evictions.settle(VAULT, jobs['settled_unreviewed']['of'],'merged',target='Retained')
                evictions.settle(VAULT, jobs['settled_deferred']['of'],'node',target='Retained')
                reviews=[]
                for name,outcome in cases.items():
                    if outcome is None: continue
                    entry={'key':jobs[name]['key'],'outcome':outcome,'reason':'Fixture review decision.'}
                    if outcome in ('node','merged'): entry['target']='Retained'
                    reviews.append(entry)
                done=growth_reviews.checkpoint(VAULT, {'osk_reviews':{'manifest':plan['rid'],'domain':[],
                                       'scope':[],'eviction':reviews}})
                assert done['ok'],done
                outcomes={job['key']:growth_plan.eviction_status(VAULT, job) for job in jobs.values()}
                core.ledger_append(growth_ledger.ledger_path(VAULT),{'kind':'run','manifest':plan['rid'],
                                   'selected':len(jobs),'ok':False,'eviction_outcomes':outcomes})
            with patch.object(core,'now_iso',return_value=END):
                core.ledger_append(growth_ledger.ledger_path(VAULT),{'kind':'run','manifest':plan['rid'],
                                   'selected':len(jobs),'ok':False,'eviction_outcomes':outcomes})
            before=files()
            result=report()
            assert result['ok'],result
            runs=result['runs']
            assert runs['runs']==1 and runs['outside_window']==1,runs
            assert runs['items'][0]['queues']['eviction']=={
                'by_status':{'complete':3,'pending':4},
                'by_review':{'node':1,'merged':1,'discarded':1,'deferred':2,'unreviewed':2},
                'by_settlement':{'node':2,'merged':2,'discarded':1,'unsettled':2}},runs
            assert before==files(),'eviction report changed evidence'
        ''')

    def test_cursor_enumeration_failure_is_unavailable_not_empty(self):
        self.check_case('''
            empty=report()
            assert empty['ok'] and empty['integration']['conversations']==0,empty
            path,state=cursor('a',1,reviews=[{'through':'fixed','at':AT,'outcome':'no_value','receipts':[]}])
            before=files()
            def deny_listing(original):
                def read(directory):
                    if Path(directory)==path.parent:
                        raise PermissionError(13,'fixture directory listing denied',str(directory))
                    return original(directory)
                return read
            # Exercise the OS boundary: glob suppresses scandir errors, while
            # an explicit directory read must propagate them on every platform.
            with patch.object(os,'scandir',side_effect=deny_listing(os.scandir)), \
                 patch.object(os,'listdir',side_effect=deny_listing(os.listdir)):
                assert json.loads(path.read_text(encoding='utf-8'))==state
                result=report()
            assert not result['ok'] and result['integration'] is None,result
            assert result['reviews'] is None and result['preservation'] is None,result
            assert any(e['section']=='integration' and 'PermissionError' in e['error']
                       for e in result['errors']),result
            assert before==files(),'failed report changed evidence'
        ''')

    @unittest.skipUnless(os.name=='posix' and os.geteuid()!=0,
                         'requires unprivileged POSIX directory permissions')
    def test_cursor_directory_search_without_list_permission_fails_cli(self):
        self.check_case('''
            import subprocess
            path,state=cursor('a',1)
            before=files()
            original_mode=path.parent.stat().st_mode
            try:
                path.parent.chmod(0o111)
                assert json.loads(path.read_text(encoding='utf-8'))==state
                try: os.listdir(path.parent)
                except PermissionError: pass
                else: raise AssertionError('filesystem did not deny directory listing')
                result=report()
                assert not result['ok'] and result['integration'] is None,result
                proc=subprocess.run([sys.executable,'-B','-m','osk.cli','growth','status'],
                                    capture_output=True,text=True,encoding='utf-8')
                assert proc.returncode==1,(proc.stdout,proc.stderr)
                output=json.loads(proc.stdout)
                assert output['integration'] is None and output['reviews'] is None,output
                assert output['preservation'] is None,output
            finally:
                path.parent.chmod(original_mode)
            assert before==files(),'permission failure changed evidence'
        ''')

    def test_read_only_repeatable_report_and_real_cli(self):
        self.check_case('''
            import subprocess
            cursor('a',1,reviews=[{'through':'frozen','at':AT,'outcome':'no_value','receipts':[]}])
            before=files()
            with patch.object(conversation_capture,'status',side_effect=AssertionError('status writes repairs')), \
                 patch.object(conversation_state,'save_state',side_effect=AssertionError('unexpected write')), \
                 patch.object(growth_plan,'plan',side_effect=AssertionError('report selected work')), \
                 patch.object(core,'ledger_append',side_effect=AssertionError('unexpected ledger write')):
                first,second=report(),report()
            assert first['ok'],first
            assert first['reviews']['outcomes']=={'no_value':1},first
            first.pop('observation'); second.pop('observation')
            assert first==second
            assert before==files(),'report changed files or mtimes'
            proc=subprocess.run([sys.executable,'-B','-m','osk.cli','growth','status','--since',START,'--until',END],
                                capture_output=True,text=True,encoding='utf-8')
            assert proc.returncode==0,(proc.stdout,proc.stderr)
            assert json.loads(proc.stdout)['integration']['captured_rounds']==1,proc.stdout
            assert before==files(),'CLI changed files or mtimes'
        ''')

    def test_preservation_reports_structure_not_placement(self):
        self.check_case('''
            from osk import distillation
            source=write.create_node(VAULT, 'Source','source','Reusable source claim.','test',space='00_Scope/W1')
            result=distillation.create_node(VAULT, {'key':'fixed','sources':[source['id']],'hub':'W1'},
                title='Retained',summary='retained',body='A durable claim.',drafter='test',space='00_Scope/W1')
            assert result['distillation']['status']=='complete',result
            receipt=distillation.status(VAULT,'fixed')     # 검토가 저장하는 영수증은 작업 기록의 온전한 판이다
            cursor('a',1,1,reviews=[{'through':'frozen','at':AT,'outcome':'preserved','receipts':[receipt,receipt]}])
            good=report()['preservation']
            assert good['receipt_versions']==1 and good['structure']=={'intact':1},good
            # A hub that stops linking the target is organization's to fix, not a lost preservation.
            hub=VAULT.root/'00_Scope/W1/W1.md'
            before=hub.read_text(encoding='utf-8')
            after=before.replace('[[Retained]]','').replace('[['+result['id']+']]','')
            assert before!=after,before
            hub.write_text(after,encoding='utf-8')
            unlinked=report()
            assert unlinked['ok'] and unlinked['preservation']['structure']=={'intact':1},unlinked
            hub.write_text(before,encoding='utf-8')
            dropped=write.update_node(VAULT, result['id'],remove_edges={'derived-from':source['id']},expect_hash=result['new_hash'])
            assert dropped['ok'],dropped
            broken=report()
            proof=broken['preservation']
            assert proof['structure']=={'broken':1},proof
            assert proof['items'][0]['structure']=='target no longer cites its source',proof
            assert broken['reviews']['outcomes']=={'preserved':1},broken
        ''')

    def test_preservation_reads_each_record_folder_once(self):
        # 영수증마다 인용 기록의 자리를 새로 찾으면 좌표 하나에 기록 디렉터리를 통째로 세 번 훑었다 —
        # 실 vault(영수증 1,224·기록 283)에서 `growth status`가 21~31분 걸렸다.
        self.check_case('''
            from osk import distillation, naming, raw
            cited=raw.append_rounds(VAULT,'status-test','observed',
                                    [{'user':'q'+str(i),'agent':'a'+str(i)} for i in range(3)],'00_Scope/W1')
            receipts=[]
            for i in range(3):
                out=distillation.create_node(VAULT,{'key':'k'+str(i),'sources':[cited['round_refs'][i]],'hub':'W1'},
                    title='Kept '+str(i),summary='kept',
                    body='Durable claim '+str(i)+'.'+chr(10)*2+'# 관측'+chr(10)*2+'- 2026-10-01 · `observed#1–3` — seen',
                    drafter='test',space='00_Scope/W1')
                assert out['distillation']['status']=='complete',out
                receipts.append(distillation.status(VAULT,'k'+str(i)))
            idx=growth_plan.node_index(VAULT)
            listed=[]
            real=naming.Listing.__init__
            def spy(self,d):
                listed.append(d)
                real(self,d)
            with patch.object(naming.Listing,'__init__',spy):
                one=S._preservation(VAULT,receipts[:1],idx)
                single=list(listed)
                listed.clear()
                every=S._preservation(VAULT,receipts,idx)
            assert one['structure']=={'intact':1} and every['structure']=={'intact':3},(one,every)
            assert sorted(map(str,listed))==sorted(map(str,single)),(single,listed)
            assert len(set(listed))==len(listed),listed
        ''')

    def test_corrupt_state_and_ledger_are_unavailable_not_zero(self):
        self.check_case('''
            path,state=cursor('a',1)
            state['root']='another vault'
            path.write_text(json.dumps(state),encoding='utf-8')
            damaged=report()
            assert not damaged['ok'] and damaged['integration'] is None,damaged
            assert damaged['reviews'] is None and damaged['preservation'] is None,damaged
            path.unlink()
            growth_ledger.ledger_path(VAULT).parent.mkdir(parents=True,exist_ok=True)
            growth_ledger.ledger_path(VAULT).write_text('not json'+chr(10),encoding='utf-8')
            damaged=report()
            assert not damaged['ok'] and damaged['runs'] is None,damaged
        ''')

    def test_timezone_bounds_and_undated_evidence(self):
        self.check_case('''
            for kwargs in ({'since':'2026-10-01'},{'since':END,'until':START}):
                try: S.report(VAULT, **kwargs)
                except ValueError: pass
                else: raise AssertionError(kwargs)
            out=S._window([{'rid':'equal','at':'2026-09-30T15:00:00Z'},
                           {'rid':'end','at':END},{'rid':'unknown','at':'not a time'}],
                          S._time(START),S._time(END))
            assert [x['rid'] for x in out['rows']]==['equal'],out
            assert out['outside_window']==1 and out['unknown_time']==['unknown'],out
        ''')

    def test_runtime_observer_and_mcp_version_are_not_conflated(self):
        self.check_case('''
            from osk import epoch, harness, response_growth
            with patch.object(response_growth,'doctor',return_value={'verdict':{'mode':'foreground','reason':'login required'}}) as doctor:
                out=S.report(VAULT, since=START,until=END,preflight=True)
            assert out['ok'],out
            expected_forks=len(harness.fork_names())
            assert doctor.call_count==expected_forks,doctor.call_count
            assert len(out['runtime']['cli_preflight'])==expected_forks,out
            assert out['runtime']['mcp'].startswith('not_observed'),out
            import mcp_server as M
            with patch.object(epoch,'loaded',return_value='old'),patch.object(epoch,'on_disk',return_value='new'):
                current=M._engine_state()
            assert current['engine_rev']=='old' and current['engine_disk_rev']=='new' and current['engine_stale'] is True,current
            assert S._time(current['engine_observed_at']).tzinfo is not None
            with patch.object(epoch,'on_disk',side_effect=epoch.EpochError('cannot read engine')):
                unknown=M._engine_state()
                broken=report()
            assert unknown['engine_stale'] is None and unknown['engine_disk_rev'] is None,unknown
            assert not broken['ok'] and broken['runtime'] is None,broken
        ''')

    def test_actual_run_records_explicit_invocation_and_loaded_engine(self):
        self.check_case('''
            import subprocess
            from osk import epoch
            result=write.create_node(VAULT, 'Evidence','evidence','Reusable observation.','test',space='00_Scope/W1')
            assert result['ok'],result
            command_file=VAULT.root/'command.json'
            command_file.write_text(json.dumps([sys.executable,'-B','-c','import sys;sys.stdin.read()']),encoding='utf-8')
            proc=subprocess.run([sys.executable,'-B','-m','osk.cli','growth','run',
                                 '--command-file',str(command_file),'--invocation','user_request','--limit','1'],
                                capture_output=True,text=True,encoding='utf-8',timeout=30)
            assert proc.returncode==1,(proc.stdout,proc.stderr)
            assert json.loads(proc.stdout)['state']=='incomplete',proc.stdout
            plan=[r for r in growth_ledger.ledger_records(VAULT) if r['kind']=='plan'][-1]
            assert plan['invocation']=='user_request' and plan['work_context']=='daily',plan
            assert plan['engine_rev']==epoch.loaded(),plan
            with patch.object(worker_process,'check_command',side_effect=AssertionError('launched invalid invocation')):
                try: growth.run(VAULT, ['worker'],invocation='invented')
                except ValueError: pass
                else: raise AssertionError('invalid invocation accepted')
        ''')

    def test_response_worker_records_hook_entry_without_claiming_user_intent(self):
        self.check_case('''
            from osk import response_growth
            source={'harness':'claude','conversation_id':'a','cwd':str(VAULT.root),
                    'transcript_path':'fixture','active':False}
            job={'harness':'claude','conversation_id':'a'}
            with patch.object(response_growth,'command',return_value=['worker']), \
                 patch.object(response_growth,'profile',return_value=source), \
                 patch.object(growth,'run',return_value={'ok':False}) as run:
                response_growth.run(VAULT, source,job,'worker')
            assert run.call_args.kwargs['invocation']=='stop_hook',run.call_args
            assert run.call_args.kwargs['scope_job']==job,run.call_args
        ''')

    def test_growth_ledger_strips_bulk_payloads_and_reports_size_in_doctor(self):
        self.check_case('''
            import importlib.util
            from osk import cli, doctor, rechecks
            job = {
                'key': 'scope:claude:c1:t1', 'harness': 'claude', 'conversation_id': 'c1',
                'session': 'demo', 'through': 't1', 'reviewed_rounds': 0, 'repair_pending': {},
                'prompt': 'X' * 4000, 'text': 'Y' * 4000,
                'last_review': {'outcome': 'deferred', 'reason': 'Z' * 2000, 'through': 't0'},
            }
            catchup = {'ok': True, 'jobs': [job], 'remaining': 0, 'errors': [], 'captures': []}
            lean_plan = growth._ledger_plan({'scope_jobs': [job], 'candidates': []})
            saved_job = lean_plan['scope_jobs'][0]
            assert not ({'prompt', 'text', 'last_review'} & set(saved_job)), saved_job
            assert saved_job['harness'] == 'claude' and saved_job['through'] == 't1', saved_job
            assert job['prompt'] == 'X' * 4000  # in-memory job for prompt() stays intact
            lean_cap = growth._ledger_capture(catchup)
            assert 'jobs' not in lean_cap and lean_cap['job_keys'] == ['scope:claude:c1:t1'], lean_cap
            # _recheck_note reads growth.jsonl once instead of three times (#319).
            hook_path = Path(growth.__file__).resolve().parents[1] / 'scripts' / 'hooks' / 'claude_session_start.py'
            spec = importlib.util.spec_from_file_location('hook_start_319', hook_path)
            hook = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(hook)
            with patch.object(growth_ledger, 'ledger_records', wraps=growth_ledger.ledger_records) as reads, \
                    patch.object(rechecks, 'startup_counts', wraps=rechecks.startup_counts) as scans:
                hook._recheck_note(VAULT, rechecks)
            assert reads.call_count == 1, reads.call_count
            assert scans.call_count == 1, scans.call_count
            # doctor --vault reports ledger sizes and read timings.
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', **lean_plan})
            items = doctor._vault_items(VAULT, cli.published_tools)
            stats = next((i for i in items if i['check'] == 'Ledger size'), None)
            assert stats and stats['level'] == 'info' and 'growth.jsonl' in stats['detail'], stats
            # Concurrent completion of Domain B while applying Domain A must not be overwritten
            # by a deferred review in the same batch (PR #429 review).
            for title in ('DomA', 'DomB'):
                assert write.create_node(VAULT, title, title, f'Body for {title}', 'test', space='00_Scope/W1')['ok']
            idx = growth_plan.node_index(VAULT)
            cands = []
            for t in ('DomA', 'DomB'):
                snap = growth_plan._snapshot(VAULT, idx, t)
                cands.append({'key': growth_plan._key([snap]), 'sources': [snap], 'domains': []})
            key_a, key_b = cands[0]['key'], cands[1]['key']
            plan = core.ledger_append(growth_ledger.ledger_path(VAULT),
                                      {'kind': 'plan', 'candidates': cands, 'scope_jobs': [], 'organization_jobs': []})
            orig_lock = core.mutation_lock
            releases = []
            from contextlib import contextmanager
            @contextmanager
            def interleave_lock(v):
                with orig_lock(v):
                    yield
                releases.append(1)
                if len(releases) == 1:
                    # Simulate another process completing key_b after key_a releases mutation_lock.
                    core.ledger_append(growth_ledger.ledger_path(v), {
                        'kind': 'review', 'key': key_b, 'manifest': plan['rid'],
                        'candidate': cands[1], 'outcome': 'no_value', 'target': None,
                        'reason': 'completed concurrently', 'distillation': None})
            reviews = {'domain': [
                {'key': key_a, 'outcome': 'no_value', 'reason': 'first'},
                {'key': key_b, 'outcome': 'deferred', 'reason': 'stale deferral'},
            ], 'scope': [], 'organization': [], 'eviction': [], 'recheck': []}
            with patch.object(core, 'mutation_lock', side_effect=interleave_lock):
                applied = growth_reviews._apply_reviews(VAULT, reviews, {'manifest': plan['rid']})
            assert applied['domain'] == {key_a: 'recorded', key_b: 'already_complete'}, applied
            latest_b = growth_ledger.latest_report(growth_ledger.ledger_records(VAULT), key_b, 'key')
            assert latest_b and latest_b['outcome'] == 'no_value', latest_b
        ''')

    def test_worker_metrics_parses_codex_and_claude_and_aggregates_in_status(self):
        self.check_case('''
            import subprocess
            from osk import raw, worker_metrics
            # Set up a node with one cross-record fork duplicate observation line to test duplicate_turn_observations.
            uid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
            usha = core.sha256_bytes(b'dup metric question')
            p_a = raw.record_path(VAULT, None, 'claude-11111111' + '0' * 24)
            p_b = raw.record_path(VAULT, None, 'claude-22222222' + '0' * 24)
            raw.write_raw(VAULT, p_a, raw.round_block(1, 'dup metric question', 'a', cited={
                'harness': 'claude', 'conversation': 'ca', 'turn': uid, 'user_by': 'engine',
                'user_sha256': usha, 'turn_date': '2026-11-10'}))
            raw.write_raw(VAULT, p_b, raw.round_block(1, 'dup metric question', 'b', cited={
                'harness': 'claude', 'conversation': 'cb', 'turn': uid, 'user_by': 'engine',
                'user_sha256': usha, 'turn_date': '2026-11-10'}))
            recs = raw.Records(VAULT)
            ca, cb = raw.coordinate(VAULT, p_a, 1, recs), raw.coordinate(VAULT, p_b, 1, recs)
            res_n = write.create_node(VAULT, 'MetricDup', 'dup',
                                      f'Claim.\\n\\n# 관측\\n\\n- 2026-11-10 · `{ca}` — one\\n- 2026-11-10 · `{cb}` — two',
                                      'gpt-6-astra', space='00_Scope/W1')
            assert res_n['ok'], res_n

            # 1) Codex stdout.txt fixture
            codex_out = VAULT.root / 'codex_stdout.txt'
            def cx_call(tool, args, res_obj):
                return {'type': 'item.completed', 'item': {
                    'type': 'mcp_tool_call', 'tool': tool, 'arguments': args, 'status': 'completed',
                    'result': {'content': [{'type': 'text', 'text': json.dumps(res_obj, ensure_ascii=False)}]}}}
            codex_events = [
                {'type': 'thread.started', 'thread_id': '019a0000-0000-7000-8000-000000000001'},
                # t1 read truncated and cited without re-read -> counted in cited_truncated_turns
                cx_call('read_cited', {'ref': 'native:claude:c1:t1'}, {'ok': True, 'ref': 'native:claude:c1:t1', 'turn': 't1', 'truncated': True}),
                cx_call('cite_round', {'conversation': 'claude/c1', 'turn': 't1'}, {'ok': True, 'round_ref': '_cited/.records/r1.txt#1', 'turn': 't1', 'reused': True}),
                # Same round_ref cited again in same run -> reused_citations=2, reused_preexisting=1
                cx_call('cite_round', {'conversation': 'claude/c1', 'turn': 't1'}, {'ok': True, 'round_ref': '_cited/.records/r1.txt#1', 'turn': 't1', 'reused': True}),
                # t2 read truncated, THEN re-read untruncated, THEN cited -> NOT counted as truncated!
                cx_call('read_cited', {'ref': 'native:claude:c1:t2'}, {'ok': True, 'ref': 'native:claude:c1:t2', 'turn': 't2', 'truncated': True}),
                cx_call('read_cited', {'ref': 'native:claude:c1:t2', 'view': 'full'}, {'ok': True, 'ref': 'native:claude:c1:t2', 'turn': 't2', 'truncated': False}),
                cx_call('cite_round', {'conversation': 'claude/c1', 'turn': 't2'}, {'ok': True, 'round_ref': '_cited/.records/r1.txt#2', 'turn': 't2', 'reused': False}),
                # Cite refusals
                cx_call('cite_round', {'conversation': 'claude/c1', 'turn': 't3'}, {'ok': False, 'violations': ['this turn has no user words and no earlier user turn']}),
                cx_call('cite_round', {'conversation': 'claude/c1', 'turn': 't4'}, {'ok': False, 'violations': ['2 turns match; narrow by quote or turn']}),
                # Wrong hash kind (Stage 1 refusal) vs real node change refusal (NOT counted)
                cx_call('update_node', {'name': 'MetricDup', 'distill': {'sources': [{'ref': '_cited/.records/r1.txt#1', 'hash': 'bad'}]}},
                        {'ok': False, 'violations': ['hash does not match the cited round; pass the round_ref alone']}),
                cx_call('update_node', {'name': 'MetricDup', 'distill': {'sources': [{'ref': 'OSK-2026-0001', 'hash': 'old'}]}},
                        {'ok': False, 'violations': ['source changed since selection; pending']}),
                # Successful write with date adjustments, title_date_note, and written path containing fork dup
                cx_call('create_node', {'title': 'MetricDup'}, {
                    'ok': True, 'path': res_n['path'],
                    'observation_dates_adjusted': [{'coordinate': ca, 'was': '2026-12-01', 'fixed': '2026-11-10'}],
                    'title_date_note': '제목에 실행일이 들어 있습니다.'}),
            ]
            codex_out.write_text(chr(10).join(json.dumps(e, ensure_ascii=False) for e in codex_events) + chr(10), encoding='utf-8')
            cm = worker_metrics.measure(VAULT, [codex_out])
            assert cm == {
                'wrong_hash_kind': 1, 'observation_dates_adjusted': 1, 'title_date_notes': 1,
                'cite_refusals': {'ambiguous_turn': 1, 'no_user_words': 1},
                'cited_truncated_turns': 1, 'reused_citations': 2, 'reused_preexisting': 1,
                'duplicate_turn_observations': 1,
            }, cm

            # 2) Claude stdout.txt fixture
            claude_out = VAULT.root / 'claude_stdout.txt'
            claude_events = [
                {'type': 'system', 'subtype': 'init'},
                {'type': 'assistant', 'message': {'content': [
                    {'type': 'tool_use', 'id': 'tu1', 'name': 'mcp__osk-system__read_cited', 'input': {'conversation': 'claude/c2', 'through': 's'}},
                    {'type': 'tool_use', 'id': 'tu2', 'name': 'mcp__osk-system__cite_round', 'input': {'conversation': 'claude/c2', 'turn': 't9'}},
                    {'type': 'tool_use', 'id': 'tu3', 'name': 'mcp__osk-system__update_node', 'input': {'distill': {'sources': ['native:claude:c2:t9']}}},
                ]}},
                {'type': 'user', 'message': {'content': [
                    {'type': 'tool_result', 'tool_use_id': 'tu1', 'content': [{'type': 'text', 'text': json.dumps(
                        {'ok': True, 'turns': [{'ref': 'native:claude:c2:t9', 'turn': 't9', 'truncated': True}]})}]},
                    {'type': 'tool_result', 'tool_use_id': 'tu2', 'content': [{'type': 'text', 'text': json.dumps(
                        {'ok': True, 'round_ref': '_cited/.records/r2.txt#1', 'turn': 't9', 'reused': False})}]},
                    {'type': 'tool_result', 'tool_use_id': 'tu3', 'content': [{'type': 'text', 'text': json.dumps(
                        {'ok': False, 'violations': ['source must resolve to a Scope/Domain node or exact raw round']})}]},
                ]}},
            ]
            claude_out.write_text(chr(10).join(json.dumps(e, ensure_ascii=False) for e in claude_events) + chr(10), encoding='utf-8')
            clm = worker_metrics.measure(VAULT, [claude_out])
            assert clm == {
                'wrong_hash_kind': 1, 'observation_dates_adjusted': 0, 'title_date_notes': 0,
                'cite_refusals': {}, 'cited_truncated_turns': 1, 'reused_citations': 0,
                'reused_preexisting': 0, 'duplicate_turn_observations': 0,
            }, clm

            # 2b) Antigravity agy stream-json fixture (PR #453 R2 Thread 3 + #451 bare conversation & new native error)
            agy_out = VAULT.root / 'agy_stdout.txt'
            def ag_step(idx, tool, args, res_obj, *, state='DONE'):
                return {'event': 'step_update', 'step_update': {
                    'step_index': idx, 'state': state, 'step_type': 'tool', 'tool_name': 'call_mcp_tool',
                    'tool_info': {'name': 'call_mcp_tool', 'parameters': {
                        'ServerName': 'osk-system', 'ToolName': tool, 'Arguments': args},
                        'output': json.dumps(res_obj, ensure_ascii=False)}}}
            agy_events = [
                {'event': 'init', 'init': {'permission_mode': 'request-review'}},
                # ACTIVE step must not be double-counted alongside DONE.
                ag_step(1, 'read_cited', {'ref': 'native:antigravity:a1:0'}, {'ok': True, 'ref': 'native:antigravity:a1:0', 'turn': '0', 'truncated': True}, state='ACTIVE'),
                ag_step(1, 'read_cited', {'ref': 'native:antigravity:a1:0'}, {'ok': True, 'ref': 'native:antigravity:a1:0', 'turn': '0', 'truncated': True}),
                # Bare conversation_id (PR #451) must still correlate with read_cited truncation!
                ag_step(2, 'cite_round', {'conversation': 'a1', 'turn': '0'}, {'ok': True, 'round_ref': '_cited/.records/r3.txt#1', 'turn': '0', 'reused': False}),
                # PR #451 new native:... error message must count as wrong_hash_kind!
                ag_step(3, 'update_node', {'distill': {'sources': ['native:antigravity:a1:0']}},
                        {'ok': False, 'violations': ['sources[0]: native:... 원시 턴은 먼저 cite_round로 인용한 뒤 반환된 round_ref를 넣어라']}),
                ag_step(4, 'create_node', {'title': 'AgNode'}, {'ok': True, 'path': res_n['path'],
                        'observation_dates_adjusted': [{'coordinate': ca, 'was': '2026-12-01', 'fixed': '2026-11-10'}],
                        'title_date_note': '제목에 실행일'}),
                {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{}'}},
            ]
            agy_out.write_text(chr(10).join(json.dumps(e, ensure_ascii=False) for e in agy_events) + chr(10), encoding='utf-8')
            agm = worker_metrics.measure(VAULT, [agy_out])
            assert agm == {
                'wrong_hash_kind': 1, 'observation_dates_adjusted': 1, 'title_date_notes': 1,
                'cite_refusals': {}, 'cited_truncated_turns': 1, 'reused_citations': 0,
                'reused_preexisting': 0, 'duplicate_turn_observations': 1,
            }, agm

            # 2c) Genuine 0-issue recognized stream vs unobservable/unsupported output format.
            zero_out = VAULT.root / 'agy_zero.txt'
            zero_out.write_text(
                json.dumps({'event': 'init', 'init': {'permission_mode': 'request-review'}}) + chr(10) +
                json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{}'}}) + chr(10),
                encoding='utf-8')
            zm = worker_metrics.measure(VAULT, [zero_out])
            assert zm == {
                'wrong_hash_kind': 0, 'observation_dates_adjusted': 0, 'title_date_notes': 0,
                'cite_refusals': {}, 'cited_truncated_turns': 0, 'reused_citations': 0,
                'reused_preexisting': 0, 'duplicate_turn_observations': 0,
            }, zm
            plain_out = VAULT.root / 'unknown_stdout.txt'
            plain_out.write_text('not a supported provider stream' + chr(10), encoding='utf-8')
            um = worker_metrics.measure(VAULT, [plain_out])
            assert um.get('measured') is False, um
            empty_out = VAULT.root / 'empty_stdout.txt'
            empty_out.write_text('', encoding='utf-8')
            assert worker_metrics.measure(VAULT, [empty_out]).get('measured') is False

            # 3) growth_status._runs aggregates metrics_by_provider across providers and excludes unmeasured runs
            rows = [
                {'kind': 'plan', 'rid': 'p1', 'at': '2026-11-10T01:00:00+09:00', 'invocation': 'scheduled', 'work_context': 'daily'},
                {'kind': 'run', 'rid': 'r1', 'manifest': 'p1', 'at': '2026-11-10T01:01:00+09:00', 'ok': True, 'selected': 1, 'returncode': 0, 'provider': 'codex', 'metrics': cm},
                {'kind': 'plan', 'rid': 'p2', 'at': '2026-11-10T02:00:00+09:00', 'invocation': 'scheduled', 'work_context': 'daily'},
                {'kind': 'run', 'rid': 'r2', 'manifest': 'p2', 'at': '2026-11-10T02:01:00+09:00', 'ok': True, 'selected': 1, 'returncode': 0, 'provider': 'claude', 'metrics': clm},
                {'kind': 'plan', 'rid': 'p3', 'at': '2026-11-10T03:00:00+09:00', 'invocation': 'stop_hook', 'work_context': 'stop:W1'},
                {'kind': 'run', 'rid': 'r3', 'manifest': 'p3', 'at': '2026-11-10T03:01:00+09:00', 'ok': True, 'selected': 1, 'returncode': 0, 'provider': 'antigravity', 'metrics': agm},
                {'kind': 'plan', 'rid': 'p4', 'at': '2026-11-10T04:00:00+09:00', 'invocation': 'stop_hook', 'work_context': 'stop:W1'},
                {'kind': 'run', 'rid': 'r4', 'manifest': 'p4', 'at': '2026-11-10T04:01:00+09:00', 'ok': True, 'selected': 1, 'returncode': 0, 'provider': 'antigravity', 'metrics': zm},
                {'kind': 'plan', 'rid': 'p5', 'at': '2026-11-10T05:00:00+09:00', 'invocation': 'manual', 'work_context': 'daily'},
                {'kind': 'run', 'rid': 'r5', 'manifest': 'p5', 'at': '2026-11-10T05:01:00+09:00', 'ok': True, 'selected': 1, 'returncode': 0, 'provider': None, 'metrics': um},
            ]
            runs_rep = S._runs(rows, S._time('2026-11-10T00:00:00+09:00'), S._time('2026-11-11T00:00:00+09:00'))
            assert runs_rep['metrics_by_provider']['codex']['runs'] == 1
            assert runs_rep['metrics_by_provider']['codex']['cited_truncated_turns'] == 1
            assert runs_rep['metrics_by_provider']['codex']['cite_refusals'] == {'ambiguous_turn': 1, 'no_user_words': 1}
            assert runs_rep['metrics_by_provider']['claude']['wrong_hash_kind'] == 1
            assert runs_rep['metrics_by_provider']['antigravity']['runs'] == 2
            assert runs_rep['metrics_by_provider']['antigravity']['wrong_hash_kind'] == 1
            assert runs_rep['metrics_by_provider']['antigravity']['cited_truncated_turns'] == 1
            assert 'unknown' not in runs_rep['metrics_by_provider'], runs_rep['metrics_by_provider']
            assert runs_rep['items'][0]['metrics'] == cm

            # 4) Actual growth.run records explicit unmeasured `metrics` for unsupported empty stdout
            command_file = VAULT.root / 'metrics_cmd.json'
            command_file.write_text(json.dumps([sys.executable, '-B', '-c', 'import sys;sys.stdin.read()']), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'run',
                                   '--command-file', str(command_file), '--invocation', 'manual', '--limit', '1'],
                                  capture_output=True, text=True, encoding='utf-8', timeout=30)
            assert proc.returncode == 1, (proc.stdout, proc.stderr)
            last_run = [r for r in growth_ledger.ledger_records(VAULT) if r.get('kind') == 'run'][-1]
            assert isinstance(last_run.get('metrics'), dict) and last_run['metrics'].get('measured') is False, last_run
        ''')


if __name__ == '__main__':
    unittest.main()
