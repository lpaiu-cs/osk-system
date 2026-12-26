"""Exercise the publication shell with a local gh stand-in; never contact GitHub."""
from pathlib import Path
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
import zipfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcp_process import spawn_owned

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / '.github/workflows/release.yml'
CI_WORKFLOW = ROOT / '.github/workflows/ci.yml'
SYNC_WORKFLOW = ROOT / '.github/workflows/sync-relay.yml'
SUITES = ROOT / '_governance/_engine/tests/regression/suites.py'
BASH = (Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/bin/bash.exe'
        if os.name == 'nt' else shutil.which('bash'))
SHA = 'a' * 40
STUB = r'''
gh() {
  printf '%s\n' "$*" >> "$CALLS"
  case "$*" in
    *"/actions/workflows/release.yml/runs?"*"status=success"*)
      if [ "${RUNS_FAILURE:-0}" = 1 ]; then
        printf 'gh: Resource not accessible by integration (HTTP 403)\n' >&2
        return 1
      fi
      printf '%s' "$RUNS" ;;
    *"/releases?per_page=100"*)
      if [ "${RELEASE_LOOKUP_FAILURE:-0}" = 1 ]; then
        printf 'gh: Service Unavailable (HTTP 503)\n' >&2
        return 1
      fi
      if [ -n "${EXISTING_RELEASE:-}" ]; then
        printf '%s\n' "$EXISTING_RELEASE"
      fi ;;
    *"contents/release.json?ref="*) printf '%s' "$ATTESTATION" ;;
    *"git/matching-refs/"*)
      if [ "$REF_FAILURE" = 1 ]; then return 1; fi
      printf '%s' "$EXISTING" ;;
    *"releases/generate-notes"*) printf 'Release notes\n' ;;
    *"git/ref/heads/main"*)
      if [ "$MAIN_FAILURE" = 1 ]; then return 1; fi
      printf '%s' "$MAIN_SHA" ;;
    "release create "*|"release upload "*)
      if [ -n "${SAVE_ASSETS:-}" ]; then
        mkdir -p "$SAVE_ASSETS"
        prev=""
        for arg in "$@"; do
          if [ "$prev" = "--notes-file" ] && [ -n "${SAVE_NOTES:-}" ]; then
            cp "$arg" "$SAVE_NOTES"
          fi
          case "$arg" in
            *.tar.gz|*.zip) cp "$arg" "$SAVE_ASSETS/" ;;
          esac
          prev="$arg"
        done
      fi
      case "$*" in
        "release create "*) return "$RELEASE_FAILURE" ;;
        "release upload "*) return "${UPLOAD_FAILURE:-0}" ;;
      esac ;;
    "release edit "*) return "${EDIT_FAILURE:-0}" ;;
    *) printf 'Unexpected gh call\n' >&2; return 1 ;;
  esac
}
'''


def _run_command(command, *, cwd, env, timeout=30):
    options = dict(cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   text=True, encoding='utf-8')
    if os.name != 'nt':
        return subprocess.run(command, timeout=timeout, **options)

    # Git Bash and the venv launcher both spawn children. Killing just bash
    # leaves them holding the capture pipes, so even the timeout can hang.
    proc, stop = spawn_owned(command, **options)
    with proc:
        try:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            finally:
                stop()
        except subprocess.TimeoutExpired as exc:
            exc.stdout, exc.stderr = proc.communicate()
            raise
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def holds(condition, **contexts):
    """Evaluate a job's `if:` with plain values. Covers only the operators and functions the two workflows use."""
    source = re.sub(r'!(?!=)', ' not ', condition).replace('&&', ' and ').replace('||', ' or ')
    names = json.loads(json.dumps(contexts), object_hook=lambda d: types.SimpleNamespace(**d))
    return bool(eval(source, {'__builtins__': {}, 'cancelled': lambda: False,
                              'endsWith': lambda text, end: (text or '').endswith(end)}, vars(names)))


