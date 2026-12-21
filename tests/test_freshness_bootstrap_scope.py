"""Bootstrap discovery is constrained before it can grant later read authority."""

# Keep expected source errors distinct from bootstrap scope exit.
# ruff: noqa: SIM117

import pytest
import test_context_builder

from harness.context import freshness
from harness.context.model import ContextBuildError

harness = test_context_builder.harness


def test_capture_parses_each_finding_once_per_phase(harness, monkeypatch):
    path = harness / 'findings/FND-001.yaml'
    path.parent.mkdir(exist_ok=True)
    content = 'id: FND-001\nlocation: {file: src/a.py}\nregression_test: {path: "tests/test_a.py::test_a"}\n'
    path.write_text(content)
    original = freshness.yaml.safe_load
    calls = []

    def record(data):
        if data == content:
            calls.append(data)
        return original(data)

    monkeypatch.setattr(freshness.yaml, 'safe_load', record)
    result = freshness.capture(harness)
    assert {'src/a.py', 'tests/test_a.py'} <= result['declared_files'].keys()
    assert len(calls) == 2  # independent bootstrap and version observations


@pytest.mark.parametrize('change', ['content', 'membership'])
def test_finding_changes_after_bootstrap_parse_are_stale(harness, monkeypatch, change):
    path = harness / 'findings/FND-001.yaml'
    path.parent.mkdir(exist_ok=True)
    content = 'id: FND-001\nlocation: {file: src/a.py}\n'
    path.write_text(content)
    original = freshness._protected_paths

    def mutate(root):
        if change == 'content':
            path.write_text(content.replace('src/a.py', 'src/b.py'))
        else:
            path.with_name('FND-002.yaml').write_text('id: FND-002\n')
        return original(root)

    monkeypatch.setattr(freshness, '_protected_paths', mutate)
    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        freshness.capture(harness)


def test_finding_edit_after_version_discovery_is_stale(harness, monkeypatch):
    path = harness / 'findings/FND-001.yaml'
    path.parent.mkdir(exist_ok=True)
    path.write_text('id: FND-001\nlocation: {file: src/a.py}\n')
    original = freshness._capture_versions

    def change_location(*args, **kwargs):
        path.write_text('id: FND-001\nlocation: {file: src/b.py}\n')
        return original(*args, **kwargs)

    monkeypatch.setattr(freshness, '_capture_versions', change_location)
    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        freshness.capture(harness)


def test_finding_maintenance_added_between_phases_is_stale(harness, monkeypatch):
    path = harness / 'findings/FND-001.yaml'
    path.parent.mkdir(exist_ok=True)
    path.write_text('id: FND-001\n')
    original = freshness._extract_maintenance_event_refs

    def add_maintenance(root, records):
        path.write_text('id: FND-001\nproof_maintenance: {}\n')
        return original(root, records)

    monkeypatch.setattr(freshness, '_extract_maintenance_event_refs', add_maintenance)
    with pytest.raises(ContextBuildError, match='CONTEXT_STALE'):
        freshness.capture(harness)


def test_bootstrap_rejects_new_undeclared_control_read(harness, monkeypatch):
    extra = harness / "extra-policy.yaml"
    extra.write_text("allow")
    original = freshness._declared_paths

    def read_extra(*args, **kwargs):
        extra.read_text()
        return original(*args, **kwargs)

    monkeypatch.setattr(freshness, "_declared_paths", read_extra)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        freshness.capture(harness)


def test_bootstrap_rejects_unknown_read_during_protected_path_discovery(
    harness, monkeypatch
):
    extra = harness / "extra-policy.yaml"
    extra.write_text("allow")
    original = freshness._protected_paths
    calls = 0

    def read_extra(*args, **kwargs):
        nonlocal calls
        calls += 1
        extra.read_text()
        return original(*args, **kwargs)

    monkeypatch.setattr(freshness, "_protected_paths", read_extra)
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        freshness.capture(harness)
    assert calls == 1


def test_bootstrap_allows_declared_missing_optional_files(harness):
    result = freshness.capture(harness)
    assert "impact.yaml" in result["files"]
    assert "observability.yaml" in result["files"]


def test_bootstrap_does_not_authorize_adjacent_control_file(harness):
    extra = harness / "extra-policy.yaml"
    extra.write_text("allow")
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        with freshness.bootstrap_scope(harness):
            extra.read_bytes()
