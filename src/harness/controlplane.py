"""Control-plane command handlers for packaged ``src/harness`` runtime.

CLI parsing lives in :mod:`harness.cli`; deterministic policy lives in focused
Harness modules. Compatibility wrappers in ``scripts/`` re-export this source.
"""

import datetime
import os
from contextlib import suppress
from dataclasses import replace
from functools import partial, wraps
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .preflight import PreflightRequest

import json
import sys
from pathlib import Path

import yaml
from jsonschema import ValidationError

from harness import (
    alignment,
    architecture_store,
    benchmark,
    collect_evidence,
    complexity,
    decision,
    diagnosability,
    evidence_validator,
    harness_status,
    interface_contract,
    interface_review,
    plan_reconciliation,
    quality_gate,
    review_outcome,
    risk,
    source_access,
    state_machine,
    telemetry,
    test_plan,
    transaction,
    workspace,
)
from harness import blockers as blocker_module
from harness import (
    impact as impact_domain,
)
from harness.paths import EvidenceReferenceError, evidence_output_path, evidence_path
from harness.task_replacement import (
    publish_replacement,
    replacement_workspace,
    restore_architecture_mode,
    trusted_architecture_mode,
)
from harness.templates import TemplateNotFoundError, templates_dir
from harness.transaction_recovery import (
    PublicationAdmissionError,
    publication_admission,
)


class HarnessStateError(Exception):
    """Invalid harness state (maps to exit code 2)."""


_EXPECTED_COMMAND_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RecursionError,
    yaml.YAMLError,
    ValidationError,
    HarnessStateError,
    evidence_validator.EvidenceValidationError,
    quality_gate.InvalidHarnessState,
    state_machine.InvalidTransition,
    TemplateNotFoundError,
    workspace.WorkspaceError,
)


def _silence_broken_pipe(stream) -> None:
    # A failed buffered flush can otherwise change process exit to 120 at shutdown.
    with suppress(OSError, ValueError, AttributeError):
        descriptor = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(descriptor, stream.fileno())
        finally:
            os.close(descriptor)


def _post_commit_warning(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError) as exc:
        if isinstance(exc, BrokenPipeError):
            _silence_broken_pipe(sys.stderr)


def _committed_print(*args, **kwargs) -> None:
    """Output failure cannot undo a durable task decision."""
    kwargs.setdefault("flush", True)
    try:
        print(*args, **kwargs)
    except (OSError, ValueError) as exc:
        if isinstance(exc, BrokenPipeError):
            _silence_broken_pipe(kwargs.get("file") or sys.stdout)
        _post_commit_warning(
            "COMMAND_OUTPUT_FAILED: task committed; inspect persisted state"
        )


def _publication_entry(command=None, *, committed_success=False):
    """Admit before task facts and retain lock through consequential command."""
    if command is None:
        return partial(_publication_entry, committed_success=committed_success)

    @wraps(command)
    def admitted(*args, **kwargs):
        completed = False
        try:
            with publication_admission(Path(".harness")):
                result = command(*args, **kwargs)
                completed = True
            return result
        except PublicationAdmissionError as exc:
            if completed and committed_success and result == 0:
                _post_commit_warning("PUBLICATION_LOCK_TEARDOWN_FAILED: task committed")
                return result
            print(str(exc), file=sys.stderr)
            return 2
        except OSError:
            if not completed:
                raise  # Do not relabel or swallow command-body I/O.
            if committed_success and result == 0:
                _post_commit_warning("PUBLICATION_LOCK_TEARDOWN_FAILED: task committed")
                return result
            print(
                "PUBLICATION_LOCK_TEARDOWN_FAILED: command completed; inspect persisted state",
                file=sys.stderr,
            )
            return 2

    return admitted


def load_task(harness_dir: Path) -> dict:
    import yaml

    path = harness_dir / "current-task.yaml"
    if not path.exists():
        raise HarnessStateError(f"missing {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise HarnessStateError(f"{path} is not a mapping")
    return data


def _task_identity_available(harness_dir, task_id, task, *, migration=False, legacy_repair=False):
    from .task_identity import TaskIdentityError, require_available

    try:
        require_available(harness_dir, task_id, task, migration=migration, legacy_repair=legacy_repair)
    except TaskIdentityError as exc:
        print(str(exc), file=sys.stderr)
        return False
    return True


def save_task(
    harness_dir: Path, task: dict, *, tolerate_post_commit_telemetry: bool = False
) -> None:
    """Persist atomically: write temp file then rename."""
    import yaml

    from .telemetry_lock import telemetry_lock

    committed = False
    try:
        with telemetry_lock(harness_dir):
            path = harness_dir / "current-task.yaml"
            tmp = path.with_suffix(".yaml.tmp")
            tmp.write_text(
                yaml.safe_dump(task, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
            tmp.replace(path)
            committed = True
            try:
                telemetry.update_telemetry(harness_dir, task)
            except (OSError, telemetry.TelemetryError):
                if not tolerate_post_commit_telemetry:
                    raise
                _post_commit_warning("TELEMETRY_UPDATE_FAILED: task committed")
    except OSError:
        if not committed or not tolerate_post_commit_telemetry:
            raise
        # Unlock/close can fail after Gate task commit too.
        _post_commit_warning("TELEMETRY_UPDATE_FAILED: task committed")


def _print_next_step(code: str, *, stream) -> None:
    """Print one non-executing remediation hint when code is known."""
    from .remediation import explain

    if remediation := explain(code):
        print(f"Next: {remediation.next_step}", file=stream)


def cmd_explain(code: str) -> int:
    """Render read-only remediation for one stable diagnostic code."""
    from .remediation import explain

    remediation = explain(code)
    if remediation is None:
        print(f"UNKNOWN_REMEDIATION_CODE: {code}", file=sys.stderr)
        return 2
    print(f"Code: {remediation.code}")
    print(f"Why: {remediation.reason}")
    print(remediation.next_step)
    return 0


def cmd_status(harness_dir: Path = Path(".harness")) -> int:
    return harness_status.main(["--harness-dir", str(harness_dir)])


def _render_plan_status(report: dict) -> str:
    if not report["enabled"]:
        return "Plan Execution\n\nStatus: disabled"

    artifact = report["plan"]
    plan_state = "present" if artifact["present"] else "missing"
    execution_state = "present" if artifact["execution_present"] else "missing"
    if artifact["fingerprint_fresh"] is True:
        freshness = "fresh"
    elif artifact["fingerprint_fresh"] is False:
        freshness = "stale"
    else:
        freshness = "unavailable"
    lines = [
        "Plan Execution",
        "",
        f"Mode: {report['mode']}",
        (
            f"Artifacts: plan {plan_state}, execution {execution_state}, "
            f"fingerprint {freshness}"
        ),
    ]
    progress = report["progress"]
    if progress is None:
        lines.append("Progress: unavailable")
    else:
        lines.extend(
            [
                f"Progress: {progress['reconciled']} / {progress['total']} reconciled",
                "",
                *(
                    f"{status:<15}{progress['statuses'][status]}"
                    for status in (
                        "COMPLETE",
                        "SKIPPED",
                        "SUPERSEDED",
                        "PENDING",
                        "IN_PROGRESS",
                        "BLOCKED",
                    )
                ),
            ]
        )
    lines.extend(
        [
            "",
            f"Next: {report['next_plan_item'] or '-'}",
            f"Final: {report['final_status'].upper()}",
        ]
    )
    if report["blockers"]:
        lines.extend(["", "Blockers:"])
        for blocker in report["blockers"]:
            source = f" [{blocker['source']}]" if blocker["source"] else ""
            lines.append(f"  {blocker['code']}{source} {blocker['message']}")
    if "items" in report:
        lines.extend(["", "Items:"])
        for item in report["items"]:
            lines.append(
                f"  {item['id']} {item['status'] or '-'} "
                f"{item['proof_branch']} {item['proof_health']}"
            )
            lines.extend(
                f"    {blocker['code']} -> {blocker['recovery'] or '-'}"
                for blocker in item["blockers"]
            )
    return "\n".join(lines)


def cmd_plan_surface_preview(args) -> int:
    """Strictly read-only: no publication admission/recovery or lock creation."""
    from .plan_surface_append import PlanSurfaceAppendError, preview_surface_append

    try:
        result = preview_surface_append(
            Path(".harness"), args.item_id, tuple(args.surface),
            reason=args.reason, decision_id=args.decision_id,
        )
    except PlanSurfaceAppendError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.plan_json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    else:
        print("PLAN_SURFACE_PREVIEW " + result["preview_sha256"])
        print("DRY_RUN_ONLY: no Plan change or write authorization executed")
    return 0


@_publication_entry
def cmd_plan_status(json_output: bool, verbose: bool = False) -> int:
    from . import plan_reporting

    harness_dir = Path(".harness")
    plan = None
    assessment = None
    try:
        task = load_task(harness_dir)
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        report = plan_reconciliation.effective_plan_reconciliation(task)
        if report["enabled"]:
            plan, execution = plan_reconciliation.load_plan_artifacts(
                harness_dir, optional=True
            )
            current = workspace.snapshot()
            assessment = plan_reconciliation.assess_plan_reconciliation_documents(
                harness_dir,
                task,
                plan,
                execution,
                head=current.head,
                workspace=current.fingerprint,
            )
            report = plan_reconciliation.plan_status_report(
                task, plan, execution, assessment
            )
        if verbose:
            if assessment is None:
                report = {**report, "items": []}
            else:
                report = plan_reporting.with_verbose_items(report, plan, assessment)
    except (
        HarnessStateError,
        OSError,
        yaml.YAMLError,
        quality_gate.InvalidHarnessState,
        plan_reconciliation.PlanArtifactError,
        decision.DecisionError,
        evidence_validator.EvidenceValidationError,
        EvidenceReferenceError,
        source_access.ContextBuildError,
        workspace.WorkspaceError,
    ) as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if json_output:
        print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    else:
        print(_render_plan_status(report))
    return 0


@_publication_entry
def cmd_plan_sync_markdown(target: str) -> int:
    from . import plan_markdown

    harness_dir = Path(".harness")
    try:
        task = load_task(harness_dir)
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        changed = plan_markdown.sync_plan_markdown(
            harness_dir, Path.cwd(), task, target
        )
    except plan_markdown.PlanMarkdownError as exc:
        print(exc.code, file=sys.stderr)
        return 1
    except (
        HarnessStateError,
        OSError,
        yaml.YAMLError,
        quality_gate.InvalidHarnessState,
        plan_reconciliation.PlanArtifactError,
        decision.DecisionError,
        evidence_validator.EvidenceValidationError,
        EvidenceReferenceError,
        source_access.ContextBuildError,
        workspace.WorkspaceError,
    ) as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    print("PLAN_MARKDOWN_UPDATED" if changed else "PLAN_MARKDOWN_UNCHANGED")
    return 0


@_publication_entry
def cmd_plan_sync_fingerprint() -> int:
    try:
        changed = plan_reconciliation.sync_plan_fingerprint(Path(".harness"))
    except plan_reconciliation.PlanMutationError as exc:
        print(exc.code, file=sys.stderr)
        _print_next_step(exc.code, stream=sys.stderr)
        return 1
    except (
        OSError,
        yaml.YAMLError,
        plan_reconciliation.PlanArtifactError,
    ) as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    print("PLAN_FINGERPRINT_UPDATED" if changed else "PLAN_FINGERPRINT_UNCHANGED")
    return 0


@_publication_entry
def cmd_plan_mutation(args) -> int:
    harness_dir = Path(".harness")
    disposition = getattr(args, "plan_disposition", None)
    action = {
        "begin": "BEGIN",
        "block": "BLOCK",
        "resume": "RESUME",
        "reconcile": "RECONCILE",
        "refresh-proof": "REFRESH_PROOF",
        "upgrade-execution": "UPGRADE_EXECUTION",
    }[args.plan_command]
    request = plan_reconciliation.PlanMutationRequest(
        action=action,
        item_id=getattr(args, "item_id", None),
        disposition=disposition,
        reason=getattr(args, "reason", None),
        evidence_refs=tuple(getattr(args, "evidence", ())),
        surface_refs=tuple(getattr(args, "surface", ())),
        decision_id=getattr(args, "decision_id", None),
        replacements=tuple(getattr(args, "replacement", ())),
        auto=getattr(args, "plan_auto", False),
    )
    try:
        task = load_task(harness_dir)
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        changed = plan_reconciliation.mutate_plan_execution(
            harness_dir, task, request
        )
    except plan_reconciliation.PlanMutationError as exc:
        print(exc.code, file=sys.stderr)
        _print_next_step(exc.code, stream=sys.stderr)
        return 1
    except (
        HarnessStateError,
        OSError,
        yaml.YAMLError,
        quality_gate.InvalidHarnessState,
        plan_reconciliation.PlanArtifactError,
        decision.DecisionError,
        evidence_validator.EvidenceValidationError,
        EvidenceReferenceError,
        source_access.ContextBuildError,
        workspace.WorkspaceError,
    ) as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    print("PLAN_EXECUTION_UPDATED" if changed else "PLAN_EXECUTION_UNCHANGED")
    return 0


@_publication_entry
def cmd_architecture(args) -> int:
    """Dispatch Architecture mutations and deterministic read-only projections."""
    from harness.architecture import ArchitectureError

    harness_dir = Path(".harness")
    command = args.architecture_command
    try:
        if command == "publish":
            changed = architecture_store.publish_architecture(
                harness_dir, Path(args.source_file)
            )
            print("ARCHITECTURE_PUBLISHED" if changed else "ARCHITECTURE_UNCHANGED")
            return 0
        if command == "scope":
            changed = architecture_store.mutate_architecture_scope(
                harness_dir, args.architecture_scope_action, args.module_id
            )
            print(
                "ARCHITECTURE_SCOPE_UPDATED"
                if changed
                else "ARCHITECTURE_SCOPE_UNCHANGED"
            )
            return 0
        if command == "validate":
            report = architecture_store.validate_architecture(harness_dir)
            if args.architecture_json:
                print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                print("Architecture: VALID")
                print(f"Fingerprint: {report['fingerprint']}")
                print(f"Modules: {', '.join(report['modules']) or '-'}")
                print(f"Ownership rules: {report['ownership_rules']}")
            return 0
        if command == "resolve":
            report = architecture_store.resolve_architecture_path(
                harness_dir, args.path
            )
            if args.architecture_json:
                print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                print(f"{report['path']}: {report['status']}")
                print(f"Kind: {report['kind'] or '-'}")
                print(f"Modules: {', '.join(report['modules']) or '-'}")
                print(f"Rule: {report['rule_id'] or '-'}")
            return 0
        if command == "summary":
            report = architecture_store.summary_architecture(harness_dir)
            if args.architecture_json:
                print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                print(yaml.safe_dump(report, sort_keys=False).rstrip())
            return 0
        if command == "check":
            report = architecture_store.check_architecture(harness_dir)
            if args.architecture_json:
                print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                print(f"Architecture check: {report['status'].upper()}")
                print(
                    "Unexpected modules: "
                    + (", ".join(report["unexpected_modules"]) or "-")
                )
                print(f"Diagnostics: {len(report['diagnostics'])}")
            return 0
    except (ArchitectureError, workspace.WorkspaceError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, yaml.YAMLError, ValueError, TypeError, KeyError) as exc:
        print(f"ARCHITECTURE_OPERATION_FAILED: {exc}", file=sys.stderr)
        return 2
    print("ARCHITECTURE_COMMAND_INVALID", file=sys.stderr)
    return 2


def _alignment_completeness_issues(
    harness_dir: Path, task: dict, document: dict, requirements: dict | None = None,
) -> list[alignment.AlignmentIssue]:
    """Return closure diagnostics from canonical task, requirement, and Decision facts.

    ``requirements`` is the document this admission already schema-checked.
    Omitting it reads ``requirements.yaml`` once.
    """
    if requirements is None:
        requirements = yaml.safe_load(
            source_access.read_text(harness_dir / "requirements.yaml")
        )
    records = requirements.get("requirements", []) if isinstance(requirements, dict) else []
    decisions = decision.load_decisions(harness_dir)
    proposed = {
        record["id"]
        for record in decisions
        if record["task_id"] == task["task"]["id"] and record["status"] == "PROPOSED"
    }
    return alignment.check_completeness(
        document,
        requirement_ids={record["id"] for record in records},
        critical_requirement_ids={
            record["id"] for record in records if record.get("priority") == "must"
        },
        proposed_decision_ids=proposed,
    )


def _architecture_mode(harness_dir: Path) -> str:
    gate_path = harness_dir / "gate.yaml"
    gate = yaml.safe_load(source_access.read_text(gate_path))
    quality_gate.validate_schema(gate, "gate.schema.json", gate_path)
    return gate["gate"].get("architecture", {}).get("mode", "off")


def _architecture_freeze_facts(
    harness_dir: Path,
    task: dict,
    *,
    require_existing_v2: bool,
) -> alignment.ArchitectureFreezeFacts:
    """Resolve facts after required-mode seal compatibility precheck."""
    from harness.architecture import ArchitectureError, architecture_fingerprint

    mode = _architecture_mode(harness_dir)
    if mode == "off":
        return alignment.ArchitectureFreezeFacts("off", None, ())
    if require_existing_v2:
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if not source_access.is_file(sealed_path):
            raise alignment.AlignmentError("CONTRACT_CHANGED")
        sealed = yaml.safe_load(source_access.read_text(sealed_path))
        quality_gate.validate_schema(
            sealed, "alignment-freeze.schema.json", sealed_path
        )
        if (
            sealed["version"] not in {2, 3}
            or sealed["task_id"] != task.get("task", {}).get("id")
            or sealed["architecture_mode"] != "required"
        ):
            raise alignment.AlignmentError("CONTRACT_CHANGED")
    scope = task.get("scope") or {}
    if "modules" not in scope:
        if require_existing_v2:
            raise alignment.AlignmentError("CONTRACT_CHANGED")
        raise ArchitectureError("ARCHITECTURE_SCOPE_DECLARATION_REQUIRED")
    declared = tuple(scope["modules"])
    if require_existing_v2 and sorted(sealed["declared_modules"]) != sorted(declared):
        raise alignment.AlignmentError("CONTRACT_CHANGED")
    model = architecture_store.load_architecture(harness_dir, required=True)
    assert model is not None
    known = {module.id for module in model.modules}
    if not set(declared) <= known:
        raise ArchitectureError("ARCHITECTURE_SCOPE_INVALID")
    return alignment.ArchitectureFreezeFacts(
        "required", architecture_fingerprint(model), declared
    )


def _read_only_alignment_readiness(harness_dir: Path, task: dict, document: dict):
    """Return closure/seal diagnostics without bootstrap or artifact mutation."""
    issues = _alignment_completeness_issues(harness_dir, task, document)
    decisions = decision.load_decisions(harness_dir)
    alignment.validate_freeze(document)
    sealed = harness_dir / "alignment-freeze.yaml"
    if not source_access.exists(sealed):
        return [*issues, alignment.AlignmentIssue("CONTRACT_CHANGED", "alignment.yaml")]
    facts = _architecture_freeze_facts(
        harness_dir, task, require_existing_v2=True
    ) if _architecture_mode(harness_dir) == "required" else alignment.ArchitectureFreezeFacts("off", None, ())
    impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
    return [
        *issues,
        *alignment.sealed_freeze_drift(
            harness_dir,
            document,
            decisions=decisions,
            boundary_refs=current_boundary_refs(document, impact.get("impact", {})),
            bootstrap_legacy_off=False,
            architecture_facts=facts,
        ),
    ]


def _alignment_next_action(issues: list[alignment.AlignmentIssue]) -> str:
    codes = {issue.code for issue in issues}
    if any(blocker_module.is_user_authority_blocker(code) for code in codes) or "OPEN_DECISION" in codes:
        return "stop and wait: USER_AUTHORITY_REQUIRED"
    if "OPEN_LOOP" in codes:
        return "clear open_loops in alignment.yaml, then harness align check"
    return "repair alignment.yaml, then harness align check"


def _print_authority_halt(code: str) -> None:
    """Stop signal for the agent. Not a Gate convergence decision."""
    print("POLICY: USER_AUTHORITY_REQUIRED", file=sys.stderr)
    print("DIRECTIVE: HALT_AND_WAIT", file=sys.stderr)
    print(code, file=sys.stderr)


def _architecture_preflight_guidance(state: str, *, authority: bool) -> str:
    if authority:
        return {
            "SPECIFYING": "repair contract in SPECIFYING, then harness align freeze",
            "IMPLEMENTING": "harness transition SPECIFYING --reason SCOPE_DRIFT",
            "VERIFYING": "harness transition IMPLEMENTING, then enter SPECIFYING",
            "REVIEWING": "harness review outcome VERIFICATION_GAP --reason-code ARCHITECTURE_SCOPE_INCOMPLETE",
            "PLANNED": "harness task recover",
            "GATING": "harness gate, then after ESCALATED use harness task new",
            "BLOCKED": "harness resume",
            "REPRODUCING": "complete Finding lifecycle before recovery",
            "FIXING": "complete fix, then harness transition VERIFYING",
            "CONVERGED": "harness task recover",
            "DONE": "harness task new",
            "ESCALATED": "harness task new",
        }.get(state, "advance to SPECIFYING through legal transitions")
    return {
        "SPECIFYING": "repair Architecture and run harness align freeze",
        "IMPLEMENTING": "harness transition SPECIFYING --reason SCOPE_DRIFT",
        "VERIFYING": "harness transition IMPLEMENTING, then enter SPECIFYING",
        "REVIEWING": "harness review outcome VERIFICATION_GAP --reason-code ARCHITECTURE_SCOPE_INCOMPLETE",
        "GATING": "harness gate, then harness resume",
        "BLOCKED": "harness resume",
        "PLANNED": "harness transition IMPLEMENTING, then harness transition SPECIFYING --reason SCOPE_DRIFT",
        "CONVERGED": "harness transition DONE, then harness task new",
        "DONE": "harness task new",
        "ESCALATED": "harness task new",
    }.get(state, "advance to SPECIFYING through legal transitions")


def _print_preflight_failure(blockers) -> None:
    authority = next(
        (item for item in blockers if blocker_module.is_user_authority_blocker(item.code)),
        None,
    )
    state = load_task(Path(".harness")).get("state")
    if authority is not None:
        _print_authority_halt(authority.code)
        print(
            f"Next: {_architecture_preflight_guidance(state, authority=True)}",
            file=sys.stderr,
        )
        return
    architecture_blocked = any(
        item.code.startswith("ARCHITECTURE_") for item in blockers
    )
    print(
        "GATE_PREFLIGHT_BLOCKED"
        if architecture_blocked
        else "GATE_PREFLIGHT_MISSING_EVIDENCE",
        file=sys.stderr,
    )
    for blocker in blockers:
        print(f"- {blocker.code}: {blocker.message}", file=sys.stderr)
    if architecture_blocked:
        print(
            f"Next: {_architecture_preflight_guidance(state, authority=False)}",
            file=sys.stderr,
        )


def _print_alignment_freeze_blocked(issues: list[alignment.AlignmentIssue]) -> None:
    """Print freeze rejection diagnostics without Guard directives."""
    print("ALIGNMENT_BLOCKED", file=sys.stderr)
    for issue in issues:
        print(f"  {issue.subject_id or 'ALIGNMENT'}: {issue.code}", file=sys.stderr)
    print(f"Next: {_alignment_next_action(issues)}", file=sys.stderr)


def _print_alignment_blocked(issues: list[alignment.AlignmentIssue]) -> None:
    authority = next(
        (
            issue for issue in issues
            if issue.code == "OPEN_DECISION"
            or blocker_module.is_user_authority_blocker(issue.code)
        ),
        None,
    )
    if authority:
        _print_authority_halt(authority.code)
    print("ALIGNMENT_BLOCKED", file=sys.stderr)
    for issue in issues:
        print(f"  {issue.subject_id or 'ALIGNMENT'}: {issue.code}", file=sys.stderr)
    if authority is None:
        print(f"Next: {_alignment_next_action(issues)}", file=sys.stderr)


@_publication_entry
def cmd_align(command: str, *, reason: str | None = None) -> int:
    """Bootstrap or inspect one Alignment artifact without workflow changes."""
    harness_dir = Path(".harness")
    path = harness_dir / "alignment.yaml"
    if command == "init":
        if source_access.exists(path):
            print("ALIGNMENT_EXISTS", file=sys.stderr)
            return 1
        task = load_task(harness_dir)
        requirements = yaml.safe_load(source_access.read_text(harness_dir / "requirements.yaml"))
        records = requirements.get("requirements", [])
        acs = [
            {"id": f"AC-{index:03d}", "description": record["statement"], "requirement_ids": [record["id"]]}
            for index, record in enumerate(records, 1)
        ]
        document = {
            "version": 1, "task_id": task["task"]["id"],
            "goal": {"summary": task["task"]["title"] or "Alignment draft"},
            "scope": {"in": ["task contract"], "out": ["unspecified"]},
            "non_goals": [], "boundaries": [], "constraints": [], "assumptions": [],
            "acceptance_criteria": acs, "implementation_surfaces": [], "verification": [],
            "decision_ids": [], "interface_contract_ids": [], "open_questions": [],
            "open_decisions": [], "open_loops": [],
            "freeze": {"frozen": False, "frozen_at": None, "contract_hash": None},
        }
        transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
        print("ALIGNMENT_DRAFT_CREATED")
        return 0
    try:
        document = alignment.load_alignment(harness_dir)
    except alignment.AlignmentError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if command == "revise":
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if not reason or not reason.strip():
            print("ALIGNMENT_REVISION_REASON_REQUIRED", file=sys.stderr)
            return 2
        try:
            task = load_task(harness_dir)
            if task.get("state") in {"DONE", "CONVERGED"}:
                print("ALIGNMENT_REVISION_NOT_ALLOWED", file=sys.stderr)
                return 1
            if not document["freeze"]["frozen"] or not source_access.exists(sealed_path):
                print("ALIGNMENT_NOT_FROZEN", file=sys.stderr)
                return 1
            document.setdefault("revisions", []).append(
                {
                    "reason": reason,
                    "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
                    "previous_contract_hash": document["freeze"]["contract_hash"],
                }
            )
            document["freeze"] = {
                "frozen": False, "frozen_at": None, "contract_hash": None
            }
            quality_gate.validate_schema(document, "alignment.schema.json", path)
            staged = transaction.stage(
                harness_dir,
                [
                    transaction.StagedArtifact(
                        "alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode()
                    )
                ],
            )
            transaction.publish(
                harness_dir,
                staged,
                replace_paths=frozenset({"alignment.yaml"}),
                delete_paths=frozenset({"alignment-freeze.yaml"}),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"ALIGNMENT_REVISION_FAILED: {exc}", file=sys.stderr)
            return 2
        print("ALIGNMENT_REVISED")
        return 0
    if command == "freeze":
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if document["freeze"]["frozen"] or source_access.exists(sealed_path):
            print("ALIGNMENT_ALREADY_FROZEN", file=sys.stderr)
            return 1
        try:
            import hashlib

            from .context.freshness import capture, digest, require_fresh

            def capture_freeze_inputs():
                versions = capture(harness_dir)
                # Context versions Decision membership/index, not every raw body.
                versions['freeze_decision_records'] = {
                    member.name: hashlib.sha256(source_access.read_regular_bytes_beneath(
                        member.absolute(), harness_dir.absolute()
                    )).hexdigest()
                    for member in source_access.members(harness_dir / 'decisions', 'DEC-*.yaml')
                }
                return versions

            before = capture_freeze_inputs()
            original_alignment = source_access.read_regular_bytes_beneath(
                path.absolute(), harness_dir.absolute()
            )
            if yaml.safe_load(original_alignment) != document:
                raise alignment.AlignmentError("CONTEXT_STALE")
            task = load_task(harness_dir)
            decisions = decision.load_decisions(harness_dir)
            issues = _alignment_completeness_issues(harness_dir, task, document)
            if issues:
                _print_alignment_freeze_blocked(issues)
                return 1
            impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
            facts = _architecture_freeze_facts(
                harness_dir, task, require_existing_v2=False
            )
            document["freeze"] = {
                "frozen": True,
                "frozen_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "contract_hash": None,
            }
            document["freeze"]["contract_hash"] = alignment.contract_hash(document)
            boundary_refs = current_boundary_refs(document, impact.get("impact", {}))
            from ._scope_replay import SCOPE_FILES, freeze_scope_facts

            # These are untrusted candidate facts, not an authority verdict.
            # Strict replay below must see the complete prospective freeze.
            candidate_scope = None
            if any(source_access.exists(harness_dir / name) for name in SCOPE_FILES):
                scope_seal_path = harness_dir / 'test-scope-seal.yaml'
                scope_seal = yaml.safe_load(source_access.read_text(scope_seal_path))
                try:
                    quality_gate.validate_schema(scope_seal, 'test-scope-seal.schema.json', scope_seal_path)
                except quality_gate.InvalidHarnessState as exc:
                    raise alignment.AlignmentError('ALIGNMENT_FREEZE_INVALID') from exc
                candidate_scope = {
                    'baseline_hash': scope_seal['baseline_hash'],
                    'origin_decisions': scope_seal['origin_decisions'],
                }
            record = alignment.freeze_record(
                document,
                decisions=decisions,
                boundary_refs=boundary_refs,
                architecture_mode=facts.mode,
                architecture_fingerprint=facts.fingerprint,
                declared_modules=facts.declared_modules,
                test_scope=candidate_scope,
            )
            quality_gate.validate_schema(record, "alignment-freeze.schema.json", sealed_path)
            artifacts = (
                transaction.StagedArtifact("alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode()),
                transaction.StagedArtifact("alignment-freeze.yaml", yaml.safe_dump(record, sort_keys=False).encode()),
            )
            expected = {**before, 'files': dict(before['files']),
                        'declared_files': dict(before['declared_files'])}
            for artifact in artifacts:
                version = 'sha256:' + hashlib.sha256(artifact.content).hexdigest()
                expected['files'][artifact.relative_path] = version
                reference = f'{harness_dir.name}/{artifact.relative_path}'
                if reference in expected['declared_files']:
                    expected['declared_files'][reference] = version
            expected['control_plane_hash'] = digest(expected['files'])

            def validate_candidate():
                # Own active journal is expected here; no ordinary re-admission.
                for _ in range(2):
                    require_fresh(expected, capture_freeze_inputs())
                    if freeze_scope_facts(harness_dir) != candidate_scope:
                        raise alignment.AlignmentError('ALIGNMENT_FREEZE_INVALID')

            staged = transaction.stage(harness_dir, list(artifacts))
            require_fresh(before, capture_freeze_inputs())
            transaction.publish(
                harness_dir, staged, replace_paths=frozenset({"alignment.yaml"}),
                expected_sources={'alignment.yaml': original_alignment, 'alignment-freeze.yaml': None},
                expected_artifacts=artifacts, after_publish=validate_candidate, durable=True,
            )
        except (alignment.AlignmentError, decision.DecisionError, ValueError, KeyError, TypeError) as exc:
            print(f"ALIGNMENT_FREEZE_INVALID: {exc}", file=sys.stderr)
            return 2
        except yaml.YAMLError:
            # Parser diagnostics can contain the rejected source payload.
            print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"ALIGNMENT_FREEZE_FAILED: {exc}", file=sys.stderr)
            return 2
        print("ALIGNMENT_FROZEN")
        return 0
    if command == "status":
        if not document["freeze"]["frozen"]:
            print("Alignment: BLOCKED")
            print("Freeze: UNFROZEN")
            return 0
        try:
            issues = _read_only_alignment_readiness(
                harness_dir, load_task(harness_dir), document
            )
        except (alignment.AlignmentError, decision.DecisionError, ValueError) as exc:
            frozen_hash = document["freeze"].get("contract_hash")
            if (
                frozen_hash and frozen_hash != alignment.contract_hash(document)
            ) or str(exc) == "CONTRACT_CHANGED":
                _print_authority_halt("CONTRACT_CHANGED")
            print("Alignment: BLOCKED")
            print(str(exc), file=sys.stderr)
            return 1
        if issues:
            print("Alignment: BLOCKED")
            _print_alignment_blocked(issues)
            return 1
        print("Alignment: READY")
        print("Freeze: FROZEN")
        return 0
    if command == "diff":
        if not document["freeze"]["frozen"]:
            print("ALIGNMENT_UNFROZEN", file=sys.stderr)
            return 1
        try:
            decisions = decision.load_decisions(harness_dir)
            impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
            issues = alignment.sealed_freeze_drift(
                harness_dir,
                document,
                decisions=decisions,
                boundary_refs=current_boundary_refs(document, impact.get("impact", {})),
                bootstrap_legacy_off=False,
                architecture_facts=_architecture_freeze_facts(
                    harness_dir, load_task(harness_dir), require_existing_v2=True
                ) if _architecture_mode(harness_dir) == "required" else alignment.ArchitectureFreezeFacts("off", None, ()),
            )
        except alignment.AlignmentError as exc:
            stored = document["freeze"].get("contract_hash")
            if (
                stored and stored != alignment.contract_hash(document)
            ) or str(exc) == "CONTRACT_CHANGED":
                _print_authority_halt("CONTRACT_CHANGED")
                return 1
            print(str(exc), file=sys.stderr)
            return 1
        except (decision.DecisionError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        current = alignment.contract_hash(document)
        print(f"Frozen: {document['freeze']['contract_hash']}")
        print(f"Current: {current}")
        if issues:
            _print_alignment_blocked(issues)
            return 1
        return 0
    task = load_task(harness_dir)
    try:
        issues = _read_only_alignment_readiness(
            harness_dir, task, document
        )
    except (alignment.AlignmentError, decision.DecisionError, ValueError) as exc:
        code = str(exc)
        frozen_hash = document["freeze"].get("contract_hash")
        changed = bool(frozen_hash and frozen_hash != alignment.contract_hash(document))
        label = "CONTRACT_CHANGED" if changed or code == "CONTRACT_CHANGED" else "ALIGNMENT_FREEZE_INVALID"
        if label == "CONTRACT_CHANGED":
            _print_authority_halt(label)
        print("ALIGNMENT_BLOCKED", file=sys.stderr)
        print(f"  {label}: {exc}", file=sys.stderr)
        if label != "CONTRACT_CHANGED":
            print("Next: repair alignment.yaml, then harness align check", file=sys.stderr)
        return 1
    if issues:
        _print_alignment_blocked(issues)
        return 1
    print("ALIGNMENT_READY")
    return 0


def _decision_document(args) -> dict:
    fields = ('topic', 'question', 'context', 'option', 'recommend', 'reason', 'tradeoff', 'scope', 'constraint')
    filename = getattr(args, 'source_file', None)
    if filename is not None:
        if any(getattr(args, field, None) for field in fields):
            raise ValueError('DECISION_PROPOSAL_ARGUMENTS_INVALID')
        path = Path(filename).absolute()
        document = yaml.safe_load(source_access.read_regular_bytes_beneath(path, path.parent))
        allowed = {'topic', 'question', 'context', 'options', 'recommendation', 'scope', 'constraints'}
        if not isinstance(document, dict) or set(document) != allowed:
            raise ValueError('DECISION_PROPOSAL_INVALID')
        return document
    if any(not getattr(args, field, None) for field in fields[:6]):
        raise ValueError('DECISION_PROPOSAL_ARGUMENTS_INVALID')
    options = []
    for value in args.option:
        option_id, separator, description = value.partition("=")
        if not separator or not option_id or not description:
            raise ValueError("DECISION_OPTION_INVALID")
        options.append({"id": option_id, "description": description})
    return {
        "topic": args.topic,
        "question": args.question,
        "context": args.context,
        "options": options,
        "recommendation": {
            "option": args.recommend,
            "reasons": args.reason,
            "tradeoffs": args.tradeoff,
        },
        "scope": args.scope,
        "constraints": args.constraint,
    }


@_publication_entry
def cmd_decision(args) -> int:
    """Route decision commands without leaking schema errors through CLI."""
    import yaml

    harness_dir = Path(".harness")
    try:
        if args.decision_command == "propose":
            record = decision.propose(harness_dir, _decision_document(args))
        elif args.decision_command == "accept":
            record = decision.load_decision(harness_dir, args.id)
            source = args.source or (
                "accepted_recommendation"
                if args.option == record["recommendation"]["option"]
                else "user_override"
            )
            record = decision.accept(harness_dir, args.id, args.option, source)
        elif args.decision_command == "reject":
            record = decision.reject(harness_dir, args.id, args.reason)
        elif args.decision_command == "supersede":
            _, record = decision.supersede(
                harness_dir, args.id, _decision_document(args)
            )
        elif args.decision_command == "reindex":
            decision.reindex(harness_dir)
            print("OK: decision index rebuilt")
            return 0
        elif args.decision_command == "list":
            print(yaml.safe_dump(decision.load_decisions(harness_dir), sort_keys=False))
            return 0
        elif args.decision_command == "show":
            print(
                yaml.safe_dump(
                    decision.load_decision(harness_dir, args.id), sort_keys=False
                )
            )
            return 0
        else:
            print("DECISION_COMMAND_INVALID", file=sys.stderr)
            return 2
    except (OSError, yaml.YAMLError):
        print('DECISION_PROPOSAL_SOURCE_INVALID', file=sys.stderr)
        return 2
    except (decision.DecisionError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"OK: {record['id']} {record['status']}")
    return 0


@_publication_entry
def cmd_interface(args) -> int:
    """Route external interface contract commands."""
    import yaml

    domain = interface_contract
    harness_dir = Path(".harness")
    try:
        if args.interface_command == "declare":
            record = domain.declare(
                harness_dir,
                {
                    "name": args.name,
                    "kind": args.kind,
                    "visibility": "external",
                    "consumers": args.consumer,
                    "inputs": {"description": args.input},
                    "outputs": {"description": args.output},
                    "errors": {"description": args.error},
                    "compatibility": {
                        "classification": args.compatibility,
                        "rationale": args.rationale,
                        "migration": args.migration,
                    },
                    "versioning": {"required": False, "strategy": None},
                    "observability": {"contract": "observability.yaml"},
                    "decision_refs": args.decision_ref,
                    "verification": [],
                },
            )
        elif args.interface_command == "verify":
            record = domain.verify(harness_dir, args.id, args.evidence)
        elif args.interface_command == "approve-breaking":
            record = domain.approve_breaking(harness_dir, args.id, args.reason)
        elif args.interface_command == "list":
            print(
                yaml.safe_dump(
                    domain.load_interface_contracts(harness_dir), sort_keys=False
                )
            )
            return 0
        elif args.interface_command == "show":
            print(
                yaml.safe_dump(
                    domain.load_interface_contract(harness_dir, args.id),
                    sort_keys=False,
                )
            )
            return 0
        else:
            print("INTERFACE_COMMAND_INVALID", file=sys.stderr)
            return 2
    except domain.InterfaceContractError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"OK: {record['id']} {record['status']}")
    return 0


def _record_contract_change(
    harness_dir: Path, task: dict, document: dict, *, reason_code: str, boundary_ref: str
) -> None:
    """Persist one auditable contract-change proposal for current task."""
    directory = harness_dir / "findings"
    paths = list(source_access.members(directory, "FND-*.yaml"))
    existing = [yaml.safe_load(source_access.read_text(path)) for path in paths]
    expected_hash = document["freeze"]["contract_hash"]
    actual_hash = alignment.contract_hash(document)
    kinds = {"SCOPE_DRIFT_API": "interface", "SCOPE_DRIFT_PERMISSION": "permission", "SCOPE_DRIFT_PERSISTENCE": "persistence"}
    kind = kinds.get(reason_code)
    direction = None
    if kind:
        sealed = yaml.safe_load(source_access.read_text(harness_dir / "alignment-freeze.yaml"))
        impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
        direction = (
            boundary_ref in sealed["boundary_refs"][kind],
            boundary_ref in current_boundary_refs(document, impact.get("impact", {}))[kind],
        )
    open_finding = next(
        (
            item
            for item in existing
            if isinstance(item, dict)
            and item.get("category") == "alignment"
            and item.get("status") not in {"CLOSED", "REJECTED"}
            and item.get("task_id") == document["task_id"]
            and item.get("reason_code") == reason_code
            and item.get("boundary_ref") == boundary_ref
            and item.get("expected_hash") == expected_hash
            and item.get("actual_hash") == actual_hash
            and (direction is None or (
                item.get("expected_boundary_present"), item.get("actual_boundary_present")
            ) == direction)
        ),
        None,
    )
    if open_finding is not None:
        return
    existing_ids = [int(path.stem.removeprefix("FND-")) for path in paths]
    finding = {
        "id": f"FND-{max(existing_ids, default=0) + 1:03d}",
        "category": "alignment",
        "task_id": document["task_id"],
        "type": "contract_changed",
        "severity": "blocking",
        "status": "PROPOSED",
        "detected_during": "IMPLEMENTING",
        "expected_hash": expected_hash,
        "actual_hash": actual_hash,
        "reason_code": reason_code,
        "boundary_ref": boundary_ref,
    }
    if direction is not None:
        finding["expected_boundary_present"], finding["actual_boundary_present"] = direction
    quality_gate.validate_schema(
        finding, "alignment-finding.schema.json", directory / f"{finding['id']}.yaml"
    )
    transaction.atomic_write(
        directory / f"{finding['id']}.yaml", yaml.safe_dump(finding, sort_keys=False).encode()
    )


def _specifying_contract_admission(harness_dir: Path, task: dict) -> list[str]:
    """Return deterministic pre-PLANNED contract diagnostics."""
    requirements_path = harness_dir / "requirements.yaml"
    invariants_path = harness_dir / "invariants.yaml"
    requirements = yaml.safe_load(requirements_path.read_text(encoding="utf-8"))
    invariants = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
    quality_gate.validate_schema(requirements, "requirement.schema.json", requirements_path)
    quality_gate.validate_schema(invariants, "invariant.schema.json", invariants_path)
    document = alignment.load_alignment(harness_dir)
    issues = _alignment_completeness_issues(harness_dir, task, document, requirements)
    diagnostics = [f"{issue.subject_id or 'ALIGNMENT'}: {issue.code}" for issue in issues]
    for records, key in ((requirements["requirements"], "test_plan"), (invariants["invariants"], "test_plan")):
        for record in records:
            for case in record.get(key, {}).get("cases", []):
                if case.get("strategy") != "manual" and not case.get("tests"):
                    diagnostics.append(f"{record['id']}/{case['id']}: TEST_BINDING_REQUIRED")
    return diagnostics


@_publication_entry(committed_success=True)
def cmd_transition(target: str, *, reason: str | None = None) -> int:
    harness_dir = Path(".harness")
    task_source = (
        source_access.read_regular_bytes_beneath(harness_dir / "current-task.yaml", harness_dir)
        if target == "SPECIFYING" else None
    )
    task = load_task(harness_dir)
    current = task.get("state")
    profile = (task.get("risk") or {}).get("profile")
    if target == "GATING" and current != "REVIEWING":
        try:
            status, blockers = quality_gate.run_gate(harness_dir, allow_preflight=True)
        except quality_gate.AlignmentRepairRequired as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except (*quality_gate.gate_command_errors(), RecursionError) as exc:
            print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
            return 2
        if status != "PASS":
            _print_preflight_failure(blockers)
            return 1
    if target not in state_machine.STATES:
        print(f"unknown target state: {target!r}", file=sys.stderr)
        return 2
    # Reject malformed task identity/state before any business logic fires.
    try:
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if target in {'VERIFYING', 'REVIEWING', 'GATING', 'CONVERGED', 'DONE'}:
        from ._scope_replay import assess_test_scope_retirements

        scope_blockers = assess_test_scope_retirements(harness_dir)
        if scope_blockers:
            _print_preflight_failure(scope_blockers)
            return 1
    if current == "IMPLEMENTING" and target == "VERIFYING" and profile in {"STANDARD", "STRICT"}:
        try:
            document = alignment.load_alignment(harness_dir)
            alignment.validate_freeze(document)
            impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
            decisions = decision.load_decisions(harness_dir)
            current_refs = current_boundary_refs(document, impact.get("impact", {}))
            mode = _architecture_mode(harness_dir)
            facts = _architecture_freeze_facts(
                harness_dir, task, require_existing_v2=mode == "required"
            )
            sealed_path = harness_dir / "alignment-freeze.yaml"
            if not source_access.exists(sealed_path):
                alignment.validate_sealed_freeze(
                    harness_dir,
                    document,
                    decisions=decisions,
                    boundary_refs=legacy_boundary_baseline(document),
                    bootstrap_legacy_off=mode == "off",
                    architecture_facts=facts,
                )
            drift = alignment.sealed_freeze_drift(
                harness_dir,
                document,
                decisions=decisions,
                boundary_refs=current_refs,
                bootstrap_legacy_off=False,
                architecture_facts=facts,
            )
            if drift:
                for issue in drift:
                    _record_contract_change(
                        harness_dir, task, document,
                        reason_code=issue.code,
                        boundary_ref=issue.subject_id or "alignment.yaml",
                    )
                _print_authority_halt(drift[0].code)
                print(
                    "CONTRACT_CHANGED" if drift[0].code == "CONTRACT_CHANGED" else "SCOPE_DRIFT",
                    file=sys.stderr,
                )
                return 1
        except alignment.AlignmentError as exc:
            try:
                document = alignment.load_alignment(harness_dir)
                freeze = document["freeze"]
            except (alignment.AlignmentError, KeyError, TypeError):
                document = None
                freeze = {}
            unfrozen = not (
                freeze.get("frozen") and freeze.get("frozen_at")
            )
            if unfrozen:
                print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
                print(str(exc), file=sys.stderr)
                return 1
            stored = freeze.get("contract_hash")
            changed = bool(stored and stored != alignment.contract_hash(document))
            if changed or str(exc) == "CONTRACT_CHANGED":
                _record_contract_change(
                    harness_dir, task, document,
                    reason_code="CONTRACT_CHANGED", boundary_ref="alignment.yaml",
                )
                _print_authority_halt("CONTRACT_CHANGED")
            elif blocker_module.is_user_authority_blocker(str(exc)):
                _print_authority_halt(str(exc))
            else:
                print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
                print(str(exc), file=sys.stderr)
            return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if profile == "STRICT":
            try:
                plan_blockers = plan_reconciliation.validate_plan_verification_entry(
                    harness_dir, task
                )
            except (
                plan_reconciliation.PlanArtifactError,
                decision.DecisionError,
                ValueError,
            ) as exc:
                print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
                return 2
            if plan_blockers:
                print("PLAN_RECONCILIATION_BLOCKED", file=sys.stderr)
                for blocker in plan_blockers:
                    source = blocker.source or "PLAN"
                    print(f"  {source}: {blocker.code}", file=sys.stderr)
                return 1
    if current == "CREATED" and target != "CLASSIFIED":
        print("TASK_CLASSIFICATION_REQUIRED", file=sys.stderr)
        return 1
    if current == "CLASSIFIED" and (
        (profile == "FAST" and target != "IMPLEMENTING")
        or (profile in {"STANDARD", "STRICT"} and target != "SPECIFYING")
    ):
        print("PROFILE_ENTRY_STATE_REQUIRED", file=sys.stderr)
        return 1
    if current == "CLASSIFIED" and profile == "FAST" and target == "IMPLEMENTING":
        proposed = [
            record
            for record in decision.load_decisions(harness_dir)
            if record["task_id"] == task["task"]["id"] and record["status"] == "PROPOSED"
        ]
        if proposed:
            print("OPEN_DECISION", file=sys.stderr)
            _print_authority_halt("OPEN_DECISION")
            return 1
        alignment_path = harness_dir / "alignment.yaml"
        if not source_access.exists(alignment_path):
            document = {
                "version": 1,
                "task_id": task["task"]["id"],
                "goal": {"summary": task["task"]["title"] or "FAST task"},
                "scope": {"in": ["bounded change"], "out": ["unrelated behavior"]},
                "non_goals": ["full alignment"],
                "boundaries": [], "constraints": [], "assumptions": [],
                "acceptance_criteria": [{"id": "AC-001", "description": "bounded change works", "requirement_ids": []}],
                "implementation_surfaces": [{"id": "SURFACE-001", "acceptance_criteria": ["AC-001"], "paths": [], "seam": "bounded change"}],
                "verification": [{"id": "VER-001", "acceptance_criteria": ["AC-001"], "method": "test", "expected_evidence": "FAST verification evidence"}],
                "decision_ids": [], "interface_contract_ids": [], "open_questions": [], "open_decisions": [], "open_loops": [],
                "freeze": {"frozen": False, "frozen_at": None, "contract_hash": None},
            }
            transaction.atomic_write(alignment_path, yaml.safe_dump(document, sort_keys=False).encode())
    if current == "BLOCKED":
        print("RESUME_REQUIRED: use harness resume", file=sys.stderr)
        return 1
    if current == "IMPLEMENTING" and target == "SPECIFYING":
        allowed_realign_reasons = {
            "CONTRACT_CHANGED",
            "SCOPE_DRIFT",
            "NEW_REQUIRED_DECISION",
        }
        if reason not in allowed_realign_reasons:
            print("REALIGN_REASON_REQUIRED", file=sys.stderr)
            return 1
        if profile == "FAST":
            print("RISK_ESCALATION_REQUIRED", file=sys.stderr)
            print(
                f"harness task escalate Q2 --reason {reason}", file=sys.stderr
            )
            return 1
    if current == "REPRODUCING" and target == "REVIEWING":
        try:
            fixed = [
                finding
                for finding in _findings(harness_dir)
                if finding.get("status") == "FIXED"
            ]
        except _EXPECTED_COMMAND_ERRORS:
            print("FINDING_STATE_INVALID", file=sys.stderr)
            return 2
        if fixed:
            print(
                f"FINDING_REVIEW_RESUME_REQUIRED: use harness finding resume-review {fixed[0]['id']}",
                file=sys.stderr,
            )
            return 1
    if current == "REVIEWING" and target in {"GATING", "VERIFYING", "REPRODUCING"}:
        print("REVIEW_OUTCOME_REQUIRED: use harness review outcome", file=sys.stderr)
        return 1
    if current == "GATING" and target in {"CONVERGED", "BLOCKED"}:
        print("GATE_DECISION_REQUIRED: use harness gate", file=sys.stderr)
        return 1
    if current == "CONVERGED" and target == "DONE":
        try:
            status, _ = quality_gate.run_gate(harness_dir, allow_converged=True)
        except quality_gate.AlignmentRepairRequired as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except quality_gate.gate_command_errors() as exc:
            print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
            return 2
        if status != "PASS":
            print("CURRENT_GATE_PASS_REQUIRED", file=sys.stderr)
            return 1
    if current == "SPECIFYING" and target == "PLANNED":
        try:
            diagnostics = _specifying_contract_admission(harness_dir, task)
        except _EXPECTED_COMMAND_ERRORS as exc:
            print(f"CONTRACT_ADMISSION_INVALID: {exc}", file=sys.stderr)
            return 1
        if diagnostics:
            print("CONTRACT_ADMISSION_BLOCKED", file=sys.stderr)
            for diagnostic in diagnostics:
                print(f"  {diagnostic}", file=sys.stderr)
            return 1
    if current == "PLANNED" and target == "IMPLEMENTING":
        decision_path = harness_dir / "evidence" / "minimal-implementation.yaml"
        try:
            minimal_decision = yaml.safe_load(decision_path.read_text(encoding="utf-8"))
            complexity.validate_minimal_decision(minimal_decision)
        except _EXPECTED_COMMAND_ERRORS as exc:
            print(f"MINIMAL_IMPLEMENTATION_REQUIRED: {exc}", file=sys.stderr)
            return 1
        if profile in {"STANDARD", "STRICT"}:
            requirements_path = harness_dir / "requirements.yaml"
            invariants_path = harness_dir / "invariants.yaml"
            try:
                requirements = yaml.safe_load(
                    requirements_path.read_text(encoding="utf-8")
                )
                invariants = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
                quality_gate.validate_schema(
                    requirements, "requirement.schema.json", requirements_path
                )
                quality_gate.validate_schema(
                    invariants, "invariant.schema.json", invariants_path
                )
                issues = test_plan.validate_test_plan(requirements, invariants)
            except _EXPECTED_COMMAND_ERRORS as exc:
                print("TEST_PLAN_BLOCKED", file=sys.stderr)
                print(f"  TEST_PLAN_SCHEMA_INVALID: {exc}", file=sys.stderr)
                print("Next: harness check admission", file=sys.stderr)
                return 1
            if issues:
                print("TEST_PLAN_BLOCKED", file=sys.stderr)
                for issue in issues:
                    subject = issue.requirement_id or issue.invariant_id or "TEST_PLAN"
                    print(f"  {subject}: {issue.code}", file=sys.stderr)
                print("Next: harness check admission", file=sys.stderr)
                return 1
            try:
                alignment_document = alignment.load_alignment(harness_dir)
                alignment_issues = _alignment_completeness_issues(
                    harness_dir, task, alignment_document, requirements
                )
            except (alignment.AlignmentError, decision.DecisionError) as exc:
                print("ALIGNMENT_BLOCKED", file=sys.stderr)
                print(f"  ALIGNMENT_INVALID: {exc}", file=sys.stderr)
                print("Next: harness check admission", file=sys.stderr)
                return 1
            if alignment_issues:
                authority = next(
                    (
                        issue for issue in alignment_issues
                        if issue.code == "OPEN_DECISION"
                        or blocker_module.is_user_authority_blocker(issue.code)
                    ),
                    None,
                )
                if authority:
                    _print_authority_halt(authority.code)
                print("ALIGNMENT_BLOCKED", file=sys.stderr)
                for issue in alignment_issues:
                    subject = issue.subject_id or "ALIGNMENT"
                    print(f"  {subject}: {issue.code}", file=sys.stderr)
                if authority is None:
                    print("Next: harness check admission", file=sys.stderr)
                return 1
            try:
                alignment.validate_freeze(alignment_document)
                impact = yaml.safe_load(source_access.read_text(harness_dir / "impact.yaml"))
                mode = _architecture_mode(harness_dir)
                facts = _architecture_freeze_facts(
                    harness_dir, task, require_existing_v2=mode == "required"
                )
                alignment.validate_sealed_freeze(
                    harness_dir,
                    alignment_document,
                    decisions=decision.load_decisions(harness_dir),
                    boundary_refs=current_boundary_refs(
                        alignment_document, impact.get("impact", {})
                    ),
                    bootstrap_legacy_off=mode == "off",
                    architecture_facts=facts,
                )
            except (alignment.AlignmentError, decision.DecisionError, ValueError) as exc:
                code = str(exc)
                if blocker_module.is_user_authority_blocker(code):
                    _print_authority_halt(code)
                    print("ALIGNMENT_BLOCKED", file=sys.stderr)
                    print(f"  {code}: {exc}", file=sys.stderr)
                    return 1
                print("ALIGNMENT_BLOCKED", file=sys.stderr)
                print(f"  ALIGNMENT_FREEZE_INVALID: {exc}", file=sys.stderr)
                print("Next: harness check admission", file=sys.stderr)
                return 1
            if plan_reconciliation.effective_plan_reconciliation(task)["enabled"]:
                try:
                    plan_issues = plan_reconciliation.validate_plan_initialization(
                        harness_dir, task
                    )
                except plan_reconciliation.PlanArtifactError as exc:
                    print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
                    return 2
                if plan_issues:
                    print("PLAN_RECONCILIATION_BLOCKED", file=sys.stderr)
                    for issue in plan_issues:
                        print(f"  {issue.code}: {issue.message}", file=sys.stderr)
                    return 1
    if current == "VERIFYING" and target == "GATING" and profile != "FAST":
        print(
            "REVIEW_OUTCOME_REQUIRED: STANDARD/STRICT tasks must use review outcome",
            file=sys.stderr,
        )
        return 1
    if current == "VERIFYING" and target == "REVIEWING" and profile != "FAST":
        try:
            status, blockers = quality_gate.run_gate(harness_dir, allow_preflight=True)
        except quality_gate.AlignmentRepairRequired as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except (*quality_gate.gate_command_errors(), RecursionError) as exc:
            print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
            return 2
        if status != "PASS":
            _print_preflight_failure(blockers)
            return 1
        review_path = harness_dir / "evidence" / "complexity-review.json"
        try:
            review = json.loads(review_path.read_text(encoding="utf-8"))
            fingerprint = collect_evidence.workspace_fingerprint()
            evidence_validator.validate_evidence(
                review,
                current_head=quality_gate.git_head(),
                current_workspace=fingerprint,
                expected_success=True,
            )
        except _EXPECTED_COMMAND_ERRORS as exc:
            print(f"COMPLEXITY_REVIEW_REQUIRED: {exc}", file=sys.stderr)
            return 1
    if target == "VERIFYING" and profile != "FAST":
        _, impact = _impact()
        plan = impact["impact"]
        if not plan.get("required_tests"):
            print(
                "IMPACT_ANALYSIS_REQUIRED: impact.required_tests is empty",
                file=sys.stderr,
            )
            return 1
    if target not in state_machine.STATES or current not in state_machine.STATES:
        print(
            f"unknown state (current={current!r}, target={target!r})", file=sys.stderr
        )
        return 2
    try:
        state_machine.require_legal(current, target)
    except state_machine.InvalidTransition as exc:
        print(exc)
        return 1
    task["state"] = target
    if current == "IMPLEMENTING" and target == "SPECIFYING":
        alignment_path = harness_dir / "alignment.yaml"
        seal_path = harness_dir / "alignment-freeze.yaml"
        original_alignment = (
            source_access.read_regular_bytes_beneath(alignment_path, harness_dir)
            if source_access.exists(alignment_path) else None
        )
        original_seal = (
            source_access.read_regular_bytes_beneath(seal_path, harness_dir)
            if source_access.exists(seal_path) else None
        )
        try:
            document = alignment.load_alignment(harness_dir)
        except alignment.AlignmentError:
            document = None  # SPECIFYING is recovery point for malformed drafts.
        artifacts = [transaction.StagedArtifact(
            "current-task.yaml", yaml.safe_dump(task, sort_keys=False).encode(), replace=True
        )]
        expected = {"current-task.yaml": task_source, "alignment-freeze.yaml": original_seal}
        if document is not None:
            document["freeze"] = {
                "frozen": False, "frozen_at": None, "contract_hash": None
            }
            artifacts.append(transaction.StagedArtifact(
                "alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode(), replace=True
            ))
            expected["alignment.yaml"] = original_alignment
        staged = transaction.stage(harness_dir, artifacts)
        outcome = transaction.PublicationOutcome()
        try:
            transaction.publish(
                harness_dir, staged, durable=True,
                replace_paths=frozenset(item.relative_path for item in artifacts),
                delete_paths=frozenset({"alignment-freeze.yaml"}),
                expected_sources=expected, expected_artifacts=tuple(artifacts),
                outcome=outcome,
            )
        except OSError:
            if not outcome.committed:
                raise
            _post_commit_warning("PUBLICATION_RETENTION_FAILED: task committed")
        try:
            telemetry.update_telemetry(harness_dir, task)
        except (OSError, telemetry.TelemetryError):
            _post_commit_warning("TELEMETRY_UPDATE_FAILED: task committed")
    else:
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
    _committed_print(f"OK: {current} -> {target}")
    return 0


@_publication_entry(committed_success=True)
def cmd_resume() -> int:
    """Recover BLOCKED task using highest-priority typed blocker only."""
    from harness.blockers import GateBlocker, select_recovery

    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    if task.get("state") != "BLOCKED":
        print("resume requires state BLOCKED", file=sys.stderr)
        return 1
    try:
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        records = task.get("gate", {}).get("blocked_by", [])
        blockers = [GateBlocker(**record) for record in records]
        target = select_recovery(blockers)
        if target is None:
            raise ValueError("no deterministic recovery route")
        state_machine.require_legal("BLOCKED", target)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    task["state"] = target
    save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
    _committed_print(f"OK: BLOCKED -> {target}")
    return 0


@_publication_entry
def cmd_check_admission() -> int:
    """Report independent IMPLEMENTING-entry defects without state mutation."""
    harness_dir = Path(".harness")
    diagnostics: list[str] = []
    try:
        task = load_task(harness_dir)
        quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
    except (HarnessStateError, OSError, yaml.YAMLError, quality_gate.InvalidHarnessState) as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if (task.get("risk") or {}).get("profile") not in {"STANDARD", "STRICT"}:
        print("ADMISSION_NOT_REQUIRED")
        return 0
    requirements = invariants = None
    for name, schema_name, key in (
        ("requirements.yaml", "requirement.schema.json", "requirements"),
        ("invariants.yaml", "invariant.schema.json", "invariants"),
    ):
        path = harness_dir / name
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            quality_gate.validate_schema(document, schema_name, path)
            if key == "requirements":
                requirements = document
            else:
                invariants = document
        except (OSError, yaml.YAMLError, quality_gate.InvalidHarnessState) as exc:
            diagnostics.append(f"TEST_PLAN_SCHEMA_INVALID: {name}: {exc}")
    if requirements is not None and invariants is not None:
        for issue in test_plan.validate_test_plan(requirements, invariants):
            subject = issue.requirement_id or issue.invariant_id or "TEST_PLAN"
            diagnostics.append(f"{subject}: {issue.code}")
    try:
        document = alignment.load_alignment(harness_dir)
        for issue in _alignment_completeness_issues(
            harness_dir, task, document, requirements or {"requirements": []},
        ):
            diagnostics.append(
                f"ALIGNMENT_INVALID: {issue.subject_id or 'ALIGNMENT'}: {issue.code}"
            )
        alignment.validate_freeze(document)
    except (alignment.AlignmentError, decision.DecisionError, OSError, yaml.YAMLError, ValueError) as exc:
        diagnostics.append(f"ALIGNMENT_INVALID: {exc}")
    try:
        for issue in plan_reconciliation.validate_plan_initialization(harness_dir, task):
            diagnostics.append(f"{issue.code}: {issue.message}")
    except plan_reconciliation.PlanArtifactError as exc:
        diagnostics.append(f"PLAN_INVALID: {exc}")
    if diagnostics:
        print("ADMISSION_BLOCKED")
        for diagnostic in diagnostics:
            print(f"  {diagnostic}")
        return 1
    print("ADMISSION_READY")
    return 0


@_publication_entry
def cmd_check_minimal(source: Path) -> int:
    import yaml

    try:
        document = yaml.safe_load(source.read_text(encoding="utf-8"))
        task = load_task(Path(".harness"))
        if not isinstance(document, dict):
            raise ValueError("decision file is not a mapping")
        if document.get("task") != task.get("task", {}).get("id"):
            raise ValueError("task mismatch")
        path = complexity.write_minimal_decision(Path(".harness"), document)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID MINIMAL IMPLEMENTATION: {exc}", file=sys.stderr)
        return 2
    print(f"minimal implementation evidence written: {path}")
    return 0


@_publication_entry
def cmd_review_outcome(outcome: str, reason_code: str, finding_ids: list[str]) -> int:
    """Persist a structured review outcome and take its sole legal route."""
    routes = {
        "PASS": "GATING",
        "VERIFICATION_GAP": "VERIFYING",
        "DEFECT": "REPRODUCING",
    }
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    if task.get("state") != "REVIEWING":
        print("review outcome requires state REVIEWING", file=sys.stderr)
        return 1
    if not review_outcome.is_allowed(outcome, reason_code):
        print(f"INVALID_REVIEW_REASON_CODE: {reason_code}", file=sys.stderr)
        return 2
    if outcome == "DEFECT":
        findings = {finding.get("id"): finding for finding in _findings(harness_dir)}
        terminal = {"VERIFIED", "CLOSED", "REJECTED"}
        if not finding_ids or any(
            finding_id not in findings or findings[finding_id].get("status") in terminal
            for finding_id in finding_ids
        ):
            print("DEFECT_FINDING_REQUIRED", file=sys.stderr)
            return 2
    elif finding_ids:
        print("FINDING_NOT_ALLOWED_FOR_REVIEW_OUTCOME", file=sys.stderr)
        return 2
    target = routes[outcome]
    if target == "GATING":
        try:
            open_findings = [
                finding["id"] for finding in _findings(harness_dir)
                if finding.get("category") != "alignment"
                and finding.get("status") not in {"VERIFIED", "CLOSED", "REJECTED"}
            ]
            if open_findings:
                print("OPEN_FINDINGS_BLOCK_PASS", file=sys.stderr)
                for finding_id in open_findings:
                    print(f"- {finding_id}", file=sys.stderr)
                return 1
            for name, schema in (
                ("current-task.yaml", "task.schema.json"),
                ("requirements.yaml", "requirement.schema.json"),
                ("invariants.yaml", "invariant.schema.json"),
            ):
                path = harness_dir / name
                quality_gate.validate_schema(
                    quality_gate._load_yaml(path), schema, path
                )
            status, blockers = quality_gate.run_gate(harness_dir, allow_preflight=True)
        except quality_gate.AlignmentRepairRequired as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except quality_gate.gate_command_errors() as exc:
            print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
            return 2
        if status != "PASS":
            _print_preflight_failure(blockers)
            return 1
    task["review"] = {
        "outcome": outcome,
        "reason_code": reason_code,
        "message": "",
        "finding_ids": finding_ids,
    }
    task["state"] = target
    save_task(harness_dir, task)
    print(f"OK: REVIEWING -> {target}")
    return 0


@_publication_entry
def cmd_review_interface(source: Path, base_ref: str | None = None) -> int:
    harness_dir = Path(".harness")
    try:
        task = load_task(harness_dir)
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        path = interface_review.write_review(
            harness_dir,
            source,
            task_id=task["task"]["id"],
            base_ref=base_ref or task.get("git", {}).get("base_commit"),
        )
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID INTERFACE REVIEW: {exc}", file=sys.stderr)
        return 2
    print(f"interface review written: {path}")
    return 0


@_publication_entry
def cmd_review_diagnosability(source: Path, base_ref: str | None = None) -> int:
    harness_dir = Path(".harness")
    try:
        task = load_task(harness_dir)
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        base = base_ref or task.get("git", {}).get("base_commit")
        if not base:
            raise ValueError("TASK_GIT_BASELINE_REQUIRED")
        review = diagnosability.load_review_input(source, task_id=task["task"]["id"])
        path = diagnosability.write_review(
            harness_dir,
            review,
            base_ref=base,
            task_type=task.get("task", {}).get("type"),
        )
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID DIAGNOSABILITY REVIEW: {exc}", file=sys.stderr)
        return 2
    print(f"diagnosability review written: {path}")
    return 0


@_publication_entry
def cmd_review_complexity(source: Path, base_ref: str | None = None) -> int:
    import yaml

    try:
        review = yaml.safe_load(source.read_text(encoding="utf-8"))
        task = load_task(Path(".harness"))
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        if not isinstance(review, dict) or review.get("task") != task.get(
            "task", {}
        ).get("id"):
            raise ValueError("task mismatch")
        base_ref = base_ref or task.get("git", {}).get("base_commit")
        if not base_ref:
            raise ValueError(
                "TASK_GIT_BASELINE_REQUIRED: provide --base or create a task with base_commit"
            )
        scope = workspace.review_scope(base_ref)
        expected_refs: tuple[str, ...] = ()
        if task.get("scope") is not None:
            files, expected_refs = workspace.project_typed_scope(
                task,
                _impact()[1]["impact"],
                inspected_paths=workspace.observability_inspected_paths(Path(".harness")),
            )
            scope = replace(scope, files=files, contract_refs=expected_refs)
        claimed_scope = review.get("review_scope")
        if claimed_scope is not None:
            claimed_files, claimed_refs = workspace.claimed_scope_sets(claimed_scope)
            if set(claimed_files) != set(scope.files) or set(claimed_refs) != set(
                expected_refs
            ):
                raise ValueError("COMPLEXITY_REVIEW_SCOPE_MISMATCH")
        paths = complexity.write_complexity_review(Path(".harness"), review, scope)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID COMPLEXITY REVIEW: {exc}", file=sys.stderr)
        return 2
    print(f"complexity review written: {len(paths)} findings")
    return 0


@_publication_entry
def cmd_evidence_attach(evidence_type, command, scope, result_file):
    if result_file is None:
        print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    if evidence_type not in collect_evidence.VALID_TYPES:
        print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    try:
        record = json.loads(result_file.read_text(encoding="utf-8"))
        required = {
            "command",
            "exit_code",
            "started_at",
            "finished_at",
            "git_head",
            "workspace_fingerprint",
            "stdout_digest",
            "stderr_digest",
        }
        provenance = record.get("provenance")
        provenance_required = {
            "kind",
            "command",
            "exit_code",
            "git_head",
            "workspace_fingerprint",
            "reference",
        }
        if (
            required - set(record)
            or record["command"] != command
            or not isinstance(provenance, dict)
            or provenance_required - set(provenance)
            or provenance["kind"] != "external"
            or any(
                provenance[field] != record[field]
                for field in ("command", "exit_code", "git_head", "workspace_fingerprint")
            )
        ):
            raise ValueError
        record.update(
            {
                "type": evidence_type,
                "timestamp": record["finished_at"],
                "commit": record["git_head"],
                "workspace_fingerprint_after": record["workspace_fingerprint"],
                "stdout_tail": record["stdout_digest"],
                "stderr_tail": record["stderr_digest"],
                "scope": scope,
            }
        )
        harness_dir = Path(".harness")
        task = load_task(harness_dir)
        task_id = (task.get("task") or {}).get("id")
        if not isinstance(task_id, str) or record.get("task") != task_id:
            print("EVIDENCE_ATTACH_TASK_MISMATCH", file=sys.stderr)
            return 2
        record["task"] = task_id
        quality_gate.validate_schema(
            record, "evidence.schema.json", result_file
        )
        current = workspace.snapshot()
        evidence_validator.validate_evidence(
            record,
            current_head=current.head,
            current_workspace=current.fingerprint,
            expected_success=True,
        )
        path = evidence_output_path(
            harness_dir, collect_evidence.evidence_filename(evidence_type)
        )
        transaction.atomic_write(path, json.dumps(record).encode())
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        quality_gate.InvalidHarnessState,
        evidence_validator.EvidenceValidationError,
        workspace.WorkspaceError,
        EvidenceReferenceError,
        HarnessStateError,
    ):
        print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    print("evidence attached")
    return 0


def cmd_evidence(
    evidence_type: str,
    command: str,
    finding_id=None,
    test_id=None,
    scope="related",
    covered_tests=(),
    covered_test_cases=(),
    phase=None,
    reuse_if_valid=False,
    budget_override_reason=None,
    budget_override_evidence=None,
    budget_override_hypothesis=None,
    container_maps=(),
) -> int:
    args = ["--type", evidence_type, "--command", command, "--scope", scope]
    for covered_test in covered_tests:
        args.extend(["--covered-test", covered_test])
    for test_case in covered_test_cases:
        args.extend(["--covered-test-case", test_case])
    if phase is not None:
        args.extend(["--phase", phase])
    if finding_id is not None:
        args.extend(["--finding", finding_id, "--test", test_id])
    if reuse_if_valid:
        args.append("--reuse-if-valid")
    for flag, value in (
        ("--budget-override-reason", budget_override_reason),
        ("--budget-override-evidence", budget_override_evidence),
        ("--budget-override-hypothesis", budget_override_hypothesis),
    ):
        if value is not None:
            args.extend([flag, value])
    for container_map in container_maps or ():
        args.extend(["--container-map", container_map])
    return collect_evidence.main(args)


def cmd_benchmark_corpus_validate(corpus: Path) -> int:
    try:
        rows = benchmark.validate_corpus(corpus)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"BENCHMARK_CORPUS_VALID: {len(rows)}")
    return 0


def cmd_architecture_benchmark_corpus_validate(corpus: Path) -> int:
    try:
        rows = benchmark.validate_architecture_corpus(corpus)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"ARCHITECTURE_BENCHMARK_CORPUS_VALID: {len(rows)}")
    return 0


