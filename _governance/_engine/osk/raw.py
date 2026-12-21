"""osk.raw — 인용 기록(루트 `_cited/.records/`)의 라운드 append.

구현 근거: 헌법 4조 3~4항(세션을 가진 scope의 `_cited/`·append-only),
시행령 §2(세션당 정본 하나·보존 범위·라운드 제목), Mechanism §8 3항(라운드
제목 문법과 숫자 H2 escape)·§9 4~5항(접두부 보존 append·물리 자리)·
§9 9항(원본 턴 좌표를 담은 인용 라운드).

엔진은 루트 `_cited/.records/`의 `.txt`만 읽고 쓴다. 옛 자리(`legacy_dirs`)와 `.md` 저장본의 기록은
이관(`consolidate`, `osk doctor --migrate`)만 읽는다 — 다른 길은 그것을 알아보고 거부할 뿐이다.

라운드 index는 **엔진 전속**이다. 호출자가 번호를 고르면 중복·역행이 계약
위반으로 들어오는데(Mechanism §8 3항), 그것은 `[[경로#index]]` 라운드 참조의
동일성을 깨뜨린다 — 이미 쓴 근거가 다른 라운드를 가리키게 된다. 번호를 부여할
수 있는 자리는 기존 기록 전체를 읽는 이곳뿐이므로 여기서 부여한다.

바이트는 `write_raw`를 지난다 — 비밀값 치환과 접두부 보존을 우회하는
`_raw/` 쓰기 경로를 두지 않기 위해서다(Mechanism §9).
"""
from __future__ import annotations
import contextlib
import json
import re
from pathlib import Path

from .core import atomic_write, mutation_lock, posix_rel, resolve_in_root, sha256_file, sha256_bytes
# `naming`의 `title_errors`·`name_collision`을 그대로 쓴다 — 파일명 이식성
# 규칙(Windows 예약명·링크 파서 충돌·ext4 바이트 상한·대소문자 접기)의 정본은
# 한 벌이어야 한다. 여기서 다시 쓰면 두 규칙이 조용히 갈라진다.
from . import migration_ledger as ml, naming, placement, raw_view, routing, secrets
from .errors import WriteError
from .vault import Vault

# 라운드 제목 — 행 머리의 `## ` 뒤에 양의 십진 index 하나(Mechanism §8 3항).
# escape된 제목(`\## 3`)은 `^## `에 걸리지 않으므로 이 하나로 판정이 끝난다.
#
# 꼬리 공백에 `\r`을 함께 센다. 기록은 바이트 그대로 읽으므로(`read_exact`),
# CRLF가 섞인 파일에서 `[ \t]*$`만 쓰면 제목 행이 하나도 안 걸려 **라운드가
# 0개로 보인다** — 중복·역행 검출과 `damaged` 보고가 통째로 눈을 감는다.
# 쓰기는 바이트를 보존하고 판독은 관대하게: 이 파일의 규율이 그것이다.
_ROUND = re.compile(r"^## (\d+)[ \t\r]*$", re.M)

# escape 대상 — 대화 본문에 섞인 "숫자 H2와 같은 모양"의 행. 이미 escape된
# 행(`\## 3`)도 함께 잡아 backslash를 하나 더 얹는다. 그래야 escape/unescape가
# 정확히 역연산이 되고, 원문에 `\## 3`이 있어도 회상에서 복원된다.
_NUMERIC_H2 = re.compile(r"^(\\*)(## \d+[ \t\r]*)$", re.M)


def escape_numeric_h2(text: str) -> str:
    """대화 본문의 숫자 H2를 라운드 제목으로 오독하지 않게 첫 `#`을 escape한다
    (Mechanism §8 3항). 되돌리는 것은 `unescape_numeric_h2`다."""
    return _NUMERIC_H2.sub(lambda m: "\\" + m.group(1) + m.group(2), text)


def unescape_numeric_h2(text: str) -> str:
    """회상 시 escape를 되돌린다 — `escape_numeric_h2`의 역연산."""
    return re.sub(r"^\\(\\*)(## \d+[ \t\r]*)$",
                  lambda m: m.group(1) + m.group(2), text, flags=re.M)


def read_exact(p) -> str:
    """기록 파일을 **바이트 그대로** 읽는다 — 개행을 접지 않는다.

    `read_text`의 universal newlines가 `\\r\\n`·`\\r`을 `\\n`으로 바꾼다. 그
    문자열로 전문을 재조립하면 `write_raw`의 접두부 판정(`read_bytes`)을
    **영원히** 통과하지 못한다 — 대화 한 줄에 `\\r`이 섞이는 순간 그 기록은
    append가 막히고, `_raw/`는 append-only라 되돌릴 수단이 없다(실측 재현).

    Mechanism §8 3~4항도 라운드 범위와 상태 해시를 "정규화하지 않은 UTF-8
    바이트"로 정의한다 — 읽는 자리가 그 정의를 따라야 쓰는 자리와 맞는다."""
    from pathlib import Path as _P
    return _P(p).read_bytes().decode("utf-8")


def rounds(text: str) -> list[int]:
    """기록에 실재하는 라운드 index를 파일 순서대로 돌려준다."""
    return [int(m.group(1)) for m in _ROUND.finditer(text)]


def next_index(text: str) -> int:
    """다음 라운드 index. 기존 index의 **중복·역행은 계약 위반**이므로(시행령
    §2 7항 · Mechanism §8 3항) 그 위에 덧쓰지 않고 거부한다 — 손상된 기록에
    이어 붙이면 `[[경로#index]]`가 어느 라운드를 가리키는지 정해지지 않는다."""
    seen = rounds(text)
    if seen != sorted(set(seen)) or (seen and seen[0] != 1):
        raise WriteError(
            "Corrupt record — round indices must start at 1 and increase strictly",
            [f"Index sequence: {seen} — duplicate or decreasing indices and invalid starting indices "
             "violate the contract. Nothing was appended (Bylaws §2(7))"])
    return (seen[-1] + 1) if seen else 1


CITED = placement.RECORD_DIRS[0]


def legacy_dirs(vault: Vault):
    """옛 자리 — scope 아래의 `_cited/`·`_raw/`와 Person의 `_cited/`. 엔진은 여기의 기록을 읽지 않는다 —
    이관(`consolidate`)과 옛 형식의 검사(`old_formats`), 쓰기와 좌표 해석의 거부(`_held`)만 본다
    (Mechanism §5 4항·§9 5항)."""
    for scope in scope_names(vault):
        for name in placement.RECORD_DIRS:
            yield vault.root / vault.scope / scope / name
    yield vault.root / vault.person / CITED


def _suffixed(d: Path, suffix: str) -> list[Path]:
    """`d` 바로 아래에서 그 확장자를 가진 항목 — 대소문자를 가리지 않는다. `glob("*.md")`는 호스트를 따르므로
    대소문자를 가리는 파일시스템에서 `Legacy.MD`를 놓친다 — `_record_pair`는 그것을 기록으로 읽는데도."""
    try:
        return [p for p in d.iterdir() if p.suffix.lower() == suffix]
    except OSError:
        return []     # `Path.glob`과 같다 — 없거나 못 읽는 디렉터리에는 항목이 없다


def legacy_record_files(vault: Vault) -> list[Path]:
    """옛 형식으로 남은 인용 기록 파일 — 루트 `_cited/`의 `.md` 저장본과 옛 자리의 기록 전부. 이 순서가
    이관이 같은 이름의 사본 가운데 옮길 것을 고르는 순서다(`consolidate`)."""
    out = sorted(_suffixed(vault.root / CITED, ".md"))
    for d in legacy_dirs(vault):
        out += sorted([*_suffixed(d, ".md"), *_suffixed(d / ".records", ".txt"),
                       *(d / ".records").glob("*/record.txt")])
    return out


