"""근거 재검토 — `derived-from` 대상의 본문이 바뀐 참조 노드를 후보로 표시하고
점검 완료를 기록한다(시행령 §7 2·3항 · Mechanism §4-1 · §8 4항).

추적하는 대상은 노드(id로 식별)와 그 안의 제목 범위(`#제목`)다. 비노드는 재지 않는다 —
`derived-from`은 노드만 받는다(헌법 제8조 5항) — 이행 전에 남은 비노드 대상은 읽지 않고, 옛 형식의
검사(`old_formats`)가 알린다. 허브 노드는 갈래의 입구라 그 변경을
전파하지 않는다(시행령 §7 2항 단서) — 제목 범위로 가리켜도 같다. 해석되지 않는
대상은 완료를 만들지 않는다 — dangling으로 따로 보고된다.

상태는 관련 상태만 잰다(`state`) — 노드는 본문, 제목을 지정한 근거는 그 제목 범위다. 관계 주장의 내용과 이유는 본문이 맡으므로(헌법 8조) 요약이나
배선만 바뀐 노드는 근거로서도, 참조 노드로서도 바뀌지 않은 것이다. 노드 끝의
관측 절도 관련 상태가 아니다(시행령 §7 2항) — 그 노드의 비노드 근거 목록이라,
줄을 더해도 그 노드를 인용한 노드가 후보가 되지 않는다."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

from .core import (ID_RE, causal_maxima, effective_parents, ledger_damage, ledger_extend, ledger_read,
                   posix_rel, rid_key, sha256_bytes)
from . import contract, graph, growth_ledger, placement, prose
from .errors import LedgerDamage
from .vault import Vault


def ledger_path(vault: Vault) -> Path:
    """재검토 대장."""
    return vault.ledger / "rechecks.jsonl"


BASELINE = "baseline"
CARRIED = "carried forward"
_CARRIED = (CARRIED, "이어받음")      # v6.2까지는 우리말로 적었다
DECIDED = "user decision"
LOOP_TRIES = 2      # 정기 실행이 이만큼 맡고도 닫지 못한 루프는 사용자에게 올린다
CLAIM_DIFF_LIMIT = 6000
CLOSE = ("Use read_node to read the evidence and the node, in full or in the relevant range. If the claim "
         "still holds, record the check with update_node(name, rechecked=[target]) (unchanged). If it "
         "needs a correction, make it in the same call (updated). The nodes that cite it then become "
         "candidates in turn. If loop lists nodes, the chain has returned to the node that "
         "started it. Leave that pair to the daily review, which settles the loop as a whole, unless "
         "node is a Person note the daily review does not edit. Keep "
         "observation lines intact. Retain unexplained observations as limitations or exceptions in "
         "the body or observation section. Even if you reinterpret an observation, never add a link "
         "from it back to the node. If either body changes after you read it, the check will not be "
         "marked complete (recheck_unread).")
LOOP_UNSETTLED = ("The daily review worked on this loop and could not settle it. Read the nodes in loop and decide "
              "which claim stands.")
UNRELIABLE = "Recheck ledger is unreliable"
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_ALREADY = "An entry already exists in the recheck ledger"
EVIDENCE = prose.EVIDENCE
OBSERVATION = prose.OBSERVATION
SECTION_HEADS = prose.SECTION_HEADS
MIGRATION_HEADS = prose.MIGRATION_HEADS
# 후보 계산이 삼킨 판독 실패(OSError)의 누계. 표면은 이 수가 그대로인 동안 낸 요약만 지문에
# 접는다 — 잠금이 풀려도 지문(경로·mtime·크기)은 그대로라, 빠진 근거가 계속 빠진다(#194).
misses = 0


def _read_bytes(path: Path) -> bytes:
    global misses
    try:
        return path.read_bytes()
    except OSError:
        misses += 1
        raise


evidence_span = prose.evidence_span


def _strip_obs(data: bytes, heads=SECTION_HEADS) -> bytes:
    """관련 본문 바이트(frontmatter·끝 관측 절 제외) — `state()`가 재는 정확한 범위."""
    body = data[contract.body_offset(data):]
    try:
        text = body.decode("utf-8")
        span = evidence_span(text, heads)
    except UnicodeDecodeError:
        return body
    return body if span is None else text[:span[0]].encode("utf-8")


def state(data: bytes, heads=SECTION_HEADS) -> str:
    """관련 상태의 해시(Mechanism §4-1 1항) — 노드의 frontmatter를 닫는 행의 다음
    바이트부터 끝까지에서 노드 끝 관측 절을 뺀 것. 정규화하지 않은 바이트로 잰다. `heads`는
    `evidence_span`의 것이다 — 이행은 옛 제목으로 잰 상태가 바꾼 뒤에도 같은지 본다."""
    return sha256_bytes(_strip_obs(data, heads))


def _bfs(starts: set[str], *adjs: dict[str, set[str]]) -> set[str]:
    seen, stack = set(starts), list(starts)
    while stack:
        cur = stack.pop()
        for adj in adjs:
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
    return seen


def _claim_graph(records: list[dict]) -> tuple[dict, dict, dict]:
    """`kind == "claim"` 행에서 대상별 (changed 쌍 집합, 안전 unchanged 인접표, changed 인접표)를 만든다."""
    bad: dict[str, set[tuple[str, str]]] = {}
    c_adj: dict[str, dict[str, set[str]]] = {}
    raw_u: list[tuple[str, str, str]] = []
    for r in records:
        if r.get("kind") != "claim":
            continue
        tgt, to_st, res = r.get("target"), r.get("to_state"), r.get("result")
        starts = r.get("from_states")
        if not (isinstance(tgt, str) and isinstance(to_st, str) and isinstance(starts, list)
                and res in ("unchanged", "changed")):
            continue
        for s in starts:
            if not isinstance(s, str) or not s:
                continue
            if res == "changed":
                bad.setdefault(tgt, set()).add((s, to_st))
                c_adj.setdefault(tgt, {}).setdefault(s, set()).add(to_st)
            else:
                raw_u.append((tgt, s, to_st))
    u_adj: dict[str, dict[str, set[str]]] = {}
    for tgt, s, to_st in raw_u:
        if (s, to_st) not in bad.get(tgt, ()):
            u_adj.setdefault(tgt, {}).setdefault(s, set()).add(to_st)
    return bad, u_adj, c_adj


def _claim_verdict(claims: tuple, target: str, starts: set[str], cur: str | None) -> str | None:
    """대상 변경의 논지 판정 결과(`unchanged` | `changed` | None). 갈린 판정은 보수적으로 `changed`."""
    if cur is None or not starts:
        return None
    bad, u_adj_all, c_adj_all = claims
    t_bad = bad.get(target, ())
    if any((s, cur) in t_bad for s in starts):
        return "changed"
    u_adj, c_adj = u_adj_all.get(target, {}), c_adj_all.get(target, {})
    u_reach = _bfs(starts, u_adj)
    c_starts = {nxt for s in u_reach for nxt in c_adj.get(s, ())}
    if cur in _bfs(c_starts, u_adj, c_adj):
        return "changed"
    return "unchanged" if cur in u_reach else None


def _pair_claim(maxima: list[dict], claims: tuple, idx, nid: str, ns: str, key: str,
                ts: str | None, cache: dict) -> tuple[str | None, str | None]:
    """`(판정, 단일 완료 기록의 rts)` — `node_state`가 맞고 `target_state`만 바뀐 쌍에만 판정을 낸다."""
    if not maxima or ts is None:
        return None, None
    states = {(m.get("node_state"), m.get("target_state")) for m in maxima}
    if len(states) != 1:
        return None, None
    rns, rts = next(iter(states))
    if not isinstance(rts, str) or rns not in (ns, _legacy(idx, nid, cache)):
        return None, None
    return _claim_verdict(claims, key, {rts}, ts), rts


def _legacy(idx, nid: str, cache: dict) -> str | None:
    """근거 절을 빼기 전의 정의로 잰 노드 상태 — 그 정의로 적은 기록을 잇는 데만 쓴다."""
    if nid not in cache:
        hit = idx.by_id.get(nid) if re.match(ID_RE, nid) else None
        try:
            data = _read_bytes(hit[0]) if hit else None
        except OSError:
            data = None
        cache[nid] = None if data is None else sha256_bytes(data[contract.body_offset(data):])
    return cache[nid]


def _alike(idx, nid: str, key: str, ns: str, ts: str | None, rns, rts, cache: dict) -> bool:
    """적힌 두 상태가 지금 두 상태와 같은가. 근거 절을 빼기 전의 정의로 적힌 상태도 그 내용이
    그대로면 같다 — 완료와 사용자 검토에 올린 기록이 모두 이 판정을 쓴다."""
    old_ts = _legacy(idx, key, cache) if re.match(ID_RE, key) else ts
    return ts is not None and rns in (ns, _legacy(idx, nid, cache)) and rts in (ts, old_ts)


def _carried(maxima: list[dict], idx, nid: str, ns: str, key: str, ts: str | None,
             cache: dict) -> bool:
    """옛 정의(근거 절 포함)로 적은 기록이 지금 내용과 그대로인가 — 그러면 완료다."""
    states = {(m.get("node_state"), m.get("target_state")) for m in maxima}
    return len(states) == 1 and _alike(idx, nid, key, ns, ts, *next(iter(states)), cache)


def heading_range(data: bytes, heading: str) -> bytes | None:
    """제목 범위(§8 4항) — 제목 행의 첫 바이트부터 다음 동급 이상 제목의 직전
    바이트까지. 제목이 없거나 둘 이상이면 None(해석 불능). 코드 구획의 `#` 행과
    frontmatter는 제목이 아니다."""
    # ponytail: ATX 제목만 본다. setext(밑줄) 제목이 근거가 되면 여기에 더한다.
    try:
        text = data[contract.body_offset(data):].decode("utf-8")
    except UnicodeDecodeError:
        return None
    found = []
    for off, _line, content, code, _cont in contract.md_lines(text):
        h = None if code else _ATX.match(content)
        if h:
            title = re.sub(r"(?:^|[ \t]+)#+$", "", h.group(2) or "").strip()
            found.append((off, len(h.group(1)), title))
    hits = [f for f in found if f[2] == heading]
    if len(hits) != 1:
        return None
    off, level, _ = hits[0]
    end = next((o for o, lv, _ in found if o > off and lv <= level), len(text))
    return text[off:end].encode("utf-8")


def _name(ref: str) -> tuple[str, str] | None:
    """저장 표기 → (대상 이름, 제목). 추적하지 않는 raw·URL은 None."""
    s = str(ref).strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2]
    s = s.split("|", 1)[0].strip()
    if placement.is_record_ref(s) or re.match(r"^https?://", s):
        return None
    name, _, heading = (x.strip() for x in s.partition("#"))
    return name, heading


def target(ref: str, idx, cache: dict | None = None) -> tuple[str, str | None] | None:
    """근거 하나의 (대상 키, 상태 해시). 추적하지 않거나 대상 노드가 해석되지 않으면
    None. 키는 노드의 id이고, 제목 범위면 `#제목`이 붙는다.
    노드는 있는데 제목이 없거나 둘 이상이면 상태가 None이다 — 추적은 계속된다.
    비노드와 허브 노드는 추적하지 않는다 — 후보·기준선·완료 기록이 모두 이 판정을 지난다."""
    parsed = _name(ref)
    if parsed is None:
        return None
    name, heading = parsed
    if cache is not None and (name, heading) in cache:
        return cache[(name, heading)]
    out, hit = None, idx.locate(name) if name else None
    if hit and (not placement.is_node_home(hit[1]) or placement.is_hub(hit[0])):
        hit = None
    if hit:
        path = hit[0]
        try:
            data = _read_bytes(path)
            key = idx.node(path).id
        except (OSError, ValueError):
            data = key = None
        if key:
            if not heading:
                out = (key, state(data))
            else:
                rng = heading_range(data, heading)
                out = (f"{key}#{heading}", None if rng is None else sha256_bytes(rng))
    if cache is not None:
        cache[(name, heading)] = out
    return out


def pairs(idx, meta: dict, cache: dict | None = None) -> dict[str, tuple[str, str]]:
    """노드가 추적하는 근거 — {대상 키: (상태 해시, 저장 표기)}."""
    v = meta.get("derived-from")
    out: dict[str, tuple[str, str]] = {}
    for ref in ([] if v in (None, "", []) else v if isinstance(v, list) else [v]):
        t = target(str(ref), idx, cache)
        if t:
            out.setdefault(t[0], (t[1], str(ref)))
    return out


def _citing(idx, cache: dict):
    """근거를 추적하는 노드마다 (제목, id, 노드 상태, 쌍)."""
    for name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            n = idx.node(path)
        except (OSError, ValueError):
            continue
        if n.id in idx.dup_ids:
            continue
        ps = pairs(idx, n.meta, cache)
        if not ps:
            continue
        # 계약 색인의 본문은 줄바꿈이 정규화되어 있다. 해시가 필요한 노드만 원문을 다시 연다.
        try:
            data = _read_bytes(path)
        except (OSError, ValueError):
            continue
        yield name, n.id, state(data), ps, kind


def _latest(records: list[dict], node: str | None = None) -> dict[tuple, list[dict]]:
    """(node, target) → 인과 극대 완료 기록들(§3 1항).

    한 기기의 append는 그때의 head 전부를 잇는다 — 그래서 대부분의 기록은 앞선
    기록 전부를 조상으로 갖고, 그런 기록이 무리의 마지막이면 그것이 유일 극대다.
    병합 직후처럼 그렇지 않은 무리만 DAG를 따라간다."""
    par = effective_parents(records)
    closed, hs = set(), set()
    groups: dict[tuple, list[dict]] = {}
    for r in records:
        rid = r.get("rid")
        if rid not in par:
            continue
        ps = set(par[rid])
        if hs <= ps:
            closed.add(rid)
        hs = (hs - ps) | {rid}
        if r.get("kind") == "complete" and (node is None or r.get("node") == node):
            groups.setdefault((r.get("node"), r.get("target")), []).append(r)
    out = {}
    for (n, t), rs in groups.items():
        if len(rs) == 1 or rs[-1]["rid"] in closed:
            out[(n, t)] = [rs[-1]]
        else:
            out[(n, t)] = causal_maxima(
                records, n, par, "node",
                candidate=lambda r, t=t: r.get("kind") == "complete" and r.get("target") == t)
    return out


def _verdict(maxima: list[dict], node_state: str, target_state: str | None) -> str | None:
    """완료면 None, 후보면 그 까닭. 극대가 여럿이어도 상태가 같으면 하나로 본다
    (두 기기가 같은 점검을 따로 적은 경우)."""
    if target_state is None:
        return "Cannot resolve the evidence reference"
    if not maxima:
        return "No record"
    states = {(m.get("node_state"), m.get("target_state")) for m in maxima}
    if len(states) > 1:
        return "Conflicting recheck records"
    ns, ts = next(iter(states))
    if ts != target_state:
        return "Evidence changed"
    if ns != node_state:
        return "Node changed"
    return None


def read_ledger(vault: Vault) -> tuple[list[dict], bool]:
    """재검토 대장과, 그 판독을 믿을 수 있는가. 판독 실패(불완전한 행)나 구조 손상이면
    완료 상태를 믿을 수 없다 — 쌍은 후보로 남고 완료는 적히지 않지만, 노드 쓰기는
    막지 않는다."""
    global misses
    try:
        recs = ledger_read(ledger_path(vault))
    except OSError:
        misses += 1
        return [], False
    except ValueError:
        return [], False
    return recs, not ledger_damage(recs, ledger_path(vault))


def head(vault: Vault) -> str | None:
    """재검토 대장의 지금 마지막 기록. 성장 기록부가 "그때까지의 재검토"를 가리키는 데 쓴다 — 두 대장의 rid는
    서로 견주지 않는다."""
    return max((r["rid"] for r in read_ledger(vault)[0] if r.get("rid")), key=rid_key, default=None)


def _history_git(vault: Vault, *args: str) -> subprocess.CompletedProcess:
    # Windows에서 git이 MCP 서버가 읽는 입력 파이프를 물려받으면 overview가 멈출 수 있다.
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", "-C", str(vault.root), *args],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)


def _recent_versions(vault: Vault, rel: str, limit: int = 10) -> list[bytes]:
    """개명이나 같은 초 커밋으로 `_versions`에 잡히지 않은 최근 커밋 판을 최대 `limit`개 읽는다."""
    out = []
    try:
        r = _history_git(vault, "log", f"-n{limit}", "--follow", "--name-status", "--format=COMMIT:%H", "--", rel)
        if r.returncode != 0:
            return out
        cur_sha = None
        for line in r.stdout.decode("utf-8", "replace").splitlines():
            if line.startswith("COMMIT:"):
                cur_sha = line[7:].strip()
            elif line.strip() and cur_sha:
                path = line.split("\t")[-1].strip()
                b = _history_git(vault, "show", f"{cur_sha}:{path}")
                if b.returncode == 0:
                    out.append(b.stdout)
                cur_sha = None
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def _match_target_version(versions: list[bytes], heading: str, want_state: str) -> bytes | None:
    cut = (lambda b: heading_range(b, heading)) if heading else _strip_obs
    for ver in versions:
        old = cut(ver)
        if old is not None and want_state in (
                sha256_bytes(old), sha256_bytes(ver[contract.body_offset(ver):]) if not heading else None):
            return old
    return None


def target_change(vault: Vault, key: str, want_state: str, at: str, idx,
                  *, limit: int = CLAIM_DIFF_LIMIT) -> dict:
    """대상 변경의 누적 diff(관측 절 제외, 한도 초과·이력 부재 시 `available: False`)."""
    if not (vault.root / ".git").exists():
        return {"available": False, "reason": "no git history"}
    tid, _, heading = key.partition("#")
    hit = idx.by_id.get(tid) if re.match(ID_RE, tid) else None
    if hit is None:
        return {"available": False, "reason": "target missing"}
    try:
        cur_bytes = _read_bytes(hit[0])
    except OSError:
        return {"available": False, "reason": "target unreadable"}
    new = heading_range(cur_bytes, heading) if heading else _strip_obs(cur_bytes)
    if new is None:
        return {"available": False, "reason": "target range missing"}
    rel = posix_rel(hit[0], vault.root)
    old = (_match_target_version(_versions(vault, rel, at), heading, want_state)
           or _match_target_version(_recent_versions(vault, rel), heading, want_state))
    if old is None:
        return {"available": False, "reason": "checked version not found in git history"}
    diff = _diff(old, new, limit=limit + 1)
    if diff is None:
        return {"available": False, "reason": "target diff undecodable"}
    if len(diff) > limit:
        return {"available": False, "truncated": True, "diff_len": len(diff),
                "reason": f"diff exceeds {limit} chars"}
    return {"available": True, "side": "target", "diff": diff, "diff_len": len(diff)}


def _build_claim_jobs(vault: Vault, idx, pending: dict[tuple[str, str], list], ready: list[dict]) -> list[dict]:
    """논지 판정 대기 쌍을 `(대상, 시작 상태)`별 누적 diff 작업으로 묶고, 판정 불가·대규모 diff는 `ready`로 넘긴다."""
    jobs = []
    for (key, rts), entries in sorted(pending.items()):
        entries_sorted = sorted(entries, key=lambda e: (e[1], e[0]["id"]))
        oldest_at, sample = entries_sorted[0][1], entries_sorted[0][0]
        diff = target_change(vault, key, rts, oldest_at, idx)
        if not diff.get("available"):
            ready.extend(e[0] for e in entries)
            continue
        tid = key.split("#", 1)[0]
        hit = idx.by_id.get(tid)
        from_short = rts.split(":", 1)[-1][:12]
        to_short = sample["target_state"].split(":", 1)[-1][:12]
        jobs.append({
            "key": f"recheck_claim:{key}:{from_short}:{to_short}",
            "target": sample["target"],
            "target_key": key,
            "target_title": hit[0].stem if hit else sample["target"],
            "target_state": sample["target_state"],
            "from_states": [rts],
            "oldest_from_state": rts,
            "citing_nodes": sorted({e[0]["node"] for e in entries}),
            "pair_count": len(entries),
            "change": {"side": "target", "diff": diff["diff"]},
        })
    return jobs


class _Seen(NamedTuple):
    """어떤 기록이 적힐 때 그 기기에 이미 있던 기록들 — 자리가 `upto`까지인 것 모두와, 그 뒤에서는 `more`의 비트가
    선 것이다. 자리는 rid의 차례다. 두 기기가 동기화 전에 따로 적은 기록은 서로를 모른다(Mechanism §3 1항)."""
    upto: int = -1
    more: int = 0

    def __contains__(self, at) -> bool:
        return at <= self.upto or bool(self.more >> (at - self.upto - 1) & 1)

    @property
    def last(self) -> int:
        return self.upto + self.more.bit_length()

    @classmethod
    def union(cls, parts) -> "_Seen":
        """`(기록의 자리, 그 기록이 알던 것)`들과 그 기록들 자신을 합친다."""
        parts = list(parts)
        upto, more = max((seen.upto for _, seen in parts), default=-1), 0
        for at, seen in parts:
            more |= seen.more >> (upto - seen.upto)
            if at > upto:
                more |= 1 << (at - upto - 1)
        run = (more ^ (more + 1)).bit_length() - 1      # `upto`에 빈틈없이 이어진 기록들
        return cls(upto + run, more >> run)


class _Fix:
    """재검토가 노드를 고친 기록 하나 — 근거 `key`가 바뀌어 `node`를 고쳤다. `causes`는 그 쌍이 앞서 맞았던 뒤에
    그 근거를 고친 기록들, 곧 이 수정의 까닭이다. `behind`는 거슬러 가며 만나는 근거 노드들의 비트다."""
    __slots__ = ("node", "key", "target", "at", "causes", "behind")

    def __init__(self, node: str, key: str, at: int, causes: list["_Fix"], bit: int):
        self.node, self.key, self.target, self.at, self.causes = node, key, key.partition("#")[0], at, causes
        self.behind = bit
        for fix in causes:
            self.behind |= fix.behind


class _Agreed(NamedTuple):
    """쌍이 마지막으로 맞았던 때 — 근거의 어느 상태들과 맞았고(`states`), 그때까지 어떤 기록이 있었나(`seen`)."""
    states: set[str]
    seen: _Seen


class _History:
    """재검토가 이어 온 변경(Mechanism §4-1 4항). `fixes`는 노드마다 재검토가 고친 기록이다."""

    def __init__(self, records: list[dict]):
        self.fixes: dict[str, list[_Fix]] = {}
        self._rows = sorted(records, key=lambda r: rid_key(r["rid"]))
        self._seen: list[_Seen] = []
        self._checks: dict[tuple, list[int]] = {}       # 쌍 → 점검한 기록의 자리
        self._stood: dict[tuple, list[int]] = {}        # (노드, 상태) → 노드가 그 상태였던 기록의 자리
        self._judged: dict[tuple, list[tuple[str, int]]] = {}  # (대상, 상태) → (새 상태, 판정의 자리)
        self._cited: dict[str, set[str]] = {}
        self._place: dict[str, int] = {}
        self._bits: dict[str, int] = {}
        par, place = effective_parents(self._rows), self._place
        for at, r in enumerate(self._rows):
            for key, start, to in _claim_steps(r):
                self._judged.setdefault((key, start), []).append((to, at))
                # 표기만 바뀐 두 상태는 어느 쪽에서 내린 판정이든 견준다.
                if r.get("result") == "unchanged" and r.get("reason") in _CARRIED:
                    self._judged.setdefault((key, to), []).append((start, at))
        for at, r in enumerate(self._rows):
            self._seen.append(_Seen.union((place[p], self._seen[place[p]]) for p in par.get(r["rid"], ())))
            place[r["rid"]] = at
            if r.get("kind") == "complete":
                self._check(at, r)

    def _check(self, at: int, r: dict) -> None:
        nid, key, ns, ts, why = (r.get(f) for f in ("node", "target", "node_state", "target_state", "reason"))
        if not all(isinstance(v, str) for v in (nid, key, ns, ts)):
            return
        self._stood.setdefault((nid, ns), []).append(at)
        # 이어 적은 행이 점검을 뜻하지 않는 때가 둘 있다. v7.0까지는 이름을 바꿀 때 열린 쌍도 `updated`로 이어 적었다.
        # 논지 판정으로 닫혀 있던 쌍은, 뒤에 그 판정이 갈렸으면 이어 적을 때 맞아 있던 것이 아니다.
        if why in _CARRIED and (r.get("result") == "updated" or self._disputed(key, ts, at)):
            return
        if r.get("result") == "updated":
            agreed = self.agreed(nid, key, visible=self._seen[at])
            # 앞선 점검 뒤 바뀌지 않은 근거는 함께 적혔을 뿐이고, 사용자의 결정은 새 변경이라 거기서 다시 시작한다
            if agreed and why != DECIDED and ts not in agreed.states:
                target = key.partition("#")[0]
                self.fixes.setdefault(nid, []).append(_Fix(nid, key, at, [
                    fix for fix in self.fixes.get(target, ())
                    if fix.at in self._seen[at] and fix.at not in agreed.seen], self.bit(target)))
        self._checks.setdefault((nid, key), []).append(at)

    def agreed(self, nid: str, key: str, *, visible: _Seen | None = None, ns: str | None = None) -> _Agreed | None:
        """쌍이 마지막으로 맞았던 때. 점검한 때에, 근거가 점검한 상태로 있던 때와 근거의 변경이 논지를 바꾸지 않았다고
        판정한 때를 더한다. `visible`을 주면 그 가운데서만 찾는다. 노드의 지금 상태 `ns`가 마지막 점검의 것이 아니고
        그 앞 점검의 것이면, 반려로 되돌아간 것이라 뒤의 점검은 실효한다. 점검한 적이 없으면 None이다."""
        checks = [at for at in self._checks.get((nid, key), ()) if visible is None or at in visible]
        last = self._last(checks)
        if ns is not None and all(self._rows[at]["node_state"] != ns for at in last):
            last = self._last([at for at in checks if self._rows[at]["node_state"] == ns]) or last
        if not last:
            return None
        states, seen = set(), set(last)
        for at in last:
            matched, judged = self._matched(key, self._rows[at]["target_state"], visible)
            states.update(matched)
            seen.update(judged)
        for st in states:
            seen.update(by for by in self._stood.get((key, st), ()) if visible is None or by in visible)
        return _Agreed(states, _Seen.union((at, self._seen[at]) for at in seen))

    def _matched(self, key: str, start: str, visible: _Seen | None) -> tuple[set[str], set[int]]:
        """점검 뒤 불변으로 확인된 근거 상태와 판정의 자리. 그때 보였던 판정만 잇는다."""
        judged = []

        def follow(starts):
            """불변 판정으로 이은 상태와, 거기서 논지가 바뀌었다고 판정한 도착점들."""
            reached, todo, changed = set(starts), list(starts), set()
            while todo:
                old = todo.pop()
                for new, at in self._judged.get((key, old), ()):
                    if visible is not None and at not in visible:
                        continue
                    result = self._rows[at].get("result")
                    if result == "changed":
                        changed.add(new)
                    elif result == "unchanged":
                        judged.append((old, new, at))
                        if new not in reached:
                            reached.add(new)
                            todo.append(new)
            return reached, changed

        # A0→A2가 changed이면 A0→A1→A2의 불변 판정으로 A2의 수정을 덮지 않는다.
        # A1→A2→A1의 왕복은 재검토를 다시 열어도, 앞서 A1에서 끝난 연쇄를 되살리지는 않는다.
        reached, changed = follow({start})
        disputed, _ = follow(changed)
        matched = (reached - disputed) | {start}
        return matched, {at for old, new, at in judged if old in matched and new in matched}

    def _disputed(self, key: str, st: str, at: int) -> bool:
        """이어 적을 때 불변으로 봤던 상태 중 동기화 뒤 판정이 갈린 것이 있는가."""
        known, _ = self._matched(key, st, self._seen[at])
        now, _ = self._matched(key, st, None)
        return not known <= now

    def _last(self, ats: list[int]) -> list[int]:
        """서로를 모르는 마지막 기록들 — 한 기기의 대장이면 하나다."""
        last: list[int] = []
        for at in reversed(ats):
            if not any(at in self._seen[later] for later in last):
                last.append(at)
        return last

    def bit(self, nid: str) -> int:
        """`_Fix.behind`에서 그 노드의 비트."""
        return self._bits.setdefault(nid, 1 << len(self._bits))

    def until(self, rid: str | None) -> _Seen:
        """그 기록까지 그 기기에 있던 기록들. 위치가 없으면(`None`) 지금까지의 전부다."""
        if rid is None:
            return _Seen(len(self._rows))
        at = self._place.get(rid, -1)
        return _Seen.union([(at, self._seen[at])]) if at >= 0 else _Seen()

    def span(self, start: str, end: str | None) -> tuple[_Seen, _Seen] | None:
        """한 실행의 앞과 뒤에 그 기기에 있던 기록들. 이 대장에 없는 위치면 None이다."""
        known = start in self._place and (end is None or end in self._place)
        return (self.until(start), self.until(end)) if known else None

    def as_of(self, rid: str) -> "_History":
        """그 기록까지의 이력."""
        known = self.until(rid)
        return _History([r for at, r in enumerate(self._rows) if at in known])

    def cites(self, idx, fix: _Fix) -> bool:
        """고친 노드가 지금도 그 근거를 인용하는가."""
        if fix.node not in self._cited:
            self._cited[fix.node] = _bases(idx, fix.node)
        return fix.target in self._cited[fix.node]


def _claim_steps(r: dict) -> list[tuple]:
    """논지 판정 행이 판정한 변경들 `(대상, 이전 상태, 바뀐 상태)`."""
    target, starts, to = r.get("target"), r.get("from_states"), r.get("to_state")
    if r.get("kind") != "claim" or not isinstance(starts, list) or not all(isinstance(v, str) for v in (target, to, *starts)):
        return []
    return [(target, start, to) for start in starts]


def _behind(fixes, follow, stop: str | None = None) -> dict[_Fix, list[_Fix]]:
    """`fixes`를 부른 수정을 거슬러 `{수정: 그것이 부른 수정들}`로 모은다. `follow`인 것만 잇고, 노드 `stop`의 변경이
    부른 수정에서 멈춘다."""
    led: dict[_Fix, list[_Fix]] = {fix: [] for fix in fixes}
    queue = list(led)
    for fix in queue:
        for up in fix.causes if fix.target != stop else ():
            if follow(up):
                if up not in led:
                    led[up] = []
                    queue.append(up)
                led[up].append(fix)
    return led


def _bases(idx, nid: str) -> set[str]:
    """노드가 지금 `derived-from`으로 인용하는 노드의 id."""
    out = set()
    try:
        for ref in idx.node(idx.by_id[nid][0]).edges("derived-from") if nid in idx.by_id else []:
            if hit := idx.locate(ref):
                out.add(idx.node(hit[0]).id)
    except (OSError, ValueError):       # 읽지 못한 노드로는 잇지 않는다 — 그 쌍은 보통의 재검토로 남는다
        pass
    return out


def _loop(idx, item: dict, history: _History, runs: dict) -> tuple[list[str], bool]:
    """이 쌍을 연 변경이 전파를 시작한 노드에서 되돌아온 루프(시행령 §7 2항) — `(루프에 든 노드의 제목, 정기 실행이
    해소하지 못했는가)`. 되돌아오지 않았으면 비었다.

    전파는 변경된 노드마다 시작한다(Mechanism §4-1 4항). 쌍이 마지막으로 맞았던 뒤에 근거를 고친 재검토에서 출발해, 그
    재검토를 부른 변경을 거슬러 참조 노드의 변경에 닿으면 되돌아온 것이다. 갈라졌다 모인 길은 모두 루프에 들고, 이제
    인용하지 않는 쌍은 잇지 않는다."""
    nid, key = item["id"], item["key"]
    tid, agreed = key.partition("#")[0], history.agreed(nid, key, ns=item["node_state"])
    if agreed is None:      # 점검한 적이 없는 쌍은 무엇이 바뀌어 열린 것인지 알 수 없다
        return [], False
    cited = lambda fix: history.cites(idx, fix)
    led = _behind([fix for fix in history.fixes.get(tid, ())
                   if fix.at not in agreed.seen and fix.behind & history.bit(nid) and cited(fix)], cited, nid)
    returned = {fix for fix in led if fix.target == nid}
    if not returned:
        return [], False
    ring = _bfs(returned, led)
    titles = sorted(idx.by_id[n][0].stem for n in {nid} | {fix.node for fix in ring})
    links = {(nid, tid)} | {(fix.node, fix.target) for fix in ring}

    def around(fix: _Fix) -> bool:      # 변경이 같은 쌍들을 따라 한 바퀴 돌아온 뒤에 고친 것인가
        return any(up.target == nid for up in _behind([fix], lambda up: (up.node, up.target) in links, nid))

    # 정기 실행이 루프 작업으로 이 쌍을 고쳤는데 되돌려졌거나 한 바퀴 돌아 다시 열렸다. 또는 거듭 맡고도 닫지 못했다
    spans = [(*span, worked) for start, end, worked in runs.get((nid, key), ()) if (span := history.span(start, end))]
    mine = [fix for fix in history.fixes.get(nid, ()) if fix.key == key and any(
        fix.at in after and fix.at not in before for before, after, _ in spans)]
    older = _behind(returned, lambda _: True) if mine else {}
    tried = sum(worked and agreed.seen.last in before for before, _, worked in spans)
    return titles, tried >= LOOP_TRIES or any(fix.at not in agreed.seen or (fix in older and around(fix)) for fix in mine)


def _raw_pair(idx, damaged: bool, latest: dict, lc: dict,
              row: tuple, key: str, ts: str | None, ref: str) -> tuple[dict, list[dict]] | None:
    name, nid, ns, _ps, kind = row
    maxima = latest.get((nid, key), [])
    why = UNRELIABLE if damaged and ts is not None else _verdict(maxima, ns, ts)
    if why in ("Evidence changed", "Node changed") and _carried(maxima, idx, nid, ns, key, ts, lc):
        return None
    if not why:
        return None
    return {"node": name, "target": ref, "why": why, "id": nid, "key": key,
            "scope": kind[1] if kind[0] == "scope" else None, "node_state": ns, "target_state": ts}, maxima


def _route_pair(idx, damaged: bool, claims: tuple, lc: dict, item: dict, maxima: list[dict],
                ready: list, pending: dict) -> None:
    # 이미 현재 두 상태에 결속된 사용자 검토 대기(`escalated`)는 논지 판정으로 숨기지 않는다.
    if "escalated" not in item and not damaged and item["why"] == "Evidence changed":
        verdict, rts = _pair_claim(maxima, claims, idx, item["id"], item["node_state"],
                                   item["key"], item["target_state"], lc)
        if verdict == "unchanged":
            return
        if verdict is None and rts is not None:
            pending.setdefault((item["key"], rts), []).append((item, str(maxima[-1].get("at", ""))))
            return
    ready.append(item)


def _partition(vault: Vault, idx, growth_rows: list[dict] | None,
               *, include=None) -> tuple[list[dict], dict, bool, set[tuple]]:
    """대장과 현재 본문만으로 분류한다. 누적 diff를 만들 수 있는지는 작업을 만들 때 확인한다. 끝의 값은 정기 실행이
    해소하지 못한 루프의 쌍이다(`_hold_unsettled`)."""
    recs, ok = read_ledger(vault)
    damaged = not ok
    latest = {} if damaged else _latest(recs)
    claims = ({}, {}, {}) if damaged else _claim_graph(recs)
    history = _History([] if damaged else recs)
    rows, lc = list(_citing(idx, {})), {}
    if include:
        rows = [row for row in rows if include(idx.nodes[row[0]])]
    raw = [found for row in rows for key, (ts, ref) in row[3].items()
           if (found := _raw_pair(idx, damaged, latest, lc, row, key, ts, ref))]
    reports = _reports(vault, growth_rows) if raw else []
    runs, unsettled = growth_ledger.loop_runs(reports), set()
    for item, _ in raw:
        item["loop"], failed = _loop(idx, item, history, runs)
        if failed:
            unsettled.add((item["id"], item["key"]))
    _mark_reports([item for item, _ in raw], idx, lc, reports, history, damaged=damaged)
    ready, pending_claims = [], {}
    for item, maxima in raw:
        if include and not include(idx.by_id.get(item["key"].partition("#")[0]), cited=True):
            continue
        _route_pair(idx, damaged, claims, lc, item, maxima, ready, pending_claims)
    return ready, pending_claims, ok and not recs, unsettled


def _hold_unsettled(ready: list[dict], unsettled: set[tuple]) -> None:
    """정기 실행이 해소하지 못한 루프를 사용자 검토로 돌린다(시행령 §7 2항). 논지 판정이 먼저다 — 변경이 논지를 바꾸지
    않았으면 그 쌍은 거기서 닫히고 여기에 오지 않는다."""
    for item in ready:
        if (item["id"], item["key"]) in unsettled:
            item.setdefault("escalated", {"reason": LOOP_UNSETTLED, "proposal": ""})


class StartupCounts(NamedTuple):
    held: int
    direct: int
    groups: int
    pairs: int


def startup_counts(vault: Vault, idx=None, *, growth_rows: list[dict] | None = None) -> StartupCounts | None:
    """시작 알림용 집계. Git 이력을 조회하지 않으므로 논지 판정 대상은 잠정치다(#548). 정기 실행이 해소하지 못한 루프만
    조회한다 — 드물고, 변경분을 만들 수 없으면 사용자를 기다리는 것이라 알려야 한다."""
    idx = idx or graph.Index(vault)
    ready, pending, baseline, unsettled = _partition(vault, idx, growth_rows)
    if baseline:
        return None
    if not (vault.root / ".git").exists():      # 변경분을 만들 이력이 없으면 논지 판정을 거치지 않는다
        ready += [item for entries in pending.values() for item, _ in entries]
        pending = {}
    for start, entries in list(pending.items()):
        if any((item["id"], item["key"]) in unsettled for item, _ in entries) and not _build_claim_jobs(
                vault, idx, {start: entries}, ready):
            del pending[start]
    _hold_unsettled(ready, unsettled)
    held = sum("escalated" in item for item in ready)
    return StartupCounts(held, len(ready) - held, len(pending), sum(map(len, pending.values())))


def classify(vault: Vault, idx=None, *, growth_rows: list[dict] | None = None,
             include=None) -> tuple[list[dict], list[dict], bool]:
    """`(즉시 재검토 후보, 논지 판정 대기 작업, 기준선 대기)`."""
    idx = idx or graph.Index(vault)
    ready, pending_claims, baseline, unsettled = _partition(vault, idx, growth_rows, include=include)
    claim_jobs = _build_claim_jobs(vault, idx, pending_claims, ready)
    _hold_unsettled(ready, unsettled)
    return ready, claim_jobs, baseline


def open_pair(vault: Vault, idx, nid: str, key: str) -> dict | None:
    """열려 있는 쌍 하나의 지금 모습. 논지 판정을 기다리는 쌍도 열린 것이다."""
    ready, pending, _baseline, _unsettled_pairs = _partition(vault, idx, None)
    return next((item for item in (*ready, *(item for entries in pending.values() for item, _ in entries))
                 if item["id"] == nid and item["key"] == key), None)


def candidates(vault: Vault, idx=None, *, growth_rows: list[dict] | None = None) -> tuple[list[dict], bool]:
    """(재검토 후보, 기준선 대기). 읽기만 한다. 논지 판정 대기 쌍은 제외한다(시행령 §7 2항)."""
    ready, _claims, baseline = classify(vault, idx, growth_rows=growth_rows)
    return ready, baseline


def claim_candidates(vault: Vault, idx=None, *, growth_rows: list[dict] | None = None) -> tuple[list[dict], bool]:
    """(논지 판정 대기 작업 목록, 기준선 대기). 읽기만 한다."""
    _ready, claim_jobs, baseline = classify(vault, idx, growth_rows=growth_rows)
    return claim_jobs, baseline


def _claim_row(target: str, starts: list[str], to_state: str, result: str, reason: str) -> dict:
    return {"kind": "claim", "target": target, "from_states": starts, "to_state": to_state,
            "result": result, "reason": reason}


def record_claim(vault: Vault, target: str, from_states: list[str], to_state: str,
                 result: str, reason: str) -> dict:
    """논지 판정 행(`kind: "claim"`)을 재검토 대장에 멱등 기록한다(Mechanism §4-1 1항)."""
    if result not in ("unchanged", "changed"):
        raise ValueError("claim result must be unchanged or changed")
    if not all(isinstance(v, str) and v.strip() for v in (target, to_state, reason)):
        raise ValueError("claim target, to_state and reason must be nonempty strings")
    if not isinstance(from_states, list) or not from_states or any(
            not isinstance(s, str) or not s.strip() for s in from_states):
        raise ValueError("claim from_states must be a nonempty list of state hashes")
    starts = sorted(set(from_states))
    recs, ok = read_ledger(vault)
    if not ok:
        raise ValueError("recheck ledger is damaged")
    for r in reversed(recs):
        if (r.get("kind") == "claim" and r.get("target") == target and r.get("to_state") == to_state
                and r.get("result") == result and set(starts) <= set(r.get("from_states") or ())):
            return r
    row = _claim_row(target, starts, to_state, result, reason.strip())
    ledger_extend(ledger_path(vault), [row])
    return row


def claim_status(vault: Vault, job: dict, idx=None, *, growth_rows: list[dict] | None = None) -> dict:
    """논지 판정 작업이 닫혔는가 — 모든 `from_states`에 판정이 있거나 대상 전이가 더는 대기 중이 아니면 완료."""
    recs, ok = read_ledger(vault)
    if not ok:
        return {"status": "pending", "reason": "recheck ledger damaged"}
    claims = _claim_graph(recs)
    starts = job.get("from_states") or []
    verdicts = [_claim_verdict(claims, job["target_key"], {s}, job["target_state"]) for s in starts]
    if verdicts and all(v is not None for v in verdicts):
        return {"status": "complete", "result": "changed" if "changed" in verdicts else "unchanged"}
    open_claims, _ = claim_candidates(vault, idx, growth_rows=growth_rows)
    want = set(starts)
    if not any(c["target_key"] == job["target_key"] and c["target_state"] == job["target_state"]
               and want <= set(c.get("from_states") or ()) for c in open_claims):
        return {"status": "complete", "reason": "target moved or closed"}
    return {"status": "pending"}


def _reports(vault: Vault, growth_rows: list[dict] | None) -> list[dict]:
    """후보에 붙일 보고가 든 성장 기록부. 읽지 못하면 비운다 — 그 쌍은 표시 없이 후보로 남는다."""
    global misses
    try:
        return growth_ledger.or_read(vault, growth_rows)
    except OSError:
        misses += 1
    except LedgerDamage:
        pass
    return []


def _mark_reports(items: list[dict], idx, cache: dict, rows: list[dict], history: _History, *,
                  damaged: bool = False) -> None:
    """후보에 지금 보고를 붙인다. 사람에게 올린 것은 `escalated` — 올린 때에 되돌아온 루프였고 그때의
    두 상태가 지금과 같은 동안만이다. 루프가 아닌데 올린 옛 기록은 쌍을 붙잡지 않는다. 판단하지
    못한 것은 `deferred` — 쌍을 닫지 않고 그 이유를 다음 작업에 넘긴다(시행령 §7 2항). 그 사이
    두 상태가 바뀌었으면 `state_changed`가 알린다. 재검토 대장이 손상돼 루프인지 알 수 없으면(`damaged`) 올린
    것을 그대로 붙잡는다."""
    if not any(r.get("kind") == "recheck_review" for r in rows):
        return
    par = effective_parents(rows)
    for i in items:
        # 앞 선택을 이은 선택의 보고가 정한다 — 옛 상태에 대한 제안이 늦게 붙어도 지금 상태의 올림을 덮지 않는다.
        r = growth_ledger.latest_report(rows, f"recheck:{i['id']}:{i['key']}", "key", par) or {}
        if r.get("kind") != "recheck_review":
            continue
        same = _alike(idx, i["id"], i["key"], i["node_state"], i["target_state"],
                      r.get("node_state"), r.get("target_state"), cache)
        if r.get("outcome") == "escalated" and same:
            # 올린 때의 재검토 대장 위치가 없으면 두 번째 수정을 모두 올리던 옛 규칙의 것이다
            then = r.get("recheck_head")
            loop = _loop(idx, i, history.as_of(then), {})[0] if then and not damaged else []
            if loop or damaged:
                i.update(loop=loop, escalated={"reason": r.get("reason"), "proposal": r.get("proposal")})
        elif r.get("outcome") == "deferred":
            reason = r.get("reason") or ""
            i["deferred"] = {"reason": reason[:1200], "reason_truncated": len(reason) > 1200,
                             "at": r.get("at"), "state_changed": not same}


def report(vault: Vault, idx=None, limit: int = 5) -> dict:
    """표면·검증기가 싣는 요약. 후보와 논지 판정 대기가 모두 없으면 빈 dict."""
    items, claim_jobs, pending = classify(vault, idx)
    if not items and not claim_jobs:
        return {}
    if pending:
        return {"baseline_pending": len(items) + sum(j["pair_count"] for j in claim_jobs),
                "note": "No recheck record — the next write or session start will save the current evidence "
                        "as the baseline"}
    mine = [i for i in items if "escalated" not in i]
    out: dict = {"count": len(mine), "close": CLOSE,
                 "items": [{k: i[k] for k in ("node", "target", "why", "loop")} for i in mine[:limit]]}
    held = [{"node": i["node"], "target": i["target"], "loop": i["loop"], **i["escalated"]}
            for i in items if "escalated" in i]
    if held:
        out["escalated"] = held      # 사람 검토 대기 — 에이전트의 큐에서 빠진다
    if claim_jobs:
        out["claim_pending"] = {"targets": len(claim_jobs), "pairs": sum(j["pair_count"] for j in claim_jobs)}
    return out


def _complete_pairs(vault: Vault, idx, recs: list[dict], latest: dict, states: dict[tuple, tuple], legacy: dict,
                    growth_rows: list[dict] | None = None) -> dict[tuple, str]:
    """두 상태가 `states`(`{(노드 id, 대상 키): (노드 상태, 대상 상태)}`)일 때 점검 완료인 쌍과, 그 완료를 이어 적을 때
    쓸 `target_state`. `latest`는 쌍마다의 마지막 기록(`_latest`), `legacy`는 그 본문을 옛 정의로 잰 상태(`_legacy`)다.

    논지 불변(`claim`)으로만 닫힌 쌍은 원래 점검된 `target_state`를 유지해, 인용 노드 편집 뒤
    다른 기기의 `changed` 판정이 동기화돼도 보수적 충돌 규칙이 살아 있게 한다. 그 두 상태에
    결속된 `escalated` 보고가 있는 쌍은 논지 불변보다 우선하므로 완료로 치지 않는다."""
    claims, done, via_claim = _claim_graph(recs), {}, []
    for (nid, key), (ns, ts) in states.items():
        maxima = latest.get((nid, key), [])
        if _verdict(maxima, ns, ts) is None or _carried(maxima, idx, nid, ns, key, ts, legacy):
            done[(nid, key)] = ts
            continue
        verdict, rts = _pair_claim(maxima, claims, idx, nid, ns, key, ts, legacy)
        if verdict == "unchanged":
            via_claim.append(({"id": nid, "key": key, "node_state": ns, "target_state": ts}, rts))
    if via_claim:
        _mark_reports([item for item, _ in via_claim], idx, legacy, _reports(vault, growth_rows), _History(recs))
        done.update({(item["id"], item["key"]): rts for item, rts in via_claim if "escalated" not in item})
    return done


def complete_keys(vault: Vault, idx, path: Path, meta: dict,
                  *, growth_rows: list[dict] | None = None) -> dict[str, str]:
    """이 노드의 쌍 가운데 지금 점검 완료인 `{대상 키: 승계할 target_state}`(`_complete_pairs`)."""
    ps = pairs(idx, meta)
    recs, ok = read_ledger(vault) if ps else ([], False)
    if not recs or not ok:
        return {}
    nid, ns = meta["id"], state(path.read_bytes())
    states = {(nid, key): (ns, ts) for key, (ts, _ref) in ps.items()}
    done = _complete_pairs(vault, idx, recs, _latest(recs, nid), states, {}, growth_rows)
    return {key: ts for (_, key), ts in done.items()}


def _carry_ts(prior, key: str, ts: str) -> str:
    return prior[key] if isinstance(prior, dict) and prior.get(key) else ts


def _needs_explicit_row(prior, key: str, ts: str) -> bool:
    return key not in prior or (isinstance(prior, dict) and prior.get(key) != ts)


def _row(node: str, node_state: str, key: str, target_state: str, result: str,
         reason: str | None = None) -> dict:
    row = {"kind": "complete", "node": node, "node_state": node_state, "target": key,
           "target_state": target_state, "result": result}
    if reason:
        row["reason"] = reason
    return row


def _versions(vault: Vault, rel: str, at: str) -> list[bytes]:
    """`at` 바로 앞과 바로 뒤에 그 경로를 바꾼 커밋의 판. 이력이 없으면 빈 목록.
    정기 실행은 Windows에서 창 없이(`pythonw`) 돈다 — 콘솔 프로그램인 git에 창을 만들지 않는다."""
    out = []
    for args in (("-1", f"--before={at}"), ("--reverse", f"--after={at}")):
        try:
            r = _history_git(vault, "log", *args, "--format=%H", "--", rel)
            sha = r.stdout.decode("ascii", "replace").split()[:1] if r.returncode == 0 else []
            if sha:
                b = _history_git(vault, "show", f"{sha[0]}:./{rel}")
                if b.returncode == 0:
                    out.append(b.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    return out


def _diff(old: bytes, new: bytes, limit: int = 3000) -> str | None:
    import difflib      # 입력 훅이 이 모듈을 들일 때 치르지 않게(#192)
    try:
        a, b = old.decode("utf-8").splitlines(), new.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    text = "\n".join(difflib.unified_diff(a, b, "checked", "now", n=2, lineterm=""))
    return text if len(text) <= limit else text[:limit] + "\n… (truncated)"


def change(vault: Vault, nid: str, key: str, ref: str, idx) -> dict:
    """마지막 점검 뒤 무엇이 바뀌었는가 — 검토자에게 싣는 변경분. 바뀐 쪽(`side`)의
    diff를 볼트의 git 이력에서 그때의 판(상태 해시가 같은 판)을 찾아 만든다.
    찾지 못하면 전문을 읽으라는 메모만 낸다."""
    recs, ok = read_ledger(vault)
    maxima = _latest(recs, nid).get((nid, key), []) if ok else []
    node = idx.by_id.get(nid)
    parsed = _name(ref)
    hit = idx.locate(parsed[0]) if parsed and parsed[0] else None
    now = target(ref, idx)
    if now and now[1] is None:
        return {"note": "Cannot resolve the section heading in the evidence. It is missing or appears more than once."}
    if not maxima or node is None or hit is None:
        return {"note": "No previous check found. Read the evidence and the node in full."}
    m, heading = maxima[-1], parsed[1]
    if now and now[1] != m.get("target_state"):
        side, path, want, body = "target", hit[0], m.get("target_state"), placement.is_node_home(hit[1])
    else:
        side, path, want, heading, body = "node", node[0], m.get("node_state"), "", True
    # 상태를 잰 그 범위끼리 비교한다(`state`) — 요약·배선의 변경은 변경분이 아니다. 노드 본문은
    # 지금 정의(근거 절 제외)로도, 그 전 정의(본문 전체)로도 적혀 있을 수 있다.
    cut = ((lambda b: heading_range(b, heading)) if heading else
           (lambda b: b[contract.body_offset(b):]) if body else (lambda b: b))
    for version in _versions(vault, posix_rel(path, vault.root), str(m.get("at", ""))):
        old = cut(version)
        if old is not None and want is not None and want in (
                sha256_bytes(old), state(version) if body and not heading else None):
            new = cut(path.read_bytes())
            diff = None if new is None else _diff(old, new)
            if diff is not None:
                return {"side": side, "diff": diff}
    return {"side": side, "note": "The version used for the last check is missing from the history. Read the full text."}


def ensure_baseline(vault: Vault, idx=None, *, carry: bool = False) -> int:
    """기록이 하나도 없는 대장에 지금 추적되는 쌍을 `bound`로 한 번 적는다 —
    재검토 기록이 없던 vault의 근거가 한꺼번에 후보가 되지 않게 한다. 적은 수를
    돌려준다. 이미 기록이 있으면 `carry`일 때만(세션 시작·성장 실행) 옛 정의로 적은
    기록을 이어 적고, 노드 쓰기는 전수 판독을 하지 않는다."""
    if ledger_path(vault).exists() and ledger_path(vault).stat().st_size:
        return _carry(vault, idx or graph.Index(vault)) if carry else 0
    rows = [_row(nid, ns, key, ts, "bound", BASELINE)
            for _name, nid, ns, ps, _kind in _citing(idx or graph.Index(vault), {})
            for key, (ts, _ref) in ps.items() if ts is not None]
    try:
        ledger_extend(ledger_path(vault), rows, expect=lambda recs: _ALREADY if recs else None)
    except ValueError as e:
        if str(e) != _ALREADY:
            raise
        return 0
    return len(rows)


def _carry(vault: Vault, idx) -> int:
    """근거 절을 빼기 전의 정의로 잰 기록을, 내용이 그대로인 동안 지금 정의로 다시 적는다
    (`unchanged`, 사유 `이어받음`, Mechanism §4-1 2항). 사용자 검토에 올린 기록도 잇는다. 적지
    않으면 그 근거 절을 처음 고칠 때 완료와 사용자 검토가 풀린다(#177)."""
    recs, ok = read_ledger(vault)
    if not ok or not recs:
        return 0
    latest, lc, rows, held = _latest(recs), {}, [], {}
    for _name, nid, ns, ps, _kind in _citing(idx, {}):
        for key, (ts, _ref) in ps.items():
            maxima = latest.get((nid, key), [])
            if ts is None or _verdict(maxima, ns, ts) is None:
                continue
            if _carried(maxima, idx, nid, ns, key, ts, lc):
                rows.append(_row(nid, ns, key, ts, "unchanged", CARRIED))
            else:
                held[f"recheck:{nid}:{key}"] = (nid, key, ns, ts)
    if rows:
        ledger_extend(ledger_path(vault), rows)
    return len(rows) + _carry_reports(vault, idx, held, lc)


def _carry_reports(vault: Vault, idx, held: dict, cache: dict) -> int:
    """후보로 남은 쌍의 사용자 검토 기록(`recheck_review`, `escalated`)을 내용이 그대로인 동안
    지금 정의의 두 상태로 다시 적는다 — 수정안과 이유는 그대로다."""
    if not held:
        return 0
    try:
        rows = growth_ledger.ledger_records(vault)
    except (OSError, LedgerDamage):
        return 0
    keys = {r.get("key") for r in rows if r.get("kind") == "recheck_review"} & held.keys()
    if not keys:
        return 0
    par, out = effective_parents(rows), []
    for k in sorted(keys):
        nid, key, ns, ts = held[k]
        r = growth_ledger.latest_report(rows, k, "key", par) or {}
        was = (r.get("node_state"), r.get("target_state"))
        if (r.get("kind") == "recheck_review" and r.get("outcome") == "escalated" and was != (ns, ts)
                and _alike(idx, nid, key, ns, ts, *was, cache)):
            out.append({**{f: v for f, v in r.items() if f not in ("rid", "parents", "at")},
                        "node_state": ns, "target_state": ts})
    if out:
        ledger_extend(growth_ledger.ledger_path(vault), out)
    return len(out)


def _reviewed(idx, meta: dict, pre: str, key: str, ref: str, seen: dict | None) -> bool:
    """`rechecked`에 적은 근거를 검토자가 본 판이 쓰기 직전과 같은가(§4-1 3항). `seen`은
    표면이 `read_node`로 읽은 노드의 본문 상태(노드 id → `state`)다 — id에 묶으므로 읽은
    뒤 옮겨지거나 이름이 바뀐 노드도 그 기록과 대조한다. 읽은 뒤 요약·배선만 바뀌었으면
    읽은 주장은 그대로다. 읽은 기록이 없는 쪽은 검토자가 적은 대로 둔다 — 다른 길로
    읽었거나 표면이 다시 떠 기록이 비었을 수 있다(헌법 1조 3항). 엔진 안의 호출(`seen`이
    None)은 지금 상태로 본다."""
    if seen is None:
        return True
    if seen.get(meta["id"], pre) != pre:
        return False
    parsed = _name(ref)
    hit = idx.locate(parsed[0]) if parsed and parsed[0] else None
    if hit is None:
        return False
    read = seen.get(key.split("#", 1)[0])       # 근거의 키는 그 노드의 id다
    try:
        return read is None or read == state(hit[0].read_bytes())
    except OSError:
        return False


def _unsettled(vault: Vault, idx, recs: list[dict], item: dict) -> bool:
    """이 열린 쌍이 정기 실행이 해소하지 못한 루프의 것인가. 루프가 아니면 성장 기록부를 읽지 않고 끝난다."""
    history = _History(recs)
    if not _loop(idx, item, history, {})[0]:
        return False
    reports = _reports(vault, None)
    _mark_reports([item], idx, {}, reports, history)
    return "escalated" in item or _loop(idx, item, history, growth_ledger.loop_runs(reports))[1]


def _check_rows(vault: Vault, idx, recs: list[dict], meta: dict, ps: dict, ns: str, *, before, prior, rechecked,
                changed: bool, pre: str, seen: dict | None) -> tuple[list[dict], list[str], list[str]]:
    """이 쓰기가 남길 완료 기록과, 닫은 근거, 읽은 판과 달라 닫지 못한 근거."""
    rows, closed, unread, nid = [], [], [], meta["id"]
    # 이 세션이 본문을 고칠 때 열려 있던 쌍 → [고치기 전의 노드 상태, 그 쌍의 마지막 기록]. 근거를 다음 호출에 따로 적어
    # 닫아도 그 근거로 고친 것이다. 그 사이 다른 쪽이 쌍을 점검했으면 마지막 기록이 달라져 잇지 않는다
    memo, edited = f"{nid} edited", {}
    opened = [key for key in before if key not in prior] if changed else []
    if opened or (seen and seen.get(memo)):
        last = {key: maxima[-1]["rid"] for (_, key), maxima in _latest(recs, nid).items()}
        edited = {key: was for key, was in ((seen or {}).get(memo) or {}).items() if was[1] == last.get(key)}
        for key in opened:
            edited.setdefault(key, [pre, last.get(key)])
    for key, (ts, ref) in ps.items():
        if ts is None:
            continue                  # 해석되지 않는 근거에는 완료가 없다
        if key not in before:
            rows.append(_row(nid, ns, key, ts, "bound"))
        elif key in rechecked:
            if not _reviewed(idx, meta, pre, key, ref, seen):
                unread.append(ref)
                continue
            closed.append(ref)
            if key in edited and key not in prior:
                # 정기 실행이 해소하지 못한 루프는 사용자에게 간다. 작업자가 아닌 쪽이 고쳤으면 사용자의 결정이다
                decided = os.environ.get("OSK_GROWTH_WORKER") != "1" and _unsettled(vault, idx, recs, {
                    "id": nid, "key": key, "node_state": edited[key][0], "target_state": ts})
                rows.append(_row(nid, ns, key, ts, "updated", DECIDED if decided else None))
            elif changed or _needs_explicit_row(prior, key, ts):
                rows.append(_row(nid, ns, key, ts, "unchanged"))
            edited.pop(key, None)
        elif changed and key in prior:
            rows.append(_row(nid, ns, key, _carry_ts(prior, key, ts), "unchanged", CARRIED))
    if seen is not None and (edited or memo in seen):
        seen[memo] = edited
    return rows, closed, unread


def after_write(vault: Vault, idx, path: Path, meta: dict, *, before=frozenset(), prior=frozenset(),
                rechecked=frozenset(), changed: bool = True, pre: str | None = None,
                seen: dict | None = None) -> dict:
    """노드 쓰기가 성공한 뒤의 완료 기록(§4-1).

    새 배선은 `bound`다. `rechecked`에 적은 근거는 그 쌍이 열린 동안 이 세션이 본문을 고쳤으면
    `updated`·아니면 `unchanged`다. 쓰기 직전 완료였던 그 밖의 근거는 본문이 바뀌었으면 새 노드
    상태로 이어 적는다(`unchanged`, 사유 `이어받음`) — 이어 적지 않으면 노드를
    고칠 때마다 근거가 전부 후보가 된다. 요약·배선만 바뀐 쓰기는 노드 상태가
    그대로라 이을 것이 없다. `pre`는 쓰기 직전 본문 상태다. 반려로 옛 본문이
    돌아오면 노드 상태가 어긋나 다시 후보가 된다. 기록이 실패해도 쓰기는
    성공이다 — 완료를 주장하지 않고 후보로 남는다."""
    ps = pairs(idx, meta)
    if not ps:
        return {}
    recs, ok = read_ledger(vault)
    if not ok and ledger_path(vault).exists():
        return {"recheck_error": ("The recheck ledger is unreadable or corrupt. The check was not marked complete. The pair "
                                  "remains a candidate, and the validator will report the ledger issue.")}
    try:
        ns = state(path.read_bytes())
        rows, closed, unread = _check_rows(
            vault, idx, recs, meta, ps, ns, before=before, prior=prior, rechecked=rechecked,
            changed=changed and (pre is None or ns != pre), pre=pre or ns, seen=seen)
        ledger_extend(ledger_path(vault), rows)
    except Exception as e:      # 격리: 쓰기는 끝났다 — 완료를 못 적으면 후보로 남는다
        return {"recheck_error": f"Could not mark the recheck complete. The pair remains a candidate: {e}"}
    out = {"recheck_unread": {"targets": unread, "why": (
        "The node or its evidence has changed since you read it with read_node. For non-node evidence, the "
        "comparison uses the version shown during the scheduled run. The check was not marked complete. "
        "Read the current version and resubmit the target in rechecked.")}} if unread else {}
    return {**out, "rechecked": closed} if closed else out


def _read_cached_node(idx, nid: str, cache: dict) -> bytes | None:
    if nid not in cache:
        hit = idx.by_id.get(nid) if re.match(ID_RE, nid) else None
        try:
            cache[nid] = _read_bytes(hit[0]) if hit else None
        except OSError:
            cache[nid] = None
    return cache[nid]


def _node_states(idx, nid: str, rewritten: dict[str, tuple[bytes, bytes]],
                 cache: dict) -> tuple[str | None, str | None, str | None]:
    if nid in rewritten:
        old_b, new_b = rewritten[nid]
        return state(old_b), sha256_bytes(old_b[contract.body_offset(old_b):]), state(new_b)
    cur_b = _read_cached_node(idx, nid, cache)
    if cur_b is None:
        return None, None, None
    s = state(cur_b)
    return s, sha256_bytes(cur_b[contract.body_offset(cur_b):]), s


def _target_states(idx, key: str, rewritten: dict[str, tuple[bytes, bytes]],
                   cache: dict) -> tuple[str | None, str | None, str | None]:
    tid, _, heading = key.partition("#")
    if not heading:
        return _node_states(idx, tid, rewritten, cache)
    if tid in rewritten:
        old_b, new_b = rewritten[tid]
        old_r, new_r = heading_range(old_b, heading), heading_range(new_b, heading)
        return (None if old_r is None else sha256_bytes(old_r),
                None if old_r is None else sha256_bytes(old_r),
                None if new_r is None else sha256_bytes(new_r))
    cur_b = _read_cached_node(idx, tid, cache)
    if cur_b is None:
        return None, None, None
    rng = heading_range(cur_b, heading)
    t = None if rng is None else sha256_bytes(rng)
    return t, t, t


def _carry_mechanical_reports(vault: Vault, held: dict) -> int:
    if not held:
        return 0
    try:
        rows = growth_ledger.ledger_records(vault)
    except (OSError, LedgerDamage):
        return 0
    keys = {r.get("key") for r in rows if r.get("kind") == "recheck_review"} & held.keys()
    if not keys:
        return 0
    par, out = effective_parents(rows), []
    for k in sorted(keys):
        old_ns, old_lns, new_ns, old_ts, old_lts, new_ts = held[k]
        r = growth_ledger.latest_report(rows, k, "key", par) or {}
        if (r.get("kind") == "recheck_review" and r.get("outcome") == "escalated"
                and (r.get("node_state"), r.get("target_state")) != (new_ns, new_ts)
                and r.get("node_state") in (old_ns, old_lns)
                and r.get("target_state") in (old_ts, old_lts)):
            out.append({**{f: v for f, v in r.items() if f not in ("rid", "parents", "at")},
                        "node_state": new_ns, "target_state": new_ts})
    if out:
        ledger_extend(growth_ledger.ledger_path(vault), out)
    return len(out)


def carry_mechanical_edits(vault: Vault, idx, rewritten: dict[str, tuple[bytes, bytes]]) -> int:
    """기계적 위키링크 개명(`[[옛제목]] → [[새제목]]`)처럼 표기만 바뀐 노드의 재검토 기록을 새 상태로 이어 적는다(#442).
    닫힌 쌍은 닫힌 채, 열린 쌍은 열린 채 남긴다. 적은 행의 수를 돌려준다.

    완료였는지는 노드 쓰기와 같은 규칙으로 본다(`_complete_pairs`). 논지 판정으로만 닫힌 쌍은 점검한 `target_state`를
    지키고, 열린 쌍에는 완료를 적지 않는다 — 점검한 것이 되어 루프를 놓친다(`_History`). 근거의 새 상태까지는 근거마다
    하나씩 적는 `claim` 행이 잇는다. 논지가 그대로이므로 앞선 판정도, 다른 기기가 옛 표기로 점검한 쌍도 따라온다."""
    body_changed = {nid: (ob, nb) for nid, (ob, nb) in rewritten.items()
                    if ob[contract.body_offset(ob):] != nb[contract.body_offset(nb):]}
    if not body_changed or not ledger_path(vault).exists():
        return 0
    recs, ok = read_ledger(vault)
    if not ok or not recs:
        return 0
    latest, was, now, legacy, cache = _latest(recs), {}, {}, {}, {}
    for nid, key in latest:
        if nid not in body_changed and key.split("#", 1)[0] not in body_changed:
            continue
        old_ns, legacy[nid], new_ns = _node_states(idx, nid, body_changed, cache)
        old_ts, legacy[key], new_ts = _target_states(idx, key, body_changed, cache)
        if None not in (old_ns, old_ts, new_ns, new_ts) and (old_ns, old_ts) != (new_ns, new_ts):
            was[(nid, key)], now[(nid, key)] = (old_ns, old_ts), (new_ns, new_ts)
    done = _complete_pairs(vault, idx, recs, latest, was, legacy)
    rows, held = [], {}
    for (nid, key), (new_ns, new_ts) in now.items():
        (old_ns, old_ts), checked = was[(nid, key)], done.get((nid, key))
        if checked == old_ts:
            rows.append(_row(nid, new_ns, key, new_ts, "unchanged", CARRIED))
            continue
        held[f"recheck:{nid}:{key}"] = (old_ns, legacy[nid], new_ns, old_ts, legacy[key], new_ts)
        if checked is not None and old_ns != new_ns:
            rows.append(_row(nid, new_ns, key, checked, "unchanged", CARRIED))
    known = {step for r in recs if r.get("result") == "unchanged" for step in _claim_steps(r)}
    moved = {(key, was[(nid, key)][1], new_ts) for (nid, key), (_, new_ts) in now.items()}
    rows += [_claim_row(key, [old], new, "unchanged", CARRIED) for key, old, new in sorted(moved - known) if old != new]
    if rows:
        ledger_extend(ledger_path(vault), rows)
    return len(rows) + _carry_mechanical_reports(vault, held)
