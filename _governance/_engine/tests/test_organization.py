"""Boundary regressions for persistent organization; each case owns a subprocess vault."""
import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ENGINE = Path(__file__).resolve().parent.parent
BOOT = """
import json, sys
from pathlib import Path
from osk import core, contract, epoch, graph, write, validate, organization, distillation, cluster_gate, node_checks, node_moves, nodefile, placement, topology
from osk.vault import Vault
VAULT = Vault.open()
epoch._measure = epoch.loaded  # tests/fixed_engine.py
validate.make_mini_vault(VAULT, VAULT.root)
def node(name, body="Reusable evidence", edges=None):
    out = write.create_node(VAULT, name, name, body, "gpt-6-astra", space="00_Scope/W1", edges=edges)
    assert out["ok"], out
    wire("W1", name)
    return out
def wire(hub, name):
    idx=graph.Index(VAULT); p=nodefile.live_locate(VAULT, hub,idx); n=contract.parse(p)
    if name not in n.wikilinks():
        write.update_node(VAULT, hub, body=n.body.rstrip()+chr(10)+"- [["+name+"]]",expect_hash=core.sha256_file(p))
def long(text, parts=4):
    # 정리 검토는 긴 노드(12,000자 초과)의 구간만 본다 — 구간 하나가 한 절이다.
    return text + (chr(10)*2) + (chr(10)*2).join(
        '## Part ' + str(i) + chr(10) + ('bounded evidence ' + str(i) + ' ')*190 for i in range(parts))
def rejected(fn):
    try: fn()
    except (ValueError, write.WriteError): return
    raise AssertionError("invalid completion was accepted")
def finish_review(scope, reason, intentional=None):
    # These tiny synthetic facts are known to the fixture. Exercise the same
    # bounded receipt protocol a reader must use, including multi-batch progress.
    for _ in range(30):
        job = organization.plan(VAULT, scope)
        if job.get('status') == 'complete': return
        checked = [{'unit':u['unit'], 'reason':reason} for u in job['review_units']]
        organization.review(VAULT, job['ticket'],checked=checked,intentional=intentional or [])
    raise AssertionError('fixture review did not finish')
"""


