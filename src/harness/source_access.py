"""Scoped checks for trusted Python source reads, not an OS sandbox.

The audit hook observes open, not stat or arbitrary native/subprocess I/O.
Metadata queries must use these helpers. Scope is not inherited by new threads.
This module is not yet wired into Context/Gate production reads.
"""

import hashlib
import os
import stat
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from threading import Lock

from harness.errors import ContextBuildError


@dataclass
class _Scope:
    root: Path
    allowed: frozenset[Path]
    member_rules: tuple[tuple[Path, str], ...] = ()
    violated: bool = False
    stale: bool = False
    observations: dict = field(default_factory=dict)
    resources: dict[str, str] = field(default_factory=dict)
    resource_authority: dict[str, str] | None = None
    absolute_only: bool = False


class SourceObservations:
    """Detached snapshot access, not permission to mutate the active guard."""

    def __init__(self, scope: _Scope):
        self._scope = scope

    def resource_snapshot(self) -> dict[str, str]:
        return dict(sorted(self._scope.resources.items()))

    def snapshot(self) -> dict:
        result = {}
        for (path, kind, pattern), value in sorted(self._scope.observations.items()):
            key = path.relative_to(self._scope.root).as_posix()
            label = f"members:{pattern}" if kind == "members" else kind
            result.setdefault(key, {})[label] = deepcopy(value)
        return result


def _stale() -> None:
    for scope in _SCOPES.get():
        scope.stale = True
    raise ContextBuildError("CONTEXT_STALE", "observed source changed")


def _observe(path: Path, kind: str, value, pattern: str = "") -> None:
    key = (Path(os.path.abspath(path)), kind, pattern)
    for scope in _SCOPES.get():
        if key in scope.observations and scope.observations[key] != value:
            _stale()
        scope.observations[key] = value


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _members(path: Path, pattern: str) -> tuple[str, ...] | None:
    if not path.exists():
        return None
    if not path.is_dir():
        raise NotADirectoryError(str(path))
    return tuple(sorted(member.name for member in path.glob(pattern)))


def _verify(scope: _Scope) -> None:
    from harness.schema_resources import _resource_bytes

    for name, previous in scope.resources.items():
        try:
            current = _hash(_resource_bytes(name))
        except OSError:
            _stale()
        if current != previous:
            _stale()
    for (path, kind, pattern), previous in scope.observations.items():
        _check(path, explicit=True)
        try:
            if kind == "bytes":
                try:
                    current = _hash(path.read_bytes())
                except FileNotFoundError:
                    current = None
            elif kind == "storage_alias":
                current = read_history_selection_beneath(path, scope.root, selector=pattern)[1]
            elif kind == "node_identity":
                current = node_identity_beneath(path, scope.root, node_kind=previous["kind"])
            elif kind == "exists":
                current = path.exists()
            elif kind == "is_file":
                current = path.is_file()
            elif kind == "is_dir":
                current = path.is_dir()
            elif kind == "is_symlink":
                current = path.is_symlink()
            else:
                current = _members(path, pattern)
        except OSError:
            _stale()
        if current != previous:
            _stale()


_SCOPES: ContextVar[tuple[_Scope, ...]] = ContextVar(
    "harness_source_scopes", default=()
)
_PACKAGE_OPEN: ContextVar[Path | None] = ContextVar(
    "harness_package_open", default=None
)
_INSTALL_LOCK = Lock()
_INSTALLED = False


def _deny(scope: _Scope) -> None:
    scope.violated = True
    for active in _SCOPES.get():
        active.violated = True
    raise ContextBuildError("CONTEXT_REFERENCE_BROKEN", "undeclared source access")


def _check(path: Path, *, explicit: bool = False) -> None:
    scopes = _SCOPES.get()
    if not scopes:
        return
    lexical = Path(os.path.abspath(path))
    try:
        resolved = lexical.resolve()
    except (OSError, RuntimeError):
        for scope in scopes:
            scope.violated = True
        raise ContextBuildError(
            "CONTEXT_REFERENCE_BROKEN", "unresolvable source"
        ) from None
    for scope in scopes:
        relevant = (
            explicit
            or lexical.is_relative_to(scope.root)
            or resolved.is_relative_to(scope.root)
        )
        if relevant and (
            not resolved.is_relative_to(scope.root)
            or (
                resolved not in scope.allowed
                and not any(
                    resolved.parent == directory and fnmatchcase(resolved.name, pattern)
                    for directory, pattern in scope.member_rules
                )
            )
        ):
            _deny(scope)


