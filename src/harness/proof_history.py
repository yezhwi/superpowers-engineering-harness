"""Pure maintenance canonicalization and bounded snapshots, not proof authority.

History enrollment, accepted grants, ancestry and current execution validation
are separate owners. These utilities never publish, scan directories or grant
additional source-reading permissions.
"""

import base64
import json
import re
import sys
from copy import deepcopy
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

import yaml
from jsonschema import ValidationError

from . import source_access
from .evidence_validator import EvidenceValidationError, validate_evidence
from .finding_closure import (
    _pairs,
    _snapshot,
    closure_proof_kind,
    require_closure_sources,
)
from .git_query import run_git_query
from .schema_resources import validate_resource
from .source_access import RegularFileSnapshot, RegularFileTooLargeError

_FINDING_BYTES = 1024 * 1024
_EVENT_BYTES = 4 * 1024 * 1024
_CLOSURE_BYTES = 16 * 1024 * 1024
_HISTORY_BYTES = 32 * 1024 * 1024
_MAX_EVENTS = 64
_EVENT_REF = re.compile(r"proof-maintenance/[0-9a-f]{32}\.json")
_EVIDENCE_REF = re.compile(r"evidence/[^/\\\x00\r\n]+")


class ProofHistoryError(ValueError):
    """Stable maintenance utility refusal; legacy validator errors stay unchanged."""


def _fail(code):
    raise ProofHistoryError(code) from None


