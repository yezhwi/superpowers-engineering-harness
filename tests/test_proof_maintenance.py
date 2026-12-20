"""Behavioral contracts for read-only terminal-proof previews.

Fixtures collect genuine receipts only when executed in disposable repositories.
No fixture edits an execution record or operates on the caller's real task.
"""

import hashlib
import importlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from datetime import UTC
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from test_finding_transition import setup
from test_proof_history import old_native_receipts as old_native_receipts
from test_proof_history import registered_native_history as registered_native_history


def cli(cwd, *args):
    # Genuine native commands, with bytecode disabled even in setup's children.
    return subprocess.run(
        [sys.executable, "-B", "-m", "harness.cli", *args], cwd=cwd,
        capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
             "PYTHONDONTWRITEBYTECODE": "1"},
    )


def tree_snapshot(root):
    result = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        name = path.relative_to(root).as_posix()
        identity = (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode))
        if stat.S_ISLNK(info.st_mode):
            result[name] = ("symlink", identity, os.readlink(path))
        elif stat.S_ISREG(info.st_mode):
            result[name] = ("file", identity, hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISDIR(info.st_mode):
            result[name] = ("directory", identity)
        else:
            result[name] = ("special", identity)
    return result


def collect_current(root, selector, *, finding=False):
    before = set((root / "evidence").glob("*.json"))
    command = shlex.join(
        [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", selector]
    )
    args = ["evidence", "run", "--type", "unit_test", "--covered-test", selector,
            "--command", command]
    if finding:
        args += ["--finding", "FND-001", "--test", selector, "--phase", "green"]
    result = cli(root.parent, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    created = set((root / "evidence").glob("*.json")) - before
    assert len(created) == 1
    return created.pop().name


def collect_fixture_red(root, node):
    from harness.evidence_validator import validate_evidence
    from harness.workspace import snapshot

    # A new, genuine assertion failure before initial CONFIRMED, not a refresh
    # of the bootstrap red.json or an existing terminal Finding's provenance.
    old_receipts = {p.name: (p.read_bytes(), p.stat().st_ino)
                    for p in (root / "evidence").glob("*.json")}
    current = snapshot(root.parent)
    command = "HARNESS_FINDING_RED=1 " + shlex.join(
        [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", node]
    )
    result = cli(root.parent, "evidence", "run", "--type", "unit_test",
                 "--finding", "FND-001", "--test", node, "--phase", "red",
                 "--covered-test", node, "--command", command)
    assert result.returncode == 0, result.stdout + result.stderr
    created = set(p.name for p in (root / "evidence").glob("*.json")) - set(old_receipts)
    assert len(created) == 1
    ref = created.pop()
    record = json.loads((root / "evidence" / ref).read_bytes())
    validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
                      expected_success=False, require_test_execution=True,
                      finding_id="FND-001", test_id=node)
    assert snapshot(root.parent) == current
    assert record["workspace_fingerprint"] == record["workspace_fingerprint_after"] == current.fingerprint
    runs = record["test_execution"]["runs"]
    assert len(runs) == 1
    run = runs[0]
    assert run["exit_code"] == 1 and run["errors"] == 0
    assert run["collected"] == run["failed"] == run["assertion_failures"] == [node]
    assert run["passed"] == run["skipped"] == []
    for name, (raw, inode) in old_receipts.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode
    return ref


@pytest.fixture(scope="module")
def _terminal_candidate_template(tmp_path_factory):
    template = tmp_path_factory.mktemp("terminal_candidate_template")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("test_finding_transition.cli", cli)
        # Existing fixture binds TASK-001 natively BEFORE collecting its real RED.
        root = setup(template, trusted_scope=True)
        legacy = root / "findings/fnd-001.yaml"
        path = root / "findings/FND-001.yaml"
        assert sorted(item.name for item in legacy.parent.iterdir()) == ["fnd-001.yaml"]
        original_stat = legacy.lstat()
        assert stat.S_ISREG(original_stat.st_mode)
        original_bytes = legacy.read_bytes()
        temporary = legacy.with_name(".fixture-case-" + uuid4().hex + ".tmp")
        assert not os.path.lexists(temporary)
        legacy.rename(temporary)
        assert not os.path.lexists(path)
        temporary.rename(path)
        assert sorted(item.name for item in path.parent.iterdir()) == ["FND-001.yaml"]
        assert path.read_bytes() == original_bytes
        assert (path.lstat().st_dev, path.lstat().st_ino) == (original_stat.st_dev, original_stat.st_ino)
        (template / "tests/test_y.py").write_text("def test_y():\n    assert True\n")
        classified = cli(
            template, "task", "classify", "--level", "Q3", "--scope", "low",
            "--contract", "high", "--data", "low", "--authorization", "high",
            "--security", "high", "--concurrency", "none", "--deployment", "low",
        )
        assert classified.returncode == 0, classified.stdout + classified.stderr
        for args in [("impact", "adopt-path", "tests/test_y.py"), ("align", "init"),
                     ("align", "freeze"), ("impact", "add-test", "tests/test_x.py"),
                     ("impact", "add-test", "tests/test_y.py")]:
            result = cli(template, *args)
            assert result.returncode == 0, result.stdout + result.stderr
        finding = yaml.safe_load(path.read_bytes())
        finding.update(task_id="TASK-001", severity="major")
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
        node = "tests/test_x.py::test_x"
        red = collect_fixture_red(root, node)
        old_green = collect_current(root, node, finding=True)
        old_closure = tuple(collect_current(root, test)
                            for test in ["tests/test_x.py", "tests/test_y.py"])
        transitions = [
            ("REPRODUCING", "--attempt", "native fixture RED"),
            ("CONFIRMED", "--test", node, "--evidence", red),
            ("FIXING",), ("FIXED", "--evidence", old_green),
            ("VERIFIED", "--evidence", old_closure[0], "--evidence", old_closure[1]),
            ("CLOSED",),
        ]
        for args in transitions:
            result = cli(template, "finding", "transition", "FND-001", *args)
            assert result.returncode == 0, result.stdout + result.stderr
        # Synthetic task-state input, not a production transition or Gate claim.
        task_path = root / "current-task.yaml"
        task = yaml.safe_load(task_path.read_bytes())
        task["state"] = "VERIFYING"
        task_path.write_text(yaml.safe_dump(task, sort_keys=False))
        closed_bytes = path.read_bytes()
        old_receipts = {p.name: p.read_bytes() for p in (root / "evidence").glob("*.json")}
        (template / "product_revision.py").write_text("revision = 1\n")
        green = collect_current(root, node, finding=True)
        closure = tuple(collect_current(root, test)
                        for test in ["tests/test_x.py", "tests/test_y.py"])
        for name, raw in old_receipts.items():
            assert (root / "evidence" / name).read_bytes() == raw
        assert path.read_bytes() == closed_bytes
    return template, green, closure


@pytest.fixture
def terminal_candidate(tmp_path, _terminal_candidate_template, monkeypatch):
    monkeypatch.setattr("test_finding_transition.cli", cli)
    template, green, closure = _terminal_candidate_template
    shutil.copytree(template, tmp_path, dirs_exist_ok=True)
    # Refresh .git/index stat cache for the copied inodes so read-only git calls
    # during tests do not rewrite .git/index after tree_snapshot(root.parent).
    subprocess.run(["git", "update-index", "-q", "--refresh"], cwd=tmp_path, check=False)
    root = tmp_path / ".harness"
    path = root / "findings/FND-001.yaml"
    return root, green, closure, path


def preview(root, green, closure, *, reason):
    owner = importlib.import_module("harness.proof_maintenance")
    return owner.preview_terminal_proof(root, "FND-001", green, closure, reason=reason)


def test_preview_preserves_raw_reason_and_writes_no_control_or_private_files(terminal_candidate):
    root, green, closure, _ = terminal_candidate
    before = tree_snapshot(root)
    reason = "  Revalidate after a product change; do not alter closure approval.  "
    result = preview(root, green, closure, reason=reason)
    assert result["plan"]["reason"] == reason
    assert isinstance(result["plan_hash"], str) and result["plan_hash"]
    operation = result["operation_id"]
    assert len(operation) == 32 and all(c in "0123456789abcdef" for c in operation)
    assert tree_snapshot(root) == before
    assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("required", [None, [], [" "], [1], ["same", "same"]])
def test_preview_refuses_invalid_required_tests_without_writes(terminal_candidate, required):
    from harness.proof_history import ProofHistoryError

    root, green, closure, _ = terminal_candidate
    path = root / "impact.yaml"
    impact = yaml.safe_load(path.read_bytes())
    impact["impact"]["required_tests"] = required
    path.write_text(yaml.safe_dump(impact, sort_keys=False))
    before = tree_snapshot(root)
    with pytest.raises(ProofHistoryError, match="^RELATED_TEST_COVERAGE_MISSING$"):
        preview(root, green, closure, reason="Reject invalid current test obligations")
    assert tree_snapshot(root) == before


@pytest.mark.parametrize("reason", [None, "", " \t\n", 123])
def test_invalid_reason_is_rejected_without_any_write(terminal_candidate, reason):
    root, green, closure, _ = terminal_candidate
    before = tree_snapshot(root)
    with pytest.raises((ValueError, OSError)):
        preview(root, green, closure, reason=reason)
    assert tree_snapshot(root) == before


@pytest.mark.parametrize("state", ["PLANNED", "REPRODUCING", "BLOCKED", "GATING", "DONE"])
def test_non_allowlisted_task_state_cannot_preview_maintenance(terminal_candidate, state):
    root, green, closure, _ = terminal_candidate
    task_path = root / "current-task.yaml"
    task = yaml.safe_load(task_path.read_bytes())
    task["state"] = state
    task_path.write_text(yaml.safe_dump(task, sort_keys=False))
    before = tree_snapshot(root)
    with pytest.raises((ValueError, OSError)):
        preview(root, green, closure, reason="Must not broaden the three-state allowlist")
    assert tree_snapshot(root) == before


def test_preview_does_not_fabricate_missing_critical_related_approval(terminal_candidate):
    root, green, closure, path = terminal_candidate
    finding = yaml.safe_load(path.read_bytes())
    finding["severity"] = "critical"
    finding.pop("closure", None)
    path.write_text(yaml.safe_dump(finding, sort_keys=False))
    before = tree_snapshot(root)
    from harness.evidence_validator import EvidenceValidationError

    with pytest.raises(EvidenceValidationError, match="^CRITICAL_RELATED_APPROVAL_REQUIRED$"):
        preview(root, green, closure, reason="Origin enrollment is not critical approval")
    assert tree_snapshot(root) == before
    assert "closure" not in yaml.safe_load(path.read_bytes())


def _parse_finding_cli(tmp_path, monkeypatch, capsys, arguments, expected_exit):
    from harness.cli import main

    monkeypatch.chdir(tmp_path)
    before = tree_snapshot(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        main(["finding", *arguments])
    output = capsys.readouterr()
    assert stopped.value.code == expected_exit
    assert tree_snapshot(tmp_path) == before
    return output


def test_maintenance_command_is_discoverable_without_writes(tmp_path, monkeypatch, capsys):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys, ["--help"], 0)
    assert output.err == ""
    assert "maintain-proof" in output.out
    assert "refresh-proof" in output.out


def test_maintenance_help_exposes_explicit_proof_and_authority_inputs(tmp_path, monkeypatch, capsys):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys, ["maintain-proof", "--help"], 0)
    assert output.err == ""
    for flag in ("--green", "--evidence", "--reason", "--dry-run", "--apply", "--json",
                 "--operation-id", "--plan-hash", "--decision"):
        assert flag in output.out
    assert "--critical-related-approved" not in output.out


@pytest.mark.parametrize(("arguments", "missing"), [
    (["--green", "green.json", "--evidence", "closure.json", "--reason", "Reviewed", "--dry-run"], "id"),
    (["FND-001", "--evidence", "closure.json", "--reason", "Reviewed", "--dry-run"], "--green"),
    (["FND-001", "--green", "green.json", "--reason", "Reviewed", "--dry-run"], "--evidence"),
    (["FND-001", "--green", "green.json", "--evidence", "closure.json", "--dry-run"], "--reason"),
])
def test_maintenance_requires_explicit_inputs_without_writes(tmp_path, monkeypatch, capsys, arguments, missing):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys, ["maintain-proof", *arguments], 2)
    assert output.out == ""
    assert "usage: harness finding maintain-proof" in output.err
    assert "required" in output.err and missing in output.err


@pytest.mark.parametrize("modes", [[], ["--dry-run", "--apply"]])
def test_maintenance_requires_exactly_one_mode_without_writes(tmp_path, monkeypatch, capsys, modes):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys,
        ["maintain-proof", "FND-001", "--green", "green.json", "--evidence", "closure.json",
         "--reason", "Reviewed", *modes], 2)
    assert output.out == ""
    assert "usage: harness finding maintain-proof" in output.err
    assert "--dry-run" in output.err and "--apply" in output.err


@pytest.mark.parametrize("missing", ["--operation-id", "--plan-hash", "--decision"])
def test_apply_requires_all_authority_arguments_before_domain_access(tmp_path, monkeypatch, capsys, missing):
    from harness import controlplane

    def forbidden(*args, **kwargs):
        raise AssertionError("Missing authority must fail parsing before domain access")

    monkeypatch.setattr(controlplane, "cmd_finding_apply_proof", forbidden)
    arguments = ["maintain-proof", "FND-001", "--green", "green.json", "--evidence", "closure.json",
                 "--reason", "Reviewed", "--apply"]
    for flag, value in [("--operation-id", "a" * 32), ("--plan-hash", "sha256:" + "b" * 64),
                        ("--decision", "DEC-001")]:
        if flag != missing:
            arguments += [flag, value]
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys, arguments, 2)
    assert output.out == "" and missing in output.err and "required" in output.err


def test_maintenance_cannot_supply_a_critical_approval_shortcut(tmp_path, monkeypatch, capsys):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys,
        ["maintain-proof", "FND-001", "--green", "green.json", "--evidence", "closure.json",
         "--reason", "Reviewed", "--dry-run", "--critical-related-approved"], 2)
    assert output.out == ""
    assert "unrecognized arguments" in output.err
    assert "--critical-related-approved" in output.err


def test_legacy_fixed_refresh_cli_help_remains_separate(tmp_path, monkeypatch, capsys):
    output = _parse_finding_cli(tmp_path, monkeypatch, capsys, ["refresh-proof", "--help"], 0)
    assert output.err == ""
    assert "--evidence" in output.out
    for flag in ("--green", "--reason", "--dry-run", "--apply", "--decision", "--plan-hash"):
        assert flag not in output.out


@pytest.mark.parametrize("shape", ["pending", "unknown", "directory-member", "file", "symlink", "broken-symlink"])
def test_preview_refuses_pending_or_invalid_journal_without_writes(tmp_path, shape):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import preview_terminal_proof

    root = tmp_path / ".harness"
    root.mkdir()
    journal = root / ".transactions"
    if shape == "file":
        journal.write_bytes(b"unknown")
    elif shape in {"symlink", "broken-symlink"}:
        target = tmp_path / "outside"
        if shape == "symlink":
            target.mkdir()
        journal.symlink_to(target, target_is_directory=True)
    else:
        journal.mkdir()
        if shape == "directory-member":
            (journal / "unknown").mkdir()
        else:
            (journal / ("operation.json" if shape == "pending" else ".unknown")).write_bytes(b"keep")
    before = tree_snapshot(tmp_path)
    with pytest.raises(ProofHistoryError, match="^TRANSACTION_RECOVERY_REQUIRED$"):
        preview_terminal_proof(root, "FND-001", "green.json", ("closure.json",), reason="Preview only")
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("present", [False, True])
def test_preview_pending_observation_is_readonly_for_absent_or_empty_directory(tmp_path, present):
    from harness.proof_maintenance import _pending_observation

    root = tmp_path / ".harness"
    root.mkdir()
    directory = root / ".transactions"
    if present:
        directory.mkdir()
    before = tree_snapshot(tmp_path)
    observed = _pending_observation(root)
    assert tree_snapshot(tmp_path) == before
    if present:
        assert observed["identity"] == [directory.stat().st_dev, directory.stat().st_ino]
    else:
        assert observed is None


@pytest.mark.parametrize("change", ["replace-empty", "insert-unknown"])
def test_preview_pending_observation_rejects_race_without_changing_unknown_objects(tmp_path, monkeypatch, change):
    from harness import source_access
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _pending_observation

    root = tmp_path / ".harness"
    root.mkdir()
    directory = root / ".transactions"
    directory.mkdir()
    original_members = source_access.members
    changed_tree = None

    def competing_writer(path, pattern):
        nonlocal changed_tree
        if path == directory and changed_tree is None:
            if change == "replace-empty":
                directory.rename(root / ".previous-journal")
                directory.mkdir()
            else:
                (directory / "unknown.json").write_bytes(b"must remain")
            changed_tree = tree_snapshot(tmp_path)
        return original_members(path, pattern)

    monkeypatch.setattr(source_access, "members", competing_writer)
    with pytest.raises(ProofHistoryError, match="^TRANSACTION_RECOVERY_REQUIRED$"):
        _pending_observation(root)
    assert changed_tree is not None
    assert tree_snapshot(tmp_path) == changed_tree


@pytest.mark.parametrize(("damage", "code"), [
    ("stale-green", "EVIDENCE_WORKSPACE_STALE"),
    ("stale-closure", "EVIDENCE_WORKSPACE_STALE"),
    ("duplicate-closure", "BATCH_EVIDENCE_DUPLICATE"),
    ("foreign-task", "FINDING_TASK_MISMATCH"),
])
def test_preview_rejects_current_proof_mismatches_without_writes(terminal_candidate, damage, code):
    from harness.evidence_validator import EvidenceValidationError
    from harness.proof_history import ProofHistoryError

    root, green, closure, path = terminal_candidate
    finding = yaml.safe_load(path.read_bytes())
    if damage == "stale-green":
        green = finding["regression_test"]["green_evidence"]
    elif damage == "stale-closure":
        closure = tuple(row["ref"] for row in finding["closure_evidence"]["receipts"])
    elif damage == "duplicate-closure":
        closure = (closure[0], closure[0])
    else:
        finding["task_id"] = "TASK-999"
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
    before = tree_snapshot(root.parent)
    with pytest.raises((ProofHistoryError, EvidenceValidationError), match="^" + code + "$"):
        preview(root, green, closure, reason="Must reject mismatched current facts")
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize(("change", "code"), [
    ("same-bytes-new-inode", "PROOF_HISTORY_CHANGED"),
    ("impact-content", "PROOF_HISTORY_CHANGED"),
    ("new-pending", "TRANSACTION_RECOVERY_REQUIRED"),
])
def test_preview_final_recheck_rejects_competing_source_changes(terminal_candidate, monkeypatch, change, code):
    from harness import proof_history

    root, green, closure, finding_path = terminal_candidate
    original_hash = proof_history._maintenance_preview_sha256
    after_writer = None

    def competing_writer(plan):
        nonlocal after_writer
        digest = original_hash(plan)
        assert after_writer is None
        if change == "same-bytes-new-inode":
            raw = finding_path.read_bytes()
            inode = finding_path.stat().st_ino
            finding_path.rename(root / ".saved-original-finding")
            finding_path.write_bytes(raw)
            assert finding_path.stat().st_ino != inode
        elif change == "impact-content":
            path = root / "impact.yaml"
            path.write_bytes(path.read_bytes() + b"\n# concurrent edit\n")
        else:
            (root / ".transactions/unknown.json").write_bytes(b"do not recover or remove")
        after_writer = tree_snapshot(root.parent)
        return digest

    monkeypatch.setattr(proof_history, "_maintenance_preview_sha256", competing_writer)
    with pytest.raises(proof_history.ProofHistoryError, match="^" + code + "$"):
        preview(root, green, closure, reason="A preview must not adopt changed sources")
    assert after_writer is not None
    assert tree_snapshot(root.parent) == after_writer


def test_preview_single_closure_preserves_format_and_original_provenance(terminal_candidate):
    from harness.evidence_validator import validate_evidence
    from harness.workspace import snapshot

    root, green, _, path = terminal_candidate
    finding = yaml.safe_load(path.read_bytes())
    old_ref = finding.pop("closure_evidence")["receipts"][0]["ref"]
    finding["evidence"] = old_ref
    path.write_text(yaml.safe_dump(finding, sort_keys=False))
    # Genuine current related receipt covering both files, not a combined or
    # edited execution record. Old legacy single proof need not cover today.
    old_receipts = {p.name: (p.read_bytes(), p.stat().st_ino)
                    for p in (root / "evidence").glob("*.json")}
    command = shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          "tests/test_x.py", "tests/test_y.py"])
    collected = cli(root.parent, "evidence", "run", "--type", "unit_test", "--scope", "related",
                    "--covered-test", "tests/test_x.py", "--covered-test", "tests/test_y.py",
                    "--command", command)
    assert collected.returncode == 0, collected.stdout + collected.stderr
    created = set(p.name for p in (root / "evidence").glob("*.json")) - set(old_receipts)
    assert len(created) == 1
    ref = created.pop()
    current = snapshot(root.parent)
    validate_evidence(json.loads((root / "evidence" / ref).read_bytes()), current_head=current.head,
                      current_workspace=current.fingerprint, expected_success=True, require_test_execution=True)
    before = tree_snapshot(root.parent)
    result = preview(root, green, (ref,), reason="Single closure, no format migration")
    plan = result["plan"]
    assert plan["proof_kind"] == "single"
    assert [row["ref"] for row in plan["old_closure"]] == [old_ref]
    assert [row["ref"] for row in plan["new_closure"]] == [ref]
    assert finding["regression_test"]["red_evidence"] in [row["ref"] for row in plan["registered_receipts"]]
    assert tree_snapshot(root.parent) == before
    for name, (raw, inode) in old_receipts.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode


