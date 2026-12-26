"""_engine/vault_sync.py — 데몬이 구동하는 git 동기화 헬퍼(이벤트 구동).

git은 서브프로세스 + 하드 타임아웃으로 격리하고, 요청 서빙 경로를 절대 블록하지 않게
호출부(sync_daemon)에서 스케줄한다. Obsidian 그래프의 배율만 다른 충돌은 로컬 값을
보존하고, 기기 로컬 설정(`.osk/`)만의 충돌은 추적만 풀며, rebase가 덮거나 지운 이 기기의
`.osk/` 파일은 되돌린다. 같은 허브에 새 노트 링크만 각각 추가했으면 둘 다 남긴다.
그 밖의 충돌은 원복(rebase --abort)·보고한다 — 사용자 데이터 임의 선택 금지.

동기화 대상은 `SYNC_BRANCH`(=main) **고정**이다. 원격 연산은 전부 `origin main`을
명시하며, HEAD가 다른 곳에 있으면 `ensure_branch`가 안전할 때만 되돌린다.
운용 문서는 public-docs/SETUP.md.

git 환경은 `LC_ALL=C`(영어 메시지 고정 → 출력 분류 안정화) + `GIT_TERMINAL_PROMPT=0`
(자격증명 프롬프트로 매달리지 않게)로 고정한다.

각 함수는 (ok_or_changed: bool, status: str, detail: str)를 반환한다.
status ∈ {"ok","conflict","rejected","error"}.
"""
import json
import math
import os
import stat
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

from osk import contract, core, graph, naming, nodefile, placement, prose
from osk.vault import Vault

_GIT_ENV = {**os.environ, "LC_ALL": "C", "LANG": "C", "GIT_TERMINAL_PROMPT": "0",
            "GIT_EDITOR": "true"}  # 자동 해결 뒤 rebase --continue도 비대화식이다.

# CREATE_NO_WINDOW: 데몬이 pythonw(콘솔 없음)로 돌 때, 콘솔 서브시스템인 git.exe를 spawn하면
# Windows가 매번 새 콘솔 창을 할당한다. sync 1회가 git을 여러 번 호출하므로 검은 콘솔이
# 여러 개 깜빡인다 → 무창 플래그로 억제. POSIX에선 0(무영향).
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def run_git(vault_root, args, timeout, *, text=True, input_bytes=None):
    """git은 기기의 코드페이지와 무관하게 경로를 UTF-8로 낸다. 기본 인코딩으로 읽으면 CP949에서 한글 이름을
    풀지 못해 `stdout`이 None이 되고, 미병합 노트가 "충돌 없음"으로 읽혀 충돌 표지가 커밋된다.

    `stdout`은 승인한 원격 주소와 견주므로 UTF-8이 아닌 바이트도 구별되게 남긴다. `stderr`는 진단용이다."""
    r = subprocess.run(
        ["git", "-C", str(vault_root), *args],
        capture_output=True, timeout=timeout, env=_GIT_ENV, input=input_bytes,
        creationflags=_NO_WINDOW,
    )
    if text:
        r.stdout, r.stderr = r.stdout.decode("utf-8", "surrogateescape"), r.stderr.decode("utf-8", "replace")
    return r


def is_git_repo(vault_root, timeout=10) -> bool:
    """vault_root가 저장소 **루트**일 때만 참. `--is-inside-work-tree`는 하위
    디렉터리도 통과시켜, OSK_VAULT_ROOT를 잘못 잡으면 상위 저장소 전체를
    커밋·push하게 된다.

    거짓은 git이 "저장소가 아니다"라고 답했거나, 답한 최상위가 vault_root가 아닐
    때뿐이다. timeout·git 실패는 답이 아니므로 그대로 올린다 — 거짓으로 접으면 굶은
    데몬의 timeout이 매 주기 "git 저장소 아님"으로 둔갑해 원인이 가려진다(2026-10-12 실측)."""
    r = run_git(vault_root, ["rev-parse", "--show-toplevel"], timeout)
    if r.returncode != 0:
        if "not a git repository" in r.stderr:
            return False
        raise RuntimeError(f"Failed to check the Git repository: {r.stderr.strip()[-600:]}")
    # APFS에서는 같은 폴더도 Git과 호출자가 한글을 다르게 조합해 적을 수 있다.
    top = r.stdout.removesuffix("\n")
    return bool(top) and os.path.samefile(top, vault_root)


# setup이 확인한 전송 대상 — 데몬은 origin의 fetch 주소와 모든 push 대상이 이것과 같을 때만 보낸다.
# 파일이 없으면 보내지 않는다. setup이 적고, 손으로 등록한 데몬은 사람이 둔다(SETUP '동기화 데몬').
TARGETS = os.path.join(".osk", "sync-targets.json")


def remote_targets(vault_root, timeout=10):
    """(`origin`의 fetch 주소 또는 None, push 대상들). push 대상은 `pushurl`·`pushInsteadOf`를 푼
    실제 전송 자리다 — fetch 주소만 보면 다른 곳으로 가는 push를 놓친다."""
    url = origin_url(vault_root, timeout)
    if not url:
        return None, []
    r = run_git(vault_root, ["remote", "get-url", "--push", "--all", "origin"], timeout)
    if r.returncode != 0:
        raise RuntimeError(f"Failed to read the Git remote configuration: {r.stderr.strip()[-600:]}")
    pushes = r.stdout.splitlines()
    if not pushes or any(not u or u != u.strip() for u in pushes):
        raise RuntimeError("Could not identify every Git push destination for origin")
    return url, pushes


