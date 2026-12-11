"""Pure argparse construction and post-parse argument validation for Harness CLI.

Kept free of repository lookup and controlplane execution so argument validation
runs deterministically before any filesystem/repository discovery side effects.
"""

from __future__ import annotations

import argparse
import difflib
import re
from pathlib import Path

VALID_EVIDENCE_TYPES = (
    "build",
    "contract_test",
    "custom",
    "integration_test",
    "lint",
    "review",
    "security",
    "typecheck",
    "unit_test",
)
REPORTED_TRIGGERS = (
    "SYMBOL_UNRESOLVED",
    "REQUIREMENT_UNMAPPED",
    "CROSS_MODULE_DEPENDENCY",
    "API_OR_CONFIG_CHANGE",
    "INSUFFICIENT_CONTEXT",
)
_INTERFACE_KINDS = ("http", "rpc", "event", "sdk", "plugin", "cli", "service")
_AUTHORIZE_ACTIONS = (
    "commit",
    "push",
    "create-mr",
    "ready-mr",
    "merge",
    "deploy",
    "revoke-commit",
    "revoke-push",
    "revoke-create-mr",
    "revoke-ready-mr",
    "revoke-merge",
    "revoke-deploy",
)
_TASK_DIMENSIONS = (
    "scope",
    "contract",
    "data",
    "authorization",
    "security",
    "concurrency",
    "deployment",
)


def _best_flag_suggestion(option: str, candidates) -> str | None:
    matches = difflib.get_close_matches(option, candidates, n=2, cutoff=0.8)
    if not matches:
        return None
    if len(matches) == 2 and (
        difflib.SequenceMatcher(None, matches[0], option).ratio()
        == difflib.SequenceMatcher(None, matches[1], option).ratio()
    ):
        return None
    return matches[0]


class HarnessArgumentParser(argparse.ArgumentParser):
    """Suggest near matches without changing parsing or command execution."""

    def parse_known_args(self, args=None, namespace=None):
        parsed, extras = super().parse_known_args(args, namespace)
        self._unknown_args = extras
        self._hint_options = self._option_string_actions
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):
                selected = action.choices.get(getattr(parsed, action.dest, None))
                if selected is not None:
                    self._hint_options = selected._hint_options
        return parsed, extras

    def _suggest_unknown_flag(self) -> str | None:
        for argument in self._unknown_args:
            if argument == "--":
                break
            if not argument.startswith("--"):
                continue
            suggestion = _best_flag_suggestion(
                argument.split("=", 1)[0], self._hint_options
            )
            if suggestion is not None:
                return suggestion
        return None

    def error(self, message: str) -> None:
        match = re.fullmatch(
            r"argument [^:]+: invalid choice: '([^']+)' \(choose from (.+)\)",
            message,
        )
        if match:
            unknown, raw_choices = match.groups()
            choices = re.findall(r"'([^']+)'", raw_choices)
            if suggestion := difflib.get_close_matches(
                unknown, choices, n=1, cutoff=0.6
            ):
                message += f"\nDid you mean: {suggestion[0]}?"
        elif message.startswith("unrecognized arguments:"):
            if suggestion := self._suggest_unknown_flag():
                message += f"\nDid you mean: {suggestion}?"
        super().error(message)


