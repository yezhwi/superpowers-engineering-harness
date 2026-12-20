from pathlib import Path

import pytest
import yaml

from harness.init import init_harness


def setup_harness(path: Path) -> Path:
    init_harness(path)
    task_path = path / ".harness" / "current-task.yaml"
    task = yaml.safe_load(task_path.read_text())
    task["task"]["id"] = "TASK-042"
    task_path.write_text(yaml.safe_dump(task))
    return path / ".harness"


def proposal(*, topic: str = "cache", recommendation: str = "redis") -> dict:
    return {
        "topic": topic,
        "question": "Which cache should be used?",
        "context": ["repository has Redis client"],
        "options": [
            {"id": "local", "description": "in-process cache"},
            {"id": "redis", "description": "shared cache"},
        ],
        "recommendation": {
            "option": recommendation,
            "reasons": ["existing infrastructure"],
            "tradeoffs": ["network dependency"],
        },
        "scope": ["src/service/**"],
        "constraints": ["do not add another cache"],
    }


def maintenance_record():
    """Complete unpublished wire input, not a receipt or real maintenance grant."""
    import hashlib
    import json

    digest = "sha256:" + "a" * 64
    receipt = lambda ref: {"ref": ref, "sha256": digest, "head": "1" * 40,
                           "workspace": digest}
    required = ["tests/test_x.py"]
    preview = {
        "version": 1, "operation_id": "0" * 32, "task_id": "TASK-042",
        "finding_id": "FND-001", "finding_status": "CLOSED",
        "before_finding_sha256": digest, "immutable_finding_sha256": digest,
        "origin": {"operation_id": "0" * 32, "finding_sha256": digest},
        "prior_events": [],
        "registered_receipts": [
            {**receipt("green.json"), "expected_success": True,
             "subject": {"kind": "finding", "id": "FND-001"},
             "test": "tests/test_x.py::test_x", "execution_sha256": digest},
            {**receipt("red.json"), "expected_success": False,
             "subject": {"kind": "finding", "id": "FND-001"},
             "test": "tests/test_x.py::test_x", "execution_sha256": digest},
        ],
        "old_green": receipt("green.json"), "new_green": receipt("new-green.json"),
        "proof_kind": "single", "old_closure": [receipt("closure.json")],
        "new_closure": [receipt("new-closure.json")],
        "target_head": "1" * 40, "target_workspace": digest,
        "directory_before": {"state": "absent"},
        "required_tests": required,
        "required_tests_sha256": "sha256:" + hashlib.sha256(
            json.dumps(required, separators=(",", ":")).encode()).hexdigest(),
        "regression_test": "tests/test_x.py::test_x",
        "regression_file_sha256": digest,
        "previous_regression_file_sha256": None,
        "reason": "  Explicit source review 中文  ",
        "source_review": {"legacy_sources_and_scenario_confirmed": True,
                          "current_test_scenario_confirmed": True},
    }
    grant = {"version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": preview,
             "preview_sha256": "sha256:" + hashlib.sha256(json.dumps(
                 preview, sort_keys=True, separators=(",", ":"),
                 ensure_ascii=False, allow_nan=False).encode()).hexdigest()}
    return {"id": "DEC-001", "task_id": "TASK-042", "status": "ACCEPTED",
            "topic": "Terminal proof maintenance", "question": "Accept exact preview?",
            "context": ["Unpublished Schema input only"],
            "options": [{"id": "maintain", "description": "Exact preview only",
                         "proof_maintenance_authorization": grant},
                        {"id": "keep", "description": "No maintenance"}],
            "recommendation": {"option": "maintain", "reasons": ["Source reviewed"],
                               "tradeoffs": []},
            "selected": {"option": "maintain", "source": "accepted_recommendation",
                         "decided_by": "user"},
            "scope": ["FND-001"], "constraints": [], "created_at": "created",
            "accepted_at": "accepted", "supersedes": None, "superseded_by": None}


@pytest.fixture
def maintenance_decision():
    return maintenance_record()


def test_maintenance_grant_schema_accepts_complete_preview(maintenance_decision):
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    assert Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


def other_authorization(kind):
    digest = "sha256:" + "a" * 64
    if kind == "storage_authorization":
        return {"version": 1, "task_id": "TASK-042", "workspace_id": "0" * 32,
                "store_id": None, "operation": "ACTIVATE", "plan_digest": digest,
                "scope_digest": digest}
    if kind == "plan_surface_authorization":
        from test_plan_surface_preview import grant, wire_preview

        return grant(wire_preview())
    return {"version": 1, "task_id": "TASK-042", "operation": "MIGRATE",
            "expected_impact_hash": digest, "contract_hash": digest,
            "original_source": None, "retirements": [], "bindings": [], "plan_refs": []}


