"""osk.evidence_migration — 비노드 `derived-from`을 관측 절의 2칸 줄로 옮긴다(v5.4 이행, #491 2칸 형식).

구현 근거: 헌법 제8조 5·6항·제14조 8~10항, 시행령 §1 4·5항, Mechanism §5(이행 기록)·§8 9항(줄).

엣지마다 판정하지 않는다. 줄의 날짜와 보인 것은 이미 있는 것을 기계로 2칸 공식 형식
(`- 날짜 · `좌표` — 보인 것`)으로 옮긴다 — 인용 라운드는 그 라운드가 기록에 들어온 커밋의 날과 인용 때
적은 요지(없으면 시스템 알림을 걷은 사용자 발화의 앞부분, 사용자 차례가 알림뿐이면 응답의 앞부분),
파일·URL은 그 항목을 처음 단 커밋의 날과 파일 이름·주소의 끝부분이다.
근거 줄이 이미 그 좌표를 덮으면 frontmatter 항목만 지운다. 줄을 만들 수 없는 항목은 보류로
frontmatter에 남는다.

본문은 바이트 그대로 두고 그 끝에 줄을 잇는다. 근거 절이 없던 노드도 제목 앞에 빈 줄을 넣지
않는다 — 관련 상태(Mechanism §4-1 1항, 근거 절 앞까지의 바이트)가 그대로여야 이 노드를
`derived-from`으로 드는 노드에 재검토 후보가 생기지 않는다.
"""
from __future__ import annotations

import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import (approvals, contract, conversation_capture, core, distillation, distillation_store, evidence,
               graph, nodefile, prose, raw, raw_view, rechecks, validate, placement)
from .core import posix_rel, sha256_bytes
from .vault import Vault


def events_path(vault: Vault) -> Path:
    return vault.ledger / "migration" / "events.jsonl"


RULE = "비노드 derived-from을 관측 절 줄로 (v5.4 — 헌법 제8조 5·6항)"


def preview_path(vault: Vault) -> Path:
    return vault.root / ".osk" / "evidence-section-plan.md"


WIDTH = 50                                  # 보인 것 — 50자 안팎
NOT_AT_END = evidence.NOT_AT_END
from .harness.base import GOAL as _GOAL, INJECTED as _SYSTEM   # 하네스가 끼워 넣은 알림
_OBJECTIVE = re.compile(r"<objective>(.*?)</objective>", re.S)
_TAG = re.compile(r"</?[A-Za-z][\w-]*(?:\s[^<>]*)?>")


def _bare(ref) -> str:
    s = str(ref).strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2]
    return s.split("|", 1)[0].strip()


def _clip(text: str) -> str:
    text = " ".join(text.split()).replace("[[", "[").replace("]]", "]")   # 줄은 Link를 만들지 않는다
    return text if len(text) <= WIDTH else text[:WIDTH].rstrip() + "…"


def shown(user: str) -> str:
    """사용자 발화 하나가 보인 것 — 하네스의 알림과 표지를 걷고 `WIDTH`자 안팎으로 자른 글. 알림뿐이면 빈
    글이다. 인용할 턴의 후보를 보이는 쪽(`evidence_orders`)이 쓴다."""
    return _seen(raw.round_block(1, user, ""))


def _git(vault: Vault, *args: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(vault.root), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _words(text: str) -> str:
    text = _GOAL.sub(lambda m: " ".join(_OBJECTIVE.findall(m[0])), text)
    return _clip(_TAG.sub("", _SYSTEM.sub(" ", text)))


def _seen(chunk: str) -> str:
    """라운드가 보인 것 — 인용 때 적은 요지, 없으면 시스템 알림을 걷은 사용자 발화. 사용자 차례가 알림뿐인
    포착 라운드(작업 완료 알림 등)는 응답의 앞부분이다. 새로 쓰거나 요약하지 않는다."""
    try:
        cited = raw.cited_header(chunk) is not None
    except ValueError:
        cited = False
    events = list(raw_view.parse_events(chunk.partition("\n")[2]))
    agent = " ".join(raw_view.visible_text(v) for r, v in events if r in ("agent", "assistant"))
    user = " ".join(raw_view.visible_text(v) for r, v in events if r in ("user", "plain"))
    for text in ((agent, user) if cited else (user, agent)):    # 인용 라운드의 응답 자리는 요지다
        if text := _words(text):
            return text
    return ""


def _rounds_seen(vault: Vault, path: Path, indices: set[int]) -> dict[int, tuple[str | None, str]]:
    """기록의 라운드 → (그 제목 행이 기록에 들어온 커밋의 날, 보인 것). 기록마다 한 번 읽고 git blame도
    한 번 부른다. 날짜는 커밋한 기기의 시간대로 읽는다."""
    text = raw.read_exact(path)
    spans = raw.round_spans(text)
    rows = {text.count("\n", 0, spans[i][0]) + 1: i for i in indices if i in spans}
    days, row, when = {}, None, None
    out = _git(vault, "blame", "--line-porcelain", *(f"-L{n},{n}" for n in sorted(rows)), "--",
               posix_rel(path, vault.root)) if rows else None
    for line in (out or "").splitlines():
        if m := re.match(r"([0-9a-f]{40}) \d+ (\d+)", line):
            row = int(m[2]) if m[1].strip("0") else None    # 커밋 전의 줄(영 해시)에는 날짜가 없다
        elif line.startswith("author-time "):
            when = int(line.split()[1])
        elif line.startswith("author-tz ") and row in rows and when is not None:
            tz = line.split()[1]
            shift = timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5])) * (-1 if tz[0] == "-" else 1)
            days[rows[row]] = datetime.fromtimestamp(when, timezone(shift)).strftime("%Y-%m-%d")
    return {i: (days.get(i), _seen(raw.recalled_text(text[s:e]))) for i, (s, e) in spans.items() if i in indices}


def _entry_day(vault: Vault, node: Path, entry: str) -> str | None:
    """그 항목을 frontmatter에 처음 단 커밋의 날 — 노드가 옮겨지고 이름이 바뀌어도 따라간다. `-S`는 본문의
    같은 글자도 잡으므로, 이른 후보부터 그 판의 frontmatter에 항목이 있는지 본다."""
    out = _git(vault, "-c", "core.quotepath=off", "log", "--follow", "--name-only",
               "--format=%x1e%H %ad", "--date=short", "-S" + entry, "--", posix_rel(node, vault.root)) or ""
    for block in reversed(out.split("\x1e")[1:]):        # `--follow`는 `--reverse`와 함께면 아무것도 내지 않는다
        head, _, names = block.partition("\n")
        sha, day = head.split()
        old = (_git(vault, "show", f"{sha}:{names.strip().split(chr(10))[0]}") or "").replace("\r\n", "\n")
        if old.startswith("---\n") and entry in old.split("\n---\n", 1)[0]:
            return day
    return None


def _name(coord: str, kind: str) -> str:
    """파일은 이름(과 제목), URL은 주소의 끝부분."""
    if kind == "url":
        u = urlsplit(coord)
        return u.path.rstrip("/").rsplit("/", 1)[-1] or u.netloc
    target, _, heading = coord.partition("#")
    name = target.rstrip("/").rsplit("/", 1)[-1].split(":")[-1]
    return f"{name} — {heading.strip()}" if heading.strip() else name


def _refs(derived) -> list:
    return derived if isinstance(derived, list) else [] if derived in (None, "") else [derived]


