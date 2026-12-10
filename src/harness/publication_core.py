"""Shared descriptor-pinned POSIX publication primitives for file and store journals.

Depends only on stdlib and ``publication_fs`` so regular-file journals
(``publication_journal``) and directory lifecycle journals (``storage.journal``)
share one canonical JSON, SHA-256, stat-identity, no-follow child-open, and
exclusive-fsync metadata write implementation.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from . import publication_fs as fs

DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
REG_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
RESERVED_PUBLICATION_DIRS = frozenset(
    {".transactions", ".publication-retained", ".staging"}
)


def canonical_json_bytes(document: object) -> bytes:
    """Deterministic UTF-8 compact sorted-key JSON encoding for journal hashes."""
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def optional_sha256_hex(content: bytes | None) -> str | None:
    return None if content is None else sha256_hex(content)


def stat_identity(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


def child_identity(fd: int, name: str) -> list[int] | None:
    fs.validate_basename(name)
    try:
        return stat_identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
    except FileNotFoundError:
        return None


def observe_regular_file(
    fd: int,
    name: str,
    *,
    conflict_error: Callable[[], BaseException],
    identity_fn: Callable[[int, str], list[int] | None] = child_identity,
) -> tuple[list[int], str] | None:
    fs.validate_basename(name)
    try:
        opened = os.open(name, REG_READ_FLAGS, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(opened, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise conflict_error()
        digest = hashlib.sha256()
        while chunk := stream.read(65536):
            digest.update(chunk)
        expected_id = stat_identity(info)
        if identity_fn(fd, name) != expected_id:
            raise conflict_error()
        return expected_id, digest.hexdigest()


def read_canonical_json(
    fd: int,
    name: str,
    *,
    conflict_error: Callable[[], BaseException],
) -> dict:
    fs.validate_basename(name)
    opened = os.open(name, REG_READ_FLAGS, dir_fd=fd)
    with os.fdopen(opened, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise conflict_error()
        raw = stream.read()
        result = json.loads(raw)
    if not isinstance(result, dict) or raw != canonical_json_bytes(result):
        raise conflict_error()
    return result


def write_exclusive_json(fd: int, name: str, document: dict) -> None:
    """Exclusive durable metadata publication; never replace unknown journal bytes."""
    fs.validate_basename(name)
    temporary = f".record-{uuid4().hex}.tmp"
    opened = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=fd,
    )
    # On interruption/errors keep private temporary bytes; never sweep unknowns.
    with os.fdopen(opened, "wb") as stream:
        stream.write(canonical_json_bytes(document))
        stream.flush()
        os.fsync(stream.fileno())
    fs.move_noreplace(fd, temporary, fd, name)
    fs.sync_directory(fd)


def open_child_directory(fd: int, name: str, *, create: bool = False) -> int:
    fs.validate_basename(name)
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=fd)
        except FileExistsError:
            pass
        else:
            fs.sync_directory(fd)
    return os.open(name, DIR_OPEN_FLAGS, dir_fd=fd)


def open_parent_directory(
    root_fd: int,
    parent: Path,
    *,
    create: bool = False,
    open_child_fn: Callable[..., int] = open_child_directory,
) -> int:
    if not isinstance(parent, Path) or parent.is_absolute() or ".." in parent.parts:
        raise ValueError("PUBLICATION_DIRECTORY_INVALID")
    for part in parent.parts:
        fs.validate_basename(part)
    fd = os.dup(root_fd)
    try:
        for part in parent.parts:
            child = open_child_fn(fd, part, create=create)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise
