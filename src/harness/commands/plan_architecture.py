"""Plan status/mutation/surface and Architecture control-plane commands."""

from __future__ import annotations

import json
import sys

import yaml

from harness.commands._common import (
    _cp,
    cp_harness_root,
    cp_load_task,
    cp_print,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)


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
    from harness.plan_surface_append import (
        PlanSurfaceAppendError,
        preview_surface_append,
    )

    try:
        result = preview_surface_append(
            cp_harness_root(), args.item_id, tuple(args.surface),
            reason=args.reason, decision_id=args.decision_id,
        )
    except PlanSurfaceAppendError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    if args.plan_json:
        cp_print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    else:
        cp_print("PLAN_SURFACE_PREVIEW " + result["preview_sha256"])
        cp_print("DRY_RUN_ONLY: no Plan change or write authorization executed")
    return 0


@_publication_entry
def cmd_plan_status(json_output: bool, verbose: bool = False) -> int:
    from harness import plan_reporting

    harness_dir = cp_harness_root()
    plan = None
    assessment = None
    try:
        task = cp_load_task(harness_dir)
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        report = _cp().plan_reconciliation.effective_plan_reconciliation(task)
        if report["enabled"]:
            plan, execution = _cp().plan_reconciliation.load_plan_artifacts(
                harness_dir, optional=True
            )
            current = _cp().workspace.snapshot()
            assessment = _cp().plan_reconciliation.assess_plan_reconciliation_documents(
                harness_dir,
                task,
                plan,
                execution,
                head=current.head,
                workspace=current.fingerprint,
            )
            report = _cp().plan_reconciliation.plan_status_report(
                task, plan, execution, assessment
            )
        if verbose:
            if assessment is None:
                report = {**report, "items": []}
            else:
                report = plan_reporting.with_verbose_items(report, plan, assessment)
    except (
        _cp().HarnessStateError,
        OSError,
        yaml.YAMLError,
        _cp().quality_gate.InvalidHarnessState,
        _cp().plan_reconciliation.PlanArtifactError,
        _cp().decision.DecisionError,
        _cp().evidence_validator.EvidenceValidationError,
        _cp().EvidenceReferenceError,
        _cp().source_access.ContextBuildError,
        _cp().workspace.WorkspaceError,
    ) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if json_output:
        cp_print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    else:
        cp_print(_cp()._render_plan_status(report))
    return 0


@_publication_entry
def cmd_plan_sync_markdown(target: str) -> int:
    from harness import plan_markdown

    harness_dir = cp_harness_root()
    try:
        task = cp_load_task(harness_dir)
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        changed = plan_markdown.sync_plan_markdown(
            harness_dir, _cp().Path.cwd(), task, target
        )
    except plan_markdown.PlanMarkdownError as exc:
        cp_print(exc.code, file=sys.stderr)
        return 1
    except (
        _cp().HarnessStateError,
        OSError,
        yaml.YAMLError,
        _cp().quality_gate.InvalidHarnessState,
        _cp().plan_reconciliation.PlanArtifactError,
        _cp().decision.DecisionError,
        _cp().evidence_validator.EvidenceValidationError,
        _cp().EvidenceReferenceError,
        _cp().source_access.ContextBuildError,
        _cp().workspace.WorkspaceError,
    ) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    cp_print("PLAN_MARKDOWN_UPDATED" if changed else "PLAN_MARKDOWN_UNCHANGED")
    return 0


@_publication_entry
def cmd_plan_sync_fingerprint() -> int:
    try:
        changed = _cp().plan_reconciliation.sync_plan_fingerprint(cp_harness_root())
    except _cp().plan_reconciliation.PlanMutationError as exc:
        cp_print(exc.code, file=sys.stderr)
        _cp()._print_next_step(exc.code, stream=sys.stderr)
        return 1
    except (
        OSError,
        yaml.YAMLError,
        _cp().plan_reconciliation.PlanArtifactError,
    ) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    cp_print("PLAN_FINGERPRINT_UPDATED" if changed else "PLAN_FINGERPRINT_UNCHANGED")
    return 0