def _items(vault: Vault, n, idx, records) -> list[dict]:
    """노드의 비노드 `derived-from` 항목(evidence.leftovers와 같은 대상)과 그 처리."""
    coords, cited = set(evidence.coordinates(n.body)), evidence.cited_rounds(vault, n.body, records)
    out = []
    for ref in _refs(n.meta.get("derived-from")):
        s, it = _bare(ref), {"entry": str(ref)}
        if placement.is_record_ref(s):
            rec, index = raw.parse_ref(s)
            try:
                p = raw.raw_file(vault, rec)
            except (OSError, ValueError):
                out.append({**it, "kind": "round", "action": "hold", "reason": f"없는 기록: {rec}"})
                continue
            if index is None:
                out.append({**it, "kind": "round", "action": "hold", "reason": "라운드 번호가 없는 기록 참조"})
                continue
            it.update(kind="round", coord=raw.coordinate(vault, p, index, records), record=p, index=index)
            covered = raw.canonical_ref(vault, s) in cited
        elif evidence.kind(s) in ("url", "external"):
            it.update(kind=evidence.kind(s), coord=s)
            covered = s in coords
        elif idx.resolve(s.split("#", 1)[0].strip())[0] == "nonnode":
            it.update(kind="path", coord=s)
            covered = s in coords
        else:
            continue                        # 노드와 끊긴 대상은 이 이행의 것이 아니다
        if covered:
            it["action"] = "covered"
        elif problem := evidence.check(vault, it["coord"], idx, records):
            it.update(action="hold", reason=problem)
        out.append(it)
    return out


def _pending_by_node(vault: Vault, node_ids: set[str], idx) -> dict[str, list[dict]]:
    pending: dict[str, list[dict]] = defaultdict(list)
    for p in distillation.pending_for_nodes(vault, node_ids, idx):
        pending[p["node_id"]].append(p)
    return pending


def _pending_hold_reason(jobs: list[dict] | None) -> str | None:
    if not jobs:
        return None
    detail = ", ".join(f"`{j['key']}`({j['reason']})" for j in jobs[:2])
    return f"미완료 증류 작업이 걸려 있다({detail}) — 증류를 먼저 마친 뒤 이행한다"


def _hold_pending_items(vault: Vault, items: list[dict], idx) -> list[dict]:
    """미완료(쓰기 전 예약) 증류 작업이 걸린 노드는 이행을 보류해 `before_hash` 재생 깨짐을 막는다(#491)."""
    ids = {it["id"] for it in items if it.get("new") is not None and it.get("id")}
    if not ids:
        return items
    pending = _pending_by_node(vault, ids, idx)
    for it in items:
        if it.get("new") is not None and (reason := _pending_hold_reason(pending.get(it["id"]))):
            it.update(new=None, reason=reason, pending_distillation=True)
    return items


def _hold_pending_v54(vault: Vault, nodes: list[dict], idx) -> None:
    """v5.4 이행 대상 중 미완료 증류 작업이 걸린 노드는 쓰지 않고 보류한다."""
    ids = {n["id"] for n in nodes if n.get("new") is not None and n.get("id")}
    if not ids:
        return
    pending = _pending_by_node(vault, ids, idx)
    for node in nodes:
        if node.get("new") is not None and (reason := _pending_hold_reason(pending.get(node["id"]))):
            node.update(new=None, reason=reason, pending_distillation=True)
            for it in node["items"]:
                if it["action"] in ("line", "covered"):
                    it.update(action="hold", reason=reason)


def _change(vault: Vault, path: Path, n, items: list[dict]) -> dict:
    """한 노드의 새 바이트 — frontmatter만 다시 쓰고, 본문은 그대로 둔 채 끝에 줄을 잇는다."""
    data = path.read_bytes()
    out = {"path": posix_rel(path, vault.root), "id": n.id, "items": items, "before": sha256_bytes(data), "new": None}
    extra = set(n.meta) - set(contract.ORDER) - set(contract.PREDICATES)
    if extra:
        for it in items:
            if it["action"] in ("line", "covered"):
                it.update(action="hold", reason=f"계약 밖 frontmatter 키 {sorted(extra)} — 다시 쓰면 잃는다")
    body = data[contract.body_offset(data):].decode("utf-8")
    lines = [it["line"] for it in items if it["action"] == "line"]
    if lines:
        span = rechecks.evidence_span(body)
        add = prose.space_numeric_tags("\n".join(lines)) + "\n"
        new_body = body.rstrip("\n") + "\n" + add if span else body + "# 관측\n\n" + add
        start = span[0] if span else len(body)
        if (span is None and NOT_AT_END in validate.evidence_errors(vault, body, [])
                or not body.endswith("\n") or (rechecks.evidence_span(new_body) or (None,))[0] != start):
            for it in items:
                if it["action"] == "line":
                    it.update(action="hold", reason="근거 절을 본문을 바꾸지 않고 노드 끝에 달 수 없다")
            new_body = body
        body = new_body
    gone = {it["entry"] for it in items if it["action"] in ("line", "covered")}
    if gone:
        meta = dict(n.meta)
        keep = [r for r in _refs(meta.get("derived-from")) if str(r) not in gone]
        if keep:
            meta["derived-from"] = keep
        else:
            meta.pop("derived-from", None)
        meta["updated"] = core.now_kst()
        out["new"] = (nodefile.frontmatter(meta) + body).encode("utf-8")
    return out


def plan(vault: Vault) -> dict:
    """노드마다 옮길 항목과 새 바이트 — 쓰지 않는다. 통치 문서는 근거 절 검증기의 대상이 아니므로
    빠진다(validate.evidence_section_report와 같다)."""
    idx, records = graph.Index(vault), raw.Records(vault)
    found = []
    for _name_, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] != "governance":
            n = idx.node(path)
            if items := _items(vault, n, idx, records):
                found.append((path, n, items))
    want = defaultdict(set)
    for _p, _n, items in found:
        for it in items:
            if it["kind"] == "round" and "action" not in it:
                want[it["record"]].add(it["index"])
    seen = {p: _rounds_seen(vault, p, ix) for p, ix in want.items()}
    nodes = []
    for path, n, items in found:
        for it in items:
            if "action" in it:
                continue
            if it["kind"] == "round":
                day, text = seen[it["record"]].get(it["index"], (None, ""))
            else:
                day, text = _entry_day(vault, path, _bare(it["entry"])), _clip(_name(it["coord"], it["kind"]))
            line = f"- {day} · `{it['coord']}` — {text}"
            if not day:
                it.update(action="hold", reason="날짜를 정할 수 없다 — git 기록에 없다")
            elif not text:
                it.update(action="hold", reason="보인 것이 없다 — 요지도 사용자 발화도 없다")
            elif not evidence.LINE.match(line):
                it.update(action="hold", reason="근거 줄의 형식을 이루지 못한다")
            else:
                it.update(action="line", line=line)
        nodes.append(_change(vault, path, n, items))
    _hold_pending_v54(vault, nodes, idx)
    counts = Counter(it["action"] for node in nodes for it in node["items"])
    return {"nodes": nodes, "counts": {k: counts[k] for k in ("line", "covered", "hold")},
            "regions": sorted({r for node in nodes if node["new"] for r in approvals.containing_regions(vault, node["path"])})}


