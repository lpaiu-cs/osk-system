"""성장 실행의 수트의 바탕 — 임시 저장소를 세우고, 갈래들이 함께 쓰는 도우미를 둔다.

이 모듈을 읽는 것이 곧 격리다. 갈래 파일과 도는 파일은 엔진보다 이 모듈을 먼저 읽는다."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ENGINE = Path(__file__).resolve().parents[2]
BOOT = """
import json, sys
from pathlib import Path
from osk import cli, core, epoch, graph, growth, validate, write, contract, organization, cluster_gate, node_checks, node_moves, nodefile, growth_ledger, growth_plan, growth_reviews, worker_process, placement, topology
from osk.vault import Vault
VAULT = Vault.open()
epoch._measure = epoch.loaded  # tests/fixed_engine.py
validate.make_mini_vault(VAULT, VAULT.root)
def node(title, scope='W1', body=None):
    directory = VAULT.root / '00_Scope' / scope
    directory.mkdir(parents=True, exist_ok=True)
    if not (directory / (scope + '.md')).exists():
        original = (VAULT.root / '00_Scope/W1/W1.md').read_text(encoding='utf-8')
        original = original.split(chr(10)+'---'+chr(10),1)[0] + chr(10)+'---'+chr(10)+'# W1'+chr(10)
        (directory / (scope + '.md')).write_text(
            original.replace('260801-zzzz-w1ix', '260801-zzzz-' + scope.lower() + 'ix')
                    .replace('W1', scope), encoding='utf-8')
    result = write.create_node(VAULT, title, title, body or title + ' reusable observation',
                               'gpt-6-astra', space='00_Scope/' + scope)
    assert result['ok'], result
    hub = directory / (scope + '.md')
    old = contract.parse(hub).body
    write.update_node(VAULT, scope, body=old.rstrip() + chr(10) + '- [[' + title + ']]', expect_hash=core.sha256_file(hub))
    return next(s for c in growth_plan.plan(VAULT, 20)['candidates'] for s in c['sources']
                if s['name'] == title)
def old_node(title, body, scope='W1'):
    # a body in an old format, on disk as an older engine left it — the write surface no longer takes one in
    node(title, scope)
    p = VAULT.root / '00_Scope' / scope / (title + '.md')
    p.write_bytes(nodefile.render(contract.parse(p).meta, body))
def long_hub(scope='W1'):
    # 정리 검토는 신호가 있는 scope만 싣는다 — 6,000자를 넘는 허브는 구간 둘의 작업이 된다.
    hub = VAULT.root / '00_Scope' / scope / (scope + '.md')
    pad = (chr(10)*2).join('Section ' + str(i) + ' marker. ' + ('Entry overview ' + str(i) + ' ') * 200
                           for i in range(2))
    write.update_node(VAULT, scope, body=contract.parse(hub).body.rstrip() + chr(10)*2 + pad + chr(10)*2,
                      expect_hash=core.sha256_file(hub))
def stop_profile():
    # A profile review takes a worker to itself. Stop it where a fixture mixes queues in one run.
    from osk import person_review
    law = person_review.law_path(VAULT)
    if not law.exists():
        law.parent.mkdir()
        head = (VAULT.root / '00_Scope/W1/W1.md').read_text(encoding='utf-8').split('# W1')[0]
        for path, uid in ((law, 'p112'), (law.with_name(person_review.PROFILE + '.md'), 'p111')):
            path.write_text(head.replace('zzzz-w1ix', 'zzzz-' + uid) + '# ' + path.stem + chr(10)*2 + '[[' + law.stem + ']]',
                            encoding='utf-8')
