"""Update consent is a one-use checkpoint bound to the actual changeset."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ENGINE = Path(__file__).resolve().parents[1]


class UpdateReviewTests(unittest.TestCase):
    def test_release_entrypoint_accepts_noninteractive_apply(self):
        sys.path.insert(0, str(ENGINE))
        from osk import release
        from osk.vault import Vault
        from unittest import mock
        with mock.patch.object(release.sys.stdin, 'isatty', return_value=False), \
                mock.patch.object(release, 'run', return_value={'applied': True}) as run, \
                mock.patch('builtins.print'), \
                mock.patch('builtins.input', side_effect=AssertionError('interactive prompt')):
            release.main(['--version', 'v9.21.0', '--apply'])
        run.assert_called_once_with(Vault.open(), 'v9.21.0', True)

    def test_checkpoint_and_governance_acceptance(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import json, time
from pathlib import Path
from unittest import mock
from osk import approvals, core, update, daemon_control, update_plan, update_source, update_state, update_txn, approval_acts, region_tree
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
(root / '_governance').mkdir(parents=True)
(root / '_governance/Policy.md').write_text('old')
approval_acts.protect(VAULT, '_governance')
bundle = root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
manifest = bundle / '_governance/_engine/scripts/publish-manifest.txt'
manifest.write_text('MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('new')
def attest(version):
    files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
             for p in bundle.rglob('*') if p.is_file() and p.name != 'release.json'}
    (bundle / 'release.json').write_text(json.dumps({'version': version, 'files': files}))
attest('v9.21.0')
def run(**kw):
    return update.run(VAULT, source='bundle', bundle=str(bundle), **kw)
preview = run(adopt=True)
assert preview['applied'] is False and 'review_id' in preview
assert not core.local_lock_path('osk-update-confirmation.json', VAULT.root).exists()
before = approvals.ledger_path(VAULT).read_bytes()
# First call does not acquire the daemon lock or write instance payloads.
with mock.patch('osk.sync_status.lock_path', side_effect=AssertionError('daemon touched')):
    first = run(apply=True, adopt=True)
assert first['approval_required'] and not first['ok']
assert '명시적 재승인' in first['instruction'] and '재시작' in first['instruction']
assert (root / '_governance/Policy.md').read_text() == 'old'
assert approvals.ledger_path(VAULT).read_bytes() == before
assert not update_txn.txn_manifest(VAULT).exists()
# Local drift invalidates the checkpoint even for the same command.
(root / '_governance/Policy.md').write_text('changed while waiting')
second = run(apply=True, adopt=True)
assert second['approval_required'] and second['review_id'] != first['review_id']
# This retry represents the explicit user response to the new plan.
applied = run(apply=True, adopt=True)
assert applied['applied'] and applied['governance_accepted'], applied
assert approvals.state(VAULT, '_governance') == 'clean'
assert (root / '_governance/Policy.md').read_text() == 'new'
assert (root / '_governance/Policy.md.local-v9.21.0').read_text() == 'changed while waiting'
assert not core.local_lock_path('osk-update-confirmation.json', VAULT.root).exists()
# Each update asks again; a release label alone does not identify bytes.
(bundle / '_governance/Policy.md').write_text('next')
attest('v9.21.1')
third = run(apply=True)
assert third['approval_required']
(bundle / '_governance/Policy.md').write_text('different same version')
attest('v9.21.1')
fourth = run(apply=True)
assert fourth['approval_required'] and third['review_id'] != fourth['review_id']
# Expired or malformed tickets never authorize a write.
ticket = core.local_lock_path('osk-update-confirmation.json', VAULT.root)
ticket.write_text(json.dumps({'review_id': fourth['review_id'], 'at': time.time()-3601}))
assert run(apply=True)['approval_required']
ticket.write_text('[]')
assert run(apply=True)['approval_required']
# Consent is consumed even on an apply-lock failure.
with mock.patch('osk.sync_status.lock_path', side_effect=update_state.UpdateError('daemon busy')):
    try: run(apply=True)
    except update_state.UpdateError: pass
    else: raise AssertionError('expected lock failure')
assert run(apply=True)['approval_required']
# A failure after acceptance restores both approval and framework bytes.
old_ledger = approvals.ledger_path(VAULT).read_bytes()
old_policy = (root / '_governance/Policy.md').read_bytes()
real_accept = approval_acts.approve_locked
def fail_after_accept(*args, **kw):
    real_accept(*args, **kw)
    raise OSError('injected failure after approval')
with mock.patch.object(approval_acts, 'approve_locked', side_effect=fail_after_accept):
    try: run(apply=True)
    except update_state.UpdateError as e: assert '원상복구' in str(e)
    else: raise AssertionError('expected rollback')
assert approvals.ledger_path(VAULT).read_bytes() == old_ledger
assert (root / '_governance/Policy.md').read_bytes() == old_policy
assert approvals.state(VAULT, '_governance') == 'clean'
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_apply_stops_and_restarts_the_vault_daemon(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import subprocess, sys
from unittest import mock
from osk import core, update, daemon_control, update_plan, update_source, update_state, update_txn
from osk.vault import Vault
VAULT = Vault.open()
from osk._portalock import lock_exclusive, unlock
engine = VAULT.root / '_governance/_engine'
engine.mkdir(parents=True)
fake = engine / 'sync_daemon.py'
fake.write_text("import time\nfrom osk import core\nfrom osk.vault import Vault\nVAULT = Vault.open()\nfrom osk._portalock import lock_exclusive\n"
                "f = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')\n"
                "lock_exclusive(f, blocking=False)\nprint('ready', flush=True)\ntime.sleep(300)\n")
daemon = subprocess.Popen([sys.executable, str(fake)], stdout=subprocess.PIPE, text=True)
try:
    assert daemon.stdout.readline().strip() == 'ready'
    assert daemon.pid in daemon_control.daemon_pids(VAULT)
    info = {}
    with mock.patch.object(daemon_control, 'DAEMON_RESTART_WAIT', 1):
        with daemon_control.daemon_stopped(VAULT, info):
            assert daemon.wait(timeout=30) is not None, 'daemon still running during apply'
            rival = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
            try:
                lock_exclusive(rival, blocking=False)
            except OSError:
                pass            # held by the update, so a relaunched daemon cannot start
            else:
                raise AssertionError('singleton not held during apply')
            finally:
                rival.close()
    assert daemon.pid in info['stopped'], info
    # A temp vault has no scheduled task or service, so the restart is reported, not faked.
    assert info['restarted'] is False and info['note'], info
    probe = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
    lock_exclusive(probe, blocking=False)
    unlock(probe)
    probe.close()
    # A held singleton with no matching daemon process is refused, not guessed at.
    holder = open(core.local_lock_path('osk-sync.lock', VAULT.root), 'w')
    lock_exclusive(holder, blocking=False)
    try:
        with daemon_control.daemon_stopped(VAULT, {}):
            raise AssertionError('entered without the singleton')
    except update_state.UpdateError as e:
        assert '프로세스를 찾지 못했다' in str(e), e
    finally:
        unlock(holder)
        holder.close()
finally:
    if daemon.poll() is None:
        daemon.kill()
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


    def test_apply_reports_vault_health_before_and_after(self):
        """An applied update says which validator failures it brought and which were already there."""
        with tempfile.TemporaryDirectory() as td:
            script = r"""
