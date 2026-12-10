"""Read-only append previews; all mutable setup lives in synthetic repositories."""

import subprocess
from copy import deepcopy
from hashlib import sha256

import pytest
import yaml
from jsonschema import Draft7Validator

from harness import decision
from harness.init import init_harness
from harness.plan_execution import append_plan_transition, semantic_plan_fingerprint
from harness.schema_resources import read_schema


def wire_preview():
    source = {"sha256": "sha256:" + "a" * 64, "device": 1, "inode": 2}
    return {"version": 1, "task_id": "TASK-042", "item_id": "P-001", "harness_identity": [1, 2],
            "task_source": deepcopy(source), "plan_source": deepcopy(source), "execution_source": deepcopy(source),
            "plan_fingerprint": "sha256:" + "b" * 64, "execution_version": 2, "sequence": 1,
            "append_surfaces": ["src/new.py"], "reason": "Explicit scope expansion"}


def grant(preview):
    import json
    digest = "sha256:" + sha256(json.dumps(preview, sort_keys=True, separators=(",", ":"),
                                         ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    return {"version": 1, "operation": "APPEND_SURFACES", "preview": deepcopy(preview), "preview_sha256": digest}


def proposal(payload):
    return {"topic": "Append active Plan surfaces", "question": "Accept exact preview?", "context": ["Synthetic test"],
            "options": [{"id": "allow", "description": "Exact append only", "plan_surface_authorization": payload},
                        {"id": "deny", "description": "Keep current scope"}],
            "recommendation": {"option": "allow", "reasons": ["Reviewed delta"], "tradeoffs": []},
            "scope": ["P-001"], "constraints": []}


def test_schema_accepts_native_plan_surface_authorization():
    root = proposal(grant(wire_preview()))
    root.update(id="DEC-001", task_id="TASK-042", status="PROPOSED", selected=None, created_at="now",
                accepted_at=None, supersedes=None, superseded_by=None)
    assert Draft7Validator(read_schema("decision.schema.json")).is_valid(root)


@pytest.fixture
def harness(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    init_harness(tmp_path)
    root = tmp_path / ".harness"
    task = yaml.safe_load((root / "current-task.yaml").read_bytes())
    task["task"]["id"] = "TASK-042"
    task["state"] = "IMPLEMENTING"
    task["risk"] = {"level": "Q3", "profile": "STRICT", "escalation_history": [],
                    "dimensions": {name: "high" for name in
                                   ("scope", "contract", "data", "authorization", "security", "concurrency", "deployment")},
                    "user_changes": {"paths": [], "fingerprint": "sha256:" + "0" * 64}}
    task["plan_reconciliation"] = {"enabled": True, "mode": "task_and_final"}
    (root / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
    plan = {"version": 1, "items": [{"id": "P-001", "intent": "Active item", "surfaces": ["src/old.py"]}]}
    execution = {"version": 2, "plan": {"path": ".harness/plan.yaml", "fingerprint": semantic_plan_fingerprint(plan)},
                 "items": {}, "sequence": 0, "transitions": []}
    execution = append_plan_transition(plan, execution, {"item": "P-001", "action": "BEGIN",
                                                        "from": "PENDING", "to": "IN_PROGRESS"})
    for name, value in [("plan.yaml", plan), ("plan-execution.yaml", execution)]:
        (root / name).write_text(yaml.safe_dump(value, sort_keys=False))
    return root


def tree(root):
    return {str(p.relative_to(root)): (p.stat().st_ino, p.read_bytes())
            for p in root.rglob("*") if p.is_file()}


def preview(root, paths=("src/new.py",), reason="  Scope reason preserved  ", decision_id=None):
    from harness.plan_surface_append import preview_surface_append
    return preview_surface_append(root, "P-001", paths, reason=reason, decision_id=decision_id)


def accept(root, body, option="allow"):
    record = decision.propose(root, proposal(grant(body)))
    source = "accepted_recommendation" if option == "allow" else "user_override"
    return decision.accept(root, record["id"], option, source)


def test_preview_is_deterministic_and_never_writes(harness):
    before = tree(harness.parent)
    a = preview(harness, ("src/z.py", "src/a.py"))
    b = preview(harness, ("src/a.py", "src/z.py"))
    assert a == b
    assert a["mode"] == "dry_run" and a["authorization"] is None
    assert a["preview"]["append_surfaces"] == ["src/a.py", "src/z.py"]
    assert a["preview"]["reason"] == "  Scope reason preserved  "
    assert tree(harness.parent) == before


def test_selected_native_grant_is_checked_without_directory_scan_or_writes(harness, monkeypatch):
    from harness import source_access
    first = preview(harness)
    record = accept(harness, first["preview"])
    before = tree(harness.parent)
    monkeypatch.setattr(source_access, "members", lambda *a, **k: pytest.fail("preview enumerated a namespace"))
    result = preview(harness, decision_id=record["id"])
    assert result["preview_sha256"] == first["preview_sha256"]
    assert result["authorization"] == {"decision_id": record["id"], "option": "allow",
                                        "sha256": "sha256:" + sha256((harness / "decisions" / (record["id"] + ".yaml")).read_bytes()).hexdigest()}
    assert tree(harness.parent) == before


@pytest.mark.parametrize("code,want", [("CONTEXT_STALE", "PLAN_APPEND_SOURCE_CHANGED"),
                                      ("CONTEXT_SCOPE_VIOLATION", "PLAN_APPEND_SOURCE_INVALID")])
def test_source_access_staleness_is_reported_without_payload(harness, monkeypatch, code, want):
    from harness import source_access
    from harness.context.model import ContextBuildError

    def stale(*args, **kwargs):
        raise ContextBuildError(code, "private source payload must not leak")

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", stale)
    with pytest.raises(ValueError, match="^" + want + "$") as caught:
        preview(harness)
    assert "private source payload" not in str(caught.value)
    assert caught.value.__suppress_context__


def test_preview_detects_same_byte_inode_replacement(harness, monkeypatch):
    from harness import source_access
    original = source_access.read_regular_snapshot_beneath
    replaced = False

    def read(path, root, **kwargs):
        nonlocal replaced
        result = original(path, root, **kwargs)
        if path.name == "plan.yaml" and not replaced:
            replaced = True
            candidate = root / "replacement.yaml"
            candidate.write_bytes(result.content)
            candidate.replace(path)
        return result

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", read)
    with pytest.raises(ValueError, match="^PLAN_APPEND_SOURCE_CHANGED$"):
        preview(harness)


@pytest.mark.parametrize("paths", [("src/new.py", "src/new.py"), ("src/old.py",), ("../out.py",),
                                    ("/tmp/out.py",), ("src//out.py",), (".harness/plan.yaml",), ()])
def test_preview_rejects_invalid_or_already_owned_paths(harness, paths):
    with pytest.raises(ValueError):
        preview(harness, paths)


def test_preview_rejects_symlink_ancestor(harness):
    (harness.parent / "linked").symlink_to(harness.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        preview(harness, ("linked/out.py",))


@pytest.mark.parametrize("state", ["SPECIFYING", "VERIFYING", "REVIEWING", "DONE"])
def test_preview_rejects_nonimplementing_task(harness, state):
    path = harness / "current-task.yaml"
    task = yaml.safe_load(path.read_bytes())
    task["state"] = state
    path.write_text(yaml.safe_dump(task))
    with pytest.raises(ValueError):
        preview(harness)


@pytest.mark.parametrize("damage", ["unselected", "reason", "plan-version", "plan-bytes", "constraints", "index", "superseded",
                                     "duplicate-option", "dangling-recommendation", "wrong-source", "wrong-task"])
def test_preview_rejects_unbound_or_invalid_selected_authority(harness, damage):
    first = preview(harness)
    record = accept(harness, first["preview"], "deny" if damage == "unselected" else "allow")
    file = harness / "decisions" / (record["id"] + ".yaml")
    if damage == "reason":
        with pytest.raises(ValueError):
            preview(harness, reason="Changed reason", decision_id=record["id"])
        return
    if damage == "plan-bytes":
        path = harness / "plan.yaml"
        path.write_bytes(path.read_bytes() + b"\n")
    elif damage == "plan-version":
        body = record["options"][0]["plan_surface_authorization"]["preview"]
        body["plan_fingerprint"] = "sha256:" + "0" * 64
        record["options"][0]["plan_surface_authorization"] = grant(body)
    elif damage == "constraints":
        record["constraints"] = ["uninterpreted restriction"]
    elif damage == "index":
        path = harness / "decisions/index.yaml"
        value = yaml.safe_load(path.read_bytes())
        value["decisions"][0]["sha256"] = "sha256:" + "0" * 64
        path.write_text(yaml.safe_dump(value))
    elif damage == "superseded":
        record["superseded_by"] = "DEC-999"
    elif damage == "duplicate-option":
        record["options"][1]["id"] = "allow"
    elif damage == "dangling-recommendation":
        record["recommendation"]["option"] = "absent"
        record["selected"]["source"] = "user_override"
    elif damage == "wrong-source":
        record["selected"]["source"] = "user_override"
    elif damage == "wrong-task":
        record["task_id"] = "TASK-999"
    if damage not in {"plan-bytes", "index", "unselected"}:
        file.write_text(yaml.safe_dump(record, sort_keys=False))
        # A forged but self-consistent synthetic index must not hide a missing
        # semantic selection check behind a simpler raw-hash mismatch.
        index_path = harness / "decisions/index.yaml"
        index = yaml.safe_load(index_path.read_bytes())
        index["decisions"][0] = {**{key: record[key] for key in
                                   ("id", "task_id", "status", "supersedes", "superseded_by")},
                                 "sha256": "sha256:" + sha256(file.read_bytes()).hexdigest()}
        index_path.write_text(yaml.safe_dump(index, sort_keys=False))
    before = tree(harness.parent)
    with pytest.raises(ValueError):
        preview(harness, decision_id=record["id"])
    assert tree(harness.parent) == before


def test_cli_dry_run_is_read_only(harness, monkeypatch, capsys):
    import json

    from harness.cli import main
    monkeypatch.chdir(harness.parent)
    before = tree(harness.parent)
    assert main(["plan", "append-surfaces", "P-001", "--surface", "src/new.py", "--reason", "Review scope", "--dry-run", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "dry_run" and result["preview"]["item_id"] == "P-001"
    assert tree(harness.parent) == before


def test_cli_checks_authority_but_exposes_no_apply(harness, monkeypatch, capsys):
    import json

    from harness.cli import main
    record = accept(harness, preview(harness, reason="Exact CLI reason")["preview"])
    monkeypatch.chdir(harness.parent)
    before = tree(harness.parent)
    args = ["plan", "append-surfaces", "P-001", "--surface", "src/new.py", "--reason", "Exact CLI reason",
            "--decision", record["id"], "--json"]
    assert main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["authorization"]["decision_id"] == record["id"]
    with pytest.raises(SystemExit) as caught:
        main([*args, "--apply"])
    assert caught.value.code == 2
    assert tree(harness.parent) == before


@pytest.mark.parametrize("field", ["harness_identity", "task_source", "plan_source", "execution_source", "append_surfaces"])
def test_rehashed_wrong_preview_facts_cannot_authorize(harness, field):
    body = preview(harness)["preview"]
    if field == "harness_identity":
        body[field][1] += 1
    elif field == "append_surfaces":
        body[field] = ["src/other.py"]
    else:
        body[field]["inode"] += 1
    record = accept(harness, body)
    with pytest.raises(ValueError, match="^PLAN_SURFACE_PREVIEW_MISMATCH$"):
        preview(harness, decision_id=record["id"])


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("legacy", ["storage_authorization", "test_scope_authorization"])
def test_schema_rejects_mixed_domains_even_on_unselected_option(selected, legacy):
    record = proposal(grant(wire_preview()))
    record.update(id="DEC-001", task_id="TASK-042", status="PROPOSED", selected=None,
                  created_at="now", accepted_at=None, supersedes=None, superseded_by=None)
    storage = {"version": 1, "task_id": "TASK-042", "workspace_id": "a" * 32, "store_id": None,
               "operation": "ACTIVATE", "plan_digest": "sha256:" + "a" * 64, "scope_digest": "sha256:" + "b" * 64}
    test_scope = {"version": 1, "task_id": "TASK-042", "operation": "MIGRATE", "expected_impact_hash": "sha256:" + "a" * 64,
                  "contract_hash": "sha256:" + "b" * 64, "original_source": None, "retirements": [], "bindings": [], "plan_refs": []}
    payload = storage if legacy == "storage_authorization" else test_scope
    option = record["options"][0]
    option[legacy] = payload
    if not selected:
        record["recommendation"]["option"] = "deny"
    record.update(status="ACCEPTED", accepted_at="now",
                  selected={"option": record["recommendation"]["option"],
                            "source": "accepted_recommendation", "decided_by": "user"})
    schema = Draft7Validator(read_schema("decision.schema.json"))
    assert not schema.is_valid(record)
    del option["plan_surface_authorization"]
    option["storage_authorization"] = storage
    option["test_scope_authorization"] = test_scope
    assert schema.is_valid(record), "legacy-only grant combinations must keep their existing shape semantics"


@pytest.mark.parametrize("damage", ["unknown", "missing-before", "bool-version", "bool-inode", "bad-digest", "empty-reason"])
def test_schema_rejects_bad_closed_preview(damage):
    body = wire_preview()
    if damage == "unknown":
        body["force"] = True
    elif damage == "missing-before":
        del body["execution_source"]
    elif damage == "bool-version":
        body["version"] = True
    elif damage == "bool-inode":
        body["task_source"]["inode"] = True
    elif damage == "bad-digest":
        body["plan_fingerprint"] += "\\n"
    else:
        body["reason"] = "  "
    record = proposal(grant(body))
    record.update(id="DEC-001", task_id="TASK-042", status="PROPOSED", selected=None,
                  created_at="now", accepted_at=None, supersedes=None, superseded_by=None)
    assert not Draft7Validator(read_schema("decision.schema.json")).is_valid(record)


@pytest.mark.parametrize("reason", [None, "", "  "])
def test_preview_requires_explicit_nonblank_reason(harness, reason):
    with pytest.raises(ValueError, match="^PLAN_SURFACE_REASON_REQUIRED$"):
        preview(harness, reason=reason)


def test_preview_respects_protected_paths_without_adopting_them(harness):
    path = harness / "current-task.yaml"
    task = yaml.safe_load(path.read_bytes())
    task["scope"] = {"owned_paths": [], "protected_user_paths": ["src/private/**"]}
    path.write_text(yaml.safe_dump(task, sort_keys=False))
    before = tree(harness.parent)
    with pytest.raises(ValueError, match="^PLAN_SURFACE_PROTECTED$"):
        preview(harness, ("src/private/new.py",))
    assert tree(harness.parent) == before


def test_preview_does_not_enable_internal_v3_model_as_native_authority(harness):
    from test_plan_versioning import versioned

    from harness.plan_surface_append import preview_surface_append

    _, _, plan, journal = versioned()
    journal["task_id"] = "TASK-042"
    journal["events"][0]["decision_receipt"]["task_id"] = "TASK-042"
    for name, value in [("plan.yaml", plan), ("plan-execution.yaml", journal)]:
        (harness / name).write_text(yaml.safe_dump(value, sort_keys=False))
    before = tree(harness.parent)
    with pytest.raises(ValueError, match="^PLAN_APPEND_SOURCE_INVALID$"):
        preview_surface_append(harness, "P-002", ("src/another.py",), reason="No structural-only v3 authority")
    assert tree(harness.parent) == before
