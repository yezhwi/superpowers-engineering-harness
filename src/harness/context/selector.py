"""Deterministic Working Set selection over explicitly declared candidates only."""

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Protocol

from harness import impact as impact_domain
from harness.quality_gate import OPEN_FINDING_STATUSES

from .builder import cross_task_decision_ids
from .escalation import effective_policy
from .model import AuthoritativeContext, ContextBuildError
from .policy import next_action
from .telemetry import instrument


@dataclass(frozen=True)
class ContextSelection:
    working: dict
    omitted: list[dict]


class ContextSelector(Protocol):
    def select(
        self, source: AuthoritativeContext, policy: str, *, mode: str = "compact"
    ) -> ContextSelection: ...


def _parts(value: str) -> tuple[str, ...]:
    filename = value.split("::", 1)[0]
    path = PurePosixPath(filename)
    if (
        not filename
        or path.is_absolute()
        or PureWindowsPath(filename).drive
        or ".." in path.parts
        or "\\" in filename
    ):
        raise ContextBuildError("CONTEXT_REFERENCE_BROKEN", "noncanonical working path")
    return path.parts


def _owner_prefix(path: str) -> tuple[str, ...] | None:
    parts = _parts(path.removesuffix("/**"))
    if any(any(char in segment for char in "*?[") for segment in parts):
        return None  # no general glob matching or repository scan
    return parts


def _broad(prefix: tuple[str, ...] | None) -> bool:
    return not prefix or prefix in {("docs",), ("tests",), ("test",)}


def _matches_owner(path: str, prefixes: Iterable[tuple[str, ...] | None]) -> bool:
    parts = _parts(path)
    return any(prefix is not None and parts[:len(prefix)] == prefix for prefix in prefixes)


def path_is_owned(path: str, owners: list[str]) -> bool:
    return _matches_owner(path, map(_owner_prefix, owners))


def _strings(document: dict, key: str) -> list[str]:
    values = document.get(key, [])
    if not isinstance(values, list) or not all(
        isinstance(value, str) and value for value in values
    ):
        raise ContextBuildError("CONTEXT_SCHEMA_INVALID", f"invalid path list: {key}")
    return values


def _path_candidates(source: AuthoritativeContext, policy: str, owners: list[str]):
    """Keep the last allowed declaration, or the first one if none allows inclusion."""
    candidates: dict[str, dict[str, tuple[str, bool]]] = {"files": {}, "tests": {}}

    def add(group: str, paths: list[str], name: str, allowed: bool = True):
        entries = candidates[group]
        for path in paths:
            if path not in entries:
                _parts(path)
            elif not allowed:
                continue
            entries[path] = (name, allowed)

    scope = source.task.get("scope") or {}
    add("files", owners, "current-task.yaml")
    # Protected-only user files are visible globally, never silently owned.
    add("files", _strings(scope, "protected_user_paths"), "current-task.yaml", False)
    impact = (source.impact or {}).get("impact", {})
    add("files", _strings(impact, "changed"), "impact.yaml")
    add("tests", _strings(impact, "required_tests"), "impact.yaml")
    add("files", _strings(impact, "direct_dependents"), "impact.yaml", policy != "LOCAL")
    add("files", impact_domain.contract_paths(impact), "impact.yaml", policy != "LOCAL")
    for group, records in (("requirements", source.requirements), ("invariants", source.invariants)):
        for record in records:
            for case in record.get("test_plan", {}).get("cases", []):
                add("tests", case.get("tests", []), f"{group}.yaml", False)
    for record in source.findings:
        declaration = f"findings/{record['id']}.yaml"
        if path := record.get("regression_test", {}).get("path"):
            add("tests", [path], declaration, record["status"] in OPEN_FINDING_STATUSES)
        if location := record.get("location", {}).get("file"):
            add("files", [location], declaration, False)
    for record in source.decisions:
        if record.get("task_id") == source.task["task"]["id"]:
            add(
                "files", record.get("scope", []), f"decisions/{record['id']}.yaml",
                record["status"] == "ACCEPTED" and policy == "EXPANDED",
            )
    if source.observability is not None:
        inspected = source.observability["applicability"].get("inspected_paths", [])
        add("files", inspected, "observability.yaml", False)
    return candidates


