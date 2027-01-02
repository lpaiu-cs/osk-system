"""osk.cli — 사용자·에이전트 공용 명령.

보호영역의 지정·해제·승인·반려는 사용자 전속 행위다(헌법 10조 1~2항) —
CLI는 대화형 확인을 강제하고, 에이전트는 이 명령을 사용자 지시 없이 실행하지
않는다. 승인/반려는 MCP 표면에 노출하지 않는다(Mechanism §6-2 2항).
"""
from __future__ import annotations
import json, sys
from pathlib import Path

if __name__ == "__main__":
    from . import env_boot
    env_boot.dispatch()

from .core import StaleEngineError
from . import (graph, approvals, authority, scope_memory, validate, search, search_vectors,
               write, evictions, approval_acts, node_moves, region_tree, placement, provenance, services)
from . import harness as adapters
from .vault import Vault
from . import cli_parser

ENGINE = Path(__file__).resolve().parents[1]     # …/_governance/_engine


def _confirm(prompt: str) -> None:
    """사용자 전속 행위의 대화형 확인 (헌법 10조 1~2항).
    표준입력이 단말이 아니면 응답이 사용자의 것임을 확인할 수 없으므로
    묻지 않고 중단한다 — 파이프·리다이렉션으로 무인 승인이 성립하지 않게
    한다. 우회 플래그는 두지 않는다(fail-closed)."""
    if not sys.stdin.isatty():
        sys.exit("Aborted — protect, unprotect, approve, and revert must be confirmed directly by the user "
                 "in an interactive terminal (Constitution Art. 10(1–2))")
    if input(prompt).lower() != "y":
        sys.exit("Aborted")


def _print_changeset(vault: Vault, region: str, *, record: dict | None = None,
                     expect_work: str | None = None) -> None:
    """헌법 10조 2항 — 사용자는 **차이를 검토하여** 승인·반려한다. 해시 두 개는
    검토가 아니므로 무엇이 생기고 사라지고 바뀌는지를 파일 단위로 낸다."""
    cs = approvals.changeset(vault, region, record=record, expect_work=expect_work)
    if cs is None:
        raise ValueError("Cannot determine the diff — restore the approved snapshot and review again")
    moved = {m["to"] for m in cs.get("moves", [])}\
        | {m["from"] for m in cs.get("moves", [])}
    for label, key in (("Added", "added"), ("Removed", "removed"), ("Modified", "modified")):
        rows = [r for r in cs[key] if r not in moved]
        if not rows:
            continue
        print(f"  {label}: {len(rows)}")
        for r in rows:
            print(f"    {r}")
    for m in cs.get("moves", []):
        print(f"  Moved  {m['from']} → {m['to']}")
    eol = cs.get("eol_only") or []
    if eol:
        print(f"  In {len(eol)} of these files, **only the line endings** changed. The migration "
              "standardized line endings without changing the content, so `git diff` shows no changes.")
        for r in eol:
            print(f"    ~ {r}")
    legacy = cs.get("legacy_excluded") or []
    if legacy:
        print("  Approved snapshot from before the revision — entries from excluded regions remain only in "
              f"this snapshot ({len(legacy)} total, §3(4)): {', '.join(legacy[:3])}")
        print("  Approving this changeset creates an approved snapshot with the new layout. Future "
              "changesets will omit those entries.")
    # 파생 표시(`legacy_excluded`·`eol_only`)는 "차이 없음" 판정에 세지 않는다 —
    # 앞의 것은 승인본 쪽 사정이고, 뒤의 것은 `modified`의 부분집합이다.
    if not any(v for k, v in cs.items()
               if k not in ("legacy_excluded", "eol_only")):
        print("  (no file-level differences)")


