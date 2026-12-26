"""응답 뒤 검토(fork)의 수트의 한 갈래: fork와 검토의 차례 — 세기, 넘기기, 실패와 재시도.

`tests/test_response_growth.py`의 `ResponseGrowthTests`가 이 클래스를 이어받아 한 클래스로 돈다. 따로 돌리는 파일이 아니다."""
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from response_growth_cases.support import VAULT
from osk import response_growth as rg, worker_preflight  # noqa: E402
import test_growth as base_tests  # noqa: E402


class ForkCases:
    def test_empty_legacy_baseline_excludes_ancestor_finals_once(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            import os
            parent = VAULT.root / 'rollout-parent-own.jsonl'
            child = VAULT.root / 'rollout-child-own_next.jsonl'
            def finish(identity):
                return [{'type':'event_msg','payload':{'type':'task_started','turn_id':identity}},
                        {'type':'event_msg','payload':{'type':'task_complete','turn_id':identity,'last_agent_message':'done'}}]
            def save(path, rows):
                path.write_text(''.join(json.dumps(r)+chr(10) for r in rows), encoding='utf-8')
            header = {'type':'session_meta','payload':{'id':'own'}}
            save(parent, [header] + [r for n in range(9) for r in finish('old-'+str(n))])
            header['payload']['history_base'] = {'thread_id':'own','end_byte_offset':parent.stat().st_size}
            save(child, [header])
            with conversation_state.state_lock(VAULT, 'codex','own') as path:
                state = conversation_state.load_state(VAULT, path,'codex','own')
                state['response_growth'] = {'counter':'finals','seen':[],'count':0,'attempted_count':0}
                conversation_state.save_state(path,state)
            with patch.dict(os.environ, {'CODEX_HOME':str(VAULT.root)}):
                for n in range(1,10):
                    with child.open('a',encoding='utf-8') as f:
                        f.write(''.join(json.dumps(r)+chr(10) for r in finish('new-'+str(n))))
                    source = rg.profile(VAULT, str(child),'codex','own')
                    clock = rg.observe(VAULT, source)
                    assert clock['count'] == n and clock['due'] == (n == 9), clock
                    assert rg.observe(VAULT, source) == clock
                # A modern baseline actually observed before these completions
                # must count them even if they now live in an ancestor page.
                conversation_state.state_path(VAULT, 'codex','own').unlink()
                original_parent = parent.read_bytes()
                save(parent, [{'type':'session_meta','payload':{'id':'own'}}])
                env = {'harness':'codex','session_id':'own','transcript_path':str(parent)}
                with patch.object(rg,'configured',return_value='unused'):
                    rg.initialize(VAULT, env)
                parent.write_bytes(original_parent)
                source = rg.profile(VAULT, str(child),'codex','own')
                assert rg.observe(VAULT, source)['count'] == 18
                # SessionStart before a new page exists also has no history baseline.
                conversation_state.state_path(VAULT, 'codex','own').unlink()
                original_child = child.read_bytes()
                child.unlink()
                with patch.object(rg,'configured',return_value='unused'):
                    rg.initialize(VAULT, dict(env,transcript_path=str(child)))
                child.write_bytes(original_child)
                assert rg.observe(VAULT, rg.profile(VAULT, str(child),'codex','own'))['count'] == 9
        ''')

    def test_paginated_final_counter_keeps_baseline_and_active_page_model(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            import os
            folder = VAULT.root / 'native'
            folder.mkdir()
            parent = folder / 'rollout-first-own.jsonl'
            child = folder / 'rollout-next-own_page.jsonl'
            def rows(model, identity, history=None):
                meta = {'id':'own','cli_version':model,'source':'vscode','originator':'Codex Desktop'}
                if history is not None:
                    meta['history_base'] = history
                return [{'type':'session_meta','payload':meta},
                        {'type':'event_msg','payload':{'type':'task_started','turn_id':identity}},
                        {'type':'turn_context','payload':{'model':model}},
                        {'type':'event_msg','payload':{'type':'task_complete','turn_id':identity,'last_agent_message':'done'}}]
            def save(path, data):
                path.write_text(''.join(json.dumps(r) + chr(10) for r in data), encoding='utf-8')
            save(parent, rows('old-model', 'first'))
            with patch.dict(os.environ, {'CODEX_HOME':str(VAULT.root)}):
                assert rg.observe(VAULT, rg.profile(VAULT, str(parent),'codex','own'))['count'] == 0
                save(child, rows('same-parent-model','second',{'thread_id':'own','end_byte_offset':parent.stat().st_size}))
                source = rg.profile(VAULT, str(child),'codex','own')
                assert source['finals'] == ['first','second'], source
                assert source['model'] == source['cli_version'] == 'same-parent-model', source
                assert source['transcript_path'] == str(child.resolve()), source
                assert rg.observe(VAULT, source)['count'] == 1
                # Upgrade from a baseline that saw only the last page: no retroactive Stops.
                with conversation_state.state_lock(VAULT, 'codex','own') as path:
                    state = conversation_state.load_state(VAULT, path,'codex','own')
                    state['response_growth'] = {'counter':'finals','seen':['second'],'count':3,'attempted_count':0}
                    conversation_state.save_state(path,state)
                assert rg.observe(VAULT, source)['count'] == 3
                with child.open('a',encoding='utf-8') as f:
                    f.write(''.join(json.dumps(r) + chr(10) for r in rows('same-parent-model','third')[1:]))
                source = rg.profile(VAULT, str(child),'codex','own')
                assert rg.observe(VAULT, source)['count'] == 4
                assert rg.observe(VAULT, source)['count'] == 4
                parent.write_bytes(parent.read_bytes().replace(b'old-model',b'bad-model'))
                assert not rg._source_unchanged(source)
                try:
                    rg.observe(VAULT, dict(source,finals=['first','third']))
                    raise AssertionError('lost completion accepted')
                except ValueError:
                    pass
        ''')

    def test_only_successful_native_final_answers_count(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'native.jsonl'
            total = {'input_tokens': 500, 'cached_input_tokens': 400, 'output_tokens': 25}
            usage = {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': total, 'last_token_usage': {'input_tokens': 500}}}}
            rows = [{'type': 'session_meta', 'payload': {'id': 'own', 'cwd': folder,
                     'source': 'vscode', 'originator': 'Codex Desktop'}},
                    {'type': 'turn_context', 'payload': {'model': 'same-model', 'effort': 'high'}},
                    usage, usage,
                    {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 't1', 'last_agent_message': 'done'}},
                    {'type': 'turn_context', 'payload': {'model': 'next-model', 'effort': 'low'}}]
            path.write_text(''.join(json.dumps(r) + '\n' for r in rows) + '{"partial":', encoding='utf-8')
            result = rg.profile(VAULT, str(path), 'codex', 'own')
            self.assertEqual(result['usage'], total)
            self.assertEqual(result['finals'], ['t1'])
            self.assertEqual(result['model'], 'same-model')
            self.assertEqual((result['source'], result['originator']), ('vscode', 'Codex Desktop'))
            self.assertTrue(result['active'])
            with self.assertRaisesRegex(ValueError, 'identity mismatch'):
                rg.profile(VAULT, str(path), 'codex', 'other')
            rows = rows[:-1] + [
                {'type':'event_msg','payload':{'type':'task_started','turn_id':'failed'}},
                {'type':'event_msg','payload':{'type':'task_complete','turn_id':'failed','error':'failure','last_agent_message':'error reply'}},
                {'type':'event_msg','payload':{'type':'task_started','turn_id':'aborted'}},
                {'type':'event_msg','payload':{'type':'turn_aborted','turn_id':'aborted'}}]
            path.write_text(''.join(json.dumps(r)+'\n' for r in rows), encoding='utf-8')
            result = rg.profile(VAULT, str(path), 'codex', 'own')
            self.assertEqual(result['finals'], ['t1'])
            self.assertFalse(result['last_successful'])

            def assistant(mid, stop='tool_use', **kwargs):
                return {'type': 'assistant', 'sessionId': 'own', 'uuid': f'row-{mid}', **kwargs,
                        'message': {'id': mid, 'model': 'claude-same', 'stop_reason': stop,
                                    'content':[{'type':'text','text':'answer'}]}}
            rows = [assistant('m1'), assistant('m1'), assistant('m2', 'end_turn'),
                    assistant('side', 'end_turn', isSidechain=True), assistant('agent', agentId='worker')]
            path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
            result = rg.profile(VAULT, str(path), 'claude', 'own')
            self.assertEqual(result['finals'], ['m2'])
            self.assertFalse(result['active'])
            thinking = assistant('m3', 'end_turn')
            thinking['message']['content'] = [{'type':'thinking','thinking':'internal'}]
            with path.open('a', encoding='utf-8') as f:
                f.write(json.dumps(thinking) + '\n')
            self.assertTrue(rg.profile(VAULT, str(path), 'claude', 'own')['active'])
            with path.open('a', encoding='utf-8') as f:
                f.write(json.dumps(assistant('m3', 'end_turn')) + '\n')
            self.assertEqual(rg.profile(VAULT, str(path), 'claude', 'own')['finals'], ['m2','m3'])

    def test_claude_fork_runs_with_source_permission_mode_verbatim(self):
        with tempfile.TemporaryDirectory() as folder:
            path, exe = Path(folder) / 'native.jsonl', Path(folder) / 'cli.exe'
            exe.touch()
            def user(mode=None, **kwargs):
                return {'type': 'user', 'sessionId': 'own', 'uuid': 'prompt', 'cwd': folder, 'version': '2.1.280', **kwargs,
                        **({'permissionMode': mode} if mode else {}), 'message': {'role': 'user', 'content': 'q'}}
            def final(mid):
                return {'type': 'assistant', 'sessionId': 'own', 'uuid': f'row-{mid}', 'message': {
                    'id': mid, 'model': 'claude-same', 'stop_reason': 'end_turn',
                    'content': [{'type': 'text', 'text': 'answer'}]}}
            def write(rows):
                path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
                return rg.profile(VAULT, str(path), 'claude', 'own')
            # The mode in force at the last final: later rows without the field and sidechains keep it.
            rows = [user('auto'), final('m1'), user('bypassPermissions'), user(),
                    user('plan', isSidechain=True), final('m2')]
            source = write(rows)
            self.assertEqual(source['permission_mode'], 'bypassPermissions')
            missing = write([user(), final('m1')])
            self.assertIsNone(missing['permission_mode'])
            env = {'CLAUDE_CONFIG_DIR': folder}
            login = {'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max'}
            def inspect(argv, **kwargs):
                text = '2.1.280' if argv[1:] == ['--version'] else json.dumps(login)
                return subprocess.CompletedProcess(argv, 0, text, '')
            with patch.object(rg.subprocess, 'run', side_effect=inspect) as call:
                for mode in ('acceptEdits', 'auto', 'bypassPermissions', 'default', 'manual', 'dontAsk', 'plan'):
                    with self.subTest(mode=mode):
                        argv = rg.command(VAULT, {**source, 'permission_mode': mode}, str(exe), env)
                        self.assertEqual(argv.count('--permission-mode'), 1)
                        self.assertEqual(argv[argv.index('--permission-mode') + 1], mode)
                        # Only the deny hook is added (#85): tool definitions and MCP stay the source's.
                        self.assertEqual(argv[argv.index('--settings') + 1], worker_preflight.CLAUDE_FORK_SETTINGS)
                        self.assertFalse({'--tools', '--allowedTools', '--disallowedTools', '--strict-mcp-config',
                                          '--mcp-config'} & set(argv))
                        # --permission-mode bypassPermissions alone enables bypass; nothing wider is added.
                        self.assertFalse({'--dangerously-skip-permissions',
                                          '--allow-dangerously-skip-permissions'} & set(argv))
                for mode in (None, '', 'bogus', 'BypassPermissions', ['auto']):
                    with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'permission mode'):
                        rg.command(VAULT, {**source, 'permission_mode': mode}, str(exe), env)
                for gate in (lambda s: rg.command(VAULT, s, str(exe), env),
                             lambda s: worker_preflight.preflight(VAULT, s, str(exe), env, require_version=False)):
                    with self.assertRaisesRegex(ValueError, 'permission mode'):
                        gate(missing)
                # Before the first final there is no mode to copy yet; routing still checks the CLI.
                self.assertEqual(worker_preflight.preflight(VAULT, {**missing, 'finals': []}, str(exe), env, require_version=False), str(exe))
                login['loggedIn'] = 'false'
                with self.assertRaisesRegex(ValueError, 'subscription login'):
                    worker_preflight.preflight(VAULT, source, str(exe), env)
            self.assertTrue(all(c.args[0][1:] in (['--version'], ['auth', 'status']) for c in call.call_args_list))
            # A mode change between the checked source and the fork never forks. The file is the
            # checked source again, so the mode is the only difference (the control below forks).
            write(rows)
            job = {'harness': 'claude', 'conversation_id': 'own'}
            with patch.object(worker_preflight, 'preflight', return_value=str(exe)), \
                    patch.object(rg.growth, 'run', return_value={'ok': True, 'state': 'complete'}) as fork:
                result = rg.run(VAULT, {**source, 'permission_mode': 'default'}, job, str(exe))
                self.assertEqual(result['state'], 'unavailable')
                self.assertIn('source advanced', result['error'])
                self.assertFalse(fork.called)
                self.assertEqual(rg.run(VAULT, source, job, str(exe))['state'], 'complete')
                self.assertEqual(fork.call_count, 1)

    def test_turned_off_harness_neither_forks_nor_reviews_in_session(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, doctor, setup, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from osk import harness as adapters
            from unittest.mock import patch
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root / 'native.jsonl'
            rows = [{'type':'session_meta','payload':{'id':'own','cwd':str(VAULT.root),'cli_version':'0.155.0',
                        'model_provider':'openai','source':'cli','originator':'codex_cli_rs'}},
                    {'type':'turn_context','payload':{'turn_id':'t1','cwd':str(VAULT.root),'model':'same-model',
                        'effort':'high','approval_policy':'never','sandbox_policy':{'type':'read-only'}}},
                    {'type':'response_item','payload':{'type':'message','role':'user',
                        'content':[{'type':'input_text','text':'question'}]}},
                    {'type':'response_item','payload':{'type':'message','role':'assistant',
                        'content':[{'type':'output_text','text':'answer'}]}},
                    {'type':'event_msg','payload':{'type':'task_complete','turn_id':'t1','last_agent_message':'answer'}}]
            native.write_text(''.join(json.dumps(r)+'\\n' for r in rows))
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'codex': False}))
            env = {'harness':'codex','session_id':'own','transcript_path':str(native),'cwd':str(VAULT.root),'session':'own'}
            with patch.object(rg.subprocess, 'run', side_effect=AssertionError('CLI asked')):
                assert rg.probe(VAULT, env) == {'mode':'off','reason':rg.OFF}
                start = hook.capture_block(VAULT, env, 'own', startup=True)
                assert 'conversation review off' in start and 'review warning' not in start, start
                pending = conversation_capture.status(VAULT, 'codex','own')['pending_refs']
                for n in range(1, 16):
                    text = hook.capture_block(VAULT, env, 'own') or ''
                    assert 'review cadence' not in text and 'review warning' not in text, (n, text)
                    assert not rg.launch(VAULT, env, 'own')
                state = conversation_capture.status(VAULT, 'codex','own')
                assert state['pending_refs'] == pending and state['reviewed_rounds'] == 0, state
                assert state['response_growth_route']['mode'] == 'off', state
                assert rg.process_stop(VAULT, env)['state'] == 'disabled'
            item = doctor._fork(VAULT, adapters.get('codex'))
            assert item['level'] == 'info' and 'off' in item['detail'], item
            assert setup._fork(VAULT, [adapters.get('codex')], False)['entries']['codex'] == {'action':'keep','path':False}
            for bad in (True, 0, '', ' '):
                rg.config_path(VAULT).write_text(json.dumps({'codex': bad}))
                try:
                    rg.configured(VAULT, 'codex')
                    raise AssertionError(bad)
                except ValueError:
                    pass
        ''')

    def test_codex_ineligible_source_routes_to_foreground_without_consuming_review(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            import subprocess
            patch.object(worker_preflight, '_codex_hook_ready', return_value=True).start()  # see test_codex_preflight_requires_*
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root / 'native.jsonl'
            rows = [{'type':'session_meta','payload':{'id':'own','cwd':str(VAULT.root),
                        'cli_version':'0.155.0','model_provider':'openai'}},
                    {'type':'turn_context','payload':{'turn_id':'t1','cwd':str(VAULT.root),'model':'same-model',
                        'effort':'high','approval_policy':'never','sandbox_policy':{'type':'read-only'}}},
                    {'type':'event_msg','payload':{'type':'user_message','message':'question'}},
                    {'type':'response_item','payload':{'type':'message','role':'user',
                        'content':[{'type':'input_text','text':'question'}]}},
                    {'type':'response_item','payload':{'type':'message','role':'assistant',
                        'content':[{'type':'output_text','text':'answer'}]}},
                    {'type':'event_msg','payload':{'type':'task_complete','turn_id':'t1','last_agent_message':'answer'}}]
            native.write_text(''.join(json.dumps(r)+'\\n' for r in rows))
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'codex':sys.executable}))
            env = {'harness':'codex','session_id':'own','transcript_path':str(native),'cwd':str(VAULT.root),'session':'own'}
            real_run = subprocess.run
            def inspect(argv, **kwargs):
                if argv[0] == 'git':
                    return real_run(argv, **kwargs)
                return subprocess.CompletedProcess(argv, 0,
                    'codex-cli 0.155.0' if '--version' in argv else 'Logged in using ChatGPT', '')
            # Exercise the real Git boundary without spawning a model. The hooks' worker asks (probe).
            with patch.object(rg.subprocess,'run',side_effect=inspect):
                rg.probe(VAULT, env)
                start = hook.capture_block(VAULT, env,'own',startup=True)
                assert 'Git worktree' in start and 'review warning' in start, start
                pending = conversation_capture.status(VAULT, 'codex','own')['pending_refs']
                for n in range(1,16):
                    text = hook.capture_block(VAULT, env,'own')
                    assert ('[osk review cadence' in text) == (n in {9,15}), (n,text)
                    assert not rg.launch(VAULT, env,'own')
                state = conversation_capture.status(VAULT, 'codex','own')
                assert state['pending_refs'] == pending and state['reviewed_rounds'] == 0
                assert state['response_growth']['attempted_count'] == 0
                real_run(['git','init','-q','-b','main',str(VAULT.root)],check=True,capture_output=True)
                assert rg.probe(VAULT, env)['mode'] == 'background'
                # A future restriction must refuse even when Git/auth/version pass.
                rows[1]['payload']['sandbox_policy']['future_restriction'] = True
                native.write_text(''.join(json.dumps(r)+'\\n' for r in rows))
                route = rg.probe(VAULT, env)
                assert route['mode'] == 'foreground' and 'cannot be represented' in route['reason'], route
                # The ChatGPT Web bridge route is refused by name before any native query.
                del rows[1]['payload']['sandbox_policy']['future_restriction']
                rows[1]['payload']['model'] = 'chatgpt-web/pro'
                native.write_text(''.join(json.dumps(r)+'\\n' for r in rows))
                with patch.object(rg.subprocess,'run',side_effect=AssertionError('native query')):
                    route = rg.probe(VAULT, env)
                    assert route['mode'] == 'foreground' and 'ChatGPT Web bridge' in route['reason'], route
                    try:
                        rg.command(VAULT, rg.profile(VAULT, str(native),'codex','own'), sys.executable, {})
                        raise AssertionError('web route accepted')
                    except ValueError as exc:
                        assert 'ChatGPT Web bridge' in str(exc), exc
                source = rg.profile(VAULT, str(native),'codex','own')
                with patch.object(growth,'run',side_effect=AssertionError('provider started')):
                    result = rg.run(VAULT, source, {'harness':'codex','conversation_id':'own'}, sys.executable)
                assert result['state'] == 'unavailable', result
        ''')

    def test_cumulative_fork_usage_is_not_child_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'stdout.jsonl'
            path.write_text(json.dumps({'type': 'turn.completed', 'usage': {
                'input_tokens': 10000, 'cached_input_tokens': 7000, 'output_tokens': 100}}), encoding='utf-8')
            measured = rg.cache_usage(path, {'harness': 'codex', 'usage': {
                'input_tokens': 9000, 'cached_input_tokens': 7000, 'output_tokens': 90}})
            self.assertEqual(measured['input_tokens'], 1000)
            self.assertEqual(measured['cached_fraction'], 0)
            self.assertNotIn('first_request_floor', measured)
            self.assertFalse(rg.cache_usage(path, {'harness': 'codex'})['measured'])
            # The parent's last request bounds the first fork request: a whole-turn miss shows.
            self.assertEqual(rg.cache_usage(path, {'harness': 'codex', 'context': 900, 'usage': {
                'input_tokens': 9000, 'cached_input_tokens': 7000, 'output_tokens': 90}})['first_request_floor'], 0)
            # 2026-10-18 ephemeral CLI fork: parent and resume cumulative, then 23,602 in, 23,424 cached.
            path.write_text(json.dumps({'type': 'turn.completed', 'usage': {
                'input_tokens': 70704, 'cached_input_tokens': 46720, 'output_tokens': 25}}), encoding='utf-8')
            floor = rg.cache_usage(path, {'harness': 'codex', 'context': 23567, 'usage': {
                'input_tokens': 47102, 'cached_input_tokens': 23296, 'output_tokens': 17}})['first_request_floor']
            self.assertGreater(floor, 0.99)

    def test_antigravity_cache_usage_adds_cache_read_to_total_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'stdout.jsonl'
            path.write_text(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS',
                'usage': {'input_tokens': 1000, 'cache_read_tokens': 3000, 'output_tokens': 50}}}), encoding='utf-8')
            measured = rg.cache_usage(path, {'harness': 'antigravity'})
            self.assertEqual((measured['input_tokens'], measured['cached_input_tokens'], measured['cached_fraction']),
                             (4000, 3000, 0.75))

    def test_counter_survives_resume_and_worker_failure_does_not_ack(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            source = {'harness':'claude','conversation_id':'own','finals':[]}
            assert not rg.observe(VAULT, source)['due']
            source['finals'] = [str(i) for i in range(9)]
            assert rg.observe(VAULT, source)['due']
            assert rg.observe(VAULT, source)['count'] == 9
            with patch.object(rg, 'run', return_value={'ok':False,'state':'incomplete'}):
                result = rg.attempt(VAULT, source, {'pending_refs':['fixture'], 'capture_error':None}, 'unused')
            assert result['state'] == 'incomplete'
            assert not rg.observe(VAULT, source)['due']
            assert conversation_capture.status(VAULT, 'claude','own')['reviewed_rounds'] == 0
            source['finals'] = source['finals'][:8]
            try:
                rg.observe(VAULT, source)
                assert False, 'truncated native history was accepted'
            except ValueError:
                pass
        ''')

    def test_shadow_prompt_clock_does_not_trigger_a_fork_and_ninth_stop_does(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root / 'native.jsonl'
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude':sys.executable}))
            env = {'harness':'claude','session_id':'own','transcript_path':str(native),'session':'own',
                   'permission_mode':'bypassPermissions'}
            rg.initialize(VAULT, env)
            def append(n):
                rows = [{'type':'user','sessionId':'own','uuid':f'u{n}','permissionMode':'bypassPermissions',
                         'message':{'role':'user','content':f'question {n}'}},
                        {'type':'assistant','sessionId':'own','uuid':f'a{n}', 'message':{'role':'assistant','id':f'm{n}','model':'parent-model', 'stop_reason':'end_turn','content':[{'type':'text','text':f'answer {n}'}]}}]
                with native.open('a', encoding='utf-8') as f:
                    f.write(''.join(json.dumps(r)+'\\n' for r in rows))
            with patch.object(rg, 'run', return_value={'ok':False,'state':'incomplete'}) as worker, \
                    patch.object(scope_memory,'recovery_block',return_value='RECOVERY_SENTINEL'), \
                    patch.object(worker_preflight,'preflight'):
                for n in range(1, 10):
                    append(n)
                    hook.capture_block(VAULT, env, 'own')
                    before = conversation_capture.status(VAULT, 'claude','own')
                    assert before['prompt_count'] == n, before
                    assert before['response_growth']['count'] == n-1, before
                    if n == 9:  # A switch after the prompt writes no row; Stop's mode in force refuses.
                        switched = rg.process_stop(VAULT, dict(env, permission_mode='default'))
                        assert switched['state'] == 'unavailable' and not worker.called, switched
                    result = rg.process_stop(VAULT, env)
                    assert worker.call_count == (1 if n == 9 else 0), result
                    rg.process_stop(VAULT, env)  # duplicate notification must not count or launch
                assert worker.call_count == 1
                with patch.object(rg.subprocess, 'Popen') as popen:
                    assert rg.launch(VAULT, env, 'own')
                payload = json.loads(popen.return_value.stdin.write.call_args.args[0])
                assert payload['permission_mode'] == 'bypassPermissions', payload
                _vault, source, job, exe = worker.call_args.args
                assert len(job['pending_refs']) == 9 and job['conversation_id'] == 'own', job
                assert not job['organization_jobs']
                planned = {'scope_jobs':[job], 'candidates':[], 'organization_jobs':[]}
                assert 'RECOVERY_SENTINEL' in growth.prompt(VAULT, planned)
                assert source['model'] == 'parent-model'
                rg.initialize(VAULT, env)  # resume must not reset the durable clock
                status = conversation_capture.status(VAULT, 'claude','own')
                assert status['response_growth']['count'] == 9 and status['reviewed_rounds'] == 0, status
                assert 'incomplete' in hook.capture_block(VAULT, env, 'own', startup=True)
            source['finals'] += [str(n) for n in range(9,18)]
            with patch.object(rg, 'run', return_value={'ok':False,'state':'busy'}):
                assert rg.attempt(VAULT, source,job,exe)['state'] == 'busy'
            assert rg.observe(VAULT, source)['due'], 'busy worker consumed a due attempt'
        ''')

    def test_unavailable_cli_routes_to_9_15_input_review_and_recovers_without_reset(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root/'native.jsonl'
            native.write_text(json.dumps({'type':'user','sessionId':'own','uuid':'u1','message':{'role':'user','content':'question'}})+'\\n'+
                json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','message':{'role':'assistant','id':'m1','model':'same-model','stop_reason':'end_turn','content':[{'type':'text','text':'answer'}]}})+'\\n')
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude':sys.executable}))
            env = {'harness':'claude','session_id':'own','transcript_path':str(native),'cwd':str(VAULT.root),'session':'own'}
            # The hooks' worker asks the CLI (probe); the hooks read its verdict.
            with patch.object(worker_preflight,'preflight',side_effect=ValueError('subscription login required')), \
                    patch.object(rg.subprocess,'Popen',side_effect=AssertionError('unavailable fork launched')):
                rg.probe(VAULT, env)
                start = hook.capture_block(VAULT, env,'own',startup=True)
                assert 'review warning' in start and 'subscription login required' in start, start
                rg.after_hook(VAULT, env)   # the hooks' worker captures (#192)
                assert conversation_capture.status(VAULT, 'claude','own')['prompt_count'] == 0
                original = conversation_capture.status(VAULT, 'claude','own')['pending_refs']
                cue = 'cite_round(conversation="claude/own"'
                for n in range(1,16):
                    text = hook.capture_block(VAULT, env,'own')
                    assert ('[osk review cadence' in text) == (n in {9,15}), (n,text)
                    if n in {9,15}:
                        assert 'review warning' in text and cue in text, text
                    assert not rg.launch(VAULT, env,'own')
                before = conversation_capture.status(VAULT, 'claude','own')
                assert before['prompt_count'] == 15 and before['reviewed_rounds'] == 0, before
            with patch.object(worker_preflight,'preflight'):
                rg.probe(VAULT, env)
                hook.capture_block(VAULT, env,'own',startup=True)
                restored = conversation_capture.status(VAULT, 'claude','own')
                assert restored['response_growth_route']['mode'] == 'background'
                assert restored['prompt_count'] == 15 and restored['pending_refs'] == original
                assert restored['response_growth']['count'] == before['response_growth']['count']
                hook.capture_block(VAULT, env,'own')
            # Losing auth between cadence boundaries must surface the overdue review immediately.
            with patch.object(worker_preflight,'preflight',side_effect=ValueError('login expired')):
                rg.probe(VAULT, env)
                text = hook.capture_block(VAULT, env,'own')
                assert 'user turn 17' in text and cue in text and 'separate turn' in text, text
                assert conversation_capture.status(VAULT, 'claude','own')['reviewed_rounds'] == 0
            rg.config_path(VAULT).write_text('{broken')
            text = hook.capture_block(VAULT, env,'own',startup=True)
            assert 'review warning' in text and 'UserPromptSubmit' in text
            assert not rg.launch(VAULT, env,'own'), 'bad configuration prevented capture fallback'
        ''')

    def test_failing_forks_fall_back_to_9_15_review_and_retry_a_day_later(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root/'native.jsonl'
            native.write_text(json.dumps({'type':'user','sessionId':'own','uuid':'u1','message':{'role':'user','content':'question'}})+'\\n'+
                json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','message':{'role':'assistant','id':'m1','model':'same-model','stop_reason':'end_turn','content':[{'type':'text','text':'answer'}]}})+'\\n')
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude':sys.executable}))
            env = {'harness':'claude','session_id':'own','transcript_path':str(native),'cwd':str(VAULT.root),'session':'own'}
            source = {'harness':'claude','conversation_id':'own','finals':[]}
            job = {'pending_refs':['fixture'], 'capture_error':None}
            def stop(n, result):
                source['finals'] = [str(i) for i in range(9 * n)]
                with patch.object(rg, 'run', return_value=result):
                    return rg.attempt(VAULT, source, job, 'unused')
            with patch.object(worker_preflight, 'preflight'):
                rg.observe(VAULT, source)
                assert rg.probe(VAULT, env)['mode'] == 'background'  # the CLI is ready (the hooks' worker asked)
                # One unfinished fork review keeps the fork; a busy worker says nothing about it.
                assert stop(1, {'ok': False, 'state': 'incomplete'})['state'] == 'incomplete'
                assert stop(2, {'ok': False, 'state': 'busy'})['state'] == 'busy'
                assert rg.route(VAULT, env)['mode'] == 'background'
                # The second unfinished review in a row hands the review to the session
                # (measured 2026-10-01: rejected forks left 82 conversations waiting).
                stop(3, {'ok': False, 'state': 'rejected', 'error': 'provider output has no successful final result'})
                route = rg.route(VAULT, env)
                assert route['mode'] == 'foreground' and 'did not finish' in route['reason'], route
                assert 'no successful final result' in route['reason'], route
                assert rg.route(VAULT, env)['changed'] is False, 'the reason must be stable between turns'
                assert not rg.launch(VAULT, env, 'own'), 'a failing fork was launched again'
                text = hook.capture_block(VAULT, env, 'own', startup=True)
                assert 'review warning' in text and 'did not finish' in text, text
                # A day after the last failure the fork is tried again; a finished review clears the run.
                with patch.object(rg.time, 'time', return_value=rg.time.time() + rg.RETRY_AFTER + 1):
                    assert rg.route(VAULT, env)['mode'] == 'background'
                stop(4, {'ok': True, 'state': 'complete'})
                assert 'failed' not in conversation_capture.status(VAULT, 'claude', 'own')['response_growth']
                assert rg.route(VAULT, env)['mode'] == 'background'
        ''')

    def test_fork_that_finished_its_review_is_not_failed_by_remaining_organization(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            sys.path.insert(0, str(Path(rg.__file__).resolve().parents[1] / 'scripts/hooks'))
            import claude_session_start as hook
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root/'native.jsonl'
            native.write_text(json.dumps({'type':'user','sessionId':'own','uuid':'u1','message':{'role':'user','content':'question'}})+'\\n'+
                json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','message':{'role':'assistant','id':'m1','model':'same-model','stop_reason':'end_turn','content':[{'type':'text','text':'answer'}]}})+'\\n')
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude':sys.executable}))
            env = {'harness':'claude','session_id':'own','transcript_path':str(native),'cwd':str(VAULT.root),'session':'own'}
            source = {'harness':'claude','conversation_id':'own','finals':[]}
            job = {'pending_refs':['fixture'], 'capture_error':None}
            def stop(n, result):
                source['finals'] = [str(i) for i in range(9 * n)]
                with patch.object(rg, 'run', return_value=result):
                    return rg.attempt(VAULT, source, job, 'unused')
            def run(review, **changed):
                return {'kind': 'run', 'ok': False, 'state': 'incomplete', 'returncode': 0, 'error': None,
                        'final_reviews': {'state': 'applied', 'errors': []},
                        'scope_outcomes': {'scope-review-x': {'status': review}},
                        'organization_outcomes': {'organization:x': {'status': 'pending', 'remaining_units': 5}},
                        **changed}
            with patch.object(worker_preflight, 'preflight'):
                rg.observe(VAULT, source)
                # The scope's organization takes several passes (Mechanism §9-4 4). After v5.0.0
                # two forks that preserved their review were counted as failed and handed the
                # conversation to in-session review for a day.
                for n in (1, 2, 3):
                    stop(n, run('complete'))
                    assert 'failed' not in conversation_capture.status(VAULT, 'claude', 'own')['response_growth']
                # A refused decision for another job does not undo the review this fork made.
                stop(4, run('complete', final_reviews={'state': 'rejected',
                                                       'errors': ['provider output has no successful final result']}))
                assert 'failed' not in conversation_capture.status(VAULT, 'claude', 'own')['response_growth']
                assert rg.route(VAULT, env)['mode'] == 'background'
                # Nor does its conversation hear that a review waits (#228: org deferral alone made
                # the hook say "background review pending — incomplete").
                assert 'review pending' not in hook.capture_block(VAULT, env, 'own', startup=True)
                # A fork that left its own conversation's review unfinished still counts.
                stop(5, run('pending'))
                assert 'background review pending — incomplete' in hook.capture_block(VAULT, env, 'own', startup=True)
                stop(6, run('pending', returncode=1,
                            final_reviews={'state': 'not_applied', 'errors': ['worker did not exit successfully']}))
                route = rg.route(VAULT, env)
                assert route['mode'] == 'foreground' and 'did not finish' in route['reason'], route
        ''')

    def test_login_loss_after_input_does_not_consume_stop_attempt(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            source = {'harness':'claude','conversation_id':'own','model':'same-model','finals':[]}
            rg.observe(VAULT, source)
            source['finals'] = [str(i) for i in range(9)]
            job = {'harness':'claude','conversation_id':'own','pending_refs':['fixture']}
            with patch.object(worker_preflight,'preflight',side_effect=ValueError('login expired')), \
                    patch.object(growth,'run',side_effect=AssertionError('provider started')):
                result = rg.attempt(VAULT, source,job,'unused')
            assert result['state'] == 'unavailable', result
            status = conversation_capture.status(VAULT, 'claude','own')
            assert status['response_growth']['attempted_count'] == 0
            assert status['reviewed_rounds'] == 0 and rg.observe(VAULT, source)['due']
        ''')

    def test_source_advanced_before_fork_does_not_consume_stop_attempt(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from unittest.mock import patch
            native = VAULT.root / 'native.jsonl'
            rows = [{'type':'assistant','sessionId':'own','uuid':f'a{n}','cwd':str(VAULT.root),'message':{'role':'assistant','id':f'm{n}',
                     'model':'same-model','stop_reason':'end_turn','content':[{'type':'text','text':'answer'}]}}
                    for n in range(9)]
            native.write_text(''.join(json.dumps(r)+'\\n' for r in rows), encoding='utf-8')
            source = rg.profile(VAULT, str(native),'claude','own')
            rg.observe(VAULT, dict(source, finals=[]))
            job = {'harness':'claude','conversation_id':'own','pending_refs':['fixture']}
            def append(row):
                with native.open('a', encoding='utf-8') as f:
                    f.write(json.dumps(row)+'\\n')
            # Claude appends trailers such as stop_hook_summary seconds after Stop, during preflight.
            trailer = lambda *a, **k: append({'type':'system','subtype':'stop_hook_summary','sessionId':'own'})
            with patch.object(worker_preflight,'preflight',side_effect=trailer), \\
                    patch.object(growth,'run',return_value={'ok':False,'state':'incomplete'}) as fork:
                assert rg.attempt(VAULT, source,job,'unused')['state'] == 'incomplete'
            assert fork.call_count == 1 and conversation_capture.status(VAULT, 'claude','own')['response_growth']['attempted_count'] == 9
            # A new user turn before launch never forks and never spends the attempt.
            with native.open('a', encoding='utf-8') as f:
                f.write(''.join(json.dumps(dict(rows[0], uuid=f'a{n}', message=dict(rows[0]['message'], id=f'm{n}')))+'\\n'
                                for n in range(9, 18)))
            source = rg.profile(VAULT, str(native),'claude','own')
            new_turn = lambda *a, **k: append({'type':'user','sessionId':'own','message':{'role':'user','content':'next'}})
            with patch.object(worker_preflight,'preflight',side_effect=new_turn), \\
                    patch.object(growth,'run',side_effect=AssertionError('fork started')):
                result = rg.attempt(VAULT, source,job,'unused')
            assert result['state'] == 'unavailable' and 'source advanced' in result['error'], result
            status = conversation_capture.status(VAULT, 'claude','own')
            assert status['response_growth']['attempted_count'] == 9, status
            assert status['reviewed_rounds'] == 0 and rg.observe(VAULT, source)['due']
        ''')

    def test_claude_auth_refresh_race_retries_the_fork_once(self):
        # 14 of 86 Claude forks (2026-09-25..10-05) exited before inference with this message.
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, worker_preflight
            from unittest.mock import patch
            native = VAULT.root / 'native.jsonl'
            native.write_text(json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','cwd':str(VAULT.root),
                'message':{'role':'assistant','id':'m1','model':'same-model','stop_reason':'end_turn',
                           'content':[{'type':'text','text':'answer'}]}})+'\\n', encoding='utf-8')
            source = rg.profile(VAULT, str(native),'claude','own')
            job = {'harness':'claude','conversation_id':'own','pending_refs':['fixture']}
            (VAULT.root / 'raced').mkdir()
            (VAULT.root / 'raced/stdout.txt').write_text(json.dumps({'type':'result','is_error':True,
                'result':'Failed to refresh OAuth token: another Claude Code process is refreshing it'})+'\\n', encoding='utf-8')
            # A reviewed conversation may quote the message; only the CLI's own final result counts.
            (VAULT.root / 'quoted').mkdir()
            (VAULT.root / 'quoted/stdout.txt').write_text(json.dumps({'type':'assistant','message':{'content':[
                {'type':'text','text':'Failed to refresh OAuth token appeared in this conversation.'}]}})+'\\n'+json.dumps(
                {'type':'result','is_error':True,'result':'Reached the turn limit'})+'\\n', encoding='utf-8')
            raced = {'ok':False,'state':'incomplete','returncode':1,'output':'raced'}
            quoted = {'ok':False,'state':'incomplete','returncode':1,'output':'quoted'}
            other = {'ok':False,'state':'incomplete','returncode':1}
            done = {'ok':True,'state':'complete','returncode':0}
            for runs, calls, waits, final in (([raced, done], 2, 1, done), ([raced, raced], 2, 1, raced),
                                               ([other, done], 1, 0, other), ([quoted, done], 1, 0, quoted)):
                with patch.object(worker_preflight,'preflight',return_value='claude'), patch.object(rg.time,'sleep') as wait, \\
                        patch.object(rg,'cache_usage',return_value={}), \\
                        patch.object(growth,'run',side_effect=runs) as fork:
                    result = rg.run(VAULT, source,job,'unused')
                assert fork.call_count == calls and wait.call_count == waits, (runs, fork.call_count)
                assert result['state'] == final['state'] and result.get('returncode') == final['returncode'], result
        ''')

    def test_fork_supervisor_selects_only_own_snapshot_and_preserves_cwd(self):
        base_tests.GrowthTests().check_case('''
            from osk import integration, scope_memory, conversation_capture, conversation_cite, conversation_review, conversation_state
            from unittest.mock import patch
            stop_profile()
            node('Unrelated Domain candidate')
            node('Other Scope claim', scope='W2')
            long_hub(); long_hub('W2')        # 두 scope 모두 정리 검토의 신호가 있다 — 자기 scope만 실린다
            scope_memory.replace(VAULT, 'own', '', space='00_Scope/W1')
            native = VAULT.root / 'native.jsonl'
            native.write_text(json.dumps({'type':'user','sessionId':'own','uuid':'u1','message':{'role':'user','content':'one-off question'}}) + '\\n' +
                json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','message':{'role':'assistant','id':'m1','stop_reason':'end_turn','content':[{'type':'text','text':'one-off answer'}]}}) + '\\n')
            assert conversation_capture.capture(VAULT, 'claude','own',str(native),'own')['ok']
            job = integration.prompt(VAULT, 'claude','own',include_organization=False,max_rounds=3)
            # 정기 실행이 살아 있으면 조직 검토와 재검토는 그쪽이 맡는다. 없을 때만 fork가 맡는다.
            for daily, scopes in ((True, []), (False, ['W1'])):
                planned = {}
                with patch.object(growth_ledger, 'daily_active', return_value=daily):
                    growth._fork_scope(VAULT, job, planned, 3)
                assert [j['scope'] for j in planned['organization_jobs']] == scopes, (daily, planned)
            source_cwd = VAULT.root / 'project'
            source_cwd.mkdir()
            script = packet_worker(change="assert Path.cwd().name == 'project'".replace('Path.cwd()', '__import__(\"pathlib\").Path.cwd()'))
            with patch.object(integration, 'catchup', side_effect=AssertionError('global catchup')):
                result = growth.run(VAULT, [sys.executable,'-c',script], scope_job=job, cwd=source_cwd)
            assert result['ok'], result
            argv = json.loads((VAULT.root / result['output'] / 'argv.json').read_text(encoding='utf-8'))
            assert argv[1:] == ['-c', script], argv
            assert result['domain_selected'] == 0 and result['scope_selected'] == 1, result
            manifest = [r for r in core.ledger_read(growth_ledger.ledger_path(VAULT)) if r['kind']=='plan'][-1]
            assert [j['scope'] for j in manifest['organization_jobs']] == ['W1'], manifest
            assert result['selected'] == 2 and manifest['timeout_seconds'] == 600
            assert conversation_capture.status(VAULT, 'claude','own')['reviewed_rounds'] == 1
            assert growth_plan.plan(VAULT)['candidates'], 'unrelated Domain work was incorrectly acknowledged'
        ''')

    def test_fork_doctor_shows_route_verdict_without_writing_state_or_secrets(self):
        base_tests.GrowthTests().check_case('''
            from osk import response_growth as rg, integration, cli, conversation_capture, conversation_cite, conversation_review, conversation_state, worker_preflight
            from types import SimpleNamespace
            from unittest.mock import patch
            import io, os, subprocess
            subprocess.run(['git','init','-q','-b','main',str(VAULT.root)], check=True, capture_output=True)
            home = VAULT.root / 'claude-home'
            native = home / 'projects' / 'p' / 'own.jsonl'
            native.parent.mkdir(parents=True)
            native.write_text(json.dumps({'type':'user','sessionId':'own','uuid':'u1','cwd':str(VAULT.root),'version':'2.1.280',
                'permissionMode':'auto','message':{'role':'user','content':'q'}}) + chr(10) +
                json.dumps({'type':'assistant','sessionId':'own','uuid':'a1','message':{'id':'m1','model':'claude-same',
                'stop_reason':'end_turn','content':[{'type':'text','text':'answer'}]}}) + chr(10), encoding='utf-8')
            rg.config_path(VAULT).parent.mkdir(exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude': sys.executable}))
            bridge = 'http://127.0.0.1:17841/v1'
            Path(os.environ['CODEX_HOME']).mkdir(parents=True, exist_ok=True)
            (Path(os.environ['CODEX_HOME']) / 'config.toml').write_text(f'openai_base_url = "{bridge}"', encoding='utf-8')
            os.environ.update(CLAUDE_CONFIG_DIR=str(home), OPENAI_BASE_URL='https://u:pa@s3cret@relay.example/v1?t=s3cret',
                              ANTHROPIC_BASE_URL='https://user:s3cret@proxy.example/v1?key=s3cret')
            calls = []
            def inspect(argv, **kwargs):
                calls.append(argv)
                text = ('true' if argv[0] == 'git' else '2.1.280 (Claude Code)' if argv[1:] == ['--version'] else
                        json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max',
                                    'email': 'person@example.com', 'orgId': 'org-s3cret'}))
                return subprocess.CompletedProcess(argv, 0, text, '')
            def snapshot():
                roots = {VAULT.root, conversation_state.state_path(VAULT, 'claude', 'own').parent, Path(os.environ['CODEX_HOME'])}
                return {str(p): (p.stat().st_mtime_ns, p.is_file() and p.read_bytes())
                        for root in roots for p in root.rglob('*')}
            def doctor(*args):
                out = SimpleNamespace(buffer=io.BytesIO())
                with patch.object(sys, 'stdout', out):
                    cli.main(['fork', 'doctor', '--session', 'own', *args])
                return out.buffer.getvalue().decode('utf-8')
            before = snapshot()
            with patch.object(rg.subprocess, 'run', side_effect=inspect), \\
                    patch.object(rg.subprocess, 'Popen', side_effect=AssertionError('fork launched')):
                text = doctor() + doctor('--json')
                claude, codex, antigravity = json.loads(text[text.index('[\\n'):])
                missing = {'mode': 'foreground', 'reason': 'subscription fork CLI is not configured', 'issue': 'configure'}
                assert antigravity['verdict'] == missing
                assert claude['verdict']['issue'] == 'check'
                assert 'claude: foreground' in text and 'unverified provider' in claude['verdict']['reason'], text
                assert claude['endpoint'] == {'ANTHROPIC_BASE_URL': 'https://proxy.example/v1',
                                              'fork': 'kept; forks refuse it'}, claude
                assert claude['source'] == {'version': '2.1.280', 'model': 'claude-same', 'permission_mode': 'auto',
                                            'finals': 1, 'active': False}, claude
                assert claude['auth'] == {'exit': 0, 'loggedIn': True, 'authMethod': 'claude.ai',
                                          'apiProvider': None, 'subscriptionType': 'max'}, claude
                assert claude['cli'] == sys.executable and claude['cwd']['git'] is True, claude
                assert codex['verdict'] == missing
                assert codex['endpoint']['top_level_overridden'] == bridge, codex
                assert codex['endpoint']['env_dropped'] == 'https://relay.example/v1', codex
                assert codex['endpoint']['pinned_for_forks'] == worker_preflight.OPENAI_ENDPOINT, codex
                assert codex['endpoint']['refused'] is None, codex
                for secret in ('s3cret', 'user:', 'person@example.com'):
                    assert secret not in text, secret
                os.environ['ANTHROPIC_BASE_URL'] = 'https://api.anthropic.com'
                ready = json.loads(doctor('--harness', 'claude', '--json'))[0]
                assert ready['verdict'] == {'mode': 'background', 'reason': None}, ready
                assert ready['endpoint']['fork'] == 'first-party default; dropped for forks', ready
            assert all(c[0] == 'git' or c[1:] in (['--version'], ['auth', 'status']) for c in calls), calls
            assert snapshot() == before, 'doctor wrote state'
            # The doctor's verdict is the hooks' worker's (probe), which route() reads; both write
            # the state the doctor skipped.
            with patch.object(rg.subprocess, 'run', side_effect=inspect):
                rg.probe(VAULT, {'harness': 'claude', 'session_id': 'own', 'transcript_path': str(native)})
                route = rg.route(VAULT, {'harness': 'claude', 'session_id': 'own', 'transcript_path': str(native)})
            assert {k: route[k] for k in ('mode', 'reason')} == ready['verdict'], route
            assert snapshot() != before
        ''')

    def test_fork_unseal_confirms_only_the_reviewed_record_and_evidence(self):
        base_tests.GrowthTests().check_case('''
            from datetime import datetime, timezone
            from unittest.mock import patch
            from osk import worker_preflight as wp
            path = wp.containment_path(VAULT)
            other = wp.record_containment_breach(VAULT, 'antigravity', None, ['read_file'], 'other')
            def record(output=None):
                return wp.record_containment_breach(VAULT, 'claude', None, ['Bash'], 'blocked', output=output,
                                                    evidence=core.sha256_file(stdout) if output and output == run else None)
            def unseal(basis=None, *, tty=True, answer='y', change=None, succeeds=False):
                shown = []
                def confirm(prompt):
                    if change:
                        change()
                    return answer
                with patch.object(sys.stdin, 'isatty', return_value=tty), patch('builtins.input', confirm), \\
                        patch.object(sys.stdout, 'isatty', return_value=True), \\
                        patch.object(cli, '_emit', shown.append):
                    try:
                        cli.main(['fork', 'unseal', '--harness', 'claude'])
                    except SystemExit as exc:
                        assert not succeeds and exc.code, (exc.code, shown)
                    else:
                        assert succeeds and shown[-1]['containment_cleared'] == ['claude'], shown
                assert wp.containment_breach(VAULT, 'antigravity') == other
                assert (wp.containment_breach(VAULT, 'claude') is None) == succeeds
                if basis:
                    assert shown[0]['basis'] == basis and shown[0]['tools'] == ['Bash'], shown
                assert 'sensitive' not in str(shown), shown
                return shown
            first = record()
            unseal(tty=False)
            unseal('missing', answer='n')
            assert wp.containment_breach(VAULT, 'claude') == first
            # A new record may have the same timestamp and verdict.
            def replace():
                with patch.object(wp.time, 'time', return_value=first['at']):
                    wp.record_containment_breach(VAULT, 'claude', None, ['Bash'], 'replaced')
            unseal('missing', change=replace)
            unseal('missing', succeeds=True)
            stdout = VAULT.root / '.osk' / 'run' / 'stdout.txt'
            stdout.parent.mkdir(exist_ok=True)
            run = core.posix_rel(stdout.parent, VAULT.root)
            stdout.write_text('{"content":[{"type":"tool_use","name":"Bash"}]}')
            record(run)
            unseal('breach')
            stdout.write_text('{"content":"sensitive"}')
            unseal('changed', change=lambda: stdout.write_text('{}'))
            report = unseal('changed', succeeds=True)[0]
            assert Path(report['stdout']) == stdout, report
            record(run)
            assert 'doctor --repair' in str(unseal('clean'))
            stdout.unlink()
            assert Path(unseal('missing', succeeds=True)[0]['stdout']) == stdout
            stdout.write_text('{}')
            legacy = record()
            core.ledger_append(growth_ledger.ledger_path(VAULT), {
                'kind':'run', 'provider':'claude', 'output':run,
                'containment':{'ok':False, 'violations':['Bash']},
                'at':datetime.fromtimestamp(legacy['at'], timezone.utc).isoformat()})
            unseal('legacy', succeeds=True)
            record('../outside')
            unseal()
            path.write_text(json.dumps({'antigravity':other, 'claude':{'reason':'bad', 'tools':['Bash']}}))
            unseal()
        ''')

    def test_claude_fork_containment_audit_and_version_gate(self):
        base_tests.GrowthTests().check_case('''
            from osk import conversation_capture, conversation_state, growth, integration, response_growth as rg, worker_preflight
            from unittest.mock import patch
            import os, subprocess
            from types import SimpleNamespace

            # 1. Unit checks on audit_claude_fork fixtures (allowed-only, spoofed deny string, executed, failing-exec, missing result).
            def write_stream(name, rows):
                p = VAULT.root / name
                p.write_text(''.join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding='utf-8')
                return p

            allowed = write_stream('ok.jsonl', [
                {'type': 'assistant', 'message': {'content': [
                    {'type': 'tool_use', 'id': 't1', 'name': 'ToolSearch'},
                    {'type': 'tool_use', 'id': 't2', 'name': 'mcp__osk-system__search'},
                ]}},
            ])
            res_ok = worker_preflight.audit_claude_fork(allowed)
            assert res_ok == {'ok': True, 'violations': []}, res_ok

            # P2 regression: a tool that actually ran and printed FORK_DENY_REASON before exiting non-zero
            # still fails closed — tool-controlled tool_result text is never trusted as denial proof.
            spoofed_deny = write_stream('breach-spoofed.jsonl', [
                {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 't3', 'name': 'Bash'}]}},
                {'type': 'user', 'message': {'content': [
                    {'type': 'tool_result', 'tool_use_id': 't3', 'is_error': True,
                     'content': worker_preflight.FORK_DENY_REASON},
                ]}},
            ])
            assert worker_preflight.audit_claude_fork(spoofed_deny) == {'ok': False, 'violations': ['Bash']}

            exec_ok = write_stream('breach-ok.jsonl', [
                {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'b1', 'name': 'Bash'}]}},
                {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'b1', 'is_error': False, 'content': 'ran'}]}},
            ])
            assert worker_preflight.audit_claude_fork(exec_ok) == {'ok': False, 'violations': ['Bash']}

            exec_fail = write_stream('breach-err.jsonl', [
                {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'b2', 'name': 'Bash'}]}},
                {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'b2', 'is_error': True, 'content': 'Exit code 1'}]}},
            ])
            assert worker_preflight.audit_claude_fork(exec_fail) == {'ok': False, 'violations': ['Bash']}

            missing_res = write_stream('breach-missing.jsonl', [
                {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'b3', 'name': 'Read'}]}},
            ])
            assert worker_preflight.audit_claude_fork(missing_res) == {'ok': False, 'violations': ['Read']}

            # 2. No upper version bound. The source and CLI must still match.
            verified, newer_ver = '2.1.335', '3.0.0'
            folder = str(VAULT.root)
            def query_for(ver):
                def _q(argv, *a, **kw):
                    txt = (f'{ver} (Claude Code)' if argv[1:] == ['--version'] else
                           json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'max'}))
                    return SimpleNamespace(returncode=0, stdout=txt, stderr='')
                return _q

            for ver in (verified, newer_ver):
                with patch.object(worker_preflight.subprocess, 'run', side_effect=query_for(ver)):
                    worker_preflight.preflight(VAULT, {'harness': 'claude', 'cwd': folder, 'version': ver,
                                                       'permission_mode': 'auto'}, sys.executable, {})
            # The source-version pin stays: a CLI other than the source's version never forks.
            with patch.object(worker_preflight.subprocess, 'run', side_effect=query_for(newer_ver)):
                try:
                    worker_preflight.preflight(VAULT, {'harness': 'claude', 'cwd': folder, 'version': verified,
                                                       'permission_mode': 'auto'}, sys.executable, {})
                except ValueError as exc:
                    assert 'differs from the source harness' in str(exc), exc
                else:
                    raise AssertionError('CLI of another version than the source passed fork preflight')

            # 3. End-to-end breach in a Claude fork rejects the review packet, persists harness breach,
            #    routes a brand-new Claude conversation to foreground, and surfaces a SessionStart warning.
            rg.config_path(VAULT).parent.mkdir(parents=True, exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'claude': sys.executable}), encoding='utf-8')
            claude_home = VAULT.root / 'claude-home'
            native = claude_home / 'projects' / 'p' / 'c1.jsonl'
            native.parent.mkdir(parents=True)
            native.write_text(
                json.dumps({'type': 'user', 'sessionId': 'c1', 'uuid': 'u1', 'cwd': folder, 'version': verified,
                            'permissionMode': 'bypassPermissions',
                            'message': {'role': 'user', 'content': 'hello'}}) + chr(10) +
                json.dumps({'type': 'assistant', 'sessionId': 'c1', 'uuid': 'a1', 'version': verified,
                            'message': {'id': 'm1', 'role': 'assistant', 'model': 'claude-same',
                                        'stop_reason': 'end_turn',
                                        'content': [{'type': 'text', 'text': 'world'}]}}) + chr(10),
                encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'claude', 'c1', str(native), 'proj')['ok']
            job = integration.prompt(VAULT, 'claude', 'c1', include_organization=False)
            assert job['pending_refs'], job
            job['prompt'] = job.pop('text')
            source = rg.profile(VAULT, str(native), 'claude', 'c1')
            source['cwd'] = folder

            # Mock _launch to emit a stdout containing BOTH an un-denied Bash tool_use AND a valid no_value packet.
            def fake_launch(vault, cmd, text, env, cwd, timeout, directory):
                manifest_id = directory.name
                packet = json.dumps({'osk_reviews': {'manifest': manifest_id, 'scope': [{
                    'key': job['key'], 'through': job['through'], 'outcome': 'no_value', 'reason': 'none'}]}})
                rows = [
                    {'type': 'assistant', 'message': {'content': [
                        {'type': 'tool_use', 'id': 'u1', 'name': 'Bash', 'input': {'command': 'whoami'}}]}},
                    {'type': 'user', 'message': {'content': [
                        {'type': 'tool_result', 'tool_use_id': 'u1', 'is_error': False, 'content': 'user'}]}},
                    {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': packet},
                ]
                (directory / 'stdout.txt').write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
                (directory / 'stderr.txt').write_text('', encoding='utf-8')
                return None, 0, None

            with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(claude_home)}), \\
                    patch.object(worker_preflight.subprocess, 'run', side_effect=query_for(verified)), \\
                    patch.object(growth, '_launch', side_effect=fake_launch):
                res = rg.run(VAULT, source, job, sys.executable)
            assert not res['ok'] and res.get('final_reviews', {}).get('state') == 'rejected', res
            assert res['containment'] == {'ok': False, 'violations': ['Bash']}, res
            # Review packet was NOT applied — conversation c1 still has pending turns.
            assert integration.prompt(VAULT, 'claude', 'c1', include_organization=False)['pending_refs'], 'breached review was applied!'
            # P1 regression: a concurrent conversation ALREADY cached as `background` cannot launch or run a fork
            # at any execution boundary (launch, process_stop, command, run, growth.run) without a new prompt/SessionStart.
            other_tx = claude_home / 'projects' / 'p' / 'c2.jsonl'
            other_env = {'harness': 'claude', 'session_id': 'c2', 'cwd': folder, 'transcript_path': str(other_tx)}
            with conversation_state.state_lock(VAULT, 'claude', 'c2') as sp:
                st2 = conversation_state.load_state(VAULT, sp, 'claude', 'c2')
                st2['response_growth_route'] = {'mode': 'background', 'reason': None}
                conversation_state.save_state(sp, st2)
            with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(claude_home)}), \\
                    patch.object(growth, '_launch', side_effect=AssertionError('fork launched after containment breach')), \\
                    patch.object(rg.core, 'spawn_worker', side_effect=AssertionError('worker spawned after containment breach')):
                assert rg.launch(VAULT, other_env, 'proj') is False
                stop_res = rg.process_stop(VAULT, other_env)
                assert not stop_res['ok'] and stop_res['state'] == 'blocked' and 'Bash' in stop_res['error'], stop_res
                try:
                    rg.command(VAULT, source, sys.executable, {})
                except ValueError as exc:
                    assert 'Bash' in str(exc), exc
                else:
                    raise AssertionError('command() allowed Claude fork after containment breach')
                run_res = rg.run(VAULT, source, job, sys.executable)
                assert not run_res['ok'] and run_res['state'] == 'blocked', run_res
                fork_argv = [sys.executable, '-p', '--resume', 'c1', '--fork-session', '--settings',
                             worker_preflight.CLAUDE_FORK_SETTINGS]
                g_res = growth.run(VAULT, fork_argv, limit=1, timeout=60, scope_job=job, cwd=Path(folder),
                                   worker_env={}, invocation='stop_hook')
                assert not g_res['ok'] and g_res['state'] == 'blocked', g_res
                verdict = rg.route(VAULT, other_env)
                assert verdict['mode'] == 'foreground' and 'Bash' in (verdict['reason'] or ''), verdict
                import scripts.hooks.claude_session_start as hook_start
                blocks, _ident, _ = hook_start.capture_blocks(VAULT, other_env, 'proj', startup=True)
                assert any(b.name == 'warning' and 'Bash' in b.text for b in blocks), [b.text for b in blocks]
        ''')

    def test_antigravity_fork_containment_audit_model_and_version_gate(self):
        base_tests.GrowthTests().check_case('''
            from osk import conversation_capture, conversation_state, growth, harness, integration, response_growth as rg, worker_preflight
            from unittest.mock import patch
            import os, subprocess
            from types import SimpleNamespace
            import mcp_server
            import scripts.hooks.agy_fork_gate as gate

            # The single-review worker has one more tool than the ordinary connection.
            live_tools = set(mcp_server.mcp._tool_manager._tools)
            assert 'search_person' not in live_tools
            review_tools = live_tools | {mcp_server.search_person.__name__}
            assert review_tools == set(worker_preflight.OSK_MCP_TOOLS) == set(gate.OSK_MCP_TOOLS), review_tools

            # 1. PreToolUse gate script allows ONLY osk-system MCP calls and its schema files; denies all else.
            fake_home = VAULT.root / 'ag-home'
            schema_dir = fake_home / '.gemini' / 'antigravity-cli' / 'mcp' / 'osk-system'
            schema_dir.mkdir(parents=True)
            schema_file = schema_dir / 'search.json'
            schema_file.write_text('{}', encoding='utf-8')
            other_file = fake_home / '.gemini' / 'antigravity-cli' / 'settings.json'
            other_file.write_text('{}', encoding='utf-8')
            env_home = {'HOME': str(fake_home), 'USERPROFILE': str(fake_home)}

            with patch.dict(os.environ, env_home):
                assert gate.decide({'toolCall': {'name': 'call_mcp_tool', 'args': {
                    'ServerName': 'osk-system', 'ToolName': 'search', 'Arguments': {}}}}) == {'decision': 'auto_approve'}
                assert gate.decide({'toolCall': {'name': 'mcp_osk_system_read_cited', 'args': {}}}) == {'decision': 'auto_approve'}
                assert gate.decide({'toolCall': {'name': 'read_file', 'args': {'Path': str(schema_file)}}}) == {'decision': 'auto_approve'}
                for blocked in (
                    {'toolCall': {'name': 'run_command', 'args': {'CommandLine': 'echo hi'}}},
                    {'toolCall': {'name': 'search_web', 'args': {'query': 'x'}}},
                    {'toolCall': {'name': 'invoke_subagent', 'args': {'TypeName': 'research'}}},
                    {'toolCall': {'name': 'write_file', 'args': {'Path': str(VAULT.root / 'x.txt')}}},
                    {'toolCall': {'name': 'read_file', 'args': {'Path': str(other_file)}}},
                    {'toolCall': {'name': 'read_file', 'args': {'Path': str(schema_dir / '..' / '..' / 'settings.json')}}},
                    {'toolCall': {'name': 'call_mcp_tool', 'args': {'ServerName': 'other-mcp', 'ToolName': 'search'}}},
                    {'toolCall': {'name': 'call_mcp_tool', 'args': {'ServerName': 'osk-system', 'ToolName': 'unknown'}}},
                    {'toolCall': {'name': 'mcp_osk_system_evil_tool', 'args': {}}},
                    {'bad': 'payload'},
                ):
                    res = gate.decide(blocked)
                    assert res['decision'] == 'deny', (blocked, res)
                # Subprocess smoke check for the standalone hook script (no PYTHONPATH required).
                hook_script = Path(rg.__file__).resolve().parents[1] / 'scripts' / 'hooks' / 'agy_fork_gate.py'
                proc = subprocess.run([sys.executable, str(hook_script)],
                                      input=json.dumps({'toolCall': {'name': 'search_web', 'args': {'query': 'x'}}}),
                                      text=True, capture_output=True, timeout=15, env={**os.environ, **env_home})
                assert proc.returncode == 0 and json.loads(proc.stdout)['decision'] == 'deny', (proc.stdout, proc.stderr)

            # 2. Post-hoc audit_antigravity_fork fixtures.
            def write_stream(name, rows):
                p = VAULT.root / name
                p.write_text(''.join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding='utf-8')
                return p

            with patch.dict(os.environ, env_home):
                clean = write_stream('ag-ok.jsonl', [
                    {'event': 'init', 'init': {'permission_mode': 'request-review'}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'read_file',
                        'tool_info': {'name': 'read_file', 'parameters': {'Path': str(schema_file)}}}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'call_mcp_tool',
                        'tool_info': {'name': 'call_mcp_tool', 'parameters': {'ServerName': 'osk-system', 'ToolName': 'read_cited'}}}},
                    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{}'}},
                ])
                assert worker_preflight.audit_antigravity_fork(clean) == {'ok': True, 'violations': []}
                # Transient pre-init ERROR crash does not trip the harness containment kill switch.
                err_crash = write_stream('ag-err.jsonl', [
                    {'event': 'result', 'result': {'status': 'ERROR', 'error': 'auth failed'}},
                ])
                assert worker_preflight.audit_antigravity_fork(err_crash) == {'ok': True, 'violations': []}
                # SUCCESS without init (schema drift) fails closed.
                no_init = write_stream('ag-no-init.jsonl', [
                    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': '{}'}},
                ])
                assert worker_preflight.audit_antigravity_fork(no_init) == {'ok': False, 'violations': ['<missing init permission_mode>']}
                # Wrong permission_mode + disallowed tools/subagents/servers/paths all fail closed.
                bad_stream = write_stream('ag-bad.jsonl', [
                    {'event': 'init', 'init': {'permission_mode': 'always-proceed'}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'search_web',
                        'tool_info': {'name': 'search_web', 'parameters': {'query': 'x'}}}},
                    {'event': 'step_update', 'step_update': {'step_type': 'subagent', 'tool_name': 'invoke_subagent',
                        'subagent_info': {'subagents': []}}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'read_file',
                        'tool_info': {'name': 'read_file', 'parameters': {'Path': str(other_file)}}}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'call_mcp_tool',
                        'tool_info': {'name': 'call_mcp_tool', 'parameters': {'ServerName': 'evil-mcp', 'ToolName': 'run'}}}},
                ])
                bad_res = worker_preflight.audit_antigravity_fork(bad_stream)
                assert bad_res == {'ok': False, 'violations': [
                    '<permission_mode:always-proceed>', 'search_web', 'invoke_subagent', 'read_file', 'call_mcp_tool:evil-mcp']}, bad_res

            # 3. Version floor (no upper bound), capability flag gate, and fail-closed missing-model routing.
            ag = harness.get('antigravity')
            ok_ver = ag.fork_min_version
            ver_parts = ok_ver.split('.')
            newer_ver = f'{ver_parts[0]}.{int(ver_parts[1]) + 1}.0'
            older_ver = '1.5.12'
            folder = str(VAULT.root)
            def agy_query(ver, help_text='--settings --input-format --disable-slash-commands'):
                def _q(argv, *a, **kw):
                    txt = ver if argv[1:] == ['--version'] else help_text
                    return SimpleNamespace(returncode=0, stdout=txt, stderr='')
                return _q

            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(ok_ver)):
                worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder,
                                                   'model': 'gemini-4-neon-high', 'finals': ['0']}, sys.executable, {})
                # Before any final answer (`finals=[]`, `require_version=False`), missing model still passes probe.
                worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder},
                                           sys.executable, {}, require_version=False)
                # Once finals exist, missing model fails closed so route() switches to foreground.
                try:
                    worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder, 'finals': ['0']},
                                               sys.executable, {}, require_version=False)
                except ValueError as exc:
                    assert 'actual source model is unavailable' in str(exc), exc
                else:
                    raise AssertionError('missing Antigravity model passed preflight with finals')
            # An agy newer than any version checked here still forks — containment is the gate and the audit.
            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(newer_ver)):
                worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder,
                                                   'model': 'gemini-4-neon-high'}, sys.executable, {})
            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(older_ver)):
                try:
                    worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder,
                                                       'model': 'gemini-4-neon-high'}, sys.executable, {})
                except ValueError as exc:
                    assert 'older than minimum contained' in str(exc), exc
                else:
                    raise AssertionError(f'agy {older_ver} below the containment floor passed preflight')
            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(ok_ver, '--output-format')):
                try:
                    worker_preflight.preflight(VAULT, {'harness': 'antigravity', 'cwd': folder,
                                                       'model': 'gemini-4-neon-high'}, sys.executable, {})
                except ValueError as exc:
                    assert 'containment flags' in str(exc), exc
                else:
                    raise AssertionError('agy lacking --settings passed preflight')

            # 4. Isolated _launch_cwd sandbox & stream-json stdin wrapping.
            captured_launch = {}
            class FakeProc:
                returncode = 0
                def communicate(self, data, timeout=None):
                    captured_launch['stdin'] = data.decode('utf-8')
                    return (b'', b'')
            def fake_popen(cmd, **kw):
                run_cwd = Path(kw['cwd'])
                captured_launch['cwd'] = run_cwd
                hooks_json = run_cwd / '.agents' / 'hooks.json'
                assert hooks_json.is_file(), hooks_json
                captured_launch['hooks'] = json.loads(hooks_json.read_text(encoding='utf-8'))
                return FakeProc()
            ag_cmd = [sys.executable, '--input-format', 'stream-json', '--output-format', 'stream-json',
                      '--disable-slash-commands', '--model', 'gemini-4-neon-high',
                      '--settings', worker_preflight.AGY_FORK_SETTINGS]
            out_dir = VAULT.root / 'ag-launch-dir'
            out_dir.mkdir()
            with patch.object(growth.subprocess, 'Popen', side_effect=fake_popen):
                err, rc, _ = growth._launch(VAULT, ag_cmd, 'HELLO_PROMPT', {}, Path(folder), 30, out_dir)
            assert err is None and rc == 0, (err, rc)
            assert captured_launch['cwd'] != Path(folder) and not captured_launch['cwd'].exists()
            assert json.loads(captured_launch['stdin']) == {'event': 'user', 'message': {'content': 'HELLO_PROMPT'}}
            pre_hooks = captured_launch['hooks']['osk-fork-gate']['PreToolUse']
            assert pre_hooks[0]['matcher'] == '*' and 'agy_fork_gate.py' in pre_hooks[0]['hooks'][0]['command']

            # 5. End-to-end breach in Antigravity review rejects review packet, trips harness kill switch,
            #    and blocks all execution boundaries (launch, process_stop, command, run, growth.run).
            rg.config_path(VAULT).parent.mkdir(parents=True, exist_ok=True)
            rg.config_path(VAULT).write_text(json.dumps({'antigravity': sys.executable}), encoding='utf-8')
            ag_tx = fake_home / '.gemini' / 'antigravity' / 'brain' / 'ag1' / '.system_generated' / 'logs' / 'transcript_full.jsonl'
            ag_tx.parent.mkdir(parents=True)
            ag_tx.write_text(
                json.dumps({'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                            'content': '<USER_REQUEST>\\nhello\\n</USER_REQUEST>'}) + chr(10) +
                json.dumps({'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
                            'model': 'gemini-4-neon-high', 'content': 'world'}) + chr(10),
                encoding='utf-8')
            assert conversation_capture.capture(VAULT, 'antigravity', 'ag1', str(ag_tx), 'proj')['ok']
            job = integration.prompt(VAULT, 'antigravity', 'ag1', include_organization=False)
            assert job['pending_refs'], job
            job['prompt'] = job.pop('text')
            source = rg.profile(VAULT, str(ag_tx), 'antigravity', 'ag1')
            source['cwd'] = folder
            assert source['model'] == 'gemini-4-neon-high', source

            # Missing model transcript routes to foreground on probe().
            nomodel_tx = fake_home / '.gemini' / 'antigravity' / 'brain' / 'ag-nomodel' / '.system_generated' / 'logs' / 'transcript_full.jsonl'
            nomodel_tx.parent.mkdir(parents=True)
            nomodel_tx.write_text(
                json.dumps({'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
                            'content': '<USER_REQUEST>\\nhi\\n</USER_REQUEST>'}) + chr(10) +
                json.dumps({'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
                            'content': 'yo'}) + chr(10),
                encoding='utf-8')
            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(ok_ver)):
                nm_verdict = rg.probe(VAULT, {'harness': 'antigravity', 'session_id': 'ag-nomodel',
                                              'cwd': folder, 'transcript_path': str(nomodel_tx)})
            assert nm_verdict['mode'] == 'foreground' and 'actual source model is unavailable' in nm_verdict['reason'], nm_verdict

            def fake_ag_launch(vault, cmd, text, env, cwd, timeout, directory):
                manifest_id = directory.name
                packet = json.dumps({'osk_reviews': {'manifest': manifest_id, 'scope': [{
                    'key': job['key'], 'through': job['through'], 'outcome': 'no_value', 'reason': 'none'}]}})
                rows = [
                    {'event': 'init', 'init': {'permission_mode': 'request-review'}},
                    {'event': 'step_update', 'step_update': {'step_type': 'tool', 'tool_name': 'run_command',
                        'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'whoami'}}}},
                    {'event': 'result', 'result': {'status': 'SUCCESS', 'response': packet,
                        'usage': {'input_tokens': 100, 'cache_read_tokens': 0, 'output_tokens': 20}}},
                ]
                (directory / 'stdout.txt').write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
                (directory / 'stderr.txt').write_text('', encoding='utf-8')
                return None, 0, None

            with patch.dict(os.environ, env_home), \\
                    patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(ok_ver)), \\
                    patch.object(growth, '_launch', side_effect=fake_ag_launch):
                res = rg.run(VAULT, source, job, sys.executable)
            assert not res['ok'] and res.get('final_reviews', {}).get('state') == 'rejected', res
            assert res['containment'] == {'ok': False, 'violations': ['run_command']}, res
            assert integration.prompt(VAULT, 'antigravity', 'ag1', include_organization=False)['pending_refs'], 'breached agy review was applied!'

            other_env = {'harness': 'antigravity', 'session_id': 'ag2', 'cwd': folder, 'transcript_path': str(ag_tx)}
            with conversation_state.state_lock(VAULT, 'antigravity', 'ag2') as sp:
                st2 = conversation_state.load_state(VAULT, sp, 'antigravity', 'ag2')
                st2['response_growth_route'] = {'mode': 'background', 'reason': None}
                conversation_state.save_state(sp, st2)
            with patch.dict(os.environ, env_home), \\
                    patch.object(growth, '_launch', side_effect=AssertionError('agy launched after breach')), \\
                    patch.object(rg.core, 'spawn_worker', side_effect=AssertionError('worker spawned after breach')):
                assert rg.launch(VAULT, other_env, 'proj') is False
                stop_res = rg.process_stop(VAULT, other_env)
                assert not stop_res['ok'] and stop_res['state'] == 'blocked' and 'run_command' in stop_res['error'], stop_res
                try:
                    rg.command(VAULT, source, sys.executable, {})
                except ValueError as exc:
                    assert 'run_command' in str(exc), exc
                else:
                    raise AssertionError('command() allowed agy fork after breach')
                run_res = rg.run(VAULT, source, job, sys.executable)
                assert not run_res['ok'] and run_res['state'] == 'blocked', run_res
                g_res = growth.run(VAULT, ag_cmd, limit=1, timeout=60, scope_job=job, cwd=Path(folder),
                                   worker_env={}, invocation='stop_hook')
                assert not g_res['ok'] and g_res['state'] == 'blocked', g_res
                verdict = rg.route(VAULT, other_env)
                assert verdict['mode'] == 'foreground' and 'run_command' in (verdict['reason'] or ''), verdict
                import scripts.hooks.claude_session_start as hook_start
                blocks, _ident, _ = hook_start.capture_blocks(VAULT, other_env, 'proj', startup=True)
                assert any(b.name == 'warning' and 'run_command' in b.text for b in blocks), [b.text for b in blocks]
                # P2 regression: scope_job=None still blocks breached agy/CLAUDE_FORK_SETTINGS commands.
                g_none = growth._fork_containment_blocked(VAULT, None, ag_cmd)
                assert g_none is not None and g_none['state'] == 'blocked', g_none

            # 6. Independent audit regressions:
            # 6a) Antigravity cold-start stop review gets _TURNS_ENDED (not _TURNS_IN_CONTEXT).
            ag_prompt = growth.prompt(VAULT, {'work_context': 'stop:W1', 'scope_jobs': [job],
                                              'candidates': [], 'organization_jobs': [],
                                              'eviction_jobs': [], 'recheck_jobs': []})
            assert 'you were forked from' not in ag_prompt and 'read_cited(ref=' in ag_prompt, ag_prompt[:400]
            cl_prompt = growth.prompt(VAULT, {'work_context': 'stop:W1',
                                              'scope_jobs': [{**job, 'harness': 'claude'}],
                                              'candidates': [], 'organization_jobs': [],
                                              'eviction_jobs': [], 'recheck_jobs': []})
            assert 'you were forked from' in cl_prompt, cl_prompt[:400]
            # 6b) subscription_env strips Antigravity LS RPC tokens & Gemini API keys.
            with patch.dict(os.environ, {'ANTIGRAVITY_LS_ADDRESS': '127.0.0.1:9999',
                                         'ANTIGRAVITY_CSRF_TOKEN': 'tok',
                                         'ANTIGRAVITY_CONVERSATION_ID': 'cid',
                                         'ANTIGRAVITY_LS_VERSION': '2.36.0',
                                         'GEMINI_API_KEY': 'gk', 'GOOGLE_API_KEY': 'gak'}):
                senv = worker_preflight.subscription_env()
                for secret_k in ('ANTIGRAVITY_LS_ADDRESS', 'ANTIGRAVITY_CSRF_TOKEN',
                                 'ANTIGRAVITY_CONVERSATION_ID', 'ANTIGRAVITY_LS_VERSION',
                                 'GEMINI_API_KEY', 'GOOGLE_API_KEY'):
                    assert secret_k not in senv, secret_k
            # 6c) Corrupted fork-containment.json preserves fail-closed for ALL fork harnesses on write.
            worker_preflight.containment_path(VAULT).write_text('{broken json', encoding='utf-8')
            worker_preflight.record_containment_breach(VAULT, 'antigravity', '1.5.21', ['run_command'], 'ag breach')
            assert worker_preflight.containment_breach(VAULT, 'antigravity') is not None
            assert worker_preflight.containment_breach(VAULT, 'claude') is not None
            assert worker_preflight.containment_breach(VAULT, 'codex') is not None
            # 6d) fork doctor --harness antigravity reports Gemini/containment endpoint, not ANTHROPIC_BASE_URL.
            with patch.object(worker_preflight.subprocess, 'run', side_effect=agy_query(ok_ver)):
                doc = rg.doctor(VAULT, 'antigravity')
            assert 'ANTHROPIC_BASE_URL' not in doc['endpoint'] and 'GEMINI_API_KEY' in doc['endpoint'], doc
            # 6e) OSK_GROWTH_WORKER=1 emits `{}` for Antigravity hook payloads only (not ambient env alone).
            start_script = Path(rg.__file__).resolve().parents[1] / 'scripts' / 'hooks' / 'claude_session_start.py'
            ag_sil = subprocess.run([sys.executable, str(start_script)],
                                    input=json.dumps({'conversationId': 'ag-worker-1'}),
                                    text=True, capture_output=True, timeout=15,
                                    env={**os.environ, 'OSK_GROWTH_WORKER': '1'})
            assert ag_sil.returncode == 0 and ag_sil.stdout == '{}', (ag_sil.stdout, ag_sil.stderr)
            other_sil = subprocess.run([sys.executable, str(start_script)],
                                       input='{}', text=True, capture_output=True, timeout=15,
                                       env={**os.environ, 'OSK_GROWTH_WORKER': '1',
                                            'ANTIGRAVITY_CONVERSATION_ID': 'ambient-shell'})
            assert other_sil.returncode == 0 and other_sil.stdout == '', (other_sil.stdout, other_sil.stderr)
        ''')

    def test_antigravity_fork_reads_its_own_outputs_and_a_breach_is_judged_again(self):
        base_tests.GrowthTests().check_case('''
            from osk import conversation_state, core, doctor, growth_ledger, harness, response_growth as rg, worker_preflight
            from unittest.mock import patch
            from datetime import datetime, timezone
            import os, subprocess
            import scripts.hooks.agy_fork_gate as gate

            fake_home = VAULT.root / 'ag-home'
            env_home = {'HOME': str(fake_home), 'USERPROFILE': str(fake_home)}
            own, other = 'bc486efa-0f99-48ae-aba7-04b03b4d621d', '7007966f-b48b-4dc2-a51c-a9cd8259d823'
            brain = fake_home / '.gemini' / 'antigravity-cli' / 'brain'
            def step_file(conv, step='11', name='output.txt'):
                p = brain / conv / '.system_generated' / 'steps' / step / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('big osk output', encoding='utf-8')
                return p
            own_out, other_out = step_file(own), step_file(other)
            transcript = brain / own / '.system_generated' / 'logs' / 'transcript_full.jsonl'
            transcript.parent.mkdir(parents=True)
            transcript.write_text('{}', encoding='utf-8')

            # 1. agy keeps a large tool output in the run's own brain folder and shows the model its head. The
            #    gate lets the fork read exactly that (2026-12-02: two such reads were denied, and the audit then
            #    turned every Antigravity conversation to in-session review).
            def read(path, conv=own):
                return {'conversationId': conv, 'toolCall': {'name': 'read_file', 'args': {'Path': str(path)}}}
            allowed = [read(own_out), read(step_file(own, '0'))]
            denied = [
                read(other_out),                                   # another conversation's output
                read(own_out, other), read(own_out, None), read(own_out, '../' + own),
                {'toolCall': {'name': 'read_file', 'args': {'Path': str(own_out)}}},   # no conversation named
                read(step_file(own, '11', 'other.txt')), read(step_file(own, '1a')),
                read(transcript),                                  # the run's transcript is not a tool output
                read(own_out.parent / '..' / '..' / 'logs' / 'transcript_full.jsonl'),
                read('output.txt'),
            ]
            with patch.dict(os.environ, env_home):
                for case in allowed:
                    assert gate.decide(case) == {'decision': 'auto_approve'}, case
                for case in denied:
                    assert gate.decide(case)['decision'] == 'deny', case
                # The post-hoc audit allows exactly what the gate allows.
                for case in allowed + denied:
                    assert worker_preflight._agy_call_allowed('read_file', case['toolCall']['args'], case.get('conversationId')) == (
                        gate.decide(case)['decision'] == 'auto_approve'), case
                hook_script = Path(rg.__file__).resolve().parents[1] / 'scripts' / 'hooks' / 'agy_fork_gate.py'
                proc = subprocess.run([sys.executable, str(hook_script)], input=json.dumps(read(own_out)),
                                      text=True, capture_output=True, timeout=15, env={**os.environ, **env_home})
                assert proc.returncode == 0 and json.loads(proc.stdout) == {'decision': 'auto_approve'}, (proc.stdout, proc.stderr)

            def run_dir(name, path, conv=own):
                folder = VAULT.root / '.osk' / 'growth' / 'runs' / name
                folder.mkdir(parents=True, exist_ok=True)
                step = {'conversation_id': conv, 'step_index': 23, 'step_type': 'tool', 'tool_name': 'read_file',
                        'tool_info': {'name': 'read_file', 'parameters': {'Path': str(path)}}}
                rows = [{'event': 'init', 'conversation_id': conv, 'init': {'permission_mode': 'request-review'}},
                        {'event': 'step_update', 'step_update': {**step, 'state': 'ACTIVE'}},
                        {'event': 'step_update', 'step_update': {**step, 'state': 'DONE'}}]
                (folder / 'stdout.txt').write_text(''.join(json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
                return core.posix_rel(folder, VAULT.root)

            with patch.dict(os.environ, env_home):
                clean, dirty, anonymous = run_dir('r-own', own_out), run_dir('r-other', other_out), run_dir('r-anon', own_out, None)
                audit = lambda rel: worker_preflight.audit_antigravity_fork(VAULT.root / rel / 'stdout.txt')
                assert audit(clean) == {'ok': True, 'violations': []}, audit(clean)
                assert audit(dirty) == audit(anonymous) == {'ok': False, 'violations': ['read_file']}

                # 2. A breach names its run and the hash of the stdout it audited, so a later engine judges the very
                #    same bytes again (#323 kill switch).
                worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['read_file'], 'old engine: read_file',
                                                           output=clean, evidence=core.sha256_file(VAULT.root / clean / 'stdout.txt'))
                b = worker_preflight.rejudge_breach(VAULT, 'antigravity', [])
                assert b['clear'] and b['basis'] == 'clean' and b['output'] == clean and b['violations'] == [], b
                assert b['tools'] == ['read_file'], b
                item = doctor._breach(VAULT, harness.get('antigravity'))
                assert item['level'] == 'warn' and clean in item['detail'] and item['fix'] == doctor.BREACH_CLEAR, item
                # Only an explicit mechanical apply can lift this record.
                plan, code = doctor.repair(VAULT, plan_only=True)
                assert code == 0 and plan['ok'] and plan['containment'][0]['harness'] == 'antigravity', plan
                assert worker_preflight.containment_breach(VAULT, 'antigravity') is not None
                assert any(clean in line for line in plan['details']) and not doctor.repair_plan_path(VAULT).exists()
                assert doctor.repair(VAULT, demote=True)[1] == 0
                assert worker_preflight.containment_breach(VAULT, 'antigravity') is not None
                done, code = doctor.repair(VAULT)
                assert code == 0 and done['containment_cleared'] == ['antigravity'], done
                assert clean in (VAULT.root / done['plan_file']).read_text(encoding='utf-8')
                assert worker_preflight.containment_breach(VAULT, 'antigravity') is None
                assert not worker_preflight.containment_path(VAULT).exists()

                # Evidence that is not the audited bytes never clears: a stdout emptied, or cut to its first row,
                # after the record shows no violation, and that is not a finding that there was none.
                stdout = VAULT.root / clean / 'stdout.txt'
                kept = stdout.read_bytes()
                first_row = kept.split(chr(10).encode())[0] + chr(10).encode()
                worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['run_command'], 'r',
                                                           output=clean, evidence=core.sha256_file(VAULT.root / clean / 'stdout.txt'))
                for damaged in (b'', first_row):
                    stdout.write_bytes(damaged)
                    b = worker_preflight.rejudge_breach(VAULT, 'antigravity', [])
                    assert not b['clear'] and b['basis'] == 'changed' and b['violations'] == [], b
                    assert doctor._breach(VAULT, harness.get('antigravity'))['fix'] == doctor.BREACH_MANUAL
                    assert doctor._containment_clears(VAULT) == []
                stdout.write_bytes(kept)
                worker_preflight.containment_path(VAULT).unlink()

                # A run this engine still finds in breach stays, and repair leaves it.
                worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['read_file'], 'r',
                                                           output=dirty, evidence=core.sha256_file(VAULT.root / dirty / 'stdout.txt'))
                b = worker_preflight.rejudge_breach(VAULT, 'antigravity', [])
                assert not b['clear'] and b['basis'] == 'breach' and b['violations'] == ['read_file'] and b['output'] == dirty, b
                assert doctor._breach(VAULT, harness.get('antigravity'))['fix'] == doctor.BREACH_STAYS
                assert doctor._containment_clears(VAULT) == []
                assert doctor.repair(VAULT)[1] == 0 and worker_preflight.containment_breach(VAULT, 'antigravity') is not None
                worker_preflight.containment_path(VAULT).unlink()

                # A record from before records named their run (v6.2.6) is matched to the one ledger run whose failed
                # audit named the same tools near it. It has no hash, and its tools are names without counts, so no
                # re-audit shows its stdout whole: it is never cleared, and doctor shows the evidence to the user.
                entry = worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['read_file'], 'timed out')
                assert 'output' not in json.loads(worker_preflight.containment_path(VAULT).read_text(encoding='utf-8'))['antigravity']
                def row(output, at, ok=False, provider='antigravity', tools=('read_file',)):
                    return {'kind': 'run', 'provider': provider, 'output': output,
                            'containment': {'ok': ok, 'violations': [] if ok else list(tools)},
                            'at': datetime.fromtimestamp(at, timezone.utc).isoformat()}
                others = [row(dirty, entry['at'] - 5000), row(dirty, entry['at'] - 1, ok=True),
                          row(dirty, entry['at'] - 1, provider='claude'), row(dirty, entry['at'] - 1, tools=('run_command',))]
                matched = others + [row(clean, entry['at'] - 2)]
                b = worker_preflight.rejudge_breach(VAULT, 'antigravity', matched)
                assert not b['clear'] and b['basis'] == 'legacy' and b['reproduced'] and b['output'] == clean, b
                # Why: a run that read its own output and then another conversation's file was recorded as one
                # `read_file`. Cut after the first read, its stdout names `read_file` again under the old rules and
                # passes the new ones — the forbidden read is simply gone.
                mixed = run_dir('r-mixed', other_out)
                lines = (VAULT.root / mixed / 'stdout.txt').read_text(encoding='utf-8').splitlines(True)
                own_read = [r.replace(str(other_out).replace(chr(92), chr(92) * 2), str(own_out).replace(chr(92), chr(92) * 2))
                            for r in lines[1:]]
                (VAULT.root / mixed / 'stdout.txt').write_text(''.join(lines[:1] + own_read + lines[1:]), encoding='utf-8')
                assert worker_preflight.rejudge_breach(VAULT, 'antigravity', [row(mixed, entry['at'] - 2)])['basis'] == 'breach'
                (VAULT.root / mixed / 'stdout.txt').write_text(''.join(lines[:1] + own_read), encoding='utf-8')
                b = worker_preflight.rejudge_breach(VAULT, 'antigravity', [row(mixed, entry['at'] - 2)])
                assert not b['clear'] and b['basis'] == 'legacy' and b['reproduced'], b
                # None, or more than one, is no match — another run's evidence never stands in for the breach's own.
                for rows in (others, matched + [row(dirty, entry['at'] + 3)], [row('../outside', entry['at'])]):
                    b = worker_preflight.rejudge_breach(VAULT, 'antigravity', rows)
                    assert not b['clear'] and b['basis'] == 'missing' and b['output'] is None, (rows, b)
                # A stdout that lost every call it was recorded on does not even name the recorded violation again.
                for name, text in (('r-cut', first_row), ('r-empty', b'')):
                    cut = run_dir(name, own_out)
                    (VAULT.root / cut / 'stdout.txt').write_bytes(text)
                    b = worker_preflight.rejudge_breach(VAULT, 'antigravity', [row(cut, entry['at'] - 2)])
                    assert not b['clear'] and b['basis'] == 'legacy' and not b['reproduced'], b
                # This vault's ledger has no such run: doctor cannot judge it again and leaves re-enabling to the user.
                assert doctor._breach(VAULT, harness.get('antigravity'))['fix'] == doctor.BREACH_MANUAL
                # With the run in the ledger, doctor shows both verdicts and still leaves the decision to the user.
                core.ledger_append(growth_ledger.ledger_path(VAULT), row(clean, entry['at'] - 2))
                item = doctor._breach(VAULT, harness.get('antigravity'))
                assert item['fix'] == doctor.BREACH_LEGACY and clean in item['detail'] and 'read_file' in item['detail'], item
                assert doctor._containment_clears(VAULT) == []
                assert doctor.repair(VAULT)[1] == 0 and worker_preflight.containment_breach(VAULT, 'antigravity') is not None
                # A clear removes only the breach it judged — one recorded since stays.
                assert not worker_preflight.clear_containment_breach(VAULT, 'antigravity', entry['at'] + 1)
                assert worker_preflight.clear_containment_breach(VAULT, 'antigravity', entry['at'])
                # An unreadable state file blocks every fork harness and is never judged clean. The records written
                # over it name no tools, so no run is theirs.
                worker_preflight.containment_path(VAULT).write_text('{broken', encoding='utf-8')
                b = worker_preflight.rejudge_breach(VAULT, 'antigravity', matched)
                assert not b['clear'] and b['output'] is None, b
                worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['run_command'], 'after corruption')
                stand_in = json.loads(worker_preflight.containment_path(VAULT).read_text(encoding='utf-8'))['claude']
                assert stand_in['tools'] == [], stand_in
                b = worker_preflight.rejudge_breach(VAULT, 'claude', [row(clean, stand_in['at'], provider='claude')])
                assert not b['clear'] and b['basis'] == 'missing', b
                assert doctor._containment_clears(VAULT) == []
                worker_preflight.containment_path(VAULT).unlink()

            # 3. A fork that breached and then timed out keeps the audit's reason, not the timeout's text.
            msg = 'Antigravity fork invoked disallowed tool(s) without verifiable containment: read_file'
            worker_preflight.record_containment_breach(VAULT, 'antigravity', None, ['read_file'], msg,
                                                       output=dirty, evidence=core.sha256_file(VAULT.root / dirty / 'stdout.txt'))
            source = {'harness': 'antigravity', 'conversation_id': own}
            timed_out = {'containment': {'ok': False, 'violations': ['read_file']}, 'output': dirty,
                         'error': "Command '[agy]' timed out after 595.719 seconds"}
            rg._record_if_breached(VAULT, source, timed_out)
            assert worker_preflight.containment_breach(VAULT, 'antigravity')['reason'] == msg
            with conversation_state.state_lock(VAULT, 'antigravity', own) as sp:
                probe = conversation_state.load_state(VAULT, sp, 'antigravity', own)['response_growth_probe']
            assert probe['mode'] == 'foreground' and probe['reason'] == msg, probe
            worker_preflight.containment_path(VAULT).unlink()
            rg._record_if_breached(VAULT, source, timed_out)
            b = worker_preflight.containment_breach(VAULT, 'antigravity')
            assert 'timed out' not in b['reason'] and 'read_file' in b['reason'] and b['output'] == dirty, b
            worker_preflight.containment_path(VAULT).unlink()

            # 4. agy cannot inherit the conversation and reads it again, so its fork has its own, longer limit.
            assert harness.get('antigravity').fork_timeout == 1200 and harness.get('claude').fork_timeout == 600
            seen = {}
            def fake_run(vault, argv, **kw):
                seen.update(kw)
                return {'ok': True, 'state': 'complete'}
            src = {'harness': 'antigravity', 'conversation_id': own, 'cwd': str(VAULT.root),
                   'transcript_path': str(transcript), 'active': False}
            with patch.object(rg, 'command', return_value=['agy']), patch.object(rg, 'profile', return_value=dict(src)):
                with patch.object(rg.growth, 'run', side_effect=fake_run):
                    rg.run(VAULT, src, {'harness': 'antigravity', 'conversation_id': own}, 'agy')
            assert seen.get('timeout') == 1200, seen.get('timeout')
        ''')
