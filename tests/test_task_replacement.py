"""Task replacement must retain opaque probes without reading or copying them."""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml
from test_cli_task_recovery import make_repo, run_cli, set_task_state

from harness import controlplane, task_replacement


def identity(path):
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_mode


def probe_tree(harness, name="acceptance-probes"):
    probe = harness / name
    nested = probe / "example" / "fifo-input" / ".harness"
    nested.mkdir(parents=True)
    fifo = nested / "artifact.yaml"
    os.mkfifo(fifo)
    (probe / "regular.txt").write_text("opaque fixture bytes\n")
    (probe / "outside-link").symlink_to(harness.parent / "unavailable")
    return probe, fifo


def retained_root(harness):
    roots = list((harness / ".publication-retained").glob("task-replacement-*/previous"))
    assert len(roots) == 1
    return roots[0]


def bare_harness(tmp_path):
    harness = tmp_path / ".harness"
    harness.mkdir()
    (harness / "current-task.yaml").write_text("old task\n")
    return harness


@pytest.mark.parametrize("opaque", ["acceptance-probes", "acceptance-artifacts"])
def test_replacement_copy_never_enters_root_opaque_probes(tmp_path, monkeypatch, opaque):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, opaque)
    before = identity(fifo)
    original_copytree = shutil.copytree

    def no_probe_copy(source, *args, **kwargs):
        assert not Path(source).is_relative_to(probe), "copy traversed opaque probe tree"
        return original_copytree(source, *args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", no_probe_copy)
    staged = task_replacement.replacement_workspace(harness)
    assert not (staged / opaque).exists()
    assert (staged / "current-task.yaml").read_text() == "old task\n"
    assert identity(fifo) == before


@pytest.mark.parametrize("relative", [
    "requirements.yaml", "evidence/input.pipe", "evidence/acceptance-probes/input.pipe",
    "evidence/acceptance-artifacts/input.pipe",
])
def test_canonical_and_nested_special_files_still_refuse(tmp_path, relative):
    harness = bare_harness(tmp_path)
    fifo = harness / relative
    fifo.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(fifo)
    before = identity(fifo)
    with pytest.raises(task_replacement.TaskReplacementError, match="TASK_REPLACEMENT_UNSUPPORTED_NODE"):
        task_replacement.replacement_workspace(harness)
    assert identity(fifo) == before
    assert (harness / "current-task.yaml").read_text() == "old task\n"
    assert not list(tmp_path.glob("..harness.replacement-*"))


def test_socket_in_allowlist_refuses_before_publish():
    import tempfile

    # AF_UNIX paths on macOS are limited to about 104 bytes.
    with tempfile.TemporaryDirectory(prefix="seh", dir="/tmp") as raw:
        _assert_socket_refused(Path(raw))


def _assert_socket_refused(root: Path) -> None:
    import socket

    harness = root / ".harness"
    harness.mkdir()
    (harness / "current-task.yaml").write_text("old task\n")
    (harness / "evidence").mkdir()
    path = harness / "evidence" / "c.sock"
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(os.fspath(path))
    before = identity(path)
    try:
        with pytest.raises(
            task_replacement.TaskReplacementError, match="TASK_REPLACEMENT_UNSUPPORTED_NODE"
        ):
            task_replacement.replacement_workspace(harness)
    finally:
        sock.close()
    assert identity(path) == before
    assert (harness / "current-task.yaml").read_text() == "old task\n"
    assert not list(root.glob("..harness.replacement-*"))


@pytest.mark.parametrize("opaque", ["acceptance-probes", "acceptance-artifacts"])
def test_publish_retains_original_probe_directory_and_child_inodes(tmp_path, capsys, opaque):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, opaque)
    relative = fifo.relative_to(probe)
    original = {name: identity(probe / name) for name in (".", str(relative), "regular.txt", "outside-link")}
    staged = task_replacement.replacement_workspace(harness)
    (staged / "current-task.yaml").write_text("new task\n")
    task_replacement._publish_replacement(harness, staged)
    old = retained_root(harness)
    kept = old / opaque
    assert {name: identity(kept / name) for name in original} == original
    assert stat.S_ISFIFO((kept / relative).lstat().st_mode)
    assert (kept / "regular.txt").read_text() == "opaque fixture bytes\n"
    assert (kept / "outside-link").is_symlink()
    assert not (harness / opaque).exists()
    assert (harness / "current-task.yaml").read_text() == "new task\n"
    assert str(old.relative_to(harness)) in capsys.readouterr().err


