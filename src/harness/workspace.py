"""Shared Git workspace facts for evidence, Gate, status, and review scope."""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from .git_query import GitQueryError, run_git_query
from .impact import ImpactContractError, typed_contracts


class WorkspaceError(RuntimeError):
    """Git repository state cannot be read deterministically."""


@dataclass(frozen=True)
class WorkspaceSnapshot:
    head: str
    fingerprint: str
    changed_paths: tuple[str, ...]


@dataclass(frozen=True)
class ReviewScope:
    base_ref: str
    base_commit: str
    head_commit: str
    workspace: WorkspaceSnapshot
    files: tuple[str, ...]
    contract_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArchitectureChangeRecord:
    kind: Literal["added", "modified", "deleted", "untracked"]
    path: str


def _root(repo_root: Path | None) -> Path:
    return (repo_root or Path.cwd()).resolve()


def _run(repo_root: Path, *args: str) -> bytes:
    try:
        result = run_git_query(repo_root, args)
    except GitQueryError as exc:
        raise WorkspaceError(str(exc)) from exc
    if result.returncode:
        raise WorkspaceError(result.stderr.decode().strip())
    return result.stdout


def git_head(repo_root: Path | None = None) -> str:
    """Return current full Git HEAD SHA."""
    root = _root(repo_root)
    try:
        return _run(root, "rev-parse", "HEAD").decode().strip()
    except WorkspaceError as exc:
        raise WorkspaceError(f"cannot resolve git HEAD: {exc}") from exc


