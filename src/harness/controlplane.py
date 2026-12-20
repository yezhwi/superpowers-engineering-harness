"""Control-plane hub, Gate convergence authority, and domain command re-exports.

CLI parsing lives in :mod:`harness.cli` and :mod:`harness.cli_parser`; domain
command handlers live in :mod:`harness.commands` and are re-exported here so
external callers and ``monkeypatch.setattr(controlplane, ...)`` tests continue
to operate through one stable surface. ``_cmd_gate_convergence`` remains in this
module as the sole convergence authority.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from harness import (
    alignment,
    architecture_store,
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
from harness import impact as impact_domain
from harness.commands._common import (
    DEFAULT_HARNESS_DIR_NAME,
    HarnessStateError,
    cp_print,
)
from harness.commands._common import (
    EXPECTED_COMMAND_ERRORS as _EXPECTED_COMMAND_ERRORS,
)
from harness.commands._common import (
    committed_print as _committed_print,
)
from harness.commands._common import (
    post_commit_warning as _post_commit_warning,
)
from harness.commands._common import (
    print_next_step as _print_next_step,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)
from harness.commands._common import (
    silence_broken_pipe as _silence_broken_pipe,
)
from harness.commands._common import (
    task_identity_available as _task_identity_available,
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

if TYPE_CHECKING:
    from harness import benchmark
    from harness.preflight import PreflightRequest


def __getattr__(name: str):
    if name == "benchmark":
        from harness import benchmark

        return benchmark
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def cmd_evidence_plan(
    json_output: bool, *, preflight_request: PreflightRequest | None = None
) -> int:
    """Keep legacy hooks lazy so root and output failures stay in command scope."""
    from harness.commands import tasks_impact

    return tasks_impact.cmd_evidence_plan(
        json_output, preflight_request=preflight_request, harness_dir=harness_root, emit=cp_print
    )


def harness_root() -> Path:
    """Single control-plane seam for the active repository's .harness root."""
    return Path(DEFAULT_HARNESS_DIR_NAME)


