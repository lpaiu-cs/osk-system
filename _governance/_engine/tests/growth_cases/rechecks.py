"""성장 실행의 수트의 한 갈래: 근거 재검토와 근거 절 — 큐, 올림과 보류, 이행.

`tests/test_growth.py`의 `GrowthTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""

from growth_cases.support import CHAIN, GATE, LOOP, UPGRADE_CARRY, UPGRADE_NO_PAIR, on_every_system


class RecheckCases:
    def test_recheck_scans_read_raw_bodies_only_for_tracked_pairs(self):
        self.check_case("""
            from unittest.mock import patch
            from osk import rechecks
            node('Unrelated')
            node('A')
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            with patch.object(rechecks, '_read_bytes', wraps=rechecks._read_bytes) as reads:
                with core.mutation_lock(VAULT):
                    rechecks.ensure_baseline(VAULT, carry=True)
                stems = {c.args[0].stem for c in reads.call_args_list}
                assert {'A', 'B'} <= stems and 'Unrelated' not in stems, stems
                write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
                reads.reset_mock()
                items, _, _ = rechecks.classify(VAULT)
                assert [i['node'] for i in items] == ['B'], items
                assert rechecks.startup_counts(VAULT) == rechecks.StartupCounts(0, 1, 0, 0)
                assert not any(c.args[0].stem == 'Unrelated' for c in reads.call_args_list)
        """)

    def test_recheck_jobs_queue_in_daily_runs_and_fork_scope(self):
        self.check_case("""
            node('A')
            assert write.create_node(VAULT, 'B', 'b', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            assert not growth_plan.plan(VAULT, 3)['recheck_jobs']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            planned = growth_plan.plan(VAULT, 3)
            jobs = planned['recheck_jobs']
            assert [(j['node'], j['target']) for j in jobs] == [('B', '[[A]]')], jobs
            assert growth_plan.recheck_status(VAULT, jobs[0], graph.Index(VAULT))['status'] == 'pending'
            assert 'For recheck_jobs' in growth.prompt(VAULT, planned)
            assert [j['node'] for j in growth_plan._recheck_jobs(VAULT, graph.Index(VAULT), 'W1')] == ['B']
            assert not growth_plan._recheck_jobs(VAULT, graph.Index(VAULT), 'W2')   # a fork keeps to its scope
            assert not growth_ledger.daily_active(VAULT)
            manifest = register(planned)
            assert not growth_ledger.daily_active(VAULT), 'a plan is not completed work'
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'run','manifest':manifest['rid'],'ok':True})
            assert growth_ledger.daily_active(VAULT)
            write.update_node(VAULT, 'B', add_edges={'derived-from': 'A'})
            assert growth_plan.recheck_status(VAULT, jobs[0], graph.Index(VAULT))['status'] == 'pending', 'wiring is not a check'
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert growth_plan.recheck_status(VAULT, jobs[0], graph.Index(VAULT))['status'] == 'complete'
            assert not growth_plan.plan(VAULT, 3)['recheck_jobs']
        """)

    def test_latest_daily_result_controls_recheck_handoff(self):
        self.check_case("""
            from datetime import datetime, timedelta, timezone
            from unittest.mock import patch
            planned = register()
            assert not growth_ledger.daily_active(VAULT)
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'run','manifest':planned['rid'],'ok':True})
            assert growth_ledger.daily_active(VAULT)
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'plan','work_context':'stop:W1'})
            assert growth_ledger.daily_active(VAULT), 'Stop work must not replace daily health'
            latest = register()
            assert not growth_ledger.daily_active(VAULT), 'a newer unfinished plan supersedes old success'
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'run','manifest':latest['rid'],'ok':False})
            assert not growth_ledger.daily_active(VAULT), 'failed daily work must yield rechecks to forks'
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'run','manifest':latest['rid'],'ok':True})
            assert growth_ledger.daily_active(VAULT)
            rows = growth_ledger.ledger_records(VAULT)
            old = (datetime.now(timezone.utc)-timedelta(days=4)).isoformat()
            for row in rows:
                row['at'] = old
            with patch.object(growth_ledger,'ledger_records',return_value=rows):
                assert not growth_ledger.daily_active(VAULT), 'expired success does not suppress fallback'
        """)

    def test_daily_handoff_follows_the_days_recheck_queue(self):
        self.check_case("""
            # #301 / #306 D7: the fork takes rechecks over only when that day's recheck queue was not done —
            # no light batch got its turn, or one left a selected recheck neither closed nor deferred.
            from datetime import datetime, timezone
            day = datetime.now(timezone.utc).astimezone().date().isoformat()
            def batch(kind, run=None, rechecks=(), waiting=0, **daily):
                plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'work_context': 'daily',
                                                          'daily': {'day': day, 'kind': kind, **daily},
                                                          'recheck_jobs': [{'key': k} for k in rechecks],
                                                          'queued_not_selected': {'recheck_jobs': waiting}})
                if run is not None:
                    core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'run', 'manifest': plan['rid'], 'returncode': 0, **run})
                return plan
            def fresh():
                growth_ledger.ledger_path(VAULT).unlink(missing_ok=True)
            fresh()
            batch('scope', {'state': 'incomplete', 'ok': False, 'returncode': 1})
            assert not growth_ledger.daily_active(VAULT), 'the day stopped before any recheck batch'
            batch('light', {'state': 'incomplete', 'ok': False,
                            'recheck_outcomes': {'r1': {'status': 'complete'}}}, ['r1'])
            assert growth_ledger.daily_active(VAULT), 'a failed Scope batch and leftover organization do not hand rechecks over'
            batch('light', {'state': 'limited', 'ok': False}, ['r2'])
            assert growth_ledger.daily_active(VAULT), 'a limited batch is a wait — another provider ran it again'
            plan = batch('light', {'state': 'incomplete', 'ok': False,
                                   'recheck_outcomes': {'r3': {'status': 'pending'}}}, ['r3'])
            assert not growth_ledger.daily_active(VAULT), 'a selected recheck left open'
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'recheck_review', 'manifest': plan['rid'], 'key': 'r3',
                                               'outcome': 'deferred', 'reason': 'cannot judge yet'})
            assert growth_ledger.daily_active(VAULT), 'a deferral is a judgement'
            batch('light', {'state': 'incomplete', 'ok': False, 'returncode': 1,
                            'recheck_outcomes': {'r4': {'status': 'complete'}}}, ['r4'])
            assert not growth_ledger.daily_active(VAULT), 'a failed worker judged nothing'
            fresh()
            batch('light')
            assert growth_ledger.daily_status(VAULT)['ran'] and not growth_ledger.daily_active(VAULT), 'a plan without a result'
            # #312 review: other light work took the places, so no recheck was picked though some waited.
            fresh()
            batch('light', {'state': 'complete', 'ok': True}, waiting=2)
            assert not growth_ledger.daily_active(VAULT), 'rechecks waited while other light work took the places'
            batch('light', {'state': 'incomplete', 'ok': False,
                            'recheck_outcomes': {'r5': {'status': 'complete'}}}, ['r5'], waiting=1)
            assert growth_ledger.daily_active(VAULT), 'a later batch of the day gave the rechecks their turn'
            # With no candidate waiting, a light batch without rechecks leaves nothing to hand over.
            fresh()
            batch('light', {'state': 'complete', 'ok': True})
            assert growth_ledger.daily_active(VAULT)
            # A backlog run is not the daily run: its Scope batches neither replace nor date the day.
            batch('scope', {'state': 'incomplete', 'ok': False}, backlog=True)
            assert growth_ledger.daily_active(VAULT) and growth_ledger.daily_status(VAULT)['last']['state'] == 'complete'
            # Rechecks run in batches of their own: those alone say whether the day took them.
            fresh()
            batch('recheck', {'state': 'complete', 'ok': True, 'recheck_outcomes': {'r6': {'status': 'complete'}}}, ['r6'])
            batch('light', {'state': 'incomplete', 'ok': False, 'returncode': 1})
            assert growth_ledger.daily_active(VAULT), 'a failed batch of the other queues does not hand rechecks over'
            batch('recheck', {'state': 'incomplete', 'ok': False, 'returncode': 1}, ['r7'])
            batch('light', {'state': 'complete', 'ok': True})
            assert not growth_ledger.daily_active(VAULT), 'a failed recheck batch does'
            # #611 review: none waited at first, so a light batch ran; the Scope batch then changed a node and the
            # rechecks it started met the limit. The light batch does not stand in for them.
            fresh()
            batch('light', {'state': 'complete', 'ok': True})
            batch('scope', {'state': 'complete', 'ok': True})
            batch('recheck', {'state': 'limited', 'ok': False}, ['r8'])
            assert not growth_ledger.daily_active(VAULT), 'rechecks that only met the limit were not taken'
            batch('recheck', {'state': 'complete', 'ok': True, 'recheck_outcomes': {'r8': {'status': 'complete'}}}, ['r8'])
            assert growth_ledger.daily_active(VAULT), 'another provider ran them'
        """)

    def test_recheck_note_tells_an_unfinished_daily_run_from_a_missing_one(self):
        self.check_case("""
            from unittest.mock import patch
            from osk import rechecks
            sys.path.insert(0, str(Path(growth.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            class Rechecks:
                @staticmethod
                def startup_counts(vault, idx, *, growth_rows):
                    return rechecks.StartupCounts(0, 1, 0, 0)
            ran = {'ran': True, 'active': False,
                   'last': {'at': '2026-10-09T09:00:02+09:00', 'state': 'incomplete'}}
            with patch.object(growth_ledger, 'daily_status', return_value=ran):
                text = hook._recheck_note(VAULT, Rechecks)
            assert 'latest scheduled run (' in text and 'rechecks unfinished' in text and 'except loops' in text, text
            assert 'no scheduled run' not in text and 'SETUP' not in text, text
            with patch.object(growth_ledger, 'daily_status', return_value={'ran': False, 'active': False, 'last': None}):
                text = hook._recheck_note(VAULT, Rechecks)
            assert 'no scheduled run' in text and 'SETUP' in text, text
            # a loop waits for the scheduled run: the fork does not take it
            assert 'Domain candidates and loops require a scheduled run' in text, text
            with patch('osk.review_runner.shared', return_value=False):
                assert not hook._organizes(VAULT)
                assert 'fork will' not in hook._recheck_note(VAULT, Rechecks)
        """)

    def test_a_change_propagates_node_by_node_until_nothing_changes(self):
        # Bylaws §7 2: a corrected node makes the nodes that cite it candidates in turn, however
        # long the chain. A check that changes nothing ends it there. Nothing goes to the user.
        self.check_case("""
            from osk import rechecks
            node('A')
            for title, basis in (('B', 'A'), ('C', 'B'), ('D', 'C'), ('E', 'D')):
                assert write.create_node(VAULT, title, title, title + ' relies on ' + basis + '.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': basis})['ok']
            jobs = lambda: [(j['node'], j['loop']) for j in growth_plan.plan(VAULT, 3)['recheck_jobs']]
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            for title, basis in (('B', 'A'), ('C', 'B'), ('D', 'C')):
                assert jobs() == [(title, [])], (title, jobs())
                write.update_node(VAULT, title, old_text=title + ' relies on', new_text=title + ' now relies on', rechecked=[basis])
            assert jobs() == [('E', [])], jobs()
            assert 'loop' in growth.prompt(VAULT, growth_plan.plan(VAULT, 3))
            write.update_node(VAULT, 'E', rechecked=['D'])
            assert not jobs(), jobs()
            assert not rechecks.report(VAULT, graph.Index(VAULT)), rechecks.report(VAULT, graph.Index(VAULT))
        """)

    def test_an_unchanged_check_ends_the_propagation(self):
        self.check_case("""
            node('A')
            for title, basis in (('B', 'A'), ('C', 'B')):
                assert write.create_node(VAULT, title, title, title + ' relies on ' + basis + '.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': basis})['ok']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            assert [j['node'] for j in growth_plan.plan(VAULT, 3)['recheck_jobs']] == ['B']
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert not growth_plan.plan(VAULT, 3)['recheck_jobs'], 'an unchanged node propagated'
        """)

    def test_only_a_loop_the_daily_review_cannot_settle_reaches_the_user(self):
        # A chain that returns to the node that started it is a loop. The daily review settles the
        # whole loop; the user sees it only when the review gives it up.
        self.check_case(LOOP + """
            planned = growth_plan.plan(VAULT, 3)
            jobs = planned['recheck_jobs']
            assert [(j['node'], j['loop']) for j in jobs] == [('A', ['A', 'B', 'C'])], jobs
            assert not growth_plan._recheck_jobs(VAULT, graph.Index(VAULT), 'W1'), 'a conversation review took the loop'
            assert not rechecks.report(VAULT, graph.Index(VAULT)).get('escalated'), 'a loop skipped the daily review'
            manifest = register({**planned, 'scope_jobs': []})   # as run() records it
            packet = {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
                      'recheck': [{'key': jobs[0]['key'], 'outcome': 'unchanged', 'reason': 'x', 'proposal': 'y'}]}}
            refused = growth_reviews.checkpoint(VAULT, packet)
            assert not refused['ok'] and any('only escalates' in e for e in refused['errors']), refused
            packet['osk_reviews']['recheck'][0]['outcome'] = 'escalated'
            assert growth_reviews.checkpoint(VAULT, packet)['ok']
            assert growth_plan.recheck_status(VAULT, jobs[0], graph.Index(VAULT))['status'] == 'complete'
            assert not growth_plan.plan(VAULT, 3)['recheck_jobs'], 'an escalated check returned to the agent queue'
            held = rechecks.report(VAULT, graph.Index(VAULT)).get('escalated')
            assert [(h['node'], h['loop'], h['proposal']) for h in held] == [('A', ['A', 'B', 'C'], 'y')], held
            write.update_node(VAULT, 'A', rechecked=['C'])   # the user's decision
            assert not rechecks.report(VAULT, graph.Index(VAULT)), rechecks.report(VAULT, graph.Index(VAULT))
        """)

    def test_a_loop_the_daily_review_settled_ends(self):
        self.check_case(LOOP + """
            # settled in one job: the correction and the check of the node after it
            write.update_node(VAULT, 'A', old_text='A revised observation', new_text='A settled observation', rechecked=['C'])
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert not rechecks.report(VAULT, graph.Index(VAULT)), 'a settled loop stayed open'
            # a later change by the user starts a propagation of its own
            write.update_node(VAULT, 'A', old_text='A settled observation', new_text='A newer observation')
            assert [(j['node'], j['loop']) for j in growth_plan.plan(VAULT, 3)['recheck_jobs']] == [('B', [])]
        """)

    def test_a_loop_reaches_the_user_once_it_came_around_after_a_daily_run(self):
        # Each run corrects its node and leaves the next one open. The loop stays with the daily review
        # until the change has come all the way around after a run worked on it.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A'); fix('C', 'B')
            ring = ['A', 'B', 'C']
            for title, basis in (('A', 'C'), ('B', 'A'), ('C', 'B')):
                assert jobs() == [(title, basis, ring)] and not held() and not jobs('W1'), (jobs(), held())
                daily((title, basis))
            assert held() == [('A', 'C', ring)] and not jobs(), (jobs(), held())
            assert rechecks.startup_counts(VAULT).held == 1
            same('A', 'C')      # the user's decision
            assert not rechecks.report(VAULT, graph.Index(VAULT))
        """)

    def test_a_decision_by_the_user_starts_a_propagation_of_its_own(self):
        # The user corrected the node that was held. That is a change like any other: agents carry it on, and the
        # user is asked again only when the daily review fails on the loop it makes.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A'); fix('C', 'B')
            ring, lap = ['A', 'B', 'C'], (('A', 'C'), ('B', 'A'), ('C', 'B'))
            for title, basis in lap:
                daily((title, basis))
            for given_up in (False, True):
                if given_up:        # this time the daily review leaves the loop as it is and escalates it
                    assert jobs() == [('A', 'C', ring)], jobs()
                    daily(report=('escalated', 'A'))
                assert held() == [('A', 'C', ring)] and not jobs(), (jobs(), held())
                fix('A', 'C')
                assert core.ledger_read(rechecks.ledger_path(VAULT))[-1]['reason'] == rechecks.DECIDED
                for title, basis in lap[1:]:
                    assert jobs() == jobs('W1') == [(title, basis, [])] and not held(), (title, jobs(), held())
                    fix(title, basis)
            for title, basis in lap:
                assert jobs() == [(title, basis, ring)] and not held(), (title, jobs(), held())
                daily((title, basis))
            assert held() == [('A', 'C', ring)] and not jobs(), (jobs(), held())
        """)

    def test_a_loop_no_daily_run_worked_on_stays_with_the_daily_review(self):
        # Other sessions went around it. A run that failed did not work on it either.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A')
            failed = growth.run(VAULT, [sys.executable, '-c', 'raise SystemExit(3)'], queues=['recheck_jobs'], capture=False)
            assert growth_ledger.run_failed(failed), failed
            fix('A', 'B'); fix('B', 'A'); fix('A', 'B'); fix('B', 'A')
            assert jobs() == [('A', 'B', ['A', 'B'])] and not held(), (jobs(), held())
        """)

    @on_every_system
    def test_a_returned_loop_is_judged_before_it_reaches_the_user(self):
        # The thesis gate comes first. Every reader then says the same about the pair: closed when the change
        # left the claim alone, held for the user when it did not or when there is no history to judge it by.
        for result in ('unchanged', 'changed', 'no history'):
            self.check_case(CHAIN + "            RESULT = '" + result + "'" + """
            import subprocess
            def git(*args):
                subprocess.run(['git', '-C', str(VAULT.root), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                               check=True, capture_output=True)
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A'); daily(('A', 'B'))
            git('init', '-q')
            if RESULT != 'no history':
                git('add', '-A'); git('commit', '-qm', 'the checked version of B')
            for claim in rechecks.claim_candidates(VAULT)[0]:       # the change of A did alter its claim
                rechecks.record_claim(VAULT, claim['target_key'], claim['from_states'], claim['target_state'], 'changed', 'r')
            daily(('B', 'A'))
            if RESULT != 'no history':
                claim, = rechecks.claim_candidates(VAULT)[0]
                assert not jobs() and not held() and rechecks.startup_counts(VAULT) == (0, 0, 1, 1), (jobs(), held())
                rechecks.record_claim(VAULT, claim['target_key'], claim['from_states'], claim['target_state'], RESULT, 'reason')
            idx = graph.Index(VAULT)
            path, target = idx.locate('A')[0], idx.node(idx.locate('B')[0]).id
            node = idx.node(path)
            done = target in rechecks.complete_keys(VAULT, idx, path, node.meta)
            status = growth_plan.recheck_status(VAULT, {'id': node.id, 'target_key': target, 'target': '[[B]]'}, idx)
            assert not jobs(), jobs()
            if RESULT == 'unchanged':
                assert done and not rechecks.report(VAULT, idx) and status == {'status': 'complete'}, (done, status, held())
                fix('B')        # the loop ended there: a later change by the user is a new one
                assert not held() and rechecks.startup_counts(VAULT).held == 0, held()
                claim, = rechecks.claim_candidates(VAULT)[0]
                rechecks.record_claim(VAULT, claim['target_key'], claim['from_states'], claim['target_state'], 'changed', 'r')
                assert jobs() == [('A', 'B', [])] and not held(), (jobs(), held())
            else:
                assert not done and held() == [('A', 'B', ['A', 'B'])] and status['reason'] == 'escalated to the user', (done, status, held())
                assert rechecks.startup_counts(VAULT) == (1, 0, 0, 0), rechecks.startup_counts(VAULT)
            """)

    def test_a_damaged_recheck_ledger_keeps_what_the_user_was_asked(self):
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A'); daily(report=('escalated', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])], held()
            with open(rechecks.ledger_path(VAULT), 'a', encoding='utf-8') as f:
                f.write('{"kind": "comp')
            assert [(h[0], h[1]) for h in held()] == [('A', 'B')], held()
            assert not jobs(), 'a check could not be recorded'
        """)

    def test_loops_that_share_a_node_are_different_loops(self):
        # B <-> A <-> D. The run settled A-B; the change then went to D and back to A for the first time.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); mk('D', 'A'); cite('A', 'B', 'D')
            fix('A'); fix('B', 'A')
            assert ('A', 'B', ['A', 'B']) in jobs(), jobs()
            daily(('A', 'B')); same('B', 'A')
            fix('D', 'A')
            assert jobs() == [('A', 'D', ['A', 'D'])] and not held(), (jobs(), held())
            # the change goes on around A-D, then enters A-B again: that loop did come back
            daily(('A', 'D')); same('D', 'A'); daily(('B', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
        """)

    def test_every_path_around_a_loop_is_in_it(self):
        # A -> B -> D and A -> C -> D, then D -> A.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); mk('C', 'A'); mk('D', 'B', 'C'); cite('A', 'D')
            fix('A'); fix('B', 'A'); fix('C', 'A'); fix('D', 'B', 'C')
            assert jobs() == [('A', 'D', ['A', 'B', 'C', 'D'])], jobs()
            daily(('A', 'D'))
            # B is not on a path from C, so C's loop leaves it out
            assert jobs() == [('B', 'A', ['A', 'B', 'D']), ('C', 'A', ['A', 'C', 'D'])] and not held(), (jobs(), held())
            same('B', 'A'); same('C', 'A')
            assert not rechecks.report(VAULT, graph.Index(VAULT))
        """)

    def test_a_loop_is_followed_through_heading_citations(self):
        self.check_case(CHAIN + """
            def rule(title, *bases):
                mk(title, *bases, body='About ' + title + '.' + chr(10) * 2 + '## Rule' + chr(10) * 2 + title + ' holds.')
            rule('A'); rule('B', 'A#Rule'); rule('C', 'B#Rule'); cite('A', 'C#Rule')
            fix('A'); fix('B', 'A#Rule'); fix('C', 'B#Rule')
            ring = ['A', 'B', 'C']
            for title, basis in (('A', 'C#Rule'), ('B', 'A#Rule'), ('C', 'B#Rule')):
                assert jobs() == [(title, basis, ring)] and not held(), (jobs(), held())
                daily((title, basis))
            assert held() == [('A', 'C#Rule', ring)] and not jobs(), (jobs(), held())
        """)

    def test_a_loop_whose_citations_were_cut_is_an_ordinary_recheck(self):
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A'); fix('C', 'B')
            assert jobs() == [('A', 'C', ['A', 'B', 'C'])], jobs()
            write.update_node(VAULT, 'C', remove_edges={'derived-from': 'B'})
            assert jobs() == jobs('W1') == [('A', 'C', [])], jobs()
        """)

    def test_a_basis_named_along_is_not_what_changed_the_node(self):
        # A run settled A-B. Later D changed, and the check of B named every basis it read.
        self.check_case(CHAIN + """
            mk('A'); mk('D'); mk('B', 'A', 'D'); cite('A', 'B')
            fix('A'); fix('B', 'A'); daily(('A', 'B')); same('B', 'A')
            fix('D'); fix('B', 'D', 'A')
            idx = graph.Index(VAULT)
            rows = {idx.by_id[r['target']][0].stem: r for r in core.ledger_read(rechecks.ledger_path(VAULT))[-2:]}
            assert (rows['D']['result'], rows['A']['result']) == ('updated', 'unchanged'), rows
            assert jobs() == [('A', 'B', [])] and not held(), (jobs(), held())
            # an engine up to v7.0 marked both; A had not changed since its last check
            core.ledger_append(rechecks.ledger_path(VAULT), {**{k: v for k, v in rows['A'].items() if k not in ('rid', 'parents', 'at')},
                                                             'result': 'updated'})
            assert jobs() == [('A', 'B', [])] and not held(), (jobs(), held())
        """)

    def test_a_restored_text_does_not_join_the_chain_that_wrote_it(self):
        # The user puts back a text of B that a recheck once wrote and C has checked since. That is a new change.
        # While B's own recheck is open, the edit leaves no record in the ledger.
        for recheck_open in (False, True):
            self.check_case(CHAIN + "            OPEN = " + str(recheck_open) + """
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A')
            path = graph.Index(VAULT).locate('B')[0]
            once = contract.parse(path).body
            fix('A'); fix('B', 'A'); same('C', 'B')
            if OPEN:
                fix('A')
            assert write.update_node(VAULT, 'B', body=once, expect_hash=core.sha256_file(path))['ok']
            fix('C', 'B')
            assert [j for j in jobs() if j[0] == 'A'] == [('A', 'C', [])], jobs()
            """)

    def test_a_loop_is_followed_through_every_edit_since_the_last_check(self):
        # One correction may take several calls, and a node may be corrected again before the next check of it.
        self.check_case(CHAIN + """
            seen = {}       # what the session of a tool server remembers
            def edit(title, *bases):
                done = write.update_node(VAULT, title, old_text=title + ' ', new_text=title + ' e' + str(next(count)) + ' ',
                                         rechecked=list(bases) or None, _seen=seen)
                assert done['ok'], done
            def close(title, *bases):
                assert write.update_node(VAULT, title, rechecked=list(bases), _seen=seen)['rechecked']
            mk('X'); mk('A'); mk('B', 'A'); mk('C', 'B', 'X'); cite('A', 'C')
            ways = {'first call': lambda t, b: (edit(t, b), edit(t)), 'last call': lambda t, b: (edit(t), edit(t, b)),
                    'both calls': lambda t, b: (edit(t, b), edit(t, b)), 'a call of its own': lambda t, b: (edit(t), edit(t), close(t, b))}
            for name, way in ways.items():
                fix('A'); way('B', 'A'); way('C', 'B')
                assert jobs() == [('A', 'C', ['A', 'B', 'C'])], (name, jobs())
                fix('X'); way('C', 'X')         # C changes once more, for another reason
                assert jobs() == [('A', 'C', ['A', 'B', 'C'])], (name, jobs())
                same('A', 'C')
                assert not rechecks.report(VAULT, graph.Index(VAULT)), name
            # an edit by another session does not turn a check that changed nothing into a correction
            fix('A'); fix('B'); close('B', 'A'); fix('C', 'B')
            assert jobs() == [('A', 'C', [])], jobs()
        """)

    def test_a_session_remembers_only_its_own_unfinished_correction(self):
        self.check_case(CHAIN + """
            def put(title, seen, *bases):
                assert write.update_node(VAULT, title, old_text=title + ' ', new_text=title + ' p' + str(next(count)) + ' ',
                                         rechecked=list(bases) or None, _seen=seen)['ok']
            last = lambda: core.ledger_read(rechecks.ledger_path(VAULT))[-1]
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            # an answer to the user's question, given in two edits, is still the user's decision
            fix('A'); fix('B', 'A'); fix('C', 'B'); daily(report=('escalated', 'A'))
            session = {}
            put('A', session); put('A', session, 'C')
            assert (last()['result'], last().get('reason')) == ('updated', rechecks.DECIDED), last()
            assert jobs() == [('B', 'A', [])], jobs()
            # a session edited B; another one closed the pair; a later check by the first changed nothing
            put('B', session); same('B', 'A')
            fix('A')
            assert write.update_node(VAULT, 'B', rechecked=['A'], _seen=session)['rechecked']
            assert last()['result'] == 'unchanged', last()
        """)

    def test_judgements_that_disagree_do_not_end_a_loop(self):
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            idx = graph.Index(VAULT)
            path = idx.locate('B')[0]
            before = rechecks.state(path.read_bytes())
            fix('A'); fix('B', 'A')
            for result in ('unchanged', 'changed'):
                rechecks.record_claim(VAULT, idx.node(path).id, [before], rechecks.state(path.read_bytes()), result, 'r')
            assert jobs() == [('A', 'B', ['A', 'B'])], jobs()
            # a malformed judgement is no judgement
            core.ledger_append(rechecks.ledger_path(VAULT), {'kind': 'claim', 'target': idx.node(path).id, 'from_states': 7,
                                                             'to_state': before, 'result': 'unchanged', 'reason': 'r'})
            assert jobs() == [('A', 'B', ['A', 'B'])] and rechecks.startup_counts(VAULT).direct == 1, jobs()
        """)

    @on_every_system
    def test_a_correction_cannot_know_a_judgement_on_another_device(self):
        self.check_case(GATE + """
            mk('A'); mk('C', 'A'); cite('A', 'C')
            commit(); fix('A')
            ledger = rechecks.ledger_path(VAULT)
            base = ledger.read_bytes()
            assert judge('unchanged')
            remote = ledger.read_bytes()[len(base):]
            ledger.write_bytes(base)
            # This copy of C was edited outside the engine, so the pair goes straight to recheck.
            path = graph.Index(VAULT).locate('C')[0]
            path.write_bytes(path.read_bytes().replace(b'its bases', b'A'))
            assert jobs() == [('C', 'A', [])], jobs()
            fix('C', 'A')
            local = ledger.read_bytes()[len(base):]
            for rows in (remote + local, local + remote):
                ledger.write_bytes(base + rows)
                assert judge('changed')
                assert jobs() == [('A', 'C', ['A', 'C'])] and not jobs('W1'), (jobs(), jobs('W1'))
        """)

    @on_every_system
    def test_a_late_dispute_does_not_turn_an_unrelated_edit_into_a_correction(self):
        self.check_case(GATE + """
            mk('A'); mk('C', 'A'); cite('A', 'C')
            commit(); fix('A')
            ledger = rechecks.ledger_path(VAULT)
            base = ledger.read_bytes()
            assert judge('changed')
            remote = ledger.read_bytes()[len(base):]
            ledger.write_bytes(base)
            assert judge('unchanged')                # the editor knows only this verdict
            path = graph.Index(VAULT).locate('C')[0]
            path.write_bytes(path.read_bytes().replace(b'its bases', b'A'))
            fix('C', 'A')                            # only C needed checking here
            ledger.write_bytes(ledger.read_bytes() + remote)
            assert judge('changed')
            assert jobs() == [('A', 'C', [])], jobs()
        """)

    @on_every_system
    def test_a_cumulative_change_returns_to_the_pair_that_saw_it(self):
        self.check_case(GATE + """
            mk('A'); mk('C', 'A'); cite('A', 'C')
            commit(); fix('A'); judge('unchanged')  # C still relies on A0
            mk('E', 'A'); commit()                  # E relies on A1
            fix('C'); judge('changed'); fix('A', 'C')
            waiting = {c['citing_nodes'][0]: c for c in rechecks.claim_candidates(VAULT)[0]}
            judge('changed', [waiting['C']])         # A0 -> A2
            judge('unchanged', [waiting['E']])       # A1 -> A2
            assert jobs() == [('C', 'A', ['A', 'C'])] and not jobs('W1'), (jobs(), jobs('W1'))
        """)

    @on_every_system
    def test_reverting_the_evidence_reopens_checks_but_not_the_old_loop(self):
        self.check_case(GATE + """
            mk('A'); mk('C', 'A'); cite('A', 'C')
            commit(); fix('C'); judge('changed'); fix('A', 'C')
            mk('E', 'A'); commit()
            settled, = judge('unchanged')           # A0 -> A1 ended the loop at C
            path = graph.Index(VAULT).locate('A')[0]
            original = contract.parse(path).body
            fix('A'); mk('F', 'A'); commit()
            judge('changed')                       # A0 and A1 -> A2
            assert write.update_node(VAULT, 'A', body=original, expect_hash=core.sha256_file(path))['ok']
            back, = judge('changed')                # only F relied on A2
            assert back['citing_nodes'] == ['F'], back
            # A changed on the way back. Both checks reopen, but the correction at A1 is still in the past.
            assert rechecks.claim_status(VAULT, settled)['result'] == 'changed'
            assert jobs() == [('C', 'A', []), ('F', 'A', [])], jobs()
            assert jobs('W1') == jobs(), jobs('W1')
        """)

    def test_only_a_change_of_the_evidence_can_bring_a_loop_back(self):
        # A run settled the loop. Then A changed in another editor, and later cited B there without a record.
        self.check_case(CHAIN + """
            def outside(title, old, new):
                path = graph.Index(VAULT).locate(title)[0]
                text = path.read_text(encoding='utf-8')
                assert text.count(old) == 1, (old, text)
                path.write_text(text.replace(old, new), encoding='utf-8', newline=chr(10))
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A'); fix('C', 'B')
            daily(('A', 'C'), ('B', 'A'), ('C', 'B')); same('A', 'C')
            assert not rechecks.report(VAULT, graph.Index(VAULT))
            outside('A', 'relies on its bases', 'relies on them')
            assert jobs() == [('A', 'C', []), ('B', 'A', [])] and not held(), (jobs(), held())
            same('A', 'C'); same('B', 'A')
            outside('A', 'derived-from: "[[C]]"', 'derived-from: ["[[C]]", "[[B]]"]')
            assert jobs() == [('A', 'B', [])] and not held(), (jobs(), held())
        """)

    @on_every_system
    def test_a_loop_the_worker_tried_and_gave_up_reaches_the_user(self):
        # The worker corrected nodes of the loop, then reported that it could not settle it. The report holds the
        # pair as the worker left it, with its proposal, in the run's own record too.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A')
            run = daily(('A', 'B'), ('B', 'A'), report=('escalated', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
            assert rechecks.report(VAULT, graph.Index(VAULT))['escalated'][0]['proposal'] == 'p'
            assert [o['status'] for o in run['recheck_outcomes'].values()] == ['complete'], run['recheck_outcomes']
        """)
        # The same with a history, where the changed pair would first wait for the thesis gate.
        self.check_case(CHAIN + """
            import subprocess
            def commit():
                for args in (['init', '-q'], ['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'x']):
                    subprocess.run(['git', '-C', str(VAULT.root), *args], check=True, capture_output=True)
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A'); commit()
            daily(('B', 'A'), report=('escalated', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not rechecks.claim_candidates(VAULT)[0], (jobs(), held())
            assert rechecks.report(VAULT, graph.Index(VAULT))['escalated'][0]['proposal'] == 'p'
        """)
        # A deferral keeps the loop with the daily review only while the change does not come around.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A')
            daily(report=('deferred', 'A'))
            assert jobs() == [('A', 'B', ['A', 'B'])] and not held(), (jobs(), held())
            daily(('A', 'B'), ('B', 'A'), report=('deferred', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
        """)

    def test_a_loop_survives_the_merge_of_two_devices(self):
        # Device 1 carried the change around A-B-C, and later the user is asked. Device 2, on the older state, only
        # checked C against D, or wrote an unrelated passage of A. It knew nothing of the corrections, whichever of
        # the two wrote last and whichever block comes first in the merged ledger.
        self.check_case(CHAIN + """
            ledger, ring = rechecks.ledger_path(VAULT), ['A', 'B', 'C']
            pad = chr(10) * 3
            for title, bases in (('D', ()), ('A', ()), ('B', ['A']), ('C', ['B', 'D'])):
                mk(title, *bases, body=title + ' relies on its bases.' + pad + 'Notes of ' + title + '.')
            cite('A', 'C'); fix('D')
            def device(start, work):
                ledger.write_text(start[0], encoding='utf-8', newline=chr(10))
                for path, data in start[1].items():
                    path.write_bytes(data)
                work()
                return state()
            state = lambda: (ledger.read_text(encoding='utf-8'), {p: p.read_bytes() for p in (VAULT.root / '00_Scope').rglob('*.md')})
            def note():
                assert write.update_node(VAULT, 'A', old_text='Notes of A.', new_text='More notes of A.')['ok']
            base = state()
            for asked, first in ((False, lambda: (fix('A'), fix('B', 'A'), fix('C', 'B'))),
                                 (True, lambda: (daily(('A', 'C')), daily(('B', 'A')), daily(('C', 'B'))))):
                for other in (lambda: same('C', 'D'), note):
                    one = device(base, first)
                    expect = (jobs(), held())
                    two = device(base, other)
                    news = [text[0][len(base[0]):] for text in (one, two)]
                    bodies = {p: one[1][p] if one[1][p] != base[1][p] else two[1][p] for p in base[1]}
                    if other is note:       # both changed A: the merge keeps both passages
                        path = graph.Index(VAULT).locate('A')[0]
                        bodies[path] = one[1][path].replace(b'Notes of A.', b'More notes of A.')
                    for blocks in (news, news[::-1]):
                        device((base[0] + ''.join(blocks), bodies), lambda: None)
                        if asked:
                            assert held() == [('A', 'C', ring)], (jobs(), held())
                        else:
                            assert ('A', 'C', ring) in jobs() and not held(), (jobs(), held())
                base = device(base, lambda: (fix('A'), fix('B', 'A'), fix('C', 'B')))
        """)

    def test_a_run_is_told_by_its_place_in_the_recheck_ledger_not_by_a_clock(self):
        # A synced device whose clock is ahead leaves every later record of the recheck ledger ahead as well.
        self.check_case(CHAIN + """
            from datetime import datetime, timedelta, timezone
            mk('A'); mk('B', 'A'); cite('A', 'B')
            path = rechecks.ledger_path(VAULT)
            rows = core.ledger_read(path)
            ms, seq = core.rid_parts(rows[-1]['rid'])
            late = core._make_rid(ms + 3600_000, seq)
            path.write_text(path.read_text(encoding='utf-8').replace(rows[-1]['rid'], late), encoding='utf-8')
            fix('A'); fix('B', 'A')
            daily(('A', 'B')); daily(('B', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
            fix('A', 'B'); fix('B', 'A'); daily(report=('escalated', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
        """)

    def test_a_correction_the_user_rejects_reopens_the_loop(self):
        # Rejecting a change in a protected region puts the approved text back and voids its check (Mechanism §4-1 1).
        for by_the_run in (True, False):
            self.check_case(CHAIN + "            DAILY = " + str(by_the_run) + """
            from osk import approval_acts, approvals, region_tree
            region = '00_Scope/W1'
            mk('A'); mk('B', 'A'); mk('C', 'B'); cite('A', 'C')
            fix('A'); fix('B', 'A'); fix('C', 'B')
            approval_acts.protect(VAULT, region, 'review')
            daily(('A', 'C')) if DAILY else fix('A', 'C')
            assert not [j for j in jobs() if j[0] == 'A'], jobs()
            approval_acts.revert(VAULT, region, approvals.approved_hash(VAULT, region),
                                 region_tree.working_tree_hash(VAULT, region), 'no')
            expect = ('A', 'C', ['A', 'B', 'C'])
            assert (expect in held()) == DAILY and (expect in jobs()) != DAILY, (jobs(), held())
            """)

    def test_a_worker_that_never_closes_a_loop_does_not_keep_it_forever(self):
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A')
            daily(('B', 'A'))       # it rewrites the other node and says nothing about its own
            assert jobs() == [('A', 'B', ['A', 'B'])] and not held(), (jobs(), held())
            daily(('B', 'A'))
            assert held() == [('A', 'B', ['A', 'B'])] and not jobs(), (jobs(), held())
        """)

    def test_a_loop_is_found_when_the_first_change_was_outside_it(self):
        # Mechanism §4-1 4: every changed node starts a propagation. X -> A -> B -> A is the loop
        # of the propagation A started, though X changed first.
        self.check_case("""
            node('X')
            for title, basis in (('A', 'X'), ('B', 'A')):
                assert write.create_node(VAULT, title, title, title + ' relies on ' + basis + '.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': basis})['ok']
            write.update_node(VAULT, 'A', add_edges={'derived-from': 'B'})
            write.update_node(VAULT, 'X', old_text='X reusable observation', new_text='X revised observation')
            jobs = lambda: [(j['node'], j['target'], j['loop']) for j in growth_plan.plan(VAULT, 9)['recheck_jobs']]
            for title, basis in (('A', 'X'), ('B', 'A')):
                assert jobs() == [(title, '[[' + basis + ']]', [])], jobs()
                write.update_node(VAULT, title, old_text=title + ' relies on', new_text=title + ' now relies on', rechecked=[basis])
            assert jobs() == [('A', '[[B]]', ['A', 'B'])], jobs()
        """)

    def test_two_paths_to_one_node_are_not_a_loop(self):
        # A -> B -> D and A -> C -> D, with two versions of A behind them.
        self.check_case("""
            node('A')
            for title, bases in (('B', ['A']), ('C', ['A']), ('D', ['B', 'C']), ('E', ['D'])):
                assert write.create_node(VAULT, title, title, title + ' relies on its bases.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': bases})['ok']
            fix = lambda title, bases: write.update_node(VAULT, title, old_text=title + ' ', new_text=title + ' now ', rechecked=bases)
            jobs = lambda: sorted((j['node'], j['target'], j['loop']) for j in growth_plan.plan(VAULT, 9)['recheck_jobs'])
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            fix('B', ['A'])
            write.update_node(VAULT, 'A', old_text='A revised observation', new_text='A twice revised observation')
            fix('C', ['A'])
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert jobs() == [('D', '[[B]]', []), ('D', '[[C]]', [])], jobs()
            fix('D', ['B', 'C'])
            assert jobs() == [('E', '[[D]]', [])], jobs()
        """)

    def test_a_rename_inside_a_chain_does_not_invent_a_loop(self):
        # B cites D too, and D cites C. Only A made B's version, so C -> D is not a return to B's past.
        self.check_case("""
            from osk import node_moves
            node('A')
            for title, bases in (('D', []), ('B', ['D', 'A']), ('C', ['B'])):
                assert write.create_node(VAULT, title, title, title + ' relies on its bases, see [[A]].', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': bases} if bases else None)['ok']
            write.update_node(VAULT, 'D', add_edges={'derived-from': 'C'})
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            write.update_node(VAULT, 'B', old_text='B relies', new_text='B now relies', rechecked=['A'])
            assert node_moves.rename_node(VAULT, 'A', 'A2')['ok']
            write.update_node(VAULT, 'C', old_text='C relies', new_text='C now relies', rechecked=['B'])
            jobs = [(j['node'], j['loop']) for j in growth_plan.plan(VAULT, 9)['recheck_jobs']]
            assert jobs == [('D', [])], jobs
        """)

    def test_a_rename_carries_what_changed_a_node_not_what_it_was_checked_against(self):
        # A changed B. D changed A after that, and B's check of the newer A changed nothing. Renaming A must
        # not turn D into a cause of B.
        self.check_case(CHAIN + """
            mk('D'); mk('A', 'D'); mk('B', 'A', body='B relies on [[A]].'); mk('C', 'B'); cite('D', 'C')
            fix('A'); fix('B', 'A'); fix('D'); fix('A', 'D'); same('B', 'A')
            for old, new in (('A', 'A2'), ('A2', 'A3')):
                assert node_moves.rename_node(VAULT, old, new)['ok']
            fix('C', 'B')
            assert jobs() == [('D', 'C', [])], jobs()
        """)

    def test_rows_an_earlier_engine_carried_over_do_not_invent_a_loop(self):
        # Up to v7.0 a rename marked every basis of a corrected node as `updated`.
        self.check_case(CHAIN + """
            mk('D'); mk('A'); mk('B', 'D', 'A', body='B relies on [[A]].'); mk('C', 'B'); cite('D', 'C')
            fix('A'); fix('B', 'A')
            assert node_moves.rename_node(VAULT, 'A', 'A2')['ok']
            idx = graph.Index(VAULT)
            b, d = (idx.node(idx.locate(t)[0]) for t in ('B', 'D'))
            for reason in (rechecks.CARRIED, '이어받음'):
                core.ledger_append(rechecks.ledger_path(VAULT), rechecks._row(
                    b.id, rechecks.state(b.path.read_bytes()), d.id, rechecks.state(d.path.read_bytes()), 'updated', reason))
            fix('C', 'B')
            assert jobs() == [('D', 'C', [])], jobs()
            fix('D', 'C'); fix('B', 'D')      # and the real chain is still followed through the carried rows
            assert jobs() == [('C', 'B', ['B', 'C', 'D'])], jobs()
        """)

    def test_an_escalation_from_the_earlier_rule_returns_to_the_agent(self):
        # Before this rule any second correction went to the user. Such a record no longer holds a pair.
        self.check_case("""
            from osk import rechecks
            node('A')
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            planned = growth_plan.plan(VAULT, 3)
            job = planned['recheck_jobs'][0]
            manifest = register({**planned, 'scope_jobs': []})
            packet = {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
                      'recheck': [{'key': job['key'], 'outcome': 'escalated', 'reason': 'x', 'proposal': 'y'}]}}
            refused = growth_reviews.checkpoint(VAULT, packet)
            assert not refused['ok'] and any('only a loop' in e for e in refused['errors']), refused
            core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'recheck_review', 'manifest': manifest['rid'],
                'key': job['key'], 'outcome': 'escalated', 'reason': 'x', 'proposal': 'y', 'node': job['node'],
                'target': job['target'], 'node_state': job['node_state'], 'target_state': job['target_state']})
            assert not rechecks.report(VAULT, graph.Index(VAULT)).get('escalated')
            assert [j['node'] for j in growth_plan.plan(VAULT, 3)['recheck_jobs']] == ['B']
        """)
        # Even in a loop: under that rule no daily run was given the loop to settle.
        self.check_case(CHAIN + """
            mk('A'); mk('B', 'A'); cite('A', 'B')
            fix('A'); fix('B', 'A'); daily(report=('escalated', 'A'))
            assert held() and not jobs(), (jobs(), held())
            path = growth_ledger.ledger_path(VAULT)
            rows = [{k: v for k, v in r.items() if k != 'recheck_head'} for r in core.ledger_read(path)]
            path.write_text(''.join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding='utf-8')
            assert jobs() == [('A', 'B', ['A', 'B'])] and not held(), (jobs(), held())
        """)

    def test_recheck_deferral_keeps_the_pair_open_and_hands_its_reason_on(self):
        # Bylaws §7 2: a recheck the agent could not judge is not closed; its reason goes to the
        # next recheck of the same node and target.
        self.check_case("""
            from osk import rechecks
            node('A')
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            planned = growth_plan.plan(VAULT, 3)
            job = planned['recheck_jobs'][0]
            assert 'previous_deferral' not in job, job
            manifest = register({**planned, 'scope_jobs': []})
            done = growth_reviews.checkpoint(VAULT, {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
                'recheck': [{'key': job['key'], 'outcome': 'deferred',
                             'reason': 'read both; the revision may narrow B', 'proposal': 'drop me'}]}})
            assert done['ok'] and any('carries no proposal' in n for n in done['notes']), done
            row = [r for r in growth_ledger.ledger_records(VAULT) if r.get('kind') == 'recheck_review'][-1]
            assert row['outcome'] == 'deferred' and 'proposal' not in row, row
            assert growth_plan.recheck_status(VAULT, job, graph.Index(VAULT))['status'] == 'pending', 'a deferral closed the check'
            assert not rechecks.report(VAULT, graph.Index(VAULT)).get('escalated'), 'a deferral reached the user'
            again = growth_plan.plan(VAULT, 3)['recheck_jobs']
            assert [j['key'] for j in again] == [job['key']], again
            handed = again[0]['previous_deferral']
            assert handed['reason'].startswith('read both') and handed['state_changed'] is False, handed
            write.update_node(VAULT, 'A', old_text='A revised observation', new_text='A twice revised observation')
            planned = growth_plan.plan(VAULT, 3)
            assert planned['recheck_jobs'][0]['previous_deferral']['state_changed'] is True, planned['recheck_jobs']
        """)

    def test_a_run_whose_only_open_jobs_are_rechecks_applies_its_final_packet(self):
        # The runner applies the worker's final packet while a selected job is open. A run
        # left with rechecks alone must apply its escalations and deferrals too (#162 review).
        self.check_case("""
            node('A')
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            job = growth_plan.plan(VAULT, 3)['recheck_jobs'][0]
            only = {'candidates': [], 'scope_jobs': [], 'organization_jobs': [], 'eviction_jobs': [],
                    'recheck_jobs': [job]}
            assert growth_reviews.needs_review(VAULT, only, growth_ledger.ledger_records(VAULT), graph.Index(VAULT)), 'an open recheck did not ask for the packet'
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert not growth_reviews.needs_review(VAULT, only, growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
        """)

    def test_evidence_section_changes_do_not_propagate_and_old_records_carry_over(self):
        # Bylaws §7 2: the 근거 section at a node's end lists its non-node evidence, so changing
        # it is not a related-state change. A record measured before that rule carries over.
        self.check_case("""
            from osk import rechecks
            first = '- 2026-10-05 · `c38d8ef2#1` — first'
            node('A', body=chr(10).join(['A claim.', '', '# 관측', '', first]))
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'A'})['ok']
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            write.update_node(VAULT, 'A', old_text=first, new_text=first + chr(10) + '- 2026-10-06 · `c38d8ef2#2` — second')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'a 근거 line made B a recheck candidate'
            # only the node's own heading starts it: a quoted or listed `# 관측` is body
            for inner in ('> # 관측' + chr(10) + '> quoted line', '- item' + chr(10) + chr(10) + '  # 관측' + chr(10) + '  listed'):
                assert rechecks.evidence_span('A claim.' + chr(10) + chr(10) + inner) is None, inner
            # a record that measured the whole body, the 근거 section included
            idx = graph.Index(VAULT)
            a, b = (idx.locate(n)[0] for n in ('A', 'B'))
            data = a.read_bytes()
            whole = core.sha256_bytes(data[contract.body_offset(data):])
            assert whole != rechecks.state(data)
            core.ledger_append(rechecks.ledger_path(VAULT), rechecks._row(idx.node(b).id, rechecks.state(b.read_bytes()),
                                                                  idx.node(a).id, whole, 'unchanged'))
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'an unchanged old-definition record stopped holding'
            assert rechecks.ensure_baseline(VAULT) == 0, 'a node write would scan every pair'
            assert rechecks.ensure_baseline(VAULT, carry=True) == 1
            row = core.ledger_read(rechecks.ledger_path(VAULT))[-1]
            assert row['reason'] == 'carried forward' and row['target_state'] == rechecks.state(data), row
            write.update_node(VAULT, 'A', old_text='— second', new_text='— second, again')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'the carried record did not hold'
            write.update_node(VAULT, 'A', old_text='A claim.', new_text='A revised claim.')
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['B']
        """)

    def test_upgrade_keeps_escalations_and_origins_recorded_before_the_evidence_rule(self):
        # Records written before the 근거 section left the state measured it. While the content
        # holds, a pending user review and what changed each node must survive the upgrade (another session
        # reproduced both being lost on 2026-10-07), and an edit of a 근거 section after the carry
        # must not drop them (#177).
        self.check_case(UPGRADE_CARRY.replace('V50_CARRY', 'False'))

    def test_a_recheck_made_version_carries_when_no_pair_is_complete(self):
        self.check_case(UPGRADE_NO_PAIR)

    def test_a_v5_0_carry_still_keeps_the_origin_after_an_evidence_edit(self):
        # v5.0.x carried the completion as `unchanged` and left the user review as it was. While
        # the content holds, the next carry still marks the version a recheck made (#177).
        self.check_case(UPGRADE_CARRY.replace('V50_CARRY', 'True'))

    def test_evidence_section_rule_resolves_coordinates_and_reports_until_activated(self):
        # Mechanism §6-1 4: each 근거 line has the §8 9 form and a coordinate that resolves — a
        # record and its rounds, a vault non-node file and its heading, a URL. A node is not a
        # 근거 line, and a non-node left in derived-from is reported until it moves to the section.
        self.check_case("""
            from osk import evidence, raw
            claude = 'claude-c38d8ef2' + '0' * 24
            first = raw.append_rounds(VAULT, 'repo/ev', claude, [{'user': 'q1', 'agent': 'a1'},
                                                          {'user': 'q2', 'agent': 'a2'}], '00_Scope/W1')
            (VAULT.root / '_sources' / 'r.md').write_text('# 결과' + chr(10) + 'x' + chr(10), encoding='utf-8')
            (VAULT.root / '_sources' / 'd').mkdir()
            node('N')
            lines = ['- 2026-10-05 · `c38d8ef2#1–2` · 지지 — rounds',
                     '- 2026-10-05 · `c38d8ef2#3` · 반례 — no round',
                     '- 2026-10-05 · `_sources/r.md#결과` · 조건 — file',
                     '- 2026-10-05 · `_sources/r.md#없다` · 조건 — heading',
                     '- 2026-10-05 · `_sources/d` · 조건 — directory',
                     '- 2026-10-05 · `https://example.com/a` · 지지 — url',
                     '- 2026-10-05 · `N` · 지지 — node',
                     '- 2026-10-05 · `brain:wiki/x.md` · 지지 — alias',
                     '- 10-05 · c38d8ef2#1 · 지지 — form']
            text = chr(10).join(['x', '', '# 관측', ''] + lines)
            idx = graph.Index(VAULT)
            errs = validate.evidence_errors(VAULT, text, idx)
            assert errs == ['Round not found: c38d8ef2#3', 'Section heading not found: _sources/r.md#없다', 'File not found: _sources/d',
                            'Evidence line pointing to a node: N — move the node reference to derived-from',
                            'Undeclared alias: brain:wiki/x.md',
                            'Malformed observation line: - 10-05 · c38d8ef2#1 · 지지 — form'], errs
            # a shortened hash two records share is ambiguous; a longer prefix tells them apart
            raw.append_rounds(VAULT, 'repo/ev', 'codex-c38d8ef2' + '1' * 24, [{'user': 'q', 'agent': 'a'}], '00_Scope/W1')
            records = raw.Records(VAULT)
            assert validate.evidence_errors(VAULT, text, idx, records)[0].startswith('Ambiguous coordinate: c38d8ef2#1–2')
            assert records.short(claude) == 'c38d8ef20', records.short(claude)
            longer = chr(10).join(['x', '', '## 근거', '', '- 2026-10-05 · `c38d8ef20#1–2` · 지지 — longer'])
            # the pre-v5.6 `## 근거` opens no section (Mechanism §4-1 1, #455): its lines are body text the engine
            # does not read. Only the migration reads it, and renaming the heading leaves the relevant state as it
            # was measured then — up to the heading line
            from osk import old_formats, rechecks
            assert rechecks.evidence_span(longer) is None and evidence.lines(longer) == []
            assert validate.evidence_errors(VAULT, longer, idx, records) == [] and evidence.old_heading(longer)
            observed = longer.replace('## 근거', '# 관측')
            assert evidence.coordinates(observed) == ['c38d8ef20#1–2'] and not evidence.old_heading(observed)
            assert validate.evidence_errors(VAULT, observed, idx, records) == []
            assert validate.evidence_errors(VAULT, observed + chr(10) + '## 이력' + chr(10)) == ['Observation section is not at the end of the node']
            assert rechecks.evidence_span('x' + chr(10) + '## 관측' + chr(10) + '- a') is None
            assert rechecks.evidence_span('x' + chr(10) + '# 근거' + chr(10) + '- a') is None
            fm = '---' + chr(10) + 'id: x' + chr(10) + '---' + chr(10)
            assert rechecks.state((fm + longer).encode(), rechecks.MIGRATION_HEADS) == rechecks.state((fm + observed).encode())
            assert rechecks.state((fm + longer).encode()) != rechecks.state((fm + observed).encode())
            # a node named 관측 whose body opens with its own `# 관측` title: the claim is not a section,
            # so editing it changes the state and still reaches the nodes that derive from it (#310 review)
            titled = '# 관측' + chr(10) + chr(10) + '주장 A.' + chr(10)
            assert rechecks.evidence_span(titled) is None
            assert validate.evidence_errors(VAULT, titled) == []
            assert rechecks.state((fm + titled).encode()) != rechecks.state((fm + titled.replace('A', 'B')).encode())
            # a `# 관측` section added after a legacy `## 근거` one: the engine reads only the new section, and the
            # older lines stay body text; the migration, which reads the old heading, sees it stranded (#311 review)
            stranded = longer + chr(10) + chr(10) + '# 관측' + chr(10) + chr(10) + '- 2026-11-09 · `c38d8ef20#1` · 지지 — new'
            assert validate.evidence_errors(VAULT, stranded, idx, records) == []
            assert evidence.coordinates(stranded) == ['c38d8ef20#1'] and not evidence.old_heading(stranded)
            assert [v.text for v in evidence.violations(VAULT, stranded, idx, records, heads=rechecks.MIGRATION_HEADS)] == [
                'Observation section is not at the end of the node']
            # the write surface takes in neither form: a new trailing `## 근거` would fail the validator at once, and
            # a `# 관측` appended after an old section turns its lines into body text the migration no longer finds.
            # An old section that is already there does not block other edits, and renaming the heading by hand is
            # an ordinary write (#455 audit)
            from osk import node_checks, write
            assert [v.key for v in evidence.old_heads(longer)] == [evidence.OLD_HEAD + ': end']
            assert [v.key for v in evidence.old_heads(stranded)] == [evidence.OLD_HEAD + ': earlier']
            assert evidence.old_heads(observed) == [] and evidence.old_heads('x' + chr(10) + '### 근거') == []
            assert node_checks.new_violations(VAULT, longer, None, idx)[0].startswith(evidence.OLD_HEAD)
            assert node_checks.new_violations(VAULT, stranded, longer, idx)[0].startswith(evidence.OLD_HEAD)
            assert node_checks.new_violations(VAULT, longer + chr(10) + 'more', longer, idx) == []
            assert node_checks.new_violations(VAULT, observed, longer, idx) == []
            try:
                write.create_node(VAULT, 'OldHead', 's', 'claim' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10) + 'because',
                                  'm', space='00_Scope/W1')
                raise AssertionError('a new trailing `## 근거` was written')
            except write.WriteError as e:
                assert e.violations[0].startswith(evidence.OLD_HEAD) and 'doctor --migrate' in e.violations[-1], e.violations
            assert not (VAULT.root / '00_Scope/W1/OldHead.md').exists()
            # a hub that still ends in an old section takes its child link before that section, as it does before
            # `# 관측`: inside it the link would become a malformed observation line once the heading is renamed
            hub = 'hub text' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10) + '- 2026-10-05 · `c38d8ef20#1` · 지지 — h' + chr(10)
            linked = write._append_hub_link(hub, 'Child')
            assert linked.index('- [[Child]]') < linked.index('## 근거') and linked.endswith('지지 — h' + chr(10)), linked
            assert evidence.old_heads(linked) == evidence.old_heads(hub)
            # a non-node left in derived-from is an old format, not an evidence-section violation; a node there is not
            assert validate.evidence_errors(VAULT, 'x', idx) == []
            assert old_formats.derived(['N', first['round_refs'][0]], idx) == [first['round_refs'][0]]
            moved = chr(10).join(['x', '', '# 관측', '', '- a', '', '## 이력', '', 'y'])
            assert validate.evidence_errors(VAULT, moved) == ['Observation section is not at the end of the node']
            # any list marker is a list item
            starred = chr(10).join(['x', '', '# 관측', '', '* 2026-10-05 · `c38d8ef20#1` · 지지 — star'])
            assert validate.evidence_errors(VAULT, starred)[0].startswith('Malformed observation line: * 2026'), 'a * item was skipped'
            nested = chr(10).join(['x', '', '# 관측', '', '- 2026-10-05 · `c38d8ef20#1` · 지지 — fine',
                                   '    * 2026-10-05 · `c38d8ef20#1` · 지지 — nested', 'a paragraph'])
            errs = validate.evidence_errors(VAULT, nested)
            assert [e.split(':')[0] for e in errs] == ['Malformed observation line'] * 2, errs
            quoted = chr(10).join(['x', '', '> # 관측', '>', '> - a'])
            assert validate.evidence_errors(VAULT, quoted) == [], 'a quoted heading was read as the section'
            node('A', body=chr(10).join(['A claim.', '', '# 관측', '', '- 2026-10-05 · `deadbeef#2` — none',
                                         '- 2026-10-05 · `https://source.invalid/policy` — url',
                                         '- 2026-10-05 · `brain:wiki/x.md` — held']))
            # B was written before v5.4 with a round in derived-from; writes no longer add one
            from unittest import mock
            assert 'derived-from accepts only nodes' in str(node_checks.check_edges(VAULT, {'derived-from': first['round_refs'][0]}, idx))
            with mock.patch.object(node_checks, 'check_edges', return_value=[]):
                assert write.create_node(VAULT, 'B', 'B', 'B claim.', 'gpt-6-astra', space='00_Scope/W1',
                                         edges={'derived-from': first['round_refs'][0]})['ok']
            from osk import roots
            roots.declare(VAULT, 'brain', 'wiki')
            rep = validate.run(VAULT, cli.published_tools)
            assert rep['evidence_section_checks'] == {'url': 'format_only', 'claim_support': 'not_checked'}
            # a non-node left in derived-from is an old format: counted by node, and a failure whatever is activated
            assert list(rep['evidence_section']) == ['A'] and rep['evidence_section_leftovers'] == 1, rep['evidence_section']
            assert rep['old_formats'] == {'records': 0, 'headings': 0, 'derived': 1}, rep['old_formats']
            assert [e for d in rep['fail'] for e in d.get('Legacy formats', [])] == [
                '00_Scope/W1/B.md: ' + old_formats.LABEL['derived'] + ' — ' + old_formats.FIX], rep['fail']
            # a declared root that is not on this device is held, not a violation (Mechanism §6-1 4)
            assert rep['evidence_section']['A'] == ['Record not found: deadbeef#2'], rep['evidence_section']
            assert rep['evidence_section_held'] == {'brain': 'No path mapping on this device'}, rep['evidence_section_held']
            assert not rep['evidence_section_active']
            assert not any('Evidence section' in f for d in rep['fail'] for f in d), rep['fail']
            core.ledger_append(VAULT.validators, {'kind': 'activate', 'rule': 'evidence-section'})
            assert any('Evidence section' in f for d in validate.run(VAULT, cli.published_tools)['fail'] for f in d), 'an active rule did not count'
        """)

    def test_a_clean_rule_without_records_turns_itself_on_once_a_day(self):
        # Bylaws §11(3), Mechanism §6-1(2): a rule with violations stays report-only; once clean it is
        # activated at the next daily check, and a rule the user turned off is never turned back on.
        self.check_case("""
            from osk import response_growth
            day = 24 * 3600
            node('A', body='A claim.')
            path = next((VAULT.root / '00_Scope/W1').glob('A.md'))   # the surface refuses a malformed line (#321)
            path.write_bytes(path.read_bytes().replace(b'A claim.', chr(10).join(
                ['A claim.', '', '# 관측', '', '- not a line']).encode()))
            assert 'evidence-section' not in validate.auto_activate(VAULT, now=day)
            assert not validate.validator_active(VAULT, 'evidence-section')
            assert write.update_node(VAULT, 'A', old_text='- not a line',
                                     new_text='- 2026-11-01 · `https://example.com/a` — a page')['ok']
            assert validate.auto_activate(VAULT, now=day + 60) == [], 'checked twice in a day'
            assert 'evidence-section' in validate.auto_activate(VAULT, now=2 * day + 60)
            assert validate.validator_active(VAULT, 'evidence-section')
            assert core.ledger_read(VAULT.validators)[-1]['reason'] == validate.AUTO_REASON
            core.ledger_append(VAULT.validators, {'kind': 'deactivate', 'rule': 'evidence-section'})
            assert validate.auto_activate(VAULT, now=9 * day) == [] and not validate.validator_active(VAULT, 'evidence-section')
            # the hooks' background worker is where it runs on every install
            import contextlib
            from unittest import mock
            from osk import conversation_capture, conversation_state
            conversation_state.state_path(VAULT, 'claude', 's').parent.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(conversation_capture, 'hook_source', return_value=('claude', 's', None)), \\
                 mock.patch.object(conversation_capture, 'capture_due', return_value=False), \\
                 mock.patch.object(conversation_state, 'state_lock', lambda *a: contextlib.nullcontext(None)), \\
                 mock.patch.object(conversation_state, 'load_state', lambda *a: {}), \\
                 mock.patch.object(response_growth, '_probe_due', return_value=False), \\
                 mock.patch.object(validate, 'auto_activate') as auto:
                response_growth.after_hook(VAULT, {'session': 'k'})
            assert auto.called
        """)

    def test_a_user_deactivation_that_lands_during_the_check_is_kept(self):
        # Mechanism §6-1(2): the engine never overturns a user's record — the CLI does not take the
        # mutation lock, so the ledger lock (`expect`) is where an activation backs off.
        self.check_case("""
            from unittest import mock
            real = core.ledger_append
            def user_first(path, record, expect=None):
                # the user's `--deactivate` lands right before the activation takes the ledger lock
                if record.get('rule') == 'evidence-section':
                    real(VAULT.validators, {'kind': 'deactivate', 'rule': 'evidence-section'})
                return real(path, record, expect)
            with mock.patch.object(validate, 'ledger_append', user_first):
                assert 'evidence-section' not in validate.auto_activate(VAULT, now=24 * 3600)
            assert not validate.validator_active(VAULT, 'evidence-section')
            assert [r['kind'] for r in core.ledger_read(VAULT.validators) if r['rule'] == 'evidence-section'] == ['deactivate']
        """)

    def test_an_anchor_written_before_tag_spacing_still_matches(self):
        # #292: writes space `#123` off a following letter (Obsidian tag defence), so the text an agent
        # just wrote is not what is stored. An anchor copied from what the agent wrote still matches.
        self.check_case("""
            from osk import contract, scope_memory as sm
            node('A', body='이슈 #275와 #12-alpha를 고친다.')
            path = next((VAULT.root / '00_Scope/W1').glob('A.md'))
            assert '#275 와 #12 -alpha' in contract.parse(path).body, contract.parse(path).body
            r = write.update_node(VAULT, 'A', old_text='#275와 #12-alpha', new_text='#275와 #12-beta')
            assert r['ok'] and '#275 와 #12 -beta' in contract.parse(path).body, r
            h = sm.read(VAULT, 'p', space='00_Scope/W1')['hash']
            assert sm.replace(VAULT, 'p', text='# W1' + chr(10) + '- 이슈 #275와 연결', expect_hash=h, space='00_Scope/W1')['ok']
            r = sm.replace(VAULT, 'p', edits=[{'old_text': '#275와 연결', 'new_text': '#275와 이음'}], space='00_Scope/W1')
            assert r['ok'] and '#275 와 이음' in sm.read(VAULT, 'p', space='00_Scope/W1')['text'], r
        """)

    def test_a_scope_node_may_cite_a_ledger_record(self):
        # Constitution 8(3): a Scope node may reference any non-node. The ledger sits under Workbench but
        # is an institutional record (Workbench contract 2.3), not work state, so it is no cross-scope reference.
        self.check_case("""
            core.ledger_append(VAULT.validators, {'kind': 'activate', 'rule': 'evidence-section'})
            ledger = VAULT.validators.relative_to(VAULT.root).as_posix()
            node('A', body=chr(10).join(['A claim.', '', '# 관측', '',
                                         '- 2026-11-01 · `' + ledger + '` — 활성화 기록']))
            rep = validate.run(VAULT, cli.published_tools)
            assert not any('scope 간' in f for d in rep['fail'] for v in d.values() for f in v), rep['fail']
            assert 'A' not in rep.get('evidence_section', {}), rep.get('evidence_section')
        """)

    @on_every_system
    def test_evidence_migration_moves_non_node_derived_from_into_support_lines(self):
        # Constitution 8(5·6)·14(8·9), Mechanism §5: each non-node derived-from entry becomes a `지지` line at
        # the node end, dated by the commit that brought the round (or put the entry in the frontmatter — not
        # the earlier body mention) and showing the cite note, else the user's words. An uncommitted round has
        # no date and stays. A covered entry only leaves the frontmatter and a node entry stays. The related
        # state does not change, each node is logged before it is written, and a rerun has nothing.
        self.check_case("""
            import os, subprocess
            from osk import evidence, evidence_migration as em, old_formats, raw, rechecks
            def git(*a, when=None):
                env = dict(os.environ, **({'GIT_AUTHOR_DATE': when, 'GIT_COMMITTER_DATE': when} if when else {}))
                return subprocess.run(['git', '-C', str(VAULT.root), *a], check=True, capture_output=True,
                                      text=True, env=env).stdout.strip()
            git('init', '-q'); git('config', 'user.email', 't@t'); git('config', 'user.name', 't')
            claude = 'claude-c38d8ef2' + '0' * 24
            rounds = raw.append_rounds(VAULT, 'repo/ev', claude, [
                {'user': '<system-reminder>알림</system-reminder>' + '첫 질문입니다 ' * 9, 'agent': '긴 답'},
                {'user': '둘째 질문', 'agent': '답'}], '00_Scope/W1')['round_refs']
            noted = raw.append_rounds(VAULT, 'repo/ev', claude, [{'user': '셋째 질문', 'agent': '인용 요지 #272의 결정'}],
                                      cited={'harness': 'claude', 'conversation': 'c1', 'turn': 't1'})['round_refs'][0]
            notice = raw.append_rounds(VAULT, 'repo/ev', claude, [{'user': '<task-notification><task-id>b1</task-id>'
                                       '</task-notification>', 'agent': '작업이 끝나 결과를 정리했다'}])['round_refs'][0]
            (VAULT.root / '_sources').mkdir(exist_ok=True)
            (VAULT.root / '_sources' / 'r.md').write_text('# 결과' + chr(10) + 'x' + chr(10), encoding='utf-8')
            section = chr(10).join(['', '', '# 관측', '', '- 2026-10-05 · `c38d8ef2#2` — 이미 있다'])
            url = 'https://example.com/docs/page.md'
            node('N')
            node('A', body='주장 A. 출처는 ' + url)
            node('B', body='주장 B.' + section)
            node('C')       # a section after the evidence section: content from before the write check refused it
            c_path = VAULT.root / '00_Scope/W1/C.md'
            c_path.write_bytes(nodefile.render(contract.parse(c_path).meta, '주장 C.' + section + chr(10) + chr(10)
                                               + '## 이력' + chr(10) + chr(10) + 'y'))
            git('add', '-A'); git('commit', '-qm', 'early', when='2026-01-01T12:00:00+09:00')
            def legacy(title, refs):
                p = VAULT.root / '00_Scope/W1' / (title + '.md')
                n = contract.parse(p)
                p.write_bytes(nodefile.render({**n.meta, 'derived-from': refs}, n.body))
                return p
            missing, late = rounds[0].replace('#1', '#9'), rounds[0].replace('#1', '#5')
            a = legacy('A', ['[[N]]', rounds[0], noted, '[[_sources/r.md]]', '[[' + url + ']]', missing, late])
            b = legacy('B', [rounds[1], rounds[0], notice])
            c = legacy('C', [rounds[0]])
            git('add', '-A'); git('commit', '-qm', 'seed', when='2026-02-01T12:00:00+09:00')
            assert raw.append_rounds(VAULT, 'repo/ev', claude, [{'user': '늦은 질문', 'agent': '답'}])['round_refs'] == [late]
            state = {p: rechecks.state(p.read_bytes()) for p in (a, b, c)}
            # the engine does not read these entries; the old-format check reports every node that holds one
            assert old_formats.scan(VAULT)['derived'] == ['00_Scope/W1/A.md', '00_Scope/W1/B.md', '00_Scope/W1/C.md']
            assert evidence.cited_rounds(VAULT, contract.parse(b).body) == {raw.canonical_ref(VAULT, rounds[1])}
            seen = em.plan(VAULT)
            holds = [it for n in seen['nodes'] for it in n['items'] if it['action'] == 'hold']
            assert (sum(1 for n in seen['nodes'] if n['new']), seen['counts']) == (
                2, {'line': 6, 'covered': 1, 'hold': 3}), seen['counts']
            assert sorted(h['reason'].split(':')[0] for h in holds) == sorted([
                'Cannot append an evidence section to the node without changing its existing body', 'Cannot determine the date — no matching entry in Git history', 'Round not found']), holds
            assert not em.events_path(VAULT).exists()
            done = em.apply(VAULT)
            assert (done['nodes'], done['line'], done['covered'], done['hold']) == (2, 6, 1, 3), done
            assert all(rechecks.state(p.read_bytes()) == state[p] for p in (a, b, c)), 'the related state changed'
            na, nb = contract.parse(a), contract.parse(b)
            assert na.meta['derived-from'] == ['[[N]]', missing, late] and 'derived-from' not in nb.meta, (na.meta, nb.meta)
            assert evidence.coordinates(na.body) == ['c38d8ef2#1', 'c38d8ef2#3', '_sources/r.md', url], na.body
            # rounds date from the commit that brought them; the file and the URL from the commit that put them
            # in the frontmatter, not the earlier body mention
            first = '- 2026-01-01 · `c38d8ef2#1` — ' + ('첫 질문입니다 ' * 9)[:50].rstrip() + '…'
            lines = na.body.rstrip(chr(10)).split(chr(10))
            assert lines[-7:-4] == ['주장 A. 출처는 ' + url, '# Observations', ''] and lines[-4] == first, lines
            assert lines[-3] == '- 2026-01-01 · `c38d8ef2#3` — 인용 요지 #272 의 결정', lines
            assert lines[-2:] == ['- 2026-02-01 · `_sources/r.md` — r.md',
                                  '- 2026-02-01 · `' + url + '` — page.md'], lines
            assert nb.body.rstrip(chr(10)).split(chr(10))[-3:] == [
                '- 2026-10-05 · `c38d8ef2#2` — 이미 있다', first,
                '- 2026-01-01 · `c38d8ef2#4` — 작업이 끝나 결과를 정리했다'], nb.body
            assert validate.evidence_errors(VAULT, nb.body) == []
            # what a migration holds stays where it was, and is still reported
            assert old_formats.scan(VAULT)['derived'] == ['00_Scope/W1/A.md', '00_Scope/W1/C.md']
            events = [r for r in core.ledger_read(em.events_path(VAULT)) if r.get('rule') == em.RULE]
            assert [(e['source'], e['after']) for e in events] == [
                (p.relative_to(VAULT.root).as_posix(), core.sha256_file(p)) for p in (a, b)], events
            manifest = (VAULT.root / done['manifest']).read_text(encoding='utf-8')
            assert '## Results' in manifest and 'Deferred — Round not found' in manifest, manifest
            assert em.plan(VAULT)['counts'] == {'line': 0, 'covered': 0, 'hold': 3}, 'a rerun moved something again'
            from unittest.mock import patch
            from osk import doctor
            with patch.object(em, 'plan', wraps=em.plan) as read:
                held = [it for it in doctor._vault(VAULT) if it['check'] == 'Deferred legacy formats']
                read.assert_called_once_with(VAULT, idx=None)
            assert len(held) == 3, held
        """)

    def test_doctor_reports_and_applies_the_remaining_migrations(self):
        # 2026-11-09 user decision: compatibility and bulk migrations live in `osk doctor` — the report only
        # reads, `--migrate` applies them in order. v5.6 renames the `## 근거` heading to `# 관측` without
        # touching the claim, the lines, the frontmatter or the related state. A body that opens with
        # `## 근거` would read `# 관측` as its own title, so it is held and keeps the legacy heading.
        self.check_case("""
            from osk import doctor, evidence_migration as em, rechecks
            line = '- 2026-11-09 · `https://example.com/a` — page'
            old_node('L', '주장 L.' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10) + line)
            old_node('T', '## 근거' + chr(10) + chr(10) + line)
            node('O', body='주장 O.' + chr(10) + chr(10) + '# 관측' + chr(10) + chr(10) + line)
            old_node('Tab', '주장 Tab.' + chr(10) + chr(10) + '##' + chr(9) + '근거' + chr(10) + chr(10) + line)
            # X is cited by heading range: an H1 `# 관측` would close the range of `# X`, so it is held
            old_node('X', '# X' + chr(10) + chr(10) + '주장 X.' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10) + line)
            assert write.create_node(VAULT, 'C', 'C', 'C relies on X.', 'gpt-6-astra', space='00_Scope/W1',
                                     edges={'derived-from': 'X#X'})['ok']
            # Y's section is only linked from another body, not cited: the link would lose its anchor (#311 review)
            old_node('Y', '주장 Y.' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10) + line)
            node('D', body='D reads [[Y#근거]].')
            paths = {t: VAULT.root / '00_Scope/W1' / (t + '.md') for t in ('L', 'T', 'O', 'Tab', 'X', 'Y')}
            tab = paths['Tab']
            tab.write_bytes(tab.read_bytes().replace(b'\\r\\n', b'\\n').replace(b'\\n', b'\\r\\n'))
            before = {t: p.read_bytes() for t, p in paths.items()}
            # the engine reads none of these sections; the old-format check names each node that keeps the heading
            from osk import evidence, old_formats
            assert evidence.lines(contract.parse(paths['L']).body) == [] and len(evidence.lines(contract.parse(paths['O']).body)) == 1
            assert old_formats.scan(VAULT)['headings'] == ['00_Scope/W1/' + t + '.md' for t in ('L', 'T', 'Tab', 'X', 'Y')]
            vault = {i['check']: i for i in doctor._vault(VAULT)}
            heading = next(i for k, i in vault.items() if '# 관측' in k)
            assert heading['level'] == 'warn' and 'Items to migrate: 2' in heading['detail'] and '--migrate' in heading['fix'], vault
            assert all(p.read_bytes() == before[t] for t, p in paths.items()), 'the report wrote'
            # An explicit preview reads the targets; nothing moves yet.
            plan, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and plan['ok'] and 'approval_required' not in plan and [m[0] for m in plan['plan']['migrations']] == [
                heading['check']] and len(plan['plan']['migrations'][0][1]) == 2, plan
            assert all(p.read_bytes() == before[t] for t, p in paths.items()), 'the plan wrote'
            # The apply re-plans under the lock; an unplanned node stops it before any write (#313 review).
            only_l = [t for t in plan['plan']['migrations'][0][1] if t[0].endswith('/L.md')]
            try:
                em.heading_apply(VAULT, expect=only_l)
            except RuntimeError as e:
                assert 'Tab.md' in str(e), e
            else:
                raise AssertionError('migrated an unplanned node')
            # A node changed after planning stops it too (#313 review, round 2).
            stale = [[p, 'sha256:0' if p.endswith('/L.md') else h] for p, h in plan['plan']['migrations'][0][1]]
            try:
                em.heading_apply(VAULT, expect=stale)
            except RuntimeError as e:
                assert 'L.md' in str(e) and 'Tab.md' not in str(e), e
            else:
                raise AssertionError('migrated a node that changed during the run')
            assert all(p.read_bytes() == before[t] for t, p in paths.items()), 'the refused apply wrote'
            assert not list(em.events_path(VAULT).parent.glob('observation-heading-*')), 'the refused apply opened a manifest'
            done, code = doctor.migrate(VAULT)
            assert code == 0 and [d['migration'] for d in done['applied']] == [heading['check']], done
            assert (done['applied'][0]['nodes'], done['applied'][0]['holds']) == (2, 3), done
            new = paths['L'].read_bytes()
            assert new == before['L'].replace('## 근거'.encode(), '# 관측'.encode()), new
            assert rechecks.state(new) == rechecks.state(before['L'], rechecks.MIGRATION_HEADS)
            assert len(evidence.lines(contract.parse(paths['L']).body)) == 1
            assert old_formats.scan(VAULT)['headings'] == ['00_Scope/W1/' + t + '.md' for t in ('T', 'X', 'Y')]   # held
            assert paths['Tab'].read_bytes() == before['Tab'].replace(('##' + chr(9) + '근거').encode(), '# 관측'.encode())
            assert all(paths[t].read_bytes() == before[t] for t in ('T', 'O', 'X', 'Y'))
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'the migration made recheck candidates'
            manifest = (VAULT.root / done['applied'][0]['manifest']).read_text(encoding='utf-8')
            assert '`00_Scope/W1/X.md` → Deferred — Referenced by heading (`#X`)' in manifest, manifest
            assert '`00_Scope/W1/Y.md` → Deferred — Referenced by heading (`#근거`)' in manifest, manifest
            assert sorted(e['source'] for e in core.ledger_read(em.events_path(VAULT))
                          if e.get('rule') == em.HEADING_RULE) == ['00_Scope/W1/L.md', '00_Scope/W1/Tab.md']
            # what the migration held stays an old format the engine does not read: doctor names each with its reason
            from unittest.mock import patch
            with patch.object(em, 'heading_plan', wraps=em.heading_plan) as read:
                after = doctor._vault(VAULT)
                read.assert_called_once_with(VAULT, idx=None)
            assert all(i['level'] == 'ok' for i in after if i['check'] != 'Deferred legacy formats'), after
            assert sorted(i['detail'].split(' — ')[0] for i in after if i['check'] == 'Deferred legacy formats') == [
                '00_Scope/W1/T.md', '00_Scope/W1/X.md', '00_Scope/W1/Y.md'], after
            # nothing left: a rerun applies nothing and opens no empty manifest
            assert doctor.migrate(VAULT) == ({'ok': True, 'applied': []}, 0)
            assert len(list(em.events_path(VAULT).parent.glob('observation-heading-*.txt'))) == 1
        """)

    def test_ordinary_english_headings_are_not_migrated_or_repaired(self):
        self.check_case("""
            from osk import doctor, evidence, evidence_migration as em, evidence_repair as er
            line = '- 2026-12-03 · `https://example.com/` — result'
            for head in ('# Observations', '## Evidence'):
                title = head.split()[-1]
                ordinary = chr(10).join(['Claim', '', head, 'Notes in prose.'])
                mixed = ordinary + chr(10) + line
                old_node(title, ordinary)
                old_node(title + 'Mixed', mixed)
                assert not evidence.violations(VAULT, ordinary)
                assert not evidence.old_heads(ordinary)
                assert not evidence.violations(VAULT, ordinary + chr(10) + '# Conclusion')
                assert not er._stray_sections(ordinary + chr(10) + '# Conclusion')
                assert 'manually' in evidence.violations(VAULT, mixed)[0].text
            assert not em.heading_plan(VAULT)
            for demote in (False, True):
                plans = er.plan(VAULT, demote=demote)
                assert len(plans) == 2 and all(not p['new'] and p['remaining'] for p in plans), plans
                assert all([r['kind'] for r in p['rest']] == ['mixed'] for p in plans), plans
                report, code = doctor.repair(VAULT, demote=demote)
                assert code == 0 and report['applied'] is None, report
                assert report['work_order']['kinds'] == {'mixed': 2}, report
                assert 'ask the user' in report['remaining_instruction'], report
                orders = (VAULT.root / report['work_order']['file']).read_text(encoding='utf-8')
                for head in ('# Observations', '## Evidence'):
                    assert head in orders and head.split()[-1] + 'Mixed.md' in orders, orders
                assert 'Ask the user' in orders and 'rewrite it in the observation section' not in orders, orders
        """)

    def test_english_legacy_heading_preserves_claim_and_existing_korean_section(self):
        self.check_case("""
            from osk import evidence_migration as em, rechecks
            line = '- 2026-12-03 · `https://example.com/` — result'
            old_node('English', chr(10).join(['Claim', '', '## Evidence', '', line]))
            old_node('Korean', chr(10).join(['주장', '', '# 관측', '', line]))
            folder = VAULT.root / '00_Scope/W1'
            target, existing = folder / 'English.md', folder / 'Korean.md'
            before, untouched = target.read_bytes(), existing.read_bytes()
            plan = em.heading_plan(VAULT)
            assert len(plan) == 1 and plan[0]['id'] == contract.parse(target).id, plan
            assert target.read_bytes() == before
            result = em.heading_apply(VAULT)
            assert result['nodes'] == 1 and existing.read_bytes() == untouched, result
            after = target.read_bytes()
            assert after == before.replace(b'## Evidence', b'# Observations')
            assert rechecks.state(after) == rechecks.state(before, rechecks.MIGRATION_HEADS)
            assert not em.heading_plan(VAULT)
        """)

    @on_every_system
    def test_doctor_migrates_evidence_before_moving_old_place_records(self):
        # The evidence migration dates a round by `git blame` on the record's current path, so a record
        # moved first is untracked there and its entry is held. `doctor --migrate` migrates first; the
        # record move (#308) is one of its migrations since the two doctor commands became one.
        self.check_case("""
            import subprocess
            from osk import doctor, evidence, raw
            def git(*a):
                subprocess.run(['git', '-C', str(VAULT.root), *a], check=True, capture_output=True)
            git('init', '-q'); git('config', 'user.email', 't@t'); git('config', 'user.name', 't')
            name = 'claude-c38d8ef2' + '0' * 24
            old = VAULT.root / '00_Scope/W1/_raw/.records'
            old.mkdir(parents=True)
            (old / (name + '.txt')).write_bytes(raw.round_block(1, '옛 자리의 질문', '답').encode())
            # A also keeps the legacy `## 근거` heading: the v5.4 lines land in it, then the v5.6 rename takes
            # A at the hash v5.4 wrote — carry the previous migration's actual result forward.
            old_node('A', '주장 A.' + chr(10) + chr(10) + '## 근거' + chr(10) + chr(10)
                     + '- 2026-11-09 · `https://example.com/a` — page')
            a = VAULT.root / '00_Scope/W1/A.md'
            n = contract.parse(a)
            a.write_bytes(nodefile.render({**n.meta, 'derived-from': ['00_Scope/W1/_raw/.records/' + name + '.txt#1']}, n.body))
            git('add', '-A'); git('commit', '-qm', 'seed')
            v54, v52 = 'Non-node derived-from → observation line (v5.4)', 'Citation records in the old location → `_cited/` at the vault root (v5.2)'
            v56 = 'Observation heading: `## 근거` → `# 관측` (v5.6)'
            plan, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and [m[0] for m in plan['plan']['migrations']] == [v54, v52, v56], plan
            # The apply plans afresh and picks up a second old-place record added after preview.
            other = 'claude-d48d8ef2' + '0' * 24
            (old / (other + '.txt')).write_bytes(raw.round_block(1, '또 다른 질문', '답').encode())
            rep, code = doctor.migrate(VAULT)
            applied = {a['migration']: a for a in rep['applied']}
            assert code == 0 and list(applied) == [v54, v52, v56], rep
            assert applied[v52]['count'] == 2 and applied[v54]['nodes'] == 1 and applied[v56]['nodes'] == 1, applied
            manifests = [VAULT.root / item['manifest'] for item in applied.values()]
            assert all(p.suffix == '.txt' and p.is_file() for p in manifests), manifests
            na = contract.parse(a)
            assert 'derived-from' not in na.meta and 'c38d8ef2#1' in evidence.coordinates(na.body), na.body
            assert '# 관측' in na.body and '## 근거' not in na.body, na.body
            assert raw.locate_record(VAULT, name) == VAULT.root / '_cited/.records' / (name + '.txt')
            assert doctor.migrate(VAULT) == ({'ok': True, 'applied': []}, 0)
        """)

    def test_a_loop_keeps_node_identity_when_bodies_match(self):
        self.check_case("""
            from osk import rechecks
            node('A')
            for title in ('B', 'X'):
                assert write.create_node(VAULT, title, title, 'Old ' + title + '.', 'gpt-6-astra', space='00_Scope/W1',
                                         edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', add_edges={'derived-from': ['B', 'X']})
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            write.update_node(VAULT, 'B', old_text='Old B.', new_text='The same claim.',
                              rechecked=['A'])
            write.update_node(VAULT, 'X', old_text='Old X.', new_text='The same claim.')
            loops = {i['target']: i['loop'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0] if i['node'] == 'A'}
            assert loops == {'[[B]]': ['A', 'B'], '[[X]]': []}, loops
        """)

    def test_recheck_pick_rotates_by_attempts_in_a_fork_scope(self):
        self.check_case("""
            node('A')
            for title in ('B1', 'B2'):
                assert write.create_node(VAULT, title, title, title + ' relies on A.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            first = growth_plan.pick_rechecks(VAULT, graph.Index(VAULT), 1, 'W1')
            register({**growth_plan.plan(VAULT, 3), 'scope_jobs': [], 'recheck_jobs': first})
            again = growth_plan.pick_rechecks(VAULT, graph.Index(VAULT), 1, 'W1')
            assert {first[0]['node'], again[0]['node']} == {'B1', 'B2'}, (first, again)
        """)

    def test_reviews_keep_current_claims_and_bind_existing_ones_by_evidence_line(self):
        # 2026-10-05: an old round must not roll back a newer claim, and a round that only
        # confirms an existing claim can be acknowledged in the ledger.
        self.check_case("""
            from osk import integration, conversation_capture, conversation_cite, conversation_review, conversation_state
            node('A')
            worker = growth.prompt(VAULT, growth_plan.plan(VAULT, 3))
            assert 'never replace, weaken or reorder a current claim' in worker
            assert '`# Observations` section' in worker and 'covered_by' in worker and '42cf0fc0#1' in worker
            path = VAULT.root / 'held.jsonl'
            rows = [{'type':'user','sessionId':'held','uuid':'u1','message':{'role':'user','content':'question'}},
                    {'type':'assistant','sessionId':'held','uuid':'a1','message':{'role':'assistant','id':'m1',
                     'content':[{'type':'text','text':'answer'}],'stop_reason':'end_turn'}}]
            path.write_text(''.join(json.dumps(r) + '\\n' for r in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude','held',str(path),'held-project',space='00_Scope/W1')['ok']
            own = integration.prompt(VAULT, 'claude','held')['text']
            assert integration.OBSERVATION_RULES in own and integration.OBSERVATION_RULES in worker
            assert '`# Observations` section' in own and 'covered_by' in own and '`42cf0fc0#1`' in own
        """)

    def test_engine_aligns_observation_dates_checks_validator_and_doctor_migrates(self):
        # #442 stage 2: write auto-aligns round observation dates to cited `turn_date`, warns when
        # a new node's title carries today's execution date while all cited rounds predate it,
        # validator catches hand-edited date drift, and `doctor --migrate` fixes legacy undated
        # citations from local transcripts without changing related state or triggering rechecks.
        self.check_case("""
            import json
            from osk import (contract, core, doctor, evidence, evidence_migration as em, graph, raw,
                             rechecks, validate, write, conversation_capture, conversation_cite)
            # 1. Two Claude turns across consecutive KST days.
            tpath = VAULT.root.parent / 'dates-claude.jsonl'
            rows = [
                {'type': 'user', 'sessionId': 'd-sid', 'uuid': 'u1', 'isSidechain': False,
                 'timestamp': '2026-10-15T01:00:00Z', 'message': {'role': 'user', 'content': 'q1'}},
                {'type': 'assistant', 'sessionId': 'd-sid', 'uuid': 'a1', 'isSidechain': False,
                 'timestamp': '2026-10-15T01:00:05Z',
                 'message': {'role': 'assistant', 'id': 'm1', 'stop_reason': 'end_turn',
                             'content': [{'type': 'text', 'text': 'ans1'}]}},
                {'type': 'user', 'sessionId': 'd-sid', 'uuid': 'u2', 'isSidechain': False,
                 'timestamp': '2026-10-15T16:00:00Z', 'message': {'role': 'user', 'content': 'q2'}},
                {'type': 'assistant', 'sessionId': 'd-sid', 'uuid': 'a2', 'isSidechain': False,
                 'timestamp': '2026-10-15T16:00:05Z',
                 'message': {'role': 'assistant', 'id': 'm2', 'stop_reason': 'end_turn',
                             'content': [{'type': 'text', 'text': 'ans2'}]}},
            ]
            tpath.write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', 'd-sid', str(tpath), 'proj', space='00_Scope/W1')['ok']
            c1 = conversation_cite.cite(VAULT, 'claude/d-sid', turn='u1', note='first')
            c2 = conversation_cite.cite(VAULT, 'claude/d-sid', turn='u2', note='second')
            assert (c1['turn_date'], c2['turn_date']) == ('2026-10-15', '2026-10-16'), (c1, c2)
            coord1, coord2 = c1['coordinate'], c2['coordinate']
            rng = coord1.split('#')[0] + '#1–2'

            # 2. create_node auto-aligns wrong date and warns on execution-date title.
            today = core.now_kst()[:10]
            r = write.create_node(VAULT, f'{today} 측정 정리', '측정 정리',
                                  f'주장.\\n\\n# 관측\\n\\n- {today} · `{coord1}` — 첫 관측',
                                  'gpt-6-astra', space='00_Scope/W1')
            assert r['ok'], r
            assert r['observation_dates_adjusted'] == [{'coordinate': coord1, 'was': today, 'fixed': '2026-10-15'}], r
            assert 'title_date_note' in r and '2026-10-15' in r['title_date_note'], r
            p1 = VAULT.root / r['path']
            assert f'- 2026-10-15 · `{coord1}` — 첫 관측' in contract.parse(p1).body

            # Short MM-DD title also warns, while an older year (2025-MM-DD) does not.
            mmdd = today[5:]
            r_short = write.create_node(VAULT, f'{mmdd} 결정', '결정',
                                        f'주장.\\n\\n# 관측\\n\\n- 2026-10-15 · `{coord1}` — 확인',
                                        'gpt-6-astra', space='00_Scope/W1')
            assert 'title_date_note' in r_short, r_short
            r_old = write.create_node(VAULT, f'2025-{mmdd} 옛 기록', '옛 기록',
                                      f'주장.\\n\\n# 관측\\n\\n- 2026-10-15 · `{coord1}` — 확인',
                                      'gpt-6-astra', space='00_Scope/W1')
            assert 'title_date_note' not in r_old, r_old

            # 3. update_node anchor edit auto-aligns single round and range dates.
            u = write.update_node(VAULT, f'{today} 측정 정리',
                                  old_text=f'- 2026-10-15 · `{coord1}` — 첫 관측',
                                  new_text=(f'- 2026-10-15 · `{coord1}` — 첫 관측\\n'
                                            f'- {today} · `{coord2}` — 둘째 관측\\n'
                                            f'- {today} · `{rng}` — 범위 관측'))
            assert u['ok'], u
            assert u['observation_dates_adjusted'] == [
                {'coordinate': coord2, 'was': today, 'fixed': '2026-10-16'},
                {'coordinate': rng, 'was': today, 'fixed': '2026-10-16'}], u
            body_u = contract.parse(p1).body
            assert f'- 2026-10-16 · `{coord2}` — 둘째 관측' in body_u
            assert f'- 2026-10-16 · `{rng}` — 범위 관측' in body_u
            assert validate.evidence_errors(VAULT, body_u) == []

            # 4. Validator catches hand-edited date drift (single and range).
            bad_single = body_u.replace(f'- 2026-10-15 · `{coord1}`', f'- 2026-11-30 · `{coord1}`')
            errs_s = validate.evidence_errors(VAULT, bad_single)
            assert any('Observation date mismatch' in e and '2026-10-15' in e and '2026-11-30' in e for e in errs_s), errs_s
            ok_range = body_u.replace(f'- 2026-10-16 · `{rng}`', f'- 2026-10-15 · `{rng}`')
            assert validate.evidence_errors(VAULT, ok_range) == []
            bad_range = body_u.replace(f'- 2026-10-16 · `{rng}`', f'- 2026-11-30 · `{rng}`')
            errs_r = validate.evidence_errors(VAULT, bad_range)
            assert any('Observation date mismatch' in e and '2026-10-15..2026-10-16' in e for e in errs_r), errs_r

            # 5. Historical pre-Stage-2 cited rounds (no turn_date in header): doctor fixes when
            # local transcript exists, leaves lines without a transcript untouched, and creates no rechecks.
            leg_path = VAULT.root.parent / 'legacy-claude.jsonl'
            leg_rows = [
                {'type': 'user', 'sessionId': 'leg-sid', 'uuid': 'lu1', 'isSidechain': False,
                 'timestamp': '2026-09-20T03:00:00Z', 'message': {'role': 'user', 'content': 'old q'}},
                {'type': 'assistant', 'sessionId': 'leg-sid', 'uuid': 'la1', 'isSidechain': False,
                 'timestamp': '2026-09-20T03:00:05Z',
                 'message': {'role': 'assistant', 'id': 'lm1', 'stop_reason': 'end_turn',
                             'content': [{'type': 'text', 'text': 'old a'}]}},
            ]
            leg_path.write_text(''.join(json.dumps(r) + chr(10) for r in leg_rows), encoding='utf-8')
            leg_rec = 'claude-a1111111' + '0' * 24
            gone_rec = 'claude-b2222222' + '0' * 24
            r_leg = raw.append_rounds(VAULT, 'proj', leg_rec, [{'user': 'old q', 'agent': 'gist'}],
                                      cited={'harness': 'claude', 'conversation': 'leg-sid', 'turn': 'lu1',
                                             'source': str(leg_path), 'user_by': 'engine'})
            r_gone = raw.append_rounds(VAULT, 'proj', gone_rec, [{'user': 'away q', 'agent': 'gist'}],
                                       cited={'harness': 'claude', 'conversation': 'gone-sid', 'turn': 'gu1',
                                              'source': str(VAULT.root.parent / 'missing.jsonl'), 'user_by': 'engine'})
            lc = raw.coordinate(VAULT, r_leg['path'], 1)
            gc = raw.coordinate(VAULT, r_gone['path'], 1)
            # Legacy rounds without turn_date do not fail validator.
            leg_body = (f'구판 주장.\\n\\n# 관측\\n\\n'
                        f'- 2026-11-01 · `{lc}` — 구판 인용\\n'
                        f'- 2026-11-01 · `{gc}` — 전사 없음')
            assert write.create_node(VAULT, 'LegacyNode', '구판', leg_body, 'gpt-6-astra', space='00_Scope/W1')['ok']
            assert write.create_node(VAULT, 'Downstream', '하위', 'LegacyNode에 기댄다.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'LegacyNode'})['ok']
            lp = VAULT.root / '00_Scope/W1/LegacyNode.md'
            before_bytes = lp.read_bytes()
            before_state = rechecks.state(before_bytes)
            before_updated = contract.parse(lp).meta['updated']
            assert validate.evidence_errors(VAULT, contract.parse(lp).body) == []

            vault_items = {i['check']: i for i in doctor._vault(VAULT)}
            date_item = next(i for k, i in vault_items.items() if 'observation line dates' in k)
            assert date_item['level'] == 'warn' and 'Items to migrate: 1' in date_item['detail'], vault_items
            assert lp.read_bytes() == before_bytes, 'doctor._vault mutated a node'

            plan, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and plan['ok'] and 'approval_required' not in plan and [m[0] for m in plan['plan']['migrations']] == [
                date_item['check']], plan
            done, code = doctor.migrate(VAULT)
            assert code == 0 and done['applied'][0]['nodes'] == 1 and done['applied'][0]['lines'] == 1, done
            after_bytes = lp.read_bytes()
            assert rechecks.state(after_bytes) == before_state, 'related state changed'
            assert contract.parse(lp).meta['updated'] == before_updated, 'updated timestamp changed'
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'date migration created recheck candidates'
            after_body = contract.parse(lp).body
            assert f'- 2026-09-20 · `{lc}` — 구판 인용' in after_body, after_body
            assert f'- 2026-11-01 · `{gc}` — 전사 없음' in after_body, after_body
            manifest = (VAULT.root / done['applied'][0]['manifest']).read_text(encoding='utf-8')
            assert f'`{lc}` 2026-11-01→2026-09-20' in manifest, manifest
            assert any(e.get('rule') == em.DATE_RULE and e.get('source') == '00_Scope/W1/LegacyNode.md'
                       for e in core.ledger_read(em.events_path(VAULT)))
            assert doctor.migrate(VAULT) == ({'ok': True, 'applied': []}, 0)

            # 6. Huge non-existent round ranges (#1-100000000) never expand unboundedly in round_dates/date_plan/write.
            huge = coord1.split('#')[0] + '#1–100000000'
            assert evidence.round_dates(VAULT, huge) == []
            r_huge = write.create_node(VAULT, 'HugeRange', '범위',
                                       f'주장.\\n\\n# 관측\\n\\n- 2026-12-01 · `{huge}` — 오타 범위',
                                       'gpt-6-astra', space='00_Scope/W1')
            assert r_huge['ok'] and 'observation_dates_adjusted' not in r_huge, r_huge
            assert em.date_plan(VAULT) == []
        """)

    def test_date_migration_preserves_pending_distillation_receipt_for_ack(self):
        # #442 PR review P2: migrating a pre-Stage-2 wrong observation date must carry over
        # matching local distillation journals so an un-ACKed receipt still acknowledges cleanly,
        # and an unrelated update_node must not rewrite pre-existing observation lines.
        self.check_case("""
            import json
            from osk import (contract, core, distillation as D, doctor, evidence, raw,
                             write, conversation_capture, conversation_review, conversation_state)
            sid = 'ack-mig-sid'
            tpath = VAULT.root.parent / (sid + '.jsonl')
            rows = [
                {'type': 'user', 'sessionId': sid, 'uuid': 'u1', 'isSidechain': False,
                 'timestamp': '2026-09-20T03:00:00Z', 'message': {'role': 'user', 'content': 'keep finding X'}},
                {'type': 'assistant', 'sessionId': sid, 'uuid': 'a1', 'isSidechain': False,
                 'timestamp': '2026-09-20T03:00:05Z',
                 'message': {'role': 'assistant', 'id': 'm1', 'stop_reason': 'end_turn',
                             'content': [{'type': 'text', 'text': 'finding X confirmed'}]}},
            ]
            tpath.write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
            st = conversation_capture.capture(VAULT, 'claude', sid, str(tpath), 'proj', space='00_Scope/W1')
            assert st['ok'], st
            # Pre-Stage-2 cited round (no turn_date in header) so distillation saves the wrong date.
            rec = conversation_state.record_name('claude', sid)
            r = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'keep finding X', 'agent': 'finding X'}],
                                  cited={'harness': 'claude', 'conversation': sid, 'turn': 'u1',
                                         'source': str(tpath), 'user_by': 'engine',
                                         'user_sha256': core.sha256_bytes(b'keep finding X')})
            coord = raw.coordinate(VAULT, r['path'], 1)
            saved = D.create_node(VAULT, {'key': 'mig-ack-job', 'sources': [r['round_refs'][0]], 'hub': 'W1'},
                                  title='MigAckNode', summary='finding X',
                                  body=f'Finding X holds.\\n\\n# 관측\\n\\n- 2026-11-01 · `{coord}` — finding X',
                                  drafter='gpt-6-astra', space='00_Scope/W1')
            assert saved['distillation']['status'] == 'complete', saved

            # Unrelated update_node on a node with a hand-edited dated line leaves existing lines untouched.
            r2 = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'keep finding Y', 'agent': 'finding Y'}],
                                   cited={'harness': 'claude', 'conversation': sid, 'turn': 'u2',
                                          'source': str(tpath), 'user_by': 'engine', 'turn_date': '2026-09-21'})
            coord2 = raw.coordinate(VAULT, r2['path'], 2)
            # Create node with valid date, then simulate pre-existing wrong date + pending receipt on disk.
            p_node = VAULT.root / saved['path']
            assert D.status(VAULT, 'mig-ack-job')['status'] == 'complete'

            # doctor --migrate fixes the observation date AND carries over the local distillation journal.
            plan, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0, plan
            done, code = doctor.migrate(VAULT)
            assert code == 0 and done['applied'][0]['nodes'] == 1, done
            assert f'- 2026-09-20 · `{coord}` — finding X' in contract.parse(p_node).body
            assert D.status(VAULT, 'mig-ack-job')['status'] == 'complete', D.status(VAULT, 'mig-ack-job')
            conversation_review.acknowledge(VAULT, 'claude', sid, st['through'], 'preserved',
                                            'Kept finding X.', [{'key': 'mig-ack-job'}])
            assert conversation_review.review_status(VAULT, 'claude', sid, st['through'])['status'] == 'complete'

            # Existing drifted line (even for a round WITH turn_date) stays untouched on an unrelated claim edit,
            # preserving any un-ACKed receipt; a newly added line in update_node IS auto-aligned.
            r3 = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'keep finding Z', 'agent': 'finding Z'}],
                                   cited={'harness': 'claude', 'conversation': sid, 'turn': 'u3',
                                          'source': str(tpath), 'user_by': 'engine', 'turn_date': '2026-09-22'})
            coord3 = raw.coordinate(VAULT, r3['path'], 3)
            u_add = write.update_node(VAULT, 'MigAckNode',
                                      old_text=f'- 2026-09-20 · `{coord}` — finding X',
                                      new_text=(f'- 2026-09-20 · `{coord}` — finding X\\n'
                                                f'- 2026-12-01 · `{coord2}` — finding Y'))
            assert u_add['ok'] and u_add['observation_dates_adjusted'] == [
                {'coordinate': coord2, 'was': '2026-12-01', 'fixed': '2026-09-21'}], u_add
            # Simulate a pre-existing drifted line on disk for coord2 (which HAS turn_date 2026-09-21).
            p_node.write_bytes(p_node.read_bytes().replace(
                f'- 2026-09-21 · `{coord2}`'.encode(), f'- 2026-11-05 · `{coord2}`'.encode()))
            u_claim = write.update_node(VAULT, 'MigAckNode', old_text='Finding X holds.',
                                        new_text='Finding X holds strongly.')
            assert u_claim['ok'] and 'observation_dates_adjusted' not in u_claim, u_claim
            assert f'- 2026-11-05 · `{coord2}`' in contract.parse(p_node).body
            # Adding a new line with wrong date for coord3 aligns ONLY coord3, still leaving coord2 untouched.
            u_add3 = write.update_node(VAULT, 'MigAckNode',
                                       old_text=f'- 2026-11-05 · `{coord2}` — finding Y',
                                       new_text=(f'- 2026-11-05 · `{coord2}` — finding Y\\n'
                                                 f'- 2026-12-01 · `{coord3}` — finding Z'))
            assert u_add3['ok'] and u_add3['observation_dates_adjusted'] == [
                {'coordinate': coord3, 'was': '2026-12-01', 'fixed': '2026-09-22'}], u_add3
            assert f'- 2026-11-05 · `{coord2}`' in contract.parse(p_node).body
            assert f'- 2026-09-22 · `{coord3}`' in contract.parse(p_node).body

            # Source-node date migration: a downstream un-ACKed distillation B citing source node A
            # keeps its source hash valid after doctor --migrate fixes A's date, while an already-stale
            # source hash is NOT refreshed.
            sid_b = 'src-mig-sid'
            tpath_b = VAULT.root.parent / (sid_b + '.jsonl')
            rows_b = [
                {'type': 'user', 'sessionId': sid_b, 'uuid': 'ub1', 'isSidechain': False,
                 'timestamp': '2026-09-25T03:00:00Z', 'message': {'role': 'user', 'content': 'build on A'}},
                {'type': 'assistant', 'sessionId': sid_b, 'uuid': 'ab1', 'isSidechain': False,
                 'timestamp': '2026-09-25T03:00:05Z',
                 'message': {'role': 'assistant', 'id': 'mb1', 'stop_reason': 'end_turn',
                             'content': [{'type': 'text', 'text': 'built B on A'}]}},
            ]
            tpath_b.write_text(''.join(json.dumps(r) + chr(10) for r in rows_b), encoding='utf-8')
            st_b = conversation_capture.capture(VAULT, 'claude', sid_b, str(tpath_b), 'proj', space='00_Scope/W1')
            assert st_b['ok'], st_b
            rec_b = conversation_state.record_name('claude', sid_b)
            rb = raw.append_rounds(VAULT, 'proj', rec_b, [{'user': 'build on A', 'agent': 'built B'}],
                                   cited={'harness': 'claude', 'conversation': sid_b, 'turn': 'ub1',
                                          'source': str(tpath_b), 'user_by': 'engine', 'turn_date': '2026-09-25',
                                          'user_sha256': core.sha256_bytes(b'build on A')})
            cb = raw.coordinate(VAULT, rb['path'], 1)
            # Create source node A with pre-Stage-2 wrong date (same legacy round r from 2026-09-20).
            assert write.create_node(VAULT, 'SourceA', 'source A',
                                     f'Source A claim.\\n\\n# 관측\\n\\n- 2026-11-01 · `{coord}` — from A',
                                     'gpt-6-astra', space='00_Scope/W1')['ok']
            saved_b = D.create_node(VAULT, {'key': 'downstream-b', 'sources': ['SourceA', rb['round_refs'][0]], 'hub': 'W1'},
                                    title='DownstreamB', summary='derived from A',
                                    body=f'B builds on SourceA.\\n\\n# 관측\\n\\n- 2026-09-25 · `{cb}` — built B',
                                    drafter='gpt-6-astra', space='00_Scope/W1')
            assert saved_b['distillation']['status'] == 'complete', saved_b
            # Also create a second journal whose SourceA hash was already invalidated by a prior change.
            saved_stale = D.create_node(VAULT, {'key': 'stale-c', 'sources': ['SourceA', rb['round_refs'][0]], 'hub': 'W1'},
                                        title='StaleC', summary='stale ref to A',
                                        body=f'C builds on SourceA.\\n\\n# 관측\\n\\n- 2026-09-25 · `{cb}` — built C',
                                        drafter='gpt-6-astra', space='00_Scope/W1')
            assert saved_stale['distillation']['status'] == 'complete', saved_stale
            jpath = D._job_path(VAULT, 'stale-c')
            jdata = json.loads(jpath.read_text(encoding='utf-8'))
            for src in jdata['sources']:
                if src.get('id'):
                    src['hash'] = 'sha256:' + '0' * 64
            jpath.write_text(json.dumps(jdata, ensure_ascii=False), encoding='utf-8')
            assert D.status(VAULT, 'stale-c')['status'] == 'pending'

            # Migrate fixes SourceA (and MigAckNode's hand-edited coord2) and carries over downstream-b's source hash.
            done_b, code_b = doctor.migrate(VAULT)
            assert code_b == 0, done_b
            assert f'- 2026-09-20 · `{coord}` — from A' in contract.parse(VAULT.root / '00_Scope/W1/SourceA.md').body
            assert D.status(VAULT, 'downstream-b')['status'] == 'complete', D.status(VAULT, 'downstream-b')
            assert D.status(VAULT, 'stale-c')['status'] == 'pending', 'already-stale source hash was refreshed'
            conversation_review.acknowledge(VAULT, 'claude', sid_b, st_b['through'], 'preserved',
                                            'B built on A.', [{'key': 'downstream-b'}])
            assert conversation_review.review_status(VAULT, 'claude', sid_b, st_b['through'])['status'] == 'complete'
        """)

    def test_antigravity_rewind_date_migration_matches_user_hash_and_skips_ambiguous(self):
        # #442 PR review P2: Antigravity reuses step_index on rewind. Historical date migration
        # identifies the original generation via user_sha256, and skips ambiguous same-text rewinds.
        self.check_case("""
            import json
            from osk import contract, core, doctor, raw, write
            sid = 'ag-rewind-mig'
            tdir = VAULT.root.parent / 'brain' / sid / '.system_generated' / 'logs'
            tdir.mkdir(parents=True, exist_ok=True)
            tpath = tdir / 'transcript_full.jsonl'
            step = lambda i, typ, text, ts: {'step_index': i, 'source': 'x', 'type': typ, 'status': 'DONE',
                                             'content': text, 'created_at': ts}
            rows = [
                step(0, 'USER_INPUT', '<USER_REQUEST>\\nold prompt\\n</USER_REQUEST>', '2026-10-01T01:00:00Z'),
                step(1, 'PLANNER_RESPONSE', 'old reply', '2026-10-01T01:00:05Z'),
                step(0, 'USER_INPUT', '<USER_REQUEST>\\nrewound prompt\\n</USER_REQUEST>', '2026-10-05T16:00:00Z'),
                step(1, 'PLANNER_RESPONSE', 'new reply', '2026-10-05T16:00:05Z'),
                step(2, 'USER_INPUT', '<USER_REQUEST>\\nsame prompt\\n</USER_REQUEST>', '2026-10-02T01:00:00Z'),
                step(3, 'PLANNER_RESPONSE', 'reply 1', '2026-10-02T01:00:05Z'),
                step(2, 'USER_INPUT', '<USER_REQUEST>\\nsame prompt\\n</USER_REQUEST>', '2026-10-07T01:00:00Z'),
                step(3, 'PLANNER_RESPONSE', 'reply 2', '2026-10-07T01:00:05Z'),
            ]
            tpath.write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
            rec = 'antigravity-c3333333' + '0' * 24
            r1 = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'old prompt', 'agent': 'pre-rewind'}],
                                   cited={'harness': 'antigravity', 'conversation': sid, 'turn': '0',
                                          'source': str(tpath), 'user_by': 'engine',
                                          'user_sha256': core.sha256_bytes(b'old prompt')})
            r2 = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'rewound prompt', 'agent': 'post-rewind'}],
                                   cited={'harness': 'antigravity', 'conversation': sid, 'turn': '0',
                                          'source': str(tpath), 'user_by': 'engine',
                                          'user_sha256': core.sha256_bytes(b'rewound prompt')})
            r3 = raw.append_rounds(VAULT, 'proj', rec, [{'user': 'same prompt', 'agent': 'ambiguous'}],
                                   cited={'harness': 'antigravity', 'conversation': sid, 'turn': '2',
                                          'source': str(tpath), 'user_by': 'engine',
                                          'user_sha256': core.sha256_bytes(b'same prompt')})
            c1 = raw.coordinate(VAULT, r1['path'], r1['indices'][0])
            c2 = raw.coordinate(VAULT, r2['path'], r2['indices'][0])
            c3 = raw.coordinate(VAULT, r3['path'], r3['indices'][0])
            body = (f'Rewind test.\\n\\n# 관측\\n\\n'
                    f'- 2026-11-01 · `{c1}` — pre-rewind\\n'
                    f'- 2026-11-01 · `{c2}` — post-rewind\\n'
                    f'- 2026-11-01 · `{c3}` — ambiguous')
            assert write.create_node(VAULT, 'AgRewindNode', 'rewind', body, 'gpt-6-astra', space='00_Scope/W1')['ok']
            done, code = doctor.migrate(VAULT)
            assert code == 0 and done['applied'][0]['nodes'] == 1 and done['applied'][0]['lines'] == 2, done
            after = contract.parse(VAULT.root / '00_Scope/W1/AgRewindNode.md').body
            assert f'- 2026-10-01 · `{c1}` — pre-rewind' in after, after
            assert f'- 2026-10-06 · `{c2}` — post-rewind' in after, after
            assert f'- 2026-11-01 · `{c3}` — ambiguous' in after, after
        """)

    def test_fork_duplicate_observation_migration_and_distillation_survival(self):
        # #442 stage 3-2: doctor --migrate collapses cross-record duplicate observation lines
        # pointing to the same Claude (UUID, user_sha256) with the SAME stance, while keeping
        # distinct stances and same-record multi-point lines intact. Re-check state, updated,
        # historical receipt structure, and pending local distillation journals all survive.
        self.check_case("""
            import json
            from osk import contract, core, distillation as D, doctor, evidence_migration as em, raw, rechecks, write
            uid1 = '11111111-2222-3333-4444-555555555555'
            uid2 = '66666666-7777-8888-9999-aaaaaaaaaaaa'
            usha1 = core.sha256_bytes(b'fork question one')
            usha2 = core.sha256_bytes(b'fork question two')
            rec_a = 'claude-a1111111' + '0' * 24
            rec_b = 'claude-b2222222' + '0' * 24
            # Write two separate historical fork records directly via raw.write_raw (bypassing new UUID reuse
            # to simulate pre-v6.2 historical fork records).
            p_a = raw.record_path(VAULT, None, rec_a)
            p_b = raw.record_path(VAULT, None, rec_b)
            h_a1 = {'harness': 'claude', 'conversation': 'conv-a', 'turn': uid1, 'user_by': 'engine',
                    'user_sha256': usha1, 'turn_date': '2026-11-09'}
            h_b1 = {'harness': 'claude', 'conversation': 'conv-b', 'turn': uid1, 'user_by': 'engine',
                    'user_sha256': usha1, 'turn_date': '2026-11-09'}
            h_a2 = {'harness': 'claude', 'conversation': 'conv-a', 'turn': uid2, 'user_by': 'engine',
                    'user_sha256': usha2, 'turn_date': '2026-11-10'}
            h_b2 = {'harness': 'claude', 'conversation': 'conv-b', 'turn': uid2, 'user_by': 'engine',
                    'user_sha256': usha2, 'turn_date': '2026-11-10'}
            raw.write_raw(VAULT, p_a,
                          raw.round_block(1, 'fork question one', 'gist a1', cited=h_a1) + chr(10)
                          + raw.round_block(2, 'fork question two', 'gist a2', cited=h_a2))
            raw.write_raw(VAULT, p_b,
                          raw.round_block(1, 'fork question one', 'gist b1', cited=h_b1) + chr(10)
                          + raw.round_block(2, 'fork question two', 'gist b2', cited=h_b2))
            records = raw.Records(VAULT)
            ca1 = raw.coordinate(VAULT, p_a, 1, records)
            cb1 = raw.coordinate(VAULT, p_b, 1, records)
            ca2 = raw.coordinate(VAULT, p_a, 2, records)
            cb2 = raw.coordinate(VAULT, p_b, 2, records)
            rel_b = core.posix_rel(p_b.resolve(), VAULT.root)
            ref_b1 = f'{rel_b}#1'

            # Node has:
            # 1) Cross-record IDENTICAL stance + IDENTICAL text (ca1 지지 + cb1 지지 same text) -> cb1 dropped!
            # 2) Cross-record IDENTICAL stance + DIFFERENT text (cb1 지지 distinct fact) -> KEPT with coordinate unified to ca1!
            # 3) Same-record second point (ca1 지지 point 2) -> KEPT!
            # 4) Cross-record DIFFERENT stance (ca2 지지 + cb2 조건) -> BOTH KEPT with cb2 coordinate unified to ca2!
            body = (f'Fork dedup test.\\n\\n# 관측\\n\\n'
                    f'- 2026-11-09 · `{ca1}` — point one from A\\n'
                    f'- 2026-11-09 · `{ca1}` — point two from A\\n'
                    f'- 2026-11-09 · `{cb1}` — point one from A\\n'
                    f'- 2026-11-09 · `{cb1}` — distinct fact from fork B\\n'
                    f'- 2026-11-10 · `{ca2}` — support from A\\n'
                    f'- 2026-11-10 · `{cb2}` — 조건: condition from fork B')
            saved = D.create_node(VAULT, {'key': 'fork-dedup-target', 'sources': [ref_b1], 'hub': 'W1'},
                                  title='ForkDupNode', summary='fork dup test', body=body,
                                  drafter='gpt-6-astra', space='00_Scope/W1')
            assert saved['distillation']['status'] == 'complete', saved
            hist_receipt = D.status(VAULT, 'fork-dedup-target')
            # Also create a downstream distillation citing ForkDupNode as a source node.
            down = D.create_node(VAULT, {'key': 'fork-dedup-down', 'sources': ['ForkDupNode'], 'hub': 'W1'},
                                 title='ForkDownNode', summary='depends on fork dup',
                                 body='Builds on ForkDupNode.', drafter='gpt-6-astra', space='00_Scope/W1')
            assert down['distillation']['status'] == 'complete', down

            npath = VAULT.root / '00_Scope/W1/ForkDupNode.md'
            before_bytes = npath.read_bytes()
            before_updated = contract.parse(npath).meta['updated']
            before_state = rechecks.state(before_bytes)

            # doctor report warns and one migration command applies cleanly.
            rep = doctor.report(VAULT)
            warn = [i for i in rep['vault'] if 'Merge duplicate observation lines from fork copies' in i['check']]
            assert warn and warn[0]['level'] == 'warn', rep['vault']
            done, code = doctor.migrate(VAULT)
            assert code == 0, done
            applied = [a for a in done['applied'] if 'Merge duplicate observation lines from fork copies' in a['migration']]
            assert (len(applied) == 1 and applied[0]['nodes'] == 1
                    and applied[0]['dropped'] == 1 and applied[0]['unified'] == 2), applied
            assert (VAULT.root / applied[0]['manifest']).is_file()

            after_bytes = npath.read_bytes()
            after_node = contract.parse(npath)
            assert after_node.meta['updated'] == before_updated
            assert rechecks.state(after_bytes) == before_state
            assert after_node.body.count(f'- 2026-11-09 · `{ca1}` — point one from A') == 1
            assert f'- 2026-11-09 · `{ca1}` — point two from A' in after_node.body
            assert f'- 2026-11-09 · `{ca1}` — distinct fact from fork B' in after_node.body
            assert f'`{cb1}`' not in after_node.body
            assert f'- 2026-11-10 · `{ca2}` — support from A' in after_node.body
            assert f'- 2026-11-10 · `{ca2}` — 조건: condition from fork B' in after_node.body
            assert f'`{cb2}`' not in after_node.body

            # Historical synchronized receipt referencing dropped/unified cb1 stays structurally intact,
            # AND both local distillation journals remain complete with distinct fact preserved!
            assert D.structure(VAULT, hist_receipt) is None, D.structure(VAULT, hist_receipt)
            assert D.status(VAULT, 'fork-dedup-target')['status'] == 'complete', D.status(VAULT, 'fork-dedup-target')
            assert D.status(VAULT, 'fork-dedup-down')['status'] == 'complete', D.status(VAULT, 'fork-dedup-down')
            assert em.dedup_plan(VAULT) == []
            # Independent audit regressions:
            # 1) carry_date_fix records rename_snapshots for protected-region revert recovery.
            from osk import distillation_store as ds
            j_target = ds.load(VAULT, 'fork-dedup-target')
            assert j_target and j_target.get('rename_snapshots'), j_target
            # 2) Unifying a v6.1 no-turn-date fork line (with stale review day) onto a v6.2 kept_coord
            #    aligns its date to kept_coord's turn_date so validate passes immediately.
            uid3 = '77777777-8888-9999-aaaa-bbbbbbbbbbbb'
            usha3 = core.sha256_bytes(b'fork stale day question')
            p_c = raw.record_path(VAULT, None, 'claude-c3333333' + '0' * 24)
            p_d = raw.record_path(VAULT, None, 'claude-d4444444' + '0' * 24)
            raw.write_raw(VAULT, p_c, raw.round_block(1, 'fork stale day question', 'a', cited={
                'harness': 'claude', 'conversation': 'conv-c', 'turn': uid3, 'user_by': 'engine',
                'user_sha256': usha3, 'turn_date': '2026-11-01'}))
            raw.write_raw(VAULT, p_d, raw.round_block(1, 'fork stale day question', 'b', cited={
                'harness': 'claude', 'conversation': 'conv-d', 'turn': uid3, 'user_by': 'engine',
                'user_sha256': usha3}))  # no turn_date (simulates v6.1 record whose transcript is gone)
            recs2 = raw.Records(VAULT)
            cc = raw.coordinate(VAULT, p_c, 1, recs2)
            cd = raw.coordinate(VAULT, p_d, 1, recs2)
            write.create_node(VAULT, 'ForkDateSyncNode', 'date sync',
                              f'Claim.\\n\\n# 관측\\n\\n- 2026-11-01 · `{cc}` — from C\\n- 2026-11-05 · `{cd}` — 조건: stale day from D',
                              'gpt-6-astra', space='00_Scope/W1')
            res_dedup = em.dedup_apply(VAULT)
            synced = contract.parse(VAULT.root / '00_Scope/W1/ForkDateSyncNode.md').body
            assert f'- 2026-11-01 · `{cc}` — 조건: stale day from D' in synced, synced
            assert '2026-11-05' not in synced, synced
            assert '(None)' not in (VAULT.root / res_dedup['manifest']).read_text(encoding='utf-8')
        """)

    def test_doctor_repair_fixes_observation_violations_and_keeps_every_word(self):
        # `doctor --repair` fixes what the validator's 근거 절 check reports, as far as a machine can:
        # it merges an observation section left in the middle, lifts link lines into the body and
        # rewrites near-miss lines whose coordinate resolves. `unsourced` moves the rest out of the
        # observation section. Nothing is deleted, recheck state is carried, `updated` stays, the
        # units a distillation receipt holds are carried, and a heading another note cites is not moved.
        self.check_case("""
            import shutil
            from pathlib import Path
            from unittest import mock
            from osk import contract, core, distillation as D, distillation_store as ds, doctor
            from osk import evidence_migration as em, evidence_repair as er, prose, raw, rechecks, roots, update_health

            DAY = '2026-11-09'
            core.ledger_append(VAULT.validators, {'kind': 'activate', 'rule': 'evidence-section'})
            record = raw.record_path(VAULT, None, 'claude-a1111111' + '0' * 24)
            raw.write_raw(VAULT, record, raw.round_block(1, 'the question', 'the gist', cited={
                'harness': 'claude', 'conversation': 'conv-a', 'turn': '11111111-2222-3333-4444-555555555555',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'the question'), 'turn_date': DAY}))
            c1 = raw.coordinate(VAULT, record, 1, raw.Records(VAULT))
            round1 = core.posix_rel(record.resolve(), VAULT.root) + '#1'
            outside = Path(str(VAULT.root) + '-ext')          # an external root: a repository outside the vault
            (outside / 'notes').mkdir(parents=True)
            (outside / 'notes/report.md').write_text('# Report', encoding='utf-8')
            # The same path in the vault and in the root: the vault's file lost the heading, the root's has it.
            for home, text in ((VAULT.root, '# Title'), (outside, '# Results')):
                (home / '_sources').mkdir(exist_ok=True)
                (home / '_sources/design.md').write_text(text, encoding='utf-8')
            roots.declare(VAULT, 'lab', 'the lab repository')
            roots.mount(VAULT, 'lab', str(outside))

            def path(title):
                return VAULT.root / '00_Scope/W1' / (title + '.md')
            def rewrite(title, body):                # content from before the write check existed
                data = path(title).read_bytes()
                path(title).write_bytes(data[:contract.body_offset(data)] + body.encode('utf-8'))
            def make(title, body, **kw):
                assert write.create_node(VAULT, title, title, 'Claim.', 'gpt-6-astra', space='00_Scope/W1', **kw)['ok']
                rewrite(title, body)
            def body(title):
                return contract.parse(path(title)).body
            def errors(title):
                return validate.evidence_errors(VAULT, body(title))
            unit = lambda text: core.sha256_bytes(text.encode())
            def receipt(key, title, good, bad):
                # A pre-Step2 distillation whose legacy unscoped receipt holds observation lines as units:
                # written with 2-col `good` lines, then converted to an unscoped legacy journal on `bad` units.
                saved = D.create_node(VAULT, {'key': key, 'hub': 'W1', 'sources': [round1]}, title=title,
                                      summary=title, drafter='gpt-6-astra', space='00_Scope/W1',
                                      body='Claim kept.\\n\\n# 관측\\n\\n' + '\\n'.join(good) + '\\n')
                assert saved['distillation']['status'] == 'complete', saved
                job = ds.load(VAULT, key)
                job['target'].pop('paragraphs_scope', None)
                job.pop('provenance_event_id', None)
                job.pop('provenance_sources', None)
                job['target']['paragraphs'] = sorted(
                    core.sha256_bytes(t.encode()) for t in prose.segment_texts(
                        'Claim kept.\\n\\n# 관측\\n\\n' + '\\n'.join(good) + '\\n'))
                assert all(unit(g) in job['target']['paragraphs'] for g in good), job
                rewrite(title, 'Claim kept.\\n\\n# 관측\\n\\n' + '\\n'.join(bad) + '\\n')
                swap = dict(zip(map(unit, good), map(unit, bad)))
                job['target']['paragraphs'] = sorted(swap.get(h, h) for h in job['target']['paragraphs'])
                job['target']['hash'] = core.sha256_file(path(title))
                ds.save(VAULT, job)
            def held(key):
                return ds.load(VAULT, key)['target']['paragraphs']

            make('RepairMerge', f'Claim.\\n\\n# 관측\\n\\n- {DAY} · `{c1}` · 반례 — early\\n\\n## 후속\\n\\nMore.\\n\\n'
                                f'# 관측\\n\\n- {DAY} · `{c1}` · 지지 — late\\n')
            make('RepairLift', f'Members.\\n\\n- [[RepairMerge]]\\n\\n# 관측\\n\\n- {DAY} · `{c1}` · 지지 — a\\n\\n'
                               '- [[RepairNormalize]]\\n')
            make('RepairNormalize', 'Claim.\\n\\n# 관측\\n'
                 f'- {DAY} · 레포 `notes/report.md` §3 · 지지 — external\\n'
                 f'- {DAY} · `{c1}` · 결정 — decided\\n'
                 f'- {DAY} · 메모 `{c1}`, `notes/missing.md` · 조건 — two\\n'
                 f'- {DAY} · 사용자 대화 · 지지 — no coordinate\\n'
                 f'- {DAY} · `deadbeef#1` · 지지 — lost record\\n'
                 f'- {DAY} · 자료 `other/place.md` · 지지 — elsewhere\\n'
                 f'- {DAY} · `{c1}` · 지지 — fine\\n')
            make('RepairHold', f'Claim.\\n\\n# 관측\\n\\nprose, not a line\\n\\n## More\\n\\nx\\n\\n# 관측\\n\\n'
                               f'- {DAY} · `{c1}` · 지지 — ok\\n')
            make('RepairHeading', f'Claim.\\n\\n# 관측\\n\\n- {DAY} · 설계 `_sources/design.md#Results` · 지지 — gone\\n')
            # An observation section in the middle. Another note links the heading of RepairCited, not of RepairOld.
            middle = (f'Claim.\\n\\n# 관측\\n\\n- {DAY} · `{c1}` · 지지 — early\\n\\n## 뒤\\n\\nMore.\\n\\n'
                      f'# 관측\\n\\n- {DAY} · `{c1}` · 지지 — late\\n')
            make('RepairOld', middle)
            make('RepairCited', middle)
            assert write.create_node(VAULT, 'RepairLinker', 'linker', 'See [[RepairCited#관측]].', 'gpt-6-astra',
                                     space='00_Scope/W1')['ok']
            # A note that builds on RepairMerge, with its recheck closed against the content above.
            assert write.create_node(VAULT, 'RepairDown', 'down', 'Builds on RepairMerge.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'RepairMerge'})['ok']
            write.update_node(VAULT, 'RepairDown', rechecked=['RepairMerge'])
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            # Receipts. One line that names two sources, so the repair writes it as two lines.
            good = f'- {DAY} · `{c1}` — cited'
            bad = f'- {DAY} · 기록 `{c1}`, `notes/report.md` · 지지 — cited'
            receipt('repair-receipt', 'RepairReceipt', [good], [bad])
            assert D.status(VAULT, 'repair-receipt')['status'] == 'pending'       # its round has no line now
            # And two units of two rows each: a line with a row written under it. The first can be folded
            # into a line that stands; the second has no source and can only be moved, rows together.
            folds = f'- {DAY} · `{c1}` · 지지 — head\\n  continued detail'
            moves = f'- {DAY} · 사용자 대화 · 지지 — nothing\\n  second row'
            receipt('repair-units', 'RepairUnits', [f'- {DAY} · `{c1}` — head', f'- {DAY} · `{c1}` — 조건: nothing'],
                    [folds, moves])
            assert D.status(VAULT, 'repair-units')['status'] == 'complete'

            assert len(errors('RepairMerge')) == 1 and len(errors('RepairLift')) == 1, errors('RepairLift')
            assert len(errors('RepairNormalize')) == 6 and errors('RepairHold') == ['Observation section is not at the end of the node']
            assert len(errors('RepairHeading')) == 1 and len(errors('RepairReceipt')) == 1
            assert len(errors('RepairUnits')) == 3 and len(errors('RepairOld')) == 1 and len(errors('RepairCited')) == 1

            titles = ('RepairMerge', 'RepairLift', 'RepairNormalize', 'RepairHold', 'RepairHeading', 'RepairReceipt',
                      'RepairUnits', 'RepairOld', 'RepairCited')
            frozen = {t: path(t).read_bytes() for t in titles}
            updated = {t: contract.parse(path(t)).meta['updated'] for t in titles}
            vault_items = {i['check']: i for i in doctor.vault(VAULT, cli.published_tools)[0]['items']}
            assert vault_items['Observation section repair']['level'] == 'warn' and '--repair' in vault_items['Observation section repair']['fix']
            assert '--repair' in vault_items['Validation: Evidence section']['fix'], vault_items['Validation: Evidence section']
            seen = doctor.health(VAULT, cli.published_tools)['repairs']
            assert seen == {'mechanical': 8, 'unsourced': 8}, seen
            assert 'repairs' not in doctor.health(VAULT, cli.published_tools, migrations=False)
            # The net under all of it: a repair that would lose a unit without saying what took its place is
            # not written. No rule above does that, so the rows are torn apart here by hand.
            with mock.patch.object(er, '_groups', side_effect=lambda rows: [[row] for row in rows]):
                torn = {it['path'].rsplit('/', 1)[-1]: it for it in er.plan(VAULT, demote=True)}['RepairUnits.md']
            assert torn['new'] is None and torn['reason'] == er.SPLIT, torn

            # Stop before any repair if the plan file cannot be saved.
            real_write = core.atomic_write
            def refuse(target, data, **kw):
                if Path(target).name == doctor.repair_plan_path(VAULT).name:
                    raise OSError('disk full')
                return real_write(target, data, **kw)
            with mock.patch.object(core, 'atomic_write', side_effect=refuse):
                try:
                    doctor.repair(VAULT)
                except OSError:
                    pass
                else:
                    raise AssertionError('the plan file was not written, yet the run went on')
            assert {t: path(t).read_bytes() for t in titles} == frozen
            assert not doctor.repair_plan_path(VAULT).exists() and not doctor.repair_orders_path(VAULT).exists()

            # Preview neither writes notes nor exposes candidate transcript excerpts in a work order.
            preview, code = doctor.repair(VAULT, plan_only=True)
            assert code == 0 and preview['ok'] and preview['mode'] == 'mechanical', preview
            assert preview['counts'] == {'nodes': 6, 'merge': 2, 'lift': 1, 'normalize': 5, 'demote': 0, 'hold': 2,
                                         'remaining': 8, 'remaining_nodes': 5, 'outside': 1}, preview['counts']
            assert 'plan_file' not in preview and 'work_order' not in preview and 'approval_required' not in preview
            other, code = doctor.repair(VAULT, demote=True, plan_only=True)
            assert code == 0 and other['review_id'] != preview['review_id'] and other['counts']['demote']
            assert {t: path(t).read_bytes() for t in titles} == frozen
            assert not doctor.repair_plan_path(VAULT).exists() and not doctor.repair_orders_path(VAULT).exists()

            # The invocation uses the current plan, never an earlier preview or the other mode.
            rewrite('RepairLift', body('RepairLift') + chr(10))
            done, code = doctor.repair(VAULT)
            assert code == 0 and done['applied']['nodes'] == 6 and done['applied']['remaining'] == 8, done
            assert done['review_id'] != preview['review_id'] and done['mode'] == 'mechanical'
            # What stays is handed over as a work order: one entry per unit, section and held note.
            assert done['work_order']['kinds'] == {'outside': 1, 'record': 1, 'rewrite': 3, 'section': 2,
                                                  'held': 1}, done['work_order']
            assert 'unsourced' in done['remaining_instruction'] and 'work_order.file' in done['remaining_instruction']
            orders = (VAULT.root / done['work_order']['file']).read_text(encoding='utf-8')
            assert 'roots declare' in orders and 'Reason for skipping the write: Referenced by heading (`#관측`)' in orders, orders
            assert 'Planned repair: Merge observation sections 1' in orders and '- Section heading `# 관측`' in orders, orders
            assert f'{moves}\\n  - Reason: Malformed observation line\\n' in orders, orders       # a unit of two rows, as it stands
            listing = (VAULT.root / done['plan_file']).read_text(encoding='utf-8')
            assert f'  - → - {DAY} · `lab:notes/report.md` — external (레포 §3)' in listing, listing
            assert f'- Merge observation sections: # 관측\\n  - → - {DAY} · `{c1}` · 반례 — early\\n' in listing, listing
            assert 'Deferred: # 관측' in listing and 'Remaining violation: Record not found: deadbeef#1' in listing, listing
            assert 'RepairCited.md` — Write skipped: Referenced by heading (`#관측`)' in listing, listing
            assert 'RepairLift.md' in listing and any('RepairLift.md' in line for line in preview['details'])

            assert body('RepairMerge') == (f'Claim.\\n\\n## 후속\\n\\nMore.\\n\\n# 관측\\n\\n- {DAY} · `{c1}` · 반례 — early\\n'
                                           f'- {DAY} · `{c1}` · 지지 — late\\n'), body('RepairMerge')
            assert body('RepairLift') == (f'Members.\\n\\n- [[RepairMerge]]\\n- [[RepairNormalize]]\\n\\n# 관측\\n\\n'
                                          f'- {DAY} · `{c1}` · 지지 — a\\n'), body('RepairLift')
            fixed = body('RepairNormalize')
            assert fixed == ('Claim.\\n\\n# 관측\\n'
                             f'- {DAY} · `lab:notes/report.md` — external (레포 §3)\\n'
                             f'- {DAY} · `{c1}` — 결정: decided\\n'
                             f'- {DAY} · `{c1}` — 조건: two (메모, `notes/missing.md`)\\n'
                             f'- {DAY} · 사용자 대화 · 지지 — no coordinate\\n'
                             f'- {DAY} · `deadbeef#1` · 지지 — lost record\\n'
                             f'- {DAY} · 자료 `other/place.md` · 지지 — elsewhere\\n'
                             f'- {DAY} · `{c1}` · 지지 — fine\\n'), fixed
            assert path('RepairHold').read_bytes() == frozen['RepairHold']       # prose in a stray section: held
            # The vault has that file, so the line is not relinked to the root's file of the same path.
            assert path('RepairHeading').read_bytes() == frozen['RepairHeading'] and len(errors('RepairHeading')) == 1
            # The old heading goes when no note points at it, and stays when one does (`heading_plan`'s rule).
            assert body('RepairOld') == (f'Claim.\\n\\n## 뒤\\n\\nMore.\\n\\n# 관측\\n\\n- {DAY} · `{c1}` · 지지 — early\\n'
                                         f'- {DAY} · `{c1}` · 지지 — late\\n'), body('RepairOld')
            assert path('RepairCited').read_bytes() == frozen['RepairCited'] and len(errors('RepairCited')) == 1
            assert not errors('RepairMerge') and not errors('RepairLift') and len(errors('RepairNormalize')) == 3
            assert not errors('RepairOld') and len(errors('RepairUnits')) == 2
            assert {t: contract.parse(path(t)).meta['updated'] for t in titles} == updated
            # Only the observation section of RepairNormalize changed, so its related state is the same.
            assert rechecks.state(path('RepairNormalize').read_bytes()) == rechecks.state(frozen['RepairNormalize'])
            # RepairMerge's body changed, and the note built on it is still not a recheck candidate.
            assert rechecks.state(path('RepairMerge').read_bytes()) != rechecks.state(frozen['RepairMerge'])
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], rechecks.candidates(VAULT, graph.Index(VAULT))
            assert done['applied']['rechecks_carried'] >= 1, done
            # A receipt follows its unit. One line became two: both are held, so losing either is noticed.
            first = f'- {DAY} · `{c1}` — cited (기록)'
            second = f'- {DAY} · `lab:notes/report.md` — cited (기록)'
            assert body('RepairReceipt') == f'Claim kept.\\n\\n# 관측\\n\\n{first}\\n{second}\\n', body('RepairReceipt')
            assert {unit(first), unit(second)} <= set(held('repair-receipt')) and unit(bad) not in held('repair-receipt')
            assert D.status(VAULT, 'repair-receipt')['status'] == 'complete', D.status(VAULT, 'repair-receipt')
            whole = path('RepairReceipt').read_bytes()
            rewrite('RepairReceipt', f'Claim kept.\\n\\n# 관측\\n\\n{first}\\n')
            assert D.status(VAULT, 'repair-receipt')['status'] == 'pending', 'a result line was lost unnoticed'
            path('RepairReceipt').write_bytes(whole)
            # A row written under a line was folded into it, and the receipt holds the folded line.
            folded = f'- {DAY} · `{c1}` — head continued detail'
            assert body('RepairUnits') == f'Claim kept.\\n\\n# 관측\\n\\n{folded}\\n{moves}\\n', body('RepairUnits')
            assert {unit(folded), unit(moves)} <= set(held('repair-units')) and unit(folds) not in held('repair-units')
            assert D.status(VAULT, 'repair-units')['status'] == 'complete', D.status(VAULT, 'repair-units')
            # Mechanism §5: one ledger row per note, and a manifest with every unit.
            events = [e for e in core.ledger_read(em.events_path(VAULT)) if e.get('rule') == er.RULE]
            assert sorted(e['source'] for e in events) == sorted('00_Scope/W1/' + t + '.md' for t in (
                'RepairMerge', 'RepairLift', 'RepairNormalize', 'RepairReceipt', 'RepairUnits', 'RepairOld')), events
            repair_path = VAULT.root / done['applied']['manifest']
            assert repair_path.suffix == '.txt', repair_path
            manifest = repair_path.read_text(encoding='utf-8')
            assert '## Results' in manifest and 'Correct lines 5' in manifest, manifest
            assert f'- Correct lines: - {DAY} · `{c1}` · 지지 — head\\n    continued detail\\n  - → {folded}\\n' in manifest

            # Nothing mechanical is left: the command says so and writes nothing.
            again, code = doctor.repair(VAULT)
            assert code == 0 and again['applied'] is None and again['counts']['remaining'] == 8, again
            item = {i['check']: i for i in doctor.vault(VAULT, cli.published_tools)[0]['items']}['Observation section repair']
            assert item['level'] == 'info' and 'unsourced' in item['fix'], item

            # `unsourced` moves what no machine can source into the body, unit by unit. The words stay.
            rep, code = doctor.repair(VAULT, demote=True, plan_only=True)
            assert code == 0 and rep['mode'] == 'unsourced' and rep['counts']['demote'] == 5, rep
            assert doctor.repair(VAULT)[1] == 0                 # nothing mechanical is left, so this run wrote nothing
            assert len(errors('RepairNormalize')) == 3
            done, code = doctor.repair(VAULT, demote=True)
            assert code == 0 and done['applied']['demote'] == 5 and done['applied']['remaining'] == 2, done
            demote_path = VAULT.root / done['applied']['manifest']
            assert demote_path != repair_path and demote_path.suffix == '.txt' and demote_path.is_file(), demote_path
            assert repair_path.read_text(encoding='utf-8') == manifest
            assert done['work_order']['kinds'] == {'section': 2, 'held': 1}, done['work_order']
            opened = 'Claim.\\n\\n## ' + er.UNSOURCED + '\\n\\n' + er.UNSOURCED_NOTE + '\\n\\n'
            assert er.UNSOURCED == 'Unverified observations'
            # A second repair must extend the old Korean section without creating a new heading.
            legacy = 'Claim.\\n\\n## 출처 미확인 관측\\n\\n- old'
            assert er._unsourced(legacy, [['- next']]) == legacy + '\\n- next'
            demoted = body('RepairNormalize')
            assert demoted == (opened + f'- {DAY} · 사용자 대화 · 지지 — no coordinate\\n'
                               f'- {DAY} · `deadbeef#1` · 지지 — lost record\\n'
                               f'- {DAY} · 자료 `other/place.md` · 지지 — elsewhere\\n\\n# 관측\\n\\n'
                               f'- {DAY} · `lab:notes/report.md` — external (레포 §3)\\n'
                               f'- {DAY} · `{c1}` — 결정: decided\\n'
                               f'- {DAY} · `{c1}` — 조건: two (메모, `notes/missing.md`)\\n'
                               f'- {DAY} · `{c1}` · 지지 — fine\\n'), demoted
            assert not errors('RepairNormalize')
            # A note left with no line keeps the heading: it is a unit a distillation receipt may hold.
            assert body('RepairHeading') == (opened + f'- {DAY} · 설계 `_sources/design.md#Results` · 지지 — gone\\n\\n'
                                             '# 관측\\n'), body('RepairHeading')
            assert not errors('RepairHeading')
            # The two rows moved together, so the unit the receipt holds is still there.
            assert body('RepairUnits') == ('Claim kept.\\n\\n## ' + er.UNSOURCED + '\\n\\n' + er.UNSOURCED_NOTE + '\\n\\n'
                                           f'{moves}\\n\\n# 관측\\n\\n{folded}\\n'), body('RepairUnits')
            assert not errors('RepairUnits') and D.status(VAULT, 'repair-units')['status'] == 'complete'
            # A later run adds to the same section. A unit that is not a list item is set apart by a blank
            # row there, or it would read as a row of the item before it.
            rewrite('RepairNormalize', demoted + f'- {DAY} · 또 다른 대화 · 반례 — later\\n\\nA remark, not a line.\\n')
            assert doctor.repair(VAULT, demote=True)[1] == 0
            twice = body('RepairNormalize')
            assert twice.count('## ' + er.UNSOURCED) == 1 and twice.count(er.UNSOURCED_NOTE) == 1, twice
            assert (f'— elsewhere\\n- {DAY} · 또 다른 대화 · 반례 — later\\n\\nA remark, not a line.\\n\\n# 관측\\n'
                    in twice), twice
            # What is left is what a person has to settle, and the validator agrees.
            left = doctor.health(VAULT, cli.published_tools)
            assert left['repairs'] == {'mechanical': 0, 'unsourced': 2}, left
            assert left['failures']['Evidence section'] == ['RepairCited: Observation section is not at the end of the node',
                                                 'RepairHold: Observation section is not at the end of the node'], left
            assert D.status(VAULT, 'repair-receipt')['status'] == 'complete'

            # The update report passes the count on and names the command.
            A = {'verdict': 'FAIL', 'failures': {'근거 절': ['a: x']}, 'migrations': {},
                 'repairs': {'mechanical': 2, 'unsourced': 1}}
            told = update_health.compare(A, A)
            assert told['repairs'] == {'mechanical': 2, 'unsourced': 1} and 'doctor --repair' in told['instruction'], told
            old = update_health.compare(A, {k: v for k, v in A.items() if k != 'repairs'})    # an engine without it
            assert 'repairs' not in old and 'doctor --repair' not in old['instruction'], old
            none = update_health.compare(A, {**A, 'repairs': {'mechanical': 0, 'unsourced': 0}})
            assert 'repairs' not in none, none
            # Failures that could not be split are not followed by "nothing was found".
            unsplit = update_health.compare({'error': 'old engine'}, {**A, 'repairs': {'mechanical': 0, 'unsourced': 5}})
            assert unsplit['instruction'] == update_health.UNSPLIT, unsplit
            assert unsplit['repairs'] == {'mechanical': 0, 'unsourced': 5} and unsplit['unsplit'] == {'근거 절': 1}
            shutil.rmtree(outside)
        """)

    def test_doctor_repair_work_order_tells_what_each_remaining_line_waits_for(self):
        # What a machine cannot repair needs a source, and finding it is the agent's work. `doctor --repair`
        # writes a work order for it: each remaining line with why it fails, what it waits for and which
        # tool to call. For a line that names a conversation the engine adds what only it can see: whether
        # the transcript is on this device and which turns the user spoke around the line's date. Following
        # an order with the values it gives repairs the line.
        self.check_case("""
            import json
            from unittest import mock
            from osk import (contract, doctor, evidence_orders as eo, evidence_repair as er, roots,
                             conversation_capture, conversation_cite)

            SID, KEY = 'conv-orders-1', 'sk-' + 'a1B2' * 8
            tpath = VAULT.root.parent / 'orders-claude.jsonl'
            def turn(uid, at, words, n):
                return [{'type': 'user', 'sessionId': SID, 'uuid': uid, 'isSidechain': False, 'timestamp': at,
                         'message': {'role': 'user', 'content': words}},
                        {'type': 'assistant', 'sessionId': SID, 'uuid': 'a' + str(n), 'isSidechain': False,
                         'timestamp': at, 'message': {'role': 'assistant', 'id': 'm' + str(n),
                                                      'stop_reason': 'end_turn',
                                                      'content': [{'type': 'text', 'text': 'answer ' + str(n)}]}}]
            rows = (turn('u1', '2026-10-15T01:00:00Z', 'the plan is ready', 1)
                    + turn('u2', '2026-10-15T16:00:00Z', 'keep the cache and drop the retry', 2)     # 10-16 in KST
                    + turn('u3', '2026-10-20T01:00:00Z', 'a later day', 3))
            tpath.write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', SID, str(tpath), 'proj', space='00_Scope/W1')['ok']
            cited = conversation_cite.cite(VAULT, 'claude/' + SID, turn='u3')
            assert cited['turn_date'] == '2026-10-20', cited
            roots.declare(VAULT, 'lab', 'the lab repository')          # declared, not mounted on this device

            def path(title):
                return VAULT.root / '00_Scope/W1' / (title + '.md')
            def make(title, lines):                  # content from before the write check existed
                assert write.create_node(VAULT, title, title, 'Claim.', 'gpt-6-astra', space='00_Scope/W1')['ok']
                data = path(title).read_bytes()
                path(title).write_bytes(data[:contract.body_offset(data)]
                                        + ('Claim.\\n\\n# 관측\\n\\n' + '\\n'.join(lines) + '\\n').encode('utf-8'))
            named = '- 2026-10-16 · 대화 claude/' + SID + ' · 지지 — the cache stays'
            exact = '- 2026-10-15 · `native:claude:' + SID + ':u1` · 지지 — the plan'
            absent = '- 2026-10-15 · `claude/gone-conversation-9` · 지지 — said elsewhere'
            undated = '- 대화 claude/' + SID + ' 에서 정한 것'
            again = '- 2026-10-16 · 대화 claude/' + SID + ' · 조건 — the retry goes'
            make('OrdersTalk', [named, exact, absent, undated, again])
            outside = '- 2026-10-15 · 자료 `lost/place.md` · 지지 — elsewhere'
            late = f"- 2026-10-01 · `{cited['coordinate']}` · 지지 — wrong day"
            folder = '- 2026-10-15 · 자료 `claude/notes-archive/plan.md` · 지지 — a path, not a conversation'
            make('OrdersRest', [outside, folder, '- 2026-10-15 · `deadbeef#1` · 지지 — lost record',
                                '- 2026-10-15 · PR #12 · 지지 — merged', late])

            found = eo.orders(VAULT, er.plan(VAULT))
            by_line = {o['line']: o for o in found}
            assert eo.kinds(found) == {'outside': 2, 'conversation': 5, 'record': 1, 'date': 1, 'rewrite': 1}, found
            assert by_line[outside]['paths'] == ['lost/place.md'] and by_line[late]['kind'] == 'date', found
            assert by_line[folder]['paths'] == ['claude/notes-archive/plan.md'], by_line[folder]
            ref = lambda uid: 'native:claude:' + SID + ':' + uid
            # A named conversation: the turns of the line's day first, then the days next to it; not later ones.
            o = by_line[named]
            assert o['on_device'] and o['turns'] == 3 and not o['exact'] and o['more'] == 0, o
            assert [(c['ref'], c['turn_date']) for c in o['candidates']] == [(ref('u2'), '2026-10-16'),
                                                                             (ref('u1'), '2026-10-15')], o
            assert o['candidates'][0]['user'] == 'keep the cache and drop the retry', o
            # Not every harness parser redacts. The words shown go through the secret filter, and before they
            # are cut: the key starts where the shown words end, and its head alone would pass the filter.
            unredacted = [{'turn': 'k1', 'ref': 'native:kiro:conv-orders-k:k1', 'turn_date': '2026-10-15',
                           'user': 'the plan is ready and the key ' + KEY + ' is in the env'}]
            with mock.patch.object(conversation_cite, 'spoken_turns', return_value=unredacted):
                seen = {x['line']: x for x in eo.orders(VAULT, er.plan(VAULT))}[named]['candidates'][0]['user']
            assert 'sk-' not in seen and 'FILTERED' in seen, seen
            # A transcript that could not be read is not reported as absent: the reason is given.
            with mock.patch.object(conversation_cite, 'spoken_turns', side_effect=ValueError('two files for this ID')):
                blocked = eo.orders(VAULT, er.plan(VAULT))
            unread = {x['line']: x for x in blocked}[named]
            assert unread['on_device'] is None and unread['unread'] == 'two files for this ID', unread
            shown = chr(10).join(eo.lines(VAULT, blocked, '2026-10-21'))
            assert 'Could not read the original: two files for this ID' in shown and 'The original is missing from this device' not in shown, shown
            # A line that names the turn has that turn alone. A conversation that is not here says so.
            assert by_line[exact]['exact'] and [c['ref'] for c in by_line[exact]['candidates']] == [ref('u1')]
            assert by_line[absent] == {'path': '00_Scope/W1/OrdersTalk.md', 'line': absent, 'kind': 'conversation',
                                       'problem': 'File not found: claude/gone-conversation-9',
                                       'conversation': 'claude/gone-conversation-9', 'on_device': False}, by_line[absent]
            assert by_line[undated]['on_device'] and by_line[undated]['candidates'] == [], by_line[undated]
            # Every candidate can be read. The open last turn, which a citation accepts and a read does not,
            # is not listed.
            for order in found:
                for c in order.get('candidates', []):
                    assert conversation_cite.read_turns(VAULT, [c['ref']])['turns'][0]['turn'] == c['turn'], c
            closed = conversation_cite._load_cite_turns
            def with_open_turn(*a, **k):
                return closed(*a, **k) + [{'id': 'u9', 'user': 'an open question', 'agent': None, 'owner': SID}]
            with mock.patch.object(conversation_cite, '_load_cite_turns', side_effect=with_open_turn):
                assert [t['turn'] for t in conversation_cite.spoken_turns(VAULT, 'claude/' + SID)] == ['u1', 'u2', 'u3']
            # Past the cap the rest is counted, not shown.
            with mock.patch.object(eo, 'SHOWN', 1):
                capped = {o['line']: o for o in eo.orders(VAULT, er.plan(VAULT))}[named]
            assert [c['ref'] for c in capped['candidates']] == [ref('u2')] and capped['more'] == 1, capped

            # The report points at the work order; the file says what to do once per kind.
            rep, code = doctor.repair(VAULT)
            assert code == 0 and rep['applied'] is None, rep          # nothing here is a machine's to fix
            assert rep['work_order'] == {'file': '.osk/evidence-repair-orders.md', 'kinds': eo.kinds(found)}, rep
            assert 'work_order.file' in rep['remaining_instruction'] and 'unsourced' in rep['remaining_instruction']
            text = doctor.repair_orders_path(VAULT).read_text(encoding='utf-8')
            for kind in rep['work_order']['kinds']:
                assert text.count(eo.TODO[kind]) == 1, kind
            assert 'Items remaining after automatic fixes by `osk doctor --repair`: 10' in text and eo.LAST in text, text
            assert all(line + chr(10) in text for line in (named, exact, absent, undated, again, outside, late)), text
            assert '`' + ref('u2') + '` · 2026-10-16 · keep the cache and drop the retry' in text, text
            # Two lines name the same conversation and day: the candidates are listed once.
            assert text.count('`' + ref('u2') + '`') == 1 and text.count('See the same candidates above for this conversation') == 1, text
            assert 'claude/gone-conversation-9` — The original is missing from this device' in text and 'Missing path: `lost/place.md`' in text
            assert 'not mounted on this device: `lab`' in text, text
            item = {i['check']: i for i in doctor.vault(VAULT, cli.published_tools)[0]['items']}['Observation section repair']
            assert item['level'] == 'info' and 'evidence-repair-orders.md' in item['fix'], item

            # Following an order with the values it gives: read the candidate, cite it, rewrite the line.
            pick = by_line[named]['candidates'][0]
            assert conversation_cite.read_turns(VAULT, [pick['ref']])['turns'][0]['turn'] == pick['turn']
            got = conversation_cite.cite(VAULT, by_line[named]['conversation'], turn=pick['turn'])
            fixed = f"- {got['turn_date']} · `{got['coordinate']}` — the cache stays"
            assert write.update_node(VAULT, 'OrdersTalk', old_text=named, new_text=fixed)['ok']
            after = eo.orders(VAULT, er.plan(VAULT))
            assert eo.kinds(after)['conversation'] == 4 and named not in {o['line'] for o in after}, after
            assert fixed in contract.parse(path('OrdersTalk')).body

            # What stays without a source is moved out. A wrong date is not a missing source: it stays, with
            # its own order. With nothing left the old work order is removed.
            done, code = doctor.repair(VAULT, demote=True)
            assert code == 0 and done['applied']['demote'] == 8 and done['work_order']['kinds'] == {'date': 1}, done
            text = doctor.repair_orders_path(VAULT).read_text(encoding='utf-8')
            assert late + chr(10) in text and '--migrate' in text and named not in text, text
            assert 'unsourced` moved unverified lines out of evidence: 1' in text and eo.LAST not in text, text
            assert write.update_node(VAULT, 'OrdersRest', old_text=late,
                                     new_text=f"- 2026-10-20 · `{cited['coordinate']}` — wrong day")['ok']
            clean, code = doctor.repair(VAULT)
            assert code == 0 and 'work_order' not in clean and 'remaining_instruction' not in clean, clean
            assert clean['counts']['remaining'] == 0 and not doctor.repair_orders_path(VAULT).exists()
        """)

    def test_doctor_repair_holds_a_note_whose_standing_evidence_would_leave_the_section(self):
        # Text moved out of the observation section lands before it. If that text opens a Markdown block
        # and does not close it (an unclosed code fence), the section heading and its good lines become
        # code: the validator sees no violation any more, and the evidence is gone without a word. Such a
        # repair is not written; the note is listed as held, and its lines keep their orders.
        self.check_case("""
            from osk import contract, core, doctor, evidence, evidence_orders as eo, evidence_repair as er, raw

            DAY = '2026-11-09'
            record = raw.record_path(VAULT, None, 'claude-a1111111' + '0' * 24)
            raw.write_raw(VAULT, record, raw.round_block(1, 'the question', 'the gist', cited={
                'harness': 'claude', 'conversation': 'conv-a', 'turn': '11111111-2222-3333-4444-555555555555',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'the question'), 'turn_date': DAY}))
            c1 = raw.coordinate(VAULT, record, 1, raw.Records(VAULT))
            def path(title):
                return VAULT.root / '00_Scope/W1' / (title + '.md')
            def make(title, text):                   # content from before the write check existed
                assert write.create_node(VAULT, title, title, 'Claim.', 'gpt-6-astra', space='00_Scope/W1')['ok']
                data = path(title).read_bytes()
                path(title).write_bytes(data[:contract.body_offset(data)] + text.encode('utf-8'))
            def fit(title):
                return [m.group(0) for m in evidence.lines(contract.parse(path(title)).body)]
            good = f'- {DAY} · `{c1}` · 지지 — fine'
            lost = f'- {DAY} · `deadbeef#1` · 지지 — lost record'
            make('FenceOpen', f'Claim.\\n\\n# 관측\\n\\n{good}\\n\\n~~~python\\nprint(1)\\n')
            make('FenceShut', f'Claim.\\n\\n# 관측\\n\\n{good}\\n{lost}\\n\\n~~~python\\nprint(1)\\n~~~\\n')
            # The same open fence under a line that the repair itself rewrites: a row is written under it.
            make('FenceFold', f'Claim.\\n\\n# 관측\\n\\n{good}\\n  more detail\\n\\n~~~python\\nprint(1)\\n')
            # And under a section the repair merges: the lines it moves to the end have to stand there.
            make('FenceMerge', f'Claim.\\n\\n# 관측\\n\\n{good}\\n\\n## 뒤\\n\\nMore.\\n\\n# 관측\\n\\n~~~python\\nprint(1)\\n')
            frozen = path('FenceOpen').read_bytes()
            folding = path('FenceFold').read_bytes()
            merging = path('FenceMerge').read_bytes()
            assert fit('FenceOpen') == [good] and fit('FenceShut') == [good, lost]

            items = {it['path'].rsplit('/', 1)[-1]: it for it in er.plan(VAULT, demote=True)}
            held = items['FenceOpen.md']
            assert held['new'] is None and held['reason'] == er.LOST and len(held['remaining']) == 2, held
            assert items['FenceShut.md']['new'] is not None and not items['FenceShut.md']['remaining']
            # The line the repair writes in place of the folded unit has to stand as well: moving the fence
            # would put that new line inside the code block.
            fold = items['FenceFold.md']
            assert [a['action'] for a in fold['actions']] == ['normalize', 'demote'], fold
            assert fold['new'] is None and fold['reason'] == er.LOST, fold
            merge = items['FenceMerge.md']
            assert [a['action'] for a in merge['actions']] == ['merge', 'demote'], merge
            assert merge['new'] is None and merge['reason'] == er.LOST, merge
            done, code = doctor.repair(VAULT, demote=True)
            assert code == 0 and done['applied']['nodes'] == 1 and done['applied']['hold'] == 3, done
            # The open fence stayed where it was, and so did the evidence line above it.
            assert path('FenceOpen').read_bytes() == frozen and fit('FenceOpen') == [good]
            assert path('FenceFold').read_bytes() == folding and path('FenceMerge').read_bytes() == merging
            assert done['work_order']['kinds'] == {'rewrite': 4, 'section': 1, 'held': 3}, done['work_order']
            text = doctor.repair_orders_path(VAULT).read_text(encoding='utf-8')
            assert 'Reason for skipping the write: ' + er.LOST in text and '~~~python' in text, text
            # A closed block moves whole, the line without a source goes with it, and the good line stands.
            assert fit('FenceShut') == [good], contract.parse(path('FenceShut')).body
            moved = contract.parse(path('FenceShut')).body
            assert moved.index(lost) < moved.index('~~~python\\nprint(1)\\n~~~') < moved.index('# 관측'), moved
            # Without the move the fold and the merge are safe, and the plain repair writes them.
            assert doctor.repair(VAULT)[1] == 0
            assert fit('FenceFold') == [f'- {DAY} · `{c1}` — fine more detail'], contract.parse(path('FenceFold')).body
            assert fit('FenceMerge') == [good], contract.parse(path('FenceMerge')).body

            # A repair is held to what a write is held to. A Domain note must not cite a record itself, so
            # its malformed line is not rewritten into a line that does.
            cluster = VAULT.root / VAULT.domain / 'D1'
            cluster.mkdir(parents=True)
            def lay(name, nid, text):
                head = ('---\\nid: "' + nid + '"\\ncreated: "2026-08-01 00:00 (KST)"\\nupdated: "2026-08-01 00:00 (KST)"'
                        '\\nauthor: "agent"\\ndrafter: "sonnet-5"\\nsummary: "' + name + ' fixture"\\n---\\n\\n')
                (cluster / (name + '.md')).write_bytes((head + text).encode('utf-8'))
            lay('D1', '260801-zzzz-d1ix', '# D1\\n\\n- [[DomainLine]]\\n')
            lay('DomainLine', '260801-zzzz-d1n1', f'Claim.\\n\\n# 관측\\n\\n- {DAY} · 기록 `{c1}` · 지지 — cited\\n')
            cited = {it['path'].rsplit('/', 1)[-1]: it for it in er.plan(VAULT)}['DomainLine.md']
            assert [a['action'] for a in cited['actions']] == ['normalize'] and cited['new'] is None, cited
            assert 'Direct reference from Domain to a citation record' in cited['reason'], cited
            # Nor into a line that takes Workbench working state as evidence, which no note may do.
            state = VAULT.root / VAULT.scope / 'Workbench' / 'state-notes.txt'
            state.write_text('working state', encoding='utf-8')
            rel = core.posix_rel(state, VAULT.root)
            make('StateLine', f'Claim.\\n\\n# 관측\\n\\n- {DAY} · 메모 `{rel}` · 지지 — noted\\n')
            working = {it['path'].rsplit('/', 1)[-1]: it for it in er.plan(VAULT)}['StateLine.md']
            assert [a['action'] for a in working['actions']] == ['normalize'] and working['new'] is None, working
            assert 'Do not use working state as evidence' in working['reason'], working
        """)

    def test_every_rule_that_can_be_turned_on_keeps_new_violations_out_and_names_a_repair(self):
        # A rule that is turned on makes its violations a FAIL. In November 2026 the observation-section
        # rule was on two weeks before any write check existed, and nothing repaired what had come in.
        # `validate.COVER` now says, for every kind of violation of every rule that can be turned on, what
        # a write does with a new one (reject it, fix it, or save and report it under a named norm) and what
        # repairs an old one. This test holds the table to the writes: each kind is written here, and the
        # rule's count must move exactly as the table says. The write check and the validator use one judge.
        self.check_case("""
            from osk import contract, core, evidence, node_checks, raw
            from osk.errors import WriteError

            DAY = '2026-11-09'
            record = raw.record_path(VAULT, None, 'claude-a1111111' + '0' * 24)
            raw.write_raw(VAULT, record, raw.round_block(1, 'the question', 'the gist', cited={
                'harness': 'claude', 'conversation': 'conv-a', 'turn': '11111111-2222-3333-4444-555555555555',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'the question'), 'turn_date': DAY}))
            c1 = raw.coordinate(VAULT, record, 1, raw.Records(VAULT))

            # A row for every rule that can be turned on, and for every kind the judge can report.
            assert set(validate.COVER) == set(validate.RULES), validate.COVER
            assert set(validate.COVER['evidence-section']) == set(evidence.KINDS)
            for rule, kinds in validate.COVER.items():
                for kind, cover in kinds.items():
                    assert cover.write in ('reject', 'fix', 'save') and cover.repair, (rule, kind)
                    assert bool(cover.norm) == (cover.write == 'save'), (rule, kind)   # only a saved one needs a norm
            refused = {k for k, c in validate.COVER['evidence-section'].items() if c.write == 'reject'}
            assert set(node_checks.GUARDED) == refused

            def count(rule):
                idx = graph.Index(VAULT)
                if rule == 'cluster-overview':
                    return len(validate._cluster_overview_errors(validate.cluster_overview_report(VAULT, idx)))
                return sum(len(errs) for errs in validate.evidence_section_report(VAULT, idx).values())
            def attempt(write_it):
                try:
                    return write_it()
                except WriteError as e:
                    return {'ok': False, 'violations': e.violations}
            def path(title):
                return VAULT.root / '00_Scope/W1' / (title + '.md')
            def body(title):
                return contract.parse(path(title)).body
            good = f'- {DAY} · `{c1}` — fine'
            start = 'Claim.\\n\\n# 관측\\n\\n' + good + '\\n'
            assert write.create_node(VAULT, 'CoverBase', 'base', start, 'gpt-6-astra', space='00_Scope/W1')['ok']
            assert write.create_node(VAULT, 'CoverOther', 'other', 'Another claim.', 'gpt-6-astra', space='00_Scope/W1')['ok']
            (VAULT.root / '00_Scope/W1/Empty').mkdir()             # a cluster with no hub note
            add = lambda line: write.update_node(VAULT, 'CoverBase', old_text=good, new_text=good + '\\n' + line)
            cases = {
                ('evidence-section', 'section'): lambda: add('\\n## 후속\\n\\nMore.'),
                ('evidence-section', 'form'): lambda: add(f'- {DAY} · 사용자 대화 — no coordinate'),
                ('evidence-section', 'node'): lambda: add(f'- {DAY} · `CoverOther` — a note'),
                ('evidence-section', 'reference'): lambda: add(f'- {DAY} · `deadbeef#1` — lost record'),
                ('evidence-section', 'date'): lambda: add(f'- 2026-01-01 · `{c1}` — 조건: wrong day'),
                ('cluster-overview', 'hub'): lambda: write.create_node(VAULT, 'CoverLost', 'lost', 'Claim.',
                                                                       'gpt-6-astra', space='00_Scope/W1/Empty'),
                ('cluster-overview', 'unreachable'): lambda: write.create_node(VAULT, 'CoverNew', 'new', 'Claim.',
                                                                               'gpt-6-astra', space='00_Scope/W1'),
            }
            assert set(cases) == {(rule, kind) for rule, kinds in validate.COVER.items() for kind in kinds}
            seen = {}
            for (rule, kind), write_it in cases.items():
                cover, before = validate.COVER[rule][kind], count(rule)
                seen[rule, kind] = res = attempt(write_it)
                if cover.write == 'reject':
                    assert not res['ok'] and count(rule) == before, (rule, kind, res)
                elif cover.write == 'fix':
                    assert res['ok'] and count(rule) == before, (rule, kind, res)
                else:       # saved: the violation is there, and the response reports it for a later review
                    assert res['ok'] and count(rule) == before + 1, (rule, kind, res)
                    assert res['reference_review']['status'] == 'pending', res
            # A non-node in derived-from is an old format, refused with the edges whatever rule is on (#455).
            assert not attempt(lambda: write.update_node(VAULT, 'CoverBase', add_edges={'derived-from': c1}))['ok']
            # What each refusal says, and what a fix did.
            assert node_checks.SECTION_AT_END in seen['evidence-section', 'section']['violations']
            assert node_checks.EVIDENCE_FORMAT in seen['evidence-section', 'form']['violations']
            assert any('derived-from' in v for v in seen['evidence-section', 'node']['violations'])
            assert 'hub' in ' '.join(seen['cluster-overview', 'hub']['violations'])
            assert f'- {DAY} · `{c1}` — 조건: wrong day' in body('CoverBase'), body('CoverBase')
            assert 'CoverNew' in contract.parse(path('W1')).body
            # A new note is held to the same: two observation sections are not written.
            twice = attempt(lambda: write.create_node(
                VAULT, 'CoverTwice', 'twice', start + '\\n## 후속\\n\\nMore.\\n\\n# 관측\\n\\n' + good + '\\n',
                'gpt-6-astra', space='00_Scope/W1'))
            assert not twice['ok'] and node_checks.SECTION_AT_END in twice['violations'], twice

            # What was there before does not stop a write: a note from before the checks can still be edited.
            assert write.create_node(VAULT, 'CoverOld', 'old', 'Claim.', 'gpt-6-astra', space='00_Scope/W1')['ok']
            data = path('CoverOld').read_bytes()
            stray = f'- {DAY} · `CoverOther` — a note'
            # (its pre-v5.6 `## 근거` is no section now — an old format the old-format check reports, not this rule)
            old = ('Claim.\\n\\n## 근거\\n\\n' + good + '\\n\\n## 뒤\\n\\nMore.\\n\\n# 관측\\n\\n' + stray + '\\n')
            path('CoverOld').write_bytes(data[:contract.body_offset(data)] + old.encode('utf-8'))
            had = count('evidence-section')
            assert write.update_node(VAULT, 'CoverOld', old_text='More.', new_text='More, edited.')['ok']
            assert count('evidence-section') == had
            # A second misplaced section is new though the note has one already: a section put after the last
            # observation section would take that section out of the evidence too.
            later = attempt(lambda: write.update_node(VAULT, 'CoverOld', old_text=stray,
                                                      new_text=stray + '\\n\\n## 이력\\n\\nLater.'))
            assert not later['ok'] and node_checks.SECTION_AT_END in later['violations'], later
            assert count('evidence-section') == had
            # Trading one misplaced section for another is new as well: the count is the same, the section is not.
            traded = attempt(lambda: write.update_node(
                VAULT, 'CoverOld', expect_hash=core.sha256_file(path('CoverOld')),
                body='Claim.\\n\\n## 뒤\\n\\nMore, edited.\\n\\n# 관측\\n\\n' + stray + '\\n\\n## 이력\\n\\nLater.\\n'))
            assert not traded['ok'] and node_checks.SECTION_AT_END in traded['violations'], traded
            # One more of what is already there is new, and is refused. Taking one away is accepted.
            more = attempt(lambda: write.update_node(VAULT, 'CoverOld', old_text=stray, new_text=stray + '\\n' + stray))
            assert not more['ok'], more
            assert write.update_node(VAULT, 'CoverOld', old_text=stray, new_text=good)['ok']
            assert count('evidence-section') == had - 1
        """)

    @on_every_system
    def test_a_failing_vault_check_is_measured_daily_and_told_at_session_start(self):
        # A validator failure used to show only to someone who ran the validator: the violations of a rule
        # that was on sat there for a month. The hooks' worker now measures the check once a day and keeps
        # the result on this device, `doctor --vault` keeps what it measures, and a session start that finds
        # a failure there says so in one line. The agent hears it every session while it lasts; the user
        # hears it when the failure is news.
        self.check_case("""
            import contextlib
            from unittest import mock
            from osk import (contract, conversation_capture, conversation_state, core, doctor, health_check,
                             response_growth, update_health)

            DAY = 24 * 3600
            assert health_check.session_notice(VAULT) == ('', '', None) and health_check.surface(VAULT) is None

            # The daily measure. The check is run by the installed engine in its own process; here it is stood in.
            failing = {'verdict': 'FAIL', 'failures': {'근거 절': ['A: x', 'B: y'], '노드 계약': ['C: z']},
                       'migrations': {}, 'migrations_unread': {}}
            with mock.patch.object(update_health, 'measure', return_value=failing) as measured:
                assert health_check.refresh(VAULT, now=1000.0) is True
                assert measured.call_args.kwargs == {'migrations': True}, measured.call_args
                assert health_check.refresh(VAULT, now=1000.0 + DAY - 1) is False and measured.call_count == 1
                assert health_check.refresh(VAULT, now=1000.0 + DAY) is True and measured.call_count == 2
            agent, user, news = health_check.session_notice(VAULT)
            assert agent.startswith('[osk check — validation failures: 3 · Evidence section: 2, Node contract: 1 · '), agent
            assert news == {'근거 절': 2, '노드 계약': 1}, news           # what the user is being told
            assert 'doctor --repair' in agent and 'The same notice was shown to the user' in agent, agent
            assert user.startswith('- [OSK warning]') and 'Evidence section: 2' in user and 'Clean up OSK' in user, user
            assert 'doctor' not in user
            assert health_check.surface(VAULT)['failures'] == {'근거 절': 2, '노드 계약': 1}
            # A growth worker's overview reaches no user and repairs nothing: it is not told.
            with mock.patch.dict('os.environ', {'OSK_GROWTH_WORKER': '1'}):
                assert health_check.surface(VAULT) is None
            # Reading the notice records nothing. Once the user was told, only the agent hears it again.
            assert health_check.session_notice(VAULT) == (agent, user, news)
            health_check.mark_told(VAULT, news)
            again, quiet, nothing = health_check.session_notice(VAULT)
            assert quiet == '' and nothing is None, (quiet, nothing)
            assert again.startswith('[osk check — validation failures: 3') and 'was shown' not in again, again
            # Fewer failures are no news. The user was told of more.
            with mock.patch.object(update_health, 'measure', return_value={**failing, 'failures': {'근거 절': ['A: x']}}):
                assert health_check.refresh(VAULT, now=1000.0 + 3 * DAY) is True
            fewer, quiet, nothing = health_check.session_notice(VAULT)
            assert quiet == '' and nothing is None and fewer.startswith('[osk check — validation failures: 1 · '), fewer
            # More than remained is news, even at a number told before. A host with no screen has the agent pass it on.
            with mock.patch.object(update_health, 'measure', return_value={**failing, 'failures': {'근거 절': ['A: x', 'D: w']}}):
                assert health_check.refresh(VAULT, now=1000.0 + 4 * DAY) is True
            relay, none, passed_on = health_check.session_notice(VAULT, screen=False)
            assert none == '' and relay.startswith('- [OSK warning]') and 'Evidence section: 2' in relay, relay
            assert passed_on == {'근거 절': 2}, passed_on
            # Reaching the agent's context is not reaching the user. On such a host the instruction stays
            # until the agent records, with the command the notice carries, that it told the user.
            # The session start itself records nothing on such a host.
            import importlib.util
            from types import SimpleNamespace
            spec = importlib.util.spec_from_file_location(
                'osk_session_start', Path(validate.__file__).resolve().parents[1] / 'scripts/hooks/claude_session_start.py')
            hook = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(hook)
            assert hook._health_notice(VAULT, False) == (relay, '', None)
            assert health_check.session_notice(VAULT, screen=False)[2] == passed_on, 'the hook marked it told'
            said = health_check.token(passed_on)
            assert core.cli_command(VAULT, 'doctor', '--told', said) in relay, relay
            assert health_check.session_notice(VAULT, screen=False) == (relay, none, passed_on)
            assert not health_check.acknowledge(VAULT, 'not-this-one')['ok']     # a notice of another result
            assert health_check.session_notice(VAULT, screen=False)[2] == passed_on
            import subprocess
            done = subprocess.run([sys.executable, '-m', 'osk.cli', 'doctor', '--told', said],
                                  capture_output=True, text=True, encoding='utf-8')
            assert json.loads(done.stdout)['ok'] is True, done.stdout + done.stderr
            heard, _, nothing_new = health_check.session_notice(VAULT, screen=False)
            assert nothing_new is None and '[OSK warning]' not in heard, heard
            assert heard.startswith('[osk check — validation failures: 2'), heard         # the agent still hears it
            # A measure that brought nothing back changes nothing, and is tried again in an hour, not before.
            with mock.patch.object(update_health, 'measure', return_value={'error': 'no engine'}) as failed:
                assert health_check.refresh(VAULT, now=1000.0 + 5 * DAY) is False and failed.call_count == 1
                assert health_check.refresh(VAULT, now=1000.0 + 5 * DAY + 60) is False and failed.call_count == 1
                assert health_check.refresh(VAULT, now=1000.0 + 5 * DAY + 3600) is False and failed.call_count == 2
            assert health_check.surface(VAULT)['failures'] == {'근거 절': 2}
            # Two writers of the kept result. A measure that started first and ended last does not put its
            # result over a newer one: here `doctor --vault` records a pass while the daily measure, which
            # started before it, is still running.
            def slow(vault, migrations):
                assert health_check.record(VAULT, 'PASS', {}, 1000.0 + 7 * DAY + 5)
                return failing
            with mock.patch.object(update_health, 'measure', side_effect=slow):
                assert health_check.refresh(VAULT, now=1000.0 + 7 * DAY) is False       # its result was dropped
            assert health_check.surface(VAULT) is None, health_check.surface(VAULT)
            # The later start wins whichever way the two results differ.
            assert health_check.record(VAULT, 'FAIL', {'근거 절': 4}, 1000.0 + 7 * DAY + 9)
            assert not health_check.record(VAULT, 'PASS', {}, 1000.0 + 7 * DAY + 6)
            assert health_check.surface(VAULT)['failures'] == {'근거 절': 4}
            # The user is recorded as told what the notice said, not what is kept when the record is made: a
            # result that changed after the notice was written is still news.
            _, said, shown = health_check.session_notice(VAULT)
            assert said and shown == {'근거 절': 4}, (said, shown)
            assert health_check.record(VAULT, 'FAIL', {'근거 절': 4, '노드 계약': 2}, 1000.0 + 7 * DAY + 20)
            health_check.mark_told(VAULT, shown)
            assert health_check.session_notice(VAULT)[2] == {'근거 절': 4, '노드 계약': 2}, 'the newer failure was marked told'
            # A pass that came in between is not undone by a late record either.
            assert health_check.record(VAULT, 'PASS', {}, 1000.0 + 7 * DAY + 30)
            health_check.mark_told(VAULT, {'근거 절': 4, '노드 계약': 2})
            assert health_check.record(VAULT, 'FAIL', {'근거 절': 4, '노드 계약': 2}, 1000.0 + 7 * DAY + 40)
            assert health_check.session_notice(VAULT)[1], 'a failure after a pass was not told'

            # A check that passes ends the notice, and a later failure of the same kind is news again.
            kept = health_check.surface(VAULT)['failures']
            health_check.mark_told(VAULT, kept)
            assert health_check.session_notice(VAULT)[1] == ''
            health_check.record(VAULT, 'PASS', {})
            assert health_check.session_notice(VAULT) == ('', '', None) and health_check.surface(VAULT) is None
            health_check.record(VAULT, 'FAIL', kept)
            assert health_check.session_notice(VAULT)[1], 'the same failure after a pass was not told'
            health_check.record(VAULT, 'PASS', {})

            # `doctor --vault` keeps what it measures: a rule that is on, and a line from before the write check.
            core.ledger_append(VAULT.validators, {'kind': 'activate', 'rule': 'evidence-section'})
            assert write.create_node(VAULT, 'HealthOld', 'old', 'Claim.', 'gpt-6-astra', space='00_Scope/W1')['ok']
            path = VAULT.root / '00_Scope/W1/HealthOld.md'
            data = path.read_bytes()
            bad = 'Claim.\\n\\n# 관측\\n\\n- 2026-11-09 · 사용자 대화 · 지지 — no coordinate\\n'
            path.write_bytes(data[:contract.body_offset(data)] + bad.encode('utf-8'))
            assert doctor.vault(VAULT, cli.published_tools)[1] == 1
            assert health_check.surface(VAULT)['failures'].get('Evidence section') == 1, health_check.surface(VAULT)
            assert 'Evidence section: 1' in health_check.session_notice(VAULT)[0]
            # Fixed, and checked again: the notice is gone at once, not a day later.
            path.write_bytes(data)
            doctor.vault(VAULT, cli.published_tools)
            assert 'Evidence section' not in (health_check.surface(VAULT) or {'failures': {}})['failures']
            # It keeps the check's own name, like the daily measure. The printed one holds the number of notes, so
            # the same failure would look like a new kind each time.
            path.write_bytes(data.replace(b'summary: "old"', b'summary: ""', 1))
            assert doctor.vault(VAULT, cli.published_tools)[1] == 1
            assert health_check.surface(VAULT)['failures'] == {'Node contract': 1}, health_check.surface(VAULT)
            path.write_bytes(data)

            # The hooks' worker is what asks for the daily measure.
            conversation_state.state_path(VAULT, 'claude', 's').parent.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(conversation_capture, 'hook_source', return_value=('claude', 's', None)), \\
                 mock.patch.object(conversation_capture, 'capture_due', return_value=False), \\
                 mock.patch.object(conversation_state, 'state_lock', lambda *a: contextlib.nullcontext(None)), \\
                 mock.patch.object(conversation_state, 'load_state', lambda *a: {}), \\
                 mock.patch.object(response_growth, '_probe_due', return_value=False), \\
                 mock.patch.object(validate, 'auto_activate'), \\
                 mock.patch.object(health_check, 'refresh') as refreshed:
                response_growth.after_hook(VAULT, {'session': 'k'})
            assert refreshed.called
        """)

    @on_every_system
    def test_recheck_thesis_gate_unchanged_closes_all_citing_pairs_without_recheck(self):
        self.check_case("""
            import subprocess
            from osk import growth_status, rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            obs = '- 2026-10-05 · `c38d8ef2#1` — initial support'
            node('A', body='Claim A holds under condition X.\\n\\n# 관측\\n\\n' + obs)
            for title in ('B', 'C'):
                assert write.create_node(VAULT, title, title, f'{title} relies on A.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            git('add', '-A')
            git('commit', '-m', 'base')
            # Edit both body (wording detail) and observation section — claim diff must exclude `# 관측`.
            write.update_node(VAULT, 'A', old_text='condition X.', new_text='condition X (clarified).')
            write.update_node(VAULT, 'A', old_text=obs, new_text=obs + '\\n- 2026-10-06 · `c38d8ef2#2` — extra obs')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'unjudged target must wait for thesis gate'
            claims, pending = rechecks.claim_candidates(VAULT, graph.Index(VAULT))
            assert not pending and len(claims) == 1, (claims, pending)
            cj = claims[0]
            assert cj['pair_count'] == 2 and cj['citing_nodes'] == ['B', 'C'], cj
            assert 'condition X (clarified).' in cj['change']['diff'] and 'extra obs' not in cj['change']['diff'], cj
            rep = rechecks.report(VAULT, graph.Index(VAULT))
            assert rep['count'] == 0 and rep['claim_pending'] == {'targets': 1, 'pairs': 2}, rep
            # SessionStart groups pairs without a single history lookup, even with a real Git repo.
            from unittest.mock import patch
            sys.path.insert(0, str(Path(growth.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            with patch.object(rechecks, '_history_git') as git_reads, patch.object(rechecks, 'target_change') as diffs:
                note = hook._recheck_note(VAULT, rechecks)
                git_reads.assert_not_called()
                diffs.assert_not_called()
            assert 'claim assessment candidates before history checks: 1 (pairs: 2)' in note, note
            # Stop fork must NOT pick up claim jobs or unjudged citing pairs.
            planned_fork = {'candidates': [], 'scope_jobs': [], 'organization_jobs': []}
            write.bind_session(VAULT, 'proj-fork', 'W1')
            growth._fork_scope(VAULT, {'session': 'proj-fork'}, planned_fork, 3)
            assert not planned_fork.get('recheck_claim_jobs') and not planned_fork['recheck_jobs'], planned_fork
            # Daily growth run judges the claim as unchanged via osk_reviews.recheck_claim.
            claim_worker = (
                "import json, sys; "
                "text = sys.stdin.read(); "
                "assert 'For recheck_claim_jobs' in text and 'recheck_claim' in text; "
                "plan = json.loads(text.rsplit('Finish once every selected candidate has a disposition.' + chr(10), 1)[1]); "
                "assert len(plan['recheck_claim_jobs']) == 1 and not plan['recheck_jobs'], plan; "
                "cj = plan['recheck_claim_jobs'][0]; "
                "pkt = {'osk_reviews': {'manifest': plan['manifest'], 'domain': [], 'scope': [], "
                "'recheck_claim': [{'key': cj['key'], 'result': 'unchanged', 'reason': 'Clarified wording only.'}]}}; "
                "print(json.dumps(pkt))"
            )
            res = growth.run(VAULT, [sys.executable, '-B', '-c', claim_worker], limit=3, queues=('recheck_claim_jobs', 'recheck_jobs'))
            assert res['ok'] and res['recheck_claim_outcomes'][cj['key']]['status'] == 'complete', res
            # Lean growth.jsonl omits diff payload from persisted recheck_claim_jobs (#319).
            saved_plan = [r for r in growth_ledger.ledger_records(VAULT) if r.get('kind') == 'plan'][-1]
            assert 'change' not in saved_plan['recheck_claim_jobs'][0], saved_plan['recheck_claim_jobs']
            # Both citing pairs are now complete with zero pair-level rechecks!
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            assert not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert not rechecks.report(VAULT, graph.Index(VAULT))
            # Editing B later carries the claim-cleared pair forward cleanly without reopening A.
            write.update_node(VAULT, 'B', old_text='B relies on A.', new_text='B still relies on A.')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            assert not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            # Re-checkpointing the same claim is idempotent (no duplicate claim row).
            claim_rows_before = [r for r in core.ledger_read(rechecks.ledger_path(VAULT)) if r.get('kind') == 'claim']
            assert len(claim_rows_before) == 1
            retry = growth_reviews.checkpoint(VAULT, {'osk_reviews': {'manifest': saved_plan['rid'], 'domain': [], 'scope': [],
                'recheck_claim': [{'key': cj['key'], 'result': 'unchanged', 'reason': 'Clarified wording only.'}]}})
            assert retry['ok'], retry
            claim_rows_after = [r for r in core.ledger_read(rechecks.ledger_path(VAULT)) if r.get('kind') == 'claim']
            assert len(claim_rows_after) == 1
            # growth_status reports claim_unchanged history and 0 pending claims.
            from datetime import datetime, timedelta, timezone
            st = growth_status.report(VAULT, until=(datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat())
            assert st['recheck_history']['by_category'].get('claim_unchanged') == 1, st['recheck_history']
            assert st['rechecks']['claim_pending_targets'] == 0 and st['rechecks']['claim_pending_pairs'] == 0, st['rechecks']
        """)

    @on_every_system
    def test_recheck_thesis_gate_changed_and_multi_device_conflict_propagate(self):
        self.check_case("""
            import subprocess
            from osk import rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            node('A', body='Rule A applies to all hosts.')
            for title in ('B', 'C'):
                assert write.create_node(VAULT, title, title, f'{title} relies on A.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            git('add', '-A')
            git('commit', '-m', 's0')
            idx = graph.Index(VAULT)
            aid = idx.node(idx.locate('A')[0]).id
            s0 = rechecks.state(idx.locate('A')[0].read_bytes())
            # Edit A (s0 -> s1) and judge as changed -> B and C propagate to recheck_jobs.
            write.update_node(VAULT, 'A', old_text='all hosts.', new_text='Linux hosts only.')
            git('add', '-A')
            git('commit', '-m', 's1')
            s1 = rechecks.state(idx.locate('A')[0].read_bytes())
            cj = rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0][0]
            rechecks.record_claim(VAULT, cj['target_key'], cj['from_states'], cj['target_state'],
                                  'changed', 'Scope narrowed to Linux.')
            assert not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert sorted(i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]) == ['B', 'C']
            # Close B and C at s1, then test chained unchanged (s1 -> s2 -> s3) and multi-device conflict.
            write.update_node(VAULT, 'B', rechecked=['A'])
            write.update_node(VAULT, 'C', rechecked=['A'])
            write.update_node(VAULT, 'A', old_text='Linux hosts only.', new_text='Linux hosts only (note 1).')
            git('add', '-A')
            git('commit', '-m', 's2')
            s2 = rechecks.state(idx.locate('A')[0].read_bytes())
            rechecks.record_claim(VAULT, aid, [s1], s2, 'unchanged', 'Note 1 wording only.')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            write.update_node(VAULT, 'A', old_text='note 1', new_text='note 2')
            git('add', '-A')
            git('commit', '-m', 's3')
            s3 = rechecks.state(idx.locate('A')[0].read_bytes())
            rechecks.record_claim(VAULT, aid, [s2], s3, 'unchanged', 'Note 2 wording only.')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0], 'chained unchanged must stay complete'
            # Multi-device conflict on s2 -> s3: another device judged changed -> changed wins conservatively.
            rechecks.record_claim(VAULT, aid, [s2], s3, 'changed', 'Other device saw condition shift.')
            assert sorted(i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]) == ['B', 'C']
            # Even if a third device wrote a direct s1 -> s3 unchanged, the s2 -> s3 changed path still wins.
            rechecks.record_claim(VAULT, aid, [s1], s3, 'unchanged', 'Direct unchanged conflicts with changed hop.')
            assert sorted(i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]) == ['B', 'C']
        """)

    @on_every_system
    def test_recheck_thesis_gate_cumulative_diff_oversize_bypass_and_validation(self):
        self.check_case("""
            import subprocess
            from osk import rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            node('A', body='## Spec\\nInitial spec rule.\\n\\n## Notes\\nBackground note.')
            node('X', body='Target X initial claim.')
            assert write.create_node(VAULT, 'B', 'B', 'B cites A Spec.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'A#Spec'})['ok']
            assert write.create_node(VAULT, 'Y', 'Y', 'Y cites X.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'X'})['ok']
            git('add', '-A')
            git('commit', '-m', 'base')
            # Editing outside #Spec creates neither claim nor recheck.
            write.update_node(VAULT, 'A', old_text='Background note.', new_text='Background note revised.')
            assert not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            # Cumulative diff across two edits to #Spec (s0 -> s1 -> s2) shows change from s0 to s2.
            write.update_node(VAULT, 'A', old_text='Initial spec rule.', new_text='Mid spec rule.')
            git('add', '-A')
            git('commit', '-m', 'mid')
            write.update_node(VAULT, 'A', old_text='Mid spec rule.', new_text='Final spec rule.')
            claims = rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert len(claims) == 1 and claims[0]['target_key'].endswith('#Spec'), claims
            assert '-Initial spec rule.' in claims[0]['change']['diff'] and '+Final spec rule.' in claims[0]['change']['diff'], claims
            # Oversize diff (>6,000 chars) on X bypasses thesis gate and goes straight to recheck_jobs!
            huge = '\\n'.join(f'Detailed clause {i}: ' + ('x' * 70) for i in range(90))
            write.update_node(VAULT, 'X', old_text='Target X initial claim.', new_text=huge)
            # The provisional count includes X. Actual work still routes its oversized diff directly.
            assert rechecks.startup_counts(VAULT) == rechecks.StartupCounts(0, 0, 2, 2)
            assert [c['target_key'] for c in rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]] == [claims[0]['target_key']]
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['Y']
            # select_work orders recheck_claim_jobs ahead of recheck_jobs in work_order.
            planned = growth_plan.plan(VAULT, 5)
            planned['work_context'] = 'daily'
            growth_plan.select_work(planned, 5, [])
            order = [w['queue'] for w in planned['work_order'] if w['queue'] in ('recheck_claim_jobs', 'recheck_jobs')]
            assert order == ['recheck_claim_jobs', 'recheck_jobs'], planned['work_order']
            # Packet validation isolates malformed recheck_claim entries (invalid/non-string result, duplicate, unselected, extra field).
            manifest = register({**planned, 'scope_jobs': []})
            ck = planned['recheck_claim_jobs'][0]['key']
            for bad in (
                [{'key': ck, 'result': 'deferred', 'reason': 'bad enum'}],
                [{'key': ck, 'result': ['changed'], 'reason': 'non-string result'}],
                [{'key': ck, 'result': 'changed', 'reason': 'extra', 'proposal': 'nope'}],
                [{'key': 'recheck_claim:unknown:deadbeef', 'result': 'changed', 'reason': 'unselected'}],
                [{'key': ck, 'result': 'changed', 'reason': 'dup1'}, {'key': ck, 'result': 'unchanged', 'reason': 'dup2'}],
            ):
                out = growth_reviews.checkpoint(VAULT, {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
                                                                        'recheck_claim': bad}})
                assert not out['ok'] and out['errors'], (bad, out)
            # Heading-range unchanged claim clears B cleanly.
            ok_out = growth_reviews.checkpoint(VAULT, {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
                'recheck_claim': [{'key': ck, 'result': 'unchanged', 'reason': 'Spec wording only.'}]}})
            assert ok_out['ok'] and not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0], ok_out
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['Y']
        """)

    @on_every_system
    def test_recheck_thesis_gate_separates_distinct_start_states_on_revert(self):
        self.check_case("""
            import subprocess
            from osk import rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            node('A', body='Rule A applies to all hosts.')
            assert write.create_node(VAULT, 'B', 'B', 'B cites A at s0.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            git('add', '-A')
            git('commit', '-m', 's0')
            s0 = rechecks.state(graph.Index(VAULT).locate('A')[0].read_bytes())
            # s1 narrows to Linux; C binds at s1.
            write.update_node(VAULT, 'A', old_text='all hosts.', new_text='Linux hosts only.')
            assert write.create_node(VAULT, 'C', 'C', 'C cites A at s1.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            git('add', '-A')
            git('commit', '-m', 's1')
            s1 = rechecks.state(graph.Index(VAULT).locate('A')[0].read_bytes())
            # s2 reverts back to all hosts (minor wording tweak) — s0->s2 is unchanged, s1->s2 is changed!
            write.update_node(VAULT, 'A', old_text='Linux hosts only.', new_text='all hosts (clarified).')
            claims = rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert len(claims) == 2, claims
            by_start = {c['from_states'][0]: c for c in claims}
            assert set(by_start) == {s0, s1}, by_start
            assert by_start[s0]['citing_nodes'] == ['B'] and by_start[s1]['citing_nodes'] == ['C']
            assert '-Rule A applies to all hosts.' in by_start[s0]['change']['diff']
            assert '-Rule A applies to Linux hosts only.' in by_start[s1]['change']['diff']
            # Judging s0->s2 unchanged closes B only, leaving s1->s2 open for C.
            rechecks.record_claim(VAULT, by_start[s0]['target_key'], [s0], by_start[s0]['target_state'],
                                  'unchanged', 's0 and s2 share the same all-hosts thesis.')
            remaining = rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert len(remaining) == 1 and remaining[0]['from_states'] == [s1] and remaining[0]['citing_nodes'] == ['C']
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            # Judging s1->s2 changed propagates C only while B stays complete.
            rechecks.record_claim(VAULT, by_start[s1]['target_key'], [s1], by_start[s1]['target_state'],
                                  'changed', 'Broadened from Linux only back to all hosts.')
            assert not rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['C']
        """)

    @on_every_system
    def test_recheck_thesis_gate_carry_preserves_multi_device_conflict_after_citing_edit(self):
        self.check_case("""
            import subprocess
            from osk import rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            node('A', body='Target claim s0.')
            assert write.create_node(VAULT, 'B', 'B', 'B cites A.', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            git('add', '-A')
            git('commit', '-m', 's0')
            idx = graph.Index(VAULT)
            aid = idx.node(idx.locate('A')[0]).id
            s0 = rechecks.state(idx.locate('A')[0].read_bytes())
            write.update_node(VAULT, 'A', old_text='Target claim s0.', new_text='Target claim s1.')
            git('add', '-A')
            git('commit', '-m', 's1')
            s1 = rechecks.state(idx.locate('A')[0].read_bytes())
            # Device A judges s0->s1 unchanged, then edits citing node B without explicit recheck.
            rechecks.record_claim(VAULT, aid, [s0], s1, 'unchanged', 'Device A saw wording tweak.')
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            write.update_node(VAULT, 'B', old_text='B cites A.', new_text='B cites A with extra note.')
            carried = [r for r in core.ledger_read(rechecks.ledger_path(VAULT)) if r.get('reason') == rechecks.CARRIED][-1]
            assert carried['target_state'] == s0, carried
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            # Device B later syncs a conflicting changed claim for s0->s1 -> B must reopen!
            rechecks.record_claim(VAULT, aid, [s0], s1, 'changed', 'Device B found thesis shift.')
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['B']
            # Explicit recheck on B without body edit writes s1 and closes B permanently.
            write.update_node(VAULT, 'B', rechecked=['A'])
            assert not rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            last = [r for r in core.ledger_read(rechecks.ledger_path(VAULT)) if r.get('kind') == 'complete'][-1]
            assert last['target_state'] == s1 and last['result'] == 'unchanged', last
        """)

    @on_every_system
    def test_recheck_thesis_gate_does_not_hide_an_escalated_review(self):
        self.check_case("""
            import subprocess
            from osk import rechecks
            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init')
            git('config', 'user.email', 'test@example.com')
            git('config', 'user.name', 'Test')
            node('A', body='Target claim s0.')
            for title in ('B', 'C'):
                assert write.create_node(VAULT, title, title, f'{title} relies on A.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            write.update_node(VAULT, 'A', add_edges={'derived-from': 'B'})   # A and B cite each other
            git('add', '-A')
            git('commit', '-m', 's0')
            write.update_node(VAULT, 'B', old_text='B relies on A.', new_text='B still relies on A.')
            write.update_node(VAULT, 'A', old_text='Target claim s0.', new_text='Target claim s1.', rechecked=['B'])
            git('add', '-A')
            git('commit', '-m', 's1')
            # The daily review gave (B, A) up before C's claim is judged.
            idx = graph.Index(VAULT)
            aid = idx.node(idx.locate('A')[0]).id
            bid = idx.node(idx.locate('B')[0]).id
            b_state = rechecks.state(idx.locate('B')[0].read_bytes())
            a_state = rechecks.state(idx.locate('A')[0].read_bytes())
            plan = core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind': 'plan', 'work_context': 'daily',
                                      'candidates': [], 'scope_jobs': [], 'organization_jobs': [],
                                      'eviction_jobs': [], 'recheck_jobs': [{'key': f'recheck:{bid}:{aid}'}]})
            core.ledger_append(growth_ledger.ledger_path(VAULT), {
                'kind': 'recheck_review', 'manifest': plan['rid'], 'key': f'recheck:{bid}:{aid}',
                'outcome': 'escalated', 'reason': 'Needs user decision.', 'proposal': 'Update B to match s1.',
                'node': 'B', 'target': '[[A]]', 'node_state': b_state, 'target_state': a_state,
                'recheck_head': rechecks.head(VAULT)})
            # B must stay in escalated user review; only C enters thesis-gate claim_candidates!
            ready = rechecks.candidates(VAULT, graph.Index(VAULT))[0]
            assert [i['node'] for i in ready] == ['B'] and 'escalated' in ready[0], ready
            claims = rechecks.claim_candidates(VAULT, graph.Index(VAULT))[0]
            assert len(claims) == 1 and claims[0]['citing_nodes'] == ['C'] and claims[0]['pair_count'] == 1, claims
            rep = rechecks.report(VAULT, graph.Index(VAULT))
            assert [h['node'] for h in rep['escalated']] == ['B'] and rep['claim_pending'] == {'targets': 1, 'pairs': 1}, rep
            sys.path.insert(0, str(Path(growth.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            note = hook._recheck_note(VAULT, rechecks)
            assert 'awaiting user review: 1' in note and 'claim assessment candidates before history checks: 1 (pairs: 1)' in note, note
            # Even after C is cleared by an unchanged claim, B's escalated review stays visible until closed.
            rechecks.record_claim(VAULT, claims[0]['target_key'], claims[0]['from_states'], claims[0]['target_state'],
                                  'unchanged', 'Only C was judged unchanged.')
            rep2 = rechecks.report(VAULT, graph.Index(VAULT))
            assert [h['node'] for h in rep2['escalated']] == ['B'] and 'claim_pending' not in rep2, rep2
            # Editing B without explicit rechecked=['A'] must NOT carry completion via C's unchanged claim!
            assert aid not in rechecks.complete_keys(VAULT, graph.Index(VAULT), idx.locate('B')[0], idx.node(idx.locate('B')[0]).meta)
            write.update_node(VAULT, 'B', old_text='B still relies on A.', new_text='B still relies on A (unrelated note).')
            assert [i['node'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]] == ['B'], 'escalated pair vanished after unrelated edit'
            write.update_node(VAULT, 'B', rechecked=['A'])
            write.update_node(VAULT, 'A', rechecked=['B'])
            assert not rechecks.report(VAULT, graph.Index(VAULT))
        """)

    @on_every_system
    def test_a_rename_keeps_the_pairs_the_thesis_gate_closed(self):
        # A rename respells links in the citing node, in its evidence or in both. A pair that only a judgement had closed
        # stays closed and keeps the state it was checked against, so another device can still judge the change otherwise.
        self.check_case(GATE + """
            from osk import approval_acts, approvals, region_tree
            carry = rechecks.carry_mechanical_edits
            def twice(*args):
                carry(*args)
                assert carry(*args) == 0, 'a rename that resumed after an interruption wrote its records again'
            rechecks.carry_mechanical_edits = twice
            see, rule = ' holds, see [[X]].', chr(10) * 2 + '## Rule' + chr(10) * 2
            mk('X')
            mk('A'); mk('B', 'A', body='B' + see)
            mk('C', body='C' + see); mk('D', 'C')
            mk('E', body='E' + see); mk('F', 'E', body='F' + see)
            mk('G', body='About G.' + rule + 'G' + see); mk('H', 'G#Rule')
            mk('I', body='I holds, see [[I]].'); mk('J', 'I')
            commit()
            for title in 'ACEGI':
                fix(title)
            judged = judge('unchanged')
            assert len(judged) == 5 and found() == ([], []), found()
            for old, new in (('X', 'X2'), ('I', 'I2'), ('X2', 'X')):
                rename(old, new)
                assert found() == ([], []), (new, found())
            region = '00_Scope/W1'
            approval_acts.protect(VAULT, region, 'review')
            rename('X', 'X2')
            approval_acts.revert(VAULT, region, approvals.approved_hash(VAULT, region),
                                 region_tree.working_tree_hash(VAULT, region), 'no')
            assert '[[X]]' in contract.parse(graph.Index(VAULT).locate('C')[0]).body and found() == ([], []), found()
            rows = [r for r in core.ledger_read(rechecks.ledger_path(VAULT)) if r['kind'] == 'complete']
            assert len({(r['node'], r['target_state']) for r in rows}) == 5, rows
            another_device(judged)
            assert found() == (['B', 'D', 'F', 'H', 'J'], []), found()
        """)

    @on_every_system
    def test_a_rename_leaves_an_open_pair_open(self):
        # It closes nothing, and evidence that was judged to have changed its claim is not judged again.
        self.check_case(GATE + """
            see = ' holds, see [[X]].'
            mk('X')
            mk('A', body='A' + see); mk('B', 'A'); mk('C'); mk('D', 'C', body='D' + see)
            mk('E', body='E' + see); mk('F', 'E'); mk('G'); mk('H', 'G', body='H' + see)
            commit(); fix('A'); fix('C'); judge('changed'); fix('E'); fix('G')
            assert found() == (['B', 'D'], ['F', 'H']), found()
            rename('X', 'X2')
            # a judgement closes a pair only while its citing node stands as checked: H goes straight to a recheck
            assert found() == (['B', 'D', 'H'], ['F']), found()
            judge('unchanged'); same('B', 'A'); same('D', 'C'); same('H', 'G')
            assert found() == ([], []), found()
        """)

    @on_every_system
    def test_a_rename_neither_hides_nor_invents_a_loop(self):
        # A and C cite each other. The user changed C, a recheck corrected A, and that is back at C.
        start = GATE + """
            mk('X'); mk('A'); mk('C', 'A', body='C relies on A, see [[X]].'); cite('A', 'C')
            commit(); fix('C'); judge('changed'); fix('A', 'C'); commit()
            judged = judge('unchanged')     # the correction left the claim of A alone, says this device
            assert found() == ([], []), found()
            """
        # The pair was carried forward on the strength of that judgement. Once it is disputed, C never agreed with the new A.
        for between in ("rename('X', 'X2')", "fix('C'); judge('unchanged')"):
            self.check_case(start + between + """
            another_device(judged)
            assert jobs() == [('C', 'A', ['A', 'C'])], jobs()
            """)
        # Undisputed, the loop ended there: a later change by the user is a new one.
        self.check_case(start + """
            rename('X', 'X2'); fix('A'); judge('changed')
            assert jobs() == [('C', 'A', [])], jobs()
        """)
        # An open pair stays in its loop, whichever of the two a rename respells.
        self.check_case(CHAIN + """
            mk('X'); mk('Y'); mk('A', body='A holds, see [[Y]].')
            mk('C', 'A', body='C relies on A, see [[X]].'); cite('A', 'C')
            fix('C'); fix('A', 'C')
            for old, new in ((None, None), ('X', 'X2'), ('Y', 'Y2')):
                assert not old or node_moves.rename_node(VAULT, old, new)['ok']
                assert jobs() == [('C', 'A', ['A', 'C'])], (new, jobs())
        """)
        # B was edited elsewhere, so its pairs are open when a rename respells C. The correction of B for A names C along.
        self.check_case(GATE + """
            mk('X'); mk('A'); mk('C', body='C relies on B, see [[X]].'); mk('B', 'A', 'C'); cite('C', 'B')
            path = graph.Index(VAULT).locate('B')[0]
            path.write_text(path.read_text(encoding='utf-8').replace('its bases', 'them'), encoding='utf-8', newline=chr(10))
            rename('X', 'X2'); fix('A'); fix('B', 'A', 'C')
            assert jobs() == [('C', 'B', [])], jobs()
        """)

    @on_every_system
    def test_a_rename_between_two_judgements_does_not_hide_their_dispute(self):
        # A and C cite each other, and the correction of A is back at C. Device 1 judged it; device 2, which knew nothing of
        # that, renamed X first, so its judgement leads to another state of A. The merged ledger holds both.
        loop = [('C', 'A', ['A', 'C'])]
        for one, two, want in (('unchanged', 'changed', loop), ('changed', 'unchanged', loop), ('unchanged', 'unchanged', [])):
            self.check_case(GATE + f"""
            ledger = rechecks.ledger_path(VAULT)
            mk('X'); mk('A', body='A holds, see [[X]].'); mk('C', 'A'); cite('A', 'C')
            commit(); fix('C'); judge('changed'); fix('A', 'C'); commit()
            base = ledger.read_bytes()
            judge({one!r}); first = ledger.read_bytes()[len(base):]
            ledger.write_bytes(base)
            rename('X', 'X2'); judge({two!r}); second = ledger.read_bytes()[len(base):]
            for rows in (first + second, second + first):
                ledger.write_bytes(base + rows)
                assert jobs() == {want!r} and not jobs('W1'), (jobs(), jobs('W1'))
            """)

    def test_a_rename_carries_records_of_the_old_definition(self):
        # Before v5.0 a state measured the whole body, its observation section included.
        self.check_case(CHAIN + """
            see = ' holds, see [[X]].' + chr(10) * 2 + '# 관측' + chr(10) * 2 + '- 2026-10-05 · `c38d8ef2#1` — seen'
            mk('X'); mk('A', body='A' + see); mk('B', 'A', body='B' + see)
            idx = graph.Index(VAULT)
            old = {}
            for title in 'AB':
                path = idx.locate(title)[0]
                data = path.read_bytes()
                old[title] = (idx.node(path).id, core.sha256_bytes(data[contract.body_offset(data):]))
            core.ledger_append(rechecks.ledger_path(VAULT), rechecks._row(*old['B'], *old['A'], 'unchanged'))
            assert not rechecks.report(VAULT), rechecks.report(VAULT)
            assert node_moves.rename_node(VAULT, 'X', 'X2')['ok']
            assert not rechecks.report(VAULT), rechecks.report(VAULT)
        """)

    @on_every_system
    def test_a_rename_leaves_what_the_user_was_asked_with_the_user(self):
        self.check_case(GATE + """
            mk('X'); mk('A', body='A holds, see [[X]].'); mk('B', 'A', body='B holds, see [[X]].'); mk('D', 'B')
            cite('A', 'B')
            idx = graph.Index(VAULT)
            path = idx.locate('B')[0]
            state = lambda: rechecks.state(path.read_bytes())
            fix('A'); before = state(); fix('B', 'A'); daily(report=('escalated', 'A'))
            rechecks.record_claim(VAULT, idx.node(path).id, [before], state(), 'unchanged', 'r')      # it closes D only
            assert found() == (['A'], []) and held() == [('A', 'B', ['A', 'B'])], (found(), held())
            for old, new, name in (('X', 'X2', 'B'), ('B', 'B2', 'B2')):
                rename(old, new)
                assert found() == (['A'], []) and held() == [('A', name, ['A', name])], (new, found(), held())
            same('A', 'B2')
            assert not rechecks.report(VAULT)
        """)

    @on_every_system
    def test_a_rename_keeps_a_pair_that_another_device_wired(self):
        # Device 2 wired D to A while device 1 renamed X, which respelled A. The merged ledger holds both.
        self.check_case(GATE + """
            ledger, folder = rechecks.ledger_path(VAULT), VAULT.root / '00_Scope/W1'
            mk('X'); mk('A', body='A holds, see [[X]].'); mk('B', 'A'); commit()
            base = ledger.read_bytes()
            mk('D', 'A')
            two, wired = ledger.read_bytes()[len(base):], (folder / 'D.md').read_bytes()
            ledger.write_bytes(base); (folder / 'D.md').unlink()
            rename('X', 'X2')
            one = ledger.read_bytes()[len(base):]
            (folder / 'D.md').write_bytes(wired)
            for blocks in (one + two, two + one):
                ledger.write_bytes(base + blocks)
                assert found() == ([], []), found()
        """)

    def test_step4_legacy_3col_mandatory_validate_and_doctor_guidance(self):
        # #491 Step 4 (A1): legacy 3-col observation lines fail validate immediately on ALL vaults
        # regardless of `evidence-section` activation state, never get hijacked by `doctor --repair`,
        # and route users to `doctor --migrate` across doctor, health_check, and update_health.
        self.check_case("""
            from osk import cli, contract, core, doctor, health_check, raw, update_health, validate, write

            rec = raw.record_path(VAULT, None, 'claude-5401a111' + '0' * 24)
            raw.write_raw(VAULT, rec, raw.round_block(1, 'q1', 'g1', cited={
                'harness': 'claude', 'conversation': 'c-s4-a1', 'turn': 't1',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'q1'), 'turn_date': '2026-11-10'}))
            c1 = raw.coordinate(VAULT, rec, 1, raw.Records(VAULT))

            created = write.create_node(VAULT, 'Legacy3ColA1', 'a1 host', 'Claim.', 'gpt-6-astra', space='00_Scope/W1')
            p = VAULT.root / created['path']
            head = p.read_bytes()[:contract.body_offset(p.read_bytes())]
            p.write_bytes(head + f'Claim.\\n\\n# 관측\\n\\n- 2026-11-10 · `{c1}` · 지지 — 구형 3칸\\n'.encode('utf-8'))

            # 1) Unrecorded evidence-section -> STILL FAIL on legacy 3-col check, while 근거 절 stays clean.
            rep0 = validate.run(VAULT, cli.published_tools)
            assert rep0['verdict'] == 'FAIL' and not rep0['evidence_section_active'], rep0
            assert any(validate.LEGACY_3COL_CHECK in d for d in rep0['fail']), rep0['fail']
            assert not any('Evidence section' in d for d in rep0['fail']), rep0['fail']
            assert rep0['evidence_section'] == {}, rep0['evidence_section']
            assert rep0['evidence_section_legacy_3col'] == {'nodes': 1, 'lines': 1, 'fix': 'osk doctor --migrate'}

            # 2) Explicitly deactivated evidence-section -> STILL FAIL.
            core.ledger_append(VAULT.validators, {'kind': 'deactivate', 'rule': 'evidence-section', 'reason': 'test'})
            rep_off = validate.run(VAULT, cli.published_tools)
            assert rep_off['verdict'] == 'FAIL' and not rep_off['evidence_section_active'], rep_off
            assert any(validate.LEGACY_3COL_CHECK in d for d in rep_off['fail']), rep_off['fail']

            # 3) Activated evidence-section -> STILL FAIL only on legacy 3-col, not 근거 절.
            core.ledger_append(VAULT.validators, {'kind': 'activate', 'rule': 'evidence-section', 'reason': 'test'})
            rep_on = validate.run(VAULT, cli.published_tools)
            assert rep_on['verdict'] == 'FAIL' and rep_on['evidence_section_active'], rep_on
            assert any(validate.LEGACY_3COL_CHECK in d for d in rep_on['fail']), rep_on['fail']
            assert not any('Evidence section' in d for d in rep_on['fail']), rep_on['fail']

            # 4) doctor --repair and --repair unsourced NEVER hijack valid 3-col lines.
            before_bytes = p.read_bytes()
            rep_r1, code_r1 = doctor.repair(VAULT, demote=False)
            rep_r2, code_r2 = doctor.repair(VAULT, demote=True)
            assert (code_r1, rep_r1['applied']) == (0, None), rep_r1
            assert (code_r2, rep_r2['applied']) == (0, None), rep_r2
            assert p.read_bytes() == before_bytes

            # 5) doctor --vault & health_check guide legacy 3-col strictly to --migrate (not --repair).
            vrep, vcode = doctor.vault(VAULT, cli.published_tools)
            assert vcode == 1
            chk = {i['check']: i for i in vrep['items']}
            assert chk[f'Validation: {validate.LEGACY_3COL_CHECK}']['level'] == 'fail'
            assert '--migrate' in chk[f'Validation: {validate.LEGACY_3COL_CHECK}']['fix']
            assert '--repair' not in chk[f'Validation: {validate.LEGACY_3COL_CHECK}']['fix']
            assert 'Observation section repair' not in chk

            agent, user, news = health_check.session_notice(VAULT)
            assert 'doctor --migrate' in agent and 'doctor --repair' not in agent, agent
            assert news == {validate.LEGACY_3COL_CHECK: 1, 'usage/Pending migrations': 1}, news
            assert vrep['usage']['migrations'] == {'pending': 1, 'unread': 0}, vrep['usage']
            surf = health_check.surface(VAULT)
            assert 'doctor --migrate' in surf['how'] and 'doctor --repair' not in surf['how'], surf

            # A previous engine may already have recorded this failure under its Korean label.
            legacy_hint = health_check._fix_hint({'구형 3칸 관측 줄': 1})
            assert 'doctor --migrate' in legacy_hint and 'doctor --repair' not in legacy_hint
            # Mixed failures (both 근거 절 and 구형 3칸 관측 줄) mention both --migrate and --repair.
            health_check.record(VAULT, 'FAIL', {validate.LEGACY_3COL_CHECK: 1, '근거 절': 2}, started=9999999999.0)
            mix_agent, _, _ = health_check.session_notice(VAULT)
            mix_surf = health_check.surface(VAULT)
            assert 'doctor --migrate' in mix_agent and 'doctor --repair' in mix_agent, mix_agent
            assert 'doctor --migrate' in mix_surf['how'] and 'doctor --repair' in mix_surf['how'], mix_surf

            # update_health reports introduced legacy 3-col failure and pending 6th migration.
            clean_before = {'verdict': 'PASS', 'failures': {}, 'migrations': {}, 'migrations_unread': {}}
            after_h = doctor.health(VAULT, cli.published_tools)
            diff = update_health.compare(clean_before, after_h)
            assert validate.LEGACY_3COL_CHECK in diff['introduced'], diff
            assert any('Legacy three-column observation lines' in k for k in diff['migrations']), diff
        """)

    def test_observation_migration_and_repair_preserve_external_edits_after_logging(self):
        for action in ('migrate', 'repair'):
            with self.subTest(action=action):
                self.check_case(r"""
                    from unittest import TestCase, mock
                    from osk import distillation_store as ds, doctor, evidence_migration as em

                    run = doctor.ACTION
                    repairing = run is doctor.repair
                    (VAULT.root / '_sources').mkdir(exist_ok=True)
                    (VAULT.root / '_sources/report.md').write_bytes(b'Report')
                    prefix = '자료 ' if repairing else ''
                    line = f'- 2026-11-10 · {prefix}`_sources/report.md` · 지지 — report'
                    old_node('Race', 'Claim.\n\n# 관측\n\n' + line + '\n')
                    rel = '00_Scope/W1/Race.md'
                    path = VAULT.root / rel
                    edited = path.read_bytes().replace(b'Claim.', b'External edit.')
                    original = core.sha256_file(path)
                    hub = '00_Scope/W1/W1.md'
                    ds.save(VAULT, {
                        'version': 2, 'key': 'race', 'kind': 'create_node', 'status': 'complete',
                        'target': {'id': contract.parse(path).id, 'name': 'Race', 'path': rel,
                                   'hash': original, 'paragraphs': [core.sha256_bytes(line.encode())]},
                        'sources': [], 'hub': {'id': contract.parse(VAULT.root / hub).id, 'name': 'W1', 'path': hub},
                    })
                    receipt = ds.load(VAULT, 'race')
                    events = em.events_path(VAULT)
                    append = core.ledger_append
                    def save_after_log(ledger, row, *args, **kwargs):
                        result = append(ledger, row, *args, **kwargs)
                        if ledger == events and row.get('kind') == 'transform' and row['source'] == rel:
                            path.write_bytes(edited)
                        return result

                    first, code = run(VAULT, plan_only=True)
                    assert code == 0 and not first['applied'], first
                    with mock.patch.object(core, 'ledger_append', save_after_log):
                        with TestCase().assertRaises(core.TargetChangedError):
                            run(VAULT)
                    assert path.read_bytes() == edited
                    assert ds.load(VAULT, 'race') == receipt
                    pattern = 'evidence-repair-*.txt' if repairing else 'observation-2col-*.txt'
                    interrupted, = events.parent.glob(pattern)
                    assert '## Results' not in interrupted.read_text(encoding='utf-8')
                    assert core.ledger_read(events)[-1]['before'] == original

                    # The intent remains in the ledger. A fresh run uses the edited bytes.
                    again, code = run(VAULT, plan_only=True)
                    assert code == 0 and again['review_id'] != first['review_id'], again
                    assert path.read_bytes() == edited
                    done, code = run(VAULT)
                    assert code == 0 and done['applied'], done
                    assert b'External edit.' in path.read_bytes()
                    fixed = next(s for s in contract.parse(path).body.splitlines() if s.startswith('- '))
                    assert fixed != line and ds.load(VAULT, 'race')['target']['paragraphs'] == [core.sha256_bytes(fixed.encode())]
                    event = core.ledger_read(events)[-1]
                    assert event['before'] == core.sha256_bytes(edited) and event['after'] == core.sha256_file(path)
                    completed, = set(events.parent.glob(pattern)) - {interrupted}
                    assert '## Results' in completed.read_text(encoding='utf-8')
                    assert '## Results' not in interrupted.read_text(encoding='utf-8')
                    assert not run(VAULT)[0]['applied']
                """.replace('doctor.ACTION', 'doctor.' + action))

    @on_every_system
    def test_step4_two_col_migration_lossless_txt_manifest_posthoc_and_chain(self):
        # #491 Step 4 (A2 + A3 + A4): 6th migration runs after heading -> date -> dedup,
        # performs lossless 1:1 rewrite preserving CRLF/no-EOF-newline/spacing/updated/rechecks,
        # writes a .txt manifest with ## Later counterexamples (never modifying knowledge nodes with extra sections),
        # carries completed local distillation receipts (without running upgrade_legacy_paragraphs),
        # carries heading-range rechecks, and is completely idempotent on re-run.
        self.check_case("""
            import re as _re
            import subprocess
            from osk import (cli, contract, core, distillation as D, distillation_store as ds,
                             doctor, evidence, evidence_migration as em, graph, raw, rechecks, validate, write)

            def git(*args):
                r = subprocess.run(['git', '-C', str(VAULT.root), *args], capture_output=True, text=True)
                assert r.returncode == 0, r.stderr
            git('init'); git('config', 'user.email', 't@e'); git('config', 'user.name', 't')

            # Two fork records pointing to the same Claude turn UUID + user hash (for dedup -> two_col chain).
            usha = core.sha256_bytes(b'fork-q1')
            h_a = {'harness': 'claude', 'conversation': 'conv-a', 'turn': '54021111-2222-3333-4444-555555555555',
                   'user_by': 'engine', 'user_sha256': usha, 'turn_date': '2026-10-15'}
            h_b = {'harness': 'claude', 'conversation': 'conv-b', 'turn': '54021111-2222-3333-4444-555555555555',
                   'user_by': 'engine', 'user_sha256': usha, 'turn_date': '2026-10-15'}
            pa = raw.record_path(VAULT, None, 'claude-5402aaaa' + '0' * 24)
            pb = raw.record_path(VAULT, None, 'claude-5402bbbb' + '0' * 24)
            raw.write_raw(VAULT, pa, raw.round_block(1, 'fork-q1', 'ga', cited=h_a))
            raw.write_raw(VAULT, pb, raw.round_block(1, 'fork-q1', 'gb', cited=h_b))
            # A later turn for post-hoc counterexample testing.
            pc = raw.record_path(VAULT, None, 'claude-5402cccc' + '0' * 24)
            raw.write_raw(VAULT, pc, raw.round_block(1, 'posthoc-q', 'gc', cited={
                'harness': 'claude', 'conversation': 'conv-c', 'turn': 'uuid-s4-c1',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'posthoc-q'), 'turn_date': '2026-11-20'}))
            recs = raw.Records(VAULT)
            ca, cb, cc = raw.coordinate(VAULT, pa, 1, recs), raw.coordinate(VAULT, pb, 1, recs), raw.coordinate(VAULT, pc, 1, recs)
            rel_c = core.posix_rel(pc.resolve(), VAULT.root)

            # 1) Main host node: created 2026-10-15, has 지지/조건/반례, already-prefixed 조건:/반례:,
            #    post-hoc 반례 (2026-11-20 > 2026-10-15), same-day 반례 (2026-10-15 == created -> NOT post-hoc),
            #    mixed existing 2-col line with double internal spaces preserved, CRLF, and NO trailing newline!
            host = write.create_node(VAULT, 'TwoColHost', 'two col host', 'Main claim.', 'gpt-6-astra', space='00_Scope/W1')
            hp = VAULT.root / host['path']
            raw_h = hp.read_bytes().decode('utf-8')
            raw_h = raw_h.replace(host['id'], '261015-' + host['id'][7:], 1)
            raw_h = _re.sub(r'(?m)^created:.*$', 'created: 2026-10-15 09:00 (KST)', raw_h, count=1)
            off = contract.body_offset(raw_h.encode('utf-8'))
            body_crlf = (
                'Main claim.\\r\\n\\r\\n# 관측\\r\\n\\r\\n'
                f'- 2026-10-15 · `{ca}` · 지지 — support  with  spaces\\r\\n'
                f'- 2026-10-15 · `{ca}` · 조건 — needs flag\\r\\n'
                f'- 2026-10-15 · `{ca}` · 조건 — 조건: already prefixed cond\\r\\n'
                f'- 2026-10-15 · `{ca}` · 반례 — same day counter\\r\\n'
                f'- 2026-11-20 · `{cc}` · 반례 — posthoc failure case\\r\\n'
                f'- 2026-11-20 · `{cc}` · 반례 — 반례: already prefixed posthoc\\r\\n'
                f'- 2026-10-15 · `{ca}` — existing  2col  line'
            )
            hp.write_bytes(raw_h.encode('utf-8')[:off] + body_crlf.encode('utf-8'))
            host_id = contract.parse(hp).id
            # Add a legacy un-ACKed distillation journal pointing at TwoColHost (both legacy full-body target
            # and a downstream source reference) to verify carry_units preserves both without upgrading scope.
            hp_hash = core.sha256_file(hp)
            old_sup = f'- 2026-10-15 · `{ca}` · 지지 — support  with  spaces'
            ds.save(VAULT, {
                'version': 2, 'key': 'legacy-s4-target', 'kind': 'create_node', 'status': 'complete',
                'target': {'id': host_id, 'name': 'TwoColHost', 'path': host['path'],
                           'hash': hp_hash, 'paragraphs': [core.sha256_bytes(old_sup.encode())]},
                'sources': [{'kind': 'raw', 'ref': f'{rel_c}#1', 'hash': raw.round_hash(raw.read_exact(pc))}],
                'hub': None,
            })
            # Downstream node citing TwoColHost#관측 heading range + downstream receipt.
            down = write.create_node(VAULT, 'HeadingCiter', 'cites obs heading', 'Cites obs section.',
                                     'gpt-6-astra', space='00_Scope/W1', edges={'derived-from': 'TwoColHost#관측'})
            ds.save(VAULT, {
                'version': 2, 'key': 'legacy-s4-down', 'kind': 'create_node', 'status': 'complete',
                'target': {'id': down['id'], 'name': 'HeadingCiter', 'path': down['path'],
                           'hash': core.sha256_file(VAULT.root / down['path']),
                           'paragraphs': [core.sha256_bytes(b'Cites obs section.')]},
                'sources': [{'kind': 'node', 'id': host_id, 'name': 'TwoColHost', 'hash': hp_hash}],
                'hub': None,
            })

            # 2) Chained node: heading (## 근거) + wrong date (2026-11-25 -> 2026-10-15) + fork dedup
            #    with Astra's tricky case: `ca · 지지 — 반례: X` vs `cb · 반례 — X`!
            #    Because dedup runs BEFORE two_col, both distinct stances survive!
            chain = write.create_node(VAULT, 'ChainNode', 'chain host', 'Chain claim.', 'gpt-6-astra', space='00_Scope/W1')
            cp = VAULT.root / chain['path']
            c_head = cp.read_bytes()[:contract.body_offset(cp.read_bytes())]
            cp.write_bytes(c_head + (
                'Chain claim.\\n\\n## 근거\\n\\n'
                f'- 2026-11-25 · `{ca}` · 지지 — 반례: X\\n'
                f'- 2026-11-25 · `{cb}` · 반례 — X\\n'
            ).encode('utf-8'))

            git('add', '-A'); git('commit', '-qm', 'seed')
            rechecks.ensure_baseline(VAULT)
            before_host_updated = contract.parse(hp).meta['updated']
            before_host_state = rechecks.state(hp.read_bytes())
            before_chain_updated = contract.parse(cp).meta['updated']
            # Only migration interprets the pre-v5.6 heading as an observation section.
            before_chain_state = rechecks.state(cp.read_bytes(), rechecks.MIGRATION_HEADS)

            # Preview and run doctor.migrate (chaining heading -> date -> dedup -> two_col).
            plan, code = doctor.migrate(VAULT, plan_only=True)
            assert code == 0 and plan['ok'] and 'approval_required' not in plan, plan
            names = [m[0] for m in plan['plan']['migrations']]
            assert names[-1] == 'Legacy three-column observation lines → standard two-column format (v6.3)', names
            assert names.index('Merge duplicate observation lines from fork copies (v6.2)') < names.index('Legacy three-column observation lines → standard two-column format (v6.3)'), names

            done, code = doctor.migrate(VAULT)
            assert code == 0 and done['ok'], done
            two_col_res = [a for a in done['applied'] if 'Legacy three-column observation lines' in a['migration']][0]
            assert two_col_res['nodes'] == 2 and two_col_res['lines'] == 8 and two_col_res['holds'] == 0, two_col_res
            assert two_col_res['posthoc_counterexamples'] == 2, two_col_res
            manifests = [VAULT.root / item['manifest'] for item in done['applied']]
            assert all(p.suffix == '.txt' and p.is_file() for p in manifests), manifests
            assert not list(em.events_path(VAULT).parent.glob('*.md')), 'must never create .md manifest'

            # Verify TwoColHost bytes: CRLF, no trailing newline, 1:1 prefix rules, spacing, updated, state, no extra section.
            after_hp = hp.read_bytes()
            after_hp_text = after_hp.decode('utf-8')
            assert '\\r\\n' in after_hp_text and not after_hp_text.endswith('\\n'), repr(after_hp_text[-40:])
            assert f'- 2026-10-15 · `{ca}` — support  with  spaces\\r\\n' in after_hp_text
            assert f'- 2026-10-15 · `{ca}` — 조건: needs flag\\r\\n' in after_hp_text
            assert f'- 2026-10-15 · `{ca}` — 조건: already prefixed cond\\r\\n' in after_hp_text
            assert '조건: 조건:' not in after_hp_text and '반례: 반례:' not in after_hp_text
            assert f'- 2026-10-15 · `{ca}` — 반례: same day counter\\r\\n' in after_hp_text
            assert f'- 2026-11-20 · `{cc}` — 반례: posthoc failure case\\r\\n' in after_hp_text
            assert f'- 2026-11-20 · `{cc}` — 반례: already prefixed posthoc\\r\\n' in after_hp_text
            assert f'- 2026-10-15 · `{ca}` — existing  2col  line' in after_hp_text
            assert 'Later counterexamples' not in after_hp_text
            assert contract.parse(hp).meta['updated'] == before_host_updated
            assert rechecks.state(after_hp) == before_host_state

            # Verify ChainNode: heading converted, date aligned to 2026-10-15, BOTH distinct-stance lines survived dedup -> two_col!
            after_cp = cp.read_bytes()
            after_cp_body = contract.parse(cp).body
            assert '# 관측' in after_cp_body and '## 근거' not in after_cp_body
            assert after_cp_body.count(f'- 2026-10-15 · `{ca}` — 반례: X') == 2, after_cp_body
            assert contract.parse(cp).meta['updated'] == before_chain_updated
            assert rechecks.state(after_cp) == before_chain_state

            # Verify .txt manifest contents (stance breakdown + ## Later counterexamples with ONLY post-hoc lines).
            mtxt = (VAULT.root / two_col_res['manifest']).read_text(encoding='utf-8')
            assert '## Later counterexamples' in mtxt
            assert 'posthoc failure case' in mtxt and 'already prefixed posthoc' in mtxt
            assert 'same day counter' not in mtxt.split('## Later counterexamples', 1)[1]

            # Verify events.jsonl logged TWO_COL_RULE.
            ev_rows = [e for e in core.ledger_read(em.events_path(VAULT)) if e.get('rule') == em.TWO_COL_RULE]
            assert {e['source'] for e in ev_rows} == {host['path'], chain['path']}, ev_rows

            # Verify heading-range recheck carried over (zero false recheck candidates!).
            assert rechecks.candidates(VAULT, graph.Index(VAULT))[0] == [], rechecks.candidates(VAULT, graph.Index(VAULT))

            # Verify local distillation journals carried over WITHOUT running upgrade_legacy_paragraphs (A4).
            j_target = ds.load(VAULT, 'legacy-s4-target')
            j_down = ds.load(VAULT, 'legacy-s4-down')
            new_sup = f'- 2026-10-15 · `{ca}` — support  with  spaces'
            assert j_target['target']['hash'] == core.sha256_bytes(after_hp)
            assert j_target['target']['paragraphs'] == [core.sha256_bytes(new_sup.encode())]
            assert 'paragraphs_scope' not in j_target['target']
            assert j_down['sources'][0]['hash'] == core.sha256_bytes(after_hp)

            # Verify validate now PASSES and 2nd doctor.migrate is completely idempotent!
            vfinal = validate.run(VAULT, cli.published_tools)
            assert vfinal['verdict'] == 'PASS', vfinal
            assert doctor.migrate(VAULT) == ({'ok': True, 'applied': []}, 0)
            assert len(list(em.events_path(VAULT).parent.glob('observation-2col-*.txt'))) == 1
        """)

    def test_step4_two_col_holds_pending_distillation_multiline_and_protected_revert(self):
        # #491 Step 4 safeguards:
        # 1) In-flight pre-write distillation holds the node (never breaking before_hash replay).
        # 2) Wrapped multi-line 3-col observation holds the node with --repair guidance.
        # 3) Hold-only state is never hidden as "nothing to migrate" in doctor --vault or --migrate.
        # 4) Protected-region migration -> revert restores 3-col & re-triggers FAIL -> re-migrate -> approve -> PASS.
        self.check_case("""
            from osk import (approval_acts, approvals, cli, contract, core, distillation_store as ds,
                             doctor, evidence_migration as em, raw, region_tree, validate, write)

            rec = raw.record_path(VAULT, None, 'claude-5403dddd' + '0' * 24)
            raw.write_raw(VAULT, rec, raw.round_block(1, 'hold-q1', 'hold-g1', cited={
                'harness': 'claude', 'conversation': 'c-s4-h', 'turn': 't-h1',
                'user_by': 'engine', 'user_sha256': core.sha256_bytes(b'hold-q1'), 'turn_date': '2026-11-10'}))
            c1 = raw.coordinate(VAULT, rec, 1, raw.Records(VAULT))
            rel_rec = core.posix_rel(rec.resolve(), VAULT.root)

            # A) Node with in-flight pre-write distillation job.
            n_pend = write.create_node(VAULT, 'Pending3Col', 'pend', 'Pending claim.', 'gpt-6-astra', space='00_Scope/W1')
            pp = VAULT.root / n_pend['path']
            pp.write_bytes(pp.read_bytes()[:contract.body_offset(pp.read_bytes())]
                           + f'Pending claim.\\n\\n# 관측\\n\\n- 2026-11-10 · `{c1}` · 지지 — held by inflight\\n'.encode('utf-8'))
            pp_before = core.sha256_file(pp)
            ds.save(VAULT, {
                'version': 2, 'key': 'inflight-s4', 'kind': 'update_node', 'status': 'reserved',
                'target': {'id': n_pend['id'], 'name': 'Pending3Col', 'path': n_pend['path'],
                           'before_hash': pp_before, 'hash': 'sha256:' + 'f' * 64,
                           'paragraphs': [core.sha256_bytes(b'Next paragraph.')], 'paragraphs_scope': 'main_prose'},
                'sources': [{'kind': 'raw', 'ref': f'{rel_rec}#1', 'hash': raw.round_hash(raw.read_exact(rec))}],
                'hub': None,
            })

            # B) Node with wrapped multi-line 3-col observation.
            n_wrap = write.create_node(VAULT, 'Wrapped3Col', 'wrap', 'Wrapped claim.', 'gpt-6-astra', space='00_Scope/W1')
            wp = VAULT.root / n_wrap['path']
            wp.write_bytes(wp.read_bytes()[:contract.body_offset(wp.read_bytes())]
                           + f'Wrapped claim.\\n\\n# 관측\\n\\n- 2026-11-10 · `{c1}` · 조건 — first row\\n  second row\\n'.encode('utf-8'))

            # Hold-only state: doctor --vault warns about holds, and doctor --migrate exits 1 with held list!
            vrep, vcode = doctor.vault(VAULT, cli.published_tools)
            assert vcode == 1
            hold_items = [i for i in vrep['items'] if i['check'] == 'Deferred migrations']
            assert len(hold_items) == 1 and hold_items[0]['level'] == 'warn' and 'Items: 2' in hold_items[0]['detail'], vrep['items']
            mrep, mcode = doctor.migrate(VAULT)
            assert mcode == 1 and not mrep['ok'] and len(mrep['held']) == 2, mrep
            reasons = {h['path']: h['reason'] for h in mrep['held']}
            assert 'Pending distillation job' in reasons[n_pend['path']], reasons
            assert 'doctor --repair' in reasons[n_wrap['path']], reasons

            # Repair fixes wrapped 3-col into clean 2-col; clearing in-flight job unblocks Pending3Col.
            r_done, r_code = doctor.repair(VAULT)
            assert r_code == 0 and r_done['applied']['nodes'] == 1, r_done
            assert f'- 2026-11-10 · `{c1}` — 조건: first row second row' in contract.parse(wp).body
            ds.job_path(VAULT, 'inflight-s4').unlink()

            # Protected-region lifecycle: migrate -> revert -> FAIL -> re-migrate -> approve -> PASS!
            approval_acts.protect(VAULT, '00_Scope/W1', 'step4 revert check')
            try:
                plan, pcode = doctor.migrate(VAULT, plan_only=True)
                assert pcode == 0 and plan.get('protected_regions') == ['00_Scope/W1'], plan
                done, dcode = doctor.migrate(VAULT)
                assert dcode == 0 and done['applied'][0]['protected_regions'] == ['00_Scope/W1'], done
                assert validate.run(VAULT, cli.published_tools)['verdict'] == 'PASS'

                # Revert restores 3-col baseline and re-triggers mandatory FAIL!
                approval_acts.revert(VAULT, '00_Scope/W1', approvals.approved_hash(VAULT, '00_Scope/W1'),
                                     region_tree.working_tree_hash(VAULT, '00_Scope/W1'), 'revert migration')
                assert '· 지지 — held by inflight' in contract.parse(pp).body
                rep_rev = validate.run(VAULT, cli.published_tools)
                assert rep_rev['verdict'] == 'FAIL' and any(validate.LEGACY_3COL_CHECK in d for d in rep_rev['fail']), rep_rev

                # Re-migrate + approve makes 2-col the clean baseline!
                assert doctor.migrate(VAULT)[1] == 0
                approval_acts.approve(VAULT, '00_Scope/W1', approvals.approved_hash(VAULT, '00_Scope/W1'),
                                      region_tree.working_tree_hash(VAULT, '00_Scope/W1'), 'approve 2col migration')
                assert validate.run(VAULT, cli.published_tools)['verdict'] == 'PASS'
                assert approvals.state(VAULT, '00_Scope/W1') == 'clean'
            finally:
                if approvals.is_protected(VAULT, '00_Scope/W1'):
                    approval_acts.unprotect(VAULT, '00_Scope/W1', 'cleanup')
        """)

    def test_step4_round1_predecessor_pending_hold_and_mixed_migrate_remaining_holds(self):
        # PR #526 Round 1 review regressions:
        # 1) Predecessor migrations (heading/date/dedup) must ALSO hold nodes bound to an in-flight
        #    pre-write distillation so `before_hash` replay is never broken before two_col runs.
        # 2) When another migration applies cleanly while legacy 3-col nodes remain held, doctor.migrate
        #    must still return ok=False, exit code 1, and include the remaining held 3-col nodes.
        self.check_case("""
            from osk import (cli, contract, core, distillation_store as ds,
                             doctor, evidence_migration as em, raw, validate, write)

            usha = core.sha256_bytes(b'r1-q')
            h_a = {'harness': 'claude', 'conversation': 'c-r1-a', 'turn': '54041111-2222-3333-4444-555555555555',
                   'user_by': 'engine', 'user_sha256': usha, 'turn_date': '2026-10-20'}
            h_b = {'harness': 'claude', 'conversation': 'c-r1-b', 'turn': '54041111-2222-3333-4444-555555555555',
                   'user_by': 'engine', 'user_sha256': usha, 'turn_date': '2026-10-20'}
            pa = raw.record_path(VAULT, None, 'claude-5404aaaa' + '0' * 24)
            pb = raw.record_path(VAULT, None, 'claude-5404bbbb' + '0' * 24)
            raw.write_raw(VAULT, pa, raw.round_block(1, 'r1-q', 'g1', cited=h_a))
            raw.write_raw(VAULT, pb, raw.round_block(1, 'r1-q', 'g2', cited=h_b))
            recs = raw.Records(VAULT)
            ca, cb = raw.coordinate(VAULT, pa, 1, recs), raw.coordinate(VAULT, pb, 1, recs)
            rel_a = core.posix_rel(pa.resolve(), VAULT.root)

            # 1) Node needing heading + date + dedup + two_col AND bound to an in-flight pre-write distillation.
            n_pend = write.create_node(VAULT, 'PendingAllPreds', 'pend all', 'Pending claim.', 'gpt-6-astra', space='00_Scope/W1')
            pp = VAULT.root / n_pend['path']
            pp.write_bytes(pp.read_bytes()[:contract.body_offset(pp.read_bytes())] + (
                'Pending claim.\\n\\n## 근거\\n\\n'
                f'- 2026-11-25 · `{ca}` · 지지 — pred obs\\n'
                f'- 2026-11-25 · `{cb}` · 지지 — pred obs\\n'
            ).encode('utf-8'))
            pp_before_bytes = pp.read_bytes()
            pp_before_hash = core.sha256_bytes(pp_before_bytes)
            ds.save(VAULT, {
                'version': 2, 'key': 'inflight-r1-preds', 'kind': 'update_node', 'status': 'reserved',
                'target': {'id': n_pend['id'], 'name': 'PendingAllPreds', 'path': n_pend['path'],
                           'before_hash': pp_before_hash, 'hash': 'sha256:' + 'e' * 64,
                           'paragraphs': [core.sha256_bytes(b'Future prose.')], 'paragraphs_scope': 'main_prose'},
                'sources': [{'kind': 'raw', 'ref': f'{rel_a}#1', 'hash': raw.round_hash(raw.read_exact(pa))}],
                'hub': None,
            })

            # Verify ALL predecessor plans (heading/date/dedup) AND two_col_plan hold PendingAllPreds!
            for fn in (em.heading_plan, em.date_plan, em.dedup_plan, em.two_col_plan):
                hits = [it for it in fn(VAULT) if it['path'] == n_pend['path']]
                assert len(hits) == 1 and hits[0]['new'] is None and 'Pending distillation job' in hits[0]['reason'], (fn.__name__, hits)

            # 2) Separate clean 2-col node needing date migration while PendingAllPreds remains held.
            n_clean = write.create_node(VAULT, 'CleanDateOnly', 'clean date', 'Clean claim.', 'gpt-6-astra', space='00_Scope/W1')
            cp = VAULT.root / n_clean['path']
            cp.write_bytes(cp.read_bytes()[:contract.body_offset(cp.read_bytes())] + (
                f'Clean claim.\\n\\n# 관측\\n\\n- 2026-11-25 · `{ca}` — date fix needed\\n'
            ).encode('utf-8'))

            # The preview shows date migration for CleanDateOnly AND held list for PendingAllPreds.
            # Reporting holds must reuse the plans even when a distillation job exists.
            from unittest import mock
            with (mock.patch.object(em, 'heading_plan', wraps=em.heading_plan) as heading,
                  mock.patch.object(em, 'two_col_plan', wraps=em.two_col_plan) as two_col):
                plan, pcode = doctor.migrate(VAULT, plan_only=True)
                # A migration can write between steps. Do not pass a shared health index.
                heading.assert_called_once_with(VAULT, idx=None)
                two_col.assert_called_once_with(VAULT, idx=None)
            assert pcode == 0 and plan['ok'] and 'approval_required' not in plan, plan
            assert [m[0] for m in plan['plan']['migrations']] == ['Match observation line dates to the dates of the original turns (v6.2)'], plan
            assert len(plan.get('held') or []) == 1 and plan['held'][0]['path'] == n_pend['path'], plan

            # One command runs date migration on CleanDateOnly, leaves PendingAllPreds byte-identical,
            # and STILL returns ok=False, code=1 with remaining held 3-col node (validate is still FAIL!).
            done, dcode = doctor.migrate(VAULT)
            assert dcode == 1 and not done['ok'], done
            assert [a['migration'] for a in done['applied']] == ['Match observation line dates to the dates of the original turns (v6.2)'], done
            assert len(done.get('held') or []) == 1 and done['held'][0]['path'] == n_pend['path'], done
            assert f'- 2026-10-20 · `{ca}` — date fix needed' in contract.parse(cp).body
            assert pp.read_bytes() == pp_before_bytes, 'predecessor migration mutated in-flight distillation node!'
            assert validate.run(VAULT, cli.published_tools)['verdict'] == 'FAIL'

            # Once in-flight distillation clears, follow-up doctor.migrate completes everything and validate PASSES!
            ds.job_path(VAULT, 'inflight-r1-preds').unlink()
            final, fcode = doctor.migrate(VAULT)
            assert fcode == 0 and final['ok'] and 'held' not in final, final
            assert validate.run(VAULT, cli.published_tools)['verdict'] == 'PASS'

            # 3) PR #526 Round 2 regression: a 2-col-only node (NO legacy 3-col lines anywhere in the vault)
            #    held ONLY in a predecessor migration (date) by an in-flight distillation must still be reported
            #    in BOTH doctor --vault and doctor --migrate (never silently returning ok=True, code=0)!
            n_2col_hold = write.create_node(VAULT, 'DateHeld2Col', 'date held 2col', 'Two-col claim.', 'gpt-6-astra', space='00_Scope/W1')
            dp = VAULT.root / n_2col_hold['path']
            dp.write_bytes(dp.read_bytes()[:contract.body_offset(dp.read_bytes())] + (
                f'Two-col claim.\\n\\n# 관측\\n\\n- 2026-11-25 · `{ca}` — 2col date held by inflight\\n'
            ).encode('utf-8'))
            dp_before = dp.read_bytes()
            ds.save(VAULT, {
                'version': 2, 'key': 'inflight-r2-date-only', 'kind': 'update_node', 'status': 'reserved',
                'target': {'id': n_2col_hold['id'], 'name': 'DateHeld2Col', 'path': n_2col_hold['path'],
                           'before_hash': core.sha256_bytes(dp_before), 'hash': 'sha256:' + 'd' * 64,
                           'paragraphs': [core.sha256_bytes(b'Next 2col prose.')], 'paragraphs_scope': 'main_prose'},
                'sources': [{'kind': 'raw', 'ref': f'{rel_a}#1', 'hash': raw.round_hash(raw.read_exact(pa))}],
                'hub': None,
            })
            v2, _ = doctor.vault(VAULT, cli.published_tools)
            h_items = [i for i in v2['items'] if i['check'] == 'Deferred migrations']
            assert len(h_items) == 1 and h_items[0]['level'] == 'warn' and n_2col_hold['path'] in h_items[0]['detail'], v2['items']
            m2, c2 = doctor.migrate(VAULT)
            assert c2 == 1 and not m2['ok'] and m2['applied'] == [], m2
            assert len(m2['held']) == 1 and m2['held'][0]['path'] == n_2col_hold['path'], m2
            assert m2['held'][0]['migration'] == 'Match observation line dates to the dates of the original turns (v6.2)', m2
            assert dp.read_bytes() == dp_before
            # Clearing the in-flight distillation unblocks date migration cleanly.
            ds.job_path(VAULT, 'inflight-r2-date-only').unlink()
            m3, c3 = doctor.migrate(VAULT)
            assert c3 == 0 and m3['ok'] and 'held' not in m3, m3
            assert f'- 2026-10-20 · `{ca}` — 2col date held by inflight' in contract.parse(dp).body
            # PR #526 Round 3 regression: when no local distillation jobs exist, migration_holds()
            # must short-circuit via next(iter_jobs(...), None) and never re-run predecessor plans!
            with (mock.patch.object(em, 'plan', side_effect=AssertionError('plan called')),
                  mock.patch.object(em, 'heading_plan', side_effect=AssertionError('heading_plan called')),
                  mock.patch.object(em, 'date_plan', side_effect=AssertionError('date_plan called')),
                  mock.patch.object(em, 'dedup_plan', side_effect=AssertionError('dedup_plan called'))):
                assert em.migration_holds(VAULT) == []
        """)
