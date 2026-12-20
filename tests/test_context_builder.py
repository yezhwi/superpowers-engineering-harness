"""Control Core projects recorded facts, never status fallbacks or summaries."""

import copy
import hashlib
import json
import random

import pytest
import yaml
from conftest import harness as harness
from test_decision import proposal
from test_interface_contract import contract

from harness import decision, interface_contract, quality_gate, workspace


def write_yaml(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True))


def set_profile(root, level):
    path = root / "current-task.yaml"
    task = yaml.safe_load(path.read_text())
    task["risk"]["level"] = level
    task["risk"]["profile"] = {"Q1": "FAST", "Q2": "STANDARD", "Q3": "STRICT"}[level]
    write_yaml(path, task)
    return task


def load_and_build(root):
    from harness.context.builder import build_control_core
    from harness.context.source import FileContextSource

    source = FileContextSource(root).load()
    return source, build_control_core(source)


def enable_required_architecture(harness, *, write_artifact=True):
    from harness.architecture import (
        architecture_fingerprint,
        load_architecture_document,
    )

    task = set_profile(harness, "Q2")
    task["scope"]["modules"] = ["app"]
    write_yaml(harness / "current-task.yaml", task)
    gate = yaml.safe_load((harness / "gate.yaml").read_text())
    gate["gate"]["architecture"] = {"mode": "required"}
    write_yaml(harness / "gate.yaml", gate)
    source = harness.parent / "src/app.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("VALUE = 1\n")
    architecture = {
        "version": 1,
        "modules": [{
            "id": "app",
            "name": "Application",
            "responsibility": "Run application behavior.",
            "depends_on": [],
            "evidence": [{"type": "source", "path": "src/app.py"}],
        }],
        "ownership": [{
            "id": "OWN-001",
            "pattern": "src/**",
            "kind": "production",
            "modules": ["app"],
        }],
    }
    model = load_architecture_document(architecture)
    if write_artifact:
        write_yaml(harness / "architecture.yaml", architecture)
    alignment = _frozen_alignment(task["task"]["id"])
    write_yaml(harness / "alignment.yaml", alignment)
    write_yaml(harness / "alignment-freeze.yaml", {
        "version": 2,
        "task_id": task["task"]["id"],
        "contract_hash": alignment["freeze"]["contract_hash"],
        "architecture_mode": "required",
        "architecture_fingerprint": architecture_fingerprint(model),
        "declared_modules": ["app"],
        "decision_selections": {},
        "boundary_refs": {"interface": [], "permission": [], "persistence": []},
        "frozen_at": "2026-09-30T00:00:00+00:00",
    })
    return architecture


def test_required_architecture_is_authoritative_and_shares_gate_assessment(harness):
    enable_required_architecture(harness)

    source, _ = load_and_build(harness)

    from harness.architecture import architecture_document

    assert source.architecture == architecture_document(
        source.architecture_assessment.model
    )
    assert source.architecture_assessment is source.gate.architecture_assessment
    assert source.architecture_assessment.model is not None
    assert source.references["architecture.yaml"]["ref"] == ".harness/architecture.yaml"


def test_required_missing_architecture_remains_none_with_shared_blocker(harness):
    enable_required_architecture(harness, write_artifact=False)

    source, _ = load_and_build(harness)

    assert source.architecture is None
    assert source.architecture_assessment is source.gate.architecture_assessment
    assert [blocker.code for blocker in source.architecture_assessment.blockers] == [
        "ARCHITECTURE_REQUIRED"
    ]
    assert source.references["architecture.yaml"] is None


def test_architecture_document_preserves_optional_ownership_semantics():
    from harness.architecture import (
        architecture_document,
        architecture_fingerprint,
        load_architecture_document,
    )

    source = {
        "version": 1,
        "modules": [{
            "id": "app", "name": "Application", "responsibility": "Run app.",
            "depends_on": [],
            "evidence": [{"type": "source", "path": "src/app.py"}],
        }],
        "ownership": [{
            "id": "OWN-001", "pattern": "src/**", "kind": "production",
            "modules": ["app"], "allow_empty": False,
            "empty_reason": "Explicit non-empty ownership.",
        }],
    }
    model = load_architecture_document(source)

    projected = architecture_document(model)

    assert projected["ownership"][0]["allow_empty"] is False
    assert projected["ownership"][0]["empty_reason"] == source["ownership"][0]["empty_reason"]
    assert architecture_fingerprint(load_architecture_document(projected)) == architecture_fingerprint(model)


def test_required_architecture_projects_exact_current_control_shape(harness):
    enable_required_architecture(harness)

    _, core = load_and_build(harness)

    assert core["architecture"] == {
        "status": "current",
        "fingerprint": core["architecture"]["fingerprint"],
        "declared_modules": ["app"],
        "relevant_modules": [{
            "id": "app",
            "name": "Application",
            "responsibility": "Run application behavior.",
            "depends_on": [],
        }],
    }
    assert set(core["architecture"]) == {
        "status", "fingerprint", "declared_modules", "relevant_modules"
    }
    assert "evidence" not in str(core["architecture"])
    assert "src/app.py" not in str(core["architecture"])


def test_required_missing_architecture_projects_fixed_missing_shape(harness):
    enable_required_architecture(harness, write_artifact=False)

    _, core = load_and_build(harness)

    assert core["architecture"] == {
        "status": "missing",
        "fingerprint": None,
        "declared_modules": [],
        "relevant_modules": [],
        "blockers": ["ARCHITECTURE_REQUIRED"],
    }


def test_off_architecture_omits_control_projection(harness):
    _, core = load_and_build(harness)

    assert "architecture" not in core


