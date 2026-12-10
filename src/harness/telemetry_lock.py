"""Process-shared, reentrant lock for task-bound telemetry publication."""

import hashlib
import os
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

_HELD = threading.local()


def _owner_key(harness_dir: Path) -> str:
    """One workspace owner, including legacy custom roots before activation.

    Non-Git isolated regular-file roots retain their existing path owner. Git
    worktrees use their own physical root, never the common-dir of a checkout.
    """
    from .repository import RepositoryNotFoundError, find_git_root

    root = Path(harness_dir).resolve()
    try:
        repo = find_git_root(root.parent)
    except RepositoryNotFoundError:
        return str(root)
    return str((repo / ".harness").resolve())


def _is_usable_xdg_runtime_dir(candidate: Path) -> bool:
    if not candidate.is_absolute() or ".." in candidate.parts:
        return False
    if os.name == "nt":
        return candidate.is_dir()
    uid = os.geteuid()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    odir = getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(candidate.anchor, os.O_RDONLY | odir)
    except OSError:
        return False
    try:
        for part in candidate.parts[1:]:
            try:
                next_fd = os.open(part, os.O_RDONLY | odir | nofollow, dir_fd=fd)
            except OSError:
                return False
            os.close(fd)
            fd = next_fd
            info = os.fstat(fd)
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid not in {0, uid}
                or (info.st_mode & stat.S_IWOTH) != 0
            ):
                return False
        final_info = os.fstat(fd)
        return final_info.st_uid == uid and (stat.S_IMODE(final_info.st_mode) & 0o077) == 0
    finally:
        os.close(fd)


def _default_user_home() -> Path | None:
    if os.name != "nt" and hasattr(os, "geteuid"):
        try:
            import pwd

            pw_dir = pwd.getpwuid(os.geteuid()).pw_dir
            if pw_dir:
                return Path(pw_dir)
        except (ImportError, KeyError, OSError):
            pass
    try:
        return Path.home()
    except (RuntimeError, OSError):
        return None


def lock_directory() -> Path:
    """Resolve user-private 0700 lock directory outside world-writable /tmp root."""
    explicit = os.environ.get("HARNESS_LOCK_DIR", "").strip()
    if explicit:
        raw = Path(explicit).expanduser()
        candidate = raw if raw.is_absolute() else (Path.cwd() / raw)
        if ".." in candidate.parts:
            raise ValueError("noncanonical HARNESS_LOCK_DIR")
        return candidate

    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        xdg_path = Path(xdg)
        if _is_usable_xdg_runtime_dir(xdg_path):
            return xdg_path / "harness-locks"

    home = _default_user_home()
    if home is not None:
        return home / ".cache" / "harness" / "locks"

    private_tmp = Path(tempfile.gettempdir()).resolve()
    if _is_usable_xdg_runtime_dir(private_tmp):
        return private_tmp / "harness-locks"
    raise PermissionError("no private user-owned runtime lock directory available")


def lock_path(harness_dir: Path) -> Path:
    """Return canonical lock file path for harness_dir."""
    key = _owner_key(harness_dir)
    digest = hashlib.sha256(os.fsencode(key)).hexdigest()
    return lock_directory() / f"harness-telemetry-{digest}.lock"


def _open_private_lock_dir_posix(directory: Path) -> int:
    if not directory.is_absolute() or ".." in directory.parts or len(directory.parts) < 2:
        raise ValueError("invalid lock directory path")
    uid = os.geteuid()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    odir = getattr(os, "O_DIRECTORY", 0)
    current_fd = os.open(directory.anchor, os.O_RDONLY | odir)
    try:
        root_info = os.fstat(current_fd)
        if root_info.st_uid not in {0, uid} or (root_info.st_mode & stat.S_IWOTH) != 0:
            raise PermissionError("untrusted filesystem anchor for lock directory")
        for part in directory.parts[1:]:
            try:
                next_fd = os.open(part, os.O_RDONLY | odir | nofollow, dir_fd=current_fd)
            except FileNotFoundError:
                parent_info = os.fstat(current_fd)
                if parent_info.st_uid != uid or (parent_info.st_mode & stat.S_IWOTH) != 0:
                    raise PermissionError("refusing to create lock directory under untrusted parent")
                try:
                    os.mkdir(part, 0o700, dir_fd=current_fd)
                except FileExistsError:
                    pass
                next_fd = os.open(part, os.O_RDONLY | odir | nofollow, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
            info = os.fstat(current_fd)
            if not stat.S_ISDIR(info.st_mode):
                raise OSError("lock path component is not a directory")
            if info.st_uid not in {0, uid}:
                raise PermissionError("lock directory ancestor is owned by another user")
            if (info.st_mode & stat.S_IWOTH) != 0:
                raise PermissionError("lock directory ancestor is world-writable")
        leaf_info = os.fstat(current_fd)
        if leaf_info.st_uid != uid:
            raise PermissionError("lock directory is owned by another user")
        if stat.S_IMODE(leaf_info.st_mode) != 0o700:
            os.fchmod(current_fd, 0o700)
            if stat.S_IMODE(os.fstat(current_fd).st_mode) != 0o700:
                raise PermissionError("unable to enforce 0700 on lock directory")
        dir_fd = current_fd
        current_fd = -1
        return dir_fd
    finally:
        if current_fd >= 0:
            os.close(current_fd)


def _open_lock_file(directory: Path, filename: str) -> int:
    if os.name == "nt":
        directory.mkdir(parents=True, exist_ok=True)
        info = os.lstat(directory)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(f"lock directory is not a regular directory: {directory}")
        return os.open(directory / filename, os.O_CREAT | os.O_RDWR, 0o600)

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    uid = os.geteuid()
    dir_fd = _open_private_lock_dir_posix(directory)
    try:
        fd = os.open(
            filename,
            os.O_CREAT | os.O_RDWR | nofollow,
            0o600,
            dir_fd=dir_fd,
        )
        try:
            file_info = os.fstat(fd)
            if not stat.S_ISREG(file_info.st_mode):
                raise OSError("lock target is not a regular file")
            if file_info.st_uid != uid:
                raise PermissionError("lock file is owned by another user")
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(dir_fd)


@contextmanager
def telemetry_lock(harness_dir: Path):
    """Keep lock identity stable across atomic Harness directory replacement.

    Lock files live outside the workspace in a user-private 0700 directory so
    they cannot stale product evidence or be pre-squatted in shared /tmp.
    Never unlink them: queued processes may still hold the old inode.
    """
    key = _owner_key(harness_dir)
    held = getattr(_HELD, "paths", None)
    if held is None:
        held = _HELD.paths = set()
    if key in held:
        yield
        return
    digest = hashlib.sha256(os.fsencode(key)).hexdigest()
    directory = lock_directory()
    filename = f"harness-telemetry-{digest}.lock"
    fd = _open_lock_file(directory, filename)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            from .context.telemetry import phase

            with phase("lock_wait"):
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            from .context.telemetry import phase

            with phase("lock_wait"):
                fcntl.flock(fd, fcntl.LOCK_EX)
        held.add(key)
        try:
            yield
        finally:
            held.remove(key)
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