def cmd_architecture_benchmark_compare(
    fixtures: Path, baseline: Path, adaptive: Path, experiment: str
) -> int:
    try:
        report = benchmark.compare_architecture_experiment(
            fixtures, baseline, adaptive, experiment=experiment
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=False, ensure_ascii=False))
    return 0


def cmd_benchmark_alignment(records: Path) -> int:
    """Report alignment metrics from explicitly supplied persisted records only."""
    try:
        document = yaml.safe_load(records.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        print(f"BENCHMARK_ALIGNMENT_INVALID: {exc}", file=sys.stderr)
        return 2
    if not isinstance(document, dict):
        print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    required = ("tasks", "alignments", "findings")
    if any(name not in document for name in required):
        print(yaml.safe_dump({"status": "INCONCLUSIVE"}, sort_keys=False))
        return 0
    if not all(isinstance(document[name], list) for name in required):
        print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    try:
        report = benchmark.benchmark(
            tasks=document["tasks"], alignments=document["alignments"], findings=document["findings"]
        )
    except (KeyError, TypeError):
        print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    print(yaml.safe_dump(report, sort_keys=False))
    return 0


@_publication_entry
def cmd_benchmark_compare(fixtures: Path, baseline: Path, adaptive: Path) -> int:
    harness_dir = Path(".harness")
    try:
        report = benchmark.compare_benchmarks(fixtures, baseline, adaptive)
        import yaml

        fixture_rows = [
            yaml.safe_load(path.read_text(encoding="utf-8"))
            for path in sorted(fixtures.glob("*.yaml"))
        ]
        report["acceptance"] = benchmark.evaluate_acceptance(report, fixture_rows)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    (harness_dir / "benchmark-report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    experiment = report.get("experiment") or {}
    print(f"overall: {report['overall']}")
    print(f"experiment: {experiment.get('status', 'INCONCLUSIVE')}")
    return 0


@_publication_entry
def cmd_benchmark_run(fixtures: Path) -> int:
    harness_dir = Path(".harness")
    try:
        report = benchmark.run_benchmarks(fixtures, harness_dir / "telemetry.json")
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    (harness_dir / "benchmark-report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print("BENCHMARK_REPORT_WRITTEN")
    return 0


def _agent_context_view(document: dict) -> dict:
    """Stdout for compact generation. The published file stays the full document."""
    return {
        "context_hash": document["context_hash"],
        "mode": document["mode"],
        "head": document["generated_from"]["head"],
        "control": document["control"],
        "working": document["working"],
        "omitted_count": len(document["omitted"]),
        "blocker_count": len(document["control"]["blockers"]),
    }


def cmd_context(action: str | None, mode: str, json_output: bool, *, trigger: str | None = None, reason: str | None = None, profile_json: Path | None = None, progress: bool = False) -> int:
    from contextlib import nullcontext

    from .context.model import ContextBuildError
    from .context.store import explain_context, generate_context, load_context
    from .context.telemetry import ContextTelemetry, ProfileDestination

    enabled = profile_json is not None or progress
    if enabled and action is not None:
        print("CONTEXT_PROFILE_GENERATION_ONLY context_published=false", file=sys.stderr)
        return 2
    timer = ContextTelemetry(progress=progress) if enabled else None
    destination = None
    if profile_json is not None:
        try:
            destination = ProfileDestination(profile_json, Path.cwd())
        except OSError:
            print("PROFILE_DESTINATION_INVALID context_published=false", file=sys.stderr)
            return 2
    published = False
    outcome, exit_code = "FAILED", 2
    with timer.activate() if timer else nullcontext(), timer.cancellation_handler() if timer else nullcontext():
        try:
            if action == "expand":
                from .context.escalation import expand_context
                result = expand_context(Path(".harness"), trigger, reason)
            elif action is None:
                result = generate_context(Path(".harness"), mode=mode)
                published = True
            else:
                document, integrity = load_context(Path(".harness"))
                result = (
                    explain_context(document) if action == "explain"
                    else {"context_hash": document["context_hash"], "integrity": integrity}
                )
            payload = (
                _agent_context_view(result)
                if action is None and mode == "compact" and not json_output
                else result
            )
            rendered = (
                json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
                if json_output else yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
            )
            try:
                print(rendered, end="")
            except OSError:
                print(f"CONTEXT_OUTPUT_FAILED context_published={str(published).lower()}", file=sys.stderr)
            else:
                outcome, exit_code = "SUCCESS", 0
        except ContextBuildError as exc:
            suffix = f" context_published={str(timer.context_published).lower()}" if timer else ""
            print(f"{exc}{suffix}", file=sys.stderr)
        except OSError as exc:
            suffix = f" context_published={str(published or (timer and timer.context_published)).lower()}" if timer else ""
            print(f"INVALID_HARNESS_STATE: Context I/O failed: {exc}{suffix}", file=sys.stderr)
        except (ValueError, TypeError, RecursionError, yaml.YAMLError):
            suffix = f" context_published={str(published or (timer and timer.context_published)).lower()}" if timer else ""
            print(f"CONTEXT_SCHEMA_INVALID: invalid Context data{suffix}", file=sys.stderr)
        except KeyboardInterrupt:
            if timer is None:
                raise
            timer.cancelled = True
            exit_code = 130
    # No Harness writes or locks remain here. Exactly one terminal profile.
    if timer:
        published = published or timer.context_published
        report = timer.finish(outcome, published)
        if timer.cancelled:
            exit_code = 130
        if destination:
            try:
                destination.publish(report)
            except OSError:
                if published and report['outcome'] == "SUCCESS":
                    print("PROFILE_WRITE_FAILED_CONTEXT_PUBLISHED context_published=true", file=sys.stderr)
                    return 3
                print(f"PROFILE_WRITE_FAILED context_published={str(published).lower()}", file=sys.stderr)
    return exit_code


@_publication_entry
def cmd_telemetry_report(source_file: Path) -> int:
    import yaml

    try:
        report = yaml.safe_load(source_file.read_text(encoding="utf-8"))
        telemetry.report_usage(Path(".harness"), report)
    except telemetry.TelemetryError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        print(f"TELEMETRY_USAGE_INVALID: {exc}", file=sys.stderr)
        return 2
    print("TELEMETRY_USAGE_REPORTED")
    return 0


@_publication_entry
def cmd_telemetry_show() -> int:
    path = Path(".harness/telemetry.json")
    if not path.is_file():
        print("TELEMETRY_MISSING", file=sys.stderr)
        return 1
    print(path.read_text(encoding="utf-8"), end="")
    return 0


@_publication_entry
def cmd_gate_preflight() -> int:
    """Run Gate assessment without changing task state."""
    from . import plan_reporting

    harness_dir = Path(".harness")
    try:
        assessment = quality_gate.assess_gate(harness_dir, allow_preflight=True)
    except quality_gate.AlignmentRepairRequired as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (*quality_gate.gate_command_errors(), RecursionError) as exc:
        print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
        return 2
    status, blockers = assessment.status, assessment.blockers
    ready = status == "PASS" and assessment.release_readiness["status"] == "READY"
    print("READY: yes" if ready else "READY: no")
    commands = (
        yaml.safe_load((Path(".harness") / "gate.yaml").read_text(encoding="utf-8"))
        .get("gate", {})
        .get("verification_commands", {})
    )
    for blocker in blockers:
        if assessment.plan_assessment is not None and blocker.code.startswith("PLAN_"):
            continue
        print(f"- {blocker.code}: {blocker.message}")
        _print_next_step(blocker.code, stream=sys.stdout)
        if blocker.source in commands:
            print(f"  command: {commands[blocker.source]}")
    if assessment.plan_assessment is not None:
        task = load_task(harness_dir)
        for line in plan_reporting.gate_plan_preview(
            task,
            assessment.plan_assessment.plan,
            assessment.plan_assessment,
        ):
            print(line)
    return 0 if status == "PASS" else 1


def cmd_gate() -> int:
    """Own admission through decision, including committed-result teardown."""
    decision_result = None
    try:
        with publication_admission(Path('.harness')):
            decision_result = _cmd_gate_convergence()
        return decision_result
    except OSError as exc:
        # Every successful convergence return follows persistence AND decision
        # emission. Only outer teardown remains after that return; never treat
        # a body/admission failure as a completed, committed decision.
        if decision_result == 0:
            _post_commit_warning(
                "TELEMETRY_UPDATE_FAILED: publication lock teardown after committed Gate decision"
            )
            return 0
        if isinstance(exc, PublicationAdmissionError):
            print(str(exc), file=sys.stderr)
            return 2
        print("GATE_IO_FAILED: no decision emitted; inspect persisted task", file=sys.stderr)
        return 2


def _findings(harness_dir: Path) -> list:
    import yaml

    fdir = harness_dir / "findings"
    if not fdir.is_dir():
        return []
    out = []
    for path in sorted(fdir.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise HarnessStateError("FINDING_STATE_INVALID") from exc
        if not isinstance(data, dict):
            raise HarnessStateError("FINDING_STATE_INVALID")
        out.append(data)
    return out


@_publication_entry
def cmd_finding_list() -> int:
    findings = _findings(Path(".harness"))
    if not findings:
        print("no findings")
        return 0
    print(f"{'ID':<10} {'SEVERITY':<9} {'STATUS':<12} TARGET")
    for f in findings:
        print(
            f"{f.get('id', '?'):<10} {f.get('severity', '?'):<9} "
            f"{f.get('status', '?'):<12} {f.get('target', '-')}"
        )
    return 0


@_publication_entry
def cmd_finding_show(finding_id: str) -> int:
    for f in _findings(Path(".harness")):
        if f.get("id") == finding_id:
            import yaml

            print(yaml.safe_dump(f, sort_keys=False, allow_unicode=True))
            return 0
    print(f"finding not found: {finding_id}", file=sys.stderr)
    return 1


def _load_convergence_metadata(task: dict) -> tuple[str | None, int]:
    meta = task.get("convergence")
    if meta is None:
        return None, 0
    if not isinstance(meta, dict):
        raise HarnessStateError("CONVERGENCE_METADATA_INVALID")
    fp = meta.get("fingerprint")
    count = meta.get("count")
    if not isinstance(fp, str) or not fp or not isinstance(count, int) or count < 1:
        raise HarnessStateError("CONVERGENCE_METADATA_INVALID")
    return fp, count


def _cmd_gate_convergence() -> int:
    """Deterministic convergence decision per autonomous convergence policy."""
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    current = task.get("state")

    if current != "GATING":
        print(
            f"harness gate requires state GATING, current is {current!r}",
            file=sys.stderr,
        )
        return 1

    try:
        assessment = quality_gate.assess_gate(harness_dir)
    except quality_gate.AlignmentRepairRequired as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except quality_gate.gate_command_errors() as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2

    status, blockers = assessment.status, list(assessment.blockers)
    try:
        prev_fp, prev_count = _load_convergence_metadata(task)
        reopened = None
        if status != "PASS":
            reopened = next(
                (
                    f.get("id")
                    for f in _findings(harness_dir)
                    if f.get("category") != "alignment"
                    and f.get("verified_at")
                    and f.get("status") in {
                        "PROPOSED", "REPRODUCING", "CONFIRMED", "FIXING", "FIXED"
                    }
                ),
                None,
            )
    except HarnessStateError as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    blocker_documents = [blocker_module.blocker_document(b) for b in blockers]
    task.setdefault("gate", {}).update(
        {
            "status": assessment.status,
            "blocked_by": blocker_documents,
            "quality": assessment.quality,
            "release_readiness": assessment.release_readiness,
        }
    )
    task.setdefault("git", {})["head"] = quality_gate.git_head()

    if status == "PASS":
        state_machine.require_legal("GATING", "CONVERGED")
        task["state"] = "CONVERGED"
        task.setdefault("gate", {}).update({"status": "PASS", "blocked_by": []})
        # PASS deletes convergence tracking; zero count is not persisted.
        task.pop("convergence", None)
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
        _committed_print("DECISION: CONVERGED (gate PASS)")
        _committed_print("DIRECTIVE: NONE")
        return 0

    current_fp = blocker_module.compute_blocker_fingerprint(blockers)
    if prev_fp is None:
        new_fp = current_fp
        new_count = 1
    elif prev_fp == current_fp:
        new_fp = current_fp
        new_count = prev_count + 1
    else:
        new_fp = current_fp
        new_count = 1

    iteration = int(task.get("iteration", 0))
    max_iterations = int(task.get("max_iterations", 5))

    if any(blocker_module.is_user_authority_blocker(b.code) for b in blockers):
        state_machine.require_legal("GATING", "BLOCKED")
        state_machine.require_legal("BLOCKED", "ESCALATED")
        task["state"] = "ESCALATED"
        task["iteration"] = iteration + 1
        task["convergence"] = {"fingerprint": new_fp, "count": new_count}
        task.setdefault("gate", {}).update(
            {"status": "BLOCKED", "blocked_by": blocker_documents}
        )
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
        _committed_print("DECISION: ESCALATED")
        _committed_print("REASON: USER_AUTHORITY_REQUIRED")
        _committed_print("DIRECTIVE: NONE")
        for blocker in blockers:
            _committed_print(f"  blocker: {blocker.message}")
        return 0

    if reopened:
        state_machine.require_legal("GATING", "BLOCKED")
        state_machine.require_legal("BLOCKED", "ESCALATED")
        task["state"] = "ESCALATED"
        task["iteration"] = iteration + 1
        task["convergence"] = {"fingerprint": new_fp, "count": new_count}
        task.setdefault("gate", {}).update(
            {"status": "BLOCKED", "blocked_by": blocker_documents}
        )
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
        _committed_print("DECISION: ESCALATED")
        _committed_print(f"REASON: REPEATED_REGRESSION ({reopened} was VERIFIED, now open again)")
        _committed_print("DIRECTIVE: NONE")
        for blocker in blockers:
            _committed_print(f"  blocker: {blocker.message}")
        return 0

    if new_count >= 2:
        state_machine.require_legal("GATING", "BLOCKED")
        state_machine.require_legal("BLOCKED", "ESCALATED")
        task["state"] = "ESCALATED"
        task["iteration"] = iteration + 1
        task["convergence"] = {"fingerprint": new_fp, "count": new_count}
        task.setdefault("gate", {}).update(
            {"status": "BLOCKED", "blocked_by": blocker_documents}
        )
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
        _committed_print("DECISION: ESCALATED")
        _committed_print("REASON: NO_PROGRESS")
        _committed_print("DIRECTIVE: NONE")
        _committed_print(f"  prior fingerprint: {prev_fp}")
        for blocker in blockers:
            _committed_print(f"  blocker: {blocker.message}")
        return 0

    if iteration >= max_iterations:
        state_machine.require_legal("GATING", "BLOCKED")
        state_machine.require_legal("BLOCKED", "ESCALATED")
        task["state"] = "ESCALATED"
        task["iteration"] = iteration + 1
        task["convergence"] = {"fingerprint": new_fp, "count": new_count}
        task.setdefault("gate", {}).update(
            {"status": "BLOCKED", "blocked_by": blocker_documents}
        )
        save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
        _committed_print("DECISION: ESCALATED")
        _committed_print("REASON: MAX_ITERATIONS")
        _committed_print("DIRECTIVE: NONE")
        for blocker in blockers:
            _committed_print(f"  blocker: {blocker.message}")
        return 0

    state_machine.require_legal("GATING", "BLOCKED")
    task["state"] = "BLOCKED"
    task["iteration"] = iteration + 1
    task["convergence"] = {"fingerprint": new_fp, "count": new_count}
    task.setdefault("gate", {}).update(
        {"status": "BLOCKED", "blocked_by": blocker_documents}
    )
    save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
    _committed_print(f"DECISION: CONTINUE (iteration {task['iteration']} / {max_iterations})")
    for blocker in blockers:
        _committed_print(f"  blocker: {blocker.message}")
    _committed_print("DIRECTIVE: RESUME_TYPED_RECOVERY")
    return 0


def cmd_converge() -> int:
    """Deprecated compatibility command; Gate now owns convergence."""
    print("DEPRECATED: use harness gate", file=sys.stderr)
    return 2


def gate_pass(harness_dir: Path) -> bool:
    """True iff the gate passes for harness_dir (no side effects)."""
    head = quality_gate.git_head()
    try:
        status, _ = quality_gate.run_gate(harness_dir, head=head)
    except quality_gate.gate_command_errors():
        return False
    return status == "PASS"


_FINDING_TRANSITIONS = {
    "PROPOSED": {"REPRODUCING"},
    "REPRODUCING": {"CONFIRMED", "REJECTED"},
    "CONFIRMED": {"FIXING"},
    "FIXING": {"FIXED"},
    "FIXED": {"VERIFIED"},
    "VERIFIED": {"CLOSED"},
}


@_publication_entry
def cmd_finding_resume_review(fid):
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    if task.get("state") != "REPRODUCING":
        print("FINDING_REVIEW_RESUME_STATE_INVALID", file=sys.stderr)
        return 1
    try:
        findings = _findings(harness_dir)
    except HarnessStateError as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    finding = next((item for item in findings if item.get("id") == fid), None)
    if not finding or finding.get("status") != "FIXED":
        print("FINDING_REVIEW_RESUME_INVALID", file=sys.stderr)
        return 1
    blocking = [
        item.get("id")
        for item in findings
        if item.get("status") in {"PROPOSED", "REPRODUCING", "CONFIRMED", "FIXING"}
    ]
    if blocking:
        print(
            "FINDING_REVIEW_RESUME_BLOCKED: blocking_findings: " + ", ".join(blocking),
            file=sys.stderr,
        )
        return 1
    state_machine.require_legal("REPRODUCING", "REVIEWING")
    task["state"] = "REVIEWING"
    save_task(harness_dir, task)
    print(f"OK: {fid} resume-review -> REVIEWING")
    return 0


@_publication_entry
def cmd_finding_transition(
    fid,
    target,
    evidence=None,
    test=None,
    attempt=None,
    reason=None,
    critical_related_approved=False,
):
    import yaml

    references = evidence if isinstance(evidence, (list, tuple)) else ([evidence] if evidence else [])
    batch = len(references) > 1
    evidence = references[0] if references else None
    path = None
    finding = None
    for candidate in Path(".harness/findings").glob("*.yaml"):
        try:
            content = (source_access.read_regular_snapshot_beneath(
                candidate, Path('.harness'), max_bytes=4 * 1024 * 1024).content
                if batch else candidate.read_text(encoding="utf-8"))
            document = yaml.safe_load(content)
        except (OSError, UnicodeError, yaml.YAMLError):
            print("FINDING_STATE_INVALID", file=sys.stderr)
            return 2
        if not isinstance(document, dict):
            print("FINDING_STATE_INVALID", file=sys.stderr)
            return 2
        if document.get("id") == fid:
            path, finding = candidate, document
            break
    if not path:
        print(f"finding not found: {fid}", file=sys.stderr)
        return 1
    if "proof_maintenance" in finding:
        print(
            "INVALID FINDING TRANSITION: PROOF_MAINTENANCE_IMMUTABLE",
            file=sys.stderr,
        )
        return 2
    if 'closure_evidence' in finding:
        from .finding_closure import closure_proof_kind
        try:
            closure_proof_kind(finding)
        except evidence_validator.EvidenceValidationError:
            print('INVALID FINDING PROOF: FINDING_CLOSURE_FORMAT_INVALID', file=sys.stderr)
            return 2
        if target == 'VERIFIED' and not batch:
            print('INVALID FINDING PROOF: BATCH_EVIDENCE_TARGET_INVALID', file=sys.stderr)
            return 2
    current = finding.get("status")
    if target not in _FINDING_TRANSITIONS.get(current, set()):
        print(f"INVALID FINDING TRANSITION: {current} -> {target}", file=sys.stderr)
        return 1

    if batch:
        if target != 'VERIFIED' or finding.get('category') != 'adversarial':
            print('INVALID FINDING PROOF: BATCH_EVIDENCE_TARGET_INVALID', file=sys.stderr)
            return 2
        from .finding_closure import publish_batch_closure
        try:
            publish_batch_closure(Path('.harness'), path, finding, references,
                                  critical_related_approved=critical_related_approved)
        except (OSError, ValueError, evidence_validator.EvidenceValidationError):
            print('INVALID FINDING PROOF: BATCH_CLOSURE_INVALID', file=sys.stderr)
            return 2
        print(f'OK: {fid} {current} -> VERIFIED')
        return 0

    def proof(reference, succeeds, test_id=None):
        if not reference:
            raise ValueError("missing --evidence")
        evidence_file = evidence_path(Path(".harness"), reference)
        record = json.loads(evidence_file.read_text(encoding="utf-8"))
        try:
            evidence_validator.validate_evidence(
                record,
                current_head=quality_gate.git_head(),
                current_workspace=collect_evidence.workspace_fingerprint(),
                expected_success=succeeds,
                require_test_execution=True,
                finding_id=fid if test_id else None,
                test_id=test_id,
            )
        except _EXPECTED_COMMAND_ERRORS as exc:
            raise ValueError(str(exc)) from exc
        return evidence_file.name

    try:
        if target == "REPRODUCING":
            if not attempt:
                raise ValueError("REPRODUCING requires --attempt")
            finding.setdefault("attempts", []).append(attempt)
        elif target == "CONFIRMED":
            finding["confirmed_at"] = datetime.datetime.now(
                datetime.UTC
            ).isoformat()
            if finding.get("category") != "diagnosability":
                if not test:
                    raise ValueError("CONFIRMED requires --test")
                evidence = proof(evidence, False, test)
                finding["test"] = test
                finding["regression_test"] = {"path": test, "red_evidence": evidence}
        elif target == "FIXED" and finding.get("category") != "diagnosability":
            evidence = proof(evidence, True, finding["regression_test"]["path"])
            finding["regression_test"]["green_evidence"] = evidence
        elif target == "VERIFIED":
            if not evidence:
                raise ValueError("missing --evidence")
            evidence_file = evidence_path(Path(".harness"), evidence)
            record = json.loads(evidence_file.read_text(encoding="utf-8"))
            head = quality_gate.git_head()
            current_workspace = collect_evidence.workspace_fingerprint()
            impact_path = Path(".harness/impact.yaml")
            impact = (
                yaml.safe_load(impact_path.read_text(encoding="utf-8"))
                if impact_path.exists()
                else {}
            )
            if critical_related_approved:
                if (
                    finding.get("severity") != "critical"
                    or record.get("scope") != "related"
                ):
                    raise ValueError(
                        "--critical-related-approved requires critical related evidence"
                    )
                finding["closure"] = {
                    "mode": "related",
                    "critical_related_approved": True,
                    "approved_at": datetime.datetime.now(
                        datetime.UTC
                    ).isoformat(),
                    "source": "user",
                }
            if finding.get("category") == "diagnosability":
                diagnosability.validate_compliance_closure(
                    finding,
                    record,
                    current_head=head,
                    current_workspace=current_workspace,
                )
            else:
                evidence_validator.validate_finding_closure_evidence(
                    finding,
                    record,
                    impact,
                    current_head=head,
                    current_workspace=current_workspace,
                )
            finding["evidence"] = evidence_file.name
            finding["verified_at"] = datetime.datetime.now(
                datetime.UTC
            ).isoformat()
        elif target == "REJECTED":
            if not reason or not finding.get("attempts"):
                raise ValueError("REJECTED requires attempts and --reason")
            finding["rejection_reason"] = reason
    except (
        ValueError,
        OSError,
        json.JSONDecodeError,
        evidence_validator.EvidenceValidationError,
    ) as exc:
        print(f"INVALID FINDING PROOF: {exc}", file=sys.stderr)
        return 2
    finding["status"] = target
    transaction.atomic_write(path, yaml.safe_dump(finding, sort_keys=False).encode())
    print(f"OK: {fid} {current} -> {target}")
    return 0


def cmd_finding_refresh_proof(fid: str, evidence: str) -> int:
    from .finding_refresh import refresh_finding_proof
    from .workspace import WorkspaceError

    try:
        changed = refresh_finding_proof(Path('.harness'), fid, evidence)
    except (ValueError, OSError, WorkspaceError, evidence_validator.EvidenceValidationError) as exc:
        print(f'FINDING_PROOF_REFRESH_INVALID: {exc}', file=sys.stderr)
        return 2
    print(f'OK: {fid} FIXED proof {"refreshed" if changed else "unchanged"}')
    return 0


def cmd_finding_preview_proof(fid, green, closure, *, reason, as_json=False) -> int:
    from .proof_history import ProofHistoryError
    from .proof_maintenance import preview_terminal_proof

    # Do not use the mutating admission decorator: dry-run cannot create a
    # publication lock, recover pending work or allocate private candidates.
    try:
        result = preview_terminal_proof(Path(".harness"), fid, green, closure, reason=reason)
    except (ProofHistoryError, evidence_validator.EvidenceValidationError) as exc:
        print(f"FINDING_PROOF_MAINTENANCE_INVALID: {exc}", file=sys.stderr)
        return 2
    try:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=None if as_json else 2))
    except (OSError, UnicodeError):
        print("PROOF_PREVIEW_OUTPUT_FAILED", file=sys.stderr)
        return 2
    return 0


def cmd_finding_apply_proof(fid, green, closure, *, reason, operation_id, plan_hash, decision_id, as_json=False) -> int:
    from .proof_history import ProofHistoryError
    from .proof_maintenance import apply_terminal_proof
    from .workspace import WorkspaceError

    try:
        result = apply_terminal_proof(Path(".harness"), fid, green, closure, reason=reason,
            operation_id=operation_id, plan_hash=plan_hash, decision_id=decision_id)
    except (ProofHistoryError, evidence_validator.EvidenceValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, WorkspaceError) as exc:
        committed = "PROOF_MAINTENANCE_COMMITTED" in getattr(exc, "__notes__", ())
        status = "committed=true" if committed else "committed=unknown"
        print(f"PROOF_MAINTENANCE_PUBLICATION_FAILED: {status}; recovery_required", file=sys.stderr)
        return 2
    try:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=None if as_json else 2))
    except (OSError, UnicodeError):
        print("PROOF_MAINTENANCE_OUTPUT_FAILED: operation already completed; retry original request", file=sys.stderr)
        return 2
    return 0


