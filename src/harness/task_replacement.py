"""Atomic replacement-task workspace publication."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Literal
from uuid import uuid4

import yaml

from harness import source_access, transaction
from harness.diagnostics import emit_debug
from harness.publication_core import DIR_OPEN_FLAGS

_TASK_REPLACEMENT_SLOT = re.compile(r"^task-replacement-[0-9a-f]{32}$")
RETENTION_ADVISORY_SLOT_THRESHOLD = 10
RETENTION_ADVISORY_ENTRY_THRESHOLD = 50


def trusted_architecture_mode(
    harness_dir: Path, old_task: dict
) -> Literal["off", "required"]:
    """Resolve replacement policy from validated gate and same-task v2 seal."""
    from harness.quality_gate import validate_schema

    gate_path = harness_dir / "gate.yaml"
    try:
        gate = yaml.safe_load(source_access.read_text(gate_path))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("ARCHITECTURE_GATE_INVALID") from exc
    validate_schema(gate, "gate.schema.json", gate_path)
    mode = gate["gate"].get("architecture", {}).get("mode", "off")

    seal_path = harness_dir / "alignment-freeze.yaml"
    if not source_access.is_file(seal_path):
        return mode
    try:
        seal = yaml.safe_load(source_access.read_text(seal_path))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("ALIGNMENT_FREEZE_INVALID") from exc
    validate_schema(seal, "alignment-freeze.schema.json", seal_path)
    if seal["task_id"] != old_task.get("task", {}).get("id"):
        raise ValueError("ALIGNMENT_FREEZE_TASK_MISMATCH")
    return seal["architecture_mode"] if seal["version"] in {2, 3} else mode


def restore_architecture_mode(
    staged_harness_dir: Path, mode: Literal["off", "required"]
) -> None:
    """Restore trusted mode after replacement templates have been copied."""
    from harness.quality_gate import validate_schema

    gate_path = staged_harness_dir / "gate.yaml"
    gate = yaml.safe_load(source_access.read_text(gate_path))
    validate_schema(gate, "gate.schema.json", gate_path)
    gate["gate"]["architecture"] = {"mode": mode}
    transaction.atomic_write(
        gate_path, yaml.safe_dump(gate, sort_keys=False).encode("utf-8")
    )


# Names replacement still archives, resets, or must carry forward.
# Anything else, including probe trees, stays in the retained old root.
_ALLOWED_FILES = frozenset({
    "current-task.yaml",
    "requirements.yaml",
    "invariants.yaml",
    "impact.yaml",
    "observability.yaml",
    "gate.yaml",
    "config.yaml",
    "risk-boundaries.yaml",
    "plan.yaml",
    "plan-execution.yaml",
    "alignment.yaml",
    "alignment-freeze.yaml",
    "architecture.yaml",
    "telemetry.json",
    "test-scope-baseline.yaml",
    "test-scope-audit.yaml",
    "test-scope-seal.yaml",
})
_ALLOWED_DIRECTORIES = frozenset({
    "findings",
    "evidence",
    "decisions",
    "history",
    "interface-contracts",
    "context",
    "behavior-fixtures",
})


class TaskReplacementError(OSError):
    """Replacement could not stage a complete tree."""


def _selected_members(harness_dir: Path, *, new_task: bool) -> tuple[str, ...]:
    directories = set(_ALLOWED_DIRECTORIES)
    if new_task:
        directories.discard("behavior-fixtures")
    allowed = directories | _ALLOWED_FILES
    return tuple(sorted(name for name in os.listdir(harness_dir) if name in allowed))


def _reject_unsupported(path: Path, root: Path) -> None:
    """Fail closed on special nodes without reading or following them."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return
    if (
        stat.S_ISFIFO(info.st_mode)
        or stat.S_ISSOCK(info.st_mode)
        or stat.S_ISCHR(info.st_mode)
        or stat.S_ISBLK(info.st_mode)
    ):
        raise TaskReplacementError(
            f"TASK_REPLACEMENT_UNSUPPORTED_NODE: {path.relative_to(root).as_posix()}"
        )
    if not stat.S_ISDIR(info.st_mode):
        return
    for child in os.scandir(path):
        _reject_unsupported(Path(child.path), root)


