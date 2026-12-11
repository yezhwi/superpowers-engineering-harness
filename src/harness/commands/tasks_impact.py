"""Task creation/recovery/classification/pruning, authorization, and impact commands."""

from __future__ import annotations

import datetime
import json
import sys
from typing import TYPE_CHECKING

import yaml

from harness.commands._common import (
    _cp,
    cp_harness_root,
    cp_impact,
    cp_load_task,
    cp_print,
    cp_publication_admission,
    cp_replacement_workspace,
    cp_save_task,
    cp_templates_dir,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from harness import transaction
    from harness.preflight import PreflightRequest


def cmd_task_migrate_id(task_id: str) -> int:
    import re

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        cp_print("INVALID TASK ID: must match TASK-[0-9]+", file=sys.stderr)
        return 2
    harness_dir = cp_harness_root()
    from harness.transaction_recovery import publication_recovery

    entered = False
    result = None
    try:
        with publication_recovery(harness_dir):
            entered = True
            result = _cp()._migrate_task_id_owned(harness_dir, task_id)
        return result
    except OSError as exc:
        if not entered:
            cp_print(str(exc), file=sys.stderr)
            return 2
        if result is None:
            raise  # Preserve command-body failure over owner cleanup failure.
        if result == 0:
            cp_print(
                "PUBLICATION_LOCK_TEARDOWN_FAILED: command completed; inspect persisted state",
                file=sys.stderr,
            )
            return 2
        return result  # Preserve already-reported recovery/binding failure.


def _migrate_task_id_owned(harness_dir: Path, task_id: str) -> int:
    from harness._scope_replay import SCOPE_FILES, bind_scope_identity

    if any((harness_dir / name).exists() or (harness_dir / name).is_symlink() for name in SCOPE_FILES):
        try:
            bind_scope_identity(harness_dir, task_id)
        except (OSError, ValueError) as exc:
            cp_print(str(exc), file=sys.stderr)
            return 2
    else:
        # Legacy identity-only command does not create or trust scope origin.
        task = cp_load_task(harness_dir)
        if not _cp()._task_identity_available(harness_dir, task_id, task, migration=True, legacy_repair=True):
            return 2
        task.setdefault("task", {})["id"] = task_id
        cp_save_task(harness_dir, task)
    cp_print(f"OK: task id -> {task_id}")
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
    artifacts = [_cp().transaction.StagedArtifact(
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
        _cp().transaction.StagedArtifact("plan.yaml", yaml.safe_dump(plan, sort_keys=False).encode()),
        _cp().transaction.StagedArtifact(
            "plan-execution.yaml", yaml.safe_dump(execution, sort_keys=False).encode()
        ),
    ]


def cmd_task_classify(level: str, dimensions: dict[str, str]) -> int:
    """Keep classification failure policy outside actual owner teardown."""
    completed = False
    try:
        with cp_publication_admission(cp_harness_root()):
            result = _cp()._cmd_task_classify_locked(level, dimensions)
            completed = True
    except _cp().PublicationAdmissionError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        if not completed:
            raise  # Preserve body I/O semantics, not a teardown failure.
        cp_print("RISK_CLASSIFICATION_INVALID: publication lock teardown", file=sys.stderr)
        return 2
    if result == 0:
        cp_print(f"OK: classified {level}/{_cp().risk.PROFILES[level]}")
    return result


def _cmd_task_classify_locked(level: str, dimensions: dict[str, str]) -> int:
    """Internal classification; public entry owns admission and final output."""
    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    if task.get("state") != "CREATED":
        cp_print("task classify requires state CREATED", file=sys.stderr)
        return 1
    try:
        profile = _cp().risk.classify(level, dimensions)
        _cp().state_machine.require_legal("CREATED", "CLASSIFIED")
        user_changes = _cp().workspace.snapshot().changed_paths
        from harness.risk_boundaries import (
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
                cp_print(
                    "RISK_REVALIDATION_POLICY_MISSING: "
                    "business changes require risk-boundaries policy",
                    file=sys.stderr,
                )
                return 2
            if needed:
                flags = " ".join(
                    f"--{name} {value}" for name, value in dimensions.items()
                )
                cp_print(
                    f"RISK_ESCALATION_REQUIRED: current changes require {needed}",
                    file=sys.stderr,
                )
                cp_print(
                    f"use: harness task classify --level {needed} {flags}",
                    file=sys.stderr,
                )
                return 1
        task["scope"] = {"owned_paths": [], "protected_user_paths": list(user_changes)}
        head = _cp().workspace.git_head()
        task["git"] = _cp().workspace.git_baseline(head)
        task["plan_reconciliation"] = _cp()._plan_reconciliation_config(level)
        contributions = _cp().workspace.protected_path_fingerprints(user_changes)
        task["risk"] = {
            "level": level,
            "profile": profile,
            "dimensions": dimensions,
            "escalation_history": [],
            "user_changes": {
                "version": 2,
                "paths": list(user_changes),
                "path_fingerprints": contributions,
                "fingerprint": _cp().workspace.aggregate_protected_path_fingerprints(contributions),
            },
        }
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"RISK_CLASSIFICATION_INVALID: {exc}", file=sys.stderr)
        return 2
    task["state"] = "CLASSIFIED"
    try:
        from harness.telemetry_lock import telemetry_lock

        with telemetry_lock(harness_dir):
            staged = _cp().transaction.stage(
                harness_dir, _cp()._classification_artifacts(task, level)
            )
            _cp().transaction.publish(
                harness_dir,
                staged,
                replace_paths=frozenset({"current-task.yaml"}),
                after_publish=lambda: _cp().telemetry.update_telemetry(harness_dir, task),
            )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"RISK_CLASSIFICATION_INVALID: {exc}", file=sys.stderr)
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
    from harness.existing_verification import ExistingVerificationError, verify_existing

    harness_dir = cp_harness_root()
    try:
        task = cp_load_task(harness_dir)
        record = verify_existing(
            task,
            harness_dir,
            reference=reference,
            reason=reason,
            conclusion=conclusion,
            accept_diff=accept_diff,
            untraceable_reason=untraceable_reason,
        )
    except _cp().HarnessStateError as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    except ExistingVerificationError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 1
    task["verification_mode"] = "existing_implementation"
    task["existing_verification"] = record
    cp_save_task(harness_dir, task)
    cp_print(f"OK: existing_implementation {record['conclusion']}")
    return 0


def cmd_task_escalate(level: str, reason: str) -> int:
    """Keep escalation failure policy outside actual owner teardown."""
    completed = False
    try:
        with cp_publication_admission(cp_harness_root()):
            result = _cp()._cmd_task_escalate_locked(level, reason)
            completed = True
    except _cp().PublicationAdmissionError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        if not completed:
            raise  # Preserve body I/O semantics, not a teardown failure.
        cp_print("RISK_ESCALATION_INVALID: publication lock teardown", file=sys.stderr)
        return 2
    if result == 0:
        cp_print(f"OK: escalated to {level}/{_cp().risk.PROFILES[level]}")
    return result


def _cmd_task_escalate_locked(level: str, reason: str) -> int:
    """Internal escalation; public entry owns admission and final output."""
    import shutil

    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    risk_record = task.get("risk")
    if not isinstance(risk_record, dict) or not reason.strip():
        cp_print("RISK_ESCALATION_INVALID", file=sys.stderr)
        return 2
    try:
        _cp().risk.validate_escalation(risk_record["level"], level)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"RISK_ESCALATION_INVALID: {exc}", file=sys.stderr)
        return 2
    fast_task = risk_record.get("profile") == "FAST"
    if fast_task and task.get("state") not in {
        "CLASSIFIED",
        "IMPLEMENTING",
        "VERIFYING",
    }:
        cp_print("RISK_ESCALATION_REQUIRES_RESTART", file=sys.stderr)
        return 1
    try:
        staged = cp_replacement_workspace(harness_dir)
        staged_task = cp_load_task(staged)
        staged_risk = staged_task["risk"]
        restarting_contract = fast_task and staged_task["state"] in {
            "IMPLEMENTING",
            "VERIFYING",
        }
        if restarting_contract:
            _cp().state_machine.require_legal("IMPLEMENTING", "SPECIFYING")
            for name in ("requirements.yaml", "invariants.yaml", "observability.yaml"):
                shutil.copy2(cp_templates_dir() / name, staged / name)
            (staged / "evidence" / "minimal-implementation.yaml").unlink(
                missing_ok=True
            )
            staged_task["state"] = "SPECIFYING"
        staged_risk["escalation_history"].append(
            {"from": staged_risk["level"], "to": level, "reason": reason}
        )
        staged_risk["level"] = level
        staged_risk["profile"] = _cp().risk.PROFILES[level]
        staged_task["plan_reconciliation"] = _cp()._plan_reconciliation_config(level)
        cp_save_task(staged, staged_task)
        _cp().publish_replacement(harness_dir, staged)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        if "staged" in locals():
            shutil.rmtree(staged, ignore_errors=True)
        cp_print(f"RISK_ESCALATION_INVALID: {exc}", file=sys.stderr)
        return 2
    return 0


