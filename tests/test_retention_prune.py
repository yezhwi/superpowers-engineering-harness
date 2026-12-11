"""Tests for two-phase safe manual `.publication-retained/` pruning (P2)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from test_cli_task_recovery import make_repo

REPO = Path(__file__).resolve().parent.parent


def _run_cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-m", "harness.cli", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _identity(path: Path) -> tuple[int, int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_mode


def _make_replacement_slot(retained: Path, hex_char: str, mtime_sec: int, *, payload: str = "old\n") -> Path:
    slot = retained / f"task-replacement-{hex_char * 32}"
    prev = slot / "previous"
    prev.mkdir(parents=True)
    (prev / "current-task.yaml").write_text(payload, encoding="utf-8")
    os.utime(slot, (mtime_sec, mtime_sec))
    return slot


def _make_stage_slot(retained: Path, hex_char: str) -> Path:
    slot = retained / f"stage-{hex_char * 32}"
    (slot / "input").mkdir(parents=True)
    (slot / "input" / "task.yaml").write_text("staged\n", encoding="utf-8")
    (slot / "retained.json").write_text(
        json.dumps({"observed_identity": [1, 2], "version": 1}), encoding="utf-8"
    )
    return slot


def _make_tx_frame(retained: Path, hex_char: str, state: str) -> Path:
    tx_id = hex_char * 32
    slot = retained / tx_id
    slot.mkdir(parents=True)
    (slot / "active.json").write_text(json.dumps({"id": tx_id, "version": 2}), encoding="utf-8")
    (slot / "state-00000001.json").write_text(
        json.dumps(
            {"operation": {"id": tx_id, "state": "PREPARED", "version": 2}, "sequence": 1, "version": 2}
        ),
        encoding="utf-8",
    )
    (slot / "state-00000002.json").write_text(
        json.dumps(
            {"operation": {"id": tx_id, "state": state, "version": 2}, "sequence": 2, "version": 2}
        ),
        encoding="utf-8",
    )
    return slot


def test_retention_prune_preview_and_apply_protects_unknown_nonterminal_and_newest_slots(tmp_path):
    from harness import retention_prune

    repo = make_repo(tmp_path)
    harness = repo / ".harness"
    retained = harness / ".publication-retained"
    retained.mkdir(parents=True, exist_ok=True)
    init_retained = {p.name for p in retained.iterdir()}

    # 5 task-replacement slots (default keep=3 keeps 3 newest: '5', '4', '3')
    s1 = _make_replacement_slot(retained, "1", 1_700_000_001)
    s2 = _make_replacement_slot(retained, "2", 1_700_000_002)
    s3 = _make_replacement_slot(retained, "3", 1_700_000_003)
    s4 = _make_replacement_slot(retained, "4", 1_700_000_004)
    s5 = _make_replacement_slot(retained, "5", 1_700_000_005)
    stage_a = _make_stage_slot(retained, "a")
    tx_committed = _make_tx_frame(retained, "b", "COMMITTED")
    tx_aborted = _make_tx_frame(retained, "c", "ABORTED")

    # Protected entries: non-terminal tx frame, unknown dir, symlink, FIFO, permission-probe
    tx_applying = _make_tx_frame(retained, "d", "APPLYING")
    unknown_dir = retained / "custom-user-data"
    unknown_dir.mkdir()
    (unknown_dir / "keep.txt").write_text("preserve\n", encoding="utf-8")
    outside_link = retained / f"stage-{'e' * 32}"
    outside_link.symlink_to(tmp_path / "outside-target")
    fifo_node = retained / "probe.fifo"
    os.mkfifo(fifo_node)
    perm_probe = retained / "permission-probe"
    perm_probe.mkdir()

    protected_before = {
        p.name: _identity(p) for p in (s3, s4, s5, tx_applying, unknown_dir, outside_link, fifo_node, perm_probe)
    }

    p1 = retention_prune.preview(harness)
    p2 = retention_prune.preview(harness)
    assert p1 == p2
    assert p1["reason"] == "READY"
    assert p1["phase"] == "preview"
    assert p1["mutation_started"] is False
    assert p1["plan_id"].startswith("retention-prune-plan/v1:")
    expected_candidates = init_retained | {s1.name, s2.name, stage_a.name, tx_committed.name, tx_aborted.name}
    assert set(p1["candidates"]) == expected_candidates
    assert set(p1["kept"]) == {s3.name, s4.name, s5.name}
    assert {item["name"] for item in p1["protected"]} == {
        tx_applying.name,
        unknown_dir.name,
        outside_link.name,
        fifo_node.name,
        perm_probe.name,
    }
    # Preview must be strictly read-only
    for path in (s1, s2, stage_a, tx_committed, tx_aborted):
        assert path.exists()

    # Mismatched plan_id must refuse with zero deletions
    wrong = retention_prune.apply(harness, "retention-prune-plan/v1:" + "0" * 64)
    assert wrong["reason"] == "PLAN_MISMATCH"
    assert wrong["phase"] == "refused"
    assert wrong["mutation_started"] is False
    assert s1.exists()

    # Apply exact plan_id
    applied = retention_prune.apply(harness, p1["plan_id"])
    assert applied["reason"] == "APPLIED"
    assert applied["phase"] == "complete"
    assert applied["mutation_started"] is True
    assert applied["counts"]["removed_slots"] == len(expected_candidates)
    assert applied["counts"]["removed_files"] > 0
    for path in (s1, s2, stage_a, tx_committed, tx_aborted):
        assert not path.exists()
    for p in (s3, s4, s5, tx_applying, unknown_dir, outside_link, fifo_node, perm_probe):
        assert _identity(p) == protected_before[p.name]

    # Second preview reports NOOP
    after = retention_prune.preview(harness)
    assert after["reason"] == "NOOP"
    assert after["candidates"] == []


def test_retention_prune_cli_handles_deep_nested_slots_and_readonly_dirs(tmp_path):
    repo = make_repo(tmp_path)
    harness = repo / ".harness"
    retained = harness / ".publication-retained"
    retained.mkdir(parents=True, exist_ok=True)
    init_retained = {p.name for p in retained.iterdir()}

    # Create a 16-level deep Russian-doll chain exceeding macOS PATH_MAX=1024 + read-only subdir
    root_slot = retained / f"task-replacement-{'1' * 32}"
    cursor = root_slot / "previous"
    cursor.mkdir(parents=True)
    cur_fd = os.open(cursor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for i in range(16):
            os.mkdir(".publication-retained", 0o700, dir_fd=cur_fd)
            r_fd = os.open(".publication-retained", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur_fd)
            slot_name = f"task-replacement-{i:032x}"
            os.mkdir(slot_name, 0o700, dir_fd=r_fd)
            s_fd = os.open(slot_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=r_fd)
            os.close(r_fd)
            os.mkdir("previous", 0o700, dir_fd=s_fd)
            nxt_fd = os.open("previous", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=s_fd)
            os.close(s_fd)
            os.close(cur_fd)
            cur_fd = nxt_fd
        os.mkdir("readonly-dir", 0o700, dir_fd=cur_fd)
        ro_fd = os.open("readonly-dir", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur_fd)
        try:
            f_fd = os.open("locked.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400, dir_fd=ro_fd)
            os.write(f_fd, b"deep locked payload\n")
            os.close(f_fd)
            os.fchmod(ro_fd, 0o500)
        finally:
            os.close(ro_fd)
    finally:
        os.close(cur_fd)

    preview = _run_cli(repo, "retention", "prune", "--keep", "0")
    assert preview.returncode == 0, preview.stderr
    plan = json.loads(preview.stdout)
    assert plan["reason"] == "READY"
    assert set(plan["candidates"]) == init_retained | {root_slot.name}

    apply_res = _run_cli(repo, "retention", "prune", "--apply", "--plan-id", plan["plan_id"], "--keep", "0")
    assert apply_res.returncode == 0, apply_res.stderr
    applied = json.loads(apply_res.stdout)
    assert applied["reason"] == "APPLIED"
    assert applied["counts"]["removed_slots"] == len(init_retained) + 1
    assert not root_slot.exists()


def test_retention_prune_refuses_pending_transactions_identity_drift_and_bad_args(tmp_path):
    from harness import retention_prune

    repo = make_repo(tmp_path)
    harness = repo / ".harness"
    retained = harness / ".publication-retained"
    retained.mkdir(parents=True, exist_ok=True)
    slot = _make_replacement_slot(retained, "9", 1_700_000_009)

    # Pending transaction blocks both preview and apply
    tx_dir = harness / ".transactions"
    tx_dir.mkdir(exist_ok=True)
    pending = tx_dir / "pending.json"
    pending.write_text('{"state":"APPLYING"}\n', encoding="utf-8")

    res_preview = _run_cli(repo, "retention", "prune", "--keep", "0")
    assert res_preview.returncode == 2
    assert json.loads(res_preview.stdout)["reason"] == "PENDING_PUBLICATION"
    assert slot.exists()

    pending.unlink()
    plan = retention_prune.preview(harness, keep=0)
    assert plan["reason"] == "READY"

    # Mutate candidate inode between preview and apply -> must refuse
    slot.rename(retained / "tmp-swap")
    new_slot = _make_replacement_slot(retained, "9", 1_700_000_009)
    drift = retention_prune.apply(harness, plan["plan_id"], keep=0)
    assert drift["reason"] == "PLAN_MISMATCH"
    assert drift["mutation_started"] is False
    assert new_slot.exists()

    # Invalid CLI arguments must refuse cleanly without echoing private tokens
    for bad_args in (
        ("retention", "prune", "--apply"),
        ("retention", "prune", "--plan-id", ""),
        ("retention", "prune", "--plan-id", "retention-prune-plan/v1:" + "0" * 64),
        ("retention", "prune", "--keep", "-1"),
        ("retention", "prune", "--SECRET-TOKEN-DO-NOT-ECHO"),
    ):
        bad = _run_cli(repo, *bad_args)
        assert bad.returncode == 2
        assert "SECRET-TOKEN-DO-NOT-ECHO" not in bad.stdout + bad.stderr
        assert json.loads(bad.stdout)["reason"] == "INVALID_ARGUMENTS"


def test_retention_prune_enforces_admission_symlinks_metadata_partial_and_stderr_isolation(
    tmp_path, monkeypatch, capsys
):
    from contextlib import contextmanager

    from harness import controlplane, retention_prune
    from harness.transaction_recovery import PublicationAdmissionError

    repo = make_repo(tmp_path)
    harness = repo / ".harness"
    retained = harness / ".publication-retained"
    retained.mkdir(parents=True, exist_ok=True)
    _make_replacement_slot(retained, "1", 1_700_000_001)

    # FND-001: publication_admission context manager is actually entered
    entered = []

    @contextmanager
    def failing_admission(_root):
        entered.append(True)
        raise PublicationAdmissionError("TRANSACTION_RECOVERY_REQUIRED: pending publication")
        yield

    with monkeypatch.context() as mp:
        mp.setattr(retention_prune, "publication_admission", failing_admission)
        blocked = retention_prune.apply(harness, "retention-prune-plan/v1:" + "0" * 64, keep=0)
        assert entered == [True]
        assert blocked["reason"] == "PENDING_PUBLICATION"

    # FND-001: unreadable 0o000 .transactions maps cleanly to PENDING_PUBLICATION
    tx_dir = harness / ".transactions"
    tx_dir.mkdir(exist_ok=True)
    os.chmod(tx_dir, 0o000)
    try:
        res_000 = _run_cli(repo, "retention", "prune", "--keep", "0")
        assert res_000.returncode == 2
        assert json.loads(res_000.stdout)["reason"] == "PENDING_PUBLICATION"
    finally:
        os.chmod(tx_dir, 0o700)

    # FND-003: ancestor symlink is refused without following into real_repo
    link_repo = tmp_path / "link-repo"
    link_repo.symlink_to(repo)
    sym_res = retention_prune.apply(link_repo / ".harness", "retention-prune-plan/v1:" + "0" * 64, keep=0)
    assert sym_res["reason"] == "HARNESS_ROOT_INVALID"

    # FND-004: candidate with 0o000 unreadable subdir is demoted to protected (UNINSPECTABLE_SUBTREE)
    unreadable_slot = _make_replacement_slot(retained, "2", 1_700_000_002)
    locked_sub = unreadable_slot / "previous" / "locked-sub"
    locked_sub.mkdir()
    os.chmod(locked_sub, 0o000)
    try:
        # FND-005: tampered/unknown metadata entries stay protected
        bool_stage = retained / f"stage-{'a' * 32}"
        bool_stage.mkdir()
        (bool_stage / "retained.json").write_text('{"version": true}', encoding="utf-8")

        sym_tx = _make_tx_frame(retained, "b", "COMMITTED")
        (sym_tx / "state-00000003.json").symlink_to(tmp_path / "nowhere")

        bad_ver_tx = retained / ("c" * 32)
        bad_ver_tx.mkdir()
        (bad_ver_tx / "active.json").write_text(
            json.dumps({"id": "c" * 32, "version": 99}), encoding="utf-8"
        )
        (bad_ver_tx / "state-00000001.json").write_text(
            json.dumps({"operation": {"id": "c" * 32, "state": "COMMITTED", "version": 99}, "sequence": 42, "version": 99}),
            encoding="utf-8",
        )

        p = retention_prune.preview(harness, keep=0)
        protected_map = {item["name"]: item["reason"] for item in p["protected"]}
        assert protected_map[unreadable_slot.name] == "UNINSPECTABLE_SUBTREE"
        assert bool_stage.name in protected_map
        assert sym_tx.name in protected_map
        assert bad_ver_tx.name in protected_map
        assert unreadable_slot.name not in p["candidates"]
    finally:
        os.chmod(locked_sub, 0o700)

    # FND-006: dir-only partial deletion reports phase="partial" and mutation_started=True
    empty_slot = retained / f"task-replacement-{'f' * 32}"
    (empty_slot / "previous").mkdir(parents=True)
    plan_empty = retention_prune.preview(harness, keep=0)
    assert empty_slot.name in plan_empty["candidates"]
    os.chmod(retained, 0o500)
    try:
        partial = retention_prune.apply(harness, plan_empty["plan_id"], keep=0)
    finally:
        os.chmod(retained, 0o700)
    assert partial["phase"] == "partial"
    assert partial["mutation_started"] is True
    assert partial["counts"]["removed_dirs"] >= 1

    # FND-008: sys.stderr=None does not corrupt JSON stdout on refusal
    with monkeypatch.context() as mp:
        mp.setattr(sys, "stderr", None)
        code = controlplane.render_retention_prune_refusal("INVALID_ARGUMENTS")
    assert code == 2
    stdout = capsys.readouterr().out.strip()
    assert json.loads(stdout)["reason"] == "INVALID_ARGUMENTS"

    # FND-009: invalid HARNESS_LOCK_DIR returns bounded JSON refusal without traceback
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src")
    env["HARNESS_LOCK_DIR"] = "../noncanonical-locks"
    bad_lock = subprocess.run(
        [sys.executable, "-m", "harness.cli", "retention", "prune"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_lock.returncode == 2
    assert "Traceback" not in bad_lock.stderr
    assert json.loads(bad_lock.stdout)["phase"] == "refused"

