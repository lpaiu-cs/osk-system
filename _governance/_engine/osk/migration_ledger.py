"""이행·수리 장부의 경로와 기존 Markdown 장부의 확장자 이관(Mechanism §5)."""
from __future__ import annotations

import os
import re
import subprocess
from datetime import date
from pathlib import Path

from . import core, placement
from .errors import WriteError
from .vault import Vault

TITLE = "Migration and repair ledgers .md → .txt (v6.3)"
_HOLDS = ".osk/migration-holds"
_TITLES = {
    "evidence-section": ("근거 절 이행", "관측 절 이행"),
    "observation-heading": ("관측 절 제목 이행",),
    "observation-dates": ("관측 줄 날짜 이행",),
    "fork-duplicates": ("포크 사본 중복 관측 줄 이행",),
    "cited-records": ("인용 기록 이관",),
    "evidence-repair": ("관측 절 수리",),
}
_STEM = re.compile(r"(" + "|".join(_TITLES) + r")-([0-9]{4}-[0-9]{2}-[0-9]{2})(?:-[1-9][0-9]*)?")


def events_path(vault: Vault) -> Path:
    path = vault.ledger / "migration" / "events.jsonl"
    if not core.canon_rel(vault.root, core.posix_rel(path, vault.root)):
        raise WriteError("Stopped because the migration ledger path contains a link")
    return path