def _trusted_beneath_open(candidate: Path) -> bool:
    """Bind audit exemption to immediate secure-adapter frame, never lexical token."""
    try:
        caller = sys._getframe(2)
    except ValueError:
        return False
    if caller.f_code is not _open_beneath.__code__:
        return False
    root = caller.f_locals.get("root")
    relative = caller.f_locals.get("relative")
    if not isinstance(root, Path) or not isinstance(relative, Path):
        return False
    expected = {root, *(Path(os.path.abspath(part)) for part in relative.parts)}
    return candidate in expected


def _trusted_beneath_fd(descriptor: int) -> bool:
    """Accept only fdopen directly issued by regular-file secure adapter."""
    try:
        caller = sys._getframe(2)
        adapter = caller.f_back
    except (ValueError, AttributeError):
        return False
    return (
        caller.f_code.co_name == "fdopen"
        and adapter is not None
        and adapter.f_code is read_regular_bytes_beneath.__code__
        and descriptor == adapter.f_locals.get("descriptor")
    )


def _handle_telemetry_lock_open(raw_path: Path) -> bool:
    """Audit dir_fd opens from telemetry_lock; deny immediately if lock dir touches any scope."""
    try:
        caller = sys._getframe(2)
    except ValueError:
        return False
    if caller.f_code.co_name not in {
        "_is_usable_private_dir",
        "_open_private_lock_dir",
        "_open_lock_file",
    }:
        return False
    from harness import telemetry_lock

    code = caller.f_code
    if code is telemetry_lock._is_usable_private_dir.__code__:
        lock_dir = caller.f_locals.get("candidate")
        is_lock_file = False
    elif code is telemetry_lock._open_private_lock_dir.__code__:
        lock_dir = caller.f_locals.get("directory")
        is_lock_file = False
    elif code is telemetry_lock._open_lock_file.__code__:
        lock_dir = caller.f_locals.get("directory")
        is_lock_file = True
    else:
        return False

    scopes = _SCOPES.get()
    if not isinstance(lock_dir, Path) or not lock_dir.is_absolute() or ".." in lock_dir.parts:
        _deny(scopes[-1])
    if is_lock_file:
        filename = caller.f_locals.get("filename")
        if (
            not isinstance(filename, str)
            or not filename
            or filename in {".", ".."}
            or "/" in filename
            or "\\" in filename
        ):
            _deny(scopes[-1])
        allowed_names = {filename}
    else:
        allowed_names = {lock_dir.anchor, *lock_dir.parts[1:]}

    if os.fsdecode(raw_path) not in allowed_names:
        _deny(scopes[-1])
    lexical_dir = Path(os.path.abspath(lock_dir))
    try:
        resolved_dir = lexical_dir.resolve()
    except (OSError, RuntimeError):
        _deny(scopes[-1])
    for scope in scopes:
        if lexical_dir.is_relative_to(scope.root) or resolved_dir.is_relative_to(scope.root):
            _deny(scope)
    return True


def _audit(event: str, args: tuple) -> None:
    if event != "open" or not _SCOPES.get():
        return
    path = args[0]
    if isinstance(path, int):
        if _trusted_beneath_fd(path):
            return
        # No provenance proof for any other pre-opened descriptor.
        _deny(_SCOPES.get()[-1])
    raw_path = Path(os.fsdecode(path))
    candidate = Path(os.path.abspath(raw_path))
    if (
        candidate == _PACKAGE_OPEN.get()
        or _trusted_beneath_open(candidate)
        or _handle_telemetry_lock_open(raw_path)
    ):
        return
    if not raw_path.is_absolute():
        for scope in _SCOPES.get():
            if scope.absolute_only:
                _deny(scope)
    _check(candidate)


@contextmanager
def _package_open(path: Path):
    """Trusted resource adapter grants one lexical file, never a directory."""
    token = _PACKAGE_OPEN.set(Path(os.path.abspath(path)))
    try:
        yield
    finally:
        _PACKAGE_OPEN.reset(token)


def require_resource_authority(name: str) -> None:
    """Reject a versioned resource before package bytes are accessed."""
    for scope in _SCOPES.get():
        authority = scope.resource_authority
        if authority is not None and name not in authority:
            _deny(scope)


def reject_resource() -> None:
    for scope in _SCOPES.get():
        scope.violated = True
    raise ContextBuildError("CONTEXT_REFERENCE_BROKEN", "unregistered schema resource")


def observe_resource(name: str, content: bytes) -> None:
    version = _hash(content)
    for scope in _SCOPES.get():
        authority = scope.resource_authority
        if authority is not None:
            if name not in authority:
                _deny(scope)
            if authority[name] != version:
                _stale()
        if name in scope.resources and scope.resources[name] != version:
            _stale()
        scope.resources[name] = version