def locate_record(vault: Vault, record: str, listing=naming.Listing, *, legacy: bool = False) -> Path | None:
    """같은 이름의 기록 — 루트 `_cited/.records/`의 저장본. 없으면 None. 이식성 기준으로 같은 이름은 같은
    정본이다. `listing`은 `_record_pair`의 것이다. `legacy`는 이관과 쓰기의 거부만 준다 — 루트의 `.md`
    저장본과 옛 자리의 기록도 같은 이름의 기록으로 찾는다(루트가 먼저)."""
    store = _legacy_file if legacy else _record_file
    root = store(vault, vault.root / CITED / f"{record}.md", listing)
    if root.exists() or not legacy:
        return root if root.exists() else None
    for d in legacy_dirs(vault):
        if d.is_dir() and (p := _legacy_file(vault, d / f"{record}.md", listing)).exists():
            return p     # 구·신 저장본이 함께 있으면 `_legacy_file`이 거부한다
    return None


def record_path(vault: Vault, scope: str | None, record: str) -> Path:
    """기록의 정본 파일 — 루트 `_cited/.records/`의 `.txt`다(헌법 4조 3항). 같은 이름의 기록이 옛 자리나
    `.md` 저장본으로만 남았으면 거부한다 — 루트에 새 기록을 열면 같은 이름의 두 기록이 생겨, 이미 쓴
    좌표가 다른 라운드를 가리키게 된다(Mechanism §9 5항). `scope`는 호환 인자이며 자리를 정하지 않는다."""
    p = _record_file(vault, vault.root / CITED / f"{record}.md")
    if not p.exists() and (held := locate_record(vault, record, legacy=True)) is not None:
        raise WriteError("Legacy record format. Nothing was written",
                         [f"A record with the same name exists at `{posix_rel(held, vault.root)}`. The "
                          "engine does not read legacy locations or `.md` copies. Run `osk doctor "
                          f"--migrate` to move the record to `{CITED}/.records/` at the vault root before "
                          "appending"])
    return p


def _record_pair(vault: Vault, path: Path | str, listing=naming.Listing) -> tuple[Path, Path]:
    """Confined physical path and its old Markdown alias. No content conversion.
    `listing`은 디렉터리 → `naming.Listing`이다. 기본은 부를 때마다 새로 읽고, `Records`는 한 번
    읽은 것을 건넨다 — 좌표마다 같은 디렉터리를 통째로 다시 훑지 않게."""
    p = resolve_in_root(vault, path)
    if p is None or placement.space_of(vault, p)[0] != "raw":
        raise WriteError("Record not opened — the path is outside the vault or the citation record area "
                         "(`_cited/`, `_raw/`)")
    requested = Path(path) if Path(path).is_absolute() else vault.root / path
    if requested.absolute() != p:
        raise WriteError("Raw storage paths cannot contain symbolic links or take an indirect route to the file")
    if p.parent.name == ".records" and p.suffix.lower() == ".txt":
        d, stem = p.parent.parent, p.stem
    elif p.parent.parent.name == ".records" and p.name == "record.txt":
        d, stem = p.parent.parent.parent, p.parent.name
    elif p.suffix.lower() == ".md" or not p.suffix:
        d, stem = p.parent, p.stem if p.suffix else p.name
    else:
        raise WriteError("Unsupported raw record path")
    old_name = listing(d).collision(stem, unique=True)
    old = d / (old_name or f"{stem}.md")
    new_dir = d / ".records"
    new_name = listing(new_dir).collision(old.stem, ".txt", unique=True)
    long_name = listing(new_dir).collision(old.stem, None, unique=True)
    if new_name and long_name:
        raise WriteError("Both a raw file alias and a directory alias exist — cannot determine the canonical copy")
    if long_name or (not new_name and len((old.stem + ".txt").encode("utf-8")) > naming.MAX_FILENAME_BYTES):
        # A legacy 252-byte stem fits .md, but not .txt. Keep its whole name
        # as a directory component, avoiding a lossy rename or alias registry.
        new = new_dir / (long_name or old.stem) / "record.txt"
    else:
        new = new_dir / (new_name or f"{old.stem}.txt")
    # A symlink must not redirect the alias into another scope or outside raw.
    for candidate in (old, new):
        resolved = resolve_in_root(vault, candidate)
        if resolved is None or resolved != candidate or placement.space_of(vault, resolved) != placement.space_of(vault, p):
            raise WriteError("The raw alias resolves outside its storage area")
    return old, new


def _record_file(vault: Vault, path: Path | str, listing=naming.Listing) -> Path:
    """기록 좌표의 경로 → 저장본(`.records/`의 `.txt`). 옛 `.md` 저장본은 읽지 않는다(`_legacy_file`)."""
    return _record_pair(vault, path, listing)[1]


def _legacy_file(vault: Vault, path: Path | str, listing=naming.Listing) -> Path:
    """서로 다른 사본은 고르지 않는다. 루트 이관 도중 생긴 같은 파일의 두 이름만 허용한다."""
    old, new = _record_pair(vault, path, listing)
    if old.exists() and new.exists() and not (old.parent == vault.root / CITED and old.samefile(new)):
        raise WriteError("Both legacy and current copies of the raw record exist — neither was overwritten, "
                         "and the copies were not merged")
    return old if old.exists() else new


def write_raw(vault: Vault, path: Path | str, text: str) -> tuple[Path, list[str]]:
    """인용 기록(루트 `_cited/.records/`)의 **단일 통로** (Mechanism §9 · 시행령 §2 3항).

    필터를 우회하는 기록 쓰기 경로를 두지 않기 위해, 대화를 파일로 남기는
    코드는 장래에도 이 함수를 통과해야 한다 — 치환은 호출자 재량이 아니다.
    vault 밖 경로·기록 구획 밖 경로는 기록하지 않고 거부한다(fail-closed).
    `text`는 **파일 전문**이며, 기존 파일이 있으면 그 원 바이트를 접두부로
    보존하고 새로 잇는 구간에만 비밀값 치환을 적용한다(Mechanism §9 4항).
    반환은 (기록한 경로, 신규 구간에서 적중한 패턴 목록)."""
    p = resolve_in_root(vault, path)
    if p is None:
        raise ValueError(f"Cannot write the citation record outside the vault: {path}")
    kind = placement.space_of(vault, p)
    if kind[0] != "raw":
        raise ValueError("Cannot write through this channel outside the citation record area (`_cited/`, `_raw/`): "
                         f"{p}")
    if kind != ("raw", None):
        raise ValueError(f"Legacy location. Citation records can only be written to `{CITED}/.records/` at "
                         f"the vault root: {p}")
    old, new = _record_pair(vault, p)
    if p != new:
        raise ValueError("Raw records can be written only to canonical .txt paths under the hidden .records "
                         "directory")
    if old.exists():
        raise ValueError(f"A legacy `.md` copy exists. Run `osk doctor --migrate` before appending: {old}")
    # 바이트로 쓴다 — 라운드 범위·상태 해시가 "정규화하지 않은 UTF-8 바이트"로
    # 정의돼 있으므로(Mechanism §8 3~4항), 텍스트 모드의 개행 변환이 끼면
    # Windows에서 쓴 기록만 해시가 달라진다.
    if p.exists():
        prior = p.read_bytes()
        raw_bytes = text.encode("utf-8")
        # Mechanism §9 4항 — 기존 원 바이트의 접두부 보존을 먼저 확인하고,
        # 새로 덧붙는 구간에만 현재 비밀값 필터를 적용한다. 패턴이 늘어도
        # 과거 바이트를 소급 치환하지 않으며, 과거 바이트에만 새 패턴 적중이
        # 있어도 새 라운드의 append를 막지 않는다.
        if not raw_bytes.startswith(prior):
            raise ValueError(
                f"Not an append — the first {len(prior)} bytes must match the existing record exactly. "
                f"Citation records are immutable and append-only: {p}")
        try:
            prior_text = prior.decode("utf-8")
            suffix_text = raw_bytes[len(prior):].decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"Damaged UTF-8 boundary in the citation record. Append refused: {p}") from e
        filtered_suffix, hits = secrets.filter_text(suffix_text)
        cross = secrets.boundary_hits(prior_text, filtered_suffix)
        if cross:
            raise ValueError(
                f"A secret pattern ({', '.join(sorted(set(cross)))}) spans the boundary. Append refused "
                f"because existing bytes cannot be modified: {p}")
        data = prior + filtered_suffix.encode("utf-8")
    else:
        filtered, hits = secrets.filter_text(text)
        data = filtered.encode("utf-8")
    atomic_write(p, data)       # 원자 교체 — 미치환 중간 상태를 남기지 않는다
    return p, hits