def cmd_task_migrate_id(task_id: str) -> int:
    import re

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        print("INVALID TASK ID: must match TASK-[0-9]+", file=sys.stderr)
        return 2
    harness_dir = Path(".harness")
    from .transaction_recovery import publication_recovery

    entered = False
    result = None
    try:
        with publication_recovery(harness_dir):
            entered = True
            result = _migrate_task_id_owned(harness_dir, task_id)
        return result
    except OSError as exc:
        if not entered:
            print(str(exc), file=sys.stderr)
            return 2
        if result is None:
            raise  # Preserve command-body failure over owner cleanup failure.
        if result == 0:
            print(
                "PUBLICATION_LOCK_TEARDOWN_FAILED: command completed; inspect persisted state",
                file=sys.stderr,
            )
            return 2
        return result  # Preserve already-reported recovery/binding failure.


def _migrate_task_id_owned(harness_dir: Path, task_id: str) -> int:
    from ._scope_replay import SCOPE_FILES, bind_scope_identity

    if any((harness_dir / name).exists() or (harness_dir / name).is_symlink() for name in SCOPE_FILES):
        try:
            bind_scope_identity(harness_dir, task_id)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        # Legacy identity-only command does not create or trust scope origin.
        task = load_task(harness_dir)
        if not _task_identity_available(harness_dir, task_id, task, migration=True, legacy_repair=True):
            return 2
        task.setdefault("task", {})["id"] = task_id
        save_task(harness_dir, task)
    print(f"OK: task id -> {task_id}")
    return 0