@pytest.mark.parametrize("opaque", ["acceptance-probes", "acceptance-artifacts"])
def test_failed_install_restores_original_probe_tree(tmp_path, monkeypatch, opaque):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, opaque)
    before = identity(fifo)
    staged = task_replacement.replacement_workspace(harness)
    original_replace = Path.replace

    def fail_install(source, destination):
        if source == staged:
            raise OSError("injected install failure")
        return original_replace(source, destination)

    monkeypatch.setattr(Path, "replace", fail_install)
    with pytest.raises(OSError, match="injected install failure"):
        task_replacement._publish_replacement(harness, staged)
    assert identity(fifo) == before
    assert (harness / "current-task.yaml").read_text() == "old task\n"
    assert not harness.with_name("..harness.backup").exists()


def test_retention_diagnostic_failure_does_not_fail_publication(tmp_path, monkeypatch):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness)
    relative = fifo.relative_to(probe)
    before = identity(fifo)
    staged = task_replacement.replacement_workspace(harness)

    class ClosedSink:
        def write(self, text):
            raise OSError("closed diagnostic sink")

    import sys
    monkeypatch.setattr(sys, "stderr", ClosedSink())
    task_replacement._publish_replacement(harness, staged)
    assert identity(retained_root(harness) / "acceptance-probes" / relative) == before


def committed_repo(tmp_path):
    repo = make_repo(tmp_path)
    subprocess.run([
        "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "fixture",
    ], cwd=repo, check=True)
    return repo