def initialize_task_git(task: dict, head: str) -> None:
    """Set replacement-task immutable baseline and current HEAD together."""
    task["git"] = _cp().workspace.git_baseline(head)


def task_git_head_or_error() -> str:
    """Resolve required task baseline before any replacement-task mutation."""
    return _cp().workspace.git_head()


@_publication_entry
def cmd_task_new(task_id: str, title: str = "") -> int:
    import re
    import shutil

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        cp_print("INVALID TASK ID", file=sys.stderr)
        return 2
    harness_dir = cp_harness_root()
    old = cp_load_task(harness_dir)
    if old.get("state") not in {"DONE", "ESCALATED"}:
        cp_print("task new requires DONE or ESCALATED task", file=sys.stderr)
        return 1
    if not _cp()._task_identity_available(harness_dir, task_id, old):
        return 2
    try:
        head = _cp().task_git_head_or_error()
    except _cp().workspace.WorkspaceError as exc:
        cp_print(f"TASK_GIT_BASELINE_REQUIRED: {exc}", file=sys.stderr)
        return 2
    try:
        architecture_mode = _cp().trusted_architecture_mode(harness_dir, old)
        from harness.task_replacement import publish_bound_replacement
        if publish_bound_replacement(harness_dir, old, task_id, title, 'NEW', head, architecture_mode):
            cp_print(f"OK: archived {old['task']['id']}, created {task_id}")
            return 0
        staged = cp_replacement_workspace(harness_dir, new_task=True)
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
            shutil.copy2(cp_templates_dir() / name, staged / name)
        (staged / "alignment.yaml").unlink(missing_ok=True)
        (staged / "alignment-freeze.yaml").unlink(missing_ok=True)
        (staged / "plan.yaml").unlink(missing_ok=True)
        (staged / "plan-execution.yaml").unlink(missing_ok=True)
        for name in ("findings", "evidence"):
            shutil.rmtree(staged / name, ignore_errors=True)
            (staged / name).mkdir()
        task = cp_load_task(staged)
        task["task"]["id"] = task_id
        task["task"]["title"] = title
        task["timestamps"]["created_at"] = datetime.datetime.now(
            datetime.UTC
        ).isoformat()
        _cp().initialize_task_git(task, head)
        _cp().restore_architecture_mode(staged, architecture_mode)
        cp_save_task(staged, task)
        from harness.task_replacement import install_replacement_scope

        install_replacement_scope(staged, archive)
        _cp().publish_replacement(harness_dir, staged)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"TASK_REPLACEMENT_FAILED: {exc}", file=sys.stderr)
        return 2
    cp_print(f"OK: archived task, created {task_id}")
    return 0


