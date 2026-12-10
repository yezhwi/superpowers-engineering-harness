"""Two-file publication tests, exclusively on disposable synthetic roots."""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from test_plan_surface_preview import accept, preview
from test_plan_surface_preview import harness as harness_fixture

from harness.plan_execution import replay_plan_execution

harness = harness_fixture


REASON = "  Scope reason preserved  "


def capture(root):
    return {name: ((root / name).read_bytes(), (root / name).stat().st_ino)
            for name in ("plan.yaml", "plan-execution.yaml", "current-task.yaml", "impact.yaml")}


def authorized(root):
    result = preview(root)
    record = accept(root, result["preview"])
    return result, record


def apply(root, result, record, **kwargs):
    from harness.plan_surface_publication import apply_surface_append
    return apply_surface_append(root, "P-001", ("src/new.py",), reason=REASON,
                                preview_sha256=result["preview_sha256"], decision_id=record["id"], **kwargs)


def test_publish_preserves_exact_base_and_appends_one_version(harness):
    result, record = authorized(harness)
    before = capture(harness)
    outcome = apply(harness, result, record)
    assert isinstance(outcome, dict)
    assert outcome["status"] == "COMMITTED"
    plan = yaml.safe_load((harness / "plan.yaml").read_bytes())
    execution = json.loads((harness / "plan-execution.yaml").read_bytes())
    assert plan["items"][0]["surfaces"] == ["src/old.py", "src/new.py"]
    assert execution["version"] == 3 and execution["sequence"] == 2
    assert len(execution["events"]) == 1 and execution["items"] == {"P-001": {"status": "IN_PROGRESS"}}
    assert base64.b64decode(execution["base"]["plan"]["raw_base64"]) == before["plan.yaml"][0]
    assert base64.b64decode(execution["base"]["execution"]["raw_base64"]) == before["plan-execution.yaml"][0]
    assert replay_plan_execution(plan, execution).issues == ()
    assert capture(harness)["current-task.yaml"] == before["current-task.yaml"]
    assert capture(harness)["impact.yaml"] == before["impact.yaml"]
    assert not list((harness / ".transactions").iterdir())


def test_committed_retry_does_not_publish_or_probe_again(harness, monkeypatch):
    from harness import publication_journal
    result, record = authorized(harness)
    first = apply(harness, result, record)
    before = capture(harness)
    monkeypatch.setattr(publication_journal, "prepare", lambda *a, **k: pytest.fail("retry prepared new publication"))
    second = apply(harness, result, record)
    assert second == first
    assert capture(harness) == before


@pytest.mark.parametrize("damage", ["plan", "decision", "task", "preview"])
def test_stale_authority_or_sources_never_publish(harness, damage, monkeypatch):
    from harness import publication_journal
    result, record = authorized(harness)
    if damage == "preview":
        result["preview_sha256"] = "sha256:" + "0" * 64
    else:
        name = {"plan": "plan.yaml", "task": "current-task.yaml",
                "decision": "decisions/" + record["id"] + ".yaml"}[damage]
        path = harness / name
        path.write_bytes(path.read_bytes() + b"\n")
    before = capture(harness)
    monkeypatch.setattr(publication_journal, "prepare", lambda *a, **k: pytest.fail("stale request reached prepare"))
    with pytest.raises(ValueError):
        apply(harness, result, record)
    assert capture(harness) == before


@pytest.mark.parametrize("boundary", ["first-file", "callback", "commit-before"])
def test_publication_failure_restores_original_bytes_and_inodes(harness, monkeypatch, boundary):
    from harness import publication_journal
    result, record = authorized(harness)
    before = capture(harness)
    original = publication_journal.Operation._step

    def step(operation, index, direction):
        original(operation, index, direction)
        if boundary == "first-file" and direction == "forward" and index == 0:
            raise OSError("synthetic publication fault")

    def fail(*args):
        raise OSError("synthetic callback fault")

    monkeypatch.setattr(publication_journal.Operation, "_step", step)
    if boundary == "callback":
        from harness import plan_surface_publication
        monkeypatch.setattr(plan_surface_publication, "_check_published", fail)
    if boundary == "commit-before":
        monkeypatch.setattr(publication_journal.Operation, "commit", fail)
    with pytest.raises(OSError):
        apply(harness, result, record)
    assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())


