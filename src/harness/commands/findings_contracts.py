"""Finding lifecycle/proof maintenance and Requirement/Invariant verification commands."""

from __future__ import annotations

import datetime
import json
import sys

import yaml

from harness.commands._common import (
    _cp,
    cp_findings,
    cp_harness_root,
    cp_load_task,
    cp_print,
    cp_save_task,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)


@_publication_entry
def cmd_finding_list() -> int:
    findings = cp_findings(cp_harness_root())
    if not findings:
        cp_print("no findings")
        return 0
    cp_print(f"{'ID':<10} {'SEVERITY':<9} {'STATUS':<12} TARGET")
    for f in findings:
        cp_print(
            f"{f.get('id', '?'):<10} {f.get('severity', '?'):<9} "
            f"{f.get('status', '?'):<12} {f.get('target', '-')}"
        )
    return 0


@_publication_entry
def cmd_finding_show(finding_id: str) -> int:
    for f in cp_findings(cp_harness_root()):
        if f.get("id") == finding_id:
            import yaml

            cp_print(yaml.safe_dump(f, sort_keys=False, allow_unicode=True))
            return 0
    cp_print(f"finding not found: {finding_id}", file=sys.stderr)
    return 1


_FINDING_TRANSITIONS = {
    "PROPOSED": {"REPRODUCING"},
    "REPRODUCING": {"CONFIRMED", "REJECTED"},
    "CONFIRMED": {"FIXING"},
    "FIXING": {"FIXED"},
    "FIXED": {"VERIFIED"},
    "VERIFIED": {"CLOSED"},
}


@_publication_entry
def cmd_finding_resume_review(fid):
    harness_dir = cp_harness_root()
    task = cp_load_task(harness_dir)
    if task.get("state") != "REPRODUCING":
        cp_print("FINDING_REVIEW_RESUME_STATE_INVALID", file=sys.stderr)
        return 1
    try:
        findings = cp_findings(harness_dir)
    except _cp().HarnessStateError as exc:
        cp_print(f"INVALID_HARNESS_STATE: {exc}", file=sys.stderr)
        return 2
    finding = next((item for item in findings if item.get("id") == fid), None)
    if not finding or finding.get("status") != "FIXED":
        cp_print("FINDING_REVIEW_RESUME_INVALID", file=sys.stderr)
        return 1
    blocking = [
        item.get("id")
        for item in findings
        if item.get("status") in {"PROPOSED", "REPRODUCING", "CONFIRMED", "FIXING"}
    ]
    if blocking:
        cp_print(
            "FINDING_REVIEW_RESUME_BLOCKED: blocking_findings: " + ", ".join(blocking),
            file=sys.stderr,
        )
        return 1
    _cp().state_machine.require_legal("REPRODUCING", "REVIEWING")
    task["state"] = "REVIEWING"
    cp_save_task(harness_dir, task)
    cp_print(f"OK: {fid} resume-review -> REVIEWING")
    return 0