import contextlib, io, json, time
from types import SimpleNamespace
from unittest import mock
from osk import cli, core, doctor, update, update_health, validate
from osk.vault import Vault
VAULT = Vault.open()
VAULT.root.mkdir(parents=True, exist_ok=True)

# The validator keeps the shown list short but reports the real count; doctor shows that count.
errs = [f'n{i}: bad' for i in range(25)]
s = validate._Suite(VAULT, cli.published_tools)
s.ok('근거 절', errs)
assert len(s.rep['fail'][0]['근거 절']) == 20 and s.rep['fail_counts'] == {'근거 절': 25}, s.rep
s = validate._Suite(VAULT, cli.published_tools, full=True)
s.ok('근거 절', errs)
assert len(s.rep['fail'][0]['근거 절']) == 25 and s.rep['fail_counts'] == {'근거 절': 25}, s.rep
capped = {'pass': [], 'fail': [{'근거 절': errs[:20]}], 'fail_counts': {'근거 절': 25}, 'skipped': [],
          'verdict': 'FAIL'}
with mock.patch.object(validate, 'run', return_value=capped):
    items = doctor.vault(VAULT, cli.published_tools)[0]['items']
shown = next(i for i in items if i['check'] == '검증 근거 절')['detail']
assert shown == '25건 — n0: bad / n1: bad / n2: bad 외 22건', shown

# `doctor --health` is the uncapped state; the update reads it from a separate process.
here = doctor.health(VAULT, cli.published_tools)
assert set(here) == {'verdict', 'failures', 'migrations', 'repairs'}, here
assert doctor.health(VAULT, cli.published_tools, migrations=False)['migrations'] == {}
child = update_health.measure(VAULT, migrations=False)
assert 'error' not in child and child['verdict'] == here['verdict'], child
assert child['failures'] == here['failures'], child