def test_same_byte_replacement_before_prepare_is_not_adopted(harness, monkeypatch):
    from harness import publication_journal
    result, record = authorized(harness)
    original = publication_journal.prepare
    before = capture(harness)

    def replaced(root, members):
        path = root / "plan.yaml"
        candidate = root / "operator.yaml"
        candidate.write_bytes(path.read_bytes())
        candidate.replace(path)
        return original(root, members)

    monkeypatch.setattr(publication_journal, "prepare", replaced)
    with pytest.raises(ValueError):
        apply(harness, result, record)
    after = capture(harness)
    assert after["plan.yaml"][0] == before["plan.yaml"][0]
    assert after["plan.yaml"][1] != before["plan.yaml"][1]
    assert after["plan-execution.yaml"] == before["plan-execution.yaml"]


def test_retry_rejects_current_decision_byte_drift(harness):
    result, record = authorized(harness)
    apply(harness, result, record)
    path = harness / "decisions" / (record["id"] + ".yaml")
    path.write_bytes(path.read_bytes() + b"\n")
    before = capture(harness)
    with pytest.raises(ValueError):
        apply(harness, result, record)
    assert capture(harness) == before


def test_historical_authority_snapshot_cannot_be_rehashed_into_wrong_selection(harness):
    from hashlib import sha256

    from harness.plan_surface_publication import validate_published_append
    result, record = authorized(harness)
    apply(harness, result, record)
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    authorization = execution["events"][0]["authorization"]
    raw = base64.b64decode(authorization["decision"]["raw_base64"])
    forged = yaml.safe_load(raw)
    forged["recommendation"]["option"] = "absent"
    forged["selected"]["source"] = "user_override"
    changed = yaml.safe_dump(forged, sort_keys=False).encode()
    authorization["decision"] = {"raw_base64": base64.b64encode(changed).decode(), "sha256": "sha256:" + sha256(changed).hexdigest()}
    execution["events"][0]["decision_receipt"]["sha256"] = "sha256:" + sha256(changed).hexdigest()
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    with pytest.raises(ValueError):
        validate_published_append(harness)


def test_index_drift_between_preview_and_capture_is_not_authorized(harness, monkeypatch):
    from harness import plan_surface_publication as owner
    result, record = authorized(harness)
    before = capture(harness)
    original = owner.preview_surface_append

    def drift(*args, **kwargs):
        checked = original(*args, **kwargs)
        path = harness / "decisions/index.yaml"
        index = yaml.safe_load(path.read_bytes())
        index["decisions"][0]["sha256"] = "sha256:" + "0" * 64
        path.write_text(yaml.safe_dump(index, sort_keys=False))
        return checked

    monkeypatch.setattr(owner, "preview_surface_append", drift)
    with pytest.raises(ValueError):
        apply(harness, result, record)
    assert capture(harness) == before


def test_history_schema_refusal_is_payload_safe(harness):
    from jsonschema import ValidationError

    from harness.plan_surface_append import PlanSurfaceAppendError
    from harness.plan_surface_publication import validate_published_append
    result, record = authorized(harness)
    apply(harness, result, record)
    path = harness / "plan-execution.yaml"
    execution = json.loads(path.read_bytes())
    snapshot = execution["events"][0]["authorization"]["task"]
    task = yaml.safe_load(base64.b64decode(snapshot["raw_base64"]))
    task["scope"] = "private task content must not leak"
    changed = yaml.safe_dump(task).encode()
    snapshot["raw_base64"] = base64.b64encode(changed).decode()
    from hashlib import sha256
    snapshot["sha256"] = "sha256:" + sha256(changed).hexdigest()
    path.write_text(json.dumps(execution, sort_keys=True, separators=(",", ":")))
    caught = None
    try:
        validate_published_append(harness)
    except (ValueError, ValidationError) as error:
        caught = error
    assert isinstance(caught, PlanSurfaceAppendError)
    assert str(caught) == "PLAN_SURFACE_HISTORY_INVALID"