def legacy(sid, transcript, scope='W1'):
    # Rewrite a fresh cursor as the full-capture engine (<= v4.1) left it: rounds stored
    # in _raw/. The daily worker reviews only these; original turns stay with their conversation.
    # `osk doctor --migrate` has moved the record into the root _cited/; the refs keep the old spelling.
    from osk import integration, raw, transcripts, conversation_capture, conversation_cite, conversation_review, conversation_state
    stop_profile()
    path = conversation_state.state_path(VAULT, 'claude', sid)
    s = conversation_state.load_state(VAULT, path, 'claude', sid)
    shown = list(transcripts.read(str(transcript), 'claude', sid)['dialogue_v1'].values())
    record = VAULT.root / '_cited' / '.records' / (s['record'] + '.txt')
    blocks = [raw.round_block(i, raw.escape_numeric_h2(r['user']), raw.escape_numeric_h2(r['agent']),
                         dialogue_id=r['id']) for i, r in enumerate(shown, 1)]
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(chr(10).join(blocks).encode('utf-8'))
    rel = '00_Scope/' + scope + '/_raw/.records/' + record.name
    s['rounds'] = [{'id': r['id'], 'ref': rel + '#' + str(i), 'completion': r['completion'],
                    'hash': core.sha256_bytes(b.rstrip(chr(10)).encode('utf-8'))}
                   for i, (r, b) in enumerate(zip(shown, blocks), 1)]
    s['snapshots'] = {conversation_state.snapshot(s): {'count': len(s['rounds']), 'prompt_count': s['prompt_count']}}
    conversation_state.save_state(path, s)
def register(planned=None):
    planned = growth_plan.plan(VAULT, 20) if planned is None else planned
    with core.mutation_lock(VAULT):
        return core.ledger_append(growth_ledger.ledger_path(VAULT), {'kind':'plan', **planned})
def no_value_all():
    manifest = register()
    for candidate in manifest['candidates']:
        growth_reviews.review(VAULT, candidate['key'], 'no_value', reason='No reusable synthesis in this exact set.', manifest=manifest['rid'])
