"""Native first-append v3 readers, exclusively on synthetic roots."""

import json
import subprocess
from copy import deepcopy

import pytest
import yaml
from jsonschema import Draft7Validator
from test_plan_surface_preview import harness as harness_fixture
from test_plan_surface_publication import apply, authorized, capture

from harness.plan_reconciliation import (
    PlanArtifactError,
    PlanMutationError,
    PlanMutationRequest,
    assess_plan_reconciliation_documents,
    assess_plan_verification_entry_documents,
    load_plan_artifacts,
    mutate_plan_execution,
    plan_context_summary,
    sync_plan_fingerprint,
)
from harness.schema_resources import read_schema

harness = harness_fixture


def publish(root):
    result, record = authorized(root)
    apply(root, result, record)
    return yaml.safe_load((root / "plan.yaml").read_bytes()), json.loads((root / "plan-execution.yaml").read_bytes())


def test_native_schema_accepts_reviewed_authorized_first_append(harness):
    _, execution = publish(harness)
    assert Draft7Validator(read_schema("plan-execution.schema.json")).is_valid(execution)


def test_native_loader_accepts_exact_pair_without_writes_or_lock(harness, monkeypatch):
    from harness import telemetry_lock
    expected = publish(harness)
    before = capture(harness)
    monkeypatch.setattr(telemetry_lock, "telemetry_lock", lambda *a: pytest.fail("reader acquired publication lock"))
    assert load_plan_artifacts(harness) == expected
    assert capture(harness) == before


