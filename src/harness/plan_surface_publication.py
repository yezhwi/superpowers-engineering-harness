"""Versioned append publication API; CLI surface publication stays off.

The existing ordinary-file journal owns durability and inode-preserving abort.
Only plan.yaml and plan-execution.yaml are publication members. Audit snapshots
record local accepted authority; they are not signatures against ledger owners.
"""

import base64
import json
import re
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import yaml
from jsonschema import ValidationError

from . import publication_journal, source_access
from .plan_execution import (
    append_plan_transition,
    replay_plan_execution,
    semantic_plan_fingerprint,
)
from .plan_surface_append import (
    PlanSurfaceAppendError,
    _authority,
    _digest,
    _load,
    _paths,
    _require,
    _selected_authority,
    _source,
    _source_row,
    preview_surface_append,
)
from .schema_resources import validate_resource
from .transaction_recovery import publication_admission

_MEMBERS = ("plan-execution.yaml", "plan.yaml")


@dataclass
class SurfaceAppendOutcome:
    """This invocation's writes, not the commit observed by a read-only retry."""
    committed: bool = False
    publication_id: str | None = None


def _encode(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _snapshot(raw, identity=None):
    value = {"raw_base64": base64.b64encode(raw).decode("ascii"), "sha256": "sha256:" + sha256(raw).hexdigest()}
    if identity is not None:
        value.update(device=identity.device, inode=identity.inode)
    return value


def _blob(value, *, identity=False):
    keys = {"raw_base64", "sha256"} | ({"device", "inode"} if identity else set())
    _require(isinstance(value, dict) and set(value) == keys, "PLAN_SURFACE_HISTORY_INVALID")
    if identity:
        _require(type(value["device"]) is int and value["device"] >= 0
                 and type(value["inode"]) is int and value["inode"] > 0, "PLAN_SURFACE_HISTORY_INVALID")
    raw = base64.b64decode(value["raw_base64"], validate=True)
    _require(len(raw) <= 4 * 1024 * 1024 and "sha256:" + sha256(raw).hexdigest() == value["sha256"],
             "PLAN_SURFACE_HISTORY_INVALID")
    return raw, _load(raw)


def _request(preview_sha256, authority):
    return _digest({"preview_sha256": preview_sha256, "authority": authority})


def _result(plan, execution, digest):
    return {"status": "COMMITTED", "request_sha256": digest, "sequence": execution["sequence"],
            "plan_fingerprint": semantic_plan_fingerprint(plan)}


def _check_sources(root, snapshots, *, exclude=()):
    for name, expected in snapshots.items():
        if name not in exclude:
            _require(_source(root, name) == expected, "PLAN_APPEND_SOURCE_CHANGED")


def _history(root, plan_raw, execution_raw):
    """Check captured authority and per-version facts, never current Decisions."""
    plan, execution = _load(plan_raw), _load(execution_raw)
    _require(execution_raw == _encode(execution), "PLAN_SURFACE_HISTORY_INVALID")
    _require(type(execution.get("version")) is int and execution["version"] == 3,
             "PLAN_SURFACE_VERSION_UNSUPPORTED")
    replay = replay_plan_execution(plan, execution)
    _require(not replay.issues, "PLAN_SURFACE_HISTORY_INVALID")
    validate_resource("plan-execution.schema.json", execution)
    before_plan_raw, current_plan = _blob(execution["base"]["plan"])
    before_execution_raw, virtual = _blob(execution["base"]["execution"])
    identity = source_access.node_identity_beneath(root, root, node_kind="directory")["identity"]
    rounds = []
    for index, event in enumerate(execution["events"]):
        if event["action"] == "APPEND_SURFACES":
            after_raw, after_plan, facts = _round_authority(
                execution, event, before_plan_raw, before_execution_raw, identity)
            rounds.append(facts)
            before_plan_raw, current_plan = after_raw, after_plan
            virtual["plan"]["fingerprint"] = semantic_plan_fingerprint(current_plan)
        else:
            virtual = append_plan_transition(current_plan, virtual, event["transition"])
        # The native writer emits canonical JSON, so reconstruct the complete
        # prior log, including its old projection/header, not merely event hashes.
        prefix = {**execution, "events": execution["events"][:index + 1],
                  "sequence": event["sequence"], "items": virtual["items"],
                  "plan": {"path": ".harness/plan.yaml", "fingerprint": semantic_plan_fingerprint(current_plan)}}
        before_execution_raw = _encode(prefix)
    _require(bool(rounds) and before_plan_raw == plan_raw, "PLAN_SURFACE_HISTORY_INVALID")
    return plan, execution, {**rounds[-1], "rounds": rounds}


def _round_authority(execution, event, before_plan_raw, before_execution_raw, identity):
    before_plan, before_execution = _load(before_plan_raw), _load(before_execution_raw)
    _require(event["action"] == "APPEND_SURFACES" and isinstance(event.get("authorization"), dict)
             and set(event["authorization"]) == {"task", "decision"}, "PLAN_SURFACE_HISTORY_INVALID")
    auth = event["authorization"]
    _, task = _blob(auth["task"], identity=True)
    validate_resource("task.schema.json", task)
    decision_raw, record = _blob(auth["decision"])
    receipt = event["decision_receipt"]
    _require(receipt["sha256"] == auth["decision"]["sha256"], "PLAN_SURFACE_HISTORY_INVALID")
    selected = record.get("selected") or {}
    option = next(option for option in record["options"] if option["id"] == selected.get("option"))
    grant = option["plan_surface_authorization"]
    body, preview_digest = grant["preview"], grant["preview_sha256"]
    option_id = _selected_authority(record, execution["task_id"], body, preview_digest, receipt["decision_id"])
    _require(task["task"]["id"] == execution["task_id"] and task["state"] == "IMPLEMENTING"
             and task.get("plan_reconciliation", {}).get("enabled") is True
             and task["plan_reconciliation"].get("mode") == "task_and_final", "PLAN_SURFACE_HISTORY_INVALID")
    _require(body["harness_identity"] == identity and body["task_id"] == execution["task_id"]
             and body["item_id"] == event["item"]
             and body["task_source"] == {key: auth["task"][key] for key in ("sha256", "device", "inode")}
             and body["plan_source"]["sha256"] == "sha256:" + sha256(before_plan_raw).hexdigest()
             and body["execution_source"]["sha256"] == "sha256:" + sha256(before_execution_raw).hexdigest()
             and body["plan_fingerprint"] == semantic_plan_fingerprint(before_plan)
             and body["execution_version"] == before_execution["version"]
             and body["sequence"] == before_execution["sequence"], "PLAN_SURFACE_HISTORY_INVALID")
    after_plan_raw, after_plan = _blob(event["plan"])
    old_item = next(item for item in before_plan["items"] if item["id"] == event["item"])
    new_item = next(item for item in after_plan["items"] if item["id"] == event["item"])
    _require(new_item["surfaces"][len(old_item.get("surfaces", [])):] == body["append_surfaces"],
             "PLAN_SURFACE_HISTORY_INVALID")
    authority = {"decision_id": receipt["decision_id"], "option": option_id,
                 "sha256": "sha256:" + sha256(decision_raw).hexdigest()}
    last = {"preview": body, "preview_sha256": preview_digest, "authority": authority,
            "request_sha256": _request(preview_digest, authority)}
    return after_plan_raw, after_plan, last


def validate_published_append(root: Path) -> dict:
    """Read all published rounds, with immutable accepted snapshots."""
    try:
        root = Path(root).absolute()
        sources = {name: _source(root, name) for name in (*_MEMBERS, "current-task.yaml")}
        plan, execution, last = _history(root, sources["plan.yaml"].content, sources["plan-execution.yaml"].content)
        task = _load(sources["current-task.yaml"].content)
        validate_resource("task.schema.json", task)
        _require(task["task"]["id"] == execution["task_id"], "PLAN_SURFACE_HISTORY_INVALID")
        _check_sources(root, sources)
        _require(source_access.node_identity_beneath(root, root, node_kind="directory")["identity"]
                 == last["preview"]["harness_identity"], "PLAN_APPEND_SOURCE_CHANGED")
        return {"plan": plan, "execution": execution, **last}
    except PlanSurfaceAppendError:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, StopIteration, RecursionError,
            ValidationError, yaml.YAMLError):
        raise PlanSurfaceAppendError("PLAN_SURFACE_HISTORY_INVALID") from None


