"""성장 실행의 수트의 한 갈래: 작업자의 결과 묶음 — 읽기, 받기, 거절.

`tests/test_growth.py`의 `GrowthTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
from growth_cases.support import on_every_system


class PacketCases:
    @on_every_system
    def test_cli_checkpoint_survives_later_worker_failure_without_closing_other_jobs(self):
        self.check_case("""
            node('A', 'W1')
            node('B', 'W2')
            change = "from pathlib import Path; import subprocess; q['osk_reviews']['domain']=q['osk_reviews']['domain'][:1]; q['osk_reviews']['scope']=[]; checkpoint=VAULT.root/'checkpoint.json'; checkpoint.write_text(json.dumps(q),encoding='utf-8'); done=subprocess.run([sys.executable,'-B','-m','osk.cli','growth','checkpoint','--file',str(checkpoint)],capture_output=True,text=True); assert done.returncode==0 and json.loads(done.stdout)['ok'],done; sys.exit(7)"
            result = growth.run(VAULT, [sys.executable, '-B', '-c', packet_worker(change)], limit=3)
            assert not result['ok'] and result['returncode'] == 7, result
            # M2: the runner applied nothing from this failed worker; the recorded review came
            # through the manual checkpoint, and the run record keeps the two apart.
            assert result['final_reviews']['state'] == 'not_applied', result['final_reviews']
            assert list(result['domain_outcomes'].values()).count('no_value') == 1, result
            assert 'pending' in result['domain_outcomes'].values(), result
            rows = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'review']
            assert len(rows) == 1
            packet = json.loads((VAULT.root/'checkpoint.json').read_text(encoding='utf-8'))
            assert growth_reviews.checkpoint(VAULT, packet)['ok']  # Retry is idempotent.
            assert len([r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']) == 1
            packet['osk_reviews']['domain'][0]['key'] = 'unselected'
            refused = growth_reviews.checkpoint(VAULT, packet)   # only that entry is set aside, with its reason
            assert not refused['ok'] and any('unselected domain review' in e for e in refused['errors']), refused
            assert len([r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']) == 1
            # The manual path applies decisions only to a plan the runner recorded.
            packet['osk_reviews']['manifest'] = 'not-a-recorded-plan'
            try:
                growth_reviews.checkpoint(VAULT, packet)
                raise AssertionError('a checkpoint applied decisions without a recorded plan')
            except ValueError as e:
                assert 'recorded growth manifest' in str(e), e
            assert len([r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']) == 1
        """)

    @on_every_system
    def test_scope_checkpoint_survives_worker_failure_and_resumes_only_pending_work(self):
        self.check_case("""
            from osk import integration, conversation_capture, conversation_cite, conversation_review, conversation_state
            node('A')
            long_hub()
            for sid in ('first', 'second'):
                path = VAULT.root / (sid + '.jsonl')
                rows = [
                    {'type':'user','sessionId':sid,'uuid':sid+'-u','message':{'role':'user','content':'fixture question'}},
                    {'type':'assistant','sessionId':sid,'uuid':sid+'-a','message':{
                        'role':'assistant','id':sid+'-m','content':[{'type':'text','text':'fixture answer'}],
                        'stop_reason':'end_turn'}}]
                path.write_text(''.join(json.dumps(row)+'\\n' for row in rows), encoding='utf-8')
                assert conversation_capture.capture(VAULT, 'claude',sid,str(path),'checkpoint-fixture',space='00_Scope/W1')['ok']
                legacy(sid, path)
            change = "q['osk_reviews']['domain']=[]; q['osk_reviews']['scope']=q['osk_reviews']['scope'][:1]; (VAULT.root/'saved-checkpoint.json').write_text(json.dumps(q),encoding='utf-8'); assert growth_reviews.checkpoint(VAULT, q)['ok']; sys.exit(7)"
            result = growth.run(VAULT, [sys.executable,'-B','-c',packet_worker(change)],limit=3)
            assert not result['ok'] and result['returncode'] == 7, result
            first_plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]
            assert [j['conversation_id'] for j in first_plan['scope_jobs']] == ['first']
            assert conversation_capture.status(VAULT, 'claude','first')['reviewed_rounds'] == 1
            packet = json.loads((VAULT.root/'saved-checkpoint.json').read_text(encoding='utf-8'))
            assert growth_reviews.checkpoint(VAULT, packet)['ok']
            before = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'claude','first'),'claude','first')
            assert len(before['reviews']) == 1
            retry = growth.run(VAULT, [sys.executable,'-B','-c','import sys; sys.stdin.read()'],limit=3)
            assert not retry['ok']
            next_plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]
            assert [j['conversation_id'] for j in next_plan['scope_jobs']] == ['second'], next_plan
            prompt = VAULT.root / '.osk/growth/runs' / next_plan['rid'] / 'prompt.txt'
            visible = json.loads(prompt.read_text(encoding='utf-8').splitlines()[-1])['scope_jobs'][0]
            assert 'pending_refs' not in next_plan['scope_jobs'][0]
            assert visible['raw_review'] == {'state':'verified','rounds':1,'error':None}
            assert visible['capture_recovery']['state'] == 'ready'
            after = conversation_state.load_state(VAULT, conversation_state.state_path(VAULT, 'claude','first'),'claude','first')
            assert after == before
            assert conversation_capture.status(VAULT, 'claude','second')['reviewed_rounds'] == 0
        """)

    def test_final_packet_reads_a_trailing_block_or_closing_fence_not_prose(self):
        self.check_case("""
            # #306 D1: four of seven rejected packets were valid JSON after one line of explanation.
            # #420: three Claude packets came in a code fence that closed the message.
            packet = {'osk_reviews': {'manifest': 'm', 'domain': [], 'scope': []}}
            body = json.dumps(packet, indent=2)
            out = VAULT.root / 'stdout.txt'
            def final(text):
                out.write_text(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False,
                                           'result': text}) + chr(10), encoding='utf-8')
                return growth_reviews._final_packet(out)
            nl, fence = chr(10), '`' * 3
            assert final(body) == packet
            assert final('Reviewed both jobs.' + nl + body) == packet
            assert final('Reviewed both jobs.' + nl + nl + body + nl) == packet
            assert final(fence + 'json' + nl + body + nl + fence) == packet                  # the whole message
            assert final('Deferred both.' + nl + nl + fence + 'json' + nl + body + nl + fence + nl) == packet
            assert final('~~~' + nl + json.dumps(packet) + nl + '~~~') == packet
            assert final((fence + 'json' + nl + body + nl + fence).replace(nl, chr(13) + nl)) == packet   # CRLF
            assert final(fence + 'JSON' + nl + body + nl + fence + '`') == packet          # a longer closing fence
            for text in ('Here: ' + body,                                   # not at a line start
                         # a four-backtick fence holds a three-backtick line; counting fence lines was fooled
                         '`' * 4 + nl + fence + nl + body,
                         body + nl + 'Done.',                               # prose after it
                         'See' + nl + body + nl + 'and more' + nl,          # in the middle of prose
                         fence + 'json' + nl + body + nl + fence + nl + 'Done.',          # prose after the fence
                         fence + nl + 'x' + nl + fence + nl + fence + 'json' + nl + body + nl + fence,  # two fences
                         fence + 'python' + nl + body + nl + fence,         # not a JSON fence
                         fence + 'json' + nl + body + nl + 'and more' + nl + fence,       # more than the packet
                         'Example:' + nl + fence + 'json' + nl + body):     # in a fence left open
                try:
                    final(text)
                except ValueError as exc:
                    assert 'no readable osk_reviews packet' in str(exc), exc
                    continue
                raise AssertionError(text)
        """)

    def test_stale_manifest_and_unrecorded_key_are_rejected(self):
        self.check_case("""
            node('A')
            candidate = growth_plan.plan(VAULT)['candidates'][0]
            try:
                growth_reviews.review(VAULT, candidate['key'], 'no_value', reason='Not registered', manifest='unknown')
                raise AssertionError('unrecorded review accepted')
            except ValueError:
                pass
            manifest = register()
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='Changed after selection')
            # A decision on the selected sources is the reviewer's report and is kept, but it does
            # not complete a comparison whose sources changed; those form a new comparison.
            for outcome in ('no_value','deferred'):
                growth_reviews.review(VAULT, candidate['key'], outcome, reason='Stale', manifest=manifest['rid'])
            assert not growth_plan.completed(VAULT, candidate['key'], growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
            assert candidate['key'] not in {c['key'] for c in growth_plan.plan(VAULT)['candidates']}
        """)

    @on_every_system
    def test_process_exit_alone_is_not_receipt(self):
        self.check_case("""
            node('A')
            for code in (0, 7):
                result = growth.run(VAULT, [sys.executable, '-c', 'import sys; sys.stdin.read(); sys.exit(' + str(code) + ')'])
                assert not result['ok'], result
                assert result['returncode'] == code
                assert set(result['outcomes'].values()) == {'pending'}
                assert growth_plan.plan(VAULT)['candidates']
            assert not [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r.get('kind') == 'review']
        """)

    def test_worker_receipt_and_deferred_next_run(self):
        self.check_case("""
            node('A')
            worker = "import sys; from osk import core,growth, growth_ledger, growth_plan, growth_reviews, worker_process; from osk.vault import Vault; VAULT = Vault.open(); assert sys.stdin.read(); plans=[r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r.get('kind')=='plan']; [growth_reviews.review(VAULT, c['key'], 'deferred', reason='Need more evidence',manifest=plans[-1]['rid']) for c in plans[-1]['candidates']]"
            result = growth.run(VAULT, [sys.executable, '-c', worker])
            assert not result['ok'], result
            assert growth_plan.plan(VAULT)['candidates']
            worker = worker.replace("'deferred'", "'no_value'")
            worker += "; from osk import organization; [organization.review(VAULT, j['key'],j['scope'],'complete','The fixture group remains coherent.',after=organization.snapshot(VAULT, j['scope'])['snapshot'],checked=[{'unit':u['unit'],'reason':'Known fixture claim'} for u in j['review_units']]) for j in plans[-1]['organization_jobs']]"
            result = growth.run(VAULT, [sys.executable, '-c', worker])
            assert result['ok'], result
            assert set(result['outcomes'].values()) == {'no_value'}
            assert growth.run(VAULT, ['unused-command'])['state'] == 'skipped'
        """)

    def test_preserved_requires_current_distillation_evidence(self):
        self.check_case("""
            node('A')
            manifest = register()
            candidate = manifest['candidates'][0]
            try:
                growth_reviews.review(VAULT, candidate['key'], 'preserved', target='Invented', reason='A process said success',manifest=manifest['rid'])
                raise AssertionError('unverified preservation accepted')
            except ValueError:
                pass
            assert growth_plan.plan(VAULT)['candidates']
        """)

    def test_useful_subset_does_not_create_false_evidence(self):
        self.check_case("""
            from osk import distillation, contract
            for name in ('A','B','Noise','Other'):
                node(name)
            request = dict(title='Principles',summary='General knowledge',body='Reusable principles.',drafter='gpt-6-astra',space='00_Domain/Principles')
            try:
                write.create_node(VAULT, **request)  # the user-only confirmation gate remains intact
            except write.WriteError:
                pass
            assert write.create_node(VAULT, **request)['ok']
            manifest = register(growth_plan.plan(VAULT, 1))
            candidate = manifest['candidates'][0]
            selected = [s for s in candidate['sources'] if s['name'] in {'A','B'}]
            result = distillation.create_node(VAULT, 
                {'key':candidate['key'],'sources':[{'ref':s['id'],'hash':s['hash']} for s in selected],'hub':'Principles'},
                title='Shared rule',summary='Rule from A and B',body='A and B support this rule, with limited scope.',
                drafter='gpt-6-astra',space='00_Domain/Principles')
            assert result['ok'], result
            receipt = growth_reviews.review(VAULT, candidate['key'],'preserved',target='Shared rule',
                reason='A and B support the rule; Noise and Other are unrelated and omitted.',manifest=manifest['rid'])
            actual = contract.parse(VAULT.root / '00_Domain/Principles/Shared rule.md').edges('derived-from')
            assert set(actual) == {s['name'] for s in selected}, actual
            assert len(receipt['omitted_sources']) == 2
            assert candidate['key'] not in {c['key'] for c in growth_plan.plan(VAULT, 20)['candidates']}
            distillation._job_path(VAULT, candidate['key']).unlink()
            assert candidate['key'] not in {c['key'] for c in growth_plan.plan(VAULT, 20)['candidates']}, 'shared receipt depended on local journal'
            write.update_node(VAULT, 'Shared rule',old_text='A and B support this rule, with limited scope.',new_text='Changed after completion.')
            assert candidate['key'] in {c['key'] for c in growth_plan.plan(VAULT, 20)['candidates']}
        """)

    def test_previous_saved_output_is_available_without_duplicate_node(self):
        self.check_case("""
            from osk import distillation
            node('A')
            node('B')
            request = dict(title='Principles',summary='General knowledge',body='Reusable principles.',drafter='gpt-6-astra',space='00_Domain/Principles')
            try:
                write.create_node(VAULT, **request)
            except write.WriteError:
                pass
            assert write.create_node(VAULT, **request)['ok']
            growth.run(VAULT, [sys.executable,'-c','import sys; sys.stdin.read()'],limit=1)
            first = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
            candidate = first['candidates'][0]
            result = distillation.create_node(VAULT, 
                {'key':candidate['distill_key'],'sources':[{'ref':s['id'],'hash':s['hash']} for s in candidate['sources']],'hub':'Principles'},
                title='Retained rule',summary='Previously written rule',body='A and B support this bounded rule.',
                drafter='gpt-6-astra',space='00_Domain/Principles')
            assert result['ok'], result
            next_candidate = growth_plan.plan(VAULT, 1)['candidates'][0]
            assert next_candidate['previous_distillations'][0]['key'] == candidate['distill_key']
            worker = "import sys; from osk import core,growth,organization, growth_ledger, growth_plan, growth_reviews, worker_process; from osk.vault import Vault; VAULT = Vault.open(); sys.stdin.read(); p=[r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]; [growth_reviews.review(VAULT, c['key'],'preserved',target='Retained rule',reason='Existing saved result still covers A and B.',manifest=p['rid']) for c in p['candidates']]; [organization.review(VAULT, j['key'],j['scope'],'complete','Sources and local hub read; one coherent group.',after=organization.snapshot(VAULT, j['scope'])['snapshot'],checked=[{'unit':u['unit'],'reason':'Known fixture claim'} for u in j['review_units']]) for j in p['organization_jobs']]"
            outcome = growth.run(VAULT, [sys.executable,'-c',worker],limit=2)
            assert outcome['ok'], outcome
            assert len([1 for p,k in graph.Index(VAULT).nodes.values() if k[0]=='domain' and not placement.is_hub(p)]) == 1
        """)

    def test_organization_packet_without_snapshot_refuses_a_unit_changed_after_reading(self):
        self.check_case("""
            node('A')
            long_hub()
            assert 'Use osk MCP tools only' in growth.prompt(VAULT, growth_plan.plan(VAULT, 3))
            assert 'growth checkpoint --file' not in growth.prompt(VAULT, growth_plan.plan(VAULT, 3))
            # The worker has no CLI snapshot. A unit it read that changes before the
            # runner applies the packet no longer matches its content key. 구간은 긴 허브의 것이다.
            change = ("from osk import write; assert write.update_node(VAULT, 'W1',old_text='Section 1 marker.',"
                      "new_text='Section 1 corrected.')['ok']")
            stale = growth.run(VAULT, [sys.executable,'-c',packet_worker(change)],limit=3)
            assert any('changed review unit' in e for e in stale['final_reviews']['errors']), stale
            assert {s['status'] for s in stale['organization_outcomes'].values()} != {'complete'}, stale
            fresh = growth.run(VAULT, [sys.executable,'-c',packet_worker()],limit=3)
            assert fresh['ok'], fresh
            assert {s['status'] for s in fresh['organization_outcomes'].values()} == {'complete'}, fresh
        """)

    def test_organization_packet_is_held_to_the_snapshot_in_its_plan(self):
        self.check_case("""
            node('A')
            node('B')
            long_hub()
            # Another session swaps A's evidence after the plan. Unit keys cover bodies only,
            # so the planned snapshot is what tells the reviewed state from the current one.
            change = "from osk import write, cluster_gate, node_checks, node_moves, nodefile; assert write.update_node(VAULT, 'A',add_edges={'derived-from':'B'})['ok']"
            stale = growth.run(VAULT, [sys.executable,'-c',packet_worker(change)],limit=3)
            assert any('changed after inspection' in e for e in stale['final_reviews']['errors']), stale
            assert {s['status'] for s in stale['organization_outcomes'].values()} != {'complete'}, stale
            fresh = growth.run(VAULT, [sys.executable,'-c',packet_worker()],limit=3)
            assert fresh['ok'], fresh
            assert {s['status'] for s in fresh['organization_outcomes'].values()} == {'complete'}, fresh
        """)

    def test_organization_packet_keeps_units_read_before_its_own_edit(self):
        self.check_case("""
            node('A')
            node('B')
            long_hub()
            # The worker reads the hub's first range, corrects its second and checkpoints as deferred.
            # Its own write moves the scope past the planned snapshot; the unchanged range is still its
            # progress and the corrected one goes to another reviewer (#136 M4: the packet was refused
            # and nothing was kept).
            change = ("from osk import write; assert write.update_node(VAULT, 'W1',old_text='Section 1 marker.',"
                      "new_text='Section 1 corrected.')['ok']")
            worker = packet_worker(change, org='deferred', read="u['view'].startswith('0:')")
            result = growth.run(VAULT, [sys.executable,'-c',worker], limit=3)
            errors = result['final_reviews']['errors']
            assert not [e for e in errors if e.startswith('Organization')], errors
            assert {s['status'] for s in result['organization_outcomes'].values()} != {'complete'}, result
            from osk import organization
            nxt = organization.plan(VAULT, 'W1')
            assert not nxt.get('review_units'), nxt
            assert nxt.get('handoff') or nxt.get('coverage', {}).get('handoff'), nxt
        """)
        self.check_case("""
            node('A')
            node('B')
            long_hub()
            # The worker also lists the range it then corrected. That judgment was of the old body,
            # so only the other range is kept; the corrected one is named back and handed on.
            change = ("from osk import write; assert write.update_node(VAULT, 'W1',old_text='Section 1 marker.',"
                      "new_text='Section 1 corrected.')['ok']")
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker(change, org='deferred')], limit=3)
            errors = result['final_reviews']['errors']
            assert not [e for e in errors if e.startswith('Organization')], errors
            assert any('changed after reading' in n for n in result['final_reviews']['notes']), result
            # Two ranges before and two after, yet both assigned ones were handled and reported (#571).
            assert result['state'] == 'complete' and not result['progress']['none'], result
            from osk import organization
            nxt = organization.plan(VAULT, 'W1')
            assert not nxt.get('review_units'), nxt
        """)

    def test_a_corrected_range_without_its_review_result_is_no_progress(self):
        self.check_case("""
            long_hub()
            from osk import organization
            def correct(old, new, reported):
                change = ("from osk import write; assert write.update_node(VAULT, 'W1',old_text='" + old +
                          "',new_text='" + new + "')['ok']")
                worker = packet_worker(change, org='deferred', read="u['view'].startswith('0:')")
                if not reported:
                    worker = worker.replace('print(json.dumps(q))', "q['osk_reviews']['organization']=[]; print(json.dumps(q))")
                result = growth.run(VAULT, [sys.executable,'-c',worker], limit=3)
                (job,) = result['organization_outcomes'].values()
                return result['state'], job['key'], bool(result['progress']['none']), job['settled_units']
            # Nothing reported: the range was not handed to another reviewer, so it is still this job's work.
            state, key, idle, settled = correct('Section 1 marker.', 'Section 1 once.', False)
            assert (state, idle, settled) == ('incomplete', True, 0), (state, idle, settled)
            assert not organization.pending(VAULT, ['W1'])[0]['coverage'].get('handoff')
            state, again, idle, settled = correct('Section 1 once.', 'Section 1 twice.', True)
            assert (state, again, idle, settled) == ('complete', key, False, 2), (state, again, idle, settled)
            # The unfinished job keeps its key: the report above does not vouch for a later run.
            saved = organization.load_state(VAULT)
            saved['handoff'] = {}
            organization.save_state(VAULT, saved)
            state, again, idle, settled = correct('Section 1 twice.', 'Section 1 again.', False)
            assert (state, again, idle, settled) == ('incomplete', key, True, 0), (state, again, idle, settled)
        """)

    def test_final_packet_applies_only_observed_domain_preservation(self):
        self.check_case("""
            node('A')
            node('B')
            request = dict(title='Principles',summary='General knowledge',body='Reusable principles.',drafter='gpt-6-astra',space='00_Domain/Principles')
            try:
                write.create_node(VAULT, **request)
            except write.WriteError:
                pass
            assert write.create_node(VAULT, **request)['ok']
            change = "c=p['candidates'][0]; result=distillation.create_node(VAULT, {'key':c['distill_key'],'sources':[{'ref':s['id'],'hash':s['hash']} for s in c['sources']],'hub':'Principles'},title='Observed rule',summary='Rule from A and B',body='A and B support this bounded rule.',drafter='gpt-6-astra',space='00_Domain/Principles'); assert result['ok'],result; q['osk_reviews']['domain'][0].update(outcome='preserved',target='Observed rule',reason='A and B support this bounded rule.')"
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker(change)],limit=2)
            assert result['ok'], result
            assert set(result['domain_outcomes'].values()) == {'preserved'}, result
            assert result['final_reviews']['state'] == 'applied', result
            # 새 Domain 지식도 짧고 허브에 걸렸으면 정리 검토의 신호가 없다.
            assert not growth_plan.plan(VAULT)['organization_jobs']
            assert growth.run(VAULT, ['unused-command'])['state'] == 'skipped'
        """)

    def test_final_provider_messages_accept_codex_and_claude(self):
        self.check_case("""
            for wrapper in ('codex','codex_reconnected','claude','claude_trailing','claude_two_turns'):
                node(wrapper)
                result = growth.run(VAULT, [sys.executable,'-c',packet_worker(wrapper=wrapper)],limit=1)
                assert result['ok'], result
                assert result['final_reviews']['state'] == 'applied', result
        """)

    @on_every_system
    def test_tool_output_unfinished_and_failed_provider_packets_are_ignored(self):
        self.check_case("""
            node('A')
            for wrapper in ('codex_tool','codex_no_complete','codex_turn_failed','codex_late_error','claude_tool','claude_error','claude_continued'):
                result = growth.run(VAULT, [sys.executable,'-c',packet_worker(wrapper=wrapper)])
                assert not result['ok'], (wrapper,result)
                assert result['final_reviews']['state'] == 'rejected', (wrapper,result)
                assert set(result['domain_outcomes'].values()) == {'pending'}, result
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker(code=7)])
            assert not result['ok'] and result['final_reviews']['state'] == 'not_applied', result
            assert not [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']
        """)

    def test_a_wrong_packet_is_refused_whole_and_a_wrong_entry_only_itself(self):
        self.check_case("""
            node('A')
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker("q['osk_reviews']['manifest']='old-manifest'")])
            assert not result['ok'] and result['final_reviews']['state'] == 'rejected', result
            assert not [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']
        """)
        for change, kept in (
                ("q['osk_reviews']['domain'][0]['key']='unselected'", False),
                ("q['osk_reviews']['domain'].append(q['osk_reviews']['domain'][0])", False),
                ("q['osk_reviews']['domain'][0]['command']='must never execute'", False),
                ("q['osk_reviews']['scope']=[{'key':'scope-review-unknown',"
                 "'outcome':'no_value','reason':'Spoof'}]", True)):
            # The packet is right and one entry is not: only that entry is set aside with its
            # reason, and the other decisions in the packet still apply (헌법 1조 3항).
            self.check_case(f"""
                node('A')
                long_hub()
                result = growth.run(VAULT, [sys.executable,'-c',packet_worker({change!r})])
                assert not result['ok'] and result['final_reviews']['state'] == 'incomplete', result
                assert result['final_reviews']['errors'], result
                assert {{s['status'] for s in result['organization_outcomes'].values()}} == {{'complete'}}, result
                reviews = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']
                assert bool(reviews) == {kept}, reviews
            """)
        # A decision with a needless part (a target on no_value) keeps its meaning; the part is
        # dropped and named in the notes.
        self.check_case("""
            node('A')
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker("q['osk_reviews']['domain'][0]['target']='Whatever'")])
            assert result['ok'], result
            assert any('target was dropped' in n for n in result['final_reviews']['notes']), result
            assert [r['outcome'] for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review'] == ['no_value']
        """)

    def test_a_report_from_an_older_selection_does_not_undo_a_newer_one(self):
        self.check_case("""
            node('A')
            old, new = register(), register()        # two selections of the same comparison
            key = old['candidates'][0]['key']
            assert key == new['candidates'][0]['key']
            growth_reviews.review(VAULT, key, 'no_value', reason='Decided on the later selection.', manifest=new['rid'])
            assert growth_plan.completed(VAULT, key, growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
            # The earlier selection's worker reports late. Its report is kept, but it does not
            # undo the later selection's decision (the growth ledger is causal, so a late append
            # would otherwise become the latest).
            growth_reviews.review(VAULT, key, 'deferred', reason='Late report from the earlier selection.', manifest=old['rid'])
            assert growth_plan.completed(VAULT, key, growth_ledger.ledger_records(VAULT), graph.Index(VAULT)), 'an older report reopened it'
            assert len([r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']) == 2
            # The same selection can still reopen its own decision on purpose.
            growth_reviews.review(VAULT, key, 'deferred', reason='Reopened within the later selection.', manifest=new['rid'])
            assert not growth_plan.completed(VAULT, key, growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
        """)

    def test_selections_made_apart_stay_undecided_until_a_later_one(self):
        self.check_case("""
            node('A')
            # Two devices select the same comparison before syncing. Neither selection follows
            # the other, so their different reports leave it undecided (Mechanism §3 1) instead
            # of letting the larger RID win. A selection made after the merge decides it.
            base = growth_ledger.ledger_path(VAULT).read_bytes() if growth_ledger.ledger_path(VAULT).exists() else b''
            x = register()
            key = x['candidates'][0]['key']
            growth_reviews.review(VAULT, key, 'deferred', reason='Device X could not decide.', manifest=x['rid'])
            branch = growth_ledger.ledger_path(VAULT).read_bytes()[len(base):]
            growth_ledger.ledger_path(VAULT).write_bytes(base)
            y = register()
            assert y['candidates'][0]['key'] == key and core.rid_key(x['rid']) < core.rid_key(y['rid'])
            growth_reviews.review(VAULT, key, 'no_value', reason='Device Y found nothing to keep.', manifest=y['rid'])
            growth_ledger.ledger_path(VAULT).write_bytes(growth_ledger.ledger_path(VAULT).read_bytes() + branch)    # the sync merge
            rows = growth_ledger.ledger_records(VAULT)
            assert growth_ledger.latest_report(rows, key, 'key') is None
            assert not growth_plan.completed(VAULT, key, rows, graph.Index(VAULT)), 'the larger RID decided a fork'
            z = register()
            growth_reviews.review(VAULT, key, 'no_value', reason='Decided after the merge.', manifest=z['rid'])
            assert growth_plan.completed(VAULT, key, growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
        """)

    def test_a_runner_stopped_while_applying_keeps_what_it_applied(self):
        self.check_case("""
            from unittest.mock import patch
            node('A')
            node('B', 'W2')
            # M2: the runner dies between two decisions of one final packet. The decision it
            # applied stays complete, nothing records the run as done, and the next plan presents
            # only the selection whose decision was not applied.
            class Crash(BaseException):
                pass
            real, calls = growth_reviews.review, []
            def review(*a, **kw):
                calls.append(kw.get('key', a[0] if a else None))
                if len(calls) == 2:
                    raise Crash()
                return real(*a, **kw)
            with patch.object(growth_reviews, 'review', side_effect=review):
                try:
                    growth.run(VAULT, [sys.executable,'-c',packet_worker()], limit=3)
                    raise AssertionError('the run went on after the runner died')
                except Crash:
                    pass
            rows = core.ledger_read(growth_ledger.ledger_path(VAULT))
            reviews = [r for r in rows if r['kind']=='review']
            assert [r['key'] for r in reviews] == calls[:1], (reviews, calls)
            assert not [r for r in rows if r['kind']=='run']
            assert growth_plan.completed(VAULT, calls[0], growth_ledger.ledger_records(VAULT), graph.Index(VAULT))
            keys = [c['key'] for c in growth_plan.plan(VAULT, 3)['candidates']]
            assert calls[0] not in keys and calls[1] in keys, (keys, calls)
        """)

    def test_a_runner_stopped_after_applying_does_not_present_its_decisions_again(self):
        self.check_case("""
            from unittest.mock import patch
            node('A')
            # M2: the decisions are applied, then the runner dies before it records the run and
            # replies. Nothing applied is undone or presented again.
            class Crash(BaseException):
                pass
            real = core.ledger_append
            def append(path, record, *a, **kw):
                if record.get('kind') == 'run':
                    raise Crash()
                return real(path, record, *a, **kw)
            with patch.object(core, 'ledger_append', side_effect=append):
                try:
                    growth.run(VAULT, [sys.executable,'-c',packet_worker()], limit=3)
                    raise AssertionError('the run went on after the runner died')
                except Crash:
                    pass
            rows = core.ledger_read(growth_ledger.ledger_path(VAULT))
            assert [r for r in rows if r['kind']=='review'] and not [r for r in rows if r['kind']=='run'], rows
            again = growth_plan.plan(VAULT, 3)
            assert not again['candidates'], again['candidates']
            assert not again['organization_jobs'], again['organization_jobs']
        """)

    def test_final_packet_saved_declaration_requires_actual_receipt(self):
        self.check_case("""
            node('A')
            change = "q['osk_reviews']['domain'][0].update(outcome='preserved',target='Missing rule')"
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker(change)])
            assert not result['ok'] and result['final_reviews']['state'] == 'incomplete', result
            assert result['final_reviews']['errors'], result
            assert not [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']
        """)

    def test_final_packet_does_not_duplicate_existing_valid_review(self):
        self.check_case("""
            node('A')
            node('B','W2')
            long_hub()
            change = "growth_reviews.review(VAULT, **q['osk_reviews']['domain'][0],manifest=p['rid'])"
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker(change)],limit=3)
            assert result['ok'], result
            assert 'already_complete' in result['final_reviews']['domain'].values(), result
            assert len([r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='review']) == result['domain_selected'] == 2
        """)

    def test_unified_key_contract_across_all_five_queues_from_reading_plan(self):
        self.check_case("""
            from unittest.mock import patch
            from osk import conversation_capture, conversation_state, evictions, rechecks
            node('A')
            long_hub()
            assert write.create_node(VAULT, 'B', 'B', 'B relies on A. See [[open question]].', 'gpt-6-astra',
                                     space='00_Scope/W1', edges={'derived-from': 'A'})['ok']
            # only a loop goes to the user: A and B cite each other and the change is back at A
            write.update_node(VAULT, 'A', add_edges={'derived-from': 'B'})
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            write.update_node(VAULT, 'B', old_text='B relies', new_text='B now relies', rechecked=['A'])
            ev = evictions.record_evict(VAULT, 'W1', 'session', 'Aged temporary note for unified key test.')
            path = VAULT.root / 'conv-all.jsonl'
            rows = [
                {'type':'user','sessionId':'conv-all','uuid':'u1','message':{'role':'user','content':'fixture question'}},
                {'type':'assistant','sessionId':'conv-all','uuid':'a1','message':{
                    'role':'assistant','id':'m1','content':[{'type':'text','text':'fixture answer'}],
                    'stop_reason':'end_turn'}}]
            path.write_text(''.join(json.dumps(row)+'\\n' for row in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', 'conv-all', str(path), 'all-fixture', space='00_Scope/W1')['ok']
            legacy('conv-all', path)
            # Worker parses the actual _reading_plan JSON from stdin and uses ONLY each job's key across all 5 queues.
            unified_worker = (
                "import json, sys; "
                "text = sys.stdin.read(); "
                "assert 'Identify every review entry across all review queues solely by its selected job key' in text; "
                "assert 'intentional=[{id,relation:Link,ref,reason}]' in text; "
                "assert json.dumps({'id':'<node id>','relation':'Link','ref':'<ref>','reason':'<why kept>'}, separators=(',', ':')) in text; "
                "assert 'organization review의 JSON stdin' not in text; "
                "assert '실행 명령 접두부:' not in text; "
                "plan = json.loads(text.rsplit('Finish once every selected candidate has a disposition.' + chr(10), 1)[1]); "
                "assert all(plan[q] for q in ('candidates', 'scope_jobs', 'organization_jobs', 'eviction_jobs', 'recheck_jobs')), plan; "
                "kept = lambda j: [{'id': r['id'], 'relation': 'Link', 'ref': r['ref'], 'reason': 'Open exploratory question.'} "
                "                  for r in j.get('references', []) if r.get('relation') == 'Link']; "
                "assert all(kept(j) for j in plan['organization_jobs']), plan['organization_jobs']; "
                "pkt = {'osk_reviews': {"
                "'manifest': plan['manifest'], "
                "'domain': [{'key': c['key'], 'outcome': 'no_value', 'reason': 'No reusable Domain synthesis.'} for c in plan['candidates']], "
                "'scope': [{'key': j['key'], 'outcome': 'no_value', 'reason': 'One-off fixture dialogue.'} for j in plan['scope_jobs']], "
                "'organization': [{'key': j['key'], 'outcome': 'complete', 'reason': 'Coherent fixture group.', "
                "'intentional': kept(j), "
                "'checked': [{'unit': u['unit'], 'reason': 'Checked fixture range.'} for u in j['review_units']]} for j in plan['organization_jobs']], "
                "'eviction': [{'key': j['key'], 'outcome': 'discarded', 'reason': 'Temporary note already obsolete.'} for j in plan['eviction_jobs']], "
                "'recheck': [{'key': j['key'], 'outcome': 'escalated', 'reason': 'Needs user decision.', 'proposal': 'Keep A.'} for j in plan['recheck_jobs']]}}; "
                "print(json.dumps(pkt))"
            )
            with patch.object(evictions, 'age_days', return_value=17):
                result = growth.run(VAULT, [sys.executable, '-B', '-c', unified_worker], limit=10)
            assert result['ok'], result
            final = result['final_reviews']
            assert final['state'] == 'applied' and not final['errors'] and not final['notes'], final
            plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
            assert set(final['domain']) == {c['key'] for c in plan['candidates']}, final
            assert set(final['scope']) == {j['key'] for j in plan['scope_jobs']}, final
            assert set(final['organization']) == {j['key'] for j in plan['organization_jobs']}, final
            assert set(final['eviction']) == {j['key'] for j in plan['eviction_jobs']}, final
            assert set(final['recheck']) == {j['key'] for j in plan['recheck_jobs']}, final
            assert set(final['scope']) == set(result['scope_outcomes']), (final['scope'], result['scope_outcomes'])
            assert set(final['eviction']) == set(result['eviction_outcomes']), (final['eviction'], result['eviction_outcomes'])
            org_row = organization.load_state(VAULT)['reviews']['W1']
            assert org_row['outcome'] == 'complete' and [i['ref'] for i in org_row['intentional']] == ['open question'], org_row
            # Persisted eviction_review ledger row keeps FORMAT.md §4.9 fields (uses 'of', never adds 'key').
            ev_rows = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'eviction_review']
            assert len(ev_rows) == 1 and ev_rows[0]['of'] == ev['rid'] and 'key' not in ev_rows[0], ev_rows
            assert set(ev_rows[0]) - {'rid', 'parents', 'at'} == {'kind', 'manifest', 'of', 'outcome', 'reason', 'settlement'}, ev_rows[0]
            assert len(conversation_state.load_state(
                VAULT, conversation_state.state_path(VAULT, 'claude', 'conv-all'), 'claude', 'conv-all')['reviews']) == 1
            assert [h['node'] for h in rechecks.report(VAULT, graph.Index(VAULT))['escalated']] == ['A']
        """)

    @on_every_system
    def test_checkpoint_unified_key_cli_and_crash_recovery_idempotency(self):
        self.check_case("""
            import subprocess
            from unittest.mock import patch
            from osk import conversation_capture, conversation_state, evictions
            node('A')
            ev = evictions.record_evict(VAULT, 'W1', 'session', 'Reusable fact settled before crash.')
            path = VAULT.root / 'cp-conv.jsonl'
            rows = [
                {'type':'user','sessionId':'cp-conv','uuid':'u1','message':{'role':'user','content':'fixture question'}},
                {'type':'assistant','sessionId':'cp-conv','uuid':'a1','message':{
                    'role':'assistant','id':'m1','content':[{'type':'text','text':'fixture answer'}],
                    'stop_reason':'end_turn'}}]
            path.write_text(''.join(json.dumps(row)+'\\n' for row in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', 'cp-conv', str(path), 'cp-fixture', space='00_Scope/W1')['ok']
            legacy('cp-conv', path)
            with patch.object(evictions, 'age_days', return_value=17):
                empty = growth.run(VAULT, [sys.executable, '-B', '-c', 'import sys; sys.stdin.read()'],
                                   limit=5, queues={'scope_jobs', 'eviction_jobs'})
                assert not empty['ok']
                plan = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
                s_job = plan['scope_jobs'][0]
                e_job = plan['eviction_jobs'][0]
                # Simulate interruption after evictions.jsonl settlement was written but before growth.jsonl eviction_review.
                settled = evictions.settle(VAULT, e_job['of'], 'node', target='A', reason='Saved before crash.')
                assert len([r for r in evictions.records(VAULT) if r['kind'] == 'settle']) == 1
                assert not [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'eviction_review']
                cp_packet = {'osk_reviews': {
                    'manifest': plan['rid'], 'domain': [],
                    'scope': [{'key': s_job['key'], 'outcome': 'no_value', 'reason': 'No durable claim.'}],
                    'eviction': [{'key': e_job['key'], 'outcome': 'node', 'target': 'A',
                                  'reason': 'Retry after crash reuses settlement.'}]}}
                cp_file = VAULT.root / 'unified-cp.json'
                cp_file.write_text(json.dumps(cp_packet), encoding='utf-8')
                done = subprocess.run([sys.executable, '-B', '-m', 'osk.cli', 'growth', 'checkpoint', '--file', str(cp_file)],
                                      capture_output=True, text=True, encoding='utf-8')
                assert done.returncode == 0, done.stdout + done.stderr
                first = json.loads(done.stdout)
                assert first['ok'] and first['scope'] == {s_job['key']: 'recorded'}, first
                assert first['eviction'] == {e_job['key']: 'recorded'}, first
                # Retry through checkpoint(): both ledgers and conversation state remain idempotent.
                second = growth_reviews.checkpoint(VAULT, cp_packet)
                assert second['ok'] and second['scope'] == {s_job['key']: 'already_complete'}, second
                assert second['eviction'] == {e_job['key']: 'recorded'}, second
                ev_reviews = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'eviction_review']
                assert len(ev_reviews) == 1 and ev_reviews[0]['settlement'] == settled['rid'], ev_reviews
                assert len([r for r in evictions.records(VAULT) if r['kind'] == 'settle']) == 1
                assert len(conversation_state.load_state(
                    VAULT, conversation_state.state_path(VAULT, 'claude', 'cp-conv'), 'claude', 'cp-conv')['reviews']) == 1
        """)

    def test_legacy_fields_duplicates_sparse_plans_and_ghost_notes(self):
        self.check_case("""
            from unittest.mock import patch
            from osk import conversation_capture, evictions
            node('A')
            long_hub()
            ev = evictions.record_evict(VAULT, 'W1', 'session', 'Temporary note.')
            path = VAULT.root / 'strict-conv.jsonl'
            rows = [
                {'type':'user','sessionId':'strict-conv','uuid':'u1','message':{'role':'user','content':'fixture question'}},
                {'type':'assistant','sessionId':'strict-conv','uuid':'a1','message':{
                    'role':'assistant','id':'m1','content':[{'type':'text','text':'fixture answer'}],
                    'stop_reason':'end_turn'}}]
            path.write_text(''.join(json.dumps(row)+'\\n' for row in rows), encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', 'strict-conv', str(path), 'strict-fixture', space='00_Scope/W1')['ok']
            legacy('strict-conv', path)
            with patch.object(evictions, 'age_days', return_value=17):
                # Legacy/echo fields on scope reject only that entry while sibling domain review still applies.
                bad_echo = growth.run(
                    VAULT, [sys.executable, '-B', '-c', packet_worker("q['osk_reviews']['scope'][0]['conversation']='claude/strict-conv'")],
                    limit=3, queues={'candidates', 'scope_jobs'})
                assert not bad_echo['ok'] and bad_echo['final_reviews']['state'] == 'incomplete', bad_echo
                assert any('invalid scope review fields' in e and 'unexpected: conversation' in e
                           for e in bad_echo['final_reviews']['errors']), bad_echo
                assert not bad_echo['final_reviews']['notes'], bad_echo
                assert set(bad_echo['domain_outcomes'].values()) == {'no_value'}, bad_echo
                assert conversation_capture.status(VAULT, 'claude', 'strict-conv')['reviewed_rounds'] == 0
                plan_row = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]
                s_job = plan_row['scope_jobs'][0]
                full_plan = growth_plan.plan(VAULT, 3)
            c_key = full_plan['candidates'][0]['key'] if full_plan['candidates'] else 'cand-1'
            o_job = full_plan['organization_jobs'][0]
            e_job = full_plan['eviction_jobs'][0]
            planned = {'manifest': 'm1', 'candidates': [{'key': c_key}], 'scope_jobs': [dict(s_job)],
                       'organization_jobs': [dict(o_job)], 'eviction_jobs': [dict(e_job)],
                       'recheck_jobs': [{'key': 'rc-1'}]}
            # 1) Legacy identifiers and echoed fields are rejected with missing/unexpected diagnostics and zero ghost notes.
            legacy_cases = [
                ('scope', {'harness': s_job['harness'], 'conversation_id': s_job['conversation_id'],
                           'through': s_job['through'], 'outcome': 'no_value', 'reason': 'r'}, 'missing: key'),
                ('scope', {'key': s_job['key'], 'conversation': 'claude/strict-conv', 'outcome': 'no_value', 'reason': 'r'}, 'unexpected: conversation'),
                ('scope', {'key': s_job['key'], 'through': s_job['through'], 'outcome': 'no_value', 'reason': 'r'}, 'unexpected: through'),
                ('organization', {'key': o_job['key'], 'scope': o_job['scope'], 'outcome': 'deferred', 'reason': 'r'}, 'unexpected: scope'),
                ('eviction', {'of': e_job['of'], 'outcome': 'discarded', 'reason': 'r'}, 'missing: key'),
                ('eviction', {'key': e_job['key'], 'of': e_job['of'], 'outcome': 'discarded', 'reason': 'r'}, 'unexpected: of'),
            ]
            for queue, entry, expected_msg in legacy_cases:
                pkt = {'osk_reviews': {'manifest': 'm1', 'domain': [], 'scope': [], queue: [entry]}}
                out = growth_reviews._validate_packet(pkt, planned)
                assert not out[queue] and not out['notes'] and any(expected_msg in e for e in out['errors']), (queue, entry, out)
            # 2) Duplicate detection runs before content validation (even when one duplicate is malformed) with no ghost notes.
            dup_pkt = {'osk_reviews': {'manifest': 'm1', 'domain': [], 'scope': [
                {'key': s_job['key'], 'outcome': 'no_value', 'reason': 'first', 'targets': [{'key': 'drop-me'}]},
                {'key': s_job['key'], 'outcome': 'invalid', 'reason': 'second', 'extra': 1}],
                'eviction': [
                {'key': e_job['key'], 'outcome': 'discarded', 'reason': 'a', 'target': 'drop-me'},
                {'key': e_job['key'], 'outcome': 'deferred', 'reason': 'b'}]}}
            dup_out = growth_reviews._validate_packet(dup_pkt, planned)
            assert not dup_out['scope'] and not dup_out['eviction'] and not dup_out['notes'], dup_out
            assert len(dup_out['errors']) == 4 and all('more than once' in e for e in dup_out['errors']), dup_out
            # 3) Non-dict, non-string/unhashable/blank keys and unselected deferred recheck with proposal produce no ghost notes.
            bad_entries = [None, 123, {'key': [], 'outcome': 'no_value', 'reason': 'r'},
                           {'key': {}, 'outcome': 'no_value', 'reason': 'r'},
                           {'key': '  ', 'outcome': 'no_value', 'reason': 'r'}]
            bad_out = growth_reviews._validate_packet(
                {'osk_reviews': {'manifest': 'm1', 'domain': bad_entries, 'scope': [],
                                 'recheck': [{'key': 'unselected-rc', 'outcome': 'deferred', 'reason': 'r', 'proposal': 'drop'}]}},
                planned)
            assert not bad_out['domain'] and not bad_out['recheck'] and not bad_out['notes'], bad_out
            assert len(bad_out['errors']) == len(bad_entries) + 1, bad_out
            # 4) Sparse and partially corrupted plans never crash unrelated queues; eviction_jobs without 'key' still resolves.
            corrupt_plan = {'manifest': 'm1', 'candidates': [{'key': c_key}, 'not-a-dict', {}],
                            'scope_jobs': [{'key': s_job['key'], 'harness': 'claude'}],  # missing conversation_id/through
                            'organization_jobs': None,
                            'eviction_jobs': [{'of': e_job['of'], 'scope': 'W1', 'text': 'old'}]}
            sparse_out = growth_reviews._validate_packet(
                {'osk_reviews': {'manifest': 'm1',
                                 'domain': [{'key': c_key, 'outcome': 'no_value', 'reason': 'ok'}],
                                 'scope': [{'key': s_job['key'], 'outcome': 'no_value', 'reason': 'broken job'}],
                                 'eviction': [{'key': 'eviction:' + e_job['of'], 'outcome': 'discarded', 'reason': 'ok'}]}},
                corrupt_plan)
            assert len(sparse_out['domain']) == 1 and len(sparse_out['eviction']) == 1 and not sparse_out['scope'], sparse_out
            assert any('unselected scope review' in e for e in sparse_out['errors']), sparse_out
            # 5) Manifest None == None is rejected, and needs_review handles sparse plans cleanly.
            try:
                growth_reviews._validate_packet({'osk_reviews': {'manifest': None, 'domain': [], 'scope': []}}, {})
                raise AssertionError('None manifest matched missing plan manifest')
            except ValueError as exc:
                assert 'manifest does not match' in str(exc), exc
            assert not growth_reviews.needs_review(VAULT, {'candidates': []}, [], graph.Index(VAULT))
        """)

    def test_duplicate_scope_briefs_leave_only_the_ambiguous_job_unjudged(self):
        self.check_case("""
            from unittest.mock import patch
            from osk import conversation_review
            jobs = [dict(key=k, harness='claude', conversation_id=k, through='snap') for k in ('a', 'b')]
            updated = dict(key='a', status='updated', reason='new rule', targets=[{'text': 'rule'}])
            negative = dict(key='a', status='not_needed', reason='already covered')
            other = dict(key='b', status='not_needed', reason='no immediate change')
            output = VAULT.root / 'briefs.json'
            for entries in ([updated, other, negative], [negative, other, updated], [updated, other, {'key': 'a'}]):
                packet = {'osk_scope_briefs': {'manifest': 'm', 'scope': entries}}
                output.write_text(json.dumps(packet), encoding='utf8')
                with patch.object(conversation_review, 'record_scope_brief') as record:
                    result = growth_reviews.apply_scope_briefs(VAULT, output, {'manifest': 'm'}, jobs)
                assert result['state'] == 'incomplete' and result['scope'] == {'a': 'unjudged', 'b': 'not_needed'}, result
                assert len(result['errors']) == 1 and 'duplicate' in result['errors'][0], result
                assert record.call_count == 2, record.call_args_list
                saved = {call.args[2]: call.args[4:6] for call in record.call_args_list}
                assert saved['a'][0] == 'unjudged' and 'duplicate' in saved['a'][1], saved
                assert saved['b'] == ('not_needed', other['reason']), saved
        """)

    def test_scope_brief_outcome_and_legacy_summary_alias(self):
        self.check_case("""
            from osk import integration
            assert 'preserved|scope_brief|no_value|deferred' in growth._SCOPE_ENTRY, growth._SCOPE_ENTRY
            assert 'scope_brief' in growth._SCOPE_PACKET, growth._SCOPE_PACKET
            assert 'what the next session must know immediately' in integration.SCOPE_BRIEF_GUIDANCE
            assert '[[' not in integration.SCOPE_BRIEF_GUIDANCE
            planned = {'manifest': 'm1', 'candidates': [], 'scope_jobs': [
                {'key': 'scope:1', 'harness': 'claude', 'conversation_id': 'c1', 'through': 't1', 'pending_refs': ['native:claude/c1#u1']},
                {'key': 'scope:2', 'harness': 'claude', 'conversation_id': 'c2', 'through': 't2', 'pending_refs': ['native:claude/c2#u1']},
            ], 'person_jobs': [{'key': 'person:1'}]}
            rendered = growth.prompt(VAULT, {'manifest': 'm1', 'candidates': [], 'scope_jobs': planned['scope_jobs'][:1],
                                             'organization_jobs': [], 'eviction_jobs': [], 'recheck_jobs': [], 'recheck_claim_jobs': []})
            assert integration.SCOPE_BRIEF_GUIDANCE in rendered, rendered
            ok = growth_reviews._validate_packet({'osk_reviews': {'manifest': 'm1', 'domain': [], 'scope': [
                {'key': 'scope:1', 'outcome': 'scope_brief', 'reason': 'brief', 'targets': [{'text': 'saved line'}]},
                {'key': 'scope:2', 'outcome': 'summary', 'reason': 'legacy', 'targets': [{'text': 'legacy line'}]},
            ]}}, planned)
            assert not ok['errors'] and [e['outcome'] for e in ok['scope']] == ['scope_brief', 'scope_brief'], ok
            bad = growth_reviews._validate_packet({'osk_reviews': {'manifest': 'm1', 'domain': [], 'scope': [
                {'key': 'scope:1', 'outcome': 'scope_brief', 'reason': 'missing text target', 'targets': [{'key': 'k'}]},
                {'key': 'scope:2', 'outcome': 'scope_brief', 'reason': 'missing targets'},
            ], 'person': [
                {'key': 'person:1', 'outcome': 'scope_brief', 'reason': 'not a person outcome', 'targets': [{'text': 'x'}]},
            ]}}, planned)
            assert not bad['scope'] and not bad.get('person') and len(bad['errors']) == 3, bad
            assert any('saved scope_brief excerpts' in e for e in bad['errors']), bad['errors']
        """)
