"""osk.update — 정본 릴리스를 인스턴스로 갱신 (하류 쪽).

구현 근거: Mechanism §1-2(정본과 갱신), 시행령 §10 6항(인스턴스는 갱신으로
정본 릴리스를 받아들이고, 비준증빙에 없는 것은 받지 않는다).

기본 동작은 **보고**다. 사용자가 변경을 검토하고 지정한 정식 판본만 한 번에 수용한다.
예외는 변경집합을 먼저 제시하고 명시 재승인 뒤 같은 변경집합의 재시도 한 번만 허용한다.

축의 분리 — 데이터 동기화 데몬은 인스턴스 자신의 원격만 다루고(vault_sync),
갱신은 정본 저장소에서 프레임워크를 받는다. 두 축은 섞이지 않는다.

적용 범위는 릴리스 안의 발행 매니페스트가 정한다(별도 갱신 매니페스트 없음):
- MAP 대상 → 적용   - KEEP(정본 저장소 전용) → 건너뜀
- SKEL → 없는 자리에만 골격
그리고 무엇이 와도 **인스턴스 소유 바닥**(Mechanism §1-2 5항)에는 쓰지
않는다 — `00_Scope`·`00_Domain`·`00_Person`과 이름이 다른 같은 Space의 루트 아래(골격 제외)·`_ledger/`·`_raw/`·`_sources/`·
`.osk/`. 바닥은 매니페스트가 아니라 `update_plan`의 상수다.
명령줄에서 승인된 적용을 확정하고 잠금을 푼 뒤에는 별도로 이 기기의 백그라운드 검토 차단을
점검한다. 새 엔진이 같은 증거를 재감사해 통과한 차단만 운영 절차로 해제한다. 릴리스가
지정하는 파일 작업에 넣지 않으며 해제 실패가 이미 확정한 적용을 되돌리지 않는다.

적용 규율 (Mechanism §1-2 6항):
- 직전 적용 상태(저널의 인과 극대)와 같은 파일 → 덮는다.
- 로컬 수정이 있는 파일 → 덮지 않는다. 문서는 `<이름>.upstream-<버전>`
  사본을 옆에 두어 표면화하고, **엔진 파일의 로컬 수정은 갱신 전체를
  중단한다** — 엔진을 고치는 자리는 정본이다.
- 기존 인스턴스의 최초 편입은 `--adopt`로 현재 릴리스를 기준선 삼는다.

이 모듈에는 계획과 적용이 남는다: 실행(`run`), 사용자의 확인(`confirm`·`withdraw`), 통치 구획의 검토,
진입점(`main`). 받은 것의 기록은 `update_state`, 릴리스를 받고 대조하는 일은 `update_source`, 무엇을 쓸 수
있는지와 계획은 `update_plan`, 크래시-안전 트랜잭션은 `update_txn`, 데몬을 세워 두는 일은 `daemon_control`이 맡는다.
명령줄로 부른 적용은 앞뒤에 vault를 점검해 견준 것을 보고에 싣는다(`health`) — 재고 견주는 일은 `update_health`다.
"""
from __future__ import annotations
import argparse, json, os, sys, tempfile, time
from pathlib import Path

if __name__ == "__main__":
    from . import env_boot
    env_boot.dispatch()

from .core import canon_rel, ledger_append, ledger_damage, ledger_read, sha256_file, sha256_bytes, posix_rel, local_lock_path
from .core import fsync_dir as _fsync_dir, mkdirs_durable as _mkdirs_durable, timed
from . import (approvals, daemon_control, display, epoch, update_check, update_env, update_health, update_plan, update_route, update_source,
               update_state, update_txn, approval_acts, region_tree, worker_preflight)
from .errors import LedgerDamage
from .harness.base import engine_dir
from .vault import Vault


def _reload_report(rep: dict, engine: Path, previous_rev: str, previous_protocol: int | None) -> None:
    """Only compare the two endpoints under the mutation lock. The live proxy checks tool schemas."""
    rep["engine_rev"] = epoch.measure_at(engine)
    changed = previous_rev != rep["engine_rev"] or any(s.get("environment_updated") for s in rep.get("steps", [rep]))
    if not changed and previous_rev == epoch.UNKNOWN:
        # No measurable engine in a documentation-only vault, or an unreadable installation.
        changed = any(path.startswith(update_plan.ENGINE_PREFIX) and "/tests/" not in path
                      and path.endswith((".py", "/requirements.txt", "/constraints.txt"))
                      for key in ("add", "update", "remove") for path in rep[key])
    if not changed:
        rep.update(restart_required=False, worker_reload="not_needed", note="No MCP worker reload is needed.")
        return
    protocol = epoch.proxy_protocol(engine)
    if previous_protocol == 0:
        reason, why = "proxy_not_installed", "The previous MCP server did not support worker reloads."
    elif protocol == 0:
        reason, why = "proxy_removed", "This release removes the MCP proxy."
    elif previous_protocol is None or protocol is None:
        reason, why = "proxy_protocol_unknown", "MCP proxy compatibility could not be verified."
    elif previous_protocol != protocol:
        reason, why = "proxy_protocol_changed", "The MCP proxy protocol has changed."
    else:
        rep.update(restart_required=False, worker_reload="pending",
                   note="The MCP proxy will check and reload the worker on the next request.")
        return
    rep.update(restart_required=True, worker_reload="restart_required", restart_reason=reason,
               note=f"{why} Restart the MCP server in each connected app.")


