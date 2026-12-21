"""Tampering and freshness checks at the full Context boundary."""

import copy
import json

import pytest
import test_context_builder
from test_context_builder import (
    enable_plan_reconciliation,
    write_plan_artifacts,
    write_yaml,
)

from harness.context.model import ContextBuildError

harness = test_context_builder.harness


def build(root):
    from harness.context.integrity import build_context

    return build_context(root)


def validate(root, document):
    from harness.context.integrity import validate_context

    return validate_context(root, document)


def add_core_records(root):
    from test_decision import proposal

    from harness import decision

    write_yaml(
        root / "requirements.yaml",
        {
            "requirements": [
                {
                    "id": "REQ-001",
                    "statement": "Mandatory global fact",
                    "priority": "must",
                    "status": "pending",
                },
                {
                    "id": "REQ-002",
                    "statement": "Working candidate",
                    "priority": "should",
                    "status": "pending",
                },
            ]
        },
    )
    write_yaml(
        root / "invariants.yaml",
        {
            "invariants": [
                {
                    "id": "INV-001",
                    "statement": "Hidden global invariant",
                    "category": "security",
                    "severity": "minor",
                    "status": "pending",
                },
            ]
        },
    )
    write_yaml(
        root / "findings/FND-001.yaml",
        {
            "id": "FND-001",
            "category": "adversarial",
            "kind": "invariant_violation",
            "target": "INV-001",
            "scenario": "Out-of-scope failure",
            "severity": "minor",
            "status": "PROPOSED",
        },
    )
    record = decision.propose(root, proposal())
    decision.accept(root, record["id"], "redis", "accepted_recommendation")


@pytest.mark.parametrize('step', ['load_stable_context', 'project_context', 'context_paths'])
def test_generation_propagates_public_context_failure(harness, monkeypatch, step):
    from harness.context import integrity, store

    def reject(*args, **kwargs):
        raise ContextBuildError('CONTEXT_STALE', step)

    monkeypatch.setattr(store if step == 'context_paths' else integrity, step, reject)
    with pytest.raises(ContextBuildError, match=step):
        store.generate_context(harness)
    assert not (harness / 'context/current.yaml').exists()


@pytest.mark.parametrize("mode", ["compact", "full"])
def test_manifest_counts_match_projection_and_reject_rehashed_changes(harness, mode):
    from harness.context.freshness import digest
    from harness.context.integrity import build_context

    add_core_records(harness)
    document = build_context(harness, mode=mode)
    sources = document["manifest"]["sources"]
    for group in ("requirements", "invariants", "decisions", "findings", "evidence"):
        assert sources[group]["included"] == len(document["control"][group]) + len(
            document["working"].get(group, [])
        )
    sources["requirements"]["included"] += 1
    document["context_hash"] = digest({k: v for k, v in document.items() if k != "context_hash"})
    with pytest.raises(ContextBuildError, match="altered manifest"):
        validate(harness, document)