@pytest.mark.parametrize("boundary", ["plan-execution.yaml", "plan.yaml", "callback", "commit"])
@pytest.mark.parametrize("moment", ["before", "after"])
def test_process_kill_recovers_two_files_without_forward_apply(harness, boundary, moment, monkeypatch):
    from harness.plan_surface_publication import (
        recover_surface_append,
        validate_published_append,
    )
    result, record = authorized(harness)
    before = capture(harness)
    script = r'''
import os
from pathlib import Path
from harness import publication_fs as fs, publication_journal as journal
from harness import plan_surface_publication as owner
root = Path(os.environ['ROOT'])
boundary, moment = os.environ['BOUNDARY'], os.environ['MOMENT']
exchange, check, save = fs.exchange, owner._check_published, journal.Operation._save
def crash(kind, point):
    if boundary == kind and moment == point:
        os._exit(91)
def exchanged(*args):
    kind = next((name for name in ('plan-execution.yaml', 'plan.yaml') if name in args), '')
    crash(kind, 'before')
    result = exchange(*args)
    crash(kind, 'after')
    return result
def checked(*args):
    crash('callback', 'before')
    result = check(*args)
    crash('callback', 'after')
    return result
def saved(self, **changes):
    committed = changes.get('state') == 'COMMITTED'
    if committed: crash('commit', 'before')
    result = save(self, **changes)
    if committed: crash('commit', 'after')
    return result
fs.exchange, owner._check_published, journal.Operation._save = exchanged, checked, saved
owner.apply_surface_append(root, 'P-001', ('src/new.py',), reason='  Scope reason preserved  ',
    preview_sha256=os.environ['PREVIEW'], decision_id=os.environ['DECISION'])
os._exit(92)
'''
    run = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30, check=False,
                         env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                              "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                              "ROOT": str(harness), "BOUNDARY": boundary, "MOMENT": moment,
                              "PREVIEW": result["preview_sha256"], "DECISION": record["id"]})
    assert run.returncode == 91, run.stderr
    pending = list((harness / ".transactions").iterdir())
    assert len(pending) == 1
    # Recovery may reverse exchanges, never restart forward application.
    from harness import publication_journal
    monkeypatch.setattr(publication_journal.Operation, "apply", lambda *a: pytest.fail("recovery applied forward"))
    recover_surface_append(harness, pending[0].stem)
    if boundary == "commit" and moment == "after":
        assert validate_published_append(harness)["execution"]["sequence"] == 2
    else:
        assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())
    for name in ("plan.yaml", "plan-execution.yaml"):
        original_inode = before[name][1]
        assert any(path.stat().st_ino == original_inode for path in harness.rglob("*") if path.is_file())


def test_post_commit_error_reports_commit_and_retry_is_nonmutating(harness, monkeypatch):
    from harness import publication_journal
    from harness.plan_surface_publication import SurfaceAppendOutcome
    result, record = authorized(harness)
    original = publication_journal.Operation.commit

    def committed_then_failed(operation):
        original(operation)
        raise OSError("synthetic retirement/reporting error")

    monkeypatch.setattr(publication_journal.Operation, "commit", committed_then_failed)
    outcome = SurfaceAppendOutcome()
    first = apply(harness, result, record, outcome=outcome)
    assert first["status"] == "COMMITTED" and first.get("inspection_required") is True
    assert "recovery_required" not in first, "a retired operation must not be mislabeled as pending recovery"
    assert outcome.committed and outcome.publication_id
    before = capture(harness)
    second = apply(harness, result, record)
    assert second["status"] == "COMMITTED" and second["sequence"] == first["sequence"] == 2
    assert capture(harness) == before


@pytest.mark.parametrize("boundary", ["check", "manifest", "move"])
def test_committed_pending_retirement_requires_exact_recovery(harness, monkeypatch, boundary):
    from harness import plan_surface_publication as owner
    from harness import publication_fs, publication_journal
    result, record = authorized(harness)
    outcome = owner.SurfaceAppendOutcome()
    original_check = publication_journal.Operation._check
    original_write = publication_journal._write_new
    original_move = publication_fs.move_noreplace

    def check(operation):
        if operation.document["state"] == "COMMITTED":
            raise OSError("synthetic retirement failure")
        return original_check(operation)

    def write(fd, name, document):
        if name == "manifest.json":
            raise OSError("synthetic retirement failure")
        return original_write(fd, name, document)

    def move(*args):
        if args[3] == "active.json":
            raise OSError("synthetic retirement failure")
        return original_move(*args)

    with monkeypatch.context() as patch:
        if boundary == "check":
            patch.setattr(publication_journal.Operation, "_check", check)
        elif boundary == "manifest":
            patch.setattr(publication_journal, "_write_new", write)
        else:
            patch.setattr(publication_fs, "move_noreplace", move)
        response = apply(harness, result, record, outcome=outcome)
    assert response["status"] == "COMMITTED" and outcome.committed
    assert response.get("recovery_required") is True
    assert "inspection_required" not in response
    assert response["publication_id"] == outcome.publication_id
    assert (harness / ".transactions" / (outcome.publication_id + ".json")).exists()
    before = capture(harness)
    with pytest.raises(OSError):
        apply(harness, result, record)
    assert capture(harness) == before
    monkeypatch.setattr(publication_journal.Operation, "apply", lambda *a: pytest.fail("recovery applied forward"))
    owner.recover_surface_append(harness, outcome.publication_id)
    assert not list((harness / ".transactions").iterdir())
    assert capture(harness) == before
    assert apply(harness, result, record)["sequence"] == response["sequence"] == 2
    assert capture(harness) == before


