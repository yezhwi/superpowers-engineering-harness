"""Release metadata must describe one publishable version."""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from email.parser import Parser
from pathlib import Path

from dependency_closure import ADAPTERS, ALLOWED, ENTRIES, assert_trusted_closure
from packaging.requirements import Requirement

REPO = Path(__file__).resolve().parent.parent


def test_declared_backend_compatibility_matches_real_metadata_build(tmp_path):
    """Break caught: declaration admits a backend that rejects actual project metadata."""
    project = tmp_path / 'project'
    project.mkdir()
    for name in ('pyproject.toml', 'LICENSE'):
        shutil.copy2(REPO / name, project / name)
    shutil.copytree(REPO / 'src', project / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.egg-info'))
    output = tmp_path / 'metadata'
    output.mkdir()
    script = '''
import importlib.metadata
print('HARNESS_BACKEND_VERSION=' + importlib.metadata.version('setuptools'), flush=True)
from setuptools.build_meta import prepare_metadata_for_build_wheel
print('HARNESS_DIST_INFO=' + prepare_metadata_for_build_wheel(__import__('sys').argv[1]), flush=True)
'''
    python = os.environ.get('HARNESS_PACKAGE_BACKEND_PYTHON', sys.executable)
    result = subprocess.run([python, '-I', '-c', script, str(output)], cwd=project,
                            capture_output=True, text=True, check=False, timeout=60)
    version = re.search(r'^HARNESS_BACKEND_VERSION=(\S+)$', result.stdout, re.MULTILINE)
    assert version, result.stdout + result.stderr  # Environment failures are not compatibility passes.
    configuration = tomllib.loads((project / 'pyproject.toml').read_text())
    requirement = next(Requirement(value) for value in configuration['build-system']['requires']
                       if Requirement(value).name == 'setuptools')
    admitted = requirement.specifier.contains(version.group(1), prereleases=True)
    assert result.returncode == 0 or not admitted, (
        f'Advertised backend setuptools=={version.group(1)} failed metadata generation:\n'
        + result.stdout + result.stderr
    )
    if result.returncode == 0:
        dist_info = re.search(r'^HARNESS_DIST_INFO=(\S+)$', result.stdout, re.MULTILINE)
        assert dist_info, result.stdout
        metadata = Parser().parsestr((output / dist_info.group(1) / 'METADATA').read_text())
        assert metadata['Name'] == 'superpowers-engineering-harness' and metadata['Version'] == '0.4.0'
        assert metadata['License-Expression'] == 'Apache-2.0'
    print(f'Backend setuptools=={version.group(1)} admitted={admitted} metadata_exit={result.returncode}')


def test_candidate_metadata_and_upgrade_guide():
    expected = "0.4.0"
    assert (
        tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
        == expected
    )
    assert json.loads((REPO / "package.json").read_text())["version"] == expected
    changelog = (REPO / "CHANGELOG.md").read_text()
    candidate = changelog.split("## 0.3.2\n", 1)[0]
    assert f"## {expected}\n\nUnreleased" in candidate
    guide = 'docs/upgrade-v0.4.0.md'
    assert guide in candidate
    assert guide in json.loads((REPO / 'package.json').read_text())['files']
    text = (REPO / guide).read_text(encoding='utf-8')
    for marker in ('minimum_reader: 0.3.2', 'harness-storage-layout/v1', 'Plan v3', 'Rollback'):
        assert marker in text


def test_v030_release_notes_cover_architecture_p0_p1_p2_without_claims():
    changelog = (REPO / "CHANGELOG.md").read_text()
    unreleased, remainder = changelog.split("## 0.3.0", 1)
    release = remainder.split("## 0.2.10", 1)[0]

    assert unreleased.split("## 0.4.0", 1)[0].strip() == "# Changelog\n\n## Unreleased"
    assert "## 0.3.2" in unreleased
    assert "## 0.3.1" in unreleased
    for phrase in (
        "Architecture Scope Gate P0",
        "four-layer Git attribution",
        "Alignment seal v2",
        "FAST/Q1 and mode off",
        "Architecture Context Projection P1",
        "Architecture Evaluation P2",
        "No measured benchmark improvement is claimed",
    ):
        assert phrase in release


def test_npm_and_python_package_metadata_describe_same_license_and_source():
    package = json.loads((REPO / "package.json").read_text())
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]

    assert package["license"] == project["license"] == "Apache-2.0"
    assert package["author"] == {"name": "Yezhiwei"}
    assert package["repository"] == {
        "type": "git",
        "url": "git+https://github.com/yezhwi/superpowers-engineering-harness.git",
    }
    assert package["homepage"] == (
        "https://github.com/yezhwi/superpowers-engineering-harness#readme"
    )
    assert package["bugs"] == {
        "url": "https://github.com/yezhwi/superpowers-engineering-harness/issues"
    }
    assert "Pi skills" in package["description"]
    assert "Harness CLI" in package["description"]
    assert "docs/Superpowers-Engineering-Harness-v0.3.0-Architecture-Scope-and-Drift-Design.md" in package["files"]
    assert "docs/superpowers/reports/v030-architecture-benchmark-template.md" in package["files"]
    assert (REPO / "LICENSE").read_text().startswith("Apache License\nVersion 2.0")


def test_v027_release_notes_document_diagnosability():
    changelog = (REPO / "CHANGELOG.md").read_text()
    release = changelog.split("## 0.2.4", 1)[0]
    for phrase in ("Observability Contract", "DIAG Finding", "Q2/Q3", "non-goals"):
        assert phrase in release


def test_v027_release_notes_include_installation_and_boundaries():
    changelog = (REPO / "CHANGELOG.md").read_text()
    release = changelog.split("## 0.2.5", 1)[0]
    assert "git:github.com/yezhwi/superpowers-engineering-harness@v0.2.7" in release
    assert "diagnosability" in release.lower()
    for phrase in (
        "logger SDK",
        "OpenTelemetry",
        "automatic log insertion",
        "universal source scanning",
    ):
        assert phrase in release


def test_v032_release_notes_and_packaged_compatibility_docs():
    changelog = (REPO / "CHANGELOG.md").read_text()
    release = changelog.split("## 0.3.2\n", 1)[1].split("## 0.3.1", 1)[0]
    for phrase in (
        "exit 3", "prefix", "TEST_SCOPE_AUDIT_INVALID", "MIGRATE",
        "RETIRE", "REBIND", "cross-HEAD", "80", "N=100",
    ):
        assert phrase in release
    package = json.loads((REPO / "package.json").read_text())
    for name in (
        "docs/test-scope-migration.md",
        "docs/2026-10-14-context-evidence-collection-efficiency-spec.md",
        "docs/superpowers/reports/v032-context-efficiency.md",
    ):
        assert name in package["files"]
        assert (REPO / name).is_file()
    for name in ("README.md", "README.zh-CN.md"):
        text = (REPO / name).read_text()
        assert "docs/test-scope-migration.md" in text
        assert "docs/superpowers/reports/v032-context-efficiency.md" in text
        assert "PROFILE_WRITE_FAILED_CONTEXT_PUBLISHED" in text


