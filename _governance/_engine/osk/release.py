"""osk.release — 정식 릴리스 선언 (정본 저장소 쪽).

구현 근거: 시행령 §10 6항·Mechanism §1-2 2항.
release.json은 릴리스 전 파일(자신 제외)의 경로→내용 해시 목록이다.
선언은 검사 후 비대화형으로 수행할 수 있다. 인스턴스 수용에 필요한
사용자 명시 승인은 osk.update의 변경집합 확인 관문에서 받는다.

선언의 전제 (전부 fail-closed):
1. **깨끗한 작업 트리** — 증빙은 커밋과 일치해야 한다.
2. **검증기 PASS** — 깨진 트리에서 선언하지 않는다.
3. **비밀값 스캔** — 릴리스 전 파일을 훑는다 (구 정식 릴리스 `secrets.py` 사본만 내용 해시로 면제).
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

from .core import now_iso
from . import publish
from .vault import Vault

ATTESTATION = "release.json"
VERSION_RE = r"^v\d+\.\d+\.\d+$"        # 릴리스·태그·updater 자동 탐색의 공통 계약


class ReleaseError(RuntimeError):
    """릴리스 중단 — 아무것도 쓰지 않는다."""


def _git(root: Path, *args: str, timeout: int = 60, env=None) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=timeout, env=env)
    # 파일·브랜치 이름은 그대로 보존하고, 진단 메시지만 대체 문자를 허용한다.
    r.stdout = r.stdout.decode("utf-8")
    r.stderr = r.stderr.decode("utf-8", "replace")
    return r


def tracked_files(root: Path) -> list[str]:
    """git 추적 파일 전수 — `-z`로 읽는다(비ASCII 경로, publish와 동일 이유)."""
    r = _git(root, "ls-files", "-z")
    if r.returncode != 0:
        raise ReleaseError(f"git ls-files failed: {r.stderr.strip()}")
    return sorted(x for x in r.stdout.split("\0") if x)


# 지원 mode는 정규 파일 하나뿐이다. 증빙은 **내용 해시만** 싣고 갱신·복구도
# mode를 실어 나르지 않으므로, `100755`를 받아들이면 실행 비트가 조용히 사라지고
# (updater의 원자 교체는 새 파일을 만든다) content가 같은 mode 변경은 아예
# 감지되지 않는다. 계약을 넓히는 대신 지원 범위를 좁혀 선언 단계에서 거부한다.
BLOB_MODES = ("100644",)


def tree_hashes(root: Path, ref: str = "HEAD") -> dict[str, str]:
    """그 **커밋 트리의 실제 object**를 읽어 경로→sha256. working tree를 읽지
    않는다 — guard가 clean을 본 시점과 해시를 뜨는 시점 사이에 외부 프로세스가
    파일을 바꾸면 증빙이 커밋과 어긋나 공식 태그가 즉시 self-invalid가 된다(TOCTOU).

    `git archive`가 아니라 `ls-tree`+`cat-file`을 쓴다 — archive는 export-ignore로
    파일을 빼고 export-subst로 bytes를 바꾸며 symlink를 파일로 세지 않으므로,
    '릴리스에 담긴 전 파일'이라는 증빙의 계약과 조용히 어긋난다. 비정규 mode
    (symlink·submodule)는 지원 범위 밖이므로 선언 단계에서 거부한다."""
    r = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "-z", ref],
                       capture_output=True, timeout=300)
    if r.returncode != 0:
        raise ReleaseError(
            f"git ls-tree failed ({ref}): {r.stderr.decode('utf-8', 'ignore')[-300:]}")
    entries = []
    for rec in r.stdout.split(b"\0"):
        if not rec.strip():
            continue
        meta, _, path = rec.partition(b"\t")
        mode, typ, oid = meta.decode().split()
        p = path.decode("utf-8", "surrogateescape")
        if typ != "blob" or mode not in BLOB_MODES:
            raise ReleaseError(
                f"Unsupported release entry (mode={mode} type={typ}): {p} — cannot declare the release "
                "because the attestation contract does not cover symlinks or submodules")
        entries.append((oid, p))
    if not entries:
        return {}
    # 한 프로세스로 전 blob을 읽는다: 응답은 `<oid> blob <size>\n<내용>\n`
    b = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"],
                       input=("\n".join(o for o, _ in entries) + "\n").encode(),
                       capture_output=True, timeout=300)
    if b.returncode != 0:
        raise ReleaseError(
            f"git cat-file failed: {b.stderr.decode('utf-8', 'ignore')[-300:]}")
    out: dict[str, str] = {}
    buf, pos = b.stdout, 0
    for oid, p in entries:
        nl = buf.index(b"\n", pos)
        head = buf[pos:nl].decode().split()
        if len(head) != 3 or head[1] != "blob":
            raise ReleaseError(f"Invalid cat-file response format: {head} ({p})")
        size = int(head[2])
        start = nl + 1
        out[p] = "sha256:" + hashlib.sha256(buf[start:start + size]).hexdigest()
        pos = start + size + 1          # 내용 뒤의 개행
    return out


def _git_show_bytes(root: Path, spec: str) -> bytes | None:
    """`git show <spec>`의 raw bytes — 없으면 None."""
    r = subprocess.run(["git", "-C", str(root), "show", spec],
                       capture_output=True, timeout=120)
    return r.stdout if r.returncode == 0 else None


def build_attestation(root: Path, version: str, ref: str = "HEAD") -> dict:
    """비준증빙 — **그 커밋 트리**의 전 파일(자신 제외)의 경로→sha256
    (Mechanism §1-2 2항). `ref`는 선언 전체가 공유하는 고정 스냅샷이다."""
    files = {k: v for k, v in tree_hashes(root, ref).items()
             if k != ATTESTATION}
    return {"version": version, "at": now_iso(), "files": files}


def guards(root: Path, base: str) -> list[str]:
    """선언의 전제를 **고정 커밋 스냅샷 `base`에서** 검사한다.

    비밀값 스캔과 검증기가 mutable working tree를 보면, `git status`가 clean을
    본 직후 외부 프로세스가 파일을 바꿔도 그 수정본이 PASS하고 증빙은 원래
    커밋을 증빙하는 어긋남이 생긴다("검증을 통과한 바로 그 릴리스"가 성립하지
    않는다). 그래서 `base`를 임시 detached worktree로 펼쳐 그 트리에서 검사한다."""
    errs = []
    r = _git(root, "status", "--porcelain", "-z")
    # release.json도 예외 없이 clean을 요구한다 — 작업 트리가 base와 같아야
    # 사용자가 보고 선언한 것과 실제로 증빙되는 것이 일치한다.
    dirty = [e for e in r.stdout.split("\0") if e.strip()]
    if dirty:
        errs.append("Working tree is not clean — the attestation must match the commit: "
                    f"{[d[3:] for d in dirty[:5]]}")
        return errs                     # 스냅샷 검사 전에 이미 전제가 깨졌다
    with tempfile.TemporaryDirectory(prefix="osk-rel-") as td:
        snap = Path(td) / "snap"
        w = _git(root, "worktree", "add", "--detach", "-q", str(snap), base,
                 timeout=300)
        if w.returncode != 0:
            return [f"Failed to create the release snapshot: {w.stderr.strip()[-300:]}"]
        try:
            items = [(snap / rel, rel) for rel in tracked_files(snap)]
            errs += publish.guard_secrets(items)
            errs += publish.validate_at(snap)
        finally:
            _git(root, "worktree", "remove", "--force", str(snap), timeout=120)
    return errs


def run(vault: Vault, version: str, apply: bool = False, root: Path | None = None) -> dict:
    root = root or vault.root
    # 정확히 vX.Y.Z만 — updater의 자동 탐색(같은 정규식)이 인정하는 형식이어야
    # 릴리스가 영영 후보에서 누락되지 않고, git이 거부하는 태그도 원천 차단된다.
    if not re.match(VERSION_RE, version):
        raise ReleaseError(f"Version must match the format vX.Y.Z exactly: {version}")
    r = _git(root, "tag", "-l", version)
    if r.stdout.strip():
        raise ReleaseError(f"Version already declared — versions are immutable: {version}")
    # 선언 전체가 **하나의 (브랜치, 커밋) identity**를 기준으로 돈다 — 전제
    # 검사·증빙·커밋·설치·태그가 모두 여기에 묶인다. 브랜치를 나중에 읽으면
    # 그 사이 외부가 `git switch` 했을 때 **다른 브랜치에 릴리스가 설치**된다.
    branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if not branch:
        raise ReleaseError("Cannot declare a release with a detached HEAD — a branch is required")
    base = _git(root, "rev-parse", "HEAD").stdout.strip()
    if not base:
        raise ReleaseError("Could not read HEAD — does the repository have any commits?")
    bref = _git(root, "rev-parse", f"refs/heads/{branch}").stdout.strip()
    if bref != base:
        raise ReleaseError(f"Branch {branch} does not match HEAD — cannot declare the release")
    errs = guards(root, base)
    if errs:
        raise ReleaseError("Release requirements not met — no release declared:\n  "
                           + "\n  ".join(errs))
    att = build_attestation(root, version, base)
    prev = None
    ap = root / ATTESTATION
    if ap.exists():
        try:
            prev = json.loads(ap.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = None
    # 직전 릴리스 대비 added/changed/**removed** — 삭제는 updater가 인스턴스까지
    # 전파하므로(§1-2 4항), 선언 전 변화 요약에서 빠지면 안 된다(P3). prev/new
    # key의 합집합으로 본다.
    added = changed = removed = None
    if prev and isinstance(prev.get("files"), dict):
        pf, nf = prev["files"], att["files"]
        added = sorted(k for k in nf if k not in pf)
        changed = sorted(k for k in nf if k in pf and pf[k] != nf[k])
        removed = sorted(k for k in pf if k not in nf)
    out = {"ok": True, "applied": False, "version": version,
           "files": len(att["files"]),
           "prev_version": prev.get("version") if prev else None,
           "added": added, "changed": changed, "removed": removed}
    if not apply:
        return out
    # 릴리스 커밋은 **working tree·index를 건드리지 않고** object로 만든다:
    # blob → 임시 index로 tree → commit-tree(-p base) → update-ref CAS.
    # 이렇게 하면 (a) 태그가 **검증한 정확한 SHA**에 붙고, (b) 그 사이 외부
    # 커밋이 들어오면 CAS가 실패해 아무것도 남지 않으며, (c) 선언과 무관한
    # 외부 수정·index를 애초에 만지지 않으므로 파괴할 것이 없다.
    att_bytes = (json.dumps(att, ensure_ascii=False, indent=1) + "\n").encode()
    installed = tagged = False
    try:
        blob = subprocess.run(["git", "-C", str(root), "hash-object", "-w",
                               "--stdin"], input=att_bytes,
                              capture_output=True, timeout=120)
        if blob.returncode != 0:
            raise ReleaseError(f"Failed to create the attestation blob: {blob.stderr.decode()[-200:]}")
        blob_sha = blob.stdout.decode().strip()
        with tempfile.TemporaryDirectory(prefix="osk-idx-") as td:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(td) / "index"))

            r = _git(root, "read-tree", base, env=env, timeout=120)
            if r.returncode != 0:
                raise ReleaseError(f"read-tree failed: {r.stderr.strip()[-200:]}")
            r = _git(root, "update-index", "--add", "--cacheinfo",
                     f"100644,{blob_sha},{ATTESTATION}", env=env, timeout=120)
            if r.returncode != 0:
                raise ReleaseError(f"update-index failed: {r.stderr.strip()[-200:]}")
            r = _git(root, "write-tree", env=env, timeout=120)
            if r.returncode != 0:
                raise ReleaseError(f"write-tree failed: {r.stderr.strip()[-200:]}")
            tree_sha = r.stdout.strip()
        r = _git(root, "commit-tree", tree_sha, "-p", base,
                 "-m", f"release: {version} — ratification attestation")
        if r.returncode != 0:
            raise ReleaseError(f"commit-tree failed: {r.stderr.strip()[-200:]}")
        new = r.stdout.strip()
        # **태그 전 전수 재대조** — 우리가 만든 커밋이지만, 구성 실수·object 이상을
        # 잡기 위해 커밋된 증빙 bytes와 트리를 다시 대조한다(기준은 커밋 안의 증빙).
        committed_att = _git_show_bytes(root, f"{new}:{ATTESTATION}")
        if committed_att is None:
            raise ReleaseError("The release commit does not include the attestation")
        if json.loads(committed_att.decode("utf-8")) != att:
            raise ReleaseError(
                "The committed attestation differs from the declared one — release declaration aborted "
                "(possible tampering)")
        committed_tree = tree_hashes(root, new)
        committed_tree.pop(ATTESTATION, None)
        want = json.loads(committed_att.decode("utf-8"))["files"]
        if committed_tree != want:
            diff = sorted(set(committed_tree) ^ set(want)) or [
                k for k in want if committed_tree.get(k) != want[k]]
            raise ReleaseError(
                "The commit tree differs from the attestation — release declaration aborted (possible "
                f"external changes): {diff[:5]}")
        # 설치 직전 HEAD가 여전히 선언을 시작한 그 브랜치인지 확인한다 —
        # 그 사이 외부가 `git switch` 했으면 다른 브랜치에 설치될 수 있다.
        now = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
        if now != branch:
            raise ReleaseError(
                f"Branch changed during declaration ({branch} → {now or 'detached'}) — aborted")
        # 브랜치 설치는 **CAS**다 — 그 사이 남이 커밋했으면 실패하고 아무것도
        # 남지 않는다(남의 커밋을 덮지도, 떨어뜨리지도 않는다).
        r = _git(root, "update-ref", f"refs/heads/{branch}", new, base)
        if r.returncode != 0:
            raise ReleaseError(
                "Branch update (CAS) failed — another commit was added during the release declaration: "
                f"{r.stderr.strip()[-200:]}")
        installed = True
        # 태그도 **CAS**로 만든다: 빈 old-value는 "그 ref가 없을 때만"이다.
        # `git tag`는 이 소유권 검사가 없어, 그 사이 남이 같은 이름을 만들면
        # 실패 후 rollback이 **남의 태그를 지울** 수 있다.
        r = _git(root, "update-ref", f"refs/tags/{version}", new, "")
        if r.returncode != 0:
            raise ReleaseError(
                "Tag creation (CAS) failed — a tag with this name was created during the release "
                f"declaration: {r.stderr.strip()[-200:]}")
        tagged = True
    except (subprocess.SubprocessError, ReleaseError, OSError, ValueError) as e:
        why = []
        if tagged:                      # 우리가 만든 태그일 때만 지운다(CAS)
            rt = _git(root, "update-ref", "-d", f"refs/tags/{version}", new)
            if rt.returncode != 0:
                why.append(f"Failed to remove the newly created tag: {rt.stderr.strip()[-160:]}")
        if installed:                   # 설치까지 갔으면 CAS로 되돌린다
            rb = _git(root, "update-ref", f"refs/heads/{branch}", base, new)
            if rb.returncode != 0:
                why.append(f"Failed to restore the previous branch tip: {rb.stderr.strip()[-160:]}")
        state = ("restored the state before the release declaration" if not why
                 else f"**rollback failed — manual check required** ({'; '.join(why)})")
        raise ReleaseError(f"Release declaration failed — {state}: {e}")
    out.update(applied=True, tagged=version, commit=new)
    # 작업 트리·색인은 **건드리지 않는다.** 릴리스는 커밋과 태그로 이미 원자적으로
    # 성립했고, 그 뒤의 자동 동기화는 "확인 → 쓰기" 사이의 창을 없앨 수단이 없다
    # (git에는 작업 트리 CAS가 없고, 외부 git 명령에는 잠금도 통하지 않는다).
    # 확인을 아무리 앞당겨도 그 사이 `git switch`나 외부 수정이 끼어들면 우리가
    # 그것을 덮게 되므로, **강제할 수 없는 보장을 강제한 척하지 않고** 맞추는 일은
    # 사용자에게 남긴다(명령을 보고에 싣는다).
    out["worktree_sync"] = ("Working tree sync skipped — the release commit and tag are in place. To sync "
                            f"the working tree, run git checkout {version} -- {ATTESTATION}")
    return out


def main(argv=None):
    vault = Vault.open()
    ap = argparse.ArgumentParser(
        prog="osk-release",
        description=("Declare an official release — report only by default. Use --apply to declare the release, "
                     "including in non-interactive mode."))
    ap.add_argument("--version", required=True, help="vX.Y.Z")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    try:
        rep = run(vault, a.version, a.apply)
    except ReleaseError as e:
        sys.exit(f"[Aborted] {e}")
    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
