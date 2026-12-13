#!/usr/bin/env python3
"""Bootstrap script for recovering update transactions — **independent** of the engine.

Basis: Mechanism §1-2(7) (restore incomplete transactions from their pre-update state).

Why a separate script? An update replaces the engine itself (`osk/*.py`). If the
process stops midway, only some engine files may have been replaced. Importing
`osk.update` may then fail before recovery can start. This script uses only
the standard library and does not import the osk package, so it can still run
even when the engine cannot load.

Usage:
    python3 _governance/_engine/scripts/recover.py [--root <vault>] [--apply]

The default is **report-only**. Use `--apply` to roll back. If the transaction
has already committed (`done(txn)` in the journal), recovery clears only the
remaining markers and leaves the updated files intact (roll-forward). If the
backup is missing or corrupted, recovery stops without deleting anything (fail-closed).
"""
from __future__ import annotations
import argparse, errno, hashlib, json, os, shutil, stat, subprocess, sys, tempfile
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
    _WINDOWS = False
except ModuleNotFoundError:          # Windows
    import msvcrt
    _WINDOWS = True

# 아래 잠금·fsync·경로 규율은 엔진(osk/_portalock.py·osk/core.py·osk/update_txn.py·osk/daemon_control.py)과 **의도적으로
# 중복**된다. 이 스크립트의 존재 이유가 "엔진이 반쯤 교체돼 import가 깨져도 복구가
# 성립한다"이므로, 엔진을 import해 규율을 공유할 수 없다.


def _lock(f) -> None:
    if not _WINDOWS:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)


def _unlock(f) -> None:
    if not _WINDOWS:
        fcntl.flock(f, fcntl.LOCK_UN)
    else:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _lock_path(root: Path, name: str) -> Path:
    """sync_daemon._lock_path와 같은 자리 — 추적 트리 밖."""
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse",
                            "--git-common-dir"], capture_output=True,
                           text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            d = Path(r.stdout.strip())
            if not d.is_absolute():
                d = root / d
            if d.is_dir():
                return d / name
    except Exception:  # noqa: BLE001 — 격리: git에 묻지 못하면 아래의 대체 자리를 쓴다
        pass
    key = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"{name.rsplit('.', 1)[0]}-{key}.lock"


@contextmanager
def _exclusive(path: Path, busy: str):
    f = open(path, "w")
    ok = False
    try:
        try:
            _lock(f)
            ok = True
        except OSError:
            raise RuntimeError(busy)
        yield
    finally:
        if ok:
            _unlock(f)
        f.close()


def _fsync_dir(d: Path) -> None:
    """엔진의 osk.core.fsync_dir와 같은 정책 — 디렉터리 fsync 개념이 없는
    파일시스템만 예외로 넘기고 그 밖의 오류는 올린다. Windows는 의도된 no-op이다
    (디렉터리를 열 수 없고, NTFS 메타데이터 저널이 엔트리 일관성을 맡는다)."""
    if _WINDOWS:
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
    except FileNotFoundError:
        return
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.ENOTSUP, errno.EACCES, errno.EPERM):
            return
        raise
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(fd)


def _mkdirs_durable(d: Path) -> None:
    """없는 조상을 만들고 **만든 각 디렉터리의 부모**를 fsync한다."""
    missing = []
    p = d
    while not p.exists():
        missing.append(p)
        if p.parent == p:
            break
        p = p.parent
    for q in reversed(missing):
        q.mkdir(exist_ok=True)
        _fsync_dir(q.parent)


def _fsync_file(p: Path) -> None:
    """파일 메타데이터 내구화 — chmod 결과가 유실되지 않게 한다.

    엔진의 `osk.update_txn._fsync_file`과 같은 정책이다: 핸들을 **쓰기 가능**으로
    연다(Windows CRT는 읽기 전용 핸들에 `_commit`을 허용하지 않아 `O_RDONLY`면
    `EBADF`가 나고, 그 오류가 복구 자체를 첫 파일에서 중단시킨다). 핸들을 못
    얻으면 조용히 넘긴다 — 복구를 못 끝내는 것보다 낫다."""
    try:
        fd = os.open(str(p), os.O_RDWR)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF,
                           errno.EACCES):
            raise
    finally:
        os.close(fd)


