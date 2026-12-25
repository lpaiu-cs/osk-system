"""osk.distillation_store — 로컬 증류 저널의 저장·순회·기계적 편집 승계.

증류 작업 저널(`osk-distillation-*.json`)의 파일 경로·직렬화·승계 갱신만 떼어 저장소 층(STORE)에
둔다. 관측 날짜 이행(`evidence_migration`)과 노드 개명(`node_moves`)이 순환 의존 없이
미ACK 로컬 영수증을 이어 적는다.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

from . import contract, evidence, nodefile, person_review, placement, prose, raw
from .core import local_lock_path, mutation_lock, posix_rel, sha256_bytes, sha256_file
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


def close_target(vault: Vault, node_id: str) -> None:
    """사용자가 잊으라고 한 노드를 쓰던 저널을 끝낸다. 지우지 않고 표시만 남긴다 — 저널이 없으면 같은 요청이
    되풀이될 때 새 작업으로 보고 잊은 노드를 다시 만든다."""
    for _path, job in iter_jobs(vault):
        if isinstance(job.get("target"), dict) and job["target"].get("id") == node_id:
            save(vault, {**job, "deleted": True})


def _carry_target(target: dict, old_hash: str, new_hash: str, repl: dict[str, str | list[str]],
                  *, main_repl: dict[str, str | list[str]] | None = None,
                  main_prose_hash_pair: tuple[str, str] | None = None) -> bool:
    is_main = target.get("paragraphs_scope") == "main_prose"
    changed = False
    if target.get("paragraphs"):
        use_repl = main_repl if (is_main and main_repl is not None) else repl
        heirs = {h: [new] if isinstance(new, str) else new for h, new in use_repl.items()}
        new_paras = sorted({new for h in target["paragraphs"] for new in heirs.get(h, (h,))})
        if new_paras != target["paragraphs"]:
            target["paragraphs"] = new_paras
            changed = True
    elif is_main and main_prose_hash_pair is not None:
        old_mph, new_mph = main_prose_hash_pair
        if target.get("main_prose_hash") == old_mph and old_mph != new_mph:
            target["main_prose_hash"] = new_mph
            changed = True
    if target.get("hash") == old_hash and old_hash != new_hash:
        target["hash"] = new_hash
        changed = True
    return changed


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
    """관측 줄 날짜 이행(#442)이 바꾼 줄을 이 저장소의 로컬 증류 저널에 이어 적는다 — 한 줄이 한 줄로
    바뀐 것이다(`carry_units`). `main_prose` 결속 저널의 문단·해시는 관측 절 밖이므로 건드리지 않는다."""
    return carry_units(vault, node_id, old_hash, new_hash, [(old, [new]) for old, new in line_pairs],
                       obs_only=True)


def carry_units(vault: Vault, node_id: str, old_hash: str, new_hash: str,
                units: list[tuple[str, list[str]]], *, obs_only: bool = False) -> int:
    """기계적 변환이 바꾼 보존 단위를 이 저장소의 로컬 증류 저널에 이어 적는다 — `(옛 단위, 그것을 잇는
    단위들)`. 보존된 주장과 출처는 그대로인데 단위의 글만 달라져 미ACK 영수증이 깨지는 일을 막는다. 한
    단위를 여럿이 이으면 그 전부를 적는다. 대상(`target`)뿐 아니라 이행 전 해시와 일치하는 출처
    (`sources[]`) 해시도 함께 잇는다."""
    repl = {sha256_bytes(old.strip().encode()): [sha256_bytes(new.strip().encode()) for new in news]
            for old, news in units if [old.strip()] != [new.strip() for new in news]}
    if not repl:
        return 0
    updated = 0
    for _path, job in iter_jobs(vault):
        prev_target = copy.deepcopy(job.get("target"))
        prev_sources = copy.deepcopy(job.get("sources"))
        target = job.get("target")
        t_ok = (isinstance(target, dict) and target.get("id") == node_id
                and _carry_target(target, old_hash, new_hash, repl,
                                  main_repl={} if obs_only else None))
        s_ok = _carry_sources(job.get("sources"), node_id, old_hash, new_hash)
        if t_ok or s_ok:
            _record_revert_snapshot(job, prev_target, prev_sources)
            save(vault, job)
            updated += 1
    return updated


def _segment_repl(old_body: str, rewrite_fn, *, main_only: bool = False) -> dict[str, str]:
    src_body = prose.main_prose(old_body) if main_only else old_body
    repl = {}
    for seg in prose.segment_texts(src_body):
        new_seg, changed = rewrite_fn(seg)
        if changed and new_seg != seg:
            repl[sha256_bytes(seg.encode())] = sha256_bytes(new_seg.encode())
    return repl


def _rewritten_main_prose_hashes(old_body: str, rewrite_fn) -> tuple[str, str] | None:
    old_mp = prose.main_prose(old_body)
    rewritten, changed = rewrite_fn(old_mp)
    return (prose.main_prose_digest(old_body), prose.main_prose_digest(rewritten)) if changed else None


def _rename_job_refs(job: dict, renamed_id: str, new_name: str, new_path: str) -> bool:
    changed = False
    for key in ("target", "hub"):
        rec = job.get(key)
        if isinstance(rec, dict) and rec.get("id") == renamed_id:
            if rec.get("name") != new_name or rec.get("path") != new_path:
                rec["name"] = new_name
                rec["path"] = new_path
                changed = True
    for src in job.get("sources") if isinstance(job.get("sources"), list) else ():
        if isinstance(src, dict) and src.get("id") == renamed_id:
            if src.get("name") != new_name or src.get("path") != new_path:
                src["name"] = new_name
                src["path"] = new_path
                changed = True
    return changed


def _carry_hub_hash(hub, node_id: str, old_hash: str, new_hash: str) -> bool:
    if isinstance(hub, dict) and hub.get("id") == node_id and hub.get("hash") == old_hash and old_hash != new_hash:
        hub["hash"] = new_hash
        return True
    return False


def _record_revert_snapshot(job: dict, prev_target, prev_sources, prev_hub=None) -> None:
    snaps = job.setdefault("rename_snapshots", [])
    eid = job.get("provenance_event_id")
    snap = {"target": prev_target, "sources": prev_sources,
            **({"hub": prev_hub} if prev_hub is not None else {}),
            **({"provenance_event_id": eid} if isinstance(eid, str) and eid else {})}
    if not isinstance(snaps, list):
        snaps = job["rename_snapshots"] = []
    if not snaps or snaps[-1] != snap:
        snaps.append(snap)
        if len(snaps) > 16:
            del snaps[:-16]


def carry_hash_change(vault: Vault, node_id: str, old_hash: str, new_hash: str) -> int:
    """기계적 허브 정리 등으로 해시만 바뀐 노드를 완료된 로컬 증류 저널에 이어 적는다."""
    if not node_id or old_hash == new_hash:
        return 0
    updated = 0
    for _path, job in iter_jobs(vault):
        prev_target = copy.deepcopy(job.get("target"))
        prev_sources = copy.deepcopy(job.get("sources"))
        prev_hub = copy.deepcopy(job.get("hub"))
        target = job.get("target")
        t_ok = (isinstance(target, dict) and target.get("id") == node_id
                and _carry_target(target, old_hash, new_hash, {}))
        s_ok = _carry_sources(job.get("sources"), node_id, old_hash, new_hash)
        h_ok = _carry_hub_hash(job.get("hub"), node_id, old_hash, new_hash)
        if t_ok or s_ok or h_ok:
            _record_revert_snapshot(job, prev_target, prev_sources, prev_hub)
            save(vault, job)
            updated += 1
    return updated


def _apply_moved_refs(job: dict, moved_refs: dict[str, tuple[str, str]],
                      by_id: dict[str, tuple[str, str, dict[str, str], dict[str, str], tuple[str, str] | None]]) -> bool:
    changed = False
    for nid, (m_name, m_path) in moved_refs.items():
        if _rename_job_refs(job, nid, m_name, m_path):
            changed = True
    target = job.get("target")
    if isinstance(target, dict) and target.get("id") in by_id:
        oh, nh, repl, main_repl, mph_pair = by_id[target["id"]]
        if _carry_target(target, oh, nh, repl, main_repl=main_repl, main_prose_hash_pair=mph_pair):
            changed = True
    for nid, (oh, nh, _repl, _mrepl, _mphp) in by_id.items():
        if _carry_sources(job.get("sources"), nid, oh, nh):
            changed = True
        if _carry_hub_hash(job.get("hub"), nid, oh, nh):
            changed = True
    return changed


def carry_rename(vault: Vault, renamed_id: str, new_name: str, new_path: str,
                 mechanical_changes: list[dict], rewrite_fn, *,
                 extra_moved: dict[str, tuple[str, str]] | None = None) -> int:
    """노드 개명과 기계적 역참조 갱신을 완료된 로컬 증류 저널에 이어 적는다(#442).

    반려(revert) 시 이전 영수증 상태를 정확히 되돌릴 수 있도록 개명 직전의
    `(target, sources, hub)` 스냅숏을 로컬 저널에 보관한다."""
    by_id = {c["id"]: (c["old_hash"], c["new_hash"],
                       _segment_repl(c["old_body"], rewrite_fn),
                       _segment_repl(c["old_body"], rewrite_fn, main_only=True),
                       _rewritten_main_prose_hashes(c["old_body"], rewrite_fn))
             for c in mechanical_changes if c.get("id")}
    moved_refs = {renamed_id: (new_name, new_path)}
    for nid, (m_name, m_path) in (extra_moved or {}).items():
        if nid and nid not in moved_refs:
            moved_refs[nid] = (m_name, m_path)
    updated = 0
    for _path, job in iter_jobs(vault):
        prev_target = copy.deepcopy(job.get("target"))
        prev_sources = copy.deepcopy(job.get("sources"))
        prev_hub = copy.deepcopy(job.get("hub"))
        if _apply_moved_refs(job, moved_refs, by_id):
            _record_revert_snapshot(job, prev_target, prev_sources, prev_hub)
            save(vault, job)
            updated += 1
    return updated


def target_matches_bytes(target, path: Path, data: bytes) -> bool:
    if not isinstance(target, dict) or not target.get("id"):
        return False
    try:
        node = contract.parse_bytes(path, data)
    except ValueError:
        return False
    if node.id != target["id"]:
        return False
    if target.get("covered_by"):
        return prose.validate_covered_by(node.body, target["covered_by"])[1] is None
    if target.get("paragraphs_scope") == "main_prose":
        if target.get("paragraphs"):
            segs = {sha256_bytes(t.encode()) for t in prose.segment_texts(prose.main_prose(node.body))}
            return set(target["paragraphs"]) <= segs
        if target.get("main_prose_hash"):
            return prose.main_prose_digest(node.body) == target["main_prose_hash"]
        return False
    if target.get("paragraphs"):
        segs = {sha256_bytes(t.encode()) for t in prose.segment_texts(node.body)}
        return set(target["paragraphs"]) <= segs
    return sha256_bytes(data) == target.get("hash")


def uses_ledger_raw_proof(record: dict) -> bool:
    """원료 라운드 출처 증명을 원장 이벤트로 수행하는 Step 2 영수증인가."""
    if record.get("kind") == "covered":
        return True
    target = record.get("target") or {}
    return target.get("paragraphs_scope") == "main_prose" and bool(record.get("provenance_event_id"))


def unwrap_ref(ref: str) -> str:
    if not isinstance(ref, str) or not ref.strip():
        raise WriteError("distill source must be a nonempty reference")
    ref = ref.strip()
    return ref[2:-2].strip() if ref.startswith("[[") and ref.endswith("]]") else ref


def resolve_source(vault: Vault, ref: str, idx, records: raw.Records | None = None) -> dict:
    """증류 출처 참조(Scope/Domain 노드 또는 정확한 숫자 라운드 앵커)를 정규화·검증한다."""
    value = unwrap_ref(ref)
    if raw.is_native(value):
        raise WriteError(
            "For a native:... turn, call cite_round first, then pass the round_ref it returns.")
    if "#" in value:
        path, number = raw.parse_ref(value)
        if number is None:
            raise WriteError(
                "raw source requires an exact numeric round anchor (e.g., _cited/<record>.md#1 or 3cb03a1b#1)")
        # cite_round의 짧은 coordinate(예: 3cb03a1b#1)도 유일하면 자동 해소한다(#455).
        p = (records or raw.Records(vault)).file(path) if "/" not in path else raw.raw_file(vault, path)
        text = raw.read_exact(p)
        raw.next_index(text)  # duplicate/damaged rounds are not resolvable evidence
        span = raw.round_spans(text).get(number)
        if span is None:
            raise WriteError(
                "Source round not found. Check the number in the round_ref returned by cite_round or in the "
                "table of contents from read_cited.")
        # Trailing round separators are not evidence; later append must not
        # invalidate the unchanged round. Hash the full stored round, untruncated.
        source = {"ref": raw.canonical_ref(vault, f"{posix_rel(p, vault.root)}#{number}"),
                  "path": posix_rel(p, vault.root), "hash": raw.round_hash(text[span[0]:span[1]])}
        native = raw.cited_native(text[span[0]:span[1]])
        if native:
            source["native"] = native  # The cited original turn binds review receipts,
            words = raw.cited_header(text[span[0]:span[1]]).get("user_sha256")
            if words:
                source["native_user"] = words  # with the words it cited.
        return source
    p = nodefile.live_locate(vault, value, idx)
    if p is None or not p.is_file() or not (
            placement.space_of(vault, p)[0] in ("scope", "domain") or person_review.profile_note(vault, p)):
        raise WriteError(
            "source must identify a Scope or Domain node or a specific raw round. Check the node title or "
            "ID. For a conversation turn, call cite_round first.")
    node = contract.parse(p)
    if not prose.norm_body(node.body):
        raise WriteError("source node has no retained body")
    return {"ref": node.id, "path": posix_rel(p, vault.root), "hash": sha256_file(p),
            "id": node.id, "name": p.stem}


def cited_sources(vault: Vault, node, idx, *, legacy: bool = False,
                  records: raw.Records | None = None) -> set[str]:
    """노드가 다는 출처 — `derived-from`의 노드와 근거 절 줄이 가리키는 인용 라운드(헌법 제8조
    5·6항). `derived-from`에 남은 인용 라운드는 옛 형식이라 세지 않는다. `legacy`는 v1 작업의
    영수증만 준다 — 그 작업은 인용 라운드를 `derived-from`에 위키 표기로 다는 것으로 끝났다."""
    out = evidence.cited_rounds(vault, node.body, records)
    for ref in contract.stored_edges(node.meta.get("derived-from")):
        # resolve_source는 #이 있는 대상을 라운드로만 해석한다. 제외할 원문을 열지 않는다.
        if not legacy and "#" in ref:
            continue
        try:
            source = resolve_source(vault, ref, idx, records=records)
        except (WriteError, OSError, ValueError, TypeError):
            # An unrelated pre-existing citation need not be a valid new
            # distillation input. Only the requested evidence is certified.
            continue
        out.add(source["ref"])
    return out


def claude_uuid(ref: str) -> str | None:
    parts = ref.split(":", 3) if raw.is_native(ref) else []
    if len(parts) == 4 and parts[1] == "claude" and raw.UUID_RE.fullmatch(parts[3]):
        return parts[3]
    return None


def source_claude_key(source: dict) -> tuple[str, str, str] | None:
    uid = claude_uuid(source.get("native", ""))
    usha = source.get("native_user")
    return ("claude", uid, usha) if uid and isinstance(usha, str) and usha else None


def matches_review_turn(vault: Vault, source: dict, turns: dict) -> bool:
    """A stored round, the assigned original, or its Claude fork copy (#442)."""
    native = source.get("native")
    if native in turns and (not turns[native] or source.get("native_user") in (None, turns[native])):
        return True
    if raw.canonical_ref(vault, source["ref"]) in turns:
        return True
    key = source_claude_key(source)
    if not key:
        return False
    _, uid, user_hash = key
    return any(sha == user_hash and claude_uuid(ref) == uid for ref, sha in turns.items())


def node_claude_keys(vault: Vault, node, records: raw.Records) -> set[tuple[str, str, str]]:
    """노드 관측 절이 인용한 Claude UUID 턴 `(harness, turn_uuid, user_sha256)` 집합(#442)."""
    keys: set[tuple[str, str, str]] = set()
    for ref in evidence.cited_rounds(vault, node.body, records):
        path_s, idx_num = raw.parse_ref(ref)
        if idx_num is None:
            continue
        try:
            key = records.claude_turn_key(records.raw_file(path_s), idx_num)
        except (WriteError, OSError, ValueError):
            continue
        if key:
            keys.add(key)
    return keys


def sources_cited_in_node(vault: Vault, sources: list[dict], node, idx,
                          records: raw.Records | None = None, *, legacy: bool = False) -> bool:
    """`sources` 전부가 `node`에 인용돼 있는가 — 정확한 기록 좌표가 기본이며, 포크 중복 이행으로
    다른 기록의 같은 Claude `(UUID, user_sha256)` 줄로 합쳐진 경우에도 동일 턴으로 인정한다(#442).
    `legacy`는 `cited_sources`의 것이다."""
    recs = raw.Records(vault) if records is None else records
    kept = cited_sources(vault, node, idx, legacy=legacy, records=recs)
    missing = [s for s in sources if raw.canonical_ref(vault, s["ref"], recs) not in kept]
    if not missing:
        return True
    keys = node_claude_keys(vault, node, recs)
    return all((k := source_claude_key(s)) is not None and k in keys for s in missing)


DOMAIN_RAW_ERR = ("Domain nodes cannot directly distill or reaffirm citation records (raw rounds). Distill "
                  "them into Scope nodes first, then reference those nodes via derived-from (Constitution "
                  "Art. 8(3)).")


def has_domain_raw_violation(vault: Vault, target_path: Path, sources: list[dict]) -> bool:
    """Domain 대상에 원료 라운드(비노드) 출처를 직접 거는 헌법 제8조 3항 위반인가."""
    return (placement.space_of(vault, target_path)[0] == "domain"
            and any(isinstance(s, dict) and not s.get("id") for s in sources))


def profile_violation(vault: Vault, target: Path, sources: list[dict], key: str) -> bool:
    """Only synthesis and organization can cite profile notes, within the active profile.
    Synthesis can also cite project notes. `resolve_source` keeps out the user's own records."""
    # A conversation spanning installation or restart still needs all its turns for Scope.
    # Reuse the native turn identity already resolved from each citation.
    review = os.environ.get(person_review.ENV, "")
    if (review.startswith("scope-review-") and key.startswith(review + ":")
            and person_review.contains(vault, target.parent)):
        allowed = json.loads(os.environ.get(person_review.REFS_ENV) or "{}")
        if any(not matches_review_turn(vault, s, allowed) for s in sources):
            return True
    if key.startswith(person_review.ORGANIZATION):
        # A split can carry both original rounds and existing profile-note sources.
        return (not person_review.profile_note(vault, target) or not person_review.active_profile(vault)
                or any(s.get("id") and Path(s["path"]).parts[0] != vault.person for s in sources))
    if not key.startswith(person_review.SYNTHESIS):
        return any(s.get("id") and Path(s["path"]).parts[0] == vault.person for s in sources)
    return not (sources and all(s.get("id") for s in sources)
                and person_review.profile_note(vault, target) and person_review.active_law(vault))


def approved_blob_matches(vault: Vault, job: dict, entry_rel: str, blob: bytes, idx,
                          records: raw.Records | None = None) -> bool:
    """승인본 blob이 증류 저널의 내용 결속과 필수 출처 인용을 모두 충족하는가(Step 1·Step 2 공통 판정)."""
    if has_domain_raw_violation(vault, vault.root / entry_rel, job.get("sources") or []):
        return False
    if profile_violation(vault, vault.root / entry_rel, job["sources"], job["key"]):
        return False
    if not target_matches_bytes(job["target"], Path(entry_rel), blob):
        return False
    try:
        approved_node = contract.parse_bytes(Path(entry_rel), blob)
    except ValueError:
        return False
    srcs = [s for s in job["sources"] if s.get("id")] if uses_ledger_raw_proof(job) else job["sources"]
    return not srcs or sources_cited_in_node(vault, srcs, approved_node, idx, records)


def target_matches_disk(vault: Vault, target) -> bool:
    if not isinstance(target, dict) or not target.get("path") or not target.get("id"):
        return False
    p = nodefile.exact_rel_exists(vault, target["path"])
    if p is None:
        return False
    try:
        data = p.read_bytes()
    except OSError:
        return False
    return target_matches_bytes(target, p, data)


_target_matches_disk = target_matches_disk


def _source_matches_disk(vault: Vault, src) -> bool:
    if not isinstance(src, dict) or not src.get("id"):
        return True
    p = nodefile.exact_rel_exists(vault, src.get("path", ""))
    return p is not None and sha256_file(p) == src.get("hash")


def _mechanical_segment_repl(pre_b: bytes, post_b: bytes, *, main_only: bool = False) -> dict[str, str]:
    try:
        pre_body = contract.parse_bytes(Path("x.md"), pre_b).body
        post_body = contract.parse_bytes(Path("x.md"), post_b).body
    except ValueError:
        return {}
    if main_only:
        pre_body, post_body = prose.main_prose(pre_body), prose.main_prose(post_body)
    pre_segs, post_segs = prose.segment_texts(pre_body), prose.segment_texts(post_body)
    if len(pre_segs) != len(post_segs):
        return {}
    return {sha256_bytes(a.encode()): sha256_bytes(b.encode())
            for a, b in zip(pre_segs, post_segs) if a != b}


def _carry_target_on_revert(vault: Vault, target, mechanical: dict[str, tuple[bytes, bytes]]) -> dict | None:
    if not isinstance(target, dict):
        return None
    pair = mechanical.get(target.get("id") or "")
    if pair is None:
        return None
    pre_b, post_b = pair
    cand = copy.deepcopy(target)
    try:
        mph_pair = (prose.main_prose_digest(contract.parse_bytes(Path("x.md"), pre_b).body),
                    prose.main_prose_digest(contract.parse_bytes(Path("x.md"), post_b).body))
    except ValueError:
        mph_pair = None
    if not _carry_target(cand, sha256_bytes(pre_b), sha256_bytes(post_b),
                         _mechanical_segment_repl(pre_b, post_b),
                         main_repl=_mechanical_segment_repl(pre_b, post_b, main_only=True),
                         main_prose_hash_pair=mph_pair):
        return None
    return cand if _target_matches_disk(vault, cand) else None


def _restore_job_sources(vault: Vault, job: dict, snaps: list,
                         mechanical: dict[str, tuple[bytes, bytes]]) -> bool:
    sources = job.get("sources")
    if not isinstance(sources, list):
        return False
    changed = False
    for idx, src in enumerate(sources):
        if not isinstance(src, dict) or not src.get("id") or _source_matches_disk(vault, src):
            continue
        sid = src["id"]
        hit = next((cand for s in reversed(snaps) if isinstance(s, dict)
                    for cand in (s.get("sources") or ())
                    if isinstance(cand, dict) and cand.get("id") == sid and _source_matches_disk(vault, cand)),
                   None)
        if hit is not None:
            sources[idx] = copy.deepcopy(hit)
            changed = True
            continue
        pair = mechanical.get(sid)
        if pair is not None and src.get("hash") == sha256_bytes(pair[0]):
            cand = {**src, "hash": sha256_bytes(pair[1])}
            if _source_matches_disk(vault, cand):
                sources[idx] = cand
                changed = True
    return changed


def _hub_matches_disk(vault: Vault, hub) -> bool:
    if not isinstance(hub, dict) or not hub.get("id"):
        return True
    p = nodefile.exact_rel_exists(vault, hub.get("path", ""))
    return p is not None and sha256_file(p) == hub.get("hash")


def _restore_job_hub(vault: Vault, job: dict, snaps: list,
                     mechanical: dict[str, tuple[bytes, bytes]]) -> bool:
    hub = job.get("hub")
    if _hub_matches_disk(vault, hub):
        return False
    hit = next((s["hub"] for s in reversed(snaps)
                if isinstance(s, dict) and "hub" in s and _hub_matches_disk(vault, s.get("hub"))), None)
    if hit is not None:
        job["hub"] = copy.deepcopy(hit)
        return True
    if isinstance(hub, dict) and (pair := mechanical.get(hub.get("id") or "")) is not None:
        if hub.get("hash") == sha256_bytes(pair[0]):
            cand = {**hub, "hash": sha256_bytes(pair[1])}
            if _hub_matches_disk(vault, cand):
                job["hub"] = cand
                return True
    return False


def restore_on_revert(vault: Vault, mechanical: dict[str, tuple[bytes, bytes]] | None = None) -> int:
    """보호영역 반려로 개명·역참조 변경이 되돌려졌을 때 로컬 증류 저널을 복원·승계한다(#442).

    전체 상태가 과거 스냅숏과 일치하면 스냅숏을 복원하고, 독립 보호영역의 부분 반려처럼
    과거 어느 스냅숏에도 없던 조합이면 실제 기계적 역치환 바이트(`mechanical`)로 현재
    영수증의 문단·파일 해시를 승계한다."""
    mech = mechanical or {}
    restored = 0
    for _path, job in iter_jobs(vault):
        snaps = job.get("rename_snapshots")
        snaps_list = snaps if isinstance(snaps, list) else []
        if not snaps_list and not mech:
            continue
        prev_target = copy.deepcopy(job.get("target"))
        prev_sources = copy.deepcopy(job.get("sources"))
        prev_hub = copy.deepcopy(job.get("hub"))
        changed = False
        if not _target_matches_disk(vault, job.get("target")):
            hit = next((s["target"] for s in reversed(snaps_list)
                        if isinstance(s, dict) and _target_matches_disk(vault, s.get("target"))), None)
            if hit is None and mech:
                hit = _carry_target_on_revert(vault, job.get("target"), mech)
            if hit is not None:
                job["target"] = copy.deepcopy(hit)
                changed = True
        if _restore_job_sources(vault, job, snaps_list, mech):
            changed = True
        if _restore_job_hub(vault, job, snaps_list, mech):
            changed = True
        if changed:
            if mech:
                _record_revert_snapshot(job, prev_target, prev_sources, prev_hub)
            save(vault, job)
            restored += 1
    return restored


def _partition_legacy_target(target: dict, data: bytes, node) -> dict:
    paras = target["paragraphs"]
    main_body, obs_body = prose.split_observations(node.body)
    main_segs = {sha256_bytes(t.encode()) for t in prose.segment_texts(main_body)}
    obs_segs = {sha256_bytes(t.encode()) for t in prose.segment_texts(obs_body)}
    para_set = set(paras)
    if not (para_set <= (main_segs | obs_segs)):
        return {"status": "missing_paragraphs", "kept_main": [], "dropped_obs": []}
    if para_set <= main_segs:
        return {"status": "ready_main_prose", "kept_main": sorted(para_set), "dropped_obs": []}
    # 본문·관측 귀속은 원 쓰기 결과의 전체 파일 해시가 지금 디스크와 일치할 때만 확정한다(#491).
    if sha256_bytes(data) != target.get("hash"):
        return {"status": "uncertain_keep_legacy", "kept_main": [], "dropped_obs": []}
    kept_main = sorted(h for h in para_set if h in main_segs)
    dropped_obs = sorted(h for h in para_set if h not in main_segs and h in obs_segs)
    status = "ready_main_prose" if kept_main else "ready_obs_only"
    return {"status": status, "kept_main": kept_main, "dropped_obs": dropped_obs}


def classify_legacy_job(vault: Vault, job: dict) -> dict:
    """구형 영수증의 `main_prose` 전환 가능성을 보수적으로 판정한다(읽기 전용, #491 Step 1)."""
    key = job.get("key") if isinstance(job, dict) else None
    target = job.get("target") if isinstance(job, dict) else None
    if not isinstance(target, dict) or not target.get("path") or not target.get("id"):
        return {"key": key, "status": "missing_or_mismatch"}
    if target.get("paragraphs_scope"):
        return {"key": key, "node_id": target["id"], "status": "already_scoped"}
    if "paragraphs" not in target:
        return {"key": key, "node_id": target["id"], "status": "whole_file_legacy"}
    if not isinstance(target["paragraphs"], list) or not target["paragraphs"]:
        return {"key": key, "node_id": target["id"], "status": "empty_invalid"}
    p = nodefile.exact_rel_exists(vault, target["path"])
    if p is None:
        return {"key": key, "node_id": target["id"], "status": "missing_or_mismatch"}
    try:
        data = p.read_bytes()
        node = contract.parse_bytes(p, data)
    except (OSError, ValueError):
        return {"key": key, "node_id": target["id"], "status": "missing_or_mismatch"}
    if node.id != target["id"]:
        return {"key": key, "node_id": target["id"], "status": "missing_or_mismatch"}
    return {"key": key, "node_id": target["id"], **_partition_legacy_target(target, data, node)}


def dry_run_legacy_paragraphs(vault: Vault) -> dict:
    """저장소의 모든 로컬 증류 저널에 대해 구형 `paragraphs` 전환 가능성을 읽기 전용 집계한다(#491)."""
    counts: dict[str, int] = {}
    items: list[dict] = []
    for _path, job in iter_jobs(vault):
        res = classify_legacy_job(vault, job)
        counts[res["status"]] = counts.get(res["status"], 0) + 1
        items.append(res)
    return {"total": len(items), "counts": counts, "items": items}


def upgrade_legacy_paragraphs(vault: Vault, *, dry_run: bool = True) -> dict:
    """명시적 구형 영수증 전환(#491 Step 2a) — `ready_main_prose`로 안전 입증된 로컬 저널만
    `paragraphs_scope="main_prose"`로 전환한다. 읽기·검증 경로에서는 자동 호출하지 않는다."""
    if dry_run:
        return {**dry_run_legacy_paragraphs(vault), "dry_run": True, "upgraded": []}
    counts: dict[str, int] = {}
    upgraded: list[str] = []
    with mutation_lock(vault):
        for _path, job in iter_jobs(vault):
            res = classify_legacy_job(vault, job)
            counts[res["status"]] = counts.get(res["status"], 0) + 1
            if res["status"] == "ready_main_prose" and res.get("kept_main"):
                job["target"]["paragraphs"] = list(res["kept_main"])
                job["target"]["paragraphs_scope"] = "main_prose"
                save(vault, job)
                upgraded.append(job["key"])
    return {"total": sum(counts.values()), "counts": counts, "dry_run": False, "upgraded": upgraded}
