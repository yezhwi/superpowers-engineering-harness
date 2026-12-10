"""Terminal-proof canonicalization contracts; raw unit inputs are not test receipts.

New domain imports are intentionally local: admission can inspect real tests
without pretending the not-yet-implemented API has passed execution or RED.
"""

import hashlib
import importlib
from pathlib import Path

import pytest


@pytest.fixture
def evidence_root(tmp_path):
    root = tmp_path / ".harness"
    (root / "evidence").mkdir(parents=True)
    return root


def canonical(root: Path, refs, kind="batch"):
    domain = importlib.import_module("harness.proof_history")
    result = domain.canonical_closure_members(root, tuple(refs), kind=kind)
    assert isinstance(result, tuple), "canonical member API must return an immutable tuple"
    return result


def write_input(root, name, raw=b'{"unit_input":true}'):
    path = root / "evidence" / name
    path.write_bytes(raw)
    return path


def sized_json(size):
    prefix, suffix = b'{"padding":"', b'"}'
    assert size >= len(prefix) + len(suffix)
    return prefix + b"x" * (size - len(prefix) - len(suffix)) + suffix


def test_members_are_sorted_by_canonical_ref_and_bind_exact_raw_bytes(evidence_root):
    a = write_input(evidence_root, "a.json", b'{"value": 1}\n')
    z = write_input(evidence_root, "z.json", b'{"value":2}')
    result = canonical(evidence_root, [z.name, a.name])
    assert tuple(row["ref"] for row in result) == ("a.json", "z.json")
    for row, path in zip(result, [a, z], strict=True):
        assert row["sha256"] == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_input_order_does_not_change_canonical_members(evidence_root):
    write_input(evidence_root, "a.json")
    write_input(evidence_root, "b.json")
    assert canonical(evidence_root, ["a.json", "b.json"]) == canonical(
        evidence_root, ["b.json", "a.json"]
    )


def test_same_receipt_alias_is_rejected_not_silently_deduplicated(evidence_root):
    path = write_input(evidence_root, "a.json")
    aliases = [str(path), ".harness/evidence/a.json"]
    for alias in aliases:
        with pytest.raises((ValueError, OSError)):
            canonical(evidence_root, ["a.json", alias])


def test_receipt_symlink_cannot_be_adopted_as_a_canonical_member(evidence_root):
    write_input(evidence_root, "a.json")
    write_input(evidence_root, "b.json")
    (evidence_root / "evidence" / "alias.json").symlink_to("a.json")
    with pytest.raises((ValueError, OSError)):
        canonical(evidence_root, ["alias.json", "b.json"])


def test_outside_evidence_and_parent_components_are_rejected(evidence_root):
    write_input(evidence_root, "a.json")
    outside = evidence_root.parent / "outside.json"
    outside.write_bytes(b'{"not_a_receipt":true}')
    for reference in [str(outside), "../outside.json"]:
        with pytest.raises((ValueError, OSError)):
            canonical(evidence_root, ["a.json", reference])


@pytest.mark.parametrize("kind,count", [("single", 2), ("batch", 1), ("batch", 65)])
def test_proof_kind_enforces_single_and_batch_cardinality(evidence_root, kind, count):
    names = [f"r-{n:03d}.json" for n in range(count)]
    for name in names:
        write_input(evidence_root, name)
    with pytest.raises((ValueError, OSError)):
        canonical(evidence_root, names, kind=kind)


def test_four_mib_member_boundary_and_one_byte_over(evidence_root):
    limit = 4 * 1024 * 1024
    write_input(evidence_root, "large.json", sized_json(limit))
    write_input(evidence_root, "small.json")
    assert len(canonical(evidence_root, ["large.json", "small.json"])) == 2
    write_input(evidence_root, "large.json", sized_json(limit + 1))
    with pytest.raises((ValueError, OSError)):
        canonical(evidence_root, ["large.json", "small.json"])


def test_sixteen_mib_total_boundary_and_one_byte_over(evidence_root):
    member_limit = 4 * 1024 * 1024
    names = [f"large-{n}.json" for n in range(4)]
    for name in names:
        write_input(evidence_root, name, sized_json(member_limit))
    assert len(canonical(evidence_root, names)) == 4
    # All inputs remain valid JSON and individually <=4MiB; total is16MiB+1.
    write_input(evidence_root, names[0], sized_json(member_limit - 1))
    write_input(evidence_root, "extra.json", b"{}")
    with pytest.raises((ValueError, OSError)):
        canonical(evidence_root, [*names, "extra.json"])


def terminal_schema_input():
    """Schema-only document, never published or used as qualified proof."""
    return {
        "id": "FND-001", "task_id": "TASK-001", "category": "adversarial",
        "kind": "invariant_violation", "target": "INV-001",
        "scenario": "terminal proof metadata must not bypass its strict schema",
        "severity": "major", "status": "CLOSED", "test": "tests/test_x.py::test_x",
        "fix": "schema unit input",
        "confirmed_at": "2026-11-02T00:00:00Z", "verified_at": "2026-11-02T00:00:01Z",
        "regression_test": {"path": "tests/test_x.py::test_x",
                            "red_evidence": "red.json", "green_evidence": "green.json"},
        "evidence": "closure.json",
    }


def metadata_schema_input(count=1):
    return {
        "version": 1,
        "origin": {"operation_id": "0" * 32, "finding_sha256": "sha256:" + "1" * 64},
        "events": [{"ref": f"proof-maintenance/{i:032x}.json",
                    "sha256": "sha256:" + "2" * 64} for i in range(count)],
    }


def malformed_metadata_cases():
    import copy

    result = [pytest.param(None, id="null"), pytest.param({}, id="empty"),
              pytest.param(metadata_schema_input(0), id="no-events"),
              pytest.param(metadata_schema_input(65), id="event-limit-plus-one")]
    mutations = [
        ("unknown-version", lambda x: x.update(version=2)),
        ("unknown-field", lambda x: x.update(implicit_approval=True)),
        ("origin-unknown-field", lambda x: x["origin"].update(implicit_approval=True)),
        ("origin-bad-id", lambda x: x["origin"].update(operation_id="A" * 32)),
        ("origin-bad-digest", lambda x: x["origin"].update(finding_sha256="not-a-digest")),
        ("event-parent-escape", lambda x: x["events"][0].update(ref="../event.json")),
        ("event-absolute", lambda x: x["events"][0].update(ref="/proof-maintenance/" + "0" * 32 + ".json")),
        ("event-bad-digest", lambda x: x["events"][0].update(sha256="not-a-digest")),
        ("event-unknown-field", lambda x: x["events"][0].update(implicit_approval=True)),
        ("duplicate-event", lambda x: x["events"].append(copy.deepcopy(x["events"][0]))),
    ]
    for name, mutate in mutations:
        value = metadata_schema_input()
        mutate(value)
        result.append(pytest.param(value, id=name))
    return result


def finding_schema_validator():
    from jsonschema import Draft7Validator

    from harness.schema_resources import read_schema

    return Draft7Validator(read_schema("adversarial-finding.schema.json"))


@pytest.mark.parametrize("maintenance", malformed_metadata_cases())
def test_present_malformed_maintenance_metadata_is_rejected(maintenance):
    validator = finding_schema_validator()
    finding = terminal_schema_input()
    # Broken lifecycle fixtures must not masquerade as the requested RED.
    assert not list(validator.iter_errors(finding)), "baseline terminal input must be valid"
    finding["proof_maintenance"] = maintenance
    assert list(validator.iter_errors(finding)), "present malformed proof_maintenance was accepted"


@pytest.mark.parametrize("count", [1, 64])
def test_well_formed_metadata_shape_preserves_legacy_terminal_fields(count):
    validator = finding_schema_validator()
    finding = terminal_schema_input()
    finding["legacy_extension"] = "preserve existing root compatibility"
    assert not list(validator.iter_errors(finding))
    finding["proof_maintenance"] = metadata_schema_input(count)
    assert not list(validator.iter_errors(finding))


@pytest.mark.parametrize("field", ["event-ref", "event-digest", "origin-id", "origin-digest"])
def test_fixed_format_metadata_fields_reject_trailing_newline(field):
    validator = finding_schema_validator()
    finding = terminal_schema_input()
    metadata = metadata_schema_input()
    finding["proof_maintenance"] = metadata
    assert not list(validator.iter_errors(finding)), "well-formed shape must remain accepted"
    if field == "event-ref":
        metadata["events"][0]["ref"] += "\n"
    elif field == "event-digest":
        metadata["events"][0]["sha256"] += "\n"
    elif field == "origin-id":
        metadata["origin"]["operation_id"] += "\n"
    else:
        metadata["origin"]["finding_sha256"] += "\n"
    assert list(validator.iter_errors(finding)), "fixed-format field accepted a trailing newline"


def maintenance_event_schema_input(sequence=1, kind="single"):
    """Unpublished shape-only input; not a valid grant, receipt or event chain."""
    import base64
    import hashlib
    import json

    def digest(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def receipt(ref, head):
        return {"ref": ref, "sha256": "sha256:" + "a" * 64,
                "head": head * 40, "workspace": "sha256:" + "b" * 64}

    def pair(value):
        return {key: value[key] for key in ["ref", "sha256"]}

    operation = f"{sequence - 1:032x}"
    before = json.dumps(terminal_schema_input(), sort_keys=True).encode()
    old_green = receipt("old-green.json", "1")
    new_green = receipt("new-green.json", "2")
    count = 1 if kind == "single" else 2
    old_closure = [receipt(f"old-closure-{n}.json", "1") for n in range(count)]
    new_closure = [receipt(f"new-closure-{n}.json", "2") for n in range(count)]
    decision_raw = b"{}"  # Opaque shape input; intentionally NOT an accepted Decision.
    decision = {"id": "DEC-001", "option": "A", "sha256": digest(decision_raw)}
    key_input = {
        "version": 1, "operation_id": operation, "task_id": "TASK-001",
        "finding_id": "FND-001", "target_head": new_green["head"],
        "target_workspace": new_green["workspace"], "green": pair(new_green),
        "proof_kind": kind, "closure": [pair(item) for item in new_closure],
        "decision": dict(decision), "preview_sha256": "sha256:" + "c" * 64,
        "required_tests_sha256": "sha256:" + "d" * 64,
        "regression_file_sha256": "sha256:" + "e" * 64,
    }
    registered = []
    for item, success, subject, test in [
        (receipt("red.json", "1"), False, {"kind": "finding", "id": "FND-001"}, "tests/test_x.py::test_x"),
        (old_green, True, {"kind": "finding", "id": "FND-001"}, "tests/test_x.py::test_x"),
        *[(item, True, None, None) for item in old_closure],
    ]:
        registered.append({**item, "expected_success": success, "subject": subject,
                           "test": test, "execution_sha256": "sha256:" + "f" * 64})
    return {
        "schema": "finding-proof-maintenance-event/v1", "version": 1,
        "operation_id": operation, "sequence": sequence,
        "previous_event": None if sequence == 1 else {
            "ref": f"proof-maintenance/{sequence - 2:032x}.json", "sha256": "sha256:" + "a" * 64},
        "task_id": "TASK-001", "finding_id": "FND-001", "finding_status": "CLOSED",
        "origin": {"operation_id": "0" * 32, "finding_sha256": digest(before)},
        "before_finding_sha256": digest(before),
        "before_finding_base64": base64.b64encode(before).decode(),
        "output_finding_sha256": "sha256:" + "3" * 64,
        "immutable_finding_sha256": "sha256:" + "4" * 64,
        "registered_receipts": registered if sequence == 1 else None,
        "old_green": old_green, "new_green": new_green, "proof_kind": kind,
        "old_closure": old_closure, "new_closure": new_closure,
        "decision": {**decision, "raw_base64": base64.b64encode(decision_raw).decode()},
        "reason": "  Preserve the raw reason, not inferred authorization.  ",
        "maintained_at": "2026-11-02T00:00:00Z", "key_input": key_input,
        "retry_key": digest(json.dumps(key_input, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, allow_nan=False).encode()),
        "publication_id": "5" * 32, "directory_identity": [1, 123],
    }


def maintenance_event_schema_validator():
    from jsonschema import Draft7Validator, FormatChecker

    from harness.schema_resources import read_schema

    return Draft7Validator(read_schema("finding-proof-maintenance-event.schema.json"),
                           format_checker=FormatChecker())


@pytest.mark.parametrize("sequence,kind", [(1, "single"), (1, "batch"), (2, "single"), (64, "batch")])
def test_independent_event_schema_accepts_only_structure_not_runtime_authority(sequence, kind):
    validator = maintenance_event_schema_validator()
    event = maintenance_event_schema_input(sequence, kind)
    assert not list(validator.iter_errors(event))
    # No generic evidence envelope or fabricated execution summary in the event.
    assert not {"type", "command", "exit_code", "test_execution"}.intersection(event)


@pytest.mark.parametrize("field", [
    "version", "operation_id", "task_id", "finding_id", "target_head", "target_workspace",
    "green", "proof_kind", "closure", "decision", "preview_sha256",
    "required_tests_sha256", "regression_file_sha256",
])
def test_retry_key_input_requires_every_fixed_binding(field):
    validator = maintenance_event_schema_validator()
    event = maintenance_event_schema_input()
    assert not list(validator.iter_errors(event))
    del event["key_input"][field]
    assert list(validator.iter_errors(event)), f"missing retry binding {field} was accepted"


@pytest.mark.parametrize("mutation", [
    "schema-version", "unknown-field", "fake-execution", "missing-publication", "bad-directory",
    "blank-reason", "invalid-date", "sequence-limit", "first-has-previous", "first-lacks-registration",
    "followup-reregisters", "followup-lacks-previous", "mixed-proof-kind", "unknown-retry-binding",
    "decision-lacks-snapshot", "event-ref-newline", "head-newline", "receipt-name-newline",
])
def test_independent_event_schema_rejects_malformed_structure(mutation):
    validator = maintenance_event_schema_validator()
    event = maintenance_event_schema_input(2 if mutation.startswith("followup") else 1)
    assert not list(validator.iter_errors(event))
    if mutation == "schema-version":
        event["version"] = 2
    elif mutation == "unknown-field":
        event["implicit_approval"] = True
    elif mutation == "fake-execution":
        event["test_execution"] = {"invented": True}
    elif mutation == "missing-publication":
        del event["publication_id"]
    elif mutation == "bad-directory":
        event["directory_identity"] = [True, 123]
    elif mutation == "blank-reason":
        event["reason"] = " \t\n"
    elif mutation == "invalid-date":
        event["maintained_at"] = "not-a-timestamp"
    elif mutation == "sequence-limit":
        event["sequence"] = 65
    elif mutation == "first-has-previous":
        event["previous_event"] = {"ref": "proof-maintenance/" + "0" * 32 + ".json",
                                   "sha256": "sha256:" + "a" * 64}
    elif mutation == "first-lacks-registration":
        event["registered_receipts"] = None
    elif mutation == "followup-reregisters":
        event["registered_receipts"] = maintenance_event_schema_input()["registered_receipts"]
    elif mutation == "followup-lacks-previous":
        event["previous_event"] = None
    elif mutation == "mixed-proof-kind":
        event["new_closure"].append(dict(event["new_closure"][0]))
    elif mutation == "unknown-retry-binding":
        event["key_input"]["reason"] = "must be bound by preview, not a new key field"
    elif mutation == "decision-lacks-snapshot":
        del event["decision"]["raw_base64"]
    elif mutation == "event-ref-newline":
        event["origin"]["operation_id"] += "\n"
    elif mutation == "receipt-name-newline":
        event["new_green"]["ref"] += "\n"
    else:
        event["key_input"]["target_head"] += "\n"
    assert list(validator.iter_errors(event)), f"malformed event {mutation} was accepted"


def history_tools():
    return importlib.import_module("harness.proof_history")


def test_canonical_json_is_utf8_order_independent_and_compact():
    domain = history_tools()
    left = {"z": [True, None], "a": "中文"}
    right = {"a": "中文", "z": [True, None]}
    expected = '{"a":"中文","z":[true,null]}'.encode()
    assert domain.canonical_json(left) == expected
    assert domain.canonical_json(right) == expected


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {1: "not a JSON key"}, {"a": {1, 2}}])
def test_canonical_json_rejects_non_json_values(value):
    with pytest.raises(ValueError):
        history_tools().canonical_json(value)