def test_preview_registered_history_reuses_origin_and_complete_prefix_without_writes(registered_native_history):
    from harness.proof_maintenance import preview_terminal_proof

    root, finding, events, grants, head = registered_native_history
    # P003 fixture supplies authorized synthetic two-round history with real
    # receipts. Keep its actual directory inode; copying would break binding.
    # Only arrange current synthetic documents, then restore exact raw bytes
    # on same inodes so the shared fixture's immutable teardown still checks.
    path = root / "findings/fnd-001.yaml"
    paths = [path, root / "current-task.yaml", root / "impact.yaml"]
    originals = {p: (p.read_bytes(), p.stat().st_ino) for p in paths}
    try:
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
        task = yaml.safe_load(originals[root / "current-task.yaml"][0])
        task["state"] = "VERIFYING"
        (root / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
        impact = yaml.safe_load(originals[root / "impact.yaml"][0])
        impact["impact"]["required_tests"] = grants[-1]["preview"]["required_tests"]
        (root / "impact.yaml").write_text(yaml.safe_dump(impact, sort_keys=False))
        before = tree_snapshot(root)
        closure = tuple(row["ref"] for row in reversed(events[-1]["new_closure"]))
        result = preview_terminal_proof(root, "FND-001", finding["regression_test"]["green_evidence"],
                                        closure, reason="Next preview preserves registered history")
        plan = result["plan"]
        info = (root / "proof-maintenance").stat()
        assert plan["directory_before"] == {"state": "existing", "device": info.st_dev, "inode": info.st_ino}
        assert plan["target_head"] == head
        assert plan["origin"] == finding["proof_maintenance"]["origin"]
        assert plan["prior_events"] == finding["proof_maintenance"]["events"]
        assert plan["registered_receipts"] == events[0]["registered_receipts"]
        assert plan["previous_regression_file_sha256"] == grants[-1]["preview"]["regression_file_sha256"]
        assert plan["old_green"] == plan["new_green"] == events[-1]["new_green"]
        assert plan["old_closure"] == plan["new_closure"] == events[-1]["new_closure"]
        assert plan["proof_kind"] == events[-1]["proof_kind"]
        assert plan["operation_id"] not in {event["operation_id"] for event in events}
        assert tree_snapshot(root) == before
    finally:
        for selected, (raw, inode) in originals.items():
            selected.write_bytes(raw)
            assert selected.stat().st_ino == inode


@pytest.mark.parametrize("shape", ["file", "symlink", "broken-symlink"])
def test_preview_maintenance_directory_type_refusal_is_readonly(tmp_path, shape):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _directory_before

    root = tmp_path / ".harness"
    root.mkdir()
    directory = root / "proof-maintenance"
    if shape == "file":
        directory.write_bytes(b"unknown owner")
    else:
        target = tmp_path / "outside"
        if shape == "symlink":
            target.mkdir()
            (target / "private.json").write_bytes(b"must not be adopted")
        directory.symlink_to(target, target_is_directory=True)
    before = tree_snapshot(tmp_path)
    with pytest.raises(ProofHistoryError, match="^PROOF_DIRECTORY_PRECONDITION_CHANGED$"):
        _directory_before(root)
    assert tree_snapshot(tmp_path) == before


def test_preview_refuses_directory_created_after_initial_observation(terminal_candidate, monkeypatch):
    from harness import proof_history

    root, green, closure, _ = terminal_candidate
    original_hash = proof_history._maintenance_preview_sha256
    after_writer = None

    def competing_writer(plan):
        nonlocal after_writer
        digest = original_hash(plan)
        assert plan["directory_before"] == {"state": "absent"}
        directory = root / "proof-maintenance"
        directory.mkdir()
        (directory / "unknown.json").write_bytes(b"keep competing content")
        after_writer = tree_snapshot(root.parent)
        return digest

    monkeypatch.setattr(proof_history, "_maintenance_preview_sha256", competing_writer)
    with pytest.raises(proof_history.ProofHistoryError, match="^PROOF_DIRECTORY_PRECONDITION_CHANGED$"):
        preview(root, green, closure, reason="Do not adopt a directory created during preview")
    assert after_writer is not None
    assert tree_snapshot(root.parent) == after_writer


def test_preview_registered_history_rejects_same_event_bytes_in_replacement_directory(registered_native_history, tmp_path):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import preview_terminal_proof

    root, finding, events, grants, _ = registered_native_history
    path = root / "findings/fnd-001.yaml"
    paths = [path, root / "current-task.yaml", root / "impact.yaml"]
    originals = {p: (p.read_bytes(), p.stat().st_ino) for p in paths}
    directory = root / "proof-maintenance"
    original_identity = (directory.stat().st_dev, directory.stat().st_ino)
    original_directory = tmp_path / "original-event-directory"
    retained_replacement = tmp_path / "retained-replacement-directory"
    try:
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
        task = yaml.safe_load(originals[root / "current-task.yaml"][0])
        task["state"] = "VERIFYING"
        (root / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
        impact = yaml.safe_load(originals[root / "impact.yaml"][0])
        impact["impact"]["required_tests"] = grants[-1]["preview"]["required_tests"]
        (root / "impact.yaml").write_text(yaml.safe_dump(impact, sort_keys=False))
        directory.rename(original_directory)
        directory.mkdir()
        assert (directory.stat().st_dev, directory.stat().st_ino) != original_identity
        # Exact referenced event bytes, not a rewritten history or new grant.
        for entry in finding["proof_maintenance"]["events"]:
            name = Path(entry["ref"]).name
            (directory / name).write_bytes((original_directory / name).read_bytes())
        before = tree_snapshot(root)
        retained_before = tree_snapshot(original_directory)
        with pytest.raises(ProofHistoryError, match="^PROOF_DIRECTORY_PRECONDITION_CHANGED$"):
            preview_terminal_proof(root, "FND-001", finding["regression_test"]["green_evidence"],
                                    tuple(row["ref"] for row in events[-1]["new_closure"]),
                                    reason="Equal event bytes cannot authorize directory replacement")
        assert tree_snapshot(root) == before
        assert tree_snapshot(original_directory) == retained_before
    finally:
        if original_directory.exists():
            directory.rename(retained_replacement)
            original_directory.rename(directory)
            assert (directory.stat().st_dev, directory.stat().st_ino) == original_identity
        for selected, (raw, inode) in originals.items():
            selected.write_bytes(raw)
            assert selected.stat().st_ino == inode


def test_preview_current_impact_cannot_be_replaced_by_latest_history_grant(registered_native_history):
    from harness.evidence_validator import EvidenceValidationError, validate_evidence
    from harness.proof_history import validate_registered_history
    from harness.proof_maintenance import preview_terminal_proof
    from harness.workspace import snapshot

    root, finding, events, grants, head = registered_native_history
    path = root / "findings/fnd-001.yaml"
    paths = [path, root / "current-task.yaml", root / "impact.yaml"]
    originals = {p: (p.read_bytes(), p.stat().st_ino) for p in paths}
    try:
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
        task = yaml.safe_load(originals[root / "current-task.yaml"][0])
        task["state"] = "VERIFYING"
        (root / "current-task.yaml").write_text(yaml.safe_dump(task, sort_keys=False))
        historical_required = grants[-1]["preview"]["required_tests"]
        # The file really exists and contains both original nodes. This is a
        # newly required full-file selector, NOT a fabricated new test/node or
        # an edited covered_tests claim. Current validator keeps exact sets.
        additional = "tests/test_x.py"
        assert (root.parent / additional).is_file()
        assert additional not in historical_required
        impact = yaml.safe_load(originals[root / "impact.yaml"][0])
        impact["impact"]["required_tests"] = sorted([*historical_required, additional])
        (root / "impact.yaml").write_text(yaml.safe_dump(impact, sort_keys=False))
        before = tree_snapshot(root)
        history = validate_registered_history(root, finding, current_head=head)
        assert history["grants"][-1]["preview"]["required_tests"] == historical_required
        current = snapshot(root.parent)
        assert current.head == head
        green = finding["regression_test"]["green_evidence"]
        validate_evidence(json.loads((root / "evidence" / green).read_bytes()),
                          current_head=head, current_workspace=current.fingerprint,
                          expected_success=True, require_test_execution=True,
                          finding_id="FND-001", test_id=finding["regression_test"]["path"])
        covered = set()
        for member in events[-1]["new_closure"]:
            record = json.loads((root / "evidence" / member["ref"]).read_bytes())
            validate_evidence(record, current_head=head, current_workspace=current.fingerprint,
                              expected_success=True, require_test_execution=True)
            covered.update(record["covered_tests"])
        assert set(historical_required) <= covered
        assert additional not in covered
        assert not set(impact["impact"]["required_tests"]) <= covered
        with pytest.raises(EvidenceValidationError, match="^RELATED_TEST_COVERAGE_MISSING$"):
            preview_terminal_proof(root, "FND-001", green,
                                    tuple(member["ref"] for member in events[-1]["new_closure"]),
                                    reason="Historical coverage must not override actual current impact")
        assert validate_registered_history(root, finding, current_head=head)["grants"] == history["grants"]
        assert tree_snapshot(root) == before
    finally:
        for selected, (raw, inode) in originals.items():
            selected.write_bytes(raw)
            assert selected.stat().st_ino == inode


@pytest.mark.parametrize(("case", "code"), [
    ("wrong-finding", "FINDING_SUBJECT_MISMATCH"),
    ("wrong-node", "REGRESSION_TEST_MISMATCH"),
    ("failed-execution", "EVIDENCE_RESULT_MISMATCH"),
])
def test_preview_rejects_fresh_native_proof_for_wrong_subject_node_or_result(terminal_candidate, case, code):
    from harness.evidence_validator import EvidenceValidationError, validate_evidence
    from harness.workspace import snapshot

    root, _, closure, _ = terminal_candidate
    old_receipts = {p.name: (p.read_bytes(), p.stat().st_ino)
                    for p in (root / "evidence").glob("*.json")}
    finding_id = "FND-999" if case == "wrong-finding" else "FND-001"
    node = "tests/test_y.py::test_y" if case == "wrong-node" else "tests/test_x.py::test_x"
    successful = case != "failed-execution"
    command = shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", node])
    if not successful:
        command = "HARNESS_FINDING_RED=1 " + command
    current = snapshot(root.parent)
    result = cli(root.parent, "evidence", "run", "--type", "unit_test", "--scope", "related",
                 "--finding", finding_id, "--test", node, "--phase", "green" if successful else "red",
                 "--covered-test", node, "--command", command)
    assert result.returncode == 0, result.stdout + result.stderr
    created = set(p.name for p in (root / "evidence").glob("*.json")) - set(old_receipts)
    assert len(created) == 1
    ref = created.pop()
    record = json.loads((root / "evidence" / ref).read_bytes())
    # Validate actual captured facts first. Collector exit0 is persistence,
    # not proof of success; failed case is a genuine assertion RED receipt.
    validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
                      expected_success=successful, require_test_execution=True,
                      finding_id=finding_id, test_id=node)
    assert snapshot(root.parent) == current
    assert record["workspace_fingerprint"] == record["workspace_fingerprint_after"] == current.fingerprint
    runs = record["test_execution"]["runs"]
    assert len(runs) == 1
    run = runs[0]
    assert run["collected"] == [node] and run["errors"] == 0 and run["skipped"] == []
    if successful:
        assert run["exit_code"] == 0 and run["passed"] == [node]
        assert run["failed"] == run["assertion_failures"] == []
    else:
        assert run["exit_code"] == 1 and run["passed"] == []
        assert run["failed"] == run["assertion_failures"] == [node]
    before = tree_snapshot(root.parent)
    with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
        preview(root, ref, closure, reason="Fresh execution still needs exact Finding, node and success")
    assert tree_snapshot(root.parent) == before
    for name, (raw, inode) in old_receipts.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode


@pytest.mark.parametrize(("damage", "code"), [
    ("missing-execution", "EVIDENCE_TEST_EXECUTION_INVALID"),
    ("incomplete-results", "EVIDENCE_TEST_EXECUTION_INVALID"),
    ("closure-hardlink-alias", "BATCH_EVIDENCE_DUPLICATE"),
])
def test_preview_rejects_unproven_execution_and_physical_aliases_without_touching_receipts(terminal_candidate, damage, code):
    from harness.evidence_validator import EvidenceValidationError, validate_evidence
    from harness.proof_history import ProofHistoryError
    from harness.workspace import snapshot

    root, green, closure, _ = terminal_candidate
    originals = {p.name: (p.read_bytes(), p.stat().st_ino)
                 for p in (root / "evidence").glob("*.json")}
    current = snapshot(root.parent)
    original_green = json.loads((root / "evidence" / green).read_bytes())
    validate_evidence(original_green, current_head=current.head, current_workspace=current.fingerprint,
                      expected_success=True, require_test_execution=True,
                      finding_id="FND-001", test_id="tests/test_x.py::test_x")
    # Explicit negative data only: never edit a native receipt or call these
    # derivatives genuine execution proof, nor reuse them as origin sources.
    derivative = root / "evidence/negative-preview-input.json"
    assert not os.path.lexists(derivative)
    if damage == "closure-hardlink-alias":
        source = root / "evidence" / closure[0]
        os.link(source, derivative)
        assert source.stat().st_ino == derivative.stat().st_ino
        closure = (closure[0], derivative.name)
    else:
        invalid = json.loads((root / "evidence" / green).read_bytes())
        if damage == "missing-execution":
            invalid.pop("test_execution")
        else:
            runs = invalid["test_execution"]["runs"]
            assert len(runs) == 1 and runs[0]["collected"] and runs[0]["passed"]
            runs[0]["passed"] = []
        derivative.write_text(json.dumps(invalid))
        green = derivative.name
    assert snapshot(root.parent) == current
    before = tree_snapshot(root.parent)
    with pytest.raises((EvidenceValidationError, ProofHistoryError), match="^" + code + "$"):
        preview(root, green, closure, reason="Reject incomplete execution or physical duplicates")
    assert tree_snapshot(root.parent) == before
    for name, (raw, inode) in originals.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode


@pytest.mark.parametrize("approval", ["missing", "truthy-integer", "blank-timestamp"])
def test_cli_preview_critical_refusal_preserves_code_and_masks_payload_without_writes(terminal_candidate, monkeypatch, capsys, approval):
    from harness.cli import main

    root, green, closure, path = terminal_candidate
    finding = yaml.safe_load(path.read_bytes())
    finding["severity"] = "critical"
    finding["scenario"] = "PRIVATE_SCENARIO_SENTINEL_DO_NOT_LOG"
    finding["credential_note"] = "PRIVATE_CREDENTIAL_SENTINEL_DO_NOT_LOG"
    if approval == "missing":
        finding.pop("closure", None)
    else:
        finding["closure"] = {"mode": "related", "critical_related_approved": True,
                              "source": "user", "approved_at": "2026-11-02T00:00:00+00:00"}
        if approval == "truthy-integer":
            finding["closure"]["critical_related_approved"] = 1
        else:
            finding["closure"]["approved_at"] = " \t\n "
    path.write_text(yaml.safe_dump(finding, sort_keys=False))
    raw_finding = path.read_bytes()
    monkeypatch.chdir(root.parent)
    before = tree_snapshot(root.parent)
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", "PRIVATE_REASON_SENTINEL_DO_NOT_LOG", "--dry-run", "--json"]
    for ref in closure:
        arguments += ["--evidence", ref]
    code = main(arguments)
    output = capsys.readouterr()
    assert code == 2
    assert output.out == ""
    assert output.err == "FINDING_PROOF_MAINTENANCE_INVALID: CRITICAL_RELATED_APPROVAL_REQUIRED\n"
    for forbidden in ("Traceback", "PRIVATE_SCENARIO_SENTINEL_DO_NOT_LOG",
                      "PRIVATE_CREDENTIAL_SENTINEL_DO_NOT_LOG", "PRIVATE_REASON_SENTINEL_DO_NOT_LOG",
                      str(root), green, *closure):
        assert forbidden not in output.out + output.err
    assert tree_snapshot(root.parent) == before
    assert path.read_bytes() == raw_finding


@pytest.mark.parametrize("change", ["task-content", "receipt-same-bytes-new-inode", "whole-regression-file"])
def test_preview_final_recheck_rejects_task_receipt_and_whole_file_changes(terminal_candidate, monkeypatch, change):
    from harness import proof_history

    root, green, closure, finding_path = terminal_candidate
    original_hash = proof_history._maintenance_preview_sha256
    after_writer = None
    changed_source = None
    retained_original = None
    original_receipt_identity = None

    def competing_writer(plan):
        nonlocal after_writer, changed_source, retained_original, original_receipt_identity
        digest = original_hash(plan)
        assert after_writer is None
        if change == "task-content":
            changed_source = root / "current-task.yaml"
            changed_source.write_bytes(changed_source.read_bytes() + b"\n# concurrent task edit\n")
        elif change == "receipt-same-bytes-new-inode":
            changed_source = root / "evidence" / green
            raw = changed_source.read_bytes()
            info = changed_source.stat()
            original_receipt_identity = (info.st_dev, info.st_ino, raw)
            retained_original = root / ".competing-original-receipt"
            assert not os.path.lexists(retained_original)
            changed_source.rename(retained_original)
            changed_source.write_bytes(raw)
            assert changed_source.stat().st_ino != info.st_ino
        else:
            finding = yaml.safe_load(finding_path.read_bytes())
            filename = finding["regression_test"]["path"].split("::", 1)[0]
            changed_source = root.parent / filename
            raw = changed_source.read_bytes()
            assert plan["regression_file_sha256"] == "sha256:" + hashlib.sha256(raw).hexdigest()
            # A comment outside the selected node still changes WHOLE file.
            changed_source.write_bytes(raw + b"\n# concurrent change outside test_x\n")
        after_writer = tree_snapshot(root.parent)
        return digest

    monkeypatch.setattr(proof_history, "_maintenance_preview_sha256", competing_writer)
    with pytest.raises(proof_history.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$"):
        preview(root, green, closure, reason="A final reread must not adopt concurrent source facts")
    assert changed_source is not None and after_writer is not None
    assert tree_snapshot(root.parent) == after_writer
    if retained_original is not None:
        info = retained_original.stat()
        assert (info.st_dev, info.st_ino, retained_original.read_bytes()) == original_receipt_identity
        assert changed_source.read_bytes() == retained_original.read_bytes()


@pytest.mark.parametrize("extra", [0, 1])
def test_preview_finding_raw_size_boundary_uses_actual_one_mib_limit(terminal_candidate, extra):
    from harness.proof_history import ProofHistoryError

    root, green, closure, path = terminal_candidate
    original = path.read_bytes()
    size = 1024 * 1024 + extra
    assert len(original) + 2 < size
    # A YAML comment pads raw bytes without changing semantic Finding facts.
    padded = original + b"\n#" + b"x" * (size - len(original) - 2)
    assert len(padded) == size
    assert yaml.safe_load(padded) == yaml.safe_load(original)
    path.write_bytes(padded)
    before = tree_snapshot(root.parent)
    if extra:
        with pytest.raises(ProofHistoryError, match="^PROOF_PAYLOAD_LIMIT$"):
            preview(root, green, closure, reason="Reject one byte over Finding quota")
    else:
        result = preview(root, green, closure, reason="Exact raw Finding quota is allowed")
        assert result["plan"]["before_finding_sha256"] == "sha256:" + hashlib.sha256(padded).hexdigest()
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("extra", [0, 1])
def test_preview_closure_raw_size_boundary_uses_actual_four_mib_limit(terminal_candidate, extra):
    from harness.proof_history import ProofHistoryError

    root, green, closure, _ = terminal_candidate
    originals = {p.name: (p.read_bytes(), p.stat().st_ino)
                 for p in (root / "evidence").glob("*.json")}
    original = (root / "evidence" / closure[0]).read_bytes()
    size = 4 * 1024 * 1024 + extra
    assert len(original) < size
    # Separate explicit boundary input, not a newly collected native receipt.
    # JSON whitespace preserves the original real execution facts. Original
    # receipt raw bytes/inode remain untouched and this is never an origin.
    padded = original + b" " * (size - len(original))
    assert len(padded) == size and json.loads(padded) == json.loads(original)
    derivative = root / "evidence/boundary-closure-input.json"
    assert not os.path.lexists(derivative)
    derivative.write_bytes(padded)
    inputs = (derivative.name, closure[1])
    before = tree_snapshot(root.parent)
    if extra:
        with pytest.raises(ProofHistoryError, match="^BATCH_EVIDENCE_LIMIT$"):
            preview(root, green, inputs, reason="Reject one byte over per-member quota")
    else:
        result = preview(root, green, inputs, reason="Exact raw closure member quota is allowed")
        selected = next(row for row in result["plan"]["new_closure"] if row["ref"] == derivative.name)
        assert selected["sha256"] == "sha256:" + hashlib.sha256(padded).hexdigest()
    assert tree_snapshot(root.parent) == before
    for name, (raw, inode) in originals.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode


@pytest.mark.parametrize("extra", [0, 1])
def test_preview_total_closure_raw_size_boundary_uses_actual_sixteen_mib_limit(terminal_candidate, extra):
    from harness.proof_history import ProofHistoryError

    root, green, closure, _ = terminal_candidate
    originals = {p.name: (p.read_bytes(), p.stat().st_ino)
                 for p in (root / "evidence").glob("*.json")}
    raws = [(root / "evidence" / ref).read_bytes() for ref in closure]
    member_limit = 4 * 1024 * 1024
    tail = len(raws[0])
    sizes = [member_limit, member_limit, member_limit, member_limit - tail + extra, tail]
    assert sum(sizes) == 16 * 1024 * 1024 + extra
    assert all(0 < size <= member_limit for size in sizes)
    references = []
    identities = set()
    covered = set()
    for index, size in enumerate(sizes):
        raw = raws[index % len(raws)]
        assert len(raw) <= size
        path = root / "evidence" / f"boundary-total-member-{index}.json"
        assert not os.path.lexists(path)
        # Explicit quota inputs preserving actual execution facts, NOT five
        # newly collected or independent executions; no origin enrollment.
        padded = raw + b" " * (size - len(raw))
        path.write_bytes(padded)
        record = json.loads(padded)
        assert record == json.loads(raw) and path.stat().st_size == size
        identities.add((path.stat().st_dev, path.stat().st_ino))
        covered.update(record["covered_tests"])
        references.append(path.name)
    assert len(identities) == len(references) == 5
    assert {"tests/test_x.py", "tests/test_y.py"} <= covered
    before = tree_snapshot(root.parent)
    if extra:
        with pytest.raises(ProofHistoryError, match="^BATCH_EVIDENCE_LIMIT$"):
            preview(root, green, tuple(references), reason="Reject total raw closure quota plus one")
    else:
        result = preview(root, green, tuple(reversed(references)), reason="Exact total raw closure quota is allowed")
        members = result["plan"]["new_closure"]
        assert [row["ref"] for row in members] == sorted(references)
        for row in members:
            assert row["sha256"] == "sha256:" + hashlib.sha256((root / "evidence" / row["ref"]).read_bytes()).hexdigest()
    assert tree_snapshot(root.parent) == before
    for name, (raw, inode) in originals.items():
        assert (root / "evidence" / name).read_bytes() == raw
        assert (root / "evidence" / name).stat().st_ino == inode


@pytest.mark.parametrize("maintenance", [pytest.param(None, id="null"), pytest.param({"version": 1}, id="incomplete")])
def test_preview_malformed_maintenance_never_falls_back_to_legacy(terminal_candidate, monkeypatch, maintenance):
    from harness import proof_history

    root, green, closure, path = terminal_candidate
    finding = yaml.safe_load(path.read_bytes())
    finding["proof_maintenance"] = maintenance
    path.write_text(yaml.safe_dump(finding, sort_keys=False))
    before = tree_snapshot(root.parent)

    def forbidden_legacy_registration(*args, **kwargs):
        raise AssertionError("Malformed maintenance must never enter legacy registration")

    monkeypatch.setattr(proof_history, "_registered_origin_receipts", forbidden_legacy_registration)
    with pytest.raises(proof_history.ProofHistoryError, match="^PROOF_MAINTENANCE_INPUT_INVALID$"):
        preview(root, green, closure, reason="Present malformed maintenance is not a legacy Finding")
    assert tree_snapshot(root.parent) == before


@pytest.fixture
def current_maintenance_decision(terminal_candidate):
    from harness.decision import accept, propose

    root, green, closure, path = terminal_candidate
    result = preview(root, green, closure, reason="Exact selected snapshot, not permission to publish")
    grant = {"version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": result["plan"],
             "preview_sha256": result["plan_hash"]}
    body = {"topic": "Synthetic current maintenance input", "question": "Select exact preview?",
            "context": ["Disposable authorization reader fixture, never Task120"],
            "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": grant},
                        {"id": "keep", "description": "No maintenance"}],
            "recommendation": {"option": "maintain", "reasons": ["Fixture review"], "tradeoffs": []},
            "scope": ["FND-001"], "constraints": []}
    selected = propose(root, body)
    accepted = accept(root, selected["id"], "maintain", "accepted_recommendation")
    # A legitimate unrelated indexed Decision must not make selected lookup
    # fail or require a directory-wide completeness scan.
    unrelated = propose(root, {**body, "topic": "Unrelated synthetic choice"})
    accept(root, unrelated["id"], "keep", "user_override")
    return root, green, closure, result, accepted["id"], path


@pytest.mark.parametrize("damage", ["missing-decision", "wrong-record-task", "selected-index-sha"])
def test_apply_authority_cli_refuses_current_record_or_index_without_publication(current_maintenance_decision, monkeypatch, capsys, damage):
    from harness.cli import main

    root, green, closure, result, decision_id, _ = current_maintenance_decision
    if damage == "missing-decision":
        decision_id = "DEC-999999"
    elif damage == "wrong-record-task":
        path = root / "decisions" / (decision_id + ".yaml")
        record = yaml.safe_load(path.read_bytes())
        record["task_id"] = "TASK-999"
        path.write_text(yaml.safe_dump(record, sort_keys=False))
    else:
        path = root / "decisions/index.yaml"
        index = yaml.safe_load(path.read_bytes())
        assert len(index["decisions"]) >= 2
        selected = next(row for row in index["decisions"] if row["id"] == decision_id)
        selected["sha256"] = "sha256:" + "0" * 64
        path.write_text(yaml.safe_dump(index, sort_keys=False))
    monkeypatch.chdir(root.parent)
    before = tree_snapshot(root.parent)
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", result["plan"]["reason"], "--apply", "--operation-id", result["operation_id"],
                 "--plan-hash", result["plan_hash"], "--decision", decision_id]
    for ref in closure:
        arguments += ["--evidence", ref]
    code = main(arguments)
    output = capsys.readouterr()
    assert tree_snapshot(root.parent) == before
    assert code == 2 and output.out == ""
    assert output.err == "PROOF_MAINTENANCE_GRANT_INVALID\n"
    assert "Traceback" not in output.err and "COMMITTED" not in output.err
    assert not (root / "proof-maintenance").exists()


def test_current_authority_consumer_accepts_selected_multirow_index_without_scanning(current_maintenance_decision, monkeypatch):
    from harness import decision, source_access
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _read_current_maintenance_authority

    root, _, _, result, decision_id, _ = current_maintenance_decision
    index = yaml.safe_load((root / "decisions/index.yaml").read_bytes())
    assert len(index["decisions"]) == 2
    original_members = source_access.members

    def no_decision_discovery(path, pattern):
        assert path != root / "decisions", "Selected lookup must not enumerate Decision directory"
        return original_members(path, pattern)

    def forbidden_index_repair_or_scan(*args, **kwargs):
        raise AssertionError("Use exact selected record/index snapshots, not global scan or repair")

    monkeypatch.setattr(source_access, "members", no_decision_discovery)
    for name in ("load_decision_index", "load_decisions", "ensure_decision_index", "reindex"):
        monkeypatch.setattr(decision, name, forbidden_index_repair_or_scan)
    before = tree_snapshot(root.parent)
    facts = _read_current_maintenance_authority(root, "FND-001", decision_id,
                                               result["operation_id"], result["plan_hash"])
    assert set(facts) == {"decision_id", "option", "sha256", "grant", "sources", "identities"}
    assert facts["decision_id"] == decision_id and facts["option"] == "maintain"
    assert facts["grant"]["preview"] == result["plan"]
    expected_paths = {"current-task.yaml", "decisions/" + decision_id + ".yaml", "decisions/index.yaml"}
    assert set(facts["sources"]) == set(facts["identities"]) == expected_paths
    for name, raw in facts["sources"].items():
        assert (root / name).read_bytes() == raw
        info = (root / name).stat()
        assert facts["identities"][name] == [info.st_dev, info.st_ino]
    assert facts["sha256"] == "sha256:" + hashlib.sha256(facts["sources"]["decisions/" + decision_id + ".yaml"]).hexdigest()
    # Correct carrier is not authority for another Finding, operation or hash.
    for fid, operation, digest in [("FND-999", result["operation_id"], result["plan_hash"]),
                                    ("FND-001", "f" * 32, result["plan_hash"]),
                                    ("FND-001", result["operation_id"], "sha256:" + "f" * 64)]:
        with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_PREVIEW_MISMATCH$"):
            _read_current_maintenance_authority(root, fid, decision_id, operation, digest)
    assert tree_snapshot(root.parent) == before


