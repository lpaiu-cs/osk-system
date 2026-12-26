"""osk-system 동기화 데몬 — 얇은 재작성.

구 vault_daemon(동기화+구 검색 서빙 혼성)을 대체한다. 동기화 기능만 남기며
검색·색인은 서빙하지 않는다 — 그것은 osk 엔진과 MCP 서버의 일이다.
vault_sync(순수 git 헬퍼)는 「동기화 데몬 예외」로 재사용한다.

실행:  SYNC_ENABLED=1 .venv/bin/python _engine/sync_daemon.py [--interval 900]
       (SYNC_ENABLED가 명시돼 있지 않으면 즉시 종료 — 템플릿 계약과 동일)
대상:  vault_sync.SYNC_BRANCH(=main) **고정**. HEAD를 따라가지 않는다 — 다른
       브랜치가 checkout돼 있으면 깨끗할 때만 전환하고, 더러우면 동기화를
       거부한다(남의 작업을 옮기거나 감추지 않는다).
중지:  SIGTERM/SIGINT (진행 중 sync는 완료 후 종료)
잠금:  실제 git 디렉터리(엔진이 파일시스템으로 해석) 안의 osk-sync.lock.
       구하지 못하면 임시 디렉터리에 루트 경로 해시를 키로 둔다 — 추적 트리로는
       절대 폴백하지 않는다(데몬 자신의 `git add -A`가 잠금 파일을 커밋한다).
"""
from __future__ import annotations
import argparse, json, os, signal, sys, tempfile, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":
    # Discard same-size, same-second bytecode from the previous release.
    sys.dont_write_bytecode = True
    sys.pycache_prefix = os.path.join(tempfile.gettempdir(), "osk-sync-" + os.urandom(12).hex())
    from osk import env_boot
    env_boot.dispatch()

import sync_worker  # noqa: E402
import vault_sync  # noqa: E402
from osk import core, epoch, naming, provenance, raw, update_state  # noqa: E402
from osk._portalock import lock_exclusive, unlock  # noqa: E402
# 잠금 자리와 마지막 주기의 기록은 `osk.sync_status`에 산다 — update·setup·doctor가 데몬을 import하지 않고 읽는다.
from osk.sync_status import STALE, STATUS, last, trouble  # noqa: E402,F401
from osk.sync_status import lock_path as _lock_path, record as _record  # noqa: E402
from osk.vault import Vault  # noqa: E402

_stop = False
_OLD_ENGINE = "Remote sync paused — waiting for the updated engine"


def _on_signal(signum, frame):
    global _stop
    _stop = True


def once(root: Path, *, report_errors: bool = False) -> str:
    """한 주기를 돌고 그 결과를 기기 로컬에 남긴다(`last`·`trouble`)."""
    try:
        status = _once(root)
    except Exception as e:
        status = f"Failed — {type(e).__name__}: {e}"
        _record(root, status)
        if report_errors:  # Return the original failure over the pipe. Keep the next cycle available.
            return status
        raise
    _record(root, status)
    return status


def _once(root: Path) -> str:
    """Fetch → locked commit/rebase/snapshot → push the captured SHA.

    Network waits do not exclude writers. Recheck pending transactions and Git
    operations under the mutation lock after every fetch, including a retry.
    """
    if not vault_sync.is_git_repo(root):
        return "Not a Git repository root"
    url, pushes = vault_sync.remote_targets(root)
    if not url:
        status, _head = _apply(root)
        return "ok (local commits only — no remote)" if status == "ok" else status
    # 전송 경계의 보호 — 등록 뒤에 origin이나 push 대상이 바뀌어도 여기서 막는다. 공개 정본은 어디에
    # 있든 안 되고, 그 밖의 대상은 setup이 확인해 적은 것(`vault_sync.TARGETS`)과 같아야 한다.
    if any(update_state.is_canonical(u) for u in [url, *pushes]):
        status, _head = _apply(root)
        return ("Remote sync paused — origin's fetch/push targets include the public upstream repository "
                "(local commits only)"
                if status == "ok" else status)
    if not vault_sync.targets_match(vault_sync.approved_targets(root), url, pushes):
        status, _head = _apply(root)
        return ("Remote sync paused — the remote targets confirmed during setup (.osk/sync-targets.json) "
                "are missing or differ from the current origin (local commits only). Review all destinations "
                "with `setup.py --sync` before approving a new sync.targets_id." if status == "ok" else status)
    for _attempt in range(2):
        with vault_sync.fetch_snapshot(root) as (fetched, st, detail):
            # Even when offline, retain the existing local-commit behavior.
            status, head = _apply(root, fetched)
            if status != "ok":
                return status
            if st != "ok":
                return f"Pull failed: {st} {detail}"
        _ok, st, detail = vault_sync.push_snapshot(root, head)
        if st == "ok":
            return "ok"
        if st != "rejected":
            return f"Push failed: {st} {detail}"
    return f"Push failed: {st} {detail}"


