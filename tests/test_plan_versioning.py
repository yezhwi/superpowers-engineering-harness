"""Versioned replay contracts; synthetic journal shapes, not execution evidence.

These tests exercise pure replay, never amend the repository's active task.
"""

import base64
from copy import deepcopy
from hashlib import sha256

import pytest
import yaml

from harness.plan_execution import (
    append_plan_transition,
    replay_plan_execution,
    semantic_plan_fingerprint,
)


def snapshot(value):
    raw = yaml.safe_dump(value, sort_keys=False).encode()
    return {"raw_base64": base64.b64encode(raw).decode(), "sha256": "sha256:" + sha256(raw).hexdigest()}


def versioned():
    plan = {"version": 1, "items": [
        {"id": "P-001", "intent": "Completed work", "surfaces": ["src/old.py"]},
        {"id": "P-002", "intent": "Active work", "surfaces": ["src/active.py"]},
    ]}
    proof = {"head": "a" * 40, "workspace": "sha256:" + "b" * 64,
             "evidence": [], "surface_refs": ["src/old.py"]}
    terminal = {"status": "COMPLETE", "surface_refs": ["src/old.py"]}
    execution = {"version": 2, "plan": {"path": ".harness/plan.yaml", "fingerprint": semantic_plan_fingerprint(plan)},
                 "sequence": 3, "items": {"P-001": terminal, "P-002": {"status": "IN_PROGRESS"}},
                 "transitions": [
                     {"sequence": 1, "item": "P-001", "action": "BEGIN", "from": "PENDING", "to": "IN_PROGRESS"},
                     {"sequence": 2, "item": "P-001", "action": "RECONCILE", "from": "IN_PROGRESS", "to": "COMPLETE",
                      "evidence_refs": [], "surface_refs": ["src/old.py"], "proof_receipt": proof},
                     {"sequence": 3, "item": "P-002", "action": "BEGIN", "from": "PENDING", "to": "IN_PROGRESS"},
                 ]}
    updated = deepcopy(plan)
    updated["items"][1]["surfaces"].append("src/added.py")
    journal = {"version": 3, "task_id": "TASK-001",
               "base": {"plan": snapshot(plan), "execution": snapshot(execution)},
               "plan": {"path": ".harness/plan.yaml", "fingerprint": semantic_plan_fingerprint(updated)},
               "items": deepcopy(execution["items"]), "sequence": 4,
               "events": [{"action": "APPEND_SURFACES", "sequence": 4, "item": "P-002",
                           "before_fingerprint": semantic_plan_fingerprint(plan), "plan": snapshot(updated),
                           "decision_receipt": {"decision_id": "DEC-001", "task_id": "TASK-001",
                                                "status": "ACCEPTED", "sha256": "sha256:" + "c" * 64}}]}
    return plan, execution, updated, journal


def test_replay_append_preserves_completed_prefix_and_active_state():
    _, original, plan, journal = versioned()
    before = deepcopy(journal)
    result = replay_plan_execution(plan, journal)
    assert result.issues == ()
    assert result.active_item == result.next_item == "P-002"
    assert result.items == {"P-001": {"status": "COMPLETE", "surface_refs": ["src/old.py"]},
                            "P-002": {"status": "IN_PROGRESS"}}
    assert result.latest_proof_receipts == {"P-001": original["transitions"][1]["proof_receipt"]}
    assert journal == before


@pytest.mark.parametrize("damage", ["completed-item", "removed-path", "changed-intent", "reordered-items", "duplicate-path", "traversal", "no-change"])
def test_replay_refuses_changes_other_than_active_surface_append(damage):
    _, _, plan, journal = versioned()
    event = journal["events"][0]
    if damage == "completed-item":
        event["item"] = "P-001"
    elif damage == "removed-path":
        plan["items"][1]["surfaces"] = ["src/added.py"]
    elif damage == "changed-intent":
        plan["items"][1]["intent"] = "Rewritten facts"
    elif damage == "reordered-items":
        plan["items"].reverse()
    elif damage == "duplicate-path":
        plan["items"][1]["surfaces"].append("src/added.py")
    elif damage == "traversal":
        plan["items"][1]["surfaces"][-1] = "src/../escape.py"
    else:
        plan["items"][1]["surfaces"].pop()
    event["plan"] = snapshot(plan)
    journal["plan"]["fingerprint"] = semantic_plan_fingerprint(plan)
    before = deepcopy(journal)
    assert replay_plan_execution(plan, journal).issues
    assert journal == before