def parse_evidence_plan_args(
    argv: list[str],
    *,
    parser_cls: type[argparse.ArgumentParser] = HarnessArgumentParser,
) -> argparse.Namespace:
    diagnostic = parser_cls(prog="harness evidence plan")
    diagnostic.add_argument("--json", dest="json_output", action="store_true")
    diagnostic.add_argument(
        "--preflight",
        action="store_true",
        help="explicit v2 JSON diagnosis, not execution authority",
    )
    diagnostic.add_argument(
        "--command",
        action="append",
        default=[],
        help="literal proposed command; never executed",
    )
    diagnostic.add_argument(
        "--skills-package",
        action="append",
        default=[],
        type=Path,
        help="explicit absolute skills package.json",
    )
    diagnostic.add_argument(
        "--probe-launcher",
        action="append",
        default=[],
        type=Path,
        help="UNSAFE: one unsandboxed local --help execution with inherited environment/cwd",
    )
    options = diagnostic.parse_args(argv)
    new_inputs = bool(
        options.command or options.skills_package or options.probe_launcher
    )
    if new_inputs and not options.preflight:
        diagnostic.error("new preflight inputs require --preflight --json")
    if options.preflight and not options.json_output:
        diagnostic.error("--preflight requires --json")
    for values in (options.skills_package, options.probe_launcher):
        if len(values) > 1:
            diagnostic.error(
                "skills-package and probe-launcher may each appear only once"
            )
        if any(not path.is_absolute() or "\x00" in str(path) for path in values):
            diagnostic.error(
                "preflight tool paths must be absolute and contain no NUL"
            )
    if any(not command.strip() for command in options.command):
        diagnostic.error("preflight commands must not be empty")
    return options


def normalize_legacy_evidence_argv(argv: list[str]) -> tuple[list[str], bool]:
    normalized = list(argv)
    legacy_evidence = bool(
        normalized
        and normalized[0] == "evidence"
        and (len(normalized) == 1 or normalized[1] not in {"run", "attach"})
    )
    if (
        len(normalized) > 1
        and normalized[0] == "evidence"
        and normalized[1] in {"run", "attach"}
    ):
        mode = normalized.pop(1)
        if mode == "attach":
            normalized.insert(1, "--attach")
    return normalized, legacy_evidence


def _add_storage_and_core_subparsers(sub) -> None:
    sub.add_parser("init", help="initialize .harness/ at the git repo root")
    storage = sub.add_parser(
        "storage", help="inspect, explicitly migrate, or preview storage; no deletion"
    )
    storage_sub = storage.add_subparsers(dest="storage_command", required=True)
    storage_inspect = storage_sub.add_parser("inspect")
    storage_inspect.add_argument("--json", action="store_true")
    storage_migrate = storage_sub.add_parser("migrate")
    storage_migrate.add_argument("--kind", choices=("ACTIVATE", "M1", "M2"))
    migration_mode = storage_migrate.add_mutually_exclusive_group()
    migration_mode.add_argument("--dry-run", action="store_true")
    migration_mode.add_argument("--apply", dest="storage_apply", action="store_true")
    storage_migrate.add_argument(
        "--file",
        dest="storage_file",
        help="JSON request for preview, exact JSON plan for apply",
    )
    storage_migrate.add_argument("--decision", dest="storage_decision")
    storage_migrate.add_argument(
        "--maintenance-file",
        help="explicit participant declaration JSON; apply only",
    )
    storage_migrate.add_argument("--json", action="store_true")
    storage_prune = storage_sub.add_parser(
        "prune", help="read-only experiment classification; no deletion"
    )
    storage_prune.add_argument("--dry-run", action="store_true")
    storage_prune.add_argument("--json", action="store_true")
    storage_recover = storage_sub.add_parser(
        "recover", help="recover one recorded directory operation"
    )
    storage_recover.add_argument("operation_id")
    p_retention = sub.add_parser(
        "retention", help="inspect and safely prune legacy .publication-retained slots"
    )
    retention_sub = p_retention.add_subparsers(dest="retention_command", required=True)
    retention_sub.add_parser(
        "prune", help="preview or apply plan-bound legacy .publication-retained cleanup"
    )
    p_explain = sub.add_parser(
        "explain", help="explain a diagnostic code and safe next step"
    )
    p_explain.add_argument("code")
    p_status = sub.add_parser("status", help="render unified persisted-state view")
    p_status.add_argument("--harness-dir", default=".harness")


