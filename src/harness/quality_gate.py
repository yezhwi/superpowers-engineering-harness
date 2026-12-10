#!/usr/bin/env python3
"""quality_gate.py -- deterministic quality gate (Milestone 2 core).

Reads .harness/{current-task.yaml, requirements.yaml, invariants.yaml,
gate.yaml}, findings/*.yaml, evidence/*.json and git HEAD.
All checks are deterministic Python logic -- no LLM judgement.

Exit codes:
  0 = PASS
  1 = BLOCKED (blockers listed on stdout)
  2 = INVALID_HARNESS_STATE
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import ValidationError

from .blockers import RECOVERY_POLICY, GateBlocker, blocker_document
from .context.telemetry import instrument
from .evidence_validator import EvidenceValidationError, validate_evidence
from .execution_proof import TEST_TYPES, runs
from .existing_verification import (
    green_unit_test_evidence,
    has_existing_verification,
)
from .paths import EvidenceReferenceError, evidence_path, evidence_receipt_order
from .plan_reconciliation import (
    PlanArtifactError,
    PlanAssessment,
    assess_plan_reconciliation_documents,
    load_plan_artifacts,
)
from .risk_boundaries import (
    RiskBoundaryPolicyError,
    business_paths,
    load_boundaries,
    required_level,
)
from .state_machine import STATES
from .test_plan import validate_test_coverage, validate_test_plan
from .transaction_recovery import PublicationAdmissionError, publication_admission
from .workspace import (
    WorkspaceError,
    changed_paths_since,
    claimed_scope_sets,
    observability_inspected_paths,
    project_typed_scope,
    protected_user_changes_fingerprint,
    snapshot,
)
from .workspace import (
    git_head as workspace_head,
)

# Finding statuses that must block the gate. Terminal/healthy:
# VERIFIED, CLOSED, REJECTED. FIXED (test green, regression pending)
# still blocks - related regression evidence does not exist yet.
OPEN_FINDING_STATUSES = {
    "PROPOSED",
    "REPRODUCING",
    "CONFIRMED",
    "FIXING",
    "FIXED",
}


def _boundary_for_drift(subject_id: str | None) -> str:
    return subject_id or "alignment.yaml"


def _reproduced_alignment_finding(
    findings: list, task_id: str, code: str, boundary: str,
    expected_hash: str, actual_hash: str, direction: tuple[bool, bool] | None,
) -> str | None:
    """Attach an audit id only when this assessment reproduces that record."""
    for item in findings:
        if item.get("category") != "alignment" or item.get("task_id") != task_id:
            continue
        if item.get("status") not in OPEN_FINDING_STATUSES:
            continue
        if item.get("reason_code") != code or item.get("boundary_ref") != boundary:
            continue
        if item.get("expected_hash") != expected_hash or item.get("actual_hash") != actual_hash:
            continue
        if direction is not None and (
            item.get("expected_boundary_present"), item.get("actual_boundary_present")
        ) != direction:
            continue
        return item.get("id")
    return None


def _block_live_drift(
    findings: list, task_id: str, block, code: str, boundary: str,
    expected_hash: str, actual_hash: str,
    direction: tuple[bool, bool] | None = None,
) -> None:
    identity = {}
    # A seal-only mismatch has no hash evidence for matching the old event.
    finding_id = None if code == "CONTRACT_CHANGED" and expected_hash == actual_hash else (
        _reproduced_alignment_finding(
            findings, task_id, code, boundary, expected_hash, actual_hash, direction
        )
    )
    if finding_id:
        identity["finding_id"] = finding_id
    block(code, "implementation", f"{code}: sealed alignment drift", **identity)


class AlignmentRepairRequired(Exception):
    """Repairable alignment state. Exit 1, no Gate write and no halt."""


def _append_live_alignment_drift(harness_dir: Path, task: dict, findings: list, block) -> None:
    """Escalate only drift computed from this assessment."""
    from harness import alignment, source_access
    from harness.decision import DecisionError, load_decisions
    from harness.impact import ImpactContractError, current_boundary_refs

    path = harness_dir / "alignment.yaml"
    profile = (task.get("risk") or {}).get("profile")
    if not source_access.exists(path):
        if profile in {"STANDARD", "STRICT"}:
            raise InvalidHarnessState("ALIGNMENT_MISSING")
        return
    if profile == "FAST":
        try:
            draft = yaml.safe_load(source_access.read_text(path))
        except (OSError, yaml.YAMLError) as exc:
            raise InvalidHarnessState("ALIGNMENT_INVALID") from exc
        if (
            isinstance(draft, dict)
            and isinstance(draft.get("freeze"), dict)
            and draft["freeze"].get("frozen") is False
        ):
            return
    try:
        document = alignment.load_alignment(harness_dir)
    except alignment.AlignmentError as exc:
        raise InvalidHarnessState(f"ALIGNMENT_INVALID: {exc}") from exc
    freeze = document["freeze"]
    stored = freeze.get("contract_hash")
    if not (freeze.get("frozen") and freeze.get("frozen_at") and stored):
        if profile in {"STANDARD", "STRICT"}:
            raise AlignmentRepairRequired("ALIGNMENT_FREEZE_INVALID")
        return
    if stored != alignment.contract_hash(document):
        _block_live_drift(
            findings, task["task"]["id"], block, "CONTRACT_CHANGED", "alignment.yaml",
            stored, alignment.contract_hash(document),
        )
        return
    try:
        alignment.validate_freeze(document)
    except alignment.AlignmentError as exc:
        raise InvalidHarnessState(f"ALIGNMENT_FREEZE_INVALID: {exc}") from exc
    try:
        impact_document = {}
        impact_path = harness_dir / "impact.yaml"
        if source_access.exists(impact_path):
            try:
                loaded = yaml.safe_load(source_access.read_text(impact_path)) or {}
            except yaml.YAMLError as exc:
                raise InvalidHarnessState("IMPACT_CONTRACT_INVALID") from exc
            if not isinstance(loaded, dict):
                raise InvalidHarnessState("IMPACT_CONTRACT_INVALID")
            impact_document = loaded.get("impact") or {}
        try:
            decisions = load_decisions(harness_dir)
        except DecisionError as exc:
            raise InvalidHarnessState(f"DECISION_REFERENCE_INVALID: {exc}") from exc
        seal_path = harness_dir / "alignment-freeze.yaml"
        try:
            seal = (
                yaml.safe_load(source_access.read_text(seal_path))
                if source_access.is_file(seal_path)
                else None
            )
        except yaml.YAMLError as exc:
            raise InvalidHarnessState("ALIGNMENT_FREEZE_INVALID") from exc
        architecture_facts = (
            alignment.ArchitectureFreezeFacts(
                seal["architecture_mode"],
                seal["architecture_fingerprint"],
                tuple(seal["declared_modules"]),
            )
            if isinstance(seal, dict) and seal.get("version") in {2, 3}
            else alignment.ArchitectureFreezeFacts("off", None, ())
        )
        issues = alignment.sealed_freeze_drift(
            harness_dir,
            document,
            decisions=decisions,
            boundary_refs=current_boundary_refs(document, impact_document),
            bootstrap_legacy_off=False,
            architecture_facts=architecture_facts,
        )
    except alignment.AlignmentError as exc:
        raise InvalidHarnessState(f"ALIGNMENT_FREEZE_INVALID: {exc}") from exc
    except (ImpactContractError, AttributeError, TypeError) as exc:
        raise InvalidHarnessState(f"IMPACT_CONTRACT_INVALID: {exc}") from exc
    kinds = {"SCOPE_DRIFT_API": "interface", "SCOPE_DRIFT_PERMISSION": "permission", "SCOPE_DRIFT_PERSISTENCE": "persistence"}
    try:
        sealed_refs = (
            yaml.safe_load(source_access.read_text(harness_dir / "alignment-freeze.yaml"))["boundary_refs"]
            if any(issue.code in kinds for issue in issues) else {}
        )
        current_refs = current_boundary_refs(document, impact_document)
    except (OSError, yaml.YAMLError, KeyError, TypeError, ImpactContractError) as exc:
        raise InvalidHarnessState(f"ALIGNMENT_FREEZE_INVALID: {exc}") from exc
    for issue in issues:
        kind = kinds.get(issue.code)
        direction = (
            (issue.subject_id in sealed_refs[kind], issue.subject_id in current_refs[kind])
            if kind else None
        )
        _block_live_drift(
            findings, task["task"]["id"], block, issue.code,
            _boundary_for_drift(issue.subject_id),
            stored, alignment.contract_hash(document), direction,
        )


class InvalidHarnessState(Exception):
    pass


from importlib import resources

SCHEMAS_DIR = resources.files("harness").joinpath("schemas")


def gate_command_errors() -> tuple[type[BaseException], ...]:
    from harness.context.model import ContextBuildError

    return (InvalidHarnessState, ContextBuildError, PublicationAdmissionError)


def validate_schema(document: object, schema_name: str, source: Path) -> None:
    """Fail closed when any persisted harness document violates its schema."""
    from harness.context.model import ContextBuildError

    schema_path = SCHEMAS_DIR / schema_name
    try:
        from .schema_resources import validate_resource

        validate_resource(schema_name, document)
    except (OSError, json.JSONDecodeError, ContextBuildError) as exc:
        raise InvalidHarnessState(f"cannot load {schema_path}: {exc}") from exc
    except ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "$"
        raise InvalidHarnessState(
            f"{source} fails {schema_name} at {location}: {exc.message}"
        ) from exc


def _load_yaml(path: Path):
    from harness import source_access

    if not source_access.exists(path):
        raise InvalidHarnessState(f"missing {path}")
    try:
        data = yaml.safe_load(source_access.read_text(path))
    except yaml.YAMLError as exc:
        raise InvalidHarnessState(f"bad YAML in {path}: {exc}")
    if not isinstance(data, dict):
        raise InvalidHarnessState(f"{path} is not a mapping")
    return data


def git_head() -> str:
    try:
        return workspace_head()
    except WorkspaceError as exc:
        raise InvalidHarnessState(str(exc)) from exc


def load_evidence(evidence_dir: Path) -> list[dict]:
    """Return every evidence record; same-type records must not overwrite proof."""
    from harness import source_access

    evidence = []
    if not source_access.is_dir(evidence_dir):
        return evidence
    for path in source_access.members(evidence_dir, "*.json"):
        try:
            data = json.loads(source_access.read_text(path))
        except json.JSONDecodeError as exc:
            raise InvalidHarnessState(f"bad JSON in {path}: {exc}")
        validate_schema(data, "evidence.schema.json", path)
        evidence.append(data)
    return evidence


def finding_schema_name(finding: dict) -> str:
    """Return canonical schema for one persisted finding discriminator."""
    category = finding.get("category")
    if category == "diagnosability":
        return "diagnosability-finding.schema.json"
    if category == "complexity":
        return "complexity-finding.schema.json"
    if category == "interface":
        return "interface-finding.schema.json"
    if category == "adversarial":
        return "adversarial-finding.schema.json"
    if category == "alignment":
        return "alignment-finding.schema.json"
    if category is None:
        raise InvalidHarnessState("MIGRATION_REQUIRED")
    raise InvalidHarnessState("FINDING_SCHEMA_UNKNOWN")


def load_findings(findings_dir: Path) -> list:
    from harness import source_access

    findings = []
    if not source_access.is_dir(findings_dir):
        return findings
    for path in source_access.members(findings_dir, "*.yaml"):
        try:
            data = yaml.safe_load(source_access.read_text(path))
        except (OSError, yaml.YAMLError) as exc:
            raise InvalidHarnessState(f"bad YAML in {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise InvalidHarnessState(f"{path} is not a mapping")
        validate_schema(data, finding_schema_name(data), path)
        findings.append(data)
    return findings


def _validate_finding_proofs(harness_dir, findings, impact, head, current_workspace):
    """All profiles require the same lifecycle proof, including closed findings."""
    from harness import source_access

    def finding_proof(finding, ref, expected_success, label, test_id=None):
        try:
            record = json.loads(
                source_access.read_text(evidence_path(harness_dir, ref))
            )
            validate_evidence(
                record,
                current_head=head,
                current_workspace=current_workspace,
                expected_success=expected_success,
                require_current_workspace=expected_success,
                require_test_execution=True,
                finding_id=finding["id"] if test_id else None,
                test_id=test_id,
            )
        except (
            OSError,
            json.JSONDecodeError,
            EvidenceValidationError,
            EvidenceReferenceError,
        ) as exc:
            raise InvalidHarnessState(
                f"{finding['id']} {label} evidence invalid: {exc}"
            ) from exc

    for finding in findings:
        state = finding["status"]
        if "proof_maintenance" in finding and (
            finding.get("category") != "adversarial"
            or state not in {"VERIFIED", "CLOSED"}
        ):
            raise InvalidHarnessState(
                f"{finding['id']} proof_maintenance requires VERIFIED/CLOSED adversarial Finding"
            )
        if finding.get("category") == "alignment":
            continue  # Audit only: current alignment drift is assessed separately.
        if finding.get("category") == "diagnosability":
            if state in {"VERIFIED", "CLOSED"}:
                try:
                    record = json.loads(
                        source_access.read_text(
                            evidence_path(harness_dir, finding["evidence"])
                        )
                    )
                    from .diagnosability import validate_compliance_closure

                    validate_compliance_closure(
                        finding,
                        record,
                        current_head=head,
                        current_workspace=current_workspace,
                    )
                except (
                    OSError,
                    json.JSONDecodeError,
                    ValueError,
                    EvidenceReferenceError,
                ) as exc:
                    raise InvalidHarnessState(
                        f"{finding['id']} compliance evidence invalid: {exc}"
                    ) from exc
            continue
        if "proof_maintenance" in finding:
            if state not in {"VERIFIED", "CLOSED"}:
                raise InvalidHarnessState(
                    f"{finding['id']} maintenance proof invalid for status {state}"
                )
            try:
                from .proof_history import ProofHistoryError
                from .proof_maintenance import validate_terminal_proof

                validate_terminal_proof(
                    harness_dir,
                    finding,
                    impact,
                    current_head=head,
                    current_workspace=current_workspace,
                )
            except (
                OSError,
                json.JSONDecodeError,
                ProofHistoryError,
                EvidenceValidationError,
                EvidenceReferenceError,
            ) as exc:
                raise InvalidHarnessState(
                    f"{finding['id']} maintained proof invalid: {exc}"
                ) from exc
            continue
        if state in {"CONFIRMED", "FIXING", "FIXED", "VERIFIED", "CLOSED"}:
            finding_proof(
                finding,
                finding["regression_test"]["red_evidence"],
                False,
                "red",
                finding["regression_test"]["path"],
            )
        if state in {"FIXED", "VERIFIED", "CLOSED"}:
            finding_proof(
                finding,
                finding["regression_test"]["green_evidence"],
                True,
                "green",
                finding["regression_test"]["path"],
            )
        if state in {"VERIFIED", "CLOSED"}:
            try:
                from .finding_closure import (
                    closure_proof_kind,
                    validate_persisted_batch_closure,
                )
                if closure_proof_kind(finding) == 'batch':
                    validate_persisted_batch_closure(harness_dir, finding, impact,
                                                     current_head=head, current_workspace=current_workspace)
                else:
                    record = json.loads(
                        source_access.read_text(evidence_path(harness_dir, finding['evidence']))
                    )
                    from .evidence_validator import validate_finding_closure_evidence
                    validate_finding_closure_evidence(
                        finding, record, impact, current_head=head, current_workspace=current_workspace,
                    )
            except (
                OSError,
                json.JSONDecodeError,
                EvidenceValidationError,
                EvidenceReferenceError,
            ) as exc:
                raise InvalidHarnessState(
                    f"{finding['id']} related regression evidence invalid: {exc}"
                ) from exc


def _defect_finding_blockers(findings, gate_cfg) -> list[GateBlocker]:
    blockers = []

    def block(code, category, message, finding):
        blockers.append(
            GateBlocker(
                code,
                category,
                message,
                finding_id=finding["id"],
                recover_to=RECOVERY_POLICY.get(code),
            )
        )

    for severity in ("critical", "major"):
        allowed = int(gate_cfg.get("findings", {}).get(f"{severity}_allowed", 0))
        opened = [
            f
            for f in findings
            if f.get("status") in OPEN_FINDING_STATUSES
            and f.get("severity") == severity
            and f.get("category") != "alignment"
        ]
        for finding in opened[allowed:]:
            block(
                "FINDING_OPEN",
                "defect",
                f"{severity.title()} finding {finding['id']} is open",
                finding,
            )
    no_test = [
        f
        for f in findings
        if f.get("status") == "CONFIRMED"
        and f.get("category") not in {"diagnosability", "alignment"}
        and not (f.get("regression_test") or {}).get("path")
    ]
    for finding in no_test:
        block(
            "IMPLEMENTATION_INCOMPLETE",
            "implementation",
            f"Confirmed finding {finding['id']} has no regression test",
            finding,
        )
    return blockers


def fast_verification_policy(harness_dir: Path) -> dict[str, str]:
    try:
        policy = (
            _load_yaml(harness_dir / "gate.yaml")
            .get("gate", {})
            .get("fast", {})
            .get("verification")
        )
    except InvalidHarnessState:
        policy = None
    if policy is None:
        return {"build": "required"}
    if not isinstance(policy, dict) or any(
        value not in {"required", "optional"} for value in policy.values()
    ):
        raise InvalidHarnessState("FAST verification policy invalid")
    return policy


def run_fast_gate(
    task: dict,
    harness_dir: Path,
    head: str,
    current_workspace: str,
    working_paths: tuple[str, ...] | None = None,
) -> tuple[str, list[GateBlocker]]:
    """Run Q1 Light Gate without STANDARD/STRICT ceremony artifacts."""
    from harness import source_access

    risk = task.get("risk") or {}
    user_changes = risk.get("user_changes") or {}
    paths = tuple(user_changes.get("paths") or [])
    blockers: list[GateBlocker] = []

    def block(code: str, message: str) -> None:
        blockers.append(
            GateBlocker(
                code, "verification", message, recover_to=RECOVERY_POLICY.get(code)
            )
        )

    try:
        protected = protected_user_changes_fingerprint(user_changes)
    except WorkspaceError as exc:
        raise InvalidHarnessState(f"cannot verify user changes: {exc}") from exc
    if protected != user_changes.get("fingerprint"):
        block("FAST_USER_CHANGE_MODIFIED", "pre-existing user changes were modified")

    try:
        paths = business_paths(
            changed_paths_since(
                task["git"]["base_commit"], working_paths=working_paths
            )
        )
    except (KeyError, WorkspaceError) as exc:
        raise InvalidHarnessState(f"cannot revalidate FAST risk: {exc}") from exc
    if paths:
        try:
            level = required_level(
                paths, load_boundaries(harness_dir / "risk-boundaries.yaml")
            )
        except RiskBoundaryPolicyError:
            block(
                "RISK_REVALIDATION_POLICY_MISSING",
                "FAST business changes require risk-boundaries policy",
            )
        else:
            current_level = risk.get("level")
            if level and ("Q1", "Q2", "Q3").index(current_level) < (
                "Q1",
                "Q2",
                "Q3",
            ).index(level):
                block(
                    "RISK_ESCALATION_REQUIRED",
                    f"FAST changes require escalation to {level}",
                )

    for evidence_type, policy in fast_verification_policy(harness_dir).items():
        if policy != "required":
            continue
        stem = evidence_type.replace('_', '-')
        candidates = [
            path for path in source_access.members(harness_dir / "evidence", f"{stem}*.json")
            if re.fullmatch(rf"{re.escape(stem)}(?:-[0-9]+)?\.json", path.name)
        ]
        path = min(
            candidates,
            key=lambda candidate: (-evidence_receipt_order(candidate), candidate.name),
            default=harness_dir / "evidence" / f"{stem}.json",
        )
        try:
            record = json.loads(source_access.read_text(path))
            validate_evidence(
                record,
                current_head=head,
                current_workspace=current_workspace,
                expected_success=True,
                require_test_execution=evidence_type in TEST_TYPES,
            )
            if record.get("type") != evidence_type:
                raise EvidenceValidationError("EVIDENCE_TYPE_MISMATCH")
        except (OSError, json.JSONDecodeError, EvidenceValidationError) as exc:
            block(
                "FAST_REPOSITORY_VERIFICATION_MISSING",
                f"FAST {evidence_type.replace('_', '-')} evidence invalid: {exc}",
            )

    existing = has_existing_verification(task)
    phases = [("green", True, True)]
    if not existing:
        phases = [("red", False, False), *phases]
    red_failures: set[str] = set()
    for phase, expected_success, require_current in phases:
        if phase == "green" and existing:
            if (
                green_unit_test_evidence(
                    harness_dir, head=head, workspace_hash=current_workspace
                )
                is None
            ):
                block(
                    "FAST_REGRESSION_EVIDENCE_MISSING",
                    "FAST green regression evidence invalid",
                )
            continue
        stem = f"fast-{phase}-unit-test"
        candidates = list(source_access.members(harness_dir / 'evidence', f'{stem}*.json'))
        path = min(
            candidates,
            key=lambda candidate: (-evidence_receipt_order(candidate), candidate.name),
            default=harness_dir / "evidence" / f"{stem}.json",
        )
        try:
            record = json.loads(source_access.read_text(path))
            validate_evidence(
                record,
                current_head=head,
                current_workspace=current_workspace,
                expected_success=expected_success,
                require_current_workspace=require_current,
                require_test_execution=True,
            )
            if phase == "red":
                red_failures = {
                    node for run in runs(record) for node in run["assertion_failures"]
                }
            else:
                green_passed = {node for run in runs(record) for node in run["passed"]}
                if not red_failures <= green_passed:
                    raise EvidenceValidationError("REGRESSION_TEST_MISMATCH")
        except (OSError, json.JSONDecodeError, EvidenceValidationError) as exc:
            block(
                "FAST_REGRESSION_EVIDENCE_MISSING",
                f"FAST {phase} regression evidence invalid: {exc}",
            )
    findings = load_findings(harness_dir / "findings")
    impact_path = harness_dir / "impact.yaml"
    impact = _load_yaml(impact_path) if source_access.exists(impact_path) else {}
    _validate_finding_proofs(harness_dir, findings, impact, head, current_workspace)
    blockers.extend(_defect_finding_blockers(findings, {}))
    _append_fast_authority(task, harness_dir, blockers)
    return ("PASS" if not blockers else "BLOCKED"), blockers


def _append_fast_authority(task: dict, harness_dir: Path, blockers: list[GateBlocker]) -> None:
    """Q1 Gate sees the same current-assessment authority facts as the full Gate."""
    from harness.decision import DecisionError, load_decisions

    try:
        records = load_decisions(harness_dir)
    except DecisionError as exc:
        raise InvalidHarnessState(f"DECISION_REFERENCE_INVALID: {exc}") from exc
    task_id = (task.get("task") or {}).get("id")
    for record in records:
        if record.get("task_id") == task_id and record.get("status") == "PROPOSED":
            blockers.append(
                GateBlocker(
                    "DECISION_UNRESOLVED",
                    "harness",
                    f"{record['id']} is still PROPOSED",
                    recover_to=RECOVERY_POLICY.get("DECISION_UNRESOLVED"),
                )
            )

    def block(code: str, category: str, message: str, **identity) -> None:
        blockers.append(
            GateBlocker(
                code,
                category,
                message,
                recover_to=RECOVERY_POLICY.get(code),
                **identity,
            )
        )

    _append_live_alignment_drift(
        harness_dir, task, load_findings(harness_dir / "findings"), block
    )


def _evaluate_gate(
    harness_dir: Path,
    head: str | None = None,
    allow_converged: bool = False,
    allow_preflight: bool = False,
    architecture_assessment=None,
    workspace=None,
) -> tuple[str, list, PlanAssessment | None, object | None]:
    """Return status, blockers, optional Plan and Architecture assessments."""
    from harness import source_access

    task = _load_yaml(harness_dir / "current-task.yaml")
    validate_schema(task, "task.schema.json", harness_dir / "current-task.yaml")

    state = task.get("state")
    if state not in STATES:
        raise InvalidHarnessState(f"unknown task state {state!r}")

    # Single legal path: REVIEWING -> GATING -> quality gate.
    if (
        state != "GATING"
        and not (allow_converged and state == "CONVERGED")
        and not allow_preflight
    ):
        raise InvalidHarnessState(
            f"state {state} does not allow gate execution (must be GATING)"
        )

    risk = task.get("risk")
    if isinstance(risk, dict):
        expected_profile = {"Q1": "FAST", "Q2": "STANDARD", "Q3": "STRICT"}.get(
            risk.get("level")
        )
        if expected_profile is None or risk.get("profile") != expected_profile:
            raise InvalidHarnessState("RISK_PROFILE_INVALID")

    if workspace is None:
        head = head if head is not None else git_head()
        try:
            current_snapshot = snapshot()
        except WorkspaceError as exc:
            raise InvalidHarnessState(f"cannot fingerprint workspace: {exc}") from exc
        current_workspace = current_snapshot.fingerprint
        working_paths = getattr(current_snapshot, "changed_paths", None)
    else:
        head = workspace.head
        current_workspace = workspace.fingerprint
        working_paths = workspace.changed_paths
    gate_doc = _load_yaml(harness_dir / "gate.yaml")
    validate_schema(gate_doc, "gate.schema.json", harness_dir / "gate.yaml")
    if (task.get("risk") or {}).get("profile") == "FAST":
        status, blockers = run_fast_gate(
            task, harness_dir, head, current_workspace, working_paths=working_paths
        )
        return status, blockers, None, None

    gate_cfg = gate_doc["gate"]
    if architecture_assessment is None:
        from .architecture_gate import ArchitectureGateError, assess_architecture

        try:
            architecture_assessment = assess_architecture(
                harness_dir, task, gate_cfg, allow_preflight=allow_preflight
            )
        except ArchitectureGateError as exc:
            raise InvalidHarnessState(str(exc)) from exc

    requirements_doc = _load_yaml(harness_dir / "requirements.yaml")
    invariants_doc = _load_yaml(harness_dir / "invariants.yaml")
    validate_schema(
        requirements_doc, "requirement.schema.json", harness_dir / "requirements.yaml"
    )
    validate_schema(
        invariants_doc, "invariant.schema.json", harness_dir / "invariants.yaml"
    )
    evidence = load_evidence(harness_dir / "evidence")
    findings = load_findings(harness_dir / "findings")
    impact_path = harness_dir / "impact.yaml"
    impact = _load_yaml(impact_path) if source_access.exists(impact_path) else {}

    _validate_finding_proofs(harness_dir, findings, impact, head, current_workspace)

    blockers: list[GateBlocker] = list(architecture_assessment.blockers)

    def block(code: str, category: str, message: str, **identity) -> None:
        blockers.append(
            GateBlocker(
                code,
                category,
                message,
                recover_to=RECOVERY_POLICY.get(code),
                **identity,
            )
        )

    from .diagnosability import gate_blockers

    blockers.extend(
        gate_blockers(harness_dir, task, head=head, workspace=current_workspace)
    )

    # Persisted decision facts are task constraints, not advisory chat context.
    from .decision import DecisionError, load_decision, load_decisions

    try:
        decisions = load_decisions(harness_dir)
    except DecisionError:
        block("DECISION_REFERENCE_INVALID", "harness", "decision record is invalid")
        decisions = []
    decisions = [
        record for record in decisions if record["task_id"] == task["task"]["id"]
    ]
    by_id = {record["id"]: record for record in decisions}
    active_topics: set[str] = set()
    for decision in decisions:
        if decision["status"] == "PROPOSED":
            block(
                "DECISION_UNRESOLVED", "harness", f"{decision['id']} is still PROPOSED"
            )
        supersedes = decision["supersedes"]
        superseded_by = decision["superseded_by"]
        if (
            supersedes
            and by_id.get(supersedes, {}).get("superseded_by") != decision["id"]
        ):
            block(
                "DECISION_SUPERSEDE_INVALID",
                "harness",
                f"{decision['id']} has invalid supersedes link",
            )
        if (
            superseded_by
            and by_id.get(superseded_by, {}).get("supersedes") != decision["id"]
        ):
            block(
                "DECISION_SUPERSEDE_INVALID",
                "harness",
                f"{decision['id']} has invalid superseded_by link",
            )
        if decision["status"] == "ACCEPTED" and not superseded_by:
            if decision["topic"] in active_topics:
                block(
                    "DECISION_CONFLICT",
                    "harness",
                    f"multiple active decisions for {decision['topic']}",
                )
            active_topics.add(decision["topic"])

    # Declared external boundaries require a persisted contract and explicit release facts.
    from .interface_contract import InterfaceContractError, load_interface_contracts

    try:
        interface_contracts = {
            record["id"]: record for record in load_interface_contracts(harness_dir)
        }
    except InterfaceContractError:
        interface_contracts = {}
        block(
            "INTERFACE_CONTRACT_MISSING",
            "harness",
            "interface contract record is invalid",
        )
    external_interfaces = [
        item
        for item in impact.get("impact", {}).get("interfaces", [])
        if item.get("visibility") == "external"
    ]
    for declared in external_interfaces:
        if declared.get("visibility") != "external":
            continue
        contract = interface_contracts.get(declared.get("contract_id"))
        if contract is None:
            block(
                "INTERFACE_CONTRACT_MISSING",
                "harness",
                f"{declared.get('id')} has no interface contract",
            )
            continue
        if contract["task_id"] != task["task"]["id"]:
            reused_refs = declared.get("reused_contract_refs") or []
            if contract["id"] not in reused_refs:
                block(
                    "INTERFACE_CONTRACT_TASK_MISMATCH",
                    "harness",
                    f"{contract['id']} belongs to another task",
                )
                continue
        has_accepted_decision_ref = False
        for decision_ref in contract.get("decision_refs") or []:
            try:
                referenced_decision = load_decision(harness_dir, decision_ref)
            except DecisionError as exc:
                code = (
                    "DECISION_REFERENCE_NOT_FOUND"
                    if str(exc) == "DECISION_NOT_FOUND"
                    else "DECISION_REFERENCE_INVALID"
                )
                block(code, "harness", f"{contract['id']} decision reference invalid")
                continue
            if referenced_decision["status"] != "ACCEPTED" or referenced_decision.get(
                "superseded_by"
            ):
                block(
                    "DECISION_REFERENCE_STATUS_INVALID",
                    "harness",
                    f"{contract['id']} decision reference is not active",
                )
            else:
                has_accepted_decision_ref = True
        compatibility = contract.get("compatibility", {}).get("classification")
        if compatibility not in {"compatible", "breaking"}:
            block(
                "INTERFACE_COMPATIBILITY_UNDECLARED",
                "harness",
                f"{contract['id']} lacks compatibility classification",
            )
        elif compatibility == "breaking" and not has_accepted_decision_ref:
            block(
                "INTERFACE_BREAKING_CHANGE_UNAPPROVED",
                "harness",
                f"{contract['id']} is unapproved breaking change",
            )
        verification_refs = contract.get("verification") or []
        if not verification_refs:
            block(
                "INTERFACE_VERIFICATION_MISSING",
                "verification",
                f"{contract['id']} has no interface verification",
            )
            continue
        for reference in verification_refs:
            try:
                evidence_record = json.loads(
                    source_access.read_text(evidence_path(harness_dir, reference))
                )
                validate_evidence(
                    evidence_record,
                    current_head=head,
                    current_workspace=current_workspace,
                    expected_success=True,
                )
            except (
                OSError,
                json.JSONDecodeError,
                EvidenceReferenceError,
                EvidenceValidationError,
            ):
                block(
                    "INTERFACE_VERIFICATION_MISSING",
                    "verification",
                    f"{contract['id']} interface verification is missing or stale",
                )
                break

    if external_interfaces:
        review_path = harness_dir / "evidence" / "interface-review.json"
        try:
            review_record = json.loads(source_access.read_text(review_path))
            validate_evidence(
                review_record,
                current_head=head,
                current_workspace=current_workspace,
                expected_success=True,
            )
            if review_record.get("type") != "review" or any(
                value == "fail" for value in review_record.get("checks", {}).values()
            ):
                raise ValueError("invalid interface review")
            expected_files, expected_refs = project_typed_scope(
                task,
                impact.get("impact") or {},
                inspected_paths=observability_inspected_paths(harness_dir),
            )
            recorded_files, recorded_refs = claimed_scope_sets(
                review_record.get("review_scope") or {}
            )
            if set(recorded_files) != set(expected_files) or set(recorded_refs) != set(
                expected_refs
            ):
                raise ValueError("interface review scope is stale")
            expected_contracts = {
                item.get("contract_id") or item.get("id")
                for item in external_interfaces
            }
            if expected_contracts - set(review_record.get("contracts") or []):
                raise ValueError("interface review contracts are incomplete")
        except (OSError, json.JSONDecodeError, EvidenceValidationError, ValueError):
            block(
                "INTERFACE_VERIFICATION_MISSING",
                "verification",
                "missing or stale interface review",
            )

    # 1. Requirements: priority=must must be verified WITH fresh evidence.
    # A self-declared status=verified carries no weight on its own: each
    # verified must-requirement needs >=1 evidence ref resolving to an
    # evidence file that exists, ran successfully, and matches HEAD.
    req_cfg = gate_cfg.get("requirements", {})
    if req_cfg.get("must_verified", True):
        for req in requirements_doc.get("requirements", []):
            if req.get("priority") != "must":
                continue
            if req.get("status") != "verified":
                block(
                    "REQUIREMENT_UNVERIFIED",
                    "verification",
                    f"{req.get('id')} not verified",
                    requirement_id=req.get("id"),
                )
                continue
            refs = req.get("evidence") or []
            if not refs:
                block(
                    "EVIDENCE_MISSING",
                    "verification",
                    f"{req.get('id')} verified without evidence",
                    requirement_id=req.get("id"),
                )
                continue
            for ref in refs:
                name = ref if isinstance(ref, str) else (ref or {}).get("ref", "")
                if not name:
                    block(
                        "EVIDENCE_MISSING",
                        "verification",
                        f"{req.get('id')} has an empty evidence ref",
                        requirement_id=req.get("id"),
                    )
                    continue
                try:
                    path = evidence_path(harness_dir, name)
                except EvidenceReferenceError:
                    block(
                        "EVIDENCE_MISSING",
                        "verification",
                        f"{req.get('id')} evidence reference invalid",
                        requirement_id=req.get("id"),
                    )
                    continue
                if not source_access.is_file(path):
                    block(
                        "EVIDENCE_MISSING",
                        "verification",
                        f"{req.get('id')} evidence missing: {path.name}",
                        source=path.name,
                        requirement_id=req.get("id"),
                    )
                    continue
                try:
                    ev = json.loads(source_access.read_text(path))
                except json.JSONDecodeError as exc:
                    raise InvalidHarnessState(f"bad JSON in {path}: {exc}")
                try:
                    validate_evidence(
                        ev,
                        current_head=head,
                        current_workspace=current_workspace,
                        expected_success=True,
                    )
                except EvidenceValidationError as exc:
                    block(
                        str(exc).split(":", 1)[0],
                        "verification",
                        f"{req.get('id')} evidence {path.name} invalid: {exc}",
                        source=path.name,
                        requirement_id=req.get("id"),
                    )

    # 2. Invariants: violated blocks; unproven blocks for critical/major.
    # pending == not proven == BLOCKED. Only proven-safe (verified)
    # invariants may pass the gate. Minor invariants are configurable via
    # gate.invariants.minor_verified (default false).
    inv_cfg = gate_cfg.get("invariants", {})
    minor_verified = bool(inv_cfg.get("minor_verified", False))
    for inv in invariants_doc.get("invariants", []):
        status = inv.get("status")
        severity = inv.get("severity")
        iid = inv.get("id")
        if status == "violated":
            block(
                "INVARIANT_VIOLATED",
                "implementation",
                f"{iid} violated",
                invariant_id=iid,
            )
        elif status != "verified":
            if severity in ("critical", "major"):
                block(
                    "INVARIANT_UNVERIFIED",
                    "verification",
                    f"{iid} not verified (pending {severity} invariant is not proven)",
                    invariant_id=iid,
                )
            elif severity == "minor" and minor_verified:
                block(
                    "INVARIANT_UNVERIFIED",
                    "verification",
                    f"{iid} not verified",
                    invariant_id=iid,
                )
        elif severity in ("critical", "major") or minor_verified:
            refs = inv.get("verification") or []
            if not refs:
                block(
                    "EVIDENCE_MISSING",
                    "verification",
                    f"{iid} verified without verification evidence",
                    invariant_id=iid,
                )
            for ref in refs:
                name = ref if isinstance(ref, str) else (ref or {}).get("ref", "")
                try:
                    path = evidence_path(harness_dir, name)
                except EvidenceReferenceError:
                    block(
                        "EVIDENCE_MISSING",
                        "verification",
                        f"{iid} verification evidence reference invalid",
                        invariant_id=iid,
                    )
                    continue
                try:
                    ev = json.loads(source_access.read_text(path))
                except (OSError, json.JSONDecodeError):
                    block(
                        "EVIDENCE_MISSING",
                        "verification",
                        f"{iid} verification evidence missing: {name}",
                        source=name,
                        invariant_id=iid,
                    )
                    continue
                try:
                    validate_evidence(
                        ev,
                        current_head=head,
                        current_workspace=current_workspace,
                        expected_success=True,
                    )
                except EvidenceValidationError as exc:
                    block(
                        str(exc).split(":", 1)[0],
                        "verification",
                        f"{iid} verification evidence {name} invalid: {exc}",
                        source=name,
                        invariant_id=iid,
                    )

    # 3. Required verification evidence exists, exit_code==0, fresh HEAD.
    ver_cfg = gate_cfg.get("verification", {})
    for vtype, policy in ver_cfg.items():
        if policy != "required":
            continue
        matching = [record for record in evidence if record.get("type") == vtype]
        label = vtype.replace("_", "-")
        if not matching:
            block(
                "EVIDENCE_MISSING",
                "verification",
                f"missing {label} evidence",
                source=vtype,
            )
            continue
        for ev in matching:
            try:
                validate_evidence(
                    ev,
                    current_head=head,
                    current_workspace=current_workspace,
                    expected_success=True,
                )
                break
            except EvidenceValidationError as exc:
                last_error = exc
        else:
            block(
                str(last_error).split(":", 1)[0],
                "verification",
                f"{label} evidence invalid: {last_error}",
                source=vtype,
            )

    # 3b. Test Plan: all non-FAST tasks must remain complete at Final Gate.
    for issue in validate_test_plan(
        requirements_doc, invariants_doc, repo_root=harness_dir.parent
    ):
        block(
            "TEST_PLAN_INCOMPLETE",
            "implementation",
            issue.message,
            requirement_id=issue.requirement_id,
            invariant_id=issue.invariant_id,
        )

    # 3c. Test Plan: every automated binding needs fresh successful evidence.
    def evidence_is_fresh(record):
        try:
            validate_evidence(
                record,
                current_head=head,
                current_workspace=current_workspace,
                expected_success=True,
            )
            return True
        except EvidenceValidationError:
            return False

    for issue in validate_test_coverage(
        requirements_doc, invariants_doc, evidence, evidence_is_fresh
    ):
        if issue.code == "TEST_BINDING_MISSING":
            block(
                issue.code,
                "implementation",
                issue.message,
                requirement_id=issue.requirement_id,
                invariant_id=issue.invariant_id,
            )
        else:
            block(
                issue.code,
                "verification",
                issue.message,
                requirement_id=issue.requirement_id,
                invariant_id=issue.invariant_id,
            )

    # 4. Complexity: required review evidence and configured open severities.
    complexity_cfg = gate_cfg.get("complexity", {})
    if complexity_cfg.get("required", False):
        review_path = harness_dir / "evidence" / "complexity-review.json"
        try:
            review = json.loads(source_access.read_text(review_path))
            validate_schema(review, "evidence.schema.json", review_path)
        except (OSError, json.JSONDecodeError, InvalidHarnessState):
            block(
                "COMPLEXITY_REVIEW_MISSING",
                "verification",
                "missing complexity-review evidence",
                source="complexity-review",
            )
        else:
            try:
                validate_evidence(
                    review,
                    current_head=head,
                    current_workspace=current_workspace,
                    expected_success=True,
                )
            except EvidenceValidationError as exc:
                block(
                    str(exc).split(":", 1)[0],
                    "verification",
                    f"complexity-review evidence invalid: {exc}",
                    source="complexity-review",
                )
            else:
                try:
                    expected_files, expected_refs = project_typed_scope(
                        task,
                        impact.get("impact") or {},
                        inspected_paths=observability_inspected_paths(harness_dir),
                    )
                except WorkspaceError as exc:
                    raise InvalidHarnessState(f"IMPACT_CONTRACT_INVALID: {exc}") from exc
                recorded_files, recorded_refs = claimed_scope_sets(
                    review.get("review_scope") or {}
                )
                if set(recorded_files) != set(expected_files) or set(
                    recorded_refs
                ) != set(expected_refs):
                    block(
                        "COMPLEXITY_REVIEW_STALE",
                        "verification",
                        "complexity review scope is stale",
                        source="complexity-review",
                    )
                checks = review.get("checks") or {}
                if set(checks) != {
                    "delete",
                    "reuse",
                    "stdlib",
                    "native",
                    "yagni",
                    "shrink",
                }:
                    block(
                        "COMPLEXITY_REVIEW_STALE",
                        "verification",
                        "complexity review checks are missing",
                        source="complexity-review",
                    )
        blocking = set(complexity_cfg.get("blocking", ["high"]))
        for finding in findings:
            if (
                finding.get("id", "").startswith("CPLX-")
                and finding.get("status") == "open"
                and finding.get("severity") in blocking
            ):
                block(
                    "IMPLEMENTATION_INCOMPLETE",
                    "implementation",
                    f"{finding['severity'].title()} complexity finding {finding['id']} is open",
                    finding_id=finding["id"],
                )

    # 5. Findings and live alignment drift.
    _append_live_alignment_drift(harness_dir, task, findings, block)

    plan_assessment = None
    if (task.get("plan_reconciliation") or {}).get("enabled"):
        try:
            plan, execution = load_plan_artifacts(harness_dir, optional=True)
            plan_assessment = assess_plan_reconciliation_documents(
                harness_dir,
                task,
                plan,
                execution,
                head=head,
                workspace=current_workspace,
            )
        except DecisionError:
            if not any(
                blocker.code == "DECISION_REFERENCE_INVALID"
                for blocker in blockers
            ):
                block(
                    "DECISION_REFERENCE_INVALID",
                    "harness",
                    "decision record is invalid",
                )
            # Skip decision-dependent Plan proof so Gate can persist BLOCKED.
            plan_assessment = None
        except (PlanArtifactError, WorkspaceError) as exc:
            raise InvalidHarnessState(str(exc)) from exc
        if plan_assessment is not None:
            blockers.extend(plan_assessment.blockers)

    blockers.extend(_defect_finding_blockers(findings, gate_cfg))

    status = "PASS" if not blockers else "BLOCKED"
    return status, blockers, plan_assessment, architecture_assessment


@dataclass(frozen=True)
class GateAssessment:
    status: str
    blockers: tuple[GateBlocker, ...]
    quality: dict[str, str]
    release_readiness: dict[str, list[str] | str]
    plan_assessment: PlanAssessment | None = None
    architecture_assessment: object | None = None


@instrument('gate_assess', 'gate_assessments')
def assess_gate(
    harness_dir: Path,
    head: str | None = None,
    allow_converged: bool = False,
    allow_preflight: bool = False,
    architecture_assessment=None,
    workspace=None,
) -> GateAssessment:
    """Admit before first canonical fact; hold lock through pure assessment.

    ``workspace`` is one snapshot the caller just took. Gate then uses that
    head and fingerprint instead of walking the product tree again.
    """
    with publication_admission(harness_dir):
        return _assess_gate_locked(
            harness_dir, head=head, allow_converged=allow_converged,
            allow_preflight=allow_preflight, architecture_assessment=architecture_assessment,
            workspace=workspace,
        )


def _assess_gate_locked(
    harness_dir: Path,
    head: str | None = None,
    allow_converged: bool = False,
    allow_preflight: bool = False,
    architecture_assessment=None,
    workspace=None,
) -> GateAssessment:
    """Internal evaluation; public caller owns admission and continuous lock."""
    status, blockers, plan_assessment, architecture_assessment = _evaluate_gate(
        harness_dir,
        head=head,
        allow_converged=allow_converged,
        allow_preflight=allow_preflight,
        architecture_assessment=architecture_assessment,
        workspace=workspace,
    )
    from ._scope_replay import assess_test_scope_retirements

    scope_blockers = assess_test_scope_retirements(harness_dir)
    if scope_blockers:
        blockers = [*blockers, *scope_blockers]
        status = 'BLOCKED'
    readiness = (
        {"status": "NOT_READY", "reasons": ["quality_gate_blocked"]}
        if status != "PASS"
        else {"status": "READY", "reasons": []}
    )
    return GateAssessment(
        status=status,
        blockers=tuple(blockers),
        quality={"status": "PASS" if status == "PASS" else "BLOCKED"},
        release_readiness=readiness,
        plan_assessment=plan_assessment,
        architecture_assessment=architecture_assessment,
    )


def run_gate(
    harness_dir: Path,
    head: str | None = None,
    allow_converged: bool = False,
    allow_preflight: bool = False,
) -> tuple[str, list]:
    assessment = assess_gate(
        harness_dir,
        head=head,
        allow_converged=allow_converged,
        allow_preflight=allow_preflight,
    )
    return assessment.status, list(assessment.blockers)


def write_back(harness_dir: Path, assessment: GateAssessment):
    """Admit before persisting compatibility result; never evaluate twice."""
    with publication_admission(harness_dir):
        _write_back_locked(harness_dir, assessment)


def _write_back_locked(harness_dir: Path, assessment: GateAssessment):
    path = harness_dir / "current-task.yaml"
    from harness import source_access

    task = yaml.safe_load(source_access.read_text(path))
    task.setdefault("gate", {})
    task["gate"]["status"] = assessment.status
    task["gate"]["blocked_by"] = [
        blocker_document(blocker) for blocker in assessment.blockers
    ]
    task["gate"]["quality"] = assessment.quality
    task["gate"]["release_readiness"] = assessment.release_readiness
    task.setdefault("git", {})["head"] = git_head()
    from .transaction import atomic_write

    atomic_write(path, yaml.safe_dump(task, sort_keys=False).encode())


def main(argv=None):
    parser = argparse.ArgumentParser(description="Deterministic quality gate")
    parser.add_argument("--harness-dir", default=".harness")
    parser.parse_args(argv)

    print("DEPRECATED: use harness gate", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
