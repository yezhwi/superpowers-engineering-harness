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
        assert metadata['Name'] == 'superpowers-engineering-harness' and metadata['Version'] == '0.3.2'
        assert metadata['License-Expression'] == 'Apache-2.0'
    print(f'Backend setuptools=={version.group(1)} admitted={admitted} metadata_exit={result.returncode}')


def test_current_release_metadata_is_publishable():
    expected = "0.3.2"
    assert (
        tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
        == expected
    )
    assert json.loads((REPO / "package.json").read_text())["version"] == expected
    changelog = (REPO / "CHANGELOG.md").read_text()
    assert f"## {expected}\n" in changelog
    assert f"## {expected} (unreleased)" not in changelog


def test_v030_release_notes_cover_architecture_p0_p1_p2_without_claims():
    changelog = (REPO / "CHANGELOG.md").read_text()
    unreleased, remainder = changelog.split("## 0.3.0", 1)
    release = remainder.split("## 0.2.10", 1)[0]

    assert unreleased.split("## 0.3.2", 1)[0].strip() == "# Changelog\n\n## Unreleased"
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

    from harness.context.dependency_closure import (
        ADAPTERS,
        ALLOWED,
        assert_trusted_closure,
    )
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
    from harness.context.dependency_closure import (
        ADAPTERS,
        ALLOWED,
        assert_trusted_closure,
    )
    from harness.storage.migration import reader_identity

    src_root = REPO / "src" / "harness"
    assert (src_root / "cli_parser.py").is_file()
    assert "cli_parser.py" in reader_identity()["modules"]
    assert_trusted_closure(src_root)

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
