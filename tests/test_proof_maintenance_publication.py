"""Fixed-purpose v4 publication contracts, confined to synthetic directories.

Opaque JSON/YAML payloads here test file/directory transactions, not domain proof
validity or test-execution qualification. Domain integration owns those checks.
"""

import hashlib
import importlib
import itertools
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path

import pytest

from harness import publication_fs
from harness.telemetry_lock import telemetry_lock
from harness.transaction import PublicationOutcome, StagedArtifact

OPERATION = "7" * 32
FINDING = "findings/FND-001.yaml"
EVENT = f"proof-maintenance/{OPERATION}.json"
OLD_FINDING = b"id: FND-001\nstatus: CLOSED\n"
NEW_FINDING = OLD_FINDING + b"unit_transaction_revision: 2\n"


def domain():
    # No collection-time missing-module failure and no skip/fallback executor.
    return importlib.import_module("harness.publication_owned_directory")


def identity(path):
    info = path.lstat()
    assert stat.S_ISDIR(info.st_mode)
    return info.st_dev, info.st_ino


@pytest.fixture
def publication_root(tmp_path):
    root = tmp_path / ".harness"
    (root / "findings").mkdir(parents=True)
    (root / FINDING).write_bytes(OLD_FINDING)
    return root


def artifacts(prepared):
    raw = json.dumps({
        "publication_id": prepared.publication_id,
        "maintenance_operation_id": OPERATION,
        "directory_identity": list(prepared.directory_identity),
        "unit_transaction_payload": True,
    }, sort_keys=True).encode()
    return (StagedArtifact(EVENT, raw), StagedArtifact(FINDING, NEW_FINDING))


@contextmanager
def original_finding_source(root):
    """Pin actual fixture source under caller owner BEFORE any prepare/corruption."""
    from harness.source_access import read_regular_snapshot_beneath
    from harness.transaction_recovery import _locked

    _locked(root)
    source = read_regular_snapshot_beneath(root / FINDING, root, max_bytes=1024 * 1024)
    assert source.content == OLD_FINDING
    yield source


def publish(api, prepared, *, source, callback):
    outcome = PublicationOutcome()
    payloads = artifacts(prepared)
    api.publish_owned_directory(
        prepared, payloads, expected_sources={EVENT: None, FINDING: source.content}, expected_finding_identity=(source.device, source.inode),
        after_publish=callback, outcome=outcome,
    )
    return outcome, payloads


@pytest.mark.parametrize("mode", ["create", "existing"])
@pytest.mark.parametrize("terminal", [False, True])
def test_native_recovery_dispatch_routes_only_real_v4_to_fixed_owner(publication_root, mode, terminal):
    from harness import transaction

    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, len(layout_roles(mode)))
        snapshot = records_append(api, root, snapshot, state="VALIDATING")
        if terminal:
            snapshot = records_append(api, root, snapshot, state="COMMITTED")
        error = None
        try:
            transaction.recover_pending_publications(root)
        except OSError as caught:
            error = caught
        assert error is None, f"native dispatcher refused admitted v4: {error}"
        assert (root / FINDING).read_bytes() == (NEW_FINDING if terminal else OLD_FINDING)
        assert (root / EVENT).exists() is terminal
        if not terminal:
            assert (root / FINDING).stat().st_ino == old_inode
        retired = root / ".publication-retained" / snapshot["document"]["id"] / "active.json"
        assert api._capture_owned_journal(root, retired)["document"]["state"] == ("COMMITTED" if terminal else "ABORTED")
        assert list((root / ".transactions").iterdir()) == []
        transaction.recover_pending_publications(root)
        assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("field", ["kind", "purpose"])
@pytest.mark.parametrize("value", [None, True, 4, [], {}, "", "storage_activation", "other"])
def test_native_v4_dispatch_rejects_nonexact_domain_without_calling_any_owner(publication_root, monkeypatch, field, value):
    from harness import publication_journal, transaction, transaction_recovery

    api = domain()
    root = publication_root
    (root / ".transactions").mkdir()
    path = root / ".transactions" / ("a" * 32 + ".json")
    document = {"version": 4, "kind": "publication_owned_directory", "purpose": "finding_proof_maintenance"}
    document[field] = value
    raw = journal_raw(document)
    path.write_bytes(raw)
    inode = path.stat().st_ino
    def forbidden(*args, **kwargs):
        pytest.fail("wrong kind/purpose reached a recovery owner")
    monkeypatch.setattr(api, "recover_owned_directory", forbidden)
    monkeypatch.setattr(publication_journal, "recover", forbidden)
    monkeypatch.setattr(transaction_recovery, "recover_operation", forbidden)
    with telemetry_lock(root), pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        transaction.recover_pending_publications(root)
    assert path.read_bytes() == raw and path.stat().st_ino == inode
    assert (root / FINDING).read_bytes() == OLD_FINDING
    assert not (root / ".publication-retained").exists() and not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("version", [0, 5, True, 4.0, "4", None, {}, [], 3])
def test_native_dispatch_unknown_or_nonstrict_versions_never_fall_back(publication_root, monkeypatch, version):
    from harness import publication_journal, transaction, transaction_recovery

    api = domain()
    root = publication_root
    (root / ".transactions").mkdir()
    path = root / ".transactions" / ("a" * 32 + ".json")
    raw = journal_raw({"version": version, "kind": "publication_owned_directory", "purpose": "finding_proof_maintenance"})
    path.write_bytes(raw)
    def forbidden(*args, **kwargs):
        pytest.fail("unknown/nonstrict version reached any recovery owner")
    monkeypatch.setattr(api, "recover_owned_directory", forbidden)
    monkeypatch.setattr(publication_journal, "recover", forbidden)
    monkeypatch.setattr(transaction_recovery, "recover_operation", forbidden)
    with telemetry_lock(root), pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        transaction.recover_pending_publications(root)
    assert path.read_bytes() == raw and not (root / ".publication-retained").exists()


@pytest.mark.parametrize("version", [3, 3.0])
def test_native_storage_activation_refusal_precedes_v4_or_ordinary_routing(publication_root, monkeypatch, version):
    from harness import publication_journal, transaction, transaction_recovery

    root = publication_root
    (root / ".transactions").mkdir()
    path = root / ".transactions" / ("a" * 32 + ".json")
    raw = journal_raw({"version": version, "kind": "storage_activation"})
    path.write_bytes(raw)
    def forbidden(*args, **kwargs):
        pytest.fail("storage activation routed through ordinary/v4 recovery")
    monkeypatch.setattr(domain(), "recover_owned_directory", forbidden)
    monkeypatch.setattr(publication_journal, "recover", forbidden)
    monkeypatch.setattr(transaction_recovery, "recover_operation", forbidden)
    # Preserve historical storage-bootstrap recognition, including its float equality behavior.
    with telemetry_lock(root), pytest.raises(OSError, match="STORE_RECOVERY_REQUIRED"):
        transaction.recover_pending_publications(root)
    assert path.read_bytes() == raw and not (root / ".publication-retained").exists()


@pytest.mark.parametrize("version", [1, 2])
def test_native_legacy_file_recovery_keeps_its_original_owner_and_original_inode_semantics(publication_root, monkeypatch, version):
    from harness import publication_journal, transaction, transaction_recovery

    root = publication_root
    original_inode = (root / FINDING).stat().st_ino
    monkeypatch.setattr(domain(), "recover_owned_directory", lambda *a: pytest.fail("legacy ordinary recovery routed to v4"))
    with telemetry_lock(root):
        if version == 1:
            transaction_recovery.begin(root, [(root / FINDING, OLD_FINDING, NEW_FINDING)])
            (root / FINDING).write_bytes(NEW_FINDING)
        else:
            with publication_journal.prepare(root, (publication_journal.Member(FINDING, OLD_FINDING, NEW_FINDING),)) as operation:
                operation.apply()
        transaction.recover_pending_publications(root)
        assert (root / FINDING).read_bytes() == OLD_FINDING
        if version == 2:
            assert (root / FINDING).stat().st_ino == original_inode
        assert list((root / ".transactions").iterdir()) == []
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("attack", ["duplicate-version", "extra-field", "traversal-member", "float-inode"])
def test_native_v4_dispatch_still_requires_full_strict_reader_and_preserves_bad_journal(publication_root, monkeypatch, attack):
    from harness import transaction

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        path = root / ".transactions" / (document["id"] + ".json")
        if attack == "duplicate-version":
            raw = b'{"version":4,' + journal_raw(document)[1:]
        else:
            if attack == "extra-field":
                document["authority"] = True
            elif attack == "traversal-member":
                document["members"][1]["path"] = "findings/../outside.yaml"
            else:
                document["root"][1] = float(document["root"][1])
            raw = journal_raw(document)
        path.write_bytes(raw)
        inode = path.stat().st_ino
        actual = api.recover_owned_directory
        calls = []
        def strict_owner(*args):
            calls.append(args)
            return actual(*args)
        monkeypatch.setattr(api, "recover_owned_directory", strict_owner)
        with pytest.raises(OSError):
            transaction.recover_pending_publications(root)
        assert len(calls) == 1 and path.read_bytes() == raw and path.stat().st_ino == inode
        assert (root / FINDING).read_bytes() == OLD_FINDING and not (root / "proof-maintenance").exists()


def test_native_readonly_admission_refuses_v4_pending_without_recovering(publication_root, monkeypatch):
    from harness import transaction_recovery

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 3)
        path = Path(snapshot["operation_path"])
        raw, inode = path.read_bytes(), path.stat().st_ino
        monkeypatch.setattr(api, "recover_owned_directory", lambda *a: pytest.fail("read-only admission triggered recovery"))
        with pytest.raises(OSError, match="TRANSACTION_RECOVERY_REQUIRED"):
            transaction_recovery.require_no_pending_publications(root)
        assert path.read_bytes() == raw and path.stat().st_ino == inode
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).exists()


CONCURRENT_OWNER_PROGRAM = r'''
import fcntl, json, sys
from pathlib import Path
from harness import publication_owned_directory as api, transaction
from harness.telemetry_lock import telemetry_lock
root, signals, entry = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
actual_flock = fcntl.flock
def acknowledged_flock(fd, operation):
    if operation == fcntl.LOCK_EX:
        try:
            actual_flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            (signals / "blocked").write_text("actual nonblocking owner acquisition refused")
            return actual_flock(fd, operation)
        return
    return actual_flock(fd, operation)
fcntl.flock = acknowledged_flock
with telemetry_lock(root):
    (signals / "acquired").write_text("owner acquired")
    if entry == "recover":
        transaction.recover_pending_publications(root)
        status = "recovered"
    else:
        try:
            with api.prepare_owned_directory(root, maintenance_operation_id="9" * 32, directory_before="absent"):
                status = "prepared"
        except OSError:
            status = "refused"
    result = {"status":status, "finding":(root / "findings/FND-001.yaml").read_text(),
              "directory":(root / "proof-maintenance").exists(), "pending":len(list((root / ".transactions").iterdir()))}
    (signals / "result.json").write_text(json.dumps(result))
'''


@pytest.mark.parametrize("entry", ["recover", "prepare"])
@pytest.mark.parametrize("commit", [False, True])
def test_v4_native_competing_owner_blocks_until_original_commit_or_abort_finishes(publication_root, tmp_path, entry, commit):
    import subprocess
    import sys
    import time

    api = domain()
    root = publication_root
    signals = tmp_path / "owner-signals"
    signals.mkdir()
    child = None
    outcome = PublicationOutcome()
    primary = AbortFixture("parent rejects callback")

    def callback():
        nonlocal child
        child = subprocess.Popen([sys.executable, "-B", "-c", CONCURRENT_OWNER_PROGRAM, str(root), str(signals), entry],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 12
        while not (signals / "blocked").exists():
            assert child.poll() is None, "contender exited without acknowledged lock contention"
            assert time.monotonic() < deadline, "contender never attempted actual owner lock"
            time.sleep(0.01)
        assert (signals / "blocked").read_text() == "actual nonblocking owner acquisition refused"
        assert not (signals / "acquired").exists() and child.poll() is None
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).exists()
        if not commit:
            raise primary

    try:
        with telemetry_lock(root):
            with original_finding_source(root) as original_source, api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared:
                payloads = artifacts(prepared)
                if commit:
                    api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                                after_publish=callback, outcome=outcome)
                else:
                    with pytest.raises(AbortFixture) as caught:
                        api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                                    after_publish=callback, outcome=outcome)
                    assert caught.value is primary
            assert not (signals / "acquired").exists(), "contender crossed original continuous owner"
            assert list((root / ".transactions").iterdir()) == []
        stdout, stderr = child.communicate(timeout=30)
        assert child.returncode == 0 and stdout == "" and stderr == ""
        observed = json.loads((signals / "result.json").read_text())
        assert observed["finding"] == (NEW_FINDING if commit else OLD_FINDING).decode()
        assert observed["directory"] is commit and observed["pending"] == 0
        assert observed["status"] == ("recovered" if entry == "recover" else "refused" if commit else "prepared")
        assert outcome.committed is commit
        assert (root / FINDING).read_bytes() == (NEW_FINDING if commit else OLD_FINDING)
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.communicate(timeout=5)


def test_native_v4_recovery_requires_held_owner_and_does_not_recover_on_readonly_failure(publication_root, monkeypatch):
    from harness import transaction

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 1)
    path = Path(snapshot["operation_path"])
    before = layout_pin(path)
    monkeypatch.setattr(api, "recover_owned_directory", lambda *a: pytest.fail("unlocked route invoked domain recovery"))
    with pytest.raises(OSError, match="publication lock required"):
        transaction.recover_pending_publications(root)
    assert layout_pin(path) == before and (root / FINDING).read_bytes() == OLD_FINDING


def test_native_interleaved_v4_and_other_pending_refuses_before_dispatch(publication_root, monkeypatch):
    from harness import publication_journal, transaction, transaction_recovery

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 1)
        path = Path(snapshot["operation_path"])
        extra = root / ".transactions" / ("a" * 32 + ".json")
        extra.write_bytes(journal_raw({"version": 1, "state": "PREPARED", "members": []}))
        before = {p.name: layout_pin(p) for p in (root / ".transactions").iterdir()}
        def forbidden(*args, **kwargs):
            pytest.fail("interleaved pending selected an arbitrary recovery order")
        monkeypatch.setattr(api, "recover_owned_directory", forbidden)
        monkeypatch.setattr(publication_journal, "recover", forbidden)
        monkeypatch.setattr(transaction_recovery, "recover_operation", forbidden)
        with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
            transaction.recover_pending_publications(root)
        assert {p.name: layout_pin(p) for p in (root / ".transactions").iterdir()} == before
        assert path.is_file() and extra.is_file() and (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_owner_rejected_second_invocation_does_not_claim_previous_commit(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        payloads = artifacts(prepared)
        outcome = PublicationOutcome()
        api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                    after_publish=lambda: None, outcome=outcome)
        assert outcome.committed is True
        with pytest.raises(OSError):
            api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                        after_publish=lambda: pytest.fail("second callback"), outcome=outcome)
        assert outcome.committed is False, "new rejected invocation reused earlier commit fact"
        assert (root / FINDING).read_bytes() == NEW_FINDING


@pytest.mark.parametrize("role", ["directory", "event", "finding"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_v4_owner_move_error_preserves_primary_and_rolls_back_known_positions(publication_root, monkeypatch, role, when):
    api = domain()
    root = publication_root
    primary = OSError("native member move failed")
    outcome = PublicationOutcome()
    old_inode = (root / FINDING).stat().st_ino
    native_move, native_exchange = api.fs.move_noreplace, api.fs.exchange
    failed = False

    def intercepted(call, args, match):
        nonlocal failed
        if match and not failed:
            failed = True
            if when == "after":
                call(*args)
            raise primary
        return call(*args)

    def move(source, name, destination, target):
        match = (role == "directory" and name == "directory" and target == "proof-maintenance"
                 or role == "event" and name == "event" and target == OPERATION + ".json")
        return intercepted(native_move, (source, name, destination, target), match)

    def exchange(*args):
        return intercepted(native_exchange, args, role == "finding")

    with telemetry_lock(root):
        with (original_finding_source(root) as original_source, pytest.raises(OSError) as caught, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ) as prepared):
            payloads = artifacts(prepared)
            with monkeypatch.context() as patch:
                patch.setattr(api.fs, "move_noreplace", move)
                patch.setattr(api.fs, "exchange", exchange)
                api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                            after_publish=lambda: pytest.fail("callback after move failure"), outcome=outcome)
        assert caught.value is primary and failed and outcome.committed is False
        assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
        assert not (root / "proof-maintenance").exists() and list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("point", ["retirement", "commit-close", "commit-parent-sync"])
def test_v4_owner_commit_boundary_error_never_aborts_or_reissues_after_commit_attempt(publication_root, monkeypatch, point):
    api = domain()
    root = publication_root
    outcome = PublicationOutcome()
    primary = OSError("commit boundary failed: " + point)
    native_move, sync, close_preparation = api.fs.move_noreplace, api.fs.sync_directory, api._close_preparation
    commit_record = False
    with telemetry_lock(root):
        with (original_finding_source(root) as original_source, pytest.raises(OSError) as caught, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ) as prepared):
            payloads = artifacts(prepared)
            private = root / ".publication-retained" / prepared.publication_id
            path = root / ".transactions" / (prepared.publication_id + ".json")

            def move(source, name, destination, target):
                nonlocal commit_record
                if point == "retirement" and target == "active.json":
                    raise primary
                result = native_move(source, name, destination, target)
                if target.startswith("state-"):
                    document = json.loads((private / target).read_bytes())["operation"]
                    commit_record = document["state"] == "COMMITTED"
                return result

            def parent_sync(descriptor):
                if point == "commit-parent-sync" and commit_record and os.fstat(descriptor).st_ino == private.stat().st_ino:
                    raise primary
                return sync(descriptor)

            def close_after_commit(fds, owner):
                close_preparation(fds, owner)
                if point == "commit-close" and commit_record and set(fds) == {"root", "retained", "slots"}:
                    raise primary

            with monkeypatch.context() as patch:
                patch.setattr(api.fs, "move_noreplace", move)
                patch.setattr(api.fs, "sync_directory", parent_sync)
                patch.setattr(api, "_close_preparation", close_after_commit)
                api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                            after_publish=lambda: None, outcome=outcome)
        assert caught.value is primary
        assert outcome.committed is (point != "commit-parent-sync")
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).exists()
        assert api._capture_owned_journal(root, path)["document"]["state"] == "COMMITTED"
        recovery_without_forward(api, root, path, monkeypatch)
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).exists()
        assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("stage", ["forward-before", "abort-after", "restored"])
