"""osk.publish — 공개 미러 발행 (v2).

구현 근거: Mechanism §1 1항(공개 repo는 발행 미러이며 범위는 allowlist가 정한다),
헌법 10조(서명은 사용자 전속), 시행령 §11(실패는 보류·보고).

**왜 다시 짰는가.** 구 절차(`sync-template.sh`)는 사설 커밋을 공개 저장소로
cherry-pick하는 방식이었고, 그것은 두 저장소의 **경로가 같다**는 전제 위에
있었다. v2.1에서 통치 구획이 사설·공개 모두 `_governance/`로 같아져 사상이
`_governance/`에 있어 경로가 사상된다 — cherry-pick으로는 표현할 수 없다.
그래서 v2는 **사설 트리에서 공개 트리를 빌드하는 export 모델**이다.

발행은 되돌리기 어려운 바깥 행위다. 그래서 이 모듈의 기본 동작은 **보고**이고,
쓰기는 명시 인자로만 한다. 가드는 전부 fail-closed다 — 하나라도 걸리면
아무것도 쓰지 않는다.

가드 (모두 통과해야 발행):
1. **매니페스트 밖 금지** — 나가는 모든 파일은 MAP이 사상한 것이어야 한다.
2. **DENY 조각** — 대장·`_raw`·`_sources`·부산물은 대상 안이라도 제외.
3. **지식 유출 금지** — `_governance/` 밖에 노드형(frontmatter) 파일이 있으면
   중단. 통치 문서·사료는 특수한 노드라 통치 구획 안의 frontmatter는 정상이다.
4. **비밀값** — 나가는 전 파일을 `secrets.PATTERNS`로 훑는다.
5. **검증기 PASS** — 깨진 vault에서 발행하지 않는다.

발행에 서명 가드는 없다 — 통치 문서의 비준은 정본 저장소에 대한 사용자의
확정이고 정식 릴리스의 비준증빙이 고정하며(헌법 14조 1항·시행령 §10 2·6항),
서명은 각 인스턴스 사용자의 수용 기록이지 발행·효력의 요건이 아니다.
"""
from __future__ import annotations
import argparse, hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
import gzip, io, tarfile, zipfile

from .core import posix_rel
from . import layout, placement, secrets
from .vault import Vault


def manifest_path(vault: Vault) -> Path:
    return vault.root / "_governance" / "_engine" / "scripts" / "publish-manifest.txt"


class PublishError(RuntimeError):
    """발행 중단. 어느 단계에서 걸려도 공개 저장소에는 아무것도 쓰지 않는다."""


def parse_manifest(path: Path) -> dict:
    """MAP·DENY·SKEL 세 갈래. 코드를 읽지 않고 이 파일만 보면 무엇이 나가는지
    알 수 있어야 하므로, 형식은 일부러 단순하다."""
    maps, deny, skel, keep = [], [], [], []
    for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        kind, _, rest = line.partition(" ")
        rest = rest.strip()
        if kind == "MAP":
            src, arrow, dst = rest.partition("->")
            if not arrow:
                raise PublishError(f"Manifest {path}:{i} — MAP entry has no '->'")
            maps.append((src.strip(), dst.strip()))
        elif kind == "DENY":
            deny.append(rest)
        elif kind == "SKEL":
            skel.append(rest)
        elif kind == "KEEP":
            keep.append(rest)
        else:
            raise PublishError(f"Manifest {path}:{i} — unknown directive {kind!r}")
    if not maps:
        raise PublishError("No MAP entries in the manifest — nothing to publish")
    return {"map": maps, "deny": deny, "skel": skel, "keep": keep}


def denied_by(rel: str, deny: list[str]) -> str | None:
    for d in deny:
        if d in rel or rel.endswith(d.rstrip("/")):
            return d
    return None