def _manifest(p: dict, day: str) -> str:
    """착수 때의 전수 목록(Mechanism §5 3항) — 노드마다 원래 항목과 그 처리."""
    c = p["counts"]
    out = [f"# 관측 절 이행 — {day}", "",
           "비노드 `derived-from`을 노드 끝 관측 절의 2칸 줄로 옮긴 기록이다(헌법 제8조 5·6항·제14조 8·9항,",
           f"Mechanism §5). 노드마다의 변경은 `events.jsonl`에 규칙 `{RULE}`로 남는다.", "",
           "## 규칙", "",
           "- 관측 줄이 이미 그 좌표를 덮으면 frontmatter 항목만 지운다(덮임).",
           "- 아니면 `- 날짜 · `좌표` — 보인 것` 줄을 노드 끝 관측 절에 잇는다. 엣지마다 별도 입장을 판정하지 않는다.",
           "- 날짜: 인용 라운드는 그 라운드가 기록에 들어온 커밋의 날, 파일·URL은 그 항목을 처음 단 커밋의 날.",
           "- 보인 것: 인용 때 적은 요지, 없으면 시스템 알림을 걷은 사용자 발화의 앞부분(50자), 사용자 차례가 "
           "알림뿐이면 응답의 앞부분. 파일은 이름(과 제목), URL은 주소의 끝부분. 새로 쓰거나 요약하지 않는다.",
           "- 본문은 바이트 그대로 두고 끝에 잇는다 — 근거 절이 없던 노드는 제목 앞에 빈 줄이 없다(관련 상태 보존).",
           "- 줄을 만들 수 없는 항목은 보류로 frontmatter에 남는다.", "",
           f"## 대상 — 노드 {len(p['nodes'])}개 · 줄 {c['line']} · 덮임 {c['covered']} · 보류 {c['hold']}", ""]
    for node in p["nodes"]:
        out += [f"### {node['path']}", ""]
        for it in node["items"]:
            how = (it.get("line") if it["action"] == "line" else f"덮임 `{it['coord']}`"
                   if it["action"] == "covered" else f"보류 — {it['reason']}")
            out.append(f"- `{it['entry']}` → {how}")
        out.append("")
    return "\n".join(out)


def preview(vault: Vault) -> dict:
    """계획만 낸다 — 전수 목록은 이 기기의 `.osk/`에 쓰고, 대장과 노드는 건드리지 않는다."""
    p = plan(vault)
    preview_path(vault).parent.mkdir(parents=True, exist_ok=True)
    preview_path(vault).write_text(_manifest(p, core.now_kst()[:10]), encoding="utf-8")
    holds = [{"path": n["path"], "entry": it["entry"], "reason": it["reason"]}
             for n in p["nodes"] for it in n["items"] if it["action"] == "hold"]
    return {"ok": True, "nodes": sum(1 for n in p["nodes"] if n["new"]), **p["counts"],
            "protected_regions": p["regions"], "holds": holds, "plan": posix_rel(preview_path(vault), vault.root)}


def _confirmed(planned: list[tuple[str, str]], expect) -> None:
    """잠금 안에서 다시 세운 계획의 (경로, 원본 해시)가 모두 확인받은 대상(`osk doctor --migrate`의
    `[[경로, 해시], …]`)에 있어야 쓴다 — 확인받지 않은 노드도, 확인 뒤 바뀐 노드도 아무것도 쓰기 전에 새
    확인을 받는다. 같은 실행의 앞선 이행이 쓴 노드는 doctor가 그 결과 해시를 예상값으로 넘긴다. 대상이
    줄어든 것(이미 옮겨졌거나 보류로 바뀐 것)은 받는다."""
    ok = {tuple(e) for e in expect} if expect is not None else None
    extra = sorted(p for p, h in planned if (p, h) not in ok) if ok is not None else []
    if extra:
        raise RuntimeError("확인받지 않았거나 확인 뒤 바뀐 노드가 이행 계획에 들었다 — 쓰지 않았다. "
                           "`osk doctor --migrate`로 새 확인을 받는다: " + ", ".join(extra))