def test_v4_recovery_private_unknown_child_blocks_each_direction_and_progress_without_aborted_record(publication_root, stage):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 0 if stage == "forward-before" else 1)
        document = json.loads(journal_raw(snapshot["document"]))
        if stage != "forward-before":
            snapshot = records_append(api, root, snapshot, state="ABORTING")
            document = json.loads(journal_raw(snapshot["document"]))
        layout_start_intent(document, "directory", "forward" if stage == "forward-before" else "abort")
        snapshot = api._append_owned_frame(root, snapshot, document)
        if stage != "forward-before":
            layout_fixture_move(root, snapshot["document"], "directory", "abort")
            if stage == "restored":
                document = json.loads(journal_raw(snapshot["document"]))
                document["directory"]["progress"], document["intent"] = "RESTORED", None
                snapshot = api._append_owned_frame(root, snapshot, document)
        private = root / ".publication-retained" / snapshot["document"]["id"]
        marker = private / "directory/unknown"
        marker.write_bytes(b"unowned after move")
        before = {p.name: layout_pin(p) for p in private.iterdir() if p.is_file()}
        with pytest.raises(OSError):
            api.recover_owned_directory(root, snapshot["operation_path"])
        assert {p.name: layout_pin(p) for p in private.iterdir() if p.is_file()} == before
        assert marker.read_bytes() == b"unowned after move"
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_callback_unknown_child_preserves_primary_and_leaves_blocked_partial_state(publication_root):
    api = domain()
    root = publication_root
    primary = RuntimeError("callback source check failed")
    outcome = PublicationOutcome()
    with telemetry_lock(root):
        with (original_finding_source(root) as original_source, pytest.raises(RuntimeError) as caught, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ) as prepared):
            payloads = artifacts(prepared)
            path = root / ".transactions" / (prepared.publication_id + ".json")
            def callback():
                (root / "proof-maintenance/unknown").write_bytes(b"do not remove")
                raise primary
            api.publish_owned_directory(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                                        after_publish=callback, outcome=outcome)
        assert caught.value is primary and outcome.committed is False
        assert "PUBLICATION_ABORT_FAILED: recovery required; objects retained" in primary.__notes__
        assert (root / "proof-maintenance/unknown").read_bytes() == b"do not remove"
        assert path.is_file() and (root / FINDING).read_bytes() == NEW_FINDING
        with pytest.raises(OSError):
            api.recover_owned_directory(root, path)
        assert (root / "proof-maintenance/unknown").read_bytes() == b"do not remove"


OWNER_KILL_PROGRAM = r'''
import os, signal, sys
from pathlib import Path
from harness import publication_owned_directory as api
from harness.telemetry_lock import telemetry_lock
from harness.source_access import read_regular_snapshot_beneath
from harness.transaction import StagedArtifact, PublicationOutcome
root, mode, point, entry = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
current = {}
def kill():
    os.kill(os.getpid(), signal.SIGKILL)
intent, move_step, native_move, native_exchange, append = (
    api._OwnedDirectoryOperation._intent, api._OwnedDirectoryOperation._move,
    api.fs.move_noreplace, api.fs.exchange, api._append_owned_frame)
def interrupted_intent(self, role, direction):
    result = intent(self, role, direction)
    if point == direction + "-" + role + "-intent": kill()
    return result
def interrupted_step(self):
    current.clear()
    current.update(self.snapshot["document"]["intent"])
    role, direction = current["member"], current["direction"]
    result = move_step(self)
    if point == direction + "-" + role + "-progress": kill()
    return result
def interrupted_move(source, name, destination, target):
    if target == "active.json" and point == "retirement-before": kill()
    result = native_move(source, name, destination, target)
    if target == "active.json" and point == "retirement-after": kill()
    if point.endswith("-move") and current:
        if (current["member"] == "directory" and {name, target} == {"directory", "proof-maintenance"}
            or current["member"] == "event" and (name == "event" or target == "event")):
            if point == current["direction"] + "-" + current["member"] + "-move": kill()
    return result
def interrupted_exchange(*args):
    result = native_exchange(*args)
    if point == current.get("direction", "") + "-finding-move": kill()
    return result
def interrupted_append(root, snapshot, after, **kwargs):
    if after["state"] == "COMMITTED" and point == "COMMITTED-before": kill()
    result = append(root, snapshot, after, **kwargs)
    if point == after["state"] + "-record": kill()
    return result
api._OwnedDirectoryOperation._intent = interrupted_intent
api._OwnedDirectoryOperation._move = interrupted_step
api.fs.move_noreplace, api.fs.exchange, api._append_owned_frame = interrupted_move, interrupted_exchange, interrupted_append
with telemetry_lock(root):
    if entry == "recover":
        paths = list((root / ".transactions").iterdir())
        assert len(paths) == 1
        api.recover_owned_directory(root, paths[0])
    else:
        original_source = read_regular_snapshot_beneath(root / "findings/FND-001.yaml", root, max_bytes=1024 * 1024)
        assert original_source.content == b"id: FND-001\nstatus: CLOSED\n"
        directory = root / "proof-maintenance"
        before = (directory.stat().st_dev, directory.stat().st_ino) if mode == "existing" else "absent"
        with api.prepare_owned_directory(root, maintenance_operation_id="7" * 32, directory_before=before) as prepared:
            artifacts = (StagedArtifact("proof-maintenance/" + "7" * 32 + ".json", b'{"synthetic_owner":true}'),
                         StagedArtifact("findings/FND-001.yaml", b"id: FND-001\nstatus: CLOSED\nunit_transaction_revision: 2\n"))
            def callback():
                if point == "callback": kill()
            api.publish_owned_directory(prepared, artifacts,
                expected_sources={artifacts[0].relative_path:None, artifacts[1].relative_path:original_source.content}, expected_finding_identity=(original_source.device, original_source.inode),
                after_publish=callback, outcome=PublicationOutcome())
raise RuntimeError("kill point not reached: " + point)
'''


def owner_kill(root, mode, point, entry="publish"):
    import signal
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-B", "-c", OWNER_KILL_PROGRAM, str(root), mode, point, entry],
                            capture_output=True, text=True, check=False, timeout=40)
    assert result.returncode == -signal.SIGKILL, (point, result.returncode, result.stdout, result.stderr)
    assert result.stderr == ""


def recovery_without_forward(api, root, path, monkeypatch):
    move, exchange = api.fs.move_noreplace, api.fs.exchange
    counts = {"reverse_exchange": 0}

    def no_forward_move(source, name, destination, target):
        assert not (name == "directory" and target == "proof-maintenance"), "recovery moved directory forward"
        assert not (name == "event" and target == OPERATION + ".json"), "recovery moved event forward"
        return move(source, name, destination, target)

    def reverse_exchange(*args):
        assert (root / FINDING).read_bytes() == NEW_FINDING, "exchange was repeated or forward"
        counts["reverse_exchange"] += 1
        return exchange(*args)

    with monkeypatch.context() as patch:
        patch.setattr(api.fs, "move_noreplace", no_forward_move)
        patch.setattr(api.fs, "exchange", reverse_exchange)
        patch.setattr(api._OwnedDirectoryOperation, "apply", lambda *a: pytest.fail("recovery called apply"))
        patch.setattr(api._OwnedDirectoryOperation, "commit", lambda *a: pytest.fail("recovery supplemented COMMITTED"))
        api.recover_owned_directory(root, path)
    assert counts["reverse_exchange"] <= 1


FORWARD_KILLS = [
    (mode, "forward-" + role + "-" + phase)
    for mode, roles in [("create", ["directory", "event", "finding"]), ("existing", ["event", "finding"])]
    for role in roles for phase in ("intent", "move", "progress")
] + [(mode, point) for mode in ("create", "existing")
     for point in ("callback", "COMMITTED-before", "COMMITTED-record", "retirement-before", "retirement-after")]


@pytest.mark.parametrize("mode,point", FORWARD_KILLS)
def test_v4_owner_forward_sigkill_recovery_never_supplements_commit(publication_root, mode, point, monkeypatch):
    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    if mode == "existing":
        (root / "proof-maintenance").mkdir()
        (root / "proof-maintenance/legacy.json").write_bytes(b"keep existing history")
        old_directory = identity(root / "proof-maintenance")
    owner_kill(root, mode, point)
    slots = list((root / ".publication-retained").iterdir())
    assert len(slots) == 1
    private = slots[0]
    active = root / ".transactions" / (private.name + ".json")
    path = active if active.exists() else private / "active.json"
    committed = point in {"COMMITTED-record", "retirement-before", "retirement-after"}
    with telemetry_lock(root):
        recovery_without_forward(api, root, path, monkeypatch)
        retired = private / "active.json"
        final = api._capture_owned_journal(root, retired)
        assert final["document"]["state"] == ("COMMITTED" if committed else "ABORTED")
        before = {p.name: layout_pin(p) for p in private.iterdir() if p.is_file()}
        recovery_without_forward(api, root, retired, monkeypatch)
        assert {p.name: layout_pin(p) for p in private.iterdir() if p.is_file()} == before
    assert (root / FINDING).read_bytes() == (NEW_FINDING if committed else OLD_FINDING)
    assert (root / EVENT).exists() is committed
    if not committed:
        assert (root / FINDING).stat().st_ino == old_inode
        assert (root / "proof-maintenance").exists() is (mode == "existing")
    if mode == "existing":
        assert identity(root / "proof-maintenance") == old_directory
        assert (root / "proof-maintenance/legacy.json").read_bytes() == b"keep existing history"
    assert list((root / ".transactions").iterdir()) == []


ABORT_KILLS = [(mode, "abort-" + role + "-" + phase)
               for mode, roles in [("create", ["directory", "event", "finding"]), ("existing", ["event", "finding"])]
               for role in roles for phase in ("intent", "move", "progress")]


@pytest.mark.parametrize("mode,point", ABORT_KILLS)
def test_v4_owner_reverse_sigkill_settles_only_remaining_abort_actions(publication_root, mode, point, monkeypatch):
    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, len(layout_roles(mode)))
        snapshot = records_append(api, root, snapshot, state="VALIDATING")
    owner_kill(root, mode, point, entry="recover")
    private = root / ".publication-retained" / snapshot["document"]["id"]
    path = root / ".transactions" / (private.name + ".json")
    with telemetry_lock(root):
        recovery_without_forward(api, root, path, monkeypatch)
        assert api._capture_owned_journal(root, private / "active.json")["document"]["state"] == "ABORTED"
    assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
    assert not (root / EVENT).exists()
    assert (root / "proof-maintenance").exists() is (mode == "existing")
    assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("mode", ["create", "existing"])
@pytest.mark.parametrize("point", ["ABORTED-record", "retirement-before", "retirement-after"])
def test_v4_recovery_terminal_abort_sigkill_only_verifies_and_retires(publication_root, mode, point, monkeypatch):
    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, len(layout_roles(mode)))
        snapshot = records_append(api, root, snapshot, state="VALIDATING")
    owner_kill(root, mode, point, entry="recover")
    private = root / ".publication-retained" / snapshot["document"]["id"]
    active = root / ".transactions" / (private.name + ".json")
    path = active if active.exists() else private / "active.json"
    assert (root / FINDING).read_bytes() == OLD_FINDING
    with telemetry_lock(root), monkeypatch.context() as patch:
        patch.setattr(api._OwnedDirectoryOperation, "_move", lambda *a: pytest.fail("ABORTED repeated compensation"))
        recovery_without_forward(api, root, path, monkeypatch)
        assert api._capture_owned_journal(root, private / "active.json")["document"]["state"] == "ABORTED"
    assert (root / FINDING).stat().st_ino == old_inode and not (root / EVENT).exists()
    assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("invalid", ["wrong-identity", "sync-and-close"])
def test_v4_member_sync_preserves_primary_and_closes_own_fd(publication_root, monkeypatch, invalid):
    api = domain()
    root = publication_root
    parent = publication_fs.open_directory(root / "findings")
    info = (root / FINDING).stat()
    expected = [info.st_dev, info.st_ino]
    primary = OSError("member sync failed")
    original_open, original_close = os.open, os.close
    opened = None

    def open_member(*args, **kwargs):
        nonlocal opened
        opened = original_open(*args, **kwargs)
        return opened

    def fail_sync(descriptor):
        raise primary

    def close_then_fail(descriptor):
        original_close(descriptor)
        if invalid == "sync-and-close" and descriptor == opened:
            raise OSError("secondary member close failure")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(api.os, "open", open_member)
            patch.setattr(api.os, "close", close_then_fail)
            patch.setattr(api.os, "fsync", fail_sync)
            if invalid == "wrong-identity":
                expected[1] += 1
            with pytest.raises(OSError) as caught:
                api._sync_owned_file(parent, Path(FINDING).name, expected)
        if invalid == "sync-and-close":
            assert caught.value is primary and "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in primary.__notes__
        else:
            assert str(caught.value).startswith("TRANSACTION_RECOVERY_BLOCKED")
        with pytest.raises(OSError):
            os.fstat(opened)
        assert (root / FINDING).read_bytes() == OLD_FINDING
    finally:
        original_close(parent)


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_explicit_recovery_aborts_validating_without_forward_or_callback(publication_root, mode, monkeypatch):
    api = domain()
    root = publication_root
    original_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, len(layout_roles(mode)))
        snapshot = records_append(api, root, snapshot, state="VALIDATING")
        path = Path(snapshot["operation_path"])
        moves = []
        original_move = api.fs.move_noreplace

        def reverse_or_metadata_only(source, name, destination, target):
            assert not (name == "directory" and target == "proof-maintenance"), "recovery executed forward directory move"
            assert not (name == "event" and target == OPERATION + ".json"), "recovery published event"
            moves.append((name, target))
            return original_move(source, name, destination, target)

        monkeypatch.setattr(api.fs, "move_noreplace", reverse_or_metadata_only)
        api.recover_owned_directory(root, path)
        assert (root / FINDING).read_bytes() == OLD_FINDING, "recovery failed to restore original Finding"
        assert (root / FINDING).stat().st_ino == original_inode
        assert not (root / EVENT).exists()
        assert (root / "proof-maintenance").exists() is (mode == "existing")
        assert not path.exists()
        retired = root / ".publication-retained" / snapshot["document"]["id"] / "active.json"
        assert api._capture_owned_journal(root, retired)["document"]["state"] == "ABORTED"
        assert any(target == "event" for _, target in moves)
        if mode == "create":
            assert any(target == "directory" for _, target in moves)


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_record_capture_binds_initial_raw_identity_and_real_layout(publication_root, mode):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root, mode)
        path = root / ".transactions" / (document["id"] + ".json")
        snapshot = api._capture_owned_journal(root, path)
        assert type(snapshot) is dict, "native capture did not return verified facts"
        assert snapshot["initial"] == initial and snapshot["document"] == document
        assert snapshot["sequence"] == 0 and snapshot["previous"] == initial[1]
        assert snapshot["records"] == {} and snapshot["side"] is None
        assert snapshot["operation_path"] == str(path.absolute())
        assert (root / FINDING).read_bytes() == OLD_FINDING and not (root / EVENT).exists()


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_frame_writer_persists_one_canonical_digest_link_before_any_member_move(publication_root, mode):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root, mode)
        path = root / ".transactions" / (document["id"] + ".json")
        before = api._capture_owned_journal(root, path)
        after = json.loads(journal_raw(document))
        after["state"] = "APPLYING"
        updated = api._append_owned_frame(root, before, after)
        frame_path = root / ".publication-retained" / document["id"] / "state-00000001.json"
        assert frame_path.is_file(), "frame writer did not durably publish next record"
        frame = api._decode_frame(frame_path.read_bytes(), sequence=1, previous=initial[1], before=document)
        assert frame["operation"] == after
        assert updated["sequence"] == 1 and updated["previous"] == hashlib.sha256(frame_path.read_bytes()).hexdigest()
        assert updated == api._capture_owned_journal(root, path)
        assert before["sequence"] == 0 and before["records"] == {}
        assert not (root / EVENT).exists() and (root / FINDING).read_bytes() == OLD_FINDING
        assert (root / "proof-maintenance").exists() is (mode == "existing")


def records_append(api, root, snapshot, **updates):
    after = json.loads(journal_raw(snapshot["document"]))
    after.update(updates)
    return api._append_owned_frame(root, snapshot, after)


def records_apply(root, mode, count):
    api = domain()
    document, _ = layout_case(root, mode)
    path = root / ".transactions" / (document["id"] + ".json")
    snapshot = api._capture_owned_journal(root, path)
    snapshot = records_append(api, root, snapshot, state="APPLYING")
    for role in layout_roles(mode)[:count]:
        after = json.loads(journal_raw(snapshot["document"]))
        layout_start_intent(after, role, "forward")
        snapshot = api._append_owned_frame(root, snapshot, after)
        layout_fixture_move(root, snapshot["document"], role)
        after = json.loads(journal_raw(snapshot["document"]))
        layout_role(after, role)["progress"] = "APPLIED"
        after["intent"] = None
        snapshot = api._append_owned_frame(root, snapshot, after)
    return snapshot


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_record_writer_and_capture_replay_real_full_forward_metadata_chain(publication_root, mode):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, len(layout_roles(mode)))
        snapshot = records_append(api, root, snapshot, state="VALIDATING")
        snapshot = records_append(api, root, snapshot, state="COMMITTED")
        path = root / ".transactions" / (snapshot["document"]["id"] + ".json")
        assert snapshot == api._capture_owned_journal(root, path)
        assert snapshot["sequence"] == 3 + 2 * len(layout_roles(mode))
        assert len(snapshot["records"]) == snapshot["sequence"]
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).is_file()
        # Fixture-only terminal handoff; production retirement/owner policy not implemented yet.
        private = root / ".publication-retained" / snapshot["document"]["id"]
        (private / "manifest.json").write_bytes(journal_raw(snapshot["document"]))
        path.rename(private / "active.json")
        retired = api._capture_owned_journal(root, private / "active.json")
        assert retired["document"] == snapshot["document"] and retired["initial"] == snapshot["initial"]
        assert {"manifest.json", "active.json"} <= set(retired["records"])
        with pytest.raises(OSError):
            records_append(api, root, retired, state="ABORTING")


@pytest.mark.parametrize("mode,count", [("create", n) for n in range(4)] + [("existing", n) for n in range(3)])
def test_v4_record_writer_replays_reverse_metadata_chain_for_each_applied_prefix(publication_root, mode, count):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, mode, count)
        snapshot = records_append(api, root, snapshot, state="ABORTING")
        for role in reversed(layout_roles(mode)[:count]):
            after = json.loads(journal_raw(snapshot["document"]))
            layout_start_intent(after, role, "abort")
            snapshot = api._append_owned_frame(root, snapshot, after)
            layout_fixture_move(root, snapshot["document"], role, "abort")
            after = json.loads(journal_raw(snapshot["document"]))
            layout_role(after, role)["progress"] = "RESTORED"
            after["intent"] = None
            snapshot = api._append_owned_frame(root, snapshot, after)
        snapshot = records_append(api, root, snapshot, state="ABORTED")
        assert snapshot == api._capture_owned_journal(root, snapshot["operation_path"])
        assert (root / FINDING).read_bytes() == OLD_FINDING and not (root / EVENT).exists()
        assert (root / "proof-maintenance").exists() is (mode == "existing")
        with pytest.raises(OSError):
            records_append(api, root, snapshot, state="APPLYING")


@pytest.mark.parametrize("attack", ["previous", "sequence", "float-version", "immutable", "skip-state", "duplicate-json",
                                    "gap", "unknown-slot", "symlink", "fifo", "manifest-before-terminal"])
