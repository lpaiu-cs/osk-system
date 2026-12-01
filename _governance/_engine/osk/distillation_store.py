"""osk.distillation_store — 로컬 증류 저널의 저장·순회·기계적 편집 승계.

증류 작업 저널(`osk-distillation-*.json`)의 파일 경로·직렬화·승계 갱신만 떼어 저장소 층(STORE)에
둔다. 관측 날짜 이행(`evidence_migration`)과 노드 개명 백링크 갱신(`node_moves`)이 순환 의존 없이
미ACK 로컬 영수증을 이어 적는다.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import nodefile, prose
from .core import local_lock_path, sha256_bytes
from .errors import WriteError
from .vault import Vault


def job_path(vault: Vault, key: str) -> Path:
    if not isinstance(key, str) or not key.strip() or len(key) > 256:
        raise WriteError("distill.key must be a nonempty stable key (<=256 characters)")
    digest = hashlib.sha256((str(vault.root) + "\0" + key).encode()).hexdigest()
    return local_lock_path("osk-distillation-" + digest + ".json", vault.root).with_suffix(".json")


def load(vault: Vault, key: str) -> dict | None:
    path = job_path(vault, key)
    if not path.exists():
        return None
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
        if job["key"] != key or job["version"] not in (1, 2):
            raise ValueError("job identity mismatch")
        return job
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise WriteError("distillation journal is unreadable; pending", [str(e)]) from e


def save(vault: Vault, job: dict) -> None:
    # This is operational state outside the tracked graph, not a node write.
    nodefile.write_file(job_path(vault, job["key"]),
                        json.dumps(job, ensure_ascii=False, sort_keys=True).encode())


def iter_jobs(vault: Vault):
    """이 저장소 루트에 속한 유효 v1/v2 로컬 증류 저널 `(경로, job)`을 순회한다."""
    probe = job_path(vault, "inventory")
    digest = hashlib.sha256((str(vault.root) + "\0inventory").encode()).hexdigest()
    pattern = probe.name.replace(digest, "*")
    for path in sorted(probe.parent.glob(pattern)):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (not isinstance(job, dict) or not isinstance(job.get("key"), str)
                or job.get("version") not in (1, 2) or job_path(vault, job["key"]) != path):
            continue
        yield path, job


def _carry_target(target: dict, old_hash: str, new_hash: str, repl: dict[str, str]) -> bool:
    if target.get("paragraphs"):
        new_paras = sorted({repl.get(h, h) for h in target["paragraphs"]})
        changed = new_paras != target["paragraphs"]
        if changed:
            target["paragraphs"] = new_paras
        if target.get("hash") == old_hash and old_hash != new_hash:
            target["hash"] = new_hash
            changed = True
        return changed
    if target.get("hash") == old_hash and old_hash != new_hash:
        target["hash"] = new_hash
        return True
    return False


def _carry_sources(sources, node_id: str, old_hash: str, new_hash: str) -> bool:
    changed = False
    for src in sources if isinstance(sources, list) else ():
        if isinstance(src, dict) and src.get("id") == node_id and src.get("hash") == old_hash:
            if old_hash != new_hash:
                src["hash"] = new_hash
                changed = True
    return changed


def carry_date_fix(vault: Vault, node_id: str, old_hash: str, new_hash: str,
                   line_pairs: list[tuple[str, str]]) -> int:
    """관측 줄 날짜 이행(#442)이 바꾼 줄을 이 저장소의 로컬 증류 저널에 이어 적는다.
    보존된 주장과 출처는 그대로인데 관측 줄 날짜만 교정돼 미ACK 영수증이 깨지는 일을 막는다.
    대상(`target`)뿐 아니라 이행 전 해시와 일치하는 출처(`sources[]`) 해시도 함께 잇는다."""
    repl = {sha256_bytes(old.strip().encode()): sha256_bytes(new.strip().encode())
            for old, new in line_pairs if old.strip() != new.strip()}
    if not repl:
        return 0
    updated = 0
    for _path, job in iter_jobs(vault):
        target = job.get("target")
        t_ok = (isinstance(target, dict) and target.get("id") == node_id
                and _carry_target(target, old_hash, new_hash, repl))
        s_ok = _carry_sources(job.get("sources"), node_id, old_hash, new_hash)
        if t_ok or s_ok:
            save(vault, job)
            updated += 1
    return updated


def _segment_repl(old_body: str, rewrite_fn) -> dict[str, str]:
    repl = {}
    for seg in prose.segment_texts(old_body):
        new_seg, changed = rewrite_fn(seg)
        if changed and new_seg != seg:
            repl[sha256_bytes(seg.encode())] = sha256_bytes(new_seg.encode())
    return repl


def _rename_job_refs(job: dict, renamed_id: str, new_name: str, new_path: str) -> bool:
    changed = False
    target = job.get("target")
    if isinstance(target, dict) and target.get("id") == renamed_id:
        if target.get("name") != new_name or target.get("path") != new_path:
            target["name"] = new_name
            target["path"] = new_path
            changed = True
    for src in job.get("sources") if isinstance(job.get("sources"), list) else ():
        if isinstance(src, dict) and src.get("id") == renamed_id:
            if src.get("name") != new_name or src.get("path") != new_path:
                src["name"] = new_name
                src["path"] = new_path
                changed = True
    return changed


def carry_rename(vault: Vault, renamed_id: str, new_name: str, new_path: str,
                 mechanical_changes: list[dict], rewrite_fn) -> int:
    """노드 개명과 기계적 백링크 갱신을 로컬 증류 저널에 이어 적는다(#442).

    - 개명된 노드의 `target`/`sources` 이름·경로를 새 값으로 맞춘다(본문 의미 수정이 함께 있었다면
      해시·문단은 건드리지 않는다).
    - 기계적 링크 철자만 바뀐 노드(`mechanical_changes`)는 바뀐 문단 해시와 파일 해시를 잇는다."""
    by_id = {c["id"]: (c["old_hash"], c["new_hash"], _segment_repl(c["old_body"], rewrite_fn))
             for c in mechanical_changes if c.get("id")}
    updated = 0
    for _path, job in iter_jobs(vault):
        changed = _rename_job_refs(job, renamed_id, new_name, new_path)
        target = job.get("target")
        if isinstance(target, dict) and target.get("id") in by_id:
            oh, nh, repl = by_id[target["id"]]
            if _carry_target(target, oh, nh, repl):
                changed = True
        for nid, (oh, nh, _repl) in by_id.items():
            if _carry_sources(job.get("sources"), nid, oh, nh):
                changed = True
        if changed:
            save(vault, job)
            updated += 1
    return updated
