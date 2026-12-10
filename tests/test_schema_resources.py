"""Registered package resources are versioned independently of project files."""

import pytest
import test_context_builder

from harness.context.model import ContextBuildError
from harness.source_access import source_scope

harness = test_context_builder.harness


def test_schema_parser_and_manifest_use_same_registered_bytes():
    from harness.schema_resources import read_schema, schema_versions

    assert read_schema("decision.schema.json")["type"] == "object"
    assert schema_versions()["decision.schema.json"].startswith("sha256:")


def test_maintenance_event_schema_is_an_explicit_versioned_resource():
    from harness.schema_resources import read_schema, schema_versions

    name = "finding-proof-maintenance-event.schema.json"
    versions = schema_versions()
    assert name in versions, "maintenance event schema is absent from the explicit resource registry"
    assert versions[name].startswith("sha256:")
    assert read_schema(name)["$id"] == name


def test_architecture_schema_is_registered_with_exact_model_bounds():
    from harness.schema_resources import read_schema, schema_versions

    schema = read_schema("architecture.schema.json")
    assert schema["properties"]["modules"]["maxItems"] == 256
    assert schema["properties"]["ownership"]["maxItems"] == 1024
    assert schema_versions()["architecture.schema.json"].startswith("sha256:")


@pytest.mark.parametrize(
    "name",
    [
        "../task.schema.json",
        "/tmp/schema.json",
        "unknown.json",
        "schemas/task.schema.json",
    ],
)
def test_unknown_or_noncanonical_resource_is_rejected(name):
    from harness.schema_resources import read_schema

    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        read_schema(name)


def test_schema_bytes_observed_in_source_scope(tmp_path):
    from harness.schema_resources import read_schema, schema_versions

    expected = schema_versions()["decision.schema.json"]
    with source_scope(tmp_path, allowed=[]) as observed:
        read_schema("decision.schema.json")
    assert observed.resource_snapshot() == {"decision.schema.json": expected}


def test_resource_change_stales_old_context(harness, monkeypatch):
    from harness import schema_resources
    from harness.context.integrity import build_context, validate_context

    document = build_context(harness)
    original = schema_resources._resource_bytes

    def changed(name):
        data = original(name)
        return data + b"\n" if name == "decision.schema.json" else data

    monkeypatch.setattr(schema_resources, "_resource_bytes", changed)
    with pytest.raises(ContextBuildError, match="CONTEXT_STALE"):
        validate_context(harness, document)


def test_resource_change_before_scope_exit_is_stale(tmp_path, monkeypatch):
    from harness import schema_resources

    original = schema_resources._resource_bytes
    with (
        pytest.raises(ContextBuildError, match="CONTEXT_STALE"),
        source_scope(tmp_path, allowed=[]),
    ):
        schema_resources.read_schema("decision.schema.json")
        monkeypatch.setattr(
            schema_resources, "_resource_bytes", lambda name: original(name) + b"\n"
        )


def test_registered_resource_does_not_grant_neighbor_read_permission():
    from importlib import resources

    from harness.schema_resources import read_schema

    root = resources.files("harness")
    with (
        pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"),
        source_scope(root, allowed=[]),
    ):
        assert read_schema("decision.schema.json")["type"] == "object"
        (root / "decision.py").read_bytes()


def test_unknown_resource_error_cannot_be_swallowed(tmp_path):
    from harness.schema_resources import read_schema

    with (
        pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"),
        source_scope(tmp_path, allowed=[]),
    ):
        try:
            read_schema("unknown.json")
        except ContextBuildError:
            pass


def test_old_projection_document_requires_regeneration(harness):
    from harness.context.integrity import build_context, validate_context

    document = build_context(harness)
    document["generated_from"]["projection_version"] = 2
    with pytest.raises(ContextBuildError, match="CONTEXT_SCHEMA_INVALID"):
        validate_context(harness, document)