def _apply(root: Path, fetched: tuple[str, str | None] | None = None) -> tuple[str, str | None]:
    """Only worktree mutations hold the lock; return a verified commit to push."""
    mlock = open(_lock_path(root, "osk-mutation.lock"), "w")
    acquired = False
    try:
        try:
            lock_exclusive(mlock, blocking=False)
            acquired = True
        except OSError:
            return "locked", None
        if (root / ".osk" / "txn" / "manifest.json").is_file():
            return "pending-txn", None
        # 로컬 복구 파일은 전송되지 않는다. 복원된 본문을 커밋하기 전에 출처 취소도 마친다.
        vault = Vault.open(root)
        if provenance.revert_plan_path(vault).exists():
            if epoch.stale():
                return _OLD_ENGINE, None
            provenance.finish_revert(vault)
        return _once_locked(root, fetched)
    finally:
        if acquired:                 # 소유하지 않은 잠금은 풀지 않는다(Windows 안전)
            unlock(mlock)
        mlock.close()


# 인용 기록이 있을 수 있는 Space 루트 — 옛 접두도 함께(Person은 소속 scope 없는 세션의 기록, Mechanism §9 5항)
_RECORD_ROOTS = ("00_Scope", "= Scope", "Scope", "00_Person", "= Person", "Person")


def _raw_boundary(root: Path, remote: str | None = None, *, base: str | None = None) -> list[str]:
    """Inspect changed records before commit/rebase; never repair source bytes here."""
    def git(args):
        result = vault_sync.run_git(root, args, 30, text=False)
        if result.returncode:
            raise RuntimeError("raw boundary Git inspection failed")
        return result.stdout

    head = vault_sync.head_commit(root, 10)
    if remote:
        paths = git(["diff", "--name-only", "-z", "--diff-filter=ACMRT",
                     base or head or "4b825dc642cb6eb9a060e54bf8d69288fbee4904", remote, "--", *_RECORD_ROOTS])
    else:
        paths = git(["ls-files", "--others", "--exclude-standard", "-z", "--", *_RECORD_ROOTS])
        paths += git((["diff", "--name-only", "-z", "--diff-filter=ACMRT", head]
                      if head else ["ls-files", "--cached", "-z"]) + ["--", *_RECORD_ROOTS])
    errors = []
    for encoded in sorted(set(paths.split(b"\0")) - {b""}):
        path = encoded.decode("utf-8")
        if (not {"_cited", "_raw"} & set(Path(path).parts)
                or Path(path).suffix.lower() not in {".md", ".txt"}):
            continue
        if remote:
            content = git(["show", f"{remote}:{path}"]).decode("utf-8")
        else:
            p = root / path
            if not p.is_file():
                continue
            content = raw.read_exact(p)
        error = raw.storage_error(path, content)
        if error:
            errors.append(f"{path}: {error}")
    return errors


def _paths(root: Path, *args: str) -> set[str]:
    result = vault_sync.run_git(root, list(args), 30, text=False)
    if result.returncode:
        raise RuntimeError(f"could not inspect Git paths ({args[0]})")
    paths = set()
    for entry in result.stdout.split(b"\0"):
        if entry:
            try:
                paths.add(entry.decode("utf-8"))
            except UnicodeError as e:
                raise RuntimeError(f"non-UTF-8 path {entry!r}") from e
    return paths


def _tree(root: Path, ref: str) -> set[str]:
    return _paths(root, "ls-tree", "-rz", "--name-only", ref)