@pytest.mark.parametrize("damage", ["base-bytes", "wrong-before", "gap", "projection", "wrong-task", "missing-decision", "unknown-field", "wrong-current"])
def test_replay_refuses_broken_version_links_and_structure(damage):
    _, _, plan, journal = versioned()
    event = journal["events"][0]
    if damage == "base-bytes":
        journal["base"]["execution"]["sha256"] = "sha256:" + "0" * 64
    elif damage == "wrong-before":
        event["before_fingerprint"] = "sha256:" + "0" * 64
    elif damage == "gap":
        event["sequence"] += 1
    elif damage == "projection":
        journal["items"]["P-002"]["status"] = "COMPLETE"
    elif damage == "wrong-task":
        event["decision_receipt"]["task_id"] = "TASK-002"
    elif damage == "missing-decision":
        del event["decision_receipt"]
    elif damage == "unknown-field":
        event["silently_rebind"] = True
    else:
        journal["plan"]["fingerprint"] = "sha256:" + "0" * 64
    assert replay_plan_execution(plan, journal).issues


def test_replay_old_proof_cannot_claim_future_surface():
    old, execution, plan, journal = versioned()
    execution["transitions"][1]["surface_refs"] = ["src/added.py"]
    execution["transitions"][1]["proof_receipt"]["surface_refs"] = ["src/added.py"]
    execution["items"]["P-001"]["surface_refs"] = ["src/added.py"]
    journal["base"] = {"plan": snapshot(old), "execution": snapshot(execution)}
    journal["items"] = deepcopy(execution["items"])
    assert replay_plan_execution(plan, journal).issues


def test_lifecycle_after_append_uses_new_version_without_rewriting_base():
    _, _, plan, journal = versioned()
    base = deepcopy(journal["base"])
    transition = {"item": "P-002", "from": "IN_PROGRESS", "to": "COMPLETE", "action": "RECONCILE",
                  "evidence_refs": [], "surface_refs": ["src/added.py"],
                  "proof_receipt": {"head": "a" * 40, "workspace": "sha256:" + "b" * 64,
                                    "evidence": [], "surface_refs": ["src/added.py"]}}
    candidate = append_plan_transition(plan, journal, transition)
    assert candidate["sequence"] == 5
    assert candidate["base"] == base
    assert journal["sequence"] == 4
    assert candidate["events"][-1]["plan_fingerprint"] == journal["plan"]["fingerprint"]
    result = replay_plan_execution(plan, candidate)
    assert result.issues == ()
    assert result.active_item is None
    assert result.items["P-002"] == {"status": "COMPLETE", "surface_refs": ["src/added.py"]}


def test_versioned_envelope_does_not_make_native_v2_schema_accept_it():
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema
    _, _, _, journal = versioned()
    assert not Draft7Validator(read_schema("plan-execution.schema.json")).is_valid(journal)


def test_replay_two_append_versions_keep_original_begin_and_proofs():
    _, original, plan, journal = versioned()
    first_base = deepcopy(journal["base"])
    prior = deepcopy(journal["events"][0])
    later = deepcopy(plan)
    later["items"][1]["surfaces"].append("src/later.py")
    journal["events"].append({**deepcopy(prior), "sequence": 5,
                              "before_fingerprint": semantic_plan_fingerprint(plan), "plan": snapshot(later)})
    journal["sequence"] = 5
    journal["plan"]["fingerprint"] = semantic_plan_fingerprint(later)
    result = replay_plan_execution(later, journal)
    assert result.issues == ()
    assert result.items == original["items"]
    assert journal["base"] == first_base and journal["events"][0] == prior


def test_later_lifecycle_cannot_use_previous_plan_binding():
    old, _, plan, journal = versioned()
    transition = {"sequence": 5, "item": "P-002", "action": "BLOCK", "from": "IN_PROGRESS",
                  "to": "BLOCKED", "reason": "Blocked after amendment"}
    journal["sequence"] = 5
    journal["events"].append({"action": "TRANSITION", "sequence": 5,
                              "plan_fingerprint": semantic_plan_fingerprint(old), "transition": transition})
    journal["items"]["P-002"] = {"status": "BLOCKED", "reason": "Blocked after amendment"}
    result = replay_plan_execution(plan, journal)
    assert result.issues[0].code == "VERSION_LINK_MISMATCH"


def test_blocked_active_item_cannot_receive_new_surfaces():
    old, execution, plan, journal = versioned()
    execution = append_plan_transition(old, execution, {"item": "P-002", "action": "BLOCK",
                                       "from": "IN_PROGRESS", "to": "BLOCKED", "reason": "Paused"})
    journal["base"]["execution"] = snapshot(execution)
    journal["sequence"] = journal["events"][0]["sequence"] = 5
    journal["items"] = deepcopy(execution["items"])
    result = replay_plan_execution(plan, journal)
    assert result.issues[0].code == "VERSION_ACTIVE_ITEM_REQUIRED"


@pytest.mark.parametrize("path", ["/absolute.py", "src//alias.py", "src/./alias.py", "src/trailing/", "src/evil\\n.py", "src\\\\windows.py"])
def test_append_rejects_noncanonical_surface(path):
    _, _, plan, journal = versioned()
    plan["items"][1]["surfaces"][-1] = path
    journal["events"][0]["plan"] = snapshot(plan)
    journal["plan"]["fingerprint"] = semantic_plan_fingerprint(plan)
    assert replay_plan_execution(plan, journal).issues