def test_output_projection_removes_only_latest_digest_without_mutating_input():
    import copy
    import json

    finding = terminal_schema_input()
    finding["proof_maintenance"] = metadata_schema_input(2)
    before = copy.deepcopy(finding)
    projected = copy.deepcopy(finding)
    del projected["proof_maintenance"]["events"][-1]["sha256"]
    expected = json.dumps(projected, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode()
    domain = history_tools()
    assert domain.finding_output_bytes(finding) == expected
    assert finding == before
    finding["proof_maintenance"]["events"][-1]["sha256"] = "sha256:" + "9" * 64
    assert domain.finding_output_bytes(finding) == expected
    finding["proof_maintenance"]["events"][0]["sha256"] = "sha256:" + "8" * 64
    assert domain.finding_output_bytes(finding) != expected
    finding = dict(reversed(list(before.items())))
    assert domain.finding_output_bytes(finding) == expected
    finding["scenario"] += " changed"
    assert domain.finding_output_bytes(finding) != expected


@pytest.mark.parametrize("value", [None, {}, {"events": []}, {"events": [{"ref": "bad"}]}])
def test_projection_does_not_silently_accept_missing_latest_digest(value):
    finding = terminal_schema_input()
    finding["proof_maintenance"] = value
    with pytest.raises(ValueError):
        history_tools().finding_output_bytes(finding)


@pytest.mark.parametrize("kind,limit", [("finding", 1024 * 1024), ("event", 4 * 1024 * 1024)])
def test_raw_snapshot_exact_budget_then_one_byte_over(tmp_path, kind, limit):
    domain = history_tools()
    root = tmp_path / ".harness"
    if kind == "finding":
        path = root / "findings/fnd-001.yaml"
        read = lambda: domain.read_finding_snapshot(root, path)
    else:
        ref = "proof-maintenance/" + "1" * 32 + ".json"
        path = root / ref
        read = lambda: domain.read_event_snapshot(root, ref)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x" * limit)
    original_inode = path.stat().st_ino
    result = read()
    assert result is not None, "bounded reader must return the captured raw snapshot"
    assert result.content == b"x" * limit and result.inode == original_inode
    path.write_bytes(b"x" * (limit + 1))
    with pytest.raises(ValueError):
        read()
    assert path.stat().st_size == limit + 1 and path.stat().st_ino == original_inode


@pytest.mark.parametrize("ref", ["../event.json", "/proof-maintenance/" + "1" * 32 + ".json",
                                  "proof-maintenance/nested/" + "1" * 32 + ".json",
                                  "proof-maintenance/" + "A" * 32 + ".json",
                                  "proof-maintenance/" + "1" * 32 + ".json\n"])
def test_event_snapshot_rejects_noncanonical_references(tmp_path, ref):
    with pytest.raises(ValueError):
        history_tools().read_event_snapshot(tmp_path / ".harness", ref)


def test_event_snapshot_never_follows_directory_symlink(tmp_path):
    root = tmp_path / ".harness"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    name = "1" * 32 + ".json"
    (outside / name).write_bytes(b"{}")
    (root / "proof-maintenance").symlink_to(outside, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        history_tools().read_event_snapshot(root, "proof-maintenance/" + name)
    assert (outside / name).read_bytes() == b"{}"


def history_payload(size, inode):
    from harness.source_access import RegularFileSnapshot

    # Pure byte-accounting fixture; not a receipt or a qualified execution fact.
    return RegularFileSnapshot(content=b"x" * size, device=1, inode=inode)


def test_unique_history_payload_budget_is_exact_and_rejection_is_nonmutating():
    budget = history_tools().HistoryBudget()
    chunk = 4 * 1024 * 1024
    for n in range(8):
        budget.add(f"evidence/r-{n}.json", history_payload(chunk, n + 1))
    assert budget.total_bytes == 32 * 1024 * 1024
    budget.add("evidence/r-0.json", history_payload(chunk, 1))
    assert budget.total_bytes == 32 * 1024 * 1024
    with pytest.raises(ValueError):
        budget.add("evidence/overflow.json", history_payload(1, 9))
    assert budget.total_bytes == 32 * 1024 * 1024


def test_history_event_count_allows_64_then_refuses_65_without_mutation():
    budget = history_tools().HistoryBudget()
    for n in range(64):
        budget.add(f"proof-maintenance/{n:032x}.json", history_payload(1, n + 1))
    assert budget.total_bytes == 64
    with pytest.raises(ValueError):
        budget.add("proof-maintenance/" + "f" * 32 + ".json", history_payload(1, 100))
    assert budget.total_bytes == 64
    budget.add("proof-maintenance/" + "0" * 32 + ".json", history_payload(1, 1))
    assert budget.total_bytes == 64


@pytest.mark.parametrize("mutation", ["same-ref-new-inode", "same-ref-new-bytes", "physical-alias", "noncanonical"])
def test_history_dedup_requires_same_canonical_identity_and_bytes(mutation):
    from harness.source_access import RegularFileSnapshot

    budget = history_tools().HistoryBudget()
    first = history_payload(1, 1)
    budget.add("evidence/a.json", first)
    assert budget.total_bytes == 1
    if mutation == "same-ref-new-inode":
        ref, value = "evidence/a.json", history_payload(1, 2)
    elif mutation == "same-ref-new-bytes":
        ref, value = "evidence/a.json", RegularFileSnapshot(b"y", 1, 1)
    elif mutation == "physical-alias":
        ref, value = "evidence/b.json", first
    else:
        ref, value = "evidence/../a.json", first
    with pytest.raises(ValueError):
        budget.add(ref, value)
    assert budget.total_bytes == 1


def test_canonical_members_preserve_snapshots_and_refuse_hardlink_alias(evidence_root):
    a = write_input(evidence_root, "a.json", b'{"raw": 1}\n')
    result = canonical(evidence_root, [a.name], kind="single")
    snapshot = result[0]["snapshot"]
    assert snapshot.content == a.read_bytes()
    assert (snapshot.device, snapshot.inode) == (a.stat().st_dev, a.stat().st_ino)
    (evidence_root / "evidence/b.json").hardlink_to(a)
    with pytest.raises(ValueError, match="BATCH_EVIDENCE_DUPLICATE"):
        canonical(evidence_root, ["a.json", "b.json"])


def test_event_finding_digest_construction_has_no_self_reference():
    import hashlib

    domain = history_tools()
    finding = terminal_schema_input()
    finding["proof_maintenance"] = metadata_schema_input()
    event = maintenance_event_schema_input()
    projected = domain.finding_output_bytes(finding)
    event["output_finding_sha256"] = "sha256:" + hashlib.sha256(projected).hexdigest()
    raw = domain.canonical_json(event)
    event_sha = "sha256:" + hashlib.sha256(raw).hexdigest()
    finding["proof_maintenance"]["events"][-1]["sha256"] = event_sha
    assert domain.finding_output_bytes(finding) == projected
    assert event["output_finding_sha256"] == "sha256:" + hashlib.sha256(projected).hexdigest()
    event["reason"] += " tampered"
    assert "sha256:" + hashlib.sha256(domain.canonical_json(event)).hexdigest() != event_sha
    assert domain.finding_output_bytes(finding) == projected


@pytest.mark.parametrize("case", ["outside-findings", "leaf-symlink", "directory-symlink"])
def test_finding_reader_is_confined_and_nofollow(tmp_path, case):
    root = tmp_path / ".harness"
    directory = root / "findings"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    source = outside / "fnd-001.yaml"
    source.write_bytes(b"untouched")
    if case == "directory-symlink":
        directory.symlink_to(outside, target_is_directory=True)
        path = directory / source.name
    else:
        directory.mkdir()
        if case == "leaf-symlink":
            path = directory / source.name
            path.symlink_to(source)
        else:
            path = source
    with pytest.raises(ValueError):
        history_tools().read_finding_snapshot(root, path)
    assert source.read_bytes() == b"untouched"


@pytest.mark.parametrize("case", ["oversized", "not-a-snapshot", "not-a-ref"])
def test_history_budget_invalid_input_never_consumes_quota(case):
    budget = history_tools().HistoryBudget()
    value = history_payload(4 * 1024 * 1024 + 1, 1) if case == "oversized" else history_payload(1, 1)
    if case == "not-a-snapshot":
        value = None
    reference = None if case == "not-a-ref" else "evidence/a.json"
    with pytest.raises(ValueError):
        budget.add(reference, value)
    assert budget.total_bytes == 0


@pytest.mark.parametrize("mutation", ["bytes", "same-bytes-new-inode"])
def test_canonical_members_recheck_all_sources_before_return(evidence_root, monkeypatch, mutation):
    domain = history_tools()
    a = write_input(evidence_root, "a.json")
    write_input(evidence_root, "b.json")
    original = domain._snapshot

    def changing_snapshot(root, reference):
        result = original(root, reference)
        if reference == "b.json":
            if mutation == "bytes":
                a.write_bytes(b'{"changed":true}')
            else:
                replacement = evidence_root / "evidence/replacement.json"
                replacement.write_bytes(a.read_bytes())
                replacement.replace(a)
        return result

    monkeypatch.setattr(domain, "_snapshot", changing_snapshot)
    with pytest.raises(ValueError, match="BATCH_EVIDENCE_CHANGED"):
        canonical(evidence_root, ["a.json", "b.json"])


def test_canonical_json_rejects_cyclic_yaml_style_values():
    value = {}
    value["cycle"] = value
    with pytest.raises(ValueError, match="PROOF_CANONICAL_INVALID"):
        history_tools().canonical_json(value)


def test_projection_refusal_traceback_does_not_serialize_private_finding_data():
    import traceback

    secret = "PROOF_PRIVATE_UNIT_MARKER"
    finding = terminal_schema_input()
    finding["proof_maintenance"] = {"private": secret}
    with pytest.raises(ValueError) as caught:
        history_tools().finding_output_bytes(finding)
    rendered = "".join(traceback.format_exception(caught.type, caught.value, caught.tb))
    assert secret not in rendered, "domain refusal leaked original finding validation payload"
    assert str(caught.value) == "PROOF_OUTPUT_INVALID"


def test_regression_source_hashes_whole_file_from_first_node_separator(tmp_path):
    root = tmp_path / ".harness"
    root.mkdir()
    path = tmp_path / "tests/test_source.py"
    path.parent.mkdir()
    original = ('raise RuntimeError("must never execute this source")\r\n'
                'def test_target(): pass\r\ndef test_other(): pass # 中文\r\n').encode()
    path.write_bytes(original)
    domain = history_tools()
    node = "tests/test_source.py::TestGroup::test_target[param::part]"
    facts = domain.regression_file_snapshot(root, node)
    assert isinstance(facts, dict), "regression source lookup must return whole-file facts"
    assert facts["path"] == "tests/test_source.py"
    assert facts["snapshot"].content == original
    assert facts["sha256"] == "sha256:" + hashlib.sha256(original).hexdigest()
    for changed in [original.replace(b"test_other(): pass", b"test_other(): assert True"), original + b" \n"]:
        path.write_bytes(changed)
        updated = domain.regression_file_snapshot(root, node)
        assert updated["sha256"] == "sha256:" + hashlib.sha256(changed).hexdigest()
        assert updated["sha256"] != facts["sha256"]
    assert domain.regression_file_snapshot(root, "tests/test_source.py")["sha256"] == updated["sha256"]


@pytest.mark.parametrize("node", [None, "", "../outside.py::test_x", "/tmp/outside.py::test_x",
                                  "tests/../outside.py::test_x", "./tests/a.py::test_x",
                                  "tests//a.py::test_x", "tests\\a.py::test_x", "tests/a.py\n::test_x"])
def test_regression_source_rejects_noncanonical_or_outside_paths(tmp_path, node):
    with pytest.raises(ValueError):
        history_tools().regression_file_snapshot(tmp_path / ".harness", node)


@pytest.mark.parametrize("position", ["file", "directory"])
def test_regression_source_never_follows_symlink(tmp_path, position):
    root = tmp_path / ".harness"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.py").write_bytes(b"do not follow")
    if position == "file":
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests/a.py").symlink_to(outside / "a.py")
    else:
        (tmp_path / "tests").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        history_tools().regression_file_snapshot(root, "tests/a.py::Test::test_a")
    assert (outside / "a.py").read_bytes() == b"do not follow"


@pytest.fixture
def origin_repository(tmp_path):
    import subprocess

    def git(*args, input=None):
        result = subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args],
            cwd=tmp_path, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        )
        return result.stdout.decode().strip()

    git("init", "-q")
    root = tmp_path / ".harness"
    root.mkdir()
    path = tmp_path / "source.py"
    path.write_bytes(b"revision = 1\n")
    git("add", "source.py")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    path.write_bytes(b"revision = 2\n")
    git("commit", "-qam", "current")
    current = git("rev-parse", "HEAD")
    tree = git("rev-parse", f"{base}^{{tree}}")
    # Build a divergent sibling in this synthetic Git object store, no checkout.
    peer = git("commit-tree", tree, "-p", base, input=b"divergent peer\n")
    return root, base, current, peer, git


def test_origin_ancestor_including_equal_uses_only_readonly_queries(origin_repository, monkeypatch):
    from harness.git_query import run_git_query

    root, base, current, _, _ = origin_repository
    domain = history_tools()
    calls = []

    def observed(repo, args):
        calls.append(tuple(args))
        assert args[0] in {"rev-parse", "merge-base"}, "history validation must not execute old trees or mutate Git"
        return run_git_query(repo, args)

    monkeypatch.setattr(domain, "run_git_query", observed, raising=False)
    for origin in [base, current]:
        assert domain.origin_commit(root, origin, current_head=current) == origin
    assert any(args[0] == "merge-base" for args in calls), "ancestry must actually be queried"
    assert all(args == ("rev-parse", "HEAD") or
               (args[0] == "rev-parse" and args[1] == "--verify" and len(args) == 3) or
               (args[0] == "merge-base" and len(args) == 3) for args in calls)


def test_origin_nonancestor_cannot_be_registered(origin_repository):
    root, _, current, peer, _ = origin_repository
    with pytest.raises(ValueError):
        history_tools().origin_commit(root, peer, current_head=current)


@pytest.mark.parametrize("case", ["missing-origin", "missing-current", "unresolved-equal", "stale-current", "symbolic-origin", "option-origin"])
def test_origin_rejects_unresolvable_stale_or_noncanonical_heads(origin_repository, case):
    root, base, current, _, _ = origin_repository
    origin, target = base, current
    if case == "missing-origin":
        origin = "0" * 40
    elif case == "missing-current":
        target = "0" * 40
    elif case == "unresolved-equal":
        origin = target = "0" * 40
    elif case == "stale-current":
        origin = target = base
    elif case == "symbolic-origin":
        origin = "HEAD"
    else:
        origin = "--help"
    with pytest.raises(ValueError):
        history_tools().origin_commit(root, origin, current_head=target)


def test_origin_detects_head_change_during_readonly_validation(origin_repository, monkeypatch):
    from harness.git_query import run_git_query

    root, base, current, peer, git = origin_repository
    domain = history_tools()

    def change_after_merge_base(repo, args):
        result = run_git_query(repo, args)
        if args[0] == "merge-base":
            git("update-ref", "HEAD", peer)  # Synthetic competing writer only.
        return result

    monkeypatch.setattr(domain, "run_git_query", change_after_merge_base, raising=False)
    with pytest.raises(ValueError):
        domain.origin_commit(root, base, current_head=current)
    assert git("rev-parse", "HEAD") == peer