def packet_worker(change='', wrapper='plain', code=0, org='complete', read='True'):
    # org: the organization review outcome; read: which review units u the worker read
    source = "import json,sys; from osk import core,growth,distillation,integration, conversation_capture, conversation_cite, conversation_review, conversation_state, growth_ledger, growth_plan, growth_reviews, worker_process; from osk.vault import Vault; VAULT = Vault.open(); worker_input=sys.stdin.read(); p=[r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]; q={'osk_reviews':{'manifest':p['rid'],'domain':[{'key':c['key'],'outcome':'no_value','reason':'No reusable synthesis in these compared sources.'} for c in p['candidates']],'scope':[{'key':j['key'],'outcome':'no_value','reason':'Only a completed one-off job.'} for j in p['scope_jobs']]}}; "
    if read != 'True':
        source += "p['organization_jobs']=json.loads(worker_input.splitlines()[-1])['organization_jobs']; "
    if change:
        source += change + '; '
    source += "from osk import organization; q['osk_reviews']['organization']=[{'key':j['key'],'outcome':'" + org + "','reason':'The fixture is one coherent, directly wired group.','intentional':[],'checked':[{'unit':u['unit'],'reason':'Known fixture claim and conditions'} for u in j['review_units'] if " + read + "]} for j in p['organization_jobs']]; "
    wrappers = {
        'plain': "print(json.dumps(q))",
        'codex': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'item.completed','item':{'type':'agent_message','text':json.dumps(q)}},{'type':'turn.completed'}]]",
        'codex_reconnected': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'error','message':'Reconnecting... 1/5 (Selected model is at capacity. Please try a different model.)'},{'type':'item.completed','item':{'type':'command_execution','aggregated_output':'ok'}},{'type':'error','message':'Reconnecting... 2/5 (stream disconnected before completion: os error 10054)'},{'type':'error','message':'Reconnecting... 3/5 (stream disconnected before completion: os error 11001)'},{'type':'item.completed','item':{'type':'agent_message','text':json.dumps(q)}},{'type':'turn.completed'}]]",
        'claude': "print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':json.dumps(q)}))",
        'codex_tool': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'item.completed','item':{'type':'command_execution','aggregated_output':json.dumps(q)}},{'type':'turn.completed'}]]",
        'codex_no_complete': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'item.completed','item':{'type':'agent_message','text':json.dumps(q)}}]]",
        'codex_turn_failed': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'turn.failed','error':{'message':'failed'}},{'type':'item.completed','item':{'type':'agent_message','text':json.dumps(q)}},{'type':'turn.completed'}]]",
        'codex_late_error': "[print(json.dumps(e)) for e in [{'type':'turn.started'},{'type':'item.completed','item':{'type':'agent_message','text':json.dumps(q)}},{'type':'turn.completed'},{'type':'error','message':'later failure'}]]",
        'claude_tool': "[print(json.dumps(e)) for e in [{'type':'user','message':{'content':[{'type':'tool_result','content':json.dumps(q)}]}},{'type':'result','subtype':'success','is_error':False,'result':'No final packet.'}]]",
        'claude_error': "print(json.dumps({'type':'result','subtype':'error_during_execution','is_error':True,'result':json.dumps(q)}))",
        # Claude Code 2.1.281 appends session metadata after the final result; a forked
        # conversation with background tasks is woken by their notifications and answers again.
        'claude_trailing': "[print(json.dumps(e)) for e in [{'type':'system','subtype':'init'},{'type':'assistant','message':{'content':[{'type':'text','text':'done'}]}},{'type':'result','subtype':'success','is_error':False,'result':json.dumps(q)},{'type':'system','subtype':'task_notification'},{'type':'rate_limit_event'},{'type':'system','subtype':'post_turn_summary'},{'type':'system','subtype':'task_summary'}]]",
        'claude_two_turns': "[print(json.dumps(e)) for e in [{'type':'result','subtype':'success','is_error':False,'result':'Monitoring the job.'},{'type':'system','subtype':'task_notification'},{'type':'system','subtype':'init'},{'type':'assistant','message':{'content':[{'type':'text','text':'done'}]}},{'type':'result','subtype':'success','is_error':False,'result':json.dumps(q)},{'type':'system','subtype':'task_summary'}]]",
        'claude_continued': "[print(json.dumps(e)) for e in [{'type':'result','subtype':'success','is_error':False,'result':json.dumps(q)},{'type':'assistant','message':{'content':[{'type':'text','text':'One more thing.'}]}},{'type':'system','subtype':'task_summary'}]]",
        # #420: the first answer holds two fences (unreadable); asked again with `--resume`, it gives the packet.
        # OSK_TEST_RESUME: `again` answers unreadably again, `fail` exits 3 when resumed, `manifest` first answers
        # a readable packet for another manifest.
        'claude_resume': "import os; mode=os.environ.get('OSK_TEST_RESUME','ok'); r='--resume' in sys.argv; r and open(os.path.join(os.environ['OSK_VAULT_ROOT'],'resumed.json'),'w').write(json.dumps(sys.argv[1:])); f=chr(96)*3; n=chr(10); bad='Two blocks.'+n+f+n+'x'+n+f+n+f+'json'+n+json.dumps(q)+n+f; other=json.dumps(dict(q,osk_reviews=dict(q['osk_reviews'],manifest='other'))); t=(bad if mode=='again' else json.dumps(q)) if r else (other if mode=='manifest' else bad); print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':'0001-retry-sess','result':t,'usage':{'input_tokens':2,'cache_read_input_tokens':90 if r else 10,'output_tokens':3}})); r and mode=='fail' and sys.exit(3)",
    }
    return source + wrappers[wrapper] + '; sys.exit(' + str(code) + ')'
