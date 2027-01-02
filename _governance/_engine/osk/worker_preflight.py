"""osk.worker_preflight — 작업자를 띄우기 전에 확인하는 것 (Mechanism §9-4).

구독 로그인만 쓰는 환경(`subscription_env`), fork가 쓸 수 있는 도구와 훅의 선언, Codex 설정의 층과 고정
여부, 그리고 모델을 부르기 전에 자격·설정·공급자를 확인하는 사전 점검(`preflight`). 확인하지 못하면 돌지
않는다. 무엇을 시킬지와 언제 띄울지는 위의 모듈이 정한다."""
from __future__ import annotations
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from . import containment, core, conversation_state, epoch, native_cli
from .containment import containment_breach, containment_path
from . import harness as adapters
from .harness import base
from .vault import Vault


NO_WINDOW = 0x08000000 if os.name == 'nt' else 0


OPENAI_ENDPOINT = 'https://chatgpt.com/backend-api/codex'  # ChatGPT-login Codex backend; forks pin it.


# Keys the fork pins with -c. A native profile's own value wins over -c, so an active profile may not set them.
CODEX_PINNED = ('forced_login_method', 'model_provider', 'openai_base_url', 'model_reasoning_effort',
                'approval_policy', 'approvals_reviewer', 'sandbox_mode')


# `claude --help` 2.1.280 choices; transcripts still write the accepted legacy name 'default'.
CLAUDE_PERMISSION_MODES = ('acceptEdits', 'auto', 'bypassPermissions', 'default', 'manual', 'dontAsk', 'plan')


# A fork reads the source's untrusted dialogue with its permissions (#85). Restricting its tool
# definitions or mode would turn the cached parent prefix (~450k tokens) into a cache write, so a
# PreToolUse hook denies every tool but this vault's MCP and the ToolSearch that loads it, in any
# mode. The matcher reads the same as an unanchored RegExp test or a full match; the deny is a JSON
# literal that Git Bash and the PowerShell fallback both echo verbatim.
FORK_TOOLS = rf'^(?!(mcp__{adapters.MCP_NAME}__.*|ToolSearch)$).*$'


FORK_DENY_REASON = (f'osk fork review: only mcp__{adapters.MCP_NAME}__* tools are available here. '
                    'Continue the review with them.')


FORK_DENY = json.dumps({'hookSpecificOutput': {
    'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
    'permissionDecisionReason': FORK_DENY_REASON}})


FORK_HOOK = {'type': 'command', 'command': f"echo '{FORK_DENY}'"}


CLAUDE_FORK_SETTINGS = json.dumps({**adapters.claude.WORKER_SETTINGS, 'hooks': {'PreToolUse': [
    {'matcher': FORK_TOOLS, 'hooks': [FORK_HOOK]}]}})


# Antigravity `agy` CLI has no `--tools` allowlist and its `--settings` permissions schema does not
# gate every built-in tool (`search_web`, `invoke_subagent`, etc.). Background reviews therefore
# combine three layers: (1) session-only `--settings` in `request-review` mode denying shell/write/
# URL tools and pinning subscription auth, (2) a per-run isolated sandbox `cwd` whose `.agents/
# hooks.json` runs `agy_fork_gate.py` on `PreToolUse` (`*`) to deny everything outside `osk-system`
# MCP, its schema files and the run's own tool outputs, and (3) post-hoc `stream-json` containment
# auditing (`audit_antigravity_fork`), which allows exactly what the gate allows.
OSK_MCP_TOOLS = frozenset({
    'search', 'search_person', 'read_node', 'read_cited', 'overview', 'run_validators',
    'create_node', 'update_node', 'rename_node', 'move_nodes', 'move_cluster',
    'delete_node', 'record_candidate', 'cite_round', 'scope_memory',
})


_AGY_EAGER_TOOLS = frozenset(
    {f"mcp_{adapters.MCP_NAME.replace('-', '_')}_{t}" for t in OSK_MCP_TOOLS}
    | {f'mcp__{adapters.MCP_NAME}__{t}' for t in OSK_MCP_TOOLS}
)


_AGY_SCHEMA_FILES = frozenset({f'{t}.json' for t in OSK_MCP_TOOLS} | {'instructions.md'})
_AGY_CONVERSATION_ID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_AGY_STEP = re.compile(r'[0-9]+')


AGY_FORK_SETTINGS = json.dumps({
    'agentMode': '',
    'toolPermission': 'request-review',
    'allowNonWorkspaceAccess': False,
    'disableSlashCommands': True,
    'modelProvider': '',
    'useG1Credits': False,
    'permissions': {
        'allow': [f'mcp({adapters.MCP_NAME}/*)'],
        'ask': [],
        'deny': ['command(*)', 'unsandboxed(*)', 'write_file(*)', 'read_url(*)', 'execute_url(*)'],
    },
}, sort_keys=True, separators=(',', ':'))


_MODEL_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')


def valid_source_model(model: object) -> bool:
    return isinstance(model, str) and bool(_MODEL_ID_RE.fullmatch(model))


def agy_gate_command() -> str:
    """Build and validate the Windows/POSIX PreToolUse hook command for isolated `agy` reviews."""
    script = Path(__file__).resolve().parents[1] / 'scripts' / 'hooks' / 'agy_fork_gate.py'
    if not script.is_file():
        raise ValueError('Antigravity fork PreToolUse gate script is missing; use in-session review')
    return adapters.get('antigravity').hook_command([sys.executable, str(script)])