def _check_published(root, payloads, snapshots, operation, body, observations):
    _check_sources(root, snapshots, exclude=_MEMBERS)
    for member in operation.document["members"]:
        actual = _source(root, member["path"])
        _require(actual.content == payloads[member["path"]] and
                 [actual.device, actual.inode] == member["candidate"], "PLAN_APPEND_SOURCE_CHANGED")
    _require(operation.document["root"] == body["harness_identity"], "PLAN_APPEND_SOURCE_CHANGED")
    task = _load(snapshots["current-task.yaml"].content)
    _require(_paths(root, body["append_surfaces"], task) == observations, "PLAN_APPEND_SOURCE_CHANGED")
    _history(root, payloads["plan.yaml"], payloads["plan-execution.yaml"])


def _retry(root, item_id, surfaces, reason, preview_sha256, decision_id):
    initial = {name: _source(root, name) for name in (*_MEMBERS, "current-task.yaml")}
    published = validate_published_append(root)
    committed_round = next((row for row in published["rounds"]
                            if row["preview_sha256"] == preview_sha256
                            and row["authority"]["decision_id"] == decision_id), None)
    _require(committed_round is not None, "PLAN_SURFACE_PREVIEW_MISMATCH")
    body, previous = committed_round["preview"], committed_round["authority"]
    _require(preview_sha256 == published["preview_sha256"] and decision_id == previous["decision_id"]
             and item_id == body["item_id"] and reason == body["reason"]
             and isinstance(surfaces, (tuple, list)) and len(surfaces) == len(set(surfaces))
             and sorted(surfaces, key=lambda path: path.encode("utf-8")) == body["append_surfaces"],
             "PLAN_SURFACE_PREVIEW_MISMATCH")
    snapshots = {}

    def read(name):
        actual = _source(root, name)
        snapshots[name] = actual
        return actual, _load(actual.content)

    task_source, task = read("current-task.yaml")
    _require(_source_row(task_source) == body["task_source"] and task["state"] == "IMPLEMENTING",
             "PLAN_APPEND_SOURCE_CHANGED")
    current = _authority(read, body["task_id"], body, preview_sha256, decision_id)
    _require(current == previous, "PLAN_SURFACE_PREVIEW_MISMATCH")
    _paths(root, surfaces, task)
    _check_sources(root, snapshots)
    _check_sources(root, initial)
    _require(source_access.node_identity_beneath(root, root, node_kind="directory")["identity"]
             == body["harness_identity"], "PLAN_APPEND_SOURCE_CHANGED")
    return _result(published["plan"], published["execution"], committed_round["request_sha256"])