def git_baseline(head: str | None = None, repo_root: Path | None = None) -> dict:
    """Freeze task Git identity: branch name when attached, otherwise the SHA."""
    sha = head or git_head(repo_root)
    try:
        ref = (
            _run(_root(repo_root), "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
        )
    except WorkspaceError:
        ref = sha
    if not ref or ref == "HEAD":
        ref = sha
    return {
        "base_ref": ref,
        "base_commit": sha,
        "head_at_start": sha,
        "head": sha,
    }


def observability_inspected_paths(harness_dir: Path) -> tuple[str, ...]:
    """Return observability inspected paths; missing contract yields an empty tuple."""
    from harness import source_access

    path = harness_dir / "observability.yaml"
    if not source_access.is_file(path):
        return ()
    try:
        document = yaml.safe_load(source_access.read_text(path)) or {}
    except (OSError, yaml.YAMLError):
        return ()
    if not isinstance(document, dict) or not document.get("required"):
        return ()
    paths = (document.get("applicability") or {}).get("inspected_paths") or ()
    return tuple(path for path in paths if path and path != ".")


_PRODUCT_EXCLUDE = (":(exclude).harness", ":(exclude).harness/**")
_STORE_EXCLUDE = (":(exclude).harness-store", ":(exclude).harness-store/**")


def _product_layout(repo_root):
    from .storage import inspect_layout

    layout = inspect_layout(repo_root)
    if layout.mode == "blocked":
        raise WorkspaceError(layout.code)
    return layout


def _excludes_for_layout(layout) -> tuple[str, ...]:
    return _PRODUCT_EXCLUDE + (_STORE_EXCLUDE if layout.mode == "bound" else ())


def _product_excludes(repo_root):
    return _excludes_for_layout(_product_layout(repo_root))


def _architecture_pathspec(repo_root):
    return ("--", ".", *_product_excludes(repo_root))


def _untracked_paths(
    repo_root: Path, *, excludes: tuple[str, ...] | None = None
) -> set[str]:
    active_excludes = _product_excludes(repo_root) if excludes is None else excludes
    bound = _STORE_EXCLUDE[0] in active_excludes
    paths = set()
    for name in (
        _run(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
        .decode()
        .split("\0")
    ):
        candidate = Path(name)
        # Git owns discovery. Avoid a pre-scope Path.is_file metadata probe;
        # later scoped reads bind actual file content and fail closed on races.
        if (
            name
            and not candidate.is_absolute()
            and ".." not in candidate.parts
            and not (name == ".harness" or name.startswith(".harness/"))
            and not (bound and (name == ".harness-store" or name.startswith(".harness-store/")))
        ):
            paths.add(name)
    return paths


def _working_paths(
    repo_root: Path,
    *,
    excludes: tuple[str, ...],
    untracked: set[str],
) -> set[str]:
    paths = set()
    for args in (
        ("diff", "--name-only", "-z", "HEAD", "--", ".", *excludes),
        ("diff", "--cached", "--name-only", "-z", "HEAD", "--", ".", *excludes),
    ):
        paths.update(
            name for name in _run(repo_root, *args).decode().split("\0") if name
        )
    return paths | untracked


MAX_UNTRACKED_FILE_BYTES = 64 * 1024 * 1024


def _untracked_digest(path: Path, root: Path) -> bytes:
    from harness.source_access import _open_beneath, _package_open

    try:
        with _package_open(path):
            descriptor = _open_beneath(path, root)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise WorkspaceError("WORKSPACE_UNTRACKED_FILE_UNSAFE")
            if info.st_size > MAX_UNTRACKED_FILE_BYTES:
                raise WorkspaceError("WORKSPACE_UNTRACKED_FILE_TOO_LARGE")
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = os.read(
                    descriptor, min(65536, MAX_UNTRACKED_FILE_BYTES + 1 - total)
                )
                if not chunk:
                    return digest.digest()
                total += len(chunk)
                if total > MAX_UNTRACKED_FILE_BYTES:
                    raise WorkspaceError("WORKSPACE_UNTRACKED_FILE_TOO_LARGE")
                digest.update(chunk)
        finally:
            os.close(descriptor)
    except OSError as exc:
        raise WorkspaceError("WORKSPACE_UNTRACKED_FILE_UNSAFE") from exc


def _fingerprint(
    repo_root: Path,
    *,
    head: str,
    excludes: tuple[str, ...],
    untracked: set[str],
) -> str:
    """Product workspace fingerprint; control-plane files are excluded."""
    parts = [
        (head + "\n").encode(),
        _run(repo_root, "diff", "--binary", head, "--", ".", *excludes),
        _run(
            repo_root,
            "diff",
            "--cached",
            "--binary",
            head,
            "--",
            ".",
            *excludes,
        ),
    ]
    for name in sorted(untracked):
        parts.extend([name.encode(), _untracked_digest(repo_root / name, repo_root)])
    return "sha256:" + hashlib.sha256(b"\0".join(parts)).hexdigest()


def _require_verification_paths(paths: tuple[str, ...]) -> None:
    for path in paths:
        if (
            not isinstance(path, str)
            or not path
            or "\0" in path
            or path.startswith(("-", ":", "/"))
            or "\\" in path
            or Path(path).is_absolute()
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise WorkspaceError("EXISTING_VERIFICATION_PATH_INVALID")


def verify_git_ref(reference: str, repo_root: Path | None = None) -> str:
    """Resolve a non-flag git ref to a commit SHA."""
    if not reference or reference.startswith("-"):
        raise WorkspaceError("EXISTING_VERIFICATION_REFERENCE_INVALID")
    return _run(_root(repo_root), "rev-parse", "--verify", reference).decode().strip()


def name_only_diff(
    reference: str, paths: tuple[str, ...], repo_root: Path | None = None
) -> tuple[str, ...]:
    """Working tree vs reference, limited to declared target paths."""
    if not paths:
        return ()
    _require_verification_paths(paths)
    verify_git_ref(reference, repo_root)
    names = (
        _run(_root(repo_root), "diff", "--name-only", "-z", reference, "--", *paths)
        .decode()
        .split("\0")
    )
    return tuple(sorted(name for name in names if name))


def introducing_commit(
    reference: str, paths: tuple[str, ...], repo_root: Path | None = None
) -> dict[str, str] | None:
    """Last commit on reference that touched any target path."""
    verify_git_ref(reference, repo_root)
    if not paths:
        return None
    _require_verification_paths(paths)
    line = (
        _run(
            _root(repo_root),
            "log",
            "-1",
            "--format=%H%x09%an%x09%aI",
            reference,
            "--",
            *paths,
        )
        .decode()
        .strip()
    )
    if not line:
        return None
    commit, author, stamped = line.split("\t", 2)
    return {"commit": commit, "author": author, "time": stamped}


def changed_paths_since(
    base_commit: str,
    repo_root: Path | None = None,
    *,
    working_paths: tuple[str, ...] | None = None,
) -> tuple[str, ...]:
    """Changed business paths from immutable baseline through current workspace.

    ``working_paths`` is the unstaged set from a snapshot the caller already
    took. Omitting it walks the product tree again.
    """
    from .telemetry_lock import telemetry_lock

    root = _root(repo_root)
    with telemetry_lock(root / ".harness"):
        return _changed_paths_since_owned(base_commit, root, working_paths)


def _changed_paths_since_owned(base_commit, root, working_paths):
    committed = _run(
        root,
        "diff",
        "--name-only",
        "-z",
        f"{base_commit}..HEAD",
        "--",
        ".",
        *_product_excludes(root),
    )
    paths = {name for name in committed.decode().split("\0") if name}
    paths.update(snapshot(root).changed_paths if working_paths is None else working_paths)
    return tuple(sorted(paths))


_ARCHITECTURE_PATHSPEC = ("--", ".", *_PRODUCT_EXCLUDE)
_ARCHITECTURE_STATUS_KIND = {
    "A": "added",
    "M": "modified",
    "T": "modified",
    "D": "deleted",
}


def _canonical_git_path(raw: bytes) -> str:
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID") from exc
    parts = path.split("/")
    if (
        not path
        or path == "."
        or path.startswith("/")
        or "\\" in path
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID")
    return path


def _nul_fields(output: bytes) -> list[bytes]:
    if not output:
        return []
    if not output.endswith(b"\0"):
        raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID")
    return output[:-1].split(b"\0")


def _architecture_diff_records(output: bytes) -> set[ArchitectureChangeRecord]:
    fields = _nul_fields(output)
    if len(fields) % 2:
        raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID")
    records: set[ArchitectureChangeRecord] = set()
    for index in range(0, len(fields), 2):
        try:
            status = fields[index].decode("ascii")
        except UnicodeDecodeError as exc:
            raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID") from exc
        kind = _ARCHITECTURE_STATUS_KIND.get(status)
        if kind is None:
            raise WorkspaceError("ARCHITECTURE_CHANGESET_INVALID")
        records.add(ArchitectureChangeRecord(kind, _canonical_git_path(fields[index + 1])))
    return records


def _architecture_path_set(output: bytes) -> set[str]:
    return {_canonical_git_path(field) for field in _nul_fields(output)}


def _architecture_untracked_paths(repo_root: Path) -> set[str]:
    return _architecture_path_set(
        _run(
            repo_root,
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
            *_architecture_pathspec(repo_root),
        )
    )


def architecture_changes(
    base_commit: str, repo_root: Path | None = None
) -> tuple[ArchitectureChangeRecord, ...]:
    """Hold canonical owner from namespace ownership through all Git facts."""
    from .telemetry_lock import telemetry_lock

    root = _root(repo_root)
    with telemetry_lock(root / ".harness"):
        return _architecture_changes_owned(base_commit, root)


def _architecture_changes_owned(base_commit, root):
    resolved_base = verify_git_ref(base_commit, root)
    records: set[ArchitectureChangeRecord] = set()
    for prefix, reference in (
        ((), f"{resolved_base}..HEAD"),
        ((), "HEAD"),
        (("--cached",), "HEAD"),
    ):
        records.update(
            _architecture_diff_records(
                _run(
                    root,
                    "diff",
                    *prefix,
                    "--no-ext-diff",
                    "--no-textconv",
                    "--name-status",
                    "--no-renames",
                    "-z",
                    reference,
                    *_architecture_pathspec(root),
                )
            )
        )
    records.update(
        ArchitectureChangeRecord("untracked", path)
        for path in _architecture_untracked_paths(root)
    )
    return tuple(sorted(records, key=lambda record: (record.path, record.kind)))


def architecture_path_index(repo_root: Path | None = None) -> tuple[str, ...]:
    """Return owned request-local Git path facts, not arbitrary store members."""
    from .telemetry_lock import telemetry_lock

    root = _root(repo_root)
    with telemetry_lock(root / ".harness"):
        return _architecture_path_index_owned(root)


def _architecture_path_index_owned(root):
    tracked = _architecture_path_set(
        _run(root, "ls-files", "-z", *_architecture_pathspec(root))
    )
    deleted = _architecture_path_set(
        _run(root, "ls-files", "--deleted", "-z", *_architecture_pathspec(root))
    )
    return tuple(sorted(tracked - deleted | _architecture_untracked_paths(root)))


def _protected_path_material(name: str, root: Path) -> bytes:
    from harness import source_access

    path = root / name
    diff = _run(root, "diff", "--binary", "HEAD", "--", name)
    parts = [name.encode(), diff]
    if not diff and source_access.is_file(path):
        parts.append(hashlib.sha256(source_access.read_bytes(path)).digest())
    cached = _run(root, "diff", "--cached", "--binary", "HEAD", "--", name)
    if cached:
        parts.extend((b"index", cached))
    return b"\0".join(parts)


def protected_path_fingerprints(
    paths: tuple[str, ...], repo_root: Path | None = None
) -> dict[str, str]:
    """Return Context-safe v2 per-path contributions from Git-only inputs."""
    root = _root(repo_root)
    def material(name: str) -> bytes:
        diff = _run(root, "diff", "--binary", "HEAD", "--", name)
        object_id = _run(root, "hash-object", "--", name) if not diff else b""
        parts = [name.encode(), diff, object_id]
        cached = _run(root, "diff", "--cached", "--binary", "HEAD", "--", name)
        if cached:
            parts.extend((b"index", cached))
        return b"\0".join(parts)
    return {
        name: "sha256:" + hashlib.sha256(material(name)).hexdigest()
        for name in sorted(paths)
    }


def aggregate_protected_path_fingerprints(path_fingerprints: dict[str, str]) -> str:
    """Aggregate persisted v2 path contributions."""
    parts = [f"{name}\0{path_fingerprints[name]}".encode() for name in sorted(path_fingerprints)]
    return "sha256:" + hashlib.sha256(b"\0".join(parts)).hexdigest()


def protected_paths_fingerprint(
    paths: tuple[str, ...], repo_root: Path | None = None
) -> str:
    """Fingerprint legacy v1 declared pre-existing user changes."""
    root = _root(repo_root)
    return "sha256:" + hashlib.sha256(
        b"\0".join(_protected_path_material(name, root) for name in sorted(paths))
    ).hexdigest()


def protected_user_changes_fingerprint(
    user_changes: dict, *, repo_root: Path | None = None
) -> str:
    """Return current protection fingerprint; v2 uses Context-safe Git queries."""
    paths = tuple(user_changes.get("paths") or ())
    if user_changes.get("version") == 2:
        return aggregate_protected_path_fingerprints(
            protected_path_fingerprints(paths, repo_root)
        )
    return protected_paths_fingerprint(paths, repo_root)


def snapshot(repo_root: Path | None = None) -> WorkspaceSnapshot:
    """Return HEAD plus all current business changes under one ignore policy."""
    from .telemetry_lock import telemetry_lock

    root = _root(repo_root)
    with telemetry_lock(root / ".harness"):
        head = git_head(root)
        layout = _product_layout(root)
        excludes = _excludes_for_layout(layout)
        untracked = _untracked_paths(root, excludes=excludes)
        result = WorkspaceSnapshot(
            head=head,
            fingerprint=_fingerprint(
                root, head=head, excludes=excludes, untracked=untracked
            ),
            changed_paths=tuple(
                sorted(_working_paths(root, excludes=excludes, untracked=untracked))
            ),
        )
        if git_head(root) != head:
            raise WorkspaceError("WORKSPACE_HEAD_CHANGED")
        if _product_layout(root) != layout:
            raise WorkspaceError("STORE_IDENTITY_CHANGED")
        return result


def _storage_operation_snapshot(operation) -> WorkspaceSnapshot:
    """Private writer's closing facts, not a general pending/exclusion bypass.

    Normal snapshot still refuses coordination. This adapter proves the exact
    active descriptor, complete ACK set and held store inode before excluding
    that owned namespace during final precommit product comparison.
    """
    from .storage.journal import DirectoryOperation, _parent, managed_resources

    if not isinstance(operation, DirectoryOperation):
        raise WorkspaceError('STORE_IDENTITY_CHANGED')
    root = operation.repo_root
    with managed_resources() as resources:
        repo_fd, _, _, document, _, state, _ = operation._load(resources)
        if (document['plan']['operation'] not in {'ACTIVATE', 'M1', 'M2', 'TURNOVER'} or state.phase != 'APPLYING'
                or state.intent is not None or len(state.acknowledged) != len(document['plan']['actions'])):
            raise WorkspaceError('STORE_RECOVERY_REQUIRED')
        store_fd = _parent(repo_fd, Path('.harness-store'), state.directories)
        resources.callback(os.close, store_fd)
        operation._check_objects(repo_fd, state)
        head = git_head(root)
        exclusions = (*_PRODUCT_EXCLUDE, *_STORE_EXCLUDE)
        parts = [(head + '\n').encode(),
                 _run(root, 'diff', '--binary', head, '--', '.', *exclusions),
                 _run(root, 'diff', '--cached', '--binary', head, '--', '.', *exclusions)]
        names = _run(root, 'ls-files', '--others', '--exclude-standard', '-z').decode().split('\0')
        changed = set()
        for name in sorted(filter(None, names)):
            candidate = Path(name)
            if candidate.is_absolute() or '..' in candidate.parts:
                raise WorkspaceError('STORE_IDENTITY_CHANGED')
            if candidate.parts[0] in {'.harness', '.harness-store'}:
                continue
            parts.extend([name.encode(), _untracked_digest(root / name, root)])
            changed.add(name)
        for flags in ((), ('--cached',)):
            changed.update(filter(None, _run(root, 'diff', *flags, '--name-only', '-z', head,
                                             '--', '.', *exclusions).decode().split('\0')))
        info = root.lstat()
        if [info.st_dev, info.st_ino] != document['repo_identity'] or git_head(root) != head:
            raise WorkspaceError('STORE_IDENTITY_CHANGED')
        return WorkspaceSnapshot(head, 'sha256:' + hashlib.sha256(b'\0'.join(parts)).hexdigest(),
                                 tuple(sorted(changed)))


def product_workspace_fingerprint(repo_root: Path | None = None) -> str:
    """Fingerprint product code, tests, and non-control-plane config."""
    return snapshot(repo_root).fingerprint


def control_plane_fingerprint(harness_dir: Path | None = None) -> str:
    """Fingerprint `.harness/` metadata without affecting product freshness."""
    root = (harness_dir or Path(".harness")).resolve()
    parts: list[bytes] = []
    if root.is_dir():
        for path in sorted(
            candidate for candidate in root.rglob("*") if candidate.is_file()
        ):
            parts.extend(
                [
                    path.relative_to(root).as_posix().encode(),
                    hashlib.sha256(path.read_bytes()).digest(),
                ]
            )
    return "sha256:" + hashlib.sha256(b"\0".join(parts)).hexdigest()


_CONTRACT_REF = re.compile(r"^[A-Z]{2,}-[0-9]+(?::|$)")


def is_contract_ref(value: str) -> bool:
    """True for labels such as DEC-001 or DEC-001:orders, not repo paths."""
    return isinstance(value, str) and bool(_CONTRACT_REF.match(value))


def is_review_file(value: str) -> bool:
    """True for a repository-relative path that is not a contract label."""
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("/") or "\\" in value or ".." in value.split("/"):
        return False
    return not is_contract_ref(value)


def canonical_scope_files(files: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Order-insensitive, de-duplicated review file set."""
    return tuple(sorted(set(files)))


def project_typed_scope(
    task: dict,
    impact: dict,
    *,
    inspected_paths: tuple[str, ...] | list[str] = (),
    direct_dependencies: tuple[str, ...] | list[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split review files from contract labels. Do not mix then compare as paths."""
    scope = task.get("scope") or {}
    files: list[str] = []
    refs: list[str] = []
    try:
        contract_refs = [item["ref"] for item in typed_contracts(impact)]
    except ImpactContractError as exc:
        raise WorkspaceError(str(exc)) from exc
    for item in (
        *(scope.get("owned_paths") or ()),
        *contract_refs,
        *(impact.get("direct_dependents") or ()),
        *inspected_paths,
        *direct_dependencies,
    ):
        if is_contract_ref(item):
            refs.append(item)
        elif is_review_file(item):
            files.append(item)
    return canonical_scope_files(files), canonical_scope_files(refs)


def project_task_scope(
    task: dict,
    impact: dict,
    *,
    inspected_paths: tuple[str, ...] | list[str] = (),
    direct_dependencies: tuple[str, ...] | list[str] = (),
) -> tuple[str, ...]:
    """Project owned, path-like contract, dependency, and inspected paths.

    Protected user paths never enter this set unless they are also owned,
    contracted, inspected, or declared as dependencies. Contract labels such
    as ``DEC-001:`` stay in ``project_typed_scope`` refs, not files.
    """
    files, _refs = project_typed_scope(
        task,
        impact,
        inspected_paths=inspected_paths,
        direct_dependencies=direct_dependencies,
    )
    return files


def claimed_scope_sets(review_scope: dict) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read files/contract_refs; migrate DEC-* labels out of files."""
    files: list[str] = []
    refs: list[str] = list(review_scope.get("contract_refs") or [])
    for item in review_scope.get("files") or []:
        if is_contract_ref(item):
            refs.append(item)
        elif item:
            files.append(item)
    return canonical_scope_files(files), canonical_scope_files(refs)


def scope_files_mismatch(claimed, expected) -> str | None:
    """Return a DIAGNOSABILITY_SCOPE_MISMATCH message, or None if sets match."""
    actual = set(claimed)
    want = set(expected)
    if actual == want:
        return None
    extra = sorted(actual - want)
    missing = sorted(want - actual)
    parts = ["DIAGNOSABILITY_SCOPE_MISMATCH"]
    if extra:
        parts.append("actual-only: " + ", ".join(extra))
    if missing:
        parts.append("expected-only: " + ", ".join(missing))
    return "; ".join(parts)


def scope_projection_mismatch(
    claimed_files, expected_files, claimed_refs=(), expected_refs=()
) -> str | None:
    """Compare path files and contract refs as independent sets."""
    file_msg = scope_files_mismatch(claimed_files, expected_files)
    ref_msg = scope_files_mismatch(claimed_refs, expected_refs)
    if not file_msg and not ref_msg:
        return None
    if file_msg and not ref_msg:
        return file_msg
    parts = ["DIAGNOSABILITY_SCOPE_MISMATCH"]
    if file_msg:
        parts.extend(file_msg.split("; ")[1:])
    if ref_msg:
        suffix = "; ".join(ref_msg.split("; ")[1:])
        parts.append("contract_refs " + suffix if suffix else "contract_refs")
    return "; ".join(parts)


def review_scope(base_ref: str, repo_root: Path | None = None) -> ReviewScope:
    """Return effective review files from merge-base through current workspace."""
    root = _root(repo_root)
    base_commit = _run(root, "merge-base", base_ref, "HEAD").decode().strip()
    current = snapshot(root)
    committed = (
        _run(
            root,
            "diff",
            "--name-only",
            "-z",
            f"{base_commit}..{current.head}",
            "--",
            ".",
            *_product_excludes(root),
        )
        .decode()
        .split("\0")
    )
    files = tuple(
        sorted(set(name for name in committed if name) | set(current.changed_paths))
    )
    return ReviewScope(
        base_ref=base_ref,
        base_commit=base_commit,
        head_commit=current.head,
        workspace=current,
        files=files,
    )