def collect(vault: Vault, man: dict, root: Path | None = None) -> list[tuple[Path, str]]:
    """(사설 절대경로, 공개 상대경로) 목록. DENY에 걸리는 것은 여기서 빠진다."""
    out: list[tuple[Path, str]] = []
    root = vault.root if root is None else root
    for src, dst in man["map"]:
        s = root / src.rstrip("/")
        if not s.resolve().is_relative_to(root.resolve()):
            raise PublishError(f"MAP source is outside the vault: {src}")
        if src.endswith("/"):
            if not s.is_dir():
                raise PublishError(f"MAP source is not a directory: {src}")
            for p in sorted(s.rglob("*")):
                if not p.is_file():
                    continue
                rel = posix_rel(p, s)
                if denied_by(rel, man["deny"]):
                    continue
                out.append((p, dst.rstrip("/") + "/" + rel))
        else:
            if not s.is_file():
                raise PublishError(f"MAP source is not a file: {src}")
            if not denied_by(src, man["deny"]):
                out.append((s, dst))
    return out


# ── 가드 ─────────────────────────────────────────────────────────────────

GOVERNANCE_DST = "_governance/"


def guard_knowledge(items: list[tuple[Path, str]]) -> list[str]:
    """`_governance/` 밖에 노드형 파일이 나가면 지식 코퍼스 유출이다.
    공개 미러는 프레임워크이지 이 인스턴스의 지식이 아니다. 통치 구획의
    노드형은 정상이다 — 통치 문서·사료는 특수한 노드다(시행령 §10 1항)."""
    errs = []
    for src, dst in items:
        if dst.startswith(GOVERNANCE_DST) or src.suffix != ".md":
            continue
        try:
            head = src.read_text(encoding="utf-8", errors="ignore")[:4]
        except OSError:
            continue
        if head.startswith("---\n"):
            errs.append(f"A file selected for publication looks like a node: {dst}")
    return errs


SECRETS_MODULE_DST = "_governance/_engine/osk/secrets.py"
_SCOPE_ROOTS = frozenset(p + "Scope" for p in layout.PREFIXES)

# v2.1.0~v6.2.7 정식 릴리스의 `_governance/_engine/osk/secrets.py` 내용 해시(SHA-256).
# 그 판본들의 POSITIVE/POSITIVE_ATTACHED fixture는 완성 리터럴이라 자기 필터에 적중했고,
# `_governance` 보호영역 승인본(`_ledger/approved/objects/<2>/<62>`)에 바이트 사본으로 남는다.
# 이후 판본은 `secrets.py`의 모든 fixture를 문자열 조합으로 써 자기 필터에 적중하지 않으므로
# 이 집합은 닫혀 있으며 새 릴리스마다 늘리지 않는다(#496·#497).
KNOWN_SECRETS_FIXTURE_SHA256 = frozenset({
    "56b57c351b20bedc721990cbc37f5ea6bed9303f812c0fae26f27bc3a26ca173",  # v2.1.0..v3.0.0
    "0e76b8c0b0362e02a260d75e574ebf90ff9f4a425bf1c9f9d11f7ba813a29f78",  # v3.1.0..v3.9.1
    "8a0ea6e558a1c8bc6fec47c46f375ed3311d828dab262b80b6b9eea60133c4b2",  # v3.11.0..v3.14.1
    "258c4415f6903b25f7dd70ab39a7580135b61281312ccdb24bf484b08e433b5a",  # v3.15.0..v3.22.2
    "ad1ea1c3db37a68010cb1d3148eae1c4027773285397502c1a9004403de2d08a",  # v4.0.0..v4.1.8
    "c3b3e4151635a174056d84ae0005ca86b47776e83a0d041f005dbc96bd20ed0f",  # v5.0.0..v5.6.0
    "f1db146069cfa52c6c81c2faf7dfdaf2d41894fb2732a00aba478b3a36d8af96",  # v6.0.0..v6.2.7
})