def test_regression_source_is_not_truncated_to_event_or_receipt_budget(tmp_path):
    root = tmp_path / ".harness"
    root.mkdir()
    path = tmp_path / "tests/large_source.py"
    path.parent.mkdir()
    raw = b"#" + b"x" * (4 * 1024 * 1024) + b"\n"
    path.write_bytes(raw)
    facts = history_tools().regression_file_snapshot(root, "tests/large_source.py::test_source")
    assert facts["snapshot"].content == raw
    assert facts["sha256"] == "sha256:" + hashlib.sha256(raw).hexdigest()


def receipt_origin_entry(ref, raw):
    import json

    record = json.loads(raw)
    return {
        "ref": ref, "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "head": record["commit"], "workspace": record["workspace_fingerprint"],
        "expected_success": record["exit_code"] == 0, "subject": record.get("subject"),
        "test": (record.get("test") or {}).get("node_id"),
        "execution_sha256": "sha256:" + hashlib.sha256(
            history_tools().canonical_json(record.get("test_execution"))).hexdigest(),
    }


@pytest.fixture(scope="module")
def old_native_receipts(tmp_path_factory):
    import subprocess

    import yaml
    from test_finding_transition import setup

    repo = tmp_path_factory.mktemp("history-native-receipts")
    root = setup(repo, trusted_scope=True)  # Genuine native RED/GREEN/full, before HEAD advance.
    finding = yaml.safe_load((root / "findings/fnd-001.yaml").read_bytes())
    node = "tests/test_x.py::test_x"
    # Individual receipt-validation context, NOT an enrolled terminal snapshot.
    finding.update(task_id="TASK-001", test=node,
                   regression_test={"path": node, "red_evidence": "red.json", "green_evidence": "green.json"},
                   evidence="full.json")
    original = {p.name: p.read_bytes() for p in (root / "evidence").glob("*.json")}
    task_before = (root / "current-task.yaml").read_bytes()
    entries = {phase: receipt_origin_entry(phase + ".json", original[phase + ".json"])
               for phase in ["red", "green", "full"]}
    import json

    from harness.evidence_validator import validate_evidence
    from harness.workspace import snapshot

    before = snapshot(repo)
    for phase in ["red", "green", "full"]:
        validate_evidence(json.loads(original[phase + ".json"]), current_head=before.head,
                          current_workspace=before.fingerprint, expected_success=phase != "red",
                          finding_id="FND-001", test_id=node, require_test_execution=True)
    (repo / "product_revision.py").write_bytes(b"revision = 2\n")
    for args in [("add", "product_revision.py"), ("commit", "-qm", "advance after captured execution")]:
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo).decode().strip()
    assert all(entry["head"] != head for entry in entries.values())
    yield root, finding, entries, original, head
    assert (root / "current-task.yaml").read_bytes() == task_before
    for name, raw in original.items():
        assert (root / "evidence" / name).read_bytes() == raw, "historical native receipt bytes changed"


def historical_fact(data, phase, *, entry=None, finding=None, budget=None):
    root, context, entries, _, head = data
    domain = history_tools()
    return domain.historical_receipt(
        root, context if finding is None else finding,
        entries["full" if phase == "closure" else phase] if entry is None else entry,
        current_head=head, phase=phase, budget=domain.HistoryBudget() if budget is None else budget,
    )


@pytest.mark.parametrize("phase", ["red", "green", "closure"])
def test_historical_native_receipt_validates_only_at_pinned_origin(old_native_receipts, phase):
    from harness.evidence_validator import EvidenceValidationError, validate_evidence
    from harness.workspace import snapshot

    root, _, entries, original, head = old_native_receipts
    facts = historical_fact(old_native_receipts, phase)
    assert isinstance(facts, dict), "historical reader must return pinned execution facts"
    name = "full" if phase == "closure" else phase
    assert facts["record"]["commit"] == entries[name]["head"] != head
    assert facts["snapshot"].content == original[name + ".json"]
    # Returning a historical fact must not relabel it into current proof.
    with pytest.raises(EvidenceValidationError, match="EVIDENCE_HEAD_MISMATCH"):
        validate_evidence(facts["record"], current_head=head,
                          current_workspace=snapshot(root.parent).fingerprint,
                          expected_success=phase != "red", require_test_execution=True)


@pytest.mark.parametrize("field", ["sha256", "head", "workspace", "execution_sha256", "subject", "test", "expected_success"])
def test_historical_receipt_rejects_registration_fact_drift(old_native_receipts, field):
    import copy

    entry = copy.deepcopy(old_native_receipts[2]["red"])
    if field in {"sha256", "workspace", "execution_sha256"}:
        entry[field] = "sha256:" + "0" * 64
    elif field == "head":
        entry[field] = "0" * 40
    elif field == "subject":
        entry[field] = {"kind": "finding", "id": "FND-999"}
    elif field == "test":
        entry[field] = "tests/test_x.py::wrong_node"
    else:
        entry[field] = True
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", entry=entry)


def test_operator_cannot_choose_an_alternate_red_reference(old_native_receipts):
    root, _, entries, original, _ = old_native_receipts
    alias = "unselected-red.json"
    (root / "evidence" / alias).write_bytes(original["red.json"])
    entry = {**entries["red"], "ref": alias}
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", entry=entry)


@pytest.mark.parametrize("mutation", ["subject", "test", "task", "task_id", "task-null", "after-drift", "missing-execution"])
def test_historical_receipt_checks_original_execution_not_only_pins(old_native_receipts, mutation):
    import copy
    import json

    root, context, _, original, _ = old_native_receipts
    record = json.loads(original["red.json"])
    if mutation == "subject":
        record["subject"] = {"kind": "finding", "id": "FND-999"}
    elif mutation == "test":
        record["test"] = {"node_id": "tests/test_x.py::wrong_node"}
    elif mutation in {"task", "task_id"}:
        record[mutation] = "TASK-999"
    elif mutation == "task-null":
        record["task"] = None
    elif mutation == "after-drift":
        record["workspace_fingerprint_after"] = "sha256:" + "0" * 64
    else:
        record.pop("test_execution")
    name = "negative-" + mutation + ".json"
    raw = json.dumps(record, sort_keys=True).encode()
    # Negative clone only: original receipt bytes and native report are immutable.
    (root / "evidence" / name).write_bytes(raw)
    finding = copy.deepcopy(context)
    finding["regression_test"]["red_evidence"] = name
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", entry=receipt_origin_entry(name, raw), finding=finding)


def test_historical_receipt_checks_current_task_identity_without_writing_it(old_native_receipts):
    import copy

    finding = copy.deepcopy(old_native_receipts[1])
    finding["task_id"] = "TASK-999"
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", finding=finding)


def test_historical_receipt_shared_budget_counts_unchanged_source_once(old_native_receipts):
    budget = history_tools().HistoryBudget()
    first = historical_fact(old_native_receipts, "red", budget=budget)
    assert isinstance(first, dict)
    size = len(first["snapshot"].content)
    assert budget.total_bytes == size
    historical_fact(old_native_receipts, "red", budget=budget)
    assert budget.total_bytes == size
    green = historical_fact(old_native_receipts, "green", budget=budget)
    assert budget.total_bytes == size + len(green["snapshot"].content)


@pytest.mark.parametrize("malformation", ["duplicate-key", "nonfinite", "invalid-utf8", "array-root"])
def test_historical_receipt_raw_json_must_not_be_normalized_into_valid_proof(old_native_receipts, malformation):
    import copy

    root, context, entries, original, _ = old_native_receipts
    raw = original["red.json"]
    if malformation == "duplicate-key":
        raw = raw.rstrip()[:-1] + b',"commit":"' + entries["red"]["head"].encode() + b'"}'
    elif malformation == "nonfinite":
        raw = raw.rstrip()[:-1] + b',"unsupported":NaN}'
    elif malformation == "invalid-utf8":
        raw += b"\xff"
    else:
        raw = b"[]"
    name = "negative-raw-" + malformation + ".json"
    (root / "evidence" / name).write_bytes(raw)
    entry = {**entries["red"], "ref": name, "sha256": "sha256:" + hashlib.sha256(raw).hexdigest()}
    finding = copy.deepcopy(context)
    finding["regression_test"]["red_evidence"] = name
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", entry=entry, finding=finding)


@pytest.mark.parametrize("problem", ["adjacency", "tail"])
def test_historical_green_source_does_not_repair_broken_input_history(old_native_receipts, problem):
    import copy

    finding = copy.deepcopy(old_native_receipts[1])
    if problem == "adjacency":
        history = [{"previous": "full.json", "current": "green.json", "refreshed_at": "2026-11-02T00:00:00Z"},
                   {"previous": "full.json", "current": "green.json", "refreshed_at": "2026-11-02T00:00:01Z"}]
    else:
        history = [{"previous": "green.json", "current": "full.json", "refreshed_at": "2026-11-02T00:00:00Z"}]
    finding["regression_test"]["green_evidence_history"] = history
    before = copy.deepcopy(finding)
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "green", finding=finding)
    assert finding == before


def test_historical_source_accepts_explicit_old_green_and_legacy_reference_spelling(old_native_receipts):
    import copy

    finding = copy.deepcopy(old_native_receipts[1])
    finding["regression_test"]["green_evidence_history"] = [
        {"previous": "full.json", "current": "green.json", "refreshed_at": "2026-11-02T00:00:00Z"}]
    facts = historical_fact(old_native_receipts, "green", entry=old_native_receipts[2]["full"], finding=finding)
    assert facts["ref"] == "full.json"
    finding["regression_test"]["red_evidence"] = ".harness/evidence/red.json"
    assert historical_fact(old_native_receipts, "red", finding=finding)["ref"] == "red.json"


def test_historical_batch_member_cannot_discard_preexisting_raw_digest(old_native_receipts):
    import copy

    finding = copy.deepcopy(old_native_receipts[1])
    finding.pop("evidence")
    finding["closure_evidence"] = {"version": 1, "receipts": [
        {"ref": "full.json", "sha256": "sha256:" + "0" * 64},
        {"ref": "green.json", "sha256": old_native_receipts[2]["green"]["sha256"]}]}
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "closure", finding=finding)


@pytest.mark.parametrize("problem", ["nonancestor", "stale-target"])
def test_historical_receipt_does_not_skip_repository_ancestry_guard(old_native_receipts, problem):
    import copy
    import json
    import subprocess

    root, context, entries, original, head = old_native_receipts
    if problem == "stale-target":
        stale = (root, context, entries, original, entries["red"]["head"])
        with pytest.raises(ValueError):
            historical_fact(stale, "red")
        return
    base = entries["red"]["head"]
    tree = subprocess.check_output(["git", "rev-parse", base + "^{tree}"], cwd=root.parent).decode().strip()
    peer = subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit-tree", tree, "-p", base], input=b"unrelated registered source\n", cwd=root.parent,
    ).decode().strip()
    record = json.loads(original["red.json"])
    record["commit"] = peer
    raw = json.dumps(record, sort_keys=True).encode()
    name = "negative-unrelated-commit.json"
    (root / "evidence" / name).write_bytes(raw)
    finding = copy.deepcopy(context)
    finding["regression_test"]["red_evidence"] = name
    with pytest.raises(ValueError):
        historical_fact(old_native_receipts, "red", entry=receipt_origin_entry(name, raw), finding=finding)
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root.parent).decode().strip() == head


def green_history_input():
    value = terminal_schema_input()["regression_test"]
    value["green_evidence"] = ".harness/evidence/green.json"
    value["green_evidence_history"] = [
        {"previous": "old-green.json", "current": value["green_evidence"],
         "refreshed_at": "2026-11-02T00:00:00Z"}]
    value["legacy_extra"] = {"keep": True}
    return value


def test_green_transition_appends_exactly_one_and_preserves_original_fields():
    import copy

    before = green_history_input()
    original = copy.deepcopy(before)
    result = history_tools().advance_green_history(before, "green.json", "next.json",
                                                   refreshed_at="2026-11-02T00:01:00Z")
    assert isinstance(result, dict), "GREEN transition must return a regression projection"
    assert before == original
    assert result["green_evidence"] == "next.json"
    assert result["green_evidence_history"][:-1] == original["green_evidence_history"]
    assert result["green_evidence_history"][-1] == {
        "previous": original["green_evidence"], "current": "next.json",
        "refreshed_at": "2026-11-02T00:01:00Z"}
    assert len(result["green_evidence_history"]) == len(original["green_evidence_history"]) + 1
    assert all(result[key] == original[key] for key in ["path", "red_evidence", "legacy_extra"])


def test_closure_only_transition_preserves_green_spelling_and_creates_no_self_loop():
    import copy

    for with_history in [False, True]:
        original = green_history_input()
        if not with_history:
            original.pop("green_evidence_history")
        before = copy.deepcopy(original)
        result = history_tools().advance_green_history(original, "green.json", "green.json",
                                                       refreshed_at="2026-11-02T00:01:00Z")
        assert result == before
        assert original == before


@pytest.mark.parametrize("problem", ["tail", "adjacency", "wrong-old-ref", "bad-new-ref", "blank-time"])
def test_green_transition_refuses_bad_inputs_instead_of_repairing_them(problem):
    import copy

    value = green_history_input()
    old, new, timestamp = "green.json", "next.json", "2026-11-02T00:01:00Z"
    if problem == "tail":
        value["green_evidence_history"][-1]["current"] = "unconnected.json"
    elif problem == "adjacency":
        value["green_evidence_history"].append({"previous": "unconnected.json", "current": value["green_evidence"],
                                                "refreshed_at": timestamp})
    elif problem == "wrong-old-ref":
        old = "different.json"
    elif problem == "bad-new-ref":
        new = "../next.json"
    else:
        timestamp = " \t\n"
    before = copy.deepcopy(value)
    with pytest.raises(ValueError):
        history_tools().advance_green_history(value, old, new, refreshed_at=timestamp)
    assert value == before