@_publication_entry
def cmd_task_recover(task_id: str, title: str, reason: str) -> int:
    """Atomically archive active task and publish replacement task."""
    import re
    import shutil

    import yaml

    if not re.fullmatch(r"TASK-[0-9]+", task_id):
        cp_print("INVALID TASK ID", file=sys.stderr)
        return 2
    if not reason.strip():
        cp_print("RECOVERY_REASON_REQUIRED", file=sys.stderr)
        return 2
    harness_dir = cp_harness_root()
    old = cp_load_task(harness_dir)
    if old.get("state") in {"DONE", "ESCALATED"}:
        cp_print("task recover requires active task", file=sys.stderr)
        return 1
    if not _cp()._task_identity_available(harness_dir, task_id, old):
        return 2
    old_id = old.get("task", {}).get("id") or "UNKNOWN"
    try:
        head = _cp().task_git_head_or_error()
    except _cp().workspace.WorkspaceError as exc:
        cp_print(f"TASK_GIT_BASELINE_REQUIRED: {exc}", file=sys.stderr)
        return 2
    try:
        architecture_mode = _cp().trusted_architecture_mode(harness_dir, old)
        from harness.task_replacement import publish_bound_replacement
        if publish_bound_replacement(harness_dir, old, task_id, title, 'RECOVER', head, architecture_mode, reason):
            cp_print(f"OK: recovered {old_id}, created {task_id}")
            return 0
        staged = cp_replacement_workspace(harness_dir)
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
            shutil.copy2(cp_templates_dir() / name, staged / name)
        (staged / "alignment.yaml").unlink(missing_ok=True)
        (staged / "alignment-freeze.yaml").unlink(missing_ok=True)
        (staged / "plan.yaml").unlink(missing_ok=True)
        (staged / "plan-execution.yaml").unlink(missing_ok=True)
        for name in ("findings", "evidence"):
            shutil.rmtree(staged / name, ignore_errors=True)
            (staged / name).mkdir()
        task = cp_load_task(staged)
        task["task"]["id"] = task_id
        task["task"]["title"] = title
        task["timestamps"]["created_at"] = datetime.datetime.now(
            datetime.UTC
        ).isoformat()
        _cp().initialize_task_git(task, head)
        _cp().restore_architecture_mode(staged, architecture_mode)
        cp_save_task(staged, task)
        from harness.task_replacement import install_replacement_scope

        install_replacement_scope(staged, archive)
        _cp().publish_replacement(harness_dir, staged)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"TASK_REPLACEMENT_FAILED: {exc}", file=sys.stderr)
        return 2
    cp_print(f"OK: recovered {old_id}, created {task_id}")
    return 0