# Codex takes the same deny as a -c (session-flag) hook. Its PreToolUse also sees every MCP server
# and app connector (`mcp__<server>__<tool>`, every character outside [A-Za-z0-9_] made `_`), and
# its tool_search never reaches the hook, so only this vault's MCP is spared. The matcher is a Rust
# regex, which has no lookahead: it spells out every name that leaves the vault's prefix. An invalid
# or untrusted hook is skipped silently, so the hook carries its own trust — the sha256 of Codex's
# normalized form (defaults filled, keys sorted, compact JSON) under the synthetic session-flags key
# (hooks/list, 0.154.0 and 0.163.0-alpha.10.2).
_OSK_TOOL = re.sub(r'[^A-Za-z0-9_]', '_', f'mcp__{adapters.MCP_NAME}__')


CODEX_FORK_TOOLS = '^(?s:' + '|'.join(f'{_OSK_TOOL[:i]}(?:[^{c}].*)?' for i, c in enumerate(_OSK_TOOL)) + ')$'


_CODEX_TRUST = 'sha256:' + hashlib.sha256(json.dumps(
    {'event_name': 'pre_tool_use', 'matcher': CODEX_FORK_TOOLS,
     'hooks': [{**FORK_HOOK, 'timeout': 600, 'async': False}]},
    sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


CODEX_FORK_HOOKS = {'PreToolUse': [{'matcher': CODEX_FORK_TOOLS, 'hooks': [FORK_HOOK]}], 'state': {
    ('C:\\' if os.name == 'nt' else '/') + f'<session-flags>{os.sep}config.toml:pre_tool_use:0:0':
        {'trusted_hash': _CODEX_TRUST}}}


def subscription_env() -> dict:
    env = dict(os.environ, OSK_GROWTH_WORKER='1')
    for key in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_BASE_URL', 'ANTHROPIC_API_KEY',
                'ANTHROPIC_AUTH_TOKEN', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'CLAUDECODE', 'CLAUDE_CODE_SIMPLE',
                # Desktop host auth channels; workers use only their own subscription login.
                'CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH', 'CLAUDE_CODE_MESSAGING_SOCKET',
                'CLAUDE_CODE_MESSAGING_TOKEN', 'CLAUDE_CODE_HOST_SESSION_ID',
                'ANTIGRAVITY_LS_ADDRESS', 'ANTIGRAVITY_CSRF_TOKEN',
                'ANTIGRAVITY_CONVERSATION_ID', 'ANTIGRAVITY_LS_VERSION'):
        env.pop(key, None)
    # Desktop sets the first-party default; any other endpoint is kept and refused.
    if env.get('ANTHROPIC_BASE_URL', '').rstrip('/') == 'https://api.anthropic.com':
        del env['ANTHROPIC_BASE_URL']
    return env


def _toml_value(value) -> str:
    """Encode only the native permission/config value types we can preserve."""
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return '{' + ', '.join(json.dumps(k) + '=' + _toml_value(v) for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ', '.join(_toml_value(v) for v in value) + ']'
    if isinstance(value, (str, bool)):
        return json.dumps(value, ensure_ascii=False)
    raise ValueError('source configuration contains an unsupported TOML value')


def codex_overrides(source: dict) -> list[str]:
    """Shared routing/launch gate: never silently discard a native restriction. The sandbox is
    read-only (#85), which bars writes and network but reads the whole disk: it covers the known
    policies below at any field value. An external sandbox or an unknown field (a read limit)
    refuses, since read-only does not reproduce it. The deny hook runs even where the user turned
    hooks off."""
    policy = source.get('sandbox_policy')
    if not isinstance(policy, dict):
        raise ValueError('source sandbox policy is unavailable')
    fields = {'workspace-write': {'writable_roots', 'network_access', 'exclude_slash_tmp', 'exclude_tmpdir_env_var'},
              'read-only': {'network_access'}, 'danger-full-access': set()}
    if policy.get('type') not in fields or set(policy) - fields[policy['type']] - {'type'}:
        raise ValueError('source sandbox restrictions cannot be represented by the fork CLI')
    approval = source.get('approval_policy')
    if isinstance(approval, dict):
        granular = approval.get('granular')
        required = {'sandbox_approval', 'rules', 'mcp_elicitations'}
        optional = {'request_permissions', 'skill_approval'}
        if (set(approval) != {'granular'} or not isinstance(granular, dict) or
                not required <= set(granular) or set(granular) - required - optional or
                not all(isinstance(v, bool) for v in granular.values())):
            raise ValueError('source granular approval policy cannot be preserved')
        approval = {'granular': {**dict.fromkeys(sorted(optional), False), **granular}}
    elif approval not in ('never', 'on-request', 'untrusted'):
        raise ValueError('source approval policy is unavailable or unsupported')
    if not isinstance(source.get('effort'), str) or not source['effort']:
        raise ValueError('source reasoning effort is unavailable')
    reviewer = source.get('approvals_reviewer') or 'user'
    if reviewer not in ('user', 'auto_review'):
        raise ValueError('source approval reviewer is unsupported')
    return _codex_settings(source['effort'], approval, reviewer)


def _codex_settings(effort: str, approval, reviewer: str) -> list[str]:
    # -c replaces only the top-level key (e.g. a local bridge); preflight refuses a
    # profile/provider base_url, which native config resolution would prefer.
    settings = {'forced_login_method': 'chatgpt', 'model_provider': 'openai',
                'openai_base_url': OPENAI_ENDPOINT, 'model_reasoning_effort': base.cap_effort(effort),
                'approval_policy': approval,
                'approvals_reviewer': reviewer, 'sandbox_mode': 'read-only'}
    return [part for key, value in settings.items() for part in ('-c', key + '=' + _toml_value(value))] + _codex_hook_args()


def codex_standalone(cli: str, python: str, server: str, root: str, model: str, effort: str, *,
                     source: dict | None = None) -> list[str]:
    """Recovery preserves the triggering chat's restrictions. Daily review has no parent."""
    overrides = codex_overrides(source) if source is not None else _codex_settings(effort, 'on-request', 'user')
    config = {adapters.MCP_NAME: {'command': python, 'args': [server], 'env': {'OSK_VAULT_ROOT': root},
                                  'default_tools_approval_mode': 'approve'}}
    return [cli, 'exec', '--json', '--ignore-user-config', '--model', model, *overrides,
            '-c', 'mcp_servers=' + _toml_value(config), '-']


def _codex_hook_args() -> list[str]:
    return ['-c', 'features.hooks=true', '-c', 'hooks=' + _toml_value(CODEX_FORK_HOOKS)]


def _codex_hooks(argv: list, cwd: str, env: dict, timeout: float = 5) -> list[dict] | None:
    """Read one cwd's hooks/list before closing stdin. None means no usable reply, [] means hooks off."""
    with subprocess.Popen(argv, cwd=cwd, env=env, shell=False, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding='utf-8', creationflags=NO_WINDOW) as proc:
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            proc.stdin.write(''.join(json.dumps(m) + '\n' for m in (
                {'method': 'initialize', 'id': 0, 'params': {'clientInfo': {'name': 'osk', 'version': '0'}}},
                {'method': 'initialized'}, {'method': 'hooks/list', 'id': 1, 'params': {'cwds': [cwd]}})))
            proc.stdin.flush()
            reply = next((m for m in map(json.loads, proc.stdout) if isinstance(m, dict) and m.get('id') == 1), {})
        except (OSError, ValueError, RecursionError):
            return None
        finally:
            timer.cancel()
            proc.kill()
    result = reply.get('result')
    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return None
    item = data[0]
    if item.get('errors') or base.fold(str(item.get('cwd', cwd))) != base.fold(cwd):
        return None
    hooks = item.get('hooks')
    return hooks if isinstance(hooks, list) and all(isinstance(h, dict) for h in hooks) else None


def _codex_hook_ready(argv: list, cwd: str, env: dict, timeout: float = 5) -> bool | None:
    """The fork's deny hook must be enabled and trusted even under profile and managed policies."""
    hooks = _codex_hooks(argv, cwd, env, timeout)
    if hooks is None:
        return None
    (key, state), = CODEX_FORK_HOOKS['state'].items()
    return any(h.get('key') == key and h.get('enabled') is True and h.get('trustStatus') == 'trusted'
               and h.get('currentHash') == state['trusted_hash'] for h in hooks)


def _codex_hook_status(hook: dict, reported: dict) -> str:
    """Check the exact registration. A missing entry does not establish why Codex skipped it."""
    row = reported.get(hook['trust_key'])
    if hook.get('disabled') or (row is not None and row.get('enabled') is False):
        return 'disabled'
    if row is None:
        return 'missing'
    status, current = row.get('trustStatus'), row.get('currentHash')
    if status in ('untrusted', 'modified'):
        return status
    if row.get('enabled') is not True or status != 'trusted' or not isinstance(current, str) or not current:
        return 'unknown'
    return base.hook_issue(hook) or ('trusted' if current == hook['trusted_hash'] else 'mismatch')


def codex_hook_trust(vault: Vault, hooks: list[dict]) -> dict[str, str]:
    """One verdict per registration. An absent or incompatible CLI leaves the static checks in force."""
    if not hooks:
        return {}
    try:
        # Desktop can ship a different hooks/list implementation than the CLI on PATH.
        cli = native_cli.codex_ancestor() or shutil.which('codex')
        if not cli:
            return {}
        rows = _codex_hooks([cli, 'app-server'], str(vault.root), dict(os.environ))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    if rows is None:
        return {}
    reported = {base.fold(h['key']): h for h in rows if isinstance(h.get('key'), str)}
    return {h['trust_key']: _codex_hook_status(h, reported) for h in hooks}


def codex_config(env: dict) -> dict:
    """The fork's native user config.toml, the only layer read for project trust;
    an unreadable file refuses (ValueError/OSError)."""
    import tomllib
    path = Path(env.get('CODEX_HOME') or Path.home() / '.codex') / 'config.toml'
    return tomllib.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def codex_layers(env: dict, cwd: str, *, trusted_only: bool = False) -> dict:
    """System, user, and project layers from root to cwd. Preflight inspects even untrusted
    files for conflicts. Only trusted layers may contribute settings to a command override."""
    import tomllib
    system = (Path(os.environ.get('ProgramData') or 'C:/ProgramData') / 'OpenAI/Codex' if os.name == 'nt'
              else Path('/etc/codex'))
    home = Path(env.get('CODEX_HOME') or Path.home() / '.codex')
    layers = {str(p): tomllib.loads(p.read_text(encoding='utf-8'))
              for p in (system / 'config.toml', home / 'config.toml') if p.is_file()}
    markers = next((c['project_root_markers'] for c in reversed(layers.values()) if 'project_root_markers' in c),
                   ['.git'])
    if not isinstance(markers, list) or not all(isinstance(m, str) for m in markers):
        raise ValueError('Codex project_root_markers must be a list of names')
    folders = [Path(cwd), *Path(cwd).parents]
    root = next((i for i, d in enumerate(folders) if any((d / m).exists() for m in markers)), 0)
    config = layers.get(str(home / 'config.toml'), {})
    for folder in reversed(folders[:root + 1]):
        path = folder / '.codex/config.toml'
        if trusted_only and not codex_trusted(str(folder), config, project_root=folders[root]):
            continue
        if path.is_file():
            layers[str(path)] = tomllib.loads(path.read_text(encoding='utf-8'))
    return layers


def codex_unpinned(layers: dict) -> dict:
    """Settings that win over the fork's -c pins, checked per layer so no layer masks another:
    any pinned key an active profile sets, and each endpoint other than the first-party one."""
    fixed = {'forced_login_method': 'chatgpt', 'model_provider': 'openai', 'openai_base_url': OPENAI_ENDPOINT,
             'base_url': OPENAI_ENDPOINT, 'chatgpt_base_url': 'https://chatgpt.com/backend-api'}
    names = {c['profile'] for c in layers.values() if isinstance(c.get('profile'), str)}
    found = {}
    for path, config in layers.items():
        profiles, providers = config.get('profiles'), config.get('model_providers')
        values = {f'profiles.{n}.{k}': v for n in names if isinstance(profiles, dict)
                  and isinstance(profiles.get(n), dict) for k, v in profiles[n].items()
                  if k in (*CODEX_PINNED, 'chatgpt_base_url')}
        openai = providers.get('openai') if isinstance(providers, dict) else None
        values['model_providers.openai.base_url'] = openai.get('base_url') if isinstance(openai, dict) else None
        values['chatgpt_base_url'] = config.get('chatgpt_base_url')
        found.update({f'{path}: {k}': v for k, v in values.items()
                      if v is not None and str(v).rstrip('/') != fixed.get(k.rsplit('.', 1)[-1])})
    return found


def cli_query(executable: str, args: list, cwd, env: dict, timeout: float = 5):
    """A local CLI status/version query; never a prompt."""
    return subprocess.run([executable, *args], cwd=cwd, env=env, shell=False, capture_output=True,
                          text=True, encoding='utf-8', timeout=timeout, creationflags=NO_WINDOW)


class ForkIssue(ValueError):
    def __init__(self, issue: str, message: str):
        super().__init__(message)
        self.issue = issue


SIGN_IN_ISSUES = ("login", "check")   # signed out, or signed in without the subscription


def subscription_issue(harness: str, result: subprocess.CompletedProcess) -> str | None:
    """Only an explicit signed-out status warrants asking the user to sign in."""
    if harness == 'codex':
        status = (result.stdout + result.stderr).strip()
        if not result.returncode and 'Logged in using ChatGPT' in status:
            return None
        if status == 'Not logged in':
            return 'login'
        return 'check' if status.startswith('Logged in using an API key') else 'unknown'
    if harness != 'claude':
        return 'unknown'
    try:
        status = json.loads(result.stdout)
    except ValueError:
        return 'unknown'
    if not isinstance(status, dict):
        return 'unknown'
    if status.get('loggedIn') is False:
        return 'login'
    if result.returncode or status.get('loggedIn') is not True:
        return 'unknown'
    if (status.get('authMethod') == 'claude.ai'
            and str(status.get('subscriptionType')).lower() in {'pro', 'max', 'team', 'enterprise'}):
        return None
    return 'check'


def subscription_login(harness: str, result: subprocess.CompletedProcess) -> bool:
    """Use the same subscription check for setup hints and the final preflight."""
    return subscription_issue(harness, result) is None


def git_worktree(cwd: str, env: dict, timeout: float = 5) -> bool:
    git = subprocess.run(['git', '-C', cwd, 'rev-parse', '--is-inside-work-tree'],
                         env={k: v for k, v in env.items() if not k.startswith('GIT_')}, shell=False,
                         capture_output=True, text=True, encoding='utf-8', timeout=timeout, creationflags=NO_WINDOW)
    return not git.returncode and git.stdout.strip() == 'true'


def codex_trusted(cwd: str, config: dict, *, project_root: Path | None = None) -> bool:
    """Exec preflight checks the exact path. Project settings inherit root trust unless overridden."""
    projects = config.get('projects')
    key = os.path.normcase(os.path.normpath(cwd))
    if not isinstance(projects, dict):
        return False
    # Codex writes normalized keys (e:\vv\x for cwd E:\vv\x). A legacy or conflicting
    # case variant refuses rather than guess the native lookup.
    levels = {v.get('trust_level') if isinstance(v, dict) else None
              for k, v in projects.items() if os.path.normcase(os.path.normpath(k)) == key}
    if not levels and project_root and Path(cwd) != project_root:
        return codex_trusted(str(project_root), config)
    return key in projects and levels == {'trusted'}


def record_containment_breach(vault: Vault, harness: str, version: str | None,
                              tools: list[str], reason: str, output: str | None = None, *,
                              evidence: str | None = None) -> dict:
    """Persist a harness-level containment breach so future executions fail closed. `output` is the
    audited run's folder (vault-relative) and `evidence` the hash of its stdout, so a later engine can
    judge the very bytes that were audited again (`rejudge_breach`)."""
    entry = {'version': version, 'tools': list(tools), 'at': time.time(), 'reason': reason,
             **({'output': output, 'evidence': evidence} if output else {})}
    path = containment_path(vault)
    # Use device_lock (no engine-epoch _fence) so an update mid-run cannot drop the kill switch.
    with core.device_lock(vault):
        corrupted = False
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data, corrupted = None, True
            if not isinstance(data, dict):
                data, corrupted = None, True
        else:
            data = {}
        if corrupted:
            data = {h: {'version': None, 'tools': [], 'at': entry['at'],
                        'reason': f'{h} fork containment state was corrupted; use in-session review'}
                    for h in adapters.fork_names()}
        data[harness] = entry
        core.atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
    return entry


def _stdout(vault: Vault, run: str | None) -> Path | None:
    if not isinstance(run, str) or not run:
        return None
    path = core.resolve_within(vault.root, run + '/stdout.txt')
    return path if path == vault.root / run / 'stdout.txt' and path.is_file() else None


def _evidence(vault: Vault, output: str | None) -> str | None:
    """The hash of a run's stdout — the bytes its containment audit read."""
    path = _stdout(vault, output)
    try:
        return core.sha256_file(path) if path else None
    except OSError:
        return None


# A breach recorded before records named their run (v6.2.6 and older) is matched to the growth
# ledger's failed fork audit that named the same tools — the record follows that audit within seconds.
_BREACH_MATCH = 600


def _audit_failed_at(row: dict, harness: str, tools: list) -> float | None:
    """When a growth-ledger run of `harness` failed its containment audit on exactly `tools` — None for any other row."""
    audit = row.get('containment')
    if (row.get('kind') != 'run' or row.get('provider') != harness or not isinstance(audit, dict)
            or audit.get('ok') is not False or audit.get('violations') != tools or not isinstance(row.get('output'), str)):
        return None
    try:
        return datetime.fromisoformat(row['at']).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def _breach_run(harness: str, entry: dict, rows: list[dict]) -> str | None:
    """The run folder whose audit recorded `entry`: its `output`, or for an older record the one run whose failed
    audit named the same tools within `_BREACH_MATCH` of it. None or several is no match — another run's evidence
    never stands in for the one that recorded the breach — and a record without tools (one written over a corrupted
    state file) has no run."""
    if isinstance(entry.get('output'), str):
        return entry['output']
    at, tools = entry.get('at'), entry.get('tools')
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not isinstance(tools, list) or not tools:
        return None
    runs = [row['output'] for row in rows
            if (when := _audit_failed_at(row, harness, tools)) is not None and abs(when - at) <= _BREACH_MATCH]
    return runs[0] if len(runs) == 1 else None


def rejudge_breach(vault: Vault, harness: str, rows: list[dict]) -> dict | None:
    """The recorded breach of `harness` judged again by this engine's audit against the run it came from
    (`rows`: the growth ledger). `clear` only when the same evidence passes now (`basis` `clean`). The breach
    stays when this engine still finds one (`breach`), when the run is not here (`missing`), and when the
    evidence is not the bytes the breach was recorded on (`changed`) — not finding a violation in what is left
    is not finding that the violation was a false one. A record from v6.2.6 or older (`legacy`) has no hash, and
    its tools are names without counts, so no re-audit can show its stdout whole: it is never cleared here.
    `reproduced` (the rules of its time name its tools again) is shown to the user, who decides."""
    breach = containment_breach(vault, harness)
    if breach is None:
        return None
    at, tools = breach.get('at'), breach.get('tools')
    verdict = {'at': at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
               'tools': [str(t) for t in tools] if isinstance(tools, list) else [],
               'evidence': breach.get('evidence') if isinstance(breach.get('evidence'), str) else None,
               'reason': breach['reason'], 'output': None, 'violations': None, 'clear': False, 'basis': 'missing'}
    run = _breach_run(harness, breach, rows) if harness in ('claude', 'antigravity') else None
    path = _stdout(vault, run)
    if path is None or verdict['at'] is None or not isinstance(tools, list) or not tools:
        return verdict
    try:
        data = path.read_bytes()
        # 감사와 해시는 같은 바이트에서 구한다. 그 사이 파일이 교체돼도 판정과 증거가 섞이지 않는다.
        verdict['observed'] = core.sha256_bytes(data)
        audit = audit_fork(harness, data)
        if audit['ok'] and 'output' not in breach:
            then = audit_fork(harness, data, legacy=True)['violations']
            return {**verdict, 'output': run, 'violations': [], 'basis': 'legacy', 'reproduced': then == verdict['tools']}
    except (OSError, RecursionError, ValueError, TypeError):
        return verdict
    same = verdict['evidence'] == verdict['observed']
    basis = 'breach' if not audit['ok'] else 'clean' if same else 'changed'
    return {**verdict, 'output': run, 'violations': audit['violations'], 'clear': basis == 'clean', 'basis': basis}


def containment_status(vault: Vault) -> list[dict]:
    """기록에 실행 경로가 없는 옛 판은 doctor만 대장과 대조한다. 훅에서는 해제 가능성이 없다."""
    out = []
    for name, record in containment.entries(vault).items():
        if 'output' not in record:
            basis = 'legacy' if record.get('tools') and record.get('at') else 'missing'
            at = record.get('at')
            item = {'at': at if type(at) in (int, float) else None, 'output': None, 'basis': basis}
        else:
            item = rejudge_breach(vault, name, [])
            if not item:
                continue
        out.append({'harness': name, **{k: item.get(k) for k in ('at', 'basis', 'output', 'evidence', 'tools')}})
    return out


def _unchanged(vault: Vault, harness: str, entry: dict, digest: str | None,
               output: str | None, installed_rev: str | None) -> bool:
    # doctor --repair는 현재 프로세스, 갱신은 대상 저장소에서 새로 띄운 프로세스가 재판정했다.
    root, rev = ((epoch.ENGINE_ROOT, epoch.loaded()) if installed_rev is None
                 else (base.engine_dir(vault), installed_rev))
    return bool(harness in ('claude', 'antigravity') and entry.get('reason') and output and digest
                and entry.get('output') == output and entry.get('evidence') == digest
                and _evidence(vault, output) == digest and rev != epoch.UNKNOWN and epoch.measure_at(root) == rev)


def clear_containment_breach(vault: Vault, harness: str, at: float, *, expected: dict | None = None,
                             clean_evidence: str | None = None, clean_output: str | None = None,
                             installed_rev: str | None = None) -> bool:
    """Remove `harness`'s breach if it is still the one recorded at `at` — a breach recorded since stays."""
    path = containment_path(vault)
    with core.device_lock(vault):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return False
        entry = data.get(harness) if isinstance(data, dict) else None
        if not isinstance(entry, dict) or entry.get('at') != at or path.is_symlink():
            return False
        if expected is not None and entry != expected:
            return False
        if clean_evidence is not None or clean_output is not None:
            if not _unchanged(vault, harness, entry, clean_evidence, clean_output, installed_rev):
                return False
        del data[harness]
        if data:
            core.atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))
        else:
            path.unlink()
    return True