@pytest.mark.parametrize("opaque", ["acceptance-probes", "acceptance-artifacts"])
@pytest.mark.parametrize("operation", ["new", "recover", "escalate"])
def test_native_task_commands_preserve_opaque_fifo(tmp_path, operation, opaque):
    repo = committed_repo(tmp_path)
    harness = repo / ".harness"
    if operation == "escalate":
        classified = run_cli(repo, "task", "classify", "--level", "Q1", "--scope", "low",
                             "--contract", "none", "--data", "none", "--authorization", "none",
                             "--security", "none", "--concurrency", "none", "--deployment", "none")
        assert classified.returncode == 0, classified.stderr
        arguments = ("task", "escalate", "--level", "Q2", "--reason", "fixture")
    else:
        set_task_state(repo, "DONE" if operation == "new" else "IMPLEMENTING")
        arguments = ("task", operation, "TASK-005")
        if operation == "recover":
            arguments += ("--reason", "fixture")
    probe, fifo = probe_tree(harness, opaque)
    relative = fifo.relative_to(probe)
    before = identity(fifo)
    result = run_cli(repo, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    kept = retained_root(harness)
    assert identity(kept / opaque / relative) == before
    assert str(kept.relative_to(harness)) in result.stderr
    task = yaml.safe_load((harness / "current-task.yaml").read_text())
    if operation == "escalate":
        assert task["risk"]["level"] == "Q2"
    else:
        assert task["task"]["id"] == "TASK-005"


def test_native_new_retains_behavior_fixtures_without_copying(tmp_path):
    repo = committed_repo(tmp_path)
    set_task_state(repo, "DONE")
    harness = repo / ".harness"
    probe, fifo = probe_tree(harness, "behavior-fixtures")
    relative = fifo.relative_to(probe)
    before = {name: identity(probe / name) for name in (".", str(relative), "regular.txt", "outside-link")}
    result = run_cli(repo, "task", "new", "TASK-005")
    assert result.returncode == 0, result.stdout + result.stderr
    previous = retained_root(harness)
    kept = previous / "behavior-fixtures"
    assert {name: identity(kept / name) for name in before} == before
    assert (kept / "regular.txt").read_text() == "opaque fixture bytes\n"
    assert (kept / "outside-link").is_symlink()
    assert not (harness / "behavior-fixtures").exists()
    assert not (harness / "behavior-fixtures").is_symlink()
    assert yaml.safe_load((harness / "current-task.yaml").read_text())["task"]["id"] == "TASK-005"
    assert str(previous.relative_to(harness)) in result.stderr


def test_new_task_copy_never_traverses_root_behavior_fixtures(tmp_path, monkeypatch):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, "behavior-fixtures")
    before = identity(fifo)
    other = harness / "custom-data/behavior-fixtures/keep.txt"
    other.parent.mkdir(parents=True)
    other.write_text("keep unknown and nested data")
    (harness / "decisions").mkdir()
    (harness / "decisions/DEC-001.yaml").write_text("id: DEC-001\n")
    (harness / "history").mkdir()
    (harness / "history/note.txt").write_text("kept\n")
    (harness / "acceptance-scripts").mkdir()
    (harness / "acceptance-scripts/run.sh").write_text("echo probe\n")
    original_scandir = os.scandir

    def guarded_scandir(path):
        if isinstance(path, (str, os.PathLike)):
            assert not Path(path).absolute().is_relative_to(probe), "entered excluded root fixture tree"
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", guarded_scandir)
    staged = task_replacement.replacement_workspace(harness, new_task=True)
    assert not (staged / "behavior-fixtures").exists()
    assert not (staged / "custom-data").exists()
    assert not (staged / "acceptance-scripts").exists()
    assert (staged / "decisions/DEC-001.yaml").read_text() == "id: DEC-001\n"
    assert (staged / "history/note.txt").read_text() == "kept\n"
    assert (staged / "current-task.yaml").read_text() == "old task\n"
    assert identity(fifo) == before


@pytest.mark.parametrize("explicit", [False, True])
def test_default_replacement_still_copies_behavior_fixtures(tmp_path, explicit):
    harness = bare_harness(tmp_path)
    fixture = harness / "behavior-fixtures/needed.txt"
    fixture.parent.mkdir()
    fixture.write_text("same-task data")
    kwargs = {"new_task": False} if explicit else {}
    staged = task_replacement.replacement_workspace(harness, **kwargs)
    assert (staged / "behavior-fixtures/needed.txt").read_text() == "same-task data"
    assert fixture.read_text() == "same-task data"


@pytest.mark.parametrize("relative", ["requirements.yaml", "evidence/input.pipe", "evidence/behavior-fixtures/input.pipe"])
def test_new_task_mode_does_not_hide_canonical_or_nested_special_files(tmp_path, relative):
    harness = bare_harness(tmp_path)
    pipe = harness / relative
    pipe.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(pipe)
    before = identity(pipe)
    with pytest.raises(task_replacement.TaskReplacementError, match="TASK_REPLACEMENT_UNSUPPORTED_NODE"):
        task_replacement.replacement_workspace(harness, new_task=True)
    assert identity(pipe) == before
    assert (harness / "current-task.yaml").read_text() == "old task\n"
    assert not list(tmp_path.glob("..harness.replacement-*"))


