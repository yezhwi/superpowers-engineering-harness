"""Subsequent explicit surface grants, exclusively on disposable roots."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_plan_native_v3 import publish
from test_plan_surface_preview import grant, proposal
from test_plan_surface_preview import harness as harness_fixture
from test_plan_surface_publication import capture

from harness import decision
from harness.plan_reconciliation import (
    PlanMutationRequest,
    load_plan_artifacts,
    mutate_plan_execution,
)
from harness.plan_surface_append import preview_surface_append
from harness.plan_surface_publication import apply_surface_append

harness = harness_fixture


def round_preview(root, paths=("src/second.py",)):
    return preview_surface_append(root, "P-001", paths, reason="Explicit next round")


def accept_round(root, checked):
    payload = proposal(grant(checked["preview"]))
    payload["topic"] += " " + checked["preview_sha256"]
    record = decision.propose(root, payload)
    return decision.accept(root, record["id"], "allow", "accepted_recommendation")


def apply_round(root, checked, record, paths=("src/second.py",)):
    return apply_surface_append(root, "P-001", paths, reason="Explicit next round",
        preview_sha256=checked["preview_sha256"], decision_id=record["id"])


def test_second_round_preview_and_apply_preserve_all_previous_events(harness):
    _, first = publish(harness)
    before = capture(harness)
    error = None
    try:
        checked = round_preview(harness)
    except ValueError as exc:
        error, checked = exc, None
    assert error is None, str(error)
    assert checked["preview"]["execution_version"] == 3
    assert capture(harness) == before
    record = accept_round(harness, checked)
    response = apply_round(harness, checked, record)
    assert response["status"] == "COMMITTED"
    plan, execution = load_plan_artifacts(harness)
    assert execution["base"] == first["base"]
    assert execution["events"][:-1] == first["events"]
    assert execution["sequence"] == first["sequence"] + 1
    assert plan["items"][0]["surfaces"] == ["src/old.py", "src/new.py", "src/second.py"]
    after = capture(harness)
    assert apply_round(harness, checked, record) == response
    assert capture(harness) == after


def test_rounds_interleave_with_lifecycle_and_bind_exact_prefix_bytes(harness):
    from hashlib import sha256

    _, first = publish(harness)
    task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
    for action, extra in [("BLOCK", {"reason": "waiting"}), ("RESUME", {})]:
        assert mutate_plan_execution(harness, task, PlanMutationRequest(action=action, item_id="P-001", **extra))
    before = capture(harness)
    checked = round_preview(harness)
    assert checked["preview"]["execution_source"]["sha256"] == "sha256:" + sha256(before["plan-execution.yaml"][0]).hexdigest()
    record = accept_round(harness, checked)
    apply_round(harness, checked, record)
    second = load_plan_artifacts(harness)[1]
    assert second["events"][:-1] == json.loads(before["plan-execution.yaml"][0])["events"]
    assert second["base"] == first["base"]
    third_preview = round_preview(harness, ("src/third.py",))
    third_record = accept_round(harness, third_preview)
    apply_round(harness, third_preview, third_record, ("src/third.py",))
    final = load_plan_artifacts(harness)[1]
    assert final["events"][:-1] == second["events"]
    assert final["sequence"] == 6


@pytest.mark.parametrize("damage", ["old-scope", "old-prefix", "sequence", "grant-task"])
def test_rehashed_round_facts_cannot_substitute_other_before_state(harness, damage):
    import base64
    from hashlib import sha256

    publish(harness)
    checked = round_preview(harness)
    record = accept_round(harness, checked)
    apply_round(harness, checked, record)
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    event = execution["events"][-1]
    snapshot = event["authorization"]["decision"]
    decision_record = yaml.safe_load(base64.b64decode(snapshot["raw_base64"]))
    body = decision_record["options"][0]["plan_surface_authorization"]["preview"]
    if damage == "old-scope":
        body["plan_source"] = deepcopy(checked["preview"]["execution_source"])
    elif damage == "old-prefix":
        body["execution_source"]["sha256"] = execution["base"]["execution"]["sha256"]
    elif damage == "sequence":
        body["sequence"] -= 1
    else:
        body["task_id"] = "TASK-999"
    decision_record["options"][0]["plan_surface_authorization"] = grant(body)
    raw = yaml.safe_dump(decision_record, sort_keys=False).encode()
    snapshot.update(raw_base64=base64.b64encode(raw).decode(), sha256="sha256:" + sha256(raw).hexdigest())
    event["decision_receipt"]["sha256"] = snapshot["sha256"]
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(ValueError, match="^PLAN_VERSIONED_INVALID$"):
        load_plan_artifacts(harness)


def test_prior_authority_is_replayed_not_just_latest_grant(harness):
    import base64
    from hashlib import sha256

    publish(harness)
    checked = round_preview(harness)
    record = accept_round(harness, checked)
    apply_round(harness, checked, record)
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    snapshot = execution["events"][0]["authorization"]["decision"]
    old = yaml.safe_load(base64.b64decode(snapshot["raw_base64"]))
    old["status"] = "PROPOSED"
    raw = yaml.safe_dump(old).encode()
    snapshot.update(raw_base64=base64.b64encode(raw).decode(), sha256="sha256:" + sha256(raw).hexdigest())
    execution["events"][0]["decision_receipt"]["sha256"] = snapshot["sha256"]
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(ValueError, match="^PLAN_VERSIONED_INVALID$"):
        load_plan_artifacts(harness)


@pytest.mark.parametrize("action", ["BLOCK", "byte-replace"])
def test_stale_preview_cannot_authorize_new_round_after_drift(harness, action):
    publish(harness)
    checked = round_preview(harness)
    record = accept_round(harness, checked)
    if action == "BLOCK":
        task = yaml.safe_load((harness / "current-task.yaml").read_bytes())
        mutate_plan_execution(harness, task, PlanMutationRequest(action="BLOCK", item_id="P-001", reason="wait"))
    else:
        path = harness / "plan-execution.yaml"
        replacement = harness / "operator.yaml"
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
    before = capture(harness)
    with pytest.raises(ValueError):
        apply_round(harness, checked, record)
    assert capture(harness) == before


def test_same_round_competing_writers_append_once(harness):
    from concurrent.futures import ThreadPoolExecutor

    publish(harness)
    checked = round_preview(harness)
    record = accept_round(harness, checked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: apply_round(harness, checked, record), range(2)))
    assert results[0] == results[1]
    assert len(load_plan_artifacts(harness)[1]["events"]) == 2


@pytest.mark.parametrize("committed", [False, True])
def test_later_round_process_exit_recovers_latest_not_first_round(harness, committed, monkeypatch):
    from harness import publication_journal
    from harness.plan_surface_publication import recover_surface_append

    publish(harness)
    checked = round_preview(harness)
    record = accept_round(harness, checked)
    before = capture(harness)
    script = r'''
import os
from pathlib import Path
from harness import publication_journal as journal
from harness.plan_surface_publication import apply_surface_append
original = journal.Operation._save
def save(self, **changes):
    if changes.get('state') == 'COMMITTED':
        if os.environ['COMMITTED'] == 'yes': original(self, **changes)
        os._exit(91)
    return original(self, **changes)
journal.Operation._save = save
apply_surface_append(Path(os.environ['ROOT']), 'P-001', ('src/second.py',), reason='Explicit next round',
    preview_sha256=os.environ['PREVIEW'], decision_id=os.environ['DECISION'])
os._exit(92)
'''
    run = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=False, timeout=30,
        env={**os.environ, "ROOT": str(harness), "PREVIEW": checked["preview_sha256"], "DECISION": record["id"],
             "COMMITTED": "yes" if committed else "no", "PYTHONDONTWRITEBYTECODE": "1",
             "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert run.returncode == 91, run.stderr
    pending = list((harness / ".transactions").iterdir())
    assert len(pending) == 1
    monkeypatch.setattr(publication_journal.Operation, "apply", lambda *a: pytest.fail("recovery applied forward"))
    recover_surface_append(harness, pending[0].stem)
    if committed:
        assert len(load_plan_artifacts(harness)[1]["events"]) == 2
        assert apply_round(harness, checked, record)["status"] == "COMMITTED"
    else:
        assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())