def approved_targets(vault_root):
    """setup이 적은 전송 대상(dict). 없거나 깨졌으면 {} — 승인된 대상이 없다."""
    try:
        with open(os.path.join(str(vault_root), TARGETS), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def targets_match(approved, url, pushes) -> bool:
    """적힌 대상이 지금의 fetch 주소·push 대상과 같은가. 기록이 없으면(빈 dict) 원격이 없어도 다르다 —
    '보낼 곳 없음'도 setup이 적어야 하는 결정이다."""
    saved = approved.get("push")
    return ("origin" in approved and approved["origin"] == url
            and isinstance(saved, list) and all(isinstance(u, str) for u in saved)
            and sorted(saved) == sorted(pushes))


def origin_url(vault_root, timeout=10):
    """`origin`의 fetch 주소, 없으면 None. 데몬에게 원격은 `origin`뿐이다 — 다른 이름의 원격만
    있으면 원격이 없는 것이다. is_git_repo와 같이 판독 실패는 "원격 없음"으로 접지 않는다."""
    r = run_git(vault_root, ["remote", "get-url", "origin"], timeout)
    if r.returncode != 0:
        if "no such remote" in r.stderr.lower():
            return None
        raise RuntimeError(f"Failed to read the Git remote configuration: {r.stderr.strip()[-600:]}")
    lines = r.stdout.splitlines()
    if len(lines) != 1 or not lines[0] or lines[0] != lines[0].strip():
        raise RuntimeError("Could not identify the Git fetch destination for origin")
    return lines[0]


def head_commit(vault_root, timeout):
    r = run_git(vault_root, ["rev-parse", "HEAD"], timeout)
    return r.stdout.strip() if r.returncode == 0 else None


# 동기화 대상 브랜치는 **고정**이다. 데몬이 HEAD를 따라가면, 어떤 세션이
# 잠깐 다른 브랜치를 checkout해 둔 사이에 그 브랜치가 vault의 정본인 것처럼
# 커밋·push된다 — 정본이 조용히 갈라지는 경로다.
SYNC_BRANCH = "main"


def current_branch(vault_root, timeout=10):
    """현재 브랜치명. detached HEAD면 None."""
    r = run_git(vault_root, ["symbolic-ref", "--quiet", "--short", "HEAD"], timeout)
    if r.returncode not in (0, 1):       # 1만 정상 detached HEAD다
        raise RuntimeError(f"Failed to determine the current Git branch: {r.stderr.strip()[-600:]}")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _tracked_dirty(vault_root, timeout):
    """**추적 파일**의 수정·스테이징만 본다. 미추적 파일은 더러움으로 치지 않는다 —
    vault에서 미추적 파일은 대개 새로 생긴 노드이고, checkout은 그것을 그대로
    데리고 넘어가므로 main에서 커밋되는 것이 옳다. 반대로 추적 파일의 수정은
    누군가 그 브랜치에서 진행 중인 작업일 수 있어 옮기면 안 된다."""
    r = run_git(vault_root, ["status", "--porcelain", "-z"], timeout)
    if r.returncode != 0:
        raise RuntimeError(f"git status failed: {r.stderr.strip()[-600:]}")
    return any(e[:2] != "??" for e in r.stdout.split("\0") if e.strip())


def ensure_branch(vault_root, branch=SYNC_BRANCH, timeout=30):
    """동기화 전에 HEAD를 `branch`로 맞춘다 — 여기서 실패하면 동기화하지 않는다.

    이미 그 브랜치면 아무것도 하지 않는다. 다른 브랜치·detached라면 **추적
    파일이 수정돼 있지 않을 때만** 전환한다. 수정돼 있으면 전환하지 않고
    거부한다 — 배경 데몬이 남의 진행 중 작업을 다른 브랜치로 끌고 가거나
    stash로 감추는 것은 사용자 데이터에 대한 파괴적 자동 조치다(이 모듈의
    기본 원칙). 미추적 파일은 새 노드이므로 함께 넘어가는 것이 옳다."""
    try:
        pending = in_progress(vault_root, timeout)
        if pending:
            return (False, "error", f"Sync skipped — pending Git operation or conflict: {pending} (manual "
                                    "intervention required)")
        cur = current_branch(vault_root, timeout)
        if cur == branch:
            return (False, "ok", "")
        where = f"'{cur}'" if cur else "detached HEAD"
        if _tracked_dirty(vault_root, timeout):
            return (False, "error",
                    f"Current checkout: {where}. Tracked files have local changes, so the daemon did not "
                    f"switch to {branch}. These changes may be work in progress and will be left in place. "
                    f"Sync skipped because the daemon syncs only {branch}.")
        v = run_git(vault_root, ["rev-parse", "--verify", "--quiet", branch], timeout)
        if v.returncode != 0:
            return (False, "error", f"No local {branch} branch — sync skipped")
        c = run_git(vault_root, ["checkout", branch], timeout)
        if c.returncode != 0:
            return (False, "error",
                    f"Failed to switch to branch {branch}: " + (c.stdout + c.stderr).strip()[-600:])
        return (True, "ok", f"Switched branches: {where} → {branch}")
    except subprocess.TimeoutExpired:
        return (False, "error", f"Git branch check timed out after {timeout}s")
    except Exception as e:  # noqa: BLE001 — 격리: 동기화의 한 걸음 — 어떤 실패든 오류로 돌려주고 다음 주기가 다시 한다
        return (False, "error", repr(e))


def in_progress(vault_root, timeout):
    """사용자가 끝내야 할 git 작업. worktree별 git 디렉터리와 미병합 index를 본다.
    충돌을 이미 stage했어도 작업 표식이 남아 있으면 데몬이 대신 완료하지 않는다."""
    r = run_git(vault_root, ["rev-parse", "--absolute-git-dir"], timeout)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"Failed to check for Git operations in progress: {r.stderr.strip()[-600:]}")
    for name in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD",
                 "REVERT_HEAD", "sequencer", "BISECT_START"):
        if os.path.exists(os.path.join(r.stdout.strip(), name)):
            return name
    r = run_git(vault_root, ["ls-files", "--unmerged", "-z"], timeout)
    if r.returncode != 0:
        raise RuntimeError(f"Failed to check the Git index for unmerged entries: {r.stderr.strip()[-600:]}")
    return "Unmerged entries in the index" if r.stdout else None