def test_apply_with_valid_carrier_still_requires_matching_request_facts(current_maintenance_decision, monkeypatch, capsys):
    from harness import publication_owned_directory
    from harness.cli import main

    root, green, closure, result, decision_id, _ = current_maintenance_decision

    def forbidden_prepare(*args, **kwargs):
        raise AssertionError("A valid carrier cannot authorize a different request reason")

    monkeypatch.setattr(publication_owned_directory, "prepare_owned_directory", forbidden_prepare)
    monkeypatch.chdir(root.parent)
    before = tree_snapshot(root.parent)
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", result["plan"]["reason"], "--apply", "--operation-id", result["operation_id"],
                 "--plan-hash", result["plan_hash"], "--decision", decision_id]
    for ref in closure:
        arguments += ["--evidence", ref]
    arguments[arguments.index("--reason") + 1] += " changed"
    code = main(arguments)
    output = capsys.readouterr()
    assert code == 2 and output.out == ""
    assert output.err == "PROOF_MAINTENANCE_PREVIEW_MISMATCH\n"
    assert tree_snapshot(root.parent) == before
    assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("boundary", ["decision-over-limit", "index-over-four-mib"])
def test_current_authority_limits_selected_raw_bytes_but_does_not_cap_index(current_maintenance_decision, monkeypatch, boundary):
    from harness import proof_history
    from harness.proof_maintenance import _read_current_maintenance_authority

    root, _, _, result, decision_id, _ = current_maintenance_decision
    name = "decisions/" + decision_id + ".yaml" if boundary == "decision-over-limit" else "decisions/index.yaml"
    path = root / name
    raw = path.read_bytes()
    size = 4 * 1024 * 1024 + 1
    assert len(raw) + 2 < size
    path.write_bytes(raw + b"\n#" + b"x" * (size - len(raw) - 2))
    assert path.stat().st_size == size
    original_decoder = proof_history._history_snapshot_document

    def enforce_read_before_decode(content, *, code):
        if boundary == "decision-over-limit":
            assert len(content) <= 4 * 1024 * 1024, "Oversized selected Decision must not reach decoder"
        return original_decoder(content, code=code)

    monkeypatch.setattr(proof_history, "_history_snapshot_document", enforce_read_before_decode)
    before = tree_snapshot(root.parent)
    if boundary == "decision-over-limit":
        with pytest.raises(proof_history.ProofHistoryError, match="^PROOF_PAYLOAD_LIMIT$"):
            _read_current_maintenance_authority(root, "FND-001", decision_id,
                                                result["operation_id"], result["plan_hash"])
    else:
        facts = _read_current_maintenance_authority(root, "FND-001", decision_id,
                                                   result["operation_id"], result["plan_hash"])
        assert len(facts["sources"]["decisions/index.yaml"]) == size
        assert facts["grant"]["preview"] == result["plan"]
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("damage", ["duplicate-id", "missing-selected-row"])
def test_current_authority_rejects_ambiguous_or_missing_selected_index_row(current_maintenance_decision, damage):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _read_current_maintenance_authority

    root, _, _, result, decision_id, _ = current_maintenance_decision
    path = root / "decisions/index.yaml"
    index = yaml.safe_load(path.read_bytes())
    assert len(index["decisions"]) == 2
    selected = next(row for row in index["decisions"] if row["id"] == decision_id)
    if damage == "duplicate-id":
        index["decisions"].append(dict(selected))
    else:
        index["decisions"] = [row for row in index["decisions"] if row["id"] != decision_id]
        assert len(index["decisions"]) == 1
    path.write_text(yaml.safe_dump(index, sort_keys=False))
    before = tree_snapshot(root.parent)
    with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        _read_current_maintenance_authority(root, "FND-001", decision_id,
                                            result["operation_id"], result["plan_hash"])
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("source", ["selected-decision", "index"])
def test_current_authority_rejects_same_bytes_new_inode_after_read_and_preserves_objects(current_maintenance_decision, monkeypatch, source):
    from harness import source_access
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _read_current_maintenance_authority

    root, _, _, result, decision_id, _ = current_maintenance_decision
    target = root / "decisions" / (decision_id + ".yaml" if source == "selected-decision" else "index.yaml")
    retained = root / ".competing-authority-original"
    assert not os.path.lexists(retained)
    original_read = source_access.read_regular_snapshot_beneath
    after_writer = None
    original_identity = None

    def competing_writer(path, read_root, *, max_bytes):
        nonlocal after_writer, original_identity
        snapshot = original_read(path, read_root, max_bytes=max_bytes)
        if path == target and after_writer is None:
            original_identity = (snapshot.device, snapshot.inode, snapshot.content)
            target.rename(retained)
            target.write_bytes(snapshot.content)
            assert target.stat().st_ino != snapshot.inode
            after_writer = tree_snapshot(root.parent)
        return snapshot

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", competing_writer)
    with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        _read_current_maintenance_authority(root, "FND-001", decision_id,
                                            result["operation_id"], result["plan_hash"])
    assert after_writer is not None and tree_snapshot(root.parent) == after_writer
    info = retained.stat()
    assert (info.st_dev, info.st_ino, retained.read_bytes()) == original_identity
    assert target.read_bytes() == retained.read_bytes()


@pytest.mark.parametrize("damage", ["dangling-recommendation", "nonempty-constraints", "wrong-selected-source", "current-superseded"])
def test_current_authority_rejects_selected_semantics_even_with_matching_index(current_maintenance_decision, damage):
    from jsonschema import Draft7Validator

    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _read_current_maintenance_authority
    from harness.schema_resources import read_schema

    root, _, _, result, decision_id, _ = current_maintenance_decision
    path = root / "decisions" / (decision_id + ".yaml")
    index_path = root / "decisions/index.yaml"
    original_record = path.read_bytes()
    original_index = index_path.read_bytes()
    record = yaml.safe_load(original_record)
    index = yaml.safe_load(original_index)
    assert len(index["decisions"]) == 2
    other_rows = [dict(row) for row in index["decisions"] if row["id"] != decision_id]
    if damage == "dangling-recommendation":
        record["recommendation"]["option"] = "missing-option"
        record["selected"]["source"] = "user_override"
        assert record["selected"]["option"] in {row["id"] for row in record["options"]}
        assert record["recommendation"]["option"] not in {row["id"] for row in record["options"]}
    elif damage == "nonempty-constraints":
        record["constraints"] = ["Unspecified machine constraint must not be ignored"]
    elif damage == "wrong-selected-source":
        assert record["selected"]["option"] == record["recommendation"]["option"]
        record["selected"]["source"] = "user_override"
    else:
        record["status"] = "SUPERSEDED"
        record["superseded_by"] = other_rows[0]["id"]
    # These are semantic negative carriers, not schema-invalid inputs or
    # newly accepted snapshots. Keep original native Decision/index objects.
    assert Draft7Validator(read_schema("decision.schema.json")).is_valid(record)
    retained_record = root / ".original-selected-record"
    retained_index = root / ".original-selected-index"
    assert not os.path.lexists(retained_record) and not os.path.lexists(retained_index)
    record_inode, index_inode = path.stat().st_ino, index_path.stat().st_ino
    path.rename(retained_record)
    index_path.rename(retained_index)
    raw = yaml.safe_dump(record, sort_keys=False).encode()
    path.write_bytes(raw)
    selected = next(row for row in index["decisions"] if row["id"] == decision_id)
    keys = ("id", "task_id", "status", "supersedes", "superseded_by")
    selected.update({**{key: record[key] for key in keys},
                     "sha256": "sha256:" + hashlib.sha256(raw).hexdigest()})
    index_path.write_text(yaml.safe_dump(index, sort_keys=False))
    assert selected == {**{key: record[key] for key in keys},
                        "sha256": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()}
    assert [row for row in index["decisions"] if row["id"] != decision_id] == other_rows
    before = tree_snapshot(root.parent)
    with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        _read_current_maintenance_authority(root, "FND-001", decision_id,
                                            result["operation_id"], result["plan_hash"])
    assert tree_snapshot(root.parent) == before
    assert retained_record.read_bytes() == original_record and retained_record.stat().st_ino == record_inode
    assert retained_index.read_bytes() == original_index and retained_index.stat().st_ino == index_inode


@pytest.fixture
def fresh_candidate_history_model(terminal_candidate):
    """Function-local real-source history model; NEVER a v4 publication proof."""
    import base64
    import copy
    from datetime import datetime

    from harness import proof_history as history
    from harness.decision import accept, propose
    from harness.workspace import snapshot

    root, green, closure, path = terminal_candidate
    originals = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                 for p in (root / "evidence").iterdir() if p.is_file()}
    events = []
    for index in range(2):
        accepted_preview = preview(root, green, closure, reason="Unpublished C1 model round " + str(index + 1))
        plan = accepted_preview["plan"]
        grant = {"version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
                 "preview_sha256": accepted_preview["plan_hash"]}
        choice = propose(root, {"topic": "Fresh unpublished C1 model", "question": "Accept exact model preview?",
            "context": ["Disposable real-source model, never Task120 or v4 commit"],
            "options": [{"id": "maintain", "description": "Model snapshot", "proof_maintenance_authorization": grant},
                        {"id": "keep", "description": "No maintenance"}],
            "recommendation": {"option": "maintain", "reasons": ["Fixture reviewed"], "tradeoffs": []},
            "scope": ["FND-001"], "constraints": []})
        accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
        decision_raw = (root / "decisions" / (accepted["id"] + ".yaml")).read_bytes()
        directory = root / "proof-maintenance"
        if index == 0:
            assert not os.path.lexists(directory) and plan["directory_before"] == {"state": "absent"}
            directory.mkdir()  # Model data only; not an owned mkdir/publication.
        directory_info = directory.stat()
        before_raw = path.read_bytes()
        assert plan["before_finding_sha256"] == "sha256:" + hashlib.sha256(before_raw).hexdigest()
        event = {key: copy.deepcopy(plan[key]) for key in (
            "operation_id", "task_id", "finding_id", "finding_status", "origin", "before_finding_sha256",
            "immutable_finding_sha256", "old_green", "new_green", "proof_kind", "old_closure", "new_closure", "reason")}
        maintained_at = datetime.now(UTC).isoformat()
        event.update(schema="finding-proof-maintenance-event/v1", version=1, sequence=index + 1,
                     previous_event=copy.deepcopy(plan["prior_events"][-1]) if index else None,
                     before_finding_base64=base64.b64encode(before_raw).decode(),
                     registered_receipts=copy.deepcopy(plan["registered_receipts"]) if index == 0 else None,
                     decision={"id": accepted["id"], "option": "maintain",
                               "sha256": "sha256:" + hashlib.sha256(decision_raw).hexdigest(),
                               "raw_base64": base64.b64encode(decision_raw).decode()},
                     maintained_at=maintained_at, publication_id=uuid4().hex,
                     directory_identity=[directory_info.st_dev, directory_info.st_ino])
        key_input = {key: plan[key] for key in ("version", "operation_id", "task_id", "finding_id",
                     "target_head", "target_workspace", "proof_kind", "required_tests_sha256", "regression_file_sha256")}
        key_input.update(green={key: plan["new_green"][key] for key in ("ref", "sha256")},
                         closure=[{key: row[key] for key in ("ref", "sha256")} for row in plan["new_closure"]],
                         decision={key: event["decision"][key] for key in ("id", "option", "sha256")},
                         preview_sha256=accepted_preview["plan_hash"])
        event["key_input"] = key_input
        event["retry_key"] = "sha256:" + hashlib.sha256(history.canonical_json(key_input)).hexdigest()
        after = yaml.safe_load(before_raw)
        after["regression_test"] = history.advance_green_history(
            after["regression_test"], plan["old_green"]["ref"], plan["new_green"]["ref"], refreshed_at=maintained_at)
        assert plan["proof_kind"] == "batch"
        after.pop("evidence", None)
        after["closure_evidence"] = {"version": 1, "receipts": copy.deepcopy(key_input["closure"])}
        after.setdefault("proof_maintenance", {"version": 1, "origin": copy.deepcopy(plan["origin"]), "events": []})
        reference = {"ref": "proof-maintenance/" + plan["operation_id"] + ".json", "sha256": "sha256:" + "0" * 64}
        after["proof_maintenance"]["events"].append(reference)
        event["output_finding_sha256"] = "sha256:" + hashlib.sha256(history.finding_output_bytes(after)).hexdigest()
        event_raw = history.canonical_json(event)
        reference["sha256"] = "sha256:" + hashlib.sha256(event_raw).hexdigest()
        (root / reference["ref"]).write_bytes(event_raw)
        path.write_text(yaml.safe_dump(after, sort_keys=False))
        control_before = tree_snapshot(root.parent)
        verified = history.validate_registered_history(root, yaml.safe_load(path.read_bytes()),
                                                       current_head=snapshot(root.parent).head)
        assert len(verified["events"]) == index + 1 and tree_snapshot(root.parent) == control_before
        events.append(event)
    for original, (raw, device, inode) in originals.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)
    return root, green, closure, path, events


@pytest.mark.parametrize(("change", "code"), [
    ("orphan", "PROOF_MAINTENANCE_OPERATION_CONFLICT"),
    ("null-maintenance", "PROOF_MAINTENANCE_INPUT_INVALID"),
    ("task", "FINDING_TASK_MISMATCH"),
    ("state", "PROOF_MAINTENANCE_TASK_STATE_INVALID"),
    ("test", "REGRESSION_TEST_MISMATCH"),
])
def test_candidate_refuses_invalid_legacy_request(terminal_candidate, change, code):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _, _, path = terminal_candidate
    operation = "a" * 32
    with publication_admission(root):
        if change == "orphan":
            (root / "proof-maintenance").mkdir()
            (root / "proof-maintenance" / (operation + ".json")).write_bytes(b"Opaque unknown object, not an event")
        elif change == "null-maintenance":
            finding = yaml.safe_load(path.read_bytes())
            finding["proof_maintenance"] = None
            path.write_text(yaml.safe_dump(finding, sort_keys=False))
        elif change == "test":
            finding = yaml.safe_load(path.read_bytes())
            finding["test"] = "tests/test_x.py::another_node"
            path.write_text(yaml.safe_dump(finding, sort_keys=False))
        else:
            selected = root / "current-task.yaml"
            task = yaml.safe_load(selected.read_bytes())
            if change == "task":
                task["task"]["id"] = "TASK-999"
            else:
                task["state"] = "GATING"
            selected.write_text(yaml.safe_dump(task, sort_keys=False))
        before = tree_snapshot(root.parent)
        with pytest.raises(ProofHistoryError, match="^" + code + "$"):
            observed = _finding_observations(root, "FND-001", operation_id=operation)
            assert observed["finding_path"] == path and tree_snapshot(root.parent) == before
        assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize(("change", "code"), [
    ("nonlatest", "PROOF_MAINTENANCE_OPERATION_CONFLICT"),
    ("event-bytes", "PROOF_EVENT_CHANGED"),
    ("missing-reference", "PROOF_SOURCE_INVALID"),
])
def test_candidate_refuses_conflict_or_unauthenticated_history(fresh_candidate_history_model, change, code):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _, _, path, events = fresh_candidate_history_model
    operation = events[0 if change == "nonlatest" else -1]["operation_id"]
    target = root / "proof-maintenance" / (operation + ".json")
    with publication_admission(root):
        if change == "event-bytes":
            target.write_bytes(target.read_bytes() + b" ")
        elif change == "missing-reference":
            target.rename(root / "kept-original-event.bytes")
        before = tree_snapshot(root.parent)
        with pytest.raises(ProofHistoryError, match="^" + code + "$"):
            observed = _finding_observations(root, "FND-001", operation_id=operation)
            assert observed["finding_path"] == path and tree_snapshot(root.parent) == before
        assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("which", ["finding", "task", "pending"])
def test_candidate_rechecks_original_pins_after_real_history_validation(fresh_candidate_history_model, monkeypatch, which):
    from harness import proof_history as history
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _, _, path, events = fresh_candidate_history_model
    original = history.validate_registered_history
    raced = False
    injected_tree = None
    retained = root / ("kept-original-" + which + ".bytes")

    def change_after_real_authentication(*args, **kwargs):
        nonlocal raced, injected_tree
        facts = original(*args, **kwargs)
        assert not raced
        raced = True
        if which == "pending":
            pending = root / ".transactions/unknown.pending"
            pending.parent.mkdir(exist_ok=True)
            pending.write_bytes(b"Unknown object after genuine history validation")
        else:
            selected = path if which == "finding" else root / "current-task.yaml"
            raw = selected.read_bytes()
            selected.rename(retained)
            selected.write_bytes(raw)
            assert selected.stat().st_ino != retained.stat().st_ino
        injected_tree = tree_snapshot(root.parent)
        return facts

    monkeypatch.setattr(history, "validate_registered_history", change_after_real_authentication)
    expected_type = OSError if which == "pending" else history.ProofHistoryError
    code = "TRANSACTION_RECOVERY_BLOCKED: unknown journal member" if which == "pending" else "PROOF_HISTORY_CHANGED"
    with publication_admission(root):
        with pytest.raises(expected_type, match="^" + code + "$"):
            observed = _finding_observations(root, "FND-001", operation_id=events[-1]["operation_id"])
            assert raced and tree_snapshot(root.parent) == injected_tree
            assert observed["registered_history"]["events"][-1]["event"] == events[-1]
    assert raced and tree_snapshot(root.parent) == injected_tree


def test_candidate_can_report_legacy_first_without_grant_or_success(terminal_candidate):
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _, _, path = terminal_candidate
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        facts = _finding_observations(root, "FND-001", operation_id="a" * 32)
        assert facts["candidate"] == "FIRST" and facts["registered_history"] is None
        assert facts["finding_path"] == path and facts["target"]["node"] is None
        assert set(facts) == {"finding_path", "finding_snapshot", "finding", "namespace", "sources",
                              "root_identity", "target", "candidate", "registered_history", "workspace"}
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("request_case", ["new-operation", "latest", "changed-live-decision"])
def test_candidate_authenticates_recorded_history_not_current_retry_success(fresh_candidate_history_model, request_case):
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _, _, path, events = fresh_candidate_history_model
    operation = "f" * 32 if request_case == "new-operation" else events[-1]["operation_id"]
    assert "f" * 32 not in {row["operation_id"] for row in events}
    if request_case == "changed-live-decision":
        # Historical authentication remains valid; C2 must separately refuse
        # changed live bytes. This is NOT a retry-success oracle.
        current_decision = root / "decisions" / (events[-1]["decision"]["id"] + ".yaml")
        current_decision.write_bytes(current_decision.read_bytes() + b"\n# Live bytes differ from accepted snapshot\n")
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        facts = _finding_observations(root, "FND-001", operation_id=operation)
        assert facts["candidate"] == ("FIRST" if request_case == "new-operation" else "LATEST_RECORDED")
        assert len(facts["registered_history"]["events"]) == 2
        assert facts["registered_history"]["events"][-1]["event"] == events[-1]
        assert facts["finding_snapshot"].content == path.read_bytes()
        assert facts["target"]["directory_before"] == {
            "state": "existing", "device": (root / "proof-maintenance").stat().st_dev,
            "inode": (root / "proof-maintenance").stat().st_ino}
        assert set(facts) == {"finding_path", "finding_snapshot", "finding", "namespace", "sources",
                              "root_identity", "target", "candidate", "registered_history", "workspace"}
    assert tree_snapshot(root.parent) == before


@pytest.fixture
def finding_lookup_candidate(tmp_path):
    # Observation-only inputs, NOT valid terminal proof/grants/COMMITTED data.
    root = tmp_path / ".harness"
    (root / "findings").mkdir(parents=True)
    path = root / "findings/selected-name.yaml"
    path.write_text("id: FND-001\n")
    (root / "findings/other.yaml").write_text("id: FND-002\n")
    return root, path


@pytest.mark.parametrize("target_case", ["parent-absent", "target-absent", "target-present"])
def test_finding_lookup_default_path_never_reads_target_or_requires_full_admission(finding_lookup_candidate, monkeypatch, target_case):
    from harness import source_access
    from harness.proof_maintenance import _finding_observations

    root, path = finding_lookup_candidate
    operation = "a" * 32
    target = root / "proof-maintenance" / (operation + ".json")
    if target_case != "parent-absent":
        target.parent.mkdir()
    if target_case == "target-present":
        target.write_bytes(b"Opaque existing object, NOT a JSON event or publication proof")
    read = source_access.read_regular_snapshot_beneath

    def no_target_payload(name, read_root, **kwargs):
        assert Path(name) != target, "C0 must observe metadata without reading target payload"
        return read(name, read_root, **kwargs)

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", no_target_payload)
    before = tree_snapshot(root.parent)
    observed = _finding_observations(root, "FND-001")  # No lock or target probe.
    assert observed["target"] is None and observed["root_identity"] is None
    assert set(observed) == {"finding_path", "finding_snapshot", "finding", "namespace",
                             "sources", "root_identity", "target"}
    assert observed["finding_path"] == path
    assert observed["finding"] == {"id": "FND-001"}
    assert observed["finding_snapshot"].content == path.read_bytes()
    assert set(observed["sources"]) == set(observed["namespace"]) == {path, root / "findings/other.yaml"}
    for name, (read_root, limit, pinned) in observed["sources"].items():
        assert read_root == root and limit == 1024 * 1024
        assert pinned == read(name, root, max_bytes=limit)
    assert tree_snapshot(root.parent) == before


def test_finding_lookup_requires_owner_before_supplied_target_reads(finding_lookup_candidate, monkeypatch):
    from harness import source_access
    from harness.proof_maintenance import _finding_observations

    root, _ = finding_lookup_candidate
    before = tree_snapshot(root.parent)

    def forbidden(*args, **kwargs):
        raise AssertionError("Unheld owner cannot read Finding snapshots")

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", forbidden)
    with pytest.raises(OSError, match="^TRANSACTION_RECOVERY_BLOCKED: publication lock required$"):
        _finding_observations(root, "FND-001", operation_id="a" * 32)
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("problem", ["broken-symlink", "directory", "denied"])
def test_finding_lookup_never_turns_unsafe_target_into_absence(finding_lookup_candidate, monkeypatch, problem):
    from harness import source_access
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _ = finding_lookup_candidate
    operation = "a" * 32
    target = root / "proof-maintenance" / (operation + ".json")
    target.parent.mkdir()
    if problem == "broken-symlink":
        target.symlink_to(root / "missing-target")
    elif problem == "directory":
        target.mkdir()
    else:
        target.write_bytes(b"Opaque regular object")
        original = source_access.node_identity_beneath

        def denied(name, read_root, **kwargs):
            if Path(name) == target:
                raise PermissionError("Denied exact target observation")
            return original(name, read_root, **kwargs)

        monkeypatch.setattr(source_access, "node_identity_beneath", denied)
    before = tree_snapshot(root.parent)
    assert _finding_observations(root, "FND-001")["target"] is None
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_SOURCE_INVALID$"):
            _finding_observations(root, "FND-001", operation_id=operation)
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize(("change", "code"), [
    ("target-inode", "PROOF_HISTORY_CHANGED"),
    ("parent-inode", "PROOF_DIRECTORY_PRECONDITION_CHANGED"),
])
def test_finding_lookup_retains_original_target_and_parent_pins(finding_lookup_candidate, monkeypatch, change, code):
    from harness import source_access
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _ = finding_lookup_candidate
    operation = "a" * 32
    target = root / "proof-maintenance" / (operation + ".json")
    target.parent.mkdir()
    raw = b"Original opaque object; same bytes do not grant identity"
    target.write_bytes(raw)
    info = target.stat()
    original = source_access.node_identity_beneath
    raced = False
    injected_tree = None
    retained = root / "kept-original-event.bin" if change == "target-inode" else root / "kept-original-directory" / target.name

    def replace_after_first_observation(name, read_root, **kwargs):
        nonlocal raced, injected_tree
        value = original(name, read_root, **kwargs)
        if Path(name) == target and not raced:
            raced = True
            if change == "target-inode":
                target.rename(retained)
                target.write_bytes(raw)
            else:
                target.parent.rename(retained.parent)
                target.parent.mkdir()  # New stable parent, target now absent.
            injected_tree = tree_snapshot(root.parent)
        return value

    monkeypatch.setattr(source_access, "node_identity_beneath", replace_after_first_observation)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^" + code + "$"):
            _finding_observations(root, "FND-001", operation_id=operation)
    assert raced and tree_snapshot(root.parent) == injected_tree
    assert retained.read_bytes() == raw
    assert (retained.stat().st_dev, retained.stat().st_ino) == (info.st_dev, info.st_ino)
    if change == "target-inode":
        assert target.read_bytes() == raw and target.stat().st_ino != info.st_ino
    else:
        assert not os.path.lexists(target) and target.parent.is_dir()