def _plan_reconciliation_config(level: str) -> dict:
    if level == "Q1":
        return {"enabled": False}
    return {
        "enabled": True,
        "mode": "task_and_final" if level == "Q3" else "final",
    }


def _classification_artifacts(task: dict, level: str) -> list[transaction.StagedArtifact]:
    """Return task plus profile-owned plan artifacts for one publish."""
    artifacts = [transaction.StagedArtifact(
        "current-task.yaml", yaml.safe_dump(task, sort_keys=False).encode()
    )]
    if level == "Q1":
        return artifacts
    from harness.plan_reconciliation import plan_fingerprint

    plan = {"version": 1, "items": []}
    execution = {
        "version": 2 if level == "Q3" else 1,
        "plan": {"path": ".harness/plan.yaml", "fingerprint": plan_fingerprint(plan)},
        "items": {},
    }
    if level == "Q3":
        execution.update({"sequence": 0, "transitions": []})
    return artifacts + [
        transaction.StagedArtifact("plan.yaml", yaml.safe_dump(plan, sort_keys=False).encode()),
        transaction.StagedArtifact(
            "plan-execution.yaml", yaml.safe_dump(execution, sort_keys=False).encode()
        ),
    ]


def cmd_task_classify(level: str, dimensions: dict[str, str]) -> int:
    """Keep classification failure policy outside actual owner teardown."""
    completed = False
    try:
        with publication_admission(Path('.harness')):
            result = _cmd_task_classify_locked(level, dimensions)
            completed = True
    except PublicationAdmissionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        if not completed:
            raise  # Preserve body I/O semantics, not a teardown failure.
        print("RISK_CLASSIFICATION_INVALID: publication lock teardown", file=sys.stderr)
        return 2
    if result == 0:
        print(f"OK: classified {level}/{risk.PROFILES[level]}")
    return result