def structural_event_chain(root, count=2, kind="single", *, immutable_sha=None):
    """Unpublished structural inputs, NOT authorized/published history or proof."""
    import base64
    import copy

    domain = history_tools()
    directory = root / "proof-maintenance"
    directory.mkdir(parents=True)
    finding = terminal_schema_input()
    old_green = {"ref": "green.json", "sha256": "sha256:" + "a" * 64,
                 "head": "1" * 40, "workspace": "sha256:" + "b" * 64}
    old_closure = [{**old_green, "ref": "closure.json"}]
    if kind == "batch":
        finding.pop("evidence")
        old_closure = [{**old_green, "ref": name} for name in ["old-a.json", "old-b.json"]]
        finding["closure_evidence"] = {"version": 1, "receipts": [
            {"ref": item["ref"], "sha256": item["sha256"]} for item in old_closure]}
    origin = {"operation_id": "0" * 32,
              "finding_sha256": "sha256:" + hashlib.sha256(domain.canonical_json(finding)).hexdigest()}
    refs, events = [], []
    for index in range(count):
        sequence = index + 1
        event = maintenance_event_schema_input(sequence, kind)
        if immutable_sha is not None:
            event["immutable_finding_sha256"] = immutable_sha
        before = domain.canonical_json(finding)
        event.update(origin=copy.deepcopy(origin), before_finding_base64=base64.b64encode(before).decode(),
                     before_finding_sha256="sha256:" + hashlib.sha256(before).hexdigest(),
                     previous_event=copy.deepcopy(refs[-1]) if refs else None,
                     old_green=copy.deepcopy(old_green), old_closure=copy.deepcopy(old_closure))
        event["new_green"]["ref"] = f"green-{sequence}.json"
        event["new_closure"] = [{**item, "ref": f"closure-{n}-{sequence}.json"}
                                for n, item in enumerate(event["new_closure"])]
        regression = finding["regression_test"]
        regression.setdefault("green_evidence_history", []).append({
            "previous": regression["green_evidence"], "current": event["new_green"]["ref"],
            "refreshed_at": event["maintained_at"]})
        regression["green_evidence"] = event["new_green"]["ref"]
        pairs = [{"ref": item["ref"], "sha256": item["sha256"]} for item in event["new_closure"]]
        if kind == "single":
            finding["evidence"] = pairs[0]["ref"]
        else:
            finding["closure_evidence"]["receipts"] = copy.deepcopy(pairs)
        event["key_input"].update(green={"ref": event["new_green"]["ref"], "sha256": event["new_green"]["sha256"]},
                                  closure=copy.deepcopy(pairs))
        event["retry_key"] = "sha256:" + hashlib.sha256(domain.canonical_json(event["key_input"])).hexdigest()
        ref = {"ref": f"proof-maintenance/{index:032x}.json", "sha256": "sha256:" + "0" * 64}
        refs.append(ref)
        finding["proof_maintenance"] = {"version": 1, "origin": copy.deepcopy(origin), "events": refs}
        event["output_finding_sha256"] = "sha256:" + hashlib.sha256(domain.finding_output_bytes(finding)).hexdigest()
        raw = domain.canonical_json(event)
        ref["sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
        (root / ref["ref"]).write_bytes(raw)
        events.append(event)
        old_green, old_closure = event["new_green"], event["new_closure"]
    return finding, events


@pytest.mark.parametrize("count,kind", [(1, "single"), (2, "single"), (2, "batch")])
def test_event_chain_reads_only_explicit_raw_bound_references(tmp_path, monkeypatch, count, kind):
    import copy

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = structural_event_chain(root, count, kind)
    before = copy.deepcopy(finding)
    (root / "proof-maintenance/unreferenced.json").write_bytes(b"not an event and must never be read")
    calls = []
    original = domain.read_event_snapshot

    def observed(root, ref):
        calls.append(ref)
        return original(root, ref)

    monkeypatch.setattr(domain, "read_event_snapshot", observed)
    rows = domain.event_chain(root, finding, budget=domain.HistoryBudget())
    assert isinstance(rows, tuple), "event structure reader must return immutable ordered rows"
    assert [row["event"] for row in rows] == events
    expected = [entry["ref"] for entry in finding["proof_maintenance"]["events"]]
    assert [row["ref"] for row in rows] == expected
    assert set(calls) == set(expected)
    assert finding == before


@pytest.mark.parametrize("mutation", ["raw-sha", "sequence", "previous", "origin", "operation", "task",
                                       "old-green", "old-closure", "retry-key", "key-green", "decision-bytes"])
def test_event_chain_rejects_broken_links_or_bindings(tmp_path, mutation):
    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = structural_event_chain(root)
    event = events[-1]
    if mutation == "raw-sha":
        (root / finding["proof_maintenance"]["events"][-1]["ref"]).write_bytes(b"{}")
    else:
        if mutation == "sequence":
            event["sequence"] += 1
        elif mutation == "previous":
            event["previous_event"]["sha256"] = "sha256:" + "f" * 64
        elif mutation == "origin":
            event["origin"]["finding_sha256"] = "sha256:" + "f" * 64
        elif mutation == "operation":
            event["operation_id"] = "f" * 32
        elif mutation == "task":
            event["task_id"] = "TASK-999"
        elif mutation == "old-green":
            event["old_green"]["sha256"] = "sha256:" + "f" * 64
        elif mutation == "old-closure":
            event["old_closure"][0]["sha256"] = "sha256:" + "f" * 64
        elif mutation == "retry-key":
            event["retry_key"] = "sha256:" + "f" * 64
        elif mutation == "key-green":
            event["key_input"]["green"]["sha256"] = "sha256:" + "f" * 64
        else:
            event["decision"]["raw_base64"] = "bnVsbA=="
        raw = domain.canonical_json(event)
        ref = finding["proof_maintenance"]["events"][-1]
        (root / ref["ref"]).write_bytes(raw)
        ref["sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        domain.event_chain(root, finding, budget=domain.HistoryBudget())


@pytest.mark.parametrize("problem", ["closure-order", "closure-duplicate", "green-replacement", "oversized-before", "finding-output"])
def test_event_chain_defensive_bindings_have_counterexamples(tmp_path, problem):
    import base64
    import copy

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = structural_event_chain(root, 1, "batch")
    event = events[0]
    if problem == "closure-order":
        event["new_closure"].reverse()
    elif problem == "closure-duplicate":
        event["new_closure"][1]["ref"] = event["new_closure"][0]["ref"]
        event["new_closure"][1]["sha256"] = "sha256:" + "f" * 64
    elif problem == "green-replacement":
        event["old_green"]["ref"] = event["new_green"]["ref"]
    elif problem == "oversized-before":
        before = b"x" * (1024 * 1024 + 1)
        event["before_finding_base64"] = base64.b64encode(before).decode()
        event["before_finding_sha256"] = "sha256:" + hashlib.sha256(before).hexdigest()
        finding["proof_maintenance"]["origin"]["finding_sha256"] = event["before_finding_sha256"]
        event["origin"] = copy.deepcopy(finding["proof_maintenance"]["origin"])
        event["output_finding_sha256"] = "sha256:" + hashlib.sha256(domain.finding_output_bytes(finding)).hexdigest()
    else:
        finding["scenario"] += " unregistered change"
    event["key_input"]["closure"] = [{"ref": item["ref"], "sha256": item["sha256"]}
                                        for item in event["new_closure"]]
    event["retry_key"] = "sha256:" + hashlib.sha256(domain.canonical_json(event["key_input"])).hexdigest()
    raw = domain.canonical_json(event)
    ref = finding["proof_maintenance"]["events"][-1]
    (root / ref["ref"]).write_bytes(raw)
    ref["sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        domain.event_chain(root, finding, budget=domain.HistoryBudget())


@pytest.mark.parametrize("mutation", ["bytes", "same-bytes-new-inode"])
def test_event_chain_rechecks_snapshot_bytes_and_inode_before_return(tmp_path, monkeypatch, mutation):
    domain = history_tools()
    root = tmp_path / ".harness"
    finding, _ = structural_event_chain(root)
    first = finding["proof_maintenance"]["events"][0]["ref"]
    last = finding["proof_maintenance"]["events"][-1]["ref"]
    original = domain.read_event_snapshot
    changed = False

    def changing_snapshot(root, reference):
        nonlocal changed
        snapshot = original(root, reference)
        if reference == last and not changed:
            changed = True
            path = root / first
            if mutation == "bytes":
                path.write_bytes(b"{}")
            else:
                replacement = root / "proof-maintenance/replacement"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
        return snapshot

    monkeypatch.setattr(domain, "read_event_snapshot", changing_snapshot)
    with pytest.raises(ValueError, match="PROOF_EVENT_CHANGED"):
        domain.event_chain(root, finding, budget=domain.HistoryBudget())


def test_event_chain_rejects_duplicate_reference_before_adopting_it(tmp_path):
    domain = history_tools()
    root = tmp_path / ".harness"
    finding, _ = structural_event_chain(root)
    refs = finding["proof_maintenance"]["events"]
    refs[-1]["ref"] = refs[0]["ref"]
    with pytest.raises(ValueError, match="PROOF_EVENT_DUPLICATE"):
        domain.event_chain(root, finding, budget=domain.HistoryBudget())


def test_event_chain_never_lists_the_event_namespace(tmp_path, monkeypatch):
    from harness import source_access

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, _ = structural_event_chain(root)
    (root / "proof-maintenance/unreferenced.json").write_bytes(b"must never read")

    def no_directory_listing(*args, **kwargs):
        pytest.fail("event-chain reader must not enumerate a directory")

    monkeypatch.setattr(source_access, "members", no_directory_listing)
    rows = domain.event_chain(root, finding, budget=domain.HistoryBudget())
    assert len(rows) == 2


def immutable_finding_reference(finding):
    """Independent replay oracle: no production immutable-projection helper."""
    import copy
    import json

    value = copy.deepcopy(finding)
    kind = "single" if "evidence" in value else "batch"
    value.pop("proof_maintenance", None)
    value.pop("evidence", None)
    value.pop("closure_evidence", None)
    value["regression_test"].pop("green_evidence", None)
    value["regression_test"].pop("green_evidence_history", None)
    return json.dumps({"proof_kind": kind, "finding": value}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def semantic_finding_history(root, count=2, kind="single"):
    prototype = terminal_schema_input()
    if kind == "batch":
        prototype.pop("evidence")
        prototype["closure_evidence"] = {"version": 1, "receipts": [
            {"ref": name, "sha256": "sha256:" + "a" * 64} for name in ["old-a.json", "old-b.json"]]}
    immutable = "sha256:" + hashlib.sha256(immutable_finding_reference(prototype)).hexdigest()
    return structural_event_chain(root, count, kind, immutable_sha=immutable)


def rewrite_last_structural_event(root, finding, event):
    domain = history_tools()
    event["retry_key"] = "sha256:" + hashlib.sha256(domain.canonical_json(event["key_input"])).hexdigest()
    event["output_finding_sha256"] = "sha256:" + hashlib.sha256(domain.finding_output_bytes(finding)).hexdigest()
    raw = domain.canonical_json(event)
    ref = finding["proof_maintenance"]["events"][-1]
    (root / ref["ref"]).write_bytes(raw)  # Synthetic corruption fixture, not a published event.
    ref["sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("count,kind", [(1, "single"), (2, "single"), (2, "batch")])
def test_finding_snapshot_replay_derives_only_permitted_proof_changes(tmp_path, count, kind):
    import copy

    root = tmp_path / ".harness"
    finding, _ = semantic_finding_history(root, count, kind)
    before = copy.deepcopy(finding)
    facts = history_tools().replay_finding_history(root, finding, budget=history_tools().HistoryBudget())
    assert isinstance(facts, dict), "snapshot replay must return checked semantic facts"
    assert len(facts["before_findings"]) == count
    assert "proof_maintenance" not in facts["origin_finding"]
    assert immutable_finding_reference(facts["origin_finding"]) == immutable_finding_reference(finding)
    assert finding == before


@pytest.mark.parametrize("field", ["scenario", "severity", "fix", "confirmed_at", "verified_at", "red", "test",
                                  "closure-approval", "extra-root", "extra-regression"])
def test_finding_snapshot_replay_rejects_immutable_changes_even_with_rehashed_output(tmp_path, field):
    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1)
    if field in {"scenario", "fix"}:
        finding[field] += " changed"
    elif field == "severity":
        finding[field] = "minor"
    elif field in {"confirmed_at", "verified_at"}:
        finding[field] = "2026-11-03T00:00:00Z"
    elif field == "red":
        finding["regression_test"]["red_evidence"] = "substitute-red.json"
    elif field == "test":
        finding["test"] = finding["regression_test"]["path"] = "tests/test_x.py::replacement"
    elif field == "closure-approval":
        finding["closure"] = {"mode": "related", "critical_related_approved": True,
                              "source": "user", "approved_at": "2026-11-02T00:00:00Z"}
    elif field == "extra-root":
        finding["extra_root"] = "must not be smuggled"
    else:
        finding["regression_test"]["extra_regression"] = "must not be smuggled"
    rewrite_last_structural_event(root, finding, events[-1])
    # Digest-only structural verification must not be mistaken for semantic replay.
    assert history_tools().event_chain(root, finding, budget=history_tools().HistoryBudget())
    with pytest.raises(ValueError):
        history_tools().replay_finding_history(root, finding, budget=history_tools().HistoryBudget())


@pytest.mark.parametrize("problem", ["extra-green-entry", "wrong-green-time", "partial-closure-replacement"])
def test_finding_snapshot_replay_rejects_forged_mutable_delta(tmp_path, problem):
    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1, "batch")
    if problem == "extra-green-entry":
        finding["regression_test"]["green_evidence_history"].append({
            "previous": finding["regression_test"]["green_evidence"],
            "current": finding["regression_test"]["green_evidence"],
            "refreshed_at": events[-1]["maintained_at"]})
    elif problem == "wrong-green-time":
        finding["regression_test"]["green_evidence_history"][-1]["refreshed_at"] = "2026-11-03T00:00:00Z"
    else:
        finding["closure_evidence"]["receipts"].append({"ref": "old-a.json", "sha256": "sha256:" + "a" * 64})
    rewrite_last_structural_event(root, finding, events[-1])
    assert history_tools().event_chain(root, finding, budget=history_tools().HistoryBudget())
    with pytest.raises(ValueError):
        history_tools().replay_finding_history(root, finding, budget=history_tools().HistoryBudget())


def test_finding_snapshot_replay_rejects_intermediate_snapshot_rewrite(tmp_path):
    import base64
    import json

    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root)
    previous = json.loads(base64.b64decode(events[-1]["before_finding_base64"]))
    previous["regression_test"]["green_evidence_history"][-1]["refreshed_at"] = "2026-11-03T00:00:00Z"
    raw = history_tools().canonical_json(previous)
    events[-1]["before_finding_base64"] = base64.b64encode(raw).decode()
    events[-1]["before_finding_sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    rewrite_last_structural_event(root, finding, events[-1])
    assert history_tools().event_chain(root, finding, budget=history_tools().HistoryBudget())
    with pytest.raises(ValueError):
        history_tools().replay_finding_history(root, finding, budget=history_tools().HistoryBudget())


def test_finding_snapshot_replay_allows_closure_only_without_green_self_loop(tmp_path):
    import base64
    import copy
    import json

    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1)
    event = events[0]
    before = json.loads(base64.b64decode(event["before_finding_base64"]))
    finding["regression_test"] = copy.deepcopy(before["regression_test"])
    event["new_green"] = copy.deepcopy(event["old_green"])
    event["key_input"]["green"] = {key: event["new_green"][key] for key in ["ref", "sha256"]}
    event["key_input"]["target_head"] = event["new_green"]["head"]
    event["key_input"]["target_workspace"] = event["new_green"]["workspace"]
    for member in event["new_closure"]:
        member["head"] = event["new_green"]["head"]
        member["workspace"] = event["new_green"]["workspace"]
    rewrite_last_structural_event(root, finding, event)
    facts = history_tools().replay_finding_history(root, finding, budget=history_tools().HistoryBudget())
    assert isinstance(facts, dict)
    assert finding["regression_test"] == before["regression_test"]
    assert "green_evidence_history" not in finding["regression_test"]


@pytest.mark.parametrize("problem", ["already-maintained-origin", "bad-immutable-digest", "old-closure-ref", "old-batch-sha", "declared-kind"])
def test_snapshot_replay_checks_original_snapshot_not_only_final_hash(tmp_path, problem):
    import base64
    import copy
    import json

    domain = history_tools()
    root = tmp_path / ".harness"
    kind = "batch" if problem in {"old-batch-sha", "declared-kind"} else "single"
    finding, events = semantic_finding_history(root, 1, kind)
    event = events[0]
    before = json.loads(base64.b64decode(event["before_finding_base64"]))
    if problem == "bad-immutable-digest":
        event["immutable_finding_sha256"] = "sha256:" + "f" * 64
    elif problem == "declared-kind":
        event["proof_kind"] = event["key_input"]["proof_kind"] = "single"
        event["old_closure"] = event["old_closure"][:1]
        event["new_closure"] = event["new_closure"][:1]
        event["key_input"]["closure"] = event["key_input"]["closure"][:1]
    else:
        if problem == "already-maintained-origin":
            before["proof_maintenance"] = copy.deepcopy(finding["proof_maintenance"])
        elif problem == "old-closure-ref":
            before["evidence"] = "unselected-old-closure.json"
        else:
            before["closure_evidence"]["receipts"][0]["sha256"] = "sha256:" + "f" * 64
        raw = domain.canonical_json(before)
        event["before_finding_base64"] = base64.b64encode(raw).decode()
        event["before_finding_sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
        finding["proof_maintenance"]["origin"]["finding_sha256"] = event["before_finding_sha256"]
        event["origin"] = copy.deepcopy(finding["proof_maintenance"]["origin"])
    rewrite_last_structural_event(root, finding, event)
    assert domain.event_chain(root, finding, budget=domain.HistoryBudget())
    with pytest.raises(ValueError):
        domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())


def test_snapshot_replay_preserves_legacy_batch_order_in_original_raw_snapshot(tmp_path):
    import base64
    import copy
    import json

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1, "batch")
    event = events[0]
    before = json.loads(base64.b64decode(event["before_finding_base64"]))
    before["closure_evidence"]["receipts"].reverse()
    raw = domain.canonical_json(before)
    event["before_finding_base64"] = base64.b64encode(raw).decode()
    event["before_finding_sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    finding["proof_maintenance"]["origin"]["finding_sha256"] = event["before_finding_sha256"]
    event["origin"] = copy.deepcopy(finding["proof_maintenance"]["origin"])
    rewrite_last_structural_event(root, finding, event)
    facts = domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())
    assert facts["origin_finding"]["closure_evidence"]["receipts"] == before["closure_evidence"]["receipts"]
    assert base64.b64decode(event["before_finding_base64"]) == raw


@pytest.mark.parametrize("field", ["critical_related_approved", "approved_at"])
def test_snapshot_replay_preserves_existing_critical_approval_bytes_not_authority(tmp_path, field):
    import base64
    import copy
    import json

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1)
    event = events[0]
    before = json.loads(base64.b64decode(event["before_finding_base64"]))
    approval = {"mode": "related", "critical_related_approved": True,
                "source": "user", "approved_at": "2026-11-02T00:00:00Z"}
    for value in [before, finding]:
        value["severity"] = "critical"
        value["closure"] = copy.deepcopy(approval)
    raw = domain.canonical_json(before)
    event["before_finding_base64"] = base64.b64encode(raw).decode()
    event["before_finding_sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    finding["proof_maintenance"]["origin"]["finding_sha256"] = event["before_finding_sha256"]
    event["origin"] = copy.deepcopy(finding["proof_maintenance"]["origin"])
    event["immutable_finding_sha256"] = "sha256:" + hashlib.sha256(immutable_finding_reference(before)).hexdigest()
    rewrite_last_structural_event(root, finding, event)
    facts = domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())
    assert facts["origin_finding"]["closure"] == approval
    finding["closure"][field] = False if field == "critical_related_approved" else "2026-11-03T00:00:00Z"
    rewrite_last_structural_event(root, finding, event)
    assert domain.event_chain(root, finding, budget=domain.HistoryBudget())
    with pytest.raises(ValueError):
        domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())


