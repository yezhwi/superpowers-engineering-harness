"""Trusted Context projection dependencies must be explicitly reviewed."""

import ast
from pathlib import Path

import pytest
from dependency_closure import ADAPTERS, ALLOWED, _imports, assert_trusted_closure

ROOT = Path(__file__).resolve().parents[1]


def test_current_trusted_closure_is_complete_and_direct_io_clean():
    assert_trusted_closure(ROOT / "src/harness")


def test_batch_helper_is_checked_and_only_named_storage_boundaries_are_adapters():
    assert "finding_closure" in ALLOWED
    assert "finding_closure" not in ADAPTERS
    assert {name for name in ADAPTERS if name.startswith("storage.")} == {
        "storage.layout", "storage.archive",
    }
    assert "identity/admission" in ADAPTERS["storage.layout"]
    assert "selected dependencies" in ADAPTERS["storage.archive"]


@pytest.mark.parametrize("entry", ["quality_gate", "finding_closure"])
@pytest.mark.parametrize("statement", [
    "from .storage.unreviewed import read",
    "from .storage import unreviewed as helper",
    "from harness.storage import unreviewed",
])
def test_new_storage_helper_still_requires_explicit_review(tmp_path, entry, statement):
    root = tmp_path / "harness"
    (root / "storage").mkdir(parents=True)
    (root / "storage" / "unreviewed.py").write_text("def read(): return True\n")
    (root / (entry + ".py")).write_text(statement + "\n")
    with pytest.raises(AssertionError, match="DEPENDENCY_CLOSURE_UNDECLARED"):
        assert_trusted_closure(root, entries={entry})


@pytest.mark.parametrize("operation", ["read_text", "exists"])
def test_checked_batch_helper_cannot_use_direct_io(tmp_path, operation):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "finding_closure.py").write_text(
        "from pathlib import Path\n"
        f"def read(): return Path('unregistered.json').{operation}()\n"
    )
    with pytest.raises(AssertionError, match="DIRECT_IO: finding_closure"):
        assert_trusted_closure(root, entries={"finding_closure"})


@pytest.mark.parametrize("module", ["plan_reconciliation", "plan_automation", "architecture_gate", "alignment"])
def test_domain_module_is_reviewed_code_not_adapter(module):
    assert module in ALLOWED
    assert module not in ADAPTERS


def test_architecture_domain_and_store_are_reviewed_code_not_adapters():
    assert {"architecture", "architecture_store"} <= ALLOWED
    assert not {"architecture", "architecture_store"} & set(ADAPTERS)
    assert_trusted_closure(
        ROOT / "src/harness", entries={"architecture_store", "architecture"}
    )


def test_quality_gate_closure_accepts_plan_automation_source_access():
    assert_trusted_closure(ROOT / "src/harness", entries={"quality_gate"})


@pytest.mark.parametrize("module", ["quality_gate", "plan_reconciliation", "context.source", "alignment"])
def test_readers_do_not_import_cli_projections_or_publication_journal(module):
    path = ROOT / "src/harness" / (module.replace(".", "/") + ".py")
    imports = _imports(ast.parse(path.read_text(encoding="utf-8")), module)
    assert not {"plan_markdown", "plan_reporting", "publication_journal"} & imports


def test_source_access_guarded_evidence_reads_are_accepted(tmp_path):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "plan_automation.py").write_text(
        "from harness import source_access\n"
        "def read(path): return source_access.read_text(path)\n"
    )
    assert_trusted_closure(
        root,
        entries={"plan_automation"},
        allowed={"plan_automation", "source_access"},
        adapters={"source_access": "audited source access"},
    )


@pytest.mark.parametrize("operation", ["read_text", "glob"])
def test_unguarded_evidence_reads_are_rejected(tmp_path, operation):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "plan_automation.py").write_text(
        f"from pathlib import Path\ndef read(): return Path('evidence').{operation}('*.json')\n"
        if operation == "glob"
        else "from pathlib import Path\ndef read(): return Path('evidence/x.json').read_text()\n"
    )
    with pytest.raises(AssertionError, match="DIRECT_IO"):
        assert_trusted_closure(
            root,
            entries={"plan_automation"},
            allowed={"plan_automation"},
            adapters={},
        )


