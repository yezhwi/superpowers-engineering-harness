"""Read-only terminal-proof previews; no authorization or publication here.

Snapshots bind an observation, not permission to maintain a Finding. Apply must
independently revalidate its selected user grant and all current source facts.
"""

import json
import re
import sys
from pathlib import Path
from uuid import uuid4

from jsonschema import ValidationError

from . import proof_history as history
from . import source_access, workspace
from .evidence_validator import (
    EvidenceValidationError,
    validate_evidence,
    validate_finding_closure_batch,
    validate_finding_closure_evidence,
)
from .finding_closure import _pairs, _snapshot, closure_proof_kind
from .schema_resources import validate_resource
from .storage.layout import require_custom_root_admission, require_layout_admission


def _fail(code):
    raise history.ProofHistoryError(code) from None


def _digest(raw):
    from hashlib import sha256

    return "sha256:" + sha256(raw).hexdigest()


def _read_current_maintenance_authority(root: Path, fid: str, decision_id: str,
                                        operation_id: str, plan_hash: str) -> dict:
    """Return selected snapshot facts ONLY, never operation authorization.

    No directory discovery, index repair, lock acquisition or publication. A
    future apply must bind all external facts under its continuous owner lock;
    these optimistic source pins alone cannot permit any consequential action.
    """
    identifiers = ((fid, r"FND-[0-9]+"), (decision_id, r"DEC-[0-9]+"),
                   (operation_id, r"[0-9a-f]{32}"), (plan_hash, r"sha256:[0-9a-f]{64}"))
    if any(not isinstance(value, str) or re.fullmatch(pattern, value) is None
           for value, pattern in identifiers):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    try:
        root = Path(root).absolute()
        if root.name != ".harness" or ".." in root.parts:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        identity = source_access.node_identity_beneath(root, root, node_kind="directory")
        snapshots = {}

        def read(name, limit):
            # Bound selected Decision bytes BEFORE decoding. The index has no
            # new maintenance-specific quota; preserve existing semantics.
            snapshot = source_access.read_regular_snapshot_beneath(root / name, root, max_bytes=limit)
            snapshots[name] = (snapshot, limit)
            return history._history_snapshot_document(snapshot.content, code="PROOF_MAINTENANCE_GRANT_INVALID")

        task = read("current-task.yaml", sys.maxsize)
        validate_resource("task.schema.json", task)
        name = "decisions/" + decision_id + ".yaml"
        record = read(name, history._EVENT_BYTES)
        grant = history._selected_maintenance_grant(record, task_id=task["task"]["id"], decision_id=decision_id)
        if (grant["preview"]["finding_id"] != fid
                or grant["preview"]["operation_id"] != operation_id
                or grant["preview_sha256"] != plan_hash):
            _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
        index = read("decisions/index.yaml", sys.maxsize)
        keys = {"id", "task_id", "status", "supersedes", "superseded_by", "sha256"}
        if (set(index) != {"decisions"} or not isinstance(index["decisions"], list)
                or any(not isinstance(row, dict) or set(row) != keys or not isinstance(row["id"], str)
                       for row in index["decisions"])):
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        ids = [row["id"] for row in index["decisions"]]
        if len(ids) != len(set(ids)) or decision_id not in ids:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        selected = next(row for row in index["decisions"] if row["id"] == decision_id)
        raw_sha = _digest(snapshots[name][0].content)
        if selected != {**{key: record[key] for key in keys - {"sha256"}}, "sha256": raw_sha}:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        for source, (snapshot, limit) in snapshots.items():
            if source_access.read_regular_snapshot_beneath(root / source, root, max_bytes=limit) != snapshot:
                _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        if source_access.node_identity_beneath(root, root, node_kind="directory") != identity:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        return {"decision_id": decision_id, "option": record["selected"]["option"], "sha256": raw_sha,
                "grant": grant, "sources": {source: snapshot.content for source, (snapshot, _) in snapshots.items()},
                "identities": {source: [snapshot.device, snapshot.inode]
                               for source, (snapshot, _) in snapshots.items()}}
    except history.ProofHistoryError:
        raise
    except source_access.RegularFileTooLargeError:
        _fail("PROOF_PAYLOAD_LIMIT")
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, ValidationError):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")


def _record(raw):
    def invalid_constant(_):
        _fail("PROOF_SOURCE_INVALID")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=invalid_constant)
        if not isinstance(value, dict):
            _fail("PROOF_SOURCE_INVALID")
        history.canonical_json(value)
        return value
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        _fail("PROOF_SOURCE_INVALID")


def _evidence_snapshot(root: Path, reference: object):
    try:
        return _snapshot(root, reference)
    except EvidenceValidationError as exc:
        code = str(exc)
        _fail("PROOF_SOURCE_INVALID" if code == "BATCH_EVIDENCE_INVALID" else code)
    except source_access.RegularFileTooLargeError:
        _fail("PROOF_PAYLOAD_LIMIT")
    except (OSError, ValueError, TypeError):
        _fail("PROOF_SOURCE_INVALID")


def _directory_before(root):
    path = root / "proof-maintenance"
    try:
        observed = source_access.node_identity_beneath(path, root, node_kind="directory")
    except FileNotFoundError:
        return {"state": "absent"}
    except (OSError, ValueError, TypeError):
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    device, inode = observed["identity"]
    return {"state": "existing", "device": device, "inode": inode}


def _pending_observation(root):
    """Optimistic preview observation, NOT lock ownership or recovery admission."""
    path = root / ".transactions"
    try:
        identity = source_access.node_identity_beneath(path, root, node_kind="directory")
    except FileNotFoundError:
        require_custom_root_admission(root)
        require_layout_admission(root)
        return None
    except (OSError, ValueError, TypeError):
        _fail("TRANSACTION_RECOVERY_REQUIRED")
    if (source_access.members(path, "*")
            or source_access.node_identity_beneath(path, root, node_kind="directory") != identity):
        _fail("TRANSACTION_RECOVERY_REQUIRED")
    require_custom_root_admission(root)
    require_layout_admission(root)
    return identity


def _descriptor(ref, record, snapshot):
    return {"ref": ref, "sha256": _digest(snapshot.content),
            "head": record["commit"], "workspace": record["workspace_fingerprint"]}


def preview_terminal_proof(root: Path, fid: str, green_ref: str,
                           closure_refs: tuple[str, ...], *, reason: str) -> dict:
    """Bind complete current inputs without creating even a lock/private file.

    No full Context or historical current-HEAD RED exemption is requested.
    Repeated reads detect source drift; this is not a publication lock or
    isolation against arbitrary nonlocking writers. A later apply must recheck.
    """
    if not isinstance(reason, str) or not reason.strip():
        _fail("PROOF_MAINTENANCE_REASON_INVALID")
    if not isinstance(fid, str) or re.fullmatch(r"FND-[0-9]+", fid) is None:
        _fail("FINDING_ID_INVALID")
    root = Path(root).absolute()
    if root.name != ".harness" or ".." in root.parts:
        _fail("PROOF_SOURCE_INVALID")
    try:
        return _preview(root, fid, green_ref, closure_refs, reason)
    except (history.ProofHistoryError, EvidenceValidationError):
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError,
            ValidationError, workspace.WorkspaceError):
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")


def _preview(root, fid, green_ref, closure_refs, reason):
    return _preview_facts(root, fid, green_ref, closure_refs, reason)["result"]


def _require_preview_facts_unchanged(root, facts):
    """Recheck trusted in-process builder pins; never accept a wire fact map."""
    for path, (read_root, limit, snapshot) in facts["sources"].items():
        if history._bounded_snapshot(read_root, path, limit) != snapshot:
            _fail("PROOF_HISTORY_CHANGED")
    if (source_access.members(root / "findings", "*.yaml") != facts["finding_namespace"]
            or source_access.node_identity_beneath(root, root, node_kind="directory") != facts["root_identity"]
            or workspace.snapshot(root.parent) != facts["workspace"]):
        _fail("PROOF_HISTORY_CHANGED")
    if _directory_before(root) != facts["directory_before"]:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    if _pending_observation(root) != facts["pending"]:
        _fail("TRANSACTION_RECOVERY_REQUIRED")