def _render_task_prune_result(value: dict, error_code: str | None = None) -> int:
    """Emit one bounded prune result, including when an output stream fails."""
    import json
    import re

    from harness import task_prune
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"))
    try:
        cp_print(rendered)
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
            cp_print(
                json.dumps(emergency, sort_keys=True, separators=(",", ":")),
                file=sys.stderr,
            )
        except (OSError, UnicodeError):
            pass
        return 2
    if error_code is not None or value["reason"] not in {"READY", "NOOP", "APPLIED"}:
        try:
            cp_print(error_code or f"TASK_PRUNE_{value['reason']}", file=sys.stderr)
        except (OSError, UnicodeError):
            pass
        return 2
    return 0


def render_task_prune_refusal(reason: str) -> int:
    """Render a zero-count refusal before repository-bound prune work begins."""
    from harness import task_prune

    value = task_prune.result(
        "UNKNOWN", "", reason, task_prune.empty_counts(), "refused", False,
    )
    error_code = (
        "TASK_PRUNE_ARGUMENTS_INVALID"
        if reason == "INVALID_ARGUMENTS"
        else f"TASK_PRUNE_{reason}"
    )
    return _cp()._render_task_prune_result(value, error_code)


def cmd_task_prune(apply: bool = False, plan_id: str | None = None) -> int:
    """Render one bounded JSON result for manual task-history pruning."""
    from harness import task_prune

    try:
        value = (
            task_prune.apply(cp_harness_root(), plan_id or "")
            if apply
            else task_prune.preview(cp_harness_root())
        )
    except _cp().PublicationAdmissionError:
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
    return _cp()._render_task_prune_result(value)