def test_native_verification_entry_uses_v3_projection_without_false_readiness(harness):
    plan, execution = publish(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    blockers = assess_plan_verification_entry_documents(harness, task, plan, execution)
    assert [blocker.code for blocker in blockers] == ["PLAN_ITEM_UNRECONCILED"]


@pytest.mark.parametrize("configuration", [{"enabled": True, "mode": "final"}, {"enabled": False}])
@pytest.mark.parametrize("live", [False, True])
def test_v3_verification_entry_cannot_be_disabled_by_mode_drift(harness, configuration, live):
    from harness.plan_reconciliation import validate_plan_verification_entry

    plan, execution = publish(harness)
    path = harness / "current-task.yaml"
    task = yaml.safe_load(path.read_bytes())
    task["plan_reconciliation"] = configuration
    if live:
        path.write_text(yaml.safe_dump(task, sort_keys=False))
    before = capture(harness)
    if live:
        blockers = validate_plan_verification_entry(harness, task)
    else:
        blockers = assess_plan_verification_entry_documents(harness, task, plan, execution)
    assert [blocker.code for blocker in blockers] == ["PLAN_DISPOSITION_INVALID"]
    assessment = assess_plan_reconciliation_documents(harness, task, plan, execution, head="HEAD", workspace="sha256:" + "0" * 64)
    assert [blocker.code for blocker in assessment.blockers] == ["PLAN_DISPOSITION_INVALID"]
    assert assessment.projection is None
    assert capture(harness) == before


@pytest.mark.parametrize("configuration", [{"enabled": True, "mode": "final"}, {"enabled": False}])
def test_v2_non_task_level_verification_entry_keeps_legacy_behavior(harness, configuration):
    from harness.plan_reconciliation import validate_plan_verification_entry

    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    task["plan_reconciliation"] = configuration
    (harness / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
    plan, execution = load_plan_artifacts(harness)
    before = capture(harness)
    assert assess_plan_verification_entry_documents(harness, task, plan, execution) == []
    assert validate_plan_verification_entry(harness, task) == []
    assert capture(harness) == before


def test_direct_document_assessment_cannot_bypass_native_authority(harness):
    plan, execution = publish(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    forged = deepcopy(execution)
    forged["events"][0].pop("authorization")
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        assess_plan_verification_entry_documents(harness, task, plan, forged)
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        assess_plan_reconciliation_documents(harness, task, plan, forged, head="HEAD", workspace="sha256:" + "0" * 64)


@pytest.mark.parametrize("action", ["BEGIN", "BLOCK", "RESUME", "RECONCILE", "REFRESH_PROOF", "UPGRADE_EXECUTION"])
def test_native_v3_invalid_lifecycle_requests_and_upgrade_stay_refused(harness, action):
    publish(harness)
    before = capture(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    with pytest.raises(PlanMutationError):
        mutate_plan_execution(harness, task, PlanMutationRequest(action=action, item_id="P-001"))
    assert capture(harness) == before


def consumer_root(root):
    from harness import workspace
    from harness.init import init_harness
    from harness.test_scope import bind_scope_identity

    seed = yaml.safe_load((root / "current-task.yaml").read_bytes())
    seed_plan = (root / "plan.yaml").read_bytes()
    seed_execution = (root / "plan-execution.yaml").read_bytes()
    repo = root.parent / "consumer"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Synthetic", "-c", "user.email=test@example.com",
                    "commit", "--allow-empty", "-qm", "synthetic baseline"], check=True)
    init_harness(repo)
    root = repo / ".harness"
    bind_scope_identity(root, "TASK-042")
    task = yaml.safe_load((root / "current-task.yaml").read_bytes())
    for key in ("state", "risk", "plan_reconciliation"):
        task[key] = seed[key]
    task["git"]["base_commit"] = workspace.git_head(root.parent)
    task["risk"]["user_changes"]["fingerprint"] = workspace.protected_paths_fingerprint((), root.parent)
    (root / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
    (root / "requirements.yaml").write_text("requirements: []\n")
    (root / "invariants.yaml").write_text("invariants: []\n")
    (root / "plan.yaml").write_bytes(seed_plan)
    (root / "plan-execution.yaml").write_bytes(seed_execution)
    from test_context_builder import _frozen_alignment, _write_matching_seal

    alignment = _frozen_alignment("TASK-042")
    (root / "alignment.yaml").write_text(yaml.safe_dump(alignment, sort_keys=False))
    _write_matching_seal(root, alignment)
    return root, publish(root)


def test_context_loads_authenticated_v3_without_mistaking_active_for_ready(harness, monkeypatch):
    from harness.context.builder import build_control_core
    from harness.context.source import FileContextSource

    harness, expected = consumer_root(harness)
    monkeypatch.chdir(harness.parent)
    before = capture(harness)
    source = FileContextSource(harness).load()
    core = build_control_core(source)
    assert (source.plan, source.plan_execution) == expected
    assert source.references["plan-execution.yaml"]["sha256"].startswith("sha256:")
    assert core["plan_reconciliation"]["next_plan_item"] == "P-001"
    assert capture(harness) == before


def test_gate_assesses_native_v3_and_keeps_unreconciled_blocker(harness, monkeypatch):
    from harness.quality_gate import assess_gate

    harness, _ = consumer_root(harness)
    monkeypatch.chdir(harness.parent)
    before = capture(harness)
    assessment = assess_gate(harness, allow_preflight=True)
    assert assessment.status == "BLOCKED"
    assert assessment.plan_assessment is not None
    assert assessment.plan_assessment.replay.active_item == "P-001"
    assert "PLAN_ITEM_UNRECONCILED" in {blocker.code for blocker in assessment.plan_assessment.blockers}
    assert capture(harness) == before


@pytest.mark.parametrize("damage", ["missing-auth", "extra-event", "extra-root", "extra-base", "extra-auth",
                                 "extra-snapshot", "boolean-inode", "transition-wire"])
def test_native_schema_is_closed_and_does_not_admit_internal_only_models(harness, damage):
    _, execution = publish(harness)
    event = execution["events"][0]
    if damage == "missing-auth":
        event.pop("authorization")
    elif damage == "extra-event":
        execution["events"].append(deepcopy(event))
    elif damage == "extra-root":
        execution["unknown"] = True
    elif damage == "extra-base":
        execution["base"]["unknown"] = True
    elif damage == "extra-auth":
        event["authorization"]["unknown"] = True
    elif damage == "extra-snapshot":
        event["authorization"]["decision"]["unknown"] = True
    elif damage == "boolean-inode":
        event["authorization"]["task"]["inode"] = True
    else:
        execution["events"] = [{"action": "TRANSITION", "plan_fingerprint": execution["plan"]["fingerprint"],
                                "transition": {"action": "BLOCK", "item": "P-001", "reason": "not yet admitted"}}]
    # Multiple authorized rounds now have a native shape; duplicate sequence
    # and stale before-bindings remain semantic refusals, not Schema policy.
    assert Draft7Validator(read_schema("plan-execution.schema.json")).is_valid(execution) is (damage == "extra-event")
    (harness / "plan-execution.yaml").write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$") as caught:
        load_plan_artifacts(harness)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("damage", ["decision-bytes", "plan-bytes", "task-identity", "projection", "old-plan-bytes"])
def test_schema_valid_v3_still_requires_complete_historical_binding(harness, damage):
    import base64
    from hashlib import sha256

    _, execution = publish(harness)
    if damage == "decision-bytes":
        snapshot = execution["events"][0]["authorization"]["decision"]
        record = yaml.safe_load(base64.b64decode(snapshot["raw_base64"]))
        record["status"] = "PROPOSED"
        raw = yaml.safe_dump(record).encode()
        snapshot.update(raw_base64=base64.b64encode(raw).decode(), sha256="sha256:" + sha256(raw).hexdigest())
        execution["events"][0]["decision_receipt"]["sha256"] = snapshot["sha256"]
    elif damage == "old-plan-bytes":
        snapshot = execution["base"]["plan"]
        raw = base64.b64decode(snapshot["raw_base64"]) + b"\n"
        snapshot.update(raw_base64=base64.b64encode(raw).decode(), sha256="sha256:" + sha256(raw).hexdigest())
    elif damage == "plan-bytes":
        path = harness / "plan.yaml"
        path.write_bytes(path.read_bytes() + b"\n")
    elif damage == "task-identity":
        path = harness / "current-task.yaml"
        task = yaml.safe_load(path.read_bytes())
        task["task"]["id"] = "TASK-999"
        path.write_text(yaml.safe_dump(task, sort_keys=False))
    else:
        execution["items"]["P-001"]["status"] = "COMPLETE"
    assert Draft7Validator(read_schema("plan-execution.schema.json")).is_valid(execution)
    (harness / "plan-execution.yaml").write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        load_plan_artifacts(harness)


def test_direct_v3_assessment_rejects_other_task_and_other_pair(harness):
    plan, execution = publish(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    other = deepcopy(task)
    other["task"]["id"] = "TASK-999"
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        assess_plan_verification_entry_documents(harness, other, plan, execution)
    changed = deepcopy(plan)
    changed["items"][0]["intent"] = "not the captured plan"
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        assess_plan_verification_entry_documents(harness, task, changed, execution)


def test_summary_cannot_treat_bare_blocker_list_as_v3_authority(harness):
    from harness.plan_reconciliation import plan_status_report

    plan, execution = publish(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    summary = plan_context_summary(task, plan, execution, ())
    assert summary["final_status"] == "blocked"
    assert summary["next_plan_item"] is None
    assert plan_status_report(task, plan, execution, ())["progress"] is None


@pytest.mark.parametrize("consumer", ["context", "gate"])
def test_consumers_reject_invalid_v3_before_projecting_trust(harness, monkeypatch, consumer):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource
    from harness.quality_gate import InvalidHarnessState, assess_gate

    harness, _ = consumer_root(harness)
    monkeypatch.chdir(harness.parent)
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    execution["events"][0].pop("authorization")
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    before = capture(harness)
    if consumer == "context":
        with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID: PLAN_VERSIONED_INVALID"):
            FileContextSource(harness).load()
    else:
        with pytest.raises(InvalidHarnessState, match="^PLAN_VERSIONED_INVALID$"):
            assess_gate(harness, allow_preflight=True)
    assert capture(harness) == before


@pytest.mark.parametrize("configuration", [{"enabled": True, "mode": "final"}, {"enabled": False}])
def test_real_transition_keeps_mode_drifted_v3_implementing(harness, monkeypatch, capsys, configuration):
    from harness.controlplane import cmd_transition

    harness, _ = consumer_root(harness)
    monkeypatch.chdir(harness.parent)
    path = harness / "current-task.yaml"
    task = yaml.safe_load(path.read_bytes())
    task["plan_reconciliation"] = configuration
    path.write_text(yaml.safe_dump(task, sort_keys=False))
    before = capture(harness)
    assert cmd_transition("VERIFYING") == 1
    assert "PLAN_DISPOSITION_INVALID" in capsys.readouterr().err
    assert yaml.safe_load(path.read_bytes())["state"] == "IMPLEMENTING"
    assert capture(harness) == before


def test_native_v3_cannot_reset_fingerprint(harness):
    publish(harness)
    before = capture(harness)
    with pytest.raises(PlanMutationError, match="^PLAN_EXECUTION_NOT_EMPTY$"):
        sync_plan_fingerprint(harness)
    assert capture(harness) == before
