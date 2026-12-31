"""성장 실행의 수트의 한 갈래: 작업자를 띄우기 — 명령의 점검, 시한, 정리.

`tests/test_growth_workers.py`의 `GrowthWorkerTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import os
import unittest



class WorkerCases:
    def test_daily_codex_requires_subscription_before_launch(self):
        self.check_case("""
            import os
            from unittest.mock import patch
            from osk import setup, worker_preflight, worker_process
            with patch.object(setup, '_native_cli', return_value='codex'):
                cmd = setup._daily_command(VAULT, 'codex', ('gpt-6.2-sol', 'high'))['argv']
            with patch.dict(os.environ, OPENAI_API_KEY='test'), \
                 patch.object(worker_process, 'check_command', return_value={'ok': True, 'executable':'codex'}), \
                 patch.object(worker_preflight, 'preflight', side_effect=ValueError('login required')) as check:
                result = growth.run(VAULT, cmd)
            assert result['state'] == 'unavailable' and result['error'] == 'login required', result
            assert check.call_args.args[1] == {'harness': 'codex', 'cwd': str(VAULT.root)}
            assert 'OPENAI_API_KEY' not in check.call_args.args[3]
            assert not growth_ledger.ledger_path(VAULT).exists()
            # Exercise the generated command through packet acceptance without using a subscription.
            node('A')
            launch = growth._launch
            def fake(vault, command, text, env, *args):
                assert command[-1] == '-' and 'gpt-6.2-sol' in command
                assert any('OSK_GROWTH_WORKER' in part for part in command)
                assert 'OPENAI_API_KEY' not in env
                return launch(vault, [sys.executable, '-c', packet_worker(wrapper='codex')], text, env, *args)
            with patch.object(worker_process, 'check_command', return_value={'ok': True, 'executable':'codex'}), \
                 patch.object(worker_preflight, 'preflight', return_value='codex'), patch.object(growth, '_launch', fake):
                result = growth.run(VAULT, cmd)
            assert result['ok'] and result['state'] == 'complete' and result['provider'] == 'codex', result
        """)

    def test_a_hand_written_codex_command_keeps_its_own_terms(self):
        self.check_case("""
            import os
            from unittest.mock import patch
            from osk import harness, worker_preflight, worker_process
            # The command SETUP documents. It carries no deny hook, so hook and project trust checks do not apply.
            cmd = ['codex','exec','--json','--sandbox','read-only','-c','forced_login_method="chatgpt"',
                   '-c','approval_policy="on-request"','--model','gpt-6.2-sol','-']
            assert not harness.get('codex').subscription_only(cmd)
            node('A')
            launch = growth._launch
            def fake(vault, command, text, env, *args):
                return launch(vault, [sys.executable, '-c', packet_worker(wrapper='codex')], text, env, *args)
            with patch.object(worker_process, 'check_command', return_value={'ok': True, 'executable':'codex'}), \
                 patch.object(worker_preflight, 'preflight', side_effect=AssertionError('not for this command')), \
                 patch.object(growth, '_launch', fake):
                result = growth.run(VAULT, cmd)
            assert result['ok'] and result['state'] == 'complete', result
        """)

    def test_a_subscription_command_runs_only_on_a_confirmed_subscription(self):
        self.check_case("""
            import os
            from unittest.mock import patch
            from osk import harness
            node('A')
            fake = VAULT.root / 'fake-claude.py'
            fake.write_text(chr(10).join([
                "import json, os, sys",
                "args = sys.argv[1:]",
                "if args == ['--version']: print('2.1.281 (Claude Code)'); sys.exit(0)",
                "if args[:2] == ['auth', 'status']: print(os.environ['OSK_TEST_AUTH']); sys.exit(0)",
                "open(os.path.join(os.environ['OSK_VAULT_ROOT'], 'seen-env.json'), 'w').write(json.dumps("
                "{k: os.environ.get(k) for k in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')}))",
                packet_worker(wrapper='claude')]), encoding='utf-8')
            if os.name == 'nt':
                cli = VAULT.root / 'claude.cmd'
                cli.write_text('@"' + sys.executable + '" "' + str(fake) + '" %*' + chr(13) + chr(10), encoding='utf-8')
            else:
                cli = VAULT.root / 'claude'
                cli.write_text('#!/bin/sh' + chr(10) + 'exec "' + sys.executable + '" "' + str(fake) + '" "$@"' + chr(10),
                               encoding='utf-8')
                cli.chmod(0o755)
            argv = harness.get('claude').growth_argv(str(cli), sys.executable, 'server.py', str(VAULT.root))
            config = VAULT.root / 'claude-config'
            config.mkdir()
            env = {'CLAUDE_CONFIG_DIR': str(config), 'ANTHROPIC_API_KEY': 'sk-ant-test', 'ANTHROPIC_AUTH_TOKEN': 'tok',
                   'OSK_TEST_AUTH': json.dumps({'loggedIn': True, 'authMethod': 'apiKey'})}
            # An API-key login is refused before any plan or model call.
            with patch.dict(os.environ, env):
                refused = growth.run(VAULT, argv)
            assert refused['state'] == 'unavailable' and 'subscription' in refused['error'], refused
            assert not growth_ledger.ledger_path(VAULT).exists() and not (VAULT.root / 'seen-env.json').exists()
            # On a confirmed subscription the command runs, and no API credential reaches it.
            env['OSK_TEST_AUTH'] = json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max'})
            with patch.dict(os.environ, env):
                result = growth.run(VAULT, argv)
            assert result['ok'], result
            seen = json.loads((VAULT.root / 'seen-env.json').read_text(encoding='utf-8'))
            assert seen == {'ANTHROPIC_API_KEY': None, 'ANTHROPIC_AUTH_TOKEN': None}, seen
            # The scheduler's real entry reads the command from the file and runs it the same way.
            import subprocess
            node('B')
            (VAULT.root / 'seen-env.json').unlink()
            command_file = VAULT.root / '.osk' / 'growth-command.json'
            command_file.parent.mkdir(parents=True, exist_ok=True)
            command_file.write_text(json.dumps(argv), encoding='utf-8')
            entry = Path(growth.__file__).resolve().parents[1] / 'scripts' / 'growth_run.py'
            for extra in (['--check'], ['--limit', '1']):
                done = subprocess.run([sys.executable, str(entry), '--command-file', str(command_file), *extra],
                                      env={**os.environ, **env}, capture_output=True, text=True,
                                      encoding='utf-8', timeout=120)
                assert done.returncode == 0 and json.loads(done.stdout)['ok'], (extra, done.stdout, done.stderr)
            seen = json.loads((VAULT.root / 'seen-env.json').read_text(encoding='utf-8'))
            assert seen == {'ANTHROPIC_API_KEY': None, 'ANTHROPIC_AUTH_TOKEN': None}, seen
            # Settings that choose an API key helper stop it before the model too.
            (config / 'settings.json').write_text(json.dumps({'apiKeyHelper': 'echo key'}), encoding='utf-8')
            with patch.dict(os.environ, env):
                refused = growth.run(VAULT, argv)
            assert refused['state'] == 'unavailable' and 'API' in refused['error'], refused
        """)

    def test_empty_inventory_does_not_launch(self):
        self.check_case("""
            from unittest.mock import patch
            with patch('osk.growth.subprocess.Popen', side_effect=AssertionError('launched')):
                result = growth.run(VAULT, ['unused-command'])
            assert result == {'ok':True, 'state':'skipped', 'selected':0}, result
            assert not growth_ledger.ledger_path(VAULT).exists()
        """)

    def test_command_check_rejects_missing_binary_without_launch_or_writes(self):
        self.check_case("""
            from unittest.mock import patch
            import os
            program = Path('bin') / ('worker.exe' if os.name == 'nt' else 'worker')
            program.parent.mkdir()
            program.write_text('fixture executable')
            program.chmod(0o755)
            with patch.dict(os.environ, {'PATH':'bin'}):
                found = worker_process.check_command(VAULT, [program.name])
                # Contract: absolute, symlinks kept; POSIX searches from the vault,
                # Windows from the caller's cwd (spelled as the caller spells it).
                base = VAULT.root if os.name == 'posix' else Path.cwd()
                assert found['executable'] == str(base / program), found
            before = {str(p):p.read_bytes() for p in VAULT.root.rglob('*') if p.is_file()}
            with patch('osk.growth.subprocess.Popen', side_effect=AssertionError('launched')):
                assert worker_process.check_command(VAULT, [sys.executable,'--version'])['ok']
                missing = worker_process.check_command(VAULT, [str(VAULT.root/'retired-version/codex.exe')])
                assert not missing['ok'] and missing['state'] == 'invalid_command', missing
                assert not worker_process.check_command(VAULT, [str(VAULT.root)])['ok']
                for bad in ([], 'codex', ['codex', 'bad' + chr(0)], [''], ['', '--tools']):
                    try:
                        worker_process.check_command(VAULT, bad)
                        raise AssertionError('invalid argv accepted')
                    except ValueError:
                        pass
            after = {str(p):p.read_bytes() for p in VAULT.root.rglob('*') if p.is_file()}
            assert before == after
            node('A')
            rejected = growth.run(VAULT, [str(VAULT.root/'retired-version/codex.exe')])
            assert rejected['state'] == 'invalid_command', rejected
            assert not growth_ledger.ledger_path(VAULT).exists()
        """)

    @unittest.skipUnless(os.name == 'nt', 'only Windows runs a batch file through cmd.exe')
    def test_command_check_refuses_a_batch_cli_that_cmd_would_split(self):
        # An npm install puts `claude.cmd` on PATH. cmd.exe reads list2cmdline's `\"` as a quote
        # toggle, so the MCP config JSON leaves the vault path outside quotes and `&` splits it.
        self.check_case("""
            import subprocess
            from osk import harness
            probe = VAULT.root / 'probe.py'
            probe.write_text('import json, sys; print(json.dumps(sys.argv[1:]))', encoding='utf-8')
            cli = VAULT.root / 'claude.cmd'
            cli.write_text('@"' + sys.executable + '" "' + str(probe) + '" %*' + chr(13) + chr(10), encoding='utf-8')
            for root in ('C:/vault', 'C:/My Vault (x86)', 'C:/R&D/vault', 'C:/My R&D/vault'):
                argv = harness.get('claude').growth_argv(str(cli), root + '/.venv/Scripts/python.exe',
                                                         root + '/_governance/_engine/mcp_server.py', root)
                seen = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8')
                intact = seen.returncode == 0 and json.loads(seen.stdout) == argv[1:]
                assert intact == ('&' not in root), (root, seen.stdout, seen.stderr)  # cmd's own verdict
                checked = worker_process.check_command(VAULT, argv)
                assert checked['ok'] == intact, (root, checked)
                assert intact or 'cmd.exe' in checked['violations'][0], checked
            # The daily run refuses before it plans or starts anything.
            node('A')
            refused = growth.run(VAULT, argv)
            assert refused['state'] == 'invalid_command' and not growth_ledger.ledger_path(VAULT).exists(), refused
        """)

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink venv execution')
    def test_command_check_preserves_posix_venv_entrypoint(self):
        self.check_case("""
            import subprocess, venv
            venv.EnvBuilder(with_pip=False, symlinks=True, system_site_packages=True).create(VAULT.root / '.venv')
            executable = VAULT.root / '.venv/bin/python'
            assert executable.is_symlink()
            site = subprocess.run([str(executable), '-c',
                "import sysconfig; print(sysconfig.get_path('purelib'))"],
                capture_output=True, text=True, check=True).stdout.strip()
            (Path(site) / 'venv_probe.py').write_text("VALUE = 'venv-only'")
            # system_site_packages는 기반 인터프리터만 본다 — 수트가 venv에서 돌면
            # 워커가 yaml을 못 찾는다. 수트 쪽 site 경로를 그대로 이어 준다.
            (Path(site) / 'suite_site.pth').write_text(chr(10).join(
                p for p in sys.path if p.endswith(('site-packages', 'dist-packages'))))
            probe = "import json,sys,venv_probe; print(json.dumps([sys.prefix,venv_probe.VALUE]))"
            expected = [str(VAULT.root / '.venv'), 'venv-only']
            original = subprocess.run([str(executable), '-c', probe], cwd=VAULT.root,
                                      capture_output=True, text=True, check=True)
            assert json.loads(original.stdout) == expected
            for entry in (str(executable), '.venv/bin/python'):
                checked = worker_process.check_command(VAULT, [entry])
                observed = subprocess.run([checked['executable'], '-c', probe], cwd=VAULT.root,
                                          capture_output=True, text=True)
                assert observed.returncode == 0, observed.stderr
                assert json.loads(observed.stdout) == expected
                assert checked['executable'] == str(executable)
            node('A')
            result = growth.run(VAULT, [str(executable), '-c', packet_worker(
                "import venv_probe; assert venv_probe.VALUE == 'venv-only'")], limit=1)
            assert result['ok'], (result, (VAULT.root / result['output'] / 'stderr.txt').read_text())
        """)

    @unittest.skipIf(os.name == 'nt', 'POSIX exec searches PATH after cwd')
    def test_command_check_uses_posix_execution_path(self):
        self.check_case("""
            import os, subprocess, tempfile
            from unittest.mock import patch
            def worker(path, label):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('#!' + sys.executable + chr(10) + 'print(' + repr(label) + ')' + chr(10))
                path.chmod(0o755)
            worker(VAULT.root / 'worker', 'vault-root')
            worker(VAULT.root / 'bin/worker', 'vault-bin')
            worker(VAULT.root / 'bin/vault-only', 'vault-only')
            with tempfile.TemporaryDirectory(dir=VAULT.root.parent) as directory:
                caller = Path(directory)
                worker(caller / 'worker', 'caller-root')
                worker(caller / 'bin/worker', 'caller-bin')
                worker(caller / 'bin/caller-only', 'caller-only')
                os.chdir(caller)
                try:
                    for path, label in (('bin','vault-bin'), ('','vault-root'),
                                        (':bin','vault-root'), ('missing:bin','vault-bin'),
                                        (str(VAULT.root / 'bin'),'vault-bin')):
                        with patch.dict(os.environ, {'PATH':path}):
                            original = subprocess.run(['worker'], cwd=VAULT.root,
                                capture_output=True, text=True, check=True)
                            assert original.stdout.strip() == label
                            checked = worker_process.check_command(VAULT, ['worker'])
                            assert checked['ok'], checked
                            actual = subprocess.run([checked['executable']], cwd=VAULT.root,
                                capture_output=True, text=True, check=True)
                            assert actual.stdout == original.stdout, (path, checked, actual.stdout)
                            assert Path.cwd() == caller
                    with patch.dict(os.environ, {'PATH':'bin'}):
                        assert worker_process.check_command(VAULT, ['vault-only'])['ok']
                        assert not worker_process.check_command(VAULT, ['caller-only'])['ok']
                finally:
                    os.chdir(VAULT.root)
        """)

    def test_worker_is_told_the_runs_model_as_drafter(self):
        # Codex workers guessed their model on all 88 nodes of the 2026-10-05 batch.
        self.check_case("""
            assert growth._drafter(['codex', 'exec', '--model', 'gpt-5.6-sol', '-']) == 'gpt-5.6-sol'
            assert growth._drafter(['codex', 'exec', '-m', 'gpt-5.6-sol', '-']) == 'gpt-5.6-sol'
            assert growth._drafter(['claude', '-p', '--model', 'claude-opus-5-5', '--verbose']) is None
            assert growth._drafter(['codex', 'exec', '--model', 'Not A Name', '-']) is None
            assert growth._drafter(['codex', 'exec', '-']) is None
            node('A')
            result = growth.run(VAULT, [sys.executable, '-c', packet_worker(), '--model', 'gpt-5.6-sol'], limit=2)
            assert result['ok'], result
            text = (VAULT.root / result['output'] / 'prompt.txt').read_text(encoding='utf-8')
            assert 'Every create_node uses drafter "gpt-5.6-sol"' in text, text[:600]
            assert 'candidate.distill_key' in text and 'Use each Scope job' not in text
            assert [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind'] == 'plan'][-1]['drafter'] == 'gpt-5.6-sol'
        """)

    def test_an_unreadable_packet_is_asked_again_in_the_same_session(self):
        # #420: three of 43 Claude batches fenced their packet, the whole bundle was rejected, and that
        # stopped the day's conversation review. The runner asks the same session once more.
        self.check_case("""
            import os
            node('A')
            fake = VAULT.root / 'fake-claude.py'
            fake.write_text(packet_worker(wrapper='claude_resume'), encoding='utf-8')
            if os.name == 'nt':
                cli = VAULT.root / 'claude.cmd'
                cli.write_text('@"' + sys.executable + '" "' + str(fake) + '" %*' + chr(13) + chr(10), encoding='utf-8')
            else:
                cli = VAULT.root / 'claude'
                cli.write_text('#!/bin/sh' + chr(10) + 'exec "' + sys.executable + '" "' + str(fake) + '" "$@"' + chr(10),
                               encoding='utf-8')
                cli.chmod(0o755)
            argv = [str(cli), '-p', '--output-format', 'stream-json']
            result = growth.run(VAULT, argv)
            assert result['ok'] and result['final_reviews']['state'] == 'applied', result
            assert result['final_reviews']['faults'] == [], result['final_reviews']
            retry = result['retry']
            assert retry['state'] == 'applied' and 'no readable osk_reviews packet' in retry['reason'], retry
            resumed = json.loads((VAULT.root / 'resumed.json').read_text(encoding='utf-8'))
            assert resumed == ['-p', '--output-format', 'stream-json', '--resume', '0001-retry-sess'], resumed
            assert json.loads((VAULT.root / retry['output'] / 'argv.json').read_text(encoding='utf-8'))[1:] == resumed
            assert (result['usage']['tokens'], result['usage']['cache_read']) == (10, 100), result['usage']
            assert result['usage']['retry']['tokens'] == 5, result['usage']
            assert not growth_ledger.run_failed(result)
            resumed = VAULT.root / 'resumed.json'
            def attempt(name, mode='ok', extra=(), **kw):
                node(name)
                resumed.unlink(missing_ok=True)
                os.environ['OSK_TEST_RESUME'] = mode
                return growth.run(VAULT, argv + list(extra), **kw)
            # Asked again, the worker still answers unreadably, or the resumed turn fails: one ask, then a fault.
            again = attempt('B', 'again')
            assert again['retry']['state'] == 'rejected' and resumed.exists() and growth_ledger.run_failed(again), again
            failed = attempt('C', 'fail')
            assert failed['retry']['returncode'] == 3 and failed['final_reviews']['state'] == 'rejected', failed
            assert 're-request did not exit successfully' in failed['final_reviews']['errors'], failed
            # Only an unreadable final message is asked again — not a readable packet for another manifest,
            # not a worker that keeps no session (the conversation review fork), not past the batch's time.
            for name, mode, extra, kw in (('D', 'manifest', (), {}), ('E', 'ok', ['--no-session-persistence'], {}),
                                          ('F', 'ok', (), {'timeout': 20})):
                plain = attempt(name, mode, extra, **kw)
                assert plain['final_reviews']['state'] == 'rejected' and 'retry' not in plain, (name, plain)
                assert not resumed.exists() and growth_ledger.run_failed(plain), name
            assert 'unreadable' not in attempt('G', 'manifest')['final_reviews']
        """)

    def test_claude_fork_retry_checks_its_own_output_and_cleans_up_the_child(self):
        self.check_case("""
            import os
            from unittest.mock import patch
            from osk import conversation_capture, conversation_review, integration, worker_preflight

            stop_profile()
            home = VAULT.root / 'claude-home'
            os.environ['CLAUDE_CONFIG_DIR'] = str(home)
            folder = home / 'projects' / 'project'
            folder.mkdir(parents=True)

            def attempt(mode):
                sid = 'parent-' + mode
                child = 'child-' + mode
                native = folder / (sid + '.jsonl')
                transcript = folder / (child + '.jsonl')
                rows = [
                    {'type': 'user', 'sessionId': sid, 'uuid': sid + '-u', 'message': {'role': 'user', 'content': 'hi'}},
                    {'type': 'assistant', 'sessionId': sid, 'uuid': sid + '-a', 'message': {
                        'role': 'assistant', 'id': sid + '-m', 'stop_reason': 'end_turn',
                        'content': [{'type': 'text', 'text': 'hello'}]}},
                ]
                native.write_text(''.join(json.dumps(row) + chr(10) for row in rows), encoding='utf8')
                assert conversation_capture.capture(VAULT, 'claude', sid, str(native), 'project')['ok']
                job = integration.prompt(VAULT, 'claude', sid, include_organization=False)
                cmd = ['claude', '-p', '--resume', sid, '--fork-session', '--settings', worker_preflight.CLAUDE_FORK_SETTINGS]

                def launch(vault, argv, text, env, cwd, timeout, directory):
                    out = directory / 'stdout.txt'
                    events = []
                    if directory.name == 'retry':
                        assert argv[-2:] == ['--resume', child] and '--fork-session' not in argv, argv
                        if mode == 'timeout':
                            out.write_bytes(b'')
                            return 'timeout', 1, None
                        if mode == 'breach':
                            events.append({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Read'}]}})
                        reply = json.dumps({'osk_reviews': {'manifest': directory.parent.name, 'domain': [],
                            'scope': [{'key': job['key'], 'outcome': 'no_value', 'reason': 'greeting'}]}})
                    else:
                        transcript.write_text('temporary child', encoding='utf8')
                        reply = 'unreadable review'
                    events.append({'type': 'result', 'subtype': 'success', 'is_error': False,
                                   'session_id': child, 'result': reply})
                    out.write_text(''.join(json.dumps(row) + chr(10) for row in events), encoding='utf8')
                    return None, 0, None

                with patch.object(worker_process, 'check_command', return_value={'ok': True, 'executable': 'claude'}), \\
                     patch.object(growth, '_launch', launch):
                    run = growth.run(VAULT, cmd, scope_job=job, limit=1, invocation='stop_hook')
                assert native.exists() and not transcript.exists(), mode
                status = conversation_review.review_status(VAULT, 'claude', sid, job['through'])
                assert (status['status'] == 'complete') == (mode == 'clean'), run
                return run

            clean = attempt('clean')
            assert clean['ok'] and clean['retry']['state'] == 'applied', clean
            timed = attempt('timeout')
            assert timed['retry']['error'] == 'timeout' and not worker_preflight.containment_breach(VAULT, 'claude')
            failed = attempt('breach')
            assert not failed['ok'] and failed['retry']['state'] == failed['final_reviews']['state'] == 'rejected', failed
            assert failed['containment'] == {'ok': False, 'violations': ['Read']}, failed
            breach = worker_preflight.containment_breach(VAULT, 'claude')
            assert breach['output'] == failed['retry']['output'], breach
            assert breach['evidence'] == core.sha256_file(VAULT.root / breach['output'] / 'stdout.txt')
        """)

    def test_codex_review_forwards_job_names_only_to_the_registered_server(self):
        self.check_case("""
            import tomllib
            from unittest.mock import patch
            from osk import harness, response_growth, worker_preflight
            home = VAULT.root / 'codex-home'
            home.mkdir()
            config = home / 'config.toml'
            text = 'mcp_servers.osk-system={command="python",env_vars=["KEEP","OSK_PERSON_REFS"]}'
            config.write_text(text, encoding='utf8')
            argv = ['codex', 'exec', '--json', '-']
            def forwarded(args):
                env = {'CODEX_HOME':str(home), 'OSK_PERSON_REFS':'private-ref'}
                with patch.object(worker_process, 'check_command', return_value={'ok':False}) as check:
                    growth.run(VAULT, args, worker_env=env, capture=False)
                return check.call_args.args[1]
            for extra, keep in [([], 'KEEP'), (['-c','mcp_servers.osk-system.env_vars=["CLI"]'], 'CLI'),
                    (['--ignore-user-config','-c','mcp_servers={osk-system={command="python",env_vars=["TABLE"]}}'], 'TABLE')]:
                command = forwarded([*argv[:-1], *extra, '-'])
                assert command[-1] == '-' and command[-3] == '-c' and 'private-ref' not in str(command)
                names = tomllib.loads(command[-2])['mcp_servers']['osk-system']['env_vars']
                assert set(names) == {keep,'OSK_GROWTH_WORKER','OSK_PERSON_REVIEW','OSK_PERSON_REFS','OSK_PERSON_RECHECKS'}
                assert len(names) == 5 and command[-2] in harness.get('codex').resume_argv(command, 'same')
            source = dict(harness='codex', conversation_id='parent-tid', model='parent-model', effort='high',
                          approval_policy='never', sandbox_policy={'type': 'read-only'})
            with patch.object(worker_preflight, 'preflight', return_value='codex'):
                fork = forwarded(response_growth.command(VAULT, source, 'codex', {}))
            assert fork[-2:] == ['parent-tid', '-'] and 'OSK_GROWTH_WORKER' in fork[-3], fork
            codex = harness.get('codex')
            assert codex.resume_argv(fork, 'child-tid') == ['codex', 'exec', 'resume', *fork[3:-2], 'child-tid', '-']
            assert codex.resume_argv(fork, 'parent-tid') is None
            assert config.read_text(encoding='utf8') == text
            assert forwarded(['claude', '-p']) == ['claude', '-p']
            config.write_text('', encoding='utf8')
            assert forwarded(argv) == argv
            direct = ['codex', 'exec', '--config=mcp_servers.osk-system.command=python']
            assert 'OSK_PERSON_REFS' in forwarded(direct)[-1]
        """)

    def test_codex_review_uses_trusted_project_server_in_launch_directory(self):
        self.check_case("""
            import os, tomllib
            from unittest.mock import patch
            home = VAULT.root / 'codex-home'
            home.mkdir()
            config = home / 'config.toml'
            project = VAULT.root / 'project'
            folder = project / '.codex'
            folder.mkdir(parents=True)
            (folder / 'config.toml').write_text('mcp_servers.osk-system={command="python",env_vars=["PROJECT"]}', encoding='utf8')
            user = 'mcp_servers.osk-system={command="python",env_vars=["HOME"]}'
            trust = f"projects.'{os.path.normcase(str(project))}'.trust_level='trusted'"
            def check_forwarding(settings, keep, cwd, *options):
                config.write_text(settings, encoding='utf8')
                with patch.object(worker_process, 'check_command', return_value={'ok':False}) as check:
                    growth.run(VAULT, ['codex', 'exec', *options, '-'], cwd=cwd,
                               worker_env={'CODEX_HOME':str(home)}, capture=False)
                command = check.call_args.args[1]
                names = tomllib.loads(command[command.index('-c')+1])['mcp_servers']['osk-system']['env_vars']
                assert set(names) == {keep,'OSK_GROWTH_WORKER','OSK_PERSON_REVIEW','OSK_PERSON_REFS','OSK_PERSON_RECHECKS'}, names
            trusted = user + chr(10) + trust
            check_forwarding(user, 'HOME', project)
            check_forwarding(trusted, 'PROJECT', project)
            check_forwarding(trust, 'PROJECT', project)
            for flags in [('-C', 'project'), ('--cd', str(project)), ('--cd=./project',), ('-Cproject',)]:
                check_forwarding(trusted, 'PROJECT', VAULT.root, *flags)
            check_forwarding(trust, 'PROJECT', VAULT.root, '-C', 'project')
            check_forwarding(trusted, 'HOME', project, '--cd', '..')
        """)

    def test_growth_inherits_effort_up_to_xhigh_and_caps_above_xhigh(self):
        self.check_case("""
            import json
            from unittest.mock import patch
            from osk import harness, worker_preflight
            home = VAULT.root / 'codex-home'
            home.mkdir()
            config = home / 'config.toml'
            codex, cap = harness.get('codex'), ['-c', 'model_reasoning_effort="xhigh"']
            def checked(*options, inherited=''):
                config.write_text(f'model_reasoning_effort = "{inherited}"' if inherited else '', encoding='utf-8')
                with patch.object(worker_process, 'check_command', return_value={'ok': False}) as check:
                    growth.run(VAULT, ['codex', 'exec', *options, '-'], worker_env={'CODEX_HOME': str(home)}, capture=False)
                command = check.call_args.args[1]
                assert command[:2 + len(options)] == ['codex', 'exec', *options] and command[-1] == '-', command
                return command[2 + len(options):-1]
            for level in ('', 'low', 'medium', 'high', 'xhigh'):
                assert checked('--json', inherited=level) == [], level
            for level in ('max', 'ultra', 'persistent'):
                assert checked('--json', inherited=level) == cap, level
                assert checked('-c', f'model_reasoning_effort="{level}"', inherited='low') == cap, level
                assert checked(f'--config=model_reasoning_effort={level}') == cap, level
            # The command wins over the config file, and its last value wins over earlier ones.
            assert checked('-c', 'model_reasoning_effort="low"', inherited='ultra') == []
            assert checked('-c', 'model_reasoning_effort="ultra"', '-c', "model_reasoning_effort='low'") == []
            assert checked('--ignore-user-config', inherited='ultra') == []
            plain = ['codex', 'exec', 'fork', '--json', 'parent-tid', '-']
            fork = harness.codex.cap_effort_argv(plain, [{'model_reasoning_effort': 'ultra'}])
            assert fork == [*plain[:4], *cap, 'parent-tid', '-'], fork
            assert codex.resume_argv(fork, 'child-tid') == ['codex', 'exec', 'resume', '--json', *cap, 'child-tid', '-']

            # Claude Code applies its own cap to every source, so the engine only declares it.
            claude = harness.get('claude')
            argv = claude.growth_argv('claude', 'python', 'server.py', 'vault')
            assert claude.subscription_only(argv), argv
            for settings in (argv[argv.index('--settings') + 1], worker_preflight.CLAUDE_FORK_SETTINGS):
                assert json.loads(settings)['maxEffortLevel'] == 'xhigh', settings
                assert json.loads(settings)['ultracode'] is False, settings
            # A command saved by an older setup gets the cap when it runs. Settings the user wrote do not change.
            def launched(settings):
                saved = [settings if flag == '--settings' else arg for flag, arg in zip(['', *argv], argv)]
                with patch.object(worker_process, 'check_command', return_value={'ok': False}) as check:
                    growth.run(VAULT, saved, worker_env={}, capture=False)
                return check.call_args.args[1], saved
            assert launched('{"forceLoginMethod":"claudeai"}')[0] == argv
            assert launched('{"forceLoginMethod":"claudeai","maxEffortLevel":"xhigh"}')[0] == argv
            for own in ('{"forceLoginMethod":"claudeai","maxEffortLevel":"medium"}', 'my-settings.json'):
                command, saved = launched(own)
                assert command == saved and own in command, command
        """)

    def test_resume_argv_carries_only_known_arguments(self):
        self.check_case("""
            from pathlib import Path
            from unittest.mock import patch
            from osk import harness, worker_usage
            claude, codex = harness.get('claude'), harness.get('codex')
            argv = claude.growth_argv('claude', 'python', 'server.py', 'root')
            assert claude.resume_argv(argv, 's-0001-abcd') == [*argv, '--resume', 's-0001-abcd']
            fork = ['claude', '-p', '--resume', 'parent', '--fork-session', '--no-session-persistence']
            assert claude.resume_argv(fork, 's-0001-abcd') is None
            pfork = ['claude', '-p', '--resume', 'parent', '--fork-session', '--model', 'claude-m']
            assert claude.resume_argv(pfork, 's-0001-abcd') == ['claude', '-p', '--model', 'claude-m', '--resume', 's-0001-abcd']
            assert claude.resume_argv(pfork, 'parent') is None  # never resume the live parent conversation
            assert claude.resume_argv(['claude', '--verbose'], 's-0001-abcd') is None    # not print mode
            # The daily Codex command is the user's; `--sandbox` becomes the setting resume understands.
            user = ['codex', 'exec', '--json', '--skip-git-repo-check', '--sandbox', 'read-only', '-c', 'a="b"',
                    '--model', 'gpt-5.6-sol', '-']
            assert codex.resume_argv(user, 't-0001-abcd') == [
                'codex', 'exec', 'resume', '--json', '--skip-git-repo-check', '-c', 'a="b"', '--model', 'gpt-5.6-sol',
                '-c', 'sandbox_mode="read-only"', 't-0001-abcd', '-']
            cfork = ['codex', 'exec', 'fork', '--json', '--model', 'gpt-5.6-sol', '-c', 'a="b"', 'parent-tid', '-']
            assert codex.resume_argv(cfork, 't-0001-abcd') == [
                'codex', 'exec', 'resume', '--json', '--model', 'gpt-5.6-sol', '-c', 'a="b"', 't-0001-abcd', '-']
            assert codex.resume_argv(cfork, 'parent-tid') is None  # never resume the live parent thread
            assert codex.resume_argv(['codex', 'exec', '-c', 'sandbox_mode="read-only"', '-'], 't-0001-abcd') == [
                'codex', 'exec', 'resume', '-c', 'sandbox_mode="read-only"', 't-0001-abcd', '-']
            for argv in (['codex', 'exec', 'fork', '--ephemeral', '--json', '-'],       # the conversation review fork
                         ['codex', 'exec', '--ephemeral', '-'], ['codex', 'exec', '--model=x', '-'],
                         ['codex', 'exec', '--model'], ['codex', 'review', '-'],
                         # The flag outranks `-c sandbox_mode`; moved, both are `-c` and the later wins (#420 review).
                         ['codex', 'exec', '--sandbox', 'read-only', '-c', 'sandbox_mode="danger-full-access"', '-'],
                         ['codex', 'exec', '-c', ' sandbox_mode="x"', '-s', 'read-only', '-'],
                         ['codex', 'exec', '--sandbox', 'read"x', '-']):
                assert codex.resume_argv(argv, 't-0001-abcd') is None, argv
            assert harness.get('kiro').resume_argv(['kiro'], 'x-0001-abcd') is None
            # Codex reads the whole thread again after a resume, so the run's share is taken off.
            first = {'measured': True, 'tokens': 100, 'cache_read': 900, 'requests': 3, 'misses': [[1, 0.5]]}
            whole = {'measured': True, 'tokens': 120, 'cache_read': 1890, 'requests': 4, 'misses': [[1, 0.5], [3, 0.7]]}
            with patch.object(worker_usage, 'usage', lambda *a, **k: whole):
                got = worker_usage.with_retry(first, Path('x'), ['codex', 'exec', '-'])
            assert (got['tokens'], got['cache_read'], got['requests'], got['misses']) == (120, 1890, 4, whole['misses']), got
            assert got['retry'] == {'measured': True, 'tokens': 20, 'cache_read': 990, 'requests': 1, 'misses': [[0, 0.7]]}
            unmeasured = {'measured': False, 'reason': 'no per-request usage'}
            with patch.object(worker_usage, 'usage', lambda *a, **k: unmeasured):
                got = worker_usage.with_retry(first, Path('x'), ['codex', 'exec', '-'])
            assert got == {**first, 'retry': unmeasured, 'partial': True}, got
            with patch.object(worker_usage, 'usage', lambda *a, **k: whole):
                got_fu = worker_usage.with_followup(first, Path('x'), ['codex', 'exec', '-'])
            assert got_fu['followup'] == {'measured': True, 'tokens': 20, 'cache_read': 990, 'requests': 1, 'misses': [[0, 0.7]]}, got_fu
            # A thread record that did not grow (resume wrote elsewhere) is not subtracted into negative tokens.
            with patch.object(worker_usage, 'usage', lambda *a, **k: dict(whole, requests=2, tokens=50)):
                got = worker_usage.with_retry(first, Path('x'), ['codex', 'exec', '-'])
            assert got['partial'] and got['tokens'] == 100 and not got['retry']['measured'], got
            rows = [{'kind': 'plan', 'rid': 'p', 'daily': {'kind': 'scope'}},
                    {'kind': 'run', 'manifest': 'p', 'usage': {**first, 'partial': True}}]
            from osk import growth_daily
            assert growth_daily._scope_unit(rows) == (growth_daily.SCOPE_UNIT_COST, 0)
            out = VAULT.root / 'events.jsonl'
            out.write_text(json.dumps({'type': 'thread.started', 'thread_id': 't-0001-abcd'}) + chr(10), encoding='utf-8')
            assert worker_usage.session(out, ['codex', 'exec', '-']) == 't-0001-abcd'
            assert worker_usage.session(out, ['claude', '-p']) is None
            out.write_text(json.dumps({'type': 'result', 'session_id': 'bad id; rm'}) + chr(10), encoding='utf-8')
            assert worker_usage.session(out, ['claude', '-p']) is None
        """)

    def test_worker_hooks_do_not_feed_maintenance_into_new_conversations(self):
        self.check_case("""
            node('A')
            change = "import os,subprocess; assert os.environ.get('OSK_GROWTH_WORKER')=='1'; hooks=Path(growth.__file__).resolve().parents[1]/'scripts/hooks'; results=[subprocess.run([sys.executable,'-B',str(hooks/name)],input=b'{}',capture_output=True,timeout=20) for name in ('claude_session_start.py','claude_prompt_submit.py','capture_stop.py')]; assert all(r.returncode==0 and not r.stdout and not r.stderr for r in results),results"
            result = growth.run(VAULT, [sys.executable,'-c',packet_worker('from pathlib import Path; '+change)],limit=2)
            assert result['ok'], result
            assert not growth.run(VAULT, ['unused-command'])['selected']
        """)

    def test_timeout_stops_owned_descendants(self):
        self.check_case("""
            import time
            node('A')
            marker = VAULT.root / 'late-child.txt'
            child = "import pathlib,time; time.sleep(4); pathlib.Path('late-child.txt').write_text('survived')"
            parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); sys.stdin.read(); time.sleep(20)"
            result = growth.run(VAULT, [sys.executable,'-c',parent],timeout=1)
            assert not result['ok'] and result['error'], result
            assert result['cleanup_error'] is None, result
            time.sleep(4)
            assert not marker.exists(), 'descendant survived runner timeout'
            assert growth_plan.plan(VAULT)['candidates']
        """)

    @unittest.skipUnless(os.name == 'nt', 'only Windows cleans the tree with taskkill /T')
    def test_tree_cleanup_fails_only_while_a_tree_process_runs(self):
        # taskkill /T kills leaves first. A venv launcher ends with its child before its own
        # turn, so the call fails although nothing of the tree is left running.
        self.check_case("""
            import subprocess
            from unittest.mock import patch
            from osk import native_cli
            # An older process naming the root as parent outlived an earlier owner of that pid.
            table = {10: (1, 'python.exe'), 11: (10, 'python.exe'), 12: (10, 'Taskmgr.exe'), 13: (11, 'conhost.exe')}
            with patch.object(native_cli, 'process_created', {10: 100, 11: 150, 12: 50, 13: 160}.get):
                assert set(worker_process._tree(table, {10: 100})) == {10, 11, 13}
            run = subprocess.run
            lost = subprocess.CompletedProcess([], 128, b'', b'ERROR: There is no running instance of the task.')
            def worker():
                return subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, creationflags=0x08000200)
            with patch.object(worker_process.subprocess, 'run', lambda argv, **kw: (run(argv, **kw), lost)[1]):
                assert worker_process.stop_tree(worker()) is None
            with patch.object(worker_process.subprocess, 'run', lambda argv, **kw: lost):  # kills nothing
                error = worker_process.stop_tree(worker())
            assert error and error.startswith('process-tree cleanup was not confirmed'), error
            # #231 review: after the snapshot the root starts a child and exits first, so taskkill
            # finds no root. The base interpreter keeps a venv launcher from between them, and the
            # child's own console keeps the root's conhost from outliving the root.
            late = ("import os,subprocess,sys; print(flush=True); sys.stdin.read(); print(subprocess.Popen("
                    "[sys.executable,'-c','import time; time.sleep(60)'],cwd=os.path.dirname(sys.executable),"
                    "creationflags=0x08000000).pid, flush=True)")
            root = subprocess.Popen([sys._base_executable, '-c', late], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=0x08000200)
            root.stdout.readline()
            child = []
            def vanish(argv, **kw):
                root.stdin.close()
                child.append(int(root.stdout.readline()))
                root.wait(10)
                return lost
            with patch.object(worker_process.subprocess, 'run', vanish):
                error = worker_process.stop_tree(root)
            run(['taskkill', '/PID', str(child[0]), '/F'], capture_output=True)
            assert error and error.startswith('process-tree cleanup was not confirmed'), error
        """)

    def test_preserved_triggers_turn2_scope_brief_followup_all_three_states(self):
        self.check_case("""
            import time
            from unittest.mock import patch
            from osk import (conversation_capture, conversation_cite, conversation_state, doctor,
                             harness, scope_memory, usage_health, worker_usage)

            def make_conv(sid, session='fu-sess'):
                path = VAULT.root / f'{sid}.jsonl'
                rows = [
                    {'type': 'user', 'sessionId': sid, 'uuid': f'{sid}-u1',
                     'message': {'role': 'user', 'content': f'durable decision for {sid}'}},
                    {'type': 'assistant', 'sessionId': sid, 'uuid': f'{sid}-a1',
                     'message': {'role': 'assistant', 'id': f'{sid}-m1',
                                 'content': [{'type': 'text', 'text': f'confirmed finding for {sid}'}],
                                 'stop_reason': 'end_turn'}},
                ]
                path.write_text(''.join(json.dumps(r) + '\\n' for r in rows), encoding='utf-8')
                assert conversation_capture.capture(VAULT, 'claude', sid, str(path), session, space='00_Scope/W1')['ok']
                legacy(sid, path)

            turn1_preserved = (
                "import json, sys; "
                "from osk import distillation; from osk.vault import Vault; "
                "VAULT = Vault.open(); "
                "text = sys.stdin.read(); "
                "plan = json.loads(text.rsplit('Finish once every selected candidate has a disposition.' + chr(10), 1)[1]); "
                "reviews = []\\n"
                "for j in plan['scope_jobs']:\\n"
                "    ref = j['pending_refs'][0]\\n"
                "    dkey = j['key'] + ':n1'\\n"
                "    title = 'Preserved Node ' + j['conversation_id']\\n"
                "    res = distillation.create_node(VAULT, {'key': dkey, 'sources': [ref], 'hub': 'W1'}, "
                "        title=title, summary='saved fact', body='Durable claim recorded from conversation.', "
                "        drafter='test-model', space='00_Scope/W1')\\n"
                "    assert res['ok'] and res['distillation']['status'] == 'complete', res\\n"
                "    reviews.append({'key': j['key'], 'outcome': 'preserved', 'reason': 'Saved durable claim.', "
                "                    'targets': [{'key': dkey}]})\\n"
                "pkt = {'osk_reviews': {'manifest': plan['manifest'], 'domain': [], 'scope': reviews}}; "
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "    'session_id': 'worker-sess-1234', 'result': json.dumps(pkt)}))"
            )

            turn2_updated = (
                "import json, re, sys; "
                "from osk import scope_memory; from osk.vault import Vault; "
                "VAULT = Vault.open(); "
                "prompt = sys.stdin.read(); "
                "assert '[[<exact node title>]]' in prompt and 'Preserved Node conv-upd' in prompt, prompt; "
                "items = json.loads(prompt.strip().splitlines()[-1]); "
                "manifest = re.search(r'manifest[^a-zA-Z0-9-]+([0-9a-f-]+)', prompt).group(1); "
                "brief = '- Next session rule: check [[Preserved Node conv-upd]] first.'; "
                "w = scope_memory.replace(VAULT, items[0]['session'], brief, space=items[0]['space']); "
                "assert w['ok'], w; "
                "pkt = {'osk_scope_briefs': {'manifest': manifest, 'scope': [{"
                "    'key': items[0]['key'], 'status': 'updated', 'reason': 'Essential next-session rule.', "
                "    'targets': [{'text': brief}]}]}}; "
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps(pkt)}))"
            )

            turn2_not_needed = (
                "import json, re, sys; "
                "prompt = sys.stdin.read(); "
                "items = json.loads(prompt.strip().splitlines()[-1]); "
                "assert [item['session'] for item in items] == ['fu-sess'], items; "
                "manifest = re.search(r'manifest[^a-zA-Z0-9-]+([0-9a-f-]+)', prompt).group(1); "
                "pkt = {'osk_scope_briefs': {'manifest': manifest, 'scope': [{"
                "    'key': items[0]['key'], 'status': 'not_needed', "
                "    'reason': 'Details live in the preserved node; no immediate next-session constraint.'}]}}; "
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': json.dumps(pkt)}))"
            )

            turn1_no_value = (
                "import json, sys; "
                "text = sys.stdin.read(); "
                "plan = json.loads(text.rsplit('Finish once every selected candidate has a disposition.' + chr(10), 1)[1]); "
                "j = plan['scope_jobs'][0]; "
                "pkt = {'osk_reviews': {'manifest': plan['manifest'], 'domain': [], 'scope': ["
                "    {'key': j['key'], 'outcome': 'no_value', 'reason': 'Transient chat.'}]}}; "
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, "
                "    'session_id': 'worker-sess-9999', 'result': json.dumps(pkt)}))"
            )

            # 1) preserved -> Turn 2 updated (with [[node title]] link)
            make_conv('conv-upd')
            with patch.object(worker_usage, 'provider', lambda cmd: 'claude'), \\
                 patch.object(worker_usage, 'limited', lambda *a, **k: False), \\
                 patch.object(harness.get('claude'), 'resume_argv', lambda cmd, sid: [sys.executable, '-B', '-c', turn2_updated]):
                r1 = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_preserved], limit=1, queues={'scope_jobs'})
            assert r1['ok'] and r1['followup']['state'] == 'applied', r1
            assert r1['followup']['scope'][next(iter(r1['scope_outcomes']))] == 'updated', r1
            sb1 = next(iter(r1['scope_outcomes'].values()))['review']['scope_brief']
            assert sb1['status'] == 'updated' and '[[Preserved Node conv-upd]]' in sb1['targets'][0]['text'], sb1

            # 2) preserved -> Turn 2 not_needed (explicit negative judgment recorded!)
            make_conv('conv-neg')
            with patch.object(worker_usage, 'provider', lambda cmd: 'claude'), \\
                 patch.object(worker_usage, 'limited', lambda *a, **k: False), \\
                 patch.object(harness.get('claude'), 'resume_argv', lambda cmd, sid: [sys.executable, '-B', '-c', turn2_not_needed]):
                r2 = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_preserved], limit=1, queues={'scope_jobs'})
            assert r2['ok'] and r2['followup']['state'] == 'applied', r2
            sb2 = next(iter(r2['scope_outcomes'].values()))['review']['scope_brief']
            assert sb2['status'] == 'not_needed' and 'no immediate' in sb2['reason'], sb2

            # 3) preserved -> non-resumable worker -> unjudged (preserved stays complete & ok!)
            make_conv('conv-unj')
            r3 = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_preserved], limit=1, queues={'scope_jobs'})
            assert r3['ok'] and r3['followup']['state'] == 'unjudged' and r3['followup']['skipped'], r3
            sb3 = next(iter(r3['scope_outcomes'].values()))['review']['scope_brief']
            assert sb3['status'] == 'unjudged' and 'not resumable' in sb3['reason'], sb3

            # 4) no_value -> Turn 2 does NOT trigger at all
            make_conv('conv-nov')
            r4 = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_no_value], limit=1, queues={'scope_jobs'})
            assert r4['ok'] and 'followup' not in r4, r4

            # 5) usage_health and doctor report all 3 post-preserved brief states cleanly
            g = usage_health._growth(VAULT, time.time())
            counts = g['apps']['claude']
            assert (counts['preserved_brief_updated'], counts['preserved_brief_not_needed'], counts['preserved_brief_unjudged']) == (1, 1, 1), counts
            items = doctor._usage_items({'growth': g, 'backup': {'state': 'unobserved'}, 'alerts': {}})
            assert any('post-preserved briefs: 1 updated, 1 not needed, 1 unjudged' in i['detail'] for i in items), items

            # One failed read must not hide a readable job or send an invented empty brief.
            make_conv('conv-read-fail', session='unreadable')
            make_conv('conv-read-ok')
            read = scope_memory.read
            def read_one(vault, session, space):
                if session == 'unreadable':
                    raise PermissionError('read denied')
                return read(vault, session, space)

            with patch.object(scope_memory, 'read', read_one), \\
                 patch.object(worker_usage, 'provider', lambda cmd: 'claude'), \\
                 patch.object(worker_usage, 'limited', lambda *a, **k: False), \\
                 patch.object(harness.get('claude'), 'resume_argv', lambda cmd, sid: [sys.executable, '-B', '-c', turn2_not_needed]):
                mixed = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_preserved], limit=2, queues={'scope_jobs'})
            assert mixed['ok'] and mixed['followup']['state'] == 'incomplete', mixed
            outcomes = mixed['scope_outcomes']
            assert all(s['status'] == 'complete' and s['outcome'] == 'preserved' for s in outcomes.values()), outcomes
            assert mixed['followup']['scope'] == {key: s['review']['scope_brief']['status'] for key, s in outcomes.items()}
            briefs = {s['conversation_id']: s['review']['scope_brief'] for s in outcomes.values()}
            assert briefs['conv-read-fail']['status'] == 'unjudged' and 'scope_memory' in briefs['conv-read-fail']['reason'], briefs
            assert briefs['conv-read-ok']['status'] == 'not_needed', briefs

            # A corrupt brief is not empty. When nothing can be read, skip the second turn entirely.
            make_conv('conv-corrupt')
            scope_memory.sm_path(VAULT, 'W1').write_bytes(bytes([255, 254]))
            with patch.object(worker_usage, 'provider', lambda cmd: 'claude'), \\
                 patch.object(harness.get('claude'), 'resume_argv', side_effect=AssertionError('unexpected resume')):
                failed = growth.run(VAULT, [sys.executable, '-B', '-c', turn1_preserved], limit=1, queues={'scope_jobs'})
            assert failed['ok'] and failed['followup']['skipped'] and failed['followup']['state'] == 'unjudged', failed
            saved = next(iter(failed['scope_outcomes'].values()))['review']
            assert saved['outcome'] == 'preserved' and saved['scope_brief']['status'] == 'unjudged', saved
            assert 'scope_memory' in saved['scope_brief']['reason'], saved
        """)
