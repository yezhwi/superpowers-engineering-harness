"""Freeze read authority for Context/Gate evaluation, not the whole repository."""

from contextlib import contextmanager
from pathlib import Path

from harness.source_access import source_scope


@contextmanager
def context_read_scope(harness_dir: Path, versions: dict):
    # Load implementation before freezing canonical data authority. Self-hosted
    # Python imports must not become undeclared control-source reads.
    from harness import (  # noqa: F401
        _scope_replay,
        finding_closure,
        plan_surface_publication,
        proof_history,
        proof_maintenance,
        source_access,
    )
    from harness.storage.layout import observation_paths

    from .model import ContextBuildError

    root = harness_dir.absolute().parent
    allowed = set()
    for name in versions["files"]:
        candidate = harness_dir / name
        if name.startswith("proof-maintenance/") and (
            source_access.is_symlink(harness_dir / "proof-maintenance")
            or source_access.is_symlink(candidate)
        ):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"symlink maintenance event: {name}"
            )
        allowed.add(candidate)
    allowed.update(observation_paths(harness_dir))
    allowed.update((root, harness_dir))
    from harness.storage.archive import dependency_paths

    allowed.update(dependency_paths(root, versions.get("archive_references", {})))
    allowed.update(
        {harness_dir / name for name in ("alignment.yaml", "alignment-freeze.yaml")}
    )
    allowed.update(root / name for name in versions["declared_files"])
    rules = [
        (harness_dir / directory, pattern)
        for directory, pattern in (
            ("evidence", "*.json"),
            ("findings", "*.yaml"),
            ("decisions", "DEC-*.yaml"),
            ("interface-contracts", "INT-*.yaml"),
        )
    ]
    with source_scope(
        root,
        allowed=allowed,
        member_rules=rules,
        resource_versions=versions["schema_resources"],
        absolute_only=True,
    ) as observed:
        yield observed