@pytest.mark.parametrize("position", [0, 1], ids=["selected", "unselected"])
@pytest.mark.parametrize("kind", ["test_scope_authorization", "storage_authorization",
                                  "plan_surface_authorization"])
def test_maintenance_grant_schema_rejects_mixed_option(maintenance_decision, position, kind):
    from copy import deepcopy

    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    grant = deepcopy(maintenance_decision["options"][0]["proof_maintenance_authorization"])
    option = maintenance_decision["options"][position]
    option["proof_maintenance_authorization"] = grant
    option[kind] = other_authorization(kind)
    assert not Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


@pytest.mark.parametrize("kinds", [("test_scope_authorization",), ("storage_authorization",),
                                   ("test_scope_authorization", "storage_authorization"),
                                   ("plan_surface_authorization",)])
def test_maintenance_schema_preserves_other_grants_and_legacy_combination(maintenance_decision, kinds):
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    option = maintenance_decision["options"][0]
    del option["proof_maintenance_authorization"]
    option.update({kind: other_authorization(kind) for kind in kinds})
    assert Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


@pytest.mark.parametrize("field", list(maintenance_record()["options"][0]["proof_maintenance_authorization"]["preview"]))
def test_maintenance_grant_schema_requires_every_preview_field(maintenance_decision, field):
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    del maintenance_decision["options"][0]["proof_maintenance_authorization"]["preview"][field]
    assert not Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


@pytest.mark.parametrize("path,value", [
    (("version",), True), (("operation_id",), "A" * 32),
    (("task_id",), "TASK-042\n"), (("finding_id",), "FND-001\n"),
    (("finding_status",), "FIXED"), (("target_head",), "1" * 40 + "\n"),
    (("before_finding_sha256",), "sha256:" + "a" * 64 + "\n"),
    (("regression_file_sha256",), "bad"), (("previous_regression_file_sha256",), "bad"),
    (("publication_id",), "0" * 32), (("reason",), " \t\n"),
    (("directory_before",), None), (("directory_before",), {"state": "file"}),
    (("directory_before",), {"state": "absent", "inode": 3}),
    (("directory_before",), {"state": "existing", "device": True, "inode": 3}),
    (("directory_before",), {"state": "existing", "device": 0, "inode": False}),
    (("directory_before",), {"state": "existing", "device": -1, "inode": 3}),
    (("directory_before",), {"state": "existing", "device": 0, "inode": 0}),
    (("directory_before",), {"state": "existing", "device": 0, "inode": 3, "path": "/tmp"}),
    (("source_review", "legacy_sources_and_scenario_confirmed"), False),
    (("source_review", "current_test_scenario_confirmed"), 1),
    (("source_review", "unknown"), True),
    (("source_review",), {"current_test_scenario_confirmed": True}),
    (("old_green", "ref"), "../green.json"), (("old_green", "ref"), ".."),
    (("old_green", "ref"), "."), (("old_green", "ref"), "\\green.json"),
    (("old_green", "ref"), "green\x00.json"), (("old_green", "ref"), "/green.json"),
    (("new_green", "ref"), "green.json\n"), (("new_green", "unknown"), True),
    (("origin", "unknown"), True), (("registered_receipts",), []),
    (("required_tests",), []), (("required_tests",), ["x.py", "x.py"]),
    (("old_closure",), []), (("new_closure",), []),
])
def test_maintenance_grant_schema_rejects_malformed_preview(maintenance_decision, path, value):
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    node = maintenance_decision["options"][0]["proof_maintenance_authorization"]["preview"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    assert not Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


@pytest.mark.parametrize("field,value", [("version", True), ("operation", "APPEND_SURFACES"),
                                        ("preview_sha256", "sha256:" + "a" * 64 + "\n"),
                                        ("unknown", "private payload")])
def test_maintenance_grant_schema_closes_grant_envelope(maintenance_decision, field, value):
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    maintenance_decision["options"][0]["proof_maintenance_authorization"][field] = value
    assert not Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)


