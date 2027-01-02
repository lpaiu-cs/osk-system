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
        outcome = 'complete' if job['coverage']['remaining'] <= len(checked) else 'deferred'
        organization.review(VAULT, job['key'],scope,outcome,reason,after=job['snapshot'],
                            checked=checked,intentional=intentional)
    raise AssertionError('fixture review did not finish')
"""


class OrganizationCase(unittest.TestCase):
    def case(self, code):
        with tempfile.TemporaryDirectory(prefix="osk-organization-test-") as d:
            env=dict(os.environ, OSK_VAULT_ROOT=d, PYTHONPATH=str(ENGINE), TEMP=d, TMP=d)
            r=subprocess.run([sys.executable,"-B","-c",BOOT+textwrap.dedent(code)],cwd=d,env=env,
                             capture_output=True,text=True,encoding="utf-8",timeout=90,
                             creationflags=0x08000000 if os.name=="nt" else 0)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr)


class FrontmatterTests(OrganizationCase):
    def test_frontmatter_update_reports_all_missing_fields_before_serialization_or_recheck(self):
        self.case(r"""
            import re, mcp_server as m
            from unittest.mock import patch
            p=VAULT.root/'00_Scope/W1/Note.md'
            node("Note")
            whole=p.read_bytes()
            for missing in [[k] for k in contract.REQUIRED]+[['id','author','created','summary']]:
                raw=re.sub(rb'(?m)^(?:'+b'|'.join(k.encode() for k in missing)+rb'):.*\n',b'',whole)
                p.write_bytes(raw)
                with patch.object(write,'_recheck_claims',side_effect=AssertionError('premature recheck')):
                    result=m.update_node('Note')
                msg=str(result)
                assert result['ok'] is False and all(k in msg for k in missing),result
                assert ('summary=' in msg if missing==['summary'] else 'doctor --repair frontmatter --plan' in msg),msg
                assert p.read_bytes()==raw
                kw={'summary':'New summary'} if missing==['summary'] else {}
                result=m.update_node('Note',body='Changed text',expect_hash=core.sha256_bytes(raw),**kw)
                if missing in (['summary'],['updated']):
                    assert result['ok'] and not contract.validate(contract.parse(p)), result
                else:
                    assert not result['ok'] and p.read_bytes()==raw,result
            for blank in (b'null',b'""',b'"   "'):
                p.write_bytes(re.sub(rb'(?m)^id:.*',b'id: '+blank,whole))
                assert contract.parse(p).id==''
                assert not m.update_node('Note',summary='change')['ok']
            p.write_bytes(b'plain note')
            result=m.update_node('Note',summary='change')
            assert not result['ok'] and 'doctor --repair frontmatter --plan' in str(result),result
        """)

    def test_frontmatter_doctor_cli_registration_is_explicit_and_body_is_verbatim(self):
        self.case(r"""
            import subprocess
            from osk import rechecks
            def doctor(args, request=None, ok=True):
                proc=subprocess.run([sys.executable,'-B','-m','osk.cli','doctor',*args],
                    input=json.dumps(request,ensure_ascii=False).encode(),capture_output=True)
                out=json.loads(proc.stdout)
                assert proc.returncode==int(not ok), (proc.returncode,out,proc.stderr)
                return out
            p=VAULT.root/'00_Scope/W1/Hand note.md'
            data='  본문  \r\n\r\n## Title\r\n1. 중간\t \r\n끝'.encode()
            p.write_bytes(data)
            report=doctor(['--vault','--json'],ok=False)
            fix=next(i['fix'] for i in report['items'] if i['check'].startswith('Validation: Node contract'))
            assert 'doctor --repair frontmatter --plan' in fix and '{"name": "Hand note"}' in fix,fix
            cmd=['--repair','frontmatter']
            name={'name':'Hand note'}
            plan=doctor(cmd+['--plan'],name)
            assert plan['classification']=='registration' and plan['expect_hash']==core.sha256_bytes(data),plan
            assert 'id' in plan['required'] and 'summary' in plan['required'] and 'id' not in plan['fill']
            assert p.read_bytes()==data
            req=dict(name,expect_hash=plan['expect_hash'],summary='요약')
            doctor(cmd,req,ok=False)
            assert p.read_bytes()==data
            done=doctor(cmd,dict(req,id='new'))
            n=contract.parse(p)
            assert not contract.validate(n) and n.meta['author']==n.meta['drafter']=='unknown',n
            assert done['id']==n.id and (VAULT.root/done['manifest']).is_file()
            assert p.read_bytes()[contract.body_offset(p.read_bytes()):]==data
            assert rechecks.state(data)==rechecks.state(p.read_bytes())
            report=doctor(['--vault','--json'])
            assert 'doctor --repair frontmatter --plan' not in str(report),report
        """)

    def test_frontmatter_recovery_keeps_original_id_and_edges_or_requires_exact_missing_values(self):
        self.case(r"""
            from osk import frontmatter_repair as fm, rechecks
            import re
            node('Source')
            out=node('Note',edges={'derived-from':['Source']})
            p=VAULT.root/out['path']
            old=contract.parse(p)
            raw=re.sub(rb'(?m)^(?:author|created):.*\n',b'',p.read_bytes()).replace(b'\n',b'\r\n')
            p.write_bytes(raw)
            plan=fm.repair(VAULT,{'name':'Note'},plan_only=True)
            assert plan['classification']=='recovery' and set(plan['required'])=={'author','created'},plan
            req=dict(name='Note',expect_hash=plan['expect_hash'])
            rejected(lambda:fm.repair(VAULT,req))
            rejected(lambda:fm.repair(VAULT,dict(req,id='new')))
            full=dict(req,created=old.meta['created'],author=old.meta['author'])
            for arg in [dict(drafter='user'),dict(created='2000-01-01 12:00 (KST)'),dict(body='new'),dict(summary='new')]:
                rejected(lambda:fm.repair(VAULT,{**full,**arg}))
            assert p.read_bytes()==raw
            done=fm.repair(VAULT,full)
            saved=contract.parse(p)
            assert done['id']==old.id and saved.meta['derived-from']==old.meta['derived-from']
            assert rechecks.state(raw)==rechecks.state(p.read_bytes())
            assert saved.meta['created']==old.meta['created']
            p.write_bytes(re.sub(rb'(?m)^updated:.*\n',b'',p.read_bytes()))
            before=rechecks.state(p.read_bytes())
            fm.repair(VAULT,dict(name='Note',expect_hash=core.sha256_file(p)))
            assert before==rechecks.state(p.read_bytes()) and not contract.validate(contract.parse(p))
        """)

    def test_frontmatter_empty_header_preserves_the_first_body_rule(self):
        self.case(r"""
            from osk import frontmatter_repair as fm, rechecks
            p=VAULT.root/'00_Scope/W1/Empty header.md'
            body=b'first\r\n---\r\nsecond  '
            raw=b'---\r\n---\r\n'+body
            p.write_bytes(raw)
            assert raw[contract.body_offset(raw):]==body
            assert contract.parse(p).body=="first\n---\nsecond  "
            fm.repair(VAULT,dict(name=p.stem,id='new',summary='preserve',expect_hash=core.sha256_file(p)))
            assert rechecks.state(p.read_bytes())==core.sha256_bytes(body)
        """)

    def test_frontmatter_registration_preserves_each_credit_and_existing_creation_time(self):
        self.case(r"""
            from osk import frontmatter_repair as fm
            from unittest.mock import patch
            for i,(key,val) in enumerate([('author','user'),('drafter','opus-5.6')]):
                p=VAULT.root/f'00_Scope/W1/Partial{i}.md'
                p.write_bytes(f'---\ncreated: "2020-02-29 09:00 (KST)"\n{key}: {val}\nsummary: ok\n---\n\nBody'.encode())
                req=dict(name=p.stem,id='new',expect_hash=core.sha256_file(p))
                before=set(VAULT.root.rglob('*'))
                with patch.object(core,'new_node_id',side_effect=AssertionError('preview issued an ID')):
                    assert not fm.repair(VAULT,req,plan_only=True)['required']
                assert set(VAULT.root.rglob('*'))==before, 'preview wrote a file'
                done=fm.repair(VAULT,req)
                n=contract.parse(p)
                assert done['id'].startswith('200229-') and n.meta[key]==val and n.meta['summary']=='ok'
                assert n.meta['drafter' if i==0 else 'author']=='unknown'
        """)

    def test_frontmatter_approved_copy_reestablishes_identity_and_never_approves_the_repair(self):
        self.case(r"""
            from osk import approval_acts, approvals, frontmatter_repair as fm
            reg='00_Scope/W1'
            p=VAULT.root/reg/'W1.md'
            old=contract.parse(p)
            data=p.read_bytes()
            body=data[contract.body_offset(data):]
            approval_acts.protect(VAULT,reg,'fixture')
            baseline=approvals.approved_hash(VAULT,reg)
            p.write_bytes(body)
            plan=fm.repair(VAULT,dict(name='W1'),plan_only=True)
            assert plan['classification']=='recovery' and plan['fill']['id']==old.id,plan
            assert plan['protected_regions']==[reg]
            req=dict(name='W1',expect_hash=plan['expect_hash'])
            rejected(lambda:fm.repair(VAULT,dict(req,id='new')))
            done=fm.repair(VAULT,dict(req,id=old.id))
            assert done['id']==old.id and done['protected_regions']==[reg]
            assert approvals.approved_hash(VAULT,reg)==baseline and approvals.state(VAULT,reg)=='pending'
            assert contract.parse(p).meta['created']==old.meta['created']
        """)

    def test_frontmatter_git_requires_matching_content_and_rechecks_before_apply(self):
        self.case(r"""
            import subprocess
            from osk import frontmatter_repair as fm
            def git(*args):
                subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.org',*args],check=True,capture_output=True)
            git('init')
            out=node('Past')
            p=VAULT.root/out['path']
            data=p.read_bytes()
            body=data[contract.body_offset(data):]
            p.write_bytes(body)
            plan=fm.repair(VAULT,dict(name='Past'),plan_only=True)
            assert plan['classification']=='registration'
            p.write_bytes(data)
            git('add','--',out['path'])
            git('commit','-m','initial')
            p.write_bytes(b'Unrelated replacement')
            other=fm.repair(VAULT,dict(name='Past'),plan_only=True)
            assert other['classification']=='registration' and other['previous_ids']==[dict(id=out['id'],evidence='git')],other
            p.write_bytes(body)
            req=dict(name='Past',expect_hash=plan['expect_hash'])
            rejected(lambda:fm.repair(VAULT,dict(req,id='new',summary='New')))
            assert p.read_bytes()==body
            plan=fm.repair(VAULT,dict(name='Past'),plan_only=True)
            assert plan['classification']=='recovery' and plan['fill']['id']==out['id'],plan
            assert fm.repair(VAULT,dict(req,id=out['id']))['id']==out['id']
        """)

    def test_frontmatter_edited_note_shows_its_previous_id_and_keeps_tidying_possible(self):
        self.case(r"""
            import re,subprocess
            from osk import frontmatter_repair as fm
            def git(*args):
                subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.org',*args],check=True,capture_output=True)
            git('init')
            out=node('Edited',long('Evidence'))
            p=VAULT.root/out['path']
            old=contract.parse(p)
            git('add','--',out['path'])
            git('commit','-m','initial')
            assert out['id'] in {n['id'] for n in organization.plan(VAULT,'W1')['nodes']}
            # Another editor dropped the whole header and added a sentence.
            data=p.read_bytes()
            p.write_bytes(data[contract.body_offset(data):].rstrip()+b' One more.')
            plan=fm.repair(VAULT,dict(name='Edited'),plan_only=True)
            assert plan['classification']=='registration' and not plan['fill'].get('id')
            assert [i['id'] for i in plan['previous_ids']]==[old.id],plan
            req=dict(name='Edited',expect_hash=plan['expect_hash'],id=old.id)
            plan=fm.repair(VAULT,req,plan_only=True)
            assert plan['classification']=='recovery' and plan['required']==['summary'] and 'previous_ids' not in plan,plan
            fm.repair(VAULT,dict(req,summary='Edited'))
            saved=contract.parse(p)
            assert all(saved.meta[k]==old.meta[k] for k in ('id','created','author','drafter')),saved.meta
            finish_review('W1','checked')
            # A renamed note still owns its ID. A new file at the old path did not lose it.
            p.write_bytes(data)
            git('mv',out['path'],out['path'].replace('Edited.md','Renamed.md'))
            p.write_bytes(b'A different note')
            assert 'previous_ids' not in fm.repair(VAULT,dict(name='Edited'),plan_only=True)
        """)

    def test_frontmatter_previous_incomplete_note_still_identifies_the_original(self):
        self.case(r"""
            import re
            from unittest.mock import patch
            from osk import frontmatter_repair as fm,rechecks
            out=node('Past')
            p=VAULT.root/out['path']
            data=p.read_bytes()
            old=re.sub(rb'(?m)^author:.*\n',b'',data)
            p.write_bytes(data[contract.body_offset(data):])
            req=dict(name=p.stem,expect_hash=core.sha256_file(p))
            with patch.object(rechecks,'recent_versions',return_value=[old]):
                plan=fm.repair(VAULT,req,plan_only=True)
                assert plan['classification']=='recovery' and plan['fill']['id']==out['id'],plan
                assert plan['required']==['author']
                rejected(lambda:fm.repair(VAULT,dict(req,id='new',summary='replacement')))
                fm.repair(VAULT,dict(req,author='unknown'))
                assert contract.parse(p).id==out['id']
            p.write_bytes(data[contract.body_offset(data):])
            other=data.replace(out['id'].encode(),(out['id'][:12]+'abcd').encode())
            with patch.object(rechecks,'recent_versions',return_value=[data,other]):
                rejected(lambda:fm.repair(VAULT,dict(req,id='new',summary='ambiguous')))
                assert core.sha256_file(p)==req['expect_hash']
        """)

    def test_frontmatter_refusals_preserve_original_bytes(self):
        self.case(r"""
            from osk import frontmatter_repair as fm
            home=VAULT.root/'00_Scope/W1'
            p=home/'Hand.md'
            def apply(**kw):
                return fm.repair(VAULT,{'name':'Hand','expect_hash':core.sha256_file(p),'id':'new','summary':'ok',**kw})
            for raw in (b'---', b'---\nno end', b'---\n[]\n---\nBody', b'---\ntags: [manual]\n---\nBody',b'---\nauthor: a\nauthor: b\n---\nBody',
                        b'---\nauthor: "Bad Name"\n---\nBody',b'---\nid: broken\n---\nBody'):
                p.write_bytes(raw)
                rejected(apply)
                assert p.read_bytes()==raw
            p.write_bytes(b'body')
            before=core.sha256_file(p)
            rejected(lambda:apply(id=contract.parse(home/'W1.md').id,created="2026-08-01 00:00 (KST)",
                                  author='user',drafter='user'))
            p.write_bytes(b'changed')
            rejected(lambda:apply(expect_hash=before))
            assert p.read_bytes()==b'changed'
            other=home/'Other'/'Hand.md'
            other.parent.mkdir()
            other.write_bytes(b'other')
            rejected(apply)
            assert other.read_bytes()==b'other' and p.read_bytes()==b'changed'
        """)

    def test_frontmatter_review_ignores_only_unidentified_ids_and_retires_legacy_empty_id(self):
        self.case(r"""
            from osk import frontmatter_repair as fm
            home=VAULT.root/'00_Scope/W1'
            p=home/'A.md'
            q=home/'B.md'
            for path in (p,q):
                path.write_text('---\nid: null\n---\n'+long('same'),encoding='utf8')
            current=organization.snapshot(VAULT,'W1')
            assert not any(not u['id'] for u in current['units'])
            assert not graph.Index(VAULT).dup_ids
            from osk import cli
            failures=validate.run(VAULT,cli.published_tools)['fail']
            assert 'Duplicate ID' not in str(failures) and 'id' in str(failures),failures
            first=organization.plan(VAULT,'W1')
            state=organization.load_state(VAULT)
            selected=state['plans'][first['key']]
            assert all(n['id'] for n in selected['nodes'])
            selected['nodes'].append(dict(id='',name='old'))
            organization.save_state(VAULT,state)
            for path in (p,q):
                fm.repair(VAULT,dict(name=path.stem,expect_hash=core.sha256_file(path),id='new',summary='note'))
                wire('W1',path.stem)
            resumed=organization.plan(VAULT,'W1')
            assert not resumed.get('missing_ids'), resumed
            finish_review('W1','checked')
        """)

    def test_frontmatter_summary_only_and_unrelated_repairs(self):
        self.case(r"""
            import re
            from osk import cli,doctor,cli_parser
            from unittest.mock import patch
            out=node('Note')
            p=VAULT.root/out['path']
            raw=re.sub(rb'(?m)^summary:.*\n',b'',p.read_bytes())
            p.write_bytes(raw)
            report,_=doctor.vault(VAULT,cli.published_tools)
            fix=next(i['fix'] for i in report['items'] if i['check'].startswith('Validation: Node contract'))
            assert 'update_node(summary=' in fix and 'repair frontmatter' not in fix,fix
            request=dict(name='Note',expect_hash=core.sha256_file(p),summary='recovered')
            args=cli_parser.build_parser().parse_args(['doctor','--repair','frontmatter'])
            with patch.object(doctor,'repair',side_effect=AssertionError('unrelated repairs')), \
                 patch.object(cli,'_stdin_text',return_value=json.dumps(request)), patch.object(cli,'_emit'):
                cli._doctor_cmd(VAULT,args)
            assert contract.parse(p).meta['summary']=='recovered'
        """)

    def test_frontmatter_hub_registration_and_manual_restoration(self):
        self.case(r"""
            from osk import frontmatter_repair as fm
            p=VAULT.root/'00_Scope/W1/W1.md'
            old=contract.parse(p)
            data=p.read_bytes()
            p.write_bytes(data[contract.body_offset(data):])
            req=dict(name='W1',expect_hash=core.sha256_file(p),summary='restored')
            done=fm.repair(VAULT,dict(req,id=old.id,created=old.meta['created'],author='agent',drafter='sonnet-5'))
            assert done['id']==old.id and not contract.validate(contract.parse(p))
            other=p.parent/'Sub'/'Sub.md'
            other.parent.mkdir()
            other.write_bytes(b'# Sub')
            fm.repair(VAULT,dict(name='Sub',id='new',summary='a hub',expect_hash=core.sha256_file(other)))
            assert contract.parse(other).id and not contract.validate(contract.parse(other))
        """)


class OrganizationTests(OrganizationCase):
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
            rejected(lambda: finish_review('W1','The first node alone remains'))
            # 남은 구간을 다 판정해도 scope는 닫히지 않는다 — 고른 노드가 저장소에서 사라진 것이 신호다(#398 리뷰).
            for _ in range(5):
                job = organization.plan(VAULT, 'W1')
                if not job.get('review_units'): break
                organization.review(VAULT, job['key'], 'W1', 'deferred', 'Ranges hold', after=job['snapshot'],
                                    checked=[{'unit': u['unit'], 'reason': 'holds'} for u in job['review_units']])
            left = organization.plan(VAULT, 'W1')
            assert left.get('status') != 'complete' and added['id'] in left['missing_ids'], left
            # 다른 scope로 옮겨 간 노드는 사라진 것이 아니다 — 저장소에 살아 있으면 세지 않는다.
            from types import SimpleNamespace
            state, current = organization.load_state(VAULT), organization.snapshot(VAULT, 'W1')
            assert organization._lost(state, current, SimpleNamespace(by_id={})) == [added['id']]
            assert organization._lost(state, current, SimpleNamespace(by_id={added['id']: None})) == []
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
            rejected(lambda: organization.review(VAULT, job['key'],'W1','complete','Same procedure',after=job['snapshot']))
            checked = [{'unit':u['unit'],'reason':'Independent fixture claim '+u['view']} for u in job['review_units']]
            rejected(lambda: organization.review(VAULT, job['key'],'W1','complete','Read three only',after=job['snapshot'],checked=checked))
            # M4: progress is a unit and its claim/conditions assessment; a bare unit is not recorded.
            rejected(lambda: organization.review(VAULT, job['key'],'W1','deferred','No unit reasons',after=job['snapshot'],
                                                 checked=[{'unit':u['unit']} for u in job['review_units']]))
            rejected(lambda: organization.review(VAULT, job['key'],'W1','deferred','Blank unit reason',after=job['snapshot'],
                                                 checked=[{'unit':u['unit'],'reason':' '} for u in job['review_units']]))
            assert not organization.load_state(VAULT).get('coverage'), 'failed completion must not mutate receipts'
            saved = organization.review(VAULT, job['key'],'W1','deferred','Continue at the next selected range',after=job['snapshot'],checked=checked)
            before = organization.plan(VAULT, 'W1')
            from osk import growth, growth_ledger, growth_plan, growth_reviews, worker_process
            packet = {'osk_reviews':{'manifest':'fixture','domain':[],'scope':[],
                      'organization':[{'key':job['key'],'outcome':'deferred',
                      'reason':'Forged later selection','checked':[{'unit':before['review_units'][0]['unit'],'reason':'not in manifest'}]}]}}
            # A unit outside the manifest is dropped and named; the entry itself still applies.
            out = growth_reviews._validate_packet(packet,{'manifest':'fixture','candidates':[],
                                          'scope_jobs':[],'organization_jobs':[job]})
            assert out['organization'][0]['checked'] == [] and any('outside this manifest' in n for n in out['notes']), out
            for malformed in ([], {}, None):
                packet['osk_reviews']['organization'][0]['checked'][0]['unit'] = malformed
                out = growth_reviews._validate_packet(packet,{'manifest':'fixture','candidates':[],
                                              'scope_jobs':[],'organization_jobs':[job]})
                assert not out['organization'] and out['errors'], out   # only that entry is set aside
            assert saved['remaining_units'] == job['coverage']['remaining'] - 3
            write.update_node(VAULT, 'Large',old_text='## Claim 19',new_text='## Claim 19 revised')
            after = organization.plan(VAULT, 'W1')
            assert after['coverage']['remaining'] == before['coverage']['remaining']
            assert not {u['unit'] for u in checked} & {u['unit'] for u in after['review_units']}
            write.update_node(VAULT, 'Large',summary='Updated current result; earlier claim text unchanged')
            assert organization.plan(VAULT, 'W1')['coverage']['remaining'] == after['coverage']['remaining'] + 1
            # Stale and unselected units cannot be claimed, even with a current snapshot: a deferred
            # review keeps its other progress and names them back unrecorded.
            replay = organization.review(VAULT, after['key'],'W1','deferred','replay',after=after['snapshot'],checked=checked)
            assert replay['skipped'] == [u['unit'] for u in checked] and not replay['checked'], replay
            changed = after['review_units'][0]
            write.update_node(VAULT, 'Large',old_text='## Claim 3',new_text='## Claim 3 changed')
            stale = organization.review(VAULT, after['key'],'W1','deferred','old bytes',after=after['snapshot'],
                                        checked=[{'unit':changed['unit'],'reason':'old claim'}])
            assert stale['skipped'] == [changed['unit']], stale
            assert changed['unit'] not in organization.load_state(VAULT)['coverage']['W1']
            rejected(lambda: organization.review(VAULT, after['key'],'W1','complete','old bytes',after=after['snapshot'],
                                                 checked=[{'unit':changed['unit'],'reason':'old claim'}]))
            # The accepted deferred reviews handed 'Large' (edited after the plan) to another
            # reviewer; let that cooling pass before finishing.
            state = organization.load_state(VAULT)
            state['handoff']['W1'] = {u: at - organization.HANDOFF_SECONDS - 1
                                      for u, at in state['handoff']['W1'].items()}
            organization.save_state(VAULT, state)
            finish_review('W1','Each synthetic claim is bounded and retained in this fixture')
            assert organization.status(VAULT, job)['status'] == 'complete'
            write.update_node(VAULT, 'Large',old_text='## Claim 0',new_text='## Claim 0 corrected')
            reopened = organization.plan(VAULT, 'W1')
            assert 0 < reopened['coverage']['remaining'] < 4, reopened['coverage']
            # A pre-upgrade blanket completion cannot suppress semantic review.
            state = organization.load_state(VAULT); state.pop('coverage')
            state['reviews']['W1']['after'] = organization.snapshot(VAULT, 'W1')['snapshot']
            organization.save_state(VAULT, state)
            assert organization.plan(VAULT, 'W1')['coverage']['remaining'] > 3
            node('Small unselected', 'Another independent fixture claim')
            selected = organization.plan(VAULT, 'W1')
            compact = organization.readout([selected])[0]
            assert len(compact['nodes']) < len(selected['nodes'])
            assert compact['review_units'] == selected['review_units'] and compact['other_nodes'] > 0
        """)

    def test_deferred_resume_context_reaches_next_job_and_growth_manifest(self):
        self.case("""
            from osk import growth, growth_ledger, growth_plan, growth_reviews, worker_process
            from osk import hub_activity
            hub_activity.install(VAULT,first=True)
            for name in ('A', 'B', 'C'):
                node(name)
            node('D', long('Reusable evidence'))
            job = organization.plan(VAULT, 'W1')
            target = next(n for n in job['nodes'] if n['name']=='D')
            reason = 'Reviewed A, B and C. Next: '+target['id']+' section Limits; verify condition X.'
            saved = organization.review(VAULT, job['key'], 'W1', 'deferred', reason)
            again = organization.plan(VAULT, 'W1')
            assert again['key'] == job['key']
            assert again['previous_deferral']['reason'] == reason, again
            assert again['previous_deferral']['after'] == saved['after']
            assert not again['previous_deferral']['snapshot_changed']
            write.update_node(VAULT, 'D', old_text='Reusable evidence', new_text='Revised evidence with condition X')
            changed = organization.plan(VAULT, 'W1')
            assert changed['previous_deferral']['reason'] == reason
            assert changed['previous_deferral']['snapshot_changed']
            result = growth.run(VAULT, [sys.executable, '-B', '-c', 'import sys; p=sys.stdin.read(); assert "section Limits; verify condition X." in p'], limit=3)
            assert result['returncode'] == 0, result
            manifest = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]
            carried = next(j for j in manifest['organization_jobs'] if j['scope']=='W1')
            assert 'previous_deferral' not in carried
            prompt = (VAULT.root/result['output']/'prompt.txt').read_text(encoding='utf8')
            offered = next(j for j in json.loads(prompt.splitlines()[-1])['organization_jobs'] if j['scope']=='W1')
            assert offered['previous_deferral'] == changed['previous_deferral']
            finish_review('W1', 'Checked D as well.')
            assert organization.plan(VAULT, 'W1')['status'] == 'complete'
        """)

    def test_hook_readout_keeps_what_the_judgement_binds_to(self):
        self.case("""
            from osk import cli, hub_activity
            hub_activity.install(VAULT, first=True)
            for name in ('A', 'B', 'C'):
                node(name)
            node('D', long('Reusable evidence'))
            job = organization.plan(VAULT, 'W1')
            organization.review(VAULT, job['key'], 'W1', 'deferred', 'Reviewed A. Next: D section Limits.')
            write.update_node(VAULT, 'D', old_text='Reusable evidence', new_text='Revised evidence')
            job = organization.plan(VAULT, 'W1')
            short = organization.hook_readout(job)
            assert not {'review_command', 'clusters', 'nodes'} & set(short), short
            # The selected units stay whole, under the plan's own field names; each carries its
            # node's file hash as the view_hash to expect, so the node inventory is not needed.
            assert short['review_units'] == job['review_units'], short['review_units']
            full = {n['id']: n['hash'] for n in job['nodes']}
            assert all(u['expect_view_hash'] == 'view:' + full[u['id']] for u in short['review_units'])
            prior = short['previous_deferral']
            assert prior['snapshot_changed'] and prior['reason'].endswith('section Limits.'), prior
            text = organization.hook_prompt(VAULT, [job])
            assert text.startswith('[osk reference and organization review — scope W1') and organization.HOOK_GUIDANCE in text
            assert json.loads(text.rsplit(chr(10), 1)[1]) == [short]
            assert 'references or issues' not in text
            # Filled lists stay, bounded; the whole rule text is where the work begins.
            job['references'] = [{'ref': str(i)} for i in range(12)]
            short = organization.hook_readout(job)
            assert len(short['references']) == 10 and short['references_total'] == 12, short
            assert 'references or issues' in organization.hook_prompt(VAULT, [job])
            got = {}
            cli._emit = got.update
            cli.main(['organization', 'plan', '--scope', 'W1', '--preview'])
            assert got['guidance'] == organization.guidance() and got['key'] == job['key'], got.keys()
            assert got['review_units'] == job['review_units'], got['review_units']  # the field guidance names
            # expect_view_hash is what read_node's view_hash is checked against: a section inserted
            # after selection shifts the selected views, and the mismatch shows it.
            import mcp_server as M
            unit = short['review_units'][0]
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
            assert organization.hook_readout(job)['review_units'] == units
            assert all('expect_view_hash' in text for text in (organization.guidance(), organization.HOOK_GUIDANCE))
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
            assert 'up to 3' in organization.prompt(VAULT, [current])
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
            organization.review(VAULT, job['key'], 'W1', 'deferred', 'A checked; B corrected in this review',
                                after=current['snapshot'], checked=checked)
            nxt = organization.plan(VAULT, 'W1')
            assert 'B' not in {u['name'] for u in nxt['review_units']}, nxt['review_units']
            assert nxt['coverage']['handoff'] == 4, nxt['coverage']
            rest = [{'unit': u['unit'], 'reason': 'ok'} for u in nxt['review_units']]
            rejected(lambda: organization.review(VAULT, nxt['key'], 'W1', 'complete', 'Handed-off range is unread',
                                                 after=nxt['snapshot'], checked=rest))
            organization.review(VAULT, nxt['key'], 'W1', 'deferred', 'Only the handed-off range remains',
                                after=nxt['snapshot'], checked=rest)
            # 남은 구간이 모두 넘김 중이면 완료가 아니라 넘김이라고 답하고, 정기 실행도 고르지 않는다
            waiting = organization.plan(VAULT, 'W1')
            assert waiting['status'] == 'handoff' and waiting['handoff'] == 4, waiting
            assert not organization.pending(VAULT, ['W1']), 'a cooling range is not offered to anyone yet'
            assert organization.status(VAULT, job)['status'] == 'pending'
            # 냉각이 지나면 다른 검토자에게 다시 온다
            state = organization.load_state(VAULT)
            state['handoff']['W1'] = {u: at - organization.HANDOFF_SECONDS - 1
                                      for u, at in state['handoff']['W1'].items()}
            organization.save_state(VAULT, state)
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
            def deferred(job, checked=()):
                organization.review(VAULT, job['key'], 'W1', 'deferred', 'More ranges remain',
                                    checked=[{'unit': u['unit'], 'reason': 'The claim holds'} for u in checked])
                out = organization.status(VAULT, job)
                made = growth._progress({**{q: [] for q in ('candidates','scope_jobs','eviction_jobs','recheck_jobs')},
                                         'organization_jobs': [job]}, {}, {}, {job['key']: out}, {}, {}, {})['made']
                assert out['status'] == 'pending', 'handling a share never closes the review itself'
                return out, made == [job['key']]
            def cooled():
                state = organization.load_state(VAULT)
                state['handoff'] = {}
                organization.save_state(VAULT, state)
                return organization.plan(VAULT, 'W1')
            node('A', long('First claim')); node('B', long('Second claim'))
            job = organization.plan(VAULT, 'W1')
            shorten('A'); shorten('B'); node('C', long('Third claim')); node('D', long('Fourth claim'))
            out, made = deferred(job)
            assert out['remaining_units'] == job['coverage']['remaining'] == 8, out
            assert made and out['settled_units'] == 3, out
            # 맡은 구간을 하나도 건드리지 않았으면 진척이 아니다 — 새 글을 더 써도 그렇다.
            job = cooled()
            node('E', 'An unrelated short note')
            assert deferred(job) == ({**organization.status(VAULT, job), 'settled_units': 0}, False)
            # 하나만 확인해도 그만큼은 진척이다.
            out, made = deferred(job, job['review_units'][:1])
            assert made and out['settled_units'] == 1, out
        """)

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
            intent=[{"id":a["id"],"relation":"Link","ref":"future question","reason":"Explicit open question"}]
            current=organization.snapshot(VAULT, "W1")
            rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","Keep question",after=current["snapshot"],intentional=intent))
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
            rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","Moved",after=now["snapshot"]))
            wire("Branch","A"); wire("Branch","B")
            w1_body = contract.parse(VAULT.root/"00_Scope/W1/W1.md").body
            assert "[[A]]" not in w1_body and "[[B]]" not in w1_body, w1_body
            now=organization.snapshot(VAULT, "W1")
            assert not now["issues"],now["issues"]
            # 고친 뒤에는 신호가 없어 새 계획이 없다 — 이 작업의 status는 그 key의 검토 행을 요구한다.
            assert organization.plan(VAULT, "W1")["status"]=="complete"
            assert organization.status(VAULT, job)["status"]=="pending"
            organization.review(VAULT, job["key"],"W1","complete","One meaningful branch; original IDs retained",
                                after=now["snapshot"])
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
            # Successful writes now persist activity. Simulate losing the checkout's local records.
            organization._state_path(VAULT).unlink(missing_ok=True)
            assert not organization._state_path(VAULT).exists()
            job=organization.plan(VAULT, "W1")
            assert any(i["path"]=="00_Scope/W1/Gap" and i["hub"] is None for i in job["issues"]),job
            rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","Disconnected subtree",after=job["snapshot"]))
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
            assert organization.hook_readout(job)["hub_tree"] == tree
            for guidance in (organization.guidance(),organization.HOOK_GUIDANCE):
                assert "Leave structural decisions to the assigned cluster reviewer" in guidance
                assert "This review also handles hub splits" not in guidance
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
            try:
                finish_review("W1", "Read every unit")
                raise AssertionError("an unlinked node let the review complete")
            except ValueError as e:
                assert "hub wiring" in str(e), e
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
                   "organization.review(VAULT, job['key'],'W1','deferred','This checkout only',after=job['snapshot'],checked=[{'unit':u['unit'],'reason':'Known fixture claim'} for u in job['review_units']]); "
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
            rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","Reviewed earlier bytes",after=old["snapshot"]))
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
            rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","No content retained",after=organization.snapshot(VAULT, "W1")["snapshot"]))
            p=nodefile.live_locate(VAULT, a["id"],graph.Index(VAULT))
            write.update_node(VAULT, "A",body="Restored knowledge",expect_hash=core.sha256_file(p))
            rp=VAULT.root/"_cited/.records/evidence.txt"; rp.parent.mkdir(parents=True,exist_ok=True)   # 옛 자리의 표기도 루트의 기록이다
            rp.write_text("## 1"+chr(10)+"Observed",encoding="utf-8")
            for anchor in ("999","not-a-round"):
                section=chr(10)*2+"# 관측"+chr(10)*2+"- 2026-10-31 · `evidence#"+anchor+"` — observed"
                result=write.update_node(VAULT, "A",old_text="Restored knowledge",new_text="Restored knowledge"+section)
                assert any(i["issue"]=="evidence_unresolved" for i in result["reference_review"]["items"]),result
                rejected(lambda: organization.review(VAULT, job["key"],"W1","complete","Invalid evidence coordinate",after=organization.snapshot(VAULT, "W1")["snapshot"]))
                write.update_node(VAULT, "A",old_text=section,new_text="")
            p.unlink()
            write.update_node(VAULT, "W1",old_text="- [[A]]",new_text="")
            resumed=organization.plan(VAULT, "W1")
            assert resumed["key"]==job["key"] and a["id"] in resumed["missing_ids"],resumed
            from osk import growth, growth_ledger, growth_plan, growth_reviews, worker_process
            assert growth_plan.plan(VAULT, 20)["organization_jobs"],"lost ID fell out of next run"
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
            from osk import hub_activity
            hub_activity.install(VAULT, first=True)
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
            assert "organization needs" not in result["text"],result
            broken.write_text("---"+chr(10)+"unfinished",encoding="utf-8")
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
            assert "Avoid generic phrases" in organization.guidance() and "instead of boilerplate" in organization.HOOK_GUIDANCE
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
            hr = organization.hook_readout(job)
            obs_names = {n["name"] for n in hr.get("observation_nodes", [])}
            assert {"NormNode", "DenseNode", "Umbrella6"} <= obs_names, hr
            assert "observation_advice" in organization.guidance()
        """)


ACTIVITY = """
from datetime import date, datetime
from osk import hub_activity as activity
home = VAULT.root / VAULT.scope / 'W1'
root = contract.parse(home/'W1.md').id
real_today = activity.today
def day(n):
    activity.today = lambda: date(2026, 9, n)