@pytest.mark.parametrize("statement", [
    "from .accidental_config import is_enabled",
    "from . import accidental_config",
    "from harness import accidental_config",
    "from harness import source_access, accidental_config as config",
    "import harness.accidental_config as config",
])
def test_unknown_helper_import_is_rejected(tmp_path, statement):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "quality_gate.py").write_text(statement + "\n")
    (root / "accidental_config.py").write_text(
        "from pathlib import Path\ndef is_enabled(): return Path('x').exists()\n"
    )
    with pytest.raises(AssertionError, match="DEPENDENCY_CLOSURE_UNDECLARED"):
        assert_trusted_closure(root, entries={"quality_gate"})


@pytest.mark.parametrize("query", ["exists", "stat", "is_file"])
def test_trusted_gate_direct_metadata_is_rejected(query, tmp_path):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "quality_gate.py").write_text(
        f"from pathlib import Path\ndef gate(): return Path('extra-policy.yaml').{query}()\n"
    )
    with pytest.raises(AssertionError, match="DIRECT_IO"):
        assert_trusted_closure(root, entries={"quality_gate"}, allowed={"quality_gate"})


@pytest.mark.parametrize("statement, helper", [
    ("from . import helper as local", "context.helper"),
    ("from .. import helper as parent", "helper"),
    ("from harness.context import helper", "context.helper"),
])
def test_package_import_follows_declared_helper_to_direct_io(tmp_path, statement, helper):
    root = tmp_path / "harness"
    (root / "context").mkdir(parents=True)
    (root / "context/source.py").write_text(statement + "\n")
    (root / (helper.replace(".", "/") + ".py")).write_text("def read(p): return p.read_text()\n")
    with pytest.raises(AssertionError, match=f"DIRECT_IO: {helper}:"):
        assert_trusted_closure(root, entries={"context.source"}, allowed={helper}, adapters={})


def test_named_import_does_not_pull_in_unrelated_sibling(tmp_path):
    (tmp_path / "quality_gate.py").write_text("from harness.alignment import check\n")
    (tmp_path / "alignment.py").write_text("def check(): pass\n")
    (tmp_path / "check.py").write_text("def read(p): return p.read_bytes()\n")
    assert_trusted_closure(tmp_path, entries={"quality_gate"}, allowed={"alignment"}, adapters={})


def test_declared_helper_with_direct_io_is_rejected(tmp_path):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "quality_gate.py").write_text("from .adapter import read\nread()\n")
    (root / "adapter.py").write_text(
        "from pathlib import Path\ndef read(): return Path('x').read_text()\n"
    )
    with pytest.raises(AssertionError, match="DIRECT_IO"):
        assert_trusted_closure(
            root, entries={"quality_gate"}, allowed={"quality_gate", "adapter"}
        )


def test_explicit_adapter_exception_requires_reason(tmp_path):
    root = tmp_path / "harness"
    root.mkdir()
    (root / "adapter.py").write_text(
        "from pathlib import Path\ndef read(): return Path('x').read_text()\n"
    )
    with pytest.raises(AssertionError, match="ADAPTER_REASON_REQUIRED"):
        assert_trusted_closure(
            root, entries={"adapter"}, allowed={"adapter"}, adapters={"adapter": ""}
        )
    assert_trusted_closure(
        root,
        entries={"adapter"},
        allowed={"adapter"},
        adapters={"adapter": "native boundary"},
    )


def test_proof_maintenance_and_plan_v3_modules_are_reviewed_code_not_adapters():
    reviewed = {
        "plan_lifecycle_publication",
        "plan_surface_append",
        "plan_surface_publication",
        "plan_versioning",
        "proof_history",
        "proof_maintenance",
    }
    assert reviewed <= ALLOWED
    assert not (reviewed & set(ADAPTERS))
    assert "publication_owned_directory" in ADAPTERS
    assert "publication_journal" in ADAPTERS