def _add_plan_subparsers(sub) -> None:
    p_plan = sub.add_parser("plan", help="inspect canonical implementation plan")
    plan_sub = p_plan.add_subparsers(dest="plan_command", required=True)
    p_plan_status = plan_sub.add_parser("status", help="report read-only plan status")
    p_plan_status.add_argument("--json", dest="plan_json", action="store_true")
    p_plan_status.add_argument("--verbose", dest="plan_verbose", action="store_true")
    p_plan_append = plan_sub.add_parser(
        "append-surfaces", help="read-only preview of an active item's surface append"
    )
    p_plan_append.add_argument("item_id")
    p_plan_append.add_argument("--surface", action="append", required=True)
    p_plan_append.add_argument("--reason", required=True)
    p_plan_append.add_argument("--decision", dest="decision_id")
    p_plan_append.add_argument("--dry-run", action="store_true", required=True)
    p_plan_append.add_argument("--json", dest="plan_json", action="store_true")
    p_plan_sync = plan_sub.add_parser(
        "sync-markdown", help="project canonical Plan state into explicit Markdown"
    )
    p_plan_sync.add_argument("target")
    p_plan_begin = plan_sub.add_parser("begin", help="begin canonical next Plan Item")
    p_plan_begin.add_argument("item_id")
    p_plan_block = plan_sub.add_parser("block", help="block active Plan Item")
    p_plan_block.add_argument("item_id")
    p_plan_block.add_argument("--reason", required=True)
    p_plan_resume = plan_sub.add_parser("resume", help="resume blocked Plan Item")
    p_plan_resume.add_argument("item_id")
    p_plan_reconcile = plan_sub.add_parser(
        "reconcile", help="record terminal Plan Item disposition"
    )
    p_plan_reconcile.add_argument("item_id")
    disposition = p_plan_reconcile.add_mutually_exclusive_group(required=True)
    disposition.add_argument(
        "--complete", dest="plan_disposition", action="store_const", const="COMPLETE"
    )
    disposition.add_argument(
        "--skipped", dest="plan_disposition", action="store_const", const="SKIPPED"
    )
    disposition.add_argument(
        "--superseded",
        dest="plan_disposition",
        action="store_const",
        const="SUPERSEDED",
    )
    disposition.add_argument("--auto", dest="plan_auto", action="store_true")
    p_plan_reconcile.add_argument("--reason")
    p_plan_reconcile.add_argument("--decision", dest="decision_id")
    p_plan_reconcile.add_argument("--replacement", action="append", default=[])
    p_plan_reconcile.add_argument("--evidence", action="append", default=[])
    p_plan_reconcile.add_argument("--surface", action="append", default=[])
    p_plan_refresh = plan_sub.add_parser(
        "refresh-proof", help="refresh COMPLETE item proof"
    )
    p_plan_refresh.add_argument("item_id")
    p_plan_refresh.add_argument("--evidence", action="append", default=[])
    p_plan_refresh.add_argument("--surface", action="append", default=[])
    plan_sub.add_parser(
        "upgrade-execution", help="upgrade all-pending Q3 execution to v2"
    )
    plan_sub.add_parser(
        "sync-fingerprint", help="refresh empty Plan execution fingerprint"
    )