CONSOLIDATE_RULE = ("Move citation records from legacy locations to `_cited/.records/` at the vault root (v5.2 — Mechanism "
                    "§9(5))")


def consolidate(vault: Vault, *, apply: bool = False, expect: list | None = None) -> dict:
    """옛 자리의 기록과 `.md` 저장본을 루트 `_cited/.records/`의 `.txt`로 옮긴다 — Mechanism §9 5항의
    자료 이관. 바이트와 라운드 번호를 보존하고, 옛 자리의 좌표는 같은 이름으로 계속 해석된다. 노드는
    고치지 않는다.

    `.md`·`.txt` 저장본이 함께 있거나 같은 이름이 루트나 앞선 옛 자리에도 있으면 그 사본은 옮기지
    않고 `conflicts`로 낸다 — 덮거나 합치지 않는다. 옮기는 사본은 `locate_record(legacy=True)`가 고르는
    바로 그것이라(같은 순서로 훑는다) 이관 전후에 좌표가 가리키는 기록이 같다. `expect`는 이 호출이 정한
    `[[from, hash], …]`이며, 잠금 안에서 다시 세운 계획이 그와 다르면 아무것도 옮기지 않는다. 계획만
    세울 때는 잠그지 않는다 — `osk doctor`는 읽기만 하고 잠금 파일도 만들지 않는다. 옮길 때는 이행
    기록에 전수 목록을 먼저 적고, 기록마다 옮기기 전에 이행 판정을 남긴 뒤, 결과와 보류로 목록을 닫는다
    (Mechanism §5 1~3항)."""
    with (mutation_lock(vault) if apply else contextlib.nullcontext()):
        moves, conflicts, seen = [], [], {}
        for f in legacy_record_files(vault):
            try:
                src = _legacy_file(vault, f)
                name = _record_pair(vault, src)[0].stem
                dst = _record_file(vault, vault.root / CITED / f"{name}.md")
            except WriteError as e:
                conflicts.append({"path": posix_rel(f, vault.root), "reason": e.args[0]})
                continue
            key = naming.portable_name_key(name)
            if src == dst or (dst.exists() and not src.samefile(dst)) or key in seen:
                other = posix_rel(dst, vault.root) if dst.exists() else seen[key]
                conflicts.append({"path": posix_rel(src, vault.root), "reason": f"A record with the same name already exists in {other}"})
                continue
            seen[key] = posix_rel(src, vault.root)
            moves.append({"from": seen[key], "to": posix_rel(dst, vault.root),
                          "hash": sha256_file(src), "bytes": src.stat().st_size})
        ignored = ml.ignored_targets(vault, [m["to"] for m in moves])
        blocked = [{"path": m["from"], "reason": f"Git ignores the target record: {m['to']}"}
                   for m in moves if m["to"] in ignored]
        moves = [m for m in moves if m["to"] not in ignored]
        if expect is not None and [[m["from"], m["hash"]] for m in moves] != expect:
            raise WriteError("The migration plan changed during this run — nothing was moved")
        manifest = None
        if apply and moves:
            from .core import atomic_write, ledger_append, now_kst
            events = ml.events_path(vault)
            day = now_kst()[:10]
            manifest = ml.fresh(vault, f"cited-records-{day}")
            holds = [f"- `{c['path']}` → Deferred — {c['reason']}" for c in conflicts + blocked]
            head = [f"# Citation record migration — {day}", "",
                    f"This migration moves citation records from legacy locations to `{CITED}/.records/` at "
                    f"the vault root. Rule `{CONSOLIDATE_RULE}` preserves the original bytes and",
                    "round numbers and leaves nodes unchanged.", "",
                    f"## Targets — records: {len(moves)} · deferred: {len(holds)}", "",
                    *(f"- `{m['from']}` → `{m['to']}` (`{m['hash']}`)" for m in moves), *holds, ""]
            manifest.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(manifest, "\n".join(head).encode("utf-8"))
        if apply:
            for m in moves:
                src, dst = vault.root / m["from"], vault.root / m["to"]
                if dst.exists() and not src.samefile(dst):
                    raise WriteError(f"Migration destination already exists — nothing was overwritten: {m['to']}")
                event = ledger_append(events, {"kind": "move", "source": m["from"], "dest": m["to"],
                                               "before": m["hash"], "after": m["hash"], "rule": CONSOLIDATE_RULE})
                # An editor may have saved the source or created a destination while the audit was written.
                if _legacy_file(vault, src) != src or sha256_file(src) != m["hash"]:
                    raise WriteError(f"Record changed after logging the move — {m['from']}")
                if _record_file(vault, dst) != dst:
                    raise WriteError(f"Migration destination changed — {m['to']}")
                ml.move_file(vault, event)
            if manifest:
                close = ["## Results", "", f"- Records moved: {len(moves)} · deferred: {len(holds)}", "", "### Deferred", "",
                         *(holds or ["None"]), ""]
                atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
            for d in legacy_dirs(vault):     # 비운 옛 자리 — 다른 파일이 남은 디렉터리는 그대로 둔다
                for sub in [*sorted((p for p in d.rglob("*") if p.is_dir()), reverse=True), d]:
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
        return {"ok": not blocked, "applied": apply, "count": len(moves), "files": moves,
                "conflicts": conflicts, "held": blocked,
                **({"manifest": posix_rel(manifest, vault.root)} if manifest else {})}


def canonical_ref(vault: Vault, ref: str, records: "Records | None" = None) -> str:
    """기록 좌표를 정본 표기로 접는다 — 위키링크·`.md`·옛 자리의 표기도 같은 이름의 기록이면 같은 값이다
    (Mechanism §8 9항). `records`를 주면 기록 자리를 그 색인 위에서 한 번만 찾는다(`Records.canonical`)."""
    value = ref.strip()
    if value.startswith("[[") and value.endswith("]]"):
        value = value[2:-2].strip()
    path, sep, anchor = value.split("|", 1)[0].partition("#")
    path = path.strip()
    if re.match(r"^https?://", path) or not placement.is_record_ref(path):
        return ref  # Node IDs and node links keep their existing identity.
    physical = records.canonical(path) if records is not None else _canonical_file(vault, path)
    return posix_rel(physical, vault.root) + (sep + anchor if sep else "")


def _at_root(vault: Vault, path: Path | str) -> Path | str:
    """옛 자리의 표기 → 같은 이름의 루트 기록 자리(Mechanism §8 9항). 옛 것은 표기뿐이다 — 옛 자리에 남은
    파일을 열지 않는다. 루트의 표기와 기록 구획 밖의 경로는 그대로 두어 `_record_pair`가 판정한다."""
    p = resolve_in_root(vault, path)
    kind = placement.space_of(vault, p) if p is not None else ("support",)
    if kind[0] != "raw" or kind[1] is None:
        return path
    name = p.parent.name if p.name == "record.txt" and p.parent.parent.name == ".records" else (
        p.stem if p.suffix.lower() in (".md", ".txt") else p.name)
    return vault.root / CITED / f"{name}.md"