def _in_rebase(vault_root, timeout) -> bool:
    return in_progress(vault_root, timeout) in ("rebase-merge", "rebase-apply")


def _same_entry(root, source, target):
    """Confirm both spellings reach one entry, without following a link through a parent.

    Compare every parent too: hard links in two separate folders share an inode.
    Two names inside one folder both appear in the raw listing, so the caller
    has already told them apart. The entry itself can be a link or a hard link.
    """
    a = b = root
    names = list(zip(source.split("/"), target.split("/"), strict=True))
    for i, (x, y) in enumerate(names, 1):
        a, b = os.path.join(a, x), os.path.join(b, y)
        one, two = os.lstat(a), os.lstat(b)
        if not os.path.samestat(one, two) or (i < len(names) and not stat.S_ISDIR(one.st_mode)):
            return False
    return True


def _indexed_parent(name, parents):
    """Keep the longest existing Git prefix. Newly created components retain their spelling."""
    parent = name
    while "/" in parent:
        parent = parent.rsplit("/", 1)[0]
        exact = parents.get(naming.nfc(parent))
        if exact is not None:
            return exact + name[len(parent):]
    return name


def precomposed_paths(vault_root, timeout=30) -> tuple[set[str], set[str]]:
    """Return (Git projections to omit, new paths to add with their indexed parent).

    An NFC listing on macOS can hide the original spelling of *any* directory
    component. Never accept two independent entries or rename a tracked path.
    Preflight and offline commits must make the same decision.

    An older engine could commit a new note under the NFC spelling while offline,
    so the index can already hold one folder under both names. Local commits go on.
    The preflight's portable-name check keeps that tree from being sent.
    """
    if sys.platform != "darwin":
        return set(), set()

    def paths(*args):
        result = run_git(vault_root, list(args), timeout, text=False)
        if result.returncode:
            raise RuntimeError("Cannot check Git filename spellings")
        return {os.fsdecode(p) for p in result.stdout.split(b"\0") if p}

    tracked = paths("ls-files", "-z", "--cached")
    files, parents = {}, {}
    for name in sorted(tracked):
        if name.partition("/")[0].casefold() == ".osk":
            continue
        alias = naming.nfc(name)
        if alias == name:
            continue
        # Include non-note siblings too. Git may project a whole directory.
        if not name.endswith(".md") and name.rpartition("/")[0] == alias.rpartition("/")[0]:
            continue
        if alias in tracked or alias in files:
            raise RuntimeError(f"Note paths collide in the Git index: {name!r}, {files.get(alias, alias)!r}")
        files[alias] = name
        parent = name.rpartition("/")[0]
        while parent and naming.nfc(parent) != parent:
            parents.setdefault(naming.nfc(parent), parent)
            parent = parent.rpartition("/")[0]

    others = ("ls-files", "-z", "--others", "--exclude-standard")
    visible = paths(*others)
    if not visible:
        return set(), set()
    raw = {}
    for name in paths("-c", "core.precomposeunicode=false", *others):
        key = naming.nfc(name)
        if key in visible and raw.setdefault(key, name) != name:
            raise RuntimeError(f"Note paths collide in the working tree: {name!r}, {raw[key]!r}")
    # Even in a brand-new directory, an NFD .gitignore rule may apply only
    # to the raw name. Do not let Git add the composed projection instead.
    missing = visible - files.keys() - raw.keys()
    ignored = {}
    if missing:
        for name in paths("-c", "core.precomposeunicode=false", *others, "--ignored"):
            key = naming.nfc(name)
            if key in missing:
                ignored[key] = name
    projected = {p for p in visible if p in files or p in ignored or _indexed_parent(p, parents) != p}
    additions = set()
    for alias in projected:
        if alias.endswith("/"):
            continue        # A nested repository: Git lists none of its files, so there is nothing to add.
        original = raw.get(alias)
        if alias in files:
            target = files[alias]
            # A different raw filename is a real replacement, not an alias.
            if original is not None and original.rsplit("/", 1)[-1] != target.rsplit("/", 1)[-1]:
                raise RuntimeError(f"Note paths collide in the working tree: {target!r}, {alias!r}")
        elif alias in ignored:
            target = ignored[alias]
        else:
            if original is None:
                raise RuntimeError(f"Cannot verify the untracked file: {alias!r}")
            target = _indexed_parent(original, parents)
            additions.add(target)
        if not _same_entry(vault_root, alias, target):
            raise RuntimeError(f"Note paths collide in the working tree: {target!r}, {alias!r}")
    return projected, additions