def _install() -> None:
    global _INSTALLED
    with _INSTALL_LOCK:
        if not _INSTALLED:
            sys.addaudithook(_audit)
            _INSTALLED = True


@contextmanager
def source_scope(
    root: Path,
    *,
    allowed,
    member_rules=(),
    resource_versions: dict[str, str] | None = None,
    absolute_only: bool = False,
):
    """Restrict open under root; nested scopes cannot override outer denials.

    sticky violation survives a consumer swallowing the immediate exception.
    No global Path/open monkeypatches; unrelated threads keep their own scopes.
    """
    _install()
    root = Path(root).resolve()
    declared = set()
    for path in allowed:
        path = Path(path).resolve()
        if not path.is_relative_to(root):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", "source declaration outside root"
            )
        declared.add(path)
    rules = []
    for directory, pattern in member_rules:
        directory = Path(directory).resolve()
        if (
            not directory.is_relative_to(root)
            or not pattern
            or any(part in pattern for part in ("/", "\\", "**"))
        ):
            raise ContextBuildError(
                "CONTEXT_REFERENCE_BROKEN", "invalid source member rule"
            )
        declared.add(directory)
        rules.append((directory, pattern))
    scope = _Scope(
        root,
        frozenset(declared),
        tuple(rules),
        resource_authority=(
            dict(resource_versions) if resource_versions is not None else None
        ),
        absolute_only=absolute_only,
    )
    token = _SCOPES.set((*_SCOPES.get(), scope))
    try:
        yield SourceObservations(scope)
    finally:
        try:
            if scope.violated:
                raise ContextBuildError(
                    "CONTEXT_REFERENCE_BROKEN", "undeclared source access"
                )
            if scope.stale:
                _stale()
            _verify(scope)
        finally:
            _SCOPES.reset(token)


def read_bytes(path: Path) -> bytes:
    return read_versioned_bytes(path)[0]


def read_versioned_bytes(path: Path) -> tuple[bytes, str]:
    """Return the exact bytes and digest recorded by this observation."""
    _check(path, explicit=True)
    try:
        content = Path(path).read_bytes()
    except FileNotFoundError:
        _observe(path, "bytes", None)
        raise
    version = _hash(content)
    _observe(path, "bytes", version)
    return content, version


def _open_beneath(path: Path, root: Path) -> int:
    """Open path beneath root without following any symlink component."""
    path = Path(path).absolute()
    root = Path(root).absolute()
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise OSError("source is outside root") from exc
    if not relative.parts:
        raise OSError("source is not a file")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in relative.parts[:-1]:
            child = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        return os.open(
            relative.parts[-1],
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
            dir_fd=directory,
        )
    finally:
        os.close(directory)


@dataclass(frozen=True)
class RegularFileSnapshot:
    content: bytes
    device: int
    inode: int


class RegularFileTooLargeError(ValueError):
    """Declared regular-file input exceeds its explicit byte budget."""


def read_regular_snapshot_beneath(path: Path, root: Path, *, max_bytes: int) -> RegularFileSnapshot:
    """Bounded no-follow read; no new fdopen exemption or source authority."""
    snapshot = _regular_snapshot_beneath(path, root, max_bytes=max_bytes)
    _observe(path, 'bytes', _hash(snapshot.content))
    return snapshot


def _regular_snapshot_beneath(path: Path, root: Path, *, max_bytes: int) -> RegularFileSnapshot:
    """Secure byte collection; caller must declare its exact observation semantics."""
    if not isinstance(max_bytes, int) or max_bytes < 0:
        raise ValueError('invalid regular-file byte limit')
    path, root = Path(path), Path(root)
    if '..' in path.parts or '..' in root.parts:
        raise ValueError('noncanonical regular-file path')
    _check(path, explicit=True)
    descriptor = _open_beneath(path, root)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise OSError('source is not a regular file')
        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b''.join(chunks)
        if len(content) > max_bytes:
            raise RegularFileTooLargeError('regular file exceeds byte limit')
        after = os.fstat(descriptor)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if any(getattr(before, key) != getattr(after, key) for key in fields):
            _stale()
    finally:
        os.close(descriptor)
    return RegularFileSnapshot(content, before.st_dev, before.st_ino)


