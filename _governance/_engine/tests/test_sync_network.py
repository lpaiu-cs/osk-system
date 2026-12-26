"""Real Git + second-process writer checks for the sync lock boundary."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

# A separate process is essential: a same-process probe cannot prove exclusion.
PROBE = r'''
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from osk._portalock import lock_exclusive, unlock
root, lock, action = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
with open(lock, 'a') as f:
    try:
        lock_exclusive(f, blocking=False)
    except OSError:
        print('locked')
        sys.exit(0)
    try:
        if action in ('fetch', 'push'):
            (root / (action + '.txt')).write_text(action)
        if action == 'push':
            for args in (['add', '-A'], ['commit', '-qm', 'later local writer']):
                subprocess.run(['git', '-C', str(root), *args], check=True,
                               capture_output=True, creationflags=0x08000000 if os.name == 'nt' else 0)
        print('free')
    finally:
        unlock(f)
'''


def approve(root, bare):
    """What `setup --sync` records on this device: the daemon transfers to these targets only."""
    (root / '.osk').mkdir(exist_ok=True)
    (root / '.osk' / 'sync-targets.json').write_text(json.dumps({'origin': str(bare), 'push': [str(bare)]}),
                                                      encoding='utf-8')


def git_root_aliases():
    import vault_sync

    with tempfile.TemporaryDirectory(prefix='osk-root-') as td:
        root = Path(td) / 'Mac 한글'
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], check=True)
        child = root / 'subdir'
        child.mkdir()
        assert vault_sync.is_git_repo(root)
        assert not vault_sync.is_git_repo(child)
        for name in (unicodedata.normalize('NFD', root.name), root.name.upper()):
            alias = root.with_name(name)
            alias.mkdir(exist_ok=True)
            assert vault_sync.is_git_repo(alias) == root.samefile(alias), alias
    print('Git worktree root and filesystem aliases: PASS')


def run():
    with tempfile.TemporaryDirectory(prefix='osk-network-') as td:
        root = Path(td) / 'local'
        root.mkdir()
        os.environ['OSK_VAULT_ROOT'] = str(root)
        import sync_daemon as sync
        import vault_sync as vs
        bare, peer = Path(td) / 'remote.git', Path(td) / 'peer'
        original = vs.run_git

        def git(*args, at=root):
            r = original(at, list(args), 30)
            assert r.returncode == 0, (args, r.stdout, r.stderr)
            return r.stdout.strip()

        def configure(at):
            for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                               ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
                git('config', key, value, at=at)

        git('init', '-q', '-b', 'main')
        configure(root)
        (root / 'note.txt').write_text('base')
        (root / '.gitignore').write_text('.osk/\n')
        git('add', '-A')
        git('commit', '-qm', 'base')
        base = git('rev-parse', 'HEAD')
        git('init', '-q', '--bare', '-b', 'main', str(bare))
        git('remote', 'add', 'origin', str(bare))
        git('push', '-qu', 'origin', 'main')
        approve(root, bare)
        git('clone', '-q', str(bare), str(peer))
        configure(peer)
        (peer / 'remote.txt').write_text('remote')
        git('add', '-A', at=peer)
        git('commit', '-qm', 'remote', at=peer)
        git('push', '-q', at=peer)
        remote = git('rev-parse', 'HEAD', at=peer)

        def probe(action):
            r = subprocess.run([sys.executable, '-c', PROBE, str(ENGINE), str(root),
                                str(sync._lock_path(root, 'osk-mutation.lock')), action],
                               capture_output=True, text=True, timeout=20,
                               creationflags=0x08000000 if os.name == 'nt' else 0)
            assert r.returncode == 0, (r.stdout, r.stderr)
            return r.stdout.strip()

        seen = []

        def instrument(at, args, timeout, **kwargs):
            if args[0] == 'fetch':
                assert probe('fetch') == 'free', 'fetch excludes a writer'
                result = original(at, args, timeout, **kwargs)
                # Another actor's fetch must not replace the snapshot to apply.
                (root / '.git/FETCH_HEAD').write_text(base + '\n')
                git('update-ref', 'refs/remotes/origin/main', base)
                return result
            if args[0] == 'rebase':
                assert args == ['rebase', '--onto', remote, remote], args
                assert probe('apply') == 'locked', 'rebase is not exclusive'
            if args[0] == 'push':
                sha = args[-1].split(':')[0]
                assert sha == git('rev-parse', 'HEAD')
                assert probe('push') == 'free', 'push excludes a writer'
                assert sha != git('rev-parse', 'HEAD'), 'positive control did not advance HEAD'
                seen.append(sha)
            return original(at, args, timeout, **kwargs)

        with patch.object(vs, 'run_git', instrument):
            assert sync.once(root) == 'ok'
        assert seen == [git('rev-parse', 'main', at=bare)]
        assert git('show', 'main:fetch.txt', at=bare) == 'fetch'
        assert git('show', 'main:remote.txt', at=bare) == 'remote'
        assert 'push.txt' not in git('ls-tree', '-r', '--name-only', 'main', at=bare)
        assert sync.once(root) == 'ok'
        assert git('show', 'main:push.txt', at=bare) == 'push'
        assert not git('for-each-ref', 'refs/osk-sync/')

        # A transaction that starts during fetch must be rechecked after fetch.
        marker = root / '.osk/txn/manifest.json'
        before = git('rev-parse', 'HEAD'), git('ls-files', '--stage')

        def pending(at, args, timeout, **kwargs):
            result = original(at, args, timeout, **kwargs)
            if args[0] == 'fetch':
                marker.parent.mkdir(parents=True)
                marker.write_text('{}')
                (root / 'note.txt').write_text('half applied')
            return result

        with patch.object(vs, 'run_git', pending):
            assert sync.once(root) == 'pending-txn'
        assert before == (git('rev-parse', 'HEAD'), git('ls-files', '--stage'))
        assert git('show', 'main:note.txt', at=bare) == 'base'
        marker.unlink()
        git('checkout', '--', 'note.txt')

        def switch(at, args, timeout, **kwargs):
            result = original(at, args, timeout, **kwargs)
            if args[0] == 'fetch':
                git('checkout', '-qb', 'side')
                (root / 'note.txt').write_text('user work')
            return result

        with patch.object(vs, 'run_git', switch):
            assert 'Could not ensure the required branch was checked out' in sync.once(root)
        assert git('branch', '--show-current') == 'side'
        assert (root / 'note.txt').read_text() == 'user work'
        git('checkout', '--', 'note.txt')
        git('checkout', '-q', 'main')

        # A real non-fast-forward rejection retries from a newly fetched commit.
        git('pull', '--rebase', '-q', at=peer)
        calls = []

        def reject(at, args, timeout, **kwargs):
            if args[0] == 'push':
                if not calls:
                    (peer / 'race.txt').write_text('racer')
                    git('add', '-A', at=peer)
                    git('commit', '-qm', 'racer', at=peer)
                    git('push', '-q', at=peer)
                result = original(at, args, timeout, **kwargs)
                calls.append(result.returncode)
                return result
            return original(at, args, timeout, **kwargs)

        with patch.object(vs, 'run_git', reject):
            assert sync.once(root) == 'ok'
        assert len(calls) == 2 and calls[0] != 0 and calls[1] == 0, calls
        assert (root / 'race.txt').read_text() == 'racer'
        assert git('rev-parse', 'HEAD') == git('rev-parse', 'main', at=bare)
        assert not git('for-each-ref', 'refs/osk-sync/')

        # Offline fetch still checkpoints local work without publishing it.
        remote_head = git('rev-parse', 'main', at=bare)
        (root / 'offline.txt').write_text('saved locally')

        def offline(at, args, timeout, **kwargs):
            if args[0] == 'fetch':
                return subprocess.CompletedProcess(args, 1, '', 'offline')
            assert args[0] != 'push', 'a failed fetch must not push'
            return original(at, args, timeout, **kwargs)

        with patch.object(vs, 'run_git', offline):
            assert 'Pull failed' in sync.once(root)
        assert git('show', 'HEAD:offline.txt') == 'saved locally'
        assert git('rev-parse', 'main', at=bare) == remote_head
        assert not git('for-each-ref', 'refs/osk-sync/')
        print('sync network boundary: PASS (real Git and independent writer)')

        # Each case uses only the disposable local/peer/bare fixture above.
        for case in ('rewrite', 'prefetched', 'rewind', 'expired-reflog', 'first-contact', 'local-moved'):
            git('reset', '--hard', base)
            git('reset', '--hard', base, at=peer)
            (peer / 'discarded.txt').write_text('old upstream B')
            git('add', '-A', at=peer)
            git('commit', '-qm', 'old upstream B', at=peer)
            old = git('rev-parse', 'HEAD', at=peer)
            git('push', '-q', '--force', at=peer)
            git('fetch', '-q', 'origin')
            git('reset', '--hard', old)
            (root / 'local.txt').write_text('local L')
            git('add', '-A')
            git('commit', '-qm', 'local L')
            local = git('rev-parse', 'HEAD')
            git('reset', '--hard', base, at=peer)
            if case != 'rewind':
                (peer / 'replacement.txt').write_text('new upstream C')
                git('add', '-A', at=peer)
                git('commit', '-qm', 'new upstream C', at=peer)
            git('push', '-q', '--force', at=peer)
            new = git('rev-parse', 'HEAD', at=peer)
            if case in ('prefetched', 'expired-reflog'):
                git('fetch', '-q', 'origin')
            if case == 'expired-reflog':
                git('reflog', 'expire', '--expire=now', 'refs/remotes/origin/main')
            if case == 'first-contact':
                git('update-ref', '-d', 'refs/remotes/origin/main')

            def move_local(at, args, timeout, **kwargs):
                result = original(at, args, timeout, **kwargs)
                if args[0] == 'fetch':
                    git('reset', '--hard', base)
                    (root / 'other.txt').write_text('independent local history')
                    git('add', '-A')
                    git('commit', '-qm', 'independent local history')
                return result

            if case == 'local-moved':
                with patch.object(vs, 'run_git', move_local):
                    assert 'Pull failed' in sync.once(root)
                assert git('rev-parse', 'main', at=bare) == new
                assert (root / 'other.txt').read_text() == 'independent local history'
            elif case in ('expired-reflog', 'first-contact'):
                for _ in range(2):
                    assert 'fork point' in sync.once(root), case
                    assert git('rev-parse', 'HEAD') == local
                    assert git('rev-parse', 'main', at=bare) == new
            else:
                for _ in range(2):
                    assert sync.once(root) == 'ok', case
                    files = git('ls-tree', '-r', '--name-only', 'main', at=bare)
                    assert 'local.txt' in files and 'discarded.txt' not in files, (case, files)
                    assert git('show', 'main:local.txt', at=bare) == 'local L'
                    assert original(bare, ['merge-base', '--is-ancestor', old, 'main'], 30).returncode == 1
            assert not git('for-each-ref', 'refs/osk-sync/')
        print('sync replay boundary: PASS (rewrite, prefetched, rewind, expired reflog, first contact, local moved)')

        # An old peer can still write Markdown raw. Refuse it before rebase;
        # neither silently sanitize it nor publish another local legacy record.
        git('reset', '--hard', base)
        git('reset', '--hard', base, at=peer)
        legacy = '00_Scope/W1/_raw/old.md'
        hidden = '00_Scope/W1/_raw/.records/old.txt'
        bad = peer / legacy
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text('## 1\n\n### user\n\nquestion\n\n### agent\n\nvisible answer\n')
        git('add', '-A', at=peer)
        git('commit', '-qm', 'old writer', at=peer)
        git('push', '-q', '--force', at=peer)
        before = git('rev-parse', 'HEAD')
        assert 'raw-storage (remote)' in sync.once(root)
        assert git('rev-parse', 'HEAD') == before and not (root / legacy).exists()

        # A local migration of already shared raw must reach the remote, both
        # after an explicit commit and after the offline checkpoint path.
        shared = git('rev-parse', 'HEAD', at=peer)
        for offline_first in (False, True):
            git('reset', '--hard', shared, at=peer)
            git('push', '-q', '--force', at=peer)
            git('fetch', '-q', 'origin')
            git('reset', '--hard', shared)
            destination = root / hidden
            destination.parent.mkdir(parents=True, exist_ok=True)
            (root / legacy).rename(destination)
            expected = destination.read_bytes()
            if offline_first:
                with patch.object(vs, 'run_git', offline):
                    assert 'Pull failed' in sync.once(root)
            else:
                git('add', '-A')
                git('commit', '-qm', 'migrate local raw')
            assert sync.once(root) == 'ok', 'a local repair was mistaken for incoming legacy raw'
            remote_bytes = original(bare, ['show', 'main:' + hidden], 30, text=False)
            assert remote_bytes.returncode == 0 and remote_bytes.stdout == expected
            assert legacy not in git('ls-tree', '-r', '--name-only', 'main', at=bare)
        git('reset', '--hard', before)
        git('reset', '--hard', shared, at=peer)
        git('push', '-q', '--force', at=peer)
        bad.unlink()
        good = peer / hidden
        good.parent.mkdir(parents=True)
        good.write_text('## 1\n\n<!-- osk-capture: dialogue-v1 "turn-1" -->\n\nvisible dialogue\n')
        attachment = peer / '00_Scope/W1/_raw/.records/attachment.bin'
        attachment.write_bytes(b'\x89\xff\x00')
        git('add', '-A', at=peer)
        git('commit', '-qm', 'repair storage', at=peer)
        git('push', '-q', at=peer)
        assert sync.once(root) == 'ok'
        assert (root / hidden).read_bytes() == good.read_bytes()
        assert (root / attachment.relative_to(peer)).read_bytes() == attachment.read_bytes()
        (root / legacy).write_text('new local legacy capture')
        before = git('rev-parse', 'HEAD'), git('rev-parse', 'main', at=bare)
        assert 'raw-storage (local)' in sync.once(root)
        assert before == (git('rev-parse', 'HEAD'), git('rev-parse', 'main', at=bare))
        assert (root / legacy).read_text() == 'new local legacy capture'
        (root / legacy).unlink()
        (root / hidden).write_text('## 1\n\n<!-- osk-capture: codex-user-items-v2 -->\n\nold capture\n')
        assert 'legacy capture codec' in sync.once(root)
        assert before == (git('rev-parse', 'HEAD'), git('rev-parse', 'main', at=bare))
        git('checkout', '--', hidden)
        (root / legacy).write_text('committed by an old local writer')
        git('add', '-A')
        git('commit', '-qm', 'old local commit')
        assert 'raw-storage (outgoing commits)' in sync.once(root)
        assert git('rev-parse', 'main', at=bare) == before[1]
        print('raw storage ingress/egress: PASS (reject legacy, accept dialogue, preserve rejected bytes)')


def keep_local():
    """루트 무시 규칙에 `.osk/`가 없는 옛 vault — 이미 실린 로컬 상태는 추적만 풀고, 뒤의 것은 싣지 않는다."""
    with tempfile.TemporaryDirectory(prefix='osk-local-') as td:
        root, bare = Path(td) / 'vault', Path(td) / 'remote.git'
        root.mkdir()
        import sync_daemon as sync
        import vault_sync as vs

        def git(*args, at=root):
            r = vs.run_git(at, list(args), 30)
            assert r.returncode == 0, (args, r.stdout, r.stderr)
            return r.stdout.strip()

        def local_paths(tree):
            return [p for p in tree.split('\n') if p.startswith('.osk/')]

        git('init', '-q', '-b', 'main')
        for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                           ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
            git('config', key, value)
        run_log = root / '.osk/growth/runs/a/stdout.txt'
        run_log.parent.mkdir(parents=True)
        run_log.write_text('worker output')
        (root / '.osk/response-growth.json').write_text('{"claude": "C:/this-device/claude.exe"}')
        (root / 'note.txt').write_text('base')
        git('add', '-A')
        git('commit', '-qm', 'legacy vault tracked its local state')
        git('init', '-q', '--bare', '-b', 'main', str(bare))
        git('remote', 'add', 'origin', str(bare))
        git('push', '-qu', 'origin', 'main')
        approve(root, bare)

        assert sync.once(root) == 'ok'
        assert local_paths(git('ls-tree', '-r', '--name-only', 'HEAD')) == ['.osk/.gitignore']
        assert local_paths(git('ls-tree', '-r', '--name-only', 'main', at=bare)) == ['.osk/.gitignore']
        assert run_log.read_text() == 'worker output', 'untracking must keep this device file'
        later = root / '.osk/growth/runs/b/stdout.txt'
        later.parent.mkdir(parents=True)
        later.write_text('later output')
        assert sync.once(root) == 'ok'
        assert local_paths(git('ls-tree', '-r', '--name-only', 'main', at=bare)) == ['.osk/.gitignore']
        print('local state stays local: PASS (legacy vault untracked, later runs ignored)')


def receiving_device():
    """다른 기기(B)가 A의 추적 해제를 받는다 — B도 이 엔진이면 자기 `.osk/`를 지킨다.
    B에 아직 올리지 못한 `.osk/` 수정 커밋이 있어도 modify/delete 충돌로 멈추지 않는다."""
    import sync_daemon as sync
    import vault_sync as vs
    for unpushed in (False, True):
        with tempfile.TemporaryDirectory(prefix='osk-receive-') as td:
            bare, a, b = Path(td) / 'remote.git', Path(td) / 'a', Path(td) / 'b'

            def git(*args, at):
                r = vs.run_git(at, list(args), 30)
                assert r.returncode == 0, (args, r.stdout, r.stderr)
                return r.stdout.strip()

            def configure(at):
                for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                                   ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
                    git('config', key, value, at=at)

            a.mkdir()
            git('init', '-q', '-b', 'main', at=a)
            configure(a)
            (a / '.osk').mkdir()
            (a / '.osk/response-growth.json').write_text('A paths')
            (a / 'note.txt').write_text('base')
            git('add', '-A', at=a)
            git('commit', '-qm', 'legacy vault', at=a)
            git('init', '-q', '--bare', '-b', 'main', str(bare), at=a)
            git('remote', 'add', 'origin', str(bare), at=a)
            git('push', '-qu', 'origin', 'main', at=a)
            git('clone', '-q', str(bare), str(b), at=a)
            configure(b)
            (b / '.osk/response-growth.json').write_text('B paths')        # B의 옛 엔진이 실은 B의 설정
            (b / '.osk/growth/runs/rb').mkdir(parents=True)
            (b / '.osk/growth/runs/rb/out.txt').write_text('B run')
            git('add', '-A', at=b)
            git('commit', '-qm', 'B config', at=b)
            git('push', '-q', at=b)
            git('pull', '-q', '--rebase', at=a)
            if unpushed:                                                    # B가 끊긴 사이 다시 고친 설정
                (b / '.osk/response-growth.json').write_text('B paths v2')
                git('add', '-A', at=b)
                git('commit', '-qm', 'B config v2', at=b)

            approve(a, bare)
            approve(b, bare)
            assert sync.once(a) == 'ok'                                     # A가 추적을 풀어 올린다
            assert sync.once(b) == 'ok', 'B stopped on its own local state'
            expected = 'B paths v2' if unpushed else 'B paths'
            assert (b / '.osk/response-growth.json').read_text() == expected
            assert (b / '.osk/growth/runs/rb/out.txt').read_text() == 'B run'
            tree = git('ls-tree', '-r', '--name-only', 'main', at=bare)
            assert [p for p in tree.split('\n') if p.startswith('.osk/')] == ['.osk/.gitignore'], tree
    print('receiving device keeps its local state: PASS (pushed and unpushed local commits)')


def can_link():
    with tempfile.TemporaryDirectory() as td:
        try:
            os.symlink(Path(td) / 'target', Path(td) / 'link')
            return True
        except OSError:                                 # Windows without Developer Mode
            return False


# setup이 이 기기의 전송 대상을 적는다 — 데몬이 rebase와 되돌리기 동안 쥔 잠금이 풀린 뒤에야 쓴다.
WRITER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from osk import core, setup
from osk.vault import Vault
VAULT = Vault.open()
print('ready', flush=True)
plan = {'origin': sys.argv[2], 'push': [sys.argv[2]], 'targets': {'action': 'record'}}
result = setup._write_targets(VAULT, plan, False)
assert result['ok'], result
'''


def untrack_ahead_remote():
    """옛 vault의 첫 동기화에 원격이 앞서 있다 — 이 기기의 추적 해제 커밋이 아직 `.osk/`를 추적하는
    원격 위에 재적용돼도 이 기기의 `.osk/`는 그대로다. 옛 엔진의 다른 기기가 실은 판본으로 덮이거나
    그 기기의 파일이 들어오지 않고, 원격이 실은 링크를 따라 vault 밖을 쓰지 않으며, 그 사이 setup이 쓴
    설정을 되돌리지 않고, 다른 충돌로 rebase를 되돌려도 남는다(#283 리뷰)."""
    import sync_daemon as sync
    import vault_sync as vs
    original, linkable = vs.run_git, can_link()
    for case in ('ahead', 'other-device', 'symlink', 'writer', 'conflict'):
        if case == 'symlink' and not linkable:
            print('untracking over an ahead remote: SKIP symlink case (this OS cannot create symlinks)')
            continue
        with tempfile.TemporaryDirectory(prefix='osk-untrack-') as td:
            root, bare, peer = Path(td) / 'a', Path(td) / 'remote.git', Path(td) / 'peer'
            outside, stray = Path(td) / 'outside.txt', root / '.osk/stray.json'
            outside.write_text('outside the vault')
            root.mkdir()

            def git(*args, at=root):
                r = vs.run_git(at, list(args), 30)
                assert r.returncode == 0, (args, r.stdout, r.stderr)
                return r.stdout.strip()

            def configure(at):
                for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                                   ('core.autocrlf', 'false'), ('commit.gpgsign', 'false'),
                                   ('core.symlinks', 'true')]:
                    git('config', key, value, at=at)

            git('init', '-q', '-b', 'main')
            configure(root)
            config, foreign = root / '.osk/response-growth.json', root / '.osk/growth-command.json'
            config.parent.mkdir()
            config.write_text('{"claude": "C:/this-device/claude.exe"}')
            (root / 'note.txt').write_text('base')
            if case == 'writer':                        # 옛 vault가 전송 대상까지 실었다
                approve(root, bare)
            git('add', '-A')
            git('commit', '-qm', 'legacy vault tracked its local state')
            git('init', '-q', '--bare', '-b', 'main', str(bare))
            git('remote', 'add', 'origin', str(bare))
            git('push', '-qu', 'origin', 'main')
            git('clone', '-q', str(bare), str(peer))
            configure(peer)
            (peer / 'remote.txt').write_text('remote')
            if case == 'other-device':                  # 옛 엔진의 다른 기기가 자기 설정을 실었다
                (peer / '.osk/response-growth.json').write_text('{"claude": "C:/other-device/claude.exe"}')
                (peer / foreign.relative_to(root)).write_text('other device command')
                config.write_text('{"claude": "D:/this-device/claude.exe"}')   # 마지막 커밋 뒤에 고쳤다
            if case == 'symlink':                       # 같은 경로를 vault 밖을 가리키는 링크로 바꾸고 끊긴 링크를 실었다
                (peer / '.osk/response-growth.json').unlink()
                os.symlink(outside, peer / '.osk/response-growth.json')
                os.symlink(Path(td) / 'nowhere', peer / stray.relative_to(root))
            if case == 'conflict':
                (peer / 'note.txt').write_text('remote note')
                (root / 'note.txt').write_text('local note')
            git('add', '-A', at=peer)
            git('commit', '-qm', 'another device, old engine', at=peer)
            git('push', '-q', at=peer)
            approve(root, bare)
            mine = config.read_text()

            if case == 'writer':                        # setup이 데몬의 rebase 사이에 전송 대상을 다시 적는다
                racers = []

                def racing(at, args, timeout, **kwargs):
                    result = original(at, args, timeout, **kwargs)
                    if args[0] == 'rebase':
                        p = subprocess.Popen([sys.executable, '-c', WRITER, str(ENGINE), str(bare)],
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                             env={**os.environ, 'OSK_VAULT_ROOT': str(root)},
                                             creationflags=0x08000000 if os.name == 'nt' else 0)
                        racers.append(p)
                        assert p.stdout.readline().strip() == 'ready', p.communicate()
                        try:
                            p.wait(timeout=2)           # 잠금을 쥐지 않는 쓰기는 되돌리기 앞에 끝난다
                        except subprocess.TimeoutExpired:
                            pass
                    return result

                with patch.object(vs, 'run_git', racing):
                    status = sync.once(root)
                assert len(racers) == 1 and racers[0].wait(timeout=60) == 0, racers and racers[0].communicate()
                assert 'at' in json.loads((root / '.osk/sync-targets.json').read_text(encoding='utf-8')), \
                    "setup's write during the rebase was undone"
            else:
                status = sync.once(root)
            assert status.startswith('Pull conflict') if case == 'conflict' else status == 'ok', (case, status)
            assert config.is_file() and not config.is_symlink() and config.read_text() == mine, \
                (case, config.is_file() and config.read_text())
            assert outside.read_text() == 'outside the vault', 'a link from the remote was followed out of the vault'
            assert not foreign.exists() and not os.path.lexists(stray), "another device's local state came in"
            assert (root / '.osk/sync-targets.json').is_file()
            if case != 'conflict':
                assert sync.once(root) == 'ok'
                assert config.read_text() == mine
                tree = git('ls-tree', '-r', '--name-only', 'main', at=bare)
                assert [p for p in tree.split('\n') if p.startswith('.osk/')] == ['.osk/.gitignore'], (case, tree)
    print('untracking over an ahead remote keeps local state: PASS '
          '(remote ahead, another device, remote symlink, setup during rebase, conflict)')