def _public_report(vault: Vault, rep: dict) -> dict:
    """Keep legacy restart hints in internal hop comparisons only. Add local workflow warnings."""
    if not rep.get("applied"):
        rep.pop("restart_required", None)
    for step in rep.get("steps", []):
        step.pop("restart_required", None)
        step.pop("note", None)
    leftover = update_state.canonical_workflows(vault, require_history=False)
    if not leftover:
        return rep
    fix = update_state.canonical_workflow_fix(leftover)
    files = ", ".join(leftover)
    rep["canonical_workflows"] = {
        "files": leftover,
        "warning": f"Upstream GitHub Actions workflows ({files}) remain in the private vault. Upstream CI "
                   "may run on every push to main",
        "fix": fix,
    }
    if rep.get("applied") and isinstance(rep.get("note"), str):
        rep["note"] = rep["note"] + f" · upstream workflows still present ({files}): {fix}"
    elif rep.get("approval_required") and isinstance(rep.get("instruction"), str):
        rep["instruction"] = (rep["instruction"]
                              + f" Upstream workflows ({files}) remain in this vault. {fix} Report this as well.")
    return rep


def run(vault: Vault, source: str | None = None, ref: str | None = None,
        bundle: str | None = None, apply: bool = False,
        adopt: bool = False, *, baseline_review_id: str | None = None,
        review_id: str | None = None, before_apply=None) -> dict:
    """Apply a reviewed release. Recover an unfinished transaction before judging the next plan."""
    if review_id is not None and (not apply or not ref or baseline_review_id is not None):
        raise update_state.UpdateError("--review-id requires --to and --apply on a regular update.")

    def plan():
        report = _run_locked(vault, source, ref, bundle, False, adopt, direct=True)
        # A configured pin or the latest tag isn't a version selected by the user.
        # Keep this invocation detail out of the ID so the same plan can be pinned
        # with --to after a read-only preview, including across major versions.
        if not ref and report["origin"]["kind"] == "official":
            report["approval_reasons"].append("version_not_specified")
        return report

    if not apply:
        return _public_report(vault, plan())
    # Setup has already previewed this exact plan. Only the locked check remains.
    reviewed = baseline_review_id
    # Consume the exception ticket before fetching again. Even a failed fetch
    # takes the one retry. Setup never issues, borrows or discards such a ticket.
    if update_txn.txn_manifest(vault).exists():
        if baseline_review_id is not None:
            raise update_state.UpdateError("Recover the unfinished update before recording a setup baseline.")
    elif baseline_review_id is None:
        with daemon_control.exclusive(local_lock_path("osk-update-review.lock", vault.root),
                        "Another update check is underway — retry shortly"):
            prior = confirmed(vault)
            withdraw(vault)
            preview = plan()
            reviewed = preview["review_id"]
            if review_id is not None and review_id != reviewed:
                raise update_state.UpdateError("The update differs from the reviewed plan. Preview without "
                                               "--apply or --review-id and review the changes again.")
            if preview["approval_reasons"] and prior != reviewed:
                return _public_report(vault, _request_approval(vault, preview))
    if reviewed is not None and before_apply is not None:
        before_apply()
    # 잠금 순서는 데몬과 같다: **싱글턴 → mutation**. 싱글턴(osk-sync.lock)은
    # probe로 잠깐 잡았다 놓으면 그 틈에 구버전 데몬이 떠 버리므로(TOCTOU),
    # 갱신 **수명 내내 보유**한다 — 구·신 데몬 모두 이 잠금을 먼저 잡기 때문에
    # 새 mutation 규약을 모르는 구 데몬의 동시 실행까지 함께 막힌다. 데몬이
    # 쥐고 있으면 `daemon_control.daemon_stopped`가 멈추고 적용 뒤 다시 띄운다.
    daemon: dict = {}
    with daemon_control.daemon_stopped(vault, daemon),\
            daemon_control.exclusive(daemon_control.sync_lock_path(vault),
                       "Another update has locked the vault — retry shortly"):
        # 복구는 어떤 상태 판정보다 먼저다(잠금 안에서). 저널은 **관대하게**
        # 읽는다 — 크래시가 append 도중이면 부분 행이 남는데, 엄격 판독으로
        # 여기서 실패하면 정작 복구에 도달하지 못한다.
        recovered = update_txn.txn_recover(vault, update_txn.journal_lenient(vault))
        if recovered == "rollback":
            try:
                ledger_append(update_state.journal_path(vault),
                              {"kind": "rollback",
                               "why": "Crash recovery for an incomplete transaction"})
            except Exception:      # 격리: 저널에 못 적어도 파일 복구는 유효하다(아래)
                pass                    # 저널이 손상돼 기록을 못 남겨도 **파일
                                        # 복구는 유효하다**. 손상 자체는 아래
                                        # 정상 경로의 엄격 판독이 보고한다.
        engine = engine_dir(vault)
        previous_rev, previous_protocol = epoch.measure_at(engine), epoch.proxy_protocol(engine)
        rep = _run_locked(vault, source, ref, bundle, True, adopt, reviewed, direct=True,
                          baseline=baseline_review_id is not None)
        if rep.get("applied"):
            _reload_report(rep, engine, previous_rev, previous_protocol)
        if recovered:
            rep["recovered"] = recovered
    if daemon:
        rep["daemon"] = daemon
    # Keep the offer outside the reviewed plan and every intermediate release.
    # A first installation or baseline has no previously recorded version.
    if rep.get("ok") and rep.get("applied") and rep.get("current") and rep["current"] != rep["version"]:
        rep["post_update"] = {
            "offer_usage_check": True,
            "question": ("Would you like me to check automatic capture and how many conversations are "
                         "waiting for review? I’ll leave your notes unchanged and won’t start any reviews."),
        }
    return _public_report(vault, rep)