def apply(vault: Vault, expect=None) -> dict:
    """계획대로 옮긴다. 전수 목록을 먼저 적고, 노드마다 이행 기록을 남긴 뒤 쓴다(Mechanism §5 1·3항).
    끝나면 전수 목록을 결과와 보류로 닫는다. 동기화와 쓰기는 같은 잠금을 기다린다. `expect`는 확인받은
    대상이다(`_confirmed`)."""
    with core.mutation_lock(vault):
        p = plan(vault)
        _confirmed([(n["path"], n["before"]) for n in p["nodes"] if n["new"] is not None], expect)
        day = core.now_kst()[:10]
        manifest = events_path(vault).parent / f"evidence-section-{day}.md"
        k = 1
        while manifest.exists():
            k += 1
            manifest = events_path(vault).parent / f"evidence-section-{day}-{k}.md"
        core.atomic_write(manifest, _manifest(p, day).encode("utf-8"))
        written = 0
        for node in p["nodes"]:
            if node["new"] is None:
                continue
            path = vault.root / node["path"]
            if sha256_bytes(path.read_bytes()) != node["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {node['path']}")
            done = Counter(it["action"] for it in node["items"])
            core.ledger_append(events_path(vault), {"kind": "transform", "source": node["path"], "dest": node["path"],
                                        "before": node["before"], "after": sha256_bytes(node["new"]),
                                        "rule": RULE, "note": f"줄 {done['line']} · 덮임 {done['covered']}"})
            core.atomic_write(path, node["new"])
            written += 1
        holds = [f"- `{n['path']}` `{it['entry']}` — {it['reason']}"
                 for n in p["nodes"] for it in n["items"] if it["action"] == "hold"]
        c = p["counts"]
        close = ["## 결과", "", f"- 쓴 노드 {written}개 · 줄 {c['line']} · 덮임 {c['covered']} · 보류 {c['hold']}",
                 "- 보호영역: " + (", ".join(p["regions"]) + " — 사용자 승인(`osk approve`)이 필요하다"
                                  if p["regions"] else "없음"), "", "### 보류", "", *(holds or ["없음"]), ""]
        core.atomic_write(manifest, (_manifest(p, day) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, "nodes": written, **c, "protected_regions": p["regions"],
            "holds": len(holds), "manifest": posix_rel(manifest, vault.root),
            "after": {n["path"]: sha256_bytes(n["new"]) for n in p["nodes"] if n["new"] is not None}}


def pending(vault: Vault) -> int:
    """옮길 노드 수 — `osk doctor`의 점검(읽기만). 보류만 남은 노드는 세지 않는다 — 세면 doctor가
    영구히 경고하고 `--migrate`마다 빈 전수 목록이 생긴다. 계획은 남은 항목에만 비싸다."""
    return sum(1 for n in plan(vault)["nodes"] if n["new"])


# ── v5.6: 관측 절 제목 `## 근거` → `# 관측` (헌법 제8조 6항, Mechanism §4-1 1항) ──
HEADING_RULE = "관측 절 제목 `## 근거` → `# 관측` (v5.6 — 헌법 제8조 6항)"
_OLD_HEAD = re.compile(r"^ {0,3}##[ \t]+" + rechecks.EVIDENCE + r"[ \t#]*(\r?)$")


def cited_headings(idx) -> dict[str, set[str]]:
    """노드 id → 다른 노드가 `derived-from`이나 본문 링크로 가리킨 그 노드의 제목들. 제목의 범위를 바꾸는
    기계적 변환이 이것으로 참조를 지킨다 — 제목 이행(`heading_plan`)과 관측 절 수리(`evidence_repair`)."""
    cited: dict[str, set[str]] = defaultdict(set)
    for _n, (path, _kind) in idx.nodes.items():
        n = idx.node(path)
        for ref in [*_refs(n.meta.get("derived-from")), *n.wikirefs()]:
            t = rechecks.target(str(ref), idx) if "#" in str(ref) else None
            if t and "#" in t[0]:
                key, heading = t[0].split("#", 1)
                cited[key].add(heading)
    return cited


def heading_plan(vault: Vault) -> list[dict]:
    """관측 절이 이행 전 제목 `## 근거`로 열리는 노드와 바꾼 바이트 — 쓰지 않는다. 제목 행만 바꾸고
    frontmatter와 수정시간은 그대로 둔다. 주장과 관측 줄은 한 글자도 바뀌지 않는 표기 이행이고, 관련
    상태(제목 앞까지)도 그대로라 재검토 후보가 생기지 않는다. 바꾼 뒤 같은 자리에서 관측 절로 읽히지
    않거나(본문 맨 앞의 `# 관측`은 노드 제목이다) 상태가 달라지거나, 다른 노드가 `derived-from`이나
    본문 링크로 가리킨 제목 범위가 달라지면(`#근거`가 사라지고, H1 `# 관측`이 앞 H1의 범위를 닫는다)
    보류로 둔다 — `## 근거`도 읽힌다."""
    idx = graph.Index(vault)
    cited = cited_headings(idx)
    out = []
    for _n, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        data = path.read_bytes()
        off = contract.body_offset(data)
        try:
            body = data[off:].decode("utf-8")
        except UnicodeDecodeError:
            continue
        span = rechecks.evidence_span(body)
        end = body.find("\n", span[0]) if span else -1
        m = _OLD_HEAD.match(body[span[0]:end if end >= 0 else len(body)]) if span else None
        if m is None:
            continue
        line_end = span[0] + m.end()
        new_body = body[:span[0]] + "# " + rechecks.OBSERVATION + m.group(1) + body[line_end:]
        new = data[:off] + new_body.encode("utf-8")
        node_id = idx.node(path).id
        item = {"path": posix_rel(path, vault.root), "id": node_id, "before": sha256_bytes(data), "new": new}
        moved = sorted(h for h in cited.get(node_id, ())
                       if rechecks.heading_range(data, h) != rechecks.heading_range(new, h))
        if ((rechecks.evidence_span(new_body) or (None,))[0] != span[0]
                or rechecks.state(new) != rechecks.state(data)):
            item.update(new=None, reason="바꾸면 관측 절로 읽히지 않는다 — 본문 맨 앞의 `# 관측`은 노드 제목이다")
        elif moved:
            item.update(new=None, reason="제목으로 참조된다(" + ", ".join(f"`#{h}`" for h in moved)
                        + ") — 바꾸면 그 범위가 달라진다(인용은 재검토 후보가 되고, 링크는 가리키던 곳을 잃는다)")
        out.append(item)
    return _hold_pending_items(vault, out, idx)


def heading_apply(vault: Vault, expect=None) -> dict:
    """제목을 바꾼다. 전수 목록을 먼저 적고, 노드마다 이행 기록을 남긴 뒤 쓴다(Mechanism §5 1·3항).
    `expect`는 확인받은 대상이다(`_confirmed`)."""
    with core.mutation_lock(vault):
        items = heading_plan(vault)
        _confirmed([(it["path"], it["before"]) for it in items if it["new"] is not None], expect)
        day = core.now_kst()[:10]
        manifest = events_path(vault).parent / f"observation-heading-{day}.md"
        k = 1
        while manifest.exists():
            k += 1
            manifest = events_path(vault).parent / f"observation-heading-{day}-{k}.md"
        holds = [f"- `{it['path']}` — {it['reason']}" for it in items if it["new"] is None]
        todo = [it for it in items if it["new"] is not None]
        head = [f"# 관측 절 제목 이행 — {day}", "",
                f"노드 끝 관측 절의 제목 `## 근거`를 `# 관측`으로 바꾼다. 규칙 `{HEADING_RULE}`. 제목 행만 바꾸며",
                "frontmatter·수정시간·관련 상태는 그대로다.", "",
                f"## 대상 — 노드 {len(todo)}개 · 보류 {len(holds)}", "", *(f"- `{it['path']}` → 바꾼다" for it in todo),
                *(h.replace("` — ", "` → 보류 — ", 1) for h in holds), ""]
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        for it in todo:
            path = vault.root / it["path"]
            if sha256_bytes(path.read_bytes()) != it["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {it['path']}")
            after_hash = sha256_bytes(it["new"])
            core.ledger_append(events_path(vault), {"kind": "transform", "source": it["path"], "dest": it["path"],
                                        "before": it["before"], "after": after_hash,
                                        "rule": HEADING_RULE})
            core.atomic_write(path, it["new"])
            distillation_store.carry_units(
                vault, it["id"], it["before"], after_hash,
                [(rechecks.EVIDENCE, [rechecks.OBSERVATION])], obs_only=True)
        close = ["## 결과", "", f"- 쓴 노드 {len(todo)}개 · 보류 {len(holds)}",
                 "- 보호영역: " + (", ".join(regions) + " — 사용자 승인(`osk approve`)이 필요하다"
                                  if regions else "없음"), "", "### 보류", "", *(holds or ["없음"]), ""]
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, "nodes": len(todo), "holds": len(holds), "protected_regions": regions,
            "manifest": posix_rel(manifest, vault.root), "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}


# ── v6.2: 관측 줄 날짜를 원본 턴의 날로 맞춤 (#442) ─────────────────────────────────
DATE_RULE = "관측 줄 날짜를 원본 턴의 날로 맞춤 (v6.2 — #442)"


def _collect_round_refs(idx, records: raw.Records) -> tuple[list[tuple], dict[Path, set[int]]]:
    """관측 절에 라운드 줄이 있는 노드와, 그 줄들이 가리키는 `(기록 파일 → 라운드 번호 집합)`."""
    candidates, by_file = [], defaultdict(set)
    for _name_, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            data = path.read_bytes()
            off = contract.body_offset(data)
            body = data[off:].decode("utf-8")
            node_id = idx.node(path).id
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        span = rechecks.evidence_span(body)
        if span is None:
            continue
        has_round = False
        for m in evidence.lines(body):
            coord = m.group(2)
            parsed = raw.parse_round_coord(coord) if evidence.kind(coord) == "round" else None
            if parsed is None:
                continue
            has_round = True
            try:
                rp = records.file(parsed[0])
                expanded = raw.expand_round_coord(coord, records.rounds(rp))
            except (OSError, ValueError):
                continue
            if expanded is not None:
                by_file[rp].update(expanded[1])
        if has_round:
            candidates.append((path, node_id, data, off, body, span))
    return candidates, by_file


def _resolve_round_dates(vault: Vault, by_file: dict[Path, set[int]]) -> dict[tuple[Path, int], str]:
    """참조된 인용 라운드마다 원본 턴 날짜(`YYYY-MM-DD`, KST)를 구한다.
    머리말의 `turn_date`를 먼저 쓰고, 없으면 이 기기의 원본 전사에서 대화당 한 번씩 읽는다.
    Antigravity는 rewind 시 `step_index`가 재사용되므로 `user_sha256`으로 당시 세대를 가른다."""
    resolved: dict[tuple[Path, int], str] = {}
    need: dict[tuple[str, str], set[str]] = defaultdict(set)
    ag_need: dict[tuple[str, str], list[tuple[str, str | None]]] = defaultdict(list)
    sources: dict[tuple[str, str], str] = {}
    round_keys: dict[tuple[Path, int], tuple] = {}
    for rp, indices in by_file.items():
        text = raw.read_exact(rp)
        spans = raw.round_spans(text)
        for i in indices:
            if i not in spans:
                continue
            chunk = text[spans[i][0]:spans[i][1]]
            if day := raw.cited_date(chunk):
                resolved[(rp, i)] = day
                continue
            try:
                hdr = raw.cited_header(chunk)
            except ValueError:
                continue
            if not hdr:
                continue
            conv = (hdr["harness"], hdr["conversation"])
            if (src := hdr.get("source")) and (conv not in sources or not Path(sources[conv]).is_file()):
                sources[conv] = src
            if hdr["harness"] == "antigravity":
                ag_key = (hdr["turn"], hdr.get("user_sha256"))
                ag_need[conv].append(ag_key)
                round_keys[(rp, i)] = ("antigravity", conv, ag_key)
            else:
                need[conv].add(hdr["turn"])
                round_keys[(rp, i)] = ("turn", conv, hdr["turn"])
    _fill_transcript_dates(vault, need, ag_need, sources, round_keys, resolved)
    return resolved


def _fill_transcript_dates(vault: Vault, need: dict, ag_need: dict, sources: dict,
                           round_keys: dict, resolved: dict) -> None:
    conv_days: dict[tuple, dict] = {}
    for (harness, sid), turns in need.items():
        src = _locate_safe(vault, harness, sid, sources.get((harness, sid)))
        conv_days[("turn", (harness, sid))] = conversation_capture.turn_dates(harness, sid, src, turns)
    for (harness, sid), items in ag_need.items():
        src = _locate_safe(vault, harness, sid, sources.get((harness, sid)))
        conv_days[("antigravity", (harness, sid))] = conversation_capture.antigravity_cited_dates(src, items)
    for pair, (mode, conv, key) in round_keys.items():
        if day := conv_days.get((mode, conv), {}).get(key):
            resolved[pair] = day


def _locate_safe(vault: Vault, harness: str, sid: str, saved: str | None) -> str | None:
    try:
        return conversation_capture.locate_transcript(vault, harness, sid, saved)
    except (OSError, ValueError):
        return None


def _rewrite_node_dates(vault: Vault, path: Path, node_id: str, data: bytes, off: int, body: str,
                        span: tuple[int, int], records: raw.Records,
                        resolved: dict[tuple[Path, int], str]) -> dict | None:
    head, section = body[:span[0]], body[span[0]:]
    raw_lines = section.split("\n")
    out_lines, changes = [raw_lines[0]], []
    for raw_line in raw_lines[1:]:
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line
        m = evidence.PARSE_LINE.match(line)
        if m and evidence.kind(m.group(2)) == "round":
            day, coord = m.group(1), m.group(2)
            dates = _line_resolved_dates(coord, records, resolved)
            if dates and not (min(dates) <= day <= max(dates)):
                fixed = max(dates)
                new_line = f"- {fixed}" + line[len(f"- {day}"):]
                changes.append({"coordinate": coord, "was": day, "fixed": fixed,
                                "old_line": line, "new_line": new_line})
                line = new_line
        out_lines.append(line + cr)
    if not changes:
        return None
    new_body = head + "\n".join(out_lines)
    new = data[:off] + new_body.encode("utf-8")
    item = {"path": posix_rel(path, vault.root), "id": node_id,
            "before": sha256_bytes(data), "new": new, "changes": changes}
    if ((rechecks.evidence_span(new_body) or (None,))[0] != span[0]
            or rechecks.state(new) != rechecks.state(data)):
        item.update(new=None, reason="날짜를 바꾼 뒤 관측 절 경계나 관련 상태가 달라진다")
    return item


def _line_resolved_dates(coord: str, records: raw.Records, resolved: dict[tuple[Path, int], str]) -> list[str]:
    parsed = raw.parse_round_coord(coord)
    if parsed is None:
        return []
    try:
        rp = records.file(parsed[0])
        expanded = raw.expand_round_coord(coord, records.rounds(rp))
    except (OSError, ValueError):
        return []
    if expanded is None:
        return []
    nums = expanded[1]
    found = [resolved[(rp, n)] for n in nums if (rp, n) in resolved]
    return found if len(found) == len(nums) else []


def date_plan(vault: Vault) -> list[dict]:
    """원본 턴의 날과 어긋난 관측 줄이 있는 노드와 바꾼 바이트 — 쓰지 않는다(#442).
    관측 줄의 날짜 토큰만 제자리에서 바꾸고 frontmatter·수정시간·관련 상태는 그대로 두므로
    재검토 후보가 생기지 않는다. 전사가 이 기기에 없어 턴 날짜를 모르는 줄은 건드리지 않는다."""
    idx, records = graph.Index(vault), raw.Records(vault)
    candidates, by_file = _collect_round_refs(idx, records)
    if not by_file:
        return []
    resolved = _resolve_round_dates(vault, by_file)
    if not resolved:
        return []
    items = []
    for path, node_id, data, off, body, span in candidates:
        if item := _rewrite_node_dates(vault, path, node_id, data, off, body, span, records, resolved):
            items.append(item)
    return _hold_pending_items(vault, items, idx)


def _date_manifest_lines(day: str, todo: list[dict], holds: list[str]) -> list[str]:
    total_lines = sum(len(it["changes"]) for it in todo)
    head = [f"# 관측 줄 날짜 이행 — {day}", "",
            f"인용 라운드 관측 줄의 날짜를 원본 턴의 날(KST)로 맞춘다. 규칙 `{DATE_RULE}`. 관측 줄의",
            "날짜 토큰만 바꾸며 frontmatter·수정시간·관련 상태는 그대로다.", "",
            f"## 대상 — 노드 {len(todo)}개 · 줄 {total_lines}개 · 보류 {len(holds)}", ""]
    for it in todo:
        summary = ", ".join(f"`{c['coordinate']}` {c['was']}→{c['fixed']}" for c in it["changes"])
        head.append(f"- `{it['path']}` — {summary}")
    head.extend(h.replace("` — ", "` → 보류 — ", 1) for h in holds)
    head.append("")
    return head


def date_apply(vault: Vault, expect=None) -> dict:
    """관측 줄 날짜를 원본 턴의 날로 맞춘다. 전수 목록과 이행 기록을 먼저 남긴 뒤 쓰고,
    로컬 증류 저널의 보존 문단 해시도 함께 이어 적어 미ACK 영수증을 보존한다."""
    with core.mutation_lock(vault):
        items = date_plan(vault)
        _confirmed([(it["path"], it["before"]) for it in items if it["new"] is not None], expect)
        day = core.now_kst()[:10]
        manifest = events_path(vault).parent / f"observation-dates-{day}.md"
        k = 1
        while manifest.exists():
            k += 1
            manifest = events_path(vault).parent / f"observation-dates-{day}-{k}.md"
        holds = [f"- `{it['path']}` — {it['reason']}" for it in items if it["new"] is None]
        todo = [it for it in items if it["new"] is not None]
        head = _date_manifest_lines(day, todo, holds)
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        total_lines = 0
        for it in todo:
            path = vault.root / it["path"]
            if sha256_bytes(path.read_bytes()) != it["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {it['path']}")
            n_lines = len(it["changes"])
            after_hash = sha256_bytes(it["new"])
            core.ledger_append(events_path(vault), {"kind": "transform", "source": it["path"], "dest": it["path"],
                                        "before": it["before"], "after": after_hash,
                                        "rule": DATE_RULE, "note": f"줄 {n_lines}"})
            core.atomic_write(path, it["new"])
            distillation.carry_date_fix(vault, it["id"], it["before"], after_hash,
                                        [(c["old_line"], c["new_line"]) for c in it["changes"]])
            total_lines += n_lines
        close = ["## 결과", "", f"- 쓴 노드 {len(todo)}개 · 줄 {total_lines}개 · 보류 {len(holds)}",
                 "- 보호영역: " + (", ".join(regions) + " — 사용자 승인(`osk approve`)이 필요하다"
                                  if regions else "없음"), "", "### 보류", "", *(holds or ["없음"]), ""]
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, "nodes": len(todo), "lines": total_lines, "holds": len(holds),
            "protected_regions": regions, "manifest": posix_rel(manifest, vault.root),
            "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}


# ── v6.2: 포크 사본 중복 관측 줄 묶기 (#442) ──────────────────────────────────────
DEDUP_RULE = "포크 사본 중복 관측 줄 묶기 (v6.2 — #442)"


def _coord_date(records: raw.Records, coord: str) -> str | None:
    rm = raw.ROUND.match(coord)
    if rm is None:
        return None
    try:
        rp = records.file(rm["record"])
        return records.round_dates(rp).get(int(rm["first"]))
    except (OSError, ValueError):
        return None


def _fork_dup_actions(raw_lines: list[str], records: raw.Records) -> list[dict]:
    """한 노드의 관측 절에서 서로 다른 포크 기록이 같은 Claude `(UUID, user_sha256)`를 가리키는
    줄을 정리한다(#442). 입장·내용이 모두 같은 줄만 제거하고, 내용이 다르거나 입장이 다른 줄은
    관측 문구를 보존한 채 첫(정본) 기록의 좌표로만 통일한다."""
    groups: dict[tuple, list[tuple[int, str, str, str, str, str, str]]] = defaultdict(list)
    for i in range(1, len(raw_lines)):
        line = raw_lines[i].rstrip("\r")
        m = evidence.PARSE_LINE.match(line)
        if not (m and evidence.kind(m.group(2)) == "round"):
            continue
        rm = raw.ROUND.match(m.group(2))
        if rm is None or rm["last"] is not None:
            continue
        try:
            rp = records.file(rm["record"])
            tkey = records.claude_turn_key(rp, int(rm["first"]))
        except (OSError, ValueError):
            continue
        if tkey is not None:
            groups[tkey].append((i, raw.record_name(rp), m.group(1), m.group(2), m.group(3), m.group(4), line))
    actions = []
    for (_harness, turn, _usha), rows in groups.items():
        if len({rec for _, rec, *_ in rows}) < 2:
            continue
        kept_rec, kept_coord = rows[0][1], rows[0][3]
        kept_date = _coord_date(records, kept_coord)
        seen = {(st, " ".join(txt.split())): ln for _, rec, _, _, st, txt, ln in rows if rec == kept_rec}
        for li, rec, day, coord, stance, txt, line in rows[1:]:
            if rec == kept_rec:
                continue
            ckey = (stance, " ".join(txt.split()))
            if ckey in seen:
                actions.append({"action": "drop", "index": li, "turn": turn, "stance": stance,
                                "kept_coordinate": kept_coord, "old_coordinate": coord,
                                "old_line": line, "new_line": seen[ckey]})
            else:
                new_line = f"- {kept_date or day} · `{kept_coord}`" + (f" · {stance}" if stance else "") + f" — {txt}"
                seen[ckey] = new_line
                actions.append({"action": "unify", "index": li, "turn": turn, "stance": stance,
                                "kept_coordinate": kept_coord, "old_coordinate": coord,
                                "old_line": line, "new_line": new_line})
    return actions


def _dedup_node(vault: Vault, path: Path, node_id: str, records: raw.Records) -> dict | None:
    try:
        data = path.read_bytes()
        off = contract.body_offset(data)
        body = data[off:].decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    span = rechecks.evidence_span(body)
    if span is None:
        return None
    head, section = body[:span[0]], body[span[0]:]
    raw_lines = section.split("\n")
    actions = _fork_dup_actions(raw_lines, records)
    if not actions:
        return None
    by_ix = {a["index"]: a for a in actions}
    out_lines = []
    for i, raw_line in enumerate(raw_lines):
        act = by_ix.get(i)
        if act is None:
            out_lines.append(raw_line)
        elif act["action"] == "unify":
            cr = "\r" if raw_line.endswith("\r") else ""
            out_lines.append(act["new_line"] + cr)
    new_body = head + "\n".join(out_lines)
    new = data[:off] + new_body.encode("utf-8")
    item = {"path": posix_rel(path, vault.root), "id": node_id,
            "before": sha256_bytes(data), "new": new, "actions": actions}
    if ((rechecks.evidence_span(new_body) or (None,))[0] != span[0]
            or rechecks.state(new) != rechecks.state(data)):
        item.update(new=None, reason="중복 줄을 정리한 뒤 관측 절 경계나 관련 상태가 달라진다")
    return item


def dedup_plan(vault: Vault) -> list[dict]:
    """서로 다른 포크 기록이 같은 Claude `(UUID, user_sha256)`를 가리키는 관측 줄이 겹친 노드 목록(#442).
    같은 기록의 복수 관측은 건드리지 않으며, 내용이 다른 줄은 삭제하지 않고 좌표만 정본 기록으로 통일한다."""
    idx, records = graph.Index(vault), raw.Records(vault)
    items = []
    for _name_, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            node_id = idx.node(path).id
        except (OSError, ValueError):
            continue
        if item := _dedup_node(vault, path, node_id, records):
            items.append(item)
    return _hold_pending_items(vault, items, idx)


def _dedup_manifest_lines(day: str, todo: list[dict], holds: list[str]) -> list[str]:
    dropped = sum(a["action"] == "drop" for it in todo for a in it["actions"])
    unified = sum(a["action"] == "unify" for it in todo for a in it["actions"])
    head = [f"# 포크 사본 중복 관측 줄 이행 — {day}", "",
            f"서로 다른 포크 기록이 같은 Claude 원본 턴(UUID·user_sha256)을 가리키는 관측 줄을 정리한다. "
            f"규칙 `{DEDUP_RULE}`. 입장·내용이 모두 같은 줄만 제거하고, 내용이 다른 줄은 좌표만 정본 기록으로 "
            "통일한다. frontmatter·수정시간·관련 상태는 그대로다.", "",
            f"## 대상 — 노드 {len(todo)}개 · 제거 줄 {dropped}개 · 좌표 통일 {unified}개 · 보류 {len(holds)}", ""]
    for it in todo:
        head.append(f"### `{it['path']}`")
        for a in it["actions"]:
            tag = "동일 줄 제거" if a["action"] == "drop" else "좌표 통일"
            stance_note = f" ({a['stance']})" if a.get("stance") else ""
            head.append(f"- {tag} `{a['old_coordinate']}`→`{a['kept_coordinate']}`{stance_note}: {a['old_line']}")
    head.extend(h.replace("` — ", "` → 보류 — ", 1) for h in holds)
    head.append("")
    return head


def dedup_apply(vault: Vault, expect=None) -> dict:
    """포크 사본 중복 관측 줄을 정리한다. 전수 목록과 이행 기록을 먼저 남긴 뒤 쓰고,
    로컬 증류 저널의 보존 문단·출처 해시도 함께 이어 적는다."""
    with core.mutation_lock(vault):
        items = dedup_plan(vault)
        _confirmed([(it["path"], it["before"]) for it in items if it["new"] is not None], expect)
        day = core.now_kst()[:10]
        manifest = events_path(vault).parent / f"fork-duplicates-{day}.md"
        k = 1
        while manifest.exists():
            k += 1
            manifest = events_path(vault).parent / f"fork-duplicates-{day}-{k}.md"
        holds = [f"- `{it['path']}` — {it['reason']}" for it in items if it["new"] is None]
        todo = [it for it in items if it["new"] is not None]
        head = _dedup_manifest_lines(day, todo, holds)
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        total_lines = total_dropped = total_unified = 0
        for it in todo:
            path = vault.root / it["path"]
            if sha256_bytes(path.read_bytes()) != it["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {it['path']}")
            n_drop = sum(a["action"] == "drop" for a in it["actions"])
            n_uni = sum(a["action"] == "unify" for a in it["actions"])
            after_hash = sha256_bytes(it["new"])
            core.ledger_append(events_path(vault), {"kind": "transform", "source": it["path"], "dest": it["path"],
                                        "before": it["before"], "after": after_hash,
                                        "rule": DEDUP_RULE, "note": f"제거 {n_drop} · 좌표 통일 {n_uni}"})
            core.atomic_write(path, it["new"])
            distillation.carry_date_fix(vault, it["id"], it["before"], after_hash,
                                        [(a["old_line"], a["new_line"]) for a in it["actions"]])
            total_lines += len(it["actions"])
            total_dropped += n_drop
            total_unified += n_uni
        close = ["## 결과", "",
                 f"- 쓴 노드 {len(todo)}개 · 제거 줄 {total_dropped}개 · 좌표 통일 {total_unified}개 · 보류 {len(holds)}",
                 "- 보호영역: " + (", ".join(regions) + " — 사용자 승인(`osk approve`)이 필요하다"
                                  if regions else "없음"), "", "### 보류", "", *(holds or ["없음"]), ""]
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    return {"ok": True, "nodes": len(todo), "lines": total_lines, "dropped": total_dropped,
            "unified": total_unified, "holds": len(holds), "protected_regions": regions,
            "manifest": posix_rel(manifest, vault.root),
            "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}


# ── v6.3: 구형 3칸 관측 줄 → 2칸 공식 형식 (#491 Step 4) ────────────────────────
TWO_COL_RULE = "구형 3칸 관측 줄 → 2칸 공식 형식 (v6.3 — #491)"
_DAY_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})\b")


