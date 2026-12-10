"""A managed review session reports incomplete work instead of PASS."""

import json

from harness.cli import _review_batches, _review_session
from harness.review_session import Session, conclude, meter, switch_model


def _session():
    return Session(10, 2, 100, frozenset({"src/a.py"}), {"src/a.py"}, historical_obligations=("TASK-115",),
                   increment=("b1",))


def test_metered_cover_can_pass_and_exhaustion_cannot(tmp_path):
    session = _session()
    meter(session, seconds=1, calls=1, tokens=20)
    assert conclude(session, "PASS")["accepted_pass"] is True

    switch_model(session)
    switch_model(session)
    refused = conclude(session, "PASS")
    assert refused["verdict"] == "INCOMPLETE"
    assert refused["accepted_pass"] is False
    assert refused["partial_done"] is False
    assert refused["historical_obligations"] == ["TASK-115"]
    assert refused["enforcement"] == "managed-session-only"

    missing = _session()
    missing.reviewed_paths.clear()
    meter(missing, seconds=1, calls=1, tokens=1)
    assert conclude(missing, "PASS")["missing_paths"] == ["src/a.py"]

    document = {
        "budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100,
        "required_paths": ["src/a.py"], "reviewed_paths": ["src/a.py"],
        "usage": [{"seconds": 9, "calls": 3, "tokens": 1}], "verdict": "PASS",
        "historical_obligations": ["TASK-115"], "increment": ["b1"],
    }
    path = tmp_path / "session.json"
    path.write_text(json.dumps(document))
    assert _review_session(path) == 1


def test_batches_command_reports_affected_work_without_partial_done(tmp_path, capsys):
    document = {
        "batches": [
            {"id": "b1", "selector": "tests/test_a.py", "report": "reports/b1.json",
             "tests": ["tests/test_a.py::test_a"], "resources": ["port"]},
            {"id": "b2", "selector": "tests/test_b.py", "report": "reports/b2.json",
             "tests": ["tests/test_b.py::test_b"], "resources": ["port"]},
        ],
        "owners": {"tests/test_a.py::test_a": ["src/a.py"]},
        "changed": ["src/a.py"],
        "historical_obligations": ["TASK-115"],
        "passed": ["b1"],
    }
    path = tmp_path / "batches.json"
    path.write_text(json.dumps(document))
    assert _review_batches(path) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["rerun"] == ["b1"]
    assert body["serial_groups"] == [["b1", "b2"]]
    assert body["partial_done"] is False
    assert body["historical_obligations"] == ["TASK-115"]
    assert body["increment_complete"] is False


def test_review_session_and_batches_reject_symlinks_duplicate_keys_and_non_objects(
    tmp_path, capsys
):
    real = tmp_path / "real.json"
    real.write_text(
        json.dumps(
            {
                "budget_seconds": 10,
                "budget_calls": 2,
                "budget_tokens": 100,
                "required_paths": ["src/a.py"],
                "reviewed_paths": ["src/a.py"],
                "usage": [{"seconds": 1, "calls": 1, "tokens": 1}],
                "verdict": "PASS",
            }
        ),
        encoding="utf-8",
    )
    symlink = tmp_path / "link.json"
    symlink.symlink_to(real)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    nested = real_dir / "nested.json"
    nested.write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
    symlink_dir = tmp_path / "symlink_dir"
    symlink_dir.symlink_to(real_dir)
    via_symlink_dir = symlink_dir / "nested.json"

    duplicate = tmp_path / "dup.json"
    duplicate.write_text(
        '{"batches": [], "batches": [], "budget_seconds": 10, "budget_calls": 2, '
        '"budget_tokens": 100, "required_paths": [], "reviewed_paths": [], "usage": [], "verdict": "PASS"}',
        encoding="utf-8",
    )

    non_object = tmp_path / "list.json"
    non_object.write_text("[]", encoding="utf-8")

    non_finite = tmp_path / "nan.json"
    non_finite.write_text(
        '{"batches": [], "budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100, '
        '"required_paths": [], "reviewed_paths": [], "usage": [], "verdict": "PASS", "extra": NaN}',
        encoding="utf-8",
    )

    secret_malformed = tmp_path / "secret.json"
    secret_malformed.write_text(
        '{"batches": "TOP_SECRET_RAW_CONTENT_999", "receipts": ["TOP_SECRET_RAW_CONTENT_999"]}',
        encoding="utf-8",
    )

    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b'{"padding":"' + (b"x" * (16 * 1024 * 1024 + 32)) + b'"}')

    overflow_float = tmp_path / "overflow.json"
    overflow_float.write_text(
        '{"batches": [], "budget_seconds": 1e309, "budget_calls": 2, "budget_tokens": 100, '
        '"required_paths": [], "reviewed_paths": [], "usage": [], "verdict": "PASS"}',
        encoding="utf-8",
    )

    for fn in (_review_session, _review_batches):
        for candidate in (
            symlink,
            via_symlink_dir,
            duplicate,
            non_object,
            non_finite,
            overflow_float,
            secret_malformed,
            oversized,
        ):
            assert fn(candidate) == 2, (fn.__name__, candidate.name)
            captured = capsys.readouterr()
            assert captured.out == ""
            assert captured.err != ""
            assert "TOP_SECRET_RAW_CONTENT_999" not in captured.err

    for bad_session in (
        {"budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100, "required_paths": [], "verdict": []},
        {"budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100, "required_paths": [], "switches": "bad"},
        {"budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100, "required_paths": [], "switches": True},
        {"budget_seconds": 10, "budget_calls": 2, "budget_tokens": 100, "required_paths": [], "switches": -1},
    ):
        bad_path = tmp_path / "bad_session.json"
        bad_path.write_text(json.dumps(bad_session), encoding="utf-8")
        assert _review_session(bad_path) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err != ""

    import subprocess

    from harness.cli import main as cli_main

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    old_cwd = tmp_path.cwd()
    try:
        import os

        os.chdir(tmp_path)
        assert cli_main(["review", "session", "--file", str(symlink)]) == 2
        capsys.readouterr()
        assert cli_main(["review", "batches", "--file", str(via_symlink_dir)]) == 2
        capsys.readouterr()
    finally:
        os.chdir(old_cwd)
