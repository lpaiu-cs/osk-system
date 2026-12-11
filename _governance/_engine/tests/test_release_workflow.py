"""Exercise the publication shell with a local gh stand-in; never contact GitHub."""
from pathlib import Path
import base64
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / '.github/workflows/release.yml'
CI_WORKFLOW = ROOT / '.github/workflows/ci.yml'
BASH = (Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/bin/bash.exe'
        if os.name == 'nt' else shutil.which('bash'))
SHA = 'a' * 40
STUB = r'''
gh() {
  printf '%s\n' "$*" >> "$CALLS"
  case "$*" in
    "release view "*) return 1 ;;
    *"contents/release.json?ref="*) printf '%s' "$ATTESTATION" ;;
    *"git/matching-refs/"*)
      if [ "$REF_FAILURE" = 1 ]; then return 1; fi
      printf '%s' "$EXISTING" ;;
    *"releases/generate-notes"*) printf 'Release notes\n' ;;
    *"git/ref/heads/main"*)
      if [ "$MAIN_FAILURE" = 1 ]; then return 1; fi
      printf '%s' "$MAIN_SHA" ;;
    "release create "*)
      if [ -n "${SAVE_ASSETS:-}" ]; then
        mkdir -p "$SAVE_ASSETS"
        for arg in "$@"; do
          case "$arg" in
            *.tar.gz|*.zip) cp "$arg" "$SAVE_ASSETS/" ;;
          esac
        done
      fi
      return "$RELEASE_FAILURE" ;;
    *) printf 'Unexpected gh call\n' >&2; return 1 ;;
  esac
}
'''