def test_v4_record_capture_refuses_tampered_or_unknown_history_without_mutation(publication_root, attack, tmp_path):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 0)
        private = root / ".publication-retained" / snapshot["document"]["id"]
        frame_path = private / "state-00000001.json"
        frame = json.loads(frame_path.read_bytes())
        if attack in {"previous", "sequence", "float-version", "immutable", "skip-state"}:
            if attack == "previous":
                frame["previous"] = "0" * 64
            elif attack == "sequence":
                frame["sequence"] = 2
            elif attack == "float-version":
                frame["version"] = 4.0
            elif attack == "immutable":
                frame["operation"]["maintenance_operation_id"] = "9" * 32
                frame["operation"]["members"][0]["path"] = "proof-maintenance/" + "9" * 32 + ".json"
            else:
                frame["operation"]["state"] = "COMMITTED"
                journal_progress(frame["operation"], ["APPLIED"] * 3)
            frame_path.write_bytes(journal_raw(frame))
        elif attack == "duplicate-json":
            frame_path.write_bytes(b'{"version":4,' + frame_path.read_bytes()[1:])
        elif attack == "gap":
            frame_path.rename(private / "state-00000002.json")
        elif attack == "unknown-slot":
            (private / "unknown").write_bytes(b"unowned")
        elif attack == "manifest-before-terminal":
            (private / "manifest.json").write_bytes(journal_raw(snapshot["document"]))
        else:
            raw = frame_path.read_bytes()
            frame_path.rename(root / "saved-frame")
            if attack == "symlink":
                outside = tmp_path / "outside-frame"
                outside.write_bytes(raw)
                frame_path.symlink_to(outside)
            else:
                os.mkfifo(frame_path)
        expected_names = {path.name for path in private.iterdir()}
        with pytest.raises(OSError):
            api._capture_owned_journal(root, snapshot["operation_path"])
        assert {path.name for path in private.iterdir()} == expected_names
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("which", ["initial", "frame", "new-tail"])
def test_v4_frame_writer_refuses_stale_pins_instead_of_adopting_valid_replacement_history(publication_root, which):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 0)
        private = root / ".publication-retained" / snapshot["document"]["id"]
        if which == "new-tail":
            current = records_append(api, root, snapshot, state="ABORTING")
            assert current["sequence"] == 2
        else:
            path = Path(snapshot["operation_path"]) if which == "initial" else private / "state-00000001.json"
            raw = path.read_bytes()
            path.rename(root / "saved-record")
            path.write_bytes(raw)
        # A fresh reader may capture internally consistent bytes. Original invocation must not rebind pins.
        api._capture_owned_journal(root, snapshot["operation_path"])
        with pytest.raises(OSError):
            records_append(api, root, snapshot, state="ABORTING")
        assert not (private / "state-00000003.json").exists()
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("attack", ["progress-without-move", "advance-without-intent", "mutate-root", "state-skip"])
def test_v4_frame_writer_checks_legal_edge_and_actual_target_layout_before_writing(publication_root, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        snapshot = records_apply(root, "create", 0)
        if attack == "progress-without-move":
            document = json.loads(journal_raw(snapshot["document"]))
            layout_start_intent(document, "directory", "forward")
            snapshot = api._append_owned_frame(root, snapshot, document)
        after = json.loads(journal_raw(snapshot["document"]))
        if attack in {"progress-without-move", "advance-without-intent"}:
            after["directory"]["progress"] = "APPLIED"
            after["intent"] = None
        elif attack == "mutate-root":
            after["root"][1] += 1
        else:
            after["state"] = "COMMITTED"
            journal_progress(after, ["APPLIED"] * 3)
        private = root / ".publication-retained" / after["id"]
        before_names = {path.name for path in private.iterdir()}
        with pytest.raises(OSError):
            api._append_owned_frame(root, snapshot, after)
        assert {path.name for path in private.iterdir()} == before_names
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("phase", ["file-sync", "before-move", "after-move", "parent-sync", "close"])
def test_v4_frame_writer_fault_keeps_initial_and_exact_candidate_stage_without_retry(publication_root, monkeypatch, phase):
    api = domain()
    root = publication_root
    primary = OSError("frame boundary failed: " + phase)
    with telemetry_lock(root):
        document, _ = layout_case(root)
        path = root / ".transactions" / (document["id"] + ".json")
        snapshot = api._capture_owned_journal(root, path)
        after = json.loads(journal_raw(document))
        after["state"] = "APPLYING"
        private = root / ".publication-retained" / document["id"]
        move, sync, fsync, close = api.fs.move_noreplace, api.fs.sync_directory, os.fsync, os.close
        root_slot_inode = private.stat().st_ino
        target_close = None

        def interrupted_move(source, name, destination, target):
            if phase == "before-move":
                raise primary
            result = move(source, name, destination, target)
            if phase == "after-move":
                raise primary
            return result

        def fail_file_sync(descriptor):
            if phase == "file-sync" and stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise primary
            return fsync(descriptor)

        def fail_parent_sync(descriptor):
            if phase == "parent-sync" and os.fstat(descriptor).st_ino == root_slot_inode:
                raise primary
            return sync(descriptor)

        def fail_owned_close(descriptor):
            nonlocal target_close
            if phase == "close" and os.fstat(descriptor).st_ino == root_slot_inode:
                target_close = descriptor
            close(descriptor)
            if descriptor == target_close:
                raise primary

        with monkeypatch.context() as patch:
            patch.setattr(api.fs, "move_noreplace", interrupted_move)
            patch.setattr(api.os, "fsync", fail_file_sync)
            patch.setattr(api.fs, "sync_directory", fail_parent_sync)
            # Close failure is injected only for writer-owned fds, not reader/inspector preflight.
            if phase == "close":
                original_close_preparation = api._close_preparation
                def close_writer_only(fds, prepared):
                    if set(fds) == {"root", "retained", "slots"}:
                        with monkeypatch.context() as close_patch:
                            close_patch.setattr(api.os, "close", fail_owned_close)
                            return original_close_preparation(fds, prepared)
                    return original_close_preparation(fds, prepared)
                patch.setattr(api, "_close_preparation", close_writer_only)
            with pytest.raises(OSError) as caught:
                api._append_owned_frame(root, snapshot, after)
        assert caught.value is primary
        frame = private / "state-00000001.json"
        published = phase in {"after-move", "parent-sync", "close"}
        assert frame.exists() is published
        assert len(list(private.glob(".record-*.tmp"))) == int(not published)
        assert path.read_bytes() and snapshot["sequence"] == 0
        if published:
            captured = api._capture_owned_journal(root, path)
            assert captured["document"]["state"] == "APPLYING" and captured["sequence"] == 1
        else:
            with pytest.raises(OSError):
                api._capture_owned_journal(root, path)
        assert (root / FINDING).read_bytes() == OLD_FINDING and not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("attack", ["source-changed", "temporary-replaced", "unknown-private-entry", "target-created"])
def test_v4_frame_writer_prepublication_rechecks_sources_temp_and_unknown_objects(publication_root, monkeypatch, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        snapshot = api._capture_owned_journal(root, root / ".transactions" / (document["id"] + ".json"))
        after = json.loads(journal_raw(document))
        after["state"] = "APPLYING"
        private = root / ".publication-retained" / document["id"]
        writer, move = api._write_exclusive_owned_file, api.fs.move_noreplace
        marker = None

        def write_then_mutate(parent, name, raw):
            nonlocal marker
            pin = writer(parent, name, raw)
            if attack == "source-changed":
                marker = root / FINDING
                marker.write_bytes(b"external edit during frame write")
            elif attack == "temporary-replaced":
                marker = root / "saved-temporary"
                (private / name).rename(marker)
                (private / name).write_bytes(raw)
            elif attack == "unknown-private-entry":
                marker = private / "unknown"
                marker.write_bytes(b"external private entry")
            return pin

        def competing_frame(source, name, destination, target):
            nonlocal marker
            if attack == "target-created":
                marker = private / target
                marker.write_bytes(b"unknown concurrent frame")
            return move(source, name, destination, target)

        monkeypatch.setattr(api, "_write_exclusive_owned_file", write_then_mutate)
        monkeypatch.setattr(api.fs, "move_noreplace", competing_frame)
        with pytest.raises(OSError):
            api._append_owned_frame(root, snapshot, after)
        assert marker.is_file() and marker.read_bytes()
        assert len(list(private.glob(".record-*.tmp"))) == 1
        assert not (private / "state-00000001.json").exists() or attack == "target-created"
        if attack == "target-created":
            assert marker.read_bytes() == b"unknown concurrent frame"
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("point", ["temp-synced", "before-move", "after-move", "parent-synced", "returned"])
def test_v4_record_frame_sigkill_never_moves_members_or_completes_recovery(publication_root, point):
    import signal
    import subprocess
    import sys

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
    path = root / ".transactions" / (document["id"] + ".json")
    old_inode = (root / FINDING).stat().st_ino
    program = r'''
import json, os, signal, sys
from pathlib import Path
from harness import publication_owned_directory as api
from harness.telemetry_lock import telemetry_lock
root, path, point = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
def kill():
    os.kill(os.getpid(), signal.SIGKILL)
with telemetry_lock(root):
    snapshot = api._capture_owned_journal(root, path)
    after = json.loads(json.dumps(snapshot["document"]))
    after["state"] = "APPLYING"
    write, move, sync = api._write_exclusive_owned_file, api.fs.move_noreplace, api.fs.sync_directory
    def interrupted_write(parent, name, content):
        pin = write(parent, name, content)
        if point == "temp-synced": kill()
        return pin
    def interrupted_move(source, name, destination, target):
        if point == "before-move": kill()
        move(source, name, destination, target)
        if point == "after-move": kill()
    def interrupted_sync(descriptor):
        sync(descriptor)
        if point == "parent-synced": kill()
    api._write_exclusive_owned_file, api.fs.move_noreplace, api.fs.sync_directory = interrupted_write, interrupted_move, interrupted_sync
    api._append_owned_frame(root, snapshot, after)
    if point == "returned": kill()
raise RuntimeError("kill point not reached")
'''
    result = subprocess.run([sys.executable, "-B", "-c", program, str(root), str(path), point],
                            capture_output=True, text=True, check=False, timeout=25)
    assert result.returncode == -signal.SIGKILL and result.stderr == ""
    private = root / ".publication-retained" / document["id"]
    published = point in {"after-move", "parent-synced", "returned"}
    assert (private / "state-00000001.json").exists() is published
    assert len(list(private.glob(".record-*.tmp"))) == int(not published)
    with telemetry_lock(root):
        if published:
            captured = api._capture_owned_journal(root, path)
            assert captured["sequence"] == 1 and captured["document"]["state"] == "APPLYING"
        else:
            with pytest.raises(OSError):
                api._capture_owned_journal(root, path)
    assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
    assert not (root / "proof-maintenance").exists() and (private / "event").is_file()


@pytest.mark.parametrize("suffix", ["unknown.json", "../unknown.json", "0" * 32 + ".yaml", "A" * 32 + ".json"])
def test_v4_record_capture_rejects_noncanonical_operation_paths_before_reads(publication_root, monkeypatch, suffix):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        layout_case(root)
        monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("invalid operation path opened filesystem"))
        with pytest.raises(OSError):
            api._capture_owned_journal(root, root / ".transactions" / suffix)


@pytest.mark.parametrize("attack", ["unknown-version", "wrong-kind", "wrong-purpose", "wrong-id", "wrong-root", "wrong-storage"])
def test_v4_record_capture_refuses_bad_initial_before_reading_extra_records(publication_root, monkeypatch, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        path = root / ".transactions" / (document["id"] + ".json")
        if attack == "unknown-version":
            document["version"] = 3
        elif attack == "wrong-kind":
            document["kind"] = "storage"
        elif attack == "wrong-purpose":
            document["purpose"] = "other"
        elif attack == "wrong-id":
            document["id"] = "9" * 32
        elif attack == "wrong-root":
            document["root"][1] += 1
        else:
            document["storage"]["slots"][1] += 100000
        path.write_bytes(journal_raw(document))
        original_read = api._read_owned_record
        read_names = []

        def read_initial_only(parent, name):
            read_names.append(name)
            assert name == path.name, "invalid initial record granted more reads"
            return original_read(parent, name)

        monkeypatch.setattr(api, "_read_owned_record", read_initial_only)
        with pytest.raises(OSError):
            api._capture_owned_journal(root, path)
        assert read_names == [path.name]
        assert path.read_bytes() == journal_raw(document)


@pytest.mark.parametrize("pending", [[], {"arbitrary": None}, {".record-" + "A" * 32 + ".tmp": None},
                                    {".record-" + "0" * 32 + ".tmp": ([17, True], "a" * 64)},
                                    {".record-" + "0" * 32 + ".tmp": ([17, 1], "a" * 64),
                                     ".record-" + "1" * 32 + ".tmp": ([17, 2], "b" * 64)}])
def test_v4_frame_pending_transport_never_grants_arbitrary_or_multiple_names(publication_root, monkeypatch, pending):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("invalid transport pin opened filesystem"))
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial, pending=pending)


