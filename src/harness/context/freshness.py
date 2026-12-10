"""Version the finite Context/Gate source set separately from product evidence."""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import yaml

from harness import impact as impact_domain
from harness import source_access
from harness.schema_resources import schema_versions
from harness.source_access import source_scope
from harness.workspace import WorkspaceError, snapshot

from .model import ContextBuildError
from .source import ARTIFACT_PATTERNS
from .telemetry import instrument

PROJECTION_VERSION = 6
ROOT_FILES = (
    "current-task.yaml",
    "requirements.yaml",
    "invariants.yaml",
    "impact.yaml",
    "test-scope-baseline.yaml",
    "test-scope-audit.yaml",
    "test-scope-seal.yaml",
    "gate.yaml",
    "risk-boundaries.yaml",
    "observability.yaml",
    "config.yaml",
    "storage-binding.yaml",
    "context/expansions.yaml",
    "decisions/index.yaml",
)
ARTIFACT_DIRS = tuple(ARTIFACT_PATTERNS)


def digest(value) -> str:
    return (
        "sha256:"
        + hashlib.sha256(
            json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode()
        ).hexdigest()
    )


def contained_path(root: Path, ref: str) -> Path:
    path = Path(ref)
    if path.is_absolute() or ".." in path.parts or not ref:
        raise ContextBuildError("CONTEXT_REFERENCE_BROKEN", "noncanonical reference")
    candidate = root / path
    try:
        if not candidate.resolve().is_relative_to(root.resolve()):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"outside repository: {ref}"
            )
    except (OSError, RuntimeError) as exc:
        raise ContextBuildError(
            "CONTEXT_REFERENCE_BROKEN", "unresolvable reference"
        ) from exc
    return candidate


def file_version(path: Path) -> str | None:
    if path.is_symlink() and not path.exists():
        raise ContextBuildError(
            "CONTEXT_REFERENCE_BROKEN", f"dangling source: {path.name}"
        )
    if not path.exists():
        return None
    if path.is_dir():
        return digest({"directory": path.name})
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _declared_paths(harness_dir: Path) -> set[str]:
    """Explicit paths only: no glob expansion or repository enumeration."""
    result = set()
    for name in ("current-task.yaml", "impact.yaml", "observability.yaml"):
        path = harness_dir / name
        if not path.exists():
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            continue  # canonical loader reports the schema error
        containers = []
        if name == "current-task.yaml":
            containers = [
                (document.get("scope"), ("owned_paths", "protected_user_paths"))
            ]
        elif name == "impact.yaml":
            impact = document.get("impact")
            if isinstance(impact, dict):
                result.update(impact_domain.contract_paths(impact))
            containers = [(impact, ("changed", "direct_dependents", "required_tests"))]
        else:
            containers = [(document.get("applicability"), ("inspected_paths",))]
        for container, keys in containers:
            if not isinstance(container, dict):
                continue
            for key in keys:
                values = container.get(key, [])
                if isinstance(values, list):
                    result.update(
                        value.split("::", 1)[0]
                        for value in values
                        if isinstance(value, str)
                    )
    for name, key in (
        ("requirements.yaml", "requirements"),
        ("invariants.yaml", "invariants"),
    ):
        path = harness_dir / name
        if not path.exists():
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        records = document.get(key, []) if isinstance(document, dict) else []
        if not isinstance(records, list):
            continue
        for record in records:
            plan = record.get("test_plan") if isinstance(record, dict) else None
            if not isinstance(plan, dict) or not isinstance(plan.get("cases"), list):
                continue
            for case in plan["cases"]:
                tests = case.get("tests", []) if isinstance(case, dict) else []
                if isinstance(tests, list):
                    result.update(
                        test.split("::", 1)[0]
                        for test in tests
                        if isinstance(test, str)
                    )
    findings = harness_dir / "findings"
    if findings.is_dir():
        for path in sorted(findings.glob("*.yaml")):
            record = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                continue
            for section, key in (("regression_test", "path"), ("location", "file")):
                value = record.get(section)
                if isinstance(value, dict) and isinstance(value.get(key), str):
                    result.add(value[key].split("::", 1)[0])
    result.update(_current_task_decision_scope_paths(harness_dir))
    return result


