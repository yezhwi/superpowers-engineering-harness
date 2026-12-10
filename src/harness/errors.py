"""Layer 0 Harness foundation exceptions with zero upward runtime imports."""

from __future__ import annotations


class ContextBuildError(ValueError):
    """Stable error category plus source detail; never a fallback Context."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        drift_codes: tuple[str, ...] | None = None,
    ) -> None:
        self.code = code
        self.drift_codes = drift_codes
        super().__init__(f"{code}: {detail}")