def test_v4_record_read_error_preserves_primary_over_stream_close_error(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    parent = publication_fs.open_directory(root / "findings")
    original_fdopen = os.fdopen
    primary = OSError("record read failed")
    descriptor = None

    class ReadFailure:
        def __init__(self, fd, mode):
            nonlocal descriptor
            descriptor = fd
            self.stream = original_fdopen(fd, mode)

        def fileno(self):
            return self.stream.fileno()

        def read(self):
            raise primary

        def close(self):
            self.stream.close()
            raise OSError("secondary record stream close failed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(api.os, "fdopen", ReadFailure)
            with pytest.raises(OSError) as caught:
                api._read_owned_record(parent, Path(FINDING).name)
        assert caught.value is primary and "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in primary.__notes__
        with pytest.raises(OSError):
            os.fstat(descriptor)
    finally:
        os.close(parent)


@pytest.mark.parametrize("close_fails", [False, True])
def test_v4_record_fdopen_error_closes_raw_fd_without_replacing_primary(publication_root, monkeypatch, close_fails):
    api = domain()
    parent = publication_fs.open_directory(publication_root / "findings")
    original_close = os.close
    primary = OSError("record fdopen failed")
    observed = None

    def fail_fdopen(descriptor, mode):
        nonlocal observed
        observed = descriptor
        raise primary

    def close_then_fail(descriptor):
        original_close(descriptor)
        if close_fails and descriptor == observed:
            raise OSError("secondary raw record close failed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(api.os, "fdopen", fail_fdopen)
            patch.setattr(api.os, "close", close_then_fail)
            with pytest.raises(OSError) as caught:
                api._read_owned_record(parent, Path(FINDING).name)
        assert caught.value is primary
        if close_fails:
            assert "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in primary.__notes__
        with pytest.raises(OSError):
            os.fstat(observed)
    finally:
        original_close(parent)


def test_v4_record_capture_is_readonly_and_rechecks_late_initial_replacement(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        path = root / ".transactions" / (document["id"] + ".json")
        original_read = api._read_owned_record
        changed = False

        def read_then_replace(parent, name):
            nonlocal changed
            raw, pin = original_read(parent, name)
            if not changed:
                changed = True
                path.rename(root / "saved-initial")
                path.write_bytes(raw)
            return raw, pin

        monkeypatch.setattr(api, "_read_owned_record", read_then_replace)
        with pytest.raises(OSError):
            api._capture_owned_journal(root, path)
        assert changed and path.read_bytes() == (root / "saved-initial").read_bytes()
        assert path.stat().st_ino != (root / "saved-initial").stat().st_ino
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("attack", ["none", "missing-pin", "extra-authority", "numeric-path"])
def test_v4_frame_writer_refuses_malformed_snapshot_before_reads(publication_root, monkeypatch, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        snapshot = api._capture_owned_journal(root, root / ".transactions" / (document["id"] + ".json"))
        if attack == "none":
            snapshot = None
        elif attack == "missing-pin":
            snapshot.pop("initial")
        elif attack == "extra-authority":
            snapshot["approved"] = True
        else:
            snapshot["operation_path"] = 4
        after = json.loads(journal_raw(document))
        after["state"] = "APPLYING"
        monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("malformed snapshot read filesystem"))
        with pytest.raises(OSError):
            api._append_owned_frame(root, snapshot, after)


def test_v4_record_capture_positive_path_never_writes_or_syncs(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        path = root / ".transactions" / (document["id"] + ".json")
        with monkeypatch.context() as patch:
            for name in ("write", "mkdir", "unlink", "rmdir", "rename", "chmod", "fsync"):
                patch.setattr(api.os, name, lambda *a, **k: pytest.fail("journal capture attempted mutation"))
            captured = api._capture_owned_journal(root, path)
        assert captured["document"] == document and captured["sequence"] == 0


def layout_case(root, mode="create"):
    api = domain()
    directory = root / "proof-maintenance"
    if mode == "existing":
        directory.mkdir()
        (directory / "legacy.json").write_bytes(b"unrelated historical event")
    with original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before=identity(directory) if mode == "existing" else "absent",
    ) as prepared:
        payloads = artifacts(prepared)
        document = api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        active = root / ".transactions" / (document["id"] + ".json")
        info = active.stat()
        initial = ([info.st_dev, info.st_ino], hashlib.sha256(active.read_bytes()).hexdigest())
    return document, initial


@pytest.mark.parametrize("direction", ["forward", "abort"])
@pytest.mark.parametrize("unknown_child", [False, True])
def test_v4_layout_same_private_position_requires_namespace_check_for_both_intent_directions(publication_root, direction, unknown_child):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        document["state"] = "APPLYING" if direction == "forward" else "ABORTING"
        if direction == "abort":
            document["directory"]["progress"] = "APPLIED"
        document["intent"] = {
            "member": "directory", "direction": direction,
            "before": {"canonical": None, "private": document["directory"]["candidate"]},
            "after": {"canonical": document["directory"]["candidate"], "private": None},
        }
        if direction == "abort":
            document["intent"]["before"], document["intent"]["after"] = document["intent"]["after"], document["intent"]["before"]
        if unknown_child:
            (private / "directory" / "unknown").write_bytes(b"never delete")
            with pytest.raises(OSError):
                api._inspect_owned_layout(root, document, initial=initial)
            assert (private / "directory" / "unknown").read_bytes() == b"never delete"
        else:
            assert api._inspect_owned_layout(root, document, initial=initial) == ("before" if direction == "forward" else "after")
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


def layout_pin(path):
    info = path.stat()
    return [info.st_dev, info.st_ino], hashlib.sha256(path.read_bytes()).hexdigest()


def layout_role(document, role):
    return document["directory"] if role == "directory" else document["members"][0 if role == "event" else 1]


def layout_start_intent(document, role, direction):
    member = layout_role(document, role)
    original = member["original"] if role == "finding" else None
    before = {"canonical": original, "private": member["candidate"]}
    after = {"canonical": member["candidate"], "private": original}
    document["intent"] = {"member": role, "direction": direction,
                          "before": before if direction == "forward" else after,
                          "after": after if direction == "forward" else before}


def layout_fixture_move(root, document, role, direction="forward"):
    private = root / ".publication-retained" / document["id"]
    canonical = root / ("proof-maintenance" if role == "directory" else layout_role(document, role)["path"])
    source = private / role
    left = publication_fs.open_directory(source.parent)
    right = publication_fs.open_directory(canonical.parent)
    try:
        if role == "finding":
            publication_fs.exchange(left, source.name, right, canonical.name)
        elif direction == "forward":
            publication_fs.move_noreplace(left, source.name, right, canonical.name)
        else:
            publication_fs.move_noreplace(right, canonical.name, left, source.name)
    finally:
        os.close(right)
        os.close(left)


def layout_roles(mode):
    return ["directory", "event", "finding"] if mode == "create" else ["event", "finding"]


def layout_apply_prefix(root, document, count):
    document["state"] = "APPLYING"
    for role in layout_roles(document["directory"]["mode"])[:count]:
        layout_fixture_move(root, document, role)
        layout_role(document, role)["progress"] = "APPLIED"


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_layout_checks_every_forward_intent_position_and_committed_layout_without_writes(publication_root, mode, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root, mode)
        expected_identity = document["directory"]["candidate" if mode == "create" else "before"]

        def check(wanted):
            with monkeypatch.context() as patch:
                for name in ("mkdir", "unlink", "rmdir", "rename", "chmod", "fsync", "write"):
                    patch.setattr(api.os, name, lambda *a, **k: pytest.fail("physical inspector mutated storage"))
                patch.setattr(api.fs, "move_noreplace", lambda *a: pytest.fail("inspector moved a member"))
                patch.setattr(api.fs, "exchange", lambda *a: pytest.fail("inspector exchanged a member"))
                assert api._inspect_owned_layout(root, document, initial=initial) == wanted

        check(None)
        document["state"] = "APPLYING"
        for role in layout_roles(mode):
            layout_start_intent(document, role, "forward")
            check("before")
            layout_fixture_move(root, document, role)
            check("after")
            layout_role(document, role)["progress"] = "APPLIED"
            document["intent"] = None
            check(None)
        document["state"] = "VALIDATING"
        check(None)
        document["state"] = "COMMITTED"
        check(None)
        assert list(identity(root / "proof-maintenance")) == expected_identity
        assert (root / FINDING).read_bytes() == NEW_FINDING and (root / EVENT).exists()
        if mode == "existing":
            assert (root / "proof-maintenance/legacy.json").read_bytes() == b"unrelated historical event"


@pytest.mark.parametrize("mode,count", [("create", n) for n in range(4)] + [("existing", n) for n in range(3)])
def test_v4_layout_checks_reverse_intent_before_after_and_all_aborted_prefixes(publication_root, mode, count):
    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        document, initial = layout_case(root, mode)
        layout_apply_prefix(root, document, count)
        document["state"] = "ABORTING"
        assert api._inspect_owned_layout(root, document, initial=initial) is None
        for role in reversed(layout_roles(mode)[:count]):
            layout_start_intent(document, role, "abort")
            assert api._inspect_owned_layout(root, document, initial=initial) == "before"
            layout_fixture_move(root, document, role, "abort")
            assert api._inspect_owned_layout(root, document, initial=initial) == "after"
            layout_role(document, role)["progress"] = "RESTORED"
            document["intent"] = None
            assert api._inspect_owned_layout(root, document, initial=initial) is None
        document["state"] = "ABORTED"
        assert api._inspect_owned_layout(root, document, initial=initial) is None
        assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
        assert not (root / EVENT).exists()
        assert (root / "proof-maintenance").exists() is (mode == "existing")


@pytest.mark.parametrize("state,progress", [("PREPARED", "PREPARED"), ("ABORTING", "RESTORED"), ("ABORTED", "RESTORED")])
def test_v4_layout_no_intent_still_rechecks_private_candidate_namespace(publication_root, state, progress):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        document["state"] = state
        document["directory"]["progress"] = progress
        marker = private / "directory/unknown"
        marker.write_bytes(b"unowned after restore")
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        assert marker.read_bytes() == b"unowned after restore"
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("state", ["COMMITTED", "ABORTED"])
def test_v4_layout_retired_terminal_uses_same_initial_inode_in_retained_active_record(publication_root, state):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        if state == "COMMITTED":
            layout_apply_prefix(root, document, 3)
        else:
            document["directory"]["progress"] = "RESTORED"
        document["state"] = state
        private = root / ".publication-retained" / document["id"]
        active = root / ".transactions" / (document["id"] + ".json")
        active.rename(private / "active.json")
        (private / "manifest.json").write_bytes(journal_raw(document))
        records = {"active.json": layout_pin(private / "active.json"), "manifest.json": layout_pin(private / "manifest.json")}
        assert records["active.json"] == initial
        assert api._inspect_owned_layout(root, document, initial=initial, records=records) is None
        assert list((root / ".transactions").iterdir()) == []
        assert (private / "active.json").read_bytes()


@pytest.mark.parametrize("location", ["private", "canonical"])
@pytest.mark.parametrize("attack", ["replacement", "symlink", "file", "both-present", "both-absent"])
def test_v4_layout_unknown_directory_positions_never_guess_or_remove_objects(publication_root, location, attack, tmp_path):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        if location == "canonical":
            layout_apply_prefix(root, document, 1)
        target = (private / "directory") if location == "private" else root / "proof-maintenance"
        alternate = (root / "proof-maintenance") if location == "private" else private / "directory"
        saved = root / "saved-original-directory"
        original_identity = identity(target)
        if attack == "both-present":
            alternate.mkdir()
        else:
            target.rename(saved)
            if attack == "replacement":
                target.mkdir()
            elif attack == "symlink":
                outside = tmp_path / "outside-directory"
                outside.mkdir()
                (outside / "unowned").write_bytes(b"outside")
                target.symlink_to(outside, target_is_directory=True)
            elif attack == "file":
                target.write_bytes(b"unowned directory replacement")
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        assert identity(target if attack == "both-present" else saved) == original_identity
        if attack == "both-present":
            assert alternate.is_dir()
        elif attack == "symlink":
            assert target.is_symlink() and (outside / "unowned").read_bytes() == b"outside"
        elif attack == "file":
            assert target.read_bytes() == b"unowned directory replacement"


@pytest.mark.parametrize("role", ["event", "finding"])
@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("attack", ["bytes", "same-bytes-inode", "symlink", "missing", "duplicate-name"])
def test_v4_layout_exact_file_roles_require_both_positions_raw_bytes_and_inodes(publication_root, role, applied, attack, tmp_path):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        if applied:
            layout_apply_prefix(root, document, 2 if role == "event" else 3)
        target = root / layout_role(document, role)["path"] if applied else private / role
        original_bytes, original_inode = target.read_bytes(), target.stat().st_ino
        marker = root / "saved-file"
        if attack == "bytes":
            target.write_bytes(b"unowned changed bytes")
        elif attack == "duplicate-name":
            if role == "event" and not applied:
                layout_apply_prefix(root, document, 1)
            other = private / role if applied else root / layout_role(document, role)["path"]
            if other.exists():
                other.rename(root / "saved-other-position")
            os.link(target, other)
        else:
            target.rename(marker)
            if attack == "same-bytes-inode":
                target.write_bytes(original_bytes)
            elif attack == "symlink":
                outside = tmp_path / "outside-file"
                outside.write_bytes(original_bytes)
                target.symlink_to(outside)
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        if attack in {"same-bytes-inode", "symlink", "missing"}:
            assert marker.stat().st_ino == original_inode and marker.read_bytes() == original_bytes
        elif attack == "bytes":
            assert target.read_bytes() == b"unowned changed bytes"
        else:
            assert other.exists()


@pytest.mark.parametrize("name", ["root", "findings", "active", "retained", "slots", "capability", "file_capability", "directory_capability"])
def test_v4_layout_rejects_replaced_named_parent_or_storage_without_scanning_siblings(publication_root, name):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        target = {"root": root, "findings": root / "findings", "active": root / ".transactions",
                  "retained": root / ".publication-retained", "slots": private, "capability": private / "capability",
                  "file_capability": private / "capability/files", "directory_capability": private / "capability/directories"}[name]
        saved = root.parent / ("saved-" + name)
        original = identity(target)
        target.rename(saved)
        target.mkdir()
        (target / "unknown").write_bytes(b"never claim replacement")
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        assert identity(saved) == original and (target / "unknown").read_bytes() == b"never claim replacement"


@pytest.mark.parametrize("applied", [False, True])
def test_v4_layout_existing_directory_reads_only_declared_event_not_legacy_namespace(publication_root, applied, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root, "existing")
        if applied:
            layout_apply_prefix(root, document, 2)
            document["state"] = "COMMITTED"
        directory_identity = tuple(document["directory"]["before"])
        original_listdir = os.listdir

        def never_list_existing(path):
            if isinstance(path, int):
                info = os.fstat(path)
                assert (info.st_dev, info.st_ino) != directory_identity, "legacy event namespace enumerated"
            return original_listdir(path)

        monkeypatch.setattr(api.os, "listdir", never_list_existing)
        assert api._inspect_owned_layout(root, document, initial=initial) is None
        assert (root / "proof-maintenance/legacy.json").read_bytes() == b"unrelated historical event"


@pytest.mark.parametrize("attack", ["unknown-slot", "unknown-active", "unknown-capability", "source-frame", "initial-inode", "initial-bytes"])
def test_v4_layout_metadata_namespace_and_exact_record_pins_are_not_filename_authority(publication_root, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        active = root / ".transactions" / (document["id"] + ".json")
        if attack == "initial-inode":
            raw = active.read_bytes()
            active.rename(root / "saved-initial")
            active.write_bytes(raw)
            marker = active
        elif attack == "initial-bytes":
            marker = active
            marker.write_bytes(b"unowned initial bytes")
        else:
            marker = {"unknown-slot": private / "unknown", "unknown-active": root / ".transactions/unknown.json",
                      "unknown-capability": private / "capability/unknown", "source-frame": private / "state-00000001.json"}[attack]
            marker.write_bytes(b"unowned record")
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        assert marker.is_file() and marker.read_bytes()
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("attack", ["none", "bytes", "same-bytes-inode", "gap", "unknown-name", "alias-initial", "cross-device", "float-inode"])
def test_v4_layout_private_metadata_records_require_exact_caller_authenticated_pins(publication_root, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        previous_document = json.loads(journal_raw(document))
        document["state"] = "APPLYING"
        frame = {"version": 4, "sequence": 1, "previous": initial[1], "operation": document}
        raw = journal_raw(frame)
        api._decode_frame(raw, sequence=1, previous=initial[1], before=previous_document)
        private = root / ".publication-retained" / document["id"]
        path = private / "state-00000001.json"
        path.write_bytes(raw)
        records = {path.name: layout_pin(path)}
        if attack == "bytes":
            path.write_bytes(b"unowned record bytes")
        elif attack == "same-bytes-inode":
            path.rename(root / "saved-frame")
            path.write_bytes(raw)
        elif attack == "gap":
            path.rename(private / "state-00000002.json")
            records = {"state-00000002.json": records[path.name]}
        elif attack == "unknown-name":
            records = {"other.json": records[path.name]}
        elif attack == "alias-initial":
            records[path.name] = initial
        elif attack == "cross-device":
            records[path.name][0][0] += 1
        elif attack == "float-inode":
            records[path.name][0][1] = float(records[path.name][0][1])
        if attack == "none":
            assert api._inspect_owned_layout(root, document, initial=initial, records=records) is None
        else:
            with pytest.raises(OSError):
                api._inspect_owned_layout(root, document, initial=initial, records=records)
        assert (root / FINDING).read_bytes() == OLD_FINDING and not (root / "proof-maintenance").exists()


def test_v4_layout_record_pin_cannot_alias_a_payload_inode_even_with_matching_raw_hash(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        record = private / "state-00000001.json"
        os.link(private / "event", record)
        records = {record.name: layout_pin(record)}
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial, records=records)
        assert record.stat().st_ino == (private / "event").stat().st_ino
        assert record.read_bytes() == (private / "event").read_bytes()


@pytest.mark.parametrize("attack", ["source-bytes", "source-inode", "directory-namespace", "parent-inode"])
def test_v4_layout_late_read_races_are_rechecked_without_mutation(publication_root, monkeypatch, attack):
    from harness import publication_journal

    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        private = root / ".publication-retained" / document["id"]
        observe = publication_journal._observe
        changed = False
        marker = None

        def read_then_change(parent, name):
            nonlocal changed, marker
            result = observe(parent, name)
            if name == "finding" and not changed:
                changed = True
                if attack == "source-bytes":
                    marker = root / FINDING
                    marker.write_bytes(b"late external edit")
                elif attack == "source-inode":
                    marker = root / "saved-late-finding"
                    (root / FINDING).rename(marker)
                    (root / FINDING).write_bytes(OLD_FINDING)
                elif attack == "directory-namespace":
                    marker = private / "directory/unknown"
                    marker.write_bytes(b"late child")
                else:
                    marker = root / "saved-findings-parent"
                    (root / "findings").rename(marker)
                    (root / "findings").mkdir()
                    (root / FINDING).write_bytes(OLD_FINDING)
            return result

        monkeypatch.setattr(publication_journal, "_observe", read_then_change)
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)
        assert changed and marker.exists()
        assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("mode", ["create", "existing"])
@pytest.mark.parametrize("applied", [False, True])
def test_v4_layout_no_intent_does_not_reinterpret_progress_from_actual_position(publication_root, mode, applied):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root, mode)
        if applied:
            layout_apply_prefix(root, document, len(layout_roles(mode)))
            journal_progress(document, ["PREPARED"] * len(layout_roles(mode)))
        else:
            document["state"] = "APPLYING"
            journal_progress(document, ["APPLIED"] * len(layout_roles(mode)))
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)


@pytest.mark.parametrize("initial", [None, [], (None, "a" * 64), ([17, True], "a" * 64), ([17, 1], "A" * 64)])
def test_v4_layout_rejects_invalid_initial_pin_before_filesystem_reads(publication_root, initial, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, _ = layout_case(root)
        monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("invalid initial pin opened filesystem"))
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial)


@pytest.mark.parametrize("records", [[], {1: None}, {"other": None}, {"manifest.json": None},
                                    {"state-00000000.json": None}, {"state-00000002.json": None},
                                    {"state-00000001.json": ([17, 1.0], "a" * 64)}])
def test_v4_layout_rejects_unknown_or_unpinned_record_roles_before_reads(publication_root, records, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("invalid record declaration opened filesystem"))
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial, records=records)


def test_v4_layout_requires_continuous_caller_lock_and_exact_root_before_reads(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
    monkeypatch.setattr(api.fs, "open_directory", lambda *a: pytest.fail("unadmitted root opened"))
    with pytest.raises(OSError, match="publication lock required"):
        api._inspect_owned_layout(root, document, initial=initial)
    with telemetry_lock(root), pytest.raises(OSError):
        document["root_path"] = str(root.parent / "different/.harness")
        api._inspect_owned_layout(root, document, initial=initial)


@pytest.mark.parametrize("conflict", [False, True])
def test_v4_layout_closes_all_own_descriptors_on_success_and_refusal(publication_root, monkeypatch, conflict):
    api = domain()
    root = publication_root
    opened = set()
    original_open = os.open
    with telemetry_lock(root):
        document, initial = layout_case(root)
        if conflict:
            (root / ".publication-retained" / document["id"] / "directory/unknown").write_bytes(b"retain me")

        def open_recorded(*args, **kwargs):
            descriptor = original_open(*args, **kwargs)
            opened.add(descriptor)
            return descriptor

        with monkeypatch.context() as patch:
            patch.setattr(api.os, "open", open_recorded)
            if conflict:
                with pytest.raises(OSError):
                    api._inspect_owned_layout(root, document, initial=initial)
            else:
                assert api._inspect_owned_layout(root, document, initial=initial) is None
        assert opened
        for descriptor in opened:
            with pytest.raises(OSError, match="Bad file descriptor"):
                os.fstat(descriptor)


@pytest.mark.parametrize("conflict", [False, True])
def test_v4_layout_named_root_close_error_does_not_replace_existing_identity_refusal(publication_root, monkeypatch, conflict, tmp_path):
    api = domain()
    root = publication_root
    outside = tmp_path / "other-root"
    outside.mkdir()
    original_open = api.fs.open_directory
    original_close = os.close
    target = None
    calls = 0
    with telemetry_lock(root):
        document, initial = layout_case(root)

        def open_root(path):
            nonlocal calls, target
            calls += 1
            descriptor = original_open(outside if conflict and calls == 2 else path)
            if calls == 2:
                target = descriptor
            return descriptor

        def close_then_fail(descriptor):
            original_close(descriptor)
            if descriptor == target:
                raise OSError("secondary named root close failed")

        with monkeypatch.context() as patch:
            patch.setattr(api.fs, "open_directory", open_root)
            patch.setattr(api.os, "close", close_then_fail)
            with pytest.raises(OSError) as caught:
                api._inspect_owned_layout(root, document, initial=initial)
        if conflict:
            assert str(caught.value).startswith("TRANSACTION_RECOVERY_BLOCKED")
            assert "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in caught.value.__notes__
        else:
            assert str(caught.value) == "secondary named root close failed"
        with pytest.raises(OSError):
            os.fstat(target)
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_layout_retired_initial_without_terminal_manifest_remains_blocked(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        document, initial = layout_case(root)
        document["state"] = "ABORTED"
        private = root / ".publication-retained" / document["id"]
        active = root / ".transactions" / (document["id"] + ".json")
        active.rename(private / "active.json")
        records = {"active.json": layout_pin(private / "active.json")}
        with pytest.raises(OSError):
            api._inspect_owned_layout(root, document, initial=initial, records=records)
        assert (private / "active.json").read_bytes() and not (private / "manifest.json").exists()
        assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_initial_journal_is_durable_before_any_canonical_change(publication_root, mode):
    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    if mode == "existing":
        directory.mkdir()
        (directory / "legacy.json").write_bytes(b"preserved legacy")
    before = identity(directory) if mode == "existing" else "absent"
    old_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before=before,
    ) as prepared:
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        active = root / ".transactions" / (publication_id + ".json")
        assert active.is_file(), "complete initial journal not published"
        document = api._decode_initial_manifest(active.read_bytes())
        private = root / ".publication-retained" / publication_id
        assert document["id"] == publication_id and document["maintenance_operation_id"] == OPERATION
        assert document["directory"]["mode"] == mode
        expected_identity = list(identity(private / "directory") if mode == "create" else before)
        assert document["directory"]["candidate" if mode == "create" else "before"] == expected_identity
        assert [member["path"] for member in document["members"]] == [EVENT, FINDING]
        for member, payload in zip(document["members"], payloads, strict=True):
            path = private / member["slot"]
            info = path.stat()
            assert path.read_bytes() == payload.content
            assert member["candidate"] == [info.st_dev, info.st_ino]
            assert member["after"] == hashlib.sha256(payload.content).hexdigest()
        assert document["members"][1]["original"] == [root.stat().st_dev, old_inode]
        assert (root / FINDING).read_bytes() == OLD_FINDING and (root / FINDING).stat().st_ino == old_inode
        assert not (root / EVENT).exists()
        if mode == "create":
            assert not directory.exists() and list((private / "directory").iterdir()) == []
        else:
            assert identity(directory) == before and (directory / "legacy.json").read_bytes() == b"preserved legacy"
    assert active.is_file(), "context exit must not auto-abort or retire pending journal"
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_initial_returned_metadata_cannot_mutate_live_candidate_binding(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        payloads = artifacts(prepared)
        document = api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        active = root / ".transactions" / (prepared.publication_id + ".json")
        raw = active.read_bytes()
        document["members"][0]["candidate"][1] = -1
        document["members"][1]["original"][1] = -1
        prepared._check()
        assert active.read_bytes() == raw
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_initial_payload_sync_error_preserves_primary_over_close_failure(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    original_fdopen = os.fdopen
    original_fsync = os.fsync
    primary = OSError("candidate sync failed")
    closed = []

    class FailingClose:
        def __init__(self, descriptor, mode):
            self.stream = original_fdopen(descriptor, mode)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def write(self, data):
            return self.stream.write(data)

        def flush(self):
            self.stream.flush()

        def fileno(self):
            return self.stream.fileno()

        def close(self):
            closed.append(self.stream.fileno())
            self.stream.close()
            raise OSError("secondary candidate close failed")

    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError) as caught,
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        slots = root / ".publication-retained" / prepared.publication_id

        def fail_regular_file_sync(descriptor):
            if stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise primary
            return original_fsync(descriptor)

        with monkeypatch.context() as patch:
            patch.setattr(api.os, "fdopen", lambda fd, mode: FailingClose(fd, mode) if mode == "wb" else original_fdopen(fd, mode))
            patch.setattr(api.os, "fsync", fail_regular_file_sync)
            api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert caught.value is primary
    assert "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in primary.__notes__
    assert len(closed) == 1 and (slots / "event").exists()
    assert list((root / ".transactions").iterdir()) == [] and not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("attack", ["list", "extra", "reversed", "wrong-event", "wrong-finding", "nested-finding",
                                    "bytearray", "bad-replace", "missing-source", "extra-source", "event-before", "bad-before-type"])
def test_v4_initial_rejects_invalid_write_sets_before_staging(publication_root, attack):
    api = domain()
    root = publication_root
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        payloads = artifacts(prepared)
        sources = {EVENT: None, FINDING: OLD_FINDING}
        private = root / ".publication-retained" / prepared.publication_id
        if attack == "list":
            payloads = list(payloads)
        elif attack == "extra":
            payloads += (StagedArtifact("findings/FND-002.yaml", b"unowned"),)
        elif attack == "reversed":
            payloads = tuple(reversed(payloads))
        elif attack in {"wrong-event", "wrong-finding", "nested-finding"}:
            index = 0 if attack == "wrong-event" else 1
            path = {"wrong-event": "proof-maintenance/" + "9" * 32 + ".json",
                    "wrong-finding": "other/FND-001.yaml", "nested-finding": "findings/nested/FND-001.yaml"}[attack]
            changed = list(payloads)
            changed[index] = StagedArtifact(path, changed[index].content)
            payloads = tuple(changed)
            sources = {payloads[0].relative_path: None, payloads[1].relative_path: OLD_FINDING}
        elif attack == "bytearray":
            payloads = (StagedArtifact(EVENT, bytearray(b"event")), payloads[1])
        elif attack == "bad-replace":
            payloads = (StagedArtifact(EVENT, b"event", replace=1), payloads[1])
        elif attack == "missing-source":
            sources.pop(FINDING)
        elif attack == "extra-source":
            sources["findings/FND-002.yaml"] = b"unowned"
        elif attack == "event-before":
            sources[EVENT] = b"old event"
        else:
            sources[FINDING] = "not raw bytes"
        with pytest.raises(OSError):
            api._prepare_initial_journal(prepared, payloads, expected_sources=sources, expected_finding_identity=(original_source.device, original_source.inode))
        assert not (private / "event").exists() and not (private / "finding").exists()
        assert list((root / ".transactions").iterdir()) == []
    assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_initial_handle_is_one_use_and_retains_registered_journal(publication_root, mode):
    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    if mode == "existing":
        directory.mkdir()
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before=identity(directory) if mode == "existing" else "absent",
    ) as prepared:
        payloads = artifacts(prepared)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        active = root / ".transactions" / (prepared.publication_id + ".json")
        before = active.read_bytes(), active.stat().st_ino
        with pytest.raises(OSError):
            api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        assert (active.read_bytes(), active.stat().st_ino) == before
    with (telemetry_lock(root), pytest.raises(OSError, match="TRANSACTION_RECOVERY_"),
          api.prepare_owned_directory(root, maintenance_operation_id="9" * 32, directory_before="absent")):
        pytest.fail("pending v4 was ignored")
    assert (active.read_bytes(), active.stat().st_ino) == before
    assert not (root / EVENT).exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("attack", ["bytes", "event-appeared", "event-symlink", "missing-finding"])
def test_v4_initial_refuses_changed_originals_before_payload_creation(publication_root, attack, tmp_path):
    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    directory.mkdir()
    expected = identity(directory)
    with telemetry_lock(root), original_finding_source(root) as original_source:
        if attack == "bytes":
            (root / FINDING).write_bytes(b"changed original")
        elif attack == "missing-finding":
            (root / FINDING).rename(root / "original-finding")
        elif attack == "event-appeared":
            (root / EVENT).write_bytes(b"unknown event")
        elif attack == "event-symlink":
            outside = tmp_path / "outside-event"
            outside.write_bytes(b"unknown outside")
            (root / EVENT).symlink_to(outside)
        with pytest.raises(OSError), api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before=expected,
        ) as prepared:
            payloads = artifacts(prepared)
            private = root / ".publication-retained" / prepared.publication_id
            api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert not (private / "event").exists() and not (private / "finding").exists()
    assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("attack", ["source-inode", "source-bytes", "candidate-inode", "candidate-bytes", "unknown-candidate-child"])
def test_v4_initial_staging_races_preserve_all_objects_and_never_register(publication_root, monkeypatch, attack):
    api = domain()
    root = publication_root
    original_writer = api._write_private_payload
    private = marker = None
    old_inode = (root / FINDING).stat().st_ino
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError), api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared):
        payloads = artifacts(prepared)
        private = root / ".publication-retained" / prepared.publication_id

        def write_then_change(handle, name, content):
            nonlocal marker
            result = original_writer(handle, name, content)
            if name == "event":
                if attack in {"source-inode", "candidate-inode"}:
                    target = root / FINDING if attack == "source-inode" else private / "event"
                    replacement = root / "synthetic-replacement"
                    replacement.write_bytes(target.read_bytes())
                    target.rename(root / "synthetic-displaced")
                    replacement.rename(target)
                    marker = root / "synthetic-displaced"
                elif attack == "source-bytes":
                    marker = root / FINDING
                    marker.write_bytes(b"outside source write")
                elif attack == "candidate-bytes":
                    marker = private / "event"
                    marker.write_bytes(b"outside candidate write")
                else:
                    marker = private / "directory" / "unknown"
                    marker.write_bytes(b"unowned child")
            return result

        monkeypatch.setattr(api, "_write_private_payload", write_then_change)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert marker.is_file() and marker.read_bytes()
    assert (private / "event").is_file() and not (private / "finding").exists()
    assert list((root / ".transactions").iterdir()) == [] and not (root / "proof-maintenance").exists()
    if attack not in {"source-inode", "source-bytes"}:
        assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("phase", ["before-rename", "after-rename"])