def _stage(root, timeout):
    omit, additions = precomposed_paths(root, timeout)
    if not omit:
        return run_git(root, ["add", "-A"], timeout), False

    def add(options, names):
        # NUL-delimited pathspecs keep metacharacters literal and avoid ARG_MAX.
        data = b"".join(os.fsencode(name) + b"\0" for name in names)
        return run_git(root, [*options, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
                       timeout, input_bytes=data)

    if additions:
        result = add(["-c", "core.precomposeunicode=false", "--literal-pathspecs"], sorted(additions))
        if result.returncode:
            return result, True
    return add([], [".", *(f":(exclude,literal){p}" for p in sorted(omit))]), True


def commit_local(vault_root, message, timeout=60):
    """add -A → commit(변경 없으면 'nothing to commit'을 ok로 처리). push는 하지 않는다.
    pull 전에 로컬을 먼저 commit해 두면 autostash 없이 rebase가 깔끔히 처리한다.
    진행 중 git 작업에서는 커밋을 거부한다 — add -A가 충돌을 해결한 것으로 만든다."""
    try:
        pending = in_progress(vault_root, timeout)
        if pending:
            return (False, "error",
                    f"Commit skipped — pending Git operation or conflict: {pending} (manual intervention required)")
        # Keep the original index spelling. Excluding its NFC projection
        # still stages edits to the tracked NFD path and all other changes.
        added, aliases = _stage(vault_root, timeout)
        if added.returncode != 0:
            return (False, "error", (added.stdout + added.stderr).strip()[-600:])
        # Otherwise an idle cycle reports "nothing added ... untracked files present".
        options = ["--untracked-files=no"] if aliases else []
        c = run_git(vault_root, ["commit", *options, "-m", message], timeout)
        if c.returncode != 0 and "nothing to commit" not in (c.stdout + c.stderr).lower():
            return (False, "error", (c.stdout + c.stderr).strip()[-600:])
        return (True, "ok", "")
    except subprocess.TimeoutExpired:
        return (False, "error", f"git commit timeout ({timeout}s)")
    except Exception as e:  # noqa: BLE001 — 격리: 동기화의 한 걸음 — 어떤 실패든 오류로 돌려주고 다음 주기가 다시 한다
        return (False, "error", repr(e))


def _resolve_graph_scale(vault_root, timeout):
    """유일한 충돌이 graph.json이고 양쪽 설정이 scale 외에는 같을 때만 해결한다.

    rebase의 stage 3(theirs)가 재적용 중인 **로컬 커밋**이다. JSON을 재작성하지
    않고 그 blob 그대로 고른다. 검색식·색상 등 다른 설정, 추가/삭제·형식 변경,
    노트와의 혼합 충돌은 여기서 결정하지 않는다.
    """
    path = ".obsidian/graph.json"
    r = run_git(vault_root, ["ls-files", "--unmerged", "-z"], timeout)
    if r.returncode != 0:
        return False
    entries = [entry.split("\t", 1) for entry in r.stdout.split("\0") if entry]
    if len(entries) != 3 or any(len(e) != 2 or e[1] != path for e in entries):
        return False
    stages = [entry[0].split() for entry in entries]
    if (any(len(s) != 3 or s[0] != "100644" for s in stages)
            or {s[2] for s in stages} != {"1", "2", "3"}):
        return False

    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return obj

    settings = []
    for stage in (2, 3):
        blob = run_git(vault_root, ["show", f":{stage}:{path}"], timeout, text=False)
        if blob.returncode != 0:
            return False
        try:
            # blob은 UTF-8이다. OS 기본 디코더·개행 변환을 피하고, 해석 실패도 원복한다.
            obj = json.loads(blob.stdout.decode("utf-8"), object_pairs_hook=unique_object)
            if not isinstance(obj, dict):
                return False
            scale = obj.pop("scale", None)
            if type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
                return False
            # JSON의 bool과 number도 구별한다(True == 1에 기대지 않는다).
            settings.append(json.dumps(obj, sort_keys=True, allow_nan=False))
        except (ValueError, TypeError, OverflowError):
            return False
    if settings[0] != settings[1]:
        return False
    for args in (["checkout", "--theirs", "--", path], ["add", "--", path]):
        if run_git(vault_root, args, timeout).returncode != 0:
            return False
    return True


def _append_links(body, titles):
    """Add links where the note writer does: at the end, before any observation section."""
    span = prose.evidence_span(body, prose.MIGRATION_HEADS)
    head, tail = (body[:span[0]], body[span[0]:]) if span else (body, "")
    return "\n\n".join(filter(None, [head.rstrip(), *(f"- [[{t}]]" for t in titles), tail.rstrip()]))


def _new_hub_links(base, side, blob, *, replayed):
    """Return the titles one side linked, or None if it changed anything else.

    The replayed commit must be the writer's exact append, because its links move
    to the end of HEAD. HEAD keeps its own body, so its new links can be anywhere:
    an earlier replayed commit or another device may already have joined some
    ahead of the links in `base`.
    """
    if contract.validate(side) or side.meta != {**base.meta, "updated": side.meta["updated"]}:
        return None
    old = {naming.portable_name_key(t) for t in base.wikilinks()}
    links = side.wikilinks()
    titles = [t for t in links if naming.portable_name_key(t) not in old]
    if not titles or any(not t or any(c in t for c in "/\\\r\n[]") for t in titles):
        return None
    # Reject any other edit, including removed links, metadata comments and manually reworded lines.
    if replayed:
        return titles if nodefile.render(side.meta, _append_links(base.body, titles)) == blob else None
    lines = {f"- [[{t}]]" for t in titles}
    blocks = prose.norm_body(side.body).split("\n\n")
    rest = [b for b in blocks if b not in lines]
    if (len(blocks) - len(rest) != len(titles) or nodefile.render(side.meta, side.body) != blob
            or nodefile.render(side.meta, "\n\n".join(rest)) != nodefile.render(side.meta, _append_links(base.body, []))):
        return None
    return titles


def _resolve_hub_links(vault_root, timeout):
    """Join two disjoint automatic listings for newly added notes in the same cluster.

    Never use a union merge for Markdown. Only a single regular hub conflict with
    an intact common base qualifies. During a rebase stage 2 is HEAD (upstream),
    stage 3 is REBASE_HEAD (the local commit being replayed).
    """
    def git(*args):
        r = run_git(vault_root, list(args), timeout, text=False)
        if r.returncode:
            raise ValueError("Could not inspect hub conflict")
        return r.stdout

    try:
        rows = [entry.split("\t", 1) for entry in git("ls-files", "-u", "-z").decode().split("\0") if entry]
        if len(rows) != 3 or len({name for _, name in rows}) != 1:
            return False
        name = rows[0][1]
        path = Path(name)
        vault = Vault.open(vault_root)
        if (not placement.is_md(name) or not placement.is_hub(path)
                or placement.space_of_parts(vault, path.parts)[0] not in ("scope", "person", "domain")):
            return False
        stages = {}
        for row, _ in rows:
            mode, oid, stage = row.split()
            if mode != "100644":
                return False
            stages[stage] = git("cat-file", "blob", oid)
        base = contract.parse_bytes(path, stages["1"])
        if contract.validate(base):
            return False
        flags = ("-c", "core.precomposeunicode=false", "--literal-pathspecs")
        index = set(git(*flags, "ls-files", "--stage", "-z", "--", path.parent.as_posix()).split(b"\0"))
        # The other peer may have concurrently added a note with the same
        # title in a different folder. A bare link must still resolve uniquely.
        nodes = graph.Index(vault)
        nodefile.require_complete(nodes)
        ids = {base.id}
        keys = set()
        stamps = [base.meta["updated"]]
        ours, theirs = (contract.parse_bytes(path, stages[stage]) for stage in ("2", "3"))
        for side, stage, revision in ((ours, "2", "HEAD"), (theirs, "3", "REBASE_HEAD")):
            added = _new_hub_links(base, side, stages[stage], replayed=side is theirs)
            if not added:
                return False
            stamps.append(side.meta["updated"])
            # Read exact Git path bytes. Diff against the replayed commit's parent:
            # both sides must introduce actual new, distinct, regular child files.
            raw = git(*flags, "diff", "--raw", "--no-abbrev", "--no-renames", "--diff-filter=A", "-z",
                      "REBASE_HEAD^", revision, "--", path.parent.as_posix()).decode().split("\0")
            changes = {child: info.split()[3] for info, child in zip(raw[::2], raw[1::2])
                       if info.startswith(":000000 100644 ")}
            for title in added:
                key = naming.portable_name_key(title)
                child = (path.parent / (title + ".md")).as_posix()
                oid = changes.get(child)
                if key in keys or not oid or f"100644 {oid} 0\t{child}".encode() not in index:
                    return False
                note = contract.parse_bytes(child, git("cat-file", "blob", oid))
                if contract.validate(note) or note.id in ids:
                    return False
                match = nodefile.live_locate(vault, title, nodes)
                if match is None or not match.samefile(vault.root / child):
                    return False
                keys.add(key)
                ids.add(note.id)
        # The loop ends on the replayed commit, so `added` holds the links HEAD lacks.
        merged = nodefile.render({**base.meta, "updated": max(stamps)}, _append_links(ours.body, added))
        # Git's own conflict output, including checkout line endings. A Git that does not
        # record it leaves nothing to compare, so decline before touching the file.
        original = git(*flags, "cat-file", "--filters", "AUTO_MERGE:" + name)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired):
        return False     # Caller aborts the entire rebase, as for any content conflict.

    # An editor can save even before we first read the file. An abort would also
    # overwrite an intervening edit, so leave the rebase in place on any doubt.
    target = vault.root / path
    try:
        if target.resolve() != target or not stat.S_ISREG(target.lstat().st_mode):
            raise ValueError("hub path changed")
        core.atomic_write(target, merged, expect_hash=core.sha256_bytes(original))
        git(*flags, "add", "--", name)
        if git(*flags, "show", ":0:" + name) != merged or target.read_bytes() != merged:
            raise ValueError("hub changed while staging")
        return True
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"Cannot verify the hub at {name} — rebase left in progress to preserve edits "
                           f"(manual intervention required): {e}") from e