def _created_day(meta: dict) -> str | None:
    m = _DAY_PREFIX.match(str(meta.get("created") or "").strip())
    if not m:
        return None
    try:
        datetime.strptime(m.group(1), "%Y-%m-%d")
        return m.group(1)
    except ValueError:
        return None


def _rewrite_two_col_lines(section: str) -> tuple[str, list[dict], str | None]:
    """관측 절의 유효한 단독 구형 3칸 줄을 2칸 공식 형식으로 1:1 치환한다(#491 Step 4)."""
    if "\r" in section.replace("\r\n", ""):
        return section, [], "관측 절에 단독 CR 줄바꿈이 있어 수동 정리가 필요하다"
    raw_lines = section.split("\n")
    out_lines, changes, hold_reason = [raw_lines[0]], [], None
    for i in range(1, len(raw_lines)):
        raw_line = raw_lines[i]
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line
        conv = evidence.convert_legacy_3col(line)
        if conv is None:
            out_lines.append(raw_line)
            continue
        if evidence.has_continuation(raw_lines, i):
            hold_reason = ("구형 3칸 줄에 이어진 행이 있다 — 먼저 `osk doctor --repair`로 여러 줄을 "
                           "한 줄로 합친 뒤 이행한다")
            out_lines.append(raw_line)
            continue
        new_line, stance, prefixed = conv
        if not evidence.LINE_2COL.fullmatch(new_line):
            hold_reason = "변환한 줄이 2칸 공식 형식에 맞지 않는다"
            out_lines.append(raw_line)
            continue
        lm = evidence.LEGACY_3COL.match(line)
        changes.append({"day": lm.group(1), "coord": lm.group(2), "stance": stance, "prefixed": prefixed,
                        "old_line": line, "new_line": new_line})
        out_lines.append(new_line + cr)
    return "\n".join(out_lines), changes, hold_reason


