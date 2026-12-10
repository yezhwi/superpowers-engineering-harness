"""Installed-package resource contracts."""

from importlib import resources


def test_package_contains_runtime_resources_and_state_machine():
    from harness import state_machine

    assert state_machine.is_legal("CREATED", "SPECIFYING")
    root = resources.files("harness")
    for name in (
        "task.schema.json",
        "evidence.schema.json",
        "observability.schema.json",
        "context-profile.schema.json",
        "context.schema.json",
        "alignment-freeze.schema.json",
        "test-scope-baseline.schema.json",
        "test-scope-audit.schema.json",
        "test-scope-seal.schema.json",
        "test-scope-migration.schema.json",
        "impact-reconcile.schema.json",
        "decision.schema.json",
        "storage-layout.schema.json",
        "storage-operation.schema.json",
        "storage-history.schema.json",
        "storage-experiment.schema.json",
        "adversarial-finding.schema.json",
        "finding-proof-maintenance-event.schema.json",
    ):
        assert root.joinpath("schemas", name).is_file()
    for name in ("current-task.yaml", "gate.yaml", "observability.yaml"):
        assert root.joinpath("templates", name).is_file()


def test_package_exposes_terminal_proof_maintenance_modules_without_control_data():
    from harness import proof_history, proof_maintenance, publication_owned_directory

    assert callable(proof_maintenance.preview_terminal_proof)
    assert callable(proof_maintenance.apply_terminal_proof)
    assert callable(proof_maintenance.validate_terminal_proof)
    assert callable(proof_maintenance.maintenance_dependency_paths)
    assert callable(proof_history.validate_registered_history)
    assert callable(publication_owned_directory.prepare_owned_directory)
    assert not resources.files("harness").joinpath("proof-maintenance").exists()