def _held(vault: Vault, path: Path | str, listing=naming.Listing) -> Path | None:
    """옛 자리의 표기가 가리키는 바로 그 자리에 아직 남은 사본 — 이관이 보류한 것이다(`consolidate`의
    `conflicts`). 열지 않고 있는지만 본다. 남아 있으면 그 표기는 루트의 같은 이름 기록으로 풀지 않는다 —
    이름만 같은 다른 기록일 수 있고, 풀면 이미 쓴 좌표가 다른 라운드를 가리킨다(Mechanism §9 5항).
    루트의 `.md` 표기도 같다 — `.md` 저장본이 같은 이름의 `.txt` 기록과 함께 남았으면 그 표기가 어느 쪽을
    가리키는지 정할 수 없다. `.txt` 표기와 줄인 좌표는 `.txt` 기록 그대로다."""
    p = resolve_in_root(vault, path)
    kind = placement.space_of(vault, p) if p is not None else ("support",)
    if kind[0] != "raw" or kind[1] is None and ".records" in (p.parent.name, p.parent.parent.name):
        return None
    old, new = _record_pair(vault, p, listing)
    if kind[1] is None:
        return old if old.exists() and new.exists() else None
    return old if old.exists() else new if new.exists() else None


def _canonical_file(vault: Vault, path: str, listing=naming.Listing, *, legacy: bool = False) -> Path:
    """기록 좌표의 경로 부분 → 그 기록의 정본 파일(없으면 새 저장본의 자리). `legacy`는 `locate_record`의 것이다
    — 그때만 옛 자리의 표기가 그 자리의 파일을 가리킨다. 옛 자리에 보류된 사본이 남은 표기는 그 자리 그대로다
    (`_held`) — 루트의 기록과 같은 정체로 접지 않는다."""
    if not legacy and (held := _held(vault, path, listing)) is not None:
        return held
    old, physical = _record_pair(vault, path if legacy else _at_root(vault, path), listing)
    if not physical.exists() and not (legacy and old.exists()):
        # 옛 자리의 표기가 루트의 기록을 가리킨다 — 같은 이름은 같은 기록이다(Mechanism §8 9항)
        found = locate_record(vault, old.stem, listing, legacy=legacy)
        if found is not None:
            physical = found
    return physical


def round_body(chunk: str) -> str:
    """라운드에서 제목 줄을 뺀 내용. 재시도가 만드는 중복은 번호만 다르므로,
    같음의 판정은 번호가 아니라 내용으로 한다."""
    return chunk.partition("\n")[2].strip()


def _reject_replay(prior: str, spans: dict, blocks: list) -> None:
    """직전 꼬리와 바이트가 같은 배치는 재시도로 보고 거부한다.

    at-least-once 전송에서는 응답이 유실되면 호출자가 같은 배치를 다시 보낸다.
    그런데 `_raw/`는 append-only라 그렇게 생긴 중복은 **지울 수단이 없다** —
    표면에도 삭제 도구가 없다. 조용히 접지 않고 거부하는 이유는, 접으면 성공을
    보고하면서 아무것도 안 쓰는 것이 되어 호출자가 무슨 일이 있었는지 모르기
    때문이다. 거부하고 무엇을 봐야 하는지 알려 호출자가 판정하게 한다.

    비교는 **치환 뒤** 내용으로 한다 — 저장된 쪽은 통로에서 치환됐으므로,
    비밀값이 든 라운드의 재시도는 치환 전으로 견주면 다른 것이 되어 빠져나간다."""
    n = len(blocks)
    if len(spans) < n:
        return
    incoming = [round_body(secrets.filter_text(b)[0]) for b in blocks]
    tail = [round_body(prior[s:e])
            for _, (s, e) in sorted(spans.items())[-n:]]
    if tail != incoming:
        return
    last = sorted(spans)[-n:]
    raise WriteError(
        "Possible duplicate from a retry — nothing was written",
        [f"The content is identical, byte for byte, to the previous round ({last}). If you retried because "
         "you received no response, the round was already recorded. Use `read_cited` to check the outline "
         "and verify the last index. If the same exchange really did occur again, revise the round to make "
         "that clear and resend it."])


_CODEX_V2 = "<!-- osk-capture: codex-user-items-v2 -->"
_CODEX_V3 = "<!-- osk-capture: codex-terminal-v3 "
DIALOGUE_V1 = "<!-- osk-capture: dialogue-v1 "
_CLAUDE_PREFIX = "<!-- osk-capture: claude-inherited-v1 "
# 인용 라운드의 원본 턴 좌표(Mechanism §9 9항): harness·conversation·turn·source·
# agent_sha256·user_by·turn_date·user_turn. 이 머리말이 그 라운드의 원본 신원이다 — 커서가 없어도 남는다.
_CITED = "<!-- osk-cited: "
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


def all_record_files(vault: Vault) -> list[Path]:
    """루트 `_cited/.records/`의 모든 인용 기록 파일(정렬)."""
    d = vault.root / CITED / ".records"
    return sorted({*d.glob("*.txt"), *d.glob("*/record.txt")})


def find_cited_by_turn(vault: Vault, harness: str, turn: str,
                       user_sha256: str) -> tuple[Path, int, dict] | None:
    """다른 대화의 인용 기록에서 같은 `(harness, turn, user_sha256)` 라운드를 찾는다(#442).
    바이트 선필터로 해당 턴·해시가 없는 기록은 파싱하지 않는다."""
    if not (turn and user_sha256):
        return None
    t_bytes, u_bytes = turn.encode("utf-8"), user_sha256.encode("utf-8")
    for path in all_record_files(vault):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if t_bytes not in data or u_bytes not in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for index, (start, end) in sorted(round_spans(text).items()):
            try:
                header = cited_header(text[start:end])
            except ValueError:
                continue
            if (header and header["harness"] == harness and header["turn"] == turn
                    and header.get("user_sha256") == user_sha256):
                return path, index, header
    return None


def find_cited_claude_turns(vault: Vault, turns: set[str]) -> dict[str, list[tuple[str, str]]]:
    """`turns` 가운데 인용 기록에 실린 Claude 턴마다 `[(native_ref, user_sha256), ...]`를 찾는다(#442).
    `user_sha256`이 없는(호출자 직접 입력) 인용은 교차 대화 매칭 대상에서 제외한다."""
    if not turns:
        return {}
    needles = [t.encode("utf-8") for t in turns]
    out: dict[str, list[tuple[str, str]]] = {}
    for path in all_record_files(vault):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if not any(n in data for n in needles):
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for start, end in round_spans(text).values():
            try:
                header = cited_header(text[start:end])
            except ValueError:
                continue
            usha = header.get("user_sha256") if header else None
            if header and header["harness"] == "claude" and header["turn"] in turns and isinstance(usha, str) and usha:
                nref = native_ref(header["harness"], header["conversation"], header["turn"])
                out.setdefault(header["turn"], []).append((nref, usha))
    return out


def native_ref(harness: str, conversation: str, turn: str) -> str:
    """원본 턴의 좌표 — vault 안의 경로가 아니다. 검토 커서와 인용 머리말이 같은 값을 쓴다."""
    return f"native:{harness}:{conversation}:{turn}"


def is_native(ref: str) -> bool:
    return isinstance(ref, str) and ref.startswith("native:")


def cited_header(chunk: str) -> dict | None:
    """라운드 본문 첫 줄의 인용 머리말 → 값. 머리말이 없으면 None, 손상이면 거부."""
    header = (round_body(chunk).splitlines() or [""])[0]
    if not header.startswith(_CITED):
        return None
    if not header.endswith(" -->"):
        raise WriteError("damaged citation header")
    value = json.loads(header[len(_CITED):-4])
    if not isinstance(value, dict) or not all(
            isinstance(value.get(k), str) and value[k] for k in ("harness", "conversation", "turn")):
        raise WriteError("damaged citation header")
    return value