def _posthoc_entries(created_day: str | None, changes: list[dict]) -> tuple[list[dict], list[dict]]:
    posthoc, unknown = [], []
    for c in changes:
        if c["stance"] != "반례":
            continue
        if created_day is None:
            unknown.append(c)
        elif c["day"] > created_day:
            posthoc.append(c)
    return posthoc, unknown


def _two_col_check_holds(data: bytes, new: bytes, new_body: str, span_start: int,
                         node_id: str, cited: dict[str, set[str]],
                         pending: dict[str, list[dict]]) -> tuple[str | None, list[str]]:
    if reason := _pending_hold_reason(pending.get(node_id)):
        return reason, []
    if ((rechecks.evidence_span(new_body) or (None,))[0] != span_start
            or rechecks.state(new) != rechecks.state(data)):
        return "2칸으로 바꾼 뒤 관측 절 경계나 관련 상태가 달라진다", []
    moved = sorted(h for h in cited.get(node_id, ())
                   if rechecks.heading_range(data, h) != rechecks.heading_range(new, h))
    broken = [h for h in moved if rechecks.heading_range(new, h) is None]
    if broken:
        return ("제목 참조(" + ", ".join(f"`#{h}`" for h in broken)
                + ")가 바꾼 뒤 해석되지 않는다"), []
    return None, moved