class OrganizationTests(unittest.TestCase):
    def test_assignments_survive_reselection_and_replay(self):
        self.case("""
            node('First',long('first'))
            a = organization.plan(VAULT, 'W1')
            node('Longer',long('more',8))
            before = organization._state_path(VAULT).read_bytes()
            preview = organization.plan(VAULT,'W1',record=False)
            assert organization._state_path(VAULT).read_bytes() == before
            b = organization.plan(VAULT,'W1')
            assert b['review_units'] == preview['review_units'] != a['review_units']
            assert a['key'] == b['key'] and a['ticket'] != b['ticket']
            refresh = organization.plan(VAULT, ticket=a['ticket'],record=False)
            assert [u['unit'] for u in refresh['review_units']] == [u['unit'] for u in a['review_units']]
            receipt = [{'unit':u['unit'], 'reason':'original'} for u in a['review_units']]
            send = lambda **kw: organization.review(VAULT, a['ticket'], **kw)
            send(checked=receipt[:1],memo='X')
            send(checked=[dict(receipt[0],reason='later'),*receipt[1:],receipt[1]],memo='Y')
            send(memo='X')
            state = organization.load_state(VAULT)
            assert set(state['coverage']) == {i['unit'] for i in receipt}
            assert state['coverage'][receipt[0]['unit']]['reason']=='original'
            assert organization.plan(VAULT,'W1')['memos']==['X','Y']
            saved = state['assignments'][a['ticket']]
            assert len(saved['review_units'])==3 and not set(saved)&{'nodes','clusters','snapshot'}
            saved['issued_at'] -= 7*86400
            organization._save(VAULT,state)
            rejected(lambda: send(memo='expired'))
            assert a['ticket'] in organization.load_state(VAULT)['assignments']
            organization.plan(VAULT,'W1')
            assert a['ticket'] not in organization.load_state(VAULT)['assignments']
        """)

    def test_final_memo_crosses_one_real_assignment(self):
        self.case("""
            node('Seed','An open [[Question]]')
            first = organization.plan(VAULT,'W1')
            link = first['references'][0]
            keep = {k:link[k] for k in ('id','relation','ref','resolution')}
            review = lambda **kw: organization.review(VAULT,first['ticket'],**kw)
            incomplete = dict(keep, reason='unknown state')
            del incomplete['resolution']
            assert review(intentional=[incomplete])['skipped']
            assert review(intentional=[dict(keep,reason='future')],memo='Check dates')['status']=='complete'
            assert review(intentional=[])['status']=='complete'
            node('Next',long('dates'))
            preview = organization.plan(VAULT,'W1',record=False)
            assert not preview.get('memos') and not preview.get('ticket')
            a = organization.plan(VAULT,'W1')
            assert a['key']!=first['key'] and a['memos']==['Check dates']
            review(memo='stale')
            b = organization.plan(VAULT,'W1')
            assert b['key']==a['key'] and not b['memos'] and b['review_units']
        """)

    def test_missing_only_is_reported_without_reassignment(self):
        self.case("""
            import time
            from osk import growth_status, usage_health, health_check
            x=node('Vanished',long('Test'))
            organization.plan(VAULT,'W1')
            nodefile.live_locate(VAULT,x['id'],graph.Index(VAULT)).unlink()
            write.update_node(VAULT,'W1',old_text='- [[Vanished]]',new_text='')
            assert not organization.pending(VAULT,['W1'])
            plan=organization.plan(VAULT,'W1')
            assert plan['status']=='resolved' and plan['missing_ids']==[x['id']],plan
            status=growth_status._organization(VAULT,graph.Index(VAULT))
            assert status['missing']['W1']==1,status
            health=usage_health.collect(VAULT,time.time(),{},{},{})
            assert health['alerts']['Missing organization nodes in W1']['count']==1,health
            health_check.record(VAULT,'PASS',{},usage=health)
            assert 'Missing organization nodes in W1' in health_check.session_notice(VAULT)[0]
        """)

    def test_revert_retires_only_the_removed_move(self):
        self.case("""
            from osk import approval_acts, approvals, region_tree
            region='00_Scope/W1'
            keep=node('Survivor',long('Original'))
            approval_acts.protect(VAULT,region,'Fixture checkpoint')
            new=node('Rejected',long('To revert'))
            organization.plan(VAULT,'W1')
            idx=organization._index(VAULT)
            paths=[idx.nodes[x][0] for x in ('Survivor','Rejected')]
            with core.mutation_lock(VAULT):
                key=organization.record_move(VAULT,[(p,VAULT.root/'00_Scope/W2'/p.name,idx.node(p))
                                                    for p in paths],[],idx)
            approval_acts.revert(VAULT,region,approvals.approved_hash(VAULT,region),
                                 region_tree.working_tree_hash(VAULT,region),'Fixture rollback')
            state=organization.load_state(VAULT)
            assert [i['id'] for i in state['moves'][key]['items']]==[keep['id']]
            assert new['id'] not in state['locations'] and keep['id'] in state['locations']
            assert not organization.plan(VAULT,'W1')['missing_ids']
        """)

    def test_binding_replay_cannot_override_user_or_reconnection(self):
        self.case("""
            from osk import routing
            req=dict(title='W2',summary='Second scope',body='Other matters',drafter='fixture',space='00_Scope/W2')
            try: write.create_node(VAULT,**req)
            except write.WriteError: write.create_node(VAULT,**req)
            p='project'
            for scope in ('W1','W2'):
                routing.bind_session(VAULT,p,scope,primary=False)
            def decision(scope,action):
                return dict(project=p,scope=scope,action=action,reason='Verified',
                            bind_rid=routing.bindings(VAULT,p,with_ids=True)['bind_rids'][scope])
            apply=lambda d: organization.apply_binding_decisions(VAULT,[d])
            one=decision('W1','primary')
            two=decision('W2','primary')
            apply(one)
            apply(two)
            assert routing.bindings(VAULT,p)['primary']=='W1'
            routing.set_primary(VAULT,p,'W2')
            apply(one)
            assert routing.bindings(VAULT,p)['primary']=='W2'
            old=decision('W1','unbind')
            apply(old)
            routing.bind_session(VAULT,p,'W1',primary=False)
            apply(old)
            assert 'W1' in routing.bindings(VAULT,p)['scopes']
            assert 'grew' in organization.bindings_audit(VAULT,p)[0]['flags']
            apply(decision('W1','keep'))
            apply(decision('W2','keep'))
            assert not organization.bindings_audit(VAULT,p)
            from unittest.mock import patch
            # Change this very binding after evaluating the batch, immediately before append.
            current=decision('W1','unbind')
            real=routing.unbind_session
            def change(*args,**kwargs):
                routing.set_primary(VAULT,p,'W1')
                return real(*args,**kwargs)
            with patch.object(routing,'unbind_session',change):
                assert apply(current)[0]['skipped']
            assert routing.bindings(VAULT,p)['primary']=='W1'
            p='owner'
            routing.bind_session(VAULT,p,'W1',primary=False)
            old=decision('W1','unbind')
            assert routing.repo_session(VAULT,p,['abcdef01'*5])==p
            assert core.ledger_read(VAULT.routing)[-1]['repo']
            apply(old)
            assert not routing.bindings(VAULT,p)['scopes']
            assert all('bind_rid' not in r for r in core.ledger_read(VAULT.routing))
        """)

    def test_automatic_handoff_and_late_packet(self):
        self.case("""
            from osk import growth,growth_reviews as gr,growth_ledger
            node('Edited',long('original'))
            jobs=organization.pending(VAULT,['W1'])
            job=jobs[0]
            planned={'organization_jobs':jobs,'scope_jobs':[],'candidates':[],'eviction_jobs':[],'recheck_jobs':[]}
            rid=core.ledger_append(growth_ledger.ledger_path(VAULT),dict(kind='plan',**planned))['rid']
            planned['manifest']=rid
            with core.mutation_lock(VAULT):
                organization.record_attempts(VAULT,jobs,rid)
            path=VAULT.root/'00_Scope/W1/Edited.md'
            write.update_node(VAULT,'Edited',body=long('new').replace('bounded','changed'),
                              expect_hash=core.sha256_file(path))
            needs=lambda:gr.needs_review(VAULT,planned,[],organization._index(VAULT))
            assert needs()
            entry={'key':job['key'],'memo':'first'}
            packet={'osk_reviews':{'manifest':rid,'domain':[],'scope':[],'organization':[entry]}}
            # Two fences make this an unreadable final message. The ordinary retry
            # path is still required until every replacement range has been handed off.
            fence=chr(96)*3
            one=fence+'json'+chr(10)+json.dumps(packet)+chr(10)+fence
            out=VAULT.root/'stdout.txt'
            out.write_text(json.dumps(dict(type='result',subtype='success',is_error=False,
                                           result=one+chr(10)+one)),encoding='utf-8')
            from unittest.mock import patch
            import time
            launch=(['claude'],{},VAULT.root,time.monotonic()+180)
            with patch.object(growth,'_final_reviews',wraps=growth._final_reviews) as final:
                result=growth._finish_reviews(VAULT,planned,VAULT.root,launch,0,None,{},None)
                assert final.called and result[0]['unreadable'],result
            assert organization.status(VAULT,job,manifest=rid)['unhanded']
            assert gr.checkpoint(VAULT,packet)['ok']
            assert not needs()
            state=organization.load_state(VAULT)
            assert state['handoff'] and all(a['accepted'] for a in state['assignments'].values())
            assert organization.plan(VAULT,'W1')['status']=='handoff'
            entry['memo']='final'
            packet['osk_reviews']['domain']=[{'key':'unrelated'}]
            def finish(text):
                out.write_text(json.dumps(dict(type='result',subtype='success',is_error=False,result=text)),encoding='utf-8')
                final,retry,*_=growth._finish_reviews(VAULT,planned,VAULT.root,(['claude'],),0,None,{},None)
                assert retry is None and not final['errors'],final
                return final['state']
            assert finish(json.dumps(packet))=='applied'
            assert finish('not a packet')=='not_needed'
            current=organization.load_state(VAULT)
            assert current['plans']['W1']['memos']==['first','final']
            assert current['handoff']==state['handoff']
            status=organization.status(VAULT,job,manifest=rid)
            assert status['progress'] and not status['outstanding']
        """)

    def test_automatic_neutral_when_someone_else_finished(self):
        self.case("""
            from osk import growth, growth_reviews as gr
            node('Shared',long('claim'))
            jobs=organization.pending(VAULT,['W1'])
            job=jobs[0]
            with core.mutation_lock(VAULT):
                organization.record_attempts(VAULT,jobs,'auto')
            manual=organization.plan(VAULT,'W1')
            organization.review(VAULT,manual['ticket'],checked=[
                dict(unit=u['unit'],reason='verified') for u in manual['review_units']])
            plan=dict(organization_jobs=jobs,manifest='auto',scope_jobs=[],candidates=[],eviction_jobs=[],recheck_jobs=[])
            assert not gr.needs_review(VAULT,plan,[],organization._index(VAULT))
            outcome={job['key']:organization.status(VAULT,job,manifest='auto')}
            assert growth._progress(plan,{},{},outcome,{},{},{})==dict(made=[],none=[])
            assert growth._complete(0,None,plan,dict(errors=[]),{},({},outcome,{},{},{},{}))
        """)

    def test_upgrade_reads_legacy_receipts_without_issuing_a_ticket(self):
        self.case("""
            node('Long',long('original'))
            node('Seed','See [[future question]]')
            job=organization.pending(VAULT,['W1'])[0]
            scope,key=job['scope'],job['key']
            u,v,_=[row['unit'] for row in job['review_units']]
            link={k:job['references'][0][k] for k in ('id','ref','relation')}
            review=dict(key=key,outcome='deferred',reason='Check period',intentional=[dict(link,reason='future')])
            old=dict(version=1,plans={key:dict(job,last_attempt='2026-01-01')},reviews={scope:review},
                     coverage={scope:{u:dict(reason='prior',at='2026-01-01')}},
                     handoff={scope:{u:44,v:45}},bindings_seen={'old':2})
            organization._save(VAULT,old)
            path=organization._state_path(VAULT)
            before=path.read_bytes()
            preview=organization.plan(VAULT,scope,record=False)
            assert path.read_bytes()==before and not preview['references']
            assert not organization.load_state(VAULT)['assignments']
            job=organization.plan(VAULT,scope)
            assert job['key']==key and job['memos']==['Check period']
            state=json.loads(path.read_bytes())
            assert state['version']==2 and state['coverage'][u]['reason']=='prior'
            assert state['handoff']=={v:45} and not state['reviewed_bindings']
            assert state['intentional'][0]['resolution']=='dangling'
        """)

    def test_revert_survives_unreadable_organization_file(self):
        self.case("""
            from osk import approval_acts, approvals, region_tree
            region='00_Scope/W1'
            node('Survivor')
            approval_acts.protect(VAULT,region,'Fixture')
            new=node('Rejected',long('Temporary'))
            organization.plan(VAULT,'W1')
            organization._state_path(VAULT).write_text('broken',encoding='utf-8')
            row=approval_acts.revert(VAULT,region,approvals.approved_hash(VAULT,region),
                                     region_tree.working_tree_hash(VAULT,region),'Revert fixture')
            assert row['organization_warning'] and new['id'] not in graph.Index(VAULT).by_id
            assert region_tree.working_tree_hash(VAULT,region)==approvals.approved_hash(VAULT,region)
        """)

    def test_split_links_and_late_checks_follow_node_identity(self):
        self.case("""
            seed=node('Seed', long('See [[future question]]'))
            job=organization.plan(VAULT,'W1')
            write.update_node(VAULT,'Seed',old_text='See [[future question]]',new_text='See detail')
            detail=node('Detail','See [[future question]]')
            ref=organization.snapshot(VAULT,'W1')['references'][0]
            keep={k:ref[k] for k in ('id','relation','ref','resolution')}
            assert keep['id']==detail['id']
            receipt=lambda **kw:organization.review(VAULT,job['ticket'],**kw)
            assert receipt(intentional=[dict(keep,resolution='changed',reason='wrong')])['skipped']
            receipt(intentional=[dict(keep,reason='later')])
            req=dict(title='W2',summary='Second scope',body='A different topic',drafter='fixture',space='00_Scope/W2')
            try: write.create_node(VAULT,**req)
            except write.WriteError: write.create_node(VAULT,**req)
            # A move observed after a sync, with the old scope folder still present.
            for item in (seed,detail):
                path=VAULT.root/item['path']
                path.rename(VAULT.root/'00_Scope/W2'/path.name)
                wire('W2',path.stem)
                write.update_node(VAULT,'W1',old_text='- [['+path.stem+']]',new_text='')
            refreshed=organization.plan(VAULT,ticket=job['ticket'],record=False)
            assert len(refreshed['review_units'])==2 and len(refreshed['skipped'])==1
            assert all(u['path'].startswith('00_Scope/W2/') for u in refreshed['review_units'])
            r=receipt(checked=[dict(unit=u['unit'],reason='verified') for u in job['review_units']],
                      intentional=[dict(keep,reason='outside')])
            assert len(r['checked'])==2 and len(r['skipped'])==2 and not r['missing_ids']
            new=organization.plan(VAULT,'W2')
            assert not new['references'] and new['coverage']['remaining']==2,new
            state=organization.load_state(VAULT)
            assert state['locations'][detail['id']]=='W2' and state['intentional'][0]['reason']=='later'
        """)

    def test_changed_link_does_not_regain_retired_reason(self):
        self.case("""
            node('Origin','One [[future question]]')
            job=organization.plan(VAULT,'W1')
            link=dict(job['references'][0],reason='intentional')
            organization.review(VAULT,job['ticket'],intentional=[link])
            write.update_node(VAULT,'Origin',old_text='[[future question]]',new_text='known fact')
            assert organization.plan(VAULT,'W1')['status']=='complete'
            write.update_node(VAULT,'Origin',old_text='known fact',new_text='[[future question]]')
            assert organization.plan(VAULT,'W1')['status']=='pending'
        """)

    def test_partial_wiring_progress_counts_each_target(self):
        self.case("""
            node('A'); node('B')
            for name in ('A','B'):
                write.update_node(VAULT,'W1',old_text='- [['+name+']]',new_text='')
            job,=organization.pending(VAULT,['W1'])
            with core.mutation_lock(VAULT):
                organization.record_attempts(VAULT,[job],'run')
            wire('W1','A')
            organization.review(VAULT,organization.auto_ticket('run',job['key']))
            result=organization.status(VAULT,job,manifest='run')
            assert result['progress'] and result['outstanding'] and result['status']=='pending',result
        """)

    def test_later_selected_destination_cannot_disappear_before_completion(self):
        self.case("""
            node('A', long('First claim')); original = organization.plan(VAULT, 'W1')
            added = node('Later destination')
            later = organization.plan(VAULT, 'W1')
            assert later['key'] == original['key']
            path = nodefile.live_locate(VAULT, added['id'], graph.Index(VAULT)); path.unlink()
            write.update_node(VAULT, 'W1',old_text='- [[Later destination]]',new_text='')
            missing = organization.plan(VAULT, 'W1')
            assert added['id'] in missing['missing_ids']
            for _ in range(5):
                job = organization.plan(VAULT, 'W1')
                if not job.get('review_units'): break
                organization.review(VAULT, job['ticket'],
                                    checked=[{'unit': u['unit'], 'reason': 'holds'} for u in job['review_units']])
            left = organization.plan(VAULT, 'W1')
            assert left['status']=='resolved' and added['id'] in left['missing_ids'], left
            assert not organization.pending(VAULT,['W1'])
        """)

    def test_only_signals_open_a_scope(self):
        self.case("""
            # 짧은 노드만 있고 배선·참조가 맞으면 작업이 없다.
            node('A'); node('B')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            assert not organization.pending(VAULT, ['W1'])
            # 긴 노드가 있으면 그 구간만 실린다.
            big = node('Big', long('Long claim'))
            job = organization.plan(VAULT, 'W1')
            assert job['review_units'] and {u['id'] for u in job['review_units']} == {big['id']}, job['review_units']
            assert job['coverage']['total'] == 4, job['coverage']
            # 긴 노드의 구간을 다 판정하면 끝난다.
            finish_review('W1', 'Every range of the long node holds')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            # 본문이 비워진 지식 노드는 신호다 — 쓰기 표면이 빈 본문을 받아, 잡는 자리가 여기뿐이다.
            blank = node('Blank')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            emptied = write.update_node(VAULT, 'Blank', body='', expect_hash=blank['new_hash'])
            assert organization.plan(VAULT, 'W1').get('status') != 'complete', 'an emptied body must reopen the scope'
            write.update_node(VAULT, 'Blank', body='Restored evidence', expect_hash=emptied['new_hash'])
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            # 신호와 무관한 쓰기는 다시 열지 않는다.
            write.update_node(VAULT, 'A', old_text='Reusable evidence', new_text='Revised evidence')
            node('C')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            # 배선 문제가 생기면 다시 열린다.
            write.update_node(VAULT, 'W1', old_text=chr(10)*2+'- [[C]]', new_text='')
            assert any('C' in i['missing_links'] for i in organization.plan(VAULT, 'W1')['issues'])
            wire('W1', 'C')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
            # 미해결 참조가 생기면 다시 열린다.
            write.update_node(VAULT, 'B', old_text='Reusable evidence', new_text='See [[no such node]]')
            assert organization.plan(VAULT, 'W1')['references']
        """)

    def test_existing_domain_review_is_separate_and_duplicate_pages_have_unique_ids(self):
        self.case("""
            request = dict(title='Principles',summary='Shared principles',body='General conclusions',
                           drafter='fixture',space='00_Domain/Principles')
            rejected(lambda: write.create_node(VAULT, **request))
            assert write.create_node(VAULT, **request)['ok']  # fixture confirmation only
            result = write.create_node(VAULT, 'Rule','Qualified rule','Identical paragraph. '*1000,
                                       'fixture',space='00_Domain/Principles')
            assert result['ok']; wire('Principles','Rule')
            current = organization.snapshot(VAULT, '00_Domain/Principles')
            ids = [u['unit'] for u in current['units']]
            assert len(ids) == len(set(ids)) and len(ids) > 3
            assert not organization.pending(VAULT, ['W1']), 'empty Scope must not claim Domain work'
            assert organization.pending(VAULT)[0]['scope'] == '00_Domain/Principles'
            finish_review('00_Domain/Principles','Synthetic rule has one explicitly bounded condition')
            assert organization.plan(VAULT, '00_Domain/Principles')['status'] == 'complete'
            rejected(lambda: organization.plan(VAULT, '00_Person/think'))
        """)

    def test_partial_read_cannot_complete_scope_and_append_keeps_prior_coverage(self):
        self.case("""
            body = '\\n\\n'.join('## Claim '+str(i)+'\\n'+('bounded evidence '+str(i)+' ')*170 for i in range(20))
            node('Large', body)
            job = organization.plan(VAULT, 'W1')
            assert job['coverage']['remaining'] > 3
            assert len(job['review_units']) == 3
            assert all(u['chars'] <= 4000 for u in job['review_units'])
            assert sum(u['chars'] for u in job['review_units']) <= 12000
            assert organization.review(VAULT,job['ticket'],outcome='complete')['status']=='pending'
            checked = [{'unit':u['unit'],'reason':'Independent fixture claim '+u['view']} for u in job['review_units']]
            for invalid in ([dict(unit=u['unit']) for u in checked], [dict(u,reason=' ') for u in checked]):
                assert len(organization.review(VAULT,job['ticket'],checked=invalid)['skipped'])==3
            assert not organization.load_state(VAULT)['coverage']
            saved=organization.review(VAULT,job['ticket'],checked=checked)
            assert saved['status']=='pending'
            before=organization.plan(VAULT,'W1')
            assert saved['remaining_units'] == job['coverage']['remaining'] - 3
            write.update_node(VAULT, 'Large',old_text='## Claim 19',new_text='## Claim 19 revised')
            after = organization.plan(VAULT, 'W1')
            assert after['coverage']['remaining'] == before['coverage']['remaining']
            assert not {u['unit'] for u in checked} & {u['unit'] for u in after['review_units']}
            write.update_node(VAULT, 'Large',summary='Updated current result; earlier claim text unchanged')
            assert organization.plan(VAULT, 'W1')['coverage']['remaining'] == after['coverage']['remaining'] + 1
            replay = organization.review(VAULT, after['ticket'], checked=checked)
            assert [i['unit'] for i in replay['skipped']] == [u['unit'] for u in checked] and not replay['checked']
            changed = after['review_units'][0]
            write.update_node(VAULT, 'Large',old_text='## Claim 3',new_text='## Claim 3 changed')
            stale = organization.review(VAULT, after['ticket'],checked=[dict(unit=changed['unit'],reason='old')])
            assert stale['skipped'][0]['unit']==changed['unit']
            assert changed['unit'] not in organization.load_state(VAULT)['coverage']
            state = organization.load_state(VAULT)
            state['handoff'] = {u: at - organization.HANDOFF_SECONDS - 1 for u,at in state['handoff'].items()}
            organization._save(VAULT, state)
            finish_review('W1','Each synthetic claim is bounded and retained in this fixture')
            assert organization.status(VAULT, job)['status'] == 'complete'
            write.update_node(VAULT, 'Large',old_text='## Claim 0',new_text='## Claim 0 corrected')
            reopened = organization.plan(VAULT, 'W1')
            assert 0 < reopened['coverage']['remaining'] < 4, reopened['coverage']
            # A pre-upgrade blanket completion cannot suppress semantic review.
            state = dict(version=1,plans={reopened['key']:reopened},
                         reviews={'W1':dict(key=reopened['key'],outcome='complete')})
            organization._save(VAULT, state)
            assert organization.plan(VAULT, 'W1')['coverage']['remaining'] > 3
            node('Small unselected', 'Another independent fixture claim')
            selected = organization.plan(VAULT, 'W1')
            compact = organization.readout([selected])[0]
            assert len(compact['nodes']) < len(selected['nodes'])
            assert compact['review_units'] == selected['review_units'] and compact['other_nodes'] > 0
        """)

    def test_memos_reach_worker_without_being_copied_into_manifest(self):
        self.case("""
            from osk import growth, growth_ledger, growth_plan, growth_reviews, worker_process
            for name in ('A', 'B', 'C'):
                node(name)
            node('D', long('Reusable evidence'))
            job = organization.plan(VAULT, 'W1')
            target = next(n for n in job['nodes'] if n['name']=='D')
            reason = 'Reviewed A, B and C. Next: '+target['id']+' section Limits; verify condition X.'
            organization.review(VAULT, job['ticket'],memo=reason)
            again = organization.plan(VAULT,'W1')
            assert again['key']==job['key'] and again['memos']==[reason]
            write.update_node(VAULT, 'D', old_text='Reusable evidence', new_text='Revised evidence with condition X')
            changed = organization.plan(VAULT, 'W1')
            assert changed['memos']==[reason]
            result = growth.run(VAULT, [sys.executable, '-B', '-c', 'import sys; p=sys.stdin.read(); assert "section Limits; verify condition X." in p'], limit=3)
            assert result['returncode'] == 0, result
            manifest = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]
            carried = next(j for j in manifest['organization_jobs'] if j['scope']=='W1')
            assert 'memos' not in carried
            finish_review('W1', 'Checked D as well.')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
        """)

    def test_hook_is_read_only_and_cli_plan_issues_the_ticket(self):
        self.case("""
            from osk import cli, routing
            bind=routing.bind_session(VAULT,'fixture','W1',primary=False)
            for name in ('A', 'B', 'C'):
                node(name)
            node('D', long('Reusable evidence'))
            job = organization.plan(VAULT, 'W1')
            organization.review(VAULT, job['ticket'],memo='Next: D section Limits.')
            write.update_node(VAULT, 'D', old_text='Reusable evidence', new_text='Revised evidence')
            before=organization._state_path(VAULT).read_bytes()
            text=organization.hook_prompt(VAULT,organization.pending(VAULT,['W1']))
            assert 'organization plan --scope W1' in text and len(text.splitlines())==1,text
            assert 'review_units' not in text and 'Limits' not in text
            got = {}
            cli._emit = got.update
            cli.main(['organization', 'plan', '--scope', 'W1', '--preview'])
            assert 'guidance' not in got and 'ticket' not in got
            assert organization._state_path(VAULT).read_bytes()==before
            cli.main(['organization','plan','--scope','W1'])
            assert got['ticket'] != job['ticket'] and got['guidance']==organization.guidance()
            assert got['memos']==['Next: D section Limits.']
            assert got['binding_review'][0]['bind_rids']['W1']==bind['rid']
            # expect_view_hash is what read_node's view_hash is checked against: a section inserted
            # after selection shifts the selected views, and the mismatch shows it.
            import mcp_server as M
            unit = got['review_units'][0]
            expected = unit['expect_view_hash']
            assert M.read_node(name=unit['id'], view=unit['view'])['view_hash'] == expected
            current = M.read_node(name=unit['id'])
            inserted = '## Inserted' + chr(10) * 2 + 'New section' + chr(10) * 2 + current['body']
            assert write.update_node(VAULT, current['name'], body=inserted, expect_hash=current['hash'])['ok']
            assert M.read_node(name=unit['id'], view=unit['view'])['view_hash'] != expected
        """)

    def test_each_review_unit_carries_the_view_hash_read_node_returns(self):
        self.case("""
            # A growth worker compared the sha256 inside each unit with view_hash; that key covers
            # the range content, never the file, so every reviewed range was deferred (2026-10-04).
            import mcp_server as M
            node('Large', (chr(10) * 2).join('## Claim ' + str(i) + chr(10) + ('bounded evidence ' + str(i) + ' ') * 170
                                             for i in range(5)))
            node('Small')
            job = organization.plan(VAULT, 'W1')
            units = organization.readout([job])[0]['review_units']
            assert len(units) == 3 and {u['name'] for u in units} == {'Large'}, units  # 짧은 노드는 구간이 없다
            for u in units:
                got = M.read_node(name=u['id'], view=u['view'])['view_hash']
                assert u['expect_view_hash'] == got, (u, got)
                assert u['unit'].split(':')[2] not in got, u
            assert 'expect_view_hash' in organization.guidance()
        """)

    def test_large_body_advice_is_non_destructive_and_present_in_inventory(self):
        self.case("""
            text = 'Durable qualified conclusion. ' * 600
            a = node('Large', text)
            assert a['organization_advice']['read_view'] == 'outline', a
            # 긴 노드를 고칠 때마다 붙는 안내다 — 짧게 두고 자세한 기준은 검토 지시문이 싣는다.
            # 길이가 삭제의 근거가 아니라는 말은 남는다
            assert len(a['organization_advice']['instruction']) <= 100, a
            assert 'no reason to delete content' in a['organization_advice']['instruction'], a
            p = VAULT.root / a['path']
            assert contract.parse(p).body.strip() == text.strip()
            current = organization.snapshot(VAULT, 'W1')
            item = next(n for n in current['nodes'] if n['name'] == 'Large')
            assert item['body_chars'] > 12000 and item['organization_advice']
            assert 'body' not in item
            changed = write.update_node(VAULT, 'Large', body='Qualified conclusion with its evidence retained.',
                                        expect_hash=core.sha256_file(p))
            assert 'organization_advice' not in changed
            assert 'up to 3' in organization.guidance()
        """)

    def test_long_paragraph_is_cut_at_a_sentence_end(self):
        self.case("""
            # 문단 경계가 없으면 4000자에서 끊어 문장 중간을 잘랐다 — 문장 끝에서 자른다(10-04).
            body = ''.join('Measured value stays within the bounded range for case ' + str(i) + '. '
                           for i in range(240))   # 긴 노드여야 구간이 있다
            node('Ledger', body)
            n = contract.parse(nodefile.live_locate(VAULT, 'Ledger', graph.Index(VAULT)))
            units = organization._units(n)
            assert len(units) > 2, units
            for u in units[:-1]:
                end = int(u['view'].split(':')[1])
                assert u['chars'] <= 4000 and n.body[end - 1] == '.', (u, n.body[end - 9:end + 9])
        """)

    def test_units_a_reviewer_corrected_are_handed_to_another_reviewer(self):
        self.case("""
            # 고친 구간은 다음 검토로 넘긴다 — 같은 계획이 곧바로 다시 고르면 고친 이가 자기
            # 정정을 검토하거나 끝없이 미루게 된다(Pelican 17/19, 10-04).
            node('A', long('First independent claim.', 5))
            node('B', long('Second independent claim.'))
            job = organization.plan(VAULT, 'W1')
            assert {u['name'] for u in job['review_units']} == {'A'}, job['review_units']
            write.update_node(VAULT, 'B', old_text='Second', new_text='Corrected second')
            current = organization.snapshot(VAULT, 'W1')
            checked = [{'unit': u['unit'], 'reason': 'The claim holds'} for u in job['review_units']
                       if u['name'] == 'A']
            organization.review(VAULT, job['ticket'],checked=checked)
            nxt=organization.plan(VAULT,'W1')
            assert nxt['coverage']['handoff']==1,nxt
            assert 'B' in {u['name'] for u in nxt['review_units']}
            while nxt['status']=='pending':
                rest=[dict(unit=u['unit'],reason='ok') for u in nxt['review_units']]
                organization.review(VAULT,nxt['ticket'],checked=rest)
                nxt=organization.plan(VAULT,'W1')
            # 남은 구간이 모두 넘김 중이면 완료가 아니라 넘김이라고 답하고, 정기 실행도 고르지 않는다
            waiting = organization.plan(VAULT, 'W1')
            assert waiting['status']=='handoff' and waiting['coverage']['handoff']==1,waiting
            assert not organization.pending(VAULT, ['W1']), 'a cooling range is not offered to anyone yet'
            assert organization.status(VAULT, job)['status'] == 'handoff'
            # 냉각이 지나면 다른 검토자에게 다시 온다
            state = organization.load_state(VAULT)
            state['handoff']={u:at-organization.HANDOFF_SECONDS-1 for u,at in state['handoff'].items()}
            organization._save(VAULT, state)
            later = organization.plan(VAULT, 'W1')
            assert 'B' in {u['name'] for u in later['review_units']}, later['review_units']
            assert 'handoff' not in later['coverage'], later['coverage']
        """)

    def test_correcting_assigned_ranges_is_progress_even_when_new_ranges_replace_them(self):
        self.case("""
            # 긴 글 둘을 줄이고 그 내용을 새 글 둘로 옮기면 남은 구간 수가 그대로다(#571).
            from osk import growth
            def shorten(name):
                p = nodefile.live_locate(VAULT, name, graph.Index(VAULT))
                write.update_node(VAULT, name, body='One short claim of ' + name, expect_hash=core.sha256_file(p))
            def select():
                job,=organization.pending(VAULT,['W1'])
                with core.mutation_lock(VAULT):
                    organization.record_attempts(VAULT,[job],'run')
                return job
            def deferred(job, checked=()):
                organization.review(VAULT,organization.auto_ticket('run',job['key']),
                                    checked=[dict(unit=u['unit'],reason='holds') for u in checked])
                out = organization.status(VAULT, job,manifest='run')
                made = growth._progress({**{q: [] for q in ('candidates','scope_jobs','eviction_jobs','recheck_jobs')},
                                         'organization_jobs': [job]}, {}, {}, {job['key']: out}, {}, {}, {})['made']
                assert out['status'] in ('pending','handoff')
                return out, made == [job['key']]
            def cooled():
                state = organization.load_state(VAULT)
                state['handoff'] = {}
                organization._save(VAULT, state)
                return select()
            node('A', long('First claim')); node('B', long('Second claim'))
            job = select()
            shorten('A'); shorten('B'); node('C', long('Third claim')); node('D', long('Fourth claim'))
            out, made = deferred(job)
            assert out['remaining_units'] == job['coverage']['remaining'] == 8, out
            assert made and out['settled_units'] == 3, out
            # 맡은 구간을 하나도 건드리지 않았으면 진척이 아니다 — 새 글을 더 써도 그렇다.
            job = cooled()
            node('E', 'An unrelated short note')
            assert deferred(job)[1] is False
            # 하나만 확인해도 그만큼은 진척이다.
            out, made = deferred(job, job['review_units'][:1])
            assert made and out['settled_units'] == 1, out
        """)

    def case(self, code):
        with tempfile.TemporaryDirectory(prefix="osk-organization-test-") as d:
            env=dict(os.environ, OSK_VAULT_ROOT=d, PYTHONPATH=str(ENGINE), TEMP=d, TMP=d)
            r=subprocess.run([sys.executable,"-B","-c",BOOT+textwrap.dedent(code)],cwd=d,env=env,
                             capture_output=True,text=True,encoding="utf-8",timeout=90,
                             creationflags=0x08000000 if os.name=="nt" else 0)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr)

    def test_missing_round_does_not_hide_a_valid_observation_source(self):
        self.case(r"""
            from osk import provenance_query, raw
            rec = raw.append_rounds(VAULT, "repo/obs", "claude-12345678" + "0" * 24, [("q", "a")],
                                    cited={"harness": "claude", "conversation": "obs", "turn": "turn-1",
                                           "turn_date": "2026-12-12", "user_by": "engine",
                                           "user_sha256": core.sha256_bytes(b"q")})
            first = raw.coordinate(VAULT, rec["path"], 1)
            missing = raw.coordinate(VAULT, rec["path"], 3)
            def line(coord):
                return f"- 2026-12-12 · `{coord}` — same observation"

            # A plain write leaves no distillation ledger or journal to supply the source.
            saved = node("Observed", "Claim.\n\n# 관측\n\n" + line(first))
            initial, = provenance_query.node_sources(VAULT, saved["id"])["sources"]
            assert initial["status"] == "active" and initial["ref"] == rec["round_refs"][0], initial
            assert initial["origin"] == ["observation"] and initial["coordinate"] == first, initial

            both = line(first) + "\n" + line(missing)
            edit = write.update_node(VAULT, "Observed", old_text=line(first), new_text=both)
            assert edit["ok"], edit
            body = contract.parse(VAULT.root / saved["path"]).body
            sources = provenance_query.node_sources(VAULT, saved["id"])["sources"]
            assert initial in sources, (body, sources)
            assert len(sources) == 2 and any(s["ref"] == missing and s["status"] == "unresolved"
                                             and s["origin"] == ["observation"] for s in sources), sources
            assert both in body, body
            assert [i["ref"] for i in edit["reference_review"]["items"]] == [missing], edit
        """)

    def test_unresolved_observations_report_validation_impact_and_recover(self):
        self.case("""
            import tempfile
            from osk import doctor, harness, health_check, raw, roots
            validate.auto_activate(VAULT)
            assert validate.validator_active(VAULT, "evidence-section")
            assert validate.run(VAULT, [])["verdict"] == "PASS"

            def line(coord, note="sample"):
                return f"- 2026-12-12 · `{coord}` — {note}"

            refs = ["results/example.csv", "org/project@abcdef1:src/example.py",
                    "/Users/example/demo.txt", "deadbeef#5", "deadbeef#6"]
            body = "Sample claim" + chr(10)*2 + "# 관측" + chr(10)*2
            result = node("Example", body + chr(10).join(map(line, refs)))
            review = result["reference_review"]
            assert result["ok"] and review["status"] == "pending"
            # Neither round resolves. Each must retain its own coordinate and validation failure.
            assert review["validation"] == {"rule": "evidence-section", "active": True,
                                             "new": 5, "existing": 0, "fail_count": 5}, review
            assert {r["ref"] for r in review["items"]} == set(refs), review
            assert "Full validation" in review["instruction"] and "FAIL" in review["instruction"]
            assert all(r["problem"] and "hint" not in r for r in review["items"])
            assert all(s in review["instruction"] for s in ("alias:relative/path", "URL", "owner/repo@sha:path", "cite_round"))
            report = validate.run(VAULT, [])
            assert report["verdict"] == "FAIL" and report["fail_counts"] == {"Evidence section": 5}
            assert doctor._repair_counts(VAULT) == {"mechanical": 0, "unsourced": 5}
            assert doctor.vault(VAULT, [])[1] == 1
            agent, user, _ = health_check.session_notice(VAULT)
            screen = harness.get("codex").hook_output("start", agent, user)["systemMessage"]
            assert "Validation issues" in screen and health_check.surface(VAULT)["measured"] in screen
            assert "Evidence section: 5" in screen and "KST" in screen, screen
            assert "You can continue" in screen and "Clean up OSK" in screen and "doctor --vault" not in screen
            assert not any(x in screen for x in ["Example", "example.csv", "deadbeef", "demo.txt", "sample"])

            # Reusing a coordinate in a different observation adds a failure even though the path is old.
            edit = write.update_node(VAULT, "Example", summary="Updated summary")
            existing = edit["reference_review"]["validation"]
            assert edit["ok"] and existing["new"] == 0 and existing["existing"] == 5, edit
            path = VAULT.root / result["path"]
            def replace(text):
                return write.update_node(VAULT, "Example", body=text, expect_hash=core.sha256_file(path))
            more = replace(contract.parse(path).body.rstrip() + chr(10) + line(refs[0], "different observation"))
            impact = more["reference_review"]["validation"]
            assert impact == dict(existing, new=1, fail_count=6), impact
            assert sum(r["new"] for r in more["reference_review"]["items"]) == 1
            assert validate.run(VAULT, [])["fail_counts"] == {"Evidence section": 6}
            record = raw.append_rounds(VAULT, "repo/example", "claude-example" + "5" * 24, [("q", "a")])
            coord = raw.coordinate(VAULT, record["path"], 1)
            with tempfile.TemporaryDirectory(dir=VAULT.root.parent) as project:
                local = Path(project) / refs[0]
                local.parent.mkdir()
                local.write_text("example", encoding="utf-8")
                roots.declare(VAULT, "project", "External project")
                roots.mount(VAULT, "project", project)
                good = ["project:" + refs[0], coord, "https://example.org/source"]
                fixed = replace(body + chr(10).join(map(line, good)))
                assert fixed["ok"] and "reference_review" not in fixed, fixed
                assert validate.run(VAULT, [])["verdict"] == "PASS"
                doctor.vault(VAULT, [])
                assert health_check.session_notice(VAULT) == ("", "", None)
        """)

    def test_inactive_observation_rule_and_unrelated_links_do_not_claim_failures(self):
        self.case("""
            from osk import roots
            assert not validate.validator_active(VAULT, "evidence-section")
            roots.declare(VAULT, "unbound", "not connected on this machine")
            body = chr(10).join(["Claim [[missing link]]", "", "# 관측", "",
                                "- 2026-12-12 · `unbound:file.txt` — on another device",
                                "- 2026-12-12 · `missing/file.txt` — unavailable"])
            review = node("Inactive", body)["reference_review"]
            assert review["validation"] == {"rule": "evidence-section", "active": False,
                                             "new": 1, "existing": 0, "fail_count": 0}, review
            assert "only reports" in review["instruction"] and "FAIL" not in review["instruction"]
            report = validate.run(VAULT, [])
            assert report["verdict"] == "PASS", report
            assert "validation" not in node("LinkOnly", "Claim [[missing link]]")["reference_review"]
        """)

    def test_unreadable_validation_state_cannot_turn_a_saved_edit_into_a_failure(self):
        self.case("""
            import mcp_server as m
            m.search("Example")
            body = chr(10).join(["Claim", "", "# 관측", "", "- 2026-12-12 · `a/b.csv` — sample"])
            result = m.create_node("Example", "first", body, "gpt-6-astra", space="00_Scope/W1")
            assert result["ok"], result
            VAULT.validators.parent.mkdir(exist_ok=True, parents=True)
            bad_row = json.dumps({"kind": "activate", "rule": "evidence-section", "rid": []})
            for index, data in enumerate([bad_row, "{"]):
                VAULT.validators.write_text(data, encoding="utf-8")
                summary = f"edit {index}"
                result = m.update_node("Example", summary=summary)
                assert result["ok"] and contract.parse(VAULT.root / result["path"]).meta["summary"] == summary, result
                review = result["reference_review"]
                assert review["validation"]["active"] is None and review["validation"]["fail_count"] is None
                assert "effect on full validation is unknown" in review["instruction"], review
        """)

    def test_reference_roles_survive_restart_and_only_individual_links_can_be_retained(self):
        self.case("""
            a=node("A", "A fact with [[future question]]", {"derived-from":"missing source"})
            assert a["reference_review"]["status"]=="pending"
            assert any("[derived-from]" in x for x in topology.dangling_refs(VAULT, graph.Index(VAULT)))
            job=organization.plan(VAULT, "W1")
            intent=[dict(id=a['id'],relation='Link',ref='future question',resolution='dangling',reason='Open')]
            assert organization.review(VAULT,job['ticket'],intentional=intent)['status']=='pending'
            write.update_node(VAULT, "A",remove_edges={"derived-from":"missing source"})
            current=organization.snapshot(VAULT, "W1")
            finish_review("W1", "Bad source removed, question remains", intentional=intent)
            assert organization.plan(VAULT, "W1")["status"]=="complete"
            import subprocess,os
            r=subprocess.run([sys.executable,"-B","-c","from osk import core, organization; from osk.vault import Vault; VAULT = Vault.open(); assert organization.plan(VAULT, 'W1')['status']=='complete'"],env=os.environ,capture_output=True)
            assert r.returncode==0,r.stderr
            write.update_node(VAULT, "A",old_text="A fact",new_text="A revised fact")
            assert organization.plan(VAULT, "W1")["status"]=="complete"   # 신호와 무관한 쓰기는 다시 열지 않는다
        """)

    def test_source_navigation_and_raw_round_are_not_knowledge_nodes(self):
        self.case("""
            rp=VAULT.root/"_cited/.records/evidence.txt"; rp.parent.mkdir(parents=True,exist_ok=True)   # 옛 자리의 표기도 루트의 기록이다
            rp.write_text("## 1"+chr(10)+"User evidence",encoding="utf-8")
            from unittest import mock
            with mock.patch.object(node_checks, "check_edges", return_value=[]):   # written before v5.4
                a=node("A","See [[00_Scope/W1/_raw/evidence.md#1]]",{"derived-from":"[[00_Scope/W1/_raw/evidence.md]]"})
            items=a["reference_review"]["items"]
            assert {i["issue"] for i in items}=={"source_navigation","raw_round_required"},items
            assert any(i["ref"].endswith("#1") for i in items)
            assert not any(p==rp for p,k in graph.Index(VAULT).nodes.values())
            old=core.sha256_file(rp)
            rejected(lambda: write.update_node(VAULT, "A",add_edges={"derived-from":"[[00_Scope/W1/_raw/evidence.md#1]]"}))
            write.update_node(VAULT, "A",remove_edges={"derived-from":"[[00_Scope/W1/_raw/evidence.md]]"})
            assert core.sha256_file(rp)==old
        """)

    def test_real_hub_placement_and_identity_preservation(self):
        self.case("""
            a=node("A"); b=node("B")
            write.create_node(VAULT, "Branch","Branch","Two related facts","gpt-6-astra",space="00_Scope/W1/Branch")
            wire("W1","Branch")
            moved=node_moves.move_nodes(VAULT, ["A","B"],"00_Scope/W1/Branch"); assert moved["ok"]
            job=organization.plan(VAULT, "W1"); assert job["issues"], job
            now=organization.snapshot(VAULT, "W1")
            assert organization.review(VAULT,job['ticket'])['status']=='pending'
            wire("Branch","A"); wire("Branch","B")
            w1_body = contract.parse(VAULT.root/"00_Scope/W1/W1.md").body
            assert "[[A]]" not in w1_body and "[[B]]" not in w1_body, w1_body
            now=organization.snapshot(VAULT, "W1")
            assert not now["issues"],now["issues"]
            assert organization.plan(VAULT,"W1")["status"]=="complete"
            assert not organization.status(VAULT,job)['outstanding']
            organization.review(VAULT,job['ticket'])
            assert organization.status(VAULT, job)["status"]=="complete"
            path=nodefile.live_locate(VAULT, a["id"],graph.Index(VAULT)); path.unlink()
            assert organization.status(VAULT, job)["status"]=="pending"
        """)

    def test_missing_intermediate_hub_is_found_without_local_state(self):
        self.case("""
            write.create_node(VAULT, "Gap","Gap","Intermediate entrance","gpt-6-astra",space="00_Scope/W1/Gap")
            write.create_node(VAULT, "Child","Child","Nested entrance","gpt-6-astra",space="00_Scope/W1/Gap/Child")
            write.create_node(VAULT, "A","A","Retained nested knowledge","gpt-6-astra",space="00_Scope/W1/Gap/Child")
            wire("Child","A")
            gap=nodefile.live_locate(VAULT, "Gap",graph.Index(VAULT)); original=gap.read_bytes(); gap.unlink()
            assert not organization._state_path(VAULT).exists()
            job=organization.plan(VAULT, "W1")
            assert any(i["path"]=="00_Scope/W1/Gap" and i["hub"] is None for i in job["issues"]),job
            assert organization.review(VAULT,job['ticket'])['status']=='pending'
            gap.write_bytes(original)
            wire("W1","Gap"); wire("Gap","Child")
            now=organization.snapshot(VAULT, "W1")
            assert not now["issues"],now["issues"]
            finish_review("W1", "Complete ancestor hub chain")
            assert organization.plan(VAULT, "W1")["status"]=="complete"
        """)

    def test_hub_tree_shows_every_hub_with_its_direct_nodes_in_the_review(self):
        self.case("""
            # Mechanism §9-4 3: the organization review owns hub differentiation and carries
            # the scope's hub tree (hub path, direct node count, hub summary; indent = depth).
            node("A", long("Long claim")); node("B")
            write.create_node(VAULT, "Branch","Branch entry","Branch of related facts","gpt-6-astra",space="00_Scope/W1/Branch")
            wire("W1","Branch")
            write.create_node(VAULT, "C","C","A branch fact","gpt-6-astra",space="00_Scope/W1/Branch")
            wire("Branch","C")
            tree = organization.hub_tree(VAULT, organization.scope_path(VAULT, "W1"))
            lines = tree.splitlines()
            assert lines[0].startswith("- 00_Scope/W1 · direct node count: "), lines
            assert lines[1] == "  - 00_Scope/W1/Branch · direct node count: 1 — Branch entry", lines
            job = organization.plan(VAULT, "W1")
            assert job["hub_tree"] == tree, job.get("hub_tree")
            assert organization.readout([job])[0]['hub_tree']==tree
            rule = "This review also handles hub splits (Bylaws §3(7))"
            assert rule in organization.guidance()
        """)

    def test_hub_tree_keeps_a_hub_whose_extension_is_upper_case(self):
        self.case("""
            # A hub is a hub whatever the case of its .md extension (placement.is_hub, hub_file). The
            # tree must keep such a sub-cluster as a place to put nodes (#155 review).
            write.create_node(VAULT, "Branch","Branch entry","Branch of related facts","gpt-6-astra",space="00_Scope/W1/Branch")
            wire("W1","Branch")
            write.create_node(VAULT, "C","C","A branch fact","gpt-6-astra",space="00_Scope/W1/Branch")
            wire("Branch","C")
            branch = VAULT.root / "00_Scope/W1/Branch"
            (branch / "Branch.md").rename(branch / "Branch.MD")
            assert "Branch.MD" in [p.name for p in branch.iterdir()]
            tree = organization.hub_tree(VAULT, organization.scope_path(VAULT, "W1"), graph.Index(VAULT))
            assert "  - 00_Scope/W1/Branch · direct node count: 1 — Branch entry" in tree.splitlines(), tree
        """)

    def test_a_node_without_its_hub_link_is_found_and_holds_completion(self):
        self.case("""
            # M3: a plain write hangs its node on the hub; a node that loses that link through a
            # hub edit is found again by the organization review and the validator, and the
            # review cannot complete until the hub links it.
            out = write.create_node(VAULT, "Loose","Loose","A claim nobody linked","gpt-6-astra",space="00_Scope/W1")
            assert out["ok"] and out["placed"] == ["W1"], out
            write.update_node(VAULT, "W1", old_text=chr(10)*2+"- [[Loose]]", new_text="")
            job = organization.plan(VAULT, "W1")
            assert any(i["path"]=="00_Scope/W1" and "Loose" in i["missing_links"] for i in job["issues"]), job["issues"]
            assert "Loose" in validate.cluster_overview_report(VAULT, graph.Index(VAULT))["00_Scope/W1"].get("orphans", [])
            assert organization.review(VAULT,job["ticket"])["status"]=="pending"
            wire("W1","Loose")
            assert not organization.snapshot(VAULT, "W1")["issues"]
            finish_review("W1", "Linked from its hub")
            assert organization.plan(VAULT, "W1")["status"]=="complete"
        """)

    def test_linked_worktrees_share_lock_but_not_organization_state(self):
        self.case("""
            import os,subprocess
            node("Shared", long("Shared claim"))
            def git(*args):
                r=subprocess.run(["git",*args],cwd=VAULT.root,capture_output=True,text=True)
                assert r.returncode==0,r.stdout+r.stderr
            git("init","--quiet","-b","main")
            git("add",".")
            git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","--quiet","-m","Fixture")
            linked=VAULT.root/"linked"
            git("worktree","add","--quiet","--detach",str(linked),"HEAD")
            only=node("OnlyHere"); job=organization.plan(VAULT, "W1")
            before=organization._state_path(VAULT).read_bytes()
            child=("import json; from osk import core,organization; from osk.vault import Vault; VAULT = Vault.open(); "
                   "job=organization.plan(VAULT, 'W1'); "
                   "assert not job.get('missing_ids'), job; "
                   "organization.review(VAULT, job['ticket'],checked=[{'unit':u['unit'],'reason':'Known fixture claim'} for u in job['review_units']]); "
                   "print(json.dumps({'state':str(organization._state_path(VAULT)),'lock':str(core.local_lock_path('osk-mutation.lock', VAULT.root))}))")
            r=subprocess.run([sys.executable,"-B","-c",child],cwd=linked,
                             env=dict(os.environ,OSK_VAULT_ROOT=str(linked)),capture_output=True,text=True)
            assert r.returncode==0,r.stdout+r.stderr
            result=json.loads(r.stdout)
            assert result["state"]!=str(organization._state_path(VAULT))
            assert result["lock"]==str(core.local_lock_path("osk-mutation.lock", VAULT.root))
            assert organization._state_path(VAULT).read_bytes()==before
            assert organization.plan(VAULT, "W1")["key"]==job["key"]
        """)

    def test_partial_move_restarts_from_remaining_identical_nodes(self):
        self.case("""
            from unittest.mock import patch
            a=node("A"); b=node("B")
            write.create_node(VAULT, "Branch","Branch","Related facts","gpt-6-astra",space="00_Scope/W1/Branch")
            job=organization.plan(VAULT, "W1")
            original=node_moves._apply_move; calls=[]
            def injected(*args):
                calls.append(args[0])
                if len(calls)==2: raise OSError("injected second move failure")
                return original(*args)
            with patch("osk.node_moves._apply_move",side_effect=injected):
                out=node_moves.move_nodes(VAULT, ["A","B"],"00_Scope/W1/Branch")
            assert not out["ok"] and out["remaining"]==["B"],out
            pending=organization.snapshot(VAULT, "W1")["pending_moves"]
            assert len(pending)==1 and pending[0]["remaining"][0]["intact"]
            out=node_moves.move_nodes(VAULT, out["remaining"],"00_Scope/W1/Branch"); assert out["ok"],out
            assert not organization.snapshot(VAULT, "W1")["pending_moves"]
            for n in [a,b]:
                p=nodefile.live_locate(VAULT, n["id"],graph.Index(VAULT)); assert core.sha256_file(p)==n["new_hash"]
            write.create_node(VAULT, "Other","Other","Another meaningful branch","gpt-6-astra",space="00_Scope/W1/Other")
            assert node_moves.move_nodes(VAULT, ["A"],"00_Scope/W1/Other")["ok"]
            wire("W1","Branch"); wire("W1","Other"); wire("Branch","B"); wire("Other","A")
            write.update_node(VAULT, "W1",old_text="- [[A]]",new_text="")
            assert "[[B]]" not in contract.parse(VAULT.root/"00_Scope/W1/W1.md").body
            now=organization.snapshot(VAULT, "W1")
            assert not now["issues"],now["issues"]
            assert not now["pending_moves"],now["pending_moves"]
            finish_review("W1", "Finished retry, then valid new placement")
            assert organization.plan(VAULT, "W1")["status"]=="complete"
        """)

    def test_relocation_keeps_history_and_rechecks_current_navigation(self):
        self.case("""
            s=node("Source","Observed mechanism")
            out=distillation.create_node(VAULT, {"key":"retained","sources":["Source"],"hub":"W1"},title="Conclusion",summary="Conclusion",body="Mechanism with scope limits",drafter="gpt-6-astra",space="00_Scope/W1")
            assert out["distillation"]["status"]=="complete",out
            original=distillation._load(VAULT, "retained")
            write.create_node(VAULT, "Branch","Branch","Mechanism knowledge","gpt-6-astra",space="00_Scope/W1/Branch")
            assert node_moves.move_nodes(VAULT, ["Source","Conclusion"],"00_Scope/W1/Branch")["ok"]
            proof=distillation.status(VAULT, "retained")
            assert proof["preservation"]["status"]=="complete" and proof["placement"]["status"]=="pending",proof
            proof=distillation.resume(VAULT, "retained",name="Conclusion")["distillation"]
            assert proof["status"]=="complete",proof
            assert distillation._load(VAULT, "retained")==original
            write.update_node(VAULT, "Source",old_text="Observed mechanism",new_text="Contrary measurement")
            assert distillation.status(VAULT, "retained")["preservation"]["status"]=="pending"
        """)

    def test_single_move_adapter_preserves_partial_failure_response(self):
        self.case("""
            from unittest.mock import patch
            a=node("A")
            write.create_node(VAULT, "Branch","Branch","Related facts","gpt-6-astra",space="00_Scope/W1/Branch")
            with patch("osk.node_moves._apply_move",side_effect=OSError("injected I/O failure")):
                failed=node_moves.move_node(VAULT, "A","00_Scope/W1/Branch")
            assert not failed["ok"] and failed["moved"]==[] and failed["remaining"]==["A"],failed
            assert core.sha256_file(nodefile.live_locate(VAULT, a["id"],graph.Index(VAULT)))==a["new_hash"]
            assert node_moves.move_node(VAULT, "A","00_Scope/W1/Branch")["ok"]
            assert not organization.snapshot(VAULT, "W1")["pending_moves"]
        """)

    def test_cas_review_and_graph_settings_preserve_existing_preferences(self):
        self.case("""
            node("A", long("Reusable evidence"))
            job=organization.plan(VAULT, "W1"); old=organization.snapshot(VAULT, "W1")
            write.update_node(VAULT, "A",old_text="Reusable evidence",new_text="A later observation")
            result=organization.review(VAULT,job['ticket'],checked=[dict(unit=job['review_units'][0]['unit'],reason='prior')])
            assert result['skipped'] and not result['checked']
            sys.path.insert(0,str(Path(organization.__file__).resolve().parents[1]/"scripts"))
            import configure_obsidian_graph as config
            settings=VAULT.root/".obsidian/graph.json"; settings.parent.mkdir(exist_ok=True)
            settings.write_text(json.dumps({"search":"old","scale":2,"showOrphans":True}),encoding="utf-8")
            out=config.configure(VAULT.root,True)
            now=json.loads(settings.read_text(encoding="utf-8"))
            assert now["scale"]==2 and now["showOrphans"] is True and now["search"]==config.QUERY
            assert json.loads(Path(out["backup"]).read_text(encoding="utf-8"))["search"]=="old"
            assert not config.configure(VAULT.root,True)["changed"]
        """)


    def test_adversarial_empty_body_raw_coordinates_and_lost_id_restart(self):
        self.case("""
            a=node("A", long("Knowledge")); job=organization.plan(VAULT, "W1")
            write.update_node(VAULT, "A",body="",expect_hash=a["new_hash"])
            assert organization.review(VAULT,job['ticket'])['status']=='pending'
            p=nodefile.live_locate(VAULT, a["id"],graph.Index(VAULT))
            write.update_node(VAULT, "A",body="Restored knowledge",expect_hash=core.sha256_file(p))
            rp=VAULT.root/"_cited/.records/evidence.txt"; rp.parent.mkdir(parents=True,exist_ok=True)   # 옛 자리의 표기도 루트의 기록이다
            rp.write_text("## 1"+chr(10)+"Observed",encoding="utf-8")
            for anchor in ("999","not-a-round"):
                section=chr(10)*2+"# 관측"+chr(10)*2+"- 2026-10-31 · `evidence#"+anchor+"` — observed"
                result=write.update_node(VAULT, "A",old_text="Restored knowledge",new_text="Restored knowledge"+section)
                assert any(i["issue"]=="evidence_unresolved" for i in result["reference_review"]["items"]),result
                assert organization.review(VAULT,job['ticket'])['status']=='pending'
                write.update_node(VAULT, "A",old_text=section,new_text="")
            p.unlink()
            write.update_node(VAULT, "W1",old_text="- [[A]]",new_text="")
            resumed=organization.plan(VAULT, "W1")
            assert resumed['status']=='resolved' and a['id'] in resumed['missing_ids'],resumed
            from osk import growth, growth_ledger, growth_plan, growth_reviews, worker_process
            assert not growth_plan.plan(VAULT,20)['organization_jobs']
        """)

    def test_id_hub_navigation_matches_title_navigation(self):
        self.case("""
            s=node("Source")
            out=distillation.create_node(VAULT, {"key":"by-id","sources":["Source"],"hub":"W1"},title="Conclusion",summary="Conclusion",body="A bounded rule",drafter="gpt-6-astra",space="00_Scope/W1")
            write.update_node(VAULT, "W1",old_text="[[Conclusion]]",new_text="[["+out["id"]+"]]")
            assert distillation.status(VAULT, "by-id")["status"]=="complete"
        """)

    def test_other_scope_damage_does_not_hide_integration_prompt(self):
        self.case("""
            from osk import integration, conversation_capture, conversation_cite, conversation_review, conversation_state
            transcript=VAULT.root/"trial.jsonl"
            rows=[{"type":"user","sessionId":"trial","uuid":"u","message":{"role":"user","content":"Observed a durable rule"}},
                  {"type":"assistant","sessionId":"trial","uuid":"a","message":{"role":"assistant","id":"m","stop_reason":"end_turn","content":[{"type":"text","text":"A bounded conclusion"}]}}]
            transcript.write_text(chr(10).join(json.dumps(r) for r in rows),encoding="utf-8")
            from osk import write, cluster_gate, node_checks, node_moves, nodefile
            write.bind_session(VAULT, "trial","W1")  # tracking alone binds nothing
            st=conversation_capture.capture(VAULT, "claude","trial",str(transcript),"trial",space="00_Scope/W1")
            assert st["pending_refs"],st
            broken=VAULT.root/"00_Scope/W2/Broken.md"; broken.parent.mkdir(parents=True)
            broken.write_text("No frontmatter",encoding="utf-8")
            result=integration.prompt(VAULT, "claude","trial")
            assert 'cite_round(conversation="claude/trial"' in result["text"],result
            assert "organization needs" in result["text"],result
        """)

    def test_scope_moc_expands_small_scope_and_switches_to_hubs_only_on_overflow(self):
        self.case("""
            # #437: adaptive MOC expands all ordinary nodes when the Scope fits within budget,
            # switches all-or-nothing to pure hub tree on overflow, includes top-level Domain hubs,
            # and emits zero behavioral directives.
            write.update_node(VAULT, "W1", summary="W1의 검색·훅·검증 설계 허브")
            node("Alpha")
            write.create_node(VAULT, "Branch", "Branch의 환경·설정·장애 대응 기록", "Branch body",
                              "gpt-6-astra", space="00_Scope/W1/Branch")
            wire("W1", "Branch")
            write.create_node(VAULT, "Beta", "Beta fact", "Beta body", "gpt-6-astra", space="00_Scope/W1/Branch")
            wire("Branch", "Beta")
            # Top-level Domain cluster + nested subhub (only top-level Domain hub appears in start MOC).
            (VAULT.root / VAULT.domain / "Core" / "Sub").mkdir(parents=True, exist_ok=True)
            write.create_node(VAULT, "Core", "공통 설계 원칙과 테스트 계약", "Domain root",
                              "gpt-6-astra", space=f"{VAULT.domain}/Core")
            write.create_node(VAULT, "CoreNote", "Domain note", "Domain detail",
                              "gpt-6-astra", space=f"{VAULT.domain}/Core")
            write.create_node(VAULT, "Sub", "하위 도메인 계약", "Domain sub",
                              "gpt-6-astra", space=f"{VAULT.domain}/Core/Sub")
            # Upper-case .MD hub extension must remain recognized.
            bdir = VAULT.root / "00_Scope/W1/Branch"
            (bdir / "Branch.md").rename(bdir / "Branch.MD")

            small = organization.scope_moc(VAULT, "W1", budget=1200)
            lines = small.splitlines()
            assert lines[0] == f"[osk map — {VAULT.scope}/W1]", lines
            assert '[hub · 1 node, 1 subhub] "W1" — W1의 검색·훅·검증 설계 허브' in lines, lines
            assert "  - Alpha" in lines, lines
            assert '  [hub · 1 node] "Branch" — Branch의 환경·설정·장애 대응 기록' in lines, lines
            assert "    - Beta" in lines, lines
            assert f"[{VAULT.domain}]" in lines, lines
            assert '[hub · 1 node, 1 subhub] "Core" — 공통 설계 원칙과 테스트 계약' in lines, lines
            assert not any("CoreNote" in ln or '"Sub"' in ln for ln in lines), lines
            for forbidden in ("read_node", "search", "check the", "Contents:", "call"):
                assert forbidden not in small, (forbidden, small)

            # Overflow forces pure hub tree across the entire Scope (no partial folder expansion).
            for i in range(40):
                write.create_node(VAULT, f"Long-Title-Node-{i:02d}-Topic", "Summary", "Body",
                                  "gpt-6-astra", space="00_Scope/W1/Branch")
            large = organization.scope_moc(VAULT, "W1", budget=1200)
            assert len(large) <= 1200, len(large)
            assert '[hub · 1 node, 1 subhub] "W1" — W1의 검색·훅·검증 설계 허브' in large, large
            assert '  [hub · 41 nodes] "Branch" — Branch의 환경·설정·장애 대응 기록' in large, large
            assert "  - Alpha" not in large and "Long-Title-Node-" not in large, large
            assert '[hub · 1 node, 1 subhub] "Core" — 공통 설계 원칙과 테스트 계약' in large, large

            # Extreme tight budget truncates hubs cleanly with overflow count and keeps Domain separate.
            tight = organization.scope_moc(VAULT, "W1", budget=130)
            assert len(tight) <= 130 and "… +" in tight and "hubs" in tight, tight
            sep = organization.scope_moc(VAULT, "W1", budget=190)
            assert len(sep) <= 190 and f"[{VAULT.domain}]" in sep, sep

            # Unbound session still renders Domain top-level hubs.
            unbound = organization.scope_moc(VAULT, None, budget=1200)
            assert unbound.startswith(f"[osk map — {VAULT.domain}]"), unbound
            assert '[hub · 1 node, 1 subhub] "Core"' in unbound, unbound

            # P3 regression: broken/frontmatter-less Markdown files (both ordinary and hub)
            # are excluded identically whether idx is None (SessionStart) or graph.Index.
            (VAULT.root / "00_Scope/W1/Scratch.md").write_text("# No frontmatter note" + chr(10), encoding="utf-8")
            broken_hub = VAULT.root / "00_Scope/W1/BrokenSub"
            broken_hub.mkdir(parents=True, exist_ok=True)
            (broken_hub / "BrokenSub.md").write_text("corrupted hub without frontmatter" + chr(10), encoding="utf-8")
            moc_live = organization.scope_moc(VAULT, "W1", budget=1200)
            moc_idx = organization.scope_moc(VAULT, "W1", graph.Index(VAULT), budget=1200)
            assert moc_live == moc_idx, (moc_live, moc_idx)
            assert "Scratch" not in moc_live and "BrokenSub" not in moc_live, moc_live
            assert '[hub · 1 node, 1 subhub] "W1"' in moc_live, moc_live
        """)

    def test_hub_summary_feedback_is_non_blocking_and_does_not_hold_organization_complete(self):
        self.case("""
            # #437 Decision 3: boilerplate hub summaries trigger non-blocking write feedback only;
            # organization._complete() is never blocked by boilerplate summaries or node counts.
            from osk import cli, doctor
            r1 = write.create_node(VAULT, "Branch", "Branch의 주제별 기록으로 이어지는 하위 군집",
                                   "Hub body", "gpt-6-astra", space="00_Scope/W1/Branch")
            assert r1["ok"] and "hub_summary_note" in r1, r1
            rep1, _ = doctor.vault(VAULT, cli.published_tools)
            assert any(i["check"] == "Hub summaries" and "Branch" in i["detail"] for i in rep1["items"]), rep1["items"]
            r2 = write.update_node(VAULT, "Branch", summary="Branch 군집 개요")
            assert r2["ok"] and "hub_summary_note" in r2, r2
            r3 = write.update_node(VAULT, "Branch", summary="Branch의 훅·검색·인증 설정 기록")
            assert r3["ok"] and "hub_summary_note" not in r3, r3
            write.update_node(VAULT, "W1", summary="W1의 검색·훅·검증 핵심 허브")
            rep2, _ = doctor.vault(VAULT, cli.published_tools)
            assert not any(i["check"] == "Hub summaries" for i in rep2["items"]), rep2["items"]
            # Restore boilerplate + create >20 ordinary nodes to verify organization can still complete.
            r4 = write.update_node(VAULT, "Branch", summary="Branch의 주제별 기록으로 이어지는 하위 군집")
            assert r4["ok"] and "hub_summary_note" in r4, r4
            wire("W1", "Branch")
            for i in range(22):
                ord_res = write.create_node(VAULT, f"Note-{i:02d}", f"Note-{i:02d}", "Short body",
                                            "gpt-6-astra", space="00_Scope/W1/Branch")
                assert ord_res["ok"] and "hub_summary_note" not in ord_res, ord_res
            assert organization.plan(VAULT, "W1")["status"] == "complete"
            assert "Avoid generic phrases" in organization.guidance()
        """)

    def test_step5_obs_normalize_soft_signals_and_organization_linkage(self):
        self.case("""
            from osk import evidence, raw
            # Create a cited record with 16 rounds across two turn dates.
            rec = raw.append_rounds(
                VAULT, "repo/step5", "claude-55555555" + "0" * 24,
                [(f"q{i}", f"a{i}") for i in range(1, 17)],
            )
            p_rec = VAULT.root / rec["path"]
            c_short = raw.coordinate(VAULT, rec["path"], 1).split("#")[0]

            # 1) Write-time deterministic normalization: sort/dedup/range, exact dedup, same-(day,rec,text) merge,
            #    while NEVER merging lines with different text.
            raw_obs = (
                "정규화 테스트 주장.\\n\\n# 관측\\n\\n"
                f"- 2026-11-10 · `{c_short}#5,2-3,4,2,8` — 같은 결론\\n"
                f"- 2026-11-10 · `{c_short}#1` — 같은 결론\\n"
                f"- 2026-11-10 · `{c_short}#9` — 다른 결론 A\\n"
                f"- 2026-11-10 · `{c_short}#10` — 다른 결론 B\\n"
                f"- 2026-11-10 · `{c_short}#13` — 패턴 'a  b'\\n"
                f"- 2026-11-10 · `{c_short}#14` — 패턴 'a b'\\n"
                f"- 2026-11-10 · `{c_short}#15` — 패턴 'a\\tb'\\n"
                "- 2026-11-10 · `https://example.com/spec` — 외부 스펙\\n"
                "- 2026-11-10 · `https://example.com/spec` — 외부 스펙\\n"
                "- 2026-11-10 · `https://example.com/ws` — 공백  두칸\\n"
                "- 2026-11-10 · `https://example.com/ws` — 공백 두칸\\n"
            )
            r = write.create_node(VAULT, "NormNode", "norm", raw_obs, "gpt-6-astra", space="00_Scope/W1")
            assert r["ok"] and r.get("observation_normalized"), r
            np = VAULT.root / r["path"]
            saved = contract.parse(np).body
            assert f"- 2026-11-10 · `{c_short}#1–5,8` — 같은 결론" in saved, saved
            assert f"- 2026-11-10 · `{c_short}#9` — 다른 결론 A" in saved, saved
            assert f"- 2026-11-10 · `{c_short}#10` — 다른 결론 B" in saved, saved
            # Internal spaces/tabs distinguish observation texts and must NEVER be collapsed into one line.
            assert f"- 2026-11-10 · `{c_short}#13` — 패턴 'a  b'" in saved, saved
            assert f"- 2026-11-10 · `{c_short}#14` — 패턴 'a b'" in saved, saved
            assert f"- 2026-11-10 · `{c_short}#15` — 패턴 'a\\tb'" in saved, saved
            assert saved.count("https://example.com/spec") == 1, saved
            assert saved.count("https://example.com/ws") == 2, saved
            # Adjacent rounds with DIFFERENT text (#9 and #10) emit non-blocking obs_unmerged signal.
            assert "observation_advice" in r and "obs_unmerged" in r["observation_advice"]["signals"], r
            assert r["observation_advice"]["unmerged_pairs"] >= 1, r["observation_advice"]
            # Unrelated prose-only edit leaves an existing observation section untouched (even if legacy 3-col).
            leg = f"- 2026-11-10 · `{c_short}#12` · 지지 — 구형 3칸"
            np.write_bytes(np.read_bytes() + (leg + "\\n" + leg + "\\n").encode("utf-8"))
            u_prose = write.update_node(VAULT, "NormNode", old_text="정규화 테스트 주장.", new_text="정규화 주장 개정.")
            assert u_prose["ok"] and "observation_normalized" not in u_prose, u_prose
            assert contract.parse(np).body.count(leg) == 2
            # Anchor edit appending a same-(day, record, text) line merges into the existing 2-col line.
            u_merge = write.update_node(
                VAULT, "NormNode",
                old_text=f"- 2026-11-10 · `{c_short}#1–5,8` — 같은 결론",
                new_text=f"- 2026-11-10 · `{c_short}#1–5,8` — 같은 결론\\n- 2026-11-10 · `{c_short}#6-7` — 같은 결론",
            )
            assert u_merge["ok"] and u_merge.get("observation_normalized"), u_merge
            assert f"- 2026-11-10 · `{c_short}#1–8` — 같은 결론" in contract.parse(np).body

            # 2) obs_dense (>=12 lines, short body < 12k): non-blocking write + triggers organization review_units.
            dense_lines = "\\n".join(
                f"- 2026-11-10 · `{c_short}#{i}` — 독립 관측 {i}" for i in range(1, 14)
            )
            r_dense = write.create_node(
                VAULT, "DenseNode", "dense", f"짧은 주장.\\n\\n# 관측\\n\\n{dense_lines}\\n",
                "gpt-6-astra", space="00_Scope/W1",
            )
            assert r_dense["ok"] and "obs_dense" in r_dense["observation_advice"]["signals"], r_dense
            assert "organization_advice" not in r_dense  # <12k chars, not caught by size_feedback alone

            # 3) umbrella_bloat (main_prose >= 10,000 chars and obs >= 6 lines, total < 12,000 chars):
            #    triggers umbrella_bloat and organization review_units; 5 obs lines does not.
            prose_10k = "가나다라마바사아자차 " * 920  # ~10,120 chars
            five_obs = "\\n".join(f"- 2026-11-10 · `{c_short}#{i}` — 관측 {i}" for i in (1, 3, 5, 7, 9))
            six_obs = five_obs + f"\\n- 2026-11-10 · `{c_short}#11` — 관측 11"
            r_u5 = write.create_node(
                VAULT, "Umbrella5", "u5", f"{prose_10k}\\n\\n# 관측\\n\\n{five_obs}\\n",
                "gpt-6-astra", space="00_Scope/W1",
            )
            assert r_u5["ok"] and "observation_advice" not in r_u5, r_u5
            r_u6 = write.create_node(
                VAULT, "Umbrella6", "u6", f"{prose_10k}\\n\\n# 관측\\n\\n{six_obs}\\n",
                "gpt-6-astra", space="00_Scope/W1",
            )
            assert r_u6["ok"] and "umbrella_bloat" in r_u6["observation_advice"]["signals"], r_u6
            assert "organization_advice" not in r_u6  # total <12k, caught specifically by umbrella_bloat

            # 4) Organization linkage: snapshot, plan review_units, hook_readout.observation_nodes, guidance.
            snap = organization.snapshot(VAULT, "W1")
            by_name = {n["name"]: n for n in snap["nodes"]}
            assert "obs_dense" in by_name["DenseNode"]["observation_advice"]["signals"]
            assert "umbrella_bloat" in by_name["Umbrella6"]["observation_advice"]["signals"]
            assert "observation_advice" not in by_name["Umbrella5"]
            job = organization.plan(VAULT, "W1")
            unit_names = {u["name"] for u in job["review_units"]}
            assert "Umbrella6" in unit_names or "DenseNode" in unit_names, job["review_units"]
            assert "Umbrella5" not in unit_names
            obs_names={n['name'] for n in job['nodes'] if 'observation_advice' in n}
            assert {"NormNode", "DenseNode", "Umbrella6"} <= obs_names, obs_names
            assert "observation_advice" in organization.guidance()
        """)


if __name__=="__main__":
    unittest.main()