def _display_header(chunk: str) -> dict:
    try:
        return cited_header(chunk) or {}
    except ValueError:
        return {}


def cited_date(chunk: str) -> str | None:
    """인용 라운드 머리말의 원본 턴 날짜(`YYYY-MM-DD`, KST) — 없거나 손상이면 None."""
    return _turn_date(_display_header(chunk))


def _turn_date(header: dict) -> str | None:
    day = header.get("turn_date")
    return day if isinstance(day, str) and DATE_RE.fullmatch(day) else None


def cited_native(chunk: str) -> str | None:
    """인용 라운드가 가리키는 원본 턴의 `native_ref` — 인용 라운드가 아니면 None."""
    value = cited_header(chunk)
    return native_ref(value["harness"], value["conversation"], value["turn"]) if value else None


def storage_error(path: str, text: str) -> str | None:
    """Check a changed raw record, without exposing its payload in diagnostics."""
    p = Path(path)
    if (not any(d in p.parts for d in placement.RECORD_DIRS) or not p.parts
            or p.parts[0] not in {"00_Scope", "= Scope", "Scope", "00_Person", "= Person", "Person", CITED}):
        return None
    if p.suffix.lower() == ".md":
        return "visible Markdown raw; migrate to hidden .txt storage"
    if any(round_body(text[s:e]).startswith((_CODEX_V2, _CODEX_V3))
           for s, e in round_spans(text).values()):
        return "legacy capture codec; restore dialogue-v1 from the native transcript"
    return None


def storage_violations(vault: Vault) -> list[str]:
    """루트 `_cited/.records/`의 기록이 어긴 저장 경계. 옛 자리와 `.md` 저장본은 옛 형식의 검사가 따로
    알린다(`old_formats`) — 엔진이 읽지 않는 것을 열어 보지 않는다."""
    errors = []
    for p in sorted((vault.root / CITED / ".records").rglob("*")):
        if p.is_file() and p.suffix.lower() == ".txt":
            rel = posix_rel(p, vault.root)
            error = storage_error(rel, read_exact(p))
            if error:
                errors.append(f"{rel}: {error}")
    return errors


def inherited_prefix(path: Path) -> dict | None:
    """The immutable raw header survives cursor loss and vault copies."""
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        line = f.readline().rstrip("\n")
    if not line.startswith(_CLAUDE_PREFIX):
        return None
    if not line.endswith(" -->"):
        raise WriteError("damaged Claude inheritance header")
    value = json.loads(line[len(_CLAUDE_PREFIX):-4])
    if not isinstance(value, dict) or not isinstance(value.get("rounds"), list):
        raise WriteError("damaged Claude inheritance manifest")
    return value


def round_block(index: int, user: str, agent: str, *, dialogue_id: str | None = None,
           cited: dict | None = None) -> str:
    """한 라운드 = user 발화 + 그에 속한 에이전트 응답의 기록(시행령 §2 7항).
    `dialogue_id`는 옛 포착 라운드를 대조할 때만 쓴다 — 새로 쓰는 라운드는 인용뿐이다."""
    stamp = (_CITED + json.dumps(cited, ensure_ascii=False, sort_keys=True) + " -->\n\n" if cited is not None
             else DIALOGUE_V1 + json.dumps(dialogue_id) + " -->\n\n" if dialogue_id is not None else "")
    return (f"## {index}\n\n{stamp}"
            f"### user\n\n{user.rstrip()}\n\n"
            f"### agent\n\n{agent.rstrip()}\n")


# scope 열거·space 표기 판정은 `graph`가 한 벌로 소유한다(`wm`도 같은 것을 쓴다).
scope_names, scope_of_space = placement.scope_names, placement.scope_of_space

def _reuse_cited(vault: Vault, p: Path, cited: dict) -> tuple[dict | None, str | None]:
    """같은 턴(또는 Claude 포크 사본의 같은 UUID+user_sha256)의 기존 인용 라운드를 찾는다(#442)."""
    existing = find_cited(p, native_ref(cited["harness"], cited["conversation"], cited["turn"]))
    if existing is not None:
        rel = posix_rel(p.resolve(), vault.root)
        index, header = existing
        old, new = header.get("user_sha256"), cited.get("user_sha256")
        if not (old and new) or old == new:
            return {"ok": True, "path": rel, "indices": [index], "round_refs": [f"{rel}#{index}"],
                    "filtered": [], "reused": True, "cited": header}, None
        return None, f"{rel}#{index}"
    if cited["harness"] == "claude" and UUID_RE.fullmatch(cited["turn"]) and cited.get("user_sha256"):
        other = find_cited_by_turn(vault, "claude", cited["turn"], cited["user_sha256"])
        if other is not None:
            op, index, header = other
            rel = posix_rel(op.resolve(), vault.root)
            return {"ok": True, "path": rel, "indices": [index], "round_refs": [f"{rel}#{index}"],
                    "filtered": [], "reused": True, "cited": header}, None
    return None, None


def append_rounds(vault: Vault, session: str | None, record: str, pairs: list,
                  space: str | None = None, *, cited: dict | None = None, bind: bool = True) -> dict:
    """라운드 여럿을 **한 번의 쓰기로** 잇는다. `cited`는 인용 라운드 하나의 원본 턴
    좌표다(Mechanism §9 9항) — 그 라운드는 응답 원문 없이 요지만 둘 수 있고, 같은
    턴의 재인용은 쓰지 않고 기존 좌표를 돌려준다.

    배치가 필요한 이유는 성능이 아니라 원자성이다. 라운드마다 따로 쓰면 세
    번째에서 거부됐을 때 앞의 둘만 남아, 기록이 "있었던 대화의 일부"가
    된다 — 표면이 부분 성공을 만들지 않는 것과 같은 규율을 이 경로에도
    건다(Mechanism §6-2 3항). index는 배치 안에서도 엔진이 이어 매긴다.

    기록의 자리는 루트 `_cited/`다(헌법 4조 3항) — 착지도 결속도 필요 없다. 같은
    이름의 기록이 옛 자리나 `.md` 저장본으로만 남았으면 쓰지 않는다(`record_path`).
    `space`·`bind`는 호환 인자이며 자리를 정하지 않는다."""
    if cited is not None and len(pairs) != 1:
        raise ValueError("a citation appends exactly one round")
    if not pairs:
        raise WriteError("Empty batch — nothing was written", ["No rounds to append"])
    norm = []
    for i, r in enumerate(pairs):
        u = r.get("user") if isinstance(r, dict) else (r[0] if r else "")
        a = r.get("agent") if isinstance(r, dict) else (r[1] if len(r) > 1 else "")
        if not (u or "").strip() or not (a or "").strip() and cited is None:
            raise WriteError(
                "A round must contain both a user utterance and the agent's response to it",
                [f"Round {i + 1} has an empty user or agent field — each round pairs a user utterance with "
                 "its corresponding agent response (Bylaws §2(7))"])
        norm.append((u, a or ""))
    errs = naming.title_errors(record)      # 기록 이름이 곧 파일명이다
    if errs:
        raise WriteError("Invalid record name — nothing was written", errs)
    # 프로젝트 키의 형식은 쓰기 전에 본다 — 대화 id를 키 자리에 넣은 호출을 돌려보낸다.
    errs = routing.ephemeral_session_errors(session)
    if errs:
        raise WriteError("Invalid project key — nothing was written", errs)

    with mutation_lock(vault):
        p = record_path(vault, None, record)
        supersedes = None
        if cited is not None:
            reused, supersedes = _reuse_cited(vault, p, cited)
            if reused is not None:
                return reused
        prior = read_exact(p) if p.exists() else ""
        first = next_index(prior)
        indices = [first + n for n in range(len(norm))]
        blocks = [round_block(i, escape_numeric_h2(u), escape_numeric_h2(a), cited=cited)
                  for i, (u, a) in zip(indices, norm)]
        _reject_replay(prior, round_spans(prior), blocks)
        if prior and not prior.endswith("\n"):
            prior += "\n"
        # 되돌아온 경로를 쓴다 — 통로가 봉쇄·해소한 그 경로가 실제로 기록된
        # 자리이고, `ROOT`도 해소된 값이라 둘의 상대 계산이 어긋나지 않는다.
        written, hits = write_raw(vault, p, prior + ("\n" if prior else "") + "\n".join(blocks))

        rel = posix_rel(written, vault.root)
        # `round_ref`를 그대로 돌려준다 — 이 값이 곧 `derived-from`의 비노드
        # 대상 표기다(Mechanism §8 2항). 호출자가 경로와 index를 조립하다
        # 틀리면 근거 배선이 dangling으로 앉는다.
        result = {"ok": True, "path": rel, "indices": indices,
                  "round_refs": [f"{rel}#{i}" for i in indices],
                  "filtered": sorted(set(hits))}
        if supersedes:
            result["supersedes"] = supersedes
        return result