def test_python_npm_and_changelog_versions_match():
    """Break caught: npm or changelog release version drifts from Python package."""
    python_version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"][
        "version"
    ]
    npm_version = json.loads((REPO / "package.json").read_text())["version"]
    changelog = (REPO / "CHANGELOG.md").read_text()

    assert npm_version == python_version
    assert re.search(rf"^## {re.escape(python_version)}$", changelog, re.MULTILINE)


def test_pyproject_declares_pytest_and_ruff_baseline_and_src_is_lint_clean():
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    pytest_opts = config.get("tool", {}).get("pytest", {}).get("ini_options", {})
    assert pytest_opts.get("pythonpath") == ["src", "tests"]
    assert pytest_opts.get("testpaths") == ["tests"]
    dev_deps = config["project"]["optional-dependencies"]["dev"]
    assert any(dep.startswith("pytest") for dep in dev_deps)
    assert any(dep.startswith("ruff") for dep in dev_deps)
    ruff_lint = config.get("tool", {}).get("ruff", {}).get("lint", {})
    assert {"BLE001", "E9", "F", "I", "W"} <= set(ruff_lint.get("select", []))

    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "BLE001,E9,F,I,W", "src"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr


def test_root_skill_parity_and_no_stray_leading_space_or_empty_legacy_dirs():
    assert (REPO / "SKILL.md").read_bytes() == (
        REPO / "skills" / "engineering-harness" / "SKILL.md"
    ).read_bytes()
    stray = [
        entry.name
        for entry in REPO.iterdir()
        if entry.name.startswith(" ")
        or (entry.name in {"schemas", "templates"} and entry.is_dir() and not any(entry.iterdir()))
    ]
    assert stray == []