@_publication_entry
def cmd_plan_mutation(args) -> int:
    harness_dir = cp_harness_root()
    disposition = getattr(args, "plan_disposition", None)
    action = {
        "begin": "BEGIN",
        "block": "BLOCK",
        "resume": "RESUME",
        "reconcile": "RECONCILE",
        "refresh-proof": "REFRESH_PROOF",
        "upgrade-execution": "UPGRADE_EXECUTION",
    }[args.plan_command]
    request = _cp().plan_reconciliation.PlanMutationRequest(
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
        task = cp_load_task(harness_dir)
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        changed = _cp().plan_reconciliation.mutate_plan_execution(
            harness_dir, task, request
        )
    except _cp().plan_reconciliation.PlanMutationError as exc:
        cp_print(exc.code, file=sys.stderr)
        _cp()._print_next_step(exc.code, stream=sys.stderr)
        return 1
    except (
        _cp().HarnessStateError,
        OSError,
        yaml.YAMLError,
        _cp().quality_gate.InvalidHarnessState,
        _cp().plan_reconciliation.PlanArtifactError,
        _cp().decision.DecisionError,
        _cp().evidence_validator.EvidenceValidationError,
        _cp().EvidenceReferenceError,
        _cp().source_access.ContextBuildError,
        _cp().workspace.WorkspaceError,
    ) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    cp_print("PLAN_EXECUTION_UPDATED" if changed else "PLAN_EXECUTION_UNCHANGED")
    return 0


@_publication_entry
def cmd_architecture(args) -> int:
    """Dispatch Architecture mutations and deterministic read-only projections."""
    from harness.architecture import ArchitectureError

    harness_dir = cp_harness_root()
    command = args.architecture_command
    try:
        if command == "publish":
            changed = _cp().architecture_store.publish_architecture(
                harness_dir, _cp().Path(args.source_file)
            )
            cp_print("ARCHITECTURE_PUBLISHED" if changed else "ARCHITECTURE_UNCHANGED")
            return 0
        if command == "scope":
            changed = _cp().architecture_store.mutate_architecture_scope(
                harness_dir, args.architecture_scope_action, args.module_id
            )
            cp_print(
                "ARCHITECTURE_SCOPE_UPDATED"
                if changed
                else "ARCHITECTURE_SCOPE_UNCHANGED"
            )
            return 0
        if command == "validate":
            report = _cp().architecture_store.validate_architecture(harness_dir)
            if args.architecture_json:
                cp_print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                cp_print("Architecture: VALID")
                cp_print(f"Fingerprint: {report['fingerprint']}")
                cp_print(f"Modules: {', '.join(report['modules']) or '-'}")
                cp_print(f"Ownership rules: {report['ownership_rules']}")
            return 0
        if command == "resolve":
            report = _cp().architecture_store.resolve_architecture_path(
                harness_dir, args.path
            )
            if args.architecture_json:
                cp_print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                cp_print(f"{report['path']}: {report['status']}")
                cp_print(f"Kind: {report['kind'] or '-'}")
                cp_print(f"Modules: {', '.join(report['modules']) or '-'}")
                cp_print(f"Rule: {report['rule_id'] or '-'}")
            return 0
        if command == "summary":
            report = _cp().architecture_store.summary_architecture(harness_dir)
            if args.architecture_json:
                cp_print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                cp_print(yaml.safe_dump(report, sort_keys=False).rstrip())
            return 0
        if command == "check":
            report = _cp().architecture_store.check_architecture(harness_dir)
            if args.architecture_json:
                cp_print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                cp_print(f"Architecture check: {report['status'].upper()}")
                cp_print(
                    "Unexpected modules: "
                    + (", ".join(report["unexpected_modules"]) or "-")
                )
                cp_print(f"Diagnostics: {len(report['diagnostics'])}")
            return 0
    except (ArchitectureError, _cp().workspace.WorkspaceError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 1
    except (OSError, yaml.YAMLError, ValueError, TypeError, KeyError) as exc:
        cp_print(f"ARCHITECTURE_OPERATION_FAILED: {exc}", file=sys.stderr)
        return 2
    cp_print("ARCHITECTURE_COMMAND_INVALID", file=sys.stderr)
    return 2