def _emit(obj) -> None:
    """결과를 **UTF-8 바이트로** 낸다. 이 경로의 소비자는 사람이 아니라 훅이고,
    Windows 콘솔의 기본 코드페이지를 타면 한글이 든 위반 메시지에서
    `UnicodeEncodeError`로 죽는다 — 기록은 남았는데 보고가 죽는 꼴이 된다."""
    sys.stdout.buffer.write(
        (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _refuse(violations: list, extra: dict | None = None) -> None:
    """명령의 거부 — 위반 목록을 내고 종료코드 1로 끝난다. 거부의 모양은 여기 한 곳에 있다. 무엇을 거부로
    받는지는 명령마다 다르고, 그 명령이 정한다."""
    _emit({"ok": False, "violations": violations, **(extra or {})})
    sys.exit(1)


def _raw_stdin():
    """훅이 보내는 봉투를 읽는다. **바이트로 읽어 UTF-8로 푼다** — 콘솔
    인코딩을 타면 기록이 그 기기의 코드페이지에 인질이 되는데, 인용 기록은
    append-only라 나중에 고칠 수도 없다."""
    if sys.stdin.isatty():
        sys.exit("Pass a JSON envelope to stdin through a hook or pipe. Format: {\"rounds\": [{\"user\": "
                 "\"…\", \"agent\": \"…\"}, …]}")
    data = sys.stdin.buffer.read()
    if not data.strip():
        sys.exit("Empty stdin — no rounds to append")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        sys.exit(f"Failed to read from stdin — {type(e).__name__}: {e}")


def _rename_cmd(vault: Vault, a) -> None:
    """`osk rename <old_title> <new_title>` — 노드 개명과 들어오는 링크 자동 갱신(#442)."""
    try:
        _emit(node_moves.rename_node(vault, a.old_title, a.new_title))
    except (write.WriteError, StaleEngineError, OSError) as e:
        _refuse(getattr(e, "violations", [str(e)]), getattr(e, "extra", None))


def _integration_cmd(vault: Vault, a) -> None:
    """Own-conversation capture/review; shared scope writes do not acknowledge it."""
    from . import integration, conversation_capture, conversation_review
    try:
        if a.integration_cmd in ("list", "catchup"):
            fn = integration.list_pending if a.integration_cmd == "list" else integration.catchup
            result = fn(vault, limit=a.limit)
        elif a.integration_cmd == "capture":
            result = conversation_capture.capture(vault, a.harness, a.conversation,
                                         a.transcript, a.session, a.space)
        elif a.integration_cmd == "prompt":
            result = integration.prompt(vault, a.harness, a.conversation)
        elif a.integration_cmd == "reopen":
            result = conversation_review.reopen(vault, a.harness, a.conversation, a.ref, a.reason)
        elif a.integration_cmd == "review":
            data = _raw_stdin()
            if not isinstance(data, dict):
                raise ValueError("review stdin must be a JSON object")
            result = conversation_review.acknowledge(vault,
                a.harness, a.conversation, data["through"], data["outcome"],
                data["reason"], targets=data.get("targets"),
                primary_scope=data.get("primary_scope"), lang=data.get("lang"), folder_tip=data.get("folder_tip"),
                feedback=data.get("feedback"), feedback_id=a.feedback_id)
        else:
            result = conversation_capture.tracking_status(vault, a.harness, a.conversation)
        _emit(result)
        if not result.get("ok", True):
            sys.exit(1)
    except (write.WriteError, StaleEngineError, ValueError, KeyError, OSError) as e:
        _refuse(getattr(e, "violations", [str(e)]))


def _growth_run(vault: Vault, a) -> dict:
    from . import growth, growth_daily, worker_process
    if a.due is not None and (not a.daily or a.backlog or a.check):
        raise ValueError("--due requires --daily without --backlog or --check")
    if a.backlog and not a.daily:
        raise ValueError("--backlog goes with --daily")
    if len(a.command_file) > 1 and not (a.daily or a.check):
        raise ValueError("several --command-file go only with --daily (one per provider)")
    commands = [json.loads(Path(f).read_text(encoding="utf-8-sig")) for f in a.command_file]
    # argv 검사는 실행기의 계약 하나를 따른다. 빈 인자도 argv다(Claude의 `--tools ""`).
    if a.check:
        checks = [worker_process.check_command(vault, c) for c in commands]
        return checks[0] if len(checks) == 1 else {"ok": all(c["ok"] for c in checks), "commands": checks}
    if a.daily:
        since = None
        if a.due is not None:
            since = services.Launchd(vault).last_due(a.due)
            if since is None:
                return {"ok": True, "state": "not_due"}
        return growth_daily.daily(vault, commands, invocation=a.invocation, backlog=a.backlog, since=since)
    return growth.run(vault, commands[0], limit=a.limit, timeout=a.timeout, invocation=a.invocation)


def _growth_cmd(vault: Vault, a) -> None:
    """Bounded growth execution and read-only evidence reporting."""
    from . import growth, growth_ledger, growth_plan, growth_reviews, review_runner
    try:
        if a.growth_cmd in ("plan", "prompt", "review"):
            review_runner.require_shared(vault)
        if a.growth_cmd == "status":
            from . import growth_status
            result = growth_status.report(vault, since=a.since, until=a.until, preflight=a.preflight)
        elif a.growth_cmd == "handoff":
            from . import hub_activity
            if bool(a.to) != bool(a.out):
                raise ValueError("--to and --out must be used together")
            result = {"ok": True, **(hub_activity.hand_over(vault, target=a.to, output=a.out) if a.to else
                                     hub_activity.accept_handoff(vault, source=a.source) if a.source else
                                     hub_activity.designate_here(vault, take_over=a.take_over))}
        elif a.growth_cmd in ("plan", "prompt"):
            result = growth_plan.plan(vault, limit=a.limit)
            if a.growth_cmd == "prompt":
                sys.stdout.buffer.write(growth.prompt(vault, result).encode("utf-8"))
                return
        elif a.growth_cmd == "review":
            result = growth_reviews.review(vault, a.key, a.outcome, target=a.target,
                                   reason=a.reason, manifest=a.manifest)
        elif a.growth_cmd == "checkpoint":
            result = growth_reviews.checkpoint(vault, growth_reviews.strict_json(
                Path(a.file).read_text(encoding="utf-8-sig")))
        else:
            result = _growth_run(vault, a)
        _emit(result)
        # 실행은 작업이 남아도(`incomplete`) 실패가 아니다 — 남은 것을 실패 코드로 내면
        # 운영체제 스케줄러에 매일 도는 실행이 매일 실패로 남는다. 하루 묶음은 대기(한도·잠금)를
        # 오류로 세지 않으므로 `ok`가 곧 판정이다 — 대기로 끝난 날의 포착 실패도 실패다.
        if (growth_ledger.run_failed(result) if a.growth_cmd == "run" and not (a.check or a.daily)
                else not result.get("ok", True)):
            sys.exit(1)
    except (write.WriteError, StaleEngineError, ValueError, OSError) as e:
        _refuse(getattr(e, "violations", [str(e)]))


def _unseal_review(vault: Vault, harness: str, entry: dict) -> tuple[dict, str | None]:
    """사용자가 확인할 판정과, 확인 중에도 같은 증거인지 가릴 지문. 원문은 출력하지 않는다."""
    from . import core, growth_ledger, worker_preflight
    rows = [] if "output" in entry else growth_ledger.ledger_records(vault)
    b = worker_preflight.rejudge_breach(vault, harness, rows)
    if not b or b["at"] is None or b["at"] != entry.get("at"):
        raise ValueError("Cannot identify the containment record. Run doctor again.")
    run = b["output"] or entry.get("output")
    path = None
    if run is not None or "output" in entry:
        path = core.resolve_within(vault.root, f"{run}/stdout.txt")
        if not isinstance(run, str) or not run or path != vault.root / run / "stdout.txt":
            raise ValueError("Invalid run path in the containment record")
    report = {"harness": harness, "at": b["at"], "tools": b["tools"], "basis": b["basis"],
              "stdout": str(path) if path else None, "violations": b["violations"]}
    return report, b.get("observed")


def _fork_unseal(vault: Vault, harness: str) -> None:
    """판정할 수 없는 과거 기록 하나만 사용자가 해제한다. 확인하는 동안의 새 기록은 잠금 안에서 거른다."""
    from . import worker_preflight
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Only the user can lift containment after reviewing the finding and confirming in "
                         "an interactive terminal.")
    entry = worker_preflight.containment_breach(vault, harness)
    if entry is None:
        raise ValueError(f"No containment record for {harness}")
    if (not isinstance(entry.get("reason"), str) or not isinstance(entry.get("tools"), list)
            or not all(isinstance(t, str) and t for t in entry["tools"])):
        raise ValueError("Containment record corrupt. Containment remains in effect.")
    report, digest = _unseal_review(vault, harness, entry)
    _emit(report)
    if report["basis"] == "clean":
        raise ValueError("The current finding allows containment to be lifted. Preview with doctor --repair --plan.")
    if report["basis"] not in ("legacy", "changed", "missing"):
        raise ValueError("The current engine also confirms the violation. Containment remains in effect.")
    _confirm(f"Cannot verify the original evidence. Unblock background reviews for {harness} on this device? [y/N] ")
    if ((report, digest) != _unseal_review(vault, harness, entry)
            or not worker_preflight.clear_containment_breach(vault, harness, report["at"], expected=entry)):
        raise ValueError("Evidence or containment record changed during confirmation. Containment remains active.")
    _emit({"ok": True, "containment_cleared": [harness]})


def _fork_cmd(vault: Vault, a) -> None:
    """`fork doctor`는 읽기 전용이고, `fork unseal`만 사용자가 확인한 기록을 지운다."""
    from . import response_growth
    try:
        if a.fork_cmd == "unseal":
            return _fork_unseal(vault, a.harness)
        reports = [response_growth.doctor(vault, h, a.session, a.transcript)
                   for h in ([a.harness] if a.harness else adapters.fork_names())]
    except (ValueError, OSError) as e:
        _refuse([str(e)])
    if a.json:
        return _emit(reports)
    lines = []
    for r in reports:
        v = r.pop("verdict")
        lines.append(f"{r.pop('harness')}: {v['mode']}" + (f" — {v['reason']}" if v["reason"] else ""))
        lines += [f"  {k}: " + (", ".join(f"{x}={y}" for x, y in val.items())
                                if isinstance(val, dict) else str(val)) for k, val in r.items()]
    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _developer_cmd(vault: Vault, a) -> None:
    from . import developer, review_feedback
    try:
        if a.action == "status":
            result = developer.status(vault)
        elif a.action in ("enable", "disable"):
            result = developer.configure(vault, a.action == "enable")
        elif a.action == "show":
            result = review_feedback.show(vault, a.harness, a.conversation)
        elif a.action == "report":
            result = review_feedback.report(vault, after=a.after, groups=a.group)
        elif a.action == "exclude":
            result = developer.exclude(vault, a.harness, a.conversation)
        elif a.action == "delete":
            result = developer.delete(vault)
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        _refuse(["Could not access local developer feedback. Check the chat selection and local files."])
    _emit(result)


def _display_cmd(vault: Vault, a) -> None:
    from . import display
    try:
        data = display.configure(vault, language=a.language, app=a.app, folder_tip=a.folder_tip)
    except (ValueError, OSError) as exc:
        _refuse([str(exc)])
    _emit({"language": data.get("language"), "mode": "fixed" if data.get("fixed") else "auto",
           "folder_tips": {app: {"mode": tip["mode"], "shown": display.show_tip(data, app)}
                           for app, tip in data.get("tips", {}).items()}})


def _doctor_cmd(vault: Vault, a) -> None:
    """기본 명령은 연결을 점검한다. `--migrate`와 `--repair`는 즉시 적용하며
    둘 중 하나에 `--plan`을 더한 경우에만 해당 계획을 쓰기 없이 출력한다."""
    from . import app_status, display, doctor
    if a.current_app and not a.apps:
        _refuse(["Use --current-app only with --apps."])
    if a.verify and not a.harness:
        _refuse(["Use doctor --verify only for connection checks with --harness <name>."])
    if a.plan and not (a.migrate or a.repair):
        _refuse(["Use --plan with --migrate or --repair."])
    if a.apps:
        result = doctor.apps(vault, a.current_app)
        language = display.preferences(vault).get("language") if a.apps == "auto" else a.apps
        rendered = app_status.text(result, language or "en")
        if a.json:
            _emit({**result, "text": rendered})
        else:
            sys.stdout.buffer.write(rendered.encode("utf-8"))
        return
    if a.repair and len(a.repair) != 1:
        _refuse(["Choose one repair mode. Specify --repair only once."])
    if a.health:
        from . import health_keys
        return _emit(health_keys.wire(doctor.health(vault, published_tools, migrations=a.health == "full")))
    if a.told:
        return _emit(doctor.told(vault, a.told))
    if a.migrate or a.vault or a.repair:
        try:
            rep, code = (doctor.migrate(vault, plan_only=a.plan) if a.migrate
                         else doctor.repair(vault, a.repair == ["unsourced"], plan_only=a.plan) if a.repair
                         else doctor.vault(vault, published_tools))
        except (write.WriteError, StaleEngineError, ValueError, OSError, RuntimeError) as e:
            rep, code = {"ok": False, "violations": getattr(e, "violations", None) or [str(e)]}, 1
        if a.json or "items" not in rep:
            _emit(rep)
        else:
            sys.stdout.buffer.write(doctor.vault_text(rep).encode("utf-8"))
            sys.stdout.buffer.flush()
        if code:
            sys.exit(code)
        return
    rep = doctor.report(vault, a.harness, verify=a.verify)
    if a.json:
        _emit(rep)
    else:
        sys.stdout.buffer.write(doctor.text(rep).encode("utf-8"))
        sys.stdout.buffer.flush()
    if not rep["ok"]:
        sys.exit(1)


def _organization_cmd(vault: Vault, a) -> None:
    from . import organization, review_runner
    try:
        review_runner.require_shared(vault)
        if a.organization_cmd == "review":
            data = _raw_stdin()
            if not isinstance(data, dict):
                raise ValueError("organization review needs a JSON object")
            result = organization.review(vault, **data)
        else:
            result = organization.plan(vault, a.scope, record=not a.preview)
            if result.get("key"):   # 훅은 규칙의 요지만 싣는다 — 전문은 작업 직전 여기서 읽는다
                result = {**result, "guidance": organization.guidance()}
        _emit(result)
    except (write.WriteError, StaleEngineError, ValueError, KeyError, TypeError, OSError) as exc:
        _refuse([str(exc)])


def _sm_cmd(vault: Vault, a) -> None:
    """`osk sm` — scope 기억. `show`는 SessionStart 훅이 부르는 자리다.

    **`show`의 기본 출력은 JSON이 아니라 전문 그대로다.** 훅은 이 값을 문맥에
    그대로 넣으므로, 감싸는 껍데기가 있으면 훅마다 벗기는 코드를 쓰게 된다.
    결속이 없으면 빈 출력이고 주입할 것도 없다 — 그것은 오류가 아니다."""
    if a.sm_cmd == "show":
        # 훅이 세션 시작마다 부르는 자리다. 결속이 아직 없는 새 저장소가
        # **첫 호출의 정상 상태**이므로, 거기서 위반 JSON을 내면 훅이 그것을
        # 문맥에 넣거나 종료코드를 보고 조용히 건너뛴다 — 둘 다 나쁘다.
        # 착지를 못 정하면 주입할 것이 없을 뿐이니 빈 출력으로 넘긴다.
        try:
            st = scope_memory.read(vault, a.session, a.space)
        except (write.WriteError, StaleEngineError) as e:
            if a.json:
                _refuse(e.violations, e.extra)
            return                      # 빈 stdout · 종료코드 0
        if a.json:
            _emit(st)
        else:
            sys.stdout.buffer.write(st["text"].encode("utf-8"))
            sys.stdout.buffer.flush()
        return
    try:
        _emit(scope_memory.replace(vault, a.session, _stdin_text(), a.expect_hash, a.space))
    except (write.WriteError, StaleEngineError) as e:
        _refuse(e.violations, e.extra)


def _routing_cmd(vault: Vault, a) -> None:
    """`osk routing` — 프로젝트 결속(Mechanism §6-2 6항). `show`는 집합·주된 scope(프로젝트를
    생략하면 검토 대상 전부), `bind`·`unbind`는 집합의 증감, `primary`는 주된 scope의 지정이다 —
    지정은 사용자나, 검토의 결정 묶음을 적용하는 실행기만 한다. `keep`은 결속 검토의 유지 판정이다."""
    from . import organization
    from .core import mutation_lock
    try:
        if a.routing_cmd == "show":
            _emit({"project": a.project, **write.bindings(vault, a.project)} if a.project
                  else {"audit": organization.bindings_audit(vault)})
            return
        if a.routing_cmd == "primary":
            # 사용자 전속 — 대화형 단말의 확인을 거친다(헌법 10조 1~2항). 검토의 결정 묶음은 이 길이
            # 아니라 `integration review`·`organization review`의 실행기가 적용한다.
            _confirm(f"Set `{a.scope}` as the primary scope for `{a.project}`? [y/N] ")
        if a.routing_cmd == "keep":
            # 조직 검토 작업이 없는 프로젝트의 유지 판정이 닿는 길이다. 조직 검토가 신호가 있는 scope만
            # 고르므로, 결속만 검토할 프로젝트에는 판정을 실을 작업이 없다.
            with mutation_lock(vault):
                organization.apply_binding_decisions(
                    vault, [{"project": a.project, "action": "keep", "reason": a.reason}])
            _emit({"ok": True, "project": a.project, **write.bindings(vault, a.project)})
            return
        with mutation_lock(vault):
            current = write.bindings(vault, a.project)
            if a.routing_cmd == "bind":
                if a.scope in current["scopes"]:
                    _emit({"ok": True, "project": a.project, **current, "note": "Already bound"})
                    return
                if a.scope not in placement.scope_names(vault):
                    raise write.WriteError("No such scope — binding unchanged",
                                           [f"`{a.scope}` is not a scope. Valid values for space: "
                                            f"{placement.space_list(vault)}"])
                row = write.bind_session(vault, a.project, a.scope, a.reason or "Binding added via CLI", primary=False)
            elif a.routing_cmd == "unbind":
                if a.scope not in current["scopes"]:
                    raise write.WriteError("This scope is not in the binding — nothing removed",
                                           [f"Binding for `{a.project}`: {current['scopes']}"])
                row = write.unbind_session(vault, a.project, a.scope, a.reason or "Binding removed via CLI")
            else:
                row = write.set_primary(vault, a.project, a.scope, a.reason or "Set by the user")
        _emit({"ok": True, "rid": row.get("rid"), "project": a.project, **write.bindings(vault, a.project)})
    except (write.WriteError, StaleEngineError, ValueError, OSError) as e:
        _refuse(getattr(e, "violations", [str(e)]))


def _roots_cmd(vault: Vault, a) -> None:
    """`osk roots` — 외부 루트(시행령 §2 8항 · Mechanism §1 6항). 등록과 해제는 사용자가 정하므로
    `show` 밖은 대화형 단말의 확인을 거친다. 선언·해제는 대장에 적혀 모든 기기로 가고, 위치는
    이 기기의 `.osk/roots.json`에만 적힌다."""
    from . import roots
    try:
        if a.roots_cmd == "show":
            _emit(roots.show(vault))
            return
        if a.roots_cmd == "declare":
            _confirm(f"Declare external root `{a.alias}`? Declaration goes to all devices [y/N] ")
            out = {"rid": roots.declare(vault, a.alias, a.note, a.origin)["rid"]}
        elif a.roots_cmd == "retire":
            _confirm(f"Retire external root `{a.alias}`? Evidence lines pointing to that root will be broken [y/N] ")
            out = {"rid": roots.retire(vault, a.alias, a.note)["rid"]}
        elif a.roots_cmd == "mount":
            _confirm(f"Set this device's path for `{a.alias}` to {a.path}? [y/N] ")
            out = {"location": roots.mount(vault, a.alias, a.path)}
        else:
            _confirm(f"Remove this device's path for `{a.alias}`? [y/N] ")
            roots.unmount(vault, a.alias)
            out = {}
        _emit({"ok": True, **out, **roots.show(vault)})
    except (ValueError, OSError) as e:
        _refuse([str(e)])


def _tidy_cmd(vault: Vault, a) -> None:
    """`osk tidy` — 정돈 (Mechanism §9-3). `list`는 미처분, `prompt`는 전용
    세션의 프롬프트(전문 그대로 — 붙여 넣는 값이다), `settle`은 처분 기록,
    `discard`는 경유 노드의 폐기(Workbench 계약 §3).

    settle은 에이전트가 부르는 **기계 경로**다 — 상주 스키마에 여유가 없어
    표면 도구로 두지 않았고, 대화형 확인을 걸면 훅이 지시한 첫 도구 호출에
    실을 수 없다. 권위 행위가 아니다(§6-2 2항의 넷이 아니다). discard는 노드를
    지우므로 사용자가 확인한 해시(`--confirm`)가 있어야 실행한다."""
    try:
        if a.tidy_cmd == "list":
            rows = evictions.unsettled(vault, a.scope)
            _emit({"status": evictions.status(vault), "items": [
                {"rid": r["rid"], "scope": r.get("scope"), "session": r.get("session"),
                 "at": r.get("at"), "age_days": evictions.age_days(r),
                 "text": r.get("text")} for r in rows]})
        elif a.tidy_cmd == "prompt":
            out = evictions.tidy_prompt(vault, a.scope, sys.executable, str(ENGINE))
            sys.stdout.buffer.write(out.encode("utf-8"))
            sys.stdout.buffer.flush()
        elif a.tidy_cmd == "discard":
            _emit(node_moves.discard_transit(vault, a.title, a.confirm))
        else:
            recs = evictions.settle_many(vault, a.of, a.outcome, a.target, a.reason)
            out = {"ok": True, "rid": recs[0]["rid"], "of": a.of,
                   "outcome": a.outcome, "target": recs[0].get("target")}
            if len(recs) > 1:
                out["records"] = [{"rid": r["rid"], "target": r.get("target")} for r in recs]
            _emit(out)
    except ValueError as e:
        sys.exit(f"[Aborted] {e}")


def _stdin_text() -> str:
    """본문은 **바이트로 읽어 UTF-8로 푼다** — 콘솔 인코딩을 타면 그 기기에서
    쓴 작업 기억만 다른 바이트가 되고, 상한도 해시도 어긋난다."""
    if sys.stdin.isatty():
        sys.exit("Pass the body to stdin through a hook or pipe.")
    try:
        return sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError as e:
        sys.exit(f"Failed to read from stdin — {e}")


def published_tools() -> list[dict]:
    """MCP 표면이 내놓는 도구 — 검증기의 표면 린트가 읽는다(`validate.run`). 서버 모듈은 검증하는 명령만
    쓰므로 부를 때 읽는다."""
    import mcp_server
    return mcp_server.published_tools()


def _validate_cmd(vault: Vault, a) -> None:
    validate.main(published_tools)


def _rechecks_cmd(vault: Vault, a) -> None:
    from . import rechecks
    items, pending = rechecks.candidates(vault)
    claims, _ = rechecks.claim_candidates(vault)
    _emit({"baseline_pending": pending, "count": len(items), "items": items,
           "claim_pending": claims, "close": rechecks.CLOSE})


def _validators_cmd(vault: Vault, a) -> None:
    # 기록이 없는 규칙은 위반이 0이면 엔진이 켠다. 그 뒤의 해제·재활성화는 사용자
    # 전속이다(시행령 §11 3항) — 표면(MCP)에는 없다.
    known = list(validate.RULES)
    rule = a.activate or a.deactivate
    if rule:
        if a.activate and a.deactivate:
            sys.exit("Aborted — --activate and --deactivate cannot be used together")
        if rule not in known:
            sys.exit(f"Unknown rule: {rule} — available rules: {', '.join(known)}")
        kind = "activate" if a.activate else "deactivate"
        cur = "Active" if validate.validator_active(vault, rule) else "Inactive"
        print(f"Rule {rule}: currently {cur}")
        if kind == "activate":
            _confirm(f"Activating {rule} includes violations in the validator verdict (Bylaws §11(2)). "
                     "Activate? [y/N] ")
        else:
            _confirm(f"Deactivating {rule} returns the same check to report-only mode, and it will not "
                     "reactivate automatically until you turn it back on. Deactivate this rule? [y/N] ")
        from .core import ledger_append
        rec = ledger_append(vault.validators, {
            "kind": kind, "rule": rule, "reason": a.reason})
        print("Entry recorded:", rec["rid"])
    else:
        for r in known:
            print(f"{r}: "
                  f"{'Active' if validate.validator_active(vault, r) else 'Inactive'}")


def _status_cmd(vault: Vault, a) -> None:
    """체계 현황. 읽히는 구획을 다 보인다 — 구획 하나가 깨져도 나머지를 낸다."""
    idx = graph.Index(vault)
    regions = approvals.protected_regions(vault)
    try:
        # 건너뛴 정돈은 보인다(§9-3 3항) — scope별 미처분·가장 오래된 나이
        ev = evictions.status(vault)
    except Exception as e:                  # 대장 손상은 현황을 막지 않는다
        ev = {"error": str(e)}
    try:
        from . import scope_memory
        recovery = scope_memory.recovery_status(vault)
    except Exception as e:
        recovery = {"error": str(e)}
    try:
        # 포착이 막힌 대화 — 훅은 막힌 사실을 한 번만 싣는다(§9-3 3항, #192)
        from . import conversation_state
        capture = conversation_state.blocked(vault)
    except Exception as e:
        capture = {"error": str(e)}
    try:
        # 판본과 마지막 릴리스 확인 — 네트워크에 닿지 않는다(`osk.update --check`)
        from . import update_check
        release = update_check.report(vault)
    except Exception as e:
        release = {"error": str(e)}
    gw = approvals.governance_warning(vault)
    print(json.dumps({
        "nodes": len(idx.nodes),
        "protected_regions": {r: approvals.state(vault, r) for r in regions},
        "delegations": [d["title"] for d in authority.enumerate_delegations(vault)
                        if d["effective"]],
        "evictions": ev,
        "scope_recovery": recovery,
        "capture_blocked": capture,
        "update": release,
        **({"warnings": [gw]} if gw else {}),
        "root": str(vault.root),
    }, ensure_ascii=False, indent=2))


def _search_cmd(vault: Vault, a) -> None:
    s = search.Searcher(vault)
    if a.cmd == "search-index":
        try:
            print(json.dumps(s.vectors.prepare(), ensure_ascii=False))
        except search_vectors.EmbeddingError as exc:
            raise SystemExit(str(exc)) from exc
        return
    rows = s.work_search(a.query, a.k) if a.cmd == "search"\
        else s.view_search(a.query, a.k)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def _check_cmd(vault: Vault, a) -> None:
    print(json.dumps(authority.check(vault, a.action), ensure_ascii=False, indent=2))


def _case_cmd(vault: Vault, a) -> None:
    """사건부 (헌법 제12조) — 목록·각하·입건·판결. 실행을 사용자의 지시로 보아 확인을 묻지 않는다 —
    에이전트도 실행한다(Mechanism §4 6항)."""
    from . import cases
    if a.case_cmd == "list":
        _emit(cases.listing(vault))
        return
    if a.case_cmd == "dismiss":
        act = lambda: cases.dismiss(vault, a.rid, a.reason)
    elif a.case_cmd == "docket":
        act = lambda: cases.docket(vault, a.rid)
    else:
        act = lambda: cases.adjudicate(vault, a.case_no, a.verdict, a.text)
    try:
        _emit(act())
    except (write.WriteError, StaleEngineError, OSError) as e:
        _refuse(getattr(e, "violations", None) or [str(e)], getattr(e, "extra", None))


def _protect_cmd(vault: Vault, a) -> None:
    st = approvals.state(vault, a.region)
    print(f"Protect region: {a.region}\nCurrent status: {st}")
    _confirm("The working copy at this point will become the initial approved snapshot. Protect this region? [y/N] ")
    rec = approval_acts.protect(vault, a.region, a.reason)
    print("Protection recorded:", rec["rid"], "| Approved snapshot:", rec["accepted"])


def _unprotect_cmd(vault: Vault, a) -> None:
    _confirm(f"Unprotect {a.region}? (Only in clean state) [y/N] ")
    rec = approval_acts.unprotect(vault, a.region, a.reason)
    print("Removal of protection recorded:", rec["rid"])


def _approve_cmd(vault: Vault, a) -> None:
    st = approvals.state(vault, a.region)
    if st == "stale":
        # 봉합 승인 — 승인 기록이 갈렸다(다기기 병합). 사용자가 갈래를 보고
        # 현재 작업본을 새 승인본으로 삼는다(Mechanism §3 5항).
        forks = approvals.divergence(vault, a.region)
        work = region_tree.working_tree_hash(vault, a.region)
        if not forks or work is None:
            raise ValueError("Cannot identify the approval branches or determine the state of the working "
                             "copy — no branches joined")
        print(f"The region is stale — its approval history has split into {len(forks)} branches.")
        for f in forks:
            print(f"  Approval branch {f.get('rid')} {f.get('kind')} base={f.get('base')} accepted="
                  f"{f.get('accepted')} at={f.get('at')}")
            if f.get("kind") == "unprotect":
                print("  Branch where protection was removed — diff between the last approved snapshot "
                      "before removal and the current working copy:")
            _print_changeset(vault, a.region, record=f, expect_work=work)
        print(f"Current working copy: {work}")
        _confirm("Accept this working copy as the new approved snapshot and join the approval branches? [y/N] ")
        # 검토한 갈래 집합을 프롬프트 **전에** 고정해 넘긴다 — 프롬프트
        # 사이 동기화로 새 갈래가 오면 봉합이 거부된다(본 적 없는 갈래를
        # 함께 봉합하지 않는다).
        rec = approval_acts.approve(vault, a.region, None, expect_work=work,
                                reason=a.reason or "Join approval branches",
                                seal_heads=[f["rid"] for f in forks])
        print("Approval recorded for joining the branches:", rec["rid"], "| New approved snapshot:", rec["accepted"])
        return
    if st != "pending":
        sys.exit(f"No changeset to approve — status: {st}")
    # 양측 CAS의 두 예상값을 확인 프롬프트 **전에** 고정한다 — 프롬프트
    # 사이에 작업본이 바뀌면 approve가 거부한다(검토한 것만 승인).
    base = approvals.approved_hash(vault, a.region)
    work = region_tree.working_tree_hash(vault, a.region)
    print(f"Approval target: {a.region}\nApproved snapshot → working copy: {base} → {work}")
    _print_changeset(vault, a.region, expect_work=work)
    _confirm("Accept this changeset as the approved snapshot? [y/N] ")
    rec = approval_acts.approve(vault, a.region, base, expect_work=work, reason=a.reason)
    print("Approval recorded:", rec["rid"], "| New approved snapshot:", rec["accepted"])


def _recover_revert_cmd(vault: Vault, region: str) -> None:
    review = provenance.recovery_review(vault, region)
    plan = review["plan"]
    print(f"Interrupted revert for {region} — approval record at the time: {plan['prior']}")
    print(f"Before restore: {plan.get('before_tree')} → Target: {plan['target_tree']} / Current: {review['work']}")
    for branch in review["branches"]:
        print(f"Approval record {branch['rid']} {branch['kind']} {branch.get('accepted') or branch.get('base')}")
        _print_changeset(vault, region, record=branch, expect_work=review["work"])
    for eid, nid in plan["targets"].items():
        print(f"  {'Cancel' if eid in review['targets'] else 'No changes'}  {eid}  Node {nid}")
        for source in review["events"].get(eid, {}).get("sources", []):
            print(f"    {source['ref']!r}  {source['hash']!r}")
    _confirm("Finish revert recovery by confirming the provenance actions above, leaving files and approval "
             "records unchanged? [y/N] ")
    provenance.recover_revert(vault, region, review)
    print("Revert recovery complete. Review any remaining changesets or approval branches separately.")


def _revert_cmd(vault: Vault, a) -> None:
    if a.recover:
        return _recover_revert_cmd(vault, a.region)
    st = approvals.state(vault, a.region)
    if st != "pending":
        sys.exit(f"No changeset to revert — status: {st}")
    # 반려도 파괴적이므로 승인과 **같은 결속**을 쓴다 — 버릴 변경집합
    # (승인본→작업본)을 프롬프트 **전에** 고정한다. 프롬프트 사이에
    # 에이전트가 더 쓴 변경이 '사용자가 승인한 반려'에 묶여 사라지지 않게.
    base = approvals.approved_hash(vault, a.region)
    work = region_tree.working_tree_hash(vault, a.region)
    print(f"Revert target: {a.region} — the working copy will be restored to the approved snapshot")
    print(f"Changeset to discard (working copy → approved snapshot): {work} → {base}")
    _print_changeset(vault, a.region, expect_work=work)
    _confirm("Discard the agent's changes and revert to the approved snapshot? [y/N] ")
    rec = approval_acts.revert(vault, a.region, base, expect_work=work, reason=a.reason)
    print("Revert recorded:", rec["rid"], "| Reverted to approved snapshot:", rec["base"])


def _store_reconcile_cmd(vault: Vault, a) -> None:
    # EOL 이행의 저장소 몫. `-text`를 얻은 구획은 어느 쪽을 무조건 택해도
    # 틀린다(작업 트리를 stage하면 옳던 blob이 깨지고, 통째로 빼면 깨진
    # blob이 작업 트리를 덮는다) — 내용 주소에는 파일 이름이라는 심판이
    # 있으므로 그것으로 가른다.
    import subprocess as _sp
    _root = str(vault.root)

    def _index_bytes(rel):
        r = _sp.run(["git", "-C", _root, "cat-file", "blob", ":" + rel],
                    capture_output=True)
        return r.stdout if r.returncode == 0 else None

    def _apply(kind, rel):
        if kind == "stage":
            _sp.run(["git", "-C", _root, "add", "--", rel], check=True)
        else:
            _sp.run(["git", "-C", _root, "checkout", "--", rel], check=True)

    res = region_tree.reconcile_store(vault,
        _index_bytes, _apply if a.apply else None)
    print(f"Objects checked: {res['checked']} — index repairs: {len(res['stage'])}, working tree repairs: "
          f"{len(res['restore'])}, undetermined: {len(res['broken'])}")
    for rel in res["broken"][:20]:
        print("  Undetermined (neither copy matches the digest in the filename):", rel)
    if not res["ok"]:
        sys.exit("Aborted — for at least one object, neither copy matches the digest in the filename. There "
                 "was no reliable way to choose a copy, so nothing was changed. To recover an approved "
                 "snapshot that references such an object, unprotect the region and then protect it again.")
    if not a.apply:
        print("Inspection only — rerun with --apply to make changes")
    elif res["stage"] or res["restore"]:
        print("Migration complete. The next commit will include the index changes.")


# 명령마다 하는 일. `update`·`release`는 여기 없다 — 파서 앞에서 위임된다(`cli_parser.DELEGATED`).
_COMMANDS = {
    "validate": _validate_cmd, "rechecks": _rechecks_cmd, "validators": _validators_cmd, "status": _status_cmd,
    "search": _search_cmd, "view": _search_cmd, "search-index": _search_cmd, "check": _check_cmd,
    "rename": _rename_cmd,
    "integration": _integration_cmd, "developer": _developer_cmd, "growth": _growth_cmd, "organization": _organization_cmd,
    "display": _display_cmd, "fork": _fork_cmd, "doctor": _doctor_cmd, "sm": _sm_cmd,
    "routing": _routing_cmd, "roots": _roots_cmd,
    "tidy": _tidy_cmd,
    "protect": _protect_cmd, "unprotect": _unprotect_cmd, "approve": _approve_cmd, "revert": _revert_cmd,
    "case": _case_cmd,
    "store-reconcile": _store_reconcile_cmd,
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    # 위임 명령은 파서에 넣기 전에 가른다. `argparse.REMAINDER`로 받으면 잔여의
    # 첫 토큰이 `-`로 시작할 때 상위 파서가 그것을 자기 옵션으로 먼저 해석해
    # `osk update --apply`가 "unrecognized arguments: --apply"로 죽는다(실측).
    # 위임의 계약은 "해석하지 않고 넘긴다"이므로, 해석하는 자리를 아예 지난다 —
    # `--help`도 그대로 넘어가 위임 대상 자신의 사용법이 나온다.
    if argv and argv[0] in cli_parser.DELEGATED:
        rest = argv[1:]
        if argv[0] == "update":
            from . import update as _u
            return _u.main(rest)
        from . import release as _r
        return _r.main(rest)

    ap = cli_parser.build_parser()
    a = ap.parse_args(argv)
    vault = Vault.open()
    command = _COMMANDS.get(a.cmd)
    return command(vault, a) if command else None


if __name__ == "__main__":
    main()
