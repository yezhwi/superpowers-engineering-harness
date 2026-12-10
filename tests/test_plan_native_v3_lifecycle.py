"""Version-bound lifecycle integration, only on synthetic repositories."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from test_plan_native_v3 import consumer_root, publish
from test_plan_surface_preview import harness as harness_fixture
from test_plan_surface_publication import capture

from harness.plan_reconciliation import (
    PlanMutationError,
    PlanMutationRequest,
    load_plan_artifacts,
    mutate_plan_execution,
)

harness = harness_fixture


def task(root):
    return yaml.safe_load((root / "current-task.yaml").read_bytes())


def mutate(root, action, **kwargs):
    return mutate_plan_execution(root, task(root), PlanMutationRequest(action=action, item_id="P-001", **kwargs))


def test_native_block_resume_preserves_history_and_exact_retries(harness):
    _, original = publish(harness)
    before = capture(harness)
    error = None
    try:
        changed = mutate(harness, "BLOCK", reason="wait for input")
    except PlanMutationError as exc:
        error, changed = exc, False
    assert error is None, str(error)
    assert changed is True
    _, execution = load_plan_artifacts(harness)
    assert execution["base"] == original["base"]
    assert execution["events"][:-1] == original["events"]
    assert execution["sequence"] == original["sequence"] + 1
    assert execution["events"][-1]["action"] == "TRANSITION"
    assert execution["events"][-1]["plan_fingerprint"] == execution["plan"]["fingerprint"]
    assert execution["items"]["P-001"]["status"] == "BLOCKED"
    blocked = capture(harness)
    assert mutate(harness, "BLOCK", reason="wait for input") is False
    assert capture(harness) == blocked
    assert mutate(harness, "RESUME") is True
    assert load_plan_artifacts(harness)[1]["items"]["P-001"]["status"] == "IN_PROGRESS"
    resumed = capture(harness)
    assert mutate(harness, "RESUME") is False
    assert capture(harness) == resumed
    assert resumed["plan.yaml"] == before["plan.yaml"]
    assert resumed["current-task.yaml"] == before["current-task.yaml"]
    # Native publication retains the replaced log inode, not merely a parsed copy.
    assert any(path.stat().st_ino == before["plan-execution.yaml"][1]
               for path in harness.rglob("*") if path.is_file())


def test_complete_refresh_and_terminal_verification_reuse_real_surface_policy(harness, monkeypatch):
    from harness.plan_reconciliation import validate_plan_verification_entry

    harness, (_, original) = consumer_root(harness)
    monkeypatch.chdir(harness.parent)
    product = harness.parent / "src/new.py"
    product.parent.mkdir()
    product.write_text("# synthetic changed surface\n")
    assert mutate(harness, "RECONCILE", disposition="COMPLETE", surface_refs=("src/new.py",)) is True
    completed = capture(harness)
    assert mutate(harness, "RECONCILE", disposition="COMPLETE", surface_refs=("src/new.py",)) is False
    assert capture(harness) == completed
    assert validate_plan_verification_entry(harness, task(harness)) == []
    assert mutate(harness, "REFRESH_PROOF", surface_refs=("src/new.py",)) is True
    refreshed = capture(harness)
    assert mutate(harness, "REFRESH_PROOF", surface_refs=("src/new.py",)) is False
    assert capture(harness) == refreshed
    _, execution = load_plan_artifacts(harness)
    assert execution["base"] == original["base"] and execution["events"][0] == original["events"][0]
    assert execution["items"]["P-001"]["status"] == "COMPLETE"
    assert execution["events"][-1]["transition"]["proof_receipt"]["surface_refs"] == ["src/new.py"]


@pytest.mark.parametrize("disposition", ["SKIPPED", "SUPERSEDED"])
def test_decision_dispositions_and_begin_next_item_use_existing_policy(harness, disposition):
    from harness import decision
    from harness.plan_execution import semantic_plan_fingerprint

    plan, execution = load_plan_artifacts(harness)
    plan["items"].append({"id": "P-002", "intent": "Next item", "surfaces": ["src/next.py"]})
    execution["plan"]["fingerprint"] = semantic_plan_fingerprint(plan)
    (harness / "plan.yaml").write_text(yaml.safe_dump(plan, sort_keys=False))
    (harness / "plan-execution.yaml").write_text(yaml.safe_dump(execution, sort_keys=False))
    publish(harness)
    record = decision.propose(harness, {"topic": "Disposition of P-001", "question": "Accept disposition?",
        "context": ["Synthetic lifecycle policy"], "options": [{"id": "allow", "description": "Accept " + disposition}],
        "recommendation": {"option": "allow", "reasons": ["Reviewed disposition"], "tradeoffs": []},
        "scope": ["P-001"], "constraints": []})
    accepted = decision.accept(harness, record["id"], "allow", "accepted_recommendation")
    kwargs = {"disposition": disposition, "reason": "Reviewed disposition", "decision_id": accepted["id"]}
    if disposition == "SUPERSEDED":
        kwargs["replacements"] = ("P-002",)
    assert mutate(harness, "RECONCILE", **kwargs) is True
    before = capture(harness)
    assert mutate(harness, "RECONCILE", **kwargs) is False
    assert capture(harness) == before
    assert mutate_plan_execution(harness, task(harness), PlanMutationRequest(action="BEGIN", item_id="P-002")) is True
    execution = load_plan_artifacts(harness)[1]
    assert execution["items"]["P-001"]["status"] == disposition
    assert execution["items"]["P-002"]["status"] == "IN_PROGRESS"


@pytest.mark.parametrize("damage", ["plan", "task", "exec-inode"])
def test_lifecycle_source_drift_before_prepare_does_not_adopt_unknown_inputs(harness, monkeypatch, damage):
    from harness import publication_journal

    publish(harness)
    before = capture(harness)
    original = publication_journal.prepare

    def changed(root, members):
        name = {"plan": "plan.yaml", "task": "current-task.yaml", "exec-inode": "plan-execution.yaml"}[damage]
        path = root / name
        if damage == "exec-inode":
            replacement = root / "operator.yaml"
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
        else:
            path.write_bytes(path.read_bytes() + b"\n")
        return original(root, members)

    monkeypatch.setattr(publication_journal, "prepare", changed)
    with pytest.raises(ValueError, match="^PLAN_APPEND_SOURCE_CHANGED$"):
        mutate(harness, "BLOCK", reason="wait")
    after = capture(harness)
    assert after["plan-execution.yaml"][0] == before["plan-execution.yaml"][0]
    assert not list((harness / ".transactions").iterdir())


def test_mismatched_caller_task_cannot_grant_lifecycle_write(harness):
    publish(harness)
    caller = task(harness)
    actual = deepcopy(caller)
    actual["plan_reconciliation"] = {"enabled": False}
    (harness / "current-task.yaml").write_text(yaml.safe_dump(actual, sort_keys=False))
    before = capture(harness)
    with pytest.raises(ValueError, match="^PLAN_APPEND_SOURCE_CHANGED$"):
        mutate_plan_execution(harness, caller, PlanMutationRequest(action="BLOCK", item_id="P-001", reason="wait"))
    assert capture(harness) == before


@pytest.mark.parametrize("boundary", ["after-apply", "before-commit"])
def test_lifecycle_publication_failure_restores_log_bytes_and_inode(harness, monkeypatch, boundary):
    from harness import publication_journal

    publish(harness)
    before = capture(harness)
    original = publication_journal.Operation.apply

    def failed(operation):
        if boundary == "after-apply":
            original(operation)
        raise OSError("synthetic lifecycle publication failure")

    monkeypatch.setattr(publication_journal.Operation, "apply" if boundary == "after-apply" else "commit", failed)
    with pytest.raises(OSError, match="^synthetic lifecycle publication failure$"):
        mutate(harness, "BLOCK", reason="wait")
    assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())


@pytest.mark.parametrize("damage", ["fingerprint", "sequence", "unknown", "second-append"])
def test_lifecycle_suffix_cannot_rebind_scope_or_sequence(harness, damage):
    from harness.plan_reconciliation import PlanArtifactError

    publish(harness)
    mutate(harness, "BLOCK", reason="wait")
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    event = execution["events"][-1]
    if damage == "fingerprint":
        event["plan_fingerprint"] = "sha256:" + "0" * 64
    elif damage == "sequence":
        event["transition"]["sequence"] += 1
    elif damage == "unknown":
        event["unknown"] = True
    else:
        execution["events"][-1] = deepcopy(execution["events"][0])
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(PlanArtifactError, match="^PLAN_VERSIONED_INVALID$"):
        load_plan_artifacts(harness)


def test_two_lifecycle_writers_publish_one_transition(harness):
    from concurrent.futures import ThreadPoolExecutor

    publish(harness)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: mutate(harness, "BLOCK", reason="wait"), range(2)))
    assert sorted(results) == [False, True]
    execution = load_plan_artifacts(harness)[1]
    assert execution["sequence"] == 3 and len(execution["events"]) == 2


def test_committed_lifecycle_close_error_is_reported_without_second_write(harness, monkeypatch, capsys):
    from harness import publication_journal

    publish(harness)
    capsys.readouterr()
    original = publication_journal.Operation.__exit__

    def failed(operation, *args):
        original(operation, *args)
        if operation.document["state"] == "COMMITTED":
            raise OSError("synthetic lifecycle close failure")

    with monkeypatch.context() as patch:
        patch.setattr(publication_journal.Operation, "__exit__", failed)
        with pytest.raises(OSError, match="^synthetic lifecycle close failure$"):
            mutate(harness, "BLOCK", reason="wait")
    assert "PUBLICATION_COMMITTED_CONTEXT" in capsys.readouterr().err
    before = capture(harness)
    assert mutate(harness, "BLOCK", reason="wait") is False
    assert capture(harness) == before


@pytest.mark.parametrize("committed", [False, True])
def test_process_exit_lifecycle_recovery_never_replays_forward(harness, monkeypatch, committed):
    from harness import publication_journal
    from harness.transaction_recovery import publication_recovery

    publish(harness)
    before = capture(harness)
    script = r'''
import os
from pathlib import Path
import yaml
from harness import publication_journal as journal
from harness.plan_reconciliation import mutate_plan_execution, PlanMutationRequest
root = Path(os.environ['ROOT'])
original = journal.Operation._save
def save(self, **changes):
    if changes.get('state') == 'COMMITTED':
        if os.environ['COMMITTED'] == 'yes': original(self, **changes)
        os._exit(91)
    return original(self, **changes)
journal.Operation._save = save
mutate_plan_execution(root, yaml.safe_load((root/'current-task.yaml').read_bytes()),
    PlanMutationRequest(action='BLOCK', item_id='P-001', reason='wait'))
os._exit(92)
'''
    run = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=False, timeout=30,
                         env={**os.environ, "ROOT": str(harness), "COMMITTED": "yes" if committed else "no",
                              "PYTHONDONTWRITEBYTECODE": "1",
                              "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    assert run.returncode == 91, run.stderr
    monkeypatch.setattr(publication_journal.Operation, "apply", lambda *a: pytest.fail("recovery applied forward"))
    with publication_recovery(harness):
        pass
    if committed:
        assert load_plan_artifacts(harness)[1]["items"]["P-001"]["status"] == "BLOCKED"
    else:
        assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())