def _is_exempt_secrets_fixture(dst: str, raw: bytes) -> bool:
    """구 정식 릴리스의 `osk/secrets.py` 테스트 예제(원본 또는 내용 주소 승인 사본)만 면제한다.

    임의 경로(`other/osk/secrets.py`·일반 문서), 해시 불일치 변조 사본, 미검증 바이트는
    모두 차단한다(fail-closed)."""
    rel = str(dst).replace("\\", "/")
    digest = hashlib.sha256(raw).hexdigest()
    if digest not in KNOWN_SECRETS_FIXTURE_SHA256:
        return False
    return rel == SECRETS_MODULE_DST or rel in {
        f"{s}/Workbench/_ledger/approved/objects/{digest[:2]}/{digest[2:]}" for s in _SCOPE_ROOTS
    }


def guard_secrets(items: list[tuple[Path, str]]) -> list[str]:
    """나가는 전 파일을 훑는다. 보고에는 경로와 패턴 이름만 싣는다 —
    비밀값 자체는 어디에도 적지 않는다(Mechanism §9)."""
    errs = []
    for src, dst in items:
        try:
            raw = src.read_bytes()
        except OSError as e:
            errs.append(f"{dst}: read failed: {e}")
            continue
        _, hits = secrets.filter_text(raw.decode("utf-8", errors="ignore"))
        if hits and not _is_exempt_secrets_fixture(dst, raw):
            errs.append(f"{dst}: matched secret patterns: {sorted(set(hits))}")
    return errs


def validate_at(root: Path) -> list[str]:
    """발행과 릴리스는 **자신이 내보내는 트리**를 그 트리의 **엔진으로** 검증한다.

    데이터만 스냅샷을 보고 검증기 코드는 원본 작업 트리에서 import하면, 선언
    도중 외부가 엔진을 고쳤을 때 "스냅샷을 그 스냅샷의 규칙으로 검증했다"가
    성립하지 않는다. 그래서 `PYTHONPATH`도 스냅샷 안의 엔진을 가리킨다.
    (엔진을 스냅샷의 것으로 바꿔 읽어야 하므로 별도 프로세스여야 한다 —
    fixture_approval_lifecycle와 같은 선례.)"""
    engine = root / "_governance" / "_engine"
    if not (engine / "osk").is_dir():
        return [f"Cannot validate the snapshot — engine missing at {engine}"]
    code = ("import json; from osk import cli, validate; from osk.vault import Vault; "
            "r = validate.run(Vault.open(), cli.published_tools); "
            "print(json.dumps({'v': r['verdict'], "
            "'f': [list(x)[0] for x in r['fail']]}))")
    env = dict(os.environ, OSK_VAULT_ROOT=str(root), PYTHONPATH=str(engine))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, env=env, cwd=engine, timeout=120)
    if not r.stdout.strip():
        return [f"Failed to run the validator: {r.stderr.strip()[-300:]}"]
    try:
        rep = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, RecursionError):      # 자식의 마지막 줄이 JSON으로 해석되지 않는다
        return [f"Could not parse validator output: {r.stdout[-200:]!r}"]
    return [] if rep["v"] == "PASS" else [f"Validator {rep['v']}: {'; '.join(rep['f'])}"]


def guard_vault(root: Path) -> list[str]:
    """깨진 vault에서 발행하지 않는다 — 내보낼 트리(`root`)를 그 트리의 엔진으로 검증한다."""
    try:
        return validate_at(root)
    except Exception as e:      # 격리: 검증을 끝내지 못하면 발행하지 않는다 — 어떤 실패든 거부로 바꾼다
        return [f"Failed to run the validator: {e}"]


# ── 빌드·비교 ────────────────────────────────────────────────────────────