def test_architecture_summary_is_one_hop_cycle_safe_and_deduplicated():
    from harness.architecture import (
        architecture_context_summary,
        load_architecture_document,
    )
    from harness.architecture_gate import ArchitectureAssessment

    document = {
        "version": 1,
        "modules": [
            {"id": "a", "name": "A", "responsibility": "A.", "depends_on": ["b"], "evidence": [{"type": "source", "path": "a.py"}]},
            {"id": "b", "name": "B", "responsibility": "B.", "depends_on": ["a", "c"], "evidence": [{"type": "source", "path": "b.py"}]},
            {"id": "c", "name": "C", "responsibility": "C.", "depends_on": [], "evidence": [{"type": "source", "path": "c.py"}]},
            {"id": "unrelated", "name": "Unrelated", "responsibility": "Unrelated.", "depends_on": [], "evidence": [{"type": "source", "path": "u.py"}]},
        ],
        "ownership": [],
    }
    model = load_architecture_document(document)
    assessment = ArchitectureAssessment((), model, ("a",), ("a",), "sha256:" + "1" * 64)

    summary = architecture_context_summary(model, assessment)

    assert [module["id"] for module in summary["relevant_modules"]] == ["a", "b"]
    assert summary["relevant_modules"][1]["depends_on"] == ["a", "c"]


def test_architecture_summary_support_only_scope_is_empty_and_shared_dependency_is_deduplicated():
    from harness.architecture import (
        architecture_context_summary,
        load_architecture_document,
    )
    from harness.architecture_gate import ArchitectureAssessment

    model = load_architecture_document({
        "version": 1,
        "modules": [
            {"id": "a", "name": "A", "responsibility": "A.", "depends_on": ["shared"], "evidence": [{"type": "source", "path": "a.py"}]},
            {"id": "b", "name": "B", "responsibility": "B.", "depends_on": ["shared"], "evidence": [{"type": "source", "path": "b.py"}]},
            {"id": "shared", "name": "Shared", "responsibility": "Shared.", "depends_on": [], "evidence": [{"type": "source", "path": "shared.py"}]},
        ],
        "ownership": [{"id": "OWN-001", "pattern": "scripts/**", "kind": "support", "modules": []}],
    })
    empty = ArchitectureAssessment((), model, (), (), "sha256:" + "3" * 64)
    shared = ArchitectureAssessment((), model, ("b", "a"), (), "sha256:" + "3" * 64)

    assert architecture_context_summary(model, empty)["relevant_modules"] == []
    assert [
        module["id"]
        for module in architecture_context_summary(model, shared)["relevant_modules"]
    ] == ["a", "b", "shared"]


def test_architecture_model_rejects_self_dependency():
    from harness.architecture import ArchitectureError, load_architecture_document

    with pytest.raises(ArchitectureError, match="ARCHITECTURE_MODEL_INVALID"):
        load_architecture_document({
            "version": 1,
            "modules": [{
                "id": "self", "name": "Self", "responsibility": "Self.",
                "depends_on": ["self"],
                "evidence": [{"type": "source", "path": "self.py"}],
            }],
            "ownership": [],
        })


def test_architecture_summary_projects_legal_256_module_bound_without_truncation():
    from harness.architecture import (
        architecture_context_summary,
        load_architecture_document,
    )
    from harness.architecture_gate import ArchitectureAssessment

    modules = []
    for index in range(256):
        dependencies = (
            [f"m{child}" for child in range(64 + index * 3, min(67 + index * 3, 256))]
            if index < 64
            else []
        )
        modules.append({
            "id": f"m{index}", "name": f"M{index}", "responsibility": f"Module {index}.",
            "depends_on": dependencies,
            "evidence": [{"type": "source", "path": f"src/m{index}.py"}],
        })
    model = load_architecture_document({"version": 1, "modules": modules, "ownership": []})
    declared = tuple(f"m{index}" for index in range(64))
    assessment = ArchitectureAssessment((), model, declared, declared, "sha256:" + "2" * 64)

    summary = architecture_context_summary(model, assessment)

    assert len(summary["relevant_modules"]) == 256
    assert {module["id"] for module in summary["relevant_modules"]} == {f"m{i}" for i in range(256)}


def test_required_seal_drift_precedes_malformed_architecture(harness):
    enable_required_architecture(harness)
    seal_path = harness / "alignment-freeze.yaml"
    seal = yaml.safe_load(seal_path.read_text())
    seal["declared_modules"] = []
    write_yaml(seal_path, seal)
    (harness / "architecture.yaml").write_text("modules: [")

    source, context = load_and_build(harness)

    assert [blocker.code for blocker in source.architecture_assessment.blockers] == [
        "CONTRACT_CHANGED"
    ]
    assert source.architecture is None
    assert context["blockers"][0]["code"] == "CONTRACT_CHANGED"


def test_off_context_delegates_architecture_assessment_to_shared_gate(harness, monkeypatch):
    from harness import quality_gate

    task = set_profile(harness, "Q2")
    write_yaml(harness / "current-task.yaml", task)
    alignment_document = _frozen_alignment(task["task"]["id"])
    write_yaml(harness / "alignment.yaml", alignment_document)
    write_yaml(harness / "alignment-freeze.yaml", {
        "version": 2,
        "task_id": task["task"]["id"],
        "contract_hash": alignment_document["freeze"]["contract_hash"],
        "architecture_mode": "required",
        "architecture_fingerprint": "sha256:" + "0" * 64,
        "declared_modules": ["app"],
        "decision_selections": {},
        "boundary_refs": {"interface": [], "permission": [], "persistence": []},
        "frozen_at": "2026-09-30T00:00:00+00:00",
    })

    original = quality_gate.assess_gate
    delegated = []

    def shared_gate(*args, **kwargs):
        delegated.append(kwargs.get("architecture_assessment"))
        return original(*args, **kwargs)

    monkeypatch.setattr(quality_gate, "assess_gate", shared_gate)

    source, context = load_and_build(harness)

    assert delegated == [None]
    assert source.architecture is None
    assert source.architecture_assessment is source.gate.architecture_assessment
    assert any(blocker.code == "CONTRACT_CHANGED" for blocker in source.gate.blockers)
    assert "architecture" not in context