def _protect_ignored(root: Path, created: set[str]) -> None:
    """Git may overwrite ignored files when a checkout creates these paths."""
    if not created:
        return
    # --directory would collapse cache/private into cache/ and incorrectly
    # block a separate cache/shared file from the other device.
    scan = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard")
    ignored = _paths(root, *scan)
    if sys.platform == "darwin":
        ignored |= _paths(root, "-c", "core.precomposeunicode=false", *scan)
    protected = {naming.portable_name_key(p) for p in ignored}
    parents = {part for path in protected for part in _parents(path)}
    for path in sorted(created):
        if path.startswith(".osk/"):
            continue  # rebase_snapshot separately preserves legacy device state.
        key = naming.portable_name_key(path)
        if key in protected or key in parents or any(p in protected for p in _parents(key)):
            raise RuntimeError(f"this would overwrite the ignored local file or folder at {path!r} — move it "
                               "aside until sync succeeds")


def _parents(path: str):
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


def _check_paths(root: Path, remote: str, fork: str | None) -> None:
    """Before add/rebase, include external edits and names added independently by peers."""
    local = _paths(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                   "--exclude=/.osk/*")
    projections, additions = vault_sync.precomposed_paths(root)
    local = (local - projections) | additions
    # Replacing a file with a directory leaves a filesystem entry at the
    # indexed path, so ls-files --deleted alone can miss this removal.
    local -= _paths(root, "diff", "-z", "--name-only", "--diff-filter=D", "--no-renames", "--")
    incoming = _tree(root, remote)
    base = incoming if remote == fork else _tree(root, fork) if fork else set()
    if remote != fork:
        # The rebase checks out the remote tree, then replays the commits not sent yet. Both can bring
        # back a file this device stopped tracking, and replaying that change then deletes it.
        replayed = _paths(root, "log", "-z", "--format=", "--name-only", "--no-renames", f"{fork}..HEAD") if fork else set()
        _protect_ignored(root, (incoming | replayed) - local)
    for source, paths, other in (("local", local, incoming), ("remote", incoming, local)):
        if source == "remote" and local == incoming:
            continue
        error = naming.portable_path_error(paths)
        if error and fork and os.name != "nt":
            # An old shared Windows-incompatible file may be renamed by either
            # peer. Exempt only unchanged originals the other side eliminated.
            removed = (paths & base) - other
            if removed:
                target = [remote] if source == "remote" else []
                changed = _paths(root, "diff", "-z", "--name-only", "--no-renames", fork, *target, "--")
                error = naming.repair_path_error(paths, base, removed - changed)
        if error:
            raise RuntimeError(f"{source}: {error}")
    if fork and remote != fork and local != incoming:
        # Keep explicit deletions and case-only renames. Never accept a new
        # alias just because each side alone is a valid checkout.
        combined = (incoming - (base - local)) | (local - base)
        if combined != incoming and combined != local and (error := naming.portable_path_error(combined)):
            raise RuntimeError(f"combined: {error}")


def _keep_local(root: Path) -> None:
    """`.osk/`는 기기 로컬 설정이다(Mechanism §1-2 5항). 루트 무시 규칙에 `.osk/`가 없는
    옛 vault에서도 `git add -A`가 실행 기록과 이 기기의 CLI 경로를 싣지 않게 한다 — 자기만
    싣는 규칙 파일이 동기화되어 다른 기기의 판본과 상관없이 같은 무시가 걸린다. 이미 실린
    것은 추적만 푼다(파일은 그대로다 — 이 해제가 `.osk/`를 아직 추적하는 원격 위에 재적용되며
    git이 덮거나 지운 것은 `vault_sync.rebase_snapshot`이 되돌린다)."""
    local = root / ".osk"
    if not local.is_dir():
        return
    rule = local / ".gitignore"
    if not rule.is_file():
        rule.write_text("*\n!.gitignore\n", encoding="utf-8")
    tracked = vault_sync.run_git(root, ["ls-files", "-z", "--", ".osk"], 30, text=False)
    if tracked.returncode == 0 and set(tracked.stdout.split(b"\0")) - {b"", b".osk/.gitignore"}:
        vault_sync.run_git(root, ["rm", "-r", "--cached", "--quiet", "--", ".osk"], 60)


def _commit_message(root: Path) -> str:
    """주기 백업 커밋 메시지 — 가드 없는 구 정본 `ci.yml`이 남은 기존 vault에서만 `[skip ci]`로 과금을 막는다."""
    base = f"sync: {datetime.now():%Y-%m-%d %H:%M:%S} (daemon)"
    return f"{base} [skip ci]" if update_state.has_unguarded_canonical_ci(root) else base


