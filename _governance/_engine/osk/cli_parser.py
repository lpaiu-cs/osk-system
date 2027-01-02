"""osk.cli_parser — 명령의 문법.

무엇을 칠 수 있는지가 여기 있고, 그것이 하는 일은 `cli`에 있다. 검증기가 운용 안내문의 CLI 표를 이 파서와
대조하므로(`validate.cli_commands`) 명령의 실행보다 아래에 둔다."""
from __future__ import annotations
import argparse
from . import app_selection, case_state, evictions
from . import harness as adapters


# `osk <이름> …`의 인자를 **파싱하지 않고 그대로** 넘기는 위임 명령.
DELEGATED = {"update": "Update to an upstream release (delegates to osk.update)",
             "release": "[Upstream only] Declare an official release (delegates to osk.release)"}


# 하위 명령을 가진 명령은 제 함수에 문법을 둔다. 받는 것은 `osk`의 하위 명령 자리(`sub`)다.

def _integration(sub) -> None:
    p = sub.add_parser("integration", help="Manage capture and pending integration for each conversation, separately from shared scope memory")
    ins = p.add_subparsers(dest="integration_cmd", required=True)
    for name in ("list", "catchup"):
        q = ins.add_parser(name)
        q.add_argument("--limit", type=int, default=20)
    for name in ("capture", "status", "prompt", "review", "reopen"):
        q = ins.add_parser(name, help="If you correct a stored or cited round, reopen every review that read it"
                           if name == "reopen" else None)
        q.add_argument("--harness", choices=adapters.NAMES, required=True)
        q.add_argument("--conversation", required=True, help="Conversation ID assigned by the harness")
        if name == "capture":
            q.add_argument("--transcript", required=True)
            q.add_argument("--session", required=True, help="Project key — determined by the hook from the working folder (not the conversation ID)")
            q.add_argument("--space", default=None)
        if name == "review":
            q.add_argument("--feedback-id", help="Review window supplied by the developer edition")
        if name == "reopen":
            q.add_argument("--ref", action="append", required=True, help="Coordinate of a stored or cited round you corrected (repeatable)")
            q.add_argument("--reason", required=True, help="Reason for correction")


def _developer(sub) -> None:
    p = sub.add_parser("developer", help="Manage this device's optional OSK review feedback")
    actions = p.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="Show the local edition and retention policy")
    actions.add_parser("enable", help="Assess only chats started after enabling")
    actions.add_parser("disable", help="Stop collecting and showing developer feedback")
    actions.add_parser("delete", help="Delete all local feedback and start a new collection window if enabled")
    report = actions.add_parser("report", help="Summarize local evidence for the next OSK improvements")
    selection = report.add_mutually_exclusive_group()
    selection.add_argument("--after", metavar="REF", help="Continue after the last feedback reference on a page")
    selection.add_argument("--group", nargs="+", action="append", metavar="REF",
                           help="Count distinct chats and reviews for a finding. Repeat for more findings")
    for action in ("show", "exclude"):
        q = actions.add_parser(action, help="View local reviews" if action == "show"
                               else "Delete and exclude one chat from developer feedback")
        q.add_argument("--harness", choices=adapters.NAMES, required=action == "exclude")
        q.add_argument("--conversation", required=action == "exclude")


def _organization(sub) -> None:
    p = sub.add_parser("organization", help="Select and validate tasks for tidying Scope references and hubs")
    osub = p.add_subparsers(dest="organization_cmd", required=True)
    q = osub.add_parser("plan")
    q.add_argument("--scope", required=True)
    q.add_argument("--preview", action="store_true")
    osub.add_parser("review")