def _json_value(value):
    if type(value) in (str, bool, int, float) or value is None:
        return
    if type(value) is list:
        for item in value:
            _json_value(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _json_value(item)
        return
    _fail("PROOF_CANONICAL_INVALID")


def canonical_json(value: object) -> bytes:
    """Compact sorted-key UTF8, with no nonfinite values or key coercion."""
    try:
        _json_value(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError, UnicodeError):
        _fail("PROOF_CANONICAL_INVALID")


def _maintenance_preview_sha256(preview: dict) -> str:
    """Hash a closed preview; does not authenticate its external source facts."""
    try:
        raw = canonical_json(preview)
    except ProofHistoryError:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    if len(raw) > _EVENT_BYTES:
        _fail("PROOF_PAYLOAD_LIMIT")
    try:
        validate_resource("decision.schema.json", preview, definition="proofMaintenancePreview")
    except ValidationError:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    directory = preview["directory_before"]
    if (type(preview["version"]) is not int
            or (directory["state"] == "existing"
                and (type(directory["device"]) is not int or type(directory["inode"]) is not int))):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    for field in ("required_tests", "registered_receipts", "old_closure", "new_closure"):
        values = preview[field] if field == "required_tests" else [row["ref"] for row in preview[field]]
        if len(set(values)) != len(values) or values != sorted(values, key=lambda value: value.encode("utf-8")):
            _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    prior_refs = [row["ref"] for row in preview["prior_events"]]
    if len(set(prior_refs)) != len(prior_refs):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    required_hash = "sha256:" + sha256(canonical_json(preview["required_tests"])).hexdigest()
    if required_hash != preview["required_tests_sha256"]:
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    return "sha256:" + sha256(raw).hexdigest()


def _selected_maintenance_grant(record: dict, *, task_id: str, decision_id: str,
                                option_id: str | None = None) -> dict:
    """Consume a selected maintenance payload, never a publication grant."""
    try:
        raw = canonical_json(record)
    except ProofHistoryError:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    if len(raw) > _EVENT_BYTES:
        _fail("PROOF_PAYLOAD_LIMIT")
    try:
        validate_resource("decision.schema.json", record)
    except ValidationError:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    option_ids = [option["id"] for option in record["options"]]
    selected = record["selected"]
    if (len(set(option_ids)) != len(option_ids)
            or record["recommendation"]["option"] not in option_ids
            or selected is None or selected["option"] not in option_ids
            or record["id"] != decision_id or record["task_id"] != task_id
            or re.fullmatch(r"DEC-[0-9]+", record["id"]) is None
            or record["status"] != "ACCEPTED" or record["superseded_by"] is not None
            or not isinstance(record["accepted_at"], str) or not record["accepted_at"].strip()
            or record["constraints"] != [] or selected["decided_by"] != "user"
            or (option_id is not None and selected["option"] != option_id)):
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    source = ("accepted_recommendation" if selected["option"] == record["recommendation"]["option"]
              else "user_override")
    if selected["source"] != source:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    option = next(option for option in record["options"] if option["id"] == selected["option"])
    if set(option) != {"id", "description", "proof_maintenance_authorization"}:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    grant = option["proof_maintenance_authorization"]
    if type(grant["version"]) is not int or grant["preview"]["task_id"] != task_id:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    if _maintenance_preview_sha256(grant["preview"]) != grant["preview_sha256"]:
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    return deepcopy(grant)


def finding_output_bytes(finding: dict) -> bytes:
    """Remove exactly the newest event SHA, preserving all other Finding facts."""
    try:
        if not isinstance(finding, dict) or "proof_maintenance" not in finding:
            _fail("PROOF_OUTPUT_INVALID")
        validate_resource("adversarial-finding.schema.json", finding)
        projected = deepcopy(finding)
        del projected["proof_maintenance"]["events"][-1]["sha256"]
        return canonical_json(projected)
    except (ValidationError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        _fail("PROOF_OUTPUT_INVALID")


def canonical_closure_members(root: Path, refs: tuple[str, ...], *, kind: str) -> tuple[dict, ...]:
    """Reuse batch no-follow snapshots; this does not qualify execution receipts."""
    try:
        if (kind not in ("single", "batch") or not isinstance(refs, (list, tuple))
                or not (len(refs) == 1 if kind == "single" else 2 <= len(refs) <= 64)):
            _fail("FINDING_CLOSURE_FORMAT_INVALID")
        root = Path(root).absolute()
        root_identity = source_access.node_identity_beneath(root, root, node_kind="directory")
        rows, names, identities, total = [], set(), set(), 0
        prepared = {"sources": {}, "identities": {}}
        for reference in refs:
            path, snapshot = _snapshot(root, reference)
            identity = snapshot.device, snapshot.inode
            if path.name in names or identity in identities:
                _fail("BATCH_EVIDENCE_DUPLICATE")
            total += len(snapshot.content)
            if total > _CLOSURE_BYTES:
                _fail("BATCH_EVIDENCE_LIMIT")
            names.add(path.name)
            identities.add(identity)
            name = "evidence/" + path.name
            prepared["sources"][name] = snapshot.content
            prepared["identities"][name] = list(identity)
            rows.append({"ref": path.name, "sha256": "sha256:" + sha256(snapshot.content).hexdigest(),
                         "snapshot": snapshot})
        rows.sort(key=lambda row: row["ref"].encode("utf-8"))
        require_closure_sources(root, prepared)
        if source_access.node_identity_beneath(root, root, node_kind="directory") != root_identity:
            _fail("BATCH_EVIDENCE_CHANGED")
        return tuple(rows)
    except ProofHistoryError:
        raise
    except EvidenceValidationError as error:
        raise ProofHistoryError(str(error)) from None
    except RegularFileTooLargeError:
        _fail("BATCH_EVIDENCE_LIMIT")
    except (OSError, ValueError, TypeError, KeyError):
        _fail("BATCH_EVIDENCE_INVALID")


def _bounded_snapshot(root, path, limit):
    try:
        return source_access.read_regular_snapshot_beneath(path, root, max_bytes=limit)
    except RegularFileTooLargeError:
        _fail("PROOF_PAYLOAD_LIMIT")
    except (OSError, ValueError, TypeError):
        _fail("PROOF_SOURCE_INVALID")


def read_finding_snapshot(root: Path, path: Path) -> RegularFileSnapshot:
    """Selected Finding only; legacy filename case is not rewritten."""
    root, path = Path(root).absolute(), Path(path)
    if not path.is_absolute():
        path = root / path
    if path.parent != root / "findings" or path.suffix not in (".yaml", ".yml"):
        _fail("PROOF_FINDING_REFERENCE_INVALID")
    return _bounded_snapshot(root, path, _FINDING_BYTES)


def read_event_snapshot(root: Path, reference: str) -> RegularFileSnapshot:
    """One exact referenced event, not a directory read or evidence projection."""
    if not isinstance(reference, str) or _EVENT_REF.fullmatch(reference) is None:
        _fail("PROOF_EVENT_REFERENCE_INVALID")
    root = Path(root).absolute()
    return _bounded_snapshot(root, root / reference, _EVENT_BYTES)


class HistoryBudget:
    """Invocation-local accounting, called with already bounded source snapshots.

    Repeated roles may refer to one unchanged canonical file. Another spelling
    for that inode is an alias conflict, not a way to deduplicate proof members.
    No state or source authority is shared between validations.
    """

    def __init__(self):
        self._sources = {}
        self._identities = {}
        self._bytes = 0
        self._events = 0

    def add(self, reference: str, snapshot: RegularFileSnapshot) -> None:
        if not isinstance(reference, str):
            _fail("PROOF_HISTORY_REFERENCE_INVALID")
        event = _EVENT_REF.fullmatch(reference) is not None
        evidence = _EVIDENCE_REF.fullmatch(reference) is not None
        if (not event and not evidence) or reference in ("evidence/.", "evidence/.."):
            _fail("PROOF_HISTORY_REFERENCE_INVALID")
        if type(snapshot) is not RegularFileSnapshot:
            _fail("PROOF_HISTORY_SOURCE_INVALID")
        value = snapshot.device, snapshot.inode, snapshot.content
        previous = self._sources.get(reference)
        if previous is not None:
            if previous != value:
                _fail("PROOF_HISTORY_CHANGED")
            return
        identity = snapshot.device, snapshot.inode
        if identity in self._identities:
            _fail("PROOF_HISTORY_ALIAS")
        size = len(snapshot.content)
        if (size > _EVENT_BYTES or self._bytes + size > _HISTORY_BYTES
                or (event and self._events >= _MAX_EVENTS)):
            _fail("PROOF_HISTORY_LIMIT")
        self._sources[reference] = value
        self._identities[identity] = reference
        self._bytes += size
        self._events += int(event)

    @property
    def total_bytes(self) -> int:
        return self._bytes


def regression_file_snapshot(root: Path, node_id: str) -> dict:
    """Read the whole current file, never execute a node or normalize its bytes."""
    if not isinstance(node_id, str) or not node_id:
        _fail("PROOF_REGRESSION_REFERENCE_INVALID")
    filename = node_id.split("::", 1)[0]
    path = Path(filename)
    if (not filename or path.is_absolute() or ".." in path.parts
            or filename == "." or path.as_posix() != filename
            or any(char in filename for char in ("\\", "\0", "\r", "\n"))):
        _fail("PROOF_REGRESSION_REFERENCE_INVALID")
    repo = Path(root).absolute().parent
    # No additional regression-source quota was approved. Reuse stable fstat
    # and no-follow collection, without truncating to a receipt/Finding limit.
    snapshot = _bounded_snapshot(repo, repo / path, sys.maxsize)
    return {"path": filename, "sha256": "sha256:" + sha256(snapshot.content).hexdigest(),
            "snapshot": snapshot}


def _origin_query(repo, args):
    try:
        result = run_git_query(repo, args)
        if result.returncode != 0:
            _fail("PROOF_ORIGIN_UNRESOLVED")
        return result.stdout.decode("ascii").strip()
    except ProofHistoryError:
        raise
    except (OSError, ValueError):
        _fail("PROOF_ORIGIN_QUERY_INVALID")


def origin_commit(root: Path, origin_head: str, *, current_head: str) -> str:
    """Prove a canonical local origin commit is ancestor/equal, using read-only Git."""
    for head in (origin_head, current_head):
        if not isinstance(head, str) or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", head) is None:
            _fail("PROOF_ORIGIN_HEAD_INVALID")
    repo = Path(root).absolute().parent
    for head in (origin_head, current_head):
        if _origin_query(repo, ("rev-parse", "--verify", head + "^{commit}")) != head:
            _fail("PROOF_ORIGIN_UNRESOLVED")
    if _origin_query(repo, ("rev-parse", "HEAD")) != current_head:
        _fail("PROOF_CURRENT_HEAD_STALE")
    # For two commits, merge-base(origin,target)==origin iff origin is an
    # ancestor (including equality). Reuse the finite existing query primitive.
    if _origin_query(repo, ("merge-base", origin_head, current_head)) != origin_head:
        _fail("PROOF_ORIGIN_NOT_ANCESTOR")
    if _origin_query(repo, ("rev-parse", "HEAD")) != current_head:
        _fail("PROOF_CURRENT_HEAD_STALE")
    return origin_head


def _historical_references(finding, phase):
    regression = finding["regression_test"]
    if finding.get("test") != regression["path"]:
        _fail("REGRESSION_TEST_MISMATCH")
    if phase == "red":
        return [(regression["red_evidence"], None)]
    if phase == "green":
        history = _green_history(regression)
        refs = [regression["green_evidence"]]
        refs.extend(ref for item in history for ref in (item["previous"], item["current"]))
        return [(ref, None) for ref in refs]
    if closure_proof_kind(finding) == "single":
        return [(finding["evidence"], None)]
    return [(item["ref"], item["sha256"]) for item in finding["closure_evidence"]["receipts"]]


def _reference_name(reference):
    if not isinstance(reference, str) or not reference:
        _fail("PROOF_HISTORY_REFERENCE_INVALID")
    path = Path(reference)
    if len(path.parts) == 1 and not path.is_absolute() and path.suffix != ".json":
        return path.name + ".json"
    return path.name


def _reject_json_constant(_):
    _fail("PROOF_HISTORICAL_RECEIPT_INVALID")


def historical_receipt(root: Path, finding: dict, entry: dict, *, current_head: str,
                       phase: str, budget: HistoryBudget) -> dict:
    """Check pinned individual execution facts, not enrollment or closure authority.

    The caller must independently validate the registration's user authorization
    and original Finding snapshot. Historical closure coverage/critical approval
    are not certified here. A refusal aborts the invocation; do not reuse its
    partial budget to try alternative inputs. Current proof uses the unchanged
    current-HEAD/workspace validator, never this historical mode.
    """
    try:
        if phase not in ("red", "green", "closure") or not isinstance(budget, HistoryBudget):
            _fail("PROOF_HISTORY_CONTEXT_INVALID")
        root = Path(root).absolute()
        validate_resource("adversarial-finding.schema.json", finding)
        validate_resource(
            "finding-proof-maintenance-event.schema.json",
            entry,
            definition="registered_receipt",
        )
        expected = phase != "red"
        if entry["expected_success"] is not expected:
            _fail("EVIDENCE_RESULT_MISMATCH")
        task_before = _bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
        task = yaml.safe_load(task_before.content)
        task_id = task["task"]["id"]
        if (not isinstance(task_id, str) or re.fullmatch(r"TASK-[0-9]+", task_id) is None
                or finding.get("task_id") != task_id):
            _fail("FINDING_TASK_MISMATCH")
        selected = None
        for reference, pinned_sha in _historical_references(finding, phase):
            if _reference_name(reference) == entry["ref"]:
                selected = reference
                if pinned_sha is not None and pinned_sha != entry["sha256"]:
                    _fail("BATCH_EVIDENCE_CHANGED")
                break
        if selected is None:
            _fail("PROOF_HISTORY_REFERENCE_NOT_SELECTED")
        path, snapshot = _snapshot(root, selected)
        if path.name != entry["ref"] or "sha256:" + sha256(snapshot.content).hexdigest() != entry["sha256"]:
            _fail("PROOF_HISTORY_CHANGED")
        budget.add("evidence/" + path.name, snapshot)
        record = json.loads(snapshot.content.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_constant=_reject_json_constant)
        if not isinstance(record, dict):
            _fail("PROOF_HISTORICAL_RECEIPT_INVALID")
        if any(key in record and record[key] != task_id for key in ("task", "task_id")):
            _fail("FINDING_TASK_MISMATCH")
        validate_evidence(
            record, current_head=entry["head"], current_workspace=entry["workspace"],
            expected_success=expected, require_test_execution=True,
            finding_id=finding["id"] if phase != "closure" else None,
            test_id=finding["regression_test"]["path"] if phase != "closure" else None,
        )
        test = (record.get("test") or {}).get("node_id")
        if record.get("subject") != entry["subject"] or test != entry["test"]:
            _fail("PROOF_HISTORY_FACT_MISMATCH")
        if "sha256:" + sha256(canonical_json(record.get("test_execution"))).hexdigest() != entry["execution_sha256"]:
            _fail("PROOF_HISTORY_FACT_MISMATCH")
        origin_commit(root, entry["head"], current_head=current_head)
        require_closure_sources(root, {"sources": {"evidence/" + path.name: snapshot.content},
                                       "identities": {"evidence/" + path.name: [snapshot.device, snapshot.inode]}})
        if _bounded_snapshot(root, root / "current-task.yaml", sys.maxsize) != task_before:
            _fail("PROOF_HISTORY_CHANGED")
        return {"ref": path.name, "record": record, "snapshot": snapshot}
    except ProofHistoryError:
        raise
    except EvidenceValidationError as error:
        raise ProofHistoryError(str(error)) from None
    except (ValidationError, OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, yaml.YAMLError):
        _fail("PROOF_HISTORICAL_RECEIPT_INVALID")


def _registered_origin_receipts(root: Path, finding: dict, entries: list, *,
                                current_head: str, budget: HistoryBudget) -> dict:
    """Validate exact pre-maintenance sources, not historical impact coverage."""
    try:
        root = Path(root).absolute()
        task_before = _bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
        validate_resource("adversarial-finding.schema.json", finding)
        validate_resource(
            "finding-proof-maintenance-event.schema.json",
            entries,
            definition="registration",
        )
        if (finding.get("category") != "adversarial" or finding["status"] not in {"VERIFIED", "CLOSED"}
                or "proof_maintenance" in finding or not isinstance(budget, HistoryBudget)):
            _fail("PROOF_REGISTRATION_INVALID")
        history = _green_history(finding["regression_test"])
        greens = ([history[0]["previous"], *(item["current"] for item in history)] if history
                  else [finding["regression_test"]["green_evidence"]])
        roles = {"red": [finding["regression_test"]["red_evidence"]], "green": greens,
                 "closure": [ref for ref, _ in _historical_references(finding, "closure")]}
        expected = set()
        for references in roles.values():
            names = [_reference_name(ref) for ref in references]
            if len(names) != len(set(names)):
                _fail("PROOF_REGISTRATION_INVALID")
            expected.update(names)
        names = [entry["ref"] for entry in entries]
        if names != sorted(expected, key=lambda name: name.encode("utf-8")):
            _fail("PROOF_REGISTRATION_INVALID")
        by_name = {entry["ref"]: entry for entry in entries}
        kind = closure_proof_kind(finding)
        closure = canonical_closure_members(root, roles["closure"], kind=kind)
        if any(member["sha256"] != by_name[member["ref"]]["sha256"] for member in closure):
            _fail("PROOF_HISTORY_CHANGED")
        if kind == "batch":
            for member in closure:
                record = json.loads(member["snapshot"].content.decode("utf-8"), object_pairs_hook=_pairs,
                                    parse_constant=_reject_json_constant)
                if (not isinstance(record, dict) or record.get("scope") != "related"
                        or record.get("type") not in {"unit_test", "integration_test", "contract_test"}):
                    raise EvidenceValidationError("BATCH_EVIDENCE_SCOPE_INVALID")
        facts = {}
        for phase, references in roles.items():
            for ref in references:
                name = _reference_name(ref)
                result = historical_receipt(root, finding, by_name[name], current_head=current_head,
                                            phase=phase, budget=budget)
                if name in facts and result["snapshot"] != facts[name]["snapshot"]:
                    _fail("PROOF_HISTORY_CHANGED")
                facts[name] = result
        if any(member["snapshot"] != facts[member["ref"]]["snapshot"] for member in closure):
            _fail("PROOF_HISTORY_CHANGED")
        from .evidence_validator import _require_critical_related_approval

        scope = facts[closure[0]["ref"]]["record"].get("scope")
        if kind == "single" and scope is None:
            raise EvidenceValidationError("FINDING_SCOPE_MISSING")
        if kind == "batch" or scope == "related":
            _require_critical_related_approval(finding)
        require_closure_sources(root, {
            "sources": {"evidence/" + name: fact["snapshot"].content for name, fact in facts.items()},
            "identities": {"evidence/" + name: [fact["snapshot"].device, fact["snapshot"].inode]
                           for name, fact in facts.items()}})
        if _bounded_snapshot(root, root / "current-task.yaml", sys.maxsize) != task_before:
            _fail("PROOF_HISTORY_CHANGED")
        return facts
    except (ProofHistoryError, EvidenceValidationError):
        raise
    except (ValidationError, OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        _fail("PROOF_REGISTRATION_INVALID")


def _green_history(regression):
    history = regression.get("green_evidence_history", [])
    if (any(left["current"] != right["previous"] for left, right in pairwise(history))
            or (history and history[-1]["current"] != regression["green_evidence"])):
        _fail("FINDING_PROOF_HISTORY_INVALID")
    return history


def advance_green_history(regression: dict, old_ref: str, new_ref: str, *, refreshed_at: str) -> dict:
    """Pure transition; caller must already verify canonical file identities/bytes."""
    try:
        validate_resource(
            "adversarial-finding.schema.json",
            regression,
            property_name="regression_test",
        )
        _green_history(regression)
        for ref in (old_ref, new_ref):
            if (not isinstance(ref, str) or _EVIDENCE_REF.fullmatch("evidence/" + ref) is None
                    or Path(ref).suffix != ".json"):
                _fail("FINDING_PROOF_HISTORY_INVALID")
            ref.encode("utf-8")
        if (_reference_name(regression["green_evidence"]) != old_ref
                or not isinstance(refreshed_at, str) or not refreshed_at.strip()):
            _fail("FINDING_PROOF_HISTORY_INVALID")
        result = deepcopy(regression)
        if old_ref != new_ref:
            result.setdefault("green_evidence_history", []).append({
                "previous": regression["green_evidence"], "current": new_ref,
                "refreshed_at": refreshed_at})
            result["green_evidence"] = new_ref
        validate_resource(
            "adversarial-finding.schema.json",
            result,
            property_name="regression_test",
        )
        _green_history(result)
        return result
    except ProofHistoryError:
        raise
    except (ValidationError, ValueError, TypeError, KeyError, RecursionError):
        _fail("FINDING_PROOF_HISTORY_INVALID")


def _event_members(items):
    names = [item["ref"] for item in items]
    if len(set(names)) != len(names) or sorted(names, key=lambda name: name.encode("utf-8")) != names:
        _fail("PROOF_EVENT_MEMBERS_INVALID")
    return [{"ref": item["ref"], "sha256": item["sha256"]} for item in items]


def _decode_history_snapshot(encoded, *, limit, code):
    """Bound a decoded embedded buffer; it is not a new disk-budget source."""
    if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
        _fail(code)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, UnicodeError):
        _fail(code)
    if len(raw) > limit:
        _fail(code)
    return raw


def _history_snapshot_document(raw, *, code):
    """Strict UTF8 finite mapping without YAML duplicate-key normalization."""
    class SnapshotLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            self.flatten_mapping(node)
            result = {}
            for key_node, value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, str) or key in result:
                    _fail(code)
                result[key] = self.construct_object(value_node, deep=deep)
            return result

    try:
        document = yaml.load(raw.decode("utf-8"), Loader=SnapshotLoader)
        if not isinstance(document, dict):
            _fail(code)
        canonical_json(document)
        return document
    except (yaml.YAMLError, UnicodeError, TypeError, ValueError, RecursionError):
        _fail(code)


def _accepted_history_grant(event: dict) -> dict:
    """Consume pinned accepted bytes, not current authority or source facts."""
    try:
        validate_resource("finding-proof-maintenance-event.schema.json", event)
    except ValidationError:
        _fail("PROOF_MAINTENANCE_GRANT_INVALID")
    decision = event["decision"]
    raw = _decode_history_snapshot(decision["raw_base64"], limit=_EVENT_BYTES,
                                   code="PROOF_MAINTENANCE_GRANT_INVALID")
    if "sha256:" + sha256(raw).hexdigest() != decision["sha256"]:
        _fail("PROOF_EVENT_SNAPSHOT_INVALID")
    record = _history_snapshot_document(raw, code="PROOF_MAINTENANCE_GRANT_INVALID")
    grant = _selected_maintenance_grant(record, task_id=event["task_id"],
                                        decision_id=decision["id"], option_id=decision["option"])
    key = event["key_input"]
    if (key["decision"] != {name: decision[name] for name in ("id", "option", "sha256")}
            or key["preview_sha256"] != grant["preview_sha256"]
            or grant["preview"]["finding_id"] != event["finding_id"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    return grant


def _event_bindings(event):
    key = event["key_input"]
    for name in ("version", "operation_id", "task_id", "finding_id", "proof_kind"):
        if key[name] != event[name]:
            _fail("PROOF_EVENT_BINDING_INVALID")
    green = event["new_green"]
    if (key["green"] != {"ref": green["ref"], "sha256": green["sha256"]}
            or key["target_head"] != green["head"] or key["target_workspace"] != green["workspace"]
            or key["closure"] != _event_members(event["new_closure"])
            or key["decision"] != {name: event["decision"][name] for name in ("id", "option", "sha256")}
            or event["retry_key"] != "sha256:" + sha256(canonical_json(key)).hexdigest()):
        _fail("PROOF_EVENT_BINDING_INVALID")
    _event_members(event["old_closure"])
    if any(item["head"] != key["target_head"] or item["workspace"] != key["target_workspace"]
           for item in event["new_closure"]):
        _fail("PROOF_EVENT_BINDING_INVALID")
    if event["old_green"]["ref"] == green["ref"] and event["old_green"] != green:
        _fail("PROOF_EVENT_GREEN_REPLACED")
    decision = _decode_history_snapshot(event["decision"]["raw_base64"], limit=_EVENT_BYTES,
                                        code="PROOF_EVENT_SNAPSHOT_INVALID")
    before = _decode_history_snapshot(event["before_finding_base64"], limit=_FINDING_BYTES,
                                      code="PROOF_EVENT_SNAPSHOT_INVALID")
    if (len(before) > _FINDING_BYTES
            or "sha256:" + sha256(before).hexdigest() != event["before_finding_sha256"]
            or "sha256:" + sha256(decision).hexdigest() != event["decision"]["sha256"]):
        _fail("PROOF_EVENT_SNAPSHOT_INVALID")


def event_chain(root: Path, finding: dict, *, budget: HistoryBudget) -> tuple[dict, ...]:
    """Read explicit byte-bound chain structure, never certify authorization.

    Snapshot hashes are not trusted-origin enrollment, accepted Decision proof,
    semantic original-Finding validation, critical approval or v4 publication
    certification. The full historical owner must establish each independently.
    """
    try:
        if not isinstance(budget, HistoryBudget):
            _fail("PROOF_EVENT_CHAIN_INVALID")
        validate_resource("adversarial-finding.schema.json", finding)
        meta = finding["proof_maintenance"]
        rows, seen, previous = [], set(), None
        for index, ref in enumerate(meta["events"], 1):
            reference = ref["ref"]
            if reference in seen:
                _fail("PROOF_EVENT_DUPLICATE")
            seen.add(reference)
            snapshot = read_event_snapshot(root, reference)
            if "sha256:" + sha256(snapshot.content).hexdigest() != ref["sha256"]:
                _fail("PROOF_EVENT_CHANGED")
            budget.add(reference, snapshot)
            event = json.loads(snapshot.content.decode("utf-8"), object_pairs_hook=_pairs,
                               parse_constant=lambda _: _fail("PROOF_EVENT_CHAIN_INVALID"))
            validate_resource("finding-proof-maintenance-event.schema.json", event)
            if canonical_json(event) != snapshot.content:
                _fail("PROOF_EVENT_NONCANONICAL")
            if (event["sequence"] != index or event["operation_id"] != Path(reference).stem
                    or event["origin"] != meta["origin"]
                    or event["previous_event"] != previous
                    or event["task_id"] != finding.get("task_id")
                    or event["finding_id"] != finding["id"] or event["finding_status"] != finding["status"]):
                _fail("PROOF_EVENT_CHAIN_INVALID")
            if index == 1:
                if (event["operation_id"] != meta["origin"]["operation_id"]
                        or event["before_finding_sha256"] != meta["origin"]["finding_sha256"]):
                    _fail("PROOF_EVENT_ORIGIN_INVALID")
            else:
                last = rows[-1]["event"]
                if (event["old_green"] != last["new_green"] or event["old_closure"] != last["new_closure"]
                        or event["proof_kind"] != last["proof_kind"]
                        or event["immutable_finding_sha256"] != last["immutable_finding_sha256"]):
                    _fail("PROOF_EVENT_CHAIN_INVALID")
            _event_bindings(event)
            rows.append({"ref": reference, "event": event, "snapshot": snapshot})
            previous = ref
        if not rows or "sha256:" + sha256(finding_output_bytes(finding)).hexdigest() != rows[-1]["event"]["output_finding_sha256"]:
            _fail("PROOF_EVENT_OUTPUT_MISMATCH")
        for row in rows:
            if read_event_snapshot(root, row["ref"]) != row["snapshot"]:
                _fail("PROOF_EVENT_CHANGED")
        return tuple(rows)
    except ProofHistoryError:
        raise
    except EvidenceValidationError as error:
        raise ProofHistoryError(str(error)) from None
    except (ValidationError, OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        _fail("PROOF_EVENT_CHAIN_INVALID")


def _immutable_finding_bytes(finding):
    kind = closure_proof_kind(finding)
    value = deepcopy(finding)
    for name in ("proof_maintenance", "evidence", "closure_evidence"):
        value.pop(name, None)
    for name in ("green_evidence", "green_evidence_history"):
        value["regression_test"].pop(name, None)
    # A wrapper avoids overwriting an unknown legacy field with our kind tag.
    return canonical_json({"proof_kind": kind, "finding": value})


def _require_old_closure(before, event):
    kind = closure_proof_kind(before)
    if kind != event["proof_kind"]:
        _fail("PROOF_FINDING_FORMAT_CHANGED")
    declared = _event_members(event["old_closure"])
    if kind == "single":
        if len(declared) != 1 or _reference_name(before["evidence"]) != declared[0]["ref"]:
            _fail("PROOF_FINDING_CLOSURE_MISMATCH")
        return
    original = before["closure_evidence"]["receipts"]
    # Legacy batches may preserve caller order, but stored refs/SHA remain exact.
    if any(item["ref"] != _reference_name(item["ref"]) for item in original):
        _fail("PROOF_FINDING_CLOSURE_MISMATCH")
    ordered = sorted(original, key=lambda item: item["ref"].encode("utf-8"))
    if len({item["ref"] for item in ordered}) != len(ordered) or ordered != declared:
        _fail("PROOF_FINDING_CLOSURE_MISMATCH")


def replay_finding_history(root: Path, finding: dict, *, budget: HistoryBudget) -> dict:
    """Replay only permitted Finding deltas, without authenticating their grant.

    Original/current receipt facts, accepted legacy-origin authorization and
    critical closure policy remain separate mandatory checks. Matching bytes
    and semantic replay alone do not establish trusted historical provenance.
    """
    try:
        rows = event_chain(root, finding, budget=budget)
        immutable = _immutable_finding_bytes(finding)
        immutable_sha = "sha256:" + sha256(immutable).hexdigest()
        before_findings, previous_after = [], None
        for index, row in enumerate(rows):
            event = row["event"]
            raw = _decode_history_snapshot(event["before_finding_base64"], limit=_FINDING_BYTES,
                                           code="PROOF_FINDING_SNAPSHOT_INVALID")
            before = _history_snapshot_document(raw, code="PROOF_FINDING_SNAPSHOT_INVALID")
            validate_resource("adversarial-finding.schema.json", before)
            if _immutable_finding_bytes(before) != immutable or event["immutable_finding_sha256"] != immutable_sha:
                _fail("PROOF_FINDING_IMMUTABLE_CHANGED")
            if index == 0:
                if "proof_maintenance" in before:
                    _fail("PROOF_FINDING_ORIGIN_INVALID")
            elif canonical_json(before) != canonical_json(previous_after):
                _fail("PROOF_FINDING_SNAPSHOT_MISMATCH")
            if _reference_name(before["regression_test"]["green_evidence"]) != event["old_green"]["ref"]:
                _fail("PROOF_FINDING_GREEN_MISMATCH")
            _require_old_closure(before, event)
            after = deepcopy(before)
            after["regression_test"] = advance_green_history(
                before["regression_test"], event["old_green"]["ref"], event["new_green"]["ref"],
                refreshed_at=event["maintained_at"],
            )
            new_pairs = _event_members(event["new_closure"])
            if event["proof_kind"] == "single":
                after["evidence"] = new_pairs[0]["ref"]
            else:
                after["closure_evidence"] = {"version": 1, "receipts": new_pairs}
            after["proof_maintenance"] = {
                "version": 1, "origin": deepcopy(finding["proof_maintenance"]["origin"]),
                "events": deepcopy(finding["proof_maintenance"]["events"][:index + 1]),
            }
            if "sha256:" + sha256(finding_output_bytes(after)).hexdigest() != event["output_finding_sha256"]:
                _fail("PROOF_FINDING_OUTPUT_MISMATCH")
            before_findings.append(before)
            previous_after = after
        if canonical_json(previous_after) != canonical_json(finding):
            _fail("PROOF_FINDING_OUTPUT_MISMATCH")
        for row in rows:
            if read_event_snapshot(root, row["ref"]) != row["snapshot"]:
                _fail("PROOF_EVENT_CHANGED")
        return {"origin_finding": before_findings[0], "before_findings": tuple(before_findings), "events": rows}
    except ProofHistoryError:
        raise
    except EvidenceValidationError as error:
        raise ProofHistoryError(str(error)) from None
    except (ValidationError, ValueError, TypeError, KeyError, IndexError, RecursionError, yaml.YAMLError):
        _fail("PROOF_FINDING_HISTORY_INVALID")


def _new_history_receipt(root, finding, descriptor, *, phase, current_head, budget):
    """Qualify a round's exact new receipt, without inventing execution facts."""
    try:
        path, snapshot = _snapshot(root, descriptor["ref"])
        if (path.name != descriptor["ref"]
                or "sha256:" + sha256(snapshot.content).hexdigest() != descriptor["sha256"]):
            _fail("PROOF_HISTORY_CHANGED")
        record = json.loads(snapshot.content.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_constant=_reject_json_constant)
        if not isinstance(record, dict):
            _fail("PROOF_HISTORICAL_RECEIPT_INVALID")
        entry = {**descriptor, "expected_success": True, "subject": record.get("subject"),
                 "test": (record.get("test") or {}).get("node_id"),
                 "execution_sha256": "sha256:" + sha256(canonical_json(record.get("test_execution"))).hexdigest()}
        fact = historical_receipt(root, finding, entry, current_head=current_head, phase=phase, budget=budget)
        if fact["snapshot"] != snapshot:
            _fail("PROOF_HISTORY_CHANGED")
        return fact
    except (ProofHistoryError, EvidenceValidationError):
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        _fail("PROOF_HISTORICAL_RECEIPT_INVALID")


def _require_history_preview(event, before, preview, registration, prior, previous_preview):
    """Reconstruct event-derived fields; historical declarations stay pinned."""
    directory = preview["directory_before"]
    if (directory["state"] == "existing"
            and [directory["device"], directory["inode"]] != event["directory_identity"]):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")
    expected = {
        "version": 1, "operation_id": event["operation_id"], "task_id": event["task_id"],
        "finding_id": event["finding_id"], "finding_status": event["finding_status"],
        "before_finding_sha256": event["before_finding_sha256"],
        "immutable_finding_sha256": event["immutable_finding_sha256"], "origin": event["origin"],
        "prior_events": prior, "registered_receipts": registration,
        "old_green": event["old_green"], "new_green": event["new_green"],
        "proof_kind": event["proof_kind"], "old_closure": event["old_closure"],
        "new_closure": event["new_closure"], "target_head": event["key_input"]["target_head"],
        "target_workspace": event["key_input"]["target_workspace"],
        # Accepted historical declarations are not remeasured against today's
        # directory/impact/source tree. Their hashes remain bound to key_input.
        "directory_before": directory, "required_tests": preview["required_tests"],
        "required_tests_sha256": event["key_input"]["required_tests_sha256"],
        "regression_test": before["regression_test"]["path"],
        "regression_file_sha256": event["key_input"]["regression_file_sha256"],
        "previous_regression_file_sha256": (None if previous_preview is None
                                            else previous_preview["regression_file_sha256"]),
        "reason": event["reason"], "source_review": {"legacy_sources_and_scenario_confirmed": True,
                                                      "current_test_scenario_confirmed": True}}
    if canonical_json(preview) != canonical_json(expected):
        _fail("PROOF_MAINTENANCE_PREVIEW_MISMATCH")


def validate_registered_history(root: Path, finding: dict, *, current_head: str) -> dict:
    """Validate explicit authorized history; never certify current Gate coverage."""
    try:
        root = Path(root).absolute()
        identity = source_access.node_identity_beneath(root, root, node_kind="directory")
        task = _bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
        budget = HistoryBudget()
        history = replay_finding_history(root, finding, budget=budget)
        if finding.get("category") != "adversarial" or finding["status"] not in {"VERIFIED", "CLOSED"}:
            _fail("PROOF_REGISTRATION_INVALID")
        rows = history["events"]
        if any(type(value) is not int for row in rows
               for value in (row["event"]["version"], row["event"]["sequence"], row["event"]["key_input"]["version"],
                             *row["event"]["directory_identity"])):
            _fail("PROOF_EVENT_CHAIN_INVALID")
        registration = rows[0]["event"]["registered_receipts"]
        grants = tuple(_accepted_history_grant(row["event"]) for row in rows)
        facts = _registered_origin_receipts(root, history["origin_finding"], registration,
                                            current_head=current_head, budget=budget)
        snapshots = {"current-task.yaml": task}
        snapshots.update({row["ref"]: row["snapshot"] for row in rows})
        snapshots.update({"evidence/" + name: fact["snapshot"] for name, fact in facts.items()})
        previous_preview = None
        for index, (row, grant) in enumerate(zip(rows, grants, strict=True)):
            event, preview = row["event"], grant["preview"]
            before = history["before_findings"][index]
            after = history["before_findings"][index + 1] if index + 1 < len(rows) else finding
            _require_history_preview(event, before, preview, registration,
                                     finding["proof_maintenance"]["events"][:index], previous_preview)
            for descriptor in [event["old_green"], *event["old_closure"]]:
                fact = facts.get(descriptor["ref"])
                if fact is None:
                    _fail("PROOF_HISTORY_REFERENCE_NOT_SELECTED")
                record = fact["record"]
                actual = {"ref": fact["ref"], "sha256": "sha256:" + sha256(fact["snapshot"].content).hexdigest(),
                          "head": record["commit"], "workspace": record["workspace_fingerprint"]}
                if descriptor != actual:
                    _fail("PROOF_HISTORY_FACT_MISMATCH")
            members = canonical_closure_members(root, [item["ref"] for item in event["new_closure"]],
                                                 kind=event["proof_kind"])
            if [{"ref": m["ref"], "sha256": m["sha256"]} for m in members] != _event_members(event["new_closure"]):
                _fail("PROOF_HISTORY_CHANGED")
            green = _new_history_receipt(root, after, event["new_green"], phase="green",
                                         current_head=current_head, budget=budget)
            from .evidence_validator import (
                validate_finding_closure_batch,
                validate_finding_closure_evidence,
            )

            policy = {"impact": {"required_tests": preview["required_tests"]}}
            proof_records = [json.loads(member["snapshot"].content.decode("utf-8"), object_pairs_hook=_pairs,
                                        parse_constant=_reject_json_constant) for member in members]
            context = {"current_head": preview["target_head"], "current_workspace": preview["target_workspace"]}
            if event["proof_kind"] == "single":
                validate_finding_closure_evidence(before, proof_records[0], policy, **context)
            else:
                validate_finding_closure_batch(before, proof_records, policy, **context)
            loaded = [green]
            for descriptor, member in zip(event["new_closure"], members, strict=True):
                fact = _new_history_receipt(root, after, descriptor, phase="closure",
                                            current_head=current_head, budget=budget)
                if fact["snapshot"] != member["snapshot"]:
                    _fail("PROOF_HISTORY_CHANGED")
                loaded.append(fact)
            for fact in loaded:
                name = fact["ref"]
                if name in facts and fact["snapshot"] != facts[name]["snapshot"]:
                    _fail("PROOF_HISTORY_CHANGED")
                facts[name] = fact
                snapshots["evidence/" + name] = fact["snapshot"]
            previous_preview = preview
        for name, snapshot in snapshots.items():
            if name.startswith("proof-maintenance/"):
                actual = read_event_snapshot(root, name)
            else:
                actual = _bounded_snapshot(root, root / name, sys.maxsize if name == "current-task.yaml" else _EVENT_BYTES)
            if actual != snapshot:
                _fail("PROOF_HISTORY_CHANGED")
        if source_access.node_identity_beneath(root, root, node_kind="directory") != identity:
            _fail("PROOF_HISTORY_CHANGED")
        origin_commit(root, current_head, current_head=current_head)
        return {**history, "grants": grants,
                "sources": {name: snapshot.content for name, snapshot in snapshots.items()},
                "identities": {name: [snapshot.device, snapshot.inode] for name, snapshot in snapshots.items()}}
    except (ProofHistoryError, EvidenceValidationError):
        raise
    except (ValidationError, OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        _fail("PROOF_REGISTERED_HISTORY_INVALID")
