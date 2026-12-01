"""osk.worker_metrics — 정기 실행 작업자 출력(`stdout.txt`)의 상시 계측(#442).

적용 단계에서 작업자 출력과 기록된 노드를 읽어 실행 기록(`growth.jsonl`)에 남길 지표를 센다:
틀린 종류의 해시 거부, 엔진 관측 날짜 보정, 제목-날짜 알림, 인용 거부 사유, 잘린 채 인용한 턴,
재사용 인용, 포크 사본 중복 관측. Codex(`mcp_tool_call`)와 Claude(`tool_use`/`tool_result`)를
같은 꼴로 파싱하며, `growth_status`에서 공급자별 합계로 집계한다."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path

from . import contract, core, evidence, raw, rechecks, worker_usage
from .vault import Vault

_MCP_TOOLS = frozenset({
    "overview", "search", "read_node", "run_validators", "create_node", "update_node",
    "move_nodes", "move_cluster", "record_candidate", "cite_round", "read_cited", "scope_memory",
})

_INT_KEYS = (
    "wrong_hash_kind", "observation_dates_adjusted", "title_date_notes",
    "cited_truncated_turns", "reused_citations", "reused_preexisting",
    "duplicate_turn_observations",
)


def _normalize_tool(name: str | None) -> str | None:
    if not isinstance(name, str) or not name:
        return None
    bare = name.rsplit("__", 1)[-1] if "__" in name else name
    return bare if bare in _MCP_TOOLS else None


def _parse_json_dict(text: str) -> dict | None:
    try:
        val = json.loads(text)
    except ValueError:
        return None
    return val if isinstance(val, dict) else None


def _parse_content(content, *, is_error: bool = False) -> dict:
    if isinstance(content, str):
        parsed = _parse_json_dict(content)
        return parsed if parsed is not None else ({"ok": False, "violations": [content]} if is_error else {})
    if isinstance(content, list):
        texts = [b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)]
        for text in texts:
            if (parsed := _parse_json_dict(text)) is not None:
                return parsed
        if is_error and texts:
            return {"ok": False, "violations": [texts[0]]}
    return {}


def _codex_calls(events: list[dict]) -> list[tuple[str, dict, dict]]:
    out = []
    for ev in events:
        if ev.get("type") != "item.completed":
            continue
        it = ev.get("item")
        if not isinstance(it, dict) or it.get("type") != "mcp_tool_call":
            continue
        tool = _normalize_tool(it.get("tool"))
        if tool is None:
            continue
        args = it.get("arguments") if isinstance(it.get("arguments"), dict) else {}
        res_raw = it.get("result")
        res = _parse_content(res_raw.get("content")) if isinstance(res_raw, dict) else {}
        if not res and isinstance(res_raw, dict) and isinstance(res_raw.get("structured_content"), dict):
            res = res_raw["structured_content"]
        if not res and it.get("error"):
            res = {"ok": False, "violations": [str(it["error"])]}
        out.append((tool, args, res))
    return out


def _claude_calls(events: list[dict]) -> list[tuple[str, dict, dict]]:
    pending: dict[str, tuple[str, dict]] = {}
    out = []
    for ev in events:
        et = ev.get("type")
        if et not in ("assistant", "user"):
            continue
        content = (ev.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            bt = block.get("type")
            if et == "assistant" and bt == "tool_use":
                tool = _normalize_tool(block.get("name"))
                bid = block.get("id")
                if tool and isinstance(bid, str):
                    args = block.get("input") if isinstance(block.get("input"), dict) else {}
                    pending[bid] = (tool, args)
            elif et == "user" and bt == "tool_result":
                hit = pending.pop(block.get("tool_use_id"), None)
                if hit is not None:
                    res = _parse_content(block.get("content"), is_error=bool(block.get("is_error")))
                    out.append((hit[0], hit[1], res))
    return out


def iter_mcp_calls(outputs: list[Path]) -> list[tuple[str, dict, dict]]:
    """작업자 `stdout.txt` 파일들에서 `(도구명, 인자, 응답 dict)` 시퀀스를 추출한다."""
    calls: list[tuple[str, dict, dict]] = []
    for path in outputs:
        if not path.is_file():
            continue
        try:
            events = worker_usage.output_events(path)
        except OSError:
            continue
        if any(e.get("type") == "thread.started" or (e.get("item") or {}).get("type") == "mcp_tool_call"
               for e in events):
            calls.extend(_codex_calls(events))
        else:
            calls.extend(_claude_calls(events))
    return calls


def _source_refs(args: dict) -> list[str]:
    distill = args.get("distill")
    sources = distill.get("sources") if isinstance(distill, dict) else None
    if not isinstance(sources, list):
        return []
    out = []
    for s in sources:
        if isinstance(s, str):
            out.append(s)
        elif isinstance(s, dict) and isinstance(s.get("ref"), str):
            out.append(s["ref"])
    return out


def _is_wrong_hash_kind(args: dict, text: str) -> bool:
    if "hash does not match the cited round" in text:
        return True
    refs = _source_refs(args)
    if "source changed since selection" in text and any("#" in r or "_cited" in r or "_raw" in r for r in refs):
        return True
    if "source must resolve to a Scope/Domain node or exact raw round" in text and any(raw.is_native(r) for r in refs):
        return True
    return False


def _cite_refusal_bucket(text: str) -> str:
    if "user·agent 중 빈 쪽" in text or "no user words" in text:
        return "no_user_words"
    if "turns match; narrow" in text:
        return "ambiguous_turn"
    if "original transcript unavailable" in text or "not on this device" in text:
        return "transcript_unavailable"
    return "other"


def _record_read_truncation(res: dict, trunc_state: dict[tuple[str, str], bool]) -> None:
    items = res.get("turns") if isinstance(res.get("turns"), list) else [res]
    for item in items:
        if not isinstance(item, dict):
            continue
        ref = item.get("ref")
        if not (isinstance(ref, str) and raw.is_native(ref)):
            continue
        parts = ref.split(":", 3)
        if len(parts) != 4:
            continue
        key = (parts[2], parts[3])
        if item.get("truncated") is False:
            trunc_state[key] = False
        elif item.get("truncated") is True and trunc_state.get(key) is not False:
            trunc_state[key] = True


def _count_fork_duplicates(vault: Vault, paths: set[str]) -> int:
    """이번 실행이 쓴 노드들에 남은 포크 사본 중복 관측 줄(서로 다른 기록·같은 Claude UUID+user_sha256+입장) 수."""
    if not paths:
        return 0
    records = raw.Records(vault)
    extra = 0
    for rel in sorted(paths):
        p = core.resolve_in_root(vault, rel)
        if p is None or not p.is_file():
            continue
        try:
            body = contract.parse(p).body
        except (OSError, ValueError):
            continue
        if rechecks.evidence_span(body) is None:
            continue
        groups: dict[tuple, set[str]] = defaultdict(set)
        for m in evidence.lines(body):
            coord = m.group(2)
            rm = raw.ROUND.match(coord) if evidence.kind(coord) == "round" else None
            if rm is None or rm["last"] is not None:
                continue
            try:
                rp = records.file(rm["record"])
                tkey = records.claude_turn_key(rp, int(rm["first"]))
            except (OSError, ValueError):
                continue
            if tkey is not None:
                groups[(*tkey, m.group(3))].add(raw.record_name(rp))
        extra += sum(len(recs) - 1 for recs in groups.values() if len(recs) > 1)
    return extra


def _track_cite(args: dict, res: dict, state: dict) -> None:
    if res.get("ok") is False:
        text = " ".join(map(str, res.get("violations") or ()))
        state["cite_refusals"][_cite_refusal_bucket(text)] += 1
        return
    if res.get("ok") is not True:
        return
    rr = res.get("round_ref")
    if res.get("reused") is True:
        state["reused_citations"] += 1
        if isinstance(rr, str) and rr not in state["seen_refs"]:
            state["reused_preexisting"] += 1
    if isinstance(rr, str):
        state["seen_refs"].add(rr)
    conv = str(args.get("conversation") or "").partition("/")[2]
    turn = res.get("turn")
    if conv and isinstance(turn, str) and state["trunc"].get((conv, turn)) is True:
        state["cited_truncated"].add((conv, turn))


def _track_write(args: dict, res: dict, state: dict) -> None:
    if res.get("ok") is False:
        text = " ".join(map(str, res.get("violations") or ()))
        if _is_wrong_hash_kind(args, text):
            state["wrong_hash_kind"] += 1
        return
    if res.get("ok") is not True:
        return
    adj = res.get("observation_dates_adjusted")
    if isinstance(adj, list):
        state["observation_dates_adjusted"] += len(adj)
    if res.get("title_date_note"):
        state["title_date_notes"] += 1
    if isinstance(res.get("path"), str):
        state["written"].add(res["path"])


def measure(vault: Vault, outputs: list[Path]) -> dict:
    """실행의 작업자 출력과 결과 노드에서 상시 계측 지표를 계산한다."""
    state: dict = {
        "wrong_hash_kind": 0, "observation_dates_adjusted": 0, "title_date_notes": 0,
        "reused_citations": 0, "reused_preexisting": 0,
        "cite_refusals": Counter(), "trunc": {}, "seen_refs": set(),
        "cited_truncated": set(), "written": set(),
    }
    for tool, args, res in iter_mcp_calls(outputs):
        if tool == "read_cited" and res.get("ok") is True:
            _record_read_truncation(res, state["trunc"])
        elif tool == "cite_round":
            _track_cite(args, res, state)
        elif tool in ("create_node", "update_node"):
            _track_write(args, res, state)
    return {
        "wrong_hash_kind": state["wrong_hash_kind"],
        "observation_dates_adjusted": state["observation_dates_adjusted"],
        "title_date_notes": state["title_date_notes"],
        "cite_refusals": dict(sorted(state["cite_refusals"].items())),
        "cited_truncated_turns": len(state["cited_truncated"]),
        "reused_citations": state["reused_citations"],
        "reused_preexisting": state["reused_preexisting"],
        "duplicate_turn_observations": _count_fork_duplicates(vault, state["written"]),
    }


def run_metrics(vault: Vault, directory: Path, retry: dict | None) -> dict:
    """`growth.run`의 적용 단계에서 실행 폴더(및 재시도 폴더)의 `stdout.txt`를 계측한다."""
    outputs = [directory / "stdout.txt"]
    if retry:
        outputs.append(directory / "retry" / "stdout.txt")
    return measure(vault, outputs)


def aggregate_by_provider(items: list[dict]) -> dict[str, dict]:
    """`growth_status` 실행 목록의 `metrics`를 공급자별로 합산한다."""
    grouped: dict[str, dict] = {}
    for item in items:
        m = item.get("metrics")
        if not isinstance(m, dict):
            continue
        who = item.get("provider") or "unknown"
        bucket = grouped.setdefault(who, {"runs": 0, **{k: 0 for k in _INT_KEYS}, "cite_refusals": Counter()})
        bucket["runs"] += 1
        for k in _INT_KEYS:
            v = m.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                bucket[k] += v
        for reason, count in (m.get("cite_refusals") or {}).items():
            if isinstance(count, int) and not isinstance(count, bool):
                bucket["cite_refusals"][reason] += count
    return {who: {**b, "cite_refusals": dict(sorted(b["cite_refusals"].items()))}
            for who, b in sorted(grouped.items())}