def _growth(sub) -> None:
    p = sub.add_parser("growth", help="Compare, review, and run a limited set of tasks from Scope to Domain")
    gs = p.add_subparsers(dest="growth_cmd", required=True)
    q = gs.add_parser("status", help="Read-only growth status and evidence by time range — no review, recovery, or model execution")
    q.add_argument("--since", help="Start of the history range, inclusive (ISO timestamp, time zone required)")
    q.add_argument("--until", help="End of the history range, exclusive (ISO timestamp, time zone required, default: now)")
    q.add_argument("--preflight", action="store_true", help="Also use fork doctor to check the CLI and subscription authentication (no inference)")
    q = gs.add_parser("handoff", help="Designate the first shared reviewer or transfer it between checkouts")
    action = q.add_mutually_exclusive_group(required=True)
    action.add_argument("--initial", action="store_true", help="Designate this checkout for an existing unassigned vault")
    action.add_argument("--take-over", action="store_true",
                        help=("Designate this checkout without a transfer. Only after the user confirms that the "
                              "current owner is lost, or which of two designated checkouts to keep"))
    action.add_argument("--to", metavar="RUNNER_ID", help="Relinquish shared reviews to this checkout ID")
    action.add_argument("--from", dest="source", metavar="FILE", help="Accept a transfer after syncing")
    q.add_argument("--out", metavar="FILE", help="New private transfer file outside this vault")
    for name in ("plan", "prompt", "run"):
        q = gs.add_parser(name)
        q.add_argument("--limit", type=int, default=3)
        if name == "run":
            q.add_argument("--command-file", required=True, action="append",
                           help=("JSON file containing the agent's argv array — with --daily, provide one "
                                 "file per provider (Codex and the Claude fallback)"))
            q.add_argument("--timeout", type=int, default=600)
            q.add_argument("--daily", action="store_true",
                           help=("Run daily in batches, adjusting for weekly limits and checking the limits "
                                 "for each batch (ignores --limit and --timeout)"))
            q.add_argument("--due", metavar="HH:MM",
                           help=("With --daily, run only if no scheduled run has completed since the last "
                                 "scheduled time (macOS login catch-up)."))
            q.add_argument("--backlog", action="store_true",
                           help=("With --daily, process the conversation review backlog in Scope batches "
                                 "only, until the queue is empty. No daily cap or wall-clock time limit "
                                 "applies. Each provider pauses when its weekly usage reaches 0.9 of its "
                                 "quota."))
            q.add_argument("--check", action="store_true", help="Check only the executable (no model run, capture, or ledger write)")
            q.add_argument("--invocation", choices=("manual", "user_request", "scheduled", "unknown"),
                           default="unknown", help="Specify what triggered the run (no inference if omitted)")
    q = gs.add_parser("review")
    q.add_argument("key")
    q.add_argument("outcome", choices=("preserved", "no_value", "deferred"))
    q.add_argument("--target", default=None)
    q.add_argument("--reason", required=True)
    q.add_argument("--manifest", required=True, help="Plan rid pinned before execution")
    q = gs.add_parser("checkpoint", help="Immediately record an explicit review for each completed task")
    q.add_argument("--file", required=True, help="UTF-8 osk_reviews JSON file")


def _fork(sub) -> None:
    p = sub.add_parser("fork", help="Check subscription fork readiness and lift blocks")
    fs = p.add_subparsers(dest="fork_cmd", required=True)
    q = fs.add_parser("doctor", help="Show the route() decision and rationale without changing state or configuration")
    q.add_argument("--harness", choices=adapters.fork_names(), default=None, help="Default: all")
    q.add_argument("--session", default=None, help="Conversation ID assigned by the harness")
    q.add_argument("--transcript", default=None, help="Transcript path (default: use the same lookup method as the hook)")
    q.add_argument("--json", action="store_true")
    q = fs.add_parser("unseal", help="Let the user lift containment in an interactive terminal when run evidence cannot be verified.")
    q.add_argument("--harness", choices=adapters.fork_names(), required=True)


def _doctor(sub) -> None:
    p = sub.add_parser("doctor", allow_abbrev=False,
                       help="Check connections and vault status. Use --plan to preview migrations or repairs.")
    p.add_argument("--json", action="store_true")
    p.add_argument("--current-app", choices=app_selection.NAMES,
                   help="Mark the app hosting this chat in --apps. Does not change any verdict.")
    p.add_argument("--verify", action="store_true",
                   help=("Succeed only if the host selected by --harness verifies hooks, MCP and capture for "
                         "one turn in a new conversation."))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apps", nargs="?", const="auto", choices=("auto", "en", "ko"),
                      help="Show one connection and tracking status per app on this device.")
    mode.add_argument("--harness", choices=adapters.NAMES, help="Check one app's connection. Default: all")
    mode.add_argument("--vault", action="store_true",
                      help=("Check vault contents instead of the harness connection — pending migrations, "
                            "validator violations, unfinished work from periodic reviews, and the conversation "
                            "review backlog"))
    mode.add_argument("--migrate", action="store_true",
                      help="Apply pending migrations now and log the changes.")
    mode.add_argument("--repair", action="append", nargs="?", const="mechanical", choices=("mechanical", "unsourced"),
                      help=("Repair observation sections now. Mechanical repair also lifts reverified false "
                            "containment alerts. Only unsourced moves unverifiable lines into the body "
                            "and removes their status as evidence."))
    mode.add_argument("--told", metavar="TOKEN",
                      help=("Record delivery of a failed check notice. On hosts without a user display, pass the "
                            "exact token from the notice. Each session prompts you until delivery is recorded."))
    mode.add_argument("--health", nargs="?", const="full", choices=("full", "checks"),
                      help=("Report all validator violations and remaining migration counts as JSON for "
                            "before-and-after checks by `osk.update`. `checks` skips migration counts."))
    p.add_argument("--plan", action="store_true",
                   help="Preview --migrate or --repair in JSON without writing any files.")


