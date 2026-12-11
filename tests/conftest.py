"""Shared pytest fixtures for Engineering Harness test suites."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from harness import workspace
from harness.init import init_harness


def _write_yaml(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-qm",
            "base",
        ],
        check=True,
    )
    init_harness(tmp_path)
    root = tmp_path / ".harness"
    from harness.test_scope import bind_scope_identity

    bind_scope_identity(root, "TASK-028")
    task = yaml.safe_load((root / "current-task.yaml").read_text(encoding="utf-8"))
    task["state"] = "CLASSIFIED"
    task["risk"] = {
        "level": "Q1",
        "profile": "FAST",
        "dimensions": {
            "scope": "low",
            "contract": "none",
            "data": "none",
            "authorization": "none",
            "security": "none",
            "concurrency": "none",
            "deployment": "none",
        },
        "escalation_history": [],
        "user_changes": {
            "paths": [],
            "fingerprint": workspace.protected_paths_fingerprint((), tmp_path),
        },
    }
    task["git"]["base_commit"] = workspace.git_head(tmp_path)
    task["scope"] = {
        "owned_paths": ["src/local.py"],
        "protected_user_paths": ["notes/user.md"],
    }
    # Persisted PASS is intentionally false: builder must use live preflight.
    task["gate"] = {"status": "PASS", "blocked_by": []}
    _write_yaml(root / "current-task.yaml", task)
    _write_yaml(root / "requirements.yaml", {"requirements": []})
    _write_yaml(root / "invariants.yaml", {"invariants": []})
    monkeypatch.chdir(tmp_path)
    return root
