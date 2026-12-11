"""Two-phase safe manual cleanup for legacy `.harness/.publication-retained/`.

Enforces ``publication_admission`` (process-shared ``telemetry_lock`` plus
pending-publication check), legacy-only layout admission, component-wise
no-follow root opening, empty ``.transactions/``, deterministic SHA-256 plan
binding, strict allowlist classification, and descriptor-pinned ``O_NOFOLLOW``
deletion immune to macOS ``ENAMETOOLONG`` and symlink traversal.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import publication_fs as fs
from .publication_core import (
    DIR_OPEN_FLAGS,
    REG_READ_FLAGS,
    canonical_json_bytes,
    sha256_hex,
)
from .storage.layout import StorageError, require_layout_admission
from .transaction_recovery import PublicationAdmissionError, publication_admission

PLAN_PREFIX = "retention-prune-plan/v1:"
PLAN_ID_PATTERN = re.compile(r"^retention-prune-plan/v1:[0-9a-f]{64}$")
DEFAULT_KEEP_REPLACEMENTS = 3
TASK_REPLACEMENT_PATTERN = re.compile(r"^task-replacement-[0-9a-f]{32}$")
STAGE_PATTERN = re.compile(r"^stage-[0-9a-f]{32}$")
TX_FRAME_PATTERN = re.compile(r"^[0-9a-f]{32}$")
STATE_FRAME_PATTERN = re.compile(r"^state-([0-9]{8})\.json$")
TERMINAL_STATES = frozenset({"COMMITTED", "ABORTED"})
MAX_METADATA_BYTES = 1024 * 1024


class RetentionPruneError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def empty_counts() -> dict[str, int]:
    return {
        "candidates": 0,
        "kept": 0,
        "protected": 0,
        "removed_slots": 0,
        "removed_files": 0,
        "removed_dirs": 0,
        "logical_bytes": 0,
        "disk_bytes": 0,
    }


def result(
    plan_id: str,
    reason: str,
    counts: dict[str, int],
    phase: str,
    mutation_started: bool,
    *,
    keep: int = DEFAULT_KEEP_REPLACEMENTS,
    candidates: list[str] | None = None,
    kept: list[str] | None = None,
    protected: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "plan_id": plan_id,
        "reason": reason,
        "keep": keep,
        "counts": counts,
        "phase": phase,
        "mutation_started": mutation_started,
    }
    if candidates is not None:
        value["candidates"] = candidates
    if kept is not None:
        value["kept"] = kept
    if protected is not None:
        value["protected"] = protected
    return value


def _node_identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)]


def _read_small_regular_json(dir_fd: int, name: str) -> dict[str, Any] | None:
    try:
        fd = os.open(name, REG_READ_FLAGS, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(MAX_METADATA_BYTES + 1)
        if len(raw) > MAX_METADATA_BYTES:
            return None
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, UnicodeError, ValueError, TypeError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def _is_exact_int(value: Any, expected: int) -> bool:
    return type(value) is int and value == expected


def _is_valid_stage_slot(slot_fd: int) -> bool:
    doc = _read_small_regular_json(slot_fd, "retained.json")
    return doc is not None and _is_exact_int(doc.get("version"), 1)


def _is_terminal_tx_frame(slot_fd: int, slot_name: str) -> bool:
    active = _read_small_regular_json(slot_fd, "active.json")
    if active is None or active.get("id") != slot_name or not _is_exact_int(active.get("version"), 2):
        return False
    highest_seq = -1
    highest_name: str | None = None
    try:
        with os.scandir(slot_fd) as entries:
            for entry in entries:
                matched = STATE_FRAME_PATTERN.fullmatch(entry.name)
                if not matched:
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    return False
                if not stat.S_ISREG(info.st_mode):
                    return False
                seq = int(matched.group(1))
                if seq > highest_seq:
                    highest_seq = seq
                    highest_name = entry.name
    except OSError:
        return False
    if highest_name is None:
        return False
    frame = _read_small_regular_json(slot_fd, highest_name)
    if (
        frame is None
        or not _is_exact_int(frame.get("version"), 2)
        or not _is_exact_int(frame.get("sequence"), highest_seq)
    ):
        return False
    operation = frame.get("operation")
    return (
        isinstance(operation, dict)
        and _is_exact_int(operation.get("version"), 2)
        and operation.get("id") == slot_name
        and operation.get("state") in TERMINAL_STATES
    )


def _has_previous_dir(slot_fd: int, expected_dev: int) -> bool:
    try:
        info = os.stat("previous", dir_fd=slot_fd, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_dev == expected_dev


def _measure_tree_fd(parent_fd: int, name: str, expected_dev: int) -> tuple[int, int]:
    """Iteratively measure subtree bytes using O(depth) FDs; fail closed on unreadable subdirs."""
    logical_bytes = 0
    disk_bytes = 0
    try:
        root_fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise RetentionPruneError("UNINSPECTABLE_SUBTREE") from exc
    frames: list[list[Any]] = [[root_fd, None]]
    try:
        while frames:
            frame = frames[-1]
            cur_fd, pending = frame
            if pending is None:
                if os.fstat(cur_fd).st_dev != expected_dev:
                    raise RetentionPruneError("CROSS_DEVICE_DETECTED")
                child_names: list[str] = []
                try:
                    with os.scandir(cur_fd) as entries:
                        for entry in entries:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode):
                                if info.st_dev != expected_dev:
                                    raise RetentionPruneError("CROSS_DEVICE_DETECTED")
                                child_names.append(entry.name)
                            else:
                                logical_bytes += info.st_size
                                disk_bytes += info.st_blocks * 512
                except OSError as exc:
                    raise RetentionPruneError("UNINSPECTABLE_SUBTREE") from exc
                frame[1] = child_names
                continue
            if pending:
                next_name = pending.pop()
                try:
                    next_fd = os.open(next_name, DIR_OPEN_FLAGS, dir_fd=cur_fd)
                except OSError as exc:
                    raise RetentionPruneError("UNINSPECTABLE_SUBTREE") from exc
                frames.append([next_fd, None])
                continue
            os.close(cur_fd)
            frames.pop()
    except BaseException:
        for frame in reversed(frames):
            try:
                os.close(frame[0])
            except OSError:
                pass
        raise
    return logical_bytes, disk_bytes


@contextmanager
def _admitted_retention_session(harness_dir: Path):
    """Hold process-shared publication admission and map errors to stable prune codes."""
    try:
        with publication_admission(harness_dir):
            yield
    except PublicationAdmissionError as exc:
        message = str(exc)
        if message.startswith("STORE_"):
            raise RetentionPruneError(message.split(":", 1)[0].strip()) from exc
        raise RetentionPruneError("PENDING_PUBLICATION") from exc


def _require_empty_transactions(root_fd: int) -> None:
    try:
        tx_fd = os.open(".transactions", DIR_OPEN_FLAGS, dir_fd=root_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RetentionPruneError("PENDING_PUBLICATION") from exc
    try:
        with os.scandir(tx_fd) as entries:
            if next(entries, None) is not None:
                raise RetentionPruneError("PENDING_PUBLICATION")
    except OSError as exc:
        raise RetentionPruneError("PENDING_PUBLICATION") from exc
    finally:
        os.close(tx_fd)


def _open_verified_legacy_root(harness_dir: Path) -> tuple[int, list[int]]:
    try:
        layout = require_layout_admission(harness_dir)
    except StorageError as exc:
        raise RetentionPruneError(exc.code) from exc
    if layout.mode == "bound":
        raise RetentionPruneError("STORE_RETENTION_PRUNE_UNSUPPORTED")
    if layout.mode != "legacy":
        raise RetentionPruneError(layout.code or "STORAGE_BLOCKED")
    try:
        root_fd = fs.open_directory(harness_dir)
    except (OSError, ValueError) as exc:
        raise RetentionPruneError("HARNESS_ROOT_INVALID") from exc
    try:
        root_info = os.fstat(root_fd)
        _require_empty_transactions(root_fd)
        return root_fd, _node_identity(root_info)
    except BaseException:
        os.close(root_fd)
        raise


def _open_retained_dir(root_fd: int, expected_dev: int) -> tuple[int, list[int]] | None:
    """Open .publication-retained no-follow first, then validate via fstat."""
    try:
        retained_fd = os.open(".publication-retained", DIR_OPEN_FLAGS, dir_fd=root_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RetentionPruneError("RETENTION_ROOT_INVALID") from exc
    try:
        ret_info = os.fstat(retained_fd)
        if not stat.S_ISDIR(ret_info.st_mode) or ret_info.st_dev != expected_dev:
            raise RetentionPruneError("RETENTION_ROOT_INVALID")
        return retained_fd, _node_identity(ret_info)
    except BaseException:
        os.close(retained_fd)
        raise


def _classify_retained_entry(
    retained_fd: int,
    name: str,
    info: os.stat_result,
    expected_dev: int,
) -> tuple[str, str]:
    if stat.S_ISLNK(info.st_mode):
        return "protected", "SYMLINK_PROTECTED"
    if not stat.S_ISDIR(info.st_mode):
        return "protected", "UNRECOGNIZED_OR_UNSAFE"
    if info.st_dev != expected_dev:
        return "protected", "CROSS_DEVICE_PROTECTED"
    try:
        slot_fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=retained_fd)
    except OSError:
        return "protected", "UNRECOGNIZED_OR_UNSAFE"
    try:
        if os.fstat(slot_fd).st_dev != expected_dev:
            return "protected", "CROSS_DEVICE_PROTECTED"
        if TASK_REPLACEMENT_PATTERN.fullmatch(name):
            if _has_previous_dir(slot_fd, expected_dev):
                return "task_replacement", "OK"
            return "protected", "UNRECOGNIZED_OR_UNSAFE"
        if STAGE_PATTERN.fullmatch(name):
            if _is_valid_stage_slot(slot_fd):
                return "stage", "OK"
            return "protected", "UNRECOGNIZED_OR_UNSAFE"
        if TX_FRAME_PATTERN.fullmatch(name):
            if _is_terminal_tx_frame(slot_fd, name):
                return "transaction_frame", "OK"
            return "protected", "NON_TERMINAL_OR_UNRECOGNIZED"
        return "protected", "UNRECOGNIZED_OR_UNSAFE"
    finally:
        os.close(slot_fd)


def _build_plan(harness_dir: Path, keep: int) -> dict[str, Any]:
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 0:
        raise RetentionPruneError("INVALID_ARGUMENTS")
    root_fd, root_identity = _open_verified_legacy_root(harness_dir)
    try:
        expected_dev = root_identity[0]
        opened_retained = _open_retained_dir(root_fd, expected_dev)
        if opened_retained is None:
            basis = {
                "version": 1,
                "keep": keep,
                "root": root_identity,
                "retained": None,
                "candidates": [],
            }
            return {
                "plan_id": PLAN_PREFIX + sha256_hex(canonical_json_bytes(basis)),
                "root_identity": root_identity,
                "retained_identity": None,
                "candidates": [],
                "kept": [],
                "protected": [],
                "counts": empty_counts(),
            }
        retained_fd, retained_identity = opened_retained
        try:
            replacements: list[tuple[int, str, list[int]]] = []
            direct_candidates: list[dict[str, Any]] = []
            protected: list[dict[str, str]] = []
            with os.scandir(retained_fd) as entries:
                entry_items = sorted(entries, key=lambda item: item.name)
            for entry in entry_items:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    protected.append({"name": entry.name, "reason": "UNRECOGNIZED_OR_UNSAFE"})
                    continue
                kind, detail = _classify_retained_entry(
                    retained_fd, entry.name, info, expected_dev
                )
                if kind == "task_replacement":
                    replacements.append((info.st_mtime_ns, entry.name, _node_identity(info)))
                elif kind in {"stage", "transaction_frame"}:
                    direct_candidates.append(
                        {"name": entry.name, "kind": kind, "identity": _node_identity(info)}
                    )
                else:
                    protected.append({"name": entry.name, "reason": detail})

            replacements.sort(key=lambda item: (item[0], item[1]), reverse=True)
            kept = sorted(item[1] for item in replacements[:keep])
            for _mtime, name, ident in replacements[keep:]:
                direct_candidates.append(
                    {"name": name, "kind": "task_replacement", "identity": ident}
                )
            direct_candidates.sort(key=lambda item: item["name"])

            verified_candidates: list[dict[str, Any]] = []
            counts = empty_counts()
            for candidate in direct_candidates:
                try:
                    logical_bytes, disk_bytes = _measure_tree_fd(
                        retained_fd, candidate["name"], expected_dev
                    )
                except RetentionPruneError as exc:
                    protected.append({"name": candidate["name"], "reason": exc.code})
                    continue
                verified_candidates.append(candidate)
                counts["logical_bytes"] += logical_bytes
                counts["disk_bytes"] += disk_bytes

            protected.sort(key=lambda item: item["name"])
            counts["candidates"] = len(verified_candidates)
            counts["kept"] = len(kept)
            counts["protected"] = len(protected)
            basis = {
                "version": 1,
                "keep": keep,
                "root": root_identity,
                "retained": retained_identity,
                "candidates": [
                    {
                        "name": item["name"],
                        "kind": item["kind"],
                        "identity": item["identity"],
                    }
                    for item in verified_candidates
                ],
            }
            return {
                "plan_id": PLAN_PREFIX + sha256_hex(canonical_json_bytes(basis)),
                "root_identity": root_identity,
                "retained_identity": retained_identity,
                "candidates": verified_candidates,
                "kept": kept,
                "protected": protected,
                "counts": counts,
            }
        finally:
            os.close(retained_fd)
    finally:
        os.close(root_fd)


def _open_for_delete(
    parent_fd: int,
    name: str,
    expected_dev: int,
    *,
    expected_identity: list[int] | None = None,
) -> tuple[int, list[int]]:
    try:
        dir_fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno != errno.EACCES:
            raise
        pre = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(pre.st_mode):
            raise RetentionPruneError("IDENTITY_CHANGED") from exc
        if pre.st_dev != expected_dev:
            raise RetentionPruneError("CROSS_DEVICE_DETECTED") from exc
        if expected_identity is not None and _node_identity(pre) != expected_identity:
            raise RetentionPruneError("IDENTITY_CHANGED") from exc
        os.chmod(name, 0o700, dir_fd=parent_fd, follow_symlinks=False)
        dir_fd = os.open(name, DIR_OPEN_FLAGS, dir_fd=parent_fd)
    try:
        info = os.fstat(dir_fd)
        if info.st_dev != expected_dev:
            raise RetentionPruneError("CROSS_DEVICE_DETECTED")
        ident = _node_identity(info)
        if expected_identity is not None and ident != expected_identity:
            raise RetentionPruneError("IDENTITY_CHANGED")
        if (info.st_mode & 0o700) != 0o700:
            os.fchmod(dir_fd, (info.st_mode & 0o7777) | 0o700)
        return dir_fd, ident
    except BaseException:
        os.close(dir_fd)
        raise


def _rmtree_fd(
    parent_fd: int,
    name: str,
    expected_dev: int,
    counts: dict[str, int],
    *,
    expected_identity: list[int],
) -> None:
    """Iterative post-order dir_fd deletion pinned to exact directory identities."""
    root_fd, root_ident = _open_for_delete(
        parent_fd, name, expected_dev, expected_identity=expected_identity
    )
    # Stack frame: [dir_fd, parent_fd, dir_name, dir_identity, pending_child_dirs_or_None]
    frames: list[list[Any]] = [[root_fd, parent_fd, name, root_ident, None]]
    try:
        while frames:
            frame = frames[-1]
            cur_fd, frame_parent, frame_name, frame_ident, pending = frame
            if pending is None:
                child_dirs: list[tuple[str, list[int]]] = []
                child_files: list[tuple[str, int, int]] = []
                with os.scandir(cur_fd) as entries:
                    for entry in entries:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            if info.st_dev != expected_dev:
                                raise RetentionPruneError("CROSS_DEVICE_DETECTED")
                            child_dirs.append((entry.name, _node_identity(info)))
                        else:
                            child_files.append((entry.name, info.st_size, info.st_blocks * 512))
                for cname, csize, cdisk in child_files:
                    os.unlink(cname, dir_fd=cur_fd)
                    counts["removed_files"] += 1
                    counts["logical_bytes"] += csize
                    counts["disk_bytes"] += cdisk
                frame[4] = child_dirs
                continue
            if pending:
                next_name, next_ident = pending.pop()
                next_fd, verified_ident = _open_for_delete(
                    cur_fd, next_name, expected_dev, expected_identity=next_ident
                )
                frames.append([next_fd, cur_fd, next_name, verified_ident, None])
                continue
            current_entry = os.stat(frame_name, dir_fd=frame_parent, follow_symlinks=False)
            if _node_identity(current_entry) != frame_ident:
                raise RetentionPruneError("IDENTITY_CHANGED")
            os.rmdir(frame_name, dir_fd=frame_parent)
            os.close(cur_fd)
            frames.pop()
            counts["removed_dirs"] += 1
    except BaseException:
        for frame in reversed(frames):
            try:
                os.close(frame[0])
            except OSError:
                pass
        raise


def preview(harness_dir: Path, *, keep: int = DEFAULT_KEEP_REPLACEMENTS) -> dict[str, Any]:
    """Read-only deterministic preview of safely prunable retained entries."""
    with _admitted_retention_session(harness_dir):
        plan = _build_plan(harness_dir, keep)
        candidates = [item["name"] for item in plan["candidates"]]
        reason = "READY" if candidates else "NOOP"
        return result(
            plan["plan_id"],
            reason,
            plan["counts"],
            "preview",
            False,
            keep=keep,
            candidates=candidates,
            kept=plan["kept"],
            protected=plan["protected"],
        )


def _has_mutated(counts: dict[str, int]) -> bool:
    return (
        counts["removed_slots"] > 0
        or counts["removed_files"] > 0
        or counts["removed_dirs"] > 0
    )


def apply(
    harness_dir: Path,
    plan_id: str,
    *,
    keep: int = DEFAULT_KEEP_REPLACEMENTS,
) -> dict[str, Any]:
    """Revalidate exact plan_id under admission and delete only planned retained slots."""
    if not isinstance(plan_id, str) or not PLAN_ID_PATTERN.fullmatch(plan_id):
        return result("", "INVALID_ARGUMENTS", empty_counts(), "refused", False, keep=keep)
    counts = empty_counts()
    try:
        with _admitted_retention_session(harness_dir):
            plan = _build_plan(harness_dir, keep)
            if plan["plan_id"] != plan_id:
                return result(
                    plan_id,
                    "PLAN_MISMATCH",
                    empty_counts(),
                    "refused",
                    False,
                    keep=keep,
                )
            counts["candidates"] = len(plan["candidates"])
            counts["kept"] = len(plan["kept"])
            counts["protected"] = len(plan["protected"])
            if not plan["candidates"]:
                return result(
                    plan_id,
                    "NOOP",
                    counts,
                    "complete",
                    False,
                    keep=keep,
                    candidates=[],
                    kept=plan["kept"],
                    protected=plan["protected"],
                )
            root_fd, root_identity = _open_verified_legacy_root(harness_dir)
            try:
                if root_identity != plan["root_identity"]:
                    raise RetentionPruneError("IDENTITY_CHANGED")
                expected_dev = root_identity[0]
                opened_retained = _open_retained_dir(root_fd, expected_dev)
                if opened_retained is None:
                    raise RetentionPruneError("IDENTITY_CHANGED")
                retained_fd, retained_identity = opened_retained
                try:
                    if retained_identity != plan["retained_identity"]:
                        raise RetentionPruneError("IDENTITY_CHANGED")
                    for item in plan["candidates"]:
                        _rmtree_fd(
                            retained_fd,
                            item["name"],
                            expected_dev,
                            counts,
                            expected_identity=item["identity"],
                        )
                        counts["removed_slots"] += 1
                finally:
                    os.close(retained_fd)
            finally:
                os.close(root_fd)
            return result(
                plan_id,
                "APPLIED",
                counts,
                "complete",
                _has_mutated(counts),
                keep=keep,
                candidates=[item["name"] for item in plan["candidates"]],
                kept=plan["kept"],
                protected=plan["protected"],
            )
    except RetentionPruneError as exc:
        mutated = _has_mutated(counts)
        return result(
            plan_id,
            exc.code,
            counts,
            "partial" if mutated else "refused",
            mutated,
            keep=keep,
        )
    except OSError:
        mutated = _has_mutated(counts)
        return result(
            plan_id,
            "DELETE_FAILED",
            counts,
            "partial" if mutated else "refused",
            mutated,
            keep=keep,
        )


def _emit_stderr_safe(print_fn: Callable[..., Any], text: str) -> None:
    if sys.stderr is None:
        return
    try:
        print_fn(text, file=sys.stderr)
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
        pass


def render_result(
    value: dict[str, Any],
    *,
    print_fn: Callable[..., Any],
    error_code: str | None = None,
) -> int:
    """Emit one bounded JSON prune result, including when stdout fails."""
    rendered = json.dumps(value, sort_keys=True, separators=(",", ":"))
    try:
        print_fn(rendered)
    except (OSError, UnicodeError):
        raw_plan = value.get("plan_id")
        safe_plan = raw_plan if isinstance(raw_plan, str) and PLAN_ID_PATTERN.fullmatch(raw_plan) else ""
        safe_counts = {
            name: count if isinstance(count, int) and count >= 0 else 0
            for name in empty_counts()
            for count in [value.get("counts", {}).get(name)]
        }
        phase = value.get("phase")
        safe_phase = phase if phase in {"preview", "complete", "partial", "refused"} else "refused"
        emergency = result(
            safe_plan,
            "RESULT_EMISSION_FAILED",
            safe_counts,
            safe_phase,
            value.get("mutation_started") is True,
            keep=value.get("keep") if isinstance(value.get("keep"), int) else DEFAULT_KEEP_REPLACEMENTS,
        )
        _emit_stderr_safe(
            print_fn, json.dumps(emergency, sort_keys=True, separators=(",", ":"))
        )
        return 2
    if error_code is not None or value["reason"] not in {"READY", "NOOP", "APPLIED"}:
        _emit_stderr_safe(print_fn, error_code or f"RETENTION_PRUNE_{value['reason']}")
        return 2
    return 0


def render_refusal(reason: str, *, print_fn: Callable[..., Any]) -> int:
    value = result("", reason, empty_counts(), "refused", False)
    error_code = (
        "RETENTION_PRUNE_ARGUMENTS_INVALID"
        if reason == "INVALID_ARGUMENTS"
        else f"RETENTION_PRUNE_{reason}"
    )
    return render_result(value, print_fn=print_fn, error_code=error_code)