def _sm(sub) -> None:
    # `wm`도 기계 경로다 — SessionStart 훅이 `show`를 불러 전문을 주입한다.
    p = sub.add_parser("sm", help="Manage scope memory for hooks")
    ws = p.add_subparsers(dest="sm_cmd", required=True)
    q = ws.add_parser("show", help="Print the full text — the hook inserts it verbatim into the context")
    q.add_argument("--session", required=True, help="Project key (set by the hook from the working folder)")
    q.add_argument("--space", default=None)
    q.add_argument("--json", action="store_true", help="Print the entire state as JSON")
    q = ws.add_parser("write", help="Replace the entire body with text from stdin")
    q.add_argument("--session", required=True, help="Project key (set by the hook from the working folder)")
    q.add_argument("--expect-hash", dest="expect_hash", default=None)
    q.add_argument("--space", default=None)


def _routing(sub) -> None:
    p = sub.add_parser("routing", help="Manage project bindings — the set of bound scopes and the primary scope (Mechanism §6-2(6))")
    rt = p.add_subparsers(dest="routing_cmd", required=True)
    q = rt.add_parser("show", help=("Show a project's bound scopes and primary scope — omit the project to list all projects due for "
                                    "review"))
    q.add_argument("--project", default=None, help="Project key (set by the hook from the working folder)")
    for name, helptext in (("bind", "Add a scope to the binding without setting a primary scope"),
                           ("unbind", "Remove a scope from the binding"),
                           ("primary", "[user-only] Set the primary scope for the project's own activity")):
        q = rt.add_parser(name, help=helptext)
        q.add_argument("--project", required=True, help="Project key")
        q.add_argument("--scope", required=True, help="Name of the scope")
        q.add_argument("--reason", default="")
    q = rt.add_parser("keep", help="Keep the current binding and record it as the most recently reviewed binding")
    q.add_argument("--project", required=True, help="Project key")
    q.add_argument("--reason", required=True)


def _tidy(sub) -> None:
    # `tidy`도 기계 경로다 — 훅이 지시한 처분을 에이전트가 `settle`로 적는다.
    p = sub.add_parser("tidy", help="Tidy — evicted items pending disposition (Mechanism §9-3)")
    ts = p.add_subparsers(dest="tidy_cmd", required=True)
    q = ts.add_parser("list", help="List pending evict entries and their status by scope")
    q.add_argument("--scope", default=None)
    q = ts.add_parser("prompt", help="Generate a prompt for a dedicated tidy session — paste it into a new session")
    q.add_argument("--scope", default=None, help="Default: the scope with the oldest pending item")
    q = ts.add_parser("settle", help="Record a disposition — distill the item into a node, merge it into an existing node, or discard it")
    q.add_argument("of", help="rid of the evict entry to settle")
    q.add_argument("outcome", choices=evictions.OUTCOMES)
    q.add_argument("--target", action="append", default=None,
                   help="Node title (omit when discarding, repeat for multiple nodes)")
    q.add_argument("--reason", default=None, help="Rationale for the disposition")
    q = ts.add_parser("discard", help="Discard a transit node only after the user confirms and only if it has no incoming references")
    q.add_argument("title", help="Title of the Workbench transit node")
    q.add_argument("--confirm", default=None, help="Hash of the confirmed revision (omit to print the plan without applying it)")


def _roots(sub) -> None:
    p = sub.add_parser("roots", help=("Manage external roots — declarations apply to all devices, paths only to this device (Mechanism "
                                      "§1(6))"))
    ro = p.add_subparsers(dest="roots_cmd", required=True)
    ro.add_parser("show", help="Show each alias's declaration status and path on this device")
    q = ro.add_parser("declare", help="[user-only] Declare an alias — declaring it again updates its description and source")
    q.add_argument("alias")
    q.add_argument("--note", required=True, help="Description")
    q.add_argument("--origin", default=None, help="Address of the shared source")
    q = ro.add_parser("retire", help="[user-only] Retire an alias")
    q.add_argument("alias")
    q.add_argument("--note", default="", help="Reason for retiring the alias")
    q = ro.add_parser("mount", help="[user-only] Set the path on this device")
    q.add_argument("alias")
    q.add_argument("path")
    q = ro.add_parser("unmount", help="[user-only] Remove the path on this device")
    q.add_argument("alias")