def test_finding_lookup_refuses_unknown_pending_without_recovery(finding_lookup_candidate):
    from harness.proof_maintenance import _finding_observations
    from harness.telemetry_lock import telemetry_lock

    root, _ = finding_lookup_candidate
    pending = root / ".transactions/unknown.pending"
    pending.parent.mkdir()
    pending.write_bytes(b"Unknown object must survive")
    before = tree_snapshot(root.parent)
    with telemetry_lock(root):
        with pytest.raises(OSError, match="^TRANSACTION_RECOVERY_BLOCKED: unknown journal member$"):
            _finding_observations(root, "FND-001", operation_id="a" * 32)
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("operation", [True, "x" * 32])
def test_finding_lookup_rejects_noncanonical_target_operation(finding_lookup_candidate, operation):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _finding_observations
    from harness.transaction_recovery import publication_admission

    root, _ = finding_lookup_candidate
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
            _finding_observations(root, "FND-001", operation_id=operation)
    assert tree_snapshot(root.parent) == before


def test_private_preview_facts_retain_exact_pins_without_expanding_public_result(terminal_candidate):
    from harness import source_access
    from harness.proof_maintenance import _pending_observation, _preview_facts
    from harness.workspace import snapshot

    root, green, closure, path = terminal_candidate
    before = tree_snapshot(root.parent)
    reason = "Private observations only; no operation authorization"
    facts = _preview_facts(root, "FND-001", green, closure, reason)
    assert set(facts) == {"result", "sources", "finding_path", "root_identity", "finding_namespace",
                          "workspace", "directory_before", "pending"}
    assert facts["finding_path"] == path.relative_to(root).as_posix()
    assert facts["root_identity"] == source_access.node_identity_beneath(root, root, node_kind="directory")
    assert facts["finding_namespace"] == source_access.members(root / "findings", "*.yaml")
    assert facts["workspace"] == snapshot(root.parent)
    assert facts["directory_before"] == {"state": "absent"}
    assert facts["pending"] == _pending_observation(root)
    finding = yaml.safe_load(path.read_bytes())
    regression_path = root.parent / finding["regression_test"]["path"].split("::", 1)[0]
    expected_sources = {path, root / "current-task.yaml", root / "impact.yaml", regression_path,
                        root / "evidence" / green, *(root / "evidence" / ref for ref in closure)}
    assert expected_sources <= set(facts["sources"])
    for selected_path, (read_root, limit, pinned) in facts["sources"].items():
        assert read_root in {root, root.parent}
        assert pinned == source_access.read_regular_snapshot_beneath(selected_path, read_root, max_bytes=limit)
    selected_root, finding_limit, finding_snapshot = facts["sources"][root / facts["finding_path"]]
    assert selected_root == root and finding_limit == 1024 * 1024
    assert finding_snapshot.content == path.read_bytes()
    assert (finding_snapshot.device, finding_snapshot.inode) == (path.stat().st_dev, path.stat().st_ino)
    assert facts["sources"][regression_path][1] == sys.maxsize
    private_result = facts["result"]
    public_result = preview(root, green, closure, reason=reason)
    assert set(private_result) == set(public_result) == {"plan", "operation_id", "plan_hash"}
    assert private_result["operation_id"] != public_result["operation_id"]
    # Initial origin's operation tracks each fresh preview nonce. All other
    # reconstructed facts remain equal without mutating either result.
    for result in (private_result, public_result):
        assert result["plan"]["operation_id"] == result["operation_id"]
        assert result["plan"]["origin"] == {"operation_id": result["operation_id"],
                                            "finding_sha256": "sha256:" + hashlib.sha256(finding_snapshot.content).hexdigest()}
        encoded = json.dumps(result["plan"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        assert result["plan_hash"] == "sha256:" + hashlib.sha256(encoded).hexdigest()
    assert {key: value for key, value in private_result["plan"].items() if key not in {"operation_id", "origin"}} == {
        key: value for key, value in public_result["plan"].items() if key not in {"operation_id", "origin"}}
    assert tree_snapshot(root.parent) == before


def test_first_operation_facts_match_accepted_plan_with_same_id_and_canonical_closure_order(current_maintenance_decision):
    from harness.proof_maintenance import _first_operation_observations
    from harness.transaction_recovery import publication_admission

    root, green, closure, accepted_preview, decision_id, path = current_maintenance_decision
    reason = accepted_preview["plan"]["reason"]
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        observed = _first_operation_observations(
            root, "FND-001", green, tuple(reversed(closure)), reason=reason,
            operation_id=accepted_preview["operation_id"], plan_hash=accepted_preview["plan_hash"],
            decision_id=decision_id,
        )
        assert set(observed) == {"carrier", "current"}
        carrier, current = observed["carrier"], observed["current"]
        assert carrier["grant"]["preview"] == accepted_preview["plan"]
        assert current["result"]["operation_id"] == accepted_preview["operation_id"]
        assert current["result"]["plan"]["operation_id"] == accepted_preview["operation_id"]
        assert current["result"]["plan"]["reason"] == reason
        assert current["finding_path"] == path.relative_to(root).as_posix()
        assert current["result"]["plan"]["before_finding_sha256"] == accepted_preview["plan"]["before_finding_sha256"]
        assert current["result"] == accepted_preview
        for name, raw in carrier["sources"].items():
            assert (root / name).read_bytes() == raw
            info = (root / name).stat()
            assert carrier["identities"][name] == [info.st_dev, info.st_ino]
            if root / name in current["sources"]:
                pinned = current["sources"][root / name][2]
                assert (pinned.device, pinned.inode, pinned.content) == (info.st_dev, info.st_ino, raw)
        assert tree_snapshot(root.parent) == before
    assert tree_snapshot(root.parent) == before
    assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize(("change", "code"), [
    ("reason", "PROOF_MAINTENANCE_PREVIEW_MISMATCH"),
    ("finding-raw", "PROOF_MAINTENANCE_PREVIEW_MISMATCH"),
    ("directory-before", "PROOF_DIRECTORY_PRECONDITION_CHANGED"),
])
def test_first_operation_refuses_actual_facts_different_from_accepted_plan(current_maintenance_decision, change, code):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _first_operation_observations
    from harness.transaction_recovery import publication_admission

    root, green, closure, accepted_preview, decision_id, path = current_maintenance_decision
    reason = accepted_preview["plan"]["reason"]
    with publication_admission(root):
        if change == "reason":
            # Raw reason is bound, not merely its stripped presentation.
            reason += " "
        elif change == "finding-raw":
            original = path.read_bytes()
            path.write_bytes(original + b"\n# Changed raw bytes after preview acceptance\n")
            assert yaml.safe_load(path.read_bytes()) == yaml.safe_load(original)
        else:
            assert accepted_preview["plan"]["directory_before"] == {"state": "absent"}
            (root / "proof-maintenance").mkdir()
        before = tree_snapshot(root.parent)
        with pytest.raises(ProofHistoryError, match="^" + code + "$"):
            observed = _first_operation_observations(
                root, "FND-001", green, closure, reason=reason,
                operation_id=accepted_preview["operation_id"], plan_hash=accepted_preview["plan_hash"],
                decision_id=decision_id,
            )
            # If not yet refused, witness actual differing facts with the valid
            # selected carrier and complete current-proof pipeline intact.
            assert observed["carrier"]["grant"]["preview"] == accepted_preview["plan"]
            assert observed["current"]["result"]["plan"] != accepted_preview["plan"]
            assert tree_snapshot(root.parent) == before
        assert tree_snapshot(root.parent) == before
    assert tree_snapshot(root.parent) == before


def test_first_operation_observer_requires_existing_owner_lock_before_snapshot_reads(tmp_path, monkeypatch):
    from harness import source_access
    from harness.proof_maintenance import _first_operation_observations

    root = tmp_path / ".harness"
    root.mkdir()
    before = tree_snapshot(tmp_path)

    def forbidden_read(*args, **kwargs):
        raise AssertionError("Unheld owner must be refused before reading domain snapshots")

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", forbidden_read)
    with pytest.raises(OSError, match="^TRANSACTION_RECOVERY_BLOCKED: publication lock required$"):
        _first_operation_observations(root, "FND-001", "green.json", ("closure.json",),
                                      reason="No lock shortcut", operation_id="0" * 32,
                                      plan_hash="sha256:" + "0" * 64, decision_id="DEC-001")
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("operation", [True, "x" * 32])
def test_private_preview_facts_rejects_noncanonical_supplied_operation_before_reads(tmp_path, operation):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _preview_facts

    root = tmp_path / ".harness"
    root.mkdir()
    before = tree_snapshot(tmp_path)
    with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
        _preview_facts(root, "FND-001", "green.json", ("closure.json",), "Invalid request ID", operation_id=operation)
    assert tree_snapshot(tmp_path) == before


def test_cli_preview_binds_complete_current_facts_without_any_write(terminal_candidate, monkeypatch, capsys):
    from harness.cli import main

    root, green, closure, finding_path = terminal_candidate
    raw_finding = finding_path.read_bytes()
    finding = yaml.safe_load(raw_finding)
    current_green = json.loads((root / "evidence" / green).read_bytes())
    monkeypatch.chdir(root.parent)
    before = tree_snapshot(root.parent)
    reason = "  Preview only; preserve original approval and source facts.  "
    arguments = ["finding", "maintain-proof", finding["id"], "--green", green,
                 "--reason", reason, "--dry-run", "--json"]
    for ref in reversed(closure):
        arguments += ["--evidence", ref]
    code = main(arguments)
    output = capsys.readouterr()
    assert tree_snapshot(root.parent) == before
    assert code == 0, output.err
    assert output.err == ""
    result = json.loads(output.out)
    plan = result["plan"]
    assert set(plan) == {
        "version", "operation_id", "task_id", "finding_id", "finding_status",
        "before_finding_sha256", "immutable_finding_sha256", "origin", "prior_events",
        "registered_receipts", "old_green", "new_green", "proof_kind", "old_closure",
        "new_closure", "target_head", "target_workspace", "directory_before", "required_tests",
        "required_tests_sha256", "regression_test", "regression_file_sha256",
        "previous_regression_file_sha256", "reason", "source_review",
    }
    assert plan["version"] == 1 and type(plan["version"]) is int
    operation = result["operation_id"]
    assert len(operation) == 32 and all(c in "0123456789abcdef" for c in operation)
    assert plan["operation_id"] == operation
    assert (plan["task_id"], plan["finding_id"], plan["finding_status"]) == ("TASK-001", "FND-001", "CLOSED")
    digest = lambda raw: "sha256:" + hashlib.sha256(raw).hexdigest()
    assert plan["before_finding_sha256"] == digest(raw_finding)
    assert plan["origin"] == {"operation_id": operation, "finding_sha256": digest(raw_finding)}
    assert plan["prior_events"] == [] and plan["previous_regression_file_sha256"] is None
    assert plan["directory_before"] == {"state": "absent"}
    assert plan["reason"] == reason and plan["proof_kind"] == "batch"
    assert plan["source_review"] == {"legacy_sources_and_scenario_confirmed": True,
                                    "current_test_scenario_confirmed": True}
    required = ["tests/test_x.py", "tests/test_y.py"]
    assert plan["required_tests"] == required
    assert plan["required_tests_sha256"] == digest(json.dumps(required, separators=(",", ":")).encode())
    assert plan["regression_test"] == "tests/test_x.py::test_x"
    assert plan["regression_file_sha256"] == digest((root.parent / "tests/test_x.py").read_bytes())
    assert plan["target_head"] == current_green["commit"]
    assert plan["target_workspace"] == current_green["workspace_fingerprint"]

    def descriptor(ref):
        raw = (root / "evidence" / ref).read_bytes()
        record = json.loads(raw)
        return {"ref": ref, "sha256": digest(raw), "head": record["commit"],
                "workspace": record["workspace_fingerprint"]}

    assert plan["old_green"] == descriptor(finding["regression_test"]["green_evidence"])
    assert plan["new_green"] == descriptor(green)
    old_refs = [item["ref"] for item in finding["closure_evidence"]["receipts"]]
    assert plan["old_closure"] == [descriptor(ref) for ref in sorted(old_refs)]
    assert plan["new_closure"] == [descriptor(ref) for ref in sorted(closure)]
    expected_registration = sorted({finding["regression_test"]["red_evidence"],
                                    finding["regression_test"]["green_evidence"], *old_refs})
    assert [row["ref"] for row in plan["registered_receipts"]] == expected_registration
    for row in plan["registered_receipts"]:
        assert {name: row[name] for name in ("ref", "sha256", "head", "workspace")} == descriptor(row["ref"])
        assert row["expected_success"] is (row["ref"] != finding["regression_test"]["red_evidence"])
    raw_plan = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert result["plan_hash"] == digest(raw_plan)
    assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("variant", ["same"])
def test_latest_request_observes_actual_inputs_without_binding_or_success(fresh_candidate_history_model, variant):
    # Detects snapshot substitution, lost rawreason, order-sensitive closure,
    # forgotten history accounting and adoption of refreshed input pins.
    from harness.proof_maintenance import _latest_request_observations
    from harness.source_access import read_regular_snapshot_beneath
    from harness.transaction_recovery import publication_admission

    root, green, closure, _, events = fresh_candidate_history_model
    event = events[-1]
    decision = root / "decisions" / (event["decision"]["id"] + ".yaml")
    reason = event["reason"] + ("  " if variant == "reason" else "")
    if variant == "live":
        decision.write_bytes(b"Opaque live bytes, NOT a decoded Decision or accepted grant.\n")
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        facts = _latest_request_observations(root, "FND-001", green, tuple(reversed(closure)), reason=reason,
            operation_id=event["operation_id"], plan_hash=event["key_input"]["preview_sha256"],
            decision_id=event["decision"]["id"])
        expected = json.loads(json.dumps(event["key_input"]))
        live_raw = decision.read_bytes()
        expected["decision"]["sha256"] = "sha256:" + hashlib.sha256(live_raw).hexdigest()
        assert set(facts["key_input"]) == {"version", "operation_id", "task_id", "finding_id", "target_head",
            "target_workspace", "green", "proof_kind", "closure", "decision", "preview_sha256",
            "required_tests_sha256", "regression_file_sha256"}
        assert facts["key_input"] == expected
        assert facts["retry_key"] == "sha256:" + hashlib.sha256(json.dumps(expected, sort_keys=True,
            separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        assert facts["request"]["reason"] == reason
        assert facts["candidate"]["candidate"] == "LATEST_RECORDED"
        assert facts["decision"]["snapshot"].content == live_raw
        assert facts["green"]["record"] == json.loads((root / "evidence" / green).read_bytes())
        assert [row["ref"] for row in facts["closure"]["members"]] == sorted(closure)
        assert facts["impact"]["required_tests"] == ["tests/test_x.py", "tests/test_y.py"]
        assert facts["regression"]["snapshot"].content == (root.parent / "tests/test_x.py").read_bytes()
        assert facts["history_bytes"] == sum(len(raw) for name, raw in
            facts["candidate"]["registered_history"]["sources"].items()
            if name.startswith(("evidence/", "proof-maintenance/")))
        assert (facts["retry_key"] == event["retry_key"]) is (variant != "live")
        assert set(facts) == {"candidate", "request", "sources", "impact", "green", "closure", "regression",
                              "decision", "key_input", "retry_key", "history_bytes"}
        for path, (read_root, limit, original) in facts["sources"].items():
            assert read_regular_snapshot_beneath(path, read_root, max_bytes=limit) == original
    assert tree_snapshot(root.parent) == before


def test_latest_request_limits_actual_live_decision_before_decoding(fresh_candidate_history_model):
    # Detects bypassing bounded live read or substituting stored accepted bytes.
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _latest_request_observations
    from harness.transaction_recovery import publication_admission

    root, green, closure, _, events = fresh_candidate_history_model
    event = events[-1]
    (root / "decisions" / (event["decision"]["id"] + ".yaml")).write_bytes(b"X" * (4 * 1024 * 1024 + 1))
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_PAYLOAD_LIMIT$"):
            _latest_request_observations(root, "FND-001", green, closure, reason=event["reason"],
                operation_id=event["operation_id"], plan_hash=event["key_input"]["preview_sha256"],
                decision_id=event["decision"]["id"])
    assert tree_snapshot(root.parent) == before


def test_latest_request_rejects_new_receipt_alias_of_registered_payload(fresh_candidate_history_model):
    # Detects current receipt using new budget that forgot historical inodes.
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _latest_request_observations
    from harness.transaction_recovery import publication_admission

    root, green, closure, _, events = fresh_candidate_history_model
    event = events[-1]
    alias = root / "evidence/another-spelling.json"
    os.link(root / "evidence" / green, alias)
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_HISTORY_ALIAS$"):
            _latest_request_observations(root, "FND-001", alias.name, closure, reason=event["reason"],
                operation_id=event["operation_id"], plan_hash=event["key_input"]["preview_sha256"],
                decision_id=event["decision"]["id"])
    assert tree_snapshot(root.parent) == before


def test_latest_request_requires_original_owner_before_any_source_read(tmp_path, monkeypatch):
    from harness import source_access
    from harness.proof_maintenance import _latest_request_observations

    root = tmp_path / ".harness"
    root.mkdir()
    before = tree_snapshot(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("Unheld latest request must not read sources")

    monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", forbidden)
    with pytest.raises(OSError, match="^TRANSACTION_RECOVERY_BLOCKED: publication lock required$"):
        _latest_request_observations(root, "FND-001", "green.json", ("closure.json",), reason="Observe only",
            operation_id="a" * 32, plan_hash="sha256:" + "0" * 64, decision_id="DEC-001")
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize(("field", "bad", "code"), [
    ("fid", True, "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("operation_id", "A" * 32, "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("plan_hash", "sha256:" + "A" * 64, "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("decision_id", "../DEC-001", "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("reason", True, "PROOF_MAINTENANCE_REASON_INVALID"),
    ("reason", " \t ", "PROOF_MAINTENANCE_REASON_INVALID"),
])
def test_latest_request_rejects_invalid_request_before_finding_read(tmp_path, monkeypatch, field, bad, code):
    from harness import proof_maintenance as maintenance
    from harness.proof_history import ProofHistoryError
    from harness.transaction_recovery import publication_admission

    root = tmp_path / ".harness"
    root.mkdir()
    request = {"fid": "FND-001", "operation_id": "a" * 32, "plan_hash": "sha256:" + "0" * 64,
               "decision_id": "DEC-001", "reason": "Observe only"}
    request[field] = bad

    def forbidden(*args, **kwargs):
        raise AssertionError("Malformed request must not consume a Finding candidate")

    monkeypatch.setattr(maintenance, "_finding_observations", forbidden)
    before = tree_snapshot(tmp_path)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^" + code + "$"):
            maintenance._latest_request_observations(root, green_ref="green.json", closure_refs=("closure.json",), **request)
    assert tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("which", ["finding", "live"])
def test_latest_request_preserves_initial_pins_across_extra_input_reads(fresh_candidate_history_model, monkeypatch, which):
    # Real C1/reader run before physical samebytes/newinode replacement.
    from harness import proof_maintenance as maintenance
    from harness import source_access
    from harness.proof_history import ProofHistoryError
    from harness.transaction_recovery import publication_admission

    root, green, closure, finding, events = fresh_candidate_history_model
    event = events[-1]
    live = root / "decisions" / (event["decision"]["id"] + ".yaml")
    retained = root / ("kept-original-C2a-" + which + ".bytes")
    injected_tree = None
    calls = 0

    def replace(path):
        nonlocal injected_tree, calls
        calls += 1
        raw = path.read_bytes()
        path.rename(retained)
        path.write_bytes(raw)
        assert path.stat().st_ino != retained.stat().st_ino
        injected_tree = tree_snapshot(root.parent)

    original_candidate = maintenance._finding_observations
    original_reader = source_access.read_regular_snapshot_beneath

    def candidate_then_replace(*args, **kwargs):
        result = original_candidate(*args, **kwargs)
        replace(finding)
        return result

    def read_then_replace(path, read_root, **kwargs):
        result = original_reader(path, read_root, **kwargs)
        if path == live and not calls:
            replace(live)
        return result

    if which == "finding":
        monkeypatch.setattr(maintenance, "_finding_observations", candidate_then_replace)
    else:
        monkeypatch.setattr(source_access, "read_regular_snapshot_beneath", read_then_replace)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_HISTORY_CHANGED$"):
            maintenance._latest_request_observations(root, "FND-001", green, closure, reason=event["reason"],
                operation_id=event["operation_id"], plan_hash=event["key_input"]["preview_sha256"],
                decision_id=event["decision"]["id"])
    assert calls == 1 and tree_snapshot(root.parent) == injected_tree


def test_latest_request_refuses_first_candidate_without_first_operation_fallback(terminal_candidate):
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import _latest_request_observations
    from harness.transaction_recovery import publication_admission

    root, green, closure, _ = terminal_candidate
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        with pytest.raises(ProofHistoryError, match="^PROOF_MAINTENANCE_OPERATION_CONFLICT$"):
            _latest_request_observations(root, "FND-001", green, closure, reason="Not latest",
                operation_id="a" * 32, plan_hash="sha256:" + "0" * 64, decision_id="DEC-001")
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize(("case", "code"), [
    ("reason", "PROOF_MAINTENANCE_PREVIEW_MISMATCH"),
    ("preview-hash", "PROOF_MAINTENANCE_PREVIEW_MISMATCH"),
    ("live-decision", "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("other-decision", "PROOF_MAINTENANCE_GRANT_INVALID"),
    ("current-required", "RELATED_TEST_COVERAGE_MISSING"),
    ("failed-execution", "EVIDENCE_RESULT_MISMATCH"),
    ("wrong-finding", "FINDING_SUBJECT_MISMATCH"),
    ("wrong-node", "REGRESSION_TEST_MISMATCH"),
    ("whole-file", "EVIDENCE_WORKSPACE_STALE"),
], ids=["reason", "preview-hash", "live-decision", "other-decision", "current-required",
        "failed-execution", "wrong-finding", "wrong-node", "whole-file"])
def test_latest_request_rejects_current_proof_or_unbound_material(fresh_candidate_history_model, case, code):
    # Replaces C2a's allowed reason/live observations with actual refusals.
    # Real C1/history and native execution controls precede the new oracle;
    # no absent API, edited accepted receipt or forged execution is a RED.
    from harness.evidence_validator import (
        EvidenceValidationError,
        validate_evidence,
        validate_finding_closure_batch,
    )
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import (
        _finding_observations,
        _latest_request_observations,
    )
    from harness.transaction_recovery import publication_admission
    from harness.workspace import snapshot

    root, green, closure, _path, events = fresh_candidate_history_model
    event = events[-1]
    reason, plan_hash, decision_id = event["reason"], event["key_input"]["preview_sha256"], event["decision"]["id"]
    originals = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                 for p in (root / "evidence").iterdir() if p.is_file()}
    if case == "reason":
        reason += "  "
    elif case == "preview-hash":
        plan_hash = "sha256:" + "0" * 64
        assert plan_hash != event["key_input"]["preview_sha256"]
    elif case == "live-decision":
        selected = root / "decisions" / (decision_id + ".yaml")
        selected.write_bytes(selected.read_bytes() + b"\n# Actual live bytes changed, history not revoked\n")
    elif case == "other-decision":
        decision_id = events[0]["decision"]["id"]
        assert decision_id != event["decision"]["id"] and (root / "decisions" / (decision_id + ".yaml")).is_file()
    elif case == "current-required":
        impact_path = root / "impact.yaml"
        impact = yaml.safe_load(impact_path.read_bytes())
        additional = "tests/test_y.py::test_y"
        assert "def test_y():" in (root.parent / "tests/test_y.py").read_text()
        assert additional not in impact["impact"]["required_tests"]
        impact["impact"]["required_tests"].append(additional)
        impact_path.write_text(yaml.safe_dump(impact, sort_keys=False))
    elif case in {"failed-execution", "wrong-finding", "wrong-node"}:
        node = "tests/test_y.py::test_y" if case == "wrong-node" else "tests/test_x.py::test_x"
        subject = "FND-999" if case == "wrong-finding" else "FND-001"
        successful = case != "failed-execution"
        command = shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", node])
        if not successful:
            command = "HARNESS_FINDING_RED=1 " + command
        produced = cli(root.parent, "evidence", "run", "--type", "unit_test", "--scope", "related",
            "--finding", subject, "--test", node, "--phase", "green" if successful else "red",
            "--covered-test", node, "--command", command)
        assert produced.returncode == 0, produced.stdout + produced.stderr
        created = set((root / "evidence").glob("*.json")) - set(originals)
        assert len(created) == 1
        green = created.pop().name
        record = json.loads((root / "evidence" / green).read_bytes())
        current = snapshot(root.parent)
        validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
            expected_success=successful, require_test_execution=True, finding_id=subject, test_id=node)
        run, = record["test_execution"]["runs"]
        assert run["collected"] == [node] and run["errors"] == 0 and run["skipped"] == []
        assert run["exit_code"] == (0 if successful else 1)
        assert run["passed"] == ([node] if successful else [])
        assert run["failed"] == run["assertion_failures"] == ([] if successful else [node])
    elif case == "whole-file":
        regression = root.parent / "tests/test_x.py"
        regression.write_bytes(regression.read_bytes() + b"\n# Whole-file bytes outside existing regression node changed\n")
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        control = _finding_observations(root, "FND-001", operation_id=event["operation_id"])
        assert control["candidate"] == "LATEST_RECORDED"
        assert control["registered_history"]["events"][-1]["event"] == event
        current = snapshot(root.parent)
        if case == "current-required":
            records = [json.loads((root / "evidence" / ref).read_bytes()) for ref in closure]
            for record in records:
                validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
                                  expected_success=True, require_test_execution=True)
            assert additional not in {test for record in records for test in record["covered_tests"]}
            with pytest.raises(EvidenceValidationError, match="^RELATED_TEST_COVERAGE_MISSING$"):
                validate_finding_closure_batch(control["finding"], records, impact,
                    current_head=current.head, current_workspace=current.fingerprint)
        elif case == "whole-file":
            with pytest.raises(EvidenceValidationError, match="^EVIDENCE_WORKSPACE_STALE$"):
                validate_evidence(json.loads((root / "evidence" / green).read_bytes()),
                    current_head=current.head, current_workspace=current.fingerprint,
                    expected_success=True, require_test_execution=True, finding_id="FND-001", test_id="tests/test_x.py::test_x")
        expected_error = ProofHistoryError if case in {"reason", "preview-hash", "live-decision", "other-decision"} else EvidenceValidationError
        with pytest.raises(expected_error, match="^" + code + "$"):
            _latest_request_observations(root, "FND-001", green, closure, reason=reason,
                operation_id=event["operation_id"], plan_hash=plan_hash, decision_id=decision_id)
    assert tree_snapshot(root.parent) == before
    for original, (raw, device, inode) in originals.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)


@pytest.mark.parametrize("case", [
    "valid-new-green-key", "green-task-other", "green-task-id-null", "closure-task-null",
    "closure-task-id-other", "green-task-both-matching", "closure-task-both-matching", "original-key-matching",
])
def test_latest_request_full_key_and_optional_task_metadata(fresh_candidate_history_model, case):
    # Existing-guard GREEN coverage, not feature RED. Wrong early guard or
    # missing final key/task guard fails a literal exception-code oracle.
    import base64

    from harness.evidence_validator import (
        validate_evidence,
        validate_finding_closure_batch,
    )
    from harness.proof_history import ProofHistoryError
    from harness.proof_maintenance import (
        _finding_observations,
        _latest_request_observations,
    )
    from harness.transaction_recovery import publication_admission
    from harness.workspace import snapshot

    root, green, closure, path, events = fresh_candidate_history_model
    event = events[-1]
    original_receipts = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                         for p in (root / "evidence").iterdir() if p.is_file()}
    if case == "valid-new-green-key":
        previous = green
        green = collect_current(root, "tests/test_x.py::test_x", finding=True)
        assert green != previous and (root / "evidence" / green) not in original_receipts
        record = json.loads((root / "evidence" / green).read_bytes())
        run, = record["test_execution"]["runs"]
        assert run["collected"] == run["passed"] == ["tests/test_x.py::test_x"]
        assert run["failed"] == run["assertion_failures"] == run["skipped"] == []
        assert run["exit_code"] == run["errors"] == 0
    elif case != "original-key-matching":
        # Explicitly SYNTHETIC unregistered input, never a native-produced or
        # accepted receipt. Actual execution bytes/facts remain unchanged.
        role = "green" if case.startswith("green-") else "closure"
        source_ref = green if role == "green" else closure[0]
        source = json.loads((root / "evidence" / source_ref).read_bytes())
        modified = json.loads(json.dumps(source))
        if case.endswith("both-matching"):
            modified.update(task="TASK-001", task_id="TASK-001")
        elif case == "green-task-other":
            modified["task"] = "TASK-999"
        elif case == "green-task-id-null":
            modified["task_id"] = None
        elif case == "closure-task-null":
            modified["task"] = None
        else:
            assert case == "closure-task-id-other"
            modified["task_id"] = "TASK-999"
        assert modified["test_execution"] == source["test_execution"]
        assert {k: v for k, v in modified.items() if k not in {"task", "task_id"}} == {
            k: v for k, v in source.items() if k not in {"task", "task_id"}}
        derived = root / "evidence/synthetic-task-metadata-input.json"
        assert not os.path.lexists(derived)
        derived.write_text(json.dumps(modified))
        if role == "green":
            green = derived.name
        else:
            closure = (derived.name, *closure[1:])
    # Legitimate synthetic native collection above may change synthetic Task
    # budget. Pin sources AFTER arrangement, never restore old Task bytes.
    selected = [path, root / "current-task.yaml", root / "impact.yaml",
                *(root / "decisions").glob("*.yaml"),
                *(root / row["ref"] for row in yaml.safe_load(path.read_bytes())["proof_maintenance"]["events"])]
    pins = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino) for p in selected}
    before = tree_snapshot(root.parent)
    digest = lambda raw: "sha256:" + hashlib.sha256(raw).hexdigest()
    with publication_admission(root):
        control = _finding_observations(root, "FND-001", operation_id=event["operation_id"])
        assert control["candidate"] == "LATEST_RECORDED"
        assert control["registered_history"]["events"][-1]["event"] == event
        current = snapshot(root.parent)
        context = {"current_head": current.head, "current_workspace": current.fingerprint}
        actual_green = json.loads((root / "evidence" / green).read_bytes())
        validate_evidence(actual_green, expected_success=True, require_test_execution=True,
            finding_id="FND-001", test_id="tests/test_x.py::test_x", **context)
        actual_closure = [json.loads((root / "evidence" / ref).read_bytes()) for ref in closure]
        impact = yaml.safe_load((root / "impact.yaml").read_bytes())
        validate_finding_closure_batch(control["finding"], actual_closure, impact, **context)
        grant = control["registered_history"]["grants"][-1]
        reason = event["reason"]
        plan_hash = event["key_input"]["preview_sha256"]
        decision_id = event["decision"]["id"]
        live = (root / "decisions" / (decision_id + ".yaml")).read_bytes()
        assert live == base64.b64decode(event["decision"]["raw_base64"], validate=True)
        assert digest(live) == event["decision"]["sha256"]
        assert reason == grant["preview"]["reason"] and plan_hash == grant["preview_sha256"]
        actual_key = {"version": 1, "operation_id": event["operation_id"], "task_id": control["finding"]["task_id"],
            "finding_id": "FND-001", "target_head": current.head, "target_workspace": current.fingerprint,
            "green": {"ref": green, "sha256": digest((root / "evidence" / green).read_bytes())},
            "proof_kind": "batch", "closure": [{"ref": ref, "sha256": digest((root / "evidence" / ref).read_bytes())}
                for ref in sorted(closure, key=lambda value: value.encode("utf-8"))],
            "decision": {"id": decision_id, "option": event["decision"]["option"], "sha256": digest(live)},
            "preview_sha256": plan_hash,
            "required_tests_sha256": digest(json.dumps(sorted(impact["impact"]["required_tests"],
                key=lambda value: value.encode("utf-8")), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()),
            "regression_file_sha256": digest((root.parent / "tests/test_x.py").read_bytes())}
        differences = {name for name in actual_key if actual_key[name] != event["key_input"][name]}
        assert differences == (set() if case == "original-key-matching" else
                               {"closure"} if case.startswith("closure-") else {"green"})
        if case == "original-key-matching":
            facts = _latest_request_observations(root, "FND-001", green, closure, reason=reason,
                operation_id=event["operation_id"], plan_hash=plan_hash, decision_id=decision_id)
            assert facts["key_input"] == actual_key == event["key_input"]
            assert facts["retry_key"] == event["retry_key"] == digest(json.dumps(actual_key, sort_keys=True,
                separators=(",", ":"), ensure_ascii=False).encode())
            assert set(facts) == {"candidate", "request", "sources", "impact", "green", "closure", "regression",
                                  "decision", "key_input", "retry_key", "history_bytes"}
        else:
            expected = "PROOF_MAINTENANCE_PREVIEW_MISMATCH" if case == "valid-new-green-key" or case.endswith("both-matching") else "FINDING_TASK_MISMATCH"
            with pytest.raises(ProofHistoryError, match="^" + expected + "$"):
                _latest_request_observations(root, "FND-001", green, closure, reason=reason,
                    operation_id=event["operation_id"], plan_hash=plan_hash, decision_id=decision_id)
    assert tree_snapshot(root.parent) == before
    for original, (raw, device, inode) in {**original_receipts, **pins}.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)


@pytest.mark.parametrize("case", [
    "closure-scope-invalid", "closure-execution-missing", "closure-native-failed", "closure-current-uncovered",
])
def test_latest_request_rejects_current_closure_policy(fresh_candidate_history_model, case):
    from harness.evidence_validator import (
        EvidenceValidationError,
        validate_evidence,
        validate_finding_closure_batch,
    )
    from harness.proof_maintenance import (
        _finding_observations,
        _latest_request_observations,
    )
    from harness.transaction_recovery import publication_admission
    from harness.workspace import snapshot

    root, green, closure, _, events = fresh_candidate_history_model
    event = events[-1]
    originals = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                 for p in (root / "evidence").iterdir() if p.is_file()}
    if case in {"closure-scope-invalid", "closure-execution-missing"}:
        # Deliberately synthetic unregistered negative INPUT, never a native
        # producer result or accepted evidence. Original receipt untouched.
        source = json.loads((root / "evidence" / closure[0]).read_bytes())
        modified = json.loads(json.dumps(source))
        if case == "closure-scope-invalid":
            modified["scope"] = "full"  # CLI intentionally cannot produce this.
            code = "BATCH_EVIDENCE_SCOPE_INVALID"
            assert modified["test_execution"] == source["test_execution"]
        else:
            assert modified.pop("test_execution") == source["test_execution"]
            code = "EVIDENCE_TEST_EXECUTION_INVALID"
        changed = "scope" if case == "closure-scope-invalid" else "test_execution"
        assert {k: v for k, v in modified.items() if k != changed} == {k: v for k, v in source.items() if k != changed}
        derived = root / "evidence/synthetic-closure-policy-input.json"
        assert not os.path.lexists(derived)
        derived.write_text(json.dumps(modified))
        closure = (derived.name, *closure[1:])
    else:
        node = "tests/test_x.py::test_x"
        if case == "closure-native-failed":
            command = "HARNESS_FINDING_RED=1 " + shlex.join(
                [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", node])
            produced = cli(root.parent, "evidence", "run", "--type", "unit_test", "--scope", "related",
                "--covered-test", node, "--command", command)
            assert produced.returncode == 0, produced.stdout + produced.stderr
            created = set((root / "evidence").glob("*.json")) - set(originals)
            assert len(created) == 1
            fresh = created.pop().name
            code = "EVIDENCE_RESULT_MISMATCH"
            closure = (fresh, *closure[1:])
        else:
            fresh = collect_current(root, node)
            old_x, = [ref for ref in closure if json.loads((root / "evidence" / ref).read_bytes())["covered_tests"] == ["tests/test_x.py"]]
            assert fresh != old_x
            closure = (old_x, fresh)
            code = "RELATED_TEST_COVERAGE_MISSING"
        record = json.loads((root / "evidence" / fresh).read_bytes())
        current = snapshot(root.parent)
        successful = case != "closure-native-failed"
        validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
                          expected_success=successful, require_test_execution=True)
        run, = record["test_execution"]["runs"]
        assert run["collected"] == [node] and run["errors"] == 0 and run["skipped"] == []
        assert run["exit_code"] == (0 if successful else 1)
        assert run["passed"] == ([node] if successful else [])
        assert run["failed"] == run["assertion_failures"] == ([] if successful else [node])
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        facts = _finding_observations(root, "FND-001", operation_id=event["operation_id"])
        assert facts["candidate"] == "LATEST_RECORDED" and facts["registered_history"]["events"][-1]["event"] == event
        current = snapshot(root.parent)
        context = {"current_head": current.head, "current_workspace": current.fingerprint}
        validate_evidence(json.loads((root / "evidence" / green).read_bytes()), expected_success=True,
            require_test_execution=True, finding_id="FND-001", test_id="tests/test_x.py::test_x", **context)
        records = [json.loads((root / "evidence" / ref).read_bytes()) for ref in closure]
        impact = yaml.safe_load((root / "impact.yaml").read_bytes())
        if case == "closure-current-uncovered":
            assert "tests/test_y.py" in impact["impact"]["required_tests"]
            assert "tests/test_y.py" not in {test for record in records for test in record["covered_tests"]}
            for record in records:
                validate_evidence(record, expected_success=True, require_test_execution=True, **context)
        with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
            validate_finding_closure_batch(facts["finding"], records, impact, **context)
        with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
            _latest_request_observations(root, "FND-001", green, closure, reason=event["reason"],
                operation_id=event["operation_id"], plan_hash=event["key_input"]["preview_sha256"],
                decision_id=event["decision"]["id"])
    assert tree_snapshot(root.parent) == before
    for original, (raw, device, inode) in originals.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)