# Failures only the new engine reports are `introduced`; those on both sides are `preexisting`.
# The same wording twice is two failures.
B = {'verdict': 'FAIL', 'failures': {'근거 절': ['a: x', 'a: x', 'b: y']}, 'migrations': {}}
A = {'verdict': 'FAIL', 'failures': {'근거 절': ['a: x', 'a: x', 'a: x', 'c: z'], '새 검사': ['n: new']},
     'migrations': {'이행': 4}}
c = update_health.compare(B, A)
assert c['before'] == {'verdict': 'FAIL', 'failures': 3} and c['after'] == {'verdict': 'FAIL', 'failures': 5}, c
assert c['introduced'] == {'근거 절': {'count': 2, 'examples': ['a: x', 'c: z']},
                           '새 검사': {'count': 1, 'examples': ['n: new']}}, c
assert c['preexisting'] == {'근거 절': 2} and c['resolved'] == 1 and c['migrations'] == {'이행': 4}, c
assert all(word in c['instruction'] for word in ('introduced', 'preexisting', 'doctor --migrate')), c
many = update_health.compare({**B, 'failures': {}}, {**B, 'failures': {'근거 절': [f'n{i}' for i in range(9)]}})
assert many['introduced'] == {'근거 절': {'count': 9, 'examples': ['n0', 'n1', 'n2']}}, many
PASS = {'verdict': 'PASS', 'failures': {}, 'migrations': {}}
clean = update_health.compare(PASS, PASS)
assert clean['introduced'] == {} and clean['preexisting'] == {} and clean['resolved'] == 0, clean
assert clean['instruction'] == '갱신 앞뒤 점검에 걸린 것이 없다.', clean
same = update_health.compare(B, B)
assert same['introduced'] == {} and 'introduced' not in same['instruction'], same
assert '이번 갱신 때문이 아니다' in same['instruction'], same
# A side that could not be measured is said so, never guessed.
assert update_health.compare(B, {'error': 'boom'}) == {'error': 'boom', 'instruction': update_health.UNCHECKED}
half = update_health.compare({'error': 'old engine'}, A)
assert half['before'] == {'error': 'old engine'} and half['unsplit'] == {'근거 절': 4, '새 검사': 1}, half
assert 'introduced' not in half and 'preexisting' not in half and half['migrations'] == {'이행': 4}, half
assert half['instruction'].startswith(update_health.UNSPLIT) and 'doctor --migrate' in half['instruction'], half
assert update_health.compare({'error': 'old engine'}, PASS)['instruction'] == '갱신 앞뒤 점검에 걸린 것이 없다.'

# A live confirmation ticket is what makes an `--apply` able to write.
ticket = core.local_lock_path(update.CONFIRMATION, VAULT.root)
assert update.confirmed(VAULT) is None
update.confirm(VAULT, 'rid')
assert update.confirmed(VAULT) == 'rid'
ticket.write_text(json.dumps({'review_id': 'rid', 'at': time.time() - 3601}))
assert update.confirmed(VAULT) is None
ticket.write_text('[]')
assert update.confirmed(VAULT) is None
update.withdraw(VAULT)

# Only a run that can apply measures, and only an applied run reports.
calls = []
def measure(vault, migrations=True):
    calls.append(migrations)
    return B if len(calls) == 1 else A
args = SimpleNamespace(source=None, to=None, bundle=None, apply=True, adopt=False)
with mock.patch.object(update_health, 'measure', side_effect=measure), \
        mock.patch.object(update, 'run', return_value={'approval_required': True}) as run:
    rep = update._run_measured(VAULT, args)             # no ticket: this run only plans
    assert calls == [] and 'health' not in rep, (calls, rep)
    update.confirm(VAULT, 'rid')
    rep = update._run_measured(VAULT, args)             # confirmed, but the plan changed under the lock
    assert calls == [False] and 'health' not in rep, (calls, rep)
    calls.clear()
    run.return_value = {'applied': True}
    rep = update._run_measured(VAULT, args)             # before without migrations, after with them
    assert calls == [False, True] and rep['health'] == update_health.compare(B, A), (calls, rep)
    calls.clear()
    args.apply = False
    run.return_value = {'applied': True}                # a fresh report: the last one already carries `health`
    assert 'health' not in update._run_measured(VAULT, args) and calls == []    # a report-only run never measures
update.withdraw(VAULT)