def _finding_observations(root, fid, *, operation_id=None):
    """Lookup only publicly; authenticated private candidates, never apply.

    Default lookup omits operation_id and performs no lock or target access.
    Private candidates require original owner/no-pending and explicit history
    authentication, NOT current retry-key/proof validity or v4 commit proof.
    """
    root = Path(root).absolute()
    target = identity = None
    if operation_id is not None:
        from .transaction_recovery import (
            require_no_pending_publications,
            require_publication_lock,
        )

        require_publication_lock(root)
        if not isinstance(operation_id, str) or re.fullmatch(r"[0-9a-f]{32}", operation_id) is None:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        identity = source_access.node_identity_beneath(root, root, node_kind="directory")
        require_no_pending_publications(root)
        directory = _directory_before(root)
        reference = "proof-maintenance/" + operation_id + ".json"

        def target_identity():
            if directory["state"] == "absent":
                return None
            try:
                return source_access.node_identity_beneath(root / reference, root, node_kind="file")
            except FileNotFoundError:
                return None
            except (OSError, ValueError, TypeError):
                _fail("PROOF_SOURCE_INVALID")

        target = {"ref": reference, "directory_before": directory, "node": target_identity()}

    namespace = source_access.members(root / "findings", "*.yaml")
    sources, selected = {}, []
    for path in namespace:
        snapshot = history._bounded_snapshot(root, path, history._FINDING_BYTES)
        sources[path] = (root, history._FINDING_BYTES, snapshot)
        finding = history._history_snapshot_document(snapshot.content, code="PROOF_MAINTENANCE_INPUT_INVALID")
        if finding.get("id") == fid:
            selected.append((path, snapshot, finding))
    if len(selected) != 1:
        _fail("FINDING_ID_NOT_UNIQUE")
    path, snapshot, finding = selected[0]
    if operation_id is not None:
        for name, (read_root, limit, original) in sources.items():
            if history._bounded_snapshot(read_root, name, limit) != original:
                _fail("PROOF_HISTORY_CHANGED")
        observed_node = target_identity()
        # An ancestor's disappearance is not an absent target. Recheck the
        # pinned parent before accepting FileNotFound as the node observation.
        if _directory_before(root) != directory:
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
        if (observed_node != target["node"]
                or source_access.members(root / "findings", "*.yaml") != namespace
                or source_access.node_identity_beneath(root, root, node_kind="directory") != identity):
            _fail("PROOF_HISTORY_CHANGED")
        require_no_pending_publications(root)
    result = {"finding_path": path, "finding_snapshot": snapshot, "finding": finding,
              "namespace": namespace, "sources": sources, "root_identity": identity, "target": target}
    if operation_id is not None:
        try:
            validate_resource("adversarial-finding.schema.json", finding)
            task_snapshot = history._bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
            task = history._history_snapshot_document(task_snapshot.content, code="PROOF_MAINTENANCE_INPUT_INVALID")
            validate_resource("task.schema.json", task)
        except ValidationError:
            _fail("PROOF_MAINTENANCE_INPUT_INVALID")
        if finding.get("category") != "adversarial" or finding["status"] not in {"VERIFIED", "CLOSED"}:
            _fail("PROOF_MAINTENANCE_FINDING_INVALID")
        if task["state"] not in {"IMPLEMENTING", "VERIFYING", "REVIEWING"}:
            _fail("PROOF_MAINTENANCE_TASK_STATE_INVALID")
        if (not isinstance(task["task"]["id"], str) or re.fullmatch(r"TASK-[0-9]+", task["task"]["id"]) is None
                or finding.get("task_id") != task["task"]["id"]):
            _fail("FINDING_TASK_MISMATCH")
        if finding.get("test") != finding["regression_test"]["path"]:
            _fail("REGRESSION_TEST_MISMATCH")
        sources[root / "current-task.yaml"] = (root, sys.maxsize, task_snapshot)
        current = workspace.snapshot(root.parent)
        registered = None
        candidate = "FIRST"
        if "proof_maintenance" in finding:
            registered = history.validate_registered_history(root, finding, current_head=current.head)
            if (registered["sources"]["current-task.yaml"] != task_snapshot.content
                    or registered["identities"]["current-task.yaml"] != [task_snapshot.device, task_snapshot.inode]):
                _fail("PROOF_HISTORY_CHANGED")
            latest = registered["events"][-1]
            if (directory["state"] != "existing"
                    or [directory["device"], directory["inode"]] != latest["event"]["directory_identity"]):
                _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
            if operation_id == latest["event"]["operation_id"]:
                if (target["ref"] != latest["ref"] or target["node"] != {
                        "kind": "file", "identity": [latest["snapshot"].device, latest["snapshot"].inode]}):
                    _fail("PROOF_HISTORY_CHANGED")
                candidate = "LATEST_RECORDED"
            elif any(row["event"]["operation_id"] == operation_id for row in registered["events"]):
                _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")
        if candidate == "FIRST" and target["node"] is not None:
            _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")
        # Authentication is not the last read. Preserve the caller's original
        # Finding/Task epoch and the historical reader's original source pins.
        for name, (read_root, limit, original) in sources.items():
            if history._bounded_snapshot(read_root, name, limit) != original:
                _fail("PROOF_HISTORY_CHANGED")
        if registered is not None:
            for name, raw in registered["sources"].items():
                if name.startswith("proof-maintenance/"):
                    observed = history.read_event_snapshot(root, name)
                else:
                    limit = sys.maxsize if name == "current-task.yaml" else history._EVENT_BYTES
                    observed = history._bounded_snapshot(root, root / name, limit)
                if (observed.content != raw
                        or [observed.device, observed.inode] != registered["identities"][name]):
                    _fail("PROOF_HISTORY_CHANGED")
        observed_node = target_identity()
        if _directory_before(root) != directory:
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
        if (observed_node != target["node"] or source_access.members(root / "findings", "*.yaml") != namespace
                or source_access.node_identity_beneath(root, root, node_kind="directory") != identity
                or workspace.snapshot(root.parent) != current):
            _fail("PROOF_HISTORY_CHANGED")
        require_no_pending_publications(root)
        result.update(candidate=candidate, registered_history=registered, workspace=current)
    return result