def _current_task_decision_scope_paths(harness_dir: Path) -> set[str]:
    """Declared paths from current-task decision bodies only, never historical YAML."""
    from harness import decision

    task_path = harness_dir / "current-task.yaml"
    if not task_path.exists():
        return set()
    document = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    task_id = (document or {}).get("task", {}).get("id") if isinstance(document, dict) else None
    if not task_id:
        return set()
    try:
        index = decision.load_decision_index(harness_dir)
    except decision.DecisionError:
        return set()
    declared: set[str] = set()
    for meta in index:
        if meta.get("task_id") != task_id:
            continue
        try:
            record = decision.load_decision(harness_dir, meta["id"])
        except decision.DecisionError:
            continue
        scope = record.get("scope", [])
        if isinstance(scope, list):
            declared.update(name for name in scope if isinstance(name, str))
        if (record['task_id'] == task_id and record['status'] == 'ACCEPTED'
                and record['superseded_by'] is None):
            selected = record.get('selected') or {}
            option = next((item for item in record['options'] if item['id'] == selected.get('option')), {})
            if option.get('test_scope_authorization', {}).get('operation') in {'RETIRE', 'REBIND'}:
                # Scope replay checks all Plan links, even when Plan execution is disabled.
                # Enroll before first reconciliation too, so publication keeps one source set.
                declared.add(f'{harness_dir.name}/plan.yaml')
    return declared


def _plan_source_names(harness_dir: Path) -> tuple[str, ...]:
    """Select plan roots only for effectively enabled STANDARD/STRICT tasks."""
    from harness.plan_reconciliation import effective_plan_reconciliation

    path = harness_dir / "current-task.yaml"
    if not source_access.is_file(path):
        return ()
    task = yaml.safe_load(source_access.read_text(path))
    if not isinstance(task, dict) or not effective_plan_reconciliation(task)["enabled"]:
        return ()
    return ("plan.yaml", "plan-execution.yaml")


def _architecture_source_names(harness_dir: Path) -> tuple[str, ...]:
    """Select canonical Architecture only for applicable required Context."""
    task_path = harness_dir / "current-task.yaml"
    gate_path = harness_dir / "gate.yaml"
    if not source_access.is_file(task_path) or not source_access.is_file(gate_path):
        return ()
    task = yaml.safe_load(source_access.read_text(task_path))
    gate = yaml.safe_load(source_access.read_text(gate_path))
    if not isinstance(task, dict) or not isinstance(gate, dict):
        return ()
    risk = task.get("risk")
    gate_config = gate.get("gate")
    if not isinstance(risk, dict) or not isinstance(gate_config, dict):
        return ()
    architecture = gate_config.get("architecture") or {}
    if not isinstance(architecture, dict):
        return ()
    if risk.get("profile") == "FAST" or risk.get("level") == "Q1":
        return ()
    return ("architecture.yaml",) if architecture.get("mode", "off") == "required" else ()


def _protected_paths(harness_dir: Path) -> set[str]:
    """FAST reads these as literal filenames, not scope globs/test selectors."""
    path = harness_dir / "current-task.yaml"
    if not source_access.exists(path):
        return set()  # canonical loader reports missing/invalid task data
    value = yaml.safe_load(source_access.read_text(path))
    for field in ("risk", "user_changes", "paths"):
        value = value.get(field) if isinstance(value, dict) else None
    if not isinstance(value, list):
        return set()
    return {name for name in value if isinstance(name, str)}


def _maintenance_finding_records(harness_dir: Path) -> list[dict]:
    """Read raw Finding records carrying proof_maintenance without dir scans or imports."""
    findings_dir = harness_dir / "findings"
    if not source_access.exists(findings_dir) or not source_access.is_dir(findings_dir):
        return []
    records = []
    for path in source_access.members(findings_dir, "*.yaml"):
        record = yaml.safe_load(source_access.read_text(path))
        if isinstance(record, dict) and "proof_maintenance" in record:
            records.append(record)
    return records


def _extract_maintenance_event_refs(
    harness_dir: Path, records: list[dict]
) -> tuple[str, ...]:
    """Resolve exact canonical proof-maintenance/<32hex>.json refs from records."""
    if not records:
        return ()
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import maintenance_dependency_paths

    root = harness_dir.absolute()
    try:
        paths = maintenance_dependency_paths(root, records)
    except ProofHistoryError as exc:
        raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
    return tuple(path.relative_to(root).as_posix() for path in paths)


@contextmanager
def bootstrap_scope(harness_dir: Path):
    """Discover declarations from finite canonical roots before later reads.

    This scope deliberately excludes arbitrary adjacent control files. Artifact
    member rules authorize only canonical immediate members used by discovery.
    """
    root = harness_dir.absolute().parent
    allowed = [
        harness_dir / name
        for name in (*ROOT_FILES, "alignment.yaml", "alignment-freeze.yaml")
    ]
    from harness.storage.layout import observation_paths

    allowed.extend(observation_paths(harness_dir))
    allowed.extend((root, harness_dir))
    allowed.extend(harness_dir / directory for directory in ARTIFACT_DIRS)
    rules = [
        (harness_dir / directory, "*.yaml") for directory in ("decisions", "findings")
    ]
    with source_scope(root, allowed=allowed, member_rules=rules) as observed:
        yield observed