def state():
    return organization.load_state(VAULT)
def totals(hub=root):
    return {k: n['created']+n['deleted'] for k,n in state().get('activity', {}).get(hub, {}).items()}
def observe():
    with core.mutation_lock(VAULT):
        activity.refresh_locked(VAULT,graph.Index(VAULT))
    return activity.meta_input(VAULT).get('candidates',[])
def external(path, nid=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    nid = nid or core.new_node_id(datetime(2026, 8, 1, tzinfo=core.KST))
    template = (home/'W1.md').read_text(encoding='utf8').split('# W1')[0]
    path.write_text(template.replace(root, nid) + '# ' + path.stem, encoding='utf8')
    return nid
day(1)
"""


DEVICES = """
from osk import hub_activity as activity, review_runner, hub_review, growth, growth_status
from unittest.mock import patch
from datetime import date
import shutil
base = VAULT.root
A, B = (Vault.open(base / name) for name in ('one','two'))
validate.make_mini_vault(A, A.root)
VAULT = A
def sync(src,dst):
    target=dst.root / dst.scope
    if target.exists(): shutil.rmtree(target)
    shutil.copytree(src.root / src.scope, target)
def queue(v):
    with core.mutation_lock(v):
        return activity.refresh_locked(v,graph.Index(v))
def status(v):
    return review_runner.status(v)
def initial():
    activity.install(A, first=True)
    sync(A,B)
    activity.install(B, first=False)
    assert status(A)['role']=='owner' and status(B)['role']=='secondary'
    assert status(B)['owner_id']==status(A)['runner_id']!=status(B)['runner_id']
def merge(*vaults):
    # Git keeps the lines that each side appended (merge=union).
    rows=dict.fromkeys(line for v in vaults for line in review_runner.ledger(v).read_bytes().splitlines(True))
    for v in vaults: review_runner.ledger(v).write_bytes(b''.join(rows))
def on(day):
    activity.today=lambda:date(2026,9,day)
def event(v,name):
    return write.create_node(v,name,name,'Reusable evidence','gpt-6',space='00_Scope/W1')
def counts(v):
    return organization.load_state(v).get('activity',{}).get(root,{})
on(1)
root=contract.parse(A.root / A.scope / 'W1' / 'W1.md').id
"""


class MultiDeviceTests(OrganizationCase):
    def case(self, code):
        super().case(DEVICES + textwrap.dedent(code))

    def test_an_undesignated_vault_reviews_as_before_until_one_checkout_is_chosen(self):
        self.case("""
            # Updating an existing vault asks nothing of a single device.
            activity.install(A,first=False)
            old=status(A)
            assert old['role']=='unassigned' and old['shared'] and review_runner.shared(A)
            review_runner.require_shared(A)
            node('counted here')
            assert counts(A)=={'2026-09-01':{'created':1,'deleted':0}}
            assert not review_runner.ledger(A).exists()
            activity.take_over(A)
            assert status(A)['role']=='owner' and status(A)['runner_id']==old['runner_id']
            assert activity.take_over(A)==status(A) and len(core.ledger_read(review_runner.ledger(A)))==1
            sync(A,B)
            activity.install(B,first=False)
            peer=status(B)
            activity.install(B,first=True)    # a second setup never replaces a designation
            assert peer==status(B) and peer['role']=='secondary' and not peer['shared']
            rejected(lambda: review_runner.require_shared(B))
            assert growth_status.report(B)['organization'] is None
        """)

    def test_initial_designation_reads_the_released_queue(self):
        self.case("""
            import os,hashlib
            key=hashlib.sha256(os.path.normcase(str(A.root.resolve())).encode()).hexdigest()[:16]
            path=core.local_lock_path(f'osk-organization-{key}.json',A.root)
            path.write_text(json.dumps(dict(version=1,plans={},reviews={},review_queue=[{'cluster_id':root}])))
            activity.take_over(A)
            assert organization.load_state(A)['review_queue']==[{'cluster_id':root}]
            assert organization._state_path(A).is_file()
        """)

    def test_enabling_git_preserves_the_same_local_review_progress(self):
        self.case("""
            initial()
            node('kept before sync')
            before=organization.load_state(A)
            (A.root/'.git').mkdir()
            assert status(A)['role']=='owner'
            assert organization.load_state(A)==before
        """)

    def test_interrupted_designation_can_run_again(self):
        self.case("""
            activity.install(A,first=False)
            with patch.object(organization,'save_state',side_effect=OSError('disk')):
                try: activity.take_over(A)
                except OSError: pass
                else: raise AssertionError('lost failure')
            assert status(A)['role']=='unassigned'
            assert activity.take_over(A)['role']=='owner'
            assert len(core.ledger_read(review_runner.ledger(A)))==1
        """)

    def test_two_designations_before_sync_wait_for_the_user_to_keep_one(self):
        self.case("""
            sync(A,B)
            for v in (A,B): activity.install(v,first=False)
            for v in (A,B): activity.take_over(v)
            assert status(A)['role']==status(B)['role']=='owner'
            merge(A,B)
            assert [(status(v)['role'],status(v)['shared']) for v in (A,B)]==[('conflict',False)]*2
            with patch.object(activity,'meta_input',side_effect=AssertionError('unexpected meta')):
                assert growth.run(A,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  daily={'day':'2026-09-01','kind':'light'},capture=False)['selected']==0
            assert activity.take_over(B)['role']=='owner'
            merge(A,B)
            assert (status(A)['role'],status(B)['role'])==('secondary','owner')
        """)

    def test_another_checkout_takes_over_when_the_owner_is_lost(self):
        self.case("""
            initial()
            event(A,'from the lost device')
            sync(A,B)
            (A.root/'.osk'/'runner-id').unlink()          # recreated or cloned again: a new ID
            activity.install(A,first=False)
            assert status(A)['role']==status(B)['role']=='secondary'
            assert activity.take_over(B)['role']=='owner'
            queue(B)
            on(2)
            event(B,'after the switch')
            assert counts(B)['2026-09-02']=={'created':1,'deleted':0}
            merge(A,B)
            assert status(A)['role']=='secondary' and status(A)['owner_id']==status(B)['runner_id']
        """)

    def test_owner_counts_the_notes_of_other_checkouts_once_they_sync(self):
        self.case("""
            initial()
            queue(A)
            kept=event(B,'still here')
            gone=event(B,'gone before sync')
            node_moves.delete_node(B,'gone before sync',gone['new_hash'])
            assert not counts(B) and len(core.ledger_read(review_runner.ledger(B)))==1
            sync(B,A)
            on(4)
            queue(A)
            assert counts(A)=={'2026-09-04':{'created':1,'deleted':0}}
            on(5)
            node_moves.delete_node(B,'still here',kept['new_hash'])
            sync(B,A)
            queue(A)
            queue(A)
            assert counts(A)['2026-09-05']=={'created':0,'deleted':1}
            on(12)
            row,=activity.meta_input(A)['candidates']
            assert (row['created'],row['deleted'],row['recent_titles'])==(1,1,[])
            assert 'observation' in hub_review.prompt(activity.meta_input(A),meta=True)
        """)

    def test_queued_activity_stays_excluded_until_release(self):
        self.case("""
            initial()
            node('starting point')
            on(8)
            activity.select(A,activity.meta_input(A)['candidates'],enqueue=[root],skip=[])
            job,=queue(A)
            sync(A,B)
            event(B,'during')
            sync(B,A)
            with core.mutation_lock(A):
                state=organization.load_state(A)
                activity.release_locked(state,graph.Index(A),job)
                organization.save_state(A,state)
            queue(A)
            assert not counts(A)
            event(B,'after')
            sync(B,A)
            queue(A)
            assert counts(A)['2026-09-08']=={'created':1,'deleted':0}
        """)

    def test_a_new_owner_starts_from_its_own_progress_and_can_give_it_back(self):
        self.case("""
            initial()
            queue(A)
            node('Long note',long('Evidence',parts=5))
            finish_review('W1','Reviewed range')
            sync(A,B)
            assert activity.take_over(B)['role']=='owner'
            merge(A,B)
            assert status(A)['role']=='secondary'
            # What the earlier owner reviewed waits for the new one. Nothing is marked done on its behalf.
            assert organization.plan(B,'W1',record=False).get('status')!='complete'
            assert organization.plan(A,'W1',record=False).get('status')=='complete'
            event(A,'from the earlier owner')
            sync(A,B)
            queue(B)
            assert counts(B)['2026-09-01']['created']==1
            activity.take_over(A)
            merge(A,B)
            assert (status(A)['role'],status(B)['role'])==('owner','secondary')
            assert organization.plan(A,'W1',record=False).get('status')=='complete'
        """)



OVERVIEW = """
from osk import growth, growth_ops, growth_status, hub_review
from unittest.mock import patch

def cluster(name):
    path = VAULT.root / VAULT.domain / name
    cid = external(path/(name+'.md'))
    external(path/(name+' note.md'))
    wire(name,name+' note')
    external(path/(name+' index.md'))
    wire(name,name+' index')
    return cid

def changes(*ids,kind='split',**extra):
    s=state()
    for cid in ids:
        s.setdefault('structure_history',[]).append(dict(kind=kind,hub_id=cid,cluster_id=cid,
                id=str(len(s['structure_history'])),at=core.now_kst(),results=[],**extra))
    organization.save_state(VAULT,s)

def offer():
    return activity.meta_input(VAULT)

def answer(data,enqueue=(),skip=(),**extras):
    reply=dict(enqueue=list(enqueue),skip=list(skip),common=data['common'],notebooks=data['notebooks'])
    if 'overview' in data:
        reply['overview_report']='Verified context. No further work needed.'
    hub_review.apply_selection(VAULT,data,{**reply,**extras})

def known():
    ids=[cluster(name) for name in ('Science','Music','History')]
    activity.install(VAULT,first=True)
    changes(*ids,kind='keep')
    return ids
"""


class OverviewTests(OrganizationCase):
    def case(self, code):
        super().case(ACTIVITY + OVERVIEW + textwrap.dedent(code))

    def test_overview_assignments_cannot_trigger_another_overview(self):
        self.case("""
            ids=known()
            changes(*ids)
            data=offer()
            assert not data['candidates'] and 'overview' in data
            answer(data,ids)
            jobs=state()['review_queue']
            assert len(jobs)==3 and all(j['from_overview'] for j in jobs)
            for job in jobs:
                hub_review.postpone(VAULT,job,track=False)
                view=hub_review.brief(VAULT,job)
                item=view['tree'][0]['items'][0]
                branch=dict(title='Sub '+item['title'],summary='Topic',reason='Navigation',moved_ids=[item['id']])
                proposal=dict(kind='split',hub_id=job['cluster_id'],reason='Two uses',results=[branch])
                pending=hub_review.submit(VAULT,job,view,dict(change=proposal),model='fixture')
                assert 'from_overview' not in str(pending)
                hub_review.submit(VAULT,job,pending,dict(confirm=pending['pending']['id'],assessment='Verified',
                    keep=[dict(hub_id=job['cluster_id'],reason='Good now')]),model='fixture')
            led=state()['structure_history']
            moves=[e for e in led if e.get('from_overview')]
            assert [e['cluster_id'] for e in moves]==ids and all(e['kind']=='split' for e in moves)
            assert not state()['review_queue']
            s=state()
            s['review_queue']=[dict(cluster_id=ids[0],key='later')]
            organization.save_state(VAULT,s)
            later=hub_review.brief(VAULT,s['review_queue'][0])
            assert [e['kind'] for e in later['structure_history']]==['keep','split','split','keep']
            assert not any(k in str(later) for k in ('from_overview','cluster_id'))
            organization.save_state(VAULT,{**s,'review_queue':[]})
            with patch.object(core,'now_iso',return_value='2099-01-01T00:00:00+09:00'):
                assert not offer()
                changes(*ids[:2])
                assert not offer()
                changes(ids[-1])
                assert 'overview' in offer()
        """)

    def test_mixed_run_separates_the_extra_assignment_and_does_not_taint_future_work(self):
        self.case("""
            ids=known()
            node('Recent')
            day(8)
            changes(*ids)
            data=offer()
            assert 'overview' in data and [r['cluster_id'] for r in data['candidates']]==[root]
            rejected(lambda:answer(data,enqueue=[ids[0]],from_overview=False))
            answer(data,[root,ids[0]])
            ordinary,extra=state()['review_queue']
            assert 'from_overview' not in ordinary and extra['from_overview']
            for job in (ordinary,extra):
                view=hub_review.brief(VAULT,job)
                assert 'from_overview' not in str(view)
                hub_review.submit(VAULT,job,view,dict(keep=[dict(hub_id=job['cluster_id'],reason='OK')]),model='fixture')
            external(VAULT.root/VAULT.domain/'Science'/'Novel.md')
            observe()
            day(15)
            answer(offer(),[ids[0]])
            later,=state()['review_queue']
            assert set(later)=={'cluster_id','key'} and later['cluster_id']==extra['cluster_id']
            assert later['key']!=extra['key']
        """)

    def test_count_distinct_changed_clusters_and_wait_seven_full_days_after_success(self):
        self.case("""
            a,b,c=known()
            assert not offer()
            changes(a,a,a)
            s=state()
            s['structure_history']+=[dict(kind='split',hub_id=f'sub {n}',cluster_id=a,id=f'sub {n}',
                                          at=core.now_kst(),results=[]) for n in range(3)]
            organization.save_state(VAULT,s)
            changes(b,kind='merge')
            changes(c,from_overview=True)
            assert not offer()
            changes(c,kind='reassign')
            with patch.object(core,'now_iso',return_value='2026-09-08T10:00:00+09:00'):
                answer(offer())
            changes(a,b,c)
            day(15)
            with patch.object(core,'now_iso',return_value='2026-09-15T09:59:59+09:00'):
                assert not offer()
            with patch.object(core,'now_iso',return_value='2026-09-15T10:00:00+09:00'):
                latest=offer()
                assert 'Verified context' in str(latest['overview'])
                answer(latest)
            with patch.object(core,'now_iso',return_value='2027-01-01T10:00:00+09:00'):
                assert not offer()
        """)

    def test_missing_or_failed_report_never_consumes_changes_or_memos(self):
        self.case("""
            ids=known()
            changes(*ids)
            data=offer()
            before=state()
            rejected(lambda:hub_review.apply_selection(VAULT,data,dict(enqueue=ids,skip=[])))
            rejected(lambda:answer(data,ids,overview_report=' '))
            rejected(lambda:answer(data,ids,common='do not persist',overview_report=chr(0xD83D)))
            with patch.object(organization,'save_state',side_effect=OSError('full')):
                try: answer(data,ids,common='do not persist')
                except OSError: pass
                else: raise AssertionError('write succeeded')
            assert state()==before and offer()==data
            answer(data)
            rejected(lambda:answer(data,ids))
            summary=growth_status.report(VAULT)['organization']['overview']
            assert set(summary)=={'at','report'} and 'Verified context' in summary['report']
            assert not state()['review_queue']
        """)

    def test_initial_inspection_selects_one_at_a_time_ignoring_reviewed_and_active_clusters(self):
        self.case("""
            old=cluster('Old')
            other=cluster('Other')
            child=home/'Child'
            hid=external(child/'Child.md')
            external(child/'Legacy.md')
            activity.install(VAULT,first=True)
            changes(old,kind='keep')
            data=offer()
            row,=data['candidates']
            assert row['initial'] and row['cluster_id'] in {root,other}
            # An undecided cluster lets the others go first and waits a week before it comes up again.
            answer(data)
            day(2)
            next_row,=offer()['candidates']
            assert {row['cluster_id'],next_row['cluster_id']}=={root,other}
            answer(offer())
            with patch.object(graph,'Index',side_effect=AssertionError('idle inventory')):
                for n in (3,7):
                    day(n)
                    assert not offer()
            day(8)
            assert [c['cluster_id'] for c in offer()['candidates']]==[row['cluster_id']]
            answer(offer(),skip=[row['cluster_id']])
            rejected(lambda:answer(data,enqueue=[row['cluster_id']]))
            day(9)
            assert [c['cluster_id'] for c in offer()['candidates']]==[next_row['cluster_id']]
            assert 'Legacy' in str((row,next_row)) and 'Other note' in str((row,next_row))
            answer(offer(),skip=[next_row['cluster_id']])
            day(10)
            assert not offer()
            external(child/'New.md')
            observe()
            day(17)
            fresh=offer()
            assert [c['hub_id'] for c in fresh['candidates']]==[hid]
            answer(fresh,skip=[root])
            day(18)
            assert not offer()
        """)

    def test_initial_offer_shows_the_arrangement_and_a_mixed_sample_that_changes_by_day(self):
        self.case("""
            child=home/'Child'
            external(child/'Child.md')
            external(home/'Direct.md')
            for n in range(40):
                external(child/f'{"Alpha" if n<20 else "Omega"} {n:02}.md')
            activity.install(VAULT,first=True)
            # A v7.3.0 checkout learns the cluster of each hub from its first daily plan.
            s=state()
            del s['last_hub_clusters']
            organization.save_state(VAULT,s)
            assert not offer()
            observe()
            first=activity.meta_input(VAULT,title_budget=80)
            row,=first['candidates']
            assert (row['member_count'],row['direct_count'])==(41,1)
            assert [c['name'] for c in row['children']]==['Child'] and row['cluster']=='W1'
            shown=row['sample_titles']
            assert len(shown)==10 and len({t.split()[0] for t in shown})>1,shown
            answer(first)
            day(8)
            assert activity.meta_input(VAULT,title_budget=80)['candidates'][0]['sample_titles']!=shown
        """)

    def test_reviewed_clusters_with_child_hubs_need_no_idle_inventory(self):
        self.case("""
            cid=cluster('Science')
            child=VAULT.root/VAULT.domain/'Science'/'Method'
            external(child/'Method.md')
            external(child/'Steps.md')
            activity.install(VAULT,first=True)
            changes(cid,kind='keep')
            with patch.object(graph,'Index',side_effect=AssertionError('idle inventory')):
                for n in (1,2,9):
                    day(n)
                    assert not offer()
        """)

    def test_a_note_that_arrives_during_the_review_voids_no_decision_and_still_counts(self):
        self.case("""
            ids=known()
            s=state()
            del s['structure_history'][0]
            organization.save_state(VAULT,s)
            node('News')
            day(8)
            changes(*ids)
            data=offer()
            assert {c['cluster_id'] for c in data['candidates']}=={root,ids[0]} and 'overview' in data
            external(VAULT.root/VAULT.domain/'Science'/'Arrived.md')
            answer(data,enqueue=[ids[2]],skip=[root,ids[0]])
            assert state()['meta_context']['overview']['report'] and not totals()
            assert [j['cluster_id'] for j in state()['review_queue']]==[ids[2]]
            assert totals(ids[0])=={'2026-09-08':1}
        """)

    def test_an_unfinished_overview_waits_a_week_while_ordinary_selection_continues(self):
        self.case("""
            ids=known()
            changes(*ids)
            calls=[]
            def run(n,reply=None,*,error=None,code=0,limited=False,events=(),cleanup=None):
                day(n)
                def launch(vault,cmd,text,env,cwd,left,directory):
                    data=json.loads(text.splitlines()[-1])
                    calls.append('overview' in data)
                    if error=='killed':
                        raise SystemExit
                    (directory/'stdout.txt').write_text(chr(10).join(map(json.dumps,events)) or json.dumps(reply or {}))
                    return ('missing',None,None) if 'rejected' in data else (error,code,cleanup)
                with (patch.object(growth,'_launch',launch),
                      patch.object(growth.worker_usage,'limited',return_value=limited),
                      patch.object(core,'now_iso',return_value=f'2026-09-{n:02}T10:00:00+09:00')):
                    return growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                      daily={'day':activity.today().isoformat(),'kind':'light'})
            node('Recent')
            # A missing executable and a refusal before the model did anything are not attempts.
            assert run(8,error='missing',code=None)['state']=='unavailable'
            notice=dict(type='assistant',message=dict(id='m',model='<synthetic>',usage=dict(input_tokens=0,output_tokens=0)))
            for events in ((),(notice,),(dict(type='item.completed',item=dict(type='error')),dict(type='turn.failed'))):
                assert run(8,code=1,limited=True,events=events)['state']=='limited'
                assert 'overview_tried' not in state()['meta_context']
            kept=state()['structure_history']
            # An answer counts as well, even if the correction it needs cannot start.
            answered=dict(notice,message=dict(notice['message'],usage=dict(input_tokens=9,output_tokens=1)))
            opened=dict(type='item.completed',item=dict(type='mcp_tool_call'))
            for failure in (dict(reply={'osk_meta':dict(enqueue=[],skip=[])}),dict(code=1),
                            dict(error='timed out',code=1),dict(reply={'osk_meta':'all'}),
                            dict(error='timed out',code=None,cleanup='still running'),
                            dict(error='timed out',code=1,limited=True,events=[dict(type='turn.started')]),
                            dict(code=1,limited=True,events=[answered]),dict(code=1,limited=True,events=[opened])):
                s=state()
                s.get('meta_context',{}).pop('overview_tried',None)
                organization.save_state(VAULT,s)
                ended=run(8,**failure)
                assert not ended['ok'] and totals() and state()['meta_context']['overview_tried']
            assert ended['state']=='incomplete' and growth_ops.status(VAULT)[0]['code']=='worker.limit_reached'
            s=state()
            del s['meta_context']['overview_tried']
            organization.save_state(VAULT,s)
            try: run(8,error='killed')
            except SystemExit: pass
            assert state()['meta_context']['overview_tried'] and calls==[True]*14
            assert run(9,{'osk_meta':dict(enqueue=[],skip=[root])})['ok']
            assert calls.pop() is False and not totals()
            # Ordinary selection succeeded, yet the failed overview stays an open problem.
            assert [p['work'] for p in growth_ops.status(VAULT)]==[['overview']]
            for at,due in (('2026-09-15T09:59:59+09:00',False),('2026-09-15T10:00:00+09:00',True)):
                with patch.object(core,'now_iso',return_value=at):
                    assert ('overview' in offer())==due
            assert state()['structure_history']==kept
            assert run(15,{'osk_meta':dict(enqueue=[],skip=[],overview_report='Fine as it is.')})['ok']
            assert 'overview_tried' not in state()['meta_context'] and not growth_ops.status(VAULT)
        """)

    def test_one_correction_names_every_problem_in_the_answer(self):
        self.case("""
            ids=known()
            node('News')
            day(8)
            changes(*ids)
            before=state()
            fixed=dict(enqueue=[ids[0]],skip=[root],overview_report='Fine as it is.')
            def run(first,timeout=600):
                told=[]
                organization.save_state(VAULT,before)
                def launch(vault,cmd,text,env,cwd,left,directory):
                    data=json.loads(text.splitlines()[-1])
                    told.append(data.get('rejected'))
                    (directory/'stdout.txt').write_text(json.dumps({'osk_meta':fixed if 'rejected' in data else first}))
                    return None,0,None
                with patch.object(growth,'_launch',launch):
                    result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                      timeout=timeout,daily={'day':activity.today().isoformat(),'kind':'light'})
                return result,told[1:]
            wrong=dict(enqueue=[ids[0],'nowhere',root],skip=[root,ids[1]],common='x'*1501,notebooks={ids[2]:'New'},why='short')
            result,(warning,)=run(wrong)
            assert result['ok'] and [j['cluster_id'] for j in state()['review_queue']]==[ids[0]]
            assert all(t in warning for t in ('overview_report','nowhere',ids[1],ids[2],'1501/1500','why','once')),warning
            assert ids[0] not in warning
            for shape,named in (({k:v for k,v in fixed.items() if k!='skip'},'skip'),(dict(fixed,enqueue='all'),'enqueue'),
                                (dict(fixed,common=None),'common'),(dict(fixed,notebooks={root:1}),'notebooks')):
                result,(warning,)=run(shape)
                assert result['ok'] and 'Give '+named in warning,warning
            result,warnings=run(wrong,timeout=20)
            assert result['error']=='apply.change_rejected' and not warnings
        """)

    def test_the_map_shows_what_changed_although_every_review_ends_with_a_keep(self):
        self.case("""
            ids=known()
            branch,moved=(external(VAULT.root/VAULT.domain/top/name/(name+'.md')) for top,name in (('Science','Part'),('History','Moved')))
            s=state()
            for n,(cid,event) in enumerate(zip(ids,(dict(kind='split',hub_id=ids[0],results=[dict(hub_id=branch,moved_ids=['note'])]),
                    dict(kind='merge',hub_id='retired',target_id=ids[1],moved_ids=[]),
                    dict(kind='reassign',hub_id='elsewhere',target_id=ids[2],moved_ids=['note',moved])))):
                s['structure_history'].append(dict(event,cluster_id=cid,id=str(n),at=f'2026-08-2{n} 10:00 (KST)'))
            organization.save_state(VAULT,s)
            changes(*ids,kind='keep')
            hubs=offer()['overview']['hubs']
            assert [hubs[h]['changed'] for h in (*ids,branch,moved)]==[['split','2026-08-20'],['merge','2026-08-21'],
                ['reassign','2026-08-22'],['split','2026-08-20'],['reassign','2026-08-22']]
            assert all(hubs[c]['kept']==core.now_kst()[:10] for c in ids) and 'kept' not in hubs[branch]
        """)

    def test_a_date_summary_or_an_unusable_hub_id_does_not_stop_the_day(self):
        self.case("""
            import re
            ids=known()
            dated=VAULT.root/VAULT.domain/'Dated'
            cid=external(dated/'Dated.md')
            external(dated/'Part'/'Part.md')
            external(dated/'Part'/'Fact.md')
            for path in (dated/'Dated.md',dated/'Part'/'Part.md'):
                path.write_text(re.sub('(?m)^summary:.*','summary: 2026-08-15',path.read_text(encoding='utf8')),encoding='utf8')
            external(VAULT.root/VAULT.domain/'Handmade'/'Handmade.md','handmade')
            external(VAULT.root/VAULT.domain/'Handmade'/'Lost.md')
            s=state()
            s['last_node_locations'],s['last_hub_clusters']=activity._inventory(graph.Index(VAULT))
            organization.save_state(VAULT,s)
            changes(*ids)
            data=offer()
            row,=data['candidates']
            assert row['cluster_id']==cid and row['summary']==row['children'][0]['summary']=='2026-08-15'
            assert data['overview']['hubs'][cid]['summary']=='2026-08-15' and 'handmade' not in data['overview']['hubs']
            hub_review.prompt(data,meta=True)
            answer(data,skip=[cid])
            day(2)
            assert not offer()
        """)

    def test_a_long_overview_keeps_every_title_before_recent_summaries_and_counts_the_rest(self):
        self.case("""
            import re
            ids=known()
            folder=VAULT.root/VAULT.domain/'Science'
            external(folder/'Third.md')
            for n,name in enumerate(('Science index','Third','Science note'),1):
                text=(folder/(name+'.md')).read_text(encoding='utf8')
                text=re.sub('(?m)^summary:.*',f'summary: About {n}',text)
                (folder/(name+'.md')).write_text(re.sub('(?m)^updated:.*',f'updated: 2099-01-0{n} 10:00 (KST)',text),encoding='utf8')
            changes(*ids)
            def notes(budget):
                with patch.object(activity,'OVERVIEW_BUDGET',budget):
                    hubs=offer()['overview']['hubs']
                return hubs,[n[:2] for n in hubs[ids[0]]['notes']]
            hubs,whole=notes(10**6)
            assert whole==[['Science note','About 3'],['Third','About 2'],['Science index','About 1']]
            bare={h:{**v,'notes':[]} for h,v in hubs.items()}
            titles=sum(len(str([n[0],'',*n[2:]])) for v in hubs.values() for n in v['notes'])
            fixed=len(str(bare))
            hubs,some=notes(fixed+titles+15)
            assert some==[['Science note','About 3'],['Third','About 2'],['Science index','']]
            assert sum(len(v['notes']) for v in hubs.values())==7 and 'unlisted' not in str(hubs)
            hubs,few=notes(fixed+len(str(['Science note','']))+5)
            assert few==[['Science note','']] and hubs[ids[0]]['unlisted']==2
            assert sum(v.get('unlisted',0) for v in hubs.values())==6
        """)

    def test_ordinary_and_initial_candidates_share_one_call_and_only_overview_extras_are_excluded(self):
        self.case("""
            ids=known()
            # One quiet cluster lost its first chance, one is accumulating activity.
            s=state()
            del s['structure_history'][0]
            organization.save_state(VAULT,s)
            node('News')
            day(8)
            external(VAULT.root/VAULT.domain/'Music'/'New piece.md')
            changes(*ids)
            for cid in (root,ids[2]):
                activity._replace_memo(activity._memo_path(VAULT,cid),'Memo of '+cid)
            data=offer()
            assert {c['cluster_id'] for c in data['candidates']}=={root,ids[0]}
            assert data['notebooks']=={root:'Memo of '+root,ids[0]:''}
            assert [h for h,v in data['overview']['hubs'].items() if 'notebook' in v]==[ids[2]]
            rejected(lambda:answer(data,skip=[ids[2]]))
            answer(data,enqueue=[ids[0],ids[2]],skip=[root])
            first,extra=state()['review_queue']
            assert not first.get('from_overview') and extra['from_overview']
            assert not totals() and totals(ids[1]) and not offer()
        """)

    def test_daily_overview_keeps_origin_and_report_out_of_worker_and_ledger(self):
        self.case("""
            from osk import growth_ledger
            ids=known()
            node('Activity')
            changes(*ids)
            day(8)
            calls,served=[],[]
            private=growth.adapters.claude.private_argv
            def argv(command,*,tools):
                served.append(tools)
                return private(command,tools=tools)
            def worker(vault,cmd,text,env,cwd,left,directory):
                data=json.loads(text.splitlines()[-1])
                assert not any(k in text for k in ('from_overview','history_size','score'))
                role=env[hub_review.ENV]
                calls.append(role)
                if role==hub_review.META:
                    reply={'osk_meta':dict(enqueue=[],skip=[c['cluster_id'] for c in data['candidates']])}
                elif role==hub_review.OVERVIEW:
                    assert data['overview']['hubs'][root]['created']==1
                    assert [c['cluster_id'] for c in data['candidates']]==[root]
                    reply={'osk_meta':dict(overview_report='PRIVATE REPORT',enqueue=[ids[0]],skip=[root])}
                else:
                    assert 'PRIVATE REPORT' not in text and 'overview' not in data
                    reply={'osk_organization':dict(keep=[dict(hub_id=ids[0],reason='Current layout works')])}
                (directory/'stdout.txt').write_text(json.dumps(reply))
                return None,0,None
            with patch.object(growth,'_launch',worker), patch.object(growth.adapters.claude,'private_argv',argv):
                for expected in ('meta','organization'):
                    result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                      daily={'day':activity.today().isoformat(),'kind':'light'},capture=False)
                    assert result['ok'] and result['review_role']==expected,result
            assert calls[0]==hub_review.OVERVIEW and len(calls)==2 and served==[True,True]
            assert not totals() and not state()['review_queue']
            node('More activity')
            day(15)
            with patch.object(growth,'_launch',worker), patch.object(growth.adapters.claude,'private_argv',argv):
                assert growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                  daily={'day':activity.today().isoformat(),'kind':'light'})['ok']
            assert calls[2:]==[hub_review.META] and served[2:]==[False]
            ledger=str(growth_ledger.ledger_records(VAULT))
            assert 'PRIVATE REPORT' not in ledger and 'from_overview' not in ledger
        """)

    def test_overview_visibility_notebooks_pause_and_no_trigger_in_prompt(self):
        self.case("""
            ids=known()
            private=VAULT.root/VAULT.person/'User Profile'
            pid=external(private/'User Profile.md')
            law=private/'User Profile-law.md'
            external(law)
            header=law.read_text(encoding='utf8').split('# User Profile-law')[0]
            law.write_text(header+'Active · Profile review'+chr(10),encoding='utf8')
            external(private/'About Me.md')
            external(private/'Permitted observation.md')
            p=private/'Permitted observation.md'
            p.write_text(p.read_text(encoding='utf8')+'PRIVATE BODY',encoding='utf8')
            memos={cid:f'Repeated edits did not help {cid}.' for cid in (root,*ids[1:])}
            for cid,memo in memos.items():
                activity._replace_memo(activity._memo_path(VAULT,cid),memo)
            activity._replace_memo(activity._memo_path(VAULT,None),'General lesson.')
            changes(*ids,reason='PRIVATE HISTORY')
            s=state()
            s['review_queue']=[dict(cluster_id=ids[2],key='busy')]
            organization.save_state(VAULT,s)
            data=offer()
            text=hub_review.prompt(data,meta=True)
            assert data['overview']['hubs'][ids[2]]['queued'] and 'Permitted observation' in text
            assert data['common']=='General lesson.' and 'Repeated edits' not in text
            assert not data['candidates'] and not data['notebooks']
            assert {h:v['notebook'] for h,v in data['overview']['hubs'].items() if 'notebook' in v}=={
                cid:len(memo) for cid,memo in memos.items()}
            assert data['overview']['hubs'][pid]['notes'][0][1]==contract.parse(p).meta['summary']
            assert not any(t in text for t in ('About Me','Profile-law','PRIVATE BODY','PRIVATE HISTORY',
                       'from_overview','history_size','168 hours','threshold','three clusters','7 days'))
            law.write_text(header+'Stopped'+chr(10),encoding='utf8')
            rejected(lambda:answer(data,[pid]))
            revised=offer()
            assert pid not in revised['overview']['hubs']
            answer(revised)
            assert all(activity._read_memo(activity._memo_path(VAULT,cid))==memo for cid,memo in memos.items())
        """)

    def test_a_confirmed_normal_split_counts_once_even_when_proposed_before_an_overview(self):
        self.case("""
            ids=known()
            item=node('News')
            node('Other topic')
            day(8)
            answer(offer(),enqueue=[root])
            job,=state()['review_queue']
            view=hub_review.brief(VAULT,job)
            proposal=dict(kind='split',hub_id=root,reason='One topic',results=[dict(
                title='Press',summary='Reports',reason='Common source',moved_ids=[item['id']])])
            pending=hub_review.submit(VAULT,job,view,dict(change=proposal),model='fixture')
            changes(*ids[:2])
            assert not offer()
            changes(ids[2])
            answer(offer())
            done=dict(confirm=pending['pending']['id'],assessment='Works',keep=[dict(hub_id=root,reason='OK')])
            hub_review.submit(VAULT,job,pending,done,model='fixture')
            event=state()['structure_history'][-2]
            assert event['cluster_id']==root and not event.get('from_overview')
            assert core.sha256_file(graph.Index(VAULT).by_id[item['id']][0])==item['new_hash']
            assert contract.parse(home/'W1.md').wikilinks().count('Press')==1
            changes(*ids[:2])
            with patch.object(core,'now_iso',return_value='2099-01-01T00:00:00+09:00'):
                assert 'overview' in offer()
        """)


class HubActivityTests(OrganizationCase):
    def case(self, code, *, installed=True):
        setup = "activity.install(VAULT, first=True)\n" if installed else ""
        super().case(ACTIVITY + setup + textwrap.dedent(code))

    def test_local_events_are_not_a_net_difference(self):
        self.case("""
            observe()
            item = node('temporary')
            assert totals() == {'2026-09-01': 1}
            nid = item['id']
            assert state()['last_node_locations'][nid] == root
            rejected(lambda: write.create_node(VAULT, 'temporary', 'same', 'same', 'gpt-6-astra', space='00_Scope/W1'))
            rejected(lambda: node_moves.delete_node(VAULT, 'temporary', 'stale'))
            assert totals() == {'2026-09-01': 1}
            node_moves.delete_node(VAULT, 'temporary', item['new_hash'])
            observe()
            assert totals() == {'2026-09-01': 2} and nid not in state()['last_node_locations']
        """)

    def test_first_inventory_and_read_only_queries(self):
        self.case("""
            old = external(home/'existing.md')
            node('before baseline')
            assert 'last_node_locations' not in state()
            observe()
            assert totals() == {'2026-09-01': 1}
            before = state()
            assert before['last_node_locations'][old] == root
            for n in range(49):
                external(home/f'remote {n}.md')
            from osk import growth_plan, growth_status
            growth_plan.plan(VAULT)
            growth_status._organization(VAULT, growth_plan.node_index(VAULT))
            assert state() == before
            day(2)
            assert observe() == []
            assert totals() == {'2026-09-01': 1, '2026-09-02': 49}
            day(3)
            candidate, = observe()
            assert candidate['hub_id'] == root == candidate['cluster_id']
            assert candidate['through'] == '2026-09-02' and 'score' not in candidate
            assert totals() == {'2026-09-01': 1, '2026-09-02': 49}
        """, installed=False)

    def test_external_changes_and_failed_inventory(self):
        self.case("""
            observe()
            nid = external(home/'unseen.md')
            node_moves.delete_node(VAULT, 'unseen', core.sha256_file(home/'unseen.md'))
            assert totals() == {'2026-09-01': 2}
            old = external(home/'pulled.md')
            observe()
            before = state()
            external(home/'copy.md', old)
            rejected(observe)
            assert state() == before
            (home/'copy.md').unlink()
            (home/'pulled.md').rename(home/'renamed.md')
            observe()
            assert state() == before
            (home/'renamed.md').unlink()
            day(2)
            observe()
            assert totals() == {'2026-09-01': 3, '2026-09-02': 1}
        """)

    def test_frontmatter_plain_markdown_allows_other_activity_and_wiring_but_broken_yaml_stops_it(self):
        self.case(r"""
            from osk import growth_plan
            observe()
            p=home/'Plain.md'
            p.write_text(long('unregistered [[future note]]'),encoding='utf8')
            external(home/'Other.md')
            observe()
            assert sum(totals().values())==1 and '' not in state()['last_node_locations']
            job=organization.snapshot(VAULT,'W1',growth_plan.node_index(VAULT))
            assert any(n['name']=='Plain' for n in job['nodes'])
            assert 'Plain' in job['clusters'][0]['missing_links'] and not any(not u['id'] for u in job['units'])
            wire('W1','Plain')
            wire('W1','Other')
            finish_review('W1','verified')
            p.write_bytes(b'---\nunclosed')
            rejected(observe)
            rejected(lambda:organization.plan(VAULT,'W1'))
        """)

    def test_note_without_an_id_is_untracked_and_does_not_stop_the_day(self):
        self.case("""
            from osk import growth
            from unittest.mock import patch
            import re
            observe()
            p=home/'Hand note.md'
            external(p)
            whole=p.read_text(encoding='utf8')
            p.write_text(re.sub('(?m)^id:.*\\n','',whole),encoding='utf8')
            assert not graph.Index(VAULT).node(p).id
            observe()
            assert not totals() and '' not in state()['last_node_locations']
            def launch(vault,command,text,env,cwd,timeout,directory):
                assert 'Hand note' in text
                (directory/'stdout.txt').write_text('{}')
                return None,0,None
            with patch.object(growth,'_launch',side_effect=launch) as agent:
                growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,limit=1,
                           daily={'day':'2026-09-01','kind':'light'})
            assert agent.call_count==1, 'The missing listing still needs repair'
            p.write_text(whole,encoding='utf8')
            observe()
            assert totals()=={'2026-09-01':1}
            q=home/'Draft.md'
            external(q)
            q.write_text(re.sub('(?m)^id:.*\\n','',q.read_text(encoding='utf8')),encoding='utf8')
            assert node_moves.delete_node(VAULT,'Draft',core.sha256_file(q))['ok']
            assert totals()=={'2026-09-01':1} and '' not in state()['last_node_locations']
        """)

    def test_deep_hubs_role_changes_and_transit(self):
        self.case("""
            folder = home/'implementation'/'engine'
            mid = external(folder.parent/'implementation.md')
            deep = external(folder/'engine.md')
            transit = VAULT.root/VAULT.scope/'Workbench'/'transit'/'passing.md'
            passing = external(transit)
            observe()
            assert state()['last_node_locations'][passing] is None
            node_moves.move_node(VAULT,'passing','00_Scope/W1')
            observe()
            assert not totals()
            x = write.create_node(VAULT,'detail','detail','A detail','gpt-6-astra',
                                  space='00_Scope/W1/implementation/engine')
            assert totals(deep) == {'2026-09-01': 1} and not totals(mid) and not totals()
            day(7)
            assert not observe()
            day(8)
            row, = observe()
            assert row['hub_id'] == deep and row['cluster_id'] == root and row['through'] == '2026-09-07'
            (folder/'detail.md').rename(home/'detail.md')
            observe()
            assert state()['last_node_locations'][x['id']] == root
            assert not totals() and totals(deep) == {'2026-09-01': 1}
            (folder/'engine.md').rename(home/'old engine.md')
            observe()
            assert not totals() and not totals(deep)
        """)

    def test_kst_threshold_repeated_receipt_and_queue_boundary(self):
        self.case("""
            from unittest.mock import patch
            from datetime import timezone
            # UTC 15:00 is the beginning of the next KST day.
            activity.today = real_today
            with patch.object(activity,'datetime', wraps=datetime) as clock:
                clock.now.side_effect = lambda tz: datetime(2026,9,1,14,59,tzinfo=timezone.utc).astimezone(tz)
                activity.install(VAULT,first=False)
                for i in range(49):
                    external(home/f'editor {i}.md')
                assert not observe()
                clock.now.side_effect = lambda tz: datetime(2026,9,1,15,tzinfo=timezone.utc).astimezone(tz)
                with patch.object(organization,'save_state',side_effect=AssertionError('redundant write')):
                    row, = observe()
                assert totals() == {'2026-09-01': 49} and row['through']=='2026-09-01'
                activity.select(VAULT,[row],enqueue=[root],skip=[])
                rejected(lambda: activity.select(VAULT,[row],enqueue=[root],skip=[]))
                assert len(state()['review_queue']) == 1
        """)

    def test_real_planning_records_external_changes_but_preview_never_does(self):
        self.case("""
            from osk import growth, growth_plan, growth_status
            external(home/'before setup.md')
            activity.install(VAULT,first=True)
            external(home/'after setup.md')
            activity.install(VAULT,first=False)
            assert not totals()
            growth_plan.plan(VAULT)
            assert not totals()
            result = growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                invocation='scheduled',capture=False)
            assert totals() == {'2026-09-01':1}, result
            day(8)
            before = state()
            report = growth_status._organization(VAULT, growth_plan.node_index(VAULT))
            assert report['candidate_hubs'] == 1 and report['queued_clusters'] == 0, report
            assert before == state()
            assert 'after setup' not in json.dumps(report)
        """, installed=False)

    def test_multiple_spaces_and_queue_isolation(self):
        self.case("""
            from osk import person_review
            d = VAULT.root/VAULT.domain/'Science'
            domain = external(d/'Science.md')
            p = VAULT.root/VAULT.person/'User Profile'
            person = external(p/'User Profile.md')
            law = p/'User Profile-law.md'
            external(law)
            law.write_text(law.read_text(encoding='utf8').split('# User Profile-law')[0]
                           + 'Active · Profile review' + chr(10), encoding='utf8')
            assert person_review.active_profile(VAULT)
            observe()
            external(p/'About Me.md')
            external(p/'About Me (osk).md')
            external(p/'observation.md')
            external(d/'data.md')
            node('project')
            observe()
            assert totals(person) == totals(domain) == totals() == {'2026-09-01':1}, state()
            day(8)
            offers = observe()
            assert {o['cluster_id'] for o in offers} == {root,domain,person}
            activity.select(VAULT,offers,enqueue=[domain,person],skip=[])
            assert [x['cluster_id'] for x in state()['review_queue']] == [domain,person]
            assert totals() and not totals(domain) and not totals(person)
            assert [x['hub_id'] for x in observe()] == [root]
            from osk import hub_review
            job = state()['review_queue'][1]
            brief = hub_review.brief(VAULT, job)
            assert brief['tree'][0]['hub_id'] == person
            assert 'observation' in str(brief) and 'About Me' not in str(brief) and '-law' not in str(brief)
            idx = graph.Index(VAULT)
            rejected(lambda: hub_review.read_context(idx,job['key'],p/'About Me.md'))
            rejected(lambda: hub_review.read_context(idx,job['key'],d/'data.md'))
            body = law.read_text(encoding='utf8')
            law.write_text(body.replace('Active · Profile review','Stopped'),encoding='utf8')
            rejected(lambda: hub_review.brief(VAULT,job))
            rejected(lambda: hub_review.read_context(idx,job['key'],p/'observation.md'))
            rejected(lambda: hub_review.submit(VAULT,job,brief,{'keep':[{'hub_id':person,'reason':'stop'}]},model='test'))
            assert state()['review_queue'][1] == job
            law.write_text(body,encoding='utf8')
            external(p/'another observation.md')
            external(d/'more data.md')
            node('still outside')
            observe()
            assert totals()['2026-09-08'] == 1 and not totals(domain) and not totals(person)
        """)

    def test_failed_counter_save_does_not_turn_a_committed_write_into_a_retry(self):
        self.case("""
            from unittest.mock import patch
            observe()
            with patch.object(organization,'save_state',side_effect=OSError('storage full')):
                item = node('committed')
            assert item['ok'] and 'activity_warning' in item
            assert not totals()
            observe()
            observe()
            assert totals() == {'2026-09-01':1}
            with patch.object(node_moves,'_to_trash',side_effect=OSError('cannot remove')):
                try:
                    node_moves.delete_node(VAULT, 'committed', item['new_hash'])
                except OSError:
                    pass
                else:
                    raise AssertionError('expected failure')
            assert (home/'committed.md').is_file()
            assert state()['last_node_locations'][item['id']] == root
            observe()
            assert totals() == {'2026-09-01':1}
        """)

    def test_rejected_work_is_observed_as_a_disappearance(self):
        self.case("""
            from osk import approval_acts, approvals, region_tree
            observe()
            reg = '00_Scope/W1'
            approval_acts.protect(VAULT, reg, 'Fixture')
            note = node('provisional')
            approval_acts.revert(VAULT,reg,approvals.approved_hash(VAULT,reg),
                                 region_tree.working_tree_hash(VAULT,reg),'Fixture')
            assert totals() == {'2026-09-01':1}
            observe()
            observe()
            assert totals() == {'2026-09-01':2}
            assert note['id'] not in state()['last_node_locations']
        """)

    def test_meta_input_shows_recent_titles_but_not_notes_or_unrelated_history(self):
        self.case("""
            folder = home/'branch'
            hid = external(folder/'branch.md')
            external(folder/'private topic.md')
            observe()
            for name in ('old note', 'first', 'second'):
                p = home/(name+'.md')
                external(p)
                stamp = '2026-08-31' if name=='old note' else '2026-09-01'
                p.write_text(p.read_text(encoding='utf8').replace('2026-08-01', stamp)
                             .replace('260801-',stamp.replace('-','')[2:]+'-')+'PRIVATE BODY',encoding='utf8')
            observe()
            (home/'old note.md').unlink()
            observe()
            day(5)
            offered = activity.meta_input(VAULT, title_budget=6)['candidates']
            row, = offered
            assert row['hub_id'] == root and row['cluster_id'] == root
            assert row['created'] == 3 and row['deleted'] == 1
            assert row['direct_count'] == 2 and row['recent_count'] == 2
            assert len(row['recent_titles']) == 1
            assert row['children'][0]['name'] == 'branch'
            data = json.dumps(row)
            assert all(x not in data for x in ('PRIVATE BODY','private topic','old note','structure_history'))
            activity.select(VAULT,offered,enqueue=[root],skip=[])
            assert set(state()['review_queue'][0]) == {'cluster_id','key'}
            assert not activity.meta_input(VAULT, title_budget=6)
        """)

    def test_score_is_cumulative_for_finished_days_only(self):
        self.case("""
            hist = {'2026-09-01': 1, '2026-09-02': 3, '2026-09-05': 90}
            assert activity.score(hist, date(2026,9,1)) == 1
            assert activity.score(hist, date(2026,9,4)) == 7
            assert activity.score({'2026-09-02': 49}, date(2026,9,1)) == 0
            assert activity.score({'2026-09-02': 49}, date(2026,9,2)) == 7
            assert activity.score({'2026-09-01': 1}, date(2026,9,30)) == 30
        """)

    def test_meta_skip_enqueue_and_complete_boundaries(self):
        self.case("""
            sub = home/'branch'
            hub = external(sub/'branch.md')
            observe()
            node('old')
            day(8)
            offered = observe()
            fresh = node('fresh')
            external(sub/'sibling.md')
            observe()
            activity.select(VAULT, offered, enqueue=[], skip=[root])
            assert totals() == totals(hub) == {'2026-09-08': 1}
            day(15)
            offered = observe()
            assert {item['hub_id'] for item in offered} == {root,hub}
            rejected(lambda: activity.select(VAULT, offered, enqueue=[root], skip=[root]))
            activity.select(VAULT, offered, enqueue=[root], skip=[])
            entry, = state()['review_queue']
            assert set(entry) == {'cluster_id','key'} and entry['cluster_id'] == root
            node('while queued')
            external(sub/'while waiting.md')
            assert not totals() and not totals(hub)
            from osk import hub_review
            offered_tree = hub_review.brief(VAULT, entry)
            def complete():
                hub_review.submit(VAULT,entry,offered_tree,{'keep':[{'hub_id':root,'reason':'distinct topics'}]},model='test')
            external(home/'duplicate.md', fresh['id'])
            rejected(complete)
            assert state()['review_queue'] == [entry]
            (home/'duplicate.md').unlink()
            complete()
            assert observe() == [] and not state()['review_queue']
            assert not totals() and not totals(hub)
            node('after')
            assert totals() == {'2026-09-15': 1}
            day(22)
            activity.select(VAULT, observe(), enqueue=[root], skip=[])
            assert state()['review_queue'][0]['key'] != entry['key']
            rejected(complete)
            assert len(state()['review_queue']) == 1
        """)


    def test_meta_rewrites_common_and_one_notebook_per_presented_root(self):
        self.case("""
            from osk import hub_review
            folder = home/'Build'
            child = external(folder/'Build.md')
            other = external(VAULT.root/VAULT.domain/'Science'/'Science.md')
            observe()
            node('one')
            external(folder/'code.md')
            external(VAULT.root/VAULT.domain/'Science'/'data.md')
            observe()
            day(8)
            offer = activity.meta_input(VAULT)
            assert {c['hub_id'] for c in offer['candidates']} == {root,child,other}
            assert offer['common']=='' and offer['notebooks']=={root:'',other:''}
            decision = dict(enqueue=[],skip=[root,other],common='일'*1500,
                            notebooks={root:'가'*800,other:'PRIVATE_OTHER'})
            before = state()
            for invalid in (dict(decision,reason='do this'), dict(decision,skip=[root,root]),
                            dict(decision,notebooks={child:'wrong boundary'}), dict(decision,skip=[{}]),
                            dict(decision,common=None),dict(decision,notebooks={root:None}),
                            dict(decision,notebooks={root:'나'*801}),dict(decision,common='글'*1501)):
                rejected(lambda: hub_review.apply_selection(VAULT,offer,invalid))
                assert state() == before
                assert activity.meta_input(VAULT)==offer
            hub_review.apply_selection(VAULT,offer,decision)
            assert not totals() and not activity.meta_input(VAULT)
            mem = VAULT.root/'.osk'/'meta'
            common = mem/'.metacontext.md'
            note = mem/('.'+root+'.md')
            assert common.read_text(encoding='utf8') == decision['common']
            assert note.read_text(encoding='utf8') == decision['notebooks'][root]
            external(folder/'more.md')
            observe()
            day(15)
            later = activity.meta_input(VAULT)
            candidate,=later['candidates']
            assert candidate['hub_id']==child and 'previous' not in candidate and 'previous_review' not in candidate
            assert later['common']=='일'*1500 and later['notebooks']=={root:'가'*800}
            assert 'PRIVATE_OTHER' not in str(later) and 'PRIVATE_OTHER' not in str(state())
            rejected(lambda:hub_review.apply_selection(VAULT,later,dict(enqueue=[],skip=[],notebooks={other:'bad'})))
            assert activity.meta_input(VAULT)==later
            # A valid reply rewrites even the memos of undecided clusters.
            hub_review.apply_selection(VAULT,later,dict(enqueue=[],skip=[],common='일'*1500,notebooks={root:'updated'}))
            current=activity.meta_input(VAULT)
            assert current['common']==later['common'] and current['notebooks']=={root:'updated'}
            assert current['candidates']==later['candidates']
            hub_review.apply_selection(VAULT,current,dict(enqueue=[],skip=[]))
            assert not common.exists() and not note.exists()
            assert (mem/('.'+other+'.md')).read_text(encoding='utf8')=='PRIVATE_OTHER'
            cleared=activity.meta_input(VAULT)
            assert cleared['common']=='' and cleared['notebooks']=={root:''}
        """)

    def test_legacy_hub_memo_becomes_a_dot_file_before_read_and_stays_erased_when_omitted(self):
        self.case("""
            from osk import hub_review
            observe()
            node('New')
            day(8)
            mem=VAULT.root/'.osk'/'meta'
            mem.mkdir(parents=True,exist_ok=True)
            old=mem/(root+'.md')
            current=mem/('.'+root+'.md')
            original='Past review'.encode()+bytes([13,10])
            old.write_bytes(original)
            other=mem/'unrelated.md'
            other.write_text('Unrelated',encoding='utf8')
            data=activity.meta_input(VAULT)
            assert 'Past review' in data['notebooks'][root] and not old.exists()
            assert current.read_bytes()==original and other.is_file()
            assert not placement.is_node_home(placement.space_of(VAULT,current))
            hub_review.apply_selection(VAULT,data,dict(enqueue=[],skip=[]))
            assert not current.exists() and activity.meta_input(VAULT)['notebooks']=={root:''}
        """)

    def test_meta_state_write_failure_restores_replaced_and_omitted_memos(self):
        self.case("""
            from unittest.mock import patch
            from osk import hub_review
            observe()
            node('one')
            day(8)
            offer=activity.meta_input(VAULT)
            hub_review.apply_selection(VAULT,offer,dict(enqueue=[],skip=[],common='before',notebooks={root:'same'}))
            before=activity.meta_input(VAULT)
            original=state()
            with patch.object(organization,'save_state',side_effect=organization.StateWriteError('failed')):
                try:
                    hub_review.apply_selection(VAULT,before,dict(enqueue=[root],skip=[],common='after'))
                except organization.StateWriteError:
                    pass
                else:
                    raise AssertionError('selection did not attempt to save')
            assert state()==original and activity.meta_input(VAULT)==before
            broken=chr(0xD83D)   # Half of a surrogate pair. JSON can carry it and UTF-8 cannot.
            rejected(lambda:hub_review.apply_selection(VAULT,before,dict(enqueue=[root],skip=[],common='after',
                                                                         notebooks={root:broken})))
            assert state()==original and activity.meta_input(VAULT)==before
        """)

    def test_meta_overflow_gets_one_private_revision_before_selection(self):
        self.case("""
            from osk import growth, growth_ledger, hub_review
            from unittest.mock import patch
            observe()
            node('one')
            day(8)
            offer=activity.meta_input(VAULT)
            hub_review.apply_selection(VAULT,offer,dict(enqueue=[],skip=[],common='private original',
                                                        notebooks={root:'retained'}))
            prior=activity.meta_input(VAULT)
            before=state()
            large=dict(enqueue=[root],skip=[],common='가'*1501,notebooks={root:'나'*801})
            fixed=dict(enqueue=[root],skip=[],common='short general',notebooks={root:'short trend'})
            def run(*answers):
                seen=[]
                def worker(vault,cmd,text,env,cwd,seconds,directory):
                    assert env[hub_review.ENV]=='meta'
                    data=json.loads(text.splitlines()[-1])
                    assert state()==before and activity.meta_input(VAULT)==prior
                    if not seen:
                        assert data==prior and '1500' in text and '800' in text
                        assert 'unchanged' in text and 'omit' in text.lower()
                    else:
                        assert data['proposal']==large
                        for token in ('1501','1500',root,'801','800','forget','summarize'):
                            assert token in data['rejected'].lower(),token
                    (directory/'stdout.txt').write_text(json.dumps({'osk_meta':answers[len(seen)]}))
                    seen.append(1)
                    return None,0,None
                with patch.object(growth,'_launch',worker):
                    result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                      daily={'day':activity.today().isoformat(),'kind':'light'},capture=False)
                assert len(seen)==len(answers)
                return result
            assert not run([])['ok']
            assert not run(large,{'enqueue':[]})['ok']
            assert not run(large,large)['ok']
            assert activity.meta_input(VAULT)==prior and state()==before
            assert run(large,fixed)['ok']
            job,=state()['review_queue']
            assert job['cluster_id']==root and not totals()
            mem=VAULT.root/'.osk'/'meta'
            assert (mem/'.metacontext.md').read_text(encoding='utf8')=='short general'
            assert (mem/('.'+root+'.md')).read_text(encoding='utf8')=='short trend'
            ledger=str(growth_ledger.ledger_records(VAULT))
            assert all(x not in ledger for x in ('private original','short trend','가'*8,'나'*8))
        """)

    def test_assigned_history_is_projected_by_hub_and_revoked_on_completion(self):
        self.case("""
            import os
            from osk import hub_review
            branch = home/'branch'
            hid = external(branch/'branch.md')
            other = external(home/'other'/'other.md')
            leaf = external(branch/'note.md')
            observe()
            node('seed')
            day(8)
            activity.select(VAULT,observe(),enqueue=[root],skip=[])
            job, = state()['review_queue']
            s = state()
            s['structure_history'] = [
                {'id':'D1','hub_id':root,'kind':'split','reason':'whole decision',
                 'results':[{'hub_id':hid,'reason':'one branch','moved_ids':[leaf]},
                            {'hub_id':other,'reason':'sibling reason','moved_ids':[]}]},
                {'id':'D2','hub_id':hid,'kind':'keep','reason':'only in child'}]
            organization.save_state(VAULT,s)
            brief = hub_review.brief(VAULT,job)
            assert [row['id'] for row in brief['structure_history']] == ['D1']
            assert 'only in child' not in json.dumps(brief)
            assert all(n in json.dumps(brief) for n in (leaf, 'note', 'seed', other))
            os.environ.update(OSK_GROWTH_WORKER='1', OSK_HUB_REVIEW=job['key'])
            import mcp_server as server
            assert [tool['name'] for tool in server.published_tools()] == ['read_node']
            read = server.read_node(hid)
            history = read['structure_history']
            assert [row['id'] for row in history] == ['D1','D2']
            assert 'one branch' in str(history) and 'only in child' in str(history)
            assert 'sibling reason' not in str(history) and 'whole decision' not in str(history)
            assert 'structure_history' not in server.read_node(leaf)
            assert 'error' in server.read_node('W2')
            for invalid in ([], [{'hub_id':hid,'reason':'child only'}],
                            [{'hub_id':leaf,'reason':'not a hub'}], [{'hub_id':root,'reason':' '}],
                            [{'hub_id':root,'reason':'one'}, {'hub_id':root,'reason':'duplicate'}]):
                rejected(lambda: hub_review.submit(VAULT,job,brief,{'keep':invalid},model='model-a'))
            assert state()['review_queue'] == [job]
            hub_review.submit(VAULT,job,brief,{'keep':[{'hub_id':root,'reason':'separate topics',
                              'question':'same readers?'}]},model='model-a')
            last = state()['structure_history'][-1]
            assert last['model']=='model-a' and last['question']=='same readers?' and last['at']
            assert not state()['review_queue'] and 'error' in server.read_node(hid)
            rejected(lambda: hub_review.submit(VAULT,job,brief,{'keep':[{'hub_id':root,'reason':'replayed'}]},
                                               model='model-a'))
            assert len(state()['structure_history']) == 3
            os.environ.pop('OSK_HUB_REVIEW')
            import importlib
            importlib.reload(server)
            plain = server.read_node(hid)
            assert 'structure_history' not in plain
            assert plain['body']==read['body'] and plain['hash']==read['hash']
        """)

    def test_daily_selection_and_organization_use_independent_workers(self):
        self.case("""
            import textwrap
            from unittest.mock import patch
            from osk import growth_daily, growth_ledger, growth_status
            observe()
            node('all titles shown')
            day(8)
            worker = textwrap.dedent('''
                import json,os,sys
                import mcp_server
                data=json.loads(sys.stdin.read().splitlines()[-1])
                if os.environ['OSK_HUB_REVIEW']=='meta':
                    assert not mcp_server.published_tools()
                    assert len(data['candidates'])==1 and 'structure_history' not in str(data)
                    candidate=data['candidates'][0]
                    print(json.dumps({'osk_meta':{'enqueue':[candidate['cluster_id']],'skip':[],
                            'common':'META_PRIVATE','notebooks':{candidate['cluster_id']:'META_PRIVATE'}}}))
                else:
                    assert [t['name'] for t in mcp_server.published_tools()]==['read_node']
                    assert 'all titles shown' in str(data)
                    assert all(k not in str(data) for k in ('recent_titles','score','META_PRIVATE','through','created'))
                    result = {'osk_organization':{'keep':[{'hub_id':data['hub_id'],'reason':'KEPT_PRIVATE'}]}}
                    print(json.dumps({'type':'assistant','message':{'model':'responding-model'}}))
                    print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':json.dumps(result)}))
            ''')
            with (patch.object(organization,'pending',return_value=[]),
                  patch.dict(growth_daily.QUEUES,light=('organization_jobs',))):
                result = growth_daily.daily(VAULT,[[sys.executable,'-c',worker,'--model','alias']],invocation='manual')
            assert result['ok'] and result['done']['light']==2,result
            runs = [row for row in growth_ledger.ledger_records(VAULT) if row['kind']=='run']
            assert [r['review_role'] for r in runs] == ['meta','organization']
            assert all(r['ok'] and r['selected']==1 for r in runs) and not state()['review_queue']
            assert state()['structure_history'][-1]['model']=='responding-model'
            assert state()['structure_history'][-1]['reason']=='KEPT_PRIVATE'
            ledger = growth_ledger.ledger_records(VAULT)
            excluded,_,_ = growth_daily._spent_today(ledger,result['day'])
            assert 'meta' in excluded
            log = str(ledger)
            from datetime import timedelta
            report = growth_status.report(VAULT,until=(datetime.now(core.KST)+timedelta(minutes=1)).isoformat())
            assert [r['review_role'] for r in report['runs']['items']]==['meta','organization']
            assert 'META_PRIVATE' not in log+str(report) and 'KEPT_PRIVATE' not in log+str(report)
            assert not list((VAULT.root/'.osk/growth/runs').glob('*'))
        """)

    def test_failed_meta_does_not_block_waiting_clusters_or_leak_the_answer(self):
        self.case("""
            from osk import growth, growth_daily, growth_ledger
            domain = external(VAULT.root/VAULT.domain/'Science'/'Science.md')
            observe()
            external(VAULT.root/VAULT.domain/'Science'/'data.md')
            node('one')
            observe()
            day(8)
            activity.select(VAULT,observe(),enqueue=[domain],skip=[])
            waiting, = state()['review_queue']
            args = dict(queues=['organization_jobs'],capture=False,limit=1,
                        daily={'day':'2026-09-08','kind':'light'})
            from unittest.mock import patch
            with patch('osk.worker_usage.limited',return_value=True):
                refused = growth.run(VAULT,[sys.executable,'-c','raise SystemExit(1)'],**args)
            assert refused['state']=='limited'
            args['exclude'],done,_ = growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
            assert not args['exclude'] and not done['light']
            failed = growth.run(VAULT,[sys.executable,'-c',"print('SECRET invalid packet')"],**args)
            assert not failed['ok'] and failed['review_role']=='meta',failed
            assert 'SECRET' not in str(growth_ledger.ledger_records(VAULT))
            assert totals() and state()['review_queue']==[waiting]
            errors = []
            assert growth_daily._after_batch('light',failed,{'light':0},set(),{},errors) is None
            assert errors
            args['exclude'],_,_ = growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
            packet = {'osk_organization':{'keep':[{'hub_id':domain,'reason':'distinct entrances'}]}}
            done = growth.run(VAULT,[sys.executable,'-c','print('+repr(json.dumps(packet))+')'],**args)
            assert done['ok'] and done['progress']['made']==[waiting['key']],done
            assert totals() and not state()['review_queue']
        """)

    def test_timeout_and_unconfirmed_changes_rotate_and_survive_daily_restart(self):
        self.case("""
            from osk import growth, growth_daily, growth_ledger
            from unittest.mock import patch
            d = VAULT.root/VAULT.domain
            second, third = [external(d/name/(name+'.md')) for name in ('Science','Tools')]
            observe()
            node('one')
            for name in ('Science','Tools'):
                external(d/name/(name+' data.md'))
                wire(name,name+' data')
            observe()
            day(8)
            activity.select(VAULT,observe(),enqueue=[root,second,third],skip=[])
            a,b,c = state()['review_queue']
            def run(worker):
                excluded,_,_ = growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
                return growth.run(VAULT,[sys.executable,'-c',worker],queues=['organization_jobs'],
                                  daily={'day':'2026-09-08','kind':'light'},capture=False,limit=1,exclude=excluded)
            def timed_out(vault,command,text,env,cwd,timeout,directory):
                (directory/'stdout.txt').touch()
                return 'worker timed out',-1,None
            with patch('osk.worker_usage.limited',return_value=True):
                refused = run('raise SystemExit(1)')
            assert refused['state']=='limited' and state()['review_queue']==[a,b,c]
            with patch.object(growth,'_launch',timed_out):
                slow = run('pass')
            assert state()['review_queue']==[b,c,a] and slow['progress']['none']==[a['key']]
            assert growth_daily._after_batch('light',slow,{'light':0},set(),{},[]) is None
            pending = run("print('"+json.dumps({'osk_organization':{'defer':True}})+"')")
            assert not pending['ok'] and state()['review_queue']==[c,a,b]
            invalid = run("print('"+json.dumps({'osk_organization':{'split':[]}})+"')")
            assert not invalid['ok'] and state()['review_queue']==[a,b,c]
            assert not state().get('structure_history')
            excluded,done,_ = growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
            assert excluded=={a['key'],b['key'],c['key']} and done['light']==3
        """)

    def test_fair_turn_for_repairs(self):
        self.case("""
            from osk import growth, growth_ledger, growth_daily, hub_review
            from unittest.mock import patch
            domain = VAULT.root/VAULT.domain
            names = ('Science','Tools','Methods')
            roots = [external(domain/name/(name+'.md')) for name in names]
            external(VAULT.root/VAULT.scope/'FixMe'/'FixMe.md')
            wire('FixMe','MissingDoc')
            observe()
            for name in names:
                external(domain/name/(name+' data.md'))
                wire(name,name+' data')
            observe()
            day(8)
            activity.select(VAULT,observe(),enqueue=roots,skip=[])
            assert organization.pending(VAULT)[0]['references']
            # Three of the six daily slots go to conversation review. All three clusters defer.
            def batch(vault,command,kind,size,*,until,**args):
                if kind=='scope':
                    return {'kind':'run','ok':True,'state':'complete','selected':1,'manifest':'scope',
                            'returncode':0,'progress':{'made':['scope'],'none':[]}}
                if kind=='recheck':
                    return {'state':'skipped'}
                return growth.run(vault,command,queues=growth_daily.LIGHT,limit=size,**args)
            picked=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                if hub_review.ENV in env:
                    picked.append(json.loads(text.splitlines()[-1])['hub_id'])
                    answer=json.dumps({'osk_organization':{'defer':True}})
                else:
                    plan=[p for p in growth_ledger.ledger_records(VAULT) if p['kind']=='plan'][-1]
                    fix,=plan['organization_jobs']
                    picked.append(fix['scope'])
                    write.update_node(VAULT,'FixMe',old_text='- [[MissingDoc]]',new_text='')
                    organization.review(VAULT,fix['key'],'FixMe','complete','removed broken link',
                                        after=organization.snapshot(VAULT,'FixMe')['snapshot'],checked=[])
                    answer=''
                (directory/'stdout.txt').write_text(answer)
                return None,0,None
            with (patch.object(growth_daily,'_batch',batch),patch.object(growth,'_launch',launch),
                  patch.object(growth_daily,'_week_limit',return_value=({'at':'now','limit':6},False)),
                  patch.object(growth_daily,'_capture_first',return_value=({'captures':[]},[]))):
                result=growth_daily._run_day(VAULT,[[sys.executable,'-c','pass']],invocation='unknown',backlog=False)
            assert result['done']['light']==3 and picked==[roots[0],'FixMe',roots[1]],picked
            assert not organization.pending(VAULT)
            assert [j['cluster_id'] for j in state()['review_queue']]==[roots[2],roots[0],roots[1]]
        """)

    def test_daily_status_accounts_for_local_refusals(self):
        self.case("""
            from osk import growth_ledger,growth_daily
            from datetime import timezone
            now=datetime.now(timezone.utc).isoformat()
            daily={'day':now[:10],'kind':'light'}
            local={'kind':'run','manifest':'local','ok':False,'state':'incomplete','review_role':'organization',
                   'returncode':0,'error':'Invalid or stale review result','selected':1,'at':now,
                   'progress':{'none':['k'],'made':[]}}
            rows=[{'rid':'normal','kind':'plan','daily':daily,'at':now},
                  {'kind':'run','manifest':'normal','ok':True,'returncode':0,'state':'complete','at':now},
                  {'rid':'local','kind':'plan','daily':daily,'at':now},local]
            assert growth_daily._after_batch('light',local,{'light':0},set(),{},[]) is None
            assert growth_ledger.daily_active(VAULT,rows=rows)
            local['state']='fault'
            assert not growth_ledger.daily_active(VAULT,rows=rows)
        """)


CHANGES = """
activity.install(VAULT,first=True)
from osk import hub_review
from unittest.mock import patch
observe()
a,b,c,d = [node(name)['id'] for name in ('Alpha','Beta','Gamma','Delta')]
day(8)
activity.select(VAULT,observe(),enqueue=[root],skip=[])
job, = state()['review_queue']
def run_daily(n, worker):
    from osk import growth
    day(n)
    with patch.object(growth,'_launch',worker):
        return growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                          daily={'day':activity.today().isoformat(),'kind':'light'},capture=False)