def _cmd_task_classify_locked(level: str, dimensions: dict[str, str]) -> int:
    """Internal classification; public entry owns admission and final output."""
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    if task.get("state") != "CREATED":
        print("task classify requires state CREATED", file=sys.stderr)
        return 1
    try:
        profile = risk.classify(level, dimensions)
        state_machine.require_legal("CREATED", "CLASSIFIED")
        user_changes = workspace.snapshot().changed_paths
        from .risk_boundaries import (
            RiskBoundaryPolicyError,
            business_paths,
            level_below_path_risk,
            load_boundaries,
        )

        paths = business_paths(user_changes)
        if paths:
            try:
                needed = level_below_path_risk(
                    level, paths, load_boundaries(harness_dir / "risk-boundaries.yaml")
                )
            except RiskBoundaryPolicyError:
                print(
                    "RISK_REVALIDATION_POLICY_MISSING: "
                    "business changes require risk-boundaries policy",
                    file=sys.stderr,
                )
                return 2
            if needed:
                flags = " ".join(
                    f"--{name} {value}" for name, value in dimensions.items()
                )
                print(
                    f"RISK_ESCALATION_REQUIRED: current changes require {needed}",
                    file=sys.stderr,
                )
                print(
                    f"use: harness task classify --level {needed} {flags}",
                    file=sys.stderr,
                )
                return 1
        task["scope"] = {"owned_paths": [], "protected_user_paths": list(user_changes)}
        head = workspace.git_head()
        task["git"] = workspace.git_baseline(head)
        task["plan_reconciliation"] = _plan_reconciliation_config(level)
        contributions = workspace.protected_path_fingerprints(user_changes)
        task["risk"] = {
            "level": level,
            "profile": profile,
            "dimensions": dimensions,
            "escalation_history": [],
            "user_changes": {
                "version": 2,
                "paths": list(user_changes),
                "path_fingerprints": contributions,
                "fingerprint": workspace.aggregate_protected_path_fingerprints(contributions),
            },
        }
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"RISK_CLASSIFICATION_INVALID: {exc}", file=sys.stderr)
        return 2
    task["state"] = "CLASSIFIED"
    try:
        from .telemetry_lock import telemetry_lock

        with telemetry_lock(harness_dir):
            staged = transaction.stage(
                harness_dir, _classification_artifacts(task, level)
            )
            transaction.publish(
                harness_dir,
                staged,
                replace_paths=frozenset({"current-task.yaml"}),
                after_publish=lambda: telemetry.update_telemetry(harness_dir, task),
            )
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"RISK_CLASSIFICATION_INVALID: {exc}", file=sys.stderr)
        return 2
    return 0