def apply_surface_append(root: Path, item_id: str, surfaces: tuple[str, ...], *, reason: str,
                         preview_sha256: str, decision_id: str,
                         outcome: SurfaceAppendOutcome | None = None) -> dict:
    """API-only source-bound append or committed retry; never auto-accept."""
    root = Path(root).absolute()
    outcome = outcome if outcome is not None else SurfaceAppendOutcome()
    outcome.committed, outcome.publication_id = False, None
    result = None
    retirement_pending = None
    try:
        with publication_admission(root):
            if _load(_source(root, "plan-execution.yaml").content).get("version") == 3:
                existing = validate_published_append(root)
                if any(row["preview_sha256"] == preview_sha256 for row in existing["rounds"]):
                    return _retry(root, item_id, surfaces, reason, preview_sha256, decision_id)
            checked = preview_surface_append(root, item_id, surfaces, reason=reason, decision_id=decision_id)
            _require(checked["preview_sha256"] == preview_sha256 and checked["authorization"] is not None,
                     "PLAN_SURFACE_PREVIEW_MISMATCH")
            body, authority = checked["preview"], checked["authorization"]
            names = (*_MEMBERS, "current-task.yaml", "decisions/" + decision_id + ".yaml", "decisions/index.yaml")
            sources = {name: _source(root, name) for name in names}
            for name, key in (("plan.yaml", "plan_source"), ("plan-execution.yaml", "execution_source"),
                              ("current-task.yaml", "task_source")):
                _require(_source_row(sources[name]) == body[key], "PLAN_APPEND_SOURCE_CHANGED")
            _require(_source_row(sources[names[3]])["sha256"] == authority["sha256"], "PLAN_APPEND_SOURCE_CHANGED")

            def captured(name):
                value = sources[name]
                return value, _load(value.content)

            _require(_authority(captured, body["task_id"], body, preview_sha256, decision_id) == authority,
                     "PLAN_APPEND_SOURCE_CHANGED")
            task = _load(sources["current-task.yaml"].content)
            observations = _paths(root, surfaces, task)
            plan = _load(sources["plan.yaml"].content)
            execution = _load(sources["plan-execution.yaml"].content)
            after = deepcopy(plan)
            next(item for item in after["items"] if item["id"] == item_id).setdefault("surfaces", []).extend(body["append_surfaces"])
            plan_bytes = _encode(after)
            event = {"action": "APPEND_SURFACES", "sequence": execution["sequence"] + 1, "item": item_id,
                     "before_fingerprint": body["plan_fingerprint"], "plan": _snapshot(plan_bytes),
                     "decision_receipt": {"decision_id": decision_id, "sha256": authority["sha256"],
                                          "task_id": body["task_id"], "status": "ACCEPTED"},
                     "authorization": {"task": _snapshot(sources["current-task.yaml"].content, sources["current-task.yaml"]),
                                       "decision": _snapshot(sources[names[3]].content)}}
            versioned = {"version": 3, "task_id": body["task_id"], "base": {
                "plan": _snapshot(sources["plan.yaml"].content), "execution": _snapshot(sources["plan-execution.yaml"].content)},
                "plan": {"path": ".harness/plan.yaml", "fingerprint": semantic_plan_fingerprint(after)},
                "items": deepcopy(execution["items"]), "sequence": event["sequence"], "events": [event]}
            if execution["version"] == 3:
                versioned = deepcopy(execution)
                versioned["events"].append(event)
                versioned["sequence"] = event["sequence"]
                versioned["plan"]["fingerprint"] = semantic_plan_fingerprint(after)
            payloads = {"plan.yaml": plan_bytes, "plan-execution.yaml": _encode(versioned)}
            _require(all(len(value) <= 4 * 1024 * 1024 for value in payloads.values()), "PLAN_APPEND_SOURCE_INVALID")
            _history(root, plan_bytes, payloads["plan-execution.yaml"])
            _check_sources(root, sources)
            members = tuple(publication_journal.Member(name, sources[name].content, payloads[name]) for name in _MEMBERS)
            with publication_journal.prepare(root, members) as operation:
                outcome.publication_id = operation.document["id"]
                try:
                    _require(operation.document["root"] == body["harness_identity"], "PLAN_APPEND_SOURCE_CHANGED")
                    # prepare pins actual originals. Compare identities, not just
                    # byte preconditions, before any canonical exchange occurs.
                    for member in operation.document["members"]:
                        source = sources[member["path"]]
                        _require(member["original"] == [source.device, source.inode], "PLAN_APPEND_SOURCE_CHANGED")
                    _check_sources(root, sources)
                    operation.apply()
                    _check_published(root, payloads, sources, operation, body, observations)
                    result = _result(after, versioned, _request(preview_sha256, authority))
                    try:
                        operation.commit()
                    finally:
                        outcome.committed = operation.document["state"] == "COMMITTED"
                        if outcome.committed:
                            if operation.finished:
                                retirement_pending = False
                            else:
                                # _finish can fail before OR after moving the
                                # active record. Observe that exact name while
                                # still holding the owner lock and directory FD.
                                # Probe failure must not replace the commit error
                                # or invent a recovery/inspection classification.
                                with suppress(OSError):
                                    retirement_pending = publication_journal.child_identity(
                                        operation.fds["active"], outcome.publication_id + ".json") is not None
                except BaseException:
                    if operation.document["state"] not in {"COMMITTED", "ABORTED"}:
                        with suppress(BaseException):
                            operation.abort()
                    raise
        return result
    except OSError:
        if outcome.committed and result is not None and retirement_pending is not None:
            requirement = "recovery_required" if retirement_pending else "inspection_required"
            return {**result, requirement: True, "publication_id": outcome.publication_id,
                    "post_commit_error": "PLAN_SURFACE_PUBLICATION_TEARDOWN_FAILED"}
        raise
    except PlanSurfaceAppendError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, StopIteration, RecursionError,
            ValidationError, yaml.YAMLError):
        raise PlanSurfaceAppendError("PLAN_APPEND_SOURCE_INVALID") from None