def _resolve_local_state(vault_root, timeout):
    """충돌이 모두 `.osk/`(기기 로컬 설정, Mechanism §1-2 5항) 아래면 추적만 풀어 해결한다.

    다른 기기가 추적을 푼 커밋(sync_daemon._keep_local)과, 이 기기가 아직 올리지 못한 옛
    커밋이 같은 파일을 두고 부딪힌 경우다. 삭제 쪽으로 풀되 작업 트리의 파일은 지우지
    않는다 — 기기 로컬 상태라 사용자 데이터를 고르는 일이 아니다. 그 바이트는 git이 고른
    쪽이라, rebase 뒤 `_restore_local_state`가 이 기기의 것으로 되돌린다.
    """
    r = run_git(vault_root, ["diff", "--name-only", "--diff-filter=U", "-z"], timeout)
    paths = [p for p in r.stdout.split("\0") if p] if r.returncode == 0 else []
    if not paths or any(not p.startswith(".osk/") for p in paths):
        return False
    return run_git(vault_root, ["rm", "--cached", "-q", "--", *paths], timeout).returncode == 0


@contextmanager
def fetch_snapshot(vault_root, timeout=60):
    """Fetch without changing the worktree; pin one result until rebase finishes.

    A unique ref avoids another fetch replacing FETCH_HEAD between commands.
    It also keeps the object reachable for GC. Never write shared FETCH_HEAD.
    """
    ref = f"refs/osk-sync/{uuid.uuid4().hex}"
    snapshot, status, detail = None, "error", ""
    try:
        try:
            # pull --rebase computes this BEFORE fetch changes origin/main's
            # reflog. Keep the replay boundary as well as the destination SHA.
            tracking = f"refs/remotes/origin/{SYNC_BRANCH}"
            r = run_git(vault_root, ["merge-base", "--fork-point", tracking,
                                  SYNC_BRANCH], timeout)
            fork_point = r.stdout.strip() if r.returncode == 0 else None
            if r.returncode not in (0, 1):
                # A first sync may have no tracking ref or even no local commit.
                refs = [run_git(vault_root, ["show-ref", "--verify", "--quiet", name], timeout)
                        for name in (tracking, f"refs/heads/{SYNC_BRANCH}")]
                if any(x.returncode not in (0, 1) for x in refs) or all(x.returncode == 0 for x in refs):
                    raise RuntimeError(f"Failed to determine the fork point: {r.stderr.strip()[-600:]}")
            r = run_git(vault_root, ["fetch", "--no-write-fetch-head", "origin",
                                  f"refs/heads/{SYNC_BRANCH}:{ref}"], timeout)
            if r.returncode:
                detail = (r.stdout + r.stderr).strip()[-600:]
            else:
                r = run_git(vault_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"], timeout)
                if r.returncode:
                    detail = (r.stdout + r.stderr).strip()[-600:]
                else:
                    snapshot, status = (r.stdout.strip(), fork_point), "ok"
        except subprocess.TimeoutExpired:
            detail = f"git fetch timeout ({timeout}s)"
        except Exception as e:      # 격리: 동기화의 한 걸음 — 어떤 실패든 오류로 돌려주고 다음 주기가 다시 한다
            detail = repr(e)
        yield snapshot, status, detail
    finally:
        r = run_git(vault_root, ["update-ref", "-d", ref], timeout)
        if r.returncode:
            raise RuntimeError(f"Failed to remove the temporary fetch ref: {r.stderr.strip()[-600:]}")


def pull(vault_root, timeout=60):
    return _rebase(vault_root, ["pull", "--rebase", "origin", SYNC_BRANCH], timeout)


def rebase_snapshot(vault_root, snapshot, timeout=60):
    """Apply a frozen destination and replay boundary under the mutation lock."""
    commit, fork_point = snapshot
    upstream = commit
    try:
        if fork_point:
            r = run_git(vault_root, ["merge-base", "--is-ancestor", fork_point, "HEAD"], timeout)
            if r.returncode:
                return False, "error", "Local history changed during the fetch — cannot use the recorded fork point"
            r = run_git(vault_root, ["merge-base", "--is-ancestor", fork_point, commit], timeout)
            if r.returncode == 1:
                # The remote discarded old upstream commits: replay only ours.
                upstream = fork_point
            elif r.returncode:
                return False, "error", f"Failed to verify the fork point against remote history: {r.stderr.strip()[-600:]}"
        else:
            # An expired/missing reflog cannot distinguish local work from
            # discarded upstream commits. Only an unambiguous fast-forward is safe.
            r = run_git(vault_root, ["merge-base", "--is-ancestor", "HEAD", commit], timeout)
            if r.returncode:
                return False, "error", "Cannot determine the fork point — rebase deferred (manual intervention required)"
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "error", f"Failed to check the fork point: {e}"
    try:
        local = _snapshot_local_state(vault_root, commit, upstream, timeout)
    except (OSError, UnicodeError, RuntimeError, subprocess.TimeoutExpired) as e:
        return False, "error", f"Could not check .osk/ — rebase deferred: {e}"
    changed, status, detail = _rebase(vault_root, ["rebase", "--onto", commit, upstream], timeout)
    kept, failed = _restore_local_state(vault_root, local)
    if failed:
        return changed, "error", ("Could not restore the local copies of .osk/ files changed by the rebase: "
                                  + "; ".join(failed))[-600:]
    if kept and status == "ok":
        detail = "; ".join(filter(None, (detail, "Restored local copies of .osk/ files changed by the rebase ("
                                                 f"{kept} total)")))
    return changed, status, detail


_OTHER = object()       # 링크·디렉터리 — 이 기기의 바이트로 다루지 않는다


def _read(path):
    """일반 파일이면 바이트, 없으면 None, 그 밖이면 `_OTHER`. 링크를 따라가지 않는다 — 원격이 실은
    링크가 vault 밖의 파일을 이 기기의 것으로 읽거나 덮게 하지 않는다."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return _OTHER
    except (FileNotFoundError, NotADirectoryError):
        return None
    with open(path, "rb") as f:
        return f.read()


def _snapshot_local_state(vault_root, onto, upstream, timeout):
    """이 rebase가 작업 트리에서 바꿀 수 있는 `.osk/` 파일 → (지금의 바이트 또는 None, 상위 디렉터리의 실제 자리).

    git은 무시된 파일을 버려도 되는 것으로 본다 — `.osk/`를 아직 추적하는 원격 위에서는 추적을 푼
    이 기기의 파일을 그 판본으로 덮고, 추적 해제 커밋을 재적용하거나 충돌로 되돌리며 지운다. 바뀔 수
    있는 것은 대상과 다른 경로와 재적용할 커밋이 고치는 경로뿐이다. 동기화되는 규칙 파일은 뺀다."""
    paths = set()
    for args in (["diff", "--no-renames", "--name-only", "-z", "HEAD", onto],
                 ["log", "--no-renames", "--format=", "--name-only", "-z", f"{upstream}..HEAD"]):
        r = run_git(vault_root, [*args, "--", ".osk"], timeout, text=False)
        if r.returncode:
            raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-600:])
        paths.update(os.fsdecode(p) for p in r.stdout.split(b"\0") if p)
    paths.discard(".osk/.gitignore")
    # ponytail: 바이트를 메모리에 쥐고 rebase 뒤 되돌린다. 엔진의 `.osk/` 설정 쓰기는 같은 잠금
    # (`core.device_lock`)으로 이 구간과 겹치지 않지만, 그 사이 손으로 고친 것은 rebase 전 판본으로
    # 돌아간다. 경로는 옛 vault가 추적하던 것뿐이라 이행이 끝나면 빈다.
    local = {}
    for p in paths:
        path = os.path.join(str(vault_root), p)
        data = _read(path)
        if data is not _OTHER:
            local[p] = (data, os.path.realpath(os.path.dirname(path)))
    return local


def _restore_local_state(vault_root, files):
    """rebase가 바꾼 `.osk/` 파일을 이 기기의 바이트로 되돌린다 — 기기 로컬 상태라 사용자 데이터를
    고르는 일이 아니다. 다른 기기에서 들어온 파일·링크는 지운다(아직 추적하면 다음 주기의
    `sync_daemon._keep_local`이 푼다). 링크는 따라가지 않고, 상위 디렉터리가 rebase 전과 다른 곳을
    가리키면 손대지 않는다. (되돌린 수, 실패) — 하나가 실패해도 나머지는 되돌린다."""
    kept, failed = 0, []
    for p, (data, parent) in files.items():
        path = os.path.join(str(vault_root), p)
        try:
            if os.path.realpath(os.path.dirname(path)) != parent:
                raise OSError("The parent directory points to a different location than it did before the "
                              "rebase — the new path was not followed")
            now = _read(path)
            if now == data:
                continue
            if now is not None:
                os.remove(path)          # 링크면 링크만 지운다; 디렉터리는 실패로 남는다
            if data is not None:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "xb") as f:      # 새 파일로만 — 그 자리에 다시 생긴 링크를 따라가지 않는다
                    f.write(data)
            kept += 1
        except OSError as e:
            failed.append(f"{p}: {e}")
    return kept, failed


def _rebase(vault_root, command, timeout):
    """fetch + rebase. 호출 전 로컬 변경은 commit_local로 커밋돼 있어야 한다(autostash 미사용).
    HEAD가 바뀌면 changed=True. 배율·기기 설정·서로 다른 새 노트의 자동 허브 링크만 처리하고,
    나머지 충돌은 rebase --abort로 원복하고 ("conflict")로 표면화한다.
    abort가 실패하면 저장소가 충돌 상태로 남으므로 ("error")로 올린다 — 다음 주기가
    충돌 마커를 커밋하지 않게 하기 위해서다."""
    try:
        pending = in_progress(vault_root, timeout)
        if pending:
            return (False, "error", f"Pull skipped — pending Git operation or conflict: {pending} (manual "
                                    "intervention required)")
        before = head_commit(vault_root, timeout)
        r = run_git(vault_root, command, timeout)
        resolved = {}               # 같은 커밋에서 멈추면 다시 고르지 않는다.
        while r.returncode != 0 and _in_rebase(vault_root, timeout):
            pick = run_git(vault_root, ["rev-parse", "--verify", "REBASE_HEAD"], timeout)
            if resolved.get(pick.stdout) == "hub":
                # An editor may have saved after staging but before --continue.
                return (False, "error", "Could not continue after staging hub links — rebase left in progress "
                                        "to preserve edits (manual intervention required)")
            if pick.returncode != 0 or pick.stdout in resolved:
                break
            if _resolve_graph_scale(vault_root, timeout):
                resolved[pick.stdout] = "graph"
            elif _resolve_hub_links(vault_root, timeout):
                resolved[pick.stdout] = "hub"
            elif _resolve_local_state(vault_root, timeout):
                resolved[pick.stdout] = "local"
            else:
                break
            # `.osk/`만 바꾼 커밋은 추적을 풀면 비므로 건너뛴다(작업 트리의 파일은 남는다).
            empty = run_git(vault_root, ["diff", "--cached", "--quiet"], timeout).returncode == 0
            r = run_git(vault_root, ["rebase", "--skip" if empty else "--continue"], timeout)
        if r.returncode != 0:
            out = (r.stdout + r.stderr)
            low = out.lower()
            if (_in_rebase(vault_root, timeout)
                    or any(s in low for s in ("conflict", "could not apply"))):
                ab = run_git(vault_root, ["rebase", "--abort"], timeout)
                if ab.returncode != 0 or _in_rebase(vault_root, timeout):
                    return (False, "error",
                            ("rebase --abort failed — the repository is in a conflicted state (manual "
                             "intervention required): "
                             + (ab.stdout + ab.stderr).strip())[-600:])
                # 뒤쪽 hint가 파일명을 밀어내지 않게 실제 충돌 진단을 따로 남긴다.
                conflicts = "\n".join(line for line in out.splitlines()
                                      if line.startswith("CONFLICT "))
                return (False, "conflict", (conflicts + "\n" + out.strip()[-600:]).strip())
            return (False, "error", out.strip()[-600:])
        after = head_commit(vault_root, timeout)
        kinds = list(resolved.values())
        detail = "; ".join(text for kind, text in (
            ("graph", f".obsidian/graph.json: scale conflicts resolved automatically: {kinds.count('graph')} "
                      "— local values preserved"),
            ("hub", f"Joined disjoint new hub links: {kinds.count('hub')}"),
            ("local", f".osk/: conflicts resolved automatically: {kinds.count('local')} — affected files "
                      "untracked, local copies preserved"),
        ) if kind in kinds)
        return (before != after, "ok", detail)
    except subprocess.TimeoutExpired:
        return (False, "error", f"git pull timeout ({timeout}s)")
    except Exception as e:  # noqa: BLE001 — 격리: 동기화의 한 걸음 — 어떤 실패든 오류로 돌려주고 다음 주기가 다시 한다
        return (False, "error", repr(e))


def commit_push(vault_root, message, timeout=60):
    """commit_local → push. push가 non-fast-forward로 거부되면 ("rejected")로 표면화
    (호출부가 pull-rebase 후 재시도한다)."""
    committed, status, detail = commit_local(vault_root, message, timeout)
    if status != "ok":
        return (False, status, detail)
    return push_snapshot(vault_root, SYNC_BRANCH, timeout)


def push_snapshot(vault_root, commit, timeout=60):
    """Push the given ref; the daemon passes a captured SHA, not moving HEAD."""
    try:
        # refspec 명시 — 밀어 넣는 곳이 언제나 origin의 SYNC_BRANCH다.
        p = run_git(vault_root, ["push", "origin", f"{commit}:refs/heads/{SYNC_BRANCH}"], timeout)
        if p.returncode != 0:
            out = (p.stdout + p.stderr)
            low = out.lower()
            if "rejected" in low or "non-fast-forward" in low or "fetch first" in low:
                return (False, "rejected", out.strip()[-600:])
            return (False, "error", out.strip()[-600:])
        return (True, "ok", "")
    except subprocess.TimeoutExpired:
        return (False, "error", f"git push timeout ({timeout}s)")
    except Exception as e:  # noqa: BLE001 — 격리: 동기화의 한 걸음 — 어떤 실패든 오류로 돌려주고 다음 주기가 다시 한다
        return (False, "error", repr(e))