def _fork_tool_allowed(name: str) -> bool:
    return name == 'ToolSearch' or name.startswith(f'mcp__{adapters.MCP_NAME}__')


def claude_fork_command(command: list[str]) -> bool:
    """True when `command` launches a Claude fork relying on `CLAUDE_FORK_SETTINGS` PreToolUse denial."""
    for flag, value in zip(command, command[1:]):
        if flag == '--settings' and value == CLAUDE_FORK_SETTINGS:
            return True
    return False


def antigravity_fork_command(command: list[str]) -> bool:
    """True when `command` launches an Antigravity (`agy`) background conversation review."""
    if command and Path(command[0]).stem.lower() == 'agy':
        return True
    return any(flag == '--settings' and value == AGY_FORK_SETTINGS for flag, value in zip(command, command[1:]))


def fork_containment_harness(command: list[str]) -> str | None:
    if claude_fork_command(command):
        return 'claude'
    if antigravity_fork_command(command):
        return 'antigravity'
    return None


def _is_agy_osk_schema_path(raw: object) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        candidate = Path(raw)
        if not candidate.is_absolute() or candidate.is_symlink():
            return False
        schema_root = (Path.home() / '.gemini' / 'antigravity-cli' / 'mcp' / adapters.MCP_NAME).resolve()
        target = candidate.resolve()
    except (OSError, ValueError):
        return False
    return target.parent == schema_root and target.name in _AGY_SCHEMA_FILES


