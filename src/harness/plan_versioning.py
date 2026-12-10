"""Pure version-bound replay, not a native amendment writer or authorization.

Native histories interleave authorized append rounds and lifecycle records.
Native readers additionally validate closed Schema, captured authority and exact
prior byte prefixes. Decision receipts here establish structural links only,
never user authority.
"""

import base64
import re
from copy import deepcopy
from hashlib import sha256
from pathlib import PurePosixPath

import yaml
from jsonschema import ValidationError, validate

from .plan_execution import (
    PlanExecutionError,
    _failure,
    append_plan_transition,
    replay_plan_execution,
    semantic_plan_fingerprint,
)
from .schema_resources import read_schema


class _InvalidVersion(ValueError):
    pass


def _require(condition, code):
    if not condition:
        raise _InvalidVersion(code)


def _keys(value, keys):
    _require(isinstance(value, dict) and set(value) == set(keys), "VERSIONED_STRUCTURE_INVALID")


def _snapshot(value, schema):
    _keys(value, ("raw_base64", "sha256"))
    raw = base64.b64decode(value["raw_base64"], validate=True)
    _require("sha256:" + sha256(raw).hexdigest() == value["sha256"], "VERSION_SNAPSHOT_CHANGED")
    document = yaml.safe_load(raw.decode("utf-8"))
    validate(document, schema)
    return document


def _definition(name):
    schema = read_schema("plan-execution.schema.json")
    return {"$schema": schema["$schema"], "$ref": "#/definitions/" + name,
            "definitions": schema["definitions"]}


def _validate_plan(plan):
    validate(plan, read_schema("plan.schema.json"))
    ids = [item["id"] for item in plan["items"]]
    _require(len(ids) == len(set(ids)), "VERSION_PLAN_INVALID")


def _proof_scope(plan, transition):
    if transition.get("to") != "COMPLETE":
        return
    item = next((item for item in plan["items"] if item["id"] == transition["item"]), None)
    _require(item is not None, "ITEM_UNKNOWN")
    _require(set(transition.get("surface_refs", ())).issubset(item.get("surfaces", ())),
             "VERSION_PROOF_SCOPE_INVALID")


def _surface_path(path):
    if not isinstance(path, str) or not path:
        return False
    parsed = PurePosixPath(path)
    return (not parsed.is_absolute() and parsed.as_posix() == path
            and not any(part in (".", "..") for part in path.split("/"))
            and not any(char in path for char in ("\\", "\0", "\r", "\n")))


def _append_plan(plan, event, current, task_id):
    keys = {"action", "sequence", "item", "before_fingerprint", "plan", "decision_receipt"}
    _require(isinstance(event, dict) and set(event) in (keys, keys | {"authorization"}),
             "VERSIONED_STRUCTURE_INVALID")
    # Authorization payloads are checked by the publication owner, not this
    # structural replay model. Legacy shape fixtures are not granted authority.
    _require(event["before_fingerprint"] == semantic_plan_fingerprint(plan), "VERSION_LINK_MISMATCH")
    _require(event["item"] == current.active_item and
             current.items.get(event["item"], {}).get("status") == "IN_PROGRESS", "VERSION_ACTIVE_ITEM_REQUIRED")
    receipt = event["decision_receipt"]
    validate(receipt, _definition("decisionReceipt"))
    _require(receipt["task_id"] == task_id, "VERSION_TASK_MISMATCH")
    after = _snapshot(event["plan"], read_schema("plan.schema.json"))
    _validate_plan(after)
    index = next(index for index, item in enumerate(plan["items"]) if item["id"] == event["item"])
    before_paths = plan["items"][index].get("surfaces", [])
    after_paths = after["items"][index].get("surfaces", [])
    _require(after_paths[:len(before_paths)] == before_paths and len(after_paths) > len(before_paths)
             and len(set(after_paths)) == len(after_paths), "VERSION_APPEND_ONLY_REQUIRED")
    for path in after_paths[len(before_paths):]:
        _require(_surface_path(path), "VERSION_SURFACE_INVALID")
    expected = deepcopy(plan)
    expected["items"][index]["surfaces"] = after_paths
    _require(after == expected, "VERSION_APPEND_ONLY_REQUIRED")
    return after