def test_v4_initial_registration_error_retains_exact_phase_and_consumes_handle(publication_root, monkeypatch, phase):
    api = domain()
    root = publication_root
    original_move = api.fs.move_noreplace
    primary = OSError("initial registration interrupted")
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError) as caught,
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        private = root / ".publication-retained" / publication_id

        def interrupted(source, name, destination, target):
            if target == publication_id + ".json":
                if phase == "after-rename":
                    original_move(source, name, destination, target)
                raise primary
            return original_move(source, name, destination, target)

        monkeypatch.setattr(api.fs, "move_noreplace", interrupted)
        try:
            api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        except OSError:
            assert prepared._consumed is True
            raise
    assert caught.value is primary
    active = root / ".transactions" / (publication_id + ".json")
    assert active.exists() is (phase == "after-rename")
    temporary = list(private.glob(".initial-*.tmp"))
    assert len(temporary) == (1 if phase == "before-rename" else 0)
    raw = (temporary[0] if temporary else active).read_bytes()
    assert api._decode_initial_manifest(raw)["state"] == "PREPARED"
    assert (private / "event").read_bytes() == payloads[0].content
    assert (private / "finding").read_bytes() == NEW_FINDING
    assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


def test_v4_initial_sync_order_covers_candidates_and_parents_before_registration(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    original_fsync = os.fsync
    original_move = api.fs.move_noreplace
    history = []
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        private = root / ".publication-retained" / publication_id
        parent_ids = {name: (os.fstat(fd).st_dev, os.fstat(fd).st_ino) for name, fd in prepared._fds.items()}

        def sync(descriptor):
            info = os.fstat(descriptor)
            history.append(("sync", (info.st_dev, info.st_ino)))
            return original_fsync(descriptor)

        def move(source, name, destination, target):
            history.append(("move", name, target))
            assert target == publication_id + ".json", "canonical member published before this increment supports it"
            before = list(history)
            for slot in ("event", "finding", name):
                info = (private / slot).stat()
                assert ("sync", (info.st_dev, info.st_ino)) in before
            assert ("sync", parent_ids["slots"]) in before
            return original_move(source, name, destination, target)

        monkeypatch.setattr(api.os, "fsync", sync)
        monkeypatch.setattr(api.fs, "move_noreplace", move)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        last_move = next(index for index, entry in enumerate(history) if entry[0] == "move")
        assert sum(entry[0] == "move" for entry in history) == 1
        for name in ("slots", "active", "root"):
            assert ("sync", parent_ids[name]) in history[last_move + 1:]


def test_v4_initial_forked_child_cannot_consume_parent_handle(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root), original_finding_source(root) as original_source, api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        payloads = artifacts(prepared)
        child = os.fork()
        if child == 0:
            exit_code = 84
            try:
                try:
                    api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
                except OSError:
                    exit_code = 83
                else:
                    exit_code = 0
            finally:
                os._exit(exit_code)
        _, status = os.waitpid(child, 0)
        assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 83, "inherited thread lock must not authorize child apply"
        assert list((root / ".transactions").iterdir()) == []
        assert prepared.mode == "create" and prepared._consumed is False
    assert (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("close_fails", [False, True])
def test_v4_initial_fdopen_failure_closes_exclusive_candidate_fd(publication_root, monkeypatch, close_fails):
    api = domain()
    root = publication_root
    original_fdopen = os.fdopen
    failure = OSError("cannot open candidate stream")
    original_close = os.close
    candidate_fd = None
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError) as caught,
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        private = root / ".publication-retained" / prepared.publication_id

        def fail_write_stream(descriptor, mode):
            nonlocal candidate_fd
            if mode == "wb":
                candidate_fd = descriptor
                raise failure
            return original_fdopen(descriptor, mode)

        def close_then_fail(descriptor):
            original_close(descriptor)
            if close_fails and descriptor == candidate_fd:
                raise OSError("secondary candidate fd close failed")

        monkeypatch.setattr(api.os, "fdopen", fail_write_stream)
        monkeypatch.setattr(api.os, "close", close_then_fail)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert caught.value is failure
    if close_fails:
        assert "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in failure.__notes__
    try:
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(candidate_fd)
    finally:
        # Test-only close if assertion exposes leaked candidate fd.
        try:
            os.close(candidate_fd)
        except OSError:
            pass
    assert (private / "event").read_bytes() == b""
    assert list((root / ".transactions").iterdir()) == [] and not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("point", ["event", "finding", "initial", "slots-after-register", "active-after-register", "root-after-register"])
def test_v4_initial_fsync_failure_never_claims_committed_and_preserves_candidates(publication_root, monkeypatch, point):
    api = domain()
    root = publication_root
    original_write = api._write_private_payload
    original_fsync = os.fsync
    primary = OSError("initial durable boundary failed: " + point)
    writing = None
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError) as caught,
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        private = root / ".publication-retained" / publication_id
        identities = {name: os.fstat(fd).st_ino for name, fd in prepared._fds.items()}

        def write(handle, name, content):
            nonlocal writing
            writing = "initial" if name.startswith(".initial-") else name
            return original_write(handle, name, content)

        def sync(descriptor):
            info = os.fstat(descriptor)
            if stat.S_ISREG(info.st_mode) and writing == point:
                raise primary
            if (prepared._initial is not None and point.endswith("-after-register")
                    and info.st_ino == identities[point.removesuffix("-after-register")]):
                raise primary
            return original_fsync(descriptor)

        monkeypatch.setattr(api, "_write_private_payload", write)
        monkeypatch.setattr(api.os, "fsync", sync)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert caught.value is primary
    active = root / ".transactions" / (publication_id + ".json")
    assert active.exists() is point.endswith("-after-register")
    if active.exists():
        assert api._decode_initial_manifest(active.read_bytes())["state"] == "PREPARED"
    assert (private / "event").exists()
    assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("attack", ["same-bytes-replacement", "bytes-changed", "unknown-active"])
def test_v4_initial_rechecks_registered_raw_identity_and_active_namespace(publication_root, monkeypatch, attack):
    api = domain()
    root = publication_root
    original_sync = api.fs.sync_directory
    changed = False
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        active = root / ".transactions" / (publication_id + ".json")
        displaced = root / "synthetic-displaced-journal"

        def sync_then_replace(descriptor):
            nonlocal changed
            original_sync(descriptor)
            if prepared._initial is not None and not changed:
                changed = True
                if attack == "same-bytes-replacement":
                    replacement = root / "synthetic-replacement-journal"
                    replacement.write_bytes(active.read_bytes())
                    active.rename(displaced)
                    replacement.rename(active)
                elif attack == "bytes-changed":
                    active.write_bytes(b"unknown journal bytes")
                else:
                    (root / ".transactions/unknown.json").write_bytes(b"unknown operation")

        monkeypatch.setattr(api.fs, "sync_directory", sync_then_replace)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert changed and active.is_file()
    if attack == "same-bytes-replacement":
        assert active.stat().st_ino != displaced.stat().st_ino and active.read_bytes() == displaced.read_bytes()
    elif attack == "bytes-changed":
        assert active.read_bytes() == b"unknown journal bytes"
    else:
        assert (root / ".transactions/unknown.json").read_bytes() == b"unknown operation"
    assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("point", ["event", "finding", "initial", "before-rename", "after-rename", "active-sync", "registered"])
def test_v4_initial_sigkill_keeps_canonical_unchanged_and_records_exact_known_stage(publication_root, point):
    import signal
    import subprocess
    import sys

    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    program = r'''
import json, os, signal, sys
from pathlib import Path
from harness import publication_owned_directory as api
from harness.telemetry_lock import telemetry_lock
from harness.source_access import read_regular_snapshot_beneath
from harness.transaction import StagedArtifact
root, point = Path(sys.argv[1]), sys.argv[2]
def kill():
    os.kill(os.getpid(), signal.SIGKILL)
with telemetry_lock(root):
    original_source = read_regular_snapshot_beneath(root / "findings/FND-001.yaml", root, max_bytes=1024 * 1024)
    assert original_source.content == b"id: FND-001\nstatus: CLOSED\n"
    with api.prepare_owned_directory(root, maintenance_operation_id="7" * 32, directory_before="absent") as prepared:
        event = "proof-maintenance/" + "7" * 32 + ".json"
        finding = "findings/FND-001.yaml"
        payloads = (StagedArtifact(event, b'{"synthetic":true}'), StagedArtifact(finding, b"new synthetic Finding"))
        write, move, sync = api._write_private_payload, api.fs.move_noreplace, api.fs.sync_directory
        def interrupted_write(handle, name, content):
            result = write(handle, name, content)
            if point == name or (point == "initial" and name.startswith(".initial-")):
                kill()
            return result
        def interrupted_move(source, name, destination, target):
            if target == prepared._publication_id + ".json" and point == "before-rename":
                kill()
            result = move(source, name, destination, target)
            if target == prepared._publication_id + ".json" and point == "after-rename":
                kill()
            return result
        def interrupted_sync(descriptor):
            result = sync(descriptor)
            if prepared._initial is not None and descriptor == prepared._fds["active"] and point == "active-sync":
                kill()
            return result
        api._write_private_payload, api.fs.move_noreplace, api.fs.sync_directory = interrupted_write, interrupted_move, interrupted_sync
        api._prepare_initial_journal(prepared, payloads, expected_sources={event:None, finding:original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
        if point == "registered":
            kill()
raise RuntimeError("kill point not reached")
'''
    result = subprocess.run([sys.executable, "-B", "-c", program, str(root), point],
                            capture_output=True, text=True, check=False, timeout=25)
    assert result.returncode == -signal.SIGKILL and result.stderr == ""
    assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
    assert not (root / "proof-maintenance").exists()
    slots = list((root / ".publication-retained").iterdir())
    assert len(slots) == 1
    private = slots[0]
    assert list((private / "directory").iterdir()) == []
    assert (private / "event").read_bytes() == b'{"synthetic":true}'
    assert (private / "finding").exists() is (point != "event")
    journals = list((root / ".transactions").iterdir())
    registered = point in {"after-rename", "active-sync", "registered"}
    assert len(journals) == int(registered)
    raw = journals[0].read_bytes() if registered else None
    if raw is not None:
        document = api._decode_initial_manifest(raw)
        assert document["id"] == private.name and document["state"] == "PREPARED"
        for member in document["members"]:
            payload = private / member["slot"]
            info = payload.stat()
            assert member["candidate"] == [info.st_dev, info.st_ino]
            assert member["after"] == hashlib.sha256(payload.read_bytes()).hexdigest()
        with (telemetry_lock(root), pytest.raises(OSError, match="TRANSACTION_RECOVERY_"), api.prepare_owned_directory(
            root, maintenance_operation_id="9" * 32, directory_before="absent",
        )):
            pytest.fail("pending initial record was adopted or ignored")
        assert journals[0].read_bytes() == raw
    else:
        assert len(list(private.glob(".initial-*.tmp"))) == int(point in {"initial", "before-rename"})