def test_snapshot_replay_rechecks_event_source_after_semantic_work(tmp_path, monkeypatch):
    domain = history_tools()
    root = tmp_path / ".harness"
    finding, _ = semantic_finding_history(root, 1)
    event_path = root / finding["proof_maintenance"]["events"][-1]["ref"]
    original = domain.advance_green_history

    def mutate_during_replay(*args, **kwargs):
        result = original(*args, **kwargs)
        event_path.write_bytes(b"{}")  # Synthetic competing writer only.
        return result

    monkeypatch.setattr(domain, "advance_green_history", mutate_during_replay)
    with pytest.raises(ValueError, match="PROOF_EVENT_CHANGED"):
        domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())


def test_finding_history_rejects_duplicate_mapping_even_with_rebound_raw_hash(tmp_path):
    import base64
    import json

    domain = history_tools()
    root = tmp_path / ".harness"
    finding, events = semantic_finding_history(root, 1)
    event = events[0]
    original = base64.b64decode(event["before_finding_base64"])
    duplicate = b'{"status":"CLOSED",' + original[1:]
    assert json.loads(duplicate) == json.loads(original), "ambiguous bytes must not be normalized"
    event["before_finding_base64"] = base64.b64encode(duplicate).decode()
    digest = "sha256:" + hashlib.sha256(duplicate).hexdigest()
    event["before_finding_sha256"] = digest
    event["origin"]["finding_sha256"] = digest
    finding["proof_maintenance"]["origin"]["finding_sha256"] = digest
    rewrite_last_structural_event(root, finding, event)
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_FINDING_SNAPSHOT_INVALID$"):
        domain.replay_finding_history(root, finding, budget=domain.HistoryBudget())


def grant_record():
    from test_decision import maintenance_record

    return maintenance_record()


def selected_grant(record, **kwargs):
    return history_tools()._selected_maintenance_grant(
        record, task_id=kwargs.get("task_id", "TASK-042"),
        decision_id=kwargs.get("decision_id", "DEC-001"), option_id=kwargs.get("option_id"))


def test_selected_maintenance_grant_returns_only_detached_selected_payload():
    import copy

    record = grant_record()
    before = copy.deepcopy(record)
    payload = selected_grant(record, option_id="maintain")
    assert payload == record["options"][0]["proof_maintenance_authorization"]
    payload["preview"]["reason"] = "Caller mutation"
    assert record == before
    record["recommendation"]["option"] = "keep"
    record["selected"]["source"] = "user_override"
    assert selected_grant(record) == before["options"][0]["proof_maintenance_authorization"]


@pytest.mark.parametrize("problem", [
    "duplicate-id", "dangling-recommendation-override", "dangling-selected", "constraints",
    "selected-absent", "unselected-grant", "wrong-decider", "wrong-source-recommendation",
    "wrong-source-override", "proposed", "superseded", "accepted-null", "accepted-blank",
    "wrong-task", "wrong-id", "wrong-preview-task", "event-option", "text-only",
    "mixed-selected", "mixed-unselected", "plan-mixed-unselected", "invalid-source-review",
    "boolean-version", "unknown-grant-key", "no-raw-types", "no-raw-record",
])
def test_selected_maintenance_grant_rejects_invalid_selection(problem):
    import copy

    from test_decision import other_authorization

    record = grant_record()
    grant = record["options"][0]["proof_maintenance_authorization"]
    kwargs = {}
    if problem == "duplicate-id":
        record["options"].append(dict(record["options"][0], description="Second same id"))
    elif problem == "dangling-recommendation-override":
        record["recommendation"]["option"] = "missing"
        record["selected"]["source"] = "user_override"
    elif problem == "dangling-selected":
        record["selected"]["option"] = "missing"
    elif problem == "constraints":
        record["constraints"] = ["Private constraint must not be ignored"]
    elif problem == "selected-absent":
        record["selected"] = None
    elif problem == "unselected-grant":
        record["selected"].update(option="keep", source="user_override")
    elif problem == "wrong-decider":
        record["selected"]["decided_by"] = "agent"
    elif problem == "wrong-source-recommendation":
        record["selected"]["source"] = "user_override"
    elif problem == "wrong-source-override":
        record["recommendation"]["option"] = "keep"
    elif problem == "proposed":
        record["status"] = "PROPOSED"
    elif problem == "superseded":
        record["superseded_by"] = "DEC-002"
    elif problem == "accepted-null":
        record["accepted_at"] = None
    elif problem == "accepted-blank":
        record["accepted_at"] = " \t\n"
    elif problem == "wrong-task":
        kwargs["task_id"] = "TASK-999"
    elif problem == "wrong-id":
        kwargs["decision_id"] = "DEC-999"
    elif problem == "wrong-preview-task":
        grant["preview"]["task_id"] = "TASK-999"
    elif problem == "event-option":
        kwargs["option_id"] = "keep"
    elif problem == "text-only":
        record["context"] = [str(grant)]
        del record["options"][0]["proof_maintenance_authorization"]
    elif problem in {"mixed-selected", "mixed-unselected", "plan-mixed-unselected"}:
        index = 0 if problem == "mixed-selected" else 1
        other = "plan_surface_authorization" if problem == "plan-mixed-unselected" else "storage_authorization"
        record["options"][index].update(proof_maintenance_authorization=copy.deepcopy(grant))
        record["options"][index][other] = other_authorization(other)
    elif problem == "invalid-source-review":
        grant["preview"]["source_review"]["current_test_scenario_confirmed"] = False
    elif problem == "boolean-version":
        grant["version"] = True
    elif problem == "unknown-grant-key":
        grant["implicit_permission"] = "private payload"
    elif problem == "no-raw-types":
        record["context"] = [{"private non-string"}]
    else:
        record = None
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$") as error:
        selected_grant(record, **kwargs)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


@pytest.mark.parametrize("field", list(grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]))
def test_maintenance_preview_rejects_each_missing_field(field):
    preview = grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]
    del preview[field]
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        domain._maintenance_preview_sha256(preview)


@pytest.mark.parametrize("problem", ["preview-digest", "required-digest", "directory-identity", "reason",
                                    "regression-file", "source-raw-sha", "prior-event"])
def test_maintenance_grant_rejects_unrebound_preview_digest(problem):
    grant = grant_record()
    payload = grant["options"][0]["proof_maintenance_authorization"]
    preview = payload["preview"]
    if problem == "preview-digest":
        payload["preview_sha256"] = "sha256:" + "0" * 64
    elif problem == "required-digest":
        preview["required_tests_sha256"] = "sha256:" + "0" * 64
    elif problem == "directory-identity":
        preview["directory_before"] = {"state": "existing", "device": 0, "inode": 1}
    elif problem == "reason":
        preview["reason"] += " "
    elif problem == "regression-file":
        preview["regression_file_sha256"] = "sha256:" + "0" * 64
    elif problem == "source-raw-sha":
        preview["old_green"]["sha256"] = "sha256:" + "0" * 64
    else:
        preview["prior_events"] = [{"ref": "proof-maintenance/" + "1" * 32 + ".json",
                                    "sha256": "sha256:" + "0" * 64}]
        preview["previous_regression_file_sha256"] = "sha256:" + "a" * 64
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_PREVIEW_MISMATCH$"):
        selected_grant(grant)


@pytest.mark.parametrize("field", ["required_tests", "registered_receipts", "old_closure", "new_closure"])
@pytest.mark.parametrize("problem", ["unsorted", "duplicate-reference"])
def test_maintenance_preview_rejects_noncanonical_collections(field, problem):
    import copy

    preview = grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]
    values = preview[field]
    if field == "required_tests":
        values[:] = ["tests/z.py", "tests/a.py"] if problem == "unsorted" else ["tests/a.py", "tests/a.py"]
        preview["required_tests_sha256"] = "sha256:" + hashlib.sha256(history_tools().canonical_json(values)).hexdigest()
    else:
        if field.endswith("closure"):
            preview["proof_kind"] = "batch"
            for key in ("old_closure", "new_closure"):
                preview[key] = [dict(preview[key][0], ref="a.json"), dict(preview[key][0], ref="z.json")]
        values = preview[field]
        values.reverse()
        if problem == "duplicate-reference":
            values[:] = [copy.deepcopy(values[0]), dict(values[0], sha256="sha256:" + "b" * 64)]
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        domain._maintenance_preview_sha256(preview)


def test_maintenance_preview_hash_preserves_reason_and_has_no_source_io(monkeypatch):
    import copy
    import json

    domain = history_tools()
    record = grant_record()
    before = copy.deepcopy(record)
    preview = record["options"][0]["proof_maintenance_authorization"]["preview"]
    expected = "sha256:" + hashlib.sha256(json.dumps(preview, sort_keys=True, separators=(",", ":"),
                                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    monkeypatch.setattr(domain.source_access, "read_regular_snapshot_beneath",
                        lambda *a, **k: pytest.fail("pure grant consumer read a source"))
    monkeypatch.setattr(domain.source_access, "members",
                        lambda *a, **k: pytest.fail("pure grant consumer enumerated namespace"))
    assert domain._maintenance_preview_sha256(preview) == expected
    assert selected_grant(record) == before["options"][0]["proof_maintenance_authorization"]
    assert record == before
    preview["reason"] = preview["reason"].strip()
    assert domain._maintenance_preview_sha256(preview) != expected


@pytest.mark.parametrize("kind", ["single", "batch"])
@pytest.mark.parametrize("existing", [False, True])
def test_maintenance_preview_accepts_first_and_followup_shape(kind, existing):
    import copy

    preview = grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]
    if kind == "batch":
        preview["proof_kind"] = kind
        for key in ("old_closure", "new_closure"):
            preview[key].append(dict(preview[key][0], ref="z.json"))
    if existing:
        preview["directory_before"] = {"state": "existing", "device": 0, "inode": 1}
    first = history_tools()._maintenance_preview_sha256(preview)
    followup = copy.deepcopy(preview)
    followup["operation_id"] = "1" * 32
    followup["prior_events"] = [{"ref": "proof-maintenance/" + "0" * 32 + ".json",
                                "sha256": "sha256:" + "a" * 64}]
    followup["previous_regression_file_sha256"] = "sha256:" + "a" * 64
    assert history_tools()._maintenance_preview_sha256(followup) != first


@pytest.mark.parametrize("field", ["grant-version", "preview-version", "device", "inode", "duplicate-prior"])
def test_maintenance_grant_rejects_integer_coercion_and_duplicate_prior_refs(field):
    record = grant_record()
    grant = record["options"][0]["proof_maintenance_authorization"]
    preview = grant["preview"]
    if field == "grant-version":
        grant["version"] = 1.0
    elif field == "preview-version":
        preview["version"] = 1.0
    elif field in {"device", "inode"}:
        preview["directory_before"] = {"state": "existing", "device": 0, "inode": 1}
        preview["directory_before"][field] = float(preview["directory_before"][field])
    else:
        ref = "proof-maintenance/" + "0" * 32 + ".json"
        preview["prior_events"] = [{"ref": ref, "sha256": "sha256:" + char * 64} for char in "ab"]
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        selected_grant(record)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"not-json"}, "\ud800"])
def test_maintenance_preview_errors_are_safe_and_do_not_normalize_input(value):
    preview = grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]
    preview["reason"] = value
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$") as error:
        domain._maintenance_preview_sha256(preview)
    assert error.value.__cause__ is None and error.value.__suppress_context__