def test_native_decision_can_propose_and_accept_exact_maintenance_payload(tmp_path, maintenance_decision):
    from harness.decision import accept, propose
    from harness.proof_history import _selected_maintenance_grant

    root = setup_harness(tmp_path)
    body = {key: maintenance_decision[key] for key in
            ("topic", "question", "context", "options", "recommendation", "scope", "constraints")}
    created = propose(root, body)
    assert created["status"] == "PROPOSED" and created["selected"] is None
    accepted = accept(root, created["id"], "maintain", "accepted_recommendation")
    expected = maintenance_decision["options"][0]["proof_maintenance_authorization"]
    assert _selected_maintenance_grant(accepted, task_id="TASK-042", decision_id=created["id"]) == expected


def test_first_decision_write_creates_metadata_index(tmp_path):
    from harness.decision import propose

    harness_dir = setup_harness(tmp_path)
    created = propose(harness_dir, proposal())

    index = yaml.safe_load((harness_dir / "decisions/index.yaml").read_text())
    assert index["decisions"][0] == {
        "id": created["id"],
        "task_id": "TASK-042",
        "status": "PROPOSED",
        "supersedes": None,
        "superseded_by": None,
        "sha256": index["decisions"][0]["sha256"],
    }
    assert index["decisions"][0]["sha256"].startswith("sha256:")


def test_reindex_updates_metadata_after_manual_body_edit(tmp_path):
    from harness.decision import load_decision_index, propose, reindex

    harness_dir = setup_harness(tmp_path)
    created = propose(harness_dir, proposal())
    path = harness_dir / f"decisions/{created['id']}.yaml"
    body = yaml.safe_load(path.read_text())
    body["status"] = "REJECTED"
    path.write_text(yaml.safe_dump(body, sort_keys=False))

    reindex(harness_dir)

    assert load_decision_index(harness_dir)[0]["status"] == "REJECTED"


def test_decision_index_rejects_duplicate_ids(tmp_path):
    from harness.decision import DecisionError, load_decision_index, propose

    harness_dir = setup_harness(tmp_path)
    propose(harness_dir, proposal())
    path = harness_dir / "decisions/index.yaml"
    index = yaml.safe_load(path.read_text())
    index["decisions"].append(dict(index["decisions"][0]))
    path.write_text(yaml.safe_dump(index))

    with pytest.raises(DecisionError, match="DECISION_INDEX_INVALID"):
        load_decision_index(harness_dir)


def test_accept_persists_recommended_option_without_mutating_proposal(tmp_path):
    """Break caught: accepted choice missing from persisted decision record."""
    from harness.decision import accept, load_decision, propose

    harness_dir = setup_harness(tmp_path)
    created = propose(harness_dir, proposal())

    accepted = accept(harness_dir, created["id"], "redis", "accepted_recommendation")

    assert accepted["status"] == "ACCEPTED"
    assert accepted["selected"] == {
        "option": "redis",
        "source": "accepted_recommendation",
        "decided_by": "user",
    }
    assert load_decision(harness_dir, created["id"])["selected"] == accepted["selected"]


def test_user_override_preserves_selected_option_distinct_from_recommendation(tmp_path):
    """Break caught: user override silently replaced by agent recommendation."""
    from harness.decision import accept, propose

    created = propose(setup_harness(tmp_path), proposal())

    accepted = accept(tmp_path / ".harness", created["id"], "local", "user_override")

    assert accepted["recommendation"]["option"] == "redis"
    assert accepted["selected"]["option"] == "local"
    assert accepted["selected"]["source"] == "user_override"


def test_supersede_proposal_keeps_original_active(tmp_path):
    """Break caught: replacement proposal prematurely changes accepted truth."""
    from harness.decision import accept, load_decision, propose, supersede

    harness_dir = setup_harness(tmp_path)
    original = propose(harness_dir, proposal())
    accept(harness_dir, original["id"], "redis", "accepted_recommendation")

    old, replacement = supersede(
        harness_dir, original["id"], proposal(topic="cache-v2", recommendation="local")
    )

    assert old["status"] == "ACCEPTED"
    assert old["selected"]["option"] == "redis"
    assert old["superseded_by"] is None
    assert replacement["status"] == "PROPOSED"
    assert replacement["supersedes"] == original["id"]
    assert load_decision(harness_dir, original["id"])["status"] == "ACCEPTED"