# End to end: the command line plans first, then applies and carries the comparison.
bundle = VAULT.root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
(bundle / '_governance/_engine/scripts/publish-manifest.txt').write_text(
    'MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('v1')
files = {p.relative_to(bundle).as_posix(): core.sha256_file(p) for p in bundle.rglob('*') if p.is_file()}
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.51.0', 'files': files}))
def command():
    out, code = io.StringIO(), 0
    with contextlib.redirect_stdout(out):
        try:
            update.main(['--from', str(bundle), '--apply'])
        except SystemExit as e:
            code = e.code
    return code, json.loads(out.getvalue())
code, rep = command()
assert code == 2 and rep['approval_required'] and 'health' not in rep, rep
code, rep = command()
assert not code and rep['applied'], rep
h = rep['health']
assert set(h) == {'before', 'after', 'introduced', 'preexisting', 'resolved', 'migrations', 'repairs',
                  'instruction'}, h
brought = sum(v['count'] for v in h['introduced'].values())
kept = sum(h['preexisting'].values())
assert h['after']['failures'] == kept + brought and h['before']['failures'] == kept + h['resolved'], h
"""
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=180)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


    def test_governance_protection_is_part_of_the_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            script = r'''
import json
from unittest import mock
from osk import approvals, core, update, daemon_control, update_plan, update_source, update_state, update_txn, approval_acts, region_tree
from osk.vault import Vault
VAULT = Vault.open()
root = VAULT.root
bundle = root.parent / 'bundle'
(bundle / '_governance/_engine/scripts').mkdir(parents=True)
(bundle / '_governance/_engine/scripts/publish-manifest.txt').write_text(
    'MAP _governance/ -> _governance/\nSKEL 00_Scope/\n')
(bundle / '_governance/Policy.md').write_text('v1')
files = {p.relative_to(bundle).as_posix(): core.sha256_file(p)
         for p in bundle.rglob('*') if p.is_file()}
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.0', 'files': files}))
for rel in files:                      # a fresh clone: same bytes, no baseline yet
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes((bundle / rel).read_bytes())
def run():
    rep = update.run(VAULT, source='bundle', bundle=str(bundle), apply=True)
    return update.run(VAULT, source='bundle', bundle=str(bundle), apply=True) \
        if rep.get('approval_required') else rep
# An install that an older engine already baselined (no protect step) gets
# protected by rerunning the same release: nothing to write but the protect row.
real_review = update._governance_review
def older_engine(*a):
    out = real_review(*a)
    out.pop('protect', None)
    return out
with mock.patch.object(update, '_governance_review', side_effect=older_engine):
    rep = run()
assert rep['applied'] and rep['governance_protected'] is None, rep
assert approvals.state(VAULT, '_governance') == 'unprotected'
real = approval_acts.protect
def fail_after_protect(*a, **kw):
    real(*a, **kw)
    raise OSError('injected failure after protect')
with mock.patch.object(approval_acts, 'protect', side_effect=fail_after_protect):
    try: run()
    except update_state.UpdateError as e: assert '원상복구' in str(e), e
    else: raise AssertionError('expected rollback')
assert not approvals.ledger_path(VAULT).exists() and approvals.state(VAULT, '_governance') == 'unprotected'
assert update_state.current_version(VAULT) == 'v9.41.0'
rep = run()
assert rep['governance_protected'] == 'established' and rep['applied_files'] == 0, rep
assert approvals.state(VAULT, '_governance') == 'clean'
# A later update of a protected region is acceptance, not a second protect.
(bundle / '_governance/Policy.md').write_text('v2')
files['_governance/Policy.md'] = core.sha256_file(bundle / '_governance/Policy.md')
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.1', 'files': files}))
rep = run()
assert rep['governance_accepted'] and rep['governance_protected'] is None, rep
assert [r['kind'] for r in approvals.records(VAULT)] == ['protect', 'approve']
# A region the user released is not re-protected by an update.
approval_acts.unprotect(VAULT, '_governance')
(bundle / '_governance/Policy.md').write_text('v3')
files['_governance/Policy.md'] = core.sha256_file(bundle / '_governance/Policy.md')
(bundle / 'release.json').write_text(json.dumps({'version': 'v9.41.2', 'files': files}))
rep = run()
assert rep['governance_protected'] == 'released', rep
assert approvals.state(VAULT, '_governance') == 'unprotected'
'''
            result = subprocess.run([sys.executable, '-c', script],
                                    env=dict(os.environ, OSK_VAULT_ROOT=str(Path(td) / 'vault'),
                                             PYTHONPATH=str(ENGINE)),
                                    capture_output=True, text=True, encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

if __name__ == '__main__':
    unittest.main()