@pytest.mark.parametrize("kind", ["preview", "record"])
def test_maintenance_known_payload_four_mib_boundary_and_one_byte_over(kind):
    import json

    domain = history_tools()
    record = grant_record()
    grant = record["options"][0]["proof_maintenance_authorization"]
    preview = grant["preview"]
    value = preview if kind == "preview" else record
    limit = 4 * 1024 * 1024
    preview["reason"] += "x" * (limit - len(domain.canonical_json(value)))
    for over in (False, True):
        if over:
            preview["reason"] += "x"
        # Independent encoding constructs a valid self-bound fixture, not an
        # assertion about the helper's digest implementation.
        grant["preview_sha256"] = "sha256:" + hashlib.sha256(json.dumps(
            preview, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode()).hexdigest()
        assert len(domain.canonical_json(value)) == limit + int(over)
        call = (lambda: domain._maintenance_preview_sha256(preview)) if kind == "preview" else (lambda: selected_grant(record))
        if over:
            with pytest.raises(domain.ProofHistoryError, match="^PROOF_PAYLOAD_LIMIT$"):
                call()
        else:
            assert call()


@pytest.mark.parametrize("field", ["version", "operation", "preview", "preview_sha256"])
def test_selected_maintenance_grant_rejects_missing_envelope_fields(field):
    record = grant_record()
    del record["options"][0]["proof_maintenance_authorization"][field]
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        selected_grant(record)


@pytest.fixture
def accepted_snapshot_event(tmp_path):
    """Native synthetic accepted snapshot; event is unpublished boundary input only."""
    import base64
    import copy

    import yaml
    from test_decision import setup_harness

    from harness.decision import accept, propose

    root = setup_harness(tmp_path)
    record = grant_record()
    body = {key: record[key] for key in
            ("topic", "question", "context", "options", "recommendation", "scope", "constraints")}
    created = propose(root, body)
    accepted = accept(root, created["id"], "maintain", "accepted_recommendation")
    raw = (root / "decisions" / (accepted["id"] + ".yaml")).read_bytes()
    assert yaml.safe_load(raw) == accepted
    event = maintenance_event_schema_input()
    grant = accepted["options"][0]["proof_maintenance_authorization"]
    event["task_id"] = "TASK-042"
    event["decision"] = {"id": accepted["id"], "option": "maintain",
                         "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
                         "raw_base64": base64.b64encode(raw).decode()}
    event["key_input"].update(task_id="TASK-042", preview_sha256=grant["preview_sha256"],
                                decision={k: event["decision"][k] for k in ("id", "option", "sha256")})
    before = {p: (p.read_bytes(), p.stat().st_ino) for p in root.rglob("*") if p.is_file()}
    yield root, event, copy.deepcopy(grant)
    assert {p: (p.read_bytes(), p.stat().st_ino) for p in root.rglob("*") if p.is_file()} == before


def rewrite_snapshot_event(event, raw):
    import base64

    event["decision"]["raw_base64"] = base64.b64encode(raw).decode()
    event["decision"]["sha256"] = "sha256:" + hashlib.sha256(raw).hexdigest()
    event["key_input"]["decision"]["sha256"] = event["decision"]["sha256"]


def test_accepted_history_grant_uses_exact_snapshot_without_live_decision_read(accepted_snapshot_event, monkeypatch):
    import copy

    from harness import decision, source_access

    _, event, expected = accepted_snapshot_event
    original = copy.deepcopy(event)
    monkeypatch.setattr(source_access, "members", lambda *a, **k: pytest.fail("snapshot reader scanned"))
    monkeypatch.setattr(decision, "load_decision", lambda *a, **k: pytest.fail("snapshot reader loaded current Decision"))
    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath",
                        lambda *a, **k: pytest.fail("snapshot reader accessed a source"))
    assert history_tools()._accepted_history_grant(event) == expected
    assert event == original


@pytest.mark.parametrize("damage", ["duplicate-root", "duplicate-nested", "invalid-utf8", "nonfinite",
                                    "nonstring-key", "nonmapping", "dangling-recommendation",
                                    "duplicate-id", "constraints", "unselected", "source", "status",
                                    "accepted-blank", "option", "task", "id", "raw-sha",
                                    "key-preview-sha", "key-decision", "finding"])
def test_accepted_history_grant_rejects_bad_snapshot_binding(accepted_snapshot_event, damage):
    import base64

    import yaml

    _, event, _ = accepted_snapshot_event
    raw = base64.b64decode(event["decision"]["raw_base64"])
    record = yaml.safe_load(raw)
    expected = "PROOF_MAINTENANCE_GRANT_INVALID"
    if damage == "duplicate-root":
        raw += b"status: ACCEPTED\n"
    elif damage == "duplicate-nested":
        raw = raw.replace(b"  decided_by: user", b"  decided_by: agent\n  decided_by: user")
        assert raw != base64.b64decode(event["decision"]["raw_base64"])
    elif damage == "invalid-utf8":
        raw += b"#\xff\n"
    elif damage == "nonfinite":
        record["context"] = [float("inf")]
    elif damage == "nonstring-key":
        record[1] = "not-json"
    elif damage == "nonmapping":
        raw = b"[]"
    elif damage == "dangling-recommendation":
        record["recommendation"]["option"] = "missing"
        record["selected"]["source"] = "user_override"
    elif damage == "duplicate-id":
        record["options"].append(dict(record["options"][0], description="Duplicate ID"))
    elif damage == "constraints":
        record["constraints"] = ["unknown constraint"]
    elif damage == "unselected":
        record["selected"].update(option="keep", source="user_override")
    elif damage == "source":
        record["selected"]["source"] = "user_override"
    elif damage == "status":
        record["status"] = "PROPOSED"
    elif damage == "accepted-blank":
        record["accepted_at"] = "  "
    elif damage == "option":
        event["decision"]["option"] = "keep"
        event["key_input"]["decision"]["option"] = "keep"
    elif damage == "task":
        record["task_id"] = "TASK-999"
    elif damage == "id":
        record["id"] = "DEC-999"
    elif damage == "raw-sha":
        event["decision"]["sha256"] = "sha256:" + "f" * 64
        expected = "PROOF_EVENT_SNAPSHOT_INVALID"
    elif damage == "key-preview-sha":
        event["key_input"]["preview_sha256"] = "sha256:" + "f" * 64
        expected = "PROOF_MAINTENANCE_PREVIEW_MISMATCH"
    elif damage == "key-decision":
        event["key_input"]["decision"]["id"] = "DEC-999"
        expected = "PROOF_MAINTENANCE_PREVIEW_MISMATCH"
    else:
        record["options"][0]["proof_maintenance_authorization"]["preview"]["finding_id"] = "FND-999"
        expected = "PROOF_MAINTENANCE_PREVIEW_MISMATCH"
    if damage not in {"duplicate-root", "duplicate-nested", "invalid-utf8", "nonmapping"}:
        raw = yaml.safe_dump(record, sort_keys=False).encode()
    if damage != "raw-sha":
        rewrite_snapshot_event(event, raw)
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^" + expected + "$") as error:
        domain._accepted_history_grant(event)
    assert error.value.__cause__ is None and error.value.__suppress_context__


@pytest.mark.parametrize("limit", [1024 * 1024, 4 * 1024 * 1024])
def test_history_embedded_decode_bounds_before_allocating_oversized_buffer(limit, monkeypatch):
    import base64

    domain = history_tools()
    raw = b"x" * limit
    encoded = base64.b64encode(raw).decode()
    assert domain._decode_history_snapshot(encoded, limit=limit, code="PROOF_EVENT_SNAPSHOT_INVALID") == raw
    # +1 may have the same base64 length due to padding: decoded size still
    # needs an independent check after decoding.
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_EVENT_SNAPSHOT_INVALID$"):
        domain._decode_history_snapshot(base64.b64encode(raw + b"x").decode(), limit=limit,
                                         code="PROOF_EVENT_SNAPSHOT_INVALID")
    monkeypatch.setattr(domain.base64, "b64decode", lambda *a, **k: pytest.fail("oversize decoded before bound"))
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_EVENT_SNAPSHOT_INVALID$"):
        domain._decode_history_snapshot(encoded + "AAAA", limit=limit, code="PROOF_EVENT_SNAPSHOT_INVALID")


@pytest.mark.parametrize("encoded", [None, 1, "%%%", "é", "YWJj\n"])
def test_history_embedded_decode_rejects_noncanonical_base64(encoded):
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_EVENT_SNAPSHOT_INVALID$") as error:
        domain._decode_history_snapshot(encoded, limit=1024, code="PROOF_EVENT_SNAPSHOT_INVALID")
    assert error.value.__cause__ is None and error.value.__suppress_context__


@pytest.mark.parametrize("raw", [
    b"key: 1\nkey: 1\n", b"outer:\n  key: 1\n  key: 2\n",
    b"base: &base {key: 1}\nmerged: {<<: *base, key: 2}\n",
    b"value: .inf\n", b"value: .nan\n", b"1: value\n",
    b"key: !!set {a: null}\n", b"value: &cycle [*cycle]\n",
    b"[]", b"null", b"\xff", b"key: [\n", b"value: 2000-01-01\n",
])
def test_history_snapshot_parser_rejects_ambiguous_or_non_json_mapping(raw):
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_FINDING_SNAPSHOT_INVALID$") as error:
        domain._history_snapshot_document(raw, code="PROOF_FINDING_SNAPSHOT_INVALID")
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_history_snapshot_parser_accepts_native_yaml_and_json_without_normalizing_strings():
    import json

    import yaml

    original = {"text": "  中文\n", "values": [1, True, None], "mapping": {"id": "FND-001"}}
    for raw in (yaml.safe_dump(original, allow_unicode=True).encode(),
                json.dumps(original, ensure_ascii=False).encode()):
        assert history_tools()._history_snapshot_document(raw, code="PROOF_FINDING_SNAPSHOT_INVALID") == original


def test_selected_maintenance_grant_rejects_newline_even_when_caller_id_matches():
    record = grant_record()
    record["id"] += "\n"
    domain = history_tools()
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        selected_grant(record, decision_id=record["id"])


def origin_registration_case(data, kind="single"):
    """Real native receipts, no fabricated legacy impact or execution objects."""
    import copy

    root, finding, entries, _, head = data
    before = copy.deepcopy(finding)
    before["status"] = "CLOSED"
    before["verified_at"] = "2026-11-02T00:00:01Z"
    before["closure"] = {"mode": "related", "critical_related_approved": True,
                         "source": "user", "approved_at": "2000-01-01"}
    if kind == "batch":
        before.pop("evidence")
        before["closure_evidence"] = {"version": 1, "receipts": [
            {"ref": entry["ref"], "sha256": entry["sha256"]}
            for entry in [entries["green"], entries["full"]]]}
    registration = sorted([copy.deepcopy(entry) for entry in entries.values()], key=lambda row: row["ref"].encode())
    return root, before, registration, head


def registered_origin(data, kind="single", **changes):
    root, finding, entries, head = origin_registration_case(data, kind)
    domain = history_tools()
    return domain._registered_origin_receipts(
        root, changes.get("finding", finding), changes.get("entries", entries),
        current_head=head, budget=changes.get("budget", domain.HistoryBudget()))


@pytest.mark.parametrize("kind", ["single", "batch"])
def test_legacy_origin_registration_validates_real_receipts_without_current_coverage(old_native_receipts, kind, monkeypatch):
    import copy

    domain = history_tools()
    root, before, _, _ = origin_registration_case(old_native_receipts, kind)
    original = copy.deepcopy(before)
    raw = {p: (p.read_bytes(), p.stat().st_ino) for p in (root / "evidence").iterdir() if p.is_file()}
    original_read = domain._bounded_snapshot

    def read_without_current_impact(root_path, path, limit):
        assert path.name != "impact.yaml", "legacy registration must not fabricate historical/current impact coverage"
        return original_read(root_path, path, limit)

    monkeypatch.setattr(domain, "_bounded_snapshot", read_without_current_impact)
    facts = registered_origin(old_native_receipts, kind)
    assert set(facts) == {"red.json", "green.json", "full.json"}
    assert facts["red.json"]["record"]["exit_code"] == 1
    assert facts["green.json"]["record"]["exit_code"] == 0
    assert facts["full.json"]["record"]["exit_code"] == 0
    assert before == original
    assert {p: (p.read_bytes(), p.stat().st_ino) for p in (root / "evidence").iterdir() if p.is_file()} == raw
    # Actual legacy closure covers one node only. Larger current required sets
    # are irrelevant to this helper; NEW grant coverage is a different seam.
    assert facts["full.json"]["record"]["covered_tests"] == ["tests/test_x.py::test_x"]


@pytest.mark.parametrize("kind", ["single", "batch"])
@pytest.mark.parametrize("damage", ["missing-red", "missing-green", "missing-closure", "extra",
                                     "reordered", "duplicate-ref", "wrong-raw", "wrong-execution", "wrong-task"])
def test_legacy_origin_registration_refuses_inexact_source_manifest(old_native_receipts, kind, damage):
    import copy

    _, finding, entries, _ = origin_registration_case(old_native_receipts, kind)
    if damage.startswith("missing-"):
        wanted = {"missing-red": "red.json", "missing-green": "green.json", "missing-closure": "full.json"}[damage]
        entries[:] = [entry for entry in entries if entry["ref"] != wanted]
    elif damage == "extra":
        entries.append(dict(entries[0], ref="unrelated.json"))
        entries.sort(key=lambda row: row["ref"].encode())
    elif damage == "reordered":
        entries.reverse()
    elif damage == "duplicate-ref":
        entries.insert(1, copy.deepcopy(entries[0]))
    elif damage == "wrong-raw":
        entries[0]["sha256"] = "sha256:" + "0" * 64
    elif damage == "wrong-execution":
        entries[0]["execution_sha256"] = "sha256:" + "0" * 64
    else:
        finding["task_id"] = "TASK-999"
    with pytest.raises(history_tools().ProofHistoryError):
        registered_origin(old_native_receipts, kind, finding=finding, entries=entries)


@pytest.mark.parametrize("kind", ["single", "batch"])
@pytest.mark.parametrize("approval", [None, {}, {"mode": "related", "critical_related_approved": 1,
                                               "source": "user", "approved_at": "now"}])
def test_legacy_origin_registration_keeps_original_critical_approval_error(old_native_receipts, kind, approval):
    from harness.evidence_validator import EvidenceValidationError

    _, finding, _, _ = origin_registration_case(old_native_receipts, kind)
    finding["closure"] = approval
    with pytest.raises(EvidenceValidationError, match="^CRITICAL_RELATED_APPROVAL_REQUIRED$"):
        registered_origin(old_native_receipts, kind, finding=finding)


@pytest.mark.parametrize("kind", ["single", "batch"])
def test_legacy_origin_registration_requires_valid_terminal_adversarial_snapshot(old_native_receipts, kind):
    _, finding, _, _ = origin_registration_case(old_native_receipts, kind)
    finding["status"] = "FIXED"
    with pytest.raises(history_tools().ProofHistoryError, match="^PROOF_REGISTRATION_INVALID$"):
        registered_origin(old_native_receipts, kind, finding=finding)


@pytest.mark.parametrize("kind", ["single", "batch"])
@pytest.mark.parametrize("damage", ["missing-scope", "full-scope", "custom-type"])
def test_legacy_origin_registration_preserves_scope_and_batch_type_rejections(old_native_receipts, kind, damage):
    import json

    from harness.evidence_validator import EvidenceValidationError

    root, finding, entries, _ = origin_registration_case(old_native_receipts, kind)
    record = json.loads((root / "evidence/full.json").read_bytes())
    if damage == "missing-scope":
        record.pop("scope")
    elif damage == "full-scope":
        record["scope"] = "full"
    else:
        record["type"] = "custom"
    path = root / "evidence" / (f"negative-{kind}-{damage}.json")
    raw = json.dumps(record).encode()
    path.write_bytes(raw)
    replacement = receipt_origin_entry(path.name, raw)
    entries = sorted([replacement if entry["ref"] == "full.json" else entry for entry in entries],
                     key=lambda row: row["ref"].encode())
    if kind == "single":
        finding["evidence"] = path.name
    else:
        for member in finding["closure_evidence"]["receipts"]:
            if member["ref"] == "full.json":
                member.update(ref=path.name, sha256=replacement["sha256"])
    try:
        if kind == "batch":
            with pytest.raises(EvidenceValidationError, match="^BATCH_EVIDENCE_SCOPE_INVALID$"):
                registered_origin(old_native_receipts, kind, finding=finding, entries=entries)
        elif damage == "missing-scope":
            with pytest.raises(EvidenceValidationError, match="^FINDING_SCOPE_MISSING$"):
                registered_origin(old_native_receipts, kind, finding=finding, entries=entries)
        elif damage == "full-scope":
            with pytest.raises(history_tools().ProofHistoryError, match="^EVIDENCE_SCHEMA_INVALID$"):
                registered_origin(old_native_receipts, kind, finding=finding, entries=entries)
        else:
            # Legacy single custom with actual execution is an existing valid
            # policy path; batch's stricter allowed types must not leak here.
            assert registered_origin(old_native_receipts, kind, finding=finding, entries=entries)
    finally:
        path.unlink()  # Synthetic negative clone only, never an original receipt.