def find_cited(path: Path, native: str) -> tuple[int, dict] | None:
    """같은 원본 턴을 마지막으로 인용한 라운드의 index와 그 머리말 — 같은 발화의 재인용은
    새 라운드를 쓰지 않는다(Mechanism §9 9항)."""
    if not path.exists():
        return None
    text = read_exact(path)
    found = None
    for index, (start, end) in sorted(round_spans(text).items()):
        header = cited_header(text[start:end])
        if header and native_ref(header["harness"], header["conversation"], header["turn"]) == native:
            found = index, header
    return found


# ── 명시 회상 (시행령 §2 5항) ────────────────────────────────────────────
#
# 인용 기록은 작업 검색에서 빠진다(헌법 11조 3항). 빠진 것을 도구 없이 읽으려면
# 경로를 손으로 찾아야 하는데, 기록은 엔진 계약의 언어로 쓰여 있다 — 라운드
# 제목, escape된 숫자 H2, `[[경로#N]]` 좌표. 그 언어를 아는 쪽이 읽는 자리를
# 내주는 것이 맞다. 검색이 아니라 **좌표로 여는** 회상이므로 11조 3항의 제외와
# 충돌하지 않는다.


def parse_ref(ref: str) -> tuple[str, int | None]:
    """`[[경로#N]]` · `경로#N` · `경로` → (경로, index). 저장된 표기가 곧
    입력이다 — 노드의 `derived-from`에서 값을 그대로 옮겨 올 수 있어야 한다."""
    s = (ref or "").strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2].strip()
    path, sep, idx = s.rpartition("#")
    if not sep or not idx.isdigit():
        return s, None
    return path.strip(), int(idx)


def raw_file(vault: Vault, path: str, listing=naming.Listing, *, legacy: bool = False) -> Path:
    """기록 좌표의 경로를 실재 파일로 해소한다. 봉쇄는 쓰기와 **같은 규율**이다 —
    읽기라고 느슨하게 두면 `[[../../어딘가]]`가 vault 밖을 읽는 창이 된다.
    `listing`은 `_record_pair`의 것이다 — 같은 경로를 여러 번 찾는 읽기는 `Records.raw_file`을 쓴다.
    `legacy`는 이관만 준다(`locate_record`)."""
    p = resolve_in_root(vault, path)
    if p is None:
        raise WriteError("Path outside the vault — nothing was read", [f"Path: {path}"])
    if placement.space_of(vault, p)[0] != "raw":
        raise WriteError(
            "This tool cannot read paths outside the citation record area (`_cited/`, `_raw/`)",
            [f"`{path}` is not a session record. Read nodes with `read_node`"])
    if not legacy and (held := _held(vault, p, listing)) is not None:
        raise WriteError("Record not found", [
            f"A legacy record remains at {posix_rel(held, vault.root)}. The engine reads neither legacy "
            "locations nor `.md` copies. It will not resolve this reference to a record with the same name "
            "at the root because it could be a different record. Run `osk doctor --migrate` to resolve the "
            "reference. If migration put this copy on hold, resolve `Record conflict` in `osk doctor` first"])
    p = _legacy_file(vault, p, listing) if legacy else _record_file(vault, _at_root(vault, p), listing)
    if not p.is_file():
        # 이식성 기준으로 같은 이름의 기록 — 이관은 옛 자리의 표기로 루트의 기록도 찾는다
        found = locate_record(vault, _record_pair(vault, p, listing)[0].stem, listing, legacy=legacy)
        if found is None:
            raise WriteError("Record not found", [f"No such session record: {path}"])
        return found
    return p


def record_space(vault: Vault, path: str, records: "Records | None" = None) -> tuple:
    """기록 좌표의 경로 부분이 해소되는 기록 파일의 소속(`graph.Index.resolve`). 색인은 인용 기록을
    들고 있지 않아 매번 찾는다 — `records`를 주면 그 위에서 경로마다 한 번만 판정한다."""
    if records is not None:
        return records.space(path)
    return placement.space_of(vault, raw_file(vault, path))


def coordinate_space(vault: Vault, path: str) -> tuple:
    """기록 좌표의 경로 부분이 **적은** 자리의 소속 — 해소되는 파일의 소속(`record_space`)이 아니다.
    옛 포착이 저장한 라운드의 좌표(`00_Scope/<이름>/_raw/…`)는 기록이 루트 `_cited/`로 옮겨 간
    뒤에도(v5.2.0) 그대로이고, 옮긴 파일의 자리에는 scope가 없다. 그 라운드를 포착한 scope는
    좌표만 적고 있다 — 루트 좌표는 `("raw", None)`이다."""
    return placement.space_of(vault, vault.root / path)


def round_spans(text: str) -> dict:
    """index → (시작, 끝). 라운드 범위는 그 제목 행의 첫 바이트부터 다음 숫자
    라운드 제목의 직전까지이고, 다음이 없으면 파일 끝까지다(Mechanism §8 3항)."""
    ms = list(_ROUND.finditer(text))
    return {int(m.group(1)):
            (m.start(), ms[i + 1].start() if i + 1 < len(ms) else len(text))
            for i, m in enumerate(ms)}


def recalled_text(chunk: str) -> str:
    """파일 위의 라운드 범위 → 회상 본문. escape를 되돌리고(Mechanism §8 3항)
    범위 경계의 꼬리 개행을 턴다. 목차와 본문이 **같은 함수**를 지나야 둘이
    보고하는 길이가 어긋나지 않는다."""
    return unescape_numeric_h2(chunk).rstrip("\n")


def _preview(chunk: str, width: int = 60) -> str:
    """라운드의 첫 알맹이 한 줄 — 목차가 파일 전문을 쏟지 않게 한다."""
    body = round_body(chunk).splitlines()
    if (body[:3] == [_CODEX_V2, "", "### user"] or len(body) >= 3
            and body[0].startswith((_CODEX_V3, DIALOGUE_V1, _CITED)) and body[1:3] == ["", "### user"]):
        chunk = "\n".join(body[2:])  # Only the header; user quotations stay visible.
    for line in chunk.splitlines():
        s = line.strip()
        if s and not _ROUND.match(s) and not s.startswith("#"):
            return s[:width] + ("…" if len(s) > width else "")
    return ""


def round_hash(stored: str) -> str:
    """Hash stored evidence, excluding only append separators (not a reading view)."""
    return sha256_bytes(stored.rstrip("\n").encode())


