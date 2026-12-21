"""Offline, paired search replay for #554. No live DB, tool traces or model calls."""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "_governance/_engine"
BASES = {"v6.4.4": "ac9726f27e675a7def41afa458dcf2384a2615f6",
         "pr552": "dca5944f62bba65c9cebb077183e4e77609e76ad"}


def fixture(root):
    ids = {}

    def note(folder, title, summary, body, source=None):
        nid = f"261120-{len(ids):04d}-test"
        ids[title] = nid
        dest = root / folder / (title + ".md")
        dest.parent.mkdir(parents=True, exist_ok=True)
        when = "2026-11-20 09:00 (KST)"
        edge = f"derived-from:\n  - {ids[source]}\n" if source else ""
        dest.write_text(f"---\nid: {nid}\ncreated: {when}\nupdated: {when}\nauthor: agent\n"
                        f"drafter: gpt-5\nsummary: {summary}\n{edge}---\n\n# {title}\n\n{body}\n", "utf8")

    work, domain = "00_Scope/Harbor", "00_Domain/Delivery"
    journal, profile = "00_Person/일지", "00_Person/사용자상"
    note(journal, "남항 여행 일지", "방파제 산책", "등대 옆에서 노란 우산을 주웠다.")
    note(journal, "모임 후기", "저녁에 들은 이야기", "쇄빙선 도입을 접은 이유는 정비비였다.")
    note("00_Person/저작", "유리섬 초고", "유리섬에서 깨어난 인물", "소설 속 인물은 유리 나침반을 쓴다.")
    note("00_Person/메모", "집수리", "장보기", "싱크대 패킹 규격은 38mm.")
    note("00_Person/독서록", "11월 5일", "달빛 아래에서", "중간에 등장인물이 바뀐다.")
    note("00_Person/독서록", "11월 9일", "긴 항해", "마지막 반전이 인상적이었다.")
    note("00_Person/선호", "예전 편집 설정", "각주 형식", "미주 대신 쪽마다 각주.")
    note(work, "쇄빙선 검토", "도입 결론은 회의 후에 남겼다", "쇄빙선 도입 검토를 시작했다.")
    note(work, "현장 배포", "부두 배포 순서", "장비 A를 먼저 교체한다.")
    note(domain, "배포 원칙", "배포 직전 복원 점검", "현재 버전을 보관한다.")
    note(work, "예약 처리", "중복 요청 처리", "같은 요청이 들어오면 예약 대기열의 기존 표를 돌려준다.")
    note(work, "검수 일정", "시안 검수 일정과 마감", "금요일에 확정한다.")
    note(profile, "사용자상-law", "검토 방법", "활성 선언 · 사용자상 검토")
    note(profile + "/관찰", "시안 수정 관찰", "시안 검수 회의 때의 식사", "회의 후 점심에 냉면을 먹었다.")
    note(profile, "시안 검수 방식", "시안 검수 때는 실물 예시를 함께 보고 싶어할 수 있다",
         "시안끼리 직접 비교하면 차이를 판단하기 쉽다. 냉면 얘기는 근거가 아니다.", "시안 수정 관찰")
    note(profile, "유리섬 해석", "유리섬 배경에 얽힌 추측", "작가도 섬을 좋아할 수 있다.", "시안 수정 관찰")
    note(profile, "공항 철도 관찰", "예약 대기열을 자주 확인했다", "지난 휴가의 예약 대기열 이야기.")
    for j in range(100):
        note(journal, f"외출 기록 {j:03d}", "예약 대기열", "식당 예약 대기열 일지")
    # Closed corpus. Everything not listed as useful is a distractor.
    def case(key, query, *required, useful=()):
        return dict(key=key, query=query, required=[ids[t] for t in required],
                    useful=[ids[t] for t in (*required, *useful)])

    return [
        case("journal", "지난번 남항 여행 일지를 찾아줘", "남항 여행 일지"),
        case("body", "노란 우산", "남항 여행 일지"),
        case("memo", "싱크대 패킹 규격", "집수리"),
        case("folder", "지난번에 쓴 독서록 두 편", "11월 5일", "11월 9일"),
        case("fiction", "유리섬 초고", "유리섬 초고"),
        case("legacy", "각주 형식", "예전 편집 설정"),
        case("implicit", "왜 쇄빙선 도입을 접었지", "모임 후기", useful=["쇄빙선 검토"]),
        case("federated", "배포 순서 복원", "현장 배포", "배포 원칙"),
        case("expectation", "시안 검수 방식과 일정", "검수 일정", "시안 검수 방식"),
        case("schedule", "검수 일정 마감", "검수 일정"),
        case("observation", "냉면 원가 계산"),
        case("collision", "예약 대기열 중복 요청", "예약 처리"),
        case("flood", "예약 대기열", "예약 처리"),
        case("exact", "외출 기록 047", "외출 기록 047"),
        case("empty", "아르곤탱크"),
    ]