def publish_bound_replacement(harness_dir, old, task_id, title, kind, head, architecture_mode, reason='') -> bool:
    """Dispatch owned layout only. Bound errors never fall back to legacy copying."""
    from .storage import inspect_layout
    root = Path(harness_dir).absolute()
    if inspect_layout(root.parent).mode != 'bound':
        return False
    from .storage.turnover import replace_bound_task
    replace_bound_task(root, old, task_id, title, kind, head, architecture_mode, reason)
    return True


def replacement_workspace(harness_dir: Path, *, new_task: bool = False) -> Path:
    """Stage the allowlisted tree. Task new leaves behavior fixtures behind.

    Fifo, socket, and device nodes inside the allowlist fail before publication.
    Excluded probe directories are not opened.
    """
    from .storage.layout import StorageError, require_layout_admission

    if require_layout_admission(harness_dir).mode == 'bound':
        raise StorageError('STORE_READER_UNSUPPORTED')
    parent = harness_dir.parent
    staged = Path(
        tempfile.mkdtemp(prefix=f".{harness_dir.name}.replacement-", dir=parent)
    )
    try:
        shutil.rmtree(staged)
        staged.mkdir()
        for name in _selected_members(harness_dir, new_task=new_task):
            source = harness_dir / name
            _reject_unsupported(source, harness_dir)
            destination = staged / name
            if stat.S_ISDIR(source.lstat().st_mode):
                shutil.copytree(source, destination)
            else:
                shutil.copy2(source, destination)
    except Exception:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged


def install_replacement_scope(staged: Path, archive: Path) -> None:
    """Archive old origin and seal actual template set before directory swap."""
    from ._scope_replay import SCOPE_FILES, new_scope_artifacts
    from .telemetry_lock import telemetry_lock

    for name in SCOPE_FILES:
        source = staged / name
        if source.is_symlink():
            raise OSError('TEST_SCOPE_AUDIT_INVALID')
        if source.exists():
            shutil.copy2(source, archive / name)
            source.unlink()
    artifacts = new_scope_artifacts(staged)
    with telemetry_lock(staged):
        transaction.publish(staged, transaction.stage(staged, artifacts),
                            replace_paths=frozenset(item.relative_path for item in artifacts), durable=True)


def publish_replacement(harness_dir: Path, staged: Path) -> None:
    """Swap complete Harness directory, restoring original if publish fails."""
    from .telemetry import preserve_usage_for_replacement
    from .telemetry_lock import telemetry_lock

    with telemetry_lock(harness_dir):
        preserve_usage_for_replacement(harness_dir, staged)
        _publish_replacement(harness_dir, staged)


def _write_stderr_line(message: str) -> None:
    """Write one diagnostic line strictly to sys.stderr; never leak to stdout or raise."""
    stream = sys.stderr
    if stream is None:
        return
    try:
        write = getattr(stream, "write", None)
        if callable(write):
            write(message + "\n")
    except (OSError, UnicodeError, ValueError, TypeError):
        pass


def _hoist_slots_from_previous(
    retained_fd: int, prev_fd: int, expected_dev: int
) -> list[str]:
    """Hoist nested task-replacement-<32hex> dirs from prev_fd/.publication-retained."""
    from . import publication_fs as fs

    try:
        nested_fd = os.open(".publication-retained", DIR_OPEN_FLAGS, dir_fd=prev_fd)
    except OSError:
        return []
    hoisted: list[str] = []
    remaining_other = False
    try:
        if os.fstat(nested_fd).st_dev != expected_dev:
            return []
        candidates: list[str] = []
        with os.scandir(nested_fd) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    remaining_other = True
                    continue
                if (
                    stat.S_ISDIR(info.st_mode)
                    and info.st_dev == expected_dev
                    and _TASK_REPLACEMENT_SLOT.fullmatch(entry.name)
                ):
                    candidates.append(entry.name)
                else:
                    remaining_other = True
        for name in sorted(candidates):
            try:
                fs.move_noreplace(nested_fd, name, retained_fd, name)
                hoisted.append(name)
            except OSError as exc:
                remaining_other = True
                emit_debug(
                    "task_replacement.flatten_skipped",
                    slot=name,
                    errno=exc.errno,
                    error_type=type(exc).__name__,
                )
        if hoisted:
            fs.sync_directory(nested_fd)
            fs.sync_directory(retained_fd)
    finally:
        os.close(nested_fd)
    if hoisted and not remaining_other:
        try:
            os.rmdir(".publication-retained", dir_fd=prev_fd)
            fs.sync_directory(prev_fd)
        except OSError:
            pass
    return hoisted