def _preview_facts(root, fid, green_ref, closure_refs, reason, *, operation_id=None):
    """Private observations, never an authorization or publication handle.

    Public callers omit operation_id and retain fresh preview IDs. The private
    first-operation observer may supply its validated request ID before hashing;
    no accepted-plan equality or consequential permission is established here.
    """
    if operation_id is not None and (not isinstance(operation_id, str)
                                     or re.fullmatch(r"[0-9a-f]{32}", operation_id) is None):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    root_identity = source_access.node_identity_beneath(root, root, node_kind="directory")
    pending = _pending_observation(root)
    directory = _directory_before(root)
    sources = {}
    budget = history.HistoryBudget()

    def remember(path, snapshot, *, read_root=root, limit=history._EVENT_BYTES):
        previous = sources.get(path)
        value = (read_root, limit, snapshot)
        if previous is not None and previous[2] != snapshot:
            _fail("PROOF_HISTORY_CHANGED")
        sources[path] = value
        return snapshot

    def read(path, *, read_root=root, limit=history._EVENT_BYTES):
        return remember(path, history._bounded_snapshot(read_root, path, limit),
                        read_root=read_root, limit=limit)

    def document(snapshot):
        return history._history_snapshot_document(snapshot.content, code="PROOF_MAINTENANCE_INPUT_INVALID")

    task = document(read(root / "current-task.yaml", limit=sys.maxsize))
    validate_resource("task.schema.json", task)
    if task["state"] not in {"IMPLEMENTING", "VERIFYING", "REVIEWING"}:
        _fail("PROOF_MAINTENANCE_TASK_STATE_INVALID")
    task_id = task["task"]["id"]
    if not isinstance(task_id, str) or re.fullmatch(r"TASK-[0-9]+", task_id) is None:
        _fail("FINDING_TASK_MISMATCH")
    impact = document(read(root / "impact.yaml", limit=sys.maxsize))
    required = impact["impact"]["required_tests"]
    if (not isinstance(required, list) or not required
            or any(not isinstance(test, str) or not test.strip() for test in required)
            or len(set(required)) != len(required)):
        _fail("RELATED_TEST_COVERAGE_MISSING")
    required = sorted(required, key=lambda value: value.encode("utf-8"))

    # Lookup only, even for B1b's supplied nonce. Target-aware C observations
    # must precede first binding in a separate caller, not become a B prefix.
    observed = _finding_observations(root, fid)
    namespace = observed["namespace"]
    for path, (read_root, limit, snapshot) in observed["sources"].items():
        remember(path, snapshot, read_root=read_root, limit=limit)
    finding_path = observed["finding_path"]
    finding_snapshot, finding = observed["finding_snapshot"], observed["finding"]
    validate_resource("adversarial-finding.schema.json", finding)
    if (finding.get("category") != "adversarial"
            or finding["status"] not in {"VERIFIED", "CLOSED"}):
        _fail("PROOF_MAINTENANCE_FINDING_INVALID")
    if finding.get("task_id") != task_id:
        _fail("FINDING_TASK_MISMATCH")
    if finding.get("test") != finding["regression_test"]["path"]:
        _fail("REGRESSION_TEST_MISMATCH")
    kind = closure_proof_kind(finding)
    current = workspace.snapshot(root.parent)

    def receipt(reference):
        path, snapshot = _evidence_snapshot(root, reference)
        remember(path, snapshot)
        budget.add("evidence/" + path.name, snapshot)
        record = _record(snapshot.content)
        if any(key in record and record[key] != task_id for key in ("task", "task_id")):
            _fail("FINDING_TASK_MISMATCH")
        return _descriptor(path.name, record, snapshot), record, snapshot

    new_green, green_record, _ = receipt(green_ref)
    validate_evidence(green_record, current_head=current.head, current_workspace=current.fingerprint,
                      expected_success=True, require_test_execution=True,
                      finding_id=fid, test_id=finding["regression_test"]["path"])
    members = history.canonical_closure_members(root, closure_refs, kind=kind)
    closure_records, new_closure = [], []
    for member in members:
        descriptor, record, snapshot = receipt(member["ref"])
        if snapshot != member["snapshot"]:
            _fail("BATCH_EVIDENCE_CHANGED")
        closure_records.append(record)
        new_closure.append(descriptor)
    context = {"current_head": current.head, "current_workspace": current.fingerprint}
    if kind == "single":
        validate_finding_closure_evidence(finding, closure_records[0], impact, **context)
    else:
        validate_finding_closure_batch(finding, closure_records, impact, **context)

    operation_id = uuid4().hex if operation_id is None else operation_id
    before_sha = _digest(finding_snapshot.content)
    if "proof_maintenance" in finding:
        registered = history.validate_registered_history(root, finding, current_head=current.head)
        rows = registered["events"]
        if len(rows) >= history._MAX_EVENTS:
            _fail("PROOF_HISTORY_LIMIT")
        if (directory["state"] != "existing"
                or [directory["device"], directory["inode"]] != rows[-1]["event"]["directory_identity"]):
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
        for name, raw in registered["sources"].items():
            snapshot = read(root / name, limit=sys.maxsize if name == "current-task.yaml" else history._EVENT_BYTES)
            if (snapshot.content != raw
                    or [snapshot.device, snapshot.inode] != registered["identities"][name]):
                _fail("PROOF_HISTORY_CHANGED")
            if name.startswith(("evidence/", "proof-maintenance/")):
                budget.add(name, snapshot)
        registration = rows[0]["event"]["registered_receipts"]
        origin = finding["proof_maintenance"]["origin"]
        prior = finding["proof_maintenance"]["events"]
        previous_file_sha = registered["grants"][-1]["preview"]["regression_file_sha256"]
    else:
        chain = history._green_history(finding["regression_test"])
        greens = ([chain[0]["previous"], *(item["current"] for item in chain)] if chain
                  else [finding["regression_test"]["green_evidence"]])
        roles = {"red": [finding["regression_test"]["red_evidence"]], "green": greens,
                 "closure": [ref for ref, _ in history._historical_references(finding, "closure")]}
        entries = {}
        for phase, references in roles.items():
            for reference in references:
                descriptor, record, _ = receipt(reference)
                entry = {**descriptor, "expected_success": phase != "red",
                         "subject": record.get("subject"), "test": (record.get("test") or {}).get("node_id"),
                         "execution_sha256": _digest(history.canonical_json(record.get("test_execution")))}
                if descriptor["ref"] in entries and entries[descriptor["ref"]] != entry:
                    _fail("PROOF_REGISTRATION_INVALID")
                entries[descriptor["ref"]] = entry
        registration = sorted(entries.values(), key=lambda value: value["ref"].encode("utf-8"))
        facts = history._registered_origin_receipts(root, finding, registration,
                                                  current_head=current.head, budget=budget)
        for ref, fact in facts.items():
            remember(root / "evidence" / ref, fact["snapshot"])
        origin = {"operation_id": operation_id, "finding_sha256": before_sha}
        prior, previous_file_sha = [], None

    old_green, _, _ = receipt(finding["regression_test"]["green_evidence"])
    old_closure = [receipt(ref)[0] for ref, _ in history._historical_references(finding, "closure")]
    old_closure.sort(key=lambda value: value["ref"].encode("utf-8"))
    regression = history.regression_file_snapshot(root, finding["regression_test"]["path"])
    remember(root.parent / regression["path"], regression["snapshot"], read_root=root.parent, limit=sys.maxsize)
    preview = {
        "version": 1, "operation_id": operation_id, "task_id": task_id, "finding_id": fid,
        "finding_status": finding["status"], "before_finding_sha256": before_sha,
        "immutable_finding_sha256": _digest(history._immutable_finding_bytes(finding)),
        "origin": origin, "prior_events": prior, "registered_receipts": registration,
        "old_green": old_green, "new_green": new_green, "proof_kind": kind,
        "old_closure": old_closure, "new_closure": new_closure,
        "target_head": current.head, "target_workspace": current.fingerprint,
        "directory_before": directory, "required_tests": required,
        "required_tests_sha256": _digest(history.canonical_json(required)),
        "regression_test": finding["regression_test"]["path"],
        "regression_file_sha256": regression["sha256"],
        "previous_regression_file_sha256": previous_file_sha, "reason": reason,
        "source_review": {"legacy_sources_and_scenario_confirmed": True,
                          "current_test_scenario_confirmed": True},
    }
    preview_sha = history._maintenance_preview_sha256(preview)
    facts = {
        "result": {"plan": preview, "operation_id": operation_id, "plan_hash": preview_sha},
        "sources": dict(sources),
        "finding_path": finding_path.relative_to(root).as_posix(),
        "root_identity": root_identity,
        "finding_namespace": namespace,
        "workspace": current,
        "directory_before": directory,
        "pending": pending,
    }
    _require_preview_facts_unchanged(root, facts)
    return facts