@pytest.mark.parametrize("case", [
    "after-validation-finding-inode", "after-validation-task-inode", "after-validation-green-inode",
    "after-validation-pending", "after-validation-no-change",
])
def test_latest_request_preserves_epoch_after_real_closure_validation(fresh_candidate_history_model, monkeypatch, case):
    from harness import proof_maintenance as maintenance
    from harness.evidence_validator import validate_evidence
    from harness.proof_history import ProofHistoryError
    from harness.transaction_recovery import publication_admission
    from harness.workspace import snapshot

    root, green, closure, path, events = fresh_candidate_history_model
    event = events[-1]
    original = maintenance.validate_finding_closure_batch
    retained = root / "kept-original-after-real-closure.bytes"
    injected_tree = None
    calls = 0

    def real_validation_then_inject(*args, **kwargs):
        nonlocal injected_tree, calls
        result = original(*args, **kwargs)  # Real policy MUST succeed first.
        assert calls == 0
        calls += 1
        if case == "after-validation-pending":
            target = root / ".transactions/unknown.pending"
            target.parent.mkdir(exist_ok=True)
            assert not os.path.lexists(target)
            target.write_bytes(b"Opaque unknown member AFTER actual closure validation")
        elif case != "after-validation-no-change":
            target = path if case == "after-validation-finding-inode" else (
                root / "current-task.yaml" if case == "after-validation-task-inode" else root / "evidence" / green)
            raw = target.read_bytes()
            original_identity = (target.stat().st_dev, target.stat().st_ino)
            assert not os.path.lexists(retained)
            target.rename(retained)
            target.write_bytes(raw)
            assert retained.read_bytes() == target.read_bytes() == raw
            assert (retained.stat().st_dev, retained.stat().st_ino) == original_identity
            assert target.stat().st_ino != retained.stat().st_ino
        injected_tree = tree_snapshot(root.parent)
        return result

    before = tree_snapshot(root.parent)
    with publication_admission(root):
        control = maintenance._finding_observations(root, "FND-001", operation_id=event["operation_id"])
        assert control["candidate"] == "LATEST_RECORDED" and control["registered_history"]["events"][-1]["event"] == event
        current = snapshot(root.parent)
        context = {"current_head": current.head, "current_workspace": current.fingerprint}
        validate_evidence(json.loads((root / "evidence" / green).read_bytes()), expected_success=True,
            require_test_execution=True, finding_id="FND-001", test_id="tests/test_x.py::test_x", **context)
        original(control["finding"], [json.loads((root / "evidence" / ref).read_bytes()) for ref in closure],
                 yaml.safe_load((root / "impact.yaml").read_bytes()), **context)
        assert tree_snapshot(root.parent) == before
        monkeypatch.setattr(maintenance, "validate_finding_closure_batch", real_validation_then_inject)
        request = {"reason": event["reason"], "operation_id": event["operation_id"],
                   "plan_hash": event["key_input"]["preview_sha256"], "decision_id": event["decision"]["id"]}
        if case == "after-validation-no-change":
            facts = maintenance._latest_request_observations(root, "FND-001", green, closure, **request)
            assert facts["key_input"] == event["key_input"] and facts["retry_key"] == event["retry_key"]
            assert set(facts) == {"candidate", "request", "sources", "impact", "green", "closure", "regression",
                                  "decision", "key_input", "retry_key", "history_bytes"}
        else:
            error = OSError if case == "after-validation-pending" else ProofHistoryError
            code = "TRANSACTION_RECOVERY_BLOCKED: unknown journal member" if case == "after-validation-pending" else "PROOF_HISTORY_CHANGED"
            with pytest.raises(error, match="^" + code + "$"):
                maintenance._latest_request_observations(root, "FND-001", green, closure, **request)
    assert calls == 1 and tree_snapshot(root.parent) == injected_tree
    if case == "after-validation-no-change":
        assert injected_tree == before and not os.path.lexists(retained)


@pytest.fixture(scope="module")
def _single_critical_template(tmp_path_factory):
    from harness.evidence_validator import validate_evidence
    from harness.workspace import snapshot

    template = tmp_path_factory.mktemp("single_critical_template")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("test_finding_transition.cli", cli)
        root = setup(template, trusted_scope=True)
        legacy = root / "findings/fnd-001.yaml"
        path = root / "findings/FND-001.yaml"
        initial = legacy.read_bytes()
        identity = (legacy.stat().st_dev, legacy.stat().st_ino)
        temporary = legacy.with_name(".single-critical-case-" + uuid4().hex + ".tmp")
        assert not os.path.lexists(temporary)
        legacy.rename(temporary)
        assert not os.path.lexists(path)
        temporary.rename(path)
        assert path.read_bytes() == initial and (path.stat().st_dev, path.stat().st_ino) == identity
        assert sorted(p.name for p in path.parent.iterdir()) == ["FND-001.yaml"]
        finding = yaml.safe_load(initial)
        assert finding["severity"] == "critical" and finding["status"] == "PROPOSED"
        finding["task_id"] = "TASK-001"
        path.write_text(yaml.safe_dump(finding, sort_keys=False))
        (template / "tests/test_y.py").write_text("def test_y():\n    assert True\n")
        commands = [
            ("task", "classify", "--level", "Q3", "--scope", "low", "--contract", "high", "--data", "low",
             "--authorization", "high", "--security", "high", "--concurrency", "none", "--deployment", "low"),
            ("impact", "adopt-path", "tests/test_y.py"), ("align", "init"), ("align", "freeze"),
            ("impact", "add-test", "tests/test_x.py"), ("impact", "add-test", "tests/test_y.py"),
        ]
        for args in commands:
            result = cli(template, *args)
            assert result.returncode == 0, result.stdout + result.stderr

        def joint_receipt():
            before = set((root / "evidence").glob("*.json"))
            command = shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                  "tests/test_x.py", "tests/test_y.py"])
            produced = cli(template, "evidence", "run", "--type", "unit_test", "--scope", "related",
                "--covered-test", "tests/test_x.py", "--covered-test", "tests/test_y.py", "--command", command)
            assert produced.returncode == 0, produced.stdout + produced.stderr
            created = set((root / "evidence").glob("*.json")) - before
            assert len(created) == 1
            receipt = created.pop()
            record = json.loads(receipt.read_bytes())
            current = snapshot(template)
            validate_evidence(record, current_head=current.head, current_workspace=current.fingerprint,
                              expected_success=True, require_test_execution=True)
            assert record["scope"] == "related" and set(record["covered_tests"]) == {"tests/test_x.py", "tests/test_y.py"}
            run, = record["test_execution"]["runs"]
            assert run["collected"] == run["passed"] == ["tests/test_x.py::test_x", "tests/test_y.py::test_y"]
            assert run["failed"] == run["assertion_failures"] == run["skipped"] == []
            assert run["exit_code"] == run["errors"] == 0
            return receipt.name

        node = "tests/test_x.py::test_x"
        red = collect_fixture_red(root, node)
        old_green = collect_current(root, node, finding=True)
        old_closure = joint_receipt()
        for args in [
            ("REPRODUCING", "--attempt", "Native fresh single-critical RED"),
            ("CONFIRMED", "--test", node, "--evidence", red), ("FIXING",), ("FIXED", "--evidence", old_green),
            ("VERIFIED", "--evidence", old_closure, "--critical-related-approved"), ("CLOSED",),
        ]:
            result = cli(template, "finding", "transition", "FND-001", *args)
            assert result.returncode == 0, result.stdout + result.stderr
        finding = yaml.safe_load(path.read_bytes())
        assert finding["severity"] == "critical" and finding["status"] == "CLOSED"
        assert finding["evidence"] == old_closure and "closure_evidence" not in finding
        approval = finding["closure"]
        assert approval["mode"] == "related" and approval["critical_related_approved"] is True
        assert approval["source"] == "user" and approval["approved_at"].strip()
        # Native flag models approved fixture input, never Task120 authorization.
        task_path = root / "current-task.yaml"
        task = yaml.safe_load(task_path.read_bytes())
        task["state"] = "VERIFYING"  # Synthetic task input, not a real Task transition/Gate.
        task_path.write_text(yaml.safe_dump(task, sort_keys=False))
        closed_raw = path.read_bytes()
        (template / "product_revision.py").write_text("revision = 1\n")
        green = collect_current(root, node, finding=True)
        closure = (joint_receipt(),)
        assert path.read_bytes() == closed_raw
    return template, green, closure, approval