def test_accepted_supersede_replaces_original_decision(tmp_path):
    from harness.decision import accept, load_decision, propose, supersede

    harness_dir = setup_harness(tmp_path)
    original = propose(harness_dir, proposal())
    accept(harness_dir, original["id"], "redis", "accepted_recommendation")
    _, replacement = supersede(harness_dir, original["id"], proposal(topic="replacement"))

    accepted = accept(harness_dir, replacement["id"], "redis", "accepted_recommendation")

    assert accepted["status"] == "ACCEPTED"
    assert load_decision(harness_dir, original["id"])["status"] == "SUPERSEDED"
    assert load_decision(harness_dir, original["id"])["superseded_by"] == replacement["id"]


def test_supersede_publish_failure_preserves_accepted_original(tmp_path, monkeypatch):
    """Break caught: partial supersede leaves accepted decision chain broken."""
    from harness.decision import accept, load_decision, propose, supersede

    harness_dir = setup_harness(tmp_path)
    original = propose(harness_dir, proposal())
    accept(harness_dir, original["id"], "redis", "accepted_recommendation")

    def fail_publish(*args, **kwargs):
        raise OSError("injected publication failure")

    monkeypatch.setattr("harness.decision.publish", fail_publish, raising=False)
    with pytest.raises(OSError, match="injected publication failure"):
        supersede(harness_dir, original["id"], proposal(topic="replacement"))

    persisted = load_decision(harness_dir, original["id"])
    assert persisted["status"] == "ACCEPTED"
    assert persisted["superseded_by"] is None


def test_accept_rejects_wrong_selection_source(tmp_path):
    """Break caught: recommended choice can be falsely recorded as user override."""
    from harness.decision import DecisionError, accept, propose

    harness_dir = setup_harness(tmp_path)
    created = propose(harness_dir, proposal())

    with pytest.raises(DecisionError, match="DECISION_SELECTION_SOURCE_INVALID"):
        accept(harness_dir, created["id"], "redis", "user_override")


def test_decision_id_path_escape_rejected_before_lookup(tmp_path):
    from harness.decision import DecisionError, load_decision

    with pytest.raises(DecisionError, match="DECISION_ID_INVALID"):
        load_decision(setup_harness(tmp_path), "DEC-../../../escape")


def test_decision_id_requires_exact_pattern(tmp_path):
    from harness.decision import DecisionError, load_decision

    with pytest.raises(DecisionError, match="DECISION_ID_INVALID"):
        load_decision(setup_harness(tmp_path), "DEC-1.yaml")


@pytest.fixture
def decision_read_case(tmp_path):
    from harness import decision

    root = setup_harness(tmp_path)
    record = decision.propose(root, proposal())
    return root, record


def test_read_session_keeps_reads_validation_and_mutable_results_independent(decision_read_case, monkeypatch):
    from harness import decision

    root, record = decision_read_case
    path = root / f"decisions/{record['id']}.yaml"
    reads = []
    original = decision.source_access.read_text

    def read(member, *args, **kwargs):
        if member == path:
            reads.append(member)
        return original(member, *args, **kwargs)

    monkeypatch.setattr(decision.source_access, "read_text", read)
    with decision._read_session():
        first = decision.load_decision(root, record["id"])
        first["context"].append("caller-local mutation")
        second = decision.load_decision(root, record["id"])
        assert second["context"] == ["repository has Redis client"]
        first["topic"] = None
        with pytest.raises(decision.DecisionError, match="DECISION_RECORD_INVALID"):
            decision._validate(first)
        changed = dict(record, status="INVALID")
        path.write_text(yaml.safe_dump(changed))
        with pytest.raises(decision.DecisionError, match="DECISION_RECORD_INVALID"):
            decision.load_decision(root, record["id"])
    assert reads == [path, path, path]


@pytest.mark.parametrize("kind", ["changed", "malformed"])
def test_read_session_uses_current_schema_and_rechecks_preparation(decision_read_case, monkeypatch, kind):
    from jsonschema import SchemaError

    from harness import decision

    _, record = decision_read_case
    original = decision._schema
    reads = []

    def schema():
        document = original()
        reads.append(True)
        if len(reads) > 1:
            if kind == "malformed":
                document["type"] = "not-a-schema-type"
            else:
                document["properties"]["topic"] = {"const": "different topic"}
        return document

    monkeypatch.setattr(decision, "_schema", schema)
    with decision._read_session():
        decision._validate(record)
        with pytest.raises(SchemaError if kind == "malformed" else decision.DecisionError):
            decision._validate(record)
    assert len(reads) == 2