def _snapshot_ignored(vault: Vault, directory: str, names: list[str], mapped_roots: set[str]) -> set[str]:
    # layout_violations가 보지 않는 루트 도구 디렉터리만 뺀다. 노드 군집의
    # 같은 이름 폴더나 승인 blob·대장·raw는 전역 검증 대상이므로 보존한다.
    root = Path(directory)
    # 검증기 제외 구획이어도 명시적인 MAP 출처와 그 조상은 발행에 필요하다.
    ignored = {n for n in names if root == vault.root and "" not in mapped_roots
               and n not in mapped_roots and
               (n == ".git" or ((n.startswith(".") or n == "__pycache__")
                                and (root / n).is_dir()))}
    # 검증기는 복사한 .py를 적재해야 한다. 같은 시각·크기의 낡은 pyc를
    # 재사용하지 않되 이 폴더의 .md 등 실제 배치 검사 대상은 남긴다.
    if "_engine" in root.parts and root.name == "__pycache__":
        ignored.update(n for n in names if n.endswith(".pyc"))
    with os.scandir(root) as entries:
        for entry in entries:
            if entry.name not in ignored and placement.is_reparse(entry):
                raise PublishError("Cannot copy a path containing a reparse point into the publication "
                                   f"snapshot: {entry.path}")
    return ignored


def build(items: list[tuple[Path, str]], man: dict, dest: Path) -> None:
    for src, rel in items:
        t = dest / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, t)
    for s in man["skel"]:
        d = dest / s.rstrip("/")
        d.mkdir(parents=True, exist_ok=True)
        (d / ".gitkeep").write_text("", encoding="utf-8")


def _git_paths(public: Path, *args: str) -> set[str]:
    """git이 내놓는 경로 목록을 읽는다. **반드시 `-z`로** 읽어야 한다 —
    기본 출력은 core.quotePath 때문에 비ASCII 이름을 따옴표와 8진 이스케이프로
    감싸므로(`"\354\270\265.md"`), 그 문자열은 실제 경로와 같지 않다. 그러면
    한글 이름 파일이 want와 영원히 어긋나 매번 remove로 잡히고, 스테이지도
    삭제도 조용히 빗나간다."""
    r = subprocess.run(["git", "-C", str(public), *args, "-z"], capture_output=True, timeout=30)
    return {path for path in r.stdout.decode("utf-8").split("\0") if path}


def _tracked(public: Path) -> set[str]:
    return _git_paths(public, "ls-files")


def _untracked(public: Path) -> set[str]:
    return _git_paths(public, "ls-files", "--others", "--exclude-standard")


def plan(public: Path, man: dict, items: list[tuple[Path, str]]) -> dict:
    """무엇이 더해지고 바뀌고 **사라지는가**. 사라지는 것을 보여주는 것이
    중요하다 — 매니페스트에서 빠진 경로는 공개에서 지워지기 때문이다."""
    want = {rel for _s, rel in items}
    want |= {s.rstrip("/") + "/.gitkeep" for s in man["skel"]}
    want |= set(man["keep"])          # 공개 전용 — 사상 대상은 아니나 지우지 않는다
    have = _tracked(public)
    add, gone, same, diff = [], sorted(have - want), [], []
    for src, rel in items:
        cur = public / rel
        if not cur.exists():
            add.append(rel)
        elif cur.read_bytes() == src.read_bytes():
            same.append(rel)
        else:
            diff.append(rel)
    # 매니페스트가 통제하지 않는데 디스크에 있는 파일. 발행은 이들을 커밋하지도
    # 지우지도 않는다 — 다만 미러가 빌드 결과와 다르다는 사실은 보여야 한다.
    return {"add": sorted(add), "change": sorted(diff),
            "remove": gone, "same": len(same),
            "stray": sorted(_untracked(public) - want)}