def _fsync_journal_home(root: Path) -> None:
    """갱신 저널의 디렉터리 엔트리를 ROOT까지 내구화 — osk.update와 같은 규율."""
    d = next((root / name / "Workbench/_ledger" for name in ("00_Scope", "= Scope", "Scope")
              if (root / name / "Workbench/_ledger/update.jsonl").is_file()), root)
    root_real = Path(os.path.realpath(root))
    while True:
        _fsync_dir(d)
        if Path(os.path.realpath(d)) == root_real or d.parent == d:
            break
        d = d.parent


def _rmtree_checked(d: Path) -> None:
    """정리도 상태 전이의 일부다 — 성공을 확인하고, 남으면 fail-closed."""
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    if d.exists():
        raise RuntimeError(f"Could not clean up the transaction directory — manual intervention required: {d}")
    _fsync_dir(d.parent)


def _sha256(p: Path) -> str:
    return "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()


def _write_atomic(dst: Path, data: bytes) -> None:
    """원자 교체. `mkstemp`는 0600으로 만들므로 **기존 권한을 보존**한다 —
    보존하지 않으면 갱신이 0644 프레임워크 파일을 0600으로 바꿔 다른 계정의
    서비스가 읽지 못하고, rollback도 원래 권한을 되돌리지 못한다."""
    _mkdirs_durable(dst.parent)
    try:
        mode = stat.S_IMODE(dst.stat().st_mode)
    except OSError:
        mode = 0o644                # 새 파일 — 프레임워크의 기본 권한
    fd, tmp = tempfile.mkstemp(dir=str(dst.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            # mode를 **fsync 앞에서** 확정한다 — 뒤에 chmod하면 그 메타데이터가
            # 내구화되지 않아, 내용은 신판인데 권한만 mkstemp의 0600으로 남는
            # 창이 생긴다(부모 디렉터리 fsync는 rename 엔트리의 내구성이지
            # 파일 mode의 내구성이 아니다). 한 번의 fsync가 둘 다 내구화한다.
            try:
                os.fchmod(f.fileno(), mode)
            except (AttributeError, OSError):    # Windows 등 — 경로로 대체
                os.chmod(tmp, mode)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
        _fsync_dir(dst.parent)          # rename 자체의 내구성 (전원 차단 대비)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _canon_rel(root: Path, rel: str) -> str | None:
    """osk.update._canon_rel과 같은 규율 — 탈출·`..`/`.`·symlink 재지정 거부."""
    p = Path(rel)
    if not p.parts or p.is_absolute() or any(s in ("..", ".") for s in p.parts):
        return None
    try:
        broot = Path(os.path.realpath(root))
        real = Path(os.path.realpath(root / p))
        if real == broot:
            return None
        canon = real.relative_to(broot).as_posix()
    except (ValueError, OSError):
        return None
    return canon if canon == p.as_posix() else None


def _journal_done(root: Path, txn: str) -> bool:
    # Recovery must not import a possibly half-replaced engine. Read the original
    # journal at any supported physical root; transaction ids are unique.
    journals = [root / name / "Workbench/_ledger/update.jsonl"
                for name in ("00_Scope", "= Scope", "Scope")]
    lines = (line for j in journals if j.is_file()
             for line in j.read_text(encoding="utf-8", errors="ignore").split("\n"))
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue          # 손상 행은 이 판정에서 건너뛴다(보수적으로 미커밋)
        if isinstance(r, dict) and r.get("kind") == "done" and r.get("txn") == txn:
            return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="osk-recover", description=__doc__)
    ap.add_argument("--root", help="Path to the vault root (default: three levels above the directory containing this script)")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else\
        Path(__file__).resolve().parent.parent.parent.parent
    if not a.apply:
        return _report(root)
    # 복구도 working tree를 바꾼다 — update·데몬과 같은 잠금 순서
    # (싱글턴 → mutation)로 상호배제한다. 크래시 뒤 service manager가 구 데몬을
    # 되살린 환경에서도 데몬이 half-applied를 커밋하지 못하게 한다.
    try:
        with _exclusive(_lock_path(root, "osk-sync.lock"),
                        "The sync daemon is running — stop it before starting recovery"),\
                _exclusive(_lock_path(root, "osk-mutation.lock"),
                           "Another update or recovery is in progress — retry shortly"):
            return _recover(root)
    except RuntimeError as e:
        print(f"[Aborted] {e}", file=sys.stderr)
        return 2


def _report(root: Path) -> int:
    """보고 전용 — 쓰지 않으므로 잠금 없이 현재 상태만 낸다."""
    return _recover(root, report_only=True)


def _recover(root: Path, report_only: bool = False) -> int:
    txn_dir = root / ".osk" / "txn"
    manifest = txn_dir / "manifest.json"
    if not manifest.is_file():
        print(json.dumps({"pending": False, "root": str(root)},
                         ensure_ascii=False))
        return 0
    try:
        man = json.loads(manifest.read_text(encoding="utf-8"))
        txn, entries = man["txn"], man["entries"]
    except (OSError, ValueError, KeyError) as e:
        print("[Aborted] Transaction manifest corrupted — manual intervention required (transaction data "
              f"preserved at {txn_dir}): {e}",
              file=sys.stderr)
        return 2

    committed = _journal_done(root, txn)
    plan = []
    for e in entries:
        cp = _canon_rel(root, str(e.get("rel", "")))
        if cp is None:
            print("[Aborted] Recovery path failed the confinement or identity check — manual intervention "
                  f"required (transaction data preserved at {txn_dir}): {e.get('rel')}", file=sys.stderr)
            return 2
        plan.append((cp, bool(e.get("existed")), str(e.get("backup")),
                     e.get("hash"), e.get("mode")))
    rep = {"pending": True, "txn": txn, "version": man.get("version"),
           "committed": committed,
           "action": "roll-forward" if committed else "rollback",
           "files": [c for c, *_ in plan], "applied": False}
    if report_only:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    if committed:                     # 파일은 새 판이 정답 — 표식만 정리
        # 직전 실행이 저널 홈 내구화 전에 죽었을 수 있다 — 재시도 후 정리한다
        _fsync_journal_home(root)
        _rmtree_checked(txn_dir)
        rep["applied"] = True
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    for cp, existed, key, h, _m in plan:  # 사전 검증 후 되돌린다(fail-closed)
        bp = txn_dir / "backup" / key
        if existed and (not bp.is_file() or (h and _sha256(bp) != h)):
            print("[Aborted] Backup missing or corrupted — cannot recover. Manual intervention required "
                  f"(transaction data preserved at {txn_dir}): {cp}", file=sys.stderr)
            return 2
    for cp, existed, key, _h, mode in plan:
        p = root / cp
        try:
            if existed:
                _write_atomic(p, (txn_dir / "backup" / key).read_bytes())
                if mode is not None:      # pre-image의 권한까지 복원한다
                    os.chmod(p, int(mode))
                    _fsync_file(p)        # 권한 변경도 내구화한다
            else:
                p.unlink(missing_ok=True)
                _fsync_dir(p.parent)  # 삭제 엔트리 내구화
        except OSError as e:
            print(f"[Aborted] Recovery failed — backup preserved at {txn_dir}: {cp} {e}",
                  file=sys.stderr)
            return 2
    # 이 트랜잭션이 만든 디렉터리 중 **비어 있는 것만** 깊은 순서로 되돌린다
    for rel in sorted(man.get("dirs") or [], key=lambda s: -str(s).count("/")):
        cp = _canon_rel(root, str(rel))
        if cp is None:
            print("[Aborted] Recovery target directory failed the confinement or identity check — manual "
                  f"intervention required (transaction data preserved at {txn_dir}): {rel}", file=sys.stderr)
            return 2
        d = root / cp
        try:
            d.rmdir()
        except OSError as ex:
            # 허용: 이미 없음(ENOENT) · 사용자 파일로 비어 있지 않음(ENOTEMPTY)
            if ex.errno in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                continue
            print(f"[Aborted] Directory recovery failed — backup preserved at {txn_dir}: {cp} {ex}",
                  file=sys.stderr)
            return 2
        _fsync_dir(d.parent)
    _rmtree_checked(txn_dir)
    rep["applied"] = True
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