def test_github_actions_ci_workflow_and_src_utf8_text_io_discipline():
    import ast

    import yaml

    workflow_path = REPO / ".github" / "workflows" / "ci.yml"
    assert workflow_path.is_file()
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict) and "jobs" in workflow
    raw_workflow = workflow_path.read_text(encoding="utf-8")
    assert "macos-" in raw_workflow
    assert "setuptools>=77.0.3" in raw_workflow
    assert "wheel" in raw_workflow
    assert "--no-build-isolation" in raw_workflow
    assert "ruff check" in raw_workflow
    assert "pytest" in raw_workflow
    assert "test_wheel_isolation.py" in raw_workflow
    assert "test_execution_capture.py" in raw_workflow
    assert "test_container_pytest.py" in raw_workflow
    assert "test_classification_body_io_is_not_relabelled_as_teardown" in raw_workflow
    assert "workflow_dispatch" in workflow.get("on", workflow.get(True, {}))
    regression = workflow["jobs"]["regression"]
    assert regression["if"] == "github.event_name == 'workflow_dispatch'"
    checkout = next(step for step in regression["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout.get("with", {}).get("fetch-depth") == 0

    missing_utf8 = []
    for path in sorted((REPO / "src" / "harness").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"read_text", "write_text"}
            ):
                if isinstance(node.func.value, ast.Name) and node.func.value.id == "source_access":
                    continue
                pos_limit = 2 if node.func.attr == "write_text" else 1
                has_enc = (
                    any(kw.arg == "encoding" for kw in node.keywords)
                    or len(node.args) >= pos_limit
                )
                if not has_enc:
                    missing_utf8.append(f"{path.relative_to(REPO)}:{node.lineno}: {node.func.attr}")
    assert missing_utf8 == []


def test_macos_only_package_metadata_and_zero_cross_platform_runtime_shims():
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = json.loads((REPO / "package.json").read_text(encoding="utf-8"))
    assert "Operating System :: MacOS" in pyproject.get("classifiers", [])
    assert package.get("os") == ["darwin"]

    forbidden_tokens = (
        "os.name",
        "msvcrt",
        "XDG_RUNTIME_DIR",
        "kubectl.exe",
        "npm.cmd",
        'getattr(os, "O_NOFOLLOW"',
        "getattr(os, 'O_NOFOLLOW'",
        'getattr(os, "O_DIRECTORY"',
        "getattr(os, 'O_DIRECTORY'",
        'hasattr(os, "geteuid"',
        "hasattr(os, 'geteuid'",
    )
    leaked = []
    for path in sorted((REPO / "src" / "harness").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            for token in forbidden_tokens:
                if token in line:
                    leaked.append(f"{path.relative_to(REPO)}:{lineno}: {token}")
    assert leaked == []


def test_layer0_foundation_dag_publication_core_and_private_seam_encapsulation():
    import ast

    src_root = REPO / "src" / "harness"
    assert (src_root / "errors.py").is_file()
    assert (src_root / "publication_core.py").is_file()

    from harness.context.model import ContextBuildError as ModelContextBuildError
    from harness.errors import ContextBuildError

    assert ContextBuildError is ModelContextBuildError
    assert "errors" in ALLOWED and "errors" not in ADAPTERS
    assert "publication_core" in ALLOWED and "publication_core" in ADAPTERS
    assert_trusted_closure(src_root)

    def _is_positive_type_checking_guard(test_node: ast.AST) -> bool:
        if isinstance(test_node, ast.Name):
            return test_node.id == "TYPE_CHECKING"
        if isinstance(test_node, ast.Attribute):
            return test_node.attr == "TYPE_CHECKING"
        return False

    def runtime_harness_imports(
        file_path: Path, *, source_override: str | None = None
    ) -> set[str]:
        source = (
            file_path.read_text(encoding="utf-8")
            if source_override is None
            else source_override
        )
        tree = ast.parse(source, filename=str(file_path))
        pkg_parts = ["harness", *file_path.relative_to(src_root).with_suffix("").parts[:-1]]
        imports: set[str] = set()

        def _is_harness_submodule(dotted: str) -> bool:
            if not dotted.startswith("harness."):
                return False
            rel = Path(*dotted.removeprefix("harness.").split("."))
            return (src_root / f"{rel.as_posix()}.py").is_file() or (
                src_root / rel / "__init__.py"
            ).is_file()

        def walk_node(node: ast.AST) -> None:
            if isinstance(node, ast.If):
                walk_node(node.test)
                if _is_positive_type_checking_guard(node.test):
                    for child in node.orelse:
                        walk_node(child)
                    return
                if (
                    isinstance(node.test, ast.UnaryOp)
                    and isinstance(node.test.op, ast.Not)
                    and _is_positive_type_checking_guard(node.test.operand)
                ):
                    for child in node.body:
                        walk_node(child)
                    return
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "harness" or alias.name.startswith("harness."):
                        imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                target: str | None = None
                if node.level:
                    base = ".".join(pkg_parts[: len(pkg_parts) - (node.level - 1)])
                    target = f"{base}.{node.module}" if node.module else base
                elif node.module and (
                    node.module == "harness" or node.module.startswith("harness.")
                ):
                    target = node.module
                if target is not None:
                    imports.add(target)
                    for alias in node.names:
                        candidate = f"{target}.{alias.name}"
                        if alias.name != "*" and _is_harness_submodule(candidate):
                            imports.add(candidate)

            for child in ast.iter_child_nodes(node):
                walk_node(child)

        walk_node(tree)
        return imports

    # Verify AST scanner catches package-level ImportFrom and nested except/finally/match/not-TYPE_CHECKING
    synthetic = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from harness import architecture_gate\n"
        "if not TYPE_CHECKING:\n"
        "    from . import controlplane\n"
        "try:\n"
        "    pass\n"
        "except RuntimeError:\n"
        "    from harness.context import model\n"
        "finally:\n"
        "    match 1:\n"
        "        case _:\n"
        "            from harness import quality_gate\n"
    )
    detected = runtime_harness_imports(
        src_root / "publication_core.py", source_override=synthetic
    )
    assert "harness.architecture_gate" not in detected
    assert {
        "harness.controlplane",
        "harness.context.model",
        "harness.quality_gate",
    } <= detected

    assert runtime_harness_imports(src_root / "errors.py") == set()
    assert runtime_harness_imports(src_root / "publication_fs.py") == set()
    assert runtime_harness_imports(src_root / "publication_core.py") <= {
        "harness",
        "harness.publication_fs",
    }
    assert not any(
        dep.startswith("harness.context")
        or dep in {"harness.quality_gate", "harness.workspace", "harness.controlplane"}
        for dep in runtime_harness_imports(src_root / "schema_resources.py")
    )
    assert "harness.context.model" not in runtime_harness_imports(src_root / "source_access.py")
    assert runtime_harness_imports(src_root / "context" / "model.py") <= {"harness.errors"}

    encapsulated_private = {
        "_locked",
        "_pending_paths",
        "_open_child",
        "_identity",
        "_observe",
        "_write_new",
        "_unsupported",
        "_resources",
        "_relative",
    }
    owning_module_aliases = {
        "publication_journal",
        "transaction_recovery",
        "publication_fs",
        "publication_core",
        "journal",
        "core",
        "fs",
    }
    private_leaks = []
    for path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                hit = sorted({alias.name for alias in node.names} & encapsulated_private)
                if hit:
                    private_leaks.append(f"{path.relative_to(REPO)}:{node.lineno}: {hit}")
            elif (
                isinstance(node, ast.Attribute)
                and node.attr in encapsulated_private
                and isinstance(node.value, ast.Name)
                and node.value.id in owning_module_aliases
            ):
                private_leaks.append(
                    f"{path.relative_to(REPO)}:{node.lineno}: {node.value.id}.{node.attr}"
                )
    assert private_leaks == []


def test_source_scope_denies_telemetry_lock_inside_scope_when_cwd_is_outside(
    tmp_path, monkeypatch
):
    import pytest

    from harness import source_access
    from harness.errors import ContextBuildError
    from harness.telemetry_lock import telemetry_lock

    outside_cwd = tmp_path / "outside-cwd"
    outside_cwd.mkdir()
    repo_root = tmp_path / "repo"
    harness_dir = repo_root / ".harness"
    harness_dir.mkdir(parents=True)
    rogue_locks = harness_dir / "rogue-locks"

    monkeypatch.chdir(outside_cwd)
    monkeypatch.setenv("HARNESS_LOCK_DIR", str(rogue_locks))
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        with source_access.source_scope(repo_root, allowed=()):
            with telemetry_lock(harness_dir):
                pass
    assert not rogue_locks.exists()

    symlink_lock_dir = outside_cwd / "lock-link"
    rogue_target = harness_dir / "symlinked-locks"
    rogue_target.mkdir()
    symlink_lock_dir.symlink_to(rogue_target)
    monkeypatch.setenv("HARNESS_LOCK_DIR", str(symlink_lock_dir))
    with pytest.raises(ContextBuildError, match="CONTEXT_REFERENCE_BROKEN"):
        with source_access.source_scope(repo_root, allowed=()):
            with telemetry_lock(harness_dir):
                pass
    assert list(rogue_target.iterdir()) == []


def test_publication_core_and_journal_seams_reject_non_basename_traversal(tmp_path):
    import os

    import pytest

    from harness import (
        publication_core,
        publication_fs,
        publication_journal,
        transaction,
    )

    dir_fd = publication_fs.open_directory(tmp_path)
    try:
        bad_names = ("", ".", "..", "../escape", "/etc/hosts", "a/b", "a\\b", "a\x00b")
        for bad in bad_names:
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_core.child_identity(dir_fd, bad)
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_core.observe_regular_file(
                    dir_fd, bad, conflict_error=lambda: OSError("conflict")
                )
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_core.read_canonical_json(
                    dir_fd, bad, conflict_error=lambda: OSError("conflict")
                )
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_core.write_exclusive_json(dir_fd, bad, {"ok": True})
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_core.open_child_directory(dir_fd, bad)
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_journal.child_identity(dir_fd, bad)
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_journal.observe_member(dir_fd, bad)
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_journal.write_exclusive_json(dir_fd, bad, {"ok": True})
            with pytest.raises(ValueError, match="PUBLICATION_NAME_INVALID"):
                publication_journal.open_child_directory(dir_fd, bad)

        for bad_parent in (Path("/etc"), Path(".."), Path("../escape"), Path("a/../b")):
            with pytest.raises(ValueError, match="PUBLICATION_"):
                publication_core.open_parent_directory(dir_fd, bad_parent)

        same_fd = publication_core.open_parent_directory(dir_fd, Path("."))
        os.close(same_fd)
    finally:
        os.close(dir_fd)

    root = tmp_path / ".harness"
    (root / ".staging").mkdir(parents=True)
    with pytest.raises(ValueError):
        transaction._retain_stage(root, root / ".staging" / "..")
    assert not (root / ".publication-retained").exists()


def test_all_encapsulated_module_monkeypatch_aliases_intercept_migrated_callers(
    tmp_path, monkeypatch
):
    from harness import publication_fs, transaction_recovery
    from harness.storage import experiments, journal

    calls: list[str] = []

    monkeypatch.setattr(
        transaction_recovery, "_locked", lambda root: calls.append("locked")
    )
    transaction_recovery.require_publication_lock(tmp_path)
    assert calls == ["locked"]

    monkeypatch.setattr(
        transaction_recovery,
        "_pending_paths",
        lambda root: (calls.append("pending") or []),
    )
    assert transaction_recovery.pending_publication_paths(tmp_path) == []
    assert calls == ["locked", "pending"]

    monkeypatch.setattr(
        publication_fs,
        "_unsupported",
        lambda code=0: (
            calls.append("unsupported")
            or publication_fs.PublicationUnsupported(code, "INTERCEPTED")
        ),
    )
    err = publication_fs.unsupported_publication(45)
    assert "INTERCEPTED" in str(err)
    assert calls == ["locked", "pending", "unsupported"]

    from contextlib import contextmanager

    @contextmanager
    def fake_resources():
        calls.append("resources")
        yield "fake-stack"

    monkeypatch.setattr(journal, "_resources", fake_resources)
    with journal.managed_resources() as stack:
        assert stack == "fake-stack"
    assert calls == ["locked", "pending", "unsupported", "resources"]

    monkeypatch.setattr(
        journal,
        "_relative",
        lambda value: (calls.append(f"relative:{value}") or Path(value)),
    )
    assert experiments.validate_relative_path("a/b") == Path("a/b")
    assert calls == ["locked", "pending", "unsupported", "resources", "relative:a/b"]


def test_quality_gate_and_cli_modular_complexity_and_monkeypatch_seams():
    import ast

    from harness import cli, quality_gate
    from harness.storage.migration import reader_identity

    src_root = REPO / "src" / "harness"
    assert (src_root / "cli_parser.py").is_file()
    assert "cli_parser.py" in reader_identity()["modules"]

    def resolved_harness_submodules(
        file_path: Path, *, source_override: str | None = None
    ) -> set[str]:
        source = (
            file_path.read_text(encoding="utf-8")
            if source_override is None
            else source_override
        )
        tree = ast.parse(source, filename=str(file_path))
        pkg_parts = [
            "harness",
            *file_path.relative_to(src_root).with_suffix("").parts[:-1],
        ]
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "harness" or alias.name.startswith("harness."):
                        found.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                target: str | None = None
                if node.level:
                    base = ".".join(pkg_parts[: len(pkg_parts) - (node.level - 1)])
                    target = f"{base}.{node.module}" if node.module else base
                elif node.module and (
                    node.module == "harness" or node.module.startswith("harness.")
                ):
                    target = node.module
                if target is not None:
                    found.add(target)
                    for alias in node.names:
                        if alias.name != "*":
                            found.add(f"{target}.{alias.name}")
        return found

    assert {"harness.cli", "harness.cli_parser"} <= resolved_harness_submodules(
        src_root / "quality_gate.py",
        source_override="from . import cli\nfrom harness import cli_parser\n",
    )
    for mod_name in sorted(ALLOWED - set(ADAPTERS)):
        mod_file = src_root / (mod_name.replace(".", "/") + ".py")
        if mod_file.is_file():
            assert not (
                {"harness.cli", "harness.cli_parser"}
                & resolved_harness_submodules(mod_file)
            ), f"{mod_name} must not import CLI modules"

    def c901_cc(target_node: ast.AST) -> int:
        score = 1

        def visit_children(parent: ast.AST, *, is_root_class: bool = False) -> None:
            nonlocal score
            for child in ast.iter_child_nodes(parent):
                if is_root_class and isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    continue
                if isinstance(
                    child,
                    (
                        ast.If,
                        ast.For,
                        ast.AsyncFor,
                        ast.While,
                        ast.ExceptHandler,
                        ast.IfExp,
                    ),
                ):
                    score += 1
                elif isinstance(child, (ast.With, ast.AsyncWith)):
                    score += len(child.items)
                elif isinstance(child, ast.BoolOp):
                    score += len(child.values) - 1
                elif isinstance(child, ast.comprehension):
                    score += 1 + len(child.ifs)
                elif isinstance(child, ast.Match):
                    score += len(child.cases)
                visit_children(child, is_root_class=False)

        visit_children(target_node, is_root_class=isinstance(target_node, ast.ClassDef))
        return score

    def collect_scope_ccs(
        file_path: Path, *, source_override: str | None = None
    ) -> dict[str, int]:
        source = (
            file_path.read_text(encoding="utf-8")
            if source_override is None
            else source_override
        )
        tree = ast.parse(source, filename=str(file_path))
        scores: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                key = f"{node.name}@{node.lineno}"
                scores[key] = c901_cc(node)
        return scores

    # Synthetic guard: nested closures and inline class bodies count toward enclosing CC
    nested_sample = (
        "def outer(x):\n"
        "    def inner(y):\n"
        "        if y and y > 1:\n"
        "            return 1\n"
        "        return 0\n"
        "    class Local:\n"
        "        if x:\n"
        "            val = 1\n"
        "    return inner(x)\n"
    )
    sample_ccs = collect_scope_ccs(
        src_root / "quality_gate.py", source_override=nested_sample
    )
    assert sample_ccs["outer@1"] == 4
    assert sample_ccs["Local@6"] == 2

    gate_ccs = collect_scope_ccs(src_root / "quality_gate.py")
    eval_ccs = [cc for name, cc in gate_ccs.items() if name.startswith("_evaluate_gate@")]
    assert eval_ccs and max(eval_ccs) <= 12, f"_evaluate_gate CC too high: {eval_ccs}"
    over_gate = {k: v for k, v in gate_ccs.items() if v > 32}
    assert over_gate == {}, f"quality_gate.py scopes exceed CC 32: {over_gate}"

    cli_ccs = collect_scope_ccs(src_root / "cli.py")
    main_ccs = [cc for name, cc in cli_ccs.items() if name.startswith("_main@")]
    assert main_ccs and max(main_ccs) <= 15, f"cli._main CC too high: {main_ccs}"
    over_cli = {k: v for k, v in cli_ccs.items() if v > 25}
    assert over_cli == {}, f"cli.py scopes exceed CC 25: {over_cli}"

    parser_ccs = collect_scope_ccs(src_root / "cli_parser.py")
    over_parser = {k: v for k, v in parser_ccs.items() if v > 25}
    assert over_parser == {}, f"cli_parser.py scopes exceed CC 25: {over_parser}"

    for attr in (
        "_evaluate_gate",
        "_append_live_alignment_drift",
        "_load_yaml",
        "assess_gate",
        "run_fast_gate",
        "git_head",
        "load_plan_artifacts",
        "snapshot",
        "validate_evidence",
    ):
        assert hasattr(quality_gate, attr), f"missing quality_gate.{attr}"
    for attr in (
        "main",
        "_main",
        "find_git_root",
        "_HarnessArgumentParser",
        "_PruneArgumentParser",
        "_VALID_EVIDENCE_TYPES",
        "_REPORTED_TRIGGERS",
    ):
        assert hasattr(cli, attr), f"missing cli.{attr}"


def test_cli_module_monkeypatch_seams_intercept_parser_and_choices(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from harness import cli

    parser_inits: list[str] = []

    class PatchedParser(cli._HarnessArgumentParser):
        def __init__(self, *args, **kwargs):
            parser_inits.append(kwargs.get("prog", ""))
            super().__init__(*args, **kwargs)

    captured_calls: list[tuple] = []
    fake_cp = SimpleNamespace(
        cmd_evidence=lambda *args: (captured_calls.append(("evidence", args[0])) or 0),
        cmd_context=lambda *args, **kwargs: (
            captured_calls.append(("context", kwargs.get("trigger"))) or 0
        ),
        cmd_evidence_plan=lambda *args, **kwargs: (
            captured_calls.append(("plan", args[0])) or 0
        ),
    )

    monkeypatch.setattr(cli, "_HarnessArgumentParser", PatchedParser)
    monkeypatch.setattr(
        cli, "_VALID_EVIDENCE_TYPES", (*cli._VALID_EVIDENCE_TYPES, "custom_probe")
    )
    monkeypatch.setattr(
        cli, "_REPORTED_TRIGGERS", (*cli._REPORTED_TRIGGERS, "CUSTOM_TRIGGER")
    )
    monkeypatch.setattr(cli, "find_git_root", lambda _start: tmp_path)
    monkeypatch.setattr(cli, "_controlplane", lambda: fake_cp)

    assert cli.main(["evidence", "plan", "--json"]) == 0
    assert (
        cli.main(["evidence", "run", "--type", "custom_probe", "--command", "true"])
        == 0
    )
    assert (
        cli.main(["context", "expand", "--trigger", "CUSTOM_TRIGGER", "--reason", "r"])
        == 0
    )
    assert "harness evidence plan" in parser_inits
    assert "harness" in parser_inits
    assert captured_calls == [
        ("plan", True),
        ("evidence", "custom_probe"),
        ("context", "CUSTOM_TRIGGER"),
    ]


def test_controlplane_domain_decomposition_harness_root_seam_and_monkeypatch_hub(
    tmp_path, monkeypatch
):
    import ast
    from contextlib import contextmanager

    from harness import controlplane
    from harness.storage.migration import reader_identity

    src_root = REPO / "src" / "harness"
    cp_path = src_root / "controlplane.py"
    assert cp_path.is_file()
    cp_lines = cp_path.read_text(encoding="utf-8").splitlines()
    assert len(cp_lines) < 700, f"controlplane.py too large: {len(cp_lines)} LOC"

    expected_command_modules = (
        "commands/__init__.py",
        "commands/_common.py",
        "commands/alignment_contracts.py",
        "commands/findings_contracts.py",
        "commands/lifecycle_transitions.py",
        "commands/plan_architecture.py",
        "commands/reviews_evidence.py",
        "commands/tasks_impact.py",
    )
    reader_modules = set(reader_identity()["modules"])
    for rel in expected_command_modules:
        mod_path = src_root / rel
        assert mod_path.is_file(), f"missing {rel}"
        text = mod_path.read_text(encoding="utf-8")
        line_count = len(text.splitlines())
        assert line_count < 950, f"{rel} too large: {line_count} LOC"
        assert "def _load(" not in text
        lowered = text.lower()
        assert "gitlab.com" not in lowered
        assert "glab " not in lowered
        assert "issues.close" not in lowered
        assert rel in reader_modules, f"{rel} missing from reader_identity"

    for mod_name in sorted(ALLOWED - set(ADAPTERS)):
        mod_file = src_root / (mod_name.replace(".", "/") + ".py")
        if mod_file.is_file():
            src_txt = mod_file.read_text(encoding="utf-8")
            tree = ast.parse(src_txt, filename=str(mod_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    names = {a.name for a in node.names}
                    assert "controlplane" not in mod and "commands" not in mod
                    if mod in {"", "harness"}:
                        assert not ({"controlplane", "commands"} & names)

    # Zero scattered Path(".harness") calls across controlplane.py and commands/*.py,
    # and _cmd_gate_convergence in controlplane.py remains sole DECISION:/convergence authority.
    assert hasattr(controlplane, "harness_root")
    assert controlplane.harness_root() == Path(".harness")

    hardcoded_roots: list[str] = []
    decision_emitters: set[str] = set()
    convergence_mutators: set[str] = set()
    for check_path in (
        cp_path,
        *(src_root / rel for rel in expected_command_modules),
    ):
        tree = ast.parse(
            check_path.read_text(encoding="utf-8"), filename=str(check_path)
        )
        for node in ast.walk(tree):
            is_path_call = isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id == "Path")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "Path")
            )
            if (
                is_path_call
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and (
                    node.args[0].value == ".harness"
                    or node.args[0].value.startswith(".harness/")
                )
            ):
                hardcoded_roots.append(
                    f"{check_path.relative_to(REPO)}:{node.lineno}"
                )
            if isinstance(node, ast.FunctionDef):
                for subnode in ast.walk(node):
                    if (
                        isinstance(subnode, ast.Constant)
                        and isinstance(subnode.value, str)
                        and "DECISION:" in subnode.value
                    ):
                        decision_emitters.add(
                            f"{check_path.name}:{node.name}"
                        )
                    if (
                        isinstance(subnode, ast.Subscript)
                        and isinstance(subnode.ctx, (ast.Store, ast.Del))
                        and isinstance(subnode.slice, ast.Constant)
                        and subnode.slice.value == "convergence"
                    ):
                        convergence_mutators.add(
                            f"{check_path.name}:{node.name}"
                        )

    assert hardcoded_roots == [], f"scattered Path('.harness'): {hardcoded_roots}"
    assert decision_emitters == {"controlplane.py:_cmd_gate_convergence"}
    assert convergence_mutators == {"controlplane.py:_cmd_gate_convergence"}

    # Dynamic monkeypatch interception across extracted command handlers
    events: list[str] = []
    custom_root = tmp_path / "custom-harness"
    custom_root.mkdir()

    @contextmanager
    def fake_admission(root: Path):
        events.append(f"admit:{root.name}")
        yield

    monkeypatch.setattr(controlplane, "harness_root", lambda: custom_root)
    monkeypatch.setattr(controlplane, "publication_admission", fake_admission)
    monkeypatch.setattr(
        controlplane,
        "load_task",
        lambda root: (
            events.append(f"load:{root.name}")
            or {"task": {"id": "TASK-999"}, "state": "IMPLEMENTING"}
        ),
    )
    monkeypatch.setattr(
        controlplane,
        "_findings",
        lambda root: (events.append(f"findings:{root.name}") or []),
    )
    monkeypatch.setattr(
        controlplane,
        "print",
        lambda *args, **_kw: events.append(f"print:{' '.join(map(str, args))}"),
        raising=False,
    )

    assert controlplane.cmd_finding_list() == 0
    assert "admit:custom-harness" in events
    assert "findings:custom-harness" in events
    assert any(e.startswith("print:") for e in events)

    events.clear()
    assert controlplane.cmd_review_outcome("PASS", "REVIEW_CLEAN", []) == 1
    assert events[0] == "admit:custom-harness"
    assert "load:custom-harness" in events

    events.clear()
    monkeypatch.setattr(
        controlplane,
        "_cmd_task_classify_locked",
        lambda level, dims: (events.append(f"classify:{level}") or 1),
    )
    assert controlplane.cmd_task_classify("Q1", {}) == 1
    assert events == ["admit:custom-harness", "classify:Q1"]

    events.clear()
    monkeypatch.setattr(
        controlplane,
        "_verify_record",
        lambda kind, rid, ref: (events.append(f"verify:{kind}:{rid}") or 0),
    )
    assert controlplane.cmd_requirement_verify("REQ-001", "ev.json") == 0
    assert controlplane.cmd_invariant_verify("INV-001", "ev.json") == 0
    assert events == ["verify:requirement:REQ-001", "verify:invariant:INV-001"]


def test_controlplane_cmd_evidence_harness_root_and_collaborator_monkeypatch_parity(
    tmp_path, monkeypatch
):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from harness import controlplane

    custom_root = tmp_path / "isolated-harness"
    custom_root.mkdir()
    captured: list[object] = []

    @contextmanager
    def ok_admission(root: Path):
        captured.append(("admit", root))
        yield

    monkeypatch.setattr(controlplane, "harness_root", lambda: custom_root)
    monkeypatch.setattr(controlplane, "publication_admission", ok_admission)
    monkeypatch.setattr(
        controlplane,
        "print",
        lambda *args, **_kw: captured.append(("print", " ".join(map(str, args)))),
        raising=False,
    )

    # FND-001: cmd_evidence must forward --harness-dir from harness_root()
    # and resolve controlplane.collect_evidence dynamically.
    fake_collect = SimpleNamespace(
        VALID_TYPES=controlplane.collect_evidence.VALID_TYPES,
        main=lambda argv: (captured.append(("collect_main", list(argv))) or 0),
    )
    monkeypatch.setattr(controlplane, "collect_evidence", fake_collect)
    assert controlplane.cmd_evidence("build", "true") == 0
    collect_calls = [item[1] for item in captured if item[0] == "collect_main"]
    assert len(collect_calls) == 1
    assert "--harness-dir" in collect_calls[0]
    idx = collect_calls[0].index("--harness-dir")
    assert collect_calls[0][idx + 1] == str(custom_root)

    # FND-002: replacing collaborator modules / helpers directly on controlplane
    # must intercept extracted domain command modules dynamically.
    captured.clear()
    monkeypatch.setattr(
        controlplane,
        "load_task",
        lambda _root: {"task": {"id": "TASK-001"}, "state": "DONE"},
    )
    fake_workspace = SimpleNamespace(
        WorkspaceError=controlplane.workspace.WorkspaceError,
        git_head=lambda: (_ for _ in ()).throw(
            controlplane.workspace.WorkspaceError("PATCHED_WORKSPACE_HEAD")
        ),
    )
    monkeypatch.setattr(controlplane, "workspace", fake_workspace)
    assert controlplane.cmd_task_new("TASK-002", "next") == 2
    assert any(
        kind == "print" and "PATCHED_WORKSPACE_HEAD" in msg
        for kind, msg in captured
    )

    captured.clear()
    monkeypatch.setattr(
        controlplane,
        "load_task",
        lambda _root: {
            "task": {"id": "TASK-001", "title": "t", "type": "feature"},
            "state": "CONVERGED",
            "risk": {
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
            },
            "iteration": 0,
            "max_iterations": 5,
            "git": {
                "base_ref": "main",
                "base_commit": "a" * 40,
                "head_at_start": "a" * 40,
                "head": "a" * 40,
            },
            "timestamps": {
                "created_at": "2026-12-10T00:00:00+00:00",
                "updated_at": "2026-12-10T00:00:00+00:00",
            },
        },
    )
    monkeypatch.setattr(controlplane, "save_task", lambda *_a, **_kw: None)
    fake_qg = SimpleNamespace(
        InvalidHarnessState=controlplane.quality_gate.InvalidHarnessState,
        AlignmentRepairRequired=controlplane.quality_gate.AlignmentRepairRequired,
        validate_schema=lambda *_a, **_kw: captured.append(
            ("patched_qg_validate_schema", True)
        ),
        gate_command_errors=lambda: (RuntimeError,),
        run_gate=lambda *_a, **_kw: (
            captured.append(("patched_qg_run_gate", True)) or ("BLOCKED", [])
        ),
    )
    monkeypatch.setattr(controlplane, "quality_gate", fake_qg)
    assert controlplane.cmd_transition("GATING") == 1
    assert ("patched_qg_run_gate", True) in captured
    assert controlplane.cmd_transition("DONE") == 1
    assert ("patched_qg_validate_schema", True) in captured

    captured.clear()
    fake_tx = SimpleNamespace(
        atomic_write=lambda path, data: captured.append(
            ("patched_tx_write", path.name)
        )
    )
    fake_sa = SimpleNamespace(
        exists=lambda _p: False,
        read_text=lambda _p: "requirements: []\n",
    )
    monkeypatch.setattr(controlplane, "transaction", fake_tx)
    monkeypatch.setattr(controlplane, "source_access", fake_sa)
    assert controlplane.cmd_align("init") == 0
    assert ("patched_tx_write", "alignment.yaml") in captured

    captured.clear()

    @contextmanager
    def teardown_fail_admission(_root: Path):
        yield
        raise OSError("TEARDOWN_BOOM")

    monkeypatch.setattr(controlplane, "publication_admission", teardown_fail_admission)
    monkeypatch.setattr(
        controlplane,
        "_post_commit_warning",
        lambda msg: captured.append(("patched_warning", msg)),
    )
    monkeypatch.setattr(
        controlplane,
        "load_task",
        lambda _root: {
            "task": {"id": "TASK-001", "title": "t", "type": "feature"},
            "state": "BLOCKED",
            "risk": {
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
            },
            "gate": {
                "status": "BLOCKED",
                "blocked_by": [
                    {
                        "code": "EVIDENCE_MISSING",
                        "category": "verification",
                        "source": "unit_test",
                        "message": "missing unit test",
                    }
                ],
            },
            "iteration": 1,
            "max_iterations": 5,
            "git": {
                "base_ref": "main",
                "base_commit": "a" * 40,
                "head_at_start": "a" * 40,
                "head": "a" * 40,
            },
            "timestamps": {
                "created_at": "2026-12-10T00:00:00+00:00",
                "updated_at": "2026-12-10T00:00:00+00:00",
            },
        },
    )
    monkeypatch.setattr(controlplane, "quality_gate", controlplane.quality_gate)
    assert controlplane.cmd_resume() == 0
    assert any(kind == "patched_warning" for kind, _ in captured)

    # Re-exported local functions belong to their defining module, not the hub.
    import ast

    cp_all = set(controlplane.__all__) - {"_publication_entry"}
    static_leaks: list[str] = []
    for mod_path in sorted((REPO / "src" / "harness" / "commands").glob("*.py")):
        if mod_path.name in {"__init__.py", "_common.py"}:
            continue
        tree = ast.parse(
            mod_path.read_text(encoding="utf-8"), filename=str(mod_path)
        )
        external_hooks = cp_all - {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        for top in tree.body:
            if not isinstance(top, ast.FunctionDef):
                continue
            if mod_path.name == "tasks_impact.py" and top.name == "cmd_evidence_plan":
                continue  # Pilot takes explicit dependencies; checked separately below.
            bound: set[str] = set()
            for n in ast.walk(top):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    for a in n.args.posonlyargs + n.args.args + n.args.kwonlyargs:
                        bound.add(a.arg)
                    if n.args.vararg:
                        bound.add(n.args.vararg.arg)
                    if n.args.kwarg:
                        bound.add(n.args.kwarg.arg)
                    if (
                        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and n is not top
                    ):
                        bound.add(n.name)
                elif isinstance(n, ast.ClassDef):
                    bound.add(n.name)
                elif isinstance(n, ast.Name) and isinstance(
                    n.ctx, (ast.Store, ast.Del)
                ):
                    bound.add(n.id)
                elif isinstance(n, ast.ExceptHandler) and n.name:
                    bound.add(n.name)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for alias in n.names:
                        bound.add(alias.asname or alias.name.split(".")[0])
            for stmt in top.body:
                for node in ast.walk(stmt):
                    if (
                        isinstance(node, ast.Name)
                        and isinstance(node.ctx, ast.Load)
                        and node.id in external_hooks
                        and node.id not in bound
                    ):
                        static_leaks.append(
                            f"{mod_path.name}:{node.lineno}:{top.name}:{node.id}"
                        )
    assert static_leaks == [], f"static controlplane collaborator loads: {static_leaks}"


def test_evidence_plan_pilot_has_no_reverse_hub_dependency():
    import ast

    path = REPO / "src" / "harness" / "commands" / "tasks_impact.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    command = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "cmd_evidence_plan"
    )
    names = {
        node.id for node in ast.walk(command)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    assert not ({"_cp", "controlplane"} & names)
    assert not any(name.startswith("cp_") for name in names)
    assert not any(
        isinstance(node, ast.ImportFrom) and "controlplane" in (node.module or "")
        for node in ast.walk(command)
    )


def test_shared_conftest_fixture_and_src_tests_ruff_ci_enforcement():
    import _pytest.fixtures
    import conftest
    import test_context_builder
    import yaml

    conftest_path = REPO / "tests" / "conftest.py"
    assert conftest_path.is_file(), "tests/conftest.py must host shared harness fixture"
    assert Path(conftest.__file__).resolve() == conftest_path.resolve()
    assert test_context_builder.harness is conftest.harness
    assert _pytest.fixtures.getfixturemarker(conftest.harness) is not None

    ci_doc = yaml.safe_load(
        (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    steps = ci_doc["jobs"]["verify"]["steps"]
    ruff_steps = [
        step
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("run"), str)
        and "ruff check" in step["run"]
    ]
    assert len(ruff_steps) == 1
    ruff_step = ruff_steps[0]
    assert ruff_step.get("continue-on-error") is not True
    assert "if" not in ruff_step
    assert ruff_step["run"].strip() == "python -m ruff check src tests"

    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    ruff_cfg = pyproject["tool"]["ruff"]
    lint_cfg = ruff_cfg["lint"]
    for forbidden_key in ("exclude", "extend-exclude", "force-exclude"):
        assert not ruff_cfg.get(forbidden_key), f"unexpected ruff {forbidden_key}"
    for forbidden_key in ("ignore", "per-file-ignores", "extend-per-file-ignores"):
        assert not lint_cfg.get(forbidden_key), f"unexpected ruff lint {forbidden_key}"

    for argv in (
        [sys.executable, "-m", "ruff", "check", "src", "tests"],
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--target-version",
            "py311",
            "--select",
            "BLE001,E9,F,I,W",
            "src",
            "tests",
        ],
    ):
        result = subprocess.run(
            argv,
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr


def test_remaining_high_cc_functions_decomposed_below_25():
    targets = [
        "src/harness/commands/lifecycle_transitions.py",
        "src/harness/commands/alignment_contracts.py",
        "src/harness/context/source.py",
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--ignore-noqa",
            "--target-version",
            "py311",
            "--select",
            "C901",
            "--config",
            "lint.mccabe.max-complexity=25",
            *targets,
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_edge_private_seams_cli_cwd_resilience_and_harness_debug_diagnostics(
    tmp_path, monkeypatch, capsys
):
    import ast
    import importlib
    import logging

    from harness import _scope_replay, cli, evidence_plan
    from harness.context import integrity
    from harness.storage import journal, migration

    src_root = REPO / "src" / "harness"
    diag_path = src_root / "diagnostics.py"
    assert diag_path.is_file(), "src/harness/diagnostics.py must exist"
    assert "diagnostics.py" in migration.reader_identity()["modules"]
    assert "diagnostics" not in (ALLOWED | set(ADAPTERS) | ENTRIES)

    # Layer 0 check: diagnostics.py must import stdlib modules only (zero harness/third-party)
    diag_tree = ast.parse(diag_path.read_text(encoding="utf-8"), filename=str(diag_path))
    for node in ast.walk(diag_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".", 1)[0]
                assert root_mod in sys.stdlib_module_names, f"non-stdlib import: {alias.name}"
                assert root_mod != "harness", f"upward import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root_mod = mod.split(".", 1)[0]
            assert node.level == 0 and root_mod in sys.stdlib_module_names, (
                f"non-stdlib import: level={node.level} mod={mod}"
            )
            assert root_mod != "harness", f"upward import: {mod}"

    diagnostics = importlib.import_module("harness.diagnostics")

    # Quiet by default when HARNESS_DEBUG is unset (including non-sequence iterator argv)
    monkeypatch.delenv("HARNESS_DEBUG", raising=False)
    assert diagnostics.is_debug_enabled() is False
    diagnostics.emit_debug("test.quiet", key="value")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert cli.main(iter(["explain", "PLAN_STALE"])) == 0
    captured = capsys.readouterr()
    assert captured.err == ""

    # Opt-in structured single-line JSONL to stderr when HARNESS_DEBUG=1
    monkeypatch.setenv("HARNESS_DEBUG", "1")
    assert diagnostics.is_debug_enabled() is True
    diagnostics.emit_debug("test.event", code="OK", count=2)
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["event"] == "test.event"
    assert payload["level"] == "DEBUG"
    assert payload["code"] == "OK"
    assert payload["count"] == 2
    assert "ts" in payload

    # Bounded fallback caps even oversized or non-str event names (<= 4096 chars)
    diagnostics.emit_debug("E" * 5000, payload="X" * 1000)
    oversized_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert len(oversized_lines) == 1
    assert len(oversized_lines[0]) <= 4096
    assert json.loads(oversized_lines[0])["truncated"] is True
    diagnostics.emit_debug(object(), payload="X" * 5000)
    non_str_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert len(non_str_lines) == 1
    assert len(non_str_lines[0]) <= 4096
    assert json.loads(non_str_lines[0])["truncated"] is True

    # Unicode line separators stay escaped so every JSONL record is strictly one line
    diagnostics.emit_debug("test.sep", msg="a\u2028b\u2029c\x85d")
    sep_lines = capsys.readouterr().err.splitlines()
    assert len(sep_lines) == 1
    assert json.loads(sep_lines[0])["msg"] == "a\u2028b\u2029c\x85d"

    # Immune to host stdlib logging.disable(...) configuration
    logging.disable(logging.CRITICAL)
    try:
        diagnostics.emit_debug("test.logging_disabled", ok=True)
    finally:
        logging.disable(logging.NOTSET)
    disabled_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert len(disabled_lines) == 1
    assert json.loads(disabled_lines[0])["event"] == "test.logging_disabled"

    # Never raises if stderr is None, lacks flush(), or fails with BrokenPipeError
    class BrokenStream:
        def write(self, _data: str) -> int:
            raise BrokenPipeError("broken stderr")

        def flush(self) -> None:
            raise BrokenPipeError("broken flush")

    class WriteOnlyStream:
        def __init__(self) -> None:
            self.chunks: list[str] = []

        def write(self, data: str) -> int:
            self.chunks.append(data)
            return len(data)

    with monkeypatch.context() as mp:
        mp.setattr(sys, "stderr", None)
        diagnostics.emit_debug("test.none_stderr", ok=True)
        assert cli.main(iter(["explain", "PLAN_STALE"])) == 0
    capsys.readouterr()
    with monkeypatch.context() as mp:
        sink = WriteOnlyStream()
        mp.setattr(sys, "stderr", sink)
        diagnostics.emit_debug("test.write_only", ok=True)
        assert len(sink.chunks) == 1
        assert json.loads(sink.chunks[0])["event"] == "test.write_only"
    with monkeypatch.context() as mp:
        mp.setattr(sys, "stderr", BrokenStream())
        diagnostics.emit_debug("test.broken_stream", ok=True)

    # Repo-wide AST guard: zero cross-module private seam imports or attribute accesses
    seam_owners = {
        "_require_plan": "storage/migration.py",
        "_load_stable": "context/integrity.py",
        "_project_context": "context/integrity.py",
    }
    for py_path in sorted(src_root.rglob("*.py")):
        rel = py_path.relative_to(src_root).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported = {a.name for a in node.names}
                for sym, owner in seam_owners.items():
                    if rel != owner:
                        assert sym not in imported, f"{rel}:{node.lineno} imports {sym}"
                mod = node.module or ""
                if rel != "context/store.py" and mod.endswith("store"):
                    assert "_paths" not in imported, f"{rel}:{node.lineno} imports {mod}._paths"
            elif isinstance(node, ast.Attribute):
                owner = seam_owners.get(node.attr)
                if owner is not None and rel != owner:
                    raise AssertionError(f"{rel}:{node.lineno} accesses private seam .{node.attr}")
                if rel == "cli.py" and node.attr == "_load":
                    raise AssertionError(f"cli.py:{node.lineno} must use DirectoryOperation.load_state")
                if (
                    rel != "context/store.py"
                    and node.attr == "_paths"
                    and isinstance(node.value, ast.Name)
                    and "store" in node.value.id
                ):
                    raise AssertionError(f"{rel}:{node.lineno} accesses {node.value.id}._paths")

    # Dynamic monkeypatch alias parity on all new public internal seams + live callers
    calls: list[str] = []
    monkeypatch.setattr(migration, "_require_plan", lambda plan: calls.append(f"plan:{plan}"))
    migration.require_migration_plan("P")
    op = journal.DirectoryOperation(tmp_path, "0" * 32)
    monkeypatch.setattr(
        journal.DirectoryOperation,
        "_load",
        lambda _self, stack: (calls.append(f"op_load:{stack}") or "LOADED"),
    )
    assert op.load_state("STACK") == "LOADED"
    assert calls == ["plan:P", "op_load:STACK"]

    # Caller modules must not statically bind load_stable_context at import time
    assert "load_stable_context" not in vars(_scope_replay)
    assert "load_stable_context" not in vars(evidence_plan)
    with monkeypatch.context() as mp:
        def sentinel(*_args, **_kwargs):
            return "INTERCEPTED"

        mp.setattr(integrity, "load_stable_context", sentinel)
        assert _scope_replay._context_integrity.load_stable_context is sentinel
        assert evidence_plan._context_integrity.load_stable_context is sentinel

    # cli.main() survives deleted original_dir without raising OSError
    ephemeral = tmp_path / "ephemeral-cwd"
    ephemeral.mkdir()
    monkeypatch.chdir(ephemeral)
    monkeypatch.setenv("HARNESS_DEBUG", "1")

    def fake_main(_argv):
        os.chdir(tmp_path)
        shutil.rmtree(ephemeral)
        return 0

    monkeypatch.setattr(cli, "_main", fake_main)
    assert cli.main(["explain", "PLAN_STALE"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    err_events = [json.loads(line)["event"] for line in captured.err.splitlines() if line.strip()]
    assert "cli.cwd_restore_failed" in err_events


def test_retention_prune_registered_in_reader_identity_and_controlplane_monkeypatchable(
    monkeypatch,
):
    from harness import cli, controlplane
    from harness.storage import migration

    assert "retention_prune.py" in migration.reader_identity()["modules"]
    assert "cmd_retention_prune" in controlplane.__all__
    assert "render_retention_prune_refusal" in controlplane.__all__

    recorded: list[tuple[bool, str | None, int]] = []
    monkeypatch.setattr(
        controlplane,
        "cmd_retention_prune",
        lambda apply=False, plan_id=None, keep=3: (recorded.append((apply, plan_id, keep)) or 0),
    )
    assert cli.main(["retention", "prune", "--keep", "1"]) == 0
    assert recorded == [(False, None, 1)]