def _two_col_node(vault: Vault, path: Path, node, cited: dict[str, set[str]],
                  pending: dict[str, list[dict]]) -> dict | None:
    try:
        data = path.read_bytes()
        off = contract.body_offset(data)
        body = data[off:].decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    span = rechecks.evidence_span(body)
    if span is None:
        return None
    new_sec, changes, hold_reason = _rewrite_two_col_lines(body[span[0]:])
    if not changes and hold_reason is None:
        return None
    new_body = body[:span[0]] + new_sec
    new = data[:off] + new_body.encode("utf-8")
    created_day = _created_day(node.meta)
    posthoc, unknown = _posthoc_entries(created_day, changes)
    carried: list[str] = []
    if hold_reason is None:
        hold_reason, carried = _two_col_check_holds(data, new, new_body, span[0], node.id, cited, pending)
    item = {"path": posix_rel(path, vault.root), "id": node.id, "before": sha256_bytes(data),
            "new": None if hold_reason else new, "changes": changes, "created_day": created_day,
            "posthoc": posthoc, "posthoc_unknown": unknown, "carried_headings": carried}
    if hold_reason:
        item["reason"] = hold_reason
    return item


def two_col_plan(vault: Vault) -> list[dict]:
    """구형 3칸 관측 줄이 있는 노드와 2칸 1:1 치환 결과 — 쓰지 않는다(#491 Step 4).
    frontmatter·`updated`·`rechecks.state`·CRLF·빈 줄을 그대로 보존하며, 미완료 증류 작업이
    걸렸거나 연속 행·단독 CR·제목 해석 깨짐이 있는 노드는 보류로 낸다."""
    idx = graph.Index(vault)
    candidates = []
    for _name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            n = idx.node(path)
        except (OSError, ValueError):
            continue
        if evidence.legacy_3col_lines(n.body):
            candidates.append((path, n))
    if not candidates:
        return []
    cited = cited_headings(idx)
    pending = _pending_by_node(vault, {n.id for _, n in candidates}, idx)
    out = []
    for path, n in candidates:
        if item := _two_col_node(vault, path, n, cited, pending):
            out.append(item)
    return _hold_pending_items(vault, out, idx)


def two_col_holds(vault: Vault) -> list[dict]:
    """3칸 → 2칸 이행에서 보류된 노드 목록(`path`·`reason`) — `doctor`가 숨기지 않게 노출한다."""
    return [{"path": it["path"], "reason": it["reason"]}
            for it in two_col_plan(vault) if it["new"] is None]


def migration_holds(vault: Vault) -> list[dict]:
    """`doctor --vault`/`--migrate`가 숨기지 않고 보고할 보류 항목 목록(#491 Step 4).
    필수 3칸 이행 보류 전체와, 미완료 증류 작업 때문에 선행 이행(`v5.4`·`heading`·`date`·`dedup`)에서
    일시 보류된 노드를 경로 기준으로 중복 없이 모은다."""
    holds = two_col_holds(vault)
    if next(distillation_store.iter_jobs(vault), None) is None:
        return holds
    seen = {h["path"] for h in holds}
    predecessors = (
        ("비노드 derived-from → 관측 줄 (v5.4)", lambda: plan(vault)["nodes"]),
        ("관측 절 제목 `## 근거` → `# 관측` (v5.6)", lambda: heading_plan(vault)),
        ("관측 줄 날짜를 원본 턴의 날로 맞춤 (v6.2)", lambda: date_plan(vault)),
        ("포크 사본 중복 관측 줄 묶기 (v6.2)", lambda: dedup_plan(vault)),
    )
    for label, fetch in predecessors:
        for it in fetch():
            if it.get("pending_distillation") and it["path"] not in seen:
                seen.add(it["path"])
                holds.append({"path": it["path"], "reason": it["reason"], "migration": label})
    return holds