def _add_architecture_and_context_subparsers(
    sub, *, reported_triggers: tuple[str, ...] = REPORTED_TRIGGERS
) -> None:
    p_architecture = sub.add_parser(
        "architecture", help="publish and inspect canonical Architecture"
    )
    architecture_sub = p_architecture.add_subparsers(
        dest="architecture_command", required=True
    )
    architecture_publish = architecture_sub.add_parser("publish")
    architecture_publish.add_argument("--file", required=True, dest="source_file")
    for command in ("validate", "check", "summary"):
        architecture_read = architecture_sub.add_parser(command)
        architecture_read.add_argument(
            "--json", dest="architecture_json", action="store_true"
        )
    architecture_resolve = architecture_sub.add_parser("resolve")
    architecture_resolve.add_argument("path")
    architecture_resolve.add_argument(
        "--json", dest="architecture_json", action="store_true"
    )
    architecture_scope = architecture_sub.add_parser("scope")
    architecture_scope_sub = architecture_scope.add_subparsers(
        dest="architecture_scope_action", required=True
    )
    for action in ("add", "remove"):
        architecture_scope_command = architecture_scope_sub.add_parser(action)
        architecture_scope_command.add_argument("module_id")
    p_context = sub.add_parser("context", help="generate a validated derived Context")
    context_mode = p_context.add_mutually_exclusive_group()
    context_mode.add_argument(
        "--compact", dest="context_mode", action="store_const", const="compact"
    )
    context_mode.add_argument(
        "--full", dest="context_mode", action="store_const", const="full"
    )
    p_context.add_argument("--json", dest="context_json", action="store_true")
    p_context.add_argument("--profile-json", type=Path)
    p_context.add_argument("--progress", action="store_true")
    context_sub = p_context.add_subparsers(dest="context_command")
    for command, help_text in (
        ("validate", "validate saved Context without rewriting it"),
        ("explain", "explain the validated saved selection"),
    ):
        context_read = context_sub.add_parser(command, help=help_text)
        context_read.add_argument(
            "--json", dest="context_json", action="store_true", default=argparse.SUPPRESS
        )
    context_expand = context_sub.add_parser(
        "expand", help="report a task-bound Context expansion"
    )
    context_expand.add_argument(
        "--trigger", choices=reported_triggers, required=True
    )
    context_expand.add_argument("--reason", required=True)
    context_expand.add_argument(
        "--json", dest="context_json", action="store_true", default=argparse.SUPPRESS
    )


def _add_align_check_review_subparsers(sub) -> None:
    p_trans = sub.add_parser(
        "transition", help="validate and persist a state transition"
    )
    p_trans.add_argument("target")
    p_trans.add_argument("--reason")
    p_align = sub.add_parser("align", help="bootstrap and inspect alignment contracts")
    align_sub = p_align.add_subparsers(dest="align_command", required=True)
    for command in ("init", "freeze", "check", "status", "diff"):
        align_sub.add_parser(command)
    p_align_revise = align_sub.add_parser("revise")
    p_align_revise.add_argument("--reason", required=True)
    p_check = sub.add_parser("check", help="run Harness checks")
    check_sub = p_check.add_subparsers(dest="check_command")
    check_sub.add_parser(
        "admission", help="report all implementation-entry admission defects"
    )
    p_minimal = check_sub.add_parser(
        "minimal", help="persist Minimal Implementation Decision"
    )
    p_minimal.add_argument("--file", required=True, dest="source_file")
    p_review = sub.add_parser("review", help="run Harness reviews")
    review_sub = p_review.add_subparsers(dest="review_command")
    for name, help_text in (
        ("complexity", "persist complexity review"),
        ("diagnosability", "persist diagnosability review"),
        ("interface", "persist interface review"),
    ):
        p_rev = review_sub.add_parser(name, help=help_text)
        p_rev.add_argument("--file", required=True, dest="source_file")
        p_rev.add_argument("--base")
    p_outcome = review_sub.add_parser(
        "outcome", help="persist and route review outcome"
    )
    p_outcome.add_argument("outcome", choices=["PASS", "VERIFICATION_GAP", "DEFECT"])
    p_outcome.add_argument("--reason-code", required=True)
    p_outcome.add_argument("--finding", action="append", default=[])
    p_session = review_sub.add_parser(
        "session", help="meter one review session and refuse an unearned PASS"
    )
    p_session.add_argument("--file", required=True, dest="source_file")
    p_batches = review_sub.add_parser(
        "batches", help="select failed and affected verification batches"
    )
    p_batches.add_argument("--file", required=True, dest="source_file")


