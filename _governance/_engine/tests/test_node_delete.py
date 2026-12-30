"""잊으라고 한 노드의 삭제(MCP 도구 `delete_node`) 격리 시험 수트.

- 읽은 판의 해시가 맞을 때만 휴지통으로 옮기고, 허브의 목록 줄(설명이 딸린 줄 포함)을 함께 뺀다
- 휴지통은 git·검색·검증이 보지 않고, 이름이 같은 앞선 것을 덮지 않는다. 링크를 따라 다른 자리로 가지 않는다
- 다른 노드·scope 기억·허브의 문장이 가리키면 아무것도 지우지 않고 그 자리를 알린다
- 노드를 쓰던 증류 작업은 지우기를 막지 않고 함께 끝난다 — 허브에 미완료로 남거나 잊은 노드를 되살리지 않는다.
  지우는 도중에 프로세스가 죽어도 그렇다
- 허브를 출처로 쓴 증류의 영수증은 목록 줄이 빠지면 다른 수정처럼 풀린다
- 보호영역의 삭제는 승인 대기로 남고, 반려하면 노드와 허브의 목록 줄이 돌아온다
- 허브·통치 문서·없는 노드 거부, 지운 노드를 조직 검토가 잃은 노드로 보지 않음, 검증기 통과
"""
from __future__ import annotations

import private_tmp  # noqa: F401 — 다른 것보다 먼저: 임시 자리를 옮긴다
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parent.parent
_TMP = tempfile.TemporaryDirectory(prefix="osk-delete-test-")
ROOT = Path(_TMP.name) / "vault"
os.environ["OSK_VAULT_ROOT"] = str(ROOT)
os.environ["OSK_UPDATE_CHECK"] = "0"
sys.path.insert(0, str(ENGINE))

import fixed_engine  # noqa: E402,F401
from osk import (approval_acts, approvals, core, distillation, distillation_store, graph, node_moves, nodefile,  # noqa: E402
                 organization, region_tree, scope_memory, write)
from osk.vault import Vault  # noqa: E402
import mcp_server  # noqa: E402

VAULT = Vault.open(ROOT)
W1 = ROOT / "00_Scope/W1"
URL = "watch.example.dev/aurora"


def _node(nid: str, summary: str, body: str) -> str:
    return (f'---\nid: "{nid}"\ncreated: "2026-08-01 09:00 (KST)"\nupdated: "2026-08-01 09:00 (KST)"\n'
            f'author: "agent"\ndrafter: "fable-5"\nsummary: "{summary}"\n---\n\n{body}\n')


def _setup(hub_body: str, **nodes: str) -> None:
    for old in W1.glob("*.md") if W1.is_dir() else ():
        old.unlink()
    for journal, _job in list(distillation_store.iter_jobs(VAULT)):      # 시험마다 같은 id를 다시 쓴다
        journal.unlink()
    organization._state_path(VAULT).unlink(missing_ok=True)
    for rel in ("00_Scope/W1", "_governance", "_cited/.records", "00_Scope/Workbench/_ledger/case",
                "00_Scope/Workbench/_scope_memory"):
        (ROOT / rel).mkdir(parents=True, exist_ok=True)
    (ROOT / "_governance/Rule.md").write_text(_node("260801-gov1-0004", "통치 문서", "규칙"), encoding="utf-8")
    (W1 / "W1.md").write_text(_node("260801-hub1-0001", "W1 허브", "# W1\n\n" + hub_body), encoding="utf-8")
    for i, (title, body) in enumerate(nodes.items()):
        (W1 / f"{title}.md").write_text(_node(f"260801-node-100{i}", f"{title} 요약", body), encoding="utf-8")
    (scope_memory.sm_dir(VAULT) / "W1.md").write_text("", encoding="utf-8")


def _hash(title: str) -> str:
    return core.sha256_file(W1 / f"{title}.md")


def _refusal(name: str, expect_hash: str) -> write.WriteError:
    before = {p: p.read_bytes() for p in ROOT.rglob("*.md")}
    try:
        node_moves.delete_node(VAULT, name, expect_hash)
    except write.WriteError as e:
        assert before == {p: p.read_bytes() for p in ROOT.rglob("*.md")}, "a refusal must not write anything"
        return e
    raise AssertionError(f"{name} was deleted")