def test_legacy_origin_registration_rejects_physical_aliases_before_union(old_native_receipts):
    import os

    root, finding, entries, _ = origin_registration_case(old_native_receipts, "batch")
    path = root / "evidence/negative-hardlink.json"
    os.link(root / "evidence/full.json", path)
    alias = receipt_origin_entry(path.name, path.read_bytes())
    finding["closure_evidence"]["receipts"] = [
        {"ref": name, "sha256": alias["sha256"]} for name in ["full.json", path.name]]
    entries.append(alias)
    entries.sort(key=lambda row: row["ref"].encode())
    try:
        with pytest.raises(history_tools().ProofHistoryError, match="^BATCH_EVIDENCE_DUPLICATE$"):
            registered_origin(old_native_receipts, "batch", finding=finding, entries=entries)
    finally:
        path.unlink()


@pytest.mark.parametrize("kind", ["single", "batch"])
def test_legacy_origin_registration_checks_full_history_budget_and_deduplicates_roles(old_native_receipts, kind, monkeypatch):
    domain = history_tools()
    root, _, _, _ = origin_registration_case(old_native_receipts, kind)
    total = sum(len((root / "evidence" / name).read_bytes()) for name in ("red.json", "green.json", "full.json"))
    monkeypatch.setattr(domain, "_HISTORY_BYTES", total)
    budget = domain.HistoryBudget()
    assert registered_origin(old_native_receipts, kind, budget=budget)
    assert budget.total_bytes == total
    monkeypatch.setattr(domain, "_HISTORY_BYTES", total - 1)
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_HISTORY_LIMIT$"):
        registered_origin(old_native_receipts, kind)


@pytest.mark.parametrize("kind", ["single", "batch"])
def test_legacy_origin_registration_rechecks_all_receipts_after_approval(old_native_receipts, kind, monkeypatch):
    from harness import evidence_validator
    from harness.evidence_validator import EvidenceValidationError
    root, _, _, _ = origin_registration_case(old_native_receipts, kind)
    original = evidence_validator._require_critical_related_approval
    path = root / "evidence/red.json"
    saved = root / "synthetic-red-original"
    candidate = root / "synthetic-red-replacement"

    def swap_after_validation(finding):
        original(finding)
        candidate.write_bytes(path.read_bytes())
        path.rename(saved)
        candidate.rename(path)

    monkeypatch.setattr(evidence_validator, "_require_critical_related_approval", swap_after_validation)
    try:
        with pytest.raises(EvidenceValidationError, match="^BATCH_EVIDENCE_CHANGED$"):
            registered_origin(old_native_receipts, kind)
    finally:
        if saved.exists():
            path.unlink()
            saved.rename(path)
        if candidate.exists():
            candidate.unlink()


@pytest.mark.parametrize("kind", ["single", "batch"])
def test_legacy_origin_registration_pins_early_closure_observation(old_native_receipts, kind, monkeypatch):
    domain = history_tools()
    root, _, _, _ = origin_registration_case(old_native_receipts, kind)
    original = domain.historical_receipt
    path = root / "evidence/full.json"
    saved = root / "synthetic-full-original"
    candidate = root / "synthetic-full-replacement"
    swapped = False

    def replace_after_scope_check(*args, **kwargs):
        nonlocal swapped
        if not swapped:
            swapped = True
            candidate.write_bytes(path.read_bytes())
            path.rename(saved)
            candidate.rename(path)
        return original(*args, **kwargs)

    monkeypatch.setattr(domain, "historical_receipt", replace_after_scope_check)
    try:
        with pytest.raises(domain.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$"):
            registered_origin(old_native_receipts, kind)
    finally:
        if saved.exists():
            path.unlink()
            saved.rename(path)
        if candidate.exists():
            candidate.unlink()


@pytest.fixture(scope="module", params=["single", "batch"])
def registered_native_history(tmp_path_factory, old_native_receipts, request):
    """Real native receipts/grants; explicit unpublished history, not v4 proof."""
    import base64
    import copy
    import json
    import os
    import shlex
    import shutil
    import subprocess
    import sys

    from harness.decision import accept, propose

    domain = history_tools()
    source_root, _, _, _, _ = old_native_receipts
    repo = tmp_path_factory.mktemp("registered-native-history") / "repo"
    shutil.copytree(source_root.parent, repo)
    root = repo / ".harness"
    kind = request.param
    _, finding, registration, _ = origin_registration_case(old_native_receipts, kind)
    (repo / "tests/test_x.py").write_text(
        "import os\ndef test_x():\n assert os.environ.get('HARNESS_FINDING_RED') != '1'\n"
        "def test_y():\n assert True\n")
    required = ["tests/test_x.py::test_x", "tests/test_x.py::test_y"]
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                   "PYTHONDONTWRITEBYTECODE": "1"}
    refs = {}
    for phase in ("green", "closure"):
        selector = required[0] if phase == "green" else "tests/test_x.py"
        command = shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", selector])
        args = [sys.executable, "-B", "-m", "harness.cli", "evidence", "run", "--type", "unit_test",
                "--command", command]
        for target in ([required[0]] if phase == "green" else required):
            args.extend(["--covered-test", target])
        if phase == "green":
            args.extend(["--finding", "FND-001", "--test", required[0], "--phase", "green"])
        previous = set((root / "evidence").iterdir())
        result = subprocess.run(args, cwd=repo, env=environment, capture_output=True, text=True,
                                timeout=60, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        new = set((root / "evidence").iterdir()) - previous
        assert len(new) == 1
        refs[phase] = new.pop().name
        assert json.loads((root / "evidence" / refs[phase]).read_bytes())["exit_code"] == 0

    def receipt(name):
        value = receipt_origin_entry(name, (root / "evidence" / name).read_bytes())
        return {key: value[key] for key in ("ref", "sha256", "head", "workspace")}

    directory = root / "proof-maintenance"
    directory.mkdir()
    info = directory.stat()
    origin_raw = domain.canonical_json(finding)
    origin = {"operation_id": "0" * 32, "finding_sha256": "sha256:" + hashlib.sha256(origin_raw).hexdigest()}
    events = []
    grants = []
    for index in range(2):
        event = maintenance_event_schema_input(index + 1, kind)
        raw = domain.canonical_json(finding)
        new_green = receipt(refs["green"])
        names = [refs["closure"]] if kind == "single" else [refs["closure"], refs["green"]]
        new_closure = sorted([receipt(name) for name in names], key=lambda row: row["ref"].encode())
        old_names = [ref for ref, _ in domain._historical_references(finding, "closure")]
        event.update(task_id="TASK-001", finding_id="FND-001", finding_status=finding["status"],
                     origin=copy.deepcopy(origin), before_finding_base64=base64.b64encode(raw).decode(),
                     before_finding_sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
                     immutable_finding_sha256="sha256:" + hashlib.sha256(immutable_finding_reference(finding)).hexdigest(),
                     previous_event=copy.deepcopy(finding.get("proof_maintenance", {}).get("events", [None])[-1]),
                     old_green=receipt(domain._reference_name(finding["regression_test"]["green_evidence"])),
                     new_green=new_green, old_closure=sorted([receipt(name) for name in old_names], key=lambda row: row["ref"].encode()),
                     new_closure=new_closure, registered_receipts=registration if index == 0 else None,
                     directory_identity=[info.st_dev, info.st_ino])
        preview = {
            "version": 1, "operation_id": event["operation_id"], "task_id": "TASK-001",
            "finding_id": "FND-001", "finding_status": finding["status"],
            "before_finding_sha256": event["before_finding_sha256"],
            "immutable_finding_sha256": event["immutable_finding_sha256"], "origin": copy.deepcopy(origin),
            "prior_events": copy.deepcopy(finding.get("proof_maintenance", {}).get("events", [])),
            "registered_receipts": copy.deepcopy(registration),
            "old_green": event["old_green"], "new_green": new_green, "proof_kind": kind,
            "old_closure": event["old_closure"], "new_closure": new_closure,
            "target_head": new_green["head"], "target_workspace": new_green["workspace"],
            "directory_before": {"state": "absent"} if index == 0 else {"state": "existing", "device": info.st_dev, "inode": info.st_ino},
            "required_tests": list(required), "required_tests_sha256": "sha256:" + hashlib.sha256(domain.canonical_json(required)).hexdigest(),
            "regression_test": finding["regression_test"]["path"],
            "regression_file_sha256": "sha256:" + hashlib.sha256((repo / "tests/test_x.py").read_bytes()).hexdigest(),
            "previous_regression_file_sha256": grants[-1]["preview"]["regression_file_sha256"] if grants else None,
            "reason": event["reason"], "source_review": {"legacy_sources_and_scenario_confirmed": True,
                                                        "current_test_scenario_confirmed": True}}
        grant = {"version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": preview,
                 "preview_sha256": "sha256:" + hashlib.sha256(domain.canonical_json(preview)).hexdigest()}
        body = {"topic": "Synthetic history enrollment", "question": "Accept exact preview?",
                "context": ["Unpublished history integration fixture"],
                "options": [{"id": "maintain", "description": "Exact snapshot", "proof_maintenance_authorization": grant},
                            {"id": "keep", "description": "No operation"}],
                "recommendation": {"option": "maintain", "reasons": ["Fixture reviewed"], "tradeoffs": []},
                "scope": ["FND-001"], "constraints": []}
        proposed = propose(root, body)
        accepted = accept(root, proposed["id"], "maintain", "accepted_recommendation")
        decision_raw = (root / "decisions" / (accepted["id"] + ".yaml")).read_bytes()
        event["decision"] = {"id": accepted["id"], "option": "maintain", "sha256": "sha256:" + hashlib.sha256(decision_raw).hexdigest(),
                             "raw_base64": base64.b64encode(decision_raw).decode()}
        event["key_input"] = {"version": 1, "operation_id": event["operation_id"], "task_id": "TASK-001", "finding_id": "FND-001",
                              "target_head": preview["target_head"], "target_workspace": preview["target_workspace"],
                              "green": {key: new_green[key] for key in ("ref", "sha256")}, "proof_kind": kind,
                              "closure": [{key: row[key] for key in ("ref", "sha256")} for row in new_closure],
                              "decision": {key: event["decision"][key] for key in ("id", "option", "sha256")},
                              "preview_sha256": grant["preview_sha256"], "required_tests_sha256": preview["required_tests_sha256"],
                              "regression_file_sha256": preview["regression_file_sha256"]}
        finding["regression_test"] = domain.advance_green_history(finding["regression_test"], event["old_green"]["ref"],
                                                                   new_green["ref"], refreshed_at=event["maintained_at"])
        if kind == "single":
            finding["evidence"] = new_closure[0]["ref"]
        else:
            finding["closure_evidence"] = {"version": 1, "receipts": [{key: row[key] for key in ("ref", "sha256")} for row in new_closure]}
        finding.setdefault("proof_maintenance", {"version": 1, "origin": copy.deepcopy(origin), "events": []})
        reference = {"ref": "proof-maintenance/" + event["operation_id"] + ".json", "sha256": "sha256:" + "0" * 64}
        finding["proof_maintenance"]["events"].append(reference)
        event["output_finding_sha256"] = "sha256:" + hashlib.sha256(domain.finding_output_bytes(finding)).hexdigest()
        event["retry_key"] = "sha256:" + hashlib.sha256(domain.canonical_json(event["key_input"])).hexdigest()
        event_raw = domain.canonical_json(event)
        reference["sha256"] = "sha256:" + hashlib.sha256(event_raw).hexdigest()
        (root / reference["ref"]).write_bytes(event_raw)
        events.append(copy.deepcopy(event))
        grants.append(copy.deepcopy(grant))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    before = {p: (p.read_bytes(), p.stat().st_ino) for p in root.rglob("*") if p.is_file()}
    yield root, finding, events, grants, head
    assert {p: (p.read_bytes(), p.stat().st_ino) for p in root.rglob("*") if p.is_file()} == before


def test_registered_history_accepts_real_sources_grants_and_closure_only_followup(registered_native_history):
    root, finding, events, grants, head = registered_native_history
    facts = history_tools().validate_registered_history(root, finding, current_head=head)
    assert facts["origin_finding"]["regression_test"]["green_evidence"] == "green.json"
    assert len(facts["before_findings"]) == len(facts["events"]) == len(facts["grants"]) == 2
    assert facts["grants"] == tuple(grants)
    assert all(name.startswith(("evidence/", "proof-maintenance/")) or name == "current-task.yaml" for name in facts["sources"])
    assert set(facts["sources"]) == set(facts["identities"])
    for name, raw in facts["sources"].items():
        assert (root / name).read_bytes() == raw
        info = (root / name).stat()
        assert facts["identities"][name] == [info.st_dev, info.st_ino]
    assert events[-1]["old_green"] == events[-1]["new_green"]


def registered_history_variant(data, mutate):
    """Rehash a synthetic negative last event; restore original bytes/inode."""
    import base64
    import copy
    import json
    from contextlib import contextmanager

    import yaml

    @contextmanager
    def variant():
        root, original, events, _, head = data
        finding, event = copy.deepcopy(original), copy.deepcopy(events[-1])
        path = root / finding["proof_maintenance"]["events"][-1]["ref"]
        original_bytes = path.read_bytes()
        inode = path.stat().st_ino
        record = yaml.safe_load(base64.b64decode(event["decision"]["raw_base64"]))
        mutate(finding, event, record)
        grant = record["options"][0]["proof_maintenance_authorization"]
        grant["preview_sha256"] = "sha256:" + hashlib.sha256(json.dumps(
            grant["preview"], sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False).encode()).hexdigest()
        event["key_input"]["preview_sha256"] = grant["preview_sha256"]
        raw = yaml.safe_dump(record, sort_keys=False, allow_unicode=True).encode()
        rewrite_snapshot_event(event, raw)
        try:
            rewrite_last_structural_event(root, finding, event)
            yield root, finding, head
        finally:
            path.write_bytes(original_bytes)
            assert path.stat().st_ino == inode
    return variant()


def test_registered_history_new_closure_must_cover_its_own_grant(registered_native_history):
    from harness.evidence_validator import EvidenceValidationError

    def change(finding, event, record):
        preview = record["options"][0]["proof_maintenance_authorization"]["preview"]
        preview["required_tests"].append("tests/uncovered.py::test_missing")
        preview["required_tests"].sort(key=lambda value: value.encode())
        digest = "sha256:" + hashlib.sha256(history_tools().canonical_json(preview["required_tests"])).hexdigest()
        preview["required_tests_sha256"] = digest
        event["key_input"]["required_tests_sha256"] = digest

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(EvidenceValidationError, match="^RELATED_TEST_COVERAGE_MISSING$")):
        history_tools().validate_registered_history(root, finding, current_head=head)


def test_registered_history_rejects_dangling_recommendation_override(registered_native_history):
    def change(finding, event, record):
        record["recommendation"]["option"] = "missing"
        record["selected"]["source"] = "user_override"

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$")):
        history_tools().validate_registered_history(root, finding, current_head=head)


@pytest.mark.parametrize("field", list(grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]))
def test_registered_history_rejects_each_missing_preview_field(registered_native_history, field):
    def change(finding, event, record):
        del record["options"][0]["proof_maintenance_authorization"]["preview"][field]

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError)):
        history_tools().validate_registered_history(root, finding, current_head=head)