def run(vault: Vault, public: Path, apply: bool = False, push: bool = False,
        message: str | None = None, manifest: Path | None = None) -> dict:
    """기본은 보고다. `apply`가 있어야 공개 트리에 쓰고, `push`가 있어야 올린다."""
    if not (public / ".git").exists():
        raise PublishError(f"Not a public repository: {public}")
    man = parse_manifest(manifest or manifest_path(vault))
    mapped_roots = set()
    for src, _dst in man["map"]:
        source = (vault.root / src.rstrip("/")).resolve()
        if not source.is_relative_to(vault.root.resolve()):
            raise PublishError(f"MAP source is outside the vault: {src}")
        parts = source.relative_to(vault.root.resolve()).parts
        mapped_roots.add(parts[0] if parts else "")  # vault 전체 MAP도 보존한다.
    # ponytail: 발행마다 검증 대상 전체를 복사한다. 복사 비용이 병목으로
    # 측정되면 검증 가능한 파일시스템 snapshot으로 대체한다.
    with tempfile.TemporaryDirectory(prefix="osk-publish-") as td:
        snap = Path(td) / "vault"
        try:
            shutil.copytree(vault.root, snap, symlinks=True,
                            ignore=lambda d, ns: _snapshot_ignored(vault, d, ns, mapped_roots))
            items = collect(vault, man, snap)
            # OSK_VAULT_ROOT로 데이터만 별도 배치한 경우에도 검증기는 이
            # 프로세스의 엔진 사본을 쓴다. 추가한 엔진은 발행 목록에 넣지 않는다.
            snap_engine = snap / "_governance" / "_engine"
            if not (snap_engine / "osk").is_dir():
                shutil.copytree(Path(__file__).resolve().parent.parent, snap_engine,
                                ignore=shutil.ignore_patterns("__pycache__", ".git", ".venv"),
                                dirs_exist_ok=True,
                                copy_function=lambda src, dst: dst if Path(dst).exists()
                                else shutil.copy2(src, dst))
        except OSError as e:
            raise PublishError(f"Failed to create the publication snapshot — nothing was written: {e}") from e
        errs = guard_knowledge(items) + guard_secrets(items) + guard_vault(snap)
        if errs:
            raise PublishError("Pre-publication checks failed — nothing was written:\n  "
                               + "\n  ".join(errs))
        p = plan(public, man, items)
        if not apply:
            return {"ok": True, "applied": False, "files": len(items), **p}
        build(items, man, public)
    for rel in p["remove"]:
        (public / rel).unlink(missing_ok=True)
    # **매니페스트가 통제하는 경로만** 스테이지한다. `git add -A`는 디스크에
    # 남아 있는 아무 파일이나 함께 커밋해 위의 가드를 통째로 우회한다 —
    # 실제로 v1 잔재(지식 노드 포함)가 그렇게 들어간 적이 있다.
    # **KEEP은 스테이지하지 않는다.** KEEP의 뜻은 "지우지 않는다"이고 그것은
    # 위의 `want`(삭제 집합 제외)가 이미 낸다. 여기에 넣으면 `git add --all`이
    # 공개 저장소에 남아 있던 **로컬 수정·삭제까지** 발행 커밋에 싣는데, KEEP
    # 경로는 사설에 원본이 없어 `items`에 들지 않으므로 `guard_secrets`·
    # `guard_knowledge`·`plan()`의 어느 검사도 그 내용을 보지 않는다 — 검증을
    # 통과하지 않은 변경이 발행으로 나가는 길이다. CI workflow처럼 특권을 가진
    # 파일이 그 길에 있으면 조용한 변경이 그대로 공개된다.
    controlled = sorted({rel for _s, rel in items}
                        | {s.rstrip("/") + "/.gitkeep" for s in man["skel"]}
                        | set(p["remove"]))
    for rel in controlled:
        subprocess.run(["git", "-C", str(public), "add", "--all", "--", rel],
                       check=False, timeout=60)
    staged = _git_paths(public, "diff", "--cached", "--name-only")
    stray = sorted(staged - set(controlled))
    if stray:
        subprocess.run(["git", "-C", str(public), "reset", "-q"], timeout=60)
        raise PublishError(
            "Publication aborted — staged files outside the manifest: " + str(stray[:10]))
    if not staged:
        return {"ok": True, "applied": True, "committed": False,
                "note": "No changes", "files": len(items), **p}
    subprocess.run(["git", "-C", str(public), "commit", "-q", "-m",
                    message or "governance: update published files"], check=True, timeout=60)
    out = {"ok": True, "applied": True, "committed": True,
           "files": len(items), **p}
    if push:
        subprocess.run(["git", "-C", str(public), "push", "-q", "origin", "main"],
                       check=True, timeout=180)
        out["pushed"] = True
    return out