def test_required_malformed_architecture_is_context_schema_invalid(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    enable_required_architecture(harness)
    (harness / "architecture.yaml").write_text("modules: [")

    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        FileContextSource(harness).load()


def enable_plan_reconciliation(harness, *, level="Q2"):
    task = set_profile(harness, level)
    task["plan_reconciliation"] = {
        "enabled": True,
        "mode": "task_and_final" if level == "Q3" else "final",
    }
    write_yaml(harness / "current-task.yaml", task)
    alignment = _frozen_alignment(task["task"]["id"])
    write_yaml(harness / "alignment.yaml", alignment)
    _write_matching_seal(harness, alignment)
    return task


@pytest.mark.parametrize("execution_kind", ["legacy", "invalid_replay"])
def test_context_detects_v2_protected_drift_without_source_read(harness, execution_kind):
    from harness.plan_reconciliation import plan_fingerprint

    task = enable_plan_reconciliation(harness, level="Q3")
    name = "notes/user.md"
    path = harness.parent / name
    path.parent.mkdir()
    path.write_text("user baseline\n")
    contributions = workspace.protected_path_fingerprints((name,), harness.parent)
    task["risk"]["user_changes"] = {
        "version": 2, "paths": [name], "path_fingerprints": contributions,
        "fingerprint": workspace.aggregate_protected_path_fingerprints(contributions),
    }
    write_yaml(harness / "current-task.yaml", task)
    plan = {"version": 1, "items": [{"id": "P-001", "intent": "proof", "surfaces": [name]}]}
    execution = {
        "version": 1 if execution_kind == "legacy" else 2,
        "plan": {"path": ".harness/plan.yaml", "fingerprint": plan_fingerprint(plan)},
        "items": {"P-001": {"status": "COMPLETE", "surface_refs": [name]}},
    }
    if execution_kind == "invalid_replay":
        execution.update({"sequence": 0, "transitions": []})
    write_yaml(harness / "plan.yaml", plan)
    write_yaml(harness / "plan-execution.yaml", execution)
    path.write_text("modified without adoption\n")

    source, _ = load_and_build(harness)

    assert "PLAN_PROTECTED_PATHS_MODIFIED" in {
        blocker.code for blocker in source.plan_assessment.final_blockers
    }


def write_plan_artifacts(harness):
    from harness.plan_reconciliation import plan_fingerprint

    plan = {"version": 1, "items": [{"id": "P-1", "intent": "Implement summary"}]}
    execution = {
        "version": 1,
        "plan": {"path": ".harness/plan.yaml", "fingerprint": plan_fingerprint(plan)},
        "items": {"P-1": {"status": "PENDING"}},
    }
    write_yaml(harness / "plan.yaml", plan)
    write_yaml(harness / "plan-execution.yaml", execution)
    return plan, execution


def test_plan_reconciliation_sources_and_references_load_when_enabled(harness):
    enable_plan_reconciliation(harness)
    plan, execution = write_plan_artifacts(harness)

    source, _ = load_and_build(harness)

    assert source.plan == plan
    assert source.plan_execution == execution
    assert source.references["plan.yaml"]["ref"] == ".harness/plan.yaml"
    assert source.references["plan-execution.yaml"]["sha256"].startswith("sha256:")


@pytest.mark.parametrize("missing", ["both", "plan", "execution"])
def test_plan_reconciliation_missing_sources_remain_null(harness, missing):
    enable_plan_reconciliation(harness)
    if missing != "both":
        write_plan_artifacts(harness)
        if missing == "plan":
            (harness / "plan.yaml").unlink()
        else:
            (harness / "plan-execution.yaml").unlink()

    source, _ = load_and_build(harness)

    assert source.plan is None if missing in {"both", "plan"} else source.plan is not None
    assert source.plan_execution is None if missing in {"both", "execution"} else source.plan_execution is not None
    assert source.references["plan.yaml"] is None if missing in {"both", "plan"} else source.references["plan.yaml"]
    assert source.references["plan-execution.yaml"] is None if missing in {"both", "execution"} else source.references["plan-execution.yaml"]


def test_plan_reconciliation_malformed_present_source_fails_closed(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    enable_plan_reconciliation(harness)
    (harness / "plan.yaml").write_text("items: [")

    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        FileContextSource(harness).load()


def test_fast_ad_hoc_plan_reconciliation_ignores_malformed_sources(harness):
    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    task["plan_reconciliation"] = {"enabled": True, "mode": "final"}
    write_yaml(harness / "current-task.yaml", task)
    (harness / "plan.yaml").write_text("items: [")
    (harness / "plan-execution.yaml").write_text("items: [")

    source, core = load_and_build(harness)

    assert source.plan is None
    assert source.plan_execution is None
    assert "plan.yaml" not in source.references
    assert core["plan_reconciliation"] == {"enabled": False}


def test_context_uses_independent_plan_assessment_without_journal_projection(harness):
    import json

    from harness.plan_reconciliation import plan_fingerprint

    enable_plan_reconciliation(harness, level="Q3")
    plan = {"version": 1, "items": []}
    execution = {
        "version": 1,
        "plan": {
            "path": ".harness/plan.yaml",
            "fingerprint": plan_fingerprint(plan),
        },
        "items": {},
    }
    write_yaml(harness / "plan.yaml", plan)
    write_yaml(harness / "plan-execution.yaml", execution)

    source, core = load_and_build(harness)
    encoded = json.dumps(core)

    assert [blocker.code for blocker in source.plan_assessment.blockers] == [
        "PLAN_TASK_LEVEL_REQUIRED"
    ]
    assert core["plan_reconciliation"] == {
        "enabled": True,
        "mode": "task_and_final",
        "next_plan_item": None,
        "final_status": "pass",
    }
    for secret in ("transitions", "sequence", "proof_receipt", "decision_receipt"):
        assert secret not in encoded


def test_context_hides_next_item_for_replay_invalid_v2(harness):
    from harness.plan_reconciliation import plan_fingerprint

    enable_plan_reconciliation(harness, level="Q3")
    plan = {"version": 1, "items": [{"id": "P-001", "intent": "work"}]}
    execution = {
        "version": 2,
        "plan": {
            "path": ".harness/plan.yaml",
            "fingerprint": plan_fingerprint(plan),
        },
        "sequence": 1,
        "transitions": [],
        "items": {},
    }
    write_yaml(harness / "plan.yaml", plan)
    write_yaml(harness / "plan-execution.yaml", execution)

    source, core = load_and_build(harness)

    assert [blocker.code for blocker in source.plan_assessment.blockers] == [
        "PLAN_SEQUENCE_INVALID"
    ]
    assert core["plan_reconciliation"]["next_plan_item"] is None


def _frozen_alignment(task_id="TASK-028"):
    from test_alignment import complete_alignment

    from harness.alignment import contract_hash

    document = complete_alignment()
    document["task_id"] = task_id
    document["decision_ids"] = []
    document["freeze"] = {
        "frozen": True,
        "frozen_at": "2026-09-18T00:00:00+00:00",
        "contract_hash": None,
    }
    document["freeze"]["contract_hash"] = contract_hash(document)
    return document


def write_maintained_finding_context(harness):
    """Complete the STANDARD Context inputs for the TASK-050 cross-HEAD fixture."""
    write_yaml(harness / "gate.yaml", {"gate": {
        "architecture": {"mode": "off"},
        "requirements": {"must_verified": True, "uncovered_allowed": 0},
        "invariants": {"minor_verified": False},
        "verification": {"build": "required", "unit_test": "required", "integration_test": "optional"},
        "findings": {"critical_allowed": 0, "major_allowed": 0},
        "regression": {"confirmed_finding_without_test": 0},
        "convergence": {"max_iterations": 5},
    }})
    write_yaml(harness / "requirements.yaml", {"requirements": []})
    write_yaml(harness / "invariants.yaml", {"invariants": []})
    alignment = _frozen_alignment("TASK-050")
    write_yaml(harness / "alignment.yaml", alignment)
    write_yaml(harness / "alignment-freeze.yaml", {
        "version": 2,
        "task_id": alignment["task_id"],
        "contract_hash": alignment["freeze"]["contract_hash"],
        "architecture_mode": "off",
        "architecture_fingerprint": None,
        "declared_modules": [],
        "decision_selections": {},
        "boundary_refs": {"interface": [], "permission": [], "persistence": []},
        "frozen_at": "2026-11-02T00:00:00+00:00",
    })


def _write_matching_seal(harness, document):
    from harness.alignment import ArchitectureFreezeFacts, validate_sealed_freeze

    validate_sealed_freeze(
        harness,
        document,
        decisions=[],
        boundary_refs={"interface": [], "permission": [], "persistence": []},
        bootstrap_legacy_off=True,
        architecture_facts=ArchitectureFreezeFacts("off", None, ()),
    )


def test_opt_in_alignment_summary_is_reference_only(harness):
    from harness.context.integrity import _omitted

    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    task["alignment"] = {"required": True}
    write_yaml(harness / "current-task.yaml", task)
    document = _frozen_alignment()
    write_yaml(harness / "alignment.yaml", document)
    _write_matching_seal(harness, document)

    source, core = load_and_build(harness)

    assert core["alignment"]["frozen"] is True
    assert core["alignment"]["contract_hash"] == document["freeze"]["contract_hash"]
    assert core["alignment"]["ref"] == ".harness/alignment.yaml"
    assert core["alignment"]["seal"]["ref"] == ".harness/alignment-freeze.yaml"
    assert "acceptance_criteria" not in core["alignment"]
    assert any(
        row["id"] == "alignment.yaml" and row["reason"] == "body_not_inlined"
        for row in _omitted(source)
    )


def test_existing_alignment_is_loaded_without_manual_task_flag(harness):
    document = _frozen_alignment()
    write_yaml(harness / "alignment.yaml", document)
    _write_matching_seal(harness, document)

    _, core = load_and_build(harness)

    assert core["alignment"]["ref"] == ".harness/alignment.yaml"
    assert core["alignment"]["seal"]["sha256"].startswith("sha256:")


def test_context_rejects_stored_hash_without_a_seal(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    document = _frozen_alignment()
    document["freeze"]["contract_hash"] = "sha256:" + "0" * 64
    write_yaml(harness / "alignment.yaml", document)

    with pytest.raises(ContextBuildError, match="alignment sealed mismatch: CONTRACT_CHANGED"):
        FileContextSource(harness).load()


def test_context_rejects_frozen_alignment_when_seal_is_missing(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    write_yaml(harness / "alignment.yaml", _frozen_alignment())

    with pytest.raises(ContextBuildError, match="alignment sealed mismatch: CONTRACT_CHANGED"):
        FileContextSource(harness).load()


def test_context_rejects_alignment_sealed_hash_mismatch(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    document = _frozen_alignment()
    write_yaml(harness / "alignment.yaml", document)
    write_yaml(harness / "alignment-freeze.yaml", {
        "version": 1, "task_id": "TASK-028", "contract_hash": "sha256:" + "1" * 64,
        "decision_selections": {}, "boundary_refs": {"interface": [], "permission": [], "persistence": []}, "frozen_at": "2026-09-18T00:00:00+00:00",
    })

    with pytest.raises(ContextBuildError, match="alignment sealed mismatch: CONTRACT_CHANGED"):
        FileContextSource(harness).load()


def test_qualified_decision_contract_ref_resolves_to_decision_id(harness):
    from test_decision import proposal

    record = decision.propose(harness, proposal())
    decision.accept(harness, record["id"], "redis", "accepted_recommendation")
    impact = yaml.safe_load((harness / "impact.yaml").read_text())
    impact["impact"]["contracts"] = [f"{record['id']}:orders"]
    write_yaml(harness / "impact.yaml", impact)

    source, _ = load_and_build(harness)

    assert record["id"] in {item["id"] for item in source.decisions}


def test_cross_task_sealed_decision_does_not_false_contract_change(harness):
    from test_decision import proposal

    from harness.alignment import (
        ArchitectureFreezeFacts,
        contract_hash,
        validate_sealed_freeze,
    )
    from harness.decision import reindex

    record = decision.propose(harness, proposal())
    decision.accept(harness, record["id"], "redis", "accepted_recommendation")
    body = yaml.safe_load((harness / "decisions" / f"{record['id']}.yaml").read_text())
    body["task_id"] = "TASK-999"
    write_yaml(harness / "decisions" / f"{record['id']}.yaml", body)
    reindex(harness)
    document = _frozen_alignment()
    document["decision_ids"] = [record["id"]]
    document["freeze"]["contract_hash"] = contract_hash(document)
    write_yaml(harness / "alignment.yaml", document)
    validate_sealed_freeze(
        harness,
        document,
        decisions=decision.load_decisions(harness),
        boundary_refs={"interface": [], "permission": [], "persistence": []},
        bootstrap_legacy_off=True,
        architecture_facts=ArchitectureFreezeFacts("off", None, ()),
    )

    from harness.context.integrity import build_context

    source, core = load_and_build(harness)
    built = build_context(harness)

    assert core["alignment"]["frozen"] is True
    assert built["control"]["alignment"]["frozen"] is True
    assert record["id"] in {item["id"] for item in source.decisions}
    assert record["id"] not in {item["id"] for item in core["decisions"]}


def test_opt_in_missing_alignment_fails_closed(harness):
    from harness.context.model import ContextBuildError
    from harness.context.source import FileContextSource

    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    task["alignment"] = {"required": True}
    write_yaml(harness / "current-task.yaml", task)

    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        FileContextSource(harness).load()


def test_core_keeps_must_statement_invariant_scope_and_authorizations(harness):
    must = {
        "id": "REQ-001",
        "statement": "必须保留：跨模块权限不可绕过。",
        "priority": "must",
        "status": "pending",
    }
    should = {
        "id": "REQ-002",
        "statement": "Optional UI",
        "priority": "should",
        "status": "pending",
    }
    invariant = {
        "id": "INV-001",
        "statement": "Other module must remain idempotent",
        "category": "idempotency",
        "severity": "minor",
        "status": "violated",
    }
    write_yaml(harness / "requirements.yaml", {"requirements": [should, must]})
    write_yaml(harness / "invariants.yaml", {"invariants": [invariant]})
    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    source, core = load_and_build(harness)
    assert core["requirements"] == [must]
    assert core["invariants"] == [invariant]
    assert source.requirements == [should, must]  # working candidates not discarded
    assert core["task"] == {
        "id": "TASK-028",
        "state": "CLASSIFIED",
        "risk": task["risk"],
    }
    assert core["scope"] == task["scope"]
    assert core["authorizations"] == task["authorizations"]
    assert core["constraints"] == task["risk"]["dimensions"]


def test_core_includes_complete_accepted_decisions_and_open_findings(harness):
    from evidence_factory import synthetic_execution, write_evidence

    accepted = decision.propose(harness, proposal())
    accepted = decision.accept(
        harness, accepted["id"], "redis", "accepted_recommendation"
    )
    decision.propose(harness, proposal(topic="deferred"))
    records = []
    for i, status in enumerate(
        ("PROPOSED", "REPRODUCING", "CONFIRMED", "FIXING", "FIXED"), 1
    ):
        record = {
            "id": f"FND-{i:03}",
            "category": "adversarial",
            "kind": "invariant_violation",
            "target": "INV-001",
            "scenario": "Hidden dependency outside local scope",
            "severity": "minor",
            "status": status,
            "regression_test": {
                "path": "tests/other.py::test_hidden",
                "red_evidence": f"FND-{i:03}-red.json",
                "green_evidence": f"FND-{i:03}-green.json",
            },
            "test": "tests/other.py::test_hidden",
            "fix": "fix description",
            "confirmed_at": "2026-01-01T00:00:00+00:00",
        }
        records.append(record)
        write_yaml(harness / "findings" / f"{record['id']}.yaml", record)
        for phase, exit_code in (("red", 1), ("green", 0)):
            path = write_evidence(
                harness.parent, harness, "unit_test", exit_code=exit_code,
                name=record["regression_test"][f"{phase}_evidence"],
            )
            proof = json.loads(path.read_text())
            proof.update(
                subject={"kind": "finding", "id": record["id"]},
                test={"node_id": record["test"]},
                test_execution=synthetic_execution([record["test"]], exit_code=exit_code),
            )
            path.write_text(json.dumps(proof))
    rejected = {
        **records[0],
        "id": "FND-006",
        "status": "REJECTED",
        "attempts": ["checked guard"],
        "rejection_reason": "guard prevents scenario",
    }
    write_yaml(harness / "findings/FND-006.yaml", rejected)
    source, core = load_and_build(harness)
    assert core["decisions"] == [accepted]
    assert core["findings"] == records
    assert source.findings[-1] == rejected
    assert len(source.decisions) == 2
    assert all("affected_requirements" not in finding for finding in core["findings"])


def test_live_blocked_gate_is_projected_without_mutation(harness):
    before = {str(p): p.read_bytes() for p in harness.rglob("*") if p.is_file()}
    source, core = load_and_build(harness)
    assert core["gate"]["status"] == "BLOCKED"
    assert core["blockers"] == core["gate"]["blocked_by"]
    assert any(
        b["code"] == "FAST_REGRESSION_EVIDENCE_MISSING" for b in core["blockers"]
    )
    assert source.gate.status == "BLOCKED"
    after = {str(p): p.read_bytes() for p in harness.rglob("*") if p.is_file()}
    assert after == before


def test_typed_permission_contract_is_control_ref_not_file_path(harness):
    from harness import decision

    decision.propose(harness, {
        "topic": "permission", "question": "q", "context": ["c"],
        "options": [{"id": "allow", "description": "d"}],
        "recommendation": {"option": "allow", "reasons": ["r"], "tradeoffs": []},
        "decision_reason": ["r"], "scope": ["src/local.py"], "constraints": [],
    })
    write_yaml(harness / "impact.yaml", {"impact": {"contracts": [{"ref": "DEC-001", "kind": "permission"}]}})

    _, core = load_and_build(harness)

    projection = core["contracts"]["impact"]
    assert len(projection) == 1
    assert projection[0]["contract_ref"] == "DEC-001"
    assert projection[0]["kind"] == "permission"
    assert projection[0]["ref"] == ".harness/impact.yaml"


def test_typed_permission_contract_is_excluded_from_file_selection_and_freshness(harness):
    from harness import decision
    from harness.context.freshness import capture
    from harness.context.selector import DeterministicSelector
    from harness.context.source import FileContextSource

    decision.propose(harness, {
        "topic": "permission", "question": "q", "context": ["c"],
        "options": [{"id": "allow", "description": "d"}],
        "recommendation": {"option": "allow", "reasons": ["r"], "tradeoffs": []},
        "decision_reason": ["r"], "scope": ["src/local.py"], "constraints": [],
    })
    write_yaml(harness / "impact.yaml", {"impact": {"contracts": [{"ref": "DEC-001", "kind": "permission"}]}})
    source = FileContextSource(harness).load()

    selection = DeterministicSelector().select(source, "LOCAL")
    snapshot = capture(harness)

    assert "DEC-001" not in selection.working["files"]
    assert "DEC-001" not in snapshot["files"]


def test_contracts_and_observability_use_hashed_source_refs(harness):
    declared = interface_contract.declare(harness, contract())
    write_yaml(
        harness / "impact.yaml", {"impact": {"contracts": ["docs/future-api.yaml"]}}
    )
    _, core = load_and_build(harness)
    ref = core["contracts"]["interfaces"][0]
    assert ref["id"] == declared["id"]
    assert ref["ref"] == ".harness/interface-contracts/INT-001.yaml"
    assert (
        ref["sha256"]
        == "sha256:"
        + hashlib.sha256(
            (harness / "interface-contracts/INT-001.yaml").read_bytes()
        ).hexdigest()
    )
    assert "inputs" not in ref  # no duplicated contract body in Layer 0
    assert core["contracts"]["impact"][0]["contract_ref"] == "docs/future-api.yaml"
    assert core["contracts"]["impact"][0]["kind"] == "generic"
    assert core["contracts"]["impact"][0]["ref"] == ".harness/impact.yaml"
    assert core["observability"]["required"] is False
    assert (
        core["observability"]["applicability"]["ref"] == ".harness/observability.yaml"
    )


def test_evidence_summary_keeps_failure_and_staleness_without_raw_output(harness):
    current = workspace.snapshot()
    base = {
        "type": "build",
        "timestamp": "2026-01-01T00:00:00Z",
        "command": "false",
        "exit_code": 1,
        "commit": current.head,
        "workspace_fingerprint": current.fingerprint,
        "workspace_fingerprint_after": current.fingerprint,
        "stdout": "RAW_OUTPUT_MUST_NOT_INLINE",
    }
    for name, record in (
        ("failed.json", base),
        ("stale.json", {**base, "commit": "0" * 40}),
    ):
        (harness / "evidence" / name).write_text(json.dumps(record))
    _, core = load_and_build(harness)
    rows = {row["ref"]: row for row in core["evidence"]}
    assert rows[".harness/evidence/failed.json"]["status"] == "FAILED"
    assert rows[".harness/evidence/failed.json"]["code"] == "EVIDENCE_RESULT_MISMATCH"
    assert rows[".harness/evidence/stale.json"]["status"] == "STALE"
    assert rows[".harness/evidence/stale.json"]["code"] == "EVIDENCE_HEAD_MISMATCH"
    assert "RAW_OUTPUT_MUST_NOT_INLINE" not in json.dumps(core)


@pytest.mark.parametrize("level", ["Q1", "Q2", "Q3"])
def test_classified_old_task_loads_without_new_budget_fields(harness, level):
    task = set_profile(harness, level)
    if level in {"Q2", "Q3"}:
        alignment = _frozen_alignment(task["task"]["id"])
        write_yaml(harness / "alignment.yaml", alignment)
        _write_matching_seal(harness, alignment)
    _, core = load_and_build(harness)
    assert core["task"]["risk"] == task["risk"]


@pytest.mark.parametrize("name", ["requirements.yaml", "invariants.yaml"])
def test_fast_missing_contract_is_empty_but_not_created(harness, name):
    (harness / name).unlink()
    source, core = load_and_build(harness)
    assert core[name.removesuffix(".yaml")] == []
    assert source.references[name] is None
    assert not (harness / name).exists()


@pytest.mark.parametrize("level", ["Q2", "Q3"])
@pytest.mark.parametrize("name", ["requirements.yaml", "invariants.yaml"])
def test_non_fast_missing_contract_fails_closed(harness, level, name):
    from harness.context.model import ContextBuildError

    set_profile(harness, level)
    (harness / name).unlink()
    with pytest.raises(ContextBuildError, match="INVALID_HARNESS_STATE"):
        load_and_build(harness)


@pytest.mark.parametrize(
    "document", [{"requirements": "bad"}, {"requirements": [{"id": "REQ-001"}]}]
)
def test_existing_invalid_fast_contract_is_not_treated_as_empty(harness, document):
    from harness.context.model import ContextBuildError

    write_yaml(harness / "requirements.yaml", document)
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


@pytest.mark.parametrize("risk", [None, "absent"])
def test_unclassified_task_fails_without_fabricating_risk(harness, risk):
    from harness.context.model import ContextBuildError

    path = harness / "current-task.yaml"
    task = yaml.safe_load(path.read_text())
    if risk == "absent":
        task.pop("risk")
    else:
        task["risk"] = risk
    write_yaml(path, task)
    with pytest.raises(ContextBuildError, match="INVALID_HARNESS_STATE"):
        load_and_build(harness)


def test_gate_failure_never_falls_back_to_persisted_pass(harness, monkeypatch):
    from harness.context.model import ContextBuildError

    def unavailable(*args, **kwargs):
        raise quality_gate.InvalidHarnessState("cannot assess current evidence")

    monkeypatch.setattr(quality_gate, "assess_gate", unavailable)
    with pytest.raises(ContextBuildError, match="INVALID_HARNESS_STATE"):
        load_and_build(harness)


def test_projection_is_deterministic_and_does_not_alias_authoritative_records(harness):
    from harness.context.builder import build_control_core

    source, core = load_and_build(harness)
    original = copy.deepcopy(source.task)
    assert build_control_core(source) == core
    core["task"]["risk"]["dimensions"]["security"] = "high"
    core["scope"]["protected_user_paths"].clear()
    assert source.task == original


@pytest.mark.parametrize("name", ["current-task.yaml", "gate.yaml"])
def test_missing_required_control_source_fails_closed(harness, name):
    from harness.context.model import ContextBuildError

    (harness / name).unlink()
    with pytest.raises(ContextBuildError, match="INVALID_HARNESS_STATE"):
        load_and_build(harness)


@pytest.mark.parametrize(
    "name,document",
    [
        ("impact.yaml", {"impact": {"contracts": "not-a-list"}}),
        ("observability.yaml", {"required": "false"}),
        ("findings/FND-001.yaml", {"id": "FND-001", "status": "OPEN"}),
        ("decisions/DEC-001.yaml", {"id": "DEC-001", "status": "ACCEPTED"}),
        ("interface-contracts/INT-001.yaml", {"id": "INT-001"}),
    ],
)
def test_malformed_control_artifact_is_never_silently_ignored(harness, name, document):
    from harness.context.model import ContextBuildError

    write_yaml(harness / name, document)
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


def test_invalid_evidence_rejects_core_instead_of_reporting_fresh(harness):
    from harness.context.model import ContextBuildError

    (harness / "evidence/broken.json").write_text("not json")
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


def test_duplicate_requirement_ids_are_rejected(harness):
    from harness.context.model import ContextBuildError

    record = {
        "id": "REQ-001",
        "statement": "One fact",
        "priority": "must",
        "status": "pending",
    }
    write_yaml(harness / "requirements.yaml", {"requirements": [record, record]})
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


def test_missing_optional_sources_do_not_fabricate_control_facts(harness):
    task_path = harness / "current-task.yaml"
    task = yaml.safe_load(task_path.read_text())
    task.pop("scope")
    task.pop("authorizations")
    write_yaml(task_path, task)
    (harness / "impact.yaml").unlink()
    (harness / "observability.yaml").unlink()
    _, core = load_and_build(harness)
    assert core["scope"] is None
    assert core["authorizations"] is None
    assert core["contracts"] == {"interfaces": [], "impact": []}
    assert core["observability"] is None


def test_record_filename_cannot_point_at_another_contract_id(harness):
    from harness.context.model import ContextBuildError

    interface_contract.declare(harness, contract(name="first"))
    interface_contract.declare(harness, contract(name="second"))
    one = harness / "interface-contracts/INT-001.yaml"
    two = harness / "interface-contracts/INT-002.yaml"
    first, second = one.read_bytes(), two.read_bytes()
    one.write_bytes(second)
    two.write_bytes(first)
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


@pytest.mark.parametrize(
    "directory", ["decisions", "findings", "interface-contracts", "evidence"]
)
def test_control_directory_cannot_be_replaced_with_regular_file(harness, directory):
    from harness.context.model import ContextBuildError

    path = harness / directory
    (path / "index.yaml").unlink(missing_ok=True)
    path.rmdir()
    path.write_text("not a directory")
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        load_and_build(harness)


@pytest.mark.parametrize(
    "directory", ["decisions", "findings", "interface-contracts", "evidence"]
)
def test_external_source_symlink_is_rejected_even_when_directory_is_empty(
    harness, tmp_path_factory, directory
):
    from harness.context.model import ContextBuildError

    outside = tmp_path_factory.mktemp("outside-context")
    path = harness / directory
    (path / "index.yaml").unlink(missing_ok=True)
    path.rmdir()
    path.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        load_and_build(harness)


def test_broken_control_directory_symlink_is_rejected(harness):
    from harness.context.model import ContextBuildError

    path = harness / "decisions"
    (path / "index.yaml").unlink()
    path.rmdir()
    path.symlink_to(harness.parent / "missing-decisions", target_is_directory=True)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        load_and_build(harness)


def test_absent_record_directories_are_empty_without_being_created(harness):
    for directory in ("decisions", "findings", "interface-contracts", "evidence"):
        path = harness / directory
        (path / "index.yaml").unlink(missing_ok=True)
        path.rmdir()
    _, core = load_and_build(harness)
    assert core["decisions"] == []
    assert core["findings"] == []
    assert core["evidence"] == []
    assert core["contracts"]["interfaces"] == []
    assert not (harness / "decisions").exists()


def test_source_ref_cannot_follow_file_symlink_outside_repository(
    harness, tmp_path_factory
):
    from harness.context.model import ContextBuildError

    outside = tmp_path_factory.mktemp("outside-context") / "requirements.yaml"
    write_yaml(outside, {"requirements": []})
    path = harness / "requirements.yaml"
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        load_and_build(harness)


def test_loader_rejects_mismatched_workspace_without_changing_cwd(harness, monkeypatch):
    from pathlib import Path

    from harness.context.model import ContextBuildError

    subdirectory = harness.parent / "subdirectory"
    subdirectory.mkdir()
    monkeypatch.chdir(subdirectory)
    with pytest.raises(ContextBuildError, match="INVALID_HARNESS_STATE"):
        load_and_build(harness)
    assert Path.cwd() == subdirectory


def test_seeded_requirement_subsets_always_preserve_all_must_records(harness):
    from harness.context.builder import build_control_core

    source, _ = load_and_build(harness)
    rng = random.Random(28)
    for _ in range(20):
        records = [
            {
                "id": f"REQ-{i:03}",
                "priority": rng.choice(["must", "should", "could"]),
                "statement": f"Constraint {i}",
                "status": "pending",
            }
            for i in range(15)
        ]
        source.requirements[:] = records
        core = build_control_core(source)
        assert core["requirements"] == [r for r in records if r["priority"] == "must"]


def test_document_reference_reuses_observed_digest(tmp_path, monkeypatch):
    from harness.context.source import FileContextSource
    from harness.source_access import source_scope

    root = tmp_path / '.harness'
    root.mkdir()
    path = root / 'records.yaml'
    raw = b'items: [{id: A}]\n'
    path.write_bytes(raw)
    sha256 = hashlib.sha256
    expected = 'sha256:' + sha256(raw).hexdigest()
    hashes = []

    def measured(data=b'', **kwargs):
        if data == raw:
            hashes.append(data)
        return sha256(data, **kwargs)

    source = FileContextSource(root)
    monkeypatch.setattr(hashlib, 'sha256', measured)
    with source_scope(tmp_path, allowed=[path]) as observed:
        assert source._document(path.name) == {'items': [{'id': 'A'}]}
        assert source.references[path.name]['sha256'] == expected
        assert observed.snapshot()['.harness/records.yaml']['bytes'] == expected
        assert len(hashes) == 1
    assert len(hashes) == 2  # Scope exit must independently check the source.


def test_generate_reuses_decision_parsing_and_schema_preparation(harness, monkeypatch):
    import sys

    from jsonschema import Draft7Validator

    from harness.context.store import generate_context
    from harness.context.telemetry import ContextTelemetry

    created = decision.propose(harness, proposal())
    decision.accept(harness, created["id"], "redis", "accepted_recommendation")
    # Settle automatic expansion before measuring an otherwise identical request.
    generate_context(harness)
    body = (harness / f"decisions/{created['id']}.yaml").read_text()
    counts = {"parses": 0, "schema_preparations": 0}
    original_parse, original_check = yaml.safe_load, Draft7Validator.check_schema

    def parse(text, *args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == decision.__name__ and text == body:
            counts["parses"] += 1
        return original_parse(text, *args, **kwargs)

    def check(cls, schema, *args, **kwargs):
        if isinstance(schema, dict) and schema.get("$id") == "decision.schema.json":
            counts["schema_preparations"] += 1
        return original_check(schema, *args, **kwargs)

    monkeypatch.setattr(yaml, "safe_load", parse)
    monkeypatch.setattr(Draft7Validator, "check_schema", classmethod(check))
    timer = ContextTelemetry()
    with timer.activate():
        first = generate_context(harness)
    assert counts == {"parses": 1, "schema_preparations": 1}
    assert timer.counters["source_loads"] == 2
    assert timer.counters["gate_assessments"] == 2
    assert timer.counters["full_context_builds"] == 1
    assert timer.counters["expansion_events_written"] == 0
    second = generate_context(harness)
    assert counts == {"parses": 2, "schema_preparations": 2}
    assert first == second


def _count_product_snapshots(monkeypatch):
    from harness import quality_gate
    from harness.context import freshness, store

    calls = {"n": 0}
    real = workspace.snapshot

    def count(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    for target, name in (
        (workspace, "snapshot"),
        (freshness, "snapshot"),
        (store, "product_snapshot"),
        (quality_gate, "snapshot"),
    ):
        monkeypatch.setattr(target, name, count)
    return calls


def test_generate_context_fingerprints_the_product_tree_twice(harness, monkeypatch):
    """Break caught: one generation walks the product tree between build and publish."""
    from harness.context.store import generate_context

    generate_context(harness)
    calls = _count_product_snapshots(monkeypatch)
    generate_context(harness)
    assert calls["n"] == 2


def test_expansion_publish_reuses_the_open_product_snapshot(harness, monkeypatch):
    """Break caught: publishing expansion events walks the product tree again."""
    from test_context_automatic import outside_finding

    from harness.context.store import generate_context

    outside_finding(harness)
    calls = _count_product_snapshots(monkeypatch)
    document = generate_context(harness)
    assert document["expansions"]
    assert calls["n"] == 2


def test_standalone_expansion_publish_still_walks_the_product_tree(harness, monkeypatch):
    """A publish outside generate_context has no open snapshot to reuse."""
    from test_context_automatic import outside_finding

    from harness.context import escalation
    from harness.context.integrity import build_context

    outside_finding(harness)
    context = build_context(harness, mode="compact")
    candidate = escalation.automatic_candidates(context)[0]
    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    event = escalation._make_expansion_event(
        task, context, candidate["trigger"], candidate["reason"], candidate,
    )
    calls = _count_product_snapshots(monkeypatch)
    escalation._publish_expansion_events(harness, context["generated_from"], [event])
    assert calls["n"] == 4


def test_product_drift_before_publish_keeps_the_previous_context(harness, monkeypatch):
    """Break caught: a product edit during generation is published against the old fingerprint."""
    from harness.context.model import ContextBuildError
    from harness.context.store import generate_context
    from harness.workspace import WorkspaceSnapshot

    generate_context(harness)
    saved = (harness / "context" / "current.yaml").read_bytes()
    from harness.context import store

    calls = {"n": 0}
    real = workspace.snapshot

    def drift(*args, **kwargs):
        calls["n"] += 1
        current = real(*args, **kwargs)
        if calls["n"] >= 2:
            return WorkspaceSnapshot(
                current.head, current.fingerprint + "drift", current.changed_paths
            )
        return current

    monkeypatch.setattr(workspace, "snapshot", drift)
    monkeypatch.setattr(store, "product_snapshot", drift)
    monkeypatch.setattr("harness.context.freshness.snapshot", drift)
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        generate_context(harness)
    assert (harness / "context" / "current.yaml").read_bytes() == saved


def test_product_drift_after_expansion_keeps_the_previous_context(harness, monkeypatch):
    """Closing fingerprint still rejects publication after expansion events reuse the open snapshot."""
    from test_context_automatic import outside_finding

    from harness.context.model import ContextBuildError
    from harness.context.store import generate_context
    from harness.workspace import WorkspaceSnapshot

    generate_context(harness)
    saved = (harness / "context" / "current.yaml").read_bytes()
    outside_finding(harness)
    from harness.context import store

    calls = {"n": 0}
    real = workspace.snapshot

    def drift(*args, **kwargs):
        calls["n"] += 1
        current = real(*args, **kwargs)
        if calls["n"] >= 2:
            return WorkspaceSnapshot(
                current.head, current.fingerprint + "drift", current.changed_paths
            )
        return current

    monkeypatch.setattr(workspace, "snapshot", drift)
    monkeypatch.setattr(store, "product_snapshot", drift)
    monkeypatch.setattr("harness.context.freshness.snapshot", drift)
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        generate_context(harness)
    assert (harness / "context" / "current.yaml").read_bytes() == saved
    assert calls["n"] == 2