def _is_agy_own_step_output(raw: object, conversation_id: object) -> bool:
    """`agy_fork_gate.is_own_step_output`와 같은 판정 — `agy`가 큰 도구 출력을 두는 이 대화 자신의
    `brain/<대화>/.system_generated/steps/<n>/output.txt`만."""
    if not isinstance(conversation_id, str) or not _AGY_CONVERSATION_ID.fullmatch(conversation_id):
        return False
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        candidate = Path(raw)
        if not candidate.is_absolute() or candidate.is_symlink():
            return False
        steps = (Path.home() / '.gemini' / 'antigravity-cli' / 'brain' / conversation_id
                 / '.system_generated' / 'steps').resolve()
        target = candidate.resolve()
    except (OSError, ValueError):
        return False
    return (target.parent.parent == steps and bool(_AGY_STEP.fullmatch(target.parent.name))
            and target.name == 'output.txt')


def _agy_call_allowed(name: str, params: dict, own: str | None) -> bool:
    if name == 'call_mcp_tool':
        return params.get('ServerName') == adapters.MCP_NAME and params.get('ToolName') in OSK_MCP_TOOLS
    if name in _AGY_EAGER_TOOLS:
        return True
    return name == 'read_file' and (_is_agy_osk_schema_path(params.get('Path'))
                                    or _is_agy_own_step_output(params.get('Path'), own))