def _first_operation_observations(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *,
                                  reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict:
    """Match observed FIRST facts to the complete accepted preview, not apply.

    Caller must already classify FIRST. Never route this as an apply or retry
    entry: final orchestration must select latest committed retry BEFORE any
    first-before-Finding checks. The caller retains the original lock; matching
    facts are not authority, success or a prepared publication handle.
    """
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)  # Never acquire/release a lock internally or fake ownership.
    if not isinstance(reason, str) or not reason.strip():
        _fail("PROOF_MAINTENANCE_REASON_INVALID")
    identity = source_access.node_identity_beneath(root, root, node_kind="directory")
    carrier = _read_current_maintenance_authority(root, fid, decision_id, operation_id, plan_hash)
    try:
        current = _preview_facts(root, fid, green_ref, closure_refs, reason, operation_id=operation_id)
    except (history.ProofHistoryError, EvidenceValidationError):
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError,
            ValidationError, workspace.WorkspaceError):
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    # A and the current builder observe independently. Recheck original A pins
    # and require overlap to agree, rather than adopting a later legal snapshot.
    for name, raw in carrier["sources"].items():
        limit = history._EVENT_BYTES if name == "decisions/" + decision_id + ".yaml" else sys.maxsize
        try:
            snapshot = source_access.read_regular_snapshot_beneath(root / name, root, max_bytes=limit)
        except source_access.RegularFileTooLargeError:
            _fail("PROOF_PAYLOAD_LIMIT")
        except (OSError, ValueError, TypeError):
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        if snapshot.content != raw or [snapshot.device, snapshot.inode] != carrier["identities"][name]:
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
        overlap = current["sources"].get(root / name)
        if overlap is not None and overlap[2] != snapshot:
            _fail("PROOF_HISTORY_CHANGED")
    if current["root_identity"] != identity:
        _fail("PROOF_HISTORY_CHANGED")
    _require_preview_facts_unchanged(root, current)
    accepted = carrier["grant"]
    if current["directory_before"] != accepted["preview"]["directory_before"]:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    if (history.canonical_json(current["result"]["plan"]) != history.canonical_json(accepted["preview"])
            or current["result"]["plan_hash"] != accepted["preview_sha256"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    return {"carrier": carrier, "current": current}


def _latest_request_observations(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *,
                                 reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict:
    """Validate current proof and bind latest request, never apply or permission.

    Private facts only: authenticated model/history and request equality are not
    durable publication, COMMITTED outcome, lock lifetime or retry success.
    """
    from .transaction_recovery import (
        require_no_pending_publications,
        require_publication_lock,
    )

    root = Path(root).absolute()
    require_publication_lock(root)
    if not isinstance(reason, str) or not reason.strip():
        _fail("PROOF_MAINTENANCE_REASON_INVALID")
    identifiers = ((fid, r"FND-[0-9]+"), (operation_id, r"[0-9a-f]{32}"),
                   (plan_hash, r"sha256:[0-9a-f]{64}"), (decision_id, r"DEC-[0-9]+"))
    if (root.name != ".harness" or ".." in root.parts
            or any(not isinstance(value, str) or re.fullmatch(pattern, value) is None
                   for value, pattern in identifiers)):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    candidate = _finding_observations(root, fid, operation_id=operation_id)
    if candidate["candidate"] != "LATEST_RECORDED":
        _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")
    registered = candidate["registered_history"]
    latest = registered["events"][-1]["event"]
    sources = dict(candidate["sources"])
    budget = history.HistoryBudget()

    def remember(path, snapshot, *, read_root=root, limit=history._EVENT_BYTES):
        previous = sources.get(path)
        if previous is not None and previous[2] != snapshot:
            _fail("PROOF_HISTORY_CHANGED")
        sources[path] = (read_root, limit, snapshot)
        return snapshot

    # Seed this invocation's SAME budget with actual rereads, not fabricated
    # snapshots or a fresh allowance that ignores C1's historical payloads.
    for name, raw in registered["sources"].items():
        limit = sys.maxsize if name == "current-task.yaml" else history._EVENT_BYTES
        snapshot = history._bounded_snapshot(root, root / name, limit)
        if snapshot.content != raw or [snapshot.device, snapshot.inode] != registered["identities"][name]:
            _fail("PROOF_HISTORY_CHANGED")
        remember(root / name, snapshot, limit=limit)
        if name.startswith(("evidence/", "proof-maintenance/")):
            budget.add(name, snapshot)

    impact_snapshot = remember(root / "impact.yaml", history._bounded_snapshot(root, root / "impact.yaml", sys.maxsize),
                               limit=sys.maxsize)
    impact = history._history_snapshot_document(impact_snapshot.content, code="PROOF_MAINTENANCE_INPUT_INVALID")
    try:
        required = impact["impact"]["required_tests"]
    except (KeyError, TypeError):
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    if (not isinstance(required, list) or not required
            or any(not isinstance(test, str) or not test.strip() for test in required)
            or len(set(required)) != len(required)):
        _fail("RELATED_TEST_COVERAGE_MISSING")
    required = sorted(required, key=lambda value: value.encode("utf-8"))
    required_sha = _digest(history.canonical_json(required))

    def receipt(reference):
        path, snapshot = _evidence_snapshot(root, reference)
        remember(path, snapshot)
        budget.add("evidence/" + path.name, snapshot)
        record = _record(snapshot.content)
        if any(name in record and record[name] != candidate["finding"]["task_id"] for name in ("task", "task_id")):
            _fail("FINDING_TASK_MISMATCH")
        return {"ref": path.name, "sha256": _digest(snapshot.content), "record": record}

    green = receipt(green_ref)
    current = candidate["workspace"]
    validate_evidence(green["record"], current_head=current.head, current_workspace=current.fingerprint,
                      expected_success=True, require_test_execution=True,
                      finding_id=fid, test_id=candidate["finding"]["regression_test"]["path"])
    kind = closure_proof_kind(candidate["finding"])
    members = history.canonical_closure_members(root, closure_refs, kind=kind)
    closure = []
    for member in members:
        path = root / "evidence" / member["ref"]
        remember(path, member["snapshot"])
        budget.add("evidence/" + member["ref"], member["snapshot"])
        record = _record(member["snapshot"].content)
        if any(name in record and record[name] != candidate["finding"]["task_id"] for name in ("task", "task_id")):
            _fail("FINDING_TASK_MISMATCH")
        closure.append({"ref": member["ref"], "sha256": member["sha256"], "record": record})
    records = [member["record"] for member in closure]
    context = {"current_head": current.head, "current_workspace": current.fingerprint}
    if kind == "single":
        validate_finding_closure_evidence(candidate["finding"], records[0], impact, **context)
    else:
        validate_finding_closure_batch(candidate["finding"], records, impact, **context)
    regression = history.regression_file_snapshot(root, candidate["finding"]["regression_test"]["path"])
    remember(root.parent / regression["path"], regression["snapshot"], read_root=root.parent, limit=sys.maxsize)
    decision_path = root / "decisions" / (decision_id + ".yaml")
    live = remember(decision_path, history._bounded_snapshot(root, decision_path, history._EVENT_BYTES))
    live_sha = _digest(live.content)  # No decoding/current-active grant shortcut.
    key = {"version": 1, "operation_id": operation_id, "task_id": candidate["finding"]["task_id"],
           "finding_id": fid, "target_head": current.head, "target_workspace": current.fingerprint,
           "green": {name: green[name] for name in ("ref", "sha256")}, "proof_kind": kind,
           "closure": [{name: row[name] for name in ("ref", "sha256")} for row in closure],
           "decision": {"id": decision_id, "option": latest["decision"]["option"], "sha256": live_sha},
           "preview_sha256": plan_hash, "required_tests_sha256": required_sha,
           "regression_file_sha256": regression["sha256"]}
    grant = registered["grants"][-1]
    accepted_raw = history._decode_history_snapshot(latest["decision"]["raw_base64"], limit=history._EVENT_BYTES,
                                                    code="PROOF_MAINTENANCE_GRANT_INVALID")
    if (decision_id != latest["decision"]["id"] or live_sha != latest["decision"]["sha256"]
            or live.content != accepted_raw):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    if (reason != latest["reason"] or reason != grant["preview"]["reason"]
            or plan_hash != grant["preview_sha256"] or plan_hash != latest["key_input"]["preview_sha256"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    encoded_key = history.canonical_json(key)
    retry_key = _digest(encoded_key)
    if encoded_key != history.canonical_json(latest["key_input"]) or retry_key != latest["retry_key"]:
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    for path, (read_root, limit, original) in sources.items():
        if history._bounded_snapshot(read_root, path, limit) != original:
            _fail("PROOF_HISTORY_CHANGED")
    if _directory_before(root) != candidate["target"]["directory_before"]:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    try:
        node = source_access.node_identity_beneath(root / candidate["target"]["ref"], root, node_kind="file")
    except (OSError, ValueError, TypeError):
        _fail("PROOF_SOURCE_INVALID")
    if (node != candidate["target"]["node"]
            or source_access.node_identity_beneath(root, root, node_kind="directory") != candidate["root_identity"]
            or source_access.members(root / "findings", "*.yaml") != candidate["namespace"]
            or workspace.snapshot(root.parent) != current):
        _fail("PROOF_HISTORY_CHANGED")
    require_no_pending_publications(root)
    return {"candidate": candidate,
            "request": {"finding_id": fid, "operation_id": operation_id, "plan_hash": plan_hash,
                        "decision_id": decision_id, "reason": reason},
            "sources": sources, "impact": {"document": impact, "required_tests": required, "sha256": required_sha},
            "green": green, "closure": {"kind": kind, "members": closure}, "regression": regression,
            "decision": {"snapshot": live, "sha256": live_sha}, "key_input": key,
            "retry_key": retry_key, "history_bytes": budget.total_bytes}


def _prepared_publication_payloads(root: Path, first: dict, prepared) -> dict:
    """Build private candidates from internal FIRST facts and a live handle.

    Not an apply entry, authorization check or publication. Caller owns FIRST
    classification/continuous lock; fact maps are not wire grants. No candidate
    is installed and no committed outcome is inferred by this constructor.
    """
    import base64
    from copy import deepcopy
    from datetime import UTC, datetime

    import yaml

    from .publication_owned_directory import PreparedOwnedDirectory
    from .transaction import StagedArtifact
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)
    if type(prepared) is not PreparedOwnedDirectory:
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    publication_id, directory_identity, mode = prepared.publication_id, prepared.directory_identity, prepared.mode
    carrier, current = first["carrier"], first["current"]
    plan = current["result"]["plan"]
    premise = plan["directory_before"]
    if ((premise["state"] == "absent" and mode != "create")
            or (premise["state"] == "existing"
                and (mode != "existing" or directory_identity != (premise["device"], premise["inode"])))):
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    # Prepare legitimately owns new private infrastructure. Recheck domain
    # sources, not preview's pre-prepare pending-directory observation. The
    # live prepared getters enforce P004's exact still-empty active namespace.
    for path, (read_root, limit, original) in current["sources"].items():
        if history._bounded_snapshot(read_root, path, limit) != original:
            _fail("PROOF_HISTORY_CHANGED")
    for name, raw in carrier["sources"].items():
        limit = history._EVENT_BYTES if name == "decisions/" + carrier["decision_id"] + ".yaml" else sys.maxsize
        observed = history._bounded_snapshot(root, root / name, limit)
        if observed.content != raw or [observed.device, observed.inode] != carrier["identities"][name]:
            _fail("PROOF_HISTORY_CHANGED")
    if (source_access.members(root / "findings", "*.yaml") != current["finding_namespace"]
            or source_access.node_identity_beneath(root, root, node_kind="directory") != current["root_identity"]
            or workspace.snapshot(root.parent) != current["workspace"]):
        _fail("PROOF_HISTORY_CHANGED")
    if _directory_before(root) != premise:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    finding_path = current["finding_path"]
    original_raw = current["sources"][root / finding_path][2].content
    finding = history._history_snapshot_document(original_raw, code="PROOF_MAINTENANCE_INPUT_INVALID")
    maintained_at = datetime.now(UTC).isoformat()
    event = {name: deepcopy(plan[name]) for name in (
        "operation_id", "task_id", "finding_id", "finding_status", "origin", "before_finding_sha256",
        "immutable_finding_sha256", "old_green", "new_green", "proof_kind", "old_closure", "new_closure", "reason")}
    decision_raw = carrier["sources"]["decisions/" + carrier["decision_id"] + ".yaml"]
    event.update(schema="finding-proof-maintenance-event/v1", version=1, sequence=len(plan["prior_events"]) + 1,
        previous_event=deepcopy(plan["prior_events"][-1]) if plan["prior_events"] else None,
        before_finding_base64=base64.b64encode(original_raw).decode(),
        registered_receipts=deepcopy(plan["registered_receipts"]) if not plan["prior_events"] else None,
        decision={"id": carrier["decision_id"], "option": carrier["option"], "sha256": carrier["sha256"],
                  "raw_base64": base64.b64encode(decision_raw).decode()},
        maintained_at=maintained_at, publication_id=publication_id, directory_identity=list(directory_identity))
    key = {name: plan[name] for name in ("version", "operation_id", "task_id", "finding_id", "target_head",
        "target_workspace", "proof_kind", "required_tests_sha256", "regression_file_sha256")}
    key.update(green={name: plan["new_green"][name] for name in ("ref", "sha256")},
        closure=[{name: row[name] for name in ("ref", "sha256")} for row in plan["new_closure"]],
        decision={name: event["decision"][name] for name in ("id", "option", "sha256")},
        preview_sha256=current["result"]["plan_hash"])
    event["key_input"], event["retry_key"] = key, _digest(history.canonical_json(key))
    after = deepcopy(finding)
    after["regression_test"] = history.advance_green_history(after["regression_test"], plan["old_green"]["ref"],
        plan["new_green"]["ref"], refreshed_at=maintained_at)
    if plan["proof_kind"] == "single":
        after["evidence"] = key["closure"][0]["ref"]
    else:
        after["closure_evidence"] = {"version": 1, "receipts": deepcopy(key["closure"])}
    after.setdefault("proof_maintenance", {"version": 1, "origin": deepcopy(plan["origin"]), "events": []})
    reference = {"ref": "proof-maintenance/" + plan["operation_id"] + ".json", "sha256": "sha256:" + "0" * 64}
    after["proof_maintenance"]["events"].append(reference)
    event["output_finding_sha256"] = _digest(history.finding_output_bytes(after))
    validate_resource("finding-proof-maintenance-event.schema.json", event)
    event_raw = history.canonical_json(event)
    reference["sha256"] = _digest(event_raw)
    validate_resource("adversarial-finding.schema.json", after)
    finding_raw = yaml.safe_dump(after, sort_keys=False, allow_unicode=True).encode()
    if len(event_raw) > history._EVENT_BYTES or len(finding_raw) > history._FINDING_BYTES:
        _fail("PROOF_PAYLOAD_LIMIT")
    budget = history.HistoryBudget()
    for path, (_, _, snapshot) in current["sources"].items():
        if path.parent in (root / "evidence", root / "proof-maintenance"):
            budget.add(path.relative_to(root).as_posix(), snapshot)
    # Candidate has no filesystem identity yet: count actual bytes, never
    # fabricate a RegularFileSnapshot or exempt the new event from the budget.
    if len(plan["prior_events"]) >= history._MAX_EVENTS or budget.total_bytes + len(event_raw) > history._HISTORY_BYTES:
        _fail("PROOF_HISTORY_LIMIT")
    artifacts = (StagedArtifact(reference["ref"], event_raw), StagedArtifact(finding_path, finding_raw, replace=True))
    # Revalidate actual context-bound namespace, without claiming its lifetime
    # after return or adopting caller-supplied snapshot dictionaries as grants.
    if prepared.publication_id != publication_id or prepared.directory_identity != directory_identity:
        _fail("PROOF_HISTORY_CHANGED")
    return {"artifacts": artifacts, "expected_sources": {reference["ref"]: None, finding_path: original_raw},
            "event": event, "finding": after}


def _validate_published_payloads(root: Path, first: dict, prepared, payloads: dict) -> None:
    """Check installed candidates during P004 callback, not apply or COMMITTED.

    Caller supplies trusted in-process FIRST facts and retains original owner
    and same-root/operation association. No wire grants, lock acquisition,
    pending bypass, domain writes or result/lifetime receipt here.
    """
    from .publication_owned_directory import PreparedOwnedDirectory
    from .transaction import StagedArtifact
    from .transaction_recovery import require_publication_lock

    root = Path(root).absolute()
    require_publication_lock(root)
    if type(prepared) is not PreparedOwnedDirectory:
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    publication_id, identity, mode = prepared.publication_id, prepared.directory_identity, prepared.mode
    carrier, current = first["carrier"], first["current"]
    plan = current["result"]["plan"]
    finding_path = root / current["finding_path"]
    event_ref = "proof-maintenance/" + plan["operation_id"] + ".json"
    if set(payloads) != {"artifacts", "expected_sources", "event", "finding"}:
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    artifacts = payloads["artifacts"]
    if (len(artifacts) != 2 or any(type(item) is not StagedArtifact for item in artifacts)
            or artifacts[0].relative_path != event_ref or artifacts[0].replace is not False
            or artifacts[1].relative_path != current["finding_path"] or artifacts[1].replace is not True
            or payloads["expected_sources"] != {event_ref: None,
                current["finding_path"]: current["sources"][finding_path][2].content}):
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    event_snapshot = history.read_event_snapshot(root, event_ref)
    finding_snapshot = history.read_finding_snapshot(root, finding_path)
    if event_snapshot.content != artifacts[0].content or finding_snapshot.content != artifacts[1].content:
        _fail("PROOF_HISTORY_CHANGED")
    event = _record(event_snapshot.content)
    finding = history._history_snapshot_document(finding_snapshot.content, code="PROOF_MAINTENANCE_INPUT_INVALID")
    validate_resource("finding-proof-maintenance-event.schema.json", event)
    validate_resource("adversarial-finding.schema.json", finding)
    if event != payloads["event"] or finding != payloads["finding"]:
        _fail("PROOF_HISTORY_CHANGED")
    premise = plan["directory_before"]
    if (mode != ("create" if premise["state"] == "absent" else "existing")
            or (premise["state"] == "existing" and identity != (premise["device"], premise["inode"]))
            or event["publication_id"] != publication_id or event["directory_identity"] != list(identity)):
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    budget = history.HistoryBudget()

    def original_pins():
        for path, (read_root, limit, original) in current["sources"].items():
            if path == finding_path:  # Exact engine-owned output ONLY, not a prefix exemption.
                continue
            observed = history._bounded_snapshot(read_root, path, limit)
            if observed != original:
                _fail("PROOF_HISTORY_CHANGED")
            if path.parent in (root / "evidence", root / "proof-maintenance"):
                budget.add(path.relative_to(root).as_posix(), observed)
        for name, raw in carrier["sources"].items():
            limit = history._EVENT_BYTES if name == "decisions/" + carrier["decision_id"] + ".yaml" else sys.maxsize
            observed = history._bounded_snapshot(root, root / name, limit)
            if observed.content != raw or [observed.device, observed.inode] != carrier["identities"][name]:
                _fail("PROOF_HISTORY_CHANGED")
        if (source_access.node_identity_beneath(root, root, node_kind="directory") != current["root_identity"]
                or source_access.members(root / "findings", "*.yaml") != current["finding_namespace"]
                or workspace.snapshot(root.parent) != current["workspace"]):
            _fail("PROOF_HISTORY_CHANGED")
        if _directory_before(root) != {"state": "existing", "device": identity[0], "inode": identity[1]}:
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")

    original_pins()
    budget.add(event_ref, event_snapshot)
    impact = history._history_snapshot_document(current["sources"][root / "impact.yaml"][2].content,
                                               code="PROOF_MAINTENANCE_INPUT_INVALID")
    required = impact["impact"]["required_tests"]
    if (not isinstance(required, list) or not required
            or any(not isinstance(test, str) or not test.strip() for test in required)
            or len(set(required)) != len(required)):
        _fail("RELATED_TEST_COVERAGE_MISSING")
    required_sha = _digest(history.canonical_json(sorted(required, key=lambda value: value.encode("utf-8"))))

    def receipt(reference):
        path, snapshot = _snapshot(root, reference)
        original = current["sources"].get(path)
        if original is None or snapshot != original[2]:
            _fail("PROOF_HISTORY_CHANGED")
        budget.add("evidence/" + path.name, snapshot)
        record = _record(snapshot.content)
        if any(name in record and record[name] != finding["task_id"] for name in ("task", "task_id")):
            _fail("FINDING_TASK_MISMATCH")
        return _descriptor(path.name, record, snapshot), record

    green, green_record = receipt(finding["regression_test"]["green_evidence"])
    context = {"current_head": current["workspace"].head, "current_workspace": current["workspace"].fingerprint}
    validate_evidence(green_record, **context, expected_success=True, require_test_execution=True,
                      finding_id=plan["finding_id"], test_id=finding["regression_test"]["path"])
    kind = closure_proof_kind(finding)
    refs = tuple(ref for ref, _ in history._historical_references(finding, "closure"))
    members = history.canonical_closure_members(root, refs, kind=kind)
    closure, records = [], []
    for member in members:
        descriptor, record = receipt(member["ref"])
        if descriptor["sha256"] != member["sha256"]:
            _fail("PROOF_HISTORY_CHANGED")
        closure.append(descriptor)
        records.append(record)
    if kind == "single":
        validate_finding_closure_evidence(finding, records[0], impact, **context)
    else:
        validate_finding_closure_batch(finding, records, impact, **context)
    regression = history.regression_file_snapshot(root, finding["regression_test"]["path"])
    if regression["snapshot"] != current["sources"][root.parent / regression["path"]][2]:
        _fail("PROOF_HISTORY_CHANGED")
    # Current real predicates above precede generic binding comparisons.
    key = {name: plan[name] for name in ("version", "operation_id", "task_id", "finding_id", "target_head", "target_workspace")}
    key.update(green={name: green[name] for name in ("ref", "sha256")}, proof_kind=kind,
        closure=[{name: row[name] for name in ("ref", "sha256")} for row in closure],
        decision={"id": carrier["decision_id"], "option": carrier["option"], "sha256": carrier["sha256"]},
        preview_sha256=current["result"]["plan_hash"], required_tests_sha256=required_sha,
        regression_file_sha256=regression["sha256"])
    if (history.canonical_json(key) != history.canonical_json(event["key_input"])
            or _digest(history.canonical_json(key)) != event["retry_key"]
            or event["reason"] != plan["reason"] or event["reason"] != carrier["grant"]["preview"]["reason"]
            or kind != plan["proof_kind"] or green != plan["new_green"] or closure != plan["new_closure"]
            or _digest(history._immutable_finding_bytes(finding)) != plan["immutable_finding_sha256"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    registered = history.validate_registered_history(root, finding, current_head=context["current_head"])
    if (registered["events"][-1]["event"] != event
            or finding["proof_maintenance"]["origin"] != plan["origin"]
            or finding["proof_maintenance"]["events"][:-1] != plan["prior_events"]
            or history.canonical_json(registered["grants"][-1]["preview"]) != history.canonical_json(plan)
            or registered["grants"][-1]["preview_sha256"] != current["result"]["plan_hash"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    accepted_raw = history._decode_history_snapshot(event["decision"]["raw_base64"], limit=history._EVENT_BYTES,
                                                    code="PROOF_MAINTENANCE_GRANT_INVALID")
    if accepted_raw != carrier["sources"]["decisions/" + carrier["decision_id"] + ".yaml"]:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    for name, raw in registered["sources"].items():
        expected = event_snapshot if name == event_ref else current["sources"].get(root / name, (None, None, None))[2]
        if expected is None or expected.content != raw or [expected.device, expected.inode] != registered["identities"][name]:
            _fail("PROOF_HISTORY_CHANGED")
    original_pins()
    if (history.read_event_snapshot(root, event_ref) != event_snapshot
            or history.read_finding_snapshot(root, finding_path) != finding_snapshot):
        _fail("PROOF_HISTORY_CHANGED")
    if prepared.publication_id != publication_id or prepared.directory_identity != identity or prepared.mode != mode:
        _fail("PROOF_HISTORY_CHANGED")


def _request_observations(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *,
                          reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict:
    """Select private observation branch under caller's ORIGINAL owner.

    Not apply/authorization, handle allocation or durable retry admission.
    LATEST_RECORDED facts remain facts, including structural-model inputs.
    Caller retains same root/operation/continuous owner; maps aren't wire grants.
    """
    from .transaction_recovery import (
        require_no_pending_publications,
        require_publication_lock,
    )

    root = Path(root).absolute()
    require_publication_lock(root)
    classified = _finding_observations(root, fid, operation_id=operation_id)
    request = {"reason": reason, "operation_id": operation_id, "plan_hash": plan_hash, "decision_id": decision_id}
    if classified["candidate"] == "FIRST":
        facts = _first_operation_observations(root, fid, green_ref, closure_refs, **request)
        observed = facts["current"]
        sources = observed["sources"]
        finding_path = root / observed["finding_path"]
        namespace, identity, current = observed["finding_namespace"], observed["root_identity"], observed["workspace"]
        directory = observed["directory_before"]
    elif classified["candidate"] == "LATEST_RECORDED":
        # No A/index/current-grant/before-Finding/public-preview prefix here.
        facts = _latest_request_observations(root, fid, green_ref, closure_refs, **request)
        observed = facts["candidate"]
        sources = facts["sources"]
        finding_path = observed["finding_path"]
        namespace, identity, current = observed["namespace"], observed["root_identity"], observed["workspace"]
        directory = observed["target"]["directory_before"]
        if observed["candidate"] != "LATEST_RECORDED" or observed["target"] != classified["target"]:
            _fail("PROOF_HISTORY_CHANGED")
    else:
        _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")
    if directory != classified["target"]["directory_before"]:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    if (finding_path != classified["finding_path"] or namespace != classified["namespace"]
            or identity != classified["root_identity"] or current != classified["workspace"]):
        _fail("PROOF_HISTORY_CHANGED")
    for path, original in classified["sources"].items():
        if sources.get(path) != original:  # Includes original readroot/cap, not only rawSHA.
            _fail("PROOF_HISTORY_CHANGED")
    registered = classified["registered_history"]
    if registered is not None:
        for name, raw in registered["sources"].items():
            limit = sys.maxsize if name == "current-task.yaml" else history._EVENT_BYTES
            observed_source = sources.get(root / name)
            if (observed_source is None or observed_source[:2] != (root, limit)
                    or observed_source[2].content != raw
                    or [observed_source[2].device, observed_source[2].inode] != registered["identities"][name]):
                _fail("PROOF_HISTORY_CHANGED")
    # Overlaps above are fixed to ORIGINAL C1 epoch. Other sources retain their
    # branch-original epoch. Reread all, never replace either epoch with new facts.
    for path, (read_root, limit, original) in sources.items():
        if history._bounded_snapshot(read_root, path, limit) != original:
            _fail("PROOF_HISTORY_CHANGED")
    if (source_access.node_identity_beneath(root, root, node_kind="directory") != classified["root_identity"]
            or source_access.members(root / "findings", "*.yaml") != classified["namespace"]
            or workspace.snapshot(root.parent) != classified["workspace"]):
        _fail("PROOF_HISTORY_CHANGED")
    premise = classified["target"]["directory_before"]
    if _directory_before(root) != premise:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    target = None
    if premise["state"] == "existing":
        try:
            target = source_access.node_identity_beneath(root / classified["target"]["ref"], root, node_kind="file")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            _fail("PROOF_SOURCE_INVALID")
    # FileNotFound is absence only with stable original parent/root. An ancestor
    # disappearing or changing type must not become a legal FIRST fallback.
    if _directory_before(root) != premise:
        _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
    if (target != classified["target"]["node"]
            or source_access.node_identity_beneath(root, root, node_kind="directory") != classified["root_identity"]):
        _fail("PROOF_HISTORY_CHANGED")
    require_no_pending_publications(root)
    return {"candidate": classified["candidate"], "classified": classified, "facts": facts}


def apply_terminal_proof(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *,
                         reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict:
    """Publish once or validate latest-operation retry under one publication owner."""
    from .transaction import PublicationOutcome
    from .transaction_recovery import publication_admission

    root = Path(root).absolute()
    outcome = PublicationOutcome()
    try:
        with publication_admission(root):
            observed = _request_observations(root, fid, green_ref, closure_refs, reason=reason,
                operation_id=operation_id, plan_hash=plan_hash, decision_id=decision_id)
            if observed["candidate"] == "FIRST":
                _publish_first_observations(root, observed, outcome=outcome)
            # LATEST_RECORDED has already revalidated the complete output,
            # request key and current proof. Never repeat FIRST admission.
            return {"finding_id": fid, "operation_id": operation_id,
                    "event": "proof-maintenance/" + operation_id + ".json"}
    except Exception as exc:
        # Durable commit survives retirement/lock-release failures. Keep the
        # original exception; callers must not turn it into retry or success.
        if outcome.committed:
            exc.add_note("PROOF_MAINTENANCE_COMMITTED")
        raise


def _publish_first_observations(root: Path, observed: dict, *, outcome) -> None:
    """Compose trusted FIRST observations under their original continuous owner.

    Private maps are not wire grants. Caller owns fresh observations/outcome;
    exceptions and backend commit facts remain untouched, never public results.
    """
    from .publication_owned_directory import (
        prepare_owned_directory,
        publish_owned_directory,
    )
    from .transaction import PublicationOutcome
    from .transaction_recovery import (
        require_no_pending_publications,
        require_publication_lock,
    )

    root = Path(root).absolute()
    require_publication_lock(root)
    if observed["candidate"] != "FIRST":
        _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")
    if type(outcome) is not PublicationOutcome or outcome.committed:
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    classified, first = observed["classified"], observed["facts"]
    current, carrier = first["current"], first["carrier"]
    plan = current["result"]["plan"]
    premise = classified["target"]["directory_before"]
    finding_path = root / current["finding_path"]
    original_finding = current["sources"][finding_path][2]

    def require_original_epoch():
        # Keep C1 originals and branch originals; no later valid snapshot is
        # adopted. Unlike the pre-prepare predicate, this permits owned private
        # infrastructure allocated by prepare, not a changed domain source.
        for sources in (classified["sources"], current["sources"]):
            for path, (read_root, limit, original) in sources.items():
                if history._bounded_snapshot(read_root, path, limit) != original:
                    _fail("PROOF_HISTORY_CHANGED")
        registered = classified["registered_history"]
        for records in (carrier, registered):
            if records is None:
                continue
            for name, raw in records["sources"].items():
                limit = sys.maxsize if name in {"current-task.yaml", "decisions/index.yaml"} else history._EVENT_BYTES
                snapshot = history._bounded_snapshot(root, root / name, limit)
                if snapshot.content != raw or [snapshot.device, snapshot.inode] != records["identities"][name]:
                    _fail("PROOF_HISTORY_CHANGED")
        if (source_access.members(root / "findings", "*.yaml") != classified["namespace"]
                or source_access.node_identity_beneath(root, root, node_kind="directory") != classified["root_identity"]
                or workspace.snapshot(root.parent) != classified["workspace"]):
            _fail("PROOF_HISTORY_CHANGED")
        if _directory_before(root) != premise:
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
        target = None
        if premise["state"] == "existing":
            try:
                target = source_access.node_identity_beneath(root / classified["target"]["ref"], root, node_kind="file")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError):
                _fail("PROOF_SOURCE_INVALID")
        if _directory_before(root) != premise:
            _fail("PROOF_DIRECTORY_PRECONDITION_CHANGED")
        if target is not None or classified["target"]["node"] is not None:
            _fail("PROOF_MAINTENANCE_OPERATION_CONFLICT")

    require_no_pending_publications(root)
    _require_preview_facts_unchanged(root, current)
    require_original_epoch()
    # Known mandatory base64 blobs alone provide a conservative lower bound,
    # not predicted serialized bytes or fabricated future publication identity.
    decision_raw = carrier["sources"]["decisions/" + carrier["decision_id"] + ".yaml"]
    minimum_event_bytes = sum(4 * ((len(raw) + 2) // 3) for raw in (original_finding.content, decision_raw))
    if minimum_event_bytes > history._EVENT_BYTES:
        _fail("PROOF_PAYLOAD_LIMIT")
    budget = history.HistoryBudget()
    for path, (_, _, snapshot) in current["sources"].items():
        if path.parent in (root / "evidence", root / "proof-maintenance"):
            budget.add(path.relative_to(root).as_posix(), snapshot)
    if len(plan["prior_events"]) >= history._MAX_EVENTS or budget.total_bytes + minimum_event_bytes > history._HISTORY_BYTES:
        _fail("PROOF_HISTORY_LIMIT")
    directory_before = "absent" if premise["state"] == "absent" else (premise["device"], premise["inode"])
    with prepare_owned_directory(root, maintenance_operation_id=plan["operation_id"], directory_before=directory_before) as prepared:
        payloads = _prepared_publication_payloads(root, first, prepared)
        publication_id, identity = prepared.publication_id, prepared.directory_identity
        require_original_epoch()
        # Getters enforce exact owned/private namespace at this phase. Do not
        # reuse preview's old pending-directory observation after preparation.
        if prepared.publication_id != publication_id or prepared.directory_identity != identity:
            _fail("PROOF_HISTORY_CHANGED")
        publish_owned_directory(prepared, payloads["artifacts"], expected_sources=payloads["expected_sources"],
            expected_finding_identity=(original_finding.device, original_finding.inode),
            after_publish=lambda: _validate_published_payloads(root, first, prepared, payloads), outcome=outcome)


def maintenance_dependency_paths(
    root: Path, findings: tuple[dict, ...] | list[dict]
) -> tuple[Path, ...]:
    """Return exact explicit maintenance event paths; never scan the directory."""
    root_path = Path(root).absolute()
    maintenance_dir = root_path / "proof-maintenance"
    paths: set[Path] = set()
    for finding in findings:
        if not isinstance(finding, dict) or "proof_maintenance" not in finding:
            continue
        if (
            finding.get("category") != "adversarial"
            or finding.get("status") not in {"VERIFIED", "CLOSED"}
        ):
            _fail("PROOF_MAINTENANCE_FINDING_INVALID")
        meta = finding["proof_maintenance"]
        if (
            not isinstance(meta, dict)
            or type(meta.get("version")) is not int
            or meta.get("version") != 1
            or not isinstance(meta.get("events"), list)
            or not meta["events"]
            or len(meta["events"]) > history._MAX_EVENTS
        ):
            _fail("PROOF_EVENT_CHAIN_INVALID")
        for entry in meta["events"]:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("ref"), str)
                or history._EVENT_REF.fullmatch(entry["ref"]) is None
            ):
                _fail("PROOF_EVENT_CHAIN_INVALID")
            candidate = root_path / entry["ref"]
            if candidate.parent != maintenance_dir:
                _fail("PROOF_EVENT_CHAIN_INVALID")
            paths.add(candidate)
    return tuple(sorted(paths))


def validate_terminal_proof(
    root: Path,
    finding: dict,
    impact: dict,
    *,
    current_head: str,
    current_workspace: str,
) -> None:
    """Validate maintained terminal Finding history plus strict current proofs.

    Replaces the legacy current-HEAD RED path for findings carrying
    ``proof_maintenance``. Current GREEN, current closure, current impact
    required_tests, and critical related approval remain strictly enforced.
    """
    from . import evidence_validator as ev
    from .finding_closure import validate_persisted_batch_closure

    root = Path(root).absolute()
    if (
        not isinstance(finding, dict)
        or "proof_maintenance" not in finding
        or not isinstance(finding["proof_maintenance"], dict)
    ):
        _fail("PROOF_EVENT_CHAIN_INVALID")
    try:
        validate_resource("adversarial-finding.schema.json", finding)
    except ValidationError:
        _fail("PROOF_MAINTENANCE_INPUT_INVALID")
    if (
        finding.get("category") != "adversarial"
        or finding.get("status") not in {"VERIFIED", "CLOSED"}
    ):
        _fail("PROOF_MAINTENANCE_FINDING_INVALID")
    if finding.get("test") != finding["regression_test"]["path"]:
        _fail("REGRESSION_TEST_MISMATCH")

    # 1. Validate registered immutable history (origin RED at origin_head,
    #    historical rounds against each round's grant required_tests, accepted
    #    Decision snapshots, and existing directory identity premise).
    registered = history.validate_registered_history(
        root, finding, current_head=current_head
    )

    def _require_registered_pin(name: str, snap) -> None:
        key = "evidence/" + name
        if (
            key not in registered["sources"]
            or snap.content != registered["sources"][key]
            or [snap.device, snap.inode] != registered["identities"].get(key)
        ):
            _fail("PROOF_HISTORY_CHANGED")

    # 2. Validate current GREEN strictly at current_head / current_workspace.
    green_path, green_snapshot = _evidence_snapshot(
        root, finding["regression_test"]["green_evidence"]
    )
    _require_registered_pin(green_path.name, green_snapshot)
    green_record = _record(green_snapshot.content)
    if any(
        key in green_record and green_record[key] != finding.get("task_id")
        for key in ("task", "task_id")
    ):
        _fail("FINDING_TASK_MISMATCH")
    ev.validate_evidence(
        green_record,
        current_head=current_head,
        current_workspace=current_workspace,
        expected_success=True,
        require_current_workspace=True,
        require_test_execution=True,
        finding_id=finding["id"],
        test_id=finding["regression_test"]["path"],
    )

    # 3. Validate current closure strictly against CURRENT impact.
    kind = closure_proof_kind(finding)
    if kind == "batch":
        validate_persisted_batch_closure(
            root,
            finding,
            impact,
            current_head=current_head,
            current_workspace=current_workspace,
        )
        for item in finding["closure_evidence"]["receipts"]:
            member_path, member_snap = _evidence_snapshot(root, item["ref"])
            _require_registered_pin(member_path.name, member_snap)
    else:
        closure_path, closure_snapshot = _evidence_snapshot(root, finding["evidence"])
        _require_registered_pin(closure_path.name, closure_snapshot)
        closure_record = _record(closure_snapshot.content)
        if any(
            key in closure_record and closure_record[key] != finding.get("task_id")
            for key in ("task", "task_id")
        ):
            _fail("FINDING_TASK_MISMATCH")
        ev.validate_finding_closure_evidence(
            finding,
            closure_record,
            impact,
            current_head=current_head,
            current_workspace=current_workspace,
        )