@pytest.mark.parametrize("field", list(grant_record()["options"][0]["proof_maintenance_authorization"]["preview"]))
def test_registered_history_rejects_rehashed_preview_fact_changes(registered_native_history, field):
    def change(finding, event, record):
        preview = record["options"][0]["proof_maintenance_authorization"]["preview"]
        if field == "version":
            preview[field] = 2
        elif field == "operation_id":
            preview[field] = "f" * 32
        elif field == "task_id":
            preview[field] = "TASK-999"
        elif field == "finding_id":
            preview[field] = "FND-999"
        elif field == "finding_status":
            preview[field] = "VERIFIED"
        elif field == "origin":
            preview[field]["finding_sha256"] = "sha256:" + "f" * 64
        elif field in {"prior_events", "registered_receipts"}:
            preview[field][0]["sha256"] = "sha256:" + "f" * 64
        elif field in {"old_green", "new_green"}:
            preview[field]["sha256"] = "sha256:" + "f" * 64
        elif field == "proof_kind":
            preview[field] = "batch" if preview[field] == "single" else "single"
        elif field in {"old_closure", "new_closure"}:
            preview[field][0]["sha256"] = "sha256:" + "f" * 64
        elif field == "target_head":
            preview[field] = "f" * 40
        elif field == "directory_before":
            preview[field]["inode"] += 1
        elif field == "required_tests":
            preview[field].append("tests/uncovered.py")
        elif field == "regression_test":
            preview[field] += "_different"
        elif field == "reason":
            preview[field] += " "
        elif field == "source_review":
            preview[field]["current_test_scenario_confirmed"] = False
        else:
            preview[field] = "sha256:" + "f" * 64

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError)):
        history_tools().validate_registered_history(root, finding, current_head=head)


def test_first_legacy_closure_does_not_require_current_coverage(registered_native_history, monkeypatch):
    import json

    domain = history_tools()
    root, finding, _, grants, head = registered_native_history
    path = root / "impact.yaml"
    raw = path.read_bytes()
    inode = path.stat().st_ino
    declared = grants[0]["preview"]["required_tests"]
    current = [*declared, "tests/current_new_requirement.py"]
    path.write_text(json.dumps({"impact": {"required_tests": current}}))
    original = domain._bounded_snapshot

    def no_historical_impact(root_path, source, limit):
        assert source.name != "impact.yaml", "history must not use today's impact for past coverage"
        return original(root_path, source, limit)

    monkeypatch.setattr(domain, "_bounded_snapshot", no_historical_impact)
    try:
        facts = domain.validate_registered_history(root, finding, current_head=head)
        assert facts["grants"][0]["preview"]["required_tests"] == declared
        legacy = json.loads((root / "evidence/full.json").read_bytes())
        assert set(legacy["covered_tests"]) < set(declared) < set(current)
        assert "impact.yaml" not in facts["sources"]
        assert facts["origin_finding"]["closure"]["critical_related_approved"] is True
        # This success establishes historical per-grant coverage only. Current
        # coverage against the larger actual impact remains P006's obligation.
    finally:
        path.write_bytes(raw)
        assert path.stat().st_ino == inode


def test_registered_history_checks_every_new_round_with_original_policy(registered_native_history, monkeypatch):
    from harness import evidence_validator

    root, finding, events, grants, head = registered_native_history
    kind = events[0]["proof_kind"]
    name = "validate_finding_closure_evidence" if kind == "single" else "validate_finding_closure_batch"
    original = getattr(evidence_validator, name)
    calls = []

    def verify(before, records, impact, **kwargs):
        assert before["closure"]["critical_related_approved"] is True
        assert before["regression_test"]["red_evidence"] == "red.json"
        assert before["regression_test"]["green_evidence"] == events[len(calls)]["old_green"]["ref"]
        assert impact["impact"]["required_tests"] == grants[len(calls)]["preview"]["required_tests"]
        calls.append(before)
        return original(before, records, impact, **kwargs)

    monkeypatch.setattr(evidence_validator, name, verify)
    history_tools().validate_registered_history(root, finding, current_head=head)
    assert len(calls) == 2


@pytest.mark.parametrize("source", ["red", "event", "task"])
@pytest.mark.parametrize("mode", ["bytes", "inode"])
def test_registered_history_final_recheck_covers_all_earlier_sources(registered_native_history, monkeypatch, source, mode):
    domain = history_tools()
    root, finding, _, _, head = registered_native_history
    name = {"red": "evidence/red.json", "event": finding["proof_maintenance"]["events"][0]["ref"],
            "task": "current-task.yaml"}[source]
    path = root / name
    raw = path.read_bytes()
    saved = root / "synthetic-integration-saved"
    candidate = root / "synthetic-integration-candidate"
    original = domain._require_history_preview
    calls = []

    def alter_late(*args, **kwargs):
        original(*args, **kwargs)
        calls.append(True)
        if len(calls) == 2:
            if mode == "bytes":
                path.write_bytes(raw + b"\n")
            else:
                candidate.write_bytes(raw)
                path.rename(saved)
                candidate.rename(path)

    monkeypatch.setattr(domain, "_require_history_preview", alter_late)
    try:
        with pytest.raises(domain.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$"):
            domain.validate_registered_history(root, finding, current_head=head)
    finally:
        if saved.exists():
            path.unlink()
            saved.rename(path)
        else:
            path.write_bytes(raw)
        if candidate.exists():
            candidate.unlink()


def test_registered_history_directory_premise_after_commit(registered_native_history):
    root, finding, _, grants, head = registered_native_history
    assert (root / "proof-maintenance").is_dir()
    assert grants[0]["preview"]["directory_before"] == {"state": "absent"}
    assert history_tools().validate_registered_history(root, finding, current_head=head)

    def wrong_existing_identity(finding, event, record):
        record["options"][0]["proof_maintenance_authorization"]["preview"]["directory_before"]["inode"] += 1

    with (registered_history_variant(registered_native_history, wrong_existing_identity) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError, match="^PROOF_MAINTENANCE_PREVIEW_MISMATCH$")):
        history_tools().validate_registered_history(root, finding, current_head=head)


def test_registered_history_reads_no_namespace_or_current_decision(registered_native_history, monkeypatch):
    from harness import decision, source_access

    root, finding, _, _, head = registered_native_history
    monkeypatch.setattr(source_access, "members", lambda *a, **k: pytest.fail("history scanned a namespace"))
    monkeypatch.setattr(decision, "load_decision", lambda *a, **k: pytest.fail("history read current Decision"))
    assert history_tools().validate_registered_history(root, finding, current_head=head)


def test_registered_history_shares_event_and_receipt_budget_without_double_decoding_cost(registered_native_history, monkeypatch):
    domain = history_tools()
    root, finding, _, _, head = registered_native_history
    facts = domain.validate_registered_history(root, finding, current_head=head)
    total = sum(len(raw) for name, raw in facts["sources"].items() if name != "current-task.yaml")
    monkeypatch.setattr(domain, "_HISTORY_BYTES", total)
    assert domain.validate_registered_history(root, finding, current_head=head)
    monkeypatch.setattr(domain, "_HISTORY_BYTES", total - 1)
    with pytest.raises(domain.ProofHistoryError, match="^PROOF_HISTORY_LIMIT$"):
        domain.validate_registered_history(root, finding, current_head=head)


@pytest.mark.parametrize("damage", ["missing-scope", "full-scope", "custom-type", "missing-execution", "failed"])
def test_registered_history_new_closure_retains_original_policy_errors(registered_native_history, damage):
    import json

    from harness.evidence_validator import EvidenceValidationError

    root, _, events, _, _ = registered_native_history
    kind = events[-1]["proof_kind"]
    original = events[-1]["new_closure"][0]
    record = json.loads((root / "evidence" / original["ref"]).read_bytes())
    if damage == "missing-scope":
        record.pop("scope")
    elif damage == "full-scope":
        record["scope"] = "full"
    elif damage == "custom-type":
        record["type"] = "custom"
    elif damage == "missing-execution":
        record.pop("test_execution")
    else:
        record["exit_code"] = 1
    path = root / "evidence" / ("negative-new-" + damage + ".json")
    raw = json.dumps(record).encode()
    path.write_bytes(raw)
    descriptor = {**original, "ref": path.name, "sha256": "sha256:" + hashlib.sha256(raw).hexdigest()}

    def change(finding, event, accepted):
        event["new_closure"][0] = descriptor
        event["new_closure"].sort(key=lambda row: row["ref"].encode())
        preview = accepted["options"][0]["proof_maintenance_authorization"]["preview"]
        preview["new_closure"] = event["new_closure"]
        pairs = [{key: row[key] for key in ("ref", "sha256")} for row in event["new_closure"]]
        event["key_input"]["closure"] = pairs
        if kind == "single":
            finding["evidence"] = descriptor["ref"]
        else:
            finding["closure_evidence"]["receipts"] = pairs

    if kind == "batch" and damage in {"missing-scope", "full-scope", "custom-type"}:
        code = "BATCH_EVIDENCE_SCOPE_INVALID"
    else:
        code = {"missing-scope": "FINDING_SCOPE_MISSING", "full-scope": "EVIDENCE_SCHEMA_INVALID",
                "missing-execution": "EVIDENCE_TEST_EXECUTION_INVALID", "failed": "EVIDENCE_RESULT_MISMATCH"}.get(damage)
    try:
        with registered_history_variant(registered_native_history, change) as (root, finding, head):
            if code is None:
                assert history_tools().validate_registered_history(root, finding, current_head=head)
            else:
                with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
                    history_tools().validate_registered_history(root, finding, current_head=head)
    finally:
        path.unlink()  # Only this temporary negative clone, never an original.


def test_registered_history_remains_valid_after_later_commit_without_checkout(registered_native_history):
    import subprocess

    root, finding, _, _, head = registered_native_history
    repo = root.parent
    tree = subprocess.check_output(["git", "rev-parse", head + "^{tree}"], cwd=repo).decode().strip()
    advanced = subprocess.check_output(["git", "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                                        "commit-tree", tree, "-p", head], cwd=repo, input=b"later historical validation\n").decode().strip()
    subprocess.run(["git", "update-ref", "HEAD", advanced, head], cwd=repo, check=True)
    try:
        facts = history_tools().validate_registered_history(root, finding, current_head=advanced)
        assert facts["grants"][-1]["preview"]["target_head"] == head
    finally:
        subprocess.run(["git", "update-ref", "HEAD", head, advanced], cwd=repo, check=True)


def test_registered_history_rejects_wrong_actual_current_head(registered_native_history):
    import json

    root, finding, _, _, _ = registered_native_history
    ancestor = json.loads((root / "evidence/red.json").read_bytes())["commit"]
    with pytest.raises(history_tools().ProofHistoryError, match="^PROOF_CURRENT_HEAD_STALE$"):
        history_tools().validate_registered_history(root, finding, current_head=ancestor)


def test_registered_history_ignores_changed_current_decision_metadata(registered_native_history):
    import yaml

    root, finding, events, _, head = registered_native_history
    path = root / "decisions" / (events[0]["decision"]["id"] + ".yaml")
    raw = path.read_bytes()
    record = yaml.safe_load(raw)
    record.update(status="SUPERSEDED", superseded_by="DEC-999")
    path.write_text(yaml.safe_dump(record))
    try:
        assert history_tools().validate_registered_history(root, finding, current_head=head)
    finally:
        path.write_bytes(raw)


def test_legacy_origin_mixed_receipt_commits_are_checked_individually(registered_native_history):
    import copy
    import json

    domain = history_tools()
    root, _, events, _, head = registered_native_history
    before = domain._history_snapshot_document(__import__("base64").b64decode(events[0]["before_finding_base64"]),
                                               code="PROOF_FINDING_SNAPSHOT_INVALID")
    closure = copy.deepcopy(events[-1]["new_closure"][0])
    if events[0]["proof_kind"] == "single":
        before["evidence"] = closure["ref"]
    else:
        old = receipt_origin_entry("green.json", (root / "evidence/green.json").read_bytes())
        before["closure_evidence"]["receipts"] = [{"ref": row["ref"], "sha256": row["sha256"]} for row in (old, closure)]
    names = {"red.json", "green.json", closure["ref"]}
    entries = sorted([receipt_origin_entry(name, (root / "evidence" / name).read_bytes()) for name in names],
                     key=lambda row: row["ref"].encode())
    assert len({entry["head"] for entry in entries}) == 2
    facts = domain._registered_origin_receipts(root, before, entries, current_head=head, budget=domain.HistoryBudget())
    assert set(facts) == names
    assert all(json.loads((root / "evidence" / name).read_bytes())["commit"] == fact["record"]["commit"]
               for name, fact in facts.items())


@pytest.mark.parametrize("field", ["version", "sequence", "key-version", "directory-device", "directory-inode"])
def test_registered_history_rejects_coerced_event_integer_headers(registered_native_history, field):
    def change(finding, event, record):
        if field == "key-version":
            event["key_input"]["version"] = 1.0
        elif field.startswith("directory-"):
            index = 0 if field == "directory-device" else 1
            event["directory_identity"][index] = float(event["directory_identity"][index])
        else:
            event[field] = float(event[field])

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError, match="^PROOF_EVENT_CHAIN_INVALID$")):
        history_tools().validate_registered_history(root, finding, current_head=head)


@pytest.mark.parametrize("damage", ["duplicate-id", "unselected", "constraints", "mixed-selected", "mixed-unselected",
                                    "source", "accepted-null", "superseded"])
def test_registered_history_uses_shared_accepted_snapshot_selection_rules(registered_native_history, damage):
    import copy

    from test_decision import other_authorization

    def change(finding, event, record):
        if damage == "duplicate-id":
            record["options"].append(dict(record["options"][0], description="Ambiguous ID"))
        elif damage == "unselected":
            record["selected"].update(option="keep", source="user_override")
        elif damage == "constraints":
            record["constraints"] = ["unhandled constraint"]
        elif damage in {"mixed-selected", "mixed-unselected"}:
            option = record["options"][0 if damage == "mixed-selected" else 1]
            option["proof_maintenance_authorization"] = copy.deepcopy(record["options"][0]["proof_maintenance_authorization"])
            option["storage_authorization"] = other_authorization("storage_authorization")
        elif damage == "source":
            record["selected"]["source"] = "user_override"
        elif damage == "accepted-null":
            record["accepted_at"] = None
        else:
            record["superseded_by"] = "DEC-999"

    with (registered_history_variant(registered_native_history, change) as (root, finding, head),
          pytest.raises(history_tools().ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$")):
        history_tools().validate_registered_history(root, finding, current_head=head)


def test_registered_history_preserves_original_policy_exception_instance(registered_native_history, monkeypatch):
    from harness import evidence_validator
    from harness.evidence_validator import EvidenceValidationError

    root, finding, events, _, head = registered_native_history
    name = "validate_finding_closure_evidence" if events[-1]["proof_kind"] == "single" else "validate_finding_closure_batch"
    sentinel = EvidenceValidationError("CRITICAL_RELATED_APPROVAL_REQUIRED")

    def reject(*args, **kwargs):
        raise sentinel

    monkeypatch.setattr(evidence_validator, name, reject)
    with pytest.raises(EvidenceValidationError, match="^CRITICAL_RELATED_APPROVAL_REQUIRED$") as error:
        history_tools().validate_registered_history(root, finding, current_head=head)
    assert error.value is sentinel


def test_legacy_origin_registration_uses_exact_before_finding_approval(old_native_receipts, monkeypatch):
    from harness import evidence_validator, source_access
    from harness.evidence_validator import EvidenceValidationError

    _, finding, entries, _ = origin_registration_case(old_native_receipts)
    sentinel = EvidenceValidationError("CRITICAL_RELATED_APPROVAL_REQUIRED")

    def approve_before(candidate):
        assert candidate is finding
        raise sentinel

    monkeypatch.setattr(evidence_validator, "_require_critical_related_approval", approve_before)
    monkeypatch.setattr(source_access, "members", lambda *a, **k: pytest.fail("registration enumerated namespace"))
    with pytest.raises(EvidenceValidationError) as error:
        registered_origin(old_native_receipts, finding=finding, entries=entries)
    assert error.value is sentinel