def brief():
    return hub_review.brief(VAULT,job)
def submit(before, **packet):
    return hub_review.submit(VAULT,job,before,packet,model='gpt-6-astra')
def cluster_keep(view):
    return [dict(hub_id=view['hub_id'],reason='The remaining titles and branches answer distinct questions')]
def finish_daily(vault,cmd,text,env,cwd,left,directory):
    data=json.loads(text.splitlines()[-1])
    assert not {'pending','rejected','proposal'} & data.keys()
    packet={'keep':cluster_keep(data)}
    (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
    return None,0,None
def confirm(result, **more):
    if not more:
        more['keep']=cluster_keep(result)
    return submit(result,confirm=result['pending']['id'],assessment='Each topic has one usable entrance',**more)
def branch(name,*ids):
    return {'title':name,'summary':name+' topics','reason':'why '+name,'moved_ids':list(ids)}
def split(hid,*branches):
    return {'kind':'split','hub_id':hid,'reason':'distinct reader questions','results':list(branches)}
def transfer(kind,hid,dest,*ids,**opts):
    return dict(kind=kind,hub_id=hid,target_id=dest,reason='one topic',moved_ids=list(ids),**opts)
def lookup(nid):
    return graph.Index(VAULT).by_id[nid][0]
def links(nid):
    return contract.parse(lookup(nid)).wikilinks()
def history():
    return state().get('structure_history',[])
def finished_changes():
    *changes,kept=history()
    assert kept['kind']=='keep' and kept['hub_id']==job['cluster_id']
    return changes
def files():
    return {p.relative_to(home):p.read_bytes() for p in home.rglob('*.md')}
def stop(*names):
    real=node_moves.review_move_locked
    def move(idx,src,target):
        if not names or src.stem in names: raise PermissionError('file in use')
        real(idx,src,target)
    return patch.object(node_moves,'review_move_locked',side_effect=move)
def dropped(reason):
    view=brief()
    assert 'unconfirmed' in view and reason in view['abandoned']['reason'],view.get('abandoned')
    assert not {'moves','edits'} & state()['pending_structure'][job['key']].keys()
    assert 'abandoned' not in brief(), 'Report the cause once'
    return view
"""


PROFILE_CHANGE = r"""
from osk import person_review
folder = VAULT.root / VAULT.person / 'User Profile'
hub = external(folder/'User Profile.md')
law = folder/'User Profile-law.md'
external(law)
law.write_text(law.read_text(encoding='utf8').split('# User Profile-law')[0]
               + 'Active · Profile review\nDo not read, move or modify Restricted, even during organization review.\n',
               encoding='utf8')
observe()
ids = [external(folder/(n+'.md')) for n in ('Restricted','OpenTopic')]
for nid in ids:
    wire('User Profile', lookup(nid).stem)
observe()
day(15)
offer = activity.meta_input(VAULT)
assert person_review.active_profile(VAULT) and hub in {row['cluster_id'] for row in offer['candidates']}
activity.select(VAULT,observe(),enqueue=[hub],skip=[])
job = state()['review_queue'][-1]
"""


class HubChangeTests(OrganizationCase):
    def case(self, code):
        super().case(ACTIVITY + CHANGES + textwrap.dedent(code))

    def profile_case(self, code):
        self.case(PROFILE_CHANGE + textwrap.dedent(code))

    def test_failed_launch_then_one_run_completion_leaves_no_idle_scans(self):
        self.case("""
            from osk import growth_ledger
            def unavailable(vault,cmd,text,env,cwd,seconds,directory):
                (directory/'stdout.txt').touch()
                return 'cannot start',None,None
            first=run_daily(8,unavailable)
            assert first['state']=='unavailable' and 'organization_effort' not in first
            assert state()['review_queue']==[job]
            assert run_daily(9,finish_daily)['ok'] and not state()['review_queue']
            day(10)
            with (patch.object(graph,'Index',side_effect=AssertionError('idle inventory')),
                  patch.object(growth_ledger,'ledger_records',side_effect=AssertionError('idle ledger scan'))):
                assert not activity.meta_input(VAULT)
        """)

    def _finished_review(self, code):
        """A completed review waits for an independent reason to select work."""
        self.case("""
            from osk import growth_ledger
            def idle(n):
                day(n)
                with (patch.object(graph,'Index',side_effect=AssertionError('idle inventory')),
                      patch.object(growth_ledger,'ledger_records',side_effect=AssertionError('idle ledger scan'))):
                    assert not activity.meta_input(VAULT)
            def more_work():
                other=VAULT.root/VAULT.domain/'Other'
                cid=external(other/'Other.md')
                external(other/'New topic.md')
                observe()
                day(18)
                data=activity.meta_input(VAULT)
                assert [row['cluster_id'] for row in data['candidates']]==[cid]
                return data
            def tracked():
                return list(state()['meta_context']['reviews'])
            def later(vault,cmd,text,env,cwd,seconds,directory):
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':{'defer':True}}))
                return None,0,None
            assert run_daily(8,later)['state']=='incomplete' and tracked()==[root]
        """ + code)

    def test_completed_review_waits_for_its_report(self):
        self._finished_review("""
            assert run_daily(9,finish_daily)['ok']
            assert not activity.meta_input(VAULT) and tracked()==[root]
            idle(10)
            report,=more_work()['review_runs']
            assert report['runs'][-1]['complete'] and tracked()==[root]
        """)

    def test_vanished_cluster_leaves_no_idle_scans(self):
        self._finished_review("""
            assert run_daily(9,finish_daily)['ok']
            home=home.rename(VAULT.root/'removed')
            idle(10)
            assert 'review_runs' not in more_work() and not tracked()
        """)

    def test_unrecorded_completion_leaves_no_idle_scans(self):
        self._finished_review("""
            append=core.ledger_append
            def fail(path,row):
                if row.get('kind')=='run': raise PermissionError('ledger in use')
                return append(path,row)
            with patch.object(core,'ledger_append',side_effect=fail):
                try: run_daily(9,finish_daily)
                except PermissionError: pass
                else: raise AssertionError('did not lose the record')
            assert not state()['review_queue'] and tracked()==[root]
            idle(10)
            assert 'review_runs' not in more_work() and not tracked()
        """)

    def test_no_standalone_meta_on_completion_then_use_observation_on_reselection(self):
        self.case("""
            from osk import growth_ledger
            def run(n, *workers):
                calls=iter(workers)
                return run_daily(n,lambda *args: next(calls)(*args))
            def change(vault,cmd,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                assert env[hub_review.ENV]==job['key'] and 'review_runs' not in data
                assert 'PRIVATE_META' not in text
                p=data.get('pending')
                if not p:
                    reply={'change':split(root,branch('Build',a,b))}
                elif p['kind']=='split':
                    reply={'confirm':p['id'],'assessment':'PRIVATE_ASSESS','change':
                           transfer('reassign',root,p['results'][0]['hub_id'],c)}
                elif p['moved_ids']==[c]:
                    reply={'confirm':p['id'],'assessment':'related','change':
                           transfer('reassign',root,p['target_id'],d)}
                else:
                    reply={'confirm':p['id'],'assessment':'related','keep':cluster_keep(data)}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':reply}))
                return None,0,None
            def timeout(vault,cmd,text,env,cwd,seconds,directory):
                (directory/'stdout.txt').write_text(json.dumps({'type':'item.completed','item':
                  {'type':'mcp_tool_call','tool':'read_node','status':'completed','arguments':{'name':'PRIVATE_READ'}}}))
                return 'worker timed out',-1,None
            first=run(8,change,change,timeout)
            assert first['state']=='incomplete' and len(history())==1
            second=run(9,change,timeout)
            assert second['state']=='incomplete' and len(history())==2
            assert not activity.meta_input(VAULT)
            day(10)
            with patch.object(growth_ledger,'ledger_records',side_effect=AssertionError('idle scan')):
                assert not activity.meta_input(VAULT)
            assert run(10,change)['ok'] and not state()['review_queue']
            assert not activity.meta_input(VAULT)  # today's final run is not visible yet
            day(11)
            assert not activity.meta_input(VAULT)
            node('Fresh')
            day(18)
            offer=activity.meta_input(VAULT)
            assert [c['cluster_id'] for c in offer['candidates']]==[root]
            report,=offer['review_runs']
            assert report['cluster_id']==root and len(report['runs'])==2
            assert report['runs'][-1]['complete'] and report['totals']['moved']==4
            assert report['totals']['single_reassign']==2 and report['totals']['timeout']==2
            one,two=first['organization_effort'],report['runs'][0]
            assert (one['calls'],one['split'],one['moved'],one['single_reassign'])==(3,1,2,0)
            assert (two['calls'],two['reassign'],two['moved'],two['single_reassign'])==(2,1,1,1)
            assert one['reads']==two['reads']==1 and one['timeout'] and two['pending']
            assert all(x not in str(report) for x in (job['key'],'Build','PRIVATE_ASSESS',a,b,c,d))
            before=state()
            for bad in ({'skip':[a]},{'enqueue':[root,root]},{'notebooks':{a:'irrelevant'}}):
                rejected(lambda: hub_review.apply_selection(VAULT,offer,{'enqueue':[],'skip':[],**bad}))
            assert state()==before
            def assess(vault,cmd,text,env,cwd,seconds,directory):
                assert env[hub_review.ENV]=='meta' and 'over-review' in text
                assert json.loads(text.splitlines()[-1])==offer
                (directory/'stdout.txt').write_text(json.dumps({'osk_meta':{'enqueue':[],'skip':[root],
                      'common':'shared lesson','notebooks':{root:'PRIVATE_META'}}}))
                return None,0,None
            assert run(18,assess)['review_role']=='meta'
            assert not state()['review_queue'] and not totals() and not activity.meta_input(VAULT)
            ledger=str(growth_ledger.ledger_records(VAULT))
            assert all(x not in ledger for x in ('PRIVATE_META','PRIVATE_ASSESS','PRIVATE_READ','Build'))
            node('More news')
            day(25)
            later=activity.meta_input(VAULT)
            assert 'review_runs' not in later and later['notebooks']=={root:'PRIVATE_META'}
            assert later['common']=='shared lesson'
            guidance=hub_review.prompt(later,meta=True).rsplit(chr(10),1)[0]
            assert 'notebooks' in guidance and 'split' in guidance
            hub_review.apply_selection(VAULT,later,dict(enqueue=[],skip=[root],common=later['common'],
                                                       notebooks=later['notebooks']))
            assert not totals() and not state()['review_queue']
            node('DifferentTopic')
            activity.today=lambda: date(2026,10,2)
            fresh=activity.meta_input(VAULT)
            assert fresh['notebooks']=={root:'PRIVATE_META'}
            hub_review.apply_selection(VAULT,fresh,dict(enqueue=[root],skip=[],notebooks=fresh['notebooks']))
            new,=state()['review_queue']
            assert new['key']!=job['key'] and not activity.meta_input(VAULT)
            assert 'PRIVATE_META' not in str(hub_review.brief(VAULT,new))
            hub_review.postpone(VAULT,new,track=True)
            assert (VAULT.root/'.osk'/'meta'/('.'+root+'.md')).read_text(encoding='utf8')=='PRIVATE_META'
            assert not (VAULT.root/'.osk'/'meta'/'.metacontext.md').exists()
        """)

    def test_late_meta_input_keeps_totals_and_two_recent_runs_and_reads_both_memos(self):
        self.case("""
            from datetime import timedelta
            from osk import growth_ledger
            rows=[]
            first=activity.today()
            for i in range(90):
                ds=(first+timedelta(days=i)).isoformat()
                counts=dict(calls=3,seconds=91.1,reads=20,members=20+i,split=0,merge=0,reassign=2,
                            single_reassign=2,repeated_route=1,moved=2,pending=i<89,timeout=i==5)
                if i==22:
                    counts['budget_pause']=True
                rows.extend([dict(rid=ds,kind='plan',daily={'day':ds}),
                             dict(kind='run',review_role='organization',manifest=ds,ok=i==89,
                                  progress={'made':[job['key']]} if i==89 else {'made':[],'none':[job['key']]},
                                  organization_effort=counts)])
            hub_review.postpone(VAULT,job,track=True)
            view=brief()
            submit(view,keep=cluster_keep(view))
            mem=VAULT.root/'.osk'/'meta'
            mem.mkdir(parents=True,exist_ok=True)
            (mem/'.metacontext.md').write_text('general lesson',encoding='utf8')
            (mem/('.'+root+'.md')).write_text('ongoing pattern',encoding='utf8')
            node('New evidence')
            with (patch.object(activity,'today',return_value=first+timedelta(days=90)),
                  patch.object(growth_ledger,'ledger_records',return_value=rows)):
                offer=activity.meta_input(VAULT)
                report,=offer['review_runs']
                assert [r['members'] for r in report['runs']]==[108,109]
                totals=report['totals']
                assert totals['calls']==270 and totals['reads']==1800 and totals['moved']==180
                assert totals['seconds']==8199 and totals['timeout']==totals['budget_pause']==1
                assert totals['repeated_route']==90 and totals['initial_members']==20
                text=hub_review.prompt(offer,meta=True)
                assert offer['common']=='general lesson' and offer['notebooks']=={root:'ongoing pattern'}
                assert 'recent topics' in text and text.count('ongoing pattern')==1
                assert json.loads(text.splitlines()[-1])['review_runs']==[report]
                hub_review.apply_selection(VAULT,offer,dict(enqueue=[],skip=[root],common=offer['common']))
                assert not activity.meta_input(VAULT)
            assert (mem/'.metacontext.md').read_text(encoding='utf8')=='general lesson' and len(rows)==180
            assert not (mem/('.'+root+'.md')).exists()
        """)

    def test_meta_effort_uses_confirmed_moves_and_counts_only_repeated_single_routes(self):
        self.case("""
            first=submit(brief(),change=split(root,branch('Build',a),branch('Tests',b)))
            dest=first['pending']['results'][0]['hub_id']
            second=confirm(first,change=transfer('reassign',root,dest,c))
            third=confirm(second,change=transfer('reassign',root,dest,d))
            seen={p['pending']['id'] for p in (first,second,third)}
            partial=hub_review.run_counts(state(),job['key'],seen)
            assert partial['split']==1 and partial['moved']==3 and partial['pending']
            assert partial['single_reassign']==1 and not partial['repeated_route']
            confirm(third)
            final=hub_review.run_counts(state(),job['key'],seen)
            assert final['moved']==4 and not final['pending']
            assert final['single_reassign']==2 and final['repeated_route']==1
            last=hub_review.run_counts(state(),job['key'],{third['pending']['id']})
            assert last['moved']==1 and not last['repeated_route']
        """)

    def test_meta_selects_only_new_candidates_alongside_running_reviews(self):
        self.case("""
            from osk import growth
            domain=VAULT.root/VAULT.domain/'Science'
            other=external(domain/'Science.md')
            external(domain/'Data.md')
            wire('Science','Data')
            observe()
            reply=json.dumps({'osk_organization':{'defer':True}})
            for n in (8,9):
                day(n)
                result=growth.run(VAULT,[sys.executable,'-c','print('+repr(reply)+')'],
                                  queues=['organization_jobs'],capture=False,limit=1,
                                  daily={'day':activity.today().isoformat(),'kind':'light'})
                assert result['progress']['none']==[job['key']],result
            day(15)
            offer=activity.meta_input(VAULT)
            candidate,=offer['candidates']
            report,=offer['review_runs']
            assert candidate['cluster_id']==other and report['cluster_id']==root
            assert offer['notebooks']=={root:'',other:''}
            rejected(lambda:hub_review.apply_selection(VAULT,offer,
                     dict(enqueue=[other],skip=[],notebooks={a:'wrong audience'})))
            assert state()['review_queue']==[job] and activity.meta_input(VAULT)==offer
            hub_review.apply_selection(VAULT,offer,dict(enqueue=[other],skip=[],
                                       notebooks={root:'no confirmed changes',other:'other topic'}))
            old,new=state()['review_queue']
            assert old==job and new['cluster_id']==other and not activity.meta_input(VAULT)
            assert 'no confirmed changes' not in str(hub_review.brief(VAULT,new))+str(brief())
            # A completion waits for selection. The next call sees both assignments.
            for n in (16,17):
                day(n)
                for j in (old,new):
                    data=hub_review.brief(VAULT,j)
                    packet={'keep':cluster_keep(data)} if j==new and n==17 else {'defer':True}
                    reply=json.dumps({'osk_organization':packet})
                    result=growth.run(VAULT,[sys.executable,'-c','print('+repr(reply)+')'],
                                      queues=['organization_jobs'],capture=False,limit=1,
                                      daily={'day':activity.today().isoformat(),'kind':'light'})
                    assert (result['progress']['made'] or result['progress']['none'])==[j['key']]
            day(18)
            assert not activity.meta_input(VAULT)
            external(domain/'New topic.md')
            observe()
            day(25)
            final=activity.meta_input(VAULT)
            assert [r['cluster_id'] for r in final['candidates']]==[other]
            assert {r['cluster_id'] for r in final['review_runs']}=={root,other}
            assert final['notebooks']=={root:'no confirmed changes',other:'other topic'}
            hub_review.apply_selection(VAULT,final,dict(enqueue=[],skip=[other],notebooks=final['notebooks']))
            assert state()['review_queue']==[old] and not activity.meta_input(VAULT)
            assert (VAULT.root/'.osk'/'meta'/('.'+root+'.md')).read_text(encoding='utf8')=='no confirmed changes'
        """)

    def test_confirming_a_branch_does_not_finish_the_cluster(self):
        self.case("""
            view=submit(brief(),change=split(root,branch('Build',a,b)))
            branch_id=view['pending']['results'][0]['hub_id']
            checked=dict(confirm=view['pending']['id'],assessment='Build is easy to find')
            rejected(lambda: submit(view,**checked))
            rejected(lambda: submit(view,**checked,keep=[dict(hub_id=branch_id,reason='Build is clear')]))
            assert state()['review_queue']==[job] and not history()
            assert brief()['pending']==view['pending']
            reason='Gamma and Delta answer distinct questions and are visible alongside Build'
            assert submit(view,**checked,keep=[dict(hub_id=root,reason=reason)]) is None
            split_event,kept=history()
            assert split_event['assessment']==checked['assessment'] and split_event['kind']=='split'
            assert kept['kind']=='keep' and kept['hub_id']==root and kept['reason']==reason
            assert not state()['review_queue'] and not state()['pending_structure']
        """)

    def test_one_split_per_decision_followup_lineage_and_branch_visibility(self):
        self.case("""
            original = {i:lookup(i).read_bytes() for i in (a,b,c,d)}
            before = brief()
            change = split(root,branch('Build',a,b),branch('Tests',c,d))
            first = submit(before,change=change)
            assert lookup(a).parent==home/'Build' and lookup(d).parent==home/'Tests'
            assert links(root).count('Build')==1 and 'Alpha' not in links(root)
            assert not history() and state()['review_queue']==[job]
            x,y = [v['hub_id'] for v in first['pending']['results']]
            assert set(links(x))=={'Alpha','Beta'}
            replay = submit(before,change=change)
            assert replay['pending']['id']==first['pending']['id'] and not history()
            rejected(lambda: submit(before,change=split(root,branch('Other',a))))
            rejected(lambda: submit(first,keep=[{'hub_id':root,'reason':'not verified'}]))
            rejected(lambda: submit(first,confirm='wrong',assessment='wrong decision'))
            second = confirm(first,change=split(x,branch('Backend',a)))
            assert len(history())==1 and len(history()[0]['results'])==2
            assert lookup(b).parent==home/'Build' and lookup(a).parent==home/'Build'/'Backend'
            assert all(lookup(i).read_bytes()==original[i] for i in original)
            assert submit(before,change=change)['pending']['id']==second['pending']['id']
            assert len(history())==1
            assert confirm(second) is None
            one,two,kept = history()
            assert kept['kind']=='keep' and kept['hub_id']==root
            assert one['id']!=two['id'] and one['results'][0]['hub_id']==two['hub_id']==x
            assert one['model']=='gpt-6-astra' and one['at'] and one['assessment']
            assert not state()['review_queue'] and not observe() and not totals()
            day(9)
            node('New article')
            day(16)
            activity.select(VAULT,observe(),enqueue=[root],skip=[])
            job, = state()['review_queue']
            assert [e['id'] for e in brief()['structure_history']]==[one['id'],kept['id']]
            context = hub_review.read_context(graph.Index(VAULT),job['key'],lookup(x))['structure_history']
            assert [e['id'] for e in context]==[one['id'],two['id']]
            assert 'why Build' in str(context[0]) and 'why Tests' not in str(context[0])
            assert one['reason'] not in str(context[0]) and 'assessment' not in context[0]
        """)

    def test_validate_all_branches_and_current_ownership_before_writing(self):
        self.case("""
            before = brief()
            original = files()
            for bad in [split(root,branch('All',a,b,c,d)), split(root,branch('Empty')),
                        split(root,branch('First',a),branch('Last',a)),
                        split(root,branch('First',a),branch('Last','missing')),
                        split(root,branch('First',a),branch('Alpha',b)),
                        split(root,branch('First',a),branch('../elsewhere',b)),
                        split(root,branch('First',a),branch('first',b)),
                        transfer('merge',root,a,b,retire='note'),transfer('reassign',root,root,a)]:
                rejected(lambda: submit(before,change=bad))
                assert files()==original and state()['review_queue']==[job] and not history()
                assert 'pending' not in brief()
            other = external(VAULT.root/VAULT.domain/'World'/'World.md')
            rejected(lambda: submit(brief(),change=transfer('reassign',root,other,a)))
            new = submit(before,change=split(root,branch('Build',a)))
            child = new['pending']['results'][0]['hub_id']
            rejected(lambda: confirm(new,change=transfer('reassign',root,child,a)))
            assert lookup(a).parent==home/'Build'
        """)

    def test_reassign_entire_subtree_then_merge_into_sibling_keep_original(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Build',a,b),branch('Tests',c)))
            x,y = [r['hub_id'] for r in one['pending']['results']]
            two = confirm(one,change=split(x,branch('More',b)))
            z = two['pending']['results'][0]['hub_id']
            before = lookup(b).read_bytes()
            three = confirm(two,change=transfer('reassign',x,y,z))
            assert lookup(b)==home/'Tests'/'More'/'Beta.md' and lookup(b).read_bytes()==before
            assert 'More' not in links(x) and links(y).count('More')==1
            assert three['pending']['moved_ids']==[z]
            old = lookup(y).read_bytes()
            four = confirm(three,change=transfer('merge',y,x,c,z,retire='note'))
            assert not (home/'Tests').exists()
            assert lookup(y)==home/'Build'/'Tests.md' and lookup(y).read_bytes()==old
            assert lookup(b)==home/'Build'/'More'/'Beta.md'
            assert 'Tests' not in links(root) and set(links(x))=={'Alpha','Gamma','More','Tests'}
            assert 'Tests' not in [h['title'] for h in four['tree']]
            confirm(four)
            assert [e['kind'] for e in history()]==['split','split','reassign','merge','keep']
            merge=finished_changes()[-1]
            assert merge['retire']=='note' and merge['target_id']==x
            assert not state()['review_queue'] and not observe()
        """)

    def test_archive_pure_index_only_after_accounting_for_all_members_and_refs(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Temporary',a,b)))
            x = one['pending']['results'][0]['hub_id']
            old = lookup(x).read_bytes()
            before = files()
            rejected(lambda: confirm(one,change=transfer('merge',x,root,a,retire='archive')))
            assert files()==before
            wire('Delta','Temporary')
            before = files()
            merge = transfer('merge',x,root,a,b,retire='archive')
            rejected(lambda: submit(brief(),change=merge))
            assert files()==before
            write.update_node(VAULT,'Delta',body='Unrelated fact',expect_hash=core.sha256_file(lookup(d)))
            after = submit(brief(),change=merge)
            assert x not in graph.Index(VAULT).by_id and not (home/'Temporary').exists()
            assert (VAULT.root/after['pending']['archive']).read_bytes()==old
            assert 'Temporary' not in links(root) and {'Alpha','Beta'}<=set(links(root))
            confirm(after)
            assert finished_changes()[-1]['retire']=='archive' and not observe()
        """)

    def test_interruption_after_a_move_recovers_only_remaining_and_requires_confirmation(self):
        self.case("""
            import os
            before = brief()
            real = os.replace
            def interrupt(src,dst,*args,**kwargs):
                if Path(src).name=='Beta.md':
                    raise OSError('injected interruption')
                return real(src,dst,*args,**kwargs)
            with patch.object(os,'replace',side_effect=interrupt):
                try:
                    submit(before,change=split(root,branch('Interrupted',a,b)))
                except OSError:
                    pass
                else:
                    raise AssertionError('did not exercise interruption')
            assert lookup(a).parent.name=='Interrupted' and lookup(b).parent==home
            assert not history() and state()['review_queue']==[job]
            with patch.object(os,'replace',wraps=real) as ops:
                resumed=brief()
                assert not any(Path(call.args[0]).name=='Alpha.md' for call in ops.call_args_list)
            assert lookup(b).parent.name=='Interrupted' and not history()
            assert brief()['pending']['id']==resumed['pending']['id']
            confirm(resumed)
            assert len(finished_changes())==1 and not state()['review_queue']
            rejected(lambda: confirm(resumed))
            assert len(finished_changes())==1
        """)

    def test_changed_placement_or_broken_link_cannot_be_confirmed(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Build',a,b)))
            child = one['pending']['results'][0]['hub_id']
            path = lookup(child)
            original = path.read_bytes()
            path.write_bytes(original.replace(b'- [[Alpha]]',b''))
            rejected(lambda: confirm(one))
            path.write_bytes(original+b'\\n- [[Alpha]]\\n')
            rejected(lambda: confirm(one))
            path.write_bytes(original)
            moved = lookup(a)
            moved.rename(home/moved.name)
            rejected(lambda: confirm(one))
            assert not history() and state()['review_queue']==[job]
            (home/moved.name).rename(moved)
            confirm(one)
            assert len(finished_changes())==1
        """)


    def test_daily_worker_observes_result_before_acceptance_and_uses_one_slot(self):
        self.case("""
            import textwrap
            from osk import growth, growth_ledger
            worker = textwrap.dedent('''
                import sys,json
                data=json.loads(sys.stdin.read().splitlines()[-1])
                if 'pending' not in data:
                    answer={'change':{'kind':'split','hub_id':data['hub_id'],'reason':'two purposes',
                            'results':[{'title':'One','summary':'First entry','reason':'why one',
                            'moved_ids':[data['tree'][0]['items'][0]['id']]}]}}
                else:
                    assert len(data['tree'])==2 and data['pending']['kind']=='split'
                    assert data['tree'][1]['title']=='One'
                    answer={'confirm':data['pending']['id'],'assessment':'private navigation check',
                            'keep':[{'hub_id':data['hub_id'],'reason':'private cluster decision'}]}
                print(json.dumps({'osk_organization':answer}))
            ''')
            run = growth.run(VAULT,[sys.executable,'-c',worker,'--model','gpt-6-astra'],
                             queues=['organization_jobs'],capture=False,limit=1,
                             daily={'day':'2026-09-08','kind':'light'})
            assert run['ok'] and run['selected']==1 and run['progress']['made']==[job['key']],run
            change,=finished_changes()
            assert change['assessment']=='private navigation check'
            ledger=str(growth_ledger.ledger_records(VAULT))
            assert 'private navigation check' not in ledger and 'private cluster decision' not in ledger
            assert not state()['review_queue']
        """)

    def test_recheck_read_tree_and_preserve_an_unrelated_edit(self):
        self.case("""
            before = brief()
            write.update_node(VAULT,'Delta',body='Updated',expect_hash=core.sha256_file(lookup(d)))
            after = submit(before,change=split(root,branch('Build',a,b)))
            child = after['pending']['results'][0]['hub_id']
            confirm(after,change=transfer('reassign',root,child,d))
            assert 'Updated' in contract.parse(lookup(d)).body
            confirm(brief())
            assert len(finished_changes())==2
        """)

    def test_reject_stale_source_and_protect_substantial_hub_text(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Build',a,b)))
            x = one['pending']['results'][0]['hub_id']
            rejected(lambda: confirm(one,change=transfer('reassign',root,x,a)))
            old = brief()
            node_moves.move_node(VAULT,'Gamma',core.posix_rel(home/'Build',VAULT.root))
            rejected(lambda: submit(old,change=transfer('reassign',x,root,c)))
            path=lookup(x)
            write.update_node(VAULT,'Build',body=contract.parse(path).body+'\\nUnique observations.',
                              expect_hash=core.sha256_file(path))
            before=files()
            rejected(lambda: submit(brief(),change=transfer('merge',x,root,a,b,c,retire='archive')))
            assert files()==before
        """)

    def test_new_articles_during_confirmation_do_not_strand_the_queued_cluster(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Build',a,b)))
            node('Joined meanwhile')
            assert confirm(one) is None
            assert not state()['review_queue'] and not observe()
            assert not state().get('pending_structure')
        """)

    def test_path_reference_would_break_and_is_rejected_before_any_writes(self):
        self.case("""
            before=brief()
            path=lookup(d)
            path.write_text(path.read_text(encoding='utf8')+'\\nSee [['+core.posix_rel(lookup(a),VAULT.root)+']].',encoding='utf8')
            idx=graph.Index(VAULT)
            assert idx.locate(idx.node(path).wikilinks()[-1])[0]==lookup(a)
            original=files()
            rejected(lambda: submit(before,change=split(root,branch('Build',a,b))))
            assert files()==original and not state().get('pending_structure')
        """)

    def test_subtree_move_cannot_hide_an_unexpected_move_or_become_a_cycle(self):
        self.case("""
            one = submit(brief(),change=split(root,branch('Build',a,b)))
            x = one['pending']['results'][0]['hub_id']
            two = confirm(one,change=split(x,branch('Core',a)))
            y = two['pending']['results'][0]['hub_id']
            original=files()
            rejected(lambda: confirm(two,change=transfer('reassign',root,y,x)))
            assert files()==original and not state().get('pending_structure')
            three = submit(brief(),change=split(root,branch('Branches',x)))
            z=three['pending']['results'][0]['hub_id']
            assert lookup(a)==home/'Branches'/'Build'/'Core'/'Alpha.md'
            assert three['pending']['results'][0]['moved_ids']==[x]
            node_moves.move_node(VAULT,'Delta',core.posix_rel(lookup(z).parent,VAULT.root))
            rejected(lambda: confirm(three))
            assert len(history())==2
        """)

    def test_resume_does_not_write_under_a_source_that_left_the_assignment(self):
        self.case("""
            first = submit(brief(),change=split(root,branch('Build',a,b)))
            child = first['pending']['results'][0]['hub_id']
            with patch.object(write,'create_node_locked',side_effect=OSError('stop before creating hub')):
                try:
                    confirm(first,change=split(child,branch('Front',a)))
                except OSError:
                    pass
            assert job['key'] in state()['pending_structure']
            outside = home.parent/'Another'
            external(outside/'Another.md')
            (home/'Build').rename(outside/'Build')
            dropped('destination is unreachable')
            assert not (outside/'Build'/'Front').exists()
            assert len(history()) == 1
            (outside/'Build').rename(home/'Build')
            view = brief()
            assert 'unconfirmed' in view and not (home/'Build'/'Front').exists()
            confirm(submit(view,change=split(child,branch('Front',a))))
            assert lookup(a).parent == home/'Build'/'Front' and len(finished_changes()) == 2
        """)

    def test_interrupted_apply_revalidates_destination_before_moving_more(self):
        self.case("""
            original=brief()
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('stop')):
                try:
                    submit(original,change=split(root,branch('Planned',a,b)))
                except OSError:
                    pass
            target=home/'Planned'/'Planned.md'
            target.rename(home/'replacement.md')
            external(target)
            dropped('Split destination changed')
            assert lookup(a).parent==lookup(b).parent==home and not history()
        """)

    def test_apply_does_not_depend_on_an_unrelated_missing_listing(self):
        self.case("""
            external(home/'Not yet linked.md')
            one = submit(brief(),change=split(root,branch('Build',a,b)))
            confirm(one)
            assert lookup(a).parent==home/'Build' and len(finished_changes())==1
            assert 'Not yet linked' not in links(root)
        """)

    def test_same_change_in_domain_and_active_profile_excludes_law_and_portrait(self):
        self.case("""
            from osk import person_review
            for space,title in [(VAULT.domain,'Science'),(VAULT.person,'User Profile')]:
                folder=VAULT.root/space/title
                hub=external(folder/(title+'.md'))
                if space==VAULT.person:
                    law=folder/(title+'-law.md')
                    external(law)
                    law.write_text(law.read_text(encoding='utf8').split('# User Profile-law')[0]
                                   +'Active · Profile review'+chr(10),encoding='utf8')
                    protected = external(folder/'About Me.md')
                    portrait=lookup(protected).read_bytes()
                observe()
                ids=[external(folder/(title+n+'.md')) for n in ('first','second')]
                for nid in ids:
                    wire(title,lookup(nid).stem)
                observe()
                day(15 if space==VAULT.domain else 22)
                activity.select(VAULT,observe(),enqueue=[hub],skip=[])
                job=state()['review_queue'][-1]
                if space==VAULT.person:
                    rejected(lambda: submit(brief(),change=split(hub,branch('Other',protected))))
                    rejected(lambda: submit(brief(),change=split(hub,branch('About Me (osk)',ids[0]))))
                target=title+' group'
                one=submit(brief(),change=split(hub,branch(target,ids[0])))
                assert lookup(ids[0]).parent==folder/target
                confirm(one)
                if space==VAULT.person:
                    assert lookup(protected).read_bytes()==portrait and person_review.active_profile(VAULT)
                assert not totals(hub)
            assert [e['kind'] for e in history()]==['split','keep','split','keep']
            assert len(state()['review_queue'])==1
        """)

    def test_new_hub_is_visible_by_id_in_the_same_mutation(self):
        self.case("""
            with nodefile.mutation(VAULT):
                idx=graph.Index(VAULT)
                assert root in idx.by_id
                made=write.create_node_locked(VAULT,'Branch','topic','topic','agent',
                                              space=core.posix_rel(home/'Branch',VAULT.root),_idx=idx)
                assert idx.by_id[made['id']][0]==home/'Branch'/'Branch.md'
                assert idx.nodes['Branch']==idx.by_id[made['id']]
        """)

    def test_archiving_does_not_break_a_parent_predicate(self):
        self.case("""
            one=submit(brief(),change=split(root,branch('Index',a,b)))
            x=one['pending']['results'][0]['hub_id']
            p=lookup(root)
            data=contract.parse(p)
            p.write_bytes(nodefile.render(dict(data.meta, **{'derived-from':x}),data.body))
            before=files()
            rejected(lambda: confirm(one,change=transfer('merge',x,root,a,b,retire='archive')))
            assert before==files()
            kept=submit(brief(),change=transfer('merge',x,root,a,b,retire='note'))
            confirm(kept)
            assert lookup(x)==home/'Index.md'
            assert contract.parse(p).edges('derived-from')==[x]
        """)

    def test_reassignment_resumes_only_at_the_same_destination(self):
        self.case("""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('stop')):
                try:
                    confirm(one,change=transfer('reassign',root,x,c))
                except OSError:
                    pass
            holder=home/'Other'
            external(holder/'Other.md')
            (home/'Build').rename(holder/'Build')
            external(home/'Build'/'Build.md')
            rejected(brief)
            assert lookup(c).parent==home
            assert len(history())==1
        """)

    def test_blocked_resume_is_local_but_a_storage_failure_stops_the_queue(self):
        self.case("""
            from osk import growth, growth_daily
            results = []
            def run():
                result = growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                    daily={'day':'2026-09-08','kind':'light'},capture=False,limit=1)
                assert not result['ok'] and result['progress']['none']==[job['key']]
                results.append(result)
                return growth_daily._after_batch('light',result,{'light':0},set(),{},[])
            def launch(vault,command,text,env,cwd,timeout,directory):
                answer = {'change':split(root,branch('Build',a,b))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer}))
                return None,0,None
            with patch.object(growth,'_launch',launch), patch.object(node_moves,'review_move_locked',
                                                                    side_effect=OSError('disk full')):
                assert run()=='worker_fault'
            # The half-written table of contents belongs to recovery, not ordinary repair.
            assert not organization.pending(VAULT,['W1'])
            assert organization.plan(VAULT,'W1')['status']!='complete'
            target=home/'Build'/'Build.md'
            target.rename(home/'replacement.md')
            external(target)
            def reassess(vault,command,text,env,cwd,timeout,directory):
                data = json.loads(text.splitlines()[-1])
                assert 'unconfirmed' in data and 'abandoned' not in data
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':{'defer':True}}))
                return None,0,None
            with patch.object(growth,'_launch',side_effect=reassess) as agent:
                assert run() is None
            assert agent.call_count==1 and 'abandoned' not in results[0]
            assert results[1]['abandoned']['remaining']==2,results[1]
            assert not history() and state()['review_queue']==[job]
        """)

    def test_short_remaining_window_preserves_the_next_confirmation_without_timing_out(self):
        self.case("""
            from osk import growth, growth_daily, growth_ledger
            from types import SimpleNamespace
            elapsed=0
            durations=iter([357,95,65,30])
            def launch(vault,cmd,text,env,cwd,left,directory):
                global elapsed
                assert left==600-elapsed
                elapsed+=next(durations)
                data=json.loads(text.splitlines()[-1])
                if 'pending' not in data:
                    packet={'change':split(root,branch('Build',a))}
                else:
                    pending=data['pending']
                    dest=next(h['hub_id'] for h in data['tree'] if h['title']=='Build')
                    nid={452:b,517:c,547:d}[elapsed]
                    packet=dict(confirm=pending['id'],assessment='confirmed',
                                change=transfer('reassign',root,dest,nid))
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'time',SimpleNamespace(monotonic=lambda:elapsed)):
                paused=run_daily(8,launch)
            stats=paused['organization_effort']
            assert stats['budget_pause'] and not stats['timeout'] and stats['calls']==4 and stats['moved']==3
            assert stats['pending'] and not growth_ledger.run_failed(paused)
            assert paused['state']=='incomplete' and not paused['error'] and state()['review_queue']==[job]
            excluded,_,_=growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
            assert job['key'] in excluded
            last=brief()['pending']
            assert last['moved_ids']==[d]
            def finish(vault,cmd,text,env,cwd,left,directory):
                data=json.loads(text.splitlines()[-1])
                assert data['pending']==last and env[hub_review.ENV]==job['key']
                packet=dict(confirm=last['id'],assessment='confirmed',keep=cluster_keep(data))
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            assert run_daily(9,finish)['ok']
            assert len(finished_changes())==4 and not state()['review_queue']
        """)

    def test_short_window_after_rejection_preserves_confirmation_and_skips_correction(self):
        self.case("""
            from osk import growth, growth_ledger
            from types import SimpleNamespace
            elapsed=0
            def launch(vault,cmd,text,env,cwd,left,directory):
                global elapsed
                data=json.loads(text.splitlines()[-1])
                assert 'rejected' not in data, ('unexpected correction',left)
                if not elapsed:
                    elapsed+=465
                    packet={'change':split(root,branch('Build',a,b))}
                else:
                    elapsed+=95
                    packet=dict(confirm=data['pending']['id'],assessment='confirmed',
                                change=split(root,branch('Build',c)))
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'time',SimpleNamespace(monotonic=lambda:elapsed)):
                paused=run_daily(8,launch)
            stats=paused['organization_effort']
            assert stats['calls']==2 and stats['budget_pause'] and not stats['pending']
            assert not stats['timeout'] and not growth_ledger.run_failed(paused)
            assert state()['review_queue']==[job] and len(history())==1 and lookup(c).parent==home
            assert run_daily(9,finish_daily)['ok'] and not state()['review_queue']
            assert len(finished_changes())==1 and lookup(a).parent==lookup(b).parent==home/'Build'
        """)

    def test_first_change_leaves_too_little_time_for_even_one_followup(self):
        self.case("""
            from osk import growth
            from types import SimpleNamespace
            clock=[0]
            def launch(vault,cmd,text,env,cwd,left,directory):
                assert not clock[0]
                clock[0]=590
                packet={'change':split(root,branch('Build',a,b))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'time',SimpleNamespace(monotonic=lambda:clock[0])),patch.object(growth,'_launch',launch):
                result=growth._hub_batch(VAULT,[sys.executable,'-c','pass'],None,None,600,{'rid':'test'},None,job=job)
            assert result['organization_effort']['budget_pause'] and not result['error']
            assert not history() and brief()['pending']['kind']=='split'
        """)

    def test_limit_during_followup_keeps_the_attempt_and_next_day_resumes(self):
        self.case("""
            from osk import growth, growth_daily, growth_ledger
            stages=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                stages.append((env['OSK_HUB_REVIEW'],data))
                if len(stages)==1:
                    reply={'change':split(root,branch('Build',a,b))}
                elif len(stages)==2:
                    (directory/'stdout.txt').write_text('denied')
                    return None,1,None
                else:
                    reply={'confirm':data['pending']['id'],'assessment':'One entrance','keep':cluster_keep(data)}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':reply}))
                return None,0,None
            def run(day):
                return growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  daily={'day':day,'kind':'light'},capture=False,limit=1)
            with patch.object(growth,'_launch',launch):
                with patch('osk.worker_usage.limited',return_value=True):
                    attempted=run('2026-09-08')
                excluded,done,_=growth_daily._spent_today(growth_ledger.ledger_records(VAULT),'2026-09-08')
                assert attempted['state']=='incomplete' and job['key'] in excluded and done['light']==1
                assert not history() and len(stages)==2
                assert run('2026-09-09')['ok']
            assert len(finished_changes())==1 and not state()['review_queue']
            assert stages[1][1]['pending']==stages[2][1]['pending']
            assert {k for k,_ in stages}=={job['key']}
        """)

    def test_person_exclusion(self):
        self.profile_case(r"""
            from osk import growth, growth_ledger
            statute=contract.parse(law).body
            assert 'Do not read' not in hub_review.prompt(offer,meta=True)
            seen=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                assert data['profile_law']==statute
                assert text.index('profile_law') < text.index('"tree"')
                assert 'exclusion' in text.lower()
                assert '-law' not in str(data['tree'])
                assert hub_review.read_context(graph.Index(VAULT),env[hub_review.ENV],lookup(ids[1]))=={}
                seen.append(data)
                # The reviewer interprets the user's own wording and acts on the allowed topic only.
                if 'pending' not in data:
                    result={'change':split(hub,branch('Groups',ids[1]))}
                else:
                    result={'confirm':data['pending']['id'],'assessment':'Allowed topic has a clear entrance','keep':cluster_keep(data)}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':result}))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                run=growth._hub_batch(VAULT,[sys.executable,'-c','pass'],None,None,120,{'rid':'test'},None,job=job)
            assert run['ok'] and len(seen)==2
            assert lookup(ids[0]).parent==folder and lookup(ids[1]).parent==folder/'Groups'
            assert 'Do not read' not in str(growth_ledger.ledger_records(VAULT))+str(state())
        """)

    def test_no_preview_outside_assignment(self):
        self.case(r"""
            import os
            os.environ.update(OSK_GROWTH_WORKER='1', OSK_HUB_REVIEW=job['key'])
            import mcp_server as m
            folder=VAULT.root/VAULT.domain/'External'
            other=external(folder/'External.md')
            out=write.create_node(VAULT,'Outside Note','out-of-cluster confidential summary','Detailed just in Domain','gpt-6-astra',space=core.posix_rel(folder,VAULT.root))
            wire('W1','Outside Note')

            assert 'error' in m.read_node(out['id'])
            payload = m.read_node(root)
            assert 'body' in payload and 'Outside Note' in payload['body']
            assert 'out-of-cluster confidential summary' not in str(payload),payload
            assert 'out-of-cluster confidential summary' not in str(m.read_node(root,view='0:4000'))
        """)

    def test_existing_unresolved_entrance(self):
        self.case(r"""
            wire('W1', 'Build')
            original=files()
            try:
                one=submit(brief(),change=split(root,branch('Build',a,b)))
            except ValueError:
                assert original==files() and not state().get('pending_structure'), (links(root),lookup(a))
            else:
                confirm(one)
                assert links(root).count('Build')==1
        """)

    def test_storage_failure_stops_light_queue(self):
        self.case(r"""
            from osk import growth, growth_daily, growth_ledger
            def launch(vault,command,text,env,cwd,timeout,directory):
                packet=json.loads(text.splitlines()[-1])
                if "pending" in packet:
                    answer={'confirm':packet['pending']['id'],'assessment':'looked good','keep':cluster_keep(packet)}
                else:
                    answer={'change':split(root,branch('NewPlace',a,b))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer}))
                return None,0,None
            commands=[[sys.executable,'-c','pass'],[sys.executable,'-c','pass']]
            attempts=[]
            def batch(vault, command, kind, size, *, until, **args):
                if kind !='light': return {'state':'skipped'}
                attempts.append((args['daily']['provider'],args['exclude']))
                return growth.run(vault, command, queues=['organization_jobs'], limit=size, **args)
            def move(idx,src,target):
                if len(attempts)==1: raise OSError("locked file")
                return realmove(idx,src,target)
            realmove=node_moves.review_move_locked
            with (patch.object(growth_daily,'_by_provider',return_value={'provider1':commands[0],'provider2':commands[1]}),
                  patch.object(growth_daily,'_week_limit',return_value=({'at':'datetime','limit':6},True)),
                  patch.object(growth_daily,'_capture_first',return_value=({'captures':[]},[])),
                  patch.object(growth_daily,'_batch',batch),patch.object(growth,'_launch',launch),
                  patch.object(node_moves,'review_move_locked',side_effect=move)):
                result=growth_daily._run_day(VAULT,commands, invocation='unknown', backlog=False)

            _, counted, _ = growth_daily._spent_today(growth_ledger.ledger_records(VAULT),result['day'])
            assert result['done']['light']==counted['light']==1, (result['done'],counted,attempts)
            assert state()['review_queue']==[job] and not history()
        """)

    def test_new_path_link_during_interruption(self):
        self.case(r"""
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('locked file')):
                try: submit(brief(),change=split(root,branch('Build',a,b)))
                except OSError: pass
            path=core.posix_rel(lookup(b),VAULT.root)
            write.update_node(VAULT,'Delta',body='See [['+path+']]',expect_hash=core.sha256_file(lookup(d)))

            assert graph.Index(VAULT).locate(path)
            view=dropped('path link would break')
            assert not history() and lookup(b).parent==home
            assert graph.Index(VAULT).locate(contract.parse(lookup(d)).wikilinks()[0]), 'New link was broken'
            x=next(h['hub_id'] for h in view['tree'] if h['title']=='Build')
            confirm(submit(view,change=transfer('reassign',root,x,a)))
            assert lookup(a).parent.name=='Build' and lookup(b).parent==home and len(finished_changes())==1
        """)

    def test_edited_after_arrival(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            p=lookup(a)
            assert write.update_node(VAULT,p.stem,body='Ordinary new evidence',expect_hash=core.sha256_file(p))['ok']
            confirm(brief())
            assert len(finished_changes())==1 and 'Ordinary new evidence' in contract.parse(p).body
        """)

    def test_deleted_unmoved_sibling(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            assert node_moves.delete_node(VAULT,'Delta',expect_hash=core.sha256_file(lookup(d)))['ok']
            confirm(brief())
            assert len(finished_changes())==1
        """)

    def test_codex_review_cwd(self):
        self.case("""
            from osk import growth
            folder=VAULT.root/VAULT.domain/'Other'
            other=external(folder/'Other.md')
            observe()
            external(folder/'Topic.md')
            wire('Other','Topic')
            observe()
            day(15)
            captured=[]
            def capture(vault,command,text,env,cwd,timeout,directory):
                with growth._launch_cwd(vault,command,cwd) as actual:
                    captured.append((env[hub_review.ENV],command,actual))
                packet=({'osk_meta':{'enqueue':[],'skip':[other]}} if env[hub_review.ENV]=='meta'
                        else {'osk_organization':{'defer':True}})
                (directory/'stdout.txt').write_text(json.dumps(packet))
                return None,0,None
            command=['codex','exec','--json','--sandbox','read-only','--model','gpt-6.2-sol','-']
            with (patch.object(growth.worker_process,'check_command',return_value={'ok':True,'executable':'codex'}),
                  patch.object(growth.worker_preflight,'codex_layers',return_value={}) as layers,
                  patch.object(growth,'_launch',capture)):
                for explicit in (None,None,folder):
                    growth.run(VAULT,command,cwd=explicit,worker_env={},queues=['organization_jobs'],
                               capture=False,limit=1,daily={'day':'2026-09-15','kind':'light'})
            assert [k for k,_,_ in captured]==['meta',job['key'],job['key']]
            for (_,args,actual),config in zip(captured,layers.call_args_list,strict=True):
                assert '--ephemeral' in args
                assert growth.adapters.codex.review_cwd(args,actual)==Path(config.args[1])
            assert [p for _,_,p in captured]==[VAULT.root,VAULT.root,folder]
        """)

    def test_preflight_existing_hub(self):
        self.case(r"""
            p=lookup(root)
            original=p.read_text(encoding="utf8")
            p.write_text(original.replace(chr(10)+'---'+chr(10), chr(10)+'tags: [topic]'+chr(10)+'---'+chr(10), 1),encoding="utf8")
            assert 'tags' in contract.parse(p).meta
            original_files=files()
            rejected(lambda:submit(brief(),change=split(root,branch('Build',a,b))))
            assert files()==original_files and not state().get('pending_structure'),(lookup(a), (home/'Build').exists())
        """)

    def test_interrupted_then_new_listing(self):
        self.case(r"""
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('locked')):
                try: submit(brief(),change=split(root,branch('Build',a,b)))
                except OSError: pass

            node('Epsilon')
            confirm(brief())
            assert 'Epsilon' in links(root)
            assert len(finished_changes())==1 and lookup(b).parent.name=='Build'
        """)

    def test_profile_revision_changes_during_a_review(self):
        self.profile_case(r"""
            from osk import growth
            def revise(vault,command,text,env,cwd,timeout,directory):
                key=env[hub_review.ENV]
                assert 'Do not read' in text
                law.write_text(law.read_text(encoding='utf8')+'Also skip OpenTopic.\n',encoding='utf8')
                assert person_review.active_profile(VAULT)
                rejected(lambda: hub_review.read_context(graph.Index(VAULT),key,lookup(ids[1])))
                packet={'change':split(hub,branch('Details',ids[1]))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'_launch',revise):
                result=growth._hub_batch(VAULT,[sys.executable,'-c','pass'],None,None,120,{'rid':'test'},None,job=job)
            assert not result['ok'] and job in state()['review_queue']
            assert 'Also skip OpenTopic.' in brief()['profile_law']
            assert not history() and not (folder/'Details').exists()
        """)

    def test_correction_stays_in_the_same_private_assignment(self):
        self.case(r"""
            from osk import growth,growth_ledger
            p=lookup(root)
            s=contract.parse(p).body.replace('- [[Alpha]]','- [[Alpha]] — notes')
            write.update_node(VAULT,'W1',body=s,expect_hash=core.sha256_file(p))
            answers=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                answers.append(data)
                if len(answers)==1:
                    packet={'change':split(root,branch('Build',a,b))}
                else:
                    assert 'annotated' in data['rejected'].lower()
                    assert 'pending' not in data
                    packet={'keep':[{'hub_id':root,'reason':'keep the explanation'}]}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily={'day':'2026-09-08','kind':'light'})
            assert result['ok'] and len(answers)==2 and result['selected']==1
            assert history()[0]['kind']=='keep' and lookup(a).parent==home
            stats=result['organization_effort']
            assert stats['calls']==2 and not stats['split'] and not stats['moved']
            day(9)
            assert not activity.meta_input(VAULT)
            assert answers[-1]['rejected'] not in str(growth_ledger.ledger_records(VAULT))
        """)

    def test_hub_drafter_and_review_model_are_separate(self):
        self.case(r"""
            from osk import hub_changes
            assert hub_changes._drafter('claude-opus-5.6')=='opus-5.6'
            assert hub_changes._drafter(' GPT-6.3-Astra ')=='gpt-6.3-astra'
            one=hub_review.submit(VAULT,job,brief(),{'change':split(root,branch('Build',a,b))},model='claude-opus-5-6')
            x=one['pending']['results'][0]['hub_id']
            two=hub_review.submit(VAULT,job,one,{'confirm':one['pending']['id'],'assessment':'useful',
                                  'change':split(root,branch('Design',c))},model='unknown')
            y=two['pending']['results'][0]['hub_id']
            confirm(two)
            known,other=[contract.parse(lookup(i)).meta for i in (x,y)]
            assert known['author']==known['drafter']=='opus-5.6'
            assert other['author']==other['drafter']=='agent'
            assert [h['model'] for h in finished_changes()]==['claude-opus-5-6','unknown']
        """)

    def test_light_plan_reconciles_once_without_new_candidates(self):
        self.case(r"""
            from osk import growth
            def launch(vault,command,text,env,cwd,timeout,directory):
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':{'defer':True}}))
                return None,0,None
            with patch.object(growth,'_launch',launch),patch.object(activity,'_reconcile',wraps=activity._reconcile) as observe_calls:
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                  limit=1,daily={'day':'2026-09-08','kind':'light'})
                assert result['review_role']=='organization'
                assert observe_calls.call_count==1,observe_calls.call_count
        """)

    def test_resume_uses_live_prose_and_only_stores_membership(self):
        self.case(r"""
            p=lookup(root)
            private='Text unrelated to the job'
            write.update_node(VAULT,'W1',body=private+chr(10)+contract.parse(p).body,expect_hash=core.sha256_file(p))
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('locked')):
                try: submit(brief(),change=split(root,branch('Build',a,b)))
                except OSError: pass
            record=state()['pending_structure'][job['key']]
            assert private not in str(record) and 'patches' not in record
            one=brief()
            assert 'moves' not in state()['pending_structure'][job['key']]
            x=one['pending']['results'][0]['hub_id']
            two=confirm(one,change=split(root,branch('Second',c)))
            y=two['pending']['results'][0]['hub_id']
            three=confirm(two,change=transfer('reassign',root,y,x))
            article=external(lookup(x).parent/'Additional.md')
            wire('Build','Additional')
            confirm(brief())
            assert lookup(article).parent.parent==lookup(y).parent
            assert private in contract.parse(p).body and len(finished_changes())==3
        """)

    def test_correction_is_bounded_and_does_not_leak_context(self):
        self.case(r"""
            from osk import growth, growth_ledger
            other=external(VAULT.root/VAULT.domain/'Other'/'Other.md')
            outside=external(lookup(other).parent/'Occupied.md')
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                if 'rejected' in data:
                    assert 'unique title' in data['rejected'] and 'Occupied' not in data['rejected']
                answer={'change': split(root,branch('Occupied',a))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer}))
                return None,0,None
            with patch.object(growth,'_launch',side_effect=launch) as mocked:
                run=growth._hub_batch(VAULT,[sys.executable,'-c','pass'],None,None,90,{'rid':'test'},None,job=job)
            assert mocked.call_count==2 and run['state']=='incomplete'
            assert state()['review_queue']==[job] and not history()
            assert 'Occupied' not in str(growth_ledger.ledger_records(VAULT))
        """)

    def test_preflight_unresolved_path_to_future_hub(self):
        self.case(r"""
            future=home/'Build'/'Build.md'
            wire('W1',core.posix_rel(future,VAULT.root))
            original=files()
            try:
                one=submit(brief(),change=split(root,branch('Build',a)))
            except ValueError:
                assert original==files() and not state().get('pending_structure')
            else:
                confirm(one)
                assert len(finished_changes())==1
        """)

    def test_review_without_candidates_still_records_today(self):
        self.case(r"""
            from osk import growth
            folder=VAULT.root/VAULT.domain/'Other'
            other=external(folder/'Other.md')
            observe()
            external(folder/'Article.md')
            run=growth.run(VAULT,[sys.executable,'-c','print(\'{"osk_organization":{"defer":true}}\')'],
                           queues=['organization_jobs'],capture=False,limit=1,daily={'day':'2026-09-08','kind':'light'})
            assert run['review_role']=='organization'
            assert totals(other)=={'2026-09-08':1},state()
        """)

    def test_profile_interruption_uses_fresh_law_before_any_more_moves(self):
        self.profile_case(r"""
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('locked')):
                try: submit(brief(),change=split(hub,branch('Details',ids[1])))
                except OSError: pass
            law.write_text(law.read_text(encoding='utf8')+'Keep the new grouping if helpful.\n',encoding='utf8')
            current=brief()
            assert 'Keep the new grouping' in current['profile_law'] and 'pending' not in current
            assert lookup(ids[1]).parent==folder and not history()
            proposal=current['interrupted']
            rejected(lambda: submit(current,confirm=proposal['id'],assessment='not applied'))
            review=submit(current,resume=proposal['id'])
            assert review['pending']['id']==proposal['id'] and lookup(ids[1]).parent.name=='Details'
            confirm(review)
            assert len(finished_changes())==1
        """)

    def test_merge_cannot_retire_an_interrupted_hub_with_new_members(self):
        self.case(r"""
            first=submit(brief(),change=split(root,branch('Build',a,b)))
            x=first['pending']['results'][0]['hub_id']
            with patch.object(node_moves,'review_move_locked',side_effect=OSError('locked')):
                try: confirm(first,change=transfer('merge',x,root,a,b,retire='note'))
                except OSError: pass
            p=lookup(x).parent/'New.md'
            extra=external(p)
            wire('Build','New')
            view=brief()
            assert view['added_ids']==[extra]
            rejected(lambda: submit(view,resume=view['interrupted']['id']))
            rejected(lambda: submit(view,change=transfer('merge',x,root,a,b,retire='note')))
            assert lookup(x).parent==lookup(extra).parent and placement.is_hub(lookup(x))
            assert lookup(a).parent==lookup(b).parent==p.parent and len(history())==1
        """)

    def test_replay_checks_survive_a_copied_input_without_retaining_queue_keys(self):
        self.case(r"""
            first=brief()
            again=json.loads(json.dumps(first))
            change=split(root,branch('Build',a,b))
            arrived=submit(first,change=change)
            assert submit(again,change=change)['pending']==arrived['pending']
            second=confirm(arrived,change=split(root,branch('Design',c)))
            assert submit(again,change=change)['pending']==second['pending']
            rejected(lambda: submit(again,change=split(root,branch('Modified',a,b))))
            confirm(second)
            assert len(finished_changes())==2 and job['key'] not in str(history())
        """)

    def test_future_member_path(self):
        self.case("""
            one=submit(brief(),change=split(root,branch('Build',a)))
            x=one['pending']['results'][0]['hub_id']
            dst=home/'Build'/'Beta.md'
            ref=core.posix_rel(dst,VAULT.root)
            wire('Build',ref)
            two=confirm(one,change=transfer('reassign',root,x,b))
            assert lookup(b)==dst and links(x)==['Alpha',ref],links(x)
            wire('Build','Gamma')
            wire('Build',core.posix_rel(home/'Build'/'Gamma.md',VAULT.root))
            original=files()
            rejected(lambda: confirm(two,change=transfer('reassign',root,x,c)))
            assert files()==original and len(history())==2 and not state().get('pending_structure')
        """)

    def test_incompatible_confirmation_cannot_spend_days_without_a_reviewer(self):
        self.case("""
            from osk import growth
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            node_moves.move_node(VAULT,'Delta',core.posix_rel(home/'Build',VAULT.root))
            rejected(lambda: confirm(one))
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                assert 'pending' not in data and data['unconfirmed']==one['pending']['id']
                assert any(item['id']==d for item in data['tree'][1]['items'])
                answer={'keep':[{'hub_id':root,'reason':'Current layout includes Delta'}]}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer}))
                return None,0,None
            day(9)
            with patch.object(growth,'_launch',side_effect=launch) as agent:
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  daily={'day':'2026-09-09','kind':'light'},capture=False,limit=1)
            assert result['ok'] and agent.call_count==1, result
            assert [e['kind'] for e in history()]==['keep'] and lookup(d).parent==home/'Build'
            assert not state()['review_queue'] and not state().get('pending_structure')
            node('Next')
            assert totals()=={'2026-09-09':1}
        """)

    def test_reassessment_preserves_evidence_until_a_replacement_is_accepted(self):
        self.case("""
            from osk import growth
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            node_moves.delete_node(VAULT,'Alpha',core.sha256_file(lookup(a)))
            old=state()['pending_structure']
            rejected(lambda: confirm(one))
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                assert data['unconfirmed']==one['pending']['id']
                packet={'defer':True} if 'rejected' in data else {'change':split(root,branch('Bad/Name',c))}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'_launch',side_effect=launch) as agent:
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  daily={'day':'2026-09-09','kind':'light'},capture=False,limit=1)
            assert result['state']=='incomplete' and agent.call_count==2, result
            assert state()['pending_structure']==old and not history()
            two=submit(brief(),change=split(root,branch('More',c)))
            confirm(two)
            assert [e['id'] for e in finished_changes()]==[two['pending']['id']]
        """)

    def _title_feedback(self, title, setup=''):
        self.case(setup + f"""
            from osk import growth
            calls=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                calls.append(data)
                if len(calls)==1:
                    answer=dict(change=split(root,branch({title!r},a,b)))
                else:
                    assert 'title' in data['rejected'].lower()
                    answer=dict(keep=[dict(hub_id=root,reason='sufficient')])
                (directory/'stdout.txt').write_text(json.dumps(dict(osk_organization=answer)))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily=dict(day='2026-09-08',kind='light'))
            assert result['ok'] and len(calls)==2 and lookup(a).parent==home
            assert [e['kind'] for e in history()]==['keep']
        """)

    def test_invalid_split_title_feedback(self):
        self._title_feedback('Coding/Tests')

    def test_occupied_sibling_feedback(self):
        self._title_feedback('tools', """
            external(home/'Tools'/'Tools.md')
            wire('W1','Tools')
        """)

    def test_archive_with_backlinks_feedback(self):
        self.case("""
            from osk import growth
            one=submit(brief(),change=split(root,branch('Temporary',a,b)))
            x=one['pending']['results'][0]['hub_id']
            wire('Delta','Temporary')
            calls=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                calls.append(data)
                if len(calls)==1:
                    packet={'confirm':one['pending']['id'],'assessment':'tested',
                            'change':transfer('merge',x,root,a,b,retire='archive')}
                elif len(calls)==2:
                    assert 'note' in data['rejected'] and 'Delta' not in data['rejected']
                    packet={'change':transfer('merge',x,root,a,b,retire='note')}
                else:
                    packet={'confirm':data['pending']['id'],'assessment':'Original note retained','keep':cluster_keep(data)}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily={'day':'2026-09-08','kind':'light'})
            assert result['ok'] and len(calls)==3 and lookup(x)==home/'Temporary.md'
            assert [e['kind'] for e in history()]==['split','merge','keep']
        """)

    def test_locked_assignment_state_does_not_lose_run_record(self):
        self.profile_case("""
            from osk import growth,growth_ledger
            queue=state()['review_queue']
            assert queue[0]['cluster_id']==root and len(queue)==2
            def launch(vault,command,text,env,cwd,timeout,directory):
                obj={'keep':[{'hub_id':root,'reason':'Good as is'}]}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':obj}))
                return None,0,None
            real_write=nodefile.write_file
            writes=[]
            def locked(path, data, *args, **kwargs):
                if path == organization._state_path(VAULT):
                    writes.append(path)
                    raise PermissionError('org state in use')
                return real_write(path,data,*args,**kwargs)
            with patch.object(growth,'_launch',launch), patch.object(nodefile,'write_file',locked):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily={'day':'2026-09-15','kind':'light'})
            assert result['state']=='fault' and state()['review_queue']==queue and len(writes)==1
            assert [e['kind'] for e in growth_ledger.ledger_records(VAULT)]==['plan','run']
        """)

    def test_empty_hub_retirement(self):
        self.case("""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            rejected(lambda: confirm(one,change=transfer('merge',x,root,retire='archive')))
            two=submit(brief(),change=transfer('reassign',x,root,a,b))
            three=confirm(two,change=transfer('merge',x,root,retire='archive'))
            assert x not in graph.Index(VAULT).by_id
            confirm(three)
            assert finished_changes()[-1]['moved_ids']==[] and 'Build' not in links(root)
        """)

    def test_folder_metadata(self):
        self.case("""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            folder=home/'Build'
            junk=folder/'.DS_Store'
            junk.write_text('metadata')
            attachment=folder/'notes.txt'
            attachment.write_text('user data')
            change=transfer('merge',x,root,a,b,retire='archive')
            rejected(lambda: confirm(one,change=change))
            assert attachment.read_text()=='user data' and lookup(a).parent==folder
            attachment.unlink()
            two=submit(brief(),change=change)
            assert x not in graph.Index(VAULT).by_id and junk.read_text()=='metadata'
            attachment.write_text('new data')
            rejected(lambda: confirm(two,change=split(root,branch('Build',a,b))))
            assert attachment.read_text()=='new data'
            attachment.unlink()
            three=submit(brief(),change=split(root,branch('Build',a,b)))
            assert lookup(a).parent==folder and junk.read_text()=='metadata'
            confirm(three)
        """)

    def test_scope_memory_path(self):
        self.case("""
            from osk import scope_memory
            ref=core.posix_rel(lookup(a),VAULT.root)[:-3]
            scope_memory.replace(VAULT,'test',text=f'Check [[{ref}]]',space='00_Scope/W1')
            assert graph.Index(VAULT).locate(ref)[0]==lookup(a)
            original=files()
            rejected(lambda: submit(brief(),change=split(root,branch('Build',a,b))))
            assert files()==original and not state().get('pending_structure')
            scope_memory.replace(VAULT,'test',space='00_Scope/W1',edits=[{'old_text':ref,'new_text':'Alpha'}])
            confirm(submit(brief(),change=split(root,branch('Build',a,b))))
            assert graph.Index(VAULT).locate('Alpha')[0]==lookup(a)
        """)

    def test_unreachable_destination(self):
        self.case(r"""
            x=external(home/'Build'/'Build.md')
            before=files()
            rejected(lambda: submit(brief(),change=transfer('reassign',root,x,b)))
            assert files()==before and not state().get('pending_structure')
            assert 'Beta' in links(root)
        """)

    def test_disconnected_before_confirmation(self):
        self.case(r"""
            x=external(home/'Build'/'Build.md')
            wire('W1','Build')
            v=submit(brief(),change=transfer('reassign',root,x,b))
            write.update_node(VAULT,'W1',old_text='- [[Build]]',new_text='',expect_hash=core.sha256_file(lookup(root)))
            rejected(lambda: confirm(v))
            assert not history() and brief().get('unconfirmed')==v['pending']['id']
        """)

    def test_unreadable_title(self):
        self.case(r"""
            name='Python `asyncio`'
            before=files()
            rejected(lambda: submit(brief(),change=split(root,branch(name,a,b))))
            assert 'pending' not in brief()
            count=contract.parse(lookup(root)).body.count('[['+name+']]')
            assert files()==before and not state().get('pending_structure'), (count,links(root))
        """)

    def test_unclosed_code_fence(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a)))
            x=one['pending']['results'][0]['hub_id']
            write.update_node(VAULT,'Build',body=contract.parse(lookup(x)).body+'\n\n```python\nprint(1)',expect_hash=core.sha256_file(lookup(x)))
            before=files()
            rejected(lambda: confirm(one,change=transfer('reassign',root,x,b)))
            assert files()==before and not state().get('pending_structure')
        """)

    def test_future_path_visible_to_repairs(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a)))
            x=one['pending']['results'][0]['hub_id']
            ref=core.posix_rel(home/'Build'/'Beta.md',VAULT.root)
            wire('Build',ref)
            confirm(confirm(one,change=transfer('reassign',root,x,b)))
            issues=organization.snapshot(VAULT,'W1')['issues']
            assert not issues,issues
            write.node_placement(VAULT,lookup(b),graph.Index(VAULT))
            assert links(x)==['Alpha',ref]
        """)

    def test_create_below_future_path(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch("Build",a),branch("Other",b)))
            x,y=[v['hub_id'] for v in one["pending"]["results"]]
            ref=core.posix_rel(home/'Build'/'Other'/'Other.md',VAULT.root)
            wire("Build",ref)
            two=confirm(one,change=transfer('reassign',root,x,y))
            confirm(two)
            write.create_node(VAULT,'Fresh','Fresh','test','gpt-6-astra',space='00_Scope/W1/Build/Other')
            assert links(x)==['Alpha',ref],links(x)
        """)

    def test_direct_id_listing(self):
        self.case(r"""
            write.update_node(VAULT,'W1',old_text='[[Alpha]]',new_text='[['+a+']]',expect_hash=core.sha256_file(lookup(root)))
            before=brief()
            assert not organization.snapshot(VAULT,'W1')['issues']
            confirm(submit(before,change=split(root,branch('Build',a,b))))
            assert before['tree'][0]['items'][0]['id']==a
            assert a not in links(root) and len(finished_changes())==1
        """)

    def test_protect_after_interruption(self):
        self.case(r"""
            from osk import approval_acts,approvals
            one=submit(brief(),change=split(root,branch('Build',a),branch('Tests',b)))
            x,y=[r['hub_id'] for r in one['pending']['results']]
            reg='00_Scope/W1/Tests'
            with patch.object(node_moves,'review_move_locked',side_effect=PermissionError('locked directory')):
                try: confirm(one,change=transfer('reassign',root,x,y))
                except PermissionError: pass
            assert state()['pending_structure'][job['key']]['moves']
            approval_acts.protect(VAULT,reg,'preserve this subtree')
            before=files()
            dropped('Check protection')
            assert files()==before and approvals.containing_regions(VAULT,lookup(y))==[reg]
        """)

    def test_process_failure_vs_refusal(self):
        self.case(r"""
            from osk import growth, growth_daily, growth_ledger
            cmd = [sys.executable,'-c','raise SystemExit(1)']
            result = growth.run(VAULT,cmd,queues=['organization_jobs'],capture=False,limit=1,
                                daily={'day':date.today().isoformat(),'kind':'light'})
            assert result['returncode']==1 and not result['ok']
            assert growth_daily._after_batch('light',result,{'light':0},set(),{},[])=='worker_fault'
            assert not growth_ledger.daily_active(VAULT) and state()['review_queue']==[job]
        """)

    def test_interrupted_merge_with_new_note(self):
        self.case(r"""
            from osk import growth
            first=submit(brief(),change=split(root,branch('Build',a,b)))
            x=first['pending']['results'][0]['hub_id']
            with patch.object(node_moves,'review_move_locked',side_effect=PermissionError('locked')):
                try: confirm(first,change=transfer('merge',x,root,a,b,retire='note'))
                except PermissionError: pass
            extra=write.create_node(VAULT,'New','New','inbox','gpt-6-astra',space='00_Scope/W1/Build')
            before=state()['pending_structure']
            calls=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                calls.append(json.loads(text.splitlines()[-1]))
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':{'defer':True}}))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily={'day':'2026-09-09','kind':'light'})
            assert result['state']=='incomplete' and len(calls)==1
            assert calls[0]['interrupted']['id']==before[job['key']]['event']['id']
            assert 'pending' not in calls[0] and extra['id'] in str(calls[0])
            assert before==state()['pending_structure'] and len(history())==1
            assert lookup(extra['id']).parent==lookup(x).parent==home/'Build'
        """)

    def test_private_feedback_context(self):
        self.case(r"""
            from osk import growth,growth_ledger
            ref=core.posix_rel(lookup(a),VAULT.root)
            write.update_node(VAULT,'Delta',body='Path [['+ref+']]',expect_hash=core.sha256_file(lookup(d)))
            calls=[]
            change=split(root,branch('Build',a,b))
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                calls.append(data)
                packet={'defer':True} if 'rejected' in data else {'change':change}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':packet}))
                return None,0,None
            with patch.object(growth,'_launch',launch),patch('osk.worker_usage.limited') as limited:
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                  capture=False,limit=1,daily={'day':'2026-09-08','kind':'light'})
            assert result['state']=='incomplete' and not limited.called
            assert len(calls)==2 and 'rejected' in calls[1]
            assert 'Build' not in str(growth_ledger.ledger_records(VAULT))
            assert calls[1]['proposal']==change and a in calls[1]['rejected']
            assert 'Delta' not in calls[1]['rejected'] and ref not in calls[1]['rejected']
        """)

    def test_first_move_fault_does_not_starve_next(self):
        self.case(r"""
            from osk import growth
            target=VAULT.root/VAULT.domain/'Second'
            second=external(target/'Second.md')
            observe()
            external(target/'Topic.md')
            wire('Second','Topic')
            observe()
            day(15)
            activity.select(VAULT,observe(),enqueue=[second],skip=[])
            queue=state()['review_queue']
            assert not organization.pending(VAULT)
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                answer={'change':split(root,branch('Build',a,b))} if data['hub_id']==root else {'defer':True}
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer}))
                return None,0,None
            results=[]
            with patch.object(growth,'_launch',launch),patch.object(node_moves,'review_move_locked',side_effect=PermissionError('locked')):
                for n in (15,16):
                    day(n)
                    run=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],
                                   daily={'day':'2026-09-%02d'%n,'kind':'light'},capture=False,limit=1)
                    results.append((run['state'],run['progress']['none']))
            assert results==[('fault',[queue[0]['key']]), ('incomplete',[queue[1]['key']])],results
        """)

    def test_unrelated_sibling_during_reassessment(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a),branch('Docs',b)))
            node_moves.move_node(VAULT,'Delta',core.posix_rel(home/'Build',VAULT.root))
            view=brief()
            assert 'unconfirmed' in view
            write.create_node(VAULT,'New','New','inbox','gpt-6-astra',space='00_Scope/W1/Docs')
            two=submit(view,change=split(root,branch('More',c)))
            confirm(two)
            assert [e['id'] for e in finished_changes()]==[two['pending']['id']]
        """)

    def test_cleanup_after_worker_exit(self):
        self.case(r"""
            from osk import growth, growth_ledger
            import os
            rmdir = os.rmdir
            locked = []
            def hold(directory, *args, **kwargs):
                if Path(directory).name.startswith('osk-hub-'):
                    locked.append(Path(directory))
                    raise PermissionError('worker cwd still in use')
                return rmdir(directory, *args, **kwargs)
            packet = json.dumps({'osk_organization':{'defer':True}})
            with patch.object(os,'rmdir',hold):
                result=growth.run(VAULT,[sys.executable,'-c','print('+repr(packet)+')'],
                                  queues=['organization_jobs'],capture=False,limit=1,daily={'day':'2026-09-08','kind':'light'})
            assert locked and not any(p.is_file() for p in locked[0].rglob('*'))
            assert result['state']=='incomplete' and [r['kind'] for r in growth_ledger.ledger_records(VAULT)]==['plan','run']
        """)

    def test_amend_interrupted_merge_after_one_arrival(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            real=node_moves.review_move_locked
            def stop(idx,src,dest):
                if src.stem=='Beta':
                    raise PermissionError('busy')
                real(idx,src,dest)
            with patch.object(node_moves,'review_move_locked',side_effect=stop):
                try: confirm(one,change=transfer('merge',x,root,a,b,retire='note'))
                except PermissionError: pass
            assert lookup(a).parent==home and lookup(b).parent==home/'Build'
            new=write.create_node(VAULT,'Extra','Extra','data','gpt-6-astra',space='00_Scope/W1/Build')['id']
            saved=state()['pending_structure']
            view=brief()
            assert view['added_ids']==[new]
            rejected(lambda: submit(view,keep=[{'hub_id':root,'reason':'Leave it'}]))
            rejected(lambda: submit(view,change=transfer('merge',x,root,b,new,retire='note')))
            assert state()['pending_structure']==saved
            change=transfer('merge',x,root,a,b,new,retire='note')
            with patch.object(node_moves,'review_move_locked',wraps=real) as ops:
                arrived=submit(view,change=change)
            assert not any(call.args[1].stem=='Alpha' for call in ops.call_args_list)
            assert arrived['pending']['id']!=view['interrupted']['id']
            confirm(arrived)
            assert [r['kind'] for r in history()]==['split','merge','keep'] and finished_changes()[-1]['moved_ids']==[a,b,new]
            for nid in (a,b,new,x):
                assert lookup(nid).parent==home and links(root).count(lookup(nid).stem)==1
            assert not state()['review_queue'] and not state().get('pending_structure')
        """)

    def _interrupted_branch(self, code):
        self.case(r"""
            real=node_moves.review_move_locked
            with stop('Beta'):
                try: submit(brief(),change=split(root,branch('Build',a,b)))
                except PermissionError: pass
            x=state()['pending_structure'][job['key']]['event']['results'][0]['hub_id']
            p=lookup(x)
            src=p.read_text(encoding='utf8')
            assert '[[Beta]]' in src
        """ + code)

    def test_resume_split_rejects_a_duplicate_listing(self):
        self._interrupted_branch(r"""
            p.write_text(src+chr(10)+'- [[Beta]]'+chr(10),encoding='utf8')
            before=files()
            dropped('list a member twice')
            assert lookup(b).parent==home and files()==before
        """)

    def test_resume_split_rechecks_created_branch(self):
        self._interrupted_branch(r"""
            p.write_text(src.replace('[[Beta]]','').rstrip()+chr(10)+'keep this sentence'+chr(10),encoding='utf8')
            with patch.object(node_moves,'review_move_locked',wraps=real) as moves:
                after=brief()
            assert [call.args[1].stem for call in moves.call_args_list]==['Beta']
            assert links(x).count('Beta')==1 and 'keep this sentence' in p.read_text(encoding='utf8')
            confirm(after)
            assert len(finished_changes())==1 and not state()['review_queue']
        """)

    def test_dotted_paths_before_and_after_organization(self):
        self.case(r"""
            version=node('v6.2-spec')['id']
            ref=core.posix_rel(lookup(version),VAULT.root)[:-3]
            wire('Delta',ref)
            old=files()
            rejected(lambda: submit(brief(),change=split(root,branch('Build',version))))
            assert files()==old and graph.Index(VAULT).locate(ref)[0]==lookup(version)
            write.update_node(VAULT,'Delta',body='See [[v6.2-spec]]',expect_hash=core.sha256_file(lookup(d)))
            one=submit(brief(),change=split(root,branch('v6.2',a)))
            x=one['pending']['results'][0]['hub_id']
            entrance=core.posix_rel(lookup(x),VAULT.root)[:-3]
            p=lookup(root)
            p.write_text(p.read_text(encoding='utf8').replace('[[v6.2]]','[['+entrance+']]'),encoding='utf8')
            ref=core.posix_rel(home/'v6.2'/'v6.2-spec',VAULT.root)
            wire('v6.2',ref)
            confirm(confirm(one,change=transfer('reassign',root,x,version)))
            assert graph.Index(VAULT).locate(ref)[0]==lookup(version)
            assert links(x)==['Alpha',ref]
            write.create_node(VAULT,'Fresh','Fresh','ok','gpt-6-astra',space='00_Scope/W1/v6.2')
            assert 'v6.2' not in links(root) and links(root).count(entrance)==1
        """)

    def test_locked_activity_before_meta_or_queue_selection(self):
        self.case(r"""
            from osk import growth,growth_daily,growth_ledger
            more=VAULT.root/VAULT.domain/'Second'
            second=external(more/'Second.md')
            observe()
            external(more/'Topic.md')
            observe()
            day(16)
            assert any(item['hub_id']==second for item in observe())
            queue=state()['review_queue']
            external(home/'New.md')
            real_write=nodefile.write_file
            def locked(path,data,*args,**kwargs):
                if path == organization._state_path(VAULT):
                    raise PermissionError('private path')
                return real_write(path,data,*args,**kwargs)
            with patch.object(growth,'_launch') as launch,patch.object(nodefile,'write_file',locked):
                for exclude in ([],[hub_review.META]):
                    result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                      exclude=exclude,limit=1,daily={'day':'2026-09-16','kind':'light'})
                    done,errors,skipped={'light':0},[],set()
                    assert growth_daily._after_batch('light',result,done,skipped,{},errors)=='worker_fault'
                    assert done=={'light':0} and not skipped and errors and 'private path' not in str(errors)
                assert not launch.called and state()['review_queue']==queue
                assert not growth_ledger.ledger_records(VAULT)
            assert any(item['hub_id']==second for item in observe())
        """)

    def _moved_during_interruption(self, change, reason):
        """The rest of a split can never arrive. Release the cluster on the next run and log why."""
        self.case(r"""
            from osk import growth, growth_ledger, growth_status
            with stop('Beta'):
                try: submit(brief(),change=split(root,branch('Build',a,b)))
                except PermissionError: pass
            event=state()['pending_structure'][job['key']]['event']
            assert not organization.pending(VAULT,['W1'])
        """ + change + f"""
            reason={reason!r}
        """ + r"""
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                assert data['unconfirmed']==event['id'] and 'abandoned' not in data and 'interrupted' not in data
                (directory/'stdout.txt').write_text(json.dumps({'osk_organization':answer(data)}))
                return None,0,None
            def run(n, exclude=()):
                day(n)
                with patch.object(growth,'_launch',side_effect=launch) as agent:
                    result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,
                                      limit=1,exclude=exclude,daily={'day':activity.today().isoformat(),'kind':'light'})
                assert agent.call_count==1,result
                return result
            answer=lambda data: {'defer':True}
            first=run(9)
            assert first['abandoned']=={'decision':event['id'],'kind':'split','reason':reason,'arrived':1,'remaining':1}
            repair,=organization.pending(VAULT,['W1'])  # Repairs resume and take the next turn.
            answer=lambda data: {'keep':cluster_keep(data)}
            second=run(10,[repair['key']])
            assert second['ok'] and 'abandoned' not in second and not state()['review_queue']
            assert not state()['pending_structure'] and [e['kind'] for e in history()]==['keep']
            node('Later')
            assert totals()=={'2026-09-10':1}
            rows=[r for r in growth_ledger.ledger_records(VAULT) if r['kind']=='run']
            assert 'Beta' not in str(rows) and 'Build' not in str(rows)
            shown=growth_status._runs(growth_ledger.ledger_records(VAULT),None,growth_status._time('2100-01-01T00:00:00+09:00'))
            assert [i['abandoned']['reason'] for i in shown['items'] if 'abandoned' in i]==[
                'move.member_missing' if reason=='Missing structural member' else 'move.origin_changed']
        """)

    def test_renamed_member_releases_an_interrupted_cluster(self):
        self._moved_during_interruption("""
            assert node_moves.rename_node(VAULT,'Beta','Beta renamed')['ok']
        """, 'Unconfirmed move has a different origin')

    def test_deleted_member_releases_an_interrupted_cluster(self):
        self._moved_during_interruption("""
            lookup(b).unlink()
        """, 'Missing structural member')

    def test_merge_with_new_and_missing_members_starts_over(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            with stop('Beta'):
                try: confirm(one,change=transfer('merge',x,root,a,b,retire='note'))
                except PermissionError: pass
            new=write.create_node(VAULT,'Extra','Extra','data','gpt-6-astra',space='00_Scope/W1/Build')['id']
            assert brief()['added_ids']==[new]
            lookup(b).unlink()
            view=dropped('Missing structural member')
            assert view['abandoned']['arrived']==1 and 'interrupted' not in view and 'added_ids' not in view
            confirm(submit(view,change=transfer('merge',x,root,new,retire='note')))
            assert lookup(new).parent==lookup(x).parent==home
            assert [e['kind'] for e in finished_changes()]==['split','merge']
        """)

    def test_merge_with_new_member_and_attachment_starts_over(self):
        self.case(r"""
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            with stop('Beta'):
                try: confirm(one,change=transfer('merge',x,root,a,b,retire='note'))
                except PermissionError: pass
            write.create_node(VAULT,'Extra','Extra','data','gpt-6-astra',space='00_Scope/W1/Build')
            (home/'Build'/'diagram.png').write_bytes(b'attachment')
            view=dropped('Other files remain')
            assert submit(view,keep=cluster_keep(view)) is None and not state()['review_queue']
        """)

    def test_profile_reviewer_is_not_asked_to_resume_a_missing_member(self):
        self.profile_case(r"""
            with stop():
                try: submit(brief(),change=split(hub,branch('Details',ids[1])))
                except PermissionError: pass
            assert 'interrupted' in brief()
            lookup(ids[1]).unlink()
            view=dropped('Missing structural member')
            assert 'interrupted' not in view and 'profile_law' in view
        """)

    def test_attachment_allows_informed_keep(self):
        self.case(r"""
            from osk import growth,growth_ledger
            one=submit(brief(),change=split(root,branch('Build',a,b)))
            x=one['pending']['results'][0]['hub_id']
            file=home/'Build'/'private-diagram.png'
            file.write_bytes(b'attachment')
            change=transfer('merge',x,root,a,b,retire='archive')
            calls=[]
            def launch(vault,command,text,env,cwd,timeout,directory):
                data=json.loads(text.splitlines()[-1])
                calls.append(data)
                if len(calls)==1:
                    answer=dict(confirm=one['pending']['id'],assessment='Confirmed',change=change)
                else:
                    assert 'file' in data['rejected'].lower() and 'private-diagram' not in str(data)
                    assert data['proposal']==change
                    answer=dict(keep=[dict(hub_id=x,reason='Contains additional resources')]+cluster_keep(data))
                (directory/'stdout.txt').write_text(json.dumps(dict(osk_organization=answer)))
                return None,0,None
            with patch.object(growth,'_launch',launch):
                result=growth.run(VAULT,[sys.executable,'-c','pass'],queues=['organization_jobs'],capture=False,limit=1,daily=dict(day='2026-09-08',kind='light'))
            assert result['ok'] and len(calls)==2 and file.read_bytes()==b'attachment' and lookup(a).parent==home/'Build'
            assert [(e['kind'],e['hub_id']) for e in history()]==[('split',root),('keep',x),('keep',root)]
            assert not state()['review_queue']
            assert 'private-diagram' not in str(growth_ledger.ledger_records(VAULT))
        """)


if __name__=="__main__":
    unittest.main()