def test_generated_full_context_validates_without_writes(harness):
    add_core_records(harness)
    before = {str(p): p.read_bytes() for p in harness.rglob("*") if p.is_file()}
    document = build(harness)
    assert validate(harness, document) == {
        "completeness": True,
        "accuracy": True,
        "freshness": True,
        "traceability": True,
    }
    assert document["control"]["gate"]["status"] == "BLOCKED"
    assert document["policy"] == "LOCAL"
    assert document["working"]["requirements"][0]["id"] == "REQ-002"
    assert {str(p): p.read_bytes() for p in harness.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(
    "field", ["requirements", "invariants", "findings", "decisions"]
)
def test_ci01_to_04_missing_global_records_fail(harness, field):
    add_core_records(harness)
    document = build(harness)
    document["control"][field] = []
    with pytest.raises(ContextBuildError, match="CONTEXT_INCOMPLETE"):
        validate(harness, document)


@pytest.mark.parametrize("field", ["scope", "blockers", "gate", "constraints"])
def test_ci05_to_07_corrupted_control_facts_fail(harness, field):
    document = build(harness)
    document["control"][field] = [] if field == "blockers" else {}
    with pytest.raises(ContextBuildError, match="CONTEXT_INACCURATE"):
        validate(harness, document)


def test_ci07_changed_statement_is_rejected_even_with_same_ids(harness):
    add_core_records(harness)
    document = build(harness)
    document["control"]["requirements"][0]["statement"] = "Weakened constraint"
    with pytest.raises(ContextBuildError, match="CONTEXT_INACCURATE"):
        validate(harness, document)


def test_enabled_plan_summary_matches_in_full_and_compact_context(harness):
    enable_plan_reconciliation(harness)
    write_plan_artifacts(harness)

    full = build(harness)
    from harness.context.integrity import build_context
    compact = build_context(harness, mode="compact")

    assert compact["control"]["plan_reconciliation"] == full["control"]["plan_reconciliation"]
    assert full["control"]["plan_reconciliation"] == {
        "enabled": True,
        "mode": "final",
        "next_plan_item": "P-1",
        "final_status": "blocked",
    }
    assert full["references"]["plan.yaml"]["ref"] == ".harness/plan.yaml"
    assert full["references"]["plan-execution.yaml"]["ref"] == ".harness/plan-execution.yaml"
    assert {row["id"] for row in full["omitted"]} >= {
        "plan.yaml",
        "plan-execution.yaml",
    }
    source = full["manifest"]["sources"]["plan_reconciliation"]
    assert source["loaded"] is True
    assert source["total"] == 1
    assert source["included"] == 0


def test_disabled_plan_summary_has_no_refs_or_omissions(harness):
    document = build(harness)

    assert document["control"]["plan_reconciliation"] == {"enabled": False}
    assert "plan.yaml" not in document["references"]
    assert "plan-execution.yaml" not in document["references"]
    assert not any(row["id"].startswith("plan") for row in document["omitted"])
    assert document["manifest"]["sources"]["plan_reconciliation"]["loaded"] is False


def test_altered_plan_summary_is_rejected(harness):
    document = build(harness)
    document["control"]["plan_reconciliation"] = {"enabled": True}

    with pytest.raises(ContextBuildError, match="CONTEXT_(SCHEMA_INVALID|INACCURATE)"):
        validate(harness, document)


def test_generated_from_exposes_named_source_hashes_and_manifest_presence(harness):
    document = build(harness)
    generated = document["generated_from"]
    for name in (
        "task_hash",
        "requirements_hash",
        "invariants_hash",
        "findings_hash",
        "decisions_hash",
        "evidence_hash",
        "impact_hash",
    ):
        assert generated[name].startswith("sha256:")
    assert document["manifest"]["sources"]["requirements"]["loaded"] is True
    (harness / "requirements.yaml").unlink()
    missing = build(harness)
    assert missing["manifest"]["sources"]["requirements"]["loaded"] is False
    assert (
        missing["generated_from"]["requirements_hash"] != generated["requirements_hash"]
    )


def test_ci08_bad_reference_is_rejected(harness):
    document = build(harness)
    document["references"]["gate.yaml"]["ref"] = ".harness/missing.yaml"
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        validate(harness, document)


@pytest.mark.parametrize(
    "name",
    [
        "requirements.yaml",
        "gate.yaml",
        "risk-boundaries.yaml",
        "observability.yaml",
        "impact.yaml",
        "current-task.yaml",
    ],
)
def test_ci09_any_control_source_edit_stales_old_context(harness, name):
    document = build(harness)
    with (harness / name).open("a") as stream:
        stream.write("\n# source changed\n")
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(harness, document)


def test_ci09_product_change_stales_old_context(harness):
    document = build(harness)
    (harness.parent / "new_product.py").write_text("changed = True\n")
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(harness, document)


def test_ci10_omission_requires_reason_and_ref(harness):
    document = build(harness)
    document["omitted"] = [{"id": "REQ-099", "reason": ""}]
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        validate(harness, document)


def test_ci11_schema_rejects_missing_top_level_field(harness):
    document = build(harness)
    del document["control"]
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        validate(harness, document)


@pytest.mark.parametrize("change", ["risk", "policy"])
def test_ci12_risk_and_policy_must_match_authoritative_task(harness, change):
    document = build(harness)
    if change == "risk":
        document["control"]["task"]["risk"]["profile"] = "STRICT"
    else:
        document["policy"] = "EXPANDED"
    with pytest.raises(ContextBuildError, match="CONTEXT_POLICY_MISMATCH"):
        validate(harness, document)


def test_derived_context_and_telemetry_do_not_self_stale(harness):
    document = build(harness)
    write_yaml(harness / "context/current.yaml", document)
    write_yaml(harness / "context/manifest.yaml", {"generated": True})
    write_yaml(harness / "context/evidence.yaml", {"generated": True})
    (harness / "telemetry.json").write_text(json.dumps({"usage": {"total_tokens": 12}}))
    write_yaml(harness / ".staging/pending.yaml", {"pending": True})
    write_yaml(harness / "history/old.yaml", {"history": True})
    assert validate(harness, document)["freshness"]
    assert build(harness)["context_hash"] == document["context_hash"]


def test_unreferenced_artifact_archive_change_does_not_stale_context(harness):
    document = build(harness)
    (harness / "evidence/archive").mkdir(parents=True)
    (harness / "evidence/archive/old.json").write_text('{"historical": true}')

    assert validate(harness, document)["freshness"]


def test_temporary_artifact_write_does_not_stale_context(harness):
    document = build(harness)
    write_yaml(harness / "evidence/.review.yaml.tmp", {"temporary": True})
    assert validate(harness, document)["freshness"]


def test_directory_membership_and_optional_presence_are_freshness_inputs(harness):
    document = build(harness)
    (harness / "evidence/extra.json").write_text('{"metadata": "new"}')
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(harness, document)


def test_expansion_source_change_is_not_excluded_as_derived_output(harness):
    document = build(harness)
    write_yaml(
        harness / "context/expansions.yaml", {"task_id": "TASK-028", "expansions": []}
    )
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(harness, document)


def test_build_rejects_source_mutation_during_gate_assessment(harness, monkeypatch):
    from harness import quality_gate

    original = quality_gate.assess_gate

    def mutate(*args, **kwargs):
        result = original(*args, **kwargs)
        with (harness / "requirements.yaml").open("a") as stream:
            stream.write("\n# changed during build\n")
        return result

    monkeypatch.setattr(quality_gate, "assess_gate", mutate)
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        build(harness)


def test_context_hash_detects_unchecked_tampering(harness):
    document = build(harness)
    document["context_hash"] = "sha256:" + "0" * 64
    with pytest.raises(ContextBuildError, match="CONTEXT_INACCURATE"):
        validate(harness, document)


@pytest.mark.parametrize(
    "fragment,records,expected",
    [
        ("REQ-001", [{"id": "REQ-001"}], None),
        ("REQ-002", [{"id": "REQ-001"}], "CONTEXT_REFERENCE_BROKEN"),
        ("REQ-001", [{"id": "REQ-001"}, {"id": "REQ-001"}], "CONTEXT_REFERENCE_BROKEN"),
        ("", [{"id": "REQ-001"}], "CONTEXT_REFERENCE_BROKEN"),
    ],
)
def test_fragment_resolution_requires_exactly_one_record(
    harness, fragment, records, expected
):
    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = harness / "fragments.yaml"
    write_yaml(path, {"records": records})
    reference = {
        "ref": f".harness/fragments.yaml#{fragment}",
        "sha256": file_version(path),
    }
    if expected:
        with pytest.raises(ContextBuildError, match=expected):
            resolve_reference(harness.parent, reference)
    else:
        resolve_reference(harness.parent, reference)


@pytest.mark.parametrize('content', [
    'items: &items [{id: A}, *items]',
    'items: [&record {id: A}, *record]',
    '[' * 140 + '{id: A}' + ']' * 140,
    'items: [{id: A}, &b [1,2,3,4,5,6,7,8,9,0]' + ', *b' * 10000 + ']',
    'id: A\nloop: &p !!pairs [key: *p]',
    'id: A\nother: !!omap [x: {id: A}]',
], ids=['cycle', 'repeated-id', 'depth', 'work', 'pairs-cycle', 'omap-duplicate'])
def test_fragment_traversal_rejects_invalid_graphs(tmp_path, content):
    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = tmp_path / 'records.yaml'
    path.write_text(content)
    with pytest.raises(ContextBuildError, match='CONTEXT_REFERENCE_BROKEN'):
        resolve_reference(tmp_path, {'ref': 'records.yaml#A', 'sha256': file_version(path)})


@pytest.mark.parametrize('tag', ['!!pairs', '!!omap'])
def test_fragment_finds_unique_record_inside_yaml_pair(tmp_path, tag):
    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = tmp_path / 'records.yaml'
    path.write_text(f'items: {tag} [key: {{id: A}}]')
    resolve_reference(tmp_path, {'ref': 'records.yaml#A', 'sha256': file_version(path)})


def test_fragment_invalid_utf8_checks_digest_before_decoding(tmp_path):
    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = tmp_path / 'records.yaml'
    path.write_bytes(b'id: A\n')
    reference = {'ref': 'records.yaml#A', 'sha256': file_version(path)}
    path.write_bytes(b'id: A\n\xff')
    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        resolve_reference(tmp_path, reference)
    reference['sha256'] = file_version(path)
    with pytest.raises(ContextBuildError, match='CONTEXT_REFERENCE_BROKEN'):
        resolve_reference(tmp_path, reference)


def test_fragment_reads_one_snapshot_and_scope_still_rechecks(tmp_path, monkeypatch):
    from pathlib import Path

    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference
    from harness.source_access import source_scope

    path = tmp_path / 'records.yaml'
    path.write_text('items: [{id: A}]')
    reference = {'ref': 'records.yaml#A', 'sha256': file_version(path)}
    reads = []
    read = Path.read_bytes

    def measured(candidate):
        content = read(candidate)
        if candidate == path:
            reads.append(content)
        return content

    monkeypatch.setattr(Path, 'read_bytes', measured)
    with source_scope(tmp_path, allowed=[path]) as observed:
        resolve_reference(tmp_path, reference)
        assert observed.snapshot()[path.name]['bytes'] == reference['sha256']
        assert reads == [b'items: [{id: A}]']
    assert reads == [b'items: [{id: A}]'] * 2

    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        with source_scope(tmp_path, allowed=[path]):
            resolve_reference(tmp_path, reference)
            path.write_text('items: [{id: B}]')
    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        resolve_reference(tmp_path, reference)


def test_fragment_hash_and_id_must_describe_the_same_bytes(tmp_path, monkeypatch):
    from pathlib import Path

    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = tmp_path / 'records.yaml'
    path.write_text('items: [{id: A}]')
    reference = {'ref': 'records.yaml#B', 'sha256': file_version(path)}
    read = Path.read_bytes

    def replace_after_read(candidate):
        content = read(candidate)
        if candidate == path:
            path.write_text('items: [{id: B}]')
        return content

    monkeypatch.setattr(Path, 'read_bytes', replace_after_read)
    with pytest.raises(ContextBuildError, match='CONTEXT_REFERENCE_BROKEN'):
        resolve_reference(tmp_path, reference)


def test_fragment_shared_child_without_matching_id_is_not_a_cycle(tmp_path):
    from harness.context.freshness import file_version
    from harness.context.integrity import resolve_reference

    path = tmp_path / 'records.yaml'
    path.write_text('items: [&other {id: B}, *other, {id: A}]')
    resolve_reference(tmp_path, {'ref': 'records.yaml#A', 'sha256': file_version(path)})


@pytest.mark.parametrize(
    "ref", ["../escape", "/tmp/outside", ".harness/does-not-exist"]
)
def test_invalid_reference_path_is_rejected(harness, ref):
    from harness.context.integrity import resolve_reference

    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        resolve_reference(harness.parent, {"ref": ref, "sha256": "sha256:" + "0" * 64})


def test_valid_reference_with_wrong_content_hash_is_stale(harness):
    from harness.context.integrity import resolve_reference

    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        resolve_reference(
            harness.parent,
            {"ref": ".harness/gate.yaml", "sha256": "sha256:" + "0" * 64},
        )


def test_omission_cannot_be_deleted_or_invented_with_valid_ref(harness):
    document = build(harness)
    assert document["omitted"]
    document["omitted"] = []
    with pytest.raises(ContextBuildError, match="CONTEXT_INACCURATE"):
        validate(harness, document)


def test_full_projection_refuses_malformed_expansion_envelope(harness):
    write_yaml(
        harness / "context/expansions.yaml", {"task_id": "TASK-028", "expansions": []}
    )
    with pytest.raises(ContextBuildError, match="CONTEXT_POLICY_MISMATCH"):
        build(harness)


@pytest.mark.parametrize("declaration", ["owned", "requirement", "finding", "decision"])
def test_explicitly_referenced_ignored_file_changes_stale_context(harness, declaration):
    import yaml
    from test_decision import proposal

    from harness import decision

    path = harness.parent / "private/test_hidden.py"
    path.parent.mkdir()
    path.write_text("# original")
    (harness.parent / ".gitignore").write_text("private/\n")
    if declaration == "owned":
        task = yaml.safe_load((harness / "current-task.yaml").read_text())
        task["scope"]["owned_paths"] = ["private/test_hidden.py"]
        write_yaml(harness / "current-task.yaml", task)
    elif declaration == "requirement":
        write_yaml(
            harness / "requirements.yaml",
            {
                "requirements": [
                    {
                        "id": "REQ-001",
                        "statement": "Hidden test",
                        "priority": "must",
                        "status": "pending",
                        "test_plan": {
                            "strategies": ["unit"],
                            "cases": [
                                {
                                    "id": "TC-001",
                                    "type": "happy_path",
                                    "strategy": "unit",
                                    "description": "hidden",
                                    "tests": ["private/test_hidden.py::test_case"],
                                }
                            ],
                        },
                    }
                ]
            },
        )
    elif declaration == "finding":
        write_yaml(
            harness / "findings/FND-001.yaml",
            {
                "id": "FND-001",
                "category": "adversarial",
                "kind": "invariant_violation",
                "target": "INV-001",
                "scenario": "hidden",
                "status": "PROPOSED",
                "severity": "minor",
                "regression_test": {"path": "private/test_hidden.py::test_case"},
            },
        )
    else:
        record = decision.propose(
            harness, {**proposal(), "scope": ["private/test_hidden.py"]}
        )
        decision.accept(harness, record["id"], "redis", "accepted_recommendation")
    document = build(harness)
    path.write_text("# changed")
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(harness, document)


@pytest.mark.parametrize("old_projection", [3, 5])
def test_required_architecture_context_uses_projection_v6_and_rejects_older_versions(harness, old_projection):
    test_context_builder.enable_required_architecture(harness)
    document = build(harness)

    assert document["generated_from"]["projection_version"] == 6
    old = copy.deepcopy(document)
    old["generated_from"]["projection_version"] = old_projection
    old["context_hash"] = "sha256:" + "0" * 64

    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        validate(harness, old)


@pytest.mark.parametrize("mode", ["required", "off"])
def test_architecture_projection_tampering_is_rejected_even_with_rehashed_context(
    harness, mode
):
    from harness.context.freshness import digest

    if mode == "required":
        test_context_builder.enable_required_architecture(harness)
    document = build(harness)
    if mode == "required":
        document["control"]["architecture"]["declared_modules"] = []
    else:
        document["control"]["architecture"] = {
            "status": "current",
            "fingerprint": "sha256:" + "0" * 64,
            "declared_modules": [],
            "relevant_modules": [],
        }
    document["context_hash"] = digest(
        {key: value for key, value in document.items() if key != "context_hash"}
    )

    with pytest.raises(ContextBuildError, match="CONTEXT_INACCURATE"):
        validate(harness, document)


def test_architecture_change_during_context_load_is_rejected(harness, monkeypatch):
    test_context_builder.enable_required_architecture(harness)
    from harness.context import integrity

    original = integrity.FileContextSource.load

    def change_after_load(source, product=None):
        loaded = original(source, product=product)
        path = harness / "architecture.yaml"
        path.write_text(path.read_text() + "\n")
        return loaded

    monkeypatch.setattr(integrity.FileContextSource, "load", change_after_load)

    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        build(harness)


def test_architecture_delete_during_context_load_is_rejected(harness, monkeypatch):
    test_context_builder.enable_required_architecture(harness)
    from harness.context import integrity

    original = integrity.FileContextSource.load

    def delete_after_load(source, product=None):
        loaded = original(source, product=product)
        (harness / "architecture.yaml").unlink()
        return loaded

    monkeypatch.setattr(integrity.FileContextSource, "load", delete_after_load)

    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        build(harness)


def test_malformed_record_id_cannot_crash_integrity(harness):
    add_core_records(harness)
    document = build(harness)
    document["control"]["requirements"][0]["id"] = []
    with pytest.raises(ContextBuildError):
        validate(harness, document)


def test_validation_does_not_mutate_supplied_document(harness):
    document = build(harness)
    original = copy.deepcopy(document)
    validate(harness, document)
    assert document == original


def test_maintained_finding_context_tracks_exact_event_and_rejects_evidence_smuggling(
    tmp_path, monkeypatch
):
    import yaml
    from test_quality_gate import _maintained_cross_head_finding

    h, finding, _, _ = _maintained_cross_head_finding(tmp_path, apply_maintenance=True)
    test_context_builder.write_maintained_finding_context(h)

    # Drop an unreferenced orphan event in proof-maintenance/ to verify no directory scan.
    orphan = h / "proof-maintenance" / ("f" * 32 + ".json")
    orphan.write_text('{"orphan": true}', encoding="utf-8")
    monkeypatch.chdir(h.parent)

    event_ref = finding["proof_maintenance"]["events"][0]["ref"]
    document = build(h)
    assert event_ref in document["generated_from"]["files"]
    assert f"proof-maintenance/{'f' * 32}.json" not in document["generated_from"]["files"]
    assert event_ref in document["references"]
    assert "finding-proof-maintenance-event.schema.json" in document["generated_from"]["schema_resources"]
    assert validate(h, document)["freshness"]

    from harness.context.integrity import build_context

    compact = build_context(h, mode="compact")
    assert event_ref in compact["generated_from"]["files"]
    assert validate(h, compact)["freshness"]

    # Mutating the referenced event stales Context.
    event_path = h / event_ref
    original_bytes = event_path.read_bytes()
    event_path.write_bytes(original_bytes + b" ")
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate(h, document)
    event_path.write_bytes(original_bytes)

    # Misplacing a maintenance event JSON into evidence/ must fail schema validation.
    (h / "evidence/misplaced-event.json").write_bytes(original_bytes)
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        build(h)
    (h / "evidence/misplaced-event.json").unlink()

    # Tampering event digest in finding.proof_maintenance.events must fail Context build.
    finding_path = h / "findings/FND-001.yaml"
    original_finding_bytes = finding_path.read_bytes()
    tampered_finding = yaml.safe_load(original_finding_bytes)
    tampered_finding["proof_maintenance"]["events"][0]["sha256"] = "sha256:" + "0" * 64
    finding_path.write_text(yaml.safe_dump(tampered_finding, sort_keys=False), encoding="utf-8")
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        build(h)
    finding_path.write_bytes(original_finding_bytes)

    # Replacing proof-maintenance/<op>.json with a symlink must fail closed.
    outside_copy = h.parent / "src/app_event_copy.json"
    outside_copy.write_bytes(original_bytes)
    event_path.unlink()
    event_path.symlink_to(outside_copy)
    with pytest.raises(ContextBuildError):
        build(h)
    event_path.unlink()
    outside_copy.unlink()
    event_path.write_bytes(original_bytes)

    # Injecting proof_maintenance onto a non-adversarial Finding must fail Context build.
    diag_path = h / "findings/FND-002.yaml"
    diag_path.write_text(
        yaml.safe_dump(
            {
                "id": "FND-002",
                "category": "diagnosability",
                "kind": "requirement_violation",
                "target": "REQ-001",
                "severity": "minor",
                "status": "PROPOSED",
                "scenario": "smuggle maintenance ref via diagnosability finding",
                "reason_code": "MISSING_CORRELATION_KEY",
                "location": {"file": "src/app.py", "line": 1},
                "compliance": {
                    "evidence_kind": "static_compliance",
                    "required_checks": ["business_keys"],
                },
                "proof_maintenance": tampered_finding["proof_maintenance"],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        build(h)