def _add_evidence_and_impact_subparsers(
    sub, *, valid_evidence_types: tuple[str, ...] = VALID_EVIDENCE_TYPES
) -> None:
    p_ev = sub.add_parser(
        "evidence",
        help="run/attach HEAD-bound evidence, or inspect with evidence plan --json",
    )
    p_ev.add_argument("--type", required=True, choices=valid_evidence_types)
    p_ev.add_argument("--scope", default="related")
    p_ev.add_argument("--command", required=True, dest="evidence_command")
    p_ev.add_argument("--finding")
    p_ev.add_argument("--test")
    p_ev.add_argument("--covered-test", action="append", default=[])
    p_ev.add_argument("--covered-test-case", action="append", default=[])
    p_ev.add_argument("--phase", choices=["red", "green", "full"])
    p_ev.add_argument("--reuse-if-valid", action="store_true")
    p_ev.add_argument("--attach", action="store_true")
    p_ev.add_argument("--result-file")
    p_ev.add_argument("--budget-override-reason")
    p_ev.add_argument("--budget-override-evidence")
    p_ev.add_argument("--budget-override-hypothesis")
    p_ev.add_argument(
        "--container-map",
        action="append",
        default=[],
        help="container directory=repo directory; required for container pytest proof",
    )
    p_imp = sub.add_parser("impact")
    ims = p_imp.add_subparsers(dest="impact_action")
    ims.add_parser("show")
    reconcile = ims.add_parser(
        "reconcile", help="validate an impact proposal without execution"
    )
    reconcile.add_argument("--file", required=True, dest="source_file", type=Path)
    reconcile.add_argument("--dry-run", action="store_true")
    migration = ims.add_parser(
        "migrate-scope",
        help="reconstruct scope from explicitly selected source authority",
    )
    migration.add_argument("--file", required=True, dest="source_file", type=Path)
    scope = ims.add_parser("scope")
    scope.add_argument("--format", choices=["yaml"], default="yaml")
    for action_name in (
        "adopt-path",
        "ignore-user-path",
        "add-change",
        "add-test",
        "add-dependent",
        "add-risk",
    ):
        action_parser = ims.add_parser(action_name)
        action_parser.add_argument("value")
    ict = ims.add_parser("add-contract")
    ict.add_argument("value")
    ict.add_argument(
        "--kind", choices=["generic", "permission", "persistence"], default="generic"
    )
    iinterface = ims.add_parser("add-interface")
    iinterface.add_argument("value")
    iinterface.add_argument("--kind", choices=list(_INTERFACE_KINDS), required=True)
    iinterface.add_argument("--visibility", choices=["external"], default="external")
    iinterface.add_argument("--consumer", action="append", required=True)
    iinterface.add_argument(
        "--compatibility", choices=["compatible", "breaking"], required=True
    )
    iinterface.add_argument("--contract-id")


def _add_gate_telemetry_benchmark_subparsers(sub) -> None:
    p_auth = sub.add_parser("authorize")
    p_auth.add_argument("action", choices=list(_AUTHORIZE_ACTIONS))
    p_gate = sub.add_parser("gate", help="run the deterministic quality gate")
    gate_sub = p_gate.add_subparsers(dest="gate_command")
    gate_sub.add_parser("preflight")
    p_telemetry = sub.add_parser("telemetry")
    telemetry_sub = p_telemetry.add_subparsers(dest="telemetry_command")
    telemetry_sub.add_parser("show")
    telemetry_report = telemetry_sub.add_parser(
        "report", help="report task-bound cumulative host usage"
    )
    telemetry_report.add_argument("--usage-file", dest="source_file", required=True)
    p_benchmark = sub.add_parser("benchmark")
    benchmark_sub = p_benchmark.add_subparsers(dest="benchmark_command")
    p_benchmark_run = benchmark_sub.add_parser("run")
    p_benchmark_run.add_argument("--fixtures", required=True)
    p_benchmark_alignment = benchmark_sub.add_parser("alignment")
    p_benchmark_alignment.add_argument("--records", required=True)
    p_benchmark_compare = benchmark_sub.add_parser("compare")
    p_benchmark_compare.add_argument("--fixtures", required=True)
    p_benchmark_compare.add_argument("--baseline", required=True)
    p_benchmark_compare.add_argument("--adaptive", required=True)
    p_corpus = benchmark_sub.add_parser("corpus")
    corpus_sub = p_corpus.add_subparsers(dest="corpus_command")
    p_corpus_validate = corpus_sub.add_parser("validate")
    p_corpus_validate.add_argument("--corpus", required=True)
    p_architecture_corpus = benchmark_sub.add_parser("architecture-corpus")
    architecture_corpus_sub = p_architecture_corpus.add_subparsers(
        dest="architecture_corpus_command"
    )
    p_architecture_corpus_validate = architecture_corpus_sub.add_parser("validate")
    p_architecture_corpus_validate.add_argument("--corpus", required=True)
    p_architecture_compare = benchmark_sub.add_parser("architecture-compare")
    p_architecture_compare.add_argument(
        "--experiment", choices=["drift_detection", "context_recovery"], required=True
    )
    p_architecture_compare.add_argument("--fixtures", required=True)
    p_architecture_compare.add_argument("--baseline", required=True)
    p_architecture_compare.add_argument("--adaptive", required=True)
    sub.add_parser("resume", help="recover BLOCKED task from typed blocker")