"""

# Rechecks on a small graph. `fix` corrects a node, naming the bases whose recheck asked for it; without
# bases it is the user's own change. `daily` is a real scheduled run whose worker does `change`.
CHAIN = """
            from osk import rechecks, node_moves
            def mk(title, *bases, body=None):
                assert write.create_node(VAULT, title, title, body or title + ' relies on its bases.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': list(bases)} if bases else None)['ok']
            def cite(title, *bases):
                assert write.update_node(VAULT, title, add_edges={'derived-from': list(bases)})['ok']
            count = iter(range(1, 99))
            def fix(title, *bases):
                done = write.update_node(VAULT, title, old_text=title + ' ', new_text=title + ' v' + str(next(count)) + ' ',
                                         rechecked=list(bases) or None)
                assert done['ok'], done
            def same(title, *bases):
                assert write.update_node(VAULT, title, rechecked=list(bases))['rechecked'] == ['[[' + b + ']]' for b in bases]
            def jobs(scope=None):
                return sorted((j['node'], j['target'].strip('[]'), j['loop'])
                              for j in growth_plan._recheck_jobs(VAULT, graph.Index(VAULT), scope))
            def held():
                return [(h['node'], h['target'].strip('[]'), h['loop'])
                        for h in rechecks.report(VAULT, graph.Index(VAULT)).get('escalated', [])]
            def daily(*fixes, report=None):
                # fixes: (title, basis, ...) in the worker's order; a title alone is an edit that names no basis.
                # report: (outcome, title) — the worker's packet entry for that node's first job
                change = 'from osk import write'
                for title, *bases in fixes:
                    change += ('; done = write.update_node(VAULT, {0!r}, old_text={0!r} + " ", new_text={0!r} + " d{1} ", '
                               'rechecked={2!r}); assert done["ok"], done').format(title, next(count), bases or None)
                if report:
                    key = next(j['key'] for j in growth_plan._recheck_jobs(VAULT, graph.Index(VAULT)) if j['node'] == report[1])
                    entry = dict(key=key, outcome=report[0], reason='r', **({'proposal': 'p'} if report[0] == 'escalated' else {}))
                    change += "; q['osk_reviews']['recheck']=[" + repr(entry) + ']'
                run = growth.run(VAULT, [sys.executable, '-c', packet_worker(change)], limit=9,
                                 queues=['recheck_claim_jobs', 'recheck_jobs'], capture=False)
                assert run['returncode'] == 0 and not growth_ledger.run_failed(run), run
                return run
