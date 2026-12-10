#!/usr/bin/env python3
"""harness_status.py -- unified persisted-state view.

Reads <harness-dir>/current-task.yaml and prints status.

Exit codes:
  0 = state valid and consistent
  1 = usage error
  2 = INVALID_HARNESS_STATE (missing file, unknown state,
      or DONE without gate PASS)
"""

import argparse
import os
import stat
import sys
from pathlib import Path

import yaml

from .evidence_validator import EvidenceStatus, project_evidence
from .state_machine import STATES, is_legal
from .transaction_recovery import PublicationAdmissionError, publication_admission
from .workspace import WorkspaceError, snapshot

TEMPLATE_DEFAULTS = {
    "task": {"id": "UNKNOWN", "title": ""},
    "state": None,
    "iteration": 0,
    "max_iterations": 5,
    "verification": {},
    "findings": {},
    "gate": {"status": "unknown", "blocked_by": []},
}


def _load(harness_dir: Path):
    path = harness_dir / "current-task.yaml"
    if not path.exists():
        print(f"INVALID_HARNESS_STATE: missing {path}", file=sys.stderr)
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (UnicodeError, yaml.YAMLError) as exc:
        print(f"INVALID_HARNESS_STATE: bad YAML: {exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict):
        print(
            f"INVALID_HARNESS_STATE: {path} is not a mapping",
            file=sys.stderr,
        )
        return None
    for key, default in TEMPLATE_DEFAULTS.items():
        data.setdefault(key, {} if isinstance(default, dict) else default)
        if isinstance(default, dict):
            for k, v in default.items():
                data[key].setdefault(k, v)
    return data


def _validate(data, harness_dir: Path, view=None) -> bool:
    state = data.get("state")
    if state not in STATES:
        print(f"INVALID_HARNESS_STATE: unknown state {state!r}", file=sys.stderr)
        return False
    # LAW 1: no DONE without quality gate PASS. Only legal entry to DONE
    # is CONVERGED -> DONE; a persisted DONE must show gate PASS.
    if state == "DONE":
        if data["gate"].get("status") != "PASS":
            print(
                "INVALID_HARNESS_STATE: DONE without gate PASS "
                "(only CONVERGED -> DONE is legal)",
                file=sys.stderr,
            )
            return False
        if not (harness_dir / "gate.yaml").is_file():
            return True
        _workspace, assessment, error = view
        if error is not None or assessment is None:
            print(f"INVALID_HARNESS_STATE: DONE gate invalid: {error}", file=sys.stderr)
            return False
        if assessment.status != "PASS":
            print(
                "INVALID_HARNESS_STATE: DONE without current gate PASS",
                file=sys.stderr,
            )
            return False
    prev = data.get("previous_state")
    if prev is not None:
        if prev not in STATES:
            print(
                f"INVALID_HARNESS_STATE: unknown previous_state {prev!r}",
                file=sys.stderr,
            )
            return False
        if not is_legal(prev, state):
            print(
                f"INVALID_HARNESS_STATE: {prev} -> {state} is illegal", file=sys.stderr
            )
            return False
    return True


def _current_view(harness_dir: Path):
    """One workspace walk and one Gate admission for this status render."""
    from .evidence_validator import EvidenceValidationError
    from .quality_gate import AlignmentRepairRequired, InvalidHarnessState, assess_gate

    workspace = None
    try:
        workspace = snapshot()
    except WorkspaceError:
        workspace = None
    try:
        assessment = assess_gate(
            harness_dir,
            allow_preflight=True,
            workspace=workspace,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        yaml.YAMLError,
        WorkspaceError,
        AlignmentRepairRequired,
        EvidenceValidationError,
        InvalidHarnessState,
    ) as exc:
        return workspace, None, exc
    return workspace, assessment, None


def _evidence_rows(harness_dir: Path, workspace):
    """Read-only current Evidence projection; never write task or gate state."""
    evidence_dir = harness_dir / "evidence"
    if not evidence_dir.is_dir() or workspace is None:
        return []
    rows = []
    for path in sorted(evidence_dir.glob("*.json")):
        projection = project_evidence(
            path,
            current_head=workspace.head,
            current_workspace=workspace.fingerprint,
            expected_success=True,
        )
        record = projection.record or {}
        rows.append((record.get("type", path.stem), projection, record, path))
    return rows


_SUMMARY_TYPES = ("build", "unit_test", "integration_test")
_SUMMARY_LABELS = {
    "build": "Build",
    "unit_test": "Unit Tests",
    "integration_test": "Integration",
}


def _summary_status(projection) -> str:
    if projection.status is EvidenceStatus.FRESH:
        return "passed"
    if projection.status is EvidenceStatus.STALE:
        return "stale"
    if projection.status is EvidenceStatus.FAILED:
        return "failed"
    if projection.status is EvidenceStatus.INVALID:
        return "invalid"
    return "unknown"


def _verification_summary(rows, harness_dir: Path) -> dict[str, tuple[str, str | None]]:
    chosen: dict[str, tuple[tuple[str, str], object, Path]] = {}
    for evidence_type, projection, record, path in rows:
        if evidence_type not in _SUMMARY_TYPES:
            continue
        key = (str(record.get("timestamp") or ""), path.name)
        previous = chosen.get(evidence_type)
        if previous is None or key > previous[0]:
            chosen[evidence_type] = (key, projection, path)
    summary: dict[str, tuple[str, str | None]] = {}
    for evidence_type in _SUMMARY_TYPES:
        if evidence_type not in chosen:
            summary[evidence_type] = ("unknown", None)
            continue
        _key, projection, path = chosen[evidence_type]
        summary[evidence_type] = (
            _summary_status(projection),
            path.relative_to(harness_dir).as_posix(),
        )
    return summary


def _probe_record_directory(directory: Path) -> bool:
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(f"{directory} is not a directory")
    os.listdir(directory)
    return True


def _findings_projection(data, harness_dir: Path) -> tuple[dict, str | None]:
    from .quality_gate import (
        OPEN_FINDING_STATUSES,
        InvalidHarnessState,
        load_findings,
    )

    try:
        counts = {"critical": 0, "major": 0, "minor": 0}
        if _probe_record_directory(harness_dir / "findings"):
            for finding in load_findings(harness_dir / "findings"):
                severity = finding.get("severity")
                if (
                    severity in counts
                    and finding.get("status") in OPEN_FINDING_STATUSES
                ):
                    counts[severity] += 1
        return {**data["findings"], **counts}, None
    except (
        InvalidHarnessState,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        yaml.YAMLError,
    ):
        return data["findings"], "invalid/unreadable"


def _live_gate(data, view) -> dict:
    from .blockers import blocker_document

    _workspace, assessment, error = view
    if error is not None or assessment is None:
        return data["gate"]
    return {
        "status": assessment.status,
        "blocked_by": [
            blocker_document(blocker) for blocker in assessment.blockers
        ],
    }


def _render(data, harness_dir: Path, view) -> str:
    find, findings_warning = _findings_projection(data, harness_dir)
    gate = _live_gate(data, view)
    rows = _evidence_rows(harness_dir, view[0])
    summary = _verification_summary(rows, harness_dir)
    lines = [
        f"{data['task']['id']}  {data['task'].get('title', '')}",
        "",
        f"State        {data['state']}",
        f"Iteration    {data['iteration']} / {data['max_iterations']}",
        "",
    ]
    for evidence_type in _SUMMARY_TYPES:
        status, source = summary[evidence_type]
        label = _SUMMARY_LABELS[evidence_type]
        line = f"{label:<12} {status}"
        if source:
            line += f"  {source}"
        lines.append(line)
    if rows:
        lines.extend(["", "Evidence"])
        for evidence_type, projection, record, path in rows:
            lines.append(
                f"  {evidence_type:<16} {projection.status.value:<7} "
                f"exit={record.get('exit_code', '?')}  {record.get('command', '')}"
            )
            if projection.code:
                lines.append(f"    {projection.code}")
    lines.extend(
        [
            "",
            "Findings",
            f"  Critical   {find.get('critical', 0)}",
            f"  Major      {find.get('major', 0)}",
            f"  Minor      {find.get('minor', 0)}",
        ]
    )
    if findings_warning:
        lines.append(f"  Warning    findings {findings_warning}")
    lines.extend(
        [
            "",
            f"Gate         {gate.get('status', 'unknown')}",
        ]
    )
    from .decision import load_decision_index, load_decisions

    decisions_warning = None
    try:
        if _probe_record_directory(harness_dir / "decisions"):
            load_decision_index(harness_dir)
        decisions = load_decisions(harness_dir)
        active = [
            record
            for record in decisions
            if record["status"] == "ACCEPTED" and record["superseded_by"] is None
        ]
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        yaml.YAMLError,
    ):
        decisions = []
        active = []
        decisions_warning = "invalid/unreadable"
    if decisions_warning:
        lines.extend(
            [
                "",
                "Decisions",
                f"  Warning    decisions {decisions_warning}",
            ]
        )
    elif decisions:
        lines.extend(
            [
                "",
                "Decisions",
                f"  accepted: {len(active)}",
                f"  proposed: {sum(record['status'] == 'PROPOSED' for record in decisions)}",
            ]
        )
        lines.extend(
            f"  {record['id']} {record['topic']} = {record['selected']['option']}"
            for record in active
        )
    try:
        impact = yaml.safe_load((harness_dir / "impact.yaml").read_text(encoding="utf-8")) or {}
        raw_interfaces = (
            impact.get("impact", {}).get("interfaces", [])
            if isinstance(impact, dict) and isinstance(impact.get("impact"), dict)
            else []
        )
        interfaces = [
            item
            for item in (raw_interfaces if isinstance(raw_interfaces, list) else [])
            if isinstance(item, dict) and item.get("visibility") == "external"
        ]
    except (OSError, UnicodeError, yaml.YAMLError):
        interfaces = []
    if interfaces:
        compatibility = ", ".join(
            sorted({item.get("compatibility", "undeclared") for item in interfaces})
        )
        lines.extend(
            [
                "",
                "Interfaces",
                f"  public changes: {len(interfaces)}",
                f"  compatibility: {compatibility}",
            ]
        )
    blocked_by = gate.get("blocked_by") or []
    if blocked_by:
        lines.append("")
        lines.append("Blocking")
        lines.extend(f"  {b}" for b in blocked_by)
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Engineering Harness status")
    parser.add_argument(
        "--harness-dir",
        default=".harness",
        help="directory containing current-task.yaml",
    )
    args = parser.parse_args(argv)

    root = Path(args.harness_dir)
    report = None
    completed = False
    try:
        with publication_admission(root):
            data = _load(root)
            view = _current_view(root) if data is not None else None
            if data is not None and _validate(data, root, view):
                report = _render(data, root, view)
            completed = True
    except PublicationAdmissionError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError:
        if not completed:
            raise  # Preserve existing body I/O semantics and original primary.
        print('PUBLICATION_LOCK_TEARDOWN_FAILED: status not emitted', file=sys.stderr)
        return 2
    if report is None:
        return 2
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