def _recover_surface_append(root: Path, publication_id: str) -> None:
    """Explicit, exact-ID recovery; never recover unrelated pending operations."""
    from .telemetry_lock import telemetry_lock
    from .transaction_recovery import pending_publication_paths
    root = Path(root).absolute()
    _require(isinstance(publication_id, str) and re.fullmatch(r"[a-f0-9]{32}", publication_id) is not None,
             "PLAN_SURFACE_RECOVERY_BLOCKED")
    with telemetry_lock(root):
        path = root / ".transactions" / (publication_id + ".json")
        _require(pending_publication_paths(root) == [path], "PLAN_SURFACE_RECOVERY_BLOCKED")
        document = json.loads(_source(root, path.relative_to(root).as_posix()).content)
        publication_journal._validate(document)
        _require(document["id"] == publication_id and document["root_path"] == str(root)
                 and len(document["members"]) == 2
                 and {row["path"] for row in document["members"]} == set(_MEMBERS), "PLAN_SURFACE_RECOVERY_BLOCKED")
        index = next(index for index, member in enumerate(document["members"]) if member["path"] == "plan-execution.yaml")
        member = document["members"][index]
        candidate = None
        for name in (member["path"], f".publication-retained/{publication_id}/new-{index}"):
            actual = _source(root, name)
            if [actual.device, actual.inode] == member["candidate"] and sha256(actual.content).hexdigest() == member["after"]:
                candidate = actual.content
                break
        _require(candidate is not None, "PLAN_SURFACE_RECOVERY_BLOCKED")
        execution = _load(candidate)
        event = execution["events"][-1]
        _require(event["action"] == "APPEND_SURFACES", "PLAN_SURFACE_RECOVERY_BLOCKED")
        plan_bytes, _ = _blob(event["plan"])
        _, _, last = _history(root, plan_bytes, candidate)
        task_source = _source(root, "current-task.yaml")
        task = _load(task_source.content)
        validate_resource("task.schema.json", task)
        _require(task["task"]["id"] == execution["task_id"], "PLAN_SURFACE_RECOVERY_BLOCKED")
        for row in document["members"]:
            key = "plan_source" if row["path"] == "plan.yaml" else "execution_source"
            before = last["preview"][key]
            after = sha256(plan_bytes if row["path"] == "plan.yaml" else candidate).hexdigest()
            _require(row["before"] == before["sha256"][7:] and row["original"] == [before["device"], before["inode"]]
                     and row["after"] == after, "PLAN_SURFACE_RECOVERY_BLOCKED")
        _check_sources(root, {"current-task.yaml": task_source})
        publication_journal.recover(root, path)


def recover_surface_append(root: Path, publication_id: str) -> None:
    """Recover only an exact-ID two-file append operation, never auto-apply."""
    try:
        _recover_surface_append(root, publication_id)
    except PlanSurfaceAppendError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, StopIteration, RecursionError,
            ValidationError, yaml.YAMLError):
        raise PlanSurfaceAppendError("PLAN_SURFACE_RECOVERY_BLOCKED") from None
