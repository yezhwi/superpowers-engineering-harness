"""Alignment contract lifecycle, Decision records, and Interface Contract commands."""

from __future__ import annotations

import datetime
import sys
from typing import TYPE_CHECKING

import yaml

from harness.commands._common import (
    _cp,
    cp_harness_root,
    cp_load_task,
    cp_print,
)
from harness.commands._common import (
    publication_entry as _publication_entry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from harness import alignment


def _alignment_completeness_issues(
    harness_dir: Path, task: dict, document: dict, requirements: dict | None = None,
) -> list[alignment.AlignmentIssue]:
    """Return closure diagnostics from canonical task, requirement, and Decision facts.

    ``requirements`` is the document this admission already schema-checked.
    Omitting it reads ``requirements.yaml`` once.
    """
    if requirements is None:
        requirements = yaml.safe_load(
            _cp().source_access.read_text(harness_dir / "requirements.yaml")
        )
    records = requirements.get("requirements", []) if isinstance(requirements, dict) else []
    decisions = _cp().decision.load_decisions(harness_dir)
    proposed = {
        record["id"]
        for record in decisions
        if record["task_id"] == task["task"]["id"] and record["status"] == "PROPOSED"
    }
    return _cp().alignment.check_completeness(
        document,
        requirement_ids={record["id"] for record in records},
        critical_requirement_ids={
            record["id"] for record in records if record.get("priority") == "must"
        },
        proposed_decision_ids=proposed,
    )


def _architecture_mode(harness_dir: Path) -> str:
    gate_path = harness_dir / "gate.yaml"
    gate = yaml.safe_load(_cp().source_access.read_text(gate_path))
    _cp().quality_gate.validate_schema(gate, "gate.schema.json", gate_path)
    return gate["gate"].get("architecture", {}).get("mode", "off")


def _architecture_freeze_facts(
    harness_dir: Path,
    task: dict,
    *,
    require_existing_v2: bool,
) -> alignment.ArchitectureFreezeFacts:
    """Resolve facts after required-mode seal compatibility precheck."""
    from harness.architecture import ArchitectureError, architecture_fingerprint

    mode = _cp()._architecture_mode(harness_dir)
    if mode == "off":
        return _cp().alignment.ArchitectureFreezeFacts("off", None, ())
    if require_existing_v2:
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if not _cp().source_access.is_file(sealed_path):
            raise _cp().alignment.AlignmentError("CONTRACT_CHANGED")
        sealed = yaml.safe_load(_cp().source_access.read_text(sealed_path))
        _cp().quality_gate.validate_schema(
            sealed, "alignment-freeze.schema.json", sealed_path
        )
        if (
            sealed["version"] not in {2, 3}
            or sealed["task_id"] != task.get("task", {}).get("id")
            or sealed["architecture_mode"] != "required"
        ):
            raise _cp().alignment.AlignmentError("CONTRACT_CHANGED")
    scope = task.get("scope") or {}
    if "modules" not in scope:
        if require_existing_v2:
            raise _cp().alignment.AlignmentError("CONTRACT_CHANGED")
        raise ArchitectureError("ARCHITECTURE_SCOPE_DECLARATION_REQUIRED")
    declared = tuple(scope["modules"])
    if require_existing_v2 and sorted(sealed["declared_modules"]) != sorted(declared):
        raise _cp().alignment.AlignmentError("CONTRACT_CHANGED")
    model = _cp().architecture_store.load_architecture(harness_dir, required=True)
    assert model is not None
    known = {module.id for module in model.modules}
    if not set(declared) <= known:
        raise ArchitectureError("ARCHITECTURE_SCOPE_INVALID")
    return _cp().alignment.ArchitectureFreezeFacts(
        "required", architecture_fingerprint(model), declared
    )


def _read_only_alignment_readiness(harness_dir: Path, task: dict, document: dict):
    """Return closure/seal diagnostics without bootstrap or artifact mutation."""
    issues = _cp()._alignment_completeness_issues(harness_dir, task, document)
    decisions = _cp().decision.load_decisions(harness_dir)
    _cp().alignment.validate_freeze(document)
    sealed = harness_dir / "alignment-freeze.yaml"
    if not _cp().source_access.exists(sealed):
        return [*issues, _cp().alignment.AlignmentIssue("CONTRACT_CHANGED", "alignment.yaml")]
    facts = _cp()._architecture_freeze_facts(
        harness_dir, task, require_existing_v2=True
    ) if _cp()._architecture_mode(harness_dir) == "required" else _cp().alignment.ArchitectureFreezeFacts("off", None, ())
    impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
    return [
        *issues,
        *_cp().alignment.sealed_freeze_drift(
            harness_dir,
            document,
            decisions=decisions,
            boundary_refs=_cp().current_boundary_refs(document, impact.get("impact", {})),
            bootstrap_legacy_off=False,
            architecture_facts=facts,
        ),
    ]


def _alignment_next_action(issues: list[alignment.AlignmentIssue]) -> str:
    codes = {issue.code for issue in issues}
    if any(_cp().blocker_module.is_user_authority_blocker(code) for code in codes) or "OPEN_DECISION" in codes:
        return "stop and wait: USER_AUTHORITY_REQUIRED"
    if "OPEN_LOOP" in codes:
        return "clear open_loops in alignment.yaml, then harness align check"
    return "repair alignment.yaml, then harness align check"


def _print_authority_halt(code: str) -> None:
    """Stop signal for the agent. Not a Gate convergence decision."""
    cp_print("POLICY: USER_AUTHORITY_REQUIRED", file=sys.stderr)
    cp_print("DIRECTIVE: HALT_AND_WAIT", file=sys.stderr)
    cp_print(code, file=sys.stderr)


def _architecture_preflight_guidance(state: str, *, authority: bool) -> str:
    if authority:
        return {
            "SPECIFYING": "repair contract in SPECIFYING, then harness align freeze",
            "IMPLEMENTING": "harness transition SPECIFYING --reason SCOPE_DRIFT",
            "VERIFYING": "harness transition IMPLEMENTING, then enter SPECIFYING",
            "REVIEWING": "harness review outcome VERIFICATION_GAP --reason-code ARCHITECTURE_SCOPE_INCOMPLETE",
            "PLANNED": "harness task recover",
            "GATING": "harness gate, then after ESCALATED use harness task new",
            "BLOCKED": "harness resume",
            "REPRODUCING": "complete Finding lifecycle before recovery",
            "FIXING": "complete fix, then harness transition VERIFYING",
            "CONVERGED": "harness task recover",
            "DONE": "harness task new",
            "ESCALATED": "harness task new",
        }.get(state, "advance to SPECIFYING through legal transitions")
    return {
        "SPECIFYING": "repair Architecture and run harness align freeze",
        "IMPLEMENTING": "harness transition SPECIFYING --reason SCOPE_DRIFT",
        "VERIFYING": "harness transition IMPLEMENTING, then enter SPECIFYING",
        "REVIEWING": "harness review outcome VERIFICATION_GAP --reason-code ARCHITECTURE_SCOPE_INCOMPLETE",
        "GATING": "harness gate, then harness resume",
        "BLOCKED": "harness resume",
        "PLANNED": "harness transition IMPLEMENTING, then harness transition SPECIFYING --reason SCOPE_DRIFT",
        "CONVERGED": "harness transition DONE, then harness task new",
        "DONE": "harness task new",
        "ESCALATED": "harness task new",
    }.get(state, "advance to SPECIFYING through legal transitions")


def _print_preflight_failure(blockers) -> None:
    authority = next(
        (item for item in blockers if _cp().blocker_module.is_user_authority_blocker(item.code)),
        None,
    )
    state = cp_load_task(cp_harness_root()).get("state")
    if authority is not None:
        _cp()._print_authority_halt(authority.code)
        cp_print(
            f"Next: {_cp()._architecture_preflight_guidance(state, authority=True)}",
            file=sys.stderr,
        )
        return
    architecture_blocked = any(
        item.code.startswith("ARCHITECTURE_") for item in blockers
    )
    cp_print(
        "GATE_PREFLIGHT_BLOCKED"
        if architecture_blocked
        else "GATE_PREFLIGHT_MISSING_EVIDENCE",
        file=sys.stderr,
    )
    for blocker in blockers:
        cp_print(f"- {blocker.code}: {blocker.message}", file=sys.stderr)
    if architecture_blocked:
        cp_print(
            f"Next: {_cp()._architecture_preflight_guidance(state, authority=False)}",
            file=sys.stderr,
        )


def _print_alignment_freeze_blocked(issues: list[alignment.AlignmentIssue]) -> None:
    """Print freeze rejection diagnostics without Guard directives."""
    cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
    for issue in issues:
        cp_print(f"  {issue.subject_id or 'ALIGNMENT'}: {issue.code}", file=sys.stderr)
    cp_print(f"Next: {_cp()._alignment_next_action(issues)}", file=sys.stderr)


def _print_alignment_blocked(issues: list[alignment.AlignmentIssue]) -> None:
    authority = next(
        (
            issue for issue in issues
            if issue.code == "OPEN_DECISION"
            or _cp().blocker_module.is_user_authority_blocker(issue.code)
        ),
        None,
    )
    if authority:
        _cp()._print_authority_halt(authority.code)
    cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
    for issue in issues:
        cp_print(f"  {issue.subject_id or 'ALIGNMENT'}: {issue.code}", file=sys.stderr)
    if authority is None:
        cp_print(f"Next: {_cp()._alignment_next_action(issues)}", file=sys.stderr)


@_publication_entry
def cmd_align(command: str, *, reason: str | None = None) -> int:
    """Bootstrap or inspect one Alignment artifact without workflow changes."""
    harness_dir = cp_harness_root()
    path = harness_dir / "alignment.yaml"
    if command == "init":
        if _cp().source_access.exists(path):
            cp_print("ALIGNMENT_EXISTS", file=sys.stderr)
            return 1
        task = cp_load_task(harness_dir)
        requirements = yaml.safe_load(_cp().source_access.read_text(harness_dir / "requirements.yaml"))
        records = requirements.get("requirements", [])
        acs = [
            {"id": f"AC-{index:03d}", "description": record["statement"], "requirement_ids": [record["id"]]}
            for index, record in enumerate(records, 1)
        ]
        document = {
            "version": 1, "task_id": task["task"]["id"],
            "goal": {"summary": task["task"]["title"] or "Alignment draft"},
            "scope": {"in": ["task contract"], "out": ["unspecified"]},
            "non_goals": [], "boundaries": [], "constraints": [], "assumptions": [],
            "acceptance_criteria": acs, "implementation_surfaces": [], "verification": [],
            "decision_ids": [], "interface_contract_ids": [], "open_questions": [],
            "open_decisions": [], "open_loops": [],
            "freeze": {"frozen": False, "frozen_at": None, "contract_hash": None},
        }
        _cp().transaction.atomic_write(path, yaml.safe_dump(document, sort_keys=False).encode())
        cp_print("ALIGNMENT_DRAFT_CREATED")
        return 0
    try:
        document = _cp().alignment.load_alignment(harness_dir)
    except _cp().alignment.AlignmentError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 1
    if command == "revise":
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if not reason or not reason.strip():
            cp_print("ALIGNMENT_REVISION_REASON_REQUIRED", file=sys.stderr)
            return 2
        try:
            task = cp_load_task(harness_dir)
            if task.get("state") in {"DONE", "CONVERGED"}:
                cp_print("ALIGNMENT_REVISION_NOT_ALLOWED", file=sys.stderr)
                return 1
            if not document["freeze"]["frozen"] or not _cp().source_access.exists(sealed_path):
                cp_print("ALIGNMENT_NOT_FROZEN", file=sys.stderr)
                return 1
            document.setdefault("revisions", []).append(
                {
                    "reason": reason,
                    "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
                    "previous_contract_hash": document["freeze"]["contract_hash"],
                }
            )
            document["freeze"] = {
                "frozen": False, "frozen_at": None, "contract_hash": None
            }
            _cp().quality_gate.validate_schema(document, "alignment.schema.json", path)
            staged = _cp().transaction.stage(
                harness_dir,
                [
                    _cp().transaction.StagedArtifact(
                        "alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode()
                    )
                ],
            )
            _cp().transaction.publish(
                harness_dir,
                staged,
                replace_paths=frozenset({"alignment.yaml"}),
                delete_paths=frozenset({"alignment-freeze.yaml"}),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            cp_print(f"ALIGNMENT_REVISION_FAILED: {exc}", file=sys.stderr)
            return 2
        cp_print("ALIGNMENT_REVISED")
        return 0
    if command == "freeze":
        sealed_path = harness_dir / "alignment-freeze.yaml"
        if document["freeze"]["frozen"] or _cp().source_access.exists(sealed_path):
            cp_print("ALIGNMENT_ALREADY_FROZEN", file=sys.stderr)
            return 1
        try:
            import hashlib

            from harness.context.freshness import capture, digest, require_fresh

            def capture_freeze_inputs():
                versions = capture(harness_dir)
                # Context versions Decision membership/index, not every raw body.
                versions['freeze_decision_records'] = {
                    member.name: hashlib.sha256(_cp().source_access.read_regular_bytes_beneath(
                        member.absolute(), harness_dir.absolute()
                    )).hexdigest()
                    for member in _cp().source_access.members(harness_dir / 'decisions', 'DEC-*.yaml')
                }
                return versions

            before = capture_freeze_inputs()
            original_alignment = _cp().source_access.read_regular_bytes_beneath(
                path.absolute(), harness_dir.absolute()
            )
            if yaml.safe_load(original_alignment) != document:
                raise _cp().alignment.AlignmentError("CONTEXT_STALE")
            task = cp_load_task(harness_dir)
            decisions = _cp().decision.load_decisions(harness_dir)
            issues = _cp()._alignment_completeness_issues(harness_dir, task, document)
            if issues:
                _cp()._print_alignment_freeze_blocked(issues)
                return 1
            impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
            facts = _cp()._architecture_freeze_facts(
                harness_dir, task, require_existing_v2=False
            )
            document["freeze"] = {
                "frozen": True,
                "frozen_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "contract_hash": None,
            }
            document["freeze"]["contract_hash"] = _cp().alignment.contract_hash(document)
            boundary_refs = _cp().current_boundary_refs(document, impact.get("impact", {}))
            from harness._scope_replay import SCOPE_FILES, freeze_scope_facts

            # These are untrusted candidate facts, not an authority verdict.
            # Strict replay below must see the complete prospective freeze.
            candidate_scope = None
            if any(_cp().source_access.exists(harness_dir / name) for name in SCOPE_FILES):
                scope_seal_path = harness_dir / 'test-scope-seal.yaml'
                scope_seal = yaml.safe_load(_cp().source_access.read_text(scope_seal_path))
                try:
                    _cp().quality_gate.validate_schema(scope_seal, 'test-scope-seal.schema.json', scope_seal_path)
                except _cp().quality_gate.InvalidHarnessState as exc:
                    raise _cp().alignment.AlignmentError('ALIGNMENT_FREEZE_INVALID') from exc
                candidate_scope = {
                    'baseline_hash': scope_seal['baseline_hash'],
                    'origin_decisions': scope_seal['origin_decisions'],
                }
            record = _cp().alignment.freeze_record(
                document,
                decisions=decisions,
                boundary_refs=boundary_refs,
                architecture_mode=facts.mode,
                architecture_fingerprint=facts.fingerprint,
                declared_modules=facts.declared_modules,
                test_scope=candidate_scope,
            )
            _cp().quality_gate.validate_schema(record, "alignment-freeze.schema.json", sealed_path)
            artifacts = (
                _cp().transaction.StagedArtifact("alignment.yaml", yaml.safe_dump(document, sort_keys=False).encode()),
                _cp().transaction.StagedArtifact("alignment-freeze.yaml", yaml.safe_dump(record, sort_keys=False).encode()),
            )
            expected = {**before, 'files': dict(before['files']),
                        'declared_files': dict(before['declared_files'])}
            for artifact in artifacts:
                version = 'sha256:' + hashlib.sha256(artifact.content).hexdigest()
                expected['files'][artifact.relative_path] = version
                reference = f'{harness_dir.name}/{artifact.relative_path}'
                if reference in expected['declared_files']:
                    expected['declared_files'][reference] = version
            expected['control_plane_hash'] = digest(expected['files'])

            def validate_candidate():
                # Own active journal is expected here; no ordinary re-admission.
                for _ in range(2):
                    require_fresh(expected, capture_freeze_inputs())
                    if freeze_scope_facts(harness_dir) != candidate_scope:
                        raise _cp().alignment.AlignmentError('ALIGNMENT_FREEZE_INVALID')

            staged = _cp().transaction.stage(harness_dir, list(artifacts))
            require_fresh(before, capture_freeze_inputs())
            _cp().transaction.publish(
                harness_dir, staged, replace_paths=frozenset({"alignment.yaml"}),
                expected_sources={'alignment.yaml': original_alignment, 'alignment-freeze.yaml': None},
                expected_artifacts=artifacts, after_publish=validate_candidate, durable=True,
            )
        except (_cp().alignment.AlignmentError, _cp().decision.DecisionError, ValueError, KeyError, TypeError) as exc:
            cp_print(f"ALIGNMENT_FREEZE_INVALID: {exc}", file=sys.stderr)
            return 2
        except yaml.YAMLError:
            # Parser diagnostics can contain the rejected source payload.
            cp_print("ALIGNMENT_FREEZE_INVALID", file=sys.stderr)
            return 2
        except OSError as exc:
            cp_print(f"ALIGNMENT_FREEZE_FAILED: {exc}", file=sys.stderr)
            return 2
        cp_print("ALIGNMENT_FROZEN")
        return 0
    if command == "status":
        if not document["freeze"]["frozen"]:
            cp_print("Alignment: BLOCKED")
            cp_print("Freeze: UNFROZEN")
            return 0
        try:
            issues = _cp()._read_only_alignment_readiness(
                harness_dir, cp_load_task(harness_dir), document
            )
        except (_cp().alignment.AlignmentError, _cp().decision.DecisionError, ValueError) as exc:
            frozen_hash = document["freeze"].get("contract_hash")
            if (
                frozen_hash and frozen_hash != _cp().alignment.contract_hash(document)
            ) or str(exc) == "CONTRACT_CHANGED":
                _cp()._print_authority_halt("CONTRACT_CHANGED")
            cp_print("Alignment: BLOCKED")
            cp_print(str(exc), file=sys.stderr)
            return 1
        if issues:
            cp_print("Alignment: BLOCKED")
            _cp()._print_alignment_blocked(issues)
            return 1
        cp_print("Alignment: READY")
        cp_print("Freeze: FROZEN")
        return 0
    if command == "diff":
        if not document["freeze"]["frozen"]:
            cp_print("ALIGNMENT_UNFROZEN", file=sys.stderr)
            return 1
        try:
            decisions = _cp().decision.load_decisions(harness_dir)
            impact = yaml.safe_load(_cp().source_access.read_text(harness_dir / "impact.yaml"))
            issues = _cp().alignment.sealed_freeze_drift(
                harness_dir,
                document,
                decisions=decisions,
                boundary_refs=_cp().current_boundary_refs(document, impact.get("impact", {})),
                bootstrap_legacy_off=False,
                architecture_facts=_cp()._architecture_freeze_facts(
                    harness_dir, cp_load_task(harness_dir), require_existing_v2=True
                ) if _cp()._architecture_mode(harness_dir) == "required" else _cp().alignment.ArchitectureFreezeFacts("off", None, ()),
            )
        except _cp().alignment.AlignmentError as exc:
            stored = document["freeze"].get("contract_hash")
            if (
                stored and stored != _cp().alignment.contract_hash(document)
            ) or str(exc) == "CONTRACT_CHANGED":
                _cp()._print_authority_halt("CONTRACT_CHANGED")
                return 1
            cp_print(str(exc), file=sys.stderr)
            return 1
        except (_cp().decision.DecisionError, ValueError) as exc:
            cp_print(str(exc), file=sys.stderr)
            return 1
        current = _cp().alignment.contract_hash(document)
        cp_print(f"Frozen: {document['freeze']['contract_hash']}")
        cp_print(f"Current: {current}")
        if issues:
            _cp()._print_alignment_blocked(issues)
            return 1
        return 0
    task = cp_load_task(harness_dir)
    try:
        issues = _cp()._read_only_alignment_readiness(
            harness_dir, task, document
        )
    except (_cp().alignment.AlignmentError, _cp().decision.DecisionError, ValueError) as exc:
        code = str(exc)
        frozen_hash = document["freeze"].get("contract_hash")
        changed = bool(frozen_hash and frozen_hash != _cp().alignment.contract_hash(document))
        label = "CONTRACT_CHANGED" if changed or code == "CONTRACT_CHANGED" else "ALIGNMENT_FREEZE_INVALID"
        if label == "CONTRACT_CHANGED":
            _cp()._print_authority_halt(label)
        cp_print("ALIGNMENT_BLOCKED", file=sys.stderr)
        cp_print(f"  {label}: {exc}", file=sys.stderr)
        if label != "CONTRACT_CHANGED":
            cp_print("Next: repair alignment.yaml, then harness align check", file=sys.stderr)
        return 1
    if issues:
        _cp()._print_alignment_blocked(issues)
        return 1
    cp_print("ALIGNMENT_READY")
    return 0


def _decision_document(args) -> dict:
    fields = ('topic', 'question', 'context', 'option', 'recommend', 'reason', 'tradeoff', 'scope', 'constraint')
    filename = getattr(args, 'source_file', None)
    if filename is not None:
        if any(getattr(args, field, None) for field in fields):
            raise ValueError('DECISION_PROPOSAL_ARGUMENTS_INVALID')
        path = _cp().Path(filename).absolute()
        document = yaml.safe_load(_cp().source_access.read_regular_bytes_beneath(path, path.parent))
        allowed = {'topic', 'question', 'context', 'options', 'recommendation', 'scope', 'constraints'}
        if not isinstance(document, dict) or set(document) != allowed:
            raise ValueError('DECISION_PROPOSAL_INVALID')
        return document
    if any(not getattr(args, field, None) for field in fields[:6]):
        raise ValueError('DECISION_PROPOSAL_ARGUMENTS_INVALID')
    options = []
    for value in args.option:
        option_id, separator, description = value.partition("=")
        if not separator or not option_id or not description:
            raise ValueError("DECISION_OPTION_INVALID")
        options.append({"id": option_id, "description": description})
    return {
        "topic": args.topic,
        "question": args.question,
        "context": args.context,
        "options": options,
        "recommendation": {
            "option": args.recommend,
            "reasons": args.reason,
            "tradeoffs": args.tradeoff,
        },
        "scope": args.scope,
        "constraints": args.constraint,
    }


@_publication_entry
def cmd_decision(args) -> int:
    """Route decision commands without leaking schema errors through CLI."""
    import yaml

    harness_dir = cp_harness_root()
    try:
        if args.decision_command == "propose":
            record = _cp().decision.propose(harness_dir, _cp()._decision_document(args))
        elif args.decision_command == "accept":
            record = _cp().decision.load_decision(harness_dir, args.id)
            source = args.source or (
                "accepted_recommendation"
                if args.option == record["recommendation"]["option"]
                else "user_override"
            )
            record = _cp().decision.accept(harness_dir, args.id, args.option, source)
        elif args.decision_command == "reject":
            record = _cp().decision.reject(harness_dir, args.id, args.reason)
        elif args.decision_command == "supersede":
            _, record = _cp().decision.supersede(
                harness_dir, args.id, _cp()._decision_document(args)
            )
        elif args.decision_command == "reindex":
            _cp().decision.reindex(harness_dir)
            cp_print("OK: decision index rebuilt")
            return 0
        elif args.decision_command == "list":
            cp_print(yaml.safe_dump(_cp().decision.load_decisions(harness_dir), sort_keys=False))
            return 0
        elif args.decision_command == "show":
            cp_print(
                yaml.safe_dump(
                    _cp().decision.load_decision(harness_dir, args.id), sort_keys=False
                )
            )
            return 0
        else:
            cp_print("DECISION_COMMAND_INVALID", file=sys.stderr)
            return 2
    except (OSError, yaml.YAMLError):
        cp_print('DECISION_PROPOSAL_SOURCE_INVALID', file=sys.stderr)
        return 2
    except (_cp().decision.DecisionError, ValueError) as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    cp_print(f"OK: {record['id']} {record['status']}")
    return 0


@_publication_entry
def cmd_interface(args) -> int:
    """Route external interface contract commands."""
    import yaml

    domain = _cp().interface_contract
    harness_dir = cp_harness_root()
    try:
        if args.interface_command == "declare":
            record = domain.declare(
                harness_dir,
                {
                    "name": args.name,
                    "kind": args.kind,
                    "visibility": "external",
                    "consumers": args.consumer,
                    "inputs": {"description": args.input},
                    "outputs": {"description": args.output},
                    "errors": {"description": args.error},
                    "compatibility": {
                        "classification": args.compatibility,
                        "rationale": args.rationale,
                        "migration": args.migration,
                    },
                    "versioning": {"required": False, "strategy": None},
                    "observability": {"contract": "observability.yaml"},
                    "decision_refs": args.decision_ref,
                    "verification": [],
                },
            )
        elif args.interface_command == "verify":
            record = domain.verify(harness_dir, args.id, args.evidence)
        elif args.interface_command == "approve-breaking":
            record = domain.approve_breaking(harness_dir, args.id, args.reason)
        elif args.interface_command == "list":
            cp_print(
                yaml.safe_dump(
                    domain.load_interface_contracts(harness_dir), sort_keys=False
                )
            )
            return 0
        elif args.interface_command == "show":
            cp_print(
                yaml.safe_dump(
                    domain.load_interface_contract(harness_dir, args.id),
                    sort_keys=False,
                )
            )
            return 0
        else:
            cp_print("INTERFACE_COMMAND_INVALID", file=sys.stderr)
            return 2
    except domain.InterfaceContractError as exc:
        cp_print(str(exc), file=sys.stderr)
        return 2
    cp_print(f"OK: {record['id']} {record['status']}")
    return 0