def _once_locked(root: Path, fetched: tuple[str, str | None] | None) -> tuple[str, str | None]:
    # 동기화 대상은 main 고정이다. HEAD를 따라가면 어떤 세션이 잠깐 다른
    # 브랜치를 checkout해 둔 사이에 그 브랜치가 정본인 양 커밋·push된다.
    switched, st, detail = vault_sync.ensure_branch(root)
    if st != "ok":
        return f"Could not ensure the required branch was checked out — sync skipped: {detail}", None
    if switched:
        print(f"sync: {detail}", file=sys.stderr)
    # The engine to compare is the one on main. A rejected push can also lead to a second fetch inside
    # this cycle: do not let the old worker start another mutation after replacing itself.
    if epoch.stale():
        return _OLD_ENGINE, None
    paused = None
    if fetched:
        try:
            _check_paths(root, *fetched)
        except (OSError, RuntimeError) as e:
            # Only the exchange has to stop. This device still gets its restore point below.
            paused, fetched = f"Remote sync paused — check filenames before syncing ({e})", None
    try:
        for source, ref in (("local", None), ("remote", fetched[0] if fetched else None)):
            if source == "remote" and not ref:
                continue
            # Incoming work starts at the frozen fork point. HEAD may contain
            # a local raw migration that has not reached the remote yet.
            errors = _raw_boundary(root, ref, base=fetched[1] if ref else None)
            if errors:
                return f"raw-storage ({source}) — sync paused; update the writer and repair the listed records: " + "; ".join(errors[:5]), None
    except (OSError, UnicodeError, RuntimeError) as e:
        return f"raw-storage inspection failed — sync paused: {e}", None
    try:
        _keep_local(root)
    except OSError as e:
        print(f"sync: could not keep .osk/ local to this device — {e}", file=sys.stderr)
    msg = _commit_message(root)
    ok, st, detail = vault_sync.commit_local(root, msg)
    if st != "ok":
        failed = f"Commit failed: {st} {detail}"
        return f"{paused}. {failed}" if paused else failed, None
    if not fetched:
        return f"{paused} (local commits only)" if paused else "ok", None
    _changed, st, detail = vault_sync.rebase_snapshot(root, fetched)
    if st == "conflict":
        return f"Pull conflict — manual intervention required: {detail}", None
    if st != "ok":
        return f"Pull failed: {st} {detail}", None
    if detail:
        print(f"sync: {detail}", file=sys.stderr)
    head = vault_sync.head_commit(root, 10)
    if not head:
        return "Push failed: cannot determine the commit SHA", None
    # Git filters, hooks or writers outside the mutation lock may have changed
    # the result. Check the exact commit that push_snapshot will send.
    try:
        if error := naming.portable_path_error(_tree(root, head)):
            return f"Remote sync paused — outgoing commit: {error}", None
    except (OSError, RuntimeError) as e:
        return f"Remote sync paused — cannot check outgoing filenames: {e}", None
    try:
        errors = _raw_boundary(root, head, base=fetched[0])
        if errors:
            return "raw-storage (outgoing commits) — push paused: " + "; ".join(errors[:5]), None
    except (OSError, UnicodeError, RuntimeError) as e:
        return f"raw-storage inspection failed — push paused: {e}", None
    return "ok", head


def _normal_priority() -> None:
    """Windows 예약 작업은 기본 우선순위 7(BELOW_NORMAL)로 띄우고, 자식 git도 그 등급을
    물려받는다. 보통 등급의 일이 CPU를 다 쓰면 이 등급은 몇 초에 한 번 굶주림 부스트로만
    돌아 git 한 번이 수십 초 걸린다 — 10초 timeout이 주기마다 터져 동기화가 멈추고, 그
    사이 쥔 mutation 잠금은 보통 등급의 쓰기를 붙잡는다(2026-10-12 실측: CPU 100%에서
    `rev-parse` 83초, 보통 등급이면 1~2초). 하는 일이 주기마다 git 몇 번이라 보통이 맞다."""
    if os.name != "nt":
        return
    import ctypes
    k32, me = ctypes.windll.kernel32, ctypes.c_void_p(-1)    # GetCurrentProcess()
    # ponytail: CPU 등급만 올린다 — 함께 낮게 물려받는 I/O(1)·메모리(2) 우선순위는 이
    # 기기(NVMe·여유 RAM)에서 무영향으로 실측됐다. 디스크·메모리 경합에서 굶으면 함께 올린다.
    if k32.GetPriorityClass(me) in (0x40, 0x4000):           # IDLE, BELOW_NORMAL
        if not k32.SetPriorityClass(me, 0x20):               # NORMAL — 자식 git도 따른다
            raise ctypes.WinError()