def _flatten_nested_retained(retained_fd: int, slot_name: str) -> None:
    """Iteratively hoist nested task-replacement slots to depth 1 via dir_fd."""
    expected_dev = os.fstat(retained_fd).st_dev
    pending = [slot_name]
    visited: set[str] = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        try:
            slot_fd = os.open(current, DIR_OPEN_FLAGS, dir_fd=retained_fd)
        except OSError:
            continue
        try:
            if os.fstat(slot_fd).st_dev != expected_dev:
                continue
            try:
                prev_fd = os.open("previous", DIR_OPEN_FLAGS, dir_fd=slot_fd)
            except OSError:
                continue
            try:
                if os.fstat(prev_fd).st_dev != expected_dev:
                    continue
                hoisted = _hoist_slots_from_previous(retained_fd, prev_fd, expected_dev)
            finally:
                os.close(prev_fd)
        finally:
            os.close(slot_fd)
        pending.extend(name for name in hoisted if name not in visited)


def _emit_retention_advisory(retained_fd: int) -> None:
    """Emit a non-blocking stderr advisory when retained entries exceed threshold."""
    total_entries = 0
    slot_count = 0
    with os.scandir(retained_fd) as entries:
        for entry in entries:
            total_entries += 1
            if _TASK_REPLACEMENT_SLOT.fullmatch(entry.name):
                slot_count += 1
    if (
        slot_count >= RETENTION_ADVISORY_SLOT_THRESHOLD
        or total_entries >= RETENTION_ADVISORY_ENTRY_THRESHOLD
    ):
        _write_stderr_line(
            f"RETENTION_ADVISORY: .publication-retained has {total_entries} entries "
            f"({slot_count} task-replacement slots); run 'harness retention prune' to preview cleanup"
        )


def _retain_replaced_harness(harness_dir: Path, backup: Path) -> None:
    """Move old tree intact into private retention; never copy/unlink originals."""
    from . import publication_fs as fs
    from .publication_journal import open_child_directory

    fds = []
    failed = False
    try:
        parent = fs.open_directory(harness_dir.parent)
        fds.append(parent)
        root = open_child_directory(parent, harness_dir.name)
        fds.append(root)
        retained = open_child_directory(root, '.publication-retained', create=True)
        fds.append(retained)
        identifier = f'task-replacement-{uuid4().hex}'
        os.mkdir(identifier, mode=0o700, dir_fd=retained)
        fs.sync_directory(retained)
        slot = open_child_directory(retained, identifier)
        fds.append(slot)
        fs.move_noreplace(parent, backup.name, slot, 'previous')
        fs.sync_directory(slot)
        fs.sync_directory(parent)
        # Post-commit flattening and advisories are subordinate to the completed move.
        try:
            _flatten_nested_retained(retained, identifier)
        except OSError as exc:
            emit_debug(
                "task_replacement.flatten_failed",
                slot=identifier,
                errno=exc.errno,
                error_type=type(exc).__name__,
            )
        _write_stderr_line(
            f'TASK_REPLACEMENT_RETAINED: .publication-retained/{identifier}/previous'
        )
        try:
            _emit_retention_advisory(retained)
        except OSError:
            pass
    except BaseException:
        failed = True
        raise
    finally:
        cleanup_error = None
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError as exc:
                if cleanup_error is None:
                    cleanup_error = exc
        if cleanup_error is not None and not failed:
            raise cleanup_error


def _publish_replacement(harness_dir: Path, staged: Path) -> None:
    backup = harness_dir.with_name(f".{harness_dir.name}.backup")
    if backup.exists() or backup.is_symlink():
        raise FileExistsError(f"replacement backup exists: {backup}")
    harness_dir.replace(backup)
    try:
        staged.replace(harness_dir)
    except BaseException:
        try:
            backup.replace(harness_dir)
        except OSError:
            pass  # Original remains at backup; preserve primary swap failure.
        raise
    _retain_replaced_harness(harness_dir, backup)