def test_read_session_does_not_hide_invalid_yaml_or_nonmapping_replacement(decision_read_case):
    from harness import decision

    root, record = decision_read_case
    path = root / f"decisions/{record['id']}.yaml"
    with decision._read_session():
        decision.load_decision(root, record["id"])
        for replacement in ("[", "[]"):
            path.write_text(replacement)
            with pytest.raises(decision.DecisionError, match="DECISION_RECORD_INVALID"):
                decision.load_decision(root, record["id"])


@pytest.mark.parametrize("failure", [None, ValueError, KeyboardInterrupt, SystemExit])
def test_read_session_nested_and_copied_contexts_do_not_extend_lifetime(decision_read_case, monkeypatch, failure):
    from contextlib import nullcontext
    from contextvars import copy_context

    from harness import decision

    root, record = decision_read_case
    body = (root / f"decisions/{record['id']}.yaml").read_text()
    parses = []
    original = yaml.safe_load

    def parse(text, *args, **kwargs):
        if text == body:
            parses.append(True)
        return original(text, *args, **kwargs)

    monkeypatch.setattr(yaml, "safe_load", parse)
    with pytest.raises(failure) if failure else nullcontext():
        with decision._read_session():
            decision.load_decision(root, record["id"])
            captured = copy_context()
            with decision._read_session():
                decision.load_decision(root, record["id"])
            decision.load_decision(root, record["id"])
            if failure:
                raise failure()
    assert len(parses) == 2
    captured.run(decision.load_decision, root, record["id"])
    captured.run(decision.load_decision, root, record["id"])
    with decision._read_session():
        decision.load_decision(root, record["id"])
        decision.load_decision(root, record["id"])
    assert len(parses) == 5


def test_read_sessions_in_crossing_threads_keep_private_lifetimes(decision_read_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    from harness import decision

    root, record = decision_read_case
    body = (root / f"decisions/{record['id']}.yaml").read_text()
    first_read, second_read, first_closed = Event(), Event(), Event()
    parses, lock = [], Lock()
    original = yaml.safe_load

    def parse(text, *args, **kwargs):
        if text == body:
            with lock:
                parses.append(True)
        return original(text, *args, **kwargs)

    def first():
        with decision._read_session():
            decision.load_decision(root, record["id"])
            first_read.set()
            assert second_read.wait(10)
        first_closed.set()

    def second():
        assert first_read.wait(10)
        with decision._read_session():
            decision.load_decision(root, record["id"])
            second_read.set()
            assert first_closed.wait(10)
            decision.load_decision(root, record["id"])

    monkeypatch.setattr(yaml, "safe_load", parse)
    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(first), executor.submit(second)]
        for job in jobs:
            job.result(timeout=20)
    assert len(parses) == 2


@pytest.mark.parametrize("failure", [ValueError, KeyboardInterrupt])
def test_generate_failure_does_not_leave_decision_reuse_active(decision_read_case, monkeypatch, failure):
    import subprocess

    from harness import decision
    from harness.context import store

    root, record = decision_read_case
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "baseline"]):
        subprocess.run(["git", *args], cwd=root.parent, check=True, capture_output=True)
    body = (root / f"decisions/{record['id']}.yaml").read_text()
    parses = []
    original = yaml.safe_load

    def parse(text, *args, **kwargs):
        if text == body:
            parses.append(True)
        return original(text, *args, **kwargs)

    injected = []

    def fail(*args, **kwargs):
        injected.append(True)
        decision.load_decision(root, record["id"])
        raise failure()

    monkeypatch.setattr(yaml, "safe_load", parse)
    monkeypatch.setattr(store, "build_context_with_source", fail)
    with pytest.raises(failure):
        store.generate_context(root)
    assert injected == [True]
    decision.load_decision(root, record["id"])
    decision.load_decision(root, record["id"])
    assert len(parses) == 3


def test_read_session_preserves_best_match_validation_error(decision_read_case):
    from harness import decision

    _, record = decision_read_case
    invalid = dict(record, topic=None, status="BAD", options=[])
    with pytest.raises(decision.DecisionError) as baseline:
        decision._validate(invalid)
    with decision._read_session():
        decision._validate(record)
        with pytest.raises(decision.DecisionError) as reused:
            decision._validate(invalid)
    one, two = baseline.value.__cause__, reused.value.__cause__
    assert (type(one), one.message, one.json_path, list(one.schema_path)) == (
        type(two), two.message, two.json_path, list(two.schema_path)
    )
