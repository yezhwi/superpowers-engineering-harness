"""Authoritative inputs retained independently of their Control Core projection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, Protocol, TypedDict

from harness.errors import ContextBuildError as ContextBuildError

if TYPE_CHECKING:
    from harness.architecture_gate import ArchitectureAssessment
    from harness.quality_gate import GateAssessment
    from harness.workspace import WorkspaceSnapshot


@dataclass(frozen=True)
class AuthoritativeContext:
    """Loaded inputs, not an atomic snapshot or proof of Context Integrity."""

    task: dict
    plan: dict | None
    plan_execution: dict | None
    requirements: list[dict]
    invariants: list[dict]
    decisions: list[dict]
    decision_metadata: list[dict]
    findings: list[dict]
    interface_contracts: list[dict]
    impact: dict | None
    observability: dict | None
    alignment: dict | None
    evidence: list[dict]
    references: dict[str, dict | None]
    workspace: WorkspaceSnapshot
    gate: GateAssessment
    architecture: dict | None = None
    architecture_assessment: ArchitectureAssessment | None = None
    plan_assessment: Any | None = None
    expansions: list[dict] = field(default_factory=list)


class ContextSource(Protocol):
    def load(self) -> AuthoritativeContext: ...


class ControlCore(TypedDict):
    task: dict
    plan_reconciliation: dict
    requirements: list[dict]
    invariants: list[dict]
    decisions: list[dict]
    findings: list[dict]
    blockers: list[dict]
    scope: dict | None
    authorizations: dict | None
    constraints: dict
    contracts: dict
    observability: dict | None
    alignment: dict | None
    evidence: list[dict]
    gate: dict
    architecture: NotRequired[dict]
