"""Shared control-plane hub delegators and output/admission primitives.

Every monkeypatchable control-plane hook resolves dynamically against
:mod:`harness.controlplane` at call time so ``monkeypatch.setattr(controlplane, ...)``
intercepts extracted domain command modules identically to in-module definitions.
"""

from __future__ import annotations

import builtins
import os
import sys
from contextlib import suppress
from functools import partial, wraps
from pathlib import Path

import yaml
from jsonschema import ValidationError

from harness import evidence_validator, quality_gate, state_machine, workspace
from harness.templates import TemplateNotFoundError

DEFAULT_HARNESS_DIR_NAME = ".harness"


class HarnessStateError(Exception):
    """Invalid harness state (maps to exit code 2)."""


EXPECTED_COMMAND_ERRORS = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    RecursionError,
    yaml.YAMLError,
    ValidationError,
    HarnessStateError,
    evidence_validator.EvidenceValidationError,
    quality_gate.InvalidHarnessState,
    state_machine.InvalidTransition,
    TemplateNotFoundError,
    workspace.WorkspaceError,
)


def _cp():
    from harness import controlplane

    return controlplane


def cp_print(*args, **kwargs) -> None:
    printer = getattr(_cp(), "print", builtins.print)
    printer(*args, **kwargs)


def cp_harness_root() -> Path:
    return _cp().harness_root()


def cp_load_task(harness_dir: Path) -> dict:
    return _cp().load_task(harness_dir)


def cp_validate_task(harness_dir: Path, task: dict) -> None:
    _cp().quality_gate.validate_schema(task, "task.schema.json", harness_dir / "current-task.yaml")


def cp_load_validated_task(harness_dir: Path) -> dict:
    task = cp_load_task(harness_dir)
    cp_validate_task(harness_dir, task)
    return task


def cp_save_task(
    harness_dir: Path, task: dict, *, tolerate_post_commit_telemetry: bool = False
) -> None:
    _cp().save_task(
        harness_dir,
        task,
        tolerate_post_commit_telemetry=tolerate_post_commit_telemetry,
    )


def cp_findings(harness_dir: Path) -> list:
    return _cp()._findings(harness_dir)


def cp_impact():
    return _cp()._impact()


def cp_publication_admission(root: Path):
    return _cp().publication_admission(root)


def cp_templates_dir() -> Path:
    return _cp().templates_dir()


def cp_replacement_workspace(harness_dir: Path, *, new_task: bool = False) -> Path:
    return _cp().replacement_workspace(harness_dir, new_task=new_task)


def silence_broken_pipe(stream) -> None:
    # A failed buffered flush can otherwise change process exit to 120 at shutdown.
    with suppress(OSError, ValueError, AttributeError):
        descriptor = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(descriptor, stream.fileno())
        finally:
            os.close(descriptor)


def post_commit_warning(message: str) -> None:
    try:
        cp_print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError) as exc:
        if isinstance(exc, BrokenPipeError):
            _cp()._silence_broken_pipe(sys.stderr)


def committed_print(*args, **kwargs) -> None:
    """Output failure cannot undo a durable task decision."""
    kwargs.setdefault("flush", True)
    try:
        cp_print(*args, **kwargs)
    except (OSError, ValueError) as exc:
        if isinstance(exc, BrokenPipeError):
            _cp()._silence_broken_pipe(kwargs.get("file") or sys.stdout)
        _cp()._post_commit_warning(
            "COMMAND_OUTPUT_FAILED: task committed; inspect persisted state"
        )


def publication_entry(command=None, *, committed_success: bool = False):
    """Admit before task facts and retain lock through consequential command."""
    if command is None:
        return partial(publication_entry, committed_success=committed_success)

    @wraps(command)
    def admitted(*args, **kwargs):
        cp = _cp()
        completed = False
        try:
            with cp_publication_admission(cp_harness_root()):
                result = command(*args, **kwargs)
                completed = True
            return result
        except cp.PublicationAdmissionError as exc:
            if completed and committed_success and result == 0:
                cp._post_commit_warning("PUBLICATION_LOCK_TEARDOWN_FAILED: task committed")
                return result
            cp_print(str(exc), file=sys.stderr)
            return 2
        except OSError:
            if not completed:
                raise  # Do not relabel or swallow command-body I/O.
            if committed_success and result == 0:
                cp._post_commit_warning("PUBLICATION_LOCK_TEARDOWN_FAILED: task committed")
                return result
            cp_print(
                "PUBLICATION_LOCK_TEARDOWN_FAILED: command completed; inspect persisted state",
                file=sys.stderr,
            )
            return 2

    return admitted


def task_identity_available(
    harness_dir, task_id, task, *, migration: bool = False, legacy_repair: bool = False
) -> bool:
    from harness.task_identity import TaskIdentityError, require_available

    try:
        require_available(
            harness_dir,
            task_id,
            task,
            migration=migration,
            legacy_repair=legacy_repair,
        )
    except TaskIdentityError as exc:
        cp_print(str(exc), file=sys.stderr)
        return False
    return True


def print_next_step(code: str, *, stream) -> None:
    """Print one non-executing remediation hint when code is known."""
    from harness.remediation import explain

    if remediation := explain(code):
        cp_print(f"Next: {remediation.next_step}", file=stream)
