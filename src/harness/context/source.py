"""Read canonical Harness sources without status fallback or repository scans."""

import hashlib
from pathlib import Path

import yaml

from harness import (
    alignment,
    architecture_gate,
    decision,
    diagnosability,
    interface_contract,
    quality_gate,
    source_access,
    workspace,
)
from harness import (
    impact as impact_domain,
)
from harness.architecture import architecture_document
from harness.evidence_validator import EvidenceStatus, project_evidence
from harness.plan_reconciliation import (
    PlanArtifactError,
    assess_plan_reconciliation_documents,
    effective_plan_reconciliation,
    load_plan_artifacts,
)
from harness.repository import RepositoryNotFoundError, find_git_root

from .model import AuthoritativeContext, ContextBuildError
from .telemetry import active, instrument


def _decision_ref_id(ref: str) -> str | None:
    """Reduce DEC-001 and DEC-001:orders to the decision file id."""
    token = ref.split(":", 1)[0]
    return token if token.startswith("DEC-") else None


ARTIFACT_PATTERNS = {
    "decisions": "DEC-*.yaml",
    "findings": "*.yaml",
    "interface-contracts": "*.yaml",
    "evidence": "*.json",
}


class FileContextSource:
    """Load from repository-root CWD, as normalized by the existing CLI.

    Gate currently reads workspace facts from CWD. Reject a mismatched root
    rather than changing process CWD or pairing one task with another workspace.
    Hashes here are object references, not a complete freshness manifest.
    """

    def __init__(self, harness_dir: Path):
        self.harness_dir = harness_dir.absolute()
        self.repo_root = self.harness_dir.parent.resolve()
        self.references: dict[str, dict | None] = {}

    def _checked_path(self, name: str) -> Path:
        path = self.harness_dir / name
        if not path.resolve().is_relative_to(self.repo_root):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"outside repository: {name}"
            )
        return path

    def _reference(self, name: str, *, content: bytes | None = None) -> dict:
        path = self._checked_path(name)
        reference = {
            "ref": path.relative_to(self.harness_dir.parent).as_posix(),
            "sha256": "sha256:"
            + hashlib.sha256(
                content if content is not None else source_access.read_bytes(path)
            ).hexdigest(),
        }
        self.references[name] = reference
        return reference

    def _document(
        self, name: str, schema: str | None = None, *, optional: bool = False
    ):
        path = self._checked_path(name)
        try:
            content = source_access.read_bytes(path)
            self._reference(name, content=content)
            document = yaml.safe_load(content.decode("utf-8"))
        except FileNotFoundError as exc:
            if optional:
                self.references[name] = None
                return None
            raise ContextBuildError("INVALID_HARNESS_STATE", f"missing {name}") from exc
        except (OSError, ValueError, yaml.YAMLError) as exc:
            if isinstance(exc, ContextBuildError):
                raise
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"cannot load {name}"
            ) from exc
        if not isinstance(document, dict):
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"{name} is not a mapping"
            )
        if schema:
            try:
                quality_gate.validate_schema(document, schema, path)
            except quality_gate.InvalidHarnessState as exc:
                raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        return document

    def _artifact_paths(self, directory: str, pattern: str) -> list[Path]:
        path = self.harness_dir / directory
        if not path.resolve().is_relative_to(self.repo_root):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"outside repository: {directory}"
            )
        if source_access.exists(path) and not source_access.is_dir(path):
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"not a directory: {directory}"
            )
        if source_access.is_symlink(path) and not source_access.exists(path):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", f"broken directory: {directory}"
            )
        return list(source_access.members(path, pattern))

    def _records(self, directory: str, loader) -> list[dict]:
        # Existing loaders return records in sorted canonical filename order.
        names = self._artifact_paths(directory, ARTIFACT_PATTERNS[directory])
        for path in names:
            self._reference(f"{directory}/{path.name}")
        try:
            records = loader()
        except (ValueError, OSError, quality_gate.InvalidHarnessState) as exc:
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"{directory}: {exc}"
            ) from exc
        self._unique(records, directory)
        if [path.stem for path in names] != [record["id"] for record in records]:
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"noncanonical artifacts in {directory}"
            )
        return records

    @staticmethod
    def _unique(records: list[dict], source: str) -> None:
        ids = [record["id"] for record in records]
        if len(ids) != len(set(ids)):
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID", f"duplicate ids in {source}"
            )

    def _load_architecture(self, task: dict, gate_document: dict, *, fast: bool):
        architecture_mode = (
            (gate_document["gate"].get("architecture") or {}).get("mode", "off")
        )
        architecture_enabled = (
            not fast
            and task["risk"].get("level") != "Q1"
            and architecture_mode == "required"
        )
        if not architecture_enabled:
            return architecture_mode, False, None, None
        try:
            architecture_assessment = architecture_gate.assess_architecture(
                self.harness_dir,
                task,
                gate_document["gate"],
                allow_preflight=True,
            )
        except architecture_gate.ArchitectureGateError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        architecture = (
            architecture_document(architecture_assessment.model)
            if architecture_assessment.model is not None
            else None
        )
        if architecture is None:
            self.references["architecture.yaml"] = None
        else:
            self._reference("architecture.yaml")
        return architecture_mode, True, architecture_assessment, architecture

    def _load_plan_documents(self, task: dict):
        plan_configuration = effective_plan_reconciliation(task)
        if not plan_configuration["enabled"]:
            return plan_configuration, None, None
        try:
            plan, plan_execution = load_plan_artifacts(
                self.harness_dir, optional=True
            )
        except PlanArtifactError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        for name, document in (
            ("plan.yaml", plan),
            ("plan-execution.yaml", plan_execution),
        ):
            if document is None:
                self.references[name] = None
            else:
                self._reference(name)
        return plan_configuration, plan, plan_execution

    def _load_alignment_document(self, task: dict) -> dict | None:
        if not (
            (task.get("alignment") or {}).get("required")
            or source_access.exists(self.harness_dir / "alignment.yaml")
        ):
            return None
        try:
            alignment_document = alignment.load_alignment(self.harness_dir)
        except alignment.AlignmentError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        if alignment_document["task_id"] != task["task"]["id"]:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", "alignment task mismatch")
        self._reference("alignment.yaml")
        self._document(
            "alignment-freeze.yaml", "alignment-freeze.schema.json", optional=True
        )
        return alignment_document

    def _load_decision_body(self, decision_id: str, indexed: dict[str, dict]) -> dict:
        meta = indexed[decision_id]
        name = f"decisions/{decision_id}.yaml"
        path = self._checked_path(name)
        content = source_access.read_bytes(path)
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        if digest != meta["sha256"]:
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID",
                f"decision index digest mismatch: {decision_id}",
            )
        record = decision.load_decision(self.harness_dir, decision_id)
        if record.get("id") != decision_id or record.get("task_id") != meta["task_id"]:
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID",
                f"decision identity mismatch: {decision_id}",
            )
        self._reference(name, content=content)
        return record

    def _load_task_decisions(self, task_id: str):
        self._artifact_paths("decisions", ARTIFACT_PATTERNS["decisions"])
        try:
            decision_metadata = decision.load_decision_index(self.harness_dir)
        except decision.DecisionError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        if source_access.exists(self.harness_dir / "decisions/index.yaml"):
            self._reference("decisions/index.yaml")
        else:
            self.references["decisions/index.yaml"] = None
        indexed = {record["id"]: record for record in decision_metadata}
        decisions = [
            self._load_decision_body(record["id"], indexed)
            for record in decision_metadata
            if record["task_id"] == task_id
        ]
        known = {record["id"] for record in decision_metadata}
        referenced = {
            value
            for record in decisions
            for value in (record.get("supersedes"), record.get("superseded_by"))
            if isinstance(value, str) and value
        }
        missing = referenced - known
        if missing:
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN",
                f"missing declaration: decisions/{min(missing)}.yaml",
            )
        decisions.extend(
            self._load_decision_body(decision_id, indexed)
            for decision_id in sorted(referenced - {record["id"] for record in decisions})
        )
        return decision_metadata, indexed, known, decisions

    def _validate_proof_maintenance_events(self, findings: list[dict]) -> None:
        if not any(isinstance(record, dict) and "proof_maintenance" in record for record in findings):
            return
        from harness.proof_history import (
            HistoryBudget,
            ProofHistoryError,
            read_event_snapshot,
        )
        from harness.proof_maintenance import maintenance_dependency_paths

        try:
            event_paths = maintenance_dependency_paths(self.harness_dir, findings)
        except ProofHistoryError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        expected_digests: dict[str, set[object]] = {}
        for record in findings:
            if not isinstance(record, dict) or "proof_maintenance" not in record:
                continue
            for entry in record["proof_maintenance"]["events"]:
                expected_digests.setdefault(entry["ref"], set()).add(
                    entry.get("sha256")
                )
        budget = HistoryBudget()
        for event_path in event_paths:
            rel = event_path.relative_to(self.harness_dir).as_posix()
            self._checked_path(rel)
            if not source_access.exists(self.harness_dir / rel) and not source_access.is_symlink(
                self.harness_dir / rel
            ):
                raise ContextBuildError(
                    "CONTEXT_REFERENCE_BROKEN",
                    f"missing maintenance event: {rel}",
                )
            try:
                event_snap = read_event_snapshot(self.harness_dir, rel)
                budget.add(rel, event_snap)
            except ProofHistoryError as exc:
                raise ContextBuildError(
                    "CONTEXT_SCHEMA_INVALID",
                    f"invalid maintenance event {rel}: {exc}",
                ) from exc
            actual_digest = (
                "sha256:" + hashlib.sha256(event_snap.content).hexdigest()
            )
            if expected_digests.get(rel) != {actual_digest}:
                raise ContextBuildError(
                    "CONTEXT_SCHEMA_INVALID",
                    f"maintenance event digest mismatch: {rel}",
                )
            self._reference(rel, content=event_snap.content)

    def _validate_frozen_alignment(
        self,
        alignment_document: dict | None,
        decisions: list[dict],
        impact_body: dict,
        *,
        architecture_mode: str,
        architecture_enabled: bool,
        architecture_assessment,
    ) -> None:
        if alignment_document is None or not alignment_document["freeze"]["frozen"]:
            return
        if (
            alignment_document["freeze"]["contract_hash"]
            != alignment.contract_hash(alignment_document)
        ):
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID",
                "alignment sealed mismatch: CONTRACT_CHANGED",
                drift_codes=("CONTRACT_CHANGED",),
            )
        boundary_refs = {
            "interface": sorted({
                item["contract_id"]
                for item in impact_body.get("interfaces", [])
                if isinstance(item, dict) and item.get("visibility") == "external"
                and item.get("contract_id")
            }),
            "permission": sorted(
                item["ref"] for item in impact_domain.typed_contracts(impact_body)
                if item["kind"] == "permission"
            ),
            "persistence": sorted(
                item["ref"] for item in impact_domain.typed_contracts(impact_body)
                if item["kind"] == "persistence"
            ),
        }
        architecture_contract_changed = (
            architecture_assessment is not None
            and any(
                blocker.code == "CONTRACT_CHANGED"
                for blocker in architecture_assessment.blockers
            )
        )
        architecture_facts = (
            alignment.ArchitectureFreezeFacts(
                architecture_mode,
                architecture_assessment.sealed_fingerprint,
                architecture_assessment.declared_modules,
            )
            if architecture_enabled and not architecture_contract_changed
            else None
        )
        try:
            drift = alignment.sealed_freeze_drift(
                self.harness_dir,
                alignment_document,
                decisions=decisions,
                boundary_refs=boundary_refs,
                bootstrap_legacy_off=False,
                architecture_facts=architecture_facts,
            )
        except alignment.AlignmentError as exc:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        if drift:
            raise ContextBuildError(
                "CONTEXT_SCHEMA_INVALID",
                f"alignment sealed mismatch: {drift[0].code}",
                drift_codes=tuple(item.code for item in drift),
            )

    def _load_evidence_projections(self, current) -> list[dict]:
        evidence = []
        for path in self._artifact_paths("evidence", ARTIFACT_PATTERNS["evidence"]):
            reference = self._reference(f"evidence/{path.name}")
            projection = project_evidence(path, current.head, current.fingerprint)
            if projection.status in {
                EvidenceStatus.INVALID,
                EvidenceStatus.MISSING,
            }:
                raise ContextBuildError(
                    "CONTEXT_SCHEMA_INVALID", f"{path.name}: {projection.code}"
                )
            record = projection.record
            evidence.append(
                {
                    **reference,
                    "type": record["type"],
                    "exit_code": record["exit_code"],
                    "covered_tests": record.get("covered_tests", []),
                    "status": projection.status.value,
                    "code": projection.code,
                    "expected_fingerprint": projection.expected_fingerprint,
                    "current_fingerprint": projection.current_fingerprint,
                }
            )
        return evidence

    @instrument('source_load', 'source_loads')
    def load(self, product=None) -> AuthoritativeContext:
        try:
            root = find_git_root(Path.cwd())
        except RepositoryNotFoundError as exc:
            raise ContextBuildError("INVALID_HARNESS_STATE", str(exc)) from exc
        if root.resolve() != self.repo_root or Path.cwd().resolve() != self.repo_root:
            raise ContextBuildError(
                "INVALID_HARNESS_STATE", "Context source requires repository-root CWD"
            )
        self.references = {}
        task = self._document("current-task.yaml", "task.schema.json")
        timer = active()
        if timer is not None:
            timer.task_id = task['task']['id']
        if not task["task"].get("id") or not isinstance(task.get("risk"), dict):
            raise ContextBuildError(
                "INVALID_HARNESS_STATE",
                "classified task required; run task classify first",
            )
        fast = task["risk"]["profile"] == "FAST"
        gate_document = self._document("gate.yaml", "gate.schema.json")
        (
            architecture_mode,
            architecture_enabled,
            architecture_assessment,
            architecture,
        ) = self._load_architecture(task, gate_document, fast=fast)
        plan_configuration, plan, plan_execution = self._load_plan_documents(task)
        alignment_document = self._load_alignment_document(task)
        requirements = (
            self._document("requirements.yaml", "requirement.schema.json", optional=fast) or {}
        ).get("requirements", [])
        invariants = (
            self._document("invariants.yaml", "invariant.schema.json", optional=fast) or {}
        ).get("invariants", [])
        self._unique(requirements, "requirements.yaml")
        self._unique(invariants, "invariants.yaml")
        decision_metadata, indexed, known, decisions = self._load_task_decisions(
            task["task"]["id"]
        )
        findings = self._records(
            "findings",
            lambda: quality_gate.load_findings(self.harness_dir / "findings"),
        )
        self._validate_proof_maintenance_events(findings)
        interfaces = self._records(
            "interface-contracts",
            lambda: interface_contract.load_interface_contracts(self.harness_dir),
        )
        impact = self._document("impact.yaml", optional=True)
        value = (impact or {}).get("impact", {})
        if impact is not None:
            value = impact.get("impact")
            if not isinstance(value, dict):
                raise ContextBuildError("CONTEXT_SCHEMA_INVALID", "invalid impact contracts")
            try:
                impact_domain.typed_contracts(value)
            except impact_domain.ImpactContractError as exc:
                raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        from harness.storage import admit_storage
        from harness.storage.archive import (
            impact_archive_declarations,
            project_dependencies,
        )

        with admit_storage(self.harness_dir) as session:
            declarations = impact_archive_declarations(
                value if isinstance(value, dict) else {}, bound=session.layout.mode == "bound")
            self.references.update(project_dependencies(session, declarations))
        contract_refs = {
            _decision_ref_id(ref) or ref
            for interface in interfaces
            for ref in interface.get("decision_refs", [])
            if isinstance(ref, str)
        }
        contract_refs.update(
            decision_id
            for item in impact_domain.typed_contracts((impact or {}).get("impact", {}))
            for decision_id in [_decision_ref_id(item["ref"])]
            if decision_id
        )
        if alignment_document is not None:
            contract_refs.update(alignment_document.get("decision_ids") or [])
        missing = contract_refs - known
        if missing:
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN",
                f"missing declaration: decisions/{min(missing)}.yaml",
            )
        loaded = {record["id"] for record in decisions}
        decisions.extend(
            self._load_decision_body(decision_id, indexed)
            for decision_id in sorted(contract_refs - loaded)
        )
        self._validate_frozen_alignment(
            alignment_document,
            decisions,
            value if isinstance(value, dict) else {},
            architecture_mode=architecture_mode,
            architecture_enabled=architecture_enabled,
            architecture_assessment=architecture_assessment,
        )
        observability = self._document("observability.yaml", optional=True)
        if observability is not None:
            try:
                diagnosability.validate_contract(
                    observability, task_type=task["task"].get("type")
                )
            except ValueError as exc:
                raise ContextBuildError("CONTEXT_SCHEMA_INVALID", str(exc)) from exc
        try:
            current = product if product is not None else workspace.snapshot(self.repo_root)
            evidence = self._load_evidence_projections(current)
            plan_assessment = None
            if plan_configuration["enabled"]:
                try:
                    plan_assessment = assess_plan_reconciliation_documents(
                        self.harness_dir,
                        task,
                        plan,
                        plan_execution,
                        head=current.head,
                        workspace=current.fingerprint,
                    )
                except (PlanArtifactError, decision.DecisionError) as exc:
                    raise ContextBuildError(
                        "CONTEXT_SCHEMA_INVALID", str(exc)
                    ) from exc
            gate = quality_gate.assess_gate(
                self.harness_dir,
                allow_preflight=True,
                architecture_assessment=architecture_assessment,
                workspace=current,
            )
            architecture_assessment = gate.architecture_assessment
        except (
            OSError,
            workspace.WorkspaceError,
            quality_gate.InvalidHarnessState,
        ) as exc:
            raise ContextBuildError("INVALID_HARNESS_STATE", str(exc)) from exc
        from .escalation import active_expansions

        expansions = active_expansions(
            task, self._document("context/expansions.yaml", optional=True)
        )
        return AuthoritativeContext(
            expansions=expansions,
            task=task,
            plan=plan,
            plan_execution=plan_execution,
            requirements=requirements,
            invariants=invariants,
            decisions=decisions,
            decision_metadata=decision_metadata,
            findings=findings,
            interface_contracts=interfaces,
            impact=impact,
            observability=observability,
            alignment=alignment_document,
            evidence=evidence,
            references=self.references.copy(),
            workspace=current,
            gate=gate,
            architecture=architecture,
            architecture_assessment=architecture_assessment,
            plan_assessment=plan_assessment,
        )