@_publication_entry
def cmd_finding_transition(
    fid,
    target,
    evidence=None,
    test=None,
    attempt=None,
    reason=None,
    critical_related_approved=False,
):

    references = evidence if isinstance(evidence, (list, tuple)) else ([evidence] if evidence else [])
    batch = len(references) > 1
    evidence = references[0] if references else None
    path = None
    finding = None
    for candidate in (cp_harness_root() / "findings").glob("*.yaml"):
        try:
            content = (_cp().source_access.read_regular_snapshot_beneath(
                candidate, cp_harness_root(), max_bytes=4 * 1024 * 1024).content
                if batch else candidate.read_text(encoding="utf-8"))
            document = yaml.safe_load(content)
        except (OSError, UnicodeError, yaml.YAMLError):
            cp_print("FINDING_STATE_INVALID", file=sys.stderr)
            return 2
        if not isinstance(document, dict):
            cp_print("FINDING_STATE_INVALID", file=sys.stderr)
            return 2
        if document.get("id") == fid:
            path, finding = candidate, document
            break
    if not path:
        cp_print(f"finding not found: {fid}", file=sys.stderr)
        return 1
    if "proof_maintenance" in finding:
        cp_print(
            "INVALID FINDING TRANSITION: PROOF_MAINTENANCE_IMMUTABLE",
            file=sys.stderr,
        )
        return 2
    if 'closure_evidence' in finding:
        from harness.finding_closure import closure_proof_kind
        try:
            closure_proof_kind(finding)
        except _cp().evidence_validator.EvidenceValidationError:
            cp_print('INVALID FINDING PROOF: FINDING_CLOSURE_FORMAT_INVALID', file=sys.stderr)
            return 2
        if target == 'VERIFIED' and not batch:
            cp_print('INVALID FINDING PROOF: BATCH_EVIDENCE_TARGET_INVALID', file=sys.stderr)
            return 2
    current = finding.get("status")
    if target not in _cp()._FINDING_TRANSITIONS.get(current, set()):
        cp_print(f"INVALID FINDING TRANSITION: {current} -> {target}", file=sys.stderr)
        return 1

    if batch:
        if target != 'VERIFIED' or finding.get('category') != 'adversarial':
            cp_print('INVALID FINDING PROOF: BATCH_EVIDENCE_TARGET_INVALID', file=sys.stderr)
            return 2
        from harness.finding_closure import publish_batch_closure
        try:
            publish_batch_closure(cp_harness_root(), path, finding, references,
                                  critical_related_approved=critical_related_approved)
        except (OSError, ValueError, _cp().evidence_validator.EvidenceValidationError):
            cp_print('INVALID FINDING PROOF: BATCH_CLOSURE_INVALID', file=sys.stderr)
            return 2
        cp_print(f'OK: {fid} {current} -> VERIFIED')
        return 0

    def proof(reference, succeeds, test_id=None):
        if not reference:
            raise ValueError("missing --evidence")
        evidence_file = _cp().evidence_path(cp_harness_root(), reference)
        record = json.loads(evidence_file.read_text(encoding="utf-8"))
        try:
            _cp().evidence_validator.validate_evidence(
                record,
                current_head=_cp().quality_gate.git_head(),
                current_workspace=_cp().collect_evidence.workspace_fingerprint(),
                expected_success=succeeds,
                require_test_execution=True,
                finding_id=fid if test_id else None,
                test_id=test_id,
            )
        except _cp()._EXPECTED_COMMAND_ERRORS as exc:
            raise ValueError(str(exc)) from exc
        return evidence_file.name

    try:
        if target == "REPRODUCING":
            if not attempt:
                raise ValueError("REPRODUCING requires --attempt")
            finding.setdefault("attempts", []).append(attempt)
        elif target == "CONFIRMED":
            finding["confirmed_at"] = datetime.datetime.now(
                datetime.UTC
            ).isoformat()
            if finding.get("category") != "diagnosability":
                if not test:
                    raise ValueError("CONFIRMED requires --test")
                evidence = proof(evidence, False, test)
                finding["test"] = test
                finding["regression_test"] = {"path": test, "red_evidence": evidence}
        elif target == "FIXED" and finding.get("category") != "diagnosability":
            evidence = proof(evidence, True, finding["regression_test"]["path"])
            finding["regression_test"]["green_evidence"] = evidence
        elif target == "VERIFIED":
            if not evidence:
                raise ValueError("missing --evidence")
            evidence_file = _cp().evidence_path(cp_harness_root(), evidence)
            record = json.loads(evidence_file.read_text(encoding="utf-8"))
            head = _cp().quality_gate.git_head()
            current_workspace = _cp().collect_evidence.workspace_fingerprint()
            impact_path = (cp_harness_root() / "impact.yaml")
            impact = (
                yaml.safe_load(impact_path.read_text(encoding="utf-8"))
                if impact_path.exists()
                else {}
            )
            if critical_related_approved:
                if (
                    finding.get("severity") != "critical"
                    or record.get("scope") != "related"
                ):
                    raise ValueError(
                        "--critical-related-approved requires critical related evidence"
                    )
                finding["closure"] = {
                    "mode": "related",
                    "critical_related_approved": True,
                    "approved_at": datetime.datetime.now(
                        datetime.UTC
                    ).isoformat(),
                    "source": "user",
                }
            if finding.get("category") == "diagnosability":
                _cp().diagnosability.validate_compliance_closure(
                    finding,
                    record,
                    current_head=head,
                    current_workspace=current_workspace,
                )
            else:
                _cp().evidence_validator.validate_finding_closure_evidence(
                    finding,
                    record,
                    impact,
                    current_head=head,
                    current_workspace=current_workspace,
                )
            finding["evidence"] = evidence_file.name
            finding["verified_at"] = datetime.datetime.now(
                datetime.UTC
            ).isoformat()
        elif target == "REJECTED":
            if not reason or not finding.get("attempts"):
                raise ValueError("REJECTED requires attempts and --reason")
            finding["rejection_reason"] = reason
    except (
        ValueError,
        OSError,
        json.JSONDecodeError,
        _cp().evidence_validator.EvidenceValidationError,
    ) as exc:
        cp_print(f"INVALID FINDING PROOF: {exc}", file=sys.stderr)
        return 2
    finding["status"] = target
    _cp().transaction.atomic_write(path, yaml.safe_dump(finding, sort_keys=False).encode())
    cp_print(f"OK: {fid} {current} -> {target}")
    return 0