def _agy_step_violation(step: dict, own: str | None) -> str | None:
    if step.get('step_type') not in ('tool', 'subagent') and not any(
            step.get(k) for k in ('tool_name', 'tool_info', 'subagent_info')):
        return None
    info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
    name = str(step.get('tool_name') or info.get('name') or '') or '<unnamed>'
    if step.get('subagent_info') or step.get('step_type') == 'subagent':
        return name
    params = info.get('parameters') if isinstance(info.get('parameters'), dict) else {}
    if _agy_call_allowed(name, params, own):
        return None
    srv = params.get('ServerName') if name == 'call_mcp_tool' else None
    return f'call_mcp_tool:{srv}' if isinstance(srv, str) and srv else name


def _agy_init_violation(row: dict) -> str | None:
    init = row.get('init') if isinstance(row.get('init'), dict) else {}
    mode = init.get('permission_mode')
    return None if mode == 'request-review' else f'<permission_mode:{mode}>'


def _audit_lines(output: Path | bytes) -> list[str]:
    data = output if isinstance(output, bytes) else output.read_bytes()
    return data.decode('utf-8', errors='replace').splitlines()


def _disallowed_agy_events(output: Path | bytes, legacy: bool = False) -> list[str]:
    violations: list[str] = []
    saw_init, saw_success, own = False, False, None
    for line in _audit_lines(output):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        ev = row.get('event')
        if ev == 'init':
            saw_init = True
            # 이 실행 자신의 대화 — 그 도구 출력만 읽을 수 있다. v6.2.6까지의 규칙(`legacy`)은 그것도 막았다.
            own = None if legacy else row.get('conversation_id')
            bad = _agy_init_violation(row)
        elif ev == 'step_update' and isinstance(row.get('step_update'), dict):
            bad = _agy_step_violation(row['step_update'], own)
        else:
            bad = None
            res = row.get('result')
            if ev == 'result' and isinstance(res, dict) and res.get('status') == 'SUCCESS':
                saw_success = True
        if bad and bad not in violations:
            violations.append(bad)
    if saw_success and not saw_init:
        violations.append('<missing init permission_mode>')
    return violations