class DeterministicSelector:
    @instrument('selection')
    def select(
        self, source: AuthoritativeContext, policy: str, *, mode: str = "compact"
    ) -> ContextSelection:
        if policy != effective_policy(source.task, source.expansions):
            raise ContextBuildError(
                "CONTEXT_POLICY_MISMATCH",
                "context expansion requires persisted authority",
            )
        if mode not in {"full", "compact"}:
            raise ContextBuildError("CONTEXT_SCHEMA_INVALID", "unknown context mode")
        full = mode == "full"
        scope = source.task.get("scope") or {}
        owners = _strings(scope, "owned_paths")
        # A broad ownership declaration remains in Control Core, but must not
        # make all optional requirements relevant to LOCAL's default view.
        prefixes = tuple(
            prefix for prefix in map(_owner_prefix, owners)
            if prefix is not None and (policy != "LOCAL" or not _broad(prefix))
        )
        targets = {r.get("target") for r in source.findings if r["status"] in OPEN_FINDING_STATUSES}
        working = {
            "requirements": [],
            "decisions": [],
            "findings": [],
            "files": [],
            "tests": [],
            "goal": {
                "title": source.task["task"].get("title"),
                "description": source.task["task"].get("description"),
            },
            "next_action": next_action(
                source.task["state"], source.task["risk"]["profile"]
            ),
        }
        omitted = []

        def omit(identifier: str, name: str, reason: str, fragment: str | None = None):
            ref = source.references[name]
            if ref is None:
                raise ContextBuildError(
                    "CONTEXT_REFERENCE_BROKEN", f"missing declaration: {name}"
                )
            omitted.append(
                {
                    "id": identifier,
                    "reason": reason,
                    **ref,
                    "ref": ref["ref"] + (f"#{fragment}" if fragment else ""),
                }
            )

        for record in source.requirements:
            if record["priority"] == "must":
                continue
            relevant = record["id"] in targets or any(
                _matches_owner(test, prefixes)
                for case in record.get("test_plan", {}).get("cases", [])
                for test in case.get("tests", [])
            )
            if full or relevant:
                working["requirements"].append(record)
            else:
                omit(
                    record["id"],
                    "requirements.yaml",
                    "unrelated_to_scope",
                    record["id"],
                )
        task_id = source.task["task"]["id"]
        referenced_decisions = cross_task_decision_ids(source.decisions, task_id)
        known_decisions = {record["id"] for record in source.decisions}
        missing = sorted(referenced_decisions - known_decisions)
        if missing:
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN",
                f"missing declaration: decisions/{missing[0]}.yaml",
            )
        for group, records, global_status in (
            ("decisions", source.decisions, {"ACCEPTED"}),
            ("findings", source.findings, OPEN_FINDING_STATUSES),
        ):
            for record in records:
                reason = None
                if group == "decisions" and record.get("task_id") != task_id:
                    # Even full mode keeps referenced or accepted foreign decisions external.
                    if record["id"] in referenced_decisions:
                        reason = "cross_task_reference"
                    elif record["status"] == "ACCEPTED":
                        reason = "different_task_not_referenced"
                elif record["status"] in global_status:
                    continue
                if full and reason is None:
                    working[group].append(record)
                else:
                    identifier = record["id"]
                    omit(identifier, f"{group}/{identifier}.yaml", reason or "non_global_record", identifier)

        for record in source.decision_metadata:
            if (
                record["id"] not in known_decisions
                and record["task_id"] != task_id
                and record["status"] == "ACCEPTED"
            ):
                omit(
                    record["id"],
                    "decisions/index.yaml",
                    "different_task_not_referenced",
                    record["id"],
                )

        for group, entries in _path_candidates(source, policy, owners).items():
            for path, (name, allowed) in sorted(entries.items()):
                broad = policy == "LOCAL" and _broad(_owner_prefix(path))
                if full or (allowed and not broad):
                    working[group].append(path)
                else:
                    reason = (
                        "broad_context_requires_expansion"
                        if broad
                        else "outside_context_policy"
                    )
                    omit(
                        f"{'file' if group == 'files' else 'test'}:{path}", name, reason
                    )
        return ContextSelection(deepcopy(working), deepcopy(omitted))
