"""osk.hub_wiring — 이동 뒤 출발·도착 허브 링크의 반자동 정리(결정 2-A).

- 출발 허브(`remove`): 빠져나간 노드가 `- [[노드]]` 형태의 순수 단독 목록 줄로만 적혀 있으면
  엔진이 자동 제거한다(코드 블록·`# 관측` 절·하위 들여쓰기 자식 목록·설명/문장 줄은 보존).
  남은 문장·설명 줄은 건드리지 않고 원문 문단(`excerpts`)과 현재 해시(`hash`)를 응답에 동봉한다.
- 도착 허브(`add`): 엔진이 임의로 줄을 추가하지 않고 현재 목차·본문과 해시를 응답에 동봉해,
  이동을 수행한 모델이 직접 갈래(소제목)와 설명을 판단해 `update_node`로 기입하게 한다.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import (approvals, contract, distillation, distillation_store, graph, nodefile, placement, rechecks)
from .core import posix_rel, resolve_in_root, sha256_bytes, sha256_file
from .vault import Vault
from .naming import nfc

DEST_HUB_INLINE_CAP = 4000
_BARE_BULLET_RE = re.compile(r"^([ \t]*)[-*+][ \t]+\[\[([^\]|\r\n#]+)\]\]\s*$")
# 지울 노드의 목록 줄 — 그 노드 하나만 가리키면 딸린 설명도 그 노드의 것이다
_LISTING_RE = re.compile(r"^([ \t]*)[-*+][ \t]+\[\[([^\]|\r\n#]+)\]\](?:(?!\[\[).)*$")
_WIKILINK_RE = re.compile(r"!?\[\[([^\]|\r\n]+)(?:\|[^\]\r\n]*)?\]\]")


def _indent_width(ws: str) -> int:
    return len(ws.expandtabs(4))


def _matches_moved(vault: Vault, raw_target: str, moved_stems: set[str],
                   moved_paths: dict[str, tuple[Path, str]]) -> str | None:
    base = raw_target.partition("#")[0].strip()
    if not base:
        return None
    if "/" not in base:
        if base in moved_stems:
            return base
        key = nfc(base)
        return next((s for s in moved_stems if nfc(s) == key), None)
    p = resolve_in_root(vault, base)
    root_real = Path(os.path.realpath(vault.root))
    if p is None or Path(os.path.realpath(p)) == root_real:
        return None
    cands = [(Path(os.path.realpath(c)), c) for c in (p, p.with_name(p.name + ".md"))]
    for stem, (old_real, old_rel) in moved_paths.items():
        if any((cr.parent == old_real.parent and nfc(cr.name) == nfc(old_real.name))
               or (cr.is_relative_to(root_real) and posix_rel(cr, root_real) == old_rel)
               for cr, _ in cands):
            return stem
    return None


def _referenced_moved(vault: Vault, node: contract.Node, moved_stems: set[str],
                      moved_paths: dict[str, tuple[Path, str]]) -> set[str]:
    out = set()
    for t in node.wikilinks():
        hit = _matches_moved(vault, t, moved_stems, moved_paths)
        if hit is not None:
            out.add(hit)
    return out


def plan_hub_links(srcs: set[Path], dest: Path, moved: set[str], idx) -> list[dict]:
    """이동 전 참조 위상 검사·미결 이동 기록용 읽기 전용 허브 배선 계획."""
    out = []
    for h in sorted(srcs):
        hub = placement.hub_file(h)
        if hub is None:
            continue
        try:
            n = idx.node(hub)
        except (OSError, ValueError):
            continue
        linked = {nfc(contract.target_stem(t)) for t in n.wikilinks()}
        gone = sorted(s for s in moved if nfc(s) in linked)
        if gone:
            out.append({"hub": hub.stem, "remove": gone})
    dhub = placement.hub_file(dest)
    if dhub:
        try:
            have = {nfc(contract.target_stem(t)) for t in idx.node(dhub).wikilinks()}
            need = sorted(s for s in moved if nfc(s) not in have)
        except (OSError, ValueError):
            need = sorted(moved)
        if need:
            out.append({"hub": dhub.stem, "add": need})
    return out


def _has_continuation_or_children(chunks: list[tuple[int, str, bool, bool]], idx_i: int,
                                  base_indent: int) -> bool:
    """다음 줄이 같은 목록 항목의 문단 연속행(`cont=True`, lazy continuation 포함)이거나
    더 깊게 들여쓴 하위 목록/본문이면 단독 목록 줄이 아니다."""
    if idx_i + 1 < len(chunks) and chunks[idx_i + 1][3] and chunks[idx_i + 1][1].strip():
        return True
    for j in range(idx_i + 1, len(chunks)):
        raw_line = chunks[j][1].rstrip("\r\n")
        if not raw_line.strip():
            continue
        lead = len(raw_line) - len(raw_line.lstrip(" \t"))
        return _indent_width(raw_line[:lead]) > base_indent
    return False


def _collapse_removed_blanks(chunks: list[tuple[int, str, bool, bool]], removed: set[int]) -> list[str]:
    kept_idx = [i for i in range(len(chunks)) if i not in removed]
    out_idx: list[int] = []
    for i in kept_idx:
        is_blank = not chunks[i][1].strip()
        if is_blank and out_idx:
            prev_i = out_idx[-1]
            # 제거된 줄을 사이에 두고 빈 줄이 연달아 붙으면 한 줄만 남긴다.
            if not chunks[prev_i][1].strip() and any(prev_i < r < i for r in removed):
                continue
        out_idx.append(i)
    # 끝부분이 제거되면서 뒤에 남은 꼬리 빈 줄만 정리한다(frontmatter 직후 첫 빈 줄은 보존).
    while len(out_idx) > 1 and not chunks[out_idx[-1]][1].strip():
        last_i = out_idx[-1]
        if any(r > last_i for r in removed):
            out_idx.pop()
        else:
            break
    return [chunks[i][1] for i in out_idx]


def strip_bare_hub_lines(body_raw: str, vault: Vault, moved_stems: set[str],
                         moved_paths: dict[str, tuple[Path, str]],
                         line_re: re.Pattern = _BARE_BULLET_RE) -> tuple[str, list[str]]:
    """단독 목록 줄(`- [[노드]]`)만 골라 제거하고 `(새 본문, 제거된 대상 목록)`을 반환한다."""
    raw_chunks = re.findall(r"[^\n]*\n|[^\n]+", body_raw)
    md_info = list(contract.md_lines(body_raw))
    chunks = [(md_info[i][0], chunk, md_info[i][3], md_info[i][4]) for i, chunk in enumerate(raw_chunks)]
    ev = rechecks.evidence_span(body_raw)
    ev_start = ev[0] if ev else None
    removed_idx: set[int] = set()
    removed_stems: set[str] = set()
    for i, (offset, raw_chunk, code, _cont) in enumerate(chunks):
        if code or (ev_start is not None and offset >= ev_start):
            continue
        m = line_re.match(raw_chunk.rstrip("\r\n"))
        if not m:
            continue
        stem = _matches_moved(vault, m.group(2), moved_stems, moved_paths)
        if stem is None:
            continue
        if _has_continuation_or_children(chunks, i, _indent_width(m.group(1))):
            continue
        removed_idx.add(i)
        removed_stems.add(stem)
    if not removed_idx:
        return body_raw, []
    return "".join(_collapse_removed_blanks(chunks, removed_idx)), sorted(removed_stems)


def _expand_nested_bullet(body: str, start: int, end: int) -> int:
    first_line = body[start:end].splitlines()[0] if start < end else ""
    m = re.match(r"^([ \t]*)[-*+][ \t]+", first_line)
    if not m:
        return end
    base = _indent_width(m.group(1))
    pos = end
    while pos < len(body):
        nl = body.find("\n", pos)
        nxt_start = len(body) if nl == -1 else nl + 1
        if nxt_start >= len(body):
            break
        nxt_end = body.find("\n", nxt_start)
        nxt_line = body[nxt_start:] if nxt_end == -1 else body[nxt_start:nxt_end]
        if not nxt_line.strip():
            break
        lead = len(nxt_line) - len(nxt_line.lstrip(" \t"))
        if _indent_width(nxt_line[:lead]) <= base:
            break
        end = len(body) if nxt_end == -1 else nxt_end
        pos = end
    return end


def _mask_code_spans(body: str) -> str:
    parts = contract.split_code(body)
    return "".join(seg if idx % 2 == 0 else (" " * len(seg)) for idx, seg in enumerate(parts))


def _extract_excerpts(body: str, vault: Vault, remaining: set[str],
                      moved_paths: dict[str, tuple[Path, str]]) -> list[dict]:
    masked = _mask_code_spans(body)
    excerpts, covered_end = [], -1
    for start, end in nodefile.paragraph_spans(body):
        if start < covered_end:
            continue
        end = _expand_nested_bullet(body, start, end)
        hits = set()
        for m in _WIKILINK_RE.finditer(masked[start:end]):
            stem = _matches_moved(vault, m.group(1), remaining, moved_paths)
            if stem is not None:
                hits.add(stem)
        if hits:
            covered_end = end
            excerpts.append({"targets": sorted(hits), "paragraph": body[start:end]})
    return excerpts


def _auto_edit_skip_reason(vault: Vault, hub: Path, dest: Path,
                           moved_paths: dict[str, tuple[Path, str]],
                           node: contract.Node, idx) -> str | None:
    if placement.space_of(vault, hub)[0] == "governance":
        return "governance"
    hub_regs = set(approvals.containing_regions(vault, hub))
    touched_regs = set(approvals.containing_regions(vault, dest / "x.md"))
    for _old_real, old_rel in moved_paths.values():
        touched_regs.update(approvals.containing_regions(vault, old_rel))
    if touched_regs - hub_regs:
        return "protected_boundary"
    if distillation.pending_for_nodes(vault, {node.id}, idx):
        return "pending_distillation"
    return None


def _apply_auto_strip(vault: Vault, hub: Path, raw_before: bytes, node: contract.Node,
                      new_body_raw: str, idx, seen: dict | None) -> tuple[bytes, contract.Node] | None:
    off = contract.body_offset(raw_before)
    new_bytes = raw_before[:off] + new_body_raw.encode("utf-8")
    try:
        parsed = contract.parse_bytes(hub, new_bytes)
    except ValueError:
        return None
    if contract.validate(parsed):
        return None
    nodefile.write_file(hub, new_bytes)
    idx.invalidate(hub)
    if seen is not None and node.id and seen.get(node.id) == rechecks.state(raw_before):
        seen[node.id] = rechecks.state(new_bytes)
    if node.id:
        rechecks.carry_mechanical_edits(vault, idx, {node.id: (raw_before, new_bytes)})
        distillation_store.carry_hash_change(vault, node.id, sha256_bytes(raw_before), sha256_bytes(new_bytes))
    return new_bytes, parsed


def _settle_departure_hub(vault: Vault, hub: Path, dest: Path, moved_stems: set[str],
                          moved_paths: dict[str, tuple[Path, str]], idx,
                          seen: dict | None) -> dict | None:
    try:
        raw_before = hub.read_bytes()
        node = contract.parse_bytes(hub, raw_before)
    except (OSError, ValueError):
        return None
    initial = _referenced_moved(vault, node, moved_stems, moved_paths)
    if not initial:
        return None
    off = contract.body_offset(raw_before)
    body_raw = raw_before[off:].decode("utf-8")
    cand_body, bare_hits = strip_bare_hub_lines(body_raw, vault, initial, moved_paths)
    cur_bytes, cur_node = raw_before, node
    auto_removed: list[str] = []
    skip_reason: str | None = None
    if bare_hits:
        skip_reason = _auto_edit_skip_reason(vault, hub, dest, moved_paths, node, idx)
        if skip_reason is None:
            applied = _apply_auto_strip(vault, hub, raw_before, node, cand_body, idx, seen)
            if applied is not None:
                cur_bytes, cur_node = applied
                auto_removed = bare_hits
            else:
                skip_reason = "validation_failed"
    remaining = sorted(_referenced_moved(vault, cur_node, moved_stems, moved_paths))
    entry: dict = {"hub": hub.stem, "hash": sha256_bytes(cur_bytes)}
    if auto_removed:
        entry["auto_removed"] = auto_removed
    if remaining:
        entry["remove"] = remaining
        excerpts = _extract_excerpts(cur_node.body, vault, set(remaining), moved_paths)
        if excerpts:
            entry["excerpts"] = excerpts
    if skip_reason:
        entry["auto_remove_skipped"] = skip_reason
    return entry


def references_to(node: contract.Node, path: Path, idx) -> list[str]:
    """`node`가 `path`를 가리키는 참조. 그래프와 같은 해석(`Index.locate` — 제목·id·경로, 제목 속 `.md` 포함)으로
    대조한다."""
    return [text for _relation, text in node.references()
            if (found := idx.locate(text.split("#", 1)[0].strip())) and graph.same_file(found[0], path)]


def unlist(vault: Vault, hub: Path, path: Path, idx, *, seen: dict | None = None) -> list[str]:
    """지울 노드의 목록 줄을 허브에서 뺀다. 그 줄로 다 빠지지 않는 참조가 있거나 허브를 대신 고칠 수
    없으면 아무것도 쓰지 않고 남는 문단을 돌려준다 — 빈 목록이면 허브가 그 노드를 가리키지 않는다."""
    raw_before = hub.read_bytes()
    node = contract.parse_bytes(hub, raw_before)
    if not references_to(node, path, idx):
        return []
    stems = {path.stem}
    paths = {path.stem: (Path(os.path.realpath(path)), posix_rel(path, vault.root))}
    off = contract.body_offset(raw_before)
    body_raw = raw_before[off:].decode("utf-8")
    kept, _removed = strip_bare_hub_lines(body_raw, vault, stems, paths, _LISTING_RE)
    # id로 건 링크와 메타데이터의 참조는 문단으로 잡히지 않는다
    left = ([e["paragraph"] for e in _extract_excerpts(kept, vault, stems, paths)]
            or references_to(contract.parse_bytes(hub, raw_before[:off] + kept.encode("utf-8")), path, idx))
    if left:
        return left
    if (_auto_edit_skip_reason(vault, hub, hub.parent, paths, node, idx)
            or _apply_auto_strip(vault, hub, raw_before, node, kept, idx, seen) is None):
        return [e["paragraph"] for e in _extract_excerpts(body_raw, vault, stems, paths)]
    return []


def _dest_hub_entry(hub: Path, moved_stems: set[str], idx) -> dict | None:
    try:
        raw_bytes = hub.read_bytes()
        node = contract.parse_bytes(hub, raw_bytes)
    except (OSError, ValueError):
        return {"hub": hub.stem, "add": sorted(moved_stems)}
    have = {nfc(contract.target_stem(t)) for t in node.wikilinks()}
    need = sorted(s for s in moved_stems if nfc(s) not in have)
    if not need:
        return None
    entry: dict = {"hub": hub.stem, "add": need, "hash": sha256_bytes(raw_bytes)}
    outline = nodefile.outline_view(node.body)
    headings = outline["headings"]
    if len(node.body) <= DEST_HUB_INLINE_CAP:
        entry["body"] = node.body
        if headings:
            entry["outline"] = headings
    else:
        entry["body_chars"] = len(node.body)
        entry["body_truncated"] = True
        entry["outline"] = headings
        if not headings:
            entry["body"] = node.body[:DEST_HUB_INLINE_CAP]
    return entry


def settle_hub_links(vault: Vault, srcs: set[Path], dest: Path, moved_stems: set[str],
                     moved_paths: dict[str, tuple[Path, str]], idx, *,
                     seen: dict | None = None) -> list[dict]:
    """이동 완료 후 출발 허브 단독 목록을 자동 제거하고, 남은 항목과 도착 허브 문맥을 정리해 돌려준다."""
    out = []
    for h in sorted(srcs):
        hub = placement.hub_file(h)
        if hub is None:
            continue
        entry = _settle_departure_hub(vault, hub, dest, moved_stems, moved_paths, idx, seen)
        if entry is not None:
            out.append(entry)
    dhub = placement.hub_file(dest)
    if dhub is not None:
        entry = _dest_hub_entry(dhub, moved_stems, idx)
        if entry is not None:
            out.append(entry)
    return out