def render_retention_prune_refusal(reason: str) -> int:
    """Render a zero-count refusal before repository-bound retention prune work begins."""
    from harness import retention_prune

    return retention_prune.render_refusal(reason, print_fn=cp_print)


def cmd_retention_prune(
    apply: bool = False,
    plan_id: str | None = None,
    keep: int = 3,
) -> int:
    """Render one bounded JSON result for manual `.publication-retained/` pruning."""
    from harness import retention_prune

    try:
        value = (
            retention_prune.apply(cp_harness_root(), plan_id or "", keep=keep)
            if apply
            else retention_prune.preview(cp_harness_root(), keep=keep)
        )
    except retention_prune.RetentionPruneError as exc:
        value = retention_prune.result(
            "", exc.code, retention_prune.empty_counts(), "refused", False, keep=keep
        )
    except (OSError, UnicodeError, ValueError, RecursionError):
        value = retention_prune.result(
            "", "PRUNE_INPUT_INVALID", retention_prune.empty_counts(), "refused", False, keep=keep
        )
    return retention_prune.render_result(value, print_fn=cp_print)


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
    if action not in _cp().AUTHORIZATION_ACTIONS:
        cp_print("AUTHORIZATION_ACTION_INVALID", file=sys.stderr)
        return 2
    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    records = task.setdefault("authorizations", {})
    for name in _cp().AUTHORIZATION_ACTIONS:
        records.setdefault(name, _cp()._authorization_record())
    records[action] = {
        "granted": granted,
        "granted_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "source": "user",
    }
    cp_save_task(harness_dir, task)
    return 0