@pytest.mark.parametrize("operation", ["recover", "escalate"])
def test_native_other_entrypoints_keep_behavior_fixture_copying(tmp_path, operation):
    repo = committed_repo(tmp_path)
    harness = repo / ".harness"
    fixture = harness / "behavior-fixtures/needed.txt"
    fixture.parent.mkdir()
    fixture.write_text("still needed by this operation")
    before = identity(fixture)
    if operation == "recover":
        set_task_state(repo, "IMPLEMENTING")
        args = ("task", "recover", "TASK-005", "--reason", "fixture")
    else:
        result = run_cli(repo, "task", "classify", "--level", "Q1", "--scope", "low", "--contract", "none", "--data", "none", "--authorization", "none", "--security", "none", "--concurrency", "none", "--deployment", "none")
        assert result.returncode == 0, result.stderr
        args = ("task", "escalate", "--level", "Q2", "--reason", "fixture")
    result = run_cli(repo, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fixture.read_text() == "still needed by this operation"
    previous = retained_root(harness)
    assert identity(previous / "behavior-fixtures/needed.txt") == before
    assert identity(fixture) != before


def test_new_task_exclusion_install_failure_restores_original_tree(tmp_path, monkeypatch):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, "behavior-fixtures")
    before = identity(fifo)
    staged = task_replacement.replacement_workspace(harness, new_task=True)
    original_replace = Path.replace

    def fail_install(source, destination):
        if source == staged:
            raise OSError("injected new-task install failure")
        return original_replace(source, destination)

    monkeypatch.setattr(Path, "replace", fail_install)
    with pytest.raises(OSError, match="new-task install failure"):
        task_replacement._publish_replacement(harness, staged)
    assert identity(fifo) == before
    assert (harness / "current-task.yaml").read_text() == "old task\n"
    assert not harness.with_name("..harness.backup").exists()


@pytest.mark.parametrize("kind", ["file", "fifo", "symlink"])
def test_native_new_keeps_root_fixture_entry_without_dereferencing(tmp_path, kind):
    repo = committed_repo(tmp_path)
    set_task_state(repo, "DONE")
    harness = repo / ".harness"
    entry = harness / "behavior-fixtures"
    if kind == "file":
        entry.write_text("task-local payload")
    elif kind == "fifo":
        os.mkfifo(entry)
    else:
        entry.symlink_to(repo / "unavailable")
    before = identity(entry)
    result = run_cli(repo, "task", "new", "TASK-005")
    assert result.returncode == 0, result.stdout + result.stderr
    assert identity(retained_root(harness) / entry.name) == before
    assert not entry.exists() and not entry.is_symlink()


@pytest.mark.parametrize("opaque", ["acceptance-probes", "behavior-fixtures"])
def test_native_new_retention_failure_keeps_original_at_backup(tmp_path, monkeypatch, capsys, opaque):
    repo = committed_repo(tmp_path)
    set_task_state(repo, "DONE")
    harness = repo / ".harness"
    probe, fifo = probe_tree(harness, opaque)
    relative = fifo.relative_to(harness)
    before = identity(fifo)
    monkeypatch.chdir(repo)

    def fail_retention(*args):
        raise OSError("injected retention failure")

    monkeypatch.setattr(task_replacement, "_retain_replaced_harness", fail_retention)
    assert controlplane.cmd_task_new("TASK-005", "fixture") == 2
    output = capsys.readouterr()
    assert "TASK_REPLACEMENT_FAILED" in output.err
    assert "OK: archived" not in output.out
    backup = harness.with_name("..harness.backup")
    assert identity(backup / relative) == before
    assert yaml.safe_load((harness / "current-task.yaml").read_text())["task"]["id"] == "TASK-005"


