"""Layer 0 opt-in structured JSONL diagnostic channel (HARNESS_DEBUG=1).

Emits bounded single-line JSON records to ``sys.stderr`` strictly when
``HARNESS_DEBUG`` is enabled. Remains completely silent when unset, never
writes to ``sys.stdout``, and never raises on stream or serialization errors.
"""

from __future__ import annotations

import datetime
import json
import os
import sys

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_MAX_EVENT_CHARS = 4096
_MAX_FALLBACK_EVENT_NAME_CHARS = 256


def is_debug_enabled() -> bool:
    """Return True iff ``HARNESS_DEBUG`` requests opt-in debug diagnostics."""
    return os.environ.get("HARNESS_DEBUG", "").strip().lower() in _TRUTHY_VALUES


def _encode_event(event: object, fields: dict[str, object]) -> str:
    event_name = str(event)
    payload: dict[str, object] = {
        "ts": datetime.datetime.now(datetime.UTC).isoformat(),
        "level": "DEBUG",
        "event": event_name,
    }
    for key, value in fields.items():
        if key not in payload:
            payload[key] = value
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
        default=str,
    )
    if len(encoded) <= _MAX_EVENT_CHARS:
        return encoded
    fallback = {
        "ts": payload["ts"],
        "level": "DEBUG",
        "event": event_name[:_MAX_FALLBACK_EVENT_NAME_CHARS],
        "truncated": True,
    }
    return json.dumps(
        fallback,
        sort_keys=True,
        ensure_ascii=True,
        separators=(",", ":"),
    )


def emit_debug(event: str, **fields: object) -> None:
    """Emit one bounded JSONL diagnostic event when ``HARNESS_DEBUG`` is active."""
    if not is_debug_enabled():
        return
    stream = sys.stderr
    if stream is None:
        return
    try:
        write = getattr(stream, "write", None)
        if not callable(write):
            return
        write(_encode_event(event, fields) + "\n")
        flush = getattr(stream, "flush", None)
        if callable(flush):
            flush()
    except (OSError, ValueError, TypeError):
        pass