def replay(engine, root, cases):
    sys.path.insert(0, str(engine))
    from osk import search
    from osk.vault import Vault
    # Each arm receives a fresh copy with the same notes, bindings and clock.
    vault = Vault.open(root)
    searcher = search.Searcher(vault)
    assert searcher._lexical is not None
    rows = []
    for case in cases:
        search.time = SimpleNamespace(time=lambda: case.get("now", 1796083200))
        hits = searcher.view_search(case["query"], case.get("k", 8), case.get("local"))
        assert searcher._lexical is not None, case["key"]
        required = set(case["required"])
        useful = required.union(case.get("useful", []))
        ids = [h["id"] for h in hits]
        # Open the returned files. A title or an unrelated summary isn't a successful lookup.
        opened, lengths = {}, []
        for i, h in enumerate(hits, 1):
            n = searcher.idx.node(root / h["path"])
            assert n.id == h["id"] and n.path.stem == h["title"]
            lengths.append(len(n.body))
            if n.id in required and n.body.strip():
                opened[n.id] = i
        other = [h for h in hits if h["id"] not in useful]
        stop = max(opened.values(), default=0) if required == opened.keys() else None
        rows.append(dict(key=case["key"], ids=ids, opened=opened, required=len(required),
                         extra=len(other), person_extra=sum(h["path"].startswith(vault.person + "/") for h in other),
                         chars=len(json.dumps(hits, ensure_ascii=False)),
                         reads_to_all=stop, body_chars_to_all=sum(lengths[:stop]) if stop is not None else None))
    return rows


def run(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def arm(engine, home, batch):
    output = run(sys.executable, "-I", "-B", Path(__file__).resolve(), "_arm",
                 engine, home / "vault", batch, cwd=home)
    return json.loads(output)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot", type=Path, help="frozen vault copy, paired with --cases")
    p.add_argument("--cases", type=Path, help="local JSON array of queries and relevance labels")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if bool(args.snapshot) != bool(args.cases):
        p.error("Supply both --snapshot and --cases, or neither.")
    results = {}
    with tempfile.TemporaryDirectory(prefix="osk-shadow-") as d:
        tmp = Path(d)
        frozen = tmp / "frozen"
        if args.snapshot:
            cases = json.loads(args.cases.read_text("utf8"))
            for space in ("00_Person", "00_Scope", "00_Domain"):
                for src in (args.snapshot / space).rglob("*"):
                    rel = src.relative_to(args.snapshot)
                    note = src.suffix == ".md" and not {"_cited", "_raw", "_ledger"}.intersection(rel.parts)
                    if note or rel.as_posix() == "00_Scope/Workbench/_ledger/provenance.jsonl":
                        (frozen / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src, frozen / rel)
        else:
            cases = fixture(frozen)
        # Exercise the incremental upgrade path, including sealed v6 full-text postings.
        for file in frozen.rglob("*.md"):
            os.utime(file, (1796083200, 1796083200))
        assert len({c["key"] for c in cases}) == len(cases)
        batch = tmp / "cases.json"
        batch.write_text(json.dumps(cases), "utf8")
        for name, ref in {**BASES, "candidate": None}.items():
            home = tmp / name
            if ref:
                archive = run("git", "archive", "--format=zip", ref, ENGINE)
                with zipfile.ZipFile(io.BytesIO(archive)) as z:
                    z.extractall(home)
            vault = home / "vault"
            shutil.copytree(frozen, vault)
            engine = (home if ref else ROOT) / ENGINE
            rows = results[name] = arm(engine, home, batch)
            print(name, "required", sum(r["required"] for r in rows),
                  "found@1/3/8", [sum(rank <= k for r in rows for rank in r["opened"].values()) for k in (1, 3, 8)],
                  "outside labels", sum(r["extra"] for r in rows),
                  "personal outside labels", sum(r["person_extra"] for r in rows),
                  "chars", sum(r["chars"] for r in rows))
        for name in BASES:
            upgraded = arm(ROOT / ENGINE, tmp / name, batch)
            assert upgraded == results["candidate"], f"fresh vs upgraded from {name}"
            print("Upgrade matches fresh", name)
    args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False), "utf8")


if __name__ == "__main__":
    if sys.argv[1:2] == ["_arm"]:
        eng, vault, batch = map(Path, sys.argv[2:])
        print(json.dumps(replay(eng, vault, json.loads(batch.read_text("utf8")))))
    else:
        main()