def ignored_targets(vault: Vault, paths: list[str]) -> set[str]:
    """무시되는 .txt로 옮기면 동기화 때 원본 삭제만 전파된다."""
    if not paths or not (vault.root / ".git").exists():
        return set()
    try:
        proc = subprocess.run(["git", "check-ignore", "--stdin", "-z"], cwd=vault.root,
                              input=("\0".join(paths) + "\0").encode(), capture_output=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise WriteError("Could not check whether Git ignores the migration targets") from exc
    if proc.returncode not in (0, 1):
        raise WriteError("Could not check whether Git ignores the migration targets")
    return set(proc.stdout.decode().split("\0")) - {""}


def transform(vault: Vault, rel: str, before: str, data: bytes, rule: str, note: str) -> str:
    """Record the intended replacement before the atomic, hash-checked write."""
    after = core.sha256_bytes(data)
    core.ledger_append(events_path(vault), {
        "kind": "transform", "source": rel, "dest": rel, "before": before,
        "after": after, "rule": rule, "note": note})
    core.atomic_write(vault.root / rel, data, expect_hash=before)
    return after


def fresh(vault: Vault, stem: str) -> Path:
    """같은 날 앞서 쓴 장부와 아직 옮기지 않은 .md 장부의 자리를 비워 둔다."""
    folder = events_path(vault).parent
    taken = {p.name.casefold() for p in folder.iterdir()} if folder.is_dir() else set()
    name, k = stem, 1
    while f"{name}.txt" in taken or f"{name}.md" in taken:
        k += 1
        name = f"{stem}-{k}"
    dest = folder / f"{name}.txt"
    if ignored_targets(vault, [core.posix_rel(dest, vault.root)]):
        raise WriteError(f"Git ignores the migration ledger. Check the ignore rules: {dest.name}")
    return dest


def _references(vault: Vault) -> dict[str, str]:
    # 경로 좌표 외에 확장자를 생략한 위키 링크도 있어 장부 이름 자체를 찾는다.
    refs, errors = {}, []
    for path, _ in placement.iter_nodes(vault, errors):
        for match in _STEM.finditer(path.read_text(encoding="utf-8").casefold()):
            refs.setdefault(match[0], core.posix_rel(path, vault.root))
    if errors:
        raise WriteError("Could not check ledger references because some nodes could not be read")
    return refs


def _legacy(vault: Vault, path: Path, match: re.Match) -> dict | None:
    prefix, day = match.groups()
    rel = core.posix_rel(path, vault.root)
    if not core.canon_rel(vault.root, rel) or not path.is_file():
        return None
    data = path.read_bytes()
    try:
        date.fromisoformat(day)
        text = data.decode("utf-8-sig")
        lines = text.splitlines()
    except ValueError:
        return None
    conflict = any(s.startswith(("<<<<<<< ", "=======", ">>>>>>> ")) for s in lines)
    titles = {f"# {title} — {day}" for title in _TITLES[prefix]}
    if not titles.intersection(lines if conflict else lines[:1]):
        return None
    reason = ""
    if conflict or not re.search(r"^## 결과\r?\n(?:\r?\n)*- \S", text, re.MULTILINE):
        reason = "Ledger with no result summary or unresolved conflict markers"
    return {"path": rel, "before": core.sha256_bytes(data), "new": rel[:-3] + ".txt", "reason": reason}


def plan(vault: Vault) -> list[dict]:
    folder = events_path(vault).parent
    if not folder.is_dir():
        return []
    files = sorted(folder.iterdir())
    rows = [row for p in files if p.suffix == ".md" and (match := _STEM.fullmatch(p.stem))
            if (row := _legacy(vault, p, match))]
    if not rows:
        return []
    refs = _references(vault)
    ignored = ignored_targets(vault, [r["new"] for r in rows])
    taken = {p.name.casefold() for p in files}
    for row in rows:
        src, dst = vault.root / row["path"], vault.root / row["new"]
        if row["new"] in ignored:
            row["reason"] = "Git ignores the target ledger. Check the ignore rules"
        elif src.stem in refs:
            row["reason"] = f"Nodes reference this ledger — {refs[src.stem]}"
        elif dst.name in taken and not (core.canon_rel(vault.root, row["new"]) and dst.exists() and src.samefile(dst)):
            row["reason"] = f"A target with the same name already exists — {dst.name}"
        if row["reason"]:
            row["new"] = None
    return rows


def _move(vault: Vault, row: dict) -> None:
    src = vault.root / row["path"]
    digest = row["before"]
    if not core.canon_rel(vault.root, row["path"]) or core.sha256_file(src) != digest:
        raise WriteError(f"Ledger changed during migration — {src.name}")
    event = core.ledger_append(events_path(vault), {"kind": "move", "source": row["path"], "dest": row["new"],
                                                   "before": digest, "after": digest, "rule": TITLE})
    if not core.canon_rel(vault.root, row["path"]) or core.sha256_file(src) != digest:
        raise WriteError(f"Ledger changed after logging the move — {src.name}")
    move_file(vault, event)


def _finish(vault: Vault, held: Path, event: dict) -> None:
    dst = vault.root / event["dest"]
    if (not core.canon_rel(vault.root, core.posix_rel(held, vault.root))
            or not core.canon_rel(vault.root, event["dest"]) or not dst.is_file()
            or core.sha256_file(dst) != event["before"] or not held.samefile(dst)):
        raise WriteError(f"Migration changed. Check {event['dest']} and the saved original at {held}")
    held.unlink()
    core.fsync_dir(held.parent)


def recover_moves(vault: Vault) -> None:
    """Only remove a private hold if its durable destination is still the audited file."""
    folder = vault.root / _HOLDS
    if not folder.exists():
        return
    with core.mutation_lock(vault):
        if not core.canon_rel(vault.root, _HOLDS):
            raise WriteError("Unexpected link in the migration holding directory")
        pending = list(folder.iterdir())
        if not pending:
            return
        events = {r.get("rid"): r for r in core.ledger_read(events_path(vault)) if r.get("kind") == "move"}
        for held in pending:
            event = events.get(held.name)
            if not event or not isinstance(event.get("dest"), str) or not event.get("before"):
                raise WriteError(f"Missing migration audit. Check the saved original at {held}")
            _finish(vault, held, event)


def move_file(vault: Vault, event: dict) -> None:
    """POSIX rename은 대상을 덮는다. 링크 직후 중단됐다면 같은 파일일 때만 마저 옮긴다."""
    src, dst = vault.root / event["source"], vault.root / event["dest"]
    digest = event["before"]
    core.mkdirs_durable(dst.parent)
    if os.name == "nt" and not dst.exists():
        src.rename(dst)  # Windows refuses an existing destination and may lack hard links.
    else:
        try:
            os.link(src, dst)
        except FileExistsError:
            if not core.canon_rel(vault.root, event["dest"]) or not src.samefile(dst):
                raise WriteError(f"Migration destination changed — {dst.name}")
        core.fsync_dir(dst.parent)
        # Claim the source atomically. An editor can replace its public name at any time.
        held = vault.root / _HOLDS / event["rid"]
        if not core.canon_rel(vault.root, core.posix_rel(held, vault.root)) or held.exists():
            raise WriteError(f"Unsafe migration holding path: {held}")
        core.mkdirs_durable(held.parent)
        src.rename(held)
        core.fsync_dir(held.parent)
        core.fsync_dir(src.parent)
        try:
            _finish(vault, held, event)
        except WriteError:
            if not src.exists() and core.canon_rel(vault.root, event["source"]) and not held.is_symlink():
                os.link(held, src)
                core.fsync_dir(src.parent)
                held.unlink()
                core.fsync_dir(held.parent)
                raise WriteError(f"Migration changed. The source was restored: {src.name}")
            raise
    if core.sha256_file(dst) != digest:
        raise WriteError(f"Migration failed — the hashes did not match after the move: {dst.name}")
    if src.exists():
        raise WriteError(f"An editor recreated the source. Both files were kept: {src.name}")


def apply(vault: Vault, expect: list) -> dict:
    with core.mutation_lock(vault):
        rows = plan(vault)
        todo = [r for r in rows if r["new"]]
        if [[r["path"], r["before"]] for r in todo] != expect:
            raise WriteError("The ledger migration plan changed during this run. Nothing was moved")
        day = core.now_kst()[:10]
        manifest = fresh(vault, f"migration-ledgers-{day}")
        head = [f"# {TITLE} — {day}", "", "## Targets", ""]
        for r in rows:
            dest = r["new"] or f"Deferred — {r['reason']}"
            head.append(f"- {r['path']} → {dest} ({r['before']})")
        core.atomic_create(manifest, "\n".join(head).encode())
        for row in todo:
            _move(vault, row)
        held = len(rows) - len(todo)
        head.extend(["", "## Results", "", f"- Migrated {len(todo)} ledgers · deferred {held}", ""])
        core.atomic_write(manifest, "\n".join(head).encode())
        return {"ok": True, "count": len(todo), "holds": held, "manifest": core.posix_rel(manifest, vault.root)}