def audit_antigravity_fork(output: Path | bytes, legacy: bool = False) -> dict:
    """Post-hoc containment audit for Antigravity `agy` stream-json: fail closed on any non-OSK tool
    invocation, subagent step, or unexpected permission mode."""
    try:
        violations = _disallowed_agy_events(output, legacy)
    except OSError as exc:
        return {'ok': False, 'violations': [f'<unreadable stdout: {type(exc).__name__}>']}
    return {'ok': not violations, 'violations': violations}


def audit_run(harness: str, output: Path) -> tuple[dict, str | None]:
    """Hash only the bytes actually audited. A later read could see another run's stdout."""
    try:
        data = output.read_bytes()
        result = audit_fork(harness, data)
    except (OSError, RecursionError, ValueError, TypeError) as exc:
        return {'ok': False, 'violations': [f'<unreadable stdout: {type(exc).__name__}>']}, None
    return result, None if result['ok'] else core.sha256_bytes(data)


def audit_fork(harness: str, output: Path | bytes, legacy: bool = False) -> dict:
    """`legacy` audits with the rules of v6.2.6, before a run could read its own tool outputs (Antigravity) —
    the rules an older breach record was written under, shown to the user who judges it. The Claude audit has
    not changed."""
    return audit_antigravity_fork(output, legacy) if harness == 'antigravity' else audit_claude_fork(output)