def test_v4_initial_never_overwrites_journal_created_at_atomic_registration_boundary(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    original_move = api.fs.move_noreplace
    unknown_inode = None
    with (telemetry_lock(root), original_finding_source(root) as original_source, pytest.raises(FileExistsError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        payloads = artifacts(prepared)
        publication_id = prepared.publication_id
        active = root / ".transactions" / (publication_id + ".json")
        private = root / ".publication-retained" / publication_id

        def competing_creation(source, name, destination, target):
            nonlocal unknown_inode
            if target == publication_id + ".json":
                active.write_bytes(b"unowned concurrent journal")
                unknown_inode = active.stat().st_ino
            return original_move(source, name, destination, target)

        monkeypatch.setattr(api.fs, "move_noreplace", competing_creation)
        api._prepare_initial_journal(prepared, payloads, expected_sources={EVENT: None, FINDING: original_source.content}, expected_finding_identity=(original_source.device, original_source.inode))
    assert active.stat().st_ino == unknown_inode and active.read_bytes() == b"unowned concurrent journal"
    temporary = list(private.glob(".initial-*.tmp"))
    assert len(temporary) == 1 and api._decode_initial_manifest(temporary[0].read_bytes())["id"] == publication_id
    assert (private / "event").read_bytes() == payloads[0].content and (private / "finding").read_bytes() == NEW_FINDING
    assert not (root / "proof-maintenance").exists() and (root / FINDING).read_bytes() == OLD_FINDING


def journal_document(mode="create"):
    return {
        "version": 4, "kind": "publication_owned_directory", "purpose": "finding_proof_maintenance",
        "id": "8" * 32, "maintenance_operation_id": OPERATION,
        "root": [17, 101], "root_path": "/synthetic/.harness",
        "storage": {"active": [17, 102], "retained": [17, 103], "slots": [17, 104],
                    "capability": [17, 105], "file_capability": [17, 106], "directory_capability": [17, 107]},
        "parents": {"findings": [17, 108]},
        "directory": ({"path": "proof-maintenance", "mode": "create", "before": None,
                       "candidate": [17, 109], "slot": "directory", "progress": "PREPARED"}
                      if mode == "create" else {"path": "proof-maintenance", "mode": "existing", "before": [17, 109]}),
        "members": [
            {"path": EVENT, "parent": "directory", "slot": "event", "before": None, "after": "a" * 64,
             "original": None, "candidate": [17, 110], "progress": "PREPARED"},
            {"path": FINDING, "parent": "findings", "slot": "finding", "before": "b" * 64, "after": "c" * 64,
             "original": [17, 111], "candidate": [17, 112], "progress": "PREPARED"},
        ],
        "state": "PREPARED", "intent": None,
    }


def journal_raw(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_manifest_accepts_fixed_roles(mode):
    document = journal_document(mode)
    original = journal_raw(document)
    domain()._validate_manifest(document)
    assert journal_raw(document) == original


@pytest.mark.parametrize("attack", ["float-version", "bool-identity", "early-commit", "extra-member", "aliased-candidate"])
def test_v4_manifest_rejects_type_progress_and_role_attacks(attack):
    document = journal_document()
    if attack == "float-version":
        document["version"] = 4.0
    elif attack == "bool-identity":
        document["directory"]["candidate"] = [17, True]
    elif attack == "early-commit":
        document["state"] = "COMMITTED"
    elif attack == "extra-member":
        document["members"].append(dict(document["members"][0]))
    else:
        document["members"][0]["candidate"] = document["members"][1]["candidate"]
    with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        domain()._validate_manifest(document)


def journal_progress(document, values):
    objects = ([document["directory"]] if document["directory"]["mode"] == "create" else []) + document["members"]
    for member, value in zip(objects, values, strict=True):
        member["progress"] = value


def journal_intent(member, direction="forward"):
    before, after = {
        "directory": ({"canonical": None, "private": [17, 109]}, {"canonical": [17, 109], "private": None}),
        "event": ({"canonical": None, "private": [17, 110]}, {"canonical": [17, 110], "private": None}),
        "finding": ({"canonical": [17, 111], "private": [17, 112]}, {"canonical": [17, 112], "private": [17, 111]}),
    }[member]
    if direction == "abort":
        before, after = after, before
    return {"member": member, "direction": direction, "before": before, "after": after}


def journal_frame(before, after):
    return {"version": 4, "sequence": 1, "previous": hashlib.sha256(journal_raw(before)).hexdigest(), "operation": after}


@pytest.mark.parametrize("attack", ["pretty", "duplicate", "bom", "utf16", "text", "newline", "bad-utf8", "truncated"])
def test_v4_initial_codec_requires_unique_canonical_utf8_bytes(attack):
    document = journal_document()
    raw = journal_raw(document)
    raw = {
        "pretty": json.dumps(document, sort_keys=True, indent=2).encode(),
        "duplicate": b'{"version":4,' + raw[1:], "bom": b"\xef\xbb\xbf" + raw,
        "utf16": raw.decode().encode("utf-16"), "text": raw.decode(), "newline": raw + b"\n",
        "bad-utf8": b"\xff", "truncated": raw[:-1],
    }[attack]
    with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        domain()._decode_initial_manifest(raw)


@pytest.mark.parametrize("mode", ["create", "existing"])
def test_v4_initial_codec_is_detached_and_performs_no_io(mode, monkeypatch):
    api = domain()
    document = journal_document(mode)
    raw = journal_raw(document)
    with monkeypatch.context() as patch:
        for name in ("open", "stat", "listdir", "mkdir", "fsync"):
            patch.setattr(api.os, name, lambda *a, **k: pytest.fail("journal codec performed IO"))
        decoded = api._decode_initial_manifest(raw)
        assert decoded == document
        decoded["root"][1] = 999
        assert api._decode_initial_manifest(raw) == document


def test_v4_frame_accepts_begin_with_bound_previous_digest():
    before = journal_document()
    after = json.loads(journal_raw(before))
    after["state"] = "APPLYING"
    frame = journal_frame(before, after)
    assert domain()._decode_frame(journal_raw(frame), sequence=1, previous=frame["previous"], before=before) == frame


@pytest.mark.parametrize("attack", ["float-version", "float-sequence", "bool-sequence", "unknown-field",
                                    "immutable-path", "immutable-identity", "early-commit", "progress-without-intent"])
def test_v4_frame_rejects_header_rebinding_and_skipped_history(attack):
    before = journal_document()
    after = json.loads(journal_raw(before))
    after["state"] = "APPLYING"
    frame = journal_frame(before, after)
    if attack == "float-version":
        frame["version"] = 4.0
    elif attack == "float-sequence":
        frame["sequence"] = 1.0
    elif attack == "bool-sequence":
        frame["sequence"] = True
    elif attack == "unknown-field":
        frame["new_authority"] = True
    elif attack == "immutable-path":
        after["members"][1]["path"] = "findings/fnd-001.yaml"
    elif attack == "immutable-identity":
        after["root"][1] = 999
    elif attack == "early-commit":
        after["state"] = "COMMITTED"
        journal_progress(after, ["APPLIED"] * 3)
    else:
        after["directory"]["progress"] = "APPLIED"
    with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        domain()._decode_frame(journal_raw(frame), sequence=1, previous=frame["previous"], before=before)


def journal_set(document, path, value):
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


IDENTITY_PATHS = [
    ("root",), ("parents", "findings"), ("directory", "candidate"),
    ("members", 0, "candidate"), ("members", 1, "original"), ("members", 1, "candidate"),
    *(("storage", name) for name in ("active", "retained", "slots", "capability", "file_capability", "directory_capability")),
]


@pytest.mark.parametrize("path", IDENTITY_PATHS)
@pytest.mark.parametrize("identity_value", [None, [17], [17, 1, 2], [17, True], [17.0, 999], [17, 999.0], [17, 0], [-1, 999]])
def test_v4_manifest_rejects_invalid_identity_in_every_role(path, identity_value):
    document = journal_document()
    journal_set(document, path, identity_value)
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("path", IDENTITY_PATHS[1:])
@pytest.mark.parametrize("attack", ["alias-root", "different-device"])
def test_v4_manifest_rejects_aliases_and_cross_device_in_every_role(path, attack):
    document = journal_document()
    journal_set(document, path, [17, 101] if attack == "alias-root" else [18, 999])
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("path,value", [
    (("version",), True), (("version",), 2), (("version",), 3), (("kind",), "storage"),
    (("purpose",), "generic"), (("id",), "A" * 32), (("maintenance_operation_id",), OPERATION + "\n"),
    (("root_path",), "relative/.harness"), (("root_path",), "/root/../.harness"),
    (("root_path",), "/root//.harness"), (("root_path",), "/root/.harness/"), (("root_path",), "/root/other"),
    (("root_path",), "/root/\x00/.harness"), (("storage",), []), (("parents",), {}),
    (("directory", "path"), "other"), (("directory", "path"), "proof-maintenance/nested"),
    (("directory", "before"), [17, 999]), (("directory", "mode"), "other"), (("directory", "slot"), "other"),
    (("members",), []), (("members", 0, "path"), "proof-maintenance/" + "9" * 32 + ".json"),
    (("members", 0, "parent"), "findings"), (("members", 0, "slot"), "finding"),
    (("members", 0, "before"), "a" * 64), (("members", 0, "original"), [17, 999]),
    (("members", 0, "after"), None), (("members", 1, "after"), "A" * 64),
    (("members", 1, "path"), "other/FND-001.yaml"), (("members", 1, "path"), "findings/nested/FND-001.yaml"),
    (("members", 1, "path"), "findings/../FND-001.yaml"), (("members", 1, "path"), "findings/bad\\name.yaml"),
    (("members", 1, "path"), "findings/bad\x00name.yaml"), (("members", 1, "path"), "findings/FND-001.json"),
    (("members", 1, "parent"), "directory"), (("members", 1, "slot"), "event"), (("members", 1, "before"), None),
    (("state",), "BLOCKED"), (("state",), []), (("directory", "progress"), []),
    (("members", 1, "progress"), "RESTORED"), (("intent",), {}),
])
def test_v4_manifest_rejects_path_role_and_type_mutations(path, value):
    document = journal_document()
    journal_set(document, path, value)
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("path", [(), ("storage",), ("parents",), ("directory",), ("members", 0), ("members", 1)])
def test_v4_manifest_rejects_unknown_fields_at_each_closed_object(path):
    document = journal_document()
    target = document
    for key in path:
        target = target[key]
    target["extra_authority"] = True
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("name", ["fnd-001.yaml", "original-name.yaml", "客户.yaml"])
def test_v4_manifest_preserves_original_finding_basename_instead_of_guessing_id(name):
    document = journal_document()
    document["members"][1]["path"] = "findings/" + name
    assert domain()._decode_initial_manifest(journal_raw(document)) == document


@pytest.mark.parametrize("attack", ["candidate", "slot", "progress", "missing-before", "bad-before", "directory-intent"])
def test_v4_existing_directory_cannot_be_reinterpreted_as_created(attack):
    document = journal_document("existing")
    if attack in {"candidate", "slot", "progress"}:
        document["directory"][attack] = {"candidate": [17, 999], "slot": "directory", "progress": "PREPARED"}[attack]
    elif attack == "missing-before":
        document["directory"].pop("before")
    elif attack == "bad-before":
        document["directory"]["before"] = None
    else:
        document["state"] = "APPLYING"
        document["intent"] = journal_intent("directory")
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


STATE_PROGRESS = {
    "PREPARED": {"PPP"}, "APPLYING": {"PPP", "APP", "AAP", "AAA"},
    "VALIDATING": {"AAA"}, "COMMITTED": {"AAA"},
    "ABORTING": {"PPP", "APP", "AAP", "AAA", "RPP", "RRP", "RRR", "ARP", "ARR", "AAR"},
    "ABORTED": {"PPP", "RPP", "RRP", "RRR"},
}


@pytest.mark.parametrize("state", STATE_PROGRESS)
@pytest.mark.parametrize("code", ["".join(parts) for parts in itertools.product("PAR", repeat=3)])
def test_v4_manifest_state_progress_matrix_uses_dependency_order(state, code):
    document = journal_document()
    document["state"] = state
    journal_progress(document, [{"P": "PREPARED", "A": "APPLIED", "R": "RESTORED"}[value] for value in code])
    if code in STATE_PROGRESS[state]:
        domain()._validate_manifest(document)
    else:
        with pytest.raises(OSError):
            domain()._validate_manifest(document)


@pytest.mark.parametrize("attack", ["wrong-member", "unknown-member", "wrong-direction", "unknown-direction", "extra",
                                    "missing-position", "extra-position", "float-position", "wrong-position", "rebound-candidate"])
@pytest.mark.parametrize("direction", ["forward", "abort"])
def test_v4_intent_is_exact_next_role_direction_and_immutable_positions(attack, direction):
    document = journal_document()
    document["state"] = "APPLYING" if direction == "forward" else "ABORTING"
    journal_progress(document, ["APPLIED", "PREPARED", "PREPARED"])
    role = "event" if direction == "forward" else "directory"
    intent = journal_intent(role, direction)
    document["intent"] = intent
    domain()._validate_manifest(document)  # Each attack starts from an independently valid intent.
    if attack == "wrong-member":
        document["intent"] = journal_intent("finding", direction)
    elif attack == "unknown-member":
        intent["member"] = "other"
    elif attack == "wrong-direction":
        intent["direction"] = "abort" if direction == "forward" else "forward"
    elif attack == "unknown-direction":
        intent["direction"] = "retry"
    elif attack == "extra":
        intent["override"] = True
    elif attack == "missing-position":
        intent["before"].pop("private")
    elif attack == "extra-position":
        intent["after"]["new_target"] = None
    elif attack == "float-position":
        key = "after" if direction == "forward" else "before"
        intent[key]["canonical"] = [17, 110.0 if role == "event" else 109.0]
    elif attack == "wrong-position":
        intent["before"], intent["after"] = intent["after"], intent["before"]
    else:
        target = document["members"][0] if role == "event" else document["directory"]
        target["candidate"] = [17, 999]
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


def journal_replay(initial, documents):
    api = domain()
    raw = journal_raw(initial)
    before = api._decode_initial_manifest(raw)
    for sequence, document in enumerate(documents, 1):
        previous = hashlib.sha256(raw).hexdigest()
        frame = {"version": 4, "sequence": sequence, "previous": previous, "operation": document}
        raw = journal_raw(frame)
        decoded = api._decode_frame(raw, sequence=sequence, previous=previous, before=before)
        assert decoded == frame
        before = decoded["operation"]
    return before


def journal_records(mode, applied, *, commit=False, pending=None, validating=False):
    document = journal_document(mode)
    initial = json.loads(journal_raw(document))
    roles = ["directory", "event", "finding"] if mode == "create" else ["event", "finding"]
    objects = {"directory": document["directory"], "event": document["members"][0], "finding": document["members"][1]}
    documents = []

    def save():
        documents.append(json.loads(journal_raw(document)))

    document["state"] = "APPLYING"
    save()
    for role in roles[:applied]:
        document["intent"] = journal_intent(role)
        save()
        objects[role]["progress"] = "APPLIED"
        document["intent"] = None
        save()
    if pending is not None:
        role = roles[applied]
        document["intent"] = journal_intent(role)
        save()
        if pending == "advanced":
            objects[role]["progress"] = "APPLIED"
        document["intent"] = None
        save()
    if commit or validating:
        document["state"] = "VALIDATING"
        save()
    document["state"] = "COMMITTED" if commit else "ABORTING"
    save()
    if not commit:
        for role in reversed(roles):
            if objects[role]["progress"] == "APPLIED":
                document["intent"] = journal_intent(role, "abort")
                save()
                objects[role]["progress"] = "RESTORED"
                document["intent"] = None
                save()
        document["state"] = "ABORTED"
        save()
    return initial, documents


@pytest.mark.parametrize("mode,count", [("create", 3), ("existing", 2)])
def test_v4_replays_complete_commit_chain_without_mutating_snapshots(mode, count, monkeypatch):
    api = domain()
    initial, documents = journal_records(mode, count, commit=True)
    original = journal_raw([initial, documents])
    monkeypatch.setattr(api.os, "open", lambda *a, **k: pytest.fail("metadata replay performed IO"))
    final = journal_replay(initial, documents)
    assert final["state"] == "COMMITTED" and all(member["progress"] == "APPLIED" for member in final["members"])
    assert journal_raw([initial, documents]) == original
    with pytest.raises(OSError):
        api._decode_initial_manifest(journal_raw(final))


@pytest.mark.parametrize("mode,applied", [("create", n) for n in range(4)] + [("existing", n) for n in range(3)])
def test_v4_replays_reverse_abort_for_every_applied_prefix(mode, applied):
    initial, documents = journal_records(mode, applied)
    final = journal_replay(initial, documents)
    assert final["state"] == "ABORTED"
    expected = ["RESTORED"] * applied + ["PREPARED"] * ((3 if mode == "create" else 2) - applied)
    actual = ([final["directory"]["progress"]] if mode == "create" else []) + [member["progress"] for member in final["members"]]
    assert actual == expected


@pytest.mark.parametrize("mode,applied", [("create", n) for n in range(3)] + [("existing", n) for n in range(2)])
@pytest.mark.parametrize("settlement", ["unchanged", "advanced"])
def test_v4_replays_both_forward_intent_settlements_before_abort(mode, applied, settlement):
    initial, documents = journal_records(mode, applied, pending=settlement)
    final = journal_replay(initial, documents)
    assert final["state"] == "ABORTED"
    assert sum(member["progress"] == "RESTORED" for member in final["members"]) == max(
        0, applied + (settlement == "advanced") - (mode == "create"),
    )


@pytest.mark.parametrize("mode,count", [("create", 3), ("existing", 2)])
def test_v4_validating_is_not_committed_and_can_only_abort_or_commit(mode, count):
    initial, documents = journal_records(mode, count, validating=True)
    assert journal_replay(initial, documents)["state"] == "ABORTED"


@pytest.mark.parametrize("attack", ["start-and-advance", "double-progress", "retarget-intent", "repeat-intent",
                                    "state-with-pending-intent", "validation-bypass", "abort-without-intent",
                                    "double-abort", "reopen-committed", "reopen-aborted", "noop-aborting",
                                    "noop-committed", "reset-progress"])
def test_v4_transition_rejects_illegal_edges_between_individually_valid_documents(attack):
    api = domain()
    before = journal_document()
    before["state"] = "APPLYING"
    if attack in {"double-progress", "repeat-intent", "state-with-pending-intent"}:
        before["intent"] = journal_intent("directory")
    elif attack == "retarget-intent":
        journal_progress(before, ["APPLIED", "PREPARED", "PREPARED"])
        before["intent"] = journal_intent("event")
    elif attack in {"abort-without-intent", "double-abort", "noop-aborting"}:
        before["state"] = "ABORTING"
        journal_progress(before, ["APPLIED"] * 3)
        if attack == "double-abort":
            before["intent"] = journal_intent("finding", "abort")
    elif attack in {"reopen-committed", "noop-committed"}:
        before["state"] = "COMMITTED"
        journal_progress(before, ["APPLIED"] * 3)
    elif attack == "reopen-aborted":
        before["state"] = "ABORTED"
    elif attack == "reset-progress":
        journal_progress(before, ["APPLIED", "PREPARED", "PREPARED"])
    after = json.loads(journal_raw(before))
    if attack == "start-and-advance":
        journal_progress(after, ["APPLIED", "PREPARED", "PREPARED"])
        after["intent"] = journal_intent("event")
    elif attack == "double-progress":
        journal_progress(after, ["APPLIED", "APPLIED", "PREPARED"])
        after["intent"] = None
    elif attack == "retarget-intent":
        journal_progress(after, ["APPLIED", "APPLIED", "PREPARED"])
        after["intent"] = journal_intent("finding")
    elif attack == "state-with-pending-intent":
        after["state"], after["intent"] = "ABORTING", None
    elif attack == "validation-bypass":
        after["state"] = "VALIDATING"
        journal_progress(after, ["APPLIED"] * 3)
    elif attack == "abort-without-intent":
        journal_progress(after, ["APPLIED", "APPLIED", "RESTORED"])
    elif attack == "double-abort":
        journal_progress(after, ["APPLIED", "RESTORED", "RESTORED"])
        after["intent"] = None
    elif attack == "reopen-committed":
        after["state"] = "ABORTING"
    elif attack == "reopen-aborted":
        after["state"] = "APPLYING"
    elif attack == "reset-progress":
        journal_progress(after, ["PREPARED"] * 3)
    api._validate_manifest(before)
    api._validate_manifest(after)
    with pytest.raises(OSError):
        api._transition_manifest(before, after)


def test_v4_abort_intent_may_clear_unchanged_only_as_a_metadata_settlement():
    before = journal_document()
    before["state"] = "ABORTING"
    journal_progress(before, ["APPLIED"] * 3)
    before["intent"] = journal_intent("finding", "abort")
    after = json.loads(journal_raw(before))
    after["intent"] = None
    domain()._transition_manifest(before, after)
    assert [member["progress"] for member in after["members"]] == ["APPLIED", "APPLIED"]


@pytest.mark.parametrize("argument,value", [("sequence", True), ("sequence", 1.0), ("sequence", 0), ("sequence", 2),
                                           ("previous", None), ("previous", "A" * 64), ("previous", "0" * 64)])
def test_v4_frame_requires_exact_caller_chain_counter_and_digest(argument, value):
    before = journal_document()
    after = json.loads(journal_raw(before))
    after["state"] = "APPLYING"
    frame = journal_frame(before, after)
    arguments = {"sequence": 1, "previous": frame["previous"], "before": before}
    arguments[argument] = value
    with pytest.raises(OSError):
        domain()._decode_frame(journal_raw(frame), **arguments)


@pytest.mark.parametrize("raw", [b"NaN", b"Infinity", b"-Infinity", b"1e999", b"[" * 2000 + b"]" * 2000])
def test_v4_codec_refuses_nonfinite_numbers_and_excessive_json_nesting(raw):
    with pytest.raises(OSError):
        domain()._decode_journal_json(raw)


def test_v4_rejects_swapped_file_roles_and_never_borrows_the_v2_validator():
    from harness import publication_journal

    document = journal_document()
    with pytest.raises(OSError):
        publication_journal._validate(document)
    document["members"].reverse()
    with pytest.raises(OSError):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("document", [None, [], True, 4, {}, {1: "not a string key"}])
def test_v4_manifest_invalid_top_level_is_a_stable_refusal(document):
    with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
        domain()._validate_manifest(document)


@pytest.mark.parametrize("raw_type", [str, bytearray, memoryview])
def test_v4_initial_manifest_refuses_nonbytes_inputs(raw_type):
    raw = journal_raw(journal_document())
    supplied = raw.decode() if raw_type is str else raw_type(raw)
    with pytest.raises(OSError):
        domain()._decode_initial_manifest(supplied)


def test_private_prepare_yields_identity_without_canonical_publication(publication_root):
    api = domain()
    root = publication_root
    before = (root / FINDING).read_bytes(), (root / FINDING).stat().st_ino
    with telemetry_lock(root), api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        private = root / ".publication-retained" / prepared.publication_id / "directory"
        assert prepared.mode == "create"
        registered = prepared.directory_identity
        assert identity(private) == registered
        assert stat.S_IMODE(private.stat().st_mode) & ~0o700 == 0
        assert not (root / "proof-maintenance").exists()
        assert list((root / ".transactions").iterdir()) == []
        with pytest.raises(AttributeError):
            prepared.mode = "existing"
    assert identity(private) == registered
    assert list(private.iterdir()) == []
    assert ((root / FINDING).read_bytes(), (root / FINDING).stat().st_ino) == before
    assert not (root / "proof-maintenance").exists()
    assert list((root / ".transactions").iterdir()) == []
    with pytest.raises(OSError):
        _ = prepared.directory_identity


def test_private_prepare_rejects_same_name_candidate_replacement(publication_root):
    api = domain()
    root = publication_root
    original = root / "synthetic-private-original"
    candidate = root / "synthetic-private-replacement"
    candidate.mkdir()
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        private = root / ".publication-retained" / prepared.publication_id / "directory"
        private.rename(original)
        candidate.rename(private)
        _ = prepared.directory_identity
    assert original.is_dir() and list(original.iterdir()) == []
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("mask", [0o000, 0o077, 0o777])
def test_private_prepare_does_not_relax_umask(publication_root, mask):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        previous = os.umask(mask)
        try:
            if mask == 0o777:
                with (pytest.raises(PermissionError),
                      api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
                    pytest.fail("unreadable private infrastructure bypassed permissions")
            else:
                with api.prepare_owned_directory(
                    root, maintenance_operation_id=OPERATION, directory_before="absent",
                ) as prepared:
                    candidate = root / ".publication-retained" / prepared.publication_id / "directory"
                    assert stat.S_IMODE(candidate.stat().st_mode) == 0o700
                    assert identity(candidate) == prepared.directory_identity
        finally:
            os.umask(previous)
    if mask == 0o777:
        # Test-only teardown of its own newly created object, never production chmod.
        active = root / ".transactions"
        observed = identity(active)
        assert stat.S_IMODE(active.stat().st_mode) == 0
        assert identity(active) == observed
        active.chmod(0o700)
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_private_prepare_existing_directory_does_not_list_or_chmod_legacy_events(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    directory.mkdir(mode=0o750)
    old_identity = identity(directory)
    old_mode = stat.S_IMODE(directory.stat().st_mode)
    old_event = directory / "previous.json"
    old_event.write_bytes(b"existing event must stay unread")
    old_inode = old_event.stat().st_ino
    original_listdir = os.listdir

    def list_private_only(path):
        if isinstance(path, int):
            info = os.fstat(path)
            assert (info.st_dev, info.st_ino) != old_identity, "existing event directory enumerated"
        else:
            assert path != directory, "existing event directory enumerated"
        return original_listdir(path)

    monkeypatch.setattr(api.os, "listdir", list_private_only)
    monkeypatch.setattr(api.os, "chmod", lambda *a, **k: pytest.fail("existing directory permissions modified"))
    with telemetry_lock(root), api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before=old_identity,
    ) as prepared:
        assert prepared.mode == "existing" and prepared.directory_identity == old_identity
        private = root / ".publication-retained" / prepared.publication_id
        assert not (private / "directory").exists()
    assert identity(directory) == old_identity and stat.S_IMODE(directory.stat().st_mode) == old_mode
    assert old_event.stat().st_ino == old_inode and old_event.read_bytes() == b"existing event must stay unread"
    assert list((root / ".transactions").iterdir()) == []


def test_private_prepare_existing_identity_is_not_rebound_between_stat_and_open(publication_root, monkeypatch):
    from harness import publication_journal

    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    directory.mkdir()
    expected = identity(directory)
    saved = root / "synthetic-existing-original"
    replacement = root / "synthetic-existing-replacement"
    replacement.mkdir()
    original_open = publication_journal._open_child

    def swap_then_open(parent, name, *, create=False):
        if name == "proof-maintenance":
            directory.rename(saved)
            replacement.rename(directory)
        return original_open(parent, name, create=create)

    monkeypatch.setattr(publication_journal, "_open_child", swap_then_open)
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before=expected)):
        pytest.fail("existing identity silently rebound")
    assert identity(saved) == expected and identity(directory) != expected
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_private_prepare_requires_held_lock_before_any_storage_write(publication_root):
    api = domain()
    root = publication_root
    with (pytest.raises(OSError, match="publication lock required"),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
        pytest.fail("unlocked caller received handle")
    assert {path.name for path in root.iterdir()} == {"findings"}
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_private_prepare_live_handle_refuses_use_without_lock(publication_root):
    api = domain()
    root = publication_root
    lock = telemetry_lock(root)
    lock.__enter__()
    context = api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")
    try:
        prepared = context.__enter__()
    finally:
        lock.__exit__(None, None, None)
    try:
        with pytest.raises(OSError, match="publication lock required"):
            _ = prepared.mode
    finally:
        with pytest.raises(OSError, match="publication lock required"):
            context.__exit__(None, None, None)
    with pytest.raises(OSError):
        _ = prepared.publication_id
    assert not (root / "proof-maintenance").exists()
    assert list((root / ".transactions").iterdir()) == []


def test_private_prepare_never_creates_missing_canonical_finding_parent(publication_root):
    api = domain()
    root = publication_root
    (root / FINDING).unlink()
    (root / "findings").rmdir()
    with (telemetry_lock(root), pytest.raises(FileNotFoundError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
        pytest.fail("missing canonical parent was created")
    assert list(root.iterdir()) == []


def test_private_directory_identity_rejects_regular_file_descriptor(publication_root):
    with (publication_root / FINDING).open("rb") as stream, pytest.raises(OSError):
        domain()._fd_identity(stream.fileno())
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING


def test_private_prepare_pending_refusal_never_recovers_or_prepares(publication_root):
    api = domain()
    root = publication_root
    (root / ".transactions").mkdir()
    journal = root / ".transactions/unknown.json"
    journal.write_bytes(b"unknown pending operation")
    original = journal.stat().st_ino
    with (telemetry_lock(root), pytest.raises(OSError, match="TRANSACTION_RECOVERY_"),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
        pytest.fail("pending journal was ignored")
    assert journal.stat().st_ino == original and journal.read_bytes() == b"unknown pending operation"
    assert not (root / ".publication-retained").exists()
    assert not (root / "proof-maintenance").exists()


@pytest.mark.parametrize("before", [None, True, "existing", [], [1, 2], (True, 2), (1, False),
                                    (1.0, 2), (1, 2.0), (-1, 2), (1, 0), {"state": "absent"}])
def test_private_prepare_rejects_invalid_directory_before_without_writes(publication_root, before):
    api = domain()
    root = publication_root
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before=before)):
        pytest.fail("invalid before premise accepted")
    assert {path.name for path in root.iterdir()} == {"findings"}


def test_private_prepare_requires_literal_absent_not_equality_coercion(publication_root):
    class PretendsAbsent:
        def __eq__(self, other):
            return True

    api = domain()
    root = publication_root
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before=PretendsAbsent())):
        pass
    assert {path.name for path in root.iterdir()} == {"findings"}


@pytest.mark.parametrize("operation_id", [None, True, "", "a" * 31, "A" * 32, "a" * 32 + "\n", "../outside"])
def test_private_prepare_rejects_invalid_operation_identity_without_writes(publication_root, operation_id):
    api = domain()
    root = publication_root
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=operation_id, directory_before="absent")):
        pytest.fail("invalid operation id accepted")
    assert {path.name for path in root.iterdir()} == {"findings"}


@pytest.mark.parametrize("kind", ["file", "directory", "symlink"])
def test_private_prepare_never_reinterprets_absent_as_existing(publication_root, kind, tmp_path):
    api = domain()
    root = publication_root
    canonical = root / "proof-maintenance"
    if kind == "file":
        canonical.write_bytes(b"unknown file")
    elif kind == "directory":
        canonical.mkdir()
    else:
        outside = tmp_path / "outside-directory"
        outside.mkdir()
        canonical.symlink_to(outside, target_is_directory=True)
    before = canonical.lstat().st_ino
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
        pytest.fail("directory premise changed mode")
    assert canonical.lstat().st_ino == before
    assert not (root / ".publication-retained").exists()


@pytest.mark.parametrize("location", ["candidate", "slots", "capability", "canonical", "permissions", "root"])
def test_private_prepare_refuses_namespace_or_permission_drift_without_cleanup(publication_root, location):
    api = domain()
    root = publication_root
    private = marker = saved_root = None
    with (telemetry_lock(root), pytest.raises(OSError),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        private = root / ".publication-retained" / prepared.publication_id
        if location == "root":
            saved_root = root.with_name("synthetic-displaced-root")
            root.rename(saved_root)
            root.mkdir()
            marker = root / "unknown"
            marker.write_bytes(b"do not claim")
        elif location == "permissions":
            (private / "directory").chmod(0o755)
        else:
            parent = {"candidate": private / "directory", "slots": private,
                      "capability": private / "capability", "canonical": root}[location]
            marker = parent / ("proof-maintenance" if location == "canonical" else "unknown")
            marker.write_bytes(b"do not claim")
        _ = prepared.publication_id
    if marker is not None:
        assert marker.read_bytes() == b"do not claim"
    if location == "permissions":
        assert stat.S_IMODE((private / "directory").stat().st_mode) == 0o755
    original = saved_root or root
    assert (original / FINDING).read_bytes() == OLD_FINDING
    assert list((original / ".transactions").iterdir()) == []


def test_private_prepare_foreign_thread_cannot_use_handle(publication_root):
    from concurrent.futures import ThreadPoolExecutor

    api = domain()
    root = publication_root
    with telemetry_lock(root), api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared, ThreadPoolExecutor(max_workers=1) as worker:
        with pytest.raises(OSError):
            worker.submit(lambda: prepared.mode).result(timeout=5)
        assert prepared.mode == "create"
    assert not (root / "proof-maintenance").exists()


def test_private_prepare_cross_device_candidate_refuses_before_probes(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    original_new = api._new_private_child
    original_identity = api._fd_identity
    candidate = None

    def remember_candidate(parent, name):
        nonlocal candidate
        descriptor = original_new(parent, name)
        if name == "directory":
            candidate = descriptor
        return descriptor

    def foreign_device(descriptor):
        device, inode = original_identity(descriptor)
        return (device + 1, inode) if descriptor == candidate else (device, inode)

    monkeypatch.setattr(api, "_new_private_child", remember_candidate)
    monkeypatch.setattr(api, "_fd_identity", foreign_device)
    monkeypatch.setattr(api.fs, "check_capabilities", lambda *a: pytest.fail("cross-device check ran too late"))
    with (telemetry_lock(root), pytest.raises(publication_fs.PublicationUnsupported),
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent")):
        pytest.fail("foreign device accepted")
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING
    assert list((root / ".transactions").iterdir()) == []


@pytest.mark.parametrize("body_fails", [False, True])
def test_private_prepare_close_failure_closes_other_fds_and_preserves_primary(publication_root, monkeypatch, body_fails):
    api = domain()
    root = publication_root
    original_close = os.close
    failure = RuntimeError("prepublication body failed") if body_fails else OSError("prepared close failed")
    observed = []
    descriptors = set()

    with (telemetry_lock(root), pytest.raises(type(failure)) as caught,
          api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before="absent") as prepared):
        # Private FD assertion tests cleanup, not an exported handle API.
        descriptors = set(prepared._fds.values())
        target = prepared._fds["directory"]

        def close_then_fail(descriptor):
            original_close(descriptor)
            if descriptor in descriptors:
                observed.append(descriptor)
            if descriptor == target:
                raise OSError("prepared close failed")

        monkeypatch.setattr(api.os, "close", close_then_fail)
        if body_fails:
            raise failure
    assert len(observed) == len(descriptors) and set(observed) == descriptors
    if body_fails:
        assert caught.value is failure
        assert "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in failure.__notes__
    else:
        assert str(caught.value) == "prepared close failed"
    assert not (root / "proof-maintenance").exists()
    assert list((root / ".transactions").iterdir()) == []


def test_private_child_sync_failure_preserves_primary_over_close_failure(tmp_path, monkeypatch):
    api = domain()
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    original_close = os.close
    primary = OSError("private child sync failed")
    child = None
    calls = 0

    def fail_child_sync(descriptor):
        nonlocal child, calls
        calls += 1
        if calls == 2:
            child = descriptor
            raise primary

    def close_then_fail(descriptor):
        original_close(descriptor)
        if descriptor == child:
            raise OSError("secondary child close failed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(api.fs, "sync_directory", fail_child_sync)
            patch.setattr(api.os, "close", close_then_fail)
            with pytest.raises(OSError) as caught:
                api._new_private_child(parent, "owned")
        assert caught.value is primary and "PUBLICATION_OWNED_DIRECTORY_CLOSE_FAILED" in primary.__notes__
        with pytest.raises(OSError):
            os.fstat(child)
        assert (tmp_path / "owned").is_dir()
    finally:
        original_close(parent)


@pytest.mark.parametrize("point", ["candidate", "yield"])
def test_private_prepare_process_exit_has_no_canonical_or_active_journal(publication_root, point):
    import subprocess
    import sys

    api = domain()
    root = publication_root
    old_inode = (root / FINDING).stat().st_ino
    program = r'''
import os, sys
from pathlib import Path
from harness import publication_owned_directory as api
from harness.telemetry_lock import telemetry_lock
root, point = Path(sys.argv[1]), sys.argv[2]
original = api._new_private_child
def interrupted(parent, name):
    fd = original(parent, name)
    if name == "directory" and point == "candidate":
        os._exit(83)
    return fd
api._new_private_child = interrupted
with telemetry_lock(root), api.prepare_owned_directory(root, maintenance_operation_id="7" * 32, directory_before="absent"):
    os._exit(83)
'''
    result = subprocess.run([sys.executable, "-B", "-c", program, str(root), point],
                            capture_output=True, text=True, check=False, timeout=25)
    assert result.returncode == 83 and result.stderr == ""
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).stat().st_ino == old_inode and (root / FINDING).read_bytes() == OLD_FINDING
    assert list((root / ".transactions").iterdir()) == []
    old_slots = list((root / ".publication-retained").iterdir())
    assert len(old_slots) == 1 and (old_slots[0] / "directory").is_dir()
    old_objects = {str(path.relative_to(old_slots[0])): (path.stat().st_ino, path.read_bytes() if path.is_file() else None)
                   for path in old_slots[0].rglob("*")}
    with telemetry_lock(root), api.prepare_owned_directory(
        root, maintenance_operation_id=OPERATION, directory_before="absent",
    ) as prepared:
        assert prepared.publication_id != old_slots[0].name
    assert {str(path.relative_to(old_slots[0])): (path.stat().st_ino, path.read_bytes() if path.is_file() else None)
            for path in old_slots[0].rglob("*")} == old_objects
    assert not (root / "proof-maintenance").exists()
    assert list((root / ".transactions").iterdir()) == []


def test_created_directory_keeps_registered_inode_and_commits_both_files(publication_root):
    api = domain()
    root = publication_root
    with telemetry_lock(root):
        with original_finding_source(root) as original_source, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ) as prepared:
            expected = prepared.directory_identity
            assert prepared.mode == "create"
            assert not (root / "proof-maintenance").exists()
            assert (root / FINDING).read_bytes() == OLD_FINDING
            outcome, payloads = publish(api, prepared, source=original_source, callback=lambda: None)
    assert outcome.committed is True
    directory = root / "proof-maintenance"
    assert identity(directory) == expected
    assert stat.S_IMODE(directory.stat().st_mode) & ~0o700 == 0
    assert set(p.name for p in directory.iterdir()) == {OPERATION + ".json"}
    for artifact in payloads:
        assert (root / artifact.relative_path).read_bytes() == artifact.content


class AbortFixture(RuntimeError):
    pass


def abort_before_commit():
    raise AbortFixture("fixture callback rejects before durable commit")


def test_abort_returns_only_owned_empty_directory_to_private_storage(publication_root):
    api = domain()
    root = publication_root
    original_inode = (root / FINDING).stat().st_ino
    with telemetry_lock(root):
        with original_finding_source(root) as original_source, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ) as prepared:
            expected = prepared.directory_identity
            with pytest.raises(AbortFixture, match="fixture callback rejects"):
                publish(api, prepared, source=original_source, callback=abort_before_commit)
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING
    assert (root / FINDING).stat().st_ino == original_inode
    # Only inspect this disposable fixture's retained objects, never real history.
    retained = []
    for path in (root / ".publication-retained").rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == expected:
            retained.append(path)
    assert len(retained) == 1, "owned inode must survive rollback in private storage"
    assert list(retained[0].iterdir()) == []


def test_abort_never_withdraws_or_chmods_preexisting_directory(publication_root):
    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    directory.mkdir(mode=0o750)
    previous = identity(directory)
    previous_mode = stat.S_IMODE(directory.stat().st_mode)
    old_event = directory / "existing-event.json"
    old_event.write_bytes(b'{"existing_unit_payload":true}')
    old_inode = old_event.stat().st_ino
    with telemetry_lock(root):
        with original_finding_source(root) as original_source, api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before=previous,
        ) as prepared:
            assert prepared.mode == "existing"
            assert prepared.directory_identity == previous
            with pytest.raises(AbortFixture):
                publish(api, prepared, source=original_source, callback=abort_before_commit)
    assert identity(directory) == previous
    assert stat.S_IMODE(directory.stat().st_mode) == previous_mode
    assert set(p.name for p in directory.iterdir()) == {old_event.name}
    assert old_event.stat().st_ino == old_inode
    assert old_event.read_bytes() == b'{"existing_unit_payload":true}'
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_symbolic_link_directory_is_refused_without_touching_target(publication_root, tmp_path):
    api = domain()
    root = publication_root
    outside = tmp_path / "external-directory"
    outside.mkdir()
    (root / "proof-maintenance").symlink_to(outside, target_is_directory=True)
    with telemetry_lock(root), pytest.raises((ValueError, OSError)):
        with api.prepare_owned_directory(
            root, maintenance_operation_id=OPERATION, directory_before="absent",
        ):
            pytest.fail("symlink must not produce a prepared publication handle")
    assert (root / "proof-maintenance").is_symlink()
    assert list(outside.iterdir()) == []
    assert (root / FINDING).read_bytes() == OLD_FINDING