def _serve(root: Path) -> None:
    """Only the singleton owner schedules work. EOF ends this private worker."""
    sync_worker.check_parent(root)
    print(json.dumps({"ready": epoch.loaded()}), flush=True)
    for line in sys.stdin:
        if json.loads(line) != {"cycle": epoch.loaded()} or epoch.stale():
            raise SystemExit("Invalid or stale sync worker request")
        print(json.dumps({"status": once(root, report_errors=True)}), flush=True)


def main():
    root = Vault.open().root      # 여는 것이 배치 점검이다 — 같은 공간의 폴더가 둘이면 동기화하지 않고 멈춘다
    if sys.stderr is None:
        # 콘솔 없이 떴다(Windows 작업의 `pythonw.exe`) — 알림을 버리지 않고 기기 로컬 로그에
        # 남긴다. 추적 트리 밖이라 데몬 자신의 `git add -A`가 싣지 않는다.
        sys.stdout = sys.stderr = open(_lock_path(root, "osk-sync-daemon.log"), "a",
                                       encoding="utf-8", buffering=1)
    try:
        _normal_priority()
    except Exception as e:      # 못 올려도 동기화는 돈다 — 굶을 때 느릴 뿐이다.
        print(f"Failed to adjust process priority (continuing with inherited priority): {e}", file=sys.stderr)
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=900, help="seconds (default: 15 minutes)")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if os.environ.get("SYNC_ENABLED", "").lower() not in ("1", "true", "yes"):
        sys.exit("Sync disabled — set SYNC_ENABLED=1 to enable it explicitly (the template requires sync to "
                 "stay off if the key is missing)")
    # A service manager can signal the worker too (systemd does). Both finish the cycle in progress.
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    if a.worker:
        _serve(root)
        return
    lock = open(_lock_path(root), "w")
    try:
        lock_exclusive(lock, blocking=False)
    except OSError:
        sys.exit("sync_daemon is already running (singleton lock)")
    if a.once:
        try:
            print(once(root))
        except Exception as e:  # 루프와 같이 git이 답하지 못한 것을 traceback 없이 알린다.
            sys.exit(f"Sync failed: {e}")
        return
    # launchd keeps the service alive, but a Windows logon task will not
    # relaunch it on exit. Hold the singleton continuously on both systems.
    worker = None
    retried = False
    try:
        while not _stop:
            try:
                disk = epoch.on_disk()
                if worker and worker.revision != disk:
                    worker.close()
                    worker = None
                # Another branch can hold another engine. Let this process return to main first (`_once_locked`).
                if (worker is None and disk != epoch.loaded()
                        and vault_sync.current_branch(root) == vault_sync.SYNC_BRANCH):
                    worker = sync_worker.Replacement(Vault.open(root), disk)
                    print(f"Sync worker loaded engine {disk}", file=sys.stderr)
                if _stop:
                    break
                st = worker.cycle() if worker else once(root, report_errors=True)
                if not st.startswith("ok"):
                    print(f"Sync status: {st}", file=sys.stderr)
                # Finish the captured push before handing over. Do not wait
                # another interval for the new engine to confirm a first cycle.
                if not retried and epoch.on_disk() != disk:
                    retried = True
                    continue
            except Exception as e:
                if worker:
                    worker.close()
                    worker = None
                reason = "Failed" if isinstance(e, (BlockingIOError, PermissionError)) else "Remote sync paused"
                message = f"{reason} — cannot reload the sync engine ({e}). Retrying next cycle."
                _record(root, message)
                print(message, file=sys.stderr)
            retried = False
            for _ in range(a.interval):
                if _stop:
                    break
                time.sleep(1)
    finally:
        if worker:
            worker.close()


if __name__ == "__main__":
    main()