@unittest.skipUnless(WORKFLOW.exists() and BASH and Path(BASH).exists(), 'canonical workflow and bash required')
class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        self.jobs = self.workflow['jobs']
        self.steps = self.jobs['mirror']['steps']
        self.step = next(step for step in self.steps if 'run' in step)

    def _stage_checkout(self, dest: Path, version: str, checkout_att_bytes: bytes | None = None) -> bytes:
        (dest / '_governance/_engine/scripts').mkdir(parents=True)
        shutil.copytree(ROOT / '_governance/_engine/osk', dest / '_governance/_engine/osk',
                        ignore=shutil.ignore_patterns('__pycache__'))
        (dest / '_governance/_engine/scripts/publish-manifest.txt').write_text(
            'MAP  _governance/ -> _governance/\n'
            'MAP  docs/ -> docs/\n'
            'MAP  osk-cli.sh -> osk-cli.sh\n'
            'KEEP .github/workflows/ci.yml\n'
            'KEEP .github/workflows/release.yml\n'
            'KEEP .gitignore\n'
            'KEEP LICENSE\n'
            'KEEP release.json\n'
            'DENY _ledger/\n'
            'DENY __pycache__/\n'
            'SKEL 00_Scope/\n'
            'SKEL 00_Domain/\n'
            'SKEL 00_Person/\n',
            encoding='utf-8',
        )
        (dest / 'docs').mkdir()
        (dest / 'docs/SETUP.md').write_text('# setup\n', encoding='utf-8')
        (dest / 'osk-cli.sh').write_text('#!/bin/sh\n', encoding='utf-8')
        (dest / '.gitignore').write_text('.venv/\n.osk/\n', encoding='utf-8')
        (dest / 'LICENSE').write_text('MIT\n', encoding='utf-8')
        (dest / '.github/workflows').mkdir(parents=True)
        (dest / '.github/workflows/ci.yml').write_text('name: ci\n', encoding='utf-8')
        (dest / '.github/workflows/release.yml').write_text('name: release\n', encoding='utf-8')
        files = {}
        for p in sorted(dest.rglob('*')):
            if p.is_file():
                rel = p.relative_to(dest).as_posix()
                files[rel] = 'sha256:' + hashlib.sha256(p.read_bytes()).hexdigest()
        att_bytes = json.dumps({'version': version, 'files': files}).encode()
        (dest / 'release.json').write_bytes(att_bytes if checkout_att_bytes is None else checkout_att_bytes)
        return att_bytes

    def run_publication(self, *, tag='v4.0.0', version='v4.0.0', existing='', ref_failure='0',
                        release_lookup_failure='0',
                        release_failure='0', upload_failure='0', edit_failure='0',
                        main_sha=SHA, main_failure='0',
                        server_url='https://github.com',
                        checkout_att_bytes: bytes | None = None,
                        existing_release: dict | str | None = None):
        with tempfile.TemporaryDirectory(prefix='osk-release-workflow-') as td:
            path = Path(td)
            checkout = path / 'checkout'
            assets = path / 'assets'
            notes_out = path / 'notes.md'
            att_bytes = self._stage_checkout(checkout, version, checkout_att_bytes)
            calls = path / 'calls.txt'
            env = dict(TAG=tag, COMMIT=SHA, REPO='fixture/repo',
                       SERVER_URL=server_url,
                       CALLS=calls.as_posix(), SAVE_ASSETS=assets.as_posix(),
                       SAVE_NOTES=notes_out.as_posix(),
                       EXISTING=existing, REF_FAILURE=ref_failure,
                       RELEASE_LOOKUP_FAILURE=release_lookup_failure,
                       RELEASE_FAILURE=release_failure, UPLOAD_FAILURE=upload_failure,
                       EDIT_FAILURE=edit_failure, MAIN_SHA=main_sha, MAIN_FAILURE=main_failure,
                       EXISTING_RELEASE=(existing_release if isinstance(existing_release, str)
                                         else (json.dumps(existing_release) if existing_release is not None else '')),
                       ATTESTATION=base64.b64encode(att_bytes).decode())
            proc = self._run_step(path, checkout, self.step['run'], env)
            members = {}
            if assets.is_dir():
                for arc in sorted(assets.iterdir()):
                    if arc.name.endswith('.tar.gz'):
                        with tarfile.open(arc, 'r:gz') as tf:
                            members[arc.name] = sorted(tf.getnames())
                    elif arc.name.endswith('.zip'):
                        with zipfile.ZipFile(arc) as zf:
                            members[arc.name] = sorted(zf.namelist())
            self.last_notes = notes_out.read_text(encoding='utf-8') if notes_out.exists() else ''
            return proc, calls.read_text(encoding='utf-8').splitlines() if calls.exists() else [], members

    def _run_step(self, path: Path, checkout: Path, run: str, env: dict):
        script = path / 'step.sh'
        script.write_text(STUB + run, encoding='utf-8', newline='\n')
        # The workflow uses python3; point the shell at this test's interpreter.
        wrapper = path / 'python3'
        wrapper.write_text('#!/bin/sh\nexec "' + Path(sys.executable).as_posix() + '" "$@"\n',
                           encoding='utf-8', newline='\n')
        wrapper.chmod(0o755)
        # Give mktemp this test's folder. Git Bash keeps one /tmp for the whole PC and it may point at a deleted one.
        return _run_command([str(BASH), script.as_posix()], cwd=checkout,
                            env={**os.environ, **env, 'TMPDIR': path.as_posix(),
                                 'PATH': str(path) + os.pathsep + os.environ['PATH']})

    def run_preflight(self, *, tag='v4.0.0', version='v4.0.0', edited=None, runs=(), runs_failure='0',
                      releases_failure='0', ref='refs/heads/main'):
        """Run the gate on a committed checkout. A run is (tree or None for the checkout's own, run_attempt), created
        at noon unless a third value gives the hour. The last release came out at ten."""
        gate = next(step for step in self.jobs['preflight']['steps'] if step.get('id') == 'gate')
        with tempfile.TemporaryDirectory(prefix='osk-release-preflight-', ignore_cleanup_errors=True) as td:
            path = Path(td)
            checkout, calls, output = path / 'checkout', path / 'calls.txt', path / 'output.txt'
            self._stage_checkout(checkout, version)
            if edited:
                (checkout / edited).write_text('# edited after the declaration\n', encoding='utf-8')
            git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.autocrlf=false']
            for args in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'candidate']):
                subprocess.run([*git, *args], cwd=checkout, check=True, capture_output=True)
            tree = subprocess.run([*git, 'rev-parse', 'HEAD^{tree}'], cwd=checkout, check=True,
                                  capture_output=True, text=True).stdout.strip()
            listed = [{'html_url': f'https://github.com/fixture/repo/actions/runs/{i}', 'run_attempt': attempt,
                       'created_at': f'2026-12-26T{(hour or [12])[0]:02}:00:00Z',
                       'head_commit': {'tree_id': own or tree} if own != 'gone' else None}
                      for i, (own, attempt, *hour) in enumerate(runs, 1)]
            proc = self._run_step(path, checkout, gate['run'], {
                'TAG': tag, 'REPO': 'fixture/repo', 'CALLS': calls.as_posix(), 'RUNS_FAILURE': runs_failure,
                'RELEASE_LOOKUP_FAILURE': releases_failure, 'EXISTING_RELEASE': '2026-12-26T10:00:00Z',
                'RUNS': json.dumps({'workflow_runs': listed}), 'GITHUB_REF': ref, 'GITHUB_OUTPUT': output.as_posix(),
                'GITHUB_STEP_SUMMARY': (path / 'summary.md').as_posix()})
            return proc, output.read_text(encoding='utf-8') if output.exists() else ''

    @unittest.skipUnless(os.name == 'nt', 'Windows subprocess timeout')
    def test_timeout_stops_descendants_holding_capture_pipes(self):
        # Without tree cleanup, subprocess.run kills only the launcher and
        # drains the child's late output before reporting TimeoutExpired.
        leaf = "import time; print('ready', flush=True); time.sleep(7); print('survived')"
        launcher = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]])"
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            _run_command([sys.executable, '-c', launcher, leaf], cwd=ROOT, env=os.environ, timeout=4)
        self.assertEqual(caught.exception.stdout.splitlines(), ['ready'])

    def test_a_check_is_reused_only_for_the_same_files_passed_at_once(self):
        reused = 'tested=https://github.com/fixture/repo/actions/runs/'
        for runs, expected in (([(None, 1)], reused + '1'), ([('b' * 40, 1), ('gone', 1), (None, 1)], reused + '3'),
                               ([], 'tested='), ([('b' * 40, 1)], 'tested='),
                               ([(None, 2)], 'tested='),           # passed only when run again
                               ([(None, 1, 9)], 'tested=')):       # before a release that upgrades now start from
            with self.subTest(runs=runs):
                proc, output = self.run_preflight(runs=runs)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(output.strip(), expected)
        for changes in ({'runs_failure': '1'}, {'releases_failure': '1'},
                        {'ref': 'refs/heads/v4-devel'}):           # a branch always tests
            with self.subTest(changes=changes):
                proc, output = self.run_preflight(runs=[(None, 1)], **changes)
                self.assertEqual((proc.returncode, output.strip()), (0, 'tested='), proc.stdout + proc.stderr)

    def test_an_undeclared_or_stale_candidate_stops_before_the_tests(self):
        # The workflow file is not in the archive that is published, but it is attested.
        for changes in ({'version': 'v3.22.2'}, {'edited': 'docs/SETUP.md'}, {'edited': '.github/workflows/ci.yml'}):
            with self.subTest(changes=changes):
                proc, output = self.run_preflight(runs=[(None, 1)], **changes)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(output, '')

    def test_only_main_publishes_and_only_checked_files(self):
        self.assertEqual(self.jobs['test']['needs'], 'preflight')
        self.assertEqual(self.jobs['mirror']['needs'], ['preflight', 'test'])

        def needs(preflight='success', test='success', tested=''):
            return {'preflight': {'result': preflight, 'outputs': {'tested': tested}}, 'test': {'result': test}}
        self.assertTrue(holds(self.jobs['test']['if'], needs=needs()))
        self.assertFalse(holds(self.jobs['test']['if'], needs=needs(tested='url')))
        main, devel = {'ref': 'refs/heads/main'}, {'ref': 'refs/heads/v4-devel'}
        publishes = self.jobs['mirror']['if']
        self.assertIn('!cancelled()', publishes)     # otherwise GitHub adds success(), false when test was skipped
        self.assertTrue(holds(publishes, github=main, needs=needs()))
        self.assertTrue(holds(publishes, github=main, needs=needs(test='skipped', tested='url')))
        for github, jobs in ((devel, needs()), (devel, needs(test='skipped', tested='url')),
                             (main, needs(test='failure')), (main, needs(test='cancelled')),
                             (main, needs(test='skipped')), (main, needs(preflight='failure', test='skipped'))):
            self.assertFalse(holds(publishes, github=github, needs=jobs), (github, jobs))
        # A newer candidate replaces a running check; a publication on main is never cut off.
        self.assertIn('${{ github.ref }}', self.workflow['concurrency']['group'])
        self.assertEqual(self.workflow['concurrency']['cancel-in-progress'],
                         "${{ github.ref != 'refs/heads/main' }}")

    def test_full_checks_precede_publication_of_the_same_commit(self):
        self.assertEqual(set(self.workflow['on']), {'workflow_dispatch'})
        checkout_step = next(s for s in self.steps if str(s.get('uses', '')).startswith('actions/checkout@'))
        self.assertEqual(checkout_step['with']['ref'], '${{ github.sha }}')
        inputs = self.workflow['jobs']['test']['with']
        ci = yaml.load(CI_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        suite = ci['jobs']['suite']
        self.assertNotIn('continue-on-error', suite)
        self.assertNotIn('OSK_MATRIX_CELLS', suite['env'])
        self.assertEqual(suite['env']['OSK_MATRIX'], 'full')     # the same split for pull requests
        self.assertEqual(inputs['release-candidate'], '${{ inputs.version }}=${{ github.sha }}')
        self.assertEqual(self.step['env']['COMMIT'], '${{ github.sha }}')
        self.assertEqual(self.step['env']['SERVER_URL'], '${{ github.server_url }}')
        proc, calls, members = self.run_publication()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('[public-docs/SETUP.md](https://github.com/fixture/repo/blob/v4.0.0/public-docs/SETUP.md)', self.last_notes)
        self.assertIn('[public-docs/UPGRADING.md](https://github.com/fixture/repo/blob/v4.0.0/public-docs/UPGRADING.md)', self.last_notes)
        self.assertNotIn('../blob/', self.last_notes)
        self.assertTrue(any('release.json?ref=' + SHA in call for call in calls))
        create_call = next(c for c in calls if c.startswith('release create v4.0.0 '))
        self.assertIn('--draft', create_call)
        self.assertIn('--target ' + SHA, create_call)
        self.assertIn('osk-system-v4.0.0.tar.gz', create_call)
        self.assertIn('osk-system-v4.0.0.zip', create_call)
        self.assertNotIn('--prerelease', create_call)
        self.assertEqual(calls[-1], 'release edit v4.0.0 --repo fixture/repo --draft=false')
        self.assertEqual(sorted(members), ['osk-system-v4.0.0.tar.gz', 'osk-system-v4.0.0.zip'])
        for name, names in members.items():
            self.assertFalse(any(n.startswith('.github/') for n in names), (name, names))
            for required in ('.gitignore', 'LICENSE', 'release.json', '00_Scope/.gitkeep', 'osk-cli.sh'):
                self.assertIn(required, names, (name, required))

    def test_failed_preconditions_do_not_publish(self):
        dup_draft = json.dumps({'draft': True, 'target_commitish': SHA, 'assets': []})
        for changes in ({'existing': 'b' * 40}, {'ref_failure': '1'},
                        {'release_lookup_failure': '1'},
                        {'release_lookup_failure': '1',
                         'existing_release': {'draft': True, 'target_commitish': SHA, 'assets': []}},
                        {'version': 'v3.22.2'}, {'tag': 'v4.0.0-rc.1'},
                        {'checkout_att_bytes': b'{"version":"v4.0.0","files":{"x":"y"}}'},
                        {'existing_release': {'draft': True, 'target_commitish': 'b' * 40, 'assets': []}},
                        {'existing_release': dup_draft + '\n' + dup_draft},
                        {'existing_release': '{}'},
                        {'existing_release': '{broken-json'}):
            with self.subTest(changes=changes):
                proc, calls, _ = self.run_publication(**changes)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertFalse(any(call.startswith(('release create ', 'release upload ', 'release edit '))
                                     for call in calls), calls)

    def test_retry_with_the_same_tag_commit_can_finish(self):
        proc, calls, _ = self.run_publication(existing=SHA)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        create_call = next(c for c in calls if c.startswith('release create v4.0.0 '))
        self.assertIn('--target ' + SHA, create_call)
        self.assertEqual(calls[-1], 'release edit v4.0.0 --repo fixture/repo --draft=false')

    def test_retry_resumes_incomplete_draft_or_missing_assets_and_skips_complete_release(self):
        good_tar = {'name': 'osk-system-v4.0.0.tar.gz', 'state': 'uploaded', 'size': 4096}
        good_zip = {'name': 'osk-system-v4.0.0.zip', 'state': 'uploaded', 'size': 4096}
        starter_zip = {'name': 'osk-system-v4.0.0.zip', 'state': 'starter', 'size': 0}

        # 1) Draft left behind with one uploaded asset: upload ONLY the missing zip, then publish.
        proc, calls, members = self.run_publication(
            existing_release={'draft': True, 'target_commitish': SHA, 'assets': [good_tar]})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(any(c.startswith('release create ') for c in calls), calls)
        upload = next(c for c in calls if c.startswith('release upload v4.0.0 '))
        self.assertIn('osk-system-v4.0.0.zip', upload)
        self.assertNotIn('osk-system-v4.0.0.tar.gz', upload)
        self.assertIn('--clobber', upload)
        self.assertEqual(calls[-1], 'release edit v4.0.0 --repo fixture/repo --draft=false')
        self.assertEqual(sorted(members), ['osk-system-v4.0.0.zip'])

        # 2) Published release with target_commitish='main' (branch name) while real tag matches SHA,
        #    and zip stuck in 'starter' state (size 0): must NOT skip as done, must upload ONLY zip.
        proc, calls, members = self.run_publication(
            existing=SHA,
            existing_release={'draft': False, 'target_commitish': 'main',
                              'assets': [good_tar, starter_zip]})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        upload = next(c for c in calls if c.startswith('release upload v4.0.0 '))
        self.assertIn('osk-system-v4.0.0.zip', upload)
        self.assertNotIn('osk-system-v4.0.0.tar.gz', upload)
        self.assertFalse(any(c.startswith(('release create ', 'release edit ')) for c in calls), calls)
        self.assertEqual(sorted(members), ['osk-system-v4.0.0.zip'])

        # 3) If uploading the missing zip fails on a published release, the already-uploaded tar.gz
        #    is never passed to --clobber so it cannot be deleted mid-recovery.
        proc, calls, _ = self.run_publication(
            existing=SHA, upload_failure='1',
            existing_release={'draft': False, 'target_commitish': 'main', 'assets': [good_tar]})
        self.assertNotEqual(proc.returncode, 0)
        upload = next(c for c in calls if c.startswith('release upload v4.0.0 '))
        self.assertIn('osk-system-v4.0.0.zip', upload)
        self.assertNotIn('osk-system-v4.0.0.tar.gz', upload)

        # 4) Published release with both assets uploaded and non-empty: exit 0 untouched.
        proc, calls, members = self.run_publication(
            existing=SHA,
            existing_release={'draft': False, 'target_commitish': 'main',
                              'assets': [good_tar, good_zip]})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(members, {})

        # 5) Published release whose tag does not exist refuses recovery (fail-closed).
        proc, calls, _ = self.run_publication(
            existing='',
            existing_release={'draft': False, 'target_commitish': SHA, 'assets': [good_tar]})
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(any(c.startswith(('release create ', 'release upload ', 'release edit '))
                             for c in calls), calls)

    def test_builtin_token_has_write_permission_only_for_publication(self):
        self.assertEqual(self.step['env']['GH_TOKEN'], '${{ github.token }}')
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})
        self.assertEqual(self.jobs['preflight']['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertEqual(self.workflow['jobs']['test']['permissions'], {'contents': 'read'})
        self.assertEqual(self.workflow['jobs']['mirror']['permissions'], {'contents': 'write'})

    def test_moved_or_unknown_main_does_not_publish(self):
        for changes in ({'main_sha': 'b' * 40}, {'main_sha': ''}, {'main_failure': '1'}):
            with self.subTest(changes=changes):
                proc, calls, _ = self.run_publication(**changes)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertFalse(any(call.startswith(('release create ', 'release upload ', 'release edit '))
                                     for call in calls), calls)

    def test_publication_api_failure_is_not_reported_as_success(self):
        proc, calls, _ = self.run_publication(release_failure='1')
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sum(call.startswith('release create ') for call in calls), 1)
        self.assertFalse(any(call.startswith('release edit ') for call in calls), calls)

    def test_release_notes_doc_links_normalize_server_url(self):
        proc, _, _ = self.run_publication(server_url='https://github.example.com/')
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('[public-docs/SETUP.md](https://github.example.com/fixture/repo/blob/v4.0.0/public-docs/SETUP.md)',
                      self.last_notes)
        self.assertIn('[public-docs/UPGRADING.md](https://github.example.com/fixture/repo/blob/v4.0.0/public-docs/UPGRADING.md)',
                      self.last_notes)
        self.assertNotIn('//fixture/repo', self.last_notes)


@unittest.skipUnless(CI_WORKFLOW.exists(), 'canonical ci workflow required')
class CiWorkflowTests(unittest.TestCase):
    def test_ci_runs_on_main_prs_and_release_calls(self):
        wf = yaml.load(CI_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        self.assertEqual(set(wf['on']), {'pull_request', 'workflow_call'})
        self.assertEqual(wf['on']['pull_request']['branches'], ['main'])
        cond = wf['jobs']['suite']['if']
        self.assertIn("github.repository == 'lpaiu-cs/osk-system'", cond)     # what older vaults look for
        ours = 'lpaiu-cs/osk-system'

        def runs(event, head='', owner=None, repository=ours):
            pull = {'head': {'repo': {'full_name': owner}}}
            return holds(cond, github={'event_name': event, 'repository': repository, 'head_ref': head,
                                       'event': {'pull_request': pull}})
        self.assertTrue(runs('workflow_dispatch'))
        self.assertTrue(runs('pull_request', 'docs/typo', ours))
        self.assertTrue(runs('pull_request', 'v4-devel', 'someone/osk-system'))     # a fork is no release PR
        self.assertFalse(runs('pull_request', 'v4-devel', ours))                    # checked by release.yml
        self.assertFalse(runs('push', repository='someone/vault'))

    def test_ubuntu_runs_everything_and_every_system_its_own_part(self):
        suite = yaml.load(CI_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)['jobs']['suite']
        self.assertEqual(suite['strategy']['fail-fast'], 'false')
        shards = {}
        for job in suite['strategy']['matrix']['include']:
            shards.setdefault(job['os'], []).append(job['shard'])
        self.assertEqual(set(shards), {'windows-latest', 'ubuntu-latest', 'macos-latest'})
        for system, listed in shards.items():
            self.assertEqual(listed, [f'{k}/{len(listed)}' for k in range(1, len(listed) + 1)], system)
        run, = (step for step in suite['steps'] if 'tests/' in step.get('run', ''))
        self.assertEqual((run['run'], run.get('if')), ('python _governance/_engine/tests/test_regression.py', None))
        env = suite['env']
        self.assertEqual(env['OSK_REGRESSION_SHARD'], '${{ matrix.shard }}')
        self.assertEqual(env['OSK_ADVERSARIAL_SEED'], '${{ github.run_number }}')     # turns the harness on
        condition, narrowed, whole = re.fullmatch(r"\$\{\{ (.+) && '(\w+)' \|\| '(\w*)' \}\}", env['OSK_REGRESSION_SCOPE']).groups()
        self.assertEqual((narrowed, whole), ('system', ''))
        self.assertEqual({system for system in shards if not holds(condition, matrix={'os': system})}, {'ubuntu-latest'})

    @unittest.skipUnless(SYNC_WORKFLOW.exists(), 'canonical sync workflow required')
    def test_sync_checks_step_aside_only_where_the_full_check_runs_them(self):
        checks = yaml.load(SYNC_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)['jobs']['checks']

        def runs(base):
            return holds(checks['if'], github={'repository': 'lpaiu-cs/osk-system', 'base_ref': base})
        self.assertFalse(runs('main'))
        self.assertTrue(runs('v4-devel'))
        modules = [step['run'].rsplit('/', 1)[1] for step in checks['steps'] if 'tests/' in step.get('run', '')]
        self.assertTrue(modules)
        listed = SUITES.read_text(encoding='utf-8')
        self.assertEqual([m for m in modules if f'"{m}"' not in listed], [])


if __name__ == '__main__':
    if not WORKFLOW.exists() or not BASH or not Path(BASH).exists():
        print('SKIP: canonical release workflow and bash required')
        sys.exit(77)
    unittest.main()