def test_sequential_replacements_flatten_retained_slots_and_emit_advisory(tmp_path, capsys):
    harness = bare_harness(tmp_path)
    probe, fifo = probe_tree(harness, "acceptance-probes")
    relative = fifo.relative_to(probe)
    original_fifo = identity(fifo)

    advisories: list[str] = []
    for index in range(1, 13):
        staged = task_replacement.replacement_workspace(harness, new_task=True)
        (staged / "current-task.yaml").write_text(f"task {index}\n", encoding="utf-8")
        task_replacement._publish_replacement(harness, staged)
        err = capsys.readouterr().err
        if "RETENTION_ADVISORY:" in err:
            advisories.append(err)

    retained = harness / ".publication-retained"
    top_slots = sorted(retained.glob("task-replacement-*"))
    assert len(top_slots) == 12
    for slot in top_slots:
        nested_ret = slot / "previous" / ".publication-retained"
        if nested_ret.exists():
            assert not list(nested_ret.glob("task-replacement-*")), f"nested slot left in {slot}"

    probe_matches = list(retained.glob("task-replacement-*/previous/acceptance-probes"))
    assert len(probe_matches) == 1
    assert identity(probe_matches[0] / relative) == original_fifo
    assert len(advisories) == 3  # fires at counts 10, 11, 12


def test_preexisting_nested_replacement_chain_is_flattened_on_next_publish(tmp_path):
    harness = bare_harness(tmp_path)
    deep = (
        harness
        / ".publication-retained"
        / f"task-replacement-{'a' * 32}"
        / "previous"
        / ".publication-retained"
        / f"task-replacement-{'b' * 32}"
        / "previous"
        / ".publication-retained"
        / f"task-replacement-{'c' * 32}"
        / "previous"
    )
    deep.mkdir(parents=True)
    probe, fifo = probe_tree(deep, "acceptance-probes")
    relative = fifo.relative_to(probe)
    original_fifo = identity(fifo)

    staged = task_replacement.replacement_workspace(harness, new_task=True)
    (staged / "current-task.yaml").write_text("flattened\n", encoding="utf-8")
    task_replacement._publish_replacement(harness, staged)

    retained = harness / ".publication-retained"
    top_names = {p.name for p in retained.glob("task-replacement-*")}
    assert len(top_names) == 4
    assert {f"task-replacement-{ch * 32}" for ch in ("a", "b", "c")} < top_names
    assert identity(retained / f"task-replacement-{'c' * 32}" / "previous" / "acceptance-probes" / relative) == original_fifo
    for slot in retained.glob("task-replacement-*"):
        nested = slot / "previous" / ".publication-retained"
        if nested.exists():
            assert not list(nested.glob("task-replacement-*"))


def test_flatten_error_never_fails_committed_replacement(tmp_path, monkeypatch):
    harness = bare_harness(tmp_path)
    staged = task_replacement.replacement_workspace(harness, new_task=True)
    (staged / "current-task.yaml").write_text("after\n", encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise OSError("injected hoist failure")

    monkeypatch.setattr(task_replacement, "_flatten_nested_retained", boom)
    task_replacement._publish_replacement(harness, staged)
    assert (harness / "current-task.yaml").read_text(encoding="utf-8") == "after\n"
    assert (retained_root(harness) / "current-task.yaml").read_text(encoding="utf-8") == "old task\n"


def test_advisory_with_none_or_broken_stderr_never_leaks_stdout_or_fails_replacement(
    tmp_path, monkeypatch, capsys
):
    import sys

    harness = bare_harness(tmp_path)
    retained = harness / ".publication-retained"
    retained.mkdir(parents=True, exist_ok=True)
    for i in range(10):
        (retained / f"task-replacement-{i:032x}" / "previous").mkdir(parents=True)

    staged = task_replacement.replacement_workspace(harness, new_task=True)
    (staged / "current-task.yaml").write_text("none stderr\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(sys, "stderr", None)
        task_replacement._publish_replacement(harness, staged)
    assert capsys.readouterr().out == ""
    assert (harness / "current-task.yaml").read_text(encoding="utf-8") == "none stderr\n"

    staged2 = task_replacement.replacement_workspace(harness, new_task=True)
    (staged2 / "current-task.yaml").write_text("object stderr\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(sys, "stderr", object())
        task_replacement._publish_replacement(harness, staged2)
    assert (harness / "current-task.yaml").read_text(encoding="utf-8") == "object stderr\n"