def _disallowed_tool_uses(output: Path | bytes) -> list[str]:
    violations: list[str] = []
    for line in _audit_lines(output):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        msg = row.get('message')
        blocks = msg.get('content') if isinstance(msg, dict) else row.get('content')
        if not isinstance(blocks, list):
            continue
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            if blk.get('type') in ('tool_use', 'server_tool_use', 'mcp_tool_use'):
                name = str(blk.get('name') or '') or '<unnamed>'
                if not _fork_tool_allowed(name) and name not in violations:
                    violations.append(name)
    return violations


def audit_claude_fork(output: Path | bytes) -> dict:
    """Post-hoc containment audit (#323): fail closed on any non-OSK tool_use.

    Claude Code stream-json carries no tool-output-independent proof that PreToolUse
    blocked execution before side effects; matching `FORK_DENY_REASON` in `tool_result`
    is spoofable by an executed tool that echoes the reason and exits non-zero.
    """
    try:
        violations = _disallowed_tool_uses(output)
    except OSError as exc:
        return {'ok': False, 'violations': [f'<unreadable stdout: {type(exc).__name__}>']}
    return {'ok': not violations, 'violations': violations}


def _check_antigravity_version(version, check_verified: bool) -> None:
    m = re.search(r'\d+\.\d+\.\d+(?:-[\w.]+)?', version.stdout or '')
    if version.returncode or not m:
        raise ValueError('configured agy CLI is unavailable or returned an invalid version')
    if not check_verified:
        return
    ag = adapters.get('antigravity')
    actual = m.group(0)
    if adapters.newer(ag.fork_min_version, actual):
        raise ValueError(
            f'Antigravity CLI {actual} is older than minimum contained {ag.fork_min_version}; use in-session review')
    # No upper version bound, as with Claude Code (#470): a pinned `1.5.21` turned every agy fork
    # off once agy moved on (1.5.25 by 12-07). Containment does not rest on the version — the
    # session `--settings` deny, the isolated `PreToolUse` gate (`agy_fork_gate.py`), the required
    # flags checked in `_preflight_antigravity`, and `audit_antigravity_fork`, which fails closed
    # on any non-OSK tool and records a harness-wide breach.


def _preflight_antigravity(source: dict, executable: str, cwd: str, env: dict,
                           require_version: bool, timeout: float) -> str:
    agy_gate_command()
    if (require_version or source.get('finals')) and not valid_source_model(source.get('model')):
        raise ValueError('actual source model is unavailable')
    help_res = cli_query(executable, ['--help'], cwd, env, timeout)
    help_text = (help_res.stdout or '') + (help_res.stderr or '')
    required = ('--settings', '--input-format', '--disable-slash-commands')
    if help_res.returncode or not all(flag in help_text for flag in required):
        raise ValueError('configured agy CLI lacks required containment flags (--settings/--input-format); '
                         'use in-session review')
    return executable


class VersionCheckFailed(ValueError):
    """The CLI did not demonstrate compatibility with the source session."""


def _check_version(harness: str, executable: str, expected: str | None, cwd: str, env: dict,
                   require_version: bool, timeout: float, *, check_verified: bool = True) -> None:
    version = cli_query(executable, ['--version'], cwd, env, timeout)
    if harness == 'antigravity':
        _check_antigravity_version(version, check_verified)
        return
    if version.returncode or require_version and not expected:
        raise VersionCheckFailed('CLI or source version unavailable; fork was not started')
    if expected and not re.search(r'(?<![\w.])' + re.escape(expected) + r'(?![\w.])', version.stdout):
        raise VersionCheckFailed('configured CLI version differs from the source harness; fork was not started')
    # Claude Code has no fork upper version bound. It ships almost daily, so a pinned `verified`
    # turned every fork off within a day of each bump (2.1.281 pinned 09-26, gated 11-30, 2.1.335
    # by 12-06). Containment is the PreToolUse deny in `CLAUDE_FORK_SETTINGS`, and
    # `audit_claude_fork` fails closed on any non-OSK tool_use and records a harness-wide breach.