def test_directory_probe_performs_real_no_replace_and_round_trip(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    capability = root / ".publication-retained" / "unit-private-capability"
    capability.mkdir(parents=True, mode=0o700)
    original_move = publication_fs.move_noreplace
    attempts = []

    def observed_move(source_fd, source_name, target_fd, target_name):
        source = os.stat(source_name, dir_fd=source_fd, follow_symlinks=False)
        assert stat.S_ISDIR(source.st_mode), "file moves do not prove directory support"
        before = source.st_dev, source.st_ino
        try:
            original_move(source_fd, source_name, target_fd, target_name)
        except FileExistsError:
            unchanged = os.stat(source_name, dir_fd=source_fd, follow_symlinks=False)
            assert (unchanged.st_dev, unchanged.st_ino) == before
            attempts.append(("occupied", source_name, target_name, before))
            raise
        target = os.stat(target_name, dir_fd=target_fd, follow_symlinks=False)
        assert stat.S_ISDIR(target.st_mode)
        assert (target.st_dev, target.st_ino) == before
        attempts.append(("moved", source_name, target_name, before))

    monkeypatch.setattr(publication_fs, "move_noreplace", observed_move)
    descriptor = publication_fs.open_directory(capability)
    try:
        api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    occupied = [row for row in attempts if row[0] == "occupied"]
    moved = [row for row in attempts if row[0] == "moved"]
    assert occupied, "an occupied empty directory must reject no-replace"
    assert len(moved) == 2
    assert moved[0][1:3] == tuple(reversed(moved[1][1:3]))
    assert moved[0][3] == moved[1][3]
    assert len(list(capability.iterdir())) == 2, "probe directories are retained, not deleted"


@pytest.mark.parametrize("fault", ["return-noop", "outbound-inode-replaced", "occupied-inode-replaced"])
def test_directory_probe_rejects_native_success_without_identity_guarantee(publication_root, monkeypatch, fault):
    api = domain()
    capability = publication_root / ".publication-retained" / "negative-private-capability"
    capability.mkdir(parents=True, mode=0o700)
    external = capability.parent / "negative-other-private"
    external.mkdir(mode=0o700)
    external_fd = publication_fs.open_directory(external)
    original = publication_fs.move_noreplace
    successes = []
    retained = []

    def replace_with_unknown(fd, name):
        saved = name + "-external-original"
        os.rename(name, saved, src_dir_fd=fd, dst_dir_fd=external_fd)
        os.mkdir(name, mode=0o700, dir_fd=fd)
        retained.append((saved, os.stat(saved, dir_fd=external_fd, follow_symlinks=False).st_ino))

    def faulty_move(source_fd, source_name, target_fd, target_name):
        if fault == "return-noop" and len(successes) == 1:
            return  # Fault injection: success return without inverse move.
        try:
            original(source_fd, source_name, target_fd, target_name)
        except FileExistsError:
            if fault == "occupied-inode-replaced":
                replace_with_unknown(source_fd, source_name)
            raise
        successes.append((source_name, target_name))
        if fault == "outbound-inode-replaced" and len(successes) == 1:
            replace_with_unknown(target_fd, target_name)

    monkeypatch.setattr(publication_fs, "move_noreplace", faulty_move)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(OSError):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
        os.close(external_fd)
    assert not (publication_root / "proof-maintenance").exists()
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING
    for saved, inode in retained:
        assert (external / saved).stat().st_ino == inode, "probe must not delete unknown/original objects"


@pytest.mark.parametrize("umask", [0, 0o077, 0o777])
def test_directory_probe_requests_0700_without_relaxing_umask(publication_root, monkeypatch, umask):
    api = domain()
    capability = publication_root / ".publication-retained" / "permission-probe"
    capability.mkdir(parents=True, mode=0o700)
    descriptor = publication_fs.open_directory(capability)
    original_mkdir = os.mkdir
    requests = []

    def mkdir(name, mode=0o777, *, dir_fd=None):
        requests.append(mode)
        return original_mkdir(name, mode=mode, dir_fd=dir_fd)

    monkeypatch.setattr(api.os, "mkdir", mkdir)
    monkeypatch.setattr(publication_fs, "check_capabilities", lambda *a: pytest.fail("file probe substituted for directory probe"))
    previous = os.umask(umask)
    try:
        try:
            api.check_owned_directory_capabilities(descriptor)
        except PermissionError:
            assert umask == 0o777, "only deliberate all-permissions mask may block reopening"
    finally:
        os.umask(previous)
        os.close(descriptor)
    created = [(path, path.lstat().st_ino) for path in capability.iterdir()]
    try:
        assert requests and all(mode == 0o700 for mode in requests)
        assert all(stat.S_IMODE(path.lstat().st_mode) == (0o700 & ~umask) for path, _ in created)
        assert not (publication_root / "proof-maintenance").exists()
    finally:
        # Test-only teardown after the mode assertion. Production probe never
        # chmods or removes retained objects; don't strand mode000 fixtures.
        if umask == 0o777:
            for path, inode in created:
                assert path.lstat().st_ino == inode and stat.S_ISDIR(path.lstat().st_mode)
                path.chmod(0o700, follow_symlinks=False)


def test_directory_probe_rejects_nonempty_private_storage_without_changes(publication_root):
    api = domain()
    capability = publication_root / ".publication-retained" / "nonempty-probe"
    capability.mkdir(parents=True, mode=0o700)
    unknown = capability / "unknown-object"
    unknown.write_bytes(b"do not remove or truncate")
    before = unknown.stat().st_ino, unknown.read_bytes()
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(publication_fs.PublicationUnsupported):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert {path.name for path in capability.iterdir()} == {unknown.name}
    assert (unknown.stat().st_ino, unknown.read_bytes()) == before


def test_directory_probe_rejects_regular_file_descriptor_before_any_mkdir(publication_root, monkeypatch):
    api = domain()
    descriptor = os.open(publication_root / FINDING, os.O_RDONLY)
    monkeypatch.setattr(api.os, "mkdir", lambda *a, **k: pytest.fail("non-directory descriptor reached mkdir"))
    try:
        with pytest.raises(publication_fs.PublicationUnsupported):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("boundary", ["outbound", "return"])
def test_directory_probe_move_failure_preserves_private_objects(publication_root, monkeypatch, boundary):
    api = domain()
    capability = publication_root / ".publication-retained" / "move-failure-probe"
    capability.mkdir(parents=True, mode=0o700)
    original = publication_fs.move_noreplace
    moved = []

    def move(source_fd, source_name, target_fd, target_name):
        occupied = source_name.endswith("-a") and target_name.endswith("-b")
        if not occupied and ((boundary == "outbound" and not moved) or (boundary == "return" and moved)):
            raise OSError("injected directory move failure")
        result = original(source_fd, source_name, target_fd, target_name)
        moved.append(True)
        return result

    monkeypatch.setattr(publication_fs, "move_noreplace", move)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(OSError, match="^injected directory move failure$"):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert len(list(capability.iterdir())) == 2
    assert not (publication_root / "proof-maintenance").exists()
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING


def test_directory_probe_detects_unknown_child_without_deleting_it(publication_root, monkeypatch):
    api = domain()
    capability = publication_root / ".publication-retained" / "unknown-child-probe"
    capability.mkdir(parents=True, mode=0o700)
    original = publication_fs.move_noreplace
    inserted = []

    def move(source_fd, source_name, target_fd, target_name):
        result = original(source_fd, source_name, target_fd, target_name)
        if target_name.endswith("-c"):
            unknown = capability / target_name / "unknown-child"
            unknown.write_bytes(b"preserve foreign content")
            inserted.append((unknown, unknown.stat().st_ino))
        return result

    monkeypatch.setattr(publication_fs, "move_noreplace", move)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(publication_fs.PublicationUnsupported):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert len(inserted) == 1
    unknown, inode = inserted[0]
    assert unknown.stat().st_ino == inode and unknown.read_bytes() == b"preserve foreign content"
    assert not (publication_root / "proof-maintenance").exists()


@pytest.mark.parametrize("primary", [False, True])
def test_directory_probe_close_failure_preserves_existing_primary_error(publication_root, monkeypatch, primary):
    api = domain()
    capability = publication_root / ".publication-retained" / "close-failure-probe"
    capability.mkdir(parents=True, mode=0o700)
    descriptor = publication_fs.open_directory(capability)
    original_close = os.close
    original_sync = publication_fs.sync_directory

    def close_then_fail(fd):
        original_close(fd)
        raise OSError("injected close failure")

    def sync(fd):
        if primary and fd != descriptor:
            raise OSError("injected primary sync failure")
        original_sync(fd)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(api.os, "close", close_then_fail)
            patch.setattr(publication_fs, "sync_directory", sync)
            message = "injected primary sync failure" if primary else "injected close failure"
            with pytest.raises(OSError) as error:
                api.check_owned_directory_capabilities(descriptor)
            assert str(error.value) == message
            if primary:
                assert error.value.__notes__ == ["PUBLICATION_DIRECTORY_PROBE_CLOSE_FAILED"]
    finally:
        original_close(descriptor)
    assert not (publication_root / "proof-maintenance").exists()
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING


def test_directory_probe_rejects_false_occupied_success(publication_root, monkeypatch):
    api = domain()
    capability = publication_root / ".publication-retained" / "false-occupied-probe"
    capability.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(publication_fs, "move_noreplace", lambda *a: None)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(publication_fs.PublicationUnsupported):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert len(list(capability.iterdir())) == 2
    assert not (publication_root / "proof-maintenance").exists()


def test_directory_probe_rejects_missing_abi_before_mkdir(publication_root, monkeypatch):
    api = domain()
    capability = publication_root / ".publication-retained" / "no-abi-probe"
    capability.mkdir(parents=True, mode=0o700)

    def unsupported():
        raise publication_fs.PublicationUnsupported("injected missing directory ABI")

    monkeypatch.setattr(publication_fs, "_native", unsupported)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(publication_fs.PublicationUnsupported, match="injected missing directory ABI"):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert list(capability.iterdir()) == []


def test_directory_probe_never_follows_replaced_probe_directory(publication_root, monkeypatch, tmp_path):
    api = domain()
    capability = publication_root / ".publication-retained" / "nofollow-probe"
    capability.mkdir(parents=True, mode=0o700)
    outside = tmp_path / "synthetic-outside-probe"
    outside.mkdir()
    original = os.mkdir
    saved = []

    def mkdir(name, mode=0o777, *, dir_fd=None):
        original(name, mode=mode, dir_fd=dir_fd)
        preserved = name + "-original"
        os.rename(name, preserved, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.symlink(outside, name, dir_fd=dir_fd, target_is_directory=True)
        saved.append(capability / preserved)

    monkeypatch.setattr(api.os, "mkdir", mkdir)
    descriptor = publication_fs.open_directory(capability)
    try:
        with pytest.raises(OSError):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert len(saved) == 1 and saved[0].is_dir()
    assert list(outside.iterdir()) == []
    assert not (publication_root / "proof-maintenance").exists()


def test_directory_probe_rejects_cross_device_observation(publication_root, monkeypatch):
    api = domain()
    capability = publication_root / ".publication-retained" / "cross-device-probe"
    capability.mkdir(parents=True, mode=0o700)
    descriptor = publication_fs.open_directory(capability)
    original = os.fstat

    def different_device(fd):
        info = original(fd)
        if fd != descriptor:
            fields = list(info)
            fields[2] += 1
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(api.os, "fstat", different_device)
    try:
        with pytest.raises(publication_fs.PublicationUnsupported):
            api.check_owned_directory_capabilities(descriptor)
    finally:
        os.close(descriptor)
    assert not (publication_root / "proof-maintenance").exists()
    assert (publication_root / FINDING).read_bytes() == OLD_FINDING


def test_successful_file_probe_cannot_mask_failed_directory_probe(publication_root, monkeypatch):
    api = domain()
    root = publication_root
    calls = []
    monkeypatch.setattr(publication_fs, "check_capabilities", lambda _: None)

    def directory_unavailable(_):
        calls.append("directory-probe")
        raise publication_fs.PublicationUnsupported("injected directory capability failure")

    monkeypatch.setattr(api, "check_owned_directory_capabilities", directory_unavailable)
    with telemetry_lock(root):
        with pytest.raises(OSError, match="injected directory capability failure"):
            with api.prepare_owned_directory(
                root, maintenance_operation_id=OPERATION, directory_before="absent",
            ):
                pytest.fail("directory capability failure must prevent preparation")
    assert calls == ["directory-probe"]
    assert not (root / "proof-maintenance").exists()
    assert (root / FINDING).read_bytes() == OLD_FINDING


@pytest.mark.parametrize("case", ["create-matching", "existing-matching", "same-bytes-new-inode-before-capture", "bool-identity-refused"])
def test_owned_publication_binds_original_finding_identity(publication_root, monkeypatch, tmp_path_factory, case):
    # NEW interface contract GREEN, not a reproduced old defect. Real private
    # preparation/publication only in this disposable backend fixture.
    from harness import publication_journal
    from harness.source_access import read_regular_snapshot_beneath

    api = domain()
    root = publication_root
    directory = root / "proof-maintenance"
    existing = case == "existing-matching"
    mismatch = case == "same-bytes-new-inode-before-capture"
    malformed = case == "bool-identity-refused"
    legacy = None
    if existing:
        directory.mkdir()
        legacy = directory / "legacy.json"
        legacy.write_bytes(b"unchanged prior event")
        old_directory = identity(directory)
        old_legacy = read_regular_snapshot_beneath(legacy, root, max_bytes=1024 * 1024)
    else:
        assert not os.path.lexists(directory)
    saved = tmp_path_factory.mktemp("p004-preserved-finding") / "original-finding.yaml" if mismatch else None
    if saved is not None:
        assert not saved.is_relative_to(root.parent) and not saved.exists()
    callbacks = []
    outcome = PublicationOutcome()
    with telemetry_lock(root), original_finding_source(root) as source:
        expected_identity = (source.device, source.inode)
        before = old_directory if existing else "absent"
        with api.prepare_owned_directory(root, maintenance_operation_id=OPERATION, directory_before=before) as prepared:
            publication_id, directory_identity = prepared.publication_id, prepared.directory_identity
            private = root / ".publication-retained" / publication_id
            payloads = artifacts(prepared)
            slot_names = {path.name for path in private.iterdir()}  # Exact current owned fixture slot, no siblings.
            assert prepared._sources is None and prepared._staged == {} and prepared._initial is None
            assert prepared._consumed is False and prepared._journal is None
            if mismatch:
                source_mode = stat.S_IMODE((root / FINDING).stat().st_mode)
                (root / FINDING).rename(saved)
                (root / FINDING).write_bytes(source.content)
                (root / FINDING).chmod(source_mode)
                injected = read_regular_snapshot_beneath(root / FINDING, root, max_bytes=1024 * 1024)
                assert injected.content == source.content
                assert (injected.device, injected.inode) != expected_identity
            passed_identity = (source.device, True) if malformed else expected_identity

            def callback():
                assert outcome.committed is False
                assert (root / FINDING).read_bytes() == NEW_FINDING
                assert (root / EVENT).read_bytes() == payloads[0].content
                # Backend-owned journal interface, not a new domain retained
                # read/getter: stored original identity must be caller's epoch.
                assert prepared._journal.snapshot["document"]["members"][1]["original"] == list(expected_identity)
                callbacks.append("real callback before commit")

            if mismatch or malformed:
                def forbidden_staging(*args, **kwargs):
                    pytest.fail("source expectation refusal must precede payload staging")

                monkeypatch.setattr(api, "_write_private_payload", forbidden_staging)
                if malformed:
                    def forbidden_capture(*args, **kwargs):
                        pytest.fail("malformed identity must precede Finding capture")
                    monkeypatch.setattr(publication_journal, "_observe", forbidden_capture)
                with pytest.raises(OSError, match="TRANSACTION_RECOVERY_BLOCKED"):
                    api.publish_owned_directory(prepared, payloads,
                        expected_sources={EVENT: None, FINDING: source.content},
                        expected_finding_identity=passed_identity, after_publish=callback, outcome=outcome)
                assert prepared._consumed is mismatch
                assert prepared._sources is None and prepared._staged == {} and prepared._initial is None
                assert prepared._journal is None and callbacks == [] and outcome.committed is False
                assert {path.name for path in private.iterdir()} == slot_names
                assert not list((root / ".transactions").iterdir())
                assert not os.path.lexists(root / EVENT) and not os.path.lexists(directory)
                current_source = read_regular_snapshot_beneath(root / FINDING, root, max_bytes=1024 * 1024)
                if mismatch:
                    assert current_source == injected
                    assert saved.read_bytes() == source.content
                    assert (saved.stat().st_dev, saved.stat().st_ino) == expected_identity
                else:
                    assert current_source == source
            else:
                api.publish_owned_directory(prepared, payloads,
                    expected_sources={EVENT: None, FINDING: source.content},
                    expected_finding_identity=passed_identity, after_publish=callback, outcome=outcome)
                assert outcome.committed is True and callbacks == ["real callback before commit"]
                assert prepared._sources[1][0] == list(expected_identity)
                assert (root / FINDING).read_bytes() == NEW_FINDING
                assert (root / EVENT).read_bytes() == payloads[0].content
                assert identity(directory) == directory_identity
                assert not list((root / ".transactions").iterdir())
                if existing:
                    assert identity(directory) == old_directory
                    assert read_regular_snapshot_beneath(legacy, root, max_bytes=1024 * 1024) == old_legacy
            assert private.is_dir()  # Retain private objects; never read retired manifest or perform GC.
    # Samebytes-inode injection remains, original inode preserved outside repo.
    # No manual rollback, retry, cleanup, source restoration or recovery here.