INSTANCE_ROOT_FILES = (".gitignore", "LICENSE", "release.json")
_ARCHIVE_EXECUTABLES = frozenset({"osk-cli.sh"})


def collect_instance(vault: Vault, man: dict, root: Path | None = None,
                     *, require_attestation: bool = False) -> list[tuple[Path, str]]:
    """신규 개인 vault용 배포 목록 — 매니페스트 MAP + 인스턴스 필수 루트 파일만 담고 `.github/`는 배제한다."""
    root = vault.root if root is None else root
    items = collect(vault, man, root)
    have = {dst for _, dst in items}
    for name in INSTANCE_ROOT_FILES:
        p = root / name
        if p.is_file() and name not in have:
            items.append((p, name))
        elif name == "release.json" and require_attestation and name not in have:
            raise PublishError("The instance archive is missing the ratification attestation (release.json)")
    items.sort(key=lambda x: x[1])
    bad = [dst for _, dst in items if dst == ".github" or dst.startswith(".github/")]
    if bad:
        raise PublishError(f"The instance archive must exclude upstream-only paths (.github/): {bad[:5]}")
    return items


def _archive_entries(items: list[tuple[Path, str]], skel: list[str]) -> list[tuple[str, bytes, int]]:
    rows = [(rel, src.read_bytes(), 0o755 if rel in _ARCHIVE_EXECUTABLES else 0o644)
            for src, rel in items]
    seen = {rel for rel, _, _ in rows}
    for s in skel:
        marker = s.rstrip("/") + "/.gitkeep"
        if marker not in seen:
            rows.append((marker, b"", 0o644))
            seen.add(marker)
    return sorted(rows, key=lambda r: r[0])