@pytest.mark.parametrize("release_error", [False, True])
def test_readonly_retry_never_claims_this_invocation_committed(harness, monkeypatch, release_error):
    from contextlib import contextmanager

    from harness import plan_surface_publication as owner
    result, record = authorized(harness)
    apply(harness, result, record)
    before = capture(harness)
    original = owner.publication_admission
    outcome = owner.SurfaceAppendOutcome()

    @contextmanager
    def admission(root):
        with original(root):
            yield
        if release_error:
            raise OSError("synthetic lock teardown failure")

    monkeypatch.setattr(owner, "publication_admission", admission)
    if release_error:
        with pytest.raises(OSError, match="^synthetic lock teardown failure$"):
            apply(harness, result, record, outcome=outcome)
    else:
        assert apply(harness, result, record, outcome=outcome)["status"] == "COMMITTED"
    assert not outcome.committed and outcome.publication_id is None
    assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())


def test_post_move_sync_failure_does_not_require_missing_pending_log(harness, monkeypatch):
    from harness import publication_fs
    result, record = authorized(harness)
    original_move = publication_fs.move_noreplace
    original_sync = publication_fs.sync_directory
    moved = False

    def move(*args):
        nonlocal moved
        value = original_move(*args)
        if args[3] == "active.json":
            moved = True
        return value

    def sync(fd):
        if moved:
            raise OSError("synthetic post-move sync failure")
        return original_sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(publication_fs, "move_noreplace", move)
        patch.setattr(publication_fs, "sync_directory", sync)
        response = apply(harness, result, record)
    assert response["status"] == "COMMITTED" and response.get("inspection_required") is True
    assert "recovery_required" not in response
    assert not list((harness / ".transactions").iterdir())
    before = capture(harness)
    assert apply(harness, result, record)["sequence"] == 2
    assert capture(harness) == before


def test_retirement_probe_failure_preserves_primary_without_guessing(harness, monkeypatch):
    from harness import plan_surface_publication as owner
    from harness import publication_journal
    result, record = authorized(harness)
    outcome = owner.SurfaceAppendOutcome()
    original = publication_journal.Operation._finish

    def probe(*args):
        raise OSError("secondary retirement probe failure")

    with monkeypatch.context() as patch:
        # Use this patch context for the injected probe as well, so explicit
        # recovery below uses the real journal identity checks.
        def failing_finish(operation):
            if operation.document["state"] == "COMMITTED":
                patch.setattr(publication_journal, "_identity", probe)
                raise OSError("primary retirement failure")
            return original(operation)

        patch.setattr(publication_journal.Operation, "_finish", failing_finish)
        with pytest.raises(OSError, match="^primary retirement failure$"):
            apply(harness, result, record, outcome=outcome)
    assert outcome.committed and outcome.publication_id
    assert (harness / ".transactions" / (outcome.publication_id + ".json")).exists()
    before = capture(harness)
    owner.recover_surface_append(harness, outcome.publication_id)
    assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())


def test_two_cooperative_writers_append_once(harness):
    from concurrent.futures import ThreadPoolExecutor
    result, record = authorized(harness)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: apply(harness, result, record), range(2)))
    assert outcomes[0] == outcomes[1]
    assert json.loads((harness / "plan-execution.yaml").read_bytes())["sequence"] == 2


def test_recovery_refuses_unrelated_operation(harness):
    from harness import publication_journal
    from harness.plan_surface_publication import recover_surface_append
    from harness.telemetry_lock import telemetry_lock
    before = capture(harness)
    with telemetry_lock(harness), publication_journal.prepare(harness, (
            publication_journal.Member("unrelated.yaml", None, b"unrelated"),)) as operation:
        publication_id = operation.document["id"]
    with pytest.raises(ValueError, match="^PLAN_SURFACE_RECOVERY_BLOCKED$"):
        recover_surface_append(harness, publication_id)
    assert capture(harness) == before
    assert (harness / ".transactions" / (publication_id + ".json")).exists()