def cmd_finding_refresh_proof(fid: str, evidence: str) -> int:
    from harness.finding_refresh import refresh_finding_proof
    from harness.workspace import WorkspaceError

    try:
        changed = refresh_finding_proof(cp_harness_root(), fid, evidence)
    except (ValueError, OSError, WorkspaceError, _cp().evidence_validator.EvidenceValidationError) as exc:
        cp_print(f'FINDING_PROOF_REFRESH_INVALID: {exc}', file=sys.stderr)
        return 2
    cp_print(f'OK: {fid} FIXED proof {"refreshed" if changed else "unchanged"}')
    return 0


def cmd_finding_preview_proof(fid, green, closure, *, reason, as_json=False) -> int:
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import preview_terminal_proof

    # Do not use the mutating admission decorator: dry-run cannot create a
    # publication lock, recover pending work or allocate private candidates.
    try:
        result = preview_terminal_proof(cp_harness_root(), fid, green, closure, reason=reason)
    except (ProofHistoryError, _cp().evidence_validator.EvidenceValidationError) as exc:
        cp_print(f"FINDING_PROOF_MAINTENANCE_INVALID: {exc}", file=sys.stderr)
        return 2
    try:
        cp_print(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=None if as_json else 2))
    except (OSError, UnicodeError):
        cp_print("PROOF_PREVIEW_OUTPUT_FAILED", file=sys.stderr)
        return 2
    return 0


def cmd_finding_apply_proof(fid, green, closure, *, reason, operation_id, plan_hash, decision_id, as_json=False) -> int:
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import apply_terminal_proof
    from harness.workspace import WorkspaceError

    try:
        result = apply_terminal_proof(cp_harness_root(), fid, green, closure, reason=reason,
            operation_id=operation_id, plan_hash=plan_hash, decision_id=decision_id)
    except (ProofHistoryError, _cp().evidence_validator.EvidenceValidationError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    except (OSError, WorkspaceError) as exc:
        committed = "PROOF_MAINTENANCE_COMMITTED" in getattr(exc, "__notes__", ())
        status = "committed=true" if committed else "committed=unknown"
        cp_print(f"PROOF_MAINTENANCE_PUBLICATION_FAILED: {status}; recovery_required", file=sys.stderr)
        return 2
    try:
        cp_print(json.dumps(result, sort_keys=True, ensure_ascii=False, indent=None if as_json else 2))
    except (OSError, UnicodeError):
        cp_print("PROOF_MAINTENANCE_OUTPUT_FAILED: operation already completed; retry original request", file=sys.stderr)
        return 2
    return 0


@_publication_entry
def _verify_record(kind: str, rid: str, ref: str) -> int:
    harness_dir = cp_harness_root()
    filename = "requirements.yaml" if kind == "requirement" else "invariants.yaml"
    path = harness_dir / filename
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    key = "requirements" if kind == "requirement" else "invariants"
    record = next(
        (item for item in document.get(key, []) if item.get("id") == rid), None
    )
    if not record:
        cp_print(f"{kind} not found: {rid}", file=sys.stderr)
        return 1
    try:
        evidence_file = _cp().evidence_path(harness_dir, ref)
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
        _cp().evidence_validator.validate_evidence(
            evidence,
            current_head=_cp().quality_gate.git_head(),
            current_workspace=_cp().collect_evidence.workspace_fingerprint(),
            expected_success=True,
        )
    except _cp()._EXPECTED_COMMAND_ERRORS as exc:
        cp_print(f"INVALID EVIDENCE: {exc}", file=sys.stderr)
        return 2
    field = "evidence" if kind == "requirement" else "verification"
    record.setdefault(field, [])
    if evidence_file.name not in record[field]:
        record[field].append(evidence_file.name)
    record["status"] = "verified"
    _cp().transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
    cp_print(f"OK: {rid} verified")
    return 0


def cmd_requirement_verify(rid, ref):
    return _cp()._verify_record("requirement", rid, ref)


def cmd_invariant_verify(rid, ref):
    return _cp()._verify_record("invariant", rid, ref)