def portable_paths():
    """A path that would break another checkout never reaches rebase or push. This device's own commits go on."""
    import sync_daemon as sync
    import vault_sync as vs
    from osk import naming
    for name in ('CON.md', 'nul.txt', 'com1 .md', 'LPT¹', 'bad:name', 'x*', 'end.', 'space ', 'a\\b', 'a\nb'):
        assert naming.portable_path_error({f'notes/{name}/ok.md'}), name
    for pair in ({'Dir/a', 'dir/b'}, {'a', 'a/b'}, {'ReadMe', 'README'}, {'É.md', 'E\u0301.md'},
                 {'한.md', '\u1112\u1161\u11ab.md'}):
        assert naming.portable_path_error(pair), pair
    assert not naming.portable_path_error({'.gitignore', 'notes/#1].md', 'notes/한글.md'})

    with tempfile.TemporaryDirectory() as td:
        root, bare = Path(td) / 'local', Path(td) / 'remote.git'
        root.mkdir()

        def git(*args, at=root, data=None):
            return subprocess.run(['git', '-C', str(at), *args], input=data, capture_output=True,
                                  check=True, timeout=30).stdout.decode('utf-8').rstrip('\n')

        git('init', '-q', '-b', 'main')
        git('config', 'user.name', 'fixture')
        git('config', 'user.email', 'fixture@example.invalid')
        git('config', 'commit.gpgsign', 'false')
        (root / '.gitignore').write_bytes(b'.osk/\n')
        git('add', '-A')
        git('commit', '-qm', 'base')
        base = git('rev-parse', 'HEAD')
        git('init', '-q', '--bare', '-b', 'main', str(bare))
        git('remote', 'add', 'origin', str(bare))
        git('push', '-qu', 'origin', 'main')
        approve(root, bare)

        def extra(*names):
            # Construct a real peer tree without ever opening a Windows device.
            blob = git('rev-parse', base + ':.gitignore')
            entries = git('ls-tree', '-z', base)
            for name in names:
                if '/' in name:
                    folder, child = name.split('/')
                    subtree = git('mktree', '-z', data=f'100644 blob {blob}\t{child}\0'.encode())
                    entries += f'040000 tree {subtree}\t{folder}\0'
                else:
                    entries += f'100644 blob {blob}\t{name}\0'
            tree = git('mktree', '-z', data=entries.encode())
            return git('commit-tree', tree, '-p', base, '-m', 'external editor')

        excludes = Path(td) / 'device-excludes'
        excludes.write_bytes('secret.md\n한글.md\ncache/\n'.encode())
        git('config', 'core.excludesFile', str(excludes))
        (root / 'cache').mkdir()
        for name, peer_name in [('secret.md', 'secret.md'), ('secret.md', 'SECRET.md'),
                                ('한글.md', '\u1112\u1161\u11ab\u1100\u1173\u11af.md'), ('cache/data', 'cache')]:
            private = root / name
            private.write_bytes(b'local-only')
            git('push', '-qf', 'origin', extra(peer_name) + ':main')
            git('update-ref', 'refs/remotes/origin/main', base)
            status = sync.once(root)
            assert 'ignored local' in status, status
            assert private.read_bytes() == b'local-only' and git('rev-parse', 'HEAD') == base
            assert not git('ls-files', name)

        dirty = root / 'Readme.md'
        dirty.write_bytes(b'local changes')
        if os.name != 'nt':
            # The remote has not moved. Retiring one of two legacy aliases
            # must work even if this test host cannot materialize both names.
            legacy = extra('Readme.md', 'README.md')
            sync._check_paths(root, legacy, legacy)
            sync._check_paths(root, extra('Readme.md', 'README.md', 'journal.md'), legacy)
            # The remote adds an alias of a path we retired. A checkout
            # would collide before replay can remove the old path.
            try:
                sync._check_paths(root, extra('Old.md', 'OLD.md'), extra('Old.md'))
            except RuntimeError as exc:
                assert 'collide' in str(exc), exc
            else:
                raise AssertionError('a new alias escaped as a legacy repair')
        for name in ('bad:name.md', 'README.md'):
            git('push', '-qf', 'origin', extra(name) + ':main')
            if os.name == 'nt' and ':' in name:
                # Positive control in a separate, disposable clone. The actual
                # receiver below must never attempt this invalid checkout.
                probe = Path(td) / 'probe'
                git('clone', '-qn', str(bare), str(probe))
                result = subprocess.run(['git', '-C', str(probe), 'checkout', 'main'],
                                        capture_output=True, timeout=30)
                assert result.returncode and name.encode() in result.stderr, result
            # Simulate a different machine pushing (our tracking ref is still at base).
            git('update-ref', 'refs/remotes/origin/main', base)
            dirty.write_bytes(f'edited before {name}'.encode())
            status = sync.once(root)
            assert status.startswith('Remote sync paused') and name in status, status
            assert sync.trouble(root) == status
            # Only the exchange stops: the edit has a restore point and nothing of the peer came in.
            assert git('show', 'HEAD:' + dirty.name) == dirty.read_text() == f'edited before {name}'
            assert git('ls-files').split('\n') == ['.gitignore', dirty.name] and not git('for-each-ref', 'refs/osk-sync/')
        # A commit that fails for its own reason is told together with the pause.
        lock = root / '.git/index.lock'
        lock.touch()
        dirty.write_bytes(b'has no restore point')
        status = sync.once(root)
        lock.unlink()
        assert status.startswith('Remote sync paused') and name in status and 'Commit failed' in status, status
        assert 'local commits only' not in status and sync.trouble(root) == status
        git('push', '-qf', 'origin', extra('cache/shared.txt') + ':main')
        git('update-ref', 'refs/remotes/origin/main', base)
        assert sync.once(root) == 'ok' and not sync.trouble(root)
        assert git('rev-parse', 'HEAD') == git('rev-parse', 'main', at=bare)
        assert (root / 'cache/data').read_bytes() == b'local-only'
        assert (root / 'cache/shared.txt').read_text() == '.osk/\n'
        assert git('ls-files', 'cache') == 'cache/shared.txt'
        dirty.unlink()
        dirty.mkdir()
        (dirty / 'child.md').write_bytes(b'parent is now a folder')
        status = sync.once(root)
        assert status == 'ok', status
        assert git('show', 'main:Readme.md/child.md', at=bare) == 'parent is now a folder'

        if os.name != 'nt':
            original = git('rev-parse', 'main', at=bare)
            bad = root / 'CON.md'
            bad.write_bytes(b'keep this')
            for _ in range(2):          # saved here, never sent
                assert bad.name in sync.once(root) and bad.read_bytes() == b'keep this'
                assert git('show', 'HEAD:' + bad.name) == 'keep this'
                assert git('rev-parse', 'main', at=bare) == original
            bad.rename(root / 'fixed.md')
            assert sync.once(root) == 'ok'
            assert git('show', 'main:fixed.md', at=bare) == 'keep this'
            # Legacy peers may already share a bad path. Its repair must flow
            # in either direction, including with independent work on the peer.
            peer = Path(td) / 'peer'
            git('clone', '-q', str(bare), str(peer))
            git('config', 'user.name', 'fixture', at=peer)
            git('config', 'user.email', 'fixture@example.invalid', at=peer)
            git('config', 'commit.gpgsign', 'false', at=peer)
            for sender in (root, peer):
                bad.write_bytes(b'old shared note')
                git('add', bad.name)
                git('commit', '-qm', 'legacy')
                git('push', '-q')
                git('pull', '-q', '--ff-only', at=peer)
                fixed = f'repaired-{sender.name}.md'
                (sender / bad.name).rename(sender / fixed)
                (peer / 'other.md').write_bytes(fixed.encode())
                git('add', '-A', at=peer)
                git('commit', '-qm', 'peer', at=peer)
                git('push', '-q', at=peer)
                status = sync.once(root)
                assert status == 'ok' and not bad.exists(), status
                assert (root / fixed).read_bytes() == b'old shared note'
                assert git('show', 'main:' + fixed, at=bare) == 'old shared note'
                assert (root / 'other.md').read_bytes() == fixed.encode()

        # The captured SHA matters even if the initial preflight saw a clean tree.
        original = git('rev-parse', 'HEAD')
        invalid = extra('bad:name.md')
        with patch.object(vs, 'rebase_snapshot', return_value=(False, 'ok', '')) as rebase:
            head = vs.head_commit
            with patch.object(vs, 'head_commit', side_effect=lambda *a: invalid if rebase.called else head(*a)):
                status = sync.once(root)
        assert 'outgoing' in status and 'bad:name.md' in status, status
        assert git('rev-parse', 'main', at=bare) == original
        if sys.platform == 'darwin':
            from sync_roundtrip import legacy_note
            legacy_note(root, bare, Path(td))
    print('portable Git paths: PASS (incoming, independent edits, outgoing, repair)')