@contextmanager
def version_scope(
    harness_dir: Path,
    discovered: set[str],
    protected: set[str],
    plan_sources: tuple[str, ...],
    architecture_sources: tuple[str, ...],
    archive_references: dict | None = None,
    maintenance_events: tuple[str, ...] = (),
):
    """Freeze known control members before bytes/version collection."""
    root = harness_dir.absolute().parent
    allowed = [
        harness_dir / name
        for name in (
            *ROOT_FILES,
            *plan_sources,
            *architecture_sources,
            "alignment.yaml",
            "alignment-freeze.yaml",
        )
    ]
    from harness.storage.layout import observation_paths

    allowed.extend(observation_paths(harness_dir))
    allowed.extend((root, harness_dir))
    for directory, pattern in ARTIFACT_PATTERNS.items():
        path = harness_dir / directory
        allowed.append(path)
        if path.is_dir():
            allowed.extend(path.glob(pattern))
    for name in discovered:
        if not any(char in name for char in "*?["):
            allowed.append(contained_path(root, name))
    # FAST protected paths are literal filenames, including `*`/`::`.
    allowed.extend(contained_path(root, name) for name in protected)
    from harness.storage.archive import dependency_paths

    allowed.extend(dependency_paths(root, archive_references or {}))
    if maintenance_events and source_access.is_symlink(harness_dir / "proof-maintenance"):
        raise ContextBuildError(
            "CONTEXT_REFERENCE_BROKEN", "symlink proof-maintenance directory"
        )
    for ref in maintenance_events:
        candidate = contained_path(root, f"{harness_dir.name}/{ref}")
        if source_access.is_symlink(candidate):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"symlink maintenance event: {ref}"
            )
        allowed.append(candidate)
    with source_scope(root, allowed=allowed) as observed:
        yield observed


@instrument('capture')
def capture(harness_dir: Path, *, workspace=None) -> dict:
    from harness.storage.layout import StorageSession, require_layout_admission
    from harness.telemetry_lock import telemetry_lock

    # Capture is an internal reader, also used by the ordinary publisher's
    # owner-held validation callback while its own v2 journal remains active.
    # Entry points perform ordinary admission; never relax store coordination.
    with telemetry_lock(harness_dir):
        root = harness_dir.absolute()
        session = StorageSession(root.parent, root, require_layout_admission(root))
        return _capture_admitted(harness_dir, session, workspace=workspace)


def _capture_admitted(harness_dir, session, *, workspace=None):
    """No derived outputs, staging, unselected history or telemetry enter control hash.

    This registry covers current Gate's canonical file reads. Changes to Gate's
    input surface must extend ROOT_FILES/ARTIFACT_DIRS and its regression tests.
    Canonical direct artifact members (including raw evidence) bind collection membership.
    """
    root = harness_dir.absolute().parent
    # Discovery cannot use a dynamic declaration to authorize its own input.
    # The second phase below versions discovered paths after containment checks.
    with bootstrap_scope(harness_dir):
        discovered = _declared_paths(harness_dir)
        protected = _protected_paths(harness_dir)
        plan_sources = _plan_source_names(harness_dir)
        architecture_sources = _architecture_source_names(harness_dir)
        maintenance_findings = _maintenance_finding_records(harness_dir)
        from harness.storage.archive import impact_archive_declarations

        impact_path = harness_dir / "impact.yaml"
        impact_document = yaml.safe_load(source_access.read_text(impact_path)) if source_access.exists(impact_path) else {}
        declarations = impact_archive_declarations(
            (impact_document or {}).get("impact", {}), bound=session.layout.mode == "bound")
    # Resolve maintenance refs outside bootstrap_scope so cold-process owner imports
    # never occur inside source_scope and non-maintenance repos avoid loading it.
    maintenance_events = _extract_maintenance_event_refs(
        harness_dir, maintenance_findings
    )
    from harness.storage.archive import project_dependencies

    archive_references = project_dependencies(session, declarations)
    try:
        with version_scope(
            harness_dir,
            discovered,
            protected,
            plan_sources,
            architecture_sources,
            archive_references,
            maintenance_events=maintenance_events,
        ):
            if _architecture_source_names(harness_dir) != architecture_sources:
                raise ContextBuildError(
                    "CONTEXT_STALE", "Architecture mode changed during capture"
                )
            current_maintenance_findings = _maintenance_finding_records(harness_dir)
            if bool(current_maintenance_findings) != bool(maintenance_findings) or (
                maintenance_findings
                and _extract_maintenance_event_refs(
                    harness_dir, current_maintenance_findings
                )
                != maintenance_events
            ):
                raise ContextBuildError(
                    "CONTEXT_STALE", "Maintenance event references changed during capture"
                )
            return _capture_versions(
                harness_dir,
                root,
                discovered,
                protected,
                plan_sources,
                architecture_sources,
                archive_references=archive_references,
                maintenance_events=maintenance_events,
                workspace=workspace,
            )
    except (OSError, ValueError, yaml.YAMLError, WorkspaceError) as exc:
        if isinstance(exc, ContextBuildError):
            raise
        raise ContextBuildError(
            "INVALID_HARNESS_STATE", "cannot version context sources"
        ) from exc