def _job_node_ids(vault: Vault) -> set[str]:
    """로컬 증류 저널이 참조하는 대상·출처 노드 ID 집합 — 대량 이행 시 불필요한 저널 순회를 피한다."""
    ids: set[str] = set()
    for _path, job in distillation_store.iter_jobs(vault):
        target = job.get("target")
        if isinstance(target, dict) and target.get("id"):
            ids.add(str(target["id"]))
        for src in job.get("sources") or ():
            if isinstance(src, dict) and src.get("id"):
                ids.add(str(src["id"]))
    return ids


def _two_col_manifest_head(day: str, todo: list[dict], holds: list[str]) -> list[str]:
    sc = Counter(c["stance"] for it in todo for c in it["changes"])
    skipped = sum(1 for it in todo for c in it["changes"] if c["stance"] != "지지" and not c["prefixed"])
    total_lines = sum(len(it["changes"]) for it in todo)
    head = [f"# 구형 3칸 관측 줄 → 2칸 공식 형식 이행 — {day}", "",
            f"규칙: `{TWO_COL_RULE}`",
            "변환: `· 지지 — X` → `— X`, `· 조건 — X` → `— 조건: X`, `· 반례 — X` → `— 반례: X` "
            "(이미 같은 접두어로 시작하면 중복 부착 생략). frontmatter·수정시간·관련 상태는 그대로 둔다.", "",
            f"## 대상 — 노드 {len(todo)}개 · 줄 {total_lines}개 "
            f"(지지 {sc['지지']} · 조건 {sc['조건']} · 반례 {sc['반례']} · 접두 생략 {skipped}) · 보류 {len(holds)}", ""]
    for it in todo:
        nc = Counter(c["stance"] for c in it["changes"])
        nskip = sum(1 for c in it["changes"] if c["stance"] != "지지" and not c["prefixed"])
        parts = [f"{s} {nc[s]}" for s in evidence.STANCES if nc[s]]
        if nskip:
            parts.append(f"접두 생략 {nskip}")
        head.append(f"- `{it['path']}` — {len(it['changes'])}줄 ({', '.join(parts)})")
    head.extend(h.replace("` — ", "` → 보류 — ", 1) for h in holds)
    head.append("")
    return head


def _two_col_manifest_close(todo: list[dict], holds: list[str], regions: list[str],
                            carried: int) -> list[str]:
    total_lines = sum(len(it["changes"]) for it in todo)
    region_line = (", ".join(regions) + " — 사용자 승인(`osk approve`)이 필요하다 "
                   "(승인하면 2칸이 승인본이 되고, `osk revert`로 반려하면 구형 3칸과 검증 실패가 돌아온다)"
                   if regions else "없음")
    close = ["## 결과", "",
             f"- 쓴 노드 {len(todo)}개 · 바꾼 줄 {total_lines}개 · 보류 {len(holds)}"
             + (f" · 제목 참조 재검토 승계 {carried}건" if carried else ""),
             f"- 보호영역: {region_line}", "", "### 보류", "", *(holds or ["없음"]), "",
             "## 사후 반례 참고", "",
             "이관 대상 중 원래 입장이 `반례`이고 관측 날짜가 노드 생성일(KST)보다 늦은 줄의 참고 목록이다. "
             "날짜만으로 본문 미반영을 단정하지 않으며, 필요 시 원 노드를 열어 본문 반영 여부를 확인한다.", ""]
    refs = [f"- `{it['path']}` (`{it['id']}`, created {it['created_day']}) — "
            f"{c['day']} · `{c['coord']}`: {c['old_line']}"
            for it in todo for c in it["posthoc"]]
    unknowns = [f"- `{it['path']}` (`{it['id']}`, created 판정 불가) — "
                f"{c['day']} · `{c['coord']}`: {c['old_line']}"
                for it in todo for c in it["posthoc_unknown"]]
    close.extend(refs or ["없음"])
    if unknowns:
        close.extend(["", "### 사후 반례 판정 불가 (created 날짜 누락·비정형)", "", *unknowns])
    close.append("")
    return close


def _fresh_txt_manifest(vault: Vault, stem: str) -> Path:
    """Obsidian 네이티브 검색·그래프 잡음을 막기 위해 `.txt` 확장자로 이행 장부를 연다(#491 Step 4)."""
    manifest = events_path(vault).parent / f"{stem}.txt"
    k = 1
    while manifest.exists():
        k += 1
        manifest = events_path(vault).parent / f"{stem}-{k}.txt"
    return manifest


def two_col_apply(vault: Vault, expect=None) -> dict:
    """구형 3칸 관측 줄을 2칸 공식 형식으로 1:1 이행한다(#491 Step 4).
    전수 목록(`.txt`)과 `events.jsonl` 이행 기록을 먼저 남긴 뒤 쓰고, 관련 로컬 증류 저널과
    제목 범위 재검토 기록을 새 바이트로 이어 적는다."""
    with core.mutation_lock(vault):
        items = two_col_plan(vault)
        todo = [it for it in items if it["new"] is not None]
        held_items = [it for it in items if it["new"] is None]
        _confirmed([(it["path"], it["before"]) for it in todo], expect)
        day = core.now_kst()[:10]
        manifest = _fresh_txt_manifest(vault, f"observation-2col-{day}")
        holds = [f"- `{it['path']}` — {it['reason']}" for it in held_items]
        head = _two_col_manifest_head(day, todo, holds)
        core.atomic_write(manifest, "\n".join(head).encode("utf-8"))
        regions = sorted({r for it in todo for r in approvals.containing_regions(vault, it["path"])})
        job_ids = _job_node_ids(vault)
        rewritten: dict[str, tuple[bytes, bytes]] = {}
        total_lines = 0
        for it in todo:
            path = vault.root / it["path"]
            raw_before = path.read_bytes()
            if sha256_bytes(raw_before) != it["before"]:
                raise RuntimeError(f"계획 뒤에 바뀐 노드 — 멈췄다: {it['path']}")
            sc = Counter(c["stance"] for c in it["changes"])
            after_hash = sha256_bytes(it["new"])
            core.ledger_append(events_path(vault), {
                "kind": "transform", "source": it["path"], "dest": it["path"],
                "before": it["before"], "after": after_hash, "rule": TWO_COL_RULE,
                "note": f"줄 {len(it['changes'])} (지지 {sc['지지']}, 조건 {sc['조건']}, 반례 {sc['반례']})"})
            core.atomic_write(path, it["new"])
            if it["id"] in job_ids:
                distillation_store.carry_units(
                    vault, it["id"], it["before"], after_hash,
                    [(c["old_line"], [c["new_line"]]) for c in it["changes"]], obs_only=True)
            if it["carried_headings"]:
                rewritten[it["id"]] = (raw_before, it["new"])
            total_lines += len(it["changes"])
        carried = rechecks.carry_mechanical_edits(vault, graph.Index(vault), rewritten) if rewritten else 0
        close = _two_col_manifest_close(todo, holds, regions, carried)
        core.atomic_write(manifest, ("\n".join(head) + "\n" + "\n".join(close)).encode("utf-8"))
    posthoc_count = sum(len(it["posthoc"]) for it in todo)
    return {"ok": True, "nodes": len(todo), "lines": total_lines, "holds": len(held_items),
            "held": [{"path": h["path"], "reason": h["reason"]} for h in held_items],
            "posthoc_counterexamples": posthoc_count, "protected_regions": regions,
            "manifest": posix_rel(manifest, vault.root),
            "after": {it["path"]: sha256_bytes(it["new"]) for it in todo}}