def _add_decision_and_interface_subparsers(sub) -> None:
    p_decision = sub.add_parser("decision", help="manage persisted user decisions")
    decision_sub = p_decision.add_subparsers(dest="decision_command")
    dp = decision_sub.add_parser("propose")
    dp.add_argument("--file", dest="source_file", type=Path)
    dp.add_argument("--topic")
    dp.add_argument("--question")
    dp.add_argument("--context", action="append")
    dp.add_argument("--option", action="append")
    dp.add_argument("--recommend")
    dp.add_argument("--reason", action="append")
    dp.add_argument("--tradeoff", action="append", default=[])
    dp.add_argument("--scope", action="append", default=[])
    dp.add_argument("--constraint", action="append", default=[])
    da = decision_sub.add_parser("accept")
    da.add_argument("id")
    da.add_argument("--option", required=True)
    da.add_argument("--source", choices=["accepted_recommendation", "user_override"])
    dr = decision_sub.add_parser("reject")
    dr.add_argument("id")
    dr.add_argument("--reason", required=True)
    ds = decision_sub.add_parser("supersede")
    ds.add_argument("id")
    ds.add_argument("--topic", required=True)
    ds.add_argument("--question", required=True)
    ds.add_argument("--context", action="append", required=True)
    ds.add_argument("--option", action="append", required=True)
    ds.add_argument("--recommend", required=True)
    ds.add_argument("--reason", action="append", required=True)
    ds.add_argument("--tradeoff", action="append", default=[])
    ds.add_argument("--scope", action="append", default=[])
    ds.add_argument("--constraint", action="append", default=[])
    decision_sub.add_parser("reindex")
    decision_sub.add_parser("list")
    dshow = decision_sub.add_parser("show")
    dshow.add_argument("id")
    p_interface = sub.add_parser(
        "interface", help="manage external interface contracts"
    )
    interface_sub = p_interface.add_subparsers(dest="interface_command")
    ideclare = interface_sub.add_parser("declare")
    ideclare.add_argument("--name", required=True)
    ideclare.add_argument("--kind", choices=list(_INTERFACE_KINDS), required=True)
    ideclare.add_argument("--consumer", action="append", required=True)
    ideclare.add_argument("--input", required=True)
    ideclare.add_argument("--output", required=True)
    ideclare.add_argument("--error", required=True)
    ideclare.add_argument(
        "--compatibility", choices=["compatible", "breaking"], required=True
    )
    ideclare.add_argument("--rationale", required=True)
    ideclare.add_argument("--migration")
    ideclare.add_argument("--decision-ref", action="append", default=[])
    iverify = interface_sub.add_parser("verify")
    iverify.add_argument("id")
    iverify.add_argument("--evidence", required=True)
    iapprove = interface_sub.add_parser("approve-breaking")
    iapprove.add_argument("id")
    iapprove.add_argument("--reason", required=True)
    interface_sub.add_parser("list")
    ishow = interface_sub.add_parser("show")
    ishow.add_argument("id")