def _verify_archive_attestation(items: list[tuple[Path, str]],
                                entries: list[tuple[str, bytes, int]]) -> None:
    """`require_attestation`일 때 아카이브에 담기는 모든 파일이 `release.json` 해시와 일치하는지 대조한다."""
    by_rel = {rel: data for rel, data, _ in entries}
    att_raw = by_rel.get("release.json")
    if att_raw is None:
        raise PublishError("The instance archive is missing the ratification attestation (release.json)")
    try:
        att = json.loads(att_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise PublishError(f"Could not parse the ratification attestation (release.json): {e}") from e
    files = att.get("files") if isinstance(att, dict) else None
    if not isinstance(files, dict):
        raise PublishError("The ratification attestation (release.json) has no files table")
    bad = []
    for _src, rel in items:
        if rel == "release.json":
            continue
        actual = "sha256:" + hashlib.sha256(by_rel[rel]).hexdigest()
        if files.get(rel) != actual:
            bad.append(rel)
    if bad:
        raise PublishError(f"Files in the instance archive do not match the ratification attestation: {bad[:5]}")


def _write_tar_gz(dest: Path, entries: list[tuple[str, bytes, int]]) -> None:
    tmp_path: Path | None = None
    done = False
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=f".{dest.name}.",
                                         suffix=".tmp", delete=False) as raw:
            tmp_path = Path(raw.name)
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
                    for rel, data, mode in entries:
                        info = tarfile.TarInfo(name=rel)
                        info.size = len(data)
                        info.mtime = 0
                        info.mode = mode
                        tf.addfile(info, io.BytesIO(data))
        os.replace(tmp_path, dest)
        done = True
    finally:
        if not done and tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _write_zip(dest: Path, entries: list[tuple[str, bytes, int]]) -> None:
    tmp_path: Path | None = None
    done = False
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=f".{dest.name}.",
                                         suffix=".tmp", delete=False) as raw:
            tmp_path = Path(raw.name)
            with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel, data, mode in entries:
                    info = zipfile.ZipInfo(filename=rel, date_time=(2026, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = (0o100000 | mode) << 16
                    zf.writestr(info, data)
        os.replace(tmp_path, dest)
        done = True
    finally:
        if not done and tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _mapped_roots(src_root: Path, man: dict, extra: tuple[str, ...] = ()) -> set[str]:
    mapped = set(extra)
    for src, _dst in man["map"]:
        source = (src_root / src.rstrip("/")).resolve()
        if not source.is_relative_to(src_root):
            raise PublishError(f"MAP source is outside the vault: {src}")
        parts = source.relative_to(src_root).parts
        mapped.add(parts[0] if parts else "")
    return mapped


def build_archive(vault: Vault, dest: Path, *, root: Path | None = None,
                  manifest: Path | None = None, require_attestation: bool = False) -> dict:
    """정본 트리에서 `.github/`과 개발 이력이 빠진 신규 인스턴스 아카이브(`.tar.gz`·`.zip`)를 만든다.

    `run()`과 마찬가지로 격리된 임시 스냅샷(`_snapshot_ignored`로 리파스·심볼릭 링크 차단)을 만든 뒤
    같은 스냅샷 바이트에 대해 가드 검사와 아카이브 생성을 수행한다."""
    src_root = (vault.root if root is None else root).resolve()
    man = parse_manifest(manifest or manifest_path(vault))
    name = dest.name.lower()
    if not (name.endswith((".tar.gz", ".tgz")) or name.endswith(".zip")):
        raise PublishError(f"Unsupported archive format for {dest.name}. Use .tar.gz or .zip")
    mapped_roots = _mapped_roots(src_root, man, INSTANCE_ROOT_FILES)
    snap_vault = Vault(src_root, vault.scope, vault.domain, vault.person)
    with tempfile.TemporaryDirectory(prefix="osk-archive-") as td:
        snap = Path(td) / "vault"
        try:
            shutil.copytree(src_root, snap, symlinks=True,
                            ignore=lambda d, ns: _snapshot_ignored(snap_vault, d, ns, mapped_roots))
            items = collect_instance(vault, man, snap, require_attestation=require_attestation)
        except OSError as e:
            raise PublishError(f"Could not create the instance archive snapshot. Nothing was written: {e}") from e
        errs = guard_knowledge(items) + guard_secrets(items)
        if errs:
            raise PublishError("Instance archive safeguard failed. Nothing was written:\n  "
                               + "\n  ".join(errs))
        entries = _archive_entries(items, man["skel"])
        if require_attestation:
            _verify_archive_attestation(items, entries)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith((".tar.gz", ".tgz")):
            _write_tar_gz(dest, entries)
        else:
            _write_zip(dest, entries)
    return {"ok": True, "archive": str(dest), "files": len(items), "skel": len(man["skel"])}


def main(argv=None):
    vault = Vault.open()
    ap = argparse.ArgumentParser(
        prog="osk-publish",
        description="Publish the public mirror or create an instance distribution archive")
    ap.add_argument("--public", default=os.environ.get("OSK_PUBLIC_ROOT"),
                    help="Public repository path (or OSK_PUBLIC_ROOT)")
    ap.add_argument("--archive", help="Output path for the instance distribution archive (.tar.gz or .zip)")
    ap.add_argument("--require-attestation", action="store_true",
                    help="The archive must contain release.json")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("-m", "--message")
    ap.add_argument("--manifest", help="Default: _engine/scripts/publish-manifest.txt")
    a = ap.parse_args(argv)
    man = Path(a.manifest) if a.manifest else None
    if a.archive:
        try:
            rep = build_archive(vault, Path(a.archive).resolve(), manifest=man,
                                require_attestation=a.require_attestation)
        except PublishError as e:
            sys.exit(f"[Aborted] {e}")
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return
    if not a.public:
        sys.exit("Specify a public repository path (--public or OSK_PUBLIC_ROOT) or --archive")
    if a.push and not sys.stdin.isatty():
        sys.exit("Publishing sends files outside this device — you can push only from an interactive terminal")
    try:
        rep = run(vault, Path(a.public).resolve(), a.apply, a.push, a.message, man)
    except PublishError as e:
        sys.exit(f"[Aborted] {e}")
    print(json.dumps(rep, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
