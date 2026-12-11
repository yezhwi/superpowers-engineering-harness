"""Review outcomes, evidence collection/attachment, benchmarks, context, and telemetry commands."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from typing import TYPE_CHECKING

import yaml

from harness.commands._common import (
    _cp,
    cp_findings,
    cp_harness_root,
    cp_impact,
    cp_load_task,
    cp_print,
    cp_save_task,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)

if TYPE_CHECKING:
    from pathlib import Path


@_publication_entry
def cmd_review_outcome(outcome: str, reason_code: str, finding_ids: list[str]) -> int:
    """Persist a structured review outcome and take its sole legal route."""
    routes = {
        "PASS": "GATING",
        "VERIFICATION_GAP": "VERIFYING",
        "DEFECT": "REPRODUCING",
    }
    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    if task.get("state") != "REVIEWING":
        cp_print("review outcome requires state REVIEWING", file=sys.stderr)
        return 1
    if not _cp().review_outcome.is_allowed(outcome, reason_code):
        cp_print(f"INVALID_REVIEW_REASON_CODE: {reason_code}", file=sys.stderr)
        return 2
    if outcome == "DEFECT":
        findings = {finding.get("id"): finding for finding in cp_findings(harness_dir)}
        terminal = {"VERIFIED", "CLOSED", "REJECTED"}
        if not finding_ids or any(
            finding_id not in findings or findings[finding_id].get("status") in terminal
            for finding_id in finding_ids
        ):
            cp_print("DEFECT_FINDING_REQUIRED", file=sys.stderr)
            return 2
    elif finding_ids:
        cp_print("FINDING_NOT_ALLOWED_FOR_REVIEW_OUTCOME", file=sys.stderr)
        return 2
    target = routes[outcome]
    if target == "GATING":
        try:
            open_findings = [
                finding["id"] for finding in cp_findings(harness_dir)
                if finding.get("category") != "alignment"
                and finding.get("status") not in {"VERIFIED", "CLOSED", "REJECTED"}
            ]
            if open_findings:
                cp_print("OPEN_FINDINGS_BLOCK_PASS", file=sys.stderr)
                for finding_id in open_findings:
                    cp_print(f"- {finding_id}", file=sys.stderr)
                return 1
            for name, schema in (
                ("current-task.yaml", "task.schema.json"),
                ("requirements.yaml", "requirement.schema.json"),
                ("invariants.yaml", "invariant.schema.json"),
            ):
                path = harness_dir / name
                _cp().quality_gate.validate_schema(
                    _cp().quality_gate._load_yaml(path), schema, path
                )
            status, blockers = _cp().quality_gate.run_gate(harness_dir, allow_preflight=True)
        except _cp().quality_gate.AlignmentRepairRequired as exc:
            cp_print(str(exc), file=sys.stderr)
            return 1
        except _cp().quality_gate.gate_command_errors() as exc:
            cp_print(f"GATE_PREFLIGHT_INVALID: {exc}", file=sys.stderr)
            return 2
        if status != "PASS":
            _cp()._print_preflight_failure(blockers)
            return 1
    task["review"] = {
        "outcome": outcome,
        "reason_code": reason_code,
        "message": "",
        "finding_ids": finding_ids,
    }
    task["state"] = target
    cp_save_task(harness_dir, task)
    cp_print(f"OK: REVIEWING -> {target}")
    return 0


@_publication_entry
def cmd_review_interface(source: Path, base_ref: str | None = None) -> int:
    harness_dir = cp_harness_root()
    try:
        task = cp_load_task(harness_dir)
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        path = _cp().interface_review.write_review(
            harness_dir,
            source,
            task_id=task["task"]["id"],
            base_ref=base_ref or task.get("git", {}).get("base_commit"),
        )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID INTERFACE REVIEW: {exc}", file=sys.stderr)
        return 2
    cp_print(f"interface review written: {path}")
    return 0


@_publication_entry
def cmd_review_diagnosability(source: Path, base_ref: str | None = None) -> int:
    harness_dir = cp_harness_root()
    try:
        task = cp_load_task(harness_dir)
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        base = base_ref or task.get("git", {}).get("base_commit")
        if not base:
            raise ValueError("TASK_GIT_BASELINE_REQUIRED")
        review = _cp().diagnosability.load_review_input(source, task_id=task["task"]["id"])
        path = _cp().diagnosability.write_review(
            harness_dir,
            review,
            base_ref=base,
            task_type=task.get("task", {}).get("type"),
        )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID DIAGNOSABILITY REVIEW: {exc}", file=sys.stderr)
        return 2
    cp_print(f"diagnosability review written: {path}")
    return 0


@_publication_entry
def cmd_review_complexity(source: Path, base_ref: str | None = None) -> int:
    import yaml

    try:
        review = yaml.safe_load(source.read_text(encoding="utf-8"))
        task = cp_load_task(cp_harness_root())
        if task.get("state") not in {"VERIFYING", "REVIEWING"}:
            raise ValueError("review requires state VERIFYING or REVIEWING")
        if not isinstance(review, dict) or review.get("task") != task.get(
            "task", {}
        ).get("id"):
            raise ValueError("task mismatch")
        base_ref = base_ref or task.get("git", {}).get("base_commit")
        if not base_ref:
            raise ValueError(
                "TASK_GIT_BASELINE_REQUIRED: provide --base or create a task with base_commit"
            )
        scope = _cp().workspace.review_scope(base_ref)
        expected_refs: tuple[str, ...] = ()
        if task.get("scope") is not None:
            files, expected_refs = _cp().workspace.project_typed_scope(
                task,
                cp_impact()[1]["impact"],
                inspected_paths=_cp().workspace.observability_inspected_paths(cp_harness_root()),
            )
            scope = replace(scope, files=files, contract_refs=expected_refs)
        claimed_scope = review.get("review_scope")
        if claimed_scope is not None:
            claimed_files, claimed_refs = _cp().workspace.claimed_scope_sets(claimed_scope)
            if set(claimed_files) != set(scope.files) or set(claimed_refs) != set(
                expected_refs
            ):
                raise ValueError("COMPLEXITY_REVIEW_SCOPE_MISMATCH")
        paths = _cp().complexity.write_complexity_review(cp_harness_root(), review, scope)
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID COMPLEXITY REVIEW: {exc}", file=sys.stderr)
        return 2
    cp_print(f"complexity review written: {len(paths)} findings")
    return 0


@_publication_entry
def cmd_evidence_attach(evidence_type, command, scope, result_file):
    if result_file is None:
        cp_print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    if evidence_type not in _cp().collect_evidence.VALID_TYPES:
        cp_print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    try:
        record = json.loads(result_file.read_text(encoding="utf-8"))
        required = {
            "command",
            "exit_code",
            "started_at",
            "finished_at",
            "git_head",
            "workspace_fingerprint",
            "stdout_digest",
            "stderr_digest",
        }
        provenance = record.get("provenance")
        provenance_required = {
            "kind",
            "command",
            "exit_code",
            "git_head",
            "workspace_fingerprint",
            "reference",
        }
        if (
            required - set(record)
            or record["command"] != command
            or not isinstance(provenance, dict)
            or provenance_required - set(provenance)
            or provenance["kind"] != "external"
            or any(
                provenance[field] != record[field]
                for field in ("command", "exit_code", "git_head", "workspace_fingerprint")
            )
        ):
            raise ValueError
        record.update(
            {
                "type": evidence_type,
                "timestamp": record["finished_at"],
                "commit": record["git_head"],
                "workspace_fingerprint_after": record["workspace_fingerprint"],
                "stdout_tail": record["stdout_digest"],
                "stderr_tail": record["stderr_digest"],
                "scope": scope,
            }
        )
        harness_dir = cp_harness_root()
        task = cp_load_task(harness_dir)
        task_id = (task.get("task") or {}).get("id")
        if not isinstance(task_id, str) or record.get("task") != task_id:
            cp_print("EVIDENCE_ATTACH_TASK_MISMATCH", file=sys.stderr)
            return 2
        record["task"] = task_id
        _cp().quality_gate.validate_schema(
            record, "evidence.schema.json", result_file
        )
        current = _cp().workspace.snapshot()
        _cp().evidence_validator.validate_evidence(
            record,
            current_head=current.head,
            current_workspace=current.fingerprint,
            expected_success=True,
        )
        path = _cp().evidence_output_path(
            harness_dir, _cp().collect_evidence.evidence_filename(evidence_type)
        )
        _cp().transaction.atomic_write(path, json.dumps(record).encode())
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        _cp().quality_gate.InvalidHarnessState,
        _cp().evidence_validator.EvidenceValidationError,
        _cp().workspace.WorkspaceError,
        _cp().EvidenceReferenceError,
        _cp().HarnessStateError,
    ):
        cp_print("EVIDENCE_ATTACH_INCOMPLETE", file=sys.stderr)
        return 2
    cp_print("evidence attached")
    return 0


def cmd_evidence(
    evidence_type: str,
    command: str,
    finding_id=None,
    test_id=None,
    scope="related",
    covered_tests=(),
    covered_test_cases=(),
    phase=None,
    reuse_if_valid=False,
    budget_override_reason=None,
    budget_override_evidence=None,
    budget_override_hypothesis=None,
    container_maps=(),
) -> int:
    args = [
        "--harness-dir",
        str(cp_harness_root()),
        "--type",
        evidence_type,
        "--command",
        command,
        "--scope",
        scope,
    ]
    for covered_test in covered_tests:
        args.extend(["--covered-test", covered_test])
    for test_case in covered_test_cases:
        args.extend(["--covered-test-case", test_case])
    if phase is not None:
        args.extend(["--phase", phase])
    if finding_id is not None:
        args.extend(["--finding", finding_id, "--test", test_id])
    if reuse_if_valid:
        args.append("--reuse-if-valid")
    for flag, value in (
        ("--budget-override-reason", budget_override_reason),
        ("--budget-override-evidence", budget_override_evidence),
        ("--budget-override-hypothesis", budget_override_hypothesis),
    ):
        if value is not None:
            args.extend([flag, value])
    for container_map in container_maps or ():
        args.extend(["--container-map", container_map])
    return _cp().collect_evidence.main(args)


def cmd_benchmark_corpus_validate(corpus: Path) -> int:
    try:
        rows = _cp().benchmark.validate_corpus(corpus)
    except ValueError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    cp_print(f"BENCHMARK_CORPUS_VALID: {len(rows)}")
    return 0


def cmd_architecture_benchmark_corpus_validate(corpus: Path) -> int:
    try:
        rows = _cp().benchmark.validate_architecture_corpus(corpus)
    except ValueError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    cp_print(f"ARCHITECTURE_BENCHMARK_CORPUS_VALID: {len(rows)}")
    return 0


def cmd_architecture_benchmark_compare(
    fixtures: Path, baseline: Path, adaptive: Path, experiment: str
) -> int:
    try:
        report = _cp().benchmark.compare_architecture_experiment(
            fixtures, baseline, adaptive, experiment=experiment
        )
    except ValueError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    cp_print(json.dumps(report, indent=2, sort_keys=False, ensure_ascii=False))
    return 0


def cmd_benchmark_alignment(records: Path) -> int:
    """Report alignment metrics from explicitly supplied persisted records only."""
    try:
        document = yaml.safe_load(records.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        cp_print(f"BENCHMARK_ALIGNMENT_INVALID: {exc}", file=sys.stderr)
        return 2
    if not isinstance(document, dict):
        cp_print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    required = ("tasks", "alignments", "findings")
    if any(name not in document for name in required):
        cp_print(yaml.safe_dump({"status": "INCONCLUSIVE"}, sort_keys=False))
        return 0
    if not all(isinstance(document[name], list) for name in required):
        cp_print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    try:
        report = _cp().benchmark.benchmark(
            tasks=document["tasks"], alignments=document["alignments"], findings=document["findings"]
        )
    except (KeyError, TypeError):
        cp_print("BENCHMARK_ALIGNMENT_INVALID", file=sys.stderr)
        return 2
    cp_print(yaml.safe_dump(report, sort_keys=False))
    return 0


@_publication_entry
def cmd_benchmark_compare(fixtures: Path, baseline: Path, adaptive: Path) -> int:
    harness_dir = cp_harness_root()
    try:
        report = _cp().benchmark.compare_benchmarks(fixtures, baseline, adaptive)
        import yaml

        fixture_rows = [
            yaml.safe_load(path.read_text(encoding="utf-8"))
            for path in sorted(fixtures.glob("*.yaml"))
        ]
        report["acceptance"] = _cp().benchmark.evaluate_acceptance(report, fixture_rows)
    except (OSError, ValueError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    (harness_dir / "benchmark-report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    experiment = report.get("experiment") or {}
    cp_print(f"overall: {report['overall']}")
    cp_print(f"experiment: {experiment.get('status', 'INCONCLUSIVE')}")
    return 0


@_publication_entry
def cmd_benchmark_run(fixtures: Path) -> int:
    harness_dir = cp_harness_root()
    try:
        report = _cp().benchmark.run_benchmarks(fixtures, harness_dir / "telemetry.json")
    except (OSError, ValueError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    (harness_dir / "benchmark-report.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    cp_print("BENCHMARK_REPORT_WRITTEN")
    return 0


def _agent_context_view(document: dict) -> dict:
    """Stdout for compact generation. The published file stays the full document."""
    return {
        "context_hash": document["context_hash"],
        "mode": document["mode"],
        "head": document["generated_from"]["head"],
        "control": document["control"],
        "working": document["working"],
        "omitted_count": len(document["omitted"]),
        "blocker_count": len(document["control"]["blockers"]),
    }


def cmd_context(action: str | None, mode: str, json_output: bool, *, trigger: str | None = None, reason: str | None = None, profile_json: Path | None = None, progress: bool = False) -> int:
    from contextlib import nullcontext

    from harness.context.model import ContextBuildError
    from harness.context.store import explain_context, generate_context, load_context
    from harness.context.telemetry import ContextTelemetry, ProfileDestination

    enabled = profile_json is not None or progress
    if enabled and action is not None:
        cp_print("CONTEXT_PROFILE_GENERATION_ONLY context_published=false", file=sys.stderr)
        return 2
    timer = ContextTelemetry(progress=progress) if enabled else None
    destination = None
    if profile_json is not None:
        try:
            destination = ProfileDestination(profile_json, _cp().Path.cwd())
        except OSError:
            cp_print("PROFILE_DESTINATION_INVALID context_published=false", file=sys.stderr)
            return 2
    published = False
    outcome, exit_code = "FAILED", 2
    with timer.activate() if timer else nullcontext(), timer.cancellation_handler() if timer else nullcontext():
        try:
            if action == "expand":
                from harness.context.escalation import expand_context
                result = expand_context(cp_harness_root(), trigger, reason)
            elif action is None:
                result = generate_context(cp_harness_root(), mode=mode)
                published = True
            else:
                document, integrity = load_context(cp_harness_root())
                result = (
                    explain_context(document) if action == "explain"
                    else {"context_hash": document["context_hash"], "integrity": integrity}
                )
            payload = (
                _cp()._agent_context_view(result)
                if action is None and mode == "compact" and not json_output
                else result
            )
            rendered = (
                json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
                if json_output else yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
            )
            try:
                cp_print(rendered, end="")
            except OSError:
                cp_print(f"CONTEXT_OUTPUT_FAILED context_published={str(published).lower()}", file=sys.stderr)
            else:
                outcome, exit_code = "SUCCESS", 0
        except ContextBuildError as exc:
            suffix = f" context_published={str(timer.context_published).lower()}" if timer else ""
            cp_print(f"{exc}{suffix}", file=sys.stderr)
        except OSError as exc:
            suffix = f" context_published={str(published or (timer and timer.context_published)).lower()}" if timer else ""
            cp_print(f"INVALID_HARNESS_STATE: Context I/O failed: {exc}{suffix}", file=sys.stderr)
        except (ValueError, TypeError, RecursionError, yaml.YAMLError):
            suffix = f" context_published={str(published or (timer and timer.context_published)).lower()}" if timer else ""
            cp_print(f"CONTEXT_SCHEMA_INVALID: invalid Context data{suffix}", file=sys.stderr)
        except KeyboardInterrupt:
            if timer is None:
                raise
            timer.cancelled = True
            exit_code = 130
    # No Harness writes or locks remain here. Exactly one terminal profile.
    if timer:
        published = published or timer.context_published
        report = timer.finish(outcome, published)
        if timer.cancelled:
            exit_code = 130
        if destination:
            try:
                destination.publish(report)
            except OSError:
                if published and report['outcome'] == "SUCCESS":
                    cp_print("PROFILE_WRITE_FAILED_CONTEXT_PUBLISHED context_published=true", file=sys.stderr)
                    return 3
                cp_print(f"PROFILE_WRITE_FAILED context_published={str(published).lower()}", file=sys.stderr)
    return exit_code


@_publication_entry
def cmd_telemetry_report(source_file: Path) -> int:
    import yaml

    try:
        report = yaml.safe_load(source_file.read_text(encoding="utf-8"))
        _cp().telemetry.report_usage(cp_harness_root(), report)
    except _cp().telemetry.TelemetryError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        cp_print(f"TELEMETRY_USAGE_INVALID: {exc}", file=sys.stderr)
        return 2
    cp_print("TELEMETRY_USAGE_REPORTED")
    return 0


@_publication_entry
def cmd_telemetry_show() -> int:
    path = (cp_harness_root() / "telemetry.json")
    if not path.is_file():
        cp_print("TELEMETRY_MISSING", file=sys.stderr)
        return 1
    cp_print(path.read_text(encoding="utf-8"), end="")
    return 0
