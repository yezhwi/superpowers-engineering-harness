"""Explicit Harness schema resources, separate from project control inputs."""

import hashlib
import json
from functools import lru_cache
from importlib import resources
from pathlib import Path

SCHEMA_NAMES = (
    "adversarial-finding.schema.json",
    "alignment.schema.json",
    "alignment-finding.schema.json",
    "alignment-freeze.schema.json",
    "architecture.schema.json",
    "complexity-finding.schema.json",
    "context.schema.json",
    "context-profile.schema.json",
    "decision.schema.json",
    "diagnosability-finding.schema.json",
    "diagnosability-proposal.schema.json",
    "diagnosability-review-evidence.schema.json",
    "diagnosability-review.schema.json",
    "evidence.schema.json",
    "finding-proof-maintenance-event.schema.json",
    "gate.schema.json",
    "impact-reconcile.schema.json",
    "interface-contract.schema.json",
    "interface-finding.schema.json",
    "invariant.schema.json",
    "minimal-implementation.schema.json",
    "observability.schema.json",
    "plan-execution.schema.json",
    "plan.schema.json",
    "requirement.schema.json",
    "storage-experiment.schema.json",
    "storage-history.schema.json",
    "storage-layout.schema.json",
    "storage-operation.schema.json",
    "task.schema.json",
    "test-scope-audit.schema.json",
    "test-scope-baseline.schema.json",
    "test-scope-migration.schema.json",
    "test-scope-seal.schema.json",
)


def _resource_bytes(name: str) -> bytes:
    from harness import source_access
    from harness.context.model import ContextBuildError

    if name not in SCHEMA_NAMES:
        source_access.reject_resource()
    root = resources.files("harness").joinpath("schemas")
    resource = root.joinpath(name)
    if isinstance(resource, Path):
        if not resource.resolve().is_relative_to(root.resolve()):
            source_access.reject_resource()
        with source_access._package_open(resource):
            return resource.read_bytes()
    # Traversable supports packaged archives; no whole-directory I/O exemption.
    try:
        return resource.read_bytes()
    except OSError as exc:
        raise ContextBuildError(
            "CONTEXT_SCHEMA_INVALID", "schema resource unavailable"
        ) from exc


def read_schema(name: str) -> dict:
    from harness import source_access

    source_access.require_resource_authority(name)
    content = _resource_bytes(name)
    source_access.observe_resource(name, content)
    return json.loads(content)


@lru_cache(maxsize=128)
def _compiled_validator(
    content: bytes,
    definition: str | None = None,
    property_name: str | None = None,
):
    from jsonschema.validators import validator_for

    schema = json.loads(content)
    if definition is not None:
        schema = {
            "$schema": schema["$schema"],
            "$ref": f"#/definitions/{definition}",
            "definitions": schema["definitions"],
        }
    elif property_name is not None:
        subschema = dict(schema["properties"][property_name])
        if "$schema" in schema and "$schema" not in subschema:
            subschema["$schema"] = schema["$schema"]
        if "definitions" in schema and "definitions" not in subschema:
            subschema["definitions"] = schema["definitions"]
        schema = subschema
    validator_cls = validator_for(schema)
    validator_cls.check_schema(schema)
    return validator_cls(schema)


def validate_resource(
    name: str,
    document: object,
    *,
    definition: str | None = None,
    property_name: str | None = None,
) -> None:
    """Validate against a registered schema without re-checking the metaschema."""
    from harness import source_access

    source_access.require_resource_authority(name)
    content = _resource_bytes(name)
    source_access.observe_resource(name, content)
    _compiled_validator(content, definition, property_name).validate(document)


@lru_cache(maxsize=128)
def _sha256_digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def schema_versions(*, exclude: frozenset[str] = frozenset()) -> dict[str, str]:
    return {
        name: _sha256_digest(_resource_bytes(name))
        for name in sorted(set(SCHEMA_NAMES) - exclude)
    }