def test_resource_symlink_outside_schema_root_is_rejected(tmp_path, monkeypatch):
    from harness import schema_resources

    package = tmp_path / "package"
    schemas = package / "schemas"
    schemas.mkdir(parents=True)
    outside = tmp_path / "private.json"
    outside.write_text('{"type": "object"}')
    (schemas / "decision.schema.json").symlink_to(outside)
    monkeypatch.setattr(schema_resources.resources, "files", lambda name: package)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        schema_resources.read_schema("decision.schema.json")


def test_context_schema_registers_optional_architecture_and_history_projection_v6():
    from harness.schema_resources import read_schema

    schema = read_schema("context.schema.json")
    control = schema["properties"]["control"]
    assert "architecture" not in control["required"]
    assert control["properties"]["architecture"] == {
        "$ref": "#/definitions/architecture"
    }
    assert schema["properties"]["generated_from"]["properties"][
        "projection_version"
    ] == {"const": 6}
    assert "archive_references" in schema["properties"]["generated_from"]["required"]
    assert schema["definitions"]["reference"]["properties"]["storage"] == {
        "$ref": "#/definitions/storage_token"
    }


def test_architecture_p1_modules_are_installed_package_imports():
    from harness.architecture import (
        architecture_context_summary,
        load_architecture_document,
    )
    from harness.architecture_gate import assess_architecture
    from harness.architecture_store import load_architecture

    assert callable(load_architecture_document)
    assert callable(architecture_context_summary)
    assert callable(load_architecture)
    assert callable(assess_architecture)


def test_p2_modules_and_public_entrypoints_are_installed_package_imports():
    from harness.plan_automation import derive_auto_proof
    from harness.plan_markdown import sync_plan_markdown
    from harness.plan_reporting import gate_plan_preview

    assert callable(derive_auto_proof)
    assert callable(sync_plan_markdown)
    assert callable(gate_plan_preview)


def test_all_shipped_schemas_have_explicit_registry_entries():
    from importlib import resources

    from harness.schema_resources import SCHEMA_NAMES

    actual = {
        p.name
        for p in resources.files("harness").joinpath("schemas").iterdir()
        if p.name.endswith(".json")
    }
    assert actual == set(SCHEMA_NAMES)


def test_validate_resource_observes_source_scope_and_tracks_byte_changes(
    tmp_path, monkeypatch
):
    from jsonschema import ValidationError

    from harness import schema_resources

    expected = schema_resources.schema_versions()["gate.schema.json"]
    valid_gate = {
        "gate": {
            "requirements": {"must_verified": True, "uncovered_allowed": 0},
            "invariants": {"minor_verified": False},
            "verification": {"build": "required", "unit_test": "required", "integration_test": "optional"},
            "findings": {"critical_allowed": 0, "major_allowed": 0},
            "regression": {"confirmed_finding_without_test": 0},
            "convergence": {"max_iterations": 5},
        }
    }
    with source_scope(tmp_path, allowed=[]) as observed:
        schema_resources.validate_resource("gate.schema.json", valid_gate)
    assert observed.resource_snapshot() == {"gate.schema.json": expected}

    # Changing resource bytes bypasses cached validator cleanly.
    monkeypatch.setattr(
        schema_resources,
        "_resource_bytes",
        lambda name: b'{"type": "object", "required": ["missing_key"]}',
    )
    with pytest.raises(ValidationError):
        schema_resources.validate_resource("gate.schema.json", valid_gate)


def test_cli_lightweight_choices_stay_aligned_with_domain_constants():
    from harness import cli
    from harness.collect_evidence import VALID_TYPES
    from harness.context.escalation import REPORTED_TRIGGERS

    assert tuple(sorted(VALID_TYPES)) == cli._VALID_EVIDENCE_TYPES
    assert REPORTED_TRIGGERS == cli._REPORTED_TRIGGERS


def test_remaining_domain_validators_avoid_uncompiled_read_schema_validate():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "src" / "harness"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "validate(" in text and "read_schema(" in text:
            for lineno, line in enumerate(text.splitlines(), 1):
                if "validate(" in line and "read_schema(" in line:
                    offenders.append(f"{path.relative_to(root)}:{lineno}: {line.strip()}")
    assert offenders == []