@unittest.skipUnless(WORKFLOW.exists() and BASH and Path(BASH).exists(), 'canonical workflow and bash required')
class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        self.steps = self.workflow['jobs']['mirror']['steps']
        self.step = next(step for step in self.steps if 'run' in step)

    def _stage_checkout(self, dest: Path, att_bytes: bytes):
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
        (dest / 'release.json').write_bytes(att_bytes)

    def run_publication(self, *, tag='v4.0.0', version='v4.0.0', existing='', ref_failure='0',
                        release_failure='0', main_sha=SHA, main_failure='0',
                        checkout_att_bytes: bytes | None = None):
        with tempfile.TemporaryDirectory(prefix='osk-release-workflow-') as td:
            path = Path(td)
            checkout = path / 'checkout'
            assets = path / 'assets'
            att_bytes = json.dumps({'version': version, 'files': {}}).encode()
            self._stage_checkout(checkout, att_bytes if checkout_att_bytes is None else checkout_att_bytes)
            script, calls = path / 'publish.sh', path / 'calls.txt'
            script.write_text(STUB + self.step['run'], encoding='utf-8', newline='\n')
            env = dict(os.environ, TAG=tag, COMMIT=SHA, REPO='fixture/repo',
                       CALLS=calls.as_posix(), SAVE_ASSETS=assets.as_posix(),
                       EXISTING=existing, REF_FAILURE=ref_failure,
                       RELEASE_FAILURE=release_failure, MAIN_SHA=main_sha, MAIN_FAILURE=main_failure,
                       ATTESTATION=base64.b64encode(att_bytes).decode())
            # The workflow uses python3; point the shell at this test's interpreter.
            wrapper = path / 'python3'
            wrapper.write_text('#!/bin/sh\nexec "' + Path(sys.executable).as_posix() + '" "$@"\n',
                               encoding='utf-8', newline='\n')
            wrapper.chmod(0o755)
            env['PATH'] = str(path) + os.pathsep + env['PATH']
            proc = subprocess.run([str(BASH), script.as_posix()], cwd=checkout, env=env,
                                  capture_output=True, text=True, encoding='utf-8', timeout=30)
            members = {}
            if assets.is_dir():
                for arc in sorted(assets.iterdir()):
                    if arc.name.endswith('.tar.gz'):
                        with tarfile.open(arc, 'r:gz') as tf:
                            members[arc.name] = sorted(tf.getnames())
                    elif arc.name.endswith('.zip'):
                        with zipfile.ZipFile(arc) as zf:
                            members[arc.name] = sorted(zf.namelist())
            return proc, calls.read_text(encoding='utf-8').splitlines() if calls.exists() else [], members

    def test_full_checks_precede_publication_of_the_same_commit(self):
        self.assertEqual(set(self.workflow['on']), {'workflow_dispatch'})
        self.assertEqual(self.workflow['jobs']['mirror']['needs'], 'test')
        checkout_step = next(s for s in self.steps if str(s.get('uses', '')).startswith('actions/checkout@'))
        self.assertEqual(checkout_step['with']['ref'], '${{ github.sha }}')
        inputs = self.workflow['jobs']['test']['with']
        self.assertEqual(inputs['upgrade-matrix'], 'full')
        self.assertEqual(inputs['release-candidate'], '${{ inputs.version }}=${{ github.sha }}')
        self.assertEqual(self.step['env']['COMMIT'], '${{ github.sha }}')
        proc, calls, members = self.run_publication()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(any('release.json?ref=' + SHA in call for call in calls))
        self.assertIn('--target ' + SHA, calls[-1])
        self.assertTrue(calls[-1].startswith('release create v4.0.0 '))
        self.assertIn('osk-system-v4.0.0.tar.gz', calls[-1])
        self.assertIn('osk-system-v4.0.0.zip', calls[-1])
        self.assertNotIn('--prerelease', calls[-1])
        self.assertEqual(sorted(members), ['osk-system-v4.0.0.tar.gz', 'osk-system-v4.0.0.zip'])
        for name, names in members.items():
            self.assertFalse(any(n.startswith('.github/') for n in names), (name, names))
            for required in ('.gitignore', 'LICENSE', 'release.json', '00_Scope/.gitkeep', 'osk-cli.sh'):
                self.assertIn(required, names, (name, required))

    def test_failed_preconditions_do_not_publish(self):
        for changes in ({'existing': 'b' * 40}, {'ref_failure': '1'},
                        {'version': 'v3.22.2'}, {'tag': 'v4.0.0-rc.1'},
                        {'checkout_att_bytes': b'{"version":"v4.0.0","files":{"x":"y"}}'}):
            with self.subTest(changes=changes):
                proc, calls, _ = self.run_publication(**changes)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertFalse(any(call.startswith('release create ') for call in calls), calls)

    def test_retry_with_the_same_tag_commit_can_finish(self):
        proc, calls, _ = self.run_publication(existing=SHA)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('--target ' + SHA, calls[-1])

    def test_builtin_token_has_write_permission_only_for_publication(self):
        self.assertEqual(self.step['env']['GH_TOKEN'], '${{ github.token }}')
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})
        self.assertEqual(self.workflow['jobs']['test']['permissions'], {'contents': 'read'})
        self.assertEqual(self.workflow['jobs']['mirror']['permissions'], {'contents': 'write'})

    def test_moved_or_unknown_main_does_not_publish(self):
        for changes in ({'main_sha': 'b' * 40}, {'main_sha': ''}, {'main_failure': '1'}):
            with self.subTest(changes=changes):
                proc, calls, _ = self.run_publication(**changes)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertFalse(any(call.startswith('release create ') for call in calls), calls)

    def test_publication_api_failure_is_not_reported_as_success(self):
        proc, calls, _ = self.run_publication(release_failure='1')
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sum(call.startswith('release create ') for call in calls), 1)


@unittest.skipUnless(CI_WORKFLOW.exists(), 'canonical ci workflow required')
class CiWorkflowTests(unittest.TestCase):
    def test_push_runs_only_on_canonical_repository(self):
        wf = yaml.load(CI_WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        plan = wf['jobs']['plan']
        cond = plan.get('if', '')
        self.assertIn("github.event_name != 'push'", cond)
        self.assertIn("github.repository == 'lpaiu-cs/osk-system'", cond)
        self.assertEqual(wf['jobs']['suite']['needs'], 'plan')


if __name__ == '__main__':
    if not WORKFLOW.exists() or not BASH or not Path(BASH).exists():
        print('SKIP: canonical release workflow and bash required')
        sys.exit(77)
    unittest.main()