def source_version(source: dict) -> str | None:
    """The CLI version the transcript names. Codex writes `cli_version` and Claude Code `version`."""
    return source.get('cli_version') or source.get('version')


def preflight(vault: Vault, source: dict, executable: str, env: dict, *, require_version: bool = True,
              timeout: float = 5, check_verified: bool = True) -> str:
    """Local authentication/version queries only; used by routing and rechecked before inference."""
    harness = source['harness']
    conversation_state.conversation_key(vault, harness, 'preflight')
    expected = source_version(source)
    if harness == 'codex':
        if str(source.get('model') or '').startswith('chatgpt-web/'):
            raise ValueError('source model uses the ChatGPT Web bridge route; fork would not use the Codex backend')
        # session_meta keeps the creation version when Desktop resumes an old
        # conversation after an update. Hooks and their detached supervisor inherit
        # the running harness version; bind it to this conversation before using it.
        if source.get('conversation_id') and env.get('CODEX_THREAD_ID') == source['conversation_id']:
            runtime_version = env.get('CODEX_VERSION')
            if runtime_version is not None:
                if (not isinstance(runtime_version, str) or
                        not re.fullmatch(r'\d+\.\d+\.\d+(?:-[\w.]+)?', runtime_version)):
                    raise ValueError('invalid Codex runtime version; review remains pending')
                expected = runtime_version
    # Claude writes its running version on every row, so no runtime env is needed.
    executable = native_cli.resolve(executable, version=expected, env=env)
    path = Path(executable)
    if not path.is_absolute() or not path.is_file():
        issue = 'install' if path.is_absolute() and not path.exists() else 'configure'
        raise ForkIssue(issue, 'configure an existing absolute native CLI path')
    cwd = source.get('cwd')
    if not cwd or not Path(cwd).is_dir():
        raise ValueError('source working directory is unavailable')

    _check_version(harness, executable, expected, cwd, env, require_version, timeout, check_verified=check_verified)
    if harness == 'antigravity':
        return _preflight_antigravity(source, executable, cwd, env, require_version, timeout)
    if harness == 'codex':
        if require_version or source.get('finals'):
            codex_overrides(source)  # turn_context is copied only after a final answer.
        if source.get('model_provider') != 'openai' and (require_version or source.get('model_provider')):
            raise ValueError('only a verified ChatGPT subscription provider is supported')
        config = codex_config(env)
        # Top-level keys are pinned by -c; these would still select a bridge/proxy or a wider policy.
        unpinned = list(codex_unpinned(codex_layers(env, cwd)))
        if env.get('OPENAI_BASE_URL') and env['OPENAI_BASE_URL'].rstrip('/') != OPENAI_ENDPOINT:
            unpinned.append('OPENAI_BASE_URL')
        if unpinned:
            raise ValueError('Codex selects a non-first-party endpoint or policy the fork cannot pin ('
                             + ', '.join(unpinned) + '); no inference started')
        auth = cli_query(executable, [*adapters.get(harness).login_status], cwd, env, timeout)
        if issue := subscription_issue(harness, auth):
            raise ForkIssue(issue, 'ChatGPT subscription login is required; no API fallback')
        if not git_worktree(cwd, env, timeout) and not codex_trusted(cwd, config):
            raise ValueError('source directory is not a Git worktree or trusted Codex project; use in-session review')
        ready = _codex_hook_ready([executable, *_codex_hook_args(), 'app-server'], cwd, env, timeout)
        if ready is None:
            raise ForkIssue('unknown', 'Codex fork deny hook check did not return a usable response')
        if not ready:
            raise ValueError('Codex would not run the fork deny hook (hooks off, managed-only or untrusted); '
                             'use in-session review')
        return executable
    # The fork runs with the source's own mode, verbatim; never a guessed or wider one.
    if (require_version or source.get('finals')) and source.get('permission_mode') not in CLAUDE_PERMISSION_MODES:
        raise ValueError('source permission mode is unavailable or unsupported; use in-session review')
    # Settings can select API auth even when a separate subscription is logged in.
    base = Path(env.get('CLAUDE_CONFIG_DIR', str(Path.home() / '.claude')))
    for path in (base / 'settings.json', Path(cwd) / '.claude/settings.json', Path(cwd) / '.claude/settings.local.json'):
        if path.exists():
            settings = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(settings, dict) or not isinstance(settings.get('env', {}), dict):
                raise ForkIssue('unknown', 'Claude settings or env is not an object')
            if settings.get('apiKeyHelper') or any(k in settings.get('env', {}) for k in (
                    'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
                    'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY')):
                raise ValueError('Claude settings select an unverified API/provider path; no inference started')
    if any(env.get(k) for k in ('ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK',
                               'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY')):
        raise ValueError('Claude environment selects an unverified provider')
    auth = cli_query(executable, [*adapters.get(harness).login_status], cwd, env, timeout)
    if issue := subscription_issue(harness, auth):
        raise ForkIssue(issue, 'confirmed Claude subscription login is required; no API fallback')
    return executable