def read_history_selection_beneath(path: Path, root: Path, *, selector: str):
    """Read actual index each time; observe one origin-qualified alias semantic.

    Never grants new path authority. Only fixed canonical history index supports
    this specialized projection; arbitrary callers cannot suppress byte tracking
    for product sources or other control files.
    """
    from harness.storage.archive import _selected_projection

    path, root = Path(path).absolute(), Path(root).absolute()
    if path != root / '.harness-store/history/index.yaml':
        raise ValueError('invalid history index path')
    snapshot = _regular_snapshot_beneath(path, root, max_bytes=16 * 1024 * 1024)
    projection = _selected_projection(snapshot.content, selector)
    _observe(path, 'storage_alias', projection, selector)
    return snapshot, projection


def node_identity_beneath(path: Path, root: Path, *, node_kind: str):
    """Observe identity without following ancestors or special streams."""
    path, root = Path(path).absolute(), Path(root).absolute()
    _check(path, explicit=True)
    if node_kind not in {'file', 'directory'}:
        raise ValueError('invalid source node kind')
    if path == root:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    else:
        descriptor = _open_beneath(path, root)
    try:
        info = os.fstat(descriptor)
        check = stat.S_ISDIR if node_kind == 'directory' else stat.S_ISREG
        if not check(info.st_mode):
            raise OSError('source node kind changed')
        value = {'identity': [info.st_dev, info.st_ino], 'kind': node_kind}
    finally:
        os.close(descriptor)
    _observe(path, 'node_identity', value)
    return value


def read_archive_handle(handle) -> bytes:
    """Typed history capability read; retain handle's complete freshness check."""
    from .storage.archive import ArchiveHandle
    if type(handle) is not ArchiveHandle:
        raise OSError('invalid archive handle')
    return handle.read_bytes()


def read_regular_bytes_beneath(path: Path, root: Path) -> bytes:
    """Read one regular file beneath root without following symlinks."""
    _check(path, explicit=True)
    descriptor = _open_beneath(path, root)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("source is not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            content = stream.read()
    finally:
        os.close(descriptor)
    _observe(path, "bytes", _hash(content))
    return content


def read_regular_bytes(path: Path) -> bytes:
    """Read one regular file without following its final symlink component."""
    return read_regular_bytes_beneath(path, Path(path).absolute().parent)


def read_text(path: Path, *, encoding: str = "utf-8") -> str:
    return read_bytes(path).decode(encoding)


def exists(path: Path) -> bool:
    _check(path, explicit=True)
    result = Path(path).exists()
    _observe(path, "exists", result)
    return result


def is_file(path: Path) -> bool:
    _check(path, explicit=True)
    result = Path(path).is_file()
    _observe(path, "is_file", result)
    return result


def is_regular_file_beneath(path: Path, root: Path) -> bool:
    """Check regular-file metadata beneath root without following symlinks."""
    _check(path, explicit=True)
    try:
        descriptor = _open_beneath(path, root)
    except OSError:
        result = False
    else:
        try:
            result = stat.S_ISREG(os.fstat(descriptor).st_mode)
        finally:
            os.close(descriptor)
    _observe(path, "is_file", result)
    return result


def declared_regular_file_beneath(path: Path, root: Path) -> bool:
    """Check metadata for one path explicitly declared by validated source."""
    path = Path(path).absolute()
    root = Path(root).absolute()
    try:
        path.relative_to(root)
        descriptor = _open_beneath(path, root)
    except (OSError, ValueError):
        return False
    try:
        return stat.S_ISREG(os.fstat(descriptor).st_mode)
    finally:
        os.close(descriptor)


def declared_symlink_beneath(path: Path, root: Path) -> bool:
    """Check symlink metadata for one path explicitly declared by validated source."""
    path = Path(path).absolute()
    root = Path(root).absolute()
    try:
        path.relative_to(root)
    except ValueError:
        return True
    return path.is_symlink()


def is_regular_file_nofollow(path: Path) -> bool:
    """Check regular-file metadata without following final symlink component."""
    return is_regular_file_beneath(path, Path(path).absolute().parent)


def is_dir(path: Path) -> bool:
    _check(path, explicit=True)
    result = Path(path).is_dir()
    _observe(path, "is_dir", result)
    return result


def is_symlink(path: Path) -> bool:
    _check(path, explicit=True)
    result = Path(path).is_symlink()
    _observe(path, "is_symlink", result)
    return result


def members(directory: Path, pattern: str) -> tuple[Path, ...]:
    """Observe one directory; returned names do not grant member read authority."""
    _check(directory, explicit=True)
    if (
        not pattern
        or "/" in pattern
        or "\\" in pattern
        or "**" in pattern
        or pattern in {".", ".."}
    ):
        raise ContextBuildError("CONTEXT_REFERENCE_BROKEN", "nonlocal member pattern")
    names = _members(Path(directory), pattern)
    _observe(directory, "members", names, pattern)
    return tuple(Path(directory) / name for name in (names or ()))