def _case(sub) -> None:
    p = sub.add_parser("case", help="Case ledger — dismiss or docket conflict candidates and issue verdicts (Constitution Art. 12)")
    cs = p.add_subparsers(dest="case_cmd", required=True)
    cs.add_parser("list", help=("List candidates awaiting deliberation, open cases, conflicting dispositions and commands to resume "
                                "application."))
    q = cs.add_parser("dismiss", help="Dismiss a conflict candidate")
    q.add_argument("rid", help="Candidate rid or unique prefix")
    q.add_argument("--reason", default="")
    q = cs.add_parser("docket", help="Docket a conflict candidate, assign a case number, create the case file and mark the parties.")
    q.add_argument("rid", help="Candidate rid or unique prefix")
    q = cs.add_parser("adjudicate", help="Adjudicate a case and apply the verdict to the parties (dismissed, revise or \"both stand\").")
    q.add_argument("case_no", help="CASE-<year>-<sequence>")
    q.add_argument("verdict", metavar='{dismissed,revise,"both stand"}',
                   choices=(*case_state.VERDICT_ALIASES, *case_state.VERDICT_ALIASES.values()))
    q.add_argument("--text", default="", help="Verdict text. For revise, describe what changed.")


_HELP_EPILOG = ("Command tiers:\n  Everyday commands:        doctor, display, status, search, view, search-index, validate, "
                "rechecks, rename, update\n  Protection & governance:  protect, unprotect, approve, revert, case, "
                "validators, roots, routing, check\n  Workflow & automation:    tidy, growth, organization, "
                "integration, fork, sm, developer\n  Migration & maintenance:  doctor --migrate, store-reconcile, release\n")


def build_parser() -> argparse.ArgumentParser:
    """`osk`의 명령 정본 — 파서 구성만 떼어 둔다. 명령을 더하는 순서가 `osk --help`의 순서다.

    검증기가 안내문(`public-docs/SETUP.md`)의 CLI 표를 이것과 대조한다. 구판은
    소스 문자열을 정규식으로 훑었는데, 정의 형태가 조금만 달라도 조용히
    빠졌다 — `DELEGATED`의 두 항목은 들여쓰기가 달라 **하나도 걸리지
    않았다**(실측). 명령이 무엇인지 아는 것은 파서이므로 파서에게 묻는다.
    """
    ap = argparse.ArgumentParser(
        prog="osk",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="Run the full validator suite")
    sub.add_parser("status", help="System status")
    sub.add_parser("rechecks", help="All evidence recheck candidates (Bylaws §7(2))")
    p = sub.add_parser("search", help="Find knowledge for the current task")
    p.add_argument("query"); p.add_argument("-k", type=int, default=8)
    p = sub.add_parser("view", help="Find knowledge to show the user")
    p.add_argument("query"); p.add_argument("-k", type=int, default=8)
    sub.add_parser("search-index", help="Prepare or update the local bge-m3 search index")
    p = sub.add_parser("check", help="Check authority before acting")
    p.add_argument("action")
    p = sub.add_parser("rename", help=("Rename a node — change its title and filename within the same cluster and automatically update "
                                       "incoming links"))
    p.add_argument("old_title", help="Existing node title, or id if multiple nodes have the same title")
    p.add_argument("new_title", help="New node title")
    _integration(sub)
    _developer(sub)
    _organization(sub)
    _growth(sub)
    _fork(sub)

    _doctor(sub)
    p = sub.add_parser("display", help="Show or set local OSK notice preferences")
    p.add_argument("--language", choices=("auto", "en", "ko"))
    p.add_argument("--app", choices=[app for app in app_selection.NAMES if app != "codex"])
    p.add_argument("--folder-tip", choices=("auto", "on", "off"))
    _sm(sub)
    _routing(sub)
    _tidy(sub)

    p = sub.add_parser("validators",
                       help=("Show validator activation status — deactivation and reactivation are "
                             "[user-only] (Mechanism §6-1)"))
    p.add_argument("--activate", metavar="RULE")
    p.add_argument("--deactivate", metavar="RULE")
    p.add_argument("--reason", default="")
    _roots(sub)
    p = sub.add_parser("protect", help="[user-only] Protect a region")
    p.add_argument("region"); p.add_argument("--reason", default="")
    p = sub.add_parser("unprotect", help="[user-only] Unprotect a region")
    p.add_argument("region"); p.add_argument("--reason", default="")
    p = sub.add_parser("approve", help="[user-only] Approve a changeset")
    p.add_argument("region"); p.add_argument("--reason", default="")
    p = sub.add_parser("revert", help="[user-only] Revert a changeset (restore the original state)")
    p.add_argument("region"); p.add_argument("--reason", default="")
    p.add_argument("--recover", action="store_true", help="Review only provenance revocations if approval records changed during a revert.")
    _case(sub)
    p = sub.add_parser("store-reconcile",
                       help="Inspect and migrate the content-addressed store by filename")
    p.add_argument("--apply", action="store_true",
                   help="Apply the fixes needed to reconcile the index and working tree")
    for name, helptext in DELEGATED.items():     # `osk --help` 목록에만 쓰인다
        sub.add_parser(name, help=helptext)      # — 실제 파싱은 위에서 지났다
    return ap