"""

# The same graph with a Git history, so a pair whose basis changed waits for the thesis gate first. `judge` answers all that
# waits and returns it; `another_device` judges the same changes the other way. `found` is (open pairs, waiting pairs).
GATE = CHAIN + """
            import subprocess
            def commit():
                for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'x']):
                    subprocess.run(['git', '-C', str(VAULT.root), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                                   check=True, capture_output=True)
            def judge(result, waiting=None):
                waiting = rechecks.claim_candidates(VAULT)[0] if waiting is None else waiting
                for c in waiting:
                    rechecks.record_claim(VAULT, c['target_key'], c['from_states'], c['target_state'], result, 'reason')
                return waiting
            def another_device(judged):
                judge('changed', judged)
            def rename(old, new):
                assert node_moves.rename_node(VAULT, old, new)['ok']
            def found():
                ready, waiting, _ = rechecks.classify(VAULT)
                return sorted(i['node'] for i in ready), sorted(n for c in waiting for n in c['citing_nodes'])
"""

# A -> B -> C -> A. The user changed A; the rechecks corrected B and C, and the change is back at A.
LOOP = """
            from osk import rechecks
            node('A')
            for title, basis in (('B', 'A'), ('C', 'B')):
                assert write.create_node(VAULT, title, title, title + ' relies on ' + basis + '.', 'gpt-6-astra',
                                         space='00_Scope/W1', edges={'derived-from': basis})['ok']
            write.update_node(VAULT, 'A', add_edges={'derived-from': 'C'})
            write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
            for title, basis in (('B', 'A'), ('C', 'B')):
                assert [(j['node'], j['loop']) for j in growth_plan.plan(VAULT, 3)['recheck_jobs']] == [(title, [])]
                write.update_node(VAULT, title, old_text=title + ' relies on', new_text=title + ' now relies on', rechecked=[basis])
"""

# B and C cite each other. The user changed C, a recheck corrected B, and the daily review sent the
# loop to the user — recorded by an engine that measured the 근거 section (v4.1.8). `V50_CARRY`
# first carries as v5.0.x did.
UPGRADE_CARRY = """
    from osk import rechecks, raw
    new_state = rechecks.state
    rechecks.state = lambda data, node=True: core.sha256_bytes(data[contract.body_offset(data):] if node else data)
    node('A')
    node('D')
    record = VAULT.root / ('_cited/.records/claude-c38d8ef2' + '0' * 24 + '.txt')
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(raw.round_block(1, 'independent observation', 'observed'), encoding='utf-8')
    evidence = chr(10).join(['', '', '# 관측', '', '- 2026-10-05 · `c38d8ef2#1` — an observation'])
    # B also cites D, listed first. Only C changed B
    for title, body, basis in (('C', 'C relies on B.', None), ('B', 'B relies on C.', ['D', 'C'])):
        assert write.create_node(VAULT, title, title, body + evidence, 'gpt-6-astra', space='00_Scope/W1',
                                 edges={'derived-from': basis} if basis else None)['ok']
    write.update_node(VAULT, 'C', add_edges={'derived-from': 'B'})
    write.update_node(VAULT, 'C', old_text='C relies on B.', new_text='C relies on revised B.')
    write.update_node(VAULT, 'B', old_text='B relies on C.', new_text='B relies on revised C.', rechecked=['C'])
    planned = growth_plan.plan(VAULT, 3)
    assert [(j['node'], j['loop']) for j in planned['recheck_jobs']] == [('C', ['B', 'C'])], planned['recheck_jobs']
    manifest = register({**planned, 'scope_jobs': []})
    assert growth_reviews.checkpoint(VAULT, {'osk_reviews': {'manifest': manifest['rid'], 'domain': [], 'scope': [],
        'recheck': [{'key': planned['recheck_jobs'][0]['key'], 'outcome': 'escalated',
                     'reason': 'The loop needs the user.', 'proposal': 'Change C later.'}]}})['ok']
    rechecks.state = new_state   # the upgrade
    def held():
        items = rechecks.candidates(VAULT, graph.Index(VAULT))[0]
        assert [(i['node'], i['loop'], 'escalated' in i) for i in items] == [('C', ['B', 'C'], True)], items
        assert not growth_plan.plan(VAULT, 3)['recheck_jobs'], 'the escalated check returned to the agent queue'
        assert [h['node'] for h in rechecks.report(VAULT, graph.Index(VAULT))['escalated']] == ['C']
    held()
    idx = graph.Index(VAULT)
    b = idx.locate('B')[0]
    if V50_CARRY:
        for basis in ('D', 'C'):
            t = idx.locate(basis)[0]
            core.ledger_append(rechecks.ledger_path(VAULT), rechecks._row(
                idx.node(b).id, rechecks.state(b.read_bytes()), idx.node(t).id, rechecks.state(t.read_bytes()),
                'unchanged', rechecks.CARRIED))
        held()
    assert rechecks.ensure_baseline(VAULT, carry=True) == (1 if V50_CARRY else 3), 'checks and review not both carried'
    review = core.ledger_read(growth_ledger.ledger_path(VAULT))[-1]
    assert review['kind'] == 'recheck_review' and (review['reason'], review['proposal']) == (
        'The loop needs the user.', 'Change C later.'), review
    held()
    # Another device carried the same review before the two synced: a sibling row, equal but for its id.
    with open(growth_ledger.ledger_path(VAULT), 'a', encoding='utf-8') as f:
        f.write(json.dumps({**review, 'rid': core._next_rid(review['rid'])}, ensure_ascii=False) + chr(10))
    held()
    # an observation section is not a related state — editing the cited node's, then the citing node's
    write.update_node(VAULT, 'B', old_text='— an observation', new_text='— an observation, reworded')
    held()
    write.update_node(VAULT, 'C', old_text='— an observation', new_text='— an observation, reworded')
    held()
    assert rechecks.ensure_baseline(VAULT, carry=True) == 0, 'a carried record was carried again'
    write.update_node(VAULT, 'C', rechecked=['B'])   # the user's decision
    assert not rechecks.report(VAULT, graph.Index(VAULT)), rechecks.report(VAULT, graph.Index(VAULT))
"""

# B was corrected by a recheck, then A changed again: no pair of B is complete or carried, yet the
# loop must still be found after the upgrade and after an evidence edit (#183 review).
UPGRADE_NO_PAIR = """
    from osk import rechecks, raw
    new_state = rechecks.state
    rechecks.state = lambda data, node=True: core.sha256_bytes(data[contract.body_offset(data):] if node else data)
    node('A')
    record = VAULT.root / ('_cited/.records/claude-c38d8ef2' + '0' * 24 + '.txt')
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(raw.round_block(1, 'independent observation', 'observed'), encoding='utf-8')
    evidence = chr(10).join(['', '', '# 관측', '', '- 2026-10-05 · `c38d8ef2#1` — an observation'])
    for title, body, basis in (('B', 'B relies on A.', 'A'), ('C', 'C relies on B.', 'B')):
        assert write.create_node(VAULT, title, title, body + evidence, 'gpt-6-astra', space='00_Scope/W1',
                                 edges={'derived-from': basis})['ok']
    write.update_node(VAULT, 'A', add_edges={'derived-from': 'B'})
    write.update_node(VAULT, 'A', old_text='A reusable observation', new_text='A revised observation')
    write.update_node(VAULT, 'B', old_text='B relies on A.', new_text='B relies on revised A.', rechecked=['A'])
    write.update_node(VAULT, 'A', old_text='A revised observation', new_text='A twice revised observation')
    rechecks.state = new_state   # the upgrade
    loops = lambda: {i['node']: i['loop'] for i in rechecks.candidates(VAULT, graph.Index(VAULT))[0]}
    assert loops() == {'A': ['A', 'B'], 'B': [], 'C': []}, loops()
    assert rechecks.ensure_baseline(VAULT, carry=True) == 0
    write.update_node(VAULT, 'B', old_text='— an observation', new_text='— an observation, reworded')
    assert loops() == {'A': ['A', 'B'], 'B': [], 'C': []}, loops()
"""


def on_every_system(test):
    """Windows와 macOS에서도 돌릴 시험의 표시다(`test_growth_workers.py`). git이나 다른 프로세스를 스스로 띄우는 시험과 작업자가
    실패로 끝난 뒤를 보는 시험에 붙인다 — 거기서 읽는 것은 OS마다 다를 수 있다. 작업자가 답만 돌려주는 시험에는 붙이지 않는다."""
    test.on_every_system = True
    return test


def runs_on_every_system(case):
    return hasattr(getattr(case, case._testMethodName), "on_every_system")


class MiniVaultCase(unittest.TestCase):
    def check_case(self, source):
        with tempfile.TemporaryDirectory(prefix="osk-growth-test-") as sandbox:
            # Some harness transcripts must live outside the mini-vault. Keep those siblings private to this case.
            directory = os.path.join(sandbox, "vault")
            os.mkdir(directory)
            env = dict(os.environ, OSK_VAULT_ROOT=directory, PYTHONPATH=str(ENGINE),
                       PYTHONDONTWRITEBYTECODE="1", TEMP=directory, TMP=directory, OSK_HOOK_WORKER="0")
            result = subprocess.run([sys.executable, "-B", "-c", BOOT + textwrap.dedent(source)],
                                    env=env, cwd=directory, capture_output=True,
                                    text=True, encoding="utf-8", timeout=90,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