def _capture_versions(
    harness_dir: Path,
    root: Path,
    discovered: set[str],
    protected: set[str],
    plan_sources: tuple[str, ...],
    architecture_sources: tuple[str, ...],
    archive_references: dict,
    maintenance_events: tuple[str, ...] = (),
    workspace=None,
) -> dict:
    files = {}
    try:
        alignment_files = tuple(
            name
            for name in ("alignment.yaml", "alignment-freeze.yaml")
            if source_access.exists(harness_dir / name)
        )
        root_files = (
            ROOT_FILES + plan_sources + architecture_sources + alignment_files
        )
        for name in root_files:
            path = contained_path(root, f"{harness_dir.name}/{name}")
            files[name] = file_version(path)
        for directory in ARTIFACT_DIRS:
            path = contained_path(root, f"{harness_dir.name}/{directory}")
            if path.exists() and not path.is_dir():
                raise ContextBuildError(
                    "CONTEXT_SCHEMA_INVALID", f"not a directory: {directory}"
                )
            files[directory + "/"] = file_version(path)
            if path.exists():
                for member in source_access.members(path, ARTIFACT_PATTERNS[directory]):
                    relative = member.relative_to(harness_dir.absolute()).as_posix()
                    checked = contained_path(root, f"{harness_dir.name}/{relative}")
                    if directory == "decisions":
                        files[relative] = digest({"member": member.name})
                    else:
                        files[relative] = file_version(checked)
        for ref in maintenance_events:
            checked = contained_path(root, f"{harness_dir.name}/{ref}")
            try:
                snap = source_access.read_regular_snapshot_beneath(
                    checked, harness_dir.absolute(), max_bytes=4 * 1024 * 1024
                )
            except FileNotFoundError:
                files[ref] = None
            except source_access.RegularFileTooLargeError as exc:
                raise ContextBuildError(
                    "CONTEXT_SCHEMA_INVALID", f"oversized maintenance event: {ref}"
                ) from exc
            except (OSError, ValueError) as exc:
                raise ContextBuildError(
                    "CONTEXT_REFERENCE_BROKEN", f"invalid maintenance event: {ref}"
                ) from exc
            else:
                files[ref] = "sha256:" + hashlib.sha256(snap.content).hexdigest()
        declared = {}
        # Scope globs do not authorize scans. FAST protected paths, however,
        # name literal files even when their filenames contain glob characters.
        declared_paths = {
            name
            for name in _declared_paths(harness_dir)
            if not any(char in name for char in "*?[")
        } | protected
        for name in sorted(declared_paths | discovered):
            declared[name] = file_version(contained_path(root, name))
        current = workspace if workspace is not None else snapshot(root)
        resource_versions = schema_versions(
            exclude=(
                frozenset()
                if architecture_sources
                else frozenset({"architecture.schema.json"})
            )
        )
    except (OSError, ValueError, yaml.YAMLError, WorkspaceError) as exc:
        if isinstance(exc, ContextBuildError):
            raise
        raise ContextBuildError(
            "INVALID_HARNESS_STATE", "cannot version context sources"
        ) from exc
    return {
        "projection_version": PROJECTION_VERSION,
        "schema_resources": resource_versions,
        "files": files,
        "declared_files": declared,
        "archive_references": archive_references,
        "workspace_hash": current.fingerprint,
        "head": current.head,
        "control_plane_hash": digest(files),
        "plan_hash": files.get("plan.yaml"),
        "plan_execution_hash": files.get("plan-execution.yaml"),
        **{
            f"{key}_hash": digest(
                {
                    name: version
                    for name, version in files.items()
                    if name == filename or name.startswith(filename + "/")
                }
            )
            for key, filename in (
                ("task", "current-task.yaml"),
                ("requirements", "requirements.yaml"),
                ("invariants", "invariants.yaml"),
                ("impact", "impact.yaml"),
                ("findings", "findings"),
                ("decisions", "decisions"),
                ("evidence", "evidence"),
            )
        },
    }


def require_fresh(previous: dict, current: dict) -> None:
    if previous != current:
        raise ContextBuildError(
            "CONTEXT_STALE", "authoritative Context sources changed"
        )