def cmd_evidence_plan(json_output: bool, *, preflight_request: 'PreflightRequest | None' = None) -> int:
    if preflight_request is not None:
        from harness.preflight import run_preflight

        report = run_preflight(cp_harness_root(), preflight_request)
        cp_print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return report['exit_code']
    from harness.context.model import ContextBuildError
    from harness.evidence_plan import plan_evidence

    try:
        report = plan_evidence(cp_harness_root())
        rendered = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) if json_output else yaml.safe_dump(report, sort_keys=False, allow_unicode=True)
        cp_print(rendered)
    except ContextBuildError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, _cp().quality_gate.AlignmentRepairRequired):
        cp_print('INVALID_HARNESS_STATE: evidence plan sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact_reconcile(args) -> int:
    from harness._scope_replay import TestScopeError
    from harness.context.model import ContextBuildError
    from harness.test_scope import apply_reconciliation, plan_reconciliation

    try:
        path = _cp().Path(args.source_file).absolute()
        proposal = yaml.safe_load(_cp().source_access.read_regular_bytes_beneath(path, path.parent))
        operation = plan_reconciliation if args.dry_run else apply_reconciliation
        report = operation(cp_harness_root(), proposal)
        cp_print(yaml.safe_dump(report, sort_keys=False, allow_unicode=True))
    except (TestScopeError, ContextBuildError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, _cp().quality_gate.AlignmentRepairRequired):
        cp_print('INVALID_HARNESS_STATE: reconciliation sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact_migrate_scope(args) -> int:
    from harness._scope_replay import TestScopeError
    from harness.context.model import ContextBuildError
    from harness.test_scope import migrate_test_scope

    try:
        path = _cp().Path(args.source_file).absolute()
        proposal = yaml.safe_load(_cp().source_access.read_regular_bytes_beneath(path, path.parent))
        report = migrate_test_scope(cp_harness_root(), proposal)
        cp_print(yaml.safe_dump(report, sort_keys=False, allow_unicode=True))
    except (TestScopeError, ContextBuildError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, yaml.YAMLError, _cp().quality_gate.AlignmentRepairRequired):
        cp_print('INVALID_HARNESS_STATE: scope migration sources unavailable', file=sys.stderr)
        return 2
    return 0


def cmd_impact(action, value=None, reason=None, args=None):
    if action == 'reconcile':
        return _cp().cmd_impact_reconcile(args)
    if action == 'migrate-scope':
        return _cp().cmd_impact_migrate_scope(args)
    if action == 'add-test':
        from harness._scope_replay import add_required_test
        from harness.context.model import ContextBuildError

        try:
            add_required_test(cp_harness_root(), value)
        except (ValueError, OSError, ContextBuildError, _cp().quality_gate.AlignmentRepairRequired) as exc:
            cp_print(str(exc), file=sys.stderr)
            return 2
        return 0
    return _cp()._cmd_impact_regular(action, value, reason, args)


@_publication_entry
def _cmd_impact_regular(action, value=None, reason=None, args=None):
    import yaml

    try:
        path, document = cp_impact()
    except _cp().HarnessStateError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    impact = document["impact"]
    if action == "show":
        cp_print(yaml.safe_dump(document, sort_keys=False))
        return 0
    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    if "scope" not in task:
        task["scope"] = {
            "owned_paths": list(impact.get("changed", [])),
            "protected_user_paths": [],
        }
        cp_save_task(harness_dir, task)
    scope = task["scope"]
    if action == "scope":
        effective = _cp().workspace.project_task_scope(
            task,
            impact,
            inspected_paths=_cp().workspace.observability_inspected_paths(harness_dir),
        )
        cp_print(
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
                    and _cp().workspace.protected_user_changes_fingerprint(user_changes)
                    != user_changes.get("fingerprint")
                ):
                    cp_print("USER_CHANGE_BASELINE_STALE", file=sys.stderr)
                    return 1
                if "path_fingerprints" not in user_changes:
                    user_changes["version"] = 2
                    user_changes["path_fingerprints"] = _cp().workspace.protected_path_fingerprints(
                        tuple(paths)
                    )
                user_changes["paths"] = [path for path in paths if path != value]
                user_changes["path_fingerprints"].pop(value, None)
                user_changes["fingerprint"] = _cp().workspace.aggregate_protected_path_fingerprints(
                    user_changes["path_fingerprints"]
                )
            if value not in owned:
                owned.append(value)
            if value in protected:
                protected.remove(value)
        elif value in owned or value in {item["ref"] for item in _cp().typed_contracts(impact)}:
            cp_print("PROTECTED_PATH_OWNED", file=sys.stderr)
            return 1
        elif value not in protected:
            protected.append(value)
        cp_save_task(harness_dir, task)
        return 0
    if action == "add-interface":
        if (
            task.get("risk", {}).get("profile") == "FAST"
            and args.visibility == "external"
        ):
            cp_print("PUBLIC_INTERFACE_RISK_ESCALATION_REQUIRED", file=sys.stderr)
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
        _cp().transaction.atomic_write(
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
            if value not in {item["ref"] for item in _cp().typed_contracts(impact)}:
                impact[key].append({"ref": value, "kind": args.kind})
        elif value not in impact[key]:
            impact[key].append(value)
        if action == "add-change":
            if value not in scope["owned_paths"]:
                scope["owned_paths"].append(value)
            if value in scope["protected_user_paths"]:
                scope["protected_user_paths"].remove(value)
            cp_save_task(harness_dir, task)
    _cp().transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
    return 0