CONFIRMATION = "osk-update-confirmation.json"   # 기기 로컬 확인표 {review_id, at}


def confirm(vault: Vault, review_id: str) -> None:
    """예외 계획의 확인 지점. 1시간 안에 같은 변경집합을 한 번 재시도할 수 있다."""
    update_txn.write_atomic(local_lock_path(CONFIRMATION, vault.root), json.dumps(
        {"review_id": review_id, "at": time.time()}).encode())


def confirmed(vault: Vault) -> str | None:
    """살아 있는 확인표가 묶인 `review_id` — 없거나 꼴이 틀리거나 1시간이 지났으면 None."""
    try:
        pending = json.loads(local_lock_path(CONFIRMATION, vault.root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(pending, dict) or not isinstance(pending.get("review_id"), str)
            or not isinstance(pending.get("at"), (int, float))
            or not 0 <= time.time() - pending["at"] < 3600):
        return None
    return pending["review_id"]


def withdraw(vault: Vault) -> None:
    """확인표를 지운다 — 사용자에게 보이지 않은 계획의 확인이 남지 않게."""
    local_lock_path(CONFIRMATION, vault.root).unlink(missing_ok=True)


def _request_approval(vault: Vault, report: dict) -> dict:
    """A workflow checkpoint, not proof of a human utterance or a security boundary."""
    confirm(vault, report["review_id"])
    local = any(hop["governance"].get("base") and (hop["governance"].get("unattested")
                or hop["governance"]["state"] == "pending") for hop in report.get("steps", [report]))
    return dict(report, ok=False, approval_required=True, instruction=(
        "Stop here. Explain to the user what this update changes, "
        "then ask for explicit approval again. Prior approval of the implementation or release does not "
        "cover this update. Do not retry automatically until the user approves. To apply the update, run "
        "the same command once more within an hour of this report. If using --review-id, pass the ID "
        "of the newly reviewed plan. The update stops this vault's sync daemon "
        "and restarts it when finished. If the release or local changeset changes, or if the update fails, "
        "ask for confirmation again. Tell the user that the update also rechecks blocked background reviews "
        "on this device. A block is lifted automatically only if the same recorded run log passes the new "
        "checks. After the update, check restart_required to see whether the MCP server must be restarted."
        + (" No version was specified. Review the selected version and all intermediate changes."
           if "version_not_specified" in report["approval_reasons"] else "")
        + _PROTECT_NOTE.get(report.get("governance", {}).get("protect"), "")
        + (" Explain existing_changes and unattested paths at each step. Acceptance includes the entire "
           "resulting governance region, including retained local changes." if local else "")))


# 통치 구획 지정 여부는 확인 대상의 일부다 — 사용자가 무엇에 답하는지 알게 한다.
_PROTECT_NOTE = {
    "establish": " Also tell the user that this update will protect the governance region (_governance) "
                 "with its contents exactly as specified in the ratification attestation. Subsequent local "
                 "edits to governance documents will appear as pending.",
    "withheld": " Also tell the user that this update will leave the governance region unprotected because "
                "local content differs from the ratification attestation (governance.unattested). After "
                "reviewing the differences, the user can run `osk protect _governance` in an interactive "
                "terminal to protect the region.",
}


def _governance_review(vault: Vault, tree: Path, p: dict, side_write: list, ad_write: list,
                       targets: list, rel: dict) -> dict:
    """Hash the exact post-update region, including pre-existing local changes."""
    try:
        recs = approvals.records(vault)
    except (OSError, ValueError) as exc:
        raise update_state.UpdateError(f"Could not read the approval ledger: {exc}") from exc
    if approvals.ledger_is_damaged(vault, recs):
        raise update_state.UpdateError("The approval ledger is damaged. Restore it before applying an update.")
    state = approvals.state(vault, "_governance", recs)
    if state == "stale":
        raise update_state.UpdateError("The approved snapshot of the governance region is stale — the user "
                                       "must review and resolve this first")
    files = {rel: sha256_file(path) for rel, path in
             region_tree.region_files(vault, vault.root / "_governance")}
    before = sha256_bytes(region_tree.manifest_blob(sorted(files.items())))
    base = approvals.approved_hash(vault, "_governance")
    prior = approvals.changeset(vault, "_governance") if base else None
    for src, dest in p["add"] + p["update"] + side_write:
        if dest.startswith("_governance/") and not region_tree.excluded_rel(dest, "_governance"):
            files[dest] = sha256_file(tree / src)
    for data, dest in ad_write:
        if dest.startswith("_governance/") and not region_tree.excluded_rel(dest, "_governance"):
            files[dest] = sha256_bytes(data)
    for dest in p["remove"]:
        files.pop(dest, None)
    out = {"state": state, "base": base, "before": before,
           "after": sha256_bytes(region_tree.manifest_blob(sorted(files.items()))),
           "existing_changes": prior if state == "pending" else None}
    # Even a clean approved snapshot can include local-only files. Always check the
    # entire resulting region against the release, including prior approvals.
    attested = {dest: rel["files"][src] for src, dest in targets
                if dest.startswith("_governance/")
                and not region_tree.excluded_rel(dest, "_governance")}
    diff = sorted(k for k in files.keys() | attested.keys() if files.get(k) != attested.get(k))
    if diff:
        out["unattested"] = diff[:20]
    if state != "unprotected":
        return out
    # 통치 구획은 상설 보호영역이다(헌법 10조 1항). 지정 이력이 없는 설치에서는
    # 확인받은 적용이 지정까지 한다 — 단 적용 뒤 구획이 **비준증빙이 정한 내용과
    # 정확히 같을 때만**. 로컬 차이(충돌 사이드카·증빙 밖 파일 포함)를 초기
    # 승인본으로 축복하지 않고 보고한다. 사용자가 해제한 구획은 다시 지정하지
    # 않는다(해제는 제도의 개정과 함께 한다 — 시행령 §6 1항).
    if any(r.get("region") == "_governance" for r in recs):
        out["protect"] = "released"
        return out
    out["protect"] = "withheld" if diff else "establish"
    return out


def _release_steps(vault, cfg, source, ref, bundle, directory):
    current = update_state.current_version(vault)
    installed = current
    if installed is None:
        if update_state.has_history(vault):
            raise update_state.UpdateError("Could not determine the current version from the update "
                                           "history. Check the update journal")
        if (vault.root / update_state.ATTESTATION).is_file():
            installed = update_source.load_release(vault.root)["version"]
    if source == "bundle":
        if not bundle:
            raise update_state.UpdateError("The bundle source requires --from <path>")
        final = update_source.fetch_bundle(bundle, directory)
        target = update_source.load_release(final)["version"]
    elif source == "git":
        url = cfg.get("url", update_state.DEFAULT_UPSTREAM)
        target = update_source.requested_tag(url, ref or cfg.get("pin"))
    else:
        raise update_state.UpdateError(f"Unknown source: {source} (expected git or bundle)")
    steps = []
    for tag in update_source.release_path(installed, target):
        dest = directory / tag
        dest.mkdir()
        if source == "git":
            tree = update_source.fetch_git(url, tag, dest)
        elif tag == target:
            tree = final
        else:
            parent = Path(bundle).expanduser().resolve().parent
            # osk-system-{tag}.tar.gz는 정본 전용 파일을 뺀 신규 설치용이다.
            choices = (parent / tag, parent / f"{tag}.tar.gz")
            entry = next((p for p in choices if p.exists()), None)
            if entry is None:
                raise update_state.UpdateError(
                    f"To update to {target}, put the complete upstream package ({tag}/ or {tag}.tar.gz) in "
                    f"{parent}. osk-system-{tag}.tar.gz is for new installations.")
            tree = update_source.fetch_bundle(str(entry), dest)
        steps.append((tree, tag))
    return current, installed, steps


def _attested(vault: Vault, tree: Path, self_tag: str | None) -> tuple:
    """받은 릴리스가 제 증빙과 맞고, 같은 버전으로 이미 적용한 것과 같은 릴리스인가 — `(증빙, 그 해시)`."""
    rel = update_source.load_release(tree)
    if self_tag is not None and rel["version"] != self_tag:
        raise update_state.UpdateError(
            f"The requested tag does not match the attestation version — release.json for tag {self_tag} "
            f"lists {rel['version']} (update blocked to prevent use of a forged or incorrect tag)")
    errs = update_source.verify_attestation(tree, rel)
    if errs:
        raise update_state.UpdateError("Ratification attestation check failed — nothing was written:\n  "
                          + "\n  ".join(errs[:10]))
    # **버전 불변성**: 같은 version이 다른 릴리스 identity로 오면 거부한다.
    # 태그 이름과 증빙의 version만 맞춰서는, 원격에서 태그를 다른 커밋으로
    # force-move한 뒤 자기일관적 증빙만 갖추면 그대로 통과한다(엔진까지
    # 덮인다). 증빙 파일 자체의 해시를 identity로 삼아 저널에 고정한다.
    attest_id = sha256_file(tree / update_state.ATTESTATION)
    for r in update_txn.journal_lenient(vault):
        if (r.get("kind") == "done" and r.get("version") == rel["version"]
                and r.get("attest") and r["attest"] != attest_id):
            raise update_state.UpdateError(
                f"Update aborted — release identity changed for version {rel['version']} (the tag may have "
                f"been forcibly moved or forged)\n  Applied attestation: {r['attest']}\n  Received "
                f"attestation: {attest_id}")
    return rel, attest_id


def _review_id(vault: Vault, out: dict, _dests: set, side_write: list, ad_write: list, skel: list,
               adopt: bool) -> str:
    """확인의 대상을 내용에 묶는 값 — 계획, 건드릴 자리의 지금 내용, 저널."""
    # Bind consent to content, not mtime or the version label. The second read
    # under the mutation lock catches changes during the confirmation window.
    checked = _dests | {s for _, s in side_write + ad_write} | {posix_rel(d / ".gitkeep", vault.root) for d in skel}
    if out["current"] is None:
        # The entry attestation can be KEEP (not deployed). It still identifies
        # the release the user chose to install before there is a journal.
        checked.add(update_state.ATTESTATION)
    paths = sorted(checked)
    local = [(path, sha256_file(vault.root / path) if (vault.root / path).is_file()
              else "directory" if (vault.root / path).exists() else None) for path in paths]
    identity = {"root": str(vault.root), "plan": out, "local": local,
                "adopt": adopt, "journal": update_txn.journal_lenient(vault),
                "approvals": approvals.records(vault)}
    return sha256_bytes(json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def _require_journal(vault: Vault) -> None:
    """갱신 저널이 기록 가능한가 — 아니면 아무것도 쓰기 전에 멈춘다."""
    # 저널이 **기록 가능한지 먼저 본다.** `update_txn.txn_begin`이 manifest를 남긴
    # 뒤에 `ledger_append`가 손상으로 죽으면(그 호출은 아래 try 밖이다)
    # 표식만 남아 데몬이 영원히 `pending-txn`으로 tick을 거부하고, 다음
    # `--apply`가 같은 자리에서 또 죽으며 표식을 다시 만든다 — 지워도 벗어날
    # 수 없는 상태다(실측). 손상 위에 이력을 더 쌓지 않는다(Mechanism §3 2항).
    try:
        _dmg = ledger_damage(ledger_read(update_state.journal_path(vault)), update_state.journal_path(vault))
    except (OSError, LedgerDamage) as e:
        raise update_state.UpdateError(f"Could not read the update journal — nothing was written: {e}")
    if _dmg:
        raise update_state.UpdateError(
            "Update journal is corrupted — nothing was written (complete the manual recovery procedure in "
            "Mechanism §3(8) first):\n  "
            + "\n  ".join(_dmg[:5]))


def _journal_done(vault: Vault, txn: str, v: str, p: dict, applied: list, removed: list, sidecars: list,
                  attest_id: str) -> None:
    """파일 조작이 끝난 뒤 적용 상태를 저널에 남긴다. 마지막 `done`이 이 트랜잭션을 확정한다."""
    # 파일 조작 성공 후에 적용 상태를 저널에 남긴다. 이 기록들은 마지막
    # `done(txn)`이 append될 때까지 `committed()`가 판정에서 가린다 —
    # 중간에 죽어도 파일(pre-image 복구)과 판정이 어긋나지 않는다.
    for dest in applied:
        ledger_append(update_state.journal_path(vault), {
            "kind": "apply", "txn": txn, "version": v, "path": dest,
            "hash": sha256_file(vault.root / dest)})
    for _src, dest in p["rebaseline"]:        # 내용 동일·기준선만 갱신
        ledger_append(update_state.journal_path(vault), {
            "kind": "apply", "txn": txn, "version": v, "path": dest,
            "hash": sha256_file(vault.root / dest)})
    for path in removed:
        ledger_append(update_state.journal_path(vault), {"kind": "remove", "txn": txn,
                                       "version": v, "path": path})
    # skip은 conflict **사건**이지 적용 상태 변경이 아니다 — `skipped_path`로
    # 남겨 baseline/관리 판정(`path` 키)이 이를 보지 않게 한다(P2).
    for _src, dest in p["conflict"]:
        ledger_append(update_state.journal_path(vault), {
            "kind": "skip", "txn": txn, "version": v, "skipped_path": dest,
            "why": "Modified locally — saved the upstream copy alongside the local file"})
    for path in p["remove_conflict"]:
        ledger_append(update_state.journal_path(vault), {
            "kind": "skip", "txn": txn, "version": v, "skipped_path": path,
            "why": "Removed upstream but modified locally — kept the local file"})
    ledger_append(update_state.journal_path(vault), {
        "kind": "done", "txn": txn, "version": v, "attest": attest_id,
        "applied": len(applied), "removed": len(removed),
        "conflicts": len(sidecars)})


def _policy(out: dict, origin: dict, installed: str | None, adopt: bool) -> None:
    """Apply the same rules to each hop. Aggregate changes can hide an intermediate conflict."""
    reasons = []
    if origin["kind"] != "official":
        reasons.append("unverified_source")
    if adopt:
        reasons.append("adopt")
    for hop in out.get("steps", [out]):
        gov = hop["governance"]
        if installed and update_source.semver(hop["version"]) < update_source.semver(installed):
            reasons.append("downgrade")
        installed = hop["version"]
        if gov["state"] != "clean" and gov.get("protect") != "establish":
            reasons.append(gov.get("protect", gov["state"]))
        if gov.get("unattested"):
            reasons.append("unattested")
        reasons.extend(k for k in ("conflict", "remove_conflict", "sidecar_held") if hop.get(k))
    out.update(apply_policy="verified-release", origin=origin, approval_reasons=list(dict.fromkeys(reasons)))


def _changed(vault, report, baseline):
    if baseline:
        raise update_state.UpdateError("The setup baseline changed under the update lock. Review setup again.")
    report["approval_reasons"] = [*report.get("approval_reasons", []), "changeset_changed"]
    return _request_approval(vault, report)


def _run_locked(vault: Vault, source: str | None, ref: str | None, bundle: str | None,
                apply: bool, adopt: bool, reviewed: str | None = None, *,
                direct: bool = False, baseline: bool = False) -> dict:
    # Published entry engines call this private function for a hop already checked
    # by their parent. Keep their plan shape independent of the transport policy.
    cfg = update_state.load_config(vault).get("upstream", {})
    source = source or ("bundle" if bundle else cfg.get("source", "git"))
    if source == "git" and bundle:
        raise update_state.UpdateError("--source git cannot be combined with --from")
    if not update_txn.txn_manifest(vault).exists():
        _require_journal(vault)
    # adopt는 **최초 편입** 전용이다 — 이미 관리 이력이 있으면 거부한다. 안 그러면
    # 정상 관리 인스턴스에서 로컬 수정(엔진 포함)을 아무 때나 덮는 force가 된다.
    if adopt and update_state.has_history(vault):
        raise update_state.UpdateError(
            "This instance already has a managed update history — adopt is only for initial enrollment. "
            "Make your changes upstream or reconcile the local copy before updating.")
    with tempfile.TemporaryDirectory() as td:
        current, installed, steps = _release_steps(vault, cfg, source, ref, bundle, Path(td))
        if installed and not update_source.semver(installed):
            raise update_state.UpdateError("The installed version is invalid. Check the update journal.")
        if ref and steps[-1][1] != ref:
            raise update_state.UpdateError("The release does not match the requested version.")
        if baseline and (current is not None or not ref or installed != ref or len(steps) != 1):
            raise update_state.UpdateError("Baseline must match the initial installation. Rerun setup.")
        origin = None
        if direct:
            location = (str(Path(bundle).expanduser().resolve()) if source == "bundle"
                        else cfg.get("url", update_state.DEFAULT_UPSTREAM))
            kind = "official" if source == "git" and update_source.official(location) else source
            origin = {"kind": kind, "identity": sha256_bytes(location.encode())}
        if len(steps) == 1:
            tree, tag = steps[0]
            return _step(vault, tree, tag, current, apply, adopt, reviewed, origin=origin,
                         installed=installed, baseline=baseline)
        # Verify every snapshot before any intermediate engine can be loaded.
        for tree, tag in steps:
            _attested(vault, tree, tag)
        report, paths = update_route.preview(vault, steps, current, adopt, Path(td), _step)
        if origin:
            _policy(report, origin, installed, adopt)
        report["review_id"] = _review_id(vault, report, paths, [], [], [], adopt)
        if not apply:
            return report
        if reviewed != report["review_id"]:
            return _changed(vault, report, baseline)
        try:
            return update_route.apply(vault, steps, report, adopt, _step)
        except (OSError, ValueError, update_state.UpdateError) as error:
            withdraw(vault)
            installed = update_state.current_version(vault)
            failure = update_env.DependencyError if isinstance(error, update_env.DependencyError) else update_state.UpdateError
            raise failure(
                f"Update to {report['version']} stopped (currently recorded version: {installed}): {error}") from error


def _step(vault, tree, self_tag, current, apply, adopt, reviewed, *, origin=None,
          installed=None, baseline=False, rehearsal=False):
    rel, attest_id = _attested(vault, tree, self_tag)
    targets, skel, skipped = update_plan.apply_set(vault, tree, rel)
    p = update_plan.plan(vault, tree, targets, adopt)
    dests = lambda pairs: [d for _s, d in pairs]
    out = {"ok": True, "applied": False, "version": rel["version"],
           "files": len(targets), "current": current,
           "add": dests(p["add"]), "update": dests(p["update"]),
           "same": p["same"], "rebaseline": dests(p["rebaseline"]),
           "conflict": dests(p["conflict"]), "engine_drift": p["engine_drift"],
           "adopted": dests(p["adopted"]),
           "remove": p["remove"], "remove_conflict": p["remove_conflict"],
           "skipped": len(skipped)}
    if p["engine_drift"]:
        raise update_state.UpdateError(
            "Engine files have local edits — aborting the entire update. Make engine changes in the public "
            "upstream repository (Mechanism §1-2(6)). When enrolling an existing instance for the first "
            "time, use --adopt to set the current release as its baseline:\n  "
            + "\n  ".join(p["engine_drift"][:10]))
    # (잠금·미완료 트랜잭션 복구는 run()이 이미 끝냈다 — 여기는 잠금 안이다.)
    v = rel["version"]
    # 사이드카는 사용자의 수동 병합 작업 파일이다 — 덮을 것/인정할 것/보존할
    # 것을 먼저 가른다. 관리 파일과 경로가 겹치면 중단한다.
    _dests = {d for _s, d in targets} | set(p["remove"])
    side_write, side_kept, side_held, side_collide = update_plan.sidecar_plan(vault,
        p, tree, v, _dests)
    # adopt가 덮을 로컬 내용도 같은 규율로 옆에 남긴다 — 덮기 전 바이트를
    # 여기서 읽어 둔다(아래 적용 루프가 그 자리를 먼저 덮을 수 있다).
    ad_write, ad_kept, ad_blocked, ad_collide = update_plan.adopt_sidecar_plan(vault,
        p, v, _dests)
    out["sidecar_held"] = side_held
    out["adopt_blocked"] = ad_blocked
    if ad_blocked:
        raise update_state.UpdateError(
            "A sidecar with different contents already exists where adopt would write — nothing was "
            "written. Proceeding would lose the current file's local changes because the pre-update backup "
            "is deleted on success. Check the sidecar and save anything you need, then move or delete the "
            "sidecar and try again:\n  "
            + (chr(10) + "  ").join(ad_blocked[:10]))
    side_collide = side_collide + ad_collide
    if side_collide:
        raise update_state.UpdateError(
            "The sidecar path collides with a managed file — aborting the update because it would overwrite "
            "that file:\n  " + "\n  ".join(side_collide[:10]))
    governance = _governance_review(vault, tree, p, side_write, ad_write, targets, rel)
    out["governance"] = governance
    # Published entry updaters compare this exact plan. Replace the legacy
    # field only in the outer result, after both review and route replay.
    out["restart_required"] = True
    out["attestation"] = attest_id
    out["layout"] = vault.space_roots
    if origin:
        _policy(out, origin, installed, adopt)
    # Files kept for manual reconciliation are also part of the reviewed local content.
    checked = _dests | set(p["remove_conflict"]) | set(side_held) | set(side_kept) | set(ad_kept)
    out["review_id"] = _review_id(vault, out, checked, side_write, ad_write, skel, adopt)
    if not apply:
        if update_txn.txn_manifest(vault).is_file():
            out["pending_txn"] = True
        return out
    if reviewed != out["review_id"] or (baseline and out["approval_reasons"]):
        return _changed(vault, out, baseline)
    _require_journal(vault)
    timings = {}
    try:
        prepared = None if rehearsal else update_env.prepare(vault, tree, timings=timings)
    except (OSError, ValueError, update_state.UpdateError) as exc:
        raise update_env.DependencyError(str(exc)) from exc
    if prepared is not None:
        # External editors need not honour our lock during a long pip install.
        again = _step(vault, tree, self_tag, current, False, adopt, None,
                      origin=origin, installed=installed, baseline=baseline)
        if again["review_id"] != reviewed:
            raise update_state.UpdateError("The changeset changed while preparing dependencies. Review the update again.")
    txn = os.urandom(8).hex()                # 파일과 저널을 묶는 트랜잭션 id
    # 이번에 건드릴 파일(canonical 상대)의 pre-image를 영속 백업하고 manifest를
    # 기록한 **뒤에만** target을 건드린다. 이후 크래시는 다음 실행이 판정한다:
    # done(txn)이 있으면 roll-forward, 없으면 rollback.
    touch = [dest for _s, dest in p["add"] + p["update"]]
    touch += list(p["remove"])
    touch += [side for _s, side in side_write]
    touch += [side for _b, side in ad_write]
    touch += [posix_rel(d / ".gitkeep", vault.root) for d in skel if not d.exists()]
    accept_governance = governance["base"] and governance["after"] != governance["base"]
    establish = governance.get("protect") == "establish"
    if accept_governance or establish:
        touch.append(posix_rel(approvals.ledger_path(vault), vault.root))
    if prepared is not None:
        if canon_rel(vault.root, update_env.POINTER) != update_env.POINTER:
            raise update_env.DependencyError("The local environment pointer must stay inside the vault.")
        touch.append(update_env.POINTER)
    started = time.monotonic()
    update_txn.txn_begin(vault, txn, v, touch)
    ledger_append(update_state.journal_path(vault), {"kind": "begin", "txn": txn,
                                   "version": v, "adopt": bool(adopt)})
    applied, removed, sidecars, made_skel = [], [], [], []
    failure = update_state.UpdateError
    try:
        for local, side in ad_write:      # **덮기 전에** 로컬을 옆에 남긴다
            update_txn.write_atomic(vault.root / side, local)
            sidecars.append(side)
        sidecars += ad_kept
        for src, dest in p["add"] + p["update"]:
            update_txn.write_atomic(vault.root / dest, (tree / src).read_bytes())
            applied.append(dest)
        for path in p["remove"]:              # path는 이미 canonical(P1)
            tp = vault.root / path
            tp.unlink(missing_ok=True)
            _fsync_dir(tp.parent)             # 삭제 엔트리 내구화(전원 차단)
            removed.append(path)
        for src, side in side_write:          # 없던 사이드카만 쓴다
            update_txn.write_atomic(vault.root / side, (tree / src).read_bytes())
            sidecars.append(side)
        sidecars += side_kept                 # 이미 같은 것은 그대로 인정
        for d in skel:                        # 이미 _allowed_skel로 봉쇄·검증됨
            if not d.exists():
                _mkdirs_durable(d)            # 만든 각 조상의 부모까지 내구화
                update_txn.write_atomic(d / ".gitkeep", b"")
                made_skel.append(posix_rel(d, vault.root))
        timings["file_apply_s"] = round(time.monotonic() - started, 3)
        if accept_governance:
            with timed(timings, "approval"):
                approval_acts.approve_locked(
                    vault, "_governance", governance["base"], governance["after"],
                    f"osk.update {v}; user confirmation: {reviewed}",
                    attested_update=governance["state"] == "clean" and not governance.get("unattested"),
                    timings=timings)
        if establish:                     # 확인받은 증빙 tree 그대로만 지정
            approval_acts.protect(vault, "_governance",
                              f"osk.update {v}; user confirmation: {reviewed}",
                              expect_work=governance["after"], _locked=True)
        if prepared is not None:
            failure = update_env.DependencyError
            update_env.activate(vault, prepared)
            out["environment_updated"] = True
    except (OSError, ValueError, update_state.UpdateError) as e:
        update_txn.txn_recover(vault, ledger_read(update_state.journal_path(vault)))   # done(txn) 없음 → rollback
        ledger_append(update_state.journal_path(vault),
                      {"kind": "rollback", "txn": txn, "version": v,
                       "why": str(e)[:200]})
        raise failure(f"Could not apply the update — all changes were rolled back: {e}") from e

    _journal_done(vault, txn, v, p, applied, removed, sidecars, attest_id)
    # 커밋 기록의 **디렉터리 엔트리**까지 내구화한 뒤에만 표식을 지운다 —
    # 저널이 이번에 처음 생겼으면 이름이 유실될 수 있고, 그러면 파일은 새
    # 판인데 복구 표식도 없어 baseline이 통째로 사라진다.
    update_txn.fsync_journal_home(vault)
    update_txn.txn_clear(vault)                              # 커밋 완료 — 트랜잭션 영역 정리
    out.update(applied=True, applied_files=len(applied), timings=timings,
               removed=removed, sidecars=sidecars, skel_created=made_skel,
               governance_accepted=bool(accept_governance),
               governance_protected=("established" if establish
                                     else governance.get("protect")))
    return out


def _clear_rechecked(vault: Vault, after: dict, applied_rev: str | None) -> list[str]:
    """적용을 마친 뒤 새 엔진이 확인한 차단만 해제한다. 옛 판으로 도구 감사를 되풀이하지 않고
    기기 잠금 안에서 엔진 판·차단 시각·실행 경로·원본 바이트가 재판정과 같은지 확인한다."""
    cleared = []
    if ("error" in after or not applied_rev or applied_rev == epoch.UNKNOWN
            or after.get("containment_epoch") != applied_rev):
        return cleared
    for row in after.get("containment", []):
        if row["basis"] != "clean":
            continue
        try:
            if worker_preflight.clear_containment_breach(vault, row["harness"], row["at"],
                    clean_evidence=row["evidence"], clean_output=row["output"], installed_rev=applied_rev):
                cleared.append(row["harness"])
        except (OSError, ValueError):  # 해제하지 못한 호스트는 점검 보고에 남겨 다시 확인하게 한다.
            continue
    return cleared


def _run_measured(vault: Vault, a, *, progress: bool = False) -> dict:
    """Measure outside the locks, only after the plan qualifies for this apply attempt."""
    notes = before = None
    started = time.monotonic()
    timings = {}

    def measure_before():
        nonlocal notes, before
        with timed(timings, "check_before"):
            notes = update_health.stamp(vault)
            before = update_health.measure(vault, migrations=False)

    rep = run(vault, a.source, a.to, a.bundle, a.apply, a.adopt, before_apply=measure_before,
              review_id=getattr(a, "review_id", None))
    if rep.get("applied") and before is not None:
        # run() has committed the final hop, released both locks and handled daemon restart.
        # Keep stdout a single JSON report, even for an older caller consuming this CLI.
        if progress and sys.stderr is not None:
            if display.preferences(vault).get("language") == "ko":
                message = f"OSK {rep['version']} 적용 완료. 보관함을 점검하고 있습니다."
            else:
                message = f"OSK {rep['version']} applied. Checking the vault."
            try:
                print(message, file=sys.stderr, flush=True)
            except (OSError, UnicodeError):
                pass  # A closed progress stream must not prevent the final health report.
        with timed(timings, "check_after"):
            after = update_health.measure(vault)
            if "error" not in before and update_health.stamp(vault) != notes:
                before = {"error": update_health.MOVED}
            cleared = _clear_rechecked(vault, after, rep.get("engine_rev"))
            rep["health"] = update_health.compare(before, after, cleared=cleared)
        timings["total_s"] = round(time.monotonic() - started, 3)
        rep.setdefault("timings", {}).update(timings)
    return rep


def main(argv=None):
    vault = Vault.open()
    ap = argparse.ArgumentParser(
        prog="osk-update",
        description="Update to an upstream release — report only by default. Use --apply to write changes.")
    ap.add_argument("--apply", action="store_true",
                    help="Apply the reviewed official release named by --to. Without --to or for exceptions, "
                         "stop for approval first (exit 2).")
    ap.add_argument("--to", help="Version tag to pin (default: the configured pin or the latest release tag)")
    ap.add_argument("--review-id", help="With --to and --apply, require the exact review_id from a preview. "
                    "Does not replace approval of exceptions.")
    ap.add_argument("--from", dest="bundle", help="Full upstream directory or tar archive for offline updates (exclude the new-install archive)")
    ap.add_argument("--source", choices=("git", "bundle"))
    ap.add_argument("--adopt", action="store_true",
                    help=("Enroll an existing instance for the first time and use the current release as its "
                          "baseline"))
    ap.add_argument("--check", action="store_true",
                    help="Check the latest upstream release tag without downloading or applying the release")
    ap.add_argument("--ack", metavar="VERSION",
                    help=("Record that the agent received the new release notice. The notice appears at every "
                          "session start until acknowledged. This option does not apply the update."))
    a = ap.parse_args(argv)
    if a.review_id is not None and (not a.apply or not a.to):
        ap.error("--review-id requires --to and --apply")
    if a.ack:
        if a.check or a.apply or a.adopt or a.to or a.bundle or a.source:
            sys.exit("[Aborted] --ack cannot be combined with other options — it only records acknowledgment")
        try:
            rep = update_check.ack(vault, a.ack)
        except update_state.UpdateError as e:
            sys.exit(f"[Aborted] {e}")
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        if not rep["synced"]:
            raise SystemExit(1)
        return
    if a.check:
        if a.apply or a.adopt or a.to or a.bundle or a.source:
            sys.exit("[Aborted] --check cannot be combined with other options — it only queries the tag")
        try:
            rep = update_check.check(vault)
        except update_state.UpdateError as e:
            sys.exit(f"[Aborted] {e}")
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        if rep.get("error"):
            raise SystemExit(1)
        return
    try:
        rep = _run_measured(vault, a, progress=True)
    except update_env.DependencyError as e:
        print(json.dumps(dict(ok=False, applied=False, error=str(e), restart_required=True,
                              restart_reason=e.restart_reason, worker_reload="restart_required",
                              note="Resolve the dependency error, retry the update, then restart the MCP server."),
                         ensure_ascii=False, indent=2))
        raise SystemExit(1)
    except update_state.UpdateError as e:
        sys.exit(f"[Aborted] {e}")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    if rep.get("approval_required"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
