"""Task state transitions, contract realignment checks, resume, and admission commands."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import yaml

from harness.commands._common import (
    _cp,
    cp_findings,
    cp_harness_root,
    cp_impact,
    cp_load_task,
    cp_print,
    cp_save_task,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)

if TYPE_CHECKING:
    from pathlib import Path


def _record_contract_change(
    harness_dir: Path, task: dict, document: dict, *, reason_code: str, boundary_ref: str
) -> None:
    """Persist one auditable contract-change proposal for current task."""
    directory = harness_dir / "findings"
    paths = list(_cp().source_access.members(directory, "FND-*.yaml"))
    existing = [yaml.safe_load(_cp().source_access.read_text(path)) for path in paths]
    expected_hash = document["freeze"]["contract_hash"]
    actual_hash = _cp().alignment.contract_hash(document)
    kinds = {"SCOPE_DRIFT_API": "interface", "SCOPE_DRIFT_PERMISSION": "permission", "SCOPE_DRIFT_PERSISTENCE": "persistence"}
    kind = kinds.get(reason_code)
    direction = None
    if kind:
        sealed = yaml.safe_load(_cp().source_access.read_text(harness_dir / "alignment-freeze.yaml"))
        impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
        direction = (
            boundary_ref in sealed["boundary_refs"][kind],
            boundary_ref in _cp().current_boundary_refs(document, impact.get("impact", {}))[kind],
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
    _cp().quality_gate.validate_schema(
        finding, "alignment-finding.schema.json", directory / f"{finding['id']}.yaml"
    )
    _cp().transaction.atomic_write(
        directory / f"{finding['id']}.yaml", yaml.safe_dump(finding, sort_keys=False).encode()
    )


def _specifying_contract_admission(harness_dir: Path, task: dict) -> list[str]:
    """Return deterministic pre-PLANNED contract diagnostics."""
    requirements_path = harness_dir / "requirements.yaml"
    invariants_path = harness_dir / "invariants.yaml"
    requirements = yaml.safe_load(requirements_path.read_text(encoding="utf-8"))
    invariants = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
    _cp().quality_gate.validate_schema(requirements, "requirement.schema.json", requirements_path)
    _cp().quality_gate.validate_schema(invariants, "invariant.schema.json", invariants_path)
    document = _cp().alignment.load_alignment(harness_dir)
    issues = _cp()._alignment_completeness_issues(harness_dir, task, document, requirements)
    diagnostics = [f"{issue.subject_id or 'ALIGNMENT'}: {issue.code}" for issue in issues]
    for records, key in ((requirements["requirements"], "test_plan"), (invariants["invariants"], "test_plan")):
        for record in records:
            for case in record.get(key, {}).get("cases", []):
                if case.get("strategy") != "manual" and not case.get("tests"):
                    diagnostics.append(f"{record['id']}/{case['id']}: TEST_BINDING_REQUIRED")
    return diagnostics


def _run_gate_preflight(harness_dir: Path) -> int | None:
    try:
        status, blockers = _cp().quality_gate.run_gate(harness_dir, allow_preflight=True)
    except _cp().quality_gate.AlignmentRepairRequired as exc:
        cp_print(str(exc), file=sys.stderr)
        return 1
    except (*_cp().quality_gate.gate_command_errors(), RecursionError) as exc:
        cp_print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
        return 2
    if status != "PASS":
        _cp()._print_preflight_failure(blockers)
        return 1
    return None


def _guard_implementing_to_verifying(
    harness_dir: Path, task: dict, profile: str | None
) -> int | None:
    if profile not in {"STANDARD", "STRICT"}:
        return None
    try:
        document = _cp().alignment.load_alignment(harness_dir)
        _cp().alignment.validate_freeze(document)
        impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
        decisions = _cp().decision.load_decisions(harness_dir)
        current_refs = _cp().current_boundary_refs(document, impact.get("impact", {}))
        mode = _cp()._architecture_mode(harness_dir)
        facts = _cp()._architecture_freeze_facts(
            harness_dir, task, require_existing_v2=mode == "required"
        )
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if not _cp().source_access.exists(sealed_path):
            _cp().alignment.validate_sealed_freeze(
                harness_dir,
                document,
                decisions=decisions,
                boundary_refs=_cp().legacy_boundary_baseline(document),
                bootstrap_legacy_off=mode == "off",
                architecture_facts=facts,
            )
        drift = _cp().alignment.sealed_freeze_drift(
            harness_dir,
            document,
            decisions=decisions,
            boundary_refs=current_refs,
            bootstrap_legacy_off=False,
            architecture_facts=facts,
        )
        if drift:
            for issue in drift:
                _cp()._record_contract_change(
                    harness_dir,
                    task,
                    document,
                    reason_code=issue.code,
                    boundary_ref=issue.subject_id or "alignment.yaml",
                )
            _cp()._print_authority_halt(drift[0].code)
            cp_print(
                "CONTRACT_CHANGED" if drift[0].code == "CONTRACT_CHANGED" else "SCOPE_DRIFT",
                file=sys.stderr,
            )
            return 1
    except _cp().alignment.AlignmentError as exc:
        return _handle_verifying_alignment_error(harness_dir, task, exc)
    except ValueError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    if profile == "STRICT":
        return _guard_strict_plan_verification_entry(harness_dir, task)
    return None


def _handle_verifying_alignment_error(harness_dir: Path, task: dict, exc: Exception) -> int:
    try:
        document = _cp().alignment.load_alignment(harness_dir)
        freeze = document["freeze"]
    except (_cp().alignment.AlignmentError, KeyError, TypeError):
        document = None
        freeze = {}
    if not (freeze.get("frozen") and freeze.get("frozen_at")):
        cp_print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
        cp_print(str(exc), file=sys.stderr)
        return 1
    stored = freeze.get("contract_hash")
    changed = bool(stored and stored != _cp().alignment.contract_hash(document))
    if changed or str(exc) == "CONTRACT_CHANGED":
        _cp()._record_contract_change(
            harness_dir,
            task,
            document,
            reason_code="CONTRACT_CHANGED",
            boundary_ref="alignment.yaml",
        )
        _cp()._print_authority_halt("CONTRACT_CHANGED")
    elif _cp().blocker_module.is_user_authority_blocker(str(exc)):
        _cp()._print_authority_halt(str(exc))
    else:
        cp_print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
        cp_print(str(exc), file=sys.stderr)
    return 1


def _guard_strict_plan_verification_entry(harness_dir: Path, task: dict) -> int | None:
    try:
        plan_blockers = _cp().plan_reconciliation.validate_plan_verification_entry(
            harness_dir, task
        )
    except (
        _cp().plan_reconciliation.PlanArtifactError,
        _cp().decision.DecisionError,
        ValueError,
    ) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if plan_blockers:
        cp_print("PLAN_RECONCILIATION_BLOCKED", file=sys.stderr)
        for blocker in plan_blockers:
            source = blocker.source or "PLAN"
            cp_print(f"  {source}: {blocker.code}", file=sys.stderr)
        return 1
    return None


def _guard_classified_fast_entry(harness_dir: Path, task: dict) -> int | None:
    proposed = [
        record
        for record in _cp().decision.load_decisions(harness_dir)
        if record["task_id"] == task["task"]["id"] and record["status"] == "PROPOSED"
    ]
    if proposed:
        cp_print("OPEN_DECISION", file=sys.stderr)
        _cp()._print_authority_halt("OPEN_DECISION")
        return 1
    alignment_path = harness_dir / "alignment.yaml"
    if not _cp().source_access.exists(alignment_path):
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
        _cp().transaction.atomic_write(alignment_path, yaml.safe_dump(document, sort_keys=False).encode())
    return None


def _guard_planned_standard_admission(harness_dir: Path, task: dict) -> int | None:
    requirements_path = harness_dir / "requirements.yaml"
    invariants_path = harness_dir / "invariants.yaml"
    try:
        requirements = yaml.safe_load(requirements_path.read_text(encoding="utf-8"))
        invariants = yaml.safe_load(invariants_path.read_text(encoding="utf-8"))
        _cp().quality_gate.validate_schema(
            requirements, "requirement.schema.json", requirements_path
        )
        _cp().quality_gate.validate_schema(
            invariants, "invariant.schema.json", invariants_path
        )
        issues = _cp().test_plan.validate_test_plan(requirements, invariants)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print("TEST_PLAN_BLOCKED", file=sys.stderr)
        cp_print(f"  TEST_PLAN_SCHEMA_INVALID: {exc}", file=sys.stderr)
        cp_print("Next: harness check admission", file=sys.stderr)
        return 1
    if issues:
        cp_print("TEST_PLAN_BLOCKED", file=sys.stderr)
        for issue in issues:
            subject = issue.requirement_id or issue.invariant_id or "TEST_PLAN"
            cp_print(f"  {subject}: {issue.code}", file=sys.stderr)
        cp_print("Next: harness check admission", file=sys.stderr)
        return 1
    if (code := _guard_planned_alignment(harness_dir, task, requirements)) is not None:
        return code
    if _cp().plan_reconciliation.effective_plan_reconciliation(task)["enabled"]:
        try:
            plan_issues = _cp().plan_reconciliation.validate_plan_initialization(
                harness_dir, task
            )
        except _cp().plan_reconciliation.PlanArtifactError as exc:
            cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
            return 2
        if plan_issues:
            cp_print("PLAN_RECONCILIATION_BLOCKED", file=sys.stderr)
            for issue in plan_issues:
                cp_print(f"  {issue.code}: {issue.message}", file=sys.stderr)
            return 1
    return None


def _guard_planned_alignment(harness_dir: Path, task: dict, requirements: dict) -> int | None:
    try:
        alignment_document = _cp().alignment.load_alignment(harness_dir)
        alignment_issues = _cp()._alignment_completeness_issues(
            harness_dir, task, alignment_document, requirements
        )
    except (_cp().alignment.AlignmentError, _cp().decision.DecisionError) as exc:
        cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
        cp_print(f"  ALIGNMENT_INVALID: {exc}", file=sys.stderr)
        cp_print("Next: harness check admission", file=sys.stderr)
        return 1
    if alignment_issues:
        authority = next(
            (
                issue for issue in alignment_issues
                if issue.code == "OPEN_DECISION"
                or _cp().blocker_module.is_user_authority_blocker(issue.code)
            ),
            None,
        )
        if authority:
            _cp()._print_authority_halt(authority.code)
        cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
        for issue in alignment_issues:
            subject = issue.subject_id or "ALIGNMENT"
            cp_print(f"  {subject}: {issue.code}", file=sys.stderr)
        if authority is None:
            cp_print("Next: harness check admission", file=sys.stderr)
        return 1
    try:
        _cp().alignment.validate_freeze(alignment_document)
        impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
        mode = _cp()._architecture_mode(harness_dir)
        facts = _cp()._architecture_freeze_facts(
            harness_dir, task, require_existing_v2=mode == "required"
        )
        _cp().alignment.validate_sealed_freeze(
            harness_dir,
            alignment_document,
            decisions=_cp().decision.load_decisions(harness_dir),
            boundary_refs=_cp().current_boundary_refs(
                alignment_document, impact.get("impact", {})
            ),
            bootstrap_legacy_off=mode == "off",
            architecture_facts=facts,
        )
    except (_cp().alignment.AlignmentError, _cp().decision.DecisionError, ValueError) as exc:
        code = str(exc)
        if _cp().blocker_module.is_user_authority_blocker(code):
            _cp()._print_authority_halt(code)
            cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
            cp_print(f"  {code}: {exc}", file=sys.stderr)
            return 1
        cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
        cp_print(f"  ALIGNMENT_FREEZE_INVALID: {exc}", file=sys.stderr)
        cp_print("Next: harness check admission", file=sys.stderr)
        return 1
    return None


def _guard_planned_to_implementing(
    harness_dir: Path, task: dict, profile: str | None
) -> int | None:
    decision_path = harness_dir / "evidence" / "minimal-implementation.yaml"
    try:
        minimal_decision = yaml.safe_load(decision_path.read_text(encoding="utf-8"))
        _cp().complexity.validate_minimal_decision(minimal_decision)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"MINIMAL_IMPLEMENTATION_REQUIRED: {exc}", file=sys.stderr)
        return 1
    if profile in {"STANDARD", "STRICT"}:
        return _guard_planned_standard_admission(harness_dir, task)
    return None


def _guard_verifying_to_reviewing(harness_dir: Path) -> int | None:
    if (code := _run_gate_preflight(harness_dir)) is not None:
        return code
    review_path = harness_dir / "evidence" / "complexity-review.json"
    try:
        review = json.loads(review_path.read_text(encoding="utf-8"))
        fingerprint = _cp().collect_evidence.workspace_fingerprint()
        _cp().evidence_validator.validate_evidence(
            review,
            current_head=_cp().quality_gate.git_head(),
            current_workspace=fingerprint,
            expected_success=True,
        )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"COMPLEXITY_REVIEW_REQUIRED: {exc}", file=sys.stderr)
        return 1
    return None


def _guard_converged_to_done(harness_dir: Path) -> int | None:
    try:
        status, _ = _cp().quality_gate.run_gate(harness_dir, allow_converged=True)
    except _cp().quality_gate.AlignmentRepairRequired as exc:
        cp_print(str(exc), file=sys.stderr)
        return 1
    except _cp().quality_gate.gate_command_errors() as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if status != "PASS":
        cp_print("CURRENT_GATE_PASS_REQUIRED", file=sys.stderr)
        return 1
    return None


def _guard_state_transition_policy(
    harness_dir: Path,
    task: dict,
    current: str | None,
    target: str,
    profile: str | None,
    reason: str | None,
) -> int | None:
    if current == "CREATED" and target != "CLASSIFIED":
        cp_print("TASK_CLASSIFICATION_REQUIRED", file=sys.stderr)
        return 1
    if current == "CLASSIFIED" and (
        (profile == "FAST" and target != "IMPLEMENTING")
        or (profile in {"STANDARD", "STRICT"} and target != "SPECIFYING")
    ):
        cp_print("PROFILE_ENTRY_STATE_REQUIRED", file=sys.stderr)
        return 1
    if current == "CLASSIFIED" and profile == "FAST" and target == "IMPLEMENTING":
        return _guard_classified_fast_entry(harness_dir, task)
    if current == "BLOCKED":
        cp_print("RESUME_REQUIRED: use harness resume", file=sys.stderr)
        return 1
    if current == "IMPLEMENTING" and target == "SPECIFYING":
        if reason not in {"CONTRACT_CHANGED", "SCOPE_DRIFT", "NEW_REQUIRED_DECISION"}:
            cp_print("REALIGN_REASON_REQUIRED", file=sys.stderr)
            return 1
        if profile == "FAST":
            cp_print("RISK_ESCALATION_REQUIRED", file=sys.stderr)
            cp_print(f"harness task escalate Q2 --reason {reason}", file=sys.stderr)
            return 1
    if current == "REPRODUCING" and target == "REVIEWING":
        return _guard_reproducing_to_reviewing(harness_dir)
    if current == "REVIEWING" and target in {"GATING", "VERIFYING", "REPRODUCING"}:
        cp_print("REVIEW_OUTCOME_REQUIRED: use harness review outcome", file=sys.stderr)
        return 1
    if current == "GATING" and target in {"CONVERGED", "BLOCKED"}:
        cp_print("GATE_DECISION_REQUIRED: use harness gate", file=sys.stderr)
        return 1
    return _guard_edge_contract_gates(harness_dir, task, current, target, profile)


def _guard_reproducing_to_reviewing(harness_dir: Path) -> int | None:
    try:
        fixed = [
            finding
            for finding in cp_findings(harness_dir)
            if finding.get("status") == "FIXED"
        ]
    except _cp()._EXPECTED_COMMAND_ERRORS:
        cp_print("FINDING_STATE_INVALID", file=sys.stderr)
        return 2
    if fixed:
        cp_print(
            f"FINDING_REVIEW_RESUME_REQUIRED: use harness finding resume-review {fixed[0]['id']}",
            file=sys.stderr,
        )
        return 1
    return None


def _guard_edge_contract_gates(
    harness_dir: Path, task: dict, current: str | None, target: str, profile: str | None
) -> int | None:
    if current == "CONVERGED" and target == "DONE":
        return _guard_converged_to_done(harness_dir)
    if current == "SPECIFYING" and target == "PLANNED":
        try:
            diagnostics = _cp()._specifying_contract_admission(harness_dir, task)
        except _cp()._EXPECTED_COMMAND_ERRORS as exc:
            cp_print(f"CONTRACT_ADMISSION_INVALID: {exc}", file=sys.stderr)
            return 1
        if diagnostics:
            cp_print("CONTRACT_ADMISSION_BLOCKED", file=sys.stderr)
            for diagnostic in diagnostics:
                cp_print(f"  {diagnostic}", file=sys.stderr)
            return 1
    if current == "PLANNED" and target == "IMPLEMENTING":
        return _guard_planned_to_implementing(harness_dir, task, profile)
    if current == "VERIFYING" and target == "GATING" and profile != "FAST":
        cp_print(
            "REVIEW_OUTCOME_REQUIRED: STANDARD/STRICT tasks must use review outcome",
            file=sys.stderr,
        )
        return 1
    if current == "VERIFYING" and target == "REVIEWING" and profile != "FAST":
        return _guard_verifying_to_reviewing(harness_dir)
    if target == "VERIFYING" and profile != "FAST":
        _, impact = cp_impact()
        if not impact["impact"].get("required_tests"):
            cp_print(
                "IMPACT_ANALYSIS_REQUIRED: impact.required_tests is empty",
                file=sys.stderr,
            )
            return 1
    return None


def _publish_realignment_transition(
    harness_dir: Path, task: dict, task_source: bytes | None
) -> None:
    alignment_path = harness_dir / "alignment.yaml"
    seal_path = harness_dir / "alignment-freeze.yaml"
    original_alignment = (
        _cp().source_access.read_regular_bytes_beneath(alignment_path, harness_dir)
        if _cp().source_access.exists(alignment_path) else None
    )
    original_seal = (
        _cp().source_access.read_regular_bytes_beneath(seal_path, harness_dir)
        if _cp().source_access.exists(seal_path) else None
    )
    try:
        document = _cp().alignment.load_alignment(harness_dir)
    except _cp().alignment.AlignmentError:
        document = None  # SPECIFYING is recovery point for malformed drafts.
    artifacts = [_cp().transaction.StagedArtifact(
        "current-task.yaml", yaml.safe_dump(task, sort_keys=False).encode(), replace=True
    )]
    expected = {"current-task.yaml": task_source, "alignment-freeze.yaml": original_seal}
    if document is not None:
        document["freeze"] = {
            "frozen": False, "frozen_at": None, "contract_hash": None
        }
        artifacts.append(_cp().transaction.StagedArtifact(
            "alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode(), replace=True
        ))
        expected["alignment.yaml"] = original_alignment
    staged = _cp().transaction.stage(harness_dir, artifacts)
    outcome = _cp().transaction.PublicationOutcome()
    try:
        _cp().transaction.publish(
            harness_dir, staged, durable=True,
            replace_paths=frozenset(item.relative_path for item in artifacts),
            delete_paths=frozenset({"alignment-freeze.yaml"}),
            expected_sources=expected, expected_artifacts=tuple(artifacts),
            outcome=outcome,
        )
    except OSError:
        if not outcome.committed:
            raise
        _cp()._post_commit_warning("PUBLICATION_RETENTION_FAILED: task committed")
    try:
        _cp().telemetry.update_telemetry(harness_dir, task)
    except (OSError, _cp().telemetry.TelemetryError):
        _cp()._post_commit_warning("TELEMETRY_UPDATE_FAILED: task committed")


@_publication_entry(committed_success=True)
def cmd_transition(target: str, *, reason: str | None = None) -> int:
    harness_dir = cp_harness_root()
    task_source = (
        _cp().source_access.read_regular_bytes_beneath(harness_dir / "current-task.yaml", harness_dir)
        if target == "SPECIFYING" else None
    )
    task = cp_load_task(harness_dir)
    current = task.get("state")
    profile = (task.get("risk") or {}).get("profile")
    if target == "GATING" and current != "REVIEWING":
        if (code := _run_gate_preflight(harness_dir)) is not None:
            return code
    if target not in _cp().state_machine.STATES:
        cp_print(f"unknown target state: {target!r}", file=sys.stderr)
        return 2
    # Reject malformed task identity/state before any business logic fires.
    try:
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if target in {'VERIFYING', 'REVIEWING', 'GATING', 'CONVERGED', 'DONE'}:
        from harness._scope_replay import assess_test_scope_retirements

        scope_blockers = assess_test_scope_retirements(harness_dir)
        if scope_blockers:
            _cp()._print_preflight_failure(scope_blockers)
            return 1
    if current == "IMPLEMENTING" and target == "VERIFYING":
        if (code := _guard_implementing_to_verifying(harness_dir, task, profile)) is not None:
            return code
    if (
        code := _guard_state_transition_policy(
            harness_dir, task, current, target, profile, reason
        )
    ) is not None:
        return code
    if target not in _cp().state_machine.STATES or current not in _cp().state_machine.STATES:
        cp_print(
            f"unknown state (current={current!r}, target={target!r})", file=sys.stderr
        )
        return 2
    try:
        _cp().state_machine.require_legal(current, target)
    except _cp().state_machine.InvalidTransition as exc:
        cp_print(exc)
        return 1
    task["state"] = target
    if current == "IMPLEMENTING" and target == "SPECIFYING":
        _publish_realignment_transition(harness_dir, task, task_source)
    else:
        cp_save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
    _cp()._committed_print(f"OK: {current} -> {target}")
    return 0


@_publication_entry(committed_success=True)
def cmd_resume() -> int:
    """Recover BLOCKED task using highest-priority typed blocker only."""
    from harness.blockers import GateBlocker, select_recovery

    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    if task.get("state") != "BLOCKED":
        cp_print("resume requires state BLOCKED", file=sys.stderr)
        return 1
    try:
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
        records = task.get("gate", {}).get("blocked_by", [])
        blockers = [GateBlocker(**record) for record in records]
        target = select_recovery(blockers)
        if target is None:
            raise ValueError("no deterministic recovery route")
        _cp().state_machine.require_legal("BLOCKED", target)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    task["state"] = target
    cp_save_task(harness_dir, task, tolerate_post_commit_telemetry=True)
    _cp()._committed_print(f"OK: BLOCKED -> {target}")
    return 0


@_publication_entry
def cmd_check_admission() -> int:
    """Report independent IMPLEMENTING-entry defects without state mutation."""
    harness_dir = cp_harness_root()
    diagnostics: list[str] = []
    try:
        task = cp_load_task(harness_dir)
        _cp().quality_gate.validate_schema(
            task, "task.schema.json", harness_dir / "current-task.yaml"
        )
    except (_cp().HarnessStateError, OSError, yaml.YAMLError, _cp().quality_gate.InvalidHarnessState) as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    if (task.get("risk") or {}).get("profile") not in {"STANDARD", "STRICT"}:
        cp_print("ADMISSION_NOT_REQUIRED")
        return 0
    requirements = invariants = None
    for name, schema_name, key in (
        ("requirements.yaml", "requirement.schema.json", "requirements"),
        ("invariants.yaml", "invariant.schema.json", "invariants"),
    ):
        path = harness_dir / name
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            _cp().quality_gate.validate_schema(document, schema_name, path)
            if key == "requirements":
                requirements = document
            else:
                invariants = document
        except (OSError, yaml.YAMLError, _cp().quality_gate.InvalidHarnessState) as exc:
            diagnostics.append(f"TEST_PLAN_SCHEMA_INVALID: {name}: {exc}")
    if requirements is not None and invariants is not None:
        for issue in _cp().test_plan.validate_test_plan(requirements, invariants):
            subject = issue.requirement_id or issue.invariant_id or "TEST_PLAN"
            diagnostics.append(f"{subject}: {issue.code}")
    try:
        document = _cp().alignment.load_alignment(harness_dir)
        for issue in _cp()._alignment_completeness_issues(
            harness_dir, task, document, requirements or {"requirements": []},
        ):
            diagnostics.append(
                f"ALIGNMENT_INVALID: {issue.subject_id or 'ALIGNMENT'}: {issue.code}"
            )
        _cp().alignment.validate_freeze(document)
    except (_cp().alignment.AlignmentError, _cp().decision.DecisionError, OSError, yaml.YAMLError, ValueError) as exc:
        diagnostics.append(f"ALIGNMENT_INVALID: {exc}")
    try:
        for issue in _cp().plan_reconciliation.validate_plan_initialization(harness_dir, task):
            diagnostics.append(f"{issue.code}: {issue.message}")
    except _cp().plan_reconciliation.PlanArtifactError as exc:
        diagnostics.append(f"PLAN_INVALID: {exc}")
    if diagnostics:
        cp_print("ADMISSION_BLOCKED")
        for diagnostic in diagnostics:
            cp_print(f"  {diagnostic}")
        return 1
    cp_print("ADMISSION_READY")
    return 0


@_publication_entry
def cmd_check_minimal(source: Path) -> int:
    import yaml

    try:
        document = yaml.safe_load(source.read_text(encoding="utf-8"))
        task = cp_load_task(cp_harness_root())
        if not isinstance(document, dict):
            raise ValueError("decision file is not a mapping")
        if document.get("task") != task.get("task", {}).get("id"):
            raise ValueError("task mismatch")
        path = _cp().complexity.write_minimal_decision(cp_harness_root(), document)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID MINIMAL IMPLEMENTATION: {exc}", file=sys.stderr)
        return 2
    cp_print(f"minimal implementation evidence written: {path}")
    return 0