def test_moves_the_node_to_the_trash_with_its_listing_gone() -> None:
    kept = {}
    for line in ("- [[Monitoring]]", f"- [[Monitoring]] — 대시보드 {URL}"):
        _setup(f"{line}\n- [[Other]]", Monitoring=f"대시보드는 {URL}이다.", Other="다른 사실")
        data = (W1 / "Monitoring.md").read_bytes()
        r = mcp_server.delete_node("Monitoring", _hash("Monitoring"))
        assert r["ok"] and not (W1 / "Monitoring.md").exists(), r
        kept[r["trash"]] = data
        hub = (W1 / "W1.md").read_text(encoding="utf-8")
        assert "Monitoring" not in hub and URL not in hub and "- [[Other]]" in hub, hub
        assert r["unlisted_from"] == "W1" and "_cited" not in r["kept"], r
        assert "Monitoring" not in str(mcp_server.search("Monitoring 대시보드"))
    # 이름이 같은 노드를 다시 지워도 앞의 것을 덮지 않는다
    assert set(kept) == {".trash/osk/Monitoring.md", ".trash/osk/Monitoring (2).md"}, kept
    assert all((ROOT / rel).read_bytes() == data for rel, data in kept.items())
    trash = ROOT / ".trash"
    subprocess.run(["git", "init", "-q", str(trash)], check=True)
    seen = subprocess.run(["git", "-C", str(trash), "status", "--porcelain", "-uall"], check=True, capture_output=True, text=True).stdout
    assert not seen, f"git sees the trash: {seen}"