def _replay(plan, execution):
    _keys(execution, ("version", "task_id", "base", "plan", "items", "sequence", "events"))
    _require(type(execution["version"]) is int and execution["version"] == 3, "VERSIONED_STRUCTURE_INVALID")
    _require(isinstance(execution["task_id"], str) and
             re.fullmatch(r"TASK-[0-9]+", execution["task_id"]) is not None, "VERSION_TASK_MISMATCH")
    _require(isinstance(execution["events"], list) and type(execution["sequence"]) is int,
             "VERSIONED_STRUCTURE_INVALID")
    _keys(execution["base"], ("plan", "execution"))
    current_plan = _snapshot(execution["base"]["plan"], read_schema("plan.schema.json"))
    _validate_plan(current_plan)
    virtual = _snapshot(execution["base"]["execution"], _definition("executionV2"))
    current = replay_plan_execution(current_plan, virtual)
    _require(not current.issues, current.issues[0].code if current.issues else "VERSIONED_STRUCTURE_INVALID")
    for transition in virtual["transitions"]:
        _proof_scope(current_plan, transition)
    _require(execution["sequence"] == virtual["sequence"] + len(execution["events"]),
             "SEQUENCE_COUNT_MISMATCH")
    first = virtual["sequence"] + 1
    for sequence, event in enumerate(execution["events"], first):
        _require(isinstance(event, dict) and type(event.get("sequence")) is int and
                 event["sequence"] == sequence, "SEQUENCE_NONCONTIGUOUS")
        if event.get("action") == "APPEND_SURFACES":
            current_plan = _append_plan(current_plan, event, current, execution["task_id"])
            # Only an ephemeral v2 projection changes binding. The base raw
            # snapshots and every earlier version-bound event remain untouched.
            virtual["plan"]["fingerprint"] = semantic_plan_fingerprint(current_plan)
        else:
            _keys(event, ("action", "sequence", "plan_fingerprint", "transition"))
            _require(event["action"] == "TRANSITION" and
                     event["plan_fingerprint"] == semantic_plan_fingerprint(current_plan),
                     "VERSION_LINK_MISMATCH")
            transition = event["transition"]
            validate(transition, _definition("transition"))
            _require(transition["sequence"] == sequence, "SEQUENCE_NONCONTIGUOUS")
            _proof_scope(current_plan, transition)
            virtual = append_plan_transition(current_plan, virtual, transition)
            current = replay_plan_execution(current_plan, virtual)
    _validate_plan(plan)
    validate(execution["plan"], _definition("planIdentity"))
    _require(plan == current_plan and execution["plan"]["fingerprint"] == semantic_plan_fingerprint(plan),
             "FINGERPRINT_MISMATCH")
    _require(execution["items"] == current.items, "PROJECTION_MISMATCH")
    return current, virtual


def replay_versioned_plan(plan, execution):
    """Replay structure/scope, reading schemas but no task files or authority."""
    try:
        return _replay(plan, execution)[0]
    except _InvalidVersion as exc:
        return _failure(str(exc), "versioned Plan replay refused")
    except PlanExecutionError as exc:
        return _failure(str(exc), "versioned lifecycle replay refused")
    except (ValueError, TypeError, KeyError, IndexError, StopIteration, RecursionError,
            ValidationError, yaml.YAMLError):
        return _failure("VERSIONED_STRUCTURE_INVALID", "versioned Plan structure is invalid")


def append_versioned_transition(plan, execution, transition):
    """Append a lifecycle proposal without mutating inputs or granting writes."""
    current = replay_versioned_plan(plan, execution)
    if current.issues:
        raise PlanExecutionError(current.issues[0].code)
    candidate = deepcopy(execution)
    event = deepcopy(transition)
    event["sequence"] = execution["sequence"] + 1
    candidate["sequence"] = event["sequence"]
    candidate["events"].append({"action": "TRANSITION", "sequence": event["sequence"],
                                "plan_fingerprint": semantic_plan_fingerprint(plan), "transition": event})
    # Derive the new projection through the existing v2 lifecycle validator.
    _, virtual = _replay(plan, execution)
    projected = append_plan_transition(plan, virtual, transition)
    candidate["items"] = projected["items"]
    result = replay_versioned_plan(plan, candidate)
    if result.issues:
        raise PlanExecutionError(result.issues[0].code)
    return candidate