@pytest.fixture
def fresh_single_critical_history_model(tmp_path, _single_critical_template, monkeypatch):
    """Native single/critical lifecycle from inception; model event NOT v4 commit."""
    import base64
    import copy
    from datetime import datetime

    from harness import proof_history as history
    from harness.decision import accept, propose
    from harness.workspace import snapshot

    monkeypatch.setattr("test_finding_transition.cli", cli)
    template, green, closure, approval = _single_critical_template
    shutil.copytree(template, tmp_path, dirs_exist_ok=True)
    subprocess.run(["git", "update-index", "-q", "--refresh"], cwd=tmp_path, check=False)
    root = tmp_path / ".harness"
    path = root / "findings/FND-001.yaml"
    closed_raw = path.read_bytes()
    original_receipts = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                         for p in (root / "evidence").iterdir() if p.is_file()}
    accepted_preview = preview(root, green, closure, reason="Unpublished native single-critical model")
    plan = accepted_preview["plan"]
    assert plan["proof_kind"] == "single" and len(plan["new_closure"]) == 1 and plan["directory_before"] == {"state": "absent"}
    grant = {"version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
             "preview_sha256": accepted_preview["plan_hash"]}
    choice = propose(root, {"topic": "Fresh single-critical structural model", "question": "Accept exact model preview?",
        "context": ["Disposable native source model, NOT Task120/v4 publication"],
        "options": [{"id": "maintain", "description": "Model exact preview", "proof_maintenance_authorization": grant},
                    {"id": "keep", "description": "No maintenance"}],
        "recommendation": {"option": "maintain", "reasons": ["Fixture control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    decision_raw = (root / "decisions" / (accepted["id"] + ".yaml")).read_bytes()
    directory = root / "proof-maintenance"
    assert not os.path.lexists(directory)
    directory.mkdir()  # Inception inode for unpublished model, not domain publication.
    info = directory.stat()
    event = {key: copy.deepcopy(plan[key]) for key in (
        "operation_id", "task_id", "finding_id", "finding_status", "origin", "before_finding_sha256",
        "immutable_finding_sha256", "old_green", "new_green", "proof_kind", "old_closure", "new_closure", "reason")}
    maintained_at = datetime.now(UTC).isoformat()
    event.update(schema="finding-proof-maintenance-event/v1", version=1, sequence=1, previous_event=None,
        before_finding_base64=base64.b64encode(closed_raw).decode(), registered_receipts=copy.deepcopy(plan["registered_receipts"]),
        decision={"id": accepted["id"], "option": "maintain", "sha256": "sha256:" + hashlib.sha256(decision_raw).hexdigest(),
                  "raw_base64": base64.b64encode(decision_raw).decode()},
        maintained_at=maintained_at, publication_id=uuid4().hex, directory_identity=[info.st_dev, info.st_ino])
    key = {name: plan[name] for name in ("version", "operation_id", "task_id", "finding_id", "target_head",
        "target_workspace", "proof_kind", "required_tests_sha256", "regression_file_sha256")}
    key.update(green={name: plan["new_green"][name] for name in ("ref", "sha256")},
        closure=[{name: row[name] for name in ("ref", "sha256")} for row in plan["new_closure"]],
        decision={name: event["decision"][name] for name in ("id", "option", "sha256")}, preview_sha256=accepted_preview["plan_hash"])
    event["key_input"] = key
    event["retry_key"] = "sha256:" + hashlib.sha256(history.canonical_json(key)).hexdigest()
    after = yaml.safe_load(closed_raw)
    after["regression_test"] = history.advance_green_history(after["regression_test"], plan["old_green"]["ref"],
        plan["new_green"]["ref"], refreshed_at=maintained_at)
    after["evidence"] = closure[0]
    assert "closure_evidence" not in after and after["closure"] == approval
    reference = {"ref": "proof-maintenance/" + plan["operation_id"] + ".json", "sha256": "sha256:" + "0" * 64}
    after["proof_maintenance"] = {"version": 1, "origin": copy.deepcopy(plan["origin"]), "events": [reference]}
    event["output_finding_sha256"] = "sha256:" + hashlib.sha256(history.finding_output_bytes(after)).hexdigest()
    event_raw = history.canonical_json(event)
    reference["sha256"] = "sha256:" + hashlib.sha256(event_raw).hexdigest()
    (root / reference["ref"]).write_bytes(event_raw)
    path.write_text(yaml.safe_dump(after, sort_keys=False))
    before = tree_snapshot(tmp_path)
    control = history.validate_registered_history(root, yaml.safe_load(path.read_bytes()), current_head=snapshot(tmp_path).head)
    assert len(control["events"]) == 1 and control["events"][0]["event"] == event and tree_snapshot(tmp_path) == before
    for original, (raw, device, inode) in original_receipts.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)
    return root, green, closure, path, event


@pytest.mark.parametrize("case", ["single-critical-matching", "single-critical-current-uncovered", "single-critical-native-failed"])
def test_latest_request_single_critical_current_proof(fresh_single_critical_history_model, case):
    from harness.evidence_validator import (
        EvidenceValidationError,
        validate_evidence,
        validate_finding_closure_evidence,
    )
    from harness.proof_maintenance import (
        _finding_observations,
        _latest_request_observations,
    )
    from harness.transaction_recovery import publication_admission
    from harness.workspace import snapshot

    root, green, closure, path, event = fresh_single_critical_history_model
    originals = {p: (p.read_bytes(), p.stat().st_dev, p.stat().st_ino)
                 for p in (root / "evidence").iterdir() if p.is_file()}
    approval = yaml.safe_load(path.read_bytes())["closure"]
    impact = yaml.safe_load((root / "impact.yaml").read_bytes())
    if case == "single-critical-current-uncovered":
        additional = "tests/test_y.py::test_y"
        assert "def test_y():" in (root.parent / "tests/test_y.py").read_text()
        assert additional not in impact["impact"]["required_tests"]
        impact["impact"]["required_tests"].append(additional)
        (root / "impact.yaml").write_text(yaml.safe_dump(impact, sort_keys=False))
        code = "RELATED_TEST_COVERAGE_MISSING"
    elif case == "single-critical-native-failed":
        node = "tests/test_x.py::test_x"
        command = "HARNESS_FINDING_RED=1 " + shlex.join([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", node])
        produced = cli(root.parent, "evidence", "run", "--type", "unit_test", "--scope", "related",
            "--covered-test", node, "--command", command)
        assert produced.returncode == 0, produced.stdout + produced.stderr
        created = set((root / "evidence").glob("*.json")) - set(originals)
        assert len(created) == 1
        closure = (created.pop().name,)
        failed = json.loads((root / "evidence" / closure[0]).read_bytes())
        current = snapshot(root.parent)
        validate_evidence(failed, current_head=current.head, current_workspace=current.fingerprint,
            expected_success=False, require_test_execution=True)
        run, = failed["test_execution"]["runs"]
        assert run["exit_code"] == 1 and run["errors"] == 0 and run["skipped"] == []
        assert run["collected"] == run["failed"] == run["assertion_failures"] == [node] and run["passed"] == []
        code = "EVIDENCE_RESULT_MISMATCH"
    before = tree_snapshot(root.parent)
    with publication_admission(root):
        control = _finding_observations(root, "FND-001", operation_id=event["operation_id"])
        assert control["candidate"] == "LATEST_RECORDED" and len(control["registered_history"]["events"]) == 1
        assert control["finding"]["severity"] == "critical" and control["finding"]["closure"] == approval
        assert control["finding"]["evidence"] and "closure_evidence" not in control["finding"]
        current = snapshot(root.parent)
        context = {"current_head": current.head, "current_workspace": current.fingerprint}
        validate_evidence(json.loads((root / "evidence" / green).read_bytes()), expected_success=True,
            require_test_execution=True, finding_id="FND-001", test_id="tests/test_x.py::test_x", **context)
        record = json.loads((root / "evidence" / closure[0]).read_bytes())
        request = {"reason": event["reason"], "operation_id": event["operation_id"],
                   "plan_hash": event["key_input"]["preview_sha256"], "decision_id": event["decision"]["id"]}
        if case == "single-critical-matching":
            validate_finding_closure_evidence(control["finding"], record, impact, **context)
            facts = _latest_request_observations(root, "FND-001", green, closure, **request)
            assert facts["key_input"] == event["key_input"] and facts["retry_key"] == event["retry_key"]
            assert facts["closure"]["kind"] == "single" and len(facts["closure"]["members"]) == 1
            assert set(facts) == {"candidate", "request", "sources", "impact", "green", "closure", "regression",
                                  "decision", "key_input", "retry_key", "history_bytes"}
        else:
            if case == "single-critical-current-uncovered":
                validate_evidence(record, expected_success=True, require_test_execution=True, **context)
                assert additional not in record["covered_tests"]
            with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
                validate_finding_closure_evidence(control["finding"], record, impact, **context)
            with pytest.raises(EvidenceValidationError, match="^" + code + "$"):
                _latest_request_observations(root, "FND-001", green, closure, **request)
    assert tree_snapshot(root.parent) == before and yaml.safe_load(path.read_bytes())["closure"] == approval
    for original, (raw, device, inode) in originals.items():
        assert original.read_bytes() == raw and (original.stat().st_dev, original.stat().st_ino) == (device, inode)


@pytest.mark.parametrize("case", ["legacy-batch-absent", "maintained-single-critical-existing"])
def test_prepared_payloads_bind_actual_handle_without_canonical_publish(request, case):
    # D0 preparatory GREEN: actual private prepare/probe, never publish or claim
    # candidate schemas/structural model equal a durable domain commit.
    import base64

    from jsonschema import validate

    from harness import proof_history as history
    from harness.decision import accept, propose
    from harness.proof_maintenance import (
        _finding_observations,
        _first_operation_observations,
        _prepared_publication_payloads,
    )
    from harness.publication_owned_directory import prepare_owned_directory
    from harness.schema_resources import read_schema
    from harness.transaction import StagedArtifact
    from harness.transaction_recovery import publication_admission

    if case == "legacy-batch-absent":
        root, green, closure, path = request.getfixturevalue("terminal_candidate")
        assert not os.path.lexists(root / "proof-maintenance")
        expected_sequence = 1
    else:
        root, green, closure, path, previous_event = request.getfixturevalue("fresh_single_critical_history_model")
        expected_sequence = 2
    selected_preview = preview(root, green, closure, reason="D0 candidate payloads only; no canonical publication")
    plan = selected_preview["plan"]
    choice = propose(root, {"topic": "D0 exact private payload model", "question": "Accept exact current preview?",
        "context": ["Only synthetic private preparation; not Task120 runtime authority"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected_preview["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["Fixture source control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    before = tree_snapshot(root.parent)
    original_raw = path.read_bytes()
    original = yaml.safe_load(original_raw)
    directory_before = None if not os.path.lexists(root / "proof-maintenance") else (
        (root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino)
    with publication_admission(root):
        classified = _finding_observations(root, "FND-001", operation_id=plan["operation_id"])
        assert classified["candidate"] == "FIRST" and classified["target"]["node"] is None
        first = _first_operation_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected_preview["plan_hash"], decision_id=accepted["id"])
        for source, (_, _, initial) in classified["sources"].items():
            assert first["current"]["sources"][source][2] == initial
        assert first["current"]["root_identity"] == classified["root_identity"]
        assert first["current"]["finding_namespace"] == classified["namespace"]
        premise = "absent" if directory_before is None else directory_before
        with prepare_owned_directory(root, maintenance_operation_id=plan["operation_id"], directory_before=premise) as prepared:
            publication_id, identity, mode = prepared.publication_id, prepared.directory_identity, prepared.mode
            assert mode == ("create" if directory_before is None else "existing")
            candidates = _prepared_publication_payloads(root, first, prepared)
            assert set(candidates) == {"artifacts", "expected_sources", "event", "finding"}
            event_artifact, finding_artifact = candidates["artifacts"]
            assert type(event_artifact) is type(finding_artifact) is StagedArtifact
            event, after = candidates["event"], candidates["finding"]
            validate(event, read_schema("finding-proof-maintenance-event.schema.json"))
            validate(after, read_schema("adversarial-finding.schema.json"))
            assert json.loads(event_artifact.content) == event and yaml.safe_load(finding_artifact.content) == after
            assert event_artifact.relative_path == "proof-maintenance/" + plan["operation_id"] + ".json"
            assert finding_artifact.relative_path == "findings/FND-001.yaml"
            assert event_artifact.replace is False and finding_artifact.replace is True
            assert candidates["expected_sources"] == {event_artifact.relative_path: None, finding_artifact.relative_path: original_raw}
            assert event["publication_id"] == publication_id and event["directory_identity"] == list(identity)
            assert event["sequence"] == expected_sequence
            assert event["previous_event"] == (None if expected_sequence == 1 else plan["prior_events"][-1])
            assert event["registered_receipts"] == (plan["registered_receipts"] if expected_sequence == 1 else None)
            assert base64.b64decode(event["before_finding_base64"], validate=True) == original_raw
            assert event["before_finding_sha256"] == "sha256:" + hashlib.sha256(original_raw).hexdigest()
            for name in ("operation_id", "task_id", "finding_id", "finding_status", "origin", "immutable_finding_sha256",
                         "old_green", "new_green", "proof_kind", "old_closure", "new_closure", "reason"):
                assert event[name] == plan[name]
            decision_raw = (root / "decisions" / (accepted["id"] + ".yaml")).read_bytes()
            assert base64.b64decode(event["decision"]["raw_base64"], validate=True) == decision_raw
            assert event["decision"]["id"] == accepted["id"] and event["decision"]["option"] == "maintain"
            assert event["decision"]["sha256"] == "sha256:" + hashlib.sha256(decision_raw).hexdigest()
            assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(original)
            assert after["proof_maintenance"]["origin"] == plan["origin"]
            assert after["proof_maintenance"]["events"][:-1] == plan["prior_events"]
            assert after["proof_maintenance"]["events"][-1] == {
                "ref": event_artifact.relative_path, "sha256": "sha256:" + hashlib.sha256(event_artifact.content).hexdigest()}
            assert event["output_finding_sha256"] == "sha256:" + hashlib.sha256(history.finding_output_bytes(after)).hexdigest()
            assert set(event["key_input"]) == {"version", "operation_id", "task_id", "finding_id", "target_head", "target_workspace",
                "green", "proof_kind", "closure", "decision", "preview_sha256", "required_tests_sha256", "regression_file_sha256"}
            assert event["key_input"]["preview_sha256"] == selected_preview["plan_hash"]
            history._event_bindings(event)  # Pure structural control, not canonical installed-history validation.
            assert event["retry_key"] == "sha256:" + hashlib.sha256(json.dumps(event["key_input"], sort_keys=True,
                separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
            assert len(event_artifact.content) <= 4 * 1024 * 1024 and len(finding_artifact.content) <= 1024 * 1024
            assert path.read_bytes() == original_raw and not os.path.lexists(root / event_artifact.relative_path)
            assert not list((root / ".transactions").iterdir())
            if directory_before is None:
                assert not os.path.lexists(root / "proof-maintenance") and "evidence" not in after
            else:
                assert identity == directory_before and after["closure"] == original["closure"]
                assert after["evidence"] == closure[0] and "closure_evidence" not in after
                assert event["previous_event"]["ref"].endswith(previous_event["operation_id"] + ".json")
    after_tree = tree_snapshot(root.parent)
    assert all(after_tree[name] == value for name, value in before.items())
    added = set(after_tree) - set(before)
    assert added and all(name in {".harness/.transactions", ".harness/.publication-retained"}
        or name.startswith(".harness/.publication-retained/") for name in added)
    assert path.read_bytes() == original_raw
    if directory_before is None:
        assert not os.path.lexists(root / "proof-maintenance")
    else:
        assert ((root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino) == directory_before


@pytest.mark.parametrize("case", ["legacy-batch-absent-commits", "legacy-batch-after-policy-task-inode-refuses"])
def test_published_payload_callback_preserves_original_epoch(terminal_candidate, monkeypatch, tmp_path_factory, case):
    # Explicit D1a preparation GREEN. Real P004 publication in disposable repo,
    # never public apply/result/retry authority or actual Task120 maintenance.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import source_access, workspace
    from harness.decision import accept, propose
    from harness.publication_owned_directory import (
        prepare_owned_directory,
        publish_owned_directory,
    )
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, green, closure, path = terminal_candidate
    selected = preview(root, green, closure, reason="D1a synthetic callback epoch control")
    plan = selected["plan"]
    choice = propose(root, {"topic": "D1a disposable callback control", "question": "Accept exact synthetic preview?",
        "context": ["Not Task120 runtime; only disposable publication witness"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["Controlled fixture"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    assert not os.path.lexists(root / "proof-maintenance")
    original_finding = history.read_finding_snapshot(root, path)
    original = yaml.safe_load(original_finding.content)
    task_path = root / "current-task.yaml"
    original_task = history._bounded_snapshot(root, task_path, sys.maxsize)
    refusal = case == "legacy-batch-after-policy-task-inode-refuses"
    preserved = tmp_path_factory.mktemp("d1a-preserved-task") / "original-task.yaml" if refusal else None
    if preserved is not None:
        assert not preserved.is_relative_to(root.parent) and not preserved.exists()
    entered, returned, policy_successes, injections = [], [], [], []
    outcome = PublicationOutcome()
    with publication_admission(root):
        classified = maintenance._finding_observations(root, "FND-001", operation_id=plan["operation_id"])
        assert classified["candidate"] == "FIRST" and classified["target"]["node"] is None
        first = maintenance._first_operation_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        for source, (_, _, initial) in classified["sources"].items():
            assert first["current"]["sources"][source][2] == initial
        assert first["current"]["root_identity"] == classified["root_identity"]
        assert first["current"]["finding_namespace"] == classified["namespace"]
        with prepare_owned_directory(root, maintenance_operation_id=plan["operation_id"], directory_before="absent") as prepared:
            publication_id, identity = prepared.publication_id, prepared.directory_identity
            payloads = maintenance._prepared_publication_payloads(root, first, prepared)
            event_artifact, finding_artifact = payloads["artifacts"]
            real_policy = maintenance.validate_finding_closure_batch

            def after_real_policy(*args, **kwargs):
                result = real_policy(*args, **kwargs)
                policy_successes.append("real validator returned")
                if refusal and not injections:
                    assert history._bounded_snapshot(root, task_path, sys.maxsize) == original_task
                    original_mode = stat.S_IMODE(task_path.stat().st_mode)
                    task_path.rename(preserved)  # Outside repo/workspace/owned slots; keep old inode.
                    task_path.write_bytes(original_task.content)
                    task_path.chmod(original_mode)
                    replacement = history._bounded_snapshot(root, task_path, sys.maxsize)
                    assert replacement.content == original_task.content
                    assert (replacement.device, replacement.inode) != (original_task.device, original_task.inode)
                    injections.append(replacement)
                return result

            monkeypatch.setattr(maintenance, "validate_finding_closure_batch", after_real_policy)

            def after_publish():
                assert outcome.committed is False
                assert (root / ".transactions" / (publication_id + ".json")).is_file()
                assert path.read_bytes() == finding_artifact.content
                assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
                assert prepared.directory_identity == identity
                entered.append("installed, own journal, not committed")
                result = maintenance._validate_published_payloads(root, first, prepared, payloads)
                assert result is None
                returned.append("private callback returned, not a result")

            if refusal:
                with pytest.raises(history.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$") as error:
                    publish_owned_directory(prepared, payloads["artifacts"], expected_sources=payloads["expected_sources"],
                        expected_finding_identity=(first["current"]["sources"][path][2].device,
                                                   first["current"]["sources"][path][2].inode),
                        after_publish=after_publish, outcome=outcome)
                assert not getattr(error.value, "__notes__", [])  # Any failed engine abort is unexpected; retain/fail.
                assert outcome.committed is False and returned == []
                assert history.read_finding_snapshot(root, path) == original_finding
                assert not os.path.lexists(root / "proof-maintenance")
                assert len(injections) == 1 and len(policy_successes) == 1
                assert history._bounded_snapshot(root, task_path, sys.maxsize) == injections[0]
                assert preserved.read_bytes() == original_task.content
                assert (preserved.stat().st_dev, preserved.stat().st_ino) == (original_task.device, original_task.inode)
            else:
                publish_owned_directory(prepared, payloads["artifacts"], expected_sources=payloads["expected_sources"],
                    expected_finding_identity=(first["current"]["sources"][path][2].device,
                                               first["current"]["sources"][path][2].inode),
                    after_publish=after_publish, outcome=outcome)
                assert outcome.committed is True and len(returned) == 1 and len(policy_successes) == 1
                assert path.read_bytes() == finding_artifact.content
                assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
                assert ((root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino) == identity
                assert history._immutable_finding_bytes(yaml.safe_load(path.read_bytes())) == history._immutable_finding_bytes(original)
            assert len(entered) == 1 and not list((root / ".transactions").iterdir())
            assert (root / ".publication-retained" / publication_id).is_dir()  # Exact own slot exists; no retained scan/read.
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            if source == path or (refusal and source == task_path):
                continue
            assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            if refusal and root / name == task_path:
                continue
            actual = history._bounded_snapshot(root, root / name, history._EVENT_BYTES if name.endswith(accepted["id"] + ".yaml") else sys.maxsize)
            assert actual.content == raw and [actual.device, actual.inode] == first["carrier"]["identities"][name]
        assert source_access.members(root / "findings", "*.yaml") == first["current"]["finding_namespace"]
        assert workspace.snapshot(root.parent) == first["current"]["workspace"]
    # Injection and engine private objects intentionally retained. No recovery,
    # Task restore, manual rollback, scan of retired slots or successful retry.


@pytest.mark.parametrize("case", ["existing-single-critical-commits", "existing-single-critical-after-policy-green-inode-refuses"])
def test_published_single_critical_payloads_preserve_existing_epoch(fresh_single_critical_history_model, monkeypatch, tmp_path_factory, case):
    # D1b TEST-ONLY coverage of accepted production paths. Input event remains
    # structural model, NOT a historical v4 commit or actual Task120 approval.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import source_access, workspace
    from harness.decision import accept, propose
    from harness.evidence_validator import (
        validate_evidence,
        validate_finding_closure_evidence,
    )
    from harness.publication_owned_directory import (
        prepare_owned_directory,
        publish_owned_directory,
    )
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, model_green, closure, path, model_event = fresh_single_critical_history_model
    original_finding = history.read_finding_snapshot(root, path)
    original = yaml.safe_load(original_finding.content)
    approval = original["closure"]
    assert original["severity"] == "critical" and original["status"] == "CLOSED"
    assert approval["critical_related_approved"] is True and approval["source"] == "user" and approval["approved_at"].strip()
    assert "evidence" in original and "closure_evidence" not in original
    old_reference, = original["proof_maintenance"]["events"]
    old_event_snapshot = history.read_event_snapshot(root, old_reference["ref"])
    assert json.loads(old_event_snapshot.content) == model_event
    directory = root / "proof-maintenance"
    directory_identity = (directory.stat().st_dev, directory.stat().st_ino)
    assert list(directory_identity) == model_event["directory_identity"]
    # Collection MUST precede new preview/first observer, including its Task
    # budget updates. Unchanged native collector creates genuinely NEW receipt.
    green = collect_current(root, original["regression_test"]["path"], finding=True)
    assert green != model_green and path.read_bytes() == original_finding.content
    green_path = root / "evidence" / green
    original_green = history._bounded_snapshot(root, green_path, history._EVENT_BYTES)
    current = workspace.snapshot(root.parent)
    context = {"current_head": current.head, "current_workspace": current.fingerprint}
    validate_evidence(json.loads(original_green.content), **context, expected_success=True, require_test_execution=True,
        finding_id="FND-001", test_id=original["regression_test"]["path"])
    impact = yaml.safe_load((root / "impact.yaml").read_bytes())
    validate_finding_closure_evidence(original, json.loads((root / "evidence" / closure[0]).read_bytes()), impact, **context)
    selected = preview(root, green, closure, reason="D1b existing single-critical synthetic publication")
    plan = selected["plan"]
    assert plan["operation_id"] != model_event["operation_id"] and plan["proof_kind"] == "single"
    assert plan["directory_before"] == {"state": "existing", "device": directory_identity[0], "inode": directory_identity[1]}
    choice = propose(root, {"topic": "D1b two disposable existing-single controls", "question": "Accept new exact preview?",
        "context": ["Not actual Task120 runtime; prior event remains structural"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["Finite fixture control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    original_task = history._bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
    refusal = case == "existing-single-critical-after-policy-green-inode-refuses"
    preserved = tmp_path_factory.mktemp("d1b-preserved-green") / "original-green.json" if refusal else None
    if preserved is not None:
        assert not preserved.is_relative_to(root.parent) and not preserved.exists()
    entered, returned, policy_successes, injections = [], [], [], []
    outcome = PublicationOutcome()
    with publication_admission(root):
        classified = maintenance._finding_observations(root, "FND-001", operation_id=plan["operation_id"])
        assert classified["candidate"] == "FIRST" and classified["target"]["node"] is None
        first = maintenance._first_operation_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        for source, (_, _, initial) in classified["sources"].items():
            assert first["current"]["sources"][source][2] == initial
        assert first["current"]["root_identity"] == classified["root_identity"]
        assert first["current"]["finding_namespace"] == classified["namespace"]
        assert first["current"]["sources"][root / "current-task.yaml"][2] == original_task
        assert first["current"]["sources"][green_path][2] == original_green
        with prepare_owned_directory(root, maintenance_operation_id=plan["operation_id"], directory_before=directory_identity) as prepared:
            publication_id = prepared.publication_id
            assert prepared.mode == "existing" and prepared.directory_identity == directory_identity
            payloads = maintenance._prepared_publication_payloads(root, first, prepared)
            event_artifact, finding_artifact = payloads["artifacts"]
            event = payloads["event"]
            assert event["sequence"] == 2 and event["registered_receipts"] is None
            assert event["previous_event"] == old_reference and event["origin"] == original["proof_maintenance"]["origin"]
            real_policy = maintenance.validate_finding_closure_evidence

            def after_real_policy(*args, **kwargs):
                result = real_policy(*args, **kwargs)
                policy_successes.append("real single/critical policy returned")
                if refusal and not injections:
                    assert entered == ["installed, own journal, not committed"]
                    assert history._bounded_snapshot(root, green_path, history._EVENT_BYTES) == original_green
                    original_mode = stat.S_IMODE(green_path.stat().st_mode)
                    green_path.rename(preserved)
                    green_path.write_bytes(original_green.content)
                    green_path.chmod(original_mode)
                    replacement = history._bounded_snapshot(root, green_path, history._EVENT_BYTES)
                    assert replacement.content == original_green.content
                    assert (replacement.device, replacement.inode) != (original_green.device, original_green.inode)
                    injections.append(replacement)
                return result

            # Install before publish, but do NOT replace file until REAL policy
            # succeeds INSIDE callback. No production hook/fake predicate.
            monkeypatch.setattr(maintenance, "validate_finding_closure_evidence", after_real_policy)
            assert injections == [] and history._bounded_snapshot(root, green_path, history._EVENT_BYTES) == original_green

            def after_publish():
                assert outcome.committed is False and injections == []
                assert (root / ".transactions" / (publication_id + ".json")).is_file()
                assert path.read_bytes() == finding_artifact.content
                assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
                assert prepared.directory_identity == directory_identity
                entered.append("installed, own journal, not committed")
                result = maintenance._validate_published_payloads(root, first, prepared, payloads)
                assert result is None
                returned.append("callback returned before engine commit")

            if refusal:
                with pytest.raises(history.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$") as error:
                    publish_owned_directory(prepared, payloads["artifacts"], expected_sources=payloads["expected_sources"],
                        expected_finding_identity=(first["current"]["sources"][path][2].device,
                                                   first["current"]["sources"][path][2].inode),
                        after_publish=after_publish, outcome=outcome)
                assert not getattr(error.value, "__notes__", [])
                assert outcome.committed is False and returned == []
                assert history.read_finding_snapshot(root, path) == original_finding
                assert not os.path.lexists(root / event_artifact.relative_path)
                assert len(injections) == 1
                assert history._bounded_snapshot(root, green_path, history._EVENT_BYTES) == injections[0]
                assert preserved.read_bytes() == original_green.content
                assert (preserved.stat().st_dev, preserved.stat().st_ino) == (original_green.device, original_green.inode)
                assert yaml.safe_load(path.read_bytes())["closure"] == approval
            else:
                publish_owned_directory(prepared, payloads["artifacts"], expected_sources=payloads["expected_sources"],
                    expected_finding_identity=(first["current"]["sources"][path][2].device,
                                               first["current"]["sources"][path][2].inode),
                    after_publish=after_publish, outcome=outcome)
                assert outcome.committed is True and len(returned) == 1 and injections == []
                assert path.read_bytes() == finding_artifact.content
                assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
                after = yaml.safe_load(path.read_bytes())
                assert after["closure"] == approval and after["evidence"] == closure[0] and "closure_evidence" not in after
                assert after["proof_maintenance"]["origin"] == original["proof_maintenance"]["origin"]
                assert after["proof_maintenance"]["events"][:-1] == [old_reference]
                chain = after["regression_test"]["green_evidence_history"]
                assert chain[:-1] == original["regression_test"].get("green_evidence_history", [])
                assert chain[-1] == {"previous": model_green, "current": green, "refreshed_at": event["maintained_at"]}
                assert after["regression_test"]["green_evidence"] == green
                assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(original)
            assert len(entered) == len(policy_successes) == 1
            assert history.read_event_snapshot(root, old_reference["ref"]) == old_event_snapshot
            assert (directory.stat().st_dev, directory.stat().st_ino) == directory_identity
            assert not list((root / ".transactions").iterdir())
            assert (root / ".publication-retained" / publication_id).is_dir()  # Own exact slot only, no manifest read/scan.
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            if source == path or (refusal and source == green_path):
                continue
            assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            actual = history._bounded_snapshot(root, root / name, history._EVENT_BYTES if name.endswith(accepted["id"] + ".yaml") else sys.maxsize)
            assert actual.content == raw and [actual.device, actual.inode] == first["carrier"]["identities"][name]
        assert history._bounded_snapshot(root, root / "current-task.yaml", sys.maxsize) == original_task
        assert source_access.members(root / "findings", "*.yaml") == first["current"]["finding_namespace"]
        assert workspace.snapshot(root.parent) == first["current"]["workspace"]
    # Retain physical receipt injection/original saved inode/private payloads.
    # No restore, recovery, cleanup, retired manifest read or retry admission.


@pytest.mark.parametrize("case", ["first-before-prepare", "latest-recorded-before-current-index", "first-classifier-task-epoch-drift"])
def test_request_observations_select_branch_and_preserve_classifier_epoch(request, monkeypatch, tmp_path_factory, case):
    # D1c preparation GREEN: actual independent observer components, NOT apply
    # or durable retry. No P004 prepare/probe/publish allowed in these controls.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory as directory_owner
    from harness.decision import accept, propose
    from harness.transaction_recovery import publication_admission

    latest = case == "latest-recorded-before-current-index"
    drift = case == "first-classifier-task-epoch-drift"
    if latest:
        root, green, closure, path, event = request.getfixturevalue("fresh_single_critical_history_model")
        arguments = {"reason": event["reason"], "operation_id": event["operation_id"],
            "plan_hash": event["key_input"]["preview_sha256"], "decision_id": event["decision"]["id"]}
        selected = None
        # Explicit SYNTHETIC unaccepted current-index input. Native selected
        # Decision/receipts/model facts stay untouched. Do not restore index.
        index_path = root / "decisions/index.yaml"
        original_index = index_path.read_bytes()
        index_path.write_text("decisions: D1c-synthetic-unaccepted-index\n")
        assert index_path.read_bytes() != original_index
    else:
        root, green, closure, path = request.getfixturevalue("terminal_candidate")
        selected = preview(root, green, closure, reason="D1c FIRST private observer routing")
        plan = selected["plan"]
        choice = propose(root, {"topic": "D1c disposable observation control", "question": "Accept exact FIRST preview?",
            "context": ["Private facts only; no prepare/publication/runtime authority"],
            "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
                "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
                "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
            "recommendation": {"option": "maintain", "reasons": ["Fixture control"], "tradeoffs": []},
            "scope": ["FND-001"], "constraints": []})
        accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
        arguments = {"reason": plan["reason"], "operation_id": plan["operation_id"],
            "plan_hash": selected["plan_hash"], "decision_id": accepted["id"]}
        index_path = root / "decisions/index.yaml"
    original_finding = history.read_finding_snapshot(root, path)
    finding = yaml.safe_load(original_finding.content)
    task_path = root / "current-task.yaml"
    original_task = history._bounded_snapshot(root, task_path, sys.maxsize)
    decision_path = root / "decisions" / (arguments["decision_id"] + ".yaml")
    directory = root / "proof-maintenance"
    directory_identity = (directory.stat().st_dev, directory.stat().st_ino) if latest else None
    assert latest or not os.path.lexists(directory)
    saved_task = tmp_path_factory.mktemp("d1c-preserved-task") / "original-task.yaml" if drift else None
    if saved_task is not None:
        assert not saved_task.is_relative_to(root.parent) and not saved_task.exists()
    known = {path: (root, history._FINDING_BYTES, original_finding),
             task_path: (root, sys.maxsize, original_task)}
    for source, limit in [(root / "impact.yaml", sys.maxsize), (index_path, sys.maxsize),
                          (decision_path, history._EVENT_BYTES)]:
        known[source] = (root, limit, history._bounded_snapshot(root, source, limit))
    refs = {green, *closure}
    for phase in ("red", "green", "closure"):
        refs.update(ref for ref, _ in history._historical_references(finding, phase))
    for reference in refs:
        source = root / "evidence" / history._reference_name(reference)
        known[source] = (root, history._EVENT_BYTES, history._bounded_snapshot(root, source, history._EVENT_BYTES))
    for reference in finding.get("proof_maintenance", {}).get("events", []):
        source = root / reference["ref"]
        known[source] = (root, history._EVENT_BYTES, history.read_event_snapshot(root, reference["ref"]))
    regression_path = root.parent / finding["regression_test"]["path"].split("::", 1)[0]
    known[regression_path] = (root.parent, sys.maxsize, history._bounded_snapshot(root.parent, regression_path, sys.maxsize))
    classifications, first_successes, replacements = [], [], []
    real_classify, real_first = maintenance._finding_observations, maintenance._first_operation_observations

    def record_classification(*args, **kwargs):
        result = real_classify(*args, **kwargs)
        if kwargs.get("operation_id") == arguments["operation_id"]:
            classifications.append(result)
        return result

    def later_consistent_first(*args, **kwargs):
        assert drift and classifications and classifications[0]["candidate"] == "FIRST"
        assert classifications[0]["sources"][task_path][2] == original_task
        assert history._bounded_snapshot(root, task_path, sys.maxsize) == original_task
        original_mode = stat.S_IMODE(task_path.stat().st_mode)
        task_path.rename(saved_task)
        task_path.write_bytes(original_task.content)
        task_path.chmod(original_mode)
        replacement = history._bounded_snapshot(root, task_path, sys.maxsize)
        assert replacement.content == original_task.content
        assert (replacement.device, replacement.inode) != (original_task.device, original_task.inode)
        replacements.append(replacement)
        result = real_first(*args, **kwargs)  # REAL B1b succeeds at its later internally valid epoch.
        assert result["current"]["sources"][task_path][2] == replacement
        first_successes.append(result)
        return result

    def forbidden_preparation(*args, **kwargs):
        raise AssertionError("D1c observation must not invoke P004 prepare/probe/publish")

    # Safety tripwire, not fake success: any accidental forbidden effect fails
    # BEFORE doing it. Genuine fixture native setup finished before installation.
    for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
        monkeypatch.setattr(directory_owner, name, forbidden_preparation)
    monkeypatch.setattr(maintenance, "_finding_observations", record_classification)
    if drift:
        monkeypatch.setattr(maintenance, "_first_operation_observations", later_consistent_first)
    with publication_admission(root):
        assert not list((root / ".transactions").iterdir())
        if latest:
            # Real A component must reject this malformed current index. This
            # is NOT called by router; latest must use C2b without A prefix.
            with pytest.raises(history.ProofHistoryError, match="^PROOF_MAINTENANCE_GRANT_INVALID$"):
                maintenance._read_current_maintenance_authority(root, "FND-001", arguments["decision_id"],
                    arguments["operation_id"], arguments["plan_hash"])
        if drift:
            with pytest.raises(history.ProofHistoryError, match="^PROOF_HISTORY_CHANGED$"):
                maintenance._request_observations(root, "FND-001", green, closure, **arguments)
            assert len(first_successes) == len(replacements) == 1
            assert first_successes[0]["current"]["result"]["plan_hash"] == arguments["plan_hash"]
            assert first_successes[0]["current"]["sources"][task_path][2] != classifications[0]["sources"][task_path][2]
            assert history._bounded_snapshot(root, task_path, sys.maxsize) == replacements[0]
            assert saved_task.read_bytes() == original_task.content
            assert (saved_task.stat().st_dev, saved_task.stat().st_ino) == (original_task.device, original_task.inode)
        else:
            observed = maintenance._request_observations(root, "FND-001", green, closure, **arguments)
            assert set(observed) == {"candidate", "classified", "facts"}
            assert observed["classified"] is classifications[0]  # ORIGINAL classifier, not internal later reclassification.
            if latest:
                assert observed["candidate"] == "LATEST_RECORDED"
                assert observed["facts"]["key_input"] == event["key_input"]
                assert observed["facts"]["retry_key"] == event["retry_key"]
                assert observed["classified"]["target"]["node"] is not None
                assert observed["facts"]["decision"]["snapshot"].content == known[decision_path][2].content
                assert index_path.read_bytes() == b"decisions: D1c-synthetic-unaccepted-index\n"
            else:
                assert observed["candidate"] == "FIRST" and observed["classified"]["target"]["node"] is None
                assert observed["facts"]["current"]["result"]["plan"] == selected["plan"]
                assert observed["facts"]["current"]["result"]["plan_hash"] == selected["plan_hash"]
                assert observed["facts"]["carrier"]["decision_id"] == arguments["decision_id"]
        assert not list((root / ".transactions").iterdir())
        for source, (read_root, limit, snapshot) in known.items():
            if drift and source == task_path:
                continue
            assert history._bounded_snapshot(read_root, source, limit) == snapshot
        assert history.read_finding_snapshot(root, path) == original_finding
        if latest:
            assert (directory.stat().st_dev, directory.stat().st_ino) == directory_identity
        else:
            assert not os.path.lexists(directory)
    # Synthetic malformed index/Task injection intentionally remain. No restore,
    # handle allocation, publication, engine abort/recovery, cleanup or retry.


@pytest.mark.parametrize("case", ["first-absent-commits", "after-payload-task-inode-refuses", "latest-refused-before-prepare"])
def test_first_publication_composes_original_observations(request, monkeypatch, tmp_path_factory, case):
    # D1d preparatory GREEN, not an absent-API RED/public apply or retry proof.
    # Breaks caught: omitted real publication, omitted immediate source guard,
    # or routing an already-recorded request through FIRST preparation.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory as owner
    from harness.decision import accept, propose
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    latest = case == "latest-refused-before-prepare"
    drift = case == "after-payload-task-inode-refuses"
    if latest:
        root, green, closure, path, previous = request.getfixturevalue("fresh_single_critical_history_model")
        arguments = {"reason": previous["reason"], "operation_id": previous["operation_id"],
            "plan_hash": previous["key_input"]["preview_sha256"], "decision_id": previous["decision"]["id"]}
    else:
        root, green, closure, path = request.getfixturevalue("terminal_candidate")
        selected = preview(root, green, closure, reason="D1d FIRST disposable composition witness")
        plan = selected["plan"]
        choice = propose(root, {"topic": "D1d disposable FIRST composition", "question": "Accept exact fixture preview?",
            "context": ["Disposable fixture only, not actual Task120 maintenance"],
            "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
                "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
                "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
            "recommendation": {"option": "maintain", "reasons": ["Finite composition witness"], "tradeoffs": []},
            "scope": ["FND-001"], "constraints": []})
        accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
        arguments = {"reason": plan["reason"], "operation_id": plan["operation_id"],
            "plan_hash": selected["plan_hash"], "decision_id": accepted["id"]}
        assert not os.path.lexists(root / "proof-maintenance")
    original_finding = history.read_finding_snapshot(root, path)
    task_path = root / "current-task.yaml"
    original_task = history._bounded_snapshot(root, task_path, sys.maxsize)
    saved_task = tmp_path_factory.mktemp("d1d-preserved-task") / "original-task.yaml" if drift else None
    if saved_task is not None:
        assert not saved_task.is_relative_to(root.parent) and not saved_task.exists()
    payloads_seen, contexts_seen, callbacks, replacements = [], [], [], []
    real_builder, real_callback = maintenance._prepared_publication_payloads, maintenance._validate_published_payloads

    def record_real_payloads(*args, **kwargs):
        payloads = real_builder(*args, **kwargs)
        payloads_seen.append(payloads)
        prepared = args[2]
        contexts_seen.append((prepared.publication_id, prepared.directory_identity))
        if drift:
            assert history._bounded_snapshot(root, task_path, sys.maxsize) == original_task
            mode = stat.S_IMODE(task_path.stat().st_mode)
            task_path.rename(saved_task)
            task_path.write_bytes(original_task.content)
            task_path.chmod(mode)
            replacement = history._bounded_snapshot(root, task_path, sys.maxsize)
            assert replacement.content == original_task.content
            assert (replacement.device, replacement.inode) != (original_task.device, original_task.inode)
            replacements.append(replacement)
        return payloads

    def record_real_callback(*args, **kwargs):
        result = real_callback(*args, **kwargs)
        callbacks.append("real installed-payload validator returned")
        return result

    def forbidden_effect(*args, **kwargs):
        raise AssertionError("FIRST refusal must precede this prepare/probe/publish effect")

    outcome = PublicationOutcome()
    with publication_admission(root):
        observed = maintenance._request_observations(root, "FND-001", green, closure, **arguments)
        assert observed["candidate"] == ("LATEST_RECORDED" if latest else "FIRST")
        before = tree_snapshot(root.parent)
        monkeypatch.setattr(maintenance, "_prepared_publication_payloads", record_real_payloads)
        monkeypatch.setattr(maintenance, "_validate_published_payloads", record_real_callback)
        if latest:
            for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
                monkeypatch.setattr(owner, name, forbidden_effect)
        elif drift:
            monkeypatch.setattr(owner, "publish_owned_directory", forbidden_effect)
        if latest or drift:
            code = "PROOF_MAINTENANCE_OPERATION_CONFLICT" if latest else "PROOF_HISTORY_CHANGED"
            with pytest.raises(history.ProofHistoryError, match="^" + code + "$") as error:
                maintenance._publish_first_observations(root, observed, outcome=outcome)
            assert not getattr(error.value, "__notes__", [])
            assert outcome.committed is False and callbacks == []
            assert history.read_finding_snapshot(root, path) == original_finding
            if latest:
                assert tree_snapshot(root.parent) == before
                assert payloads_seen == contexts_seen == replacements == []
            else:
                assert len(payloads_seen) == len(contexts_seen) == len(replacements) == 1
                assert not os.path.lexists(root / "proof-maintenance")
                assert not os.path.lexists(root / payloads_seen[0]["artifacts"][0].relative_path)
                assert history._bounded_snapshot(root, task_path, sys.maxsize) == replacements[0]
                assert saved_task.read_bytes() == original_task.content
                assert (saved_task.stat().st_dev, saved_task.stat().st_ino) == (original_task.device, original_task.inode)
                publication_id, _ = contexts_seen[0]
                assert (root / ".publication-retained" / publication_id).is_dir()
        else:
            assert maintenance._publish_first_observations(root, observed, outcome=outcome) is None
            assert outcome.committed is True and len(callbacks) == len(payloads_seen) == len(contexts_seen) == 1
            payloads = payloads_seen[0]
            event_artifact, finding_artifact = payloads["artifacts"]
            assert path.read_bytes() == finding_artifact.content
            assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
            event = json.loads(event_artifact.content)
            after = yaml.safe_load(path.read_bytes())
            publication_id, identity = contexts_seen[0]
            assert event["publication_id"] == publication_id and event["directory_identity"] == list(identity)
            assert ((root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino) == identity
            assert event["operation_id"] == arguments["operation_id"] and event["sequence"] == 1
            assert event["previous_event"] is None and event["key_input"]["preview_sha256"] == arguments["plan_hash"]
            assert after["proof_maintenance"]["events"] == [{"ref": event_artifact.relative_path,
                "sha256": "sha256:" + hashlib.sha256(event_artifact.content).hexdigest()}]
            assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(yaml.safe_load(original_finding.content))
            assert (root / ".publication-retained" / publication_id).is_dir()
        assert not list((root / ".transactions").iterdir())
        if not latest:
            first = observed["facts"]
            for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
                if source == path or (drift and source == task_path):
                    continue
                assert history._bounded_snapshot(read_root, source, limit) == snapshot
            for name, raw in first["carrier"]["sources"].items():
                if drift and root / name == task_path:
                    continue
                limit = history._EVENT_BYTES if name == "decisions/" + arguments["decision_id"] + ".yaml" else sys.maxsize
                actual = history._bounded_snapshot(root, root / name, limit)
                assert actual.content == raw and [actual.device, actual.inode] == first["carrier"]["identities"][name]
    # Prepared private objects and Task replacement retained; no engine abort is
    # claimed for prepublish refusal, no restore/recovery/manual cleanup/retry.


def test_first_publication_commits_existing_single_critical_history(fresh_single_critical_history_model, monkeypatch):
    # Catches routing FIRST as create/retry or replacing prior history/directory.
    # Prior event is a structural fixture, never asserted as historical v4 commit.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import source_access, workspace
    from harness.decision import accept, propose
    from harness.evidence_validator import (
        validate_evidence,
        validate_finding_closure_evidence,
    )
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, previous_green, closure, path, model_event = fresh_single_critical_history_model
    original_finding = history.read_finding_snapshot(root, path)
    original = yaml.safe_load(original_finding.content)
    assert original["status"] == "CLOSED" and original["severity"] == "critical"
    assert original["closure"]["critical_related_approved"] is True
    assert "evidence" in original and "closure_evidence" not in original
    old_reference, = original["proof_maintenance"]["events"]
    old_event = history.read_event_snapshot(root, old_reference["ref"])
    assert json.loads(old_event.content) == model_event
    directory = root / "proof-maintenance"
    directory_identity = (directory.stat().st_dev, directory.stat().st_ino)
    assert model_event["directory_identity"] == list(directory_identity)
    # Native fixture collection updates Task budget: finish BEFORE preview/A/FIRST.
    green = collect_current(root, original["regression_test"]["path"], finding=True)
    assert green != previous_green and history.read_finding_snapshot(root, path) == original_finding
    current = workspace.snapshot(root.parent)
    context = {"current_head": current.head, "current_workspace": current.fingerprint}
    validate_evidence(json.loads((root / "evidence" / green).read_bytes()), **context,
        expected_success=True, require_test_execution=True, finding_id="FND-001", test_id=original["regression_test"]["path"])
    impact = yaml.safe_load((root / "impact.yaml").read_bytes())
    validate_finding_closure_evidence(original, json.loads((root / "evidence" / closure[0]).read_bytes()), impact, **context)
    selected = preview(root, green, closure, reason="D1d existing single-critical FIRST composition control")
    plan = selected["plan"]
    assert plan["operation_id"] != model_event["operation_id"] and plan["proof_kind"] == "single"
    assert plan["directory_before"] == {"state": "existing", "device": directory_identity[0], "inode": directory_identity[1]}
    choice = propose(root, {"topic": "D1d existing-directory FIRST fixture", "question": "Accept exact new preview?",
        "context": ["Disposable control only; prior event is structural, not historical v4 proof"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["One existing FIRST composer witness"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    outcome = PublicationOutcome()
    candidates, prepared_contexts, validated = [], [], []
    real_builder, real_callback = maintenance._prepared_publication_payloads, maintenance._validate_published_payloads

    def record_real_builder(*args, **kwargs):
        payloads = real_builder(*args, **kwargs)
        prepared = args[2]
        assert prepared.mode == "existing" and prepared.directory_identity == directory_identity
        candidates.append(payloads)
        prepared_contexts.append((prepared.publication_id, prepared.directory_identity))
        return payloads

    def record_real_callback(*args, **kwargs):
        assert outcome.committed is False
        publication_id, identity = prepared_contexts[0]
        assert identity == directory_identity
        assert (root / ".transactions" / (publication_id + ".json")).is_file()
        result = real_callback(*args, **kwargs)
        assert result is None
        validated.append("real installed single-critical callback returned")
        return result

    with publication_admission(root):
        observed = maintenance._request_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        assert observed["candidate"] == "FIRST" and observed["classified"]["target"]["node"] is None
        assert observed["classified"]["registered_history"] is not None
        first = observed["facts"]
        original_task = history._bounded_snapshot(root, root / "current-task.yaml", sys.maxsize)
        monkeypatch.setattr(maintenance, "_prepared_publication_payloads", record_real_builder)
        monkeypatch.setattr(maintenance, "_validate_published_payloads", record_real_callback)
        assert maintenance._publish_first_observations(root, observed, outcome=outcome) is None
        assert outcome.committed is True and len(candidates) == len(prepared_contexts) == len(validated) == 1
        payloads = candidates[0]
        event_artifact, finding_artifact = payloads["artifacts"]
        event = json.loads((root / event_artifact.relative_path).read_bytes())
        after = yaml.safe_load(path.read_bytes())
        assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
        assert path.read_bytes() == finding_artifact.content
        assert event["sequence"] == 2 and event["previous_event"] == old_reference and event["registered_receipts"] is None
        assert event["origin"] == original["proof_maintenance"]["origin"]
        assert event["operation_id"] == plan["operation_id"] and event["directory_identity"] == list(directory_identity)
        assert event["key_input"]["preview_sha256"] == selected["plan_hash"]
        assert after["proof_maintenance"]["events"] == [old_reference, {"ref": event_artifact.relative_path,
            "sha256": "sha256:" + hashlib.sha256(event_artifact.content).hexdigest()}]
        assert after["proof_maintenance"]["origin"] == original["proof_maintenance"]["origin"]
        assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(original)
        assert after["closure"] == original["closure"] and after["evidence"] == closure[0] and "closure_evidence" not in after
        assert history.read_event_snapshot(root, old_reference["ref"]) == old_event
        assert ((directory.stat().st_dev, directory.stat().st_ino)) == directory_identity
        assert history._bounded_snapshot(root, root / "current-task.yaml", sys.maxsize) == original_task
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            if source != path:
                assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            limit = history._EVENT_BYTES if name == "decisions/" + accepted["id"] + ".yaml" else sys.maxsize
            snapshot = history._bounded_snapshot(root, root / name, limit)
            assert snapshot.content == raw and [snapshot.device, snapshot.inode] == first["carrier"]["identities"][name]
        assert source_access.members(root / "findings", "*.yaml") == first["current"]["finding_namespace"]
        assert workspace.snapshot(root.parent) == first["current"]["workspace"]
        assert not list((root / ".transactions").iterdir())
        publication_id, _ = prepared_contexts[0]
        assert event["publication_id"] == publication_id and (root / ".publication-retained" / publication_id).is_dir()
    # Existing directory/prior model event and new private/retired objects remain.
    # No retained manifest scan, recovery, cleanup, replay or latest retry claim.


@pytest.mark.parametrize("case", ["lookalike-uncommitted-outcome", "already-committed-outcome"])
def test_first_publication_rejects_invalid_outcome_before_prepare(terminal_candidate, monkeypatch, case):
    # Catches duck-typed false flags or resetting a previous invocation to false.
    # Setup/observations are genuine; prepare/probes/publish are forbidden here.
    from types import SimpleNamespace

    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory as owner
    from harness.decision import accept, propose
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, green, closure, path = terminal_candidate
    selected = preview(root, green, closure, reason="D1d invalid outcome refuses before preparation")
    plan = selected["plan"]
    choice = propose(root, {"topic": "D1d outcome refusal fixture", "question": "Accept exact fixture preview?",
        "context": ["Real FIRST observations, no publication authority for invalid invocation outcome"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["Two bounded rejection controls"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    if case == "lookalike-uncommitted-outcome":
        outcome, expected_flag = SimpleNamespace(committed=False), False
    else:
        outcome, expected_flag = PublicationOutcome(committed=True), True
    original_finding = history.read_finding_snapshot(root, path)
    assert not os.path.lexists(root / "proof-maintenance")

    def forbidden_effect(*args, **kwargs):
        raise AssertionError("Invalid outcome must be rejected before prepare/probes/payloads/publish")

    with publication_admission(root):
        observed = maintenance._request_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        assert observed["candidate"] == "FIRST" and observed["classified"]["target"]["node"] is None
        before = tree_snapshot(root.parent)
        for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
            monkeypatch.setattr(owner, name, forbidden_effect)
        monkeypatch.setattr(maintenance, "_prepared_publication_payloads", forbidden_effect)
        with pytest.raises(history.ProofHistoryError, match="^PROOF_MAINTENANCE_INPUT_INVALID$") as error:
            maintenance._publish_first_observations(root, observed, outcome=outcome)
        assert not getattr(error.value, "__notes__", [])
        assert outcome.committed is expected_flag
        assert tree_snapshot(root.parent) == before
        assert history.read_finding_snapshot(root, path) == original_finding
        assert not os.path.lexists(root / "proof-maintenance")
        assert not list((root / ".transactions").iterdir())
        first = observed["facts"]
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            limit = history._EVENT_BYTES if name == "decisions/" + accepted["id"] + ".yaml" else sys.maxsize
            snapshot = history._bounded_snapshot(root, root / name, limit)
            assert snapshot.content == raw and [snapshot.device, snapshot.inode] == first["carrier"]["identities"][name]
    # No prepared objects, commit attempt, normal engine abort, cleanup or retry.


def test_first_publication_refuses_known_event_lower_bound_before_prepare(terminal_candidate, monkeypatch):
    # Catches deferring a provably oversized event until after private prepare.
    # Real default quotas stay unchanged; no fake receipt, grant or future event.
    import base64

    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory as owner
    from harness.decision import accept, propose
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, green, closure, path = terminal_candidate
    selected = preview(root, green, closure, reason="D1d known event payload lower bound refuses before allocation")
    plan = selected["plan"]
    choice = propose(root, {"topic": "D1d default event quota fixture", "question": "Accept exact fixture preview?",
        "context": ["x" * (3 * 1024 * 1024)],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["One real default cap refusal control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    decision_path = root / "decisions" / (accepted["id"] + ".yaml")
    original_finding = history.read_finding_snapshot(root, path)
    original_decision = history._bounded_snapshot(root, decision_path, 4 * 1024 * 1024)
    assert 3 * 1024 * 1024 < len(original_decision.content) <= 4 * 1024 * 1024
    # Independent concrete encoding, not a copy of the production length formula.
    mandatory_encoded_bytes = len(base64.b64encode(original_finding.content)) + len(base64.b64encode(original_decision.content))
    assert mandatory_encoded_bytes > 4 * 1024 * 1024
    outcome = PublicationOutcome()
    assert not os.path.lexists(root / "proof-maintenance")

    def forbidden_effect(*args, **kwargs):
        raise AssertionError("Known over-limit event must be refused before prepare/probes/payloads/publish")

    with publication_admission(root):
        observed = maintenance._request_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        assert observed["candidate"] == "FIRST" and observed["classified"]["target"]["node"] is None
        first = observed["facts"]
        assert first["carrier"]["sources"]["decisions/" + accepted["id"] + ".yaml"] == original_decision.content
        before = tree_snapshot(root.parent)
        for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
            monkeypatch.setattr(owner, name, forbidden_effect)
        monkeypatch.setattr(maintenance, "_prepared_publication_payloads", forbidden_effect)
        with pytest.raises(history.ProofHistoryError, match="^PROOF_PAYLOAD_LIMIT$") as error:
            maintenance._publish_first_observations(root, observed, outcome=outcome)
        assert not getattr(error.value, "__notes__", [])
        assert outcome.committed is False
        assert tree_snapshot(root.parent) == before
        assert history.read_finding_snapshot(root, path) == original_finding
        assert history._bounded_snapshot(root, decision_path, 4 * 1024 * 1024) == original_decision
        assert not os.path.lexists(root / "proof-maintenance")
        assert not list((root / ".transactions").iterdir())
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            limit = 4 * 1024 * 1024 if name == "decisions/" + accepted["id"] + ".yaml" else sys.maxsize
            snapshot = history._bounded_snapshot(root, root / name, limit)
            assert snapshot.content == raw and [snapshot.device, snapshot.inode] == first["carrier"]["identities"][name]
    # Large but valid native Decision remains; no prepare/commit/abort/cleanup,
    # no quota monkeypatch, encoded future event or successful retry is claimed.


def test_first_publication_preserves_committed_outcome_on_retirement_error(terminal_candidate, monkeypatch):
    # Catches exception-to-success mapping, reset committed facts, or rollback
    # after real durable commit. Only the exact retirement move is interrupted.
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory as owner
    from harness import source_access, workspace
    from harness.decision import accept, propose
    from harness.transaction import PublicationOutcome
    from harness.transaction_recovery import publication_admission

    root, green, closure, path = terminal_candidate
    selected = preview(root, green, closure, reason="D1d real commit then retirement failure control")
    plan = selected["plan"]
    choice = propose(root, {"topic": "D1d postcommit retirement fixture", "question": "Accept exact fixture preview?",
        "context": ["Disposable real commit only; exact postcommit retirement failure, no recovery"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["One committed-outcome exception control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    original_finding = history.read_finding_snapshot(root, path)
    original = yaml.safe_load(original_finding.content)
    outcome = PublicationOutcome()
    primary = OSError("D1d injected exact postcommit retirement move failure")
    candidates, contexts, callbacks, injections = [], [], [], []
    real_builder, real_callback = maintenance._prepared_publication_payloads, maintenance._validate_published_payloads
    native_move = owner.fs.move_noreplace

    def fail_exact_retirement(source, name, destination, target):
        publication_id, identity = contexts[0]
        if name == publication_id + ".json" and target == "active.json":
            # No manually assigned outcome flag or fake commit/validator. The
            # real backend has appended its durable commit before this move.
            assert outcome.committed is True and len(callbacks) == 1
            assert not injections
            event_artifact, finding_artifact = candidates[0]["artifacts"]
            assert path.read_bytes() == finding_artifact.content
            assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
            assert ((root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino) == identity
            assert (root / ".transactions" / (publication_id + ".json")).is_file()
            injections.append("exact retirement move after real durable commit")
            raise primary
        return native_move(source, name, destination, target)

    def record_real_builder(*args, **kwargs):
        payloads = real_builder(*args, **kwargs)
        prepared = args[2]
        candidates.append(payloads)
        contexts.append((prepared.publication_id, prepared.directory_identity))
        # Install only AFTER actual preparation/probes/payload construction;
        # delegate every non-retirement move to the original filesystem call.
        monkeypatch.setattr(owner.fs, "move_noreplace", fail_exact_retirement)
        return payloads

    def record_real_callback(*args, **kwargs):
        assert outcome.committed is False
        result = real_callback(*args, **kwargs)
        assert result is None
        callbacks.append("real installed-payload policy validator returned")
        return result

    with publication_admission(root):
        observed = maintenance._request_observations(root, "FND-001", green, closure, reason=plan["reason"],
            operation_id=plan["operation_id"], plan_hash=selected["plan_hash"], decision_id=accepted["id"])
        assert observed["candidate"] == "FIRST" and observed["classified"]["target"]["node"] is None
        assert not os.path.lexists(root / "proof-maintenance")
        first = observed["facts"]
        monkeypatch.setattr(maintenance, "_prepared_publication_payloads", record_real_builder)
        monkeypatch.setattr(maintenance, "_validate_published_payloads", record_real_callback)
        with pytest.raises(OSError) as caught:
            maintenance._publish_first_observations(root, observed, outcome=outcome)
        assert caught.value is primary and not getattr(caught.value, "__notes__", [])
        assert outcome.committed is True
        assert len(candidates) == len(contexts) == len(callbacks) == len(injections) == 1
        payloads = candidates[0]
        event_artifact, finding_artifact = payloads["artifacts"]
        event = json.loads(event_artifact.content)
        after = yaml.safe_load(path.read_bytes())
        publication_id, identity = contexts[0]
        assert path.read_bytes() == finding_artifact.content and path.read_bytes() != original_finding.content
        assert (root / event_artifact.relative_path).read_bytes() == event_artifact.content
        assert event["publication_id"] == publication_id and event["directory_identity"] == list(identity)
        assert event["operation_id"] == plan["operation_id"] and event["sequence"] == 1 and event["previous_event"] is None
        assert after["proof_maintenance"]["events"] == [{"ref": event_artifact.relative_path,
            "sha256": "sha256:" + hashlib.sha256(event_artifact.content).hexdigest()}]
        assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(original)
        assert ((root / "proof-maintenance").stat().st_dev, (root / "proof-maintenance").stat().st_ino) == identity
        active = root / ".transactions" / (publication_id + ".json")
        assert active.is_file() and list((root / ".transactions").iterdir()) == [active]
        assert (root / ".publication-retained" / publication_id).is_dir()
        for source, (read_root, limit, snapshot) in first["current"]["sources"].items():
            if source != path:
                assert history._bounded_snapshot(read_root, source, limit) == snapshot
        for name, raw in first["carrier"]["sources"].items():
            limit = history._EVENT_BYTES if name == "decisions/" + accepted["id"] + ".yaml" else sys.maxsize
            snapshot = history._bounded_snapshot(root, root / name, limit)
            assert snapshot.content == raw and [snapshot.device, snapshot.inode] == first["carrier"]["identities"][name]
        assert source_access.members(root / "findings", "*.yaml") == first["current"]["finding_namespace"]
        assert workspace.snapshot(root.parent) == first["current"]["workspace"]
    # Committed outputs and exact active journal/private objects intentionally
    # remain. No raw journal/backup/retired manifest reads, abort, recovery,
    # retirement retry or cleanup; caller exception is not a public success.


def test_cli_applies_once_and_retries_latest_without_prepare(current_maintenance_decision, monkeypatch, capsys):
    from harness import proof_history, proof_maintenance, publication_owned_directory
    from harness.cli import main

    root, green, closure, selected, decision_id, path = current_maintenance_decision
    monkeypatch.chdir(root.parent)
    original = yaml.safe_load(path.read_bytes())
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", selected["plan"]["reason"], "--apply",
                 "--operation-id", selected["operation_id"], "--plan-hash", selected["plan_hash"],
                 "--decision", decision_id, "--json"]
    first_args = arguments + [arg for ref in closure for arg in ("--evidence", ref)]
    code = main(first_args)
    output = capsys.readouterr()
    assert code == 0, output.out + output.err
    assert output.err == ""
    result = json.loads(output.out)
    assert result == {"finding_id": "FND-001", "operation_id": selected["operation_id"],
                      "event": "proof-maintenance/" + selected["operation_id"] + ".json"}
    after = yaml.safe_load(path.read_bytes())
    assert proof_history._immutable_finding_bytes(after) == proof_history._immutable_finding_bytes(original)
    assert len(after["proof_maintenance"]["events"]) == 1
    event = json.loads((root / result["event"]).read_bytes())
    assert event["operation_id"] == selected["operation_id"]
    assert event["directory_identity"] == [(root / "proof-maintenance").stat().st_dev,
                                            (root / "proof-maintenance").stat().st_ino]
    assert not list((root / ".transactions").iterdir())
    before_retry = tree_snapshot(root.parent)

    def forbidden(*args, **kwargs):
        raise AssertionError("Latest retry must not prepare, publish, or repeat first-operation authority")

    for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
        monkeypatch.setattr(publication_owned_directory, name, forbidden)
    monkeypatch.setattr(proof_maintenance, "_read_current_maintenance_authority", forbidden)
    retry_args = arguments + [arg for ref in reversed(closure) for arg in ("--evidence", ref)]
    assert main(retry_args) == 0
    output = capsys.readouterr()
    assert output.err == "" and json.loads(output.out) == result
    assert tree_snapshot(root.parent) == before_retry

    changed_reason = list(retry_args)
    changed_reason[changed_reason.index("--reason") + 1] += " changed"
    assert main(changed_reason) == 2
    output = capsys.readouterr()
    assert output.out == "" and output.err == "PROOF_MAINTENANCE_PREVIEW_MISMATCH\n"
    assert tree_snapshot(root.parent) == before_retry


def test_cli_retirement_failure_reports_commit_without_success_or_recovery(current_maintenance_decision, monkeypatch, capsys):
    from harness import publication_owned_directory as owner
    from harness.cli import main

    root, green, closure, selected, decision_id, path = current_maintenance_decision
    monkeypatch.chdir(root.parent)
    original = path.read_bytes()
    native_move = owner.fs.move_noreplace
    failures = []

    def fail_retirement(source, name, destination, target):
        if target == "active.json" and name.endswith(".json"):
            assert not failures
            assert path.read_bytes() != original
            failures.append(name)
            raise OSError("private payload must not reach CLI stderr")
        return native_move(source, name, destination, target)

    monkeypatch.setattr(owner.fs, "move_noreplace", fail_retirement)
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", selected["plan"]["reason"], "--apply",
                 "--operation-id", selected["operation_id"], "--plan-hash", selected["plan_hash"],
                 "--decision", decision_id, "--json"]
    arguments += [arg for ref in closure for arg in ("--evidence", ref)]
    assert main(arguments) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "PROOF_MAINTENANCE_PUBLICATION_FAILED: committed=true; recovery_required\n"
    assert len(failures) == 1
    event_path = root / "proof-maintenance" / (selected["operation_id"] + ".json")
    event = json.loads(event_path.read_bytes())
    assert failures == [event["publication_id"] + ".json"]
    assert (root / ".transactions" / failures[0]).is_file()
    assert path.read_bytes() != original
    committed = tree_snapshot(root.parent)
    # A retry with unresolved pending work cannot recover or claim success.
    assert main(arguments) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "PROOF_MAINTENANCE_PUBLICATION_FAILED: committed=unknown; recovery_required\n"
    assert tree_snapshot(root.parent) == committed and len(failures) == 1


@pytest.mark.parametrize(("damage", "code"), [
    ("stale-green", "EVIDENCE_WORKSPACE_STALE"),
    ("duplicate-closure", "BATCH_EVIDENCE_DUPLICATE"),
    ("directory-appeared", "PROOF_DIRECTORY_PRECONDITION_CHANGED"),
    ("required-coverage-expanded", "RELATED_TEST_COVERAGE_MISSING"),
])
def test_public_apply_refuses_changed_inputs_before_prepare(current_maintenance_decision, monkeypatch, capsys, damage, code):
    from harness import publication_owned_directory
    from harness.cli import main

    root, green, closure, selected, decision_id, path = current_maintenance_decision
    if damage == "stale-green":
        green = yaml.safe_load(path.read_bytes())["regression_test"]["green_evidence"]
    elif damage == "duplicate-closure":
        closure = (closure[0], closure[0])
    elif damage == "directory-appeared":
        # Competing synthetic writer, not production initialization.
        (root / "proof-maintenance").mkdir()
    else:
        impact_path = root / "impact.yaml"
        impact = yaml.safe_load(impact_path.read_bytes())
        impact["impact"]["required_tests"].append("tests/test_not_covered.py")
        impact_path.write_text(yaml.safe_dump(impact, sort_keys=False))
    monkeypatch.chdir(root.parent)
    before = tree_snapshot(root.parent)

    def forbidden(*args, **kwargs):
        raise AssertionError("Changed request inputs must fail before private preparation or publication")

    for name in ("prepare_owned_directory", "check_owned_directory_capabilities", "publish_owned_directory"):
        monkeypatch.setattr(publication_owned_directory, name, forbidden)
    arguments = ["finding", "maintain-proof", "FND-001", "--green", green,
                 "--reason", selected["plan"]["reason"], "--apply",
                 "--operation-id", selected["operation_id"], "--plan-hash", selected["plan_hash"],
                 "--decision", decision_id, "--json"]
    arguments += [arg for ref in closure for arg in ("--evidence", ref)]
    assert main(arguments) == 2
    output = capsys.readouterr()
    assert output.out == "" and output.err == code + "\n"
    assert tree_snapshot(root.parent) == before
    assert not list((root / ".transactions").iterdir())


def test_public_apply_existing_single_critical_preserves_approval_and_retries(fresh_single_critical_history_model, monkeypatch):
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness import publication_owned_directory
    from harness.decision import accept, propose

    root, _, closure, path, previous_event = fresh_single_critical_history_model
    before = yaml.safe_load(path.read_bytes())
    directory = root / "proof-maintenance"
    identity = (directory.stat().st_dev, directory.stat().st_ino)
    old_ref, = before["proof_maintenance"]["events"]
    old_event = history.read_event_snapshot(root, old_ref["ref"])
    green = collect_current(root, before["regression_test"]["path"], finding=True)
    selected = preview(root, green, closure, reason="Public single-critical existing-directory continuation")
    plan = selected["plan"]
    assert plan["directory_before"] == {"state": "existing", "device": identity[0], "inode": identity[1]}
    choice = propose(root, {"topic": "Disposable public apply control", "question": "Accept exact preview?",
        "context": ["Prior event is a structural model, not historical v4 commit proof"],
        "options": [{"id": "maintain", "description": "Exact preview", "proof_maintenance_authorization": {
            "version": 1, "operation": "MAINTAIN_TERMINAL_PROOF", "preview": plan,
            "preview_sha256": selected["plan_hash"]}}, {"id": "keep", "description": "No change"}],
        "recommendation": {"option": "maintain", "reasons": ["Fixture control"], "tradeoffs": []},
        "scope": ["FND-001"], "constraints": []})
    accepted = accept(root, choice["id"], "maintain", "accepted_recommendation")
    request = {"reason": plan["reason"], "operation_id": plan["operation_id"],
               "plan_hash": selected["plan_hash"], "decision_id": accepted["id"]}
    result = maintenance.apply_terminal_proof(root, "FND-001", green, closure, **request)
    after = yaml.safe_load(path.read_bytes())
    assert history._immutable_finding_bytes(after) == history._immutable_finding_bytes(before)
    assert after["closure"] == before["closure"] and after["evidence"] == closure[0]
    assert "closure_evidence" not in after and after["proof_maintenance"]["events"][0] == old_ref
    assert len(after["proof_maintenance"]["events"]) == 2
    assert history.read_event_snapshot(root, old_ref["ref"]) == old_event
    event = json.loads((root / result["event"]).read_bytes())
    assert event["sequence"] == 2 and event["previous_event"] == old_ref
    assert event["directory_identity"] == list(identity) == previous_event["directory_identity"]
    assert (directory.stat().st_dev, directory.stat().st_ino) == identity
    assert not list((root / ".transactions").iterdir())
    stable = tree_snapshot(root.parent)

    def forbidden(*args, **kwargs):
        raise AssertionError("Latest single-critical retry must not prepare or repeat current authority")

    monkeypatch.setattr(publication_owned_directory, "prepare_owned_directory", forbidden)
    monkeypatch.setattr(maintenance, "_read_current_maintenance_authority", forbidden)
    assert maintenance.apply_terminal_proof(root, "FND-001", green, closure, **request) == result
    assert tree_snapshot(root.parent) == stable


@pytest.mark.parametrize("failure", ["critical", "workspace", "output"])
def test_apply_cli_error_mapping_preserves_codes_and_masks_payload(monkeypatch, capsys, failure):
    # Thin CLI formatting only; real commit/retirement behavior is tested above.
    import builtins

    from harness import controlplane, evidence_validator, proof_maintenance
    from harness.workspace import WorkspaceError

    calls = []

    def apply(*args, **kwargs):
        calls.append((args, kwargs))
        if failure == "critical":
            raise evidence_validator.EvidenceValidationError("CRITICAL_RELATED_APPROVAL_REQUIRED")
        if failure == "workspace":
            raise WorkspaceError("private workspace diagnostic")
        return {"finding_id": "FND-001", "operation_id": "a" * 32,
                "event": "proof-maintenance/" + "a" * 32 + ".json"}

    def output(*args, **kwargs):
        if kwargs.get("file") is not sys.stderr:
            raise OSError("private output diagnostic")
        return builtins.print(*args, **kwargs)

    monkeypatch.setattr(proof_maintenance, "apply_terminal_proof", apply)
    if failure == "output":
        monkeypatch.setattr(controlplane, "print", output, raising=False)
    assert controlplane.cmd_finding_apply_proof("FND-001", "green.json", ("closure.json",),
        reason="formatting probe", operation_id="a" * 32, plan_hash="sha256:" + "b" * 64,
        decision_id="DEC-001", as_json=True) == 2
    captured = capsys.readouterr()
    expected = {
        "critical": "CRITICAL_RELATED_APPROVAL_REQUIRED\n",
        "workspace": "PROOF_MAINTENANCE_PUBLICATION_FAILED: committed=unknown; recovery_required\n",
        "output": "PROOF_MAINTENANCE_OUTPUT_FAILED: operation already completed; retry original request\n",
    }
    assert captured.out == "" and captured.err == expected[failure]
    assert len(calls) == 1  # Output failure must not call apply again.


def test_maintenance_dependency_paths_returns_exact_refs_without_scanning(tmp_path):
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance

    root = tmp_path / ".harness"
    pm_dir = root / "proof-maintenance"
    pm_dir.mkdir(parents=True)
    op_a = "a" * 32
    op_b = "b" * 32
    orphan = pm_dir / ("c" * 32 + ".json")
    orphan.write_text("{}", encoding="utf-8")
    findings = (
        {"id": "FND-001", "category": "adversarial", "status": "CLOSED"},
        {
            "id": "FND-002",
            "category": "adversarial",
            "status": "CLOSED",
            "proof_maintenance": {
                "version": 1,
                "origin": {"operation_id": op_a, "finding_sha256": "sha256:" + "0" * 64},
                "events": [
                    {"ref": f"proof-maintenance/{op_b}.json", "sha256": "sha256:" + "1" * 64},
                    {"ref": f"proof-maintenance/{op_a}.json", "sha256": "sha256:" + "2" * 64},
                ],
            },
        },
    )
    resolved = maintenance.maintenance_dependency_paths(root, findings)
    assert resolved == (
        (pm_dir / f"{op_a}.json").absolute(),
        (pm_dir / f"{op_b}.json").absolute(),
    )
    assert orphan.absolute() not in resolved

    for bad in (
        {"id": "FND-003", "category": "diagnosability", "status": "CLOSED", "proof_maintenance": findings[1]["proof_maintenance"]},
        {"id": "FND-003", "category": "adversarial", "status": "FIXED", "proof_maintenance": findings[1]["proof_maintenance"]},
    ):
        with pytest.raises(history.ProofHistoryError, match="PROOF_MAINTENANCE_FINDING_INVALID"):
            maintenance.maintenance_dependency_paths(root, (bad,))

    for bad in (
        {"id": "FND-003", "category": "adversarial", "status": "CLOSED", "proof_maintenance": None},
        {"id": "FND-003", "category": "adversarial", "status": "CLOSED", "proof_maintenance": {"version": 1, "events": []}},
        {"id": "FND-003", "category": "adversarial", "status": "CLOSED", "proof_maintenance": {"version": 1, "events": [{"ref": "../current-task.yaml"}]}},
        {"id": "FND-003", "category": "adversarial", "status": "CLOSED", "proof_maintenance": {"version": 1, "events": [{"ref": "proof-maintenance/not-hex.json"}]}},
    ):
        with pytest.raises(history.ProofHistoryError, match="PROOF_EVENT_CHAIN_INVALID"):
            maintenance.maintenance_dependency_paths(root, (bad,))


def test_validate_terminal_proof_accepts_maintained_and_enforces_current_impact(
    current_maintenance_decision,
):
    from harness import evidence_validator
    from harness import proof_history as history
    from harness import proof_maintenance as maintenance
    from harness.workspace import snapshot

    root, green, closure, selected, decision_id, path = current_maintenance_decision
    plan = selected["plan"]
    maintenance.apply_terminal_proof(
        root,
        "FND-001",
        green,
        closure,
        reason=plan["reason"],
        operation_id=selected["operation_id"],
        plan_hash=selected["plan_hash"],
        decision_id=decision_id,
    )
    after = yaml.safe_load(path.read_bytes())
    impact = yaml.safe_load((root / "impact.yaml").read_bytes())
    current = snapshot(root.parent)

    maintenance.validate_terminal_proof(
        root,
        after,
        impact,
        current_head=current.head,
        current_workspace=current.fingerprint,
    )

    # Expanding current impact beyond latest maintenance grant must fail closed.
    expanded_impact = {"impact": {**impact["impact"], "required_tests": [*impact["impact"]["required_tests"], "tests/test_extra_required.py"]}}
    with pytest.raises(evidence_validator.EvidenceValidationError, match="RELATED_TEST_COVERAGE_MISSING"):
        maintenance.validate_terminal_proof(
            root,
            after,
            expanded_impact,
            current_head=current.head,
            current_workspace=current.fingerprint,
        )

    malformed = {**after, "proof_maintenance": None}
    with pytest.raises(history.ProofHistoryError, match="PROOF_EVENT_CHAIN_INVALID"):
        maintenance.validate_terminal_proof(
            root,
            malformed,
            impact,
            current_head=current.head,
            current_workspace=current.fingerprint,
        )


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--operation-id", "a" * 32),
        ("--plan-hash", "sha256:" + "b" * 64),
        ("--decision", "DEC-001"),
    ],
)
def test_dry_run_rejects_apply_authority_flags_without_writes(
    tmp_path, monkeypatch, capsys, flag, value
):
    from harness import controlplane

    def forbidden(*args, **kwargs):
        raise AssertionError("dry-run with --apply authority flags must fail before preview")

    monkeypatch.setattr(controlplane, "cmd_finding_preview_proof", forbidden)
    output = _parse_finding_cli(
        tmp_path,
        monkeypatch,
        capsys,
        [
            "maintain-proof",
            "FND-001",
            "--green",
            "green.json",
            "--evidence",
            "closure.json",
            "--reason",
            "Reviewed",
            "--dry-run",
            flag,
            value,
        ],
        2,
    )
    assert output.out == ""
    assert flag in output.err


def test_latest_retry_invalid_green_path_or_size_returns_stable_domain_code(
    current_maintenance_decision, monkeypatch, capsys
):
    from harness.cli import main

    root, green, closure, selected, decision_id, _ = current_maintenance_decision
    plan = selected["plan"]
    monkeypatch.chdir(root.parent)

    def run_apply(green_arg):
        args = [
            "finding",
            "maintain-proof",
            "FND-001",
            "--green",
            green_arg,
            "--reason",
            plan["reason"],
            "--apply",
            "--operation-id",
            selected["operation_id"],
            "--plan-hash",
            selected["plan_hash"],
            "--decision",
            decision_id,
        ]
        for ref in closure:
            args += ["--evidence", ref]
        code = main(args)
        out = capsys.readouterr()
        return code, out

    code0, _ = run_apply(green)
    assert code0 == 0

    oversized = root / "evidence" / "oversized-green.json"
    oversized.write_bytes(b"{" + b" " * (4 * 1024 * 1024 + 8) + b"}")

    for bad_green, expected_code in (
        ("../current-task.yaml", "PROOF_SOURCE_INVALID"),
        ("does-not-exist.json", "PROOF_SOURCE_INVALID"),
        ("oversized-green.json", "PROOF_PAYLOAD_LIMIT"),
    ):
        code, out = run_apply(bad_green)
        assert code == 2, (bad_green, code, out.err)
        assert out.out == ""
        assert expected_code in out.err, (bad_green, out.err)
        assert "Traceback" not in out.err
        assert "PROOF_MAINTENANCE_PUBLICATION_FAILED" not in out.err