def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(exist_ok=True)
    if os.name == "nt":         # 정션은 관리자 권한 없이 만들어진다
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_refuses_a_trash_that_leads_to_another_place() -> None:
    outside, cluster = Path(_TMP.name) / "outside", ROOT / "00_Scope/W2"
    for place in (outside, cluster):
        place.mkdir(parents=True)
        (place / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    for where, target in ((".trash", outside), (".trash/osk", outside), (".trash/osk", cluster)):
        _setup("- [[Monitoring]]", Monitoring="본문")
        shutil.rmtree(ROOT / ".trash", ignore_errors=True)
        link = ROOT / where
        _link(link, target)
        try:
            assert ".trash/osk" in str(_refusal("Monitoring", _hash("Monitoring"))), (where, target)
            kept = {p.name: p.read_text(encoding="utf-8") for p in target.iterdir()}
            assert kept == {".gitignore": "node_modules/\n"}, (where, target, kept)
        finally:
            link.rmdir() if os.name == "nt" else link.unlink()
    (ROOT / ".trash/osk").mkdir(parents=True, exist_ok=True)
    try:
        (ROOT / ".trash/osk/.gitignore").symlink_to(outside / ".gitignore")
    except OSError:             # Windows에서 파일 링크는 권한이 있어야 만든다
        pass
    else:
        assert ".trash/osk" in str(_refusal("Monitoring", _hash("Monitoring")))
        assert (outside / ".gitignore").read_text(encoding="utf-8") == "node_modules/\n"
    for place in (ROOT / ".trash", cluster):
        shutil.rmtree(place)


def test_refuses_a_version_the_caller_did_not_read() -> None:
    _setup("- [[Monitoring]]", Monitoring="옛 본문")
    old = _hash("Monitoring")
    (W1 / "Monitoring.md").write_text(_node("260801-node-1000", "요약", "그 사이 바뀐 본문"), encoding="utf-8")
    assert "not the version you read" in str(_refusal("Monitoring", old))


def test_names_every_place_that_still_refers_to_the_node() -> None:
    _setup("- [[Monitoring]]\n- [[Other]]", Monitoring="본문", Other="[[Monitoring]]을 본다")
    (scope_memory.sm_dir(VAULT) / "W1.md").write_text("- 대시보드: [[Monitoring]]\n", encoding="utf-8")
    left = " ".join(mcp_server.delete_node("Monitoring", _hash("Monitoring"))["violations"])
    assert "Nothing was deleted" in left and "node `Other`" in left and "scope memory `W1`" in left, left
    assert (W1 / "Monitoring.md").exists()

    # 문장 속 링크와 다른 노드도 거는 목록 줄은 부른 쪽이 고친다 — 목록 줄만 따로 빼 두지도 않는다
    for text in ("대시보드는 [[Monitoring]]에 있다.", "- [[Monitoring]]은 [[Other]]와 함께 본다"):
        _setup(f"{text}\n\n- [[Monitoring]]\n- [[Other]]", Monitoring="본문", Other="다른 사실")
        left = " ".join(_refusal("Monitoring", _hash("Monitoring")).violations)
        assert "hub `W1`" in left and text in left, left

    # 목록 줄을 빼도 남는 참조 — id로 건 링크와 메타데이터
    _setup("- [[Monitoring]]\n\n[[260801-node-1000]]을 본다", Monitoring="본문")
    assert "hub `W1`" in " ".join(_refusal("Monitoring", _hash("Monitoring")).violations)
    _setup("- [[Monitoring]]", Monitoring="본문")
    hub = W1 / "W1.md"
    hub.write_text(hub.read_text(encoding="utf-8").replace("summary:", 'derived-from: ["Monitoring"]\nsummary:'), encoding="utf-8")
    assert "hub `W1`" in " ".join(_refusal("Monitoring", _hash("Monitoring")).violations)


def test_refuses_hubs_governance_and_unknown_nodes() -> None:
    _setup("- [[Monitoring]]", Monitoring="본문")
    assert "hub" in str(_refusal("W1", _hash("W1")))
    _refusal("Rule", core.sha256_file(ROOT / "_governance/Rule.md"))
    assert "not found" in str(_refusal("없는 노드", "sha256:0"))


def _distill(key: str, **request) -> dict:
    return distillation.create_node(VAULT, {"key": key, "sources": ["Source"], "hub": "W1"}, body="증류한 본문",
                                    summary="요약", drafter="fable-5", space="00_Scope/W1", **request)


def _pending(nid: str) -> list[dict]:
    return distillation.pending_for_nodes(VAULT, {nid}, graph.Index(VAULT))


def test_finished_distillation_neither_blocks_nor_outlives_the_node() -> None:
    for unlist_first in (True, False):
        _setup("- [[Source]]", Source="출처 본문")
        key, title = f"k-forget-{unlist_first}", f"Distilled {unlist_first}"
        made = _distill(key, title=title)
        assert made["distillation"]["status"] == "complete", made
        if unlist_first:                    # 목록 줄을 먼저 뺀 노드는 '허브 배선 대기'로 읽힌다
            write.update_node(VAULT, "W1", old_text=f"- [[{title}]]", new_text="")
            assert _pending(made["id"])
        assert node_moves.delete_node(VAULT, title, _hash(title))["ok"]
        assert not _pending("260801-hub1-0001"), "a forgotten node must not leave its hub waiting"

        assert not distillation.resume(VAULT, key)["ok"]
        try:
            _distill(key, title=title)
        except write.WriteError as e:
            assert "asked to forget" in str(e), e
        else:
            raise AssertionError("the same request wrote the forgotten node again")
        assert not (W1 / f"{title}.md").exists()


class _Killed(BaseException):
    """프로세스의 강제 종료 — `except Exception`의 되돌리기가 돌지 않는다."""


def test_a_deletion_killed_around_the_move_does_not_bring_the_node_back() -> None:
    replace = os.replace
    for moved in (False, True):
        _setup("- [[Source]]", Source="출처 본문", Unlisted="허브에 없어 검토 대상이 되는 노드")
        key, title = f"k-killed-{moved}", f"Killed {moved}"
        made = _distill(key, title=title)
        assert made["id"] in {n["id"] for n in organization.plan(VAULT, "W1")["nodes"]}

        def kill(src, dst):
            if Path(dst).parent != VAULT.root / node_moves.TRASH:
                return replace(src, dst)
            if moved:
                replace(src, dst)
            raise _Killed

        try:
            with mock.patch("os.replace", side_effect=kill):
                node_moves.delete_node(VAULT, title, _hash(title))
        except _Killed:
            pass
        else:
            raise AssertionError("the deletion never reached the move")
        assert (W1 / f"{title}.md").exists() != moved
        if not moved:               # 옮기기 전이면 지우지 않은 것이다 — 작업이 이어지고 다시 지울 수 있다
            assert _distill(key, title=title)["distillation"]["status"] == "complete"
            assert node_moves.delete_node(VAULT, title, _hash(title))["ok"]
        try:
            _distill(key, title=title)
        except write.WriteError as e:
            assert "asked to forget" in str(e), e
        else:
            raise AssertionError("the same request wrote the forgotten node again")
        again = organization.plan(VAULT, "W1")
        assert "missing_ids" not in again, again


def test_work_that_cites_the_hub_sees_its_listing_go() -> None:
    _setup(f"- [[Monitoring]] — 대시보드 {URL}", Monitoring="본문")
    domain = ROOT / "00_Domain/D1"
    domain.mkdir(parents=True)
    (domain / "D1.md").write_text(_node("260801-hub2-0002", "D1 허브", "# D1"), encoding="utf-8")
    spec = {"key": "k-cites-hub", "sources": [{"ref": "260801-hub1-0001", "hash": _hash("W1")}], "hub": "D1"}
    made = distillation.create_node(VAULT, spec, title="Cites the hub", body=f"대시보드는 {URL}이다.", summary="요약",
                                    drafter="fable-5", space="00_Domain/D1")
    assert made["distillation"]["status"] == "complete", made
    with mock.patch.object(node_moves, "TRASH", "_governance/Rule.md/osk"):
        assert not mcp_server.delete_node("Monitoring", _hash("Monitoring"))["ok"]
    assert distillation.status(VAULT, "k-cites-hub")["status"] == "complete"        # 실패한 삭제는 허브를 되돌린다
    assert node_moves.delete_node(VAULT, "Monitoring", _hash("Monitoring"))["ok"]
    left = distillation.status(VAULT, "k-cites-hub")
    assert left["status"] == "pending" and "source changed" in left["reason"], left


def test_unfinished_distillation_that_cites_the_node_comes_first() -> None:
    _setup("", Source="출처 본문", Citing="초기 문장")
    write_file = nodefile.write_file

    def fail_hub(p, data):
        if Path(p).name == "W1.md":
            raise OSError("injected hub fail")
        return write_file(p, data)

    with mock.patch("osk.nodefile.write_file", side_effect=fail_hub):
        r = distillation.update_node(VAULT, {"key": "k-citing", "sources": ["Source"], "hub": "W1"}, name="Citing",
                                     old_text="초기 문장", new_text="초기 문장\n\n증류 문단")
    assert r["distillation"]["status"] == "pending", r
    assert "k-citing" in " ".join(_refusal("Source", _hash("Source")).violations)


def test_a_deletion_that_fails_leaves_everything_as_it_was() -> None:
    for i, broken in enumerate((mock.patch.object(node_moves, "TRASH", "_governance/Rule.md/osk"),
                                mock.patch.object(node_moves.organization, "forget_node", side_effect=OSError("disk")))):
        _setup("- [[Source]]", Source="출처 본문", Unlisted="허브에 없어 검토 대상이 되는 노드")
        key, title = f"k-failed-{i}", f"Kept {i}"
        made = _distill(key, title=title)
        assert made["id"] in {n["id"] for n in organization.plan(VAULT, "W1")["nodes"]}
        reviews = organization.load_state(VAULT)
        before = {p.name: p.read_bytes() for p in W1.glob("*.md")}
        with broken:
            r = mcp_server.delete_node(title, _hash(title))
        assert not r["ok"] and "still refer" not in str(r), r
        assert {p.name: p.read_bytes() for p in W1.glob("*.md")} == before
        assert organization.load_state(VAULT) == reviews, "a kept node must stay in the review plan"
        assert _distill(key, title=title)["distillation"]["status"] == "complete"


def test_a_protected_region_holds_the_deletion_until_the_user_decides() -> None:
    _setup("- [[Source]]", Source="출처 본문")
    _distill("k-reverted", title="Monitoring")
    region = "00_Scope/W1"
    before = {p.name: p.read_bytes() for p in W1.glob("*.md")}
    approval_acts.protect(VAULT, region, "보호")
    try:
        assert mcp_server.delete_node("Monitoring", _hash("Monitoring"))["ok"]
        assert approvals.state(VAULT, region) == "pending"
        approval_acts.revert(VAULT, region, approvals.approved_hash(VAULT, region),
                             region_tree.working_tree_hash(VAULT, region), "반려")
        assert {p.name: p.read_bytes() for p in W1.glob("*.md")} == before
        assert approvals.state(VAULT, region) == "clean"
        assert _distill("k-reverted", title="Monitoring")["distillation"]["status"] == "complete"
    finally:
        approval_acts.unprotect(VAULT, region, "정리")


def test_organization_review_does_not_look_for_a_deleted_node() -> None:
    _setup("- [[Monitoring]]", Monitoring="본문", Unlisted="허브에 없어 검토 대상이 되는 노드")
    job = organization.plan(VAULT, "W1")
    assert "260801-node-1000" in {n["id"] for n in job["nodes"]}, job
    node_moves.delete_node(VAULT, "260801-node-1000", _hash("Monitoring"))
    again = organization.plan(VAULT, "W1")
    assert "missing_ids" not in again, again


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:
                failed += 1
                import traceback
                traceback.print_exc()
                print("FAIL", name, e)
    raise SystemExit(bool(failed))