@_publication_entry
def cmd_task_verify_existing(
    reference: str,
    reason: str,
    conclusion: str,
    accept_diff: str | None = None,
    untraceable_reason: str | None = None,
) -> int:
    from .existing_verification import ExistingVerificationError, verify_existing

    harness_dir = Path(".harness")
    try:
        task = load_task(harness_dir)
        record = verify_existing(
            task,
            harness_dir,
            reference=reference,
            reason=reason,
            conclusion=conclusion,
            accept_diff=accept_diff,
            untraceable_reason=untraceable_reason,
        )
    except HarnessStateError as exc:
        print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    except ExistingVerificationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    task["verification_mode"] = "existing_implementation"
    task["existing_verification"] = record
    save_task(harness_dir, task)
    print(f"OK: existing_implementation {record['conclusion']}")
    return 0


def cmd_task_escalate(level: str, reason: str) -> int:
    """Keep escalation failure policy outside actual owner teardown."""
    completed = False
    try:
        with publication_admission(Path('.harness')):
            result = _cmd_task_escalate_locked(level, reason)
            completed = True
    except PublicationAdmissionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        if not completed:
            raise  # Preserve body I/O semantics, not a teardown failure.
        print("RISK_ESCALATION_INVALID: publication lock teardown", file=sys.stderr)
        return 2
    if result == 0:
        print(f"OK: escalated to {level}/{risk.PROFILES[level]}")
    return result


def _cmd_task_escalate_locked(level: str, reason: str) -> int:
    """Internal escalation; public entry owns admission and final output."""
    import shutil

    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    risk_record = task.get("risk")
    if not isinstance(risk_record, dict) or not reason.strip():
        print("RISK_ESCALATION_INVALID", file=sys.stderr)
        return 2
    try:
        risk.validate_escalation(risk_record["level"], level)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"RISK_ESCALATION_INVALID: {exc}", file=sys.stderr)
        return 2
    fast_task = risk_record.get("profile") == "FAST"
    if fast_task and task.get("state") not in {
        "CLASSIFIED",
        "IMPLEMENTING",
        "VERIFYING",
    }:
        print("RISK_ESCALATION_REQUIRES_RESTART", file=sys.stderr)
        return 1
    try:
        staged = replacement_workspace(harness_dir)
        staged_task = load_task(staged)
        staged_risk = staged_task["risk"]
        restarting_contract = fast_task and staged_task["state"] in {
            "IMPLEMENTING",
            "VERIFYING",
        }
        if restarting_contract:
            state_machine.require_legal("IMPLEMENTING", "SPECIFYING")
            for name in ("requirements.yaml", "invariants.yaml", "observability.yaml"):
                shutil.copy2(templates_dir() / name, staged / name)
            (staged / "evidence" / "minimal-implementation.yaml").unlink(
                missing_ok=True
            )
            staged_task["state"] = "SPECIFYING"
        staged_risk["escalation_history"].append(
            {"from": staged_risk["level"], "to": level, "reason": reason}
        )
        staged_risk["level"] = level
        staged_risk["profile"] = risk.PROFILES[level]
        staged_task["plan_reconciliation"] = _plan_reconciliation_config(level)
        save_task(staged, staged_task)
        publish_replacement(harness_dir, staged)
    except _EXPECTED_COMMAND_ERRORS as exc:
        if "staged" in locals():
            shutil.rmtree(staged, ignore_errors=True)
        print(f"RISK_ESCALATION_INVALID: {exc}", file=sys.stderr)
        return 2
    return 0


@_publication_entry
def _verify_record(kind: str, rid: str, ref: str) -> int:
    import yaml

    harness_dir = Path(".harness")
    filename = "requirements.yaml" if kind == "requirement" else "invariants.yaml"
    path = harness_dir / filename
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    key = "requirements" if kind == "requirement" else "invariants"
    record = next(
        (item for item in document.get(key, []) if item.get("id") == rid), None
    )
    if not record:
        print(f"{kind} not found: {rid}", file=sys.stderr)
        return 1
    try:
        evidence_file = evidence_path(harness_dir, ref)
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        evidence_validator.validate_evidence(
            evidence,
            current_head=quality_gate.git_head(),
            current_workspace=collect_evidence.workspace_fingerprint(),
            expected_success=True,
        )
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"INVALID EVIDENCE: {exc}", file=sys.stderr)
        return 2
    field = "evidence" if kind == "requirement" else "verification"
    record.setdefault(field, [])
    if evidence_file.name not in record[field]:
        record[field].append(evidence_file.name)
    record["status"] = "verified"
    transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
    print(f"OK: {rid} verified")
    return 0


def cmd_requirement_verify(rid, ref):
    return _verify_record("requirement", rid, ref)


def cmd_invariant_verify(rid, ref):
    return _verify_record("invariant", rid, ref)


def initialize_task_git(task: dict, head: str) -> None:
    """Set replacement-task immutable baseline and current HEAD together."""
    task["git"] = workspace.git_baseline(head)


def task_git_head_or_error() -> str:
    """Resolve required task baseline before any replacement-task mutation."""
    return workspace.git_head()


@_publication_entry
def cmd_task_new(task_id: str, title: str = "") -> int:
    import re
    import shutil

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        print("INVALID TASK ID", file=sys.stderr)
        return 2
    harness_dir = Path(".harness")
    old = load_task(harness_dir)
    if old.get("state") not in {"DONE", "ESCALATED"}:
        print("task new requires DONE or ESCALATED task", file=sys.stderr)
        return 1
    if not _task_identity_available(harness_dir, task_id, old):
        return 2
    try:
        head = task_git_head_or_error()
    except workspace.WorkspaceError as exc:
        print(f"TASK_GIT_BASELINE_REQUIRED: {exc}", file=sys.stderr)
        return 2
    try:
        architecture_mode = trusted_architecture_mode(harness_dir, old)
        from .task_replacement import publish_bound_replacement
        if publish_bound_replacement(harness_dir, old, task_id, title, 'NEW', head, architecture_mode):
            print(f"OK: archived {old['task']['id']}, created {task_id}")
            return 0
        staged = replacement_workspace(harness_dir, new_task=True)
        archive = (
            staged
            / "history"
            / f"{old['task']['id']}-{datetime.datetime.now(datetime.UTC).strftime('%Y%m%dT%H%M%S%fZ')}"
        )
        archive.mkdir(parents=True, exist_ok=False)
        for name in (
            "current-task.yaml",
            "requirements.yaml",
            "invariants.yaml",
            "gate.yaml",
            "impact.yaml",
            "observability.yaml",
            "plan.yaml",
            "plan-execution.yaml",
            "alignment.yaml",
            "alignment-freeze.yaml",
            "findings",
            "evidence",
        ):
            source = staged / name
            if source.exists():
                shutil.copytree(
                    source, archive / name
                ) if source.is_dir() else shutil.copy2(source, archive / name)
        for name in (
            "current-task.yaml",
            "requirements.yaml",
            "invariants.yaml",
            "gate.yaml",
            "impact.yaml",
            "observability.yaml",
        ):
            shutil.copy2(templates_dir() / name, staged / name)
        (staged / "alignment.yaml").unlink(missing_ok=True)
        (staged / "alignment-freeze.yaml").unlink(missing_ok=True)
        (staged / "plan.yaml").unlink(missing_ok=True)
        (staged / "plan-execution.yaml").unlink(missing_ok=True)
        for name in ("findings", "evidence"):
            shutil.rmtree(staged / name, ignore_errors=True)
            (staged / name).mkdir()
        task = load_task(staged)
        task["task"]["id"] = task_id
        task["task"]["title"] = title
        task["timestamps"]["created_at"] = datetime.datetime.now(
            datetime.UTC
        ).isoformat()
        initialize_task_git(task, head)
        restore_architecture_mode(staged, architecture_mode)
        save_task(staged, task)
        from .task_replacement import install_replacement_scope

        install_replacement_scope(staged, archive)
        publish_replacement(harness_dir, staged)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"TASK_REPLACEMENT_FAILED: {exc}", file=sys.stderr)
        return 2
    print(f"OK: archived task, created {task_id}")
    return 0