def private_file():
    """A file that this device stopped tracking keeps its bytes while the remote or an unsent commit still has it."""
    import sync_daemon as sync
    for shared, moved in ((True, False), (True, True), (False, True)):      # moved: another device pushed meanwhile
        with tempfile.TemporaryDirectory() as td:
            root, bare, peer = Path(td) / 'local', Path(td) / 'remote.git', Path(td) / 'peer'

            def git(*args, at=root):
                return subprocess.run(['git', '-C', str(at), *args], capture_output=True, check=True,
                                      timeout=30).stdout.decode('utf-8').rstrip('\n')

            root.mkdir()
            git('init', '-q', '-b', 'main')
            (root / '.gitignore').write_bytes(b'.osk/\n')
            private = root / 'device.md'
            for path in (root / 'other.md', *([private] if shared else [])):
                path.write_bytes(b'shared')
            git('init', '-q', '--bare', '-b', 'main', str(bare))
            git('clone', '-q', str(bare), str(peer))
            for at in (root, peer):
                for key, value in (('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                                   ('commit.gpgsign', 'false'), ('core.autocrlf', 'false')):
                    git('config', key, value, at=at)
            git('add', '-A')
            git('commit', '-qm', 'base')
            git('remote', 'add', 'origin', str(bare))
            git('push', '-qu', 'origin', 'main')
            approve(root, bare)

            if not shared:
                private.write_bytes(b'draft')
                git('add', '-A')
                git('commit', '-qm', 'not sent yet')
            git('rm', '-q', '--cached', private.name)
            # Git itself protects the file only while no rule in force ignores it.
            rule = root / ('.gitignore' if shared else '.git/info/exclude')
            rule.write_bytes(b'.osk/\ndevice.md\n')
            private.write_bytes(b'only here')
            if moved:
                git('pull', '-q', at=peer)
                (peer / 'other.md').write_bytes(b'from the peer')
                git('commit', '-qam', 'unrelated', at=peer)
                git('push', '-q', at=peer)
                status = sync.once(root)
                assert status.startswith('Remote sync paused') and private.name in status, status
                assert private.read_bytes() == b'only here'
                aside = private.rename(Path(td) / 'aside')      # what the status asks for
                assert sync.once(root) == 'ok' and (root / 'other.md').read_bytes() == b'from the peer'
                aside.rename(private)
            assert sync.once(root) == 'ok' and private.read_bytes() == b'only here'
            assert git('ls-tree', '--name-only', 'main', at=bare) == '.gitignore\nother.md'
    print('file taken out of Git keeps its bytes: PASS (remote unchanged, another device pushed, unsent commit)')


def offline_folder_aliases():
    """Keep the original Git directory while staging edits, deletes and new siblings offline."""
    if sys.platform != 'darwin':
        return
    import sync_daemon as sync
    import vault_sync as vs
    from sync_roundtrip import git

    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        git(root, 'init', '-q', '-b', 'main')
        git(root, 'config', 'user.name', 'fixture')
        git(root, 'config', 'user.email', 'fixture@example.invalid')
        git(root, 'config', 'commit.gpgsign', 'false')
        git(root, 'config', 'core.precomposeunicode', 'false')
        parent = '00_Scope/' + unicodedata.normalize('NFD', '한글') + '/내부 폴더'
        folder = root / parent
        folder.mkdir(parents=True)
        secret = f'{parent}/장치.private'
        raw = ('-c', 'core.precomposeunicode=false')
        ignored = ('ls-files', '-z', '--others', '--ignored', '--exclude-standard')
        # The very first commit has no indexed parent to hint at the NFD spelling.
        (root / '.gitignore').write_bytes(f'*.local\n{parent}/*.private\n'.encode())
        (root / secret).write_bytes(b'local only')
        git(root, 'config', 'core.precomposeunicode', 'true')
        assert secret in git(root, *raw, *ignored).split('\0')
        assert vs.commit_local(root, 'first')[1] == 'ok'
        assert git(root, 'ls-files') == '.gitignore'
        git(root, 'config', 'core.precomposeunicode', 'false')
        (folder / '기존.md').write_bytes(b'old\n')
        (folder / 'delete.md').touch()
        (folder / 'data.bin').write_bytes(b'\0untouched')
        git(root, 'add', '-A')
        git(root, 'commit', '-qm', 'original')
        git(root, 'config', 'core.precomposeunicode', 'true')
        (folder / '기존.md').write_bytes(b'edit\n')
        (folder / 'delete.md').unlink()
        (folder / 'ignored.local').write_bytes(b'private')
        sync._check_paths(root, 'HEAD', 'HEAD')
        (folder / '새 폴더').mkdir()
        new = ('추가.md', '새 폴더/기록.md', 'a[1].md')
        for name in new:
            (folder / name).write_bytes(name.encode())
        (root / 'unrelated').touch()
        for _ in range(2):
            result = vs.commit_local(root, 'offline')
            assert result[1] == 'ok', result
            paths = set(git(root, 'ls-files', '-z').split('\0')) - {''}
            expected = {f'{parent}/{name}' for name in (*new, '기존.md', 'data.bin')}
            assert paths == expected | {'.gitignore', 'unrelated'}, paths
            assert git(root, 'rev-list', '--count', 'HEAD') == '3'
            assert not git(root, '-c', 'core.precomposeunicode=false', 'status', '--porcelain')
            assert git(root, 'config', 'core.precomposeunicode') == 'true'
        # A link, a hard link or a nested repository beside the notes must not stop the backup.
        (folder / 'link.pdf').symlink_to('data.bin')
        os.link(root / 'unrelated', folder / 'hard.pdf')
        (folder / 'repo').mkdir()
        git(folder / 'repo', 'init', '-q')
        (folder / 'repo/file').touch()
        for name in ('first', 'second'):
            (root / 'unrelated').write_bytes(name.encode())
            result = vs.commit_local(root, name)
            assert result[1] == 'ok', result
            sync._check_paths(root, 'HEAD', 'HEAD')
            paths = set(git(root, 'ls-files', '-z').split('\0')) - {''}
            linked = {f'{parent}/{file}' for file in ('link.pdf', 'hard.pdf')}
            assert paths == expected | linked | {'.gitignore', 'unrelated'}, paths
            assert git(root, 'show', 'HEAD:unrelated') == name
        shutil.rmtree(folder / 'repo')
        # Suppressing the local projection must not let a remote name overwrite it.
        for spelling in (secret, unicodedata.normalize('NFC', secret)):
            try:
                sync._protect_ignored(root, {spelling})
            except RuntimeError as exc:
                assert 'ignored local' in str(exc), exc
            else:
                raise AssertionError(f'Ignored path exposed to incoming checkout: {spelling}')
        assert (root / secret).read_bytes() == b'local only'

        # An older engine committed new notes under the NFC spelling while offline. The index
        # then names one folder twice. Keep committing without moving either entry and never send
        # that tree. Dropping the NFC entries (see SETUP.md) returns the notes to the original folder.
        twin = unicodedata.normalize('NFC', parent) + '/other.md'
        nested = '00_Scope/한글/' + unicodedata.normalize('NFD', '다른') + '/other.md'
        for path in (nested, twin):
            before = set(git(root, 'ls-files', '-z').split('\0')) - {''}
            target = root / path
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(b'split')
            blob = git(root, 'hash-object', '-w', str(target))
            git(root, *raw, 'update-index', '--add', '--cacheinfo', f'100644,{blob},{path}')
            for name in ('split', 'split again'):
                (root / 'unrelated').write_bytes(name.encode())
                result = vs.commit_local(root, name)
                assert result[1] == 'ok' and git(root, 'show', 'HEAD:unrelated') == name, result
                assert set(git(root, 'ls-files', '-z').split('\0')) - {''} == before | {path}
            try:
                sync._check_paths(root, 'HEAD', 'HEAD')
            except RuntimeError as exc:
                assert 'paths collide' in str(exc), exc
            else:
                raise AssertionError('A folder indexed under two names was accepted for sending')
            git(root, 'rm', '-rq', '--cached', '--', '00_Scope/한글')
            result = vs.commit_local(root, 'repaired')
            assert result[1] == 'ok' and target.read_bytes() == b'split', result
            sync._check_paths(root, 'HEAD', 'HEAD')
            paths = set(git(root, 'ls-files', '-z').split('\0')) - {''}
            assert before < paths and len(paths) == len(before) + 1, paths
    print('NFD folder offline edits, links and split index: PASS')


def local_only():
    """No origin, or an origin that is the public canonical repository: the daemon commits and
    never fetches or pushes. A remote under another name is no remote to it (#254 review)."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / 'solo'
        root.mkdir()
        os.environ.setdefault('OSK_VAULT_ROOT', str(root))
        import sync_daemon as sync
        import vault_sync as vs
        original = vs.run_git

        def git(*args):
            r = original(root, list(args), 30)
            assert r.returncode == 0, (args, r.stdout, r.stderr)
            return r.stdout.strip()

        git('init', '-q', '-b', 'main')
        for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                           ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
            git('config', key, value)
        (root / 'note.txt').write_text('base')
        (root / '.gitignore').write_text('.osk/\n')
        git('add', '-A')
        git('commit', '-qm', 'base')
        (root / 'note.txt').write_text('edited')
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert sync.last(root)['status'].startswith('ok') and sync.trouble(root) is None
        assert git('status', '--porcelain') == '' and git('rev-list', '--count', 'HEAD') == '2'
        git('remote', 'add', 'upstream', 'https://example.invalid/not-origin.git')
        (root / 'note.txt').write_text('again')
        assert sync.once(root) == 'ok (local commits only — no remote)', 'a remote that is not origin counted as one'
        touched = []

        def instrument(at, args, timeout, **kwargs):
            if args[0] in ('fetch', 'push', 'pull', 'ls-remote'):
                touched.append(args[0])
            return original(at, args, timeout, **kwargs)

        def tick(expect_count):
            touched.clear()
            with patch.object(vs, 'run_git', instrument):
                status = sync.once(root)
            assert git('rev-list', '--count', 'HEAD') == str(expect_count), status
            return status

        git('remote', 'add', 'origin', 'git@github.com:LPAIU-CS/osk-system.git')   # the public canonical
        (root / 'note.txt').write_text('never sent')
        status = tick(4)
        assert 'public upstream repository' in status and touched == [], (status, touched)
        # setup recorded "no transfer" on this device: a remote added afterwards is not used until
        # setup has checked it, however private it looks.
        bare = Path(td) / 'private.git'
        assert original(Path(td), ['init', '-q', '--bare', '-b', 'main', str(bare)], 30).returncode == 0
        git('remote', 'set-url', 'origin', str(bare))
        targets = root / '.osk' / 'sync-targets.json'
        targets.parent.mkdir(exist_ok=True)
        targets.write_text(json.dumps({'origin': None, 'push': []}), encoding='utf-8')
        (root / 'note.txt').write_text('still local')
        status = tick(5)
        assert 'Remote sync paused' in status and 'setup' in status and touched == [], (status, touched)
        # A hold is told at once: it lasts until someone runs setup, and the daemon only logs it.
        assert sync.trouble(root) == status, sync.last(root)
        rec = sync.last(root)
        assert sync.trouble(root, now=rec['at'] + sync.STALE + 1).startswith('The daemon has not run since'), 'a daemon that stopped is told'
        # A live daemon rewrites its record every round, so a long failure shows as an old `since` with a
        # fresh `at`. Move `since` back instead of jumping the clock, which would read as a stopped daemon.
        def backdate(seconds):
            path = sync._lock_path(root, sync.STATUS)
            rec = json.loads(path.read_text(encoding='utf-8'))
            rec['since'] -= seconds
            path.write_text(json.dumps(rec), encoding='utf-8')

        # Another failure is told only once it has lasted a day; a lock in between does not restart it.
        sync._record(root, 'push 실패: offline')
        first = sync.last(root)['since']
        sync._record(root, 'locked')
        assert sync.last(root)['since'] == first and sync.trouble(root) is None
        backdate(sync.STALE + 1)
        assert 'Sync has been failing since' in sync.trouble(root)
        # A lock or an unfinished update that never clears is a stop too (#266 review): it starts the
        # count right after a good round, and a good round clears it.
        for held in ('locked', 'pending-txn'):
            sync._record(root, 'ok')
            assert sync.last(root)['since'] is None
            sync._record(root, held)
            assert sync.last(root)['since'] is not None and sync.trouble(root) is None, held
            backdate(sync.STALE + 1)
            assert held in sync.trouble(root), held
        # Once setup has recorded these targets, the daemon transfers.
        targets.write_text(json.dumps({'origin': str(bare), 'push': [str(bare)]}), encoding='utf-8')
        git('push', '-q', 'origin', 'main')
        (root / 'note.txt').write_text('sent')
        assert tick(6) == 'ok'
        assert original(bare, ['rev-parse', 'main'], 30).stdout.strip() == git('rev-parse', 'HEAD')
        # No record at all is no approval either: a registration this version made never lacks one.
        targets.unlink()
        (root / 'note.txt').write_text('no record')
        status = tick(7)
        assert 'Remote sync paused' in status and touched == [], (status, touched)
        targets.write_text(json.dumps({'origin': str(bare), 'push': [str(bare)]}), encoding='utf-8')
        # A push URL that differs from the recorded one is not used either, and the public canonical never.
        git('config', 'remote.origin.pushurl', 'https://github.com/lpaiu-cs/osk-system.git')
        (root / 'note.txt').write_text('never')
        status = tick(8)
        assert 'public upstream repository' in status and touched == [], (status, touched)
        git('config', 'remote.origin.pushurl', str(Path(td) / 'elsewhere.git'))
        (root / 'note.txt').write_text('nor this')
        status = tick(9)
        assert 'Remote sync paused' in status and touched == [], (status, touched)
        # A path that is not UTF-8 is not the recorded one with U+FFFD in place of the unreadable byte (#578 review).
        git('config', '--unset-all', 'remote.origin.pushurl')
        config = root / '.git' / 'config'
        config.write_bytes(config.read_bytes() + b'[remote "origin"]\n\tpushurl = /srv/backup\xff.git\n')
        targets.write_text(json.dumps({'origin': str(bare), 'push': ['/srv/backup\ufffd.git']}), encoding='utf-8')
        (root / 'note.txt').write_text('nor there')
        status = tick(10)
        assert 'Remote sync paused' in status and touched == [], (status, touched)
    print('local-only vault: PASS (no origin, non-origin remote, public canonical, unconfirmed and changed targets)')


def daemon_skip_ci_boundary():
    """Attach [skip ci] only while an unguarded legacy canonical ci.yml remains in a personal vault."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / 'vault'
        root.mkdir()
        os.environ.setdefault('OSK_VAULT_ROOT', str(root))
        import sync_daemon as sync
        import vault_sync as vs
        original = vs.run_git

        def git(*args):
            r = original(root, list(args), 30)
            assert r.returncode == 0, (args, r.stdout, r.stderr)
            return r.stdout.strip()

        git('init', '-q', '-b', 'main')
        for key, value in [('user.name', 'fixture'), ('user.email', 'fixture@example.invalid'),
                           ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')]:
            git('config', key, value)
        (root / 'note.txt').write_text('base')
        (root / '.gitignore').write_text('.osk/\n')
        git('add', '-A')
        git('commit', '-qm', 'base')

        # 1) Clean vault and custom-workflow-only vault never get [skip ci].
        (root / 'note.txt').write_text('no-workflows')
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert '[skip ci]' not in git('log', '-1', '--pretty=%s')

        wf_dir = root / '.github' / 'workflows'
        wf_dir.mkdir(parents=True)
        (wf_dir / 'backup.yml').write_text('name: my-backup\nrun: echo ok\n', encoding='utf-8')
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert '[skip ci]' not in git('log', '-1', '--pretty=%s')

        # 2) Already-guarded canonical ci.yml does not need [skip ci].
        ci_yml = wf_dir / 'ci.yml'
        ci_yml.write_text(
            "name: ci\nif: github.event_name != 'push' || github.repository == 'lpaiu-cs/osk-system'\n"
            "run: python _governance/_engine/tests/test_regression.py\n",
            encoding='utf-8',
        )
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert '[skip ci]' not in git('log', '-1', '--pretty=%s')

        # 3) Unguarded legacy canonical ci.yml triggers [skip ci] immediately to block charges.
        ci_yml.write_text('name: ci\nrun: python _governance/_engine/tests/test_regression.py\n', encoding='utf-8')
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert '[skip ci]' in git('log', '-1', '--pretty=%s')

        # 4) Removing legacy canonical ci.yml restores normal CI triggering for custom workflows.
        ci_yml.unlink()
        assert sync.once(root) == 'ok (local commits only — no remote)'
        assert '[skip ci]' not in git('log', '-1', '--pretty=%s')
    print('daemon [skip ci] boundary: PASS (clean, custom-only, guarded ci, legacy ci, after removal)')


if __name__ == '__main__':
    git_root_aliases()
    run()
    keep_local()
    receiving_device()
    untrack_ahead_remote()
    portable_paths()
    private_file()
    offline_folder_aliases()
    local_only()
    daemon_skip_ci_boundary()