# 라운드 좌표 — `<기록>#N`, 이어진 라운드는 `<기록>#N–M`
ROUND = re.compile(r"^(?P<record>[^#\s][^#]*)#(?P<first>\d+)(?:[–-](?P<last>\d+))?$")
# 복수 라운드 좌표 — `<기록>#12,45–47,88` (단일·연속·비연속 목록 공용 파서, #491)
ROUND_SPEC = re.compile(r"^(?P<record>[^#\s][^#]*)#(?P<spec>\d+(?:[–-]\d+)?(?:,\d+(?:[–-]\d+)?)*)$")
_ROUND_ITEM = re.compile(r"^(?P<first>\d+)(?:[–-](?P<last>\d+))?$")
MAX_ROUND_SPEC_ITEMS = 64
MAX_ROUND_NUMBER = 999_999_999
# 해시 이름의 기록 — `<하네스>-<16진 32자>`
HASHED = re.compile(r"^(?P<harness>.+)-(?P<hex>[0-9a-f]{32})$")
PREFIX = re.compile(r"^[0-9a-f]{8,32}$")


def parse_round_coord(coord: str) -> tuple[str, list[tuple[int, int]]] | None:
    """`<기록>#12,45–47,88` 공용 파서(#491).
    역순(`b < a`), 0, 9자리 초과 숫자, 항목 상한 초과는 None으로 거부한다."""
    m = ROUND_SPEC.match(coord)
    if m is None:
        return None
    parts = m["spec"].split(",")
    if len(parts) > MAX_ROUND_SPEC_ITEMS:
        return None
    ranges: list[tuple[int, int]] = []
    for part in parts:
        im = _ROUND_ITEM.match(part)
        if im is None or len(im["first"]) > 9 or (im["last"] and len(im["last"]) > 9):
            return None
        first, last = int(im["first"]), int(im["last"] or im["first"])
        if first < 1 or last < first or last > MAX_ROUND_NUMBER:
            return None
        ranges.append((first, last))
    return m["record"], ranges


def expand_round_coord(coord: str, have) -> tuple[str, list[int]] | None:
    """좌표가 가리키는 모든 라운드가 `have`에 실재할 때만 `(기록, 정렬된 고유 번호 목록)`을 돌려준다.
    범위 내 결번·없는 라운드·초대형 범위(`#1–999999999999`)는 전개 전에 거부한다."""
    parsed = parse_round_coord(coord)
    if parsed is None or not have:
        return None
    record, ranges = parsed
    nums: set[int] = set()
    for first, last in ranges:
        if first not in have or last not in have or last - first + 1 > len(have):
            return None
        for n in range(first, last + 1):
            if n not in have:
                return None
            nums.add(n)
    return record, sorted(nums)


def format_round_coord(record: str, numbers) -> str:
    """라운드 번호 집합을 `<기록>#12,45–47,88` 정본 좌표로 접는다(오름차순·중복 제거·인접 범위화)."""
    ordered = sorted({int(n) for n in numbers if int(n) >= 1})
    if not ordered:
        raise ValueError("Missing round number")
    runs: list[str] = []
    start = prev = ordered[0]
    for n in ordered[1:]:
        if n == prev + 1:
            prev = n
        else:
            runs.append(str(start) if start == prev else f"{start}–{prev}")
            start = prev = n
    runs.append(str(start) if start == prev else f"{start}–{prev}")
    return f"{record}#{','.join(runs)}"


class Records:
    """인용 기록의 이름 색인. 한 번 훑어 여러 좌표를 해석한다 — 검증기는 근거 줄마다
    파일 목록을 다시 읽지 않는다.

    좌표의 기록 자리(`canonical`·`raw_file`)도 이 색인 위에서 경로마다 한 번만 찾는다. 별칭
    판정(`_record_pair`)은 디렉터리를 통째로 읽어야 하므로, 좌표마다 새로 찾으면 근거 줄 수 ×
    기록 수만큼 항목을 훑는다. 그래서 이것은 **읽기 하나의 스냅숏**이다 — 들고 있는 동안
    쓴 기록은 보이지 않을 수 있으니, 쓰기를 사이에 두고 이어 쓰지 않는다.

    색인은 루트 `_cited/.records/`의 기록이다. `legacy`는 이관(`osk doctor --migrate`)만 준다 — 옛
    자리와 `.md` 저장본의 기록도 같은 이름으로 싣고 그 자리로 해소한다(`locate_record`)."""

    def __init__(self, vault: Vault, *, legacy: bool = False):
        self.vault, self.legacy = vault, legacy
        self._listings: dict[Path, naming.Listing] = {}
        self._canonical: dict[str, Path] = {}
        self._raw_files: dict[str, Path] = {}
        self._spaces: dict[str, tuple] = {}
        self.names: set[str] = {record_name(f) for f in (*all_record_files(vault),
                                                         *(legacy_record_files(vault) if legacy else ()))}
        self.hexes: dict[str, list[str]] = {}
        for name in self.names:
            m = HASHED.match(name)
            if m:
                self.hexes.setdefault(m["hex"], []).append(name)
        self._files: dict[str, Path] = {}
        self._rounds: dict[Path, set[int]] = {}
        self._round_headers: dict[Path, dict[int, dict]] = {}
        self._round_dates: dict[Path, dict[int, str]] = {}

    def listing(self, d: Path) -> naming.Listing:
        """디렉터리 하나의 항목 — 처음 물을 때 한 번 읽는다."""
        if d not in self._listings:
            self._listings[d] = naming.Listing(d)
        return self._listings[d]

    def canonical(self, path: str) -> Path:
        """기록 좌표의 경로 부분 → 정본 파일(`canonical_ref`의 기록 자리)."""
        if path not in self._canonical:
            self._canonical[path] = _canonical_file(self.vault, path, self.listing, legacy=self.legacy)
        return self._canonical[path]

    def raw_file(self, path: str) -> Path:
        """`raw_file`과 같은 해소 — 같은 경로는 한 번만 찾는다."""
        if path not in self._raw_files:
            self._raw_files[path] = raw_file(self.vault, path, self.listing, legacy=self.legacy)
        return self._raw_files[path]

    def space(self, path: str) -> tuple:
        """그 기록 파일의 소속(`placement.space_of`) — 판정이 `resolve()`를 부르므로 경로마다 한 번만."""
        if path not in self._spaces:
            self._spaces[path] = placement.space_of(self.vault, self.raw_file(path))
        return self._spaces[path]

    def find(self, record: str) -> list[str]:
        """좌표의 기록 부분 → 그에 맞는 기록 이름들. 줄인 해시는 앞자리가 같은 해시 이름의
        기록 모두이고, 그 밖은 같은 이름 하나다."""
        if record in self.names:
            return [record]
        if PREFIX.match(record):
            return sorted(n for h, names in self.hexes.items() if h.startswith(record) for n in names)
        return []

    def short(self, record: str) -> str:
        """근거 줄에 쓸 기록 표기 — 해시 이름은 다른 기록과 갈리는 가장 짧은 앞자리(8자
        이상)이고, 해시 이름이 아닌 옛 기록은 이름 그대로다."""
        m = HASHED.match(record)
        if not m:
            return record
        mine = m["hex"]
        others = [h for h in self.hexes if h != mine]
        n = 8
        while n < 32 and any(h.startswith(mine[:n]) for h in others):
            n += 1
        return mine[:n]

    def file(self, record: str) -> Path:
        """좌표의 기록 부분 → 기록 파일. 줄인 해시·옛 이름·전체 경로를 받는다."""
        if record not in self._files:
            if "/" in record:
                self._files[record] = self.raw_file(record)
            else:
                names = self.find(record)
                if len(names) != 1:
                    raise WriteError("Record not found" if not names else "Ambiguous coordinate",
                                           [f"{len(names)} records match `{record}`"
                                            + (f": {names[:3]}" if names else "")])
                found = locate_record(self.vault, names[0], self.listing, legacy=self.legacy)
                if found is None:
                    raise WriteError("Record not found", [f"`{record}`"])
                self._files[record] = found
        return self._files[record]

    def rounds(self, path: Path) -> set[int]:
        """기록에 실재하는 라운드 — 한 기록을 인용한 근거 줄이 많아도 한 번만 읽는다."""
        if path not in self._rounds:
            self._rounds[path] = set(rounds(read_exact(path)))
        return self._rounds[path]

    def round_headers(self, path: Path) -> dict[int, dict]:
        """기록의 라운드 번호 → 인용 머리말 — 파일마다 한 번만 읽는다."""
        if path not in self._round_headers:
            text = read_exact(path)
            headers = {}
            for i, (start, end) in round_spans(text).items():
                try:
                    if hdr := cited_header(text[start:end]):
                        headers[i] = hdr
                except ValueError:
                    continue
            self._round_headers[path] = headers
        return self._round_headers[path]

    def round_dates(self, path: Path) -> dict[int, str]:
        """기록의 라운드 번호 → 인용 머리말의 `turn_date` — 파일마다 한 번만 읽는다."""
        if path not in self._round_dates:
            dates = {}
            for i, hdr in self.round_headers(path).items():
                day = hdr.get("turn_date")
                if isinstance(day, str) and DATE_RE.fullmatch(day):
                    dates[i] = day
            self._round_dates[path] = dates
        return self._round_dates[path]

    def claude_turn_key(self, path: Path, index: int) -> tuple[str, str, str] | None:
        """인용 라운드가 Claude UUID 원본 턴이면 `(harness, turn_uuid, user_sha256)`, 아니면 None."""
        hdr = self.round_headers(path).get(index)
        if not hdr or hdr.get("harness") != "claude":
            return None
        turn, usha = hdr.get("turn"), hdr.get("user_sha256")
        if isinstance(turn, str) and UUID_RE.fullmatch(turn) and isinstance(usha, str) and usha:
            return ("claude", turn, usha)
        return None