def _add_finding_contract_task_subparsers(
    sub,
) -> dict[str, argparse.ArgumentParser]:
    p_finding = sub.add_parser("finding", help="inspect findings")
    f_sub = p_finding.add_subparsers(dest="finding_command")
    f_sub.add_parser("list", help="list all findings")
    p_show = f_sub.add_parser("show", help="show one finding record")
    p_show.add_argument("id")
    p_ft = f_sub.add_parser("transition")
    p_ft.add_argument("id")
    p_ft.add_argument("target")
    p_ft.add_argument("--evidence", action="append")
    p_ft.add_argument("--test")
    p_ft.add_argument("--attempt")
    p_ft.add_argument("--reason")
    p_ft.add_argument("--critical-related-approved", action="store_true")
    p_refresh = f_sub.add_parser(
        "refresh-proof", help="refresh FIXED proof without advancing lifecycle"
    )
    p_refresh.add_argument("id")
    p_refresh.add_argument("--evidence", required=True)
    p_maintain = f_sub.add_parser(
        "maintain-proof",
        help="preview or apply explicit terminal adversarial Finding proof maintenance",
    )
    p_maintain.add_argument("id")
    p_maintain.add_argument("--green", required=True)
    p_maintain.add_argument("--evidence", action="append", required=True)
    p_maintain.add_argument("--reason", required=True)
    maintenance_mode = p_maintain.add_mutually_exclusive_group(required=True)
    maintenance_mode.add_argument("--dry-run", action="store_true")
    maintenance_mode.add_argument("--apply", action="store_true")
    p_maintain.add_argument("--json", action="store_true")
    p_maintain.add_argument("--operation-id")
    p_maintain.add_argument("--plan-hash")
    p_maintain.add_argument("--decision")
    p_fr = f_sub.add_parser("resume-review")
    p_fr.add_argument("id")

    for cmd_name, dest_name in (
        ("requirement", "requirement_command"),
        ("invariant", "invariant_command"),
    ):
        p_contract = sub.add_parser(cmd_name)
        contract_sub = p_contract.add_subparsers(dest=dest_name)
        verify_parser = contract_sub.add_parser("verify")
        verify_parser.add_argument("id")
        verify_parser.add_argument("--evidence", required=True)

    p_task = sub.add_parser("task")
    ts = p_task.add_subparsers(dest="task_command")
    p_mid = ts.add_parser("migrate-id")
    p_mid.add_argument("id")
    p_new = ts.add_parser("new")
    p_new.add_argument("id")
    p_new.add_argument("--title", default="")
    p_recover = ts.add_parser("recover")
    p_recover.add_argument("id")
    p_recover.add_argument("--title", default="")
    p_recover.add_argument("--reason", required=True)
    p_prune = ts.add_parser("prune")
    p_prune.add_argument("--apply", action="store_true")
    p_prune.add_argument("--plan-id")
    p_classify = ts.add_parser("classify")
    p_classify.add_argument("--level", choices=["Q1", "Q2", "Q3"], required=True)
    for dimension in _TASK_DIMENSIONS:
        p_classify.add_argument(f"--{dimension}", required=True)
    p_escalate = ts.add_parser("escalate")
    p_escalate.add_argument("--level", choices=["Q2", "Q3"], required=True)
    p_escalate.add_argument("--reason", required=True)
    p_existing = ts.add_parser("verify-existing")
    p_existing.add_argument("--reference", required=True)
    p_existing.add_argument("--reason", required=True)
    p_existing.add_argument(
        "--conclusion",
        required=True,
        choices=["already_satisfied", "duplicate_request", "requires_reproduction"],
    )
    p_existing.add_argument("--accept-diff")
    p_existing.add_argument("--untraceable-reason")
    sub.add_parser("converge", help="deterministic convergence decision")
    return {"finding_maintain": p_maintain, "task_prune": p_prune}


