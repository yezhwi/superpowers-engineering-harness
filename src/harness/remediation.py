"""Read-only recovery guidance for Harness diagnostic codes."""

from __future__ import annotations

from dataclasses import dataclass

from .blockers import RECOVERY_POLICY, is_user_authority_blocker


@dataclass(frozen=True)
class Remediation:
    code: str
    reason: str
    next_step: str


_EXACT = {
    "TASK_ID_ALREADY_USED": Remediation(
        "TASK_ID_ALREADY_USED",
        "The requested numeric task identity is reserved by the current task, history or decisions.",
        "Choose an unused TASK ID and retry the original command. Do not delete history or decisions to bypass the reservation.",
    ),
    "TASK_ID_RESERVATION_INVALID": Remediation(
        "TASK_ID_RESERVATION_INVALID",
        "A task identity source cannot be read or validated; this is not proof that the ID is unused.",
        "Inspect the current identity, history task documents and Decision records/index; restore valid sources only with appropriate authority. Do not delete or rewrite history/decisions to bypass validation. Only a no-scope legacy task with a malformed current string can use harness task migrate-id <unused-ID> for identity repair; this does not repair scope or accept decisions.",
    ),
    "EVIDENCE_TEST_EXECUTION_INVALID": Remediation(
        "EVIDENCE_TEST_EXECUTION_INVALID",
        "Test proof lacks qualifying actual test calls or contains collection/setup/internal or unchecked checker errors.",
        "Collect a fresh supported pytest execution for the exact target; do not rewrite old receipts. Diagnose setup or unsupported reporters before retrying.",
    ),
    "PLAN_STALE": Remediation(
        "PLAN_STALE",
        "Plan semantic digest differs from its execution record.",
        "Run: harness plan sync-fingerprint (only when execution is empty)",
    ),
    "PLAN_EXECUTION_NOT_EMPTY": Remediation(
        "PLAN_EXECUTION_NOT_EMPTY",
        "Execution history is immutable and cannot be rebound to a changed Plan.",
        "Run: harness check admission; then revise through normal implementation recovery.",
    ),
    "RELATED_COVERED_TEST_REQUIRED": Remediation(
        "RELATED_COVERED_TEST_REQUIRED",
        "Related test evidence needs an explicit covered test selector.",
        "Run: harness evidence run --type unit_test --scope related --covered-test path/to/test.py::test_name --command '<test command>'",
    ),
    "TASK_CLASSIFICATION_REQUIRED": Remediation(
        "TASK_CLASSIFICATION_REQUIRED",
        "A CREATED task must record a seven-dimension risk classification before advancing.",
        "Run: harness task classify --level Q1|Q2|Q3 --scope <low|high> --contract <none|low|high> --data <none|low|high> --authorization <none|low|high> --security <none|low|high> --concurrency <none|low|high> --deployment <none|low|high>",
    ),
    "PROFILE_ENTRY_STATE_REQUIRED": Remediation(
        "PROFILE_ENTRY_STATE_REQUIRED",
        "CLASSIFIED tasks enter IMPLEMENTING under FAST (Q1) or SPECIFYING under STANDARD/STRICT (Q2/Q3).",
        "Run: harness transition IMPLEMENTING (for Q1/FAST) or harness transition SPECIFYING (for Q2/Q3)",
    ),
    "MINIMAL_IMPLEMENTATION_REQUIRED": Remediation(
        "MINIMAL_IMPLEMENTATION_REQUIRED",
        "PLANNED tasks must record a schema-valid Minimal Implementation Decision Ladder check before IMPLEMENTING.",
        "Run: harness check minimal --file <path/to/minimal-decision.yaml>",
    ),
    "REALIGN_REASON_REQUIRED": Remediation(
        "REALIGN_REASON_REQUIRED",
        "Returning from IMPLEMENTING to SPECIFYING requires an explicit realignment reason code.",
        "Run: harness transition SPECIFYING --reason CONTRACT_CHANGED|SCOPE_DRIFT|NEW_REQUIRED_DECISION",
    ),
    "RISK_ESCALATION_REQUIRED": Remediation(
        "RISK_ESCALATION_REQUIRED",
        "Current changes or realignment exceed the active risk level and require monotonic risk escalation.",
        "Run: harness task escalate --level Q2|Q3 --reason '<escalation reason>'",
    ),
    "CONTRACT_ADMISSION_BLOCKED": Remediation(
        "CONTRACT_ADMISSION_BLOCKED",
        "SPECIFYING -> PLANNED requires complete alignment, frozen seal, and non-empty automated test bindings.",
        "Run: harness check admission",
    ),
    "IMPACT_ANALYSIS_REQUIRED": Remediation(
        "IMPACT_ANALYSIS_REQUIRED",
        "STANDARD/STRICT verification entry requires at least one declared related test in impact.required_tests.",
        "Run: harness impact add-test <tests/test_target.py>",
    ),
    "COMPLEXITY_REVIEW_REQUIRED": Remediation(
        "COMPLEXITY_REVIEW_REQUIRED",
        "STANDARD/STRICT transition VERIFYING -> REVIEWING requires fresh complexity-review evidence.",
        "Run: harness review complexity --file <path/to/complexity-review.yaml>",
    ),
}


def explain(code: str) -> Remediation | None:
    """Return safe operator guidance without reading or changing task state."""
    if code in _EXACT:
        return _EXACT[code]
    if is_user_authority_blocker(code):
        return Remediation(
            code,
            "This change needs an explicit user decision or authority.",
            "User action required: review impact and record an explicit Decision.",
        )
    recovery = RECOVERY_POLICY.get(code)
    if recovery is None:
        return None
    return Remediation(
        code,
        f"Gate recovery target is {recovery}.",
        "Run: harness status; then run: harness resume",
    )