def test_replaced_root_is_refused_before_any_canonical_exchange(harness, monkeypatch):
    from harness import publication_fs, publication_journal
    result, record = authorized(harness)
    original_prepare = publication_journal.prepare
    original_exchange = publication_fs.exchange
    prepared, exchanges = [], []

    def replaced(root, members):
        old = root.with_name("old-harness")
        root.rename(old)
        root.mkdir()
        for source in old.iterdir():
            if source.is_file():
                os.link(source, root / source.name)
        (root / "decisions").mkdir()
        for source in (old / "decisions").iterdir():
            if source.is_file():
                os.link(source, root / "decisions" / source.name)
        operation = original_prepare(root, members)
        prepared.append(operation.document["root"])
        return operation

    def exchange(*args):
        if args[1] in {"plan.yaml", "plan-execution.yaml"}:
            exchanges.append(args[1])
        return original_exchange(*args)

    monkeypatch.setattr(publication_journal, "prepare", replaced)
    monkeypatch.setattr(publication_fs, "exchange", exchange)
    with pytest.raises(ValueError, match="^PLAN_APPEND_SOURCE_CHANGED$"):
        apply(harness, result, record)
    assert prepared and exchanges == []


def test_recovery_preserves_unknown_canonical_bytes_and_pending_authority(harness):
    from harness.plan_surface_publication import recover_surface_append
    result, record = authorized(harness)
    before = capture(harness)
    script = r'''
import os
from pathlib import Path
from harness import plan_surface_publication as owner
owner._check_published = lambda *args: os._exit(91)
owner.apply_surface_append(Path(os.environ['ROOT']), 'P-001', ('src/new.py',), reason='  Scope reason preserved  ',
    preview_sha256=os.environ['PREVIEW'], decision_id=os.environ['DECISION'])
'''
    run = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=30, check=False,
                         env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                              "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                              "ROOT": str(harness), "PREVIEW": result["preview_sha256"], "DECISION": record["id"]})
    assert run.returncode == 91, run.stderr
    pending = list((harness / ".transactions").iterdir())
    assert len(pending) == 1
    path = harness / "plan.yaml"
    path.write_bytes(b"unknown operator bytes")
    with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        recover_surface_append(harness, pending[0].stem)
    assert path.read_bytes() == b"unknown operator bytes" and pending[0].exists()
    assert any(candidate.stat().st_ino == before["plan.yaml"][1]
               for candidate in harness.rglob("*") if candidate.is_file())


def test_abort_failure_preserves_primary_and_explicit_recovery_restores(harness, monkeypatch):
    from harness import plan_surface_publication as owner
    from harness import publication_journal
    result, record = authorized(harness)
    before = capture(harness)
    outcome = owner.SurfaceAppendOutcome()

    def primary(*args):
        raise OSError("primary validation failure")

    def secondary(*args):
        raise OSError("secondary abort failure")

    with monkeypatch.context() as patch:
        patch.setattr(owner, "_check_published", primary)
        patch.setattr(publication_journal.Operation, "abort", secondary)
        with pytest.raises(OSError, match="^primary validation failure$"):
            apply(harness, result, record, outcome=outcome)
    assert not outcome.committed and outcome.publication_id
    assert (harness / ".transactions" / (outcome.publication_id + ".json")).exists()
    owner.recover_surface_append(harness, outcome.publication_id)
    assert capture(harness) == before
    assert not list((harness / ".transactions").iterdir())


def test_historical_authority_survives_supersession_but_retry_does_not(harness):
    from harness.plan_surface_publication import validate_published_append
    result, record = authorized(harness)
    apply(harness, result, record)
    path = harness / "decisions" / (record["id"] + ".yaml")
    current = yaml.safe_load(path.read_bytes())
    current["status"], current["superseded_by"] = "SUPERSEDED", "DEC-999"
    path.write_text(yaml.safe_dump(current, sort_keys=False))
    assert validate_published_append(harness)["execution"]["sequence"] == 2
    before = capture(harness)
    with pytest.raises(ValueError):
        apply(harness, result, record)
    assert capture(harness) == before