def build_cli_parser(
    *,
    parser_cls: type[argparse.ArgumentParser] = HarnessArgumentParser,
    valid_evidence_types: tuple[str, ...] = VALID_EVIDENCE_TYPES,
    reported_triggers: tuple[str, ...] = REPORTED_TRIGGERS,
) -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    parser = parser_cls(
        prog="harness",
        description="Engineering Harness deterministic control plane",
    )
    sub = parser.add_subparsers(dest="subcommand")
    _add_storage_and_core_subparsers(sub)
    _add_plan_subparsers(sub)
    _add_architecture_and_context_subparsers(
        sub, reported_triggers=reported_triggers
    )
    _add_align_check_review_subparsers(sub)
    _add_evidence_and_impact_subparsers(
        sub, valid_evidence_types=valid_evidence_types
    )
    _add_gate_telemetry_benchmark_subparsers(sub)
    _add_decision_and_interface_subparsers(sub)
    subparsers_map = _add_finding_contract_task_subparsers(sub)
    return parser, subparsers_map


def _validate_finding_maintain_args(
    args: argparse.Namespace, maintain_parser: argparse.ArgumentParser
) -> None:
    authority_pairs = (
        ("--operation-id", args.operation_id),
        ("--plan-hash", args.plan_hash),
        ("--decision", args.decision),
    )
    if args.apply:
        missing = [flag for flag, value in authority_pairs if not value]
        if missing:
            maintain_parser.error("arguments required with --apply: " + " ".join(missing))
        return
    supplied = [flag for flag, value in authority_pairs if value is not None]
    if supplied:
        maintain_parser.error("authority arguments require --apply: " + " ".join(supplied))


def _validate_plan_reconcile_args(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    disposition = args.plan_disposition
    has_proof = bool(args.evidence or args.surface)
    has_decision = bool(args.reason or args.decision_id or args.replacement)
    if args.plan_auto and (disposition or has_proof or has_decision):
        parser.error("--auto accepts no disposition, proof, or semantic options")
    if disposition == "COMPLETE" and has_decision:
        parser.error("--complete accepts only --evidence and --surface")
    if disposition == "SKIPPED" and (
        not args.reason or not args.decision_id or has_proof or args.replacement
    ):
        parser.error("--skipped requires --reason and --decision only")
    if disposition == "SUPERSEDED" and (
        not args.reason or not args.decision_id or not args.replacement or has_proof
    ):
        parser.error(
            "--superseded requires --reason, --decision, and --replacement only"
        )


def _validate_storage_migrate_args(
    args: argparse.Namespace, parser: argparse.ArgumentParser, invocation_dir: Path
) -> None:
    if args.storage_apply:
        if args.kind or not all(
            (args.storage_file, args.storage_decision, args.maintenance_file)
        ):
            parser.error(
                "--apply requires --file --decision --maintenance-file, without --kind"
            )
    elif not args.kind or args.storage_decision or args.maintenance_file:
        parser.error(
            "migration preview requires --kind; authority options require --apply"
        )
    for attribute in ("storage_file", "maintenance_file"):
        value = getattr(args, attribute)
        if value is not None:
            setattr(args, attribute, str((invocation_dir / value).absolute()))


def validate_and_normalize_cli_args(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    subparsers_map: dict[str, argparse.ArgumentParser],
    invocation_dir: Path,
) -> None:
    if args.subcommand == "finding" and args.finding_command == "maintain-proof":
        _validate_finding_maintain_args(args, subparsers_map["finding_maintain"])
    if args.subcommand == "context" and args.context_command and args.context_mode:
        parser.error("Context mode flags apply only to generation")
    if args.subcommand == "plan" and args.plan_command == "reconcile":
        _validate_plan_reconcile_args(args, parser)
    if args.subcommand == "storage" and args.storage_command == "migrate":
        _validate_storage_migrate_args(args, parser, invocation_dir)

    no_resolve_source = args.subcommand == "review" and getattr(
        args, "review_command", None
    ) in {"session", "batches"}
    for attribute in ("source_file", "fixtures", "baseline", "adaptive", "corpus"):
        value = getattr(args, attribute, None)
        if value is not None:
            candidate = invocation_dir / value
            resolved = (
                candidate.absolute()
                if (attribute == "source_file" and no_resolve_source)
                else candidate.resolve()
            )
            setattr(args, attribute, str(resolved))
