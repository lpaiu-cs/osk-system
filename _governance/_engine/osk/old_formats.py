"""osk.old_formats — 옛 형식이 남았는지 알아본다(Mechanism §5 4항·§6-1 4항).

엔진은 지금 형식만 읽는다 — 루트 `_cited/.records/`의 `.txt` 기록, 노드 끝 관측 절의 제목 `# 관측`, 노드만
받는 `derived-from`. 그 전 판들이 쓴 세 형식은 `osk doctor --migrate`만 읽고 옮긴다.

- `records` — 옛 자리(scope 구획 아래의 `_cited/`·`_raw/`, `00_Person/_cited/`)의 기록과 `.md` 저장본(v5.2)
- `headings` — 노드 끝 관측 절을 여는 옛 제목 `## 근거`(v5.6)
- `derived` — `derived-from`에 남은 비노드 대상(v5.4)

여기서는 남았는지만 본다. 기록은 경로만 보고 열지 않으며, 노드는 제목 행과 frontmatter만 본다. 이행의
계획(`raw.consolidate`·`evidence_migration`)에 기대지 않으므로 계획이 실패해도 알린다. 검증기·`osk doctor`·
갱신 점검이 이것으로 알린다.
"""
from __future__ import annotations

import re

from . import evidence, graph, placement, raw, rechecks
from .core import posix_rel
from .vault import Vault

KINDS = ("records", "headings", "derived")
LABEL = {"records": "옛 자리나 `.md` 저장본의 인용 기록 (v5.2)",
         "headings": "관측 절을 여는 옛 제목 `## 근거` (v5.6)",
         "derived": "`derived-from`에 남은 비노드 대상 (v5.4)"}
FIX = "`osk doctor --migrate`로 옮긴다 — 엔진은 옛 형식을 읽지 않는다"
_OLD_HEAD = re.compile(r"^ {0,3}##[ \t]+" + rechecks.EVIDENCE + r"[ \t#]*\r?$", re.M)


def derived(value, idx: "graph.Index | None" = None) -> list[str]:
    """`derived-from`에 남은 비노드 대상 — 인용 기록·URL·외부 루트의 파일, 그리고 색인이 비노드로 해석하는
    경로. 엔진은 이것을 근거로 읽지 않는다 — 이행이 관측 절의 `지지` 줄로 옮긴다(Mechanism §8 2항)."""
    refs = value if isinstance(value, list) else [] if value in (None, "") else [value]
    out = []
    for ref in refs:
        s = str(ref).strip()
        if s.startswith("[[") and s.endswith("]]"):
            s = s[2:-2]
        s = s.split("|", 1)[0].strip()
        name = s.split("#", 1)[0].strip()
        if placement.is_record_ref(s) or evidence.kind(s) in ("url", "external"):
            out.append(str(ref))
        # 노드 제목은 열어 보지 않는다 — 경로이거나 비노드 이름일 때만 해석한다
        elif idx is not None and ("/" in name or name in idx.nonnode) and idx.resolve(name)[0] == "nonnode":
            out.append(str(ref))
    return out


def old_heading(body: str) -> bool:
    """노드 끝 관측 절이 옛 제목 `## 근거`로 열리는가 — 제목 이행(`evidence_migration.heading_plan`)이 바꿀
    그 제목이다. 지금 엔진에게 그 절은 관측 절이 아니다."""
    if not _OLD_HEAD.search(body):
        return False
    span = rechecks.evidence_span(body, rechecks.MIGRATION_HEADS)
    return span is not None and span != rechecks.evidence_span(body)


def scan(vault: Vault, idx: "graph.Index | None" = None) -> dict[str, list[str]]:
    """남은 옛 형식 — 종류(`KINDS`)마다 루트 상대 경로의 목록. 통치 구획의 노드는 관측 절 검사의 대상이
    아니므로 보지 않는다. 읽히지 않는 노드는 노드 계약의 검사가 알린다."""
    idx = idx or graph.Index(vault)
    found = {"records": [posix_rel(p, vault.root) for p in raw.legacy_record_files(vault)],
             "headings": [], "derived": []}
    for _name, (path, kind) in sorted(idx.nodes.items()):
        if kind[0] == "governance":
            continue
        try:
            n = idx.node(path)
        except (OSError, ValueError):
            continue
        rel = posix_rel(path, vault.root)
        if old_heading(n.body):
            found["headings"].append(rel)
        if derived(n.meta.get("derived-from"), idx):
            found["derived"].append(rel)
    return found


def counts(found: dict) -> dict[str, int]:
    return {kind: len(found[kind]) for kind in KINDS}


def problems(found: dict) -> list[str]:
    """검증기가 싣는 위반 — 자리마다 하나이고, 고치는 길을 함께 적는다."""
    return [f"{path}: {LABEL[kind]} — {FIX}" for kind in KINDS for path in found[kind]]
