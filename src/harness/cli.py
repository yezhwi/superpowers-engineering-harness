"""harness CLI (guide section 20): parse args -> init service -> render ->
exit code. No init logic here.

Exit codes:
  0 = SUCCESS
  1 = OPERATION_FAILED (e.g. outside a git repository)
  2 = INVALID_USAGE
"""

import argparse
import json
import os
import re
import sys
from collections.abc import Sized
from pathlib import Path

from harness.cli_parser import (
    REPORTED_TRIGGERS,
    VALID_EVIDENCE_TYPES,
    HarnessArgumentParser,
    build_cli_parser,
    normalize_legacy_evidence_argv,
    parse_evidence_plan_args,
    validate_and_normalize_cli_args,
)
from harness.diagnostics import emit_debug, is_debug_enabled
from harness.repository import RepositoryNotFoundError, find_git_root

_VALID_EVIDENCE_TYPES = VALID_EVIDENCE_TYPES
_REPORTED_TRIGGERS = REPORTED_TRIGGERS
_HarnessArgumentParser = HarnessArgumentParser


def _controlplane():
    from harness import controlplane

    return controlplane


def __getattr__(name: str):
    if name == "controlplane":
        return _controlplane()
    if name == "VALID_TYPES":
        from harness.collect_evidence import VALID_TYPES

        return VALID_TYPES
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _read_cli_json_object(
    path: Path,
    *,
    error_cls: type[Exception],
    error_code: str,
    max_bytes: int = 16 * 1024 * 1024,
) -> dict:
    """Bounded no-follow UTF-8 JSON object loader; never echo raw input bytes."""
    import math

    from harness import source_access

    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate input key")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("nonfinite input")

    def finite_float(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("nonfinite input")
        return value

    try:
        target = Path(path).absolute()
        raw = source_access.read_regular_snapshot_beneath(
            target, Path(target.anchor), max_bytes=max_bytes
        )
        document = json.loads(
            raw.content.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=invalid_constant,
            parse_float=finite_float,
        )
        if not isinstance(document, dict):
            raise TypeError("input must be object")
        return document
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise error_cls(error_code) from exc


def _storage_input(path):
    """Bounded no-follow JSON input; never echo source contents or locations."""
    from .storage import StorageError

    return _read_cli_json_object(
        Path(path), error_cls=StorageError, error_code="STORE_PLAN_STALE"
    )


def _storage_output(value):
    """Reporting failure cannot erase or roll back an acknowledged commit."""
    try:
        print(json.dumps(value, sort_keys=True))
        return 0
    except (OSError, UnicodeError):
        status = value.get('status')
        safe = {'error': 'STORE_CLEANUP_PARTIAL',
                'status': status if status in {'COMMITTED', 'ABORTED'} else 'RESULT_EMISSION_FAILED'}
        operation_id = value.get('operation_id')
        if isinstance(operation_id, str) and re.fullmatch('[0-9a-f]{32}', operation_id):
            safe['operation_id'] = operation_id
            if status in {'COMMITTED', 'ABORTED'}:
                safe['next_action'] = 'inspect original receipt; do not substitute a new plan'
        try:
            print(json.dumps(safe, sort_keys=True), file=sys.stderr)
        except (OSError, UnicodeError):
            pass
        return 2


def _storage_partial_report(plan, error):
    """Report only a matching durable descriptor; never recover or guess ownership."""
    from .storage.journal import DirectoryOperation, managed_resources
    from .storage.migration import require_migration_plan
    try:
        require_migration_plan(plan)
        with managed_resources() as resources:
            _, path, _, document, _, state, frames = DirectoryOperation(Path.cwd(), plan['operation_id']).load_state(resources)
            if document['plan'] != plan:
                return
            value = {'error': error.code, 'operation_id': plan['operation_id'], 'phase': state.phase,
                     'acknowledged_actions': len(state.acknowledged), 'coordinator': path.as_posix(),
                     'retained': frames.as_posix(), 'next_action': 'explicit storage recover with original operation_id'}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return
    try:
        print(json.dumps(value, sort_keys=True), file=sys.stderr)
    except (OSError, UnicodeError):
        pass


def _storage_migrate(args):
    from .storage import (
        StorageError,
        StorageRequest,
        admit_storage,
        apply_operation,
        plan_operation,
    )

    with admit_storage(Path.cwd() / '.harness'):
        if args.storage_apply:
            plan = _storage_input(args.storage_file)
            maintenance = _storage_input(args.maintenance_file)
            try:
                return apply_operation(Path.cwd(), plan, args.storage_decision, maintenance)
            except StorageError as error:
                _storage_partial_report(plan, error)
                raise
        request = _storage_input(args.storage_file) if args.storage_file else {}
        if set(request) - {'sources', 'max_nodes', 'max_bytes'}:
            raise StorageError('STORE_UNSAFE_NODE')
        if 'sources' in request:
            if not isinstance(request['sources'], list) or (args.kind != 'M2' and request['sources']):
                raise StorageError('STORE_UNSAFE_NODE')
            request['sources'] = tuple(request['sources'])
        return plan_operation(Path.cwd(), StorageRequest(kind=args.kind, **request))


class _PruneArgumentParser(argparse.ArgumentParser):
    """Keep rejected prune tokens outside the public diagnostic boundary."""

    def __init__(self, *args, refusal_fn=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._refusal_fn = refusal_fn

    def error(self, message: str) -> None:
        del message
        refuse = (
            self._refusal_fn
            if self._refusal_fn is not None
            else _controlplane().render_task_prune_refusal
        )
        raise SystemExit(refuse("INVALID_ARGUMENTS"))


def _task_prune(argv: list[str]) -> int:
    parser = _PruneArgumentParser(prog="harness task prune")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-id")
    args = parser.parse_args(argv)
    if args.apply != bool(args.plan_id):
        parser.error("invalid prune execution arguments")
    try:
        os.chdir(find_git_root(Path.cwd()))
    except (RepositoryNotFoundError, OSError):
        return _controlplane().render_task_prune_refusal("REPOSITORY_NOT_FOUND")
    from .storage.layout import require_layout_admission
    from .telemetry_lock import telemetry_lock

    with telemetry_lock(Path(".harness")):
        require_layout_admission(Path(".harness"))
        return _controlplane().cmd_task_prune(args.apply, args.plan_id)


def _retention_prune(argv: list[str]) -> int:
    parser = _PruneArgumentParser(
        prog="harness retention prune",
        refusal_fn=lambda reason: _controlplane().render_retention_prune_refusal(reason),
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-id")
    parser.add_argument("--keep", type=int, default=3)
    args = parser.parse_args(argv)
    if (
        args.apply != (args.plan_id is not None)
        or (args.plan_id is not None and not args.plan_id)
        or args.keep < 0
    ):
        parser.error("invalid retention prune arguments")
    try:
        os.chdir(find_git_root(Path.cwd()))
    except (RepositoryNotFoundError, OSError):
        return _controlplane().render_retention_prune_refusal("REPOSITORY_NOT_FOUND")
    return _controlplane().cmd_retention_prune(args.apply, args.plan_id, args.keep)


def _render(result) -> str:
    lines = [f"Harness initialized at {result.harness_dir}"]
    if result.created:
        lines.append("Created:")
        lines.extend(f"  created  {p.name}" for p in result.created)
    if result.skipped:
        lines.append("Skipped (already present, untouched):")
        lines.extend(f"  skipped  {p.name}" for p in result.skipped)
    return "\n".join(lines)


def _chdir_git_root(start_dir: Path) -> bool:
    try:
        os.chdir(find_git_root(start_dir))
        return True
    except RepositoryNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return False


def _run_evidence_plan(argv: list[str]) -> int:
    options = parse_evidence_plan_args(argv, parser_cls=_HarnessArgumentParser)
    original_cwd = Path.cwd()
    if not _chdir_git_root(original_cwd):
        return 1
    if options.preflight:
        from .preflight import PreflightRequest

        request = PreflightRequest(
            probe_cwd=original_cwd,
            commands=tuple(options.command),
            skills_package=(
                options.skills_package[0] if options.skills_package else None
            ),
            probe_launcher=(
                options.probe_launcher[0] if options.probe_launcher else None
            ),
        )
        return _controlplane().cmd_evidence_plan(True, preflight_request=request)
    return _controlplane().cmd_evidence_plan(options.json_output)


def _dispatch_storage(args: argparse.Namespace) -> int:
    from dataclasses import asdict

    from .storage import inspect_layout, recover_operation

    if args.storage_command == "prune":
        from .storage.experiments import preview_experiments

        return _storage_output(preview_experiments(Path.cwd()))
    if args.storage_command == "recover":
        return _storage_output(recover_operation(Path.cwd(), args.operation_id))
    if args.storage_command == "inspect":
        result = inspect_layout(Path.cwd())
        output_code = _storage_output(asdict(result))
        if result.mode == "blocked":
            print(result.code, file=sys.stderr)
            return 2
        return output_code
    return _storage_output(_storage_migrate(args))


def _dispatch_explain(args: argparse.Namespace) -> int:
    loaded = sys.modules.get("harness.controlplane")
    if loaded is not None:
        return loaded.cmd_explain(args.code)
    from .remediation import explain

    remediation = explain(args.code)
    if remediation is None:
        print(f"UNKNOWN_REMEDIATION_CODE: {args.code}", file=sys.stderr)
        return 2
    print(f"Code: {remediation.code}")
    print(f"Why: {remediation.reason}")
    print(remediation.next_step)
    return 0


def _dispatch_init() -> int:
    from harness.init import init_current_repository

    try:
        result = init_current_repository()
    except RepositoryNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(_render(result))
    return 0


def _dispatch_plan(controlplane, args: argparse.Namespace) -> int:
    if args.plan_command == "append-surfaces":
        return controlplane.cmd_plan_surface_preview(args)
    if args.plan_command == "status":
        return controlplane.cmd_plan_status(args.plan_json, args.plan_verbose)
    if args.plan_command == "sync-markdown":
        return controlplane.cmd_plan_sync_markdown(args.target)
    if args.plan_command == "sync-fingerprint":
        return controlplane.cmd_plan_sync_fingerprint()
    return controlplane.cmd_plan_mutation(args)


def _dispatch_check(controlplane, args: argparse.Namespace) -> int | None:
    if args.check_command == "minimal":
        return controlplane.cmd_check_minimal(Path(args.source_file))
    if args.check_command == "admission":
        return controlplane.cmd_check_admission()
    return None


def _dispatch_review(controlplane, args: argparse.Namespace) -> int | None:
    review_cmd = args.review_command
    if review_cmd == "complexity":
        return controlplane.cmd_review_complexity(Path(args.source_file), args.base)
    if review_cmd == "diagnosability":
        return controlplane.cmd_review_diagnosability(Path(args.source_file), args.base)
    if review_cmd == "interface":
        return controlplane.cmd_review_interface(Path(args.source_file), args.base)
    if review_cmd == "outcome":
        return controlplane.cmd_review_outcome(
            args.outcome, args.reason_code, args.finding
        )
    if review_cmd == "session":
        return _review_session(Path(args.source_file))
    if review_cmd == "batches":
        return _review_batches(Path(args.source_file))
    return None


def _dispatch_evidence(
    controlplane, args: argparse.Namespace, *, legacy_evidence: bool
) -> int:
    if args.scope == "full_suite":
        print("FULL_SUITE_FORBIDDEN", file=sys.stderr)
        return 2
    if args.scope != "related":
        print("EVIDENCE_SCOPE_INVALID", file=sys.stderr)
        return 2
    if args.attach:
        return controlplane.cmd_evidence_attach(
            args.type,
            args.evidence_command,
            args.scope,
            Path(args.result_file) if args.result_file else None,
        )
    if legacy_evidence:
        print("DEPRECATED: Use `harness evidence run`.", file=sys.stderr)
    return controlplane.cmd_evidence(
        args.type,
        args.evidence_command,
        args.finding,
        args.test,
        args.scope,
        args.covered_test,
        args.covered_test_case,
        args.phase,
        args.reuse_if_valid,
        args.budget_override_reason,
        args.budget_override_evidence,
        args.budget_override_hypothesis,
        args.container_map,
    )


def _dispatch_impact(
    controlplane, parser: argparse.ArgumentParser, args: argparse.Namespace
) -> int:
    if args.impact_action is None:
        parser.print_usage(sys.stderr)
        return 2
    return controlplane.cmd_impact(
        args.impact_action,
        getattr(args, "value", None),
        getattr(args, "reason", None),
        args,
    )


def _dispatch_telemetry(controlplane, args: argparse.Namespace) -> int | None:
    if args.telemetry_command == "report":
        return controlplane.cmd_telemetry_report(Path(args.source_file))
    if args.telemetry_command == "show":
        return controlplane.cmd_telemetry_show()
    return None


def _dispatch_benchmark(controlplane, args: argparse.Namespace) -> int | None:
    b_cmd = args.benchmark_command
    if b_cmd == "run":
        return controlplane.cmd_benchmark_run(Path(args.fixtures))
    if b_cmd == "alignment":
        return controlplane.cmd_benchmark_alignment(Path(args.records))
    if b_cmd == "compare":
        return controlplane.cmd_benchmark_compare(
            Path(args.fixtures), Path(args.baseline), Path(args.adaptive)
        )
    if b_cmd == "corpus" and args.corpus_command == "validate":
        return controlplane.cmd_benchmark_corpus_validate(Path(args.corpus))
    if (
        b_cmd == "architecture-corpus"
        and args.architecture_corpus_command == "validate"
    ):
        return controlplane.cmd_architecture_benchmark_corpus_validate(
            Path(args.corpus)
        )
    if b_cmd == "architecture-compare":
        return controlplane.cmd_architecture_benchmark_compare(
            Path(args.fixtures),
            Path(args.baseline),
            Path(args.adaptive),
            args.experiment,
        )
    return None


def _dispatch_finding(
    controlplane, parser: argparse.ArgumentParser, args: argparse.Namespace
) -> int:
    f_cmd = args.finding_command
    if f_cmd == "list":
        return controlplane.cmd_finding_list()
    if f_cmd == "show":
        return controlplane.cmd_finding_show(args.id)
    if f_cmd == "transition":
        return controlplane.cmd_finding_transition(
            args.id,
            args.target,
            args.evidence,
            args.test,
            args.attempt,
            args.reason,
            args.critical_related_approved,
        )
    if f_cmd == "refresh-proof":
        return controlplane.cmd_finding_refresh_proof(args.id, args.evidence)
    if f_cmd == "maintain-proof" and args.dry_run:
        return controlplane.cmd_finding_preview_proof(
            args.id,
            args.green,
            tuple(args.evidence),
            reason=args.reason,
            as_json=args.json,
        )
    if f_cmd == "maintain-proof" and args.apply:
        return controlplane.cmd_finding_apply_proof(
            args.id,
            args.green,
            tuple(args.evidence),
            reason=args.reason,
            operation_id=args.operation_id,
            plan_hash=args.plan_hash,
            decision_id=args.decision,
            as_json=args.json,
        )
    if f_cmd == "resume-review":
        return controlplane.cmd_finding_resume_review(args.id)
    parser.print_usage(sys.stderr)
    return 2


def _dispatch_task(
    controlplane,
    subparsers_map: dict[str, argparse.ArgumentParser],
    args: argparse.Namespace,
) -> int:
    t_cmd = args.task_command
    if t_cmd == "migrate-id":
        return controlplane.cmd_task_migrate_id(args.id)
    if t_cmd == "new":
        return controlplane.cmd_task_new(args.id, args.title)
    if t_cmd == "recover":
        return controlplane.cmd_task_recover(args.id, args.title, args.reason)
    if t_cmd == "prune":
        if args.apply != bool(args.plan_id):
            subparsers_map["task_prune"].error(
                "--apply and --plan-id are required together"
            )
        return controlplane.cmd_task_prune(args.apply, args.plan_id)
    if t_cmd == "classify":
        return controlplane.cmd_task_classify(
            args.level,
            {
                name: getattr(args, name)
                for name in (
                    "scope",
                    "contract",
                    "data",
                    "authorization",
                    "security",
                    "concurrency",
                    "deployment",
                )
            },
        )
    if t_cmd == "escalate":
        return controlplane.cmd_task_escalate(args.level, args.reason)
    if t_cmd == "verify-existing":
        return controlplane.cmd_task_verify_existing(
            args.reference,
            args.reason,
            args.conclusion,
            args.accept_diff,
            args.untraceable_reason,
        )
    return 2


def _dispatch_direct_controlplane(controlplane, args: argparse.Namespace) -> int | None:
    handlers = {
        "status": lambda: controlplane.cmd_status(Path(args.harness_dir).resolve()),
        "architecture": lambda: controlplane.cmd_architecture(args),
        "context": lambda: controlplane.cmd_context(
            args.context_command,
            args.context_mode or "compact",
            args.context_json,
            trigger=getattr(args, "trigger", None),
            reason=getattr(args, "reason", None),
            profile_json=args.profile_json,
            progress=args.progress,
        ),
        "transition": lambda: controlplane.cmd_transition(
            args.target, reason=args.reason
        ),
        "align": lambda: controlplane.cmd_align(
            args.align_command, reason=getattr(args, "reason", None)
        ),
        "authorize": lambda: controlplane.cmd_authorize(
            args.action.removeprefix("revoke-").replace("-", "_"),
            not args.action.startswith("revoke-"),
        ),
        "gate": lambda: (
            controlplane.cmd_gate_preflight()
            if args.gate_command == "preflight"
            else controlplane.cmd_gate()
        ),
        "resume": lambda: controlplane.cmd_resume(),
        "decision": lambda: controlplane.cmd_decision(args),
        "interface": lambda: controlplane.cmd_interface(args),
        "converge": lambda: controlplane.cmd_converge(),
    }
    handler = handlers.get(args.subcommand)
    return handler() if handler is not None else None


def _dispatch_controlplane_subcommand(
    controlplane,
    parser: argparse.ArgumentParser,
    subparsers_map: dict[str, argparse.ArgumentParser],
    args: argparse.Namespace,
    *,
    legacy_evidence: bool,
) -> int | None:
    direct = _dispatch_direct_controlplane(controlplane, args)
    if direct is not None:
        return direct
    sub_handlers = {
        "plan": lambda: _dispatch_plan(controlplane, args),
        "check": lambda: _dispatch_check(controlplane, args),
        "review": lambda: _dispatch_review(controlplane, args),
        "evidence": lambda: _dispatch_evidence(
            controlplane, args, legacy_evidence=legacy_evidence
        ),
        "impact": lambda: _dispatch_impact(controlplane, parser, args),
        "telemetry": lambda: _dispatch_telemetry(controlplane, args),
        "benchmark": lambda: _dispatch_benchmark(controlplane, args),
        "finding": lambda: _dispatch_finding(controlplane, parser, args),
        "task": lambda: _dispatch_task(controlplane, subparsers_map, args),
    }
    if args.subcommand in sub_handlers:
        return sub_handlers[args.subcommand]()
    if args.subcommand == "requirement" and args.requirement_command == "verify":
        return controlplane.cmd_requirement_verify(args.id, args.evidence)
    if args.subcommand == "invariant" and args.invariant_command == "verify":
        return controlplane.cmd_invariant_verify(args.id, args.evidence)
    return None


def _main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:2] == ["task", "prune"]:
        return _task_prune(argv[2:])
    if argv[:2] == ["retention", "prune"]:
        return _retention_prune(argv[2:])
    if argv[:2] == ["evidence", "plan"]:
        return _run_evidence_plan(argv[2:])

    normalized_argv, legacy_evidence = normalize_legacy_evidence_argv(argv)
    parser, subparsers_map = build_cli_parser(
        parser_cls=_HarnessArgumentParser,
        valid_evidence_types=_VALID_EVIDENCE_TYPES,
        reported_triggers=_REPORTED_TRIGGERS,
    )
    args = parser.parse_args(normalized_argv)
    invocation_dir = Path.cwd()
    validate_and_normalize_cli_args(args, parser, subparsers_map, invocation_dir)

    if args.subcommand not in {"init", "benchmark", "explain"}:
        if not _chdir_git_root(invocation_dir):
            return 1

    if args.subcommand == "storage":
        return _dispatch_storage(args)
    if args.subcommand == "explain":
        return _dispatch_explain(args)
    if args.subcommand == "init":
        return _dispatch_init()

    controlplane = _controlplane()
    dispatched = _dispatch_controlplane_subcommand(
        controlplane,
        parser,
        subparsers_map,
        args,
        legacy_evidence=legacy_evidence,
    )
    if dispatched is not None:
        return dispatched

    parser.print_usage(sys.stderr)
    return 2


def _review_session(path: Path) -> int:
    from harness.review_session import ReviewSessionError, conclude_document

    try:
        document = _read_cli_json_object(
            path,
            error_cls=ReviewSessionError,
            error_code="REVIEW_SESSION_INVALID",
        )
        if "verdict" in document and not isinstance(document["verdict"], str):
            raise ReviewSessionError("REVIEW_VERDICT_INVALID")
        for int_field in ("switches", "max_switches"):
            if int_field in document and (
                type(document[int_field]) is not int or document[int_field] < 0
            ):
                raise ReviewSessionError("REVIEW_BUDGET_INVALID")
        for list_field in ("required_paths", "reviewed_paths", "historical_obligations", "increment"):
            if list_field in document and (
                not isinstance(document[list_field], list)
                or any(not isinstance(entry, str) for entry in document[list_field])
            ):
                raise ReviewSessionError("REVIEW_SESSION_INVALID")
        try:
            result = conclude_document(document)
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ReviewSessionError):
                raise
            raise ReviewSessionError("REVIEW_SESSION_INVALID") from exc
    except ReviewSessionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 1 if document.get("verdict") == "PASS" and not result["accepted_pass"] else 0


def _parse_batch_item(item: object, batch_cls, error_cls):
    if not isinstance(item, dict) or any(
        key not in item or not isinstance(item[key], str)
        for key in ("id", "selector", "report")
    ):
        raise error_cls("VERIFICATION_BATCH_INVALID")
    tests = item.get("tests")
    resources = item.get("resources", [])
    if (
        not isinstance(tests, list)
        or any(not isinstance(entry, str) for entry in tests)
        or not isinstance(resources, list)
        or any(not isinstance(entry, str) for entry in resources)
    ):
        raise error_cls("VERIFICATION_BATCH_INVALID")
    return batch_cls(
        item["id"],
        item["selector"],
        item["report"],
        tuple(tests),
        frozenset(resources),
    )


def _validate_batch_owners_and_receipts(
    owners: object, receipts: object, error_cls
) -> None:
    if not isinstance(owners, dict) or not isinstance(receipts, dict):
        raise error_cls("VERIFICATION_BATCH_INVALID")
    if any(
        not isinstance(k, str)
        or not isinstance(v, list)
        or any(not isinstance(p, str) for p in v)
        for k, v in owners.items()
    ):
        raise error_cls("VERIFICATION_BATCH_INVALID")
    if any(not isinstance(k, str) or not isinstance(v, dict) for k, v in receipts.items()):
        raise error_cls("VERIFICATION_BATCH_INVALID")


def _review_batches(path: Path) -> int:
    from harness.verification_batch import (
        Batch,
        BatchPlanError,
        plan_batches,
        progress,
        rerun,
    )

    def _str_tuple(container: dict, key: str) -> tuple[str, ...]:
        value = container.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise BatchPlanError("VERIFICATION_BATCH_INVALID")
        return tuple(value)

    try:
        document = _read_cli_json_object(
            path,
            error_cls=BatchPlanError,
            error_code="VERIFICATION_BATCH_INVALID",
        )
        raw_batches = document.get("batches")
        if not isinstance(raw_batches, list):
            raise BatchPlanError("VERIFICATION_BATCH_INVALID")
        batches_list = [
            _parse_batch_item(item, Batch, BatchPlanError) for item in raw_batches
        ]
        owners = document.get("owners", {})
        receipts = document.get("receipts", {})
        _validate_batch_owners_and_receipts(owners, receipts, BatchPlanError)
        planned = plan_batches(
            tuple(batches_list),
            historical_obligations=_str_tuple(document, "historical_obligations"),
        )
        selected = rerun(
            planned,
            failed=_str_tuple(document, "failed"),
            changed=_str_tuple(document, "changed"),
            owners=owners,
            receipts=receipts,
        )
        body = {
            "required_tests": list(planned.required_tests),
            "serial_groups": [list(group) for group in planned.serial_groups],
            "rerun": list(selected),
            **progress(planned, passed_batches=_str_tuple(document, "passed")),
        }
    except BatchPlanError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(body, sort_keys=True))
    return 0


def main(argv=None) -> int:
    """Run CLI without leaking its repository-root CWD into caller process."""
    original_dir = Path.cwd()
    if is_debug_enabled():
        argc = (
            len(sys.argv) - 1
            if argv is None
            else (len(argv) if isinstance(argv, Sized) else None)
        )
        emit_debug("cli.dispatch", argc=argc)
    exit_code: int | None = None
    try:
        exit_code = _main(argv)
        return exit_code
    except OSError as exc:
        if str(exc).startswith("STORE_"):
            print(str(exc), file=sys.stderr)
            exit_code = 2
            return 2
        raise
    finally:
        try:
            os.chdir(original_dir)
        except OSError as exc:
            emit_debug(
                "cli.cwd_restore_failed",
                errno=exc.errno,
                error_type=type(exc).__name__,
            )
        emit_debug("cli.exit", exit_code=exit_code)


if __name__ == "__main__":
    sys.exit(main())