def record_name(path: Path | str) -> str:
    """기록 파일 → 기록 이름(긴 이름은 디렉터리가 이름이다)."""
    p = Path(path)
    return p.parent.name if p.name == "record.txt" else p.stem


def coordinate(vault: Vault, path: Path | str, index: int, records: Records | None = None) -> str:
    """기록 파일과 라운드 → 근거 줄 좌표(Mechanism §8 9항)."""
    return f"{(records or Records(vault)).short(record_name(path))}#{index}"


def _read_one_round(vault: Vault, p: Path, rel: str, stored: str, index: int, budget: int,
                    view: str, query: str | None, sides: tuple[int, int] | None, records: Records) -> dict:
    chunk = recalled_text(stored)
    header = _display_header(stored)
    day = _turn_date(header)
    identity = {"ok": True, "path": rel, "index": index,
                "round_ref": canonical_ref(vault, f"{rel}#{index}"),
                "coordinate": coordinate(vault, p, index, records), "hash": round_hash(stored),
                **({"turn_date": day} if day else {})}
    if view == "review":
        return {**identity, **raw_view.project(chunk, budget, query, sides=sides, summarized=bool(header))}
    cut = len(chunk) > budget
    return {**identity, "view": "full",
            "chars": len(chunk), "truncated": cut,
            "text": chunk[:budget] if cut else chunk}


def _resolve_read_target(ref: str) -> tuple[str, int | None, str | None]:
    """`ref` → `(기록 경로/이름, 단건 index 또는 None, 복수 라운드 bare 좌표 또는 None)`."""
    bare = ref.strip()
    if bare.startswith("[[") and bare.endswith("]]"):
        bare = bare[2:-2].strip()
    parsed = parse_round_coord(bare)
    if parsed is not None:
        record, ranges = parsed
        if len(ranges) == 1 and ranges[0][0] == ranges[0][1]:
            return record, ranges[0][0], None
        return record, None, bare
    if ROUND_SPEC.match(bare):
        raise WriteError("Reversed or invalid round range",
                         [f"`{ref}` — List round numbers in ascending order, starting at 1 or higher (e.g. "
                          "#12, #45–47, #12,45–47,88)"])
    path, index = parse_ref(ref)
    return path, index, None


def _read_multi_rounds(vault: Vault, p: Path, rel: str, text: str, spans: dict, ref: str, bare: str,
                       max_chars: int, view: str, query: str | None, sides: tuple[int, int] | None,
                       records: Records) -> dict:
    expanded = expand_round_coord(bare, spans)
    if expanded is None:
        raise WriteError("Round not found",
                         [f"`{rel}` does not contain all the requested rounds (`{ref}`). Available rounds: "
                          f"{sorted(spans) if spans else 'None'}"])
    got = expanded[1]
    if len(got) == 1:
        n = got[0]
        return _read_one_round(vault, p, rel, text[spans[n][0]:spans[n][1]], n,
                               max_chars, view, query, sides, records)
    if max_chars // len(got) < 200:
        raise WriteError("Requested range exceeds the recall budget",
                         [f"`{ref}` — {len(got)} rounds will not fit within max_chars={max_chars}. Allow at "
                          "least 200 characters per round. Split the range or increase max_chars"])
    return {"ok": True, "path": rel, "range": [got[0], got[-1]], "indices": got,
            "rounds": [_read_one_round(vault, p, rel, text[spans[n][0]:spans[n][1]], n,
                                       max_chars // len(got), view, query, sides, records) for n in got]}


def read_round(vault: Vault, ref: str, max_chars: int = 20000, view: str = "full",
               query: str | None = None, *, sides: tuple[int, int] | None = None) -> dict:
    """좌표 하나를 연다. `index`가 없으면 그 기록의 **목차**를 낸다 — 전문을
    쏟지 않는 것이 기본값이어야 세션 기록 하나가 맥락을 삼키지 않는다.

    돌려주는 본문은 escape를 되돌린 것이다(Mechanism §8 3항 "회상할 때 이를
    되돌린다") — 기록에 남은 `\\## 3`은 원래 대화의 `## 3`이었다."""
    if view not in {"review", "full"}:
        raise ValueError("view must be review or full")
    # 근거 줄의 좌표(Mechanism §8 9항·§9 8항) — 줄인 해시·옛 기록 이름, 복수 라운드 `#12,45–47,88`
    path, index, multi = _resolve_read_target(ref)
    if query is not None and (view != "review" or index is None):
        raise ValueError("query requires view=review and an exact #N round")
    records = Records(vault)
    p = raw_file(vault, path) if "/" in path or "\\" in path else records.file(path)
    text = read_exact(p)
    rel = posix_rel(p, vault.root)
    spans = round_spans(text)

    if multi is not None:
        return _read_multi_rounds(vault, p, rel, text, spans, ref, multi, max_chars, view, query, sides, records)
    if index is None:
        # 목차의 `chars`는 **회상했을 때 오는 길이**다. 파일 위 원시 span 길이를
        # 내면 escape와 꼬리 개행만큼 어긋나, 예산을 재려고 목차를 본 호출자가
        # 실제 응답과 다른 수를 쥔다(감사 지적).
        return {"ok": True, "path": rel, "rounds": len(spans),
                "index": [{"index": i,
                           "chars": len(recalled_text(text[s:e])),
                           "preview": _preview(text[s:e])}
                          for i, (s, e) in sorted(spans.items())]}
    if index not in spans:
        raise WriteError(
            "Round not found",
            [f"Round {index} was not found in `{rel}`. Available rounds: {sorted(spans) if spans else 'None'}"])
    return _read_one_round(vault, p, rel, text[spans[index][0]:spans[index][1]], index,
                           max_chars, view, query, sides, records)


def list_records(vault: Vault) -> dict:
    """세션 기록 목록 — 좌표를 모를 때 여기서 시작한다. 루트 `_cited/.records/`의 기록이다."""
    out = []
    for f in all_record_files(vault):
        text = read_exact(f)
        out.append({"record": record_name(f), "path": posix_rel(f, vault.root),
                    "rounds": len(rounds(text)), "chars": len(text)})
    return {"ok": True, "scope": CITED, "records": out}