def load_task(harness_dir: Path) -> dict:
    path = harness_dir / "current-task.yaml"
    if not path.exists():
        raise HarnessStateError(f"missing {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise HarnessStateError(f"{path} is not a mapping")
    return data


def save_task(
    harness_dir: Path, task: dict, *, tolerate_post_commit_telemetry: bool = False
) -> None:
    """Persist atomically: write temp file then rename."""
    from .telemetry_lock import telemetry_lock

    committed = False
    try:
        with telemetry_lock(harness_dir):
            path = harness_dir / "current-task.yaml"
            tmp = path.with_suffix(".yaml.tmp")
            tmp.write_text(
                yaml.safe_dump(task, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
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
        _post_commit_warning("TELEMETRY_UPDATE_FAILED: task committed")


def cmd_explain(code: str) -> int:
    """Render read-only remediation for one stable diagnostic code."""
    from .remediation import explain

    remediation = explain(code)
    if remediation is None:
        cp_print(f"UNKNOWN_REMEDIATION_CODE: {code}", file=sys.stderr)
        return 2
    cp_print(f"Code: {remediation.code}")
    cp_print(f"Why: {remediation.reason}")
    cp_print(remediation.next_step)
    return 0


def cmd_status(harness_dir: Path | None = None) -> int:
    target = harness_root() if harness_dir is None else harness_dir
    return harness_status.main(["--harness-dir", str(target)])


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

    path = (harness_root() / "impact.yaml")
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


@_publication_entry
def cmd_gate_preflight() -> int:
    """Run Gate assessment without changing task state."""
    from . import plan_reporting

    harness_dir = harness_root()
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
        yaml.safe_load((harness_dir / "gate.yaml").read_text(encoding="utf-8"))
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
        with publication_admission(harness_root()):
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
    harness_dir = harness_root()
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


# Re-export all domain command handlers and helpers from src/harness/commands/*
from harness.commands.alignment_contracts import (  # noqa: E402
    _alignment_completeness_issues,
    _alignment_next_action,
    _architecture_mode,
    _architecture_preflight_guidance,
    _decision_document,
    _print_alignment_blocked,
    _print_alignment_freeze_blocked,
    _print_authority_halt,
    _print_preflight_failure,
    _read_only_alignment_readiness,
    cmd_align,
    cmd_decision,
    cmd_interface,
)
from harness.commands.alignment_contracts import (  # noqa: E402
    architecture_freeze_facts as _architecture_freeze_facts,
)
from harness.commands.findings_contracts import (  # noqa: E402
    _FINDING_TRANSITIONS,
    _verify_record,
    cmd_finding_apply_proof,
    cmd_finding_list,
    cmd_finding_preview_proof,
    cmd_finding_refresh_proof,
    cmd_finding_resume_review,
    cmd_finding_show,
    cmd_finding_transition,
    cmd_invariant_verify,
    cmd_requirement_verify,
)
from harness.commands.lifecycle_transitions import (  # noqa: E402
    _record_contract_change,
    _specifying_contract_admission,
    cmd_check_admission,
    cmd_check_minimal,
    cmd_resume,
    cmd_transition,
)
from harness.commands.plan_architecture import (  # noqa: E402
    _render_plan_status,
    cmd_architecture,
    cmd_plan_mutation,
    cmd_plan_status,
    cmd_plan_surface_preview,
    cmd_plan_sync_fingerprint,
    cmd_plan_sync_markdown,
)
from harness.commands.reviews_evidence import (  # noqa: E402
    _agent_context_view,
    cmd_architecture_benchmark_compare,
    cmd_architecture_benchmark_corpus_validate,
    cmd_benchmark_alignment,
    cmd_benchmark_compare,
    cmd_benchmark_corpus_validate,
    cmd_benchmark_run,
    cmd_context,
    cmd_evidence,
    cmd_evidence_attach,
    cmd_review_complexity,
    cmd_review_diagnosability,
    cmd_review_interface,
    cmd_review_outcome,
    cmd_telemetry_report,
    cmd_telemetry_show,
)
from harness.commands.tasks_impact import (  # noqa: E402
    AUTHORIZATION_ACTIONS,
    _authorization_record,
    _classification_artifacts,
    _cmd_impact_regular,
    _cmd_task_classify_locked,
    _cmd_task_escalate_locked,
    _migrate_task_id_owned,
    _plan_reconciliation_config,
    _render_task_prune_result,
    authorization_granted,
    cmd_authorize,
    cmd_impact,
    cmd_impact_migrate_scope,
    cmd_impact_reconcile,
    cmd_retention_prune,
    cmd_task_classify,
    cmd_task_escalate,
    cmd_task_migrate_id,
    cmd_task_new,
    cmd_task_prune,
    cmd_task_recover,
    cmd_task_verify_existing,
    initialize_task_git,
    render_retention_prune_refusal,
    render_task_prune_refusal,
    task_git_head_or_error,
)

__all__ = [
    "AUTHORIZATION_ACTIONS", "DEFAULT_HARNESS_DIR_NAME", "EvidenceReferenceError",
    "HarnessStateError", "Path", "PublicationAdmissionError", "TemplateNotFoundError",
    "_EXPECTED_COMMAND_ERRORS", "_FINDING_TRANSITIONS", "_agent_context_view",
    "_alignment_completeness_issues", "_alignment_next_action",
    "_architecture_freeze_facts", "_architecture_mode",
    "_architecture_preflight_guidance", "_authorization_record",
    "_classification_artifacts", "_cmd_gate_convergence", "_cmd_impact_regular",
    "_cmd_task_classify_locked", "_cmd_task_escalate_locked", "_committed_print",
    "_decision_document", "_findings", "_impact", "_load_convergence_metadata",
    "_migrate_task_id_owned", "_plan_reconciliation_config", "_post_commit_warning",
    "_print_alignment_blocked", "_print_alignment_freeze_blocked",
    "_print_authority_halt", "_print_next_step", "_print_preflight_failure",
    "_publication_entry", "_read_only_alignment_readiness", "_record_contract_change",
    "_render_plan_status", "_render_task_prune_result", "_silence_broken_pipe",
    "_specifying_contract_admission", "_task_identity_available", "_verify_record",
    "alignment", "architecture_store", "authorization_granted", "benchmark",
    "blocker_module", "cmd_align", "cmd_architecture",
    "cmd_architecture_benchmark_compare", "cmd_architecture_benchmark_corpus_validate",
    "cmd_authorize", "cmd_benchmark_alignment", "cmd_benchmark_compare",
    "cmd_benchmark_corpus_validate", "cmd_benchmark_run", "cmd_check_admission",
    "cmd_check_minimal", "cmd_context", "cmd_converge", "cmd_decision", "cmd_evidence",
    "cmd_evidence_attach", "cmd_evidence_plan", "cmd_explain",
    "cmd_finding_apply_proof", "cmd_finding_list", "cmd_finding_preview_proof",
    "cmd_finding_refresh_proof", "cmd_finding_resume_review", "cmd_finding_show",
    "cmd_finding_transition", "cmd_gate", "cmd_gate_preflight", "cmd_impact",
    "cmd_impact_migrate_scope", "cmd_impact_reconcile", "cmd_interface",
    "cmd_invariant_verify", "cmd_plan_mutation", "cmd_plan_status",
    "cmd_plan_surface_preview", "cmd_plan_sync_fingerprint", "cmd_plan_sync_markdown",
    "cmd_requirement_verify", "cmd_resume", "cmd_retention_prune", "cmd_review_complexity",
    "cmd_review_diagnosability", "cmd_review_interface", "cmd_review_outcome",
    "cmd_status", "cmd_task_classify", "cmd_task_escalate", "cmd_task_migrate_id",
    "cmd_task_new", "cmd_task_prune", "cmd_task_recover", "cmd_task_verify_existing",
    "cmd_telemetry_report", "cmd_telemetry_show", "cmd_transition", "collect_evidence",
    "complexity", "current_boundary_refs", "decision", "diagnosability",
    "evidence_output_path", "evidence_path", "evidence_validator", "gate_pass",
    "harness_root", "harness_status", "impact_domain", "initialize_task_git",
    "interface_contract", "interface_review", "legacy_boundary_baseline", "load_task",
    "plan_reconciliation", "publication_admission", "publish_replacement",
    "quality_gate", "render_retention_prune_refusal", "render_task_prune_refusal", "replacement_workspace",
    "restore_architecture_mode", "review_outcome", "risk", "save_task", "source_access",
    "state_machine", "task_git_head_or_error", "telemetry", "templates_dir",
    "test_plan", "transaction", "trusted_architecture_mode", "typed_contracts",
    "workspace",
]