@_publication_entry
def cmd_task_recover(task_id: str, title: str, reason: str) -> int:
    """Atomically archive active task and publish replacement task."""
    import re
    import shutil

    import yaml

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        print("INVALID TASK ID", file=sys.stderr)
        return 2
    if not reason.strip():
        print("RECOVERY_REASON_REQUIRED", file=sys.stderr)
        return 2
    harness_dir = Path(".harness")
    old = load_task(harness_dir)
    if old.get("state") in {"DONE", "ESCALATED"}:
        print("task recover requires active task", file=sys.stderr)
        return 1
    if not _task_identity_available(harness_dir, task_id, old):
        return 2
    old_id = old.get("task", {}).get("id") or "UNKNOWN"
    try:
        head = task_git_head_or_error()
    except workspace.WorkspaceError as exc:
        print(f"TASK_GIT_BASELINE_REQUIRED: {exc}", file=sys.stderr)
        return 2
    try:
        architecture_mode = trusted_architecture_mode(harness_dir, old)
        from .task_replacement import publish_bound_replacement
        if publish_bound_replacement(harness_dir, old, task_id, title, 'RECOVER', head, architecture_mode, reason):
            print(f"OK: recovered {old_id}, created {task_id}")
            return 0
        staged = replacement_workspace(harness_dir)
        timestamp = datetime.datetime.now(datetime.UTC).strftime(
            "%Y%m%dT%H%M%S%fZ"
        )
        archive = staged / "history" / f"{old_id}-{timestamp}"
        archive.mkdir(parents=True, exist_ok=False)
        for name in (
            "current-task.yaml",
            "requirements.yaml",
            "invariants.yaml",
            "gate.yaml",
            "impact.yaml",
            "observability.yaml",
            "plan.yaml",
            "plan-execution.yaml",
            "alignment.yaml",
            "alignment-freeze.yaml",
            "findings",
            "evidence",
        ):
            source = staged / name
            if source.exists():
                shutil.copytree(
                    source, archive / name
                ) if source.is_dir() else shutil.copy2(source, archive / name)
        audit = {
            "recovered_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "reason": reason,
            "previous_task_id": old_id,
            "previous_state": old.get("state"),
            "replacement_task_id": task_id,
        }
        (archive / "recovery.yaml").write_text(
            yaml.safe_dump(audit, sort_keys=False), encoding="utf-8"
        )
        for name in (
            "current-task.yaml",
            "requirements.yaml",
            "invariants.yaml",
            "gate.yaml",
            "impact.yaml",
            "observability.yaml",
        ):
            shutil.copy2(templates_dir() / name, staged / name)
        (staged / "alignment.yaml").unlink(missing_ok=True)
        (staged / "alignment-freeze.yaml").unlink(missing_ok=True)
        (staged / "plan.yaml").unlink(missing_ok=True)
        (staged / "plan-execution.yaml").unlink(missing_ok=True)
        for name in ("findings", "evidence"):
            shutil.rmtree(staged / name, ignore_errors=True)
            (staged / name).mkdir()
        task = load_task(staged)
        task["task"]["id"] = task_id
        task["task"]["title"] = title
        task["timestamps"]["created_at"] = datetime.datetime.now(
            datetime.UTC
        ).isoformat()
        initialize_task_git(task, head)
        restore_architecture_mode(staged, architecture_mode)
        save_task(staged, task)
        from .task_replacement import install_replacement_scope

        install_replacement_scope(staged, archive)
        publish_replacement(harness_dir, staged)
    except _EXPECTED_COMMAND_ERRORS as exc:
        print(f"TASK_REPLACEMENT_FAILED: {exc}", file=sys.stderr)
        return 2
    print(f"OK: recovered {old_id}, created {task_id}")
    return 0


def _render_task_prune_result(value: dict, error_code: str | None = None) -> int:
    """Emit one bounded prune result, including when an output stream fails."""
    import json
    import re

    from . import task_prune
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"))
    try:
        print(rendered)
    except (OSError, UnicodeError):
        task_id = value.get("task_id")
        if not isinstance(task_id, str) or not task_prune.TASK_ID.fullmatch(task_id):
            task_id = "UNKNOWN"
        safe_plan_id = value.get("plan_id")
        if not isinstance(safe_plan_id, str) or not re.fullmatch(
            r"task-prune-plan/v1:[0-9a-f]{64}", safe_plan_id
        ):
            safe_plan_id = ""
        counts = {
            name: count if isinstance(count, int) and count >= 0 else 0
            for name, count in task_prune.empty_counts().items()
            for count in [value.get("counts", {}).get(name)]
        }
        emergency = task_prune.result(
            task_id,
            safe_plan_id,
            "RESULT_EMISSION_FAILED",
            counts,
            value.get("phase")
            if value.get("phase") in {"preview", "complete", "partial", "refused"}
            else "refused",
            value.get("mutation_started") is True,
        )
        try:
            print(
                json.dumps(emergency, sort_keys=True, separators=(",", ":")),
                file=sys.stderr,
            )
        except (OSError, UnicodeError):
            pass
        return 2
    if error_code is not None or value["reason"] not in {"READY", "NOOP", "APPLIED"}:
        try:
            print(error_code or f"TASK_PRUNE_{value['reason']}", file=sys.stderr)
        except (OSError, UnicodeError):
            pass
        return 2
    return 0


def render_task_prune_refusal(reason: str) -> int:
    """Render a zero-count refusal before repository-bound prune work begins."""
    from . import task_prune

    value = task_prune.result(
        "UNKNOWN", "", reason, task_prune.empty_counts(), "refused", False,
    )
    error_code = (
        "TASK_PRUNE_ARGUMENTS_INVALID"
        if reason == "INVALID_ARGUMENTS"
        else f"TASK_PRUNE_{reason}"
    )
    return _render_task_prune_result(value, error_code)


def cmd_task_prune(apply: bool = False, plan_id: str | None = None) -> int:
    """Render one bounded JSON result for manual task-history pruning."""
    from . import task_prune
    from .transaction_recovery import PublicationAdmissionError

    try:
        value = (
            task_prune.apply(Path(".harness"), plan_id or "")
            if apply
            else task_prune.preview(Path(".harness"))
        )
    except PublicationAdmissionError:
        value = task_prune.result(
            "UNKNOWN", "", "PENDING_PUBLICATION", task_prune.empty_counts(),
            "refused", False,
        )
    except task_prune.PruneError as exc:
        value = task_prune.result(
            "UNKNOWN", "", exc.code, task_prune.empty_counts(), "refused", False,
        )
    except (OSError, UnicodeError, ValueError, RecursionError):
        value = task_prune.result(
            "UNKNOWN", "", "PRUNE_INPUT_INVALID", task_prune.empty_counts(),
            "refused", False,
        )
    return _render_task_prune_result(value)


AUTHORIZATION_ACTIONS = (
    "commit",
    "push",
    "create_mr",
    "ready_mr",
    "merge",
    "deploy",
)


def _authorization_record(granted: bool = False) -> dict:
    return {"granted": granted, "granted_at": None, "source": None}


def authorization_granted(task: dict, action: str) -> bool:
    """Check one supported action's persisted authorization."""
    normalized = (task.get("authorizations") or {}).get(action)
    return isinstance(normalized, dict) and normalized.get("granted") is True


@_publication_entry
def cmd_authorize(action: str, granted: bool) -> int:
    if action not in AUTHORIZATION_ACTIONS:
        print("AUTHORIZATION_ACTION_INVALID", file=sys.stderr)
        return 2
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    records = task.setdefault("authorizations", {})
    for name in AUTHORIZATION_ACTIONS:
        records.setdefault(name, _authorization_record())
    records[action] = {
        "granted": granted,
        "granted_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "source": "user",
    }
    save_task(harness_dir, task)
    return 0


def legacy_boundary_baseline(document: dict) -> dict[str, list[str]]:
    """Conservative migration baseline for legacy in-document freezes."""
    return {"interface": list(document["interface_contract_ids"]), "permission": [], "persistence": []}


def current_boundary_refs(document: dict, impact: dict) -> dict[str, list[str]]:
    """Compatibility wrapper for canonical impact boundary normalization."""
    return impact_domain.current_boundary_refs(document, impact)


def typed_contracts(impact: dict) -> list[dict[str, str]]:
    """Compatibility wrapper for canonical impact normalization."""
    return impact_domain.typed_contracts(impact)


def _impact():
    import yaml

    path = Path(".harness/impact.yaml")
    default = {
        "impact": {
            "changed": [],
            "direct_dependents": [],
            "contracts": [],
            "interfaces": [],
            "risks": [],
            "required_tests": [],
        }
    }
    try:
        document = (yaml.safe_load(source_access.read_regular_bytes_beneath(path, path.parent))
                    if path.exists() or path.is_symlink() else default)
        if not isinstance(document, dict) or not isinstance(document.get("impact"), dict):
            raise ValueError("invalid impact mapping")
        impact = document["impact"]
        for key in default["impact"]:
            value = impact.setdefault(key, [])
            if not isinstance(value, list):
                raise ValueError("invalid impact list")
            if key == "interfaces":
                if any(not isinstance(item, dict) for item in value):
                    raise ValueError("invalid interface record")
            elif key != "contracts" and any(not isinstance(item, str) or not item for item in value):
                raise ValueError("invalid impact item")
        impact_domain.typed_contracts(impact)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        raise HarnessStateError("IMPACT_CONTRACT_INVALID") from exc
    return path, document


def cmd_evidence_plan(json_output: bool, *, preflight_request: 'PreflightRequest | None' = None) -> int:
    if preflight_request is not None:
        from .preflight import run_preflight

        report = run_preflight(Path('.harness'), preflight_request)
        print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return report['exit_code']
    from .context.model import ContextBuildError
    from .evidence_plan import plan_evidence

    try:
        report = plan_evidence(Path('.harness'))
        rendered = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) if json_output else yaml.safe_dump(report, sort_keys=False, allow_unicode=True)
        print(rendered)
    except ContextBuildError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, quality_gate.AlignmentRepairRequired):
        print('INVALID_HARNESS_STATE: evidence plan sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact_reconcile(args) -> int:
    from ._scope_replay import TestScopeError
    from .context.model import ContextBuildError
    from .test_scope import apply_reconciliation, plan_reconciliation

    try:
        path = Path(args.source_file).absolute()
        proposal = yaml.safe_load(source_access.read_regular_bytes_beneath(path, path.parent))
        operation = plan_reconciliation if args.dry_run else apply_reconciliation
        report = operation(Path('.harness'), proposal)
        print(yaml.safe_dump(report, sort_keys=False, allow_unicode=True))
    except (TestScopeError, ContextBuildError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, quality_gate.AlignmentRepairRequired):
        print('INVALID_HARNESS_STATE: reconciliation sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact_migrate_scope(args) -> int:
    from ._scope_replay import TestScopeError
    from .context.model import ContextBuildError
    from .test_scope import migrate_test_scope

    try:
        path = Path(args.source_file).absolute()
        proposal = yaml.safe_load(source_access.read_regular_bytes_beneath(path, path.parent))
        report = migrate_test_scope(Path('.harness'), proposal)
        print(yaml.safe_dump(report, sort_keys=False, allow_unicode=True))
    except (TestScopeError, ContextBuildError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, quality_gate.AlignmentRepairRequired):
        print('INVALID_HARNESS_STATE: scope migration sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact(action, value=None, reason=None, args=None):
    if action == 'reconcile':
        return cmd_impact_reconcile(args)
    if action == 'migrate-scope':
        return cmd_impact_migrate_scope(args)
    if action == 'add-test':
        from ._scope_replay import add_required_test
        from .context.model import ContextBuildError

        try:
            add_required_test(Path('.harness'), value)
        except (ValueError, OSError, ContextBuildError, quality_gate.AlignmentRepairRequired) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    return _cmd_impact_regular(action, value, reason, args)


@_publication_entry
def _cmd_impact_regular(action, value=None, reason=None, args=None):
    import yaml

    try:
        path, document = _impact()
    except HarnessStateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    impact = document["impact"]
    if action == "show":
        print(yaml.safe_dump(document, sort_keys=False))
        return 0
    harness_dir = Path(".harness")
    task = load_task(harness_dir)
    if "scope" not in task:
        task["scope"] = {
            "owned_paths": list(impact.get("changed", [])),
            "protected_user_paths": [],
        }
        save_task(harness_dir, task)
    scope = task["scope"]
    if action == "scope":
        effective = workspace.project_task_scope(
            task,
            impact,
            inspected_paths=workspace.observability_inspected_paths(harness_dir),
        )
        print(
            yaml.safe_dump(
                {
                    "owned_paths": scope.get("owned_paths", []),
                    "protected_user_paths": scope.get("protected_user_paths", []),
                    "effective_scope": list(effective),
                },
                sort_keys=False,
            )
        )
        return 0
    if action in {"adopt-path", "ignore-user-path"}:
        owned, protected = scope["owned_paths"], scope["protected_user_paths"]
        if action == "adopt-path":
            user_changes = (task.get("risk") or {}).get("user_changes", {})
            paths = list(user_changes.get("paths", []))
            if value in paths:
                if (
                    "path_fingerprints" not in user_changes
                    and workspace.protected_user_changes_fingerprint(user_changes)
                    != user_changes.get("fingerprint")
                ):
                    print("USER_CHANGE_BASELINE_STALE", file=sys.stderr)
                    return 1
                if "path_fingerprints" not in user_changes:
                    user_changes["version"] = 2
                    user_changes["path_fingerprints"] = workspace.protected_path_fingerprints(
                        tuple(paths)
                    )
                user_changes["paths"] = [path for path in paths if path != value]
                user_changes["path_fingerprints"].pop(value, None)
                user_changes["fingerprint"] = workspace.aggregate_protected_path_fingerprints(
                    user_changes["path_fingerprints"]
                )
            if value not in owned:
                owned.append(value)
            if value in protected:
                protected.remove(value)
        elif value in owned or value in {item["ref"] for item in typed_contracts(impact)}:
            print("PROTECTED_PATH_OWNED", file=sys.stderr)
            return 1
        elif value not in protected:
            protected.append(value)
        save_task(harness_dir, task)
        return 0
    if action == "add-interface":
        if (
            task.get("risk", {}).get("profile") == "FAST"
            and args.visibility == "external"
        ):
            print("PUBLIC_INTERFACE_RISK_ESCALATION_REQUIRED", file=sys.stderr)
            return 1
        impact.setdefault("interfaces", []).append(
            {
                "id": value,
                "kind": args.kind,
                "visibility": args.visibility,
                "consumers": args.consumer,
                "compatibility": args.compatibility,
                "affected_contracts": [],
                "contract_id": args.contract_id,
            }
        )
        transaction.atomic_write(
            path, yaml.safe_dump(document, sort_keys=False).encode()
        )
        return 0
    key = {
        "add-change": "changed",
        "add-dependent": "direct_dependents",
        "add-contract": "contracts",
        "add-risk": "risks",
    }.get(action)
    if key:
        if action == "add-contract":
            if value not in {item["ref"] for item in typed_contracts(impact)}:
                impact[key].append({"ref": value, "kind": args.kind})
        elif value not in impact[key]:
            impact[key].append(value)
        if action == "add-change":
            if value not in scope["owned_paths"]:
                scope["owned_paths"].append(value)
            if value in scope["protected_user_paths"]:
                scope["protected_user_paths"].remove(value)
            save_task(harness_dir, task)
    transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
    return 0
